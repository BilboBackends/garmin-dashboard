"""The Ask tab: questions about your data, answered by Claude Code on your own Claude plan.

How it works
- The dashboard writes a snapshot of your data to ``<data folder>/ask``: a read-only SQLite
  database (runs, daily health, training load, weeks, lifts, ...), a few JSON summaries the
  dashboard already computed, and a README describing it all.
- Each question runs the installed, unmodified ``claude`` program in print mode in that folder.
  It signs in with your own Claude subscription (whatever ``claude`` is logged in with) and its
  usage counts against your plan. Nothing here reads or stores your Claude credentials.
- Claude can only read files inside that folder and query the database through a read-only
  SQL tool (``ask_mcp.py``). No shell, no editing, no web access, and none of your other Claude
  Code plugins, hooks or MCP servers.

Your question and whatever data Claude reads to answer it are sent to Anthropic.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
from collections import deque
from pathlib import Path
from typing import Any, Iterator

MODEL = os.environ.get("GDASH_ASK_MODEL", "claude-opus-5-5")
TIMEOUT_S = 300
MAX_QUESTION = 4000
SESSION_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
MI, LB = 1609.344, 0.45359237
SERVER = "garmin"                     # MCP server name; the tool is mcp__garmin__sql
SQL_TOOL = f"mcp__{SERVER}__sql"


# --------------------------------------------------------------------------- finding claude
def find_claude() -> str | None:
    """Path to the claude executable. On Windows only a real .exe is used: arguments passed to a
    .cmd/.bat wrapper go through cmd.exe, which can turn text into commands."""
    override = os.environ.get("GDASH_CLAUDE")
    if override:
        return override if Path(override).is_file() else None
    found = shutil.which("claude")
    if os.name != "nt":
        return found
    candidates: list[Path] = []
    if found:
        p = Path(found)
        if p.suffix.lower() == ".exe":
            return str(p)
        candidates.append(p.parent / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe")
    home = Path(os.environ.get("USERPROFILE") or Path.home())
    appdata = Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming")
    candidates += [appdata / "npm" / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe",
                   home / ".local" / "bin" / "claude.exe"]
    return next((str(c) for c in candidates if c.is_file()), None)


# --------------------------------------------------------------------------- the data snapshot
def folder(data_dir: Path, demo: bool) -> Path:
    return data_dir / ("ask-demo" if demo else "ask")


def _r(x: Any, digits: int = 2) -> Any:
    return round(x, digits) if isinstance(x, (int, float)) and not isinstance(x, bool) else x


def _pace(v: float | None, unit_m: float) -> float | None:
    return round(unit_m / v / 60, 3) if v else None


def _table(db: sqlite3.Connection, name: str, cols: list[tuple[str, str]], rows: list[tuple]) -> None:
    db.execute(f"CREATE TABLE {name} ({', '.join(f'{c} {t}' for c, t in cols)})")
    db.executemany(f"INSERT INTO {name} VALUES ({', '.join('?' * len(cols))})", rows)


def write_snapshot(out: Path, D: dict, strength_raw: dict, strength_summary: dict | None,
                   analysis: dict | None, plan: dict | None, experiments: dict | None) -> None:
    """Write data.db, the JSON summaries and README.md into ``out`` (replacing what was there)."""
    out.mkdir(parents=True, exist_ok=True)
    tmp = out / "data.db.tmp"
    tmp.unlink(missing_ok=True)
    db = sqlite3.connect(tmp)
    try:
        # runs
        rows = []
        for r in D.get("runs", []):
            z = (r.get("zones") or []) + [None] * 5
            dom = (r.get("dom") or []) + [None] * 3
            mins = lambda s: round(s / 60, 1) if isinstance(s, (int, float)) else None  # noqa: E731
            rows.append((
                r["id"], r["date"][:10], r["date"], r.get("name"), r.get("type"),
                _r(r["dist"] / 1000, 3), _r(r["dist"] / MI, 3), mins(r.get("moving_s")),
                _pace(r.get("avg_v"), 1000), _pace(r.get("avg_v"), MI), _pace(r.get("gap_v"), MI),
                r.get("avg_hr"), r.get("peak_hr"), r.get("ef"), r.get("decoupling"), r.get("avg_cad"),
                r.get("stride_m"), r.get("ascent"), _r((r.get("ascent") or 0) * 3.28084, 0) if r.get("ascent") is not None else None,
                r.get("trimp"), r.get("vdot"), r.get("temp"), r.get("te"), r.get("te_anaerobic"),
                *[mins(s) for s in z[:5]], *[mins(s) for s in dom[:3]],
                1 if r.get("steady") else 0, r.get("gct"), r.get("vo"), r.get("vr"), r.get("power"), r.get("garmin_load"),
            ))
        _table(db, "runs", [
            ("id", "INTEGER"), ("day", "TEXT"), ("start_local", "TEXT"), ("name", "TEXT"), ("type", "TEXT"),
            ("distance_km", "REAL"), ("distance_mi", "REAL"), ("moving_min", "REAL"),
            ("pace_min_per_km", "REAL"), ("pace_min_per_mi", "REAL"), ("grade_adj_pace_min_per_mi", "REAL"),
            ("avg_hr", "REAL"), ("peak_hr", "INTEGER"), ("efficiency", "REAL"), ("decoupling_pct", "REAL"),
            ("cadence_spm", "REAL"), ("stride_m", "REAL"), ("ascent_m", "REAL"), ("ascent_ft", "REAL"),
            ("trimp", "REAL"), ("vdot", "REAL"), ("temp_c", "REAL"), ("training_effect", "REAL"), ("anaerobic_te", "REAL"),
            ("z1_min", "REAL"), ("z2_min", "REAL"), ("z3_min", "REAL"), ("z4_min", "REAL"), ("z5_min", "REAL"),
            ("below_lt1_min", "REAL"), ("lt1_to_lt2_min", "REAL"), ("above_lt2_min", "REAL"),
            ("steady", "INTEGER"), ("ground_contact_ms", "REAL"), ("vertical_osc", "REAL"), ("vertical_ratio", "REAL"),
            ("power_w", "REAL"), ("garmin_load", "REAL")], rows)

        # daily health: one row per date, one column per metric
        H = D.get("health", {})
        keys = list(H)
        by_day: dict[str, dict[str, Any]] = {}
        for k in keys:
            for d, v in zip(H[k].get("dates", []), H[k].get("values", [])):
                by_day.setdefault(d, {})[k] = v
        cols = [("day", "TEXT")] + [(k if k != "weight" else "weight_kg", "REAL") for k in keys]
        if "weight" in keys:
            cols.append(("weight_lb", "REAL"))
        rows = []
        for d in sorted(by_day):
            vals = [by_day[d].get(k) for k in keys]
            if "weight" in keys:
                w = by_day[d].get("weight")
                vals.append(_r(w / LB, 1) if isinstance(w, (int, float)) else None)
            rows.append((d, *vals))
        _table(db, "daily_health", cols, rows)

        # training load (daily)
        L = D.get("load", {})
        _table(db, "training_load", [("day", "TEXT"), ("load", "REAL"), ("fitness_ctl", "REAL"), ("fatigue_atl", "REAL"),
                                     ("form_tsb", "REAL"), ("acute_chronic_ratio", "REAL")],
               list(zip(L.get("days", []), L.get("load", []), L.get("ctl", []), L.get("atl", []), L.get("tsb", []),
                        L.get("acwr", []) or [None] * len(L.get("days", [])))))

        # weeks
        rows = []
        for w in D.get("weeks", []):
            z = (w.get("zones") or []) + [0] * 5
            rows.append((w["week"], _r(w["dist"] / 1000, 2), _r(w["dist"] / MI, 2), _r(w["time"] / 3600, 2), w["runs"],
                         w.get("ascent"), _r((w.get("long") or 0) / MI, 2), _r(w.get("load"), 1), _r(w.get("run_load"), 1),
                         _r((w.get("other_time") or 0) / 3600, 2), *[_r(s / 60, 1) for s in z[:5]]))
        _table(db, "weeks", [("week_start", "TEXT"), ("distance_km", "REAL"), ("distance_mi", "REAL"), ("run_hours", "REAL"),
                             ("runs", "INTEGER"), ("ascent_m", "REAL"), ("longest_run_mi", "REAL"), ("load", "REAL"),
                             ("run_load", "REAL"), ("other_sport_hours", "REAL"),
                             ("z1_min", "REAL"), ("z2_min", "REAL"), ("z3_min", "REAL"), ("z4_min", "REAL"), ("z5_min", "REAL")], rows)

        # personal bests (fastest segment of each distance found inside runs)
        rows = []
        for b in (D.get("best") or {}).get("table", []):
            cell = lambda c: ((b.get(c) or {}).get("secs"), (b.get(c) or {}).get("date"), (b.get(c) or {}).get("id"))  # noqa: E731
            rows.append((b["label"], b["m"], *cell("all"), *cell("y1"), *cell("d90")))
        _table(db, "personal_bests", [("distance", "TEXT"), ("meters", "REAL"),
                                      ("all_time_secs", "REAL"), ("all_time_day", "TEXT"), ("all_time_run_id", "INTEGER"),
                                      ("last_365d_secs", "REAL"), ("last_365d_day", "TEXT"), ("last_365d_run_id", "INTEGER"),
                                      ("last_90d_secs", "REAL"), ("last_90d_day", "TEXT"), ("last_90d_run_id", "INTEGER")], rows)

        # recovery score and its parts
        rows = [(x["date"], x["score"], *[(x.get("parts") or {}).get(k) for k in ("rhr", "hrv", "sleep_h", "form")])
                for x in D.get("recovery", [])]
        _table(db, "recovery", [("day", "TEXT"), ("score", "INTEGER"), ("rhr_z", "REAL"), ("hrv_z", "REAL"),
                                ("sleep_z", "REAL"), ("form_z", "REAL")], rows)

        # Garmin's own VO2 max estimates
        _table(db, "garmin_vo2max", [("day", "TEXT"), ("vo2max", "REAL")],
               [tuple(x[:2]) for x in (D.get("fitness") or {}).get("garmin_vo2", [])])

        # the study's fitness index and daily training (analysis.json)
        F = (analysis or {}).get("fitness") or {}
        ref = F.get("ref_hr")
        _table(db, "fitness_weekly", [("week", "TEXT"), ("speed_mps", "REAL"), ("pace_min_per_mi", "REAL"),
                                      ("pace_min_per_km", "REAL"), ("speed_mps_uncorrected", "REAL")],
               [(d, v, _pace(v, MI), _pace(v, 1000), u) for d, v, u in
                zip(F.get("dates", []), F.get("v", []), F.get("v_uncorrected", []) or [None] * len(F.get("dates", [])))])
        _table(db, "fitness_by_run", [("day", "TEXT"), ("speed_mps", "REAL"), ("pace_min_per_mi", "REAL"), ("run_id", "INTEGER")],
               [(x[0], x[1], _pace(x[1], MI), x[2]) for x in F.get("runs", []) if len(x) >= 3])
        T = (analysis or {}).get("training_daily") or {}
        if T.get("start"):
            from datetime import date, timedelta
            start = date.fromisoformat(T["start"])
            n = len(T.get("km", []))
            _table(db, "training_daily", [("day", "TEXT"), ("run_km", "REAL"), ("run_mi", "REAL"), ("moderate_h", "REAL"),
                                          ("hard_h", "REAL"), ("very_fast_min", "REAL")],
                   [((start + timedelta(days=i)).isoformat(), T["km"][i], _r(T["km"][i] * 1000 / MI, 3),
                     T.get("mod_h", [None] * n)[i], T.get("hard_h", [None] * n)[i], T.get("vfast_min", [None] * n)[i])
                    for i in range(n)])

        # strength training
        rows_w, rows_s = [], []
        for w in strength_raw.get("workouts", []):
            rows_w.append((w.get("id"), w["date"], w.get("rpe"), w.get("duration_min"), w.get("notes")))
            for e in w.get("exercises", []):
                for i, s in enumerate(e.get("sets", []), 1):
                    kg, reps = s.get("weight_kg"), s.get("reps")
                    e1rm = round(kg * (1 + reps / 30), 1) if kg and reps and 1 <= reps <= 12 else None
                    rows_s.append((w.get("id"), w["date"], e["name"], i, reps, _r(kg, 2), _r(kg / LB, 1) if kg is not None else None,
                                   e1rm, _r(e1rm / LB, 1) if e1rm else None, e.get("unit")))
        _table(db, "lift_workouts", [("workout_id", "INTEGER"), ("day", "TEXT"), ("rpe", "REAL"), ("duration_min", "REAL"),
                                     ("notes", "TEXT")], rows_w)
        _table(db, "lift_sets", [("workout_id", "INTEGER"), ("day", "TEXT"), ("exercise", "TEXT"), ("set_no", "INTEGER"),
                                 ("reps", "INTEGER"), ("weight_kg", "REAL"), ("weight_lb", "REAL"), ("e1rm_kg", "REAL"),
                                 ("e1rm_lb", "REAL"), ("entered_in", "TEXT")], rows_s)
        _table(db, "day_log", [("day", "TEXT"), ("night_out", "INTEGER"), ("body_weight_kg", "REAL"), ("body_weight_lb", "REAL")],
               [(d["date"], 1 if d.get("night_out") else 0, d.get("weight_kg"),
                 _r(d["weight_kg"] / LB, 1) if d.get("weight_kg") else None) for d in strength_raw.get("days", [])])
        for t in ("runs", "daily_health", "training_load", "lift_sets", "day_log"):
            db.execute(f"CREATE INDEX idx_{t}_day ON {t}(day)")
        db.commit()
    finally:
        db.close()
    os.replace(tmp, out / "data.db")

    # JSON summaries the dashboard already computed
    def dump(name: str, obj: Any) -> None:
        (out / name).write_text(json.dumps(obj, indent=1, default=str), encoding="utf-8")

    fit = D.get("fitness") or {}
    dump("overview.json", {"meta": D.get("meta"), "athlete": D.get("athlete"), "insights": D.get("insights"),
                           "correlations": D.get("correlations"), "other_sports": D.get("others"),
                           "vdot_now": fit.get("vdot_now"), "race_predictions": fit.get("predictions"),
                           "critical_speed": {k: v for k, v in (fit.get("critical") or {}).items() if k != "points"}})
    if analysis:
        study = {k: v for k, v in analysis.items() if k != "training_daily"}
        study["fitness"] = {k: v for k, v in F.items() if k not in ("dates", "v", "v_uncorrected", "runs", "quality")}
        dump("study.json", study)
    if strength_summary:
        dump("strength_summary.json", {k: v for k, v in strength_summary.items() if k not in ("templates", "known_exercises", "workouts")})
    dump("plan.json", plan or {"plan": None})
    dump("experiments.json", experiments or {"experiments": []})
    (out / "README.md").write_text(_readme(D, analysis, ref), encoding="utf-8")


def _readme(D: dict, analysis: dict | None, ref_hr: Any) -> str:
    m = D.get("meta") or {}
    H = D.get("health") or {}
    health_cols = "\n".join(f"  - `{'weight_kg' if k == 'weight' else k}`: {v.get('label')} ({v.get('unit') or 'no unit'})"
                            for k, v in H.items())
    return f"""# The runner's data (snapshot)

