"""
Base device interface classes for Unfolded Circle Remote integrations.

Provides base classes for different device connection patterns:
- Stateless HTTP devices
- Polling devices
- WebSocket devices
- Persistent connection devices

:copyright: (c) 2025 by Jack Powell.
:license: Mozilla Public License Version 2.0, see LICENSE for more details.
"""

from __future__ import annotations

import asyncio
import logging
import math
from abc import ABC, abstractmethod
from asyncio import AbstractEventLoop
from collections.abc import Callable, Coroutine
from enum import StrEnum
from typing import TYPE_CHECKING, Any

import aiohttp
from pyee.asyncio import AsyncIOEventEmitter
from .helpers import EntityAttributes

if TYPE_CHECKING:
    from ucapi_framework.driver import BaseIntegrationDriver


if TYPE_CHECKING:
    from .config import BaseConfigManager

_LOG = logging.getLogger(__name__)

BACKOFF_MAX = 30
BACKOFF_SEC = 2


def _validate_backoff(initial: float, maximum: float, factor: float = 2) -> None:
    """Reject retry settings that cannot produce a bounded, paced schedule."""
    if not math.isfinite(initial) or initial <= 0:
        raise ValueError("Initial retry delay must be finite and greater than zero")
    if not math.isfinite(maximum) or maximum <= 0:
        raise ValueError("Maximum retry delay must be finite and greater than zero")
    if not math.isfinite(factor) or factor < 1:
        raise ValueError("Retry backoff factor must be finite and at least one")


class DeviceEvents(StrEnum):
    """
    Common device events.

    UPDATE Event:
        Emitted when device state changes. Can optionally include entity_id to target
        a specific entity, which is useful for multi-entity devices and sensors.

        Usage:
            # Update all entities for this device
            self.events.emit(DeviceEvents.UPDATE, update={...})

            # Update specific entity (recommended for sensors and multi-entity devices)
            self.events.emit(
                DeviceEvents.UPDATE,
                entity_id="sensor.device_id.temperature",
                update=SensorAttributes(STATE=sensor.States.ON, VALUE=23.5, UNIT="°C")
            )

        The framework automatically calls on_device_update() which will refresh the
        specified entity or all entities for the device.
    """

    CONNECTING = "DEVICE_CONNECTING"
    CONNECTED = "DEVICE_CONNECTED"
    DISCONNECTED = "DEVICE_DISCONNECTED"
    PAIRED = "DEVICE_PAIRED"
    ERROR = "DEVICE_ERROR"
    UPDATE = "DEVICE_UPDATE"


