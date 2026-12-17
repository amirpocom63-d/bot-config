"""Regression tests for the admin panel.

The production bug: every admin handler declares ``admin: bool`` but
``AuthMiddleware`` only ever puts ``is_admin`` into the handler data, so aiogram
cannot resolve the argument and the callback dies before any reply is sent -
which looks like "the admin panel opens an error / never appears".
"""

from __future__ import annotations

import os
from datetime import datetime, timezone

from aiogram import Bot, Dispatcher
from aiogram.types import CallbackQuery, Chat, Message, Update
from aiogram.types import User as TgUser

from bot.middlewares.auth import AuthMiddleware  # noqa: F401 - imported for parity
from bot.middlewares.throttling import ThrottlingMiddleware  # noqa: F401

ADMIN_ID = 999999999


def _dispatcher() -> Dispatcher:
    """Production dispatcher, shared process-wide (see ``build_test_dispatcher``)."""
    from conftest import build_test_dispatcher

    return build_test_dispatcher()


def _callback_update(data: str, *, user_id: int) -> Update:
    tg_user = TgUser(id=user_id, is_bot=False, first_name="Boss", username="boss")
    chat = Chat(id=user_id, type="private")
    message = Message(
        message_id=10,
        date=datetime.now(timezone.utc),
        chat=chat,
        from_user=tg_user,
        text="menu",
    )
    cb = CallbackQuery(
        id="cb1",
        from_user=tg_user,
        chat_instance="ci",
        message=message,
        data=data,
    )
    return Update(update_id=1, callback_query=cb)


async def _feed(monkeypatch, update: Update) -> list[dict]:
    """Feed an update through the production dispatcher, recording replies."""
    sent: list[dict] = []

    async def fake_answer(self, *args, **kwargs):  # noqa: ANN001
        sent.append({"method": "answer", "text": kwargs.get("text") or (args[0] if args else None)})
        return self

    async def fake_edit(self, *args, **kwargs):  # noqa: ANN001
        sent.append({"method": "edit_text", "text": kwargs.get("text") or (args[0] if args else None)})
        return self

    monkeypatch.setattr(CallbackQuery, "answer", fake_answer, raising=False)
    monkeypatch.setattr(Message, "edit_text", fake_edit, raising=False)

    bot = Bot(token=os.environ["BOT_TOKEN"])
    try:
        await _dispatcher().feed_update(bot, update)
    finally:
        await bot.session.close()
    return sent


async def test_admin_menu_opens(db, monkeypatch) -> None:
    """``adm:menu`` must render the admin panel for an admin."""
    update = _callback_update("adm:menu", user_id=ADMIN_ID)
    sent = await _feed(monkeypatch, update)

    assert sent, "admin panel produced no reply at all"
    texts = [entry["text"] or "" for entry in sent]
    assert any("پنل مدیریت" in text for text in texts), texts


async def test_admin_receipts_lists_orders(db, monkeypatch) -> None:
    """``adm:receipts`` must render for an admin instead of raising."""
    update = _callback_update("adm:receipts", user_id=ADMIN_ID)
    sent = await _feed(monkeypatch, update)

    assert sent, "receipts panel produced no reply at all"
    texts = [entry["text"] or "" for entry in sent]
    assert any("رسید" in text for text in texts), texts


async def test_order_detail_renders_with_payments(db, session, user, monkeypatch) -> None:
    """``adm:order:<id>`` must render for an order that has a payment row.

    Regression: ``cb_order_detail`` iterated ``order.payments`` on an order it
    had loaded with ``session.get()``. That collection is lazy, and a lazy load
    inside an async handler raises ``sqlalchemy.exc.MissingGreenlet``, so the
    order detail screen never opened (the admin only got the generic error
    alert, while ``bot.middlewares.auth`` logged the traceback).
    """
    from database.models import Payment, PaymentStatus
    from services import purchase_service

    order, _quote = await purchase_service.start_order(
        session,
        user_id=user.id,
        service_type="tunnel",
        volume_gb=5,
        duration_days=30,
    )
    session.add(
        Payment(
            order_id=order.id,
            provider="manual",
            amount_toman=order.total_toman,
            status=PaymentStatus.PENDING,
        )
    )
    await session.commit()

    update = _callback_update(f"adm:order:{order.id}", user_id=ADMIN_ID)
    sent = await _feed(monkeypatch, update)

    texts = [entry["text"] or "" for entry in sent]
    assert any(f"سفارش #{order.id}" in text for text in texts), texts
    assert not any("خطایی پیش آمد" in text for text in texts), texts


async def test_non_admin_is_refused(db, monkeypatch) -> None:
    """A normal user must get the access-denied alert, not a crash."""
    update = _callback_update("adm:menu", user_id=111222333)
    sent = await _feed(monkeypatch, update)

    assert sent, "no reply for a non-admin"
    texts = [entry["text"] or "" for entry in sent]
    assert any("غیرمجاز" in text for text in texts), texts
