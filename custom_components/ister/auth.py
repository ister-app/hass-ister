"""OIDC for a headless client: device authorization flow and token refresh.

Home Assistant cannot take part in the browser redirect the players use, so it
logs in with the OAuth 2.0 device authorization grant (RFC 8628): the user
opens a URL on any device, approves, and this side polls the token endpoint.
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import hashlib
import secrets
import time
from typing import Any

import aiohttp

from .const import LOGGER, OIDC_CLIENT_ID, OIDC_SCOPE, OIDC_SCOPE_OFFLINE
from .errors import IsterAuthError, IsterConnectionError, IsterDeviceFlowUnsupported

DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
_TIMEOUT = aiohttp.ClientTimeout(total=20)
# Refresh this long before the access token expires, so a request that is
# sent now still arrives with a valid token.
_EXPIRY_MARGIN = 30


@dataclass(frozen=True, slots=True)
class OidcEndpoints:
    """The two endpoints of the provider this integration talks to."""

    token: str
    device_authorization: str
    # Whether the provider knows the offline_access scope.
    offline_access: bool = False


@dataclass(frozen=True, slots=True)
class DeviceAuthorization:
    """A pending device login, as shown to the user."""

    device_code: str
    user_code: str
    verification_uri: str
    verification_uri_complete: str
    expires_at: float
    interval: float
    code_verifier: str


def _discovery_url(oidc_url: str) -> str:
    """The server's well-known file names the discovery document itself."""
    if oidc_url.rstrip("/").endswith("/.well-known/openid-configuration"):
        return oidc_url
    return oidc_url.rstrip("/") + "/.well-known/openid-configuration"


async def async_discover(session: aiohttp.ClientSession, oidc_url: str) -> OidcEndpoints:
    """Read the provider's discovery document."""
    try:
        async with session.get(_discovery_url(oidc_url), timeout=_TIMEOUT) as response:
            response.raise_for_status()
            document = await response.json(content_type=None)
    except (aiohttp.ClientError, TimeoutError, ValueError) as err:
        raise IsterConnectionError(f"OIDC discovery failed: {err}") from err
    token = document.get("token_endpoint")
    device = document.get("device_authorization_endpoint")
    if not token:
        raise IsterConnectionError("OIDC discovery document has no token endpoint")
    if not device:
        raise IsterDeviceFlowUnsupported(
            "The login provider does not offer the device authorization flow"
        )
    return OidcEndpoints(
        token=token,
        device_authorization=device,
        offline_access=OIDC_SCOPE_OFFLINE in (document.get("scopes_supported") or ()),
    )


async def _post_form(
    session: aiohttp.ClientSession, url: str, data: dict[str, str]
) -> tuple[int, dict[str, Any]]:
    try:
        async with session.post(url, data=data, timeout=_TIMEOUT) as response:
            try:
                body = await response.json(content_type=None)
            except ValueError:
                body = {}
            return response.status, body if isinstance(body, dict) else {}
    except (aiohttp.ClientError, TimeoutError) as err:
        raise IsterConnectionError(f"Login provider unreachable: {err}") from err


def _token_from_response(body: dict[str, Any], previous: dict[str, Any] | None = None) -> dict[str, Any]:
    """Normalise a token response into what is stored in the config entry."""
    access = body.get("access_token")
    if not access:
        raise IsterAuthError("Token response carries no access token")
    # A provider may omit the refresh token on a refresh: the old one stays valid.
    refresh = body.get("refresh_token") or (previous or {}).get("refresh_token")
    return {
        "access_token": access,
        "refresh_token": refresh,
        "expires_at": time.time() + float(body.get("expires_in", 60)),
    }


