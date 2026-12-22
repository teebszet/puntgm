---
title: "Depth-chart feed widened to nbadepthcharts.com — 30/30 teams (2026-12-23)"
tags: [puntgm, depth-charts, injury-watch]
status: active
created: 2026-12-23
---

# Depth-chart source: nbadepthcharts.com (2026-12-23)

Tim's 2026-12-23 go (`1ec928ed`, items 1+2) on the 12-21 ask ("Rotowire charts
only 5/30 teams — want wider coverage?"), after re-certifying the Yahoo
negatives the same day.

## Yahoo re-certified negative (item 1's answer)

2026-12-23 re-probe: fantasy API `team/.../depthcharts` and
`league/.../depthcharts` both 400; the roster payload carries zero
depth/starter/backup/second_unit/lineup strings; sports.yahoo.com depth-chart
URL patterns all 404 (identical 162,588-byte SPA shell) for NBA AND NFL. No
Yahoo surface exists to use.

## The source

**nbadepthcharts.com** — one public page (200 via curl, ~267 KB, Deno-Deploy
hosted, "Updated daily for all 30 teams"). Rejected alternatives the same day:
RealGM (403 Cloudflare with browser headers), fantasypros (404),
hashtagbasketball (404), cbssports (406), basketballmonster (302→login).

Markup decode (receipted against the 2026-12-23 fetch, /tmp/probe3.html):
- 30 `<div class="team-card" id="team-<slug>">` cards; the team key is the ESPN
  CDN logo code (`.../500/atl.png`); ESPN's code differs from the store's abbr
  for six teams (`gs→GSW, no→NOP, ny→NYK, sa→SAS, utah→UTA, wsh→WAS`), rest 1:1.
- One `<table class="dc-table">` per card; tier-major grid: header row names
  the tiers (Starters / 2nd String / 3rd String / Other), subhead row = 16 th's,
  every data row = 16 cells (4 tiers × Pos/Player/MPG/GP), colspan-expanded
  fillers (`dc-empty` '--') close exhausted tiers.
- Cell position lists ('C/PF') put a player in every listed position's chain.
  One site typo on the page: 'SF/SGPF' (a jammed token) — the parser decomposes
  known position codes deterministically instead of failing the whole feed.
- Annotation decode: `background:#b91c1c` (66 cells) = Injured → flag 'Out';
  `dc-strike` on the inner name span (13 cells = exactly the Long-Term overlay's
  13 players) = Long-Term → flag 'OFS' (strike wins over the red);
  `dc-inj-dtd` (44 cells) = Day-to-Day → flag 'Ques'; `#ff99ff` (15 cells) =
  "OPEN Standard/2-WAY" roster-slot placeholders → skipped, NOT day-to-day;
  blue = New Team, purple = Rookie, italic = Two-Way (annotations, not parsed).
- `dc-draft-num` spans ('(52)') are nested INSIDE the dc-name span — strip
  before the name-span match, and `html.unescape` names ('Kel&#x27;el Ware').
- The update-date span is JS-filled → known_from = fetch date (ET).
- NOT ANNOTATION-COUPLED: `dc-fa` / `dc-gone` footnotes sit below each table
  (NOTABLE FAs / GONE) — outside the dc-table slice, never parsed as rows.

**Semantics: a long-term injured player sits IN PLACE at his natural slot**
(Turner MIL C1, Holmgren OKC C-slot, Embiid PHI, Wembanyama SAS) — the chain
read tier-by-tier is the live rotation, which is exactly the layout the watch's
distance logic reads. Rotowire pins long-term injuries to the column bottom and
needed a live-order workaround; this source needs none.

## Why NDC everywhere (not Rotowire-preferred per team)

One source, one semantics. Mixing Rotowire's bottom-pinned layout with NDC's
in-place layout across teams would make "distance behind the injured player"
mean two different things on one page. Rotowire stays as the fallback source
(`--source rotowire`, and automatic fallback when NDC fetch/parse fails) — a
degraded-but-real 5-team feed beats no feed for a day.

## Live run (2026-12-23, scratch copy of the store)

`30/30 teams charted (paywalled: none), 805 charted players (per (team,position)
rows; 526 player cells), 774 name-resolved = 96.1%`; the 31 unmatched rows are
the fringe set (rookies, two-way/G-League: Veesaar, Dёmin [Cyrillic ё],
Quaintance, …) plus 4 ambiguous (never-guess keeps '') — the engine treats
uncharted as chart-silent. main() refuses to store any parsed team code the
store's games table does not carry (abbr-space drift guard).

Watch impact (payload dump against the scratch store): depth-tagged candidates
**12 → 63** (Rotowire 5/30 → NDC 30/30), 12 direct-backup tags; Myles Turner →
Sims +3 (matches the 12-21 Rotowire reading), De'Aaron Fox → Jordan McLaughlin
DIRECT. Fixture: `tests/fixtures/nbadepthcharts_20261223.html` (real ATL+BOS
cards; exercises draft-num, strike, injured, DTD, OPEN, ragged rows, footnote).
