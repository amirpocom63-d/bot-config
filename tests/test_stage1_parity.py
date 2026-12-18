"""Stage 1 parity: جوین اجباری, card-to-card details and real delivery links.

Covered here (all of it without ever touching Telegram or a real panel):

1. **Forced join** - a non-member of the configured channel is stopped before
   the handler runs and gets a prompt with the join + check buttons; members,
   admins, group chats and the check callback itself always pass; a Telegram
   error fails *open* (with a log) instead of bricking the bot; membership
   answers are cached so a busy user does not hammer ``getChatMember``.
2. **Card-to-card** - the payment and top-up screens show the real card
   number/holder from settings, not a generic sentence.
3. **Delivery links** - the subscription link is the *full* URL including the
   panel domain, and the service screen has exactly three delivery buttons
   (ساب / کانفیگ خام / QR) where the raw configs are downloaded from
   ``GET /sub/<token>/raw``.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from aiogram import Bot
from aiogram.types import CallbackQuery, Chat, Message, Update
from aiogram.types import User as TgUser

from bot.middlewares.auth import AuthMiddleware  # noqa: F401 - imported for parity
from bot.middlewares.throttling import ThrottlingMiddleware  # noqa: F401

USER_ID = 111222333
ADMIN_ID = 999999999

CARD_NUMBER = "5022291632187561"
CARD_HOLDER = "جواهری"
CHANNEL = "mrvpn294"


# --------------------------------------------------------------------------- #
# update builders / feed helper
# --------------------------------------------------------------------------- #
def _tg_user(user_id: int) -> TgUser:
    return TgUser(id=user_id, is_bot=False, first_name="Ali", username="ali")


def _message_update(text: str | None, *, user_id: int, chat_type: str = "private") -> Update:
    chat = Chat(id=user_id, type=chat_type)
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
        id="cb-stage1",
        from_user=_tg_user(user_id),
        chat_instance="ci",
        message=message,
        data=data,
    )
    return Update(update_id=1, callback_query=cb)


async def _feed(monkeypatch, update: Update) -> list[dict]:
    """Feed a real update through the production dispatcher, recording replies."""
    from conftest import build_test_dispatcher

    sent: list[dict] = []

    async def fake_answer(self, *args, **kwargs):  # noqa: ANN001
        sent.append(
            {
                "method": "answer",
                "text": kwargs.get("text") or (args[0] if args else None),
                "reply_markup": kwargs.get("reply_markup"),
            }
        )
        return self

    async def fake_send(self, *args, **kwargs):  # noqa: ANN001
        sent.append(
            {
                "method": "message",
                "text": kwargs.get("text") or (args[0] if args else None),
                "reply_markup": kwargs.get("reply_markup"),
            }
        )
        return self

    monkeypatch.setattr(CallbackQuery, "answer", fake_answer, raising=False)
    monkeypatch.setattr(Message, "answer", fake_send, raising=False)
    monkeypatch.setattr(Message, "edit_text", fake_answer, raising=False)

    bot = Bot(token=os.environ["BOT_TOKEN"])
    try:
        await build_test_dispatcher().feed_update(bot, update)
    finally:
        await bot.session.close()
    return sent


def _texts(sent: list[dict]) -> list[str]:
    return [entry["text"] or "" for entry in sent]


# --------------------------------------------------------------------------- #
# 1. forced join (جوین اجباری)
# --------------------------------------------------------------------------- #
class _FakeMemberBot:
    """Answers ``get_chat_member`` like Telegram would, without the network."""

    def __init__(self, status: str = "member", *, error: bool = False) -> None:
        self.status = status
        self.error = error
        self.calls = 0

    async def get_chat_member(self, chat_id, user_id):  # noqa: ANN001
        self.calls += 1
        if self.error:
            raise RuntimeError("chat not found")
        return SimpleNamespace(status=self.status, is_member=self.status == "member")

    async def get_me(self):  # pragma: no cover - only used by the startup probe
        return SimpleNamespace(id=42, username="probe_bot")


async def _run_middleware(event, data) -> tuple[object, list]:
    """Run the real middleware against a handler that records it was reached."""
    from bot.middlewares.force_join import ForceJoinMiddleware

    reached: list[dict] = []

    async def handler(_event, _data):  # noqa: ANN001
        reached.append(_data)
        return "REACHED"

    result = await ForceJoinMiddleware()(handler, event, data)
    return result, reached


@pytest.fixture(autouse=True)
def _clean_force_join_cache():
    """The membership cache is module-global; never leak it between tests."""
    from bot.middlewares.force_join import clear_cache

    clear_cache()
    yield
    clear_cache()


async def test_force_join_blocks_a_non_member(db, monkeypatch) -> None:
    from bot.middlewares import force_join as fw

    bot = _FakeMemberBot("left")
    sent: list[dict] = []

    async def fake_answer(self, *args, **kwargs):  # noqa: ANN001
        sent.append({"text": kwargs.get("text") or (args[0] if args else None), "kb": kwargs.get("reply_markup")})
        return self

    monkeypatch.setattr(Message, "answer", fake_answer, raising=False)

    result, reached = await _run_middleware(
        _message_update("/start", user_id=USER_ID), {"bot": bot}
    )

    assert reached == [], "a non-member must not reach the handler"
    assert result is None
    assert sent, "the user was never told to join"
    assert CHANNEL in sent[0]["text"]
    assert sent[0]["kb"] is not None
    callbacks = [
        button.callback_data
        for row in sent[0]["kb"].inline_keyboard
        for button in row
        if button.callback_data
    ]
    assert "join:check" in callbacks, callbacks


async def test_force_join_lets_a_member_through(db) -> None:
    bot = _FakeMemberBot("member")
    _result, reached = await _run_middleware(
        _message_update("/start", user_id=USER_ID), {"bot": bot}
    )
    assert reached, "a member must reach the handler"
    assert bot.calls == 1


async def test_force_join_admin_bypasses_the_gate(db) -> None:
    """An admin who is not a member must never be locked out of the panel."""
    bot = _FakeMemberBot("left")
    _result, reached = await _run_middleware(
        _message_update("/start", user_id=ADMIN_ID), {"bot": bot}
    )
    assert reached, "the admin was blocked by جوین اجباری"
    assert bot.calls == 0, "admins must not even be queried"


async def test_force_join_lets_the_check_button_through(db) -> None:
    """``join:check`` must reach its handler even for a non-member."""
    bot = _FakeMemberBot("left")
    # The gate reads ``event.data``, so the event must really be a CallbackQuery.
    event = _callback_update("join:check", user_id=USER_ID).callback_query
    _result, reached = await _run_middleware(event, {"bot": bot})
    assert reached, "the join-check callback was swallowed"


async def test_force_join_fails_open_when_telegram_errors(db) -> None:
    """A broken channel must never brick the bot for everybody."""
    bot = _FakeMemberBot(error=True)
    _result, reached = await _run_middleware(
        _message_update("/start", user_id=USER_ID), {"bot": bot}
    )
    assert reached, "a Telegram error must let the update through (fail open)"


async def test_force_join_ignores_group_chats(db) -> None:
    bot = _FakeMemberBot("left")
    _result, reached = await _run_middleware(
        _message_update("hi", user_id=USER_ID, chat_type="group"), {"bot": bot}
    )
    assert reached, "the gate must not apply outside private chats"
    assert bot.calls == 0


async def test_force_join_can_be_switched_off(db, session) -> None:
    from database import settings_repo

    await settings_repo.set_force_join_enabled(session, False)
    await session.commit()

    bot = _FakeMemberBot("left")
    _result, reached = await _run_middleware(
        _message_update("/start", user_id=USER_ID), {"bot": bot}
    )
    assert reached, "a disabled gate must not block anyone"
    assert bot.calls == 0


async def test_force_join_caches_the_membership_answer(db) -> None:
    """Two updates in a row must cost a single ``get_chat_member`` call."""
    bot = _FakeMemberBot("member")
    await _run_middleware(_message_update("/a", user_id=USER_ID), {"bot": bot})
    await _run_middleware(_message_update("/b", user_id=USER_ID), {"bot": bot})
    assert bot.calls == 1, f"membership was queried {bot.calls} times"


async def test_join_check_button_unlocks_the_menu(db, session, user, monkeypatch) -> None:
    """Pressing «✅ بررسی عضویت» re-queries Telegram and opens the menu."""
    from bot.handlers import start as start_module

    shown: list[int] = []

    async def fake_menu(_callback, _session, db_user):  # noqa: ANN001
        shown.append(db_user.telegram_id)

    monkeypatch.setattr(start_module, "_show_main_menu", fake_menu)

    async def fake_answer(self, *args, **kwargs):  # noqa: ANN001
        return self

    monkeypatch.setattr(CallbackQuery, "answer", fake_answer, raising=False)

    bot = _FakeMemberBot("member")
    callback = _callback_update("join:check", user_id=user.telegram_id).callback_query
    await start_module.cb_join_check(callback, bot, user, session)

    assert shown == [user.telegram_id], "a confirmed member must land on the menu"


async def test_join_check_keeps_prompting_a_non_member(db, session, user, monkeypatch) -> None:
    from bot.handlers import start as start_module

    alerts: list[str] = []

    async def fake_answer(self, text=None, *, show_alert=False, **kwargs):  # noqa: ANN001
        alerts.append(text or "")
        return self

    monkeypatch.setattr(CallbackQuery, "answer", fake_answer, raising=False)

    bot = _FakeMemberBot("left")
    callback = _callback_update("join:check", user_id=user.telegram_id).callback_query
    await start_module.cb_join_check(callback, bot, user, session)

    assert alerts and "عضو" in alerts[0], alerts


async def test_startup_probe_reports_whether_the_gate_works(db) -> None:
    """``can_verify`` is what the boot log's ``verified=True/False`` comes from."""
    from bot.middlewares.force_join import can_verify

    assert await can_verify(_FakeMemberBot("member"), CHANNEL) is True
    assert await can_verify(_FakeMemberBot("left"), CHANNEL) is False
    assert await can_verify(_FakeMemberBot(error=True), CHANNEL) is False


