# Changelog

## v1.14.2

- Improved entity migration to check all configured entities and activities,
  including inactive activities, and apply only relevant entity mappings.
- Added clearer messages for missing destination entities and retry support when
  Remote lookups fail, stopping before any activity updates.
- Added public `prepare_migration()` and `MigrationLookupError` helpers for custom
  migration flows. Activity updates preserve unrelated references and customizations.

## v1.14.0

- Optional Advanced Setup Flow through the intro page's `uc.expert` checkbox.
  Normal setup goes directly to existing device/OAuth setup; advanced setup offers
  device setup or restore and exposes backup/restore during reconfiguration.
- Public `advanced_setup` property for integration-specific fields, preserved
  migration notices, and Manager-compatible advanced backup/restore field IDs.
  Integrations without the new intro field keep their existing setup flow.
- Public hooks to add custom setup and reconfiguration actions, including
  advanced-only entries and follow-up forms, without overriding private menus.
  
## v1.14.0-beta.2

- Fixed Integration Manager backups failing with a missing `choice` field. The
  Advanced Setup Flow reconfiguration menu now asks only for an action;
  device-specific actions request their selection on a separate `uc.device` page. Legacy forms
  are unchanged.

## v1.14.0-beta.1

- Optional Advanced Setup Flow through the intro page's `uc.expert` checkbox.
  Normal setup goes directly to existing device/OAuth setup; advanced setup offers
  device setup or restore and exposes backup/restore during reconfiguration.
- Public `advanced_setup` property for integration-specific fields, preserved
  migration notices, and Manager-compatible advanced backup/restore field IDs.
  Integrations without the new intro field keep their existing setup flow.
- Public hooks to add custom setup and reconfiguration actions, including
  advanced-only entries and follow-up forms, without overriding private menus.

## v1.13.0 - 2026-12-20

- Added opt-in browser-based OAuth sign-in with guided setup, a temporary callback
  listener, and styled success/error pages. Supports direct connections and reverse proxies.
- Flexible OAuth flows support account-only setup, local/cloud choices, optional
  authorization before or after device discovery, and selection of account devices
  or resources before saving, with duplicate protection.
- Added an Update OAuth authorization action to renew credentials for existing
  accounts without losing saved credentials when authorization fails.
- Added a shared token manager for coordinated refresh and reliable persistence of
  rotated tokens.
- Improved configuration save safety and added helpers to apply validated credentials
  and configuration updates live, with an optional device restart.
- Fixed entity setters that could silently suppress updates. Sensor values and units,
  and media positions and timestamps, now stay together when needed.
- Improved standby, disconnect, and shutdown cleanup so one failure does not skip
  other devices. Prevented late connections from registering removed devices.

## v1.12.5 - 2026-12-10

### Added

- Async device `cleanup_resources()` hook coordinated with full disconnect,
  shutdown, and failed/cancelled initialization. Cleanup follows transport closure,
  is shielded from caller cancellation, and completes before reconnect. Concurrent
  disconnects share cleanup; hybrid partial disconnects retain polling resources.
  Cleanup failures are logged without skipping independent cleanup steps.

## v1.12.4 - 2026-12-10

### Fixed

- Avoid redundant integration `CONNECTED` broadcasts when devices report connected
  after the Remote connect handler has already announced that state. Entity
  registration and state refresh still run for every device connection.

## v1.12.3 - 2026-12-10

### Added

- `BaseIntegrationDriver.configure_logging()` for startup logging with a `DEBUG`
  default, `UC_LOG_LEVEL` precedence, automatic discovery of adjacent Python
  modules, and explicit file, directory, and fallback-level overrides.

## v1.12.2 - 2026-12-10

### Added

- Optional `reconnect` and WebSocket backoff settings on `WebSocketPollingDevice`,
  reusing the WebSocket retry loop while polling continues independently. Automatic
  reconnection remains disabled by default for compatibility.
- `await driver.run()` to wait for cancellation or explicit shutdown and perform
  framework cleanup before returning.
- Idempotent `await driver.shutdown()` and device `shutdown()` hooks for terminal
  cleanup independent of Remote disconnect/standby policies. Shutdown cancels
  buffered commands and framework startup/subscription work, awaits device removal
  cleanup, and stops hybrid polling even when disconnect keeps it running.

