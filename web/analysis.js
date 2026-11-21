/* Analysis tab: renders the training-response study produced by `python -m gdash analyze`. */
"use strict";

let ANALYSIS = null;
const KM_PER_MILE = 1.609344;

/** Dot-and-whisker rows on one shared scale: an estimate with its 95% interval. */
function intervalCard(parent, { title, sub, rows, fmt, note, axisLabel, free }) {
  const t = theme();
  const c = card(parent, { title, sub, note });
  if (!rows || !rows.length) { c.el.append(h("div", { class: "empty" }, "Not enough data for this yet.")); c.finish(); return; }
  const lo = free ? Math.min(...rows.map((r) => r.lo)) : Math.min(0, ...rows.map((r) => r.lo));
  const hi = free ? Math.max(...rows.map((r) => r.hi)) : Math.max(0, ...rows.map((r) => r.hi));
  const pad = (hi - lo) * 0.06 || 1, a = lo - pad, b = hi + pad, X = (v) => ((v - a) / (b - a)) * 300;
  const ns = "http://www.w3.org/2000/svg";
  const list = h("div", { class: "ivl", role: "table", "aria-label": title });
  rows.forEach((r) => {
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", "0 0 300 20"); svg.setAttribute("preserveAspectRatio", "none"); svg.setAttribute("aria-hidden", "true");
    const mk = (tag, attrs) => { const e = document.createElementNS(ns, tag); for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v); svg.append(e); return e; };
    if (!free) mk("line", { x1: X(0), x2: X(0), y1: 0, y2: 20, stroke: t.axis, "stroke-width": 1, "vector-effect": "non-scaling-stroke" });
    mk("line", { x1: X(r.lo), x2: X(r.hi), y1: 10, y2: 10, stroke: t.s[0], "stroke-width": 2, "stroke-linecap": "round", "vector-effect": "non-scaling-stroke", opacity: 0.55 });
    mk("rect", { x: X(r.mean) - 2.2, y: 5, width: 4.4, height: 10, rx: 2, fill: t.s[0] });
    list.append(h("div", { class: "ivl-row", role: "row", title: `${r.label}: ${fmt(r.mean)} (95% interval ${fmt(r.lo)} to ${fmt(r.hi)}${r.n ? `, ${r.n} observations` : ""})` },
      h("div", { class: "ivl-label", role: "cell" }, r.label, r.n ? h("span", null, ` n=${r.n}`) : null),
      h("div", { class: "ivl-plot", role: "presentation" }, svg),
      h("div", { class: "ivl-value", role: "cell" }, fmt(r.mean), h("span", null, ` ${fmt(r.lo)} to ${fmt(r.hi)}`))));
  });
  c.el.append(list);
  if (axisLabel) c.el.append(h("p", { class: "note" }, axisLabel));
  c.finish();
}

function simpleTable(head, rows, opts = {}) {
  return h("div", { class: "scroll", style: opts.maxHeight ? `max-height:${opts.maxHeight}px` : null }, h("table", null,
    h("thead", null, h("tr", null, head.map((x, i) => h("th", { class: i < (opts.left || 1) ? "l" : null }, x)))),
    h("tbody", null, rows.map((r) => h("tr", r.onclick ? { class: "click", onclick: r.onclick } : null, r.cells.map((x, i) => h("td", { class: i < (opts.left || 1) ? "l" : null }, x == null ? "–" : x)))))));
}

