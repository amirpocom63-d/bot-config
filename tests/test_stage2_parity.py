"""Stage 2 parity: navigation rules, stale buttons, admin tools.

Covered here:

* ``/cancel`` and the "any menu button cancels" rule;
* the catch-all for callbacks no handler claimed (they used to spin forever);
* the buttons that had **no handler at all**: ``pay:enter_discount``,
  ``adm:close:<id>`` and the broadcast confirmation ``adm:yes:broadcast``;
* broadcast now previews and asks for confirmation instead of firing
  immediately;
* resuming an unpaid invoice after the flow was cancelled;
* the admin user list, detail page and balance adjustment;
* usage progress bar, Jalali dates and the custom welcome text.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone

from aiogram import Bot
from aiogram.types import CallbackQuery, Chat, Message, Update
from aiogram.types import User as TgUser

from bot.middlewares.auth import AuthMiddleware  # noqa: F401 - imported for parity
from bot.middlewares.throttling import ThrottlingMiddleware  # noqa: F401

ADMIN_ID = 999999999
USER_ID = 111222333


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _tg_user(user_id: int) -> TgUser:
    return TgUser(id=user_id, is_bot=False, first_name="Boss" if user_id == ADMIN_ID else "Ali", username="u")


def _message_update(text: str | None, *, user_id: int) -> Update:
    chat = Chat(id=user_id, type="private")
    message = Message(
        message_id=1,
        date=datetime.now(timezone.utc),
        chat=chat,
        from_user=_tg_user(user_id),
        text=text,
    )
    return Update(update_id=1, message=message)


def _callback_update(data: str, *, user_id: int) -> Update:
    chat = Chat(id=user_id, type="private")
    message = Message(
        message_id=2,
        date=datetime.now(timezone.utc),
        chat=chat,
        from_user=_tg_user(user_id),
        text="menu",
    )
    cb = CallbackQuery(
        id="cb-stage2",
        from_user=_tg_user(user_id),
        chat_instance="ci",
        message=message,
        data=data,
    )
    return Update(update_id=1, callback_query=cb)


async def _feed(monkeypatch, update: Update) -> list[dict]:
    from conftest import build_test_dispatcher

    sent: list[dict] = []

    async def record(self, *args, **kwargs):  # noqa: ANN001
        sent.append(
            {
                "text": kwargs.get("text") or (args[0] if args else None),
                "reply_markup": kwargs.get("reply_markup"),
            }
        )
        return self

    monkeypatch.setattr(CallbackQuery, "answer", record, raising=False)
    monkeypatch.setattr(Message, "answer", record, raising=False)
    monkeypatch.setattr(Message, "edit_text", record, raising=False)

    bot = Bot(token=os.environ["BOT_TOKEN"])
    try:
        await build_test_dispatcher().feed_update(bot, update)
    finally:
        await bot.session.close()
    return sent


def _texts(sent: list[dict]) -> list[str]:
    return [entry["text"] or "" for entry in sent]


def _callbacks(sent: list[dict]) -> list[str]:
    return [
        button.callback_data
        for entry in sent
        if entry.get("reply_markup") is not None
        for row in entry["reply_markup"].inline_keyboard
        for button in row
        if button.callback_data
    ]


class _RecorderBot:
    """Records outbound messages instead of calling Telegram."""

    def __init__(self) -> None:
        self.sent: list[tuple[int, str]] = []

    async def send_message(self, chat_id, text, **kwargs):  # noqa: ANN001
        self.sent.append((chat_id, text))


import pytest  # noqa: E402


@pytest.fixture
async def active_service(session, user):
    """A provisioned service whose stored subscription URL is relative."""
    from database.models import Service
    from utils.security import encrypt

    row = Service(
        user_id=user.id,
        panel="tunnel",
        panel_username="tester",
        initial_volume_bytes=5 * 1024**3,
        subscription_url_enc=encrypt("/sub/abc123token/"),
    )
    session.add(row)
    await session.flush()
    await session.commit()
    return row


# --------------------------------------------------------------------------- #
# /cancel + stale callbacks
# --------------------------------------------------------------------------- #
async def test_cancel_command_clears_the_state(db, monkeypatch) -> None:
    from aiogram.fsm.context import FSMContext
    from aiogram.fsm.storage.base import StorageKey
    from aiogram.fsm.storage.memory import MemoryStorage

    from bot.handlers.misc import cmd_cancel
    from bot.states.purchase import PurchaseStates

    storage = MemoryStorage()
    state = FSMContext(storage=storage, key=StorageKey(bot_id=1, chat_id=USER_ID, user_id=USER_ID))
    await state.set_state(PurchaseStates.confirming)
    await state.update_data(service_type="tunnel")

    sent: list[str] = []

    async def fake_answer(self, *args, **kwargs):  # noqa: ANN001
        sent.append(kwargs.get("text") or (args[0] if args else None))
        return self

    monkeypatch.setattr(Message, "answer", fake_answer, raising=False)
    await cmd_cancel(_message_update("/cancel", user_id=USER_ID).message, state)

    assert await state.get_state() is None, "/cancel must clear the FSM"
    assert sent and "لغو" in sent[0], sent


async def test_stale_callback_is_answered_instead_of_spinning(db, monkeypatch) -> None:
    """A callback nobody handles must still produce a visible reply."""
    sent = await _feed(monkeypatch, _callback_update("totally:unknown:9", user_id=USER_ID))

    joined = "\n".join(_texts(sent))
    assert sent, "an unknown callback produced no reply at all"
    assert "منقضی" in joined or "معتبر نیست" in joined, joined
    assert any(cb == "m:back" for cb in _callbacks(sent)), _callbacks(sent)


async def test_menu_button_cancels_the_running_flow(db, monkeypatch) -> None:
    """Standing rule: pressing any menu button abandons the current flow."""
    from conftest import build_test_dispatcher

    dp = build_test_dispatcher()
    storage = dp.fsm.storage
    from aiogram.fsm.storage.base import StorageKey

    # The dispatcher keys FSM state by the *real* bot id taken from BOT_TOKEN.
    bot_id = int(os.environ["BOT_TOKEN"].split(":")[0])
    key = StorageKey(bot_id=bot_id, chat_id=USER_ID, user_id=USER_ID)
    await storage.set_state(key, state="PurchaseStates:choosing_volume")

    await _feed(monkeypatch, _callback_update("m:guide", user_id=USER_ID))
    assert await storage.get_state(key) is None, "m:guide did not cancel the flow"

    # ...and the guide screen itself opened.
    # (state is None again, so a later /cancel is a no-op)


# --------------------------------------------------------------------------- #
# dead buttons
# --------------------------------------------------------------------------- #
async def test_discount_screen_lists_active_codes(db, session, user, monkeypatch) -> None:
    from database.models import DiscountCode

    session.add(
        DiscountCode(code="NOWAR20", kind="percent", value=20, is_active=True, per_user_limit=5)
    )
    await session.commit()

    sent = await _feed(monkeypatch, _callback_update("m:discount", user_id=user.telegram_id))

    joined = "\n".join(_texts(sent))
    assert "NOWAR20" in joined, joined
    assert "20٪" in joined, joined
    assert any(cb == "m:buy" for cb in _callbacks(sent)), _callbacks(sent)


async def test_enter_discount_button_is_handled(db, monkeypatch) -> None:
    """``pay:enter_discount`` used to have no handler (spinner forever)."""
    from aiogram.fsm.context import FSMContext
    from aiogram.fsm.storage.base import StorageKey
    from aiogram.fsm.storage.memory import MemoryStorage

    from bot.handlers.payment import cb_enter_discount_hint
    from bot.states.purchase import PurchaseStates

    state = FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=1, user_id=1))
    await state.set_state(PurchaseStates.entering_discount)

    alerts: list[str] = []

    async def fake_answer(self, text=None, **kwargs):  # noqa: ANN001
        alerts.append(text or "")
        return self

    edited: list[str] = []

    async def fake_edit(self, *args, **kwargs):  # noqa: ANN001
        edited.append(kwargs.get("text") or (args[0] if args else None))
        return self

    monkeypatch.setattr(CallbackQuery, "answer", fake_answer, raising=False)
    monkeypatch.setattr(Message, "edit_text", fake_edit, raising=False)

    callback = _callback_update("pay:enter_discount", user_id=1).callback_query
    await cb_enter_discount_hint(callback, state)

    assert alerts and "کد" in alerts[0], alerts
    assert edited, "the discount prompt was not re-shown"


async def test_close_ticket_button_actually_closes(db, session, user, monkeypatch) -> None:
    from database.models import SupportTicket, TicketState

    ticket = SupportTicket(ticket_no="T-1001", user_id=user.id, subject="test")
    session.add(ticket)
    await session.flush()
    await session.commit()

    sent = await _feed(monkeypatch, _callback_update(f"adm:close:{ticket.id}", user_id=ADMIN_ID))

    await session.refresh(ticket)
    assert ticket.state == TicketState.CLOSED, "adm:close did not close the ticket"
    assert any("تیکت" in text for text in _texts(sent)), _texts(sent)


# --------------------------------------------------------------------------- #
# broadcast preview + confirm
# --------------------------------------------------------------------------- #
async def test_broadcast_is_previewed_before_anything_is_sent(db, monkeypatch) -> None:
    from bot import context as app_context
    from payments.payment_manager import PaymentManager

    recorder = _RecorderBot()
    monkeypatch.setattr(
        app_context,
        "_state",
        app_context.AppState(
            panels=object(), payments=PaymentManager(), bot_username="test", extra={"bot": recorder}
        ),
        raising=False,
    )

    # 1. ask for the text
    await _feed(monkeypatch, _callback_update("adm:broadcast", user_id=ADMIN_ID))
    # 2. type it -> preview only
    preview = await _feed(monkeypatch, _message_update("پیام آزمایشی", user_id=ADMIN_ID))

    assert recorder.sent == [], f"the broadcast was sent before confirmation: {recorder.sent}"
    joined = "\n".join(_texts(preview))
    assert "پیش‌نمایش" in joined, joined
    assert "پیام آزمایشی" in joined, joined
    assert "adm:yes:broadcast" in _callbacks(preview), _callbacks(preview)

    # 3. confirm -> now it goes out
    await _feed(monkeypatch, _callback_update("adm:yes:broadcast", user_id=ADMIN_ID))
    assert recorder.sent, "confirming the broadcast sent nothing"
    assert any(text == "پیام آزمایشی" for _chat_id, text in recorder.sent)


# --------------------------------------------------------------------------- #
# resume an unpaid invoice
# --------------------------------------------------------------------------- #
async def test_unpaid_invoice_can_be_resumed(db, session, user, monkeypatch) -> None:
    from services import purchase_service

    order, _quote = await purchase_service.start_order(
        session, user_id=user.id, service_type="tunnel", volume_gb=5, duration_days=30
    )
    await session.commit()

    sent = await _feed(monkeypatch, _callback_update("pay:resume", user_id=user.telegram_id))

    joined = "\n".join(_texts(sent))
    assert "فاکتور سفارش" in joined, joined
    callbacks = _callbacks(sent)
    assert any(cb in ("pay:wallet", "pay:manual") for cb in callbacks), callbacks

    # Leave no FSM state behind for the tests that run after this file.
    await _feed(monkeypatch, _callback_update("m:back", user_id=user.telegram_id))


async def test_wallet_offers_the_resume_button(db, session, user, monkeypatch) -> None:
    from services import purchase_service

    await purchase_service.start_order(
        session, user_id=user.id, service_type="tunnel", volume_gb=2, duration_days=30
    )
    await session.commit()

    sent = await _feed(monkeypatch, _callback_update("m:wallet", user_id=user.telegram_id))
    assert "pay:resume" in _callbacks(sent), _callbacks(sent)

    await _feed(monkeypatch, _callback_update("m:back", user_id=user.telegram_id))


# --------------------------------------------------------------------------- #
# admin users list + balance
# --------------------------------------------------------------------------- #
async def test_admin_users_list_renders(db, session, user, monkeypatch) -> None:
    # Release the fixture's write transaction first: SQLite allows only one
    # writer, and AuthMiddleware opens its own session to insert the admin.
    await session.commit()

    sent = await _feed(monkeypatch, _callback_update("adm:users", user_id=ADMIN_ID))

    joined = "\n".join(_texts(sent))
    assert "کاربران" in joined, joined
    assert str(user.telegram_id) in joined, joined
    assert f"adm:u:{user.telegram_id}" in _callbacks(sent), _callbacks(sent)


async def test_admin_user_detail_has_balance_buttons(db, session, user, monkeypatch) -> None:
    await session.commit()

    sent = await _feed(monkeypatch, _callback_update(f"adm:u:{user.telegram_id}", user_id=ADMIN_ID))

    joined = "\n".join(_texts(sent))
    assert str(user.telegram_id) in joined, joined
    callbacks = _callbacks(sent)
    assert f"adm:bal:add:{user.telegram_id}" in callbacks, callbacks
    assert f"adm:bal:sub:{user.telegram_id}" in callbacks, callbacks


async def test_admin_can_add_and_remove_balance(db, session, user, monkeypatch) -> None:
    from aiogram.fsm.context import FSMContext
    from aiogram.fsm.storage.base import StorageKey
    from aiogram.fsm.storage.memory import MemoryStorage

    from bot.handlers.admin import on_admin_balance
    from bot.states.admin import AdminStates
    from database.repositories import wallet_repository

    state = FSMContext(storage=MemoryStorage(), key=StorageKey(bot_id=1, chat_id=1, user_id=1))
    sent: list[str] = []

    async def fake_answer(self, *args, **kwargs):  # noqa: ANN001
        sent.append(kwargs.get("text") or (args[0] if args else None))
        return self

    monkeypatch.setattr(Message, "answer", fake_answer, raising=False)

    # +5000
    await state.set_state(AdminStates.user_balance)
    await state.update_data(bal_mode="add", bal_user=user.telegram_id)
    await on_admin_balance(
        _message_update("5000", user_id=ADMIN_ID).message, state, session, True
    )
    assert await wallet_repository.get_balance(session, user.id) == 5000
    assert await state.get_state() is None, "the flow must end after one amount"

    # -2000
    await state.set_state(AdminStates.user_balance)
    await state.update_data(bal_mode="sub", bal_user=user.telegram_id)
    await on_admin_balance(
        _message_update("2000", user_id=ADMIN_ID).message, state, session, True
    )
    assert await wallet_repository.get_balance(session, user.id) == 3000

    # ...but not below zero
    await state.set_state(AdminStates.user_balance)
    await state.update_data(bal_mode="sub", bal_user=user.telegram_id)
    await on_admin_balance(
        _message_update("999999", user_id=ADMIN_ID).message, state, session, True
    )
    assert await wallet_repository.get_balance(session, user.id) == 3000


# --------------------------------------------------------------------------- #
# presentation parity: progress bar, jalali, welcome text
# --------------------------------------------------------------------------- #
def test_progress_bar_is_clamped() -> None:
    from utils.helpers import progress_bar

    assert progress_bar(0) == "░" * 10
    assert progress_bar(100) == "█" * 10
    assert progress_bar(50) == "█████░░░░░"
    assert progress_bar(-5) == "░" * 10
    assert progress_bar(1000) == "█" * 10


def test_jalali_conversion_is_correct() -> None:
    from datetime import datetime

    from utils.jalali import jalali_date

    # 2026-03-21 -> 1405/01/01 (Nowruz 1405)
    assert jalali_date(datetime(2026, 3, 21, tzinfo=timezone.utc)) == "1405/01/01"
    # 2026-12-18 -> 1405/09/27 (27 Azar 1405)
    assert jalali_date(datetime(2026, 12, 18, tzinfo=timezone.utc)) == "1405/09/27"


async def test_service_screen_shows_a_usage_bar_and_jalali_dates(
    db, session, user, active_service
) -> None:
    from services import subscription_service

    active_service.used_traffic_bytes = 5 * 1024**3 // 2  # 50% of 5 GiB
    await session.commit()

    text = subscription_service.describe(active_service, live=False)

    assert "█" in text and "░" in text, text
    assert "50%" in text or "50٪" in text, text
    # Jalali date sits next to the Gregorian one: 1405/xx/xx
    assert "1405/" in text, text


async def test_custom_welcome_text_is_used(db, session, user) -> None:
    from bot.handlers.start import welcome_text
    from database import settings_repo

    default = await welcome_text(session, user)
    assert "خوش آمدید" in default

    await settings_repo.set_raw(session, "welcome_text", "سلام {name}، خوش اومدی 🌟")
    await session.commit()

    custom = await welcome_text(session, user)
    assert "خوش اومدی 🌟" in custom, custom
    assert "{name}" not in custom, "the {name} placeholder must be replaced"
    assert user.first_name in custom, custom
