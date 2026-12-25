"""Load the untouched seed snapshot + app-state tables into Postgres (Supabase), then apply RLS.

  DATABASE_URL=postgresql://postgres:...@db.<ref>.supabase.co:5432/postgres python scripts/load_supabase.py [--reset]

Use the DIRECT or SESSION-pooler connection string (not transaction pooler: the approval commit uses an advisory lock).
"""
import argparse
import os
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from setuforge.store import APP_DDL, APP_TABLES  # noqa: E402

TYPE = {"INTEGER": "BIGINT", "REAL": "DOUBLE PRECISION"}


def table_ddl(src: sqlite3.Connection, name: str) -> str:
    cols = src.execute(f'PRAGMA table_info("{name}")').fetchall()
    pk = [c[1] for c in sorted((c for c in cols if c[5]), key=lambda c: c[5])]
    parts = [f'"{c[1]}" {TYPE.get(c[2].upper(), "TEXT")}' + (" NOT NULL" if c[3] or c[5] else "") for c in cols]
    if pk:
        parts.append("PRIMARY KEY (" + ",".join(f'"{k}"' for k in pk) + ")")
    return f'CREATE TABLE "{name}" ({", ".join(parts)})'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=os.environ.get("DATABASE_URL"))
    ap.add_argument("--reset", action="store_true", help="drop existing SetuForge tables first")
    ap.add_argument("--dry-run", action="store_true", help="print DDL only")
    a = ap.parse_args()
    src = sqlite3.connect(ROOT / "seed" / "setuforge_operations.db")
    tables = [r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    views = [(r[0], r[1]) for r in src.execute("SELECT name, sql FROM sqlite_master WHERE type='view'")]
    if a.dry_run:
        for t in tables:
            print(table_ddl(src, t) + ";")
        return
    if not a.url or not a.url.startswith("postgres"):
        sys.exit("Set DATABASE_URL to the Supabase Postgres connection string.")
    import psycopg
    with psycopg.connect(a.url) as c:
        if a.reset:
            for v, _ in views:
                c.execute(f'DROP VIEW IF EXISTS "{v}"')
            for t in tables + APP_TABLES:
                c.execute(f'DROP TABLE IF EXISTS "{t}" CASCADE')
        for t in tables:
            c.execute(table_ddl(src, t))
            rows = src.execute(f'SELECT * FROM "{t}"').fetchall()
            if rows:
                cols = [d[0] for d in src.execute(f'SELECT * FROM "{t}" LIMIT 1').description]
                q = f'INSERT INTO "{t}" ({",".join(chr(34) + x + chr(34) for x in cols)}) VALUES ({",".join(["%s"] * len(cols))})'
                with c.cursor() as cur:
                    cur.executemany(q, rows)
            print(f"{t}: {len(rows)} rows")
        for v, sql in views:
            c.execute(sql)
        for ddl in APP_DDL:
            c.execute(ddl)
        c.execute((ROOT / "supabase" / "rls.sql").read_text())
        print("RLS applied. Next: create Auth users and set app_metadata.role (analyst/approver/viewer).")


if __name__ == "__main__":
    main()