## v1.12.0 - 2026-12-09

### Added

- Opt-in `command_buffering` on integration drivers, with bounded per-device
  command ordering, startup readiness waits, and lifecycle cancellation for
  command-capable framework entities. Existing handlers remain unchanged.
- Public `CommandBufferPolicy`, `CommandContext`, `CommandDispatcher`, and
  `CommandDispatchMixin`, plus device-resolution and command-policy hooks, to
  keep buffering independent of entity interception and future ucapi middleware.

## 1.11.0 - 2026-12-09

### Fixed

- Share complete device connection attempts across wake, subscription and setup
  paths, including subclass initialization, to prevent duplicate polling and
  initialization requests.
- Coordinate startup and disconnect cleanup across all six device patterns.
  Cancel in-flight startup on disconnect, wait for cleanup before reconnecting,
  and release external clients after failed or cancelled initialization.
- Restore hybrid WebSockets without replacing an active poller, and clean up
  sockets and ping workers after normal hybrid connection closure.
- Cancel in-flight subscription connections and state refreshes on Remote standby
  or disconnect commands, retaining requests for wake/reconnect. Serialize Remote
  lifecycle transitions so wake waits for disconnect cleanup.

## 1.10.0

### Added

- Explicit `update_entity()` for replacing existing definitions, including web
  view authentication and option changes, without adding missing entities.
- Runtime entity lifecycle notifications for additions, definition updates and
  removals, with `notify` controls and a `remove_entity()` driver helper.
- Web view support with `WebViewEntity`, `WebViewAttributes`, optional state
  routing and constructor options passed through to ucapi. Web view availability
  remains independent of the driver connection; commands run on the Remote UI.
- Native ucapi number support with `NumberEntity`, `NumberAttributes`, driver
  state routing, and explicit null value updates.
- Support and examples for sensor date, timestamp and duration device classes
  and the `custom_label` option through the standard ucapi constructor.

### Changed

- Require ucapi 0.8.0 or newer. Release is pending the upstream package.
- Web view support requires the upcoming ucapi release containing `ucapi.webview`.

### Fixed

- Preserve configured runtime attributes during definition replacement, including
  silent registration, and refresh pending subscriptions with the latest entity.
- Align web view inheritance and attribute mapping with upstream's `Webview`
  class, and update capability tests for per-client contexts and the intentional
  return-all fallback when supported entity types are unknown.
- Continue to the default state refresh when a device returns an empty attribute
  dictionary.

## 1.9.10 - 2026-11-26

### Changed

- Expose WebSocket and persistent-connection retry backoff factors as keyword-only
  options, retaining the existing default multiplier of two.
- Use configurable exponential backoff for external-client recovery, starting at
  0.5 seconds and capped at 30 seconds by default. Initial failures no longer wait
  for a watchdog tick before starting the retry schedule; retry limits are preserved.
- Allow configuring the initial persistent-connection retry delay, reset it on a
  new connection cycle, and pace recovery after normal connection closure.

### Fixed

- Serialize concurrent external-client connection requests to avoid duplicate
  clients and connected events.
- Mark `ExternalClientDevice` connected, emit `CONNECTED` once, and start its
  watchdog when the external client is already connected. Thanks to
  [@guyp2k](https://github.com/guyp2k) for
  [PR #25](https://github.com/JackJPowell/ucapi-framework/pull/25).

## 1.9.9 - 2026-11-14

### Fixed

- Retry failed initial `ExternalClientDevice` connections when watchdog monitoring
  and automatic reconnection are enabled.
- Stop automatic retries when the configured reconnection limit is reached,
  while allowing an explicit `connect()` call to restart connection attempts.
- Return `False` from `ExternalClientDevice.connect()` when the device is still
  disconnected and the watchdog is waiting to reconnect.

## 1.9.8 - 2026-10-12

### Fixed

- Complete subscriptions that arrive before device connection or entity discovery,
  and refresh state when the requested entity becomes available.
- Discard pending subscriptions on unsubscribe, client disconnection, or device removal.
- Register missing hub entities when a background connection becomes ready.

## 1.9.7 - 2026-09-24

### Fixed

- Clean up the WebSocket and ping task when a connection closes normally.
- Wait before reconnecting after a normal WebSocket close to avoid rapid retries.
