"""Domain models.

Conventions used across the schema:
* Money is always an **integer number of Toman** (no floats anywhere).
* Traffic is always bytes; 1 GB == 1024**3 bytes (same rule as
  ``pasarguard.Tools.gb``).
* Every foreign key is explicit, searchable fields are indexed and both
  ``orders.order_uuid`` and ``transactions.reference`` carry unique
  constraints so retries can never create duplicates.
* Sensitive values (subscription links) are stored encrypted.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .session import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_uuid() -> str:
    return str(uuid.uuid4())


# --------------------------------------------------------------------------- #
# Status constants
# --------------------------------------------------------------------------- #
class OrderStatus:
    PENDING = "pending"
    AWAITING_PAYMENT = "awaiting_payment"
    PAID = "paid"
    PROVISIONING = "provisioning"
    COMPLETED = "completed"
    FAILED = "failed"
    MANUAL_REVIEW = "manual_review"
    REFUNDED = "refunded"

    ALL = (
        PENDING,
        AWAITING_PAYMENT,
        PAID,
        PROVISIONING,
        COMPLETED,
        FAILED,
        MANUAL_REVIEW,
        REFUNDED,
    )
    # States that the recovery worker is allowed to look at.
    RECOVERABLE = (PAID, PROVISIONING, MANUAL_REVIEW)


class PaymentStatus:
    PENDING = "pending"
    VERIFIED = "verified"
    REJECTED = "rejected"
    REFUNDED = "refunded"

    ALL = (PENDING, VERIFIED, REJECTED, REFUNDED)


class ServiceStatus:
    ACTIVE = "active"
    EXPIRED = "expired"
    DISABLED = "disabled"
    REVOKED = "revoked"

    ALL = (ACTIVE, EXPIRED, DISABLED, REVOKED)


class TicketState:
    OPEN = "open"
    CLOSED = "closed"

    ALL = (OPEN, CLOSED)


class TransactionKind:
    TOPUP = "topup"
    PURCHASE = "purchase"
    REFUND = "refund"
    ADMIN_ADJUST = "admin_adjust"
    GIFT = "gift"

    ALL = (TOPUP, PURCHASE, REFUND, ADMIN_ADJUST, GIFT)


# --------------------------------------------------------------------------- #
# Core tables
# --------------------------------------------------------------------------- #
class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, nullable=False, unique=True, index=True)
    tg_username: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    first_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    last_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    language: Mapped[str] = mapped_column(String(8), default="fa", nullable=False)

    is_blocked: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )

    wallet: Mapped["Wallet | None"] = relationship(
        back_populates="user", uselist=False, cascade="all, delete-orphan", lazy="selectin"
    )
    orders: Mapped[list["Order"]] = relationship(back_populates="user", cascade="all, delete-orphan")
    services: Mapped[list["Service"]] = relationship(back_populates="user", cascade="all, delete-orphan")

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<User id={self.id} telegram_id={self.telegram_id}>"


class Wallet(Base):
    __tablename__ = "wallets"
    __table_args__ = (
        CheckConstraint("balance_toman >= 0", name="ck_wallet_balance_non_negative"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True, index=True
    )
    balance_toman: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )

    user: Mapped[User] = relationship(back_populates="wallet")


class Transaction(Base):
    """Append-only ledger. Balances are always derived from these rows."""

    __tablename__ = "transactions"
    __table_args__ = (
        UniqueConstraint("reference", name="uq_transactions_reference"),
        CheckConstraint("amount_toman <> 0", name="ck_transactions_amount_nonzero"),
        Index("ix_transactions_wallet_created", "wallet_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    wallet_id: Mapped[int] = mapped_column(
        ForeignKey("wallets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    amount_toman: Mapped[int] = mapped_column(BigInteger, nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    order_id: Mapped[int | None] = mapped_column(
        ForeignKey("orders.id", ondelete="SET NULL"), nullable=True, index=True
    )
    reference: Mapped[str] = mapped_column(String(64), nullable=False, default=new_uuid)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)

    user: Mapped[User] = relationship()


class ServiceType(Base):
    """A sellable service line and the PasarGuard panel it provisions on.

    Everything an administrator needs to add, rename or remove a service type
    lives here. The panel API key is stored encrypted (see ``utils.security``)
    and is never returned to Telegram clients or written to logs.
    """

    __tablename__ = "service_types"
    __table_args__ = (
        UniqueConstraint("key", name="uq_service_types_key"),
        Index("ix_service_types_active_sort", "is_active", "sort_order"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    key: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    label: Mapped[str] = mapped_column(String(64), nullable=False)

    panel_url: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    panel_api_key_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    panel_group_ids: Mapped[str] = mapped_column(String(255), default="", nullable=False)

    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )

    @property
    def group_ids(self) -> tuple[int, ...]:
        out: list[int] = []
        for part in (self.panel_group_ids or "").replace(";", ",").split(","):
            part = part.strip()
            if part.isdigit():
                out.append(int(part))
        return tuple(out)

    @property
    def configured(self) -> bool:
        return bool(self.panel_url and self.panel_api_key_enc and self.group_ids)

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<ServiceType key={self.key} active={self.is_active}>"


class Product(Base):
    """An item offered in the shop. Products are created from the admin panel."""

    __tablename__ = "products"
    __table_args__ = (
        UniqueConstraint("name", name="uq_products_name"),
        Index("ix_products_active_sort", "is_active", "sort_order"),
        CheckConstraint("volume_mb > 0", name="ck_products_volume_positive"),
        CheckConstraint("duration_days > 0", name="ck_products_duration_positive"),
        CheckConstraint("price_toman > 0", name="ck_products_price_positive"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    service_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    volume_mb: Mapped[int] = mapped_column(Integer, nullable=False)
    duration_days: Mapped[int] = mapped_column(Integer, nullable=False)
    price_toman: Mapped[int] = mapped_column(BigInteger, nullable=False)

    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<Product #{self.id} {self.name!r} {self.volume_mb}MB>"


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (
        UniqueConstraint("order_uuid", name="uq_orders_order_uuid"),
        UniqueConstraint("panel_username", name="uq_orders_panel_username"),
        Index("ix_orders_user_status", "user_id", "status"),
        Index("ix_orders_status_created", "status", "created_at"),
        CheckConstraint("total_toman >= 0", name="ck_orders_total_non_negative"),
        CheckConstraint("volume_mb >= 0", name="ck_orders_volume_mb_non_negative"),
        CheckConstraint("duration_days >= 0", name="ck_orders_duration_non_negative"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_uuid: Mapped[str] = mapped_column(String(36), nullable=False, default=new_uuid, index=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )

    service_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    # Volume is stored in MB so that sub-GB offers (e.g. a 50 MB test bundle)
    # stay exact. Every panel limit is derived from this column in bytes.
    volume_mb: Mapped[int] = mapped_column(Integer, nullable=False)
    duration_days: Mapped[int] = mapped_column(Integer, nullable=False)
    price_per_gb_toman: Mapped[int] = mapped_column(BigInteger, nullable=False)
    subtotal_toman: Mapped[int] = mapped_column(BigInteger, nullable=False)
    discount_toman: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    total_toman: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)

    # Set when the order was created from a catalog product (admin editable).
    product_id: Mapped[int | None] = mapped_column(
        ForeignKey("products.id", ondelete="SET NULL"), nullable=True, index=True
    )
    product_name: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # Renewal orders update an existing panel user instead of creating one.
    is_renewal: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    service_id: Mapped[int | None] = mapped_column(
        # use_alter: orders <-> services reference each other, so this FK is
        # added after both tables exist (required by PostgreSQL).
        ForeignKey("services.id", ondelete="SET NULL", use_alter=True, name="fk_orders_service_id"),
        nullable=True,
        index=True,
    )
    renew_days: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    status: Mapped[str] = mapped_column(String(24), nullable=False, default=OrderStatus.PENDING, index=True)
    status_reason: Mapped[str | None] = mapped_column(Text, nullable=True)

    discount_code_id: Mapped[int | None] = mapped_column(
        ForeignKey("discount_codes.id", ondelete="SET NULL"), nullable=True, index=True
    )

    panel: Mapped[str | None] = mapped_column(String(32), nullable=True)
    panel_username: Mapped[str | None] = mapped_column(String(64), nullable=True)
    panel_user_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    subscription_url_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    data_limit_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    expire_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    retry_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    provisioned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )

    user: Mapped[User] = relationship(back_populates="orders")
    payments: Mapped[list["Payment"]] = relationship(
        back_populates="order", cascade="all, delete-orphan"
    )
    # orders and services reference each other (orders.service_id for renewals,
    # services.order_id for the purchase that created the service), so the join
    # path must be explicit or SQLAlchemy raises AmbiguousForeignKeysError.
    service: Mapped["Service | None"] = relationship(
        back_populates="order",
        uselist=False,
        cascade="all, delete-orphan",
        foreign_keys="Service.order_id",
    )

    @property
    def volume_gb(self) -> int | float:
        """Read-only GB view of ``volume_mb`` (whole GB stay ``int``)."""
        mb = self.volume_mb or 0
        whole, rest = divmod(mb, 1024)
        return whole if rest == 0 else round(mb / 1024, 2)

    @property
    def is_recoverable(self) -> bool:
        return self.status in OrderStatus.RECOVERABLE


class Payment(Base):
    __tablename__ = "payments"
    __table_args__ = (
        UniqueConstraint("external_id", name="uq_payments_external_id"),
        Index("ix_payments_order_status", "order_id", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_id: Mapped[int] = mapped_column(
        ForeignKey("orders.id", ondelete="CASCADE"), nullable=False, index=True
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False, default="manual")
    amount_toman: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default=PaymentStatus.PENDING, index=True)

    external_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    authority: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    callback_payload: Mapped[str | None] = mapped_column(Text, nullable=True)
    receipt_file_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    reject_reason: Mapped[str | None] = mapped_column(Text, nullable=True)

    verified_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)

    order: Mapped[Order] = relationship(back_populates="payments")


class Service(Base):
    """A provisioned subscription living on one of the two panels."""

    __tablename__ = "services"
    __table_args__ = (
        UniqueConstraint("panel_username", name="uq_services_panel_username"),
        Index("ix_services_user_status", "user_id", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    order_id: Mapped[int | None] = mapped_column(
        ForeignKey("orders.id", ondelete="SET NULL"), nullable=True, index=True
    )

    panel: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    panel_username: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    panel_user_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    group_ids: Mapped[list[Any] | None] = mapped_column(JSON, nullable=True)

    initial_volume_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    data_limit_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    expire_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default=ServiceStatus.ACTIVE, nullable=False, index=True)

    subscription_url_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    used_traffic_bytes: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    lifetime_used_bytes: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )

    user: Mapped[User] = relationship(back_populates="services")
    order: Mapped[Order | None] = relationship(
        back_populates="service", foreign_keys=[order_id]
    )


# --------------------------------------------------------------------------- #
# Marketing / support / admin
# --------------------------------------------------------------------------- #
class DiscountCode(Base):
    __tablename__ = "discount_codes"
    __table_args__ = (UniqueConstraint("code", name="uq_discount_codes_code"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(48), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False, default="percent")  # percent | fixed
    value: Mapped[int] = mapped_column(Integer, nullable=False)
    service_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    max_uses: Mapped[int | None] = mapped_column(Integer, nullable=True)
    per_user_limit: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    used_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class GiftCode(Base):
    """One-time wallet top-up code (🎁 کد هدیه).

    ``used_by`` is the Telegram ID of whoever redeemed it; a code can be
    redeemed exactly once and the claim is done with an atomic UPDATE so two
    simultaneous redemptions can never both win.
    """

    __tablename__ = "gift_codes"
    __table_args__ = (UniqueConstraint("code", name="uq_gift_codes_code"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    amount_toman: Mapped[int] = mapped_column(BigInteger, nullable=False)
    used_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class DiscountUsage(Base):
    __tablename__ = "discount_usages"
    __table_args__ = (
        UniqueConstraint("discount_code_id", "order_id", name="uq_discount_usage_per_order"),
        Index("ix_discount_usage_code_user", "discount_code_id", "user_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    discount_code_id: Mapped[int] = mapped_column(
        ForeignKey("discount_codes.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    order_id: Mapped[int] = mapped_column(
        ForeignKey("orders.id", ondelete="CASCADE"), nullable=False, index=True
    )
    amount_toman: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class SupportTicket(Base):
    __tablename__ = "support_tickets"
    __table_args__ = (
        UniqueConstraint("ticket_no", name="uq_support_tickets_no"),
        Index("ix_support_tickets_user_state", "user_id", "state"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ticket_no: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    subject: Mapped[str | None] = mapped_column(String(255), nullable=True)
    state: Mapped[str] = mapped_column(String(16), default=TicketState.OPEN, nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )

    user: Mapped[User] = relationship()
    messages: Mapped[list["SupportMessage"]] = relationship(
        back_populates="ticket", cascade="all, delete-orphan", order_by="SupportMessage.created_at"
    )


class SupportMessage(Base):
    __tablename__ = "support_messages"
    __table_args__ = (Index("ix_support_messages_ticket", "ticket_id", "created_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ticket_id: Mapped[int] = mapped_column(
        ForeignKey("support_tickets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    sender_type: Mapped[str] = mapped_column(String(16), nullable=False)  # user | admin | system
    sender_telegram_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    text: Mapped[str | None] = mapped_column(Text, nullable=True)
    media_file_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    media_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)

    ticket: Mapped[SupportTicket] = relationship(back_populates="messages")


class TopupRequest(Base):
    """A wallet top-up proposed by a user and approved by an admin.

    There is no online gateway in this build, so a top-up only becomes real
    money after an administrator confirms the receipt.
    """

    __tablename__ = "topup_requests"
    __table_args__ = (
        Index("ix_topup_requests_user_state", "user_id", "state"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    amount_toman: Mapped[int] = mapped_column(BigInteger, nullable=False)
    state: Mapped[str] = mapped_column(String(16), default="pending", nullable=False, index=True)
    receipt_file_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    decided_by: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    decision_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    transaction_id: Mapped[int | None] = mapped_column(
        ForeignKey("transactions.id", ondelete="SET NULL"), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    user: Mapped[User] = relationship()


class AdminLog(Base):
    __tablename__ = "admin_logs"
    __table_args__ = (Index("ix_admin_logs_admin_created", "admin_telegram_id", "created_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    admin_telegram_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    action: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    target: Mapped[str | None] = mapped_column(String(128), nullable=True)
    details: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)


class PanelLog(Base):
    __tablename__ = "panel_logs"
    __table_args__ = (Index("ix_panel_logs_panel_created", "panel", "created_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    panel: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    level: Mapped[str] = mapped_column(String(16), default="info", nullable=False)
    event: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)


class BotSetting(Base):
    """Runtime configuration editable by the admin (prices, texts, limits)."""

    __tablename__ = "bot_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )


class PanelConfiguration(Base):
    __tablename__ = "panel_configurations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    panel: Mapped[str] = mapped_column(String(32), nullable=False, unique=True, index=True)
    base_url: Mapped[str | None] = mapped_column(String(255), nullable=True)
    group_ids: Mapped[list[Any] | None] = mapped_column(JSON, nullable=True)
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    api_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    last_health: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )


__all__ = [
    "AdminLog",
    "Base",
    "BotSetting",
    "DiscountCode",
    "DiscountUsage",
    "Order",
    "OrderStatus",
    "PanelConfiguration",
    "PanelLog",
    "Payment",
    "PaymentStatus",
    "Product",
    "ServiceStatus",
    "ServiceType",
    "SupportMessage",
    "SupportTicket",
    "TicketState",
    "TopupRequest",
    "Transaction",
    "TransactionKind",
    "User",
    "Wallet",
    "new_uuid",
    "utcnow",
]
