"""Backfill team manager names (and current team names) into the store.

Yahoo masks manager nicknames behind league privacy on this league — every
endpoint answers ``--hidden--`` for ``nickname`` (teams + scoreboard, probed
2026-11-30) — so manager names come from a curator mapping the commissioner
edits: ``<data-dir>/managers.json``, an object of short team-id → display name
(``{"t.1": "Handle", ...}``). Where a Yahoo payload ever carries a visible
nickname it fills teams the mapping misses. Mapping keys may be short (``t.1``)
or full store ids; unmatched keys are reported, never fatal.

The same pass refreshes ``team_name`` when Yahoo shows a renamed team —
case-only differences are ignored (Yahoo upper-cases some displays), so a real
rename lands and a formatting quirk does not. Unknown Yahoo teams are skipped.

A missing manager name is a warning, not a failure (the scoreboard manager
column renders ``—``); a broken payload shape fails loud, like the other
backfills. Run (daily, right before the snapshot commit — see
puntgm_daily_snapshot.sh):

    python3 scripts/backfill_team_managers.py \
        --store /Users/tim/projects/fantasy-nba-gm/data/fantasy_gm.sqlite
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

DEFAULT_LEAGUE = "yahoo-478.l.25733"
DEFAULT_STORE = "/Users/tim/projects/fantasy-nba-gm/data/fantasy_gm.sqlite"
DEFAULT_DATA_DIR = "/Users/tim/projects/fantasy-nba-gm/data"
MASKED = "--hidden--"


def fetch_teams(league_key: str, token: str) -> dict:
    import requests

    url = f"https://fantasysports.yahooapis.com/fantasy/v2/league/{league_key}/teams"
    resp = requests.get(url, params={"format": "json"},
                        headers={"Authorization": f"Bearer {token}"}, timeout=30)
    if resp.status_code == 401:
        raise RuntimeError("401 from Yahoo — token expired")
    resp.raise_for_status()
    return resp.json()


def parse_teams(raw: dict) -> dict[str, dict]:
    """team_key -> {name, manager} for one league teams payload.

    Manager nicknames that Yahoo masks (``--hidden--``) read as None — a masked
    value must never overwrite a curated name.
    """
    try:
        teams = raw["fantasy_content"]["league"][1]["teams"]
    except (KeyError, IndexError, TypeError):
        raise RuntimeError("teams payload has no teams — payload shape changed")
    out: dict[str, dict] = {}
    for key, entry in teams.items():
        if not key.isdigit():
            continue
        meta = entry["team"][0]
        team_key = meta[0].get("team_key")
        name = manager = None
        for item in meta:
            if not isinstance(item, dict):
                continue
            if isinstance(item.get("name"), str):
                name = item["name"]
            mgrs = item.get("managers")
            if mgrs:
                nick = mgrs[0].get("manager", {}).get("nickname")
                if nick and nick != MASKED:
                    manager = nick
        out[team_key] = {"name": name, "manager": manager}
    if not out:
        raise RuntimeError("no teams parsed from the teams payload")
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--store", default=DEFAULT_STORE)
    ap.add_argument("--data-dir", default=DEFAULT_DATA_DIR,
                    help="where the Yahoo token files and managers.json live")
    ap.add_argument("--league", default=DEFAULT_LEAGUE,
                    help="store league id (yahoo-prefixed)")
    ap.add_argument("--skip-yahoo", action="store_true",
                    help="mapping only — no network call")
    args = ap.parse_args()

    from fantasy_gm.data.store import Store
    from fantasy_gm.data.yahoo_fetch import refresh_token_from_files

    data_dir = Path(args.data_dir)
    token_path = data_dir / "yahoo_access_token.txt"
    league_key = args.league.removeprefix("yahoo-")

    mapping_path = data_dir / "managers.json"
    mapping: dict[str, str] = {}
    if mapping_path.exists():
        loaded = json.loads(mapping_path.read_text())
        if not isinstance(loaded, dict):
            raise SystemExit(f"{mapping_path} must be an object of team-id → name")
        mapping = {str(k): str(v) for k, v in loaded.items()}

    store = Store(args.store)
    remote: dict[str, dict] = {}
    if not args.skip_yahoo:
        token = token_path.read_text().strip()
        try:
            raw = fetch_teams(league_key, token)
        except RuntimeError as exc:
            if "401" not in str(exc):
                raise
            token = refresh_token_from_files(
                token_path=token_path,
                pkce_path=data_dir / "yahoo_pkce.json",
                secret_path=data_dir / "yahoo_token.json")
            raw = fetch_teams(league_key, token)
        remote = parse_teams(raw)

    # Curator mapping wins; a visible Yahoo nickname fills the rest. Keys resolve
    # through the store's team-id resolver (short ``t.1`` or full ids both work).
    managers: dict[str, str] = {}
    for key, name in mapping.items():
        tid = store.resolve_team_id(args.league, key)
        if tid is None:
            print(f"managers.json: {key!r} matches no team in {args.league} — skipped")
            continue
        managers[tid] = name
    for team_key, info in remote.items():
        if info["manager"] and team_key not in managers:
            managers[team_key] = info["manager"]

    renames = 0
    for team_key, info in remote.items():
        if not info["name"]:
            continue
        rows = store.conn.execute(
            "SELECT team_name FROM teams WHERE league_id=? AND team_id=?",
            (args.league, team_key)).fetchall()
        if rows and rows[0][0].casefold() != info["name"].casefold():
            store.add_team(args.league, team_key, info["name"])
            renames += 1
            print(f"team rename: {team_key} → {info['name']!r}")

    named = store.set_team_managers(args.league, managers)
    stored = store.team_managers(args.league)
    stored_teams = {tid for tid, m in stored.items() if m}
    unnamed = sorted(set(stored) - stored_teams)
    print(f"managers: named {len(stored_teams)}/{len(stored)} teams "
          f"(mapping {len(mapping)}, yahoo-visible "
          f"{sum(1 for i in remote.values() if i['manager'])}, "
          f"renames {renames})")
    if unnamed:
        print(f"unnamed (render as —): {unnamed}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
