"""Framework entity interception exercised with real ucapi entities and API."""

import asyncio
import inspect
from unittest.mock import AsyncMock

import pytest
from ucapi import StatusCodes, media_player

from ucapi_framework import (
    BaseIntegrationDriver,
    ButtonEntity,
    ClimateEntity,
    CommandBufferPolicy,
    CoverEntity,
    IREmitterEntity,
    LightEntity,
    MediaPlayerEntity,
    NumberEntity,
    RemoteEntity,
    SelectEntity,
    SwitchEntity,
)
from tests.test_device import ConcreteWebSocketDevice
from tests.test_driver import DeviceConfigForTests, DeviceForTests


@pytest.fixture
async def rig(request):
    policy = getattr(request, "param", True)
    driver = BaseIntegrationDriver(
        DeviceForTests, [], loop=asyncio.get_running_loop(), command_buffering=policy
    )
    driver.api.set_device_state = AsyncMock()
    driver.refresh_entity_state = AsyncMock()
    config = DeviceConfigForTests("dev1", "Device", "localhost")
    target = driver._add_device_instance(config)
    yield driver, target, config
    await driver.on_r2_enter_standby()
    await target.events.wait_for_complete()
    await driver.api.available_entities._events.wait_for_complete()
    await driver.api.configured_entities._events.wait_for_complete()


def player(driver, handler, identifier="media_player.dev1"):
    entity = MediaPlayerEntity(identifier, "Player", [], {}, cmd_handler=handler)
    driver.add_entity(entity)
    driver.api.configured_entities.add(entity)
    return entity


async def test_buffered_entity_preserves_handler_result_parameters_and_websocket(rig):
    driver, target, _ = rig
    await target.connect()
    client = object()

    async def handler(entity, cmd_id, params, *, websocket):
        assert entity.id == "media_player.dev1"
        assert cmd_id == "volume"
        assert params == {"volume": 25}
        assert websocket is client
        return StatusCodes.CONFLICT

    entity = player(driver, handler)
    assert (
        await entity.command("volume", {"volume": 25}, websocket=client)
        == StatusCodes.CONFLICT
    )


@pytest.mark.parametrize("rig", [False], indirect=True)
async def test_disabled_buffering_calls_handler_without_connection(rig):
    driver, target, _ = rig
    handler = AsyncMock(return_value=StatusCodes.OK)
    entity = player(driver, handler)
    assert not target.is_connected
    assert await entity.command("on", websocket=None) == StatusCodes.OK
    handler.assert_awaited_once()


async def test_legacy_three_argument_handler_is_supported(rig):
    driver, target, _ = rig
    await target.connect()

    async def handler(entity, cmd_id, params):
        return StatusCodes.BAD_REQUEST

    assert (
        await player(driver, handler).command("on", websocket=object())
        == StatusCodes.BAD_REQUEST
    )


async def test_unconnected_device_is_not_started_by_default(rig):
    driver, target, _ = rig
    handler = AsyncMock(return_value=StatusCodes.OK)
    entity = player(driver, handler)
    assert await entity.command("on", websocket=None) == StatusCodes.SERVICE_UNAVAILABLE
    assert not target.is_connected
    handler.assert_not_awaited()


@pytest.mark.parametrize(
    "rig", [CommandBufferPolicy(connect_on_command=True)], indirect=True
)
async def test_connect_on_command_is_explicit_and_standby_still_prevents_it(rig):
    driver, target, _ = rig
    handler = AsyncMock(return_value=StatusCodes.OK)
    entity = player(driver, handler)
    assert await entity.command("on", websocket=None) == StatusCodes.OK
    assert target.is_connected
    await driver.on_r2_enter_standby()
    assert await entity.command("on", websocket=None) == StatusCodes.SERVICE_UNAVAILABLE
    assert not target.is_connected
    handler.assert_awaited_once()


async def test_command_waits_for_entire_connect_override(rig):
    driver, target, _ = rig
    entered, initialized = asyncio.Event(), asyncio.Event()
    original = target.connect

    async def connect():
        await original()
        entered.set()
        await initialized.wait()
        return True

    target.connect = connect
    handler = AsyncMock(return_value=StatusCodes.OK)
    entity = player(driver, handler)
    startup = asyncio.create_task(driver._connect_device(target))
    await entered.wait()
    assert target.is_connected
    command = asyncio.create_task(entity.command("on", websocket=None))
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    handler.assert_not_awaited()
    initialized.set()
    assert await startup is True
    assert await command == StatusCodes.OK
    handler.assert_awaited_once()


