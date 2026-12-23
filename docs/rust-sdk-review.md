# Rust SDK and core-api compatibility review

Reviewed 2026-12-18. Python base: `b0d5e30` (`feat/oauth-flow`, 1.13.0b10).
Work branch: `fix/rust-sdk-review`.

## Sources and confidence

- [Rust SDK source](https://github.com/unfoldedcircle/integration-rust-sdk/tree/a27ce7a47fd7652c90cc3dc92a66b20e8fbf1fa0) and its changelog, with focused inspection of engine attribute updates, media position handling, sensor/climate/remote entities and media pagination.
- [core-api main](https://github.com/unfoldedcircle/core-api/tree/d4c75d09a38df6634160454bb51f79dd6f5f0b67), recent commit history, all nine currently listed branches and the three open PRs.
- Local framework entity, driver/subscription, command buffering, setup, config and maintenance paths; installed `ucapi` store behavior.

Rust behavior is evidence to investigate, not a compatibility specification. In particular, Rust's decision to clamp oversized requests is not automatically the right policy for Python.

The public `core-api` repository contains specifications and documentation, not the remote-core implementation. This review identifies public clarifications and planned firmware behavior; it cannot establish that every runtime bug mentioned by developers has been fixed in released firmware.

## Upstream changes relevant to Python

| Change | Status and consequence |
| --- | --- |
| [PR #120](https://github.com/unfoldedcircle/core-api/pull/120), Integration API 0.20.1 | Merged December 12. Explicitly attributes the clarifications to driver authors and the Rust SDK; checked against Remote behavior. No message changes. |
| Media browse/search pagination | A response's `pagination.limit` is the returned item count, not the requested page size. Requests have a maximum of 100. The framework does not construct browse/search responses; integrations and the underlying `ucapi` types own them. Audit concrete browser handlers before changing their responses. |
| Climate `hvac_mode` | May include optional `temperature` for HEAT/COOL. Framework dispatch forwards parameter dictionaries without removing it, so no parser change is needed here. Integration handlers must consume both values when supplied. |
| Remote command ranges | Remote storage validates `repeat` 0–100 and `delay`/`hold` 0–10000 ms. This does not mean every Integration API message is subject to new mandatory validation. Avoid silently imposing Rust's normalization on existing handlers. |
| Sensor `custom_label` | Plain string, not localized text. The current framework passes this option through and already has a regression for it and temporal sensor classes. |
| Driver version name | English friendly name, with another language as fallback. Protocol response construction belongs to `ucapi`, not these framework entity wrappers. |
| [PR #125 / sequence order](https://github.com/unfoldedcircle/core-api/pull/125) | Merged: repeating [A, B] twice means A B A B. The framework does not implement the remote command sequence interpreter. Do not introduce A A B B into integration handlers. |
| [PR #122 / docs/media-position-timestamp](https://github.com/unfoldedcircle/core-api/pull/122) | Open. Integration timestamps use the driver's host clock; planned Core API behavior converts external timestamps to the Remote clock. The PR explicitly says the remote-core change is unreleased. Do not assume that behavior exists on installed Remotes. |
| [PR #123 / speaker groups](https://github.com/unfoldedcircle/core-api/pull/123) | Draft contract, preliminary limits and no UI support. Leave out of this compatibility fix. |
| [PR #124 / firmware 2.15.0](https://github.com/unfoldedcircle/core-api/pull/124) | Open release version update. New webview HOME behavior and other 2.15.0 additions need firmware/version awareness; they are not universal requirements. |
| `feat/remote-press-and-hold`, `feat/intg-oauth2` | Feature branches, not a generic hidden bugfix branch to copy wholesale. The Python base already contains OAuth beta work. |

## Implemented compatible fixes

1. **Publish setter updates before changing the stored object.** The real `ucapi.Entities` store holds the same entity object. Most framework setters previously changed `self.attributes` first, then compared it with that same object and suppressed the event. A shared helper now publishes before mutation across button, climate, cover, IR emitter, light, media player, remote, select, sensor, switch and voice assistant setters, including bulk setters. Number uses the same helper; webview already follows the correct order.
2. **Keep sensor value with a unit change.** Change filtering can remove an unchanged value. Restore that value from this update or the configured cache so the Remote receives the pair, including numeric zero. Do not invent a missing value.
3. **Keep supplied media position/timestamp pairs together.** If the timestamp changes while position remains zero, the position still goes out. If the position changes with an explicitly supplied unchanged timestamp, retain that timestamp. A timestamp-only update uses the cached position if known. Unrelated updates remain filtered. A position-only `update()` does not attach an old cached time.

No signatures, setter defaults, required dependencies or firmware minimums changed. `update=True` will now emit events that the old shared-object bug suppressed; that observable behavior is the intended fix. Existing `None` omission behavior is retained.

Tests use the actual `ucapi.Entities` store, wrapping its update method to inspect emitted payloads. They cover all affected setter families, bulk changes, dictionary/dataclass updates, zero values, forced updates, input immutability and no-op updates.

## Changes requiring a separate compatibility decision

- **Separate staged state from published state.** `set_*(update=False)` still modifies the object shared with the configured store. A later empty bulk publish can consequently find no differences. Fixing this fully requires either explicit dirty tracking or independent local and published attributes, including how direct mutation and `get_entity_states` behave. The immediate `update=True` bug is fixed; staging semantics are not redesigned here.
- **Transactional first setup/reset.** `BaseSetupFlow._handle_driver_setup_request` calls `config.clear()` before the first setup succeeds. An abort can therefore leave the old configuration cleared. Rust stages replacements until completion. Changing this safely needs a defined transaction across setup, discovery, device callbacks and rollback; subclasses may currently depend on an empty config during first setup.
- **Automatic media timestamps.** Rust stamps new positions and some state changes. Automatically doing that in the existing setters would alter event timing and interact with explicitly provided timestamps and foreign device clocks. Prefer a future atomic position-plus-time helper, with an opt-in policy for automatic host timestamps. Until then send fresh position and timestamp together.
- **Strict validation / null semantics.** Rejecting previously accepted remote parameters, normalizing repeats, rejecting non-finite numbers or redefining `None` to mean clear are behavioral changes. Introduce explicit opt-in validation or dedicated clear methods before enforcing them broadly.
- **Multiple Remotes.** Rust tracks subscriptions/wake state per connection. The framework's default standby handlers suspend device work globally. If serving multiple Remotes is a supported requirement, address it with per-client lifecycle information from `ucapi`; a single standby event is not enough to infer every client's demand. Do not replace the current single-Remote behavior speculatively.

## Minor suggestions

- Setter docstrings and examples often say `update=True` is the default, although signatures use `False`. Correct the prose; changing the actual default would be breaking.
- The button entity's class example passes unsupported `features` and `attributes` constructor arguments. Match the real `ucapi.Button` signature.
- Add an explicit credentials notice to the configuration backup page: JSON can contain tokens/passwords/pairing keys. Rust now includes that notice.
- Add guidance to browse/search examples: response limit is `len(items)`, request page size at most 100, and handle optional HVAC temperature and sequence-level repeat correctly.
- Expand real-store tests beyond mocks whenever adding entity setters. The existing mock fixtures hid the shared-object bug.
- Maintenance helpers fetch only the first 100 activities, and migration fetches only the first 100 integration entities. A separate pagination fix should cover all pages before diagnosing larger installations.
- Clean up test coroutine/collection warnings and the aiohttp BasicAuth deprecations reported by the suite.

## Validation

`ruff check`, `ruff format --check` and `ty check` all passed. Full suite on Python 3.11.4: **1,274 passed**, including **25 new regression cases**, with **94.91% coverage** (85% required). The suite reported 31 warnings, including coroutine/collection and aiohttp deprecation warnings. `git diff --check` passed. No physical Remote/firmware interoperability test was available.

## Driver lifecycle follow-up: single-Remote scope

The initial lifecycle pass tested unusually strong concurrency guarantees. A failing synthetic race test alone did not show a reachable failure in normal single-Remote operation. The broader patch was reduced after tracing the actual callers.

Retained changes:

- During standby or explicit Remote disconnect, log a target's close error and continue closing the remaining targets. A single Remote can control several targets. This does not add client tracking or change the standby policy.
- During integration shutdown, log an OAuth cleanup error and continue device cleanup.
- After awaiting connection during setup, check that the device is still registered and subscriptions are not suspended before registering its entities.

Removed from the pending patch:

- Extra shielding and task-completion bookkeeping for shared connections. Command timeout handling already shields the work it waits on; standby intentionally cancels framework connection work.
- Generic device-event wrappers and additional scheduling-boundary guards. Their tests required removing and recreating the same ID while old callbacks were queued. They do not demonstrate a normal sleep/wake problem.
- Additional driver-level cancellation/join machinery around removal. Built-in device classes already own their startup/transport cleanup; the broader patch mainly accommodated custom overrides.
- Full shutdown on final unsubscription. This changed subclass behavior and expanded the patch to repair an unsubscribe regression introduced by the new connection-result handling. The original subscription path already disconnects a detached device if its connection completes late.
- New per-client lifecycle behavior. The supported scope here is a single Remote.

Compatibility: public signatures, connection ownership and final-unsubscription behavior remain as before. The retained exception boundaries change error propagation: individual close/OAuth errors are logged and do not abort cleanup of unrelated resources. Cleanup still requires cooperative integration hooks.

The four retained regression cases cover standby and disconnect cleanup failures, OAuth shutdown failure, and removal during awaited setup connection. Reduced-patch validation: **1,278 tests passed**, **94.92% coverage** (85% required). Ruff lint/format, ty and git diff whitespace checks passed. The suite reported 31 warnings. No physical Remote test was performed.
