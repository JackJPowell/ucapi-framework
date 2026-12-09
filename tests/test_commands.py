"""Observable command ordering, admission, cancellation and handler behavior."""

import asyncio
from unittest.mock import AsyncMock

import pytest
from ucapi import StatusCodes

from ucapi_framework import CommandBufferPolicy, CommandContext, CommandDispatcher
from tests.test_driver import DeviceConfigForTests, DeviceForTests


def device(identifier="dev1"):
    return DeviceForTests(DeviceConfigForTests(identifier, identifier, "localhost"))


def context(target, command="on", params=None, websocket=None, timeout=5):
    now = asyncio.get_running_loop().time()
    return CommandContext(
        f"media_player.{target.identifier}",
        command,
        params,
        websocket,
        target,
        now,
        now + timeout,
    )


async def test_fifo_covers_waiting_and_execution_across_entities():
    ready, sending, finish = asyncio.Event(), asyncio.Event(), asyncio.Event()
    order = []

    async def prepare(_):
        await ready.wait()
        return True

    async def handler(command):
        order.append(command.cmd_id)
        if command.cmd_id == "first":
            sending.set()
            await finish.wait()
        return StatusCodes.OK

    dispatcher = CommandDispatcher(CommandBufferPolicy(), prepare)
    target = device()
    first = asyncio.create_task(dispatcher.dispatch(context(target, "first"), handler))
    await asyncio.sleep(0)
    second = asyncio.create_task(
        dispatcher.dispatch(context(target, "second"), handler)
    )
    ready.set()
    await sending.wait()
    assert order == ["first"]
    finish.set()
    assert await asyncio.gather(first, second) == [StatusCodes.OK, StatusCodes.OK]
    assert order == ["first", "second"]
    assert not dispatcher._queues


async def test_devices_execute_independently():
    started, finish = asyncio.Event(), asyncio.Event()

    async def slow(_):
        started.set()
        await finish.wait()
        return StatusCodes.OK

    dispatcher = CommandDispatcher(CommandBufferPolicy(), AsyncMock(return_value=True))
    first = asyncio.create_task(dispatcher.dispatch(context(device()), slow))
    await started.wait()
    try:
        fast = AsyncMock(return_value=StatusCodes.CONFLICT)
        assert (
            await dispatcher.dispatch(context(device("dev2")), fast)
            == StatusCodes.CONFLICT
        )
        assert not first.done()
    finally:
        finish.set()
        await first


async def test_capacity_is_bounded_and_reclaimed_after_cancellation():
    entered, ready = asyncio.Event(), asyncio.Event()

    async def prepare(_):
        entered.set()
        await ready.wait()
        return True

    dispatcher = CommandDispatcher(CommandBufferPolicy(max_pending=1), prepare)
    target = device()
    handler = AsyncMock(return_value=StatusCodes.OK)
    first = asyncio.create_task(dispatcher.dispatch(context(target), handler))
    await entered.wait()
    assert (
        await dispatcher.dispatch(context(target), handler)
        == StatusCodes.SERVICE_UNAVAILABLE
    )
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    ready.set()
    # Let cancellation release the active admission slot.
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert await dispatcher.dispatch(context(target), handler) == StatusCodes.OK
    handler.assert_awaited_once()


async def test_expiry_during_readiness_never_invokes_handler():
    async def prepare(_):
        await asyncio.Future()

    dispatcher = CommandDispatcher(CommandBufferPolicy(), prepare)
    handler = AsyncMock(return_value=StatusCodes.OK)
    result = await asyncio.wait_for(
        dispatcher.dispatch(context(device(), timeout=0.01), handler), 1
    )
    assert result == StatusCodes.TIMEOUT
    handler.assert_not_awaited()


async def test_queued_expiry_does_not_wait_for_running_handler():
    started, finish = asyncio.Event(), asyncio.Event()
    dispatcher = CommandDispatcher(CommandBufferPolicy(), AsyncMock(return_value=True))
    target = device()

    async def running(_):
        started.set()
        await finish.wait()
        return StatusCodes.OK

    first = asyncio.create_task(dispatcher.dispatch(context(target), running))
    await started.wait()
    expired = AsyncMock(return_value=StatusCodes.OK)
    try:
        assert (
            await asyncio.wait_for(
                dispatcher.dispatch(context(target, timeout=0.01), expired), 1
            )
            == StatusCodes.TIMEOUT
        )
        assert not first.done()
        expired.assert_not_awaited()
    finally:
        finish.set()
        await first


