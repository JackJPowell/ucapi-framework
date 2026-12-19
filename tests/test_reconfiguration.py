"""Opt-in runtime reconfiguration without private integration driver calls."""

import asyncio
from dataclasses import replace
from unittest.mock import AsyncMock, Mock

import pytest
from ucapi import StatusCodes

from ucapi_framework import (
    BaseConfigManager,
    BaseSetupFlow,
    BaseIntegrationDriver,
    DeviceReconfigurationError,
)
from tests.test_driver import DeviceForTests, DeviceConfigForTests
from ucapi_framework import MediaPlayerEntity


@pytest.fixture
async def driver(tmp_path):
    driver = BaseIntegrationDriver(DeviceForTests, [], command_buffering=True)
    driver.api.set_device_state = AsyncMock()
    config_manager = BaseConfigManager(str(tmp_path), config_class=DeviceConfigForTests)
    driver.config_manager = config_manager
    for device_id in ("a", "b"):
        config = DeviceConfigForTests(device_id, "Old " + device_id, "localhost")
        config_manager.add_or_update(config)
        driver._add_device_instance(config)
    yield driver
    await driver.shutdown()


def updates(driver):
    return [
        replace(config, name="New " + config.identifier)
        for config in driver.config_manager.snapshot()
    ]


@pytest.mark.parametrize("explicit", [False, True])
async def test_apply_only_updates_live_values_without_stopping_any_work(
    driver, explicit
):
    device = driver.get_device("a")
    await device.connect()
    entered, release = asyncio.Event(), asyncio.Event()

    async def ongoing_work():
        entered.set()
        await release.wait()

    work = driver._start_subscription_work(ongoing_work())
    await entered.wait()
    device.prepare_for_reconfiguration = AsyncMock()
    device.disconnect = AsyncMock()
    device.connect = AsyncMock()
    original_suspend = driver._suspend_subscriptions
    suspend = AsyncMock()
    driver._suspend_subscriptions = suspend
    driver._entity_subscriptions["existing"] = {None}
    options = {"restart": False} if explicit else {}

    def commit():
        assert not driver._subscriptions_suspended
        assert device.is_connected
        return driver.config_manager.commit_updates(updates(driver))

    try:
        result = await driver.reconfigure_devices(["a"], commit=commit, **options)
        assert result.committed and result.applied == ("a",)
        assert not result.connected and not result.deferred and not result.failed
        assert device.name == "New a" and device.is_connected
        assert not work.done()
        assert driver._entity_subscriptions == {"existing": {None}}
        device.prepare_for_reconfiguration.assert_not_awaited()
        device.disconnect.assert_not_awaited()
        device.connect.assert_not_awaited()
        suspend.assert_not_awaited()
    finally:
        driver._suspend_subscriptions = original_suspend
        release.set()
        await work


async def test_apply_only_save_failure_leaves_connected_device_and_config_unchanged(
    driver,
):
    device = driver.get_device("a")
    await device.connect()
    original = device.device_config
    device.prepare_for_reconfiguration = AsyncMock()
    device.disconnect = AsyncMock()
    device.connect = AsyncMock()
    with pytest.raises(DeviceReconfigurationError):
        await driver.reconfigure_devices(["a"], commit=lambda: False)
    assert device.device_config is original and device.is_connected
    device.prepare_for_reconfiguration.assert_not_awaited()
    device.disconnect.assert_not_awaited()
    device.connect.assert_not_awaited()


async def test_apply_only_preserves_standby_without_requesting_a_reconnection(driver):
    await driver.on_r2_enter_standby()
    device = driver.get_device("a")
    device.prepare_for_reconfiguration = AsyncMock()
    device.connect = AsyncMock()
    result = await driver.reconfigure_devices(
        ["a"], commit=lambda: driver.config_manager.commit_updates(updates(driver))
    )
    assert result.applied == ("a",) and not result.connected and not result.deferred
    assert driver._subscriptions_suspended and device.name == "New a"
    device.prepare_for_reconfiguration.assert_not_awaited()
    device.connect.assert_not_awaited()


async def test_batch_commit_happens_after_quiescing_and_before_apply(driver):
    observed = []
    for device_id in ("a", "b"):
        device = driver.get_device(device_id)
        prepare = device.prepare_for_reconfiguration
        apply = device.apply_configuration

        async def preparing(prepare=prepare, device_id=device_id):
            observed.append("stop-" + device_id)
            await prepare()

        async def applying(config, apply=apply, device_id=device_id):
            observed.append("apply-" + device_id)
            await apply(config)

        device.prepare_for_reconfiguration = preparing
        device.apply_configuration = applying

    def commit():
        observed.append("commit")
        assert driver._subscriptions_suspended
        return driver.config_manager.commit_updates(updates(driver))

    result = await driver.reconfigure_devices(["a", "b"], commit=commit, restart=True)
    assert observed == ["stop-a", "stop-b", "commit", "apply-a", "apply-b"]
    assert result.committed and result.applied == ("a", "b")
    assert result.connected == ("a", "b") and not result.failed
    assert driver.get_device("a").name == "New a"
    assert not driver._subscriptions_suspended


