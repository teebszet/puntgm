"""Read-only JSON payloads for the puntgm.com decision tools.

The site's backend (api/, deployed on Vercel) imports this module and serves each
payload as JSON. Everything here is a pure function of the store snapshot: no Yahoo
network calls, no writes — the Mac watcher stays the only writer, and a deployed
snapshot is a faithful picture of the 14:30 HKT run.

Tool 2 (projected matchup table) wraps ``Projector`` — the same engine the daily
digest uses — but, unlike the digest, publishes the variance the engine already
computes: per-category σ for both sides and a stated 25th–75th percentile band.
Tim's 2026-11-23 verdict on the digests ("the projections are so off") was about
point estimates pretending to certainty; this payload makes the uncertainty
first-class so a coin-flip category reads like a coin flip.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import replace

from fantasy_gm.config import CATEGORY_DIRECTION, PERCENTAGE_CATEGORIES, Config
from fantasy_gm.engine.projection import Projector
from fantasy_gm.models import MatchupProjection

# 25th/75th percentile of a normal distribution sits at ±0.6745σ.
_P75_Z = 0.6744897501960817

# Rate categories live on a 0-1 scale: round rates to 3 decimals, counting cats to 1.
_RATE_CATS = frozenset(PERCENTAGE_CATEGORIES)

# Yahoo's games-remaining counter excludes only injury slots — bench players' team
# games still count toward it (verified live 2026-11-30, counter basis above).
_IL_SLOTS = frozenset({"IL", "IR"})

# Designations whose games Yahoo's counter nets entirely (games_remaining docstring
# carries the evidence): OUT verified live 2026-11-30; DOUBTFUL verified against the
# 2026-12-10 live page gap. QUESTIONABLE still counts (2026-12-23 calibration probes).
_NETTED_STATUSES = frozenset({"OUT", "DOUBTFUL"})


def _round_cat(cat: str, value: float) -> float:
    return round(value, 3 if cat in _RATE_CATS else 1)


def team_names(store, league_id: str) -> dict[str, str]:
    """team_id -> display name for every team in the league."""
    return {
        row["team_id"]: row["team_name"]
        for row in store.conn.execute(
            "SELECT team_id, team_name FROM teams WHERE league_id = ?", (league_id,))
    }


def games_remaining(store, league_id: str, team_id: str, as_of: str) -> int | None:
    """Yahoo-style games remaining for one team over its current matchup period.

    Basis verified live against Yahoo's own ``team_remaining_games`` counter on
    2026-11-30 (all 12 teams' counters fetched; Tim's team read exactly 54):
    every rostered player outside the IL whose NBA team still plays in the
    period — bench players count, IL never does, a player currently OUT prices
    zero (Yahoo's counter nets current OUTs). DOUBTFUL nets too: 2026-12-10 the
    tab read two games high on the opponent while Yahoo's page carried the
    lower count, and the gap was exactly the doubtful pair's games (Tim's
    report; recalibrated against the live counter 2026-12-23, whose probes are
    receipted in WORK_LOGS/2026-12-23-GAMES-REMAINING-CALIBRATION.md —
    QUESTIONABLE players' games still count, so they stay priced in). The
    window is Yahoo's matchup span, not a fixed 7-day week: Yahoo re-spans
    weeks around NBA-Cup breaks (week 7 stretched to Nov 30..Dec 13), and the
    healed store calendar (``yahoo_matchup_calendar_refresh``) carries that
    span, so the counter sums each player's team's unscored-or-future games
    from ``max(period_start, as_of)`` through ``period_end``.

    Returns ``None`` when the team has no active matchup in the store.
    """
    matchup = store.matchup_for_team(league_id, team_id, as_of)
    if matchup is None:
        return None
    start = max(matchup.period_start, as_of)
    # The covering dated read prices the roster directly — the settled rule since
    # 2026-10-27: a per-player fold across reads resurrects every player who ever sat
    # on the team (live 2026-11-30: the fold read 31 players for a 15-man roster and
    # priced 131 games). lineup_asof is the legacy fold, kept only as the fallback.
    lineup = store.lineup_covering(league_id, team_id, as_of)
    if lineup is None:
        lineup = store.lineup_asof(league_id, team_id, as_of)
    total = 0
    for pid, slot in lineup.items():
        if slot in _IL_SLOTS:
            continue
        av = store.availability_asof(pid, as_of)
        if av is not None and av.status in _NETTED_STATUSES:
            continue
        nba_team = store.player_team(pid, as_of)
        if nba_team:
            total += store.remaining_games_for_team(nba_team, start, matchup.period_end)
    return total


def _cat_rows(proj: MatchupProjection) -> list[dict]:
    """One row per category with both sides' band, ordered as the config lists them."""
    rows = []
    for cat, p in proj.categories.items():
        r = _round_cat
        rows.append({
            "category": cat,
            "mine": r(cat, p.mine_total),
            "mine_std": r(cat, p.mine_std),
            "mine_lo": r(cat, p.mine_total - _P75_Z * p.mine_std),
            "mine_hi": r(cat, p.mine_total + _P75_Z * p.mine_std),
            "opp": r(cat, p.opp_total),
            "opp_std": r(cat, p.opp_std),
            "opp_lo": r(cat, p.opp_total - _P75_Z * p.opp_std),
            "opp_hi": r(cat, p.opp_total + _P75_Z * p.opp_std),
            "win_prob": round(p.win_prob, 2),
            "label": p.label,
        })
    return rows


def _yahoo_banked(store, config: Config, league_id: str, week: int, team_id: str,
                  as_of: str) -> tuple[dict, dict, str] | None:
    """(counting tally, rate components, known_from) when Yahoo's own weekly totals
    are usable as this side's banked base, else None.

    Usable = actuals and progress rows exist for the team-week, every counting
    category is present, and the actuals' coverage matches the store's boxes —
    fetch date equal to ``as_of``, or ahead of it across a gap that held no NBA
    games (Cup break, All-Star): Yahoo then covers exactly the store's box
    coverage, never more. When Yahoo was fetched past a gap containing games the
    store's boxes lack, its actuals include those games and projecting the
    remaining window on top would double-count them (the 2026-12-05 failure
    class); a fetch older than ``as_of`` undercounts the base — so the caller
    falls back to the store tally and flags the tab stale instead.
    """
    row = store.matchup_team_stats_with_known_from(league_id, week, team_id)
    if row is None:
        return None
    known_from = row["known_from"]
    if known_from != as_of:
        # Alignment is about covered GAMES, not the calendar: as_of is the day
        # after the store's newest box, known_from the day after the newest game
        # Yahoo covers. A fetch date ahead of as_of stays usable when the gap
        # between them held zero games — the store's own games table is the
        # league-wide slate (whole-window merge, 2026-11-30), so zero rows means
        # zero games, and on such a day Yahoo's totals cover exactly the boxes.
        gap_games = store.conn.execute(
            "SELECT COUNT(*) AS n FROM games WHERE game_date >= ? AND game_date < ?",
            (as_of, known_from),
        ).fetchone()["n"]
        if known_from < as_of or gap_games > 0:
            return None
    stats = row["stats"]
    counting = {c: float(stats[c]) for c in stats if c not in _RATE_CATS}
    missing = [c for c in config.categories if c not in _RATE_CATS and c not in counting]
    if missing:
        return None
    prog = store.matchup_week_progress(league_id, week, team_id)
    keys = ("fgm", "fga", "ftm", "fta")
    if prog is None or any(prog.get(k) is None for k in keys):
        return None
    return counting, {k: float(prog[k]) for k in keys}, row["known_from"]


def matchup_payload(store, config: Config, league_id: str, team_id: str, as_of: str,
                    *, projector: Projector | None = None) -> dict | None:
    """Tool 2: the current matchup, both sides as distributions, per category.

    ``None`` when the team has no active matchup on ``as_of``.

    Banked base (2026-12-06): when the backfill has stored Yahoo's own weekly
    totals for the live week **and** they align with the store's box coverage
    (fetch date == as_of, or ahead of it across a zero-game gap), both sides bank
    Yahoo's actuals — counting cats inject
    as the tally, fg%/ft% components via ``banked_components`` — and only the
    remaining schedule is projected. This kills the stale-boxes understatement
    class (2026-12-05: the store missed the night's boxes, so the tab read a +88
    pts lead while Yahoo scored it +160). Anything misaligned or missing falls
    back to the store tally and flags ``banked_stale`` instead of guessing.
    """
    projector = projector or Projector(config=config)
    proj = projector.project(
        store, league_id, store.resolve_team_id(league_id, team_id) or team_id, as_of)
    if not proj.opponent_id:
        return None
    names = team_names(store, league_id)
    team_id = proj.team_id
    matchup = store.matchup_for_team(league_id, team_id, as_of)
    week = proj.period_index

    banked_source = "store"
    banked_known_from: str | None = None
    banked_stale = False
    if week >= 1:
        mine = _yahoo_banked(store, config, league_id, week, team_id, as_of)
        opp = _yahoo_banked(store, config, league_id, week, proj.opponent_id, as_of)
        if mine and opp:
            state = store.league_state_asof(league_id, as_of)
            state_mine = replace(state, category_tally={
                **state.category_tally, team_id: mine[0]})
            state_opp = replace(state, category_tally={
                **state.category_tally, proj.opponent_id: opp[0]})
            totals_mine, _, _ = projector.project_side(
                store, league_id, team_id, as_of, state_mine, matchup,
                banked_components=mine[1])
            totals_opp, _, _ = projector.project_side(
                store, league_id, proj.opponent_id, as_of, state_opp, matchup,
                banked_components=opp[1])
            proj = projector._assemble(as_of, league_id, team_id, proj.opponent_id,
                                       week, totals_mine, totals_opp, config.categories)
            banked_source = "yahoo"
            banked_known_from = mine[2]
        else:
            actuals = (store.matchup_team_stats_with_known_from(league_id, week, team_id)
                       or store.matchup_team_stats_with_known_from(
                           league_id, week, proj.opponent_id))
            if actuals is not None:
                # Actuals exist for the week but are not usable (fetch date off the
                # box coverage, or components missing) — the tab banks the store
                # tally, so say so loudly instead of silently disagreeing with Yahoo.
                banked_stale = True
                banked_known_from = actuals["known_from"]

    boxes_through = (dt.date.fromisoformat(as_of) - dt.timedelta(days=1)).isoformat()
    if banked_source == "yahoo":
        note = (f"Banked = Yahoo's own weekly totals (fetched {banked_known_from}) "
                f"+ projected remaining; store boxes cover through {boxes_through}.")
    elif banked_stale:
        note = (f"Stale: Yahoo's weekly totals (fetched {banked_known_from}) don't align "
                f"with the store's boxes (through {boxes_through}) — banking the store "
                f"tally; the next refresh heals this.")
    else:
        note = (f"Banked = store box scores through {boxes_through} "
                f"(no aligned Yahoo totals stored for this week).")

    return {
        "as_of": proj.as_of,
        "league_id": league_id,
        "team_id": team_id,
        "team_name": names.get(team_id, team_id),
        "opponent_id": proj.opponent_id,
        "opponent_name": names.get(proj.opponent_id, proj.opponent_id),
        "period_index": proj.period_index,
        "period_start": matchup.period_start,
        "period_end": matchup.period_end,
        "games_remaining": {
            "mine": games_remaining(store, league_id, team_id, as_of),
            "opp": games_remaining(store, league_id, proj.opponent_id, as_of),
        },
        "categories": _cat_rows(proj),
        "banked_source": banked_source,
        "banked_known_from": banked_known_from,
        "banked_stale": banked_stale,
        "banked_note": note,
    }


def teams_payload(store, league_id: str) -> list[dict]:
    """Tool 3's picker: every team, id + name."""
    return [
        {"team_id": tid, "name": name}
        for tid, name in sorted(team_names(store, league_id).items())
    ]


def scoreboard_payload(store, config: Config, league_id: str, as_of: str, *,
                       projector: Projector | None = None) -> dict:
    """The scoreboard tab: every active matchup in the league, side by side.

    Elvin-Feng-style weekly matchup comparisons: one row per matchup, both teams'
    projected end-of-week category totals (the same ``Projector`` numbers the
    matchup tab shows for Tim's own matchup, now league-wide), each with σ and a
    25th–75th band, a per-category win probability, and a projected score that
    counts categories (>0.5 team A, <0.5 team B, exactly 0.5 a tie).

    One ``Projector.project`` call per matchup (six in a 12-team league), never
    one per team — each call prices both sides. Teams without an active matchup
    are left out; the league's matchups are discovered by walking the teams once.
    """
    proj = projector or Projector(config=config)
    names = team_names(store, league_id)
    seen: set[str] = set()
    matchups: list[dict] = []
    for team_id in sorted(names):
        if team_id in seen:
            continue
        matchup = store.matchup_for_team(league_id, team_id, as_of)
        if matchup is None:
            continue
        seen.update({matchup.team_a, matchup.team_b})
        p = proj.project(store, league_id, matchup.team_a, as_of)
        if not p.opponent_id:
            continue
        rows = _cat_rows(p)
        a_wins = sum(1 for r in rows if r["win_prob"] > 0.5)
        b_wins = sum(1 for r in rows if r["win_prob"] < 0.5)
        ties = len(rows) - a_wins - b_wins
        matchups.append({
            "period_index": p.period_index,
            "period_start": matchup.period_start,
            "period_end": matchup.period_end,
            "team_a": {
                "team_id": p.team_id,
                "name": names.get(p.team_id, p.team_id),
                "games_remaining": games_remaining(store, league_id, p.team_id, as_of),
            },
            "team_b": {
                "team_id": p.opponent_id,
                "name": names.get(p.opponent_id, p.opponent_id),
                "games_remaining": games_remaining(store, league_id, p.opponent_id, as_of),
            },
            "categories": rows,
            "projected_score": f"{a_wins}-{b_wins}" + (f"-{ties}" if ties else ""),
        })
    matchups.sort(key=lambda m: (m["period_start"], m["team_a"]["team_id"]))
    return {"as_of": as_of, "league_id": league_id, "matchups": matchups}


def _team_sort(team_id: str) -> tuple:
    """Natural order for stored team ids: ``….t.2`` sorts before ``….t.10``."""
    head, _, tail = team_id.rpartition(".")
    return (head, int(tail)) if tail.isdigit() else (team_id, 0)


def _pairkey(a: str, b: str) -> tuple[str, str]:
    return (a, b) if a <= b else (b, a)


def _completed_week_totals(store, config: Config, league_id: str, period: dict,
                           names: dict[str, str], actuals: dict[str, dict],
                           ) -> dict[str, dict[str, float]]:
    """team_id -> {cat: comparable value} for one matchup week, completed or live.

    Yahoo's own weekly totals when backfilled (exact — no attribution involved);
    otherwise the store's banked tally over the week's date range, rate cats
    volume-weighted from their make/attempt components.
    """
    out: dict[str, dict[str, float]] = {}
    rosters: dict[str, list] | None = None
    for tid in names:
        if tid in actuals:
            out[tid] = {c: (float(actuals[tid].get(c, 0.0)), 0.0) for c in config.categories}
            continue
        if rosters is None:
            rosters = store.league_state_asof(league_id, period["end"]).rosters
        # The projector's own pattern (team_projection._side): request the component
        # keys alongside the categories — banked totals only carry what you ask for.
        comp_keys = sorted({k for pair in PERCENTAGE_CATEGORIES.values() for k in pair})
        totals = store.banked_totals_for_team(
            league_id, tid, period["start"], period["end"],
            list(config.categories) + comp_keys,
            fallback_ids=rosters.get(tid, []),
        )
        row = {}
        for c in config.categories:
            if c in PERCENTAGE_CATEGORIES:
                mk, at = PERCENTAGE_CATEGORIES[c]
                row[c] = ((totals[mk] / totals[at]) if totals[at] else 0.0, 0.0)
            else:
                row[c] = (float(totals[c]), 0.0)
        out[tid] = row
    return out


def scoreboard_matrix_payload(store, config: Config, league_id: str, as_of: str, *,
                              week: int | None = None,
                              me_team: str | None = None) -> dict:
    """The scoreboard tab: every team against every team for one matchup week.

    Tim's 2026-11-27 correction of the first cut (which showed only the six real
    matchups): a full round-robin matrix — each cell the 9-cat record between two
    teams — with a selector over historical weeks including the live one.

    Every week serves actuals — the live one included (Tim, 2026-12-04: the current
    week is not a projection). Yahoo's own weekly team totals are the board of
    record where they have been backfilled into ``matchup_team_stats`` (exact, no
    roster attribution involved; for the live week those are the running totals,
    re-fetched by every daily snapshot), and the store's banked tally over the
    week's window is the labelled fallback — the source is stated so a fallback
    week is never mistaken for ground truth.

    Raises ``ValueError`` for a week that is neither stored nor live-or-earlier.
    """
    cats = list(config.categories)
    periods = store.matchup_periods(league_id)
    if not periods:
        raise ValueError(f"no matchup periods stored for {league_id}")
    live_week = next((p["week"] for p in periods
                      if p["start"] <= as_of <= p["end"]), None)
    if live_week is None:
        started = [p["week"] for p in periods if p["start"] <= as_of]
        live_week = max(started) if started else periods[0]["week"]
    if week is None:
        week = live_week
    sel = next((p for p in periods if p["week"] == week), None)
    if sel is None or week > live_week:
        raise ValueError(f"week {week} is not a completed or live week")

    names = team_names(store, league_id)
    order = sorted(names, key=_team_sort)
    weeks = [{"week": p["week"], "start": p["start"], "end": p["end"],
              "status": "live" if p["week"] == live_week else "completed"}
             for p in periods if p["week"] <= live_week]

    # Actuals for every week, the live one included (Tim, 2026-12-04): Yahoo's own
    # weekly totals once the backfill lands — for the live week those are the
    # running totals, refreshed by each daily snapshot — and the store's banked
    # tally over the week's window as the labelled fallback.
    actuals = store.matchup_team_stats_for_period(league_id, week)
    per_team = _completed_week_totals(store, config, league_id, sel, names, actuals)
    source = "yahoo" if len(actuals) >= len(names) else "store"
    real_pairs = {_pairkey(a, b) for a, b in
                  store.matchup_pairs_for_period(league_id, week)}
    # A team with no live matchup carries no projection — the matrix renders priced
    # teams only (the completed-week path prices everyone from the box scores).
    order = [t for t in order if t in per_team]
    if not order:
        raise ValueError("no priced teams for this week")

    # The per-team tables (Tim's 2026-11-30 spec): the signed-in team's table first,
    # then the league in id order — every team's actual per-cat numbers, so the page
    # renders 12 tables without recomputing pair records client-side.
    me = store.resolve_team_id(league_id, me_team) if me_team else None
    if me is not None and me not in order:
        me = None
    table_order = ([me] if me else []) + [t for t in order if t != me]
    totals = {t: {c: _round_cat(c, per_team[t][c][0]) for c in cats}
              for t in order}

    pairs = []
    for i, a in enumerate(order):
        for b in order[i + 1:]:
            a_wins = b_wins = ties = 0
            rows = []
            for c in cats:
                at = per_team[a][c][0]
                bt = per_team[b][c][0]
                direction = CATEGORY_DIRECTION[c]
                row: dict = {"category": c, "a": _round_cat(c, at), "b": _round_cat(c, bt)}
                margin = direction * (at - bt)
                # Any nonzero margin decides — a 0.003 fg% edge is a win.
                a_won, b_won = margin > 0, margin < 0
                if a_won:
                    a_wins += 1
                elif b_won:
                    b_wins += 1
                else:
                    ties += 1
                rows.append(row)
            record = f"{a_wins}-{b_wins}" + (f"-{ties}" if ties else "")
            pairs.append({"a": a, "b": b, "record": record,
                          "real": _pairkey(a, b) in real_pairs, "cats": rows})

    managers = store.team_managers(league_id)
    teams = [{"team_id": t, "name": names[t], "manager": managers.get(t)}
             for t in order]
    return {
        "as_of": as_of, "league_id": league_id,
        "week": sel["week"], "start": sel["start"], "end": sel["end"],
        "status": "live" if sel["week"] == live_week else "completed",
        "source": source, "weeks": weeks, "cats": cats, "teams": teams, "pairs": pairs,
        "me": me, "table_order": table_order, "totals": totals,
        "directions": {c: CATEGORY_DIRECTION[c] for c in cats},
    }
