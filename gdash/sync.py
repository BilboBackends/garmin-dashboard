"""Pull data from the Garmin Personal API into the local store.

The sync is resumable and incremental: every response is stored raw, and a
date window that is already stored and no longer changing is never re-fetched.
Order is chosen so the cheapest, most valuable data arrives first in case
Garmin rate-limits the run.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Iterator

import requests

from . import config, fit, runmetrics
from .api import ApiError, GarminClient, RateLimited
from .store import Store

CHUNK_DAYS = 28
_EPOCH = date(2000, 1, 3)  # a Monday; chunk boundaries are anchored here so keys are stable
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}")
_DATE_KEYS = ("calendarDate", "date", "summaryDate", "day")
_SKIP_KEY = re.compile(r"(Id|PK|Pk|Uuid|UUID|Version|Key)$|^(userProfile|id$)")

# (prefix, path template, style) — style "query" passes startDate/endDate as params.
RANGE_ENDPOINTS: list[tuple[str, str, str]] = [
    ("summary", "/usersummary-service/v2/dailysummaries", "query"),
    ("sleep", "/sleep-service/sleep/dailySleepSummariesByDate", "query"),
    ("hrv", "/hrv-service/hrv/daily/{s}/{e}", "path"),
    ("stress", "/usersummary-service/stats/stress/daily/{s}/{e}", "path"),
    ("steps", "/usersummary-service/stats/steps/daily/{s}/{e}", "path"),
    ("bb", "/wellness-service/wellness/bodyBattery/reports/daily", "query"),
    ("weight", "/weight-service/weight/range/{s}/{e}", "path"),
]
DAY_ENDPOINTS: list[tuple[str, str, str]] = [
    ("sleepday", "/sleep-service/sleep/dailySleep", "query"),
    ("hr", "/wellness-service/wellness/dailyHeartRate", "query"),
    ("hrvday", "/hrv-service/hrv/{d}", "path"),
    ("spo2", "/wellness-service/wellness/daily/spo2acclimation/{d}", "path"),
    ("fitnessage", "/fitnessage-service/fitnessage/v2/{d}", "path"),
]


# ---- flattening ---------------------------------------------------------
def _series_stats(rows: list) -> dict[str, float]:
    """min/max/avg of the value column in a [[timestamp, value, ...], ...] array."""
    width = min((len(r) for r in rows if isinstance(r, list)), default=0)
    for col in range(1, width):
        vals = [r[col] for r in rows if isinstance(r, list) and isinstance(r[col], (int, float))
                and not isinstance(r[col], bool)]
        if len(vals) >= max(3, len(rows) * 0.6):
            return {"min": min(vals), "max": max(vals), "avg": sum(vals) / len(vals)}
    return {}


def flatten(obj: Any, prefix: str, out: dict[str, float], depth: int = 0) -> dict[str, float]:
    """Collect every numeric leaf under dotted keys. Unknown shapes are fine."""
    if depth > 7:
        return out
    if isinstance(obj, dict):
        for key, value in obj.items():
            if _SKIP_KEY.search(str(key)):
                continue
            flatten(value, f"{prefix}.{key}", out, depth + 1)
    elif isinstance(obj, bool) or obj is None:
        pass
    elif isinstance(obj, (int, float)):
        out[prefix] = float(obj)
    elif isinstance(obj, list) and obj and all(isinstance(r, list) for r in obj[:5]):
        for name, value in _series_stats(obj).items():
            out[f"{prefix}.{name}"] = float(value)
    return out


def day_records(obj: Any, depth: int = 0) -> Iterator[tuple[str, dict]]:
    """Yield (date, record) for every per-day object found anywhere in a response."""
    if depth > 5:
        return
    if isinstance(obj, dict):
        for key in _DATE_KEYS:
            value = obj.get(key)
            if isinstance(value, str) and _DATE_RE.match(value):
                yield value[:10], obj
                return
        if obj and all(isinstance(k, str) and _DATE_RE.match(k) for k in obj):
            for key, value in obj.items():
                if isinstance(value, dict):
                    yield key[:10], value
            return
        for value in obj.values():
            yield from day_records(value, depth + 1)
    elif isinstance(obj, list):
        for item in obj:
            yield from day_records(item, depth + 1)


def ingest_range(store: Store, prefix: str, body: Any) -> int:
    rows = []
    for day, record in day_records(body):
        for metric, value in flatten(record, prefix, {}).items():
            rows.append((day, metric, value))
    store.put_daily(rows)
    return len(rows)


def ingest_day(store: Store, prefix: str, day: str, body: Any) -> int:
    rows = [(day, metric, value) for metric, value in flatten(body, prefix, {}).items()]
    store.put_daily(rows)
    return len(rows)


# ---- activities ---------------------------------------------------------
def _deep(a: dict, *names: str) -> Any:
    for name in names:
        if a.get(name) is not None:
            return a[name]
    for value in a.values():
        if isinstance(value, dict):
            for name in names:
                if value.get(name) is not None:
                    return value[name]
    return None


def _start_iso(value: Any) -> str | None:
    if isinstance(value, (int, float)):
        seconds = value / 1000.0 if value > 1e11 else value
        return datetime.fromtimestamp(seconds, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    if isinstance(value, str) and _DATE_RE.match(value):
        return value[:19].replace(" ", "T")
    return None


def normalize_activity(a: dict) -> dict | None:
    activity_id = a.get("activityId") or a.get("id")
    if activity_id is None:
        return None
    kind = a.get("activityType")
    if isinstance(kind, dict):
        kind = kind.get("typeKey") or kind.get("typeName")
    if not isinstance(kind, str):
        kind = _deep(a, "typeKey", "activityTypeKey", "sportType", "sport") or "unknown"
    num = lambda v: float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None
    return {
        "id": int(activity_id),
        "start_local": _start_iso(_deep(a, "startTimeLocal", "startTimeGMT", "beginTimestamp")),
        "type": str(kind).lower(),
        "name": _deep(a, "activityName", "title", "name"),
        "distance_m": num(_deep(a, "distance", "totalDistance")),
        "duration_s": num(_deep(a, "movingDuration", "duration", "elapsedDuration")),
        "avg_hr": num(_deep(a, "averageHR", "avgHr", "averageHeartRate")),
        "max_hr": num(_deep(a, "maxHR", "maxHr", "maxHeartRate")),
        "summary": json.dumps(a, separators=(",", ":")),
    }


def is_run(kind: str | None) -> bool:
    return bool(kind) and "run" in kind.lower()


def _activity_list(body: Any) -> list[dict]:
    if isinstance(body, list):
        return [r for r in body if isinstance(r, dict)]
    if isinstance(body, dict):
        for key in ("activities", "activityList"):
            if isinstance(body.get(key), list):
                return [r for r in body[key] if isinstance(r, dict)]
    return []


# ---- sync steps ---------------------------------------------------------
def _chunks_back(today: date) -> Iterator[tuple[date, date]]:
    index = (today - _EPOCH).days // CHUNK_DAYS
    while True:
        start = _EPOCH + timedelta(days=index * CHUNK_DAYS)
        yield start, min(start + timedelta(days=CHUNK_DAYS - 1), today)
        index -= 1


def sync_profile(client: GarminClient, store: Store, log: Callable[[str], None]) -> None:
    for name, path in (("profile", "/userprofile-service/userprofile/settings"),
                       ("hr_zones", "/biometric-service/heartRateZones/v2")):
        try:
            body = client.get(path)
        except ApiError as exc:
            if config.TOKEN_PATH in exc.url:
                raise                       # no token means nothing else will work either
            log(f"  {name}: skipped ({exc.status})")
            continue
        if body is not None:
            store.put_raw(name, "current", body)
    store.commit()


def sync_activity_list(client: GarminClient, store: Store, log: Callable[[str], None],
                       full: bool = False) -> int:
    known = {row["id"] for row in store.activities()}
    start, page, added = 0, 100, 0
    while True:
        batch = _activity_list(
            client.get("/activitylist-service/activities/search/activities",
                       {"start": start, "limit": page})
        )
        if not batch:
            break
        new_here = 0
        for item in batch:
            norm = normalize_activity(item)
            if norm is None:
                continue
            if norm["id"] not in known:
                new_here += 1
                known.add(norm["id"])
            store.upsert_activity(norm)
        added += new_here
        store.commit()
        log(f"  activities {start + 1}-{start + len(batch)}: {new_here} new")
        if len(batch) < page or (new_here == 0 and not full):
            break
        start += len(batch)
    return added


def sync_daily(client: GarminClient, store: Store, log: Callable[[str], None],
               since: date | None, today: date) -> None:
    disabled: set[str] = set()
    empty_run = 0
    floor = since or (today - timedelta(days=365 * 12))
    for start, end in _chunks_back(today):
        if end < floor:
            break
        key = f"{start}_{end}" if end < today - timedelta(days=2) else f"{start}_open"
        final = not key.endswith("_open")
        fetched = 0
        for prefix, template, style in RANGE_ENDPOINTS:
            if prefix in disabled or (final and store.has_raw(prefix, key)):
                continue
            s, e = start.isoformat(), end.isoformat()
            try:
                if style == "query":
                    body = client.get(template, {"startDate": s, "endDate": e})
                else:
                    params = {"includeAll": "true"} if prefix == "weight" else None
                    body = client.get(template.format(s=s, e=e), params)
            except RateLimited:
                raise
            except ApiError as exc:
                log(f"  {prefix}: disabled for this run (HTTP {exc.status} on {s}..{e})")
                disabled.add(prefix)
                continue
            store.put_raw(prefix, key, body)
            ingest_range(store, prefix, body)
            fetched += 1
        store.commit()
        has_data = store.db.execute(
            "SELECT 1 FROM daily WHERE date BETWEEN ? AND ? LIMIT 1",
            (start.isoformat(), end.isoformat()),
        ).fetchone()
        if fetched:
            log(f"  daily {start}..{end}: {'data' if has_data else 'empty'}")
        empty_run = 0 if has_data else empty_run + 1
        if empty_run >= 3 and since is None:
            break


def sync_day_details(client: GarminClient, store: Store, log: Callable[[str], None],
                     days: int, today: date) -> None:
    disabled: set[str] = set()
    for offset in range(days):
        day = today - timedelta(days=offset)
        d = day.isoformat()
        for prefix, template, style in DAY_ENDPOINTS:
            if prefix in disabled or (offset >= 2 and store.has_raw(prefix, d)):
                continue
            try:
                body = (client.get(template, {"date": d}) if style == "query"
                        else client.get(template.format(d=d)))
            except RateLimited:
                raise
            except ApiError as exc:
                log(f"  {prefix}: disabled for this run (HTTP {exc.status})")
                disabled.add(prefix)
                continue
            store.put_raw(prefix, d, body)
            if body is not None:
                ingest_day(store, prefix, d, body)
        if offset % 10 == 9:
            store.commit()
            log(f"  day detail through {d}")
    store.commit()


def process_fit(store: Store, activity_id: int, content: bytes) -> str:
    try:
        parsed = fit.parse(content)
        metrics, series = runmetrics.compute(parsed)
    except Exception as exc:  # a single bad file must not stop the sync
        return f"error: {type(exc).__name__}: {exc}"[:200]
    metrics["fit_start_utc"] = parsed.get("start")
    store.put_metrics(activity_id, runmetrics.VERSION, metrics, series)
    return "ok"


def sync_fit(client: GarminClient, store: Store, log: Callable[[str], None],
             which: str = "all", limit: int | None = None) -> None:
    rows = [r for r in store.activities() if r["fit_status"] == "pending"]
    runs = sorted((r for r in rows if is_run(r["type"])), key=lambda r: r["start_local"] or "",
                  reverse=True)
    others = sorted((r for r in rows if not is_run(r["type"])),
                    key=lambda r: r["start_local"] or "", reverse=True)
    queue = runs + (others if which == "all" else [])
    if limit is not None:
        queue = queue[:limit]
    for index, row in enumerate(queue, start=1):
        path = config.fit_dir() / f"{row['id']}.zip"
        try:
            content = path.read_bytes() if path.exists() else client.get_bytes(
                f"/download-service/files/activity/{row['id']}")
        except RateLimited:
            raise
        except ApiError as exc:
            store.set_fit_status(row["id"], f"error: HTTP {exc.status}")
            continue
        if content is None:
            store.set_fit_status(row["id"], "missing")
            continue
        if not path.exists():
            path.write_bytes(content)
        store.set_fit_status(row["id"], process_fit(store, row["id"], content))
        if index % 10 == 0 or index == len(queue):
            store.commit()
            log(f"  activity files {index}/{len(queue)}")
    store.commit()


def reprocess(store: Store, log: Callable[[str], None]) -> None:
    """Recompute per-activity metrics from the FIT files already on disk."""
    rows = store.activities()
    done = 0
    for row in rows:
        path = config.fit_dir() / f"{row['id']}.zip"
        if path.exists():
            store.set_fit_status(row["id"], process_fit(store, row["id"], path.read_bytes()))
            done += 1
    for prefix, _, _ in RANGE_ENDPOINTS:
        for _, body in store.iter_raw(prefix):
            ingest_range(store, prefix, body)
    for prefix, _, _ in DAY_ENDPOINTS:
        for key, body in store.iter_raw(prefix):
            if body is not None:
                ingest_day(store, prefix, key, body)
    store.commit()
    log(f"reprocessed {done} activity files and all stored daily data")


def describe_failure(exc: BaseException) -> str:
    """One readable line for the dashboard, without the HTML error pages Garmin sometimes sends."""
    if isinstance(exc, ApiError):
        if config.TOKEN_PATH in exc.url:
            return (f"Garmin answered HTTP {exc.status} when asked for an access token for your API key"
                    + (" (the key was refused)" if exc.status in (401, 403) else ""))
        return f"Garmin answered HTTP {exc.status} for {exc.url.replace(config.BASE_URL, '')}"
    if isinstance(exc, requests.RequestException):
        return f"Could not reach Garmin ({type(exc).__name__})"
    return str(exc) or type(exc).__name__


def run_sync(store: Store, *, since: date | None = None, detail_days: int = 45,
             fit_which: str = "all", fit_limit: int | None = None, full: bool = False,
             log: Callable[[str], None] = print) -> bool:
    """Run a full sync. Returns False if it stopped early on a rate limit."""
    key = config.read_api_key()
    if not key:
        raise SystemExit(
            f"No API key found. Put it in {config.KEY_FILE} or set {config.KEY_ENV_VAR}."
        )
    client = GarminClient(key)
    today = date.today()
    finished, problem = False, ""
    try:
        log("profile and heart-rate zones")
        sync_profile(client, store, log)
        log("activity list")
        sync_activity_list(client, store, log, full=full)
        log("daily health summaries (newest first)")
        sync_daily(client, store, log, since, today)
        log("run files")
        sync_fit(client, store, log, which="runs", limit=fit_limit)
        log(f"per-day detail for the last {detail_days} days")
        sync_day_details(client, store, log, detail_days, today)
        if fit_which == "all":
            log("other activity files")
            sync_fit(client, store, log, which="all", limit=fit_limit)
        finished = True
    except RateLimited:
        problem = "Garmin's rate limit stopped it part-way; the next sync continues"
        store.commit()
        log("Garmin rate limit reached. Everything fetched so far is saved; "
            "run sync again later and it will continue where it stopped.")
        return False
    except BaseException as exc:
        problem = describe_failure(exc)
        raise
    finally:
        # last_sync means "data is current as of", so only a sync that got to the end moves it
        now = datetime.now().isoformat(timespec="seconds")
        store.set_state("last_sync_attempt", now)
        if finished:
            store.set_state("last_sync", now)
        store.set_state("last_sync_error", problem)
        store.set_state("last_sync_requests", str(client.request_count))
        store.commit()
    log(f"done ({client.request_count} requests)")
    return True
