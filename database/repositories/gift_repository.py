"""Gift codes (🎁 کد هدیه): one-time wallet top-ups.

Rules enforced here:
* a code is claimed with a single conditional UPDATE, so two users (or one
  user twice) can never redeem the same code;
* the caller credits the wallet only after the claim succeeded, and uses the
  claim's unique ``reference`` so a retry is a no-op instead of a double credit.
"""

from __future__ import annotations

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import GiftCode, utcnow


class GiftError(RuntimeError):
    """Redeem/create failed (unknown, already used or duplicate code)."""


async def create(session: AsyncSession, *, code: str, amount_toman: int, created_by: int | None = None) -> GiftCode:
    normalized = (code or "").strip().upper()
    if not normalized:
        raise GiftError("empty code")
    if amount_toman <= 0:
        raise GiftError("amount must be positive")

    existing = await get_by_code(session, normalized)
    if existing is not None:
        raise GiftError("duplicate code")

    row = GiftCode(code=normalized, amount_toman=int(amount_toman), created_by=created_by)
    session.add(row)
    await session.flush()
    return row


async def get_by_code(session: AsyncSession, code: str) -> GiftCode | None:
    normalized = (code or "").strip().upper()
    result = await session.execute(select(GiftCode).where(GiftCode.code == normalized))
    return result.scalar_one_or_none()


async def redeem(session: AsyncSession, *, code: str, telegram_id: int) -> GiftCode | None:
    """Claim ``code`` for ``telegram_id``; ``None`` when it is not redeemable."""
    normalized = (code or "").strip().upper()
    result = await session.execute(
        update(GiftCode)
        .where(GiftCode.code == normalized, GiftCode.used_by.is_(None))
        .values(used_by=int(telegram_id), used_at=utcnow())
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        return None
    return await get_by_code(session, normalized)


async def list_recent(session: AsyncSession, *, limit: int = 30) -> list[GiftCode]:
    result = await session.execute(
        select(GiftCode).order_by(GiftCode.created_at.desc()).limit(limit)
    )
    return list(result.scalars().all())


__all__ = ["GiftError", "create", "get_by_code", "list_recent", "redeem"]
