"""Service types (a.k.a. panels): the administrator-editable catalogue.

A service type answers two questions:
* what does the customer see in the shop (``label``)?
* where is it provisioned (``panel_url`` + API key + group ids)?

The API key is encrypted at rest with ``ENCRYPTION_KEY`` and is never exposed
outside this module: :func:`panel_config` is the only way to obtain a usable
:class:`~config.PanelConfig`.
"""

from __future__ import annotations

import re

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from config import (
    SERVICE_DIRECT,
    SERVICE_LABELS,
    SERVICE_TUNNEL,
    PanelConfig,
    SEED_SERVICE_TYPES,
    settings,
)
from database.models import ServiceType
from utils.logger import get_logger
from utils.security import decrypt, encrypt

log = get_logger(__name__)

_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{1,31}$")


class ServiceTypeError(ValueError):
    """Raised for invalid or conflicting service type input."""


# --------------------------------------------------------------------------- #
# reads
# --------------------------------------------------------------------------- #
async def list_service_types(
    session: AsyncSession, *, active_only: bool = False
) -> list[ServiceType]:
    stmt = select(ServiceType)
    if active_only:
        stmt = stmt.where(ServiceType.is_active.is_(True))
    stmt = stmt.order_by(ServiceType.sort_order.asc(), ServiceType.id.asc())
    return list((await session.execute(stmt)).scalars().all())


async def get_by_key(session: AsyncSession, key: str) -> ServiceType | None:
    result = await session.execute(select(ServiceType).where(ServiceType.key == key))
    return result.scalar_one_or_none()


async def get_by_id(session: AsyncSession, service_type_id: int) -> ServiceType | None:
    return await session.get(ServiceType, service_type_id)


async def count(session: AsyncSession) -> int:
    result = await session.execute(select(func.count()).select_from(ServiceType))
    return int(result.scalar() or 0)


async def label_of(session: AsyncSession, key: str | None) -> str:
    """Display name for a service type key; falls back to the raw key."""
    if not key:
        return "نامشخص"
    row = await get_by_key(session, key)
    if row is not None and row.label:
        return row.label
    return SERVICE_LABELS.get(key, key)


async def panel_config(service_type: ServiceType) -> PanelConfig:
    """Build a usable :class:`PanelConfig` from a stored service type row."""
    api_key = ""
    if service_type.panel_api_key_enc:
        try:
            api_key = decrypt(service_type.panel_api_key_enc)
        except ValueError:
            # Wrong/rotated ENCRYPTION_KEY: surface as "not configured"
            # instead of pushing a broken client into the shop.
            log.error("cannot decrypt API key for service type %s", service_type.key)
            api_key = ""
    return PanelConfig(
        service_type=service_type.key,
        base_url=(service_type.panel_url or "").rstrip("/"),
        api_key=api_key or None,
        group_ids=service_type.group_ids,
    )


# --------------------------------------------------------------------------- #
# validation
# --------------------------------------------------------------------------- #
def validate_key(key: str) -> str:
    candidate = (key or "").strip().lower()
    if not _KEY_RE.fullmatch(candidate):
        raise ServiceTypeError(
            "شناسه باید با حرف کوچک شروع شود و فقط شامل a-z، 0-9 و _ باشد (۲ تا ۳۲ کاراکتر)."
        )
    return candidate


def validate_label(label: str) -> str:
    candidate = (label or "").strip()
    if not 2 <= len(candidate) <= 64:
        raise ServiceTypeError("برچسب باید بین ۲ تا ۶۴ کاراکتر باشد.")
    return candidate


def validate_url(url: str) -> str:
    candidate = (url or "").strip().rstrip("/")
    if not candidate:
        return ""
    if not candidate.startswith(("http://", "https://")):
        raise ServiceTypeError("آدرس پنل باید با http:// یا https:// شروع شود.")
    if len(candidate) > 255:
        raise ServiceTypeError("آدرس پنل خیلی بلند است.")
    return candidate


def validate_group_ids(raw: str) -> str:
    candidate = (raw or "").strip().replace(";", ",")
    if not candidate:
        return ""
    out: list[str] = []
    for part in candidate.split(","):
        part = part.strip()
        if not part:
            continue
        if not part.isdigit():
            raise ServiceTypeError(f"شناسه گروه نامعتبر است: {part!r}")
        out.append(str(int(part)))
    joined = ",".join(out)
    if len(joined) > 255:
        raise ServiceTypeError("لیست گروه‌ها خیلی بلند است.")
    return joined


