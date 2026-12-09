"""Tests for device interface classes."""

import asyncio
from unittest.mock import AsyncMock, Mock, patch

import pytest

from ucapi_framework.device import (
    BaseDeviceInterface,
    DeviceEvents,
    ExternalClientDevice,
    PollingDevice,
    PersistentConnectionDevice,
    StatelessHTTPDevice,
    WebSocketDevice,
)


class ConcreteStatelessHTTPDevice(StatelessHTTPDevice):
    """Concrete implementation for testing."""

    @property
    def identifier(self) -> str:
        return self.device_config.identifier

    @property
    def name(self) -> str:
        return self.device_config.name

    @property
    def address(self) -> str:
        return self.device_config.address

    @property
    def log_id(self) -> str:
        return f"{self.name}[{self.identifier}]"

    async def verify_connection(self) -> None:
        """Verify connection by making a simple HTTP request."""
        await self._http_request("GET", f"http://{self.address}/status")


class ConcretePollingDevice(PollingDevice):
    """Concrete implementation for testing."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.poll_count = 0
        self.connection_established = False

    @property
    def identifier(self) -> str:
        return self.device_config.identifier

    @property
    def name(self) -> str:
        return self.device_config.name

    @property
    def address(self) -> str:
        return self.device_config.address

    @property
    def log_id(self) -> str:
        return f"{self.name}[{self.identifier}]"

    async def establish_connection(self) -> None:
        """Establish connection."""
        self.connection_established = True

    async def poll_device(self) -> None:
        """Poll the device."""
        self.poll_count += 1
        self.events.emit(
            DeviceEvents.UPDATE, self.identifier, {"count": self.poll_count}
        )


class ConcreteWebSocketDevice(WebSocketDevice):
    """Concrete implementation for testing."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.messages_received = []
        self.ws_closed = False
        self.ping_count = 0

    @property
    def identifier(self) -> str:
        return self.device_config.identifier

    @property
    def name(self) -> str:
        return self.device_config.name

    @property
    def address(self) -> str:
        return self.device_config.address

    @property
    def log_id(self) -> str:
        return f"{self.name}[{self.identifier}]"

    async def create_websocket(self):
        """Create WebSocket connection."""
        mock_ws = Mock()
        return mock_ws

    async def close_websocket(self) -> None:
        """Close WebSocket."""
        self.ws_closed = True

    async def receive_message(self):
        """Receive message from WebSocket."""
        # Add small delay to allow async operations to progress
        await asyncio.sleep(0.01)
        # Simulate receiving a few messages then closing
        if len(self.messages_received) < 3:
            return {"type": "update", "count": len(self.messages_received) + 1}
        return None

    async def handle_message(self, message) -> None:
        """Handle incoming message."""
        self.messages_received.append(message)
        self.events.emit(DeviceEvents.UPDATE, self.identifier, message)

    async def send_ping(self) -> None:
        """Send ping to WebSocket."""
        self.ping_count += 1


class ConcretePersistentConnectionDevice(PersistentConnectionDevice):
    """Concrete implementation for testing."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.connection_established = False
        self.connection_closed = False
        self.maintain_count = 0

    @property
    def identifier(self) -> str:
        return self.device_config.identifier

    @property
    def name(self) -> str:
        return self.device_config.name

    @property
    def address(self) -> str:
        return self.device_config.address

    @property
    def log_id(self) -> str:
        return f"{self.name}[{self.identifier}]"

    async def establish_connection(self):
        """Establish connection."""
        self.connection_established = True
        return Mock()

    async def close_connection(self) -> None:
        """Close connection."""
        self.connection_closed = True

    async def maintain_connection(self) -> None:
        """Maintain connection."""
        self.maintain_count += 1
        # Simulate connection for a bit then close
        await asyncio.sleep(0.1)


class TestBaseDeviceInterface:
    """Tests for BaseDeviceInterface."""

    def test_init(self, mock_device_config, event_loop):
        """Test device initialization."""

        class MinimalDevice(BaseDeviceInterface):
            @property
            def identifier(self):
                return "test"

            @property
            def name(self):
                return "Test"

            @property
            def address(self):
                return "192.168.1.1"

            @property
            def log_id(self):
                return "test"

            @property
            def is_connected(self):
                return False

            async def connect(self):
                pass

            async def disconnect(self):
                pass

        device = MinimalDevice(mock_device_config, loop=event_loop)

        assert device.device_config == mock_device_config
        assert device.events is not None
        assert device.state is None

    def test_init_with_config_manager(self, mock_device_config, event_loop):
        """Test device initialization with config manager."""

        class MinimalDevice(BaseDeviceInterface):
            @property
            def identifier(self):
                return "test"

            @property
            def name(self):
                return "Test"

            @property
            def address(self):
                return "192.168.1.1"

            @property
            def log_id(self):
                return "test"

            @property
            def is_connected(self):
                return False

            async def connect(self):
                pass

            async def disconnect(self):
                pass

        mock_config_manager = Mock()
        device = MinimalDevice(
            mock_device_config, loop=event_loop, config_manager=mock_config_manager
        )

        assert device._config_manager == mock_config_manager

    def test_device_config_property(self, mock_device_config, event_loop):
        """Test device_config property."""

        class MinimalDevice(BaseDeviceInterface):
            @property
            def identifier(self):
                return "test"

            @property
            def name(self):
                return "Test"

            @property
            def address(self):
                return "192.168.1.1"

            @property
            def log_id(self):
                return "test"

            @property
            def is_connected(self):
                return False

            async def connect(self):
                pass

            async def disconnect(self):
                pass

        device = MinimalDevice(mock_device_config, loop=event_loop)
        assert device.device_config == mock_device_config

    def test_update_config_with_manager(self, mock_device_config, event_loop):
        """Test updating config with config manager."""

        class MinimalDevice(BaseDeviceInterface):
            @property
            def identifier(self):
                return "test"

            @property
            def name(self):
                return "Test"

            @property
            def address(self):
                return "192.168.1.1"

            @property
            def log_id(self):
                return "test"

            @property
            def is_connected(self):
                return False

            async def connect(self):
                pass

            async def disconnect(self):
                pass

        mock_config_manager = Mock()
        mock_config_manager.update = Mock(return_value=True)
        device = MinimalDevice(
            mock_device_config, loop=event_loop, config_manager=mock_config_manager
        )

        # Update existing attribute
        result = device.update_config(identifier="new_id")
        assert result is True
        assert mock_device_config.identifier == "new_id"
        mock_config_manager.update.assert_called_once_with(mock_device_config)

    def test_update_config_without_manager(self, mock_device_config, event_loop):
        """Test updating config without config manager."""

        class MinimalDevice(BaseDeviceInterface):
            @property
            def identifier(self):
                return "test"

            @property
            def name(self):
                return "Test"

            @property
            def address(self):
                return "192.168.1.1"

            @property
            def log_id(self):
                return "test"

            @property
            def is_connected(self):
                return False

            async def connect(self):
                pass

            async def disconnect(self):
                pass

        device = MinimalDevice(mock_device_config, loop=event_loop)

        # Update existing attribute
        result = device.update_config(identifier="new_id")
        assert result is False  # No config manager
        assert mock_device_config.identifier == "new_id"

    def test_update_config_nonexistent_attribute(self, mock_device_config, event_loop):
        """Test updating non-existent config attribute raises error."""

        class MinimalDevice(BaseDeviceInterface):
            @property
            def identifier(self):
                return "test"

            @property
            def name(self):
                return "Test"

            @property
            def address(self):
                return "192.168.1.1"

            @property
            def log_id(self):
                return "test"

            @property
            def is_connected(self):
                return False

            async def connect(self):
                pass

            async def disconnect(self):
                pass

        device = MinimalDevice(mock_device_config, loop=event_loop)

        with pytest.raises(AttributeError, match="does not exist"):
            device.update_config(nonexistent_field="value")

    def test_update_config_multiple_fields(self, mock_device_config, event_loop):
        """Test updating multiple config fields at once."""

        class MinimalDevice(BaseDeviceInterface):
            @property
            def identifier(self):
                return "test"

            @property
            def name(self):
                return "Test"

            @property
            def address(self):
                return "192.168.1.1"

            @property
            def log_id(self):
                return "test"

            @property
            def is_connected(self):
                return False

            async def connect(self):
                pass

            async def disconnect(self):
                pass

        mock_config_manager = Mock()
        mock_config_manager.update = Mock(return_value=True)
        device = MinimalDevice(
            mock_device_config, loop=event_loop, config_manager=mock_config_manager
        )

        result = device.update_config(identifier="new_id", name="New Name")
        assert result is True
        assert mock_device_config.identifier == "new_id"
        assert mock_device_config.name == "New Name"

    def test_state_property(self, mock_device_config, event_loop):
        """Test state property."""

        class StateDevice(BaseDeviceInterface):
            @property
            def identifier(self):
                return "test"

            @property
            def name(self):
                return "Test"

            @property
            def address(self):
                return "192.168.1.1"

            @property
            def log_id(self):
                return "test"

            @property
            def is_connected(self):
                return self._state == "connected"

            async def connect(self):
                self._state = "connected"

            async def disconnect(self):
                self._state = "disconnected"

        device = StateDevice(mock_device_config, loop=event_loop)
        assert device.state is None

        event_loop.run_until_complete(device.connect())
        assert device.state == "connected"


class TestStatelessHTTPDevice:
    """Tests for StatelessHTTPDevice."""

    @pytest.mark.asyncio
    async def test_connect_success(self, mock_device_config, event_loop):
        """Test successful connection."""
        device = ConcreteStatelessHTTPDevice(mock_device_config, loop=event_loop)

        events_emitted = []
        device.events.on(
            DeviceEvents.CONNECTING,
            lambda *args: events_emitted.append(("connecting", args)),
        )
        device.events.on(
            DeviceEvents.CONNECTED,
            lambda *args: events_emitted.append(("connected", args)),
        )

        with patch.object(device, "verify_connection", new=AsyncMock()):
            await device.connect()

        assert device._is_connected is True
        assert len(events_emitted) == 2
        assert events_emitted[0][0] == "connecting"
        assert events_emitted[1][0] == "connected"

    @pytest.mark.asyncio
    async def test_connect_failure(self, mock_device_config, event_loop):
        """Test connection failure."""
        device = ConcreteStatelessHTTPDevice(mock_device_config, loop=event_loop)

        events_emitted = []
        device.events.on(
            DeviceEvents.ERROR, lambda *args: events_emitted.append(("error", args))
        )

        with patch.object(
            device,
            "verify_connection",
            new=AsyncMock(side_effect=Exception("Connection failed")),
        ):
            await device.connect()

        assert device._is_connected is False
        assert len([e for e in events_emitted if e[0] == "error"]) == 1

    @pytest.mark.asyncio
    async def test_disconnect(self, mock_device_config, event_loop):
        """Test disconnection."""
        device = ConcreteStatelessHTTPDevice(mock_device_config, loop=event_loop)

        with patch.object(device, "verify_connection", new=AsyncMock()):
            await device.connect()

        events_emitted = []
        device.events.on(
            DeviceEvents.DISCONNECTED,
            lambda *args: events_emitted.append(("disconnected", args)),
        )

        await device.disconnect()

        assert device._is_connected is False
        assert len(events_emitted) == 1


class TestPollingDevice:
    """Tests for PollingDevice."""

    @pytest.mark.asyncio
    async def test_connect_starts_polling(self, mock_device_config, event_loop):
        """Test that connect starts the polling loop."""
        device = ConcretePollingDevice(
            mock_device_config, loop=event_loop, poll_interval=0.1
        )

        await device.connect()
        await asyncio.sleep(0.25)  # Wait for a few polls

        assert device.connection_established is True
        assert device.poll_count > 0

        await device.disconnect()

    @pytest.mark.asyncio
    async def test_disconnect_stops_polling(self, mock_device_config, event_loop):
        """Test that disconnect stops the polling loop."""
        device = ConcretePollingDevice(
            mock_device_config, loop=event_loop, poll_interval=0.1
        )

        await device.connect()
        await asyncio.sleep(0.15)

        poll_count_before = device.poll_count
        await device.disconnect()
        await asyncio.sleep(0.15)

        # Poll count should not increase after disconnect
        assert device.poll_count == poll_count_before

    @pytest.mark.asyncio
    async def test_poll_emits_update_events(self, mock_device_config, event_loop):
        """Test that polling emits update events."""
        device = ConcretePollingDevice(
            mock_device_config, loop=event_loop, poll_interval=0.1
        )

        updates_received = []
        device.events.on(
            DeviceEvents.UPDATE, lambda *args: updates_received.append(args)
        )

        await device.connect()
        await asyncio.sleep(0.25)
        await device.disconnect()

        assert len(updates_received) > 0

    @pytest.mark.asyncio
    async def test_multiple_connect_calls(self, mock_device_config, event_loop):
        """Test that multiple connect calls don't create multiple polling tasks."""
        device = ConcretePollingDevice(
            mock_device_config, loop=event_loop, poll_interval=0.1
        )

        await device.connect()
        first_task = device._poll_task

        await device.connect()  # Second connect
        second_task = device._poll_task

        # Should be the same task
        assert first_task == second_task

        await device.disconnect()

    @pytest.mark.asyncio
    async def test_connect_error_handling(self, mock_device_config, event_loop):
        """Test error handling during connection."""

        class FailingPollingDevice(ConcretePollingDevice):
            async def establish_connection(self):
                raise ConnectionError("Connection failed")

        device = FailingPollingDevice(
            mock_device_config, loop=event_loop, poll_interval=0.1
        )

        error_events = []
        device.events.on(DeviceEvents.ERROR, lambda *args: error_events.append(args))

        await device.connect()
        await asyncio.sleep(0.1)

        assert len(error_events) > 0
        assert "Connection failed" in str(error_events[0])

        await device.disconnect()

    @pytest.mark.asyncio
    async def test_poll_error_handling(self, mock_device_config, event_loop):
        """Test error handling during polling."""

        class FailingPollDevice(ConcretePollingDevice):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.poll_attempts = 0

            async def poll_device(self):
                self.poll_attempts += 1
                if self.poll_attempts == 1:
                    raise RuntimeError("Poll failed")
                # Second poll succeeds
                await super().poll_device()

        device = FailingPollDevice(
            mock_device_config, loop=event_loop, poll_interval=0.1
        )

        await device.connect()
        await asyncio.sleep(0.25)  # Wait for multiple polls
        await device.disconnect()

        # Should have attempted multiple times despite error
        assert device.poll_attempts > 1