async def test_started_handler_preserves_result_after_wait_deadline():
    started, finish = asyncio.Event(), asyncio.Event()

    async def handler(_):
        started.set()
        await finish.wait()
        return StatusCodes.CONFLICT

    dispatcher = CommandDispatcher(CommandBufferPolicy(), AsyncMock(return_value=True))
    command = context(device(), timeout=0.01)
    result = asyncio.create_task(dispatcher.dispatch(command, handler))
    await started.wait()
    passed = asyncio.Event()
    asyncio.get_running_loop().call_at(command.deadline + 0.01, passed.set)
    await passed.wait()
    assert not result.done()
    dispatcher.cancel_pending()
    finish.set()
    assert await result == StatusCodes.CONFLICT


async def test_expired_at_admission_does_not_prepare_or_execute():
    prepare, handler = AsyncMock(), AsyncMock()
    dispatcher = CommandDispatcher(CommandBufferPolicy(), prepare)
    assert (
        await dispatcher.dispatch(context(device(), timeout=-1), handler)
        == StatusCodes.TIMEOUT
    )
    prepare.assert_not_awaited()
    handler.assert_not_awaited()


@pytest.mark.parametrize("cancel", ["all", "device", "entity", "client"])
async def test_invalidation_withdraws_waiting_commands(cancel):
    entered = asyncio.Event()

    async def prepare(_):
        entered.set()
        await asyncio.Future()

    dispatcher = CommandDispatcher(CommandBufferPolicy(), prepare)
    target, client = device(), object()
    handler = AsyncMock()
    request = asyncio.create_task(
        dispatcher.dispatch(context(target, websocket=client), handler)
    )
    await entered.wait()
    if cancel == "all":
        dispatcher.cancel_pending()
    elif cancel == "device":
        dispatcher.cancel_device(target)
    elif cancel == "entity":
        dispatcher.cancel_entity("media_player.dev1")
    else:
        dispatcher.cancel_client(client)
    assert await asyncio.wait_for(request, 1) == StatusCodes.SERVICE_UNAVAILABLE
    handler.assert_not_awaited()


async def test_parameters_are_snapshotted_and_client_identity_is_preserved():
    entered, ready = asyncio.Event(), asyncio.Event()

    async def prepare(_):
        entered.set()
        await ready.wait()
        return True

    dispatcher = CommandDispatcher(CommandBufferPolicy(), prepare)
    params, client = {"nested": {"value": 10}}, object()

    async def handler(command):
        assert command.params == {"nested": {"value": 10}}
        assert command.websocket is client
        return StatusCodes.OK

    result = asyncio.create_task(
        dispatcher.dispatch(context(device(), params=params, websocket=client), handler)
    )
    await entered.wait()
    params["nested"]["value"] = 99
    ready.set()
    assert await result == StatusCodes.OK


async def test_handler_failure_is_not_retried_and_does_not_block_next_command():
    dispatcher = CommandDispatcher(CommandBufferPolicy(), AsyncMock(return_value=True))
    target = device()
    failed = AsyncMock(side_effect=ConnectionError("delivery uncertain"))
    with pytest.raises(ConnectionError, match="delivery uncertain"):
        await dispatcher.dispatch(context(target), failed)
    failed.assert_awaited_once()
    succeeding = AsyncMock(return_value=StatusCodes.OK)
    assert await dispatcher.dispatch(context(target), succeeding) == StatusCodes.OK


async def test_same_device_nested_dispatch_does_not_deadlock_or_double_prepare():
    prepare = AsyncMock(return_value=True)
    dispatcher = CommandDispatcher(CommandBufferPolicy(max_pending=1), prepare)
    target = device()
    inner = AsyncMock(return_value=StatusCodes.OK)

    async def outer(_):
        return await dispatcher.dispatch(context(target, "inner"), inner)

    assert (
        await asyncio.wait_for(dispatcher.dispatch(context(target), outer), 1)
        == StatusCodes.OK
    )
    prepare.assert_awaited_once()
    inner.assert_awaited_once()


