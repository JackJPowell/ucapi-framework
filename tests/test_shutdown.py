"""Terminal driver cleanup and the optional wait-and-shutdown entry point."""

import asyncio
from unittest.mock import AsyncMock

import pytest
from ucapi import StatusCodes

from ucapi_framework import BaseIntegrationDriver, MediaPlayerEntity
from tests.test_driver import DeviceConfigForTests, DeviceForTests


@pytest.fixture
async def driver():
    driver = BaseIntegrationDriver(DeviceForTests, [], command_buffering=True)
    driver.api.set_device_state = AsyncMock()
    driver._add_device_instance(DeviceConfigForTests("dev1", "Device", "localhost"))
    yield driver
    await driver.shutdown()


async def test_run_cancellation_waits_for_cleanup_and_propagates(driver):
    entered, release = asyncio.Event(), asyncio.Event()

    async def cleanup():
        entered.set()
        await release.wait()

    device = driver._device_instances["dev1"]
    device.shutdown = AsyncMock(side_effect=cleanup)
    run = asyncio.create_task(driver.run())
    await asyncio.sleep(0)
    assert not run.done()
    run.cancel()
    await asyncio.wait_for(entered.wait(), 1)
    assert not run.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(run, 1)
    device.shutdown.assert_awaited_once()


async def test_explicit_shutdown_releases_run_and_cannot_restart(driver):
    device = driver._device_instances["dev1"]
    device.connect = AsyncMock(return_value=True)
    device.shutdown = AsyncMock()
    run = asyncio.create_task(driver.run())

    await driver.shutdown()
    await asyncio.wait_for(run, 1)
    await asyncio.wait_for(driver.run(), 1)
    await driver.on_r2_connect_cmd()
    await driver.on_r2_exit_standby()
    await driver.on_r2_disconnect_cmd()
    await driver.on_r2_enter_standby()
    driver.on_device_added(DeviceConfigForTests("dev2", "Other", "localhost"))
    device.connect.assert_not_awaited()
    device.shutdown.assert_awaited_once()
    driver.api.set_device_state.assert_not_awaited()
    assert not await driver._connect_device(device)
    with pytest.raises(RuntimeError, match="after driver shutdown"):
        driver.add_configured_device(DeviceConfigForTests("dev2", "Other", "localhost"))


async def test_cancelled_shutdown_caller_does_not_cancel_shared_cleanup(driver):
    entered, release = asyncio.Event(), asyncio.Event()

    async def cleanup():
        entered.set()
        await release.wait()

    device = driver._device_instances["dev1"]
    device.shutdown = AsyncMock(side_effect=cleanup)
    first = asyncio.create_task(driver.shutdown())
    await asyncio.wait_for(entered.wait(), 1)
    second = asyncio.create_task(driver.shutdown())
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    assert not driver._shutdown_complete.is_set()
    release.set()
    await asyncio.wait_for(second, 1)
    await driver.shutdown()
    device.shutdown.assert_awaited_once()


async def test_device_failure_does_not_skip_other_cleanup_or_mask_cancellation(
    driver, caplog
):
    first = driver._device_instances["dev1"]
    first.shutdown = AsyncMock(side_effect=ConnectionError("cleanup failed"))
    second = driver._add_device_instance(
        DeviceConfigForTests("dev2", "Other", "localhost")
    )
    second.shutdown = AsyncMock()
    run = asyncio.create_task(driver.run())
    await asyncio.sleep(0)
    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(run, 1)

    first.shutdown.assert_awaited_once()
    second.shutdown.assert_awaited_once()
    assert "Failed to shut down device dev1" in caplog.text
    assert "cleanup failed" in caplog.text


async def test_shutdown_does_not_call_remote_policy_override(driver):
    driver.on_r2_disconnect_cmd = AsyncMock(side_effect=AssertionError("Remote policy"))
    device = driver._device_instances["dev1"]
    device.disconnect = AsyncMock()
    await driver.shutdown()
    driver.on_r2_disconnect_cmd.assert_not_awaited()
    device.disconnect.assert_awaited_once()


async def test_shutdown_awaits_cancelled_framework_work_but_leaves_unrelated_task(
    driver,
):
    entered, cancelled = asyncio.Event(), asyncio.Event()

    async def work():
        entered.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    task = driver._start_subscription_work(work())
    unrelated = asyncio.create_task(asyncio.Event().wait())
    await asyncio.wait_for(entered.wait(), 1)
    try:
        await driver.shutdown()
        assert task.cancelled()
        assert cancelled.is_set()
        assert not unrelated.done()
        assert not driver._subscription_work_tasks
    finally:
        unrelated.cancel()
        await asyncio.gather(unrelated, return_exceptions=True)


