"""Support tickets: text / photo / file messages with an admin reply flow."""

from __future__ import annotations

import secrets

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import SupportMessage, SupportTicket, TicketState, utcnow

# Only these Telegram content types are stored. Executable content is refused.
ALLOWED_MEDIA_TYPES = ("photo", "document", "video", "audio", "voice", "sticker")
MAX_DOCUMENT_SIZE = 20 * 1024 * 1024  # 20 MB
BLOCKED_EXTENSIONS = (
    ".exe", ".scr", ".bat", ".cmd", ".com", ".pif", ".vbs", ".vbe", ".js", ".jse",
    ".wsf", ".wsh", ".msi", ".msp", ".jar", ".ps1", ".psm1", ".cpl", ".hta",
    ".lnk", ".reg", ".dll", ".sys", ".apk", ".sh", ".bin", ".run",
)


class SupportError(RuntimeError):
    pass


def _new_ticket_no() -> str:
    return f"T{secrets.randbelow(9_000_000) + 1_000_000}"


def document_is_safe(filename: str | None, size: int | None) -> bool:
    if size is not None and size > MAX_DOCUMENT_SIZE:
        return False
    if not filename:
        return True
    lowered = filename.lower()
    return not any(lowered.endswith(ext) for ext in BLOCKED_EXTENSIONS)


async def create_ticket(
    session: AsyncSession, user_id: int, *, subject: str | None = None
) -> SupportTicket:
    ticket = SupportTicket(ticket_no=_new_ticket_no(), user_id=user_id, subject=subject)
    session.add(ticket)
    await session.flush()
    return ticket


async def get_ticket(session: AsyncSession, ticket_id: int, *, user_id: int | None = None) -> SupportTicket | None:
    stmt = select(SupportTicket).where(SupportTicket.id == ticket_id)
    if user_id is not None:
        stmt = stmt.where(SupportTicket.user_id == user_id)
    result = await session.execute(stmt)
    return result.scalar_one_or_none()


async def get_ticket_by_no(session: AsyncSession, ticket_no: str) -> SupportTicket | None:
    result = await session.execute(select(SupportTicket).where(SupportTicket.ticket_no == ticket_no))
    return result.scalar_one_or_none()


async def add_message(
    session: AsyncSession,
    ticket: SupportTicket,
    *,
    sender_type: str,
    sender_telegram_id: int | None = None,
    text: str | None = None,
    media_file_id: str | None = None,
    media_type: str | None = None,
) -> SupportMessage:
    message = SupportMessage(
        ticket_id=ticket.id,
        sender_type=sender_type,
        sender_telegram_id=sender_telegram_id,
        text=text,
        media_file_id=media_file_id,
        media_type=media_type,
    )
    session.add(message)
    ticket.updated_at = utcnow()
    await session.flush()
    return message


async def list_tickets(
    session: AsyncSession, *, user_id: int | None = None, state: str | None = None, limit: int = 20
) -> list[SupportTicket]:
    stmt = select(SupportTicket)
    if user_id is not None:
        stmt = stmt.where(SupportTicket.user_id == user_id)
    if state is not None:
        stmt = stmt.where(SupportTicket.state == state)
    result = await session.execute(stmt.order_by(SupportTicket.updated_at.desc()).limit(limit))
    return list(result.scalars().all())


async def recent_messages(session: AsyncSession, ticket_id: int, *, limit: int = 10) -> list[SupportMessage]:
    result = await session.execute(
        select(SupportMessage)
        .where(SupportMessage.ticket_id == ticket_id)
        .order_by(SupportMessage.created_at.asc())
        .limit(limit)
    )
    return list(result.scalars().all())


async def set_state(session: AsyncSession, ticket: SupportTicket, state: str) -> SupportTicket:
    if state not in TicketState.ALL:
        raise SupportError(f"unknown ticket state: {state}")
    ticket.state = state
    ticket.updated_at = utcnow()
    await session.flush()
    return ticket


async def open_ticket_count(session: AsyncSession) -> int:
    result = await session.execute(
        select(func.count()).select_from(SupportTicket).where(SupportTicket.state == TicketState.OPEN)
    )
    return int(result.scalar() or 0)


async def find_user_open_ticket(session: AsyncSession, user_id: int) -> SupportTicket | None:
    result = await session.execute(
        select(SupportTicket)
        .where(SupportTicket.user_id == user_id, SupportTicket.state == TicketState.OPEN)
        .order_by(SupportTicket.updated_at.desc())
        .limit(1)
    )
    return result.scalar_one_or_none()


__all__ = [
    "ALLOWED_MEDIA_TYPES",
    "BLOCKED_EXTENSIONS",
    "MAX_DOCUMENT_SIZE",
    "SupportError",
    "add_message",
    "create_ticket",
    "document_is_safe",
    "find_user_open_ticket",
    "get_ticket",
    "get_ticket_by_no",
    "list_tickets",
    "open_ticket_count",
    "recent_messages",
    "set_state",
]
