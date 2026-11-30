"""Unit-test the pure nba_api parse mapping (no network) so the field logic is verified
before the user runs the real backfill locally."""

from __future__ import annotations

import json
import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path

from fantasy_gm.data.nba_source import (
    _parse_matchup,
    _to_minutes,
    parse_espn_scoreboard,
    parse_espn_team_schedule,
    parse_league_game_log,
    refresh_schedule,
)

SEASON = "2024-25"


def _row(**kw):
    base = {
        "GAME_ID": "0022400001", "GAME_DATE": "2024-10-22", "TEAM_ABBREVIATION": "LAL",
        "TEAM_ID": 1610612747, "PLAYER_ID": 2544, "PLAYER_NAME": "LeBron James",
        "MATCHUP": "LAL vs. BOS", "MIN": 35, "PTS": 30, "REB": 8, "AST": 11, "STL": 2,
        "BLK": 1, "TOV": 4, "FG3M": 3, "FGM": 11, "FGA": 20, "FTM": 5, "FTA": 6,
        "FG_PCT": 0.55, "FT_PCT": 0.833,
    }
    base.update(kw)
    return base


def test_parse_maps_stats_and_types():
    games, logs, usage = parse_league_game_log([_row()], SEASON)
    assert len(logs) == 1
    lg = logs[0]
    assert lg.player_id == "2544" and lg.team == "LAL" and lg.game_date == "2024-10-22"
    assert lg.stats["pts"] == 30 and lg.stats["reb"] == 8 and lg.stats["fg3m"] == 3
    assert lg.stats["fg_pct"] == 0.55 and lg.stats["ftm"] == 5


def test_parse_derives_games_and_home_away():
    rows = [
        _row(PLAYER_ID=1, MATCHUP="LAL vs. BOS", TEAM_ABBREVIATION="LAL"),
        _row(PLAYER_ID=2, MATCHUP="BOS @ LAL", TEAM_ABBREVIATION="BOS"),
        _row(GAME_ID="0022400002", PLAYER_ID=3, MATCHUP="GSW @ DEN",
             TEAM_ABBREVIATION="GSW", GAME_DATE="2024-10-23"),
    ]
    games, logs, usage = parse_league_game_log(rows, SEASON)
    by_id = {g.game_id: g for g in games}
    assert by_id["0022400001"].home_team == "LAL" and by_id["0022400001"].away_team == "BOS"
    assert by_id["0022400002"].home_team == "DEN" and by_id["0022400002"].away_team == "GSW"
    assert len(logs) == 3


def test_usage_snapshot_from_minutes():
    _g, _l, usage = parse_league_game_log([_row(MIN=35), _row(PLAYER_ID=9, MIN=12)], SEASON)
    by_pid = {u.player_id: u for u in usage}
    assert by_pid["2544"].is_starter is True and by_pid["2544"].depth_chart_pos == 1
    assert by_pid["9"].is_starter is False and by_pid["9"].depth_chart_pos == 3


def test_minutes_and_matchup_helpers():
    assert _to_minutes(35) == 35.0
    assert abs(_to_minutes("34:30") - 34.5) < 1e-9
    assert _to_minutes(None) == 0.0
    assert _parse_matchup("LAL", "LAL vs. BOS") == ("LAL", "BOS")
    assert _parse_matchup("BOS", "BOS @ LAL") == ("LAL", "BOS")


def test_parse_feeds_the_store_and_validation():
    """End-to-end (offline): parsed rows go into the store and measure_category_cv runs."""
    from fantasy_gm.data.store import Store
    from fantasy_gm.validation import measure_category_cv
    rows = []
    for gi in range(6):
        rows.append(_row(GAME_ID=f"00224000{gi:02d}", GAME_DATE=f"2024-10-{22 + gi:02d}",
                         PTS=20 + gi, STL=gi % 3))
    games, logs, usage = parse_league_game_log(rows, SEASON)
    s = Store(":memory:")
    s.upsert_games(games)
    s.upsert_player_logs(logs)
    cv = measure_category_cv(s, SEASON, min_games=3)
    assert "pts" in cv and cv["pts"] >= 0.0


# --- ESPN scoreboard schedule wire --------------------------------------------

