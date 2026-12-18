"""Stage 3 parity: gift codes and Telegram Stars (XTR) top-up.

Covered here:

* the ``gift_codes`` table + atomic single-use redemption;
* admin creating a gift code from the panel;
* the user redeeming it and the wallet being credited exactly once;
* the Stars package screen and the XTR invoice it produces;
* pre-checkout approval and the successful-payment credit;
* the new buttons on the wallet / admin keyboards.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone

from aiogram.types import CallbackQuery, Chat, Message, Update
from aiogram.types import User as TgUser

ADMIN_ID = 999999999
USER_ID = 111222333


def _tg_user(user_id: int) -> TgUser:
    return TgUser(
        id=user_id,
        is_bot=False,
        first_name="Boss" if user_id == ADMIN_ID else "Ali",
        username="u",
    )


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
        id="cb-stage3",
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

    from aiogram import Bot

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


# --------------------------------------------------------------------------- #
# gift codes: repository
# --------------------------------------------------------------------------- #
async def test_gift_code_redeems_exactly_once(db, session, user) -> None:
    from database.repositories import gift_repository

    row = await gift_repository.create(session, code="GIFT1", amount_toman=5000)
    await session.commit()
    assert row.code == "GIFT1"

    claimed = await gift_repository.redeem(session, code="gift1", telegram_id=user.telegram_id)
    await session.commit()
    assert claimed is not None and claimed.amount_toman == 5000
    assert claimed.used_by == user.telegram_id

    again = await gift_repository.redeem(session, code="GIFT1", telegram_id=user.telegram_id)
    assert again is None, "a gift code must be single-use"


async def test_duplicate_gift_code_is_rejected(db, session) -> None:
    from database.repositories.gift_repository import GiftError, create

    await create(session, code="DUP", amount_toman=1000)
    await session.commit()
    try:
        await create(session, code="dup", amount_toman=2000)
    except GiftError:
        pass
    else:
        raise AssertionError("duplicate code was accepted")


# --------------------------------------------------------------------------- #
# gift codes: admin creates, user redeems (through the dispatcher)
# --------------------------------------------------------------------------- #
async def test_admin_can_create_a_gift_code(db, session, monkeypatch) -> None:
    await session.commit()  # release the fixture write lock before AuthMiddleware runs

    await _feed(monkeypatch, _callback_update("adm:gift_add", user_id=ADMIN_ID))
    sent = await _feed(monkeypatch, _message_update("PARTY 75000", user_id=ADMIN_ID))

    joined = "\n".join(_texts(sent))
    assert "PARTY" in joined, joined

    from database.repositories import gift_repository

    row = await gift_repository.get_by_code(session, "PARTY")
    assert row is not None and row.amount_toman == 75000, row

    # leave no FSM state behind
    await _feed(monkeypatch, _callback_update("adm:menu", user_id=ADMIN_ID))


async def test_user_redeems_gift_code_and_gets_balance(db, session, user, monkeypatch) -> None:
    from database.models import GiftCode
    from database.repositories import gift_repository, wallet_repository

    session.add(GiftCode(code="WELCOME", amount_toman=20000))
    await session.commit()

    await _feed(monkeypatch, _callback_update("wal:gift", user_id=user.telegram_id))
    sent = await _feed(monkeypatch, _message_update("welcome", user_id=user.telegram_id))

    joined = "\n".join(_texts(sent))
    assert "کد هدیه اعمال شد" in joined, joined
    assert "20" in joined, joined
    assert await wallet_repository.get_balance(session, user.id) == 20000

    row = await gift_repository.get_by_code(session, "WELCOME")
    assert row is not None and row.used_by == user.telegram_id

    # second attempt with the same code fails
    await _feed(monkeypatch, _callback_update("wal:gift", user_id=user.telegram_id))
    sent2 = await _feed(monkeypatch, _message_update("WELCOME", user_id=user.telegram_id))
    assert "معتبر نیست" in "\n".join(_texts(sent2)), _texts(sent2)
    assert await wallet_repository.get_balance(session, user.id) == 20000


async def test_unknown_gift_code_is_rejected(db, session, user, monkeypatch) -> None:
    from database.repositories import wallet_repository

    await session.commit()  # release the fixture write lock before AuthMiddleware runs

    await _feed(monkeypatch, _callback_update("wal:gift", user_id=user.telegram_id))
    sent = await _feed(monkeypatch, _message_update("NOPE", user_id=user.telegram_id))

    assert "معتبر نیست" in "\n".join(_texts(sent)), _texts(sent)
    assert await wallet_repository.get_balance(session, user.id) == 0


# --------------------------------------------------------------------------- #
# Telegram Stars
# --------------------------------------------------------------------------- #
async def test_wallet_keyboard_offers_stars_and_gift(db) -> None:
    from bot.keyboards.account import wallet_keyboard

    cbs = [
        b.callback_data
        for row in wallet_keyboard().inline_keyboard
        for b in row
        if b.callback_data
    ]
    assert "wal:stars" in cbs, cbs
    assert "wal:gift" in cbs, cbs


async def test_admin_menu_has_the_gift_codes_button(db) -> None:
    from bot.keyboards.admin import admin_menu_keyboard

    cbs = [
        b.callback_data
        for row in admin_menu_keyboard().inline_keyboard
        for b in row
        if b.callback_data
    ]
    assert "adm:gifts" in cbs, cbs


async def test_stars_screen_lists_packages(db, session, user, monkeypatch) -> None:
    await session.commit()  # release the fixture write lock before AuthMiddleware runs

    sent = await _feed(monkeypatch, _callback_update("wal:stars", user_id=user.telegram_id))

    joined = "\n".join(_texts(sent))
    assert "استار" in joined, joined
    cbs = _callbacks(sent)
    assert any(cb.startswith("stars:buy:") for cb in cbs), cbs
    assert "m:wallet" in cbs, cbs


class _FakeBot:
    """Stands in for aiogram's Bot in direct handler tests."""

    def __init__(self) -> None:
        self.invoices: list[dict] = []
        self.pre_checkout: list[tuple[str, bool]] = []

    async def send_invoice(self, **kwargs):  # noqa: ANN001
        self.invoices.append(kwargs)
        return None

    async def answer_pre_checkout_query(self, query_id, ok, **kwargs):  # noqa: ANN001
        self.pre_checkout.append((query_id, ok))
        return True


