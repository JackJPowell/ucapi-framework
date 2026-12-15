"""Optional token lifecycle coordination; provider requests stay in integrations."""

import asyncio
import inspect
import math
import time
from collections.abc import Awaitable, Callable, Mapping
from copy import deepcopy
from typing import Any

TokenData = dict[str, Any]
TokenRefresh = Callable[[TokenData], Awaitable[Mapping[str, Any]]]
TokenPersist = Callable[[TokenData], Awaitable[bool | None] | bool | None]


class OAuthTokenError(Exception):
    """Safe token lifecycle error. Never include secrets in messages."""


class OAuthTokenRefreshError(OAuthTokenError):
    """The integration's refresh operation failed."""


class OAuthReauthorizationRequired(OAuthTokenRefreshError):
    """Provider adapter determined that browser authorization is required."""


class OAuthTokenPersistenceError(OAuthTokenError):
    """Newest credentials are retained privately, but could not be saved."""


class OAuthTokenManager:
    """Share one instance per account, not one per device.

    refresh(current) uses an integration/library adapter and returns normalized
    token data. persist(candidate) must commit safely and return True/None, or
    raise/return False. Both callbacks receive independent copies. No HTTP client,
    endpoints, periodic tasks, config layout, or session ownership are assumed.

    Token data requires a nonempty access_token. expires_at, when supplied, is a
    finite Unix timestamp in seconds. Missing/None expiry means refresh on use;
    no lifetime is invented. An omitted/None refresh_token on refresh preserves
    the previous one. Initial/replacement tokens do not inherit old credentials.
    Provider-specific validation and reauthorization classification belong in
    the adapter. Raise OAuthReauthorizationRequired with a safe message as needed.
    """

    def __init__(
        self,
        *,
        initial_token: Mapping[str, Any] | None = None,
        refresh: TokenRefresh,
        persist: TokenPersist,
        refresh_margin: float = 60,
        clock: Callable[[], float] = time.time,
    ):
        if not math.isfinite(refresh_margin) or refresh_margin < 0:
            raise ValueError("refresh_margin must be a finite nonnegative duration")
        self._token = (
            self._normalize(initial_token) if initial_token is not None else {}
        )
        self._refresh = refresh
        self._persist = persist
        self._margin = refresh_margin
        self._clock = clock
        self._lock = asyncio.Lock()
        self._access_task: asyncio.Task[str] | None = None
        self._operations: set[asyncio.Task[Any]] = set()
        self._pending: TokenData | None = None
        self._invalidated = False
        self._closed = False

    @staticmethod
    def _normalize(value: Mapping[str, Any]) -> TokenData:
        if not isinstance(value, Mapping):
            raise ValueError("Token data must be a mapping")
        token = deepcopy(dict(value))
        access = token.get("access_token")
        if not isinstance(access, str) or not access.strip():
            raise ValueError("Token data requires a nonempty access token")
        expiry = token.get("expires_at")
        if expiry is not None and (
            isinstance(expiry, bool)
            or not isinstance(expiry, (int, float))
            or not math.isfinite(expiry)
        ):
            raise ValueError("Token expiry must be a finite Unix timestamp")
        refresh = token.get("refresh_token")
        if refresh is not None and (
            not isinstance(refresh, str) or not refresh.strip()
        ):
            raise ValueError("Refresh token must be nonempty when supplied")
        return token

    @property
    def token(self) -> TokenData:
        """Independent copy of the last successfully persisted/initial token."""
        return deepcopy(self._token)

    @property
    def pending_persistence(self) -> bool:
        """Whether newer credentials must be saved before another refresh."""
        return self._pending is not None

    def _ensure_open(self, *, allow_closed: bool = False) -> None:
        if self._operations and asyncio.current_task() in self._operations:
            raise OAuthTokenError("Token callbacks must not call manager operations")
        if self._closed and not allow_closed:
            raise OAuthTokenError("Token manager is closed")

    def _track(self, task: asyncio.Task[Any]) -> None:
        self._operations.add(task)

        def finished(done: asyncio.Task[Any]) -> None:
            self._operations.discard(done)
            if self._access_task is done:
                self._access_task = None
            if not done.cancelled():
                done.exception()  # Retrieve errors if all shielded callers left.

        task.add_done_callback(finished)

    async def access_token(self) -> str:
        """Return a valid token, sharing refresh/save work across callers.

        Cancelling one caller never cancels a refresh or rotated-token save.
        Adapters must impose their own network timeouts. A failed persistence
        attempt is retried before any further network refresh.
        """
        self._ensure_open()
        task = self._access_task
        if task is None or task.done():
            task = asyncio.create_task(self._access_token())
            self._access_task = task
            self._track(task)
        return await asyncio.shield(task)

    async def _access_token(self) -> str:
        async with self._lock:
            if self._pending is not None:
                await self._save_pending()
            expiry = self._token.get("expires_at")
            if (
                self._token.get("access_token")
                and expiry is not None
                and expiry > self._clock() + self._margin
                and not self._invalidated
            ):
                return self._token["access_token"]
            try:
                candidate = self._normalize(await self._refresh(deepcopy(self._token)))
                if candidate.get("refresh_token") is None and self._token.get(
                    "refresh_token"
                ):
                    candidate["refresh_token"] = self._token["refresh_token"]
            except OAuthTokenError:
                raise
            except Exception:
                raise OAuthTokenRefreshError(
                    "Could not refresh the access token"
                ) from None
            self._pending = candidate
            await self._save_pending()
            expiry = self._token.get("expires_at")
            if expiry is not None and expiry <= self._clock():
                # Preserve any rotated refresh token before rejecting an already
                # expired access token; provider-side rotation cannot be undone.
                raise OAuthTokenRefreshError(
                    "Provider returned an expired access token"
                )
            return self._token["access_token"]

    async def _save_pending(self) -> None:
        assert self._pending is not None
        try:
            result = self._persist(deepcopy(self._pending))
            if inspect.isawaitable(result):
                result = await result
            if result is not None and result is not True:
                raise ValueError
        except Exception:
            raise OAuthTokenPersistenceError(
                "Could not persist the newest OAuth credentials"
            ) from None
        self._token = self._pending
        self._pending = None
        self._invalidated = False

    async def replace_token(self, token: Mapping[str, Any]) -> None:
        """Persist an already validated authorization result, then publish it.

        Serialized with refreshes. Do not call before provider/account validation.
        A persistence failure retains this candidate privately for retry. A new
        explicit replacement supersedes any older unsaved candidate.
        """
        self._ensure_open()
        candidate = self._normalize(token)

        async def replace() -> None:
            async with self._lock:
                self._pending = candidate
                await self._save_pending()

        task = asyncio.create_task(replace())
        self._track(task)
        await asyncio.shield(task)

    async def flush(self) -> None:
        """Retry a pending save without a provider request, even after close."""
        self._ensure_open(allow_closed=True)

        async def save() -> None:
            async with self._lock:
                if self._pending is not None:
                    await self._save_pending()

        task = asyncio.create_task(save())
        self._track(task)
        await asyncio.shield(task)

    def invalidate(self, access_token: str) -> None:
        """Refresh on next use if a rejected token is still current.

        Passing the token from the failed request avoids a late 401 invalidating
        an unrelated replacement that has already been installed.
        """
        self._ensure_open()
        if self._token.get("access_token") == access_token:
            self._invalidated = True

    async def close(self) -> None:
        """Stop accepting operations and drain in-flight refreshes/saves.

        Does not close integration-owned HTTP sessions or retry failed saves.
        A pending candidate remains available for inspection via the flag; the
        integration must resolve persistence failure before discarding the manager.
        """
        self._ensure_open(allow_closed=True)
        self._closed = True
        tasks = list(self._operations)
        if tasks:
            await asyncio.shield(asyncio.gather(*tasks, return_exceptions=True))
