"""Reading and refreshing the user's subscriptions."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone

import httpx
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


def full_subscription_url(service: Service, panels=None) -> str | None:
    """Subscription link that always carries the panel's domain.

    Delivery code used to call :func:`subscription_url` without a base URL,
    which produced a bare ``/sub/<token>/`` that cannot be opened in a VPN
    client. This wrapper resolves the panel origin first and falls back to
    the plain URL when the panel manager is unavailable.
    """
    base: str | None = None
    if panels is not None:
        try:
            base, _verify = panel_origin(panels, service)
        except Exception:  # noqa: BLE001 - never break delivery on this
            base = None
    return subscription_url(service, base)


def subscription_url(service: Service, base_url: str | None = None) -> str | None:
    """Decrypt the stored subscription link (never logged).

    The panel returns a **relative** path such as ``/sub/<token>/``. When a
    ``base_url`` is supplied the panel's domain is prepended, because a bare
    ``/sub/...`` is useless when it is pasted into a VPN client.
    """
    if not service.subscription_url_enc:
        return None
    try:
        url = (decrypt(service.subscription_url_enc) or "").strip()
    except ValueError:
        log.error("unable to decrypt subscription url for service %s", service.id)
        return None
    if not url:
        return None
    if base_url and not url.startswith(("http://", "https://")):
        url = f"{base_url.rstrip('/')}/{url.lstrip('/')}"
    return url


def subscription_token(url: str | None) -> str | None:
    """Extract the ``<token>`` of ``/sub/<token>/`` from a subscription URL."""
    if not url:
        return None
    match = re.search(r"/sub/([^/?#]+)", url)
    return match.group(1) if match else None


def panel_origin(panels: PanelManager | None, service: Service) -> tuple[str | None, bool]:
    """Return ``(base_url, verify_ssl)`` for the panel behind this service."""
    if panels is None:
        return None, True
    try:
        client = panels.client(service.panel)
        config = client.config
    except Exception:  # noqa: BLE001 - unknown service type / not configured
        return None, True
    return (config.base_url or None), bool(getattr(config, "verify_ssl", True))


async def fetch_raw_configs(
    base_url: str | None,
    token: str | None,
    *,
    verify: bool = True,
    timeout: float = 20.0,
) -> str | None:
    """Download the raw config lines (``vless://...``) for a subscription.

    ``GET /sub/<token>/raw`` is unauthenticated on PasarGuard panels, which is
    exactly how the panel's own subscription endpoint works. Returns ``None``
    on any failure so the caller can fall back to the subscription URL.
    """
    if not base_url or not token:
        return None
    url = f"{base_url.rstrip('/')}/sub/{token}/raw"
    try:
        async with httpx.AsyncClient(verify=verify, timeout=timeout, follow_redirects=True) as client:
            response = await client.get(url)
            response.raise_for_status()
    except Exception as exc:  # noqa: BLE001 - display path must never raise
        log.warning("raw config download failed (%s)", type(exc).__name__)
        return None

    content_type = (response.headers.get("content-type") or "").lower()
    text = response.text or ""
    if "json" in content_type or text.lstrip().startswith(("{", "[")):
        text = _unwrap_json_configs(text)
    text = text.strip()
    return text or None


def _unwrap_json_configs(raw: str) -> str:
    """Some panels answer ``/raw`` with JSON instead of plain text."""
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError):
        return raw
    if isinstance(payload, str):
        return payload
    if isinstance(payload, dict):
        for key in ("content", "raw", "configs", "config", "data", "result"):
            value = payload.get(key)
            if isinstance(value, str):
                return value
            if isinstance(value, list):
                return "\n".join(str(item) for item in value)
    if isinstance(payload, list):
        return "\n".join(str(item) for item in payload)
    return raw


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
    from utils.helpers import esc, human_datetime, human_jalali, progress_bar, service_label
    from utils.validators import format_bytes

    used = service.lifetime_used_bytes or service.used_traffic_bytes or 0
    limit = service.data_limit_bytes or service.initial_volume_bytes
    percent = (used / limit * 100.0) if limit else 0.0

    lines = [
        f"نوع: <b>{service_label(service.panel)}</b>",
        f"کاربر پنل: <code>{esc(service.panel_username)}</code>",
        f"حجم خریداری‌شده: <b>{format_bytes(service.initial_volume_bytes)}</b>",
        f"حجم مصرف‌شده: <b>{format_bytes(used)}</b> ({percent:.0f}٪)",
        f"{progress_bar(percent)}",
    ]
    if service.data_limit_bytes:
        lines.append(f"حجم باقی‌مانده: <b>{format_bytes(max(0, service.data_limit_bytes - used))}</b>")
    lines.append(f"تاریخ خرید: {human_datetime(service.created_at)} · {human_jalali(service.created_at)}")
    lines.append(f"تاریخ انقضا: {human_datetime(service.expire_at)} · {human_jalali(service.expire_at)}")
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
