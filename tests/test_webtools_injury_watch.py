"""Injury-watch board tests — the waiver tab's reprised digest content.

The module reprises what the retired daily digests carried (docs/webtools.md:
digest posts retired 2026-11-24 in favor of this surface), so the contract is
the digest's, made deterministic:

- injuries = ROSTERED players only, current designation not ACTIVE, severity
  order (OUT first), then freshest designation, then the biggest minutes pool;
- an OUT designation reads 0 games left (nothing accrues — the wire board's and
  the games counter's convention), QUESTIONABLE reads his team's schedule;
- changes = status transitions within ``changes_days`` (the digest's refresh-log
  "status: X OUT -> ACTIVE" lines, persisted), never a stale re-designation;
- usage_spikes = ``injury_usage_spikes`` verbatim: fresh OUT (≤ 14 days) with
  real recent minutes, same-position teammates ranked by current minutes, no
  candidates → no row (the digest rendered only rows with candidates).
"""

from __future__ import annotations

from fantasy_gm.data.simulate import simulate_league
from fantasy_gm.data.store import Store
from fantasy_gm.data.synthetic import seed_synthetic_season
from fantasy_gm.models import Availability, PlayerPosition, UsageRole
from fantasy_gm.webtools import injury_watch_payload

SEASON = "2025-26"
AS_OF = "2025-11-12"  # inside the fixture season (synthetic logs through 11-25)

# Five same-date usage rows dominate the engine's last-5 window (the synthetic
# weekly snapshots on/after 11-04 fall out of the slice), so the injured player's
# minutes and the candidate's minutes read exactly as seeded.
_SPIKE_DATES = ["2025-11-07", "2025-11-08", "2025-11-09", "2025-11-10", "2025-11-11"]


def _injury_board() -> dict:
    """Synthetic season + league, then hand-seeded designations on rostered players.

    Returns the store, league id, and the seeded player roles the tests assert on.
    """
    store = Store(":memory:")
    seed_synthetic_season(store, season=SEASON, seed=7)
    league_id = simulate_league(store, season=SEASON, seed=1, n_teams=4, roster_size=5)

    rostered = sorted({p for ids in store.rosters_asof(league_id, AS_OF).values() for p in ids})
    assert len(rostered) == 20
    # The synthetic season itself designates players[3] ("AAA-P03") mid-season;
    # neutralize it so the fixture's designations are exactly the hand-seeded ones.
    store.add_availability([Availability("AAA-P03", "ACTIVE", "2025-10-25", "official", 1.0)])

    # Two rostered players on one team make the spike pair: the fresh-OUT injured
    # player and the same-position teammate 12 minutes below him.
    by_team: dict[str, list[str]] = {}
    for pid in rostered:
        by_team.setdefault(pid.split("-P")[0], []).append(pid)
    team = sorted(t for t, pids in by_team.items() if len(pids) >= 2)[0]
    pair = sorted(by_team[team])
    injured, candidate = pair[0], pair[1]
    others = [p for p in rostered if p not in (injured, candidate)]
    active, questionable, stale = others[0], others[1], others[2]
    # A wire player (never drafted) with an OUT designation must never surface.
    pool = [r["player_id"] for r in store.conn.execute(
        "SELECT DISTINCT player_id FROM player_logs WHERE season = ?", (SEASON,))]
    wire = sorted(set(pool) - set(rostered))[0]

    # The spike pair: real recent minutes, 12 apart, same listed position.
    for pid, minutes in ((injured, 30.0), (candidate, 18.0)):
        store.add_usage_role([UsageRole(pid, d, minutes, 12.0, pid == injured,
                                        1 if pid == injured else 3)
                              for d in _SPIKE_DATES])
    store.add_player_positions([
        PlayerPosition(injured, "F", "2025-10-21"),
        PlayerPosition(candidate, "F", "2025-10-21"),
    ])

    store.add_availability([
        # injured: ACTIVE last week, OUT today (fresh) — injuries + change + spike
        Availability(injured, "ACTIVE", "2025-11-05", "official", 1.0),
        Availability(injured, "OUT", AS_OF, "official", 1.0, "F — Out (ankle)"),
        # stale: OUT 23 days ago — in the injuries table, in nothing fresh; the
        # note carries the injuries wire's source tail, which the payload strips
        Availability(stale, "QUESTIONABLE", "2025-10-19", "official", 1.0),
        Availability(stale, "OUT", "2025-10-20", "official", 1.0,
                     "C — Out (knee) (yahoo.com injuries page)"),
        # questionable: OUT five days ago, QUESTIONABLE yesterday — no spike
        Availability(questionable, "OUT", "2025-11-05", "official", 1.0),
        Availability(questionable, "QUESTIONABLE", "2025-11-11", "official", 1.0),
        # explicitly ACTIVE never surfaces
        Availability(active, "ACTIVE", "2025-11-01", "official", 1.0),
        # the wire player's OUT never surfaces (rostered-only contract)
        Availability(wire, "OUT", "2025-11-10", "official", 1.0),
    ])
    return {"store": store, "league_id": league_id, "injured": injured,
            "candidate": candidate, "stale": stale, "questionable": questionable,
            "active": active, "wire": wire}


