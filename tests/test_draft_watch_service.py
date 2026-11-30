"""Draft-watch service plumbing: arm-time state reset, trigger validation, watcher cleanup.

The 2026-10-08 bug this pins down: arming a new draft id left the previous draft's
picks on the page because (a) nothing reset the state file between drafts and (b)
launchd killed every nohup-spawned watcher before its first write (the runner exits
and, without AbandonProcessGroup/setsid, takes its process group with it). The arm
contract tested here: arm == kill watchers + fresh 'armed' state, always.
"""

from __future__ import annotations

import importlib.resources
import importlib.util
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

SERVICE = Path(__file__).resolve().parents[1] / "scripts" / "draft_watch_service.py"


def _load_service():
    spec = importlib.util.spec_from_file_location("draft_watch_service", SERVICE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def svc():
    return _load_service()


def _old_state(tmp_path: Path) -> Path:
    """A state file that looks like the previous draft: 153 picks, stopped."""
    state = tmp_path / "serve_state.json"
    state.write_text(json.dumps({
        "version": 1, "league": "478.l.2654071", "seat": 1, "interval_s": 15.0,
        "status": "stopped", "pick_count": 153,
        "picks": [{"number": 1, "seat": 1, "player_id": "203999", "name": "Nikola Jokic"}],
        "issues": ["something"], "events": [{"at": "05:57:08", "text": "old"}],
        "recommendation": {"candidates": ["x"]}, "error": None,
        "watcher_pid": None, "heartbeat_at": "2026-10-08T05:57:08Z",
    }))
    return state


def _dummy_watcher() -> subprocess.Popen:
    """A process whose cmdline contains the watcher marker (but does nothing)."""
    return subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(120)",
         "draft_watch_service.py", "watch"])


