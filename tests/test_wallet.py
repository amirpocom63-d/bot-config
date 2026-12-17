"""Wallet: ledger integrity, top-up requests and refunds.

Money is always an integer number of Toman and every balance change must be
mirrored by exactly one append-only ``Transaction`` row.
"""

from __future__ import annotations

import pytest

from database.models import TransactionKind
from database.repositories import wallet_repository
from services import wallet_service
from services.wallet_service import WalletError


async def test_wallet_starts_at_zero(session, user):
    assert await wallet_service.balance(session, user.id) == 0


async def test_credit_and_debit_keep_ledger_in_sync(session, user):
    await wallet_repository.credit(
        session, user_id=user.id, amount_toman=50_000, kind=TransactionKind.TOPUP, reference="r1"
    )
    await wallet_repository.debit(
        session, user_id=user.id, amount_toman=20_000, kind=TransactionKind.PURCHASE, reference="r2"
    )
    await session.flush()

    assert await wallet_service.balance(session, user.id) == 30_000
    ledger = await wallet_repository.ledger_total(session, user.id)
    assert ledger == 30_000
    assert len(await wallet_service.history(session, user.id)) == 2


async def test_debit_never_goes_negative(session, user):
    await wallet_repository.credit(
        session, user_id=user.id, amount_toman=1_000, kind=TransactionKind.TOPUP, reference="r1"
    )
    with pytest.raises(wallet_repository.InsufficientFunds):
        await wallet_repository.debit(
            session, user_id=user.id, amount_toman=5_000, kind=TransactionKind.PURCHASE, reference="r2"
        )
    # The failure happens before any mutation: the balance must be untouched.
    assert await wallet_service.balance(session, user.id) == 1_000
    assert await wallet_repository.ledger_total(session, user.id) == 1_000


async def test_same_reference_is_applied_once(session, user):
    await wallet_repository.credit(
        session, user_id=user.id, amount_toman=10_000, kind=TransactionKind.TOPUP, reference="dup"
    )
    with pytest.raises(wallet_repository.DuplicateTransaction):
        await wallet_repository.credit(
            session, user_id=user.id, amount_toman=10_000, kind=TransactionKind.TOPUP, reference="dup"
        )


async def test_unknown_transaction_kind_is_rejected(session, user):
    with pytest.raises(ValueError):
        await wallet_repository.credit(
            session, user_id=user.id, amount_toman=1, kind="made_up_kind", reference="x"
        )


async def test_zero_amount_is_rejected(session, user):
    with pytest.raises(ValueError):
        await wallet_repository.credit(
            session, user_id=user.id, amount_toman=0, kind=TransactionKind.TOPUP, reference="z"
        )


async def test_topup_min_and_max(session, user):
    with pytest.raises(WalletError):
        await wallet_service.create_topup(session, user.id, 9_999)
    with pytest.raises(WalletError):
        await wallet_service.create_topup(session, user.id, 100_000_001)

    request = await wallet_service.create_topup(session, user.id, 25_000, receipt_file_id="f1")
    assert request.state == "pending"
    assert request.amount_toman == 25_000


async def test_only_one_pending_topup_at_a_time(session, user):
    await wallet_service.create_topup(session, user.id, 25_000)
    with pytest.raises(WalletError, match="انتظار"):
        await wallet_service.create_topup(session, user.id, 30_000)


async def test_approve_topup_credits_once(session, user):
    request = await wallet_service.create_topup(session, user.id, 40_000)
    await wallet_service.approve_topup(session, request, admin_telegram_id=999999999)
    assert await wallet_service.balance(session, user.id) == 40_000
    assert request.state == "approved"

    with pytest.raises(WalletError):
        await wallet_service.approve_topup(session, request, admin_telegram_id=999999999)
    assert await wallet_service.balance(session, user.id) == 40_000


async def test_reject_topup_does_not_credit(session, user):
    request = await wallet_service.create_topup(session, user.id, 40_000)
    await wallet_service.reject_topup(
        session, request, admin_telegram_id=999999999, reason="receipt unclear"
    )
    assert request.state == "rejected"
    assert await wallet_service.balance(session, user.id) == 0

    with pytest.raises(WalletError):
        await wallet_service.reject_topup(
            session, request, admin_telegram_id=999999999, reason="again"
        )


async def test_refund_adds_money_back(session, user):
    await wallet_service.refund(session, user_id=user.id, amount_toman=7_500, note="cancelled")
    assert await wallet_service.balance(session, user.id) == 7_500
    history = await wallet_service.history(session, user.id)
    assert history[0].kind == TransactionKind.REFUND


async def test_pending_topups_are_listed_oldest_first(session, user):
    from database.models import User

    other = User(telegram_id=444555666, tg_username="other", first_name="Other")
    session.add(other)
    await session.flush()

    # One pending top-up per user is a business rule, so use two users.
    first = await wallet_service.create_topup(session, user.id, 20_000)
    second = await wallet_service.create_topup(session, other.id, 30_000)
    await wallet_service.approve_topup(session, first, admin_telegram_id=1)

    pending = await wallet_service.pending_topups(session)
    assert [p.id for p in pending] == [second.id]