@pytest.mark.parametrize("raises", [False, True])
async def test_failed_commit_resumes_old_configuration(driver, raises):
    original = driver.get_device("a").device_config

    def commit():
        if raises:
            raise ValueError("private-credentials")
        return False

    with pytest.raises(DeviceReconfigurationError) as caught:
        await driver.reconfigure_devices(["a"], commit=commit, restart=True)
    assert "private" not in str(caught.value)
    assert driver.get_device("a").device_config is original
    assert driver.get_device("a").is_connected
    assert not driver._reconfiguring_devices


async def test_prepare_failure_does_not_call_commit_and_recovers_old_device(driver):
    device = driver.get_device("a")
    device.prepare_for_reconfiguration = AsyncMock(side_effect=ValueError("failed"))
    commit = Mock()
    with pytest.raises(DeviceReconfigurationError):
        await driver.reconfigure_devices(["a"], commit=commit, restart=True)
    commit.assert_not_called()
    assert device.name == "Old a" and device.is_connected


async def test_suspended_driver_applies_config_without_waking_or_losing_intent(driver):
    await driver.on_r2_enter_standby()
    driver._entity_subscriptions["example"] = {None}
    device = driver.get_device("a")
    device.connect = AsyncMock(return_value=True)
    result = await driver.reconfigure_devices(
        ["a"],
        commit=lambda: driver.config_manager.commit_updates(updates(driver)),
        restart=True,
    )
    assert result.committed and result.applied == ("a",)
    assert result.deferred == ("a",) and driver._subscriptions_suspended
    assert driver._entity_subscriptions == {"example": {None}}
    device.connect.assert_not_awaited()
    assert device.name == "New a"


async def test_connection_failure_is_distinct_from_committed_configuration(driver):
    device = driver.get_device("a")
    device.connect = AsyncMock(return_value=False)
    result = await driver.reconfigure_devices(
        ["a"],
        commit=lambda: driver.config_manager.commit_updates(updates(driver)),
        restart=True,
    )
    assert result.committed and result.applied == ("a",) and result.failed == ("a",)
    assert device.name == "New a" and driver.config_manager.get("a").name == "New a"


async def test_apply_failure_blocks_old_client_until_successful_retry(driver):
    device = driver.get_device("a")
    original_apply = device.apply_configuration
    device.apply_configuration = AsyncMock(
        side_effect=ValueError("client rebuild failed")
    )
    result = await driver.reconfigure_devices(
        ["a"],
        commit=lambda: driver.config_manager.commit_updates(updates(driver)),
        restart=True,
    )
    assert result.committed and result.failed == ("a",) and not result.applied
    assert not await driver._connect_device(device)
    with pytest.raises(DeviceReconfigurationError):
        await driver.reconfigure_devices(["a"], commit=lambda: False, restart=True)
    assert not await driver._connect_device(device)
    device.apply_configuration = original_apply
    result = await driver.reconfigure_devices(["a"], restart=True)
    assert (
        not result.committed and result.applied == ("a",) and result.connected == ("a",)
    )


async def test_cancelled_caller_does_not_interrupt_commit_and_apply(driver):
    entered, release = asyncio.Event(), asyncio.Event()
    device = driver.get_device("a")
    original = device.prepare_for_reconfiguration

    async def prepare():
        entered.set()
        await release.wait()
        await original()

    device.prepare_for_reconfiguration = prepare
    caller = asyncio.create_task(
        driver.reconfigure_devices(
            ["a"],
            commit=lambda: driver.config_manager.commit_updates(updates(driver)),
            restart=True,
        )
    )
    await entered.wait()
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller
    release.set()
    await asyncio.gather(*list(driver._device_reconfiguration_tasks))
    assert device.name == "New a" and not driver._subscriptions_suspended


async def test_shutdown_during_prepare_does_not_commit_or_reconnect(driver):
    entered, release = asyncio.Event(), asyncio.Event()
    device = driver.get_device("a")

    async def prepare():
        entered.set()
        await release.wait()

    device.prepare_for_reconfiguration = prepare
    commit = Mock(return_value=True)
    reconfiguring = asyncio.create_task(
        driver.reconfigure_devices(["a"], commit=commit, restart=True)
    )
    await entered.wait()
    shutting_down = asyncio.create_task(driver.shutdown())
    await asyncio.sleep(0)
    release.set()
    with pytest.raises(DeviceReconfigurationError):
        await reconfiguring
    await asyncio.wait_for(shutting_down, 2)
    commit.assert_not_called()
    assert not device.is_connected


async def test_standby_can_cancel_reconnection_without_deadlocking_lifecycle(driver):
    entered = asyncio.Event()
    device = driver.get_device("a")

    async def connect():
        entered.set()
        await asyncio.Future()

    device.connect = connect
    changing = asyncio.create_task(driver.reconfigure_devices(["a"], restart=True))
    await entered.wait()
    await asyncio.wait_for(driver.on_r2_enter_standby(), 2)
    result = await asyncio.wait_for(changing, 2)
    assert result.applied == ("a",) and result.deferred == ("a",)


