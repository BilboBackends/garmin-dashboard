/* Ask tab: questions about your data, answered by Claude Code on your own Claude plan (see gdash/ask.py).
   Unlike the rest of the dashboard, this sends your question and the data Claude reads to Anthropic. */
"use strict";

const ASK = { session: null, msgs: [], busy: false, ctrl: null, info: null };
const ASK_EXAMPLES = [
  "How does this month's mileage compare with the same month last year?",
  "Is my resting heart rate or HRV trending in a worrying direction lately?",
  "Do nights out show up in my HRV, sleep or next-day runs?",
  "What has my running fitness followed most over the years?",
  "How are my lifts progressing, and is lifting affecting my runs?",
  "Am I increasing my mileage too quickly right now?",
];

(function restoreAsk() {
  try {
    const s = JSON.parse(sessionStorage.getItem("ask") || "null");
    if (s && Array.isArray(s.msgs)) { ASK.session = s.session || null; ASK.msgs = s.msgs.map((m) => ({ ...m, pending: false })); }
  } catch { /* storage blocked: start empty */ }
})();
function persistAsk() {
  try { sessionStorage.setItem("ask", JSON.stringify({ session: ASK.session, msgs: ASK.msgs.slice(-40) })); } catch { /* ignore */ }
}

// ---------- a small, safe Markdown renderer (builds DOM nodes; never injects HTML) ----------
function mdInline(text) {
  const out = [];
  const re = /(`[^`\n]+`|\*\*[^*\n]+\*\*|__[^_\n]+__|\*[^*\s][^*\n]*\*|_[^_\s][^_\n]*_)/g;
  let last = 0, m;
  while ((m = re.exec(text))) {
    if (m.index > last) out.push(text.slice(last, m.index));
    const t = m[0];
    if (t[0] === "`") out.push(h("code", null, t.slice(1, -1)));
    else if (t.startsWith("**") || t.startsWith("__")) out.push(h("strong", null, t.slice(2, -2)));
    else out.push(h("em", null, t.slice(1, -1)));
    last = m.index + t.length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}
