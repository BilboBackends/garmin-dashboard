/* Strength tab: weight-training log, lift progress, and how lifting and running affect each other. */
"use strict";

const KG_PER_LB = 0.45359237;
const wu = () => (state.km ? "kg" : "lb");
const toW = (kg) => (kg == null ? null : state.km ? kg : kg / KG_PER_LB);
/** Weight for display: nearest 0.5 lb or 0.25 kg, without trailing zeros. */
const fmtW = (kg) => { if (kg == null) return "–"; const v = toW(kg), step = state.km ? 0.25 : 0.5; return String(+(Math.round(v / step) * step).toFixed(2)); };
// Per-exercise units: each lift can be shown and typed in its own unit (cable machines in kg, say).
const toU = (kg, u) => (kg == null ? null : u === "kg" ? kg : kg / KG_PER_LB);
const fromU = (x, u) => (x === "" || x == null || isNaN(Number(x)) ? null : u === "kg" ? Number(x) : Number(x) * KG_PER_LB);
const fmtU = (kg, u) => { if (kg == null) return "–"; const step = u === "kg" ? 0.25 : 0.5; return String(+(Math.round(toU(kg, u) / step) * step).toFixed(2)); };
const REGION_NAMES = { lower: "Legs (squat, deadlift)", push: "Push (bench)", pull: "Pull (pulldown)", core: "Core", other: "Other" };
const WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
const weekdayOf = (iso) => (new Date(iso + "T12:00:00").getDay() + 6) % 7;   // Monday = 0

async function viewStrength(root) {
  root.append(h("div", { class: "card empty" }, "Loading workouts…"));
  let S;
  try { S = await (await fetch("/api/strength")).json(); } catch { S = { error: "Could not reach the local server." }; }
  if (state.tab !== "strength" || !root.isConnected) return;
  root.replaceChildren();
  if (S.error) { root.append(h("div", { class: "card empty" }, S.error)); return; }
  drawStrength(root, S, theme());
}

