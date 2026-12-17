"""Reading and refreshing the user's subscriptions."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import Service, ServiceStatus, utcnow
from panels.panel_manager import PanelManager
from utils.logger import get_logger
from utils.security import decrypt
from utils.validators import bytes_to_gb

from . import provisioning_service

log = get_logger(__name__)


class SubscriptionError(RuntimeError):
    pass


async def list_services(
    session: AsyncSession, user_id: int, *, include_inactive: bool = True
) -> list[Service]:
    stmt = select(Service).where(Service.user_id == user_id).order_by(Service.created_at.desc())
    if not include_inactive:
        stmt = stmt.where(Service.status == ServiceStatus.ACTIVE)
    result = await session.execute(stmt)
    return list(result.scalars().all())


async def get_service(session: AsyncSession, user_id: int, service_id: int) -> Service | None:
    result = await session.execute(
        select(Service).where(Service.id == service_id, Service.user_id == user_id)
    )
    return result.scalar_one_or_none()


def subscription_url(service: Service) -> str | None:
    """Decrypt the stored subscription link (never logged)."""
    if not service.subscription_url_enc:
        return None
    try:
        return decrypt(service.subscription_url_enc)
    except ValueError:
        log.error("unable to decrypt subscription url for service %s", service.id)
        return None


async def sync_usage(
    session: AsyncSession, panels: PanelManager, service: Service
) -> tuple[Service, bool]:
    """Refresh usage from the panel.

    Returns ``(service, live)``. ``live`` is False when the panel could not be
    reached - the caller must then label the numbers as "last known value".
    """
    client = panels.client(service.panel)
    if not client.configured:
        return service, False
    try:
        used, lifetime = await client.update_usage(service.panel_username)
    except Exception as exc:  # noqa: BLE001 - display must never break on panel errors
        log.warning("usage sync failed for %s: %s", service.panel_username, type(exc).__name__)
        return service, False

    service.used_traffic_bytes = used
    service.lifetime_used_bytes = lifetime
    service.last_synced_at = utcnow()

    user = await client.get_user(service.panel_username)
    if user is not None:
        if user.data_limit is not None:
            service.data_limit_bytes = user.data_limit
        expire = user.expire
        if isinstance(expire, (int, float)) and float(expire) > 0:
            service.expire_at = datetime.fromtimestamp(float(expire), tz=timezone.utc)
        elif isinstance(expire, datetime):
            service.expire_at = expire if expire.tzinfo else expire.replace(tzinfo=timezone.utc)
        if user.subscription_url:
            from utils.security import encrypt

            service.subscription_url_enc = encrypt(user.subscription_url)
        if user.status:
            service.status = _map_status(str(user.status))
        if user.id is not None:
            service.panel_user_id = int(user.id)

    await session.flush()
    return service, True


def _map_status(raw: str) -> str:
    mapping = {
        "active": ServiceStatus.ACTIVE,
        "expired": ServiceStatus.EXPIRED,
        "disabled": ServiceStatus.DISABLED,
        "limited": ServiceStatus.ACTIVE,
        "on_hold": ServiceStatus.DISABLED,
    }
    return mapping.get(raw, service_status_default())


def service_status_default() -> str:
    return ServiceStatus.ACTIVE


def remaining_gb(service: Service) -> float | None:
    if service.data_limit_bytes is None:
        return None
    left = service.data_limit_bytes - (service.lifetime_used_bytes or 0)
    return bytes_to_gb(max(0, left))


def describe(service: Service, *, live: bool = True, updated_at: datetime | None = None) -> str:
    from utils.helpers import esc, human_datetime, service_label
    from utils.validators import format_bytes

    used = service.lifetime_used_bytes or service.used_traffic_bytes or 0
    lines = [
        f"نوع: <b>{service_label(service.panel)}</b>",
        f"کاربر پنل: <code>{esc(service.panel_username)}</code>",
        f"حجم خریداری‌شده: <b>{format_bytes(service.initial_volume_bytes)}</b>",
        f"حجم مصرف‌شده: <b>{format_bytes(used)}</b>",
    ]
    if service.data_limit_bytes:
        lines.append(f"حجم باقی‌مانده: <b>{format_bytes(max(0, service.data_limit_bytes - used))}</b>")
    lines.append(f"تاریخ خرید: {human_datetime(service.created_at)}")
    lines.append(f"تاریخ انقضا: {human_datetime(service.expire_at)}")
    lines.append(f"وضعیت: <b>{service.status}</b>")
    stamp = service.last_synced_at or updated_at
    if live and stamp:
        lines.append(f"به‌روزرسانی: {human_datetime(stamp)} (لحظه‌ای)")
    elif stamp:
        lines.append(f"آخرین به‌روزرسانی: {human_datetime(stamp)} (قدیمی)")
    return "\n".join(lines)


async def renew(
    session: AsyncSession,
    panels: PanelManager,
    service: Service,
    *,
    add_volume_gb: int = 0,
    add_days: int = 0,
) -> Service:
    if add_volume_gb <= 0 and add_days <= 0:
        raise SubscriptionError("مقدار تمدید نامعتبر است")
    updated, _ = await provisioning_service.renew_service(
        session, service, panels, add_volume_gb=add_volume_gb, add_days=add_days
    )
    return updated


__all__ = [
    "SubscriptionError",
    "describe",
    "get_service",
    "list_services",
    "remaining_gb",
    "renew",
    "subscription_url",
    "sync_usage",
]
