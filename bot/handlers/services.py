"""Services list, service detail, config / QR / usage and the renewal flow."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from bot.context import get_state
from bot.handlers.common import answer
from bot.keyboards import shop as shop_kb
from bot.keyboards.account import service_detail_keyboard, service_list_keyboard
from bot.states.purchase import PurchaseStates, RenewStates
from database import settings_repo
from database.models import Service, ServiceStatus, User
from services import pricing_service, subscription_service
from services.pricing_service import PricingError
from utils.helpers import esc, service_label
from utils.qr import build_qr_file
from utils.validators import format_toman

router = Router(name="services")


def _panel_origin(service: Service) -> tuple[str | None, bool]:
    """Panel domain used to turn the panel's ``/sub/...`` into a full link."""
    try:
        app = get_state()
        panels = getattr(app, "panels", None)
    except Exception:  # noqa: BLE001 - app state is optional (tests, early boot)
        return None, True
    return subscription_service.panel_origin(panels, service)


# --------------------------------------------------------------------------- #
# lists
# --------------------------------------------------------------------------- #
@router.callback_query(F.data == "m:services")
async def cb_services(callback: CallbackQuery, state: FSMContext, db_user: User, session: AsyncSession):
    await answer(callback)
    await state.clear()
    services = await subscription_service.list_services(session, db_user.id)
    if not services:
        await callback.message.edit_text(
            "📦 <b>سرویس‌های من</b>\n\nهنوز سرویسی خریداری نکرده‌اید.",
            reply_markup=_back_to_menu(),
        )
        return
    await callback.message.edit_text(
        f"📦 <b>سرویس‌های من</b>\n\n{len(services)} سرویس ثبت شده است:",
        reply_markup=service_list_keyboard([s.id for s in services]),
    )


@router.callback_query(F.data == "m:usage")
async def cb_usage_list(callback: CallbackQuery, state: FSMContext, db_user: User, session: AsyncSession):
    await answer(callback)
    await state.clear()
    services = await subscription_service.list_services(session, db_user.id, include_inactive=False)
    if not services:
        await callback.message.edit_text("📊 <b>وضعیت مصرف</b>\n\nسرویس فعالی ندارید.", reply_markup=_back_to_menu())
        return
    await callback.message.edit_text(
        "📊 <b>وضعیت مصرف</b>\n\nیک سرویس را برای مشاهده مصرف انتخاب کنید:",
        reply_markup=service_list_keyboard([s.id for s in services]),
    )


@router.callback_query(F.data == "m:renew")
async def cb_renew_list(callback: CallbackQuery, state: FSMContext, db_user: User, session: AsyncSession):
    await answer(callback)
    await state.clear()
    services = await subscription_service.list_services(session, db_user.id, include_inactive=False)
    if not services:
        await callback.message.edit_text("🔄 <b>تمدید سرویس</b>\n\nسرویس فعالی ندارید.", reply_markup=_back_to_menu())
        return
    await state.set_state(RenewStates.choosing_service)
    await callback.message.edit_text(
        "🔄 <b>تمدید سرویس</b>\n\nسرویسی که می‌خواهید تمدید کنید را انتخاب کنید:",
        reply_markup=_renew_service_keyboard([s.id for s in services]),
    )


def _renew_service_keyboard(ids: list[int]):
    from aiogram.utils.keyboard import InlineKeyboardBuilder

    builder = InlineKeyboardBuilder()
    for sid in ids:
        builder.button(text=f"🧩 سرویس #{sid}", callback_data=f"ren:{sid}")
    builder.button(text="↩️ بازگشت", callback_data="m:back")
    builder.adjust(1)
    return builder.as_markup()


def _back_to_menu():
    from bot.keyboards.main import back_button

    return back_button()


