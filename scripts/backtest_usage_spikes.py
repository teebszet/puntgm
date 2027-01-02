"""Backtest the usage-spike watch's ranking rules against the season's real injuries.

The watch names "who absorbs an injured teammate's minutes". Two regimes exist:

- day 0 — the OUT just landed, no game has been played since: every rule can only
  read theory (depth chart, current minutes). Scored here as PREDICTION against the
  games that followed.
- measured — games have been played since the injury (the regime the tool lives in
  from the first missed game on): the new rule reads the floor (minutes gained over
  a 21-day-capped baseline, ordered by the size of the role now held); the old rule
  kept ranking by static theory and ignored those games entirely.

For every fresh-OUT event (real recent-5 baseline, within the news window) the
truth is the teammate whose measured gain over the first games after the injury is
largest (>= SPIKE_MIN_GAIN); events where nobody measurably gained are counted, not
scored. Rules: the 2026-11 build (room gate + minutes + chart-behind), minutes
without the gate, the chart's day-0 read, and the new measured rule.

Run:  PYTHONPATH=. python scripts/backtest_usage_spikes.py [DB] [SEASON]
"""
from __future__ import annotations

import statistics
import sys
from collections import defaultdict
from datetime import date, timedelta

sys.path.insert(0, ".")
from fantasy_gm.data.store import Store  # noqa: E402
from fantasy_gm.engine.signals import (  # noqa: E402
    SPIKE_BASELINE_DAYS, SPIKE_MIN_CAND_MIN, SPIKE_MIN_GAIN, SPIKE_MIN_INJURED_MIN,
    SPIKE_NEWS_DAYS, ChartRow, spike_depth_distances)

OLD_GAP = 8.0  # the 2026-11 build's room gate


def _chart_asof(db, day: str) -> dict[str, dict[str, list[ChartRow]]]:
    chart: dict[str, dict[str, list[ChartRow]]] = {}
    for r in db.execute(
        """SELECT team, position, slot, player_id, injury FROM depth_chart d
           WHERE known_from = (SELECT MAX(known_from) FROM depth_chart
                               WHERE known_from <= ? AND team = d.team)""", (day,)):
        chart.setdefault(r["team"], {}).setdefault(r["position"], []).append(
            ChartRow(r["slot"], r["player_id"], r["injury"]))
    return chart


def _events(db) -> list[dict]:
    """Fresh-OUT events with a real baseline: one per injury stretch (re-designations
    within 7 days collapse to the earliest)."""
    events: list[dict] = []
    last: dict[str, str] = {}
    for r in db.execute(
            "SELECT player_id, known_from FROM availability WHERE status='OUT' "
            "ORDER BY player_id, known_from"):
        pid, kf = r["player_id"], r["known_from"]
        if pid in last and (date.fromisoformat(kf) - date.fromisoformat(last[pid])).days <= 7:
            continue  # the same injury stretch, re-designated
        last[pid] = kf
        events.append({"pid": pid, "out_from": kf})
    return events


def _rule_old(inj_min, cand, dist) -> list[str]:
    """The 2026-11 build: room gate + minutes order + chart-behind re-rank."""
    pool = [c for c in cand if inj_min - c["mpg"] >= OLD_GAP]
    pool.sort(key=lambda c: -c["mpg"])
    if dist and any(c["depth_rel"] is not None and c["depth_rel"] >= 1 for c in pool):
        pool.sort(key=lambda c: (0, c["depth_rel"]) if c["depth_rel"] is not None
                  and c["depth_rel"] >= 1 else (1, 0))
    return [c["pid"] for c in pool]


def _rule_minutes(cand) -> list[str]:
    pool = sorted(cand, key=lambda c: -c["mpg"])
    return [c["pid"] for c in pool]


def _rule_chart(cand, dist) -> list[str]:
    """Day-0 chart read: direct backup first, charted depth next, minutes elsewhere —
    the new rule's fallback (the old room gate dropped)."""
    pool = sorted(cand, key=lambda c: -c["mpg"])
    if dist and any(c["depth_rel"] is not None and c["depth_rel"] >= 1 for c in pool):
        pool.sort(key=lambda c: (0, c["depth_rel"]) if c["depth_rel"] is not None
                  and c["depth_rel"] >= 1 else (1, 0))
    return [c["pid"] for c in pool]


