"""Async SQLAlchemy engine / session factory.

``DATABASE_URL`` is taken straight from the environment (Railway injects it
through a Reference Variable). Both PostgreSQL and SQLite URLs are accepted;
SQLite is only used for local tests, never in production.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from config import settings
from utils.logger import get_logger

log = get_logger(__name__)


class Base(DeclarativeBase):
    """Declarative base for every model in this project."""


def normalize_database_url(url: str) -> str:
    """Return an async-capable SQLAlchemy URL.

    Railway gives ``postgresql://user:pass@host:5432/db``; asyncpg needs the
    ``postgresql+asyncpg://`` driver. SQLite gets ``aiosqlite``.
    """
    if not url:
        raise RuntimeError(
            "DATABASE_URL is not configured. Set it in the environment "
            "(in Railway: add a Reference Variable pointing at the PostgreSQL service)."
        )
    lowered = url.lower()
    if lowered.startswith("postgres://"):
        url = "postgresql+asyncpg://" + url[len("postgres://") :]
    elif lowered.startswith("postgresql://"):
        url = "postgresql+asyncpg://" + url[len("postgresql://") :]
    elif lowered.startswith("sqlite://"):
        url = "sqlite+aiosqlite://" + url[len("sqlite://") :]
    return url


_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


def get_engine() -> AsyncEngine:
    global _engine, _session_factory
    if _engine is None:
        url = normalize_database_url(settings.database_url)
        _engine = create_async_engine(
            url,
            echo=False,
            pool_pre_ping=True,
        )
        _session_factory = async_sessionmaker(_engine, expire_on_commit=False, autoflush=False)
        log.info("database engine created (%s)", url.split("://")[0])
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    get_engine()
    assert _session_factory is not None
    return _session_factory


@asynccontextmanager
async def session_scope() -> AsyncIterator[AsyncSession]:
    """Transactional scope: commits on success, rolls back on error."""
    factory = get_session_factory()
    session = factory()
    try:
        yield session
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    finally:
        await session.close()


async def dispose_engine() -> None:
    global _engine, _session_factory
    if _engine is not None:
        await _engine.dispose()
        log.info("database engine disposed")
    _engine = None
    _session_factory = None


async def ping_database() -> bool:
    try:
        async with get_engine().connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception as exc:  # noqa: BLE001 - health check must not raise
        log.warning("database ping failed: %s", type(exc).__name__)
        return False


async def advisory_lock(lock_id: int, *, session: AsyncSession | None = None) -> str | None:
    """Take a PostgreSQL session advisory lock (no-op on other backends).

    Used to guarantee that only one worker performs recovery / polling duties.
    Returns the lock key when acquired, ``None`` when it is not available.
    """
    engine = get_engine()
    if not engine.dialect.name.startswith("postgres"):
        return None
    key = str(lock_id)
    if session is not None:
        result = await session.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": lock_id})
        return key if result.scalar() else None
    async with engine.connect() as conn:
        result = await conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": lock_id})
        acquired = bool(result.scalar())
        await conn.commit()
    return key if acquired else None


async def advisory_unlock(lock_id: int) -> None:
    engine = get_engine()
    if not engine.dialect.name.startswith("postgres"):
        return
    async with engine.connect() as conn:
        await conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": lock_id})
        await conn.commit()


async def table_exists(name: str) -> bool:
    engine = get_engine()
    async with engine.connect() as conn:
        result = await conn.execute(
            text("SELECT to_regclass(:n) IS NOT NULL"), {"n": name}
        )
        return bool(result.scalar())


__all__ = [
    "Base",
    "advisory_lock",
    "advisory_unlock",
    "dispose_engine",
    "get_engine",
    "get_session_factory",
    "normalize_database_url",
    "ping_database",
    "session_scope",
    "table_exists",
]
