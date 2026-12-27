"""The client library against the fake server."""

from __future__ import annotations

import time
from typing import Any

import aiohttp
import pytest

from custom_components.ister import auth, queries
from custom_components.ister.api import (
    IsterClient,
    async_probe_server,
    default_scheme,
    normalize_server_input,
)
from custom_components.ister.errors import (
    IsterAuthError,
    IsterConnectionError,
    IsterDeviceFlowUnsupported,
    IsterNotAServerError,
)

from .conftest import FakeIster, session_json, wait_for


@pytest.fixture
async def http() -> aiohttp.ClientSession:
    async with aiohttp.ClientSession() as session:
        yield session


def test_normalize_server_input() -> None:
    assert normalize_server_input(" https://media.example.com/ ") == ("media.example.com", "https")
    assert normalize_server_input("localhost:8080/api") == ("localhost:8080/api", None)
    assert normalize_server_input("") is None
    assert normalize_server_input("two words") is None
    assert normalize_server_input("ftp://media.example.com") is None


@pytest.mark.parametrize(
    ("identifier", "scheme"),
    [
        ("media.example.com", "https"),
        ("media.example.com:8443/api", "https"),
        ("localhost:8080/api", "http"),
        ("192.168.1.10:8080", "http"),
        ("[::1]:8080", "http"),
    ],
)
def test_default_scheme(identifier: str, scheme: str) -> None:
    assert default_scheme(identifier) == scheme


async def test_probe_server(fake: FakeIster, http: aiohttp.ClientSession) -> None:
    info = await async_probe_server(http, fake.base + "/")
    assert info.name == "Fake Ister"
    assert info.server_url == f"{fake.base}/api"
    assert info.identifier == fake.base.removeprefix("http://")


async def test_probe_not_an_ister_server(fake: FakeIster, http: aiohttp.ClientSession) -> None:
    with pytest.raises(IsterNotAServerError):
        await async_probe_server(http, fake.base + "/oidc")


async def test_probe_unreachable(http: aiohttp.ClientSession, socket_enabled: None) -> None:
    with pytest.raises(IsterConnectionError):
        await async_probe_server(http, "127.0.0.1:9")


async def test_device_flow(fake: FakeIster, http: aiohttp.ClientSession) -> None:
    endpoints = await auth.async_discover(http, f"{fake.base}/oidc/.well-known/openid-configuration")
    authorization = await auth.async_start_device_flow(http, endpoints)
    assert authorization.user_code == "ABCD-EFGH"
    assert "user_code=ABCD-EFGH" in authorization.verification_uri_complete
    fake.pending_polls = 2
    token = await auth.async_wait_for_device_token(http, endpoints, authorization)
    assert token["access_token"] == "access-1"
    assert token["refresh_token"] == "refresh-1"
    assert token["expires_at"] > time.time()


async def test_device_flow_asks_for_offline_access(
    fake: FakeIster, http: aiohttp.ClientSession
) -> None:
    fake.scopes_supported = ["openid", "offline_access"]
    endpoints = await auth.async_discover(http, f"{fake.base}/oidc")
    await auth.async_start_device_flow(http, endpoints)
    assert fake.requested_scopes == ["openid offline_access"]


async def test_device_flow_without_offline_access(
    fake: FakeIster, http: aiohttp.ClientSession
) -> None:
    # Not advertised: not asked for.
    endpoints = await auth.async_discover(http, f"{fake.base}/oidc")
    await auth.async_start_device_flow(http, endpoints)
    assert fake.requested_scopes == ["openid"]


async def test_device_flow_offline_access_refused(
    fake: FakeIster, http: aiohttp.ClientSession
) -> None:
    fake.scopes_supported = ["openid", "offline_access"]
    fake.offline_allowed = False
    endpoints = await auth.async_discover(http, f"{fake.base}/oidc")
    authorization = await auth.async_start_device_flow(http, endpoints)
    assert authorization.user_code == "ABCD-EFGH"
    assert fake.requested_scopes == ["openid offline_access", "openid"]


async def test_device_flow_denied(fake: FakeIster, http: aiohttp.ClientSession) -> None:
    endpoints = await auth.async_discover(http, f"{fake.base}/oidc")
    authorization = await auth.async_start_device_flow(http, endpoints)
    fake.deny_login = True
    with pytest.raises(IsterAuthError):
        await auth.async_wait_for_device_token(http, endpoints, authorization)


async def test_discovery_without_device_flow(fake: FakeIster, http: aiohttp.ClientSession) -> None:
    fake.device_flow = False
    with pytest.raises(IsterDeviceFlowUnsupported):
        await auth.async_discover(http, f"{fake.base}/oidc")


def _manager(fake: FakeIster, http: aiohttp.ClientSession, stored: list[dict[str, Any]], **token: Any):
    return auth.TokenManager(
        http,
        f"{fake.base}/oidc",
        {"access_token": "access-1", "refresh_token": "refresh-1",
         "expires_at": time.time() + 300} | token,
        stored.append,
    )


