"""Temporary, opt-in browser callback delivery through the OAuth relay.

This module transports authorization codes; integrations own OAuth and tokens.
"""

import asyncio
import base64
import hashlib
import json
import logging
import math
import re
import secrets
import socket
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal
from urllib.parse import urlsplit

import aiohttp
from aiohttp import web


OAuthStatus = Literal["pending", "received", "denied", "expired", "cancelled", "failed"]
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}\Z")
# aiohttp's parser errors can include the entire raw callback URL. Use a private
# disabled logger for this temporary server as well as disabling access logs.
_HTTP_LOGGER = logging.Logger("ucapi_framework.oauth.http")
_HTTP_LOGGER.disabled = True


class OAuthCallbackError(Exception):
    """Safe, credential-free error suitable for setup UI."""


class _RelayResponseError(OAuthCallbackError):
    def __init__(self, status: int):
        super().__init__("The OAuth relay request failed. Restart sign-in.")
        self.status = status


def _port(value: int, *, ephemeral: bool = False) -> None:
    if (
        type(value) is not int
        or not (0 if ephemeral else 1) <= value <= 65535
        or 8000 <= value <= 9200
        or value == 13333
    ):
        raise ValueError("OAuth port must be permitted (not 8000–9200 or 13333)")


@dataclass(frozen=True)
class OAuthCallbackOptions:
    """Enable OAuth during setup. All options have defaults.

    ``allowed_hosts`` adds browser-facing hostnames/IPs for mapped containers or
    aliases. Hosts never select an outbound destination. No resources are opened
    until the setup flow enters authorization or calls ``start_oauth()``.
    """

    relay_url: str = "https://connect.unfurled.link"
    bind_host: str = "0.0.0.0"
    port: int = 10999
    advertised_port: int | None = None
    timeout: float = 600
    integration_name: str | None = "Unfolded Circle integration"
    allowed_hosts: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if any(c.isspace() for c in self.relay_url):
            raise ValueError("OAuth relay_url must not contain whitespace")
        origin = urlsplit(self.relay_url)
        if (
            origin.scheme != "https"
            or not origin.hostname
            or origin.username is not None
            or origin.password is not None
            or origin.path
            or origin.query
            or origin.fragment
            or "?" in self.relay_url
            or "#" in self.relay_url
        ):
            raise ValueError("OAuth relay_url must be a fixed HTTPS origin")
        try:
            origin.port
        except ValueError:
            raise ValueError("Invalid OAuth relay port") from None
        _port(self.port, ephemeral=True)
        if self.advertised_port is not None:
            _port(self.advertised_port)
        if not math.isfinite(self.timeout) or not 0 < self.timeout <= 600:
            raise ValueError("OAuth timeout must be positive and at most 600 seconds")
        label = self.integration_name or "Your integration"
        if any(unicodedata.category(c) == "Cc" for c in label):
            raise ValueError(
                "OAuth integration_name must not contain control characters"
            )
        if not label.strip():
            label = "Your integration"
        if len(label) > 80 or any(ord(c) < 32 or ord(c) == 127 for c in label):
            raise ValueError(
                "OAuth integration_name must be at most 80 printable characters"
            )
        object.__setattr__(self, "integration_name", label)
        if not self.bind_host or not all(
            isinstance(host, str) and host and not any(c in host for c in "/?#@")
            for host in self.allowed_hosts
        ):
            raise ValueError("Invalid OAuth listener host")


@dataclass(frozen=True)
class OAuthCallbackResult:
    """Validated callback, retained in memory until setup exits.

    Reading this object does not consume it; the setup flow serializes exchange.
    """

    state: str = field(repr=False)
    code: str | None = field(default=None, repr=False)
    error: str | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if (self.code is None) == (self.error is None):
            raise ValueError("OAuth result requires exactly one code or error")
        if not (self.code or self.error):
            raise ValueError("OAuth result cannot be empty")


