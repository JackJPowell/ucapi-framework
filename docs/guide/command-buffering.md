# Command Buffering

Command buffering is optional and disabled by default. Enable it on the driver
to hold commands briefly during connection startup and preserve command order
across entities belonging to the same device:

```python
driver = BaseIntegrationDriver(
    device_class=MyDevice,
    entity_classes=[MyMediaPlayer, MyRemote],
    command_buffering=True,
)
```

Existing entity command handlers do not need to change. The framework entity's
`command()` method delegates to a shared dispatcher, which eventually invokes
ucapi's original command dispatch and returns the existing handler's result.

## Policy

`True` uses `CommandBufferPolicy()`:

```python
from ucapi_framework import BaseIntegrationDriver, CommandBufferPolicy

driver = BaseIntegrationDriver(
    device_class=MyDevice,
    entity_classes=[MyMediaPlayer, MyRemote],
    command_buffering=CommandBufferPolicy(
        max_pending=32,
        wait_timeout=5.0,
        connect_on_command=False,
    ),
)
```

- `max_pending` limits outstanding commands **per device**, including the active
  command. A full queue returns `StatusCodes.SERVICE_UNAVAILABLE`.
- `wait_timeout` limits time spent waiting for earlier commands and startup.
  Expired commands return `StatusCodes.TIMEOUT` and never invoke their handler.
  This is **not** a total execution timeout. Choose a wait budget that leaves
  sufficient time for the handler within the Remote's response timeout.
- `connect_on_command=False` waits for startup already in progress; an idle,
  disconnected device returns `SERVICE_UNAVAILABLE`. With `True`, a command can
  initiate the driver's normal connection path. This never resumes intentional
  standby or disconnect suspension. Command validation remains in the existing
  handler, so an invalid command can initiate startup when this option is enabled.

Commands on one device execute in admission order, even when they come from
different entities or clients. Different devices execute independently. Parameters
are copied at admission; the originating websocket is passed through unchanged.
No commands are coalesced, persisted to disk, or replayed after process restart.

## Connection readiness

The dispatcher waits for the driver's **complete** `device.connect()` call,
including initialization in a subclass after `super().connect()`. For background
connection classes, it also observes connection events before dispatching.
Command expiry or cancellation does not cancel shared startup.

Readiness follows the selected device class's `is_connected` and lifecycle events.
For a polling device this normally means its poller is running; it does not prove
that every network operation will succeed. Implementations that deliberately keep
polling while equipment is powered off retain their existing handler behavior.
Custom lifecycle overrides must retain the appropriate base coordination and
event-handler setup. The framework cannot infer completion of arbitrary startup
work launched outside its connection lifecycle.

## Cancellation and execution

Standby, explicit disconnect, entity removal or definition replacement, device
removal, clearing devices, and originating-client disconnection withdraw commands
whose handlers have not started. They return `SERVICE_UNAVAILABLE` and are not
sent after a later wake. New buffered commands during suspension are also rejected.

An executing handler is not interrupted by queue expiry, a cancelled requester,
or pending-command invalidation. Its existing transport timing and lifecycle
behavior continue to apply, and later commands retain their order until it ends.
Terminal `driver.shutdown()` is different: it closes command admission and cancels
and awaits buffered workers, including executing handlers. Those handlers must
cooperate with asyncio cancellation; shutdown does not retry or replay them.
The dispatcher does not retry handlers after exceptions or attempt to guess
whether an operation reached the device. Handler status codes and exceptions are
preserved. An unbounded handler can therefore block its device's queue; network
operations should already have appropriate transport timeouts.

## Coverage and custom commands

Interception is included in the framework's `MediaPlayerEntity`, `RemoteEntity`,
`LightEntity`, `SwitchEntity`, `CoverEntity`, `ClimateEntity`, `ButtonEntity`,
`SelectEntity`, `NumberEntity`, and `IREmitterEntity` classes.

Plain ucapi entities, voice assistant sessions, sensors, and web views retain their
existing dispatch paths. A subclass that overrides `command()` must delegate to
`super().command()` to participate. Legacy entities can explicitly put the exported
`CommandDispatchMixin` before their ucapi class in the inheritance list.

Entities created through the driver's entity factory retain their device
association, including entities with nonstandard identifiers. Dynamically added
entities use `driver.device_from_entity_id()` to resolve their device. Override
`resolve_command_device(entity)` for a different mapping. Entities without a
resolvable device, such as integration-wide actions, pass through immediately.
Register entities through the driver to install interception and lifecycle cleanup.

For an action that must run before connectivity exists, or an action that must not
wait behind other commands, override the public policy hook:

```python
class MyDriver(BaseIntegrationDriver):
    def should_buffer_command(self, entity, cmd_id, params):
        if cmd_id == "my_wake_action":
            return False
        return super().should_buffer_command(entity, cmd_id, params)
```

Bypassed commands execute immediately and can overtake buffered commands.

## Future middleware integration

`CommandDispatcher`, `CommandContext`, and `BaseIntegrationDriver.dispatch_command()`
are independent of the entity interception mixin. A future ucapi middleware adapter
can invoke the same dispatcher. Direct, awaited delegation through the entity
interception on the same device is recognized and does not buffer a command twice.
Tasks spawned by a handler still go through normal admission.