class TestWebSocketDevice:
    """Tests for WebSocketDevice."""

    @pytest.mark.asyncio
    async def test_connect_establishes_websocket(self, mock_device_config, event_loop):
        """Test that connect establishes WebSocket connection."""
        # Disable reconnection for simple test
        device = ConcreteWebSocketDevice(
            mock_device_config, loop=event_loop, reconnect=False
        )

        events_emitted = []
        device.events.on(
            DeviceEvents.CONNECTED,
            lambda *args: events_emitted.append(("connected", args)),
        )

        # Start connection task
        await device.connect()
        # Give it time to establish connection and emit CONNECTED event
        await asyncio.sleep(0.05)

        # Verify CONNECTED event was emitted
        assert len(events_emitted) == 1

        # Clean up
        await device.disconnect()

    @pytest.mark.asyncio
    async def test_disconnect_closes_websocket(self, mock_device_config, event_loop):
        """Test that disconnect closes WebSocket."""
        # Disable reconnection for simple test
        device = ConcreteWebSocketDevice(
            mock_device_config, loop=event_loop, reconnect=False
        )

        await device.connect()
        await asyncio.sleep(0.05)  # Let connection establish
        await device.disconnect()

        # Verify close_websocket was called
        assert device.ws_closed is True
        assert device._ws is None

    @pytest.mark.asyncio
    async def test_message_loop_receives_messages(self, mock_device_config, event_loop):
        """Test that message loop receives and handles messages."""
        # Disable reconnection for simple test
        device = ConcreteWebSocketDevice(
            mock_device_config, loop=event_loop, reconnect=False
        )

        await device.connect()
        await asyncio.sleep(0.2)  # Let message loop process
        await device.disconnect()

        # Should have received 3 messages before closing
        assert len(device.messages_received) == 3

    @pytest.mark.asyncio
    async def test_message_loop_emits_update_events(
        self, mock_device_config, event_loop
    ):
        """Test that message loop emits update events."""
        # Disable reconnection for simple test
        device = ConcreteWebSocketDevice(
            mock_device_config, loop=event_loop, reconnect=False
        )

        updates_received = []
        device.events.on(
            DeviceEvents.UPDATE, lambda *args: updates_received.append(args)
        )

        await device.connect()
        await asyncio.sleep(0.2)
        await device.disconnect()

        assert len(updates_received) == 3

    @pytest.mark.asyncio
    async def test_websocket_reconnection_enabled(self, mock_device_config, event_loop):
        """Test WebSocket reconnection with automatic reconnect."""

        class ReconnectingWebSocketDevice(ConcreteWebSocketDevice):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.connection_attempts = 0

            async def create_websocket(self):
                self.connection_attempts += 1
                if self.connection_attempts == 1:
                    # First attempt fails
                    raise ConnectionError("Connection failed")
                # Second attempt succeeds
                return await super().create_websocket()

        device = ReconnectingWebSocketDevice(
            mock_device_config,
            loop=event_loop,
            reconnect=True,
            reconnect_interval=0.1,
        )

        await device.connect()
        await asyncio.sleep(0.3)  # Wait for reconnection

        # Should have tried at least twice
        assert device.connection_attempts >= 2

        await device.disconnect()

    @pytest.mark.asyncio
    async def test_normal_close_cleans_up_before_reconnect(
        self, mock_device_config, event_loop
    ):
        """A clean close must not leak the old socket or reconnect in a tight loop."""

        class ClosingWebSocketDevice(ConcreteWebSocketDevice):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.attempt_times = []
                self.closed_count = 0
                self.second_attempt = asyncio.Event()

            async def create_websocket(self):
                self.attempt_times.append(event_loop.time())
                if len(self.attempt_times) == 2:
                    self.second_attempt.set()
                return Mock()

            async def receive_message(self):
                return None

            async def close_websocket(self):
                self.closed_count += 1

        device = ClosingWebSocketDevice(
            mock_device_config,
            loop=event_loop,
            reconnect_interval=0.05,
            ping_interval=30,
        )

        await device.connect()
        await asyncio.wait_for(device.second_attempt.wait(), timeout=1)

        assert device.closed_count >= 1
        assert device.attempt_times[1] - device.attempt_times[0] >= 0.04
        await device.disconnect()
        assert device._ping_task is None
        assert device._ws is None

    @pytest.mark.asyncio
    async def test_single_connection_stops_ping_on_normal_close(
        self, mock_device_config, event_loop
    ):
        """A one-shot connection releases its ping task when the peer closes."""
        device = ConcreteWebSocketDevice(
            mock_device_config, loop=event_loop, reconnect=False
        )

        await device.connect()
        assert device._ws_task is not None
        await asyncio.wait_for(device._ws_task, timeout=1)

        assert device.ws_closed is True
        assert device._ping_task is None
        assert device._ws is None

    @pytest.mark.asyncio
    async def test_websocket_connection_error_no_reconnect(
        self, mock_device_config, event_loop
    ):
        """Test WebSocket connection error without reconnection."""

        class FailingWebSocketDevice(ConcreteWebSocketDevice):
            async def create_websocket(self):
                raise ConnectionError("Connection failed")

        device = FailingWebSocketDevice(
            mock_device_config, loop=event_loop, reconnect=False
        )

        error_events = []
        device.events.on(DeviceEvents.ERROR, lambda *args: error_events.append(args))

        await device.connect()
        await asyncio.sleep(0.1)

        assert len(error_events) > 0
        assert "Connection failed" in str(error_events[0])

        await device.disconnect()

    @pytest.mark.asyncio
    async def test_websocket_ping_enabled(self, mock_device_config, event_loop):
        """Test WebSocket ping functionality."""

        class LongRunningWebSocketDevice(ConcreteWebSocketDevice):
            """Device that keeps connection alive longer."""

            async def receive_message(self):
                await asyncio.sleep(0.05)
                # Keep returning messages to stay in loop
                if len(self.messages_received) < 10:
                    return {"type": "update", "count": len(self.messages_received) + 1}
                return None

        device = LongRunningWebSocketDevice(
            mock_device_config,
            loop=event_loop,
            reconnect=False,
            ping_interval=0.05,
            ping_timeout=5,
        )

        await device.connect()
        await asyncio.sleep(0.25)  # Wait for pings

        # Verify ping was called
        assert device.ping_count >= 1

        await device.disconnect()

    @pytest.mark.asyncio
    async def test_websocket_multiple_connect_ignored(
        self, mock_device_config, event_loop
    ):
        """Test that multiple connect calls are ignored when already connecting."""
        device = ConcreteWebSocketDevice(
            mock_device_config, loop=event_loop, reconnect=False
        )

        await device.connect()
        first_task = device._ws_task

        # Try to connect again while already connected
        await device.connect()
        second_task = device._ws_task

        # Should be the same task
        assert first_task == second_task

        await device.disconnect()

    @pytest.mark.asyncio
    async def test_websocket_message_loop_error(self, mock_device_config, event_loop):
        """Test error handling in message loop."""

        class ErrorMessageDevice(ConcreteWebSocketDevice):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.message_count = 0

            async def handle_message(self, message):
                self.message_count += 1
                if self.message_count == 1:
                    raise RuntimeError("Message handling error")
                await super().handle_message(message)

        device = ErrorMessageDevice(
            mock_device_config, loop=event_loop, reconnect=False
        )

        error_logged = []

        # Mock the logger to verify error was logged
        with patch("ucapi_framework.device._LOG") as mock_log:
            mock_log.error = Mock(side_effect=lambda *args: error_logged.append(args))

            await device.connect()
            await asyncio.sleep(0.2)
            await device.disconnect()

        # Should have logged at least one error
        assert len(error_logged) > 0
        # Should have received at least the first message that caused error
        assert device.message_count >= 1

    @pytest.mark.asyncio
    async def test_websocket_close_error_handling(self, mock_device_config, event_loop):
        """Test error handling when closing websocket."""

        class CloseErrorDevice(ConcreteWebSocketDevice):
            async def close_websocket(self):
                raise RuntimeError("Close error")

        device = CloseErrorDevice(mock_device_config, loop=event_loop, reconnect=False)

        await device.connect()
        await asyncio.sleep(0.05)
        # Should not raise exception
        await device.disconnect()

    @pytest.mark.asyncio
    async def test_websocket_is_connected_property(
        self, mock_device_config, event_loop
    ):
        """Test is_connected property."""

        class LongRunningWebSocketDevice(ConcreteWebSocketDevice):
            """Device that keeps connection alive longer."""

            async def receive_message(self):
                await asyncio.sleep(0.05)
                # Keep returning messages to stay connected
                if len(self.messages_received) < 10:
                    return {"type": "update", "count": len(self.messages_received) + 1}
                return None

        device = LongRunningWebSocketDevice(
            mock_device_config, loop=event_loop, reconnect=False
        )

        assert device.is_connected is False

        # Track connected events
        connected_events = []
        device.events.on(
            DeviceEvents.CONNECTED, lambda *args: connected_events.append(args)
        )

        await device.connect()
        await asyncio.sleep(0.1)  # Wait for connection to establish

        # Verify we got connected event
        assert len(connected_events) > 0
        assert device.is_connected is True

        await device.disconnect()
        assert device.is_connected is False


