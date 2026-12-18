"""Admin panel: dashboard, orders, payments, pricing, tickets and diagnostics.

Access control is based exclusively on ``ADMIN_IDS`` (checked in the
middleware and re-checked in every handler).
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload
from sqlalchemy.ext.asyncio import AsyncSession

from bot.keyboards import admin as admin_kb
from bot.states.admin import AdminStates
from config import SERVICE_LABELS, settings
from database import settings_repo
from database.models import (
    AdminLog,
    DiscountCode,
    Order,
    OrderStatus,
    Service,
    ServiceStatus,
    TicketState,
    TopupRequest,
    User,
)
from database.repositories import user_repository, wallet_repository
from database.repositories import gift_repository
from database.repositories.gift_repository import GiftError
from panels.health_check import build_reports, format_report
from services import recovery_service, support_service, wallet_service
from utils.helpers import esc, human_datetime, human_jalali, service_label
from utils.validators import format_toman

router = Router(name="admin")


async def _guard(callback: CallbackQuery, admin: bool) -> bool:
    if not admin:
        await callback.answer("⛔ دسترسی غیرمجاز.", show_alert=True)
        return False
    await callback.answer()
    return True


async def _log(session: AsyncSession, admin_id: int, action: str, target: str | None = None, details: str | None = None) -> None:
    session.add(
        AdminLog(
            admin_telegram_id=admin_id, action=action, target=target, details=(details or "")[:1500]
        )
    )
    await session.flush()


# --------------------------------------------------------------------------- #
# dashboard
# --------------------------------------------------------------------------- #
@router.callback_query(F.data == "adm:menu")
async def cb_admin_menu(callback: CallbackQuery, admin: bool, state: FSMContext):
    if not await _guard(callback, admin):
        return
    # Back to the menu always abandons whatever flow was in progress.
    await state.clear()
    await callback.message.edit_text("🛠 <b>پنل مدیریت</b>", reply_markup=admin_kb.admin_menu_keyboard())


@router.callback_query(F.data == "adm:dashboard")
async def cb_dashboard(callback: CallbackQuery, admin: bool, session: AsyncSession):
    if not await _guard(callback, admin):
        return

    total_users = await session.execute(select(func.count()).select_from(User))
    active_users = await session.execute(
        select(func.count()).select_from(User).where(User.is_blocked.is_(False))
    )
    total_orders = await session.execute(select(func.count()).select_from(Order))
    active_services = await session.execute(
        select(func.count()).select_from(Service).where(Service.status == ServiceStatus.ACTIVE)
    )
    failed_orders = await session.execute(
        select(func.count())
        .select_from(Order)
        .where(Order.status.in_((OrderStatus.FAILED, OrderStatus.MANUAL_REVIEW)))
    )

    now = datetime.now(timezone.utc)
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    month_start = day_start.replace(day=1)

    async def revenue(since: datetime | None) -> tuple[int, int]:
        stmt = select(
            func.count(Order.id), func.coalesce(func.sum(Order.total_toman), 0)
        ).where(Order.status == OrderStatus.COMPLETED)
        if since is not None:
            stmt = stmt.where(Order.created_at >= since)
        row = await session.execute(stmt)
        count, total = row.one()
        return int(count or 0), int(total or 0)

    today_count, today_total = await revenue(day_start)
    month_count, month_total = await revenue(month_start)
    all_count, all_total = await revenue(None)

    text = (
        "📊 <b>داشبورد</b>\n\n"
        f"👥 کل کاربران: <b>{int(total_users.scalar() or 0)}</b>\n"
        f"✅ کاربران فعال: <b>{int(active_users.scalar() or 0)}</b>\n"
        f"📦 کل سفارش‌ها: <b>{int(total_orders.scalar() or 0)}</b>\n"
        f"🧩 سرویس‌های فعال: <b>{int(active_services.scalar() or 0)}</b>\n"
        f"❌ سفارش‌های ناموفق/در بررسی: <b>{int(failed_orders.scalar() or 0)}</b>\n\n"
        f"🗓 فروش امروز: <b>{today_count}</b> سفارش / <b>{format_toman(today_total)}</b> تومان\n"
        f"🗓 فروش این ماه: <b>{month_count}</b> سفارش / <b>{format_toman(month_total)}</b> تومان\n"
        f"💰 درآمد کل: <b>{all_count}</b> سفارش / <b>{format_toman(all_total)}</b> تومان"
    )
    await callback.message.edit_text(text, reply_markup=admin_kb.admin_menu_keyboard())


# --------------------------------------------------------------------------- #
# orders
# --------------------------------------------------------------------------- #
@router.callback_query(F.data == "adm:orders")
async def cb_orders(callback: CallbackQuery, admin: bool, session: AsyncSession):
    if not await _guard(callback, admin):
        return
    result = await session.execute(
        select(Order).order_by(Order.created_at.desc()).limit(15)
    )
    orders = list(result.scalars().all())
    if not orders:
        await callback.message.edit_text("📦 <b>سفارش‌ها</b>\n\nسفارشی ثبت نشده است.",
                                         reply_markup=admin_kb.admin_menu_keyboard())
        return
    lines = ["📦 <b>آخرین سفارش‌ها</b>", ""]
    for order in orders:
        lines.append(
            f"<code>#{order.id}</code> · {service_label(order.service_type)} · "
            f"{order.volume_gb}GB · {format_toman(order.total_toman)} تومان · "
            f"<b>{order.status}</b> · {human_datetime(order.created_at)}"
        )
    await callback.message.edit_text(
        "\n".join(lines), reply_markup=admin_kb.orders_keyboard([o.id for o in orders])
    )


@router.callback_query(F.data.startswith("adm:order:"))
async def cb_order_detail(callback: CallbackQuery, admin: bool, session: AsyncSession):
    order_id = int(callback.data.split(":")[2])
    if not await _guard(callback, admin):
        return
    result = await session.execute(
        select(Order)
        .where(Order.id == order_id)
        # ``order.payments`` is a collection: loading it lazily inside an async
        # handler raises MissingGreenlet, so it must be eager-loaded here.
        .options(selectinload(Order.payments))
    )
    order = result.scalar_one_or_none()
    if order is None:
        await callback.answer("سفارش پیدا نشد.", show_alert=True)
        return
    await _log(session, callback.from_user.id, "view_order", str(order.id))

    payment_line = "—"
    for payment in order.payments:
        payment_line = f"{payment.provider} / {payment.status}"
        break

    text = (
        f"🧾 <b>سفارش #{order.id}</b>\n\n"
        f"شناسه: <code>{order.order_uuid}</code>\n"
        f"کاربر: <code>{order.user_id}</code> (<code>{await _tg_of(session, order.user_id)}</code>)\n"
        f"نوع: {service_label(order.service_type)}{' (تمدید)' if order.is_renewal else ''}\n"
        f"حجم: {order.volume_gb} GB · مدت: {order.duration_days} روز\n"
        f"قیمت هر گیگ: {format_toman(order.price_per_gb_toman)} تومان\n"
        f"جمع: {format_toman(order.subtotal_toman)} · تخفیف: {format_toman(order.discount_toman)} · "
        f"نهایی: <b>{format_toman(order.total_toman)}</b> تومان\n"
        f"وضعیت: <b>{order.status}</b>\n"
        f"پرداخت: {payment_line}\n"
        f"کاربر پنل: <code>{esc(order.panel_username or '—')}</code>\n"
        f"تعداد تلاش: {order.retry_count}\n"
        f"خطا/دلیل: {esc(order.status_reason or '—')}\n"
        f"ساخته‌شده: {human_datetime(order.created_at)}"
    )
    await callback.message.edit_text(
        text,
        reply_markup=admin_kb.order_detail_keyboard(
            order.id,
            can_approve=order.status in (OrderStatus.PENDING, OrderStatus.AWAITING_PAYMENT),
            can_retry=order.status in (OrderStatus.FAILED, OrderStatus.MANUAL_REVIEW),
        ),
    )


async def _tg_of(session: AsyncSession, user_id: int) -> int | None:
    """Resolve the Telegram ID of a local user row (display only)."""
    user = await session.get(User, user_id)
    return user.telegram_id if user is not None else None


@router.callback_query(F.data.startswith("adm:approve:"))
async def cb_approve(callback: CallbackQuery, admin: bool, session: AsyncSession, state: FSMContext):
    order_id = int(callback.data.split(":")[2])
    if not await _guard(callback, admin):
        return
    order = await session.get(Order, order_id)
    if order is None:
        await callback.answer("سفارش پیدا نشد.", show_alert=True)
        return

    from payments.payment_manager import PaymentError

    app = _app()
    try:
        payment = await app.payments.approve_manual_payment(
            session, order=order, admin_telegram_id=callback.from_user.id
        )
    except PaymentError as exc:
        await callback.answer(str(exc), show_alert=True)
        return

    await _log(session, callback.from_user.id, "approve_payment", str(order.id))
    await session.commit()

    # Provision right after approval; the result is shown to the user too.
    # A failure here must never swallow the confirmation: the delivery
    # function has its own fallback and logs the real reason.
    try:
        await _provision_now(order, callback)
    except Exception:  # noqa: BLE001
        from utils.logger import get_logger

        get_logger(__name__).exception("approve flow failed for order %s", order.id)

    try:
        await session.refresh(order)
    except Exception:  # noqa: BLE001 - keep the stale but valid status
        pass

    if order.status == OrderStatus.COMPLETED:
        headline = "✅ پرداخت تأیید و سرویس ساخته شد (برای کاربر ارسال شد)"
    else:
        headline = f"✅ پرداخت سفارش #{order.id} تأیید شد.\nوضعیت فعلی: <b>{order.status}</b>"

    text = (
        f"{headline}\n"
        f"مبلغ: {format_toman(order.total_toman)} تومان\n"
        f"کاربر نتیجه را دریافت کرد ✔️"
    )
    await callback.message.edit_text(text, reply_markup=admin_kb.admin_menu_keyboard())


async def _provision_now(order: Order, callback: CallbackQuery | None = None) -> None:
    from bot.context import get_state
    from utils.logger import get_logger

    log = get_logger(__name__)
    app = get_state()

    async def notify(text: str) -> None:
        from bot.handlers.payment import _notify_admins

        await _notify_admins(text)

    from database.session import session_scope

    result = None
    async with session_scope() as session:
        fresh = await session.get(Order, order.id)
        if fresh is None:
            return
        if fresh.status != OrderStatus.COMPLETED:
            try:
                result = await recovery_service.retry_order(
                    order.id, app.panels, notify_admin=notify, force=True
                )
                log.info(
                    "approve provision order=%s outcome=%s status=%s",
                    fresh.id,
                    getattr(result, "outcome", "?"),
                    fresh.status,
                )
            except Exception:
                # Never swallow the reason again: without this the customer
                # silently received nothing and nobody could tell why.
                log.exception("provisioning after approval failed for order %s", fresh.id)
            # ``retry_order`` works in its own session; reload the outcome.
            await session.refresh(fresh)

        # The customer must never be left hanging: always tell them what
        # happened and hand over the subscription when it exists.
        try:
            await _deliver_result_to_user(session, fresh, result)
        except Exception:
            log.exception("delivery message failed for order %s", fresh.id)
            await _fallback_delivery(session, fresh)


async def _fallback_delivery(session: AsyncSession, order: Order) -> None:
    """Last resort: confirm the approval even if the rich message failed."""
    from bot.handlers.payment import notify_user

    try:
        user = await session.get(User, order.user_id)
        if user is None:
            return
        await notify_user(
            user.telegram_id,
            f"✅ پرداخت سفارش <code>{order.order_uuid}</code> تأیید شد.\n"
            "در حال ساخت سرویس هستیم؛ به‌زودی لینک و کانفیگ‌ها اینجا ارسال می‌شود. "
            "اگر تا چند دقیقه نیامد، به پشتیبانی پیام دهید.",
        )
    except Exception:  # noqa: BLE001 - nothing else can be done here
        return


async def _deliver_result_to_user(
    session: AsyncSession, order: Order, result=None
) -> None:
    """Send the approval outcome (and the subscription) to the customer."""
    from bot.handlers.payment import notify_user
    from bot.keyboards.account import service_detail_keyboard
    from services.subscription_service import full_subscription_url

    user = await session.get(User, order.user_id)
    if user is None:
        return

    service = getattr(result, "service", None)
    if service is None and order.service_id:
        service = await session.get(Service, order.service_id)

    if order.status != OrderStatus.COMPLETED:
        outcome = getattr(result, "outcome", None) or "failed"
        if outcome == "manual_review":
            reason = "پنل هنوز تنظیم نشده است"
        else:
            reason = "ساخت سرویس با خطا مواجه شد"
        await notify_user(
            user.telegram_id,
            f"✅ پرداخت سفارش <code>{order.order_uuid}</code> تأیید شد.\n"
            f"مبلغ: <b>{format_toman(order.total_toman)} تومان</b>\n\n"
            f"⚠️ {reason}؛ در حال بررسی هستیم و به‌زودی سرویس برای شما ارسال می‌شود. "
            "اگر عجله دارید به پشتیبانی پیام دهید.",
        )
        return

    if order.is_renewal:
        await notify_user(
            user.telegram_id,
            f"✅ <b>سفارش شما تأیید و سرویس تمدید شد</b>\n\n"
            f"شناسه سفارش: <code>{order.order_uuid}</code>\n"
            f"حجم اضافه‌شده: <b>{order.volume_gb} GB</b>\n"
            f"مدت اضافه‌شده: <b>{order.renew_days} روز</b>",
            keyboard=service_detail_keyboard(order.service_id or 0) if order.service_id else None,
        )
        return

    text = (
        "✅ <b>پرداخت تأیید شد و سرویس شما ساخته شد</b>\n\n"
        f"نوع: <b>{SERVICE_LABELS.get(order.service_type, order.service_type)}</b>\n"
        f"حجم: <b>{order.volume_gb} GB</b>\n"
        f"مدت: <b>{order.duration_days} روز</b>\n"
        f"شناسه سفارش: <code>{order.order_uuid}</code>"
    )
    keyboard = None
    if service is not None:
        # The panel returns a relative ``/sub/...`` path; prepend the panel
        # domain or the delivered link cannot be opened in a VPN client.
        try:
            panels = getattr(_app(), "panels", None)
        except Exception:  # noqa: BLE001 - app state may not be up in tests
            panels = None
        url = full_subscription_url(service, panels)
        if url:
            text += f"\n\n🔗 لینک اشتراک:\n<code>{esc(url)}</code>"
        else:
            text += "\n\n⚠️ لینک اشتراک در دسترس نیست؛ از دکمه‌های زیر استفاده کنید."
        keyboard = service_detail_keyboard(service.id)
    else:
        text += "\n\n⚠️ کانفیگ‌ها در حال آماده‌سازی است و به‌زودی ارسال می‌شود."

    await notify_user(user.telegram_id, text, keyboard=keyboard)


def _app():
    from bot.context import get_state

    return get_state()


@router.callback_query(F.data.startswith("adm:reject:"))
async def cb_reject(callback: CallbackQuery, admin: bool, session: AsyncSession):
    order_id = int(callback.data.split(":")[2])
    if not await _guard(callback, admin):
        return
    order = await session.get(Order, order_id)
    if order is None:
        await callback.answer("سفارش پیدا نشد.", show_alert=True)
        return

    from payments.payment_manager import PaymentError

    try:
        await _app().payments.reject_manual_payment(
            session,
            order=order,
            admin_telegram_id=callback.from_user.id,
            reason="رد شده توسط ادمین",
        )
    except PaymentError as exc:
        await callback.answer(str(exc), show_alert=True)
        return

    await _log(session, callback.from_user.id, "reject_payment", str(order.id), "رد رسید")

    # The customer must never be left without an answer: tell them the receipt
    # was rejected and give them a button to send a new one.
    from bot.handlers.payment import notify_user
    from bot.keyboards import shop as shop_kb

    buyer = await _tg_of(session, order.user_id)
    if buyer is not None:
        await notify_user(
            buyer,
            f"❌ رسید سفارش <code>{order.order_uuid}</code> توسط ادمین رد شد.\n"
            f"مبلغ: <b>{format_toman(order.total_toman)} تومان</b>\n\n"
            "در صورت اشتباه بودن، رسید جدید ارسال کنید یا دوباره واریز کنید.",
            keyboard=shop_kb.receipt_keyboard(order.order_uuid),
        )

    await callback.message.edit_text(
        f"❌ رسید سفارش #{order.id} رد شد.",
        reply_markup=admin_kb.admin_menu_keyboard(),
    )


@router.callback_query(F.data.startswith("adm:retry:"))
async def cb_retry(callback: CallbackQuery, admin: bool, session: AsyncSession):
    order_id = int(callback.data.split(":")[2])
    if not await _guard(callback, admin):
        return
    await callback.answer("در حال تلاش مجدد ...")
    from bot.context import get_state

    app = get_state()

    async def notify(text: str) -> None:
        from bot.handlers.payment import _notify_admins

        await _notify_admins(text)

    try:
        result = await recovery_service.retry_order(
            order_id, app.panels, notify_admin=notify, force=True
        )
    except Exception as exc:  # noqa: BLE001
        await callback.message.edit_text(
            f"❌ تلاش مجدد ناموفق بود: {type(exc).__name__}",
            reply_markup=admin_kb.admin_menu_keyboard(),
        )
        return

    await _log(session, callback.from_user.id, "retry_order", str(order_id), result.outcome)
    await callback.message.edit_text(
        f"🔁 نتیجه تلاش مجدد سفارش #{order_id}: <b>{result.outcome}</b>\n{esc(result.message)}",
        reply_markup=admin_kb.admin_menu_keyboard(),
    )


@router.callback_query(F.data == "adm:receipts")
async def cb_receipts(callback: CallbackQuery, admin: bool, session: AsyncSession):
    if not await _guard(callback, admin):
        return
    result = await session.execute(
        select(Order)
        .where(Order.status.in_((OrderStatus.AWAITING_PAYMENT, OrderStatus.PENDING)))
        .order_by(Order.created_at.desc())
        .limit(15)
    )
    orders = list(result.scalars().all())
    if not orders:
        await callback.message.edit_text(
            "🧾 <b>رسیدهای در انتظار</b>\n\nموردی در انتظار نیست.",
            reply_markup=admin_kb.admin_menu_keyboard(),
        )
        return
    lines = ["🧾 <b>رسیدهای در انتظار</b>", ""]
    for order in orders:
        lines.append(
            f"<code>#{order.id}</code> · {format_toman(order.total_toman)} تومان · "
            f"{order.status} · {human_datetime(order.created_at)}"
        )
    await callback.message.edit_text(
        "\n".join(lines), reply_markup=admin_kb.orders_keyboard([o.id for o in orders])
    )


# --------------------------------------------------------------------------- #
# users
# --------------------------------------------------------------------------- #
@router.callback_query(F.data == "adm:find")
async def cb_find(callback: CallbackQuery, state: FSMContext, admin: bool):
    if not await _guard(callback, admin):
        return
    await state.set_state(AdminStates.user_search)
    await callback.message.answer("🔍 شناسه تلگرام کاربر را ارسال کنید:")


@router.message(AdminStates.user_search, F.text)
async def on_find_user(message: Message, state: FSMContext, session: AsyncSession):
    raw = (message.text or "").strip()
    if not raw.isdigit():
        await message.answer("❌ شناسه باید عددی باشد.")
        return
    await state.clear()
    await _show_user(message, session, int(raw))


async def _user_view(session: AsyncSession, telegram_id: int) -> tuple[str, object] | None:
    """Build the (text, keyboard) of a single user's admin page."""
    user = await user_repository.get_by_telegram_id(session, telegram_id)
    if user is None:
        return None

    balance = await wallet_repository.get_balance(session, user.id)
    services = (
        await session.execute(select(Service).where(Service.user_id == user.id).limit(10))
    ).scalars().all()
    orders = (
        await session.execute(
            select(Order).where(Order.user_id == user.id).order_by(Order.created_at.desc()).limit(10)
        )
    ).scalars().all()

    from aiogram.utils.keyboard import InlineKeyboardBuilder

    builder = InlineKeyboardBuilder()
    builder.button(
        text="➕ افزایش موجودی", callback_data=f"adm:bal:add:{user.telegram_id}", style="success"
    )
    builder.button(
        text="➖ کسر موجودی", callback_data=f"adm:bal:sub:{user.telegram_id}", style="danger"
    )
    if user.is_blocked:
        builder.button(text="✅ رفع مسدودی", callback_data=f"adm:unblock:{user.telegram_id}", style="success")
    else:
        builder.button(text="🚫 مسدودسازی", callback_data=f"adm:block:{user.telegram_id}", style="danger")
    builder.button(text="👥 همه کاربران", callback_data="adm:users", style="primary")
    builder.button(text="↩️ بازگشت", callback_data="adm:menu", style="primary")
    builder.adjust(2, 1, 1)

    lines = [
        f"👤 <b>کاربر</b> <code>{user.telegram_id}</code>",
        f"نام: {esc(user.first_name or '—')} | @{esc(user.tg_username or '—')}",
        f"کیف پول: <b>{format_toman(balance)}</b> تومان",
        f"مسدود: {'بله' if user.is_blocked else 'خیر'}",
        f"عضویت: {human_datetime(user.created_at)} · {human_jalali(user.created_at)}",
        "",
        "📦 سرویس‌ها:",
    ]
    for service in services:
        lines.append(
            f"  • #{service.id} {service_label(service.panel)} {service.panel_username} "
            f"({service.status}) {human_datetime(service.expire_at)}"
        )
    if not services:
        lines.append("  —")
    lines.append("")
    lines.append("🧾 سفارش‌ها:")
    for order in orders:
        lines.append(
            f"  • #{order.id} {order.volume_gb}GB {format_toman(order.total_toman)} ({order.status})"
        )
    if not orders:
        lines.append("  —")

    return "\n".join(lines), builder.as_markup()