ESPN_FIXTURE = Path(__file__).parent / "fixtures" / "espn_scoreboard_20261024.json"


def _espn_raw() -> dict:
    return json.loads(ESPN_FIXTURE.read_text())


def test_parse_espn_scoreboard_maps_teams_and_dates():
    games = parse_espn_scoreboard(_espn_raw(), "2026-27")
    # Live fixture: 8 events on the 2026-10-24 (US) slate, ids namespaced esp-*.
    assert len(games) == 8
    assert all(g.game_id.startswith("esp-") and g.season == "2026-27" for g in games)
    by_code = {(g.home_team, g.away_team) for g in games}
    # ESPN-only abbrevs must land on the store's NBA.com codes (SA->SAS etc. covered
    # by the identity entries in this fixture; WAS and SAS appear verbatim here).
    assert ("DAL", "SAS") in by_code and ("CHI", "WAS") in by_code
    # A late tip crossing UTC midnight stays on its US date.
    assert all(g.game_date == "2026-10-24" for g in games)


def test_parse_espn_scoreboard_skips_malformed_event():
    raw = {"events": [
        {"id": "1", "date": "2026-10-24T23:00Z",
         "competitions": [{"competitors": [
             {"homeAway": "home", "team": {"abbreviation": "BOS"}},
             {"homeAway": "away", "team": {"abbreviation": "NY"}},
         ]}]},
        {"id": "2", "date": "2026-10-24T23:00Z", "competitions": []},
        {"id": "3", "date": "2026-10-24T23:00Z",
         "competitions": [{"competitors": [
             {"homeAway": "home", "team": {"abbreviation": "LAL"}},
         ]}]},
    ]}
    games = parse_espn_scoreboard(raw, "2026-27")
    assert [(g.home_team, g.away_team) for g in games] == [("BOS", "NYK")]


def test_refresh_schedule_replaces_window_and_reports_change(tmp_path, monkeypatch):
    from fantasy_gm.data.cache import RawCache
    from fantasy_gm.data.store import SCHEMA

    # Two-day window, cached payloads. Day 1 is the "today" slate and is COMPLETED
    # (status carries it — score presence is not the readiness signal, ESPN emits
    # score "0" pre-game), so it stays cached; day 2 is strictly future and always
    # cached. The per-team slate merge (which now covers the whole window) is
    # stubbed empty: the scoreboard rows alone drive this test.
    import fantasy_gm.data.nba_source as ns

    monkeypatch.setattr(ns, "fetch_team_schedule_map", lambda cache, season, today: {})
    day1 = {"events": [{"id": "e1", "date": "2026-10-24T23:00Z",
                        "status": {"type": {"completed": True}},
                        "competitions": [{"competitors": [
                            {"homeAway": "home", "score": "110",
                             "team": {"abbreviation": "BOS"}},
                            {"homeAway": "away", "score": "99",
                             "team": {"abbreviation": "NY"}}]}]}]}
    day2 = {"events": [{"id": "e2", "date": "2026-10-25T23:00Z",
                        "competitions": [{"competitors": [
                            {"homeAway": "home", "team": {"abbreviation": "LAL"}},
                            {"homeAway": "away", "team": {"abbreviation": "GS"}}]}]}]}
    cache = RawCache(tmp_path / "cache")
    cache.set("espn.scoreboard", {"dates": "20261024"}, day1)
    cache.set("espn.scoreboard", {"dates": "20261025"}, day2)

    class _Stub:
        def __init__(self):
            self.conn = sqlite3.connect(":memory:")
            self.conn.row_factory = sqlite3.Row
            self.conn.executescript(SCHEMA)
            self.prov: list[str] = []

        def upsert_games(self, games):
            self.conn.executemany(
                """INSERT INTO games(game_id, season, game_date, home_team, away_team,
                                     home_pts, away_pts)
                   VALUES (?,?,?,?,?,?,?)
                   ON CONFLICT(game_id) DO UPDATE SET
                     home_pts=excluded.home_pts, away_pts=excluded.away_pts""",
                [(g.game_id, g.season, g.game_date, g.home_team, g.away_team,
                  g.home_pts, g.away_pts) for g in games])
            self.conn.commit()

        def record_provenance(self, subject, note, recorded_at):
            self.prov.append(note)

    store = _Stub()
    in_window, changed, end = refresh_schedule(
        store, cache, "2026-27", "2026-10-24", window_days=2)
    assert in_window == 2 and changed and end == "2026-10-25"
    assert ("LAL", "GSW") in {(r["home_team"], r["away_team"]) for r in
                              store.conn.execute("SELECT * FROM games").fetchall()}

    # Identical re-run: nothing changed, no provenance churn.
    in_window, changed, _ = refresh_schedule(store, cache, "2026-27", "2026-10-24",
                                             window_days=2)
    assert in_window == 2 and not changed

    # A reschedule inside the window replaces the row (no duplicate) and reports change.
    day2["events"][0]["competitions"][0]["competitors"][0]["team"]["abbreviation"] = "MIA"
    cache.set("espn.scoreboard", {"dates": "20261025"}, day2)
    in_window, changed, _ = refresh_schedule(store, cache, "2026-27", "2026-10-24",
                                             window_days=2)
    assert changed
    assert {r["home_team"] for r in store.conn.execute(
        "SELECT home_team FROM games WHERE game_id='esp-e2'").fetchall()} == {"MIA"}
    assert store.conn.execute("SELECT COUNT(*) FROM games").fetchone()[0] == 2