class BaseDeviceInterface(ABC):
    """
    Base class for all device interfaces.

    Provides common functionality:
    - Event emitter for device state changes
    - Connection lifecycle management
    - Property accessors for device information
    - Logging helpers
    """

    def __init__(
        self,
        device_config: Any,
        loop: AbstractEventLoop | None = None,
        config_manager: BaseConfigManager | None = None,
        driver: BaseIntegrationDriver | None = None,
    ):
        """
        Create device interface instance.

        :param device_config: Device configuration
        :param loop: Event loop
        :param config_manager: Optional config manager for persisting configuration updates
        :param driver: Optional reference to the integration driver. Allows devices to dynamically
                      register entities at runtime (e.g., when a hub discovers new sub-devices).
        """
        self._loop: AbstractEventLoop = loop or asyncio.get_event_loop()
        self.events = AsyncIOEventEmitter(self._loop)
        self._device_config = device_config
        self._config_manager: BaseConfigManager | None = config_manager
        self._driver = driver
        self._state: Any = None
        self._device_connect_task: asyncio.Task[bool] | None = None
        self._device_disconnect_task: asyncio.Task[None] | None = None
        self._device_disconnect_full = False
        self._resource_cleanup_task: asyncio.Task[None] | None = None
        self._connection_cleanup_task: asyncio.Task[None] | None = None

    async def _run_device_connect(
        self, connect: Callable[[], Coroutine[Any, Any, bool]]
    ) -> bool:
        """Share an in-flight attempt and wait for previous disconnect cleanup.

        Cancellation of a connect caller cancels the shared attempt. Device-owned
        background workers are stopped by disconnect(), not by cancelling connect().
        """
        while True:
            disconnecting = self._device_disconnect_task
            if disconnecting is not None:
                await asyncio.shield(disconnecting)
                if self._device_disconnect_task is disconnecting:
                    self._device_disconnect_task = None
                continue
            task = self._device_connect_task
            if task is not None:
                break
            cleaning = self._connection_cleanup_task or self._resource_cleanup_task
            if cleaning is not None:
                await asyncio.shield(cleaning)
                if self._connection_cleanup_task is cleaning:
                    self._connection_cleanup_task = None
                if self._resource_cleanup_task is cleaning:
                    self._resource_cleanup_task = None
                # Disconnect or another connect may have started while waiting.
                continue
            task = asyncio.create_task(connect())
            self._device_connect_task = task
            break
        try:
            return await task
        finally:
            if task.done() and self._device_connect_task is task:
                self._device_connect_task = None

    async def _run_device_disconnect(
        self, disconnect: Callable[[], Coroutine[Any, Any, None]], *, full: bool = True
    ) -> None:
        """Cancel startup, serialize cleanup, and keep cleanup alive if cancelled.

        Equivalent requests share cleanup. A full request following a hybrid
        partial disconnect is queued so it also stops polling and resources.
        """
        previous = self._device_disconnect_task
        if previous is not None and (self._device_disconnect_full or not full):
            await asyncio.shield(previous)
            return

        async def stop() -> None:
            if previous is not None:
                await asyncio.gather(previous, return_exceptions=True)
            connecting = self._device_connect_task
            if connecting is not None:
                connecting.cancel()
                await asyncio.gather(connecting, return_exceptions=True)
            # A cancelled startup/worker may have left shielded cleanup running.
            cleaning = self._connection_cleanup_task
            if cleaning is not None:
                await asyncio.shield(cleaning)
                if self._connection_cleanup_task is cleaning:
                    self._connection_cleanup_task = None
            await self._cleanup_steps(disconnect)
            if full:
                await self._release_resources()

        task = asyncio.create_task(stop())
        self._device_disconnect_task = task
        self._device_disconnect_full = full

        def finished(done: asyncio.Task[None]) -> None:
            if self._device_disconnect_task is done:
                self._device_disconnect_task = None
            # A cancelled caller may no longer be awaiting cleanup. Retrieve any
            # exception here; callers still receive it when awaiting this task.
            if not done.cancelled():
                error = done.exception()
                if error is not None:
                    _LOG.error(
                        "[%s] Device disconnect failed",
                        self.log_id,
                        exc_info=(type(error), error, error.__traceback__),
                    )

        task.add_done_callback(finished)
        await asyncio.shield(task)

    async def cleanup_resources(self) -> None:
        """Release integration-owned resources after full transport cleanup.

        Override for sessions, executors, or other resources created by startup
        hooks. Tolerate partial initialization and repeated calls, and attempt
        all of your cleanup even when one resource fails. Creation hooks still
        own resources allocated before returning ownership to the framework.
        Do not call connect(), disconnect(), or shutdown() from this hook.
        Hybrid partial disconnects preserve resources required by polling.
        """

    async def _cleanup_steps(
        self, *steps: Callable[[], Coroutine[Any, Any, None]]
    ) -> None:
        """Attempt independent cleanup steps and report each failure."""
        for step in steps:
            try:
                await step()
            except (Exception, asyncio.CancelledError) as error:
                _LOG.error(
                    "[%s] Device cleanup failed",
                    self.log_id,
                    exc_info=(type(error), error, error.__traceback__),
                )

    async def _stop_worker(self, task: asyncio.Task | None) -> None:
        """Stop a worker without allowing its failure to skip transport cleanup."""
        if task is None:
            return
        if not task.done():
            task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception as error:
            _LOG.error(
                "[%s] Device worker failed during cleanup",
                self.log_id,
                exc_info=(type(error), error, error.__traceback__),
            )

    async def _release_resources(self) -> None:
        """Share resource cleanup and shield it from cancellation of a caller."""
        task = self._resource_cleanup_task
        if task is None:
            task = asyncio.create_task(self._cleanup_steps(self.cleanup_resources))
            self._resource_cleanup_task = task
        try:
            await asyncio.shield(task)
        finally:
            if task.done() and self._resource_cleanup_task is task:
                self._resource_cleanup_task = None

    def _resources_required_by_polling(self) -> bool:
        """Whether closing shared resources would interrupt a hybrid poller."""
        return False

    async def _cleanup_connection(
        self, close_transport: Callable[[], Coroutine[Any, Any, None]]
    ) -> None:
        """Close an ended/failed attempt, then release unused shared resources.

        An explicit disconnect owns final cleanup when it is already in progress.
        Otherwise connection workers finish cleanup before attempting recovery.
        """
        task = self._connection_cleanup_task
        if task is None:

            async def cleanup() -> None:
                await self._cleanup_steps(close_transport)
                if (
                    self._device_disconnect_task is None
                    and not self._resources_required_by_polling()
                ):
                    await self._release_resources()

            task = asyncio.create_task(cleanup())
            self._connection_cleanup_task = task
        try:
            await asyncio.shield(task)
        finally:
            if task.done() and self._connection_cleanup_task is task:
                self._connection_cleanup_task = None

    @property
    def device_config(self) -> Any:
        """Return the device configuration."""
        return self._device_config

    async def prepare_for_reconfiguration(self) -> None:
        """Stop old work before the driver commits replacement configuration.

        Override to quiesce integration-owned refresh tasks, then call super().
        Do not mutate saved config or call back into driver reconfiguration here.
        A failed commit reconnects using the existing configuration. This is a
        reusable disconnect, not terminal shutdown of the device or its account.
        Called only when reconfigure_devices(..., restart=True) is requested.
        """
        await self.disconnect()

    async def apply_configuration(self, device_config: Any) -> None:
        """Apply committed configuration, live unless restart=True was requested.

        Override (calling super()) to rebuild cached clients or update a shared
        account manager. If that requires disconnected clients, the caller must
        request restart=True. No persistence occurs here. Identifier must stay stable.
        A hook failure is reported separately from persistence and leaves the
        device blocked from reconnecting until reconfiguration succeeds.
        """
        self._device_config = device_config

    @property
    def driver(self) -> Any | None:
        """
        Get the integration driver reference.

        Allows devices to interact with the driver, such as dynamically
        registering entities when new sub-devices are discovered.

        :return: The driver instance or None if not set
        """
        return self._driver

    def push_update(self) -> None:
        """
        Notify the framework that this device's state has changed.

        Emits ``DeviceEvents.UPDATE`` with no payload. Any entity that has called
        ``subscribe_to_device()`` will have its ``sync_state()`` method invoked
        automatically in response.

        This is the recommended way to trigger state propagation when using the
        coordinator pattern::

            async def _poll(self):
                self.volume = await self._fetch_volume()
                self.push_update()

        For the legacy attribute-routing pattern, emit ``DeviceEvents.UPDATE``
        directly with ``entity_id`` and an ``update`` dict instead.
        """
        self.events.emit(DeviceEvents.UPDATE)

    def update_config(self, **kwargs) -> bool:
        """
        Update device configuration attributes and persist changes.

        This method allows devices to update their configuration when runtime
        changes occur, such as:
        - New authentication tokens received
        - IP address changes detected
        - Device firmware updates changing capabilities
        - Dynamic configuration from device responses

        The configuration is updated both in memory and persisted to storage
        if a config_manager is available.

        Example usage:
            # Update token after authentication
            self.update_config(token="new_token_value")

            # Update multiple fields
            self.update_config(
                address="192.168.1.100",
                token="new_token",
                firmware_version="2.0.1"
            )

        :param kwargs: Configuration attributes to update
        :return: True if config was persisted successfully, False if no config_manager or update failed
        :raises AttributeError: If trying to update non-existent configuration attribute
        """
        # Update the in-memory configuration
        for key, value in kwargs.items():
            if not hasattr(self._device_config, key):
                raise AttributeError(
                    f"Configuration attribute '{key}' does not exist on {type(self._device_config).__name__}"
                )
            setattr(self._device_config, key, value)

        # Persist changes if config manager is available
        if self._config_manager is not None:
            return self._config_manager.update(self._device_config)

        _LOG.debug(
            "[%s] Config updated in memory only (no config_manager available)",
            self.log_id,
        )
        return False

    @property
    @abstractmethod
    def identifier(self) -> str:
        """Return the device identifier."""

    @property
    @abstractmethod
    def name(self) -> str:
        """Return the device name."""

    @property
    @abstractmethod
    def address(self) -> str | None:
        """Return the device address."""

    @property
    @abstractmethod
    def log_id(self) -> str:
        """Return a log identifier for the device."""

    @property
    @abstractmethod
    def is_connected(self) -> bool:
        """Return True if device is currently connected, False otherwise."""

    @property
    def state(self) -> Any:
        """Return the current device state."""
        return self._state

    def get_device_attributes(
        self, entity_id: str
    ) -> dict[str, Any] | EntityAttributes:
        """
        Provide entity-specific attributes beyond STATE.

        This method is called by the framework when refreshing entity state to allow
        devices to supply additional attributes (e.g., SOURCE_LIST, SOUND_MODE_LIST,
        VOLUME, BRIGHTNESS, etc.) that should be included in the entity's attributes.

        Can return either a dict or an EntityAttributes dataclass (e.g., MediaPlayerAttributes).
        When returning a dataclass, None values are automatically filtered out.

        The default implementation returns an empty dict, meaning only STATE will be
        updated. Override this method to provide device-specific attributes.

        Example with dict:
            def get_device_attributes(self, entity_id: str) -> dict[str, Any]:
                return {
                    media_player.Attributes.SOURCE_LIST: list(self.source_list),
                    media_player.Attributes.SOUND_MODE_LIST: list(self.sound_mode_list),
                    media_player.Attributes.VOLUME: self.volume,
                }

        Example with dataclass (recommended):
            def get_device_attributes(self, entity_id: str) -> MediaPlayerAttributes:
                return self.attributes  # MediaPlayerAttributes instance

        Example for multi-entity devices:
            def __init__(self, ...):
                self.zone_attrs = {
                    "zone1": MediaPlayerAttributes(),
                    "zone2": MediaPlayerAttributes(),
                }

            def get_device_attributes(self, entity_id: str) -> EntityAttributes:
                if "zone1" in entity_id:
                    return self.zone_attrs["zone1"]
                elif "zone2" in entity_id:
                    return self.zone_attrs["zone2"]

        Example for sensors (using entity registry):
            def __init__(self, ...):
                self.sensor_attrs = {}

            def get_device_attributes(self, entity_id: str) -> SensorAttributes:
                sensor_id = entity_id.split('.')[-1]
                return self.sensor_attrs.get(sensor_id, SensorAttributes())

        :param entity_id: Entity identifier to get attributes for
        :return: Dictionary or EntityAttributes dataclass of entity attributes
        """
        return {}

    @abstractmethod
    async def connect(self) -> bool:
        """
        Establish connection to the device.

        :return: True if connection successful, False otherwise
        """

    @abstractmethod
    async def disconnect(self) -> None:
        """Disconnect from the device."""

    async def shutdown(self) -> None:
        """Release all device resources when the integration exits.

        Override when final cleanup differs from Remote disconnect or standby.
        The default delegates to the device's disconnect implementation.
        """
        await self.disconnect()


