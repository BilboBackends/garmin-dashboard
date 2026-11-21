"""Weight-training log: storage, lift metrics, and how lifting and running affect each other.

Workouts are entered by hand in the dashboard (Garmin has no lifting data for this athlete)
and stored in `strength.json` in the data folder. Unlike everything else there, they cannot be
re-downloaded, so the Strength tab offers a CSV export for backups.

Weights are stored in kilograms; the front end converts to pounds when the dashboard is in
miles. Estimated one-rep max uses the Epley formula, w x (1 + reps / 30), on sets of 1-12 reps.
"""

from __future__ import annotations

import csv
import io
import json
import math
import time
import uuid as uuidlib
from datetime import date, timedelta
from pathlib import Path

import numpy as np

LB = 0.45359237
REGIONS = {"Squat": "lower", "Deadlift": "lower", "Bench press": "push", "Lat pulldown": "pull", "Ab crunch": "core"}
# This athlete's routine: Tuesday swaps squat for deadlift; Thursday and Saturday are the same.
DEFAULT_ROUTINES = {1: ["Deadlift", "Bench press", "Lat pulldown", "Ab crunch"],
                    3: ["Squat", "Bench press", "Lat pulldown", "Ab crunch"],
                    5: ["Squat", "Bench press", "Lat pulldown", "Ab crunch"]}
PLANNED_DAYS = (1, 3, 5)
# Unit each exercise is entered in when nothing else says so (this gym's cable machines are in kg).
# Weights are always stored in kg; the unit only decides how a lift is shown and typed.
DEFAULT_UNITS = {"Lat pulldown": "kg", "Ab crunch": "kg"}
UNITS = ("lb", "kg")
# Nights out (late, with alcohol) are tagged by date in the daily log. That night and the day after
# are kept out of the lifting comparisons, because nights out often follow a lifting day (Saturday)
# and would otherwise be blamed on the lifting. They are shown as their own group instead.
DAY_FIELDS = ("date", "night_out", "weight_kg", "updated_at")
MIN_GROUP = 6          # observations needed before a comparison is shown


def path(data_dir: Path, demo: bool = False) -> Path:
    return data_dir / ("strength.demo.json" if demo else "strength.json")


def now_ms() -> int:
    return int(time.time() * 1000)


def _tick(data: dict) -> int:
    """This PC's sync clock: wall time in ms, but strictly increasing, so two changes in the same
    millisecond still get different server_at values and no phone cursor can skip one."""
    stamp = max(now_ms(), int(data.get("clock", 0)) + 1)
    data["clock"] = stamp
    return stamp


def load(file: Path) -> dict:
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
        if not (isinstance(data, dict) and isinstance(data.get("workouts"), list)):
            data = {"version": 1, "workouts": []}
    except (FileNotFoundError, ValueError):
        data = {"version": 1, "workouts": []}
    # Sync bookkeeping (added with the phone app): a permanent uuid per workout, when it was last
    # changed (updated_at, for last-write-wins) and when this PC stored that version (server_at,
    # the cursor a phone syncs from). Deleted workouts leave a tombstone so phones drop them too.
    data.setdefault("deleted", [])
    data.setdefault("days", [])       # daily log: {date, night_out, weight_kg, updated_at, server_at}
    for w in data["workouts"]:
        w.setdefault("uuid", str(uuidlib.uuid4()))
        w.setdefault("updated_at", w.get("id", now_ms()))
        w.setdefault("server_at", w["updated_at"])
    return data


def save(file: Path, data: dict) -> None:
    tmp = file.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    tmp.replace(file)


def region(name: str) -> str:
    return REGIONS.get(name, "other")


def e1rm(weight_kg: float, reps: int) -> float | None:
    if not weight_kg or not 1 <= reps <= 12:
        return None
    return weight_kg if reps == 1 else weight_kg * (1 + reps / 30.0)