Snapshot of {m.get('today')}. Last complete Garmin sync: {m.get('last_sync') or 'never'}.
Everything is this one person's own data. Dates are local calendar days (`YYYY-MM-DD`).

## data.db (query it with the `sql` tool; read-only SQLite)

- `runs`: one row per run ({m.get('runs')} runs since {m.get('first_activity')}). `efficiency` is
  grade-adjusted speed per heartbeat (m/beat, higher is fitter); `decoupling_pct` is how much heart
  rate drifted against pace from the first half to the second; `trimp` is training load; `vdot` is a
  Daniels VDOT from the fastest segment; `z1_min`..`z5_min` are minutes in heart-rate zones;
  `below_lt1_min` / `lt1_to_lt2_min` / `above_lt2_min` are minutes by intensity domain; `steady` = 1
  for an even, steady run. Paces are decimal minutes (8.5 = 8:30).
- `daily_health`: one row per day.
{health_cols}
  Plus `weight_lb`. `sleep_start` / `sleep_end` are clock hours as decimals (22.5 = 10:30 pm;
  over 24 means after midnight, so 25.25 = 1:15 am). A missing value means the watch recorded
  nothing that day.
- `training_load`: daily `load` (TRIMP), `fitness_ctl` (42-day average), `fatigue_atl` (7-day),
  `form_tsb` (fitness minus fatigue), `acute_chronic_ratio`.
