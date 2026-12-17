"""Payment gateway contract.

A gateway is an *adapter*: it never invents success. ``verify()`` must be
called and must return a positive result before an order is marked paid.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class InvoiceRequest:
    order_uuid: str
    amount_toman: int
    description: str
    callback_url: str = ""
    user_telegram_id: int | None = None


@dataclass(frozen=True)
class InvoiceResult:
    """What the user should do next."""

    provider: str
    status: str  # "redirect" | "pending" | "manual"
    redirect_url: str | None = None
    external_id: str | None = None
    authority: str | None = None
    message: str | None = None


@dataclass(frozen=True)
class VerifyResult:
    ok: bool
    provider: str
    external_id: str | None = None
    authority: str | None = None
    amount_toman: int | None = None
    order_uuid: str | None = None
    reason: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)


class GatewayError(RuntimeError):
    """Raised when the provider could not be reached or rejected a request."""


class BaseGateway(ABC):
    name: str = "base"

    @abstractmethod
    async def create_invoice(self, request: InvoiceRequest) -> InvoiceResult:
        """Create a payable invoice for an order."""

    @abstractmethod
    async def verify(self, callback_params: dict[str, Any]) -> VerifyResult:
        """Validate a callback / perform a server-to-server verification."""

    async def close(self) -> None:  # pragma: no cover - default no-op
        return None


__all__ = ["BaseGateway", "GatewayError", "InvoiceRequest", "InvoiceResult", "VerifyResult"]
