"""Runtime configuration stored in the database.

``BotSetting`` rows override the environment defaults so the admin can change
prices, limits and texts without redeploying.
"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from config import settings
from database.models import BotSetting


async def get_raw(session: AsyncSession, key: str, default: str | None = None) -> str | None:
    result = await session.execute(select(BotSetting.value).where(BotSetting.key == key))
    value = result.scalar_one_or_none()
    return default if value is None else value


async def set_raw(session: AsyncSession, key: str, value: str | None) -> None:
    row = await session.get(BotSetting, key)
    if row is None:
        session.add(BotSetting(key=key, value=value))
    else:
        row.value = value
    await session.flush()


async def get_json(session: AsyncSession, key: str, default: Any) -> Any:
    raw = await get_raw(session, key)
    if raw is None:
        return default
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return default


async def set_json(session: AsyncSession, key: str, value: Any) -> None:
    await set_raw(session, key, json.dumps(value, ensure_ascii=False))


async def get_int(session: AsyncSession, key: str, default: int) -> int:
    raw = await get_raw(session, key)
    if raw is None:
        return default
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


async def get_bool(session: AsyncSession, key: str, default: bool) -> bool:
    raw = await get_raw(session, key)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


# --------------------------------------------------------------------------- #
# Typed accessors
# --------------------------------------------------------------------------- #
async def get_price_per_gb(session: AsyncSession, service_type: str) -> int:
    key = f"price_per_gb_{service_type}"
    default = settings.default_price_per_gb(service_type)
    value = await get_int(session, key, default)
    return max(0, value)


async def set_price_per_gb(session: AsyncSession, service_type: str, value: int) -> None:
    await set_raw(session, f"price_per_gb_{service_type}", str(int(value)))


async def get_price_per_day(session: AsyncSession, service_type: str) -> int:
    key = f"price_per_day_{service_type}"
    default = settings.default_price_per_day(service_type)
    value = await get_int(session, key, default)
    return max(0, value)


async def set_price_per_day(session: AsyncSession, service_type: str, value: int) -> None:
    await set_raw(session, f"price_per_day_{service_type}", str(int(value)))


async def get_presets(session: AsyncSession, key: str, default: tuple[int, ...]) -> tuple[int, ...]:
    values = await get_json(session, key, list(default))
    try:
        parsed = tuple(int(v) for v in values)
    except (TypeError, ValueError):
        return default
    return parsed or default


async def get_limits(session: AsyncSession) -> dict[str, Any]:
    return {
        "min_volume_gb": await get_int(session, "min_volume_gb", settings.min_volume_gb),
        "max_volume_gb": await get_int(session, "max_volume_gb", settings.max_volume_gb),
        "volumes": await get_presets(session, "preset_volumes_gb", settings.preset_volumes_gb),
        "durations": await get_presets(session, "preset_durations_days", settings.preset_durations_days),
    }


async def get_welcome_text(session: AsyncSession) -> str:
    text = await get_raw(session, "welcome_text")
    return text or settings.welcome_text


async def get_support_chat_id(session: AsyncSession) -> int | None:
    value = await get_int(session, "support_chat_id", 0)
    return value or settings.support_chat_id


# --------------------------------------------------------------------------- #
# Card-to-card payment details
# --------------------------------------------------------------------------- #
DEFAULT_CARD_NUMBER = "5022291632187561"
DEFAULT_CARD_HOLDER = "جواهری"


async def get_card_number(session: AsyncSession) -> str:
    value = await get_raw(session, "card_number")
    return (value or "").strip() or DEFAULT_CARD_NUMBER


async def get_card_holder(session: AsyncSession) -> str:
    value = await get_raw(session, "card_holder")
    return (value or "").strip() or DEFAULT_CARD_HOLDER


async def card_lines(session: AsyncSession) -> list[str]:
    """The two lines shown by every card-to-card instruction screen."""
    number = await get_card_number(session)
    holder = await get_card_holder(session)
    return [f"💳 <code>{number}</code>", f"👤 {holder}"]


# --------------------------------------------------------------------------- #
# Forced join (جوین اجباری) to a channel
# --------------------------------------------------------------------------- #
DEFAULT_FORCE_JOIN_CHANNEL = "mrvpn294"


async def get_force_join_channel(session: AsyncSession) -> str:
    value = await get_raw(session, "force_join_channel")
    return (value or "").strip() or DEFAULT_FORCE_JOIN_CHANNEL


async def get_force_join_enabled(session: AsyncSession) -> bool:
    return await get_bool(session, "force_join_enabled", True)


async def set_force_join_enabled(session: AsyncSession, enabled: bool) -> None:
    await set_raw(session, "force_join_enabled", "1" if enabled else "0")


# --------------------------------------------------------------------------- #
# Telegram Stars (XTR) top-up
# --------------------------------------------------------------------------- #
DEFAULT_STARS_RATE = 5000  # toman per 1 Telegram Star


async def get_stars_rate(session: AsyncSession) -> int:
    value = await get_int(session, "stars_rate", DEFAULT_STARS_RATE)
    return max(1, value)


# Settings an admin can edit from the panel, in display order.
# key -> (label, kind) where kind is "text" or "toggle"
EDITABLE_SETTINGS: dict[str, tuple[str, str]] = {
    "card_number": ("💳 شماره کارت", "text"),
    "card_holder": ("👤 نام صاحب کارت", "text"),
    "force_join_channel": ("📢 کانال جوین اجباری", "text"),
    "force_join_enabled": ("📢 جوین اجباری (روشن/خاموش)", "toggle"),
    "welcome_text": ("📝 متن خوش‌آمدگویی", "text"),
    "stars_rate": ("⭐️ نرخ هر استار (تومان)", "text"),
}


__all__ = [
    "DEFAULT_CARD_HOLDER",
    "DEFAULT_CARD_NUMBER",
    "DEFAULT_FORCE_JOIN_CHANNEL",
    "DEFAULT_STARS_RATE",
    "EDITABLE_SETTINGS",
    "card_lines",
    "get_bool",
    "get_card_holder",
    "get_card_number",
    "get_force_join_channel",
    "get_force_join_enabled",
    "get_int",
    "get_json",
    "get_limits",
    "get_price_per_day",
    "get_price_per_gb",
    "get_raw",
    "get_stars_rate",
    "get_support_chat_id",
    "get_welcome_text",
    "set_force_join_enabled",
    "set_json",
    "set_price_per_day",
    "set_price_per_gb",
    "set_raw",
]
