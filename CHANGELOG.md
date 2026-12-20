# Changelog

## v1.13.0-beta.12

### Changed

- Account-only OAuth setup no longer requires unused `query_device()` or
  `get_manual_entry_form()` overrides; defaults fail clearly only if reached.
- Setup validates the completed identifier and duplicate/update identity rules
  after additional configuration screens, allowing account resource selection
  without a placeholder ID. Ordinary updates can still change to an unused ID;
  reauthorization preserves the selected identity.

### Fixed

- Recheck duplicates before saving a configuration changed by additional screens,
  preserving existing entries when the final selection conflicts.
- Display explicitly safe `OAuthCallbackError` messages from OAuth exchange,
  continuation, and save hooks; unexpected exceptions retain generic messages.

## v1.13.0-beta.11

### Added

- Public `enter_oauth(on_complete=...)` for optional authorization after device
  selection or other setup steps, with a retained pending configuration, managed
  restart/error handling, and continuation into ordinary additional screens.
  Existing automatic OAuth routing and provider hooks remain supported.
- `apply_oauth_configuration()` to commit validated replacements and apply them
  live or explicitly restart affected devices, reporting runtime failures
  separately from successful credential persistence.
- End-to-end token-manager recipes for client authentication, safe refresh and
  persistence, authentication-failure handling, and shutdown ordering.

## v1.13.0-beta.10

### Changed

- Clarified OAuth callback pages and setup instructions to direct users back to
  the web configurator and click Next to finish setup.

### Fixed

- Updated OAuth callback tests to allow wording changes while verifying the HTML
  response and Next instruction.

## v1.13.0-beta.8

### Added

- OAuth callback success and error pages styled to match Remote Connect, with
  responsive layouts, dark mode, and instructions to return to setup.
- OAuth listeners accept arbitrary browser-facing hostnames and ports for direct
  LAN access and reverse proxies. `allowed_hosts` remains accepted for compatibility
  but is ignored; state, ticket, and redemption-proof validation remain in place.

- Simplified OAuth setup around the Remote's single sequential flow: explicit
  phases replace setup ownership, generation tracking, setup locks, and redundant
  flags. Public hooks and lifecycle helpers are preserved; abort/shutdown cleanup,
  independent browser callback validation, and shared token refresh remain.

- Public `prepare_oauth(selected_config)` and `continue_after_oauth(oauth_data)`
  hooks for provider credential preparation and validated account finalization,
  without overriding private OAuth/discovery routing. Returned reauthorization
  configurations use transactional updates and preserve saved credentials on
  failure; existing provider save hooks remain supported.

- Setup `requires_oauth()` hook for local/cloud branches without overriding
  discovery or bypassing dispatcher lifecycle management.
- Public `get_device()`/`reconfigure_devices()` APIs and device prepare/apply hooks
  to apply saved configuration live by default. Explicit `restart=True` quiesces
  old work before a commit and reconnects through the normal lifecycle while
  preserving subscription suspension/intent.
- Optional provider-independent `OAuthTokenManager` with shared refresh work,
  sync/async persistence, retained rotated tokens on save failure, serialized
  validated replacements, and cancellation-safe operation cleanup.

## v1.13.0-beta.4

### Added

- Configuration `snapshot()` and `commit_updates()` for independent staging and
  atomic updates of one or several existing entries, publishing only after a
  successful save. Custom backends can implement `_store_snapshot()`.

- Opt-in OAuth relay callback listener with setup-owned sessions, automatic
  authorization UI after preliminary forms, provider URL/exchange hooks, and an
  integration-defined credentials value available on the setup object.
- Dedicated Update OAuth authorization action with an integration-owned save
  hook, plus manual start/close/restart helpers and cleanup on setup exit,
  cancellation, expiry, and driver shutdown.

### Fixed

- Persist configuration through a flushed/fsynced temporary file and atomic
  replacement, preserving existing file permissions, ownership, and symlinks.
  Legacy calls retain in-place storage for filesystems that prohibit replacement;
  opt-in transactions fail safely on those filesystems.
- Avoid appending a duplicate entry or firing an add callback when updating an
  existing entry fails to persist. Existing in-place update semantics remain.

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
