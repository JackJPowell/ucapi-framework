"""Optional command admission and ordering, independent of entity interception."""

from __future__ import annotations

import asyncio
import logging
import math
from collections import deque
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Protocol, cast

from ucapi import StatusCodes

if TYPE_CHECKING:
    from .device import BaseDeviceInterface

_LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class CommandBufferPolicy:
    """Limits for buffered commands. Execution retains the handler's own timing.

    ``max_pending`` includes the active command. ``wait_timeout`` covers queueing
    and readiness, ending when the handler starts. No command is replayed after
    its handler is invoked. Connecting on demand never overrides Remote standby.
    """

    max_pending: int = 32
    wait_timeout: float = 5.0
    connect_on_command: bool = False

    def __post_init__(self) -> None:
        if type(self.max_pending) is not int or self.max_pending < 1:
            raise ValueError("max_pending must be a positive integer")
        if (
            isinstance(self.wait_timeout, bool)
            or not math.isfinite(self.wait_timeout)
            or self.wait_timeout <= 0
        ):
            raise ValueError("wait_timeout must be finite and positive")
        if type(self.connect_on_command) is not bool:
            raise ValueError("connect_on_command must be a boolean")


@dataclass(frozen=True)
class CommandContext:
    """A command's identity, device, originating client and monotonic deadline.

    A future middleware adapter can create the same context and call dispatch().
    Parameters are copied at admission; client and device identities are retained.
    """

    entity_id: str
    cmd_id: str
    params: dict[str, Any] | None = field(repr=False)
    websocket: Any = field(repr=False)
    device: BaseDeviceInterface | None = field(repr=False)
    received_at: float
    deadline: float

    def __post_init__(self) -> None:
        if not math.isfinite(self.received_at) or not math.isfinite(self.deadline):
            raise ValueError("command timestamps must be finite monotonic times")


CommandHandler = Callable[[CommandContext], Awaitable[StatusCodes]]
CommandPreparation = Callable[[CommandContext], Awaitable[bool]]


@dataclass(eq=False)
class _Pending:
    context: CommandContext
    invoke: CommandHandler
    result: asyncio.Future[StatusCodes]
    timer: asyncio.TimerHandle | None = None
    preparation: asyncio.Task[bool] | None = None
    started: bool = False


@dataclass(eq=False)
class _DeviceQueue:
    device: BaseDeviceInterface
    waiting: deque[_Pending] = field(default_factory=deque)
    active: _Pending | None = None
    worker: asyncio.Task[None] | None = None


# Task identity prevents tasks spawned by a handler inheriting permission to
# bypass admission. The stack also supports direct nested entity delegation.
_dispatch_stack: ContextVar[tuple[tuple[object, object, object], ...]] = ContextVar(
    "ucapi_framework_command_dispatch", default=()
)


