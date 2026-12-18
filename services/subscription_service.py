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


# Schemes a VPN client can import. Used to discard everything else a panel
# may wrap the configs in (JSON envelopes, HTML, logs, ...).
_CONFIG_SCHEME_RE = re.compile(
    r"^(?:vless|vmess|trojan|ss|ssr|ssa|tuic|hysteria2?|hy2|wg|wireguard|ssh|"
    r"juicity|anytls|naive|snell|shadowsocks)://",
    re.IGNORECASE,
)


async def fetch_raw_configs(
    base_url: str | None,
    token: str | None,
    *,
    verify: bool = True,
    timeout: float = 20.0,
) -> str | None:
    """Download the raw config lines (``vless://...``) for a subscription.

    Panels disagree about what ``/raw`` answers: plain text, a JSON envelope
    or base64. Whatever comes back, only lines that are importable config URIs
    are kept, so the delivered ``.txt`` is never a blob of JSON that a client
    rejects. When ``/raw`` yields nothing usable the subscription endpoint
    itself (``/sub/<token>/``) is tried, and ``None`` is returned only when
    neither produced a single config line.
    """
    if not base_url or not token:
        return None

    root = base_url.rstrip("/")
    for path in (f"/sub/{token}/raw", f"/sub/{token}/", f"/sub/{token}"):
        body = await _download_text(f"{root}{path}", verify=verify, timeout=timeout)
        if not body:
            continue
        configs = extract_config_lines(body)
        if configs:
            return configs
    return None


async def _download_text(url: str, *, verify: bool, timeout: float) -> str | None:
    """GET ``url`` and return its body, or ``None`` on any failure."""
    try:
        async with httpx.AsyncClient(verify=verify, timeout=timeout, follow_redirects=True) as client:
            response = await client.get(url, headers={"Accept": "text/plain, */*;q=0.5"})
            response.raise_for_status()
    except Exception as exc:  # noqa: BLE001 - display path must never raise
        log.warning("raw config download failed (%s)", type(exc).__name__)
        return None

    content_type = (response.headers.get("content-type") or "").lower()
    if "html" in content_type:
        # A SPA index page instead of the configs: not usable.
        return None
    return response.text or ""


def extract_config_lines(body: str) -> str:
    """Reduce any panel response to importable ``scheme://`` lines.

    Handles plain text, JSON envelopes (any nesting) and base64 payloads.
    Returns an empty string when nothing importable is found.
    """
    lines: list[str] = []
    seen: set[str] = set()

    def add(candidate: str) -> None:
        for line in candidate.splitlines():
            line = line.strip().strip('"').strip("'").strip(",")
            if not line or line in seen:
                continue
            if _CONFIG_SCHEME_RE.match(line):
                seen.add(line)
                lines.append(line)

    def walk(node, depth: int = 0) -> None:  # noqa: ANN001
        if depth > 6:
            return
        if isinstance(node, str):
            text = node.strip()
            if not text:
                return
            if text.lstrip().startswith(("{", "[")):
                # Nested JSON document ({"data": {"configs": ...}}).
                parsed = _try_json(text)
                if parsed is not None:
                    walk(parsed, depth + 1)
                    return
            if "://" in text:
                add(text)
            else:
                decoded = _try_base64(text)
                if decoded and "://" in decoded:
                    add(decoded)
        elif isinstance(node, dict):
            for value in node.values():
                walk(value, depth + 1)
        elif isinstance(node, (list, tuple)):
            for value in node:
                walk(value, depth + 1)

    if not body.strip():
        return ""
    if _CONFIG_SCHEME_RE.match(body.strip()):
        # Already plain config text - keep it exactly as delivered.
        add(body)
        return "\n".join(lines)

    parsed = _try_json(body)
    if parsed is not None:
        walk(parsed)
    if not lines:
        decoded = _try_base64(body)
        if decoded:
            walk(decoded)
    if not lines:
        add(body)
    return "\n".join(lines)


def _try_json(raw: str):
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


def _try_base64(raw: str) -> str | None:
    import base64

    compact = "".join(raw.split())
    if len(compact) < 16 or len(compact) % 4 not in (0, 2, 3):
        return None
    if not re.fullmatch(r"[A-Za-z0-9+/=_-]+", compact):
        return None
    try:
        padded = compact + "=" * (-len(compact) % 4)
        decoded = base64.urlsafe_b64decode(padded).decode("utf-8", "ignore")
    except Exception:  # noqa: BLE001 - not base64 after all
        return None
    return decoded if "://" in decoded else None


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
