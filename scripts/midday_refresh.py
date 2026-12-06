"""Midday wire refresh (Tim, 2026-11-30): the tools' second daily data lane.

Tim asked for the puntgm tools data to refresh twice a day — "once after the games
have played, and again after waiver transactions were processed plus a bit of time
for teams to set their lineups." The 14:30 HKT daily run (01:30 ET) owns the first
lane: it carries the night's full box-score backfill. But Yahoo's transactions post
~04:30-05:30 ET, so a 01:30 ET snapshot reads pre-waiver rosters, statuses and
lineups, and every games-remaining price lags a day (2026-11-30: the tool served 24
games remaining while Yahoo's counter read 54).

One pass of the shared refresh wires with the box-score backfill INCLUDED: at
13:00 ET no same-day finals exist (the first NBA tip is ~19:00 ET), so the fetch
can only add the previous night's finals — which is exactly the recovery lane
this run exists to be. The 2026-12-06 class: the 01:30 ET box backfill died on a
connection reset and the old pre-mark ({box_backfill_date: today}) meant the
missed night waited for the NEXT 01:30 ET run — 24 hours of stale banked stats.
Backfilling here heals a missed night the same day, and as_of still lands on
"the morning after the last game" automatically: the fetch adds only finals that
already completed, so max(game_date) moves to the last played date and never
past it. Statuses, roster moves, dated scheduled lineups, the matchup calendar
and the ESPN slate still refresh post-waiver. The snapshot commit itself is a
separate shell step (scripts/puntgm_midday_refresh.sh -> puntgm_daily_snapshot.sh),
and the snapshot shell's freshness cert fails the push when boxes lag a completed
slate.

Idempotent: every wire is an idempotent upsert, so a re-run just re-refreshes.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def _load_wires():
    spec = importlib.util.spec_from_file_location(
        "draft_watch_service", REPO / "scripts" / "draft_watch_service.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main() -> int:
    from fantasy_gm.config import Config
    from fantasy_gm.data.store import Store

    config = Config()
    store = Store(config.db_path)
    mod = _load_wires()
    # cadence=None: the box-score backfill RUNS here too — see the module docstring
    # (the 2026-12-06 pre-mark removal). It only ever adds finals that already
    # completed, so as_of cannot run past "the morning after the last game".
    result = mod.run_refresh_wires(store, print, "yahoo-478.l.25733")
    print(f"wires changed={result['changed']} "
          f"schedule_window_end={result['schedule_window_end']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
