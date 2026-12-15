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
and its dispatcher locking/cleanup remain active for the local branch. The default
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
entry. Receipt of a callback alone is never presented as completed integration
setup.

## Provider hooks

Implement these async methods on your `BaseSetupFlow` subclass:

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
`save_oauth_configuration()` is called only by the dedicated OAuth update action.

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

Pending, denied, expired, cancelled, and failed attempts never call the save hook.
Exchange/save errors require an explicit restart rather than retrying the same
provider code. Provider/library exception text is not displayed or logged by the
OAuth step, because it may contain secrets. Use integration-owned diagnostics
that explicitly redact credentials if more detail is needed.

## Data and screen customization

| Setup member | Meaning |
| --- | --- |
| `oauth_enabled` | Driver explicitly supplies `OAuthCallbackOptions` |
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
the result never consumes it. The default flow serializes form submissions and
does not exchange a code twice. Temporary framework OAuth data and pending device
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
URL construction to the caller/default screen. Never restart concurrently with a
custom token exchange or save operation. Custom code reading/exchanging results
owns its own exchange-once guard.

`await session.wait()` is available to background tasks. Never wait for browser
completion inside a setup request. Aborts, failures, completion, and driver
shutdown still clean up manually started sessions. One active setup is allowed
per driver; concurrent new setup requests are rejected until the active attempt
finishes or aborts.

## Listener and relay configuration

| Option | Default | Notes |
| --- | --- | --- |
| `relay_url` | `https://connect.unfurled.link` | HTTPS origin only, no trailing slash/path/query/credentials |
| `bind_host` | `0.0.0.0` | Integration host's listening interface |
| `port` | `10999` | `0` explicitly requests an OS-assigned port |
| `advertised_port` | `None` | Externally mapped port; otherwise use bound port |
| `timeout` | `600` | Positive seconds, at most 600; begins at registration |
| `integration_name` | `Your integration` | Up to 80 printable characters; blank/None uses default |
| `allowed_hosts` | `()` | Additional browser-facing hostname/IP aliases for Host validation |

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
listener port and set `advertised_port` to the external port. Add the host's LAN IP
or browser-facing alias to `allowed_hosts` when it differs from the listener's
local destination address. A Remote's packaging rules and desktop/mobile browser
local-network prompts must be checked on the real deployment.

Expiry closes the pending listener and offers Restart. Continue never extends
the deadline. Receipt stops that deadline and retains the code for Continue, but
provider code expiry can still require a restart. Pending state is memory-only:
process restarts require a new authorization. Lost responses after relay
redemption cannot safely be retried; restart sign-in in that case.
