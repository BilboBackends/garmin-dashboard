"""Local web server for the dashboard. Binds to 127.0.0.1 only."""

from __future__ import annotations

import json
import mimetypes
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from datetime import date, timedelta

from . import analytics, ask, config, experiments, phone, plan, strength
from .store import Store


class App:
    port = 8765

    def __init__(self, db_path: Path, demo: bool) -> None:
        self.db_path = db_path
        self.demo = demo
        self.lock = threading.Lock()
        self._cache: tuple[float, bytes] | None = None
        self.sync_state = {"running": False, "log": [], "ok": None}
        self.pairing = phone.Pairing(db_path.parent, demo)
        self.phone_service: phone.PhoneService | None = None
        self.ask_busy = threading.Lock()      # one question at a time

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

    # ---- experiments and weekly plan (small JSON files beside the database) ----
    def _analysis(self) -> dict | None:
        path = self.db_path.parent / "analysis.json"
        if self.demo or not path.exists():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def experiments(self) -> dict:
        items = experiments.load(experiments.path(self.db_path.parent, self.demo))
        A = self._analysis()
        out = []
        for e in sorted(items, key=lambda x: x["start"], reverse=True):
            try:
                result = experiments.evaluate(e, A) if A else None
            except Exception as exc:  # an old analysis file may lack a field; say so instead of failing
                result = {"status": "error", "message": f"Could not evaluate ({type(exc).__name__}). Run Sync now to refresh the analysis."}
            out.append({**e, "result": result})
        return {"experiments": out, "analysis": bool(A)}

    def change_experiments(self, body: dict) -> dict:
        with self.lock:
            file = experiments.path(self.db_path.parent, self.demo)
            items = experiments.load(file)
            action = body.get("action")
            if action == "create":
                experiments.create(items, body.get("name"), body.get("change"), body.get("start") or date.today().isoformat(),
                                   body.get("weeks", 10))
            elif action == "end":
                experiments.end(items, int(body["id"]))
            elif action == "delete":
                items = experiments.delete(items, int(body["id"]))
            else:
                raise ValueError("unknown action")
            experiments.save(file, items)
        return self.experiments()

    def plan(self) -> dict:
        p = plan.load(plan.path(self.db_path.parent, self.demo))
        if not p:
            return {"plan": None}
        lifts = {w["date"] for w in strength.load(strength.path(self.db_path.parent, self.demo))["workouts"]}
        store = Store(self.db_path)
        try:
            return {"plan": p, "status": plan.status(p, store, lift_days=lifts)}
        finally:
            store.close()

    def strength(self) -> dict:
        data = strength.load(strength.path(self.db_path.parent, self.demo))
        A = self._analysis()
        quality = (A or {}).get("fitness", {}).get("quality")
        today = date.today()
        store = Store(self.db_path)
        try:
            health, _ = analytics.resolve_health(store)
            km = strength.run_km_by_day(store, today - timedelta(days=800))
        finally:
            store.close()
        return strength.summarize(data, today, run_quality=quality,
                                  health={k: health.get(k) for k in ("hrv", "rhr")}, run_km=km,
                                  garmin_weight=health.get("weight"))

    def change_strength(self, body: dict) -> dict:
        with self.lock:
            file = strength.path(self.db_path.parent, self.demo)
            data = strength.load(file)
            if body.get("action") == "save":
                strength.upsert(data, body.get("workout") or {})
            elif body.get("action") == "delete":
                strength.delete(data, int(body["id"]))
            elif body.get("action") == "day":
                strength.set_day(data, body.get("day") or {})
            else:
                raise ValueError("unknown action")
            strength.save(file, data)
        return self.strength()

    # ---- phone app ----
    def phone_sync(self, body: dict) -> dict:
        changes = body.get("changes") or []
        day_changes = body.get("days") or []
        if not isinstance(changes, list) or not isinstance(day_changes, list):
            raise ValueError("changes must be a list")
        with self.lock:
            file = strength.path(self.db_path.parent, self.demo)
            data = strength.load(file)
            result = strength.merge(data, changes, int(body.get("since") or 0), day_changes)
            strength.save(file, data)
        # where else the phone can reach this PC: home addresses and, when running, Tailscale
        ts = phone.tailscale()
        result["addresses"] = phone.lan_addresses() + ([ts["ip"]] if ts else [])
        result["dashboard_url"] = f"http://{ts['name'] or ts['ip']}:{self.port}/" if ts else None
        result["known_exercises"] = sorted({e["name"] for w in data["workouts"] for e in w["exercises"]} | set(strength.REGIONS))
        return result

    def phone_info(self) -> dict:
        svc = self.phone_service
        ts = phone.tailscale()
        return {"devices": self.pairing.devices(), "code": self.pairing.code_info(), "port": phone.PORT, "tailscale": ts,
                "addresses": phone.lan_addresses(), "running": bool(svc and svc.httpd), "error": svc.error if svc else None}

    def change_phone(self, body: dict) -> dict:
        if body.get("action") == "code":
            self.pairing.new_code()
        elif body.get("action") == "remove":
            self.pairing.remove(str(body.get("id")))
        else:
            raise ValueError("unknown action")
        return self.phone_info()

    def strength_csv(self) -> bytes:
        return strength.to_csv(strength.load(strength.path(self.db_path.parent, self.demo))).encode("utf-8-sig")

    def change_plan(self, body: dict) -> dict:
        with self.lock:
            plan.save(plan.path(self.db_path.parent, self.demo), None if body.get("clear") else plan.validate(body))
        return self.plan()

    # ---- Ask tab (Claude Code on your own plan; see ask.py) ----
    def ask_info(self) -> dict:
        exe = ask.find_claude()
        return {"available": bool(exe), "model": ask.MODEL, "demo": self.demo,
                "reason": None if exe else "Claude Code isn't installed for this Windows account."}

    def ask_snapshot(self) -> Path:
        """Write the data Claude reads, unless nothing has changed since the last time."""
        data_dir = self.db_path.parent
        out = ask.folder(data_dir, self.demo)
        sources = [self.db_path, strength.path(data_dir, self.demo), data_dir / "analysis.json",
                   plan.path(data_dir, self.demo), experiments.path(data_dir, self.demo)]
        stamp, stamp_file = ask.snapshot_stamp(sources), out / "stamp.txt"
        if (out / "data.db").exists() and stamp_file.exists() and stamp_file.read_text(encoding="utf-8") == stamp:
            return out
        ask.write_snapshot(out, json.loads(self.dashboard()), strength.load(strength.path(data_dir, self.demo)),
                           self.strength(), self._analysis(), self.plan(), self.experiments())
        stamp_file.write_text(stamp, encoding="utf-8")
        return out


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

        def _local_host(self) -> bool:
            """Refuse requests addressed to any other name (blocks DNS-rebinding pages from reading the data)."""
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]").lower().rstrip(".")
            if host in ("127.0.0.1", "localhost", "::1"):
                return True
            # Over Tailscale (only on the tailnet listener): this PC's tailnet address or names.
            if getattr(self.server, "tailnet", False):
                ts = phone.tailscale() or {}
                names = {ts.get("ip"), ts.get("name"), (ts.get("name") or "").split(".")[0], socket.gethostname().lower()}
                if host in {n.lower() for n in names if n}:
                    return True
            self._json({"error": "forbidden host"}, 403)
            return False

        def do_GET(self) -> None:
            if not self._local_host():
                return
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
                elif url.path == "/api/experiments":
                    self._json(app.experiments())
                elif url.path == "/api/plan":
                    self._json(app.plan())
                elif url.path == "/api/strength":
                    self._json(app.strength())
                elif url.path == "/api/phone":
                    self._json(app.phone_info())
                elif url.path == "/api/ask":
                    self._json(app.ask_info())
                elif url.path == "/api/strength.csv":
                    body = app.strength_csv()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/csv; charset=utf-8")
                    self.send_header("Content-Disposition", f'attachment; filename="workouts-{date.today().isoformat()}.csv"')
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(body)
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
            if not self._local_host():
                return
            # Only same-origin pages may trigger a sync or change saved settings.
            origin = self.headers.get("Origin", "")
            host = self.headers.get("Host", "")
            if origin and origin not in (f"http://{host}",):
                self._json({"error": "forbidden"}, 403)
                return
            route = urlparse(self.path).path
            if route == "/api/sync":
                self._json({"started": app.start_sync(), "demo": app.demo})
                return
            if route == "/api/ask":
                self._ask()
                return
            if route not in ("/api/experiments", "/api/plan", "/api/strength", "/api/phone"):
                self._json({"error": "not found"}, 404)
                return
            if not (self.headers.get("Content-Type") or "").startswith("application/json"):
                self._json({"error": "expected application/json"}, 415)
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if length > 100_000:
                    raise ValueError("request too large")
                body = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("expected a JSON object")
                handler = {"/api/experiments": app.change_experiments, "/api/plan": app.change_plan,
                           "/api/strength": app.change_strength, "/api/phone": app.change_phone}[route]
                self._json(handler(body))
            except (ValueError, KeyError, TypeError) as exc:
                self._json({"error": str(exc) or type(exc).__name__}, 400)
            except Exception as exc:
                self._json({"error": f"{type(exc).__name__}: {exc}"}, 500)

        def _ask(self) -> None:
            """Stream Claude's answer as one JSON object per line (see ask.Translator for the events)."""
            if not (self.headers.get("Content-Type") or "").startswith("application/json"):
                self._json({"error": "expected application/json"}, 415)
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if length > 50_000:
                    raise ValueError("request too large")
                body = json.loads(self.rfile.read(length) or b"{}")
                question = str(body.get("question") or "").strip()
                session = body.get("session_id") or None
                if not question or len(question) > ask.MAX_QUESTION:
                    raise ValueError(f"Ask a question of up to {ask.MAX_QUESTION} characters.")
                if session is not None and not ask.SESSION_RE.match(str(session)):
                    raise ValueError("bad session id")
                units = "km" if body.get("units") == "km" else "mi"
            except (ValueError, TypeError, AttributeError) as exc:
                self._json({"error": str(exc)}, 400)
                return
            exe = ask.find_claude()
            if not exe:
                self._json({"error": app.ask_info()["reason"]}, 503)
                return
            if not app.ask_busy.acquire(blocking=False):
                self._json({"error": "Still answering the last question."}, 409)
                return
            try:
                self.send_response(200)
                self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()

                def send(item: dict) -> None:
                    self.wfile.write((json.dumps(item) + "\n").encode("utf-8"))
                    self.wfile.flush()

                send({"type": "status", "text": "Getting your data ready…"})
                try:
                    out = app.ask_snapshot()
                except Exception as exc:
                    send({"type": "done", "session_id": session, "error": f"Could not prepare the data: {type(exc).__name__}: {exc}"})
                    return
                meta = json.loads(app.dashboard()).get("meta") or {}
                send({"type": "status", "text": "Asking Claude…"})
                answer = ask.run(exe, out, question, units=units, today=date.today().isoformat(),
                                 last_sync=meta.get("last_sync"), resume=session)
                try:
                    for item in answer:
                        send(item)
                finally:
                    answer.close()          # stops Claude if the page went away
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass
            finally:
                app.ask_busy.release()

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