async def _show_user(message: Message, session: AsyncSession, telegram_id: int) -> None:
    view = await _user_view(session, telegram_id)
    if view is None:
        await message.answer("❌ کاربر پیدا نشد.")
        return
    text, keyboard = view
    await message.answer(text, reply_markup=keyboard)


async def _show_user_cb(callback: CallbackQuery, session: AsyncSession, telegram_id: int) -> None:
    view = await _user_view(session, telegram_id)
    if view is None:
        await callback.answer("کاربر پیدا نشد.", show_alert=True)
        return
    text, keyboard = view
    await callback.message.edit_text(text, reply_markup=keyboard)


# --------------------------------------------------------------------------- #
# users list (paginated)
# --------------------------------------------------------------------------- #
USERS_PAGE_SIZE = 8


async def _render_users(callback: CallbackQuery, session: AsyncSession, *, page: int) -> None:
    page = max(0, page)
    total = int((await session.execute(select(func.count()).select_from(User))).scalar() or 0)
    rows = (
        await session.execute(
            select(User).order_by(User.id.desc()).offset(page * USERS_PAGE_SIZE).limit(USERS_PAGE_SIZE + 1)
        )
    ).scalars().all()
    has_next = len(rows) > USERS_PAGE_SIZE
    rows = rows[:USERS_PAGE_SIZE]

    from aiogram.utils.keyboard import InlineKeyboardBuilder

    if not rows:
        await callback.message.edit_text(
            "👥 <b>کاربران</b>\n\nکاربری ثبت نشده است.",
            reply_markup=admin_kb.admin_menu_keyboard(),
        )
        return

    lines = [
        f"👥 <b>کاربران</b> — صفحه {page + 1} · مجموع {total}",
        "",
    ]
    builder = InlineKeyboardBuilder()
    for row in rows:
        name = esc(row.first_name or row.tg_username or "—")
        mark = "🚫" if row.is_blocked else "•"
        lines.append(f"{mark} {name} · <code>{row.telegram_id}</code>")
        builder.button(
            text=f"{name} ({row.telegram_id})", callback_data=f"adm:u:{row.telegram_id}", style="primary"
        )
    if page > 0:
        builder.button(text="⬅️ قبلی", callback_data=f"adm:users:{page - 1}", style="primary")
    if has_next:
        builder.button(text="➡️ بعدی", callback_data=f"adm:users:{page + 1}", style="primary")
    builder.button(text="🔄 به‌روزرسانی", callback_data=f"adm:users:{page}", style="primary")
    builder.button(text="↩️ بازگشت", callback_data="adm:menu", style="primary")
    builder.adjust(1, 2)
    await callback.message.edit_text("\n".join(lines), reply_markup=builder.as_markup())


