"""Command line: python -m gdash <command>."""

from __future__ import annotations

import argparse
import json
from datetime import date, timedelta

from . import config
from .store import Store


def _shape(obj, depth: int = 0, limit: int = 4):
    """Structure of a JSON value with values replaced by their types."""
    if isinstance(obj, dict):
        if depth >= limit:
            return f"{{...{len(obj)} keys}}"
        return {k: _shape(v, depth + 1, limit) for k, v in obj.items()}
    if isinstance(obj, list):
        return [f"{len(obj)} items", _shape(obj[0], depth + 1, limit)] if obj else []
    return type(obj).__name__


def cmd_probe(args) -> None:
    """Call every endpoint once and save the response *shapes* (no values)."""
    from .api import ApiError, GarminClient
    from .sync import DAY_ENDPOINTS, RANGE_ENDPOINTS

    key = config.read_api_key()
    if not key:
        raise SystemExit(f"No API key found. Put it in {config.KEY_FILE} or set {config.KEY_ENV_VAR}.")
    client = GarminClient(key)
    print("token ok; scopes:", client.token_scopes())
    end = date.today() - timedelta(days=1)
    start = end - timedelta(days=6)
    s, e, d = start.isoformat(), end.isoformat(), end.isoformat()
    calls = [("profile", "/userprofile-service/userprofile/settings", None),
             ("hr_zones", "/biometric-service/heartRateZones/v2", None),
             ("activities", "/activitylist-service/activities/search/activities", {"start": 0, "limit": 3})]
    for prefix, template, style in RANGE_ENDPOINTS:
        calls.append((prefix, template.format(s=s, e=e),
                      {"startDate": s, "endDate": e} if style == "query" else None))
    for prefix, template, style in DAY_ENDPOINTS:
        calls.append((prefix, template.format(d=d), {"date": d} if style == "query" else None))
    report = {}
    for name, path, params in calls:
        try:
            body = client.get(path, params)
            report[name] = {"path": path, "shape": _shape(body)}
            print(f"  {name:12s} ok" if body is not None else f"  {name:12s} empty")
        except ApiError as exc:
            report[name] = {"path": path, "error": exc.status, "body": exc.body[:300]}
            print(f"  {name:12s} HTTP {exc.status}")
    out = config.data_dir() / "probe.json"
    out.write_text(json.dumps(report, indent=1), encoding="utf-8")
    print(f"shapes written to {out}")


def _file_logger(path):
    """Print and append to a log file (the scheduled task runs without a console)."""
    from datetime import datetime

    if path.exists() and path.stat().st_size > 1_000_000:   # keep it small: start over past ~1 MB
        path.write_text("", encoding="utf-8")

    def log(line: str) -> None:
        print(line)
        with path.open("a", encoding="utf-8") as f:
            f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S}  {line}\n")
    return log


def cmd_sync(args) -> None:
    from .sync import run_sync

    log = _file_logger(config.data_dir() / "autosync.log") if args.log else print
    store = Store(config.db_path())
    ok = False
    try:
        log("sync started")
        ok = run_sync(store, since=date.fromisoformat(args.since) if args.since else None,
                      detail_days=args.detail_days, fit_which=args.files, fit_limit=args.file_limit,
                      full=args.full, log=log)
    except BaseException as exc:  # includes SystemExit for a missing key: record it before exiting
        log(f"sync failed: {exc}")
        raise
    finally:
        store.close()
    log("sync finished" if ok else "sync stopped early (rate limit); the next run resumes")
    if args.analyze and ok:
        from .lab import study

        try:
            study.run(log=lambda line: log(f"analysis: {line}"))
        except Exception as exc:
            log(f"analysis failed: {type(exc).__name__}: {exc}")
            raise SystemExit(1)


def cmd_open(args) -> None:
    """Open the dashboard, starting the server only if one is not already running."""
    import urllib.request
    import webbrowser

    url = f"http://127.0.0.1:{args.port}/"
    try:
        with urllib.request.urlopen(url + "api/sync", timeout=2) as resp:
            if resp.status == 200:
                webbrowser.open(url)
                print(f"Dashboard already running at {url}")
                return
    except OSError:
        pass
    from .server import serve

    serve(config.db_path(), port=args.port, open_browser=True)