# --------------------------------------------------------------------------- #
# detail
# --------------------------------------------------------------------------- #
@router.callback_query(F.data.regexp(r"^svc:\d+$"))
async def cb_service_detail(callback: CallbackQuery, db_user: User, session: AsyncSession):
    service_id = int(callback.data.split(":")[1])
    await answer(callback)
    service = await subscription_service.get_service(session, db_user.id, service_id)
    if service is None:
        await callback.answer("سرویس پیدا نشد.", show_alert=True)
        return
    await callback.message.edit_text(
        f"🧩 <b>سرویس #{service.id}</b>\n\n" + subscription_service.describe(service, live=False),
        reply_markup=service_detail_keyboard(service.id),
    )


@router.callback_query(F.data.startswith("svc:cfg:"))
async def cb_service_config(callback: CallbackQuery, db_user: User, session: AsyncSession):
    service_id = int(callback.data.split(":")[2])
    await answer(callback)
    service = await subscription_service.get_service(session, db_user.id, service_id)
    if service is None:
        await callback.answer("سرویس پیدا نشد.", show_alert=True)
        return

    base, _verify = _panel_origin(service)
    url = subscription_service.subscription_url(service, base)
    if not url:
        await callback.message.answer(
            "⚠️ لینک اشتراک در دسترس نیست. لطفاً از پشتیبانی کمک بگیرید.",
            reply_markup=service_detail_keyboard(service.id),
        )
        return

    await callback.message.answer(
        f"📥 <b>لینک اشتراک سرویس #{service.id}</b>\n\n<code>{esc(url)}</code>\n\n"
        "این لینک را در کلاینت خود وارد کنید.",
        reply_markup=service_detail_keyboard(service.id),
    )


@router.callback_query(F.data.startswith("svc:raw:"))
async def cb_service_raw_configs(callback: CallbackQuery, db_user: User, session: AsyncSession):
    """دریافت کانفیگ‌های خام (vless://...) به‌صورت فایل متنی."""
    service_id = int(callback.data.split(":")[2])
    await answer(callback, "در حال دریافت کانفیگ‌ها ...")
    service = await subscription_service.get_service(session, db_user.id, service_id)
    if service is None:
        await callback.answer("سرویس پیدا نشد.", show_alert=True)
        return

    base, verify = _panel_origin(service)
    url = subscription_service.subscription_url(service, base)
    token = subscription_service.subscription_token(url)
    text = await subscription_service.fetch_raw_configs(base, token, verify=verify)

    if not text:
        await callback.message.answer(
            "⚠️ دریافت کانفیگ‌های خام ممکن نشد. از «📥 دریافت ساب» استفاده کنید.",
            reply_markup=service_detail_keyboard(service.id),
        )
        return

    from aiogram.types import BufferedInputFile

    await callback.message.answer_document(
        BufferedInputFile(text.encode("utf-8"), filename=f"configs_{service.id}.txt"),
        caption=f"📄 <b>کانفیگ‌های خام سرویس #{service.id}</b>",
        reply_markup=service_detail_keyboard(service.id),
    )


@router.callback_query(F.data.startswith("svc:qr:"))
async def cb_service_qr(callback: CallbackQuery, db_user: User, session: AsyncSession):
    service_id = int(callback.data.split(":")[2])
    await answer(callback)
    service = await subscription_service.get_service(session, db_user.id, service_id)
    if service is None:
        await callback.answer("سرویس پیدا نشد.", show_alert=True)
        return
    base, _verify = _panel_origin(service)
    url = subscription_service.subscription_url(service, base)
    if not url:
        await callback.message.answer("⚠️ لینک اشتراک در دسترس نیست.")
        return
    await callback.message.answer_photo(
        build_qr_file(url, filename=f"qr_{service.id}.png"),
        caption=f"🔳 QR سرویس #{service.id}",
        reply_markup=service_detail_keyboard(service.id),
    )