class TestPersistentConnectionDevice:
    """Tests for PersistentConnectionDevice."""

    @pytest.mark.asyncio
    async def test_connect_establishes_connection(self, mock_device_config, event_loop):
        """Test that connect establishes persistent connection."""
        device = ConcretePersistentConnectionDevice(mock_device_config, loop=event_loop)

        events_emitted = []
        device.events.on(
            DeviceEvents.CONNECTED,
            lambda *args: events_emitted.append(("connected", args)),
        )

        await device.connect()
        await asyncio.sleep(0.05)  # Let connection establish

        assert device.connection_established is True
        assert len(events_emitted) >= 1

        await device.disconnect()

    @pytest.mark.asyncio
    async def test_disconnect_closes_connection(self, mock_device_config, event_loop):
        """Test that disconnect closes the connection."""
        device = ConcretePersistentConnectionDevice(mock_device_config, loop=event_loop)

        await device.connect()
        await asyncio.sleep(0.05)
        await device.disconnect()

        assert device.connection_closed is True

    @pytest.mark.asyncio
    async def test_maintain_connection_called(self, mock_device_config, event_loop):
        """Test that maintain_connection is called after connection."""
        device = ConcretePersistentConnectionDevice(mock_device_config, loop=event_loop)

        await device.connect()
        await asyncio.sleep(0.15)  # Let maintain run
        await device.disconnect()

        assert device.maintain_count >= 1

    @pytest.mark.asyncio
    async def test_connection_error_emitted(self, mock_device_config, event_loop):
        """Test that connection errors are emitted as events."""

        class AlwaysFailingDevice(ConcretePersistentConnectionDevice):
            async def establish_connection(self):
                raise Exception("Always fails")

        device = AlwaysFailingDevice(mock_device_config, loop=event_loop)

        error_events = []
        device.events.on(DeviceEvents.ERROR, lambda *args: error_events.append(args))

        await device.connect()
        await asyncio.sleep(0.1)  # Wait for error
        await device.disconnect()

        assert len(error_events) >= 1

    @pytest.mark.asyncio
    async def test_backoff_increases_on_errors(self, mock_device_config, event_loop):
        """Test that backoff increases exponentially on connection errors."""

        class FailingDevice(ConcretePersistentConnectionDevice):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.attempt_count = 0

            async def establish_connection(self):
                self.attempt_count += 1
                raise ConnectionError("Connection failed")

        from ucapi_framework.device import BACKOFF_SEC

        device = FailingDevice(mock_device_config, loop=event_loop, backoff_max=1)

        await device.connect()
        # Wait for initial attempt + backoff + second attempt
        await asyncio.sleep(BACKOFF_SEC + 0.5)
        await device.disconnect()

        # Should have made at least 2 attempts
        assert device.attempt_count >= 2

    @pytest.mark.asyncio
    async def test_disconnect_stops_reconnection(self, mock_device_config, event_loop):
        """Test that disconnect stops reconnection attempts."""

        class QuickFailDevice(ConcretePersistentConnectionDevice):
            async def maintain_connection(self):
                await asyncio.sleep(0.05)
                raise ConnectionError("Lost connection")

        device = QuickFailDevice(mock_device_config, loop=event_loop)

        await device.connect()
        await asyncio.sleep(0.1)

        # Disconnect should stop reconnection
        await device.disconnect()

        assert device._stop_reconnect.is_set()
        assert device._reconnect_task is None


