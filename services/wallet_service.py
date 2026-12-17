"""Wallet operations: balance, top-up requests, refunds and history."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import (
    Transaction,
    TransactionKind,
    TopupRequest,
    Wallet,
    utcnow,
)
from database.repositories import wallet_repository
from utils.logger import get_logger

log = get_logger(__name__)

TOPUP_MIN = 10_000
TOPUP_MAX = 100_000_000


class WalletError(RuntimeError):
    pass


@dataclass
class TopupView:
    id: int
    amount_toman: int
    state: str
    created_at: datetime
    receipt_file_id: str | None = None


async def balance(session: AsyncSession, user_id: int) -> int:
    return await wallet_repository.get_balance(session, user_id)


async def history(
    session: AsyncSession, user_id: int, *, limit: int = 20, offset: int = 0
) -> list[Transaction]:
    return await wallet_repository.history(session, user_id, limit=limit, offset=offset)


async def create_topup(
    session: AsyncSession, user_id: int, amount_toman: int, receipt_file_id: str | None = None
) -> TopupRequest:
    if amount_toman < TOPUP_MIN:
        raise WalletError(f"حداقل مبلغ شارژ {TOPUP_MIN:,} تومان است")
    if amount_toman > TOPUP_MAX:
        raise WalletError(f"حداکثر مبلغ شارژ {TOPUP_MAX:,} تومان است")

    pending = await session.execute(
        select(TopupRequest)
        .where(TopupRequest.user_id == user_id, TopupRequest.state == "pending")
        .limit(1)
    )
    if pending.scalar_one_or_none() is not None:
        raise WalletError("یک درخواست شارژ در انتظار بررسی دارید")

    request = TopupRequest(
        user_id=user_id, amount_toman=int(amount_toman), state="pending", receipt_file_id=receipt_file_id
    )
    session.add(request)
    await session.flush()
    return request


async def approve_topup(
    session: AsyncSession,
    request: TopupRequest,
    *,
    admin_telegram_id: int,
    reference: str | None = None,
) -> Transaction:
    if request.state == "approved":
        raise WalletError("این درخواست قبلاً تأیید شده است")
    if request.state != "pending":
        raise WalletError(f"درخواست در وضعیت {request.state} است")

    entry = await wallet_repository.credit(
        session,
        user_id=request.user_id,
        amount_toman=request.amount_toman,
        kind=TransactionKind.TOPUP,
        note=f"topup #{request.id}",
        reference=reference or f"topup:{request.id}",
    )
    request.state = "approved"
    request.decided_by = admin_telegram_id
    request.decided_at = utcnow()
    request.transaction_id = entry.id
    await session.flush()
    return entry


async def reject_topup(
    session: AsyncSession, request: TopupRequest, *, admin_telegram_id: int, reason: str
) -> None:
    if request.state != "pending":
        raise WalletError(f"درخواست در وضعیت {request.state} است")
    request.state = "rejected"
    request.decided_by = admin_telegram_id
    request.decision_reason = reason
    request.decided_at = utcnow()
    await session.flush()


async def pending_topups(session: AsyncSession, *, limit: int = 20) -> list[TopupRequest]:
    result = await session.execute(
        select(TopupRequest)
        .where(TopupRequest.state == "pending")
        .order_by(TopupRequest.created_at.asc())
        .limit(limit)
    )
    return list(result.scalars().all())


async def refund(
    session: AsyncSession,
    *,
    user_id: int,
    amount_toman: int,
    order_id: int | None = None,
    note: str | None = None,
    reference: str | None = None,
) -> Transaction:
    """Credit money back to a wallet (never removes ledger history)."""
    return await wallet_repository.credit(
        session,
        user_id=user_id,
        amount_toman=amount_toman,
        kind=TransactionKind.REFUND,
        order_id=order_id,
        note=note,
        reference=reference,
    )


async def get_wallet(session: AsyncSession, user_id: int) -> Wallet:
    return await wallet_repository.get_or_create_wallet(session, user_id)


__all__ = [
    "TOPUP_MAX",
    "TOPUP_MIN",
    "TopupView",
    "WalletError",
    "approve_topup",
    "balance",
    "create_topup",
    "get_wallet",
    "history",
    "pending_topups",
    "refund",
    "reject_topup",
]
