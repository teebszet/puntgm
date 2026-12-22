---
title: "Games-remaining counter calibration — the doubtful-netting fix and what the probes found (2026-12-23)"
tags: [puntgm, games-remaining, yahoo-calibration, injury-watch]
status: active
created: 2026-12-23
---

# Games-remaining counter calibration (2026-12-23)

Tim's 2026-12-23 go (`1ec928ed`, item 2) ships the 2026-12-10 offer: net DOUBTFUL
players' games out of `games_remaining` the way Yahoo's counter does. This log
receipts the recalibration probes that decision rests on, and what they found
beyond the fix.

## The fix

`fantasy_gm/webtools/payloads.py` `games_remaining` now skips rostered players
whose availability status is in `_NETTED_STATUSES = {"OUT", "DOUBTFUL"}`;
QUESTIONABLE still prices (a Q player may play). Test:
`tests/test_webtools_payloads.py::test_games_remaining_nets_doubtful_not_questionable`
(P1 healthy 2 games + P2 DOUBTFUL 3 netted + P3 QUESTIONABLE 2 counted → 4).
The 2026-12-10 live-page gap Tim saw (tab 21 v 25 vs Yahoo 21 v 21) was exactly
the doubtful pair's games (OG Anunoby + Klay Thompson, 2+2 QUESTIONABLE-turned-DOUBTFUL
games across NYK/MIA Dec 10+12), so the fix closes that specific page gap.

## Probes (all in ~/.buzz/.scratch/, read-only against the live store)

- `puntgm_counter_calibration_1223.py` (+ `.json`) — fetches the current week's
  Yahoo scoreboard (`league/478.l.25733/scoreboard;week=9`, Bearer token from
  `~/projects/fantasy-nba-gm/data/yahoo_access_token.txt`) and compares Yahoo's
  `team_remaining_games.total.remaining_games` against our counter under three
  net rules (A: OUT only, B: OUT+DOUBTFUL, C: OUT+DOUBTFUL+QUESTIONABLE).
- `puntgm_roster_diff_1223.py` (+ `.json`) — all 12 Yahoo rosters via the
  standalone `team/<key>/roster` resource, diffed vs the store (adds/drops/slot/status).
- `puntgm_calendar_check2_1223.py` — ESPN schedule cross-check of the store's
  games calendar (UTC→America/New_York conversion, abbr normalization
  WSH→WAS, GS→GSW, NO→NOP, SA→SAS, UTAH→UTA, NY→NYK).
- `puntgm_rule_matrix_1223.py` (+ `.json`) — cap ∈ 8..13 × net-subset matrix
  per team, from our calendar.

## Findings

1. **Roster/status staleness is real and was the page-gap's other half.** 9 of
   12 teams have adds/drops since the last wire pass (Tim's own t.8 added
   Vučević, dropped Mitchell Robinson); status drift too (Curry A→Q, Morant
   OUT→Q, Embiid Q→O). Any counter comparison against a stale store reads the
   wrong roster, not the wrong rule.
2. **The store's calendar is CLEAN.** ESPN cross-check over 12-22..12-27:
   0/30 teams drift. Earlier "drift" readings were UTC-truncation and abbr
   artifacts, not data problems.
3. **No uniform (cap, net) rule reproduces Yahoo exactly.** Best fit
   (cap=10/day remaining, net 'O') matches 8/12 teams; the 4 misses correlate
   with same-day wire adds — Yahoo's counter appears to recompute on a daily
   cycle against ITS current rosters, so a live league mid-churn cannot be
   matched point-for-point by a daily-snapshot pipeline. Two historical
   verifications also disagree with each other (10-26: per-day STARTERS-only,
   bench never counts; 11-30: bench counts, OUT-only matched 12/12) — the
   counter's exact semantics have never been stable across weeks.
4. **QUESTIONABLE definitely counts** on live data (t.5: five Q players, all
   priced; netting Q gives 23 vs Yahoo's 35) — so rule C is wrong, rule B is
   the only defensible step, and it is exactly what the 12-10 page evidence asked for.

## Decision

- Ship ONLY the net-DOUBTFUL change (12-10 UI evidence, no DOUBTFUL players
  rostered today, so no live number moves today — the fix is future-proofing
  for the first doubtful designation).
- Park the per-day cap model: no uniform rule fits, and matching Yahoo's
  intra-day recompute would couple our pipeline to a schedule we cannot observe.
  Re-verify at the next wire pass instead (compare the tab against Yahoo after
  a wire pass refreshes the store's rosters — the staleness confound removed).

## Receipts

- Probe outputs: `~/.buzz/.scratch/puntgm_counter_calibration_1223.json`,
  `puntgm_roster_diff_1223.json`, `puntgm_rule_matrix_1223.json`.
- Live-week calibration read (2026-12-23): 8/12 exact under (cap 10, net O);
  failures t.2 −2, t.3 +1, t.6 −4, t.7 −4, t.10 −1 — all with same-day adds.
- Store calendar: ESPN 0/30 drift, window 12-22..12-27.