@router.callback_query(F.data == "adm:users")
async def cb_users(callback: CallbackQuery, admin: bool, session: AsyncSession):
    if not await _guard(callback, admin):
        return
    await _render_users(callback, session, page=0)


@router.callback_query(F.data.startswith("adm:users:"))
async def cb_users_page(callback: CallbackQuery, admin: bool, session: AsyncSession):
    if not await _guard(callback, admin):
        return
    try:
        page = int(callback.data.split(":")[2])
    except (IndexError, ValueError):
        page = 0
    await _render_users(callback, session, page=page)


@router.callback_query(F.data.startswith("adm:u:"))
async def cb_user_detail(callback: CallbackQuery, admin: bool, session: AsyncSession):
    if not await _guard(callback, admin):
        return
    try:
        telegram_id = int(callback.data.split(":")[2])
    except (IndexError, ValueError):
        await callback.answer("درخواست نامعتبر است.", show_alert=True)
        return
    await _show_user_cb(callback, session, telegram_id)


# --------------------------------------------------------------------------- #
# balance adjustment
# --------------------------------------------------------------------------- #
@router.callback_query(F.data.startswith("adm:bal:"))
async def cb_balance_prompt(callback: CallbackQuery, admin: bool, state: FSMContext):
    if not await _guard(callback, admin):
        return
    # adm:bal:add:<telegram_id> / adm:bal:sub:<telegram_id>
    parts = callback.data.split(":")
    if len(parts) != 4 or parts[2] not in ("add", "sub"):
        await callback.answer("درخواست نامعتبر است.", show_alert=True)
        return
    mode, telegram_id = parts[2], int(parts[3])

    await state.set_state(AdminStates.user_balance)
    await state.update_data(bal_mode=mode, bal_user=telegram_id)

    label = "➕ افزایش موجودی" if mode == "add" else "➖ کسر موجودی"
    from aiogram.utils.keyboard import InlineKeyboardBuilder

    builder = InlineKeyboardBuilder()
    builder.button(text="↩️ بازگشت", callback_data=f"adm:u:{telegram_id}", style="primary")
    builder.adjust(1)
    await callback.message.answer(
        f"{label} برای <code>{telegram_id}</code>\n\nمبلغ را به تومان بفرستید:",
        reply_markup=builder.as_markup(),
    )


