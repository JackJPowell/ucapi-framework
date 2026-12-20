# OAuth setup

OAuth callback delivery is explicitly enabled on a driver:

```python
from ucapi_framework import OAuthCallbackOptions

driver = MyDriver(
    device_class=MyDevice,
    entity_classes=[MyEntity],
    oauth_callbacks=OAuthCallbackOptions(integration_name="My integration"),
)
```

Without these options, the framework creates no OAuth listener, HTTP client, relay
registration, or background task. Construction, startup, reconnect, and token
refresh do not start authorization.

## Default flow

Initial setup (after skipping restore), Add, and Reset enter authorization after
any pre-discovery forms and before discovery or manual entry. The listener starts
only when entering this step. Ordinary Update, Remove, Backup, Restore, and
Migration bypass authorization. Use **Update OAuth authorization** to replace
credentials without discovery or device setup.

### Local and cloud branches

Override `requires_oauth()` to bypass authorization for a local-controller branch
while retaining the base setup dispatcher and ordinary discovery dispatch:

```python
async def requires_oauth(self) -> bool:
    return self._pre_discovery_data.get("connection_type") == "cloud"
```

The hook runs after preliminary forms and before starting a listener or registering
with the relay. False skips the authorization screen entirely. Driver OAuth opt-in
and its dispatcher cleanup remain active for the local branch. The default
returns True and preserves current behavior. This hook controls automatic
authorization for initial/Add/Reset; the explicit Update OAuth action still opens
authorization directly. Integrations own account/branch selection for that action.

The framework binds a temporary HTTP listener and registers a relay session before
asking your integration to build the provider URL. The default screen displays a
Markdown link and instructions to return and Continue after completing the relay
page's browser navigation to the integration host. Early Continue redisplays the
same screen and does not renew the session or regenerate the link.

The listener validates and redeems the callback in the background. It closes after
flushing its completion page, while preserving the result on the setup object.
Continue exchanges and validates the code once, then resumes discovery/manual
entry or finalizes an account returned by the continuation hook. Receipt of a callback alone is never presented as completed integration
setup.

## Provider hooks

Implement the provider URL and exchange methods on your `BaseSetupFlow` subclass.
The save hook below is for integrations managing their own credential scope and
runtime updates. Account-style integrations can instead return a configuration
from the public continuation hook described below and let the framework save it.

```python
from dataclasses import replace


async def get_oauth_authorization_url(self, session) -> str:
    # Illustrative library calls: adapt these to your provider's client.
    # The library must use the supplied redirect URI and state unchanged.
    self.provider_flow = self.provider.create_authorization_flow(
        redirect_uri=session.redirect_uri,
        state=session.state,
    )
    return self.provider_flow.authorization_url


async def handle_oauth_response(self, result):
    credentials = await self.provider_flow.exchange_code(result.code)
    await self.provider.validate_credentials(credentials)
    return credentials


async def save_oauth_configuration(self, oauth_data) -> None:
    # Example for credentials stored on the selected device. Adapt field names
    # and selection to your config; a shared account can update several entries.
    selected = next(
        (
            entry
            for entry in self.config.snapshot()
            if self.config.get_device_id(entry) == self.selected_config_id
        ),
        None,
    )
    if selected is None:
        raise ValueError("Select a configured device to update")
    updated = replace(selected, oauth_credentials=oauth_data)
    result = await self.driver.reconfigure_devices(
        [updated.identifier],
        commit=lambda: self.config.commit_updates([updated]),
        restart=True,  # Use only if old client/refresh work must be stopped.
    )
    # A failed prepare/save raises DeviceReconfigurationError. result.failed is
    # a runtime failure after saving; report/retry that separately from OAuth.
```

The framework calls `get_oauth_authorization_url()` once per attempt, at runtime,
after registration. It requires an HTTPS URL and stores it as
`self.oauth_authorization_url`. Your library owns provider endpoints, scopes,
Client ID/Secret, PKCE, code exchange, refresh, and API validation. The relay proof
is separate from provider PKCE. Keep a PKCE verifier/library flow object in memory,
replace it when building a fresh URL, and release integration-owned temporary data
when your setup handler exits or aborts.

`handle_oauth_response()` is called only for a received authorization code, never
for denial. Its opaque return value becomes `self.oauth_data`, accessible to
`discover_devices()`, `query_device()`, and additional configuration screens.
Initial setup persists credentials through the ordinary configuration path;
`save_oauth_configuration()` is called only by the dedicated OAuth update action
when `continue_after_oauth()` returns None.

