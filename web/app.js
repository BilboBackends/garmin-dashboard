/* Garmin dashboard front end. All data comes from the local server. Nothing leaves the machine,
   except what you choose to send to Claude from the Ask tab (ask.js). */
"use strict";

const TABS = [["overview", "Overview"], ["analysis", "Analysis"], ["running", "Running"], ["strength", "Strength"], ["runs", "Runs"], ["health", "Health"], ["explore", "Explore"], ["ask", "Ask"]];
const RANGES = [[90, "3M"], [182, "6M"], [365, "1Y"], [730, "2Y"], [0, "All"]];
const MILE = 1609.344;

const saved = (k, d) => { try { return localStorage.getItem(k) ?? d; } catch { return d; } };
const save = (k, v) => { try { localStorage.setItem(k, v); } catch { /* private mode */ } };

const state = {
  tab: "overview", range: Number(saved("range", 365)), km: saved("units", "km") === "km",
  runId: null, effort: "5k", exploreKey: null, sort: { key: "date", dir: -1 }, healthKey: null,
};
let DATA = null;
let charts = [];
const sizeWatch = new ResizeObserver((entries) => entries.forEach((e) => { const c = echarts.getInstanceByDom(e.target); if (c) c.resize(); }));
function track(chart, div) { charts.push(chart); sizeWatch.observe(div); return chart; }

// ---------- tiny DOM helpers ----------
function h(tag, props, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k === "class") e.className = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else e.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat(3)) {
    if (kid == null || kid === false) continue;
    e.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  }
  return e;
}
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const css = (n) => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
function theme() {
  return {
    ink: css("--ink"), ink2: css("--ink2"), muted: css("--muted"), grid: css("--grid"), axis: css("--axis"),
    surface: css("--surface"), page: css("--page"), de: css("--deemph"), band: css("--band"),
    s: [css("--s1"), css("--s2"), css("--s3"), css("--s4")],
    z: [css("--z1"), css("--z2"), css("--z3"), css("--z4"), css("--z5")],
    neg: css("--neg"), pos: css("--pos"), seqLo: css("--seq-lo"), seqHi: css("--seq-hi"),
  };
}

// ---------- formatting ----------
const unitM = () => (state.km ? 1000 : MILE);
const du = () => (state.km ? "km" : "mi");
const fmtDist = (m, d = 1) => (m == null ? "–" : (m / unitM()).toFixed(d));
function fmtDur(s) {
  if (s == null) return "–";
  s = Math.round(s);
  const hh = Math.floor(s / 3600), mm = Math.floor((s % 3600) / 60), ss = s % 60;
  return hh ? `${hh}:${String(mm).padStart(2, "0")}:${String(ss).padStart(2, "0")}` : `${mm}:${String(ss).padStart(2, "0")}`;
}
const paceSecs = (v) => (v ? unitM() / v : null);
const fmtPace = (v) => (v ? fmtDur(paceSecs(v)) : "–");
const num = (v, d = 0) => (v == null ? "–" : Number(v).toFixed(d));
const fmtDate = (d) => new Date(String(d).slice(0, 10) + "T12:00:00").toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
const fmtClock = (hr) => { const x = ((hr % 24) + 24) % 24; return `${String(Math.floor(x)).padStart(2, "0")}:${String(Math.round((x % 1) * 60) % 60).padStart(2, "0")}`; };
function isoDaysAgo(n) { const d = new Date(DATA.meta.today + "T12:00:00"); d.setDate(d.getDate() - n); return d.toISOString().slice(0, 10); }
const cut = () => (state.range ? isoDaysAgo(state.range) : "");
const inR = (d) => String(d).slice(0, 10) >= cut();
const median = (a) => { if (!a.length) return null; const s = [...a].sort((x, y) => x - y); const m = s.length >> 1; return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2; };
const mean = (a) => (a.length ? a.reduce((x, y) => x + y, 0) / a.length : null);

// ---------- chart scaffolding ----------
function card(parent, { title, sub, note }) {
  const tools = h("div", { class: "card-tools" });
  const el = h("section", { class: "card" },
    h("div", { class: "card-head" }, h("div", null, h("h3", null, title), sub && h("p", null, sub)), tools));
  parent.append(el);
  const footer = note ? h("p", { class: "note" }, note) : null;
  return { el, tools, finish() { if (footer) el.append(footer); } };
}

const PHONE = () => matchMedia("(max-width: 700px)").matches;

function baseOption(t, o = {}) {
  return {
    animation: false,
    textStyle: { fontFamily: 'system-ui, -apple-system, "Segoe UI", sans-serif', color: t.ink2 },
    grid: { left: 6, right: 18, top: o.legend ? 34 : 14, bottom: 4, containLabel: true },
    legend: o.legend ? {
      type: PHONE() ? "scroll" : "plain", pageIconSize: 11, pageTextStyle: { color: t.muted },
      top: 0, left: 0, right: 0, itemWidth: 14, itemHeight: 8, icon: "roundRect", data: o.legend,
      textStyle: { color: t.ink2, fontSize: 12 }, inactiveColor: t.de,
    } : undefined,
    tooltip: {
      trigger: o.item ? "item" : "axis", confine: true,
      axisPointer: { type: "line", lineStyle: { color: t.axis, width: 1, type: "solid" } },
      backgroundColor: t.surface, borderColor: t.axis, borderWidth: 1, padding: [6, 9],
      textStyle: { color: t.ink, fontSize: 12 }, formatter: o.tip,
    },
    xAxis: {
      type: o.x || "time", inverse: !!o.xInverse, scale: true,
      axisLine: { lineStyle: { color: t.axis } }, axisTick: { show: false },
      axisLabel: { color: t.muted, fontSize: 11, hideOverlap: true, formatter: o.xFmt },
      splitLine: { show: false }, name: o.xName, nameLocation: "middle", nameGap: 24,
      nameTextStyle: { color: t.muted, fontSize: 11 },
    },
    yAxis: {
      type: "value", scale: o.zero ? false : true, inverse: !!o.yInverse, min: o.yMin, max: o.yMax,
      axisLine: { show: false }, axisTick: { show: false }, splitNumber: 4,
      axisLabel: { color: t.muted, fontSize: 11, formatter: o.yFmt },
      splitLine: { lineStyle: { color: t.grid, width: 1, type: "solid" } },
    },
    series: [],
  };
}

/** Tooltip for time/value charts: date header, one row per visible series. */
function tip(vf, xf = fmtDate) {
  return (params) => {
    const ps = (Array.isArray(params) ? params : [params]).filter((p) => p.seriesName && !p.seriesName.startsWith("_"));
    if (!ps.length) return "";
    const x = Array.isArray(ps[0].value) ? ps[0].value[0] : ps[0].axisValue;
    const rows = ps.map((p) => {
      const v = Array.isArray(p.value) ? p.value[1] : p.value;
      if (v == null || v === "-") return "";
      return `<div>${p.marker}${esc(p.seriesName)} <b style="float:right;margin-left:14px">${esc(vf(v, p.seriesName, p))}</b></div>`;
    }).join("");
    return `<div style="color:${css("--ink2")};margin-bottom:2px">${esc(xf(x))}</div>${rows}`;
  };
}
const line = (name, data, color, extra = {}) => ({ name, type: "line", data, showSymbol: false, symbol: "circle", symbolSize: 8, connectNulls: false, lineStyle: { width: 2, color, join: "round", cap: "round" }, itemStyle: { color, borderColor: css("--surface"), borderWidth: 2 }, ...extra });
const bars = (name, data, color, extra = {}) => ({ name, type: "bar", data, barMaxWidth: 24, itemStyle: { color, borderRadius: [4, 4, 0, 0] }, ...extra });
const dots = (name, data, color, extra = {}) => ({ name, type: "scatter", data, symbolSize: 8, itemStyle: { color, borderColor: css("--surface"), borderWidth: 1.5 }, ...extra });
const stackBar = (name, data, color, t) => ({ name, type: "bar", stack: "s", data, barMaxWidth: 24, itemStyle: { color, borderColor: t.surface, borderWidth: data.length > 30 ? 0 : 1 } });
/** Shaded lo..hi band behind a line, built from two stacked invisible-line series. */
function band(dates, lo, hi, t, name) {
  const a = dates.map((d, i) => [d, lo[i] == null ? "-" : lo[i]]);
  const b = dates.map((d, i) => [d, lo[i] == null || hi[i] == null ? "-" : +(hi[i] - lo[i]).toFixed(3)]);
  const hide = { type: "line", stack: "band", showSymbol: false, silent: true, lineStyle: { opacity: 0 }, tooltip: { show: false } };
  return [{ ...hide, name: "_lo", data: a }, { ...hide, name, data: b, areaStyle: { color: t.band, opacity: 1 }, itemStyle: { color: t.band } }];
}

/** Table twin of a chart, built from its option. */
function optionTable(option, xf, vf) {
  const series = option.series.filter((s) => s.name && !s.name.startsWith("_") && s.type !== "heatmap" && !s.noTable);
  const rows = new Map();
  series.forEach((s, i) => (s.data || []).forEach((p) => {
    const arr = Array.isArray(p) ? p : (p && p.value) || [];
    if (arr.length < 2 || arr[1] == null || arr[1] === "-") return;
    const key = arr[0];
    if (!rows.has(key)) rows.set(key, []);
    rows.get(key)[i] = arr[1];
  }));
  const keys = [...rows.keys()].sort((a, b) => (a < b ? 1 : a > b ? -1 : 0)).slice(0, 500);
  const table = h("table", null,
    h("thead", null, h("tr", null, h("th", null, option._xLabel || "Date"), series.map((s) => h("th", null, s.name)))),
    h("tbody", null, keys.map((k) => h("tr", null, h("td", null, xf(k)),
      series.map((s, i) => h("td", null, rows.get(k)[i] == null ? "" : vf(rows.get(k)[i], s.name)))))));
  return h("div", { class: "scroll datatable" }, table);
}