@pytest.mark.parametrize("rig", [CommandBufferPolicy(wait_timeout=0.01)], indirect=True)
async def test_command_expiry_does_not_cancel_shared_startup(rig):
    driver, target, _ = rig
    entered, release = asyncio.Event(), asyncio.Event()
    connect = target.connect

    async def slow_connect():
        entered.set()
        await release.wait()
        return await connect()

    target.connect = slow_connect
    handler = AsyncMock(return_value=StatusCodes.OK)
    entity = player(driver, handler)
    startup = asyncio.create_task(driver._connect_device(target))
    await entered.wait()
    assert (
        await asyncio.wait_for(entity.command("on", websocket=None), 1)
        == StatusCodes.TIMEOUT
    )
    assert not startup.done()
    release.set()
    assert await startup is True
    handler.assert_not_awaited()
    assert await entity.command("on", websocket=None) == StatusCodes.OK


@pytest.mark.parametrize(
    "withdraw",
    ["standby", "disconnect", "entity", "device", "clear", "replace", "client"],
)
async def test_lifecycle_withdraws_waiting_command_without_late_delivery(rig, withdraw):
    driver, target, _ = rig
    entered, release = asyncio.Event(), asyncio.Event()
    connect = target.connect

    async def slow_connect():
        entered.set()
        await release.wait()
        return await connect()

    target.connect = slow_connect
    handler = AsyncMock(return_value=StatusCodes.OK)
    entity = player(driver, handler)
    startup = asyncio.create_task(driver._connect_device(target))
    await entered.wait()
    client = object()
    command = asyncio.create_task(entity.command("on", websocket=client))
    # Admission occurs synchronously before command() yields to its worker.
    await asyncio.sleep(0)
    if withdraw == "standby":
        await driver.on_r2_enter_standby()
    elif withdraw == "disconnect":
        await driver.on_r2_disconnect_cmd()
    elif withdraw == "entity":
        driver.remove_entity(entity.id)
    elif withdraw == "device":
        driver.remove_device(target.identifier)
    elif withdraw == "clear":
        driver.clear_devices()
    elif withdraw == "replace":
        player(driver, AsyncMock(return_value=StatusCodes.OK))
    else:
        driver._on_subscription_client_disconnected(client)
    assert await asyncio.wait_for(command, 1) == StatusCodes.SERVICE_UNAVAILABLE
    release.set()
    await asyncio.gather(startup, return_exceptions=True)
    handler.assert_not_awaited()


async def test_fifo_is_shared_by_entities_on_same_device(rig):
    driver, target, _ = rig
    await target.connect()
    entered, release = asyncio.Event(), asyncio.Event()
    order = []

    async def handler(entity, cmd_id, params):
        order.append(entity.id)
        if entity.id.startswith("media_player"):
            entered.set()
            await release.wait()
        return StatusCodes.OK

    first_entity = player(driver, handler)
    second_entity = RemoteEntity("remote.dev1", "Remote", [], {}, cmd_handler=handler)
    driver.add_entity(second_entity)
    first = asyncio.create_task(first_entity.command("on", websocket=None))
    await entered.wait()
    second = asyncio.create_task(second_entity.command("send_cmd", websocket=None))
    await asyncio.sleep(0)
    assert order == ["media_player.dev1"]
    release.set()
    assert await asyncio.gather(first, second) == [StatusCodes.OK, StatusCodes.OK]
    assert order == ["media_player.dev1", "remote.dev1"]


async def test_factory_association_supports_nonstandard_entity_id(rig):
    driver, target, config = rig
    await target.connect()
    handler = AsyncMock(return_value=StatusCodes.OK)
    entity = ButtonEntity("special_button", "Special", cmd_handler=handler)
    driver.create_entities = lambda *_: [entity]
    driver.register_available_entities(config, target)
    assert driver.resolve_command_device(entity) is target
    assert await entity.command("push", websocket=None) == StatusCodes.OK


async def test_unbound_framework_entity_and_plain_ucapi_entities_pass_through(rig):
    driver, _, _ = rig
    handler = AsyncMock(return_value=StatusCodes.OK)
    unbound = ButtonEntity("integration_action", "Action", cmd_handler=handler)
    driver.add_entity(unbound)
    assert await unbound.command("push", websocket=None) == StatusCodes.OK
    raw = media_player.MediaPlayer(
        "media_player.dev1", "Raw", [], {}, cmd_handler=handler
    )
    driver.add_entity(raw)
    assert await raw.command("on", websocket=None) == StatusCodes.OK
    assert handler.await_count == 2


@pytest.mark.parametrize(
    "cls",
    [
        ButtonEntity,
        ClimateEntity,
        CoverEntity,
        IREmitterEntity,
        LightEntity,
        MediaPlayerEntity,
        NumberEntity,
        RemoteEntity,
        SelectEntity,
        SwitchEntity,
    ],
)
async def test_command_capable_framework_entities_intercept_before_ucapi(rig, cls):
    driver, target, _ = rig
    handler = AsyncMock(return_value=StatusCodes.OK)
    parent = next(c for c in cls.__mro__ if c.__module__.startswith("ucapi."))
    signature = inspect.signature(parent.__init__).parameters
    kwargs = {"cmd_handler": handler}
    if "features" in signature:
        kwargs["features"] = []
    if "attributes" in signature:
        kwargs["attributes"] = {}
    entity = cls(f"{cls.__name__.lower()}.dev1", "Entity", **kwargs)
    driver.add_entity(entity)
    # Disconnected and no startup: interception must reject before the handler.
    assert (
        await entity.command("test", websocket=None) == StatusCodes.SERVICE_UNAVAILABLE
    )
    handler.assert_not_awaited()


