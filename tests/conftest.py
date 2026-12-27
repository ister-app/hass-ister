"""A fake Ister server (well-known, OIDC, GraphQL over HTTP and websocket, images)."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from aiohttp import WSMsgType, web
import pytest

from custom_components.ister import api as ister_api

USER_ID = "user-1"
PHONE = {"deviceId": "dev-phone", "name": "Pixel", "platform": "ANDROID", "online": True,
         "lastSeenAt": "2026-12-13T10:00:00Z"}
TV = {"deviceId": "dev-tv", "name": "Woonkamer", "platform": "ANDROID_TV", "online": False,
      "lastSeenAt": "2026-12-13T09:00:00Z"}


def session_json(**overrides: Any) -> dict[str, Any]:
    """A nowPlaying entry for the phone."""
    return {
        "playQueueId": "pq-1", "playQueueItemId": "item-1", "userId": USER_ID,
        "mediaType": "TRACK", "mediaId": "track-1", "title": "Blue in Green",
        "durationInMilliseconds": 337000, "artworkImageId": "img-1",
        "progressInMilliseconds": 42000, "playState": "PLAYING",
        "updatedAt": "2026-12-13T10:00:00Z", "controllable": True,
        "deviceId": "dev-phone", "repeatMode": "NONE", "activityKind": "PLAYBACK",
        "progressLabel": None, "volume": 60,
    } | overrides


class FakeIster:
    """State and request log of the fake server."""

    def __init__(self) -> None:
        self.base = ""
        self.devices: list[dict[str, Any]] = [dict(PHONE), dict(TV)]
        self.sessions: list[dict[str, Any]] = []
        self.user = {"id": USER_ID, "name": "Alex"}
        self.requests: list[tuple[str, dict[str, Any]]] = []
        self.responses: dict[str, Any] = {}
        self.pending_polls = 1
        self.device_flow = True
        self.deny_login = False
        self.scopes_supported: list[str] | None = None
        self.offline_allowed = True
        self.requested_scopes: list[str] = []
        self.access_token = "access-1"
        self.refresh_token = "refresh-1"
        self.refreshes = 0
        self.refresh_fails = False
        self.expires_in = 300
        self.ws_connections = 0
        self.volume_field = True
        self.subscriptions: list[str] = []
        self.ws_tokens: list[str] = []
        self._sockets: list[web.WebSocketResponse] = []

    # --- helpers for tests ------------------------------------------------

    def calls(self, needle: str) -> list[dict[str, Any]]:
        """Variables of every GraphQL request whose document contains needle."""
        return [variables for document, variables in self.requests if needle in document]

    async def push_sessions(self, sessions: list[dict[str, Any]]) -> None:
        self.sessions = sessions
        for ws in list(self._sockets):
            await ws.send_json({"id": "1", "type": "next",
                                "payload": {"data": {"nowPlaying": sessions}}})

    async def complete_subscriptions(self) -> None:
        for ws in list(self._sockets):
            await ws.send_json({"id": "1", "type": "complete"})

    # --- handlers ---------------------------------------------------------

    async def well_known(self, request: web.Request) -> web.Response:
        return web.Response(text=(
            f"Fake Ister\n{self.base}/oidc/.well-known/openid-configuration\n{self.base}/api\n"))

    async def discovery(self, request: web.Request) -> web.Response:
        document: dict[str, Any] = {"token_endpoint": f"{self.base}/oidc/token"}
        if self.scopes_supported is not None:
            document["scopes_supported"] = self.scopes_supported
        if self.device_flow:
            document["device_authorization_endpoint"] = f"{self.base}/oidc/device"
        return web.json_response(document)

    async def device(self, request: web.Request) -> web.Response:
        form = await request.post()
        assert form["client_id"] == "ister"
        assert form["code_challenge_method"] == "S256" and form["code_challenge"]
        self.requested_scopes.append(str(form["scope"]))
        if "offline_access" in str(form["scope"]).split() and not self.offline_allowed:
            return web.json_response({"error": "invalid_scope"}, status=400)
        return web.json_response({
            "device_code": "device-code", "user_code": "ABCD-EFGH",
            "verification_uri": f"{self.base}/activate",
            "verification_uri_complete": f"{self.base}/activate?user_code=ABCD-EFGH",
            "expires_in": 600, "interval": 0,
        })

    async def token(self, request: web.Request) -> web.Response:
        form = await request.post()
        if form["grant_type"] == "refresh_token":
            if self.refresh_fails or form["refresh_token"] != self.refresh_token:
                return web.json_response({"error": "invalid_grant"}, status=400)
            self.refreshes += 1
            self.access_token = f"access-r{self.refreshes}"
            self.refresh_token = f"refresh-r{self.refreshes}"
        else:
            assert form["device_code"] == "device-code" and form["code_verifier"]
            if self.deny_login:
                return web.json_response({"error": "access_denied"}, status=400)
            if self.pending_polls > 0:
                self.pending_polls -= 1
                return web.json_response({"error": "authorization_pending"}, status=400)
        return web.json_response({"access_token": self.access_token,
                                  "refresh_token": self.refresh_token,
                                  "expires_in": self.expires_in})

    def _authorized(self, request: web.Request) -> bool:
        return request.headers.get("Authorization") == f"Bearer {self.access_token}"

    def _answer(self, document: str, variables: dict[str, Any]) -> dict[str, Any]:
        for needle, response in self.responses.items():
            if needle in document:
                return response(variables) if callable(response) else response
        if "__type" in document:
            fields = ["playQueueId", "title"] + (["volume"] if self.volume_field else [])
            return {"__type": {"fields": [{"name": name} for name in fields]}}
        if "addPlayQueueItem" in document:
            return {"addPlayQueueItem": {"id": variables["playQueueId"]}}
        if "addPlayQueueAlbum" in document:
            return {"addPlayQueueAlbum": {"id": variables["playQueueId"]}}
        if "myDevices" in document:
            return {"myDevices": self.devices}
        if "me {" in document:
            return {"me": self.user}
        if "sendPlaybackCommand" in document:
            return {"sendPlaybackCommand": True}
        if "sendDeviceCommand" in document:
            return {"sendDeviceCommand": True}
        if "trackById" in document:
            return {"trackById": {"id": "track-1", "number": 3, "artist": {"id": "p1", "name": "Miles Davis"},
                                  "album": {"id": "album-1", "name": "Kind of Blue",
                                            "artist": {"id": "p1", "name": "Miles Davis"}}}}
        raise AssertionError(f"Unexpected GraphQL document: {document}")

    async def graphql(self, request: web.Request) -> web.StreamResponse:
        if request.headers.get("Upgrade", "").lower() == "websocket":
            return await self.websocket(request)
        if not self._authorized(request):
            return web.Response(status=401)
        body = await request.json()
        self.requests.append((body["query"], body.get("variables") or {}))
        return web.json_response({"data": self._answer(body["query"], body.get("variables") or {})})

    async def websocket(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(protocols=("graphql-transport-ws",))
        await ws.prepare(request)
        self.ws_connections += 1
        try:
            async for message in ws:
                if message.type != WSMsgType.TEXT:
                    break
                frame = json.loads(message.data)
                if frame["type"] == "connection_init":
                    token = frame.get("payload", {}).get("Authorization", "")
                    self.ws_tokens.append(token)
                    if token != f"Bearer {self.access_token}":
                        await ws.close(code=4401)
                        break
                    await ws.send_json({"type": "connection_ack"})
                elif frame["type"] == "subscribe":
                    self._sockets.append(ws)
                    self.subscriptions.append(frame["payload"]["query"])
                    # The server's sink replays the latest list on subscribe.
                    await ws.send_json({"id": frame["id"], "type": "next",
                                        "payload": {"data": {"nowPlaying": self.sessions}}})
        finally:
            if ws in self._sockets:
                self._sockets.remove(ws)
        return ws

    async def image(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return web.Response(status=401)
        self.requests.append(("GET-IMAGE", {"id": request.match_info["id"], **request.query}))
        return web.Response(body=b"\x89PNG", content_type="image/png")

    async def close(self) -> None:
        for ws in list(self._sockets):
            await ws.close()


@pytest.fixture(autouse=True)
def _custom_integrations(enable_custom_integrations: None) -> None:
    """Load custom_components/ in every test."""


@pytest.fixture(autouse=True)
def _fast_reconnect(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ister_api, "_BACKOFF", (0.01,))


@pytest.fixture
async def fake(aiohttp_server: Any, socket_enabled: None) -> FakeIster:
    """A running fake server; ``fake.base`` is its http://127.0.0.1:port."""
    state = FakeIster()
    app = web.Application()
    app.router.add_get("/.well-known/ister", state.well_known)
    app.router.add_get("/oidc/.well-known/openid-configuration", state.discovery)
    app.router.add_post("/oidc/device", state.device)
    app.router.add_post("/oidc/token", state.token)
    app.router.add_route("*", "/api/graphql", state.graphql)
    app.router.add_get("/api/images/{id}/download", state.image)
    server = await aiohttp_server(app)
    state.base = f"http://127.0.0.1:{server.port}"
    yield state
    await state.close()


async def wait_for(predicate: Any, timeout: float = 5) -> None:
    """Poll until predicate() is truthy."""
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.01)
