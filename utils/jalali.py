"""Gregorian -> Jalali (Solar Hijri) dates, stdlib only.

Port of the classic ``jalaali`` algorithm - no third party dependency, no
locale settings, no network. Used everywhere a date is shown to a Persian
speaking user (purchase date, expiry, ...) because the Gregorian date means
very little to them.
"""

from __future__ import annotations

from datetime import datetime, timezone

__all__ = ["gregorian_to_jalali", "jalali_date", "jalali_str"]


def _div(a: int, b: int) -> int:
    return a // b


def gregorian_to_jalali(gy: int, gm: int, gd: int) -> tuple[int, int, int]:
    """Gregorian ``(y, m, d)`` -> Jalali ``(jy, jm, jd)``."""
    g_d_m = [0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334]
    gy2 = gy + 1 if gm > 2 else gy
    days = (
        355666
        + 365 * gy
        + _div(gy2 + 3, 4)
        - _div(gy2 + 99, 100)
        + _div(gy2 + 399, 400)
        + gd
        + g_d_m[gm - 1]
    )
    jy = -1595 + 33 * _div(days, 12053)
    days %= 12053
    jy += 4 * _div(days, 1461)
    days %= 1461
    if days > 365:
        jy += _div(days - 1, 365)
        days = (days - 1) % 365
    if days < 186:
        jm = 1 + _div(days, 31)
        jd = 1 + (days % 31)
    else:
        jm = 7 + _div(days - 186, 30)
        jd = 1 + ((days - 186) % 30)
    return jy, jm, jd


def jalali_date(value: datetime | None) -> str:
    """A datetime -> ``1404/09/27`` (the datetime's own date part)."""
    if value is None:
        return "—"
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    jy, jm, jd = gregorian_to_jalali(value.year, value.month, value.day)
    return f"{jy}/{jm:02d}/{jd:02d}"


def jalali_str(ts: float | int | None) -> str:
    """A unix timestamp -> ``1404/09/27``."""
    if ts is None:
        return "—"
    return jalali_date(datetime.fromtimestamp(int(ts), tz=timezone.utc))
