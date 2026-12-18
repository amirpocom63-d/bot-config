"""Router registry: every user-facing router is mounted here, in order.

Order matters: the more specific routers (payment / services) are registered
before the generic ones so a callback like ``pay:status:...`` is never
swallowed by a broad prefix handler.
"""

from __future__ import annotations

from aiogram import Router

from . import admin, common, misc, payment, services, shop, start, support, wallet


def build_root_router() -> Router:
    root = Router(name="root")
    root.include_router(start.router)
    root.include_router(shop.router)
    root.include_router(payment.router)
    root.include_router(services.router)
    root.include_router(wallet.router)
    root.include_router(support.router)
    root.include_router(admin.router)
    # Always last: it only collects callbacks / messages nothing else wanted.
    root.include_router(misc.router)
    return root


__all__ = ["build_root_router"]