function chartCard(parent, cfg, option) {
  const c = card(parent, cfg);
  if (!option || !option.series.some((s) => (s.data || []).length)) {
    c.el.append(h("div", { class: "empty" }, cfg.empty || "No data for this yet."));
    c.finish();
    return null;
  }
  const div = h("div", { class: "chart", style: `height:${cfg.height || 250}px`, role: "img", "aria-label": cfg.title });
  c.el.append(div);
  const chart = track(echarts.init(div), div);
  chart.setOption(option);
  const xf = cfg.xf || ((x) => (typeof x === "string" ? fmtDate(x) : String(x)));
  const vf = cfg.vf || ((v) => (typeof v === "number" ? String(+v.toFixed(2)) : String(v)));
  let table = null;
  const toggle = h("button", { class: "link", type: "button", onclick: () => {
    if (table) { table.remove(); table = null; toggle.textContent = "Table"; }
    else { table = optionTable(option, xf, vf); div.after(table); toggle.textContent = "Hide table"; }
  } }, "Table");
  if (!cfg.noTable) c.tools.append(toggle);
  c.finish();
  if (cfg.onPick) chart.on("click", (p) => { const id = p.data && (p.data.id ?? (Array.isArray(p.data) ? p.data[p.data.length - 1] : null)); if (id) cfg.onPick(id); });
  return chart;
}

function spark(values, t) {
  const v = values.filter((x) => x != null);
  if (v.length < 3) return null;
  const lo = Math.min(...v), hi = Math.max(...v), w = 160, hh = 30, pad = 4;
  const pts = v.map((y, i) => [pad + (i / (v.length - 1)) * (w - 2 * pad), hh - pad - ((y - lo) / (hi - lo || 1)) * (hh - 2 * pad)]);
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", `0 0 ${w} ${hh}`); svg.setAttribute("preserveAspectRatio", "none"); svg.setAttribute("aria-hidden", "true");
  const path = document.createElementNS(ns, "polyline");
  path.setAttribute("points", pts.map((p) => p.map((n) => n.toFixed(1)).join(",")).join(" "));
  path.setAttribute("fill", "none"); path.setAttribute("stroke", t.de); path.setAttribute("stroke-width", "1.5"); path.setAttribute("vector-effect", "non-scaling-stroke");
  svg.append(path);
  return svg;
}

function tile(parent, { label, value, unit, delta, dir, goodDir, sparkValues, sub }) {
  const t = theme();
  const cls = dir ? `${dir}-${goodDir == null ? "none" : dir === goodDir ? "good" : "bad"}` : "";
  const el = h("div", { class: "card tile" },
    h("div", { class: "label" }, label),
    h("div", { class: "value" }, value, unit && h("small", null, unit)),
    h("div", { class: "delta" }, delta && h("span", { class: cls }, dir === "up" ? "▲ " : dir === "down" ? "▼ " : ""), delta || sub || ""),
    sparkValues && spark(sparkValues, t));
  parent.append(el);
  return el;
}

function inkOn(hex) {
  const n = parseInt(hex.replace("#", ""), 16), f = (c) => { c /= 255; return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4; };
  const lum = 0.2126 * f((n >> 16) & 255) + 0.7152 * f((n >> 8) & 255) + 0.0722 * f(n & 255);
  return lum > 0.4 ? "#0b0b0b" : "#ffffff";
}
function segbar(parent, label, parts, colors) {
  const total = parts.reduce((a, p) => a + p.value, 0);
  if (!total) return;
  parent.append(h("div", { class: "rowlabel" }, label));
  const bar = h("div", { class: "segbar", role: "img", "aria-label": `${label}: ` + parts.map((p) => `${p.name} ${Math.round((p.value / total) * 100)}%`).join(", ") });
  parts.forEach((p, i) => {
    const share = p.value / total;
    if (share <= 0) return;
    const seg = h("div", { style: `flex:${share};background:${colors[i]};color:${inkOn(colors[i])}`, title: `${p.name}: ${Math.round(share * 100)}% (${fmtDur(p.value)})` }, share >= 0.06 ? `${Math.round(share * 100)}%` : "");
    bar.append(seg);
  });
  parent.append(bar);
}

/** POST JSON to the local server; throws with the server's message on failure. */
async function postJSON(path, body) {
  const r = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const out = await r.json();
  if (!r.ok || out.error) throw new Error(out.error || `HTTP ${r.status}`);
  return out;
}
const isoMonday = (iso) => { const x = new Date(iso + "T12:00:00"); x.setDate(x.getDate() - ((x.getDay() + 6) % 7)); return x.toISOString().slice(0, 10); };

// ---------- weekly plan (Overview) ----------
function planSection(root) {
  const box = h("div", { class: "plan" });
  root.append(box);
  if (DATA.meta.demo) return;
  fetch("/api/plan").then((r) => r.json()).then((P) => { if (box.isConnected) drawPlan(box, P); }).catch(() => {});
}

function drawPlan(box, P, editing = false) {
  const t = theme(), U = du(), toU = (km) => km * 1000 / unitM(), fmtU = (km, d = 1) => (km == null ? "–" : toU(km).toFixed(d));
  box.replaceChildren();
  if (editing || !P.plan) { planForm(box, P, !P.plan && !editing); return; }
  const S = P.status, plan = P.plan;
  const kindWord = { build: "Build week", cutback: "Easier week", hold: "At goal: hold", before: "Plan not started" }[S.kind] || "";
  box.append(h("div", { class: "detail-head" }, h("h2", null, "This week's plan"),
    h("div", { class: "row-btns" },
      h("button", { class: "btn", type: "button", onclick: () => drawPlan(box, P, true) }, "Edit plan"),
      h("button", { class: "btn", type: "button", onclick: async () => { if (!confirm("Remove the weekly plan?")) return; drawPlan(box, await postJSON("/api/plan", { clear: true })); } }, "Remove"))));
  const k = h("div", { class: "grid kpis" }); box.append(k);
  tile(k, { label: "This week", value: `${fmtU(S.done_km)} / ${fmtU(S.target)}`, unit: U, sub: kindWord + (S.capped ? ` · capped from ${fmtU(S.planned_target)}` : "") });
  tile(k, { label: "Left to run", value: fmtU(S.remaining_km), unit: U, sub: S.remaining_km <= 0 ? "Target reached" : S.runs_left ? `${S.runs_left} run${S.runs_left > 1 ? "s" : ""} of about ${fmtU(S.per_run_km)} ${U}` : S.run_days_done >= S.run_days ? "All planned run days done: fine to leave it" : "No days left this week" });
  tile(k, { label: "Run days", value: `${S.run_days_done} / ${S.run_days}`, sub: `${S.days_left} day${S.days_left === 1 ? "" : "s"} left${S.ran_today ? ", ran today" : ""}` });
  tile(k, { label: "Goal", value: fmtU(plan.goal_km, 0), unit: `${U}/wk`, sub: S.weeks_to_goal ? `about ${S.weeks_to_goal} weeks away at +${plan.ramp_pct}% a week` : "Reached: holding" });
  const names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
  box.append(h("div", { class: "daystrip", role: "list", "aria-label": "Distance by day this week" }, S.days.map((d, i) => h("div", { role: "listitem", class: (d.km ? "ran" : "") + (d.date === S.today ? " today" : "") + (d.date > S.today ? " future" : "") },
    h("span", null, names[i]), h("b", null, d.km ? fmtU(d.km) : d.date > S.today ? "" : "–"), d.lift ? h("i", { class: "lift" }, "Lifted") : null))));
  if (S.notes.length) {
    const icon = { warn: "!", info: "i" };
    const notes = h("div", { class: "insights" });
    S.notes.forEach((n) => notes.append(h("div", { class: "card insight" }, h("div", { class: `badge ${n.level}`, "aria-hidden": "true" }, icon[n.level] || "i"), h("div", { class: "detail" }, n.text))));
    box.append(notes);
  }
  const hist = S.history.map((w) => [w.week, +toU(w.actual).toFixed(1)]);
  const tgt = S.history.filter((w) => w.target != null).map((w) => [w.week, +toU(w.target).toFixed(1)]);
  const up = [[S.week, +toU(S.target).toFixed(1)], ...S.upcoming.map((w) => [w.week, +toU(w.target).toFixed(1)])];
  const o = baseOption(t, { legend: ["Ran", "Target", "Coming weeks"], zero: true, tip: tip((v) => `${num(v, 1)} ${U}`, (x) => `Week of ${fmtDate(x)}`) });
  o.series = [bars("Ran", hist, t.s[0]), line("Target", tgt, t.ink2, { showSymbol: true, symbolSize: 5 }),
    line("Coming weeks", up, t.ink2, { lineStyle: { width: 2, color: t.ink2, type: "dashed" }, showSymbol: true, symbolSize: 5 })];
  chartCard(box, { title: `Weekly distance against the plan (${U})`, sub: `Builds ${plan.ramp_pct}% a week from ${fmtU(plan.start_km, 0)} to ${fmtU(plan.goal_km, 0)} ${U}` + (plan.cutback_every ? `, with an easier week (${plan.cutback_pct}%) every ${plan.cutback_every} weeks.` : "."), height: 230, xf: (x) => `Week of ${fmtDate(x)}`, vf: (v) => num(v, 1),
    note: "This week's target never goes more than one step above the most you ran in the last three weeks, so a missed week does not turn into a jump." }, o);
}

function planForm(box, P, compact) {
  const U = du(), toU = (km) => km * 1000 / unitM(), toKm = (x) => x * unitM() / 1000;
  const recent = DATA.weeks.slice(-5, -1), avg = recent.length ? recent.reduce((a, w) => a + w.dist, 0) / recent.length / 1000 : 30;
  const R = ANALYSIS && ANALYSIS.response ? ANALYSIS.response.current : null;
  const p = P.plan || { start_km: avg, goal_km: R ? R.km + 20 : avg * 1.25, ramp_pct: 8, run_days: 5, cutback_every: 4, cutback_pct: 80 };
  box.append(h("h2", null, "This week's plan"));
  if (compact) {
    box.append(h("div", { class: "card", style: "display:flex;gap:14px;align-items:center;flex-wrap:wrap" },
      h("p", { style: "margin:0;flex:1;min-width:240px", class: "lede" }, "Set a weekly distance goal and the dashboard will lay out a gradual build, track each week against it and warn you before a jump."),
      h("button", { class: "btn primary", type: "button", onclick: () => { box.replaceChildren(); planForm(box, P, false); } }, "Set up a plan")));
    return;
  }
  const vals = { start: toU(p.start_km).toFixed(0), goal: toU(p.goal_km).toFixed(0), ramp: p.ramp_pct, days: p.run_days, every: p.cutback_every, cut: p.cutback_pct };
  const field = (key, label, attrs) => { const input = h("input", { class: "num", type: "number", id: `pl-${key}`, value: vals[key], ...attrs }); input.addEventListener("input", () => { vals[key] = input.value; }); return h("label", { class: "field", for: `pl-${key}` }, h("span", null, label), input); };
  const err = h("p", { class: "note", role: "alert" });
  const c = card(box, { title: P.plan ? "Edit weekly plan" : "Set up a weekly plan", sub: `Your last four full weeks averaged ${toU(avg).toFixed(1)} ${U}.` + (R ? ` The Analysis tab suggests building toward ${toU(R.km + 15).toFixed(0)}-${toU(R.km + 25).toFixed(0)} ${U} a week.` : "") + " The plan starts this week." });
  c.el.append(h("div", { class: "fields" },
    field("start", `Starting week (${U})`, { min: 1, max: 250, step: 1 }), field("goal", `Goal week (${U})`, { min: 1, max: 250, step: 1 }),
    field("ramp", "Build per week (%)", { min: 1, max: 20, step: 1 }), field("days", "Run days a week", { min: 1, max: 7, step: 1 }),
    field("every", "Easier week every N weeks (0 = never)", { min: 0, max: 8, step: 1 }), field("cut", "Easier week size (%)", { min: 50, max: 100, step: 5 })),
  h("div", { class: "row-btns", style: "margin-top:12px" },
    h("button", { class: "btn primary", type: "button", onclick: async () => {
      try { drawPlan(box, await postJSON("/api/plan", { start: (P.plan && P.plan.start) || isoMonday(DATA.meta.today), start_km: toKm(Number(vals.start)), goal_km: toKm(Number(vals.goal)), ramp_pct: Number(vals.ramp), run_days: Number(vals.days), cutback_every: Number(vals.every), cutback_pct: Number(vals.cut) })); }
      catch (e) { err.textContent = e.message; }
    } }, "Save plan"),
    h("button", { class: "btn", type: "button", onclick: () => drawPlan(box, P) }, "Cancel")), err);
  c.finish();
}

