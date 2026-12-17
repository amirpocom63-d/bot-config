"""Application entry point: ``python -m bot.main``.

Responsibilities, in order:
1. validate the required configuration (fail fast, never guess a secret)
2. configure logging
3. run database migrations (Alembic) before touching any table
4. start both panel clients and run a real health check
5. mount middleware + routers
6. start ONE long-polling worker
7. run a background recovery loop guarded by a PostgreSQL advisory lock
8. shut everything down cleanly (panels, Redis, engine, bot session)
"""

from __future__ import annotations

import asyncio
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from sqlalchemy import text

from config import settings
from utils.logger import get_logger, setup_logging

log = get_logger("bot.main")

RECOVERY_INTERVAL = 60.0  # seconds
HEALTH_REFRESH_INTERVAL = 300.0


# --------------------------------------------------------------------------- #
# configuration gate
# --------------------------------------------------------------------------- #
def _require(name: str, value: str, hint: str) -> str:
    if value.strip():
        return value
    print(
        f"\n[BLOCKED] متغیر محیطی {name} تنظیم نشده است.\n"
        f"          {hint}\n",
        file=sys.stderr,
    )
    sys.exit(2)


def validate_settings() -> None:
    _require(
        "BOT_TOKEN",
        settings.bot_token,
        "توکن ربات را از @BotFather بگیرید و در Railway در متغیر BOT_TOKEN قرار دهید.",
    )
    _require(
        "DATABASE_URL",
        settings.database_url,
        "در Railway یک سرویس PostgreSQL بسازید و DATABASE_URL را به‌صورت "
        "Reference Variable به سرویس ربات متصل کنید.",
    )
    _require(
        "ENCRYPTION_KEY",
        settings.encryption_key,
        "با دستور زیر بسازید و در Railway قرار دهید:\n"
        "          python -c \"from cryptography.fernet import Fernet; "
        "print(Fernet.generate_key().decode())\"",
    )
    if not settings.admin_ids:
        print(
            "\n[WARN] متغیر ADMIN_IDS خالی است؛ هیچ‌کس به پنل مدیریت دسترسی نخواهد داشت.\n"
            "       شناسه عددی تلگرام خودتان را با کاما جدا کنید، مثال: ADMIN_IDS=123456789\n",
            file=sys.stderr,
        )

    missing_panels = [
        name
        for name, panel in (("TUNNEL", settings.tunnel), ("DIRECT", settings.direct))
        if not panel.configured or not panel.group_ids
    ]
    if missing_panels:
        print(
            f"\n[WARN] پنل(های) زیر پیکربندی نشده و فروش آن‌ها غیرفعال می‌ماند: "
            f"{', '.join(missing_panels)}\n",
            file=sys.stderr,
        )


# --------------------------------------------------------------------------- #
# migrations
# --------------------------------------------------------------------------- #
def run_migrations() -> None:
    """Apply ``alembic upgrade head`` before the bot touches any table."""
    from alembic import command
    from alembic.config import Config

    root = Path(__file__).resolve().parent.parent
    ini = root / "alembic.ini"
    if not ini.exists():
        print("[BLOCKED] alembic.ini پیدا نشد؛ مهاجرت دیتابیس امکان‌پذیر نیست.", file=sys.stderr)
        sys.exit(2)

    cfg = Config(str(ini))
    cfg.set_main_option("script_location", str(root / "alembic"))
    try:
        command.upgrade(cfg, "head")
        log.info("database migrations applied (alembic upgrade head)")
    except Exception as exc:  # noqa: BLE001 - must be reported, never swallowed
        print(f"\n[BLOCKED] اجرای مهاجرت دیتابیس ناموفق بود: {type(exc).__name__}: {exc}\n",
              file=sys.stderr)
        sys.exit(3)


# --------------------------------------------------------------------------- #
# recovery lock
# --------------------------------------------------------------------------- #
@asynccontextmanager
async def recovery_lock():
    """Hold a PostgreSQL advisory lock for the duration of one recovery pass.

    On non-PostgreSQL backends (local SQLite tests) there is a single process,
    so the lock is granted implicitly.
    """
    from database.session import get_engine
    from services.recovery_service import RECOVERY_LOCK_ID

    engine = get_engine()
    if engine.dialect.name != "postgresql":
        yield True
        return

    conn = await engine.connect()
    acquired = False
    try:
        result = await conn.execute(
            text("SELECT pg_try_advisory_lock(:k)"), {"k": RECOVERY_LOCK_ID}
        )
        await conn.commit()
        acquired = bool(result.scalar())
        yield acquired
    finally:
        if acquired:
            try:
                await conn.execute(
                    text("SELECT pg_advisory_unlock(:k)"), {"k": RECOVERY_LOCK_ID}
                )
                await conn.commit()
            except Exception:  # noqa: BLE001 - connection may already be broken
                pass
        await conn.close()


# --------------------------------------------------------------------------- #
# background workers
# --------------------------------------------------------------------------- #
async def _notify_admins(bot, text: str) -> None:
    """Best-effort notification; a Telegram error never breaks the worker."""
    from aiogram.exceptions import TelegramAPIError

    for admin_id in settings.admin_ids:
        try:
            await bot.send_message(admin_id, text)
        except TelegramAPIError:
            continue


