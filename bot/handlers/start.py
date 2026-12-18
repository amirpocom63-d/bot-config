"""/start, main menu and static pages (guide / account)."""

from __future__ import annotations

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession

from bot.context import get_state
from bot.handlers.common import active_service_count, answer, completed_spending, money
from bot.keyboards.main import back_button, main_menu
from database import settings_repo
from database.models import User
from database.repositories import wallet_repository
from utils.helpers import esc
from utils.validators import format_toman

router = Router(name="start")


async def _greeting(session: AsyncSession, user: User, name: str) -> str:
    """First line of the welcome message.

    The admin can override it with ``/setwelcome`` (or the settings screen);
    ``{name}`` inside the custom text is replaced with the visitor's name.
    """
    default = f"سلام {name} عزیز ❤️ به فروشگاه اختصاصی سرویس خوش آمدید."
    try:
        custom = (await settings_repo.get_raw(session, "welcome_text") or "").strip()
    except Exception:  # noqa: BLE001 - a missing table must not break /start
        return default
    if not custom:
        return default
    return custom.replace("{name}", name)


async def welcome_text(session: AsyncSession, user: User) -> str:
    name = esc(user.first_name or user.tg_username or "عزیز")
    lines = [await _greeting(session, user, name), ""]

    try:
        balance = await wallet_repository.get_balance(session, user.id)
        services = await active_service_count(session, user.id)
        spending = await completed_spending(session, user.id)
        lines.extend(
            [
                f"🆔 شناسه کاربر: <code>{user.telegram_id}</code>",
                f"💰 موجودی کیف پول: <b>{format_toman(balance)} تومان</b>",
                f"📦 سرویس‌های فعال: <b>{services}</b>",
                f"🛒 مجموع خریدهای تکمیل‌شده: <b>{format_toman(spending)} تومان</b>",
            ]
        )
    except Exception:
        # Never block the welcome message because of a secondary DB read.
        from utils.logger import get_logger

        get_logger(__name__).exception("failed to build full welcome stats for user_id=%s", user.id)
        lines.extend([f"🆔 شناسه کاربر: <code>{user.telegram_id}</code>", "", "⚠️ بخشی از اطلاعات حساب موقتاً در دسترس نیست."])

    try:
        state = get_state()
        tunnel_ok = state.panels.sales_enabled("tunnel")
        direct_ok = state.panels.sales_enabled("direct")
        if not tunnel_ok or not direct_ok:
            lines += ["", "⚠️ بخشی از سرویس‌ها موقتاً غیرفعال است و به‌زودی برطرف می‌شود."]
    except Exception:
        # Panel state is optional for showing the welcome message.
        pass
    return "\n".join(lines)


@router.message(Command("start"))
async def cmd_start(message: Message, command: CommandObject, db_user: User, session: AsyncSession):
    from utils.logger import get_logger

    log = get_logger(__name__)
    try:
        text = await welcome_text(session, db_user)
    except Exception:
        log.exception("failed to build /start welcome for telegram_id=%s", message.from_user.id if message.from_user else None)
        text = "سلام 👋 به ربات خوش آمدید.\n\nبرای ادامه از منوی زیر استفاده کنید."

    try:
        is_admin_user = bool(db_user.is_admin) or (message.from_user.id in _admin_ids())
        await message.answer(text, reply_markup=main_menu(is_admin=is_admin_user))
    except Exception:
        log.exception("failed to send /start reply to telegram_id=%s", message.from_user.id if message.from_user else None)
        raise


@router.callback_query(F.data == "m:back")
async def cb_back(callback: CallbackQuery, state: FSMContext, db_user: User, session: AsyncSession):
    await answer(callback)
    # Any menu button abandons the flow that was in progress.
    await state.clear()
    await callback.message.edit_text(
        await welcome_text(session, db_user),
        reply_markup=main_menu(is_admin=callback.from_user.id in _admin_ids()),
    )


