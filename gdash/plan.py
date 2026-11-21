"""Weekly distance plan: a gradual build toward a goal, with a check on this week.

All distances are kilometres; the front end converts. Weeks start on Monday, matching the
weekly charts. Stored as `plan.json` in the data folder.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path

from .store import Store
from .sync import is_run

DEFAULTS = {"ramp_pct": 8.0, "cutback_every": 4, "cutback_pct": 80.0, "run_days": 5}


def path(data_dir: Path, demo: bool = False) -> Path:
    return data_dir / ("plan.demo.json" if demo else "plan.json")


def load(file: Path) -> dict | None:
    try:
        p = json.loads(file.read_text(encoding="utf-8"))
        return p if isinstance(p, dict) and p.get("goal_km") else None
    except (FileNotFoundError, ValueError):
        return None


def save(file: Path, plan: dict | None) -> None:
    if plan is None:
        file.unlink(missing_ok=True)
        return
    tmp = file.with_suffix(".tmp")
    tmp.write_text(json.dumps(plan, indent=1), encoding="utf-8")
    tmp.replace(file)


def monday(d: date) -> date:
    return d - timedelta(days=d.weekday())


def validate(raw: dict) -> dict:
    def num(key, lo, hi, default=None):
        v = raw.get(key, default)
        try:
            v = float(v)
        except (TypeError, ValueError):
            raise ValueError(f"{key} must be a number")
        if not lo <= v <= hi:
            raise ValueError(f"{key} must be between {lo} and {hi}")
        return v

    plan = {
        "start": monday(date.fromisoformat(str(raw.get("start") or date.today().isoformat()))).isoformat(),
        "start_km": round(num("start_km", 1, 400), 2),
        "goal_km": round(num("goal_km", 1, 400), 2),
        "ramp_pct": num("ramp_pct", 1, 20, DEFAULTS["ramp_pct"]),
        "cutback_every": int(num("cutback_every", 0, 8, DEFAULTS["cutback_every"])),
        "cutback_pct": num("cutback_pct", 50, 100, DEFAULTS["cutback_pct"]),
        "run_days": int(num("run_days", 1, 7, DEFAULTS["run_days"])),
    }
    if plan["cutback_every"] == 1:
        raise ValueError("A cutback every week would never build; use 0 for none or 2-8.")
    return plan


def planned(plan: dict, week: date) -> tuple[float, str]:
    """Target for the week starting `week`, and its kind: build, cutback or hold."""
    n = (monday(week) - date.fromisoformat(plan["start"])).days // 7
    if n < 0:
        return plan["start_km"], "before"
    up = plan["goal_km"] >= plan["start_km"]
    base = plan["start_km"]
    for _ in range(n):  # compounding on the build line, not on cutback weeks
        base = min(plan["goal_km"], base * (1 + plan["ramp_pct"] / 100)) if up else plan["goal_km"]
    if base >= plan["goal_km"] or not up:
        return plan["goal_km"], "hold"
    every = plan["cutback_every"]
    if every and (n + 1) % every == 0:
        return round(base * plan["cutback_pct"] / 100, 2), "cutback"
    return round(base, 2), "build"


def _runs_by_day(store: Store, since: date) -> dict[date, list[float]]:
    out: dict[date, list[float]] = {}
    for r in store.db.execute("SELECT start_local, type, distance_m FROM activities WHERE start_local >= ?",
                              (since.isoformat(),)):
        if not r["start_local"] or not is_run(r["type"]) or not r["distance_m"]:
            continue
        day = datetime.fromisoformat(r["start_local"][:19]).date()
        out.setdefault(day, []).append(r["distance_m"] / 1000.0)
    return out


def status(plan: dict, store: Store, today: date | None = None, lift_days: set[str] | None = None) -> dict:
    today = today or date.today()
    week = monday(today)
    by_day = _runs_by_day(store, week - timedelta(weeks=13))
    week_km = lambda w: sum(sum(by_day.get(w + timedelta(days=i), [])) for i in range(7))

    target, kind = planned(plan, week)
    prev = [week_km(week - timedelta(weeks=k)) for k in (1, 2, 3)]
    # Never ask for more than a normal step above the most you have actually run lately:
    # after a missed or short week the plan resumes from where you are, not where it hoped you would be.
    cap = max(prev) * (1 + plan["ramp_pct"] / 100) if max(prev) > 0 else None
    capped = cap is not None and target > cap
    if capped:
        target = round(cap, 2)

    days = [week + timedelta(days=i) for i in range(7)]
    done_km = sum(sum(by_day.get(d, [])) for d in days if d <= today)
    run_days_done = sum(1 for d in days if d <= today and by_day.get(d))
    ran_today = bool(by_day.get(today))
    days_left = sum(1 for d in days if d > today) + (0 if ran_today else 1)
    runs_left = max(0, min(plan["run_days"] - run_days_done, days_left))
    remaining = max(0.0, target - done_km)
    recent = [x for d, xs in by_day.items() if d >= today - timedelta(days=56) for x in xs]
    recent.sort()
    typical = recent[len(recent) // 2] if recent else None

    last7 = sum(sum(by_day.get(today - timedelta(days=i), [])) for i in range(7))
    prior28 = sum(sum(by_day.get(today - timedelta(days=i), [])) for i in range(7, 35)) / 4
    ratio = last7 / prior28 if prior28 > 0 else None

    notes = []
    if capped:
        notes.append({"level": "info", "text": "Target capped: the plan's number is more than one normal step above your last three weeks, "
                                               "so this week picks up from what you actually ran."})
    if ratio is not None and ratio > 1.3:
        notes.append({"level": "warn", "text": f"The last 7 days are {ratio:.2f}x your weekly average over the four weeks before. "
                                               "Above about 1.3 is a sharp ramp; hold here for a week."})
    per_run = remaining / runs_left if runs_left else None
    if per_run and typical and per_run > typical * 1.5:
        notes.append({"level": "warn", "text": "Finishing the week would mean runs well above your usual length. Better to end the week "
                                               "short than to cram: your history shows fitness follows sustained distance, not one big week."})
    if run_days_done + days_left < plan["run_days"] and remaining > 0:
        notes.append({"level": "info", "text": "Fewer run days are left than planned. Keep the days you can and shorten them, rather than "
                                               "dropping days: in your data, cutting run days costs more than cutting distance."})

    history = []
    for k in range(11, -1, -1):
        w = week - timedelta(weeks=k)
        t_, kind_ = planned(plan, w)
        history.append({"week": w.isoformat(), "target": t_ if w >= date.fromisoformat(plan["start"]) else None,
                        "kind": kind_, "actual": round(week_km(w), 2)})
    upcoming = []
    for k in range(1, 9):
        w = week + timedelta(weeks=k)
        t_, kind_ = planned(plan, w)
        upcoming.append({"week": w.isoformat(), "target": t_, "kind": kind_})
    weeks_to_goal = next((k for k in range(0, 105) if planned(plan, week + timedelta(weeks=k))[1] == "hold"), None)

    return {
        "week": week.isoformat(), "today": today.isoformat(), "target": target, "kind": kind, "capped": capped,
        "planned_target": planned(plan, week)[0], "done_km": round(done_km, 2), "remaining_km": round(remaining, 2),
        "run_days_done": run_days_done, "run_days": plan["run_days"], "runs_left": runs_left, "days_left": days_left,
        "per_run_km": round(per_run, 2) if per_run else None, "typical_run_km": round(typical, 2) if typical else None,
        "ran_today": ran_today, "load_ratio": round(ratio, 2) if ratio is not None else None,
        "days": [{"date": d.isoformat(), "km": round(sum(by_day.get(d, [])), 2),
                  "lift": d.isoformat() in (lift_days or ())} for d in days],
        "notes": notes, "history": history, "upcoming": upcoming,
        "weeks_to_goal": weeks_to_goal,
    }
