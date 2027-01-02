"""Signal detection and strength grading (D5–D6).

Signals are typed observations (usage trend, availability change, opponent move) about a
player relevant to a deciding team. Display strength combines three things:

    strength = confidence × impact-on-a-contested-category × relevance-to-my-build

A signal is *strong* only when it is sustained, has an identifiable depth-chart cause, and
clears the strength bar; otherwise it stays *soft* (a one-week mirage or an unsustainable
heater never gets promoted). Relevance is situational: it depends on whose player it is,
which categories are live in this matchup, and the stage of the season.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass
from datetime import date, timedelta
from typing import NamedTuple

from fantasy_gm.config import (
    EARLY_STAGE_MAX,
    LATE_STAGE_MIN,
    STRONG_STRENGTH,
    Config,
)
from fantasy_gm.engine.projection import Projector
from fantasy_gm.models import MatchupProjection, Signal

_COUNTING_CATS = ["pts", "reb", "ast", "stl", "blk", "fg3m", "tov"]


def season_stage(store, season: str, as_of: str) -> str:
    row = store.conn.execute(
        "SELECT MIN(game_date) lo, MAX(game_date) hi FROM games WHERE season = ?", (season,)
    ).fetchone()
    if not row or row["lo"] is None:
        return "mid"
    lo = date.fromisoformat(row["lo"])
    hi = date.fromisoformat(row["hi"])
    d = date.fromisoformat(as_of)
    span = (hi - lo).days or 1
    frac = (d - lo).days / span
    if frac <= EARLY_STAGE_MAX:
        return "early"
    if frac >= LATE_STAGE_MIN:
        return "late"
    return "mid"


class SignalEngine:
    def __init__(self, config: Config | None = None):
        self.config = config or Config()
        self.projector = Projector(self.config)

    def detect(self, store, league_id: str, team_id: str, as_of: str) -> list[Signal]:
        meta = store.league_meta(league_id)
        if meta is None:
            raise KeyError(f"unknown league {league_id!r}")
        season = meta["season"]
        state = store.league_state_asof(league_id, as_of)
        proj = self.projector.project(store, league_id, team_id, as_of)
        contested = set(proj.contested())
        stage = season_stage(store, season, as_of)

        my_players = set(state.rosters.get(team_id, []))
        opp_players = set(state.rosters.get(proj.opponent_id, [])) if proj.opponent_id else set()

        signals: list[Signal] = []
        for pid, name, _team in store.player_universe(season, as_of):
            owner = ("mine" if pid in my_players
                     else "opponent" if pid in opp_players else "free_agent")
            sig = self._usage_trend(store, pid, name, owner, as_of, contested, stage)
            if sig:
                signals.append(sig)

        signals.extend(self._opponent_moves(store, proj, state, as_of))
        signals.sort(key=lambda s: -s.strength)
        return signals

    # --- usage trend ---------------------------------------------------------
    def _usage_trend(self, store, pid, name, owner, as_of, contested, stage) -> Signal | None:
        hist = store.usage_role_history(pid, as_of)
        if len(hist) < 2:
            return None
        recent, prev = hist[-1], hist[-2]
        if recent.minutes - prev.minutes <= 1.0:
            return None  # no upward usage move
        sustained = len(hist) >= 3 and hist[-1].minutes > hist[-2].minutes > hist[-3].minutes
        causal = recent.depth_chart_pos < hist[0].depth_chart_pos or (
            recent.is_starter and not hist[0].is_starter
        )
        confidence = 0.3 + (0.3 if sustained else 0.0) + (0.25 if causal else 0.0)
        confidence = min(1.0, confidence + min(0.15, (recent.minutes - prev.minutes) / 40.0))

        top = self._top_cats(store, pid, as_of)
        helps_contested = bool(set(top) & contested)
        impact = 1.0 if helps_contested else 0.5

        owner_w = {"mine": 1.0, "opponent": 0.7,
                   "free_agent": 1.0 if helps_contested else 0.4}[owner]
        stage_w = {"early": 1.3, "mid": 1.0, "late": 0.8}[stage]
        relevance = min(1.0, owner_w * stage_w)

        strength = round(confidence * impact * relevance, 4)
        band = "strong" if (strength >= STRONG_STRENGTH and sustained and causal) else "soft"
        cause = " (depth-chart move up)" if causal else ""
        evidence = (f"minutes {prev.minutes:.0f}→{recent.minutes:.0f}"
                    f"{', sustained' if sustained else ''}{cause}")
        return Signal(as_of, pid, name, owner, "usage_trend_up", evidence,
                      round(confidence, 3), impact, round(relevance, 3), strength, band,
                      tuple(top))

    def _top_cats(self, store, pid, as_of, n: int = 2) -> list[str]:
        dist = store.player_distribution(pid, as_of, _COUNTING_CATS,
                                         window=self.config.recent_games_window)
        # rank counting cats by mean; turnovers excluded from "strengths"
        ranked = sorted(
            (c for c in _COUNTING_CATS if c != "tov"),
            key=lambda c: -dist[c][0],
        )
        return ranked[:n]

    # --- opponent move -------------------------------------------------------
    def _opponent_moves(self, store, proj: MatchupProjection, state, as_of) -> list[Signal]:
        if not proj.opponent_id:
            return []
        matchup = store.matchup_for_team(proj.league_id, proj.team_id, as_of)
        if matchup is None:
            return []
        events = store.roster_events_between(
            proj.league_id, proj.opponent_id, matchup.period_start, as_of
        )
        if not events:
            return []
        added_cats, dropped_cats = set(), set()
        for e in events:
            cats = set(self._top_cats(store, e["player_id"], as_of))
            (added_cats if e["action"] == "add" else dropped_cats).update(cats)
        if not (added_cats or dropped_cats):
            return []
        evidence = (f"opponent added strength in {sorted(added_cats) or '—'}, "
                    f"dropped {sorted(dropped_cats) or '—'} → targeting {sorted(added_cats)}, "
                    f"conceding {sorted(dropped_cats)}")
        return [Signal(as_of, "", f"opponent {proj.opponent_id}", "opponent", "opponent_move",
                       evidence, 0.8, 1.0, 0.8, round(0.8 * 1.0 * 0.8, 4), "strong",
                       tuple(sorted(added_cats | dropped_cats)))]


# --- injury-driven usage-spike watch -----------------------------------------

# A designation this fresh counts as "injury news": its minutes are up for grabs.
SPIKE_NEWS_DAYS = 14
# A candidate matters when he is already a rotation player (this many minutes
# before the injury) or the injury has already re-priced him with enough games
# to trust (SPIKE_MIN_EVIDENCE_GAMES post-injury games).
SPIKE_MIN_CAND_MIN = 8.0
SPIKE_MIN_EVIDENCE_GAMES = 2
# A candidate's role must have grown by at least this much (minutes per game over
# his baseline) for the injury to count as HIS opportunity — the measured tier is
# "roles the injury expanded", not every minute wiggle the box score shows.
SPIKE_MIN_GAIN = 4.0
# The injured player must have actually logged these minutes in his last games for
# "minutes available" to mean anything.
SPIKE_MIN_INJURED_MIN = 16.0
# How many post-injury games feed a candidate's measured baseline (bounded: the
# designation is fresh, so this window is short anyway).
SPIKE_POST_GAMES = 6
# How recent a candidate's pre-injury baseline must be: only games within this many
# days of the injury's anchor count. A rotation player benched a month before the
# injury (his old 30-minute baseline is the coach's past decision, not his going-in
# role) reads as a new rotation role, not as a downgrade.
SPIKE_BASELINE_DAYS = 21


@dataclass(frozen=True)
class SpikeCandidate:
    player_id: str
    name: str
    position: str
    minutes_per_game: float   # the player's own recent-5-games average
    is_starter: bool
    depth_position: str | None = None  # depth-chart column shared with the injured player
    depth_slot: int | None = None      # his slot there (1 = starter)
    backs_injured: bool = False        # the slot immediately behind the injured player's
    depth_rel: int | None = None       # his distance behind the injured player in that
                                       # column's live order (1 = direct backup; None or
                                       # ≤ 0 = the chart does not put him behind)
    evidence_games: int = 0            # team games played since the injured player's last one
    minutes_delta: float | None = None # his minutes per game since, minus his pre-injury
                                       # baseline (None without a baseline)
    usage_delta: float | None = None   # the same delta on field-goal attempts
    post_minutes: float | None = None  # his minutes per game since the injury
    new_role: bool = False             # no pre-injury baseline: the injury handed him a
                                       # rotation role he did not have


class ChartRow(NamedTuple):
    """One depth-chart slot: ``slot`` 1 = the starter in that column, ``flag``
    Rotowire's injury tag ('', Prob, Ques, Doubt, Out, OFS). Rows the name resolver
    could not pin to a store player carry player_id '' — they keep their place in
    the column's live order but never become candidates."""
    slot: int
    player_id: str
    flag: str = ""