# --------------------------------------------------------------------------- #
# 2. card-to-card details
# --------------------------------------------------------------------------- #
async def test_card_details_come_from_settings(db, session) -> None:
    from database import settings_repo

    number, holder = await settings_repo.card_lines(session)
    assert CARD_NUMBER in number
    assert holder.endswith(CARD_HOLDER)


async def test_card_details_can_be_overridden(db, session) -> None:
    from database import settings_repo

    await settings_repo.set_raw(session, "card_number", "6037991234567890")
    await settings_repo.set_raw(session, "card_holder", "فروشگاه تست")
    await session.commit()

    number, holder = await settings_repo.card_lines(session)
    assert "6037991234567890" in number
    assert "فروشگاه تست" in holder


async def test_topup_screen_shows_the_card_details(db, monkeypatch) -> None:
    """The top-up form must print the card number and its holder."""
    user_id = 111222340
    await _feed(monkeypatch, _callback_update("wal:topup", user_id=user_id))
    sent = await _feed(monkeypatch, _message_update("50000", user_id=user_id))

    joined = "\n".join(_texts(sent))
    assert CARD_NUMBER in joined, joined
    assert CARD_HOLDER in joined, joined


async def test_payment_screen_shows_the_card_details(db, session, user, monkeypatch) -> None:
    """``pay:manual`` must print the card details next to the amount."""
    from aiogram.fsm.context import FSMContext
    from aiogram.fsm.storage.base import StorageKey
    from aiogram.fsm.storage.memory import MemoryStorage

    from bot.context import AppState
    from bot.handlers import payment as payment_module
    from bot.states.purchase import PurchaseStates
    from payments.payment_manager import PaymentManager
    from services import purchase_service

    order, _quote = await purchase_service.start_order(
        session, user_id=user.id, service_type="tunnel", volume_gb=5, duration_days=30
    )
    await session.commit()

    monkeypatch.setattr(
        payment_module,
        "get_state",
        lambda: AppState(panels=object(), payments=PaymentManager(), bot_username="test"),
    )
    # Make sure no leftover bot reference makes this handler talk to Telegram.
    monkeypatch.setitem(payment_module._bot_ref, "bot", None)

    storage = MemoryStorage()
    key = StorageKey(bot_id=1, chat_id=user.telegram_id, user_id=user.telegram_id)
    state = FSMContext(storage=storage, key=key)
    await state.set_state(PurchaseStates.payment)
    await state.update_data(order_uuid=order.order_uuid)

    sent: list[dict] = []

    async def fake_edit(self, *args, **kwargs):  # noqa: ANN001
        sent.append({"text": kwargs.get("text") or (args[0] if args else None)})
        return self

    async def fake_answer(self, *args, **kwargs):  # noqa: ANN001
        return self

    monkeypatch.setattr(Message, "edit_text", fake_edit, raising=False)
    monkeypatch.setattr(CallbackQuery, "answer", fake_answer, raising=False)

    callback = _callback_update("pay:manual", user_id=user.telegram_id).callback_query
    await payment_module.cb_pay_manual(callback, state, session, user)

    joined = "\n".join(_texts(sent))
    assert "پرداخت دستی" in joined, joined
    assert CARD_NUMBER in joined, joined
    assert CARD_HOLDER in joined, joined


