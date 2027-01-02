/* Render the real /tools page in jsdom against real payloads and fail on any
 * page error or spec violation. The gate for ANY change to the generated tools
 * page (scripts/build_tools.py) — the suite does not execute the page's JS, so
 * a green pytest proves nothing about it (sbShort, then `real`, both shipped
 * that way before this existed).
 *
 * One-time setup (jsdom is not a repo dependency):
 *   mkdir -p /tmp/jsdom-smoke && cd /tmp/jsdom-smoke && npm init -y >/dev/null && npm i jsdom
 *
 * Run (from the repo root):
 *   python scripts/dump_scoreboard_payloads.py /tmp/jsdom-smoke/payloads.json
 *   python scripts/build_tools.py
 *   NODE_PATH=/tmp/jsdom-smoke/node_modules node scripts/smoke_tools_ui.cjs
 */
const { readFileSync } = require("node:fs");
const path = require("node:path");
// jsdom is not a repo dependency (one-time setup, see the header): resolve it
// from the setup dir directly — NODE_PATH is flaky across node versions.
const jsdomRoot = process.env.JSDOM_DIR || "/tmp/jsdom-smoke/node_modules";
const { JSDOM, VirtualConsole } = require(path.join(jsdomRoot, "jsdom"));

const ROOT = path.resolve(__dirname, "..");
const html = readFileSync(path.join(ROOT, "site/dist/tools/index.html"), "utf8");
const payloads = JSON.parse(readFileSync("/tmp/jsdom-smoke/payloads.json", "utf8"));

const errors = [];
const vc = new VirtualConsole();
vc.on("jsdomError", (e) => errors.push("jsdomError: " + e.message));
vc.on("error", (...a) => errors.push("console.error: " + a.join(" ")));

const dom = new JSDOM(html, {
  url: "https://www.puntgm.com/tools",
  runScripts: "dangerously",
  pretendToBeVisual: true,
  virtualConsole: vc,
  beforeParse(window) {
    window.fetch = (p) => {
      const u = String(p);
      if (u.startsWith("/api/auth/me"))
        return Promise.resolve(new Response(JSON.stringify({ signed_in: true, guid: "GUID-TIM" }), { status: 200 }));
      if (u.startsWith("/api/tools/scoreboard")) {
        const m = u.match(/week=(\d+)/);
        const body = payloads[m ? m[1] : "live"];
        const status = body ? 200 : 400;
        return Promise.resolve(new Response(JSON.stringify(body || { error: "no such week" }), { status }));
      }
      if (u.startsWith("/api/tools/wire-lines"))
        return Promise.resolve(new Response(JSON.stringify(payloads["wire-lines"]), { status: 200 }));
      if (u.startsWith("/api/tools/injury-watch"))
        return Promise.resolve(new Response(JSON.stringify(payloads["injury-watch"]), { status: 200 }));
      if (u.startsWith("/api/tools/schedule-grid"))
        return Promise.resolve(new Response(JSON.stringify(payloads["schedule-grid"]), { status: 200 }));
      return Promise.resolve(new Response("{}", { status: 401 }));
    };
  },
});
const { window } = dom;
window.addEventListener("error", (e) => errors.push("window error: " + e.message));

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function waitFor(fn, label, timeout = 8000) {
  const t0 = Date.now();
  while (Date.now() - t0 < timeout) {
    try { if (fn()) return; } catch { /* keep polling */ }
    await sleep(100);
  }
  throw new Error("timeout waiting for " + label);
}
const $$ = (sel) => [...window.document.querySelectorAll(sel)];
const cards = () => $$("#scoreboard .card");
function assert(cond, msg) { if (!cond) throw new Error("ASSERT: " + msg); }
function checkTables(label) {
  for (const card of cards()) {
    assert(card.querySelectorAll("tbody tr").length === 12, `${label}: 12 rows per table`);
    assert(card.querySelectorAll("tr.sbowner").length === 1, `${label}: one owner row`);
    const reals = card.querySelectorAll("tr.sbreal");
    assert(reals.length === 1, `${label}: one real-matchup row (got ${reals.length})`);
    assert(reals[0].textContent.includes("◆"), `${label}: real row carries ◆`);
    assert(card.querySelectorAll("thead th").length === 11, `${label}: Team|Manager|9cats`);
  }
}