@router.callback_query(F.data == "join:check")
async def cb_join_check(callback: CallbackQuery, bot: Bot, db_user: User, session: AsyncSession):
    """جوین اجباری: re-check membership and either unlock or re-prompt."""
    from bot.middlewares import force_join as force_join_mw

    enabled = await settings_repo.get_force_join_enabled(session)
    channel = await settings_repo.get_force_join_channel(session)
    if not enabled or not force_join_mw.normalize_channel(channel):
        await _show_main_menu(callback, session, db_user)
        return

    # The cached answer is stale now - the user just pressed the button.
    force_join_mw.forget(callback.from_user.id)
    joined = await force_join_mw.check_membership(bot, callback.from_user.id, channel)

    if joined is False:
        await callback.answer("❌ هنوز عضو نشده‌اید؛ ابتدا در کانال عضو شوید.", show_alert=True)
        return

    await callback.answer("✅ عضویت تأیید شد", show_alert=True)
    await _show_main_menu(callback, session, db_user)


async def _show_main_menu(callback: CallbackQuery, session: AsyncSession, db_user: User) -> None:
    text = await welcome_text(session, db_user)
    markup = main_menu(is_admin=bool(db_user.is_admin) or callback.from_user.id in _admin_ids())
    try:
        await callback.message.edit_text(text, reply_markup=markup)
    except Exception:  # noqa: BLE001 - "message is not modified" / too old to edit
        await callback.message.answer(text, reply_markup=markup)


def _admin_ids() -> set[int]:
    from config import settings

    return set(settings.admin_ids)


@router.callback_query(F.data == "m:guide")
async def cb_guide(callback: CallbackQuery, state: FSMContext):
    await answer(callback)
    await state.clear()
    text = (
        "📖 <b>راهنمای اتصال</b>\n\n"
        "۱. از منوی «📦 سرویس‌های من» سرویس مورد نظر را انتخاب کنید.\n"
        "۲. روی «📥 دریافت ساب» بزنید تا لینک اشتراک کامل نمایش داده شود.\n"
        "۳. لینک را در یکی از کلاینت‌های زیر وارد کنید:\n"
        "   • v2rayNG (اندروید)\n"
        "   • Streisand (آیفون)\n"
        "   • NekoBox\n"
        "   • Clash / sing-box\n"
        "۴. برای ورود سریع‌تر می‌توانید از «📄 دریافت کانفیگ‌های خام» یا «🔳 دریافت QR» استفاده کنید.\n\n"
        "اگر اتصال برقرار نشد، از «🎧 پشتیبانی» پیام بدهید."
    )
    await callback.message.edit_text(text, reply_markup=back_button())


@router.callback_query(F.data == "m:account")
async def cb_account(callback: CallbackQuery, state: FSMContext, db_user: User, session: AsyncSession):
    await answer(callback)
    await state.clear()
    balance = await wallet_repository.get_balance(session, db_user.id)
    services = await active_service_count(session, db_user.id)
    spending = await completed_spending(session, db_user.id)

    text = (
        "👤 <b>حساب کاربری</b>\n\n"
        f"🆔 شناسه تلگرام: <code>{db_user.telegram_id}</code>\n"
        f"📛 نام: {esc(db_user.first_name or '—')}\n"
        f"📛 نام کاربری: @{esc(db_user.tg_username or '—')}\n"
        f"💰 موجودی: <b>{format_toman(balance)} تومان</b>\n"
        f"📦 سرویس‌های فعال: <b>{services}</b>\n"
        f"🛒 خریدهای تکمیل‌شده: <b>{format_toman(spending)} تومان</b>\n"
        f"🎫 وضعیت: {'فعال ✅' if not db_user.is_blocked else 'مسدود ❌'}"
    )
    await callback.message.edit_text(text, reply_markup=back_button())


__all__ = ["router", "welcome_text"]
