"""Turn stored data into the dashboard payload.

Training-load and fitness numbers here are computed from heart-rate and pace
samples with published, open formulas (Banister TRIMP, Daniels VDOT, Minetti
grade adjustment). They are NOT Garmin's Training Status / VO2 max values,
which the Personal API does not expose.
"""

from __future__ import annotations

import json
import math
import re
import statistics
from datetime import date, timedelta
from typing import Any

from .runmetrics import BEST_DISTANCES
from .store import Store
from .sync import is_run

DIST = dict(BEST_DISTANCES)

# Canonical health metrics -> candidate Garmin field names, in priority order.
# Field names are matched against whatever the API actually returned, so an
# unexpected response shape degrades to "metric not found" rather than a crash.
CANON: dict[str, dict[str, Any]] = {
    "rhr": {"label": "Resting heart rate", "unit": "bpm", "good": "down", "digits": 0,
            "patterns": [r"^summary\.heartRate\.restingValue$", r"(?<!Avg)restingHeartRate$", r"restingHR$"],
            "avoid": r"SevenDay|7Day|lastSeven"},
    "hrv": {"label": "Overnight HRV", "unit": "ms", "good": "up", "digits": 0,
            "patterns": [r"lastNightAvg$", r"avgOvernightHrv$", r"hrv.*night.*avg", r"hrv.*avg"]},
    "sleep_h": {"label": "Sleep duration", "unit": "h", "good": "up", "digits": 1, "scale": 1 / 3600,
                "patterns": [r"sleepTimeSeconds$", r"totalSleepSeconds$", r"sleepDurationInSeconds$",
                             r"sleep.*totalSleep.*Seconds$"]},
    "deep_h": {"label": "Deep sleep", "unit": "h", "good": "up", "digits": 1, "scale": 1 / 3600,
               "patterns": [r"deepSleepSeconds$", r"deepSleepDurationInSeconds$"]},
    "rem_h": {"label": "REM sleep", "unit": "h", "good": "up", "digits": 1, "scale": 1 / 3600,
              "patterns": [r"remSleepSeconds$", r"remSleepInSeconds$"]},
    "light_h": {"label": "Light sleep", "unit": "h", "good": None, "digits": 1, "scale": 1 / 3600,
                "patterns": [r"lightSleepSeconds$", r"lightSleepDurationInSeconds$"]},
    "awake_h": {"label": "Awake in bed", "unit": "h", "good": "down", "digits": 1, "scale": 1 / 3600,
                "patterns": [r"awakeSleepSeconds$", r"awakeDurationInSeconds$"]},
    "sleep_score": {"label": "Sleep score", "unit": "", "good": "up", "digits": 0,
                    "patterns": [r"sleepScores\.overall\.value$", r"overallSleepScore(\.value)?$",
                                 r"sleepScore$", r"sleep.*overall.*value$"]},
    "stress": {"label": "Average stress", "unit": "", "good": "down", "digits": 0,
               "patterns": [r"overallStressLevel$", r"averageStressLevel$", r"avgStressLevel$",
                            r"stress.*(average|avg|overall)"]},
    "bb_high": {"label": "Body Battery high", "unit": "", "good": "up", "digits": 0,
                "patterns": [r"^summary\.bodyBattery\.maxValue$", r"bodyBattery.*(highest|max)\w*$",
                             r"^bb\..*\.max$"]},
    "bb_low": {"label": "Body Battery low", "unit": "", "good": "up", "digits": 0,
               "patterns": [r"^summary\.bodyBattery\.minValue$", r"bodyBattery.*(lowest|min)\w*$",
                            r"^bb\..*\.min$"]},
    "spo2": {"label": "Blood oxygen (SpO2)", "unit": "%", "good": "up", "digits": 0,
             "patterns": [r"^sleep\.averageSpO2Value$", r"pulseOx\.avgValue$", r"avgSleepSpO2$",
                          r"averageSpO2(Value)?$"]},
    "resp": {"label": "Sleep respiration", "unit": "br/min", "good": None, "digits": 1,
             "patterns": [r"avgSleepRespirationValue$", r"averageRespirationValue$",
                          r"avgWakingRespirationValue$", r"respiration.*av"]},
    "steps": {"label": "Steps", "unit": "", "good": "up", "digits": 0,
              "patterns": [r"totalSteps$", r"movement\.steps$", r"\.steps$"]},
    "active_kcal": {"label": "Active calories", "unit": "kcal", "good": None, "digits": 0,
                    "patterns": [r"calories\.burnedActive$", r"activeKilocalories$", r"activeCalories$"]},
    "weight": {"label": "Weight", "unit": "kg", "good": None, "digits": 1,
               "patterns": [r"^weight\..*weight$", r"\.weight$"], "weight": True},
    "fitness_age": {"label": "Fitness age", "unit": "yr", "good": "down", "digits": 1,
                    "patterns": [r"\.fitnessAge$"]},
    "sleep_start": {"label": "Bedtime", "unit": "clock", "good": None, "digits": 2,
                    "patterns": [r"sleepStartTimestampLocal$"], "clock": True},
    "sleep_end": {"label": "Wake time", "unit": "clock", "good": None, "digits": 2,
                  "patterns": [r"sleepEndTimestampLocal$"], "clock": True},
}


# ---- small helpers ------------------------------------------------------
def _day(text: str) -> date:
    return date.fromisoformat(text[:10])


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _r(value: float | None, digits: int = 1) -> float | None:
    return None if value is None or math.isnan(value) else round(value, digits)


