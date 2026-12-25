"""Durable state. One interface, two backends: SQLite (local/tests) and Postgres (Supabase).

DATABASE_URL=postgresql://...  -> Supabase/Postgres (live)     anything else -> SQLite file path (local)
Operational seed tables and app-state tables live in the same database.
"""
from __future__ import annotations

import atexit
import json
import os
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone

from . import calc

APP_DDL = [
    """CREATE TABLE IF NOT EXISTS plans(plan_id TEXT PRIMARY KEY, incident_id TEXT NOT NULL, version INTEGER NOT NULL, status TEXT NOT NULL,
       planner TEXT, source TEXT, allocations_json TEXT NOT NULL, validation_json TEXT NOT NULL, params_json TEXT, snapshot_version TEXT,
       authority_limit DOUBLE PRECISION, created_by TEXT, created_at TEXT, decided_by TEXT, decided_at TEXT, reason TEXT)""",
    """CREATE TABLE IF NOT EXISTS approvals(approval_id TEXT PRIMARY KEY, plan_id TEXT NOT NULL, plan_version INTEGER NOT NULL, actor_id TEXT NOT NULL,
       idempotency_key TEXT UNIQUE NOT NULL, decision TEXT NOT NULL, result_json TEXT, created_at TEXT)""",
    """CREATE TABLE IF NOT EXISTS reservations(res_id TEXT PRIMARY KEY, plan_id TEXT NOT NULL, resource_type TEXT NOT NULL, resource_id TEXT NOT NULL,
       qty INTEGER NOT NULL, created_at TEXT)""",
    """CREATE TABLE IF NOT EXISTS notifications(notif_id TEXT PRIMARY KEY, plan_id TEXT NOT NULL, recipient_alias TEXT NOT NULL, idempotency_key TEXT UNIQUE NOT NULL,
       status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT, provider TEXT, provider_mode TEXT, provider_request_id TEXT,
       created_by TEXT, created_at TEXT, updated_at TEXT)""",
    """CREATE TABLE IF NOT EXISTS evidence_claims(claim_id TEXT PRIMARY KEY, kind TEXT NOT NULL, text TEXT NOT NULL, supplier_id TEXT, component_id TEXT,
       plant_id TEXT, status TEXT NOT NULL, reported_by TEXT, created_at TEXT, supporting_doc TEXT)""",
    """CREATE TABLE IF NOT EXISTS chat_messages(msg_id TEXT PRIMARY KEY, actor_id TEXT, role TEXT, content TEXT, created_at TEXT)""",
    """CREATE TABLE IF NOT EXISTS trace_events(event_id TEXT PRIMARY KEY, ts TEXT, actor_id TEXT, kind TEXT, name TEXT, input_json TEXT, output_json TEXT,
       outcome TEXT, ms INTEGER)""",
    """CREATE TABLE IF NOT EXISTS model_usage(usage_id TEXT PRIMARY KEY, ts TEXT, actor_id TEXT, mode TEXT, model TEXT, purpose TEXT, input_tokens INTEGER,
       output_tokens INTEGER, cache_read_tokens INTEGER, latency_ms INTEGER, tool_calls INTEGER, ok INTEGER, error TEXT)""",
    """CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT)""",
]
APP_TABLES = ["plans", "approvals", "reservations", "notifications", "evidence_claims", "chat_messages", "trace_events", "model_usage", "settings"]


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def uid() -> str:
    return uuid.uuid4().hex[:16]


