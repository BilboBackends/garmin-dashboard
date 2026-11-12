"""Per-activity metrics computed from the recorded streams.

Everything here is derived from raw samples (time, distance, HR, altitude,
cadence), so it does not depend on Garmin's proprietary summary fields.
Samples may be irregular (the watch's "smart recording"), so every average
is time-weighted by the gap between samples.
"""

from __future__ import annotations

import math
from typing import Sequence

VERSION = 2

BEST_DISTANCES: list[tuple[str, float]] = [
    ("400m", 400.0), ("1k", 1000.0), ("1mi", 1609.344), ("3k", 3000.0), ("5k", 5000.0),
    ("10k", 10000.0), ("15k", 15000.0), ("HM", 21097.5), ("30k", 30000.0), ("M", 42195.0),
]
# Faster than this over the window means a GPS glitch, not a run.
_MAX_PLAUSIBLE_SPEED = {"400m": 8.6, "1k": 7.4}
_DEFAULT_MAX_SPEED = 7.0


def minetti_cost(grade: float) -> float:
    """Energy cost of running (J/kg/m) at a given grade (Minetti et al. 2002)."""
    g = max(-0.3, min(0.3, grade))
    return 155.4 * g**5 - 30.4 * g**4 - 43.3 * g**3 + 46.3 * g**2 + 19.5 * g + 3.6


def _ffill(values: Sequence[float | None]) -> list[float | None]:
    out: list[float | None] = []
    last = None
    for v in values:
        if v is not None:
            last = v
        out.append(last)
    first = next((v for v in out if v is not None), None)
    return [first if v is None else v for v in out]


def _interp_time(d: list[float], t: list[float], target: float, hint: int = 0) -> tuple[float, int]:
    """Time at which cumulative distance first reaches `target` (linear interpolation)."""
    i = max(hint, 1)
    n = len(d)
    while i < n and d[i] < target:
        i += 1
    if i >= n:
        return t[-1], n - 1
    seg = d[i] - d[i - 1]
    frac = (target - d[i - 1]) / seg if seg > 0 else 0.0
    return t[i - 1] + frac * (t[i] - t[i - 1]), i


def best_effort(d: list[float], t: list[float], target: float) -> float | None:
    """Fastest elapsed time over any `target`-metre window (two-pointer scan)."""
    n = len(d)
    if n < 2 or d[-1] - d[0] < target:
        return None
    best = None
    j = 0
    for i in range(1, n):
        while j + 1 < i and d[i] - d[j + 1] >= target:
            j += 1
        if d[i] - d[j] >= target:
            seg = d[j + 1] - d[j]
            frac = ((d[i] - target) - d[j]) / seg if seg > 0 else 0.0
            elapsed = t[i] - (t[j] + frac * (t[j + 1] - t[j]))
            if elapsed > 0 and (best is None or elapsed < best):
                best = elapsed
    return best


def _weighted_mean(values: Sequence[float | None], weights: Sequence[float], lo: int, hi: int,
                   positive_only: bool = False) -> float | None:
    total = weight = 0.0
    for k in range(lo, hi):
        v = values[k]
        if v is None or (positive_only and v <= 0):
            continue
        total += v * weights[k]
        weight += weights[k]
    return total / weight if weight > 0 else None


def _round(value: float | None, digits: int = 2) -> float | None:
    return None if value is None else round(value, digits)