def test_parse_espn_team_schedule_maps_events():
    """The per-team season payload parses through the same event mapper: esp-* id,
    ESPN-only abbrevs mapped, unplayed games carry no score."""
    raw = {"events": [
        {"id": "401", "date": "2026-12-02T00:00Z",
         "status": {"type": {"completed": False}},
         "competitions": [{"competitors": [
             {"homeAway": "home", "team": {"abbreviation": "UTAH"}},
             {"homeAway": "away", "team": {"abbreviation": "POR"}}]}]},
        {"id": "402", "date": "2026-12-02T02:00Z", "competitions": []},
    ]}
    games = parse_espn_team_schedule(raw, "2026-27")
    assert len(games) == 1
    g = games[0]
    assert g.game_id == "esp-401" and g.season == "2026-27"
    assert g.home_team == "UTA" and g.away_team == "POR"
    assert g.game_date == "2026-12-01"  # 00:00Z tip is Dec 1 19:00 ET — prior US date
    assert g.home_pts is None and g.away_pts is None


def test_refresh_schedule_sources_far_days_from_team_slates(tmp_path, monkeypatch):
    """Days beyond the scoreboard completeness horizon come from the per-team season
    slates, not the sparse scoreboard payload (found live 2026-11-25: ESPN scoreboards
    carry 2 games on Dec 4 and one on Dec 8 while the team endpoints carry the full
    schedule)."""
    import fantasy_gm.data.nba_source as ns
    from fantasy_gm.data.cache import RawCache
    from fantasy_gm.data.store import SCHEMA

    day1 = {"events": [{"id": "e1", "date": "2026-10-30T23:00Z",
                        "status": {"type": {"completed": True}},
                        "competitions": [{"competitors": [
                            {"homeAway": "home", "score": "108",
                             "team": {"abbreviation": "BOS"}},
                            {"homeAway": "away", "score": "101",
                             "team": {"abbreviation": "NY"}}]}]}]}
    far = {"events": [{"id": "f1", "date": "2026-11-06T23:00Z",
                       "status": {"type": {"completed": False}},
                       "competitions": [{"competitors": [
                           {"homeAway": "home", "team": {"abbreviation": "LAL"}},
                           {"homeAway": "away", "team": {"abbreviation": "GS"}}]}]}]}
    cache = RawCache(tmp_path / "cache")
    cache.set("espn.scoreboard", {"dates": "20261030"}, day1)
    for i in range(1, 7):  # horizon days 2..7: cached, so no scoreboard GET fires
        d = (date(2026, 10, 30) + timedelta(days=i)).strftime("%Y%m%d")
        cache.set("espn.scoreboard", {"dates": d}, {"events": []})
    class _NoScoreboard:
        """Any scoreboard GET is a horizon violation — fail loud."""

        def get(self, *a, **k):
            raise AssertionError("scoreboard fetched for a far day")

    monkeypatch.setitem(sys.modules, "requests", _NoScoreboard())
    monkeypatch.setattr(
        ns, "fetch_team_schedule_map",
        lambda cache, season, today: {"2026-11-06": ns.parse_espn_team_schedule(far, season)})

    class _Stub:
        def __init__(self):
            self.conn = sqlite3.connect(":memory:")
            self.conn.row_factory = sqlite3.Row
            self.conn.executescript(SCHEMA)
            self.prov: list[str] = []

        def upsert_games(self, games):
            self.conn.executemany(
                """INSERT INTO games(game_id, season, game_date, home_team, away_team,
                                     home_pts, away_pts)
                   VALUES (?,?,?,?,?,?,?)
                   ON CONFLICT(game_id) DO UPDATE SET
                     home_pts=excluded.home_pts, away_pts=excluded.away_pts""",
                [(g.game_id, g.season, g.game_date, g.home_team, g.away_team,
                  g.home_pts, g.away_pts) for g in games])
            self.conn.commit()

        def record_provenance(self, subject, note, recorded_at):
            self.prov.append(note)

    store = _Stub()
    in_window, changed, end = refresh_schedule(
        store, cache, "2026-27", "2026-10-30", window_days=8)
    assert in_window == 2 and changed and end == "2026-11-06"
    rows = {r["game_id"]: r for r in store.conn.execute("SELECT * FROM games")}
    assert rows["esp-e1"]["game_date"] == "2026-10-30" and rows["esp-e1"]["home_pts"] == 108
    assert rows["esp-f1"]["game_date"] == "2026-11-06"
    assert rows["esp-f1"]["home_pts"] is None


