"""Injury watch board — rostered players' designations + the usage-spike watch.

Reprise of what the retired daily digests carried on injuries and likely usage
changes (the channel posts were retired 2026-11-24 in favor of this surface,
docs/webtools.md). Three views over the same snapshot:

- ``injuries``: every rostered player whose current designation is not ACTIVE.
  Statuses are the store's folded vocabulary (OUT / QUESTIONABLE, per
  ``STATUS_MAP``), with when the designation became known, the player's
  recent-5-games minutes, and the games he can still accrue this week — an OUT
  player reads 0, the same convention as the wire board and the games-remaining
  counter (a bench/OUT player never accrues).
- ``changes``: status transitions of the last ``changes_days`` days — the
  persisted form of the digest's refresh-log "status: X OUT -> ACTIVE" lines,
  read from the availability fold (current row vs the row before it).
- ``usage_spikes``: ``engine.signals.injury_usage_spikes`` — the same engine the
  digest rendered, sharpened by the Rotowire depth-chart feed (Tim, 2026-12-21 "yes
  do it"): candidates charted behind the injured player in a column they share rank
  by that distance — his direct backup first — and the current-minutes order fills
  the tier below and every chart-silent case (no feed yet, Rotowire paywalls most
  teams logged-out, uncharted players). Who absorbs an injured teammate's minutes
  stays a watch list, not a projection — the engine does not re-price a teammate's
  projection when a teammate goes out, and the caveat rides the payload for the
  page to carry.

Rostered-only by contract: the digest was a team-decision surface, and the wire
board already shows an OUT chip for wire players. Freshness is the snapshot's
own as_of (the morning after the newest banked box score), never a clock.
"""

from __future__ import annotations

import datetime as dt
import re
import statistics

# Statuses that accrue nothing: their games-left reads 0 regardless of the team's
# schedule (Yahoo-comparable, same convention as the wire board's OUT chip).
_NON_ACCRUING = frozenset({"OUT"})
# Display order: the designations that cost games first, then the day-to-day ones.
_SEVERITY = {"OUT": 0, "QUESTIONABLE": 1}

# The source parenthetical the injuries wire appends to every note ("… (yahoo.com
# injuries page)") — page furniture, not a reason.
_SOURCE_TAIL = re.compile(r"\s*\([^)]*(?:yahoo\.com|yahoo web|nba\.com)[^)]*\)\s*$", re.I)


def _clean_note(note: str) -> str:
    return _SOURCE_TAIL.sub("", note or "").strip()


def _recent_minutes(store, player_id: str, as_of: str) -> float | None:
    """Recent-5-games minutes from the same usage-role read the spike engine uses."""
    hist = store.usage_role_history(player_id, as_of)
    if not hist:
        return None
    return round(statistics.fmean([u.minutes for u in hist[-5:]]), 1)


def _status_rank(status: str) -> int:
    return _SEVERITY.get(status, 2)


