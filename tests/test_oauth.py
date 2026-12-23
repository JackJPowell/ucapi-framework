"""OAuth transport, lifecycle, and setup integration tests."""

import asyncio
import base64
import hashlib
import json
import socket
import ssl
import subprocess
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
import pytest
from aiohttp import web
from ucapi import (
    AbortDriverSetup,
    DriverSetupRequest,
    IntegrationSetupError,
    RequestUserInput,
    SetupComplete,
    SetupError,
    UserDataResponse,
)

from ucapi_framework import (
    BaseConfigManager,
    BaseIntegrationDriver,
    BaseSetupFlow,
    OAuthCallbackError,
    OAuthCallbackOptions,
    OAuthCallbackResult,
    OAuthCallbackSession,
    SetupSteps,
)

_CLIENT = aiohttp.ClientSession
_TICKET = "t" * 43


@pytest.fixture(scope="module")
def tls_contexts(tmp_path_factory):
    """Use normal certificate validation against a temporary test-only CA."""
    directory = tmp_path_factory.mktemp("oauth-tls")
    cert, key = directory / "cert.pem", directory / "key.pem"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-keyout",
            str(key),
            "-out",
            str(cert),
            "-days",
            "1",
            "-subj",
            "/CN=localhost",
            "-addext",
            "subjectAltName=DNS:localhost,IP:127.0.0.1",
        ],
        check=True,
        capture_output=True,
    )
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(cert, key)
    client = ssl.create_default_context(cafile=str(cert))
    return server, client


@pytest.fixture
async def relay(monkeypatch, tls_contexts):
    server_tls, client_tls = tls_contexts
    state = SimpleNamespace(
        registrations=[],
        redemptions=[],
        cancellations=[],
        sessions={},
        code="provider-code-do-not-log",
        error=None,
        register_status=201,
        redeem_status=200,
        registration_overrides={},
        redemption_overrides={},
        register_started=asyncio.Event(),
        register_release=None,
        redeem_started=asyncio.Event(),
        redeem_release=None,
        cancel_status=200,
        response_type="application/json",
        conflicts=0,
    )

    async def register(request):
        data = await request.json()
        state.registrations.append(data)
        state.register_started.set()
        if state.register_release is not None:
            await state.register_release.wait()
        if state.conflicts:
            state.conflicts -= 1
            return web.json_response({}, status=409)
        state.sessions[data["state"]] = data
        response = {
            "state": data["state"],
            "protocol_version": 1,
            "redirect_uri": state.origin + "/oauth/callback",
            "expires_at": datetime.now(timezone.utc).timestamp() * 1000 + 599000,
            **state.registration_overrides,
        }
        return web.Response(
            text=json.dumps(response),
            status=state.register_status,
            content_type=state.response_type,
        )

    async def redeem(request):
        data = await request.json()
        state.redemptions.append(data)
        state.redeem_started.set()
        if state.redeem_release is not None:
            await state.redeem_release.wait()
        if state.redeem_status != 200:
            return web.json_response({}, status=state.redeem_status)
        registration = state.sessions.get(data["state"])
        if registration is None:
            return web.json_response({}, status=410)
        proof = (
            base64.urlsafe_b64encode(
                hashlib.sha256(data["redemption_secret"].encode()).digest()
            )
            .decode()
            .rstrip("=")
        )
        if data["ticket"] != _TICKET or proof != registration["redemption_challenge"]:
            return web.json_response({}, status=403)
        del state.sessions[data["state"]]
        result = {"state": data["state"]}
        result["error" if state.error else "code"] = state.error or state.code
        return web.json_response({**result, **state.redemption_overrides})

    async def cancel(request):
        data = await request.json()
        state.cancellations.append(data)
        state.sessions.pop(data["state"], None)
        return web.json_response({"cancelled": True}, status=state.cancel_status)

    app = web.Application()
    app.router.add_post("/v1/sessions", register)
    app.router.add_post("/v1/sessions/redeem", redeem)
    app.router.add_post("/v1/sessions/cancel", cancel)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0, ssl_context=server_tls).start()
    state.origin = f"https://127.0.0.1:{runner.addresses[0][1]}"

    def trusted_client(**kwargs):
        return _CLIENT(connector=aiohttp.TCPConnector(ssl=client_tls), **kwargs)

    monkeypatch.setattr("ucapi_framework.oauth.aiohttp.ClientSession", trusted_client)
    try:
        yield state
    finally:
        if state.register_release:
            state.register_release.set()
        if state.redeem_release:
            state.redeem_release.set()
        await runner.cleanup()


@pytest.fixture
async def session(relay):
    session = OAuthCallbackSession(
        OAuthCallbackOptions(relay_url=relay.origin, bind_host="127.0.0.1", port=0)
    )
    try:
        await session.start()
        yield session
    finally:
        await session.close()


async def callback(session, *, query=None, headers=None, method="GET"):
    url = f"http://127.0.0.1:{session.port}/oauth/callback"
    async with _CLIENT() as client:
        async with client.request(
            method,
            url,
            params=query
            if query is not None
            else {"state": session.state, "ticket": _TICKET},
            headers=headers,
        ) as response:
            return response.status, await response.text(), response.headers


@pytest.mark.parametrize(
    "kwargs",
    [
        {"port": 8000},
        {"port": 9200},
        {"port": 13333},
        {"port": -1},
        {"port": True},
        {"advertised_port": 0},
        {"advertised_port": 9000},
        {"timeout": 0},
        {"timeout": 601},
        {"timeout": float("nan")},
        {"relay_url": "http://relay.test"},
        {"relay_url": "https://relay.test/"},
        {"relay_url": "https://user@relay.test"},
        {"relay_url": "https://relay.test?"},
        {"relay_url": "https://relay.test#fragment"},
        {"relay_url": "https://relay.test:bad"},
        {"integration_name": "x" * 81},
        {"integration_name": "name\n"},
    ],
)
def test_options_reject_invalid_values(kwargs):
    with pytest.raises(ValueError):
        OAuthCallbackOptions(**kwargs)


def test_defaults_and_secret_repr():
    options = OAuthCallbackOptions(integration_name=" ")
    assert options.integration_name == "Your integration"
    assert options.port == 10999 and options.bind_host == "0.0.0.0"
    assert options.relay_url == "https://connect.unfurled.link"
    result = OAuthCallbackResult("s" * 43, code="secret-code")
    assert "secret-code" not in repr(result)
    with pytest.raises(ValueError):
        OAuthCallbackResult("s", code="code", error="error")
    with pytest.raises(ValueError):
        OAuthCallbackResult("s")