class CommandDispatcher:
    """Bounded per-device FIFO with cancellable admission and single dispatch.

    ``prepare`` resolves readiness without interpreting device-specific commands.
    Its cancellation must not cancel shared connection work. Pending invalidation
    never interrupts an executing handler or retries a possibly delivered command.
    """

    def __init__(
        self, policy: CommandBufferPolicy, prepare: CommandPreparation
    ) -> None:
        self.policy = policy
        self._prepare = prepare
        self._queues: dict[int, _DeviceQueue] = {}
        self._closed = False

    async def dispatch(
        self, context: CommandContext, invoke: CommandHandler
    ) -> StatusCodes:
        if self._closed:
            return StatusCodes.SERVICE_UNAVAILABLE
        target = context.device
        if target is None:
            return await invoke(context)
        task = asyncio.current_task()
        if any(
            owner is self and device is context.device and executing is task
            for owner, device, executing in _dispatch_stack.get()
        ):
            # An existing handler may delegate to another entity on this device.
            # A later ucapi middleware adapter can use this same path safely.
            return await invoke(context)

        loop = asyncio.get_running_loop()
        context = replace(
            context,
            deadline=min(
                context.deadline,
                context.received_at + self.policy.wait_timeout,
                loop.time() + self.policy.wait_timeout,
            ),
        )
        if loop.time() >= context.deadline:
            return StatusCodes.TIMEOUT
        key = id(target)
        queue = self._queues.get(key)
        if (
            queue is not None
            and len(queue.waiting) + (queue.active is not None)
            >= self.policy.max_pending
        ):
            _LOG.debug("Command queue full for %s", context.entity_id)
            return StatusCodes.SERVICE_UNAVAILABLE

        context = replace(context, params=deepcopy(context.params))
        if queue is None:
            queue = _DeviceQueue(target)
            self._queues[key] = queue
        entry = _Pending(context, invoke, loop.create_future())
        queue.waiting.append(entry)
        entry.timer = loop.call_at(
            context.deadline, self._withdraw, queue, entry, StatusCodes.TIMEOUT
        )
        if queue.worker is None:
            queue.worker = asyncio.create_task(self._run(key, queue))
        _LOG.debug("Buffered command %s for %s", context.cmd_id, context.entity_id)
        try:
            # The request owns its result, not the device worker or shared startup.
            return await asyncio.shield(entry.result)
        except asyncio.CancelledError:
            self._withdraw(queue, entry, StatusCodes.SERVICE_UNAVAILABLE)
            # An executing send may finish after its requester leaves. Its result
            # will be consumed by the worker without retaining a cancelled caller.
            entry.result.cancel()
            raise

    async def shutdown(self) -> None:
        """Close admission and cancel and await workers, including active sends.

        Unlike standby invalidation, process shutdown cancels executing handlers.
        Handlers must cooperate with asyncio cancellation. No command is replayed.
        """
        self._closed = True
        self.cancel_pending()
        workers = [
            queue.worker for queue in self._queues.values() if queue.worker is not None
        ]
        for worker in workers:
            worker.cancel()
        if workers:
            await asyncio.gather(*workers, return_exceptions=True)
        # A worker cancelled before its first step never enters _run's finally.
        self._queues.clear()

    def cancel_pending(self) -> None:
        """Invalidate all waiting commands, leaving executing handlers alone."""
        self._cancel_matching(lambda _: True)

    def cancel_device(self, device: BaseDeviceInterface) -> None:
        """Invalidate pending work belonging to this device instance."""
        self._cancel_matching(lambda context: context.device is device)

    def cancel_entity(self, entity_id: str) -> None:
        """Invalidate pending work for a removed or replaced entity definition."""
        self._cancel_matching(lambda context: context.entity_id == entity_id)

    def cancel_client(self, websocket: Any) -> None:
        """Withdraw pending work from a disconnected originating client."""
        self._cancel_matching(lambda context: context.websocket is websocket)

    def _cancel_matching(self, matches: Callable[[CommandContext], bool]) -> None:
        for queue in list(self._queues.values()):
            entries = list(queue.waiting)
            if queue.active is not None:
                entries.append(queue.active)
            for entry in entries:
                if matches(entry.context):
                    self._withdraw(queue, entry, StatusCodes.SERVICE_UNAVAILABLE)

    def _withdraw(
        self, queue: _DeviceQueue, entry: _Pending, status: StatusCodes
    ) -> None:
        if entry.started or entry.result.done():
            return
        if entry.timer is not None:
            entry.timer.cancel()
        if entry.preparation is not None:
            entry.preparation.cancel()
        if entry in queue.waiting:
            queue.waiting.remove(entry)
        entry.result.set_result(status)
        _LOG.debug(
            "Buffered command %s for %s withdrawn (%s)",
            entry.context.cmd_id,
            entry.context.entity_id,
            status.name,
        )

    async def _prepare_entry(self, entry: _Pending) -> bool:
        return await self._prepare(entry.context)

    async def _run(self, key: int, queue: _DeviceQueue) -> None:
        try:
            while queue.waiting:
                entry = queue.waiting.popleft()
                queue.active = entry
                try:
                    if entry.result.done():
                        continue
                    entry.preparation = asyncio.create_task(self._prepare_entry(entry))
                    ready = await entry.preparation
                    if entry.result.done():
                        continue
                    if not ready:
                        entry.result.set_result(StatusCodes.SERVICE_UNAVAILABLE)
                        continue
                    if asyncio.get_running_loop().time() >= entry.context.deadline:
                        entry.result.set_result(StatusCodes.TIMEOUT)
                        continue
                    entry.started = True
                    if entry.timer is not None:
                        entry.timer.cancel()
                    token = _dispatch_stack.set(
                        (
                            *_dispatch_stack.get(),
                            (self, queue.device, asyncio.current_task()),
                        )
                    )
                    try:
                        _LOG.debug(
                            "Executing command %s for %s",
                            entry.context.cmd_id,
                            entry.context.entity_id,
                        )
                        result = await entry.invoke(entry.context)
                    finally:
                        _dispatch_stack.reset(token)
                    if not entry.result.done():
                        entry.result.set_result(result)
                except asyncio.CancelledError:
                    if not entry.result.done():
                        entry.result.set_result(StatusCodes.SERVICE_UNAVAILABLE)
                    current = asyncio.current_task()
                    if current is not None and current.cancelling():
                        raise
                except Exception as error:
                    if not entry.result.done():
                        entry.result.set_exception(error)
                    else:
                        _LOG.error(
                            "Command handler failed after its requester left: %s",
                            entry.context.entity_id,
                            exc_info=error,
                        )
                finally:
                    if entry.timer is not None:
                        entry.timer.cancel()
                    queue.active = None
        finally:
            queue.worker = None
            if self._queues.get(key) is queue:
                self._queues.pop(key)
            for entry in list(queue.waiting):
                self._withdraw(queue, entry, StatusCodes.SERVICE_UNAVAILABLE)


class _CommandTarget(Protocol):
    async def command(
        self, cmd_id: str, params: dict[str, Any] | None = None, *, websocket: Any
    ) -> StatusCodes: ...


class CommandDispatchMixin:
    """Thin public entity.command() interception before ucapi's handler dispatch.

    Put this mixin before the ucapi entity class in the MRO. The driver binds it
    during registration only when buffering is enabled. Voice sessions and plain
    ucapi entities retain their existing dispatch paths.
    """

    _command_driver: Any = None

    async def command(
        self, cmd_id: str, params: dict[str, Any] | None = None, *, websocket: Any
    ) -> StatusCodes:
        next_command = cast(_CommandTarget, super()).command
        driver = getattr(self, "_command_driver", None)
        if driver is None:
            return await next_command(cmd_id, params, websocket=websocket)

        async def invoke(context: CommandContext) -> StatusCodes:
            return await next_command(
                context.cmd_id, context.params, websocket=context.websocket
            )

        return await driver.dispatch_command(
            self, cmd_id, params, websocket=websocket, call_next=invoke
        )
