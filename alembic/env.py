"""Alembic environment.

* the URL always comes from ``DATABASE_URL`` (never from a file in git)
* ``target_metadata`` is ``Base.metadata`` so autogenerate sees every model
* ``render_as_batch=True`` keeps migrations replayable on SQLite (tests)
"""

from __future__ import annotations

import asyncio
import sys
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

# Make the project importable regardless of the working directory.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import settings  # noqa: E402
from database.session import Base, normalize_database_url  # noqa: E402
import database.models  # noqa: F401,E402  (registers every table on Base)

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _url() -> str:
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


def _run_sync_migrations(connection: Connection) -> None:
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
    finally:
        await connectable.dispose()


def run_migrations_online() -> None:
    """Run migrations against a live database."""
    asyncio.run(_run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
