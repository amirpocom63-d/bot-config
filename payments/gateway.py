"""Gateway factory.

Only gateways that are actually implemented are returned. An unknown or
unconfigured provider raises a clear error instead of pretending to work.
"""

from __future__ import annotations

from config import settings
from utils.logger import get_logger

from .base import BaseGateway, GatewayError
from .manual import ManualGateway

log = get_logger(__name__)

# Providers that have a real implementation in this codebase.
IMPLEMENTED_PROVIDERS = {"manual", "none", ""}


def build_gateway(provider: str | None = None) -> BaseGateway:
    name = (provider or settings.payment_provider or "manual").strip().lower()
    if name in IMPLEMENTED_PROVIDERS:
        return ManualGateway()
    raise GatewayError(
        f"payment provider {name!r} has no adapter in this build. "
        "Set PAYMENT_PROVIDER=manual until a verified adapter is added. "
        "No simulated provider is ever created."
    )


def provider_configured() -> bool:
    return settings.is_payment_configured and settings.payment_provider.strip().lower() not in IMPLEMENTED_PROVIDERS


__all__ = ["IMPLEMENTED_PROVIDERS", "GatewayError", "build_gateway", "provider_configured"]
