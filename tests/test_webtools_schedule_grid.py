"""Schedule-grid tests — NBA teams × dates off the shared schedule + defense model.

The grid is a join of two pieces this repo already proves independently: the
schedule window (``fixture_grid._schedule``, dedupe-tested there) and the team
defense model (``fixture_grid.team_defense``, ground-truth-tested there). These
tests pin the join: every scheduled team renders, every cell mirrors one stored
game, the league-games row equals the distinct slate per date, and the composite
/ per-cat favors echo the defense model verbatim. The G column (Tim, 2026-12-21)
is pinned to the matchup-week rule: current week on a Mon–Fri look, next week on
Sat/Sun, always counted from the same cells the grid renders.
"""

from __future__ import annotations

import datetime as dt

import pytest

from fantasy_gm.data.store import Store
from fantasy_gm.webtools import schedule_grid_payload, team_defense

MID = "2025-11-11"  # the conftest fixture's mid-season date: a Tuesday


def _week_span(fx, week: int) -> tuple[str, str]:
    p = next(p for p in fx.store.matchup_periods(fx.league_id) if p["week"] == week)
    return p["start"], p["end"]


def test_rows_cover_every_scheduled_team(fx):
    payload = schedule_grid_payload(fx.store, MID, days=14, league_id=fx.league_id)
    dates = payload["dates"]
    assert len(dates) == 14 and dates[0] == MID

    schedule: dict[str, set[tuple[str, str]]] = {}
    for r in fx.store.conn.execute(
            "SELECT game_date, home_team, away_team FROM games "
            "WHERE game_date >= ? AND game_date <= ?", (MID, dates[-1])):
        schedule.setdefault(r["game_date"], set()).add((r["home_team"], r["away_team"]))

    scheduled_teams = {t for day in schedule.values() for pair in day for t in pair}
    assert scheduled_teams <= {t["team"] for t in payload["teams"]}
    for row in payload["teams"]:
        assert row["games_window"] == len(row["cells"])
        for date, cell in row["cells"].items():
            assert any(row["team"] in pair for pair in schedule.get(date, ())), \
                f"{row['team']} {date} vs {cell['opponent']} not on the schedule"
    assert payload["league_games_by_date"] == [len(schedule.get(d, ())) for d in dates]


def test_cell_favor_echoes_the_defense_model(fx):
    defense = team_defense(fx.store, MID)
    payload = schedule_grid_payload(fx.store, MID, days=14, league_id=fx.league_id)
    checked = 0
    for row in payload["teams"]:
        for cell in row["cells"].values():
            favor = defense.favor.get(cell["opponent"], {})
            if not favor:
                assert cell["favor"] is None and cell["favor_by_cat"] == {}
                continue
            assert cell["favor"] == pytest.approx(
                sum(favor.values()) / len(favor), abs=1e-3)
            assert cell["favor_by_cat"] == {
                c: round(v, 2) for c, v in sorted(favor.items())}
            checked += 1
    assert checked, "the fixture window must face opponents with defense data"


def test_teams_without_games_still_render_as_rows(fx):
    payload = schedule_grid_payload(fx.store, MID, days=1, league_id=fx.league_id)
    defense = team_defense(fx.store, MID)
    # every defense-data team is a row even when the 1-day window has no games
    assert set(defense.allowed) <= {t["team"] for t in payload["teams"]}


def test_empty_store_is_loud():
    with pytest.raises(ValueError):
        schedule_grid_payload(Store(":memory:"), MID, league_id="x")


def test_g_prices_the_current_week_on_a_mon_to_fri_look(fx):
    # MID is a Tuesday inside the live week — the column counts what remains of it.
    assert dt.date.fromisoformat(MID).isoweekday() == 2
    start, end = _week_span(fx, 3)
    assert start <= MID <= end, "fixture premise: MID sits in matchup week 3"

    payload = schedule_grid_payload(fx.store, MID, days=14, league_id=fx.league_id)
    assert payload["matchup_week"] == {"week": 3, "start": start,
                                       "end": end, "kind": "current"}
    for row in payload["teams"]:
        assert row["games_week"] == sum(
            1 for d in row["cells"] if MID <= d <= end)


def test_g_matches_the_stored_schedule_for_the_week(fx):
    # an independent read of the schedule: one game per date, so distinct dates
    # involving the team inside the week's span is the count the column shows
    payload = schedule_grid_payload(fx.store, MID, days=14, league_id=fx.league_id)
    end = _week_span(fx, 3)[1]
    checked = 0
    for row in payload["teams"]:
        n = fx.store.conn.execute(
            "SELECT COUNT(DISTINCT game_date) AS n FROM games "
            "WHERE (home_team = ? OR away_team = ?) AND game_date >= ? AND game_date <= ?",
            (row["team"], row["team"], MID, end)).fetchone()["n"]
        assert row["games_week"] == n
        checked += 1
    assert checked >= 8, "the fixture window must price several teams"


def test_g_prices_the_next_week_on_a_weekend_look(fx):
    live_start, live_end = _week_span(fx, 3)
    nxt_start, nxt_end = _week_span(fx, 4)
    for as_of in (dt.date.fromisoformat(live_start) + dt.timedelta(days=5),  # Sat
                  dt.date.fromisoformat(live_start) + dt.timedelta(days=6)):  # Sun
        as_of = as_of.isoformat()
        assert dt.date.fromisoformat(as_of).isoweekday() >= 6
        assert live_start <= as_of <= live_end, "premise: the look sits in the live week"

        payload = schedule_grid_payload(fx.store, as_of, days=14,
                                        league_id=fx.league_id)
        assert payload["matchup_week"] == {"week": 4, "start": nxt_start,
                                           "end": nxt_end, "kind": "next"}
        for row in payload["teams"]:
            # the next week is entirely future, so the a-priori schedule is the count
            assert row["games_week"] == sum(
                1 for d in row["cells"] if nxt_start <= d <= nxt_end)


def test_league_week_games_halve_the_team_total(fx):
    payload = schedule_grid_payload(fx.store, MID, days=14, league_id=fx.league_id)
    total = sum(r["games_week"] for r in payload["teams"])
    assert total % 2 == 0, "every remaining game sits on exactly two team rows"
    assert payload["league_week_games"] == total // 2


def test_g_is_a_dash_without_stored_periods(fx):
    fx.store.conn.execute("DELETE FROM matchups")
    fx.store.conn.commit()
    payload = schedule_grid_payload(fx.store, MID, days=14, league_id=fx.league_id)
    assert payload["matchup_week"] is None
    assert payload["league_week_games"] is None
    for row in payload["teams"]:
        assert row["games_week"] is None and row["games_window"] == len(row["cells"])


def test_no_next_period_falls_back_to_the_live_week(fx):
    fx.store.conn.execute("DELETE FROM matchups WHERE period_index > 3")
    fx.store.conn.commit()
    sunday = (dt.date.fromisoformat(_week_span(fx, 3)[0])
              + dt.timedelta(days=6)).isoformat()
    payload = schedule_grid_payload(fx.store, sunday, days=14,
                                    league_id=fx.league_id)
    assert payload["matchup_week"]["kind"] == "current"
    assert payload["matchup_week"]["week"] == 3
