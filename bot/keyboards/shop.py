"""Shop / purchase flow keyboards.

Button colours follow Bot API 9.4 ``InlineKeyboardButton.style``:
``success`` = the positive action, ``primary`` = navigation, ``danger`` =
cancel. Unavailable service types are left unstyled so they read as inactive.
"""

from __future__ import annotations

from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from config import SERVICE_DIRECT, SERVICE_TUNNEL, SERVICE_LABELS


def service_type_keyboard(*, tunnel_ok: bool, direct_ok: bool) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(
        text=("🟢 " if tunnel_ok else "⚪️ ") + SERVICE_LABELS[SERVICE_TUNNEL],
        callback_data=f"buy:type:{SERVICE_TUNNEL}",
        style="success" if tunnel_ok else None,
    )
    builder.button(
        text=("🟢 " if direct_ok else "⚪️ ") + SERVICE_LABELS[SERVICE_DIRECT],
        callback_data=f"buy:type:{SERVICE_DIRECT}",
        style="success" if direct_ok else None,
    )
    builder.button(text="↩️ بازگشت", callback_data="m:back", style="primary")
    builder.adjust(1)
    return builder.as_markup()


def volume_keyboard(volumes: tuple[int, ...], *, back: str = "buy:back") -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for volume in volumes:
        builder.button(text=f"{volume} GB", callback_data=f"buy:vol:{volume}", style="primary")
    builder.button(text="✍️ حجم دلخواه", callback_data="buy:vol:custom", style="primary")
    builder.button(text="↩️ بازگشت", callback_data=back, style="primary")
    builder.adjust(3)
    return builder.as_markup()


def duration_keyboard(durations: tuple[int, ...]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for days in durations:
        builder.button(text=f"{days} روز", callback_data=f"buy:dur:{days}", style="primary")
    builder.button(text="↩️ بازگشت", callback_data="buy:back", style="primary")
    builder.adjust(3)
    return builder.as_markup()


def invoice_keyboard(*, can_pay_wallet: bool) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    if can_pay_wallet:
        builder.button(text="💳 پرداخت از کیف پول", callback_data="pay:wallet", style="success")
    builder.button(text="🧾 پرداخت دستی (رسید)", callback_data="pay:manual", style="primary")
    builder.button(text="🎫 کد تخفیف", callback_data="pay:discount", style="primary")
    builder.button(text="❌ انصراف از سفارش", callback_data="pay:cancel", style="danger")
    builder.adjust(1)
    return builder.as_markup()


def receipt_keyboard(order_uuid: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="📤 ارسال رسید", callback_data=f"pay:receipt:{order_uuid}", style="success")
    builder.button(text="🔁 بررسی وضعیت", callback_data=f"pay:status:{order_uuid}", style="primary")
    builder.button(text="❌ انصراف", callback_data="pay:cancel", style="danger")
    builder.adjust(1)
    return builder.as_markup()


def discount_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="✍️ وارد کردن کد", callback_data="pay:enter_discount", style="success")
    builder.button(text="↩️ بازگشت", callback_data="pay:back", style="primary")
    builder.adjust(1)
    return builder.as_markup()


__all__ = [
    "discount_keyboard",
    "duration_keyboard",
    "invoice_keyboard",
    "receipt_keyboard",
    "service_type_keyboard",
    "volume_keyboard",
]