// ---------- views ----------
function viewOverview(root) {
  const D = DATA, t = theme(), L = D.load, n = L.days.length;
  planSection(root);
  root.append(h("h2", null, "What stands out"));
  if (D.insights.length) {
    const box = h("div", { class: "insights" });
    const icon = { good: "✓", warn: "!", bad: "✕", info: "i" }, word = { good: "Good", warn: "Watch", bad: "Act", info: "Note" };
    D.insights.forEach((i) => box.append(h("div", { class: "card insight" },
      h("div", { class: `badge ${i.level}`, title: word[i.level], "aria-label": word[i.level] }, icon[i.level]),
      h("div", null, h("div", { class: "area" }, `${i.area} · ${word[i.level]}`), h("div", { class: "title" }, i.title), i.detail && h("div", { class: "detail" }, i.detail)))));
    root.append(box);
  } else root.append(h("div", { class: "card empty" }, "Insights appear once a few weeks of runs and health data are synced."));

  root.append(h("h2", null, "Right now"));
  const k = h("div", { class: "grid kpis" });
  root.append(k);
  const d7 = isoDaysAgo(7), d35 = isoDaysAgo(35);
  const last7 = D.runs.filter((r) => r.date.slice(0, 10) > d7).reduce((a, r) => a + r.dist, 0);
  const prior = D.runs.filter((r) => r.date.slice(0, 10) <= d7 && r.date.slice(0, 10) > d35).reduce((a, r) => a + r.dist, 0) / 4;
  const pct = prior ? (last7 / prior - 1) * 100 : null;
  tile(k, { label: "Run distance, last 7 days", value: fmtDist(last7), unit: du(), delta: pct == null ? null : `${Math.abs(pct).toFixed(0)}% vs 4-week weekly average`, dir: pct == null ? null : pct >= 0 ? "up" : "down", sparkValues: D.weeks.slice(-16).map((w) => w.dist) });
  if (n) {
    const ctl = L.ctl[n - 1], ch = n > 42 ? ctl - L.ctl[n - 43] : null;
    tile(k, { label: "Fitness (chronic load)", value: num(ctl), delta: ch == null ? null : `${Math.abs(ch).toFixed(0)} pts in 6 weeks`, dir: ch == null ? null : ch >= 0 ? "up" : "down", goodDir: "up", sparkValues: L.ctl.slice(-120) });
    const tsb = L.tsb[n - 1];
    tile(k, { label: "Form (fitness − fatigue)", value: (tsb > 0 ? "+" : "") + num(tsb), sub: tsb > 5 ? "Fresh" : tsb < -15 ? "Carrying fatigue" : "Neutral", sparkValues: L.tsb.slice(-120) });
    const ac = L.acwr[n - 1];
    tile(k, { label: "Load ratio (7 d ÷ 28 d)", value: ac == null ? "–" : ac.toFixed(2), sub: ac == null ? "Needs 4 weeks of data" : ac > 1.5 ? "Spike" : ac > 1.3 ? "Ramping" : ac < 0.8 ? "Light" : "Steady range" });
  }
  const F = D.fitness;
  if (F.vdot_now) tile(k, { label: `VDOT, best of last ${F.vdot_window} days`, value: F.vdot_now.toFixed(1), sub: `5k equivalent ${fmtDur(F.predictions[0].secs)}`, sparkValues: F.vdot_trend.slice(-26).map((p) => p[1]) });
  for (const key of ["rhr", "hrv", "sleep_h", "stress"]) {
    const m = D.health[key];
    if (!m) continue;
    const v = m.latest_avg7 ?? m.latest, b = m.latest_base, diff = b == null || v == null ? null : v - b;
    tile(k, { label: m.label, value: num(v, m.digits), unit: m.unit, delta: diff == null ? "7-day average" : `${Math.abs(diff).toFixed(Math.abs(diff) >= 10 ? 0 : Math.max(1, m.digits))} vs 28-day baseline (7-day avg)`, dir: diff == null || Math.abs(diff) < 0.05 ? null : diff > 0 ? "up" : "down", goodDir: m.good, sparkValues: m.avg7.slice(-60) });
  }
  if (D.recovery.length) { const r = D.recovery[D.recovery.length - 1]; tile(k, { label: "Recovery signal", value: r.score, unit: "/ 100", sub: `as of ${fmtDate(r.date)}`, sparkValues: D.recovery.slice(-60).map((x) => x.score) }); }

  root.append(h("h2", null, "Trends"));
  const g = h("div", { class: "grid g2" });
  root.append(g);
  chartLoad(g, t); chartWeeklyDist(g, t); chartRecovery(g, t);
  if (D.health.rhr) chartHealthMetric(g, "rhr", t);
}

function chartLoad(g, t) {
  const L = DATA.load, pick = (arr) => L.days.map((d, i) => [d, arr[i]]).filter((p) => inR(p[0]));
  const o = baseOption(t, { legend: ["Fitness (42-day)", "Fatigue (7-day)"], tip: tip((v) => num(v, 1)), zero: true });
  o.series = [line("Fitness (42-day)", pick(L.ctl), t.s[0]), line("Fatigue (7-day)", pick(L.atl), t.s[1])];
  chartCard(g, { title: "Fitness and fatigue", sub: "Exponentially weighted training load from heart rate (TRIMP). Fitness is the slow average, fatigue the fast one.", note: "Computed here from your heart-rate samples. This is the open Banister model, not Garmin's Training Status." }, o);
}
function chartForm(g, t) {
  const L = DATA.load, data = L.days.map((d, i) => [d, L.tsb[i]]).filter((p) => inR(p[0]));
  const o = baseOption(t, { tip: tip((v) => (v > 0 ? "+" : "") + num(v, 1)) });
  o.series = [line("Form", data, t.s[0], { markLine: { silent: true, symbol: "none", label: { show: false }, lineStyle: { color: t.axis, type: "solid", width: 1 }, data: [{ yAxis: 0 }] } })];
  chartCard(g, { title: "Form", sub: "Fitness minus fatigue. Above zero you are fresh; well below it you are absorbing a heavy block." }, o);
}
function chartAcwr(g, t) {
  const L = DATA.load, data = L.days.map((d, i) => [d, L.acwr[i]]).filter((p) => inR(p[0]) && p[1] != null);
  const o = baseOption(t, { tip: tip((v) => num(v, 2)) });
  o.series = [line("Load ratio", data, t.s[0], { markArea: { silent: true, itemStyle: { color: t.band }, label: { show: true, position: "insideTopLeft", color: t.muted, fontSize: 11 }, data: [[{ yAxis: 0.8, name: "steady range 0.8–1.3" }, { yAxis: 1.3 }]] } })];
  chartCard(g, { title: "Acute : chronic load ratio", sub: "Last 7 days of load against the last 28. Spikes above about 1.5 are the classic injury-risk pattern." }, o);
}
function chartWeeklyDist(g, t) {
  const W = DATA.weeks.filter((w) => inR(w.week));
  const all = DATA.weeks, idx = new Map(all.map((w, i) => [w.week, i]));
  const avg = W.map((w) => { const i = idx.get(w.week); const s = all.slice(Math.max(0, i - 3), i + 1); return [w.week, +(s.reduce((a, x) => a + x.dist, 0) / s.length / unitM()).toFixed(2)]; });
  const o = baseOption(t, { legend: ["Weekly distance", "4-week average"], tip: tip((v) => `${num(v, 1)} ${du()}`, (x) => `Week of ${fmtDate(x)}`), zero: true });
  o.series = [bars("Weekly distance", W.map((w) => [w.week, +(w.dist / unitM()).toFixed(2)]), t.s[0]), line("4-week average", avg, t.ink2)];
  chartCard(g, { title: `Weekly running distance (${du()})`, sub: "Weeks start on Monday; the current week is partial.", vf: (v) => num(v, 1), xf: (x) => `Week of ${fmtDate(x)}` }, o);
}
function chartRecovery(g, t) {
  const R = DATA.recovery.filter((r) => inR(r.date));
  const o = baseOption(t, { tip: tip((v) => num(v)), yMin: 0, yMax: 100 });
  o.series = [line("Recovery signal", R.map((r) => [r.date, r.score]), t.s[0], { markLine: { silent: true, symbol: "none", label: { show: false }, lineStyle: { color: t.axis, type: "solid", width: 1 }, data: [{ yAxis: 50 }] } })];
  chartCard(g, { title: "Recovery signal", sub: "50 is your normal. Blends resting HR, HRV and sleep (each against your own 28-day baseline) with training form.", note: "A heuristic built here from your data, not a Garmin metric and not medical advice.", empty: "Needs resting HR, HRV or sleep history." }, o);
}

