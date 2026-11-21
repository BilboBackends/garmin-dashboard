"""Hourly temperature and dew point for each run, from Open-Meteo's historical archive.

Privacy: the only things sent are the centres of the places you run regularly
(rounded to 0.1 degree, about 10 km) and date ranges. Individual runs, routes
and times never leave the machine; the per-run lookup happens locally against
the cached hourly series in `weather.json` in the data folder.
"""

from __future__ import annotations

import json
import math
from datetime import date, datetime, timedelta, timezone
from typing import Callable

import numpy as np
import requests

from . import config
from .store import Store

ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
RADIUS_KM = 25.0      # a run belongs to a place if it starts within this distance of its centre
MIN_RUNS = 20         # places with fewer runs are not worth a request (and would reveal trips)
REFRESH_DAYS = 10     # the archive's most recent days are provisional; re-fetch them each time
CACHE_VERSION = 1


def _km(lat1: float, lon1: float, lat2: np.ndarray | float, lon2: np.ndarray | float):
    """Equirectangular distance; accurate to well under 1% at these scales."""
    kx = 111.32 * math.cos(math.radians(lat1))
    return np.hypot((np.asarray(lat2) - lat1) * 110.57, (np.asarray(lon2) - lon1) * kx)


def run_starts(store: Store) -> dict[int, tuple[float, float]]:
    """First GPS fix of every activity that has a track."""
    out = {}
    for row in store.db.execute("SELECT id FROM activity_metrics WHERE series IS NOT NULL"):
        series = store.get_series(row["id"])
        track = series.get("track") if series else None
        if track:
            out[row["id"]] = (float(track[0][0]), float(track[0][1]))
    return out


def places(starts: list[tuple[float, float]], radius_km: float = RADIUS_KM, min_runs: int = MIN_RUNS) -> list[tuple[float, float]]:
    """Greedy clustering: repeatedly take the densest neighbourhood, centre it on the median start."""
    if not starts:
        return []
    pts = np.array(starts, dtype=float)
    left = np.ones(len(pts), dtype=bool)
    found: list[tuple[float, float]] = []
    while left.sum() >= min_runs:
        idx = np.where(left)[0]
        sub = pts[idx]
        # neighbour counts, chunked to keep memory flat
        counts = np.zeros(len(sub), dtype=int)
        for i in range(0, len(sub), 256):
            block = sub[i:i + 256]
            kx = 111.32 * np.cos(np.radians(block[:, :1]))
            dist = np.hypot((sub[None, :, 0] - block[:, :1]) * 110.57, (sub[None, :, 1] - block[:, 1:]) * kx)
            counts[i:i + 256] = (dist <= radius_km).sum(axis=1)
        best = int(np.argmax(counts))
        if counts[best] < min_runs:
            break
        near = _km(sub[best, 0], sub[best, 1], sub[:, 0], sub[:, 1]) <= radius_km
        lat, lon = float(np.median(sub[near, 0])), float(np.median(sub[near, 1]))
        found.append((round(lat, 1), round(lon, 1)))
        # remove everything within the radius of the (rounded) centre
        left[idx[_km(found[-1][0], found[-1][1], sub[:, 0], sub[:, 1]) <= radius_km]] = False
        left[idx[near]] = False
    return found


def _cache_path():
    return config.data_dir() / "weather.json"


def load_cache() -> dict:
    try:
        cache = json.loads(_cache_path().read_text(encoding="utf-8"))
        if cache.get("version") == CACHE_VERSION:
            return cache
    except (FileNotFoundError, ValueError):
        pass
    return {"version": CACHE_VERSION, "places": {}}


def _key(lat: float, lon: float) -> str:
    return f"{lat:.1f},{lon:.1f}"


def _fetch(lat: float, lon: float, start: date, end: date, get=requests.get) -> dict:
    resp = get(ARCHIVE_URL, params={
        "latitude": f"{lat:.1f}", "longitude": f"{lon:.1f}", "start_date": start.isoformat(), "end_date": end.isoformat(),
        "hourly": "temperature_2m,dew_point_2m", "timezone": "GMT",
    }, timeout=60, headers={"User-Agent": "gdash-local-dashboard"})
    resp.raise_for_status()
    hourly = resp.json()["hourly"]
    return {"time": hourly["time"], "temp": hourly["temperature_2m"], "dew": hourly["dew_point_2m"]}


