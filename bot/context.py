"""Shared application state injected into handlers through middleware data."""

from __future__ import annotations

from dataclasses import dataclass, field

from payments.payment_manager import PaymentManager
from panels.panel_manager import PanelManager


@dataclass
class AppState:
    panels: PanelManager
    payments: PaymentManager
    bot_username: str = ""
    started_at: float = 0.0
    last_polling_at: float = 0.0
    extra: dict = field(default_factory=dict)

    def panel_available(self, service_type: str) -> bool:
        return self.panels.sales_enabled(service_type)


_state: AppState | None = None


def set_state(state: AppState) -> None:
    global _state
    _state = state


def get_state() -> AppState:
    if _state is None:
        raise RuntimeError("application state has not been initialised")
    return _state


__all__ = ["AppState", "get_state", "set_state"]