async def test_background_task_does_not_inherit_dispatch_bypass():
    dispatcher = CommandDispatcher(
        CommandBufferPolicy(max_pending=1), AsyncMock(return_value=True)
    )
    target = device()
    inner = AsyncMock(return_value=StatusCodes.OK)

    async def outer(_):
        child = asyncio.create_task(dispatcher.dispatch(context(target), inner))
        assert await child == StatusCodes.SERVICE_UNAVAILABLE
        return StatusCodes.OK

    assert await dispatcher.dispatch(context(target), outer) == StatusCodes.OK
    inner.assert_not_awaited()


async def test_cancelled_request_does_not_cancel_executing_send():
    started, finish = asyncio.Event(), asyncio.Event()
    completed = asyncio.Event()

    async def handler(_):
        started.set()
        await finish.wait()
        completed.set()
        return StatusCodes.OK

    dispatcher = CommandDispatcher(CommandBufferPolicy(), AsyncMock(return_value=True))
    result = asyncio.create_task(dispatcher.dispatch(context(device()), handler))
    await started.wait()
    result.cancel()
    with pytest.raises(asyncio.CancelledError):
        await result
    assert not completed.is_set()
    finish.set()
    await asyncio.wait_for(completed.wait(), 1)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_pending": 0},
        {"max_pending": True},
        {"max_pending": 1.5},
        {"wait_timeout": 0},
        {"wait_timeout": -1},
        {"wait_timeout": float("nan")},
        {"wait_timeout": float("inf")},
        {"wait_timeout": True},
        {"connect_on_command": 1},
    ],
)
def test_policy_rejects_invalid_limits(kwargs):
    with pytest.raises(ValueError):
        CommandBufferPolicy(**kwargs)


async def test_policy_caps_deadline_supplied_by_an_adapter():
    async def prepare(_):
        await asyncio.Future()

    dispatcher = CommandDispatcher(CommandBufferPolicy(wait_timeout=0.01), prepare)
    handler = AsyncMock(return_value=StatusCodes.OK)
    assert (
        await asyncio.wait_for(
            dispatcher.dispatch(context(device(), timeout=60), handler), 1
        )
        == StatusCodes.TIMEOUT
    )
    handler.assert_not_awaited()


async def test_cancelling_one_client_preserves_other_clients_pending_command():
    entered, ready = asyncio.Event(), asyncio.Event()

    async def prepare(_):
        entered.set()
        await ready.wait()
        return True

    dispatcher = CommandDispatcher(CommandBufferPolicy(), prepare)
    target, first_client, second_client = device(), object(), object()
    first_handler, second_handler = AsyncMock(), AsyncMock(return_value=StatusCodes.OK)
    first = asyncio.create_task(
        dispatcher.dispatch(context(target, websocket=first_client), first_handler)
    )
    await entered.wait()
    second = asyncio.create_task(
        dispatcher.dispatch(context(target, websocket=second_client), second_handler)
    )
    await asyncio.sleep(0)
    dispatcher.cancel_client(first_client)
    assert await first == StatusCodes.SERVICE_UNAVAILABLE
    ready.set()
    assert await second == StatusCodes.OK
    first_handler.assert_not_awaited()
    second_handler.assert_awaited_once()


async def test_command_context_and_logs_do_not_expose_parameters(caplog):
    import logging

    command = context(device(), params={"token": "command-secret"})
    assert "command-secret" not in repr(command)
    dispatcher = CommandDispatcher(CommandBufferPolicy(), AsyncMock(return_value=True))
    with caplog.at_level(logging.DEBUG, logger="ucapi_framework.commands"):
        await dispatcher.dispatch(command, AsyncMock(return_value=StatusCodes.OK))
    assert "command-secret" not in caplog.text


async def test_cancelled_active_handler_does_not_strand_following_commands():
    dispatcher = CommandDispatcher(CommandBufferPolicy(), AsyncMock(return_value=True))
    target = device()
    cancelled = AsyncMock(side_effect=asyncio.CancelledError())
    assert (
        await dispatcher.dispatch(context(target), cancelled)
        == StatusCodes.SERVICE_UNAVAILABLE
    )
    assert (
        await dispatcher.dispatch(
            context(target), AsyncMock(return_value=StatusCodes.OK)
        )
        == StatusCodes.OK
    )


@pytest.mark.parametrize("timestamp", [float("nan"), float("inf")])
async def test_context_rejects_invalid_timestamps(timestamp):
    with pytest.raises(ValueError, match="timestamps"):
        CommandContext("media_player.dev1", "on", None, None, device(), 0, timestamp)
