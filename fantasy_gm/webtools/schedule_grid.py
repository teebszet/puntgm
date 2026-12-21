"""T4 — the Hashtag-style advanced schedule grid: NBA teams × upcoming dates.

Rows are the league's NBA teams, columns the next ``days`` dates; each cell is one
scheduled game (``vs OPP`` / ``@OPP``). The cell color is opponent-defense
favorability — the T1 model (``fixture_grid.team_defense``) — aggregated to a
composite (mean of the direction-aware per-category favors), with the per-category
values carried alongside for the hover. A league-wide "# games" row gives each
date's slate size: the streaming-decision view Hashtag's advanced grid is built
for, simplified to our one platform's data (no platform/weekday filters, no
second-week preview columns).

The G column is the games REMAINING in the matchup week (Tim, 2026-12-21): the
live week when you look Mon–Fri, the next one when you look Sat/Sun — not the
whole 14-day window, whose total moved to the trailing ``games_window`` column.
It counts the grid's own deduped cells inside the week's span, so the column can
never disagree with the cells it sits beside.
"""

from __future__ import annotations

import datetime as dt

from fantasy_gm.webtools.fixture_grid import _NO_TEAM, _schedule, team_defense


def _composite(favor: dict[str, float]) -> float | None:
    """Mean of the direction-aware favors — one number to color a whole matchup.

    Categories with no data (a rate cat missing everywhere) simply don't divide in;
    an opponent with no data at all composes to ``None``.
    """
    if not favor:
        return None
    return sum(favor.values()) / len(favor)


def _target_week(store, league_id: str, as_of: str) -> dict | None:
    """The matchup week the G column prices: ``{week, start, end, kind}``.

    Tim's 2026-12-21 rule: on a Mon–Fri look the games that matter are the
    CURRENT matchup week's — it is mid-flight, so what remains of it is what you
    plan around; on a Sat/Sun look the live week is over as a decision, so the
    column prices the NEXT matchup week instead. Spans come from the healed store
    calendar (``matchup_periods``), so Yahoo's re-spanned weeks (the NBA-Cup
    stretch) price correctly rather than a fixed Mon–Sun. No stored next period
    (season over, calendar gap) falls back to the live week; no stored periods at
    all prices no week and the page renders the G column as a dash.
    """
    periods = store.matchup_periods(league_id)
    if not periods:
        return None
    live = next((p for p in periods if p["start"] <= as_of <= p["end"]), None)
    if live is None:
        started = [p for p in periods if p["start"] <= as_of]
        live = started[-1] if started else periods[0]
    if dt.date.fromisoformat(as_of).isoweekday() >= 6:  # Sat=6, Sun=7
        nxt = next((p for p in periods if p["week"] == live["week"] + 1), None)
        if nxt is not None:
            return {"week": nxt["week"], "start": nxt["start"],
                    "end": nxt["end"], "kind": "next"}
    return {"week": live["week"], "start": live["start"],
            "end": live["end"], "kind": "current"}


def schedule_grid_payload(store, as_of: str, *, days: int = 14,
                          league_id: str) -> dict:
    """T4: every NBA team's upcoming games, colored by opponent-defense favorability."""
    defense = team_defense(store, as_of)

    start = dt.date.fromisoformat(as_of)
    dates = [(start + dt.timedelta(days=i)).isoformat() for i in range(days)]
    schedule = _schedule(store, dates[0], dates[-1])

    week = _target_week(store, league_id, as_of)
    # The week's span always sits inside the rendered window (the live week
    # contains as_of; the next one starts within two days of it), so counting the
    # cells reads the same schedule the grid draws. ``after`` keeps the same
    # convention as the games-remaining counter: a game still ahead today counts,
    # one already played earlier in the live week does not.
    week_start = max(week["start"], as_of) if week else None
    week_end = week["end"] if week else None

    teams = sorted(
        set(defense.allowed)
        | {side for games in schedule.values() for g in games
           for side in (g["home"], g["away"]) if side not in _NO_TEAM})

    rows = []
    for team in teams:
        cells: dict[str, dict] = {}
        for date in dates:
            for g in schedule.get(date, ()):
                if team not in (g["home"], g["away"]):
                    continue
                opp = g["away"] if team == g["home"] else g["home"]
                favor = defense.favor.get(opp, {})
                cells[date] = {
                    "opponent": opp,
                    "is_home": team == g["home"],
                    "favor": round(_composite(favor), 3) if favor else None,
                    "favor_by_cat": {c: round(v, 2)
                                     for c, v in sorted(favor.items())},
                }
        rows.append({
            "team": team,
            "games_week": (sum(1 for d in cells if week_start <= d <= week_end)
                           if week else None),
            "games_window": len(cells),
            "cells": cells,
        })

    # Every remaining game sits on exactly two team rows (both sides are rows —
    # the week's span is inside the rendered window), so the league row's G is
    # the team-games total halved back to games.
    return {
        "as_of": as_of,
        "days": days,
        "dates": dates,
        "matchup_week": week,
        "league_week_games": (sum(r["games_week"] for r in rows) // 2
                              if week else None),
        "league_games_by_date": [len(schedule.get(d, ())) for d in dates],
        "team_basis": defense.team_basis,
        "teams": rows,
    }