# --------------------------------------------------------------------------- #
# writes
# --------------------------------------------------------------------------- #
async def create(
    session: AsyncSession,
    *,
    key: str,
    label: str,
    panel_url: str = "",
    api_key: str = "",
    group_ids: str = "",
    is_active: bool = True,
    sort_order: int | None = None,
) -> ServiceType:
    clean_key = validate_key(key)
    if await get_by_key(session, clean_key) is not None:
        raise ServiceTypeError("این شناسه قبلاً استفاده شده است.")

    row = ServiceType(
        key=clean_key,
        label=validate_label(label),
        panel_url=validate_url(panel_url),
        panel_api_key_enc=encrypt(api_key.strip()) if api_key.strip() else None,
        panel_group_ids=validate_group_ids(group_ids),
        is_active=is_active,
        sort_order=int(
            sort_order
            if sort_order is not None
            else await session.execute(select(func.coalesce(func.max(ServiceType.sort_order), 0)))
        ),
    )
    session.add(row)
    await session.flush()
    log.info("service type created: key=%s active=%s", row.key, row.is_active)
    return row


async def update(session: AsyncSession, row: ServiceType, **fields) -> ServiceType:
    """Apply a partial update. ``api_key=""`` means "leave it unchanged"."""
    if "key" in fields and fields["key"] is not None:
        new_key = validate_key(fields["key"])
        if new_key != row.key and await get_by_key(session, new_key) is not None:
            raise ServiceTypeError("این شناسه قبلاً استفاده شده است.")
        row.key = new_key
    if "label" in fields and fields["label"] is not None:
        row.label = validate_label(fields["label"])
    if "panel_url" in fields and fields["panel_url"] is not None:
        row.panel_url = validate_url(fields["panel_url"])
    if "group_ids" in fields and fields["group_ids"] is not None:
        row.panel_group_ids = validate_group_ids(fields["group_ids"])
    if "is_active" in fields and fields["is_active"] is not None:
        row.is_active = bool(fields["is_active"])
    if "sort_order" in fields and fields["sort_order"] is not None:
        row.sort_order = int(fields["sort_order"])

    api_key = fields.get("api_key")
    if api_key is not None:
        cleaned = api_key.strip()
        if cleaned:
            row.panel_api_key_enc = encrypt(cleaned)
        elif fields.get("clear_api_key"):
            row.panel_api_key_enc = None

    await session.flush()
    return row


async def delete(session: AsyncSession, row: ServiceType) -> None:
    await session.delete(row)
    await session.flush()
    log.warning("service type deleted: key=%s", row.key)


async def toggle(session: AsyncSession, row: ServiceType) -> ServiceType:
    row.is_active = not row.is_active
    await session.flush()
    return row


# --------------------------------------------------------------------------- #
# first-run seeding
# --------------------------------------------------------------------------- #
async def seed_from_env(session: AsyncSession) -> int:
    """Create the default service types from environment variables once.

    Returns the number of rows created. Safe to call on every start: it does
    nothing when the table already has rows or when the env vars are missing.
    """
    if await count(session) > 0:
        return 0

    created = 0
    for key in SEED_SERVICE_TYPES:
        if key == SERVICE_TUNNEL:
            url, api_key, groups = (
                settings.tunnel.base_url,
                settings.tunnel.api_key or "",
                settings.tunnel.group_ids,
            )
        elif key == SERVICE_DIRECT:
            url, api_key, groups = (
                settings.direct.base_url,
                settings.direct.api_key or "",
                settings.direct.group_ids,
            )
        else:  # pragma: no cover - defensive
            continue
        if not url:
            continue
        await create(
            session,
            key=key,
            label=SERVICE_LABELS.get(key, key),
            panel_url=url,
            api_key=api_key,
            group_ids=",".join(str(g) for g in groups),
            is_active=True,
            sort_order=created,
        )
        created += 1
    if created:
        log.info("seeded %s service type(s) from the environment", created)
    return created


__all__ = [
    "ServiceTypeError",
    "count",
    "create",
    "delete",
    "get_by_id",
    "get_by_key",
    "label_of",
    "list_service_types",
    "panel_config",
    "seed_from_env",
    "toggle",
    "update",
    "validate_group_ids",
    "validate_key",
    "validate_label",
    "validate_url",
]