class ConcreteWebSocketPollingDevice:
    """Concrete implementation for testing WebSocketPollingDevice."""

    def __init__(self, *args, **kwargs):
        from ucapi_framework.device import WebSocketPollingDevice

        # Need to create a dynamic class since we can't import at module level
        class _ConcreteImpl(WebSocketPollingDevice):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.poll_count = 0
                self.messages_received = []
                self._ws_should_fail = False
                self._message_queue: list = []
                self.ws_create_count = 0
                self.ws_close_count = 0
                self.connection_established = False

            @property
            def identifier(self):
                return self.device_config.identifier

            @property
            def name(self):
                return self.device_config.name

            @property
            def address(self):
                return self.device_config.address

            @property
            def log_id(self):
                return f"{self.name}[{self.identifier}]"

            async def establish_connection(self):
                """Required by PollingDevice parent class."""
                self.connection_established = True

            async def create_websocket(self):
                self.ws_create_count += 1
                if hasattr(self, "_ws_should_fail") and self._ws_should_fail:
                    raise ConnectionError("WebSocket connection failed")
                mock_ws = AsyncMock()
                mock_ws.closed = False
                return mock_ws

            async def close_websocket(self):
                self.ws_close_count += 1
                if self._ws:
                    self._ws.closed = True

            async def receive_message(self):
                # Simulate receiving messages
                if hasattr(self, "_message_queue") and self._message_queue:
                    msg = self._message_queue.pop(0)
                    await asyncio.sleep(0.01)  # Small delay to allow async operations
                    return msg
                # Keep connection alive by waiting
                await asyncio.sleep(0.05)
                # Check if we should close
                if self._stop_ws.is_set():
                    return None
                # Return a heartbeat to keep connection alive
                return {"type": "heartbeat"}

            async def handle_message(self, message):
                self.messages_received.append(message)

            async def poll_device(self):
                self.poll_count += 1
                # Simulate state update
                self._state = {"poll_count": self.poll_count}
                self.events.emit(DeviceEvents.UPDATE, self.identifier, self._state)

        self.cls = _ConcreteImpl
        self.instance = _ConcreteImpl(*args, **kwargs)

    def __getattr__(self, name):
        return getattr(self.instance, name)


class TestWebSocketPollingDevice:
    """Tests for WebSocketPollingDevice."""

    @pytest.mark.asyncio
    async def test_connect_starts_both_tasks(self):
        """Test that connect starts both WebSocket and polling tasks."""
        device_config = Mock()
        device_config.identifier = "test-ws-poll-1"
        device_config.name = "Test WS+Poll Device"
        device_config.address = "192.168.1.100"

        device_wrapper = ConcreteWebSocketPollingDevice(
            device_config, poll_interval=0.1
        )
        device = device_wrapper.instance

        # Track events
        connected_events = []
        device.events.on(
            DeviceEvents.CONNECTED, lambda *args: connected_events.append(args)
        )

        await device.connect()
        await asyncio.sleep(0.2)  # Wait for tasks to start

        # Both tasks should be running
        assert device._ws_task is not None
        assert device._poll_task is not None
        assert not device._ws_task.done()
        assert not device._poll_task.done()

        # Should have polled at least once
        assert device.poll_count > 0

        # WebSocket should be connected
        assert device.is_websocket_connected

        await device.disconnect()

    @pytest.mark.asyncio
    async def test_polling_continues_when_websocket_fails(self):
        """Test that polling continues even when WebSocket fails."""
        device_config = Mock()
        device_config.identifier = "test-ws-poll-2"
        device_config.name = "Test WS+Poll Device"
        device_config.address = "192.168.1.101"

        device_wrapper = ConcreteWebSocketPollingDevice(
            device_config, poll_interval=0.1
        )
        device = device_wrapper.instance
        device._ws_should_fail = True  # Make WebSocket fail

        await device.connect()
        await asyncio.sleep(0.3)  # Wait for polling

        # Polling should work even though WebSocket failed
        assert device.poll_count > 0
        assert not device.is_websocket_connected

        await device.disconnect()

    @pytest.mark.asyncio
    async def test_disconnect_stops_websocket_keeps_polling(self):
        """Test that disconnect stops WebSocket but keeps polling by default."""
        device_config = Mock()
        device_config.identifier = "test-ws-poll-3"
        device_config.name = "Test WS+Poll Device"
        device_config.address = "192.168.1.102"

        device_wrapper = ConcreteWebSocketPollingDevice(
            device_config, poll_interval=0.1
        )
        device = device_wrapper.instance

        await device.connect()
        await asyncio.sleep(0.2)

        initial_poll_count = device.poll_count

        await device.disconnect()
        # Give tasks time to settle
        await asyncio.sleep(0.1)

        # WebSocket task should be stopped
        assert device._ws_task is None or device._ws_task.done()
        # But polling should continue
        assert device._poll_task is not None
        assert not device._poll_task.done()

        # Polling should continue after disconnect
        await asyncio.sleep(0.2)
        assert device.poll_count > initial_poll_count

        # Clean up
        await device.disconnect_all()

    @pytest.mark.asyncio
    async def test_disconnect_all_stops_both_tasks(self):
        """Test that disconnect_all stops both WebSocket and polling."""
        device_config = Mock()
        device_config.identifier = "test-ws-poll-3b"
        device_config.name = "Test WS+Poll Device"
        device_config.address = "192.168.1.102"

        device_wrapper = ConcreteWebSocketPollingDevice(
            device_config, poll_interval=0.1
        )
        device = device_wrapper.instance

        await device.connect()
        await asyncio.sleep(0.2)

        initial_poll_count = device.poll_count

        await device.disconnect_all()
        # Give tasks time to fully stop
        await asyncio.sleep(0.1)

        # Both tasks should be stopped
        assert device._ws_task is None or device._ws_task.done()
        assert device._poll_task is None or device._poll_task.done()

        # No more polling after disconnect_all (allow one in-flight poll to complete)
        final_poll_count = device.poll_count
        assert final_poll_count <= initial_poll_count + 1

        # Wait and verify polling actually stopped
        await asyncio.sleep(0.2)
        assert device.poll_count == final_poll_count

    @pytest.mark.asyncio
    async def test_disconnect_with_keep_polling_false(self):
        """Test that disconnect stops both when keep_polling_on_disconnect=False."""
        device_config = Mock()
        device_config.identifier = "test-ws-poll-3c"
        device_config.name = "Test WS+Poll Device"
        device_config.address = "192.168.1.102"

        device_wrapper = ConcreteWebSocketPollingDevice(
            device_config, poll_interval=0.1, keep_polling_on_disconnect=False
        )
        device = device_wrapper.instance

        await device.connect()
        await asyncio.sleep(0.2)

        initial_poll_count = device.poll_count

        await device.disconnect()
        # Give tasks time to fully stop
        await asyncio.sleep(0.1)

        # Both tasks should be stopped
        assert device._ws_task is None or device._ws_task.done()
        assert device._poll_task is None or device._poll_task.done()

        # No more polling after disconnect
        final_poll_count = device.poll_count
        assert final_poll_count <= initial_poll_count + 1

        # Wait and verify polling actually stopped
        await asyncio.sleep(0.2)
        assert device.poll_count == final_poll_count

    @pytest.mark.asyncio
    async def test_websocket_messages_handled(self):
        """Test that WebSocket messages are handled correctly."""
        device_config = Mock()
        device_config.identifier = "test-ws-poll-4"
        device_config.name = "Test WS+Poll Device"
        device_config.address = "192.168.1.103"

        device_wrapper = ConcreteWebSocketPollingDevice(
            device_config,
            poll_interval=1.0,  # Long interval to avoid interference
        )
        device = device_wrapper.instance
        device._message_queue = ["message1", "message2", "message3"]

        await device.connect()
        await asyncio.sleep(0.3)  # Wait for messages to be processed

        # Messages should be handled
        assert len(device.messages_received) > 0

        await device.disconnect()

    @pytest.mark.asyncio
    async def test_websocket_state_property(self):
        """Test the is_websocket_connected property."""
        device_config = Mock()
        device_config.identifier = "test-ws-poll-5"
        device_config.name = "Test WS+Poll Device"
        device_config.address = "192.168.1.104"

        device_wrapper = ConcreteWebSocketPollingDevice(
            device_config, poll_interval=1.0
        )
        device = device_wrapper.instance

        # Not connected initially
        assert not device.is_websocket_connected

        await device.connect()
        await asyncio.sleep(0.1)

        # WebSocket should be connected
        assert device.is_websocket_connected

        await device.disconnect()
        await asyncio.sleep(0.1)

        # Should be disconnected
        assert not device.is_websocket_connected

    @pytest.mark.asyncio
    async def test_multiple_connect_calls_ignored(self):
        """Test that multiple connect calls are ignored."""
        device_config = Mock()
        device_config.identifier = "test-ws-poll-6"
        device_config.name = "Test WS+Poll Device"
        device_config.address = "192.168.1.105"

        device_wrapper = ConcreteWebSocketPollingDevice(
            device_config, poll_interval=0.2
        )
        device = device_wrapper.instance

        await device.connect()
        await asyncio.sleep(0.1)

        initial_ws_task = device._ws_task
        initial_poll_task = device._poll_task

        # Second connect should be ignored
        await device.connect()

        assert device._ws_task is initial_ws_task
        assert device._poll_task is initial_poll_task

        await device.disconnect()

    @pytest.mark.asyncio
    async def test_poll_emits_update_events(self):
        """Test that polling emits UPDATE events."""
        device_config = Mock()
        device_config.identifier = "test-ws-poll-7"
        device_config.name = "Test WS+Poll Device"
        device_config.address = "192.168.1.106"

        device_wrapper = ConcreteWebSocketPollingDevice(
            device_config, poll_interval=0.1
        )
        device = device_wrapper.instance

        update_events = []
        device.events.on(DeviceEvents.UPDATE, lambda *args: update_events.append(args))

        await device.connect()
        await asyncio.sleep(0.3)  # Wait for multiple polls

        # Should have received update events
        assert len(update_events) > 0

        await device.disconnect()


