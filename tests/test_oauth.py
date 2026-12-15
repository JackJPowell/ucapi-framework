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
        {"allowed_hosts": ("evil/path",)},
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


async def test_host_and_method_validation(session, relay):
    assert (await callback(session, headers={"Host": f"evil.test:{session.port}"}))[
        0
    ] == 400
    assert (await callback(session, headers={"Host": "127.0.0.1:1"}))[0] == 400
    assert (
        await callback(session, headers={"Host": f"user@127.0.0.1:{session.port}"})
    )[0] == 400
    assert (await callback(session, method="POST"))[0] == 405
    assert (await callback(session, headers={"Host": f"@127.0.0.1:{session.port}"}))[
        0
    ] == 400
    assert (await callback(session, method="HEAD"))[0] == 405
    assert not relay.redemptions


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
        assert (await callback(session))[0] == 400
        assert (await callback(session, headers={"Host": "remote.local:12345"}))[
            0
        ] == 200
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


@pytest.fixture
async def flow(relay, tmp_path):
    config = BaseConfigManager(str(tmp_path), config_class=Config)
    driver = SimpleNamespace(
        oauth_callbacks=OAuthCallbackOptions(
            relay_url=relay.origin, bind_host="127.0.0.1", port=0
        ),
        _oauth_setup_owner=None,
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


async def test_default_setup_defers_listener_and_reuses_pending_screen(flow, relay):
    await flow.handle_driver_setup(DriverSetupRequest(reconfigure=False, setup_data={}))
    assert not relay.registrations and flow.oauth_session is None
    screen = await flow.handle_driver_setup(user(restore_from_backup="false"))
    assert flow._setup_step == SetupSteps.OAUTH
    assert any(setting["id"] == "oauth_link" for setting in screen.settings)
    session = flow.oauth_session
    for _ in range(2):
        screen = await flow.handle_driver_setup(user(oauth_action="continue"))
        assert "haven't received" in str(screen)
        assert any(setting["id"] == "oauth_link" for setting in screen.settings)
        assert screen.settings[-1]["field"]["dropdown"]["value"] == "continue"
    assert flow.oauth_session is session and len(relay.registrations) == 1
    assert flow.url_calls == 1


async def test_local_branch_bypasses_oauth_without_bypassing_dispatcher(flow, relay):
    flow.requires_oauth = AsyncMock(return_value=False)
    screen = await enter_initial(flow)
    assert screen.title == "Device" and flow._setup_step == SetupSteps.MANUAL_ENTRY
    assert not relay.registrations and flow.oauth_session is None
    assert flow.driver._oauth_setup_owner is flow
    await flow.handle_driver_setup(AbortDriverSetup(error=IntegrationSetupError.OTHER))
    assert flow.driver._oauth_setup_owner is None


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
    assert session.result is None and flow.driver._oauth_setup_owner is None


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


async def test_duplicate_continue_exchanges_and_saves_once(flow):
    await enter_update(flow)
    await callback(flow.oauth_session)
    flow.exchange_release = asyncio.Event()
    first = asyncio.create_task(flow.handle_driver_setup(user(oauth_action="continue")))
    await asyncio.wait_for(flow.exchange_started.wait(), 2)
    second = asyncio.create_task(
        flow.handle_driver_setup(user(oauth_action="continue"))
    )
    flow.exchange_release.set()
    await asyncio.gather(first, second)
    assert flow.exchanges == 1 and flow.saves == 1


async def test_abort_during_exchange_preserves_config_and_releases_owner(flow):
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
    assert flow.driver._oauth_setup_owner is None and session.result is None


async def test_concurrent_entry_is_busy_and_manual_lifecycle_is_available(flow, relay):
    with pytest.raises(OAuthCallbackError, match="active"):
        await flow.start_oauth()
    request = DriverSetupRequest(reconfigure=True, setup_data={})
    await flow.handle_driver_setup(request)
    assert isinstance(await flow.handle_driver_setup(request), SetupError)
    other = OAuthFlow(flow.config, driver=flow.driver)
    assert isinstance(await other.handle_driver_setup(request), SetupError)
    session = await flow.start_oauth()
    assert await flow.start_oauth() is session
    await callback(session)
    await flow.close_oauth()
    assert flow.oauth_result is not None
    await flow.handle_driver_setup(AbortDriverSetup(error=IntegrationSetupError.OTHER))
    await other.handle_driver_setup(request)
    assert flow.driver._oauth_setup_owner is other
    await other._finish_oauth_setup()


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
    driver._oauth_setup_owner = flow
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


async def test_late_attempt_cleanup_cannot_clear_replacement(flow, monkeypatch):
    await enter_initial(flow)
    old = flow.oauth_session
    close = old.close
    entered, release = asyncio.Event(), asyncio.Event()
    calls = 0

    async def delayed_close():
        nonlocal calls
        calls += 1
        if calls == 1:
            entered.set()
            await release.wait()
        await close()

    monkeypatch.setattr(old, "close", delayed_close)
    late_cleanup = asyncio.create_task(flow._finish_oauth_setup())
    await asyncio.wait_for(entered.wait(), 2)
    await flow._finish_oauth_setup()
    await enter_initial(flow)
    replacement = flow.oauth_session
    release.set()
    await late_cleanup
    assert flow.oauth_session is replacement and replacement is not old
    assert replacement.status == "pending" and flow.driver._oauth_setup_owner is flow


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
