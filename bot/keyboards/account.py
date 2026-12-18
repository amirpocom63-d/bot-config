"""Account / services / wallet keyboards.

Button colours follow Bot API 9.4 ``InlineKeyboardButton.style``:
``success`` = the positive action, ``primary`` = navigation, ``danger`` =
cancel.
"""

from __future__ import annotations

from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder


def service_list_keyboard(service_ids: list[int]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for sid in service_ids:
        builder.button(text=f"🧩 سرویس #{sid}", callback_data=f"svc:{sid}", style="primary")
    builder.button(text="↩️ بازگشت", callback_data="m:back", style="primary")
    builder.adjust(1)
    return builder.as_markup()


def service_detail_keyboard(service_id: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    # The three delivery buttons: full subscription link, raw config file, QR.
    builder.button(
        text="📥 دریافت ساب",
        callback_data=f"svc:cfg:{service_id}",
        style="success",
    )
    builder.button(
        text="📄 دریافت کانفیگ‌های خام",
        callback_data=f"svc:raw:{service_id}",
        style="primary",
    )
    builder.button(text="🔳 دریافت QR", callback_data=f"svc:qr:{service_id}", style="primary")
    builder.button(text="📊 مشاهده مصرف", callback_data=f"svc:usage:{service_id}", style="primary")
    builder.button(text="🔄 تمدید", callback_data=f"ren:{service_id}", style="success")
    builder.button(text="🎧 پشتیبانی", callback_data="m:support", style="primary")
    builder.button(text="↩️ بازگشت", callback_data="m:services", style="primary")
    builder.adjust(1)
    return builder.as_markup()


def wallet_keyboard(*, has_unpaid: bool = False) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="➕ افزایش موجودی", callback_data="wal:topup", style="success")
    builder.button(text="⭐️ شارژ با استارز", callback_data="wal:stars", style="primary")
    builder.button(text="🎁 کد هدیه", callback_data="wal:gift", style="primary")
    builder.button(text="📜 تاریخچه تراکنش‌ها", callback_data="wal:history", style="primary")
    if has_unpaid:
        # The order survives an aborted flow; give the user a way back to it.
        builder.button(text="🧾 ادامهٔ پرداخت", callback_data="pay:resume", style="success")
    builder.button(text="↩️ بازگشت", callback_data="m:back", style="primary")
    builder.adjust(1)
    return builder.as_markup()


# Telegram Stars packages: the amount of Stars on each button.
STARS_PACKAGES: tuple[int, ...] = (10, 20, 40, 100)


def stars_keyboard(rate: int) -> InlineKeyboardMarkup:
    """Packages priced from ``rate`` toman per Star."""
    builder = InlineKeyboardBuilder()
    for stars in STARS_PACKAGES:
        toman = stars * rate
        builder.button(
            text=f"⭐️ {stars} — {toman:,} تومان",
            callback_data=f"stars:buy:{stars}",
            style="success",
        )
    builder.button(text="↩️ بازگشت", callback_data="m:wallet", style="primary")
    builder.adjust(1)
    return builder.as_markup()


def gift_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="↩️ بازگشت", callback_data="m:wallet", style="primary")
    builder.adjust(1)
    return builder.as_markup()


def history_keyboard(page: int, has_prev: bool, has_next: bool) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    if has_prev:
        builder.button(text="⬅️ قبلی", callback_data=f"wal:hist:{max(0, page - 1)}", style="primary")
    if has_next:
        builder.button(text="➡️ بعدی", callback_data=f"wal:hist:{page + 1}", style="primary")
    builder.button(text="↩️ بازگشت", callback_data="m:wallet", style="primary")
    builder.adjust(2)
    return builder.as_markup()


def confirm_purchase_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="✅ تأیید و ادامه", callback_data="buy:final", style="success")
    builder.button(text="↩️ بازگشت", callback_data="buy:back", style="primary")
    builder.adjust(1)
    return builder.as_markup()


__all__ = [
    "STARS_PACKAGES",
    "confirm_purchase_keyboard",
    "gift_keyboard",
    "history_keyboard",
    "service_detail_keyboard",
    "service_list_keyboard",
    "stars_keyboard",
    "wallet_keyboard",
]