For that update action, `self.selected_config_entry` provides optional context.
Your save hook decides whether credentials apply to one device, several devices,
or a shared account, and handles reconnecting running devices. It must raise on
failure and preserve previously saved credentials until the replacement is
validated and safely committed. The framework does not clear existing
configuration for this action. For the standard manager, use `snapshot()` to obtain
independent copies (including nested credentials), then `commit_updates()` to save
all affected existing entries together. Failed preparation or persistence leaves
both the live configuration and the saved file unchanged. See
[transactional updates](configuration.md#transactional-updates).

After a successful commit, refresh the affected running devices' config references
or use [runtime reconfiguration](driver.md#runtime-device-reconfiguration) as above.
By default the helper applies config live. The example requests `restart=True`
because its prepare hook must stop old refresh work before saving, and its apply
hook rebuilds cached integration clients from the committed config. Omit that
option when the client can safely read the new values while continuing to operate;
OAuth alone does not require a reconnect. A later connection failure does not undo the successful
credential save. Custom storage still owns its transaction guarantees; the framework
cannot roll back arbitrary external side effects. Existing `get()` is shallow and
`update()` still mutates entries before saving for compatibility, so use the new
methods when replacing credentials safely.

For shared refresh coordination and safe rotated-token persistence, see the
optional [OAuth token manager](token-management.md). Provider requests can still
use the integration's existing library.

## Authorization preparation and account continuation

Cloud account integrations do not need to override `_enter_oauth()` or
`_handle_discovery()`. The framework provides two public hooks:

```python
async def prepare_oauth(self, selected_config) -> None:
    # Illustrative provider code: adapt credentials and field names to your config.
    if selected_config is None:
        client_id = self._pre_discovery_data["client_id"]
        client_secret = self._pre_discovery_data["client_secret"]
    else:
        client_id = selected_config.client_id
        client_secret = selected_config.client_secret
    self.authorizing_account = selected_config
    self.provider = ProviderClient(client_id, client_secret)


async def continue_after_oauth(self, oauth_data):
    # Provider/account identity and available-device validation belong here.
    account = await self.provider.validate_account_and_units(
        oauth_data, expected_account=self.authorizing_account
    )
    return AccountConfig(
        identifier=account.identifier,
        name=account.name,
        token=oauth_data,
        client_id=self.provider.client_id,
        client_secret=self.provider.client_secret,
    )
```

`prepare_oauth(selected_config)` runs once per authorization attempt, before
binding a listener, registering with the relay, or generating the provider URL.
It also runs for manual `start_oauth()` and again for an explicit restart. Pending
Continue submissions reuse the preparation and URL. The selected config is an
independent deep copy of the chosen saved entry; None means initial/Add setup or
a shared-account update without a selection. Preparation can stage credentials
on the setup object without modifying the saved configuration. Its default is a
no-op. Do not call the OAuth lifecycle helpers from inside this hook or persist
credentials there. An exception prevents listener startup and offers Restart;
use `OAuthCallbackError` for safe, actionable error text.

`continue_after_oauth(oauth_data)` runs after a received code has been exchanged
and its result stored on the setup object. It must validate the provider account
and devices before returning a config instance. Return None to retain the existing
route. `oauth_reauthorization` identifies the dedicated Update OAuth action.

| Continuation result | Initial/Add authorization | Update OAuth authorization |
| --- | --- | --- |
| Config instance | Skip discovery/manual entry; use normal additional screens and finalization | Use additional screens, then atomically update the existing saved account |
| None (default) | Continue discovery/manual entry | Call the public `save_oauth_configuration()` hook |

Returning a config hands persistence to the framework: do not save it in the
continuation hook too. Normal `get_additional_configuration_screen()` and
`handle_additional_configuration_response()` hooks remain available, and their
responses do not rerun code exchange or account continuation. Initial/Add account
creation uses the existing finalization path; this feature does not change its
legacy persistence contract or ordinary non-OAuth setup behavior.

For a returned reauthorization config, the selected saved ID must stay unchanged.
The framework uses `commit_updates()` without removing/re-adding the old entry;
write failure, abort, or additional-screen validation failure preserves saved
credentials. Custom managers must support the transactional storage hook for this
route. Save failure returns a setup error and releases the OAuth attempt. No
runtime reconnect or client rebuild happens automatically. Use the existing
`save_oauth_configuration()` route when you need a multi-entry/custom transaction
or the driver's optional runtime reconfiguration helper. A continuation returning
None during reauthorization therefore still requires that save hook.

Both hooks default to behavior compatible with existing OAuth subclasses.
Pending/denied callbacks never invoke continuation. Provider exceptions are
reported without exposing their details, and the normal dispatcher owns phase
progression, cleanup, and temporary framework OAuth data. Integration-owned
provider clients/resources remain the integration's responsibility.

Pending, denied, expired, cancelled, and failed attempts never call the save hook.
Exchange/save errors require an explicit restart rather than retrying the same
provider code. Provider/library exception text is not displayed or logged by the
OAuth step, because it may contain secrets. Use integration-owned diagnostics
that explicitly redact credentials if more detail is needed.

## Data and screen customization

| Setup member | Meaning |
| --- | --- |
| `oauth_enabled` | Driver explicitly supplies `OAuthCallbackOptions` |
| `oauth_reauthorization` | Current attempt uses the dedicated Update OAuth action |
| `oauth_session` | Current callback session, or `None` before authorization |
| `oauth_result` / `get_oauth_result()` | Nonblocking validated callback, or `None` |
| `oauth_data` | Opaque result of your successful exchange hook |
| `oauth_authorization_url` | Provider URL, reused for the current attempt |
| `oauth_error` | Safe framework error for custom authorization screens |

Override `async get_oauth_screen()` to replace the default screen. Session and URL
are prepared before this method is called. The default response handler accepts
`oauth_action="continue"` or `oauth_action="restart"`; a submission without the
field means Continue. A custom screen should retain a restart action and report
terminal session states and `oauth_error` clearly.

Session members include `state`, `redirect_uri`, UTC `expires_at`, `status`, and
`result`. Status is one of `pending`, `received`, `denied`, `expired`, `cancelled`,
or `failed`. Results contain `state` and exactly one of `code` or `error`. Reading
the result never consumes it. The default flow advances from waiting to exchange,
continuation, and finalization, and does not exchange a code twice. Temporary framework OAuth data and pending device
configuration are discarded on setup exit; persisted tokens are unaffected.

## Manual lifecycle

Custom pre-discovery steps can start delivery themselves during an active setup:

```python
session = await self.start_oauth()  # Bind/register once, or reuse the session.
result = self.get_oauth_result()  # Check without waiting for the browser.
await self.close_oauth()  # Stop listening; retain a received result.
session = await self.restart_oauth()  # Clear temporary data; fresh state/proof.
```

These helpers require an opted-in setup dispatched through the base
`handle_driver_setup()` method. Keep that dispatcher when customizing individual
steps. `start_oauth()` does not generate a provider URL or exchange a code; manual
steps call their provider hooks as needed. It reuses terminal sessions too, until
an explicit restart. `restart_oauth()` starts the replacement session but leaves
URL construction to the caller/default screen. Await lifecycle helpers sequentially
from setup steps. Do not start them as background work, overlap lifecycle calls,
or call them from preparation/exchange/save hooks. Custom code reading/exchanging results
owns its own exchange-once guard.

`await session.wait()` is available to background tasks. Never wait for browser
completion inside a setup request. Aborts, failures, completion, and driver
shutdown still clean up manually started sessions.

The Remote supplies one active, sequential, unidirectional setup flow. The framework
follows that contract rather than coordinating competing handlers, replacement
attempts, or overlapping form submissions. Internally, one OAuth phase tracks
preparation, waiting, exchange, continuation, finalization, and failure. A pending
setup request can still be cancelled by abort/shutdown, including during listener
registration or provider exchange. Browser callbacks run independently and retain
their own validation and one-time redemption protection. Token refresh coordination
also remains independent: polling tasks sharing an account can refresh concurrently
even though setup itself is sequential.

## Listener and relay configuration

| Option | Default | Notes |
| --- | --- | --- |
| `relay_url` | `https://connect.unfurled.link` | HTTPS origin only, no trailing slash/path/query/credentials |
| `bind_host` | `0.0.0.0` | Integration host's listening interface |
| `port` | `10999` | `0` explicitly requests an OS-assigned port |
| `advertised_port` | `None` | Externally mapped port; otherwise use bound port |
| `timeout` | `600` | Positive seconds, at most 600; begins at registration |
| `integration_name` | `Your integration` | Up to 80 printable characters; blank/None uses default |
| `allowed_hosts` | `()` | Deprecated compatibility option; accepted but ignored |

Ports 8000–9200 and 13333 are prohibited for binding and advertising. A busy fixed
port fails clearly; the framework never silently changes it. Separate integration
processes sharing a network namespace need distinct ports or serialized setup.

Register `https://connect.unfurled.link/oauth/callback` with the provider, or the
same path at your overridden relay origin. Protocol v1 supports authorization-code
responses using GET query parameters. Implicit grants, fragment tokens,
`response_mode=form_post`, and device-code grants are not supported.

The browser navigates to `http://<integration-host>:<port>/oauth/callback` using
only a ticket and state. Client Secrets, PKCE verifiers, tokens, and the private
redemption proof are never placed in that URL. The listener redeems against the
configured relay over HTTPS with normal certificate validation and no redirects.
It does not enable CORS or require cross-origin fetches.

The integration host must be reachable from the browser. `0.0.0.0` is a bind
address, not a browser destination. For bridge-networked containers, map the
listener port and set `advertised_port` to the external port. The listener accepts
arbitrary browser-facing hostnames and IP addresses, including a Host header whose
port differs from its local port. No hostname allowlist is required. Callback
state, ticket, and private redemption proof still validate the authorization;
Host and forwarded headers never choose an outbound destination.

A reverse proxy can terminate HTTPS and forward `/oauth/callback` to the
integration's HTTP listener, for example `https://integration.example.com` to
`http://docker-host:10999`. The integration needs only its existing HTTP listener,
with no certificates or scheme selection. Forward to the host/container running
the integration, which may differ from the Remote. The relay must also direct
the browser to the correct external scheme and port; accepting proxy requests in
the framework does not change how the relay constructs that URL. A Remote's
packaging rules and desktop/mobile browser local-network prompts must be checked
on the real deployment.

The listener returns self-contained HTML success and error pages styled to match
Remote Connect, including light/dark themes and mobile layouts. A successful
callback confirms receipt and asks the user to return to setup and click Next;
provider exchange and account validation still happen in setup. Pages load no
scripts or external assets and do not include callback credentials.

Expiry closes the pending listener and offers Restart. Continue never extends
the deadline. Receipt stops that deadline and retains the code for Continue, but
provider code expiry can still require a restart. Pending state is memory-only:
process restarts require a new authorization. Lost responses after relay
redemption cannot safely be retried; restart sign-in in that case.

## Account-only OAuth flows

Account-only flows may implement `continue_after_oauth()` to return their
configuration without overriding `query_device()` or `get_manual_entry_form()`.
The default device/manual-entry hooks raise a clear `NotImplementedError` only
when actually reached. Returning None from the continuation still routes to
discovery/manual entry and therefore needs the relevant device hooks.

### Selecting an account resource

A configuration returned by `continue_after_oauth()` may have an empty identifier
while additional screens choose a device, site, household, or workspace. No
placeholder ID or integration-specific duplicate check is required. For example,
using integration-defined configuration fields:

```python
async def continue_after_oauth(self, oauth_data):
    return DeviceConfig(identifier="", name="Account", credentials=oauth_data)


async def get_additional_configuration_screen(self, device_config, previous_input):
    resources = await self.provider.list_resources(device_config.credentials)
    return RequestUserInput(
        "Select a resource",
        [
            {
                "id": "identifier",
                "label": {"en": "Resource"},
                "field": {
                    "dropdown": {
                        "items": [
                            {"id": resource.id, "label": {"en": resource.name}}
                            for resource in resources
                        ],
                    }
                },
            },
        ],
    )
```

The normal additional-screen handler populates matching config fields; return a
replacement configuration if the resource needs other field mapping. Additional
screens may continue until selection is complete. Then one shared completion path:

- Requires a nonempty final identifier through `get_device_id()`; whitespace-only
  IDs are invalid. No identifier is inferred from an authorization token.
- Rejects duplicates, including when a later screen replaces an earlier ID.
- Allows ordinary updates to retain their ID or move to an unused ID, rejecting
  collisions before removing the old entry.
- Requires reauthorization to retain the selected existing identity.
- Persists using the existing ordinary or OAuth transactional path.

Missing/colliding IDs return `SetupError` without saving or exchanging the code
again. Integrations can validate a selection and return another additional screen
when they want to let the user correct it within the same setup attempt. These
changes do not alter ordinary setup's persistence-failure semantics.

### Safe provider validation messages

Raise `OAuthCallbackError` with deliberately safe user-facing text from
`handle_oauth_response()`, `continue_after_oauth()`, an explicit OAuth continuation,
or `save_oauth_configuration()` to explain a provider/account failure. Preparation
already supports the same exception. For example:

```python
if not supported_resources:
    raise OAuthCallbackError(
        "This account has no supported devices. Sign in with another account."
    )
```

The framework shows this text on the OAuth error screen and offers Restart.
Empty safe messages and unexpected exceptions use the generic error. Do not wrap
arbitrary provider exception text, response bodies, tokens, or callback URLs in
`OAuthCallbackError`; the integration explicitly declares its message safe.

## Optional authorization after device selection

The default automatic authorization before discovery is unchanged. To authorize
later, override `requires_oauth()` to return False and return
`await self.enter_oauth(on_complete=self.authorization_complete)` from the setup
handler that should open authorization. It uses the same preparation, URL,
exchange, restart, error-screen, and cleanup behavior as automatic OAuth.
There is one continuation for the single sequential setup flow, not a stack of
nested flows. Starting a second attempt requires the existing Restart action.

For example, an additional configuration screen can offer optional cloud support
for a device that has already been discovered and validated:

```python
from dataclasses import replace
from ucapi import RequestUserInput


async def requires_oauth(self):
    return False  # The integration explicitly enters OAuth when requested.


async def get_additional_configuration_screen(self, device_config, previous_input):
    return RequestUserInput(
        "Cloud features",
        [
            {
                "id": "enable_cloud",
                "label": {"en": "Enable cloud features"},
                "field": {"checkbox": {"value": False}},
            },
        ],
    )


async def handle_additional_configuration_response(self, msg):
    if msg.input_values.get("enable_cloud"):
        return await self.enter_oauth(on_complete=self.authorization_complete)
    return None  # Save the pending device, including local-only choices.


async def authorization_complete(self, oauth_data):
    pending = self.pending_device_config
    if pending is None:
        raise ValueError("No pending device")
    # Provider/device identity validation must succeed before returning a config.
    await self.provider.validate_device_access(pending, oauth_data)
    return replace(pending, oauth_credentials=oauth_data)
```

`pending_device_config` exposes the staged, mutable configuration for additional
screens. It is not saved until finalization. For this explicit continuation,
`prepare_oauth(selected_config)` receives a deep copy of the pending configuration
if present; otherwise it receives the selected saved configuration as before.
The original pending object survives pending callbacks, failures, and restarts.
Avoid mutating it with unvalidated credentials; build a replacement after validation.

The continuation runs once per successful exchange and has the same return rules
as an additional-configuration handler:

- Return a configuration to save it without reopening the original additional
  screen. With no pending device, it enters ordinary configuration finalization.
- Return None or `SetupComplete()` to save the pending configuration.
- Return `RequestUserInput` to show another additional screen for the pending
  device. Its response goes to `handle_additional_configuration_response()`.
- Return `SetupError` to abort, or raise to offer a fresh authorization attempt.

With no pending configuration, returning None proceeds to discovery. A returned
additional screen requires a pending configuration. Calling `enter_oauth()`
without a continuation uses the existing `continue_after_oauth()` behavior.
Aborts, shutdown, and terminal setup results clear the continuation and pending
configuration. Existing ordinary setup persistence semantics are unchanged.

## Apply validated authorization to existing devices

`apply_oauth_configuration(replacements, restart=False)` composes safe persistence
and runtime application. The integration owns account validation, credential field
mapping, and the selection of existing configuration IDs. For example:

```python
async def save_oauth_configuration(self, oauth_data):
    replacements = [
        replace(entry, oauth_credentials=oauth_data)
        for entry in self.config.snapshot()
        if entry.account_id == self.validated_account_id
    ]
    result = await self.apply_oauth_configuration(replacements, restart=True)
    if result.failed:
        # Credentials were saved. Report a runtime recovery problem separately;
        # do not raise an authorization failure or exchange the code again.
        self.runtime_recovery_needed = result.failed
```

The helper requires at least one replacement and only updates existing IDs. It
returns `DeviceReconfigurationResult`: `committed` confirms persistence, `failed`
identifies runtime failures after the save, and `deferred` identifies devices
whose runtime application/connection was deferred. Preparation/save failures raise
`DeviceReconfigurationError` and retain the previous saved credentials. An absent
runtime device does not prevent saving its replacement.

Use the default `restart=False` for live configuration updates. Set `restart=True`
when the existing client/refresh work must drain before saving and the client must
be rebuilt afterward. This is the same lifecycle as `reconfigure_devices()`;
no automatic reconnect is added to existing OAuth flows. Existing integrations
may keep their `save_oauth_configuration()` hooks unchanged. Token rotation should
use the token manager's persistence callback, not this setup helper.
