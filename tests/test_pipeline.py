"""End-to-end checks that need no Garmin account.

Run with:  .venv\\Scripts\\python.exe tests\\test_pipeline.py

1. Encodes a real FIT file with Garmin's SDK, zips it the way the download
   endpoint does, and checks the decoder and metric code read it back.
2. Starts a local stand-in for the Personal API (token exchange, an expired
   token, a 429, pagination, ZIP download) and runs a full sync against it.

The stand-in's JSON shapes are plausible guesses, so this proves the sync
mechanics, not that the field mapping matches Garmin's real responses.
"""

from __future__ import annotations

import base64
import io
import json
import os
import re
import sys
import tempfile
import threading
import time
import zipfile
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
TMP = tempfile.mkdtemp(prefix="gdash-test-")
os.environ["GDASH_DATA_DIR"] = TMP
os.environ["GDASH_MIN_INTERVAL"] = "0"
os.environ["GARMIN_PERSONAL_API_KEY"] = "test-key"

from garmin_fit_sdk import Encoder, Profile  # noqa: E402

from gdash import analytics, config, fit, runmetrics  # noqa: E402
from gdash.store import Store  # noqa: E402
from gdash.sync import run_sync  # noqa: E402

MESG = Profile["mesg_num"]
SEMI = 2**31 / 180.0