class TestDeviceEvents:
    """Tests for DeviceEvents enum."""

    def test_device_events_values(self):
        """Test that DeviceEvents enum has expected values."""
        assert DeviceEvents.CONNECTING == "DEVICE_CONNECTING"
        assert DeviceEvents.CONNECTED == "DEVICE_CONNECTED"
        assert DeviceEvents.DISCONNECTED == "DEVICE_DISCONNECTED"
        assert DeviceEvents.PAIRED == "DEVICE_PAIRED"
        assert DeviceEvents.ERROR == "DEVICE_ERROR"
        assert DeviceEvents.UPDATE == "DEVICE_UPDATE"


class ConcreteExternalClientDevice(ExternalClientDevice):
    """Concrete implementation for testing ExternalClientDevice."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._mock_client_connected = False
        self.create_client_called = 0
        self.connect_client_called = 0
        self.disconnect_client_called = 0
        self.connect_client_should_fail = False

    @property
    def identifier(self) -> str:
        return self.device_config.identifier

    @property
    def name(self) -> str:
        return self.device_config.name

    @property
    def address(self) -> str:
        return self.device_config.address

    @property
    def log_id(self) -> str:
        return f"{self.name}[{self.identifier}]"

    async def create_client(self):
        """Create the mock client."""
        self.create_client_called += 1
        return Mock()

    async def connect_client(self) -> None:
        """Connect the mock client."""
        self.connect_client_called += 1
        if self.connect_client_should_fail:
            raise ConnectionError("Mock connection failed")
        self._mock_client_connected = True

    async def disconnect_client(self) -> None:
        """Disconnect the mock client."""
        self.disconnect_client_called += 1
        self._mock_client_connected = False

    def check_client_connected(self) -> bool:
        """Check if mock client is connected."""
        return self._mock_client_connected


class TestExternalClientDevice:
    """Tests for ExternalClientDevice class."""

    @pytest.mark.asyncio
    async def test_connect_creates_client_and_starts_watchdog(self):
        """Test that connect creates client and starts watchdog."""
        device_config = Mock()
        device_config.identifier = "test-ext-1"
        device_config.name = "Test External Device"
        device_config.address = "192.168.1.100"

        device = ConcreteExternalClientDevice(device_config, watchdog_interval=60)

        events = []
        device.events.on(
            DeviceEvents.CONNECTING, lambda *args: events.append(("CONNECTING", args))
        )
        device.events.on(
            DeviceEvents.CONNECTED, lambda *args: events.append(("CONNECTED", args))
        )

        await device.connect()

        assert device.create_client_called == 1
        assert device.connect_client_called == 1
        assert device._is_connected is True
        assert device._watchdog_task is not None
        assert not device._watchdog_task.done()
        assert ("CONNECTING", (device_config.identifier,)) in events
        assert ("CONNECTED", (device_config.identifier,)) in events

        await device.disconnect()

    @pytest.mark.asyncio
    async def test_connect_skips_if_client_already_connected(self):
        """Test that connect skips if external client is already connected."""
        device_config = Mock()
        device_config.identifier = "test-ext-2"
        device_config.name = "Test External Device"
        device_config.address = "192.168.1.100"

        device = ConcreteExternalClientDevice(device_config)

        # Simulate client being already connected externally
        device._mock_client_connected = True

        await device.connect()

        # Should not have called create or connect since client already connected
        assert device.create_client_called == 0
        assert device.connect_client_called == 0

    @pytest.mark.asyncio
    async def test_connect_skips_if_watchdog_running(self):
        """Test that connect skips if watchdog is already running."""
        device_config = Mock()
        device_config.identifier = "test-ext-3"
        device_config.name = "Test External Device"
        device_config.address = "192.168.1.100"

        device = ConcreteExternalClientDevice(device_config, watchdog_interval=60)

        await device.connect()
        initial_client_calls = device.create_client_called

        # Second connect should be ignored
        await device.connect()

        assert device.create_client_called == initial_client_calls

        await device.disconnect()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("initially_connected", [False, True])
    async def test_connect_returns_false_while_watchdog_waits_to_reconnect(
        self, mock_device_config, initially_connected
    ):
        """A running watchdog must not imply a successful connection."""
        device = ConcreteExternalClientDevice(mock_device_config, watchdog_interval=60)
        device.connect_client_should_fail = not initially_connected

        try:
            assert await device.connect() is initially_connected
            watchdog_task = device._watchdog_task
            device._mock_client_connected = False

            assert await device.connect() is False
            assert device.is_connected is False
            assert device.connect_client_called == 1
            assert device._watchdog_task is watchdog_task
        finally:
            await device.disconnect()

    @pytest.mark.asyncio
    async def test_connect_error_emits_error_event(self):
        """Test that connection errors emit ERROR event."""
        device_config = Mock()
        device_config.identifier = "test-ext-4"
        device_config.name = "Test External Device"
        device_config.address = "192.168.1.100"

        device = ConcreteExternalClientDevice(device_config)
        device.connect_client_should_fail = True

        errors = []
        device.events.on(DeviceEvents.ERROR, lambda *args: errors.append(args))

        await device.connect()

        assert device._is_connected is False
        assert len(errors) == 1
        assert "Mock connection failed" in errors[0][1]

    @pytest.mark.asyncio
    async def test_disconnect_stops_watchdog_and_disconnects_client(self):
        """Test that disconnect stops watchdog and disconnects client."""
        device_config = Mock()
        device_config.identifier = "test-ext-5"
        device_config.name = "Test External Device"
        device_config.address = "192.168.1.100"

        device = ConcreteExternalClientDevice(device_config, watchdog_interval=60)

        await device.connect()
        assert device._watchdog_task is not None

        events = []
        device.events.on(DeviceEvents.DISCONNECTED, lambda *args: events.append(args))

        await device.disconnect()

        assert device._watchdog_task is None
        assert device._client is None
        assert device._is_connected is False
        assert device.disconnect_client_called == 1
        assert len(events) == 1

    @pytest.mark.asyncio
    async def test_disconnect_handles_client_disconnect_error(self):
        """Test that disconnect handles errors during client disconnect."""
        device_config = Mock()
        device_config.identifier = "test-ext-6"
        device_config.name = "Test External Device"
        device_config.address = "192.168.1.100"

        device = ConcreteExternalClientDevice(device_config)
        await device.connect()

        # Make disconnect_client raise an exception
        async def failing_disconnect():
            raise RuntimeError("Disconnect failed")

        device.disconnect_client = failing_disconnect

        # Should not raise
        await device.disconnect()

        assert device._client is None
        assert device._is_connected is False

    @pytest.mark.asyncio
    async def test_is_connected_checks_both_internal_and_client_state(self):
        """Test that is_connected checks both internal and client state."""
        device_config = Mock()
        device_config.identifier = "test-ext-7"
        device_config.name = "Test External Device"
        device_config.address = "192.168.1.100"

        device = ConcreteExternalClientDevice(device_config)

        # Not connected at all
        assert device.is_connected is False

        await device.connect()
        assert device.is_connected is True

        # External client disconnects without our knowledge
        device._mock_client_connected = False
        assert device.is_connected is False

        await device.disconnect()

    @pytest.mark.asyncio
    async def test_watchdog_detects_disconnect_and_reconnects(self):
        """Test that watchdog detects connection loss and triggers reconnect."""
        device_config = Mock()
        device_config.identifier = "test-ext-8"
        device_config.name = "Test External Device"
        device_config.address = "192.168.1.100"

        device = ConcreteExternalClientDevice(
            device_config,
            watchdog_interval=0.1,  # Fast watchdog for testing
            reconnect_delay=0.05,
        )

        disconnected_events = []
        connected_events = []
        device.events.on(
            DeviceEvents.DISCONNECTED, lambda *args: disconnected_events.append(args)
        )
        device.events.on(
            DeviceEvents.CONNECTED, lambda *args: connected_events.append(args)
        )

        await device.connect()
        initial_connect_calls = device.connect_client_called
        connected_events.clear()  # Clear initial connect event

        # Simulate external client disconnecting
        device._mock_client_connected = False

        # Wait for watchdog to detect and reconnect
        await asyncio.sleep(0.4)

        assert len(disconnected_events) >= 1
        assert len(connected_events) >= 1
        assert device.connect_client_called > initial_connect_calls
        assert device._is_connected is True

        await device.disconnect()

    @pytest.mark.asyncio
    async def test_reconnect_max_attempts_reached(self):
        """Test that reconnect stops after max attempts."""
        device_config = Mock()
        device_config.identifier = "test-ext-9"
        device_config.name = "Test External Device"
        device_config.address = "192.168.1.100"

        device = ConcreteExternalClientDevice(
            device_config,
            watchdog_interval=0.1,
            reconnect_delay=0.05,
            max_reconnect_attempts=2,
        )

        await device.connect()

        # Make reconnection fail
        device.connect_client_should_fail = True
        device._mock_client_connected = False

        errors = []
        device.events.on(DeviceEvents.ERROR, lambda *args: errors.append(args))

        try:
            # The watchdog must exit rather than start another retry batch.
            assert device._watchdog_task is not None
            await asyncio.wait_for(device._watchdog_task, timeout=1)
            await asyncio.sleep(0.2)

            assert device.connect_client_called == 3
            assert (
                errors.count(
                    (device_config.identifier, "Max reconnection attempts reached")
                )
                == 1
            )
        finally:
            await device.disconnect()

    @pytest.mark.asyncio
    async def test_reconnect_infinite_attempts(self):
        """Test that reconnect continues indefinitely when max_reconnect_attempts=0."""
        device_config = Mock()
        device_config.identifier = "test-ext-10"
        device_config.name = "Test External Device"
        device_config.address = "192.168.1.100"

        device = ConcreteExternalClientDevice(
            device_config,
            watchdog_interval=0.1,
            reconnect_delay=0.05,
            max_reconnect_attempts=0,  # Infinite
        )

        await device.connect()

        # Make reconnection fail initially
        device.connect_client_should_fail = True
        device._mock_client_connected = False

        # Wait a bit for some attempts
        await asyncio.sleep(0.3)

        # Now allow reconnection to succeed
        device.connect_client_should_fail = False

        # Wait for successful reconnect
        await asyncio.sleep(0.3)

        assert device._is_connected is True
        assert device._mock_client_connected is True

        await device.disconnect()

    @pytest.mark.asyncio
    async def test_reconnect_cleans_up_old_client(self):
        """Test that reconnect properly cleans up old client before creating new one."""
        device_config = Mock()
        device_config.identifier = "test-ext-11"
        device_config.name = "Test External Device"
        device_config.address = "192.168.1.100"

        device = ConcreteExternalClientDevice(
            device_config,
            watchdog_interval=0.1,
            reconnect_delay=0.05,
        )

        await device.connect()
        initial_create_calls = device.create_client_called
        initial_disconnect_calls = device.disconnect_client_called

        # Simulate external disconnect
        device._mock_client_connected = False

        # Wait for reconnect
        await asyncio.sleep(0.3)

        # Should have disconnected old client and created new one
        assert device.disconnect_client_called > initial_disconnect_calls
        assert device.create_client_called > initial_create_calls

        await device.disconnect()

    @pytest.mark.asyncio
    async def test_stop_watchdog_task_when_not_running(self):
        """Test that stopping watchdog when not running is safe."""
        device_config = Mock()
        device_config.identifier = "test-ext-12"
        device_config.name = "Test External Device"
        device_config.address = "192.168.1.100"

        device = ConcreteExternalClientDevice(device_config)

        # Should not raise
        await device._stop_watchdog_task()
        assert device._watchdog_task is None

    @pytest.mark.asyncio
    async def test_client_property_accessible(self):
        """Test that the internal client is accessible."""
        device_config = Mock()
        device_config.identifier = "test-ext-13"
        device_config.name = "Test External Device"
        device_config.address = "192.168.1.100"

        device = ConcreteExternalClientDevice(device_config)

        assert device._client is None

        await device.connect()
        assert device._client is not None

        await device.disconnect()
        assert device._client is None

    @pytest.mark.asyncio
    async def test_watchdog_stops_cleanly_on_disconnect(self):
        """Test that watchdog stops cleanly when disconnect is called."""
        device_config = Mock()
        device_config.identifier = "test-ext-14"
        device_config.name = "Test External Device"
        device_config.address = "192.168.1.100"

        device = ConcreteExternalClientDevice(device_config, watchdog_interval=0.1)

        await device.connect()
        watchdog_task = device._watchdog_task
        assert watchdog_task is not None

        await device.disconnect()

        # Watchdog should be cancelled and cleaned up
        assert device._watchdog_task is None
        assert watchdog_task.cancelled() or watchdog_task.done()

    @pytest.mark.asyncio
    async def test_watchdog_disabled(self):
        """Test that watchdog can be disabled."""
        device_config = Mock()
        device_config.identifier = "test-ext-15"
        device_config.name = "Test External Device"
        device_config.address = "192.168.1.100"

        device = ConcreteExternalClientDevice(device_config, enable_watchdog=False)

        await device.connect()

        # Watchdog should not be started
        assert device._watchdog_task is None
        assert device._is_connected is True
        assert device.create_client_called == 1
        assert device.connect_client_called == 1

        await device.disconnect()

    @pytest.mark.asyncio
    async def test_watchdog_disabled_no_auto_reconnect(self):
        """Test that with watchdog disabled, there's no auto-reconnect on disconnect."""
        device_config = Mock()
        device_config.identifier = "test-ext-16"
        device_config.name = "Test External Device"
        device_config.address = "192.168.1.100"

        device = ConcreteExternalClientDevice(device_config, enable_watchdog=False)

        await device.connect()
        initial_connect_calls = device.connect_client_called

        # Simulate external client disconnecting
        device._mock_client_connected = False

        # Wait a bit - no reconnection should happen since watchdog is disabled
        await asyncio.sleep(0.2)

        # Connect calls should not have increased
        assert device.connect_client_called == initial_connect_calls

        await device.disconnect()

    @pytest.mark.asyncio
    async def test_failed_initial_connect_keeps_retrying_until_the_device_is_reachable(
        self,
    ):
        """Test that a first connect that fails (e.g. network not up at boot) is retried by the watchdog."""
        device_config = Mock()
        device_config.identifier = "test-ext-17"
        device_config.name = "Test External Device"
        device_config.address = "192.168.1.100"

        device = ConcreteExternalClientDevice(
            device_config,
            watchdog_interval=0.1,
            reconnect_delay=0.05,
            max_reconnect_attempts=0,
        )
        connected_events = []
        device.events.on(
            DeviceEvents.CONNECTED, lambda *args: connected_events.append(args)
        )

        device.connect_client_should_fail = True
        assert await device.connect() is False
        assert device._is_connected is False

        await asyncio.sleep(0.2)
        device.connect_client_should_fail = False
        await asyncio.sleep(0.4)

        assert device._is_connected is True
        assert connected_events == [(device_config.identifier,)]

        await device.disconnect()

    @pytest.mark.asyncio
    async def test_failed_initial_connect_respects_the_reconnect_attempt_limit(self):
        """Test that retries after a failed first connect stop at max_reconnect_attempts."""
        device_config = Mock()
        device_config.identifier = "test-ext-18"
        device_config.name = "Test External Device"
        device_config.address = "192.168.1.100"

        device = ConcreteExternalClientDevice(
            device_config,
            watchdog_interval=0.05,
            reconnect_delay=0.01,
            max_reconnect_attempts=2,
        )
        errors = []
        device.events.on(DeviceEvents.ERROR, lambda *args: errors.append(args))

        device.connect_client_should_fail = True
        await device.connect()
        try:
            assert device._watchdog_task is not None
            await asyncio.wait_for(device._watchdog_task, timeout=1)
            await asyncio.sleep(0.1)

            assert device.connect_client_called == 3
            assert (
                errors.count(
                    (device_config.identifier, "Max reconnection attempts reached")
                )
                == 1
            )

            # An explicit connect can start a new connection after giving up.
            device.connect_client_should_fail = False
            assert await device.connect() is True
            assert device.is_connected is True
            assert device.connect_client_called == 4
            assert not device._watchdog_task.done()
        finally:
            await device.disconnect()

    @pytest.mark.asyncio
    async def test_failed_initial_connect_does_not_retry_when_reconnection_is_disabled(
        self,
    ):
        """Test that max_reconnect_attempts=None still means no retries after a failed first connect."""
        device_config = Mock()
        device_config.identifier = "test-ext-19"
        device_config.name = "Test External Device"
        device_config.address = "192.168.1.100"

        device = ConcreteExternalClientDevice(
            device_config,
            watchdog_interval=0.05,
            reconnect_delay=0.01,
            max_reconnect_attempts=None,
        )

        device.connect_client_should_fail = True
        await device.connect()
        device.connect_client_should_fail = False
        await asyncio.sleep(0.3)

        assert device.connect_client_called == 1
        assert device._is_connected is False
        assert device._watchdog_task is None

    @pytest.mark.asyncio
    async def test_failed_initial_connect_does_not_retry_when_the_watchdog_is_disabled(
        self,
    ):
        """Test that enable_watchdog=False still means no retries after a failed first connect."""
        device_config = Mock()
        device_config.identifier = "test-ext-20"
        device_config.name = "Test External Device"
        device_config.address = "192.168.1.100"

        device = ConcreteExternalClientDevice(
            device_config, enable_watchdog=False, reconnect_delay=0.01
        )

        device.connect_client_should_fail = True
        await device.connect()
        device.connect_client_should_fail = False
        await asyncio.sleep(0.2)

        assert device.connect_client_called == 1
        assert device._is_connected is False
        assert device._watchdog_task is None

    @pytest.mark.asyncio
    async def test_disconnect_stops_retries_after_a_failed_initial_connect(self):
        """Test that disconnect() stops the retrying started by a failed first connect."""
        device_config = Mock()
        device_config.identifier = "test-ext-21"
        device_config.name = "Test External Device"
        device_config.address = "192.168.1.100"

        device = ConcreteExternalClientDevice(
            device_config,
            watchdog_interval=0.05,
            reconnect_delay=0.01,
            max_reconnect_attempts=0,
        )

        device.connect_client_should_fail = True
        await device.connect()
        await device.disconnect()
        calls_after_disconnect = device.connect_client_called
        await asyncio.sleep(0.2)

        assert device.connect_client_called == calls_after_disconnect
        assert device._watchdog_task is None

    @pytest.mark.asyncio
    async def test_connect_marks_the_device_connected_when_the_client_already_is(
        self, mock_device_config
    ):
        """An early return on an already connected client must leave the device connected."""
        device = ConcreteExternalClientDevice(mock_device_config, watchdog_interval=60)
        connected = []
        device.events.on(DeviceEvents.CONNECTED, lambda *args: connected.append(args))
        device._mock_client_connected = True

        try:
            assert await device.connect() is True

            assert device.is_connected is True
            assert connected == [(mock_device_config.identifier,)]
            assert device._watchdog_task is not None
            assert not device._watchdog_task.done()
        finally:
            await device.disconnect()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("enable_watchdog", [True, False])
    async def test_repeated_connect_emits_connected_once_and_preserves_watchdog(
        self, mock_device_config, enable_watchdog
    ):
        """Repeated connects must not duplicate events or start another watchdog."""
        device = ConcreteExternalClientDevice(
            mock_device_config, enable_watchdog=enable_watchdog, watchdog_interval=60
        )
        connected = []
        device.events.on(DeviceEvents.CONNECTED, lambda *args: connected.append(args))
        device._mock_client_connected = True

        try:
            assert await device.connect() is True
            watchdog_task = device._watchdog_task
            if enable_watchdog:
                assert watchdog_task is not None
                assert not watchdog_task.done()
            else:
                assert watchdog_task is None

            assert await device.connect() is True

            assert device.is_connected is True
            assert connected == [(mock_device_config.identifier,)]
            assert device._watchdog_task is watchdog_task
            assert device.create_client_called == 0
            assert device.connect_client_called == 0
        finally:
            await device.disconnect()

    @pytest.mark.asyncio
    async def test_a_client_left_connected_by_a_failed_connect_does_not_strand_the_device(
        self, mock_device_config
    ):
        """connect_client can fail after the client itself connected; the next connect must recover."""

        class PartlyConnectingDevice(ConcreteExternalClientDevice):
            async def connect_client(self) -> None:
                self.connect_client_called += 1
                self._mock_client_connected = True
                if self.connect_client_should_fail:
                    raise ConnectionError("Server disconnected")

        device = PartlyConnectingDevice(
            mock_device_config,
            enable_watchdog=False,
            watchdog_interval=0.05,
            reconnect_delay=0.01,
            max_reconnect_attempts=0,
        )
        device.connect_client_should_fail = True

        try:
            assert await device.connect() is False
            assert device.is_connected is False

            device.connect_client_should_fail = False
            assert await device.connect() is True
            assert device.is_connected is True
        finally:
            await device.disconnect()