# Rotowire flags meaning the player will not absorb minutes (excluded from a
# column's live order). Probable/Questionable stay — they may still play.
_OUT_FLAGS = {"out", "doubt", "ofs"}


def spike_depth_distances(chart: dict[str, dict[str, list[ChartRow]]] | None,
                          team: str, injured_pid: str) -> dict[str, tuple[str, int, int]]:
    """player_id → (column, his slot there, distance behind the injured player).

    Distance lives in the column's LIVE order — every row Rotowire does not flag
    Out/Doubt/OFS, ordered by slot — and counts how far behind the injured player
    the candidate sits: 1 is the direct backup. Rotowire pins a long-term injury to
    the bottom of its column (Turner sat C6 "Out" while the active rotation kept
    C1–C5), so a flagged injured player with nothing live below him reads as the
    column head and every live player's distance counts from the top of the
    rotation. Players charted ABOVE the injured player get ≤ 0: charted, but not
    behind him — the minutes order keeps them.
    """
    if not chart:
        return {}
    cols = chart.get(team) or {}
    out: dict[str, tuple[str, int, int]] = {}
    for pos in sorted(cols):
        rows = sorted(cols[pos])
        me = next((r for r in rows if r.player_id == injured_pid), None)
        if me is None:
            continue
        my_flag = me.flag.casefold() in _OUT_FLAGS
        live = [r for r in rows if r.flag.casefold() not in _OUT_FLAGS]
        if my_flag and not any(r.slot > me.slot for r in live):
            # Pinned to the column bottom (Rotowire's long-term-injury layout): the
            # whole live rotation backs him up, counted from the top of the column.
            me_pos = -1
        elif not my_flag:
            # Rotowire still lists him live: the players after him in the column back
            # him up, counted from his own row.
            me_pos = next(i for i, r in enumerate(live) if r.player_id == injured_pid)
        else:
            # Flagged mid-column (Rotowire's fresh-injury layout, e.g. C1 "Out"): he
            # is removed and the next live player shifts into his spot, so distances
            # count from just before that player.
            me_pos = sum(1 for r in live if r.slot < me.slot) - 1
        for idx, r in enumerate(live):
            if r.player_id == injured_pid or not r.player_id:
                continue
            d = idx - me_pos
            if r.player_id not in out or d < out[r.player_id][2]:
                out[r.player_id] = (pos, r.slot, d)
    return out


