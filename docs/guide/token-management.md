# Shared OAuth token management

`OAuthTokenManager` is an optional provider-independent coordinator. Share **one
instance per account** across devices. Separate instances have separate locks;
the framework does not infer account identity or provide a cross-process lock.
Provider HTTP requests, token-response normalization, account validation, and
configuration layout remain integration responsibilities.

```python
from dataclasses import replace

from ucapi_framework import OAuthTokenManager, OAuthReauthorizationRequired


async def refresh(current):
    if not current.get("refresh_token"):
        raise OAuthReauthorizationRequired("Sign in again")
    # Illustrative library adapter: return normalized token data, including
    # expires_at in Unix seconds when the provider supplies an expiry.
    return await provider.refresh_tokens(current)


def persist(candidate):
    replacements = [
        replace(entry, token=candidate)
        for entry in config.snapshot()
        if entry.account_id == account_id
    ]
    return bool(replacements) and config.commit_updates(replacements)


tokens = OAuthTokenManager(
    initial_token=saved_token,
    refresh=refresh,
    persist=persist,
    refresh_margin=60,
)
access = await tokens.access_token()
```

The provider adapter must enforce request timeouts and classify authentication
errors using the provider/library response, not just HTTP status. Raise
`OAuthReauthorizationRequired` with a safe message when authorization is needed.
Other unexpected adapter exceptions become a generic `OAuthTokenRefreshError`;
their potentially sensitive text is not included. No token endpoint, client
authentication method, scopes, PKCE behavior, or HTTP session is assumed or owned.

## Token data

Token dictionaries require a nonempty `access_token`. Optional `expires_at` is a
finite Unix timestamp **in seconds**, not milliseconds. Normalize the provider's
`expires_in` in your adapter; the manager does not invent a one-hour lifetime.
Missing/None expiry means refresh on the next use. Concurrent callers still share
the same refresh, including when the returned token has no known expiry.

Refresh results omitting `refresh_token` (or setting it to None) retain the
previous refresh token. Refresh tokens are optional; adapters for other credential
models can refresh without one. Explicit replacements never inherit credentials
from the old account. Additional token fields are retained as provided by the
adapter. Token dictionaries are copied before storage, passing to callbacks, and
returning from the `token` property. Object representations do not include tokens.

`persist(candidate)` may be synchronous or asynchronous. It must return `True` or
`None` after a successful safe save, or raise/return `False` on failure. Other
return values are rejected. Use `commit_updates()` for the standard config
manager, or implement equivalent atomic behavior for custom storage. It must not
mutate live entries before a successful save. This callback should only persist
tokens; do not restart devices during every refresh.

## Concurrency and rotation

`access_token()` shares one refresh-and-save task among simultaneous callers.
Cancelling a caller does not cancel that task or another caller. Explicit token
replacement and persistence retries are serialized with refresh. Callbacks must
not call back into manager operations, which would otherwise deadlock.

On refresh, the newest token is saved before becoming the active token. If saving
fails, `OAuthTokenPersistenceError` is raised and `pending_persistence` becomes
True. The latest candidate remains privately in memory: the provider may already
have invalidated the old refresh token, so memory cannot simply be rolled back.
The next request retries saving this candidate before any further refresh. Use
`await tokens.flush()` to retry persistence without contacting the provider.
Pending credentials are not durable and will be lost on process restart; callers
must resolve save errors rather than discard the manager. An already expired
access token is not returned, but any rotated refresh token is saved first.

After an API rejects an access token, `tokens.invalidate(rejected_token)` requests
a refresh on next use only if that rejected token is still current. A late failure
from an old request does not invalidate a different token installed meanwhile.

## Setup and replacement

Keep authorization-code exchange in `handle_oauth_response()`. Return candidate
credentials and validate provider/account identity before saving or publishing
them. The token manager intentionally does not perform authorization-code exchange.

