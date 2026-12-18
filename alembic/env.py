"""Alembic environment.

* the URL always comes from ``DATABASE_URL`` (never from a file in git)
* ``target_metadata`` is ``Base.metadata`` so autogenerate sees every model
* ``render_as_batch=True`` keeps migrations replayable on SQLite (tests)
* the engine is async, so the project never needs a sync PostgreSQL driver

NOTE: commit ``d95ceda`` ("Enable async database migrations in env.py")
replaced this file with a fragment that only *defined* ``_run_async_migrations``
and never called it - ``alembic upgrade head`` therefore did nothing and
exited 0. That is restored here; ``_ensure_baseline`` additionally protects
a database that already holds the initial schema but no ``alembic_version``
row, because replaying the initial migration against it would fail and stop
the bot from booting.
"""

from __future__ import annotations

import asyncio
import sys
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from sqlalchemy import inspect, pool, text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

# Make the project importable regardless of the working directory.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import settings  # noqa: E402
from database.session import Base, normalize_database_url  # noqa: E402
import database.models  # noqa: F401,E402  (registers every table on Base)

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata

# First revision of the repository: the baseline a pre-alembic database gets.
INITIAL_REVISION = "5a15445678df"


def _url() -> str:
    # Tests (and emergency tooling) can point alembic at another database
    # without touching the frozen settings object.
    override = config.attributes.get("database_url")
    if override:
        return normalize_database_url(str(override))
    return normalize_database_url(settings.database_url)


def run_migrations_offline() -> None:
    """Run migrations without a live database connection (``--sql`` mode)."""
    context.configure(
        url=_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=True,
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def _ensure_baseline(connection: Connection) -> None:
    """Stamp the initial revision on a database that predates alembic.

    If the application tables already exist but no ``alembic_version`` row
    does, the initial migration would fail with "relation already exists" and
    the bot would refuse to start. Stamping the baseline instead lets every
    pending migration (gift codes, ...) apply normally. A fresh database is
    left alone.
    """
    inspector = inspect(connection)
    tables = set(inspector.get_table_names())
    if "users" not in tables:
        return  # fresh database: normal path

    current: str | None = None
    if "alembic_version" in tables:
        row = connection.execute(
            text("select version_num from alembic_version limit 1")
        ).first()
        current = row[0] if row else None
    else:
        connection.execute(
            text(
                "CREATE TABLE IF NOT EXISTS alembic_version "
                "(version_num VARCHAR(32) NOT NULL, PRIMARY KEY (version_num))"
            )
        )
    if current:
        return  # alembic already tracks this database
    connection.execute(
        text("INSERT INTO alembic_version (version_num) VALUES (:rev)"),
        {"rev": INITIAL_REVISION},
    )


def _run_sync_migrations(connection: Connection) -> None:
    _ensure_baseline(connection)
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        render_as_batch=True,
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


async def _run_async_migrations() -> None:
    """Use the same async driver as the bot (asyncpg / aiosqlite).

    A sync driver (psycopg2 / psycopg) is deliberately not required, so the
    only PostgreSQL dependency of the project stays ``asyncpg``.
    """
    connectable = create_async_engine(_url(), poolclass=pool.NullPool)
    try:
        async with connectable.connect() as connection:
            await connection.run_sync(_run_sync_migrations)
            # ``begin_transaction()`` joins the transaction this connection
            # already opened, so alembic does not commit it itself - without
            # this the DDL survives (SQLite DDL is non-transactional) but the
            # alembic_version row is rolled back and every boot re-runs it.
            await connection.commit()
    finally:
        await connectable.dispose()


def run_migrations_online() -> None:
    """Run migrations against a live database."""
    asyncio.run(_run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
