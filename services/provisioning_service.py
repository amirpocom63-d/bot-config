"""Provisioning: create (and renew) users on the correct PasarGuard panel.

Idempotency rules implemented here (see master prompt §9):
* the order row is locked before any panel call
* a generated username is persisted on the order *before* the panel call, so a
  retry can look the user up instead of creating a second one
* a timeout / 5xx is treated as AMBIGUOUS: the panel is queried by username
  before anything else is created; if the outcome cannot be proven the order
  becomes ``manual_review`` and the admin is notified
* success is only reported after the panel really returned a user
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Awaitable, Callable

from pasarguard import UserCreate, UserModify, UserStatusCreate
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from config import SERVICE_LABELS
from database.models import Order, OrderStatus, PanelLog, Service, ServiceStatus, utcnow
from database.repositories import order_repository
from panels.base_client import BasePanelClient
from panels.exceptions import PanelConflict, PanelError, PanelSDKError
from panels.panel_manager import PanelManager
from utils.logger import get_logger
from utils.security import encrypt, random_username
from utils.validators import gb_to_bytes, mb_to_bytes

log = get_logger(__name__)

NotifyFn = Callable[[str], Awaitable[None]]


@dataclass
class ProvisionResult:
    order: Order
    outcome: str  # created | already_completed | adopted | failed | manual_review
    service: Service | None = None
    message: str = ""

    @property
    def ok(self) -> bool:
        return self.outcome in {"created", "already_completed", "adopted"}


class ProvisioningError(RuntimeError):
    pass


def _panel_log(session: AsyncSession, panel: str, event: str, message: str, level: str = "info") -> None:
    session.add(PanelLog(panel=panel, level=level, event=event, message=message[:2000]))


async def _get_service(session: AsyncSession, order: Order) -> Service | None:
    result = await session.execute(select(Service).where(Service.order_id == order.id))
    return result.scalar_one_or_none()


async def _adopt_existing(
    session: AsyncSession,
    order: Order,
    client: BasePanelClient,
    username: str,
) -> Service:
    """Persist a user that already exists on the panel as this order's service."""
    user = await client.get_user(username)
    if user is None:
        raise ProvisioningError(f"panel user {username} not found while adopting")

    expire = user.expire
    expire_at: datetime | None = None
    if isinstance(expire, (int, float)):
        expire_at = datetime.fromtimestamp(float(expire), tz=timezone.utc)
    elif isinstance(expire, datetime):
        expire_at = expire if expire.tzinfo else expire.replace(tzinfo=timezone.utc)

    service = await _get_service(session, order)
    if service is None:
        service = Service(
            user_id=order.user_id,
            order_id=order.id,
            panel=order.panel or client.service_type,
            panel_username=username,
            initial_volume_bytes=mb_to_bytes(order.volume_mb),
        )
        session.add(service)
    service.panel_user_id = int(user.id)
    service.data_limit_bytes = user.data_limit
    service.expire_at = expire_at
    service.status = ServiceStatus.ACTIVE
    if user.subscription_url:
        service.subscription_url_enc = encrypt(user.subscription_url)
    service.last_synced_at = utcnow()
    service.used_traffic_bytes = int(user.used_traffic or 0)
    service.lifetime_used_bytes = int(user.lifetime_used_traffic or 0)
    await session.flush()
    return service


def _build_expire_timestamp(order: Order) -> int:
    base = order.expire_at
    if base is None:
        base = utcnow() + timedelta(days=order.duration_days)
    if base.tzinfo is None:
        base = base.replace(tzinfo=timezone.utc)
    return int(base.timestamp())


