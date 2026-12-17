"""User repository: identity is always the Telegram ID."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import User, Wallet


async def get_by_telegram_id(session: AsyncSession, telegram_id: int) -> User | None:
    result = await session.execute(select(User).where(User.telegram_id == telegram_id))
    return result.scalar_one_or_none()


async def get_by_id(session: AsyncSession, user_id: int) -> User | None:
    result = await session.execute(select(User).where(User.id == user_id))
    return result.scalar_one_or_none()


async def get_or_create(
    session: AsyncSession,
    telegram_id: int,
    *,
    tg_username: str | None = None,
    first_name: str | None = None,
    last_name: str | None = None,
    referred_by_id: int | None = None,
) -> tuple[User, bool]:
    """Return ``(user, created)``. Creates the user and its wallet atomically."""
    user = await get_by_telegram_id(session, telegram_id)
    if user is not None:
        changed = False
        if tg_username is not None and user.tg_username != tg_username:
            user.tg_username = tg_username
            changed = True
        if first_name is not None and user.first_name != first_name:
            user.first_name = first_name
            changed = True
        if last_name is not None and user.last_name != last_name:
            user.last_name = last_name
            changed = True
        if changed:
            await session.flush()
        return user, False

    user = User(
        telegram_id=telegram_id,
        tg_username=tg_username,
        first_name=first_name,
        last_name=last_name,
        referred_by_id=referred_by_id,
    )
    session.add(user)
    await session.flush()
    session.add(Wallet(user_id=user.id, balance_toman=0))
    await session.flush()
    return user, True


async def set_blocked(session: AsyncSession, user: User, blocked: bool) -> None:
    user.is_blocked = blocked
    await session.flush()


async def count_all(session: AsyncSession) -> int:
    from sqlalchemy import func

    result = await session.execute(select(func.count()).select_from(User))
    return int(result.scalar() or 0)


async def count_active(session: AsyncSession) -> int:
    """Users that are not blocked."""
    from sqlalchemy import func

    result = await session.execute(
        select(func.count()).select_from(User).where(User.is_blocked.is_(False))
    )
    return int(result.scalar() or 0)


__all__ = ["count_active", "count_all", "get_by_id", "get_by_telegram_id", "get_or_create", "set_blocked"]
