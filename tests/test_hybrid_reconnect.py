"""Optional WebSocket recovery keeps one independent hybrid poller alive."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from ucapi_framework.device import DeviceEvents
from tests.test_device import ConcreteWebSocketPollingDevice


@pytest.fixture
async def hybrid(mock_device_config):
    device = ConcreteWebSocketPollingDevice(
        mock_device_config,
        reconnect=True,
        reconnect_interval=0.001,
        reconnect_max=0.002,
        reconnect_backoff_factor=1,
        ping_interval=0,
    ).instance
    yield device
    await device.shutdown()


async def test_initial_failure_recovers_without_replacing_poller(hybrid):
    connected = asyncio.Event()
    original = hybrid.create_websocket
    attempts = 0

    async def create():
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise ConnectionError("offline")
        return await original()

    hybrid.create_websocket = AsyncMock(side_effect=create)
    hybrid.events.on(DeviceEvents.CONNECTED, lambda *_: connected.set())
    assert await hybrid.connect()
    poller = hybrid._poll_task
    await asyncio.wait_for(connected.wait(), 1)
    assert attempts == 2
    assert hybrid.is_connected
    assert hybrid._poll_task is poller
    assert hybrid.poll_count > 0


@pytest.mark.parametrize("closed", [None, ConnectionError("socket lost")])
async def test_normal_and_error_closure_reconnect_and_clean_old_socket(hybrid, closed):
    reconnected = asyncio.Event()
    connections = 0

    def connected(*_):
        nonlocal connections
        connections += 1
        if connections == 2:
            reconnected.set()

    original = hybrid.receive_message
    first = True

    async def receive():
        nonlocal first
        if first:
            first = False
            if isinstance(closed, Exception):
                raise closed
            return closed
        return await original()

    hybrid.receive_message = AsyncMock(side_effect=receive)
    hybrid.events.on(DeviceEvents.CONNECTED, connected)
    await hybrid.connect()
    poller = hybrid._poll_task
    await asyncio.wait_for(reconnected.wait(), 1)
    assert hybrid.ws_create_count == 2
    assert hybrid.ws_close_count == 1
    assert hybrid._poll_task is poller
    assert hybrid.is_connected


async def test_repeated_connect_during_startup_has_one_websocket_worker(hybrid):
    entered, release = asyncio.Event(), asyncio.Event()
    original = hybrid.create_websocket

    async def create():
        entered.set()
        await release.wait()
        return await original()

    hybrid.create_websocket = AsyncMock(side_effect=create)
    await hybrid.connect()
    await asyncio.wait_for(entered.wait(), 1)
    worker, poller = hybrid._ws_task, hybrid._poll_task
    assert await asyncio.gather(hybrid.connect(), hybrid.connect()) == [True, True]
    assert hybrid._ws_task is worker
    assert hybrid._poll_task is poller
    hybrid.create_websocket.assert_awaited_once()
    release.set()


@pytest.mark.parametrize("operation", ["disconnect", "shutdown"])
async def test_disconnect_and_shutdown_stop_pending_retries(hybrid, operation):
    failed = asyncio.Event()

    async def create():
        failed.set()
        raise ConnectionError("offline")

    hybrid._reconnect_interval = 60
    hybrid._reconnect_max = 60
    hybrid.create_websocket = AsyncMock(side_effect=create)
    await hybrid.connect()
    await asyncio.wait_for(failed.wait(), 1)
    worker, poller = hybrid._ws_task, hybrid._poll_task
    await getattr(hybrid, operation)()
    assert worker.done()
    assert hybrid._ws_task is None
    hybrid.create_websocket.assert_awaited_once()
    if operation == "disconnect":
        assert hybrid._poll_task is poller
        assert not poller.done()
    else:
        assert poller.done()
        assert hybrid._poll_task is None


@pytest.mark.parametrize("kwargs", [{}, {"reconnect": False}])
async def test_reconnect_disabled_preserves_single_attempt(mock_device_config, kwargs):
    device = ConcreteWebSocketPollingDevice(
        mock_device_config, ping_interval=0, **kwargs
    ).instance
    device.create_websocket = AsyncMock(side_effect=ConnectionError("offline"))
    try:
        assert await device.connect()
        for _ in range(5):
            await asyncio.sleep(0)
        device.create_websocket.assert_awaited_once()
        assert device._ws_task is None
        assert device._poll_task is not None and not device._poll_task.done()
    finally:
        await device.shutdown()


@pytest.mark.parametrize(
    "kwargs",
    [
        {"reconnect_interval": 0},
        {"reconnect_max": float("inf")},
        {"reconnect_backoff_factor": 0.5},
    ],
)
async def test_hybrid_validates_retry_settings(mock_device_config, kwargs):
    with pytest.raises(ValueError):
        ConcreteWebSocketPollingDevice(mock_device_config, reconnect=True, **kwargs)
