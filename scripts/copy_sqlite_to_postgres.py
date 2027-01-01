"""
Copy data from the local SQLite file into the PostgreSQL database in DATABASE_URL.

Usage (from the repo root, with DATABASE_URL set):
    python -m scripts.copy_sqlite_to_postgres --questions-only
    python -m scripts.copy_sqlite_to_postgres --source data/igcse_tutor.db

--questions-only copies just the past-paper question bank, which is what a new
server normally needs. Without it, accounts and quiz results are copied too;
login sessions and cached answers never are. The source is opened read-only, a
table that already has rows is refused, and it is all or nothing.
"""

import argparse
import sys
from pathlib import Path

from sqlalchemy import create_engine, func, inspect, select, text

import src.config as config
from src.database.db_init import DatabaseManager
from src.database.models import Base

NEVER_COPIED = {"sessions", "login_failures", "password_resets", "invite_codes", "ai_usage", "offline_cache"}


def copy(source: Path, target: DatabaseManager, questions_only: bool) -> dict[str, int]:
    """Copy rows table by table, parents first. Returns the rows copied."""
    if not target.is_postgres:
        raise SystemExit("DATABASE_URL is not set, so there is no PostgreSQL database to copy to.")
    source_engine = create_engine(f"sqlite:///file:{source.resolve().as_posix()}?mode=ro&uri=true")
    target.init_db()
    copied = {}
    try:
        with source_engine.connect() as src, target.engine.begin() as dst:
            available = inspect(src)
            for table in Base.metadata.sorted_tables:
                wanted = table.name == "paper_questions" if questions_only else table.name not in NEVER_COPIED
                if not wanted or not available.has_table(table.name):
                    continue
                present = {c["name"] for c in available.get_columns(table.name)}
                rows = src.execute(select(*[c for c in table.columns if c.name in present])).mappings().all()
                if not rows:
                    continue
                if dst.execute(select(func.count()).select_from(table)).scalar():
                    raise SystemExit(f"Stopped: {table.name} already has rows in PostgreSQL. Nothing was copied.")
                dst.execute(table.insert(), [dict(row) for row in rows])
                # Ids were copied, so move the counter past them for new rows.
                dst.execute(
                    text("SELECT setval(pg_get_serial_sequence(:table, 'id'), :last)"),
                    {"table": table.name, "last": max(row["id"] for row in rows)},
                )
                copied[table.name] = len(rows)
    finally:
        source_engine.dispose()
    return copied


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", type=Path, default=Path(config.database_path))
    parser.add_argument("--questions-only", action="store_true")
    args = parser.parse_args()
    if not args.source.is_file():
        print(f"SQLite file not found: {args.source}")
        return 1
    target = DatabaseManager()
    print(f"Copying {args.source} to {target.db_path}")
    for table, count in copy(args.source, target, args.questions_only).items():
        print(f"  {table}: {count}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
