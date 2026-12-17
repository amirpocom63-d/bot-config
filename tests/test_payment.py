"""Payment flow: manual invoices, admin approval and wallet checkout.

A callback or a duplicate approval must never credit the customer twice.
"""

from __future__ import annotations

import pytest

from database.models import OrderStatus, PaymentStatus
from database.repositories import wallet_repository
from payments.base import GatewayError, InvoiceRequest
from payments.gateway import build_gateway
from payments.manual import ManualGateway
from payments.payment_manager import PaymentError, PaymentManager
from services import purchase_service
from services.purchase_service import PurchaseError


async def _order(session, user, *, volume_gb: int = 5):
    order, quote = await purchase_service.start_order(
        session, user_id=user.id, service_type="tunnel", volume_gb=volume_gb, duration_days=30
    )
    return order


def test_build_gateway_returns_manual():
    gateway = build_gateway()
    assert isinstance(gateway, ManualGateway)
    assert gateway.name == "manual"


async def test_manual_invoice_never_marks_paid():
    gateway = ManualGateway()
    result = await gateway.create_invoice(
        InvoiceRequest(order_uuid="u", amount_toman=50_000, description="test")
    )
    assert result.status == "manual"
    assert result.external_id is None

    # A forged callback must be refused - manual payments need admin approval.
    verify = await gateway.verify({"status": "ok", "amount": 50_000})
    assert verify.ok is False


async def test_manual_invoice_requires_positive_amount():
    gateway = ManualGateway()
    with pytest.raises(GatewayError):
        await gateway.create_invoice(
            InvoiceRequest(order_uuid="u", amount_toman=0, description="test")
        )


async def test_request_manual_payment_moves_order_to_awaiting(session, user):
    order = await _order(session, user)
    manager = PaymentManager()

    payment = await purchase_service.request_manual_payment(session, order, manager)
    assert order.status == OrderStatus.AWAITING_PAYMENT
    assert payment.status == PaymentStatus.PENDING
    assert payment.amount_toman == order.total_toman

    # Issuing the invoice twice must not create a second payment row.
    again = await purchase_service.request_manual_payment(session, order, manager)
    assert again.id == payment.id


async def test_approve_manual_payment_pays_exactly_once(session, user):
    order = await _order(session, user)
    manager = PaymentManager()

    payment = await manager.approve_manual_payment(
        session, order=order, admin_telegram_id=999999999, receipt_file_id="AgACAgIA"
    )
    assert payment.status == PaymentStatus.VERIFIED
    assert order.status == OrderStatus.PAID
    assert order.paid_at is not None

    # Duplicate approval is a no-op, not a second payment.
    again = await manager.approve_manual_payment(
        session, order=order, admin_telegram_id=999999999, receipt_file_id="AgACAgIB"
    )
    assert again.id == payment.id
    assert again.receipt_file_id == "AgACAgIA"


async def test_approve_with_wrong_amount_is_refused(session, user):
    order = await _order(session, user)
    manager = PaymentManager()
    with pytest.raises(PaymentError):
        await manager.approve_manual_payment(
            session, order=order, admin_telegram_id=1, amount_toman=order.total_toman - 1
        )
    assert order.status == OrderStatus.PENDING


async def test_reject_payment_fails_the_order(session, user):
    order = await _order(session, user)
    manager = PaymentManager()
    payment = await manager.reject_manual_payment(
        session, order=order, admin_telegram_id=1, reason="receipt not readable"
    )
    assert payment.status == PaymentStatus.REJECTED
    assert order.status == OrderStatus.FAILED

    with pytest.raises(PaymentError):
        await manager.reject_manual_payment(session, order=order, admin_telegram_id=1, reason="x")


async def test_wallet_checkout_debits_and_marks_paid(session, user):
    order = await _order(session, user, volume_gb=2)
    await wallet_repository.credit(
        session,
        user_id=user.id,
        amount_toman=order.total_toman,
        kind="topup",
        reference=f"seed:{order.order_uuid}",
    )

    await purchase_service.pay_from_wallet(session, order)
    assert order.status == OrderStatus.PAID
    assert await wallet_service_balance(session, user.id) == 0

    # Paying the same order again must not debit a second time.
    await purchase_service.pay_from_wallet(session, order)
    assert await wallet_service_balance(session, user.id) == 0


async def test_wallet_checkout_requires_funds(session, user):
    order = await _order(session, user)
    with pytest.raises(PurchaseError, match="کافی نیست"):
        await purchase_service.pay_from_wallet(session, order)
    assert order.status == OrderStatus.PENDING


async def test_paid_order_cannot_be_cancelled(session, user):
    order = await _order(session, user)
    await wallet_repository.credit(
        session,
        user_id=user.id,
        amount_toman=order.total_toman,
        kind="topup",
        reference=f"seed:{order.order_uuid}",
    )
    await purchase_service.pay_from_wallet(session, order)

    with pytest.raises(PurchaseError):
        await purchase_service.cancel_order(session, order)


async def test_duplicate_order_uuid_is_impossible(session, user):
    first = await _order(session, user)
    second = await _order(session, user)
    assert first.order_uuid != second.order_uuid


async def wallet_service_balance(session, user_id: int) -> int:
    from services import wallet_service

    return await wallet_service.balance(session, user_id)