class StatelessHTTPDevice(BaseDeviceInterface):
    """
    Base class for devices with stateless HTTP API.

    No persistent connection is maintained. Each command creates a new
    HTTP session for the request.

    Good for: REST APIs, simple HTTP devices without a persistent connection (e.g., websockets)
    """

    def __init__(
        self,
        device_config: Any,
        loop: AbstractEventLoop | None = None,
        config_manager: BaseConfigManager | None = None,
        driver: BaseIntegrationDriver | None = None,
    ):
        """Initialize stateless HTTP device."""
        super().__init__(device_config, loop, config_manager, driver)
        self._is_connected = False
        self._session_timeout = aiohttp.ClientTimeout(total=10)

    async def connect(self) -> bool:
        """
        Establish connection (verify device is reachable).

        For stateless devices, this typically means verifying the device
        responds to a basic request.

        :return: True if connection successful, False otherwise
        """
        return await self._run_device_connect(self._connect_stateless_http)

    async def _connect_stateless_http(self) -> bool:
        _LOG.debug("[%s] Connecting to device at %s", self.log_id, self.address)
        self.events.emit(DeviceEvents.CONNECTING, self.identifier)

        try:
            await self.verify_connection()
            self._is_connected = True
            self.events.emit(DeviceEvents.CONNECTED, self.identifier)
            _LOG.info("[%s] Connected", self.log_id)
            return True
        except asyncio.CancelledError:
            self._is_connected = False
            await self._cleanup_connection(self._disconnect_stateless_http)
            raise
        except Exception as err:  # pylint: disable=broad-exception-caught
            _LOG.error("[%s] Connection error: %s", self.log_id, err)
            self.events.emit(DeviceEvents.ERROR, self.identifier, str(err))
            self._is_connected = False
            await self._cleanup_connection(self._disconnect_stateless_http)
            return False

    async def disconnect(self) -> None:
        """Disconnect from device (mark as disconnected)."""
        await self._run_device_disconnect(self._disconnect_stateless_http)

    async def _disconnect_stateless_http(self) -> None:
        _LOG.debug("[%s] Disconnecting from device", self.log_id)
        self._is_connected = False
        self.events.emit(DeviceEvents.DISCONNECTED, self.identifier)

    @property
    def is_connected(self) -> bool:
        """Return True if device is currently connected."""
        return self._is_connected

    @abstractmethod
    async def verify_connection(self) -> None:
        """
        Verify the device connection.

        Should make a simple request to verify device is reachable.
        Raises exception if connection fails.
        """

    async def _http_request(
        self, method: str, url: str, **kwargs
    ) -> aiohttp.ClientResponse:
        """
        Make an HTTP request to the device.

        :param method: HTTP method (GET, POST, PUT, etc.)
        :param url: Full URL or path
        :param kwargs: Additional arguments for aiohttp request
        :return: HTTP response
        """
        async with aiohttp.ClientSession(timeout=self._session_timeout) as session:
            async with session.request(method, url, **kwargs) as response:
                response.raise_for_status()
                return response


class PollingDevice(BaseDeviceInterface):
    """
    Base class for devices requiring periodic status polling.

    Maintains a polling task that periodically queries the device for status updates.

    Good for: Devices without push notifications, devices with changing state
    """

    def __init__(
        self,
        device_config: Any,
        loop: AbstractEventLoop | None = None,
        poll_interval: int = 30,
        config_manager: BaseConfigManager | None = None,
        driver: BaseIntegrationDriver | None = None,
    ):
        """
        Initialize polling device.

        :param device_config: Device configuration
        :param loop: Event loop
        :param poll_interval: Polling interval in seconds (default: 30)
        :param config_manager: Optional config manager for persisting configuration updates
        :param driver: Optional reference to the integration driver
        """
        super().__init__(device_config, loop, config_manager, driver)
        self._poll_interval = poll_interval
        self._poll_task: asyncio.Task | None = None
        self._stop_polling = asyncio.Event()

    async def connect(self) -> bool:
        """
        Establish connection and start polling.

        :return: True if connection successful, False otherwise
        """
        return await self._run_device_connect(self._connect_polling)

    async def _connect_polling(self) -> bool:
        # Prevent multiple concurrent connections
        if self._poll_task and not self._poll_task.done():
            _LOG.debug(
                "[%s] Already connected and polling, skipping connect", self.log_id
            )
            return True

        _LOG.debug("[%s] Connecting and starting poll", self.log_id)
        self.events.emit(DeviceEvents.CONNECTING, self.identifier)

        try:
            await self.establish_connection()
            self._stop_polling.clear()
            self._poll_task = asyncio.create_task(self._poll_loop())
            self.events.emit(DeviceEvents.CONNECTED, self.identifier)
            _LOG.info("[%s] Connected and polling started", self.log_id)
            return True
        except asyncio.CancelledError:
            await self._cleanup_connection(self._disconnect_polling)
            raise
        except Exception as err:  # pylint: disable=broad-exception-caught
            _LOG.error("[%s] Connection error: %s", self.log_id, err)
            self.events.emit(DeviceEvents.ERROR, self.identifier, str(err))
            await self._cleanup_connection(self._disconnect_polling)
            return False

    async def disconnect(self) -> None:
        """Stop polling and disconnect."""
        await self._run_device_disconnect(self._disconnect_polling)

    async def _disconnect_polling(self) -> None:
        _LOG.debug("[%s] Disconnecting and stopping poll", self.log_id)
        self._stop_polling.set()

        await self._stop_worker(self._poll_task)
        self._poll_task = None
        self.events.emit(DeviceEvents.DISCONNECTED, self.identifier)

    @property
    def is_connected(self) -> bool:
        """Return True if device is currently connected and polling."""
        return self._poll_task is not None and not self._poll_task.done()

    async def _poll_loop(self) -> None:
        """Main polling loop."""
        _LOG.debug("[%s] Poll loop started", self.log_id)

        while not self._stop_polling.is_set():
            try:
                await self.poll_device()
            except asyncio.CancelledError:
                break
            except Exception as err:  # pylint: disable=broad-exception-caught
                _LOG.error("[%s] Poll error: %s", self.log_id, err)

            try:
                await asyncio.wait_for(
                    self._stop_polling.wait(), timeout=self._poll_interval
                )
            except asyncio.TimeoutError:
                pass  # Normal timeout, continue polling

        _LOG.debug("[%s] Poll loop stopped", self.log_id)

    @abstractmethod
    async def establish_connection(self) -> None:
        """
        Establish initial connection to device.

        Called once when connect() is invoked.
        """

    @abstractmethod
    async def poll_device(self) -> None:
        """
        Poll the device for status updates.

        Called periodically based on poll_interval.
        Should emit UPDATE events with changed state.
        """


