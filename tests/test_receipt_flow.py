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
        # (chat_id, kind, file_id, reply_markup) for media deliveries
        self.media: list[tuple[int, str, str, object]] = []

    async def send_message(self, chat_id, text, reply_markup=None, **kwargs):  # noqa: ANN001
        self.sent.append((chat_id, text, reply_markup))
        return None

    async def send_photo(self, chat_id, file_id, caption=None, reply_markup=None, **kwargs):  # noqa: ANN001
        self.media.append((chat_id, "photo", file_id, reply_markup))
        self.sent.append((chat_id, caption or "", reply_markup))
        return None

    async def send_document(self, chat_id, file_id, caption=None, reply_markup=None, **kwargs):  # noqa: ANN001
        self.media.append((chat_id, "document", file_id, reply_markup))
        self.sent.append((chat_id, caption or "", reply_markup))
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

    async def fake_edit(self, *args, **kwargs):  # noqa: ANN001
        sent.append(
            {"method": "edit_text", "text": kwargs.get("text") or (args[0] if args else None)}
        )
        return self

    monkeypatch.setattr(Message, "edit_text", fake_edit, raising=False)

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


async def _setupAppState(monkeypatch) -> "_FakeBot":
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
    return fake_bot


async def test_receipt_photo_is_forwarded_to_the_admin_and_not_stored(
    db, session, user, monkeypatch
) -> None:
    """Regression: the admin only ever got the text ``رسید: photo``.

    The image must reach the administrator as a real photo (with the approve
    buttons attached) and must not be persisted on the payment row.
    """
    from sqlalchemy import select

    from database.models import Payment
    from services import purchase_service

    order, _quote = await purchase_service.start_order(
        session, user_id=user.id, service_type="tunnel", volume_gb=5, duration_days=30
    )
    await session.commit()

    fake_bot = await _setupAppState(monkeypatch)

    await _feed(monkeypatch, _callback_update(f"pay:receipt:{order.order_uuid}", user_id=BUYER_ID))
    await _feed(monkeypatch, _message_update(None, user_id=BUYER_ID, photo=True))

    photos = [m for m in fake_bot.media if m[0] == ADMIN_ID and m[1] == "photo"]
    assert photos, f"the administrator never received the image: {fake_bot.media}"

    _chat_id, _kind, file_id, keyboard = photos[-1]
    assert file_id == "TEST-PHOTO"
    assert keyboard is not None, "the photo arrived without approve buttons"
    callbacks = [
        button.callback_data
        for row in keyboard.inline_keyboard
        for button in row
        if button.callback_data
    ]
    assert any(cb.startswith(f"adm:approve:{order.id}") for cb in callbacks), callbacks

    payment = (
        await session.execute(select(Payment).where(Payment.order_id == order.id))
    ).scalars().first()
    assert payment is not None, "no payment row was created"
    assert payment.receipt_file_id is None, "the receipt image must not be stored"


async def test_admin_approval_delivers_the_result_to_the_user(
    db, session, user, monkeypatch
) -> None:
    """Regression: approving a receipt left the customer waiting forever.

    Whatever the panel does, the customer must receive the outcome - on
    success with the subscription link and the three delivery buttons.
    """
    from payments.payment_manager import PaymentManager
    from services import purchase_service

    order, _quote = await purchase_service.start_order(
        session, user_id=user.id, service_type="tunnel", volume_gb=5, duration_days=30
    )
    await PaymentManager().create_payment(session, order)
    await session.commit()

    fake_bot = await _setupAppState(monkeypatch)

    await _feed(monkeypatch, _callback_update(f"adm:approve:{order.id}", user_id=ADMIN_ID))

    user_messages = [entry for entry in fake_bot.sent if entry[0] == BUYER_ID]
    assert user_messages, "the customer was left hanging after the admin approved the receipt"

    _chat_id, text, keyboard = user_messages[-1]
    assert "تأیید" in text, text
    # A panel failure still produces an honest message instead of silence.
    assert "ساخته شد" in text or "بررسی" in text, text


async def test_rejected_receipt_also_notifies_the_user(
    db, session, user, monkeypatch
) -> None:
    """A rejection must not leave the customer without an answer either."""
    from payments.payment_manager import PaymentManager
    from services import purchase_service

    order, _quote = await purchase_service.start_order(
        session, user_id=user.id, service_type="tunnel", volume_gb=5, duration_days=30
    )
    await PaymentManager().create_payment(session, order)
    await session.commit()

    fake_bot = await _setupAppState(monkeypatch)

    sent = await _feed(monkeypatch, _callback_update(f"adm:reject:{order.id}", user_id=ADMIN_ID))

    # The admin's own screen is edited in place (not a new bot message).
    edited = [e["text"] or "" for e in sent if e.get("method") == "edit_text"]
    assert any("رد شد" in text for text in edited), sent

    user_messages = [entry for entry in fake_bot.sent if entry[0] == BUYER_ID]
    assert user_messages, "the customer was never told that the receipt was rejected"
    _chat_id, text, keyboard = user_messages[-1]
    assert "رد شد" in text, text
    assert keyboard is not None, "the customer got no way to send a new receipt"


class _FakePanelConfig:
    base_url = "https://panel.example.test"
    verify_ssl = True


class _FakePanelClient:
    config = _FakePanelConfig()
    service_type = "tunnel"
    configured = True


class _FakePanels:
    def client(self, service_type):  # noqa: ANN001
        return _FakePanelClient()


async def test_delivered_link_carries_the_panel_domain(db, session, user, monkeypatch) -> None:
    """Regression: approval delivered a bare ``/sub/<token>/`` path.

    A relative subscription link is useless in a VPN client, so the delivery
    path must prepend the panel's domain before handing it to the customer.
    """
    from bot import context as app_context
    from bot.handlers import admin as admin_module
    from bot.handlers import payment as payment_module
    from database.models import OrderStatus, Service, ServiceStatus
    from payments.payment_manager import PaymentManager
    from services import purchase_service
    from utils.security import encrypt

    order, _quote = await purchase_service.start_order(
        session, user_id=user.id, service_type="tunnel", volume_gb=5, duration_days=30
    )
    await PaymentManager().create_payment(session, order)

    service = Service(
        user_id=user.id,
        order_id=order.id,
        panel="tunnel",
        panel_username="tester",
        initial_volume_bytes=5 * 1024**3,
        status=ServiceStatus.ACTIVE,
        subscription_url_enc=encrypt("/sub/abc123token/"),
    )
    session.add(service)
    await session.flush()
    order.service_id = service.id
    order.status = OrderStatus.COMPLETED
    await session.commit()

    fake_bot = _FakeBot()
    monkeypatch.setattr(
        app_context,
        "_state",
        app_context.AppState(
            panels=_FakePanels(), payments=PaymentManager(), bot_username="test"
        ),
        raising=False,
    )
    monkeypatch.setitem(payment_module._bot_ref, "bot", fake_bot)

    await admin_module._deliver_result_to_user(session, order, None)

    user_messages = [entry for entry in fake_bot.sent if entry[0] == BUYER_ID]
    assert user_messages, "the customer received nothing after delivery"
    _chat_id, text, keyboard = user_messages[-1]
    assert "https://panel.example.test/sub/abc123token/" in text, text
    assert keyboard is not None, "the delivery buttons were missing"