async def test_registration_callback_and_result_survive_close(session, relay, caplog):
    registration = relay.registrations[0]
    assert len(registration["state"]) == 43
    assert registration["callback_port"] == session.port
    assert registration["callback_scheme"] == "http"
    assert "redemption_secret" not in registration
    await session.start()
    assert len(relay.registrations) == 1
    status, page, headers = await callback(session)
    assert status == 200 and "Sign-in received" in page
    assert page.startswith("<!doctype html>") and "click Next." in page
    assert headers["Content-Type"].startswith("text/html")
    assert relay.code not in page and session.state not in page and _TICKET not in page
    assert headers["Cache-Control"] == "no-store"
    assert "Access-Control-Allow-Origin" not in headers
    await session.close()
    assert session.status == "received"
    assert session.result.code == relay.code
    assert await session.wait() is session.result
    assert not relay.cancellations
    assert session._client.closed
    assert not session._runner.addresses
    assert relay.code not in caplog.text
    assert relay.redemptions[0]["redemption_secret"] not in caplog.text
    session.clear()
    assert session.result is None


@pytest.mark.parametrize(
    "query",
    [
        {"ticket": _TICKET},
        {"state": "x" * 43, "ticket": _TICKET},
        [("state", "STATE"), ("state", "STATE"), ("ticket", _TICKET)],
        {"state": "STATE", "ticket": "short"},
        {"state": "STATE", "ticket": _TICKET, "other": "x"},
        {"state": "STATE", "ticket": _TICKET, "other": "x" * 3000},
    ],
)
async def test_malformed_callbacks_do_not_redeem(session, relay, query):
    query = [
        (k, session.state if v == "STATE" else v)
        for k, v in (query.items() if isinstance(query, dict) else query)
    ]
    assert (await callback(session, query=query))[0] == 400
    assert session.status == "pending" and not relay.redemptions


async def test_wrong_ticket_then_valid_callback(session, relay):
    assert (
        await callback(session, query={"state": session.state, "ticket": "x" * 43})
    )[0] == 403
    assert session.status == "pending" and session.result is None
    assert (await callback(session))[0] == 200
    assert session.status == "received"


async def test_callback_method_validation(session, relay):
    assert (await callback(session, method="POST"))[0] == 405
    assert (await callback(session, method="HEAD"))[0] == 405
    assert not relay.redemptions


@pytest.mark.parametrize(
    "host",
    [
        "integrations.example.test",
        "integrations.example.test:443",
        "integrations.example.test:8443",
        "10.0.0.10:443",
        "[fd00::10]:443",
    ],
)
async def test_proxy_host_and_external_port_do_not_filter_valid_callbacks(
    session, relay, host
):
    status, page, _ = await callback(
        session, headers={"Host": host, "X-Forwarded-Proto": "https"}
    )
    assert status == 200 and "Sign-in received" in page
    assert session.status == "received" and len(relay.redemptions) == 1


async def test_proxy_headers_do_not_bypass_state_validation(session, relay):
    status, _, _ = await callback(
        session,
        headers={"Host": "custom.example.test:443"},
        query={"state": "x" * 43, "ticket": _TICKET},
    )
    assert status == 400 and session.status == "pending" and not relay.redemptions


async def test_mapped_host_and_advertised_port(relay):
    options = OAuthCallbackOptions(
        relay_url=relay.origin,
        bind_host="127.0.0.1",
        port=0,
        advertised_port=12345,
        allowed_hosts=("remote.local",),
    )
    session = OAuthCallbackSession(options)
    try:
        await session.start()
        assert relay.registrations[-1]["callback_port"] == 12345
        assert (await callback(session, headers={"Host": "remote.local:12345"}))[
            0
        ] == 200
    finally:
        await session.close()


async def test_proxy_uses_default_registration_and_local_http_listener(relay):
    options = OAuthCallbackOptions(
        relay_url=relay.origin,
        bind_host="127.0.0.1",
        port=0,
        allowed_hosts=("old-alias.local",),
    )
    session = OAuthCallbackSession(options)
    try:
        await session.start()
        assert relay.registrations[-1]["callback_port"] == session.port
        assert relay.registrations[-1]["callback_scheme"] == "http"
        # Legacy allowed_hosts is accepted for compatibility, not used to filter.
        status, _, _ = await callback(
            session, headers={"Host": "new-proxy.example.test"}
        )
        assert status == 200 and session.status == "received"
    finally:
        await session.close()


async def test_concurrent_callbacks_redeem_once(session, relay):
    relay.redeem_release = asyncio.Event()
    first = asyncio.create_task(callback(session))
    await asyncio.wait_for(relay.redeem_started.wait(), 2)
    second = asyncio.create_task(callback(session))
    await asyncio.sleep(0.02)
    relay.redeem_release.set()
    responses = await asyncio.gather(first, second)
    assert sorted(response[0] for response in responses) == [200, 410]
    assert len(relay.redemptions) == 1


async def test_provider_denial(session, relay):
    relay.error = "access_denied"
    assert "denied" in (await callback(session))[1]
    assert session.status == "denied"
    assert session.result.error == "access_denied" and session.result.code is None
    await session.close()
    assert session.result is not None


@pytest.mark.parametrize(
    "overrides",
    [
        {"state": "wrong"},
        {"code": None},
        {"error": "also-an-error"},
        {"extra": "unexpected"},
    ],
)
async def test_invalid_redemption_fails_without_exposing_response(
    session, relay, overrides
):
    relay.redemption_overrides = overrides
    _, page, _ = await callback(session)
    assert session.status == "failed" and session.result is None
    assert relay.code not in page


async def test_lost_or_consumed_redemption_requires_restart(session, relay):
    relay.redeem_status = 410
    await callback(session)
    assert session.status == "failed" and session.result is None
    with pytest.raises(OAuthCallbackError):
        await session.wait()


@pytest.mark.parametrize(
    "overrides",
    [
        {"protocol_version": 2},
        {"state": "wrong"},
        {"redirect_uri": "https://evil.test"},
        {"expires_at": 1},
        {"expires_at": "tomorrow"},
        {"expires_at": True},
    ],
)
async def test_invalid_registration_closes_resources(relay, overrides):
    relay.registration_overrides = overrides
    session = OAuthCallbackSession(
        OAuthCallbackOptions(relay_url=relay.origin, bind_host="127.0.0.1", port=0)
    )
    with pytest.raises(OAuthCallbackError):
        await session.start()
    assert session.status == "failed"
    assert session._client is not None and session._runner is not None
    assert session._client.closed and not session._runner.addresses
    assert relay.cancellations


async def test_registration_conflict_uses_fresh_state(relay):
    relay.conflicts = 1
    session = OAuthCallbackSession(
        OAuthCallbackOptions(relay_url=relay.origin, bind_host="127.0.0.1", port=0)
    )
    try:
        await session.start()
        assert len(relay.registrations) == 2
        assert relay.registrations[0]["state"] != session.state
        assert (
            relay.registrations[0]["redemption_challenge"]
            != relay.registrations[1]["redemption_challenge"]
        )
    finally:
        await session.close()


