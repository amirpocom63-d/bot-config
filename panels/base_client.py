"""Base PasarGuard panel client.

Responsibilities:
* Own exactly one long-lived ``PasarguardAPI`` instance (no per-request rebuilds).
* Support both authentication styles offered by the panel:
  - ``X-API-Key`` (``pg_key_...``) - preferred, no token refresh needed
  - username/password with token caching via ``PasarguardTokenCache``
* Map transport/HTTP failures onto the typed exceptions in ``exceptions.py``.
* Retry ONLY idempotent (GET) calls, and only for transient failures.
* Never log credentials, tokens or subscription links.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, TypeVar

import httpx
from pasarguard import (
    GroupSimple,
    GroupsSimpleResponse,
    PasarguardAPI,
    PasarguardTokenCache,
    SystemStats,
    UserCreate,
    UserModify,
    UserResponse,
    UserStatus,
)
from pydantic import ValidationError

from config import PanelConfig
from utils.logger import get_logger

from .exceptions import (
    PanelAuthError,
    PanelConflict,
    PanelError,
    PanelGroupMissing,
    PanelGroupNotConfigured,
    PanelNotFound,
    PanelNotConfigured,
    PanelRateLimited,
    PanelSDKError,
    PanelServerError,
    PanelTimeout,
    PanelUnavailable,
    PanelValidationError,
)

log = get_logger(__name__)

T = TypeVar("T")

TRANSIENT_STATUS = {429, 500, 502, 503, 504}


@dataclass
class PanelHealth:
    service_type: str
    reachable: bool = False
    authenticated: bool = False
    api_version: str | None = None
    groups_verified: bool = False
    missing_group_ids: list[int] = field(default_factory=list)
    available_groups: list[tuple[int, str]] = field(default_factory=list)
    error: str | None = None
    checked_at: datetime | None = None

    @property
    def sales_enabled(self) -> bool:
        """Sales are only possible when everything needed for provisioning works."""
        return self.reachable and self.authenticated and self.groups_verified


def _map_http_error(exc: httpx.HTTPStatusError, service_type: str) -> PanelError:
    status = exc.response.status_code
    detail = ""
    try:
        payload = exc.response.json()
        if isinstance(payload, dict):
            detail = str(payload.get("detail") or payload.get("message") or "")
    except Exception:  # noqa: BLE001 - body may not be JSON
        detail = ""

    common = {"status_code": status, "service_type": service_type}
    if status in (401, 403):
        return PanelAuthError(detail or None, **common)
    if status == 404:
        return PanelNotFound(detail or None, **common)
    if status == 409:
        return PanelConflict(detail or None, **common)
    if status == 422:
        return PanelValidationError(detail or None, **common)
    if status == 429:
        return PanelRateLimited(detail or None, **common)
    if status >= 500:
        return PanelServerError(detail or None, **common)
    return PanelError(detail or f"HTTP {status}", **common)


class BasePanelClient:
    """One client per panel, safe to share across the whole process."""

    service_type: str = ""

    def __init__(self, config: PanelConfig):
        self.config = config
        self._api: PasarguardAPI | None = None
        self._token_cache: PasarguardTokenCache | None = None
        self._lock = asyncio.Lock()
        self._started = False
        self.last_health: PanelHealth | None = None

    # ------------------------------------------------------------------ #
    # lifecycle
    # ------------------------------------------------------------------ #
    async def start(self) -> None:
        """Create the SDK client and verify connectivity/authentication."""
        async with self._lock:
            if self._started:
                return
            if not self.config.base_url:
                raise PanelNotConfigured(
                    f"{self.service_type}: PANEL_URL is not set", service_type=self.service_type
                )
            if not self.config.configured:
                raise PanelNotConfigured(
                    f"{self.service_type}: no API key or username/password provided",
                    service_type=self.service_type,
                )

            kwargs: dict[str, Any] = {
                "base_url": self.config.base_url,
                "verify": self.config.verify_ssl,
                "timeout": self.config.timeout,
                # Do not inherit proxy settings from the environment: the panel
                # must be reached directly and deterministically.
                "trust_env": False,
            }
            if self.config.api_key:
                kwargs["api_key"] = self.config.api_key

            self._api = PasarguardAPI(**kwargs)
            if not self.config.api_key and self.config.username and self.config.password:
                self._token_cache = PasarguardTokenCache(
                    self._api,
                    username=self.config.username,
                    password=self.config.password,
                )
            self._started = True
            log.info("panel client created for %s", self.service_type)

    async def close(self) -> None:
        async with self._lock:
            if self._api is not None:
                try:
                    await self._api.close()
                except Exception as exc:  # noqa: BLE001 - closing must never raise
                    log.warning("error while closing %s client: %s", self.service_type, type(exc).__name__)
            self._api = None
            self._token_cache = None
            self._started = False

    @property
    def is_started(self) -> bool:
        return self._started

    @property
    def configured(self) -> bool:
        return self.config.configured

    # ------------------------------------------------------------------ #
    # internals
    # ------------------------------------------------------------------ #
    def _require_api(self) -> PasarguardAPI:
        if not self.config.base_url:
            raise PanelNotConfigured(f"{self.service_type}: PANEL_URL is not set", service_type=self.service_type)
        if self._api is None:
            raise PanelNotConfigured(
                f"{self.service_type}: client is not started", service_type=self.service_type
            )
        return self._api

    async def _credential(self) -> str | None:
        """Return a token when password login is used, else None (API key default)."""
        if self.config.api_key:
            return None
        if self._token_cache is None:
            raise PanelAuthError(f"{self.service_type}: no credential available", service_type=self.service_type)
        return await self._token_cache.get_token()

    async def _call(
        self,
        func: Callable[..., Awaitable[T]],
        *args: Any,
        retry: bool = False,
        attempts: int = 3,
        **kwargs: Any,
    ) -> T:
        """Invoke an SDK method and translate failures into typed exceptions.

        Retries are only applied when ``retry`` is True (read-only calls) and
        only for transient failures. Write operations are never retried
        automatically - that is what keeps provisioning idempotent.
        """
        api = self._require_api()
        # Read-only calls may retry transient failures. Writes get at most one
        # extra attempt, and only to refresh an expired JWT (nothing was
        # executed by the panel on a 401).
        if retry:
            max_attempts = max(1, attempts)
        else:
            max_attempts = 2 if self._token_cache is not None else 1
        last_error: PanelError | None = None
        refreshed_credential = False

        for attempt in range(1, max_attempts + 1):
            should_retry = False
            try:
                token = await self._credential()
                if token is not None:
                    kwargs["token"] = token
                return await func(*args, **kwargs)
            except httpx.HTTPStatusError as exc:
                last_error = _map_http_error(exc, self.service_type)
                # A cached JWT may have expired: force exactly one re-login and
                # retry. This applies to writes too, because no request was
                # executed by the panel in the 401 case.
                if (
                    last_error.status_code == 401
                    and not refreshed_credential
                    and self._token_cache is not None
                ):
                    refreshed_credential = True
                    self._token_cache._token = None  # noqa: SLF001 - SDK cache fields
                    self._token_cache._exp_at = None  # noqa: SLF001
                    should_retry = True
            except httpx.TimeoutException as exc:
                last_error = PanelTimeout(type(exc).__name__, service_type=self.service_type)
            except httpx.TransportError as exc:
                last_error = PanelUnavailable(type(exc).__name__, service_type=self.service_type)
            except ValidationError as exc:
                raise PanelSDKError(
                    f"response validation failed: {exc.error_count()} error(s)",
                    service_type=self.service_type,
                ) from exc
            except ValueError as exc:
                # The SDK raises ValueError when no credential is available.
                raise PanelAuthError(str(exc), service_type=self.service_type) from exc
            except PanelError as exc:
                exc.service_type = exc.service_type or self.service_type
                raise

            if not should_retry:
                should_retry = bool(
                    retry
                    and last_error is not None
                    and last_error.is_transient
                    and attempt < max_attempts
                )
            if not should_retry:
                break
            await asyncio.sleep(0.6 * attempt)

        if last_error is None:  # pragma: no cover - defensive
            raise PanelSDKError("unknown panel failure", service_type=self.service_type)
        raise last_error

    # ------------------------------------------------------------------ #
    # health / metadata
    # ------------------------------------------------------------------ #
    async def get_system_stats(self) -> SystemStats:
        api = self._require_api()
        return await self._call(api.get_system_stats, retry=True)

    async def list_groups(self) -> list[GroupSimple]:
        api = self._require_api()
        response: GroupsSimpleResponse = await self._call(
            api.get_groups_simple, retry=True, all=True, limit=200
        )
        return list(response.groups)

    async def check(self) -> PanelHealth:
        """Full health check: reachability, auth and configured group existence."""
        health = PanelHealth(service_type=self.service_type, checked_at=datetime.now(timezone.utc))
        try:
            await self.start()
        except PanelError as exc:
            health.error = str(exc)
            self.last_health = health
            return health

        health.reachable = True
        try:
            stats = await self.get_system_stats()
            health.api_version = stats.version
            health.authenticated = True
        except PanelError as exc:
            health.error = str(exc)
            self.last_health = health
            return health

        if not self.config.group_ids:
            health.error = "group ids are not configured"
            self.last_health = health
            return health

        try:
            groups = await self.list_groups()
        except PanelError as exc:
            health.error = str(exc)
            self.last_health = health
            return health

        available = {(g.id, g.name) for g in groups}
        health.available_groups = sorted(available)
        available_ids = [gid for gid, _ in health.available_groups]
        missing = [gid for gid in self.config.group_ids if gid not in {g[0] for g in available}]
        health.missing_group_ids = missing
        health.groups_verified = not missing
        if missing:
            health.error = (
                f"configured group id(s) not found: {missing}; "
                f"available groups: {health.available_groups or 'none'}; "
                f"set {self.service_type.upper()}_PANEL_GROUP_IDS to one of {available_ids or '[]'}"
            )
        self.last_health = health
        return health

    # ------------------------------------------------------------------ #
    # user operations
    # ------------------------------------------------------------------ #
    async def create_user(self, payload: UserCreate) -> UserResponse:
        """Create a user. NEVER retried automatically (idempotency rule)."""
        api = self._require_api()
        if not self.config.group_ids:
            raise PanelGroupNotConfigured(
                f"{self.service_type}: no service group configured", service_type=self.service_type
            )
        if not payload.group_ids:
            payload = payload.model_copy(update={"group_ids": list(self.config.group_ids)})
        return await self._call(api.create_user, payload, retry=False)

    async def get_user(self, username: str) -> UserResponse | None:
        """Fetch a user by username; returns None when it does not exist."""
        api = self._require_api()
        try:
            return await self._call(api.get_user_by_username, username, retry=True)
        except PanelNotFound:
            return None

    async def user_exists(self, username: str) -> bool:
        return await self.get_user(username) is not None

    async def modify_user(self, username: str, payload: UserModify) -> UserResponse:
        api = self._require_api()
        return await self._call(api.modify_user_by_username, username, payload, retry=False)

    async def update_usage(
        self, username: str, *, period: str = "day"
    ) -> tuple[int, int]:
        """Return ``(used_traffic_in_period, lifetime_used_traffic)``.

        ``used_traffic`` is summed over every bucket returned by the panel for
        the requested period; ``lifetime_used_traffic`` is the panel's own
        cumulative counter for the user.
        """
        api = self._require_api()
        stats = await self._call(
            api.get_user_usage_by_username, username, retry=True, period=period
        )
        used = 0
        for entries in (stats.stats or {}).values():
            for entry in entries or []:
                used += int(getattr(entry, "total_traffic", 0) or 0)

        lifetime = 0
        user = await self.get_user(username)
        if user is not None:
            lifetime = int(user.lifetime_used_traffic or 0)
        return used, lifetime

    async def all_usernames(self, limit: int = 200) -> set[str]:
        """Usernames currently known to the panel (used by recovery checks)."""
        api = self._require_api()
        from pasarguard import UsersSimpleResponse

        response: UsersSimpleResponse = await self._call(
            api.get_users_simple, retry=True, all=True, limit=limit
        )
        return {u.username for u in response.users}


__all__ = ["BasePanelClient", "PanelHealth", "UserStatus"]