def injury_watch_payload(
    store, league_id: str, as_of: str, *, changes_days: int = 7,
) -> dict:
    """The injuries + likely-usage-changes board for ``as_of`` (the snapshot's basis)."""
    week = None
    matchup = store.active_matchup(league_id, as_of)
    if matchup is not None:
        week = {"start": matchup.period_start, "end": matchup.period_end}
    week_end = week["end"] if week else None

    rosters = store.rosters_asof(league_id, as_of)
    rostered = sorted({p for ids in rosters.values() for p in ids})
    rostered_set = set(rostered)
    names = store.player_names(as_of)

    # Fold the availability table once: the last (known_from, confidence) row per
    # player is the current designation — exactly the row availability_asof returns.
    current: dict[str, dict] = {}
    prior: dict[str, dict] = {}
    for r in store.conn.execute(
        """SELECT player_id, status, known_from, source, confidence, note
           FROM availability WHERE known_from <= ?
           ORDER BY player_id, known_from, confidence""",
        (as_of,),
    ):
        pid = r["player_id"]
        if pid in current:
            prior[pid] = current[pid]
        current[pid] = dict(r)

    oldest_change = (dt.date.fromisoformat(as_of) - dt.timedelta(days=changes_days)).isoformat()

    injuries: list[dict] = []
    changes: list[dict] = []
    for pid in sorted(rostered_set):
        row = current.get(pid)
        if row is None or row["status"] == "ACTIVE":
            continue
        team = store.player_team(pid, as_of)
        minutes = _recent_minutes(store, pid, as_of)
        games_left = None
        if week_end is not None:
            games_left = (0 if row["status"] in _NON_ACCRUING
                          else store.remaining_games_for_team(team, as_of, week_end))
        injuries.append({
            "player_id": pid,
            "name": names.get(pid, pid),
            "nba_team": team,
            "status": row["status"],
            "since": row["known_from"],
            "note": _clean_note(row["note"]),
            "minutes": minutes,
            "games_left": games_left,
        })
        prev = prior.get(pid)
        if (prev is not None and prev["status"] != row["status"]
                and row["known_from"] >= oldest_change):
            changes.append({
                "player_id": pid,
                "name": names.get(pid, pid),
                "nba_team": team,
                "from_status": prev["status"],
                "to_status": row["status"],
                "date": row["known_from"],
            })

    # Deterministic, severity-first order via chained stable sorts:
    # OUT before QUESTIONABLE, then freshest designation, then the biggest
    # minutes pool (the name the read matters most for), then player id.
    injuries.sort(key=lambda r: r["player_id"])
    injuries.sort(key=lambda r: -(r["minutes"] or 0.0))
    injuries.sort(key=lambda r: r["since"], reverse=True)
    injuries.sort(key=lambda r: _status_rank(r["status"]))
    changes.sort(key=lambda r: r["player_id"])
    changes.sort(key=lambda r: _status_rank(r["to_status"]))
    changes.sort(key=lambda r: r["date"], reverse=True)

    from fantasy_gm.engine.signals import ChartRow, injury_usage_spikes

    # The Rotowire chart as NBA team → position column → its rows, ordered by slot.
    # Rows the name resolver could not pin to a store player id ride along as
    # provenance (name + team) and keep their place in the column's live order but
    # chart nobody; the engine treats an uncharted player as "no chart for him".
    chart: dict[str, dict[str, list[ChartRow]]] = {}
    chart_rows = store.depth_chart_asof(as_of)
    chart_known_from = None
    chart_teams: set[str] = set()
    chart_sources: set[str] = set()
    for r in chart_rows:
        chart_known_from = r["known_from"]
        chart_teams.add(r["team"])
        chart_sources.add(r["source"])
        col = chart.setdefault(r["team"], {}).setdefault(r["position"], [])
        col.append(ChartRow(r["slot"], r["player_id"], r["injury"]))

    watch = injury_usage_spikes(store, league_id, as_of, chart=chart or None)
    usage_spikes = [
        {
            "player_id": s.injured_player_id,
            "name": s.injured_name,
            "nba_team": s.injured_team,
            "status": s.injured_status,
            "minutes": s.injured_minutes,
            "depth_basis": s.depth_basis,
            "candidates": [
                {
                    "player_id": c.player_id,
                    "name": c.name,
                    "position": c.position,
                    "minutes_per_game": c.minutes_per_game,
                    "is_starter": c.is_starter,
                    "depth_position": c.depth_position,
                    "depth_slot": c.depth_slot,
                    "backs_injured": c.backs_injured,
                    "depth_rel": c.depth_rel,
                    "evidence_games": c.evidence_games,
                    "minutes_delta": c.minutes_delta,
                    "usage_delta": c.usage_delta,
                    "post_minutes": c.post_minutes,
                    "new_role": c.new_role,
                }
                for c in s.candidates
            ],
        }
        for s in watch.spikes
        if s.candidates
    ]

    return {
        "as_of": as_of,
        "week": week,
        "n_rostered": len(rostered_set),
        "injuries": injuries,
        "changes": changes,
        "usage_spikes": usage_spikes,
        "depth_chart": {"known_from": chart_known_from, "teams": len(chart_teams),
                        "source": sorted(chart_sources)[0] if chart_sources else None},
    }
