"""Scoreboard matrix tests — every team against every team, with a week selector.

Tim's 2026-11-27 correction of the first scoreboard cut: the tab shows a full
round-robin matrix per week (not just the real matchups) across historical weeks
including the live one. Here we pin the shape: the week selector runs completed →
live, every week serves Yahoo's backfilled actuals where they exist and the
store's banked tally otherwise (with the source stated), the live week is
actuals too — running totals, never a projection (Tim, 2026-12-04) — and a bogus
week is refused.
"""

from __future__ import annotations

import pytest

from fantasy_gm.config import CATEGORY_DIRECTION, PERCENTAGE_CATEGORIES, Config
from fantasy_gm.webtools import scoreboard_matrix_payload, team_names
from fantasy_gm.webtools.payloads import _pairkey

CATS = list(Config().categories)


def test_weeks_run_completed_to_live(fx):
    d = scoreboard_matrix_payload(fx.store, Config(), fx.league_id, fx.as_of)
    assert d["status"] == "live"
    assert d["week"] == max(w["week"] for w in d["weeks"])
    assert d["weeks"][-1]["status"] == "live"
    assert all(w["status"] == "completed" for w in d["weeks"][:-1])
    got = [w["week"] for w in d["weeks"]]
    assert got == list(range(got[0], got[-1] + 1)), "week selector must be contiguous"


def test_completed_week_prefers_yahoo_actuals(fx):
    period = fx.store.matchup_periods(fx.league_id)[0]
    names = team_names(fx.store, fx.league_id)
    seeded = {}
    for i, tid in enumerate(sorted(names)):
        stats = {"pts": 500.0 + i, "reb": 200.0 + i, "ast": 100.0 + i,
                 "stl": 50.0 + i / 2, "blk": 30.0 + i / 4, "fg3m": 60.0 + i,
                 "fg_pct": 0.450 + i / 1000, "ft_pct": 0.750 + i / 1000,
                 "tov": 80.0 + i / 2}
        seeded[tid] = stats
        fx.store.add_matchup_team_stats(fx.league_id, period["week"], tid, stats,
                                        "2025-11-01")
    d = scoreboard_matrix_payload(fx.store, Config(), fx.league_id, fx.as_of,
                                  week=period["week"])
    assert d["source"] == "yahoo"
    assert d["status"] == "completed"
    real = set(fx.store.matchup_pairs_for_period(fx.league_id, period["week"]))
    n = len(d["teams"])
    assert len(d["pairs"]) == n * (n - 1) // 2
    dirn = lambda c: -1 if c == "tov" else 1
    for p in d["pairs"]:
        a_stats, b_stats = seeded[p["a"]], seeded[p["b"]]
        aw = sum(1 for c in CATS if (a_stats[c] - b_stats[c]) * dirn(c) > 0)
        bw = sum(1 for c in CATS if (a_stats[c] - b_stats[c]) * dirn(c) < 0)
        ties = len(CATS) - aw - bw
        assert p["record"] == f"{aw}-{bw}" + (f"-{ties}" if ties else "")
        for r in p["cats"]:
            assert r["a"] == pytest.approx(a_stats[r["category"]], abs=0.06)
            assert r["b"] == pytest.approx(b_stats[r["category"]], abs=0.06)
            assert "win_prob" not in r, "completed weeks are deterministic"
        assert p["real"] == (_pairkey(p["a"], p["b"]) in real)
    flagged = [p for p in d["pairs"] if p["real"]]
    assert len(flagged) == n // 2, "every real matchup pair is flagged exactly once"
    owners = [t for p in flagged for t in (p["a"], p["b"])]
    assert len(set(owners)) == n, "each team appears in exactly one real pair"


def test_completed_week_falls_back_to_banked_tally(fx):
    period = fx.store.matchup_periods(fx.league_id)[0]
    d = scoreboard_matrix_payload(fx.store, Config(), fx.league_id, fx.as_of,
                                  week=period["week"])
    assert d["source"] == "store"
    teams = [t["team_id"] for t in d["teams"]]
    a, b = teams[0], teams[1]
    rosters = fx.store.league_state_asof(fx.league_id, period["end"]).rosters
    pair = next(p for p in d["pairs"] if {p["a"], p["b"]} == {a, b})
    comp_keys = sorted({k for pair_ in PERCENTAGE_CATEGORIES.values() for k in pair_})
    for tid, side in ((a, "a"), (b, "b")):
        totals = fx.store.banked_totals_for_team(
            fx.league_id, tid, period["start"], period["end"], CATS + comp_keys,
            fallback_ids=rosters.get(tid, []))
        mine = {r["category"]: r[side] for r in pair["cats"]}
        for c in CATS:
            if c in PERCENTAGE_CATEGORIES:
                mk, at = PERCENTAGE_CATEGORIES[c]
                exp = (totals[mk] / totals[at]) if totals[at] else 0.0
            else:
                exp = float(totals[c])
            assert mine[c] == pytest.approx(exp, abs=0.011)