@router.message(AdminStates.user_balance, F.text)
async def on_admin_balance(message: Message, state: FSMContext, session: AsyncSession, admin: bool):
    from bot.middlewares.auth import is_admin as _is_admin

    if not admin and not _is_admin(message.from_user.id):
        return

    data = await state.get_data()
    mode = data.get("bal_mode")
    telegram_id = int(data.get("bal_user") or 0)
    raw = (message.text or "").strip().replace(",", "").replace("٬", "")
    await state.clear()

    if not raw.isdigit() or int(raw) <= 0:
        await message.answer("❌ مبلغ باید عدد بزرگ‌تر از صفر باشد.")
        return

    user = await user_repository.get_by_telegram_id(session, telegram_id)
    if user is None:
        await message.answer("❌ کاربر پیدا نشد.")
        return

    amount = int(raw)
    try:
        if mode == "add":
            await wallet_repository.credit(
                session,
                user_id=user.id,
                amount_toman=amount,
                kind="admin_adjust",
                note=f"افزایش دستی توسط {message.from_user.id}",
            )
        else:
            await wallet_repository.debit(
                session,
                user_id=user.id,
                amount_toman=amount,
                kind="admin_adjust",
                note=f"کسر دستی توسط {message.from_user.id}",
            )
    except Exception as exc:  # noqa: BLE001 - insufficient funds, duplicate ref, ...
        from utils.logger import get_logger

        get_logger(__name__).warning("admin balance adjust failed: %s", type(exc).__name__)
        await message.answer("❌ انجام نشد؛ موجودی برای این عملیات کافی نیست.")
        return

    await _log(
        session,
        message.from_user.id,
        "balance_add" if mode == "add" else "balance_sub",
        str(telegram_id),
        details=str(amount),
    )
    await session.commit()

    balance = await wallet_repository.get_balance(session, user.id)
    await message.answer(
        f"✅ انجام شد.\nکاربر: <code>{telegram_id}</code>\nمبلغ: <b>{format_toman(amount)}</b> تومان\n"
        f"موجودی جدید: <b>{format_toman(balance)}</b> تومان"
    )
    await _show_user(message, session, telegram_id)


