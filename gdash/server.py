"""Local web server for the dashboard. Binds to 127.0.0.1 only."""

from __future__ import annotations

import json
import mimetypes
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import analytics, config
from .store import Store


class App:
    def __init__(self, db_path: Path, demo: bool) -> None:
        self.db_path = db_path
        self.demo = demo
        self.lock = threading.Lock()
        self._cache: tuple[float, bytes] | None = None
        self.sync_state = {"running": False, "log": [], "ok": None}

    def dashboard(self) -> bytes:
        with self.lock:
            stamp = self.db_path.stat().st_mtime if self.db_path.exists() else 0.0
            if self._cache and self._cache[0] == stamp:
                return self._cache[1]
            store = Store(self.db_path)
            try:
                body = json.dumps(analytics.build(store), separators=(",", ":")).encode()
            finally:
                store.close()
            self._cache = (self.db_path.stat().st_mtime, body)
            return body

    def start_sync(self) -> bool:
        if self.demo or self.sync_state["running"]:
            return False
        self.sync_state = {"running": True, "log": [], "ok": None}

        def work() -> None:
            from .sync import run_sync
            store = Store(self.db_path)
            try:
                ok = run_sync(store, log=lambda line: self.sync_state["log"].append(line))
                if ok:
                    try:  # keep the Analysis tab in step with the data
                        from .lab import study
                        store.commit()
                        study.run(log=lambda line: self.sync_state["log"].append(f"analysis: {line}"))
                    except Exception as exc:
                        self.sync_state["log"].append(f"analysis skipped: {exc}")
                self.sync_state["ok"] = ok
            except BaseException as exc:  # includes SystemExit for a missing key
                self.sync_state["log"].append(f"Sync failed: {exc}")
                self.sync_state["ok"] = False
            finally:
                store.close()
                self.sync_state["running"] = False

        threading.Thread(target=work, daemon=True).start()
        return True


def make_handler(app: App) -> type[BaseHTTPRequestHandler]:
    web_root = config.WEB_DIR.resolve()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:  # keep the console quiet
            pass

        def _send(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, payload, status: int = 200) -> None:
            self._send(status, json.dumps(payload, separators=(",", ":")).encode(), "application/json")

        def do_GET(self) -> None:
            url = urlparse(self.path)
            try:
                if url.path == "/api/dashboard":
                    self._send(200, app.dashboard(), "application/json")
                elif url.path.startswith("/api/activity/"):
                    store = Store(app.db_path)
                    try:
                        detail = analytics.activity_detail(store, int(url.path.rsplit("/", 1)[1]))
                    finally:
                        store.close()
                    self._json(detail or {"error": "not found"}, 200 if detail else 404)
                elif url.path == "/api/catalog":
                    store = Store(app.db_path)
                    try:
                        self._json(store.metric_catalog())
                    finally:
                        store.close()
                elif url.path == "/api/metric":
                    key = parse_qs(url.query).get("key", [""])[0]
                    store = Store(app.db_path)
                    try:
                        self._json(store.metric_series(key))
                    finally:
                        store.close()
                elif url.path == "/api/sync":
                    self._json(app.sync_state)
                elif url.path == "/api/analysis":
                    path = app.db_path.parent / "analysis.json"
                    if app.demo or not path.exists():
                        self._json({"missing": True, "demo": app.demo})
                    else:
                        self._send(200, path.read_bytes(), "application/json")
                else:
                    self._static(url.path)
            except Exception as exc:
                self._json({"error": f"{type(exc).__name__}: {exc}"}, 500)

        def do_POST(self) -> None:
            # Only same-origin pages may trigger a sync.
            origin = self.headers.get("Origin", "")
            host = self.headers.get("Host", "")
            if origin and origin not in (f"http://{host}",):
                self._json({"error": "forbidden"}, 403)
            elif urlparse(self.path).path == "/api/sync":
                self._json({"started": app.start_sync(), "demo": app.demo})
            else:
                self._json({"error": "not found"}, 404)

        def _static(self, path: str) -> None:
            rel = "index.html" if path in ("", "/") else path.lstrip("/")
            target = (web_root / rel).resolve()
            if web_root not in target.parents or not target.is_file():
                self._send(404, b"not found", "text/plain")
                return
            ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            if target.suffix == ".js":
                ctype = "text/javascript"
            self._send(200, target.read_bytes(), f"{ctype}; charset=utf-8")

    return Handler


def serve(db_path: Path, *, demo: bool = False, port: int = 8765, open_browser: bool = True) -> None:
    app = App(db_path, demo)
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(app))
    url = f"http://127.0.0.1:{port}/"
    print(f"Dashboard running at {url}  (Ctrl+C to stop)")
    if open_browser:
        import webbrowser
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
