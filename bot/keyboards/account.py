"""Account / services / wallet keyboards."""

from __future__ import annotations

from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder


def service_list_keyboard(service_ids: list[int]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for sid in service_ids:
        builder.button(text=f"🧩 سرویس #{sid}", callback_data=f"svc:{sid}")
    builder.button(text="↩️ بازگشت", callback_data="m:back")
    builder.adjust(1)
    return builder.as_markup()


def service_detail_keyboard(service_id: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="📥 دریافت مجدد کانفیگ", callback_data=f"svc:cfg:{service_id}")
    builder.button(text="🔳 نمایش QR", callback_data=f"svc:qr:{service_id}")
    builder.button(text="📊 مشاهده مصرف", callback_data=f"svc:usage:{service_id}")
    builder.button(text="🔄 تمدید", callback_data=f"svc:renew:{service_id}")
    builder.button(text="🎧 پشتیبانی", callback_data="m:support")
    builder.button(text="↩️ بازگشت", callback_data="m:services")
    builder.adjust(1)
    return builder.as_markup()


def wallet_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="➕ افزایش موجودی", callback_data="wal:topup")
    builder.button(text="📜 تاریخچه تراکنش‌ها", callback_data="wal:history")
    builder.button(text="↩️ بازگشت", callback_data="m:back")
    builder.adjust(1)
    return builder.as_markup()


def history_keyboard(page: int, has_prev: bool, has_next: bool) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    if has_prev:
        builder.button(text="⬅️ قبلی", callback_data=f"wal:hist:{max(0, page - 1)}")
    if has_next:
        builder.button(text="➡️ بعدی", callback_data=f"wal:hist:{page + 1}")
    builder.button(text="↩️ بازگشت", callback_data="m:wallet")
    builder.adjust(2)
    return builder.as_markup()


def confirm_purchase_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="✅ تأیید و ادامه", callback_data="buy:final")
    builder.button(text="↩️ بازگشت", callback_data="buy:back")
    builder.adjust(1)
    return builder.as_markup()


__all__ = [
    "confirm_purchase_keyboard",
    "history_keyboard",
    "service_detail_keyboard",
    "service_list_keyboard",
    "wallet_keyboard",
]