class WebSocketDevice(BaseDeviceInterface):
    """
    Base class for devices with WebSocket connections.

    Maintains a persistent WebSocket connection with automatic reconnection,
    exponential backoff, and optional ping/keepalive support.

    Features:
    - Automatic reconnection on connection loss
    - Configurable exponential backoff (default: 2s initial, 30s max)
    - Optional ping/pong keepalive (default: 30s interval)
    - Graceful error handling and recovery

    Good for: Devices with WebSocket APIs, real-time updates
    """

    def __init__(
        self,
        device_config: Any,
        loop: AbstractEventLoop | None = None,
        reconnect: bool = True,
        reconnect_interval: float = BACKOFF_SEC,
        reconnect_max: float = BACKOFF_MAX,
        ping_interval: int = 30,
        ping_timeout: int = 10,
        config_manager: BaseConfigManager | None = None,
        driver: BaseIntegrationDriver | None = None,
        *,
        reconnect_backoff_factor: float = 2,
    ):
        """
        Initialize WebSocket device.

        :param device_config: Device configuration
        :param loop: Event loop
        :param reconnect: Enable automatic reconnection (default: True)
        :param reconnect_interval: Initial reconnection interval in seconds (default: 2)
        :param reconnect_max: Maximum reconnection interval in seconds (default: 30)
        :param reconnect_backoff_factor: Retry delay multiplier (default: 2, 1 = fixed)
        :param ping_interval: Ping/keepalive interval in seconds, 0 to disable (default: 30)
        :param ping_timeout: Ping timeout in seconds (default: 10)
        :param config_manager: Optional config manager for persisting configuration updates
        :param driver: Optional reference to the integration driver
        """
        super().__init__(device_config, loop, config_manager, driver)
        _validate_backoff(reconnect_interval, reconnect_max, reconnect_backoff_factor)
        self._ws: Any = None
        self._ws_task: asyncio.Task | None = None
        self._ping_task: asyncio.Task | None = None
        self._stop_ws = asyncio.Event()
        self._reconnect_enabled = reconnect
        self._reconnect_interval = reconnect_interval
        self._reconnect_max = reconnect_max
        self._reconnect_backoff_factor = reconnect_backoff_factor
        self._ping_interval = ping_interval
        self._ping_timeout = ping_timeout
        self._backoff_current = min(reconnect_interval, reconnect_max)
        self._is_connected = False

    async def connect(self) -> bool:
        """
        Establish WebSocket connection with automatic reconnection.

        If reconnection is enabled, this will continuously attempt to
        maintain a connection until disconnect() is called.

        :return: True if connection task started successfully, False otherwise
        """
        return await self._run_device_connect(self._connect_websocket)

    async def _connect_websocket(self) -> bool:
        # Prevent multiple concurrent connection tasks
        if self._ws_task and not self._ws_task.done():
            _LOG.debug("[%s] WebSocket connection task already running", self.log_id)
            return True

        _LOG.debug(
            "[%s] Starting WebSocket connection to %s", self.log_id, self.address
        )
        self._stop_ws.clear()
        self._backoff_current = min(self._reconnect_interval, self._reconnect_max)

        if self._reconnect_enabled:
            # Start connection loop with automatic reconnection
            self._ws_task = asyncio.create_task(self._connection_loop())
        else:
            # Single connection attempt
            self._ws_task = asyncio.create_task(self._single_connect())

        return True

    async def disconnect(self) -> None:
        """Close WebSocket connection and stop reconnection attempts."""
        await self._run_device_disconnect(self._disconnect_websocket)

    async def _disconnect_websocket(self) -> None:
        _LOG.debug("[%s] Disconnecting WebSocket", self.log_id)
        self._stop_ws.set()

        # Stop connection task
        await self._stop_worker(self._ws_task)
        await self._cleanup_websocket()
        self._ws_task = None
        self.events.emit(DeviceEvents.DISCONNECTED, self.identifier)

    async def _cleanup_websocket(self) -> None:
        """Release the ping task and socket after any connection outcome."""
        self._is_connected = False
        await self._cleanup_steps(self._stop_ping_task, self._close_websocket)

    async def _stop_ping_task(self) -> None:
        if self._ping_task:
            ping_task = self._ping_task
            self._ping_task = None
            await self._stop_worker(ping_task)

    async def _close_websocket(self) -> None:
        if self._ws:
            try:
                await self.close_websocket()
            except Exception as err:  # pylint: disable=broad-exception-caught
                _LOG.error(
                    "[%s] Error closing WebSocket: %s", self.log_id, err, exc_info=True
                )
            finally:
                self._ws = None

    async def _single_connect(self) -> None:
        """Single connection attempt without reconnection."""
        self.events.emit(DeviceEvents.CONNECTING, self.identifier)

        try:
            self._ws = await self.create_websocket()
            self._is_connected = True
            self.events.emit(DeviceEvents.CONNECTED, self.identifier)
            _LOG.info("[%s] WebSocket connected", self.log_id)

            # Start ping task if enabled
            if self._ping_interval > 0:
                self._ping_task = asyncio.create_task(self._ping_loop())

            # Run message loop
            await self._message_loop()

        except asyncio.CancelledError:
            pass
        except Exception as err:  # pylint: disable=broad-exception-caught
            _LOG.error("[%s] WebSocket connection error: %s", self.log_id, err)
            self.events.emit(DeviceEvents.ERROR, self.identifier, str(err))
        finally:
            await self._cleanup_connection(self._cleanup_websocket)

    async def _connection_loop(self) -> None:
        """
        Connection loop with automatic reconnection and exponential backoff.

        Continuously attempts to establish and maintain WebSocket connection.
        Implements exponential backoff on connection failures.
        """
        first_connection = True

        while not self._stop_ws.is_set():
            try:
                _LOG.debug("[%s] Establishing WebSocket connection", self.log_id)
                if first_connection:
                    self.events.emit(DeviceEvents.CONNECTING, self.identifier)

                self._ws = await self.create_websocket()
                self._is_connected = True
                self._backoff_current = min(
                    self._reconnect_interval, self._reconnect_max
                )  # Reset backoff on success
                self.events.emit(DeviceEvents.CONNECTED, self.identifier)
                _LOG.info("[%s] WebSocket connected", self.log_id)
                first_connection = False

                # Start ping task if enabled
                if self._ping_interval > 0:
                    self._ping_task = asyncio.create_task(self._ping_loop())

                # Run message loop
                await self._message_loop()

            except asyncio.CancelledError:
                break
            except Exception as err:  # pylint: disable=broad-exception-caught
                _LOG.warning("[%s] WebSocket connection error: %s", self.log_id, err)
                self.events.emit(DeviceEvents.ERROR, self.identifier, str(err))
            finally:
                await self._cleanup_connection(self._cleanup_websocket)

            # A normal close also needs cleanup and a paced reconnect.
            if not self._stop_ws.is_set():
                _LOG.debug(
                    "[%s] Reconnecting in %s seconds",
                    self.log_id,
                    self._backoff_current,
                )
                try:
                    await asyncio.wait_for(
                        self._stop_ws.wait(), timeout=self._backoff_current
                    )
                except asyncio.TimeoutError:
                    pass
                self._backoff_current = min(
                    self._backoff_current * self._reconnect_backoff_factor,
                    self._reconnect_max,
                )

    async def _message_loop(self) -> None:
        """Main message loop for receiving WebSocket messages."""
        _LOG.debug("[%s] WebSocket message loop started", self.log_id)

        try:
            while not self._stop_ws.is_set() and self._is_connected:
                message = await self.receive_message()
                if message is None:
                    _LOG.debug("[%s] WebSocket connection closed", self.log_id)
                    break
                await self.handle_message(message)
        except asyncio.CancelledError:
            pass
        except Exception as err:  # pylint: disable=broad-exception-caught
            _LOG.error("[%s] WebSocket message error: %s", self.log_id, err)
            self.events.emit(DeviceEvents.ERROR, self.identifier, str(err))

        self._is_connected = False
        _LOG.debug("[%s] WebSocket message loop stopped", self.log_id)

    async def _ping_loop(self) -> None:
        """
        Ping/keepalive loop to maintain WebSocket connection.

        Sends periodic pings to detect connection issues early.
        """
        _LOG.debug(
            "[%s] WebSocket ping loop started (interval: %ds)",
            self.log_id,
            self._ping_interval,
        )

        try:
            while not self._stop_ws.is_set() and self._is_connected:
                await asyncio.sleep(self._ping_interval)

                if self._is_connected and self._ws:
                    try:
                        await asyncio.wait_for(
                            self.send_ping(), timeout=self._ping_timeout
                        )
                    except asyncio.TimeoutError:
                        _LOG.warning(
                            "[%s] Ping timeout, connection may be dead", self.log_id
                        )
                        self._is_connected = False
                        break
                    except Exception as err:  # pylint: disable=broad-exception-caught
                        _LOG.debug("[%s] Ping failed: %s", self.log_id, err)
                        # Connection will be detected as closed in message loop

        except asyncio.CancelledError:
            pass

        _LOG.debug("[%s] WebSocket ping loop stopped", self.log_id)

    async def send_ping(self) -> None:
        """
        Send ping to WebSocket connection.

        Default implementation does nothing. Override this if your WebSocket
        implementation requires explicit ping messages.

        For websockets library, pings are handled automatically.
        For custom implementations, send your protocol-specific keepalive.

        Example for custom protocol:
            async def send_ping(self):
                await self._ws.send(json.dumps({"type": "ping"}))
        """
        # Default: no-op (websockets library handles pings automatically)
        pass

    @property
    def is_connected(self) -> bool:
        """
        Check if WebSocket is currently connected.

        :return: True if WebSocket is connected, False otherwise
        """
        return self._is_connected

    @abstractmethod
    async def create_websocket(self) -> Any:
        """
        Create and return WebSocket connection.

        Called automatically by the connection loop. Raise an exception
        if connection cannot be established.

        Example using websockets library:
            async def create_websocket(self):
                import websockets
                return await websockets.connect(
                    f"ws://{self.address}/socket",
                    ping_interval=None,  # We handle pings ourselves
                )

        :return: WebSocket connection object
        """

    @abstractmethod
    async def close_websocket(self) -> None:
        """
        Close the WebSocket connection.

        Example:
            async def close_websocket(self):
                if self._ws:
                    await self._ws.close()
        """

    @abstractmethod
    async def receive_message(self) -> Any:
        """
        Receive a message from WebSocket.

        Should block until a message is available or connection is closed.

        Example:
            async def receive_message(self):
                try:
                    message = await self._ws.recv()
                    return json.loads(message)
                except websockets.ConnectionClosed:
                    return None

        :return: Message data or None if connection closed
        """

    @abstractmethod
    async def handle_message(self, message: Any) -> None:
        """
        Handle incoming WebSocket message.

        Called for each message received from the WebSocket connection.

        :param message: Message data
        """


