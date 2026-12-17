"""Purchase flow: type -> volume -> duration -> invoice -> payment."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.context import get_state
from bot.handlers.common import answer, money
from bot.keyboards import shop as shop_kb
from bot.states.purchase import PurchaseStates
from config import SERVICE_LABELS, settings
from database import settings_repo
from database.models import Order, OrderStatus, User
from database.repositories import wallet_repository
from panels.exceptions import PanelError
from services import pricing_service, purchase_service
from services.pricing_service import PricingError
from services.purchase_service import PurchaseError
from utils.helpers import esc
from utils.validators import format_toman

router = Router(name="shop")


# --------------------------------------------------------------------------- #
# entry
# --------------------------------------------------------------------------- #
@router.callback_query(F.data == "m:buy")
async def cb_buy_entry(callback: CallbackQuery, state: FSMContext, session: AsyncSession):
    await answer(callback)
    await state.clear()
    await state.set_state(PurchaseStates.choosing_type)
    app = get_state()
    await callback.message.edit_text(
        "🛍 <b>خرید سرویس</b>\n\nنوع سرویس مورد نظر را انتخاب کنید:",
        reply_markup=shop_kb.service_type_keyboard(
            tunnel_ok=app.panels.sales_enabled("tunnel"),
            direct_ok=app.panels.sales_enabled("direct"),
        ),
    )


@router.callback_query(PurchaseStates.choosing_type, F.data.startswith("buy:type:"))
async def cb_choose_type(callback: CallbackQuery, state: FSMContext, session: AsyncSession):
    service_type = callback.data.split(":")[2]
    await answer(callback)

    app = get_state()
    if service_type not in SERVICE_LABELS:
        await answer(callback, "نوع سرویس نامعتبر است.", alert=True)
        return
    if not app.panels.sales_enabled(service_type):
        await answer(
            callback,
            f"{SERVICE_LABELS[service_type]} موقتاً غیرفعال است؛ لطفاً بعداً تلاش کنید.",
            alert=True,
        )
        return

    await state.update_data(service_type=service_type)
    await state.set_state(PurchaseStates.choosing_volume)

    limits = await settings_repo.get_limits(session)
    text = (
        f"📦 <b>{SERVICE_LABELS[service_type]}</b>\n\n"
        f"حداقل {limits['min_volume_gb']} و حداکثر {limits['max_volume_gb']} گیگابایت\n\n"
        "حجم مورد نظر را انتخاب کنید:"
    )
    await callback.message.edit_text(text, reply_markup=shop_kb.volume_keyboard(limits["volumes"]))


# --------------------------------------------------------------------------- #
# volume
# --------------------------------------------------------------------------- #
@router.callback_query(PurchaseStates.choosing_volume, F.data.startswith("buy:vol:"))
async def cb_choose_volume(callback: CallbackQuery, state: FSMContext, session: AsyncSession):
    raw = callback.data.split(":")[2]
    limits = await settings_repo.get_limits(session)

    if raw == "custom":
        await answer(callback)
        await state.set_state(PurchaseStates.entering_custom_volume)
        await callback.message.edit_text(
            f"✍️ <b>حجم دلخواه</b>\n\nعددی بین {limits['min_volume_gb']} و {limits['max_volume_gb']} را به‌صورت متن ارسال کنید:",
            reply_markup=shop_kb.volume_keyboard(limits["volumes"]),
        )
        return

    try:
        volume = await pricing_service.validate_volume(session, "", int(raw))
    except PricingError as exc:
        await answer(callback, str(exc), alert=True)
        return

    await answer(callback)
    await state.update_data(volume_gb=volume)
    await state.set_state(PurchaseStates.choosing_duration)
    await _show_durations(callback, state, session)


@router.message(PurchaseStates.entering_custom_volume, F.text)
async def on_custom_volume(message: Message, state: FSMContext, session: AsyncSession):
    limits = await settings_repo.get_limits(session)
    try:
        volume = await pricing_service.validate_volume(session, "", int(message.text.strip()))
    except (PricingError, ValueError, AttributeError):
        await message.answer(
            f"❌ مقدار نامعتبر است. عددی بین {limits['min_volume_gb']} و {limits['max_volume_gb']} بفرستید."
        )
        return

    await state.update_data(volume_gb=volume)
    await state.set_state(PurchaseStates.choosing_duration)
    await message.answer("⏳ مدت اعتبار را انتخاب کنید:", reply_markup=_duration_markup(session, limits))


def _duration_markup(session, limits):
    return shop_kb.duration_keyboard(limits["durations"])


async def _show_durations(callback: CallbackQuery, state: FSMContext, session: AsyncSession):
    limits = await settings_repo.get_limits(session)
    await callback.message.edit_text(
        "⏳ <b>مدت اعتبار</b>\n\nمدت مورد نظر را انتخاب کنید:",
        reply_markup=shop_kb.duration_keyboard(limits["durations"]),
    )


# --------------------------------------------------------------------------- #
# duration -> invoice
# --------------------------------------------------------------------------- #
@router.callback_query(PurchaseStates.choosing_duration, F.data.startswith("buy:dur:"))
async def cb_choose_duration(callback: CallbackQuery, state: FSMContext, session: AsyncSession, db_user: User):
    raw = callback.data.split(":")[2]
    try:
        duration = await pricing_service.validate_duration(session, int(raw))
    except PricingError as exc:
        await answer(callback, str(exc), alert=True)
        return

    await answer(callback)
    data = await state.get_data()
    service_type = data.get("service_type")
    volume = data.get("volume_gb")
    if not service_type or not volume:
        await state.clear()
        await callback.message.edit_text("❌ اطلاعات سفارش منقضی شده است. دوباره شروع کنید.")
        return

    quote = await pricing_service.quote(
        session,
        service_type=service_type,
        volume_gb=int(volume),
        duration_days=duration,
        user_id=db_user.id,
    )
    await state.update_data(duration_days=duration, discount_code=quote.discount_code)
    await state.set_state(PurchaseStates.confirming)

    from bot.keyboards.account import confirm_purchase_keyboard

    await callback.message.edit_text(
        "🧾 <b>فاکتور سفارش</b>\n\n" + _quote_text(quote),
        reply_markup=confirm_purchase_keyboard(),
    )


def _quote_text(quote) -> str:
    lines = [
        f"نوع سرویس: <b>{SERVICE_LABELS[quote.service_type]}</b>",
        f"حجم: <b>{quote.volume_gb} GB</b>",
        f"مدت اعتبار: <b>{quote.duration_days} روز</b>",
        f"قیمت هر گیگ: <b>{format_toman(quote.price_per_gb_toman)} تومان</b>",
        f"جمع: <b>{format_toman(quote.subtotal_toman)} تومان</b>",
    ]
    if quote.discount_toman:
        lines.append(f"تخفیف: <b>{format_toman(quote.discount_toman)} تومان</b>")
    lines.append(f"مبلغ نهایی: <b>{format_toman(quote.total_toman)} تومان</b>")
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# discount (before order creation)
# --------------------------------------------------------------------------- #
@router.callback_query(PurchaseStates.confirming, F.data == "buy:discount")
async def cb_ask_discount(callback: CallbackQuery, state: FSMContext):
    await answer(callback)
    await state.set_state(PurchaseStates.entering_discount)
    await callback.message.edit_text(
        "🎫 <b>کد تخفیف</b>\n\nکد را به‌صورت متن ارسال کنید:",
        reply_markup=shop_kb.discount_keyboard(),
    )


@router.message(PurchaseStates.entering_discount, F.text)
async def on_discount_code(message: Message, state: FSMContext, session: AsyncSession, db_user: User):
    code = message.text.strip()
    data = await state.get_data()
    try:
        quote = await pricing_service.quote(
            session,
            service_type=data["service_type"],
            volume_gb=int(data["volume_gb"]),
            duration_days=int(data["duration_days"]),
            discount_code=code,
            user_id=db_user.id,
        )
    except PricingError as exc:
        await message.answer(f"❌ {exc}")
        return

    await state.update_data(discount_code=code)
    await state.set_state(PurchaseStates.confirming)
    from bot.keyboards.account import confirm_purchase_keyboard

    await message.answer(
        "🧾 <b>فاکتور سفارش (به‌روزرسانی شد)</b>\n\n" + _quote_text(quote),
        reply_markup=confirm_purchase_keyboard(),
    )


# --------------------------------------------------------------------------- #
# finalise -> payment
# --------------------------------------------------------------------------- #
@router.callback_query(PurchaseStates.confirming, F.data == "buy:final")
async def cb_finalise(callback: CallbackQuery, state: FSMContext, session: AsyncSession, db_user: User):
    await answer(callback)
    data = await state.get_data()
    try:
        order, quote = await purchase_service.start_order(
            session,
            user_id=db_user.id,
            service_type=data["service_type"],
            volume_gb=int(data["volume_gb"]),
            duration_days=int(data["duration_days"]),
            discount_code=data.get("discount_code"),
        )
    except PricingError as exc:
        await callback.message.edit_text(f"❌ {exc}")
        await state.clear()
        return
    except Exception:  # noqa: BLE001 - never leak internals
        await callback.message.edit_text("❌ ساخت سفارش با خطا مواجه شد. دوباره تلاش کنید.")
        await state.clear()
        return

    await state.set_state(PurchaseStates.payment)
    await state.update_data(order_uuid=order.order_uuid)
    await _show_payment(callback.message, order, session, db_user)


@router.callback_query(PurchaseStates.payment, F.data == "pay:back")
async def cb_payment_back(callback: CallbackQuery, state: FSMContext, session: AsyncSession, db_user: User):
    await answer(callback)
    data = await state.get_data()
    order = await _get_order(session, db_user.id, data.get("order_uuid"))
    if order is None:
        await state.clear()
        await callback.message.edit_text("❌ سفارش پیدا نشد.")
        return
    await _show_payment(callback.message, order, session, db_user)


async def _get_order(session: AsyncSession, user_id: int, order_uuid: str | None) -> Order | None:
    if not order_uuid:
        return None
    result = await session.execute(
        select(Order).where(Order.order_uuid == order_uuid, Order.user_id == user_id)
    )
    return result.scalar_one_or_none()


async def _show_payment(message: Message, order: Order, session: AsyncSession, db_user: User):
    balance = await wallet_repository.get_balance(session, db_user.id)
    can_pay_wallet = balance >= order.total_toman and order.total_toman > 0
    note = ""
    if not can_pay_wallet:
        note = f"\n\nℹ️ موجودی کیف پول: {format_toman(balance)} تومان"
    await message.edit_text(
        "🧾 <b>فاکتور سفارش</b>\n\n"
        + purchase_service.describe_quote(order)
        + "\n\nیک روش پرداخت را انتخاب کنید:"
        + note,
        reply_markup=shop_kb.invoice_keyboard(can_pay_wallet=can_pay_wallet),
    )


# --------------------------------------------------------------------------- #
# back / cancel
# --------------------------------------------------------------------------- #
@router.callback_query(F.data == "buy:back")
async def cb_buy_back(callback: CallbackQuery, state: FSMContext, session: AsyncSession, db_user: User):
    await answer(callback)
    current = await state.get_state()
    data = await state.get_data()

    if current == PurchaseStates.payment.state and data.get("order_uuid"):
        # Never lose a paid order: cancelling is only possible before payment.
        order = await _get_order(session, db_user.id, data["order_uuid"])
        if order is not None and order.status in (OrderStatus.PAID, OrderStatus.COMPLETED):
            await callback.message.edit_text("✅ این سفارش قبلاً پرداخت شده است.")
            await state.clear()
            return

    if current in (PurchaseStates.confirming.state, PurchaseStates.payment.state):
        await state.set_state(PurchaseStates.choosing_duration)
        await _show_durations(callback, state, session)
        return
    if current == PurchaseStates.choosing_duration.state:
        await state.set_state(PurchaseStates.choosing_volume)
        limits = await settings_repo.get_limits(session)
        await callback.message.edit_text(
            "📦 حجم مورد نظر را انتخاب کنید:",
            reply_markup=shop_kb.volume_keyboard(limits["volumes"]),
        )
        return
    if current in (PurchaseStates.choosing_volume.state, PurchaseStates.entering_custom_volume.state):
        await state.set_state(PurchaseStates.choosing_type)
        app = get_state()
        await callback.message.edit_text(
            "🛍 نوع سرویس مورد نظر را انتخاب کنید:",
            reply_markup=shop_kb.service_type_keyboard(
                tunnel_ok=app.panels.sales_enabled("tunnel"),
                direct_ok=app.panels.sales_enabled("direct"),
            ),
        )
        return

    await state.clear()
    from bot.handlers.start import welcome_text
    from bot.keyboards.main import main_menu

    await callback.message.edit_text(
        await welcome_text(session, db_user),
        reply_markup=main_menu(is_admin=callback.from_user.id in set(settings.admin_ids)),
    )


__all__ = ["router"]
