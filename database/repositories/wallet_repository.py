"""Atomic wallet operations with an append-only ledger.

Rules enforced here:
* the wallet row is locked (``SELECT ... FOR UPDATE``) before reading a balance
* a debit can never make the balance negative
* every balance change writes exactly one ``Transaction`` row
* ``reference`` is unique, so replaying the same operation is a no-op
"""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import Transaction, TransactionKind, Wallet, new_uuid, utcnow


class InsufficientFunds(RuntimeError):
    """Raised when a debit would push the balance below zero."""


class DuplicateTransaction(RuntimeError):
    """Raised when the same ledger reference is applied twice."""

    def __init__(self, reference: str | None = None):
        self.reference = reference
        message = "duplicate transaction reference"
        if reference:
            message = f"duplicate transaction reference: {reference}"
        super().__init__(message)


async def get_or_create_wallet(session: AsyncSession, user_id: int) -> Wallet:
    result = await session.execute(
        select(Wallet).where(Wallet.user_id == user_id).with_for_update()
    )
    wallet = result.scalar_one_or_none()
    if wallet is None:
        wallet = Wallet(user_id=user_id, balance_toman=0)
        session.add(wallet)
        await session.flush()
        result = await session.execute(
            select(Wallet).where(Wallet.user_id == user_id).with_for_update()
        )
        wallet = result.scalar_one()
    return wallet


async def get_balance(session: AsyncSession, user_id: int) -> int:
    wallet = await get_or_create_wallet(session, user_id)
    return int(wallet.balance_toman)


async def _ledger_exists(session: AsyncSession, reference: str) -> bool:
    result = await session.execute(select(Transaction.id).where(Transaction.reference == reference))
    return result.scalar_one_or_none() is not None


async def apply(
    session: AsyncSession,
    *,
    user_id: int,
    amount_toman: int,
    kind: str,
    order_id: int | None = None,
    note: str | None = None,
    reference: str | None = None,
    allow_negative: bool = False,
) -> Transaction:
    """Apply a signed amount to a wallet and record it in the ledger.

    Positive ``amount_toman`` credits the wallet, negative debits it.
    """
    if amount_toman == 0:
        raise ValueError("amount must not be zero")
    if kind not in TransactionKind.ALL:
        raise ValueError(f"unknown transaction kind: {kind}")

    ref = reference or new_uuid()
    if await _ledger_exists(session, ref):
        raise DuplicateTransaction(reference=ref)

    wallet = await get_or_create_wallet(session, user_id)
    new_balance = int(wallet.balance_toman) + int(amount_toman)
    if new_balance < 0 and not allow_negative:
        raise InsufficientFunds(
            f"balance {wallet.balance_toman} is smaller than the required {abs(amount_toman)}"
        )

    wallet.balance_toman = new_balance
    wallet.updated_at = utcnow()

    entry = Transaction(
        wallet_id=wallet.id,
        user_id=user_id,
        amount_toman=int(amount_toman),
        kind=kind,
        order_id=order_id,
        reference=ref,
        note=note,
    )
    session.add(entry)
    try:
        await session.flush()
    except IntegrityError as exc:
        # The caller (``session_scope``) rolls the transaction back; the unique
        # constraint on ``reference`` is the last line of defence against a
        # double-applied operation.
        raise DuplicateTransaction(reference=ref) from exc
    return entry


async def credit(session: AsyncSession, **kwargs) -> Transaction:
    kwargs["amount_toman"] = abs(int(kwargs["amount_toman"]))
    return await apply(session, **kwargs)


async def debit(session: AsyncSession, **kwargs) -> Transaction:
    kwargs["amount_toman"] = -abs(int(kwargs["amount_toman"]))
    return await apply(session, **kwargs)


async def history(
    session: AsyncSession, user_id: int, *, limit: int = 20, offset: int = 0
) -> list[Transaction]:
    result = await session.execute(
        select(Transaction)
        .where(Transaction.user_id == user_id)
        .order_by(Transaction.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    return list(result.scalars().all())


async def sum_by_kind(session: AsyncSession, kind: str, *, since=None) -> int:
    stmt = select(func.coalesce(func.sum(Transaction.amount_toman), 0)).where(Transaction.kind == kind)
    if since is not None:
        stmt = stmt.where(Transaction.created_at >= since)
    result = await session.execute(stmt)
    return int(result.scalar() or 0)


async def ledger_total(session: AsyncSession, user_id: int) -> int:
    result = await session.execute(
        select(func.coalesce(func.sum(Transaction.amount_toman), 0)).where(
            Transaction.user_id == user_id
        )
    )
    return int(result.scalar() or 0)


__all__ = [
    "DuplicateTransaction",
    "InsufficientFunds",
    "apply",
    "credit",
    "debit",
    "get_balance",
    "get_or_create_wallet",
    "history",
    "ledger_total",
    "sum_by_kind",
]