def update(store: Store, first_day: date, log: Callable[[str], None] = print, today: date | None = None,
           get=requests.get) -> dict:
    """Make sure every regular running place has hourly weather from `first_day` to today."""
    today = today or date.today()
    cache = load_cache()
    centres = places(list(run_starts(store).values()))
    for lat, lon in centres:
        key = _key(lat, lon)
        entry = cache["places"].get(key)
        if entry and entry["start"] <= first_day.isoformat():
            fetch_from = max(date.fromisoformat(entry["start"]),
                             date.fromisoformat(entry["fetched_until"]) - timedelta(days=REFRESH_DAYS))
        else:
            entry, fetch_from = None, first_day
        if entry and entry["fetched_until"] >= today.isoformat() and entry.get("fetched_on") == today.isoformat():
            continue
        try:
            part = _fetch(lat, lon, fetch_from, today, get)
        except Exception as exc:  # offline or service down: keep whatever is cached
            log(f"weather: could not reach Open-Meteo ({type(exc).__name__}); using cached data")
            continue
        if entry is None:
            entry = {"lat": lat, "lon": lon, "start": first_day.isoformat(), "temp": [], "dew": []}
        offset = int((datetime.fromisoformat(part["time"][0]) - datetime.fromisoformat(entry["start"] + "T00:00")).total_seconds() // 3600)
        entry["temp"] = entry["temp"][:offset] + [None] * max(0, offset - len(entry["temp"])) + part["temp"]
        entry["dew"] = entry["dew"][:offset] + [None] * max(0, offset - len(entry["dew"])) + part["dew"]
        last = max((i for i, v in enumerate(part["temp"]) if v is not None), default=-1)
        entry["fetched_until"] = part["time"][last][:10] if last >= 0 else fetch_from.isoformat()
        entry["fetched_on"] = today.isoformat()
        cache["places"][key] = entry
        log(f"weather: place {len(cache['places'])} up to date ({len(entry['temp'])} hours)")
    cache["active"] = [_key(lat, lon) for lat, lon in centres]
    _cache_path().write_text(json.dumps(cache, separators=(",", ":")), encoding="utf-8")
    return cache


def for_runs(cache: dict, starts: dict[int, tuple[float, float]],
             runs: list[tuple[int, str, float]]) -> dict[int, dict]:
    """Average temperature and dew point over each run.

    runs: (activity id, UTC start as ISO text, duration in seconds). Runs that start more than
    RADIUS_KM from every cached place, or have no GPS start, get no entry."""
    entries = [cache["places"][k] for k in cache.get("active", []) if k in cache["places"]]
    if not entries:
        return {}
    series = []
    for e in entries:
        t0 = datetime.fromisoformat(e["start"] + "T00:00").replace(tzinfo=timezone.utc)
        series.append((e, t0, np.array([np.nan if v is None else v for v in e["temp"]], float),
                       np.array([np.nan if v is None else v for v in e["dew"]], float)))
    out = {}
    for aid, start_utc, dur_s in runs:
        if aid not in starts or not start_utc:
            continue
        lat, lon = starts[aid]
        dists = [float(_km(e["lat"], e["lon"], lat, lon)) for e, *_ in series]
        j = int(np.argmin(dists))
        if dists[j] > RADIUS_KM:
            continue
        e, t0, temp, dew = series[j]
        start = datetime.fromisoformat(start_utc)
        if start.tzinfo is None:
            start = start.replace(tzinfo=timezone.utc)
        h0 = (start - t0).total_seconds() / 3600.0
        hours = h0 + np.linspace(0, max(dur_s, 60) / 3600.0, 7)
        if hours[0] < 0 or hours[-1] >= len(temp) - 1:
            continue
        hx = np.arange(len(temp))
        tv, dv = np.interp(hours, hx, temp), np.interp(hours, hx, dew)
        if np.isnan(tv).any() or np.isnan(dv).any():
            continue
        out[aid] = {"temp_c": round(float(tv.mean()), 2), "dew_c": round(float(dv.mean()), 2), "place": j}
    return out