function drawStrength(root, S, t) {
  const today = DATA.meta.today, U = wu();
  const formBox = h("div");
  const openForm = (w) => { formBox.replaceChildren(); workoutForm(formBox, S, w); formBox.scrollIntoView({ behavior: "smooth", block: "start" }); };
  root.append(h("div", { class: "detail-head" }, h("h2", null, "Strength training"),
    h("div", { class: "row-btns" },
      h("button", { class: "btn primary", type: "button", onclick: () => openForm(null) }, "Log a workout"),
      S.n_workouts ? h("a", { class: "btn", href: "/api/strength.csv", download: "" }, "Export CSV") : null)));
  root.append(formBox);
  const phoneBox = h("div", { class: "phonebox" });
  root.append(phoneBox);
  phoneCard(phoneBox);
  const dayBox = h("div", { class: "grid g2", style: "margin-bottom:14px" });
  root.append(dayBox);
  dailyLogCard(dayBox, S);
  bodyWeightCard(dayBox, S, t);

  const loggedToday = S.workouts.some((w) => w.date === today);
  const planned = S.planned_days.includes(weekdayOf(today));
  if (!S.n_workouts) {
    root.append(h("p", { class: "lede" }, "Log each session after you train. The form starts from your routine for that day (deadlift on Tuesdays, squat on Thursdays and Saturdays, plus bench, lat pulldown and ab crunches) and fills in the sets from last time, so a normal session is a few edits."));
    workoutForm(formBox, S, null);
    root.append(h("div", { class: "card", style: "margin-top:14px" }, h("h3", null, "What appears here as you log"), h("ul", { class: "plain" },
      h("li", null, "Estimated one-rep max for each lift over time, personal records, weekly volume and how many of your three weekly sessions you hit."),
      h("li", null, "How you run the day after a squat or deadlift session compared with other days, using the weather-adjusted run quality from the Analysis tab."),
      h("li", null, "Whether lifting shows up in your overnight HRV and resting heart rate, and whether your lifts suffer after big running days."),
      h("li", null, "The comparisons need about six sessions in each group before they show a result, so expect the first ones in three to four weeks."))));
    return;
  }
  if (planned && !loggedToday) {
    root.append(h("div", { class: "card insight", style: "margin-bottom:14px" }, h("div", { class: "badge info", "aria-hidden": "true" }, "i"),
      h("div", { style: "flex:1" }, h("div", { class: "title" }, `${WEEKDAYS[weekdayOf(today)]} is a lifting day`), h("div", { class: "detail" }, "Nothing logged for today yet.")),
      h("button", { class: "btn", type: "button", onclick: () => openForm(null) }, "Log today's workout")));
  }

  // ---------- headline ----------
  const C = S.consistency, k = h("div", { class: "grid kpis" }); root.append(k);
  tile(k, { label: "This week", value: `${C.this_week} / 3`, unit: "sessions", sub: "Tuesday, Thursday, Saturday" });
  tile(k, { label: "Last 4 weeks", value: String(C.last4_sessions), unit: `of ${C.last4_weeks * 3 || 12}`, sub: C.full_weeks ? `${C.weeks_with_3} of ${C.full_weeks} full weeks with all three` : "first full week in progress" });
  S.lifts.filter((l) => l.region !== "core").slice(0, 4).forEach((l) => {
    const cur = l.current_kg ?? l.best_kg, ch = l.current_kg && l.eight_weeks_ago_kg ? (l.current_kg / l.eight_weeks_ago_kg - 1) * 100 : null;
    tile(k, { label: `${l.name}, estimated 1RM`, value: fmtW(cur), unit: U, delta: ch == null ? null : `${Math.abs(ch).toFixed(1)}% in 8 weeks`, dir: ch == null || Math.abs(ch) < 0.5 ? null : ch > 0 ? "up" : "down", goodDir: "up", sub: ch == null ? (l.current_kg ? `best ${fmtW(l.best_kg)} ${U}` : `last done ${fmtDate(l.last_date)}`) : null });
  });

  // ---------- progress ----------
  root.append(h("h2", null, "Progress"));
  let g = h("div", { class: "grid g2" }); root.append(g);
  {
    const names = Object.keys(S.series).filter((n) => S.series[n].some((p) => p[1]));
    const colors = [t.s[0], t.s[1], t.s[2], t.s[3], css("--s5")];
    const o = baseOption(t, { legend: names, tip: tip((v) => `${fmtW(v * (state.km ? 1 : KG_PER_LB))} ${U}`) });
    o.series = names.map((n, i) => line(n, S.series[n].filter((p) => p[1]).map((p) => [p[0], +toW(p[1]).toFixed(1)]), colors[i % colors.length], { showSymbol: true, symbolSize: 6 }));
    chartCard(g, { title: `Estimated one-rep max (${U})`, sub: "Best set of each session, converted with the Epley formula (weight × (1 + reps ÷ 30)) on sets of 1-12 reps. It lets sets of different reps be compared.", height: 280, vf: (v) => `${num(v, 1)} ${U}` }, o);
  }
  {
    const regs = ["lower", "push", "pull", "core", "other"].filter((r) => S.weeks.some((w) => w.by_region[r]));
    const colors = { lower: t.s[0], push: t.s[1], pull: t.s[2], core: t.s[3], other: css("--s5") };
    const W = S.weeks.filter((w) => w.week >= isoMonday(S.workouts[S.workouts.length - 1].date));
    const o = baseOption(t, { legend: regs.map((r) => REGION_NAMES[r]), zero: true, tip: tip((v) => `${Math.round(v).toLocaleString()} ${U}`, (x) => `Week of ${fmtDate(x)}`) });
    o.series = regs.map((r) => stackBar(REGION_NAMES[r], W.map((w) => [w.week, Math.round(toW(w.by_region[r] || 0))]), colors[r], t));
    chartCard(g, { title: `Weekly volume (${U} lifted: weight × reps)`, sub: "Split by body region. Leg volume is the part most likely to interact with your running.", height: 280, xf: (x) => `Week of ${fmtDate(x)}`, vf: (v) => Math.round(v).toLocaleString() }, o);
  }

  // ---------- lifting and running ----------
  const I = S.interplay;
  root.append(h("h2", null, "Lifting and running"),
    h("p", { class: "lede" }, `Comparisons from ${fmtDate(I.since)}, when your log starts. Each group needs at least ${I.min_group} observations before it shows a result; until then the card shows how many it has. These are patterns in your own data, not proof of cause. Nights you tick as a night out, and the day after, are left out of the lifting groups and shown as their own group, so a late night after Saturday's lifting is not blamed on the lifting.${I.nights_out ? "" : " No nights out are tagged yet."}`));
  g = h("div", { class: "grid g2" }); root.append(g);
  const pctF = (v) => `${v > 0 ? "+" : ""}${v.toFixed(1)}%`;
  interplayCard(g, "Your run the day after lifting", "Run quality is how much faster (+) or slower than your fitness curve you ran at the same heart rate, after the weather. From the Analysis tab, so it updates after each sync.", I.run_after, pctF, "Run quality, % against your fitness curve.");
  if (I.hrv) interplayCard(g, "Overnight HRV after lifting", "Difference from your own 28-day average, the night after the session.", I.hrv, (v) => `${v > 0 ? "+" : ""}${v.toFixed(1)} ms`, "HRV against your 28-day average (ms). Lower than usual suggests more strain.");
  if (I.rhr) interplayCard(g, "Resting heart rate the morning after", "Difference from your own 28-day average.", I.rhr, (v) => `${v > 0 ? "+" : ""}${v.toFixed(1)} bpm`, "Resting HR against your 28-day average (bpm). Higher than usual suggests more strain.");
  interplayCard(g, "Your lifts after big running days", "Each lift's best set against the median of its previous five sessions, grouped by how far you ran that day and the day before.", I.lift_after_running, pctF, "Estimated 1RM, % against that lift's recent sessions.");

  // ---------- history ----------
  root.append(h("h2", null, "Workouts"));
  g = h("div", { class: "grid g2" }); root.append(g);
  {
    const c = card(g, { title: "Recent workouts", sub: "Click a row to edit or delete it." });
    const desc = (w) => w.summary.map((e) => `${e.name} ${e.sets}×${Math.round(e.reps / e.sets)}${e.top_kg ? ` @ ${fmtW(e.top_kg)}` : ""}`).join(", ");
    c.el.append(simpleTable(["Date", `Exercises (sets × reps @ top weight, ${U})`, `Volume (${U})`, "Effort"],
      S.workouts.slice(0, 40).map((w) => ({ onclick: () => openForm(w), cells: [fmtDate(w.date), desc(w), Math.round(toW(w.tonnage_kg)).toLocaleString(), w.rpe ? `${num(w.rpe, 0)}/10` : null] })), { left: 2, maxHeight: 420 }));
    c.finish();
  }
  {
    const c = card(g, { title: "Personal records", sub: "Sessions that beat a lift's previous best estimated 1RM." });
    if (!S.prs.length) c.el.append(h("div", { class: "empty" }, "None yet: records start from your second session of each lift."));
    else c.el.append(simpleTable(["Date", "Lift", `Best set (${U})`, `Estimated 1RM (${U})`, "Previous best"],
      S.prs.map((p) => ({ cells: [fmtDate(p.date), p.exercise, `${fmtW(p.top_kg)} × ${p.top_reps}`, fmtW(p.e1rm_kg), fmtW(p.previous_kg)] })), { left: 2 }));
    c.finish();
  }
  root.append(h("p", { class: "note" }, "Your workouts are kept in strength.json in the data folder (%LOCALAPPDATA%\\GarminDash), which is not backed up by OneDrive. Unlike your Garmin data they cannot be downloaded again, so use Export CSV now and then for a backup."));
}

