"""Idempotency: the bot must never create the same panel user twice.

These tests use a fake panel client. No real panel is ever contacted.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from config import PanelConfig
from database.models import OrderStatus
from services import provisioning_service
from panels.exceptions import PanelServerError

PANEL_CONFIG = PanelConfig(
    service_type="tunnel",
    base_url="https://panel.invalid",
    api_key="pg_key_not_real",
    group_ids=(1, 5),
)


class FakePanelClient:
    """Stands in for ``BasePanelClient`` and records every write."""

    service_type = "tunnel"

    def __init__(self, *, existing: bool = False, create_error: Exception | None = None,
                 lookup_error: Exception | None = None):
        self.config = PANEL_CONFIG
        self._existing = existing
        self._create_error = create_error
        self._lookup_error = lookup_error
        self.create_calls: list[str] = []
        self.lookup_calls: list[str] = []

    @property
    def configured(self) -> bool:
        return True

    async def get_user(self, username: str):
        self.lookup_calls.append(username)
        if self._lookup_error is not None:
            raise self._lookup_error
        if not self._existing:
            return None
        return SimpleNamespace(
            id=77,
            username=username,
            expire=1_900_000_000,
            data_limit=5 * 1024**3,
            subscription_url=None,
            used_traffic=1024,
            lifetime_used_traffic=2048,
        )

    async def create_user(self, payload):
        self.create_calls.append(payload.username)
        if self._create_error is not None:
            raise self._create_error
        return SimpleNamespace(
            id=101,
            data_limit=payload.data_limit,
            used_traffic=0,
            lifetime_used_traffic=0,
            subscription_url=None,
        )


class FakeManager:
    def __init__(self, client: FakePanelClient):
        self._client = client

    def client(self, service_type: str) -> FakePanelClient:
        return self._client


async def test_creates_exactly_one_panel_user(session, paid_order):
    client = FakePanelClient()
    result = await provisioning_service.provision_order(
        session, paid_order, FakeManager(client)
    )

    assert result.outcome == "created"
    assert result.ok is True
    assert len(client.create_calls) == 1
    assert paid_order.status == OrderStatus.COMPLETED
    assert paid_order.panel_username  # persisted before the panel call


async def test_existing_panel_user_is_adopted_not_duplicated(session, paid_order):
    client = FakePanelClient(existing=True)
    result = await provisioning_service.provision_order(
        session, paid_order, FakeManager(client)
    )

    assert result.outcome == "adopted"
    assert client.create_calls == []  # never creates a second user
    assert paid_order.status == OrderStatus.COMPLETED
    assert result.service is not None
    assert result.service.panel_user_id == 77


async def test_completed_order_is_not_provisioned_twice(session, paid_order):
    client = FakePanelClient()
    first = await provisioning_service.provision_order(
        session, paid_order, FakeManager(client)
    )
    assert first.outcome == "created"

    second = await provisioning_service.provision_order(
        session, paid_order, FakeManager(client)
    )
    assert second.outcome == "already_completed"
    assert len(client.create_calls) == 1


async def test_ambiguous_failure_never_creates_a_user(session, paid_order):
    """A 5xx on lookup means the outcome is unknown: manual review, no create."""
    client = FakePanelClient(
        lookup_error=PanelServerError("boom", service_type="tunnel"),
        create_error=PanelServerError("boom", service_type="tunnel"),
    )
    notified: list[str] = []

    async def notify(text: str) -> None:
        notified.append(text)

    result = await provisioning_service.provision_order(
        session, paid_order, FakeManager(client), notify_admin=notify
    )

    assert result.outcome == "manual_review"
    assert client.create_calls == []
    assert paid_order.status == OrderStatus.MANUAL_REVIEW
    assert notified, "the administrator must be alerted about an ambiguous order"


async def test_transient_create_failure_is_reported_honestly(session, paid_order):
    """A failed create must not be reported as success."""
    client = FakePanelClient(create_error=PanelServerError("500", service_type="tunnel"))
    result = await provisioning_service.provision_order(
        session, paid_order, FakeManager(client)
    )

    assert result.outcome in {"failed", "manual_review"}
    assert result.ok is False
    assert paid_order.status in {OrderStatus.FAILED, OrderStatus.MANUAL_REVIEW}


async def test_unconfigured_panel_goes_to_manual_review(session, paid_order):
    class Unconfigured(FakePanelClient):
        @property
        def configured(self) -> bool:
            return False

    notified: list[str] = []

    async def notify(text: str) -> None:
        notified.append(text)

    client = Unconfigured()
    result = await provisioning_service.provision_order(
        session, paid_order, FakeManager(client), notify_admin=notify
    )

    assert result.outcome == "manual_review"
    assert client.create_calls == []
    assert paid_order.status == OrderStatus.MANUAL_REVIEW
    assert notified


async def test_username_is_persisted_before_the_panel_call(session, paid_order):
    """A retry must be able to look the user up instead of creating a new one."""
    client = FakePanelClient()
    await provisioning_service.provision_order(session, paid_order, FakeManager(client))

    persisted = paid_order.panel_username
    assert persisted.startswith("pg")
    assert persisted in client.lookup_calls


async def test_order_uuid_is_unique_per_order(session, user):
    from services import purchase_service

    first, _ = await purchase_service.start_order(
        session, user_id=user.id, service_type="tunnel", volume_gb=1, duration_days=30
    )
    second, _ = await purchase_service.start_order(
        session, user_id=user.id, service_type="direct", volume_gb=1, duration_days=30
    )
    assert first.order_uuid != second.order_uuid
    assert first.id != second.id


async def test_duplicate_panel_username_is_rejected_by_the_database(session, paid_order, user):
    """The unique constraint is the last line of defence against duplicates."""
    from database.models import Order
    from database.repositories import order_repository

    client = FakePanelClient()
    await provisioning_service.provision_order(session, paid_order, FakeManager(client))

    clash = Order(
        user_id=user.id,
        service_type="tunnel",
        panel="tunnel",
        volume_mb=1024,
        duration_days=30,
        price_per_gb_toman=10_000,
        subtotal_toman=10_000,
        total_toman=10_000,
        status=OrderStatus.PENDING,
        panel_username=paid_order.panel_username,
    )
    session.add(clash)
    with pytest.raises(Exception) as excinfo:
        await session.flush()
    assert "unique" in str(excinfo.value).lower() or "UNIQUE" in str(excinfo.value)
    await session.rollback()  # the failed flush left the session in a pending-rollback state