async def test_token_is_reused_until_it_expires(fake: FakeIster, http: aiohttp.ClientSession) -> None:
    stored: list[dict[str, Any]] = []
    tokens = _manager(fake, http, stored)
    assert await tokens.async_get_access_token() == "access-1"
    assert fake.refreshes == 0 and not stored


async def test_expired_token_is_refreshed_once_and_stored(
    fake: FakeIster, http: aiohttp.ClientSession
) -> None:
    import asyncio

    stored: list[dict[str, Any]] = []
    tokens = _manager(fake, http, stored, expires_at=time.time() - 1)
    results = await asyncio.gather(*(tokens.async_get_access_token() for _ in range(5)))
    # Rotation: a second refresh with the old refresh token would be refused.
    assert set(results) == {"access-r1"}
    assert fake.refreshes == 1
    assert stored[-1]["refresh_token"] == "refresh-r1"


async def test_revoked_refresh_token_is_an_auth_error(
    fake: FakeIster, http: aiohttp.ClientSession
) -> None:
    fake.refresh_fails = True
    tokens = _manager(fake, http, [], expires_at=0)
    with pytest.raises(IsterAuthError):
        await tokens.async_get_access_token()


async def test_query_retries_once_after_401(fake: FakeIster, http: aiohttp.ClientSession) -> None:
    # The stored access token looks valid here but the server no longer takes it.
    tokens = _manager(fake, http, [], access_token="stale")
    client = IsterClient(http, f"{fake.base}/api", tokens.async_get_access_token)
    assert (await client.async_query(queries.ME))["me"]["name"] == "Alex"
    assert fake.refreshes == 1


async def test_fetch_image_sends_login_and_width(fake: FakeIster, http: aiohttp.ClientSession) -> None:
    tokens = _manager(fake, http, [])
    client = IsterClient(http, f"{fake.base}/api", tokens.async_get_access_token)
    content, content_type = await client.async_fetch_image("img-1", width=320)
    assert content == b"\x89PNG" and content_type == "image/png"
    assert fake.calls("GET-IMAGE") == [{"id": "img-1", "width": "320"}]


async def test_subscription_replays_pushes_and_survives_complete(
    fake: FakeIster, http: aiohttp.ClientSession
) -> None:
    tokens = _manager(fake, http, [])
    client = IsterClient(http, f"{fake.base}/api", tokens.async_get_access_token)
    received: list[list[dict[str, Any]]] = []
    subscription = client.subscribe(queries.NOW_PLAYING, lambda d: received.append(d["nowPlaying"]))
    subscription.start()
    try:
        await wait_for(lambda: received == [[]])
        await fake.push_sessions([session_json()])
        await wait_for(lambda: len(received) == 2)
        assert received[1][0]["title"] == "Blue in Green"

        # A server-sent complete closes the stream but not the socket.
        await fake.complete_subscriptions()
        await wait_for(lambda: fake.ws_connections == 2 and len(received) == 3)
        assert received[2][0]["playQueueId"] == "pq-1"
    finally:
        await subscription.async_close()


async def test_subscription_refreshes_a_rejected_token(
    fake: FakeIster, http: aiohttp.ClientSession
) -> None:
    tokens = _manager(fake, http, [], access_token="stale")
    client = IsterClient(http, f"{fake.base}/api", tokens.async_get_access_token)
    received: list[Any] = []
    subscription = client.subscribe(queries.NOW_PLAYING, received.append)
    subscription.start()
    try:
        await wait_for(lambda: received)
        assert fake.ws_tokens == ["Bearer stale", "Bearer access-r1"]
    finally:
        await subscription.async_close()


async def test_subscription_reports_a_lost_login(fake: FakeIster, http: aiohttp.ClientSession) -> None:
    fake.refresh_fails = True
    tokens = _manager(fake, http, [], access_token="stale")
    client = IsterClient(http, f"{fake.base}/api", tokens.async_get_access_token)
    lost: list[bool] = []
    subscription = client.subscribe(
        queries.NOW_PLAYING, lambda d: None, on_auth_error=lambda: lost.append(True)
    )
    subscription.start()
    try:
        await wait_for(lambda: lost)
    finally:
        await subscription.async_close()


async def test_subscription_reconnects_when_the_server_goes_silent(
    fake: FakeIster, http: aiohttp.ClientSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from custom_components.ister import api

    # The fake never answers a ping, like a half-open connection.
    monkeypatch.setattr(api, "_PING_INTERVAL", 0.05)
    tokens = _manager(fake, http, [])
    client = IsterClient(http, f"{fake.base}/api", tokens.async_get_access_token)
    subscription = client.subscribe(queries.NOW_PLAYING, lambda d: None)
    subscription.start()
    try:
        await wait_for(lambda: fake.ws_connections >= 2)
    finally:
        await subscription.async_close()