async def test_bind_conflict_does_not_register(relay):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        session = OAuthCallbackSession(
            OAuthCallbackOptions(
                relay_url=relay.origin,
                bind_host="127.0.0.1",
                port=listener.getsockname()[1],
            )
        )
        with pytest.raises(OAuthCallbackError, match="bind"):
            await session.start()
        assert not relay.registrations


async def test_expiry_closes_listener_and_cancels_registration(relay):
    session = OAuthCallbackSession(
        OAuthCallbackOptions(
            relay_url=relay.origin, bind_host="127.0.0.1", port=0, timeout=0.05
        )
    )
    await session.start()
    with pytest.raises(OAuthCallbackError):
        await asyncio.wait_for(session.wait(), 2)
    await session.close()
    assert session.status == "expired" and relay.cancellations
    assert session._client is not None and session._runner is not None
    assert session._client.closed and not session._runner.addresses


async def test_close_during_registration_cancels_startup(relay):
    relay.register_release = asyncio.Event()
    session = OAuthCallbackSession(
        OAuthCallbackOptions(relay_url=relay.origin, bind_host="127.0.0.1", port=0)
    )
    startup = asyncio.create_task(session.start())
    await asyncio.wait_for(relay.register_started.wait(), 2)
    await asyncio.wait_for(session.close(), 3)
    assert startup.cancelled()
    assert session._client is not None and session._runner is not None
    assert session._client.closed and not session._runner.addresses
    assert relay.cancellations[0]["state"] == session.state
    relay.register_release.set()


async def test_cloud_cancel_failure_still_releases_resources(session, relay):
    relay.cancel_status = 503
    await asyncio.gather(session.close(), session.close())
    assert session.status == "cancelled"
    assert session._client.closed and not session._runner.addresses


@dataclass
class Config:
    identifier: str
    name: str
    token: str = "old-token"


class OAuthFlow(BaseSetupFlow[Config]):
    def __init__(self, config_manager, *, driver, **kwargs):
        super().__init__(config_manager, driver=driver, **kwargs)
        self.exchanges = 0
        self.saves = 0
        self.fail_exchange = False
        self.fail_save = False
        self.discovery_data = None
        self.exchange_started = asyncio.Event()
        self.exchange_release = None
        self.url_calls = 0

    def get_manual_entry_form(self):
        return RequestUserInput("Device", [])

    async def query_device(self, input_values):
        return Config("new", "New device", self.oauth_data["token"])

    async def get_oauth_authorization_url(self, session):
        self.url_calls += 1
        return f"https://provider.test/authorize?state={session.state}&redirect_uri={session.redirect_uri}"

    async def handle_oauth_response(self, result):
        self.exchanges += 1
        self.exchange_started.set()
        if self.exchange_release:
            await self.exchange_release.wait()
        if self.fail_exchange:
            raise ValueError("secret-error-from-provider")
        return {"token": "new-token"}

    async def save_oauth_configuration(self, oauth_data):
        self.saves += 1
        if self.fail_save:
            raise ValueError("secret-save-error")
        selected = self.selected_config_entry
        assert selected is not None
        if not self.config.commit_updates(
            [replace(selected, token=oauth_data["token"])]
        ):
            raise OSError("Could not persist credentials")

    async def _handle_discovery(self):
        result = await super()._handle_discovery()
        if self._setup_step != SetupSteps.OAUTH:
            self.discovery_data = self.oauth_data
        return result


class AccountOAuthFlow(BaseSetupFlow[Config]):
    """Cloud account flow using public hooks only, without a custom save hook."""

    def __init__(self, config_manager, *, driver):
        super().__init__(config_manager, driver=driver)
        self.preparations = []
        self.continuations = 0
        self.exchanges = 0
        self.additional = False
        self.preparation_error = False
        self.continuation_error = False
        self.additional_error = False
        self.extra_screen_error = False
        self.account_id = "account"
        self.prepared = asyncio.Event()
        self.prepare_release = None

    def get_manual_entry_form(self):
        raise AssertionError("Account authorization must bypass manual entry")

    async def query_device(self, input_values):
        raise AssertionError("Account authorization must bypass query_device")

    async def prepare_oauth(self, selected_config):
        assert self.oauth_session is None
        self.preparations.append(selected_config)
        self.prepared.set()
        if self.prepare_release is not None:
            await self.prepare_release.wait()
        if self.preparation_error:
            raise ValueError("private-preparation-secret")
        self.client_credentials = (
            selected_config.token if selected_config else "initial-client"
        )

    async def get_oauth_authorization_url(self, session):
        assert self.client_credentials
        return f"https://provider.test/authorize?state={session.state}"

    async def handle_oauth_response(self, result):
        self.exchanges += 1
        return {"token": "private-new-account-token"}

    async def continue_after_oauth(self, oauth_data):
        self.continuations += 1
        if self.continuation_error:
            raise ValueError("private-continuation-secret")
        identifier = (
            self.selected_config_id if self.oauth_reauthorization else self.account_id
        )
        assert identifier is not None
        return Config(identifier, "Validated account", oauth_data["token"])

    async def get_additional_configuration_screen(self, device_config, previous_input):
        if self.extra_screen_error:
            raise ValueError("private-screen-secret")
        if self.additional:
            return RequestUserInput("Account preferences", [])
        return None

    async def handle_additional_configuration_response(self, msg):
        if self.additional_error:
            raise ValueError("private-additional-secret")
        return None


@pytest.fixture
async def account_flow(flow):
    account = AccountOAuthFlow(flow.config, driver=flow.driver)
    try:
        yield account
    finally:
        await account._finish_oauth_setup()


@pytest.fixture
async def flow(relay, tmp_path):
    config = BaseConfigManager(str(tmp_path), config_class=Config)
    driver = SimpleNamespace(
        oauth_callbacks=OAuthCallbackOptions(
            relay_url=relay.origin, bind_host="127.0.0.1", port=0
        ),
        _oauth_setup_flow=None,
        _shutting_down=False,
        _pending_setup_task=None,
    )
    flow = OAuthFlow(config, driver=driver)
    try:
        yield flow
    finally:
        await flow._finish_oauth_setup()


def user(**values):
    return UserDataResponse(input_values=values)


async def enter_initial(flow):
    await flow.handle_driver_setup(DriverSetupRequest(reconfigure=False, setup_data={}))
    return await flow.handle_driver_setup(user(restore_from_backup="false"))


async def enter_update(flow):
    flow.config.add_or_update(Config("existing", "Existing"))
    await flow.handle_driver_setup(DriverSetupRequest(reconfigure=True, setup_data={}))
    return await flow.handle_driver_setup(user(action="oauth", choice="existing"))


async def test_preparation_runs_before_registration_and_only_once_per_attempt(
    account_flow, relay
):
    await enter_initial(account_flow)
    assert account_flow.preparations == [None]
    session = account_flow.oauth_session
    for _ in range(2):
        await account_flow.handle_driver_setup(user(oauth_action="continue"))
        assert await account_flow.start_oauth() is session
    assert account_flow.preparations == [None] and len(relay.registrations) == 1
    assert account_flow.continuations == 0
    await account_flow.handle_driver_setup(user(oauth_action="restart"))
    assert account_flow.preparations == [None, None]
    assert len(relay.registrations) == 2