async function viewAnalysis(root) {
  if (!ANALYSIS) {
    root.append(h("div", { class: "card empty" }, "Loading the analysis…"));
    try { ANALYSIS = await (await fetch("/api/analysis")).json(); } catch { ANALYSIS = { missing: true }; }
    if (state.tab !== "analysis") return;
    root.replaceChildren();
  }
  const A = ANALYSIS, t = theme();
  // This tab is about the long view: open it on the full history the first time.
  if (!A.missing && !state.analysisSeen) {
    state.analysisSeen = true;
    if (state.range !== 0) { state.range = 0; render(); return; }
  }
  if (A.missing) {
    ANALYSIS = null;
    root.append(h("div", { class: "card", style: "max-width:720px" }, h("h2", null, "No analysis yet"),
      h("p", { class: "lede" }, A.demo ? "The study runs on real data only. Start the dashboard without --demo." : "Run the study once from the project folder; after that it refreshes itself whenever you sync."),
      A.demo ? null : h("pre", null, ".\\.venv\\Scripts\\python.exe -m gdash analyze")));
    return;
  }
  const km2u = (km) => km / (state.km ? 1 : KM_PER_MILE), U = du(), unitWord = state.km ? "km" : "miles";
  const P = (v) => (v ? `${fmtPace(v)} /${U}` : "–");
  const tenKm = state.km ? 10 : 10 * KM_PER_MILE;           // "10 of your units" in km
  const pct = (v, d = 1) => `${v > 0 ? "+" : ""}${Number(v).toFixed(d)}%`;
  const F = A.fitness, R = A.response, S = A.speed, Pt = A.portrait;
  const paceS = (v) => Math.round(paceSecs(v));

  // ---------- header ----------
  root.append(h("h2", null, "What your training history says"),
    h("p", { class: "lede" }, `A study of all ${Pt.runs.toLocaleString()} runs (${Math.round(km2u(Pt.km)).toLocaleString()} ${unitWord}, ${Math.round(Pt.hours).toLocaleString()} hours) since ${fmtDate(Pt.first)}, ` +
      `built from the samples in every activity file plus your nightly health data. Updated ${fmtDate(A.generated)}. It refreshes whenever you sync.`));
  const facts = h("div", { class: "grid kpis" }); root.append(facts);
  tile(facts, { label: `Pace at ${F.ref_hr} bpm, now`, value: fmtPace(F.now.v), unit: `/${U}`, sub: F.year_ago ? `a year ago ${fmtPace(F.year_ago)}` : null });
  tile(facts, { label: "Best on record", value: fmtPace(F.peak.v_uncorrected), unit: `/${U}`, sub: `${fmtDate(F.peak.date)}, on the old watch` });
  tile(facts, { label: "Typical week", value: num(km2u(Pt.km_per_week)), unit: U, sub: `${num(Pt.run_days_per_week, 1)} run days, mostly at ${fmtClock(Pt.typical_hour)}` });
  tile(facts, { label: `Per +10 ${U} a week`, value: pct(R.volume_only.per_unit * tenKm), sub: `fitness, 95% ${num(R.volume_only.lo * tenKm, 1)} to ${num(R.volume_only.hi * tenKm, 1)}%` });
  tile(facts, { label: "Adaptation half-life", value: num(R.half_life_days), unit: "days", sub: `${num(R.kappa * 100)}% of the gap per 4 weeks` });
  tile(facts, { label: `Faster than ${fmtPace(3.7)}/${U}`, value: num(Pt.vfast_min_per_week, 1), unit: "min/week", sub: `${num(S.vfast_total_hours)} hours in ${num(Pt.weeks / 52, 1)} years` });

  // ---------- recommendations ----------
  root.append(h("h2", null, "Conclusions and what to do with them"),
    h("p", { class: "lede" }, "Each conclusion states the evidence behind it and how sure the data lets us be. They describe patterns in your own history, which is not the same as proof of cause."));
  const recs = h("div", { class: "recs" }); root.append(recs);
  A.recommendations.forEach((r, i) => recs.append(h("article", { class: "card rec" },
    h("div", { class: "rec-head" }, h("span", { class: "rec-n" }, String(i + 1)), h("h3", null, r.title), h("span", { class: "conf" }, `Confidence: ${r.confidence}`)),
    h("p", null, r.finding), h("p", { class: "do" }, h("b", null, "What to do: "), r.action))));

  // ---------- experiments ----------
  root.append(h("h2", null, "Your experiments"),
    h("p", { class: "lede" }, "Change one thing for 8-12 weeks and see whether your fitness beats what the model expects from the distance you ran. The forecast holds your moderate and hard minutes at their level before the start, so beating it means the change did something your mileage alone does not explain."));
  const expBox = h("div"); root.append(expBox);
  experimentsSection(expBox, A, t);

  // ---------- fitness curve ----------
  root.append(h("h2", null, "Your aerobic fitness, 2020 to now"),
    h("p", { class: "lede" }, `Fitness here is the pace you can hold at ${F.ref_hr} bpm in average conditions at 6 am. It comes from ${F.n_segments.toLocaleString()} steady three-minute stretches across ${F.n_runs.toLocaleString()} outdoor runs, with heart rate, time into the run, ${A.conditions.weather ? "measured temperature and dew point, " : ""}season and time of day separated out by regression.`));
  {
    const wk = F.dates.map((d, i) => [d, paceS(F.v[i]), paceS(F.v_uncorrected[i])]).filter((p) => inR(p[0]));
    const pts = F.runs.filter((p) => inR(p[0])).map((p) => [p[0], paceS(p[1]), p[2]]);
    const ys = wk.map((p) => p[1]).concat(wk.map((p) => p[2])), lo = Math.min(...ys), hi = Math.max(...ys);
    const names = ["Single run", "Fitness, sensors harmonised", "Fitness as recorded"];
    const o = baseOption(t, { legend: names, yInverse: true, yFmt: (v) => fmtDur(v), yMin: Math.floor((lo - 25) / 10) * 10, yMax: Math.ceil((hi + 25) / 10) * 10, tip: tip((v) => `${fmtDur(v)} /${U}`) });
    const marks = [[F.sensor.watch_date, "Forerunner 955"], [F.sensor.strap_date, "Chest strap"]].filter((m) => m[0] && inR(m[0]));
    o.series = [
      dots(names[0], pts.filter((p) => p[1] >= o.yAxis.min && p[1] <= o.yAxis.max), t.de, { symbolSize: 4, itemStyle: { color: t.de } }),
      line(names[1], wk.map((p) => [p[0], p[1]]), t.s[0], { markLine: { silent: true, symbol: "none", lineStyle: { color: t.axis, type: "solid", width: 1 }, label: { color: t.muted, fontSize: 11, formatter: (p) => p.name }, data: marks.map((m, i) => ({ xAxis: m[0], name: m[1], label: { position: i ? "start" : "end" } })) } }),
      line(names[2], wk.map((p) => [p[0], p[2]]), t.s[1], { lineStyle: { width: 1.5, color: t.s[1] } }),
    ];
    chartCard(root, { title: `Pace at ${F.ref_hr} bpm (min/${U})`, sub: `Faster is higher. The new watch reads about ${num(F.sensor.watch_pct, 1)}% "fitter" than the old one at the same effort and the chest strap another ${num(F.sensor.strap_pct, 1)}%, measured from the jump on the days they changed. The blue line translates the old-watch years into today's terms; the orange line is what was recorded.`,
      height: 340, onPick: openRun, vf: (v) => fmtDur(v), note: `Checks: day by day, a run's distance from this curve agrees with Garmin's performance condition (r = ${num(F.validation.pc_corr, 2)}, ${F.validation.pc_n} runs) and with how you rated the run (r = ${num(F.validation.feel_corr, 2)}). One run is only good to about ±${num(F.run_sd_pct, 1)}%, which is why the curve uses all of them.` }, o);
  }

  // ---------- what moves it ----------
  root.append(h("h2", null, "What moves your fitness"),
    h("p", { class: "lede" }, `Your history was cut into ${R.n_blocks} consecutive four-week blocks. In each, fitness moves part of the way from where it was toward the level your training in that block would sustain. Fitting that to all blocks gives the long-run effect of each ingredient, with a bootstrap interval.`));
  let g = h("div", { class: "grid g2" }); root.append(g);
  {
    const eff = (e, scale, label) => ({ label, mean: e.per_unit * scale, lo: e.lo * scale, hi: e.hi * scale });
    const E = Object.fromEntries(R.effects.map((e) => [e.key, e])), alt = R.alt;
    const rows = [
      eff(R.volume_only, tenKm, `+10 ${U} a week (distance alone)`),
      eff(E.mod_h, 0.5, "+30 min a week at moderate effort"),
      eff(E.hard_h, 0.25, "+15 min a week at hard effort"),
      eff(alt.long_vs_short[1], tenKm, `+10 ${U} a week inside long runs`),
      eff(alt.long_vs_short[0], tenKm, `+10 ${U} a week inside shorter runs`),
      eff(alt.frequency[1], 1, "+1 run day a week at the same distance"),
    ];
    intervalCard(g, { title: "Long-run effect on fitness (% speed at the same heart rate)", sub: `Moderate is ${DATA.athlete.lt1}-${DATA.athlete.lt2} bpm, hard is above ${DATA.athlete.lt2}. A bar that crosses zero means the data cannot tell whether the effect is real.`, rows, fmt: (v) => pct(v),
      note: `Distance is the only ingredient whose interval stays clear of zero. Hard running has a wide interval because you have done so little of it (about ${num(E.hard_h.mean * 60)} minutes a week).` });
  }
  {
    const pts = R.sim.dates.map((d, i) => [d, paceS(R.sim.actual[i]), paceS(R.sim.model[i])]).filter((p) => inR(p[0]));
    const names = ["Measured", "Predicted from training alone"];
    const o = baseOption(t, { legend: names, yInverse: true, yFmt: (v) => fmtDur(v), tip: tip((v) => `${fmtDur(v)} /${U}`, (x) => `4 weeks from ${fmtDate(x)}`) });
    o.series = [line(names[0], pts.map((p) => [p[0], p[1]]), t.s[0]), line(names[1], pts.map((p) => [p[0], p[2]]), t.s[1])];
    chartCard(g, { title: "Does the model reproduce your history?", sub: `Starting from your first block and given only what you ran afterwards, the model traces the orange line (correlation ${num(R.sim.corr, 2)} with what was measured).`, height: 300, vf: (v) => fmtDur(v), xf: (x) => `4 weeks from ${fmtDate(x)}`,
      note: `Honest limits: it explains ${num(R.r2_in * 100)}% of block-to-block change in-sample and ${num(R.r2_cv * 100)}% on blocks held out. ` + R.split.map((s) => `${s.label}: error ${num(s.rmse, 1)}% against ${num(s.rmse_no_change, 1)}% for assuming no change.`).join(" ") }, o);
  }
  {
    const blocks = R.sim.dates.map((d, i) => [d, +km2u(R.sim.km[i]).toFixed(1)]).filter((p) => inR(p[0]));
    const o = baseOption(t, { zero: true, tip: tip((v) => `${num(v, 1)} ${U} a week`, (x) => `4 weeks from ${fmtDate(x)}`) });
    o.series = [bars(`Weekly distance (${U})`, blocks, t.s[0])];
    chartCard(g, { title: `Average weekly distance in each four-week block (${U})`, sub: "Read against the chart above: fitness follows these swings with a lag of a month or two.", height: 240, xf: (x) => `4 weeks from ${fmtDate(x)}`, vf: (v) => num(v, 1) }, o);
  }
  {
    const c = card(root, { title: "Biggest four-week gains and losses", sub: "What you were doing in the blocks where fitness moved most. \"vs model\" is how far the change was from what your training predicted." });
    c.el.style.marginTop = "14px";
    const row = (m) => ({ cells: [fmtDate(m.start), `${num(km2u(m.km_prev))} → ${num(km2u(m.km))}`, num(m.run_days, 1), `${num(m.mod_h * 60)} / ${num(m.hard_h * 60)}`, `${fmtPace(m.v_from)} → ${fmtPace(m.v_to)}`, pct(m.change), pct(m.vs_model)] });
    c.el.append(simpleTable(["Block from", `${U}/week (before → during)`, "Run days", "Mod / hard min", `Pace at ${F.ref_hr}`, "Change", "vs model"],
      [{ cells: ["Gains", "", "", "", "", "", ""] }, ...R.gains.map(row), { cells: ["Losses", "", "", "", "", "", ""] }, ...R.drops.map(row)]));
    c.finish();
  }

  // ---------- planner ----------
  root.append(h("h2", null, "What-if planner"),
    h("p", { class: "lede" }, "Enter a weekly routine and see where your own fitted model says it leads if you hold it. Treat the output as a direction and rough size, not a promise: the interval around the distance effect alone is about ±40%."));
  planner(root, A, t);
  g = h("div", { class: "grid g2" }); root.append(g);
  {
    const c = card(g, { title: "Scenarios from your last eight weeks", sub: `Baseline: ${num(km2u(R.current.km))} ${U} a week over ${num(R.current.run_days, 1)} days, ${num(R.current.mod_h * 60)} minutes moderate and ${num(R.current.hard_h * 60)} hard.` });
    c.el.append(simpleTable(["Routine, held for months", `Settles at (pace at ${F.ref_hr} bpm)`, "vs holding"],
      R.scenarios.map((s) => ({ cells: [s.label, P(s.v), s.key === "hold" ? "–" : pct((s.v / R.scenarios[0].v - 1) * 100)] }))));
    c.finish();
  }
  {
    const c = card(g, { title: "Distance needed to hold a given fitness", sub: "From the distance-only model, at your usual mix of efforts.", note: `You are at ${P(F.now.v)} on ${num(km2u(R.current.km))} ${U} a week.` });
    c.el.append(simpleTable([`Pace at ${F.ref_hr} bpm`, `Weekly distance (${U})`], R.maintenance.map((m) => ({ cells: [P(m.v), num(km2u(m.km))] }))));
    c.finish();
  }

  // ---------- good day / bad day ----------
  const D = A.day;
  root.append(h("h2", null, "What makes a good day"),
    h("p", { class: "lede" }, `For each run, "run quality" is how much faster (+) or slower (−) you went than your fitness curve predicts for that heart rate, time of day and season. It varies by about ±${num(D.sd, 1)}% from run to run.`));
  {
    const c = card(root, { title: "Can the morning's numbers predict the run?", sub: "Gradient-boosted models tested on stretches of time they were not trained on. R² near zero or below means no predictive value." });
    c.el.append(simpleTable(["Model", "Runs", "R² on unseen periods", "Verdict"], D.ml.map((m) => ({ cells: [m.label, m.n, num(m.r2, 2), m.r2 > 0.1 ? "Predictive" : m.r2 > 0.02 ? "Weak" : "Not predictable"] }))));
    c.finish();
  }
  const groups = { rhythm: "Training rhythm", body: "Sleep and recovery markers", garmin: "Against Garmin's performance condition (since May 2024)" };
  for (const [key, title] of Object.entries(groups)) {
    root.append(h("h3", { class: "subhead" }, title));
    const gg = h("div", { class: "grid g2" }); root.append(gg);
    D.effects.filter((e) => e.group === key).forEach((e) => intervalCard(gg, { title: e.title.replace(/\(km\)/, `(${U})`), rows: e.rows.map((r) => ({ ...r, label: e.key === "km_prev7" ? kmRange(r.label) : r.label })), fmt: e.target === "pc_early" ? (v) => `${v > 0 ? "+" : ""}${v.toFixed(1)}` : (v) => pct(v), axisLabel: e.target === "pc_early" ? "Performance condition points early in the run (0 = matches Garmin's baseline for you)." : "Run quality, % against your fitness curve." }));
  }
  function kmRange(label) { return state.km ? label : label.replace(/\d+(\.\d+)?/g, (x) => String(Math.round(Number(x) / KM_PER_MILE))); }

  // ---------- recovery ----------
  const Rc = A.recovery;
  root.append(h("h2", null, "What drives your overnight recovery"),
    h("p", { class: "lede" }, "Unlike run quality, your nights are predictable. HRV is shown in standard deviations from your own four-week norm."));
  {
    const c = card(root, { title: "How well can each night be predicted from the day before?", sub: "Same test as above: models scored on periods they never saw." });
    c.el.append(simpleTable(["Outcome", "Days", "R² on unseen periods", "Main drivers"], Rc.ml.map((m) => ({ cells: [m.label, m.n, num(m.r2, 2), m.r2 > 0.05 ? m.importance.slice(0, 3).map((i) => featureName(i.feature)).join(", ") : "none found"] }))));
    c.finish();
  }
  g = h("div", { class: "grid g2" }); root.append(g);
  Rc.effects.forEach((e) => intervalCard(g, { title: `${e.title} → ${e.target === "y_hrv" ? "that night's HRV" : "that night's sleep score"}`, rows: e.rows.map((r) => ({ ...r, label: e.key === "longest_km" ? kmRange(r.label).replace("km", U) : r.label })), fmt: e.target === "y_hrv" ? (v) => `${v > 0 ? "+" : ""}${v.toFixed(2)} SD` : (v) => v.toFixed(0), axisLabel: e.target === "y_hrv" ? "HRV, standard deviations from your norm." : "Sleep score (0-100). The scale is zoomed to the range shown.", free: e.target !== "y_hrv" }));
  {
    const c = card(g, { title: "Your sleep by day of the week", sub: "Median bedtime for the night ending that morning, wake time and hours asleep." });
    c.el.append(simpleTable(["Morning of", "Bedtime", "Wake", "Asleep"], Rc.weekday.map((w) => ({ cells: [w.day, fmtClock(w.bedtime), fmtClock(w.wake), `${num(w.sleep_h, 1)} h`] }))));
    c.finish();
  }

  // ---------- speed ----------
  root.append(h("h2", null, "Speed and performance"),
    h("p", { class: "lede" }, "Fastest segments found inside your outdoor runs each year, and how much running you actually do at speed."));
  g = h("div", { class: "grid g2" }); root.append(g);
  {
    const c = card(g, { title: "Best efforts by year", sub: "Elapsed time for the fastest stretch at each distance." });
    c.el.append(simpleTable(["Year", "400 m", "1 km", "1 mile", "5 km", "10 km"], S.best_by_year.map((b) => ({ cells: [b.year, ...["400m", "1k", "1mi", "5k", "10k"].map((k) => (b[k] ? fmtDur(b[k]) : null))] }))));
    c.finish();
  }
  {
    const o = baseOption(t, { x: "category", zero: true, tip: tip((v) => `${num(v)} min in the year`, (x) => String(x)) });
    o.xAxis.data = S.fast_years.map((y) => String(y.year));
    o.series = [bars(`Minutes faster than ${fmtPace(3.7)}/${U}`, S.fast_years.map((y) => [String(y.year), Math.round(y.minutes)]), t.s[0], { label: { show: true, position: "top", color: t.ink2, fontSize: 11 } })];
    chartCard(g, { title: `Minutes per year faster than ${fmtPace(3.7)}/${U}`, sub: `Whole-year totals. Sessions containing at least 15 such minutes: ${S.fast_years.map((y) => `${y.year}: ${y.sessions_15min}`).join(", ")}.`, height: 250, xf: (x) => String(x), vf: (v) => num(v) }, o);
  }
  {
    const order = ["Easy run", "Long easy run", "Moderate-effort run", "Sustained hard effort", "Intervals or fartlek"].filter((n) => S.session_types.includes(n));
    const colors = [t.s[0], t.s[1], t.s[2], t.s[3], css("--s5")];
    const o = baseOption(t, { x: "category", zero: true, legend: order, tip: tip((v) => `${v} runs`, (x) => String(x)) });
    o.xAxis.data = S.sessions.map((y) => String(y.year));
    o.series = order.map((n, i) => stackBar(n, S.sessions.map((y) => [String(y.year), y[n] || 0]), colors[i], t));
    o.series.forEach((s) => { s.barMaxWidth = 34; s.itemStyle.borderWidth = 1; });
    o.grid.top = 56;
    chartCard(g, { title: "What kind of runs you do", sub: "Every outdoor run sorted into five types by a clustering algorithm using its length, heart rate, pace variability and fast running.", height: 290, xf: (x) => String(x), vf: (v) => String(v) }, o);
  }
  {
    const bands = Object.entries(S.pace_bands);
    const c = card(g, { title: "Heart rate at a given pace, by year", sub: "Median heart rate in steady three-minute stretches at each pace. Lower at the same pace means fitter. Blank where there were under ten stretches.", note: "2021 stands out: lower heart rate at every pace than any year before or since (old watch throughout 2020-2023)." });
    c.el.append(simpleTable(["Year", ...bands.map(([, v]) => `${fmtPace(v[1])}-${fmtPace(v[0])}`)], S.hr_at_pace.map((y) => ({ cells: [y.year, ...bands.map(([k]) => (y[k] ? num(y[k]) : null))] }))));
    c.finish();
  }
  {
    const c = card(root, { title: "Your ten best performances and the six weeks before each", sub: "Ranked by VDOT of the fastest mile-or-longer segment in the run. Click a row to open the run." });
    c.el.append(simpleTable(["Date", "VDOT", "Best mile", "Best 5 km", `${U}/week before`, "Fast min/week", "Moderate min/week", "Long runs", `Pace at ${F.ref_hr} bpm then`],
      S.top_efforts.map((e) => ({ onclick: () => openRun(e.id), cells: [fmtDate(e.date), num(e.vdot, 1), e.mile ? fmtDur(e.mile) : null, e.five_k ? fmtDur(e.five_k) : null, num(km2u(e.km_per_week)), num(e.vfast_per_week, 1), num(e.mod_per_week), e.long_runs, e.fitness_v ? fmtPace(e.fitness_v) : null] }))));
    c.finish();
  }

  // ---------- Garmin VO2 max ----------
  const G = A.garmin_vo2;
  root.append(h("h2", null, "Garmin's VO2 max, explained"),
    h("p", { class: "lede" }, "Your watch writes its VO2 max estimate into every activity file, so the full history is recoverable even though Garmin's API does not offer it."));
  g = h("div", { class: "grid g2" }); root.append(g);
  {
    const data = G.monthly.filter((p) => inR(p[0]));
    const o = baseOption(t, { tip: tip((v) => num(v, 1)) });
    o.series = [line("Garmin VO2 max", data, t.s[0], { markLine: { silent: true, symbol: "none", lineStyle: { color: t.axis, type: "solid", width: 1 }, label: { color: t.muted, fontSize: 11, formatter: (p) => p.name }, data: [[F.sensor.watch_date, "Forerunner 955"], [F.sensor.strap_date, "Chest strap"]].filter((m) => inR(m[0])).map((m, i) => ({ xAxis: m[0], name: m[1], label: { position: i ? "start" : "end" } })) } })];
    chartCard(g, { title: "Garmin VO2 max, monthly median", sub: `It ran ${num(G.old_watch_range[0])}-${num(G.old_watch_range[1])} on the old watch, then climbed from ${num(G.before_switch)} to ${num(G.latest)} after the switch.`, height: 260, vf: (v) => num(v, 1) }, o);
  }
  {
    const data = G.max_hr.filter((p) => inR(p[0]));
    const o = baseOption(t, { tip: tip((v) => `${num(v)} bpm`) });
    o.series = [line("Max heart rate setting", data, t.s[0], { step: "end" })];
    chartCard(g, { title: "Max heart rate the watch was using (bpm)", sub: `The estimate projects your pace out to this number, so raising it raises VO2 max: about ${num(G.per_bpm_max_hr, 1)} points per beat in your data.`, height: 260, vf: (v) => num(v),
      note: `Over the same period your measured pace at ${F.ref_hr} bpm changed ${pct(G.fitness_change_pct, 0)}, or ${pct(G.fitness_change_corrected_pct, 0)} after allowing for the new sensors.` }, o);
  }

  // ---------- conditions ----------
  const C = A.conditions, W = C.weather;
  const months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  root.append(h("h2", null, "Conditions"),
    h("p", { class: "lede" }, W ? `Temperature and dew point for ${W.n_runs.toLocaleString()} runs come from Open-Meteo's historical weather archive, for the ${W.places} place${W.places > 1 ? "s" : ""} you run regularly. Only those places, rounded to about 10 km, and date ranges were sent; ${W.n_runs_without} runs elsewhere or without GPS are not weather-adjusted.`
      : "Your files carry no temperature, so season and time of day stand in for heat and humidity."));
  g = h("div", { class: "grid g2" }); root.append(g);
  if (W) {
    const cost = (sv) => { const x = Math.max(sv - 100, 0) / 10; return (Math.exp(W.coefs.heat * x + W.coefs.heat_sq * x * x / 10) - 1) * 100; };
    const tC = (c) => (state.km ? `${num(c)}°C` : `${num(c * 1.8 + 32)}°F`);
    const typ = Object.entries(W.typical_by_month).map(([m, v]) => [Math.round(v.index_f), +cost(v.index_f).toFixed(2), months[m - 1]]);
    const o = baseOption(t, { x: "value", item: true, legend: ["Speed at the same heart rate", "Your typical run, by month"], xFmt: (v) => v,
      yFmt: (v) => `${v}%`, tip: (p) => `${p.value[0]}°F${p.value[2] ? ` · typical ${esc(p.value[2])}` : ""}<br><b>${pct(p.value[1])}</b>` });
    o.grid.bottom = 22; o.xAxis.min = 90; o.xAxis.max = 175; o.xAxis.name = "Temperature + dew point (°F)"; o._xLabel = "Temp + dew °F";
    const xs = Array.from({ length: 86 }, (_, i) => 90 + i);
    o.series = [line("Speed at the same heart rate", xs.map((x) => [x, +cost(x).toFixed(2)]), t.s[0]),
      dots("Your typical run, by month", typ, t.s[1], { label: { show: true, formatter: (p) => p.value[2], position: "right", color: t.ink2, fontSize: 10 }, labelLayout: { hideOverlap: true } })];
    chartCard(g, { title: "What heat and humidity cost you", sub: "Speed at the same heart rate against a cool, dry run, by temperature plus dew point in °F (the runners' rule of thumb for heat stress). Dots are your median conditions on runs in each month.", height: 280, xf: (x) => `${x}°F`, vf: (v) => pct(v),
      note: `Fitted to your own runs, mostly from day-to-day differences within a season. ${num(W.runs_over_150 * 100)}% of your runs were at 150 or above.` }, o);
    {
      const c = card(g, { title: "Your running weather by month", sub: "Median conditions during your runs, and what they cost against a cool, dry run." });
      c.el.append(simpleTable(["Month", "Temp", "Dew point", "Temp + dew (°F)", "Cost", "Runs"],
        Object.entries(W.typical_by_month).map(([m, v]) => ({ cells: [months[m - 1], tC(v.temp_c), tC(v.dew_c), num(v.index_f), pct(cost(v.index_f)), v.n] }))));
      c.finish();
    }
    {
      const c = card(g, { title: "What measuring the weather changed", sub: "The same fitness model with and without temperature and dew point." });
      c.el.append(simpleTable(["", "Without weather", "With weather"], [
        { cells: ["Unexplained run-to-run spread", `±${num(W.run_sd_without, 2)}%`, `±${num(W.run_sd_with, 2)}%`] },
        { cells: ["Share of variation explained (R²)", num(W.r2_without, 3), num(W.r2_with, 3)] },
        { cells: ["Chest-strap step estimate", pct(W.strap_step_without_pct), pct(A.fitness.sensor.strap_pct)] },
        { cells: ["Slower by early evening in July", pct(W.hour_without.jul["18"]), pct(C.hour.jul["18"])] },
      ]));
      c.el.append(h("p", { class: "note" }, "The chest strap went on in July 2024. Without the weather, part of that summer's heat was being read as a sensor change; fitness, run quality and the response model now use the weather-adjusted numbers."));
      c.finish();
    }
  }
  {
    const o = baseOption(t, { x: "category", tip: tip((v) => pct(v), (x) => String(x)), yFmt: (v) => `${v}%` });
    o.xAxis.data = months;
    o.series = [{ name: "Speed at the same heart rate", type: "bar", barMaxWidth: 24, data: months.map((m, i) => { const v = +Number(C.month[String(i + 1)]).toFixed(2); return { value: [m, v], itemStyle: { color: v >= 0 ? t.pos : t.neg, borderRadius: v >= 0 ? [4, 4, 0, 0] : [0, 0, 4, 4] } }; }) }];
    chartCard(g, W ? { title: "Month of the year, beyond the weather", sub: "Speed at the same heart rate after that day's temperature and dew point are accounted for. Better in late summer and worse in winter is the signature of heat acclimatisation: the same conditions cost less once you are used to them.", height: 250, xf: (x) => String(x), vf: (v) => pct(v) }
      : { title: "Month of the year, at a 6 am start", sub: "Speed at the same heart rate against your yearly average. Blue is better than average, red worse.", height: 250, xf: (x) => String(x), vf: (v) => pct(v) }, o);
  }
  {
    const hours = Object.keys(C.hour.jan).map(Number).sort((a, b) => a - b);
    const o = baseOption(t, { x: "value", legend: ["January", "July"], xFmt: (v) => `${v}:00`, yFmt: (v) => `${v}%`, tip: tip((v) => pct(v), (x) => `${x}:00 start`) });
    o._xLabel = "Start hour";
    o.xAxis.min = 5; o.xAxis.max = 19; o.xAxis.interval = 2;
    o.series = [line("January", hours.map((hh) => [hh, +C.hour.jan[String(hh)].toFixed(2)]), t.s[0]), line("July", hours.map((hh) => [hh, +C.hour.jul[String(hh)].toFixed(2)]), t.s[1])];
    chartCard(g, { title: "Start time", sub: W ? "Speed at the same heart rate against a 6 am start, beyond the measured weather (sun on the road, and your body clock)." : "Speed at the same heart rate against a 6 am start.", height: 250, xf: (x) => `${x}:00`, vf: (v) => pct(v), note: `Most of your runs start between 5 and 9 am, so the afternoon end of this line rests on few runs.` }, o);
  }

  // ---------- durability, form, illness ----------
  root.append(h("h2", null, "Durability, form and illness"));
  g = h("div", { class: "grid g2" }); root.append(g);
  const Du = A.durability;
  intervalCard(g, { title: "Fade on runs over 75 minutes, by long runs in the previous six weeks", sub: `Fade is how much pace per heartbeat drops from the first half to the second (${Du.n} long runs). A long run is ${num(km2u(15.5))} ${U} or more.`, rows: Du.by_long_runs, fmt: (v) => `${v.toFixed(1)}%` });
  intervalCard(g, { title: `Fade on runs over 75 minutes, by weekly distance beforehand (${U})`, rows: Du.by_volume.map((r) => ({ ...r, label: kmRange(r.label) })), fmt: (v) => `${v.toFixed(1)}%` });
  {
    const Fm = A.form, names = { cadence: ["Cadence", "spm", 0], gct: ["Ground contact time", "ms", 0], vo: ["Vertical oscillation", "mm", 0], vr: ["Vertical ratio", "%", 1] };
    const c = card(g, { title: "Running form since May 2024", sub: `${Fm.n} outdoor runs. Trend is the change per year at the same speed; the last column is how each measure moves with run quality.`, note: "Nothing is drifting. On your better days ground contact and vertical ratio are slightly lower at the same speed, which is what you would expect from fresher legs rather than something to train directly." });
    c.el.append(simpleTable(["Measure", "Average", "Trend per year", "Link to good days (r)"], Object.entries(names).map(([k, [nm, u, dgt]]) => ({ cells: [nm, `${num(Fm[k].mean, dgt)} ${u}`, `${Fm[k].trend_per_year > 0 ? "+" : ""}${num(Fm[k].trend_per_year, 2)}`, num(Fm[k].good_day_corr, 2)] }))));
    c.finish();
  }
  {
    const I = A.illness;
    const c = card(g, { title: "Illness-like episodes", sub: "Stretches of three or more days with resting heart rate at least 5 bpm above your four-week baseline." });
    c.el.append(simpleTable(["", ""], [
      { cells: ["Episodes found", I.episodes] }, { cells: ["Per year", num(I.per_year, 1)] },
      { cells: ["Load ratio the day before an episode", num(I.load_ratio_before, 2)] }, { cells: ["Your typical load ratio", num(I.load_ratio_typical, 2)] },
      { cells: ["Episodes that followed a load spike (ratio above 1.3)", `${num(I.share_after_spike * 100)}%`] }, { cells: ["Days in general that follow a spike", `${num(I.share_spike_typical * 100)}%`] }]));
    c.finish();
  }

  // ---------- methods ----------
  root.append(h("h2", null, "How far to trust this"));
  root.append(h("div", { class: "card" }, h("ul", { class: "plain" },
    h("li", null, "This is one person's observational history, not an experiment. The response model rests on a few dozen four-week blocks; intervals are wide and stated."),
    h("li", null, `The old watch recorded a sample about every 7 seconds from a wrist sensor, the new one every second, later with a chest strap. The step between them (${num(F.sensor.watch_pct, 1)}% and ${num(F.sensor.strap_pct, 1)}%) is estimated from the days they changed, which assumes your fitness did not jump on those days. Both versions of the curve are drawn so you can see how much rides on that.`),
    h("li", null, A.conditions.weather ? "Weather comes from a reanalysis grid about 10 km across, not a sensor on you: shade, sun on the road and wind are not in it. Runs away from your regular places are not weather-adjusted." : "Heat is not measured. If you do something on the same calendar schedule every year, the model would read it as weather."),
    h("li", null, "Intensity is the weak spot: you have done too little hard or fast running for the data to say what it does for you. That is a gap in the evidence, not evidence that it does nothing."),
    h("li", null, "Training load, VDOT and the recovery signal elsewhere in the dashboard are computed here from published formulas. Garmin's VO2 max, performance condition, Body Battery and your RPE ratings are read from fields the watch writes into each file."),
    h("li", null, "Nothing here is medical advice."))));
}