def trailing(series: dict[date, float], day: date, days: int, include_today: bool = True) -> list[float]:
    start = 0 if include_today else 1
    return [series[day - timedelta(days=k)] for k in range(start, days + start)
            if (day - timedelta(days=k)) in series]


def pearson(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    if n < 3:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    if sxx <= 0 or syy <= 0:
        return None
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / math.sqrt(sxx * syy)


def vdot(dist_m: float, secs: float) -> float:
    """Daniels-Gilbert VDOT for a performance."""
    minutes = secs / 60.0
    v = dist_m / minutes
    vo2 = -4.60 + 0.182258 * v + 0.000104 * v * v
    pct = 0.8 + 0.1894393 * math.exp(-0.012778 * minutes) + 0.2989558 * math.exp(-0.1932605 * minutes)
    return vo2 / pct


def predict_time(vd: float, dist_m: float) -> float:
    lo, hi = dist_m / 9.0, dist_m / 1.0
    for _ in range(60):
        mid = (lo + hi) / 2
        if vdot(dist_m, mid) > vd:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def _find(obj: Any, pattern: str, want: type | tuple = (int, float)) -> Any:
    """First value anywhere in a JSON blob whose key matches `pattern`."""
    rx = re.compile(pattern, re.I)
    stack = [obj]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            for key, value in cur.items():
                if rx.search(str(key)) and isinstance(value, want) and not isinstance(value, bool):
                    return value
                stack.append(value)
        elif isinstance(cur, list):
            stack.extend(cur)
    return None


# ---- health metric resolution -------------------------------------------
def resolve_health(store: Store) -> tuple[dict[str, dict[date, float]], dict[str, str | None]]:
    catalog = store.metric_catalog()
    mapping: dict[str, str | None] = {}
    series: dict[str, dict[date, float]] = {}
    for name, spec in CANON.items():
        chosen = None
        avoid = re.compile(spec["avoid"]) if spec.get("avoid") else None
        for pattern in spec["patterns"]:
            rx = re.compile(pattern, re.I)
            hits = [c for c in catalog if rx.search(c["metric"]) and not (avoid and avoid.search(c["metric"]))]
            if hits:
                chosen = max(hits, key=lambda c: c["n"])["metric"]
                break
        mapping[name] = chosen
        if not chosen:
            continue
        scale = spec.get("scale", 1.0)
        out: dict[date, float] = {}
        for day, value in store.metric_series(chosen):
            if spec.get("clock"):
                # Local-time epoch milliseconds -> hour of day (bedtimes after midnight stay > 24).
                seconds = value / 1000.0 if value > 1e11 else value
                hour = (seconds % 86400) / 3600.0
                if name == "sleep_start" and hour < 12:
                    hour += 24
                out[_day(day)] = hour
            elif spec.get("weight"):
                out[_day(day)] = value / 1000.0 if value > 1000 else value
            elif value > 0 or name in ("awake_h",):
                out[_day(day)] = value * scale
        if out:
            series[name] = out
    return series, mapping


# ---- athlete parameters -------------------------------------------------
def athlete_params(store: Store, runs: list[dict], health: dict[str, dict[date, float]],
                   today: date) -> dict:
    zones_raw = store.get_raw("hr_zones", "current")
    profile = store.get_raw("profile", "current")
    notes = []

    zone_rec = None
    if isinstance(zones_raw, list):
        candidates = [z for z in zones_raw if isinstance(z, dict) and "zone1Floor" in z]
        running = [z for z in candidates if "RUN" in str(z.get("sport", "")).upper()]
        zone_rec = (running or candidates or [None])[0]
    elif isinstance(zones_raw, dict):
        zone_rec = zones_raw if "zone1Floor" in zones_raw else None

    peaks = [r["peak_hr"] for r in runs if r.get("peak_hr") and (today - r["day"]).days <= 730]
    observed_max = max(peaks) if peaks else None
    hr_max = None
    if zone_rec and zone_rec.get("maxHeartRateUsed"):
        hr_max = float(zone_rec["maxHeartRateUsed"])
        notes.append("Max HR from your Garmin heart-rate zone settings.")
    if observed_max and (hr_max is None or observed_max > hr_max):
        hr_max = float(observed_max)
        notes.append("Max HR is the highest 10-second peak seen in your runs over the last 2 years.")
    if hr_max is None:
        hr_max = 190.0
        notes.append("Max HR unknown, assumed 190 bpm until runs with heart rate are synced.")

    rhr_series = health.get("rhr", {})
    recent_rhr = trailing(rhr_series, max(rhr_series) if rhr_series else today, 28)
    hr_rest = statistics.median(recent_rhr) if recent_rhr else 55.0
    if not recent_rhr:
        notes.append("Resting HR unknown, assumed 55 bpm.")

    if zone_rec:
        floors = [float(zone_rec[f"zone{i}Floor"]) for i in range(1, 6)]
        zone_source = "Garmin zone settings"
    else:
        floors = [round(hr_max * p) for p in (0.5, 0.6, 0.7, 0.8, 0.9)]
        zone_source = "50/60/70/80/90% of max HR"
    gender = _find(profile, r"gender", str) if profile else None
    # Physiological intensity domains, independent of how the watch's zones are set up.
    # LT2 (threshold) is Garmin's lactate-threshold HR when the watch has one, else ~89% of
    # max; LT1 (the top of truly easy running) is taken as 90% of LT2.
    lthr = zone_rec.get("lactateThresholdHeartRateUsed") if zone_rec else None
    lt2 = float(lthr) if lthr else 0.89 * hr_max
    return {
        "lt1": round(0.90 * lt2), "lt2": round(lt2),
        "lt_source": "Garmin lactate threshold" if lthr else "estimated from max HR",
        "hr_max": round(hr_max), "hr_rest": round(hr_rest), "zone_floors": floors,
        "zone_source": zone_source, "female": str(gender).upper().startswith("F"),
        "lthr": zone_rec.get("lactateThresholdHeartRateUsed") if zone_rec else None,
        "notes": notes,
    }


def trimp_hist(hist: dict[str, float], p: dict) -> float:
    span = max(p["hr_max"] - p["hr_rest"], 1)
    a, b = (0.86, 1.67) if p["female"] else (0.64, 1.92)
    total = 0.0
    for bpm, secs in hist.items():
        x = min(max((int(bpm) - p["hr_rest"]) / span, 0.0), 1.0)
        total += secs / 60.0 * x * a * math.exp(b * x)
    return total


def zone_secs(hist: dict[str, float], floors: list[float]) -> list[float]:
    out = [0.0] * 5
    for bpm, secs in hist.items():
        zone = sum(1 for f in floors if int(bpm) >= f)
        out[max(zone, 1) - 1] += secs
    return out


def domain_secs(hist: dict[str, float], p: dict) -> list[float]:
    """Seconds spent [easy, moderate, hard]: below LT1, between, at or above LT2."""
    out = [0.0, 0.0, 0.0]
    for bpm, secs in hist.items():
        out[0 if int(bpm) < p["lt1"] else 1 if int(bpm) < p["lt2"] else 2] += secs
    return out


# ---- activities ---------------------------------------------------------
def load_activities(store: Store) -> list[dict]:
    metrics = store.all_metrics()
    out = []
    for row in store.activities():
        if not row["start_local"]:
            continue
        m = metrics.get(row["id"], {})
        summary = json.loads(row["summary"]) if row["summary"] else {}

        def g(key: str, scale: float = 1.0) -> float | None:
            value = summary.get(key)
            ok = isinstance(value, (int, float)) and not isinstance(value, bool)
            return value * scale if ok else None

        garmin_zones = [g(f"hrTimeInZone_{i}") or 0.0 for i in range(1, 6)]
        dist = m.get("dist") or row["distance_m"] or 0.0
        moving = m.get("moving_s") or row["duration_s"] or 0.0
        out.append({
            "id": row["id"], "day": _day(row["start_local"]), "start": row["start_local"],
            "type": row["type"] or "unknown", "name": row["name"] or "",
            "run": is_run(row["type"]), "has_fit": bool(m.get("hr_hist")),
            "dist": dist, "moving_s": moving,
            "avg_v": m.get("avg_v") or (dist / moving if dist and moving else None),
            "gap_v": m.get("gap_v"), "avg_hr": m.get("avg_hr") or row["avg_hr"],
            "peak_hr": m.get("peak_hr") or row["max_hr"],
            "hist": m.get("hr_hist"), "ef": m.get("ef"), "steady_hr": m.get("steady_hr"),
            "steady_gap_v": m.get("steady_gap_v"), "decoupling": m.get("decoupling"),
            "pace_cv": m.get("pace_cv"),
            "avg_cad": m.get("avg_cad") or g("averageRunningCadenceInStepsPerMinute"),
            # Garmin reports stride length and vertical oscillation in cm; files use m and mm.
            "stride_m": m.get("stride_m") or g("avgStrideLength", 0.01),
            "ascent": m.get("ascent") if m.get("ascent") is not None else g("elevationGain"),
            "best": m.get("best") or {}, "avg_temp": m.get("avg_temp"),
            "avg_gct": m.get("avg_gct") or g("avgGroundContactTime"),
            "avg_vo": m.get("avg_vo") or g("avgVerticalOscillation", 10.0),
            "avg_vr": m.get("avg_vr") or g("avgVerticalRatio"),
            "avg_power": m.get("avg_power") or g("avgPower"),
            "te": g("aerobicTrainingEffect") or m.get("total_training_effect"),
            "te_anaerobic": g("anaerobicTrainingEffect"),
            "garmin_load": g("activityTrainingLoad"),
            "garmin_zones": garmin_zones if sum(garmin_zones) > 0 else None,
            "garmin_vo2": g("vO2MaxValue"),
        })
    return out


def enrich(acts: list[dict], p: dict) -> None:
    for a in acts:
        if a["hist"]:
            a["trimp"] = trimp_hist(a["hist"], p)
            a["zones"] = zone_secs(a["hist"], p["zone_floors"])
            a["dom"] = domain_secs(a["hist"], p)
        elif a["avg_hr"] and a["moving_s"]:
            a["trimp"] = trimp_hist({str(int(a["avg_hr"])): a["moving_s"]}, p)
            a["zones"] = a["garmin_zones"] or zone_secs(
                {str(int(a["avg_hr"])): a["moving_s"]}, p["zone_floors"])
            a["dom"] = domain_secs({str(int(a["avg_hr"])): a["moving_s"]}, p)
        else:
            a["trimp"], a["zones"], a["dom"] = 0.0, [0.0] * 5, [0.0] * 3
        best_vdot = None
        for label, secs in a["best"].items():
            if DIST[label] >= 1500 and secs >= 210:
                value = vdot(DIST[label], secs)
                if best_vdot is None or value > best_vdot:
                    best_vdot = value
        a["vdot"] = best_vdot
        # "Steady" runs are the ones whose pace/HR ratio says something about fitness.
        a["steady"] = bool(a["run"] and a["ef"] and a["moving_s"] >= 1200
                           and (a["pace_cv"] is None or a["pace_cv"] < 8))


# ---- load model ---------------------------------------------------------
def load_model(acts: list[dict], today: date) -> dict:
    if not acts:
        return {"days": [], "load": [], "ctl": [], "atl": [], "tsb": [], "acwr": []}
    by_day: dict[date, float] = {}
    for a in acts:
        by_day[a["day"]] = by_day.get(a["day"], 0.0) + a["trimp"]
    first = min(by_day)
    days, load, ctl_s, atl_s, tsb_s, acwr_s = [], [], [], [], [], []
    ctl = atl = 0.0
    window: list[float] = []
    cur = first
    while cur <= today:
        value = by_day.get(cur, 0.0)
        tsb_s.append(round(ctl - atl, 1))  # form going into the day
        ctl += (value - ctl) / 42.0
        atl += (value - atl) / 7.0
        window.append(value)
        acute = sum(window[-7:]) / 7.0
        chronic = sum(window[-28:]) / 28.0
        acwr_s.append(round(acute / chronic, 2) if len(window) >= 28 and chronic > 1 else None)
        days.append(cur.isoformat())
        load.append(round(value, 1))
        ctl_s.append(round(ctl, 1))
        atl_s.append(round(atl, 1))
        cur += timedelta(days=1)
    last7 = window[-7:]
    monotony = None
    if len(last7) == 7 and statistics.pstdev(last7) > 0:
        monotony = statistics.mean(last7) / statistics.pstdev(last7)
    return {"days": days, "load": load, "ctl": ctl_s, "atl": atl_s, "tsb": tsb_s, "acwr": acwr_s,
            "monotony": _r(monotony, 2), "week_load": round(sum(last7), 0),
            "strain": _r(sum(last7) * monotony, 0) if monotony else None}


def weekly(acts: list[dict], today: date) -> list[dict]:
    if not acts:
        return []
    monday = lambda d: d - timedelta(days=d.weekday())
    weeks: dict[date, dict] = {}
    cur, last = monday(min(a["day"] for a in acts)), monday(today)
    while cur <= last:
        weeks[cur] = {"week": cur.isoformat(), "dist": 0.0, "time": 0.0, "runs": 0, "ascent": 0.0,
                      "long": 0.0, "zones": [0.0] * 5, "load": 0.0, "run_load": 0.0, "other_time": 0.0}
        cur += timedelta(days=7)
    for a in acts:
        w = weeks[monday(a["day"])]
        w["load"] += a["trimp"]
        if a["run"]:
            w["dist"] += a["dist"]
            w["time"] += a["moving_s"]
            w["runs"] += 1
            w["ascent"] += a["ascent"] or 0.0
            w["long"] = max(w["long"], a["dist"])
            w["run_load"] += a["trimp"]
            w["zones"] = [x + y for x, y in zip(w["zones"], a["zones"])]
        else:
            w["other_time"] += a["moving_s"]
    out = []
    for w in weeks.values():
        w.update({k: round(w[k], 1) for k in ("dist", "time", "ascent", "long", "load", "run_load", "other_time")})
        w["zones"] = [round(z) for z in w["zones"]]
        out.append(w)
    return out


# ---- running fitness ----------------------------------------------------
def fitness(runs: list[dict], today: date) -> dict:
    steady = [r for r in runs if r["steady"]]
    ef_points = []
    for r in steady:
        window = [x["ef"] for x in steady if 0 <= (r["day"] - x["day"]).days < 42]
        ef_points.append({"date": r["day"].isoformat(), "id": r["id"], "ef": r["ef"],
                          "hr": r["steady_hr"], "v": r["steady_gap_v"],
                          "trend": round(statistics.median(window), 4) if len(window) >= 3 else None})

    vdot_points = [{"date": r["day"].isoformat(), "id": r["id"], "vdot": round(r["vdot"], 1)}
                   for r in runs if r["vdot"]]
    vdot_trend = []
    if vdot_points:
        cur = min(r["day"] for r in runs if r["vdot"])
        while cur <= today:
            window = [r["vdot"] for r in runs if r["vdot"] and 0 <= (cur - r["day"]).days < 90]
            vdot_trend.append([cur.isoformat(), round(max(window), 1) if window else None])
            cur += timedelta(days=7)
        window = [r["vdot"] for r in runs if r["vdot"] and 0 <= (today - r["day"]).days < 90]
        vdot_trend.append([today.isoformat(), round(max(window), 1) if window else None])

    def best_in(days: int | None) -> float | None:
        values = [r["vdot"] for r in runs if r["vdot"] and (days is None or (today - r["day"]).days < days)]
        return max(values) if values else None

    current, window_days = best_in(90), 90
    if current is None:
        current, window_days = best_in(180), 180
    predictions = []
    if current:
        for label in ("5k", "10k", "HM", "M"):
            predictions.append({"label": label, "secs": round(predict_time(current, DIST[label]))})

    decoupling = [{"date": r["day"].isoformat(), "id": r["id"], "value": r["decoupling"],
                   "mins": round(r["moving_s"] / 60)}
                  for r in steady if r["decoupling"] is not None and r["moving_s"] >= 2700]

    # Critical speed: the slope of distance against time across recent best efforts.
    recent_best: dict[str, float] = {}
    for r in runs:
        if (today - r["day"]).days < 90:
            for label, secs in r["best"].items():
                if 120 <= secs <= 2400 and (label not in recent_best or secs < recent_best[label]):
                    recent_best[label] = secs
    critical = None
    if len(recent_best) >= 3:
        ts = list(recent_best.values())
        ds = [DIST[k] for k in recent_best]
        mt, md = sum(ts) / len(ts), sum(ds) / len(ds)
        sxx = sum((t - mt) ** 2 for t in ts)
        if sxx > 0:
            slope = sum((t - mt) * (d - md) for t, d in zip(ts, ds)) / sxx
            intercept = md - slope * mt
            r = pearson(ts, ds)
            critical = {"cs": round(slope, 3), "dprime": round(intercept), "n": len(ts),
                        "r2": round(r * r, 4) if r else None,
                        "valid": bool(0 < intercept < 600 and 2 < slope < 7),
                        "points": [[k, v] for k, v in recent_best.items()]}

    garmin_vo2 = [[r["day"].isoformat(), r["garmin_vo2"]] for r in runs if r["garmin_vo2"]]
    return {"ef": ef_points, "vdot": vdot_points, "vdot_trend": vdot_trend,
            "vdot_now": _r(current, 1), "vdot_window": window_days, "predictions": predictions,
            "decoupling": decoupling, "critical": critical, "garmin_vo2": garmin_vo2}


def best_efforts(runs: list[dict], today: date) -> dict:
    table, efforts = [], {}
    for label, metres in BEST_DISTANCES:
        rows = sorted(([r["day"], r["best"][label], r["id"]] for r in runs if label in r["best"]),
                      key=lambda x: x[0])
        if not rows:
            continue
        efforts[label] = [[d.isoformat(), secs, rid] for d, secs, rid in rows]

        def pick(days: int | None):
            sub = [x for x in rows if days is None or (today - x[0]).days < days]
            if not sub:
                return None
            d, secs, rid = min(sub, key=lambda x: x[1])
            return {"secs": secs, "date": d.isoformat(), "id": rid}

        table.append({"label": label, "m": metres, "all": pick(None), "y1": pick(365), "d90": pick(90)})
    return {"table": table, "efforts": efforts}


# ---- health -------------------------------------------------------------
def health_payload(health: dict[str, dict[date, float]], today: date) -> dict:
    out = {}
    for name, series in health.items():
        spec = CANON[name]
        days = sorted(series)
        values, avg7, base, lo, hi = [], [], [], [], []
        # Metrics logged only now and then (weight) cannot meet a daily-data threshold.
        sparse = len(days) < 0.5 * ((days[-1] - days[0]).days + 1)
        need7, need28 = (1, 3) if sparse else (3, 10)
        for d in days:
            values.append(_r(series[d], 2))
            w7 = trailing(series, d, 7)
            w28 = trailing(series, d, 28, include_today=False)
            avg7.append(_r(_mean(w7), 2) if len(w7) >= need7 else None)
            if len(w28) >= need28:
                m, sd = statistics.mean(w28), statistics.pstdev(w28)
                base.append(_r(m, 2)); lo.append(_r(m - sd, 2)); hi.append(_r(m + sd, 2))
            else:
                base.append(None); lo.append(None); hi.append(None)
        last = days[-1]
        out[name] = {
            "label": spec["label"], "unit": spec["unit"], "good": spec["good"], "digits": spec["digits"],
            "dates": [d.isoformat() for d in days], "values": values, "avg7": avg7,
            "base": base, "lo": lo, "hi": hi, "last_date": last.isoformat(),
            "latest": values[-1], "latest_avg7": avg7[-1], "latest_base": base[-1],
            "stale_days": (today - last).days,
        }
    return out


def recovery_signal(health: dict[str, dict[date, float]], load: dict, today: date) -> list[dict]:
    """Daily z-score blend of resting HR, HRV, sleep and form. A heuristic, not a diagnosis."""
    tsb = {_day(d): v for d, v in zip(load.get("days", []), load.get("tsb", []))}
    out = []
    for offset in range(120, -1, -1):
        day = today - timedelta(days=offset)
        parts = {}
        for name, sign in (("rhr", -1), ("hrv", 1), ("sleep_h", 1)):
            series = health.get(name)
            if not series or day not in series:
                continue
            base = trailing(series, day, 28, include_today=False)
            if len(base) < 10:
                continue
            sd = statistics.pstdev(base)
            if sd > 0:
                parts[name] = max(-3.0, min(3.0, sign * (series[day] - statistics.mean(base)) / sd))
        if day in tsb:
            parts["form"] = max(-3.0, min(3.0, tsb[day] / 15.0))
        biomarkers = [k for k in parts if k != "form"]
        if not biomarkers:
            continue
        score = 50 + 15 * sum(parts.values()) / len(parts)
        out.append({"date": day.isoformat(), "score": round(max(0, min(100, score))),
                    "parts": {k: round(v, 2) for k, v in parts.items()}})
    return out


def correlations(health: dict[str, dict[date, float]], acts: list[dict], load: dict) -> list[dict]:
    """How day-to-day swings relate. Each biomarker is expressed as its deviation from
    its own trailing 28-day mean, so slow fitness trends do not fake a correlation."""
    def deviation(series: dict[date, float] | None) -> dict[date, float]:
        if not series:
            return {}
        out = {}
        for d in series:
            base = trailing(series, d, 28, include_today=False)
            if len(base) >= 10:
                out[d] = series[d] - statistics.mean(base)
        return out

    ef_by_day: dict[date, list[float]] = {}
    for a in acts:
        if a.get("steady"):
            ef_by_day.setdefault(a["day"], []).append(a["ef"])
    # Efficiency is sparse (run days only): baseline over the previous 42 calendar days.
    ef_raw = {d: sum(v) / len(v) for d, v in ef_by_day.items()}
    ef = {}
    for d in ef_raw:
        base = [ef_raw[x] for x in ef_raw if 0 < (d - x).days <= 42]
        if len(base) >= 4:
            ef[d] = ef_raw[d] - statistics.mean(base)

    dev = {k: deviation(health.get(k)) for k in ("rhr", "hrv", "sleep_h", "stress", "sleep_score")}
    load_by_day = {_day(d): v for d, v in zip(load.get("days", []), load.get("load", []))}
    pairs = [
        ("Sleep last night", "Run efficiency that day", dev["sleep_h"], ef, 0, "up"),
        ("Morning resting HR", "Run efficiency that day", dev["rhr"], ef, 0, "down"),
        ("Overnight HRV", "Run efficiency that day", dev["hrv"], ef, 0, "up"),
        ("Training load", "Next-morning resting HR", load_by_day, dev["rhr"], 1, None),
        ("Training load", "Next-night HRV", load_by_day, dev["hrv"], 1, None),
        ("Training load", "Sleep that night", load_by_day, dev["sleep_h"], 1, None),
        ("Daytime stress", "Sleep score that night", dev["stress"], dev["sleep_score"], 1, None),
        ("Sleep last night", "Stress that day", dev["sleep_h"], dev["stress"], 0, None),
    ]
    out = []
    for x_name, y_name, xs, ys, lag, _ in pairs:
        xv, yv = [], []
        for d, x in xs.items():
            y = ys.get(d + timedelta(days=lag))
            if y is not None:
                xv.append(x); yv.append(y)
        r = pearson(xv, yv)
        if r is not None and len(xv) >= 20:
            out.append({"x": x_name, "y": y_name, "r": round(r, 2), "n": len(xv)})
    return out


# ---- insights -----------------------------------------------------------
def fmt_pace(v: float | None) -> str:
    if not v:
        return "-"
    secs = 1000.0 / v
    return f"{int(secs // 60)}:{int(secs % 60):02d}/km"


def fmt_time(secs: float) -> str:
    secs = int(round(secs))
    h, m, s = secs // 3600, (secs % 3600) // 60, secs % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def insights(runs: list[dict], weeks: list[dict], load: dict, fit: dict, best: dict,
             health: dict[str, dict[date, float]], corr: list[dict], today: date,
             params: dict) -> list[dict]:
    out: list[dict] = []
    add = lambda level, area, title, detail: out.append(
        {"level": level, "area": area, "title": title, "detail": detail})

    # Load
    if load["days"]:
        acwr, tsb, ctl = load["acwr"][-1], load["tsb"][-1], load["ctl"][-1]
        if acwr is not None:
            if acwr > 1.5:
                add("bad", "Load", f"Load spike: last 7 days are {acwr:.2f}x your 4-week norm",
                    "Ratios above about 1.5 are where injury risk climbs in most load studies. "
                    "Hold or trim volume for a few days rather than adding more.")
            elif acwr > 1.3:
                add("warn", "Load", f"Load is ramping: {acwr:.2f}x your 4-week norm",
                    "Still workable, but this is the top of the range usually considered safe (0.8-1.3).")
            elif acwr < 0.8:
                add("info", "Load", f"Load is light: {acwr:.2f}x your 4-week norm",
                    "Fine for a taper or recovery week; sustained for several weeks it means fitness is eroding.")
            else:
                add("good", "Load", f"Load is in the steady range ({acwr:.2f}x your 4-week norm)",
                    "Acute load is tracking chronic load within the 0.8-1.3 band.")
        if len(load["ctl"]) > 42:
            change = ctl - load["ctl"][-43]
            ramp = (ctl - load["ctl"][-8]) if len(load["ctl"]) > 8 else 0
            direction = "up" if change > 0 else "down"
            add("good" if change > 1 else "info", "Load",
                "Fitness (chronic load) is flat over 6 weeks" if abs(change) < 1 else
                f"Fitness (chronic load) is {direction} {abs(change):.0f} points over 6 weeks",
                f"Now {ctl:.0f}; form is {tsb:+.0f} "
                f"({'fresh' if tsb > 5 else 'fatigued' if tsb < -15 else 'neutral'}). "
                f"Last 7 days moved fitness by {ramp:+.1f}.")
            if ramp > 6:
                add("warn", "Load", f"Fitness is rising fast ({ramp:+.1f} points this week)",
                    "A ramp above roughly 5-7 points a week is hard to sustain.")
        if load.get("monotony") and load["monotony"] > 2:
            add("warn", "Load", f"Training is monotonous (index {load['monotony']:.1f})",
                "Every day looks alike. Mixing genuinely easy days with harder ones lowers strain "
                "for the same total load.")

    # Volume
    full = [w for w in weeks[:-1]]
    if len(full) >= 5:
        last, prior = full[-1], full[-5:-1]
        avg = sum(w["dist"] for w in prior) / 4
        if avg > 5000 and last["dist"] > avg * 1.3:
            add("warn", "Volume",
                f"Last week was {last['dist'] / 1000:.0f} km, {(last['dist'] / avg - 1) * 100:.0f}% above your 4-week average",
                f"The four weeks before averaged {avg / 1000:.0f} km.")
        if last["dist"] > 15000 and last["long"] / last["dist"] > 0.4:
            add("info", "Volume",
                f"Long run was {last['long'] / last['dist'] * 100:.0f}% of last week's distance",
                "A common guideline keeps the long run under about a third of weekly volume.")
        recent = full[-8:]
        per_week = sum(w["runs"] for w in recent) / len(recent)
        zero = sum(1 for w in recent if w["runs"] == 0)
        add("good" if per_week >= 3 and zero == 0 else "info", "Volume",
            f"Averaging {per_week:.1f} runs and {sum(w['dist'] for w in recent) / len(recent) / 1000:.0f} km a week over 8 weeks",
            f"{zero} of those weeks had no runs." if zero else "No missed weeks in that span.")

    # Intensity distribution
    recent_runs = [r for r in runs if (today - r["day"]).days < 28 and sum(r["dom"]) > 0]
    if len(recent_runs) >= 4:
        dom = [sum(r["dom"][i] for r in recent_runs) for i in range(3)]
        total = sum(dom)
        easy, mid, hard = dom[0] / total, dom[1] / total, dom[2] / total
        text = (f"Last 4 weeks of running time: {easy * 100:.0f}% easy (under {params['lt1']} bpm), "
                f"{mid * 100:.0f}% moderate, {hard * 100:.0f}% hard (over {params['lt2']} bpm)")
        if mid > 0.30:
            add("warn", "Intensity", "A lot of running in the moderate middle", text +
                ". Much of your running is too hard to be easy and too easy to be hard. "
                "Slowing the easy days usually frees up quality for the hard ones.")
        elif easy >= 0.75:
            add("good", "Intensity", "Intensity mix is polarised", text + ".")
        else:
            add("info", "Intensity", "Intensity mix", text + ".")

    # Aerobic efficiency
    ef = fit["ef"]
    recent_ef = [p["ef"] for p in ef if (today - _day(p["date"])).days < 42]
    prior_ef = [p["ef"] for p in ef if 42 <= (today - _day(p["date"])).days < 84]
    if len(recent_ef) >= 4 and len(prior_ef) >= 4:
        a, b = statistics.median(recent_ef), statistics.median(prior_ef)
        change = (a - b) / b * 100
        level = "good" if change > 1.5 else "warn" if change < -2.5 else "info"
        add(level, "Fitness",
            f"Aerobic efficiency is {'up' if change > 0 else 'down'} {abs(change):.1f}% versus the prior 6 weeks",
            f"You cover {a:.2f} m per heartbeat on steady runs, against {b:.2f} m before "
            f"(grade-adjusted). Heat, fatigue and terrain move this too.")
    long_dec = [d for d in fit["decoupling"] if (today - _day(d["date"])).days < 60]
    if len(long_dec) >= 2:
        med = statistics.median(d["value"] for d in long_dec)
        if med > 5:
            add("warn", "Fitness", f"Heart rate drifts on long runs (median decoupling {med:.1f}%)",
                "Pace-to-heart-rate falls more than 5% from the first half to the second, which points "
                "to aerobic endurance (or fuelling and heat) as the limiter over distance.")
        else:
            add("good", "Fitness", f"Long runs stay coupled (median decoupling {med:.1f}%)",
                "Under 5% means pace and heart rate hold together across the run.")
    if fit["vdot_now"] and fit["predictions"]:
        p = {x["label"]: x["secs"] for x in fit["predictions"]}
        add("info", "Fitness", f"Demonstrated fitness: VDOT {fit['vdot_now']:.1f}",
            f"From your best efforts in the last {fit['vdot_window']} days. Equivalent race times: "
            f"5k {fmt_time(p['5k'])}, 10k {fmt_time(p['10k'])}, half {fmt_time(p['HM'])}, "
            f"marathon {fmt_time(p['M'])}. Training runs understate race ability, and the longer "
            "predictions assume the mileage to back them up.")
    for row in best["table"]:
        top = row["all"]
        if top and (today - _day(top["date"])).days <= 30 and len(best["efforts"][row["label"]]) >= 5:
            add("good", "Fitness", f"New best {row['label']}: {fmt_time(top['secs'])}",
                f"Set on {top['date']}, your fastest {row['label']} in the synced history.")

    # Biomarkers
    rhr = health.get("rhr")
    if rhr:
        last = max(rhr)
        base = trailing(rhr, last, 28, include_today=False)
        recent = trailing(rhr, last, 3)
        if len(base) >= 10 and recent and (today - last).days <= 3:
            mean, cur = statistics.mean(base), statistics.mean(recent)
            if cur - mean >= 3:
                add("warn", "Recovery", f"Resting HR is elevated: {cur:.0f} bpm vs a {mean:.0f} baseline",
                    "A sustained rise of 3+ bpm commonly accompanies accumulated fatigue, poor sleep, "
                    "illness coming on, heat or alcohol. Worth an easier day if it matches how you feel.")
            elif mean - cur >= 2:
                add("good", "Recovery", f"Resting HR is below baseline: {cur:.0f} bpm vs {mean:.0f}",
                    "Usually a sign you are absorbing training well.")
    hrv = health.get("hrv")
    if hrv:
        last = max(hrv)
        base = trailing(hrv, last, 28, include_today=False)
        recent = trailing(hrv, last, 3)
        if len(base) >= 10 and recent and (today - last).days <= 3:
            mean, sd, cur = statistics.mean(base), statistics.pstdev(base), statistics.mean(recent)
            if sd > 0 and cur < mean - sd:
                add("warn", "Recovery", f"HRV is below your normal range: {cur:.0f} ms vs {mean:.0f}",
                    "More than one standard deviation under the 4-week mean for 3 days.")
            elif sd > 0 and cur > mean + sd:
                add("info", "Recovery", f"HRV is above your normal range: {cur:.0f} ms vs {mean:.0f}", "")
    sleep = health.get("sleep_h")
    if sleep:
        last = max(sleep)
        week, month = trailing(sleep, last, 7), trailing(sleep, last, 28)
        if len(week) >= 4 and len(month) >= 14:
            a, b = statistics.mean(week), statistics.mean(month)
            short = sum(1 for v in week if v < 6)
            if a < 6.5 or short >= 3:
                add("warn", "Sleep", f"Sleep is short: {a:.1f} h a night this week",
                    f"{short} nights under 6 hours; your 4-week average is {b:.1f} h.")
            elif a - b <= -0.5:
                add("info", "Sleep", f"Sleeping {b - a:.1f} h less than your 4-week average",
                    f"{a:.1f} h this week against {b:.1f} h.")
            else:
                add("good", "Sleep", f"Sleep is holding at {a:.1f} h a night", f"4-week average {b:.1f} h.")
    bedtime = health.get("sleep_start")
    if bedtime:
        recent = trailing(bedtime, max(bedtime), 28)
        if len(recent) >= 14:
            sd = statistics.pstdev(recent) * 60
            if sd > 60:
                add("info", "Sleep", f"Bedtime varies by about {sd:.0f} minutes night to night",
                    "Irregular timing is linked to poorer sleep quality independent of duration.")
    for c in corr:
        if abs(c["r"]) >= 0.3:
            add("info", "Patterns", f"{c['x']} tracks {c['y'].lower()} (r = {c['r']:+.2f})",
                f"Across {c['n']} days, relative to your own rolling baseline. "
                "A correlation in your own data, not proof of cause.")
    order = {"bad": 0, "warn": 1, "good": 2, "info": 3}
    out.sort(key=lambda i: order[i["level"]])
    return out