# ---------------------------------------------------------------------------
def validate(raw: dict) -> dict:
    day = date.fromisoformat(str(raw.get("date")))
    if day > date.today() + timedelta(days=1):
        raise ValueError("That date is in the future.")
    exercises = raw.get("exercises")
    if not isinstance(exercises, list) or not exercises:
        raise ValueError("Add at least one exercise.")
    if len(exercises) > 30:
        raise ValueError("Too many exercises.")
    out_ex = []
    for ex in exercises:
        name = " ".join(str(ex.get("name") or "").split())[:60]
        if not name:
            raise ValueError("Every exercise needs a name.")
        sets = []
        for s in (ex.get("sets") or [])[:20]:
            if s.get("reps") in (None, "") and s.get("weight_kg") in (None, ""):
                continue  # an empty row in the form
            reps = int(float(s.get("reps") or 0))
            w = float(s.get("weight_kg") or 0)
            if not 0 <= reps <= 100 or not 0 <= w <= 1000:
                raise ValueError(f"{name}: weight must be 0-1000 kg and reps 0-100.")
            sets.append({"weight_kg": round(w, 3), "reps": reps})
        if sets:
            row = {"name": name, "sets": sets}
            if ex.get("unit") in UNITS:
                row["unit"] = ex["unit"]
            out_ex.append(row)
    if not out_ex:
        raise ValueError("Enter at least one set with reps.")
    rpe = raw.get("rpe")
    rpe = None if rpe in (None, "") else float(rpe)
    if rpe is not None and not 1 <= rpe <= 10:
        raise ValueError("Session effort must be 1-10.")
    mins = raw.get("duration_min")
    mins = None if mins in (None, "") else float(mins)
    if mins is not None and not 1 <= mins <= 600:
        raise ValueError("Duration must be 1-600 minutes.")
    return {"date": day.isoformat(), "exercises": out_ex, "rpe": rpe, "duration_min": mins,
            "notes": str(raw.get("notes") or "").strip()[:500]}


# ---------------------------------------------------------------------------
# Daily log: nights out and body weight, one record per date (last write wins, like workouts).
def validate_day(raw: dict) -> dict:
    day = date.fromisoformat(str(raw.get("date")))
    if day > date.today() + timedelta(days=1):
        raise ValueError("That date is in the future.")
    w = raw.get("weight_kg")
    w = None if w in (None, "") else float(w)
    if w is not None and not 25 <= w <= 300:
        raise ValueError("Body weight must be between 55 and 660 lb.")
    return {"date": day.isoformat(), "night_out": bool(raw.get("night_out")), "weight_kg": None if w is None else round(w, 3)}


def set_day(data: dict, raw: dict) -> dict:
    """Save one day from the dashboard (the whole record: night out and weight)."""
    d = validate_day(raw)
    stamp = _tick(data)
    d.update(updated_at=stamp, server_at=stamp)
    data["days"] = sorted([x for x in data.setdefault("days", []) if x["date"] != d["date"]] + [d], key=lambda x: x["date"])
    return d


def _new_id(data: dict) -> int:
    ids = {old["id"] for old in data["workouts"]}
    new = now_ms()
    while new in ids:          # two saves in the same millisecond
        new += 1
    return new


def upsert(data: dict, raw: dict) -> dict:
    """Save from the dashboard form (matched by numeric id)."""
    w = validate(raw)
    wid = raw.get("id")
    stamp = _tick(data)
    for i, old in enumerate(data["workouts"]):
        if wid is not None and old["id"] == int(wid):
            data["workouts"][i] = {**w, "id": old["id"], "uuid": old.get("uuid") or str(uuidlib.uuid4()),
                                   "updated_at": stamp, "server_at": stamp}
            return data["workouts"][i]
    w.update(id=_new_id(data), uuid=str(uuidlib.uuid4()), updated_at=stamp, server_at=stamp)
    data["workouts"].append(w)
    return w


def delete(data: dict, wid: int) -> None:
    gone = [w for w in data["workouts"] if w["id"] == wid]
    if not gone:
        raise KeyError(wid)
    data["workouts"] = [w for w in data["workouts"] if w["id"] != wid]
    stamp = _tick(data)
    data.setdefault("deleted", []).append({"uuid": gone[0].get("uuid"), "updated_at": stamp, "server_at": stamp})


