"""Database migration utilities and PostgreSQL runtime revision checks."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import structlog
from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect
from sqlalchemy.engine import Connection

logger = structlog.get_logger(__name__)


class MigrationError(Exception):
    """Error during database migration."""

    pass


def normalize_postgres_dsn(url: str) -> str:
    """Select the asyncpg driver for a plain PostgreSQL URL."""
    if url.startswith("postgresql://"):
        return url.replace("postgresql://", "postgresql+asyncpg://", 1)
    return url


def get_alembic_config(database_url: str | None = None) -> Config:
    """Create Alembic configuration for the given database URL.

    Args:
        database_url: Database connection URL.

    Returns:
        Configured Alembic Config object.
    """
    alembic_dir = Path(__file__).resolve().parents[2] / "alembic"

    config = Config()
    config.set_main_option("script_location", str(alembic_dir))
    if database_url is not None:
        config.set_main_option("sqlalchemy.url", database_url)

    return config


def initialize_postgres_schema(connection: Connection) -> None:
    """Bootstrap a new schema or require an operator migration before serving."""
    from server.app.storage.schema import metadata

    script = ScriptDirectory.from_config(get_alembic_config())
    context = MigrationContext.configure(connection)
    current = context.get_current_heads()
    if set(current) == set(script.get_heads()):
        return

    existing = set(inspect(connection).get_table_names())
    managed = set(metadata.tables) | {"alembic_version", "store", "checkpoints"}
    if current or existing.intersection(managed):
        revision = ", ".join(current) or "unversioned"
        raise MigrationError(
            f"PostgreSQL schema is {revision}, expected {script.get_current_head()}. "
            "Check database and runtime versions and run cognition db upgrade before startup."
        )

    # The caller holds a transaction-scoped advisory lock across creation and stamping.
    metadata.create_all(connection)
    context.stamp(script, "heads")


def needs_migration(database_url: str) -> bool:
    """Check if database needs migration.

    Compares the current database revision with the latest
    available migration script.

    Args:
        database_url: Database connection URL.

    Returns:
        True if migration is needed, False otherwise.
    """
    try:
        config = get_alembic_config(database_url)
        script = ScriptDirectory.from_config(config)

        # Create engine to check current revision
        engine = create_engine(database_url)

        with engine.connect() as connection:
            context = MigrationContext.configure(connection)
            current_rev = context.get_current_revision()

        # Get latest available revision
        latest_rev = script.get_current_head()

        logger.debug(
            "Migration check",
            current=current_rev,
            latest=latest_rev,
            needs_migration=current_rev != latest_rev,
        )

        return current_rev != latest_rev

    except Exception as e:
        # If we can't check (e.g., database doesn't exist), assume migration needed
        logger.debug("Could not check migration status, assuming needed", error=str(e))
        return True


def run_migrations_sync(database_url: str) -> None:
    """Run Alembic migrations synchronously.

    Args:
        database_url: Database connection URL.

    Raises:
        MigrationError: If migration fails.
    """
    try:
        logger.info("Running database migrations", database_url=database_url[:50] + "...")

        config = get_alembic_config(database_url)
        command.upgrade(config, "head")

        logger.info("Database migrations completed successfully")

    except Exception as e:
        logger.error("Migration failed", error=str(e))
        raise MigrationError(f"Failed to run migrations: {e}") from e


async def run_migrations_async(database_url: str) -> None:
    """Run Alembic migrations asynchronously.

    This is a wrapper around the synchronous migration function
    that runs in a thread pool to not block the event loop.

    Args:
        database_url: Database connection URL.

    Raises:
        MigrationError: If migration fails.
    """
    loop = asyncio.get_event_loop()
    await loop.run_in_executor(None, run_migrations_sync, database_url)


def get_migration_status(database_url: str) -> dict[str, Any]:
    """Get current migration status for the database.

    Args:
        database_url: Database connection URL.

    Returns:
        Dictionary with current revision, latest revision, and pending count.
    """
    try:
        config = get_alembic_config(database_url)
        script = ScriptDirectory.from_config(config)

        engine = create_engine(database_url)

        with engine.connect() as connection:
            context = MigrationContext.configure(connection)
            current_rev = context.get_current_revision()

        latest_rev = script.get_current_head()

        # Count pending migrations
        if current_rev is None:
            pending = len(list(script.walk_revisions()))
        else:
            pending = len(list(script.walk_revisions(current_rev, latest_rev or "head")))

        return {
            "current_revision": current_rev,
            "latest_revision": latest_rev,
            "pending_count": pending,
            "is_current": current_rev == latest_rev,
        }

    except Exception as e:
        logger.error("Failed to get migration status", error=str(e))
        return {
            "current_revision": None,
            "latest_revision": None,
            "pending_count": None,
            "is_current": False,
            "error": str(e),
        }
