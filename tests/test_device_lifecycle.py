"""Connection ownership and ordering guarantees across all device patterns."""

import asyncio
from unittest.mock import AsyncMock

import pytest
from ucapi import media_player

from ucapi_framework.device import DeviceEvents
from ucapi_framework.driver import BaseIntegrationDriver
from tests.test_device import (
    ConcreteExternalClientDevice,
    ConcretePersistentConnectionDevice,
    ConcretePollingDevice,
    ConcreteStatelessHTTPDevice,
    ConcreteWebSocketDevice,
    ConcreteWebSocketPollingDevice,
)


@pytest.fixture(
    params=["http", "polling", "websocket", "hybrid", "external", "persistent"]
)
async def device_case(request, mock_device_config):
    kind = request.param
    if kind == "http":
        device = ConcreteStatelessHTTPDevice(mock_device_config)
        device.verify_connection = AsyncMock()
        hook = "verify_connection"
    elif kind == "polling":
        device = ConcretePollingDevice(mock_device_config)
        hook = "establish_connection"
    elif kind == "websocket":
        device = ConcreteWebSocketDevice(mock_device_config, ping_interval=0)
        hook = "create_websocket"
    elif kind == "hybrid":
        device = ConcreteWebSocketPollingDevice(
            mock_device_config, ping_interval=0, keep_polling_on_disconnect=False
        ).instance
        hook = "create_websocket"
    elif kind == "external":
        device = ConcreteExternalClientDevice(mock_device_config, enable_watchdog=False)
        hook = "connect_client"
    else:
        device = ConcretePersistentConnectionDevice(mock_device_config)
        hook = "establish_connection"
    return kind, device, hook


async def settle():
    for _ in range(15):
        await asyncio.sleep(0)


async def test_shutdown_fully_disconnects_each_device_pattern(device_case):
    """Final cleanup stops the device's transport and owned background workers."""
    _, device, _ = device_case
    await device.connect()
    await device.shutdown()
    assert not device.is_connected
    for attribute in (
        "_poll_task",
        "_ws_task",
        "_ping_task",
        "_watchdog_task",
        "_reconnect_task",
    ):
        task = getattr(device, attribute, None)
        assert task is None or task.done()


async def test_hybrid_shutdown_stops_polling_even_when_disconnect_keeps_it(
    mock_device_config,
):
    """Standby fallback policy does not keep polling alive at process exit."""
    device = ConcreteWebSocketPollingDevice(
        mock_device_config, ping_interval=0, keep_polling_on_disconnect=True
    ).instance
    await device.connect()
    try:
        await device.disconnect()
        assert device._poll_task is not None and not device._poll_task.done()
    finally:
        await device.shutdown()
    assert device._poll_task is None
    assert device._ws_task is None


async def test_concurrent_startup_has_one_owner(device_case):
    _, device, hook = device_case
    entered, release, connected = asyncio.Event(), asyncio.Event(), asyncio.Event()
    original = getattr(device, hook)

    async def initialize():
        entered.set()
        await release.wait()
        return await original()

    initialize = AsyncMock(side_effect=initialize)
    setattr(device, hook, initialize)
    device.events.on(DeviceEvents.CONNECTED, lambda *_: connected.set())
    first = asyncio.create_task(device.connect())
    try:
        await asyncio.wait_for(entered.wait(), 1)
        second = asyncio.create_task(device.connect())
        await settle()
        assert initialize.await_count == 1
        release.set()
        assert await asyncio.gather(first, second) == [True, True]
        await asyncio.wait_for(connected.wait(), 1)
        assert initialize.await_count == 1
    finally:
        release.set()
        await device.disconnect()
        await asyncio.gather(first, return_exceptions=True)


async def test_disconnect_cancels_startup_before_it_can_publish_connected(device_case):
    _, device, hook = device_case
    entered = asyncio.Event()
    connected = []

    async def initialize():
        entered.set()
        await asyncio.Future()

    setattr(device, hook, initialize)
    device.events.on(DeviceEvents.CONNECTED, lambda *_: connected.append(True))
    connecting = asyncio.create_task(device.connect())
    await asyncio.wait_for(entered.wait(), 1)
    await asyncio.wait_for(device.disconnect(), 1)
    await asyncio.gather(connecting, return_exceptions=True)
    assert not device.is_connected
    assert not connected
    for name in (
        "_poll_task",
        "_ws_task",
        "_ping_task",
        "_watchdog_task",
        "_reconnect_task",
    ):
        task = getattr(device, name, None)
        assert task is None or task.done()


