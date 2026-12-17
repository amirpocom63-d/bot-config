"""Central configuration.

Every secret is read from environment variables only. Nothing here is
hard-coded and no default contains a real credential.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


def _raw(key: str, default: str = "") -> str:
    value = os.getenv(key)
    if value is None:
        return default
    return value.strip()


def _int_list(key: str) -> tuple[int, ...]:
    raw = _raw(key)
    out: list[int] = []
    for part in raw.replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            out.append(int(part))
        except ValueError:
            raise ValueError(f"Environment variable {key} contains a non-integer value: {part!r}") from None
    return tuple(out)


def _int(key: str, default: int) -> int:
    raw = _raw(key)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"Environment variable {key} must be an integer, got {raw!r}") from exc


def _bool(key: str, default: bool) -> bool:
    raw = _raw(key).lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


# --------------------------------------------------------------------------- #
# Service types
# --------------------------------------------------------------------------- #
SERVICE_TUNNEL = "tunnel"
SERVICE_DIRECT = "direct"
SERVICE_TYPES = (SERVICE_TUNNEL, SERVICE_DIRECT)

SERVICE_LABELS = {
    SERVICE_TUNNEL: "سرویس تانل",
    SERVICE_DIRECT: "سرویس مستقیم",
}

# Service types that are seeded into the database on the very first run (from
# TUNNEL_* / DIRECT_* environment variables). After that the administrator can
# rename, disable or delete them and add new ones (wireguard, ...) from the
# admin panel without touching the code.
SEED_SERVICE_TYPES: tuple[str, ...] = (SERVICE_TUNNEL, SERVICE_DIRECT)


@dataclass(frozen=True)
class PanelConfig:
    service_type: str
    base_url: str
    api_key: str | None = None
    username: str | None = None
    password: str | None = None
    group_ids: tuple[int, ...] = ()
    timeout: float = 20.0
    verify_ssl: bool = True

    @property
    def configured(self) -> bool:
        if not self.base_url:
            return False
        return bool(self.api_key or (self.username and self.password))

    @property
    def groups_configured(self) -> bool:
        return bool(self.group_ids)


@dataclass(frozen=True)
class Settings:
    bot_token: str = ""
    admin_ids: tuple[int, ...] = ()
    database_url: str = ""
    redis_url: str = ""
    encryption_key: str = ""
    log_level: str = "INFO"

    payment_provider: str = "manual"
    payment_api_key: str = ""
    payment_merchant_id: str = ""
    payment_callback_url: str = ""

    support_chat_id: int | None = None

    # Pricing (integer Toman, smallest internal unit used by this project)
    tunnel_price_per_gb: int = 10_000
    direct_price_per_gb: int = 4_000
    # Time-extension price. 0 means "not configured" - the renewal-by-days
    # option is then disabled instead of being sold for free.
    tunnel_price_per_day: int = 0
    direct_price_per_day: int = 0

    # Purchase limits (GB, decimal-ish: 1 GB == 1024 MiB via Tools.gb)
    min_volume_gb: int = 1
    max_volume_gb: int = 500
    preset_volumes_gb: tuple[int, ...] = (1, 2, 5, 10, 20, 30, 50)
    preset_durations_days: tuple[int, ...] = (30, 60, 90)

    welcome_text: str = ""

    tunnel: PanelConfig = field(default_factory=lambda: PanelConfig(SERVICE_TUNNEL, ""))
    direct: PanelConfig = field(default_factory=lambda: PanelConfig(SERVICE_DIRECT, ""))

    def panel(self, service_type: str) -> PanelConfig:
        if service_type == SERVICE_TUNNEL:
            return self.tunnel
        if service_type == SERVICE_DIRECT:
            return self.direct
        raise KeyError(f"unknown service type: {service_type}")

    @property
    def price_per_gb(self) -> dict[str, int]:
        return {
            SERVICE_TUNNEL: self.tunnel_price_per_gb,
            SERVICE_DIRECT: self.direct_price_per_gb,
        }

    @property
    def price_per_day(self) -> dict[str, int]:
        return {
            SERVICE_TUNNEL: self.tunnel_price_per_day,
            SERVICE_DIRECT: self.direct_price_per_day,
        }

    def default_price_per_gb(self, service_type: str) -> int:
        """Environment fallback tariff. Unknown service types default to 0 =
        "not configured", which keeps renewal disabled instead of free."""
        if service_type == SERVICE_TUNNEL:
            return self.tunnel_price_per_gb
        if service_type == SERVICE_DIRECT:
            return self.direct_price_per_gb
        return 0

    def default_price_per_day(self, service_type: str) -> int:
        if service_type == SERVICE_TUNNEL:
            return self.tunnel_price_per_day
        if service_type == SERVICE_DIRECT:
            return self.direct_price_per_day
        return 0

    @property
    def is_payment_configured(self) -> bool:
        return self.payment_provider.lower() not in {"", "manual", "none"}


def _panel(service_type: str) -> PanelConfig:
    prefix = service_type.upper()
    return PanelConfig(
        service_type=service_type,
        base_url=_raw(f"{prefix}_PANEL_URL").rstrip("/"),
        api_key=_raw(f"{prefix}_PANEL_API_KEY") or None,
        username=_raw(f"{prefix}_PANEL_USERNAME") or None,
        password=_raw(f"{prefix}_PANEL_PASSWORD") or None,
        group_ids=_int_list(f"{prefix}_PANEL_GROUP_IDS"),
        timeout=float(_raw(f"{prefix}_PANEL_TIMEOUT") or 20.0),
        verify_ssl=_bool(f"{prefix}_PANEL_VERIFY_SSL", True),
    )


def load_settings() -> Settings:
    """Build the settings object from the process environment."""
    return Settings(
        bot_token=_raw("BOT_TOKEN"),
        admin_ids=_int_list("ADMIN_IDS"),
        database_url=_raw("DATABASE_URL"),
        redis_url=_raw("REDIS_URL"),
        encryption_key=_raw("ENCRYPTION_KEY"),
        log_level=(_raw("LOG_LEVEL") or "INFO").upper(),
        payment_provider=_raw("PAYMENT_PROVIDER") or "manual",
        payment_api_key=_raw("PAYMENT_API_KEY"),
        payment_merchant_id=_raw("PAYMENT_MERCHANT_ID"),
        payment_callback_url=_raw("PAYMENT_CALLBACK_URL"),
        support_chat_id=_int("SUPPORT_CHAT_ID", 0) or None,
        tunnel_price_per_gb=_int("TUNNEL_PRICE_PER_GB", 10_000),
        direct_price_per_gb=_int("DIRECT_PRICE_PER_GB", 4_000),
        tunnel_price_per_day=_int("TUNNEL_PRICE_PER_DAY", 0),
        direct_price_per_day=_int("DIRECT_PRICE_PER_DAY", 0),
        min_volume_gb=_int("MIN_VOLUME_GB", 1),
        max_volume_gb=_int("MAX_VOLUME_GB", 500),
        preset_volumes_gb=tuple(
            int(v) for v in (_raw("PRESET_VOLUMES_GB") or "1,2,5,10,20,30,50").split(",") if v.strip()
        ),
        preset_durations_days=tuple(
            int(v) for v in (_raw("PRESET_DURATIONS_DAYS") or "30,60,90").split(",") if v.strip()
        ),
        welcome_text=_raw("WELCOME_TEXT"),
        tunnel=_panel(SERVICE_TUNNEL),
        direct=_panel(SERVICE_DIRECT),
    )


settings = load_settings()
