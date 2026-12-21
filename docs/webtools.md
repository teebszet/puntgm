# Web tools (puntgm.com/tools)

The web surface of the Co-GM: decision boards served from a read-only snapshot of
the fantasy store, behind a Yahoo OAuth gate. The boards show uncertainty (σ,
25–75% bands) instead of bare point projections — the daily digest posts were
retired 2026-11-24 in favor of this surface.

## What's on the page

- **Wire-lines board** (`/api/tools/wire-lines`) — today's stat-line watch: every
  player who crossed a stated threshold (pts > 20, ast > 5, reb > 9, stl > 2,
  blk > 2 — strictly), with his full line, usage-table minutes, and games left
  (OUT → 0). Players who landed exactly on a threshold are listed as near-misses.
  Ties order pts, reb, ast, stl, blk descending, then player_id.
- **Injury watch** (`/api/tools/injury-watch`) — the section under the wire
  (waiver) tab reprising what the retired daily digests carried on injuries and
  likely usage changes: every rostered player whose designation is not ACTIVE
  (severity-first: OUT, then QUESTIONABLE, then freshest, then the biggest
  minutes pool; an OUT designation reads 0 games left), the fresh status
  transitions of the last 7 days (the digest's refresh-log lines, persisted),
  and the usage-spike watch — `engine.signals.injury_usage_spikes` verbatim, so
  the page shows exactly what the digest showed: fresh OUT designations on
  rostered players, candidates = same-position teammates who are not OUT,
  ranked by current minutes (the next man up). Watch list, not a projection:
  the engine does not re-price a teammate's projection when a teammate goes out.
- **Fixture grid** (`/api/tools/fixture-grid`) — a 14-day team×team grid of
  defensive favorability: volume-weighted allowed rates per category
  (previous-season fallback under 5 team-games), direction-aware favorability
  with ranks, and (defense, G/F/C) position cells.
- **Matchup table** (`/api/tools/matchup`) — the live week: per-category
  projections with σ and 25–75% bands, and games-remaining per team (per-day
  scheduled starters whose team plays; bench/IL never count; verified against
  Yahoo's counter).
- **Schedule grid** (`/api/tools/schedule-grid`) — Hashtag-style NBA teams ×
  next-14-days matrix: one cell per scheduled game (`vs`/`@` + opponent),
  tinted by opponent-defense favorability averaged across all categories
  (per-category ×values in the hover), with a league slate-per-day row. Built
  from the same defense model and schedule dedupe as the fixture grid. The
  team-name column is the sticky one (Tim, 2026-12-21) and the G column prices
  the matchup week, not the window: the games REMAINING in the live week on a
  Mon–Fri look, in the next week on a Sat/Sun look (spans from the healed store
  calendar, so re-spanned weeks price correctly; counted from the grid's own
  deduped cells, so the column always agrees with the cells beside it), with
  the 14-day sliding-window total as the last column and the league row's G
  halving the team-games total back to games.
- **Scoreboard** (`/api/tools/scoreboard`, `?week=N`) — per-team weekly tables
  (Tim, 2026-11-30 spec): two selects — a **week** renders 12 tables (one per
  team, the signed-in team's first) and a **team** renders one table per week
  from that team's perspective. Rows are the 12 teams with columns team,
  manager, and the 9 categories; cells carry the actual per-cat numbers (not a
  W-L record), filled by the table owner's win/loss/draw in that category vs
  the row team — green = owner winning (Tim, 2026-12-04 flip) — and the owner's
  real-matchup row is blue-bordered. Every week reads
  Yahoo's own weekly team totals — backfilled from the scoreboard endpoint's
  `team_stats` by `scripts/backfill_matchup_stats.py` into `matchup_team_stats`
  (idempotent; runs daily inside the snapshot pipeline; since 2026-12-04 that
  includes the live week, whose `team_stats` are the running totals) — and
  falls back to the store's banked tally with the source stated in the UI,
  since banked tallies drift from Yahoo when a wire move posts after the
  morning lineup read (week 5 2026-11: store read 4-5, Yahoo scored 2-7). The
  payload still carries the all-pairs records (`pairs`) the 2026-11-27 matrix
  was built on. The scoreboard carries no projections — the Matchup tab keeps
  them; the live week's cells are actuals-to-date and its chip reads
  "Yahoo actuals — week in progress".

  Manager names come from `teams.manager_name`, filled daily by
  `scripts/backfill_team_managers.py` (also inside the snapshot pipeline). Yahoo
  masks manager nicknames behind league privacy on this league (`--hidden--`
  through the teams and scoreboard endpoints, probed 2026-11-30), so the source
  of truth is the commissioner's mapping at
  `/Users/tim/projects/fantasy-nba-gm/data/managers.json` — `{"t.1": "Handle",
  ...}`; a visible Yahoo nickname fills any team the mapping misses. The same
  pass refreshes `team_name` when a team renames on Yahoo (case-only diffs
  ignored). Unnamed teams render as —; gaps are warnings, never snapshot
  failures.
- **Teams** (`/api/tools/teams`) — roster payloads behind the same gate.

The static shell (`site/dist/tools/index.html`) is generated by
`scripts/build_tools.py`; every number arrives from the API. Nothing on the page
is hand-placed.

## Auth

Yahoo OAuth, identity only. Sessions are an HMAC-signed cookie (30 days); the
guid allow-list (`YAHOO_ALLOWED_GUID`) restricts access to Tim's account. Every
`/api/tools/*` route denies without a session (401 — an anonymous tools payload
is a leak). `/api/health` is public and reports `auth_ready`.

## Environment variables

| Var | Purpose |
|-----|---------|
| `SESSION_SECRET` | HMAC key for the session cookie |
| `YAHOO_CLIENT_ID` / `YAHOO_CLIENT_SECRET` | Yahoo OAuth app credentials |
| `YAHOO_REDIRECT_URI` | OAuth callback URL |
| `YAHOO_ALLOWED_GUID` | Yahoo guid allowed to sign in |
| `FANTASY_GM_STORE` | Path to the bundled snapshot (default `api/store/snapshot.sqlite`) |
| `TOOLS_LEAGUE_ID` / `TOOLS_TEAM_ID` | League/team the boards are scoped to |
| `TOOLS_TEAM_BY_GUID` | Optional `guid:team_id` pairs (comma-separated): each signed-in account's own team for the matchup/fixture-grid boards; unmapped guids fall back to `TOOLS_TEAM_ID` |

## Running the API locally

```bash
FANTASY_GM_STORE=data/fantasy_gm.sqlite \
SESSION_SECRET=... YAHOO_CLIENT_ID=... YAHOO_CLIENT_SECRET=... \
YAHOO_REDIRECT_URI=... YAHOO_ALLOWED_GUID=... \
uvicorn api.index:app
```

Without the Yahoo vars the app still serves the static site and 401s the tools
routes (`auth_ready=false`).

## Deploy model (process of record)

- **Push to `main` = production deploy** (Vercel GitHub integration). Branches
  deploy auth-protected previews.
- The Vercel function is self-contained: it imports a **vendored copy** of
  `fantasy_gm` (`api/fantasy_gm/`) and reads a **bundled snapshot**
  (`api/store/snapshot.sqlite`), both committed in-repo. `vercel.json` carries
  `includeFiles: "api/**"` — the glob resolves against the PROJECT ROOT (not the
  function dir), and it must stay scoped to the api tree: under the uv-based
  Python builder (rolled out ~2026-12-16), `includeFiles: "**"` swept the whole
  repo — root `fantasy_gm` source with its `nba_api` imports, plus the build
  venv — into the bundle and builds died at 264.37 MB vs the 225 MB function
  limit (fix `cdadb3c`). Keep it a single string glob; arrays fail validation.
- The committed `site/dist` board is the **board of record**. A rebuild at the
  same `as_of` still shifts every z-score (league-rate/usage drift under the
  fixed date), so re-base only through the explicit rebuild flow — never by
  silently regenerating the committed board.
- **Daily data**: the 14:30 HKT launchd wrapper refreshes the wires, then
  `~/.buzz/scripts/puntgm_daily_snapshot.sh` commits a fresh snapshot to main
  (idempotent no-op when unchanged). It converges the `fnba-webtools-main`
  worktree to origin/main first.
- `scripts/deploy_webtools.py` (Vercel CLI deploys) is **legacy**.

## Store vs Yahoo

The snapshot is the store's read of Yahoo data and is the basis of record for
the boards. Known drift (the transaction-ingest gap — roster moves fetched but
never stored, so wire moves can mis-attribute by up to a day of games) is
tracked in the fantasy-nba-gm channel; Yahoo's scoreboard API is the
ground-truth check.

## Verifying a tools-page change before shipping

The pytest suite never executes the page's JavaScript, so a green suite proves
nothing about the generated page — two bugs shipped that way (a dropped helper,
then an undefined variable) before this gate existed. Any change to
`scripts/build_tools.py` (or to payload code the page renders) runs this first.
Setup once — jsdom is deliberately not a repo dependency:

```
mkdir -p /tmp/jsdom-smoke && cd /tmp/jsdom-smoke && npm init -y >/dev/null && npm i jsdom && cd -
```

Then, from the repo root:

```
python scripts/dump_scoreboard_payloads.py /tmp/jsdom-smoke/payloads.json
python scripts/build_tools.py
NODE_PATH=/tmp/jsdom-smoke/node_modules node scripts/smoke_tools_ui.cjs
```

For changes to the generated JavaScript itself, also run eslint's `no-undef`
over the whole extracted script — it statically flags any dangling name (the
`sbShort` / `real` class). Extract the `<script>` block from
`site/dist/tools/index.html` into a `.js` file next to an eslint flat config
whose `languageOptions.globals` carries the browser globals the page uses
(document, window, fetch, console, URLSearchParams, location, history,
setTimeout, requestAnimationFrame, navigator) and `rules: { "no-undef":
"error" }`, then `npx eslint@9 -c <config> page.js`. Trust a zero only with a
positive control: revert the fix in a copy and confirm the sweep reproduces
the error on those bytes.

