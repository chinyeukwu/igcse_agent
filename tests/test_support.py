"""
Shared helpers for the test suites.

The suites used to run against the development database at data/igcse_tutor.db,
because init_database() takes no path and DatabaseManager falls back to that
location. Runs therefore collided with each other and with real data: the
registration check in test_phase1 failed on the second run onwards because the
user it creates was already there, and that expected-failure noise was exactly
the kind of thing a genuine regression could hide behind.

Calling use_temp_database() before any database work points the process at a
throwaway SQLite file for the lifetime of the run, via the IGCSE_DB_PATH
override in DatabaseManager._get_default_db_path().

This module is named test_support rather than conftest/fixtures because the
suites are plain scripts run as `python tests/<name>.py`, which puts tests/ on
sys.path[0] and makes `from test_support import ...` work without a package.
It is not in the CI suite list, so it is never collected as a suite itself.
"""

import atexit
import os
import shutil
import sys
import tempfile
import uuid
from pathlib import Path

_temp_dir: str | None = None
_temp_postgres: str | None = None


def use_temp_database() -> str:
    """
    Point this process at a throwaway database and create its tables.

    Safe to call more than once; later calls return the path already in use.
    Returns the path to the temporary database file.
    """
    global _temp_dir

    # The suites sign up freely; test_invites turns invites back on.
    os.environ["INVITE_ONLY"] = "false"

    if os.getenv("TEST_DATABASE_URL"):
        return _use_temp_postgres(os.environ["TEST_DATABASE_URL"])

    if _temp_dir is not None:
        return os.environ["IGCSE_DB_PATH"]

    project_root = str(Path(__file__).resolve().parent.parent)
    if project_root not in sys.path:
        sys.path.insert(0, project_root)

    _temp_dir = tempfile.mkdtemp(prefix="igcse-tests-")
    db_path = os.path.join(_temp_dir, "igcse_tutor_test.db")
    os.environ["IGCSE_DB_PATH"] = db_path

    from src.database import close_database, init_database

    # Drop any manager already built against the default path, so the override
    # applies even if something touched the database before this call.
    close_database()
    init_database()

    atexit.register(_cleanup)
    return db_path


def _use_temp_postgres(server_url: str) -> str:
    """
    Create a new database on the server TEST_DATABASE_URL points at, use it for
    this process, and drop it at exit. Existing databases are never touched.
    """
    global _temp_postgres

    if _temp_postgres is None:
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        import src.config as config
        from sqlalchemy import create_engine, text
        from src.database import close_database, init_database
        from src.database.db_init import postgres_url

        server = postgres_url(server_url)
        name = f"igcse_test_{uuid.uuid4().hex[:12]}"
        admin = create_engine(server, isolation_level="AUTOCOMMIT")

        def run(statement: str) -> None:
            with admin.connect() as connection:
                connection.execute(text(statement))
            admin.dispose()

        run(f"CREATE DATABASE {name}")
        close_database()
        os.environ.pop("IGCSE_DB_PATH", None)
        _temp_postgres = server.set(database=name).render_as_string(hide_password=False)
        os.environ["DATABASE_URL"] = config.database_url = _temp_postgres

        def drop() -> None:
            close_database()
            run(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")

        atexit.register(drop)
        init_database()
    return _temp_postgres


def _cleanup() -> None:
    """Dispose the engine and delete the temporary database directory."""
    try:
        from src.database import close_database

        close_database()
    except Exception:
        # Interpreter teardown can make imports fail; the rmtree still runs.
        pass

    if _temp_dir:
        # ignore_errors: on Windows the SQLite file can still be held briefly.
        shutil.rmtree(_temp_dir, ignore_errors=True)


def unique_suffix() -> str:
    """Short random suffix for building collision-free test fixtures."""
    return uuid.uuid4().hex[:8]


def unique_username(prefix: str = "testuser") -> str:
    """Username that will not collide with another run or another suite."""
    return f"{prefix}_{unique_suffix()}"


def unique_email(prefix: str = "testuser") -> str:
    """Email address matching unique_username, on the reserved example.com."""
    return f"{prefix}_{unique_suffix()}@example.com"