async def test_shutdown_cancels_shared_connection_and_refresh(driver):
    connecting, refreshing = asyncio.Event(), asyncio.Event()
    device = driver._device_instances["dev1"]

    async def connect():
        connecting.set()
        await asyncio.Future()

    async def refresh():
        refreshing.set()
        await asyncio.Future()

    device.connect = AsyncMock(side_effect=connect)
    connection = driver._start_subscription_work(driver._connect_device(device))
    refresh_task = asyncio.create_task(refresh())
    driver._subscription_refresh_tasks["test"] = refresh_task
    driver._entity_subscriptions["test"] = {None}
    await asyncio.wait_for(connecting.wait(), 1)
    await asyncio.wait_for(refreshing.wait(), 1)
    await driver.shutdown()

    assert connection.cancelled()
    assert refresh_task.cancelled()
    assert not driver._device_connection_tasks
    assert not driver._subscription_refresh_tasks
    assert not driver._entity_subscriptions


@pytest.mark.parametrize("remove", ["remove_device", "clear_devices"])
async def test_shutdown_awaits_cleanup_for_detached_devices(driver, remove):
    entered, release = asyncio.Event(), asyncio.Event()

    async def cleanup():
        entered.set()
        await release.wait()

    device = driver._device_instances["dev1"]
    device.shutdown = AsyncMock(side_effect=cleanup)
    if remove == "remove_device":
        driver.remove_device("dev1")
    else:
        driver.clear_devices()
    await asyncio.wait_for(entered.wait(), 1)
    shutdown = asyncio.create_task(driver.shutdown())
    await asyncio.sleep(0)
    assert not shutdown.done()
    release.set()
    await asyncio.wait_for(shutdown, 1)
    assert not driver._device_shutdown_tasks
    device.shutdown.assert_awaited_once()


async def test_shutdown_cancels_setup_registration(driver):
    driver._require_connection_before_registry = True
    entered, cancelled = asyncio.Event(), asyncio.Event()

    async def register(_):
        entered.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    driver.async_add_configured_device = AsyncMock(side_effect=register)
    driver.on_device_added(DeviceConfigForTests("dev2", "Other", "localhost"))
    await asyncio.wait_for(entered.wait(), 1)
    await driver.shutdown()
    assert cancelled.is_set()
    assert driver._pending_setup_task.cancelled()


async def test_shutdown_cancels_buffered_send_before_device_cleanup(driver):
    device = driver._device_instances["dev1"]
    await device.connect()
    started, cancelled = asyncio.Event(), asyncio.Event()

    async def handler(_):
        started.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    async def cleanup():
        assert cancelled.is_set()

    device.shutdown = AsyncMock(side_effect=cleanup)
    entity = MediaPlayerEntity("media_player.dev1", "Player", [], {})
    driver.add_entity(entity)
    request = asyncio.create_task(
        driver.dispatch_command(
            entity,
            "on",
            None,
            websocket=None,
            call_next=handler,
        )
    )
    await asyncio.wait_for(started.wait(), 1)
    await driver.shutdown()
    assert await asyncio.wait_for(request, 1) == StatusCodes.SERVICE_UNAVAILABLE
    device.shutdown.assert_awaited_once()


async def test_shutdown_before_initialization_is_safe():
    driver = BaseIntegrationDriver(DeviceForTests, [])
    await driver.shutdown()
    await driver.shutdown()
    await asyncio.wait_for(driver.run(), 1)


@pytest.mark.parametrize("buffering", [True, False])
async def test_shutdown_rejects_dispatch_even_when_command_bypasses_buffering(
    buffering,
):
    driver = BaseIntegrationDriver(DeviceForTests, [], command_buffering=buffering)
    await driver.shutdown()
    handler = AsyncMock(return_value=StatusCodes.OK)
    # Rejection occurs before resolving a device or interpreting the entity.
    assert (
        await driver.dispatch_command(
            MediaPlayerEntity("media_player.dev1", "Player", [], {}),
            "on",
            None,
            websocket=None,
            call_next=handler,
        )
        == StatusCodes.SERVICE_UNAVAILABLE
    )
    handler.assert_not_awaited()
