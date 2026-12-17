"""Manual payment (bank transfer + receipt) with admin approval.

This is the only gateway implemented so far. It never marks an order as paid
by itself: an administrator must approve the receipt first.
"""

from __future__ import annotations

from typing import Any

from utils.logger import get_logger

from .base import BaseGateway, GatewayError, InvoiceRequest, InvoiceResult, VerifyResult

log = get_logger(__name__)


class ManualGateway(BaseGateway):
    name = "manual"

    async def create_invoice(self, request: InvoiceRequest) -> InvoiceResult:
        if request.amount_toman <= 0:
            raise GatewayError("amount must be positive")
        return InvoiceResult(
            provider=self.name,
            status="manual",
            external_id=None,
            message="پرداخت دستی: رسید واریز را برای ادمین ارسال کنید.",
        )

    async def verify(self, callback_params: dict[str, Any]) -> VerifyResult:
        """Manual payments are never verified automatically.

        The admin approval flow calls ``PaymentManager.approve_manual_payment``
        instead. Reaching this method means someone tried to force a callback.
        """
        return VerifyResult(
            ok=False,
            provider=self.name,
            reason="manual payments must be approved by an administrator",
            raw={},
        )


__all__ = ["ManualGateway"]
