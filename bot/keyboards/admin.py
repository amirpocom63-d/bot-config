"""Admin panel keyboards. Access is enforced server-side from ADMIN_IDS.

Button colours follow Bot API 9.4 ``InlineKeyboardButton.style``:
``success`` = approve/confirm, ``primary`` = navigation, ``danger`` =
reject/close.
"""

from __future__ import annotations

from aiogram.types import InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder


def admin_menu_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="📊 داشبورد", callback_data="adm:dashboard", style="primary")
    builder.button(text="📦 سفارش‌ها", callback_data="adm:orders", style="primary")
    builder.button(text="🧾 رسیدهای در انتظار", callback_data="adm:receipts", style="success")
    builder.button(text="🔍 جست‌جوی کاربر", callback_data="adm:find", style="primary")
    builder.button(text="👥 کاربران", callback_data="adm:users", style="primary")
    builder.button(text="💸 درخواست‌های شارژ", callback_data="adm:topups", style="success")
    builder.button(text="🎫 تیکت‌ها", callback_data="adm:tickets", style="primary")
    builder.button(text="🏷 تعرفه‌ها", callback_data="adm:pricing", style="primary")
    builder.button(text="🎟 کد تخفیف", callback_data="adm:discount", style="primary")
    builder.button(text="🎁 کدهای هدیه", callback_data="adm:gifts", style="primary")
    builder.button(text="📡 وضعیت پنل‌ها", callback_data="adm:panels", style="primary")
    builder.button(text="📣 پیام همگانی", callback_data="adm:broadcast", style="primary")
    builder.button(text="⚙️ تنظیمات", callback_data="adm:settings", style="primary")
    builder.button(text="↩️ بازگشت", callback_data="m:back", style="primary")
    builder.adjust(2)
    return builder.as_markup()


