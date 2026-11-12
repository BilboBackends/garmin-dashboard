"""Synthetic athlete for trying the dashboard before real data is synced.

Writes to a separate demo database, never the real one. Runs are simulated
sample-by-sample (irregular intervals, hills, HR lag and drift) and pushed
through the same metric code real FIT files go through.
"""

from __future__ import annotations

import json
import math
import random
from datetime import date, datetime, timedelta, timezone

from . import runmetrics
from .runmetrics import minetti_cost
from .store import Store

HR_MAX, DAYS = 188, 540


def _simulate_run(rng: random.Random, segments: list[tuple[float, float]], v_thr: float,
                  hr_rest: float, temp: float, drift_per_hour: float, hilly: float,
                  fatigue: float) -> dict:
    keys = ("t", "d", "hr", "v", "cad", "alt", "lat", "lon", "temp")
    s: dict[str, list] = {k: [] for k in keys}
    total = sum(d for d, _ in segments)
    p1, p2, p3 = (rng.uniform(0, 6.28) for _ in range(3))
    alt_at = lambda x: 45 + hilly * (14 * math.sin(x / 720 + p1) + 6 * math.sin(x / 210 + p2)
                                     + 3 * math.sin(x / 95 + p3))
    lat, lon = 32.08 + rng.uniform(-0.01, 0.01), 34.78 + rng.uniform(-0.01, 0.01)
    heading0 = rng.uniform(0, 6.28)
    est_dist = sum(d * i * v_thr for d, i in segments)
    t = dist = 0.0
    hr = hr_rest + 35
    noise = 0.0
    bounds, acc = [], 0.0
    for duration, intensity in segments:
        acc += duration
        bounds.append((acc, intensity))
    seg = 0
    while t < total:
        dt = rng.choice((1, 1, 1, 2, 2, 3, 4))
        t += dt
        while seg < len(bounds) - 1 and t > bounds[seg][0]:
            seg += 1
        intensity = bounds[seg][1]
        grade = (alt_at(dist + 5) - alt_at(dist - 5)) / 10.0
        noise = 0.85 * noise + rng.gauss(0, 0.035)
        effort_v = intensity * v_thr * (1 + noise)  # grade-adjusted speed
        v = max(0.6, effort_v * (minetti_cost(0) / minetti_cost(grade)) ** 0.92)
        dist += v * dt
        target = (hr_rest + (HR_MAX - hr_rest) * min(1.0, 0.88 * intensity * (1 + noise * 0.3))
                  + max(0.0, temp - 14) * 0.45 + fatigue + drift_per_hour * t / 3600.0)
        hr += (target - hr) * (1 - math.exp(-dt / 28.0)) + rng.gauss(0, 0.5)
        heading = heading0 + 6.28 * dist / max(est_dist, 1) + 0.5 * math.sin(dist / 400)
        lat += v * dt * math.cos(heading) / 111_320
        lon += v * dt * math.sin(heading) / (111_320 * math.cos(math.radians(lat)))
        s["t"].append(float(t)); s["d"].append(round(dist, 2)); s["hr"].append(round(min(hr, HR_MAX)))
        s["v"].append(round(v, 3)); s["cad"].append(round(158 + 7.5 * (v - 2.6) + rng.gauss(0, 1.5), 1))
        s["alt"].append(round(alt_at(dist), 1)); s["lat"].append(lat); s["lon"].append(lon)
        s["temp"].append(round(temp + 3))
    return s


