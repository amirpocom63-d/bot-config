"""Payment orchestration.

Rules:
* A callback alone never proves payment - ``verify()`` must return ``ok=True``
  and the amount must match the order total.
* Verifying twice is harmless (idempotent): the second call reports success
  without touching the wallet again.
* Orders and payments are transitioned through the state machine in
  ``order_repository``; a conflicting transition raises instead of silently
  overwriting history.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from config import settings
from database.models import Order, OrderStatus, Payment, PaymentStatus, utcnow
from database.repositories import order_repository
from utils.logger import get_logger
from utils.security import verify_signature

from .base import BaseGateway, GatewayError, InvoiceRequest, InvoiceResult, VerifyResult
from .gateway import build_gateway

log = get_logger(__name__)


class PaymentError(RuntimeError):
    pass


class PaymentManager:
    def __init__(self, gateway: BaseGateway | None = None):
        self.gateway = gateway or build_gateway()

    # ------------------------------------------------------------------ #
    async def create_payment(self, session: AsyncSession, order: Order) -> Payment:
        """Attach a pending payment row to an order (idempotent per order)."""
        return await self._payment_for(session, order)

    async def create_invoice(self, order: Order) -> InvoiceResult:
        request = InvoiceRequest(
            order_uuid=order.order_uuid,
            amount_toman=order.total_toman,
            description=f"Order {order.order_uuid} - {order.volume_gb}GB",
        )
        return await self.gateway.create_invoice(request)

    # ------------------------------------------------------------------ #
    # Manual approval
    # ------------------------------------------------------------------ #
    async def approve_manual_payment(
        self,
        session: AsyncSession,
        *,
        order: Order,
        admin_telegram_id: int,
        receipt_file_id: str | None = None,
        amount_toman: int | None = None,
    ) -> Payment:
        """Approve a manual receipt and mark the order paid exactly once."""
        if order.status == OrderStatus.PAID:
            payment = await self._payment_for(session, order)
            return payment
        if order.status not in (OrderStatus.PENDING, OrderStatus.AWAITING_PAYMENT, OrderStatus.MANUAL_REVIEW):
            raise PaymentError(f"order is in state {order.status} and cannot be paid")

        if amount_toman is not None and int(amount_toman) != order.total_toman:
            raise PaymentError(
                f"declared amount {amount_toman} does not match order total {order.total_toman}"
            )

        payment = await self._payment_for(session, order)
        if payment.status == PaymentStatus.VERIFIED:
            return payment

        payment.status = PaymentStatus.VERIFIED
        payment.receipt_file_id = receipt_file_id
        payment.verified_by = admin_telegram_id
        payment.verified_at = utcnow()
        await session.flush()

        await order_repository.transition(session, order, OrderStatus.PAID, reason="manual receipt approved")
        log.info("payment approved for order %s by admin %s", order.order_uuid, admin_telegram_id)
        return payment

    async def reject_manual_payment(
        self,
        session: AsyncSession,
        *,
        order: Order,
        admin_telegram_id: int,
        reason: str,
    ) -> Payment:
        payment = await self._payment_for(session, order)
        if payment.status == PaymentStatus.VERIFIED:
            raise PaymentError("an already verified payment cannot be rejected")
        if payment.status == PaymentStatus.REJECTED:
            raise PaymentError("this payment has already been rejected")
        payment.status = PaymentStatus.REJECTED
        payment.reject_reason = reason
        payment.verified_by = admin_telegram_id
        payment.verified_at = utcnow()
        await session.flush()
        if order.status in (OrderStatus.PENDING, OrderStatus.AWAITING_PAYMENT):
            await order_repository.transition(
                session, order, OrderStatus.FAILED, reason=f"payment rejected: {reason}"
            )
        return payment

    # ------------------------------------------------------------------ #
    # Online callback / server-to-server verification
    # ------------------------------------------------------------------ #
    def validate_callback_signature(self, payload: str, signature: str) -> bool:
        """Callbacks are only accepted when they carry a valid HMAC signature."""
        return verify_signature(payload, signature, settings.payment_api_key)

    async def verify_callback(self, params: dict[str, Any]) -> VerifyResult:
        result = await self.gateway.verify(params)
        if not result.ok:
            log.warning("payment verification failed: %s", result.reason)
        return result

    async def mark_verified(
        self,
        session: AsyncSession,
        *,
        order: Order,
        external_id: str | None,
        authority: str | None,
        amount_toman: int | None,
    ) -> Payment:
        """Apply a successful verification to an order (idempotent)."""
        if amount_toman is not None and int(amount_toman) != order.total_toman:
            raise PaymentError(
                f"provider reported {amount_toman} but the order costs {order.total_toman}"
            )

        payment = await self._payment_for(session, order)
        if payment.status == PaymentStatus.VERIFIED:
            # Duplicate callback: report success without any further effect.
            return payment

        payment.status = PaymentStatus.VERIFIED
        payment.external_id = external_id
        payment.authority = authority
        payment.verified_at = utcnow()
        await session.flush()

        if order.status in (OrderStatus.PENDING, OrderStatus.AWAITING_PAYMENT, OrderStatus.MANUAL_REVIEW):
            await order_repository.transition(session, order, OrderStatus.PAID, reason="provider verified")
        return payment

    # ------------------------------------------------------------------ #
    async def _payment_for(self, session: AsyncSession, order: Order) -> Payment:
        """Return the relevant payment row for an order, creating one if needed.

        Preference order: verified > pending > newest. This keeps duplicate
        callbacks harmless and guarantees at most one verified payment per
        order.
        """
        result = await session.execute(
            select(Payment)
            .where(Payment.order_id == order.id)
            .order_by(Payment.created_at.asc())
        )
        rows = list(result.scalars().all())
        for payment in rows:
            if payment.status == PaymentStatus.VERIFIED:
                return payment
        for payment in rows:
            if payment.status == PaymentStatus.PENDING:
                return payment
        if rows:
            return rows[-1]

        payment = Payment(
            order_id=order.id,
            provider=self.gateway.name,
            amount_toman=order.total_toman,
            status=PaymentStatus.PENDING,
        )
        session.add(payment)
        await session.flush()
        return payment


__all__ = ["PaymentError", "PaymentManager"]