@router.callback_query(F.data.startswith("adm:block:"))
async def cb_block(callback: CallbackQuery, admin: bool, session: AsyncSession):
    if not await _guard(callback, admin):
        return
    telegram_id = int(callback.data.split(":")[2])
    user = await user_repository.get_by_telegram_id(session, telegram_id)
    if user is None:
        await callback.answer("کاربر پیدا نشد.", show_alert=True)
        return
    await user_repository.set_blocked(session, user, True)
    await _log(session, callback.from_user.id, "block_user", str(telegram_id))
    await callback.answer("کاربر مسدود شد.", show_alert=True)


@router.callback_query(F.data.startswith("adm:unblock:"))
async def cb_unblock(callback: CallbackQuery, admin: bool, session: AsyncSession):
    if not await _guard(callback, admin):
        return
    telegram_id = int(callback.data.split(":")[2])
    user = await user_repository.get_by_telegram_id(session, telegram_id)
    if user is None:
        await callback.answer("کاربر پیدا نشد.", show_alert=True)
        return
    await user_repository.set_blocked(session, user, False)
    await _log(session, callback.from_user.id, "unblock_user", str(telegram_id))
    await callback.answer("مسدودیت برداشته شد.", show_alert=True)


# --------------------------------------------------------------------------- #
# top-ups
# --------------------------------------------------------------------------- #
@router.callback_query(F.data == "adm:topups")
async def cb_topups(callback: CallbackQuery, admin: bool, session: AsyncSession):
    if not await _guard(callback, admin):
        return
    rows = await wallet_service.pending_topups(session, limit=20)
    if not rows:
        await callback.message.edit_text(
            "💸 <b>درخواست‌های شارژ</b>\n\nدرخواست در انتظاری نیست.",
            reply_markup=admin_kb.admin_menu_keyboard(),
        )
        return
    await callback.message.edit_text(
        "💸 <b>درخواست‌های شارژ در انتظار</b>",
        reply_markup=admin_kb.topups_keyboard([r.id for r in rows]),
    )


@router.callback_query(F.data.startswith("adm:topup:"))
async def cb_topup_detail(callback: CallbackQuery, admin: bool, session: AsyncSession):
    topup_id = int(callback.data.split(":")[2])
    if not await _guard(callback, admin):
        return
    request = await session.get(TopupRequest, topup_id)
    if request is None:
        await callback.answer("درخواست پیدا نشد.", show_alert=True)
        return
    await callback.message.edit_text(
        f"💸 <b>درخواست شارژ #{request.id}</b>\n\n"
        f"کاربر: <code>{request.user_id}</code>\n"
        f"مبلغ: <b>{format_toman(request.amount_toman)}</b> تومان\n"
        f"وضعیت: {request.state}\n"
        f"تاریخ: {human_datetime(request.created_at)}",
        reply_markup=admin_kb.topup_detail_keyboard(request.id),
    )


@router.callback_query(F.data.startswith("adm:topup_ok:"))
async def cb_topup_approve(callback: CallbackQuery, admin: bool, session: AsyncSession):
    topup_id = int(callback.data.split(":")[2])
    if not await _guard(callback, admin):
        return
    request = await session.get(TopupRequest, topup_id)
    if request is None:
        await callback.answer("درخواست پیدا نشد.", show_alert=True)
        return
    try:
        entry = await wallet_service.approve_topup(
            session, request, admin_telegram_id=callback.from_user.id
        )
    except wallet_service.WalletError as exc:
        await callback.answer(str(exc), show_alert=True)
        return
    await _log(session, callback.from_user.id, "approve_topup", str(request.id),
               f"{request.amount_toman} tomans, tx={entry.reference}")
    await callback.message.edit_text(
        f"✅ شارژ #{request.id} تأیید شد: {format_toman(request.amount_toman)} تومان",
        reply_markup=admin_kb.admin_menu_keyboard(),
    )


@router.callback_query(F.data.startswith("adm:topup_no:"))
async def cb_topup_reject(callback: CallbackQuery, admin: bool, session: AsyncSession):
    topup_id = int(callback.data.split(":")[2])
    if not await _guard(callback, admin):
        return
    request = await session.get(TopupRequest, topup_id)
    if request is None:
        await callback.answer("درخواست پیدا نشد.", show_alert=True)
        return
    try:
        await wallet_service.reject_topup(
            session, request, admin_telegram_id=callback.from_user.id, reason="رد شده توسط ادمین"
        )
    except wallet_service.WalletError as exc:
        await callback.answer(str(exc), show_alert=True)
        return
    await _log(session, callback.from_user.id, "reject_topup", str(request.id))
    await callback.message.edit_text(
        f"❌ درخواست شارژ #{request.id} رد شد.", reply_markup=admin_kb.admin_menu_keyboard()
    )


# --------------------------------------------------------------------------- #
# tickets
# --------------------------------------------------------------------------- #
@router.callback_query(F.data == "adm:tickets")
async def cb_tickets(callback: CallbackQuery, admin: bool, session: AsyncSession):
    if not await _guard(callback, admin):
        return
    from database.models import SupportTicket

    result = await session.execute(
        select(SupportTicket).order_by(SupportTicket.updated_at.desc()).limit(15)
    )
    tickets = list(result.scalars().all())
    if not tickets:
        await callback.message.edit_text(
            "🎫 <b>تیکت‌ها</b>\n\nتیکتی وجود ندارد.", reply_markup=admin_kb.admin_menu_keyboard()
        )
        return
    lines = ["🎫 <b>آخرین تیکت‌ها</b>", ""]
    for ticket in tickets:
        mark = "🟢" if ticket.state == TicketState.OPEN else "⚪️"
        lines.append(f"{mark} <code>{ticket.ticket_no}</code> · کاربر <code>{ticket.user_id}</code> · {human_datetime(ticket.updated_at)}")
    await callback.message.edit_text(
        "\n".join(lines), reply_markup=admin_kb.tickets_keyboard([t.id for t in tickets])
    )


@router.callback_query(F.data.startswith("adm:ticket:"))
async def cb_ticket_detail(callback: CallbackQuery, admin: bool, session: AsyncSession):
    ticket_id = int(callback.data.split(":")[2])
    if not await _guard(callback, admin):
        return
    from database.models import SupportTicket

    ticket = await session.get(SupportTicket, ticket_id)
    if ticket is None:
        await callback.answer("تیکت پیدا نشد.", show_alert=True)
        return
    await _render_ticket(callback, session, ticket)


async def _render_ticket(callback: CallbackQuery, session: AsyncSession, ticket) -> None:
    messages = await support_service.recent_messages(session, ticket.id, limit=20)
    lines = [f"🎫 <b>تیکت {ticket.ticket_no}</b> · {ticket.state}", ""]
    for msg in messages:
        who = "کاربر" if msg.sender_type == "user" else ("ادمین" if msg.sender_type == "admin" else "سیستم")
        lines.append(f"<b>{who}</b> · {human_datetime(msg.created_at)}\n{esc(msg.text or '📎 رسانه')}\n")
    await callback.message.edit_text(
        "\n".join(lines), reply_markup=admin_kb.ticket_detail_keyboard(ticket.id)
    )