def test_live_week_serves_banked_actuals(fx):
    """No Yahoo rows for the live week in the fixture → the labelled banked fallback,
    identical in shape and decision rule to a completed week."""
    live = scoreboard_matrix_payload(fx.store, Config(), fx.league_id, fx.as_of)
    assert live["status"] == "live"
    assert live["source"] == "store"
    n = len(live["teams"])
    assert len(live["pairs"]) == n * (n - 1) // 2
    assert all("games_remaining" not in t for t in live["teams"])
    period = next(p for p in fx.store.matchup_periods(fx.league_id)
                  if p["week"] == live["week"])
    rosters = fx.store.league_state_asof(fx.league_id, period["end"]).rosters
    comp_keys = sorted({k for pair in PERCENTAGE_CATEGORIES.values() for k in pair})
    for tid in [t["team_id"] for t in live["teams"]][:2]:
        totals = fx.store.banked_totals_for_team(
            fx.league_id, tid, period["start"], period["end"], CATS + comp_keys,
            fallback_ids=rosters.get(tid, []))
        pair = next(p for p in live["pairs"] if tid in (p["a"], p["b"]))
        side = "a" if pair["a"] == tid else "b"
        mine = {r["category"]: r[side] for r in pair["cats"]}
        for c in CATS:
            if c in PERCENTAGE_CATEGORIES:
                mk, at = PERCENTAGE_CATEGORIES[c]
                exp = (totals[mk] / totals[at]) if totals[at] else 0.0
            else:
                exp = float(totals[c])
            assert mine[c] == pytest.approx(exp, abs=0.011)
        for r in pair["cats"]:
            assert "win_prob" not in r, "the live week is actuals, not a projection"
    real = {(p["a"], p["b"]) for p in live["pairs"] if p["real"]}
    stored = {_pairkey(a, b) for a, b in
              fx.store.matchup_pairs_for_period(fx.league_id, live["week"])}
    assert real == stored, "the live week's real matchups are flagged"


def test_live_week_prefers_yahoo_actuals_when_backfilled(fx):
    period = next(p for p in fx.store.matchup_periods(fx.league_id)
                  if p["start"] <= fx.as_of <= p["end"])
    names = team_names(fx.store, fx.league_id)
    seeded = {}
    for i, tid in enumerate(sorted(names)):
        stats = {"pts": 300.0 + i, "reb": 120.0 + i, "ast": 60.0 + i,
                 "stl": 25.0 + i / 2, "blk": 12.0 + i / 4, "fg3m": 30.0 + i,
                 "fg_pct": 0.460 + i / 1000, "ft_pct": 0.760 + i / 1000,
                 "tov": 50.0 + i / 2}
        seeded[tid] = stats
        fx.store.add_matchup_team_stats(fx.league_id, period["week"], tid, stats,
                                        "2025-11-10")
    d = scoreboard_matrix_payload(fx.store, Config(), fx.league_id, fx.as_of)
    assert d["status"] == "live"
    assert d["source"] == "yahoo"
    for pair in d["pairs"][:2]:
        for r in pair["cats"]:
            assert r["a"] == pytest.approx(seeded[pair["a"]][r["category"]], abs=0.06)
            assert r["b"] == pytest.approx(seeded[pair["b"]][r["category"]], abs=0.06)


def test_completed_teams_carry_no_games_remaining(fx):
    period = fx.store.matchup_periods(fx.league_id)[0]
    d = scoreboard_matrix_payload(fx.store, Config(), fx.league_id, fx.as_of,
                                  week=period["week"])
    assert all("games_remaining" not in t for t in d["teams"])


def test_unknown_week_is_refused(fx):
    with pytest.raises(ValueError):
        scoreboard_matrix_payload(fx.store, Config(), fx.league_id, fx.as_of, week=99)


def test_per_team_fields_serve_the_table_view(fx):
    """Tim's 2026-11-30 spec: the per-team tables render from served totals,
    directions, and the signed-in team's ordering — no client-side recomputation."""
    d = scoreboard_matrix_payload(fx.store, Config(), fx.league_id, fx.as_of)
    teams = [t["team_id"] for t in d["teams"]]
    assert set(d["totals"]) == set(teams)
    for p in d["pairs"]:
        for r in p["cats"]:
            assert d["totals"][p["a"]][r["category"]] == pytest.approx(r["a"], abs=0.011)
            assert d["totals"][p["b"]][r["category"]] == pytest.approx(r["b"], abs=0.011)
    assert d["directions"] == {c: CATEGORY_DIRECTION[c] for c in CATS}
    assert all(t["manager"] is None for t in d["teams"])

    d2 = scoreboard_matrix_payload(fx.store, Config(), fx.league_id, fx.as_of,
                                   me_team=teams[0])
    assert d2["me"] == teams[0]
    assert d2["table_order"][0] == teams[0]
    assert sorted(d2["table_order"]) == sorted(teams)


def test_unknown_me_team_is_dropped(fx):
    d = scoreboard_matrix_payload(fx.store, Config(), fx.league_id, fx.as_of,
                                  me_team="not-a-team")
    assert d["me"] is None
    assert d["table_order"] == [t["team_id"] for t in d["teams"]]


def test_managers_carry_through_the_payload(fx):
    d = scoreboard_matrix_payload(fx.store, Config(), fx.league_id, fx.as_of)
    teams = [t["team_id"] for t in d["teams"]]
    fx.store.set_team_managers(fx.league_id, {teams[0]: "Ada", teams[1]: "Ben"})
    d2 = scoreboard_matrix_payload(fx.store, Config(), fx.league_id, fx.as_of)
    managers = {t["team_id"]: t["manager"] for t in d2["teams"]}
    assert managers[teams[0]] == "Ada"
    assert managers[teams[1]] == "Ben"
    assert all(v is None for k, v in managers.items() if k not in (teams[0], teams[1]))
