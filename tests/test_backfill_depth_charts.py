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


# --- nbadepthcharts.com source (2026-12-23) --------------------------------

_NDC = Path(__file__).parent / "fixtures" / "nbadepthcharts_20261223.html"


def _ndc_card(table_html: str, code: str = "atl") -> str:
    """A minimal one-card page: real header/subhead shape, arbitrary body rows."""
    return (
        f'<div class="team-card" id="team-{code}">'
        f'<div class="team-header"><span class="th-name">'
        f'<img class="team-logo" src="https://a.espncdn.com/i/teamlogos/nba/500/{code}.png">'
        f'Team</span></div>'
        f'<div class="dc-table-wrapper"><table class="dc-table">'
        f'<tr><th colspan="4">Starters</th><th colspan="4">2nd String</th>'
        f'<th colspan="4">3rd String</th><th colspan="4">Other</th></tr>'
        f'<tr class="dc-subhead"><th>Pos</th><th>Player</th><th>MPG</th><th>GP</th>'
        f'<th>Pos</th><th>Player</th><th>MPG</th><th>GP</th>'
        f'<th>Pos</th><th>Player</th><th>MPG</th><th>GP</th>'
        f'<th>Pos</th><th>Player</th><th>MPG</th><th>GP</th></tr>'
        f'{table_html}'
        f'</table></div></div>'
    )


def test_parse_nbadepth_chains_flags_and_slots():
    raw = _NDC.read_text()
    parsed = mod.parse_nbadepth_charts(_NDC.read_text(), expected_teams=2)
    assert set(parsed) == {"ATL", "BOS"}
    assert all(block == {"paywalled": False, "columns": block["columns"]}
               for block in parsed.values())
    atl = parsed["ATL"]["columns"]
    # tier-major chain = the live rotation: starter, 2nd string, ..., and the
    # long-term injured sit IN PLACE, not pinned to the column bottom.
    assert [nm for _, nm, _ in atl["C"]] == [
        "Onyeka Okongwu", "Jock Landale", "Zuby Ejiofor",
        "Mouhamed Gueye", "Henri Veesaar", "Rafael Castro"]
    assert atl["C"][3] == ("", "Mouhamed Gueye", "Out")   # the injured red
    assert atl["C"][4] == ("", "Henri Veesaar", "OFS")    # struck-through long-term
    assert ("", "Asa Newell", "OFS") in atl["PF"]         # strike wins over the injured red
    # the (52)-style draft-num suffix never joins a name
    assert all("(" not in nm for _, nm, _ in atl["C"])
    # BOS: day-to-day class → Ques; the OPEN roster-slot placeholder is no player;
    # the NOTABLE-FAs footnote (Paul George) below the table is not a chart row.
    bos = parsed["BOS"]["columns"]
    assert bos["C"][0] == ("", "Neemias Queta", "Ques")
    every_name = [nm for block in parsed.values()
                  for col in block["columns"].values() for _, nm, _ in col]
    assert all(not nm.upper().startswith("OPEN") for nm in every_name)
    # Paul George is charted once (an SF/SG cell → one row per chain); the
    # footnote that names him again below the table never becomes a row.
    assert raw.count('<span class="dc-name" style="color: blue;">Paul George</span>') == 1
    assert every_name.count("Paul George") == 2


def test_parse_nbadepth_unescapes_entities():
    frag = _NDC.read_text().replace(
        '<span class="dc-name">Jock Landale</span>',
        '<span class="dc-name">Kel&#x27;el Ware</span>')
    parsed = mod.parse_nbadepth_charts(frag, expected_teams=2)
    assert ("", "Kel'el Ware", "") in parsed["ATL"]["columns"]["C"]


def test_parse_nbadepth_fails_loud_on_shape_change():
    import pytest

    raw = _NDC.read_text()
    with pytest.raises(RuntimeError, match="expected 30 team cards, found 2"):
        mod.parse_nbadepth_charts(raw)                     # the fixture is not the live page
    with pytest.raises(RuntimeError, match="expected 3 team cards, found 2"):
        mod.parse_nbadepth_charts(raw, expected_teams=3)
    with pytest.raises(RuntimeError, match="unexpected tier headings"):
        mod.parse_nbadepth_charts(raw.replace("2nd String", "Bench"), expected_teams=2)
    with pytest.raises(RuntimeError, match="no depth-chart table"):
        mod.parse_nbadepth_charts(raw.replace('<table class="dc-table">', "<table>"),
                                  expected_teams=2)
    with pytest.raises(RuntimeError, match="unknown position token 'C/QQ'"):
        mod.parse_nbadepth_charts(raw.replace('<td class="dc-pos">PF/C</td>',
                                              '<td class="dc-pos">C/QQ</td>'),
                                  expected_teams=2)
    with pytest.raises(RuntimeError, match="do not chunk by four"):
        mod.parse_nbadepth_charts(raw.replace('<td class="dc-pgroup-mpg">30.7</td>', ""),
                                  expected_teams=2)
    with pytest.raises(RuntimeError, match="without a dc-name span"):
        mod.parse_nbadepth_charts(raw.replace('<span class="dc-name">Jock Landale</span>',
                                              '<span class="dc-other">Jock Landale</span>'),
                                  expected_teams=2)