def test_refresh_schedule_team_slate_beats_tbd_placeholder(tmp_path, monkeypatch):
    """The scoreboard payload degrades INSIDE the horizon too — live 2026-11-30 ESPN
    served two NBA-Cup placeholders (TBD vs TBD) for Dec 4-5 and no events at all for
    Dec 6 while the per-team slates carried every real game. A real-team per-team row
    must replace a TBD scoreboard row for the same game id, fill a date the scoreboard
    missed entirely, and residual placeholders must be dropped, not stored."""
    import fantasy_gm.data.nba_source as ns
    from fantasy_gm.data.cache import RawCache
    from fantasy_gm.data.store import SCHEMA

    def _event(eid, day, home, away, completed=False, home_score=None):
        ev = {"id": eid, "date": f"{day}T23:00Z",
              "status": {"type": {"completed": completed}},
              "competitions": [{"competitors": [
                  {"homeAway": "home", "team": {"abbreviation": home}},
                  {"homeAway": "away", "team": {"abbreviation": away}}]}]}
        if home_score is not None:
            ev["competitions"][0]["competitors"][0]["score"] = str(home_score)
        return ev

    today = date(2026, 12, 3)
    cache = RawCache(tmp_path / "cache")
    # Today's slate: cached (empty = trivially all-scored, so no scoreboard GET fires).
    cache.set("espn.scoreboard", {"dates": "20261203"}, {"events": []})
    # Dec 4: scoreboard carries only the Cup placeholder; the team slate knows the real
    # matchup for the SAME game id. Dec 5: scoreboard has nothing; team slate has a game.
    cache.set("espn.scoreboard", {"dates": "20261204"},
              {"events": [_event("900", "2026-12-04", "TBD", "TBD")]})
    cache.set("espn.scoreboard", {"dates": "20261205"}, {"events": []})
    for i in range(3, 7):  # remaining horizon days: cached empty
        d = (today + timedelta(days=i)).strftime("%Y%m%d")
        cache.set("espn.scoreboard", {"dates": d}, {"events": []})

    team_slates = {
        "2026-12-04": [ns.Game("esp-900", "2026-27", "2026-12-04", "ATL", "PHI", None, None)],
        "2026-12-05": [ns.Game("esp-901", "2026-27", "2026-12-05", "DET", "BOS", None, None)],
        "2026-12-06": [ns.Game("esp-902", "2026-27", "2026-12-06", "LAL", "GSW", None, None),
                       ns.Game("esp-902", "2026-27", "2026-12-06", "GSW", "LAL", None, None)],
    }
    monkeypatch.setattr(ns, "fetch_team_schedule_map", lambda cache, season, today: team_slates)

    class _Stub:
        def __init__(self):
            self.conn = sqlite3.connect(":memory:")
            self.conn.row_factory = sqlite3.Row
            self.conn.executescript(SCHEMA)
            self.prov: list[str] = []

        def upsert_games(self, games):
            self.conn.executemany(
                """INSERT INTO games(game_id, season, game_date, home_team, away_team,
                                     home_pts, away_pts)
                   VALUES (?,?,?,?,?,?,?)
                   ON CONFLICT(game_id) DO UPDATE SET
                     home_pts=excluded.home_pts, away_pts=excluded.away_pts""",
                [(g.game_id, g.season, g.game_date, g.home_team, g.away_team,
                  g.home_pts, g.away_pts) for g in games])
            self.conn.commit()

        def record_provenance(self, subject, note, recorded_at):
            self.prov.append(note)

    store = _Stub()
    in_window, changed, end = refresh_schedule(
        store, cache, "2026-27", today.isoformat(), window_days=4)
    rows = {r["game_id"]: dict(r) for r in store.conn.execute("SELECT * FROM games")}
    # real teams replaced the placeholder for the shared id; nothing TBD stored
    assert rows["esp-900"]["home_team"] == "ATL" and rows["esp-900"]["away_team"] == "PHI"
    assert rows["esp-901"]["home_team"] == "DET" and rows["esp-902"]["home_team"] == "LAL"
    assert len(rows) == 3
    assert all("TBD" not in (r["home_team"], r["away_team"]) for r in rows.values())
    assert changed and end == "2026-12-06"


