
"""Application entry point: python -m bot.main."""

from __future__ import annotations

import asyncio
import logging
import sys
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from sqlalchemy import text

from config import settings
from utils.logger import get_logger, setup_logging

log = get_logger("bot.main")

RECOVERY_INTERVAL = 60.0
HEALTH_REFRESH_INTERVAL = 300.0

# Exit code used when another process is polling with the same BOT_TOKEN.
POLLING_CONFLICT_EXIT_CODE = 6
# aiogram retries a failed getUpdates with a backoff capped at 5s, so this is
# roughly one minute of *continuous* conflict - long enough to survive a normal
# redeploy overlap, short enough to be noticed.
POLLING_CONFLICT_ATTEMPTS = 15


class _PollingConflictWatch(logging.Handler):
    """Turn aiogram's silent polling conflict into a fatal, actionable error.

    ``Dispatcher._listen_updates`` catches *every* exception from ``getUpdates``
    and retries forever with backoff, so ``TelegramConflictError`` never
    reaches ``run()``. The process then keeps "running" while receiving no
    updates at all - which looks exactly like a bot that ignores /start.
    """

    def __init__(self, threshold: int = POLLING_CONFLICT_ATTEMPTS) -> None:
        super().__init__(level=logging.ERROR)
        self.threshold = threshold
        self.hits = 0
        self.given_up = False

    def emit(self, record: logging.LogRecord) -> None:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 - never break logging
            return
        if "TelegramConflictError" not in message:
            return
        self.hits += 1
        if self.given_up or self.hits < self.threshold:
            return
        self.given_up = True
        log.error(
            "polling conflict persisted for %d attempts: another process is "
            "using this BOT_TOKEN (extra Railway replica, an old deployment, "
            "or a locally running bot). Exactly ONE instance may poll. "
            "Exiting with code %d.",
            self.hits,
            POLLING_CONFLICT_EXIT_CODE,
        )


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

def _require(name: str, value: str, hint: str) -> str:
    if value and value.strip():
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
        "توکن ربات را از BotFather بگیرید و در Railway قرار دهید.",
    )

    _require(
        "DATABASE_URL",
        settings.database_url,
        "DATABASE_URL را در Railway به PostgreSQL متصل کنید.",
    )

    _require(
        "ENCRYPTION_KEY",
        settings.encryption_key,
        "یک Fernet key معتبر بسازید و در Railway قرار دهید.",
    )

    if not settings.admin_ids:
        log.warning(
            "ADMIN_IDS خالی است؛ هیچ‌کس دسترسی مدیریت نخواهد داشت."
        )

    missing_panels = [
        name
        for name, panel in (
            ("TUNNEL", settings.tunnel),
            ("DIRECT", settings.direct),
        )
        if not panel.configured or not panel.group_ids
    ]

    if missing_panels:
        log.warning(
            "پنل‌های پیکربندی‌نشده: %s",
            ", ".join(missing_panels),
        )


# ---------------------------------------------------------------------------
# Database migrations
# ---------------------------------------------------------------------------

def run_migrations() -> None:
    """Apply Alembic migrations before accessing application tables."""

    from alembic import command
    from alembic.config import Config

    root = Path(__file__).resolve().parent.parent
    ini = root / "alembic.ini"

    if not ini.exists():
        print(
            "[BLOCKED] alembic.ini پیدا نشد.",
            file=sys.stderr,
        )
        sys.exit(2)

    cfg = Config(str(ini))
    cfg.set_main_option(
        "script_location",
        str(root / "alembic"),
    )

    try:
        command.upgrade(cfg, "head")
        log.info("Database migrations applied successfully.")

    except Exception as exc:
        log.exception("Database migration failed.")
        print(
            f"[BLOCKED] Migration failed: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        sys.exit(3)


# ---------------------------------------------------------------------------
# Recovery advisory lock
# ---------------------------------------------------------------------------

@asynccontextmanager
async def recovery_lock():
    """Acquire a PostgreSQL advisory lock for one recovery pass."""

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
            text("SELECT pg_try_advisory_lock(:k)"),
            {"k": RECOVERY_LOCK_ID},
        )

        await conn.commit()
        acquired = bool(result.scalar())

        yield acquired

    finally:
        if acquired:
            try:
                await conn.execute(
                    text("SELECT pg_advisory_unlock(:k)"),
                    {"k": RECOVERY_LOCK_ID},
                )
                await conn.commit()

            except Exception:
                log.exception("Failed to release recovery lock.")

        await conn.close()


# ---------------------------------------------------------------------------
# Background workers
# ---------------------------------------------------------------------------

async def _notify_admins(bot, message: str) -> None:
    from aiogram.exceptions import TelegramAPIError

    for admin_id in settings.admin_ids:
        try:
            await bot.send_message(admin_id, message)

        except TelegramAPIError:
            log.warning(
                "Could not notify admin %s",
                admin_id,
            )


