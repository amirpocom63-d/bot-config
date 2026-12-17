"""Input validation helpers shared by handlers and services."""

from __future__ import annotations

import re
from datetime import datetime, timezone

_USERNAME_RE = re.compile(r"^[a-z0-9_]{3,32}$")
_PHONE_RE = re.compile(r"^\+?\d{8,15}$")
_TRAILING_ZERO = re.compile(r"\.0+$")


def parse_int(value: object) -> int | None:
    """Parse an int from user input; return None when invalid."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        text = value.strip().replace(",", "").replace("٬", "").replace(" ", "")
        if text.startswith("+"):
            text = text[1:]
        if re.fullmatch(r"-?\d+", text):
            return int(text)
    return None


def parse_positive_int(value: object) -> int | None:
    parsed = parse_int(value)
    if parsed is None or parsed <= 0:
        return None
    return parsed


def validate_panel_username(value: str) -> str | None:
    """Panel usernames must be lowercase, short and stable."""
    if not value:
        return None
    candidate = value.strip().lower()
    if _USERNAME_RE.fullmatch(candidate):
        return candidate
    return None


def validate_volume_gb(value: object, *, minimum: int, maximum: int) -> int | None:
    parsed = parse_positive_int(value)
    if parsed is None:
        return None
    if parsed < minimum or parsed > maximum:
        return None
    return parsed


def validate_duration_days(value: object, allowed: tuple[int, ...]) -> int | None:
    parsed = parse_positive_int(value)
    if parsed is None:
        return None
    if parsed not in allowed:
        return None
    return parsed


def format_toman(amount: int) -> str:
    """Group an integer Toman amount with Persian-friendly separators."""
    if amount < 0:
        return f"-{format_toman(-amount)}"
    return f"{amount:,}".replace(",", "٬")


def format_bytes(size: int | None) -> str:
    """Human readable binary size (1 GB == 1024 MiB, same as Tools.gb)."""
    if size is None:
        return "نامشخص"
    if size < 0:
        size = 0
    units = ("B", "KiB", "MiB", "GiB", "TiB")
    value = float(size)
    idx = 0
    while value >= 1024 and idx < len(units) - 1:
        value /= 1024
        idx += 1
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return f"{text} {units[idx]}"


def gb_to_bytes(gb: int | float) -> int:
    """Convert GB to bytes using the exact same rule as ``pasarguard.Tools.gb``.

    The PasarGuard SDK multiplies by 1024**3 (binary GiB). This project keeps
    that convention everywhere so panel limits, bot display and invoices match.
    """
    from pasarguard import Tools

    return int(Tools.gb(gb))


def mb_to_bytes(mb: int | float) -> int:
    """Convert MB to bytes using ``pasarguard.Tools.mb`` (1024**2).

    Used for sub-gigabyte offers so a 50 MB bundle really is 50 MiB on the
    panel instead of being rounded away by an integer GB column.
    """
    from pasarguard import Tools

    return int(Tools.mb(mb))


def format_volume(volume_mb: int | float) -> str:
    """Human readable volume. Anything below 1024 MB stays in MB."""
    mb = float(volume_mb or 0)
    if mb <= 0:
        return "0 MB"
    if mb < 1024:
        text = f"{mb:.0f}".rstrip("0").rstrip(".")
        return f"{text} MB"
    value = mb / 1024
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return f"{text} GB"


def bytes_to_mb(size: int | None) -> float:
    if not size:
        return 0.0
    return round(size / (1024**2), 3)


def bytes_to_gb(size: int | None) -> float:
    if not size:
        return 0.0
    return round(size / (1024**3), 4)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def ensure_aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def clean_numeric_text(value: str) -> str:
    return _TRAILING_ZERO.sub("", value.strip())
