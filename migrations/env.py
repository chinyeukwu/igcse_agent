"""Alembic environment. Uses the application's own engine and models."""

from alembic import context

from src.database.models import Base


def run(connection) -> None:
    context.configure(connection=connection, target_metadata=Base.metadata, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    raise SystemExit("Offline (--sql) mode is not supported; connect to a database.")

# DatabaseManager.init_db() passes the connection that holds the migration lock.
existing = context.config.attributes.get("connection")
if existing is not None:
    run(existing)
else:
    from src.database import get_db_manager

    with get_db_manager().engine.connect() as connection:
        run(connection)
