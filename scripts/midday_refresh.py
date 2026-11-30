"""Midday wire refresh (Tim, 2026-11-30): the tools' second daily data lane.

Tim asked for the puntgm tools data to refresh twice a day — "once after the games
have played, and again after waiver transactions were processed plus a bit of time
for teams to set their lineups." The 14:30 HKT daily run (01:30 ET) owns the first
lane: it carries the night's full box-score backfill. But Yahoo's transactions post
~04:30-05:30 ET, so a 01:30 ET snapshot reads pre-waiver rosters, statuses and
lineups, and every games-remaining price lags a day (2026-11-30: the tool served 24
games remaining while Yahoo's counter read 54).

One pass of the shared refresh wires with the box-score backfill pre-marked done:
at 13:00 ET no new finals exist (the morning run owns them, and skipping the
backfill keeps the snapshot's as_of at "the morning after the last game"), while
statuses, roster moves, dated scheduled lineups, the matchup calendar and the ESPN
slate all refresh post-waiver. The snapshot commit itself is a separate shell step
(scripts/puntgm_midday_refresh.sh -> puntgm_daily_snapshot.sh).

Idempotent: every wire is an idempotent upsert, so a re-run just re-refreshes.
"""

from __future__ import annotations

import importlib.util
import time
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
    today = time.strftime("%Y-%m-%d", time.gmtime())
    # cadence pre-marks today's box backfill as done: the 14:30 run owns finals, and
    # skipping the backfill here keeps max(game_date) — the snapshot's as_of — stable.
    result = mod.run_refresh_wires(
        store, print, "yahoo-478.l.25733", cadence={"box_backfill_date": today}
    )
    print(f"wires changed={result['changed']} "
          f"schedule_window_end={result['schedule_window_end']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
