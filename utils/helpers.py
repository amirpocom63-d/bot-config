"""Small formatting / Telegram helpers."""

from __future__ import annotations

import html
from datetime import datetime, timezone

from config import SERVICE_LABELS

STATUS_LABELS = {
    "pending": "در انتظار",
    "awaiting_payment": "در انتظار پرداخت",
    "paid": "پرداخت شده",
    "provisioning": "در حال ساخت",
    "completed": "تکمیل شده",
    "failed": "ناموفق",
    "manual_review": "نیازمند بررسی مدیر",
    "refunded": "بازپرداخت شده",
}

PAYMENT_STATUS_LABELS = {
    "pending": "در انتظار",
    "verified": "تأیید شده",
    "rejected": "رد شده",
    "refunded": "بازپرداخت شده",
}

ORDER_STATE_LABELS = {
    "new": "تازه",
    "open": "باز",
    "closed": "بسته",
}


def esc(value: object) -> str:
    """Escape a value for Telegram HTML parse mode."""
    return html.escape("" if value is None else str(value), quote=False)


def service_label(service_type: str) -> str:
    return SERVICE_LABELS.get(service_type, service_type)


def order_status_label(status: str) -> str:
    return STATUS_LABELS.get(status, status)


def payment_status_label(status: str) -> str:
    return PAYMENT_STATUS_LABELS.get(status, status)


def ticket_state_label(status: str) -> str:
    return ORDER_STATE_LABELS.get(status, status)


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def human_datetime(value: datetime | None) -> str:
    if value is None:
        return "—"
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    local = value.astimezone()
    return local.strftime("%Y-%m-%d %H:%M")


def human_date(value: datetime | None) -> str:
    """Gregorian date part of :func:`human_datetime`, e.g. ``2026-12-18``."""
    if value is None:
        return "—"
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone().strftime("%Y-%m-%d")


def human_jalali(value: datetime | None) -> str:
    """The same date in the Jalali calendar, e.g. ``1404/09/27``."""
    from utils.jalali import jalali_date

    if value is None:
        return "—"
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return jalali_date(value.astimezone())


def progress_bar(percent: float | None, width: int = 10) -> str:
    """``78.5`` -> ``█████████░`` - a plain text usage meter."""
    if percent is None:
        percent = 0.0
    filled = int(round(max(0.0, min(100.0, float(percent))) / 100.0 * width))
    return "█" * filled + "░" * (width - filled)


def days_left(expire: datetime | None) -> int | None:
    if expire is None:
        return None
    if expire.tzinfo is None:
        expire = expire.replace(tzinfo=timezone.utc)
    delta = expire - now_utc()
    return int(delta.total_seconds() // 86400)


def plural_days(count: int | None) -> str:
    if count is None:
        return "نامحدود"
    if count <= 0:
        return "منقضی"
    return f"{count} روز"


def build_deep_link(bot_username: str, payload: str) -> str:
    return f"https://t.me/{bot_username}?start={payload}"


def truncate(text: str, limit: int = 80) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"