- `weeks`: one row per week, `week_start` is the Monday.
- `personal_bests`: fastest time (`*_secs`) for each distance found inside runs, all-time, last 365
  days and last 90 days.
- `recovery`: daily recovery score (0-100) and its parts as z-scores against the 28-day baseline.
- `garmin_vo2max`: Garmin's own VO2 max estimates.
- `fitness_weekly`: the study's fitness index per week: speed at {ref_hr} bpm (m/s and pace),
  adjusted for weather, time into the run, season and watch/strap changes.
  `fitness_by_run`: the same index per run.
- `training_daily`: run distance and moderate/hard/very-fast time per day.
- `lift_workouts`, `lift_sets`: logged strength sessions and sets. `e1rm_*` is the Epley
  estimated one-rep max for sets of 1-12 reps. `entered_in` is the unit typed at the gym.
- `day_log`: `night_out` = 1 on the evening of a late night with drinks; `body_weight_*` logged
  by hand.

Join tables on `day`. SQLite date functions work: `strftime('%Y-%m', day)`, `date(day, '-7 days')`.

## JSON files (read them with the Read tool)

- `overview.json`: dashboard insights, correlations, thresholds (LT1, LT2, max HR), VDOT and race
  predictions, critical speed.
- `study.json`: the training-response study (`analysis.json`): what fitness has followed, effect
  sizes with intervals, recommendations, conditions, durability, illness patterns, Garmin VO2 max
  comparison and the effect of the watch/strap change.