(async () => {
  await waitFor(() => window.document.querySelector('button[data-tab="scoreboard"]'), "tabs rendered");
  window.document.querySelector('button[data-tab="scoreboard"]').click();

  await waitFor(() => cards().length === 12, "week-view tables");
  checkTables("week view");
  assert(cards()[0].textContent.includes("your team"), "my table first");
  assert(cards()[0].textContent.includes("Yahoo actuals"), "live week Yahoo-actuals chip");
  assert(cards()[0].textContent.includes("week in progress"), "live week marked in progress");
  console.log("PASS week view");

  // Color rule (Tim, 2026-12-04): green = the TABLE OWNER winning that cat. Verify
  // every opponent-row fill on my live-week card against the payload totals.
  {
    const d = payloads.live;
    const dir = (c) => (d.directions && d.directions[c]) || 1;
    const me = d.me;
    const fill = { w: "rgb(29, 92, 56)", l: "rgb(110, 42, 48)", t: "rgb(49, 59, 71)" };
    let ok = 0, checked = 0, greens = 0, reds = 0;
    for (const tr of cards()[0].querySelectorAll("tbody tr")) {
      const tid = tr.querySelector("td").getAttribute("title");
      if (!tid || tid === me) continue;
      const tds = tr.querySelectorAll("td");
      d.cats.forEach((c, i) => {
        const m = ((d.totals[me] || {})[c] - (d.totals[tid] || {})[c]) * dir(c);
        const want = m > 0 ? fill.w : m < 0 ? fill.l : fill.t;
        const got = tds[i + 2].style.background;
        if (got && got !== "transparent") {
          checked++;
          if (got === want) ok++;
          if (got === fill.w) greens++;
          if (got === fill.l) reds++;
        }
      });
    }
    assert(checked > 0, "color check found filled cells");
    assert(ok === checked, `fills follow owner-perspective (${ok}/${checked})`);
    assert(greens > 0 && reds > 0, `both colors present (green ${greens}, red ${reds})`);
    console.log(`PASS color rule (${checked} cells, green ${greens} / red ${reds})`);
  }

  const other = payloads.live.teams.find((t) => !t.team_id.endsWith(".t.8"));
  const sbteam = window.document.getElementById("sbteam");
  sbteam.value = other.team_id;
  sbteam.dispatchEvent(new window.Event("change", { bubbles: true }));
  await waitFor(() => cards().length === payloads.live.weeks.length, "team-view tables");
  checkTables("team view");
  for (const card of cards())
    assert(card.textContent.includes(other.name), "team view perspective");
  console.log(`PASS team view (${cards().length} weekly tables for ${other.name})`);

  const sbweek = window.document.getElementById("sbweek");
  sbweek.value = "5";
  sbweek.dispatchEvent(new window.Event("change", { bubbles: true }));
  await waitFor(() => cards().length === 12, "week-5 tables");
  checkTables("week 5");
  assert(cards().every((c) => c.textContent.includes("Yahoo actuals")), "week 5 actuals chip");
  console.log("PASS week-5 view");

  // Wire tab: the wire-lines board plus the reprised injury watch beneath it —
  // the retired daily digests' injuries + usage content, now a section of the tab.
  window.document.querySelector('button[data-tab="wire"]').click();
  await waitFor(() => {
    const wire = window.document.getElementById("wire");
    return [...wire.querySelectorAll("p.meta")].some((m) =>
      m.textContent.includes("Injuries & likely usage changes"));
  }, "injury-watch section");
  {
    const d = payloads["injury-watch"];
    const wire = window.document.getElementById("wire");
    const tableByHeader = (needle) => [...wire.querySelectorAll("table")]
      .find((t) => t.querySelector("thead").textContent.includes(needle));
    const injT = tableByHeader("Reason");
    const chgT = tableByHeader("Change");
    const spkT = tableByHeader("Watch");
    if (d.injuries.length) {
      assert(injT, "injuries table rendered");
      assert(injT.querySelectorAll("tbody tr").length === d.injuries.length,
        `injuries rows match payload (${d.injuries.length})`);
      const first = injT.querySelector("tbody tr");
      assert(first.textContent.includes(d.injuries[0].name),
        "severity-first order: the payload's first injury leads the table");
      assert(first.textContent.includes("OUT"), "an OUT chip rides the first row");
    }
    if (d.changes.length) {
      assert(chgT, "changes table rendered");
      assert(chgT.querySelectorAll("tbody tr").length === d.changes.length,
        `changes rows match payload (${d.changes.length})`);
    }
    if (d.usage_spikes.length) {
      assert(spkT, "usage-spike table rendered");
      assert(spkT.querySelectorAll("tbody tr").length === d.usage_spikes.length,
        `spike rows match payload (${d.usage_spikes.length})`);
      assert(wire.textContent.includes("Watch list, not a projection"),
        "the caveat rides the section");
      const midChip = spkT.querySelector(".chip.mid");
      assert(midChip, "the usage table's status chip renders at the cell's font size (mid class)");
      const firstCand = d.usage_spikes[0].candidates[0];
      assert(firstCand && "backs_injured" in firstCand && "depth_rel" in firstCand
        && "depth_position" in firstCand,
        "candidates carry the depth-chart fields (backs_injured, depth_rel, depth_position)");
      // Measured regime (Tim, 2027-01-02): once games have been played since the
      // injury, candidates cite the games they measured — no static "room" field.
      assert(!("minutes_gap" in firstCand),
        "the retired room field (minutes_gap) is gone from the payload");
      for (const c of d.usage_spikes[0].candidates) {
        assert("evidence_games" in c && "minutes_delta" in c && "usage_delta" in c
          && "post_minutes" in c && "new_role" in c,
          "candidates carry the measured fields (evidence_games, minutes_delta, usage_delta, post_minutes, new_role)");
        if (c.evidence_games > 0 && (c.minutes_delta != null || c.new_role))
          assert(wire.textContent.includes("since out"),
            "a measured candidate renders his delta since the injury");
      }
      assert("depth_basis" in d.usage_spikes[0], "each spike carries its ranking basis");
    }
    // Section order (Tim, 2026-12-21): fresh changes → usage watch → full list.
    {
      const order = [chgT, spkT, injT].filter(Boolean);
      assert(order.length >= 2, "at least two injury-watch tables rendered");
      for (let i = 1; i < order.length; i++)
        assert(order[i - 1].compareDocumentPosition(order[i]) & window.Node.DOCUMENT_POSITION_FOLLOWING,
          "section order: fresh changes, usage watch, full injury list");
    }
    assert(payloads["injury-watch"].depth_chart !== undefined,
      "the payload carries the depth-chart feed provenance");
    assert(wire.textContent.includes(`${String(d.n_rostered)} rostered players read`),
      "the meta line carries the rostered count");
    // Font-size uniformity gate (Tim, 2026-12-23 round 2): inside the usage table
    // (the one flagged twice), every element must RESOLVE to the cell's inherited
    // size — no concrete font-size declaration may win the cascade. The changes /
    // injury tables keep their badge chips (11.5px in their own cells, by design);
    // the mid chips here resolve .chip (11.5px, earlier) vs .chip.mid (inherit,
    // later, same specificity) → inherit, which is this resolver's positive control.
    if (spkT) {
      const rules = [];
      const fontSizeOf = (style) => {
        const m = /(?:^|;)\s*font-size\s*:\s*([^;]+)/i.exec(style.cssText || "");
        return m ? m[1].trim() : null;
      };
      for (const sheet of window.document.styleSheets) {
        let sheetRules;
        try { sheetRules = sheet.cssRules; } catch { continue; }
        for (const rule of sheetRules) {
          // jsdom populates cssText but stubs per-property getters, so the value
          // is read off cssText rather than style.fontSize.
          const value = rule.style && rule.selectorText ? fontSizeOf(rule.style) : null;
          if (value && rule.selectorText) {
            rules.push({
              sel: rule.selectorText,
              value,
              specificity: [
                (rule.selectorText.match(/#[\w-]+/g) || []).length,
                (rule.selectorText.match(/[.[]|:not/g) || []).length,
                (rule.selectorText.match(/(^|[\s>+~])[\w-]+/g) || []).length],
              order: rules.length,
            });
          }
        }
      }
      assert(rules.length > 0, "the stylesheet carries font-size rules for the resolver");
      assert(rules.some((r) => r.sel === ".chip" && r.value === "11.5px")
        && rules.some((r) => r.sel === ".chip.mid" && r.value === "inherit"),
        "the resolver sees the chip size pair (.chip 11.5px / .chip.mid inherit)");
      const concrete = (r) => !/^(inherit|initial|unset)$/.test(r.value);
      const winner = (el) => {
        const hits = rules.filter((r) => { try { return el.matches(r.sel); } catch { return false; } });
        hits.sort((a, b) =>
          a.specificity[0] - b.specificity[0] || a.specificity[1] - b.specificity[1]
          || a.specificity[2] - b.specificity[2] || a.order - b.order);
        return hits[hits.length - 1];
      };
      const midChips = [...spkT.querySelectorAll(".chip.mid")];
      assert(midChips.length > 0, "usage table carries mid chips for the resolver's control");
      for (const chip of midChips) {
        const w = winner(chip);
        assert(w && w.value === "inherit",
          `mid chip resolves to inherit (got ${w ? w.value : "no rule"} from ${w ? w.sel : "—"})`);
      }
      for (const el of spkT.querySelectorAll("td, td *")) {
        const w = winner(el);
        assert(!w || !concrete(w),
          `"${el.textContent.trim().slice(0, 30)}" resolves to concrete font-size ${w ? w.value : "?"} via ${w ? w.sel : "—"}`);
      }
    }
    console.log(`PASS wire tab (injuries ${d.injuries.length}, changes ${d.changes.length},`
      + ` spikes ${d.usage_spikes.length})`);
  }

  // Schedule grid (Tim, 2026-12-21): the team column is the sticky one — not G —
  // G prices the matchup week (current Mon–Fri, next Sat/Sun), and the sliding
  // window's total is the last column.
  window.document.querySelector('button[data-tab="schedule"]').click();
  await waitFor(() => $$("#schedule table").length === 1, "schedule grid rendered");
  {
    const d = payloads["schedule-grid"];
    const head = $$("#schedule thead th");
    assert(head.length === 2 + d.dates.length + 1, "Team|G|dates|window header");
    assert(head[0].classList.contains("stick"), "team header sticky");
    assert(!head[1].classList.contains("stick"), "G header not sticky");
    const rows = $$("#schedule tbody tr");
    assert(rows.length === d.teams.length + 1, "league row + one row per team");
    const league = rows[0].querySelectorAll("td");
    assert(league[0].classList.contains("stick"), "league team cell sticky");
    assert(!league[1].classList.contains("stick"), "league G cell not sticky");
    assert(league[1].textContent === String(d.league_week_games), "league G = week games");
    assert(league[league.length - 1].textContent ===
      String(d.league_games_by_date.reduce((a, b) => a + b, 0)), "league last = window total");
    for (let i = 0; i < d.teams.length; i++) {
      const tds = rows[i + 1].querySelectorAll("td");
      const sticks = [...tds].filter((td) => td.classList.contains("stick"));
      assert(sticks.length === 1 && sticks[0] === tds[0],
        `${d.teams[i].team}: only the team name sticks`);
      assert(tds[1].textContent === String(d.teams[i].games_week),
        "G = games left in the matchup week");
      assert(tds[tds.length - 1].textContent === String(d.teams[i].games_window),
        "last column = window total");
    }
    console.log(`PASS schedule grid (${d.teams.length} teams, week `
      + (d.matchup_week ? `${d.matchup_week.week} ${d.matchup_week.kind}` : "none") + ")");
  }

  if (errors.length) {
    console.log("PAGE ERRORS:", errors);
    process.exit(1);
  }
  console.log("SMOKE OK: zero page errors across all five renders");
  process.exit(0);
})().catch((e) => { console.error("SMOKE FAILED:", e.message); process.exit(1); });