class RetryClock:
    """Advance retry timeouts explicitly without waiting real backoff seconds."""

    def __init__(self, monkeypatch):
        self.delays = asyncio.Queue()
        self.ticks = asyncio.Queue()
        monkeypatch.setattr(asyncio, "wait_for", self.wait_for)

    async def wait_for(self, awaitable, timeout):
        awaitable.close()
        self.delays.put_nowait(timeout)
        await self.ticks.get()
        raise asyncio.TimeoutError

    async def next_delay(self):
        async with asyncio.timeout(1):
            return await self.delays.get()

    def advance(self):
        self.ticks.put_nowait(None)


@pytest.mark.asyncio
async def test_external_backoff_cap_recovery_and_resets(
    mock_device_config, monkeypatch
):
    clock = RetryClock(monkeypatch)
    device = ConcreteExternalClientDevice(
        mock_device_config, watchdog_interval=60, max_reconnect_attempts=0
    )
    device.connect_client_should_fail = True
    connected = []
    device.events.on(DeviceEvents.CONNECTED, lambda *args: connected.append(args))
    try:
        assert await device.connect() is False
        for attempt, delay in enumerate([0.5, 1, 2, 4, 8, 16, 30, 30], 1):
            assert await clock.next_delay() == delay
            assert device.connect_client_called == attempt
            # Duplicate wake/connect calls must preserve the pending retry.
            task = device._watchdog_task
            assert await device.connect() is False
            assert device._watchdog_task is task
            clock.advance()
        assert await clock.next_delay() == 30
        device.connect_client_should_fail = False
        clock.advance()
        assert await clock.next_delay() == 60  # Now monitoring a healthy connection.
        assert device.is_connected
        assert len(connected) == 1
        assert await device.connect() is True
        assert len(connected) == 1

        # Subsequent connection loss starts at the initial delay again.
        device._mock_client_connected = False
        device.connect_client_should_fail = True
        clock.advance()
        assert await clock.next_delay() == 0.5
        clock.advance()
        assert await clock.next_delay() == 1
        await device.disconnect()
        attempts = device.connect_client_called
        await asyncio.sleep(0)
        assert device.connect_client_called == attempts

        # A new wake cycle also starts at the initial delay.
        assert await device.connect() is False
        assert await clock.next_delay() == 0.5
    finally:
        await device.disconnect()