- `strength_summary.json`: lifting progress, records, consistency, and comparisons between lifting,
  running and recovery (with group sizes).
- `plan.json`: the weekly mileage plan and this week's status. `experiments.json`: tracked experiments.
"""


def snapshot_stamp(paths: list[Path]) -> str:
    return "|".join(f"{p.name}:{p.stat().st_mtime_ns if p.exists() else 0}" for p in paths)


# --------------------------------------------------------------------------- running claude
def system_prompt(units: str, today: str, last_sync: str | None) -> str:
    dist, weight = ("miles", "lb") if units == "mi" else ("kilometres", "kg")
    return f"""You answer questions about one runner's own Garmin running, health and strength-training data, inside their personal dashboard. Today is {today}; the data was last synced from Garmin {last_sync or "(never)"}.

The data is in your working folder. Read README.md first: it describes data.db and the JSON summaries. Use the sql tool (read-only SQLite) for anything you need to count, average or compare, rather than estimating from raw rows, and look at the JSON summaries for what the dashboard has already worked out.

Give distances and paces in {dist} and weights in {weight}. Lead with the answer, then the numbers and dates it rests on. Keep it short unless asked for detail. Say plainly when the data cannot support a conclusion: small samples, missing days, or a watch or sensor change between the periods compared. This is observational data from one person, not medical advice; if something sounds like a medical problem, say so and suggest seeing a professional. Format with Markdown: short paragraphs, bullet lists, and small tables for comparisons."""


def command(exe: str, *, model: str, system: str, mcp_config: Path, resume: str | None = None) -> list[str]:
    cmd = [exe, "-p", "--output-format", "stream-json", "--verbose", "--include-partial-messages",
           "--model", model, "--system-prompt", system,
           # available tools: read-only file tools (limited to this folder by permission mode) + our SQL tool
           "--tools", "Read,Grep,Glob",
           "--allowedTools", SQL_TOOL,
           "--permission-mode", "dontAsk",
           "--mcp-config", str(mcp_config), "--strict-mcp-config",
           "--setting-sources", "project",            # not your user settings, hooks or plugins
           "--disable-slash-commands"]
    if resume:
        cmd += ["--resume", resume]
    return cmd


def mcp_config(out: Path) -> Path:
    path = out / "mcp.json"
    cfg = {"mcpServers": {SERVER: {"type": "stdio", "command": sys.executable,
                                   "args": [str(Path(__file__).with_name("ask_mcp.py")), str(out / "data.db")]}}}
    path.write_text(json.dumps(cfg, indent=1), encoding="utf-8")
    return path


def _step(block: dict) -> dict | None:
    name, inp = block.get("name"), block.get("input") or {}
    if name == SQL_TOOL:
        return {"type": "step", "kind": "sql", "detail": str(inp.get("query", ""))[:2000]}
    if name == "Read":
        return {"type": "step", "kind": "read", "detail": Path(str(inp.get("file_path", ""))).name}
    if name in ("Grep", "Glob"):
        return {"type": "step", "kind": "search", "detail": str(inp.get("pattern", ""))[:200]}
    return {"type": "step", "kind": "other", "detail": str(name)}


class Translator:
    """Turns Claude Code's stream-json lines into the small events the page shows."""

    def __init__(self) -> None:
        self.session_id: str | None = None
        self.streamed = False       # text arrived as deltas since the last full assistant message
        self.any_text = False
        self.done = False

    def feed(self, evt: dict) -> list[dict]:
        t = evt.get("type")
        out: list[dict] = []
        if evt.get("session_id"):
            self.session_id = evt["session_id"]
        if t == "stream_event":
            e = evt.get("event") or {}
            d = e.get("delta") or {}
            if e.get("type") == "content_block_delta" and d.get("type") == "text_delta" and d.get("text"):
                self.streamed = self.any_text = True
                out.append({"type": "text", "text": d["text"]})
        elif t == "assistant" and not evt.get("parent_tool_use_id"):
            message = evt.get("message") or {}
            if message.get("model") == "<synthetic>":      # Claude Code's own error notice; the result carries it
                return out
            for block in message.get("content", []):
                if block.get("type") == "tool_use":
                    step = _step(block)
                    if step:
                        out.append(step)
                elif block.get("type") == "text" and block.get("text") and not self.streamed:
                    self.any_text = True
                    out.append({"type": "text", "text": block["text"]})
            self.streamed = False
        elif t == "system" and evt.get("subtype") == "api_retry":
            out.append({"type": "status", "text": f"Claude is busy, retrying (attempt {evt.get('attempt')})…"})
        elif t == "result":
            self.done = True
            error = None
            if evt.get("is_error") or evt.get("subtype") not in (None, "success"):
                error = str(evt.get("result") or evt.get("subtype") or "Claude stopped with an error.")
            elif not self.any_text and evt.get("result"):
                out.append({"type": "text", "text": str(evt["result"])})
            out.append({"type": "done", "session_id": self.session_id, "error": error})
        return out