def _rule_chart_room(cand, dist, inj_min: float) -> list[str]:
    """Day-0 variant: chart tier first, then ROOM (injured minutes − his) descending
    — the old gate's insight kept as an ordering, without excluding anyone."""
    def key(c):
        behind = dist and c["depth_rel"] is not None and c["depth_rel"] >= 1
        return (0, c["depth_rel"]) if behind else (1, -(inj_min - c["mpg"]))
    return [c["pid"] for c in sorted(cand, key=key)]


def _rule_measured(cand) -> list[str]:
    """The new engine's measured tier (see injury_usage_spikes): roles the injury
    expanded (>= SPIKE_MIN_GAIN or a new rotation role), biggest current role first."""
    grew = lambda c: ((c["d_min"] is not None and c["d_min"] >= SPIKE_MIN_GAIN)
                      or (c["new_role"] and (c["post_min"] or 0) >= SPIKE_MIN_CAND_MIN))
    pool = sorted(cand, key=lambda c: (
        0 if grew(c) else 1,
        -c["mpg"],
        -(c["d_fga"] if c["d_fga"] is not None else -99.0),
        (0, c["depth_rel"]) if (c["depth_rel"] is not None and c["depth_rel"] >= 1)
        else (1, 0),
        c["pid"]))
    return [c["pid"] for c in pool]


def _score(rules: dict[str, list[str]], truth_top: str, truth_top3: list[str]) -> dict:
    out = {}
    for name, order in rules.items():
        if not order:
            out[name] = (0, 0, None, None)  # no candidates at all
            continue
        top1 = 1 if order[0] == truth_top else 0
        top3 = 1 if truth_top in order[:3] else 0
        rank = order.index(truth_top) + 1 if truth_top in order else None
        out[name] = (top1, top3, rank, len(order))
    return out


