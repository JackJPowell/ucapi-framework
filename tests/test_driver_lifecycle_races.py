"""Small lifecycle safeguards for a single Remote."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from ucapi_framework import BaseIntegrationDriver
from tests.test_driver import DeviceConfigForTests, DeviceForTests


@pytest.fixture
async def driver():
    driver = BaseIntegrationDriver(DeviceForTests, [])
    driver.api.set_device_state = AsyncMock()
    yield driver
    await driver.shutdown()
    await driver.api.configured_entities._events.wait_for_complete()


def add_device(driver, identifier="dev1"):
    config = DeviceConfigForTests(identifier, "Device", "localhost")
    return driver._add_device_instance(config)


@pytest.mark.parametrize("handler", ["on_r2_enter_standby", "on_r2_disconnect_cmd"])
async def test_failed_close_does_not_skip_other_targets(driver, caplog, handler):
    first = add_device(driver, "dev1")
    second = add_device(driver, "dev2")
    first.disconnect = AsyncMock(side_effect=ConnectionError("close failed"))
    second.disconnect = AsyncMock()
    try:
        await getattr(driver, handler)()
        second.disconnect.assert_awaited_once()
        assert driver._subscriptions_suspended
        assert "Failed to disconnect device dev1" in caplog.text
    finally:
        first.disconnect = AsyncMock()


async def test_oauth_cleanup_error_does_not_skip_device_shutdown(driver, caplog):
    device = add_device(driver)
    device.shutdown = AsyncMock()
    driver._oauth_setup_flow = MagicMock()
    driver._oauth_setup_flow._finish_oauth_setup = AsyncMock(
        side_effect=ConnectionError("callback listener close failed")
    )
    await driver.shutdown()
    device.shutdown.assert_awaited_once()
    assert "Failed to clean up OAuth setup" in caplog.text


async def test_removed_device_cannot_register_setup_entities_after_connect(driver):
    config = DeviceConfigForTests("dev1", "Device", "localhost")
    device = add_device(driver)
    entered, release = asyncio.Event(), asyncio.Event()

    async def connect():
        entered.set()
        await release.wait()
        return True

    device.connect = AsyncMock(side_effect=connect)
    driver.async_register_available_entities = AsyncMock()
    addition = asyncio.create_task(driver.async_add_configured_device(config))
    try:
        await asyncio.wait_for(entered.wait(), 1)
        driver.remove_device("dev1")
        replacement = add_device(driver)
        release.set()
        assert await asyncio.wait_for(addition, 1) is False
        driver.async_register_available_entities.assert_not_awaited()
        assert driver.get_device("dev1") is replacement
    finally:
        release.set()
        await asyncio.gather(addition, return_exceptions=True)
