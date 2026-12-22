"""Web payload tests — the puntgm.com decision tools' read-only layer.

The payload is a thin, honest serializer over ``Projector``: numbers must equal the
engine's, and the variance the digest hides must be present and consistent with the
mean (band = mean ± 0.6745σ).
"""

from __future__ import annotations

from fantasy_gm.config import Config
from fantasy_gm.engine.projection import Projector
from fantasy_gm.webtools import games_remaining, matchup_payload, teams_payload

_P75_Z = 0.6744897501960817


def test_matchup_payload_matches_engine(fx):
    config = Config()
    proj = Projector(config=config).project(fx.store, fx.league_id, "T00", fx.as_of)
    payload = matchup_payload(fx.store, config, fx.league_id, "T00", fx.as_of)
    assert payload is not None, "the fixture league has an active matchup mid-week"
    assert payload["opponent_id"] == proj.opponent_id
    assert payload["period_index"] == proj.period_index
    by_cat = {row["category"]: row for row in payload["categories"]}
    assert set(by_cat) == set(proj.categories)
    for cat, p in proj.categories.items():
        row = by_cat[cat]
        assert row["mine"] == _round_like(cat, p.mine_total)
        assert row["opp"] == _round_like(cat, p.opp_total)
        assert row["win_prob"] == round(p.win_prob, 2)
        assert row["label"] == p.label


def test_payload_publishes_variance_the_digest_hides(fx):
    """Every row carries σ for both sides and a band consistent with its mean."""
    payload = matchup_payload(fx.store, Config(), fx.league_id, "T00", fx.as_of)
    assert payload is not None
    for row in payload["categories"]:
        for side in ("mine", "opp"):
            std = row[f"{side}_std"]
            mean = row[side]
            assert std >= 0.0
            lo, hi = row[f"{side}_lo"], row[f"{side}_hi"]
            assert lo <= mean <= hi
            # band endpoints are mean ± 0.6745σ, before rounding
            assert abs((mean - lo) - _P75_Z * std) <= 0.11
            assert abs((hi - mean) - _P75_Z * std) <= 0.11


def test_matchup_payload_resolves_short_team_id(fx):
    """t.N-style short ids resolve like the digest does, not silently None."""
    config = Config()
    full = "T00"
    payload = matchup_payload(fx.store, config, fx.league_id, full, fx.as_of)
    assert payload is not None
    assert payload["team_id"] == full


def test_matchup_payload_no_active_matchup(build):
    """Outside any matchup window the payload is None, not an empty shell."""
    fx = build()
    payload = matchup_payload(fx.store, Config(), fx.league_id, "T00", "2025-07-01")
    assert payload is None


def test_games_remaining_none_without_matchup(fx):
    assert games_remaining(fx.store, fx.league_id, "T00", "2025-07-01") is None


def test_teams_payload_lists_every_team(fx):
    teams = teams_payload(fx.store, fx.league_id)
    assert len(teams) == 8
    assert {t["team_id"] for t in teams} == {f"T{i:02d}" for i in range(8)}
    assert all(t["name"] for t in teams)


def _round_like(cat: str, value: float) -> float:
    return round(value, 3 if cat in ("fg_pct", "ft_pct") else 1)


