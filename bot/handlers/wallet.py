"""Wallet: balance, top-up requests and transaction history."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from bot.handlers.common import answer
from bot.keyboards.account import history_keyboard, wallet_keyboard
from bot.states.payment import PaymentStates
from database import settings_repo
from database.models import User
from services import wallet_service
from services.wallet_service import WalletError
from utils.helpers import esc, human_datetime
from utils.validators import format_toman

router = Router(name="wallet")

PAGE_SIZE = 8


@router.callback_query(F.data == "m:wallet")
async def cb_wallet(callback: CallbackQuery, db_user: User, session: AsyncSession, state: FSMContext):
    await answer(callback)
    await state.clear()
    balance = await wallet_service.balance(session, db_user.id)
    has_unpaid = await _has_unpaid_order(session, db_user.id)
    await callback.message.edit_text(
        "💰 <b>کیف پول</b>\n\n"
        f"موجودی فعلی: <b>{format_toman(balance)} تومان</b>\n\n"
        "برای افزایش موجودی، درخواست ثبت کنید و رسید واریز را برای ادمین ارسال کنید. "
        "مبلغ پس از تأیید ادمین به موجودی شما اضافه می‌شود.",
        reply_markup=wallet_keyboard(has_unpaid=has_unpaid),
    )


async def _has_unpaid_order(session: AsyncSession, user_id: int) -> bool:
    from sqlalchemy import select

    from database.models import Order, OrderStatus

    result = await session.execute(
        select(Order.id)
        .where(
            Order.user_id == user_id,
            Order.status.in_((OrderStatus.PENDING, OrderStatus.AWAITING_PAYMENT)),
        )
        .limit(1)
    )
    return result.scalar_one_or_none() is not None


# --------------------------------------------------------------------------- #
# top-up
# --------------------------------------------------------------------------- #
@router.callback_query(F.data == "wal:topup")
async def cb_topup(callback: CallbackQuery, state: FSMContext):
    await answer(callback)
    await state.set_state(PaymentStates.awaiting_topup_amount)
    await callback.message.answer(
        f"➕ <b>افزایش موجودی</b>\n\n"
        f"مبلغ را به تومان وارد کنید (حداقل {wallet_service.TOPUP_MIN:,} و حداکثر {wallet_service.TOPUP_MAX:,})."
    )


@router.message(PaymentStates.awaiting_topup_amount, F.text)
async def on_topup_amount(message: Message, state: FSMContext, session: AsyncSession):
    raw = (message.text or "").strip().replace(",", "").replace("٬", "")
    if not raw.isdigit():
        await message.answer("❌ فقط عدد وارد کنید.")
        return
    amount = int(raw)
    try:
        # Validation only - nothing is stored yet.
        if amount < wallet_service.TOPUP_MIN or amount > wallet_service.TOPUP_MAX:
            raise WalletError("مبلغ خارج از محدوده مجاز است")
    except WalletError as exc:
        await message.answer(f"❌ {exc}")
        return

    await state.update_data(amount=amount)
    await state.set_state(PaymentStates.awaiting_topup_receipt)
    from aiogram.utils.keyboard import InlineKeyboardBuilder

    builder = InlineKeyboardBuilder()
    builder.button(text="📤 ارسال رسید", callback_data="wal:send_receipt")
    builder.button(text="↩️ انصراف", callback_data="m:wallet")
    builder.adjust(1)
    card_block = "\n".join(await settings_repo.card_lines(session))
    await message.answer(
        f"🧾 <b>مبلغ درخواستی: {format_toman(amount)} تومان</b>\n\n"
        "دقیقاً همین مبلغ را به کارت زیر واریز کنید:\n"
        f"{card_block}\n\n"
        "۱. روی «ارسال رسید» بزنید و عکس یا فایل رسید را بفرستید.\n"
        "۲. پس از تأیید ادمین، موجودی اضافه می‌شود.",
        reply_markup=builder.as_markup(),
    )


@router.callback_query(PaymentStates.awaiting_topup_receipt, F.data == "wal:send_receipt")
async def cb_send_receipt_hint(callback: CallbackQuery):
    await answer(callback)
    await callback.message.answer("📤 رسید واریز (عکس یا فایل) را همین‌جا ارسال کنید.")


@router.message(PaymentStates.awaiting_topup_receipt, F.photo | F.document)
async def on_topup_receipt(message: Message, state: FSMContext, session: AsyncSession, db_user: User):
    from services.support_service import MAX_DOCUMENT_SIZE

    data = await state.get_data()
    amount = int(data.get("amount") or 0)
    if amount <= 0:
        await state.clear()
        await message.answer("❌ مبلغ نامعتبر است. دوباره شروع کنید.")
        return

    if message.document:
        if message.document.file_size and message.document.file_size > MAX_DOCUMENT_SIZE:
            await message.answer("❌ حجم فایل بیشتر از حد مجاز است.")
            return
        file_id = message.document.file_id
    else:
        file_id = message.photo[-1].file_id

    try:
        request = await wallet_service.create_topup(session, db_user.id, amount, file_id)
    except WalletError as exc:
        await message.answer(f"❌ {exc}")
        return

    await state.clear()
    await message.answer(
        f"✅ درخواست شارژ ثبت شد.\nمبلغ: <b>{format_toman(amount)} تومان</b>\n"
        f"شناسه: <code>{request.id}</code>\n\nپس از تأیید ادمین موجودی اضافه می‌شود.",
        reply_markup=wallet_keyboard(has_unpaid=await _has_unpaid_order(session, db_user.id)),
    )

    from bot.handlers.payment import _notify_admins
    from bot.keyboards.admin import topup_detail_keyboard

    await _notify_admins(
        f"💸 <b>درخواست شارژ جدید</b>\n"
        f"کاربر: <code>{db_user.telegram_id}</code>\n"
        f"مبلغ: <b>{format_toman(amount)} تومان</b>\n"
        f"شناسه: <code>{request.id}</code>",
        keyboard=topup_detail_keyboard(request.id),
    )


@router.message(PaymentStates.awaiting_topup_receipt, F.text)
async def on_topup_receipt_text(message: Message):
    await message.answer("❌ لطفاً رسید را به‌صورت عکس یا فایل ارسال کنید.")


# --------------------------------------------------------------------------- #
# history
# --------------------------------------------------------------------------- #
@router.callback_query(F.data == "wal:history")
async def cb_history(callback: CallbackQuery, db_user: User, session: AsyncSession):
    await answer(callback)
    await _render_history(callback, db_user, session, page=0)


@router.callback_query(F.data.startswith("wal:hist:"))
async def cb_history_page(callback: CallbackQuery, db_user: User, session: AsyncSession):
    page = int(callback.data.split(":")[2])
    await answer(callback)
    await _render_history(callback, db_user, session, page=max(0, page))


async def _render_history(callback: CallbackQuery, db_user: User, session: AsyncSession, *, page: int):
    rows = await wallet_service.history(session, db_user.id, limit=PAGE_SIZE + 1, offset=page * PAGE_SIZE)
    has_next = len(rows) > PAGE_SIZE
    rows = rows[:PAGE_SIZE]

    if not rows:
        await callback.message.edit_text(
            "📜 <b>تاریخچه تراکنش‌ها</b>\n\nهنوز تراکنشی ثبت نشده است.",
            reply_markup=history_keyboard(page, has_prev=page > 0, has_next=False),
        )
        return

    lines = ["📜 <b>تاریخچه تراکنش‌ها</b>", ""]
    for row in rows:
        sign = "➕" if row.amount_toman > 0 else "➖"
        lines.append(
            f"{sign} <b>{format_toman(abs(row.amount_toman))} تومان</b> — {_kind(row.kind)}\n"
            f"   {human_datetime(row.created_at)}"
        )
        if row.note:
            lines.append(f"   <i>{esc(row.note)}</i>")

    await callback.message.edit_text(
        "\n".join(lines),
        reply_markup=history_keyboard(page, has_prev=page > 0, has_next=has_next),
    )


_KIND_LABELS = {
    "topup": "شارژ کیف پول",
    "purchase": "خرید سرویس",
    "refund": "بازپرداخت",
    "admin_adjust": "تنظیم دستی ادمین",
}


def _kind(kind: str) -> str:
    return _KIND_LABELS.get(kind, kind)


__all__ = ["router"]