class WebSocketPollingDevice(WebSocketDevice, PollingDevice):
    """
    Base class for devices with WebSocket + Polling hybrid pattern.

    Combines WebSocket for real-time updates with periodic polling for health checks
    and state verification. This is a common pattern for smart TVs and IoT devices where:
    - WebSocket provides instant notifications when device is active
    - Polling provides fallback health checks and state verification
    - REST API provides additional control endpoints

    The polling and WebSocket run concurrently and independently. By default, polling
    continues even when WebSocket is disconnected (via disconnect()), providing resilience
    and allowing fallback to polling-only mode. Use disconnect_all() or set
    keep_polling_on_disconnect=False to stop both.

    Implementation uses multiple inheritance to compose WebSocketDevice and PollingDevice
    functionality without code duplication.

    WebSocket automatic reconnection is opt-in via reconnect=True. Otherwise the
    integration can retry connect() from its polling logic. Polling alone does
    not automatically reconnect the WebSocket.

    Good for: Smart TVs, media players, IoT devices with multiple communication methods
    """

    def __init__(
        self,
        device_config: Any,
        loop: AbstractEventLoop | None = None,
        poll_interval: int = 30,
        ping_interval: int = 30,
        ping_timeout: int = 10,
        keep_polling_on_disconnect: bool = True,
        config_manager: BaseConfigManager | None = None,
        driver: BaseIntegrationDriver | None = None,
        *,
        reconnect: bool = False,
        reconnect_interval: float = BACKOFF_SEC,
        reconnect_max: float = BACKOFF_MAX,
        reconnect_backoff_factor: float = 2,
    ):
        """
        Initialize WebSocket + Polling device.

        :param device_config: Device configuration
        :param loop: Event loop
        :param poll_interval: Polling interval in seconds (default: 30)
        :param ping_interval: WebSocket ping interval in seconds, 0 to disable (default: 30)
        :param ping_timeout: WebSocket ping timeout in seconds (default: 10)
        :param keep_polling_on_disconnect: Continue polling when WebSocket disconnects (default: True)
        :param reconnect: Enable background WebSocket reconnection (default: False)
        :param reconnect_interval: Initial WebSocket retry delay in seconds (default: 2)
        :param reconnect_max: Maximum WebSocket retry delay in seconds (default: 30)
        :param reconnect_backoff_factor: Retry delay multiplier (default: 2, 1 = fixed)
        :param config_manager: Optional config manager for persisting configuration updates
        """
        # Initialize both parent classes
        # Note: Python's MRO will handle calling BaseDeviceInterface.__init__ only once
        WebSocketDevice.__init__(
            self,
            device_config,
            loop,
            reconnect=reconnect,
            reconnect_interval=reconnect_interval,
            reconnect_max=reconnect_max,
            reconnect_backoff_factor=reconnect_backoff_factor,
            ping_interval=ping_interval,
            ping_timeout=ping_timeout,
            config_manager=config_manager,
            driver=driver,
        )
        PollingDevice.__init__(
            self, device_config, loop, poll_interval, config_manager, driver=driver
        )
        self._keep_polling_on_disconnect = keep_polling_on_disconnect

    async def connect(self) -> bool:
        """
        Establish WebSocket connection and start polling.

        Both WebSocket and polling tasks run concurrently. If WebSocket connection
        fails, polling continues to provide state updates. With reconnect=True,
        the first WebSocket attempt and subsequent retries run in the background.

        :return: True if at least polling started successfully, False otherwise
        """
        return await self._run_device_connect(self._connect_websocket_polling)

    async def _connect_websocket_polling(self) -> bool:
        if self._ws_task and not self._ws_task.done():
            _LOG.debug(
                "[%s] Already connected (WS=%s, Poll=%s), skipping connect",
                self.log_id,
                self._ws_task is not None,
                self._poll_task is not None,
            )
            return True

        _LOG.debug("[%s] Connecting WebSocket and starting polling", self.log_id)
        if not self._reconnect_enabled:
            self.events.emit(DeviceEvents.CONNECTING, self.identifier)

        # Start polling task (from PollingDevice)
        started_polling = self._poll_task is None or self._poll_task.done()
        if started_polling:
            self._stop_polling.clear()
            self._poll_task = asyncio.create_task(self._poll_loop())

        if self._reconnect_enabled:
            # Reuse the WebSocket worker's retry, backoff and socket cleanup.
            # Its CONNECTING event is emitted by the first background attempt.
            return await self._connect_websocket()

        # Start WebSocket task (from WebSocketDevice)
        # Note: WebSocketDevice.connect() would emit CONNECTING again, so we manually start the task
        try:
            self._ws = await self.create_websocket()
            self._is_connected = True  # Mark as connected for message loop
            self._stop_ws.clear()

            # Start ping task if enabled
            if self._ping_interval > 0:
                self._ping_task = asyncio.create_task(self._ping_loop())

            self._ws_task = asyncio.create_task(self._run_hybrid_messages())
            self.events.emit(DeviceEvents.CONNECTED, self.identifier)
            _LOG.info("[%s] WebSocket and polling started", self.log_id)
        except asyncio.CancelledError:
            # Startup owns the poller too. A cancelled startup must not leave it
            # running when connect() never completed.
            await self._cleanup_connection(
                lambda: self._disconnect_websocket_polling(stop_polling=started_polling)
            )
            raise
        except Exception as err:  # pylint: disable=broad-exception-caught
            _LOG.warning("[%s] WebSocket connection error: %s", self.log_id, err)
            await self._cleanup_websocket()
            # Polling continues even if WebSocket fails
            _LOG.info("[%s] Polling started (WebSocket unavailable)", self.log_id)

        # Return True since at least polling is running
        return True

    async def _run_hybrid_messages(self) -> None:
        """Close the socket and ping worker on both normal and abnormal closure."""
        try:
            await self._message_loop()
        finally:
            await self._cleanup_connection(self._cleanup_websocket)

    def _resources_required_by_polling(self) -> bool:
        return self._poll_task is not None and not self._poll_task.done()

    async def disconnect(self, stop_polling: bool | None = None) -> None:
        """
        Stop WebSocket and optionally polling.

        If keep_polling_on_disconnect is True (default) and stop_polling is not
        explicitly set, only the WebSocket connection is stopped and polling continues.
        This allows the device to fall back to polling-only mode.

        If keep_polling_on_disconnect is False or stop_polling=True, both WebSocket
        and polling are stopped, fully disconnecting the device.

        :param stop_polling: Override to force stop polling (True) or keep it running (False).
                           If None, uses keep_polling_on_disconnect setting.
        """
        full = (
            stop_polling
            if stop_polling is not None
            else not self._keep_polling_on_disconnect
        )
        await self._run_device_disconnect(
            lambda: self._disconnect_websocket_polling(stop_polling), full=full
        )

    async def _disconnect_websocket_polling(
        self, stop_polling: bool | None = None
    ) -> None:
        # Determine whether to stop polling
        should_stop_polling = (
            stop_polling
            if stop_polling is not None
            else not self._keep_polling_on_disconnect
        )

        if should_stop_polling:
            _LOG.debug("[%s] Disconnecting WebSocket and stopping polling", self.log_id)
        else:
            _LOG.debug(
                "[%s] Disconnecting WebSocket (keeping polling active)", self.log_id
            )

        # Stop WebSocket (from WebSocketDevice)
        self._stop_ws.set()
        self._is_connected = False

        # Stop WebSocket task
        await self._stop_worker(self._ws_task)
        self._ws_task = None
        await self._cleanup_websocket()

        # Conditionally stop polling
        if should_stop_polling:
            await self._disconnect_polling()
        else:
            self.events.emit(DeviceEvents.DISCONNECTED, self.identifier)

    async def shutdown(self) -> None:
        """Stop both WebSocket and polling, regardless of standby policy."""
        await self.disconnect_all()

    async def disconnect_all(self) -> None:
        """
        Stop both WebSocket and polling, fully disconnecting the device.

        This method always stops both WebSocket and polling regardless of
        the keep_polling_on_disconnect setting.
        """
        await self.disconnect(stop_polling=True)

    async def prepare_for_reconfiguration(self) -> None:
        """Stop both polling and WebSocket work before replacing credentials."""
        await self.disconnect_all()

    @property
    def is_websocket_connected(self) -> bool:
        """
        Check if WebSocket is currently connected.

        :return: True if WebSocket is connected, False otherwise
        """
        return self.is_connected  # Use parent WebSocketDevice property

    # Abstract methods from both parent classes must be implemented by subclasses:
    # - create_websocket() from WebSocketDevice
    # - close_websocket() from WebSocketDevice
    # - receive_message() from WebSocketDevice
    # - handle_message() from WebSocketDevice
    # - establish_connection() from PollingDevice
    # - poll_device() from PollingDevice


