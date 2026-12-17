"""Main menu and shared keyboards."""

from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

# Callback prefixes handled by the routers. Every button built here has a real
# handler; unknown callbacks are answered with a friendly "expired" message.
CB_MENU = "m"
CB_BACK = "m:back"


def main_menu(*, is_admin: bool = False) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    rows = [
        ("🛍 خرید سرویس", "m:buy"),
        ("📦 سرویس‌های من", "m:services"),
        ("💰 کیف پول", "m:wallet"),
        ("🔄 تمدید سرویس", "m:renew"),
        ("📊 وضعیت مصرف", "m:usage"),
        ("🎫 کد تخفیف", "m:discount"),
        ("🎧 پشتیبانی", "m:support"),
        ("📖 راهنمای اتصال", "m:guide"),
        ("👤 حساب کاربری", "m:account"),
    ]
    for label, data in rows:
        builder.button(text=label, callback_data=data)
    builder.adjust(2)
    if is_admin:
        builder.row(InlineKeyboardButton(text="🛠 مدیریت", callback_data="adm:menu"))
    return builder.as_markup()


def back_button(target: str = CB_BACK) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="↩️ بازگشت", callback_data=target)
    builder.adjust(1)
    return builder.as_markup()


def confirm_cancel(*, confirm: str, confirm_label: str = "✅ تأیید", cancel: str = "m:cancel") -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text=confirm_label, callback_data=confirm)
    builder.button(text="❌ انصراف", callback_data=cancel)
    builder.adjust(2)
    return builder.as_markup()


def support_menu() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="✉️ ارسال پیام جدید", callback_data="sup:new")
    builder.button(text="📂 تیکت‌های من", callback_data="sup:list")
    builder.button(text="↩️ بازگشت", callback_data=CB_BACK)
    builder.adjust(1)
    return builder.as_markup()


__all__ = ["CB_BACK", "CB_MENU", "back_button", "confirm_cancel", "main_menu", "support_menu"]
