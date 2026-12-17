"""Client for the direct panel (``DIRECT_PANEL_*``)."""

from __future__ import annotations

from config import SERVICE_DIRECT

from .base_client import BasePanelClient


class DirectPanelClient(BasePanelClient):
    """Every direct subscription is provisioned exclusively on this panel."""

    service_type = SERVICE_DIRECT


__all__ = ["DirectPanelClient"]