# ---- assembly -----------------------------------------------------------
def run_row(a: dict) -> dict:
    return {
        "id": a["id"], "date": a["start"], "name": a["name"], "type": a["type"],
        "dist": round(a["dist"]), "moving_s": round(a["moving_s"]), "avg_v": _r(a["avg_v"], 3),
        "gap_v": _r(a["gap_v"], 3), "avg_hr": _r(a["avg_hr"], 0), "peak_hr": a["peak_hr"],
        "ef": _r(a["ef"], 3), "decoupling": a["decoupling"] if a["moving_s"] >= 2700 else None,
        "avg_cad": a["avg_cad"], "stride_m": a["stride_m"], "ascent": _r(a["ascent"], 0),
        "trimp": round(a["trimp"]), "vdot": _r(a["vdot"], 1), "temp": a["avg_temp"],
        "te": _r(a["te"], 1), "zones": [round(z) for z in a["zones"]],
        "dom": [round(z) for z in a["dom"]], "steady": a["steady"],
        "has_fit": a["has_fit"], "gct": _r(a["avg_gct"], 0), "vo": _r(a["avg_vo"], 0),
        "vr": _r(a["avg_vr"], 1), "power": _r(a["avg_power"], 0),
        "garmin_load": _r(a["garmin_load"], 0), "te_anaerobic": _r(a["te_anaerobic"], 1),
    }