class ExternalClientDevice(BaseDeviceInterface):
    """
    Base class for devices using external client libraries.

    Use this when wrapping a third-party library that:
    - Manages its own WebSocket/TCP connection internally
    - Provides event callbacks for state changes
    - Exposes a connection state property
    - May disconnect without proper notification

    Features:
    - Watchdog polling to verify external client connection state
    - Automatic reconnection when watchdog detects disconnect
    - Configurable watchdog interval and reconnection attempts
    - Early exit in connect() if client is already connected

    Good for: Z-Wave JS, Home Assistant WebSocket, MQTT clients,
              or any library that manages its own connection.
    """

    def __init__(
        self,
        device_config: Any,
        loop: AbstractEventLoop | None = None,
        enable_watchdog: bool = True,
        watchdog_interval: float = 30,
        reconnect_delay: float = 0.5,
        max_reconnect_attempts: int | None = 3,
        config_manager: BaseConfigManager | None = None,
        driver: BaseIntegrationDriver | None = None,
        *,
        reconnect_max_delay: float = BACKOFF_MAX,
        reconnect_backoff_factor: float = 2,
    ):
        """
        Initialize external client device.

        :param device_config: Device configuration
        :param loop: Event loop
        :param enable_watchdog: Enable watchdog to monitor connection state (default: True)
        :param watchdog_interval: Interval to check connection state (seconds)
        :param reconnect_delay: Initial retry delay in seconds (default: 0.5)
        :param reconnect_max_delay: Maximum retry delay in seconds (default: 30)
        :param reconnect_backoff_factor: Retry delay multiplier (default: 2, 1 = fixed)
        :param max_reconnect_attempts: Max reconnection attempts before giving up.
            None = disable reconnection, 0 = infinite, positive int = limit
        :param config_manager: Optional config manager
        :param driver: Optional reference to the integration driver
        """
        super().__init__(device_config, loop, config_manager, driver)
        _validate_backoff(
            reconnect_delay, reconnect_max_delay, reconnect_backoff_factor
        )
        self._client: Any = None
        self._enable_watchdog = enable_watchdog
        self._watchdog_task: asyncio.Task | None = None
        self._stop_watchdog = asyncio.Event()
        self._watchdog_interval = watchdog_interval
        self._reconnect_delay = min(reconnect_delay, reconnect_max_delay)
        self._reconnect_max_delay = reconnect_max_delay
        self._reconnect_backoff_factor = reconnect_backoff_factor
        self._connection_lifecycle_lock = asyncio.Lock()
        self._max_reconnect_attempts = max_reconnect_attempts
        self._is_connected = False

    async def connect(self) -> bool:
        """
        Connect to device via external client and start watchdog.

        :return: True if connection successful, False otherwise
        """
        return await self._run_device_connect(self._connect)

    async def _connect(self) -> bool:
        async with self._connection_lifecycle_lock:
            return await self._connect_external_client()

    async def _connect_external_client(self) -> bool:
        """Serialize explicit connection requests to avoid duplicate clients/events."""
        # Check if external client is already connected
        if self.check_client_connected():
            _LOG.debug("[%s] External client already connected, skipping", self.log_id)
            if not self._is_connected:
                self._is_connected = True
                self.events.emit(DeviceEvents.CONNECTED, self.identifier)
            if self._enable_watchdog and (
                self._watchdog_task is None or self._watchdog_task.done()
            ):
                self._stop_watchdog.clear()
                self._watchdog_task = asyncio.create_task(self._watchdog_loop())
            return True

        if self._watchdog_task and not self._watchdog_task.done():
            _LOG.debug("[%s] Watchdog already running, skipping", self.log_id)
            return False

        _LOG.debug("[%s] Connecting via external client", self.log_id)
        self.events.emit(DeviceEvents.CONNECTING, self.identifier)

        if await self._connect_client_internal():
            # Start watchdog to monitor connection (if enabled)
            if self._enable_watchdog:
                self._stop_watchdog.clear()
                self._watchdog_task = asyncio.create_task(self._watchdog_loop())
            return True

        # First connect failed (e.g. network not up yet at boot): let the
        # watchdog keep retrying instead of giving up for good.
        if self._enable_watchdog and self._max_reconnect_attempts is not None:
            _LOG.info("[%s] Initial connect failed, watchdog will retry", self.log_id)
            self._stop_watchdog.clear()
            self._watchdog_task = asyncio.create_task(self._watchdog_loop())

        return False

    async def _connect_client_internal(self) -> bool:
        """
        Internal method to create and connect the external client.

        :return: True if connection successful, False otherwise
        """
        try:
            self._client = await self.create_client()
            await self.connect_client()

            if not self._is_connected:
                self._is_connected = True
                self.events.emit(DeviceEvents.CONNECTED, self.identifier)
            _LOG.info("[%s] Connected", self.log_id)
            return True

        except Exception as err:  # pylint: disable=broad-exception-caught
            _LOG.error("[%s] Connection error: %s", self.log_id, err)
            self.events.emit(DeviceEvents.ERROR, self.identifier, str(err))
            self._is_connected = False
            await self._cleanup_connection(self._cleanup_client)
            return False
        except asyncio.CancelledError:
            self._is_connected = False
            await self._cleanup_connection(self._cleanup_client)
            raise

    async def disconnect(self) -> None:
        """Disconnect from device and stop watchdog."""
        await self._run_device_disconnect(self._disconnect_external_client)

    async def _disconnect_external_client(self) -> None:
        _LOG.debug("[%s] Disconnecting", self.log_id)

        # Stop watchdog first
        await self._cleanup_steps(self._stop_watchdog_task, self._cleanup_client)

        self._is_connected = False
        self.events.emit(DeviceEvents.DISCONNECTED, self.identifier)

    @property
    def is_connected(self) -> bool:
        """
        Return True if device is connected.

        Checks both internal state and external client state for accuracy.
        """
        if not self._is_connected:
            return False

        # Also check external client's connection state
        return self.check_client_connected()

    async def _stop_watchdog_task(self) -> None:
        """Stop the watchdog task."""
        self._stop_watchdog.set()

        await self._stop_worker(self._watchdog_task)
        self._watchdog_task = None

    async def _watchdog_loop(self) -> None:
        """Watchdog loop to monitor external client connection."""
        _LOG.debug(
            "[%s] Watchdog started (interval: %ds)",
            self.log_id,
            self._watchdog_interval,
        )

        while not self._stop_watchdog.is_set():
            # Initial failures enter recovery immediately, without a watchdog tick.
            if not self.check_client_connected():
                if self._is_connected:
                    _LOG.warning(
                        "[%s] Connection lost, attempting reconnect", self.log_id
                    )
                    self._is_connected = False
                    self.events.emit(DeviceEvents.DISCONNECTED, self.identifier)
                await self._reconnect()

            if self._stop_watchdog.is_set():
                break
            try:
                await asyncio.wait_for(
                    self._stop_watchdog.wait(), timeout=self._watchdog_interval
                )
                break
            except asyncio.TimeoutError:
                pass

        _LOG.debug("[%s] Watchdog stopped", self.log_id)

    async def _cleanup_client(self) -> None:
        """Clean up the existing client connection."""
        if self._client:
            try:
                await self.disconnect_client()
            except Exception as error:  # pylint: disable=broad-exception-caught
                _LOG.error(
                    "[%s] Error closing external client", self.log_id, exc_info=error
                )
            finally:
                self._client = None

    async def _reconnect(self) -> None:
        """Attempt to reconnect to the external client with retries."""
        # If reconnection is disabled, don't attempt
        if self._max_reconnect_attempts is None:
            _LOG.debug("[%s] Reconnection disabled", self.log_id)
            return

        attempts = 0
        delay = self._reconnect_delay

        while not self._stop_watchdog.is_set():
            attempts += 1

            if (
                self._max_reconnect_attempts > 0
                and attempts > self._max_reconnect_attempts
            ):
                _LOG.error(
                    "[%s] Max reconnection attempts (%d) reached",
                    self.log_id,
                    self._max_reconnect_attempts,
                )
                # Stop monitoring so the next watchdog tick cannot reset the limit.
                self._stop_watchdog.set()
                self.events.emit(
                    DeviceEvents.ERROR,
                    self.identifier,
                    "Max reconnection attempts reached",
                )
                return

            _LOG.info(
                "[%s] Reconnection attempt %d%s",
                self.log_id,
                attempts,
                f"/{self._max_reconnect_attempts}"
                if self._max_reconnect_attempts > 0
                else "",
            )

            # Wait only the retry delay; disconnect cancels this pending recovery.
            try:
                await asyncio.wait_for(self._stop_watchdog.wait(), timeout=delay)
                return
            except asyncio.TimeoutError:
                pass

            # A library callback or explicit connect may have recovered the client.
            if self.check_client_connected():
                if not self._is_connected:
                    self._is_connected = True
                    self.events.emit(DeviceEvents.CONNECTED, self.identifier)
                return

            async with self._connection_lifecycle_lock:
                # Explicit connect() and watchdog recovery share initialization.
                if self.check_client_connected():
                    return
                await self._cleanup_connection(self._cleanup_client)
                if await self._connect_client_internal():
                    return
            delay = min(
                delay * self._reconnect_backoff_factor, self._reconnect_max_delay
            )

    # ─────────────────────────────────────────────────────────────────
    # Abstract methods - subclasses must implement these
    # ─────────────────────────────────────────────────────────────────

    @abstractmethod
    async def create_client(self) -> Any:
        """
        Create the external client instance.

        During connect(), this runs while the framework's connection lifecycle
        lock is held to serialize connection requests. Subclasses may use their
        own locks here, but must not acquire the framework's lock or call
        connect() recursively. Watchdog recovery also calls this method.

        Example:
            async def create_client(self):
                return ZWaveClient(self.address)

        :return: External client instance
        """

    @abstractmethod
    async def connect_client(self) -> None:
        """
        Connect the external client.

        This is a good place to set up event handlers on the client.

        Example:
            async def connect_client(self):
                await self._client.connect()
                self._client.on("value_updated", self._on_value_updated)
        """

    @abstractmethod
    async def disconnect_client(self) -> None:
        """
        Disconnect the external client.

        This is a good place to remove event handlers from the client.

        Example:
            async def disconnect_client(self):
                self._client.off("value_updated", self._on_value_updated)
                await self._client.disconnect()
        """

    @abstractmethod
    def check_client_connected(self) -> bool:
        """
        Check if the external client is connected.

        This should query the external client's actual connection state,
        not rely on internal tracking.

        Example:
            def check_client_connected(self) -> bool:
                return self._client is not None and self._client.connected

        :return: True if external client is connected
        """