def _plan(rng: random.Random, weekday: int, week: int, build: float) -> tuple[str, list[tuple[float, float]]] | None:
    """(name, [(seconds, intensity as a fraction of threshold speed)]) for a day."""
    down = week % 4 == 3  # every fourth week is a recovery week
    scale = (0.72 if down else 1.0) * build
    if weekday in (0, 4):
        return None
    if weekday == 1:
        return "Easy Run", [(rng.uniform(38, 50) * 60 * scale, 0.77)]
    if weekday == 2:
        if down:
            return "Easy Run", [(35 * 60, 0.76)]
        if week % 2:
            reps = [(900, 0.74)] + [(240, 1.07), (150, 0.62)] * 5 + [(600, 0.72)]
            return "Intervals 5x4min", reps
        return "Tempo Run", [(900, 0.74), (1500 * scale, 0.97), (600, 0.72)]
    if weekday == 3:
        return ("Recovery Run", [(rng.uniform(28, 38) * 60, 0.72)]) if rng.random() < 0.8 else None
    if weekday == 5:
        return ("Steady Run", [(rng.uniform(40, 55) * 60 * scale, 0.82)]) if rng.random() < 0.85 else None
    long_minutes = rng.uniform(85, 115) * scale
    return "Long Run", [(long_minutes * 60, 0.76)]