@router.callback_query(F.data.startswith("adm:close:"))
async def cb_close_ticket(callback: CallbackQuery, admin: bool, session: AsyncSession):
    """«✅ بستن تیکت» - it used to have no handler, so the button did nothing."""
    if not await _guard(callback, admin):
        return
    from database.models import SupportTicket

    ticket_id = int(callback.data.split(":")[2])
    ticket = await session.get(SupportTicket, ticket_id)
    if ticket is None:
        await callback.answer("تیکت پیدا نشد.", show_alert=True)
        return
    if ticket.state == TicketState.CLOSED:
        await callback.answer("این تیکت قبلاً بسته شده است.", show_alert=True)
        return

    ticket.state = TicketState.CLOSED
    await _log(session, callback.from_user.id, "ticket_close", target=ticket.ticket_no)
    await session.commit()
    await callback.answer("✅ تیکت بسته شد.")
    await _render_ticket(callback, session, ticket)


@router.callback_query(F.data.startswith("adm:reply:"))
async def cb_ticket_reply(callback: CallbackQuery, state: FSMContext, admin: bool):
    if not await _guard(callback, admin):
        return
    ticket_id = int(callback.data.split(":")[2])
    await state.set_state(AdminStates.reply)
    await state.update_data(admin_reply_ticket=ticket_id)
    await callback.message.answer("✍️ متن پاسخ را ارسال کنید:")


@router.message(AdminStates.reply, F.text)
async def on_admin_ticket_reply(message: Message, state: FSMContext, session: AsyncSession, admin: bool):
    """Deliver an administrator's answer to the user's open ticket."""
    if not admin:
        await message.answer("⛔ دسترسی غیرمجاز.")
        return
    data = await state.get_data()
    ticket_id = data.get("admin_reply_ticket")
    if not ticket_id:
        await state.clear()
        return

    from database.models import SupportTicket

    ticket = await session.get(SupportTicket, int(ticket_id))
    if ticket is None:
        await state.clear()
        await message.answer("❌ تیکت پیدا نشد.")
        return

    text = (message.text or "").strip()
    if not text:
        await message.answer("❌ متن خالی است.")
        return

    await support_service.add_message(
        session,
        ticket,
        sender_type="admin",
        sender_telegram_id=message.from_user.id,
        text=text,
    )
    await _log(session, message.from_user.id, "ticket_reply", ticket.ticket_no, text[:200])
    await state.clear()

    await message.answer(
        f"✅ پاسخ برای تیکت <code>{ticket.ticket_no}</code> ثبت شد.",
        reply_markup=admin_kb.ticket_detail_keyboard(ticket.id),
    )

    # Notify the user in private chat (best effort).
    try:
        user = await session.get(User, ticket.user_id)
        if user is not None:
            bot = _bot()
            if bot is not None:
                await bot.send_message(
                    user.telegram_id,
                    f"🎧 <b>پاسخ پشتیبانی</b>\n\nتیکت: <code>{ticket.ticket_no}</code>\n{text}",
                )
    except Exception:  # noqa: BLE001 - user may have blocked the bot
        pass


@router.message(AdminStates.broadcast, F.text)
async def on_broadcast(message: Message, state: FSMContext, session: AsyncSession):
    """Store the text and show a preview - nothing is sent before confirming."""
    text = (message.text or "").strip()
    if not text:
        await message.answer("❌ متن خالی است.")
        return

    result = await session.execute(select(User.telegram_id).where(User.is_blocked.is_(False)))
    recipients = [row[0] for row in result.all()]

    await state.set_state(AdminStates.broadcast_confirm)
    await state.update_data(broadcast_text=text, broadcast_count=len(recipients))
    await message.answer(
        f"📣 <b>پیش‌نمایش پیام همگانی</b>\n\n"
        f"👥 تعداد گیرندگان: <b>{len(recipients)}</b>\n\n"
        "————————\n"
        f"{text}\n"
        "————————\n\n"
        "برای ارسال «✅ تأیید» را بزنید.",
        reply_markup=admin_kb.confirm_keyboard("broadcast"),
    )


@router.callback_query(AdminStates.broadcast_confirm, F.data == "adm:yes:broadcast")
async def cb_broadcast_confirm(callback: CallbackQuery, state: FSMContext, session: AsyncSession, admin: bool):
    if not await _guard(callback, admin):
        return
    data = await state.get_data()
    text = data.get("broadcast_text") or ""
    await state.clear()

    if not text:
        await callback.answer("متن پیام پیدا نشد.", show_alert=True)
        return

    await _log(session, callback.from_user.id, "broadcast", details=text[:200])
    await callback.answer("📣 در حال ارسال ...")

    bot = _bot()
    if bot is None:
        await callback.message.answer("❌ ربات در دسترس نیست؛ ارسال انجام نشد.")
        return

    result = await session.execute(select(User.telegram_id).where(User.is_blocked.is_(False)))
    ids = [row[0] for row in result.all()]

    sent = 0
    failed = 0
    for telegram_id in ids:
        try:
            await bot.send_message(telegram_id, text)
            sent += 1
        except Exception:  # noqa: BLE001 - blocked / bot errors are expected
            failed += 1
        await asyncio.sleep(0.05)

    await callback.message.answer(f"📣 ارسال انجام شد.\nموفق: {sent}\nناموفق: {failed}")


def _bot():
    from bot.context import get_state

    return get_state().extra.get("bot")


@router.callback_query(F.data == "adm:broadcast")
async def cb_broadcast(callback: CallbackQuery, state: FSMContext, admin: bool):
    if not await _guard(callback, admin):
        return
    await state.set_state(AdminStates.broadcast)
    await callback.message.answer("📣 متن پیام همگانی را ارسال کنید (به همه کاربران فعال):")


# --------------------------------------------------------------------------- #
# pricing
# --------------------------------------------------------------------------- #
@router.callback_query(F.data == "adm:pricing")
async def cb_pricing(callback: CallbackQuery, admin: bool, session: AsyncSession):
    if not await _guard(callback, admin):
        return
    tunnel_gb = await settings_repo.get_price_per_gb(session, "tunnel")
    direct_gb = await settings_repo.get_price_per_gb(session, "direct")
    tunnel_day = await settings_repo.get_price_per_day(session, "tunnel")
    direct_day = await settings_repo.get_price_per_day(session, "direct")
    limits = await settings_repo.get_limits(session)
    await callback.message.edit_text(
        "🏷 <b>تعرفه‌ها</b>\n\n"
        f"تانل: {format_toman(tunnel_gb)} تومان/GB · {format_toman(tunnel_day)} تومان/روز\n"
        f"مستقیم: {format_toman(direct_gb)} تومان/GB · {format_toman(direct_day)} تومان/روز\n"
        f"حداقل حجم: {limits['min_volume_gb']} GB · حداکثر: {limits['max_volume_gb']} GB\n"
        f"حجم‌ها: {', '.join(str(v) for v in limits['volumes'])}\n"
        f"مدت‌ها: {', '.join(str(v) for v in limits['durations'])} روز",
        reply_markup=admin_kb.pricing_keyboard(),
    )