class PersistentConnectionDevice(BaseDeviceInterface):
    """
    Base class for devices with persistent TCP/protocol connections.

    Maintains a persistent connection with reconnection logic and backoff.

    Good for: Proprietary protocols, TCP connections, devices requiring persistent sessions
    """

    def __init__(
        self,
        device_config: Any,
        loop: AbstractEventLoop | None = None,
        backoff_max: float = BACKOFF_MAX,
        config_manager: BaseConfigManager | None = None,
        driver: BaseIntegrationDriver | None = None,
        *,
        backoff_initial: float = BACKOFF_SEC,
        backoff_factor: float = 2,
    ):
        """
        Initialize persistent connection device.

        :param device_config: Device configuration
        :param loop: Event loop
        :param backoff_max: Maximum backoff time in seconds
        :param backoff_initial: Initial retry delay in seconds (default: 2)
        :param backoff_factor: Retry delay multiplier (default: 2, 1 = fixed)
        :param config_manager: Optional config manager for persisting configuration updates
        """
        super().__init__(device_config, loop, config_manager, driver=driver)
        _validate_backoff(backoff_initial, backoff_max, backoff_factor)
        self._connection: Any = None
        self._reconnect_task: asyncio.Task | None = None
        self._stop_reconnect = asyncio.Event()
        self._backoff_max = backoff_max
        self._backoff_factor = backoff_factor
        self._backoff_initial = min(backoff_initial, backoff_max)
        self._backoff_current = self._backoff_initial

    async def connect(self) -> bool:
        """
        Establish persistent connection with reconnection logic.

        :return: True if connection task started successfully, False otherwise
        """
        return await self._run_device_connect(self._connect_persistent)

    async def _connect_persistent(self) -> bool:
        _LOG.debug("[%s] Starting persistent connection", self.log_id)
        if self._reconnect_task is None or self._reconnect_task.done():
            self._stop_reconnect.clear()
            self._backoff_current = self._backoff_initial
            self._reconnect_task = asyncio.create_task(self._connection_loop())
        return True

    async def disconnect(self) -> None:
        """Close persistent connection."""
        await self._run_device_disconnect(self._disconnect_persistent)

    async def _disconnect_persistent(self) -> None:
        _LOG.debug("[%s] Stopping persistent connection", self.log_id)
        self._stop_reconnect.set()

        await self._stop_worker(self._reconnect_task)
        await self._cleanup_steps(self._close_persistent_connection)
        self._reconnect_task = None
        self.events.emit(DeviceEvents.DISCONNECTED, self.identifier)

    async def _close_persistent_connection(self) -> None:
        if self._connection is not None:
            try:
                await self.close_connection()
            except Exception as error:
                self.events.emit(DeviceEvents.ERROR, self.identifier, str(error))
                raise
            finally:
                self._connection = None

    @property
    def is_connected(self) -> bool:
        """Return True if device has an active connection."""
        return self._connection is not None

    async def _connection_loop(self) -> None:
        """Main connection loop with automatic reconnection."""
        while not self._stop_reconnect.is_set():
            try:
                _LOG.debug("[%s] Establishing connection", self.log_id)
                self.events.emit(DeviceEvents.CONNECTING, self.identifier)

                self._connection = await self.establish_connection()
                # Reset backoff on success.
                self._backoff_current = self._backoff_initial
                self.events.emit(DeviceEvents.CONNECTED, self.identifier)
                _LOG.info("[%s] Connected", self.log_id)

                # Maintain connection
                await self.maintain_connection()

            except asyncio.CancelledError:
                break
            except Exception as err:  # pylint: disable=broad-exception-caught
                _LOG.error("[%s] Connection error: %s", self.log_id, err)
                self.events.emit(DeviceEvents.ERROR, self.identifier, str(err))

            finally:
                await self._cleanup_connection(self._close_persistent_connection)

            # Normal connection loss needs the same pacing as an exception.
            if not self._stop_reconnect.is_set():
                _LOG.debug(
                    "[%s] Reconnecting in %s seconds",
                    self.log_id,
                    self._backoff_current,
                )
                try:
                    await asyncio.wait_for(
                        self._stop_reconnect.wait(), timeout=self._backoff_current
                    )
                except asyncio.TimeoutError:
                    pass

                self._backoff_current = min(
                    self._backoff_current * self._backoff_factor, self._backoff_max
                )

    @abstractmethod
    async def establish_connection(self) -> Any:
        """
        Establish connection to device.

        :return: Connection object
        """

    @abstractmethod
    async def close_connection(self) -> None:
        """Close the connection."""

    @abstractmethod
    async def maintain_connection(self) -> None:
        """
        Maintain the connection.

        This method should block while the connection is active.
        Return when connection is lost or should be closed.
        """
