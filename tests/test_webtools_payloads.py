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
