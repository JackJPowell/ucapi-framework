"""Resource hooks share lifecycle ownership with transport and worker cleanup."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from ucapi_framework.device import DeviceEvents
from tests.test_device import (
    ConcreteExternalClientDevice,
    ConcreteWebSocketPollingDevice,
)
from tests.test_device_lifecycle import device_case as device_case, settle


def assert_transports_stopped(device):
    for name in (
        "_poll_task",
        "_ws_task",
        "_ping_task",
        "_watchdog_task",
        "_reconnect_task",
    ):
        task = getattr(device, name, None)
        assert task is None or task.done()
    for name in ("_client", "_ws", "_connection"):
        assert getattr(device, name, None) is None


async def test_full_cleanup_runs_after_workers_and_transports(device_case):
    _, device, _ = device_case
    connected = asyncio.Event()
    device.events.on(DeviceEvents.CONNECTED, lambda *_: connected.set())
    await device.connect()
    await asyncio.wait_for(connected.wait(), 1)

    async def cleanup():
        assert_transports_stopped(device)

    device.cleanup_resources = AsyncMock(side_effect=cleanup)
    await device.disconnect()
    device.cleanup_resources.assert_awaited_once()
    # A later shutdown may repeat cleanup; hooks must tolerate that.
    await device.shutdown()
    assert device.cleanup_resources.await_count == 2


async def test_concurrent_disconnects_share_hook_and_reconnect_waits(device_case):
    _, device, _ = device_case
    entered, release = asyncio.Event(), asyncio.Event()

    async def cleanup():
        entered.set()
        await release.wait()

    device.cleanup_resources = AsyncMock(side_effect=cleanup)
    first = asyncio.create_task(device.disconnect())
    await asyncio.wait_for(entered.wait(), 1)
    second = asyncio.create_task(device.shutdown())
    reconnect = asyncio.create_task(device.connect())
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    try:
        await settle()
        assert not second.done()
        assert not reconnect.done()
        device.cleanup_resources.assert_awaited_once()
        release.set()
        await asyncio.wait_for(asyncio.gather(second, reconnect), 1)
        device.cleanup_resources.assert_awaited_once()
    finally:
        release.set()
        await device.shutdown()


@pytest.mark.parametrize(
    "device_case",
    ["http", "polling", "external", "websocket", "persistent"],
    indirect=True,
)
async def test_failed_initialization_releases_resources_before_retry(device_case):
    _, device, hook = device_case
    cleaned = asyncio.Event()
    original = getattr(device, hook)
    setattr(
        device, hook, AsyncMock(side_effect=ConnectionError("initialization failed"))
    )
    device.cleanup_resources = AsyncMock(side_effect=lambda: cleaned.set())
    try:
        await device.connect()
        await asyncio.wait_for(cleaned.wait(), 1)
        assert not device.is_connected
        assert getattr(device, "_client", None) is None
        assert getattr(device, "_ws", None) is None
        assert getattr(device, "_connection", None) is None
    finally:
        await device.shutdown()
    setattr(device, hook, original)
    try:
        assert await device.connect()
    finally:
        await device.shutdown()


@pytest.mark.parametrize(
    "device_case", ["http", "polling", "external", "hybrid"], indirect=True
)
@pytest.mark.parametrize("cleanup_fails", [False, True])
async def test_cancelled_startup_propagates_after_resource_cleanup(
    device_case, cleanup_fails, caplog
):
    _, device, hook = device_case
    initializing, cleaned = asyncio.Event(), asyncio.Event()

    async def initialize():
        initializing.set()
        await asyncio.Future()

    async def cleanup():
        cleaned.set()
        if cleanup_fails:
            raise OSError("resource close failed")

    setattr(device, hook, initialize)
    device.cleanup_resources = AsyncMock(side_effect=cleanup)
    connecting = asyncio.create_task(device.connect())
    await asyncio.wait_for(initializing.wait(), 1)
    connecting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(connecting, 1)
    assert cleaned.is_set()
    device.cleanup_resources.assert_awaited_once()
    assert_transports_stopped(device)
    if cleanup_fails:
        assert "resource close failed" in caplog.text
    await device.shutdown()


@pytest.mark.parametrize("device_case", ["websocket", "persistent"], indirect=True)
async def test_background_initialization_cancellation_releases_resources(device_case):
    kind, device, hook = device_case
    entered = asyncio.Event()

    async def initialize():
        entered.set()
        await asyncio.Future()

    setattr(device, hook, initialize)
    device.cleanup_resources = AsyncMock()
    await device.connect()
    await asyncio.wait_for(entered.wait(), 1)
    worker = device._ws_task if kind == "websocket" else device._reconnect_task
    worker.cancel()
    await asyncio.wait_for(asyncio.gather(worker, return_exceptions=True), 1)
    device.cleanup_resources.assert_awaited_once()
    await device.shutdown()


@pytest.mark.parametrize("reconnect", [False, True])
async def test_hybrid_keeps_resources_for_polling_until_full_shutdown(
    mock_device_config, reconnect
):
    device = ConcreteWebSocketPollingDevice(
        mock_device_config, ping_interval=0, reconnect=reconnect
    ).instance
    device.cleanup_resources = AsyncMock()
    connected = asyncio.Event()
    device.events.on(DeviceEvents.CONNECTED, lambda *_: connected.set())
    try:
        await device.connect()
        await asyncio.wait_for(connected.wait(), 1)
        poller = device._poll_task
        assert poller is not None
        await device.disconnect()
        assert not poller.done()
        device.cleanup_resources.assert_not_awaited()
        await device.connect()
        assert device._poll_task is poller
    finally:
        await device.shutdown()
    device.cleanup_resources.assert_awaited_once()
    assert_transports_stopped(device)


async def test_hybrid_failed_websocket_keeps_polling_resources(mock_device_config):
    device = ConcreteWebSocketPollingDevice(
        mock_device_config, ping_interval=0
    ).instance
    device.create_websocket = AsyncMock(side_effect=ConnectionError("offline"))
    device.cleanup_resources = AsyncMock()
    try:
        assert await device.connect()
        device.cleanup_resources.assert_not_awaited()
        assert device._poll_task is not None
        assert not device._poll_task.done()
    finally:
        await device.shutdown()
    device.cleanup_resources.assert_awaited_once()


async def test_hybrid_partial_disconnect_escalates_to_shared_full_cleanup(
    mock_device_config,
):
    device = ConcreteWebSocketPollingDevice(
        mock_device_config, ping_interval=0
    ).instance
    closing, release = asyncio.Event(), asyncio.Event()
    close = device.close_websocket

    async def close_transport():
        closing.set()
        await release.wait()
        await close()

    async def cleanup():
        assert_transports_stopped(device)

    device.close_websocket = close_transport
    device.cleanup_resources = AsyncMock(side_effect=cleanup)
    await device.connect()
    partial = asyncio.create_task(device.disconnect())
    await asyncio.wait_for(closing.wait(), 1)
    full = asyncio.create_task(device.shutdown())
    another_full = asyncio.create_task(device.shutdown())
    await settle()
    device.cleanup_resources.assert_not_awaited()
    release.set()
    await asyncio.wait_for(asyncio.gather(partial, full, another_full), 1)
    device.cleanup_resources.assert_awaited_once()


async def test_transport_and_resource_failures_are_both_reported(
    mock_device_config, caplog
):
    device = ConcreteWebSocketPollingDevice(
        mock_device_config, ping_interval=0
    ).instance
    await device.connect()
    device.close_websocket = AsyncMock(side_effect=OSError("socket close failed"))
    device.cleanup_resources = AsyncMock(side_effect=OSError("session close failed"))
    await device.shutdown()
    assert_transports_stopped(device)
    device.cleanup_resources.assert_awaited_once()
    assert "socket close failed" in caplog.text
    assert "session close failed" in caplog.text


async def test_resource_hook_failure_is_reported_on_full_disconnect(
    device_case, caplog
):
    _, device, _ = device_case
    device.cleanup_resources = AsyncMock(side_effect=OSError("resource cleanup failed"))
    await device.disconnect()
    device.cleanup_resources.assert_awaited_once()
    assert "resource cleanup failed" in caplog.text
    assert_transports_stopped(device)


async def test_failed_ping_worker_does_not_skip_socket_or_resources(
    mock_device_config, caplog
):
    device = ConcreteWebSocketPollingDevice(
        mock_device_config, ping_interval=0
    ).instance
    await device.connect()

    async def fail():
        raise OSError("ping worker failed")

    device._ping_task = asyncio.create_task(fail())
    await asyncio.gather(device._ping_task, return_exceptions=True)
    device.cleanup_resources = AsyncMock()
    await device.shutdown()
    assert device.ws_close_count == 1
    device.cleanup_resources.assert_awaited_once()
    assert_transports_stopped(device)
    assert "ping worker failed" in caplog.text


@pytest.mark.parametrize(
    "device_case",
    ["polling", "websocket", "hybrid", "external", "persistent"],
    indirect=True,
)
async def test_failed_worker_does_not_skip_remaining_transport_cleanup(
    device_case, caplog
):
    kind, device, _ = device_case

    async def fail():
        raise OSError("worker already failed")

    worker = asyncio.create_task(fail())
    await asyncio.gather(worker, return_exceptions=True)
    attribute = {
        "polling": "_poll_task",
        "websocket": "_ws_task",
        "hybrid": "_ws_task",
        "external": "_watchdog_task",
        "persistent": "_reconnect_task",
    }[kind]
    setattr(device, attribute, worker)
    close = AsyncMock()
    if kind in ("websocket", "hybrid"):
        device._ws = object()
        device.close_websocket = close
    elif kind == "external":
        device._client = object()
        device.disconnect_client = close
    elif kind == "persistent":
        device._connection = object()
        device.close_connection = close
    device.cleanup_resources = AsyncMock()

    await device.disconnect()

    assert_transports_stopped(device)
    if kind != "polling":
        close.assert_awaited_once()
    device.cleanup_resources.assert_awaited_once()
    assert "worker already failed" in caplog.text


@pytest.mark.parametrize("device_case", ["polling"], indirect=True)
async def test_cancellation_during_failed_startup_cleanup_does_not_race_reconnect(
    device_case,
):
    _, device, _ = device_case
    closing, release = asyncio.Event(), asyncio.Event()
    initialize = device.establish_connection
    close = device._disconnect_polling

    async def cleanup_transport():
        closing.set()
        await release.wait()
        await close()

    device.establish_connection = AsyncMock(side_effect=OSError("startup failed"))
    device._disconnect_polling = cleanup_transport
    device.cleanup_resources = AsyncMock()
    first = asyncio.create_task(device.connect())
    await asyncio.wait_for(closing.wait(), 1)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    device.establish_connection = AsyncMock(side_effect=initialize)
    second = asyncio.create_task(device.connect())
    try:
        await settle()
        device.establish_connection.assert_not_awaited()
        release.set()
        assert await asyncio.wait_for(second, 1)
        device.cleanup_resources.assert_awaited_once()
    finally:
        release.set()
        await device.shutdown()


async def test_external_client_uses_creation_and_cleanup_hooks_without_public_overrides(
    mock_device_config,
):
    order = []

    class Device(ConcreteExternalClientDevice):
        async def create_client(self):
            self.session = object()
            order.append("create session")
            return await super().create_client()

        async def disconnect_client(self):
            order.append("close client")
            await super().disconnect_client()

        async def cleanup_resources(self):
            assert self._client is None
            assert self._watchdog_task is None or self._watchdog_task.done()
            self.session = None
            order.append("close session")

    device = Device(mock_device_config, enable_watchdog=False)
    device.connect_client_should_fail = True
    assert not await device.connect()
    assert order == ["create session", "close client", "close session"]
    device.connect_client_should_fail = False
    assert await device.connect()
    await device.shutdown()
    assert device.session is None
    assert order == ["create session", "close client", "close session"] * 2