class Tx:
    def __init__(self, conn, kind):
        self.c, self.kind = conn, kind

    def _sql(self, sql):
        return sql.replace("%", "%%").replace("?", "%s") if self.kind == "pg" else sql

    def q(self, sql, params=()):
        cur = self.c.execute(self._sql(sql), tuple(params))
        if self.kind == "sqlite":
            return [dict(r) for r in cur.fetchall()]
        return list(cur.fetchall()) if cur.description else []

    def one(self, sql, params=()):
        r = self.q(sql, params)
        return r[0] if r else None

    def x(self, sql, params=()):
        return self.c.execute(self._sql(sql), tuple(params)).rowcount

    def snapshot(self) -> calc.Snapshot:
        if self.kind == "pg":  # one round trip instead of one per table
            cols = ", ".join(f"(SELECT coalesce(json_agg(x), '[]'::json) FROM {n} x) AS {n}" for n in calc.TABLES)
            return calc.Snapshot.from_tables(self.one(f"SELECT {cols}"))
        return calc.Snapshot.from_tables({n: self.q(f"SELECT * FROM {n}") for n in calc.TABLES})

    def setting(self, key, default=None):
        r = self.one("SELECT value FROM settings WHERE key=?", (key,))
        return r["value"] if r else default

    def reserved(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for r in self.q("SELECT resource_id, SUM(qty) AS q FROM reservations WHERE resource_type='SUPPLIER_CAPACITY' GROUP BY resource_id"):
            out[r["resource_id"]] = int(r["q"])
        return out

    def trace(self, actor, kind, name, inp=None, out=None, outcome="OK", ms=0):
        self.x("INSERT INTO trace_events(event_id,ts,actor_id,kind,name,input_json,output_json,outcome,ms) VALUES(?,?,?,?,?,?,?,?,?)",
               (uid(), now(), actor, kind, name, json.dumps(inp, default=str)[:4000], json.dumps(out, default=str)[:4000], outcome, ms))


_POOLS: dict = {}
_POOL_LOCK = threading.Lock()


def _pool(url: str):
    """One small connection pool per database URL (opening a new TLS connection per operation was the main delay)."""
    with _POOL_LOCK:
        if url not in _POOLS:
            from psycopg.rows import dict_row
            from psycopg_pool import ConnectionPool
            _POOLS[url] = ConnectionPool(url, min_size=1, max_size=8, open=True, timeout=30,
                                         kwargs=dict(row_factory=dict_row, autocommit=False), check=ConnectionPool.check_connection)
            atexit.register(_POOLS[url].close)
        return _POOLS[url]


class Store:
    def __init__(self, url: str | None = None):
        self.url = url or os.environ.get("DATABASE_URL") or str(calc_default_path())
        self.kind = "pg" if self.url.startswith(("postgres://", "postgresql://")) else "sqlite"

    @property
    def mode(self) -> str:
        return "SUPABASE_POSTGRES" if self.kind == "pg" else "LOCAL_SQLITE"

    @contextmanager
    def tx(self, write: bool = False, lock: bool = False):
        if self.kind == "sqlite":
            conn = sqlite3.connect(self.url, timeout=30, isolation_level=None)
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN IMMEDIATE" if (write or lock) else "BEGIN")
        else:
            conn = _pool(self.url).getconn()
        try:
            if self.kind == "pg" and lock:  # serialises approval commits across workers/processes
                conn.execute("SELECT pg_advisory_xact_lock(727001)")
            yield Tx(conn, self.kind)
            conn.commit() if self.kind == "pg" else conn.execute("COMMIT")
        except BaseException:
            conn.rollback() if self.kind == "pg" else conn.execute("ROLLBACK")
            raise
        finally:
            conn.close() if self.kind == "sqlite" else _pool(self.url).putconn(conn)

    def init_schema(self):
        with self.tx(write=True) as t:
            for ddl in APP_DDL:
                t.x(ddl)

    def ping(self) -> bool:
        with self.tx() as t:
            return t.one("SELECT count(*) AS n FROM suppliers")["n"] > 0


def calc_default_path():
    from pathlib import Path
    return Path(__file__).resolve().parent.parent / "runtime" / "setuforge.db"


def bootstrap_local(url: str | None = None, reset: bool = False) -> Store:
    """Create the local runtime DB from the untouched seed snapshot, then add app tables."""
    import shutil
    from pathlib import Path
    st = Store(url)
    if st.kind == "sqlite":
        p = Path(st.url)
        p.parent.mkdir(parents=True, exist_ok=True)
        if reset or not p.exists():
            shutil.copyfile(Path(__file__).resolve().parent.parent / "seed" / "setuforge_operations.db", p)
    st.init_schema()
    return st