`await tokens.replace_token(validated_token)` safely saves and installs a validated
replacement, serialized after in-flight refreshes. A failed save retains the new
candidate privately for retry, while the published `token` remains unchanged.
Explicit replacement supersedes any older unsaved candidate.

For a complete device/client rebuild, use the driver's
[runtime reconfiguration API](driver.md#runtime-device-reconfiguration) with
`restart=True`. Its device
prepare hook should stop old refresh work before committing new authorization;
the apply hook can rebuild the shared manager/client from committed configuration.
Normal token rotation stays online and needs no client restart. Do not request
restart reconfiguration from a token manager's refresh or persistence
callback: stopping that same manager would wait on itself. Account selection and
which devices share credentials remain integration decisions.

## Cleanup

`await tokens.close()` stops accepting access/replacement/invalidation operations
and waits for in-flight operations, including a shielded rotated-token save.
Call it before closing the integration-owned HTTP session. It does not retry a
previously failed save automatically. If persistence failed during cleanup,
`flush()` remains available even after close. Repeated close calls are safe.
There is no periodic refresh task or network activity merely from construction.

## Connect the manager to the client

Keep the provider adapter small: implement `refresh(current)` and
`persist(candidate)` as above, then let the manager own expiry decisions,
refresh coordination, rotated-token retention, and persistence retries. Do not
keep a second refresh lock or separate cached expiry decision in the client.
The following recipes use illustrative provider library methods and exceptions;
map them to the library used by your integration.

If the library accepts an async token supplier, pass the manager method directly:

```python
client = ProviderClient(session, access_token=tokens.access_token)
```

If the library takes a token for each request, wrap its requests instead:

```python
async def authorized_request(call, *, replay_safe=False):
    access = await tokens.access_token()
    try:
        return await call(access)
    except ProviderAccessTokenRejected:
        tokens.invalidate(access)
        if not replay_safe:
            raise
    # One retry, using the manager's shared refresh/persistence path.
    # A second rejection propagates; it does not create a refresh loop.
    return await call(await tokens.access_token())


result = await authorized_request(
    lambda access: provider.get_devices(access_token=access),
    replay_safe=True,
)
```

Classify `ProviderAccessTokenRejected` in the integration adapter: a permission or
scope error is not necessarily an expired token. Invalidation only affects the
rejected token if it is still current, so a delayed failure cannot invalidate a
newer token. Only mark requests replay-safe when repeating them is safe; do not
silently retry commands whose execution status is uncertain. Provider rejection
of the refresh grant should raise `OAuthReauthorizationRequired` instead.

For a library that caches authentication, implement `call(access)` by updating
its authentication through the library's public setter before making the request.
Use the integration's existing client I/O coordination if that client cannot
safely change authentication during concurrent requests. Keep this client update
outside `persist()`: persistence must report whether credentials were saved,
while failure to apply them to a client is a separate runtime failure. A failed
client update must not discard a newly persisted rotated refresh token.

## Device shutdown and reconnect recipe

Drain the manager before closing the session its refresh callback uses. A device
whose superclass closes that session can use:

```python
async def cleanup_resources(self):
    try:
        if self.tokens is not None:
            await self.tokens.close()
            await self.tokens.flush()
    finally:
        await super().cleanup_resources()
```

Keep `self.tokens` if flushing fails. Before reconnect creates another manager,
retry `await self.tokens.flush()`; replace it only after that succeeds, using the
latest saved token. The old manager is closed, but `flush()` remains supported.
This prevents reconnect from using an invalidated old refresh token while newer
rotated credentials are still awaiting persistence. The refresh adapter should
persist normalized `expires_at` and refresh-token fields together; the manager
handles an omitted rotated refresh token without inventing an expiry.

For deliberate reauthorization with a client rebuild, the device's
`prepare_for_reconfiguration()` should drain old work before committing, and its
`apply_configuration()` should discard the old manager/client only after a
successful commit. Normal refresh uses the same live manager and does not call
runtime reconfiguration. Share one manager per account, including its shutdown
ownership, when several devices use that account.
