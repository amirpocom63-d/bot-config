"""Regression tests for the /start flow.

The production bug was: ``user_repository.get_or_create()`` passed
``referred_by_id`` to the ``User`` model, which has no such column, so every
*new* user raised ``TypeError`` inside ``AuthMiddleware`` and the update was
aborted before any reply could be sent. These tests drive a real update
through the real dispatcher (router registration + filters + middleware +
keyboard building) with a SQLite database, and assert that a welcome message
is actually produced.

No network call is ever made: ``Message.answer`` is replaced by a recorder.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone

from aiogram import Bot, Dispatcher
from aiogram.types import Chat, Message, Update
from aiogram.types import User as TgUser

from bot.middlewares.auth import AuthMiddleware
from bot.middlewares.throttling import ThrottlingMiddleware

NEW_USER_ID = 555666777


def _make_update(text: str = "/start", *, user_id: int = NEW_USER_ID) -> Update:
    """Build a private chat message update."""
    tg_user = TgUser(id=user_id, is_bot=False, first_name="Ali", username="ali")
    chat = Chat(id=user_id, type="private")
    message = Message(
        message_id=1,
        date=datetime.now(timezone.utc),
        chat=chat,
        from_user=tg_user,
        text=text,
    )
    return Update(update_id=1, message=message)


_DISPATCHER: Dispatcher | None = None


def _dispatcher() -> Dispatcher:
    """Build the production dispatcher exactly once.

    ``build_root_router()`` wires module-level router singletons, so it can
    only be called once per process (the same as in ``bot.main``).
    """
    global _DISPATCHER
    if _DISPATCHER is None:
        from bot.handlers import build_root_router

        dp = Dispatcher()
        dp.update.outer_middleware(ThrottlingMiddleware())
        dp.update.middleware(AuthMiddleware())
        dp.include_router(build_root_router())
        _DISPATCHER = dp
    return _DISPATCHER


async def _feed(monkeypatch, update: Update) -> list[dict]:
    sent: list[dict] = []

    async def fake_answer(self, text=None, *args, **kwargs):  # noqa: ANN001
        sent.append({"text": text, "reply_markup": kwargs.get("reply_markup")})
        return self

    monkeypatch.setattr(Message, "answer", fake_answer, raising=False)

    bot = Bot(token=os.environ["BOT_TOKEN"])
    try:
        await _dispatcher().feed_update(bot, update)
    finally:
        await bot.session.close()
    return sent


async def test_start_replies_to_a_brand_new_user(db, monkeypatch) -> None:
    """A user that does not exist yet must still get the welcome message."""
    update = _make_update(user_id=NEW_USER_ID)
    sent = await _feed(monkeypatch, update)

    assert sent, "/start produced no reply at all"
    welcome = sent[0]["text"]
    assert "خوش آمدید" in welcome or "سلام" in welcome
    # The main menu keyboard must be attached.
    assert sent[0]["reply_markup"] is not None
    assert len(sent[0]["reply_markup"].inline_keyboard) >= 5


async def test_start_registers_the_user_and_wallet(db, monkeypatch) -> None:
    """The new user row and its wallet are persisted by the middleware."""
    from sqlalchemy import select

    from database.models import User, Wallet

    update = _make_update(user_id=NEW_USER_ID)
    await _feed(monkeypatch, update)

    async with db() as session:
        user = (
            await session.execute(select(User).where(User.telegram_id == NEW_USER_ID))
        ).scalar_one_or_none()
        assert user is not None, "user was not created"
        wallet = (
            await session.execute(select(Wallet).where(Wallet.user_id == user.id))
        ).scalar_one_or_none()
        assert wallet is not None, "wallet was not created"
        assert int(wallet.balance_toman) == 0


async def test_start_does_not_require_prior_registration(db, monkeypatch) -> None:
    """Second /start for the same user must also answer (no duplicate crash)."""
    update = _make_update(user_id=NEW_USER_ID + 2)
    await _feed(monkeypatch, update)

    update2 = _make_update(user_id=NEW_USER_ID + 2)
    sent = await _feed(monkeypatch, update2)
    assert sent, "second /start produced no reply"


async def test_handler_failure_still_answers_the_user(db, monkeypatch) -> None:
    """If the welcome text blows up, the middleware must still reply."""
    from bot.handlers import start as start_module

    async def boom(*args, **kwargs):  # noqa: ANN001
        raise RuntimeError("simulated welcome failure")

    monkeypatch.setattr(start_module, "welcome_text", boom)

    update = _make_update(user_id=NEW_USER_ID + 3)
    sent = await _feed(monkeypatch, update)

    assert sent, "no user-visible answer after a handler failure"
    assert "خطا" in sent[0]["text"] or "خوش آمدید" in sent[0]["text"]
