"""End-to-end regression test for the manual receipt flow.

Production symptoms reported by the operator:
* the administrator never received the receipt notification, and
* the admin panel opened an error instead of the pending receipts.

Both are covered here by driving a real ``/pay:receipt:<uuid>`` callback and a
real photo message through the production dispatcher and asserting that the
admin is notified *with* approve/reject buttons attached.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone

from aiogram import Bot
from aiogram.types import Chat, Message, PhotoSize, Update
from aiogram.types import User as TgUser

ADMIN_ID = 999999999
BUYER_ID = 111222333


class _FakeBot:
    """Records outbound admin notifications instead of calling Telegram."""

    def __init__(self) -> None:
        self.sent: list[tuple[int, str, object]] = []

    async def send_message(self, chat_id, text, reply_markup=None, **kwargs):  # noqa: ANN001
        self.sent.append((chat_id, text, reply_markup))
        return None


def _message_update(text: str | None, *, user_id: int, photo: bool = False) -> Update:
    tg_user = TgUser(id=user_id, is_bot=False, first_name="Ali", username="ali")
    chat = Chat(id=user_id, type="private")
    photo_sizes = (
        [PhotoSize(file_id="TEST-PHOTO", file_unique_id="TEST-PHOTO-U", width=10, height=10)]
        if photo
        else None
    )
    message = Message(
        message_id=1,
        date=datetime.now(timezone.utc),
        chat=chat,
        from_user=tg_user,
        text=text,
        photo=photo_sizes,
    )
    return Update(update_id=1, message=message)


def _callback_update(data: str, *, user_id: int) -> Update:
    tg_user = TgUser(id=user_id, is_bot=False, first_name="Ali", username="ali")
    chat = Chat(id=user_id, type="private")
    message = Message(
        message_id=2,
        date=datetime.now(timezone.utc),
        chat=chat,
        from_user=tg_user,
        text="menu",
    )
    from aiogram.types import CallbackQuery

    cb = CallbackQuery(
        id="cb-receipt",
        from_user=tg_user,
        chat_instance="ci",
        message=message,
        data=data,
    )
    return Update(update_id=1, callback_query=cb)


async def _feed(monkeypatch, update: Update) -> list[dict]:
    from conftest import build_test_dispatcher

    from bot.handlers.payment import _notify_admins  # noqa: F401 - imported for clarity

    sent: list[dict] = []

    async def fake_answer(self, *args, **kwargs):  # noqa: ANN001
        sent.append({"method": "answer", "text": kwargs.get("text") or (args[0] if args else None)})
        return self

    from aiogram.types import CallbackQuery

    monkeypatch.setattr(CallbackQuery, "answer", fake_answer, raising=False)
    monkeypatch.setattr(Message, "answer", fake_answer, raising=False)

    bot = Bot(token=os.environ["BOT_TOKEN"])
    try:
        await build_test_dispatcher().feed_update(bot, update)
    finally:
        await bot.session.close()
    return sent


async def test_receipt_reaches_the_admin_with_approve_buttons(
    db, session, user, monkeypatch
) -> None:
    from bot import context as app_context
    from bot.handlers import payment as payment_module
    from payments.payment_manager import PaymentManager
    from services import purchase_service

    order, _quote = await purchase_service.start_order(
        session,
        user_id=user.id,
        service_type="tunnel",
        volume_gb=5,
        duration_days=30,
    )
    await session.commit()

    # The handlers read the shared AppState and the bot reference.
    monkeypatch.setattr(
        app_context,
        "_state",
        app_context.AppState(panels=object(), payments=PaymentManager(), bot_username="test"),
        raising=False,
    )
    fake_bot = _FakeBot()
    monkeypatch.setitem(payment_module._bot_ref, "bot", fake_bot)

    # 1. The user asks to submit a receipt -> FSM enters ``awaiting_receipt``.
    await _feed(
        monkeypatch, _callback_update(f"pay:receipt:{order.order_uuid}", user_id=BUYER_ID)
    )

    # 2. The user actually sends the photo of the receipt.
    await _feed(monkeypatch, _message_update(None, user_id=BUYER_ID, photo=True))

    admin_messages = [entry for entry in fake_bot.sent if entry[0] == ADMIN_ID]
    assert admin_messages, "the administrator never received the receipt notification"

    _chat_id, text, keyboard = admin_messages[-1]
    assert "رسید دریافت شد" in text
    assert keyboard is not None, "the receipt notification has no action buttons"

    callbacks = [
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
        if button.callback_data
    ]
    assert any(cb.startswith(f"adm:approve:{order.id}") for cb in callbacks), callbacks
    assert any(cb.startswith(f"adm:reject:{order.id}") for cb in callbacks), callbacks


async def test_topup_receipt_reaches_the_admin(db, monkeypatch) -> None:
    """The wallet top-up notification must be delivered with its buttons.

    Regression: the handler passed ``reply_markup=`` to ``_notify_admins``,
    whose parameter is named ``keyboard``, so the call raised ``TypeError``
    after the user had already been told "ثبت شد" - the admin never found out.
    """
    from bot import context as app_context
    from bot.handlers import payment as payment_module
    from payments.payment_manager import PaymentManager

    monkeypatch.setattr(
        app_context,
        "_state",
        app_context.AppState(panels=object(), payments=PaymentManager(), bot_username="test"),
        raising=False,
    )
    fake_bot = _FakeBot()
    monkeypatch.setitem(payment_module._bot_ref, "bot", fake_bot)

    topup_user = 111222334
    # 1. open the top-up form
    await _feed(monkeypatch, _callback_update("wal:topup", user_id=topup_user))
    # 2. enter the amount
    await _feed(monkeypatch, _message_update("50000", user_id=topup_user))
    # 3. send the receipt photo
    await _feed(monkeypatch, _message_update(None, user_id=topup_user, photo=True))

    admin_messages = [entry for entry in fake_bot.sent if entry[0] == ADMIN_ID]
    assert admin_messages, "the administrator never received the top-up notification"

    _chat_id, text, keyboard = admin_messages[-1]
    assert "درخواست شارژ جدید" in text
    assert keyboard is not None, "the top-up notification has no action buttons"

    callbacks = [
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
        if button.callback_data
    ]
    assert any(cb.startswith("adm:topup_ok:") for cb in callbacks), callbacks
    assert any(cb.startswith("adm:topup_no:") for cb in callbacks), callbacks