/** A comparison card that shows results once enough data exists, and progress until then. */
function interplayCard(parent, title, sub, rows, fmt, axisLabel) {
  if (!rows) return;
  const ready = rows.filter((r) => r.mean != null);
  if (ready.length >= 2) {
    const waiting = rows.filter((r) => r.mean == null);
    intervalCard(parent, { title, sub, rows: ready, fmt, axisLabel: axisLabel + (waiting.length ? ` Still collecting: ${waiting.map((r) => `${r.label.toLowerCase()} (${r.n} of ${STRENGTH_MIN})`).join(", ")}.` : ""), free: false });
    return;
  }
  const c = card(parent, { title, sub });
  c.el.append(h("p", { class: "note", style: "margin-top:0" }, "Collecting data. A result appears once at least two groups have enough observations."));
  c.el.append(simpleTable(["Group", "Collected"], rows.map((r) => ({ cells: [r.label, `${Math.min(r.n, STRENGTH_MIN)} of ${STRENGTH_MIN}`] }))));
  c.finish();
}
const STRENGTH_MIN = 6;

// ---------- workout form ----------
function workoutForm(box, S, existing) {
  const U = wu(), today = DATA.meta.today;
  const unitOf = (e) => e.unit || S.lift_units[e.name] || U;
  const fromTemplate = (iso) => S.templates[weekdayOf(iso)].map((e) => { const u = unitOf(e); return { name: e.name, unit: u, sets: e.sets.map((s) => ({ w: s.weight_kg == null ? "" : fmtU(s.weight_kg, u), reps: s.reps ?? "" })) }; });
  const m = existing
    ? { id: existing.id, date: existing.date, rpe: existing.rpe ?? "", duration: existing.duration_min ?? "", notes: existing.notes || "",
        exercises: existing.exercises.map((e) => { const u = unitOf(e); return { name: e.name, unit: u, sets: e.sets.map((s) => ({ w: fmtU(s.weight_kg, u), reps: s.reps })) }; }) }
    : { date: today, rpe: "", duration: "", notes: "", exercises: fromTemplate(today) };
  let dirty = false;
  const err = h("p", { class: "note", role: "alert" });
  const listId = "known-exercises";
  const c = card(box, { title: existing ? `Edit workout, ${fmtDate(existing.date)}` : "Log a workout",
    sub: (existing ? "Change anything and save, or delete the workout." : `Starts from your usual ${WEEKDAYS[weekdayOf(m.date)]} routine with last session's weights. Edit what changed; empty rows are ignored.`) + ` Each exercise is typed in the unit its machine shows; everything else on this page is in ${U}.` });
  c.el.classList.add("wform");
  const body = h("div"); c.el.append(body);

  const numIn = (obj, key, attrs) => { const el = h("input", { class: "num sm", type: "number", inputmode: "decimal", ...attrs }); el.value = obj[key]; el.addEventListener("input", () => { obj[key] = el.value; dirty = true; }); return el; };
  function draw() {
    body.replaceChildren();
    const dateIn = h("input", { type: "date", class: "text", style: "width:auto", id: "wf-date", max: today });
    dateIn.value = m.date;
    dateIn.addEventListener("change", () => {
      m.date = dateIn.value || today;
      if (!existing && !dirty) { m.exercises = fromTemplate(m.date); draw(); }
    });
    body.append(h("div", { class: "fields" },
      h("label", { class: "field", for: "wf-date" }, h("span", null, "Date"), dateIn),
      h("label", { class: "field" }, h("span", null, "Duration (min)"), numIn(m, "duration", { min: 1, max: 600, step: 5 })),
      h("label", { class: "field" }, h("span", null, "Session effort (1-10)"), numIn(m, "rpe", { min: 1, max: 10, step: 1 }))));
    body.append(h("datalist", { id: listId }, S.known_exercises.map((n) => h("option", { value: n }))));
    m.exercises.forEach((ex, ei) => {
      const nameIn = h("input", { class: "text ex-name", list: listId, "aria-label": "Exercise name", maxlength: 60 });
      nameIn.value = ex.name;
      nameIn.addEventListener("input", () => { ex.name = nameIn.value; dirty = true; });
      // Switching unit keeps the numbers: it says what the machine's numbers mean.
      const unitSel = h("select", { class: "text", style: "width:auto", "aria-label": `${ex.name || "Exercise"} weight unit` },
        ["lb", "kg"].map((u) => h("option", { value: u }, u)));
      unitSel.value = ex.unit;
      unitSel.addEventListener("change", () => { ex.unit = unitSel.value; dirty = true; draw(); });
      const rows = ex.sets.map((s, si) => h("tr", null,
        h("td", { class: "l" }, `Set ${si + 1}`),
        h("td", null, numIn(s, "w", { min: 0, max: 2000, step: ex.unit === "kg" ? 0.25 : 0.5, "aria-label": `${ex.name} set ${si + 1} weight (${ex.unit})` })),
        h("td", null, numIn(s, "reps", { min: 0, max: 100, step: 1, "aria-label": `${ex.name} set ${si + 1} reps` })),
        h("td", null, h("button", { class: "link", type: "button", "aria-label": `Remove set ${si + 1}`, onclick: () => { ex.sets.splice(si, 1); dirty = true; draw(); } }, "Remove"))));
      body.append(h("div", { class: "ex-block" },
        h("div", { class: "row-btns" }, nameIn, unitSel, h("button", { class: "link", type: "button", onclick: () => { m.exercises.splice(ei, 1); dirty = true; draw(); } }, "Remove exercise")),
        h("table", { class: "sets" }, h("thead", null, h("tr", null, h("th", { class: "l" }, ""), h("th", null, `Weight (${ex.unit})`), h("th", null, "Reps"), h("th", null, ""))), h("tbody", null, rows)),
        h("button", { class: "link", type: "button", onclick: () => { const last = ex.sets[ex.sets.length - 1]; ex.sets.push(last ? { ...last } : { w: "", reps: "" }); dirty = true; draw(); } }, "+ Add set")));
    });
    const notes = h("textarea", { class: "text", rows: 2, maxlength: 500, id: "wf-notes", placeholder: "Anything worth remembering: felt heavy, new grip, skipped a set…" });
    notes.value = m.notes;
    notes.addEventListener("input", () => { m.notes = notes.value; });
    body.append(h("div", { class: "row-btns", style: "margin-top:10px" },
      h("button", { class: "btn", type: "button", onclick: () => { m.exercises.push({ name: "", unit: U, sets: [{ w: "", reps: "" }, { w: "", reps: "" }, { w: "", reps: "" }] }); dirty = true; draw(); } }, "+ Add exercise")),
    h("label", { class: "field", for: "wf-notes", style: "margin-top:10px" }, h("span", null, "Notes"), notes));
  }
  draw();
  c.el.append(h("div", { class: "row-btns", style: "margin-top:12px" },
    h("button", { class: "btn primary", type: "button", onclick: async () => {
      err.textContent = "";
      const workout = { id: m.id, date: m.date, rpe: m.rpe, duration_min: m.duration, notes: m.notes,
        exercises: m.exercises.map((e) => ({ name: e.name, unit: e.unit, sets: e.sets.map((s) => ({ weight_kg: fromU(s.w, e.unit), reps: s.reps === "" ? null : Number(s.reps) })) })) };
      try { await postJSON("/api/strength", { action: "save", workout }); render(); window.scrollTo(0, 0); }
      catch (e) { err.textContent = e.message; }
    } }, existing ? "Save changes" : "Save workout"),
    h("button", { class: "btn", type: "button", onclick: () => box.replaceChildren() }, "Cancel"),
    existing ? h("button", { class: "btn", type: "button", style: "margin-left:auto", onclick: async () => {
      if (!confirm(`Delete the workout on ${fmtDate(existing.date)}?`)) return;
      try { await postJSON("/api/strength", { action: "delete", id: existing.id }); render(); } catch (e) { err.textContent = e.message; }
    } }, "Delete workout") : null), err);
  c.finish();
}

