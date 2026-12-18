"""Main menu and shared keyboards.

Button colours come from Bot API 9.4 (``InlineKeyboardButton.style``):

* ``success`` - green, the main call to action
* ``primary`` - blue, neutral navigation / information
* ``danger``  - red, destructive or cancel actions
* omitted     - the app's own default style

Colours are applied by Telegram clients, so older clients simply ignore the
field and show the usual default button.
"""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

# Callback prefixes handled by the routers. Every button built here has a real
# handler; unknown callbacks are answered with a friendly "expired" message.
CB_MENU = "m"
CB_BACK = "m:back"


def main_menu(*, is_admin: bool = False) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    # (label, callback, style)
    rows: list[tuple[str, str, str | None]] = [
        ("🛍 خرید سرویس", "m:buy", "success"),
        ("📦 سرویس‌های من", "m:services", "primary"),
        ("💰 کیف پول", "m:wallet", "primary"),
        ("🔄 تمدید سرویس", "m:renew", "primary"),
        ("📊 وضعیت مصرف", "m:usage", "primary"),
        ("🎫 کد تخفیف", "m:discount", "primary"),
        ("🎧 پشتیبانی", "m:support", "primary"),
        ("📖 راهنمای اتصال", "m:guide", "primary"),
        ("👤 حساب کاربری", "m:account", "primary"),
    ]
    for label, data, style in rows:
        builder.button(text=label, callback_data=data, style=style)
    builder.adjust(2)
    if is_admin:
        builder.row(
            InlineKeyboardButton(text="🛠 مدیریت", callback_data="adm:menu", style="primary")
        )
    return builder.as_markup()


def back_button(target: str = CB_BACK) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="↩️ بازگشت", callback_data=target, style="primary")
    builder.adjust(1)
    return builder.as_markup()


def force_join_keyboard(channel: str) -> InlineKeyboardMarkup:
    """جوین اجباری: join the channel, then confirm."""
    value = (channel or "").strip()
    if value.startswith(("http://", "https://")):
        url: str | None = value
    elif value.lstrip("-").isdigit():
        # A private channel id has no t.me link - only the check button makes sense.
        url = None
    else:
        url = f"https://t.me/{value.lstrip('@')}"

    builder = InlineKeyboardBuilder()
    if url:
        builder.button(text="📢 عضویت در کانال", url=url, style="success")
    builder.button(text="✅ بررسی عضویت", callback_data="join:check", style="primary")
    builder.adjust(1)
    return builder.as_markup()


def confirm_cancel(
    *, confirm: str, confirm_label: str = "✅ تأیید", cancel: str = "m:cancel"
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text=confirm_label, callback_data=confirm, style="success")
    builder.button(text="❌ انصراف", callback_data=cancel, style="danger")
    builder.adjust(2)
    return builder.as_markup()


def support_menu() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="✉️ ارسال پیام جدید", callback_data="sup:new", style="success")
    builder.button(text="📂 تیکت‌های من", callback_data="sup:list", style="primary")
    builder.button(text="↩️ بازگشت", callback_data=CB_BACK, style="primary")
    builder.adjust(1)
    return builder.as_markup()


__all__ = [
    "CB_BACK",
    "CB_MENU",
    "back_button",
    "confirm_cancel",
    "force_join_keyboard",
    "main_menu",
    "support_menu",
]