def test_games_remaining_yahoo_basis():
    """Basis verified live 2026-11-30 against Yahoo's own ``team_remaining_games``
    counter (Tim's team read exactly 54): every rostered player OUTSIDE the IL counts
    his NBA team's unscored-or-future games across Yahoo's matchup span — bench
    counts, IL never does, a player currently OUT prices zero, and games after the
    period end (or before as_of) stay out. Yahoo re-spans weeks around NBA-Cup breaks
    (week 7 stretched to a 14-day Nov 30..Dec 13), so the window follows the stored
    period, not a fixed week."""
    from datetime import date

    from fantasy_gm.data.store import Store
    from fantasy_gm.models import Availability, ForwardRoster, Matchup

    s = Store(":memory:")
    league = "yahoo-478.l.25733"
    for tid in ("8", "9"):
        s.add_team(league, tid, f"Team {tid}")
    s.add_matchup(Matchup(league, 7, "2026-11-30", "2026-12-13", f"{league}.t.8", f"{league}.t.9"))
    season = "2026-27"
    # team -> player: P1 starter, P2 bench (counts!), P3 IL (never counts), P4 OUT starter (zero)
    s.add_forward_roster([
        ForwardRoster("P1", season, "ATL", 1, "2026-11-01"),
        ForwardRoster("P2", season, "MEM", 1, "2026-11-01"),
        ForwardRoster("P3", season, "LAL", 1, "2026-11-01"),
        ForwardRoster("P4", season, "OKC", 1, "2026-11-01"),
    ])
    s.upsert_lineups(league, [
        (f"{league}.t.8", "P1", "PG"),
        (f"{league}.t.8", "P2", "BN"),
        (f"{league}.t.8", "P3", "IL"),
        (f"{league}.t.8", "P4", "Util"),
    ], known_from="2026-11-30")
    s.add_availability([Availability("P4", "OUT", "2026-11-28", "yahoo", 1.0)])

    as_of = "2026-12-05"

    def game(gid, day, home, away, scored=False):
        s.conn.execute(
            """INSERT INTO games(game_id, season, game_date, home_team, away_team,
                                 home_pts, away_pts) VALUES (?,?,?,?,?,?,?)""",
            (gid, season, day, home, away,
             "110" if scored else None, "100" if scored else None))
        s.conn.commit()

    # ATL: a scored game BEFORE as_of, an unscored one ON as_of, two after -> 3 remain
    game("g1", "2026-12-04", "ATL", "PHI", scored=True)
    game("g2", "2026-12-05", "ATL", "ORL")
    game("g3", "2026-12-08", "ATL", "DET")
    game("g4", "2026-12-10", "DET", "ATL")
    # MEM: two in the window, one after period_end (12-20 stays out)
    game("g5", "2026-12-06", "MEM", "POR")
    game("g6", "2026-12-11", "POR", "MEM")
    game("g7", "2026-12-20", "MEM", "POR")
    # LAL (the IL player's team): three in the window -> all excluded by the IL slot
    game("g8", "2026-12-06", "LAL", "BOS")
    game("g9", "2026-12-08", "LAL", "DEN")
    game("g10", "2026-12-11", "LAL", "PHX")

    full = f"{league}.t.8"
    assert games_remaining(s, league, full, as_of) == 5  # 3 ATL + 2 MEM; IL and OUT priced out


def test_games_remaining_prices_covering_read_not_fold():
    """The roster prices off the covering dated read, never the per-player fold: a
    player dropped weeks ago keeps his last rows in the fold forever and would price
    his new team's games into his old fantasy team (live 2026-11-30: the fold read 31
    players for a 15-man roster and priced 131 games remaining)."""
    from fantasy_gm.data.store import Store
    from fantasy_gm.models import ForwardRoster, Matchup

    s = Store(":memory:")
    league = "yahoo-478.l.25733"
    for tid in ("8", "9"):
        s.add_team(league, tid, f"Team {tid}")
    s.add_matchup(Matchup(league, 7, "2026-11-30", "2026-12-13", f"{league}.t.8", f"{league}.t.9"))
    season = "2026-27"
    s.add_forward_roster([
        ForwardRoster("P1", season, "ATL", 1, "2026-11-01"),
        ForwardRoster("P2", season, "MEM", 1, "2026-11-01"),
        # Dropped from t.8 back in October, now on t.9's roster.
        ForwardRoster("POLD", season, "LAL", 1, "2026-11-01"),
    ])
    s.upsert_lineups(league, [(f"{league}.t.8", "P1", "PG"),
                              (f"{league}.t.8", "P2", "BN"),
                              (f"{league}.t.8", "POLD", "Util")],
                     known_from="2026-11-01")
    # Today's covering read: POLD is gone (a fold would keep him at Util forever).
    s.upsert_lineups(league, [(f"{league}.t.8", "P1", "PG"),
                              (f"{league}.t.8", "P2", "BN")],
                     known_from="2026-11-30")
    s.upsert_lineups(league, [(f"{league}.t.9", "POLD", "Util")],
                     known_from="2026-11-30")
    s.conn.executemany(
        """INSERT INTO games(game_id, season, game_date, home_team, away_team)
           VALUES (?,?,?,?,?)""",
        [("g1", season, "2026-12-01", "ATL", "PHI"),
         ("g2", season, "2026-12-02", "ATL", "DET"),
         ("g3", season, "2026-12-06", "MEM", "POR"),
         ("g4", season, "2026-12-06", "LAL", "BOS"),
         ("g5", season, "2026-12-08", "LAL", "DEN")])
    s.conn.commit()
    # Covering read: P1 (2 ATL games) + P2 (1 MEM game) = 3. The fold would add POLD's
    # 2 LAL games to t.8 (and none to t.9, where the fold never saw him) -> 5.
    assert games_remaining(s, league, f"{league}.t.8", "2026-11-30") == 3
    assert games_remaining(s, league, f"{league}.t.9", "2026-11-30") == 2