function chartHealthMetric(g, key, t, height) {
  const m = DATA.health[key];
  if (!m) return;
  const keep = m.dates.map((d, i) => (inR(d) ? i : -1)).filter((i) => i >= 0);
  const dates = keep.map((i) => m.dates[i]);
  const fmt = m.unit === "clock" ? (v) => fmtClock(v) : (v) => `${num(v, m.digits)}${m.unit ? " " + m.unit : ""}`;
  const o = baseOption(t, { legend: ["Daily", "7-day average", "Normal range"], tip: tip(fmt), yFmt: m.unit === "clock" ? (v) => fmtClock(v) : undefined });
  o.series = [
    ...band(dates, keep.map((i) => m.lo[i]), keep.map((i) => m.hi[i]), t, "Normal range"),
    line("Daily", keep.map((i) => [m.dates[i], m.values[i]]), t.de, { lineStyle: { width: 1, color: t.de }, itemStyle: { color: t.de } }),
    line("7-day average", keep.map((i) => [m.dates[i], m.avg7[i]]), t.s[0]),
  ];
  const good = m.good === "up" ? "Higher is generally better." : m.good === "down" ? "Lower is generally better." : "";
  chartCard(g, { title: m.label + (m.unit && m.unit !== "clock" ? ` (${m.unit})` : ""), sub: `Shaded band is your own 28-day mean ± 1 SD. ${good}`, height: height || 230, vf: (v, name) => (name === "Normal range" ? "" : m.unit === "clock" ? fmtClock(v) : num(v, m.digits)) }, o);
}

function viewRunning(root) {
  const D = DATA, t = theme();
  if (!D.runs.length) { root.append(h("div", { class: "card empty" }, "No runs synced yet.")); return; }
  const runs = D.runs.filter((r) => inR(r.date));

  root.append(h("h2", null, "Training load"), h("p", { class: "lede" }, `Load is TRIMP: minutes weighted by how far heart rate sits between your resting (${D.athlete.hr_rest}) and maximum (${D.athlete.hr_max}) values. All activity types count.`));
  let g = h("div", { class: "grid g2" }); root.append(g);
  chartLoad(g, t); chartForm(g, t); chartAcwr(g, t);
  {
    const L = D.load, data = L.days.map((d, i) => [d, L.load[i]]).filter((p) => inR(p[0]));
    const o = baseOption(t, { tip: tip((v) => num(v)), zero: true });
    o.series = [bars("Daily load", data, t.s[0], { barMaxWidth: 6, itemStyle: { color: t.s[0], borderRadius: [2, 2, 0, 0] } })];
    chartCard(g, { title: "Daily load", sub: `Last 7 days: ${num(L.week_load)} total` + (L.monotony ? `, monotony ${L.monotony} (above 2 means every day looks the same), strain ${num(L.strain)}.` : ".") }, o);
  }

  root.append(h("h2", null, "Volume"));
  g = h("div", { class: "grid g2" }); root.append(g);
  chartWeeklyDist(g, t);
  const W = D.weeks.filter((w) => inR(w.week)), wk = (x) => `Week of ${fmtDate(x)}`;
  {
    const o = baseOption(t, { legend: ["Longest run", "Rest of week"], tip: tip((v) => `${num(v, 1)} ${du()}`, wk), zero: true });
    o.series = [stackBar("Longest run", W.map((w) => [w.week, +(w.long / unitM()).toFixed(2)]), t.s[0], t), stackBar("Rest of week", W.map((w) => [w.week, +((w.dist - w.long) / unitM()).toFixed(2)]), t.s[1], t)];
    o.series[1].itemStyle.borderRadius = [4, 4, 0, 0];
    chartCard(g, { title: `Long run share of the week (${du()})`, sub: "A long run above roughly a third of weekly distance concentrates the stress in one day.", xf: wk, vf: (v) => num(v, 1) }, o);
  }
  {
    const names = ["Zone 1", "Zone 2", "Zone 3", "Zone 4", "Zone 5"];
    const o = baseOption(t, { legend: names, tip: tip((v) => `${num(v, 1)} h`, wk), zero: true });
    o.series = names.map((nm, i) => stackBar(nm, W.map((w) => [w.week, +(w.zones[i] / 3600).toFixed(2)]), t.z[i], t));
    const f = D.athlete.zone_floors;
    chartCard(g, { title: "Weekly running time by heart-rate zone (hours)", sub: `Zones start at ${f.join(" / ")} bpm (${D.athlete.zone_source}).`, xf: wk, vf: (v) => num(v, 2) }, o);
  }
  {
    const o = baseOption(t, { tip: tip((v) => `${num(v)} m`, wk), zero: true });
    o.series = [bars("Elevation gain", W.map((w) => [w.week, Math.round(w.ascent)]), t.s[0])];
    chartCard(g, { title: "Weekly elevation gain (m)", xf: wk }, o);
  }
  calendarCard(root, t);

  root.append(h("h2", null, "Intensity distribution"));
  {
    const c = card(root, { title: "Easy, moderate and hard running time", sub: `Easy is below ${D.athlete.lt1} bpm, hard is at or above ${D.athlete.lt2} bpm (threshold ${D.athlete.lt_source}). Endurance programmes typically aim for roughly 80% easy.` });
    const colors = [t.z[0], t.z[2], t.z[4]], names = ["Easy", "Moderate", "Hard"];
    const span = (a, b) => { const lo = isoDaysAgo(b), hi = isoDaysAgo(a); const rs = D.runs.filter((r) => r.date.slice(0, 10) > lo && r.date.slice(0, 10) <= hi); return names.map((nm, i) => ({ name: nm, value: rs.reduce((s, r) => s + r.dom[i], 0) })); };
    segbar(c.el, "Last 4 weeks", span(0, 28), colors);
    segbar(c.el, "Previous 4 weeks", span(28, 56), colors);
    segbar(c.el, "Selected range", names.map((nm, i) => ({ name: nm, value: runs.reduce((s, r) => s + r.dom[i], 0) })), colors);
    c.el.append(h("div", { class: "legend" }, names.map((nm, i) => h("span", null, h("i", { style: `background:${colors[i]}` }), nm))));
    c.finish();
  }

  root.append(h("h2", null, "Aerobic fitness"), h("p", { class: "lede" }, "Derived from pace and heart-rate samples in each run file. Grade-adjusted, so hilly runs compare fairly with flat ones."));
  g = h("div", { class: "grid g2" }); root.append(g);
  {
    const pts = D.fitness.ef.filter((p) => inR(p.date));
    const o = baseOption(t, { legend: ["Steady run", "6-week median"], tip: tip((v) => `${num(v, 3)} m/beat`) });
    o.series = [dots("Steady run", pts.map((p) => [p.date, p.ef, p.id]), t.de), line("6-week median", pts.filter((p) => p.trend != null).map((p) => [p.date, p.trend]), t.s[0])];
    chartCard(g, { title: "Aerobic efficiency (metres per heartbeat)", sub: "Grade-adjusted speed divided by heart rate on steady runs, after the first 10 minutes. Rising means more speed for the same effort.", vf: (v) => num(v, 3), onPick: openRun, note: "Click a dot to open the run. Heat, dehydration and fatigue push this down independently of fitness." }, o);
  }
  {
    const F = D.fitness;
    const o = baseOption(t, { legend: ["Best effort in a run", "Best of trailing 90 days"], tip: tip((v) => num(v, 1)) });
    o.series = [dots("Best effort in a run", F.vdot.filter((p) => inR(p.date) && p.vdot > (F.vdot_now || 0) * 0.8).map((p) => [p.date, p.vdot, p.id]), t.de), line("Best of trailing 90 days", F.vdot_trend.filter((p) => inR(p[0]) && p[1] != null), t.s[0], { step: "end" })];
    chartCard(g, { title: "Demonstrated fitness (VDOT)", sub: "Daniels' VDOT from the fastest 1 mile-to-marathon segment inside each run. Comparable to a VO2 max estimate, but only as high as your hardest recent effort.", onPick: openRun, vf: (v) => num(v, 1) }, o);
  }
  {
    const pts = D.fitness.decoupling.filter((p) => inR(p.date));
    const o = baseOption(t, { tip: tip((v, n, p) => `${num(v, 1)}% over ${p.value[3]} min`) });
    o.series = [bars("Decoupling", pts.map((p) => [p.date, p.value, p.id, p.mins]), t.s[0], { barMaxWidth: 10, markLine: { silent: true, symbol: "none", label: { formatter: "5%", color: t.muted, fontSize: 11 }, lineStyle: { color: t.axis, type: "solid", width: 1 }, data: [{ yAxis: 5 }] } })];
    chartCard(g, { title: "Aerobic decoupling on runs over 45 minutes (%)", sub: "How much pace-per-heartbeat falls from the first half to the second. Under 5% indicates solid aerobic endurance at that pace.", onPick: openRun, vf: (v) => num(v, 1) }, o);
  }
  // Only drawn when the activity files carry temperature (many Garmin exports do not).
  if (runs.some((r) => r.temp != null)) {
    const pts = runs.filter((r) => r.steady && r.temp != null && r.ef);
    const o = baseOption(t, { x: "value", item: true, xName: "Average temperature on the watch (°C)", tip: (p) => `${esc(fmtDate(p.value[3]))}<br>${p.value[0]} °C · <b>${num(p.value[1], 3)} m/beat</b>`, xFmt: (v) => v });
    o.grid.bottom = 22;
    o.series = [dots("Steady run", pts.map((r) => [r.temp, r.ef, r.id, r.date]), t.s[0])];
    o._xLabel = "Temp °C";
    chartCard(g, { title: "Efficiency against temperature", sub: "Each dot is a steady run. A downward slope to the right is the cost of heat.", onPick: (id) => openRun(id), xf: (x) => String(x), vf: (v) => num(v, 3), note: "Watch temperature reads a few degrees warm because of body heat." }, o);
  }

  root.append(h("h2", null, "Performance"));
  performance(root, t);

  root.append(h("h2", null, "Running form"));
  g = h("div", { class: "grid g2" }); root.append(g);
  {
    const pts = runs.filter((r) => r.avg_cad && r.avg_v);
    const o = baseOption(t, { x: "value", item: true, xInverse: true, xName: `Average pace (min/${du()})`, xFmt: (v) => fmtDur(v), tip: (p) => `${esc(fmtDate(p.value[3]))}<br>${fmtDur(p.value[0])} /${du()} · <b>${num(p.value[1])} spm</b>` });
    o.grid.bottom = 22; o._xLabel = "Pace";
    o.series = [dots("Run", pts.map((r) => [Math.round(paceSecs(r.avg_v)), r.avg_cad, r.id, r.date]), t.s[0])];
    chartCard(g, { title: "Cadence against pace (steps per minute)", sub: "Faster to the right. Cadence normally rises with speed; a flat cloud means you speed up mostly by lengthening stride.", onPick: openRun, xf: (x) => fmtDur(x), vf: (v) => num(v) }, o);
  }
  for (const [key, title, unit, digits] of [["avg_cad", "Cadence trend (steps per minute)", "spm", 0], ["stride_m", "Stride length trend (m)", "m", 2], ["gct", "Ground contact time (ms)", "ms", 0], ["vo", "Vertical oscillation (mm)", "mm", 0], ["power", "Running power (W)", "W", 0]]) {
    const pts = runs.filter((r) => r[key] != null).reverse();
    if (!pts.length) continue;
    const med = pts.map((r, i) => { const w = pts.slice(Math.max(0, i - 9), i + 1).map((x) => x[key]); return [r.date.slice(0, 10), +median(w).toFixed(3)]; });
    const o = baseOption(t, { legend: ["Run", "10-run median"], tip: tip((v) => `${num(v, digits)} ${unit}`) });
    o.series = [dots("Run", pts.map((r) => [r.date.slice(0, 10), r[key], r.id]), t.de), line("10-run median", med, t.s[0])];
    chartCard(g, { title, onPick: openRun, vf: (v) => num(v, digits) }, o);
  }
  if (!runs.some((r) => r.gct != null)) root.append(h("p", { class: "note" }, "Ground contact time, vertical oscillation and power appear here automatically if your files contain them. On a Forerunner 945 they need a running-dynamics accessory such as an HRM-Pro or HRM-Run strap."));
}

