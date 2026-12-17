"""Recovery worker for orders that were interrupted mid-flight.

Safety rules:
* only one process runs recovery at a time (PostgreSQL advisory lock)
* an order in ``manual_review`` is NEVER auto-provisioned - it is only reported
* before any create call the panel is queried by username, so an interrupted
  provisioning is *adopted* instead of duplicated
* financial state is never changed here
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import Order, OrderStatus
from database.session import session_scope
from panels.panel_manager import PanelManager
from utils.logger import get_logger

from . import provisioning_service

log = get_logger(__name__)

# Advisory lock id for the recovery worker (arbitrary but stable).
RECOVERY_LOCK_ID = 761_229_001


@dataclass
class RecoveryReport:
    scanned: int = 0
    provisioned: int = 0
    adopted: int = 0
    failed: int = 0
    manual_review: int = 0
    blocked_manual: int = 0
    errors: list[str] = field(default_factory=list)

    def as_text(self) -> str:
        return (
            "گزارش بازیابی سفارش‌ها\n"
            f"بررسی‌شده: {self.scanned}\n"
            f"ساخته‌شده: {self.provisioned}\n"
            f"بازیابی‌شده: {self.adopted}\n"
            f"ناموفق: {self.failed}\n"
            f"نیازمند بررسی دستی: {self.blocked_manual}"
        )


async def recover_pending(
    panels: PanelManager,
    *,
    notify_admin=None,
    limit: int = 25,
) -> RecoveryReport:
    report = RecoveryReport()

    async with session_scope() as session:
        result = await session.execute(
            select(Order)
            .where(Order.status.in_(OrderStatus.RECOVERABLE))
            .order_by(Order.created_at.asc())
            .limit(limit)
        )
        orders = list(result.scalars().all())
        report.scanned = len(orders)
        ids = [o.id for o in orders]

    for order_id in ids:
        try:
            await _recover_one(order_id, panels, notify_admin, report)
        except Exception as exc:  # noqa: BLE001 - one bad order must not stop the loop
            log.exception("recovery failed for order id=%s", order_id)
            report.errors.append(f"order {order_id}: {type(exc).__name__}")

    if report.scanned:
        log.info(
            "recovery finished: scanned=%s created=%s adopted=%s failed=%s",
            report.scanned,
            report.provisioned,
            report.adopted,
            report.failed,
        )
    return report


async def _recover_one(order_id: int, panels, notify_admin, report: RecoveryReport) -> None:
    async with session_scope() as session:
        order = await session.get(Order, order_id)
        if order is None or order.status not in OrderStatus.RECOVERABLE:
            return

        if order.status == OrderStatus.MANUAL_REVIEW:
            # Ambiguous outcome: never act automatically, only surface it.
            report.blocked_manual += 1
            if notify_admin:
                await notify_admin(
                    f"🔎 سفارش {order.order_uuid} در وضعیت بررسی دستی است و به‌صورت خودکار اجرا نمی‌شود."
                )
            return

        result = await provisioning_service.provision_order(
            session, order, panels, notify_admin=notify_admin
        )
        if result.outcome in {"created", "already_completed"}:
            report.provisioned += 1
        elif result.outcome == "adopted":
            report.adopted += 1
        elif result.outcome == "failed":
            report.failed += 1
        else:
            report.blocked_manual += 1


async def retry_order(
    order_id: int, panels: PanelManager, *, notify_admin=None, force: bool = False
) -> provisioning_service.ProvisionResult:
    """Explicit, admin-triggered retry. ``force`` also re-tries manual_review."""
    async with session_scope() as session:
        order = await session.get(Order, order_id)
        if order is None:
            raise ValueError("order not found")
        if order.status == OrderStatus.MANUAL_REVIEW and not force:
            raise ValueError("order requires an explicit forced retry")
        if order.status == OrderStatus.COMPLETED:
            service = await provisioning_service._get_service(session, order)  # noqa: SLF001
            return provisioning_service.ProvisionResult(
                order=order, outcome="already_completed", service=service
            )
        if force and order.status == OrderStatus.MANUAL_REVIEW:
            # Allow the state machine to accept a manual_review -> provisioning hop.
            from database.repositories import order_repository

            await order_repository.transition(
                session, order, OrderStatus.PAID, reason="forced retry by admin", force=True
            )
        return await provisioning_service.provision_order(
            session, order, panels, notify_admin=notify_admin
        )


def is_due(last_run: float, interval_seconds: float) -> bool:
    return (time.time() - last_run) >= interval_seconds


__all__ = ["RECOVERY_LOCK_ID", "RecoveryReport", "is_due", "recover_pending", "retry_order"]
