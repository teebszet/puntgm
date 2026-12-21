"""Dump real /api/tools/scoreboard payloads for the ui smoke test.

Computes what prod would serve — same payload function, same committed
snapshot store (api/store/snapshot.sqlite) — for the live week and every
historical week, into one JSON file the jsdom smoke feeds to window.fetch.

Usage (from the repo root, venv python):
    python scripts/dump_scoreboard_payloads.py /tmp/jsdom-smoke/payloads.json
"""
from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fantasy_gm.config import Config
from fantasy_gm.data.store import Store
from fantasy_gm.webtools import (
    injury_watch_payload,
    schedule_grid_payload,
    scoreboard_matrix_payload,
    wire_lines_payload,
)

STORE = Path(__file__).resolve().parent.parent / "api" / "store" / "snapshot.sqlite"
LEAGUE = "yahoo-478.l.25733"
TEAM = "t.8"


def main() -> int:
    out_path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("payloads.json")
    store = Store(str(STORE))
    row = store.conn.execute("SELECT MAX(game_date) AS d FROM player_logs").fetchone()
    as_of = (dt.date.fromisoformat(row["d"]) + dt.timedelta(days=1)).isoformat()
    live = scoreboard_matrix_payload(store, Config(), LEAGUE, as_of, week=None, me_team=TEAM)
    out = {"live": live}
    for wk in (w["week"] for w in live["weeks"]):
        out[str(wk)] = scoreboard_matrix_payload(store, Config(), LEAGUE, as_of,
                                                 week=wk, me_team=TEAM)
    # The wire tab's two payloads (wire lines + the reprised injury watch) ride
    # the same dump so the ui smoke renders the whole tab, not just the scoreboard.
    out["wire-lines"] = wire_lines_payload(store, LEAGUE, as_of)
    out["injury-watch"] = injury_watch_payload(store, LEAGUE, as_of)
    # The schedule tab's payload rides the same dump (the ui smoke renders it too).
    out["schedule-grid"] = schedule_grid_payload(store, as_of, league_id=LEAGUE)
    out_path.write_text(json.dumps(out))
    weeks = sorted(int(k) for k in out
                   if k not in ("live", "wire-lines", "injury-watch", "schedule-grid"))
    print(f"wrote {out_path}: as_of={as_of} weeks={weeks} "
          f"injuries={len(out['injury-watch']['injuries'])} "
          f"spikes={len(out['injury-watch']['usage_spikes'])} "
          f"schedule_week={out['schedule-grid']['matchup_week']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