# --------------------------------------------------------------------------- #
# 3. delivery: full link + raw configs + QR
# --------------------------------------------------------------------------- #
class _FakePanelConfig:
    base_url = "https://panel.example.test"
    verify_ssl = True


class _FakePanelClient:
    config = _FakePanelConfig()


class _FakePanels:
    def client(self, service_type):  # noqa: ANN001
        return _FakePanelClient()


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


async def test_subscription_url_prepends_the_panel_domain(active_service) -> None:
    from services import subscription_service

    url = subscription_service.subscription_url(active_service, "https://panel.example.test")
    assert url == "https://panel.example.test/sub/abc123token/"


async def test_subscription_url_keeps_an_absolute_url(active_service) -> None:
    from utils.security import encrypt

    from services import subscription_service

    active_service.subscription_url_enc = encrypt("https://other.example/sub/xyz/")
    url = subscription_service.subscription_url(active_service, "https://panel.example.test")
    assert url == "https://other.example/sub/xyz/"


async def test_subscription_url_without_a_panel_stays_relative(active_service) -> None:
    from services import subscription_service

    assert subscription_service.subscription_url(active_service) == "/sub/abc123token/"


def test_subscription_token_is_extracted() -> None:
    from services import subscription_service

    assert subscription_service.subscription_token("https://x.test/sub/tok1/?flag=1") == "tok1"
    assert subscription_service.subscription_token("/sub/tok2/") == "tok2"
    assert subscription_service.subscription_token("https://x.test/nope") is None
    assert subscription_service.subscription_token(None) is None


