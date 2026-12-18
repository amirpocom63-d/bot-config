"""Shared test fixtures.

IMPORTANT: the environment is prepared *before* anything imports ``config``,
because ``config.settings`` is built at import time from ``os.environ``.
All values below are obviously fake - no test may talk to a real panel,
a real Telegram API or a real database server.
"""

from __future__ import annotations

import base64
import os
import pathlib
import secrets
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# --------------------------------------------------------------------------- #
# Shared dispatcher
# --------------------------------------------------------------------------- #
# ``build_root_router()`` wires module-level router *singletons*, so it can
# only ever succeed once per process - exactly like in ``bot.main``. Tests that
# drive a real update must therefore share one dispatcher.
_SHARED_DISPATCHER = None
_SHARED_THROTTLE = None


def build_test_dispatcher():  # noqa: ANN201 - returns aiogram Dispatcher
    """Return the process-wide dispatcher built exactly like production."""
    global _SHARED_DISPATCHER, _SHARED_THROTTLE
    if _SHARED_DISPATCHER is None:
        from aiogram import Dispatcher

        from bot.handlers import build_root_router
        from bot.middlewares.auth import AuthMiddleware
        from bot.middlewares.throttling import ThrottlingMiddleware

        _SHARED_THROTTLE = ThrottlingMiddleware()
        dp = Dispatcher()
        dp.update.outer_middleware(_SHARED_THROTTLE)
        dp.update.middleware(AuthMiddleware())
        dp.include_router(build_root_router())
        _SHARED_DISPATCHER = dp
    return _SHARED_DISPATCHER


def reset_throttle() -> None:
    """Forget the shared rate-limiter counters.

    Tests replay many updates for the same Telegram ID within milliseconds;
    without this the 5-messages-per-3-seconds rule would start rejecting them
    halfway through a run.
    """
    if _SHARED_THROTTLE is not None:
        _SHARED_THROTTLE._hits.clear()
        _SHARED_THROTTLE._last_warn.clear()

# --------------------------------------------------------------------------- #
# Deterministic, obviously fake environment
# --------------------------------------------------------------------------- #
_TMP = ROOT / "tests" / "_tmp"
_TMP.mkdir(parents=True, exist_ok=True)

os.environ.setdefault("BOT_TOKEN", "123456789:TEST-TOKEN-NOT-A-REAL-BOT")
os.environ.setdefault("ADMIN_IDS", "999999999")
os.environ.setdefault("ENCRYPTION_KEY", base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii"))
os.environ.setdefault("TUNNEL_PANEL_URL", "https://tunnel-panel.invalid")
os.environ.setdefault("TUNNEL_PANEL_API_KEY", "pg_key_not_a_real_key")
os.environ.setdefault("TUNNEL_PANEL_GROUP_IDS", "1,5")
os.environ.setdefault("DIRECT_PANEL_URL", "https://direct-panel.invalid")
os.environ.setdefault("DIRECT_PANEL_API_KEY", "pg_key_not_a_real_key")
os.environ.setdefault("DIRECT_PANEL_GROUP_IDS", "1")
os.environ.setdefault("PAYMENT_PROVIDER", "manual")
os.environ.setdefault("LOG_LEVEL", "ERROR")
os.environ.setdefault("TUNNEL_PRICE_PER_GB", "10000")
os.environ.setdefault("DIRECT_PRICE_PER_GB", "4000")
# Never point a test run at a real server.
os.environ.setdefault("DATABASE_URL", f"sqlite:///{_TMP / 'unused.db'}")

import pytest  # noqa: E402
from sqlalchemy.ext.asyncio import (  # noqa: E402
    async_sessionmaker,
    create_async_engine,
)

from database.session import Base  # noqa: E402


@pytest.fixture(autouse=True)
def _fresh_throttle():
    """Every test starts (and ends) with empty rate-limit buckets."""
    reset_throttle()
    yield
    reset_throttle()


@pytest.fixture
async def engine(tmp_path):
    """A fresh, empty SQLite database for a single test."""
    url = f"sqlite+aiosqlite:///{tmp_path / 'test.db'}"
    eng = create_async_engine(url)
    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield eng
    await eng.dispose()


@pytest.fixture
async def db(engine, monkeypatch):
    """Install the test engine into ``database.session`` so ``session_scope`` uses it."""
    import database.session as db_session

    factory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(db_session, "_engine", engine)
    monkeypatch.setattr(db_session, "_session_factory", factory)
    return factory


@pytest.fixture
async def session(db):
    """An open session that is committed when the test finishes."""
    async with db() as current:
        yield current
        await current.commit()


@pytest.fixture
async def user(session):
    """A normal, non-blocked user with an empty wallet."""
    from database.models import User

    row = User(telegram_id=111222333, tg_username="tester", first_name="Tester")
    session.add(row)
    await session.flush()
    return row


@pytest.fixture
async def admin_user(session):
    from database.models import User

    row = User(telegram_id=999999999, tg_username="boss", first_name="Boss", is_admin=True)
    session.add(row)
    await session.flush()
    return row


@pytest.fixture
async def paid_order(session, user):
    """A wallet-paid order in ``PAID`` state, ready to be provisioned."""
    from database.repositories import wallet_repository
    from services import purchase_service

    order, quote = await purchase_service.start_order(
        session,
        user_id=user.id,
        service_type="tunnel",
        volume_gb=5,
        duration_days=30,
    )
    await wallet_repository.credit(
        session,
        user_id=user.id,
        amount_toman=order.total_toman,
        kind="topup",
        reference=f"seed:{order.order_uuid}",
    )
    await purchase_service.pay_from_wallet(session, order)
    await session.commit()
    return order