PHONE_FIELDS = ("uuid", "date", "exercises", "rpe", "duration_min", "notes", "updated_at")


def merge(data: dict, changes: list[dict], since: int, day_changes: list[dict] | None = None) -> dict:
    """Two-way sync with a phone. Each side's newer version of a workout wins (by updated_at).

    changes: workouts edited on the phone since its last sync ({"uuid", "updated_at", "deleted"?, ...}).
    since:   the server_at cursor the phone got last time.
    Returns what the phone must apply: everything this PC stored after `since`, plus rejections."""
    stamp = _tick(data)
    by_uuid = {w["uuid"]: w for w in data["workouts"]}
    tomb = {t["uuid"]: t for t in data.setdefault("deleted", [])}
    rejected = []
    for ch in changes[:500]:
        uid = str(ch.get("uuid") or "")
        try:
            updated = int(ch.get("updated_at"))
        except (TypeError, ValueError):
            rejected.append({"uuid": uid, "error": "missing updated_at"})
            continue
        if not uid or len(uid) > 64:
            rejected.append({"uuid": uid, "error": "missing uuid"})
            continue
        current = by_uuid.get(uid)
        current_at = current["updated_at"] if current else tomb[uid]["updated_at"] if uid in tomb else -1
        if updated <= current_at:
            continue                      # the PC already has a newer version; it goes back in the response
        if ch.get("deleted"):
            if current:
                data["workouts"].remove(current)
                del by_uuid[uid]
            tomb[uid] = {"uuid": uid, "updated_at": updated, "server_at": stamp}
            continue
        try:
            w = validate(ch)
        except (ValueError, TypeError) as exc:
            rejected.append({"uuid": uid, "error": str(exc)})
            continue
        w.update(uuid=uid, updated_at=updated, server_at=stamp)
        if current:
            w["id"] = current["id"]
            data["workouts"][data["workouts"].index(current)] = w
        else:
            w["id"] = _new_id(data)
            data["workouts"].append(w)
        by_uuid[uid] = w
        tomb.pop(uid, None)
    data["deleted"] = list(tomb.values())
    days = {x["date"]: x for x in data.setdefault("days", [])}
    rejected_days = []
    for ch in (day_changes or [])[:2000]:
        try:
            updated = int(ch.get("updated_at"))
            d = validate_day(ch)
        except (TypeError, ValueError) as exc:
            rejected_days.append({"date": str(ch.get("date")), "error": str(exc)})
            continue
        cur = days.get(d["date"])
        if cur and updated <= cur["updated_at"]:
            continue
        d.update(updated_at=updated, server_at=stamp)
        days[d["date"]] = d
    data["days"] = sorted(days.values(), key=lambda x: x["date"])
    out_days = [{k: x.get(k) for k in DAY_FIELDS} for x in data["days"] if x["server_at"] > since]
    out = [{k: w.get(k) for k in PHONE_FIELDS} for w in data["workouts"] if w["server_at"] > since]
    out += [{"uuid": t["uuid"], "updated_at": t["updated_at"], "deleted": True} for t in data["deleted"] if t["server_at"] > since]
    return {"server_time": stamp, "changes": out, "rejected": rejected, "day_changes": out_days, "rejected_days": rejected_days}


def to_csv(data: dict) -> str:
    buf = io.StringIO()
    out = csv.writer(buf)
    out.writerow(["date", "exercise", "set", "weight_kg", "weight_lb", "reps", "session_rpe", "duration_min", "notes"])
    for w in sorted(data["workouts"], key=lambda x: x["date"]):
        for ex in w["exercises"]:
            for i, s in enumerate(ex["sets"], start=1):
                out.writerow([w["date"], ex["name"], i, s["weight_kg"], round(s["weight_kg"] / LB, 1), s["reps"],
                              w.get("rpe") or "", w.get("duration_min") or "", w.get("notes") or ""])
    return buf.getvalue()