def generate(store: Store, today: date | None = None, seed: int = 7) -> None:
    rng = random.Random(seed)
    today = today or date.today()
    start = today - timedelta(days=DAYS)
    db = store.db
    for table in ("raw", "daily", "activities", "activity_metrics", "state"):
        db.execute(f"DELETE FROM {table}")
    store.set_state("demo", "1")
    store.set_state("last_sync", datetime.now().isoformat(timespec="seconds"))

    sick = {start + timedelta(days=k) for k in range(380, 386)}
    races = {start + timedelta(days=300): ("10K Race", 10000.0, 1.02),
             start + timedelta(days=470): ("Half Marathon", 21097.5, 0.945)}
    atl = ctl = 0.0
    rows: list[tuple[str, str, float]] = []
    activity_id = 9_000_000_000
    weight = 74.5
    prev_sleep = 7.2
    for offset in range(DAYS + 1):
        day = start + timedelta(days=offset)
        progress = offset / DAYS
        week = offset // 7
        v_thr = 3.52 + 0.36 * progress + 0.04 * math.sin(offset / 60)  # threshold speed, m/s
        build = 0.78 + 0.3 * progress
        season = math.cos((day.timetuple().tm_yday - 200) / 365 * 6.28)  # +1 in midsummer
        temp = 19 + 9 * season + rng.gauss(0, 2.5)
        hr_rest_today = 53 - 5 * progress + 0.09 * max(0.0, atl - ctl) + rng.gauss(0, 1.2)
        if day in sick:
            hr_rest_today += 7
        day_load = 0.0

        plan = None if day in sick else _plan(rng, day.weekday(), week, build)
        if day in races:
            name, metres, intensity = races[day]
            plan = name, [(600, 0.72), (metres / (v_thr * intensity), intensity)]
        if plan and day <= today:
            name, segments = plan
            hilly = 2.2 if name == "Long Run" and week % 3 == 0 else 1.0
            streams = _simulate_run(rng, segments, v_thr, hr_rest_today, temp,
                                    drift_per_hour=7.5 - 4.0 * progress, hilly=hilly,
                                    fatigue=0.12 * max(0.0, atl - ctl))
            hour = 6 + rng.random() * 2 if day.weekday() < 5 else 7.5 + rng.random() * 2
            start_local = datetime(day.year, day.month, day.day, int(hour), int(hour % 1 * 60))
            kind = "trail_running" if hilly > 2 else "running"
            metrics, series = runmetrics.compute(
                {"sport": "running", "streams": streams, "session": {}, "laps": []})
            activity_id += 1
            store.upsert_activity({
                "id": activity_id, "start_local": start_local.isoformat(timespec="seconds"),
                "type": kind, "name": name, "distance_m": metrics["dist"],
                "duration_s": metrics["moving_s"], "avg_hr": metrics.get("avg_hr"),
                "max_hr": metrics.get("peak_hr"), "summary": json.dumps({"demo": True}),
            })
            store.set_fit_status(activity_id, "ok")
            store.put_metrics(activity_id, runmetrics.VERSION, metrics, series)
            day_load = sum(d / 60 * (i ** 3.2) * 1.6 for d, i in segments)
        elif day.weekday() == 4 and day not in sick and rng.random() < 0.6:
            # A ride with no stream file: exercises the summary-only path.
            activity_id += 1
            minutes = rng.uniform(45, 80)
            store.upsert_activity({
                "id": activity_id, "start_local": f"{day.isoformat()}T17:30:00", "type": "cycling",
                "name": "Evening Ride", "distance_m": minutes * 60 * 7.2, "duration_s": minutes * 60,
                "avg_hr": 128 + rng.gauss(0, 5), "max_hr": 158, "summary": json.dumps({"demo": True}),
            })
            store.set_fit_status(activity_id, "missing")
            day_load = minutes * 0.6

        ctl += (day_load - ctl) / 42
        atl += (day_load - atl) / 7
        strain = max(0.0, atl - ctl)

        # ---- daily biomarkers ----
        d = day.isoformat()
        sleep_h = max(4.2, rng.gauss(7.25 if day.weekday() < 5 else 7.9, 0.75) - (0.9 if day in sick else 0))
        hrv = 58 + 14 * progress - 0.55 * strain + 2.2 * (prev_sleep - 7.2) + rng.gauss(0, 4)
        if day in sick:
            hrv -= 16
        stress = 31 + 0.35 * strain - 3.0 * (prev_sleep - 7.2) + (14 if day in sick else 0) + rng.gauss(0, 4)
        deep = sleep_h * rng.uniform(0.14, 0.22)
        rem = sleep_h * rng.uniform(0.18, 0.25)
        awake = rng.uniform(0.15, 0.7)
        bed_hour = 23.2 + rng.gauss(0, 0.6) + (0.7 if day.weekday() >= 5 else 0)
        # Garmin's "...TimestampLocal" fields read as wall-clock time when taken as UTC.
        base_ms = datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp() * 1000
        score = max(30, min(98, 52 + 11 * (sleep_h - 6) + 40 * deep / sleep_h - 12 * awake + rng.gauss(0, 4)))
        bb_high = max(35, min(100, 62 + 9 * (sleep_h - 6.5) - 0.5 * strain + rng.gauss(0, 6)))
        weight += rng.gauss(-0.004, 0.12)
        rows += [
            (d, "summary.restingHeartRate", round(hr_rest_today)),
            (d, "hrv.lastNightAvg", round(max(20, hrv))),
            (d, "sleep.sleepTimeSeconds", round(sleep_h * 3600)),
            (d, "sleep.deepSleepSeconds", round(deep * 3600)),
            (d, "sleep.remSleepSeconds", round(rem * 3600)),
            (d, "sleep.lightSleepSeconds", round((sleep_h - deep - rem) * 3600)),
            (d, "sleep.awakeSleepSeconds", round(awake * 3600)),
            (d, "sleep.sleepScores.overall.value", round(score)),
            (d, "sleep.sleepStartTimestampLocal", base_ms + (bed_hour - 24) * 3_600_000),
            (d, "sleep.sleepEndTimestampLocal", base_ms + (bed_hour - 24 + sleep_h + awake) * 3_600_000),
            (d, "sleep.averageRespirationValue", round(13.6 + rng.gauss(0, 0.5) + (1.5 if day in sick else 0), 1)),
            (d, "stress.values.overallStressLevel", round(max(8, stress))),
            (d, "bb.bodyBatteryValuesArray.max", round(bb_high)),
            (d, "bb.bodyBatteryValuesArray.min", round(max(5, bb_high - rng.uniform(45, 70)))),
            (d, "spo2.averageSpO2", round(96 + rng.gauss(0, 0.8))),
            (d, "steps.totalSteps", round(max(1500, 5200 + day_load * 95 + rng.gauss(0, 1500)))),
            (d, "summary.activeKilocalories", round(max(120, 380 + day_load * 9 + rng.gauss(0, 80)))),
            (d, "fitnessage.fitnessAge", round(36 - 3.5 * progress + rng.gauss(0, 0.15), 1)),
        ]
        if day.weekday() in (0, 3):
            rows.append((d, "weight.weight", round(weight * 1000)))
        prev_sleep = sleep_h
    store.put_daily(rows)
    store.commit()
