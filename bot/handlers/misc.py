"""Fallback handlers: /cancel, stale callbacks and the discount info screen.

This router is mounted **last** in ``build_root_router()``, so everything here
only ever sees a callback or a message that no other router wanted. That makes
it the right home for:

* ``/cancel`` / ``m:cancel`` - leave whatever flow the user is in;
* the catch-all for unknown or expired callbacks - without it Telegram keeps
  showing the "loading..." spinner forever, which looks like a dead bot;
* a gentle nudge when somebody types free text while no flow is active.
"""

from __future__ import annotations

from datetime import datetime, timezone

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.handlers.common import answer
from database.models import DiscountCode, User
from utils.helpers import human_jalali

router = Router(name="misc")

BACK_TO_MENU = "🏠 منوی اصلی"


# --------------------------------------------------------------------------- #
# leaving a flow
# --------------------------------------------------------------------------- #
@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext) -> None:
    await state.clear()
    await message.answer("لغو شد.")


@router.callback_query(F.data == "m:cancel")
async def cb_cancel(callback: CallbackQuery, state: FSMContext, db_user: User, session: AsyncSession) -> None:
    await answer(callback)
    await state.clear()
    from bot.handlers.start import _show_main_menu

    await _show_main_menu(callback, session, db_user)


# --------------------------------------------------------------------------- #
# discount codes (main menu -> 🎫 کد تخفیف)
# --------------------------------------------------------------------------- #
def _discount_value(code: DiscountCode) -> str:
    if code.kind == "fixed":
        return f"{code.value:,} تومان"
    return f"{code.value}٪"


def discount_info_keyboard():
    from aiogram.utils.keyboard import InlineKeyboardBuilder

    builder = InlineKeyboardBuilder()
    builder.button(text="🛍 شروع خرید", callback_data="m:buy", style="success")
    builder.button(text="↩️ بازگشت", callback_data="m:back", style="primary")
    builder.adjust(1)
    return builder.as_markup()


@router.callback_query(F.data == "m:discount")
async def cb_discount_info(callback: CallbackQuery, state: FSMContext, session: AsyncSession) -> None:
    await answer(callback)
    await state.clear()

    now = datetime.now(timezone.utc)
    result = await session.execute(
        select(DiscountCode)
        .where(
            DiscountCode.is_active.is_(True),
            (DiscountCode.expires_at.is_(None)) | (DiscountCode.expires_at > now),
        )
        .order_by(DiscountCode.created_at.desc())
        .limit(10)
    )
    codes = list(result.scalars().all())

    lines = ["🎫 <b>کدهای تخفیف</b>", ""]
    if not codes:
        lines.append("در حال حاضر کد تخفیف فعالی وجود ندارد.")
    for code in codes:
        parts = [f"<code>{code.code}</code> → <b>{_discount_value(code)}</b>"]
        if code.max_uses:
            parts.append(f"({code.used_count}/{code.max_uses})")
        if code.expires_at:
            parts.append(f"تا {human_jalali(code.expires_at)}")
        lines.append("• " + " ".join(parts))

    lines += [
        "",
        "کد را هنگام سفارش، در مرحلهٔ فاکتور وارد کنید.",
        "",
        f"🗓 امروز: {human_jalali(datetime.now(timezone.utc))}",
    ]
    await callback.message.edit_text("\n".join(lines), reply_markup=discount_info_keyboard())


# --------------------------------------------------------------------------- #
# catch-all: stale / unknown callbacks
# --------------------------------------------------------------------------- #
@router.callback_query()
async def cb_unknown_callback(callback: CallbackQuery, state: FSMContext) -> None:
    """Answer every callback no handler claimed.

    Without this a press on an old button leaves the spinner running forever
    (Telegram never times the callback out), which reads as "the bot is dead".
    """
    try:
        await callback.answer("⏳ این دکمه دیگر معتبر نیست.", show_alert=True)
    except Exception:  # noqa: BLE001 - callback already answered / too old
        pass

    # Offer a way back without destroying whatever the message currently shows.
    from aiogram.utils.keyboard import InlineKeyboardBuilder

    builder = InlineKeyboardBuilder()
    builder.button(text=BACK_TO_MENU, callback_data="m:back", style="primary")
    builder.adjust(1)
    try:
        await callback.message.edit_text(
            "⏳ این دکمه منقضی شده است؛ از منوی اصلی دوباره شروع کنید.",
            reply_markup=builder.as_markup(),
        )
    except Exception:  # noqa: BLE001 - message is not modified / too old to edit
        pass


# --------------------------------------------------------------------------- #
# catch-all: free text while no flow is active
# --------------------------------------------------------------------------- #
@router.message(F.text)
async def on_plain_text(message: Message, state: FSMContext) -> None:
    text = (message.text or "").strip()
    if not text or text.startswith("/"):
        # Commands are handled (or deliberately ignored) elsewhere.
        return
    if await state.get_state() is not None:
        # Some other handler owns this text; it simply did not match.
        return
    await message.answer("از منوی اصلی استفاده کنید: /start")


__all__ = ["router"]