async def test_preparation_failure_never_starts_listener_or_leaks_credentials(
    account_flow, relay, caplog
):
    account_flow.preparation_error = True
    screen = await enter_initial(account_flow)
    assert "Could not prepare authorization" in str(screen)
    assert not relay.registrations and account_flow.oauth_session is None
    assert "private-preparation-secret" not in str(screen) + caplog.text
    account_flow.preparation_error = False
    await account_flow.handle_driver_setup(user(oauth_action="restart"))
    assert len(account_flow.preparations) == 2 and len(relay.registrations) == 1


async def test_abort_during_preparation_cleans_up_without_registering(
    account_flow, relay
):
    account_flow.prepare_release = asyncio.Event()
    entering = asyncio.create_task(enter_initial(account_flow))
    await asyncio.wait_for(account_flow.prepared.wait(), 2)
    result = await account_flow.handle_driver_setup(
        AbortDriverSetup(error=IntegrationSetupError.OTHER)
    )
    assert isinstance(result, SetupError) and entering.cancelled()
    assert not relay.registrations and account_flow.driver._oauth_setup_flow is None


async def test_account_continuation_finalizes_without_private_overrides(account_flow):
    await enter_initial(account_flow)
    await callback(account_flow.oauth_session)
    result = await account_flow.handle_driver_setup(user(oauth_action="continue"))
    assert isinstance(result, SetupComplete)
    saved = account_flow.config.get("account")
    assert saved.token == "private-new-account-token"
    assert account_flow.continuations == account_flow.exchanges == 1
    assert account_flow.oauth_session is None and account_flow.oauth_data is None
    assert account_flow.driver._oauth_setup_flow is None
    assert account_flow.preparations == [None]


async def test_account_continuation_preserves_normal_additional_screens(account_flow):
    account_flow.additional = True
    await enter_initial(account_flow)
    await callback(account_flow.oauth_session)
    screen = await account_flow.handle_driver_setup(user(oauth_action="continue"))
    assert screen.title == "Account preferences"
    assert account_flow._setup_step == SetupSteps.OAUTH_CONFIGURATION
    assert not account_flow.config.contains("account")
    result = await account_flow.handle_driver_setup(user())
    assert isinstance(result, SetupComplete) and account_flow.config.contains("account")
    assert account_flow.continuations == account_flow.exchanges == 1


async def test_reauthorization_prepares_selected_config_and_framework_commits(
    account_flow,
):
    await enter_update(account_flow)
    assert account_flow.oauth_reauthorization
    selected = account_flow.preparations[0]
    assert selected.identifier == "existing" and selected.token == "old-token"
    selected.token = "prepared-copy-only"
    assert account_flow.config.get("existing").token == "old-token"
    assert account_flow.client_credentials == "old-token"
    await callback(account_flow.oauth_session)
    result = await account_flow.handle_driver_setup(user(oauth_action="continue"))
    assert isinstance(result, SetupComplete)
    assert account_flow.config.get("existing").token == "private-new-account-token"
    assert len(list(account_flow.config.all())) == 1


@pytest.mark.parametrize("additional", [False, True])
async def test_returned_reauthorization_config_save_failure_preserves_old_entry(
    account_flow, monkeypatch, additional
):
    account_flow.additional = additional
    await enter_update(account_flow)
    original = next(account_flow.config.all())
    with open(account_flow.config._cfg_file_path, encoding="utf-8") as stream:
        before = stream.read()
    await callback(account_flow.oauth_session)

    def fail_replace(*args):
        raise OSError("disk error")

    monkeypatch.setattr("ucapi_framework.config.os.replace", fail_replace)
    result = await account_flow.handle_driver_setup(user(oauth_action="continue"))
    if additional:
        assert result.title == "Account preferences"
        result = await account_flow.handle_driver_setup(user())
    assert isinstance(result, SetupError)
    assert next(account_flow.config.all()) is original and original.token == "old-token"
    with open(account_flow.config._cfg_file_path, encoding="utf-8") as stream:
        assert stream.read() == before
    assert (
        account_flow.oauth_session is None
        and account_flow.driver._oauth_setup_flow is None
    )


async def test_continuation_validation_failure_does_not_repeat_exchange_or_save(
    account_flow, caplog
):
    account_flow.continuation_error = True
    await enter_initial(account_flow)
    await callback(account_flow.oauth_session)
    screen = await account_flow.handle_driver_setup(user(oauth_action="continue"))
    assert "Restart sign-in" in str(screen)
    await account_flow.handle_driver_setup(user(oauth_action="continue"))
    assert account_flow.continuations == account_flow.exchanges == 1
    assert not list(account_flow.config.all())
    assert "private-continuation-secret" not in str(screen) + caplog.text


async def test_additional_screen_creation_failure_cannot_bypass_oauth_error(
    account_flow,
):
    account_flow.extra_screen_error = True
    await enter_initial(account_flow)
    await callback(account_flow.oauth_session)
    screen = await account_flow.handle_driver_setup(user(oauth_action="continue"))
    assert "Restart sign-in" in str(screen)
    assert account_flow._pending_device_config is None
    await account_flow.handle_driver_setup(user(oauth_action="continue"))
    assert not list(account_flow.config.all()) and account_flow.continuations == 1


async def test_additional_validation_failure_does_not_log_oauth_credentials(
    account_flow, caplog
):
    account_flow.additional = account_flow.additional_error = True
    await enter_update(account_flow)
    await callback(account_flow.oauth_session)
    await account_flow.handle_driver_setup(user(oauth_action="continue"))
    result = await account_flow.handle_driver_setup(user())
    assert isinstance(result, SetupError)
    assert account_flow.config.get("existing").token == "old-token"
    assert "private-additional-secret" not in caplog.text
    assert "private-new-account-token" not in caplog.text


async def test_returned_reauthorization_config_cannot_replace_another_selected_id(
    account_flow,
):
    account_flow.config.add_or_update(Config("other", "Other account"))
    await enter_update(account_flow)
    account_flow.continue_after_oauth = AsyncMock(
        return_value=Config("other", "Wrong account", "new-token")
    )
    await callback(account_flow.oauth_session)
    result = await account_flow.handle_driver_setup(user(oauth_action="continue"))
    assert isinstance(result, SetupError)
    assert account_flow.config.get("existing").token == "old-token"
    assert account_flow.config.get("other").token == "old-token"


async def test_provider_denial_does_not_invoke_account_continuation(
    account_flow, relay
):
    await enter_initial(account_flow)
    relay.error = "access_denied"
    await callback(account_flow.oauth_session)
    screen = await account_flow.handle_driver_setup(user(oauth_action="continue"))
    assert "denied" in str(screen)
    assert account_flow.continuations == account_flow.exchanges == 0
    assert not list(account_flow.config.all())