@router.callback_query(F.data.startswith("adm:price:"))
async def cb_set_price(callback: CallbackQuery, state: FSMContext, admin: bool, session: AsyncSession):
    if not await _guard(callback, admin):
        return
    part = callback.data.split(":")[2]
    if part in ("volumes", "durations"):
        limits = await settings_repo.get_limits(session)
        key = "preset_volumes_gb" if part == "volumes" else "preset_durations_days"
        values = limits["volumes"] if part == "volumes" else limits["durations"]
        await callback.message.answer(
            f"لیست فعلی {part}: {', '.join(str(v) for v in values)}\n\n"
            "لیست جدید را با کاما جدا کنید:",
        )
        await state.set_state(AdminStates.set_price)
        await state.update_data(setting_key=key)
        return

    if part in ("tunnel", "direct"):
        key = f"price_per_gb_{part}"
    elif part in ("tunnel_day", "direct_day"):
        key = f"price_per_day_{part.removesuffix('_day')}"
    else:
        await callback.answer("تنظیم نامعتبر است.", show_alert=True)
        return

    current = await settings_repo.get_raw(session, key)
    await callback.message.answer(
        f"مقدار فعلی <code>{key}</code>: <b>{current or '—'}</b>\n\n"
        "مبلغ جدید (تومان) را به‌صورت عدد ارسال کنید:",
    )
    await state.set_state(AdminStates.set_price)
    await state.update_data(setting_key=key)


@router.message(AdminStates.set_price, F.text)
async def on_set_price(message: Message, state: FSMContext, session: AsyncSession):
    data = await state.get_data()
    key = data.get("setting_key") or ""
    raw = (message.text or "").strip()

    if key.startswith("preset_"):
        try:
            values = tuple(int(v) for v in raw.split(",") if v.strip())
        except ValueError:
            await message.answer("❌ لیست نامعتبر است.")
            return
        if not values:
            await message.answer("❌ لیست خالی است.")
            return
        await settings_repo.set_json(session, key, list(values))
        await _log(session, message.from_user.id, "update_setting", key, raw)
        await state.clear()
        await message.answer(f"✅ ذخیره شد: {', '.join(str(v) for v in values)}")
        return

    if not raw.isdigit():
        await message.answer("❌ فقط عدد وارد کنید.")
        return
    await settings_repo.set_raw(session, key, str(int(raw)))
    await _log(session, message.from_user.id, "update_setting", key, raw)
    await state.clear()
    await message.answer(f"✅ تنظیم {key} روی {int(raw)} ذخیره شد.")


# --------------------------------------------------------------------------- #
# discount codes
# --------------------------------------------------------------------------- #
@router.callback_query(F.data == "adm:discount")
async def cb_discount_menu(callback: CallbackQuery, admin: bool):
    if not await _guard(callback, admin):
        return
    await callback.message.edit_text("🎟 <b>کد تخفیف</b>", reply_markup=admin_kb.discount_menu_keyboard())


@router.callback_query(F.data == "adm:disc:new")
async def cb_discount_new(callback: CallbackQuery, state: FSMContext, admin: bool):
    if not await _guard(callback, admin):
        return
    await state.set_state(AdminStates.discount_create)
    await callback.message.answer(
        "🎟 کد جدید را به فرمت زیر ارسال کنید:\n"
        "<code>CODE,kind,value</code>\n"
        "kind: <code>percent</code> یا <code>fixed</code>\n"
        "مثال: <code>OFF10,percent,10</code> یا <code>SAVE5,fixed,5000</code>"
    )


@router.message(AdminStates.discount_create, F.text)
async def on_discount_create(message: Message, state: FSMContext, session: AsyncSession):
    parts = [p.strip() for p in (message.text or "").split(",")]
    if len(parts) != 3:
        await message.answer("❌ فرمت نامعتبر است.")
        return
    code, kind, value = parts
    if kind not in ("percent", "fixed") or not value.isdigit():
        await message.answer("❌ نوع یا مقدار نامعتبر است.")
        return
    value_int = int(value)
    if kind == "percent" and not (0 < value_int <= 100):
        await message.answer("❌ درصد باید بین ۱ تا ۱۰۰ باشد.")
        return

    session.add(
        DiscountCode(code=code.upper(), kind=kind, value=value_int, is_active=True)
    )
    await session.flush()
    await _log(session, message.from_user.id, "create_discount", code.upper(), f"{kind}={value_int}")
    await state.clear()
    await message.answer(f"✅ کد <code>{code.upper()}</code> ساخته شد.")


@router.callback_query(F.data == "adm:disc:list")
async def cb_discount_list(callback: CallbackQuery, admin: bool, session: AsyncSession):
    if not await _guard(callback, admin):
        return
    result = await session.execute(
        select(DiscountCode).order_by(DiscountCode.created_at.desc()).limit(15)
    )
    codes = list(result.scalars().all())
    if not codes:
        await callback.message.edit_text("🎟 کدی ثبت نشده است.", reply_markup=admin_kb.discount_menu_keyboard())
        return
    lines = ["🎟 <b>کدهای تخفیف</b>", ""]
    for code in codes:
        lines.append(
            f"<code>{esc(code.code)}</code> · {code.kind}={code.value} · "
            f"استفاده: {code.used_count} · {'فعال' if code.is_active else 'غیرفعال'}"
        )
    await callback.message.edit_text("\n".join(lines), reply_markup=admin_kb.discount_menu_keyboard())


# --------------------------------------------------------------------------- #
# gift codes (🎁 کدهای هدیه)
# --------------------------------------------------------------------------- #
@router.callback_query(F.data == "adm:gifts")
async def cb_gifts(callback: CallbackQuery, admin: bool, session: AsyncSession):
    if not await _guard(callback, admin):
        return
    rows = await gift_repository.list_recent(session, limit=30)
    if not rows:
        await callback.message.edit_text(
            "🎁 کد هدیه‌ای ثبت نشده است.", reply_markup=admin_kb.gifts_keyboard()
        )
        return
    lines = ["🎁 <b>کدهای هدیه</b>", ""]
    for row in rows:
        status = (
            f"استفاده‌شده توسط <code>{row.used_by}</code>"
            if row.used_by
            else "استفاده‌نشده"
        )
        lines.append(
            f"• <code>{esc(row.code)}</code> — {format_toman(row.amount_toman)} تومان — {status}"
        )
    await callback.message.edit_text("\n".join(lines), reply_markup=admin_kb.gifts_keyboard())


@router.callback_query(F.data == "adm:gift_add")
async def cb_gift_add(callback: CallbackQuery, state: FSMContext, admin: bool):
    if not await _guard(callback, admin):
        return
    await state.set_state(AdminStates.gift_new)
    await callback.message.answer(
        "🎁 کد جدید را بفرستید — قالب: «کد مبلغ‌تومان»\n"
        "مثال: <code>GIFT1 50000</code>"
    )