function featureName(key) {
  return ({ sleep_next: "hours slept that night", hrv_z_prev: "the previous night's HRV", bedtime_next_dev: "bedtime vs usual", steps: "steps", sleep_prev: "sleep the night before", hard_min: "hard minutes", tsb: "training form", mod_min: "moderate minutes", load: "training load", dow: "day of week", km: "distance", longest_km: "longest run", atl: "recent load" })[key] || key;
}

function planner(root, A, t) {
  const R = A.response, M = R.planner, c = card(root, { title: "Your routine", sub: "Distance per week, minutes a week at moderate effort and at hard effort. It starts at your last eight weeks.",
    note: "If your starting routine shows a small drift, that is the gap between where you are today and the level this routine has supported in the past. A gap under about 2.5% is inside the model's error for a single block." });
  const toKm = (x) => x * (state.km ? 1 : KM_PER_MILE), U = du();
  const vals = { dist: +(R.current.km / (state.km ? 1 : KM_PER_MILE)).toFixed(0), mod: Math.round(R.current.mod_h * 60), hard: Math.round(R.current.hard_h * 60) };
  const field = (key, label, max, step) => {
    const input = h("input", { type: "number", min: 0, max, step, value: vals[key], id: `plan-${key}`, class: "num" });
    input.addEventListener("input", () => { vals[key] = Math.max(0, Math.min(max, Number(input.value) || 0)); draw(); });
    return h("label", { class: "field", for: `plan-${key}` }, h("span", null, label), input);
  };
  const out = h("div", { class: "grid kpis", style: "margin-top:12px" }), chartBox = h("div");
  c.el.append(h("div", { class: "fields" }, field("dist", `Distance (${U} a week)`, 200, 1), field("mod", "Moderate minutes a week", 600, 5), field("hard", "Hard minutes a week", 300, 5)), out, chartBox);
  c.finish();
  let chart = null;
  function draw() {
    const x = { km: toKm(vals.dist), mod_h: vals.mod / 60, hard_h: vals.hard / 60 };
    let eq = M.intercept;
    M.cols.forEach((col, j) => { eq += M.eq_per_unit[j] * (x[col] - M.mu[j]); });
    const toV = (f) => Math.exp(f / 100 + M.step_total), at = (weeks) => eq + (M.f_now - eq) * Math.pow(1 - M.kappa, (weeks * 7) / M.block_days);
    out.replaceChildren();
    const delta = (f) => `${((toV(f) / toV(M.f_now) - 1) * 100 > 0 ? "+" : "")}${((toV(f) / toV(M.f_now) - 1) * 100).toFixed(1)}% vs today`;
    tile(out, { label: "Today", value: fmtPace(toV(M.f_now)), unit: `/${U}`, sub: `pace at ${A.fitness.ref_hr} bpm` });
    tile(out, { label: "After 8 weeks", value: fmtPace(toV(at(8))), unit: `/${U}`, sub: delta(at(8)) });
    tile(out, { label: "After 16 weeks", value: fmtPace(toV(at(16))), unit: `/${U}`, sub: delta(at(16)) });
    tile(out, { label: "Where it settles", value: fmtPace(toV(eq)), unit: `/${U}`, sub: delta(eq) });
    const weeks = Array.from({ length: 27 }, (_, i) => i);
    const o = baseOption(t, { x: "value", yInverse: true, yFmt: (v) => fmtDur(v), xFmt: (v) => `wk ${v}`, tip: tip((v) => `${fmtDur(v)} /${U}`, (xx) => `Week ${xx}`) });
    o.series = [line("Projected pace", weeks.map((w) => [w, +paceSecs(toV(at(w))).toFixed(1)]), t.s[0])];
    o.xAxis.min = 0; o.xAxis.max = 26;
    if (chart) { chart.setOption(o, true); return; }
    const div = h("div", { class: "chart", style: "height:220px", role: "img", "aria-label": "Projected pace over the next 26 weeks" });
    chartBox.append(div);
    chart = track(echarts.init(div), div);
    chart.setOption(o);
  }
  draw();
}

