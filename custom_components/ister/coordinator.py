"""Coordinator: devices are polled, playback sessions are pushed."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from . import queries
from .api import IsterClient, Subscription
from .auth import TokenManager
from .const import DEVICE_POLL_INTERVAL, DOMAIN, LOGGER
from .errors import IsterAuthError, IsterError
from .models import IsterData, IsterDevice, IsterSession, MediaDetails

type IsterConfigEntry = ConfigEntry[IsterRuntime]

# Details are small, but a long-running instance sees a lot of tracks.
_DETAILS_CACHE_SIZE = 256


@dataclass(slots=True)
class IsterRuntime:
    """What a loaded config entry owns."""

    client: IsterClient
    tokens: TokenManager
    coordinator: IsterCoordinator


class IsterCoordinator(DataUpdateCoordinator[IsterData]):
    """Devices and now-playing sessions of one user on one server."""

    config_entry: IsterConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: IsterConfigEntry,
        client: IsterClient,
        user_id: str,
    ) -> None:
        super().__init__(
            hass,
            LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {entry.title}",
            update_interval=DEVICE_POLL_INTERVAL,
        )
        self.client = client
        self.user_id = user_id
        self.data = IsterData()
        self._subscription: Subscription | None = None
        self.supports_volume = False
        self._details: dict[tuple[str, str], MediaDetails] = {}
        self._details_pending: set[tuple[str, str]] = set()
        # Image id -> node that serves it, learned while browsing.
        self.image_nodes: dict[str, str] = {}

    async def _async_update_data(self) -> IsterData:
        try:
            result = await self.client.async_query(queries.MY_DEVICES)
        except IsterAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except IsterError as err:
            raise UpdateFailed(str(err)) from err
        devices = {
            device.device_id: device
            for device in map(IsterDevice.from_json, result.get("myDevices") or [])
        }
        return replace(self.data, devices=devices)

    async def async_detect_features(self) -> None:
        """Find out what this server version can do."""
        try:
            result = await self.client.async_query(queries.SESSION_FIELDS)
            fields = {f["name"] for f in (result.get("__type") or {}).get("fields") or []}
        except (IsterError, KeyError, TypeError):
            # Introspection may be switched off; then it is the common subset.
            fields = set()
        self.supports_volume = "volume" in fields

    def start_subscription(self) -> None:
        """Open the nowPlaying subscription; it replays the current list at once."""
        self._subscription = self.client.subscribe(
            queries.NOW_PLAYING_WITH_VOLUME if self.supports_volume else queries.NOW_PLAYING,
            self._handle_now_playing,
            on_auth_error=self._handle_auth_error,
        )
        self._subscription.start()

    async def async_shutdown(self) -> None:
        """Close the subscription with the coordinator."""
        if self._subscription is not None:
            await self._subscription.async_close()
            self._subscription = None
        await super().async_shutdown()

    @callback
    def _handle_auth_error(self) -> None:
        self.config_entry.async_start_reauth(self.hass)

    @callback
    def _handle_now_playing(self, data: dict[str, Any]) -> None:
        sessions: list[IsterSession] = []
        for raw in data.get("nowPlaying") or []:
            try:
                sessions.append(IsterSession.from_json(raw))
            except (KeyError, TypeError, ValueError):
                LOGGER.debug("Skipping malformed session: %s", raw)
        for session in sessions:
            self._ensure_details(session)
        # Not async_set_updated_data: that restarts the poll timer, and with a
        # heartbeat every few seconds the devices would never be polled again
        # for as long as something plays.
        self.data = replace(self.data, sessions=tuple(sessions))
        self.async_update_listeners()

    # --- details of what plays ------------------------------------------

    def details_for(self, session: IsterSession) -> MediaDetails | None:
        """Cached details; None until they were fetched."""
        key = session.media_key
        return self._details.get(key) if key else None

    def _ensure_details(self, session: IsterSession) -> None:
        key = session.media_key
        if (
            key is None
            or key[0] not in _DETAIL_QUERIES
            or session.user_id != self.user_id
            or key in self._details
            or key in self._details_pending
        ):
            return
        self._details_pending.add(key)
        self.config_entry.async_create_background_task(
            self.hass, self._async_fetch_details(key), name="ister media details"
        )

    async def _async_fetch_details(self, key: tuple[str, str]) -> None:
        document, parse = _DETAIL_QUERIES[key[0]]
        try:
            result = await self.client.async_query(document, {"id": key[1]})
            details = parse(result)
        except asyncio.CancelledError:
            raise
        except (IsterError, KeyError, TypeError, AttributeError):
            # The title from the session is still shown; do not retry per heartbeat.
            LOGGER.debug("No details for %s %s", *key)
            details = MediaDetails()
        finally:
            self._details_pending.discard(key)
        if len(self._details) >= _DETAILS_CACHE_SIZE:
            self._details.pop(next(iter(self._details)))
        self._details[key] = details
        self.async_update_listeners()


def _track(result: dict[str, Any]) -> MediaDetails:
    track = result["trackById"]
    album = track.get("album") or {}
    return MediaDetails(
        artist=(track.get("artist") or {}).get("name"),
        album=album.get("name"),
        album_artist=(album.get("artist") or {}).get("name"),
        track=track.get("number"),
    )


def _episode(result: dict[str, Any]) -> MediaDetails:
    episode = result["episodeById"]
    return MediaDetails(
        series=(episode.get("show") or {}).get("name"),
        season=(episode.get("season") or {}).get("number"),
        episode=episode.get("number"),
    )


def _chapter(result: dict[str, Any]) -> MediaDetails:
    chapter = result["chapterById"]
    book = chapter.get("book") or {}
    author = (book.get("author") or {}).get("name")
    return MediaDetails(
        artist=author, album=book.get("title"), album_artist=author, track=chapter.get("number")
    )


def _podcast_episode(result: dict[str, Any]) -> MediaDetails:
    podcast = result["podcastEpisodeById"].get("podcast") or {}
    return MediaDetails(
        artist=podcast.get("author"), album=podcast.get("title"), album_artist=podcast.get("author")
    )


_DETAIL_QUERIES = {
    "TRACK": (queries.TRACK_DETAILS, _track),
    "EPISODE": (queries.EPISODE_DETAILS, _episode),
    "CHAPTER": (queries.CHAPTER_DETAILS, _chapter),
    "PODCAST_EPISODE": (queries.PODCAST_EPISODE_DETAILS, _podcast_episode),
}