def compute(parsed: dict) -> tuple[dict, dict | None]:
    """Return (metrics, downsampled series) for one parsed activity."""
    s = parsed["streams"]
    session = parsed.get("session") or {}
    t_raw = s.get("t") or []
    n = len(t_raw)
    metrics: dict = {"sport": parsed.get("sport"), "samples": n, "laps": parsed.get("laps") or []}
    for key in ("total_training_effect", "total_anaerobic_training_effect", "training_load_peak",
                "total_calories", "sub_sport"):
        if session.get(key) is not None:
            metrics[key] = session[key]
    if n < 10:
        return metrics, None

    t = [float(x) for x in t_raw]
    hr = s.get("hr") or [None] * n
    has_dist = any(x is not None for x in (s.get("d") or []))
    if has_dist:
        d = [float(x) for x in _ffill(s["d"])]  # type: ignore[arg-type]
    else:
        # No distance stream (e.g. some indoor activities): integrate speed if present.
        v_raw = s.get("v") or [None] * n
        d = [0.0]
        for i in range(1, n):
            step = (v_raw[i] or 0.0) * max(0.0, min(t[i] - t[i - 1], 30.0))
            d.append(d[-1] + step)
    # Distance must never go backwards.
    for i in range(1, n):
        if d[i] < d[i - 1]:
            d[i] = d[i - 1]

    # Effective (moving) time per sample: long gaps with no movement are pauses.
    w = [0.0] * n
    for i in range(1, n):
        dt = t[i] - t[i - 1]
        if dt <= 0:
            continue
        if dt > 10 and (d[i] - d[i - 1]) / dt < 0.3:
            continue
        w[i] = dt
    tm = [0.0] * n
    for i in range(1, n):
        tm[i] = tm[i - 1] + w[i]
    moving = tm[-1]
    dist = d[-1] - d[0]
    metrics.update({"dist": round(dist, 1), "moving_s": round(moving, 1), "elapsed_s": round(t[-1], 1)})

    # ---- heart rate -----------------------------------------------------
    hist: dict[int, float] = {}
    for i in range(1, n):
        if hr[i] is not None and w[i] > 0:
            bpm = int(round(hr[i]))
            hist[bpm] = hist.get(bpm, 0.0) + w[i]
    if hist:
        hr_secs = sum(hist.values())
        metrics["hr_hist"] = {str(k): round(v, 1) for k, v in sorted(hist.items())}
        metrics["avg_hr"] = round(sum(k * v for k, v in hist.items()) / hr_secs, 1)
        acc = 0.0
        for bpm in sorted(hist, reverse=True):
            acc += hist[bpm]
            if acc >= 10:  # peak sustained for 10 s, which ignores single-sample spikes
                metrics["peak_hr"] = bpm
                break

    if dist < 200 or moving < 60:
        return metrics, None
    metrics["avg_v"] = round(dist / moving, 4)

    # ---- grade and grade-adjusted distance ------------------------------
    alt_raw = s.get("alt") or []
    has_alt = sum(1 for a in alt_raw if a is not None) > n * 0.5
    alt = [float(a) for a in _ffill(alt_raw)] if has_alt else [0.0] * n  # type: ignore[arg-type]
    grade = [0.0] * n
    if has_alt:
        lo = hi = 0
        for i in range(n):
            while lo < i and d[i] - d[lo + 1] >= 20:
                lo += 1
            while hi < n - 1 and d[hi] - d[i] < 20:
                hi += 1
            span = d[hi] - d[lo]
            if span >= 15:
                grade[i] = max(-0.35, min(0.35, (alt[hi] - alt[lo]) / span))
    flat_cost = minetti_cost(0.0)
    gd = [0.0] * n  # cumulative grade-adjusted distance
    for i in range(1, n):
        gd[i] = gd[i - 1] + (d[i] - d[i - 1]) * minetti_cost(grade[i]) / flat_cost
    metrics["gap_v"] = round(gd[-1] / moving, 4)

    if session.get("total_ascent") is not None:
        metrics["ascent"] = float(session["total_ascent"])
    elif has_alt:
        gain, ref = 0.0, alt[0]
        for a in alt:
            if a - ref >= 3:
                gain += a - ref
                ref = a
            elif ref - a >= 3:
                ref = a
        metrics["ascent"] = round(gain, 1)

    # ---- aerobic efficiency and decoupling ------------------------------
    def window(t_lo: float, t_hi: float) -> tuple[float | None, float | None]:
        """(grade-adjusted speed, mean HR) over a moving-time window."""
        lo_i = next((k for k in range(n) if tm[k] >= t_lo), n - 1)
        hi_i = next((k for k in range(lo_i, n) if tm[k] >= t_hi), n - 1)
        span = tm[hi_i] - tm[lo_i]
        if span <= 0:
            return None, None
        return (gd[hi_i] - gd[lo_i]) / span, _weighted_mean(hr, w, lo_i + 1, hi_i + 1)

    warmup = 600.0 if moving > 1500 else moving * 0.25
    steady_v, steady_hr = window(warmup, moving)
    if steady_v and steady_hr:
        metrics["steady_gap_v"] = round(steady_v, 4)
        metrics["steady_hr"] = round(steady_hr, 1)
        metrics["ef"] = round(steady_v * 60.0 / steady_hr, 4)  # metres per heartbeat
    mid = warmup + (moving - warmup) / 2
    v1, h1 = window(warmup, mid)
    v2, h2 = window(mid, moving)
    if v1 and v2 and h1 and h2:
        ef1, ef2 = v1 / h1, v2 / h2
        metrics["decoupling"] = round((ef1 - ef2) / ef1 * 100.0, 2)
        metrics["hr_drift"] = round((h2 - h1) / h1 * 100.0, 2)
        metrics["fade"] = round((v1 - v2) / v1 * 100.0, 2)

    # ---- best efforts (elapsed time, so a pause counts against you) -----
    best: dict[str, float] = {}
    for label, metres in BEST_DISTANCES:
        elapsed = best_effort(d, t, metres)
        if elapsed is None:
            continue
        if metres / elapsed > _MAX_PLAUSIBLE_SPEED.get(label, _DEFAULT_MAX_SPEED):
            continue
        best[label] = round(elapsed, 1)
    metrics["best"] = best

    # ---- splits ---------------------------------------------------------
    cad = s.get("cad") or [None] * n

    def splits(unit: float) -> list[dict]:
        out = []
        start_i, start_t, k = 0, tm[0], 1
        base = d[0]
        while True:
            target = base + k * unit
            partial = target > d[-1]
            if partial:
                if d[-1] - (target - unit) < 100:
                    break
                end_t, end_i = tm[-1], n - 1
                length = d[-1] - (target - unit)
            else:
                end_t, end_i = _interp_time(d, tm, target, start_i)
                length = unit
            seconds = end_t - start_t
            if seconds > 0:
                out.append(
                    {
                        "n": k,
                        "m": round(length, 1),
                        "s": round(seconds, 1),
                        "hr": _round(_weighted_mean(hr, w, start_i + 1, end_i + 1), 1),
                        "cad": _round(_weighted_mean(cad, w, start_i + 1, end_i + 1, True), 1),
                        "elev": round(alt[end_i] - alt[start_i], 1) if has_alt else None,
                        "gap_s": round(seconds * length / max(gd[end_i] - gd[start_i], 1e-6), 1)
                        if has_alt else None,
                    }
                )
            if partial:
                break
            start_i, start_t, k = end_i, end_t, k + 1
        return out

    metrics["splits_km"] = splits(1000.0)
    metrics["splits_mi"] = splits(1609.344)
    full = [sp["m"] / sp["s"] for sp in metrics["splits_km"] if sp["m"] >= 999]
    if len(full) >= 3:
        mean = sum(full) / len(full)
        var = sum((x - mean) ** 2 for x in full) / len(full)
        metrics["pace_cv"] = round(math.sqrt(var) / mean * 100.0, 2)

    # ---- form -----------------------------------------------------------
    avg_cad = _weighted_mean(cad, w, 1, n, True)
    if avg_cad:
        metrics["avg_cad"] = round(avg_cad, 1)
        metrics["stride_m"] = round((dist / moving) * 60.0 / avg_cad, 3)
    for key, name in (("gct", "avg_gct"), ("vo", "avg_vo"), ("vr", "avg_vr"), ("pw", "avg_power"),
                      ("temp", "avg_temp")):
        value = _weighted_mean(s.get(key) or [None] * n, w, 1, n, key != "temp")
        if value is not None:
            metrics[name] = round(value, 1)

    # ---- downsampled series for the activity page -----------------------
    buckets = min(360, max(30, int(moving // 5)))
    step = moving / buckets
    series: dict[str, list] = {k: [] for k in ("t", "d", "v", "gap", "hr", "cad", "alt", "pw")}
    pw = s.get("pw") or [None] * n
    lo_i = 0
    for b in range(buckets):
        t_hi = (b + 1) * step
        hi_i = lo_i
        while hi_i < n - 1 and tm[hi_i] < t_hi:
            hi_i += 1
        span = tm[hi_i] - tm[lo_i]
        if span > 0:
            series["t"].append(round(tm[hi_i], 1))
            series["d"].append(round(d[hi_i] - d[0], 1))
            series["v"].append(round((d[hi_i] - d[lo_i]) / span, 3))
            series["gap"].append(round((gd[hi_i] - gd[lo_i]) / span, 3) if has_alt else None)
            series["hr"].append(_round(_weighted_mean(hr, w, lo_i + 1, hi_i + 1), 1))
            series["cad"].append(_round(_weighted_mean(cad, w, lo_i + 1, hi_i + 1, True), 1))
            series["alt"].append(round(alt[hi_i], 1) if has_alt else None)
            series["pw"].append(_round(_weighted_mean(pw, w, lo_i + 1, hi_i + 1, True), 1))
        lo_i = hi_i
    lat, lon = s.get("lat") or [], s.get("lon") or []
    pts = [(lat[i], lon[i]) for i in range(min(len(lat), len(lon))) if lat[i] is not None and lon[i] is not None]
    if len(pts) >= 20:
        stride = max(1, len(pts) // 400)
        series["track"] = [[round(a, 5), round(b, 5)] for a, b in pts[::stride]]
    for key in ("gap", "cad", "alt", "pw"):
        if all(v is None for v in series[key]):
            del series[key]
    return metrics, series