async def provision_order(
    session: AsyncSession,
    order: Order,
    panels: PanelManager,
    *,
    notify_admin: NotifyFn | None = None,
) -> ProvisionResult:
    """Provision a paid order on its own panel. Safe to call repeatedly."""
    locked = await order_repository.get_for_update(session, order.id)
    if locked is None:
        raise ProvisioningError("order disappeared")
    order = locked

    if order.status == OrderStatus.COMPLETED:
        service = await _get_service(session, order)
        return ProvisionResult(order=order, outcome="already_completed", service=service)

    if order.status not in (OrderStatus.PAID, OrderStatus.PROVISIONING, OrderStatus.MANUAL_REVIEW):
        raise ProvisioningError(f"order {order.order_uuid} is not provisionable (status={order.status})")

    client = panels.client(order.service_type)
    if not client.configured:
        await order_repository.transition(
            session, order, OrderStatus.MANUAL_REVIEW, reason=f"{order.service_type} panel is not configured"
        )
        _panel_log(session, order.service_type, "provision_skipped", f"order {order.order_uuid}: panel not configured", "warning")
        if notify_admin:
            await notify_admin(
                f"⚠️ سفارش {order.order_uuid} پرداخت شده ولی پنل {SERVICE_LABELS.get(order.service_type, order.service_type)} تنظیم نیست."
            )
        return ProvisionResult(order=order, outcome="manual_review", message="panel not configured")

    if order.status == OrderStatus.PAID:
        await order_repository.transition(session, order, OrderStatus.PROVISIONING, reason="starting provisioning")
        await session.commit()

    # ------------------------------------------------------------------ #
    # Renewal orders extend an existing panel user - they never create one
    # ------------------------------------------------------------------ #
    if order.is_renewal:
        return await _renew_order(session, order, panels, notify_admin)

    # ------------------------------------------------------------------ #
    # 1. Username: persisted before the panel call so a retry is look-up-able
    # ------------------------------------------------------------------ #
    username = order.panel_username
    if not username:
        candidate = "pg" + order.order_uuid.replace("-", "")[:12]
        # Ensure it is not already used by another order or on the panel.
        clash = await order_repository.find_provisionable_by_username(session, candidate)
        if clash is not None and clash.id != order.id:
            candidate = random_username("pg", 12)
        order.panel_username = candidate
        order.panel = order.service_type
        await session.commit()
        username = candidate

    # ------------------------------------------------------------------ #
    # 2. Idempotency: does the user already exist on the panel?
    # ------------------------------------------------------------------ #
    try:
        existing = await client.get_user(username)
    except PanelError as exc:
        return await _handle_failure(
            session, order, panels, notify_admin, exc, ambiguous=True, username=username
        )

    if existing is not None:
        service = await _adopt_existing(session, order, client, username)
        await order_repository.transition(
            session, order, OrderStatus.COMPLETED, reason="user already existed on panel"
        )
        _panel_log(session, order.service_type, "provision_adopted", f"order {order.order_uuid} adopted {username}")
        log.info("order %s adopted existing panel user", order.order_uuid)
        return ProvisionResult(order=order, outcome="adopted", service=service, message="user already existed")

    # ------------------------------------------------------------------ #
    # 3. Create the user
    # ------------------------------------------------------------------ #
    data_limit = mb_to_bytes(order.volume_mb)
    payload = UserCreate(
        username=username,
        group_ids=list(client.config.group_ids),
        data_limit=data_limit,
        expire=_build_expire_timestamp(order),
        status=UserStatusCreate.ACTIVE,
        note=f"order:{order.order_uuid}",
    )

    try:
        created = await client.create_user(payload)
    except PanelError as exc:
        ambiguous = isinstance(exc, (PanelConflict,)) or exc.is_transient or exc.status_code in (500, 502, 503, 504)
        if isinstance(exc, PanelSDKError):
            ambiguous = True
        return await _handle_failure(
            session, order, panels, notify_admin, exc, ambiguous=ambiguous, username=username
        )

    service = Service(
        user_id=order.user_id,
        order_id=order.id,
        panel=order.service_type,
        panel_username=username,
        panel_user_id=int(created.id),
        group_ids=list(client.config.group_ids),
        initial_volume_bytes=data_limit,
        data_limit_bytes=created.data_limit if created.data_limit is not None else data_limit,
        expire_at=order.expire_at,
        status=ServiceStatus.ACTIVE,
        used_traffic_bytes=int(created.used_traffic or 0),
        lifetime_used_bytes=int(created.lifetime_used_traffic or 0),
        last_synced_at=utcnow(),
    )
    if created.subscription_url:
        service.subscription_url_enc = encrypt(created.subscription_url)
    session.add(service)

    order.panel_user_id = int(created.id)
    order.data_limit_bytes = data_limit
    order.subscription_url_enc = service.subscription_url_enc
    if order.expire_at is None:
        order.expire_at = service.expire_at

    await order_repository.transition(session, order, OrderStatus.COMPLETED, reason="panel user created")
    _panel_log(session, order.service_type, "provision_created", f"order {order.order_uuid} -> {username}")
    log.info("order %s provisioned as %s on %s", order.order_uuid, username, order.service_type)

    if notify_admin:
        await notify_admin(
            f"✅ سفارش {order.order_uuid} ساخته شد.\n"
            f"نوع: {SERVICE_LABELS.get(order.service_type, order.service_type)}\n"
            f"حجم: {order.volume_gb}GB | کاربر پنل: {username}"
        )
    return ProvisionResult(order=order, outcome="created", service=service)