// ---------- phone app pairing ----------
async function phoneCard(box, info) {
  if (!info) { try { info = await (await fetch("/api/phone")).json(); } catch { return; } }
  if (!box.isConnected) return;
  box.replaceChildren();
  const ago = (ts) => { if (!ts) return "never"; const m = Math.round((Date.now() / 1000 - ts) / 60); return m < 2 ? "just now" : m < 120 ? `${m} min ago` : m < 2880 ? `${Math.round(m / 60)} h ago` : `${Math.round(m / 1440)} days ago`; };
  const act = async (body) => { try { phoneCard(box, await postJSON("/api/phone", body)); } catch (e) { alert(e.message); } };
  const c = card(box, { title: "Phone app", sub: info.devices.length ? "Workouts logged in Lift Log on your phone arrive here automatically over your home Wi-Fi." : "Log workouts on your phone with the Lift Log app; they sync here over your home Wi-Fi." });
  if (!info.running) c.el.append(h("p", { class: "note", role: "alert" }, `Phone sync is not running: ${info.error || "restart the dashboard"}.`));
  else if (info.error) c.el.append(h("p", { class: "note" }, info.error));
  if (info.devices.length) {
    c.el.append(simpleTable(["Paired phone", "Last synced", ""], info.devices.map((d) => ({ cells: [d.name, ago(d.last_seen),
      h("button", { class: "link", type: "button", onclick: () => { if (confirm(`Remove ${d.name}? It will stop syncing until paired again.`)) act({ action: "remove", id: d.id }); } }, "Remove")] })), { left: 1 }));
  }
  if (info.code) {
    const mins = Math.max(1, Math.round(info.code.expires_in / 60));
    c.el.append(h("div", { class: "paircode" },
      h("div", null, h("span", { class: "muted" }, "Pairing code"), h("b", null, info.code.code)),
      h("p", null, `In Lift Log, open Settings and enter this code while the phone is on the same Wi-Fi. It works once and expires in about ${mins} minute${mins > 1 ? "s" : ""}.`),
      info.addresses.length ? h("p", { class: "note" }, `If the app cannot find this PC by itself, type ${info.addresses.map((a) => `${a}`).join(" or ")} as the PC address.`) : null));
    // refresh every few seconds while the code is live, so the new phone appears as soon as it pairs
    setTimeout(async () => {
      if (!box.isConnected) return;
      try { phoneCard(box, await (await fetch("/api/phone")).json()); } catch { /* picked up on the next render */ }
    }, 3000);
  } else {
    c.el.append(h("div", { class: "row-btns", style: "margin-top:8px" },
      h("button", { class: info.devices.length ? "btn" : "btn primary", type: "button", disabled: !info.running, onclick: () => act({ action: "code" }) }, info.devices.length ? "Pair another phone" : "Pair a phone")));
  }
  c.finish();
}

