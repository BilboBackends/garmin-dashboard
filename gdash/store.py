"""SQLite storage.

Layout is raw-first: every API response is kept verbatim in `raw`, and the
tables the dashboard reads are derived from it. If a field mapping turns out
to be wrong, it can be fixed and re-derived without calling Garmin again.
"""

from __future__ import annotations

import json
import sqlite3
import time
import zlib
from pathlib import Path
from typing import Any, Iterable

SCHEMA = """
CREATE TABLE IF NOT EXISTS raw (
    endpoint   TEXT NOT NULL,
    key        TEXT NOT NULL,
    fetched_at REAL NOT NULL,
    body       BLOB NOT NULL,
    PRIMARY KEY (endpoint, key)
);
CREATE TABLE IF NOT EXISTS daily (
    date   TEXT NOT NULL,
    metric TEXT NOT NULL,
    value  REAL NOT NULL,
    PRIMARY KEY (date, metric)
);
CREATE INDEX IF NOT EXISTS daily_metric ON daily (metric, date);
CREATE TABLE IF NOT EXISTS activities (
    id          INTEGER PRIMARY KEY,
    start_local TEXT,
    type        TEXT,
    name        TEXT,
    distance_m  REAL,
    duration_s  REAL,
    avg_hr      REAL,
    max_hr      REAL,
    summary     TEXT,
    fit_status  TEXT DEFAULT 'pending'
);
CREATE INDEX IF NOT EXISTS activities_start ON activities (start_local);
CREATE TABLE IF NOT EXISTS activity_metrics (
    id      INTEGER PRIMARY KEY,
    version INTEGER NOT NULL,
    metrics TEXT NOT NULL,
    series  BLOB
);
CREATE TABLE IF NOT EXISTS state (
    key   TEXT PRIMARY KEY,
    value TEXT
);
"""


class Store:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.db = sqlite3.connect(path, timeout=30, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.commit()
        self.db.close()

    def commit(self) -> None:
        self.db.commit()

    # ---- state ----------------------------------------------------------
    def get_state(self, key: str, default: str | None = None) -> str | None:
        row = self.db.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def set_state(self, key: str, value: str) -> None:
        self.db.execute(
            "INSERT INTO state(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )

    # ---- raw ------------------------------------------------------------
    def put_raw(self, endpoint: str, key: str, body: Any) -> None:
        blob = zlib.compress(json.dumps(body, separators=(",", ":")).encode())
        self.db.execute(
            "INSERT INTO raw(endpoint,key,fetched_at,body) VALUES(?,?,?,?) "
            "ON CONFLICT(endpoint,key) DO UPDATE SET fetched_at=excluded.fetched_at, body=excluded.body",
            (endpoint, key, time.time(), blob),
        )

    def get_raw(self, endpoint: str, key: str) -> Any:
        row = self.db.execute(
            "SELECT body FROM raw WHERE endpoint=? AND key=?", (endpoint, key)
        ).fetchone()
        return json.loads(zlib.decompress(row["body"])) if row else None

    def has_raw(self, endpoint: str, key: str) -> bool:
        return (
            self.db.execute(
                "SELECT 1 FROM raw WHERE endpoint=? AND key=?", (endpoint, key)
            ).fetchone()
            is not None
        )

    def iter_raw(self, endpoint: str) -> Iterable[tuple[str, Any]]:
        for row in self.db.execute("SELECT key, body FROM raw WHERE endpoint=?", (endpoint,)):
            yield row["key"], json.loads(zlib.decompress(row["body"]))

    # ---- daily ----------------------------------------------------------
    def put_daily(self, rows: Iterable[tuple[str, str, float]]) -> None:
        self.db.executemany(
            "INSERT INTO daily(date,metric,value) VALUES(?,?,?) "
            "ON CONFLICT(date,metric) DO UPDATE SET value=excluded.value",
            rows,
        )

    def metric_series(self, metric: str) -> list[tuple[str, float]]:
        return [
            (r["date"], r["value"])
            for r in self.db.execute(
                "SELECT date, value FROM daily WHERE metric=? ORDER BY date", (metric,)
            )
        ]

    def metric_catalog(self) -> list[dict]:
        return [
            dict(r)
            for r in self.db.execute(
                "SELECT metric, COUNT(*) AS n, MIN(date) AS first, MAX(date) AS last, "
                "MIN(value) AS lo, MAX(value) AS hi FROM daily GROUP BY metric ORDER BY metric"
            )
        ]

    # ---- activities -----------------------------------------------------
    def upsert_activity(self, a: dict) -> None:
        self.db.execute(
            "INSERT INTO activities(id,start_local,type,name,distance_m,duration_s,avg_hr,max_hr,summary) "
            "VALUES(:id,:start_local,:type,:name,:distance_m,:duration_s,:avg_hr,:max_hr,:summary) "
            "ON CONFLICT(id) DO UPDATE SET start_local=excluded.start_local, type=excluded.type, "
            "name=excluded.name, distance_m=excluded.distance_m, duration_s=excluded.duration_s, "
            "avg_hr=excluded.avg_hr, max_hr=excluded.max_hr, summary=excluded.summary",
            a,
        )

    def activities(self) -> list[sqlite3.Row]:
        return self.db.execute("SELECT * FROM activities ORDER BY start_local").fetchall()

    def set_fit_status(self, activity_id: int, status: str) -> None:
        self.db.execute("UPDATE activities SET fit_status=? WHERE id=?", (status, activity_id))

    def put_metrics(self, activity_id: int, version: int, metrics: dict, series: dict | None) -> None:
        blob = zlib.compress(json.dumps(series, separators=(",", ":")).encode()) if series else None
        self.db.execute(
            "INSERT INTO activity_metrics(id,version,metrics,series) VALUES(?,?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET version=excluded.version, metrics=excluded.metrics, "
            "series=excluded.series",
            (activity_id, version, json.dumps(metrics, separators=(",", ":")), blob),
        )

    def all_metrics(self) -> dict[int, dict]:
        return {
            r["id"]: json.loads(r["metrics"])
            for r in self.db.execute("SELECT id, metrics FROM activity_metrics")
        }

    def get_series(self, activity_id: int) -> dict | None:
        row = self.db.execute(
            "SELECT series FROM activity_metrics WHERE id=?", (activity_id,)
        ).fetchone()
        if not row or row["series"] is None:
            return None
        return json.loads(zlib.decompress(row["series"]))
