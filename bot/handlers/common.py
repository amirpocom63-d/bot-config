"""Shared helpers used by several handlers."""

from __future__ import annotations

from aiogram.types import CallbackQuery, Message
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import Order, OrderStatus, Service, ServiceStatus, User
from utils.helpers import esc
from utils.validators import format_toman


async def active_service_count(session: AsyncSession, user_id: int) -> int:
    result = await session.execute(
        select(func.count())
        .select_from(Service)
        .where(Service.user_id == user_id, Service.status == ServiceStatus.ACTIVE)
    )
    return int(result.scalar() or 0)


async def completed_spending(session: AsyncSession, user_id: int) -> int:
    result = await session.execute(
        select(func.coalesce(func.sum(Order.total_toman), 0)).where(
            Order.user_id == user_id, Order.status == OrderStatus.COMPLETED
        )
    )
    return int(result.scalar() or 0)


async def answer(callback: CallbackQuery, text: str | None = None, *, alert: bool = False) -> None:
    """Answer a callback exactly once and never let it expire silently."""
    try:
        await callback.answer(text, show_alert=alert)
    except Exception:  # noqa: BLE001 - already answered / too old
        pass


async def reply_menu(message: Message, text: str, keyboard) -> Message:
    return await message.answer(text, reply_markup=keyboard)


def user_line(user: User) -> str:
    name = esc(user.first_name or user.tg_username or "کاربر")
    return f"{name} (<code>{user.telegram_id}</code>)"


def money(amount: int) -> str:
    return f"{format_toman(amount)} تومان"


__all__ = [
    "active_service_count",
    "answer",
    "completed_spending",
    "money",
    "reply_menu",
    "user_line",
]