def friendly_error(text: str) -> str:
    low = text.lower()
    if any(s in low for s in ("login", "log in", "authenticat", "api key", "oauth", "401")):
        return (f"{text}\n\nClaude Code isn't signed in for this Windows account. Open a terminal, run "
                "`claude`, sign in with your Claude account, then ask again.")
    if "rate limit" in low or "usage limit" in low or "429" in low:
        return f"{text}\n\nYour Claude plan's usage limit has been reached; it resets on Claude's usual schedule."
    return text


def run(exe: str, out: Path, question: str, *, units: str, today: str, last_sync: str | None,
        resume: str | None = None, model: str = MODEL) -> Iterator[dict]:
    """Ask Claude one question; yields page events and always ends with a 'done' event."""
    env = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")}  # use the plan
    cmd = command(exe, model=model, system=system_prompt(units, today, last_sync), mcp_config=mcp_config(out), resume=resume)
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        proc = subprocess.Popen(cmd, cwd=out, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, creationflags=flags)
    except OSError as exc:
        yield {"type": "done", "session_id": None, "error": f"Could not start Claude Code: {exc}"}
        return
    err_tail: deque[str] = deque(maxlen=20)

    def drain() -> None:
        for line in proc.stderr:
            err_tail.append(line.decode("utf-8", "replace").rstrip())

    timed_out = threading.Event()

    def stop() -> None:
        timed_out.set()
        proc.kill()

    threading.Thread(target=drain, daemon=True).start()
    timer = threading.Timer(TIMEOUT_S, stop)
    timer.start()
    tr = Translator()
    try:
        proc.stdin.write(question.encode("utf-8"))   # the question goes in on stdin, never on the command line
        proc.stdin.close()
        for raw in proc.stdout:
            try:
                evt = json.loads(raw)
            except ValueError:
                continue
            for item in tr.feed(evt):
                if item["type"] == "done" and item.get("error"):
                    item["error"] = friendly_error(item["error"])
                yield item
        proc.wait(timeout=30)
        if not tr.done:
            why = (f"Claude took longer than {TIMEOUT_S // 60} minutes and was stopped." if timed_out.is_set()
                   else "\n".join(err_tail) or f"Claude Code exited with code {proc.returncode}.")
            yield {"type": "done", "session_id": tr.session_id, "error": friendly_error(why)}
    finally:
        timer.cancel()
        if proc.poll() is None:      # the page went away or something failed: don't leave Claude running
            proc.kill()
