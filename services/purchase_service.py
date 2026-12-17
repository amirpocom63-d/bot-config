"""Order lifecycle: create -> pay -> (provisioning handled elsewhere)."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from config import SERVICE_LABELS
from database.models import Order, OrderStatus, Payment, TransactionKind, utcnow
from database.repositories import order_repository, wallet_repository
from payments.payment_manager import PaymentManager
from utils.logger import get_logger

from . import pricing_service
from .pricing_service import PricingError, Quote

log = get_logger(__name__)


class PurchaseError(RuntimeError):
    pass


async def start_order(
    session: AsyncSession,
    *,
    user_id: int,
    service_type: str,
    volume_gb: int,
    duration_days: int,
    discount_code: str | None = None,
) -> tuple[Order, Quote]:
    """Create a pending order with an applied discount (one row, one uuid)."""
    quote = await pricing_service.quote(
        session,
        service_type=service_type,
        volume_gb=volume_gb,
        duration_days=duration_days,
        discount_code=discount_code,
        user_id=user_id,
    )

    order = await order_repository.create(
        session,
        user_id=user_id,
        service_type=service_type,
        volume_gb=volume_gb,
        duration_days=duration_days,
        price_per_gb_toman=quote.price_per_gb_toman,
        subtotal_toman=quote.subtotal_toman,
        discount_toman=quote.discount_toman,
        total_toman=quote.total_toman,
        status=OrderStatus.PENDING,
        panel=service_type,
        expire_at=utcnow() + timedelta(days=duration_days),
    )

    # Persist the discount usage now (unique per order, so double application
    # is impossible even if the handler runs twice).
    if discount_code:
        try:
            await pricing_service.compute_discount(
                session,
                code=discount_code,
                user_id=user_id,
                service_type=service_type,
                subtotal_toman=quote.subtotal_toman,
                order_id=order.id,
                apply=True,
            )
        except PricingError:
            # The code became invalid between quoting and finalising: keep the
            # order, drop the discount so the user is not overcharged/undercharged.
            order.discount_toman = 0
            order.total_toman = order.subtotal_toman
            await session.flush()

    return order, quote


async def start_renewal_order(
    session: AsyncSession,
    *,
    user_id: int,
    service_id: int,
    service_type: str,
    extra_gb: int = 0,
    extra_days: int = 0,
    discount_code: str | None = None,
) -> tuple[Order, Quote]:
    """Create a pending order that will *extend* an existing panel user."""
    quote = await pricing_service.renewal_quote(
        session,
        service_type=service_type,
        extra_gb=extra_gb,
        extra_days=extra_days,
        discount_code=discount_code,
        user_id=user_id,
    )
    order = await order_repository.create(
        session,
        user_id=user_id,
        service_type=service_type,
        volume_gb=extra_gb,
        duration_days=extra_days,
        price_per_gb_toman=quote.price_per_gb_toman,
        subtotal_toman=quote.subtotal_toman,
        discount_toman=quote.discount_toman,
        total_toman=quote.total_toman,
        status=OrderStatus.PENDING,
        panel=service_type,
        is_renewal=True,
        service_id=service_id,
        renew_days=extra_days,
        expire_at=None,
    )
    if discount_code:
        try:
            await pricing_service.compute_discount(
                session,
                code=discount_code,
                user_id=user_id,
                service_type=service_type,
                subtotal_toman=quote.subtotal_toman,
                order_id=order.id,
                apply=True,
            )
        except PricingError:
            order.discount_toman = 0
            order.total_toman = order.subtotal_toman
            await session.flush()
    return order, quote


async def pay_from_wallet(session: AsyncSession, order: Order, *, reference: str | None = None) -> Order:
    """Pay an order from the wallet balance (atomic, ledger-backed)."""
    if order.status == OrderStatus.PAID:
        return order
    if order.status not in (OrderStatus.PENDING, OrderStatus.AWAITING_PAYMENT):
        raise PurchaseError(f"order {order.order_uuid} cannot be paid from wallet in state {order.status}")

    try:
        await wallet_repository.debit(
            session,
            user_id=order.user_id,
            amount_toman=order.total_toman,
            kind=TransactionKind.PURCHASE,
            order_id=order.id,
            note=f"order {order.order_uuid}",
            reference=reference or f"order:{order.order_uuid}",
        )
    except wallet_repository.InsufficientFunds as exc:
        raise PurchaseError("موجودی کیف پول کافی نیست") from exc
    except wallet_repository.DuplicateTransaction:
        # The same order was already paid through the wallet: treat as paid.
        log.info("order %s already debited", order.order_uuid)

    from sqlalchemy import select

    from database.models import Payment as PaymentRow
    from database.models import PaymentStatus

    already_verified = await session.execute(
        select(PaymentRow.id)
        .where(PaymentRow.order_id == order.id, PaymentRow.status == PaymentStatus.VERIFIED)
        .limit(1)
    )
    if already_verified.scalar_one_or_none() is None:
        session.add(
            PaymentRow(
                order_id=order.id,
                provider="wallet",
                amount_toman=order.total_toman,
                status=PaymentStatus.VERIFIED,
                verified_at=utcnow(),
            )
        )
        await session.flush()

    await order_repository.transition(session, order, OrderStatus.PAID, reason="paid from wallet")
    return order


async def request_manual_payment(
    session: AsyncSession, order: Order, payment_manager: PaymentManager
) -> Payment:
    """Move an order to ``awaiting_payment`` and register a pending payment."""
    if order.status == OrderStatus.PAID:
        raise PurchaseError("این سفارش قبلاً پرداخت شده است")
    if order.status not in (OrderStatus.PENDING, OrderStatus.AWAITING_PAYMENT):
        raise PurchaseError(f"order {order.order_uuid} is in state {order.status}")

    payment = await payment_manager.create_payment(session, order)
    if order.status == OrderStatus.PENDING:
        await order_repository.transition(
            session, order, OrderStatus.AWAITING_PAYMENT, reason="manual invoice issued"
        )
    return payment


async def cancel_order(session: AsyncSession, order: Order, reason: str = "cancelled by user") -> Order:
    if order.status in (OrderStatus.PAID, OrderStatus.PROVISIONING, OrderStatus.COMPLETED):
        raise PurchaseError("سفارش پرداخت‌شده قابل لغو نیست")
    return await order_repository.transition(session, order, OrderStatus.FAILED, reason=reason)


def describe_quote(order: Order) -> str:
    lines = [
        f"نوع سرویس: <b>{SERVICE_LABELS.get(order.service_type, order.service_type)}</b>",
        f"حجم: <b>{order.volume_gb} GB</b>",
        f"مدت اعتبار: <b>{order.duration_days} روز</b>",
        f"قیمت هر گیگ: <b>{order.price_per_gb_toman:,} تومان</b>",
        f"جمع: <b>{order.subtotal_toman:,} تومان</b>",
    ]
    if order.discount_toman:
        lines.append(f"تخفیف: <b>{order.discount_toman:,} تومان</b>")
    lines.append(f"مبلغ نهایی: <b>{order.total_toman:,} تومان</b>")
    lines.append(f"شناسه سفارش: <code>{order.order_uuid}</code>")
    return "\n".join(lines)


__all__ = [
    "PurchaseError",
    "cancel_order",
    "describe_quote",
    "pay_from_wallet",
    "request_manual_payment",
    "start_order",
    "start_renewal_order",
]