def orders_keyboard(order_ids: list[int]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for oid in order_ids:
        builder.button(text=f"#{oid}", callback_data=f"adm:order:{oid}", style="primary")
    builder.button(text="🔄 به‌روزرسانی", callback_data="adm:orders", style="primary")
    builder.button(text="↩️ بازگشت", callback_data="adm:menu", style="primary")
    builder.adjust(3)
    return builder.as_markup()


def order_detail_keyboard(
    order_id: int, *, can_approve: bool, can_retry: bool
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    if can_approve:
        builder.button(
            text="✅ تأیید رسید", callback_data=f"adm:approve:{order_id}", style="success"
        )
        builder.button(text="❌ رد رسید", callback_data=f"adm:reject:{order_id}", style="danger")
    if can_retry:
        builder.button(
            text="🔁 تلاش مجدد ساخت",
            callback_data=f"adm:retry:{order_id}",
            style="primary",
        )
    builder.button(text="↩️ بازگشت", callback_data="adm:orders", style="primary")
    builder.adjust(1)
    return builder.as_markup()


def topups_keyboard(ids: list[int]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for tid in ids:
        builder.button(text=f"#{tid}", callback_data=f"adm:topup:{tid}", style="primary")
    builder.button(text="🔄 به‌روزرسانی", callback_data="adm:topups", style="primary")
    builder.button(text="↩️ بازگشت", callback_data="adm:menu", style="primary")
    builder.adjust(3)
    return builder.as_markup()


def topup_detail_keyboard(topup_id: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(
        text="✅ تأیید شارژ", callback_data=f"adm:topup_ok:{topup_id}", style="success"
    )
    builder.button(text="❌ رد", callback_data=f"adm:topup_no:{topup_id}", style="danger")
    builder.button(text="↩️ بازگشت", callback_data="adm:topups", style="primary")
    builder.adjust(1)
    return builder.as_markup()


def tickets_keyboard(ticket_ids: list[int]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for tid in ticket_ids:
        builder.button(text=f"🎫 {tid}", callback_data=f"adm:ticket:{tid}", style="primary")
    builder.button(text="🔄 به‌روزرسانی", callback_data="adm:tickets", style="primary")
    builder.button(text="↩️ بازگشت", callback_data="adm:menu", style="primary")
    builder.adjust(3)
    return builder.as_markup()


def ticket_detail_keyboard(ticket_id: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(
        text="✍️ ارسال پاسخ", callback_data=f"adm:reply:{ticket_id}", style="success"
    )
    builder.button(
        text="✅ بستن تیکت", callback_data=f"adm:close:{ticket_id}", style="danger"
    )
    builder.button(text="↩️ بازگشت", callback_data="adm:tickets", style="primary")
    builder.adjust(1)
    return builder.as_markup()


def pricing_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="🏷 قیمت تانل (هر GB)", callback_data="adm:price:tunnel", style="primary")
    builder.button(
        text="🏷 قیمت مستقیم (هر GB)", callback_data="adm:price:direct", style="primary"
    )
    builder.button(
        text="⏱ قیمت تمدید تانل (هر روز)",
        callback_data="adm:price:tunnel_day",
        style="primary",
    )
    builder.button(
        text="⏱ قیمت تمدید مستقیم (هر روز)",
        callback_data="adm:price:direct_day",
        style="primary",
    )
    builder.button(
        text="📦 حجم‌های قابل خرید", callback_data="adm:price:volumes", style="primary"
    )
    builder.button(
        text="⏳ مدت‌های اعتبار", callback_data="adm:price:durations", style="primary"
    )
    builder.button(text="↩️ بازگشت", callback_data="adm:menu", style="primary")
    builder.adjust(1)
    return builder.as_markup()


def discount_menu_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(
        text="➕ ساخت کد تخفیف", callback_data="adm:disc:new", style="success"
    )
    builder.button(text="📋 کدهای فعال", callback_data="adm:disc:list", style="primary")
    builder.button(text="↩️ بازگشت", callback_data="adm:menu", style="primary")
    builder.adjust(1)
    return builder.as_markup()


def gifts_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="➕ کد جدید", callback_data="adm:gift_add", style="success")
    builder.button(text="🔄 به‌روزرسانی", callback_data="adm:gifts", style="primary")
    builder.button(text="↩️ بازگشت", callback_data="adm:menu", style="primary")
    builder.adjust(1)
    return builder.as_markup()


def panels_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="🔄 بررسی مجدد", callback_data="adm:panels", style="primary")
    builder.button(text="🧪 گزارش کامل", callback_data="adm:panels_report", style="primary")
    builder.button(text="↩️ بازگشت", callback_data="adm:menu", style="primary")
    builder.adjust(1)
    return builder.as_markup()


def confirm_keyboard(action: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="✅ بله", callback_data=f"adm:yes:{action}", style="danger")
    builder.button(text="↩️ خیر", callback_data="adm:menu", style="primary")
    builder.adjust(1)
    return builder.as_markup()


def settings_keyboard(entries: list[tuple[str, str, str, str]]) -> InlineKeyboardMarkup:
    """Editable settings list.

    ``entries`` is a list of ``(key, label, current_value, kind)`` where kind is
    ``text`` (free-form value) or ``toggle`` (on/off).
    """
    builder = InlineKeyboardBuilder()
    for key, label, value, kind in entries:
        if kind == "toggle":
            on = (value or "").strip().lower() in {"1", "true", "yes", "on"}
            state = "روشن ✅" if on else "خاموش ❌"
        else:
            value = (value or "").strip() or "(پیش‌فرض)"
            state = value if len(value) <= 26 else value[:23] + "…"
        builder.button(text=f"{label}: {state}", callback_data=f"adm:set:{key}", style="primary")
    builder.button(text="↩️ بازگشت", callback_data="adm:menu", style="primary")
    builder.adjust(1)
    return builder.as_markup()


__all__ = [
    "admin_menu_keyboard",
    "confirm_keyboard",
    "discount_menu_keyboard",
    "gifts_keyboard",
    "order_detail_keyboard",
    "orders_keyboard",
    "panels_keyboard",
    "pricing_keyboard",
    "settings_keyboard",
    "ticket_detail_keyboard",
    "tickets_keyboard",
    "topup_detail_keyboard",
    "topups_keyboard",
]