async def test_completed_account_finalization_does_not_run_again(account_flow):
    await enter_initial(account_flow)
    await callback(account_flow.oauth_session)
    assert isinstance(
        await account_flow.handle_driver_setup(user(oauth_action="continue")),
        SetupComplete,
    )
    assert isinstance(
        await account_flow.handle_driver_setup(user(oauth_action="continue")),
        SetupError,
    )
    assert account_flow.continuations == account_flow.exchanges == 1
    assert len(list(account_flow.config.all())) == 1


async def test_default_setup_defers_listener_and_reuses_pending_screen(flow, relay):
    await flow.handle_driver_setup(DriverSetupRequest(reconfigure=False, setup_data={}))
    assert not relay.registrations and flow.oauth_session is None
    screen = await flow.handle_driver_setup(user(restore_from_backup="false"))
    assert flow._setup_step == SetupSteps.OAUTH
    assert any(setting["id"] == "oauth_link" for setting in screen.settings)
    session = flow.oauth_session
    for _ in range(2):
        screen = await flow.handle_driver_setup(user(oauth_action="continue"))
        assert flow._setup_step == SetupSteps.OAUTH
        assert session is not None and session.status == "pending"
        assert any(setting["id"] == "oauth_link" for setting in screen.settings)
        assert screen.settings[-1]["field"]["dropdown"]["value"] == "continue"
    assert flow.oauth_session is session and len(relay.registrations) == 1
    assert flow.url_calls == 1


async def test_local_branch_bypasses_oauth_without_bypassing_dispatcher(flow, relay):
    flow.requires_oauth = AsyncMock(return_value=False)
    screen = await enter_initial(flow)
    assert screen.title == "Device" and flow._setup_step == SetupSteps.MANUAL_ENTRY
    assert not relay.registrations and flow.oauth_session is None
    assert flow.driver._oauth_setup_flow is flow
    await flow.handle_driver_setup(AbortDriverSetup(error=IntegrationSetupError.OTHER))
    assert flow.driver._oauth_setup_flow is None


async def test_branch_hook_reads_preliminary_data_before_listener_start(flow, relay):
    flow.get_pre_discovery_screen = AsyncMock(
        return_value=RequestUserInput("Connection type", [])
    )

    async def requires_oauth():
        assert flow.oauth_session is None and not relay.registrations
        return flow._pre_discovery_data.get("connection") == "cloud"

    flow.requires_oauth = requires_oauth
    await enter_initial(flow)
    screen = await flow.handle_driver_setup(user(connection="local"))
    assert screen.title == "Device" and not relay.registrations


async def test_initial_exchange_available_to_query_and_cleared_on_completion(flow):
    await enter_initial(flow)
    session = flow.oauth_session
    await callback(session)
    await session.close()
    assert flow.get_oauth_result() is session.result
    await flow.handle_driver_setup(user(oauth_action="continue"))
    assert flow.discovery_data == {"token": "new-token"}
    assert flow.oauth_data == flow.discovery_data and flow.exchanges == 1
    result = await flow.handle_driver_setup(user())
    assert isinstance(result, SetupComplete)
    assert flow.config.get("new").token == "new-token"
    assert flow.oauth_session is None and flow.oauth_data is None
    assert session.result is None and flow.driver._oauth_setup_flow is None


async def test_update_only_preserves_old_config_until_success(flow):
    await enter_update(flow)
    assert flow.config.get("existing").token == "old-token"
    await callback(flow.oauth_session)
    assert flow.config.get("existing").token == "old-token"
    result = await flow.handle_driver_setup(user(oauth_action="continue"))
    assert isinstance(result, SetupComplete)
    assert flow.config.get("existing").token == "new-token"
    assert flow.exchanges == 1 and flow.saves == 1
    assert flow.discovery_data is None


async def test_oauth_disk_failure_preserves_saved_credentials(flow, monkeypatch):
    await enter_update(flow)
    before = flow.config.get_backup_json()
    with open(flow.config._cfg_file_path, encoding="utf-8") as stream:
        saved = stream.read()
    original = next(flow.config.all())
    await callback(flow.oauth_session)

    def fail_replace(*args):
        raise OSError("disk error")

    monkeypatch.setattr("ucapi_framework.config.os.replace", fail_replace)
    screen = await flow.handle_driver_setup(user(oauth_action="continue"))
    assert isinstance(screen, RequestUserInput) and "Restart sign-in" in str(screen)
    assert flow.config.get_backup_json() == before
    assert next(flow.config.all()) is original
    with open(flow.config._cfg_file_path, encoding="utf-8") as stream:
        assert stream.read() == saved
    assert flow.exchanges == 1 and flow.saves == 1


@pytest.mark.parametrize("failure", ["fail_exchange", "fail_save"])
async def test_failed_update_requires_restart_and_preserves_credentials(flow, failure):
    await enter_update(flow)
    await callback(flow.oauth_session)
    setattr(flow, failure, True)
    result = await flow.handle_driver_setup(user(oauth_action="continue"))
    assert isinstance(result, RequestUserInput) and "Restart sign-in" in str(result)
    assert "secret-" not in str(result)
    assert flow.config.get("existing").token == "old-token"
    await flow.handle_driver_setup(user(oauth_action="continue"))
    assert flow.exchanges == 1
    assert flow.saves == (1 if failure == "fail_save" else 0)


async def test_restart_replaces_session_without_old_cleanup_affecting_it(flow, relay):
    await enter_initial(flow)
    old = flow.oauth_session
    old_url = flow.oauth_authorization_url
    await flow.handle_driver_setup(user(oauth_action="restart"))
    new = flow.oauth_session
    assert old is not new and old.state != new.state
    assert flow.oauth_authorization_url != old_url
    assert len(relay.registrations) == 2
    await old.close()
    assert new.status == "pending" and not new._client.closed
    assert (await callback(new, query={"state": old.state, "ticket": _TICKET}))[
        0
    ] == 400


async def test_completed_authorization_does_not_exchange_again(flow):
    await enter_update(flow)
    await callback(flow.oauth_session)
    assert isinstance(
        await flow.handle_driver_setup(user(oauth_action="continue")), SetupComplete
    )
    assert isinstance(
        await flow.handle_driver_setup(user(oauth_action="continue")), SetupError
    )
    assert flow.exchanges == 1 and flow.saves == 1


async def test_abort_during_exchange_preserves_config_and_cleans_up(flow):
    await enter_update(flow)
    await callback(flow.oauth_session)
    session = flow.oauth_session
    flow.exchange_release = asyncio.Event()
    exchange = asyncio.create_task(
        flow.handle_driver_setup(user(oauth_action="continue"))
    )
    await asyncio.wait_for(flow.exchange_started.wait(), 2)
    result = await flow.handle_driver_setup(
        AbortDriverSetup(error=IntegrationSetupError.OTHER)
    )
    assert isinstance(result, SetupError) and exchange.cancelled()
    assert flow.config.get("existing").token == "old-token"
    assert flow.driver._oauth_setup_flow is None and session.result is None