// ---------- experiments ----------
async function experimentsSection(box, A, t, data) {
  if (!data) {
    box.append(h("div", { class: "card empty" }, "Loading experiments…"));
    try { data = await (await fetch("/api/experiments")).json(); } catch { data = { experiments: [] }; }
  }
  if (!box.isConnected) return;
  box.replaceChildren();
  const act = async (body) => {
    try { await experimentsSection(box, A, t, await postJSON("/api/experiments", body)); }
    catch (e) { alert(e.message); }
  };
  data.experiments.forEach((e) => experimentCard(box, e, t, act));
  experimentForm(box, act, data.experiments.length === 0);
}

function experimentCard(box, e, t, act) {
  const r = e.result, U = du(), P = (v) => (v ? `${fmtPace(v)} /${U}` : "–"), paceS = (v) => Math.round(paceSecs(v));
  const pct = (v, d = 1) => `${v > 0 ? "+" : ""}${Number(v).toFixed(d)}%`;
  const stop = r ? r.stop : e.start;
  const c = card(box, { title: e.name, sub: [e.change, `${fmtDate(e.start)} to ${fmtDate(stop)} (${e.weeks} weeks${e.ended ? ", ended early" : ""})`].filter(Boolean).join(" · ") });
  c.el.classList.add("exp");
  if (r && !r.finished && !e.ended) c.tools.append(h("button", { class: "link", type: "button", onclick: () => { if (confirm(`End "${e.name}" today?`)) act({ action: "end", id: e.id }); } }, "End now"));
  c.tools.append(h("button", { class: "link", type: "button", onclick: () => { if (confirm(`Delete "${e.name}"? This cannot be undone.`)) act({ action: "delete", id: e.id }); } }, "Delete"));
  if (!r) { c.el.append(h("p", { class: "note" }, "Needs the analysis. It runs after every sync.")); c.finish(); return; }
  if (r.status === "final" || r.status === "running") {
    c.el.append(h("p", { class: `verdict ${r.verdict}` }, `${r.status === "final" ? "Result" : "So far"}: ${r.verdict_label}.`),
      h("p", { class: "note", style: "margin-top:2px" }, `Over ${r.status === "final" ? "the last four weeks" : r.days_elapsed >= 28 ? "the last four weeks" : "the runs so far"} (${r.n_judged} runs) you were ${pct(r.diff_pct)} against the forecast. ` +
        `The margin is ±${num(r.unc_pct, 1)}%: ±${num(r.model_err_pct, 1)}% for the model's usual four-week error and ±${num(r.se_runs_pct, 1)}% for run-to-run noise. Past twice the margin counts as clear.`));
    const k = h("div", { class: "grid kpis", style: "margin-top:10px" }); c.el.append(k);
    tile(k, { label: "Measured, last 4 weeks", value: fmtPace(r.measured_now_v), unit: `/${U}`, sub: `pace at ${ANALYSIS.fitness.ref_hr} bpm` });
    tile(k, { label: "Forecast from your distance", value: fmtPace(r.forecast_now_v), unit: `/${U}`, sub: `started at ${P(r.baseline_v)}` });
    tile(k, { label: "Difference", value: pct(r.diff_pct), sub: `margin ±${num(r.unc_pct, 1)}%` });
    tile(k, { label: "Progress", value: `${Math.min(r.days_elapsed, r.days_planned)}`, unit: `of ${r.days_planned} days`, sub: r.finished ? "finished" : `analysis from ${fmtDate(r.analysis_date)}` });
  }
  if (r.message) c.el.append(h("p", { class: "note" }, r.message));
  if (r.before && r.during) {
    const km2u = (km) => km / (state.km ? 1 : KM_PER_MILE);
    const row = (label, a, b, f) => ({ cells: [label, f(a), f(b)] });
    c.el.append(simpleTable(["Per week", "8 weeks before", "During"], [
      row("Distance", r.before.km, r.during.km, (v) => `${num(km2u(v), 1)} ${U}`),
      row("Moderate effort", r.before.mod_h, r.during.mod_h, (v) => `${num(v * 60)} min`),
      row("Hard effort", r.before.hard_h, r.during.hard_h, (v) => `${num(v * 60)} min`),
      row(`Faster than ${fmtPace(3.7)} /${U}`, r.before.vfast_min, r.during.vfast_min, (v) => `${num(v, 1)} min`),
    ]));
  }
  if (r.forecast && r.forecast.length > 1) {
    const shift = (iso, n) => { const x = new Date(iso + "T12:00:00"); x.setDate(x.getDate() - n); return x.toISOString().slice(0, 10); };
    const runs = r.runs || [];
    const avg = runs.map(([d]) => { const lo = shift(d, 13); const w = runs.filter((x) => x[0] >= lo && x[0] <= d).map((x) => x[1]); return [d, paceS(mean(w))]; });
    const names = ["Single run", "Measured, 14-day average", "Forecast from your distance"];
    const o = baseOption(t, { legend: names, yInverse: true, yFmt: (v) => fmtDur(v), tip: tip((v) => `${fmtDur(v)} /${U}`) });
    o.series = [dots(names[0], runs.map(([d, v, id]) => [d, paceS(v), id]), t.de, { symbolSize: 5, itemStyle: { color: t.de } }),
      line(names[1], avg, t.s[0]), line(names[2], r.forecast.map(([d, v]) => [d, paceS(v)]), t.s[1], { lineStyle: { width: 2, color: t.s[1], type: "dashed" } })];
    const div = h("div", { class: "chart", style: "height:260px", role: "img", "aria-label": `${e.name}: measured fitness against forecast` });
    c.el.append(div);
    const chart = track(echarts.init(div), div);
    chart.setOption(o);
    chart.on("click", (p) => { if (p.seriesIndex === 0 && p.data) openRun(p.data[2]); });
  }
  c.finish();
}