@pytest.mark.parametrize("cancel_disconnect", [False, True])
async def test_connect_waits_for_disconnect_cleanup(device_case, cancel_disconnect):
    kind, device, _ = device_case
    stopped, release = asyncio.Event(), asyncio.Event()
    # Gate cleanup itself, including device patterns with no physical close hook.
    method = {
        "http": "_disconnect_stateless_http",
        "polling": "_disconnect_polling",
        "websocket": "_disconnect_websocket",
        "hybrid": "_disconnect_websocket_polling",
        "external": "_disconnect_external_client",
        "persistent": "_disconnect_persistent",
    }[kind]
    cleanup = getattr(device, method)

    async def slow_cleanup(*args):
        stopped.set()
        await release.wait()
        await cleanup(*args)

    setattr(device, method, slow_cleanup)
    disconnecting = asyncio.create_task(device.disconnect())
    await asyncio.wait_for(stopped.wait(), 1)
    if cancel_disconnect:
        disconnecting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await disconnecting
    connecting = asyncio.create_task(device.connect())
    try:
        await settle()
        assert not connecting.done()
        release.set()
        await asyncio.wait_for(connecting, 1)
        if not cancel_disconnect:
            await disconnecting
    finally:
        release.set()
        await device.disconnect()


@pytest.mark.parametrize(
    "suspend,resume",
    [
        ("on_r2_enter_standby", "on_r2_exit_standby"),
        ("on_r2_disconnect_cmd", "on_r2_connect_cmd"),
    ],
)
@pytest.mark.parametrize("hub", [False, True])
async def test_driver_shares_entire_connect_override(
    mock_device_config, suspend, resume, hub
):
    entered, release = asyncio.Event(), asyncio.Event()
    initialized, finish = asyncio.Event(), asyncio.Event()

    class DeviceWithInitialization(ConcretePollingDevice):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.initializations = 0
            self.connect_calls = 0

        async def establish_connection(self):
            entered.set()
            await release.wait()
            await super().establish_connection()

        async def connect(self):
            self.connect_calls += 1
            result = await super().connect()
            # Like Yamaha: extra initialization after super().connect() reports
            # connected must still be part of the shared driver operation.
            self.initializations += 1
            initialized.set()
            await finish.wait()
            return result

    driver = BaseIntegrationDriver(
        DeviceWithInitialization, [], require_connection_before_registry=hub
    )
    driver.api.set_device_state = AsyncMock()
    driver.refresh_entity_state = AsyncMock()
    driver.get_device_config = lambda device_id: mock_device_config
    device = DeviceWithInitialization(mock_device_config)
    driver._device_instances[device.identifier] = device
    entity = media_player.MediaPlayer(
        f"media_player.{device.identifier}", "Device", [], {}
    )
    driver.api.available_entities.add(entity)
    driver.api.configured_entities.add(entity)
    driver._entity_subscriptions[entity.id] = {None}
    await getattr(driver, suspend)()
    try:
        await getattr(driver, resume)()
        await asyncio.wait_for(entered.wait(), 1)
        await settle()
        assert device.connect_calls == 1
        release.set()
        await asyncio.wait_for(initialized.wait(), 1)
        # is_connected is now true, but the complete override is not ready yet.
        another = asyncio.create_task(
            driver._ensure_device_connected(device.identifier)
        )
        await settle()
        assert not another.done()
        assert device.initializations == 1
        finish.set()
        assert await another is True
        while driver._subscription_work_tasks:
            await asyncio.gather(*list(driver._subscription_work_tasks))
        assert device.initializations == 1
        assert device.is_connected
    finally:
        release.set()
        finish.set()
        await driver.on_r2_enter_standby()
        await driver.api.available_entities._events.wait_for_complete()
        await driver.api.configured_entities._events.wait_for_complete()


async def test_hybrid_restores_websocket_without_replacing_polling(mock_device_config):
    device = ConcreteWebSocketPollingDevice(
        mock_device_config, ping_interval=0
    ).instance
    try:
        await device.connect()
        poller = device._poll_task
        await device.disconnect()
        assert device._poll_task is poller
        await device.connect()
        assert device.is_websocket_connected
        assert device._poll_task is poller
        assert device.ws_create_count == 2
    finally:
        await device.disconnect_all()


async def test_hybrid_normal_close_cleans_socket_and_ping(mock_device_config):
    device = ConcreteWebSocketPollingDevice(mock_device_config).instance
    device.receive_message = AsyncMock(return_value=None)
    try:
        await device.connect()
        assert device._ws_task is not None
        await asyncio.wait_for(device._ws_task, 1)
        assert device._ws is None
        assert device._ping_task is None
        assert device.ws_close_count == 1
        assert not device.is_websocket_connected
        assert device._poll_task is not None
        assert not device._poll_task.done()
    finally:
        await device.disconnect_all()