// ---------- daily log: nights out and body weight ----------
const BW_STEP = () => (state.km ? 0.1 : 0.2);
const fmtBW = (kg) => (kg == null ? "" : String(+toW(kg).toFixed(1)));

function dailyLogCard(parent, S) {
  const today = DATA.meta.today, U = wu();
  const byDate = Object.fromEntries(S.days.map((d) => [d.date, d]));
  const c = card(parent, { title: "Daily log", sub: "Tick a night out (late, with drinks) on the evening it happened, and log your body weight. Both sync with the phone app." });
  const body = h("div"); c.el.append(body);
  const err = h("p", { class: "note", role: "alert" });
  let day = today;
  function draw() {
    body.replaceChildren();
    const rec = byDate[day] || { night_out: false, weight_kg: null };
    const dateIn = h("input", { type: "date", class: "text", style: "width:auto", id: "dl-date", max: today });
    dateIn.value = day;
    dateIn.addEventListener("change", () => { day = dateIn.value || today; draw(); });
    const wIn = h("input", { class: "num sm", type: "number", inputmode: "decimal", id: "dl-weight", min: 0, max: 700, step: BW_STEP() });
    wIn.value = fmtBW(rec.weight_kg);
    const out = h("input", { type: "checkbox", id: "dl-out" });
    out.checked = !!rec.night_out;
    const save = async () => {
      err.textContent = "";
      const w = wIn.value === "" ? null : (state.km ? Number(wIn.value) : Number(wIn.value) * KG_PER_LB);
      try { await postJSON("/api/strength", { action: "day", day: { date: day, night_out: out.checked, weight_kg: w } }); render(); }
      catch (e) { err.textContent = e.message; }
    };
    body.append(h("div", { class: "fields" },
      h("label", { class: "field", for: "dl-date" }, h("span", null, "Date"), dateIn),
      h("label", { class: "field", for: "dl-weight" }, h("span", null, `Body weight (${U})`), wIn),
      h("label", { class: "field check", for: "dl-out" }, out, h("span", null, "Night out"))),
      h("div", { class: "row-btns", style: "margin-top:10px" }, h("button", { class: "btn primary", type: "button", onclick: save }, "Save"), err));
    const recent = S.days.filter((d) => d.night_out).slice(0, 6);
    body.append(h("p", { class: "note" }, recent.length
      ? `Nights out in the last four weeks: ${S.nights_out_28d}. Latest: ${recent.map((d) => fmtDate(d.date)).join(", ")}.`
      : "No nights out tagged yet."));
  }
  draw();
  c.finish();
}

