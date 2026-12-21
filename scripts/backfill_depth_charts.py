"""Fetch Rotowire's published NBA depth charts into the store (Tim's 2026-12-21 go).

The injury watch's usage re-rank reads "who actually backs whom" from this feed:
Rotowire publishes one depth chart per team — position columns (PG/SG/SF/PF/C)
with the starter first and each further slot the next man up in that column. The
watch re-ranks its same-position candidates by chart standing (direct backup
first) wherever the chart speaks, and falls back to the current-minutes ranking
wherever it is silent (no feed yet, a paywalled team, an uncharted player).

Parsing is structural and fails loud on shape change: zero charted teams, a team
whose columns do not parse, or an unknown position heading all raise rather than
store a half chart. A Rotowire subscriber paywall on a team is not a failure —
the chart simply has no rows for that team (logged-out on 2026-12-21: only five
of thirty teams charted — PHI, MIL, CHI, CLE, BOS — the rest paywalled; stable
across re-fetches), which the watch treats as chart-silent.

Player names resolve to store player ids only on an exact normalised-name match
(player_crosswalk's never-guess rule) across every logged season — an unmatched
or ambiguous name stores with an empty player_id and is reported, never guessed.

Run (daily, right before the snapshot commit — see puntgm_daily_snapshot.sh):

    python3 scripts/backfill_depth_charts.py \
        --store /Users/tim/projects/fantasy-nba-gm/data/fantasy_gm.sqlite
"""

from __future__ import annotations

import argparse
import datetime as dt
import re
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

DEFAULT_URL = "https://www.rotowire.com/basketball/depth-charts.php"
DEFAULT_STORE = "/Users/tim/projects/fantasy-nba-gm/data/fantasy_gm.sqlite"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")

_POSITIONS = {
    "Point Guard": "PG",
    "Shooting Guard": "SG",
    "Small Forward": "SF",
    "Power Forward": "PF",
    "Center": "C",
}

_TEAM_ANCHOR = re.compile(r'<a class="depth-charts__team" href="[^"]*-(\w{2,3})">')
_POS_COLUMN = re.compile(
    r'<div class="depth-charts__pos-head">([^<]+)</div>\s*'
    r'<ul class="depth-charts__pos-list">(.*?)</ul>', re.S)
_LI = re.compile(r"<li>(.*?)</li>", re.S)
_PLAYER = re.compile(r'<a href="/basketball/player/([a-z0-9-]+)-(\d+)"[^>]*>')
_INJURY = re.compile(r'<span class="depth-charts__inj">([^<]+)</span>')
# The compact <span class="hide-xs-up">T.</span> initial is mobile furniture —
# drop it BEFORE stripping tags, or every name grows a stray middle initial that
# can never match the store ("Tyrese T. Maxey" vs "Tyrese Maxey").
_XS_INITIAL = re.compile(r'<span class="hide-xs-up">[^<]*</span>')
_TAG = re.compile(r"<[^>]+>")


def league_today(now: dt.datetime | None = None) -> str:
    """Today in the store's date space: the league's ET date.

    Same kernel as backfill_matchup_stats.league_today (2026-12-14): the store's
    whole date space is ET-dated, so the feed's known_from stamp must be too —
    a stamp from the operator's clock can land a day past what the as-of reads.
    """
    now = now or dt.datetime.now(dt.timezone.utc)
    return now.astimezone(ZoneInfo("America/New_York")).date().isoformat()


def fetch_page(url: str, timeout: int = 30) -> str:
    import requests

    resp = requests.get(url, headers={"User-Agent": UA}, timeout=timeout)
    resp.raise_for_status()
    if "depth-charts" not in resp.text:
        raise RuntimeError("fetched page carries no depth-charts markup — shape changed")
    return resp.text


def _player_name(li_html: str) -> str:
    m = _PLAYER.search(li_html)
    if m is None:
        return ""
    a_start = li_html.find(m.group(0))
    a_end = li_html.find("</a>", a_start)
    if a_end < 0:
        return ""
    inner = _XS_INITIAL.sub("", li_html[a_start + len(m.group(0)):a_end])
    text = re.sub(r"\s+", " ", _TAG.sub(" ", inner)).strip()
    # ("VJ Edgecombe", not "> VJ Edgecombe": the slice starts after the whole
    # <a ...> open tag, so no attribute tail can leak into the name.)
    return text.lstrip("> ").strip() if text.startswith("> ") else text