async def test_failed_external_initialization_releases_client(mock_device_config):
    device = ConcreteExternalClientDevice(mock_device_config, enable_watchdog=False)
    device.connect_client_should_fail = True
    assert await device.connect() is False
    assert device._client is None
    assert device.disconnect_client_called == 1
    device.connect_client_should_fail = False
    try:
        assert await device.connect() is True
        assert device.is_connected
        assert device.create_client_called == 2
    finally:
        await device.disconnect()


@pytest.mark.parametrize(
    "device_case", ["http", "polling", "hybrid", "external"], indirect=True
)
async def test_cancelled_startup_can_be_retried(device_case):
    kind, device, hook = device_case
    entered = asyncio.Event()
    original = getattr(device, hook)

    async def initialize():
        entered.set()
        await asyncio.Future()

    setattr(device, hook, initialize)
    connecting = asyncio.create_task(device.connect())
    await asyncio.wait_for(entered.wait(), 1)
    connecting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await connecting
    assert not device.is_connected
    if kind == "hybrid":
        assert device._poll_task is None
    if kind == "external":
        assert device._client is None
        assert device.disconnect_client_called == 1
    setattr(device, hook, original)
    try:
        assert await device.connect() is True
        assert device.is_connected
    finally:
        await device.disconnect()


async def test_concurrent_hybrid_disconnect_can_escalate_to_stop_polling(
    mock_device_config,
):
    device = ConcreteWebSocketPollingDevice(
        mock_device_config, ping_interval=0
    ).instance
    closing, release = asyncio.Event(), asyncio.Event()
    close = device.close_websocket

    async def slow_close():
        closing.set()
        await release.wait()
        await close()

    device.close_websocket = slow_close
    await device.connect()
    first = asyncio.create_task(device.disconnect())
    await asyncio.wait_for(closing.wait(), 1)
    second = asyncio.create_task(device.disconnect_all())
    release.set()
    await asyncio.wait_for(asyncio.gather(first, second), 1)
    assert device._poll_task is None
    assert device._ws is None
    assert device.ws_close_count == 1


async def test_hybrid_close_error_still_stops_polling(mock_device_config):
    device = ConcreteWebSocketPollingDevice(
        mock_device_config, ping_interval=0
    ).instance
    device.close_websocket = AsyncMock(side_effect=OSError("Socket already closed"))
    await device.connect()
    await asyncio.wait_for(device.disconnect_all(), 1)
    assert device._ws is None
    assert device._poll_task is None
    assert device._ping_task is None


async def test_persistent_close_error_does_not_stop_recovery(mock_device_config):
    device = ConcretePersistentConnectionDevice(
        mock_device_config, backoff_initial=0.001
    )
    reconnected = asyncio.Event()
    calls = 0

    async def maintain():
        nonlocal calls
        calls += 1
        if calls == 2:
            reconnected.set()
            await asyncio.Future()

    device.maintain_connection = maintain
    device.close_connection = AsyncMock(side_effect=OSError("Socket already closed"))
    try:
        await device.connect()
        await asyncio.wait_for(reconnected.wait(), 1)
        assert device.is_connected
        assert device._reconnect_task is not None
        assert not device._reconnect_task.done()
    finally:
        await device.disconnect()
    assert device._connection is None
    assert device._reconnect_task is None


async def test_later_http_connect_still_verifies_reachability(mock_device_config):
    device = ConcreteStatelessHTTPDevice(mock_device_config)
    device.verify_connection = AsyncMock()
    assert await device.connect() is True
    device.verify_connection.side_effect = ConnectionError("Device went offline")
    assert await device.connect() is False
    assert device.verify_connection.await_count == 2
    assert not device.is_connected


async def test_explicit_driver_connect_still_calls_connected_device_override(
    mock_device_config,
):
    device = ConcretePollingDevice(mock_device_config)
    driver = BaseIntegrationDriver(type(device), [])
    driver.api.set_device_state = AsyncMock()
    driver._device_instances[device.identifier] = device
    await device.connect()
    device.connect = AsyncMock(wraps=device.connect)
    try:
        await driver.on_r2_connect_cmd()
        while driver._subscription_work_tasks:
            await asyncio.gather(*list(driver._subscription_work_tasks))
        device.connect.assert_awaited_once()
    finally:
        await driver.on_r2_enter_standby()