function calendarCard(root, t) {
  const start = isoDaysAgo(364), byDay = new Map();
  DATA.runs.forEach((r) => { const d = r.date.slice(0, 10); if (d >= start) byDay.set(d, (byDay.get(d) || 0) + r.dist / unitM()); });
  const data = [...byDay].map(([d, v]) => [d, +v.toFixed(2)]);
  const max = Math.max(1, ...data.map((p) => p[1]));
  const o = {
    animation: false, textStyle: { fontFamily: 'system-ui, -apple-system, "Segoe UI", sans-serif' },
    tooltip: { confine: true, backgroundColor: t.surface, borderColor: t.axis, borderWidth: 1, textStyle: { color: t.ink, fontSize: 12 }, formatter: (p) => `${esc(fmtDate(p.value[0]))}: <b>${p.value[1].toFixed(1)} ${du()}</b>` },
    visualMap: { min: 0, max, calculable: false, orient: "horizontal", right: 0, top: 0, itemWidth: 10, itemHeight: 90, text: [`${max.toFixed(0)} ${du()}`, "0"], textStyle: { color: t.muted, fontSize: 11 }, inRange: { color: [t.seqLo, t.seqHi] } },
    calendar: { top: 46, left: 34, right: 6, bottom: 4, cellSize: ["auto", 15], range: [start, DATA.meta.today], itemStyle: { color: t.page, borderColor: t.surface, borderWidth: 2 }, splitLine: { show: false }, yearLabel: { show: false }, dayLabel: { firstDay: 1, color: t.muted, fontSize: 10, nameMap: ["S", "M", "T", "W", "T", "F", "S"] }, monthLabel: { color: t.muted, fontSize: 11 } },
    series: [{ name: "Distance", type: "heatmap", coordinateSystem: "calendar", data }],
  };
  chartCard(root, { title: "Running days, last 12 months", sub: `Darker means a longer day. ${data.length} running days in the last year.`, height: 170, noTable: true }, o);
}

function performance(root, t) {
  const D = DATA, F = D.fitness, B = D.best;
  const g = h("div", { class: "grid g2" }); root.append(g);
  {
    const c = card(g, { title: "Best efforts", sub: "Fastest segment at each distance found inside any run, by elapsed time." });
    if (!B.table.length) c.el.append(h("div", { class: "empty" }, "Needs run files with distance samples."));
    else {
      const cell = (e) => (e ? h("td", { title: fmtDate(e.date) }, fmtDur(e.secs)) : h("td", null, "–"));
      c.el.append(h("div", { class: "scroll" }, h("table", null,
        h("thead", null, h("tr", null, ["Distance", "All time", "Date", "Last 12 months", "Last 90 days", "Pace"].map((x, i) => h("th", { class: i === 0 ? "l" : null }, x)))),
        h("tbody", null, B.table.map((r) => h("tr", { class: "click", onclick: () => openRun(r.all.id) }, h("td", null, r.label), cell(r.all), h("td", null, fmtDate(r.all.date)), cell(r.y1), cell(r.d90), h("td", null, `${fmtPace(r.m / r.all.secs)} /${du()}`)))))));
    }
    c.finish();
  }
  {
    const c = card(g, { title: "Equivalent race times", sub: F.vdot_now ? `From VDOT ${F.vdot_now.toFixed(1)}, your best effort of the last ${F.vdot_window} days.` : "Needs at least one hard effort of a mile or longer.", note: "These are equal-performance times, not forecasts. Efforts buried inside training runs understate race ability, and the half and marathon times assume endurance training to match." });
    if (F.predictions.length) {
      const names = { "5k": "5 km", "10k": "10 km", HM: "Half marathon", M: "Marathon" }, m = { "5k": 5000, "10k": 10000, HM: 21097.5, M: 42195 };
      c.el.append(h("table", null, h("thead", null, h("tr", null, ["Race", "Time", "Pace"].map((x, i) => h("th", { class: i === 0 ? "l" : null }, x)))),
        h("tbody", null, F.predictions.map((p) => h("tr", null, h("td", null, names[p.label]), h("td", null, fmtDur(p.secs)), h("td", null, `${fmtPace(m[p.label] / p.secs)} /${du()}`))))));
      if (F.critical && F.critical.valid) c.el.append(h("p", { class: "note" }, `Critical speed ${fmtPace(F.critical.cs)} /${du()} with ${F.critical.dprime} m of reserve above it, fitted to ${F.critical.n} best efforts from the last 90 days. Critical speed approximates the fastest pace you can hold in a steady state.`));
    }
    c.finish();
  }
  const labels = Object.keys(B.efforts);
  if (labels.length) {
    if (!labels.includes(state.effort)) state.effort = labels.includes("5k") ? "5k" : labels[0];
    const wrap = h("div"); root.append(wrap);
    const draw = () => {
      wrap.replaceChildren();
      const all = B.efforts[state.effort];
      let best = Infinity; const prog = [];
      all.forEach(([d, s]) => { if (s < best) { best = s; prog.push([d, s]); } });
      if (prog.length) prog.push([DATA.meta.today, best]);
      // Carry the standing best into the visible range when it was set before it.
      const before = prog.filter((p) => !inR(p[0]));
      if (before.length && cut()) prog.splice(before.length, 0, [cut(), before[before.length - 1][1]]);
      const fastest = Math.min(...all.map((e) => e[1]));
      const o = baseOption(t, { legend: ["Effort", "Best to date"], yInverse: true, yFmt: (v) => fmtDur(v), tip: tip((v) => fmtDur(v)) });
      o.series = [dots("Effort", all.filter((e) => inR(e[0]) && e[1] < fastest * 1.35).map((e) => [e[0], e[1], e[2]]), t.de), line("Best to date", prog.filter((p) => inR(p[0])), t.s[0], { step: "end" })];
      const c = chartCard(wrap, { title: `Progression at ${state.effort}`, sub: "Each dot is the fastest segment at this distance within one run; faster is higher. Only efforts within 35% of your best are shown.", height: 260, onPick: openRun, vf: (v) => fmtDur(v) }, o);
      const pills = h("div", { class: "pills", role: "group", "aria-label": "Distance" }, labels.map((l) => h("button", { type: "button", "aria-pressed": String(l === state.effort), onclick: () => { state.effort = l; draw(); } }, l)));
      wrap.querySelector(".card-head").after(pills);
      return c;
    };
    draw();
  }
}

function viewRuns(root) {
  const D = DATA, t = theme();
  if (state.runId) { runDetail(root, state.runId, t); return; }
  const runs = D.runs.filter((r) => inR(r.date));
  root.append(h("h2", null, `Runs (${runs.length})`), h("p", { class: "lede" }, "Click a row for the full breakdown. Click a column heading to sort."));
  const cols = [
    ["date", "Date", (r) => fmtDate(r.date)], ["name", "Name", (r) => r.name], ["dist", du(), (r) => fmtDist(r.dist, 2)],
    ["moving_s", "Time", (r) => fmtDur(r.moving_s)], ["avg_v", `Pace /${du()}`, (r) => fmtPace(r.avg_v)], ["gap_v", "Grade-adj.", (r) => fmtPace(r.gap_v)],
    ["avg_hr", "Avg HR", (r) => num(r.avg_hr)], ["peak_hr", "Peak HR", (r) => num(r.peak_hr)], ["ef", "m/beat", (r) => num(r.ef, 2)],
    ["decoupling", "Decoupl. %", (r) => num(r.decoupling, 1)], ["avg_cad", "Cadence", (r) => num(r.avg_cad)], ["ascent", "Ascent m", (r) => num(r.ascent)],
    ["trimp", "Load", (r) => num(r.trimp)], ["garmin_load", "Garmin load", (r) => num(r.garmin_load)], ["te", "Aerobic TE", (r) => num(r.te, 1)], ["vdot", "VDOT", (r) => num(r.vdot, 1)],
  ];
  const { key, dir } = state.sort;
  const sorted = [...runs].sort((a, b) => { const x = a[key], y = b[key]; if (x == null) return 1; if (y == null) return -1; return (x < y ? -1 : x > y ? 1 : 0) * dir; });
  const c = h("div", { class: "card" });
  c.append(h("div", { class: "scroll", style: "max-height:72vh" }, h("table", null,
    h("thead", null, h("tr", null, cols.map(([k, label], i) => h("th", { class: "sortable" + (i < 2 ? " l" : ""), "aria-sort": key === k ? (dir > 0 ? "ascending" : "descending") : null, onclick: () => { state.sort = { key: k, dir: key === k ? -dir : -1 }; render(); } }, label + (key === k ? (dir > 0 ? " ▲" : " ▼") : ""))))),
    h("tbody", null, sorted.map((r) => h("tr", { class: "click", onclick: () => openRun(r.id) }, cols.map(([, , f], i) => h("td", { class: i < 2 ? "l" : null }, f(r)))))))));
  root.append(c);
  if (D.others.length) {
    root.append(h("h2", null, "Other activities"));
    root.append(h("div", { class: "card" }, h("table", null, h("thead", null, h("tr", null, ["Type", "Count", "Time", du()].map((x, i) => h("th", { class: i === 0 ? "l" : null }, x)))),
      h("tbody", null, D.others.map((o) => h("tr", null, h("td", null, o.type.replace(/_/g, " ")), h("td", null, o.count), h("td", null, fmtDur(o.time)), h("td", null, o.dist ? fmtDist(o.dist, 0) : "–")))))));
  }
}