async def _renew_order(
    session: AsyncSession,
    order: Order,
    panels: PanelManager,
    notify_admin: NotifyFn | None,
) -> ProvisionResult:
    """Extend the panel user that belongs to ``order.service_id``."""
    service = await session.get(Service, order.service_id) if order.service_id else None
    if service is None:
        await order_repository.transition(
            session, order, OrderStatus.MANUAL_REVIEW, reason="renewal target service is missing"
        )
        if notify_admin:
            await notify_admin(f"⚠️ تمدید سفارش {order.order_uuid} ممکن نیست: سرویس موردنظر پیدا نشد.")
        return ProvisionResult(order=order, outcome="manual_review", message="service not found")

    client = panels.client(order.service_type or service.panel)
    if not client.configured:
        await order_repository.transition(
            session, order, OrderStatus.MANUAL_REVIEW, reason="panel is not configured"
        )
        return ProvisionResult(order=order, outcome="manual_review", message="panel not configured")

    try:
        updated, _ = provisioning_renew(
            session, service, panels, add_volume_gb=order.volume_gb, add_days=order.renew_days
        )
    except Exception as exc:  # noqa: BLE001 - translate to a typed outcome
        reason = f"{type(exc).__name__}: {exc}"
        order.retry_count = (order.retry_count or 0) + 1
        ambiguous = "Timeout" in type(exc).__name__ or "Unavailable" in type(exc).__name__
        target = OrderStatus.MANUAL_REVIEW if ambiguous else OrderStatus.FAILED
        await order_repository.transition(session, order, target, reason=reason)
        _panel_log(session, service.panel, "renew_failed", f"order {order.order_uuid}: {reason}", "error")
        if notify_admin:
            await notify_admin(f"❌ تمدید سفارش {order.order_uuid} ناموفق شد ({type(exc).__name__}).")
        return ProvisionResult(
            order=order,
            outcome="manual_review" if ambiguous else "failed",
            message=reason,
        )

    await order_repository.transition(session, order, OrderStatus.COMPLETED, reason="service renewed")
    _panel_log(session, service.panel, "renew_ok", f"order {order.order_uuid} -> {service.panel_username}")
    if notify_admin:
        await notify_admin(
            f"✅ سرویس {service.panel_username} تمدید شد (سفارش {order.order_uuid})."
        )
    return ProvisionResult(order=order, outcome="created", service=updated, message="renewed")


async def provisioning_renew(session, service, panels, *, add_volume_gb: int = 0, add_days: int = 0):
    from . import subscription_service as _sub

    return await _sub.renew(
        session, panels, service, add_volume_gb=add_volume_gb, add_days=add_days
    )


