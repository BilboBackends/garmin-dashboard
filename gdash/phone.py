"""Sync service for the phone app.

The dashboard itself only listens on 127.0.0.1. This module adds a second, deliberately small
listener on the home network (port 8766) that answers three requests and nothing else:

    GET  /phone/hello   which app this is (lets the phone confirm it found the right PC)
    POST /phone/pair    swap a short one-time code, shown on the dashboard, for a long key
    POST /phone/sync    exchange workout changes; needs the key

Pairing codes last ten minutes and stop working after ten wrong guesses. Keys are 256-bit
random values; only their SHA-256 hashes are stored (in phone.json in the data folder), and a
device can be removed from the dashboard at any time. The PC announces itself on the network
(mDNS / DNS-SD, service type _gdash._tcp) so the phone finds it without an IP address.

Away from home the phone reaches the same listener through Tailscale (a private network of your own
devices, encrypted end to end): each sync tells the phone the PC's Tailscale address, and the app
tries it when the home address does not answer.

Traffic is plain HTTP on the home network. The key is sent with each sync, so anyone able to
watch your Wi-Fi traffic could copy it; on a home network with WPA2/WPA3 that is an acceptable
trade-off for now (HTTPS with a pinned certificate is a possible later step).
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import shutil
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable

PORT = 8766
SERVICE_TYPE = "_gdash._tcp.local."
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"   # no 0/O, 1/I/L
CODE_TTL = 600
MAX_FAILURES = 10
MAX_BODY = 1_000_000


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Pairing:
    def __init__(self, data_dir: Path, demo: bool = False) -> None:
        self.file = data_dir / ("phone.demo.json" if demo else "phone.json")
        self.lock = threading.Lock()
        self.code: str | None = None
        self.expires = 0.0
        self.failures = 0
        try:
            self.state = json.loads(self.file.read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            self.state = {"devices": []}

    def _save(self) -> None:
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=1), encoding="utf-8")
        tmp.replace(self.file)

    def new_code(self) -> dict:
        with self.lock:
            self.code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))
            self.expires = time.time() + CODE_TTL
            self.failures = 0
            return self.code_info()

    def code_info(self) -> dict | None:
        if not self.code or time.time() > self.expires:
            return None
        return {"code": f"{self.code[:4]}-{self.code[4:]}", "expires_in": int(self.expires - time.time())}

    def pair(self, code: str, device: str) -> str:
        with self.lock:
            if not self.code or time.time() > self.expires or self.failures >= MAX_FAILURES:
                raise PermissionError("No pairing code is active. Press 'Pair a phone' on the dashboard's Strength tab.")
            given = str(code or "").upper().replace("-", "").replace(" ", "")
            if not hmac.compare_digest(given.encode(), self.code.encode()):
                self.failures += 1
                raise PermissionError("That code is not right. Check the code on the dashboard and try again.")
            token = secrets.token_urlsafe(32)
            self.state["devices"].append({"id": secrets.token_hex(6), "name": " ".join(str(device or "Phone").split())[:60],
                                          "token_sha256": _hash(token), "paired_at": int(time.time()), "last_seen": None})
            self.code = None
            self._save()
            return token

    def check(self, token: str) -> dict | None:
        if not token:
            return None
        h = _hash(token)
        with self.lock:
            for d in self.state["devices"]:
                if hmac.compare_digest(d["token_sha256"], h):
                    d["last_seen"] = int(time.time())
                    self._save()
                    return d
        return None

    def devices(self) -> list[dict]:
        return [{k: v for k, v in d.items() if k != "token_sha256"} for d in self.state["devices"]]

    def remove(self, device_id: str) -> None:
        with self.lock:
            before = len(self.state["devices"])
            self.state["devices"] = [d for d in self.state["devices"] if d["id"] != device_id]
            if len(self.state["devices"]) == before:
                raise KeyError(device_id)
            self._save()


TAILNET = ipaddress.ip_network("100.64.0.0/10")      # the range Tailscale assigns addresses from
_ts_cache: dict = {"at": 0.0, "value": None}


def _is_tailnet(ip: str) -> bool:
    try:
        return ipaddress.ip_address(ip) in TAILNET
    except ValueError:
        return False


def tailscale() -> dict | None:
    """This PC's Tailscale address and name, or None when Tailscale is not running.
    {"ip": "100.x.y.z", "name": "machine.tailnet.ts.net" or None}. Cached for a minute."""
    if time.time() - _ts_cache["at"] < 60:
        return _ts_cache["value"]
    value = None
    exe = shutil.which("tailscale") or next((str(c) for c in (Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Tailscale" / "tailscale.exe",)
                                              if c.exists()), None)
    if exe:
        try:
            out = subprocess.run([exe, "status", "--json"], capture_output=True, text=True, timeout=5,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            st = json.loads(out.stdout or "{}")
            me = st.get("Self") or {}
            ips = [ip for ip in me.get("TailscaleIPs") or [] if _is_tailnet(ip)]
            if st.get("BackendState") == "Running" and ips:
                value = {"ip": ips[0], "name": (me.get("DNSName") or "").rstrip(".") or None}
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    if value is None:      # no CLI: look for a tailnet address on this machine
        ip = next((a for a in _all_addresses() if _is_tailnet(a)), None)
        value = {"ip": ip, "name": None} if ip else None
    _ts_cache.update(at=time.time(), value=value)
    return value


def _all_addresses() -> list[str]:
    try:
        return socket.gethostbyname_ex(socket.gethostname())[2]
    except OSError:
        return []


def lan_addresses() -> list[str]:
    """IPv4 addresses a phone on the same home network could use (not the Tailscale one)."""
    found = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))          # no packet is sent; this just picks the outgoing interface
            found.append(s.getsockname()[0])
    except OSError:
        pass
    try:
        for ip in _all_addresses():
            if ip not in found and not ip.startswith(("127.", "169.254.")):
                found.append(ip)
    except OSError:
        pass
    return [ip for ip in found if not _is_tailnet(ip)]


def make_handler(pairing: Pairing, sync: Callable[[dict], dict]) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "gdash-phone"
        sys_version = ""

        def log_message(self, *args) -> None:
            pass

        def _json(self, payload: dict, status: int = 200) -> None:
            body = json.dumps(payload, separators=(",", ":")).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if self.path == "/phone/hello":
                self._json({"app": "gdash", "api": 1, "name": socket.gethostname()})
            else:
                self._json({"error": "not found"}, 404)

        def do_POST(self) -> None:
            if self.path not in ("/phone/pair", "/phone/sync"):
                self._json({"error": "not found"}, 404)
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if length > MAX_BODY:
                    raise ValueError("request too large")
                body = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("expected a JSON object")
                if self.path == "/phone/pair":
                    token = pairing.pair(body.get("code"), body.get("device"))
                    self._json({"token": token, "name": socket.gethostname()})
                    return
                auth = self.headers.get("Authorization") or ""
                device = pairing.check(auth[7:] if auth.startswith("Bearer ") else "")
                if device is None:
                    self._json({"error": "This phone is not paired, or was removed. Pair it again from the dashboard."}, 401)
                    return
                self._json(sync(body))
            except PermissionError as exc:
                self._json({"error": str(exc)}, 403)
            except (ValueError, TypeError) as exc:
                self._json({"error": str(exc)}, 400)
            except Exception as exc:
                self._json({"error": f"{type(exc).__name__}: {exc}"}, 500)

    return Handler


class PhoneService:
    """Runs the LAN listener and the mDNS announcement in background threads."""

    def __init__(self, pairing: Pairing, sync: Callable[[dict], dict], port: int = PORT) -> None:
        self.pairing, self.sync, self.port = pairing, sync, port
        self.httpd: ThreadingHTTPServer | None = None
        self.zc = None
        self.error: str | None = None

    def start(self) -> bool:
        try:
            self.httpd = ThreadingHTTPServer(("0.0.0.0", self.port), make_handler(self.pairing, self.sync))
        except OSError as exc:
            self.error = f"could not listen on port {self.port}: {exc}"
            return False
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        threading.Thread(target=self._announce, daemon=True).start()   # registration takes a second or two
        return True

    def _announce(self) -> None:
        try:
            from zeroconf import ServiceInfo, Zeroconf

            host = socket.gethostname()
            zc = Zeroconf()
            zc.register_service(ServiceInfo(SERVICE_TYPE, f"Garmin dashboard on {host}.{SERVICE_TYPE}",
                                            port=self.port, parsed_addresses=lan_addresses(), server=f"{host}.local.",
                                            properties={"api": "1"}))
            self.zc = zc
        except Exception as exc:  # discovery is a convenience; the phone can also use an IP address
            self.error = f"network announcement unavailable ({type(exc).__name__}); enter the PC's address in the app"

    def stop(self) -> None:
        if self.zc:
            try:
                self.zc.unregister_all_services()
                self.zc.close()
            except Exception:
                pass
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
