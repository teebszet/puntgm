"""Backfill Yahoo's official weekly team totals into the store.

The league scoreboard endpoint's ``team_stats`` are the platform-scored ground
truth for a matchup week — for the live week they are the running totals, so the
scoreboard serves actuals there too, never a projection (Tim, 2026-12-04). Our
player-log banked tallies drift from them when a wire move posts after the
morning lineup read (known 2026-11-23 class: week 5 read 4-5 for Tim's team
while Yahoo scored it 2-7), so the all-pairs scoreboard matrix prefers these
actuals for every week and uses the store tally only as a labelled fallback.

Idempotent: every week that has started is re-fetched and upserted (INSERT OR
REPLACE), so re-running converges — the live week's totals advance each daily
run as games play out, then freeze once the week completes. Only weeks with
``period_start <= today`` are fetched (future weeks don't exist yet; ``today``
is the league's ET date — see ``league_today``). Fails
loud: a week whose teams are missing any scoring category aborts the run rather
than storing a partial board of record.

Run (daily, right before the snapshot commit — see puntgm_daily_snapshot.sh):

    python3 scripts/backfill_matchup_stats.py \
        --store /Users/tim/projects/fantasy-nba-gm/data/fantasy_gm.sqlite
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

DEFAULT_LEAGUE = "yahoo-478.l.25733"
DEFAULT_STORE = "/Users/tim/projects/fantasy-nba-gm/data/fantasy_gm.sqlite"
DEFAULT_DATA_DIR = "/Users/tim/projects/fantasy-nba-gm/data"

# Yahoo's scoreboard team_stats use their own id scheme (NOT the standard
# player-stat table): 9004003 carries "FGM/FGA" and 9007006 "FTM/FTA" as combined
# strings, the rates sit at 5/8, and the counting cats at 10/12/15-19. Mapping read
# off the live week-5 payload 2026-11-27; the matrix only needs the 9 comparable
# cats, so the component ids are left unmapped.
STAT_ID_TO_CAT = {
    "5": "fg_pct", "8": "ft_pct",
    "10": "fg3m", "12": "pts", "15": "reb", "16": "ast",
    "17": "stl", "18": "blk", "19": "tov",
}
REQUIRED_CATS = ("pts", "reb", "ast", "stl", "blk", "fg3m", "tov", "fg_pct", "ft_pct")
RATE_CATS = ("fg_pct", "ft_pct")


def league_today(now: dt.datetime | None = None) -> str:
    """Today in the store's date space: the league's ET date.

    The store's whole date space — ``player_logs.game_date``, the matchups
    calendar's ``period_start``/``period_end`` (Yahoo's own calendar for this US
    league) and the snapshot freshness cert — is ET-dated, so the week gate
    ("has ``period_start`` arrived?") and the ``known_from`` stamp must use the
    same clock. The stamp feeds ``snapshot_as_of``'s max() against the
    box-derived date (``MAX(game_date) + 1``, an ET date), so a stamp from any
    other timezone can jump past a game day the league hasn't finished playing:
    2026-12-14 live, the 02:00 HKT midday run (= 13:00 ET Sunday) stamped
    ``known_from=2026-12-14`` with ``date.today()`` (the Mac's HKT date) while
    week 7 (2026-11-30 → 2026-12-13) was still playing its final Sunday slate —
    the tools then served week 8 as the live matchup (Tim's report, 2026-12-14).
    ET, not UTC, because the two diverge 19:00–24:00 ET and a manual snapshot
    push can land in that window.
    """
    instant = now if now is not None else dt.datetime.now(dt.timezone.utc)
    return instant.astimezone(ZoneInfo("America/New_York")).date().isoformat()


def fetch_scoreboard(league_key: str, week: int, token: str) -> dict:
    import requests

    url = f"https://fantasysports.yahooapis.com/fantasy/v2/league/{league_key}/scoreboard;week={week}"
    resp = requests.get(url, params={"format": "json"},
                        headers={"Authorization": f"Bearer {token}"}, timeout=30)
    if resp.status_code == 401:
        raise RuntimeError("401 from Yahoo — token expired")
    resp.raise_for_status()
    return resp.json()


def parse_team_stats(raw: dict) -> dict[str, dict[str, float]]:
    """team_key -> {cat: value} for one week's scoreboard payload."""
    try:
        matchups = raw["fantasy_content"]["league"][1]["scoreboard"]["0"]["matchups"]
    except (KeyError, IndexError, TypeError):
        raise RuntimeError("scoreboard payload has no matchups — payload shape changed")
    out: dict[str, dict[str, float]] = {}
    for key, entry in matchups.items():
        if not key.isdigit():
            continue
        teams = entry["matchup"]["0"]["teams"]
        for i in ("0", "1"):
            team = teams[i]["team"]
            team_key = team[0][0]["team_key"]
            stats_block = team[1].get("team_stats", {}).get("stats", {})
            entries = stats_block.values() if isinstance(stats_block, dict) else stats_block
            values: dict[str, float] = {}
            for item in entries:
                st = item.get("stat", item) if isinstance(item, dict) else {}
                cat = STAT_ID_TO_CAT.get(str(st.get("stat_id")))
                if cat is None or st.get("value") is None:
                    continue
                v = float(st["value"])
                if cat in RATE_CATS and v > 1.0:  # Yahoo sometimes answers in percent
                    v = v / 100.0
                values[cat] = v
            missing = [c for c in REQUIRED_CATS if c not in values]
            if missing:
                raise RuntimeError(
                    f"{team_key}: missing categories {missing} — refusing to store a "
                    f"partial board (stat ids mapped: {sorted(STAT_ID_TO_CAT)})")
            out[team_key] = values
    if not out:
        raise RuntimeError("no teams parsed from the scoreboard payload")
    return out


# Yahoo's scoreboard carries the makes/attempts behind its fg%/ft% as combined
# "m/a" strings (id scheme above): 9004003 = FGM/FGA, 9007006 = FTM/FTA. The
# Matchup tab's actuals banked base needs the components — a rate alone can't be
# combined with projected remaining makes/attempts (A8's ratio math, 2026-12-06).
COMPONENT_STATS = {"9004003": ("fgm", "fga"), "9007006": ("ftm", "fta")}
PROGRESS_KEYS = ("completed", "live", "remaining")


def parse_team_progress(raw: dict) -> dict[str, dict]:
    """team_key -> {completed, live, remaining, fgm, fga, ftm, fta} for one week's
    scoreboard payload, from ``team_remaining_games`` and the combined rate strings.
    A key may be absent/None when Yahoo omits it — the Matchup tab treats a missing
    component as not-usable and falls back to the store tally, so this parser never
    fails loud; the 9-cat totals parser above remains the fail-loud board of record.
    """
    try:
        matchups = raw["fantasy_content"]["league"][1]["scoreboard"]["0"]["matchups"]
    except (KeyError, IndexError, TypeError):
        raise RuntimeError("scoreboard payload has no matchups — payload shape changed")
    out: dict[str, dict] = {}
    for key, entry in matchups.items():
        if not key.isdigit():
            continue
        teams = entry["matchup"]["0"]["teams"]
        for i in ("0", "1"):
            team = teams[i]["team"]
            team_key = team[0][0]["team_key"]
            detail = team[1]
            prog: dict = {}
            counter = detail.get("team_remaining_games", {}).get("total", {})
            if isinstance(counter, dict):
                prog["completed"] = counter.get("completed_games")
                prog["live"] = counter.get("live_games")
                prog["remaining"] = counter.get("remaining_games")
            stats_block = detail.get("team_stats", {}).get("stats", {})
            entries = stats_block.values() if isinstance(stats_block, dict) else stats_block
            for item in entries:
                st = item.get("stat", item) if isinstance(item, dict) else {}
                pair = COMPONENT_STATS.get(str(st.get("stat_id")))
                if pair and isinstance(st.get("value"), str) and "/" in st["value"]:
                    makes, atts = st["value"].split("/", 1)
                    try:
                        prog[pair[0]] = float(makes)
                        prog[pair[1]] = float(atts)
                    except ValueError:
                        pass
            out[team_key] = prog
    if not out:
        raise RuntimeError("no teams parsed from the scoreboard payload")
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--store", default=DEFAULT_STORE)
    ap.add_argument("--data-dir", default=DEFAULT_DATA_DIR,
                    help="where the Yahoo token files live")
    ap.add_argument("--league", default=DEFAULT_LEAGUE,
                    help="store league id (yahoo-prefixed)")
    ap.add_argument("--today", default=None,
                    help="override today (league/ET date) — weeks with start ≤ it backfill")
    args = ap.parse_args()

    from fantasy_gm.data.store import Store
    from fantasy_gm.data.yahoo_fetch import refresh_token_from_files

    data_dir = Path(args.data_dir)
    token_path = data_dir / "yahoo_access_token.txt"
    league_key = args.league.removeprefix("yahoo-")
    today = args.today or league_today()

    store = Store(args.store)
    periods = [p for p in store.matchup_periods(args.league) if p["start"] <= today]
    if not periods:
        print(f"no started weeks as of {today}; nothing to backfill")
        return 0

    token = token_path.read_text().strip()
    refreshed = False
    stored_teams = 0
    for period in periods:
        week = period["week"]
        try:
            raw = fetch_scoreboard(league_key, week, token)
        except RuntimeError as exc:
            if refreshed or "401" not in str(exc):
                raise
            token = refresh_token_from_files(
                token_path=token_path,
                pkce_path=data_dir / "yahoo_pkce.json",
                secret_path=data_dir / "yahoo_token.json")
            refreshed = True
            raw = fetch_scoreboard(league_key, week, token)
        stats = parse_team_stats(raw)
        for team_key, values in sorted(stats.items()):
            store.add_matchup_team_stats(args.league, week, team_key, values, today)
            stored_teams += 1
        progress = parse_team_progress(raw)
        for team_key in sorted(progress):
            prog = progress[team_key]
            if all(prog.get(k) is not None for k in PROGRESS_KEYS) and all(
                    prog.get(k) is not None for k in ("fgm", "fga", "ftm", "fta")):
                store.add_matchup_week_progress(
                    args.league, week, team_key,
                    int(prog["completed"]), int(prog["live"]), int(prog["remaining"]),
                    prog["fgm"], prog["fga"], prog["ftm"], prog["fta"], today)
            else:
                missing = {k: prog.get(k) for k in PROGRESS_KEYS
                           + ("fgm", "fga", "ftm", "fta")}
                print(f"WARN week {week} {team_key}: progress/components incomplete "
                      f"{missing} — the Matchup tab keeps the store tally for this team")
        line = " · ".join(
            f"{k.removeprefix(league_key + '.')} "
            f"{values['pts']:.0f}p {values['reb']:.0f}r {values['ast']:.0f}a "
            f"{values['stl']:.0f}s {values['blk']:.0f}b {values['fg3m']:.0f}t "
            f"{values['tov']:.0f}to {values['fg_pct']:.3f}/{values['ft_pct']:.3f}"
            for k, values in sorted(stats.items()))
        print(f"week {week} ({period['start']}→{period['end']}) "
              f"{len(stats)} teams: {line}")

    print(f"stored {stored_teams} team-weeks across {len(periods)} weeks "
          f"(known_from {today})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