# ---------------------------------------------------------------------------
def template(data: dict, weekday: int) -> list[dict]:
    """Starting point for a new workout on a given weekday: the exercises of the latest workout
    on that weekday (so routine changes carry forward), else the default routine, each
    pre-filled with the sets from the last time that exercise was done."""
    past = sorted(data["workouts"], key=lambda w: w["date"])
    same_day = [w for w in past if date.fromisoformat(w["date"]).weekday() == weekday]
    names = [e["name"] for e in same_day[-1]["exercises"]] if same_day else         DEFAULT_ROUTINES.get(weekday, DEFAULT_ROUTINES[3])
    last_sets, units = {}, dict(DEFAULT_UNITS)
    for w in past:
        for e in w["exercises"]:
            last_sets[e["name"]] = e["sets"]
            if e.get("unit") in UNITS:
                units[e["name"]] = e["unit"]
    return [{"name": n, "unit": units.get(n), "sets": [dict(s) for s in last_sets.get(n, [])] or [{"weight_kg": None, "reps": None} for _ in range(3)]}
            for n in names]


def lift_units(data: dict) -> dict[str, str]:
    """The unit each exercise was last entered in, else its default."""
    units = dict(DEFAULT_UNITS)
    for w in sorted(data["workouts"], key=lambda x: x["date"]):
        for e in w["exercises"]:
            if e.get("unit") in UNITS:
                units[e["name"]] = e["unit"]
    return units


def _workout_rows(data: dict) -> list[dict]:
    rows = []
    for w in sorted(data["workouts"], key=lambda x: x["date"]):
        ex_rows, tonnage, by_region = [], 0.0, {}
        for e in w["exercises"]:
            vol = sum(s["weight_kg"] * s["reps"] for s in e["sets"])
            est = [x for x in (e1rm(s["weight_kg"], s["reps"]) for s in e["sets"]) if x]
            top = max(e["sets"], key=lambda s: (s["weight_kg"], s["reps"]))
            ex_rows.append({"name": e["name"], "unit": e.get("unit"), "region": region(e["name"]), "sets": len(e["sets"]),
                            "reps": sum(s["reps"] for s in e["sets"]), "volume_kg": vol, "e1rm_kg": max(est) if est else None,
                            "top_kg": top["weight_kg"], "top_reps": top["reps"]})
            tonnage += vol
            by_region[region(e["name"])] = by_region.get(region(e["name"]), 0.0) + vol
        rows.append({**w, "summary": ex_rows, "tonnage_kg": tonnage, "by_region": by_region,
                     "lower": by_region.get("lower", 0) > 0,
                     "srpe": (w["rpe"] * w["duration_min"]) if w.get("rpe") and w.get("duration_min") else None})
    return rows


def _group(values: list[float], label: str, rng) -> dict:
    v = np.array(values, float)
    row = {"label": label, "n": int(len(v))}
    if len(v) >= MIN_GROUP:
        draws = rng.choice(v, (800, len(v))).mean(axis=1)
        row.update(mean=float(v.mean()), lo=float(np.percentile(draws, 2.5)), hi=float(np.percentile(draws, 97.5)))
    return row


