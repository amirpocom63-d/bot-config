"""Forced join (جوین اجباری) to a Telegram channel.

Every private-chat update is checked against one configurable channel before
the handler runs. The check is cached for a few minutes so a busy user does
not hammer ``getChatMember`` (Telegram rate-limits it).

Design notes:

* admins bypass the check - an admin who is not a member must never be locked
  out of the panel;
* if Telegram cannot answer (the bot is not an administrator of the channel,
  the channel was renamed, ...) the update is **allowed through** and a warning
  is logged once. Failing closed on an API error would brick the whole bot for
  every user the moment the channel misbehaves, which is far worse than a
  momentary hole in the check;
* the check only applies to private chats, never to groups.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject

from bot.keyboards.main import force_join_keyboard
from bot.middlewares.auth import inner_event, is_admin
from database import settings_repo
from database.session import session_scope
from utils.logger import get_logger

log = get_logger(__name__)

# Anything that is not a private chat is out of scope.
PRIVATE_ONLY = "private"

# Cache window for membership answers (seconds).
CACHE_TTL = 300.0
# Membership answers that could not be determined are retried sooner.
UNKNOWN_RETRY_TTL = 60.0

_cache: dict[int, tuple[float, bool | None]] = {}
# Channels we already complained about, so we log each problem once.
_warned: set[str] = set()


def forget(user_id: int) -> None:
    """Drop the cached answer (used after the user presses «بررسی عضویت»)."""
    _cache.pop(user_id, None)


def clear_cache() -> None:
    _cache.clear()
    _warned.clear()


def force_join_text(channel: str) -> str:
    return (
        "📢 <b>برای استفاده از ربات ابتدا در کانال زیر عضو شوید:</b>\n\n"
        f"<code>{channel}</code>\n\n"
        "پس از عضویت، روی «✅ بررسی عضویت» بزنید."
    )


def normalize_channel(raw: str) -> str:
    """Return the value Telegram accepts as ``chat_id`` for this setting."""
    return (raw or "").strip()


def _display_channel(raw: str) -> str:
    value = normalize_channel(raw)
    if value.startswith("-") or value.isdigit():
        return value
    return f"@{value.lstrip('@')}"


def _is_member(member: Any) -> bool:
    status = getattr(member, "status", None)
    if status in ("left", "kicked"):
        return False
    if status == "restricted":
        return bool(getattr(member, "is_member", False))
    return True


async def check_membership(bot: Any, user_id: int, channel: str) -> bool | None:
    """Return True/False, or None when Telegram could not answer."""
    channel = normalize_channel(channel)
    if not channel:
        return None

    chat_id: int | str = int(channel) if channel.lstrip("-").isdigit() else _display_channel(channel)

    now = time.monotonic()
    cached = _cache.get(user_id)
    if cached is not None and cached[0] > now:
        return cached[1]

    try:
        member = await bot.get_chat_member(chat_id, user_id)
        result: bool | None = _is_member(member)
    except Exception as exc:  # noqa: BLE001 - every Telegram error looks the same here
        result = None
        if channel not in _warned:
            _warned.add(channel)
            log.warning(
                "forced-join check failed for channel=%s (%s); allowing users through "
                "until it works - make sure the bot is an administrator of that channel",
                chat_id,
                type(exc).__name__,
            )

    _cache[user_id] = (now + (CACHE_TTL if result is not None else UNKNOWN_RETRY_TTL), result)
    return result


async def can_verify(bot: Any, channel: str) -> bool:
    """Startup probe: can the bot actually see membership of this channel?"""
    channel = normalize_channel(channel)
    if not channel:
        return False
    chat_id: int | str = int(channel) if channel.lstrip("-").isdigit() else _display_channel(channel)
    try:
        me = await bot.get_me()
        member = await bot.get_chat_member(chat_id, me.id)
        return _is_member(member)
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "forced-join channel %s cannot be verified (%s); the check will let users "
            "through until the bot is added as an administrator there",
            chat_id,
            type(exc).__name__,
        )
        return False


async def _show_prompt(event: TelegramObject, channel: str) -> None:
    text = force_join_text(channel)
    keyboard = force_join_keyboard(channel)
    if isinstance(event, CallbackQuery):
        try:
            await event.message.edit_text(text, reply_markup=keyboard)
            await event.answer()
            return
        except Exception:  # noqa: BLE001 - "message is not modified" etc.
            pass
        try:
            await event.answer("❌ ابتدا در کانال عضو شوید.", show_alert=True)
        except Exception:  # noqa: BLE001
            pass
        return
    if isinstance(event, Message):
        try:
            await event.answer(text, reply_markup=keyboard)
        except Exception:  # noqa: BLE001
            log.exception("could not send the forced-join prompt to %s", event.chat.id)


class ForceJoinMiddleware(BaseMiddleware):
    """Block private-chat updates until the user joined the channel."""

    # Callbacks that must always reach their handler: the join check itself.
    PASSTHROUGH = {"join:check"}

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        tg_event = inner_event(event)
        tg_user = getattr(tg_event, "from_user", None)
        if tg_user is None or getattr(tg_user, "is_bot", False):
            return await handler(event, data)

        if is_admin(tg_user.id):
            return await handler(event, data)

        chat = getattr(tg_event, "chat", None)
        if chat is not None and getattr(chat, "type", None) != PRIVATE_ONLY:
            return await handler(event, data)

        if getattr(tg_event, "data", None) in self.PASSTHROUGH:
            return await handler(event, data)

        bot = data.get("bot")
        if bot is None:
            return await handler(event, data)

        try:
            async with session_scope() as session:
                enabled = await settings_repo.get_force_join_enabled(session)
                channel = await settings_repo.get_force_join_channel(session)
        except Exception:  # noqa: BLE001 - a DB hiccup must not lock everybody out
            log.exception("forced-join settings could not be read; allowing the update")
            return await handler(event, data)

        if not enabled or not normalize_channel(channel):
            return await handler(event, data)

        joined = await check_membership(bot, tg_user.id, channel)
        if joined is False:
            await _show_prompt(tg_event, _display_channel(channel))
            return None

        return await handler(event, data)


__all__ = [
    "ForceJoinMiddleware",
    "can_verify",
    "check_membership",
    "clear_cache",
    "force_join_text",
    "forget",
    "normalize_channel",
]
