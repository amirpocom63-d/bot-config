"""Simple per-user rate limiting.

Works without Redis (in-memory). Redis can be plugged in later without
changing the handler code - the bot must keep working when Redis is absent.
"""

from __future__ import annotations

import time
from collections import defaultdict
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject

from .auth import inner_event

DEFAULT_LIMIT = 5
DEFAULT_WINDOW = 3.0
CALLBACK_LIMIT = 8
CALLBACK_WINDOW = 3.0


class ThrottlingMiddleware(BaseMiddleware):
    def __init__(self) -> None:
        super().__init__()
        self._hits: dict[int, list[float]] = defaultdict(list)
        self._last_warn: dict[int, float] = {}

    def _allow(self, key: int, limit: int, window: float) -> bool:
        now = time.monotonic()
        bucket = self._hits[key]
        cutoff = now - window
        bucket[:] = [t for t in bucket if t > cutoff]
        if len(bucket) >= limit:
            return False
        bucket.append(now)
        return True

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        target = inner_event(event)
        tg_user = getattr(target, "from_user", None)
        if tg_user is None or getattr(tg_user, "is_bot", False):
            return await handler(event, data)

        if isinstance(target, CallbackQuery):
            allowed = self._allow(tg_user.id, CALLBACK_LIMIT, CALLBACK_WINDOW)
            alert = "لطفاً کمی صبر کنید."
        elif isinstance(target, Message):
            allowed = self._allow(tg_user.id, DEFAULT_LIMIT, DEFAULT_WINDOW)
            alert = "لطفاً کمی صبر کنید و دوباره تلاش کنید."
        else:
            return await handler(event, data)

        if allowed:
            return await handler(event, data)

        now = time.monotonic()
        if now - self._last_warn.get(tg_user.id, 0) > 3:
            self._last_warn[tg_user.id] = now
            if isinstance(target, CallbackQuery):
                await target.answer(alert, show_alert=True)
            elif isinstance(target, Message):
                await target.answer(alert)
        return None


__all__ = ["ThrottlingMiddleware"]
