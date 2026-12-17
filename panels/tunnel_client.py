"""Client for the tunnel panel (``TUNNEL_PANEL_*``)."""

from __future__ import annotations

from config import SERVICE_TUNNEL

from .base_client import BasePanelClient


class TunnelPanelClient(BasePanelClient):
    """Every tunnel subscription is provisioned exclusively on this panel."""

    service_type = SERVICE_TUNNEL


__all__ = ["TunnelPanelClient"]