async def test_background_connection_worker_readiness_is_observed():
    driver = BaseIntegrationDriver(ConcreteWebSocketDevice, [], command_buffering=True)
    driver.api.set_device_state = AsyncMock()
    driver.refresh_entity_state = AsyncMock()
    target = driver._add_device_instance(
        DeviceConfigForTests("dev1", "WS", "localhost")
    )
    entered, ready, finish = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def create():
        entered.set()
        await ready.wait()
        return object()

    async def receive():
        await finish.wait()
        return None

    target.create_websocket = create
    target.receive_message = receive
    handler = AsyncMock(return_value=StatusCodes.OK)
    entity = player(driver, handler)
    try:
        assert await driver._connect_device(target) is True
        await entered.wait()
        command = asyncio.create_task(entity.command("on", websocket=None))
        await asyncio.sleep(0)
        handler.assert_not_awaited()
        ready.set()
        assert await asyncio.wait_for(command, 1) == StatusCodes.OK
    finally:
        finish.set()
        await driver.on_r2_enter_standby()
        await target.events.wait_for_complete()
        await driver.api.available_entities._events.wait_for_complete()


async def test_buffered_command_runs_through_ucapi_request_handling(rig):
    driver, target, _ = rig
    await target.connect()
    handler = AsyncMock(return_value=StatusCodes.CONFLICT)
    entity = player(driver, handler)
    client = object()
    driver.api.acknowledge_command = AsyncMock()
    await driver.api._entity_command(
        client,
        123,
        {
            "entity_id": entity.id,
            "cmd_id": "volume",
            "params": {"volume": 20},
        },
    )
    driver.api.acknowledge_command.assert_awaited_once_with(
        client, 123, StatusCodes.CONFLICT
    )
    handler.assert_awaited_once()


async def test_public_adapter_can_delegate_through_entity_without_double_buffering(rig):
    driver, target, _ = rig
    await target.connect()
    handler = AsyncMock(return_value=StatusCodes.OK)
    entity = player(driver, handler)

    async def call_next(context):
        return await entity.command(
            context.cmd_id, context.params, websocket=context.websocket
        )

    result = await asyncio.wait_for(
        driver.dispatch_command(
            entity, "on", None, websocket=None, call_next=call_next
        ),
        1,
    )
    assert result == StatusCodes.OK
    handler.assert_awaited_once()


async def test_command_policy_can_bypass_readiness_for_a_wake_action(rig):
    driver, target, _ = rig
    assert not target.is_connected
    driver.should_buffer_command = lambda entity, cmd_id, params: cmd_id != "wake"
    handler = AsyncMock(return_value=StatusCodes.OK)
    entity = player(driver, handler)
    assert await entity.command("wake", websocket=None) == StatusCodes.OK
    assert (
        await entity.command("volume_up", websocket=None)
        == StatusCodes.SERVICE_UNAVAILABLE
    )
    handler.assert_awaited_once()


async def test_failed_initial_connection_rejects_command_and_later_connection_recovers(
    rig,
):
    driver, target, _ = rig
    entered, release = asyncio.Event(), asyncio.Event()
    original = target.connect

    async def failing_connect():
        entered.set()
        await release.wait()
        return False

    target.connect = failing_connect
    handler = AsyncMock(return_value=StatusCodes.OK)
    entity = player(driver, handler)
    startup = asyncio.create_task(driver._connect_device(target))
    await entered.wait()
    command = asyncio.create_task(entity.command("on", websocket=None))
    await asyncio.sleep(0)
    release.set()
    assert await startup is False
    assert await command == StatusCodes.SERVICE_UNAVAILABLE
    handler.assert_not_awaited()
    target.connect = original
    assert await driver._connect_device(target) is True
    assert await entity.command("on", websocket=None) == StatusCodes.OK


async def test_handler_failure_is_propagated_without_replay(rig):
    driver, target, _ = rig
    await target.connect()
    handler = AsyncMock(side_effect=ConnectionError("unknown delivery"))
    entity = player(driver, handler)
    with pytest.raises(ConnectionError, match="unknown delivery"):
        await entity.command("volume_up", websocket=None)
    handler.assert_awaited_once()


async def test_standby_does_not_cancel_handler_already_executing(rig):
    driver, target, _ = rig
    await target.connect()
    started, release = asyncio.Event(), asyncio.Event()

    async def handler(entity, cmd_id, params):
        started.set()
        await release.wait()
        return StatusCodes.CONFLICT

    entity = player(driver, handler)
    command = asyncio.create_task(entity.command("on", websocket=None))
    await started.wait()
    await driver.on_r2_enter_standby()
    assert not command.done()
    release.set()
    assert await command == StatusCodes.CONFLICT