async def test_missing_runtime_instance_is_deferred_and_unknown_config_rejected(driver):
    driver.remove_device("b")
    result = await driver.reconfigure_devices(["b"], restart=True)
    assert result.deferred == ("b",) and driver.get_device("b") is None
    with pytest.raises(DeviceReconfigurationError):
        await driver.reconfigure_devices(["unknown"], restart=True)
    await driver.shutdown()
    with pytest.raises(DeviceReconfigurationError):
        await driver.reconfigure_devices(["a"], restart=True)


async def test_async_commit_is_rejected_without_stopping_devices(driver):
    prepare = AsyncMock()
    driver.get_device("a").prepare_for_reconfiguration = prepare
    with pytest.raises(TypeError, match="synchronous"):
        await driver.reconfigure_devices(["a"], commit=AsyncMock(), restart=True)
    prepare.assert_not_awaited()


async def test_removal_clears_failed_apply_block(driver):
    device = driver.get_device("a")
    device.apply_configuration = AsyncMock(side_effect=ValueError())
    await driver.reconfigure_devices(["a"], restart=True)
    assert "a" in driver._reconfiguring_devices
    driver.remove_device("a")
    replacement = driver._add_device_instance(driver.config_manager.get("a"))
    assert await driver._connect_device(replacement)


async def test_removal_during_apply_does_not_block_a_new_device(driver):
    device = driver.get_device("a")

    async def apply(config):
        driver.remove_device("a")

    device.apply_configuration = apply
    result = await driver.reconfigure_devices(["a"], restart=True)
    assert result.deferred == ("a",) and not result.failed
    assert not driver._reconfiguring_devices


async def test_hybrid_prepare_stops_polling_despite_standby_policy(mock_device_config):
    from tests.test_device import ConcreteWebSocketPollingDevice

    hybrid = ConcreteWebSocketPollingDevice(mock_device_config).instance
    try:
        await hybrid.connect()
        poller = hybrid._poll_task
        assert poller is not None
        await hybrid.prepare_for_reconfiguration()
        assert poller.done()
        assert hybrid._poll_task is None and hybrid._ws_task is None
    finally:
        await hybrid.shutdown()


@pytest.mark.parametrize("buffered", [True, False])
async def test_commands_cannot_use_a_client_blocked_by_reconfiguration(
    driver, buffered
):
    if not buffered:
        await driver._command_dispatcher.shutdown()
        driver._command_dispatcher = None
    entity = MediaPlayerEntity("media_player.a", "A", [], {})
    driver._reconfiguring_devices.add("a")
    handler = AsyncMock(return_value=StatusCodes.OK)
    result = await driver.dispatch_command(
        entity, "on", None, websocket=None, call_next=handler
    )
    assert result == StatusCodes.SERVICE_UNAVAILABLE
    handler.assert_not_awaited()


class AuthorizationSetup(BaseSetupFlow):
    async def query_device(self, input_values):
        raise NotImplementedError

    def get_manual_entry_form(self):
        raise NotImplementedError


@pytest.mark.parametrize("restart", [False, True])
async def test_apply_oauth_configuration_commits_selected_scope(driver, restart):
    flow = AuthorizationSetup(driver.config_manager, driver=driver)
    device = driver.get_device("a")
    prepare = device.prepare_for_reconfiguration = AsyncMock()
    selected = replace(driver.config_manager.snapshot()[0], name="New authorization")
    result = await flow.apply_oauth_configuration([selected], restart=restart)
    assert result.committed and result.applied == ("a",) and not result.failed
    assert device.device_config.name == "New authorization"
    assert driver.config_manager.get("b").name == "Old b"
    assert prepare.await_count == int(restart)


async def test_apply_oauth_configuration_preserves_old_values_on_save_failure(driver):
    flow = AuthorizationSetup(driver.config_manager, driver=driver)
    old = driver.config_manager.snapshot()
    driver.config_manager._store_snapshot = Mock(return_value=False)
    with pytest.raises(DeviceReconfigurationError):
        await flow.apply_oauth_configuration(updates(driver))
    assert driver.config_manager.snapshot() == old
    assert driver.get_device("a").device_config.name == "Old a"


async def test_apply_oauth_configuration_reports_post_commit_failure_separately(driver):
    flow = AuthorizationSetup(driver.config_manager, driver=driver)
    device = driver.get_device("a")
    await device.connect()
    device.connect = AsyncMock(return_value=False)
    result = await flow.apply_oauth_configuration(updates(driver), restart=True)
    assert result.committed and result.failed == ("a",)
    assert driver.config_manager.get("a").name == "New a"
    assert driver.config_manager.get("b").name == "New b"


async def test_apply_oauth_configuration_requires_existing_nonempty_scope(driver):
    flow = AuthorizationSetup(driver.config_manager, driver=driver)
    with pytest.raises(ValueError):
        await flow.apply_oauth_configuration([])
    with pytest.raises(DeviceReconfigurationError):
        await flow.apply_oauth_configuration(
            [replace(driver.config_manager.snapshot()[0], identifier="unknown")]
        )
    assert driver.config_manager.get("a").name == "Old a"
