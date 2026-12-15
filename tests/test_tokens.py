"""Provider-independent refresh sharing, rotation persistence, and replacement."""

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from ucapi_framework import (
    OAuthTokenManager,
    OAuthTokenError,
    OAuthTokenRefreshError,
    OAuthTokenPersistenceError,
    OAuthReauthorizationRequired,
)


def token(access="old-access", refresh="old-refresh", expiry=900):
    return {"access_token": access, "refresh_token": refresh, "expires_at": expiry}


def manager(*, initial=None, refresh=None, persist=None):
    return OAuthTokenManager(
        initial_token=initial if initial is not None else token(),
        refresh=refresh
        if refresh is not None
        else AsyncMock(return_value=token("new-access", "rotated", 2000)),
        persist=persist if persist is not None else Mock(return_value=True),
        clock=lambda: 1000,
    )


async def test_valid_token_needs_no_provider_request_or_save():
    refresh, save = AsyncMock(), Mock()
    tokens = manager(initial=token(expiry=2000), refresh=refresh, persist=save)
    assert await tokens.access_token() == "old-access"
    refresh.assert_not_awaited()
    save.assert_not_called()
    await tokens.close()


async def test_concurrent_callers_share_refresh_and_rotated_token_save():
    entered, release = asyncio.Event(), asyncio.Event()

    async def refresh(current):
        assert current["refresh_token"] == "old-refresh"
        entered.set()
        await release.wait()
        return token("new-access", "rotated", 2000)

    save = AsyncMock(return_value=True)
    request = AsyncMock(side_effect=refresh)
    tokens = manager(refresh=request, persist=save)
    callers = [asyncio.create_task(tokens.access_token()) for _ in range(20)]
    await entered.wait()
    release.set()
    assert await asyncio.gather(*callers) == ["new-access"] * 20
    request.assert_awaited_once()
    save.assert_awaited_once()
    assert tokens.token["refresh_token"] == "rotated"


@pytest.mark.parametrize("failure", [False, "raise", "wrong_type"])
async def test_failed_rotation_save_retains_candidate_and_retries_without_refresh(
    failure,
):
    save = Mock(
        side_effect=ValueError("private-token") if failure == "raise" else None,
        return_value={"bad": True} if failure == "wrong_type" else False,
    )
    request = AsyncMock(return_value=token("new-access", "rotated", 2000))
    tokens = manager(refresh=request, persist=save)
    with pytest.raises(OAuthTokenPersistenceError) as caught:
        await tokens.access_token()
    assert "private-token" not in str(caught.value)
    assert tokens.token["refresh_token"] == "old-refresh" and tokens.pending_persistence
    save.side_effect = None
    save.return_value = True
    assert await tokens.access_token() == "new-access"
    assert tokens.token["refresh_token"] == "rotated" and not tokens.pending_persistence
    request.assert_awaited_once()
    assert save.call_count == 2


async def test_refresh_preserves_omitted_refresh_token_without_requiring_one():
    tokens = manager(
        refresh=AsyncMock(return_value={"access_token": "new", "expires_at": 2000})
    )
    await tokens.access_token()
    assert tokens.token["refresh_token"] == "old-refresh"
    other = manager(
        initial={"access_token": "client-credentials", "expires_at": 900},
        refresh=AsyncMock(return_value={"access_token": "new", "expires_at": 2000}),
    )
    assert await other.access_token() == "new"
    assert "refresh_token" not in other.token


async def test_missing_expiry_has_no_invented_lifetime():
    request = AsyncMock(return_value={"access_token": "new"})
    tokens = manager(initial={"access_token": "old"}, refresh=request)
    await tokens.access_token()
    await tokens.access_token()
    assert request.await_count == 2


async def test_expired_response_is_not_returned_but_rotated_refresh_is_saved():
    save = Mock(return_value=True)
    tokens = manager(
        refresh=AsyncMock(return_value=token("expired", "rotated", 999)), persist=save
    )
    with pytest.raises(OAuthTokenRefreshError, match="expired"):
        await tokens.access_token()
    assert tokens.token["refresh_token"] == "rotated"
    save.assert_called_once()


async def test_refresh_margin_and_stale_401_invalidation():
    request = AsyncMock(return_value=token("new", expiry=2000))
    tokens = manager(initial=token(expiry=1050), refresh=request)
    assert await tokens.access_token() == "new"
    tokens.invalidate("old-access")
    await tokens.access_token()
    assert request.await_count == 1
    tokens.invalidate("new")
    await tokens.access_token()
    assert request.await_count == 2


