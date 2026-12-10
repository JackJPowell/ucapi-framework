"""Integration state announcements remain distinct from entity refresh."""

import asyncio
from unittest.mock import AsyncMock

import pytest
from ucapi import DeviceStates

from ucapi_framework import BaseIntegrationDriver, MediaPlayerEntity
from tests.test_driver import DeviceConfigForTests, DeviceForTests


@pytest.fixture
async def driver():
    driver = BaseIntegrationDriver(DeviceForTests, [])
    # Use the real ucapi state setter so its public state tracks announcements.
    driver.api._broadcast_ws_event = AsyncMock()
    driver.refresh_entity_state = AsyncMock()
    for identifier in ("dev1", "dev2"):
        driver.add_configured_device(
            DeviceConfigForTests(identifier, identifier, "localhost"), connect=False
        )
        entity = MediaPlayerEntity(f"media_player.{identifier}", identifier, [], {})
        driver.add_entity(entity)
        driver.api.configured_entities.add(entity)
    yield driver
    await driver.shutdown()
    await driver.api.available_entities._events.wait_for_complete()
    await driver.api.configured_entities._events.wait_for_complete()


async def test_remote_connect_and_multiple_devices_announce_connected_once(driver):
    await driver.on_r2_connect_cmd()
    while driver._subscription_work_tasks:
        await asyncio.gather(*list(driver._subscription_work_tasks))
    for device in driver._device_instances.values():
        await device.events.wait_for_complete()

    broadcasts = driver.api._broadcast_ws_event.await_args_list
    states = [call.args[1]["state"] for call in broadcasts if "state" in call.args[1]]
    assert states == [DeviceStates.CONNECTED]
    assert driver.api.device_state == DeviceStates.CONNECTED
    assert {call.args[0] for call in driver.refresh_entity_state.await_args_list} == {
        "media_player.dev1",
        "media_player.dev2",
    }


async def test_repeated_device_connected_still_refreshes_entities(driver):
    await driver.on_device_connected("dev1")
    await driver.on_device_connected("dev1")
    driver.api._broadcast_ws_event.assert_awaited_once()
    assert driver.refresh_entity_state.await_count == 2
    driver.refresh_entity_state.assert_awaited_with("media_player.dev1")


@pytest.mark.parametrize("state", [DeviceStates.DISCONNECTED, DeviceStates.ERROR])
async def test_device_connection_announces_real_state_transition(driver, state):
    await driver.api.set_device_state(state)
    driver.api._broadcast_ws_event.reset_mock()
    await driver.on_device_connected("dev1")
    assert driver.api.device_state == DeviceStates.CONNECTED
    driver.api._broadcast_ws_event.assert_awaited_once()
    assert driver.api._broadcast_ws_event.await_args.args[1] == {
        "state": DeviceStates.CONNECTED
    }


async def test_explicit_remote_connect_still_announces_existing_state(driver):
    await driver.api.set_device_state(DeviceStates.CONNECTED)
    driver.api._broadcast_ws_event.reset_mock()
    await driver.on_r2_connect_cmd()
    # Retain an explicit announcement for clients requesting a connection.
    assert driver.api._broadcast_ws_event.await_args.args[1] == {
        "state": DeviceStates.CONNECTED
    }
