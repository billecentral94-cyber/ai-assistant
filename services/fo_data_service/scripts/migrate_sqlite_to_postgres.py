r"""
One-time migration helper: copies local SQLite fo_data.db into PostgreSQL (e.g. Neon Free Tier).

Usage (PowerShell from services/fo_data_service):
  $env:TARGET_DATABASE_URL = "postgresql://user:pass@ep-xxx.neon.tech/neondb?sslmode=require"
  .venv\Scripts\python.exe scripts\migrate_sqlite_to_postgres.py --option-days 14

Keeps 100% of analytics_* and futures_snapshots tables (compact, required for ML retraining)
and copies the most recent N days of raw option_chain_snapshots so Neon's 1 GB free tier
has generous room for years of future growth.
"""

import argparse
import os
import sys
from datetime import datetime, timedelta, timezone

import pandas as pd
from sqlalchemy import create_engine, text

SVC_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SVC_DIR)

from db.models import Base

COMPACT_TABLES = [
    "futures_snapshots",
    "analytics_pcr",
    "analytics_futures_buildup",
    "analytics_iv",
    "analytics_oi_walls",
    "analytics_max_pain",
]


def normalize_pg_url(url: str) -> str:
    if url.startswith("postgres://"):
        return "postgresql://" + url[len("postgres://"):]
    return url


def copy_table(src_engine, dst_engine, table: str, where_sql: str = "", chunksize: int = 5000):
    query = f"SELECT * FROM {table}"
    if where_sql:
        query += f" WHERE {where_sql}"

    total = 0
    with src_engine.connect() as s_conn:
        for chunk in pd.read_sql_query(text(query), s_conn, chunksize=chunksize):
            if chunk.empty:
                continue
            # Drop auto-increment id so Postgres assigns clean serial IDs without sequence conflicts
            if "id" in chunk.columns:
                chunk = chunk.drop(columns=["id"])
            # Localize naive IST captured_at timestamps from SQLite so Postgres timestamptz stores true IST instant
            if "captured_at" in chunk.columns:
                ts = pd.to_datetime(chunk["captured_at"], errors="coerce")
                if ts.dt.tz is None:
                    ts = ts.dt.tz_localize("Asia/Kolkata", ambiguous="NaT", nonexistent="shift_forward")
                chunk["captured_at"] = ts
            if "created_at" in chunk.columns:
                cts = pd.to_datetime(chunk["created_at"], errors="coerce")
                if cts.dt.tz is None:
                    cts = cts.dt.tz_localize("UTC")
                chunk["created_at"] = cts
            chunk.to_sql(table, dst_engine, if_exists="append", index=False, method="multi")
            total += len(chunk)
            print(f"  [{table}] migrated {total:,} rows...", flush=True)
    print(f"  [{table}] DONE ({total:,} rows).")


def main():
    parser = argparse.ArgumentParser(description="Migrate fo_data.db to PostgreSQL (Neon/Supabase)")
    parser.add_argument(
        "--sqlite-path",
        default=os.path.join(SVC_DIR, "fo_data.db"),
        help="Path to local SQLite fo_data.db",
    )
    parser.add_argument(
        "--target-url",
        default=os.environ.get("TARGET_DATABASE_URL", ""),
        help="Target PostgreSQL URL (or set TARGET_DATABASE_URL env var)",
    )
    parser.add_argument(
        "--option-days",
        type=int,
        default=14,
        help="Copy last N days of raw option_chain_snapshots (0 to skip, -1 for all)",
    )
    parser.add_argument(
        "--truncate",
        action="store_true",
        help="Clear target tables before importing (use for clean re-run)",
    )
    args = parser.parse_args()

    if not args.target_url:
        raise SystemExit("ERROR: Provide --target-url or set TARGET_DATABASE_URL.")
    if not os.path.exists(args.sqlite_path):
        raise SystemExit(f"ERROR: SQLite file not found: {args.sqlite_path}")

    pg_url = normalize_pg_url(args.target_url.strip())
    src_engine = create_engine(f"sqlite:///{args.sqlite_path}")
    dst_engine = create_engine(pg_url, pool_pre_ping=True)

    print("Creating schema on target PostgreSQL...")
    Base.metadata.create_all(bind=dst_engine)

    tables_to_copy = list(COMPACT_TABLES)
    if args.option_days != 0:
        tables_to_copy.append("option_chain_snapshots")

    if args.truncate:
        print("Truncating target tables...")
        with dst_engine.begin() as conn:
            for tbl in tables_to_copy:
                conn.execute(text(f"TRUNCATE TABLE {tbl} RESTART IDENTITY CASCADE"))

    for tbl in COMPACT_TABLES:
        copy_table(src_engine, dst_engine, tbl)

    if args.option_days == -1:
        copy_table(src_engine, dst_engine, "option_chain_snapshots")
    elif args.option_days > 0:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=args.option_days)).strftime("%Y-%m-%d %H:%M:%S")
        copy_table(
            src_engine,
            dst_engine,
            "option_chain_snapshots",
            where_sql=f"captured_at >= '{cutoff}'",
        )

    print("\nMigration complete! You can now add TARGET_DATABASE_URL as DATABASE_URL in GitHub Secrets.")


if __name__ == "__main__":
    main()