def main(db_path: str = "api/store/snapshot.sqlite", season: str | None = None) -> None:
    import sqlite3
    db = Store.__new__(Store)
    db.conn = sqlite3.connect(db_path)
    db.conn.row_factory = sqlite3.Row
    season = season or db.latest_logged_season()
    positions = db.player_positions_asof("2027-01-02")
    chart_by_day: dict[str, dict] = {}

    teams: dict[str, list[str]] = defaultdict(list)
    for pid, _n, t in db.player_universe(season, "2027-01-02"):
        teams[t].append(pid)

    tallies: dict[str, dict[str, list]] = {
        regime: {r: [0, 0, [], 0] for r in ("old", "minutes", "chart", "chart+room",
                                            "measured")}
        for regime in ("day0", "measured")}
    unjudgeable = 0
    judged = 0

    for ev in _events(db.conn):
        pid, out_from = ev["pid"], ev["out_from"]
        rows = db.usage_role_history(pid, "2027-06-01")
        pre_rows = [u for u in rows if u.known_from < out_from]
        if len(pre_rows) < 2:
            continue
        if (rows[-1].known_from if rows else "") > out_from:
            continue  # played after the designation: not a clean event
        recent = statistics.fmean([u.minutes for u in rows[-5:]]) if len(rows) >= 5 \
            else statistics.fmean([u.minutes for u in pre_rows[-5:]])
        if recent < SPIKE_MIN_INJURED_MIN:
            continue
        if (date.fromisoformat("2027-01-02") - date.fromisoformat(out_from)).days > SPIKE_NEWS_DAYS:
            continue
        team = db.player_team(pid, "2027-01-02")
        if not team:
            continue
        pos = positions.get(pid)
        if pos is None or not pos.position:
            continue
        inj_slots = set(pos.position.split("-"))
        anchor = pre_rows[-1].known_from

        # truth window: the first team games after the anchor (up to 3)
        team_days = sorted({u.known_from for p2 in teams.get(team, [])
                            for u in db.usage_role_history(p2, "2027-06-01")
                            if u.known_from > anchor})
        if not team_days:
            continue
        window = team_days[:3]
        as_of_truth = window[-1]
        if as_of_truth > "2027-01-02":
            continue

        chart = chart_by_day.setdefault(out_from, _chart_asof(db.conn, out_from))
        dist = spike_depth_distances(chart, team, pid)

        cand: list[dict] = []
        for pid2 in teams.get(team, []):
            if pid2 == pid:
                continue
            pos2 = positions.get(pid2)
            if pos2 is None or not pos2.position or \
                    not (inj_slots & set(pos2.position.split("-"))):
                continue
            h2 = db.usage_role_history(pid2, as_of_truth)
            if len(h2) < 2:
                continue
            base_floor = (date.fromisoformat(anchor)
                          - timedelta(days=SPIKE_BASELINE_DAYS)).isoformat()
            pre2 = [u for u in h2 if base_floor <= u.known_from <= anchor]
            post2 = [u for u in h2 if u.known_from > anchor]
            has_base = len(pre2) >= 2
            pre_min = statistics.fmean([u.minutes for u in pre2[-5:]]) if has_base else None
            post_min = statistics.fmean([u.minutes for u in post2]) if post2 else None
            d_min = (round(post_min - pre_min, 1)
                     if pre_min is not None and post_min is not None else None)
            d_fga = None
            if has_base and post2:
                pre_f = statistics.fmean([u.fga for u in pre2[-5:]])
                post_f = statistics.fmean([u.fga for u in post2])
                d_fga = round(post_f - pre_f, 1)
            new_role = bool(post2) and not has_base
            mpg = statistics.fmean([u.minutes for u in h2[-5:]])
            hit = dist.get(pid2)
            cand.append({"pid": pid2, "mpg": mpg, "d_min": d_min, "d_fga": d_fga,
                         "post_min": post_min, "new_role": new_role,
                         "depth_rel": hit[2] if hit else None})
        if not cand:
            continue

        # truth: measured gain over the window, same ordering as the new rule
        def score(c):
            return c["post_min"] if c["new_role"] else (c["d_min"] if c["d_min"] is not None else -99)
        scored = sorted(cand, key=lambda c: -score(c))
        if score(scored[0]) < SPIKE_MIN_GAIN:
            unjudgeable += 1
            continue
        truth_top = scored[0]["pid"]
        judged += 1

        # day-0 regime: rules read only what existed BEFORE the first missed game
        day0_cand: list[dict] = []
        for c in cand:
            h2 = db.usage_role_history(c["pid"], anchor)
            if len(h2) < 2:
                continue
            mpg0 = statistics.fmean([u.minutes for u in h2[-5:]])
            if mpg0 < SPIKE_MIN_CAND_MIN:
                continue
            day0_cand.append({**c, "mpg": mpg0})
        rules0 = {
            "old": _rule_old(recent, day0_cand, dist),
            "minutes": _rule_minutes(day0_cand),
            "chart": _rule_chart(day0_cand, dist),
            "chart+room": _rule_chart_room(day0_cand, dist, recent),
            "measured": _rule_chart_room(day0_cand, dist, recent),  # day 0: the shipped fallback
        }
        for name, order in rules0.items():
            t = _score({"r": order}, truth_top, scored[:3])["r"]
            tallies["day0"][name][0] += t[0]; tallies["day0"][name][1] += t[1]
            if t[2] is not None:
                tallies["day0"][name][2].append(t[2])
            tallies["day0"][name][3] += 1

        # measured regime: the rules evaluated with the window's games in hand
        inj_min_m = statistics.fmean(
            [u.minutes for u in db.usage_role_history(pid, as_of_truth)[-5:]])
        rules_m = {
            "old": _rule_old(inj_min_m, cand, dist),
            "minutes": _rule_minutes(cand),
            "chart": _rule_chart(cand, dist),
            "measured": _rule_measured(cand),
        }
        for name, order in rules_m.items():
            t = _score({"r": order}, truth_top, scored[:3])["r"]
            tallies["measured"][name][0] += t[0]; tallies["measured"][name][1] += t[1]
            if t[2] is not None:
                tallies["measured"][name][2].append(t[2])
            tallies["measured"][name][3] += 1

    print(f"season {season} · events judged {judged} · no measurable absorber {unjudgeable}")
    for regime in ("day0", "measured"):
        print(f"\n{regime} regime (n={tallies[regime]['old'][3]}):")
        print(f"  {'rule':10s} {'top1':>7s} {'top3':>7s} {'mean rank of truth':>19s}")
        for name in ("old", "minutes", "chart", "chart+room", "measured"):
            n = tallies[regime][name][3]
            if not n:
                print(f"  {name:10s} {'—':>7s} {'—':>7s} {'—':>19s}")
                continue
            t1r = tallies[regime][name][0] / n * 100
            t3r = tallies[regime][name][1] / n * 100
            ranks = tallies[regime][name][2]
            mr = statistics.fmean(ranks) if ranks else None
            print(f"  {name:10s} {t1r:6.1f}% {t3r:6.1f}% "
                  f"{f'{mr:.2f}' if mr is not None else '—':>19s}")


if __name__ == "__main__":
    main(*sys.argv[1:])
