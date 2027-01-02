# Evidence-based usage spikes — 2027-01-02

Tim, 2027-01-02: "the depth charts still didn't help the waiver injury replacement
tool. those suggested minutes changes are mostly wrong, eg jalen smith goes down,
it's clearly claxton who gets more minutes and usage"

## The Smith case, read from the store

Jalen Smith (1630188, CHI, F-C) OUT (calf) from 2026-12-19. The watch (as_of
12-20/12-22, Rotowire chart era — CHI uncharted) suggested **Noa Essengue, Dailyn
Swain, Zach Collins** — bench players 11-15 mpg. What the floor did after Smith's
last game (12-18), from `usage_role`:

| player | pre → post min/gm | fga |
|---|---|---|
| Nic Claxton | 21.8 → 27.3 (**+5.1**) | 4.6 → 6.5 (+1.9) |
| Caleb Wilson | benched a month → **21.0 new role** | → 10.0 |
| Leonard Miller | 9.5 → 16.7 (+7.3) | +3.0 |
| Zach Collins | 10.0 → 13.3 (+3.3) | −0.6 |
| Noa Essengue | 15.7 → 15.0 (−0.7) | +0.4 |
| Dailyn Swain | 13.0 → 8.0 (−5.0) | −2.2 |

Every name the watch suggested went flat or negative; both real absorbers were
**excluded before ranking** by the `SPIKE_MIN_GAP = 8.0` room gate (they play MORE
than the injured player did — the gate structurally excludes starters) and the
chart-distance re-rank only boosts players charted *behind* the injured player.
The engine ranked by theory while the measured answer sat in `usage_role`.

## What shipped

`injury_usage_spikes` (fantasy_gm/engine/signals.py) now ranks by evidence:

1. Pool: same team, shared listed slot OR shared chart column, not OUT. **The room
   gate is gone** — a starter above the injured player absorbs too. Floor:
   rotation minutes (≥ 8 mpg pre) or ≥ 2 post-injury games; a one-game scrub never
   enters.
2. Anchor: the injured player's last game before the OUT landed. Once any teammate
   has played past it, candidates rank by the role the injury handed them:
   measured gain ≥ `SPIKE_MIN_GAIN` (4.0) over a **21-day-capped** last-5 baseline
   (`SPIKE_BASELINE_DAYS` — Wilson's October 32-mpg baseline is the coach's past,
   not his going-in role), or a new rotation role (`new_role`), ordered by the size
   of the role they now hold; usage (fga) delta, chart distance, player id break
   ties. `depth_basis` reads "measured".
3. Day 0 (no game since the injury): chart-behind distance first, then ROOM
   (injured minutes − his) descending — chosen by backtest (below), un-gated with
   the 8-mpg floor.

Payload/UI: `minutes_gap` is gone; candidates carry `evidence_games`,
`minutes_delta`, `usage_delta`, `post_minutes`, `new_role`; the row renders
"23.3 → 28.4 min/gm (+5.1 since out), +2.1 fga, 6 gm" — the numbers cite the games
they measured.

Smith, as_of 2027-01-02, through the payload: **Claxton** +5.1 min / +2.1 fga,
28.4 mpg, starter · **Caleb Wilson** new role 21.0 · **Leonard Miller** +7.3.

## Backtest (scripts/backtest_usage_spikes.py, 76 judged events, 2026-27)

Truth = the teammate with the largest measured gain over the first 3 games after
the injury (≥ 4.0 min); 13 events had no measurable absorber and are excluded.

| regime | rule | top-1 | top-3 | mean rank of truth |
|---|---|---|---|---|
| day 0 | old (room gate + minutes + chart) | 10.5% | 32.9% | 2.50 |
| day 0 | minutes, un-gated | 2.6% | 22.4% | 5.31 |
| day 0 | chart only | 3.9% | 27.6% | 4.91 |
| day 0 | **chart + room (shipped fallback)** | **19.7%** | **39.5%** | 3.29 |
| measured | old | 11.8% | 38.2% | 2.47 |
| measured | **measured (shipped)** | **40.8%** | **90.8%** | 2.09 |

The old gate's ordering insight was sound; its defect was excluding the starters.
The measured regime — where the tool lives from the first missed game on — is 3.5×
the old rule at top-1 and puts the true absorber in the named three 90.8% of the
time. Day-0 top-1 differences are small (n=76); no day-0 theory predicts well —
the tool's honest day-0 value is the chart's direct-backup read.

## Tests

587 passed (+2: measured regime at payload level, one-game-scrub exclusion;
signals tests rewritten for the new semantics, incl. no-room-gate pool and
new-role cases; pinned-layout chart test corrected — the column head is the
direct backup once the gap gate stops hiding him). UI smoke: zero page errors,
payload carries the measured fields, "minutes_gap" asserted gone.
