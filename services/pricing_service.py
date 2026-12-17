"""Pricing and invoice calculation.

Money is always an integer number of Toman. Volume is converted to bytes with
``pasarguard.Tools.gb`` (1024**3) so the panel limit, the invoice and the UI
all agree on the same unit.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from config import SERVICE_LABELS
from database import settings_repo
from database.models import DiscountCode, DiscountUsage, OrderStatus, utcnow
from utils.validators import ensure_aware, gb_to_bytes


class PricingError(ValueError):
    """Raised when a purchase request does not satisfy the configured rules."""


@dataclass(frozen=True)
class Quote:
    service_type: str
    volume_gb: int
    duration_days: int
    price_per_gb_toman: int
    subtotal_toman: int
    discount_toman: int
    total_toman: int
    discount_code: str | None = None

    @property
    def data_limit_bytes(self) -> int:
        return gb_to_bytes(self.volume_gb)

    @property
    def expire_at(self) -> datetime:
        return utcnow() + timedelta(days=self.duration_days)

    def as_dict(self) -> dict:
        return {
            "service_type": self.service_type,
            "volume_gb": self.volume_gb,
            "duration_days": self.duration_days,
            "price_per_gb_toman": self.price_per_gb_toman,
            "subtotal_toman": self.subtotal_toman,
            "discount_toman": self.discount_toman,
            "total_toman": self.total_toman,
            "discount_code": self.discount_code,
        }


async def validate_volume(session: AsyncSession, service_type: str, volume_gb: object) -> int:
    limits = await settings_repo.get_limits(session)
    try:
        volume = int(volume_gb)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise PricingError("حجم واردشده نامعتبر است") from exc
    if volume < limits["min_volume_gb"]:
        raise PricingError(f"حداقل حجم خرید {limits['min_volume_gb']} گیگابایت است")
    if volume > limits["max_volume_gb"]:
        raise PricingError(f"حداکثر حجم خرید {limits['max_volume_gb']} گیگابایت است")
    return volume


async def validate_duration(session: AsyncSession, duration_days: object) -> int:
    limits = await settings_repo.get_limits(session)
    try:
        duration = int(duration_days)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise PricingError("مدت اعتبار نامعتبر است") from exc
    if duration not in limits["durations"]:
        raise PricingError("مدت اعتبار انتخاب‌شده مجاز نیست")
    return duration


async def compute_discount(
    session: AsyncSession,
    *,
    code: str | None,
    user_id: int,
    service_type: str,
    subtotal_toman: int,
    order_id: int | None = None,
    apply: bool = False,
) -> tuple[int, DiscountCode | None]:
    """Return ``(discount_toman, discount_code)`` without mutating anything.

    When ``apply`` is True the usage row is written (used during finalisation,
    inside the order transaction).
    """
    if not code:
        return 0, None

    result = await session.execute(select(DiscountCode).where(DiscountCode.code == code.strip()))
    discount = result.scalar_one_or_none()
    if discount is None or not discount.is_active:
        raise PricingError("کد تخفیف معتبر نیست")

    now = utcnow()
    if discount.expires_at is not None and ensure_aware(discount.expires_at) <= now:
        raise PricingError("کد تخفیف منقضی شده است")
    if discount.max_uses is not None and discount.used_count >= discount.max_uses:
        raise PricingError("سقف استفاده از این کد تخفیم پر شده است")
    if discount.service_type and discount.service_type != service_type:
        raise PricingError("این کد تخفیف برای این نوع سرویس قابل استفاده نیست")

    if apply and order_id is not None:
        replay = await session.execute(
            select(DiscountUsage).where(
                DiscountUsage.discount_code_id == discount.id, DiscountUsage.order_id == order_id
            )
        )
        existing = replay.scalar_one_or_none()
        if existing is not None:
            return int(existing.amount_toman), discount

    used_by_user = await session.execute(
        select(func.count())
        .select_from(DiscountUsage)
        .where(DiscountUsage.discount_code_id == discount.id, DiscountUsage.user_id == user_id)
    )
    if int(used_by_user.scalar() or 0) >= discount.per_user_limit:
        raise PricingError("شما قبلاً از این کد تخفیف استفاده کرده‌اید")

    if discount.kind == "percent":
        amount = int(subtotal_toman * discount.value / 100)
    elif discount.kind == "fixed":
        amount = int(discount.value)
    else:
        raise PricingError("نوع کد تخفیف نامعتبر است")

    amount = max(0, min(amount, subtotal_toman))

    if apply:
        if order_id is None:
            raise PricingError("برای ثبت کد تخفیف شناسه سفارش لازم است")
        already = await session.execute(
            select(DiscountUsage.id).where(
                DiscountUsage.discount_code_id == discount.id, DiscountUsage.order_id == order_id
            )
        )
        if already.scalar_one_or_none() is None:
            session.add(
                DiscountUsage(
                    discount_code_id=discount.id,
                    user_id=user_id,
                    order_id=order_id,
                    amount_toman=amount,
                )
            )
            discount.used_count += 1
            await session.flush()

    return amount, discount


async def quote(
    session: AsyncSession,
    *,
    service_type: str,
    volume_gb: int,
    duration_days: int,
    discount_code: str | None = None,
    user_id: int = 0,
) -> Quote:
    if service_type not in SERVICE_LABELS:
        raise PricingError("نوع سرویس نامعتبر است")

    price_per_gb = await settings_repo.get_price_per_gb(session, service_type)
    subtotal = int(price_per_gb * volume_gb)
    discount_amount, _ = await compute_discount(
        session,
        code=discount_code,
        user_id=user_id,
        service_type=service_type,
        subtotal_toman=subtotal,
    )
    total = max(0, subtotal - discount_amount)
    return Quote(
        service_type=service_type,
        volume_gb=volume_gb,
        duration_days=duration_days,
        price_per_gb_toman=price_per_gb,
        subtotal_toman=subtotal,
        discount_toman=discount_amount,
        total_toman=total,
        discount_code=discount_code.strip() if discount_code else None,
    )


async def renewal_quote(
    session: AsyncSession,
    *,
    service_type: str,
    extra_gb: int = 0,
    extra_days: int = 0,
    discount_code: str | None = None,
    user_id: int = 0,
) -> Quote:
    """Price for extending an existing subscription.

    Volume uses the per-GB tariff; time uses the per-day tariff. A per-day
    price of 0 means "not configured" and must not be sold.
    """
    if extra_gb < 0 or extra_days < 0:
        raise PricingError("مقدار تمدید نامعتبر است")
    if extra_gb == 0 and extra_days == 0:
        raise PricingError("حداقل یکی از حجم یا مدت باید بیشتر از صفر باشد")

    price_per_gb = await settings_repo.get_price_per_gb(session, service_type)
    price_per_day = await settings_repo.get_price_per_day(session, service_type)
    if extra_days > 0 and price_per_day <= 0:
        raise PricingError("تعرفه تمدید زمانی هنوز تنظیم نشده است")

    subtotal = int(price_per_gb * extra_gb + price_per_day * extra_days)
    if subtotal <= 0:
        raise PricingError("مبلغ تمدید نامعتبر است")

    discount_amount, _ = await compute_discount(
        session,
        code=discount_code,
        user_id=user_id,
        service_type=service_type,
        subtotal_toman=subtotal,
    )
    total = max(0, subtotal - discount_amount)
    return Quote(
        service_type=service_type,
        volume_gb=extra_gb,
        duration_days=extra_days,
        price_per_gb_toman=price_per_gb,
        subtotal_toman=subtotal,
        discount_toman=discount_amount,
        total_toman=total,
        discount_code=discount_code.strip() if discount_code else None,
    )


async def completed_orders_stats(session: AsyncSession) -> tuple[int, int]:
    """Return ``(completed_order_count, revenue_toman)`` over all time."""
    from database.models import Order

    row = await session.execute(
        select(func.count(Order.id), func.coalesce(func.sum(Order.total_toman), 0)).where(
            Order.status == OrderStatus.COMPLETED
        )
    )
    count, total = row.one()
    return int(count or 0), int(total or 0)


__all__ = [
    "PricingError",
    "Quote",
    "completed_orders_stats",
    "compute_discount",
    "quote",
    "renewal_quote",
    "validate_duration",
    "validate_volume",
]
