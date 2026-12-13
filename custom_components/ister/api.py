"""Client for an Ister server: discovery, GraphQL over HTTP, subscriptions, images."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
import ipaddress
import re
from typing import Any

import aiohttp

from .auth import TokenProvider
from .const import LOGGER
from .errors import (
    IsterAuthError,
    IsterConnectionError,
    IsterError,
    IsterGraphQLError,
    IsterNotAServerError,
)

_TIMEOUT = aiohttp.ClientTimeout(total=30)
_SCHEME = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.-]*)://")
# Reconnect delays of a subscription, in seconds; the last one repeats.
_BACKOFF = (1, 2, 5, 10, 30, 60)
_WS_PROTOCOL = "graphql-transport-ws"
# Seconds of silence after which the subscription pings the server.
_PING_INTERVAL = 30


@dataclass(frozen=True, slots=True)
class ServerInfo:
    """What /.well-known/ister tells about a server."""

    identifier: str
    name: str
    oidc_url: str
    server_url: str


def normalize_server_input(raw: str) -> tuple[str, str | None] | None:
    """Split what the user typed into (identifier, explicit scheme or None).

    The identifier is the address without scheme and trailing slash, the same
    form the players store.
    """
    value = raw.strip()
    scheme: str | None = None
    match = _SCHEME.match(value)
    if match:
        scheme = match.group(1).lower()
        value = value[match.end() :]
    value = value.rstrip("/")
    if not value or re.search(r"\s", value):
        return None
    if scheme not in (None, "http", "https"):
        return None
    return value, scheme


def default_scheme(identifier: str) -> str:
    """Plain http for localhost and bare IP addresses, https for names."""
    authority = identifier.split("/", 1)[0]
    if authority.startswith("["):
        host = authority[1:].split("]", 1)[0]
    else:
        host = authority.rsplit(":", 1)[0] if authority.count(":") == 1 else authority
    if host == "localhost":
        return "http"
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return "https"
    return "http"


async def async_probe_server(session: aiohttp.ClientSession, raw: str) -> ServerInfo:
    """Fetch /.well-known/ister: three lines — name, OIDC url, server url."""
    normalized = normalize_server_input(raw)
    if normalized is None:
        raise IsterNotAServerError("Not a server address")
    identifier, scheme = normalized
    url = f"{scheme or default_scheme(identifier)}://{identifier}/.well-known/ister"
    try:
        async with session.get(url, timeout=_TIMEOUT) as response:
            if response.status != 200:
                raise IsterNotAServerError(f"HTTP {response.status} from {url}")
            body = await response.text()
    except (aiohttp.ClientError, TimeoutError) as err:
        raise IsterConnectionError(f"{url} is unreachable: {err}") from err
    lines = [line.strip() for line in body.split("\n") if line.strip()]
    if len(lines) != 3 or not all(
        line.startswith(("http://", "https://")) for line in lines[1:]
    ):
        raise IsterNotAServerError(f"{url} is not an Ister well-known file")
    return ServerInfo(
        identifier=identifier,
        name=lines[0],
        oidc_url=lines[1],
        server_url=lines[2].rstrip("/"),
    )


class IsterClient:
    """GraphQL and image access for one user on one server."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        server_url: str,
        get_token: TokenProvider,
    ) -> None:
        self._session = session
        self.server_url = server_url.rstrip("/")
        self._get_token = get_token

    async def _headers(self, *, force_refresh: bool = False) -> dict[str, str]:
        return {"Authorization": f"Bearer {await self._get_token(force_refresh=force_refresh)}"}

    async def async_query(
        self, document: str, variables: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Run a query or mutation and return its ``data``."""
        payload = {"query": document, "variables": variables or {}}
        for attempt in (0, 1):
            headers = await self._headers(force_refresh=attempt == 1)
            try:
                async with self._session.post(
                    f"{self.server_url}/graphql",
                    json=payload,
                    headers=headers,
                    timeout=_TIMEOUT,
                ) as response:
                    if response.status == 401:
                        if attempt == 0:
                            continue
                        raise IsterAuthError("The server rejected the login")
                    if response.status >= 400:
                        raise IsterConnectionError(f"GraphQL request failed: HTTP {response.status}")
                    body = await response.json(content_type=None)
            except (aiohttp.ClientError, TimeoutError, ValueError) as err:
                raise IsterConnectionError(f"GraphQL request failed: {err}") from err
            errors = body.get("errors")
            if errors:
                message = "; ".join(str(e.get("message", e)) for e in errors)
                if any(_is_unauthorized(e) for e in errors):
                    if attempt == 0:
                        continue
                    raise IsterAuthError(message)
                raise IsterGraphQLError(message)
            return body.get("data") or {}
        raise IsterAuthError("The server rejected the login")  # pragma: no cover

    async def async_fetch_image(
        self, image_id: str, *, width: int | None = None, base_url: str | None = None
    ) -> tuple[bytes | None, str | None]:
        """Download artwork; (None, None) when it cannot be had."""
        url = f"{(base_url or self.server_url).rstrip('/')}/images/{image_id}/download"
        params = {"width": str(width)} if width else None
        try:
            async with self._session.get(
                url, params=params, headers=await self._headers(), timeout=_TIMEOUT
            ) as response:
                if response.status != 200:
                    return None, None
                return await response.read(), response.headers.get("Content-Type")
        except (aiohttp.ClientError, TimeoutError, IsterError) as err:
            LOGGER.debug("Fetching image %s failed: %s", image_id, err)
            return None, None

    def subscribe(
        self,
        document: str,
        on_data: Callable[[dict[str, Any]], None],
        *,
        variables: dict[str, Any] | None = None,
        on_auth_error: Callable[[], None] | None = None,
    ) -> Subscription:
        """Open a subscription that keeps itself alive until closed."""
        return Subscription(
            self._session,
            re.sub(r"^http", "ws", f"{self.server_url}/graphql"),
            self._get_token,
            document,
            variables or {},
            on_data,
            on_auth_error,
        )


def _is_unauthorized(error: dict[str, Any]) -> bool:
    classification = str((error.get("extensions") or {}).get("classification", ""))
    return classification.upper() == "UNAUTHORIZED"


class Subscription:
    """One GraphQL subscription over graphql-transport-ws that re-opens itself.

    The socket dropping is one way a subscription ends; a ``complete`` or
    ``error`` frame from the server is another, and it leaves the socket open
    and silent. Both lead back to a fresh connection with a fresh token.
    """

    def __init__(
        self,
        session: aiohttp.ClientSession,
        url: str,
        get_token: TokenProvider,
        document: str,
        variables: dict[str, Any],
        on_data: Callable[[dict[str, Any]], None],
        on_auth_error: Callable[[], None] | None,
    ) -> None:
        self._session = session
        self._url = url
        self._get_token = get_token
        self._document = document
        self._variables = variables
        self._on_data = on_data
        self._on_auth_error = on_auth_error
        self._task: asyncio.Task[None] | None = None
        self.connected = False

    def start(self) -> None:
        """Start (or restart) the background loop."""
        if self._task is None or self._task.done():
            self._task = asyncio.get_running_loop().create_task(
                self._run(), name="ister subscription"
            )

    async def async_close(self) -> None:
        """Stop for good."""
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        self.connected = False

    async def _run(self) -> None:
        failures = 0
        while True:
            try:
                received = await self._connect_once()
            except asyncio.CancelledError:
                raise
            except IsterAuthError as err:
                LOGGER.warning("Subscription login failed: %s", err)
                if self._on_auth_error is not None:
                    self._on_auth_error()
                # Wait at the slowest pace: only a new login fixes this.
                failures = len(_BACKOFF) - 1
                received = False
            except (aiohttp.ClientError, TimeoutError, IsterError, ValueError) as err:
                LOGGER.debug("Subscription dropped: %s", err)
                received = False
            finally:
                self.connected = False
            # A connection that delivered something was healthy: start over fast.
            failures = 0 if received else failures + 1
            await asyncio.sleep(_BACKOFF[min(failures, len(_BACKOFF) - 1)])

    async def _connect_once(self) -> bool:
        """Run one connection to its end; returns whether data arrived."""
        token = await self._get_token()
        received = False
        async with self._session.ws_connect(self._url, protocols=(_WS_PROTOCOL,)) as ws:
            await ws.send_json(
                {"type": "connection_init", "payload": {"Authorization": f"Bearer {token}"}}
            )
            awaiting_pong = False
            while True:
                try:
                    message = await ws.receive(timeout=_PING_INTERVAL)
                except TimeoutError:
                    # Silence is normal when nobody plays, and also what a
                    # half-open connection looks like: ask, and give up when
                    # even the pong stays away.
                    if awaiting_pong:
                        raise IsterConnectionError("Subscription timed out") from None
                    await ws.send_json({"type": "ping"})
                    awaiting_pong = True
                    continue
                awaiting_pong = False
                if message.type != aiohttp.WSMsgType.TEXT:
                    break
                frame = message.json()
                kind = frame.get("type")
                if kind == "connection_ack":
                    await ws.send_json(
                        {
                            "id": "1",
                            "type": "subscribe",
                            "payload": {"query": self._document, "variables": self._variables},
                        }
                    )
                    self.connected = True
                elif kind == "next":
                    payload = frame.get("payload") or {}
                    if payload.get("errors"):
                        raise IsterGraphQLError(str(payload["errors"]))
                    received = True
                    self._on_data(payload.get("data") or {})
                elif kind == "ping":
                    await ws.send_json({"type": "pong"})
                elif kind in ("error", "complete"):
                    break
            # 4401/4403 are the protocol's "unauthorized"/"forbidden" closes.
            if ws.close_code in (4401, 4403):
                # The access token may simply have expired between fetch and
                # use; only a failing refresh means the login itself is gone.
                await self._get_token(force_refresh=True)
        return received
