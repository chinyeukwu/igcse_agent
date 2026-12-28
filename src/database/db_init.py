"""
Database initialization and connection management.
Follows SonarQube standards for security and resource management.
"""

import logging
from pathlib import Path
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.orm import sessionmaker, Session as SQLSession
from sqlalchemy.pool import StaticPool
from contextlib import contextmanager
from typing import Iterator
import os

import src.config as config
from src.database.models import Base

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent

# Arbitrary, but must never change: it is how instances starting at the same
# time agree on which of them runs the migrations.
MIGRATION_LOCK_ID = 4715023


def postgres_url(value: str) -> URL:
    """
    Parse a PostgreSQL URL and select the installed driver (psycopg 3).

    Hosts hand out postgres:// or postgresql:// URLs; SQLAlchemy rejects the
    first and would look for psycopg2 with the second.
    """
    url = make_url(value.replace("postgres://", "postgresql://", 1))
    if url.get_backend_name() != "postgresql":
        raise ValueError("DATABASE_URL must be a PostgreSQL URL; use DATABASE_PATH for SQLite")
    return url.set(drivername="postgresql+psycopg")


class DatabaseManager:
    """Manages database connection, initialization, and session lifecycle."""

    def __init__(self, db_path: str | None = None):
        """
        Initialize database manager.

        Args:
            db_path: Path to SQLite database file. If None, uses IGCSE_DB_PATH,
                then the PostgreSQL DATABASE_URL, then the default SQLite file.
        """
        self.url: URL | None = None
        # IGCSE_DB_PATH wins so that the test suites, which set it, can never
        # touch a real database named in the environment or .env.
        if db_path is None and config.database_url and not os.getenv("IGCSE_DB_PATH", "").strip():
            self.url = postgres_url(config.database_url)
            db_path = self.url.render_as_string(hide_password=True)
        elif db_path is None:
            db_path = self._get_default_db_path()

        # Where the data lives, safe to log: never contains the password.
        self.db_path = db_path
        self.engine = None
        self.SessionLocal = None
        self._initialize_engine()

    @staticmethod
    def _get_default_db_path() -> str:
        """
        Get default database path in project root.

        IGCSE_DB_PATH overrides the location. The test suites set it so they
        never write to the development database (see tests/test_support.py).
        The value ":memory:" is passed through as-is for an in-memory database:
        with StaticPool every session shares the single connection, so tables
        created by init_db() stay visible for the life of the process.
        """
        override = os.getenv("IGCSE_DB_PATH", "").strip()
        if override:
            if override == ":memory:":
                return override
            db_path = Path(override).expanduser()
            db_path.parent.mkdir(parents=True, exist_ok=True)
            return str(db_path)

        db_path = Path(config.database_path).expanduser()
        db_path.parent.mkdir(parents=True, exist_ok=True)
        return str(db_path)

    @property
    def is_postgres(self) -> bool:
        """True when connected to PostgreSQL rather than local SQLite."""
        return self.url is not None

    def _initialize_engine(self) -> None:
        """Initialize SQLAlchemy engine with proper configuration."""
        if self.is_postgres:
            self.engine = create_engine(
                self.url,
                pool_size=config.db_pool_size,
                max_overflow=config.db_max_overflow,
                pool_timeout=10,
                pool_pre_ping=True,  # hosts drop idle connections
                pool_recycle=300,
                connect_args={"connect_timeout": 10},
            )
            self.SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=self.engine)
            logger.info(f"Database engine initialized: {self.db_path}")
            return

        try:
            # Create SQLite database URL
            db_url = f"sqlite:///{self.db_path}"

            # Enable foreign keys for SQLite (important for data integrity)
            self.engine = create_engine(
                db_url,
                connect_args={"check_same_thread": False},
                poolclass=StaticPool,
                echo=False,  # Set to True for SQL query logging
            )

            # Enable foreign key constraints
            @event.listens_for(self.engine, "connect")
            def set_sqlite_pragma(dbapi_conn, connection_record):
                """Enable foreign key support in SQLite."""
                cursor = dbapi_conn.cursor()
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.close()

            # Create session factory
            self.SessionLocal = sessionmaker(
                autocommit=False, autoflush=False, bind=self.engine
            )

            logger.info(f"Database engine initialized: {self.db_path}")

        except Exception as e:
            logger.error(f"Failed to initialize database engine: {str(e)}")
            raise

    def init_db(self) -> None:
        """
        Bring the schema up to date.

        PostgreSQL is migrated with Alembic. Local SQLite just gets any missing
        tables created; changed columns there need a fresh file.
        """
        if self.is_postgres:
            self._migrate()
            return
        try:
            Base.metadata.create_all(bind=self.engine)
            logger.info("Database tables created successfully")
        except Exception as e:
            logger.error(f"Failed to initialize database tables: {str(e)}")
            raise

    def _migrate(self) -> None:
        """Run pending migrations, one instance at a time."""
        from alembic import command
        from alembic.config import Config

        alembic_config = Config(str(PROJECT_ROOT / "alembic.ini"))
        with self.engine.begin() as connection:
            # Released automatically when this transaction ends.
            connection.execute(text("SELECT pg_advisory_xact_lock(:id)"), {"id": MIGRATION_LOCK_ID})
            alembic_config.attributes["connection"] = connection
            command.upgrade(alembic_config, "head")
        logger.info("Database migrations are up to date")

    def ping(self) -> None:
        """Raise if the database cannot answer a query."""
        with self.engine.connect() as connection:
            connection.execute(text("SELECT 1"))

    @contextmanager
    def get_session(self):
        """
        Provide a database session context manager.

        Yields:
            SQLAlchemy Session object

        Example:
            with db_manager.get_session() as session:
                user = session.query(User).filter_by(username="john").first()
        """
        if self.SessionLocal is None:
            raise RuntimeError("Database not initialized. Call init_db() first.")

        session = self.SessionLocal()
        try:
            yield session
            session.commit()
        except Exception as e:
            session.rollback()
            logger.error(f"Database session error: {str(e)}")
            raise
        finally:
            session.close()

    def close(self) -> None:
        """Close database connection pool."""
        if self.engine:
            self.engine.dispose()
            logger.info("Database connection closed")