function experimentForm(box, act, open) {
  const U = du();
  const wrap = h("div", { class: "exp" }); box.append(wrap);
  if (!open) { wrap.append(h("button", { class: "btn", type: "button", onclick: () => { wrap.remove(); experimentForm(box, act, true); } }, "Start another experiment")); return; }
  const vals = { name: "One faster session a week", change: `Hold weekly distance steady and add one faster session, e.g. 5 x 1 km at about ${fmtPace(3.75)} /${U} with 2 minutes easy between.`, start: DATA.meta.today, weeks: 10 };
  const inp = (key, attrs) => { const el = h(attrs.tag || "input", { id: `ex-${key}`, ...attrs, tag: null }); el.value = vals[key]; el.addEventListener("input", () => { vals[key] = el.value; }); return el; };
  const err = h("p", { class: "note", role: "alert" });
  const c = card(wrap, { title: "Start an experiment", sub: "Pick one change and keep everything else as steady as you can, especially distance. Your starting point is set from runs in the four weeks before the start date." });
  c.el.append(h("div", { class: "fields", style: "display:grid" },
    h("label", { class: "field", for: "ex-name" }, h("span", null, "Name"), inp("name", { class: "text", maxlength: 80 })),
    h("label", { class: "field", for: "ex-change" }, h("span", null, "What you are changing"), inp("change", { tag: "textarea", class: "text", rows: 2, maxlength: 400 })),
    h("div", { class: "fields", style: "margin-top:0" },
      h("label", { class: "field", for: "ex-start" }, h("span", null, "Start date"), inp("start", { type: "date", class: "text", style: "width:auto" })),
      h("label", { class: "field", for: "ex-weeks" }, h("span", null, "Length (weeks)"), inp("weeks", { type: "number", class: "num", min: 4, max: 26, step: 1 })))),
  h("div", { class: "row-btns", style: "margin-top:12px" },
    h("button", { class: "btn primary", type: "button", onclick: () => { err.textContent = ""; act({ action: "create", name: vals.name, change: vals.change, start: vals.start, weeks: Number(vals.weeks) }); } }, "Start experiment")), err);
  c.finish();
}
