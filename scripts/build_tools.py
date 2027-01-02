"""Generate the puntgm.com /tools page (site/dist/tools/index.html).

Static shell only — every number arrives from the API (/api/tools/*), which serves
the webtools payloads behind the Yahoo gate. Keeping the page a generated artifact
preserves the site's one rule (nothing published here is hand-placed): the deploy
script runs build_site.py first, then this, so a dist is always reproducible from
the two generators in order.
"""

from __future__ import annotations

import argparse
from pathlib import Path

PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>puntgm — tools</title>
<style>
  :root { --bg:#0d1117; --card:#151b23; --line:#232c38; --ink:#e6edf3;
          --mut:#8b98a8; --good:#4cc38a; --bad:#e06c75; --warn:#e0a458;
          --acc:#4cc38a; --link:#6cb6ff; }
  * { box-sizing: border-box; }
  body { margin:0; font:14px/1.45 -apple-system,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;
         color:var(--ink); background:var(--bg); }
  header { display:flex; align-items:center; gap:12px; padding:10px 16px;
           background:var(--card); border-bottom:1px solid var(--line);
           position:sticky; top:0; z-index:2; }
  header h1 { font-size:16px; margin:0 auto 0 0; }
  header .who { color:var(--mut); font-size:12px; }
  button { font:inherit; padding:5px 12px; border-radius:6px; border:1px solid var(--line);
           background:var(--card); color:var(--ink); cursor:pointer; }
  button.acc { background:var(--acc); border-color:var(--acc); color:#0a1016;
               font-weight:600; }
  main { max-width:1200px; margin:0 auto; padding:14px 16px 60px; }
  nav.tabs { display:flex; gap:6px; margin:4px 0 14px; }
  nav.tabs button { border-radius:999px; }
  nav.tabs button[aria-selected="true"] { background:var(--ink); color:var(--bg);
                                          border-color:var(--ink); }
  .meta { color:var(--mut); font-size:12.5px; margin:0 0 8px; }
  .tscroll { overflow:auto; border:1px solid var(--line); border-radius:8px;
             background:var(--card); }
  table { border-collapse:collapse; width:100%; background:var(--card); }
  th,td { padding:6px 9px; border-bottom:1px solid var(--line); text-align:right;
          white-space:nowrap; font-variant-numeric:tabular-nums; }
  th { font-size:11.5px; text-transform:uppercase; letter-spacing:.04em; color:var(--mut);
       background:#121a23; position:sticky; top:0; z-index:1; }
  th.l,td.l { text-align:left; }
  tbody tr:hover td { background:#131a22; }
  b.win { color:var(--ink); text-decoration:underline 2px var(--acc); }
  .chip { display:inline-block; padding:1px 8px; border-radius:999px; font-size:11.5px;
          font-weight:600; }
  .chip.safe { background:#12281d; color:var(--good); }
  .chip.live { background:#12233a; color:var(--link); }
  .chip.gone { background:#2d1518; color:var(--bad); }
  .chip.out { background:#2d1518; color:var(--bad); }
  .chip.il  { background:#2a2113; color:var(--warn); }
  .chip.q   { background:#2a2113; color:var(--warn); }
  /* A chip sitting mid-sentence inherits the cell's font size — at the badge
     size it read smaller than the text around it (Tim, 2026-12-21). */
  .chip.mid { font-size: inherit; }
  .bar { position:relative; height:8px; background:#232c38; border-radius:4px;
         min-width:90px; }
  .bar i { position:absolute; inset:0 auto 0 0; border-radius:4px; background:var(--link); }
  .cellcats { display:grid; grid-template-columns:repeat(9,12px); gap:1px; margin-top:2px; }
  .cellcats span { height:10px; border-radius:2px; background:#26303c; }
  .favor { cursor:default; }
  .stick { position:sticky; left:0; background:var(--card); }
  th.stick { z-index:2; background:#121a23; }
  .card { background:var(--card); border:1px solid var(--line); border-radius:8px;
          padding:10px 12px; margin-bottom:14px; }
  .card .tscroll { border:0; background:transparent; }
  tr.sbowner td { background:#182331; }
  tr.sbreal td { box-shadow: inset 0 2px 0 var(--link), inset 0 -2px 0 var(--link); }
  tr.sbreal td:first-child { box-shadow: inset 2px 0 0 var(--link), inset 0 2px 0 var(--link), inset 0 -2px 0 var(--link); }
  tr.sbreal td:last-child { box-shadow: inset -2px 0 0 var(--link), inset 0 2px 0 var(--link), inset 0 -2px 0 var(--link); }
  section[hidden] { display:none; }
  .err { color:var(--bad); }
  .foot { color:var(--mut); font-size:12px; margin-top:8px; }
</style>
</head>
<body>
<header>
  <h1>puntgm tools</h1>
  <span class="who" id="who"></span>
  <button id="authbtn" class="acc"></button>
</header>
<main>
  <nav class="tabs" role="tablist">
    <button data-tab="wire" aria-selected="true">Wire lines</button>
    <button data-tab="matchup" aria-selected="false">Matchup</button>
    <button data-tab="grid" aria-selected="false">Fixture grid</button>
    <button data-tab="schedule" aria-selected="false">Schedule grid</button>
    <button data-tab="scoreboard" aria-selected="false">Scoreboard</button>
  </nav>
  <section id="wire"></section>
  <section id="matchup" hidden></section>
  <section id="grid" hidden></section>
  <section id="schedule" hidden></section>
  <section id="scoreboard" hidden></section>
</main>
<script>
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s).replace(/[&<>"]/g, c =>
  ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const dash = (v) => (v === null || v === undefined || v === '') ? '—' : esc(v);

async function api(path) {
  const r = await fetch(path, { credentials: 'include' });
  if (r.status === 401) throw { auth: true };
  if (!r.ok) throw { message: (await r.json()).error || ('HTTP ' + r.status) };
  return r.json();
}

function meUI() {
  return api('/api/auth/me').then(me => {
    if (me.signed_in) {
      $('who').textContent = 'signed in · ' + me.guid;
      $('authbtn').textContent = 'Sign out';
      $('authbtn').onclick = () => location.href = '/api/auth/logout';
    } else {
      $('who').textContent = '';
      $('authbtn').textContent = 'Sign in with Yahoo';
      $('authbtn').onclick = () => location.href = '/api/auth/login';
    }
    return me.signed_in;
  }).catch(() => false);
}

function deny(el, err) {
  el.innerHTML = err && err.auth
    ? '<p class="meta">Sign in with Yahoo to use the tools.</p>'
    : '<p class="err">Failed to load: ' + esc(err && err.message || 'unknown') + '</p>';
}

/* ---- wire lines ------------------------------------------------------ */
async function loadWire() {
  const el = $('wire');
  try {
    const d = await api('/api/tools/wire-lines');
    const slate = d.slate;
    const rows = d.rows.map(r => `<tr>
      <td class="l">${esc(r.name)}</td><td>${esc(r.nba_team)}</td>
      <td>${r.out ? '<span class="chip out">OUT</span>' : dash(r.games_left)}</td>
      <td>${dash(r.minutes)}</td>
      ${['pts','reb','ast','stl','blk','fg3m','tov'].map(c =>
        `<td>${r.beat.includes(c) ? '<b class="win">' + esc(Math.round(r.stats[c])) + '</b>'
                                  : esc(Math.round(r.stats[c]))}</td>`).join('')}
      <td>${dash(r.fg_pct)}</td><td>${dash(r.ft_pct)}</td>
    </tr>`).join('');
    const near = d.near_misses.map(r => `<tr>
      <td class="l">${esc(r.name)}</td><td>${esc(r.nba_team)}</td>
      <td class="l">${esc(r.at.join(', '))}</td>
      <td>${dash(r.minutes)}</td>
      <td>${esc(Math.round(r.stats.pts))}</td><td>${esc(Math.round(r.stats.reb))}</td>
      <td>${esc(Math.round(r.stats.ast))}</td><td>${esc(Math.round(r.stats.stl))}</td>
      <td>${esc(Math.round(r.stats.blk))}</td>
    </tr>`).join('');
    el.innerHTML = `
      <p class="meta">Games of ${esc(d.game_date)} · slate ${slate.games} games,
        ${slate.finals} banked · ${esc(String(d.rostered_count))} rostered, wire =
        everyone else · thresholds strictly more than: &gt;20 pts, &gt;5 ast, &gt;9 reb,
        &gt;2 stl, &gt;2 blk · gm left = his NBA team's scheduled games this week
        (week ${esc(d.week ? d.week.start + ' → ' + d.week.end : 'n/a')})</p>
      <div class="tscroll"><table><thead><tr><th class="l">Player</th><th>NBA</th><th>gm left</th><th>min</th>
        <th>pts</th><th>reb</th><th>ast</th><th>stl</th><th>blk</th><th>3pm</th>
        <th>tov</th><th>fg%</th><th>ft%</th></tr></thead><tbody>${rows}</tbody></table></div>
      <p class="foot">ft% “—” = no free-throw attempts · underlined = beat the threshold</p>
      ${near ? `<p class="meta">Near misses — exactly at a threshold, none beaten:</p>
      <div class="tscroll"><table><thead><tr><th class="l">Player</th><th>NBA</th><th class="l">at</th><th>min</th>
        <th>pts</th><th>reb</th><th>ast</th><th>stl</th><th>blk</th></tr></thead>
        <tbody>${near}</tbody></table></div>` : ''}`;
  } catch (err) { deny(el, err); return; }
  try { await loadInjuryWatch(el); } catch (err) {
    el.insertAdjacentHTML('beforeend', '<p class="err">Injury watch failed to load: '
      + esc(err && err.message || 'unknown') + '</p>');
  }
}

/* ---- injury watch ---------------------------------------------------- */
// The retired daily digests' injuries + usage-spike content, reprised as a
// section under the wire (waiver) tab: rostered players' designations, the
// fresh status changes, and who absorbs an injured teammate's minutes.
async function loadInjuryWatch(el) {
  const d = await api('/api/tools/injury-watch');
  const chip = s => `<span class="chip ${s === 'OUT' ? 'out' : 'q'}">${esc(s)}</span>`;
  const chipMid = s => `<span class="chip mid ${s === 'OUT' ? 'out' : 'q'}">${esc(s)}</span>`;
  const wk = d.week ? d.week.start + ' → ' + d.week.end : 'n/a';
  const inj = d.injuries.map(r => `<tr>
    <td class="l">${esc(r.name)}</td><td>${esc(r.nba_team || '')}</td>
    <td>${chip(r.status)}</td><td>${dash(r.since)}</td>
    <td>${r.minutes === null ? '—' : esc(r.minutes.toFixed(1))}</td>
    <td>${dash(r.games_left)}</td>
    <td class="l">${dash(r.note)}</td></tr>`).join('');
  const chg = d.changes.map(r => `<tr>
    <td class="l">${esc(r.name)}</td><td>${esc(r.nba_team || '')}</td>
    <td class="l">${chip(r.from_status)} → ${chip(r.to_status)}</td>
    <td>${esc(r.date)}</td></tr>`).join('');
  const depthTag = c => c.depth_position == null ? '' :
    (c.backs_injured ? ` · direct backup at ${esc(c.depth_position)}`
      : (c.depth_rel >= 2 ? ` · +${esc(c.depth_rel)} depth at ${esc(c.depth_position)}` : ''));
  // Measured rows cite the games they measured (delta since the injury, his level
  // now); day-0 rows carry only the chart/minutes read — nothing is measured yet.
  const candTxt = c => {
    const signed = x => `${x >= 0 ? "+" : ""}${x.toFixed(1)}`;
    const core = c.evidence_games > 0 && (c.minutes_delta != null || c.new_role)
      ? `${esc(c.position)}, ${c.minutes_delta != null
          ? `${esc((c.minutes_per_game - c.minutes_delta).toFixed(1))} → ${esc(c.minutes_per_game.toFixed(1))} min/gm (${esc(signed(c.minutes_delta))} since out)`
          : `new role, ${esc((c.post_minutes || 0).toFixed(1))} min/gm since out`}`
      : `${esc(c.position)}, ${esc(c.minutes_per_game.toFixed(1))} min/gm`;
    const fga = c.evidence_games > 0 && c.usage_delta != null && c.usage_delta > 0
      ? `, +${esc(c.usage_delta.toFixed(1))} fga` : '';
    const ev = c.evidence_games > 0 ? `, ${esc(String(c.evidence_games))} gm` : '';
    const role = c.is_starter ? ', starter' : '';
    return `${esc(c.name)} (${core}${fga}${ev}${role}${depthTag(c)})`;
  };
  const spk = d.usage_spikes.map(s => `<tr>
    <td class="l">${esc(s.name)} (${esc(s.nba_team)}, ${chipMid(s.status)})
      was ${esc(s.minutes.toFixed(1))} min/gm</td>
    <td class="l">${s.candidates.map(candTxt).join('; ')}</td></tr>`).join('');
  const chartNote = d.depth_chart && d.depth_chart.known_from
    ? ` · depth chart ${esc(d.depth_chart.source || 'Rotowire')} covers ${esc(String(d.depth_chart.teams))}/30 teams` : '';
  el.insertAdjacentHTML('beforeend', `
    <p class="meta" style="margin-top:22px">Injuries &amp; likely usage changes —
      the retired daily digests' injury + usage-spike content, reprised:
      fresh changes first, then the usage watch, then the full designation list ·
      ${esc(String(d.n_rostered))} rostered players read, ${esc(String(d.injuries.length))}
      carry a designation (OUT first, then newest) · week ${esc(wk)} · basis ${esc(d.as_of)}${chartNote}</p>
    ${chg ? `<p class="meta">Fresh status changes (last 7 days):</p>
      <div class="tscroll"><table><thead><tr><th class="l">Player</th><th>NBA</th>
      <th class="l">Change</th><th>Date</th></tr></thead><tbody>${chg}</tbody></table></div>` : ''}
    ${spk ? `<p class="meta">Likely usage changes — who absorbs the minutes:</p>
      <div class="tscroll"><table><thead><tr><th class="l">Out (was min/gm)</th>
      <th class="l">Watch</th></tr></thead><tbody>${spk}</tbody></table></div>
      <p class="foot">Watch list, not a projection: the engine does not yet re-price a
      teammate's projection when a teammate goes out — candidates are his same-position
      teammates who are not OUT themselves. Ranking: once games have been played since
      the injury, the roles it measurably expanded (minutes gained over his baseline),
      biggest current role first — the numbers cite the games they measured. Before
      that first game, the daily depth chart (his direct backup first, then charted
      depth), current minutes everywhere the chart is silent.</p>` : ''}
    ${inj ? `<p class="meta">Full injury list:</p>
      <div class="tscroll"><table><thead><tr><th class="l">Player</th><th>NBA</th>
      <th>Status</th><th>Since</th><th>min/gm</th><th>gm left</th><th class="l">Reason</th></tr></thead>
      <tbody>${inj}</tbody></table></div>`
      : '<p class="foot">Every rostered player is ACTIVE.</p>'}`);
}

/* ---- matchup --------------------------------------------------------- */
async function loadMatchup() {
  const el = $('matchup');
  try {
    const d = await api('/api/tools/matchup');
    const rows = d.categories.map(r => `<tr>
      <td class="l">${esc(r.category)}</td>
      <td><b>${dash(r.mine)}</b> <span style="color:var(--mut)">±${dash(r.mine_std)}
        [${dash(r.mine_lo)}–${dash(r.mine_hi)}]</span></td>
      <td><b>${dash(r.opp)}</b> <span style="color:var(--mut)">±${dash(r.opp_std)}
        [${dash(r.opp_lo)}–${dash(r.opp_hi)}]</span></td>
      <td><div class="bar"><i style="width:${Math.round((r.win_prob) * 100)}%"></i></div></td>
      <td>${Math.round(r.win_prob * 100)}%</td>
      <td><span class="chip ${esc(r.label)}">${esc(r.label)}</span></td>
    </tr>`).join('');
    el.innerHTML = `
      <p class="meta">${esc(d.team_name)} vs ${esc(d.opponent_name)} · week
        ${esc(d.period_start)} → ${esc(d.period_end)} · games remaining:
        ${dash(d.games_remaining.mine)} vs ${dash(d.games_remaining.opp)}
        (Yahoo-comparable: per-day scheduled starters, bench/IL/OUT never count)</p>
      <p class="meta"${d.banked_stale ? ' style="color:#d05a63"' : ''}>${esc(d.banked_note)}</p>
      <div class="tscroll"><table><thead><tr><th class="l">Cat</th><th>Yours</th><th>Theirs</th>
        <th></th><th>Win%</th><th>Read</th></tr></thead><tbody>${rows}</tbody></table></div>
      <p class="foot">25th–75th percentile bands from actual per-game σ. A band that
        spans the opponent's number is a coin flip, not a projection — the label
        says which categories are decided.</p>`;
  } catch (err) { deny(el, err); }
}

/* ---- fixture grid ---------------------------------------------------- */
async function loadGrid() {
  const el = $('grid');
  try {
    const d = await api('/api/tools/fixture-grid');
    const cats = d.cats;
    const color = f => f == null ? '#26303c'
      : f > 1.10 ? '#2f9e5b' : f > 1.03 ? '#1d5c38'
      : f < 0.90 ? '#d05a63' : f < 0.97 ? '#6e2a30' : '#313b47';
    const head = `<tr><th class="l">Player</th><th></th><th class="l">Slot</th>` +
      d.dates.map(dt => `<th>${esc(dt.slice(5))}</th>`).join('') + '</tr>';
    const rows = d.players.map(p => `<tr>
      <td class="l">${esc(p.name)} ${p.status
        ? `<span class="chip ${esc(p.status.toLowerCase())}">${esc(p.status)}</span>` : ''}</td>
      <td>${esc(p.nba_team || '')}</td><td class="l">${esc(p.slot)}</td>
      ${d.dates.map(dt => {
        const g = (p.games || []).find(x => x.date === dt);
        if (!g) return '<td style="color:var(--mut)">·</td>';
        const chips = cats.map(c => {
          const f = g.favorability[c];
          const tip = f ? `${c}: ×${f.favor} (rank #${f.rank ?? '?'}, ${f.basis})` : c;
          return `<span class="favor" title="${esc(tip)}" style="background:${color(f && f.favor)}"></span>`;
        }).join('');
        return `<td class="l"><span style="font-size:12px">${esc(g.is_home ? 'vs ' : '@ ')}${esc(g.opponent)}</span>
          <div class="cellcats">${chips}</div></td>`;
      }).join('')}
    </tr>`).join('');
    const legend = `<span style="display:inline-block;width:10px;height:10px;background:#2f9e5b;border-radius:2px"></span> good
      &nbsp;<span style="display:inline-block;width:10px;height:10px;background:#d05a63;border-radius:2px"></span> bad —
      favorability ×league average allowed at that player's position (hover a cell for the number)`;
    el.innerHTML = `
      <p class="meta">Your roster × next ${d.days} days, per-game opponent favorability per
        category. ${legend}</p>
      <div class="tscroll" style="max-height:70vh">
      <table><thead>${head}</thead><tbody>${rows}</tbody></table></div>
      <p class="foot">Basis: ${d.team_games} team-games of 2026-27 box scores
        (${esc(JSON.stringify(d.team_basis || {})).slice(0, 0)}rate cats volume-weighted;
        thin samples fall back to last season).</p>`;
  } catch (err) { deny(el, err); }
}

/* ---- schedule grid (NBA teams × days, Hashtag-style) ----------------- */
async function loadSchedule() {
  const el = $('schedule');
  try {
    const d = await api('/api/tools/schedule-grid');
    const wdOf = dt => ['Sun','Mon','Tue','Wed','Thu','Fri','Sat'][
      new Date(dt + 'T12:00:00Z').getUTCDay()];
    const color = f => f == null ? 'transparent'
      : f > 1.06 ? '#1f6f45' : f > 1.02 ? '#1d5c38'
      : f < 0.94 ? '#a83a44' : f < 0.98 ? '#6e2a30' : '#313b47';
    const win = d.matchup_week
      ? `matchup week ${d.matchup_week.week} `
        + `(${esc(d.matchup_week.start.slice(5))}–${esc(d.matchup_week.end.slice(5))}`
        + `${d.matchup_week.kind === 'next' ? ', next' : ', current'})`
      : 'no matchup week in the store';
    const head = `<tr><th class="l stick">Team</th><th>G</th>` +
      d.dates.map(dt => `<th>${esc(dt.slice(5))}<br><span style="opacity:.55">${wdOf(dt)}</span></th>`).join('') +
      `<th>${d.days}d</th></tr>`;
    const lg = `<tr><td class="l stick" style="color:var(--mut)"># games</td>` +
      `<td style="color:var(--mut)">${dash(d.league_week_games)}</td>` +
      d.dates.map((dt, i) => `<td style="color:var(--mut)">${d.league_games_by_date[i]}</td>`).join('') +
      `<td style="color:var(--mut)">${d.league_games_by_date.reduce((a, b) => a + b, 0)}</td></tr>`;
    const rows = d.teams.map(t => `<tr>
      <td class="l stick">${esc(t.team)}</td><td><b>${dash(t.games_week)}</b></td>
      ${d.dates.map(dt => {
        const c = t.cells[dt];
        if (!c) return '<td style="color:var(--mut)">·</td>';
        const tip = Object.entries(c.favor_by_cat).map(([k, v]) => k + ' ×' + v).join(' · ');
        return `<td title="${esc(tip || 'no defense data for this opponent yet')}"
                     style="background:${color(c.favor)}">${c.is_home ? 'vs ' : '@'}${esc(c.opponent)}</td>`;
      }).join('')}<td><b>${t.games_window}</b></td></tr>`).join('');
    el.innerHTML = `
      <p class="meta">NBA teams × next ${d.days} days from ${esc(d.as_of)}. G = games left in ${win}
        — the current week on a Mon–Fri look, the next one on Sat/Sun; ${d.days}d = the window total.
        Cell tint = opponent-defense favorability averaged across all cats (hover = per-cat ×);
        green = soft defense, red = stingy. First row: league slate per day.</p>
      <div class="tscroll" style="max-height:72vh">
      <table><thead>${head}</thead><tbody>${lg}${rows}</tbody></table></div>
      <p class="foot">Defense basis per opponent: 2026-27 team-allowed rates,
        volume-weighted; teams under 5 games price from last season.</p>`;
  } catch (err) { deny(el, err); }
}

/* ---- scoreboard (per-team weekly tables, Tim's 2026-11-30 spec) ------- */
/* Two selects: week → 12 tables (one per team, mine first); team → one table
   per week, all from that team's perspective. Cells carry the actual per-cat
   numbers on every week (Yahoo actuals once backfilled — the live week's
   running totals refresh daily), filled by the table owner's W/L/D in that
   cat vs the row team: green = owner winning. The owner's real-matchup row
   is blue-bordered. */
const SB = { cache: {}, week: null, team: '' };

async function sbFetch(week) {
  const key = week || 'live';
  if (!SB.cache[key]) {
    SB.cache[key] = await api('/api/tools/scoreboard' + (week ? '?week=' + week : ''));
  }
  return SB.cache[key];
}

function sbShort(s) { return s.length > 18 ? s.slice(0, 17) + '…' : s; }

function sbPair(d, x, y) {
  return d.pairs.find(p => (p.a === x && p.b === y) || (p.b === x && p.a === y)) || null;
}

// The table owner's result vs the row team in one cat: 'w' | 'l' | 't' | null.
// Green (sbFill.w) always means the OWNER is winning the category.
function sbRes(d, ownerId, rowId, cat) {
  if (rowId === ownerId) return 't';
  const v = (d.totals[rowId] || {})[cat], o = (d.totals[ownerId] || {})[cat];
  if (v === undefined || o === undefined) return null;
  const dir = (d.directions || {})[cat] || 1;
  return (o - v) * dir > 0 ? 'w' : (o - v) * dir < 0 ? 'l' : 't';
}

const sbFill = { w: '#1d5c38', l: '#6e2a30', t: '#313b47' };

function sbSourceTag(d) {
  const live = d.status === 'live' ? ' — week in progress' : '';
  return d.source === 'yahoo' ? `<span class="chip safe">Yahoo actuals${live}</span>`
    : `<span class="chip q">${d.status === 'live' ? 'banked to date' : 'store fallback'} — not Yahoo-scored</span>`;
}

function sbTable(d, ownerId, heading) {
  const meta = Object.fromEntries(d.teams.map(t => [t.team_id, t]));
  const om = meta[ownerId];
  if (!om) return '';
  const order = (d.table_order && d.table_order.length === d.teams.length)
    ? d.table_order : d.teams.map(t => t.team_id);
  const realOpp = order.filter(y => y !== ownerId)
    .find(y => { const p = sbPair(d, ownerId, y); return p && p.real; }) || null;
  const rows = order.map(y => {
    const t = meta[y];
    if (!t) return '';
    const own = y === ownerId;
    const real = y === realOpp;
    const cells = d.cats.map(c => {
      const v = (d.totals[y] || {})[c];
      if (own) return `<td title="own totals"><b>${dash(v)}</b></td>`;
      const res = sbRes(d, ownerId, y, c);
      const tip = `${esc(t.name)} vs ${esc(om.name)}: ${esc(c)} ${dash(v)}`;
      return `<td style="background:${sbFill[res] || 'transparent'}" title="${tip}"><b>${dash(v)}</b></td>`;
    }).join('');
    const mgr = t.manager ? esc(t.manager) : '<span style="color:var(--mut)">—</span>';
    const you = own ? ' <span style="color:var(--mut)">(you)</span>' : '';
    const cls = (own ? 'sbowner' : '') + (real ? ' sbreal' : '');
    return `<tr class="${cls}">
      <td class="l stick" title="${esc(t.team_id)}"><b>${esc(sbShort(t.name))}</b>${you}${real ? ' ◆' : ''}</td>
      <td class="l stick">${mgr}</td>${cells}</tr>`;
  }).join('');
  return `<div class="card">
    <p class="meta"><b>${esc(sbShort(om.name))}</b>${om.manager ? ' — ' + esc(om.manager) : ''}${om.team_id === d.me ? ' · <b>your team</b>' : ''}
      · <b>${heading}</b> ${sbSourceTag(d)}</p>
    <div class="tscroll"><table>
      <thead><tr><th class="l stick">Team</th><th class="l stick">Manager</th>
        ${d.cats.map(c => `<th title="${esc(c)}">${esc(sbShort(c))}</th>`).join('')}</tr></thead>
      <tbody>${rows}</tbody></table></div></div>`;
}

function sbSel(id, opts) {
  return `<select id="${id}" style="font:inherit;background:var(--card);color:var(--ink);border:1px solid var(--line);border-radius:6px;padding:3px 8px">${opts}</select>`;
}

function sbControls(d) {
  const wkOpts = d.weeks.map(w =>
    `<option value="${w.week}"${(SB.week || w.week) === w.week ? ' selected' : ''}>Week ${w.week}${w.status === 'live' ? ' — current' : ''}</option>`).join('');
  const teams = d.teams.slice();
  const order = (d.table_order && d.table_order.length === d.teams.length)
    ? d.table_order : teams.map(t => t.team_id);
  teams.sort((a, b) => order.indexOf(a.team_id) - order.indexOf(b.team_id));
  const tmOpts = '<option value="">— pick a team for its every-week view —</option>' +
    teams.map(t => `<option value="${t.team_id}"${SB.team === t.team_id ? ' selected' : ''}>${esc(sbShort(t.name))}${t.manager ? ' · ' + esc(t.manager) : ''}</option>`).join('');
  return `<p class="meta">Week ${sbSel('sbweek', wkOpts)} &nbsp; Team ${sbSel('sbteam', tmOpts)}</p>
    <div id="sbbody"></div>
    <p class="foot">Cells carry the actual per-cat numbers (Yahoo's own weekly totals;
      the live week's running totals refresh with the daily snapshot, and any
      not-yet-scored week falls back to the store's banked tally — the chip says
      which). Fill = the table owner's W/L/D in that category vs the row team:
      <b>green = owner winning</b>, red = owner losing, gray = tied. Blue border + ◆ =
      the week's real matchup. Week selected: one table per team, yours first. Team
      selected: one table per week, all from that team's view. Yahoo masks manager
      nicknames on this league — names appear once the commissioner mapping is
      stored.</p>`;
}

async function sbRender(el) {
  const cur = await sbFetch(SB.week);
  el.innerHTML = sbControls(cur);
  $('sbweek').onchange = (e) => {
    SB.week = e.target.value ? parseInt(e.target.value, 10) : null;
    SB.team = '';
    sbRender(el);
  };
  $('sbteam').onchange = (e) => { SB.team = e.target.value; sbRender(el); };
  const body = $('sbbody');
  if (SB.team) {
    const weeks = cur.weeks;
    const ds = await Promise.all(weeks.map(w => sbFetch(w.week)));
    body.innerHTML = weeks.map((w, i) =>
      sbTable(ds[i], SB.team, `Week ${w.week}${w.status === 'live' ? ' — current' : ''}`)).join('');
  } else {
    const heading = `Week ${cur.week}${cur.status === 'live' ? ' — current' : ''}`;
    const order = (cur.table_order && cur.table_order.length === cur.teams.length)
      ? cur.table_order : cur.teams.map(t => t.team_id);
    body.innerHTML = order.map(tid => sbTable(cur, tid, heading)).join('');
  }
}

async function loadScoreboard() {
  const el = $('scoreboard');
  try { await sbRender(el); } catch (err) { deny(el, err); }
}

/* ---- tabs ------------------------------------------------------------ */
const loaders = { wire: loadWire, matchup: loadMatchup, grid: loadGrid,
                  schedule: loadSchedule, scoreboard: loadScoreboard };
document.querySelectorAll('nav.tabs button').forEach(b => b.onclick = () => {
  document.querySelectorAll('nav.tabs button').forEach(x =>
    x.setAttribute('aria-selected', x === b));
  document.querySelectorAll('main section').forEach(s => s.hidden = s.id !== b.dataset.tab);
  loaders[b.dataset.tab]();
});

meUI().then(signed => { if (signed) loadWire(); });
</script>
</body>
</html>
"""


def build_tools(out: Path) -> Path:
    tools = out / "tools"
    tools.mkdir(parents=True, exist_ok=True)
    page = tools / "index.html"
    page.write_text(PAGE)
    return page


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", default="site/dist", help="static output dir (site/dist)")
    args = ap.parse_args()
    page = build_tools(Path(args.out))
    print(f"wrote {page} ({page.stat().st_size / 1024:.0f}KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