function md(src) {
  const frag = document.createDocumentFragment();
  const lines = String(src).replace(/\r/g, "").split("\n");
  const isRow = (l) => /^\s*\|.*\|\s*$/.test(l);
  const cells = (l) => l.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
  const li = /^\s*([-*•]|\d+[.)])\s+/;
  // A table needs its |---| line; while an answer streams in, the header row arrives first and is plain text until then.
  const isTable = (k) => isRow(lines[k]) && k + 1 < lines.length && /^\s*\|?\s*:?-{2,}/.test(lines[k + 1]);
  const startsBlock = (k) => /^\s*(```|#{1,4}\s)/.test(lines[k]) || li.test(lines[k]) || isTable(k);
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) { i++; continue; }
    if (/^\s*```/.test(line)) {                                   // code block
      const body = []; i++;
      while (i < lines.length && !/^\s*```/.test(lines[i])) body.push(lines[i++]);
      i++; frag.append(h("pre", null, h("code", null, body.join("\n")))); continue;
    }
    const hd = line.match(/^\s*(#{1,4})\s+(.*)$/);
    if (hd) { frag.append(h(hd[1].length <= 2 ? "h4" : "h5", null, mdInline(hd[2]))); i++; continue; }
    if (isTable(i)) {                                             // table
      const head = cells(line); i += 2;
      const rows = [];
      while (i < lines.length && isRow(lines[i])) rows.push(cells(lines[i++]));
      frag.append(h("div", { class: "md-table" }, h("table", null,
        h("thead", null, h("tr", null, head.map((c) => h("th", null, mdInline(c))))),
        h("tbody", null, rows.map((r) => h("tr", null, r.map((c) => h("td", null, mdInline(c)))))))));
      continue;
    }
    if (li.test(line)) {                                          // list
      const ordered = /^\s*\d/.test(line);
      const items = [];
      while (i < lines.length && (li.test(lines[i]) || (/^\s{2,}\S/.test(lines[i]) && items.length))) {
        if (li.test(lines[i])) items.push(lines[i].replace(li, ""));
        else items[items.length - 1] += " " + lines[i].trim();
        i++;
      }
      frag.append(h(ordered ? "ol" : "ul", null, items.map((t) => h("li", null, mdInline(t)))));
      continue;
    }
    const para = [line]; i++;                                     // paragraph: always takes its first line, so the loop moves on
    while (i < lines.length && lines[i].trim() && !startsBlock(i)) para.push(lines[i++]);
    const p = h("p");
    para.forEach((t, k) => { if (k) p.append(h("br")); p.append(...mdInline(t)); });
    frag.append(p);
  }
  return frag;
}

// ---------- the view ----------
const STEP_LABEL = { sql: "Ran a query", read: "Read", search: "Searched for", other: "Used" };

function askMessage(m) {
  if (m.role === "user") return h("div", { class: "msg user" }, h("div", { class: "bubble" }, m.text));
  const el = h("div", { class: "msg bot" });
  if (m.text) el.append(h("div", { class: "md" }, md(m.text)));
  if (m.pending) el.append(h("p", { class: "ask-status" }, h("span", { class: "dot" }), m.status || "Thinking…"));
  if (m.error) el.append(h("p", { class: "ask-error" }, m.error));
  if (m.steps && m.steps.length) {
    const n = m.steps.length;
    el.append(h("details", { class: "ask-steps" },
      h("summary", null, `How Claude worked this out (${n} step${n === 1 ? "" : "s"})`),
      h("ol", null, m.steps.map((s) => h("li", null, h("span", null, STEP_LABEL[s.kind] || "Used", " "),
        s.kind === "sql" ? h("pre", null, s.detail) : h("code", null, s.detail))))));
  }
  return el;
}

function paintAsk() {
  const log = document.getElementById("ask-log");
  if (!log) return;
  log.replaceChildren();
  if (!ASK.msgs.length) {
    log.append(h("div", { class: "ask-empty" },
      h("p", null, "Ask anything about your runs, health, sleep or lifting. Some ideas:"),
      h("div", { class: "ask-examples" }, ASK_EXAMPLES.map((q) => h("button", { class: "chip", type: "button", disabled: ASK.busy || !ASK.info?.available, onclick: () => askSend(q) }, q)))));
  } else {
    ASK.msgs.forEach((m) => log.append(askMessage(m)));
  }
  const send = document.getElementById("ask-send");
  if (send) { send.textContent = ASK.busy ? "Stop" : "Ask"; send.classList.toggle("primary", !ASK.busy); send.disabled = !ASK.busy && !ASK.info?.available; }
  const clear = document.getElementById("ask-new");
  if (clear) clear.disabled = ASK.busy || !ASK.msgs.length;
}
function paintLast() {
  const log = document.getElementById("ask-log"), m = ASK.msgs[ASK.msgs.length - 1];
  if (!log || !m || !log.lastElementChild || !log.querySelector(".msg")) { paintAsk(); return; }
  const nearBottom = window.innerHeight + window.scrollY >= document.body.scrollHeight - 80;
  log.lastElementChild.replaceWith(askMessage(m));
  if (nearBottom) window.scrollTo(0, document.body.scrollHeight);
}

async function askSend(question) {
  question = String(question || "").trim();
  if (!question || ASK.busy) return;
  const msg = { role: "assistant", text: "", steps: [], status: "Starting…", pending: true, error: null };
  ASK.msgs.push({ role: "user", text: question }, msg);
  ASK.busy = true;
  ASK.ctrl = new AbortController();
  paintAsk();
  window.scrollTo(0, document.body.scrollHeight);
  const handle = (ev) => {
    if (ev.type === "text") { msg.text += ev.text; msg.status = "Writing…"; }
    else if (ev.type === "step") { msg.steps.push(ev); msg.status = ev.kind === "sql" ? "Running a query on your data…" : ev.kind === "read" ? `Reading ${ev.detail}…` : "Looking through your data…"; }
    else if (ev.type === "status") msg.status = ev.text;
    else if (ev.type === "done") {
      if (ev.session_id) ASK.session = ev.session_id;
      if (ev.error) { msg.error = ev.error; if (/conversation|session/i.test(ev.error)) ASK.session = null; }
    }
    paintLast();
  };
  try {
    const r = await fetch("/api/ask", {
      method: "POST", headers: { "Content-Type": "application/json" }, signal: ASK.ctrl.signal,
      body: JSON.stringify({ question, session_id: ASK.session, units: state.km ? "km" : "mi" }),
    });
    if (!r.ok) { const e = await r.json().catch(() => ({})); throw new Error(e.error || `HTTP ${r.status}`); }
    const reader = r.body.getReader(), dec = new TextDecoder();
    let buf = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let nl;
      while ((nl = buf.indexOf("\n")) >= 0) {
        const line = buf.slice(0, nl).trim();
        buf = buf.slice(nl + 1);
        if (line) { try { handle(JSON.parse(line)); } catch { /* skip a malformed line */ } }
      }
    }
    if (!msg.text && !msg.error) msg.error = "The answer stopped before Claude finished.";
  } catch (e) {
    msg.error = e.name === "AbortError" ? "Stopped." : e.message;
  } finally {
    msg.pending = false;
    ASK.busy = false;
    ASK.ctrl = null;
    persistAsk();
    paintAsk();
  }
}

function viewAsk(root) {
  const c = card(root, {
    title: "Ask about your data",
    sub: "Answers come from Claude, using your own Claude plan (through Claude Code on this PC). Your question and the data Claude reads to answer it are sent to Anthropic.",
  });
  c.tools.append(h("button", {
    id: "ask-new", class: "btn", type: "button",
    onclick: () => { ASK.msgs = []; ASK.session = null; persistAsk(); paintAsk(); },
  }, "New chat"));
  const log = h("div", { id: "ask-log", class: "ask-log", "aria-live": "polite" });
  const input = h("textarea", { id: "ask-input", class: "text", rows: "2", maxlength: "4000", placeholder: "Ask a question about your data…", "aria-label": "Your question" });
  const submit = () => { if (ASK.busy) { ASK.ctrl?.abort(); return; } const q = input.value; input.value = ""; askSend(q); };
  input.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); submit(); } });
  const form = h("form", { class: "ask-form", onsubmit: (e) => { e.preventDefault(); submit(); } },
    input, h("button", { id: "ask-send", class: "btn primary", type: "submit" }, "Ask"));
  const foot = h("p", { class: "note" }, "Claude reads a copy of your dashboard data in your data folder and can't change anything. Follow-up questions keep the conversation going until you start a new chat. Not medical advice.");
  c.el.append(log, form, foot);
  paintAsk();
  const showInfo = (info) => {
    ASK.info = info;
    if (!info.available) foot.replaceWith(h("p", { class: "ask-error" },
      `${info.reason || "Claude Code isn't available."} Install it from claude.com/claude-code, run claude once in a terminal to sign in, then reload this page.`));
    else foot.textContent = foot.textContent + ` Model: ${info.model}.`;
    paintAsk();
  };
  if (ASK.info) showInfo(ASK.info);
  else fetch("/api/ask").then((r) => r.json()).then(showInfo).catch(() => showInfo({ available: false, reason: "Could not reach the dashboard server." }));
  if (!ASK.busy && !PHONE()) input.focus();
}