async def recovery_loop(bot, panels, stop: asyncio.Event) -> None:
    """Retry paid/provisioning orders. ``manual_review`` is only reported."""
    from services import recovery_service

    last_run = 0.0
    last_health = 0.0
    while not stop.is_set():
        try:
            now = asyncio.get_running_loop().time()
            if now - last_health >= HEALTH_REFRESH_INTERVAL:
                last_health = now
                health = await panels.refresh_health()
                for service_type, snap in health.items():
                    if not snap.sales_enabled:
                        log.warning(
                            "panel %s is not sellable: %s", service_type, snap.error
                        )

            if now - last_run >= RECOVERY_INTERVAL:
                last_run = now
                async with recovery_lock() as acquired:
                    if acquired:
                        report = await recovery_service.recover_pending(
                            panels,
                            notify_admin=lambda t: _notify_admins(bot, t),
                        )
                        if report.scanned:
                            log.info("recovery pass: %s", report.as_text().replace("\n", " | "))
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - the loop must survive anything
            log.exception("recovery loop iteration failed")

        try:
            await asyncio.wait_for(stop.wait(), timeout=5.0)
        except asyncio.TimeoutError:
            pass


# --------------------------------------------------------------------------- #
# application
# --------------------------------------------------------------------------- #
async def on_startup(bot, panels) -> str:
    """Run every startup check. Returns the bot username."""
    from bot.context import AppState, set_state
    from bot.handlers.payment import set_bot_ref
    from payments.payment_manager import PaymentManager
    from database.session import ping_database

    if not await ping_database():
        print("[BLOCKED] اتصال به دیتابیس برقرار نشد. DATABASE_URL را بررسی کنید.",
              file=sys.stderr)
        sys.exit(4)

    health = await panels.start()
    for service_type, snap in health.items():
        mark = "✅" if snap.sales_enabled else "❌"
        log.info(
            "panel %s: %s reachable=%s auth=%s groups=%s version=%s error=%s",
            service_type,
            mark,
            snap.reachable,
            snap.authenticated,
            snap.groups_verified,
            snap.api_version,
            snap.error,
        )

    me = await bot.get_me()
    state = AppState(
        panels=panels,
        payments=PaymentManager(),
        bot_username=me.username,
        started_at=asyncio.get_running_loop().time(),
    )
    state.extra["bot"] = bot
    set_state(state)
    set_bot_ref(bot)

    from utils.security import is_encryption_configured

    if not is_encryption_configured():
        print("[BLOCKED] ENCRYPTION_KEY معتبر نیست؛ ذخیره لینک اشتراک ممکن نیست.",
              file=sys.stderr)
        sys.exit(5)

    return me.username


async def run() -> None:
    validate_settings()
    setup_logging(settings.log_level)

    from aiogram import Bot, Dispatcher
    from aiogram.client.default import DefaultBotProperties
    from aiogram.enums import ParseMode
    from aiogram.fsm.storage.base import DefaultKeyBuilder
    from aiogram.fsm.storage.memory import MemoryStorage

    from panels.panel_manager import PanelManager

    bot = Bot(
        token=settings.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher(storage=MemoryStorage())

    # ----------------------------------------------------------------- #
    # middleware (outermost first)
    # ----------------------------------------------------------------- #
    from bot.middlewares.auth import AuthMiddleware
    from bot.middlewares.throttling import ThrottlingMiddleware

    dp.update.outer_middleware(ThrottlingMiddleware())
    dp.update.middleware(AuthMiddleware())

    # ----------------------------------------------------------------- #
    # routers
    # ----------------------------------------------------------------- #
    from bot.handlers import build_root_router

    dp.include_router(build_root_router())

    # Redis storage is optional: the bot must keep working without it.
    try:
        if settings.redis_url:
            from aiogram.fsm.storage.redis import RedisStorage
            from redis.asyncio import Redis

            dp.storage = RedisStorage(
                redis=Redis.from_url(settings.redis_url),
                key_builder=DefaultKeyBuilder(),
            )
            log.info("FSM storage switched to Redis")
    except Exception as exc:  # noqa: BLE001 - Redis must never break startup
        log.warning("Redis unavailable, using memory storage (%s)", type(exc).__name__)
        dp.storage = MemoryStorage()

    # ----------------------------------------------------------------- #
    # migrations, then panels, then polling
    # ----------------------------------------------------------------- #
    await asyncio.to_thread(run_migrations)

    panels = PanelManager()
    await on_startup(bot, panels)

    stop = asyncio.Event()
    worker = asyncio.create_task(recovery_loop(bot, panels, stop), name="recovery")

    
# Remove any previous webhook before starting long polling.
await bot.delete_webhook(drop_pending_updates=False)
log.info("Telegram webhook removed successfully")

log.info("Starting Telegram long polling...")
try:
    from aiogram.exceptions import TelegramConflictError

    try:
        await dp.start_polling(
            bot,
            handle_signals=False,
            allowed_updates=dp.resolve_used_update_types(),
        )

        except TelegramConflictError:
            print(
                "\n[BLOCKED] توکن ربات در جای دیگری در حال polling است.\n"
                "          هر نمونه دیگر را متوقف کنید و دوباره اجرا کنید.\n",
                file=sys.stderr,
            )
            raise SystemExit(6)
    finally:
        stop.set()
        worker.cancel()
        try:
            await worker
        except (asyncio.CancelledError, Exception):  # noqa: BLE001
            pass
        await panels.close()
        try:
            await bot.session.close()
        except Exception:  # noqa: BLE001
            pass
        from database.session import dispose_engine

        await dispose_engine()
        log.info("shutdown complete")


def main() -> None:
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        log.info("interrupted by user")
        sys.exit(0)


if __name__ == "__main__":
    main()