@pytest.mark.parametrize(
    "bad",
    [
        None,
        [],
        {},
        {"access_token": ""},
        {"access_token": "ok", "expires_at": float("nan")},
        {"access_token": "ok", "expires_at": True},
        {"access_token": "ok", "refresh_token": 42},
    ],
)
async def test_invalid_provider_response_never_publishes_or_persists(bad):
    save = Mock()
    tokens = manager(refresh=AsyncMock(return_value=bad), persist=save)
    with pytest.raises(OAuthTokenRefreshError):
        await tokens.access_token()
    assert tokens.token == token()
    save.assert_not_called()


async def test_provider_error_classification_and_safe_unclassified_error():
    tokens = manager(
        refresh=AsyncMock(side_effect=OAuthReauthorizationRequired("Authorize again"))
    )
    with pytest.raises(OAuthReauthorizationRequired):
        await tokens.access_token()
    tokens = manager(
        refresh=AsyncMock(side_effect=ValueError("provider-private-secret"))
    )
    with pytest.raises(OAuthTokenRefreshError) as caught:
        await tokens.access_token()
    assert "private" not in str(caught.value)
    assert "old-access" not in repr(tokens)


async def test_cancelled_waiter_does_not_cancel_refresh_or_save():
    entered, release = asyncio.Event(), asyncio.Event()

    async def refresh(current):
        entered.set()
        await release.wait()
        return token("new", "rotated", 2000)

    save = AsyncMock(return_value=None)
    tokens = manager(refresh=refresh, persist=save)
    first = asyncio.create_task(tokens.access_token())
    await entered.wait()
    second = asyncio.create_task(tokens.access_token())
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    release.set()
    assert await second == "new"
    save.assert_awaited_once()


async def test_replacement_serializes_after_old_refresh_and_does_not_inherit_credentials():
    entered, release = asyncio.Event(), asyncio.Event()

    async def refresh(current):
        entered.set()
        await release.wait()
        return token("refreshed-old-account", "rotated-old-account", 2000)

    save = Mock(return_value=True)
    tokens = manager(refresh=refresh, persist=save)
    refreshing = asyncio.create_task(tokens.access_token())
    await entered.wait()
    replacement = asyncio.create_task(
        tokens.replace_token({"access_token": "new-account", "expires_at": 3000})
    )
    await asyncio.sleep(0)
    release.set()
    await asyncio.gather(refreshing, replacement)
    assert tokens.token == {"access_token": "new-account", "expires_at": 3000}
    assert save.call_count == 2
    assert await tokens.access_token() == "new-account"


async def test_callback_and_property_copies_are_independent():
    initial = token()

    async def refresh(current):
        current["access_token"] = "adapter-mutation"
        return token("new", "rotated", 2000)

    def save(candidate):
        candidate["access_token"] = "save-mutation"
        return True

    tokens = manager(initial=initial, refresh=refresh, persist=save)
    initial["access_token"] = "caller-mutation"
    assert await tokens.access_token() == "new"
    copy = tokens.token
    copy["access_token"] = "property-mutation"
    assert tokens.token["access_token"] == "new"


async def test_close_drains_work_and_flush_can_recover_failed_save_after_close():
    entered, release = asyncio.Event(), asyncio.Event()

    async def refresh(current):
        entered.set()
        await release.wait()
        return token("new", "rotated", 2000)

    save = Mock(return_value=False)
    tokens = manager(refresh=refresh, persist=save)
    accessing = asyncio.create_task(tokens.access_token())
    await entered.wait()
    closing = asyncio.create_task(tokens.close())
    await asyncio.sleep(0)
    assert not closing.done()
    release.set()
    with pytest.raises(OAuthTokenPersistenceError):
        await accessing
    await closing
    with pytest.raises(OAuthTokenError, match="closed"):
        await tokens.access_token()
    save.return_value = None
    await tokens.flush()
    assert not tokens.pending_persistence and tokens.token["refresh_token"] == "rotated"
    await tokens.close()


async def test_callback_reentrance_fails_without_deadlock():
    tokens: OAuthTokenManager

    async def refresh(current):
        return {"access_token": await tokens.access_token()}

    tokens = manager(refresh=refresh)
    with pytest.raises(OAuthTokenError, match="callbacks"):
        await asyncio.wait_for(tokens.access_token(), 1)


@pytest.mark.parametrize("margin", [-1, float("inf"), float("nan")])
def test_invalid_refresh_margin(margin):
    with pytest.raises(ValueError):
        OAuthTokenManager(refresh=AsyncMock(), persist=Mock(), refresh_margin=margin)