def _wait_pgrep(pid: int, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        out = subprocess.run(["pgrep", "-f", "draft_watch_service.py watch"],
                             capture_output=True, text=True)
        if str(pid) in out.stdout.split():
            return
        time.sleep(0.1)
    pytest.fail(f"dummy watcher {pid} never became visible to pgrep")


# --- reset_state -------------------------------------------------------------------


def test_reset_state_clears_previous_draft(svc, tmp_path):
    state = _old_state(tmp_path)
    out = svc.reset_state(state, "478.l.99999", 3, 30)
    assert out["league"] == "478.l.99999"
    assert out["seat"] == 3 and out["interval_s"] == 30.0
    assert out["status"] == "armed"
    assert out["picks"] == [] and out["pick_count"] == 0
    assert out["issues"] == [] and out["recommendation"] is None
    assert out["error"] is None and out["watcher_pid"] is None
    assert "armed" in out["events"][-1]["text"]
    on_disk = json.loads(state.read_text())
    assert on_disk["picks"] == [] and on_disk["league"] == "478.l.99999"


def test_reset_state_records_scheduled_start(svc, tmp_path):
    state = tmp_path / "serve_state.json"
    out = svc.reset_state(state, "478.l.99999", 1, 15, start_utc="2026-10-09T01:30")
    assert out["start_utc"] == "2026-10-09T01:30"
    assert "2026-10-09T01:30" in out["events"][-1]["text"]


# --- handle_trigger ----------------------------------------------------------------


def test_handle_trigger_rejects_bad_params(svc, tmp_path):
    state = tmp_path / "serve_state.json"
    cases = [
        {"league": ""}, {"league": "478"},
        {"league": "478.l.99999", "seat": "13"},
        {"league": "478.l.99999", "interval": "3"},
        {"league": "478.l.99999", "start": "tomorrow"},
    ]
    for params in cases:
        code, payload = svc.handle_trigger(params, state)
        assert code == 400 and not payload["ok"], params
        assert not state.exists()  # nothing armed on a rejected arm


def test_handle_trigger_arms_and_resets(svc, tmp_path, monkeypatch):
    # The sweep must be stubbed here: the real kill_watchers pgreps the whole machine,
    # and on draft day 2026-10-17 this test found and killed the LIVE production
    # watcher. The suite may only ever signal the dummies it spawned itself.
    swept: list[Path] = []
    monkeypatch.setattr(svc, "kill_watchers", lambda sf: swept.append(sf) or [])
    state = _old_state(tmp_path)
    code, payload = svc.handle_trigger(
        {"league": "478.l.99999", "seat": "5", "interval": "15", "start": ""},
        state)
    assert code == 200 and payload["ok"]
    assert payload["killed_watchers"] == []
    assert swept, "arm must still run the watcher sweep"
    trigger = json.loads((tmp_path / "trigger.json").read_text())
    assert trigger["league"] == "478.l.99999" and trigger["seat"] == 5
    on_disk = json.loads(state.read_text())
    assert on_disk["status"] == "armed"
    assert on_disk["picks"] == [] and on_disk["pick_count"] == 0
    assert on_disk["seat"] == 5


def test_handle_trigger_keeps_start_utc(svc, tmp_path, monkeypatch):
    monkeypatch.setattr(svc, "kill_watchers", lambda sf: [])  # never sweep the machine
    state = tmp_path / "serve_state.json"
    code, _ = svc.handle_trigger(
        {"league": "478.l.99999", "seat": "1", "interval": "15",
         "start": "2026-10-09T01:30"}, state)
    assert code == 200
    assert json.loads(state.read_text())["start_utc"] == "2026-10-09T01:30"


# --- kill_watchers -----------------------------------------------------------------


def test_kill_watchers_terminates_recorded_pid(svc, tmp_path):
    dummy = _dummy_watcher()
    try:
        _wait_pgrep(dummy.pid)
        state = tmp_path / "serve_state.json"
        state.write_text(json.dumps({"watcher_pid": dummy.pid}))
        killed = svc.kill_watchers(state, grace=1.0)
        assert dummy.pid in killed
        assert dummy.wait(timeout=5) is not None
    finally:
        if dummy.poll() is None:
            dummy.kill()
            dummy.wait(timeout=5)


def test_kill_watchers_finds_unrecorded_watcher_via_pgrep(svc, tmp_path):
    dummy = _dummy_watcher()
    try:
        _wait_pgrep(dummy.pid)
        state = tmp_path / "serve_state.json"
        state.write_text(json.dumps({"watcher_pid": None}))
        killed = svc.kill_watchers(state, grace=1.0)
        assert dummy.pid in killed
        assert dummy.wait(timeout=5) is not None
    finally:
        if dummy.poll() is None:
            dummy.kill()
            dummy.wait(timeout=5)


def test_kill_watchers_spares_lookalike_and_stale_pids(svc, tmp_path):
    lookalike = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    try:
        state = tmp_path / "serve_state.json"
        # lookalike has no marker in its cmdline and the stale pid never existed;
        # neither may be signalled, and neither may crash the sweep.
        state.write_text(json.dumps({"watcher_pid": 999_999_999}))
        killed = svc.kill_watchers(state, grace=0.2)
        assert killed == []
        assert lookalike.poll() is None  # still running
    finally:
        if lookalike.poll() is None:
            lookalike.kill()
            lookalike.wait(timeout=5)


def test_kill_watchers_tolerates_missing_or_garbled_state(svc, tmp_path):
    assert svc.kill_watchers(tmp_path / "does_not_exist.json", grace=0.1) == []
    garbled = tmp_path / "garbled.json"
    garbled.write_text("{not json")
    assert svc.kill_watchers(garbled, grace=0.1) == []


def test_ensure_watch_page_writes_packaged_page_when_missing(svc, tmp_path):
    state = tmp_path / "serve_state.json"
    written = svc.ensure_watch_page(state)
    assert written == str(tmp_path / "index.html")
    src = importlib.resources.files("fantasy_gm.draft").joinpath("watch_page.html")
    assert (tmp_path / "index.html").read_text(encoding="utf-8") == src.read_text(encoding="utf-8")


def test_ensure_watch_page_never_overwrites_a_deployed_page(svc, tmp_path):
    page = tmp_path / "index.html"
    page.write_text("<html>deployed copy</html>", encoding="utf-8")
    assert svc.ensure_watch_page(tmp_path / "serve_state.json") is None
    assert page.read_text(encoding="utf-8") == "<html>deployed copy</html>"


def test_nba_roster_moves_wire(svc, tmp_path, monkeypatch):
    """The NBA wire (Tim's three-source ask, 2026-10-15) must fetch FRESH — a wire that
    re-reads a cached capture never sees a draft-night move — and diff against the
    roster the store knew at the refresh date, storing moves as nba-source events.
    Since 9.11 it also FOLDS the move into pricing: the forward-roster rows the minutes
    model reads are rewritten dated today, so the rebuilt board ranks the player on his
    new team."""
    from fantasy_gm.data import player_index as pi_mod
    from fantasy_gm.data.cache import RawCache
    from fantasy_gm.data.store import Store
    from fantasy_gm.models import ForwardRoster

    store = Store(":memory:")
    store.add_forward_roster([ForwardRoster("101", "2026-27", "BOS", 1, "2026-10-01")])

    seen: dict[str, object] = {}

    def fake_fetch(season, cache, refresh=False):
        seen["season"], seen["refresh"] = season, refresh
        return [{
            "PERSON_ID": 101, "PLAYER_FIRST_NAME": "Moved", "PLAYER_LAST_NAME": "Guy",
            "TEAM_ABBREVIATION": "DAL", "POSITION": "F", "ROSTER_STATUS": 1.0,
        }]

    monkeypatch.setattr(pi_mod, "_fetch_rows", fake_fetch)
    new, rows, folded = svc.nba_roster_moves(store, "2026-10-15", RawCache(tmp_path), "2026-27")
    assert seen["season"] == "2026-27" and seen["refresh"] is True
    assert rows == 1 and new == 1
    ev = store.conn.execute("SELECT source, kind, headline FROM news_events").fetchone()
    assert ev["source"] == "nba" and ev["kind"] == "roster-move"
    assert "BOS -> DAL" in ev["headline"]
    # the fold: the pricing surface now reads the new team, dated the fold day
    assert folded == 1
    row = store.forward_roster_asof("101", "2026-27", "2026-10-15")
    assert row.team == "DAL" and row.known_from == "2026-10-15"
    # re-diffing an unchanged league is a no-op (identity-keyed news rows, and the fold
    # re-reads its own rows and writes nothing)
    new2, _rows2, folded2 = svc.nba_roster_moves(store, "2026-10-15", RawCache(tmp_path), "2026-27")
    assert new2 == 0 and folded2 == 0


def test_matchup_calendar_refresh_respans_week(svc, tmp_path, monkeypatch):
    """Yahoo re-spans matchup weeks around NBA-Cup breaks — live 2026-11-30 week 7
    stretched Nov 30..Dec 6 to Nov 30..Dec 13 while the store kept the 7-day form,
    under-pricing every game keyed to period_end. The calendar wire must heal the
    span league-wide (every team's row for the period), stay silent on an unchanged
    re-run, and refresh the token once on a 401."""
    from fantasy_gm.data import yahoo_fetch as yf
    from fantasy_gm.data.store import Store
    from fantasy_gm.models import Matchup
    league = "yahoo-478.l.25733"
    store = Store(":memory:")
    for tid in ("8", "9", "10", "11"):
        store.add_team(league, tid, f"Team {tid}")
    store.add_matchup(Matchup(league, 7, "2026-11-30", "2026-12-06", f"{league}.t.8", f"{league}.t.9"))
    store.add_matchup(Matchup(league, 7, "2026-11-30", "2026-12-06", f"{league}.t.10", f"{league}.t.11"))
    store.add_matchup(Matchup(league, 8, "2026-12-07", "2026-12-13", f"{league}.t.8", f"{league}.t.9"))

    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "yahoo_access_token.txt").write_text("tok1\n")

    calls: list[str] = []
    spans = {7: ("2026-11-30", "2026-12-13"), 8: ("2026-12-14", "2026-12-20")}

    def fake_fetch(league_key, team_id, token, save_path=None):
        calls.append((league_key, team_id, token))
        assert team_id == "10"  # lowest stored team id (lexicographic) is the source
        return spans

    monkeypatch.setattr(yf, "fetch_team_matchup_calendar", fake_fetch)
    lines, changed = svc.yahoo_matchup_calendar_refresh(store, league, "2026-11-30")
    assert changed
    assert any("week 7" in ln for ln in lines)
    rows = store.conn.execute(
        "SELECT DISTINCT period_end FROM matchups WHERE league_id=? AND period_index=7",
        (league,)).fetchall()
    assert [r["period_end"] for r in rows] == ["2026-12-13"]
    # league-wide: BOTH matchups for the period healed
    assert store.conn.execute(
        "SELECT COUNT(*) FROM matchups WHERE league_id=? AND period_index=7 "
        "AND period_end='2026-12-13'", (league,)).fetchone()[0] == 2
    # unchanged re-run: silent, no change
    lines2, changed2 = svc.yahoo_matchup_calendar_refresh(store, league, "2026-11-30")
    assert not changed2 and lines2 == []