def summarize(data: dict, today: date, run_quality: list | None = None, health: dict | None = None,
              run_km: dict[date, float] | None = None, garmin_weight: dict[date, float] | None = None) -> dict:
    """Everything the Strength tab shows.

    run_quality: [[date, % vs fitness curve, activity id], ...] from analysis.json (weather-adjusted)
    health: {"hrv": {date: value}, "rhr": {...}} daily overnight values
    run_km: {date: km run that day}"""
    rows = _workout_rows(data)
    rng = np.random.default_rng(0)
    out: dict = {"n_workouts": len(rows), "planned_days": list(PLANNED_DAYS), "regions": REGIONS,
                 "workouts": [{k: r[k] for k in ("id", "date", "exercises", "rpe", "duration_min", "notes", "summary",
                                                  "tonnage_kg", "by_region", "srpe")} for r in reversed(rows)],
                 "templates": {wd: template(data, wd) for wd in range(7)}, "lift_units": lift_units(data)}
    out["known_exercises"] = sorted({e["name"] for r in rows for e in r["exercises"]} | set(REGIONS))
    days = data.get("days", [])
    nights = {date.fromisoformat(x["date"]) for x in days if x.get("night_out")}
    out["days"] = [{k: x.get(k) for k in ("date", "night_out", "weight_kg")} for x in reversed(days)
                   if x.get("night_out") or x.get("weight_kg")][:120]
    out["body_weight"] = {"log": [[x["date"], x["weight_kg"]] for x in days if x.get("weight_kg")],
                          "garmin": sorted([d.isoformat(), float(v)] for d, v in (garmin_weight or {}).items() if 25 <= v <= 300)}
    out["nights_out_28d"] = sum(1 for d in nights if today - timedelta(days=28) < d <= today)
    if not rows:
        return out

    # ---- per-exercise progress and records ----
    series: dict[str, list] = {}
    prs = []
    best: dict[str, float] = {}
    for r in rows:
        for e in r["summary"]:
            series.setdefault(e["name"], []).append([r["date"], e["e1rm_kg"], e["top_kg"], e["top_reps"], e["volume_kg"]])
            if e["e1rm_kg"] and e["e1rm_kg"] > best.get(e["name"], 0) + 1e-9:
                if e["name"] in best:
                    prs.append({"date": r["date"], "exercise": e["name"], "e1rm_kg": e["e1rm_kg"], "previous_kg": best[e["name"]],
                                "top_kg": e["top_kg"], "top_reps": e["top_reps"]})
                best[e["name"]] = e["e1rm_kg"]
    out["series"] = series
    out["prs"] = list(reversed(prs))[:25]
    lifts = []
    for name, pts in series.items():
        est = [(date.fromisoformat(d), v) for d, v, *_ in pts if v]
        if not est:
            continue
        recent = [v for d, v in est if d > today - timedelta(days=28)]
        older = [v for d, v in est if today - timedelta(days=84) < d <= today - timedelta(days=56)]
        lifts.append({"name": name, "region": region(name), "best_kg": max(v for _, v in est),
                      "current_kg": max(recent) if recent else None, "eight_weeks_ago_kg": max(older) if older else None,
                      "last_date": pts[-1][0], "sessions": len(pts)})
    out["lifts"] = sorted(lifts, key=lambda x: (list(REGIONS).index(x["name"]) if x["name"] in REGIONS else 99, x["name"]))

    # ---- weekly volume and consistency ----
    monday = lambda d: d - timedelta(days=d.weekday())
    week0 = monday(today)
    weeks = []
    for k in range(25, -1, -1):
        wk = week0 - timedelta(weeks=k)
        in_wk = [r for r in rows if wk <= date.fromisoformat(r["date"]) < wk + timedelta(days=7)]
        by_region: dict[str, float] = {}
        for r in in_wk:
            for reg, v in r["by_region"].items():
                by_region[reg] = by_region.get(reg, 0.0) + v
        weeks.append({"week": wk.isoformat(), "sessions": len(in_wk), "by_region": by_region,
                      "srpe": sum(r["srpe"] for r in in_wk if r["srpe"]) or None})
    first = date.fromisoformat(rows[0]["date"])
    full = [w for w in weeks[:-1] if date.fromisoformat(w["week"]) >= monday(first)]   # complete weeks since logging began
    out["weeks"] = weeks
    out["consistency"] = {
        "last4_sessions": sum(w["sessions"] for w in weeks[-5:-1]), "last4_weeks": min(4, len(full)),
        "this_week": weeks[-1]["sessions"],
        "weeks_with_3": sum(1 for w in full if w["sessions"] >= 3), "full_weeks": len(full),
        "on_planned_day": sum(1 for r in rows if date.fromisoformat(r["date"]).weekday() in PLANNED_DAYS) / len(rows),
    }

    # ---- lifting and running ----
    lift_day = {date.fromisoformat(r["date"]): r for r in rows}
    inter: dict = {"min_group": MIN_GROUP, "since": rows[0]["date"], "nights_out": len(nights)}
    if run_quality:
        q = [(date.fromisoformat(d[:10]), float(v)) for d, v, _ in run_quality if v is not None]
        q = [(d, v) for d, v in q if first <= d <= today]
        after_lower, after_upper, after_none, same_day, after_social = [], [], [], [], []
        for d, v in q:
            prev = lift_day.get(d - timedelta(days=1))
            if d - timedelta(days=1) in nights:
                after_social.append(v)
                continue
            if prev is None:
                after_none.append(v)
            elif prev["lower"]:
                after_lower.append(v)
            else:
                after_upper.append(v)
            if d in lift_day:
                same_day.append(v)
        inter["run_after"] = [_group(after_lower, "Day after a squat or deadlift session", rng),
                              _group(after_upper, "Day after an upper-body-only session", rng),
                              _group(after_none, "No lifting the day before", rng),
                              _group(same_day, "Run on a lifting day", rng),
                              _group(after_social, "Day after a night out", rng)]
    if health:
        for key, label in (("hrv", "Overnight HRV"), ("rhr", "Resting heart rate")):
            series_h = health.get(key) or {}
            if not series_h:
                continue
            days = sorted(series_h)
            vals = np.array([series_h[d] for d in days], float)
            dev = {}
            for i, d in enumerate(days):
                base = [series_h[x] for x in days[max(0, i - 28):i] if x >= d - timedelta(days=28)]
                if len(base) >= 10:
                    dev[d] = float(vals[i] - np.mean(base))
            # the night after day d is recorded on the morning of d + 1
            social = lambda d: d in nights
            evenings = [d - timedelta(days=1) for d in dev if first <= d - timedelta(days=1) <= today]
            val = lambda d: dev[d + timedelta(days=1)]
            lower_n = [val(d) for d in evenings if not social(d) and d in lift_day and lift_day[d]["lower"]]
            lift_n = [val(d) for d in evenings if not social(d) and d in lift_day]
            rest_n = [val(d) for d in evenings if not social(d) and d not in lift_day]
            social_n = [val(d) for d in evenings if social(d)]
            inter[key] = [_group(lower_n, "Night after a squat or deadlift session", rng),
                          _group(lift_n, "Night after any lifting session", rng),
                          _group(rest_n, "Night after a day without lifting", rng),
                          _group(social_n, "Night out", rng)]
    if run_km is not None:
        # lift performance: top-set e1RM against the median of that lift's previous five sessions
        perf_light, perf_heavy, perf_long = [], [], []
        hist: dict[str, list[float]] = {}
        for r in rows:
            d = date.fromisoformat(r["date"])
            km2 = run_km.get(d, 0.0) + run_km.get(d - timedelta(days=1), 0.0)
            long_prev = max(run_km.get(d - timedelta(days=1), 0.0), run_km.get(d - timedelta(days=2), 0.0)) >= 15.5
            for e in r["summary"]:
                past = hist.setdefault(e["name"], [])
                if e["e1rm_kg"] and len(past) >= 3:
                    rel = (e["e1rm_kg"] / float(np.median(past[-5:])) - 1) * 100
                    (perf_heavy if km2 >= 18 else perf_light).append(rel)
                    if long_prev:
                        perf_long.append(rel)
                if e["e1rm_kg"]:
                    past.append(e["e1rm_kg"])
        inter["lift_after_running"] = [_group(perf_light, "Under 18 km (11 mi) run that day and the day before", rng),
                                       _group(perf_heavy, "18 km (11 mi) or more that day and the day before", rng),
                                       _group(perf_long, "Long run in the previous two days", rng)]
    out["interplay"] = inter
    return out


def run_km_by_day(store, since: date) -> dict[date, float]:
    from .plan import _runs_by_day

    return {d: sum(v) for d, v in _runs_by_day(store, since).items()}