function openRun(id) { state.runId = id; state.tab = "runs"; render(); window.scrollTo(0, 0); }
function readHash() {
  const [tab, id] = location.hash.replace(/^#/, "").split("/");
  if (TABS.some((t) => t[0] === tab)) { state.tab = tab; state.runId = tab === "runs" && id ? Number(id) : null; }
}
function writeHash() {
  const want = "#" + state.tab + (state.tab === "runs" && state.runId ? "/" + state.runId : "");
  if (location.hash !== want) history.replaceState(null, "", want);
}

async function runDetail(root, id, t) {
  const back = h("button", { class: "btn", type: "button", onclick: () => { state.runId = null; render(); } }, "← All runs");
  const head = h("div", { class: "detail-head" }, h("h2", null, "Loading…"), back);
  root.append(head);
  let A;
  try { A = await (await fetch(`/api/activity/${id}`)).json(); } catch (e) { head.firstChild.textContent = "Could not load this run."; return; }
  if (state.runId !== id || state.tab !== "runs") return;
  const row = DATA.runs.find((r) => r.id === id) || {}, m = A.metrics || {}, S = A.series;
  head.firstChild.textContent = `${A.name || "Run"} · ${fmtDate(A.start)} ${String(A.start).slice(11, 16)}`;
  const k = h("div", { class: "grid kpis" }); root.append(k);
  const T = (label, value, unit, sub) => tile(k, { label, value, unit, sub });
  T("Distance", fmtDist(m.dist ?? row.dist, 2), du());
  T("Moving time", fmtDur(m.moving_s ?? row.moving_s), null, m.elapsed_s ? `elapsed ${fmtDur(m.elapsed_s)}` : null);
  T("Pace", fmtPace(m.avg_v ?? row.avg_v), `/${du()}`, m.gap_v ? `grade-adjusted ${fmtPace(m.gap_v)}` : null);
  T("Heart rate", num(m.avg_hr ?? row.avg_hr), "bpm", m.peak_hr ? `peak ${m.peak_hr}` : null);
  if (A.trimp != null) T("Load", A.trimp, "TRIMP", row.garmin_load ? `Garmin load ${num(row.garmin_load)}` : null);
  if (row.te) T("Garmin training effect", num(row.te, 1), "aerobic", row.te_anaerobic != null ? `anaerobic ${num(row.te_anaerobic, 1)}` : null);
  if (row.gct) T("Ground contact", num(row.gct), "ms", row.vo ? `vertical oscillation ${num(row.vo / 10, 1)} cm` : null);
  if (row.power) T("Power", num(row.power), "W");
  if (m.ef) T("Efficiency", num(m.ef, 3), "m/beat");
  if (m.decoupling != null && (m.moving_s || 0) >= 2700) T("Decoupling", num(m.decoupling, 1), "%", `HR drift ${num(m.hr_drift, 1)}%`);
  if (m.avg_cad) T("Cadence", num(m.avg_cad), "spm", m.stride_m ? `stride ${num(m.stride_m, 2)} m` : null);
  if (m.ascent != null) T("Ascent", num(m.ascent), "m");
  if (row.vdot) T("Best-effort VDOT", num(row.vdot, 1));
  if (!S) { root.append(h("div", { class: "card empty" }, "No sample file is stored for this activity, so only summary numbers are available.")); return; }

  root.append(h("h2", null, "Through the run"));
  const g = h("div", { class: "grid" }); root.append(g);
  const xs = S.d.map((d) => +(d / unitM()).toFixed(3)), xf = (v) => `${Number(v).toFixed(2)} ${du()}`;
  const group = [];
  const mk = (title, ys, color, opts = {}) => {
    const o = baseOption(t, { x: "value", xFmt: (v) => String(+Number(v).toFixed(1)), tip: tip(opts.vf, xf), yInverse: opts.inv, yFmt: opts.yf, yMin: opts.min, yMax: opts.max, legend: opts.legend });
    o._xLabel = du();
    if (opts.step) { o.yAxis.interval = opts.step; o.yAxis.scale = false; }
    o.xAxis.min = 0; o.xAxis.max = xs[xs.length - 1];
    o.series = [line(opts.name || title, xs.map((x, i) => [x, ys[i]]), color, opts.area ? { areaStyle: { color, opacity: 0.1 } } : {})];
    if (opts.second) o.series.push(line(opts.second.name, xs.map((x, i) => [x, opts.second.ys[i]]), opts.second.color));
    const c = chartCard(g, { title, sub: opts.sub, height: 170, xf, vf: opts.vf }, o);
    if (c) group.push(c);
  };
  const pace = S.v.map((v) => (v > 0.5 ? Math.round(paceSecs(v)) : null)), sp = pace.filter((x) => x != null), pm = median(sp);
  const gap = S.gap ? S.gap.map((v) => (v > 0.5 ? Math.round(paceSecs(v)) : null)) : null;
  const pLo = Math.min(...sp), pHi = Math.min(Math.max(...sp), pm * 1.5), pStep = [15, 30, 60, 120, 300].find((x) => (pHi - pLo) / x <= 7) || 300;
  mk(`Pace (min/${du()})`, pace, t.s[0], { inv: true, yf: (v) => fmtDur(v), vf: (v) => fmtDur(v), min: Math.floor(pLo / pStep) * pStep, max: Math.ceil(pHi / pStep) * pStep, step: pStep, name: "Pace", legend: gap ? ["Pace", "Grade-adjusted"] : null, second: gap ? { name: "Grade-adjusted", ys: gap, color: t.s[1] } : null, sub: "Faster is higher." });
  if (S.hr.some((x) => x != null)) mk("Heart rate (bpm)", S.hr, t.s[0], { vf: (v) => `${num(v)} bpm` });
  if (S.alt) mk("Elevation (m)", S.alt, t.s[0], { vf: (v) => `${num(v)} m`, area: true });
  if (S.cad) mk("Cadence (spm)", S.cad, t.s[0], { vf: (v) => `${num(v)} spm` });
  if (S.pw) mk("Power (W)", S.pw, t.s[0], { vf: (v) => `${num(v)} W` });
  if (group.length > 1) echarts.connect(group);

  const g2 = h("div", { class: "grid g2" }); root.append(h("h2", null, "Breakdown"), g2);
  const splits = state.km ? m.splits_km : m.splits_mi;
  if (splits && splits.length) {
    const c = card(g2, { title: `Splits per ${du()}`, sub: "Grade-adjusted pace is what the split would have cost on flat ground." });
    c.el.append(h("div", { class: "scroll", style: "max-height:420px" }, h("table", null,
      h("thead", null, h("tr", null, [du(), "Time", "Pace", "Grade-adj.", "HR", "Cadence", "Elev. m"].map((x) => h("th", null, x)))),
      h("tbody", null, splits.map((s) => h("tr", null, h("td", null, s.m >= unitM() - 1 ? s.n : (s.m / unitM()).toFixed(2)), h("td", null, fmtDur(s.s)), h("td", null, fmtDur(s.s * unitM() / s.m)), h("td", null, s.gap_s ? fmtDur(s.gap_s * unitM() / s.m) : "–"), h("td", null, num(s.hr)), h("td", null, num(s.cad)), h("td", null, s.elev == null ? "–" : (s.elev > 0 ? "+" : "") + num(s.elev))))))));
    c.finish();
  }
  {
    const c = card(g2, { title: "Heart-rate zones and route" });
    if (A.zones) {
      segbar(c.el, "Time in zone", A.zones.map((z, i) => ({ name: `Zone ${i + 1}`, value: z })), t.z);
      c.el.append(h("div", { class: "legend" }, A.zones.map((z, i) => h("span", null, h("i", { style: `background:${t.z[i]}` }), `Z${i + 1} from ${A.zone_floors[i]} bpm · ${fmtDur(z)}`))));
    }
    if (S.track) c.el.append(routeSvg(S.track, t)); else c.el.append(h("p", { class: "note" }, "No GPS track in this file."));
    c.finish();
  }
  if (m.best && Object.keys(m.best).length) {
    const c = card(g2, { title: "Fastest segments in this run" });
    c.el.append(h("table", null, h("thead", null, h("tr", null, ["Distance", "Time", "Pace"].map((x, i) => h("th", { class: i === 0 ? "l" : null }, x)))),
      h("tbody", null, Object.entries(m.best).map(([l, s]) => { const d = { "400m": 400, "1k": 1000, "1mi": MILE, "3k": 3000, "5k": 5000, "10k": 10000, "15k": 15000, HM: 21097.5, "30k": 30000, M: 42195 }[l]; return h("tr", null, h("td", null, l), h("td", null, fmtDur(s)), h("td", null, `${fmtPace(d / s)} /${du()}`)); }))));
    c.finish();
  }
  if (m.laps && m.laps.length > 1) {
    const c = card(g2, { title: "Laps recorded on the watch" });
    c.el.append(h("div", { class: "scroll", style: "max-height:420px" }, h("table", null, h("thead", null, h("tr", null, ["Lap", du(), "Time", "Pace", "HR", "Cadence"].map((x) => h("th", null, x)))),
      h("tbody", null, m.laps.map((l, i) => h("tr", null, h("td", null, i + 1), h("td", null, fmtDist(l.dist, 2)), h("td", null, fmtDur(l.time)), h("td", null, l.dist && l.time ? fmtPace(l.dist / l.time) : "–"), h("td", null, num(l.hr)), h("td", null, num(l.cad))))))));
    c.finish();
  }
}

function routeSvg(track, t) {
  const lat0 = track[0][0], kx = Math.cos((lat0 * Math.PI) / 180);
  const pts = track.map(([la, lo]) => [lo * kx, -la]);
  const xs = pts.map((p) => p[0]), ys = pts.map((p) => p[1]);
  const x0 = Math.min(...xs), y0 = Math.min(...ys), w = Math.max(...xs) - x0 || 1e-6, hh = Math.max(...ys) - y0 || 1e-6;
  const W = 600, H = 260, s = Math.min((W - 24) / w, (H - 24) / hh), ox = (W - w * s) / 2, oy = (H - hh * s) / 2;
  const P = pts.map(([x, y]) => [ox + (x - x0) * s, oy + (y - y0) * s]);
  const ns = "http://www.w3.org/2000/svg", svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`); svg.setAttribute("class", "route"); svg.setAttribute("role", "img"); svg.setAttribute("aria-label", "Route outline");
  const pl = document.createElementNS(ns, "polyline");
  pl.setAttribute("points", P.map((p) => p.map((n) => n.toFixed(1)).join(",")).join(" "));
  pl.setAttribute("fill", "none"); pl.setAttribute("stroke", t.s[0]); pl.setAttribute("stroke-width", "2"); pl.setAttribute("stroke-linejoin", "round"); pl.setAttribute("stroke-linecap", "round");
  svg.append(pl);
  [[P[0], t.s[2], "Start"], [P[P.length - 1], t.s[1], "Finish"]].forEach(([p, color, name]) => {
    const c = document.createElementNS(ns, "circle");
    c.setAttribute("cx", p[0]); c.setAttribute("cy", p[1]); c.setAttribute("r", 5); c.setAttribute("fill", color); c.setAttribute("stroke", t.surface); c.setAttribute("stroke-width", 2);
    const title = document.createElementNS(ns, "title"); title.textContent = name; c.append(title); svg.append(c);
  });
  const wrap = h("div", null, svg, h("div", { class: "legend" }, h("span", null, h("i", { style: `background:${t.s[2]};border-radius:50%` }), "Start"), h("span", null, h("i", { style: `background:${t.s[1]};border-radius:50%` }), "Finish")));
  return wrap;
}

function viewHealth(root) {
  const D = DATA, t = theme(), H = D.health;
  if (!Object.keys(H).length) { root.append(h("div", { class: "card empty" }, "No daily health data synced yet.")); return; }
  root.append(h("h2", null, "Latest against your baseline"));
  const k = h("div", { class: "grid kpis" }); root.append(k);
  for (const key of ["rhr", "hrv", "sleep_h", "sleep_score", "stress", "bb_high", "spo2", "resp", "steps", "weight", "fitness_age"]) {
    const m = H[key]; if (!m) continue;
    const v = m.latest_avg7 ?? m.latest, b = m.latest_base, diff = b == null || v == null ? null : v - b;
    tile(k, { label: m.label, value: num(v, m.digits), unit: m.unit, delta: diff == null ? "7-day average" : `${Math.abs(diff).toFixed(Math.abs(diff) >= 10 ? 0 : Math.max(1, m.digits))} vs 28-day baseline (7-day avg)`, dir: diff == null || Math.abs(diff) < 0.05 ? null : diff > 0 ? "up" : "down", goodDir: m.good, sparkValues: m.avg7.slice(-60), sub: m.stale_days > 3 ? `last reading ${fmtDate(m.last_date)}` : null });
  }

  root.append(h("h2", null, "Recovery"), h("p", { class: "lede" }, "Resting heart rate and HRV are the two overnight markers that move first when training, illness or poor sleep are catching up with you. Read them against the shaded band, which is your own normal range."));
  let g = h("div", { class: "grid g2" }); root.append(g);
  chartRecovery(g, t);
  ["rhr", "hrv", "stress", "bb_high", "bb_low"].forEach((key) => chartHealthMetric(g, key, t));

  root.append(h("h2", null, "Sleep"));
  g = h("div", { class: "grid g2" }); root.append(g);
  chartHealthMetric(g, "sleep_h", t); chartHealthMetric(g, "sleep_score", t);
  sleepStages(g, t); sleepWindow(g, t);

  root.append(h("h2", null, "Body"));
  g = h("div", { class: "grid g2" }); root.append(g);
  ["spo2", "resp", "weight", "fitness_age", "steps", "active_kcal"].forEach((key) => chartHealthMetric(g, key, t));

  root.append(h("h2", null, "How your signals move together"));
  {
    const C = D.correlations;
    const c = card(root, { title: "Day-to-day relationships in your own data", sub: "Each bar is a correlation between two signals, both measured as the deviation from your own rolling baseline so slow fitness trends do not create false links.", note: "Roughly: under 0.2 is noise, 0.2–0.4 a weak pattern, above 0.4 a clear one. Correlation in a single person's data is a prompt to pay attention, not proof of cause." });
    if (!C.length) c.el.append(h("div", { class: "empty" }, "Needs at least 20 days where both signals exist."));
    else {
      const div = h("div", { class: "chart", style: `height:${C.length * 38 + 30}px` }); c.el.append(div);
      const chart = track(echarts.init(div), div);
      const o = baseOption(t, { x: "value", item: true, tip: (p) => `${esc(p.name)}<br><b>r = ${p.value > 0 ? "+" : ""}${p.value.toFixed(2)}</b> over ${C[p.dataIndex].n} days` });
      o.xAxis = { type: "value", min: -1, max: 1, axisLabel: { color: t.muted, fontSize: 11 }, splitLine: { lineStyle: { color: t.grid } }, axisLine: { show: false } };
      o.yAxis = { type: "category", inverse: true, data: C.map((x) => `${x.x} → ${x.y}`), axisLine: { lineStyle: { color: t.axis } }, axisTick: { show: false }, axisLabel: { color: t.ink2, fontSize: 12, width: 300, overflow: "break" } };
      o.series = [{ type: "bar", barMaxWidth: 14, data: C.map((x) => ({ value: x.r, itemStyle: { color: x.r >= 0 ? t.pos : t.neg, borderRadius: x.r >= 0 ? [0, 4, 4, 0] : [4, 0, 0, 4] } })), label: { show: true, position: "right", color: t.ink2, fontSize: 12, formatter: (p) => (p.value > 0 ? "+" : "") + p.value.toFixed(2) } }];
      chart.setOption(o);
      c.el.append(h("div", { class: "legend" }, h("span", null, h("i", { style: `background:${t.pos}` }), "Move together"), h("span", null, h("i", { style: `background:${t.neg}` }), "Move opposite")));
    }
    c.finish();
  }
}

function weeklyBuckets(dates) { return dates.map((d) => { const x = new Date(d + "T12:00:00"); x.setDate(x.getDate() - ((x.getDay() + 6) % 7)); return x.toISOString().slice(0, 10); }); }

function sleepStages(g, t) {
  const H = DATA.health, keys = [["deep_h", "Deep"], ["light_h", "Light"], ["rem_h", "REM"], ["awake_h", "Awake"]].filter(([k]) => H[k]);
  if (keys.length < 2) return;
  const colors = { Deep: t.s[1], Light: t.s[0], REM: t.s[2], Awake: t.s[3] };
  const weekly = !state.range || state.range > 120;
  const series = keys.map(([k, name]) => {
    const m = H[k], idx = m.dates.map((d, i) => (inR(d) ? i : -1)).filter((i) => i >= 0);
    let data = idx.map((i) => [m.dates[i], m.values[i]]);
    if (weekly) { const b = new Map(); const wk = weeklyBuckets(data.map((p) => p[0])); data.forEach((p, i) => { if (!b.has(wk[i])) b.set(wk[i], []); b.get(wk[i]).push(p[1]); }); data = [...b].map(([d, v]) => [d, +mean(v).toFixed(2)]); }
    return stackBar(name, data, colors[name], t);
  });
  const o = baseOption(t, { legend: keys.map((k) => k[1]), tip: tip((v) => `${num(v, 1)} h`, weekly ? (x) => `Week of ${fmtDate(x)}` : fmtDate), zero: true });
  o.series = series;
  chartCard(g, { title: "Sleep stages (hours)", sub: weekly ? "Nightly average for each week." : "Per night.", vf: (v) => num(v, 2) }, o);
}

function sleepWindow(g, t) {
  const a = DATA.health.sleep_start, b = DATA.health.sleep_end;
  if (!a || !b) return;
  const wake = new Map(b.dates.map((d, i) => [d, b.values[i]]));
  const rows = a.dates.map((d, i) => [d, a.values[i], wake.get(d)]).filter((r) => inR(r[0]) && r[2] != null).slice(-120);
  const o = baseOption(t, { yInverse: true, yMin: 20, yMax: 36, yFmt: (v) => fmtClock(v), tip: (ps) => { const p = ps.find((x) => x.seriesName === "Asleep"); if (!p) return ""; const bed = p.value[2], up = p.value[3]; return `${esc(fmtDate(p.value[0]))}<br>${fmtClock(bed)} → ${fmtClock(up)} <b>(${(up - bed).toFixed(1)} h in bed)</b>`; } });
  o.yAxis.scale = false; o.yAxis.interval = 2;
  o.series = [{ name: "_base", type: "bar", stack: "w", silent: true, itemStyle: { color: "transparent" }, data: rows.map((r) => [r[0], r[1]]), barMaxWidth: 8 },
    { name: "Asleep", type: "bar", stack: "w", barMaxWidth: 8, itemStyle: { color: t.s[0], borderRadius: 3 }, data: rows.map((r) => [r[0], +(r[2] + 24 - r[1]).toFixed(2), r[1], r[2] + 24]) }];
  const sd = (v) => { const m = mean(v); return Math.sqrt(mean(v.map((x) => (x - m) ** 2))) * 60; };
  const last = rows.slice(-28);
  chartCard(g, { title: "Sleep window", sub: `Each bar runs from bedtime to wake time (last ${rows.length} nights). Over the last 28 nights bedtime varied by ±${num(sd(last.map((r) => r[1])))} min and wake time by ±${num(sd(last.map((r) => r[2])))} min.`, noTable: true }, o);
}

async function viewExplore(root) {
  const D = DATA, t = theme();
  root.append(h("h2", null, "Every daily metric Garmin returns"), h("p", { class: "lede" }, "All numeric fields from the daily health endpoints are stored, including ones the dashboard has no dedicated chart for. Pick any to plot it."));
  const cols = h("div", { class: "cols" }); root.append(cols);
  const left = h("div", { class: "card" }), right = h("div");
  cols.append(left, right);
  let catalog = [];
  try { catalog = await (await fetch("/api/catalog")).json(); } catch { /* handled below */ }
  if (state.tab !== "explore") return;
  if (!catalog.length) { left.append(h("div", { class: "empty" }, "Nothing synced yet.")); return; }
  const search = h("input", { class: "search", type: "search", placeholder: `Filter ${catalog.length} metrics`, "aria-label": "Filter metrics" });
  const list = h("div", { class: "catalog" });
  left.append(search, list);
  const show = async (key) => {
    state.exploreKey = key;
    list.querySelectorAll("button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.key === key)));
    const data = (await (await fetch(`/api/metric?key=${encodeURIComponent(key)}`)).json()).filter((p) => inR(p[0]));
    right.replaceChildren();
    const o = baseOption(t, { tip: tip((v) => String(+Number(v).toFixed(3))) });
    o.series = [line(key, data, t.s[0], data.length < 60 ? { showSymbol: true } : {})];
    chartCard(right, { title: key, sub: `${data.length} days in the selected range. Raw values exactly as Garmin reports them.`, height: 340 }, o);
    mapping(right);
  };
  const fill = () => {
    const q = search.value.toLowerCase();
    list.replaceChildren(...catalog.filter((c) => c.metric.toLowerCase().includes(q)).map((c) => { const b = h("button", { type: "button", "aria-pressed": String(c.metric === state.exploreKey), onclick: () => show(c.metric) }, c.metric, h("span", null, `${c.n} d`)); b.dataset.key = c.metric; return b; }));
  };
  search.addEventListener("input", fill);
  fill();
  const mapping = (parent) => {
    const M = D.meta.mapping, labels = Object.fromEntries(Object.entries(D.health).map(([k, v]) => [k, v.label]));
    parent.append(h("div", { class: "card", style: "margin-top:14px" }, h("h3", null, "Which Garmin field feeds each chart"),
      h("table", null, h("thead", null, h("tr", null, h("th", { class: "l" }, "Dashboard metric"), h("th", { class: "l" }, "Garmin field"))),
        h("tbody", null, Object.entries(M).map(([k, v]) => h("tr", null, h("td", null, labels[k] || k), h("td", { class: "l" }, v || "not found in your data")))))));
  };
  if (state.exploreKey && catalog.some((c) => c.metric === state.exploreKey)) show(state.exploreKey);
  else show((catalog.find((c) => /restingHeartRate$/.test(c.metric)) || catalog[0]).metric);
}

// ---------- shell ----------
/** Body weight follows the unit setting: kg with km, lb with miles. */
function applyWeightUnit() {
  const H = DATA && DATA.health;
  if (!H || !(H.weight || H._weight_kg)) return;
  if (!H._weight_kg) H._weight_kg = H.weight;
  const src = H._weight_kg, f = state.km ? 1 : 1 / 0.45359237;
  const conv = (v) => (v == null ? v : Array.isArray(v) ? v.map(conv) : typeof v === "number" ? +(v * f).toFixed(2) : v);
  H.weight = { ...src, unit: state.km ? "kg" : "lb" };
  for (const k of ["values", "avg7", "base", "lo", "hi", "latest", "latest_avg7", "latest_base"]) if (k in src) H.weight[k] = conv(src[k]);
}

function render() {
  applyWeightUnit();
  sizeWatch.disconnect();
  charts.forEach((c) => c.dispose());
  charts = [];
  const root = document.getElementById("view");
  root.replaceChildren();
  writeHash();
  document.querySelectorAll("#tabs button").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.tab === state.tab)));
  const sel = document.querySelector('#tabs button[aria-selected="true"]'), strip = document.getElementById("tabs");
  if (sel && strip.scrollWidth > strip.clientWidth) strip.scrollLeft = sel.offsetLeft - (strip.clientWidth - sel.offsetWidth) / 2;
  document.querySelectorAll("#range button").forEach((b) => b.setAttribute("aria-pressed", String(Number(b.dataset.v) === state.range)));
  document.querySelectorAll("#units button").forEach((b) => b.setAttribute("aria-pressed", String((b.dataset.v === "km") === state.km)));
  if (!DATA) { root.append(h("div", { class: "card empty" }, "Loading…")); return; }
  if (!DATA.meta.activities && !Object.keys(DATA.health).length) { onboarding(root); return; }
  ({ overview: viewOverview, analysis: viewAnalysis, running: viewRunning, strength: viewStrength, runs: viewRuns, health: viewHealth, explore: viewExplore, ask: viewAsk })[state.tab](root);
}

function onboarding(root) {
  root.append(h("div", { class: "card", style: "max-width:720px" },
    h("h2", null, "No data yet"),
    h("p", { class: "lede" }, "The dashboard is running, but nothing has been synced from Garmin."),
    h("ol", null,
      h("li", null, "Sign in at connect.garmin.com, open Settings → Personal API Token, create a key and copy it (it is shown once)."),
      h("li", null, "Save it as the only line of the file .config\\garmin\\connect-personal-api-key in your Windows user folder."),
      h("li", null, "Press Sync now above, or run: python -m gdash sync")),
    h("p", { class: "note" }, "To look around first, stop the server and start it with: python -m gdash serve --demo")));
}

// Top-left status: when the PC last pulled from Garmin, and when Lift Log last synced with the PC.
function whenLabel(d) {
  const day = (x) => x.toDateString(), t = d.toTimeString().slice(0, 5);   // local calendar day
  const today = new Date(), y = new Date(Date.now() - 864e5);
  if (day(d) === day(today)) return `today ${t}`;
  if (day(d) === day(y)) return `yesterday ${t}`;
  return `${d.toLocaleDateString(undefined, { month: "short", day: "numeric" })} ${t}`;
}
async function syncInfo(m) {
  const el = document.getElementById("sync-info");
  if (m.demo) { el.textContent = "Demo data"; return; }
  const keep = (s) => s.replace(/ /g, " ");   // each part wraps as a whole on a phone
  const failing = !!m.last_sync_error;
  const garmin = h("span", { class: failing ? "sync-bad" : "" },
    keep((m.last_sync ? `Garmin ${whenLabel(new Date(m.last_sync))}` : "Garmin: not synced yet") + (failing ? " (failing)" : "")));
  el.replaceChildren(garmin);
  el.title = "Garmin: when this PC last finished a download from Garmin Connect (your watch syncs to Garmin separately).";
  try {
    const info = await (await fetch("/api/phone")).json();
    const seen = Math.max(0, ...(info.devices || []).map((d) => d.last_seen || 0));
    if (!(info.devices || []).length) return;
    el.append(" · ", keep("Phone " + (seen ? whenLabel(new Date(seen * 1000)) : "never")));
    el.title += " Phone: when Lift Log last synced with this PC.";
  } catch { /* phone service off: show Garmin only */ }
}

function syncProblem(m) {
  if (m.demo || !m.last_sync_error) return null;
  const tried = m.last_sync_attempt ? ` (last tried ${whenLabel(new Date(m.last_sync_attempt))})` : "";
  const asOf = m.last_sync ? ` Everything here is as of ${whenLabel(new Date(m.last_sync))}.` : "";
  const token = /access token/.test(m.last_sync_error)
    ? " If this lasts more than a day, check your key at connect.garmin.com/app/settings/personalApiToken; if it has expired or looks wrong, create a new one and save it over the old key file."
    : "";
  return `Garmin sync is failing${tried}: ${m.last_sync_error}.${asOf}${token}`;
}

async function load() {
  ANALYSIS = null;   // re-read the study whenever the data is reloaded
  try { DATA = await (await fetch("/api/dashboard")).json(); }
  catch (e) { document.getElementById("view").replaceChildren(h("div", { class: "card empty" }, "Could not reach the local server. Is `python -m gdash serve` still running?")); return; }
  if (DATA.error) { document.getElementById("view").replaceChildren(h("div", { class: "card empty" }, `Server error: ${DATA.error}`)); return; }
  const m = DATA.meta, banner = document.getElementById("banner");
  if (saved("units", null) == null && m.statute) state.km = false;   // follow the Garmin account's unit system
  syncInfo(m);
  const msgs = [], problem = syncProblem(m);
  if (problem) msgs.push(problem);
  if (m.demo) msgs.push("DEMO DATA. Every number on this page is simulated, not yours. Run a real sync and start the server without --demo to see your own.");
  else {
    const missing = m.runs - m.runs_with_streams;
    if (m.runs && missing > 0) msgs.push(`${missing} of ${m.runs} runs have no sample file yet, so pace/HR analysis for them is summary-only. Run sync again to continue downloading.`);
  }
  banner.hidden = !msgs.length; banner.textContent = msgs.join(" ");
  document.getElementById("sync").disabled = !!m.demo;
  render();
}

async function pollSync() {
  const btn = document.getElementById("sync"), info = document.getElementById("sync-info");
  const s = await (await fetch("/api/sync")).json();
  if (s.running) { btn.disabled = true; btn.textContent = "Syncing…"; info.textContent = s.log[s.log.length - 1] || "Starting…"; setTimeout(pollSync, 2000); return; }
  btn.disabled = false; btn.textContent = "Sync now";
  if (s.ok === false) {
    await load();   // the stored failure reason (if any) becomes the banner
    const b = document.getElementById("banner");
    if (!syncProblem(DATA.meta || {})) { b.hidden = false; b.textContent = s.log[s.log.length - 1] || "Sync failed."; }
  }
  else if (s.ok === true) await load();
}

function init() {
  const tabs = document.getElementById("tabs");
  TABS.forEach(([id, label]) => { const b = h("button", { type: "button", role: "tab", onclick: () => { state.tab = id; state.runId = null; render(); } }, label); b.dataset.tab = id; tabs.append(b); });
  const range = document.getElementById("range");
  RANGES.forEach(([v, label]) => { const b = h("button", { type: "button", onclick: () => { state.range = v; save("range", v); render(); } }, label); b.dataset.v = v; range.append(b); });
  const units = document.getElementById("units");
  ["km", "mi"].forEach((u) => { const b = h("button", { type: "button", onclick: () => { state.km = u === "km"; save("units", u); render(); } }, u); b.dataset.v = u; units.append(b); });
  const root = document.documentElement;
  const forced = new URLSearchParams(location.search).get("theme");
  root.dataset.theme = forced === "light" || forced === "dark" ? forced : saved("theme", matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
  document.getElementById("theme").addEventListener("click", () => { root.dataset.theme = root.dataset.theme === "dark" ? "light" : "dark"; save("theme", root.dataset.theme); render(); });
  document.getElementById("sync").addEventListener("click", async () => { await fetch("/api/sync", { method: "POST" }); pollSync(); });
  readHash();
  window.addEventListener("hashchange", () => { readHash(); render(); });
  window.addEventListener("error", (e) => { if (/ResizeObserver loop/.test(e.message || "")) return;   // harmless browser notice
    const b = document.getElementById("banner"); b.hidden = false; b.textContent = `Dashboard error: ${e.message} (${String(e.filename).split("/").pop()}:${e.lineno})`; });
  window.addEventListener("unhandledrejection", (e) => { const b = document.getElementById("banner"); b.hidden = false; b.textContent = `Dashboard error: ${e.reason && e.reason.message || e.reason}`; });
  let timer; window.addEventListener("resize", () => { clearTimeout(timer); timer = setTimeout(() => charts.forEach((c) => c.resize()), 120); });
  render(); load(); pollSync();
}
init();