@router.callback_query(F.data.startswith("svc:usage:"))
async def cb_service_usage(callback: CallbackQuery, db_user: User, session: AsyncSession):
    service_id = int(callback.data.split(":")[2])
    await answer(callback, "در حال دریافت مصرف ...")
    service = await subscription_service.get_service(session, db_user.id, service_id)
    if service is None:
        await callback.answer("سرویس پیدا نشد.", show_alert=True)
        return

    app = get_state()
    service, live = await subscription_service.sync_usage(session, app.panels, service)
    text = f"📊 <b>مصرف سرویس #{service.id}</b>\n\n" + subscription_service.describe(service, live=live)
    if not live:
        text += "\n\n⚠️ اتصال به پنل برقرار نشد؛ اعداد نمایش‌داده‌شده مربوط به آخرین به‌روزرسانی است."
    await callback.message.edit_text(text, reply_markup=service_detail_keyboard(service.id))


# --------------------------------------------------------------------------- #
# renewal
# --------------------------------------------------------------------------- #
@router.callback_query(F.data.regexp(r"^ren:\d+$"))
async def cb_renew_pick(callback: CallbackQuery, state: FSMContext, db_user: User, session: AsyncSession):
    # No state filter on purpose: «🔄 تمدید» on the service detail screen is
    # pressed without any FSM state, and this handler sets the next state
    # itself. Requiring ``choosing_service`` here made the button a no-op.
    parts = callback.data.split(":")
    if len(parts) != 2:
        await answer(callback, "نامعتبر است.", alert=True)
        return
    service_id = int(parts[1])
    await answer(callback)
    service = await subscription_service.get_service(session, db_user.id, service_id)
    if service is None:
        await callback.answer("سرویس پیدا نشد.", show_alert=True)
        return

    await state.update_data(service_id=service.id, service_type=service.panel)
    await state.set_state(RenewStates.choosing_action)

    price_per_day = await settings_repo.get_price_per_day(session, service.panel)
    from aiogram.utils.keyboard import InlineKeyboardBuilder

    builder = InlineKeyboardBuilder()
    builder.button(text="➕ افزایش حجم", callback_data=f"ren:vol:{service.id}")
    if price_per_day > 0:
        builder.button(text="⏳ تمدید زمان", callback_data=f"ren:days:{service.id}")
    builder.button(text="↩️ بازگشت", callback_data="m:renew")
    builder.adjust(1)

    from utils.validators import format_bytes

    await callback.message.edit_text(
        f"🔄 <b>تمدید سرویس #{service.id}</b>\n\n"
        f"نوع: {service_label(service.panel)}\n"
        f"حجم خریداری‌شده: {format_bytes(service.initial_volume_bytes)}\n\n"
        "یک گزینه را انتخاب کنید:",
        reply_markup=builder.as_markup(),
    )


@router.callback_query(RenewStates.choosing_action, F.data.startswith("ren:vol:"))
async def cb_renew_volume(callback: CallbackQuery, state: FSMContext, session: AsyncSession):
    await answer(callback)
    limits = await settings_repo.get_limits(session)
    await callback.message.edit_text(
        "➕ <b>افزایش حجم</b>\n\nمقدار افزایش را انتخاب کنید:",
        reply_markup=_amount_keyboard("renv", limits["volumes"]),
    )


@router.callback_query(RenewStates.choosing_action, F.data.startswith("ren:days:"))
async def cb_renew_days(callback: CallbackQuery, state: FSMContext, session: AsyncSession):
    await answer(callback)
    limits = await settings_repo.get_limits(session)
    await callback.message.edit_text(
        "⏳ <b>تمدید زمان</b>\n\nمدت افزایش را انتخاب کنید:",
        reply_markup=_amount_keyboard("rend", limits["durations"]),
    )


def _amount_keyboard(prefix: str, values: tuple[int, ...]):
    from aiogram.utils.keyboard import InlineKeyboardBuilder

    builder = InlineKeyboardBuilder()
    for value in values:
        builder.button(text=f"{value}", callback_data=f"{prefix}:{value}")
    builder.button(text="↩️ بازگشت", callback_data="m:renew")
    builder.adjust(3)
    return builder.as_markup()