class OAuthCallbackSession:
    """One authorization attempt, including listener and private relay proof.

    Owned by BaseSetupFlow. ``close()`` preserves a received result; ``clear()``
    discards it after cleanup. Direct construction does not open resources.
    """

    def __init__(self, options: OAuthCallbackOptions):
        self.options = options
        self.state = secrets.token_urlsafe(32)
        self.redirect_uri = options.relay_url + "/oauth/callback"
        self.expires_at: datetime | None = None
        self.status: OAuthStatus = "pending"
        self.result: OAuthCallbackResult | None = None
        self.port: int | None = None
        self._proof = secrets.token_urlsafe(32)
        self._runner: web.AppRunner | None = None
        self._client: aiohttp.ClientSession | None = None
        self._timer: asyncio.Task[None] | None = None
        self._cleanup_task: asyncio.Task[None] | None = None
        self._done = asyncio.Event()
        self._redeem_lock = asyncio.Lock()
        self._start_lock = asyncio.Lock()
        self._register_attempted = False
        self._started = False
        self._startup_task: asyncio.Task | None = None
        self._hosts = {
            "localhost",
            "127.0.0.1",
            "::1",
            socket.gethostname().lower(),
            *[host.lower().rstrip(".") for host in options.allowed_hosts],
        }
        if options.bind_host not in ("0.0.0.0", "::"):
            self._hosts.add(options.bind_host.lower().rstrip("."))

    async def start(self) -> None:
        """Bind and register once. Partial failures release all resources."""
        async with self._start_lock:
            if self._cleanup_task is not None:
                raise OAuthCallbackError("Authorization is closed. Restart sign-in.")
            if self._started:
                return
            self._startup_task = asyncio.current_task()
            try:
                # OS-assigned ports must satisfy the relay's restrictions too.
                for _ in range(32):
                    app = web.Application(client_max_size=4096)
                    app.router.add_get(
                        "/oauth/callback", self._callback, allow_head=False
                    )
                    self._runner = web.AppRunner(
                        app, access_log=None, logger=_HTTP_LOGGER, shutdown_timeout=2
                    )
                    await self._runner.setup()
                    site = web.TCPSite(
                        self._runner, self.options.bind_host, self.options.port
                    )
                    await site.start()
                    ports = {address[1] for address in self._runner.addresses}
                    if len(ports) != 1:
                        raise OAuthCallbackError(
                            "Configure a single OAuth bind address."
                        )
                    self.port = ports.pop()
                    try:
                        _port(self.port)
                        break
                    except ValueError:
                        await self._runner.cleanup()
                        self._runner = None
                else:
                    raise OAuthCallbackError(
                        "Could not allocate a permitted OAuth port."
                    )

                self._client = aiohttp.ClientSession(
                    timeout=aiohttp.ClientTimeout(total=10), trust_env=False
                )
                loop = asyncio.get_running_loop()
                registration_time = loop.time()
                for attempt in range(3):
                    challenge = (
                        base64.urlsafe_b64encode(
                            hashlib.sha256(self._proof.encode("ascii")).digest()
                        )
                        .decode("ascii")
                        .rstrip("=")
                    )
                    self._register_attempted = True
                    try:
                        data = await self._request(
                            "/v1/sessions",
                            {
                                "state": self.state,
                                "redemption_challenge": challenge,
                                "integration_name": self.options.integration_name,
                                "callback_port": self.options.advertised_port
                                or self.port,
                                "callback_scheme": "http",
                            },
                            expected=201,
                        )
                        break
                    except _RelayResponseError as exc:
                        if exc.status != 409 or attempt == 2:
                            raise
                        self.state = secrets.token_urlsafe(32)
                        self._proof = secrets.token_urlsafe(32)
                expiry = data.get("expires_at")
                if (
                    type(data.get("protocol_version")) is not int
                    or data.get("protocol_version") != 1
                    or data.get("state") != self.state
                    or data.get("redirect_uri") != self.redirect_uri
                    or not isinstance(expiry, (int, float))
                    or isinstance(expiry, bool)
                    or not math.isfinite(expiry)
                ):
                    raise OAuthCallbackError(
                        "The OAuth relay returned an invalid registration."
                    )
                relay_lifetime = expiry / 1000 - datetime.now(timezone.utc).timestamp()
                if not 0 < relay_lifetime <= 600:
                    raise OAuthCallbackError(
                        "The OAuth relay returned an invalid expiry."
                    )
                remaining = min(
                    relay_lifetime,
                    self.options.timeout - (loop.time() - registration_time),
                )
                if remaining <= 0 or remaining > 600:
                    raise OAuthCallbackError(
                        "The OAuth relay registration has expired."
                    )
                self.expires_at = datetime.fromtimestamp(
                    datetime.now(timezone.utc).timestamp() + remaining, timezone.utc
                )
                self._started = True
                self._timer = asyncio.create_task(self._expire(remaining))
            except BaseException as exc:
                self.status = (
                    "cancelled" if isinstance(exc, asyncio.CancelledError) else "failed"
                )
                self._done.set()
                await self.close()
                if isinstance(exc, asyncio.CancelledError):
                    raise
                if isinstance(exc, OAuthCallbackError):
                    raise
                if isinstance(exc, OSError):
                    raise OAuthCallbackError(
                        "Could not bind the OAuth listener. Check its address and port."
                    ) from None
                raise OAuthCallbackError(
                    "Could not register with the OAuth relay. Restart sign-in."
                ) from None
            finally:
                self._startup_task = None

    async def _request(
        self, path: str, payload: dict[str, Any], *, expected: int = 200
    ) -> dict[str, Any]:
        if self._client is None:
            raise OAuthCallbackError("The OAuth relay connection is closed.")
        try:
            async with self._client.post(
                self.options.relay_url + path,
                json=payload,
                headers={"Cache-Control": "no-store"},
                allow_redirects=False,
            ) as response:
                if response.status != expected:
                    raise _RelayResponseError(response.status)
                if response.content_type != "application/json":
                    raise OAuthCallbackError(
                        "The OAuth relay request failed. Restart sign-in."
                    )
                body = bytearray()
                async for chunk in response.content.iter_chunked(4096):
                    body.extend(chunk)
                    if len(body) > 16384:
                        raise OAuthCallbackError(
                            "The OAuth relay response was too large."
                        )
                data = json.loads(body)
                if not isinstance(data, dict):
                    raise ValueError
                return data
        except OAuthCallbackError:
            raise
        except (aiohttp.ClientError, TimeoutError, ValueError, UnicodeError):
            raise OAuthCallbackError(
                "Could not contact the OAuth relay. Restart sign-in."
            ) from None

    def _valid_host(self, request: web.Request) -> bool:
        hosts = request.headers.getall("Host", [])
        if len(hosts) != 1 or any(c.isspace() or c in "/?#@" for c in hosts[0]):
            return False
        try:
            host = urlsplit("//" + hosts[0])
            if (
                host.username is not None
                or host.password is not None
                or host.path
                or host.query
                or host.fragment
            ):
                return False
            if host.port != (self.options.advertised_port or self.port):
                return False
            local = (
                request.transport.get_extra_info("sockname")
                if request.transport
                else None
            )
            allowed = self._hosts | ({local[0].lower()} if local else set())
            return bool(host.hostname and host.hostname.lower().rstrip(".") in allowed)
        except ValueError:
            return False

    async def _callback(self, request: web.Request) -> web.StreamResponse:
        headers = {
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
        }
        if (
            len(request.raw_path) > 2048
            or not self._valid_host(request)
            or set(request.query) != {"state", "ticket"}
            or any(len(request.query.getall(key)) != 1 for key in ("state", "ticket"))
            or any(
                not _TOKEN.fullmatch(request.query[key]) for key in ("state", "ticket")
            )
            or not secrets.compare_digest(request.query["state"], self.state)
        ):
            return web.Response(
                status=400, text="Invalid authorization callback.", headers=headers
            )
        async with self._redeem_lock:
            if not self._started or self.status != "pending":
                return web.Response(
                    status=410,
                    text="Authorization already handled or expired. Return to setup.",
                    headers=headers,
                )
            try:
                data = await self._request(
                    "/v1/sessions/redeem",
                    {
                        "state": self.state,
                        "ticket": request.query["ticket"],
                        "redemption_secret": self._proof,
                    },
                )
                if (
                    data.get("state") != self.state
                    or set(data) not in ({"state", "code"}, {"state", "error"})
                    or not isinstance(data.get("code", data.get("error")), str)
                    or not data.get("code", data.get("error"))
                ):
                    raise OAuthCallbackError(
                        "Invalid authorization response. Restart sign-in."
                    )
                if self.status != "pending":
                    raise OAuthCallbackError("Authorization expired. Restart sign-in.")
                self.result = OAuthCallbackResult(
                    self.state, data.get("code"), data.get("error")
                )
                self.status = "received" if self.result.code is not None else "denied"
                message = (
                    "Sign-in received. Return to integration setup and click Continue."
                    if self.status == "received"
                    else "Authorization was denied. Return to integration setup to restart sign-in."
                )
            except OAuthCallbackError as exc:
                if isinstance(exc, _RelayResponseError) and exc.status == 403:
                    return web.Response(
                        status=403,
                        text="Invalid authorization ticket.",
                        headers=headers,
                    )
                if self.status == "pending":
                    self.status = "failed"
                message = "Could not receive sign-in. Return to integration setup and restart sign-in."
            self._done.set()
            if self._timer is not None:
                self._timer.cancel()
            response = web.Response(
                text=message, content_type="text/html", headers=headers
            )
            try:
                await response.prepare(request)
                await response.write_eof()
            finally:
                # Cleanup runs outside the request task, after flushing the page.
                self._ensure_cleanup()
            return response

    async def _expire(self, delay: float) -> None:
        await asyncio.sleep(delay)
        if self.status == "pending":
            self.status = "expired"
            self._done.set()
            self._ensure_cleanup()

    async def wait(self) -> OAuthCallbackResult:
        """Wait in background code, never in a setup request handler."""
        await self._done.wait()
        if self.result is None:
            raise OAuthCallbackError("Authorization did not complete. Restart sign-in.")
        return self.result

    def _ensure_cleanup(self) -> asyncio.Task[None]:
        if self._cleanup_task is None:
            self._cleanup_task = asyncio.create_task(self._cleanup())
        return self._cleanup_task

    async def close(self) -> None:
        """Stop resources idempotently, preserving any validated callback."""
        startup = self._startup_task
        if startup is not None and startup is not asyncio.current_task():
            startup.cancel()
            await asyncio.gather(startup, return_exceptions=True)
        if self.status == "pending":
            self.status = "cancelled"
            self._done.set()
        await asyncio.shield(self._ensure_cleanup())

    async def _cleanup(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            await asyncio.gather(self._timer, return_exceptions=True)
        try:
            if self._register_attempted and self.result is None and self._client:
                try:
                    async with asyncio.timeout(2):
                        async with self._client.post(
                            self.options.relay_url + "/v1/sessions/cancel",
                            json={
                                "state": self.state,
                                "redemption_secret": self._proof,
                            },
                            headers={"Cache-Control": "no-store"},
                            allow_redirects=False,
                        ):
                            pass
                except (aiohttp.ClientError, TimeoutError):
                    pass
        finally:
            try:
                if self._runner:
                    await self._runner.cleanup()
            finally:
                if self._client:
                    await self._client.close()
                self._proof = ""

    def clear(self) -> None:
        """Discard temporary results after close, when the setup attempt exits."""
        self.result = None