def parse_depth_charts(html: str) -> dict[str, dict]:
    """team code → {"paywalled": bool, "columns": {position: [(rw_id, name, injury)]}}.

    Fails loud on structural shape change; a paywalled team is data, not a failure.
    """
    anchors = list(_TEAM_ANCHOR.finditer(html))
    if not anchors:
        raise RuntimeError("no team anchors found — page shape changed")
    out: dict[str, dict] = {}
    for i, m in enumerate(anchors):
        team = m.group(1).upper()
        chunk = html[m.end(): anchors[i + 1].start() if i + 1 < len(anchors) else len(html)]
        if "depth-charts__paywall-text" in chunk:
            out[team] = {"paywalled": True, "columns": {}}
            continue
        columns: dict[str, list[tuple[str, str, str]]] = {}
        for cm in _POS_COLUMN.finditer(chunk):
            head = cm.group(1).strip()
            if head not in _POSITIONS:
                raise RuntimeError(f"{team}: unknown depth-chart heading {head!r} — shape changed")
            pos = _POSITIONS[head]
            entries: list[tuple[str, str, str]] = []
            for lm in _LI.finditer(cm.group(2)):
                li = lm.group(1)
                pm = _PLAYER.search(li)
                if pm is None:
                    raise RuntimeError(f"{team}/{pos}: a chart row without a player link — shape changed")
                name = _player_name(li)
                if len(name.split(" ")) < 2:
                    raise RuntimeError(f"{team}/{pos}: unparseable player name {name!r}")
                inj = _INJURY.search(li)
                entries.append((pm.group(2), name, inj.group(1).strip() if inj else ""))
            if entries:
                columns[pos] = entries
        if not columns:
            raise RuntimeError(f"{team}: no position columns parsed — shape changed")
        out[team] = {"paywalled": False, "columns": columns}
    return out


def store_name_index(store) -> dict[str, list[str]]:
    """Normalised name → NBA player ids across EVERY logged season (not one season:
    a fringe charted player may have logged only last season)."""
    from fantasy_gm.data.player_crosswalk import normalize_name

    index: dict[str, list[str]] = {}
    for r in store.conn.execute("SELECT DISTINCT player_id, player_name FROM player_logs"):
        index.setdefault(normalize_name(r["player_name"]), []).append(r["player_id"])
    return index


def resolve_rows(parsed: dict[str, dict], index: dict[str, list[str]],
                 known_from: str) -> list[dict]:
    """Flatten the parsed chart to depth_chart rows, resolving names to store ids.

    Zero or multiple normalised-name hits stay unresolved (player_id '') — the
    never-guess rule; the engine treats an uncharted player as chart-silent.
    """
    from fantasy_gm.data.player_crosswalk import normalize_name

    rows: list[dict] = []
    for team, block in sorted(parsed.items()):
        if block["paywalled"]:
            continue
        for pos, entries in block["columns"].items():
            for slot, (rw_id, name, injury) in enumerate(entries, start=1):
                hits = index.get(normalize_name(name), [])
                rows.append({
                    "team": team,
                    "position": pos,
                    "slot": slot,
                    "player_id": hits[0] if len(hits) == 1 else "",
                    "name": name,
                    "injury": injury,
                    "known_from": known_from,
                    "source": "rotowire",
                })
    return rows


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--store", default=DEFAULT_STORE)
    ap.add_argument("--url", default=DEFAULT_URL)
    ap.add_argument("--timeout", type=int, default=30)
    args = ap.parse_args()

    from fantasy_gm.data.store import Store

    known_from = league_today()
    html = fetch_page(args.url, timeout=args.timeout)
    parsed = parse_depth_charts(html)

    paywalled = sorted(t for t, b in parsed.items() if b["paywalled"])
    if len(paywalled) == len(parsed):
        raise RuntimeError("every team's chart is paywalled — the feed is gone, refusing to store it")

    store = Store(args.store)
    index = store_name_index(store)
    rows = resolve_rows(parsed, index, known_from)
    n_saved = store.save_depth_chart(rows, known_from)

    unmatched = sorted({r["name"] for r in rows if not r["player_id"]})
    n_players = len(rows)
    n_resolved = sum(1 for r in rows if r["player_id"])
    print(f"depth charts: {len(parsed) - len(paywalled)}/{len(parsed)} teams charted "
          f"(paywalled: {', '.join(paywalled) or 'none'}), {n_players} charted players, "
          f"{n_resolved} name-resolved, known_from={known_from}")
    if unmatched:
        print(f"unmatched names (stored charted, engine treats uncharted): "
              f"{', '.join(unmatched)}")
    store.record_provenance(
        "depth-chart-feed",
        f"rotowire fetch: {len(parsed) - len(paywalled)}/{len(parsed)} teams, "
        f"{n_players} players, {n_resolved} resolved, paywalled {len(paywalled)}",
        dt.datetime.now(dt.UTC).isoformat(),
    )
    if n_saved != n_players:
        raise RuntimeError(f"saved {n_saved} rows but parsed {n_players} — insert anomaly")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
