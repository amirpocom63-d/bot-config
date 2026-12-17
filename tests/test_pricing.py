"""Pricing: tariffs, discounts, limits and renewal rules.

Every amount is an integer number of Toman. Nothing here touches a network.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select

from database.models import DiscountCode, DiscountUsage, utcnow
from services import pricing_service
from services.pricing_service import PricingError


async def test_tunnel_tariff_is_10000_per_gb(session):
    quote = await pricing_service.quote(
        session, service_type="tunnel", volume_gb=5, duration_days=30
    )
    assert quote.price_per_gb_toman == 10_000
    assert quote.subtotal_toman == 50_000
    assert quote.discount_toman == 0
    assert quote.total_toman == 50_000
    assert quote.data_limit_bytes == 5 * 1024**3
    assert quote.as_dict()["total_toman"] == 50_000


async def test_direct_tariff_is_4000_per_gb(session):
    quote = await pricing_service.quote(
        session, service_type="direct", volume_gb=10, duration_days=60
    )
    assert quote.price_per_gb_toman == 4_000
    assert quote.total_toman == 40_000


async def test_unknown_service_type_is_rejected(session):
    with pytest.raises(PricingError):
        await pricing_service.quote(session, service_type="satellite", volume_gb=1, duration_days=30)


async def test_percent_discount_is_applied(session, user):
    session.add(DiscountCode(code="HALF", kind="percent", value=50, per_user_limit=5))
    await session.flush()

    quote = await pricing_service.quote(
        session,
        service_type="tunnel",
        volume_gb=10,
        duration_days=30,
        discount_code="HALF",
        user_id=user.id,
    )
    assert quote.subtotal_toman == 100_000
    assert quote.discount_toman == 50_000
    assert quote.total_toman == 50_000


async def test_fixed_discount_cannot_exceed_subtotal(session, user):
    session.add(DiscountCode(code="BIG", kind="fixed", value=999_999, per_user_limit=5))
    await session.flush()

    quote = await pricing_service.quote(
        session,
        service_type="direct",
        volume_gb=1,
        duration_days=30,
        discount_code="BIG",
        user_id=user.id,
    )
    assert quote.discount_toman == quote.subtotal_toman
    assert quote.total_toman == 0


async def test_unknown_or_inactive_code_is_rejected(session, user):
    with pytest.raises(PricingError):
        await pricing_service.quote(
            session, service_type="tunnel", volume_gb=1, duration_days=30,
            discount_code="NOPE", user_id=user.id,
        )

    session.add(DiscountCode(code="OFF", kind="percent", value=10, is_active=False))
    await session.flush()
    with pytest.raises(PricingError):
        await pricing_service.quote(
            session, service_type="tunnel", volume_gb=1, duration_days=30,
            discount_code="OFF", user_id=user.id,
        )


async def test_expired_code_is_rejected(session, user):
    session.add(
        DiscountCode(
            code="OLD",
            kind="percent",
            value=10,
            expires_at=utcnow() - timedelta(days=1),
        )
    )
    await session.flush()
    with pytest.raises(PricingError):
        await pricing_service.quote(
            session, service_type="tunnel", volume_gb=1, duration_days=30,
            discount_code="OLD", user_id=user.id,
        )


async def test_per_user_limit_is_enforced(session, user):
    from database.repositories import order_repository

    code = DiscountCode(code="ONCE", kind="percent", value=100, per_user_limit=1)
    session.add(code)
    await session.flush()
    order = await order_repository.create(
        session,
        user_id=user.id,
        service_type="tunnel",
        volume_gb=1,
        duration_days=30,
        price_per_gb_toman=10_000,
        subtotal_toman=10_000,
        discount_toman=0,
        total_toman=10_000,
        status="pending",
        panel="tunnel",
    )
    session.add(
        DiscountUsage(discount_code_id=code.id, user_id=user.id, order_id=order.id, amount_toman=1000)
    )
    await session.flush()

    with pytest.raises(PricingError):
        await pricing_service.compute_discount(
            session,
            code="ONCE",
            user_id=user.id,
            service_type="tunnel",
            subtotal_toman=10_000,
        )


async def test_max_uses_is_enforced(session, user):
    session.add(DiscountCode(code="LIMITED", kind="percent", value=10, max_uses=2, used_count=2))
    await session.flush()
    with pytest.raises(PricingError):
        await pricing_service.compute_discount(
            session, code="LIMITED", user_id=user.id, service_type="tunnel", subtotal_toman=1000
        )


async def test_code_scoped_to_service_type(session, user):
    session.add(DiscountCode(code="ONLYDIRECT", kind="percent", value=10, service_type="direct"))
    await session.flush()
    with pytest.raises(PricingError):
        await pricing_service.compute_discount(
            session, code="ONLYDIRECT", user_id=user.id, service_type="tunnel", subtotal_toman=1000
        )


async def test_apply_writes_usage_exactly_once(session, user):
    from database.repositories import order_repository

    code = DiscountCode(code="APPLY", kind="percent", value=20)
    session.add(code)
    await session.flush()
    order = await order_repository.create(
        session,
        user_id=user.id,
        service_type="tunnel",
        volume_gb=5,
        duration_days=30,
        price_per_gb_toman=10_000,
        subtotal_toman=50_000,
        discount_toman=10_000,
        total_toman=40_000,
        status="pending",
        panel="tunnel",
    )

    amount, _ = await pricing_service.compute_discount(
        session,
        code="APPLY",
        user_id=user.id,
        service_type="tunnel",
        subtotal_toman=50_000,
        order_id=order.id,
        apply=True,
    )
    assert amount == 10_000

    # Applying the same order again must not create a second usage row.
    await pricing_service.compute_discount(
        session,
        code="APPLY",
        user_id=user.id,
        service_type="tunnel",
        subtotal_toman=50_000,
        order_id=order.id,
        apply=True,
    )
    await session.flush()

    rows = (
        await session.execute(select(DiscountUsage).where(DiscountUsage.order_id == order.id))
    ).scalars().all()
    assert len(rows) == 1

    refreshed = await session.get(DiscountCode, code.id)
    assert refreshed.used_count == 1

    # Applying without an order id must refuse rather than silently skip.
    with pytest.raises(PricingError):
        await pricing_service.compute_discount(
            session,
            code="APPLY",
            user_id=user.id,
            service_type="tunnel",
            subtotal_toman=50_000,
            apply=True,
        )


async def test_volume_and_duration_validation(session):
    assert await pricing_service.validate_volume(session, "tunnel", "5") == 5
    with pytest.raises(PricingError):
        await pricing_service.validate_volume(session, "tunnel", 0)
    with pytest.raises(PricingError):
        await pricing_service.validate_volume(session, "tunnel", 10_000)
    with pytest.raises(PricingError):
        await pricing_service.validate_volume(session, "tunnel", "abc")

    assert await pricing_service.validate_duration(session, 30) == 30
    with pytest.raises(PricingError):
        await pricing_service.validate_duration(session, 45)


async def test_renewal_requires_a_configured_day_price(session):
    # Per-day tariffs default to 0 = "not configured" and must not be sold.
    with pytest.raises(PricingError, match="تنظیم نشده"):
        await pricing_service.renewal_quote(
            session, service_type="tunnel", extra_gb=0, extra_days=30
        )


async def test_renewal_by_volume_only_uses_per_gb_price(session):
    quote = await pricing_service.renewal_quote(
        session, service_type="tunnel", extra_gb=2, extra_days=0
    )
    assert quote.total_toman == 20_000


async def test_renewal_rejects_zero_everything(session):
    with pytest.raises(PricingError):
        await pricing_service.renewal_quote(
            session, service_type="tunnel", extra_gb=0, extra_days=0
        )
    with pytest.raises(PricingError):
        await pricing_service.renewal_quote(
            session, service_type="tunnel", extra_gb=-1, extra_days=0
        )


async def test_admin_can_override_price_in_database(session):
    from database import settings_repo

    assert await settings_repo.get_price_per_gb(session, "tunnel") == 10_000
    await settings_repo.set_price_per_gb(session, "tunnel", 12_500)
    assert await settings_repo.get_price_per_gb(session, "tunnel") == 12_500

    quote = await pricing_service.quote(
        session, service_type="tunnel", volume_gb=2, duration_days=30
    )
    assert quote.total_toman == 25_000