class TailnetDashboard:
    """Also serves the dashboard on this PC's Tailscale address, so your own devices can open it
    from anywhere. Nothing else can reach that address: Tailscale only routes traffic between
    devices signed in to your account. Waits for Tailscale if it starts after the dashboard."""

    def __init__(self, app: "App", port: int) -> None:
        self.app, self.port = app, port
        self.httpd: ThreadingHTTPServer | None = None
        self.stopped = threading.Event()

    def start(self) -> None:
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        while not self.stopped.is_set():
            if self.httpd is None:
                phone._ts_cache["at"] = 0
                ts = phone.tailscale()
                if ts:
                    try:
                        self.httpd = ThreadingHTTPServer((ts["ip"], self.port), make_handler(self.app))
                        self.httpd.tailnet = True
                        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
                    except OSError:
                        self.httpd = None
            self.stopped.wait(30)

    def stop(self) -> None:
        self.stopped.set()
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()


def serve(db_path: Path, *, demo: bool = False, port: int = 8765, open_browser: bool = True,
          phone_sync: bool = True, tailnet: bool = True) -> None:
    app = App(db_path, demo)
    app.port = port
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(app))
    remote = TailnetDashboard(app, port) if tailnet and not demo else None
    if remote:
        remote.start()
    url = f"http://127.0.0.1:{port}/"
    print(f"Dashboard running at {url}  (Ctrl+C to stop)")
    if phone_sync and not demo:
        app.phone_service = phone.PhoneService(app.pairing, app.phone_sync)
        if app.phone_service.start():
            print(f"Phone sync listening on the home network, port {phone.PORT}")
        else:
            print(f"Phone sync off: {app.phone_service.error}")
    if open_browser:
        import webbrowser
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if app.phone_service:
            app.phone_service.stop()
        if remote:
            remote.stop()
        server.server_close()