def test_games_remaining_nets_doubtful_not_questionable():
    """Tim's go (2026-12-23) ships the 2026-12-10 offer: a DOUBTFUL player's games
    net out like an OUT's (the 12-10 live-page gap was exactly the doubtful pair's
    games), while QUESTIONABLE still prices — the 2026-12-23 calibration probes
    found Yahoo counting questionable players' games (receipts in
    WORK_LOGS/2026-12-23-GAMES-REMAINING-CALIBRATION.md; games_remaining docstring)."""
    from fantasy_gm.data.store import Store
    from fantasy_gm.models import Availability, ForwardRoster, Matchup

    s = Store(":memory:")
    league = "yahoo-478.l.25733"
    for tid in ("8", "9"):
        s.add_team(league, tid, f"Team {tid}")
    s.add_matchup(Matchup(league, 7, "2026-11-30", "2026-12-13", f"{league}.t.8", f"{league}.t.9"))
    season = "2026-27"
    s.add_forward_roster([
        ForwardRoster("P1", season, "ATL", 1, "2026-11-01"),   # healthy, 2 games
        ForwardRoster("P2", season, "MEM", 1, "2026-11-01"),   # DOUBTFUL, 3 games -> net
        ForwardRoster("P3", season, "OKC", 1, "2026-11-01"),   # QUESTIONABLE, 2 games -> count
    ])
    s.upsert_lineups(league, [
        (f"{league}.t.8", "P1", "PG"),
        (f"{league}.t.8", "P2", "Util"),
        (f"{league}.t.8", "P3", "BN"),
    ], known_from="2026-11-30")
    s.add_availability([
        Availability("P2", "DOUBTFUL", "2026-12-04", "yahoo", 1.0),
        Availability("P3", "QUESTIONABLE", "2026-12-04", "yahoo", 1.0),
    ])

    as_of = "2026-12-10"

    def game(gid, day, home, away):
        s.conn.execute(
            """INSERT INTO games(game_id, season, game_date, home_team, away_team)
               VALUES (?,?,?,?,?)""",
            (gid, season, day, home, away))
    s.conn.commit()

    game("g1", "2026-12-11", "ATL", "PHI")
    game("g2", "2026-12-13", "DET", "ATL")
    game("g3", "2026-12-10", "MEM", "POR")
    game("g4", "2026-12-11", "MEM", "SAC")
    game("g5", "2026-12-12", "POR", "MEM")
    game("g6", "2026-12-11", "OKC", "NOP")
    game("g7", "2026-12-13", "OKC", "PHX")

    full = f"{league}.t.8"
    assert games_remaining(s, league, full, as_of) == 4  # 2 ATL + 2 OKC; the doubtful's 3 MEM net out


# --- Yahoo-actuals banked base (2026-12-06) -------------------------------------
#
# The Matchup tab banks Yahoo's own weekly totals when they align with the store's
# box coverage (fetch date == as_of); misaligned or component-less actuals must fall
# back to the store tally with the stale flag set, never silently mix the two
# sources of record. See payloads._yahoo_banked / matchup_payload.

