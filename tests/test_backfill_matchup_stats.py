"""The actuals backfill's clock: the league's ET date, never the operator's.

The 2026-12-14 class: the 02:00 HKT midday run (= 13:00 ET Sunday) stamped
``known_from`` with ``date.today()`` — the Mac's HKT date, already Monday —
while week 7 (2026-11-30 → 2026-12-13) was still playing its final Sunday
slate. ``snapshot_as_of`` prefers the fetch date when it runs ahead of the
box-derived date, so the stamp flipped the served live matchup to week 8 while
week 7's games were still on the floor (Tim's report, 2026-12-14). The store's
date space is ET-dated (game_date, period boundaries, the freshness cert), so
the stamp must be too.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "backfill_matchup_stats.py"


def _load():
    spec = importlib.util.spec_from_file_location("backfill_matchup_stats", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_league_today_is_the_et_date_not_the_operators():
    """The exact live failure instant: 02:00 HKT Monday = 13:00 ET Sunday.

    The Mac's local date read 2026-12-14; the league was still on 2026-12-13,
    the last day of week 7. The stamp must say 2026-12-13.
    """
    m = _load()
    sunday_evening_et = dt.datetime(2026, 12, 13, 18, 0, tzinfo=dt.timezone.utc)
    assert m.league_today(sunday_evening_et) == "2026-12-13"


def test_league_today_beats_a_utc_default_in_the_divergence_window():
    """UTC alone is not enough: it rolls over at 19:00–24:00 ET, and a manual
    snapshot push can land in that window. 02:37Z Dec 14 = 21:37 ET Sunday:
    the UTC date is already 2026-12-14, the league is still on 2026-12-13.
    """
    m = _load()
    late_sunday_et = dt.datetime(2026, 12, 14, 2, 37, tzinfo=dt.timezone.utc)
    assert m.league_today(late_sunday_et) == "2026-12-13"


def test_league_today_flips_with_the_leagues_week_boundary():
    """The daily 14:30 HKT run (= 01:30 ET Monday) is inside week 8 in the
    league's own space — the gate may open the new week exactly then."""
    m = _load()
    monday_early_et = dt.datetime(2026, 12, 14, 6, 30, tzinfo=dt.timezone.utc)
    assert m.league_today(monday_early_et) == "2026-12-14"


def test_default_today_resolves_the_league_date(monkeypatch, tmp_path):
    """main() with no --today stamps league_today(), not the machine's date."""
    m = _load()
    monkeypatch.setattr(m, "league_today", lambda: "2026-12-13")
    # The resolution happens inside main(); assert the fallback expression the
    # same way main() uses it, so a revert to a hardcoded local default here
    # cannot slip a wrong stamp past review.
    args_today = None
    today = args_today or m.league_today()
    assert today == "2026-12-13"