@pytest.mark.asyncio
@pytest.mark.parametrize("initially_connected", [False, True])
async def test_external_backoff_limits_each_recovery(
    mock_device_config, monkeypatch, initially_connected
):
    clock = RetryClock(monkeypatch)
    device = ConcreteExternalClientDevice(
        mock_device_config, watchdog_interval=60, max_reconnect_attempts=2
    )
    errors = []
    device.events.on(DeviceEvents.ERROR, lambda *args: errors.append(args))
    device.connect_client_should_fail = not initially_connected
    try:
        assert await device.connect() is initially_connected
        if initially_connected:
            assert await clock.next_delay() == 60
            device._mock_client_connected = False
            device.connect_client_should_fail = True
            clock.advance()
        for delay in [0.5, 1]:
            assert await clock.next_delay() == delay
            clock.advance()
        assert device._watchdog_task is not None
        await device._watchdog_task
        assert device.connect_client_called == 3  # Initial attempt + two retries.
        assert device._stop_watchdog.is_set()
        assert (
            errors.count((device.identifier, "Max reconnection attempts reached")) == 1
        )
        assert clock.delays.empty()
    finally:
        await device.disconnect()


@pytest.mark.asyncio
async def test_external_configurable_fixed_retry_delay(mock_device_config, monkeypatch):
    clock = RetryClock(monkeypatch)
    device = ConcreteExternalClientDevice(
        mock_device_config,
        reconnect_delay=3,
        reconnect_max_delay=2,
        reconnect_backoff_factor=1,
        max_reconnect_attempts=0,
    )
    device.connect_client_should_fail = True
    try:
        await device.connect()
        for _ in range(3):
            assert await clock.next_delay() == 2
            clock.advance()
        assert await clock.next_delay() == 2
    finally:
        await device.disconnect()