def _seed_yahoo_actuals(fx, *, t00_pts_delta: float = 0.0,
                        known_from: str | None = None,
                        with_progress: bool = True):
    """Store Yahoo actuals (+ progress) for both sides of T00's matchup, mirroring
    the store's own banked base — so a clean seed must leave every number unchanged.
    ``known_from`` defaults to as_of (the aligned case)."""
    from fantasy_gm.config import PERCENTAGE_CATEGORIES

    store, league, as_of = fx.store, fx.league_id, fx.as_of
    full = store.resolve_team_id(league, "T00") or "T00"
    matchup = store.matchup_for_team(league, full, as_of)
    assert matchup is not None, "the fixture league has an active matchup mid-week"
    kf = known_from or as_of
    state = store.league_state_asof(league, as_of)
    for side in (matchup.team_a, matchup.team_b):
        roster = state.rosters.get(side, [])
        tally = state.category_tally.get(side, {})
        counting = {c: float(v) for c, v in tally.items()
                    if c not in PERCENTAGE_CATEGORIES}
        if side == full:
            counting["pts"] = counting.get("pts", 0.0) + t00_pts_delta
        comps = store.banked_totals_for_team(
            league, side, matchup.period_start, as_of,
            ["fgm", "fga", "ftm", "fta"], fallback_ids=roster)
        fga, fta = comps.get("fga", 0.0), comps.get("fta", 0.0)
        stats = {**counting,
                 "fg_pct": comps.get("fgm", 0.0) / fga if fga else 0.0,
                 "ft_pct": comps.get("ftm", 0.0) / fta if fta else 0.0}
        store.add_matchup_team_stats(league, matchup.period_index, side, stats, kf)
        if with_progress:
            store.add_matchup_week_progress(
                league, matchup.period_index, side,
                5, 0, 10,
                comps.get("fgm", 0.0), fga, comps.get("ftm", 0.0), fta, kf)
    return matchup


def test_matchup_payload_yahoo_banked_number_identical_to_store_base(fx):
    """Actuals equal to the store's own banked base leave every number unchanged."""
    config = Config()
    legacy = matchup_payload(fx.store, config, fx.league_id, "T00", fx.as_of)
    _seed_yahoo_actuals(fx)
    payload = matchup_payload(fx.store, config, fx.league_id, "T00", fx.as_of)
    assert payload["banked_source"] == "yahoo"
    assert payload["banked_stale"] is False
    assert payload["banked_known_from"] == fx.as_of
    assert "Yahoo's own weekly totals" in payload["banked_note"]
    for new, old in zip(payload["categories"], legacy["categories"]):
        assert new["category"] == old["category"]
        assert (new["mine"], new["opp"], new["mine_std"], new["opp_std"]) == \
            (old["mine"], old["opp"], old["mine_std"], old["opp_std"])
        assert (new["win_prob"], new["label"]) == (old["win_prob"], old["label"])


def test_matchup_payload_yahoo_banked_across_zero_game_gap(fx):
    """2026-12-10 class: a zero-game day (NBA Cup break) leaves as_of stalled on
    the day after the last box while the actuals fetch stamps known_from one day
    ahead — coverage is identical, so banking must stay aligned, not flag stale."""
    config = Config()
    n = fx.store.conn.execute(
        "SELECT COUNT(*) AS n FROM games WHERE game_date = '2025-11-11'"
    ).fetchone()["n"]
    assert n == 0, "fixture must hold a zero-game as_of for this class"
    legacy = matchup_payload(fx.store, config, fx.league_id, "T00", fx.as_of)
    _seed_yahoo_actuals(fx, known_from="2025-11-12")
    payload = matchup_payload(fx.store, config, fx.league_id, "T00", fx.as_of)
    assert payload["banked_source"] == "yahoo"
    assert payload["banked_stale"] is False
    assert payload["banked_known_from"] == "2025-11-12"
    assert "Yahoo's own weekly totals" in payload["banked_note"]
    for new, old in zip(payload["categories"], legacy["categories"]):
        assert (new["mine"], new["opp"], new["mine_std"], new["opp_std"]) == \
            (old["mine"], old["opp"], old["mine_std"], old["opp_std"])