def test_dual_wire_game_rows_dedupe():
    """The ESPN schedule wire (esp-* ids) and the LeagueGameLog backfill (NBA gids) both
    store the same real game — remaining-games and participation must count it once."""
    from fantasy_gm.data.store import Store

    store = Store(":memory:")
    store.conn.executemany(
        """INSERT INTO games(game_id, season, game_date, home_team, away_team)
           VALUES (?,?,?,?,?)""",
        [
            ("esp-e1", "2026-27", "2026-10-22", "BOS", "NYK"),
            ("0022500001", "2026-27", "2026-10-22", "BOS", "NYK"),
            ("esp-e2", "2026-27", "2026-10-24", "BOS", "NYK"),
        ],
    )
    store.conn.executemany(
        """INSERT INTO player_logs(game_id, season, game_date, player_id, player_name,
                                   team, stats_json)
           VALUES (?,?,?,?,?,?,?)""",
        [
            ("esp-e1", "2026-27", "2026-10-22", "1", "P One", "BOS", "{}"),
            ("0022500001", "2026-27", "2026-10-22", "1", "P One", "BOS", "{}"),
        ],
    )
    store.conn.commit()
    # Two real games (the 10-22 duplicate collapses), not three rows.
    assert store.remaining_games_for_team("BOS", "2026-10-21", "2026-10-25") == 2
    # Played 1 of 2 distinct scheduled dates; the duplicate row must not dilute the rate.
    assert store.participation_rate("1", "2026-10-25") == 0.5


def test_refresh_box_scores_bypasses_cache_and_reports_advance(tmp_path, monkeypatch):
    import sys
    import types

    from fantasy_gm.data.cache import RawCache
    from fantasy_gm.data.nba_source import refresh_box_scores
    from fantasy_gm.data.store import Store

    calls = {"n": 0}

    class _FakeLeagueGameLog:
        def __init__(self, **kw):
            pass

        def get_normalized_dict(self):
            calls["n"] += 1
            return {"LeagueGameLog": [
                _row(GAME_DATE="2026-10-22"),
                _row(GAME_ID="0022500001", PLAYER_ID=2, GAME_DATE="2026-10-22",
                     MATCHUP="NYK @ BOS", TEAM_ABBREVIATION="NYK"),
            ]}

    stub = types.SimpleNamespace(LeagueGameLog=_FakeLeagueGameLog)
    # Stub the parent package too: importing the real ``nba_api.stats.endpoints`` binds
    # its real submodules as attributes, which then shadow another test's sys.modules
    # stub for ``playerindex`` (seen live as a full-suite-only failure).
    endpoints_stub = types.SimpleNamespace(leaguegamelog=stub)
    monkeypatch.setitem(sys.modules, "nba_api.stats.endpoints", endpoints_stub)
    monkeypatch.setitem(sys.modules, "nba_api.stats.endpoints.leaguegamelog", stub)

    cache = RawCache(tmp_path / "cache")
    # A stale snapshot from an earlier (historical) backfill sits in the cache...
    cache.set("leaguegamelog.player", {"season": "2026-27", "player_or_team": "P"},
              {"LeagueGameLog": []})
    store = Store(":memory:")

    counts, advanced = refresh_box_scores(store, cache, "2026-27")
    # ...but refresh bypasses it (the network stub was hit) and the new logs land.
    assert calls["n"] == 1
    assert counts["logs"] == 2 and advanced
    assert store.conn.execute(
        "SELECT COUNT(*) FROM player_logs WHERE season='2026-27'").fetchone()[0] == 2

    # Re-running the identical payload stores nothing new and reports no advance —
    # and it refetched again, proving the cache never shadows the live payload.
    counts, advanced = refresh_box_scores(store, cache, "2026-27")
    assert calls["n"] == 2
    assert counts["logs"] == 2 and not advanced


