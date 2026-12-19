"""
Base integration driver for Unfolded Circle Remote integrations.

Provides common event handlers and device lifecycle management.

:copyright: (c) 2025 by Jack Powell.
:license: Mozilla Public License Version 2.0, see LICENSE for more details.
"""

import asyncio
import inspect
import logging
import os
import sys
from collections.abc import Callable, Coroutine, Iterable
from dataclasses import is_dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Generic, TypeVar, TypeAlias, cast

import ucapi
import ucapi.api as uc
from ucapi import (
    Entity,
    EntityTypes,
    button,
    climate,
    cover,
    ir_emitter,
    light,
    media_player,
    number,
    remote,
    select,
    sensor,
    switch,
    voice_assistant,
    webview,
)

from ucapi_framework.config import BaseConfigManager
from .device import BaseDeviceInterface, DeviceEvents
from .oauth import OAuthCallbackOptions
from .reconfiguration import DeviceReconfigurationError, DeviceReconfigurationResult
from .commands import (
    CommandBufferPolicy,
    CommandContext,
    CommandDispatcher,
    CommandDispatchMixin,
    CommandHandler,
)
from .entity import (
    Entity as FrameworkEntity,
    map_state_to_media_player,
    map_state_to_webview,
)

# Type variables for generic device and entity types
DeviceT = TypeVar("DeviceT", bound=BaseDeviceInterface)  # Device interface type
ConfigT = TypeVar("ConfigT")  # Device configuration type (any object with attributes)

# Factory function signature: receives (config, device) and returns one or more entities
EntityFactory: TypeAlias = Callable[[Any, Any], Entity | list[Entity]]

_LOG = logging.getLogger(__name__)

# Common attribute names for device configuration extraction
_DEVICE_ID_ATTRIBUTES = ("identifier", "id", "device_id")
_DEVICE_NAME_ATTRIBUTES = ("name", "friendly_name", "device_name")
_DEVICE_ADDRESS_ATTRIBUTES = (
    "address",
    "host_address",
    "ip_address",
    "device_address",
    "host",
)


class EntitySource(Enum):
    """Source for entity filtering operations."""

    ALL = "all"  # Query both available and configured entities
    AVAILABLE = "available"  # Query only available entities
    CONFIGURED = "configured"  # Query only configured entities


def _get_first_valid_attr(obj: Any, *attrs: str) -> str | None:
    """
    Get the first valid attribute value from an object.

    Helper function to extract configuration values by trying multiple
    common attribute names in order.

    :param obj: Object to inspect
    :param attrs: Attribute names to try in order
    :return: String value of first found attribute, or None
    """
    for attr in attrs:
        if hasattr(obj, attr):
            value = getattr(obj, attr)
            if value:
                return str(value)
    return None


def create_entity_id(
    entity_type: EntityTypes | str, device_id: str, sub_device_id: str | None = None
) -> str:
    """
    Create a unique entity identifier for the given device and entity type.

    Entity IDs follow the format:
    - Simple: "{entity_type}.{device_id}"
    - With sub-device: "{entity_type}.{device_id}.{sub_device_id}"

    Use the optional sub_device_id parameter for devices that expose multiple entities
    of the same type, such as a hub with multiple lights or zones.

    Examples:
        >>> create_entity_id(EntityTypes.MEDIA_PLAYER, "device_123")
        'media_player.device_123'
        >>> create_entity_id(EntityTypes.LIGHT, "hub_1", "light_bedroom")
        'light.hub_1.light_bedroom'
        >>> create_entity_id("media_player", "receiver_abc", "zone_2")
        'media_player.receiver_abc.zone_2'

    :param entity_type: The entity type (EntityTypes enum or string)
    :param device_id: The device identifier (hub or parent device)
    :param sub_device_id: Optional sub-device identifier (e.g., light ID, zone ID)
    :return: Entity identifier in the format "entity_type.device_id" or "entity_type.device_id.sub_device_id"
    """
    type_str = (
        entity_type.value if isinstance(entity_type, EntityTypes) else entity_type
    )

    if sub_device_id:
        return f"{type_str}.{device_id}.{sub_device_id}"
    return f"{type_str}.{device_id}"