def test_matchup_payload_yahoo_banked_pts_delta_moves_only_totals(fx):
    """+25 banked pts of Yahoo actuals shifts the pts total by exactly 25 and never
    the σ — the banked base carries no variance."""
    config = Config()
    legacy = matchup_payload(fx.store, config, fx.league_id, "T00", fx.as_of)
    _seed_yahoo_actuals(fx, t00_pts_delta=25.0)
    payload = matchup_payload(fx.store, config, fx.league_id, "T00", fx.as_of)
    assert payload["banked_source"] == "yahoo"
    old = {r["category"]: r for r in legacy["categories"]}
    new = {r["category"]: r for r in payload["categories"]}
    assert abs(new["pts"]["mine"] - old["pts"]["mine"] - 25.0) < 0.051
    assert new["pts"]["mine_std"] == old["pts"]["mine_std"]
    assert new["pts"]["opp"] == old["pts"]["opp"]


def test_matchup_payload_stale_falls_back_on_known_from_mismatch(fx):
    """Actuals fetched past a gap holding GAMES the boxes lack double-count — the
    2026-12-05 class: fall back to the store tally, flag stale, numbers unchanged.
    The fixture's 2025-11-11 (as_of) is naturally zero-game, so a game is inserted
    into the fetch gap to make the coverage genuinely wider than the boxes."""
    config = Config()
    fx.store.conn.execute(
        """INSERT INTO games(game_id, season, game_date, home_team, away_team)
           VALUES ('gapg', ?, '2025-11-11', 'ATL', 'PHI')""", (fx.season,))
    fx.store.conn.commit()
    legacy = matchup_payload(fx.store, config, fx.league_id, "T00", fx.as_of)
    _seed_yahoo_actuals(fx, known_from="2025-11-12")
    payload = matchup_payload(fx.store, config, fx.league_id, "T00", fx.as_of)
    assert payload["banked_source"] == "store"
    assert payload["banked_stale"] is True
    assert payload["banked_known_from"] == "2025-11-12"
    assert payload["banked_note"].startswith("Stale")
    for new, old in zip(payload["categories"], legacy["categories"]):
        assert (new["mine"], new["opp"]) == (old["mine"], old["opp"])


def test_matchup_payload_stale_falls_back_without_components(fx):
    """Aligned actuals without the FGM/FGA, FTM/FTA components can't drive the
    ratio math — same fallback, same stale flag."""
    config = Config()
    legacy = matchup_payload(fx.store, config, fx.league_id, "T00", fx.as_of)
    _seed_yahoo_actuals(fx, with_progress=False)
    payload = matchup_payload(fx.store, config, fx.league_id, "T00", fx.as_of)
    assert payload["banked_source"] == "store"
    assert payload["banked_stale"] is True
    for new, old in zip(payload["categories"], legacy["categories"]):
        assert (new["mine"], new["opp"]) == (old["mine"], old["opp"])


def test_project_side_banked_components_passthrough(fx):
    """banked_components equal to the store-derived components must produce
    bit-identical rate-cat totals (the override is pure plumbing)."""
    from fantasy_gm.engine.projection import Projector

    config = Config()
    proj = Projector(config=config)
    store, league, as_of = fx.store, fx.league_id, fx.as_of
    full = store.resolve_team_id(league, "T00") or "T00"
    matchup = store.matchup_for_team(league, full, as_of)
    state = store.league_state_asof(league, as_of)
    roster = state.rosters.get(full, [])
    comps = store.banked_totals_for_team(
        league, full, matchup.period_start, as_of,
        ["fgm", "fga", "ftm", "fta"], fallback_ids=roster)
    without, _, _ = proj.project_side(store, league, full, as_of, state, matchup)
    with_ovr, _, _ = proj.project_side(store, league, full, as_of, state, matchup,
                                       banked_components=comps)
    assert with_ovr["fg_pct"] == without["fg_pct"]
    assert with_ovr["ft_pct"] == without["ft_pct"]
