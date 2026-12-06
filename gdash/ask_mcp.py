"""Read-only SQL tool for the dashboard's Ask tab, as a minimal MCP server over stdio.

Claude Code starts this script (``python ask_mcp.py <database>``) and calls its one tool,
``sql``, to compute answers from the snapshot database the dashboard writes. The database is
opened read-only and every query is checked to be a single SELECT, so nothing can be changed.

Standard library only, and no imports from the gdash package, so it runs from any folder.
"""

from __future__ import annotations

import json
import sqlite3
import sys
import time

MAX_ROWS = 400            # rows returned to the model per query
MAX_SECONDS = 10.0        # a runaway query is stopped after this long
PROTOCOL = "2025-06-18"   # used only if the client does not say which version it speaks

TOOL = {
    "name": "sql",
    "description": (
        "Run one read-only SQLite SELECT (or WITH ... SELECT) against the runner's data and get the "
        "rows back as JSON. Tables and columns are described in README.md. Prefer aggregating in SQL "
        "(AVG, SUM, COUNT, GROUP BY strftime(...)) to fetching raw rows. At most "
        f"{MAX_ROWS} rows are returned."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {"query": {"type": "string", "description": "A single SELECT statement."}},
        "required": ["query"],
        "additionalProperties": False,
    },
}


# Everything a SELECT needs, and nothing else: no ATTACH (reading other files), PRAGMA or writes.
_ALLOWED = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, getattr(sqlite3, "SQLITE_RECURSIVE", 33)}


def _authorize(action: int, *_args) -> int:
    return sqlite3.SQLITE_OK if action in _ALLOWED else sqlite3.SQLITE_DENY


def connect(path: str) -> sqlite3.Connection:
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, check_same_thread=False)
    db.execute("PRAGMA query_only = ON")
    db.set_authorizer(_authorize)
    return db


def run_query(db: sqlite3.Connection, query: str) -> dict:
    q = (query or "").strip().rstrip(";").strip()
    if not q:
        raise ValueError("empty query")
    first = q.split(None, 1)[0].lower()
    if first not in ("select", "with"):
        raise ValueError("only SELECT queries are allowed")
    started = time.monotonic()
    db.set_progress_handler(lambda: 1 if time.monotonic() - started > MAX_SECONDS else 0, 10_000)
    try:
        cur = db.execute(q)
        cols = [c[0] for c in cur.description or []]
        rows = cur.fetchmany(MAX_ROWS + 1)
    except sqlite3.OperationalError as exc:
        if "interrupted" in str(exc):
            raise ValueError(f"query took longer than {MAX_SECONDS:.0f} s; aggregate more or add a WHERE") from None
        raise
    finally:
        db.set_progress_handler(None, 0)
    out = {"columns": cols, "rows": [list(r) for r in rows[:MAX_ROWS]]}
    if len(rows) > MAX_ROWS:
        out["truncated"] = f"only the first {MAX_ROWS} rows are shown; aggregate or add LIMIT"
    return out


def handle(db: sqlite3.Connection, msg: dict) -> dict | None:
    """Answer one JSON-RPC message; notifications (no id) get no reply."""
    method, mid = msg.get("method"), msg.get("id")
    if mid is None:
        return None
    if method == "initialize":
        version = (msg.get("params") or {}).get("protocolVersion") or PROTOCOL
        result = {"protocolVersion": version, "capabilities": {"tools": {}},
                  "serverInfo": {"name": "garmin-dashboard", "version": "1.0"}}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": [TOOL]}
    elif method == "tools/call":
        params = msg.get("params") or {}
        if params.get("name") != "sql":
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": "unknown tool"}}
        try:
            data = run_query(db, (params.get("arguments") or {}).get("query", ""))
            result = {"content": [{"type": "text", "text": json.dumps(data, default=str)}], "isError": False}
        except (ValueError, sqlite3.Error) as exc:
            result = {"content": [{"type": "text", "text": f"Query failed: {exc}"}], "isError": True}
    else:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method not found: {method}"}}
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def main() -> None:
    db = connect(sys.argv[1])
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        reply = handle(db, msg) if isinstance(msg, dict) else None
        if reply is not None:
            sys.stdout.write(json.dumps(reply) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
