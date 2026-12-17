"""Owns both panel clients and exposes them independently.

A failure in one panel must never take the other one down, so every public
method isolates errors per panel and records the resulting health snapshot.
"""

from __future__ import annotations

import asyncio

from config import SERVICE_DIRECT, SERVICE_TUNNEL, Settings, settings as default_settings

from .base_client import BasePanelClient, PanelHealth
from .direct_client import DirectPanelClient
from .exceptions import PanelError, PanelNotConfigured
from .tunnel_client import TunnelPanelClient
from utils.logger import get_logger

log = get_logger(__name__)


class PanelManager:
    def __init__(self, config: Settings | None = None):
        self.config = config or default_settings
        self.tunnel = TunnelPanelClient(self.config.tunnel)
        self.direct = DirectPanelClient(self.config.direct)
        self._clients: dict[str, BasePanelClient] = {
            SERVICE_TUNNEL: self.tunnel,
            SERVICE_DIRECT: self.direct,
        }

    def client(self, service_type: str) -> BasePanelClient:
        try:
            return self._clients[service_type]
        except KeyError as exc:
            raise PanelNotConfigured(f"unknown service type: {service_type}") from exc

    @property
    def clients(self) -> list[BasePanelClient]:
        return list(self._clients.values())

    async def start(self) -> dict[str, PanelHealth]:
        """Start both clients; a failing panel does not prevent the other."""
        results: dict[str, PanelHealth] = {}
        for client in self.clients:
            try:
                await client.start()
                results[client.service_type] = await client.check()
            except PanelError as exc:
                log.error("panel %s failed to start: %s", client.service_type, type(exc).__name__)
                health = PanelHealth(service_type=client.service_type, error=str(exc))
                client.last_health = health
                results[client.service_type] = health
            except Exception as exc:  # noqa: BLE001 - never crash startup on a panel
                log.exception("unexpected error while starting panel %s", client.service_type)
                health = PanelHealth(service_type=client.service_type, error=type(exc).__name__)
                client.last_health = health
                results[client.service_type] = health
        return results

    async def refresh_health(self) -> dict[str, PanelHealth]:
        results: dict[str, PanelHealth] = {}
        for client in self.clients:
            results[client.service_type] = await self.check_one(client.service_type)
        return results

    async def check_one(self, service_type: str) -> PanelHealth:
        """Re-check a single panel without touching the other one."""
        client = self._clients.get(service_type)
        if client is None:
            return PanelHealth(service_type=service_type, error="unknown service type")
        try:
            return await client.check()
        except Exception as exc:  # noqa: BLE001 - health must never raise
            health = PanelHealth(service_type=service_type, error=type(exc).__name__)
            client.last_health = health
            return health

    def health(self, service_type: str) -> PanelHealth | None:
        client = self._clients.get(service_type)
        return client.last_health if client else None

    def sales_enabled(self, service_type: str) -> bool:
        health = self.health(service_type)
        if health is None:
            return False
        if not self.client(service_type).configured:
            return False
        return health.sales_enabled

    async def close(self) -> None:
        await asyncio.gather(*(client.close() for client in self.clients), return_exceptions=True)


__all__ = ["PanelManager", "PanelHealth"]