@pytest.mark.parametrize("end", ["abort", "cancel"])
async def test_abort_or_cancel_during_registration_releases_partial_start(
    flow, relay, end
):
    relay.register_release = asyncio.Event()
    starting = asyncio.create_task(enter_initial(flow))
    await asyncio.wait_for(relay.register_started.wait(), 2)
    session = flow.oauth_session
    if end == "abort":
        await flow.handle_driver_setup(
            AbortDriverSetup(error=IntegrationSetupError.OTHER)
        )
    else:
        starting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await starting
    assert starting.cancelled() and flow.oauth_session is None
    assert session._client.closed and not session._runner.addresses
    assert relay.cancellations and flow.driver._oauth_setup_flow is None


async def test_repeated_preparation_failure_on_restart_remains_on_oauth_screen(
    account_flow, relay
):
    account_flow.preparation_error = True
    await enter_initial(account_flow)
    screen = await account_flow.handle_driver_setup(user(oauth_action="restart"))
    assert "Could not prepare authorization" in str(screen)
    assert not relay.registrations
    assert account_flow.driver._oauth_setup_flow is account_flow


async def test_manual_lifecycle_is_available_during_sequential_setup(flow, relay):
    with pytest.raises(OAuthCallbackError, match="active"):
        await flow.start_oauth()
    await flow.handle_driver_setup(DriverSetupRequest(reconfigure=True, setup_data={}))
    session = await flow.start_oauth()
    assert await flow.start_oauth() is session
    await callback(session)
    await flow.close_oauth()
    assert flow.oauth_result is not None
    await flow.handle_driver_setup(AbortDriverSetup(error=IntegrationSetupError.OTHER))
    assert flow.driver._oauth_setup_flow is None


async def test_plain_update_and_backup_bypass_authorization(flow, relay):
    flow.config.add_or_update(Config("existing", "Existing"))
    await flow.handle_driver_setup(DriverSetupRequest(reconfigure=True, setup_data={}))
    screen = await flow.handle_driver_setup(user(action="update", choice="existing"))
    assert screen.title == "Device" and not relay.registrations


async def test_driver_shutdown_cleans_active_setup(flow):
    await enter_initial(flow)
    session = flow.oauth_session
    # Exercise the real driver shutdown path with its unrelated work stubbed.
    driver = BaseIntegrationDriver.__new__(BaseIntegrationDriver)
    driver._oauth_setup_flow = flow
    driver._remote_lifecycle_lock = asyncio.Lock()
    driver._suspend_subscriptions = AsyncMock()
    driver._command_dispatcher = None
    driver._device_instances = {}
    driver._device_shutdown_tasks = set()
    driver._entity_subscriptions = {}
    driver._subscription_refresh_tasks = {}
    driver._device_connection_tasks = {}
    driver._shutdown_complete = asyncio.Event()
    await driver._shutdown()
    assert session._client.closed and flow.oauth_session is None
    assert driver._shutdown_complete.is_set()


async def test_missing_provider_hooks_fail_before_registration(
    flow, relay, monkeypatch
):
    monkeypatch.setattr(
        OAuthFlow,
        "get_oauth_authorization_url",
        BaseSetupFlow.get_oauth_authorization_url,
    )
    screen = await enter_initial(flow)
    assert "Implement get_oauth_authorization_url" in str(screen)
    assert not relay.registrations


async def test_missing_save_hook_reports_error_without_registration(
    flow, relay, monkeypatch
):
    monkeypatch.setattr(
        OAuthFlow, "save_oauth_configuration", BaseSetupFlow.save_oauth_configuration
    )
    screen = await enter_update(flow)
    assert "Implement save_oauth_configuration" in str(screen)
    assert not relay.registrations


async def test_no_opt_in_does_not_construct_listener(flow, monkeypatch):
    flow.driver.oauth_callbacks = None
    listener = AsyncMock(side_effect=AssertionError("OAuth must remain disabled"))
    monkeypatch.setattr("ucapi_framework.setup.OAuthCallbackSession", listener)
    screen = await enter_initial(flow)
    assert screen.title == "Device"
    listener.assert_not_called()


@pytest.mark.parametrize("change", ["content_type", "oversized", "server_error"])
async def test_invalid_relay_transport_response_is_rejected(relay, change):
    if change == "content_type":
        relay.response_type = "text/html"
    elif change == "oversized":
        relay.registration_overrides = {"padding": "x" * 20000}
    else:
        relay.register_status = 503
    session = OAuthCallbackSession(
        OAuthCallbackOptions(relay_url=relay.origin, bind_host="127.0.0.1", port=0)
    )
    with pytest.raises(OAuthCallbackError):
        await session.start()
    assert session._client is not None and session._client.closed
    assert session._runner is not None and not session._runner.addresses


