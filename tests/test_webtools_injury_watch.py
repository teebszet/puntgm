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
- usage_spikes = ``injury_usage_spikes``: fresh OUT (≤ 14 days) with real recent
  minutes, same-position teammates ranked by the roles the injury measurably
  expanded once games have been played since it (biggest current role first), the
  depth chart's backup order and the current-minutes order before that first game,
  no candidates → no row (the digest rendered only rows with candidates).
"""

from __future__ import annotations

from fantasy_gm.data.simulate import simulate_league
from fantasy_gm.data.store import Store
from fantasy_gm.data.synthetic import seed_synthetic_season
from fantasy_gm.models import Availability, PlayerGameLog, PlayerPosition, UsageRole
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
    assert c["is_starter"] is False
    # Day 0: the OUT landed today, so nothing is measured yet — the fields the page
    # renders stay honest (no games, no deltas), and the minutes order rules.
    assert c["evidence_games"] == 0 and c["minutes_delta"] is None
    assert c["usage_delta"] is None and c["post_minutes"] is None
    assert c["new_role"] is False and s["depth_basis"] == "minutes"
    # The stale OUT and the QUESTIONABLE designation never produce a watch row.
    subjects = [x["player_id"] for x in spikes]
    assert b["stale"] not in subjects and b["questionable"] not in subjects
    assert b["wire"] not in subjects


# --- measured regime (Tim, 2027-01-02: "those suggested minutes changes are
# mostly wrong" — the watch now cites the games it measured) --------------------

def test_usage_spikes_measure_once_games_are_played():
    """Once games have been played since the injury, candidates carry the deltas
    those games measured and the role the injury actually expanded leads."""
    b = _injury_board()
    store, team = b["store"], _team_of(b["store"], b["injured"], AS_OF)
    # The injured player's games END 11-08 (the board's OUT rides AS_OF 11-12), so
    # the candidate's rows from 11-09 on are the games the injury opened.
    store.conn.execute("DELETE FROM usage_role WHERE player_id = ?", (b["injured"],))
    store.add_usage_role([
        UsageRole(b["injured"], d, 30.0, 12.0, True, 1)
        for d in ("2025-11-04", "2025-11-05", "2025-11-06", "2025-11-07", "2025-11-08")])
    # ...and the candidate's: his synthetic weekly rows (29.1) sit inside the 21-day
    # baseline window and would poison the measured delta.
    store.conn.execute("DELETE FROM usage_role WHERE player_id = ?", (b["candidate"],))
    store.add_usage_role([
        UsageRole(b["candidate"], d, 10.0 if d <= "2025-11-08" else 18.0, 12.0, False, 3)
        for d in _SPIKE_DATES])  # 10,10 pre -> 18,18,18 post
    flat = _chart_teammate(store, team, 20.0, n=95)  # 20 flat, no chart: minutes tier
    payload = injury_watch_payload(store, b["league_id"], AS_OF)
    s = next(s for s in payload["usage_spikes"] if s["player_id"] == b["injured"])
    assert s["depth_basis"] == "measured"
    assert [c["player_id"] for c in s["candidates"]] == [b["candidate"], flat]
    c = s["candidates"][0]
    assert c["evidence_games"] == 3 and c["minutes_delta"] == 8.0
    assert c["post_minutes"] == 18.0 and c["new_role"] is False
    assert c["usage_delta"] == 0.0  # fga seeded flat at 12
    f = s["candidates"][1]
    assert f["minutes_delta"] == 0.0 and f["evidence_games"] == 3


def test_usage_spikes_never_watch_a_one_game_scrub():
    """A deep scrub with a single garbage-time game measures nothing and stays out;
    a 2-game sample with a real new role is the smallest story the watch tells."""
    b = _injury_board()
    store, team = b["store"], _team_of(b["store"], b["injured"], AS_OF)
    store.conn.execute("DELETE FROM usage_role WHERE player_id = ?", (b["injured"],))
    store.add_usage_role([
        UsageRole(b["injured"], d, 30.0, 12.0, True, 1)
        for d in ("2025-11-04", "2025-11-05", "2025-11-06", "2025-11-07", "2025-11-08")])
    store.conn.execute("DELETE FROM usage_role WHERE player_id = ?", (b["candidate"],))
    store.add_usage_role([
        UsageRole(b["candidate"], d, 18.0, 12.0, False, 3) for d in _SPIKE_DATES])
    # A deep scrub: one logged game (the victim's first missed one), one usage row —
    # a single post-injury game measures nothing, so he never enters the pool.
    from fantasy_gm.models import Game, PlayerGameLog
    scrub = f"{team}-P96"
    store.upsert_games([Game("G-SCRUB", SEASON, "2025-11-09", team, "ZZZ", 100, 90)])
    store.upsert_player_logs([PlayerGameLog(
        "G-SCRUB", SEASON, "2025-11-09", scrub, "Deep Scrub", team,
        {"pts": 2.0, "reb": 1.0, "ast": 0.0, "stl": 0.0, "blk": 0.0, "fg3m": 0.0,
         "tov": 0.0, "fga": 2.0, "fta": 0.0, "fg_pct": 0.5, "ft_pct": 0.0})])
    store.add_player_positions([PlayerPosition(scrub, "F", "2025-10-21")])
    store.add_usage_role([UsageRole(scrub, "2025-11-09", 12.0, 8.0, False, 5)])
    payload = injury_watch_payload(store, b["league_id"], AS_OF)
    s = next(s for s in payload["usage_spikes"] if s["player_id"] == b["injured"])
    assert s["depth_basis"] == "measured"  # the fixture candidate has 3 post games
    assert [c["player_id"] for c in s["candidates"]] == [b["candidate"]]




def _seed_chart(store: Store, team: str,
                rows: list[tuple[str, int, str, str] | tuple[str, int, str, str, str]]) -> None:
    """(position, slot, player_id, name[, injury-flag]) rows for one team, as of AS_OF."""
    store.save_depth_chart(
        [{"team": team, "position": pos, "slot": slot, "player_id": pid,
          "name": name, "injury": flag if len(row) > 4 else ""}
         for row in rows
         for pos, slot, pid, name, flag in [tuple(row) + ("",) * (5 - len(row))]],
        known_from=AS_OF,
    )


def _chart_teammate(store: Store, team: str, minutes: float, n: int = 99) -> str:
    """A fresh NBA teammate of the injured player with real recent minutes.

    A brand-new id with exactly one log: player_universe's team comes from an
    arbitrary row of the GROUP BY, so an existing two-team player would be
    nondeterministic; one row pins him to ``team``. ``n`` distinguishes teammates
    within one test.
    """
    pid = f"{team}-P{n}"
    store.upsert_player_logs([PlayerGameLog(
        game_id=f"{SEASON}-{pid}-1", season=SEASON, game_date=_SPIKE_DATES[0],
        player_id=pid, player_name=f"{team} Teammate", team=team,
        stats={"pts": 5.0, "reb": 2.0, "ast": 1.0, "stl": 0.5, "blk": 0.5,
               "fg3m": 0.5, "tov": 1.0, "fg_pct": 0.45, "ft_pct": 0.75},
    )])
    store.add_usage_role([UsageRole(pid, d, minutes, 6.0, False, 4)
                          for d in _SPIKE_DATES])
    store.add_player_positions([PlayerPosition(pid, "F", "2025-10-21")])
    return pid


def test_depth_chart_save_and_asof():
    store = Store(":memory:")
    _seed_chart(store, "AAA", [("PF", 1, "AAA-P01", "One")])
    assert len(store.depth_chart_asof(AS_OF)) == 1
    # Whole-chart replace: a second fetch day wipes the first, and an as-of
    # before the only fetch day honestly reads no chart (the fallback case).
    _seed_chart(store, "AAA", [("PF", 1, "AAA-P02", "Two")])
    rows = store.depth_chart_asof(AS_OF)
    assert [r["player_id"] for r in rows] == ["AAA-P02"]
    assert store.depth_chart_asof("2025-11-01") == []


def test_usage_spikes_rank_who_actually_backs_whom():
    b = _injury_board()
    store, team = b["store"], _team_of(b["store"], b["injured"], AS_OF)
    # A 10-minute teammate joins the pool. On minutes alone he ranks BEHIND the
    # 18-minute candidate; the chart makes him the injured player's direct backup.
    backup = _chart_teammate(store, team, 10.0)
    _seed_chart(store, team, [
        ("PF", 1, b["injured"], "Injured"),
        ("PF", 2, backup, "Backup"),
        ("PF", 3, b["candidate"], "Depth"),
        ("PF", 4, "", "Unresolved name"),
    ])
    payload = injury_watch_payload(store, b["league_id"], AS_OF)
    spikes = payload["usage_spikes"]
    assert [s["player_id"] for s in spikes] == [b["injured"]]
    s = spikes[0]
    assert s["depth_basis"] == "chart"
    # Direct backup first despite the fewer minutes; charted depth next — the
    # minutes ranking alone would have led with the 18-minute candidate.
    assert [c["player_id"] for c in s["candidates"]] == [backup, b["candidate"]]
    backup_row = s["candidates"][0]
    assert backup_row["backs_injured"] is True
    assert backup_row["depth_position"] == "PF" and backup_row["depth_slot"] == 2
    assert backup_row["depth_rel"] == 1
    depth_row = s["candidates"][1]
    assert depth_row["backs_injured"] is False
    assert depth_row["depth_rel"] == 2
    # The feed's provenance rides the payload for the page's coverage note.
    assert payload["depth_chart"] == {"known_from": AS_OF, "teams": 1, "source": "rotowire"}


def test_usage_spikes_rank_a_pinned_long_term_injury_from_the_column_head():
    """The pinned-injury layout: the flagged player sits at the column's bottom with
    the live rotation holding slots above — his minutes flow to that live rotation,
    so distances count from the column head and the head (the new starter) is the
    direct backup, whatever minutes he already carried."""
    b = _injury_board()
    store, team = b["store"], _team_of(b["store"], b["injured"], AS_OF)
    high = _chart_teammate(store, team, 30.0, n=91)   # the column head: absorbed the job
    backup = _chart_teammate(store, team, 10.0, n=92)
    depth = _chart_teammate(store, team, 12.0, n=93)
    _seed_chart(store, team, [
        ("PF", 1, high, "NewStarter"),
        ("PF", 2, backup, "Backup"),
        ("PF", 3, depth, "Depth"),
        ("PF", 6, b["injured"], "Injured", "Out"),   # pinned: nothing live below slot 6
    ])
    s = injury_watch_payload(store, b["league_id"], AS_OF)["usage_spikes"][0]
    assert s["depth_basis"] == "chart"
    # The whole live rotation backs the pinned player up, counted from the column
    # head — the head leads (he is distance 1), charted depth next; the uncharted
    # fixture candidate keeps the minutes tier, off the 3-candidate cap.
    assert [c["player_id"] for c in s["candidates"]] == [high, backup, depth]
    assert [c["depth_rel"] for c in s["candidates"]] == [1, 2, 3]
    assert [c["backs_injured"] for c in s["candidates"]] == [True, False, False]
    assert [c["depth_position"] for c in s["candidates"]] == ["PF", "PF", "PF"]


def test_usage_spikes_rank_a_fresh_flag_backup_mid_column():
    """Rotowire's fresh-injury layout: the flagged player stays at his slot and the
    next live player shifts into it — players charted ABOVE him never lead, however
    many minutes they carry."""
    b = _injury_board()
    store, team = b["store"], _team_of(b["store"], b["injured"], AS_OF)
    ahead = _chart_teammate(store, team, 12.0, n=91)
    backup = _chart_teammate(store, team, 10.0, n=92)
    _seed_chart(store, team, [
        ("PF", 1, ahead, "Ahead"),
        ("PF", 2, b["injured"], "Injured", "Out"),
        ("PF", 3, backup, "Backup"),
    ])
    s = injury_watch_payload(store, b["league_id"], AS_OF)["usage_spikes"][0]
    assert s["depth_basis"] == "chart"
    # The direct backup first despite the fewer minutes; the room order (minutes
    # below the injured player's) takes the uncharted tail — the 12-minute player
    # charted above him has more room than the 18-minute fixture candidate.
    assert [c["player_id"] for c in s["candidates"]] == [backup, ahead, b["candidate"]]
    backup_row, ahead_row, fixture_row = s["candidates"]
    assert backup_row["backs_injured"] is True and backup_row["depth_rel"] == 1
    assert backup_row["depth_position"] == "PF" and backup_row["depth_slot"] == 3
    # Charted above him: fields carry the column, but he is not behind — the page
    # renders no depth tag for him and the room order keeps his place.
    assert ahead_row["backs_injured"] is False and ahead_row["depth_rel"] == 0
    assert ahead_row["depth_position"] == "PF" and ahead_row["depth_slot"] == 1
    assert fixture_row["backs_injured"] is False and fixture_row["depth_rel"] is None


def test_usage_spikes_fall_back_when_the_chart_is_silent():
    b = _injury_board()
    payload = injury_watch_payload(b["store"], b["league_id"], AS_OF)
    s = payload["usage_spikes"][0]
    # No feed yet (or a paywalled team): the established minutes order, chart
    # fields empty, basis minutes — the page's caveat explains the ranking.
    assert [c["player_id"] for c in s["candidates"]] == [b["candidate"]]
    assert s["depth_basis"] == "minutes"
    for c in s["candidates"]:
        assert c["backs_injured"] is False
        assert c["depth_position"] is None and c["depth_slot"] is None
    assert payload["depth_chart"] == {"known_from": None, "teams": 0, "source": None}