def test_remaining_games_counts_unplayed_same_day_slate():
    """A game on the as_of day is remaining while unscored — once a final score lands
    it is played, leaves this count, and its box scores become the banked tally."""
    from fantasy_gm.data.store import Store

    store = Store(":memory:")
    store.conn.executemany(
        """INSERT INTO games(game_id, season, game_date, home_team, away_team)
           VALUES (?,?,?,?,?)""",
        [
            ("g1", "2026-27", "2026-10-25", "BOS", "NYK"),
            ("g2", "2026-27", "2026-10-26", "BOS", "LAL"),
        ],
    )
    store.conn.commit()
    assert store.remaining_games_for_team("BOS", "2026-10-25", "2026-10-26") == 2

    # The ESPN wire stores the final: tonight's game is played, Monday's is not.
    store.conn.execute("UPDATE games SET home_pts=110, away_pts=99 WHERE game_id='g1'")
    store.conn.commit()
    assert store.remaining_games_for_team("BOS", "2026-10-25", "2026-10-26") == 1

    # A scored duplicate row settles the real game even if an unscored twin exists.
    store.conn.execute(
        """INSERT INTO games(game_id, season, game_date, home_team, away_team)
           VALUES ('g1-twin','2026-27','2026-10-25','BOS','NYK')"""
    )
    store.conn.commit()
    assert store.remaining_games_for_team("BOS", "2026-10-25", "2026-10-26") == 1


def test_parse_espn_scoreboard_scores_only_completed_events():
    """ESPN emits score "0" on pre-game events; storing placeholders as finals made
    unscored games read as played everywhere the score is consulted."""
    raw = {"events": [
        {"id": "pre", "date": "2026-10-25T23:00Z",
         "status": {"type": {"state": "pre", "completed": False}},
         "competitions": [{"competitors": [
             {"homeAway": "home", "score": "0", "team": {"abbreviation": "UTA"}},
             {"homeAway": "away", "score": "0", "team": {"abbreviation": "LAL"}}]}]},
        {"id": "final", "date": "2026-10-24T23:00Z",
         "status": {"type": {"state": "post", "completed": True}},
         "competitions": [{"competitors": [
             {"homeAway": "home", "score": "110", "team": {"abbreviation": "BOS"}},
             {"homeAway": "away", "score": "99", "team": {"abbreviation": "NY"}}]}]},
    ]}
    games = {g.game_id: g for g in parse_espn_scoreboard(raw, "2026-27")}
    assert games["esp-pre"].home_pts is None and games["esp-pre"].away_pts is None
    assert (games["esp-final"].home_pts, games["esp-final"].away_pts) == (110, 99)


def test_espn_all_scored_reads_completion_not_score_presence():
    from fantasy_gm.data.nba_source import _espn_all_scored

    pre_game = {"events": [{"status": {"type": {"completed": False}},
                            "competitions": [{"competitors": [
                                {"score": "0"}, {"score": "0"}]}]}]}
    final = {"events": [{"status": {"type": {"completed": True}}}]}
    assert not _espn_all_scored(pre_game)
    assert _espn_all_scored(final)