def test_matchup_calendar_refresh_token_401(svc, tmp_path, monkeypatch):
    """A 401 refreshes the token once (persisted rotation) and retries."""
    from fantasy_gm.data import yahoo_fetch as yf
    from fantasy_gm.data.store import Store
    from fantasy_gm.models import Matchup

    league = "yahoo-478.l.25733"
    store = Store(":memory:")
    store.add_team(league, "8", "Team 8")
    store.add_matchup(Matchup(league, 7, "2026-11-30", "2026-12-06", f"{league}.t.8", f"{league}.t.9"))
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "yahoo_access_token.txt").write_text("expired\n")

    attempts: list[str] = []

    def fake_fetch(league_key, team_id, token, save_path=None):
        attempts.append(token)
        if token == "expired":
            raise RuntimeError("401 from Yahoo — token expired")
        return {7: ("2026-11-30", "2026-12-13")}

    monkeypatch.setattr(yf, "fetch_team_matchup_calendar", fake_fetch)
    monkeypatch.setattr(yf, "refresh_token_from_files", lambda **k: "fresh")
    lines, changed = svc.yahoo_matchup_calendar_refresh(store, league, "2026-11-30")
    assert changed and attempts == ["expired", "fresh"]
    assert store.conn.execute(
        "SELECT period_end FROM matchups WHERE league_id=? AND period_index=7",
        (league,)).fetchone()["period_end"] == "2026-12-13"