def make_fit_zip(start: datetime, minutes: int = 50, speed: float = 3.0) -> bytes:
    enc = Encoder()
    enc.write_mesg({"mesg_num": MESG["FILE_ID"], "type": "activity", "manufacturer": "garmin",
                    "time_created": start})
    dist = 0.0
    t = 0
    while t < minutes * 60:
        step = 1 if t % 7 else 3  # irregular, like smart recording
        t += step
        dist += speed * step
        enc.write_mesg({
            "mesg_num": MESG["RECORD"], "timestamp": start + timedelta(seconds=t),
            "distance": dist, "heart_rate": 140 + (t // 600), "enhanced_speed": speed,
            "cadence": 82, "fractional_cadence": 0.5, "enhanced_altitude": 50 + 10 * ((t // 300) % 2),
            "position_lat": int((32.0 + dist / 111_320) * SEMI), "position_long": int(34.8 * SEMI),
            "temperature": 21,
        })
    end = start + timedelta(seconds=t)
    enc.write_mesg({"mesg_num": MESG["LAP"], "timestamp": end, "start_time": start,
                    "total_distance": dist, "total_timer_time": float(t), "avg_heart_rate": 142})
    enc.write_mesg({"mesg_num": MESG["SESSION"], "timestamp": end, "start_time": start,
                    "sport": "running", "sub_sport": "generic", "total_distance": dist,
                    "total_timer_time": float(t), "total_elapsed_time": float(t),
                    "avg_heart_rate": 142, "max_heart_rate": 150, "total_ascent": 40})
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("12345_ACTIVITY.fit", enc.close())
    return buf.getvalue()


def test_fit_roundtrip() -> None:
    start = datetime(2026, 11, 1, 6, 30, tzinfo=timezone.utc)
    parsed = fit.parse(make_fit_zip(start))
    s = parsed["streams"]
    assert parsed["sport"] == "running", parsed["sport"]
    assert len(s["t"]) > 2000 and abs(s["d"][-1] - 9000) < 20, (len(s["t"]), s["d"][-1])
    assert s["cad"][0] == 165.0, s["cad"][0]              # (82 + 0.5) strides -> steps/min
    assert abs(s["lat"][0] - 32.0) < 0.001 and abs(s["lon"][0] - 34.8) < 0.001
    assert parsed["session"]["total_ascent"] == 40
    metrics, series = runmetrics.compute(parsed)
    assert abs(metrics["avg_v"] - 3.0) < 0.01, metrics["avg_v"]
    assert abs(metrics["best"]["5k"] - 5000 / 3.0) < 3, metrics["best"]
    assert abs(metrics["best"]["1k"] - 1000 / 3.0) < 2, metrics["best"]
    assert len(metrics["splits_km"]) == 9 and abs(metrics["splits_km"][0]["s"] - 333.3) < 2
    assert metrics["ascent"] == 40.0 and metrics["avg_cad"] == 165.0
    assert series and "track" in series and len(series["t"]) > 100
    print("ok  FIT encode -> zip -> decode -> metrics")


class FakeGarmin(BaseHTTPRequestHandler):
    state = {"tokens": 0, "expired_once": False, "limited_once": False, "paths": []}
    today = date.today()

    def log_message(self, *a) -> None:
        pass

    def _send(self, status: int, body: bytes = b"", ctype: str = "application/json", headers=None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        assert self.headers["Authorization"] == "ApiKey test-key", self.headers["Authorization"]
        self.state["tokens"] += 1
        claims = base64.urlsafe_b64encode(json.dumps({"exp": time.time() + 86400}).encode()).decode().rstrip("=")
        self.state["current"] = f"h.{claims}.sig{self.state['tokens']}"
        self._send(200, self.state["current"].encode(), "text/plain")

    def do_GET(self) -> None:
        st, url = self.state, urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        st["paths"].append(url.path)
        if not st["expired_once"]:
            st["expired_once"] = True
            return self._send(401, b"expired")
        if self.headers["Authorization"] != f"Bearer {st['current']}":
            return self._send(401, b"bad token")
        if "stats/steps" in url.path and not st["limited_once"]:
            st["limited_once"] = True
            return self._send(429, b"slow down", headers={"Retry-After": "1"})
        body = self.route(url.path, q)
        if body is None:
            return self._send(404, b"{}")
        if isinstance(body, bytes):
            return self._send(200, body, "application/zip")
        self._send(200, json.dumps(body).encode())

    def days(self, path: str, q: dict) -> list[str]:
        if "startDate" in q:
            a, b = q["startDate"], q["endDate"]
        else:
            a, b = path.rstrip("/").split("/")[-2:]
        d0, d1 = date.fromisoformat(a), date.fromisoformat(b)
        floor = self.today - timedelta(days=50)  # the account "starts" 50 days ago
        return [(d0 + timedelta(days=i)).isoformat() for i in range((d1 - d0).days + 1)
                if floor <= d0 + timedelta(days=i) <= self.today]

    def route(self, path: str, q: dict):
        if path.endswith("/userprofile/settings"):
            return {"userData": {"gender": "MALE", "birthDate": "1990-01-01"}}
        if path.endswith("/heartRateZones/v2"):
            return [{"sport": "DEFAULT", "maxHeartRateUsed": 190, "restingHeartRateUsed": 50,
                     "zone1Floor": 95, "zone2Floor": 114, "zone3Floor": 133, "zone4Floor": 152,
                     "zone5Floor": 171, "lactateThresholdHeartRateUsed": 168}]
        if path.endswith("/search/activities"):
            start, limit = int(q["start"]), int(q["limit"])
            acts = [{"activityId": 100 + i, "activityName": f"Run {i}",
                     "startTimeLocal": f"{(self.today - timedelta(days=3 * i)).isoformat()} 07:00:00",
                     "activityType": {"typeKey": "running" if i % 5 else "cycling"},
                     "distance": 9000.0, "duration": 3000.0, "averageHR": 142.0, "maxHR": 150.0,
                     "activityTrainingLoad": 120.0, "aerobicTrainingEffect": 3.1,
                     "avgGroundContactTime": 250.0, "avgVerticalOscillation": 8.5} for i in range(12)]
            return acts[start:start + limit]
        if "/download-service/files/activity/" in path:
            i = int(path.rsplit("/", 1)[1]) - 100
            start = datetime.combine(self.today - timedelta(days=3 * i), datetime.min.time(), timezone.utc)
            return make_fit_zip(start + timedelta(hours=5), minutes=50, speed=3.0 + 0.02 * (12 - i))
        ranged = "startDate" in q or re.search(r"/\d{4}-\d\d-\d\d/\d{4}-\d\d-\d\d$", path)
        days = self.days(path, q) if ranged else []
        if path.endswith("/v2/dailysummaries"):
            return {"data": [{"calendarDate": d, "movement": {"steps": 8000},
                              "heartRate": {"restingValue": 50 + i % 3},
                              "bodyBattery": {"minValue": 20, "maxValue": 90},
                              "calories": {"burnedActive": 600}} for i, d in enumerate(days)]}
        if path.endswith("/dailySleepSummariesByDate"):
            return [{"calendarDate": d, "sleepTimeSeconds": 26000, "deepSleepSeconds": 5000,
                     "sleepScores": {"overall": {"value": 80}}} for d in days]
        if "/hrv-service/hrv/daily/" in path:
            return {"hrvSummaries": [{"calendarDate": d, "lastNightAvg": 60, "weeklyAvg": 61} for d in days]}
        if "/stats/stress/daily/" in path:
            return [{"calendarDate": d, "values": {"overallStressLevel": 30}} for d in days]
        if "/stats/steps/daily/" in path:
            return [{"calendarDate": d, "totalSteps": 8000} for d in days]
        if path.endswith("/bodyBattery/reports/daily"):
            return [{"date": d, "charged": 60, "drained": 55,
                     "bodyBatteryValuesArray": [[1, 30], [2, 85], [3, 40]]} for d in days]
        if "/weight-service/weight/range/" in path:
            return {"dailyWeightSummaries": [{"summaryDate": d, "latestWeight": {"weight": 74000}} for d in days[:2]]}
        if path.endswith("/sleep/dailySleep"):
            return {"dailySleepDTO": {"calendarDate": q["date"], "sleepStartTimestampLocal": 1_700_000_000_000}}
        if path.endswith("/dailyHeartRate"):
            return {"calendarDate": q["date"], "restingHeartRate": 50, "heartRateValues": [[1, 55], [2, 120], [3, 60]]}
        if "/fitnessage/v2/" in path:
            return {"fitnessAge": 33.2, "chronologicalAge": 36}
        return None  # hrv-by-day and spo2 are "not available on this watch"


def test_sync_against_fake_api() -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeGarmin)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    config.BASE_URL = f"http://127.0.0.1:{server.server_address[1]}"
    store = Store(config.db_path())
    log: list[str] = []
    try:
        assert run_sync(store, detail_days=5, log=log.append) is True, log
        st = FakeGarmin.state
        assert st["tokens"] == 2, st["tokens"]             # initial exchange + refresh after the 401
        assert st["limited_once"], "429 path not exercised"
        acts = store.activities()
        assert len(acts) == 12, len(acts)
        statuses = {a["fit_status"] for a in acts}
        assert statuses == {"ok"}, statuses
        assert len(list(Path(TMP, "fit").glob("*.zip"))) == 12
        days = store.db.execute("SELECT COUNT(DISTINCT date) FROM daily").fetchone()[0]
        assert days == 51, days                            # backfill stopped at the account's first day
        catalog = {c["metric"] for c in store.metric_catalog()}
        for want in ("summary.heartRate.restingValue", "sleep.sleepTimeSeconds", "hrv.lastNightAvg",
                     "stress.values.overallStressLevel", "bb.bodyBatteryValuesArray.max",
                     "weight.latestWeight.weight", "hr.heartRateValues.max", "fitnessage.fitnessAge"):
            assert want in catalog, (want, sorted(catalog))

        calls_before = len(st["paths"])
        assert run_sync(store, detail_days=5, log=log.append) is True
        second = st["paths"][calls_before:]
        assert not any("/download-service/" in p for p in second), "re-downloaded activity files"
        assert len(second) < 45, len(second)                # only the open window and recent days

        data = analytics.build(store)
        assert data["meta"]["runs"] == 9 and data["meta"]["runs_with_streams"] == 9, data["meta"]
        assert data["athlete"]["hr_max"] == 190 and data["athlete"]["lt2"] == 168, data["athlete"]
        assert data["athlete"]["zone_source"] == "Garmin zone settings"
        assert data["meta"]["mapping"]["rhr"] == "summary.heartRate.restingValue", data["meta"]["mapping"]
        assert data["meta"]["mapping"]["bb_high"] == "summary.bodyBattery.maxValue", data["meta"]["mapping"]
        assert data["meta"]["mapping"]["active_kcal"] == "summary.calories.burnedActive"
        assert data["meta"]["mapping"]["weight"] == "weight.latestWeight.weight"
        assert data["health"]["weight"]["latest"] == 74.0
        assert data["fitness"]["vdot_now"] and data["best"]["table"], data["fitness"]
        assert data["runs"][0]["trimp"] > 0 and sum(data["runs"][0]["zones"]) > 2900
        detail = analytics.activity_detail(store, 101)
        assert detail and detail["series"] and detail["zones"]
        json.dumps(data)
    finally:
        store.close()
        server.shutdown()
    print(f"ok  full sync against stand-in API ({len(FakeGarmin.state['paths'])} requests), "
          "incremental re-sync, analytics build")


if __name__ == "__main__":
    test_fit_roundtrip()
    test_sync_against_fake_api()
    print("all checks passed")
