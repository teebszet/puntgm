"""Backfill-depth-charts parser + resolver tests — hermetic, no network.

The script fails loud on shape change (a team block that stops parsing must
never store a half chart), so the tests pin the markup shapes it promises to
parse: charted team blocks, paywalled team blocks, the mobile-initial span
that must never grow a stray middle initial, injury markers, and the
never-guess name resolution (player_crosswalk's rule).
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "backfill_depth_charts.py"
_spec = importlib.util.spec_from_file_location("backfill_depth_charts", _SCRIPT)
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)


def _team(code: str, body: str) -> str:
    return (f'<a class="depth-charts__team" '
            f'href="/basketball/nba-depth-charts/{code.lower()}-depth-chart-{code.lower()}">'
            f'<img alt="{code}"><div class="depth-charts__team-name">{code}</div></a>'
            f'{body}')


def _col(head: str, lis: list[str]) -> str:
    return (f'<div class="depth-charts__pos col"><div class="depth-charts__pos-head">'
            f'{head}</div><ul class="depth-charts__pos-list">{"".join(lis)}</ul></div>')


def _li(slug: str, rw_id: int, first: str, initial: str, last: str,
        injury: str = "", tw: bool = False) -> str:
    return (f'<li><a href="/basketball/player/{slug}-{rw_id}">'
            f'<span class="hide-until-xs">{first}</span>'
            f'<span class="hide-xs-up">{initial}</span> {last}</a>'
            + (f'<span style="font-size: 10px;">(TW)</span>' if tw else "")
            + (f'<span class="depth-charts__inj">{injury}</span>' if injury else "")
            + '</li>')


FULL = (
    "<html><body>"
    '<a class="scroll-tab" href="/x">ATL</a>'  # the nav's tab links are not chart blocks
    + _team("PHI", _col("Point Guard", [
        _li("tyrese-maxey", 5158, "Tyrese", "T.", "Maxey"),
        _li("kentavious-caldwell-pope", 3450, "Kentavious", "K.", "Caldwell-Pope"),
    ]) + _col("Center", [
        _li("joel-embiid", 2105, "Joel", "J.", "Embiid", injury="Out"),
        _li("tacko-fall", 9001, "Tacko", "T.", "Fall", tw=True),
    ]))
    + _team("LAL", '<div class="depth-charts__paywall-text">reserved for subscribers</div>')
    + "</body></html>"
)


def test_parse_teams_columns_and_slots():
    parsed = mod.parse_depth_charts(FULL)
    assert set(parsed) == {"PHI", "LAL"}
    assert parsed["LAL"]["paywalled"] is True and parsed["LAL"]["columns"] == {}
    phi = parsed["PHI"]
    assert phi["paywalled"] is False
    assert list(phi["columns"]) == ["PG", "C"]  # heads map to the store's position codes
    # rw ids stay strings (regex groups, provenance only — the engine reads player_id)
    assert phi["columns"]["PG"] == [
        ("5158", "Tyrese Maxey", ""),                      # the mobile initial never joins the name
        ("3450", "Kentavious Caldwell-Pope", ""),
    ]
    assert phi["columns"]["C"] == [
        ("2105", "Joel Embiid", "Out"),                    # Rotowire's marker rides as provenance
        ("9001", "Tacko Fall", ""),
    ]


def test_parse_fails_loud_on_shape_change():
    import pytest

    no_teams = "<html>nothing here</html>"
    with pytest.raises(RuntimeError, match="no team anchors"):
        mod.parse_depth_charts(no_teams)

    bad_head = FULL.replace("Point Guard", "Point Guard Deluxe")
    with pytest.raises(RuntimeError, match="unknown depth-chart heading"):
        mod.parse_depth_charts(bad_head)

    linkless = FULL.replace('href="/basketball/player/tyrese-maxey-5158"', "")
    with pytest.raises(RuntimeError, match="without a player link"):
        mod.parse_depth_charts(linkless)


def test_resolve_names_never_guesses():
    parsed = mod.parse_depth_charts(FULL)
    index = {
        "tyrese maxey": ["nba-1"],
        "kentavious caldwell pope": ["nba-2", "nba-2b"],  # ambiguous stays unresolved
        "joel embiid": ["nba-3"],
        # "Tacko Fall" absent entirely — unmatched stays unresolved
    }
    rows = mod.resolve_rows(parsed, index, known_from="2026-12-21")
    by_name = {r["name"]: r["player_id"] for r in rows}
    assert by_name["Tyrese Maxey"] == "nba-1"
    assert by_name["Kentavious Caldwell-Pope"] == ""   # 2 hits → never guess
    assert by_name["Joel Embiid"] == "nba-3"
    assert by_name["Tacko Fall"] == ""                 # 0 hits → never guess
    assert all(r["known_from"] == "2026-12-21" and r["source"] == "rotowire" for r in rows)
    assert [r for r in rows if r["team"] == "LAL"] == []  # paywalled teams store nothing


def test_league_today_is_the_store_et_date():
    import datetime as dt

    # 20:30Z on 12-21 is still 12-21 in ET; 03:30Z on 12-22 is still 12-21 there.
    assert mod.league_today(dt.datetime(2026, 12, 21, 20, 30, tzinfo=dt.timezone.utc)) == "2026-12-21"
    assert mod.league_today(dt.datetime(2026, 12, 22, 3, 30, tzinfo=dt.timezone.utc)) == "2026-12-21"