def test_parse_nbadepth_jammed_position_token_is_data():
    # 'SF/SGPF' is a site typo for SF/SG/PF (seen 2026-12-23): known codes
    # decompose deterministically, so the cell joins all three chains.
    parsed = mod.parse_nbadepth_charts(
        _NDC.read_text().replace('<td class="dc-pos">PF/C</td>',
                                 '<td class="dc-pos">SF/SGPF</td>'),
        expected_teams=2)
    atl_sg = [nm for _, nm, _ in parsed["ATL"]["columns"]["SG"]]
    atl_sf = [nm for _, nm, _ in parsed["ATL"]["columns"]["SF"]]
    assert "Zuby Ejiofor" in atl_sg and "Zuby Ejiofor" in atl_sf
    assert "Zuby Ejiofor" not in [nm for _, nm, _ in parsed["ATL"]["columns"]["C"]]


def test_parse_nbadepth_fails_on_empty_chain_and_duplicate():
    import pytest

    one_tier = _ndc_card(
        '<tr><td class="dc-pos">C</td><td class="dc-pgroup-name">'
        '<span class="dc-name">Zach Collins</span></td>'
        '<td class="dc-pgroup-mpg">11.0</td><td class="dc-pgroup-gp">17</td>'
        '<td class="dc-pos"></td><td class="dc-pgroup-name dc-empty" colspan="3">--</td>'
        '<td class="dc-pos"></td><td class="dc-pgroup-name dc-empty" colspan="3">--</td>'
        '<td class="dc-pos"></td><td class="dc-pgroup-name dc-empty" colspan="3">--</td>'
        '</tr>')
    with pytest.raises(RuntimeError, match="position PG charted empty"):
        mod.parse_nbadepth_charts(one_tier, expected_teams=1)

    dup = _ndc_card(
        '<tr><td class="dc-pos">PG</td><td class="dc-pgroup-name">'
        '<span class="dc-name">Dyson Daniels</span></td>'
        '<td class="dc-pgroup-mpg">32.4</td><td class="dc-pgroup-gp">28</td>'
        '<td class="dc-pos">SG</td><td class="dc-pgroup-name">'
        '<span class="dc-name">Zach Collins</span></td>'
        '<td class="dc-pgroup-mpg">9.0</td><td class="dc-pgroup-gp">17</td>'
        '<td class="dc-pos">SF</td><td class="dc-pgroup-name">'
        '<span class="dc-name">Dorian Finney-Smith</span></td>'
        '<td class="dc-pgroup-mpg">4.0</td><td class="dc-pgroup-gp">8</td>'
        '<td class="dc-pos"></td><td class="dc-pgroup-name dc-empty" colspan="3">--</td>'
        '</tr>'
        '<tr><td class="dc-pos">C/PF</td><td class="dc-pgroup-name">'
        '<span class="dc-name">Zach Collins</span></td>'
        '<td class="dc-pgroup-mpg">11.0</td><td class="dc-pgroup-gp">17</td>'
        '<td class="dc-pos">C</td><td class="dc-pgroup-name">'
        '<span class="dc-name">Zach Collins</span></td>'
        '<td class="dc-pgroup-mpg">9.0</td><td class="dc-pgroup-gp">17</td>'
        '<td class="dc-pos"></td><td class="dc-pgroup-name dc-empty" colspan="3">--</td>'
        '<td class="dc-pos"></td><td class="dc-pgroup-name dc-empty" colspan="3">--</td>'
        '</tr>')
    with pytest.raises(RuntimeError, match="charted twice in one chain"):
        mod.parse_nbadepth_charts(dup, expected_teams=1)


def test_resolve_rows_carries_the_source():
    parsed = mod.parse_nbadepth_charts(_NDC.read_text(), expected_teams=2)
    index = {"onyeka okongwu": ["nba-1"], "mouhamed gueye": ["nba-2", "nba-2b"]}
    rows = mod.resolve_rows(parsed, index, known_from="2026-12-23",
                            source="nbadepthcharts")
    assert rows and all(r["source"] == "nbadepthcharts" for r in rows)
    assert all(r["player_id"] == "" for r in rows if r["name"] == "Mouhamed Gueye")
    okongwu = next(r for r in rows if r["name"] == "Onyeka Okongwu")
    assert okongwu["player_id"] == "nba-1" and okongwu["team"] == "ATL"