@dataclass(frozen=True)
class UsageSpike:
    injured_player_id: str
    injured_name: str
    injured_team: str
    injured_status: str       # OUT | QUESTIONABLE
    injured_minutes: float    # the injured player's recent-5-games average
    candidates: tuple[SpikeCandidate, ...]
    depth_basis: str = "minutes"  # "measured" once teammates have games since the
                                  # injury, else "chart"/"minutes" (the day-0 read)


@dataclass(frozen=True)
class SpikeWatch:
    """League-wide: every rostered player with an OUT designation (fresh injury) and
    the same-position teammates who could absorb his minutes."""
    as_of: str
    spikes: list[UsageSpike]


def injury_usage_spikes(store, league_id: str, as_of: str,
                        *, max_candidates: int = 3,
                        chart: dict[str, dict[str, list[ChartRow]]] | None = None) -> SpikeWatch:
    """The usage-spike watch: who absorbs an injured teammate's minutes?

    Measured first, theory second. The 2026-11 build ranked candidates by theory
    alone — a "room" gate (candidates had to sit >= ``SPIKE_MIN_GAP`` minutes below
    the injured player) plus current minutes plus the chart's backup order — and
    missed the players who actually absorbed: when Chicago's Jalen Smith (25.8 mpg)
    went OUT, the watch named bench-warmers whose minutes went flat or negative
    while Nic Claxton (a starter, so ABOVE the injured player — the gate excluded
    him) gained minutes and rookie Caleb Wilson (under the minutes floor) took a
    21-minute role (Tim, 2027-01-02: "those suggested minutes changes are mostly
    wrong"). ``usage_role`` carries every logged game's minutes and attempts, so
    the floor's answer was already in the store — the watch now reads it:

    1. every rostered player with an OUT designation, dated within ``SPIKE_NEWS_DAYS``,
       whose recent-5-games minutes are real (``SPIKE_MIN_INJURED_MIN``);
    2. his NBA-team teammates at a shared position — overlap on any listed slot ("G-F"
       matches "F" or "G") or charted in a depth column he holds — who are not OUT
       themselves. No room gate: a starter ABOVE the injured player absorbs too;
    3. the injury's anchor is the injured player's last game before the OUT landed.
       Once any teammate has played past it, candidates rank by the ROLE THE INJURY
       HANDED THEM: the measured tier is the players whose minutes actually grew
       (≥ ``SPIKE_MIN_GAIN`` over their pre-injury baseline — the candidate's games
       within ``SPIKE_BASELINE_DAYS`` of the anchor, last 5; a brand-new rotation
       role, no baseline, qualifies by existing and carries ``new_role``), ordered by
       the size of the role they now hold — the starter whose minutes visibly
       expanded leads the bench risers with the larger raw deltas. Attempts delta,
       chart distance and minutes break ties; ``depth_basis`` reads "measured";
    4. before that first game (day 0) nothing is measured, so the fallback reads:
       candidates charted BEHIND the injured player rank by distance (his direct
       backup first), then by ROOM — minutes below the injured player's — descending,
       the season's best day-0 predictor (76-event backtest, top-1 19.7% vs 10.5% for
       the old room GATE, whose defect was excluding the starters, not its ordering);
       ``depth_basis`` reads "chart" or "minutes".

    ``chart`` (optional, the depth-chart feed as NBA team → position column → its
    ``ChartRow``s) carries step 4 and step 3's tiebreakers; Rotowire's pinned-injury
    layout is handled by ``spike_depth_distances``. The output names the *watch*, not
    a projection: nothing here re-prices a teammate's projection — but every
    measured row now cites the games it measured.
    """
    state = store.league_state_asof(league_id, as_of)
    rostered = set().union(set(), *(set(v) for v in state.rosters.values()))
    season = store.latest_logged_season() or store.league_meta(league_id)["season"]
    positions = store.player_positions_asof(as_of)
    # Names across every logged season, not just the latest: a player whose only rows
    # are 2025-26 (the 2026-27 backfill is still filling) is exactly the kind of injured
    # veteran who was printing as a bare Yahoo id (found live 2026-10-29).
    names = store.player_names(as_of)
    today = date.fromisoformat(as_of)

    # Rostered players currently OUT, with real recent minutes.
    out: list[tuple[str, float, str]] = []
    for pid in sorted(rostered):
        avail = store.availability_asof(pid, as_of)
        if avail is None or avail.status != "OUT":
            continue
        try:
            if (today - date.fromisoformat(avail.known_from)).days > SPIKE_NEWS_DAYS:
                continue
        except ValueError:
            continue
        hist = store.usage_role_history(pid, as_of)
        if len(hist) < 2:
            continue
        recent = statistics.fmean([u.minutes for u in hist[-5:]])
        if recent < SPIKE_MIN_INJURED_MIN:
            continue
        out.append((pid, recent, avail.known_from))

    # Teammates by NBA team, read once: player_universe's team column is the last logged
    # team, so a player whose current team differs is re-checked against player_team.
    team_ids_by_team: dict[str, list[str]] = {}
    for pid2, _n, t in store.player_universe(season, as_of):
        team_ids_by_team.setdefault(t, []).append(pid2)

    spikes: list[UsageSpike] = []
    for pid, injured_min, out_from in out:
        team = store.player_team(pid, as_of)
        if not team:
            continue
        inj_pos = positions.get(pid)
        if inj_pos is None or not inj_pos.position:
            continue
        inj_slots = set(inj_pos.position.split("-"))
        # The injured player's own chart columns: a teammate charted in any of them
        # shares his rotation space even where the listed positions disagree.
        inj_cols: set[str] = set()
        if chart:
            for pos, rows in (chart.get(team) or {}).items():
                if any(r.player_id == pid for r in rows):
                    inj_cols.add(pos)
        # The injury's anchor: the injured player's last game before the OUT landed —
        # his minutes stopped there, so "since" reads exactly the games he missed.
        hist = store.usage_role_history(pid, as_of)
        pre_out = [u for u in hist if u.known_from < out_from]
        anchor = pre_out[-1].known_from if pre_out else \
            (date.fromisoformat(out_from) - timedelta(days=1)).isoformat()
        dist = spike_depth_distances(chart, team, pid)

        candidates: list[SpikeCandidate] = []
        measured_any = False
        for pid2 in team_ids_by_team.get(team, []):
            if pid2 == pid:
                continue
            avail2 = store.availability_asof(pid2, as_of)
            if avail2 is not None and avail2.status == "OUT":
                continue
            pos2 = positions.get(pid2)
            shares = bool(pos2 and pos2.position
                          and (inj_slots & set(pos2.position.split("-"))))
            if not shares and inj_cols:
                shares = any(r.player_id == pid2
                             for c in inj_cols for r in (chart[team].get(c) or []))
            if not shares:
                continue
            hist2 = store.usage_role_history(pid2, as_of)
            if len(hist2) < 2:
                continue
            mins2 = statistics.fmean([u.minutes for u in hist2[-5:]])
            base_floor = (date.fromisoformat(anchor) - timedelta(days=SPIKE_BASELINE_DAYS)).isoformat()
            pre2 = [u for u in hist2 if base_floor <= u.known_from <= anchor]
            post2 = [u for u in hist2 if u.known_from > anchor]
            has_base = len(pre2) >= SPIKE_MIN_EVIDENCE_GAMES
            pre_min = statistics.fmean([u.minutes for u in pre2[-5:]]) if has_base else None
            pre_fga = statistics.fmean([u.fga for u in pre2[-5:]]) if has_base else None
            post2 = post2[-SPIKE_POST_GAMES:]
            post_min = statistics.fmean([u.minutes for u in post2]) if post2 else None
            post_fga = statistics.fmean([u.fga for u in post2]) if post2 else None
            d_min = (round(post_min - pre_min, 1)
                     if pre_min is not None and post_min is not None else None)
            d_fga = (round(post_fga - pre_fga, 1)
                     if pre_fga is not None and post_fga is not None else None)
            new_role = bool(post2) and not has_base
            # Pool: rotation players (real minutes before the injury) and candidates
            # the injury has already re-priced with enough games to trust. A deep
            # scrub with one garbage-time game stays out — one game measures nothing.
            if has_base:
                if pre_min < SPIKE_MIN_CAND_MIN and len(post2) < SPIKE_MIN_EVIDENCE_GAMES:
                    continue
            elif post_min is None or post_min < SPIKE_MIN_CAND_MIN \
                    or len(post2) < SPIKE_MIN_EVIDENCE_GAMES:
                continue
            # His chart standing relative to the injured player: the closest shared
            # column decides — distance 1 is the direct backup.
            hit = dist.get(pid2)
            d_pos = d_slot = d_rel = None
            backs = False
            if hit:
                d_pos, d_slot, d_rel = hit
                backs = d_rel == 1
            candidates.append(SpikeCandidate(
                pid2, names.get(pid2, pid2), pos2.position if pos2 else "",
                round(mins2, 1), bool(hist2[-1].is_starter),
                depth_position=d_pos, depth_slot=d_slot, backs_injured=backs,
                depth_rel=d_rel, evidence_games=len(post2),
                minutes_delta=d_min, usage_delta=d_fga,
                post_minutes=round(post_min, 1) if post_min is not None else None,
                new_role=new_role))
            if d_min is not None or (new_role and post_min is not None):
                measured_any = True

        if measured_any:
            # Measured: the injury has happened on the floor. The measured tier is
            # the roles the injury EXPANDED — candidates whose minutes actually grew
            # by SPIKE_MIN_GAIN (a new rotation role qualifies by existing at all) —
            # ordered by the size of the role they now hold: the starter whose
            # minutes visibly expanded leads the bench risers with the largest raw
            # deltas (Tim, 2027-01-02, on Smith→CHI: "it's clearly claxton who gets
            # more minutes and usage"). The unmeasured tail orders by room (the
            # day-0 read, the season's best predictor); usage delta, chart distance
            # and player id break ties.
            grew = lambda c: (
                (c.minutes_delta is not None and c.minutes_delta >= SPIKE_MIN_GAIN)
                or (c.new_role and (c.post_minutes or 0.0) >= SPIKE_MIN_CAND_MIN))

            def _key(c: SpikeCandidate):
                if grew(c):
                    return (0, -c.minutes_per_game,
                            -(c.usage_delta if c.usage_delta is not None else -99.0),
                            (0, c.depth_rel) if (c.depth_rel is not None
                                                 and c.depth_rel >= 1) else (1, 0),
                            c.player_id)
                return (1, c.minutes_per_game - injured_min,
                        (0, c.depth_rel) if (c.depth_rel is not None
                                             and c.depth_rel >= 1) else (1, 0),
                        c.player_id)
            candidates.sort(key=_key)
            basis = "measured"
        else:
            # Day 0: no game since the injury, so nothing is measured. The chart's
            # read leads (his direct backup first, charted depth next), then ROOM —
            # minutes below the injured player's — descending: on the season's real
            # OUT events that ordering predicted the eventual absorber best
            # (scripts/backtest_usage_spikes.py, 76 events: top-1 19.7% vs 10.5% for
            # the old room GATE, whose defect was excluding the starters, not its
            # ordering). The SPIKE_MIN_CAND_MIN floor keeps the 4-minute
            # benchwarmers the 2026-11-02 correction complained about out of the pool.
            candidates.sort(key=lambda c: (
                (0, c.depth_rel) if (c.depth_rel is not None and c.depth_rel >= 1)
                else (1, c.minutes_per_game - injured_min),
                c.player_id))
            basis = "chart" if dist else "minutes"
        spikes.append(UsageSpike(pid, names.get(pid, pid), team, "OUT",
                                 round(injured_min, 1), tuple(candidates[:max_candidates]),
                                 depth_basis=basis))
    return SpikeWatch(as_of, spikes)
