"""
Base classes and utilities for Unfolded Circle Remote integrations.

This module provides reusable base classes for integration drivers, setup flows,
device management, and device interfaces.

Optional Dependencies
---------------------
The discovery module supports optional dependencies for different discovery methods:
- ssdpy: For SSDP/UPnP discovery (pip install ssdpy)
- sddp-discovery-protocol: For SDDP discovery (pip install sddp-discovery-protocol)
- zeroconf: For mDNS/Bonjour discovery (pip install zeroconf)

These are only required if you use the corresponding discovery classes.
See ucapi_framework.discovery module documentation for details.

:copyright: (c) 2025 by Jack Powell.
:license: Mozilla Public License Version 2.0, see LICENSE for more details.
"""

from .driver import BaseIntegrationDriver, create_entity_id, EntitySource
from .setup import BaseSetupFlow, SetupSteps
from .oauth import (
    OAuthCallbackError,
    OAuthCallbackOptions,
    OAuthCallbackResult,
    OAuthCallbackSession,
)
from .tokens import (
    OAuthTokenManager,
    OAuthTokenError,
    OAuthTokenRefreshError,
    OAuthTokenPersistenceError,
    OAuthReauthorizationRequired,
)
from .reconfiguration import DeviceReconfigurationError, DeviceReconfigurationResult
from .config import BaseConfigManager, get_config_path
from .entity import Entity
from .commands import (
    CommandBufferPolicy,
    CommandContext,
    CommandDispatcher,
    CommandDispatchMixin,
)
from .device import (
    BaseDeviceInterface,
    StatelessHTTPDevice,
    PollingDevice,
    WebSocketDevice,
    WebSocketPollingDevice,
    ExternalClientDevice,
    PersistentConnectionDevice,
    DeviceEvents,
)
from .discovery import (
    BaseDiscovery,
    DiscoveredDevice,
    MDNSDiscovery,
    NetworkScanDiscovery,
    SDDPDiscovery,
    SSDPDiscovery,
)
from .migration import (
    EntityMigrationMapping,
    MigrationData,
    MigrationLookupError,
    prepare_migration,
    migrate_entities_on_remote,
    verify_migration,
)
from .helpers import (
    find_orphaned_entities,
    find_unused_activity_entities,
    EntityAttributes,
    ButtonAttributes,
    ClimateAttributes,
    CoverAttributes,
    IREmitterAttributes,
    LightAttributes,
    MediaPlayerAttributes,
    NumberAttributes,
    RemoteAttributes,
    SelectAttributes,
    SensorAttributes,
    SwitchAttributes,
    VoiceAssistantAttributes,
    WebViewAttributes,
)
from .entities import (
    MediaPlayerEntity,
    LightEntity,
    CoverEntity,
    ButtonEntity,
    ClimateEntity,
    IREmitterEntity,
    NumberEntity,
    RemoteEntity,
    SelectEntity,
    SensorEntity,
    SwitchEntity,
    VoiceAssistantEntity,
    WebViewEntity,
)

__all__ = [
    "BaseIntegrationDriver",
    "BaseSetupFlow",
    "SetupSteps",
    "OAuthCallbackError",
    "OAuthCallbackOptions",
    "OAuthCallbackResult",
    "OAuthCallbackSession",
    "OAuthTokenManager",
    "OAuthTokenError",
    "OAuthTokenRefreshError",
    "OAuthTokenPersistenceError",
    "OAuthReauthorizationRequired",
    "DeviceReconfigurationError",
    "DeviceReconfigurationResult",
    "BaseConfigManager",
    "get_config_path",
    "Entity",
    "CommandBufferPolicy",
    "CommandContext",
    "CommandDispatcher",
    "CommandDispatchMixin",
    "BaseDeviceInterface",
    "StatelessHTTPDevice",
    "PollingDevice",
    "WebSocketDevice",
    "WebSocketPollingDevice",
    "ExternalClientDevice",
    "PersistentConnectionDevice",
    "DeviceEvents",
    "BaseDiscovery",
    "DiscoveredDevice",
    "MDNSDiscovery",
    "NetworkScanDiscovery",
    "SDDPDiscovery",
    "SSDPDiscovery",
    "EntityMigrationMapping",
    "MigrationData",
    "MigrationLookupError",
    "prepare_migration",
    "migrate_entities_on_remote",
    "verify_migration",
    "find_orphaned_entities",
    "create_entity_id",
    "EntitySource",
    "EntityAttributes",
    "ButtonAttributes",
    "ClimateAttributes",
    "CoverAttributes",
    "IREmitterAttributes",
    "LightAttributes",
    "MediaPlayerAttributes",
    "NumberAttributes",
    "RemoteAttributes",
    "SelectAttributes",
    "SensorAttributes",
    "SwitchAttributes",
    "VoiceAssistantAttributes",
    "WebViewAttributes",
    "MediaPlayerEntity",
    "LightEntity",
    "CoverEntity",
    "ButtonEntity",
    "ClimateEntity",
    "IREmitterEntity",
    "NumberEntity",
    "RemoteEntity",
    "SelectEntity",
    "SensorEntity",
    "SwitchEntity",
    "VoiceAssistantEntity",
    "WebViewEntity",
    "find_unused_activity_entities",
]

__version__ = "1.13.0"