async def test_service_config_button_returns_the_full_link(
    db, session, user, active_service, monkeypatch
) -> None:
    """«📥 دریافت ساب» must answer with a link that includes the panel domain."""
    from bot.handlers import services as services_module

    monkeypatch.setattr(
        services_module, "get_state", lambda: SimpleNamespace(panels=_FakePanels())
    )

    sent = await _feed(monkeypatch, _callback_update(f"svc:cfg:{active_service.id}", user_id=user.telegram_id))

    joined = "\n".join(_texts(sent))
    assert "https://panel.example.test/sub/abc123token/" in joined, joined
    assert "/sub/abc123token/" in joined  # the relative path alone is not enough


async def test_service_detail_has_the_three_delivery_buttons(active_service) -> None:
    from bot.keyboards.account import service_detail_keyboard

    keyboard = service_detail_keyboard(active_service.id)
    buttons = [
        (button.text, button.callback_data)
        for row in keyboard.inline_keyboard
        for button in row
        if button.callback_data
    ]
    callbacks = [callback for _text, callback in buttons]
    labels = [text for text, _callback in buttons]

    assert f"svc:cfg:{active_service.id}" in callbacks
    assert f"svc:raw:{active_service.id}" in callbacks
    assert f"svc:qr:{active_service.id}" in callbacks
    assert any("دریافت ساب" in label for label in labels), labels
    assert any("کانفیگ‌های خام" in label for label in labels), labels
    assert any("QR" in label for label in labels), labels


class _FakeRawResponse:
    def __init__(self, text: str, content_type: str = "text/plain") -> None:
        self.text = text
        self.headers = {"content-type": content_type}

    def raise_for_status(self) -> None:  # pragma: no cover - never fails in tests
        return None


class _FakeAsyncClient:
    response: _FakeRawResponse | None = None

    def __init__(self, *args, **kwargs):  # noqa: ANN001
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):  # noqa: ANN001
        return False

    async def get(self, url, headers=None, **kwargs):  # noqa: ANN001, ANN002
        assert self.response is not None, "no canned response configured"
        return self.response


async def test_fetch_raw_configs_returns_plain_text(monkeypatch) -> None:
    from services import subscription_service

    _FakeAsyncClient.response = _FakeRawResponse("vless://one\nvless://two")
    monkeypatch.setattr(subscription_service.httpx, "AsyncClient", _FakeAsyncClient)

    text = await subscription_service.fetch_raw_configs(
        "https://panel.example.test", "tok", verify=False
    )
    assert text == "vless://one\nvless://two"


