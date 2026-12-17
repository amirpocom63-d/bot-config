"""Identity middleware.

* every update is mapped to a database row keyed by Telegram ID
* blocked users are stopped before any handler runs
* the open session is handed to the handler and committed afterwards
* admin rights come exclusively from ``ADMIN_IDS`` - never from a username
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject, Update
from sqlalchemy.ext.asyncio import AsyncSession

from config import settings
from database.repositories import user_repository
from database.session import session_scope
from utils.logger import get_logger

log = get_logger(__name__)

MISSING_CONTEXT: Any = None


def inner_event(event: TelegramObject) -> TelegramObject:
    """Unwrap an ``Update`` into the object handlers actually receive.

    Update-level middlewares are handed the ``Update`` wrapper, which has **no**
    ``from_user`` and no ``answer()``. Reading ``from_user`` straight off it
    always yields ``None``, which silently skipped every handler (that is why
    ``/start`` produced no reply).
    """
    if isinstance(event, Update):
        try:
            return event.event
        except Exception:  # noqa: BLE001 - unknown/empty update type
            return event
    return event


def is_admin(telegram_id: int | None) -> bool:
    if telegram_id is None:
        return False
    return int(telegram_id) in set(settings.admin_ids)


async def _safe_error_reply(event: TelegramObject) -> None:
    """Best-effort user-facing error message; never raises."""
    text = "⚠️ خطایی پیش آمد. لطفاً چند لحظه دیگر دوباره تلاش کنید."
    try:
        if isinstance(event, CallbackQuery):
            try:
                await event.answer("خطایی پیش آمد. دوباره تلاش کنید.", show_alert=True)
            except Exception:
                if event.message:
                    await event.message.answer(text)
        elif isinstance(event, Message):
            await event.answer(text)
    except Exception:
        # Last resort: nothing more we can do.
        return


class AuthMiddleware(BaseMiddleware):
    """Resolve (or create) the user and expose ``db_user`` + ``session``."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        tg_event = inner_event(event)
        tg_user = getattr(tg_event, "from_user", None)
        if tg_user is None or getattr(tg_user, "is_bot", False):
            return MISSING_CONTEXT

        try:
            async with session_scope() as session:
                user, created = await user_repository.get_or_create(
                    session,
                    tg_user.id,
                    tg_username=tg_user.username,
                    first_name=tg_user.first_name,
                    last_name=tg_user.last_name,
                )
                if created:
                    log.info("new user registered: telegram_id=%s", tg_user.id)

                if user.is_blocked:
                    log.info("blocked user update ignored: telegram_id=%s", tg_user.id)
                    if isinstance(tg_event, CallbackQuery):
                        await tg_event.answer("حساب شما مسدود شده است.", show_alert=True)
                    elif isinstance(tg_event, Message):
                        await tg_event.answer("حساب شما مسدود شده است.")
                    return MISSING_CONTEXT

                data["db_user"] = user
                data["session"] = session
                data["is_admin"] = is_admin(tg_user.id)
                # Handlers declare ``admin: bool``; aiogram resolves handler
                # arguments from this dict by name, so both spellings must be
                # present or every admin handler dies with
                # "missing 1 required positional argument: 'admin'".
                data["admin"] = data["is_admin"]
                try:
                    return await handler(event, data)
                except Exception:
                    # Discard the broken transaction so session_scope does not
                    # try to commit it (and so the user gets exactly one reply).
                    try:
                        await session.rollback()
                    except Exception:  # noqa: BLE001 - rollback may itself fail
                        pass
                    log.exception(
                        "handler failed for telegram_id=%s update_type=%s",
                        tg_user.id,
                        type(tg_event).__name__,
                    )
                    await _safe_error_reply(tg_event)
                    return MISSING_CONTEXT
        except Exception:
            log.exception(
                "auth/db middleware failed for telegram_id=%s update_type=%s",
                getattr(tg_user, "id", None),
                type(tg_event).__name__,
            )
            await _safe_error_reply(tg_event)
            return MISSING_CONTEXT


async def current_session(data: dict[str, Any]) -> AsyncSession:
    session = data.get("session")
    if session is None:
        raise RuntimeError("session middleware did not run")
    return session


__all__ = ["AuthMiddleware", "current_session", "inner_event", "is_admin"]