@pytest.mark.asyncio
@pytest.mark.parametrize("lock_before_super", [False, True])
async def test_external_subclass_connect_lock(mock_device_config, lock_before_super):
    """Subclass locks survive initialization and can be used during creation."""

    class DeviceWithOwnLock(ConcreteExternalClientDevice):
        def __init__(self, device_config):
            own_lock = asyncio.Lock()
            if lock_before_super:
                self._connect_lock = own_lock
            super().__init__(device_config, enable_watchdog=False)
            if not lock_before_super:
                self._connect_lock = own_lock
            assert self._connect_lock is own_lock

        async def create_client(self):
            async with self._connect_lock:
                await asyncio.sleep(0)
                return await super().create_client()

    device = DeviceWithOwnLock(mock_device_config)
    connected = []
    device.events.on(DeviceEvents.CONNECTED, lambda *args: connected.append(args))
    try:
        results = await asyncio.wait_for(
            asyncio.gather(device.connect(), device.connect()), timeout=1
        )
        assert results == [True, True]
        assert device.is_connected
        assert device.create_client_called == 1
        assert device.connect_client_called == 1
        assert len(connected) == 1
    finally:
        await device.disconnect()


@pytest.mark.asyncio
async def test_external_concurrent_connect_events(mock_device_config):
    device = ConcreteExternalClientDevice(mock_device_config)
    device.connect_client = AsyncMock(side_effect=device.connect_client)
    original_create = device.create_client

    async def create():
        await asyncio.sleep(0)
        return await original_create()

    device.create_client = create
    connected = []
    device.events.on(DeviceEvents.CONNECTED, lambda *args: connected.append(args))
    try:
        assert await asyncio.gather(device.connect(), device.connect()) == [True, True]
        assert device.create_client_called == 1
        assert len(connected) == 1
    finally:
        await device.disconnect()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["websocket", "persistent"])
@pytest.mark.parametrize(
    "factor, delays",
    [
        (None, [0.5, 1, 2, 4, 8, 16, 30, 30]),
        (1, [0.5] * 8),
        (3, [0.5, 1.5, 4.5, 13.5, 30, 30, 30, 30]),
    ],
)
async def test_connection_loop_backoff_cap_reset_and_cancel(
    mock_device_config, monkeypatch, kind, factor, delays
):
    clock = RetryClock(monkeypatch)
    if kind == "websocket":
        device = ConcreteWebSocketDevice(
            mock_device_config,
            reconnect_interval=0.5,
            reconnect_max=30,
            ping_interval=0,
            **({} if factor is None else {"reconnect_backoff_factor": factor}),
        )
        connect_name = "create_websocket"
        maintain_name = "_message_loop"
        task_name = "_ws_task"
    else:
        device = ConcretePersistentConnectionDevice(
            mock_device_config,
            backoff_initial=0.5,
            backoff_max=30,
            **({} if factor is None else {"backoff_factor": factor}),
        )
        connect_name = "establish_connection"
        maintain_name = "maintain_connection"
        task_name = "_reconnect_task"

    connect = AsyncMock(side_effect=ConnectionError("Network unavailable"))
    setattr(device, connect_name, connect)
    # Normal closure after a successful connection must also pace recovery.
    setattr(device, maintain_name, AsyncMock())
    connected = []
    device.events.on(DeviceEvents.CONNECTED, lambda *args: connected.append(args))
    try:
        await device.connect()
        task = getattr(device, task_name)
        for delay in delays:
            assert await clock.next_delay() == delay
            await device.connect()
            assert getattr(device, task_name) is task
            clock.advance()
        assert await clock.next_delay() == delays[-1]
        connect.side_effect = None
        connect.return_value = Mock()
        clock.advance()
        assert await clock.next_delay() == 0.5  # Success reset, then normal loss.
        assert len(connected) == 1
        connect.side_effect = ConnectionError("Lost network")
        clock.advance()
        assert await clock.next_delay() == 0.5 * (2 if factor is None else factor)
        await device.disconnect()  # Cancels a pending backoff wait.
        attempts = connect.call_count
        await asyncio.sleep(0)
        assert connect.call_count == attempts
        assert getattr(device, task_name) is None

        await device.connect()  # New wake cycle resets even without prior success.
        assert await clock.next_delay() == 0.5
    finally:
        await device.disconnect()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["external", "websocket", "persistent"])
async def test_standby_cancels_pending_recovery(mock_device_config, monkeypatch, kind):
    from ucapi_framework.driver import BaseIntegrationDriver

    clock = RetryClock(monkeypatch)
    if kind == "external":
        device = ConcreteExternalClientDevice(mock_device_config)
        device.connect_client_should_fail = True
        task_name = "_watchdog_task"

        def attempts(client_device=device):
            return client_device.connect_client_called
    elif kind == "websocket":
        device = ConcreteWebSocketDevice(
            mock_device_config, reconnect_interval=0.5, ping_interval=0
        )
        device.create_websocket = AsyncMock(side_effect=ConnectionError("Offline"))
        task_name = "_ws_task"

        connect_mock = device.create_websocket

        def attempts():
            return connect_mock.call_count
    else:
        device = ConcretePersistentConnectionDevice(
            mock_device_config, backoff_initial=0.5
        )
        device.establish_connection = AsyncMock(side_effect=ConnectionError("Offline"))
        task_name = "_reconnect_task"

        connection_mock = device.establish_connection

        def attempts():
            return connection_mock.call_count

    driver = BaseIntegrationDriver(type(device), [], loop=asyncio.get_running_loop())
    driver._device_instances[device.identifier] = device
    try:
        await device.connect()
        assert await clock.next_delay() == 0.5
        task = getattr(device, task_name)
        before = attempts()
        await BaseIntegrationDriver.on_r2_enter_standby(driver)
        assert task.done()
        assert getattr(device, task_name) is None
        await asyncio.sleep(0)
        assert attempts() == before
    finally:
        await device.disconnect()


@pytest.mark.asyncio
async def test_external_connect_during_recovery_emits_connected_once(
    mock_device_config, monkeypatch
):
    clock = RetryClock(monkeypatch)
    finishing = asyncio.Event()
    client_connected = asyncio.Event()

    class SlowRecoveryDevice(ConcreteExternalClientDevice):
        async def connect_client(self):
            await super().connect_client()
            client_connected.set()
            await finishing.wait()

    device = SlowRecoveryDevice(mock_device_config)
    device.connect_client_should_fail = True
    connected = []
    device.events.on(DeviceEvents.CONNECTED, lambda *args: connected.append(args))
    try:
        assert await device.connect() is False
        assert await clock.next_delay() == 0.5
        device.connect_client_should_fail = False
        clock.advance()
        async with asyncio.timeout(1):
            await client_connected.wait()
        explicit_connect = asyncio.create_task(device.connect())
        await asyncio.sleep(0)
        assert not explicit_connect.done()
        assert not connected
        finishing.set()
        async with asyncio.timeout(1):
            assert await explicit_connect is True
        assert await clock.next_delay() == 30
        assert len(connected) == 1
        assert device.connect_client_called == 2
    finally:
        finishing.set()
        await device.disconnect()


@pytest.mark.parametrize(
    "kwargs",
    [
        {"reconnect_delay": 0},
        {"reconnect_max_delay": -1},
        {"reconnect_delay": float("nan")},
        {"reconnect_backoff_factor": 0.5},
        {"reconnect_backoff_factor": float("inf")},
    ],
)
def test_invalid_external_backoff_settings(mock_device_config, kwargs, event_loop):
    with pytest.raises(ValueError):
        ConcreteExternalClientDevice(mock_device_config, loop=event_loop, **kwargs)


@pytest.mark.parametrize("kind", ["websocket", "persistent"])
@pytest.mark.parametrize("factor", [0.5, float("nan"), float("inf")])
def test_invalid_connection_loop_backoff_factor(
    mock_device_config, kind, factor, event_loop
):
    with pytest.raises(ValueError):
        if kind == "websocket":
            ConcreteWebSocketDevice(
                mock_device_config, loop=event_loop, reconnect_backoff_factor=factor
            )
        else:
            ConcretePersistentConnectionDevice(
                mock_device_config, loop=event_loop, backoff_factor=factor
            )