@router.callback_query(RenewStates.choosing_action, F.data.startswith("renv:"))
async def cb_renew_volume_amount(callback: CallbackQuery, state: FSMContext, db_user: User, session: AsyncSession):
    amount = int(callback.data.split(":")[1])
    await answer(callback)
    data = await state.get_data()
    await state.update_data(extra_gb=amount, extra_days=0)
    await _show_renew_quote(callback, state, session, db_user, extra_gb=amount, extra_days=0)


@router.callback_query(RenewStates.choosing_action, F.data.startswith("rend:"))
async def cb_renew_days_amount(callback: CallbackQuery, state: FSMContext, db_user: User, session: AsyncSession):
    amount = int(callback.data.split(":")[1])
    await answer(callback)
    await state.update_data(extra_gb=0, extra_days=amount)
    await _show_renew_quote(callback, state, session, db_user, extra_gb=0, extra_days=amount)


async def _show_renew_quote(
    callback: CallbackQuery,
    state: FSMContext,
    session: AsyncSession,
    db_user: User,
    *,
    extra_gb: int,
    extra_days: int,
):
    data = await state.get_data()
    service_type = data.get("service_type") or "tunnel"
    try:
        quote = await pricing_service.renewal_quote(
            session,
            service_type=service_type,
            extra_gb=extra_gb,
            extra_days=extra_days,
            user_id=db_user.id,
        )
    except PricingError as exc:
        await callback.message.edit_text(f"❌ {exc}", reply_markup=_back_to_menu())
        await state.clear()
        return

    await state.set_state(RenewStates.confirming)
    await state.update_data(quote=quote.as_dict())
    from aiogram.utils.keyboard import InlineKeyboardBuilder

    builder = InlineKeyboardBuilder()
    builder.button(text="✅ تأیید و پرداخت", callback_data="ren:final")
    builder.button(text="↩️ بازگشت", callback_data="m:renew")
    builder.adjust(1)

    lines = [
        "🧾 <b>فاکتور تمدید</b>",
        "",
        f"نوع: <b>{service_label(service_type)}</b>",
        f"افزایش حجم: <b>{extra_gb} GB</b>",
        f"افزایش مدت: <b>{extra_days} روز</b>",
        f"جمع: <b>{format_toman(quote.subtotal_toman)} تومان</b>",
    ]
    if quote.discount_toman:
        lines.append(f"تخفیف: <b>{format_toman(quote.discount_toman)} تومان</b>")
    lines.append(f"مبلغ نهایی: <b>{format_toman(quote.total_toman)} تومان</b>")
    await callback.message.edit_text("\n".join(lines), reply_markup=builder.as_markup())


@router.callback_query(RenewStates.confirming, F.data == "ren:final")
async def cb_renew_final(callback: CallbackQuery, state: FSMContext, session: AsyncSession, db_user: User):
    await answer(callback)
    data = await state.get_data()
    try:
        order, _ = await _create_renewal_order(session, db_user, data)
    except PricingError as exc:
        await callback.message.edit_text(f"❌ {exc}", reply_markup=_back_to_menu())
        await state.clear()
        return

    await state.set_state(PurchaseStates.payment)
    await state.update_data(order_uuid=order.order_uuid, service_type=data.get("service_type"))
    from bot.handlers.shop import _show_payment

    await _show_payment(callback.message, order, session, db_user)


async def _create_renewal_order(session: AsyncSession, db_user: User, data: dict):
    from services.purchase_service import start_renewal_order

    return await start_renewal_order(
        session,
        user_id=db_user.id,
        service_id=int(data["service_id"]),
        service_type=data["service_type"],
        extra_gb=int(data.get("extra_gb") or 0),
        extra_days=int(data.get("extra_days") or 0),
    )


__all__ = ["router"]
