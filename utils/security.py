"""Security helpers: encryption at rest, hashing and callback validation."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import string
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from config import settings

_fernet: Fernet | None = None
_fernet_checked = False


class EncryptionNotConfigured(RuntimeError):
    """Raised when ENCRYPTION_KEY is missing but encrypted data is required."""


def _get_fernet() -> Fernet:
    """Build (and cache) the Fernet instance from ENCRYPTION_KEY."""
    global _fernet, _fernet_checked
    if _fernet is not None:
        return _fernet
    if _fernet_checked and _fernet is None:
        raise EncryptionNotConfigured("ENCRYPTION_KEY is not configured")
    _fernet_checked = True

    key = settings.encryption_key
    if not key:
        raise EncryptionNotConfigured(
            "ENCRYPTION_KEY is not set. Generate one with: "
            "python -c \"from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())\""
        )
    try:
        _fernet = Fernet(key.encode("utf-8") if isinstance(key, str) else key)
    except Exception as exc:  # noqa: BLE001 - surface a clear configuration error
        raise EncryptionNotConfigured("ENCRYPTION_KEY is not a valid Fernet key") from exc
    return _fernet


def is_encryption_configured() -> bool:
    try:
        _get_fernet()
    except EncryptionNotConfigured:
        return False
    return True


def encrypt(plaintext: str) -> str:
    """Encrypt a UTF-8 string and return an ASCII-safe token."""
    if plaintext is None:
        raise ValueError("cannot encrypt None")
    return _get_fernet().encrypt(plaintext.encode("utf-8")).decode("ascii")


def decrypt(token: str) -> str:
    """Reverse of :func:`encrypt`. Raises ``ValueError`` when unreadable."""
    if not token:
        return ""
    try:
        return _get_fernet().decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError) as exc:
        raise ValueError("unable to decrypt value (wrong ENCRYPTION_KEY?)") from exc


def random_token(length: int = 32) -> str:
    return secrets.token_urlsafe(length)


def random_username(prefix: str = "u", length: int = 8) -> str:
    """Generate a panel username that is unique-looking and lowercase."""
    alphabet = string.ascii_lowercase + string.digits
    suffix = "".join(secrets.choice(alphabet) for _ in range(length))
    return f"{prefix}{suffix}"


def constant_time_equals(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def sign_payload(payload: str, secret: str) -> str:
    """HMAC-SHA256 signature used to validate payment callbacks."""
    return hmac.new(secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()


def verify_signature(payload: str, signature: str, secret: str) -> bool:
    if not signature or not secret:
        return False
    return hmac.compare_digest(sign_payload(payload, secret), signature)


def mask_secret(value: str | None, keep: int = 4) -> str:
    """Return a log-safe representation of a secret."""
    if not value:
        return "<empty>"
    if len(value) <= keep * 2:
        return "***"
    return f"{value[:keep]}...{value[-keep:]}"


def safe_error(exc: BaseException) -> str:
    """Translate an exception into a message that never contains credentials."""
    text = str(exc)
    lowered = text.lower()
    for needle in ("password", "token", "api_key", "api-key", "authorization", "pg_key_"):
        if needle in lowered:
            return f"{type(exc).__name__} (details withheld: may contain a secret)"
    return f"{type(exc).__name__}: {text[:200]}"


def json_default(value: Any) -> Any:
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if hasattr(value, "value"):
        return value.value
    return str(value)
