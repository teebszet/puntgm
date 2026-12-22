"""Fetch the NBA depth charts the injury watch re-ranks by (Tim's 2026-12-21 go,
widened 2026-12-23 to full coverage).

The injury watch's usage re-rank reads "who actually backs whom" from this feed:
a depth chart orders each NBA position's rotation — the starter first, then each
further slot the next man up in that chain. The watch re-ranks its
same-position candidates by chart standing (direct backup first) wherever the
chart speaks, and falls back to the current-minutes ranking wherever it is
silent (no feed yet, an uncharted player).

Two sources, first one wins (``--source``):

- ``nbadepthcharts.com`` (default, Tim's 2026-12-23 "yes do it") — all thirty
  teams on one public page, tier-major tables (Starters / 2nd String / 3rd
  String / Other) where a cell's position list puts the player in every listed
  position's chain, and a long-term injured player sits IN PLACE at his natural
  slot — the chain order is the live rotation, which is exactly the layout the
  watch's distance logic reads. Injury markers ride as flags: struck-through
  (Long-Term) → OFS, the injured red → Out, the day-to-day class → Ques.
- ``rotowire.com`` (fallback) — paywalled for 25 of 30 teams logged out
  (2026-12-21: only PHI, MIL, CHI, CLE, BOS charted; stable across re-fetches),
  so it is the fallback when nbadepthcharts fetch or parse fails, not the
  default. Its flags ('', Prob, Ques, Doubt, Out, OFS) are the vocabulary the
  engine reads; the nbadepthcharts mapping reuses it.

Parsing is structural and fails loud on shape change: a wrong team-card count,
a team whose table does not chunk, an unknown position token, or an empty
position chain all raise rather than store a half chart. A paywalled Rotowire
team is data, not a failure. Parsed team codes must exist in the store's games
table before anything stores (the code map must never drift from the store's
abbr space silently).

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
from html import unescape as _unescape
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

DEFAULT_URL = "https://www.rotowire.com/basketball/depth-charts.php"
NDC_DEFAULT_URL = "https://nbadepthcharts.com/"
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


# --- nbadepthcharts.com source (2026-12-23) --------------------------------
# One public page, thirty team cards. Each card stamps its team with an ESPN
# CDN logo whose code is the team key; ESPN's code differs from the store's
# abbr for six teams, the rest map 1:1 by uppercasing. main() refuses to store
# any parsed code the store's games table does not carry, so this map can
# never drift from the store's abbr space silently.
_NDC_CODE_TO_ABBR = {"gs": "GSW", "no": "NOP", "ny": "NYK", "sa": "SAS",
                     "utah": "UTA", "wsh": "WAS"}
_NDC_CARD = re.compile(r'<div class="team-card" id="team-[a-z0-9-]+">')
_NDC_LOGO = re.compile(r"teamlogos/nba/500/([a-z]{2,4})\.png")
_NDC_TABLE_OPEN = '<table class="dc-table">'
_NDC_TIERS = ("Starters", "2nd String", "3rd String", "Other")
_NDC_TIER_HEAD = re.compile(r'<th colspan="4"[^>]*>([^<]+)</th>')
_NDC_ROW = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S)
_NDC_TD = re.compile(r"<td\b([^>]*)>(.*?)</td>", re.S)
_NDC_COLSPAN = re.compile(r'colspan="(\d+)"')
# The (52)-style suffix lives in a span nested INSIDE dc-name, so strip it
# before the name-span match — a non-greedy name match would otherwise stop at
# the nested span's close tag and leave the suffix in the name.
_NDC_NAME_SPAN = re.compile(r'<span class="dc-name[^"]*"[^>]*>(.*?)</span>', re.S)
_NDC_DRAFT_NUM = re.compile(r'<span class="dc-draft-num">[^<]*</span>')
_NDC_POSITIONS = ("PG", "SG", "SF", "PF", "C")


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


def fetch_ndc_page(url: str, timeout: int = 30) -> str:
    import requests

    resp = requests.get(url, headers={"User-Agent": UA}, timeout=timeout)
    resp.raise_for_status()
    if "team-card" not in resp.text:
        raise RuntimeError("fetched page carries no team cards — shape changed")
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


def _ndc_positions(cell_text: str) -> list[str] | None:
    """A dc-pos cell's position list, or None on a token the site invented.

    Cells read 'C/PF' — the player fills every listed position's chain. One live
    cell (2026-12-23) jams two positions as 'SGPF'; known two-letter codes
    decompose deterministically from the left, so the jam is data, not shape.
    A token no decomposition covers (e.g. a renamed position) returns None —
    the caller fails loud rather than chart a wrong chain.
    """
    out: list[str] = []
    for tok in (t.strip() for t in cell_text.split("/")):
        if not tok:
            continue
        if tok in _NDC_POSITIONS:
            out.append(tok)
            continue
        rest, got = tok, []
        while rest:
            for pos in _NDC_POSITIONS:
                if rest.startswith(pos):
                    got.append(pos)
                    rest = rest[len(pos):]
                    break
            else:
                return None
        out.extend(got)
    return out


def _ndc_cell_name(td_html: str) -> str | None:
    """The dc-name span's text, '' when the cell carries no name span (the
    caller fails loud), None for an OPEN roster-slot placeholder.

    'OPEN Standard' / 'OPEN 2-WAY' cells are unfilled roster spots, not players
    (2026-12-23 page: 15 of them) — skip, never chart. HTML entities ('Kel&#x27;el
    Ware') unescape so names match the store.
    """
    text = re.sub(r"\s+", " ", _TAG.sub(" ", td_html)).strip()
    if text.upper().startswith("OPEN"):
        return None
    stripped = _NDC_DRAFT_NUM.sub("", td_html)
    nm = _NDC_NAME_SPAN.search(stripped)
    if nm is None:
        return ""
    return re.sub(r"\s+", " ", _TAG.sub(" ", nm.group(1))).strip()


def parse_nbadepth_charts(page_html: str, *, expected_teams: int = 30) -> dict[str, dict]:
    """team abbr → {"paywalled": False, "columns": {position: [("", name, flag)]}}.

    Same block shape parse_depth_charts returns, so resolve_rows is shared. The
    site is tier-major: one 16-cell grid row carries four tiers × (Pos, Player,
    MPG, GP), a filler '--' cell spans the tail of an exhausted tier, and a
    long-term injured player sits IN PLACE at his natural slot — so each
    position's chain, read tier by tier then row by row, is the live rotation.
    Fails loud on shape change: a wrong team-card count, a missing logo or
    table, unknown tier headings, a row that does not chunk by four, an unknown
    position token, a cell with no name, or an empty position chain.
    (``expected_teams`` exists for the tests' two-card fixture; the daily run
    leaves it at 30.)
    """
    starts = [m.start() for m in _NDC_CARD.finditer(page_html)]
    if len(starts) != expected_teams:
        raise RuntimeError(
            f"expected {expected_teams} team cards, found {len(starts)} — page shape changed")
    bounds = starts + [len(page_html)]
    out: dict[str, dict] = {}
    for i in range(len(starts)):
        seg = page_html[bounds[i]:bounds[i + 1]]
        lm = _NDC_LOGO.search(seg)
        if lm is None:
            raise RuntimeError(f"team card {i}: no ESPN logo code — shape changed")
        abbr = _NDC_CODE_TO_ABBR.get(lm.group(1), lm.group(1).upper())
        t = seg.find(_NDC_TABLE_OPEN)
        if t < 0:
            raise RuntimeError(f"{abbr}: no depth-chart table — shape changed")
        table = seg[t:seg.find("</table>", t)]
        heads = _NDC_TIER_HEAD.findall(table)
        if tuple(heads) != _NDC_TIERS:
            raise RuntimeError(f"{abbr}: unexpected tier headings {heads} — shape changed")
        sub_end = table.find("</tr>", table.find('class="dc-subhead"'))
        if sub_end < 0:
            raise RuntimeError(f"{abbr}: no column subhead row — shape changed")
        body = table[sub_end + len("</tr>"):]
        tiers: list[list[tuple[list[str], str, str]]] = [[] for _ in _NDC_TIERS]
        for row_no, rm in enumerate(_NDC_ROW.finditer(body), start=1):
            units: list[tuple[str, str]] = []
            for attrs, inner in _NDC_TD.findall(rm.group(1)):
                cm = _NDC_COLSPAN.search(attrs)
                for _ in range(int(cm.group(1)) if cm else 1):
                    units.append((attrs, inner))
            if len(units) % 4 or len(units) > 16:
                raise RuntimeError(
                    f"{abbr} row {row_no}: {len(units)} cells do not chunk by four — shape changed")
            for tier in range(len(units) // 4):
                pos_attrs, pos_inner = units[tier * 4]
                nm_attrs, nm_inner = units[tier * 4 + 1]
                if "dc-pos" not in pos_attrs:
                    raise RuntimeError(
                        f"{abbr} row {row_no}: expected a dc-pos cell first — shape changed")
                pos_text = re.sub(r"\s+", " ", _TAG.sub(" ", pos_inner)).strip()
                plist = _ndc_positions(pos_text) if pos_text else []
                if "dc-empty" in nm_attrs:
                    if plist:
                        raise RuntimeError(
                            f"{abbr} row {row_no}: a '--' filler carries positions — shape changed")
                    continue
                if plist is None:
                    raise RuntimeError(
                        f"{abbr} row {row_no}: unknown position token {pos_text!r} — shape changed")
                name = _ndc_cell_name(nm_inner)
                if name is None:
                    continue  # OPEN roster-slot placeholder, not a player
                if not name:
                    raise RuntimeError(
                        f"{abbr} row {row_no}: a player cell without a dc-name span — shape changed")
                if len(name.split()) < 2:
                    raise RuntimeError(f"{abbr} row {row_no}: unparseable player name {name!r}")
                name = _unescape(name)
                if "dc-strike" in nm_inner:
                    flag = "OFS"      # the legend's Long-Term: struck through
                elif "background: #b91c1c" in nm_attrs or "dc-inj-out" in nm_attrs:
                    flag = "Out"      # the legend's Injured
                elif "dc-inj-dtd" in nm_attrs:
                    flag = "Ques"     # the legend's Day-to-Day
                else:
                    flag = ""
                tiers[tier].append((plist, name, flag))
        columns: dict[str, list[tuple[str, str, str]]] = {}
        for pos in _NDC_POSITIONS:
            chain = [(name, flag) for tier in tiers
                     for plist, name, flag in tier if pos in plist]
            if not chain:
                raise RuntimeError(f"{abbr}: position {pos} charted empty — shape changed")
            if len({n for n, _ in chain}) != len(chain):
                raise RuntimeError(f"{abbr}/{pos}: a player charted twice in one chain — shape changed")
            columns[pos] = [("", name, flag) for name, flag in chain]
        out[abbr] = {"paywalled": False, "columns": columns}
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
                 known_from: str, source: str = "rotowire") -> list[dict]:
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
                    "source": source,
                })
    return rows


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--store", default=DEFAULT_STORE)
    ap.add_argument("--source", choices=("nbadepthcharts", "rotowire"),
                    default="nbadepthcharts")
    ap.add_argument("--url", default=None,
                    help="override the source's page URL (no fallback when set)")
    ap.add_argument("--timeout", type=int, default=30)
    args = ap.parse_args()

    from fantasy_gm.data.store import Store

    known_from = league_today()
    source = args.source
    try:
        if source == "nbadepthcharts":
            page = fetch_ndc_page(args.url or NDC_DEFAULT_URL, timeout=args.timeout)
            parsed = parse_nbadepth_charts(page)
        else:
            page = fetch_page(args.url or DEFAULT_URL, timeout=args.timeout)
            parsed = parse_depth_charts(page)
    except Exception as exc:
        # nbadepthcharts down or reshaped: Rotowire still charts five teams, so a
        # degraded-but-real feed beats no feed. An explicit --url is a debugging
        # run against a specific page — raise instead of silently fetching elsewhere.
        if source == "nbadepthcharts" and args.url is None:
            print(f"nbadepthcharts fetch/parse failed ({exc}); falling back to Rotowire",
                  file=sys.stderr)
            source = "rotowire"
            page = fetch_page(DEFAULT_URL, timeout=args.timeout)
            parsed = parse_depth_charts(page)
        else:
            raise

    paywalled = sorted(t for t, b in parsed.items() if b["paywalled"])
    if len(paywalled) == len(parsed):
        raise RuntimeError("every team's chart is paywalled — the feed is gone, refusing to store it")

    store = Store(args.store)
    store_teams = {r[0] for r in store.conn.execute(
        "SELECT home_team FROM games UNION SELECT away_team FROM games")}
    unknown_codes = sorted(set(parsed) - store_teams)
    if unknown_codes:
        raise RuntimeError(
            f"parsed team codes the store's games table does not carry: {unknown_codes} "
            "— refusing to store a chart keyed in the wrong abbr space")

    index = store_name_index(store)
    rows = resolve_rows(parsed, index, known_from, source=source)
    n_saved = store.save_depth_chart(rows, known_from)

    unmatched = sorted({r["name"] for r in rows if not r["player_id"]})
    n_players = len(rows)
    n_resolved = sum(1 for r in rows if r["player_id"])
    print(f"depth charts [{source}]: {len(parsed) - len(paywalled)}/{len(parsed)} teams charted "
          f"(paywalled: {', '.join(paywalled) or 'none'}), {n_players} charted players, "
          f"{n_resolved} name-resolved, known_from={known_from}")
    if unmatched:
        print(f"unmatched names (stored charted, engine treats uncharted): "
              f"{', '.join(unmatched)}")
    store.record_provenance(
        "depth-chart-feed",
        f"{source} fetch: {len(parsed) - len(paywalled)}/{len(parsed)} teams, "
        f"{n_players} players, {n_resolved} resolved, paywalled {len(paywalled)}",
        dt.datetime.now(dt.UTC).isoformat(),
    )
    if n_saved != n_players:
        raise RuntimeError(f"saved {n_saved} rows but parsed {n_players} — insert anomaly")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