class DeferredOAuthFlow(OAuthFlow):
    """Device first, optional authorization, then normal additional screens."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.resumes = 0
        self.additional_screens = 0
        self.resume_mode = "pending"
        self.preparations = []

    async def requires_oauth(self):
        return False

    async def query_device(self, input_values):
        return Config("new", "Discovered device")

    async def get_additional_configuration_screen(self, device_config, previous_input):
        self.additional_screens += 1
        return RequestUserInput("Optional cloud features", [])

    async def handle_additional_configuration_response(self, msg):
        if msg.input_values.get("authorize"):
            return await self.enter_oauth(on_complete=self.authorized)
        return None

    async def prepare_oauth(self, selected_config):
        self.preparations.append(selected_config)
        if selected_config:
            selected_config.name = "Only the preparation copy"

    async def authorized(self, oauth_data):
        self.resumes += 1
        if self.resume_mode == "error":
            raise ValueError("private-validation-secret")
        pending = self.pending_device_config
        assert pending is not None
        if self.resume_mode == "replacement":
            return replace(pending, token=oauth_data["token"])
        pending.token = oauth_data["token"]
        if self.resume_mode == "screen":
            return RequestUserInput("Cloud preferences", [])
        return None


@pytest.fixture
async def deferred_flow(flow):
    deferred = DeferredOAuthFlow(flow.config, driver=flow.driver)
    try:
        yield deferred
    finally:
        await deferred._finish_oauth_setup()


async def enter_deferred(flow):
    await enter_initial(flow)
    screen = await flow.handle_driver_setup(user(address="device.local"))
    assert screen.title == "Optional cloud features"
    return screen


@pytest.mark.parametrize("mode", ["pending", "replacement", "screen"])
async def test_deferred_oauth_resumes_pending_device_once(deferred_flow, relay, mode):
    flow = deferred_flow
    flow.resume_mode = mode
    await enter_deferred(flow)
    pending = flow.pending_device_config
    assert not relay.registrations and pending is not None
    assert list(flow.config.all()) == []
    await flow.handle_driver_setup(user(authorize=True))
    assert flow.pending_device_config is pending
    assert flow.preparations[0] is not pending
    assert pending.name == "Discovered device"
    for _ in range(2):
        await flow.handle_driver_setup(user(oauth_action="continue"))
    assert flow.exchanges == flow.resumes == 0
    assert len(relay.registrations) == 1
    await callback(flow.oauth_session)
    result = await flow.handle_driver_setup(user(oauth_action="continue"))
    if mode == "screen":
        assert result.title == "Cloud preferences"
        assert list(flow.config.all()) == []
        result = await flow.handle_driver_setup(user(name="Preferred device"))
    assert isinstance(result, SetupComplete)
    saved = flow.config.get("new")
    assert saved.token == "new-token"
    assert saved.name == (
        "Preferred device" if mode == "screen" else "Discovered device"
    )
    assert flow.exchanges == flow.resumes == flow.additional_screens == 1
    assert flow.pending_device_config is None and flow._oauth_continuation is None


@pytest.mark.parametrize("failure", ["exchange", "continuation"])
async def test_deferred_failure_and_restart_retain_device_and_continuation(
    deferred_flow, relay, failure
):
    flow = deferred_flow
    await enter_deferred(flow)
    pending = flow.pending_device_config
    await flow.handle_driver_setup(user(authorize=True))
    if failure == "exchange":
        flow.fail_exchange = True
    else:
        flow.resume_mode = "error"
    await callback(flow.oauth_session)
    screen = await flow.handle_driver_setup(user(oauth_action="continue"))
    assert "Could not validate" in str(screen) and "secret" not in str(screen)
    assert flow.pending_device_config is pending and not list(flow.config.all())
    attempts = flow.exchanges
    await flow.handle_driver_setup(user(oauth_action="continue"))
    assert flow.exchanges == attempts
    flow.fail_exchange = False
    flow.resume_mode = "pending"
    await flow.handle_driver_setup(user(oauth_action="restart"))
    assert flow.pending_device_config is pending and len(relay.registrations) == 2
    await callback(flow.oauth_session)
    assert isinstance(
        await flow.handle_driver_setup(user(oauth_action="continue")), SetupComplete
    )
    assert flow.config.get("new").token == "new-token"
    assert flow.additional_screens == 1


async def test_optional_oauth_can_be_skipped_without_listener(deferred_flow, relay):
    await enter_deferred(deferred_flow)
    result = await deferred_flow.handle_driver_setup(user(name="Local device"))
    assert isinstance(result, SetupComplete)
    assert deferred_flow.config.get("new").name == "Local device"
    assert not relay.registrations and deferred_flow.exchanges == 0


async def test_deferred_abort_cleans_listener_pending_config_and_callback(
    deferred_flow,
):
    await enter_deferred(deferred_flow)
    await deferred_flow.handle_driver_setup(user(authorize=True))
    session = deferred_flow.oauth_session
    await deferred_flow.handle_driver_setup(
        AbortDriverSetup(error=IntegrationSetupError.OTHER)
    )
    assert session._client.closed and not session._runner.addresses
    assert deferred_flow.pending_device_config is None
    assert deferred_flow._oauth_continuation is None
    assert not list(deferred_flow.config.all())
    with pytest.raises(OAuthCallbackError):
        await deferred_flow.enter_oauth(on_complete=deferred_flow.authorized)


@pytest.mark.parametrize("resume", ["default", "discovery", "configuration"])
async def test_public_entry_without_pending_configuration(flow, resume):
    flow.requires_oauth = AsyncMock(return_value=False)
    await enter_initial(flow)
    completion = AsyncMock(
        return_value=Config("account", "Authorized account")
        if resume == "configuration"
        else None
    )
    if resume == "default":
        flow.continue_after_oauth = completion
        await flow.enter_oauth()
    else:
        await flow.enter_oauth(on_complete=completion)
    await callback(flow.oauth_session)
    result = await flow.handle_driver_setup(user(oauth_action="continue"))
    completion.assert_awaited_once_with({"token": "new-token"})
    if resume == "configuration":
        assert isinstance(result, SetupComplete)
        assert flow.config.get("account").name == "Authorized account"
    else:
        assert result.title == "Device" and flow.discovery_data == {
            "token": "new-token"
        }
        assert flow.exchanges == 1


async def test_deferred_denial_retains_pending_device_for_restart(deferred_flow, relay):
    await enter_deferred(deferred_flow)
    pending = deferred_flow.pending_device_config
    await deferred_flow.handle_driver_setup(user(authorize=True))
    relay.error = "access_denied"
    await callback(deferred_flow.oauth_session)
    screen = await deferred_flow.handle_driver_setup(user(oauth_action="continue"))
    assert "denied" in str(screen)
    assert deferred_flow.pending_device_config is pending
    assert deferred_flow.exchanges == deferred_flow.resumes == 0
    relay.error = None
    await deferred_flow.handle_driver_setup(user(oauth_action="restart"))
    await callback(deferred_flow.oauth_session)
    assert isinstance(
        await deferred_flow.handle_driver_setup(user(oauth_action="continue")),
        SetupComplete,
    )


async def test_deferred_shutdown_cancels_continuation_and_discards_pending(
    deferred_flow,
):
    await enter_deferred(deferred_flow)
    entered = asyncio.Event()

    async def completing(data):
        entered.set()
        await asyncio.Event().wait()

    await deferred_flow.enter_oauth(on_complete=completing)
    session = deferred_flow.oauth_session
    await callback(session)
    request = asyncio.create_task(
        deferred_flow.handle_driver_setup(user(oauth_action="continue"))
    )
    await asyncio.wait_for(entered.wait(), 2)
    await deferred_flow._finish_oauth_setup()
    assert request.cancelled()
    assert session._client.closed and not session._runner.addresses
    assert deferred_flow.pending_device_config is None
    assert deferred_flow._oauth_continuation is None
    assert not list(deferred_flow.config.all())


class ResourceAccountFlow(BaseSetupFlow[Config]):
    """Account-only flow: no device-query or manual-entry stubs needed."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.exchanges = 0
        self._await_setup_completion = AsyncMock()

    async def get_oauth_authorization_url(self, session):
        return f"https://provider.test/authorize?state={session.state}"

    async def handle_oauth_response(self, result):
        self.exchanges += 1
        return {"token": "new-token"}

    async def continue_after_oauth(self, oauth_data):
        return Config("", "Select a resource", oauth_data["token"])

    async def get_additional_configuration_screen(self, device_config, previous_input):
        return RequestUserInput("Select a resource", [])


@pytest.fixture
async def resource_flow(flow):
    resource = ResourceAccountFlow(flow.config, driver=flow.driver)
    try:
        yield resource
    finally:
        await resource._finish_oauth_setup()