@router.message(AdminStates.gift_new, F.text)
async def on_gift_create(message: Message, state: FSMContext, session: AsyncSession, admin: bool):
    from bot.middlewares.auth import is_admin as _is_admin

    if not admin and not _is_admin(message.from_user.id):
        return

    parts = (message.text or "").split()
    if len(parts) != 2:
        await message.answer("❌ قالب نادرست است. مثال: <code>GIFT1 50000</code>")
        return
    raw_amount = parts[1].replace(",", "").replace("٬", "")
    if not raw_amount.isdigit() or int(raw_amount) <= 0:
        await message.answer("❌ مبلغ باید عدد بزرگ‌تر از صفر باشد.")
        return
    amount = int(raw_amount)

    try:
        row = await gift_repository.create(
            session, code=parts[0], amount_toman=amount, created_by=message.from_user.id
        )
    except GiftError:
        await message.answer("❌ این کد قبلاً ثبت شده است.")
        return

    await _log(session, message.from_user.id, "create_gift", row.code, str(amount))
    await state.clear()
    await message.answer(
        f"✅ کد هدیه <code>{esc(row.code)}</code> ساخته شد "
        f"({format_toman(amount)} تومان).",
        reply_markup=admin_kb.gifts_keyboard(),
    )


# --------------------------------------------------------------------------- #
# panels
# --------------------------------------------------------------------------- #
@router.callback_query(F.data == "adm:panels")
async def cb_panels(callback: CallbackQuery, admin: bool):
    if not await _guard(callback, admin):
        return
    from bot.context import get_state

    app = get_state()
    health = await app.panels.refresh_health()
    lines = ["📡 <b>وضعیت پنل‌ها</b>", ""]
    for service_type, snap in health.items():
        mark = "✅" if snap.sales_enabled else "❌"
        lines.append(
            f"{mark} <b>{service_label(service_type)}</b>\n"
            f"   نسخه: {snap.api_version or '—'}\n"
            f"   احراز هویت: {'✅' if snap.authenticated else '❌'}\n"
            f"   گروه‌ها: {'✅' if snap.groups_verified else '❌'}\n"
            f"   خطا: {esc(snap.error or '—')}"
        )
    await callback.message.edit_text("\n".join(lines), reply_markup=admin_kb.panels_keyboard())


@router.callback_query(F.data == "adm:panels_report")
async def cb_panels_report(callback: CallbackQuery, admin: bool):
    if not await _guard(callback, admin):
        return
    from bot.context import get_state

    reports = await build_reports(get_state().panels)
    for report in reports:
        await callback.message.answer(format_report(report))
    await callback.answer()


@router.message(F.command("panels"))
async def cmd_panels(message: Message):
    from bot.middlewares.auth import is_admin as _is_admin

    if not _is_admin(message.from_user.id):
        await message.answer("⛔ دسترسی غیرمجاز.")
        return
    from bot.context import get_state

    reports = await build_reports(get_state().panels)
    for report in reports:
        await message.answer(format_report(report))


# --------------------------------------------------------------------------- #
# settings
# --------------------------------------------------------------------------- #
@router.callback_query(F.data == "adm:settings")
async def cb_settings(callback: CallbackQuery, admin: bool, session: AsyncSession):
    if not await _guard(callback, admin):
        return
    await callback.message.edit_text(
        "⚙️ <b>تنظیمات</b>\n\n"
        "روی هر مورد بزنید تا مقدار آن را تغییر دهید.\n"
        f"پرداخت: {settings.payment_provider}\n\n"
        "متن خوش‌آمدگویی را می‌توانید با <code>/setwelcome متن جدید</code> هم تغییر دهید.",
        reply_markup=await _settings_keyboard(session),
    )


async def _settings_entries(session: AsyncSession) -> list[tuple[str, str, str, str]]:
    entries: list[tuple[str, str, str, str]] = []
    for key, (label, kind) in settings_repo.EDITABLE_SETTINGS.items():
        if kind == "toggle":
            default = key == "force_join_enabled"
            value = "1" if await settings_repo.get_bool(session, key, default) else "0"
        else:
            value = await settings_repo.get_raw(session, key) or ""
        entries.append((key, label, value, kind))
    return entries


async def _settings_keyboard(session: AsyncSession):
    return admin_kb.settings_keyboard(await _settings_entries(session))


@router.callback_query(F.data.startswith("adm:set:"))
async def cb_set_setting(
    callback: CallbackQuery, admin: bool, session: AsyncSession, state: FSMContext
):
    if not await _guard(callback, admin):
        return
    key = callback.data.split(":", 2)[2]
    entry = settings_repo.EDITABLE_SETTINGS.get(key)
    if entry is None:
        await callback.answer("این تنظیم قابل ویرایش نیست.", show_alert=True)
        return
    label, kind = entry

    if kind == "toggle":
        default = key == "force_join_enabled"
        current = await settings_repo.get_bool(session, key, default)
        await settings_repo.set_raw(session, key, "0" if current else "1")
        if key == "force_join_enabled":
            from bot.middlewares.force_join import clear_cache

            clear_cache()
        await _log(
            session,
            callback.from_user.id,
            "set_setting",
            target=key,
            details="off" if current else "on",
        )
        await session.commit()
        await callback.message.edit_text(
            "⚙️ <b>تنظیمات</b>\n\nروی هر مورد بزنید تا مقدار آن را تغییر دهید.",
            reply_markup=await _settings_keyboard(session),
        )
        return

    await state.set_state(AdminStates.setting_value)
    await state.update_data(setting_key=key)
    current = await settings_repo.get_raw(session, key)
    await callback.message.answer(
        f"⚙️ <b>{label}</b>\n\n"
        f"مقدار فعلی: <code>{esc(current or '(پیش‌فرض)')}</code>\n\n"
        "مقدار جدید را بفرستید:"
    )


@router.message(AdminStates.setting_value, F.text)
async def on_setting_value(message: Message, state: FSMContext, session: AsyncSession):
    from bot.middlewares.auth import is_admin as _is_admin

    if not _is_admin(message.from_user.id):
        return

    data = await state.get_data()
    await state.clear()
    key = data.get("setting_key", "")
    entry = settings_repo.EDITABLE_SETTINGS.get(key)
    if entry is None:
        await message.answer("❌ تنظیم نامعتبر است.")
        return

    value = (message.text or "").strip()
    if not value:
        await message.answer("❌ مقدار خالی است.")
        return

    await settings_repo.set_raw(session, key, value)
    if key == "force_join_channel":
        from bot.middlewares.force_join import clear_cache

        clear_cache()
    await _log(session, message.from_user.id, "set_setting", target=key, details=value[:200])
    await session.commit()

    await message.answer(
        "✅ ذخیره شد.",
        reply_markup=await _settings_keyboard(session),
    )


@router.message(F.command("setwelcome"))
async def cmd_set_welcome(message: Message, command=None):
    from bot.middlewares.auth import is_admin as _is_admin

    if not _is_admin(message.from_user.id):
        await message.answer("⛔ دسترسی غیرمجاز.")
        return

    text = (message.text or "").split(maxsplit=1)
    if len(text) < 2 or not text[1].strip():
        await message.answer("❌ متن خوش‌آمدگویی را بعد از دستور بنویسید.")
        return

    await _save_welcome(message, text[1].strip())
    await message.answer("✅ متن خوش‌آمدگویی ذخیره شد.")


async def _save_welcome(message: Message, value: str) -> None:
    from database.session import session_scope

    async with session_scope() as session:
        await settings_repo.set_raw(session, "welcome_text", value)
        await _log(session, message.from_user.id, "set_welcome", details=value[:200])


__all__ = ["router"]