function bodyWeightCard(parent, S, t) {
  const U = wu(), B = S.body_weight;
  const log = B.log.map(([d, kg]) => [d, +toW(kg).toFixed(1)]);
  // 7-day average of logged weights, to see the trend through daily water swings
  const trend = log.map(([d], i) => {
    const t0 = new Date(d + "T12:00:00") - 7 * 864e5;
    const win = log.filter(([x], j) => j <= i && new Date(x + "T12:00:00") > t0).map(([, v]) => v);
    return [d, +(win.reduce((a, b) => a + b, 0) / win.length).toFixed(1)];
  });
  const since = log.length ? log[0][0] : null;
  const allGarmin = B.garmin.map(([d, kg]) => [d, +toW(kg).toFixed(1)]);
  // older Garmin Connect weigh-ins only when they are close enough to share the chart
  const garmin = since ? allGarmin.filter(([d]) => new Date(since) - new Date(d) < 365 * 864e5) : [];
  const o = baseOption(t, { legend: ["Logged", "7-day average", ...(garmin.length ? ["Garmin Connect"] : [])], tip: tip((v) => `${num(v, 1)} ${U}`) });
  o.series = [dots("Logged", log, t.s[0]), line("7-day average", trend, t.s[0]), ...(garmin.length ? [dots("Garmin Connect", garmin, t.s[2])] : [])];
  if (o.yAxis) o.yAxis.scale = true;
  const latest = log.length ? log[log.length - 1] : null;
  chartCard(parent, { title: `Body weight (${U})`, sub: latest ? `Latest ${num(latest[1], 1)} ${U} on ${fmtDate(latest[0])}. Weigh at the same time each day (morning, after the bathroom) so the numbers compare.` : "Log your weight in the daily log or the phone app.",
    height: 220, vf: (v) => num(v, 1), empty: "No weights logged yet." + (allGarmin.length ? ` Garmin Connect has ${allGarmin.length} older weigh-ins, the last on ${fmtDate(allGarmin[allGarmin.length - 1][0])}.` : "") },
    log.length ? o : null);
}