def _team_of(store: Store, pid: str, as_of: str) -> str:
    team = store.player_team(pid, as_of)
    assert team
    return team


def test_injuries_are_rostered_only_and_severity_ordered():
    b = _injury_board()
    payload = injury_watch_payload(b["store"], b["league_id"], AS_OF)

    assert payload["as_of"] == AS_OF
    assert payload["n_rostered"] == 20
    assert payload["week"] is not None  # 11-12 sits inside the simulated season
    ids = [r["player_id"] for r in payload["injuries"]]
    assert ids == [b["injured"], b["stale"], b["questionable"]]
    assert b["active"] not in ids and b["wire"] not in ids

    row = payload["injuries"][0]
    assert row["status"] == "OUT" and row["since"] == AS_OF
    assert row["note"] == "F — Out (ankle)"
    assert row["minutes"] == 30.0
    assert row["games_left"] == 0  # OUT accrues nothing, same as the wire board
    stale_row = payload["injuries"][1]
    assert stale_row["note"] == "C — Out (knee)"  # the source tail never rides the page
    assert stale_row["games_left"] == 0


def test_questionable_keeps_his_team_schedule():
    b = _injury_board()
    payload = injury_watch_payload(b["store"], b["league_id"], AS_OF)
    row = next(r for r in payload["injuries"] if r["player_id"] == b["questionable"])
    assert row["status"] == "QUESTIONABLE"
    assert row["games_left"] == b["store"].remaining_games_for_team(
        row["nba_team"], AS_OF, payload["week"]["end"])


def test_changes_are_the_fresh_transitions_only():
    b = _injury_board()
    payload = injury_watch_payload(b["store"], b["league_id"], AS_OF)
    rows = [(r["player_id"], r["from_status"], r["to_status"], r["date"])
            for r in payload["changes"]]
    # Newest first; the stale OUT (23 days old) is a designation, never a change.
    assert rows == [
        (b["injured"], "ACTIVE", "OUT", AS_OF),
        (b["questionable"], "OUT", "QUESTIONABLE", "2025-11-11"),
    ]
    assert b["stale"] not in [r[0] for r in rows]


def test_usage_spikes_rank_the_next_man_up():
    b = _injury_board()
    payload = injury_watch_payload(b["store"], b["league_id"], AS_OF)
    spikes = payload["usage_spikes"]

    # Fresh OUT with real minutes and a position-matched teammate: exactly one.
    assert [s["player_id"] for s in spikes] == [b["injured"]]
    s = spikes[0]
    assert s["status"] == "OUT" and s["minutes"] == 30.0
    assert s["nba_team"] == _team_of(b["store"], b["injured"], AS_OF)
    assert [c["player_id"] for c in s["candidates"]] == [b["candidate"]]
    c = s["candidates"][0]
    assert c["position"] == "F" and c["minutes_per_game"] == 18.0
    assert c["is_starter"] is False and c["minutes_gap"] == 12.0
    # The stale OUT and the QUESTIONABLE designation never produce a watch row.
    subjects = [x["player_id"] for x in spikes]
    assert b["stale"] not in subjects and b["questionable"] not in subjects
    assert b["wire"] not in subjects