async def select_account_resource(flow, action="add"):
    await flow.handle_driver_setup(DriverSetupRequest(reconfigure=True, setup_data={}))
    await flow.handle_driver_setup(user(action=action, choice="existing"))
    await callback(flow.oauth_session)
    screen = await flow.handle_driver_setup(user(oauth_action="continue"))
    assert screen.title == "Select a resource"
    assert flow.pending_device_config.identifier == ""
    return screen


async def test_account_only_flow_selects_final_id_without_query_methods(resource_flow):
    await select_account_resource(resource_flow)
    result = await resource_flow.handle_driver_setup(user(identifier="resource-1"))
    assert isinstance(result, SetupComplete)
    assert resource_flow.config.get("resource-1").token == "new-token"
    assert resource_flow.exchanges == 1


@pytest.mark.parametrize("identifier", ["", "   ", None])
async def test_resource_requires_final_nonempty_id(resource_flow, identifier):
    await select_account_resource(resource_flow)
    result = await resource_flow.handle_driver_setup(user(identifier=identifier))
    assert isinstance(result, SetupError) and not list(resource_flow.config.all())
    assert resource_flow.exchanges == 1


async def test_duplicate_final_resource_cannot_overwrite_existing(resource_flow):
    existing = Config("existing", "Saved resource", "old-token")
    resource_flow.config.add_or_update(existing)
    await select_account_resource(resource_flow)
    result = await resource_flow.handle_driver_setup(user(identifier="existing"))
    assert isinstance(result, SetupError)
    assert resource_flow.config.get("existing") == existing
    assert resource_flow.exchanges == 1


@pytest.mark.parametrize("identifier", ["existing", "other", "new"])
async def test_reauthorization_checks_identity_after_resource_selection(
    resource_flow, identifier
):
    resource_flow.config.add_or_update(Config("existing", "Existing", "old-token"))
    resource_flow.config.add_or_update(Config("other", "Other", "other-token"))
    before = resource_flow.config.snapshot()
    await select_account_resource(resource_flow, action="oauth")
    result = await resource_flow.handle_driver_setup(user(identifier=identifier))
    if identifier == "existing":
        assert isinstance(result, SetupComplete)
        assert resource_flow.config.get("existing").token == "new-token"
        assert resource_flow.config.get("other").token == "other-token"
    else:
        assert isinstance(result, SetupError)
        assert resource_flow.config.snapshot() == before
    assert resource_flow.exchanges == 1


@pytest.mark.parametrize(
    "hook",
    ["handle_oauth_response", "continue_after_oauth", "save_oauth_configuration"],
)
@pytest.mark.parametrize("safe", [True, False])
async def test_explicit_safe_oauth_messages_are_displayed(flow, hook, safe):
    await enter_update(flow)
    message = (
        "This account has no supported devices." if safe else "private-provider-token"
    )
    error = OAuthCallbackError(message) if safe else ValueError(message)
    setattr(flow, hook, AsyncMock(side_effect=error))
    await callback(flow.oauth_session)
    screen = await flow.handle_driver_setup(user(oauth_action="continue"))
    assert (message in str(screen)) is safe
    assert flow.config.get("existing").token == "old-token"
    await flow.handle_driver_setup(user(oauth_action="continue"))
    getattr(flow, hook).assert_awaited_once()


async def test_empty_safe_oauth_error_uses_generic_message(flow):
    await enter_initial(flow)
    flow.handle_oauth_response = AsyncMock(side_effect=OAuthCallbackError(""))
    await callback(flow.oauth_session)
    screen = await flow.handle_driver_setup(user(oauth_action="continue"))
    assert "Could not validate or save authorization" in str(screen)


async def test_account_only_default_device_hooks_fail_only_when_called(resource_flow):
    with pytest.raises(NotImplementedError, match="query_device"):
        await resource_flow.query_device({})
    with pytest.raises(NotImplementedError, match="get_manual_entry_form"):
        resource_flow.get_manual_entry_form()


@pytest.mark.parametrize("expert", ["false", "true"])
async def test_advanced_intro_keeps_managed_oauth_routing(flow, relay, expert):
    screen = await flow.handle_driver_setup(
        DriverSetupRequest(reconfigure=False, setup_data={"uc.expert": expert})
    )
    if expert == "true":
        assert flow._setup_step == SetupSteps.ADVANCED_OPTIONS
        assert not relay.registrations
        screen = await flow.handle_driver_setup(user(**{"uc.mode": "search"}))
    assert flow._setup_step == SetupSteps.OAUTH
    assert flow.oauth_session is not None and len(relay.registrations) == 1
    assert any(setting["id"] == "oauth_link" for setting in screen.settings)
    await callback(flow.oauth_session)
    assert (
        await flow.handle_driver_setup(user(oauth_action="continue"))
    ).title == "Device"
    assert flow.exchanges == 1


async def test_custom_setup_action_can_enter_managed_oauth(flow, relay):
    flow.get_additional_setup_actions = AsyncMock(
        return_value=[
            {"id": "custom_auth", "label": "Authorize account", "advanced_only": True}
        ]
    )

    async def authorized(data):
        return Config("account", "Custom account", data["token"])

    async def handle(action, msg, *, reconfigure):
        assert action == "custom_auth" and not reconfigure
        return await flow.enter_oauth(on_complete=authorized)

    flow.handle_setup_action = handle
    await flow.handle_driver_setup(
        DriverSetupRequest(reconfigure=False, setup_data={"uc.expert": "true"})
    )
    screen = await flow.handle_driver_setup(user(**{"uc.mode": "custom_auth"}))
    assert flow._setup_step == SetupSteps.OAUTH
    assert any(s["id"] == "oauth_link" for s in screen.settings)
    assert len(relay.registrations) == 1
    await callback(flow.oauth_session)
    result = await flow.handle_driver_setup(user(oauth_action="continue"))
    assert isinstance(result, SetupComplete)
    assert flow.config.get("account").token == "new-token"
    assert flow._custom_setup_action is None


async def test_sdk_oauth_action_selects_account_on_separate_form(flow, relay):
    flow.config.add_or_update(Config("first", "First"))
    flow.config.add_or_update(Config("second", "Second"))
    menu = await flow.handle_driver_setup(
        DriverSetupRequest(reconfigure=True, setup_data={"uc.expert": "true"})
    )
    assert [s["id"] for s in menu.settings] == ["uc.action"]
    page = await flow.handle_driver_setup(user(**{"uc.action": "oauth"}))
    assert any(s["id"] == "uc.device" for s in page.settings)
    assert not relay.registrations
    await flow.handle_driver_setup(user(**{"uc.device": "second"}))
    assert flow.selected_config_id == "second" and len(relay.registrations) == 1
    await callback(flow.oauth_session)
    assert isinstance(
        await flow.handle_driver_setup(user(oauth_action="continue")), SetupComplete
    )
    assert flow.config.get("second").token == "new-token"
    assert flow.config.get("first").token == "old-token"
