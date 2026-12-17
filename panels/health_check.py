"""Panel diagnostics (used at startup and by the ``/panels`` admin command).

The report intentionally contains no tokens, passwords or API keys.
"""

from __future__ import annotations

import asyncio
import ssl
from dataclasses import dataclass, field
from datetime import datetime, timezone
from urllib.parse import urlparse

import httpx
import pasarguard

from config import SERVICE_LABELS, Settings, settings as default_settings
from utils.logger import get_logger

from .base_client import PanelHealth
from .exceptions import PanelError
from .panel_manager import PanelManager

log = get_logger(__name__)


@dataclass
class PanelReport:
    service_type: str
    url: str = ""
    url_ok: bool = False
    tls_ok: bool = False
    tls_error: str | None = None
    api_version: str | None = None
    authenticated: bool = False
    groups: list[tuple[int, str]] = field(default_factory=list)
    configured_group_ids: list[int] = field(default_factory=list)
    missing_group_ids: list[int] = field(default_factory=list)
    groups_verified: bool = False
    sdk_version: str = pasarguard.__version__
    sdk_openapi: str = pasarguard.OPENAPI_VERSION
    sdk_compatible: bool | None = None
    error: str | None = None
    checked_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    @property
    def ok(self) -> bool:
        return self.url_ok and self.authenticated and self.groups_verified


def _tls_check(host: str, port: int, verify: bool, timeout: float) -> None:
    """Blocking TLS handshake used inside a thread executor."""
    import socket

    context = ssl.create_default_context()
    if not verify:
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    with socket.create_connection((host, port), timeout=timeout) as sock:
        with context.wrap_socket(sock, server_hostname=host) as tls:
            _ = tls.getpeercert()


async def _probe_url(url: str, *, verify: bool, timeout: float) -> tuple[bool, bool, str | None]:
    """Check that the URL answers and that the TLS certificate is valid."""
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return False, False, "invalid URL"

    try:
        async with httpx.AsyncClient(verify=verify, timeout=timeout, trust_env=False) as client:
            response = await client.get(url)
            url_ok = response.status_code < 500
    except httpx.ConnectError as exc:
        return False, False, f"connect error: {type(exc).__name__}"
    except httpx.HTTPError as exc:
        return False, False, f"http error: {type(exc).__name__}"

    if parsed.scheme != "https":
        return url_ok, True, None

    tls_ok, tls_error = True, None
    try:
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(
            None,
            _tls_check,
            parsed.hostname or "",
            parsed.port or 443,
            verify,
            timeout,
        )
    except Exception as exc:  # noqa: BLE001 - diagnostics must not raise
        tls_ok = False
        tls_error = type(exc).__name__
    return url_ok, tls_ok, tls_error


async def probe_panel(config_panel, manager: PanelManager) -> PanelReport:
    report = PanelReport(
        service_type=config_panel.service_type,
        url=config_panel.base_url or "",
        configured_group_ids=list(config_panel.group_ids),
    )
    if not config_panel.base_url:
        report.error = "PANEL_URL is not configured"
        return report

    url_ok, tls_ok, tls_error = await _probe_url(
        config_panel.base_url, verify=config_panel.verify_ssl, timeout=config_panel.timeout
    )
    report.url_ok = url_ok
    report.tls_ok = tls_ok
    report.tls_error = tls_error

    health: PanelHealth | None = await manager.check_one(config_panel.service_type)
    if health is None:
        report.error = "panel was not checked"
        return report

    report.api_version = health.api_version
    report.authenticated = health.authenticated
    report.groups = list(health.available_groups)
    report.missing_group_ids = list(health.missing_group_ids)
    report.groups_verified = health.groups_verified
    report.error = report.error or health.error

    if health.api_version:
        # The SDK declares the OpenAPI version it was generated against.
        report.sdk_compatible = health.api_version == pasarguard.OPENAPI_VERSION
    return report


async def build_reports(manager: PanelManager | None = None, config: Settings | None = None) -> list[PanelReport]:
    cfg = config or default_settings
    mgr = manager or PanelManager(cfg)
    reports: list[PanelReport] = []
    for panel in (cfg.tunnel, cfg.direct):
        try:
            reports.append(await probe_panel(panel, mgr))
        except PanelError as exc:
            reports.append(
                PanelReport(
                    service_type=panel.service_type,
                    url=panel.base_url,
                    error=f"{type(exc).__name__}: {exc}",
                )
            )
    return reports


def format_report(report: PanelReport) -> str:
    label = SERVICE_LABELS.get(report.service_type, report.service_type)
    lines = [
        f"<b>{label}</b>",
        f"آدرس: <code>{report.url or '—'}</code>",
        f"دسترسی: {'✅' if report.url_ok else '❌'}",
        f"TLS: {'✅' if report.tls_ok else '❌'}" + (f" ({report.tls_error})" if report.tls_error else ""),
        f"احراز هویت: {'✅' if report.authenticated else '❌'}",
        f"نسخه پنل: {report.api_version or '—'}",
        f"نسخه SDK: {report.sdk_version} (OpenAPI {report.sdk_openapi})",
        "سازگاری SDK: "
        + (
            "✅"
            if report.sdk_compatible is True
            else ("❌" if report.sdk_compatible is False else "نامشخص")
        ),
    ]
    if report.groups:
        lines.append("گروه‌ها: " + ", ".join(f"{gid}:{name}" for gid, name in report.groups))
    else:
        lines.append("گروه‌ها: —")
    lines.append(f"گروه‌های تنظیم‌شده: {report.configured_group_ids or '—'}")
    if report.missing_group_ids:
        lines.append(f"⚠️ گروه پیدا نشد: {report.missing_group_ids}")
    lines.append(f"فروش فعال: {'✅' if report.ok else '❌'}")
    if report.error:
        lines.append(f"خطا: {report.error}")
    return "\n".join(lines)


async def wait_until_checked(manager: PanelManager, *, timeout: float = 30.0) -> dict[str, PanelHealth]:
    return await asyncio.wait_for(manager.refresh_health(), timeout=timeout)


__all__ = ["PanelReport", "build_reports", "format_report", "probe_panel", "wait_until_checked"]
