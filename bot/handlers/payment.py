"""Payment actions: wallet, manual receipt and order status checks."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.context import get_state
from bot.handlers.common import answer
from bot.keyboards import admin as admin_kb
from bot.keyboards import shop as shop_kb
from bot.keyboards.account import service_detail_keyboard
from bot.states.payment import PaymentStates
from bot.states.purchase import PurchaseStates
from config import SERVICE_LABELS, settings
from database import settings_repo
from database.models import Order, OrderStatus, Payment, PaymentStatus, User
from database.repositories import order_repository
from payments.payment_manager import PaymentError
from services import provisioning_service, purchase_service
from services.purchase_service import PurchaseError
from utils.helpers import esc
from utils.validators import format_toman

router = Router(name="payment")


async def _find_order(session: AsyncSession, user_id: int, order_uuid: str) -> Order | None:
    result = await session.execute(
        select(Order).where(Order.order_uuid == order_uuid, Order.user_id == user_id)
    )
    return result.scalar_one_or_none()


async def _notify_admins(text: str, keyboard=None) -> None:
    """Best effort admin notification; failures never break the user flow."""
    from aiogram.exceptions import TelegramAPIError

    bot = _bot_ref.get("bot")
    if bot is None:
        return
    for admin_id in settings.admin_ids:
        try:
            await bot.send_message(admin_id, text, reply_markup=keyboard)
        except TelegramAPIError:
            continue


async def _notify_admins_media(
    file_id: str, *, as_photo: bool, caption: str, keyboard=None
) -> None:
    """Deliver the actual receipt image/document to every admin.

    The old code sent a plain text line (``رسید: photo``) and threw the image
    away, so the administrator never saw what was paid. The image is sent as
    media with the details as caption and is deliberately **not** stored on
    the payment row.
    """
    from aiogram.exceptions import TelegramAPIError

    bot = _bot_ref.get("bot")
    if bot is None:
        return
    for admin_id in settings.admin_ids:
        try:
            if as_photo:
                await bot.send_photo(
                    admin_id, file_id, caption=caption, reply_markup=keyboard
                )
            else:
                await bot.send_document(
                    admin_id, file_id, caption=caption, reply_markup=keyboard
                )
        except (TelegramAPIError, AttributeError, TypeError):
            # A bot object without send_photo (older test doubles) still gets
            # the text so the admin is never left uninformed.
            try:
                await bot.send_message(admin_id, caption, reply_markup=keyboard)
            except Exception:  # noqa: BLE001 - best effort only
                continue


async def notify_user(telegram_id: int, text: str, keyboard=None) -> None:
    """Best effort direct message to a user (delivery after approval)."""
    from aiogram.exceptions import TelegramAPIError

    bot = _bot_ref.get("bot")
    if bot is None:
        return
    try:
        await bot.send_message(telegram_id, text, reply_markup=keyboard)
    except TelegramAPIError:
        return


_bot_ref: dict = {}


def set_bot_ref(bot) -> None:
    _bot_ref["bot"] = bot


# --------------------------------------------------------------------------- #
@router.callback_query(PurchaseStates.payment, F.data == "pay:wallet")
async def cb_pay_wallet(callback: CallbackQuery, state: FSMContext, session: AsyncSession, db_user: User):
    await answer(callback)
    data = await state.get_data()
    order = await _find_order(session, db_user.id, data.get("order_uuid") or "")
    if order is None:
        await state.clear()
        await callback.message.edit_text("❌ سفارش پیدا نشد.")
        return
    if order.status == OrderStatus.PAID:
        await callback.answer("این سفارش قبلاً پرداخت شده است.", show_alert=True)
        return

    try:
        order = await purchase_service.pay_from_wallet(session, order)
    except PurchaseError as exc:
        await callback.answer(str(exc), show_alert=True)
        return

    await _provision_and_show(callback, state, session, order, db_user)


@router.callback_query(PurchaseStates.payment, F.data == "pay:manual")
async def cb_pay_manual(callback: CallbackQuery, state: FSMContext, session: AsyncSession, db_user: User):
    from bot.keyboards.main import back_button

    await answer(callback)
    data = await state.get_data()
    order = await _find_order(session, db_user.id, data.get("order_uuid") or "")
    if order is None:
        await state.clear()
        await callback.message.edit_text("❌ سفارش پیدا نشد.")
        return

    app = get_state()
    payment = await purchase_service.request_manual_payment(session, order, app.payments)
    await session.commit()

    await _notify_admins(
        f"🧾 <b>رسید جدید</b>\n"
        f"سفارش: <code>{order.order_uuid}</code>\n"
        f"کاربر: <code>{db_user.telegram_id}</code>\n"
        f"مبلغ: <b>{format_toman(order.total_toman)} تومان</b>\n"
        f"نوع: {SERVICE_LABELS.get(order.service_type, order.service_type)}\n"
        f"شناسه پرداخت: <code>{payment.id}</code>"
    )

    card = await settings_repo.card_lines(session)
    card_block = "\n".join(card)

    await callback.message.edit_text(
        "🧾 <b>پرداخت دستی</b>\n\n"
        f"مبلغ قابل پرداخت: <b>{format_toman(order.total_toman)} تومان</b>\n"
        f"شناسه سفارش: <code>{order.order_uuid}</code>\n\n"
        "دقیقاً همین مبلغ را به کارت زیر واریز کنید:\n"
        f"{card_block}\n\n"
        "۱. رسید (عکس یا فایل) را ارسال کنید.\n"
        "۲. پس از تأیید ادمین، سرویس به‌صورت خودکار ساخته می‌شود.\n\n"
        "⚠️ تا زمان تأیید ادمین، سفارش پرداخت‌شده محسوب نمی‌شود.",
        reply_markup=shop_kb.receipt_keyboard(order.order_uuid),
    )


@router.callback_query(F.data.startswith("pay:receipt:"))
async def cb_ask_receipt(callback: CallbackQuery, state: FSMContext, db_user: User):
    order_uuid = callback.data.split(":")[2]
    await answer(callback)
    await state.set_state(PaymentStates.awaiting_receipt)
    await state.update_data(order_uuid=order_uuid)
    await callback.message.answer(
        "📤 <b>ارسال رسید</b>\n\nعکس یا فایل رسید واریز را همین‌جا ارسال کنید.",
        reply_markup=shop_kb.receipt_keyboard(order_uuid),
    )


@router.message(PaymentStates.awaiting_receipt, F.photo | F.document)
async def on_receipt(message: Message, state: FSMContext, session: AsyncSession, db_user: User):
    from services.support_service import MAX_DOCUMENT_SIZE

    data = await state.get_data()
    order = await _find_order(session, db_user.id, data.get("order_uuid") or "")
    if order is None:
        await state.clear()
        await message.answer("❌ سفارش پیدا نشد.")
        return

    if message.document:
        if message.document.file_size and message.document.file_size > MAX_DOCUMENT_SIZE:
            await message.answer("❌ حجم فایل بیشتر از حد مجاز است.")
            return
        file_id = message.document.file_id
        media_type = "document"
    else:
        file_id = message.photo[-1].file_id
        media_type = "photo"

    app = get_state()
    payment = await app.payments.create_payment(session, order)
    # The receipt image is forwarded to the administrators as media and is
    # deliberately NOT persisted on the payment row.
    await session.commit()

    caption = (
        f"🧾 <b>رسید دریافت شد</b>\n"
        f"سفارش: <code>{order.order_uuid}</code> (<code>#{order.id}</code>)\n"
        f"کاربر: <code>{db_user.telegram_id}</code>\n"
        f"مبلغ: <b>{format_toman(order.total_toman)} تومان</b>\n"
        f"نوع: {media_type}"
    )
    await _notify_admins_media(
        file_id,
        as_photo=media_type == "photo",
        caption=caption,
        keyboard=admin_kb.order_detail_keyboard(
            order.id,
            can_approve=order.status
            in (OrderStatus.PENDING, OrderStatus.AWAITING_PAYMENT, OrderStatus.MANUAL_REVIEW),
            can_retry=False,
        ),
    )

    await state.clear()
    await message.answer(
        "✅ رسید شما ثبت شد و پس از تأیید ادمین، سرویس ساخته می‌شود.\n"
        f"شناسه سفارش: <code>{order.order_uuid}</code>",
        reply_markup=shop_kb.receipt_keyboard(order.order_uuid),
    )


@router.message(PaymentStates.awaiting_receipt, F.text)
async def on_receipt_text(message: Message):
    await message.answer("❌ لطفاً رسید را به‌صورت عکس یا فایل ارسال کنید.")


@router.callback_query(F.data == "pay:resume")
async def cb_resume_payment(callback: CallbackQuery, state: FSMContext, session: AsyncSession, db_user: User):
    """Pick up the newest order that was never paid.

    Menu buttons now clear the FSM (any button cancels the running flow), so
    without this an abandoned invoice would be unreachable and the customer
    would have to place the order again.
    """
    await answer(callback)
    result = await session.execute(
        select(Order)
        .where(
            Order.user_id == db_user.id,
            Order.status.in_((OrderStatus.PENDING, OrderStatus.AWAITING_PAYMENT)),
        )
        .order_by(Order.created_at.desc())
        .limit(1)
    )
    order = result.scalar_one_or_none()
    if order is None:
        await callback.answer("سفارش در انتظار پرداختی وجود ندارد.", show_alert=True)
        return

    await state.set_state(PurchaseStates.payment)
    await state.update_data(order_uuid=order.order_uuid)

    from bot.handlers.shop import _show_payment

    await _show_payment(callback.message, order, session, db_user)


@router.callback_query(PurchaseStates.payment, F.data == "pay:discount")
async def cb_enter_order_discount(callback: CallbackQuery, state: FSMContext):
    await answer(callback)
    await state.set_state(PaymentStates.entering_order_discount)
    await callback.message.answer(
        "🎫 <b>کد تخفیف</b>\n\nکد را به‌صورت متن ارسال کنید تا روی همین سفارش اعمال شود."
    )


@router.callback_query(PurchaseStates.entering_discount, F.data == "pay:enter_discount")
async def cb_enter_discount_hint(callback: CallbackQuery, state: FSMContext):
    """«✍️ وارد کردن کد» on the discount keyboard: re-prompt the user.

    The button used to have no handler at all, so pressing it left the
    callback hanging with the spinner running forever.
    """
    await answer(callback, "کد تخفیف را به‌صورت متن بفرستید.", alert=True)
    try:
        await callback.message.edit_text(
            "🎫 <b>کد تخفیف</b>\n\nکد را به‌صورت متن ارسال کنید:",
            reply_markup=shop_kb.discount_keyboard(),
        )
    except Exception:  # noqa: BLE001 - "message is not modified"
        pass


@router.message(PaymentStates.entering_order_discount, F.text)
async def on_order_discount(message: Message, state: FSMContext, session: AsyncSession, db_user: User):
    from database import settings_repo as _sr  # noqa: F401 - kept for symmetry
    from services import pricing_service as _pricing

    data = await state.get_data()
    order = await _find_order(session, db_user.id, data.get("order_uuid") or "")
    if order is None:
        await state.clear()
        await message.answer("❌ سفارش پیدا نشد.")
        return
    if order.status not in (OrderStatus.PENDING, OrderStatus.AWAITING_PAYMENT):
        await message.answer("❌ برای این سفارش امکان اعمال تخفیف وجود ندارد.")
        return

    code = message.text.strip()
    try:
        amount, discount = await _pricing.compute_discount(
            session,
            code=code,
            user_id=db_user.id,
            service_type=order.service_type,
            subtotal_toman=order.subtotal_toman,
            order_id=order.id,
            apply=True,
        )
    except PricingError as exc:
        await message.answer(f"❌ {exc}")
        return

    order.discount_toman = amount
    order.total_toman = max(0, order.subtotal_toman - amount)
    order.discount_code_id = discount.id if discount is not None else None
    await session.flush()

    balance = await wallet_repository.get_balance(session, db_user.id)
    can_pay_wallet = balance >= order.total_toman and order.total_toman > 0
    await state.set_state(PurchaseStates.payment)
    await message.answer(
        "🧾 <b>فاکتور سفارش (به‌روزرسانی شد)</b>\n\n"
        + purchase_service.describe_quote(order),
        reply_markup=shop_kb.invoice_keyboard(can_pay_wallet=can_pay_wallet),
    )


@router.callback_query(F.data.startswith("pay:status:"))
async def cb_payment_status(callback: CallbackQuery, state: FSMContext, session: AsyncSession, db_user: User):
    order_uuid = callback.data.split(":")[2]
    order = await _find_order(session, db_user.id, order_uuid)
    await answer(callback)
    if order is None:
        await callback.answer("سفارش پیدا نشد.", show_alert=True)
        return

    if order.status == OrderStatus.PAID:
        await _provision_and_show(callback, state, session, order, db_user)
        return

    if order.status == OrderStatus.COMPLETED:
        await callback.answer("سرویس قبلاً ساخته شده است.", show_alert=True)
        return

    await callback.answer(f"وضعیت: {order.status}", show_alert=True)
    await callback.message.edit_text(
        "⏳ <b>وضعیت سفارش</b>\n\n"
        f"شناسه: <code>{order.order_uuid}</code>\n"
        f"وضعیت: <b>{order.status}</b>\n"
        f"مبلغ: <b>{format_toman(order.total_toman)} تومان</b>",
        reply_markup=shop_kb.receipt_keyboard(order.order_uuid),
    )


@router.callback_query(F.data == "pay:cancel")
async def cb_pay_cancel(callback: CallbackQuery, state: FSMContext, session: AsyncSession, db_user: User):
    await answer(callback)
    data = await state.get_data()
    order = await _find_order(session, db_user.id, data.get("order_uuid") or "")
    if order is None:
        await state.clear()
        await callback.message.edit_text("❌ سفارش پیدا نشد.")
        return
    try:
        await purchase_service.cancel_order(session, order, reason="cancelled by user")
    except PurchaseError as exc:
        await callback.answer(str(exc), show_alert=True)
        return
    await state.clear()
    from bot.handlers.start import welcome_text
    from bot.keyboards.main import main_menu

    await callback.message.edit_text(
        await welcome_text(session, db_user),
        reply_markup=main_menu(is_admin=db_user.is_admin),
    )


# --------------------------------------------------------------------------- #
async def _provision_and_show(
    callback: CallbackQuery, state: FSMContext, session: AsyncSession, order: Order, db_user: User
) -> None:
    """Run provisioning for a paid order and show the real outcome."""
    app = get_state()

    async def notify(text: str) -> None:
        await _notify_admins(text)

    try:
        result = await provisioning_service.provision_order(
            session, order, app.panels, notify_admin=notify
        )
    except Exception:  # noqa: BLE001 - never expose internals to the user
        await callback.message.edit_text(
            "⚠️ پرداخت ثبت شد اما ساخت سرویس با خطای غیرمنتظره مواجه شد. "
            "وضعیت سفارش بررسی می‌شود و در صورت نیاز با شما تماس می‌گیریم.",
        )
        await state.clear()
        return

    await state.clear()

    if not result.ok:
        await callback.message.edit_text(
            f"⚠️ پرداخت شما ثبت شد اما ساخت سرویس انجام نشد.\n"
            f"وضعیت: <b>{order.status}</b>\n"
            f"شناسه: <code>{order.order_uuid}</code>\n\n"
            "مشکل به مدیر اطلاع داده شد و سرویس پس از بررسی تحویل داده می‌شود."
        )
        return

    if order.is_renewal:
        await callback.message.edit_text(
            "✅ <b>سرویس شما تمدید شد</b>\n\n"
            f"شناسه سفارش: <code>{order.order_uuid}</code>\n"
            f"حجم اضافه‌شده: <b>{order.volume_gb} GB</b>\n"
            f"مدت اضافه‌شده: <b>{order.renew_days} روز</b>",
            reply_markup=service_detail_keyboard(order.service_id or 0),
        )
        return

    from services.subscription_service import full_subscription_url

    # Prepend the panel domain: a bare ``/sub/...`` is useless in a client.
    url = None
    if result.service is not None:
        url = full_subscription_url(result.service, getattr(app, "panels", None))

    text = (
        "✅ <b>سرویس شما ساخته شد</b>\n\n"
        f"نوع: <b>{SERVICE_LABELS.get(order.service_type, order.service_type)}</b>\n"
        f"حجم: <b>{order.volume_gb} GB</b>\n"
        f"مدت: <b>{order.duration_days} روز</b>\n"
        f"شناسه سفارش: <code>{order.order_uuid}</code>"
    )
    if url:
        text += f"\n\n🔗 لینک اشتراک:\n<code>{esc(url)}</code>"
    else:
        text += "\n\n⚠️ لینک اشتراک در دسترس نیست؛ از دکمه «دریافت مجدد کانفیگ» استفاده کنید."

    keyboard = None
    if result.service is not None:
        keyboard = service_detail_keyboard(result.service.id)
    await callback.message.edit_text(text, reply_markup=keyboard)


__all__ = ["router", "set_bot_ref"]