def cmd_reprocess(args) -> None:
    from .sync import reprocess

    store = Store(config.db_path())
    try:
        reprocess(store, print)
    finally:
        store.close()


def cmd_analyze(args) -> None:
    from .lab import study

    study.run()


def cmd_serve(args) -> None:
    from .server import serve

    path = config.db_path(demo=args.demo)
    if args.demo and (args.regenerate or not path.exists()):
        from .demo import generate

        print("generating demo data (takes a few seconds)...")
        store = Store(path)
        try:
            generate(store)
        finally:
            store.close()
    serve(path, demo=args.demo, port=args.port, open_browser=not args.no_browser, phone_sync=not args.no_phone,
          tailnet=not args.no_tailscale)


def cmd_status(args) -> None:
    key = config.read_api_key()
    print("data folder :", config.data_dir())
    print("key file    :", config.KEY_FILE, "(found)" if key else "(NOT FOUND)")
    path = config.db_path()
    if not path.exists():
        print("database    : none yet, run `python -m gdash sync`")
        return
    store = Store(path)
    try:
        acts = store.activities()
        statuses: dict[str, int] = {}
        for a in acts:
            statuses[a["fit_status"].split(":")[0]] = statuses.get(a["fit_status"].split(":")[0], 0) + 1
        days = store.db.execute("SELECT MIN(date), MAX(date), COUNT(DISTINCT date) FROM daily").fetchone()
        print("last sync   :", store.get_state("last_sync"), "(last finished)")
        if store.get_state("last_sync_error"):
            print("sync failing:", store.get_state("last_sync_error"), "- last tried", store.get_state("last_sync_attempt"))
        print("activities  :", len(acts), statuses)
        print("daily data  :", f"{days[2]} days, {days[0]} to {days[1]}",
              f"({len(store.metric_catalog())} distinct metrics)")
    finally:
        store.close()


def main() -> None:
    parser = argparse.ArgumentParser(prog="gdash", description="Personal Garmin dashboard")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("sync", help="pull new data from Garmin")
    p.add_argument("--since", help="earliest date for daily health data (YYYY-MM-DD); default: all")
    p.add_argument("--detail-days", type=int, default=45,
                   help="days of per-day detail (sleep, HR, SpO2) to fetch; default 45")
    p.add_argument("--files", choices=("all", "runs"), default="all",
                   help="which activity files to download; default all")
    p.add_argument("--file-limit", type=int, help="download at most this many files per pass")
    p.add_argument("--full", action="store_true", help="re-walk the whole activity list")
    p.add_argument("--analyze", action="store_true", help="re-run the Analysis study after a successful sync")
    p.add_argument("--log", action="store_true", help="also append progress to autosync.log in the data folder")
    p.set_defaults(func=cmd_sync)

    p = sub.add_parser("open", help="open the dashboard, starting the server if it is not running")
    p.add_argument("--port", type=int, default=8765)
    p.set_defaults(func=cmd_open)

    p = sub.add_parser("serve", help="open the dashboard")
    p.add_argument("--demo", action="store_true", help="use generated demo data")
    p.add_argument("--regenerate", action="store_true", help="rebuild the demo data")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--no-browser", action="store_true")
    p.add_argument("--no-phone", action="store_true", help="do not start the phone-app sync service")
    p.add_argument("--no-tailscale", action="store_true", help="do not also serve the dashboard on this PC's Tailscale address")
    p.set_defaults(func=cmd_serve)

    sub.add_parser("probe", help="test the API key and record response shapes").set_defaults(func=cmd_probe)
    sub.add_parser("status", help="show what is stored locally").set_defaults(func=cmd_status)
    sub.add_parser("reprocess", help="recompute metrics from stored files").set_defaults(func=cmd_reprocess)
    sub.add_parser("analyze", help="run the training-response study (fills the Analysis tab)").set_defaults(func=cmd_analyze)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