class BaseIntegrationDriver(Generic[DeviceT, ConfigT]):
    """
    Base class for Remote Two integration drivers.

    Handles common patterns like:
    - Event listeners (connect, disconnect, standby, subscribe/unsubscribe)
    - Device lifecycle management
    - Entity registration and updates
    - State propagation from devices to entities

    Type Parameters:
        DeviceT: The device interface class (e.g., YamahaAVR)
        ConfigT: The device configuration class (e.g., YamahaDevice)
    """

    @staticmethod
    def configure_logging(
        *,
        files: Iterable[str | Path] | None = None,
        default_level: str | int = "DEBUG",
        directory: str | Path | None = None,
    ) -> None:
        """Configure integration loggers before constructing the driver.

        UC_LOG_LEVEL overrides default_level. With no files selection, discover
        Python files immediately inside directory, defaulting to the entry
        script's directory rather than the working directory. Discovery never
        imports modules. File stems become logger names (device.py -> device);
        __main__ is always included. For package entry points, matching qualified
        module names are configured too.

        Calls logging.basicConfig() without replacing existing handlers or
        changing the root logger's level. An explicit empty files list configures
        only __main__. In interactive sessions, provide directory or files.
        Invalid log levels and inaccessible discovery directories raise errors.
        """
        level = os.getenv("UC_LOG_LEVEL", default_level)
        if isinstance(level, str):
            name = level.strip().upper()
            resolved = logging.getLevelNamesMapping().get(name)
            if resolved is None:
                raise ValueError(f"Unknown log level: {level!r}")
            level = resolved
        elif type(level) is not int:
            raise ValueError(f"Log level must be a name or integer: {level!r}")

        main = sys.modules.get("__main__")
        entry_file = getattr(main, "__file__", None)
        entry_directory = Path(entry_file).resolve().parent if entry_file else None
        search_directory = (
            Path(directory).resolve() if directory is not None else entry_directory
        )
        if files is None:
            if search_directory is None:
                raise ValueError(
                    "Provide directory or files when there is no entry script"
                )
            files = sorted(
                path
                for path in search_directory.iterdir()
                if path.is_file() and path.suffix == ".py"
            )

        names = {"__main__"}
        package = getattr(main, "__package__", None)
        for file in files:
            stem = Path(file).stem
            names.add(stem)
            if package and search_directory == entry_directory:
                names.add(package if stem == "__init__" else f"{package}.{stem}")

        logging.basicConfig()
        for name in sorted(names):
            logging.getLogger(name).setLevel(level)

    def __init__(
        self,
        device_class: type[DeviceT],
        entity_classes: list[type[Entity] | EntityFactory] | type[Entity],
        require_connection_before_registry: bool = False,
        loop: asyncio.AbstractEventLoop | None = None,
        driver_id: str | None = None,
        *,
        command_buffering: bool | CommandBufferPolicy = False,
        oauth_callbacks: OAuthCallbackOptions | None = None,
    ):
        """
        Initialize the integration driver.

        :param device_class: The device interface class to instantiate
        :param entity_classes: Entity class or list of entity classes (e.g., MediaPlayer, Light)
                               Single entity class will be converted to a list
        :param require_connection_before_registry: If True, ensure device connection
                                                   before subscribing to entities and re-register
                                                   available entities after connection. Useful for hub-based
                                                   integrations that populate entities dynamically on connection.
        :param loop: The asyncio event loop (optional, defaults to asyncio.get_running_loop())
        :param driver_id: Optional driver/integration ID. Used for entity ID migration to automatically
                         fetch the current version from the Remote, eliminating manual entry during upgrades.
        :param command_buffering: Opt-in per-device command ordering and startup
                                  waiting for framework entities. True uses the
                                  default CommandBufferPolicy; False preserves
                                  direct handler dispatch.
        :param oauth_callbacks: Explicit OAuth callback listener options. None
                                disables OAuth. The listener starts only when an
                                active setup flow enters its authorization step.
        """
        self._loop = loop if loop is not None else asyncio.get_event_loop()
        self.api = uc.IntegrationAPI(self._loop)
        self._device_class = device_class
        self._require_connection_before_registry = require_connection_before_registry
        self.driver_id = driver_id
        if oauth_callbacks is not None and not isinstance(
            oauth_callbacks, OAuthCallbackOptions
        ):
            raise TypeError("oauth_callbacks must be OAuthCallbackOptions or None")
        self.oauth_callbacks = oauth_callbacks
        self._oauth_setup_flow: Any = None
        if not isinstance(command_buffering, (bool, CommandBufferPolicy)):
            raise TypeError(
                "command_buffering must be a boolean or CommandBufferPolicy"
            )
        self._command_dispatcher = (
            CommandDispatcher(
                command_buffering
                if isinstance(command_buffering, CommandBufferPolicy)
                else CommandBufferPolicy(),
                self._prepare_command,
            )
            if command_buffering is not False
            else None
        )
        self._command_entities: dict[str, Entity] = {}
        self._command_entity_devices: dict[str, DeviceT] = {}
        self._command_connecting: dict[str, DeviceT] = {}

        # Allow passing a single entity class or a list
        if isinstance(entity_classes, type):
            self._entity_classes = [entity_classes]
        else:
            self._entity_classes = entity_classes

        self._device_instances: dict[str, DeviceT] = {}
        self._reconfiguring_devices: set[str] = set()
        self._device_reconfiguration_tasks: set[asyncio.Task] = set()
        # Keep subscription intent until entities are discovered. None identifies
        # direct calls to on_subscribe_entities() without a WebSocket client.
        self._entity_subscriptions: dict[str, set[Any]] = {}
        self._subscription_refresh_tasks: dict[str, asyncio.Task[None]] = {}
        self._subscription_work_tasks: set[asyncio.Task[Any]] = set()
        self._device_connection_tasks: dict[
            str, tuple[DeviceT, asyncio.Task[bool]]
        ] = {}
        self._subscriptions_suspended = False
        self._remote_lifecycle_lock = asyncio.Lock()
        self._shutting_down = False
        self._shutdown_task: asyncio.Task[None] | None = None
        self._shutdown_complete = asyncio.Event()
        self._device_shutdown_tasks: set[asyncio.Task[None]] = set()
        self._config_manager = None  # Set via config_manager property
        self.entity_id_separator = "."  # Default separator for entity IDs
        self._pending_setup_task: asyncio.Task | None = (
            None  # Task handle for entity registration during setup
        )
        self._setup_event_handlers()

    async def run(self) -> None:
        """Wait until cancelled or shut down, then await framework cleanup.

        Call after integration-specific initialization (including api.init()).
        Cancellation propagates after cleanup. This does not install signal
        handlers or take ownership of the ucapi server or integration-owned tasks.
        """
        try:
            await self._shutdown_complete.wait()
        finally:
            await self.shutdown()

    async def shutdown(self) -> None:
        """Permanently stop framework work and fully shut down every device.

        Concurrent and repeated calls share one cleanup task. Cancelling a caller
        does not cancel cleanup; a later call can await its completion. Device
        failures are logged without preventing cleanup of other devices.

        Active buffered commands are cancelled, not drained or retried. Custom
        handlers and device cleanup must cooperate with asyncio cancellation.
        Remote connect/wake cannot restart this driver after shutdown begins.
        """
        if self._shutdown_task is None:
            self._shutting_down = True
            self._subscriptions_suspended = True
            self._shutdown_task = self._loop.create_task(self._shutdown())
        await asyncio.shield(self._shutdown_task)

    async def _shutdown(self) -> None:
        try:
            if self._oauth_setup_flow is not None:
                try:
                    await self._oauth_setup_flow._finish_oauth_setup()
                except Exception:
                    _LOG.exception("Failed to clean up OAuth setup during shutdown")
            async with self._remote_lifecycle_lock:
                await self._suspend_subscriptions()
                if self._command_dispatcher is not None:
                    await self._command_dispatcher.shutdown()
                devices = list(self._device_instances.values())
                results = await asyncio.gather(
                    *(device.shutdown() for device in devices), return_exceptions=True
                )
                for device, result in zip(devices, results):
                    if isinstance(result, BaseException):
                        _LOG.error(
                            "Failed to shut down device %s",
                            device.identifier,
                            exc_info=(type(result), result, result.__traceback__),
                        )
                # Removal/clear may already have detached a device from the map.
                while self._device_shutdown_tasks:
                    await asyncio.gather(
                        *self._device_shutdown_tasks, return_exceptions=True
                    )
                self._entity_subscriptions.clear()
                self._subscription_refresh_tasks.clear()
                self._device_connection_tasks.clear()
            # Queued reconfiguration needs the lifecycle lock, so drain outside.
            tasks = list(getattr(self, "_device_reconfiguration_tasks", ()))
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            self._shutdown_complete.set()

    @property
    def config_manager(self) -> BaseConfigManager | None:
        """
        Get the configuration manager.

        :return: The configuration manager instance
        """
        return self._config_manager

    @config_manager.setter
    def config_manager(self, value: BaseConfigManager | None) -> None:
        """
        Set the configuration manager.

        :param value: The configuration manager instance (BaseConfigManager)
        """
        self._config_manager = value

    @property
    def loop(self) -> asyncio.AbstractEventLoop:
        """
        Get the asyncio event loop.

        :return: The asyncio event loop instance
        """
        return self._loop

    async def register_all_device_instances(self, connect: bool = False) -> None:
        """
        Register all devices from the configuration manager.

        This method iterates over all devices in the config manager and registers
        them with the driver. When require_connection_before_registry is True,
        it uses async_add_configured_device() which waits for connection before
        registering entities.

        Call this method during driver initialization after setting the config_manager.

        Example:
            driver = MyDriver(device_class=MyDevice, entity_classes=[EntityTypes.MEDIA_PLAYER])
            driver.config_manager = my_config_manager

            # Register devices and make entities available (but don't connect)
            await driver.register_all_device_instances(connect=False)

            # Later, when user configures entities, on_subscribe_entities will connect

        :param connect: Whether to connect devices immediately (default: False).
                         Only applies when require_connection_before_registry=False.
                         When require_connection_before_registry=True, devices are always connected.
        """
        if self._config_manager is None:
            _LOG.warning("Cannot register devices: config_manager is not set")
            return

        for device_config in self._config_manager.all():
            if self._require_connection_before_registry:
                await self.async_add_configured_device(device_config)
            else:
                self.add_configured_device(device_config, connect=connect)

    async def register_all_configured_devices(self, connect: bool = False) -> None:
        """
        Register all devices from the configuration manager.

        .. deprecated:: 1.7.0
            Use :meth:`register_all_device_instances` instead. This method is kept for
            backward compatibility and simply calls the new method.

        :param connect: Whether to connect devices after adding them (default: False)
        """
        await self.register_all_device_instances(connect=connect)

    def _setup_event_handlers(self) -> None:
        """Register all event handlers with the API."""
        self.api.listens_to(ucapi.Events.CONNECT)(self.on_r2_connect_cmd)
        self.api.listens_to(ucapi.Events.DISCONNECT)(self.on_r2_disconnect_cmd)
        self.api.listens_to(ucapi.Events.ENTER_STANDBY)(self.on_r2_enter_standby)
        self.api.listens_to(ucapi.Events.EXIT_STANDBY)(self.on_r2_exit_standby)
        self.api.listens_to(ucapi.Events.SUBSCRIBE_ENTITIES)(
            self._on_subscribe_entities
        )
        self.api.listens_to(ucapi.Events.UNSUBSCRIBE_ENTITIES)(
            self._on_unsubscribe_entities
        )
        self.api.listens_to(ucapi.Events.CLIENT_DISCONNECTED)(
            self._on_subscription_client_disconnected
        )

    def _on_subscribe_entities(
        self, entity_ids: list[str], websocket: Any = None
    ) -> Coroutine[Any, Any, None]:
        """Record intent synchronously, before async connection work is scheduled."""
        for entity_id in entity_ids:
            self._entity_subscriptions.setdefault(entity_id, set()).add(websocket)

        async def subscribe() -> None:
            # A later unsubscribe or client disconnect may have arrived before
            # this callback got a chance to run.
            requested = [
                entity_id
                for entity_id in entity_ids
                if websocket in self._entity_subscriptions.get(entity_id, set())
            ]
            if requested and not self._subscriptions_suspended:
                task = asyncio.current_task()
                assert task is not None
                self._subscription_work_tasks.add(task)
                try:
                    await self.on_subscribe_entities(requested)
                    # Also support overrides which register directly with ucapi.
                    self._complete_pending_subscriptions()
                finally:
                    self._subscription_work_tasks.discard(task)

        return subscribe()

    def _on_unsubscribe_entities(
        self, entity_ids: list[str], websocket: Any = None
    ) -> Coroutine[Any, Any, None]:
        """Withdraw intent before an in-flight connection can register entities."""
        for entity_id in entity_ids:
            clients = self._entity_subscriptions.get(entity_id)
            if clients is not None:
                clients.discard(websocket)
            if not clients:
                self._forget_entity_subscription(entity_id)
            else:
                # ucapi removes from its shared configured collection before
                # emitting this event. Retain requests from other live clients.
                self._complete_entity_subscription(entity_id)

        async def unsubscribe() -> None:
            withdrawn = [
                entity_id
                for entity_id in entity_ids
                if entity_id not in self._entity_subscriptions
            ]
            if withdrawn:
                await self.on_unsubscribe_entities(withdrawn)

        return unsubscribe()

    def _on_subscription_client_disconnected(self, websocket: Any = None) -> None:
        """Discard pending intent belonging to a closed client session."""
        if self._command_dispatcher is not None:
            self._command_dispatcher.cancel_client(websocket)
        for entity_id, clients in list(self._entity_subscriptions.items()):
            clients.discard(websocket)
            if not clients:
                self._forget_entity_subscription(entity_id)

    def _forget_entity_subscription(self, entity_id: str) -> None:
        self._entity_subscriptions.pop(entity_id, None)
        task = self._subscription_refresh_tasks.pop(entity_id, None)
        if task is not None:
            task.cancel()

    def _complete_pending_subscriptions(self) -> None:
        for entity_id in self._entity_subscriptions:
            self._complete_entity_subscription(entity_id)

    def _complete_entity_subscription(self, entity_id: str) -> None:
        """Configure an available, requested entity and publish its current state."""
        if self._subscriptions_suspended or entity_id not in self._entity_subscriptions:
            return
        if self.api.configured_entities.contains(entity_id):
            return
        entity = self.api.available_entities.get(entity_id)
        if entity is None:
            return

        self.api.configured_entities.add(entity)
        _LOG.debug("Completed subscription for newly available entity %s", entity_id)
        self._schedule_subscription_refresh(entity)

    def _schedule_subscription_refresh(self, entity: Entity) -> None:
        """Refresh a subscription against its current entity definition."""
        if self._shutting_down:
            return
        entity_id = entity.id
        previous_refresh = self._subscription_refresh_tasks.pop(entity_id, None)
        if previous_refresh is not None:
            previous_refresh.cancel()

        async def refresh() -> None:
            # Coalesce synchronous registration bursts. ucapi's queued lifecycle
            # callbacks synchronize configured definitions before their first await;
            # let them run before resolving this subscription's current entity.
            await asyncio.sleep(0)
            if (
                not self._subscriptions_suspended
                and entity_id in self._entity_subscriptions
                and self.api.configured_entities.get(entity_id) is entity
            ):
                await self.refresh_entity_state(entity_id)

        task = self._loop.create_task(refresh())
        self._subscription_refresh_tasks[entity_id] = task

        def finished(task: asyncio.Task[None]) -> None:
            if self._subscription_refresh_tasks.get(entity_id) is task:
                self._subscription_refresh_tasks.pop(entity_id)
            if not task.cancelled() and (error := task.exception()) is not None:
                _LOG.error(
                    "Failed to refresh subscribed entity %s", entity_id, exc_info=error
                )

        task.add_done_callback(finished)

    def _start_subscription_work(
        self, coroutine: Coroutine[Any, Any, Any]
    ) -> asyncio.Task:
        """Track driver-owned connection/subscription work for suspension."""
        task = self._loop.create_task(coroutine)
        if self._shutting_down:
            task.cancel()
        self._subscription_work_tasks.add(task)
        task.add_done_callback(self._subscription_work_tasks.discard)
        return task

    async def _connect_device(self, device: DeviceT) -> bool:
        """Share the complete connect override across wake and subscription paths."""
        if (
            self._subscriptions_suspended
            or device.identifier in self._reconfiguring_devices
        ):
            return False
        device_id = device.identifier
        pending = self._device_connection_tasks.get(device_id)
        if pending is not None and pending[0] is device:
            return await pending[1]

        async def connect() -> bool:
            if (
                self._subscriptions_suspended
                or device_id in self._reconfiguring_devices
            ):
                return False
            return await device.connect()

        task = self._start_subscription_work(connect())
        entry = (device, task)
        self._device_connection_tasks[device_id] = entry
        try:
            return await task
        finally:
            if self._device_connection_tasks.get(device_id) is entry:
                self._device_connection_tasks.pop(device_id)

    async def _suspend_subscriptions(self) -> None:
        """Stop active work while retaining intent for wake/reconnect."""
        self._subscriptions_suspended = True
        if self._command_dispatcher is not None:
            self._command_dispatcher.cancel_pending()
            self._command_connecting.clear()
        tasks = set(self._subscription_work_tasks)
        tasks.update(self._subscription_refresh_tasks.values())
        tasks.discard(asyncio.current_task())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def _resume_subscriptions(self) -> None:
        if self._shutting_down:
            return
        was_suspended = self._subscriptions_suspended
        self._subscriptions_suspended = False
        if was_suspended and self._entity_subscriptions:
            self._start_subscription_work(self._resume_pending_subscriptions())

    async def _resume_pending_subscriptions(self) -> None:
        # Resolve requests when the task starts: clients may have unsubscribed
        # since wake was queued. Preserve custom on_subscribe_entities overrides.
        if not self._subscriptions_suspended and self._entity_subscriptions:
            await self.on_subscribe_entities(list(self._entity_subscriptions))
            self._complete_pending_subscriptions()

    # ========================================================================
    # Remote Two Event Handlers (can be overridden)
    # ========================================================================

    async def on_r2_connect_cmd(self) -> None:
        """
        Handle Remote Two connect command.

        Default implementation: connects all configured devices and sets integration state.
        Override to add custom logic before/after device connections.

        Example:
            async def on_r2_connect_cmd(self) -> None:
                await super().on_r2_connect_cmd()
                # Custom logic after connect
        """
        _LOG.debug("Client connect command: connecting device(s)")
        async with self._remote_lifecycle_lock:
            if self._shutting_down:
                return
            self._resume_subscriptions()
            await self.api.set_device_state(ucapi.DeviceStates.CONNECTED)
            for device in self._device_instances.values():
                self._start_subscription_work(self._connect_device(device))

    async def on_r2_disconnect_cmd(self) -> None:
        """
        Handle Remote Two disconnect command.

        Default implementation: disconnects all configured devices.
        Override to add custom disconnect logic.
        """
        _LOG.debug("Client disconnect command: disconnecting device(s)")
        async with self._remote_lifecycle_lock:
            if self._shutting_down:
                return
            await self._suspend_subscriptions()
            await self._disconnect_devices()

    async def on_r2_enter_standby(self) -> None:
        """
        Handle Remote Two entering standby mode.

        Default implementation: disconnects all devices to save resources.
        Override to customize standby behavior.
        """
        _LOG.debug("Enter standby event: disconnecting device(s)")
        async with self._remote_lifecycle_lock:
            if self._shutting_down:
                return
            await self._suspend_subscriptions()
            await self._disconnect_devices()

    async def _disconnect_devices(self) -> None:
        """A failed transport close must not skip the other devices."""
        for device in list(self._device_instances.values()):
            try:
                await device.disconnect()
            except Exception:
                _LOG.exception("Failed to disconnect device %s", device.identifier)

    async def on_r2_exit_standby(self) -> None:
        """
        Handle Remote Two exiting standby mode.

        Default implementation: reconnects all configured devices.
        Override to customize wake behavior.
        """
        _LOG.debug("Exit standby event: connecting device(s)")
        async with self._remote_lifecycle_lock:
            if self._shutting_down:
                return
            self._resume_subscriptions()
            for device in self._device_instances.values():
                self._start_subscription_work(self._connect_device(device))

    async def on_subscribe_entities(self, entity_ids: list[str]) -> None:
        """
        Handle entity subscription events.

        Default implementation handles two scenarios:

        **Standard integrations** (require_connection_before_registry=False):
        - Adds devices for subscribed entities (with background connect)
        - Calls refresh_entity_state() for each entity

        **Hub-based integrations** (require_connection_before_registry=True):
        - If device not configured: adds device, connects, then creates entities using factory functions
        - If device configured but not connected: connects with retries, then creates entities
        - Factory functions in entity_classes can access device.lights, device.scenes, etc.
        - Calls refresh_entity_state() for each entity

        Override refresh_entity_state() for custom state refresh logic.

        :param entity_ids: List of entity identifiers being subscribed
        """
        # Record intent even during standby. Wake/reconnect replays it without
        # requiring the Remote to send another subscribe_events message.
        for entity_id in entity_ids:
            self._entity_subscriptions.setdefault(entity_id, {None})
        if self._subscriptions_suspended or not entity_ids:
            return
        await self._start_subscription_work(self._subscribe_entities(entity_ids))

    async def _subscribe_entities(self, entity_ids: list[str]) -> None:
        """Run cancellable connection and registration work for subscriptions."""
        if self._subscriptions_suspended:
            return
        _LOG.debug("Subscribe entities event: %s", entity_ids)

        if not entity_ids:
            return

        # Track which devices existed before this subscribe event
        # Used later to skip state refresh for newly added devices
        devices_before_subscribe = set(self._device_instances.keys())

        # Path 1: Hub-based integrations that need connection before entity registration
        if self._require_connection_before_registry:
            # Track devices we've already processed in this subscription event
            processed_devices = set()

            for entity_id in entity_ids:
                if entity_id not in self._entity_subscriptions:
                    continue
                device_id = self.device_from_entity_id(entity_id)
                if device_id is None:
                    _LOG.warning(
                        "Could not extract device_id from entity_id: %s", entity_id
                    )
                    continue

                # Skip if we already processed this device in this subscription event
                if device_id in processed_devices:
                    continue

                # Mark this device as processed
                processed_devices.add(device_id)

                # Check if device is already configured
                if device_id not in self._device_instances:
                    # Device not configured - add it and connect
                    device_config = self.get_device_config(device_id)
                    if device_config:
                        # Add device without registering entities yet (connect=False, register=False)
                        self._add_device_instance(device_config)
                    else:
                        _LOG.error(
                            "Failed to subscribe entity: no device config found for %s",
                            device_id,
                        )
                        continue

                # Get the device and ensure it's connected
                device = self._device_instances.get(device_id)
                if device and not device.is_connected:
                    # Connect with retries
                    if not await self._ensure_device_connected(device_id):
                        _LOG.error(
                            "Failed to connect to device %s for entity subscription",
                            device_id,
                        )
                        continue

                    # Connection work can finish after unsubscription/removal.
                    if self._device_instances.get(device_id) is not device:
                        await device.disconnect()
                        continue

                    # Some device classes only start a background connection;
                    # those will register when DeviceEvents.CONNECTED arrives.
                    if not device.is_connected or not any(
                        self.device_from_entity_id(eid) == device_id
                        for eid in self._entity_subscriptions
                    ):
                        continue

                    # After successful connection, register entities from the hub (async)
                    device_config = self.get_device_config(device_id)
                    if device_config is not None:
                        await self.async_register_available_entities(
                            device_config, device
                        )
                elif (
                    device
                    and device.is_connected
                    and any(
                        self.device_from_entity_id(eid) == device_id
                        and not self.api.available_entities.contains(eid)
                        for eid in self._entity_subscriptions
                    )
                ):
                    # Inspect all requested entities for this hub, including
                    # missing siblings when the first entity already exists.
                    device_config = self.get_device_config(device_id)
                    if device_config is not None:
                        await self.async_register_available_entities(
                            device_config, device
                        )

        # Path 2: Standard integrations - add devices for entities that aren't configured yet
        else:
            # Track devices we've already processed in this subscription event
            processed_devices = set()

            for entity_id in entity_ids:
                if entity_id not in self._entity_subscriptions:
                    continue
                eid_device_id = self.device_from_entity_id(entity_id)
                if eid_device_id is None:
                    continue

                # Skip if we already processed this device in this subscription event
                if eid_device_id in processed_devices:
                    continue
                processed_devices.add(eid_device_id)

                # Check if device is already configured
                if eid_device_id in self._device_instances:
                    # Device exists, but check if it needs connection
                    device = self._device_instances[eid_device_id]
                    if not device.is_connected:
                        _LOG.debug(
                            "Device %s exists but not connected, starting connection",
                            eid_device_id,
                        )
                        self._start_subscription_work(self._connect_device(device))
                    continue

                # Device not configured yet, add it with background connect
                device_config = self.get_device_config(eid_device_id)
                if device_config:
                    self.add_configured_device(device_config, connect=True)
                else:
                    _LOG.error(
                        "Failed to subscribe entity %s: no device config found",
                        entity_id,
                    )

        self._complete_pending_subscriptions()

        # Newly completed subscriptions have their own initial refresh task.
        # Refresh other entities only for devices that already existed and are connected
        # Newly added devices will get their state refreshed in on_device_connected()
        # after the device has finished connecting and populated its attributes
        for entity_id in entity_ids:
            if (
                entity_id not in self._entity_subscriptions
                or entity_id in self._subscription_refresh_tasks
            ):
                continue
            device_id = self.device_from_entity_id(entity_id)
            if device_id and device_id in devices_before_subscribe:
                device = self._device_instances.get(device_id)
                if device and device.is_connected:
                    await self.refresh_entity_state(entity_id)
                else:
                    _LOG.debug(
                        "Skipping state refresh for disconnected device %s "
                        "(will refresh when connection completes)",
                        device_id,
                    )

    async def on_unsubscribe_entities(self, entity_ids: list[str]) -> None:
        """
        Handle entity unsubscription events.

        Default implementation: disconnects and cleans up devices when all their
        entities are unsubscribed. Override to customize cleanup behavior.

        :param entity_ids: List of entity identifiers being unsubscribed
        """
        _LOG.debug("Unsubscribe entities event: %s", entity_ids)

        for entity_id in entity_ids:
            self._forget_entity_subscription(entity_id)

        # Track which devices need to be checked
        devices_to_check = set()

        for entity_id in entity_ids:
            device_id = self.device_from_entity_id(entity_id)
            if device_id is not None and device_id in self._device_instances:
                devices_to_check.add(device_id)

        # For each device, check if any of its entities are still configured
        for device_id in devices_to_check:
            device_entities = self.get_entity_ids_for_device(device_id)
            any_entity_configured = any(
                self.api.configured_entities.get(entity_id) is not None
                for entity_id in device_entities
            )
            any_entity_requested = any(
                self.device_from_entity_id(entity_id) == device_id
                for entity_id in self._entity_subscriptions
            )

            if not any_entity_configured and not any_entity_requested:
                # No entities are configured anymore, disconnect and cleanup
                device = self._device_instances.get(device_id)
                if device:
                    _LOG.info(
                        "No entities configured for device '%s', disconnecting and cleaning up",
                        device_id,
                    )
                    await device.disconnect()
                    if self._device_instances.get(device_id) is not device or any(
                        self.device_from_entity_id(entity_id) == device_id
                        for entity_id in self._entity_subscriptions
                    ):
                        continue
                    device.events.remove_all_listeners()
                    self._device_instances.pop(device_id, None)

    async def _ensure_device_connected(self, device_id: str) -> bool:
        """
        Ensure device is connected, with retry logic.

        This helper method attempts to connect to the device with up to 3 retries.
        The device must already exist in _device_instances.

        :param device_id: Device identifier
        :return: True if device is connected, False otherwise
        """
        device = self._device_instances.get(device_id)

        if not device:
            _LOG.error("Device %s not found in configured devices", device_id)
            return False

        # An override can mark the transport connected before finishing its own
        # initialization. Join that complete attempt before trusting readiness.
        pending = self._device_connection_tasks.get(device.identifier)
        if (pending is None or pending[0] is not device) and device.is_connected:
            return True

        # Attempt connection with retries
        for attempt in range(1, 4):
            _LOG.debug(
                "Device %s not connected, attempting to connect (%d/3)",
                device_id,
                attempt,
            )
            if await self._connect_device(device):
                _LOG.info("Device %s connected successfully", device_id)
                return True

            await device.disconnect()
            await asyncio.sleep(0.5)

        _LOG.error("Failed to connect to device %s after 3 attempts", device_id)
        return False

    async def refresh_entity_state(self, entity_id: str) -> None:
        """
        Refresh state for a single entity.

        **Recommended Pattern**: Device implements `get_device_attributes(entity_id)` to return
        entity-specific attributes. Can return either a dataclass or dict:

        Example with dataclass (recommended for type safety):
            # In your device:
            class MyDevice(BaseDeviceInterface):
                def __init__(self, ...):
                    self.zone1_attrs = MediaPlayerAttributes()
                    self.zone2_attrs = MediaPlayerAttributes()

                def get_device_attributes(self, entity_id: str):
                    # Return appropriate dataclass for this entity
                    if "zone1" in entity_id:
                        return self.zone1_attrs
                    elif "zone2" in entity_id:
                        return self.zone2_attrs

        Example with dict (simpler, less type-safe):
            def get_device_attributes(self, entity_id: str) -> dict:
                return {
                    media_player.Attributes.STATE: media_player.States.PLAYING,
                    media_player.Attributes.VOLUME: self.volume,
                    media_player.Attributes.SOURCE_LIST: list(self.sources),
                }

        Example for hub-based integration with multiple lights:
            class MyHub(BaseDeviceInterface):
                def __init__(self, ...):
                    self.light_attrs = {}  # Dict of entity_id -> LightAttributes

                async def connect(self):
                    # Populate light attributes during connection
                    for light in await self.discover_lights():
                        light_id = f"light.{self.device_id}.{light.id}"
                        self.light_attrs[light_id] = LightAttributes(
                            STATE=light.States.ON if light.on else light.States.OFF,
                            BRIGHTNESS=light.brightness
                        )

                def get_device_attributes(self, entity_id: str):
                    return self.light_attrs.get(entity_id)

        **Override this method** only if you need custom refresh logic that can't be
        expressed through get_device_attributes().

        :param entity_id: Entity identifier
        """
        device_id = self.device_from_entity_id(entity_id)
        if device_id is None:
            return

        device = self._device_instances.get(device_id)
        if device is None:
            _LOG.warning("Device %s not found for entity %s", device_id, entity_id)
            return

        configured_entity = self.api.configured_entities.get(entity_id)
        if configured_entity is None:
            _LOG.debug("Entity %s is not configured, ignoring", entity_id)
            return

        # Check if entity is a framework Entity with update() method
        has_update = isinstance(configured_entity, FrameworkEntity)
        framework_entity = (
            cast(FrameworkEntity, configured_entity) if has_update else None
        )

        # Coordinator pattern: entity owns its state via sync_state() + subscribe_to_device().
        # Call sync_state() directly and skip all legacy attribute-routing paths.
        if (
            framework_entity
            and type(framework_entity).sync_state is not FrameworkEntity.sync_state
        ):
            await framework_entity.sync_state()
            return

        # Try to get attributes from device
        device_attrs = None
        if hasattr(device, "get_device_attributes"):
            device_attrs = device.get_device_attributes(entity_id)

        # Path 1: Use entity.update() with dataclass from get_device_attributes()
        if has_update and framework_entity and device_attrs is not None:
            try:
                # Check if it's a dataclass - if so, entity.update() handles it
                if is_dataclass(device_attrs):
                    framework_entity.update(device_attrs, force=True)
                    return
                # If it's a dict, use update_attributes directly
                elif isinstance(device_attrs, dict) and device_attrs:
                    framework_entity.update_attributes(
                        cast(dict[str, Any], device_attrs), force=True
                    )
                    return
            except (TypeError, AttributeError) as e:
                _LOG.debug(
                    "Entity %s update failed with device attributes, falling back to default: %s",
                    entity_id,
                    e,
                )

        # Path 2: Legacy fallback - use get_device_attributes() dict if available
        if device_attrs and isinstance(device_attrs, dict):
            # Update using the dict directly
            self.api.configured_entities.update_attributes(
                entity_id, cast(dict[str, Any], device_attrs)
            )
            return

        # Path 3: Default fallback - construct minimal STATE attribute
        # Only update state for entity types where we can reasonably infer it
        # For complex entity types (climate, cover, light, voice_assistant), skip updates
        # to avoid setting incorrect states
        is_connected = device.is_connected and device.state is not None

        attributes: dict[str, Any] = {}

        # Update the appropriate STATE attribute based on entity type
        match configured_entity.entity_type:
            case EntityTypes.WEBVIEW:
                # Availability is independent of the driver connection.
                # Only explicit entity/device updates should override Core's state.
                return
            case EntityTypes.BUTTON:
                # Button: Can safely infer AVAILABLE when connected
                state = (
                    button.States.AVAILABLE
                    if is_connected
                    else button.States.UNAVAILABLE
                )
                attributes[button.Attributes.STATE] = state
                self.api.configured_entities.update_attributes(entity_id, attributes)
            case EntityTypes.CLIMATE:
                # Climate: Can set UNAVAILABLE or OFF, or if device.state matches a valid climate state
                if not is_connected:
                    state = climate.States.UNAVAILABLE
                    attributes[climate.Attributes.STATE] = state
                    self.api.configured_entities.update_attributes(
                        entity_id, attributes
                    )
                else:
                    # Try to match device.state to a valid climate state enum
                    state_str = str(device.state).upper()
                    try:
                        # Check if the state string matches a climate.States enum member
                        state = climate.States[state_str]
                        attributes[climate.Attributes.STATE] = state
                        self.api.configured_entities.update_attributes(
                            entity_id, attributes
                        )
                    except (KeyError, AttributeError):
                        # State doesn't match - skip update, device should provide get_device_attributes()
                        pass
            case EntityTypes.COVER:
                # Cover: Cannot reliably infer state - skip update when connected
                if not is_connected:
                    state = cover.States.UNAVAILABLE
                    attributes[cover.Attributes.STATE] = state
                    self.api.configured_entities.update_attributes(
                        entity_id, attributes
                    )
                # else: skip update - device should provide get_device_attributes()
            case EntityTypes.IR_EMITTER:
                # IR Emitter: Can assume ON when available/ready
                if not is_connected:
                    state = ir_emitter.States.UNAVAILABLE
                else:
                    state = ir_emitter.States.ON
                attributes[ir_emitter.Attributes.STATE] = state
                self.api.configured_entities.update_attributes(entity_id, attributes)
            case EntityTypes.LIGHT:
                # Light: Cannot reliably infer state - skip update when connected
                if not is_connected:
                    state = light.States.UNAVAILABLE
                    attributes[light.Attributes.STATE] = state
                    self.api.configured_entities.update_attributes(
                        entity_id, attributes
                    )
                # else: skip update - device should provide get_device_attributes()
            case EntityTypes.MEDIA_PLAYER:
                # Media player: Can use device state mapping
                if not is_connected:
                    state = media_player.States.UNAVAILABLE
                else:
                    state = self.map_device_state(device.state)
                attributes[media_player.Attributes.STATE] = state
                self.api.configured_entities.update_attributes(entity_id, attributes)
            case EntityTypes.REMOTE:
                # Remote: Can map device state to ON/OFF
                if not is_connected:
                    state = remote.States.UNAVAILABLE
                else:
                    mapped = self.map_device_state(device.state)
                    if mapped == media_player.States.ON:
                        state = remote.States.ON
                    elif mapped == media_player.States.OFF:
                        state = remote.States.OFF
                    else:
                        state = remote.States.UNKNOWN
                attributes[remote.Attributes.STATE] = state
                self.api.configured_entities.update_attributes(entity_id, attributes)
            case EntityTypes.SELECT:
                # Select: Can assume ON when available
                if not is_connected:
                    state = select.States.UNAVAILABLE
                else:
                    state = select.States.ON
                attributes[select.Attributes.STATE] = state
                self.api.configured_entities.update_attributes(entity_id, attributes)
            case EntityTypes.NUMBER:
                state = number.States.ON if is_connected else number.States.UNAVAILABLE
                attributes[number.Attributes.STATE] = state
                self.api.configured_entities.update_attributes(entity_id, attributes)
            case EntityTypes.SENSOR:
                # Sensor: Can assume ON when available/reading data
                if not is_connected:
                    state = sensor.States.UNAVAILABLE
                else:
                    state = sensor.States.ON
                attributes[sensor.Attributes.STATE] = state
                self.api.configured_entities.update_attributes(entity_id, attributes)
            case EntityTypes.SWITCH:
                # Switch: Can map device state to ON/OFF
                if not is_connected:
                    state = switch.States.UNAVAILABLE
                else:
                    mapped = self.map_device_state(device.state)
                    if mapped == media_player.States.ON:
                        state = switch.States.ON
                    elif mapped == media_player.States.OFF:
                        state = switch.States.OFF
                    else:
                        state = switch.States.UNKNOWN
                attributes[switch.Attributes.STATE] = state
                self.api.configured_entities.update_attributes(entity_id, attributes)
            case EntityTypes.VOICE_ASSISTANT:
                # Voice Assistant: Cannot reliably infer state - skip update when connected
                if not is_connected:
                    state = voice_assistant.States.UNAVAILABLE
                    attributes[voice_assistant.Attributes.STATE] = state
                    self.api.configured_entities.update_attributes(
                        entity_id, attributes
                    )
                # else: skip update - device should provide get_device_attributes()

    # ========================================================================
    # Device Lifecycle Management
    # ========================================================================

    def get_device(self, device_id: str) -> DeviceT | None:
        """Return a managed runtime device without accessing private storage."""
        return self._device_instances.get(device_id)

    async def reconfigure_devices(
        self,
        device_ids: Iterable[str],
        *,
        commit: Callable[[], bool] | None = None,
        restart: bool = False,
    ) -> DeviceReconfigurationResult:
        """Apply saved config live, or explicitly stop/apply/reconnect devices.

        By default, no disconnect, prepare hook, subscription suspension, or
        connection attempt occurs. apply_configuration() must support live changes.
        Set restart=True when cached clients/connections must be rebuilt, or old
        refresh work must stop before saving. Only this mode calls the prepare
        hook, suspends framework work, and reconnects active devices afterward.

        commit is synchronous and must return True only after a safe save (e.g.
        config.commit_updates()). On False/exception no new config is applied;
        old devices resume when restart=True and active. With no callback, apply already committed
        configuration. Refresh/save callbacks should not call this method: use it
        for deliberate reauthorization/settings changes, not token rotation.

        Subscription intent is preserved; an already suspended driver stays so.
        Missing runtime instances are deferred, never implicitly created. Device
        IDs must have saved config and cannot change. A cancelled caller does not
        cancel the save/application operation. Post-commit application/connection
        failures are returned separately and never roll back saved credentials.
        """
        if not isinstance(restart, bool):
            raise TypeError("Reconfiguration restart must be a boolean")
        ids = tuple(dict.fromkeys(device_ids))
        if inspect.iscoroutinefunction(commit):
            raise TypeError("Reconfiguration commit must be synchronous")
        task = self._loop.create_task(self._reconfigure_devices(ids, commit, restart))
        self._device_reconfiguration_tasks.add(task)

        def finished(done: asyncio.Task) -> None:
            self._device_reconfiguration_tasks.discard(done)
            if not done.cancelled():
                done.exception()

        task.add_done_callback(finished)
        return await asyncio.shield(task)

    async def _reconfigure_devices(
        self,
        ids: tuple[str, ...],
        commit: Callable[[], bool] | None,
        restart: bool,
    ) -> DeviceReconfigurationResult:
        committed = False
        applied: list[str] = []
        failed: list[str] = []
        deferred: list[str] = []
        connections: dict[str, asyncio.Task] = {}
        error: DeviceReconfigurationError | None = None
        async with self._remote_lifecycle_lock:
            if self._shutting_down:
                raise DeviceReconfigurationError(
                    "Cannot reconfigure after driver shutdown"
                )
            manager = self.config_manager
            if manager is None or any(
                not manager.contains(device_id) for device_id in ids
            ):
                raise DeviceReconfigurationError(
                    "Reconfiguration requires existing saved device IDs"
                )
            devices = {
                device_id: self._device_instances[device_id]
                for device_id in ids
                if device_id in self._device_instances
            }
            suspended = self._subscriptions_suspended
            previously_blocked = self._reconfiguring_devices.intersection(ids)
            attempted: list[str] = []
            self._reconfiguring_devices.update(ids)
            try:
                if restart:
                    await self._suspend_subscriptions()
                    for device_id, device in devices.items():
                        attempted.append(device_id)
                        await device.prepare_for_reconfiguration()
                if self._shutting_down:
                    raise DeviceReconfigurationError(
                        "Driver shutdown interrupted reconfiguration"
                    )
                if commit is not None:
                    saved = commit()
                    if inspect.iscoroutine(saved):
                        saved.close()
                    if saved is not True:
                        raise DeviceReconfigurationError(
                            "Could not commit replacement configuration"
                        )
                    committed = True
                for device_id in ids:
                    device = devices.get(device_id)
                    if device is None:
                        deferred.append(device_id)
                        continue
                    try:
                        if self._device_instances.get(device_id) is not device:
                            raise ValueError("Device was removed")
                        configuration = manager.get(device_id)
                        if configuration is None:
                            raise ValueError("Configuration was removed")
                        await device.apply_configuration(configuration)
                        if self._device_instances.get(device_id) is not device:
                            deferred.append(device_id)
                            continue
                        if device.identifier != device_id:
                            raise ValueError("Device identifier changed")
                        applied.append(device_id)
                    except Exception:
                        if self._device_instances.get(device_id) is device:
                            failed.append(device_id)
                        else:
                            deferred.append(device_id)
            except Exception:
                error = DeviceReconfigurationError(
                    "Could not prepare or commit device reconfiguration"
                )
            finally:
                if error is not None:
                    failed.extend(previously_blocked)
                # A failed apply hook must not reconnect a partially rebuilt client.
                self._reconfiguring_devices.difference_update(set(ids) - set(failed))
                if restart and not suspended and not self._shutting_down:
                    self._resume_subscriptions()
                    for device_id in attempted:
                        if (
                            device_id not in failed
                            and self._device_instances.get(device_id)
                            is devices[device_id]
                        ):
                            connections[device_id] = self._start_subscription_work(
                                self._connect_device(devices[device_id])
                            )
                elif restart:
                    deferred.extend(
                        device_id for device_id in attempted if device_id not in failed
                    )
        # Wait outside the lifecycle lock so standby/shutdown can cancel connects.
        connected: list[str] = []
        for device_id, task in connections.items():
            try:
                if await asyncio.shield(task):
                    connected.append(device_id)
                else:
                    failed.append(device_id)
            except asyncio.CancelledError:
                current = asyncio.current_task()
                if current is not None and current.cancelling():
                    raise
                deferred.append(device_id)
            except Exception:
                failed.append(device_id)
        if error is not None:
            raise error
        return DeviceReconfigurationResult(
            committed,
            tuple(applied),
            tuple(connected),
            tuple(dict.fromkeys(deferred)),
            tuple(dict.fromkeys(failed)),
        )

    def add_configured_device(
        self, device_config: ConfigT, connect: bool = True
    ) -> None:
        """
        Add and configure a device (non-blocking).

        This method adds a device to the configured devices list and registers
        its available entities. If connect=True, it will start a background
        connection task (non-blocking).

        Use this for normal device addition where you don't need to wait for
        connection to complete. For hub-based integrations that need to wait
        for connection before registering entities, use async_add_configured_device().

        :param device_config: Device configuration
        :param connect: Whether to initiate connection immediately (as background task)
        """
        device = self._add_device_instance(device_config)

        if connect:
            # start background connection task (non-blocking)
            self._start_subscription_work(self._connect_device(device))

        self.register_available_entities(device_config, device)

    async def async_add_configured_device(self, device_config: ConfigT) -> bool:
        """
        Add and configure a device, waiting for connection to complete (async).

        This method is designed for hub-based integrations where you need to:
        1. Add the device
        2. Wait for connection to establish
        3. Register entities (which may be populated from the hub during connection)

        Use this when require_connection_before_registry=True or when you need
        to ensure the device is connected before proceeding.

        :param device_config: Device configuration
        :return: True if device was added and connected successfully, False otherwise
        """
        device = self._add_device_instance(device_config)
        device_id = self.get_device_id(device_config)

        # Always connect and wait for completion
        _LOG.debug("Connecting to device %s", device_id)
        if not await self._connect_device(device):
            _LOG.error("Failed to connect to device %s", device_id)
            return False

        if (
            self._subscriptions_suspended
            or self._device_instances.get(device_id) is not device
        ):
            return False

        # Register entities after successful connection
        # For hub-based integrations, this allows the device to populate
        # its entity list during connection
        await self.async_register_available_entities(device_config, device)
        return True

    def setup_device_event_handlers(self, device: DeviceT) -> None:
        """
        Attach event handlers to device.

        Override this method to add custom event handlers. Call super() first
        to register the default handlers, then add your custom ones.

        :param device: Device instance
        """
        device.events.on(DeviceEvents.CONNECTED, self.on_device_connected)
        device.events.on(DeviceEvents.DISCONNECTED, self.on_device_disconnected)
        device.events.on(DeviceEvents.ERROR, self.on_device_connection_error)
        device.events.on(DeviceEvents.UPDATE, self.on_device_update)
        if self._command_dispatcher is not None:

            def connecting(*_args: Any) -> None:
                self._command_connecting[device.identifier] = device

            def finished(*_args: Any) -> None:
                if self._command_connecting.get(device.identifier) is device:
                    self._command_connecting.pop(device.identifier)

            device.events.on(DeviceEvents.CONNECTING, connecting)
            device.events.on(DeviceEvents.CONNECTED, finished)
            device.events.on(DeviceEvents.DISCONNECTED, finished)
            device.events.on(DeviceEvents.ERROR, finished)

    def resolve_command_device(self, entity: Entity) -> DeviceT | None:
        """Resolve command ownership; override for nonstandard or aggregate entities.

        Factory-created entities retain their registered device association.
        Dynamic entities use device_from_entity_id(). Unbound entities bypass
        buffering, allowing integration-wide actions to retain their semantics.
        """
        associated = self._command_entity_devices.get(entity.id)
        if (
            associated is not None
            and self._device_instances.get(associated.identifier) is associated
        ):
            return associated
        try:
            device_id = self.device_from_entity_id(entity.id)
        except ValueError:
            return None
        return self._device_instances.get(device_id) if device_id is not None else None

    async def dispatch_command(
        self,
        entity: Entity,
        cmd_id: str,
        params: dict[str, Any] | None,
        *,
        websocket: Any,
        call_next: CommandHandler,
    ) -> ucapi.StatusCodes:
        """Admit an entity command; usable by a future ucapi middleware adapter.

        The command deadline covers admission and readiness only. Once invoked,
        the existing handler owns execution, its response and transport timing.
        """
        if self._shutting_down:
            return ucapi.StatusCodes.SERVICE_UNAVAILABLE
        now = asyncio.get_running_loop().time()
        dispatcher = self._command_dispatcher
        device = (
            self.resolve_command_device(entity)
            if dispatcher is not None
            and self.should_buffer_command(entity, cmd_id, params)
            else None
        )
        context = CommandContext(
            entity_id=entity.id,
            cmd_id=cmd_id,
            params=params,
            websocket=websocket,
            device=device,
            received_at=now,
            deadline=now + dispatcher.policy.wait_timeout
            if dispatcher is not None
            else now,
        )
        if self._reconfiguring_devices:
            owner = device or self.resolve_command_device(entity)
            if owner is not None and owner.identifier in self._reconfiguring_devices:
                return ucapi.StatusCodes.SERVICE_UNAVAILABLE
        if dispatcher is None or device is None:
            return await call_next(context)
        if self._subscriptions_suspended:
            return ucapi.StatusCodes.SERVICE_UNAVAILABLE
        return await dispatcher.dispatch(context, call_next)

    def should_buffer_command(
        self, entity: Entity, cmd_id: str, params: dict[str, Any] | None
    ) -> bool:
        """Override to bypass ordering/readiness for an integration-specific action.

        For example, a wake action may need to execute before a transport exists.
        Bypassed commands run immediately and can overtake buffered commands.
        Voice sessions and commandless entities are excluded by default, including
        when a future middleware adapter calls dispatch_command() directly.
        """
        return entity.entity_type not in {
            EntityTypes.VOICE_ASSISTANT,
            EntityTypes.WEBVIEW,
            EntityTypes.SENSOR,
        }

    async def _prepare_command(self, context: CommandContext) -> bool:
        """Wait for complete startup without cancelling a shared connection."""
        if context.device is None:
            return False
        device = cast(DeviceT, context.device)
        changed = asyncio.Event()

        def signal(*_args: Any) -> None:
            changed.set()

        events = (DeviceEvents.CONNECTED, DeviceEvents.DISCONNECTED, DeviceEvents.ERROR)
        for event in events:
            device.events.on(event, signal)
        try:

            def valid() -> bool:
                return (
                    not self._subscriptions_suspended
                    and device.identifier not in self._reconfiguring_devices
                    and self._device_instances.get(device.identifier) is device
                    and self.api.available_entities.contains(context.entity_id)
                )

            if not valid():
                return False
            pending = self._device_connection_tasks.get(device.identifier)
            if pending is not None and pending[0] is device:
                if not await asyncio.shield(pending[1]):
                    return False
            elif (
                not device.is_connected
                and self._command_connecting.get(device.identifier) is not device
                and self._command_dispatcher is not None
                and self._command_dispatcher.policy.connect_on_command
            ):
                # Track startup separately from the request. A timed-out command
                # must not cancel a connection needed by other commands/clients.
                task = self._start_subscription_work(self._connect_device(device))
                if not await asyncio.shield(task):
                    return False

            while valid():
                if device.is_connected:
                    return True
                if self._command_connecting.get(device.identifier) is not device:
                    return False
                changed.clear()
                await changed.wait()
            return False
        finally:
            for event in events:
                # Device removal may have already removed all listeners.
                if signal in device.events.listeners(event):
                    device.events.remove_listener(event, signal)

    def _register_entity(self, entity: Entity, *, notify: bool) -> None:
        """Register a definition while retaining the configured entity's live state."""
        if self._command_dispatcher is None and isinstance(
            entity, CommandDispatchMixin
        ):
            entity._command_driver = None
        if self._command_dispatcher is not None:
            previous = self._command_entities.get(entity.id)
            if previous is not None and previous is not entity:
                self._command_dispatcher.cancel_entity(entity.id)
                if isinstance(previous, CommandDispatchMixin):
                    previous._command_driver = None
            self._command_entities[entity.id] = entity
            if isinstance(entity, CommandDispatchMixin):
                entity._command_driver = self
        if isinstance(entity, FrameworkEntity):
            entity._api = self.api  # type: ignore[misc]

        configured = self.api.configured_entities.get(entity.id)
        if configured is not None and configured is not entity:
            # Synchronize even when notify=False. Upstream otherwise does this
            # asynchronously through entity_available, leaving a stale definition
            # during synchronous registration and pending subscription refreshes.
            entity.attributes = {**entity.attributes, **configured.attributes}
            self.api.configured_entities.update(entity, notify=False)
            if entity.id in self._subscription_refresh_tasks:
                self._schedule_subscription_refresh(entity)

        if self.api.available_entities.contains(entity.id):
            self.api.available_entities.update(entity, notify=notify)
        else:
            self.api.available_entities.add(entity, notify=notify)
        self._complete_entity_subscription(entity.id)

    def add_entity(self, entity: Entity, *, notify: bool = True) -> None:
        """
        Add a single entity dynamically at runtime.

        Use this method when devices discover new sub-devices at runtime (e.g., a hub
        discovering a new light, or checking device capabilities after connection).
        The entity will be registered as available and can be added by users.

        This allows avoiding connection during initial registry for devices that:
        - Go into standby quickly (e.g., after 20 seconds)
        - Require connection to determine capabilities
        - Dynamically discover sub-devices

        Example usage in a device:
            async def on_new_light_discovered(self, light_data):
                new_light = MyLight(self.device_config, self, light_data)
                if self.driver:
                    self.driver.add_entity(new_light)

        :param entity: Entity instance to add
        :param notify: Notify capable Remotes of the new or updated definition.
                       Defaults to True; use False for silent bulk setup.
        """
        self._register_entity(entity, notify=notify)
        _LOG.info("Dynamically added entity: %s", entity.id)

    def update_entity(self, entity: Entity, *, notify: bool = True) -> bool:
        """Replace an existing available entity's complete definition.

        Use this for option changes such as a web view's URL, authentication
        headers or cookies. Pass the complete entity with the same identifier;
        this is not a partial options patch. Configured runtime attributes and
        pending subscriptions are preserved, and framework API references are set.

        :param entity: Updated entity definition with an existing available ID.
        :param notify: Emit entity_available to capable Remotes (default: True).
        :return: True if updated, False if the entity is not available.
                 A True result does not confirm receipt by a Remote.
        """
        if not self.api.available_entities.contains(entity.id):
            return False
        self._register_entity(entity, notify=notify)
        _LOG.info("Updated entity definition: %s", entity.id)
        return True

    def add_entities(
        self,
        entities: Entity | list[Entity] | Callable[[], Entity | list[Entity]],
        *,
        skip_existing: bool = True,
        notify: bool = True,
    ) -> list[Entity]:
        """
        Add entities dynamically, optionally skipping duplicates.

        This method is useful for dynamic entity creation, such as when a hub device
        discovers new sub-devices at runtime. You can pass entities directly or use
        a factory function that creates them.

        The keyword-only skip_existing parameter forces explicit, self-documenting code:
            driver.add_entities(entities, skip_existing=False)  # Clear intent

        Example usage in a device:
            # Add single entity directly
            added = self.driver.add_entities(
                MyLight(self.device_config, self, light_data)
            )

            # Add multiple entities directly
            added = self.driver.add_entities([
                MyLight(self.device_config, self, light)
                for light in self.discovered_lights
            ])

            # Add using factory function
            added = self.driver.add_entities(
                lambda: [
                    MyLight(self.device_config, self, light)
                    for light in self.discovered_lights
                ]
            )

            # Force add even if entities exist (replace existing)
            added = self.driver.add_entities(
                my_entities,
                skip_existing=False
            )

        :param entities: Entity, list of Entities, or Callable that returns Entity or list of Entities
        :param skip_existing: If True (default), skip entities that already exist in
                             available_entities. If False, add all entities
                             (updating existing definitions in place).
        :param notify: Notify capable Remotes of each added or updated definition.
        :return: List of entities that were actually added
        """
        # Handle callable (factory function)
        if callable(entities):
            result = entities()
        else:
            result = entities

        # Normalize to list
        entity_list = result if isinstance(result, list) else [result]

        added_entities = []

        for entity in entity_list:
            # Check if entity already exists (if skip_existing is True)
            if skip_existing:
                if self.api.available_entities.contains(entity.id):
                    _LOG.debug(
                        "Entity %s already exists, skipping (skip_existing=True)",
                        entity.id,
                    )
                    continue

            self.add_entity(entity, notify=notify)
            added_entities.append(entity)

        if added_entities:
            _LOG.info(
                "Added %d new entities (skipped %d existing)",
                len(added_entities),
                len(entity_list) - len(added_entities),
            )

        return added_entities

    def filter_entities_by_type(
        self,
        entity_type: EntityTypes | str,
        source: EntitySource | str = EntitySource.ALL,
    ) -> list[Entity]:
        """
        Filter entities by entity type.

        Useful for devices to find entities of a specific type (e.g., all sensors,
        all lights). Can filter from available entities, configured entities, or both.

        Example usage in a device:
            # Get all sensor entities
            sensors = self.driver.filter_entities_by_type(EntityTypes.SENSOR)
            for sensor in sensors:
                print(f"Sensor: {sensor.id}, State: {sensor.attributes.get('state')}")

            # Get only configured light entities using enum
            lights = self.driver.filter_entities_by_type(
                "light",
                source=EntitySource.CONFIGURED
            )

            # Get available media player entities using string
            players = self.driver.filter_entities_by_type(
                EntityTypes.MEDIA_PLAYER,
                source="available"
            )

        :param entity_type: Entity type to filter by (EntityTypes enum or string)
        :param source: Which entity collection to filter (EntitySource enum or string):
                      EntitySource.ALL or "all" (default) - both available and configured
                      EntitySource.AVAILABLE or "available" - only available entities
                      EntitySource.CONFIGURED or "configured" - only configured entities
        :return: List of Entity objects matching the entity_type
        :raises ValueError: If source is not valid
        """
        # Normalize entity_type to string
        type_str = (
            entity_type.value if isinstance(entity_type, EntityTypes) else entity_type
        )

        # Normalize source to string
        source_str = source.value if isinstance(source, EntitySource) else source

        # Validate source parameter
        if source_str not in ("all", "available", "configured"):
            raise ValueError(
                f"Invalid source '{source_str}'. Must be 'all', 'available', or 'configured', "
                f"or use EntitySource enum (ALL, AVAILABLE, CONFIGURED)"
            )

        filtered_entities = []
        seen_entity_ids = set()

        # Filter available entities
        if source_str in ("all", "available"):
            for entity_dict in self.api.available_entities.get_all():
                if entity_dict.get("entity_type") == type_str:
                    entity_id = entity_dict["entity_id"]
                    entity = self.api.available_entities.get(entity_id)
                    if entity:
                        filtered_entities.append(entity)
                        seen_entity_ids.add(entity_id)

        # Filter configured entities (avoid duplicates if source="all")
        if source_str in ("all", "configured"):
            for entity_dict in self.api.configured_entities.get_all():
                if entity_dict.get("entity_type") == type_str:
                    entity_id = entity_dict["entity_id"]
                    if entity_id not in seen_entity_ids:
                        entity = self.api.configured_entities.get(entity_id)
                        if entity:
                            filtered_entities.append(entity)

        return filtered_entities

    def get_entity_by_id(
        self,
        entity_id: str | None = None,
        source: EntitySource | str = EntitySource.ALL,
        *,
        entity_type: EntityTypes | str | None = None,
        device_id: str | None = None,
        sub_device_id: str | None = None,
    ) -> Entity | None:
        """
        Get a specific entity by its full ID or by its component parts.

        Accepts either a full ``entity_id`` string **or** the keyword components
        ``entity_type``, ``device_id``, and ``sub_device_id``, which are passed
        directly to the module-level :func:`create_entity_id` to construct the
        lookup key. All three components are required when ``entity_id`` is omitted.

        Example usage::

            # Full entity ID (original form — unchanged)
            entity = driver.get_entity_by_id("light.living_room.main")

            # Component parts — avoids a separate create_entity_id call
            entity = driver.get_entity_by_id(
                entity_type=EntityTypes.LIGHT,
                device_id="living_room",
                sub_device_id="main",
            )

            # No sub-device
            entity = driver.get_entity_by_id(
                entity_type=EntityTypes.MEDIA_PLAYER,
                device_id="receiver_abc",
            )

            # Restrict search scope
            entity = driver.get_entity_by_id(
                "sensor.bedroom.temp",
                source=EntitySource.CONFIGURED,
            )

        :param entity_id: Full entity identifier string. When provided, the
                         component kwargs are ignored.
        :param source: Which collection(s) to search (``EntitySource`` enum or string):
                      ``ALL`` (default), ``AVAILABLE``, or ``CONFIGURED``.
        :param entity_type: Entity type. Required when ``entity_id`` is ``None``.
        :param device_id: Device identifier. Required when ``entity_id`` is ``None``.
        :param sub_device_id: Optional sub-device identifier.
        :return: Entity object if found, ``None`` otherwise.
        :raises ValueError: If ``source`` is invalid, or if ``entity_type`` or
                            ``device_id`` are missing when ``entity_id`` is not provided.
        """
        # Build entity_id from components when not supplied directly
        if entity_id is None:
            if entity_type is None or device_id is None:
                raise ValueError(
                    "entity_type and device_id are both required when entity_id is not provided."
                )
            entity_id = create_entity_id(entity_type, device_id, sub_device_id)

        # Normalize source to string
        source_str = source.value if isinstance(source, EntitySource) else source

        # Validate source parameter
        if source_str not in ("all", "available", "configured"):
            raise ValueError(
                f"Invalid source '{source_str}'. Must be 'all', 'available', or 'configured', "
                f"or use EntitySource enum (ALL, AVAILABLE, CONFIGURED)"
            )

        # Search in configured entities first (if applicable)
        if source_str in ("all", "configured"):
            entity = self.api.configured_entities.get(entity_id)
            if entity:
                return entity

        # Search in available entities (if not found or if source is available/all)
        if source_str in ("all", "available"):
            entity = self.api.available_entities.get(entity_id)
            if entity:
                return entity

        return None

    def register_available_entities(
        self, device_config: ConfigT, device: DeviceT
    ) -> None:
        """
        Register available entities for a device.

        Override this method to customize entity registration logic. Call super()
        to use the default implementation that calls create_entities().

        :param device_config: Device configuration
        :param device: Device instance
        """
        device_id = self.get_device_id(device_config)
        _LOG.info("Registering available entities for %s", device_id)

        entities = self.create_entities(device_config, device)

        for entity in entities:
            # No clients are connected during startup. Later registration (e.g.
            # hub discovery or reconnect) must publish new and changed definitions.
            if self._command_dispatcher is not None:
                self._command_entity_devices[entity.id] = device
            self._register_entity(entity, notify=bool(self.api.client_count))

    async def async_register_available_entities(
        self, device_config: ConfigT, device: DeviceT
    ) -> None:
        """
        Register available entities for a device (async version).

        **For hub-based integrations** (require_connection_before_registry=True):

        With the factory function pattern in entity_classes, you typically don't need to
        override this method. Instead, use factory functions that access device data:

        Example (recommended approach):
            # In main function:
            driver = BaseIntegrationDriver(
                device_class=MyHub,
                entity_classes=[
                    lambda cfg, dev: [
                        MyLight(cfg, dev, light)
                        for light in dev.lights  # Populated during connection
                    ],
                    lambda cfg, dev: [
                        MyScene(cfg, dev, scene)
                        for scene in dev.scenes  # Populated during connection
                    ]
                ],
                require_connection_before_registry=True
            )

        Override this method only if you need custom entity registration logic that
        can't be expressed in factory functions (rare cases).

        Default implementation: calls register_available_entities() which uses
        create_entities() with your factory functions.

        :param device_config: Device configuration
        :param device: Device instance
        """
        self.register_available_entities(device_config, device)

    def _add_device_instance(self, device_config: ConfigT) -> DeviceT:
        """
        Add a device instance without connecting or registering entities.

        This is a low-level helper used by hub-based integrations that need
        to add a device, connect, and then register entities in sequence.

        :param device_config: Device configuration
        :return: The created device instance
        """
        if self._shutting_down:
            raise RuntimeError("Cannot add devices after driver shutdown")
        device_id = self.get_device_id(device_config)

        if device_id in self._device_instances:
            _LOG.debug(
                "Device %s already exists, returning existing instance", device_id
            )
            return self._device_instances[device_id]

        _LOG.info(
            "Adding device instance: %s (%s)",
            device_id,
            self.get_device_name(device_config),
        )
        device = self._device_class(
            device_config,
            loop=self._loop,
            config_manager=self._config_manager,
            driver=self,
        )
        self.setup_device_event_handlers(device)
        self._device_instances[device_id] = device

        return device

    # ========================================================================
    # Device Event Handlers (can be overridden)
    # ========================================================================

    async def on_device_connected(self, device_id: str) -> None:
        """
        Handle device connection.

        Sets integration device state to CONNECTED and refreshes state for legacy-pattern
        entities. Coordinator-pattern entities (those with ``sync_state()`` overridden)
        are skipped here — they receive state via ``push_update()`` emitted by the
        device's own ``connect()`` implementation, avoiding a redundant double-sync.

        :param device_id: Device identifier
        """
        if self._shutting_down:
            return
        _LOG.debug("Device connected: %s", device_id)

        if self._subscriptions_suspended:
            async with self._remote_lifecycle_lock:
                if self._subscriptions_suspended:
                    device = self._device_instances.get(device_id)
                    if device is not None:
                        await device.disconnect()
                    return

        await self._start_subscription_work(self._handle_device_connected(device_id))

    async def _handle_device_connected(self, device_id: str) -> None:
        """Keep discovery and connection-triggered refresh cancellable too."""
        if self._subscriptions_suspended or device_id in self._reconfiguring_devices:
            return

        device = self._device_instances.get(device_id)
        if device is None:
            _LOG.warning("Device %s is not configured", device_id)
            return

        # The Remote connect handler may already have announced availability.
        # ucapi broadcasts even unchanged states; keep refreshing entities below.
        if self.api.device_state != ucapi.DeviceStates.CONNECTED:
            await self.api.set_device_state(ucapi.DeviceStates.CONNECTED)

        if self._device_instances.get(device_id) is not device:
            return
        if (
            device.is_connected
            and self._require_connection_before_registry
            and any(
                self.device_from_entity_id(entity_id) == device_id
                and not self.api.available_entities.contains(entity_id)
                for entity_id in self._entity_subscriptions
            )
        ):
            await self.async_register_available_entities(device.device_config, device)
            if self._device_instances.get(device_id) is not device:
                return
        self._complete_pending_subscriptions()

        for entity_id in self.get_entity_ids_for_device(device_id):
            if entity_id in self._subscription_refresh_tasks:
                continue
            configured_entity = self.api.configured_entities.get(entity_id)
            if isinstance(configured_entity, FrameworkEntity) and (
                type(configured_entity).sync_state is not FrameworkEntity.sync_state
            ):
                # Coordinator pattern: entity syncs via push_update() from device.connect()
                continue
            await self.refresh_entity_state(entity_id)

    async def on_device_disconnected(self, device_id: str) -> None:
        """
        Handle device disconnection.

        Sets device-dependent entity states to UNAVAILABLE when device disconnects.
        Web views remain available independently of the driver connection.

        :param device_id: Device identifier
        """
        _LOG.debug("Device disconnected: %s", device_id)

        for entity_id in self.get_entity_ids_for_device(device_id):
            configured_entity = self.api.configured_entities.get(entity_id)
            if configured_entity is None:
                continue

            # Update STATE attribute for the appropriate entity type
            match configured_entity.entity_type:
                case EntityTypes.BUTTON:
                    self.api.configured_entities.update_attributes(
                        entity_id,
                        {button.Attributes.STATE: media_player.States.UNAVAILABLE},
                    )
                case EntityTypes.CLIMATE:
                    self.api.configured_entities.update_attributes(
                        entity_id,
                        {climate.Attributes.STATE: media_player.States.UNAVAILABLE},
                    )
                case EntityTypes.COVER:
                    self.api.configured_entities.update_attributes(
                        entity_id,
                        {cover.Attributes.STATE: media_player.States.UNAVAILABLE},
                    )
                case EntityTypes.IR_EMITTER:
                    self.api.configured_entities.update_attributes(
                        entity_id,
                        {ir_emitter.Attributes.STATE: media_player.States.UNAVAILABLE},
                    )
                case EntityTypes.LIGHT:
                    self.api.configured_entities.update_attributes(
                        entity_id,
                        {light.Attributes.STATE: media_player.States.UNAVAILABLE},
                    )
                case EntityTypes.MEDIA_PLAYER:
                    self.api.configured_entities.update_attributes(
                        entity_id,
                        {
                            media_player.Attributes.STATE: media_player.States.UNAVAILABLE
                        },
                    )
                case EntityTypes.REMOTE:
                    self.api.configured_entities.update_attributes(
                        entity_id,
                        {remote.Attributes.STATE: media_player.States.UNAVAILABLE},
                    )
                case EntityTypes.SELECT:
                    self.api.configured_entities.update_attributes(
                        entity_id,
                        {select.Attributes.STATE: media_player.States.UNAVAILABLE},
                    )
                case EntityTypes.NUMBER:
                    self.api.configured_entities.update_attributes(
                        entity_id,
                        {number.Attributes.STATE: number.States.UNAVAILABLE},
                    )
                case EntityTypes.SENSOR:
                    self.api.configured_entities.update_attributes(
                        entity_id,
                        {sensor.Attributes.STATE: media_player.States.UNAVAILABLE},
                    )
                case EntityTypes.SWITCH:
                    self.api.configured_entities.update_attributes(
                        entity_id,
                        {switch.Attributes.STATE: media_player.States.UNAVAILABLE},
                    )
                case EntityTypes.VOICE_ASSISTANT:
                    self.api.configured_entities.update_attributes(
                        entity_id,
                        {
                            voice_assistant.Attributes.STATE: media_player.States.UNAVAILABLE
                        },
                    )

    async def on_device_connection_error(self, device_id: str, message: str) -> None:
        """
        Handle device connection error.

        Sets device-dependent entity states to UNAVAILABLE when connection fails.
        Web views remain available independently of the driver connection.

        :param device_id: Device identifier
        :param message: Error message
        """
        _LOG.error("[%s] Connection error: %s", device_id, message)

        for entity_id in self.get_entity_ids_for_device(device_id):
            configured_entity = self.api.configured_entities.get(entity_id)
            if configured_entity is None:
                continue

            # Update STATE attribute for the appropriate entity type
            match configured_entity.entity_type:
                case EntityTypes.BUTTON:
                    self.api.configured_entities.update_attributes(
                        entity_id,
                        {button.Attributes.STATE: media_player.States.UNAVAILABLE},
                    )
                case EntityTypes.CLIMATE:
                    self.api.configured_entities.update_attributes(
                        entity_id,
                        {climate.Attributes.STATE: media_player.States.UNAVAILABLE},
                    )
                case EntityTypes.COVER:
                    self.api.configured_entities.update_attributes(
                        entity_id,
                        {cover.Attributes.STATE: media_player.States.UNAVAILABLE},
                    )
                case EntityTypes.IR_EMITTER:
                    self.api.configured_entities.update_attributes(
                        entity_id,
                        {ir_emitter.Attributes.STATE: media_player.States.UNAVAILABLE},
                    )
                case EntityTypes.LIGHT:
                    self.api.configured_entities.update_attributes(
                        entity_id,
                        {light.Attributes.STATE: media_player.States.UNAVAILABLE},
                    )
                case EntityTypes.MEDIA_PLAYER:
                    self.api.configured_entities.update_attributes(
                        entity_id,
                        {
                            media_player.Attributes.STATE: media_player.States.UNAVAILABLE
                        },
                    )
                case EntityTypes.REMOTE:
                    self.api.configured_entities.update_attributes(
                        entity_id,
                        {remote.Attributes.STATE: media_player.States.UNAVAILABLE},
                    )
                case EntityTypes.SELECT:
                    self.api.configured_entities.update_attributes(
                        entity_id,
                        {select.Attributes.STATE: media_player.States.UNAVAILABLE},
                    )
                case EntityTypes.NUMBER:
                    self.api.configured_entities.update_attributes(
                        entity_id,
                        {number.Attributes.STATE: number.States.UNAVAILABLE},
                    )
                case EntityTypes.SENSOR:
                    self.api.configured_entities.update_attributes(
                        entity_id,
                        {sensor.Attributes.STATE: media_player.States.UNAVAILABLE},
                    )
                case EntityTypes.SWITCH:
                    self.api.configured_entities.update_attributes(
                        entity_id,
                        {switch.Attributes.STATE: media_player.States.UNAVAILABLE},
                    )
                case EntityTypes.VOICE_ASSISTANT:
                    self.api.configured_entities.update_attributes(
                        entity_id,
                        {
                            voice_assistant.Attributes.STATE: media_player.States.UNAVAILABLE
                        },
                    )

    async def on_device_update(
        self,
        entity_id: str | None = None,
        update: dict[str, Any] | None = None,
        clear_media_when_off: bool = True,
    ) -> None:
        """
        Handle device state updates.

        This handler is wired to ``DeviceEvents.UPDATE`` and supports two patterns:

        **Coordinator pattern** (recommended):
        Entities that override ``sync_state()`` and call ``subscribe_to_device()``
        manage their own state. The device simply emits ``DeviceEvents.UPDATE`` with
        no arguments — ``entity_id`` and ``update`` are ignored, and this handler
        returns immediately without doing any work.

        **Legacy / attribute-routing pattern**:
        The device emits ``DeviceEvents.UPDATE`` with an ``entity_id`` and an
        ``update`` dict of raw attribute values. This handler extracts the
        entity-type-specific attributes and pushes them to the Remote. Override
        this method to customise the attribute routing or state mapping.

        :param entity_id: Entity identifier. Required for the legacy pattern; omit
                          (or pass ``None``) when using the coordinator pattern.
        :param update: Dictionary of raw attribute values to apply. Required for the
                       legacy pattern; omit (or pass ``None``) when using the
                       coordinator pattern.
        :param clear_media_when_off: Legacy pattern only. If ``True``, clears all
                                     media player attributes when the state transitions
                                     to ``OFF``. Has no effect in the coordinator pattern.
        """
        if entity_id is None:
            # Coordinator pattern: entities handle their own updates via sync_state().
            return

        if update is None:
            _LOG.warning("[%s] Received None update, skipping", entity_id)
            return

        # Process update for each entity belonging to this device
        configured_entity = self.api.configured_entities.get(entity_id)
        if configured_entity is None:
            # Try available entities if not in configured
            configured_entity = self.api.available_entities.get(entity_id)
            if configured_entity is None:
                _LOG.debug(
                    "[%s] Entity not found in configured or available entities, skipping",
                    entity_id,
                )
                return

        _LOG.debug("[%s] Device update: %s", entity_id, update)

        # Check if this entity inherits from our framework Entity ABC
        # If so, use its custom methods for state mapping and attribute updates
        has_custom_behavior = isinstance(configured_entity, FrameworkEntity)
        framework_entity = (
            cast(FrameworkEntity, configured_entity) if has_custom_behavior else None
        )

        # Short-circuit: if entity has overridden sync_state(), it manages its own state
        # via subscribe_to_device(). Skip attribute routing to avoid double execution.
        if (
            framework_entity
            and type(framework_entity).sync_state is not FrameworkEntity.sync_state
        ):
            return

        attributes: dict[str, Any] = {}

        match configured_entity.entity_type:
            case EntityTypes.BUTTON:
                # Button entities: STATE
                if button.Attributes.STATE.value in update:
                    state_value = update[button.Attributes.STATE.value]
                    if has_custom_behavior and framework_entity:
                        state = framework_entity.map_entity_states(state_value)
                    else:
                        state = self.map_device_state(state_value)
                    attributes[button.Attributes.STATE] = state

            case EntityTypes.CLIMATE:
                # Climate entities: STATE, CURRENT_TEMPERATURE, TARGET_TEMPERATURE,
                # TARGET_TEMPERATURE_HIGH, TARGET_TEMPERATURE_LOW, FAN_MODE
                for attr in [
                    climate.Attributes.STATE,
                    climate.Attributes.CURRENT_TEMPERATURE,
                    climate.Attributes.TARGET_TEMPERATURE,
                    climate.Attributes.TARGET_TEMPERATURE_HIGH,
                    climate.Attributes.TARGET_TEMPERATURE_LOW,
                    climate.Attributes.FAN_MODE,
                ]:
                    if attr.value in update:
                        value = update[attr.value]
                        # Apply state mapping for STATE attribute
                        if attr == climate.Attributes.STATE:
                            if has_custom_behavior and framework_entity:
                                value = framework_entity.map_entity_states(value)
                            else:
                                value = self.map_device_state(value)
                        attributes[attr] = value

            case EntityTypes.COVER:
                # Cover entities: STATE, POSITION, TILT_POSITION
                for attr in [
                    cover.Attributes.STATE,
                    cover.Attributes.POSITION,
                    cover.Attributes.TILT_POSITION,
                ]:
                    if attr.value in update:
                        value = update[attr.value]
                        # Apply state mapping for STATE attribute
                        if attr == cover.Attributes.STATE:
                            if has_custom_behavior and framework_entity:
                                value = framework_entity.map_entity_states(value)
                            else:
                                value = self.map_device_state(value)
                        attributes[attr] = value

            case EntityTypes.IR_EMITTER:
                if ir_emitter.Attributes.STATE.value in update:
                    state_value = update[ir_emitter.Attributes.STATE.value]
                    if has_custom_behavior and framework_entity:
                        state = framework_entity.map_entity_states(state_value)
                    else:
                        state = self.map_device_state(state_value)
                    attributes[ir_emitter.Attributes.STATE] = state

            case EntityTypes.LIGHT:
                # Light entities: STATE, HUE, SATURATION, BRIGHTNESS, COLOR_TEMPERATURE
                for attr in [
                    light.Attributes.STATE,
                    light.Attributes.HUE,
                    light.Attributes.SATURATION,
                    light.Attributes.BRIGHTNESS,
                    light.Attributes.COLOR_TEMPERATURE,
                ]:
                    if attr.value in update:
                        value = update[attr.value]
                        # Apply state mapping for STATE attribute
                        if attr == light.Attributes.STATE:
                            if has_custom_behavior and framework_entity:
                                value = framework_entity.map_entity_states(value)
                            else:
                                value = self.map_device_state(value)
                        attributes[attr] = value

            case EntityTypes.MEDIA_PLAYER:
                # Media player entities: STATE, VOLUME, MUTED, MEDIA_DURATION,
                # MEDIA_POSITION, MEDIA_TYPE, MEDIA_IMAGE_URL, MEDIA_TITLE,
                # MEDIA_ARTIST, MEDIA_ALBUM, REPEAT, SHUFFLE, SOURCE, SOURCE_LIST,
                # SOUND_MODE, SOUND_MODE_LIST

                # Check if state is being updated and is OFF
                state_value = None
                if media_player.Attributes.STATE.value in update:
                    raw_state = update[media_player.Attributes.STATE.value]
                    if has_custom_behavior and framework_entity:
                        state_value = framework_entity.map_entity_states(raw_state)
                    else:
                        state_value = self.map_device_state(raw_state)
                    attributes[media_player.Attributes.STATE] = state_value

                # If clear_media_when_off is True and state is OFF, clear all media attributes
                if clear_media_when_off and state_value == media_player.States.OFF:
                    # Clear all media-related attributes (use empty strings for string fields, 0 for numbers)
                    attributes[media_player.Attributes.MEDIA_DURATION] = 0
                    attributes[media_player.Attributes.MEDIA_POSITION] = 0
                    attributes[media_player.Attributes.MEDIA_TYPE] = ""
                    attributes[media_player.Attributes.MEDIA_IMAGE_URL] = ""
                    attributes[media_player.Attributes.MEDIA_TITLE] = ""
                    attributes[media_player.Attributes.MEDIA_ARTIST] = ""
                    attributes[media_player.Attributes.MEDIA_ALBUM] = ""
                    attributes[media_player.Attributes.SOURCE] = ""
                    attributes[media_player.Attributes.SOUND_MODE] = ""
                else:
                    # Process remaining attributes normally
                    for attr in [
                        media_player.Attributes.VOLUME,
                        media_player.Attributes.MUTED,
                        media_player.Attributes.MEDIA_DURATION,
                        media_player.Attributes.MEDIA_POSITION,
                        media_player.Attributes.MEDIA_POSITION_UPDATED_AT,
                        media_player.Attributes.MEDIA_TYPE,
                        media_player.Attributes.MEDIA_IMAGE_URL,
                        media_player.Attributes.MEDIA_TITLE,
                        media_player.Attributes.MEDIA_ARTIST,
                        media_player.Attributes.MEDIA_ALBUM,
                        media_player.Attributes.REPEAT,
                        media_player.Attributes.SHUFFLE,
                        media_player.Attributes.SOURCE,
                        media_player.Attributes.SOURCE_LIST,
                        media_player.Attributes.SOUND_MODE,
                        media_player.Attributes.SOUND_MODE_LIST,
                    ]:
                        if attr.value in update:
                            attributes[attr] = update[attr.value]

            case EntityTypes.REMOTE:
                # Remote entities: STATE
                if remote.Attributes.STATE.value in update:
                    state_value = update[remote.Attributes.STATE.value]
                    if has_custom_behavior and framework_entity:
                        state = framework_entity.map_entity_states(state_value)
                    else:
                        state = self.map_device_state(state_value)
                    attributes[remote.Attributes.STATE] = state

            case EntityTypes.SELECT:
                # Select entities: STATE, CURRENT_OPTION, OPTIONS
                for attr in [
                    select.Attributes.STATE,
                    select.Attributes.CURRENT_OPTION,
                    select.Attributes.OPTIONS,
                ]:
                    if attr.value in update:
                        value = update[attr.value]
                        # Apply state mapping for STATE attribute
                        if attr == select.Attributes.STATE:
                            if has_custom_behavior and framework_entity:
                                value = framework_entity.map_entity_states(value)
                            else:
                                value = self.map_device_state(value)
                        attributes[attr] = value

            case EntityTypes.NUMBER:
                for attr in [number.Attributes.STATE, number.Attributes.VALUE]:
                    if attr.value in update:
                        value = update[attr.value]
                        if attr == number.Attributes.STATE:
                            if framework_entity:
                                value = framework_entity.map_entity_states(value)
                            else:
                                value = self.map_device_state(value)
                        attributes[attr] = value

            case EntityTypes.SENSOR:
                # Sensor entities: STATE, VALUE, UNIT
                for attr in [
                    sensor.Attributes.STATE,
                    sensor.Attributes.VALUE,
                    sensor.Attributes.UNIT,
                ]:
                    if attr.value in update:
                        value = update[attr.value]
                        # Apply state mapping for STATE attribute
                        if attr == sensor.Attributes.STATE:
                            if has_custom_behavior and framework_entity:
                                value = framework_entity.map_entity_states(value)
                            else:
                                value = self.map_device_state(value)
                        attributes[attr] = value

            case EntityTypes.SWITCH:
                # Switch entities: STATE
                if switch.Attributes.STATE.value in update:
                    state_value = update[switch.Attributes.STATE.value]
                    if has_custom_behavior and framework_entity:
                        state = framework_entity.map_entity_states(state_value)
                    else:
                        state = self.map_device_state(state_value)
                    attributes[switch.Attributes.STATE] = state

            case EntityTypes.VOICE_ASSISTANT:
                # Voice Assistant entities: STATE
                if voice_assistant.Attributes.STATE.value in update:
                    state_value = update[voice_assistant.Attributes.STATE.value]
                    if has_custom_behavior and framework_entity:
                        state = framework_entity.map_entity_states(state_value)
                    else:
                        state = self.map_device_state(state_value)
                    attributes[voice_assistant.Attributes.STATE] = state

            case EntityTypes.WEBVIEW:
                value = update.get(webview.Attributes.STATE)
                if value is not None:
                    if framework_entity:
                        value = framework_entity.map_entity_states(value)
                    attributes[webview.Attributes.STATE] = map_state_to_webview(value)

            case _:
                # Unknown entity type - log warning
                _LOG.warning(
                    "[%s] Unknown entity type: %s for entity %s",
                    entity_id,
                    configured_entity.entity_type,
                    entity_id,
                )

        # Update entity attributes if any were found
        if attributes:
            if self.api.configured_entities.contains(entity_id):
                if has_custom_behavior and framework_entity:
                    # Use framework entity's update method which handles filtering
                    framework_entity.update_attributes(attributes)
                else:
                    # Use direct API update for standard entities
                    self.api.configured_entities.update_attributes(
                        entity_id, attributes
                    )
            elif self.api.available_entities.contains(entity_id):
                if has_custom_behavior and framework_entity:
                    # Use framework entity's update method which handles filtering
                    framework_entity.update_attributes(attributes)
                else:
                    # Use direct API update for standard entities
                    self.api.available_entities.update_attributes(entity_id, attributes)
            _LOG.debug(
                "[%s] Updated entity %s with attributes: %s",
                entity_id,
                entity_id,
                attributes,
            )

    def get_device_config(self, device_id: str) -> ConfigT | None:
        """
        Get device configuration for the given device ID.

        Default implementation: checks _device_instances first, then falls
        back to self._config_manager.get() if config manager is available.
        Override this if your integration uses a different config structure.

        :param device_id: Device identifier
        :return: Device configuration or None
        """
        # First check if device is already configured
        device = self._device_instances.get(device_id)
        if device:
            return device.device_config

        # Fall back to stored configuration if available
        if self._config_manager and hasattr(self._config_manager, "get"):
            return self._config_manager.get(device_id)

        return None

    def get_device_id(self, device_config: ConfigT) -> str:
        """
        Extract device ID from device configuration.

        Default implementation: tries common attribute names (identifier, id, device_id).
        Override this if your config uses a different attribute name.

        :param device_config: Device configuration
        :return: Device identifier
        :raises AttributeError: If no valid ID attribute is found
        """
        value = _get_first_valid_attr(device_config, *_DEVICE_ID_ATTRIBUTES)
        if value:
            return value

        raise AttributeError(
            f"Device config {type(device_config).__name__} has no 'identifier', 'id', or 'device_id' attribute. "
            f"Override get_device_id() to specify which attribute to use."
        )

    def get_device_name(self, device_config: ConfigT) -> str:
        """
        Extract device name from device configuration.

        Default implementation: tries common attribute names (name, friendly_name, device_name).
        Override this if your config uses a different attribute name.

        :param device_config: Device configuration
        :return: Device name
        :raises AttributeError: If no valid name attribute is found
        """
        value = _get_first_valid_attr(device_config, *_DEVICE_NAME_ATTRIBUTES)
        if value:
            return value

        raise AttributeError(
            f"Device config {type(device_config).__name__} has no 'name', 'friendly_name', or 'device_name' attribute. "
            f"Override get_device_name() to specify which attribute to use."
        )

    def get_device_address(self, device_config: ConfigT) -> str:
        """
        Extract device address from device configuration.

        Default implementation: tries common attribute names (address, host_address, ip_address, device_address, host).
        Override this if your config uses a different attribute name.

        :param device_config: Device configuration
        :return: Device address
        :raises AttributeError: If no valid address attribute is found
        """
        value = _get_first_valid_attr(device_config, *_DEVICE_ADDRESS_ATTRIBUTES)
        if value:
            return value

        raise AttributeError(
            f"Device config {type(device_config).__name__} has no 'address', 'host_address', 'ip_address', 'device_address', or 'host' attribute. "
            f"Override get_device_address() to specify which attribute to use."
        )

    def create_entities(self, device_config: ConfigT, device: DeviceT) -> list[Entity]:
        """
        Create entity instances for a device.

        DEFAULT IMPLEMENTATION: Creates one instance per entity class/factory passed to __init__.
        Supports both entity classes and factory functions:
        - Classes are called as: entity_class(device_config, device)
        - Factories are called as: factory(device_config, device) and can return Entity | list[Entity]

        After entity creation, the framework automatically sets entity._api = self.api for
        entities that inherit from the framework Entity ABC. This gives entities access to
        the API without requiring it as a constructor parameter.

        This works automatically for simple integrations. Override this method only when you need:
        - Complex conditional logic that can't be expressed in a factory function
        - Custom parameters beyond (device_config, device)
        - Special initialization sequences

        **Using Factory Functions** (recommended for most multi-entity patterns):

        Example - Static sensor list:
            # In main function or driver __init__:
            driver = BaseIntegrationDriver(
                device_class=MyDevice,
                entity_classes=[
                    MyMediaPlayer,
                    MyRemote,
                    lambda cfg, dev: [
                        MySensor(cfg, dev, sensor_config)
                        for sensor_config in SENSOR_TYPES
                    ]
                ]
            )

        Example - Hub-based discovery:
            # In main function or driver __init__:
            driver = BaseIntegrationDriver(
                device_class=MyHub,
                entity_classes=[
                    lambda cfg, dev: [
                        MyLight(cfg, dev, light)
                        for light in dev.lights
                    ],
                    lambda cfg, dev: [
                        MyButton(cfg, dev, scene)
                        for scene in dev.scenes
                    ]
                ],
                require_connection_before_registry=True
            )

        **Override Method** (for complex cases):

        Example - Multi-zone receiver with custom logic:
            def create_entities(self, device_config, device):
                entities = []
                for zone in device_config.zones:
                    if zone.enabled:
                        entities.append(AnthemMediaPlayer(
                            entity_id=create_entity_id(
                                EntityTypes.MEDIA_PLAYER,
                                device_config.id,
                                f"zone_{zone.id}"
                            ),
                            device=device,
                            device_config=device_config,
                            zone_config=zone  # Custom parameter
                        ))
                return entities

        Example - Conditional creation:
            def create_entities(self, device_config, device):
                entities = []
                if device.supports_playback:
                    entities.append(YamahaMediaPlayer(device_config, device))
                if device.supports_remote:
                    entities.append(YamahaRemote(device_config, device))
                return entities

        :param device_config: Device configuration
        :param device: Device instance
        :return: List of entity instances (MediaPlayer, Remote, etc.)
        """
        entities = []
        for item in self._entity_classes:
            if callable(item) and not isinstance(item, type):
                # Factory function: call it and collect results
                result = item(device_config, device)
                # Normalize to list for uniform processing
                result_list = result if isinstance(result, list) else [result]
                # Set _api on entities that inherit from Entity ABC
                for entity in result_list:
                    if isinstance(entity, FrameworkEntity):
                        entity._api = self.api
                entities.extend(result_list)
            else:
                # Entity class: instantiate it
                entity = cast(Callable[[Any, Any], Entity], item)(device_config, device)
                # Set _api if entity inherits from Entity ABC
                if isinstance(entity, FrameworkEntity):
                    entity._api = self.api
                entities.append(entity)
        return entities

    def map_device_state(self, device_state: Any) -> media_player.States:
        """
        Map device-specific state to ucapi media player state.

        DEFAULT IMPLEMENTATION: Uses map_state_to_media_player() helper to convert
        device_state to uppercase string and map common state values to media_player.States:

        - UNAVAILABLE → UNAVAILABLE
        - UNKNOWN → UNKNOWN
        - ON, MENU, IDLE, ACTIVE, READY → ON
        - OFF, POWER_OFF, POWERED_OFF, STOPPED → OFF
        - PLAYING, PLAY, SEEKING → PLAYING
        - PAUSED, PAUSE → PAUSED
        - STANDBY, SLEEP → STANDBY
        - BUFFERING, LOADING → BUFFERING
        - Everything else → UNKNOWN

        Override this method if you need:
        - Different state mappings
        - Device-specific state enum handling
        - Complex state logic

        Example override:
            def map_device_state(self, device_state):
                if isinstance(device_state, MyDeviceState):
                    match device_state:
                        case MyDeviceState.POWERED_ON:
                            return media_player.States.ON
                        case MyDeviceState.POWERED_OFF:
                            return media_player.States.OFF
                        case _:
                            return media_player.States.UNKNOWN
                return super().map_device_state(device_state)

        :param device_state: Device-specific state (string, enum, or any object with __str__)
        :return: Media player state
        """
        return map_state_to_media_player(device_state)

    # ========================================================================
    # Entity ID Methods (should be overridden together if custom format used)
    # ========================================================================

    def entity_type_from_entity_id(self, entity_id: str) -> str | None:
        """
        Extract entity type from entity identifier.

        DEFAULT IMPLEMENTATION: Parses entity IDs using the configured separator
        (defaults to "."). Returns the entity type (first part before the separator):
        - "media_player.device_123" → returns "media_player"
        - "light.hub_1.light_bedroom" → returns "light"

        If you use a custom entity ID format that doesn't use the standard separator,
        either:
        1. Set `driver.entity_id_separator` to your custom separator, OR
        2. Override this method to parse your custom format

        Example with custom separator:
            def __init__(self, ...):
                super().__init__(...)
                self.entity_id_separator = "_"  # Use underscore instead of period

        Example custom override:
            def entity_type_from_entity_id(self, entity_id: str) -> str | None:
                # For PSN, all entities are media players
                return "media_player"

        :param entity_id: Entity identifier (e.g., "media_player.device_123")
        :return: Entity type string or None
        :raises ValueError: If entity_id doesn't contain the expected separator
        """
        if not entity_id:
            return None

        # Check if separator exists in entity_id
        if self.entity_id_separator not in entity_id:
            raise ValueError(
                f"Entity ID '{entity_id}' does not contain the expected separator "
                f"'{self.entity_id_separator}'. Either your entity IDs are not using the "
                f"standard format, or you need to set driver.entity_id_separator to match "
                f"your format, or override entity_type_from_entity_id() to parse your custom format."
            )

        # Split on separator: "entity_type.device_id" or "entity_type.device_id.entity_id"
        parts = entity_id.split(self.entity_id_separator)

        # First part is always the entity_type
        return parts[0] if parts else None

    def device_from_entity_id(self, entity_id: str) -> str | None:
        """
        Extract device identifier from entity identifier.

        DEFAULT IMPLEMENTATION: Parses entity IDs using the configured separator
        (defaults to "."). Handles both formats:
        - Simple: "entity_type.device_id" → returns "device_id"
        - With sub-entity: "entity_type.device_id.entity_id" → returns "device_id"

        If you use a custom entity ID format that doesn't use the standard separator,
        either:
        1. Set `driver.entity_id_separator` to your custom separator, OR
        2. Override this method to parse your custom format

        Example with custom separator:
            def __init__(self, ...):
                super().__init__(...)
                self.entity_id_separator = "_"  # Use underscore instead of period

        Example custom override:
            def device_from_entity_id(self, entity_id: str) -> str | None:
                # For PSN, entity_id IS the device_id
                return entity_id

        :param entity_id: Entity identifier (e.g., "media_player.device_123")
        :return: Device identifier or None
        :raises ValueError: If entity_id doesn't contain the expected separator
        """
        if not entity_id:
            return None

        # Check if separator exists in entity_id
        if self.entity_id_separator not in entity_id:
            raise ValueError(
                f"Entity ID '{entity_id}' does not contain the expected separator "
                f"'{self.entity_id_separator}'. Either your entity IDs are not using the "
                f"standard format, or you need to set driver.entity_id_separator to match "
                f"your format, or override device_from_entity_id() to parse your custom format."
            )

        # Split on separator: "entity_type.device_id" or "entity_type.device_id.entity_id"
        parts = entity_id.split(self.entity_id_separator)

        if len(parts) < 2:
            return None

        # Second part is always the device_id
        return parts[1]

    def sub_device_from_entity_id(self, entity_id: str) -> str | None:
        """
        Extract sub-device identifier from entity identifier (if present).

        DEFAULT IMPLEMENTATION: Parses entity IDs using the configured separator
        (defaults to "."). Returns the sub-device ID (third part) if present, None otherwise:
        - Simple: "entity_type.device_id" → returns None (no sub-device)
        - With sub-device: "entity_type.device_id.sub_device_id" → returns "sub_device_id"

        If you use a custom entity ID format that doesn't use the standard separator,
        either:
        1. Set `driver.entity_id_separator` to your custom separator, OR
        2. Override this method to parse your custom format

        Example with custom separator:
            def __init__(self, ...):
                super().__init__(...)
                self.entity_id_separator = "_"  # Use underscore instead of period

        Example custom override:
            def sub_device_from_entity_id(self, entity_id: str) -> str | None:
                # For custom format: "deviceid_zonename"
                if "_" in entity_id:
                    return entity_id.split("_", 1)[1]  # Returns "zone1", "zone2"
                return None

        :param entity_id: Entity identifier (e.g., "light.hub_1.bedroom")
        :return: Sub-device identifier or None
        :raises ValueError: If entity_id doesn't contain the expected separator
        """
        if not entity_id:
            return None

        # Check if separator exists in entity_id
        if self.entity_id_separator not in entity_id:
            raise ValueError(
                f"Entity ID '{entity_id}' does not contain the expected separator "
                f"'{self.entity_id_separator}'. Either your entity IDs are not using the "
                f"standard format, or you need to set driver.entity_id_separator to match "
                f"your format, or override sub_device_from_entity_id() to parse your custom format."
            )

        # Split on separator: "entity_type.device_id" or "entity_type.device_id.sub_device_id"
        parts = entity_id.split(
            self.entity_id_separator, 2
        )  # Split into at most 3 parts

        # Return everything after the second separator if present, None otherwise
        if len(parts) >= 3:
            return parts[2]  # This will be "sub_device_id" or "sub.device.with.dots"

        return None

    def get_entity_ids_for_device(self, device_id: str) -> list[str]:
        """
        Get all entity identifiers for a device.

        DEFAULT IMPLEMENTATION: Queries all registered entities from the API and
        filters them by device_id using device_from_entity_id().

        This works automatically with the standard entity ID format from create_entity_id().
        For integrations using custom entity ID formats, this will work as long as
        device_from_entity_id() is properly overridden to parse your custom format.

        Override this method only if you need:
        - Performance optimization for integrations with many entities
        - Special filtering logic beyond device_id matching
        - Caching or pre-computed entity lists

        Example override for performance:
            def get_entity_ids_for_device(self, device_id: str) -> list[str]:
                # Cache entity IDs per device for faster lookups
                if device_id not in self._entity_cache:
                    self._entity_cache[device_id] = [
                        f"media_player.{device_id}",
                        f"remote.{device_id}",
                    ]
                return self._entity_cache[device_id]

        :param device_id: Device identifier
        :return: List of entity identifiers for this device
        """
        # Query all entities (both available and configured) and filter by device_id
        entity_ids = set()  # Use set to avoid duplicates

        # Check available entities
        for entity in self.api.available_entities.get_all():
            entity_device_id = self.device_from_entity_id(entity["entity_id"])
            if entity_device_id == device_id:
                entity_ids.add(entity["entity_id"])

        # Check configured entities
        for entity in self.api.configured_entities.get_all():
            entity_device_id = self.device_from_entity_id(entity["entity_id"])
            if entity_device_id == device_id:
                entity_ids.add(entity["entity_id"])

        return list(entity_ids)

    def _start_device_shutdown(self, device: DeviceT) -> None:
        """Retain cleanup ownership after a device leaves the instance map."""
        task = self._loop.create_task(device.shutdown())
        self._device_shutdown_tasks.add(task)

        def finished(done: asyncio.Task[None]) -> None:
            self._device_shutdown_tasks.discard(done)
            if not done.cancelled() and (error := done.exception()) is not None:
                _LOG.error(
                    "Failed to shut down removed device %s",
                    device.identifier,
                    exc_info=(type(error), error, error.__traceback__),
                )

        task.add_done_callback(finished)

    def remove_device(self, device_id: str) -> None:
        """
        Remove a configured device.

        :param device_id: Device identifier
        """
        self._reconfiguring_devices.discard(device_id)
        for entity_id in list(self._entity_subscriptions):
            if self.device_from_entity_id(entity_id) == device_id:
                self._forget_entity_subscription(entity_id)

        if device_id in self._device_instances:
            _LOG.info("Removing device %s", device_id)
            device = self._device_instances.pop(device_id)
            if self._command_dispatcher is not None:
                self._command_dispatcher.cancel_device(device)
                self._command_connecting.pop(device_id, None)
            device.events.remove_all_listeners()
            self._start_device_shutdown(device)

            # Remove all associated entities
            for entity_id in self.get_entity_ids_for_device(device_id):
                self.remove_entity(entity_id)
        else:
            _LOG.warning("Device %s not found in configured devices", device_id)

    def remove_entity(self, entity_id: str, *, notify: bool = True) -> None:
        """Remove an entity locally, cancel its subscriptions, and notify Remotes.

        The Remote retains its configured entity as unavailable. Use
        ``set_unavailable()`` for a temporary outage of an entity still offered
        by the integration. Set ``notify=False`` for silent local cleanup.
        """
        if self._command_dispatcher is not None:
            self._command_dispatcher.cancel_entity(entity_id)
            entity = self._command_entities.pop(entity_id, None)
            if isinstance(entity, CommandDispatchMixin):
                entity._command_driver = None
            self._command_entity_devices.pop(entity_id, None)
        self._forget_entity_subscription(entity_id)
        self.api.available_entities.remove(entity_id, notify=notify)
        self.api.configured_entities.remove(entity_id)

    def clear_devices(self) -> None:
        """Remove all configured devices."""
        _LOG.info("Clearing all configured devices")
        self._reconfiguring_devices.clear()
        if self._command_dispatcher is not None:
            self._command_dispatcher.cancel_pending()
            self._command_connecting.clear()
        for entity_id in list(self._entity_subscriptions):
            self._forget_entity_subscription(entity_id)
        for device in self._device_instances.values():
            device.events.remove_all_listeners()
            self._start_device_shutdown(device)
        self._device_instances.clear()
        # clear() has no notifications: emit one removal per available entity.
        for entity_id in self.api.available_entities.get_ids():
            self.remove_entity(entity_id)
        self.api.configured_entities.clear()
        self.api.available_entities.clear()
        for entity in self._command_entities.values():
            if isinstance(entity, CommandDispatchMixin):
                entity._command_driver = None
        self._command_entities.clear()
        self._command_entity_devices.clear()

    # ========================================================================
    # Configuration Change Callbacks (can be overridden)
    # ========================================================================

    def on_device_added(self, device_config: ConfigT | None) -> None:
        """
        Handle a newly added device in the configuration.

        Default implementation:
        - If require_connection_before_registry=True: schedules async_add_configured_device
          as a background task (connects and registers entities after connection)
        - Otherwise: adds the device without connecting

        Override if you need custom behavior.

        :param device_config: Device configuration that was added
        """
        if device_config is None or self._shutting_down:
            return
        _LOG.debug("Device added: %s", self.get_device_id(device_config))

        if self._require_connection_before_registry:
            # Schedule async device addition and expose the task so the setup flow
            # can await it before returning SetupComplete.
            self._pending_setup_task = self._start_subscription_work(
                self.async_add_configured_device(device_config)
            )
        else:
            self._pending_setup_task = None
            self.add_configured_device(device_config, connect=False)

    def on_device_removed(self, device_config: ConfigT | None) -> None:
        """
        Handle a removed device in the configuration.

        Default implementation: Removes the device or clears all if None.
        Override if you need custom behavior.

        :param device_config: Device configuration that was removed, or None to clear all
        """
        if device_config is None:
            _LOG.debug("Configuration cleared, removing all devices")
            self.clear_devices()
        else:
            device_id = self.get_device_id(device_config)
            _LOG.debug("Device removed: %s", device_id)
            self.remove_device(device_id)