async def test_fetch_raw_configs_unwraps_json(monkeypatch) -> None:
    """Some panels answer ``/raw`` with JSON instead of plain text."""
    import json as jsonlib

    from services import subscription_service

    _FakeAsyncClient.response = _FakeRawResponse(
        jsonlib.dumps({"content": "vless://json"}), content_type="application/json"
    )
    monkeypatch.setattr(subscription_service.httpx, "AsyncClient", _FakeAsyncClient)

    text = await subscription_service.fetch_raw_configs(
        "https://panel.example.test", "tok", verify=False
    )
    assert text == "vless://json"


async def test_raw_configs_never_deliver_a_json_blob(monkeypatch) -> None:
    """Regression: the delivered .txt was JSON and no client could import it."""
    import json as jsonlib

    from services import subscription_service

    # Deeply nested envelope with objects instead of plain strings - the
    # shape that used to leak straight into the delivered file.
    _FakeAsyncClient.response = _FakeRawResponse(
        jsonlib.dumps(
            {
                "success": True,
                "data": {
                    "configs": [
                        {"type": "vless", "url": "vless://first-token@h:443?encryption=none#n"},
                        {"type": "vmess", "url": "vmess://c2Vjb25k#n"},
                    ]
                },
            }
        ),
        content_type="application/json",
    )
    monkeypatch.setattr(subscription_service.httpx, "AsyncClient", _FakeAsyncClient)

    text = await subscription_service.fetch_raw_configs(
        "https://panel.example.test", "tok", verify=False
    )
    assert text is not None, "the configs were dropped entirely"
    lines = text.splitlines()
    assert lines[0].startswith("vless://"), lines
    assert lines[1].startswith("vmess://"), lines
    assert "{" not in text and '"' not in text, text


async def test_raw_configs_decode_a_base64_body(monkeypatch) -> None:
    import base64

    from services import subscription_service

    payload = base64.b64encode(b"vless://one\nvless://two").decode()
    _FakeAsyncClient.response = _FakeRawResponse(payload, content_type="text/plain")
    monkeypatch.setattr(subscription_service.httpx, "AsyncClient", _FakeAsyncClient)

    text = await subscription_service.fetch_raw_configs(
        "https://panel.example.test", "tok", verify=False
    )
    assert text == "vless://one\nvless://two"


async def test_raw_configs_rejects_non_config_payloads(monkeypatch) -> None:
    """An error/HTML answer must yield None, never a broken file."""
    from services import subscription_service

    _FakeAsyncClient.response = _FakeRawResponse(
        "<html><body>panel</body></html>", content_type="text/html"
    )
    monkeypatch.setattr(subscription_service.httpx, "AsyncClient", _FakeAsyncClient)

    assert (
        await subscription_service.fetch_raw_configs(
            "https://panel.example.test", "tok", verify=False
        )
        is None
    )


async def test_fetch_raw_configs_without_a_panel_returns_none() -> None:
    from services import subscription_service

    assert await subscription_service.fetch_raw_configs(None, "tok") is None
    assert await subscription_service.fetch_raw_configs("https://x.test", None) is None


async def test_raw_configs_button_falls_back_when_the_panel_is_unreachable(
    db, session, user, active_service, monkeypatch
) -> None:
    """A panel outage must produce a friendly fallback, never a silent no-op."""
    from bot import context as app_context

    monkeypatch.setattr(app_context, "_state", None, raising=False)

    sent = await _feed(monkeypatch, _callback_update(f"svc:raw:{active_service.id}", user_id=user.telegram_id))

    joined = "\n".join(_texts(sent))
    assert "دریافت کانفیگ‌های خام" in joined, joined
    assert "دریافت ساب" in joined, joined  # tells the user which button to use instead


async def test_renew_button_from_the_service_screen_is_not_dead(
    db, session, user, active_service, monkeypatch
) -> None:
    """Regression: «🔄 تمدید» only matched when the FSM was already in
    ``choosing_service``, so pressing it from the service detail screen left
    the callback hanging with no handler at all."""
    sent = await _feed(monkeypatch, _callback_update(f"ren:{active_service.id}", user_id=user.telegram_id))

    joined = "\n".join(_texts(sent))
    assert "تمدید" in joined, joined

    callbacks = [
        button.callback_data
        for entry in sent
        if entry.get("reply_markup") is not None
        for row in entry["reply_markup"].inline_keyboard
        for button in row
        if button.callback_data
    ]
    assert any(cb.startswith("ren:vol:") for cb in callbacks), callbacks