async def _handle_failure(
    session: AsyncSession,
    order: Order,
    panels: PanelManager,
    notify_admin: NotifyFn | None,
    exc: PanelError,
    *,
    ambiguous: bool,
    username: str,
) -> ProvisionResult:
    """Translate a panel failure into FAILED / MANUAL_REVIEW, never a fake success."""
    order.retry_count = (order.retry_count or 0) + 1
    reason = f"{type(exc).__name__}: {exc}"

    if ambiguous:
        # The request may have reached the panel. Look the user up before
        # deciding anything; NEVER create a second user.
        client = panels.client(order.service_type)
        try:
            existing = await client.get_user(username)
        except PanelError:
            existing = None
            lookup_failed = True
        else:
            lookup_failed = False

        if existing is not None:
            service = await _adopt_existing(session, order, client, username)
            await order_repository.transition(
                session, order, OrderStatus.COMPLETED, reason="recovered after ambiguous failure"
            )
            _panel_log(session, order.service_type, "provision_recovered", f"order {order.order_uuid}")
            log.warning("order %s recovered after ambiguous failure", order.order_uuid)
            return ProvisionResult(order=order, outcome="adopted", service=service)

        if lookup_failed:
            await order_repository.transition(
                session, order, OrderStatus.MANUAL_REVIEW, reason=f"ambiguous result and lookup failed: {reason}"
            )
            message = "نتیجه نامشخص است و استعلام پنل هم ناموفق بود؛ بررسی دستی لازم است."
        else:
            # Nothing was created on the panel: safe to mark failed and retry later.
            await order_repository.transition(
                session, order, OrderStatus.MANUAL_REVIEW, reason=f"ambiguous result, user not found: {reason}"
            )
            message = "پاسخ پنل نامشخص بود اما کاربر ساخته نشد؛ بررسی دستی لازم است."
    else:
        await order_repository.transition(session, order, OrderStatus.FAILED, reason=reason)
        message = f"ساخت سرویس ناموفق بود: {type(exc).__name__}"

    _panel_log(session, order.service_type, "provision_failed", f"order {order.order_uuid}: {reason}", "error")
    log.error("provisioning failed for order %s: %s", order.order_uuid, reason)

    if notify_admin:
        await notify_admin(
            f"❌ ساخت سرویس سفارش {order.order_uuid} ناموفق شد.\n"
            f"وضعیت: {order.status}\n"
            f"خطا: {type(exc).__name__}\n"
            f"پنل: {SERVICE_LABELS.get(order.service_type, order.service_type)}\n"
            f"کاربر پنل: {username}"
        )
    return ProvisionResult(order=order, outcome="manual_review" if ambiguous else "failed", message=message)


async def renew_service(
    session: AsyncSession,
    service: Service,
    panels: PanelManager,
    *,
    add_volume_gb: int = 0,
    add_days: int = 0,
) -> tuple[Service, str]:
    """Extend an existing panel user (never creates a new one)."""
    client = panels.client(service.panel)
    if not client.configured:
        raise ProvisioningError("panel is not configured")

    current = await client.get_user(service.panel_username)
    if current is None:
        raise ProvisioningError("panel user no longer exists")

    new_limit = int(current.data_limit or service.data_limit_bytes or 0)
    if add_volume_gb > 0:
        new_limit += gb_to_bytes(add_volume_gb)

    expire = current.expire
    now_ts = int(time.time())
    if isinstance(expire, (int, float)) and float(expire) > 0:
        base_ts = int(float(expire))
    elif isinstance(expire, datetime):
        base_ts = int(expire.timestamp())
    else:
        base_ts = now_ts
    if base_ts < now_ts:
        base_ts = now_ts
    new_expire = base_ts + add_days * 86400

    payload = UserModify(data_limit=new_limit, expire=new_expire)
    updated = await client.modify_user(service.panel_username, payload)

    service.data_limit_bytes = updated.data_limit
    service.initial_volume_bytes = max(service.initial_volume_bytes, new_limit or service.initial_volume_bytes)
    if isinstance(updated.expire, (int, float)):
        service.expire_at = datetime.fromtimestamp(float(updated.expire), tz=timezone.utc)
    elif isinstance(updated.expire, datetime):
        service.expire_at = (
            updated.expire if updated.expire.tzinfo else updated.expire.replace(tzinfo=timezone.utc)
        )
    service.last_synced_at = utcnow()
    service.status = ServiceStatus.ACTIVE
    await session.flush()
    return service, "renewed"


__all__ = ["ProvisionResult", "ProvisioningError", "provision_order", "renew_service"]
