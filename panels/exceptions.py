"""Typed exceptions raised by the PasarGuard panel clients."""

from __future__ import annotations


class PanelError(Exception):
    """Base class for every panel related error."""

    default_message = "خطای پنل"

    def __init__(self, message: str | None = None, *, status_code: int | None = None, service_type: str | None = None):
        super().__init__(message or self.default_message)
        self.status_code = status_code
        self.service_type = service_type

    @property
    def is_transient(self) -> bool:
        return False


class PanelNotConfigured(PanelError):
    default_message = "پنل پیکربندی نشده است"


class PanelAuthError(PanelError):
    default_message = "احراز هویت پنل ناموفق بود (401/403)"


class PanelNotFound(PanelError):
    default_message = "مورد در پنل پیدا نشد (404)"


class PanelValidationError(PanelError):
    default_message = "پنل درخواست را نامعتبر دانست (422)"


class PanelConflict(PanelError):
    default_message = "تعارض در پنل (409) - احتمال وجود رکورد تکراری"


class PanelRateLimited(PanelError):
    default_message = "پنل درخواست‌ها را محدود کرده است (429)"

    @property
    def is_transient(self) -> bool:
        return True


class PanelUnavailable(PanelError):
    default_message = "پنل در دسترس نیست"

    @property
    def is_transient(self) -> bool:
        return True


class PanelServerError(PanelError):
    default_message = "خطای داخلی پنل (5xx)"

    @property
    def is_transient(self) -> bool:
        return True


class PanelTimeout(PanelError):
    default_message = "پنل به درخواست پاسخ نداد (timeout)"

    @property
    def is_transient(self) -> bool:
        return True


class PanelGroupNotConfigured(PanelError):
    default_message = "گروه سرویس در تنظیمات پنل مشخص نشده است"


class PanelGroupMissing(PanelError):
    default_message = "گروه تنظیم‌شده در پنل وجود ندارد"


class PanelSDKError(PanelError):
    default_message = "خطای کتابخانه PasarGuard SDK"


__all__ = [
    "PanelAuthError",
    "PanelConflict",
    "PanelError",
    "PanelGroupMissing",
    "PanelGroupNotConfigured",
    "PanelNotFound",
    "PanelNotConfigured",
    "PanelRateLimited",
    "PanelSDKError",
    "PanelServerError",
    "PanelTimeout",
    "PanelUnavailable",
    "PanelValidationError",
]