async def async_start_device_flow(
    session: aiohttp.ClientSession, endpoints: OidcEndpoints
) -> DeviceAuthorization:
    """Ask the provider for a user code."""
    verifier = secrets.token_urlsafe(64)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .rstrip(b"=")
        .decode()
    )

    async def request(scope: str) -> tuple[int, dict[str, Any]]:
        return await _post_form(
            session,
            endpoints.device_authorization,
            {
                "client_id": OIDC_CLIENT_ID,
                "scope": scope,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            },
        )

    # With offline_access the refresh token outlives the provider's browser
    # session, so the login lasts as long as it is used now and then.
    if endpoints.offline_access:
        status, body = await request(f"{OIDC_SCOPE} {OIDC_SCOPE_OFFLINE}")
        if status >= 400 and body.get("error") == "invalid_scope":
            # The provider knows the scope but this client may not ask for it.
            status, body = await request(OIDC_SCOPE)
    else:
        status, body = await request(OIDC_SCOPE)
    if status >= 400 or "device_code" not in body:
        description = body.get("error_description") or body.get("error") or status
        raise IsterDeviceFlowUnsupported(f"Device login was refused: {description}")
    uri = body.get("verification_uri") or body.get("verification_url") or ""
    return DeviceAuthorization(
        device_code=body["device_code"],
        user_code=body.get("user_code", ""),
        verification_uri=uri,
        verification_uri_complete=body.get("verification_uri_complete") or uri,
        expires_at=time.monotonic() + float(body.get("expires_in", 600)),
        interval=float(body.get("interval", 5)),
        code_verifier=verifier,
    )


async def async_wait_for_device_token(
    session: aiohttp.ClientSession,
    endpoints: OidcEndpoints,
    authorization: DeviceAuthorization,
) -> dict[str, Any]:
    """Poll until the user approved; raises IsterAuthError when they did not."""
    interval = authorization.interval
    while time.monotonic() < authorization.expires_at:
        await asyncio.sleep(interval)
        try:
            status, body = await _post_form(
                session,
                endpoints.token,
                {
                    "grant_type": DEVICE_GRANT,
                    "client_id": OIDC_CLIENT_ID,
                    "device_code": authorization.device_code,
                    "code_verifier": authorization.code_verifier,
                },
            )
        except IsterConnectionError as err:
            # One lost poll must not throw away a login the user is busy with.
            LOGGER.debug("Device token poll failed, retrying: %s", err)
            continue
        if status == 200:
            return _token_from_response(body)
        error = body.get("error")
        if error == "authorization_pending":
            continue
        if error == "slow_down":
            interval += 5
            continue
        raise IsterAuthError(body.get("error_description") or error or f"HTTP {status}")
    raise IsterAuthError("The login code expired")


class TokenManager:
    """Hands out a valid access token, refreshing it when needed.

    Refreshes are serialised: with refresh-token rotation two concurrent
    refreshes would fight over the same token and one of them would lose it.
    """

    def __init__(
        self,
        session: aiohttp.ClientSession,
        oidc_url: str,
        token: dict[str, Any],
        on_update: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self._session = session
        self._oidc_url = oidc_url
        self._token = dict(token)
        self._on_update = on_update
        self._endpoints: OidcEndpoints | None = None
        self._lock = asyncio.Lock()

    @property
    def token(self) -> dict[str, Any]:
        """The current token set, as persisted."""
        return dict(self._token)

    def _valid(self) -> bool:
        return bool(self._token.get("access_token")) and (
            float(self._token.get("expires_at", 0)) - _EXPIRY_MARGIN > time.time()
        )

    async def async_get_access_token(self, *, force_refresh: bool = False) -> str:
        """A token that is good for at least the next half minute."""
        if not force_refresh and self._valid():
            return self._token["access_token"]
        stale = self._token.get("access_token")
        async with self._lock:
            # Someone else refreshed while this call waited for the lock.
            if self._valid() and not (force_refresh and self._token["access_token"] == stale):
                return self._token["access_token"]
            await self._async_refresh()
            return self._token["access_token"]

    async def _async_refresh(self) -> None:
        refresh_token = self._token.get("refresh_token")
        if not refresh_token:
            raise IsterAuthError("No refresh token; log in again")
        if self._endpoints is None:
            try:
                self._endpoints = await async_discover(self._session, self._oidc_url)
            except IsterDeviceFlowUnsupported as err:
                raise IsterConnectionError(str(err)) from err
        status, body = await _post_form(
            self._session,
            self._endpoints.token,
            {
                "grant_type": "refresh_token",
                "client_id": OIDC_CLIENT_ID,
                "refresh_token": refresh_token,
            },
        )
        if status in (400, 401):
            # invalid_grant: the session ended or the refresh token was revoked.
            raise IsterAuthError(
                body.get("error_description") or body.get("error") or "Login expired"
            )
        if status != 200:
            raise IsterConnectionError(f"Token refresh failed with HTTP {status}")
        self._token = _token_from_response(body, self._token)
        if self._on_update is not None:
            self._on_update(self.token)


TokenProvider = Callable[..., Awaitable[str]]