async def test_stars_buy_builds_an_xtr_invoice(db, session, user) -> None:
    from bot.handlers.wallet import cb_stars_buy

    bot = _FakeBot()
    callback = _callback_update("stars:buy:40", user_id=user.telegram_id).callback_query

    await cb_stars_buy(callback, bot, session)

    assert len(bot.invoices) == 1, bot.invoices
    invoice = bot.invoices[0]
    assert invoice["currency"] == "XTR", invoice
    assert invoice["prices"][0].amount == 40, invoice
    # rate defaults to 5000 toman per star
    assert invoice["payload"] == "stars_wallet:200000", invoice
    assert invoice["chat_id"] == user.telegram_id


async def test_pre_checkout_is_approved(db, monkeypatch) -> None:
    from aiogram.types import PreCheckoutQuery

    from bot.handlers.wallet import on_pre_checkout

    called: list[dict] = []

    async def fake_answer(self, ok=False, error_message=None, **kwargs):  # noqa: ANN001
        called.append({"ok": ok, "error": error_message})
        return True

    monkeypatch.setattr(PreCheckoutQuery, "answer", fake_answer, raising=False)
    query = PreCheckoutQuery(
        id="pq-1",
        from_user=_tg_user(USER_ID),
        currency="XTR",
        total_amount=40,
        invoice_payload="stars_wallet:200000",
    )
    await on_pre_checkout(query)
    assert called and called[0]["ok"] is True, called


async def test_successful_payment_credits_the_wallet(db, session, user, monkeypatch) -> None:
    from aiogram.types import SuccessfulPayment

    from bot.handlers.wallet import on_successful_payment
    from database.repositories import wallet_repository

    payment = SuccessfulPayment(
        currency="XTR",
        total_amount=40,
        invoice_payload="stars_wallet:200000",
        telegram_payment_charge_id="ch_1",
        provider_payment_charge_id="prov_1",
    )
    base = _message_update(None, user_id=user.telegram_id).message
    message = Message(
        message_id=base.message_id,
        date=base.date,
        chat=base.chat,
        from_user=base.from_user,
        successful_payment=payment,
    )

    sent: list[str] = []

    async def fake_answer(self, *args, **kwargs):  # noqa: ANN001
        sent.append(kwargs.get("text") or (args[0] if args else None))
        return self

    monkeypatch.setattr(Message, "answer", fake_answer, raising=False)

    await on_successful_payment(message, session, user)
    await session.commit()

    assert await wallet_repository.get_balance(session, user.id) == 200000
    assert sent and "پرداخت با استارز انجام شد" in sent[0], sent

    # replaying the same charge must not double-credit
    await on_successful_payment(message, session, user)
    await session.commit()
    assert await wallet_repository.get_balance(session, user.id) == 200000


# --------------------------------------------------------------------------- #
# settings
# --------------------------------------------------------------------------- #
async def test_stars_rate_is_editable(db, session) -> None:
    from database import settings_repo

    assert await settings_repo.get_stars_rate(session) == 5000
    assert "stars_rate" in settings_repo.EDITABLE_SETTINGS

    await settings_repo.set_raw(session, "stars_rate", "6500")
    await session.commit()
    assert await settings_repo.get_stars_rate(session) == 6500
