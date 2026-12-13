"""Media player entities: one per registered Ister player of the user."""

from __future__ import annotations

from datetime import datetime
import hashlib
from typing import Any

from homeassistant.components.media_player import (
    BrowseError,
    BrowseMedia,
    ATTR_MEDIA_ENQUEUE,
    MediaPlayerDeviceClass,
    MediaPlayerEnqueue,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
    MediaType,
    RepeatMode,
    SearchMedia,
    SearchMediaQuery,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv, entity_platform
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
import voluptuous as vol

from . import queries
from .browse import IsterBrowser
from .const import ARTWORK_WIDTH, CONF_SERVER_URL, DOMAIN, THUMBNAIL_WIDTH
from .coordinator import IsterConfigEntry, IsterCoordinator
from .errors import IsterError
from .models import IsterDevice, IsterSession, MediaDetails

PARALLEL_UPDATES = 0

_ALWAYS = (
    MediaPlayerEntityFeature.BROWSE_MEDIA
    | MediaPlayerEntityFeature.PLAY_MEDIA
    | MediaPlayerEntityFeature.MEDIA_ENQUEUE
    | MediaPlayerEntityFeature.SEARCH_MEDIA
)
_VOLUME = MediaPlayerEntityFeature.VOLUME_SET | MediaPlayerEntityFeature.VOLUME_STEP

SERVICE_TRANSFER_PLAYBACK = "transfer_playback"
ATTR_TARGET = "target"
_TRANSPORT = (
    MediaPlayerEntityFeature.PLAY
    | MediaPlayerEntityFeature.PAUSE
    | MediaPlayerEntityFeature.STOP
    | MediaPlayerEntityFeature.NEXT_TRACK
    | MediaPlayerEntityFeature.PREVIOUS_TRACK
    | MediaPlayerEntityFeature.SEEK
    | MediaPlayerEntityFeature.REPEAT_SET
)

_CONTENT_TYPE = {
    "MOVIE": MediaType.MOVIE,
    "EPISODE": MediaType.TVSHOW,
    "TRACK": MediaType.MUSIC,
    "CHAPTER": MediaType.MUSIC,
    "PODCAST_EPISODE": MediaType.PODCAST,
    "GAME": MediaType.GAME,
}

_PLATFORM_MODEL = {
    "ANDROID": "Android",
    "ANDROID_TV": "Android TV",
    "IOS": "iOS",
    "LINUX": "Linux",
    "MACOS": "macOS",
    "WINDOWS": "Windows",
    "WEB": "Web",
}

_REPEAT_FROM_SERVER = {"NONE": RepeatMode.OFF, "ALL": RepeatMode.ALL, "ONE": RepeatMode.ONE}
_REPEAT_TO_SERVER = {mode: name for name, mode in _REPEAT_FROM_SERVER.items()}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: IsterConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add an entity per device, and for every device registered later."""
    coordinator = entry.runtime_data.coordinator
    known: set[str] = set()

    @callback
    def _add_new() -> None:
        new = [d for d in coordinator.data.devices.values() if d.device_id not in known]
        if new:
            known.update(d.device_id for d in new)
            async_add_entities(IsterMediaPlayer(coordinator, d) for d in new)

    _add_new()
    entry.async_on_unload(coordinator.async_add_listener(_add_new))

    entity_platform.async_get_current_platform().async_register_entity_service(
        SERVICE_TRANSFER_PLAYBACK,
        {vol.Required(ATTR_TARGET): cv.entity_id},
        "async_transfer_playback",
    )


class IsterMediaPlayer(CoordinatorEntity[IsterCoordinator], MediaPlayerEntity):
    """One Ister player (a phone, a TV, a desktop app, a browser tab)."""

    _attr_has_entity_name = True
    _attr_name = None

    def __init__(self, coordinator: IsterCoordinator, device: IsterDevice) -> None:
        super().__init__(coordinator)
        self._device_id = device.device_id
        entry = coordinator.config_entry
        # A device id is only unique per user, hence the user in both ids.
        identifier = f"{coordinator.user_id}_{device.device_id}"
        self._attr_unique_id = identifier
        self._attr_device_class = (
            MediaPlayerDeviceClass.TV if device.platform == "ANDROID_TV" else None
        )
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, identifier)},
            name=device.name,
            manufacturer="Ister",
            model=_PLATFORM_MODEL.get(device.platform, "Player"),
            configuration_url=entry.data[CONF_SERVER_URL],
        )
        self._image: tuple[str, bytes, str | None] | None = None
        self._browser = IsterBrowser(
            coordinator.client, self._thumbnail_url, coordinator.hass.config.language
        )

    # --- state -----------------------------------------------------------

    @property
    def _device(self) -> IsterDevice | None:
        return self.coordinator.data.devices.get(self._device_id)

    @property
    def _label(self) -> str:
        device = self._device
        return device.name if device else "The player"

    @property
    def _session(self) -> IsterSession | None:
        return self.coordinator.data.session_for(self.coordinator.user_id, self._device_id)

    @property
    def _playback(self) -> IsterSession | None:
        session = self._session
        return session if session is not None and session.is_playback else None

    @property
    def _details(self) -> MediaDetails:
        session = self._session
        details = self.coordinator.details_for(session) if session else None
        return details or MediaDetails()

    @property
    def available(self) -> bool:
        """Gone only when the server no longer lists the device."""
        return super().available and self._device is not None

    @property
    def state(self) -> MediaPlayerState:
        session = self._session
        if session is not None:
            if not session.is_playback:
                # Reading a book or playing a game: busy, but nothing to pause.
                return MediaPlayerState.ON
            return MediaPlayerState.PLAYING if session.playing else MediaPlayerState.PAUSED
        device = self._device
        return MediaPlayerState.IDLE if device and device.online else MediaPlayerState.OFF

    @property
    def supported_features(self) -> MediaPlayerEntityFeature:
        session = self._playback
        if session is None or not session.controllable:
            return _ALWAYS
        # Only a player that reports its volume also listens to a volume command.
        if session.volume is not None:
            return _ALWAYS | _TRANSPORT | _VOLUME
        return _ALWAYS | _TRANSPORT

    @property
    def volume_level(self) -> float | None:
        session = self._playback
        if session is None or session.volume is None:
            return None
        return session.volume / 100

    @property
    def media_content_id(self) -> str | None:
        session = self._session
        return session.media_id if session else None

    @property
    def media_content_type(self) -> MediaType | str | None:
        session = self._session
        if session is None or session.media_type is None:
            return None
        return _CONTENT_TYPE.get(session.media_type, session.media_type.lower())

    @property
    def media_title(self) -> str | None:
        session = self._session
        return session.title if session else None

    @property
    def media_duration(self) -> float | None:
        session = self._playback
        if session is None or not session.duration_ms:
            return None
        return session.duration_ms / 1000

    @property
    def media_position(self) -> float | None:
        session = self._playback
        return session.position_ms / 1000 if session else None

    @property
    def media_position_updated_at(self) -> datetime | None:
        session = self._playback
        return session.updated_at if session else None

    @property
    def media_artist(self) -> str | None:
        return self._details.artist

    @property
    def media_album_name(self) -> str | None:
        return self._details.album

    @property
    def media_album_artist(self) -> str | None:
        return self._details.album_artist

    @property
    def media_track(self) -> int | None:
        return self._details.track

    @property
    def media_series_title(self) -> str | None:
        return self._details.series

    @property
    def media_season(self) -> str | None:
        season = self._details.season
        return str(season) if season is not None else None

    @property
    def media_episode(self) -> str | None:
        episode = self._details.episode
        return str(episode) if episode is not None else None

    @property
    def repeat(self) -> RepeatMode | None:
        session = self._playback
        if session is None or session.repeat_mode is None:
            return None
        return _REPEAT_FROM_SERVER.get(session.repeat_mode)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        session = self._session
        if session is None or session.is_playback:
            return None
        return {"activity": session.activity_kind.lower(), "progress": session.progress_label}

    # --- artwork ---------------------------------------------------------

    @property
    def media_image_hash(self) -> str | None:
        session = self._session
        if session is None or not session.artwork_image_id:
            return None
        return hashlib.sha256(session.artwork_image_id.encode()).hexdigest()[:16]

    async def async_get_media_image(self) -> tuple[bytes | None, str | None]:
        """The cover of what plays, fetched with this user's login."""
        session = self._session
        if session is None or not session.artwork_image_id:
            return None, None
        image_id = session.artwork_image_id
        if self._image is not None and self._image[0] == image_id:
            return self._image[1], self._image[2]
        content, content_type = await self.coordinator.client.async_fetch_image(
            image_id, width=ARTWORK_WIDTH
        )
        if content is not None:
            self._image = (image_id, content, content_type)
        return content, content_type

    def _thumbnail_url(
        self, content_type: str, content_id: str, image: dict[str, Any]
    ) -> str | None:
        image_id = str(image["id"])
        node = ((image.get("directory") or {}).get("servingNode") or {}).get("url")
        if node:
            self.coordinator.image_nodes[image_id] = node
        return self.get_browse_image_url(content_type, content_id, media_image_id=image_id)

    async def async_get_browse_image(
        self,
        media_content_type: str,
        media_content_id: str,
        media_image_id: str | None = None,
    ) -> tuple[bytes | None, str | None]:
        """A thumbnail of the browser, proxied because it needs the login."""
        if not media_image_id:
            return None, None
        return await self.coordinator.client.async_fetch_image(
            media_image_id,
            width=THUMBNAIL_WIDTH,
            # Only ever a node the server itself named while browsing.
            base_url=self.coordinator.image_nodes.get(media_image_id),
        )

    # --- transport -------------------------------------------------------

    async def _async_command(self, command: str, **arguments: Any) -> None:
        session = self._playback
        if session is None:
            raise HomeAssistantError(f"{self._label} is not playing anything")
        try:
            result = await self.coordinator.client.async_query(
                queries.SEND_PLAYBACK_COMMAND,
                {"playQueueId": session.play_queue_id, "command": command, **arguments},
            )
        except IsterError as err:
            raise HomeAssistantError(f"Sending {command} failed: {err}") from err
        if not result.get("sendPlaybackCommand"):
            raise HomeAssistantError("The player's session has ended")

    async def async_media_play(self) -> None:
        await self._async_command("PLAY")

    async def async_media_pause(self) -> None:
        await self._async_command("PAUSE")

    async def async_media_stop(self) -> None:
        await self._async_command("STOP")

    async def async_media_next_track(self) -> None:
        await self._async_command("NEXT")

    async def async_media_previous_track(self) -> None:
        await self._async_command("PREVIOUS")

    async def async_media_seek(self, position: float) -> None:
        await self._async_command("SEEK", positionInMilliseconds=int(position * 1000))

    async def async_set_repeat(self, repeat: RepeatMode) -> None:
        await self._async_command("SET_REPEAT", repeatMode=_REPEAT_TO_SERVER[repeat])

    async def async_set_volume_level(self, volume: float) -> None:
        """Set the device's output volume; it reports the result back itself."""
        session = self._playback
        if session is None:
            raise HomeAssistantError(f"{self._label} is not playing anything")
        try:
            result = await self.coordinator.client.async_query(
                queries.SET_VOLUME,
                {"playQueueId": session.play_queue_id, "volume": round(volume * 100)},
            )
        except IsterError as err:
            raise HomeAssistantError(f"Setting the volume failed: {err}") from err
        if not result.get("sendPlaybackCommand"):
            raise HomeAssistantError("The player's session has ended")

    async def async_transfer_playback(self, target: str) -> None:
        """Move what plays here to another player of the same account."""
        session = self._playback
        if session is None:
            raise ServiceValidationError(f"{self._label} is not playing anything")
        other = self.platform.entities.get(target)
        if not isinstance(other, IsterMediaPlayer) or other is self:
            raise ServiceValidationError(
                "The target must be another Ister player of the same account"
            )
        try:
            # Asked of the playing device, so it hands over its exact position.
            result = await self.coordinator.client.async_query(
                queries.SEND_DEVICE_COMMAND,
                {
                    "deviceId": self._device_id,
                    "command": "HANDOFF_QUEUE",
                    "playQueueId": session.play_queue_id,
                    "targetDeviceId": other._device_id,  # noqa: SLF001
                },
            )
        except IsterError as err:
            raise HomeAssistantError(f"Moving playback failed: {err}") from err
        if not result.get("sendDeviceCommand"):
            raise HomeAssistantError(
                f"{other._label} is offline; open the Ister app on it first"  # noqa: SLF001
            )

    # --- browse, search, play --------------------------------------------

    async def _async_enqueue(self, session: IsterSession, media_id: str, *, next_up: bool) -> None:
        """Add to the running queue; the server tells the player it changed."""
        try:
            target = self._browser.queue_target(media_id)
            if target.album_id is not None:
                if next_up:
                    raise ServiceValidationError(
                        "An album can only be added to the end of the queue"
                    )
                await self.coordinator.client.async_query(
                    queries.ADD_QUEUE_ALBUM,
                    {"playQueueId": session.play_queue_id, "albumId": target.album_id},
                )
                return
            await self.coordinator.client.async_query(
                queries.ADD_QUEUE_ITEM,
                {
                    "playQueueId": session.play_queue_id,
                    "mediaType": target.media_type,
                    "mediaId": target.media_id,
                    # Without an anchor the server appends at the end.
                    "afterPlayQueueItemId": session.play_queue_item_id if next_up else None,
                },
            )
        except BrowseError as err:
            raise ServiceValidationError(str(err)) from err
        except IsterError as err:
            raise HomeAssistantError(f"Cannot add {media_id} to the queue: {err}") from err

    async def async_browse_media(
        self,
        media_content_type: MediaType | str | None = None,
        media_content_id: str | None = None,
    ) -> BrowseMedia:
        try:
            return await self._browser.async_browse(media_content_id)
        except IsterError as err:
            raise BrowseError(str(err)) from err

    async def async_search_media(self, query: SearchMediaQuery) -> SearchMedia:
        try:
            result = await self._browser.async_search(
                query.search_query, query.media_filter_classes
            )
        except IsterError as err:
            raise BrowseError(str(err)) from err
        return SearchMedia(result=result)

    async def async_play_media(
        self, media_type: MediaType | str, media_id: str, **kwargs: Any
    ) -> None:
        """Start something picked in the media browser, or add it to the queue."""
        enqueue = kwargs.get(ATTR_MEDIA_ENQUEUE)
        session = self._playback
        # With nothing playing there is no queue to add to: start it instead.
        if session is not None and enqueue in (MediaPlayerEnqueue.ADD, MediaPlayerEnqueue.NEXT):
            await self._async_enqueue(session, media_id, next_up=enqueue == MediaPlayerEnqueue.NEXT)
            return
        try:
            target = await self._browser.async_resolve(media_id)
            result = await self.coordinator.client.async_query(
                queries.SEND_DEVICE_COMMAND,
                {
                    "deviceId": self._device_id,
                    "command": "PLAY_MEDIA",
                    "mediaType": target.media_type,
                    "mediaId": target.media_id,
                    "startId": target.start_id,
                },
            )
        except (BrowseError, IsterError) as err:
            raise HomeAssistantError(f"Cannot play {media_id}: {err}") from err
        if not result.get("sendDeviceCommand"):
            # The server only publishes to a device that is listening.
            raise HomeAssistantError(
                f"{self._label} is offline; open the Ister app on it first"
            )
