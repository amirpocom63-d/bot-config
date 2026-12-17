"""Order repository: creation, lookup and guarded status transitions."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import Order, OrderStatus, utcnow

ALLOWED_TRANSITIONS: dict[str, tuple[str, ...]] = {
    # PENDING -> PAID is the wallet checkout path (paid instantly, no receipt step).
    OrderStatus.PENDING: (
        OrderStatus.AWAITING_PAYMENT,
        OrderStatus.PAID,
        OrderStatus.FAILED,
        OrderStatus.MANUAL_REVIEW,
    ),
    OrderStatus.AWAITING_PAYMENT: (
        OrderStatus.PAID,
        OrderStatus.FAILED,
        OrderStatus.MANUAL_REVIEW,
        OrderStatus.REFUNDED,
    ),
    OrderStatus.PAID: (
        OrderStatus.PROVISIONING,
        OrderStatus.COMPLETED,
        OrderStatus.FAILED,
        OrderStatus.MANUAL_REVIEW,
    ),
    OrderStatus.PROVISIONING: (
        OrderStatus.COMPLETED,
        OrderStatus.FAILED,
        OrderStatus.MANUAL_REVIEW,
    ),
    OrderStatus.COMPLETED: (OrderStatus.REFUNDED,),
    OrderStatus.FAILED: (OrderStatus.PAID, OrderStatus.PROVISIONING, OrderStatus.MANUAL_REVIEW),
    OrderStatus.MANUAL_REVIEW: (
        OrderStatus.PROVISIONING,
        OrderStatus.COMPLETED,
        OrderStatus.FAILED,
        OrderStatus.REFUNDED,
    ),
    OrderStatus.REFUNDED: (),
}


class InvalidTransition(RuntimeError):
    pass


async def create(session: AsyncSession, **kwargs) -> Order:
    # Callers still talk in GB; the column stores MB (exact for sub-GB offers).
    volume_gb = kwargs.pop("volume_gb", None)
    if volume_gb is not None and "volume_mb" not in kwargs:
        kwargs["volume_mb"] = int(round(float(volume_gb) * 1024))
    order = Order(**kwargs)
    session.add(order)
    await session.flush()
    return order


async def get_by_uuid(session: AsyncSession, order_uuid: str) -> Order | None:
    result = await session.execute(select(Order).where(Order.order_uuid == order_uuid))
    return result.scalar_one_or_none()


async def get_by_id(session: AsyncSession, order_id: int) -> Order | None:
    result = await session.execute(select(Order).where(Order.id == order_id))
    return result.scalar_one_or_none()


async def get_for_update(session: AsyncSession, order_id: int) -> Order | None:
    """Lock a single order row so concurrent workers cannot race on it."""
    result = await session.execute(
        select(Order).where(Order.id == order_id).with_for_update()
    )
    return result.scalar_one_or_none()


async def transition(
    session: AsyncSession,
    order: Order,
    new_status: str,
    *,
    reason: str | None = None,
    force: bool = False,
) -> Order:
    """Move an order to ``new_status`` if the state machine allows it."""
    if new_status not in OrderStatus.ALL:
        raise InvalidTransition(f"unknown status: {new_status}")
    if order.status == new_status:
        return order
    if not force and new_status not in ALLOWED_TRANSITIONS.get(order.status, ()):
        raise InvalidTransition(f"{order.status} -> {new_status} is not allowed")

    order.status = new_status
    if reason is not None:
        order.status_reason = reason
    order.updated_at = utcnow()

    if new_status == OrderStatus.PAID and order.paid_at is None:
        order.paid_at = utcnow()
    if new_status == OrderStatus.COMPLETED:
        order.provisioned_at = utcnow()
    await session.flush()
    return order


async def list_by_user(
    session: AsyncSession, user_id: int, *, limit: int = 20, offset: int = 0
) -> list[Order]:
    result = await session.execute(
        select(Order)
        .where(Order.user_id == user_id)
        .order_by(Order.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    return list(result.scalars().all())


async def list_by_status(session: AsyncSession, statuses: tuple[str, ...], *, limit: int = 100) -> list[Order]:
    result = await session.execute(
        select(Order)
        .where(Order.status.in_(statuses))
        .order_by(Order.created_at.asc())
        .limit(limit)
    )
    return list(result.scalars().all())


async def count_by_status(session: AsyncSession, statuses: tuple[str, ...]) -> int:
    from sqlalchemy import func

    result = await session.execute(
        select(func.count()).select_from(Order).where(Order.status.in_(statuses))
    )
    return int(result.scalar() or 0)


async def sales_since(session: AsyncSession, since: datetime) -> tuple[int, int]:
    """Return ``(order_count, revenue_toman)`` for completed orders since ``since``."""
    from sqlalchemy import func

    row = await session.execute(
        select(func.count(Order.id), func.coalesce(func.sum(Order.total_toman), 0))
        .where(Order.status == OrderStatus.COMPLETED)
        .where(Order.created_at >= since)
    )
    count, total = row.one()
    return int(count or 0), int(total or 0)


async def find_provisionable_by_username(
    session: AsyncSession, panel_username: str
) -> Order | None:
    result = await session.execute(
        select(Order)
        .where(Order.panel_username == panel_username)
        .order_by(Order.created_at.desc())
        .limit(1)
    )
    return result.scalar_one_or_none()


__all__ = [
    "ALLOWED_TRANSITIONS",
    "InvalidTransition",
    "count_by_status",
    "create",
    "find_provisionable_by_username",
    "get_by_id",
    "get_by_uuid",
    "get_for_update",
    "list_by_status",
    "list_by_user",
    "sales_since",
    "transition",
]
