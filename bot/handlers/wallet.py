"""Wallet: balance, top-up requests, Stars, gift codes and transaction history."""

from __future__ import annotations

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, LabeledPrice, Message, PreCheckoutQuery
from sqlalchemy.ext.asyncio import AsyncSession

from bot.handlers.common import answer
from bot.keyboards.account import gift_keyboard, history_keyboard, stars_keyboard, wallet_keyboard
from bot.states.payment import PaymentStates
from database import settings_repo
from database.models import TransactionKind, User
from database.repositories import gift_repository, wallet_repository
from database.repositories.wallet_repository import DuplicateTransaction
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
        # The receipt is forwarded to the administrators as media below and
        # is deliberately NOT stored on the request row.
        request = await wallet_service.create_topup(session, db_user.id, amount)
    except WalletError as exc:
        await message.answer(f"❌ {exc}")
        return

    await state.clear()
    await message.answer(
        f"✅ درخواست شارژ ثبت شد.\nمبلغ: <b>{format_toman(amount)} تومان</b>\n"
        f"شناسه: <code>{request.id}</code>\n\nپس از تأیید ادمین موجودی اضافه می‌شود.",
        reply_markup=wallet_keyboard(has_unpaid=await _has_unpaid_order(session, db_user.id)),
    )

    from bot.handlers.payment import _notify_admins_media
    from bot.keyboards.admin import topup_detail_keyboard

    await _notify_admins_media(
        file_id,
        as_photo=message.photo is not None,
        caption=(
            f"💸 <b>درخواست شارژ جدید</b>\n"
            f"کاربر: <code>{db_user.telegram_id}</code>\n"
            f"مبلغ: <b>{format_toman(amount)} تومان</b>\n"
            f"شناسه: <code>{request.id}</code>"
        ),
        keyboard=topup_detail_keyboard(request.id),
    )


@router.message(PaymentStates.awaiting_topup_receipt, F.text)
async def on_topup_receipt_text(message: Message):
    await message.answer("❌ لطفاً رسید را به‌صورت عکس یا فایل ارسال کنید.")


# --------------------------------------------------------------------------- #
# Telegram Stars (XTR) top-up
# --------------------------------------------------------------------------- #
@router.callback_query(F.data == "wal:stars")
async def cb_stars(callback: CallbackQuery, session: AsyncSession, state: FSMContext):
    await answer(callback)
    await state.clear()
    rate = await settings_repo.get_stars_rate(session)
    await callback.message.edit_text(
        "⭐️ <b>شارژ با استارز تلگرام</b>\n\n"
        f"نرخ هر استار: <b>{format_toman(rate)} تومان</b>\n\n"
        "مبلغ موردنظر را انتخاب کنید؛ پرداخت مستقیماً با استارز تلگرام انجام می‌شود.",
        reply_markup=stars_keyboard(rate),
    )


@router.callback_query(F.data.startswith("stars:buy:"))
async def cb_stars_buy(callback: CallbackQuery, bot: Bot, session: AsyncSession):
    try:
        stars = int(callback.data.split(":")[2])
    except (IndexError, ValueError):
        await callback.answer("درخواست نامعتبر است.", show_alert=True)
        return
    if stars <= 0:
        await callback.answer("درخواست نامعتبر است.", show_alert=True)
        return

    rate = await settings_repo.get_stars_rate(session)
    toman = stars * rate
    await answer(callback)
    await bot.send_invoice(
        chat_id=callback.from_user.id,
        title="شارژ کیف پول",
        description=f"شارژ کیف پول به مبلغ {format_toman(toman)} تومان",
        payload=f"stars_wallet:{toman}",
        currency="XTR",
        prices=[LabeledPrice(label="شارژ کیف پول", amount=stars)],
    )


@router.pre_checkout_query()
async def on_pre_checkout(query: PreCheckoutQuery):
    # Every invoice this bot issues is generated locally, so it is always valid.
    await query.answer(ok=True)


@router.message(F.successful_payment)
async def on_successful_payment(message: Message, session: AsyncSession, db_user: User):
    payment = message.successful_payment
    payload = payment.invoice_payload or ""
    if not payload.startswith("stars_wallet:"):
        return
    try:
        toman = int(payload.split(":", 1)[1])
    except ValueError:
        toman = 0
    if toman <= 0:
        await message.answer("❌ مبلغ پرداخت نامعتبر است؛ لطفاً دوباره تلاش کنید.")
        return

    try:
        await wallet_repository.credit(
            session,
            user_id=db_user.id,
            amount_toman=toman,
            kind=TransactionKind.TOPUP,
            note=f"شارژ با استارز (⭐️ {payment.total_amount})",
            # Unique per Telegram charge: a replay can never double-credit.
            reference=f"xtr:{payment.telegram_payment_charge_id}",
        )
    except DuplicateTransaction:
        pass  # already credited by an earlier delivery of this update

    balance = await wallet_service.balance(session, db_user.id)
    await message.answer(
        f"✅ پرداخت با استارز انجام شد.\n"
        f"مبلغ: <b>{format_toman(toman)} تومان</b>\n"
        f"موجودی جدید: <b>{format_toman(balance)} تومان</b>",
        reply_markup=wallet_keyboard(),
    )


# --------------------------------------------------------------------------- #
# gift codes (🎁 کد هدیه)
# --------------------------------------------------------------------------- #
@router.callback_query(F.data == "wal:gift")
async def cb_gift(callback: CallbackQuery, state: FSMContext):
    await answer(callback)
    await state.set_state(PaymentStates.awaiting_gift_code)
    await callback.message.answer(
        "🎁 کد هدیه را بفرستید:",
        reply_markup=gift_keyboard(),
    )


@router.message(PaymentStates.awaiting_gift_code, F.text)
async def on_gift_code(
    message: Message, state: FSMContext, session: AsyncSession, db_user: User
):
    code = (message.text or "").strip()
    await state.clear()
    if not code or code.startswith("/"):
        await message.answer("❌ کد نامعتبر است.")
        return

    row = await gift_repository.redeem(session, code=code, telegram_id=db_user.telegram_id)
    if row is None:
        await message.answer("❌ کد هدیه معتبر نیست یا قبلاً استفاده شده است.")
        return

    try:
        await wallet_repository.credit(
            session,
            user_id=db_user.id,
            amount_toman=row.amount_toman,
            kind=TransactionKind.GIFT,
            note=f"کد هدیه {row.code}",
            reference=f"gift:{row.id}",
        )
    except DuplicateTransaction:
        pass  # the ledger already holds this code's credit

    balance = await wallet_service.balance(session, db_user.id)
    await message.answer(
        f"🎁 کد هدیه اعمال شد!\n"
        f"<b>{format_toman(row.amount_toman)} تومان</b> به کیف پول شما اضافه شد.\n"
        f"موجودی جدید: <b>{format_toman(balance)} تومان</b>",
        reply_markup=wallet_keyboard(),
    )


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
    "gift": "کد هدیه",
}


def _kind(kind: str) -> str:
    return _KIND_LABELS.get(kind, kind)


__all__ = ["router"]
