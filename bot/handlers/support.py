"""Support tickets for users."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from sqlalchemy.ext.asyncio import AsyncSession
from aiogram.utils.keyboard import InlineKeyboardBuilder

from bot.handlers.common import answer
from bot.keyboards.main import back_button, support_menu
from bot.states.support import SupportStates
from database.models import TicketState, User
from services import support_service
from services.support_service import SupportError
from utils.helpers import esc, human_datetime

router = Router(name="support")


@router.callback_query(F.data == "m:support")
async def cb_support(callback: CallbackQuery, state: FSMContext):
    await answer(callback)
    await state.clear()
    await callback.message.edit_text(
        "🎧 <b>پشتیبانی</b>\n\nپیام، عکس یا فایل خود را ارسال کنید تا ادمین‌ها پاسخ دهند.",
        reply_markup=support_menu(),
    )


@router.callback_query(F.data == "sup:new")
async def cb_new_ticket(callback: CallbackQuery, state: FSMContext):
    await answer(callback)
    await state.set_state(SupportStates.writing)
    await callback.message.answer(
        "✍️ <b>پیام جدید</b>\n\nمتن، عکس یا فایل خود را ارسال کنید.",
        reply_markup=back_button("m:support"),
    )


async def _deliver_to_admins(text: str, keyboard=None) -> None:
    from bot.handlers.payment import _notify_admins

    await _notify_admins(text, keyboard)


@router.message(SupportStates.writing, F.text)
async def on_ticket_text(message: Message, state: FSMContext, session: AsyncSession, db_user: User):
    text = (message.text or "").strip()
    if not text:
        return
    await _save_ticket(session, db_user, text=text, media_file_id=None, media_type=None)
    await state.clear()
    await message.answer(
        "✅ پیام شما ثبت شد. پاسخ ادمین همین‌جا اطلاع داده می‌شود.",
        reply_markup=back_button("m:support"),
    )


@router.message(SupportStates.writing, F.photo | F.document | F.video | F.voice | F.audio | F.sticker)
async def on_ticket_media(message: Message, state: FSMContext, session: AsyncSession, db_user: User):
    from services.support_service import ALLOWED_MEDIA_TYPES, MAX_DOCUMENT_SIZE

    if message.document:
        if message.document.file_size and message.document.file_size > MAX_DOCUMENT_SIZE:
            await message.answer("❌ حجم فایل بیشتر از حد مجاز است.")
            return
        file_id, media_type = message.document.file_id, "document"
    elif message.photo:
        file_id, media_type = message.photo[-1].file_id, "photo"
    elif message.video:
        file_id, media_type = message.video.file_id, "video"
    elif message.voice:
        file_id, media_type = message.voice.file_id, "voice"
    elif message.audio:
        file_id, media_type = message.audio.file_id, "audio"
    elif message.sticker:
        file_id, media_type = message.sticker.file_id, "sticker"
    else:
        await message.answer("❌ نوع پیام پشتیبانی نمی‌شود.")
        return

    if media_type not in ALLOWED_MEDIA_TYPES:
        await message.answer("❌ نوع پیام پشتیبانی نمی‌شود.")
        return

    await _save_ticket(
        session, db_user, text=message.caption, media_file_id=file_id, media_type=media_type
    )
    await state.clear()
    await message.answer(
        "✅ پیام شما ثبت شد. پاسخ ادمین همین‌جا اطلاع داده می‌شود.",
        reply_markup=back_button("m:support"),
    )


async def _save_ticket(
    session: AsyncSession,
    db_user: User,
    *,
    text: str | None,
    media_file_id: str | None,
    media_type: str | None,
) -> None:
    if not text and not media_file_id:
        raise SupportError("empty message")

    ticket = await support_service.find_user_open_ticket(session, db_user.id)
    created = False
    if ticket is None:
        ticket = await support_service.create_ticket(
            session, db_user.id, subject=(text or "پیام بدون موضوع")[:60]
        )
        created = True

    message = await support_service.add_message(
        session,
        ticket,
        sender_type="user",
        sender_telegram_id=db_user.telegram_id,
        text=text,
        media_file_id=media_file_id,
        media_type=media_type,
    )

    from bot.keyboards.admin import ticket_detail_keyboard

    await _deliver_to_admins(
        f"🎧 <b>تیکت {'جدید' if created else 'جدید'}</b>\n"
        f"شماره: <code>{ticket.ticket_no}</code>\n"
        f"کاربر: <code>{db_user.telegram_id}</code>\n"
        f"پیام: {esc(text or '📎 رسانه')}",
        reply_markup=ticket_detail_keyboard(ticket.id),
    )
    _ = message


@router.callback_query(F.data == "sup:list")
async def cb_ticket_list(callback: CallbackQuery, db_user: User, session: AsyncSession):
    await answer(callback)
    tickets = await support_service.list_tickets(session, user_id=db_user.id, limit=10)
    if not tickets:
        await callback.message.edit_text(
            "📂 <b>تیکت‌های من</b>\n\nهنوز تیکتی ندارید.", reply_markup=support_menu()
        )
        return

    builder = InlineKeyboardBuilder()
    for ticket in tickets:
        mark = "🟢" if ticket.state == TicketState.OPEN else "⚪️"
        builder.button(text=f"{mark} {ticket.ticket_no}", callback_data=f"sup:t:{ticket.id}")
    builder.button(text="↩️ بازگشت", callback_data="m:support")
    builder.adjust(1)
    await callback.message.edit_text("📂 <b>تیکت‌های من</b>", reply_markup=builder.as_markup())


@router.callback_query(F.data.startswith("sup:t:"))
async def cb_ticket_detail(callback: CallbackQuery, db_user: User, session: AsyncSession):
    ticket_id = int(callback.data.split(":")[2])
    await answer(callback)
    ticket = await support_service.get_ticket(session, ticket_id, user_id=db_user.id)
    if ticket is None:
        await callback.answer("تیکت پیدا نشد.", show_alert=True)
        return

    messages = await support_service.recent_messages(session, ticket.id, limit=20)
    lines = [
        f"🎫 <b>تیکت {ticket.ticket_no}</b>",
        f"وضعیت: <b>{ticket.state}</b>",
        "",
    ]
    for msg in messages:
        who = "شما" if msg.sender_type == "user" else ("ادمین" if msg.sender_type == "admin" else "سیستم")
        body = esc(msg.text or "📎 رسانه")
        lines.append(f"<b>{who}</b> · {human_datetime(msg.created_at)}\n{body}\n")

    await callback.message.edit_text("\n".join(lines), reply_markup=back_button("sup:list"))


__all__ = ["router"]