def build(store: Store, today: date | None = None) -> dict:
    today = today or date.today()
    acts = load_activities(store)
    health, mapping = resolve_health(store)
    runs = [a for a in acts if a["run"]]
    params = athlete_params(store, runs, health, today)
    enrich(acts, params)
    load = load_model(acts, today)
    weeks = weekly(acts, today)
    fit = fitness(runs, today)
    best = best_efforts(runs, today)
    corr = correlations(health, acts, load)
    notes = insights(runs, weeks, load, fit, best, health, corr, today, params)

    others: dict[str, dict] = {}
    for a in acts:
        if not a["run"]:
            o = others.setdefault(a["type"], {"type": a["type"], "count": 0, "time": 0.0, "dist": 0.0})
            o["count"] += 1; o["time"] += a["moving_s"]; o["dist"] += a["dist"]
    fit_status = {r["fit_status"].split(":")[0]: 0 for r in store.activities()}
    for r in store.activities():
        fit_status[r["fit_status"].split(":")[0]] += 1

    return {
        "meta": {
            "today": today.isoformat(), "demo": store.get_state("demo") == "1",
            "statute": str((store.get_raw("profile", "current") or {}).get("measurementSystem", "")).startswith("statute"),
            "last_sync": store.get_state("last_sync"), "last_sync_attempt": store.get_state("last_sync_attempt"),
            "last_sync_error": store.get_state("last_sync_error") or None, "activities": len(acts), "runs": len(runs),
            "runs_with_streams": sum(1 for r in runs if r["has_fit"]),
            "first_activity": min((a["day"] for a in acts), default=None) and min(a["day"] for a in acts).isoformat(),
            "daily_metrics": len(store.metric_catalog()), "fit_status": fit_status,
            "mapping": mapping,
            "missing": [CANON[k]["label"] for k, v in mapping.items() if v is None],
        },
        "athlete": params,
        "load": load,
        "weeks": weeks,
        "fitness": fit,
        "best": best,
        "runs": [run_row(a) for a in sorted(runs, key=lambda a: a["start"], reverse=True)],
        "others": sorted(others.values(), key=lambda o: -o["time"]),
        "health": health_payload(health, today),
        "recovery": recovery_signal(health, load, today),
        "correlations": corr,
        "insights": notes,
    }


def activity_detail(store: Store, activity_id: int) -> dict | None:
    row = store.db.execute("SELECT * FROM activities WHERE id=?", (activity_id,)).fetchone()
    if row is None:
        return None
    metrics = store.all_metrics().get(activity_id, {})
    acts = load_activities(store)
    health, _ = resolve_health(store)
    params = athlete_params(store, [a for a in acts if a["run"]], health, date.today())
    hist = metrics.pop("hr_hist", None)
    zones = zone_secs(hist, params["zone_floors"]) if hist else None
    return {
        "id": activity_id, "name": row["name"], "type": row["type"], "start": row["start_local"],
        "metrics": metrics, "zones": [round(z) for z in zones] if zones else None,
        "trimp": round(trimp_hist(hist, params)) if hist else None,
        "zone_floors": params["zone_floors"], "series": store.get_series(activity_id),
    }