# Global database manager instance
_db_manager: DatabaseManager | None = None


def get_db_manager() -> DatabaseManager:
    """Get or create global database manager instance."""
    global _db_manager
    if _db_manager is None:
        _db_manager = DatabaseManager()
    return _db_manager


def init_database() -> None:
    """Initialize database (create tables)."""
    db_manager = get_db_manager()
    db_manager.init_db()


def get_session() -> SQLSession:
    """
    Get a new database session.

    The caller owns it and must close it. Prefer get_db_session() inside the
    API, which ties the session to the request and closes it for you.
    """
    db_manager = get_db_manager()
    return db_manager.SessionLocal()


def get_db_session() -> Iterator[SQLSession]:
    """
    FastAPI dependency yielding a session scoped to one request.

    FastAPI caches a dependency's result within a request, so every endpoint
    and every other dependency asking for this one - including
    get_current_user - shares a single session. That matters: the User it
    returns stays attached to the session the endpoint is using, so reading a
    lazy attribute later cannot raise DetachedInstanceError.

    The session is closed when the request finishes, whether it succeeded or
    raised. Endpoints previously called get_session() with no finally, so
    every request leaked a Session; because the engine uses a StaticPool over
    one SQLite connection, those leaked sessions held transactions open on the
    single shared connection rather than exhausting a pool.
    """
    session = get_session()
    try:
        yield session
    finally:
        session.close()


def close_database() -> None:
    """Close database connections."""
    global _db_manager
    if _db_manager:
        _db_manager.close()
        _db_manager = None