async def recovery_loop(bot, panels, stop: asyncio.Event) -> None:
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
                            "Panel %s is not sellable: %s",
                            service_type,
                            snap.error,
                        )

            if now - last_run >= RECOVERY_INTERVAL:
                last_run = now

                async with recovery_lock() as acquired:
                    if acquired:
                        report = await recovery_service.recover_pending(
                            panels,
                            notify_admin=lambda message: (
                                _notify_admins(bot, message)
                            ),
                        )

                        if report.scanned:
                            log.info(
                                "Recovery pass: %s",
                                report.as_text().replace("\n", " | "),
                            )

        except asyncio.CancelledError:
            raise

        except Exception:
            log.exception("Recovery loop iteration failed.")

        try:
            await asyncio.wait_for(
                stop.wait(),
                timeout=5.0,
            )

        except asyncio.TimeoutError:
            pass


# ---------------------------------------------------------------------------
# Startup checks
# ---------------------------------------------------------------------------

async def on_startup(bot, panels) -> str:
    from bot.context import AppState, set_state
    from bot.handlers.payment import set_bot_ref
    from payments.payment_manager import PaymentManager
    from database.session import ping_database

    if not await ping_database():
        print(
            "[BLOCKED] اتصال به دیتابیس برقرار نشد.",
            file=sys.stderr,
        )
        sys.exit(4)

    health = await panels.start()

    for service_type, snap in health.items():
        mark = "OK" if snap.sales_enabled else "FAILED"

        log.info(
            "Panel %s: %s reachable=%s auth=%s groups=%s version=%s error=%s available_groups=%s missing=%s",
            service_type,
            mark,
            snap.reachable,
            snap.authenticated,
            snap.groups_verified,
            snap.api_version,
            snap.error,
            snap.available_groups,
            snap.missing_group_ids,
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
        print(
            "[BLOCKED] ENCRYPTION_KEY معتبر نیست.",
            file=sys.stderr,
        )
        sys.exit(5)

    return me.username


# ---------------------------------------------------------------------------
# Application
# ---------------------------------------------------------------------------

async def _probe_force_join(bot) -> None:  # noqa: ANN001 - aiogram Bot
    """Log whether جوین اجباری can actually be enforced for the channel.

    ``get_chat_member`` only works when the bot is an administrator of the
    channel; if it is not, the check fails open and every user gets in. That is
    logged loudly here so the operator finds out at boot instead of wondering
    why the gate does nothing.
    """
    try:
        from bot.middlewares.force_join import can_verify
        from database import settings_repo
        from database.session import session_scope

        async with session_scope() as session:
            enabled = await settings_repo.get_force_join_enabled(session)
            channel = await settings_repo.get_force_join_channel(session)

        channel = (channel or "").strip()
        if not enabled or not channel:
            log.info("Forced join: disabled")
            return

        if await can_verify(bot, channel):
            log.info("Forced join: enabled channel=%s verified=True", channel)
        else:
            log.warning(
                "Forced join: enabled channel=%s verified=False - users are NOT blocked. "
                "Add the bot as an administrator of that channel.",
                channel,
            )
    except Exception:
        log.exception("Forced join startup check failed")


async def run() -> None:
    validate_settings()
    setup_logging(settings.log_level)

    from aiogram import Bot, Dispatcher
    from aiogram.client.default import DefaultBotProperties
    from aiogram.enums import ParseMode
    from aiogram.fsm.storage.base import DefaultKeyBuilder
    from aiogram.fsm.storage.memory import MemoryStorage
    from aiogram.exceptions import TelegramConflictError

    from panels.panel_manager import PanelManager

    bot = Bot(
        token=settings.bot_token,
        default=DefaultBotProperties(
            parse_mode=ParseMode.HTML,
        ),
    )

    dp = Dispatcher(storage=MemoryStorage())

    panels = None
    worker = None
    stop = asyncio.Event()

    # -----------------------------------------------------------------------
    # Middleware
    # -----------------------------------------------------------------------

    from bot.middlewares.auth import AuthMiddleware
    from bot.middlewares.force_join import ForceJoinMiddleware
    from bot.middlewares.throttling import ThrottlingMiddleware

    dp.update.outer_middleware(ThrottlingMiddleware())
    dp.update.middleware(AuthMiddleware())
    # Registered after AuthMiddleware so ``data["session"]`` already exists and
    # blocked users are filtered first. Order matters: aiogram runs the first
    # registered inner middleware outermost.
    dp.update.middleware(ForceJoinMiddleware())

    # -----------------------------------------------------------------------
    # Routers
    # -----------------------------------------------------------------------

    from bot.handlers import build_root_router

    dp.include_router(build_root_router())

    @dp.errors()
    async def _on_error(event, exception):  # noqa: ANN001
        log.exception("unhandled update error: %s", type(exception).__name__, exc_info=exception)
        return True

    # -----------------------------------------------------------------------
    # Optional Redis storage
    # -----------------------------------------------------------------------

    try:
        if settings.redis_url:
            from aiogram.fsm.storage.redis import RedisStorage
            from redis.asyncio import Redis

            redis_client = Redis.from_url(settings.redis_url)

            dp.storage = RedisStorage(
                redis=redis_client,
                key_builder=DefaultKeyBuilder(),
            )

            log.info("FSM storage switched to Redis.")

    except Exception as exc:
        log.warning(
            "Redis unavailable, using memory storage: %s",
            type(exc).__name__,
        )

        dp.storage = MemoryStorage()

    # -----------------------------------------------------------------------
    # Migrations
    # -----------------------------------------------------------------------

    try:
        await asyncio.to_thread(run_migrations)

        # -------------------------------------------------------------------
        # Panel initialization
        # -------------------------------------------------------------------

        panels = PanelManager()

        username = await on_startup(bot, panels)

        log.info(
            "Bot identity verified: @%s",
            username,
        )

        # -------------------------------------------------------------------
        # Forced join (جوین اجباری) - verify the bot can actually see the
        # channel, otherwise the check silently lets everybody through.
        # -------------------------------------------------------------------

        await _probe_force_join(bot)

        # -------------------------------------------------------------------
        # Recovery worker
        # -------------------------------------------------------------------

        worker = asyncio.create_task(
            recovery_loop(bot, panels, stop),
            name="recovery",
        )

        # -------------------------------------------------------------------
        # Telegram webhook cleanup
        # -------------------------------------------------------------------

        await bot.delete_webhook(
            drop_pending_updates=False,
        )

        log.info(
            "Telegram webhook removed successfully."
        )

        # -------------------------------------------------------------------
        # Long polling
        # -------------------------------------------------------------------

        log.info(
            "Starting Telegram long polling..."
        )

        # aiogram swallows TelegramConflictError inside its backoff loop and
        # retries forever, so a second poller on the same BOT_TOKEN leaves the
        # process "alive" while it receives nothing. Supervise polling and give
        # up with a clear exit code instead of pretending to work.
        conflict_watch = _PollingConflictWatch()
        dispatcher_logger = logging.getLogger("aiogram.dispatcher")
        dispatcher_logger.addHandler(conflict_watch)
        polling: asyncio.Task | None = None
        try:
            polling = asyncio.create_task(
                dp.start_polling(
                    bot,
                    handle_signals=False,
                    allowed_updates=dp.resolve_used_update_types(),
                ),
                name="polling",
            )
            while True:
                try:
                    await asyncio.wait_for(asyncio.shield(polling), timeout=5.0)
                    break
                except asyncio.TimeoutError:
                    if conflict_watch.given_up:
                        polling.cancel()
                        with suppress(asyncio.CancelledError):
                            await polling
                        print(
                            "\n[BLOCKED] Telegram polling conflict persisted.\n"
                            "          Another process is using this BOT_TOKEN.\n"
                            "          Keep exactly ONE Railway replica and no local bot.\n",
                            file=sys.stderr,
                        )
                        raise SystemExit(POLLING_CONFLICT_EXIT_CODE)
                except BaseException:
                    polling.cancel()
                    raise
        finally:
            dispatcher_logger.removeHandler(conflict_watch)

    except TelegramConflictError as exc:
        log.error("telegram polling conflict: %s", exc)
        print(
            "\n[BLOCKED] Telegram polling conflict detected.\n"
            "          Ensure only ONE bot instance is running for this BOT_TOKEN.\n"
            "          Check Railway replicas/deployments and any local polling process.\n",
            file=sys.stderr,
        )
        raise SystemExit(6)

    finally:
        # -------------------------------------------------------------------
        # Clean shutdown
        # -------------------------------------------------------------------

        stop.set()

        if worker is not None:
            worker.cancel()

            try:
                await worker

            except asyncio.CancelledError:
                pass

            except Exception:
                log.exception(
                    "Recovery worker shutdown failed."
                )

        if panels is not None:
            try:
                await panels.close()

            except Exception:
                log.exception(
                    "Panel shutdown failed."
                )

        try:
            await dp.storage.close()

        except Exception:
            log.exception(
                "FSM storage shutdown failed."
            )

        try:
            await bot.session.close()

        except Exception:
            log.exception(
                "Bot session shutdown failed."
            )

        try:
            from database.session import dispose_engine
            await dispose_engine()

        except Exception:
            log.exception(
                "Database engine shutdown failed."
            )

        log.info("Application shutdown complete.")


if __name__ == "__main__":
    asyncio.run(run())
