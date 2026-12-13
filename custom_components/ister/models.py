"""Plain data the coordinator hands to the entities."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from homeassistant.util import dt as dt_util


def _parse_time(value: str | None) -> datetime | None:
    parsed = dt_util.parse_datetime(value or "")
    if parsed is not None and parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt_util.UTC)
    return parsed


@dataclass(frozen=True, slots=True)
class IsterDevice:
    """One of the user's registered players."""

    device_id: str
    name: str
    platform: str
    online: bool
    # The server bumps this at most once a minute while the device is connected.
    last_seen: datetime | None = None

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> IsterDevice:
        return cls(
            device_id=str(data["deviceId"]),
            name=data.get("name") or "Ister player",
            platform=data.get("platform") or "OTHER",
            online=bool(data.get("online")),
            last_seen=_parse_time(data.get("lastSeenAt")),
        )


@dataclass(frozen=True, slots=True)
class IsterSession:
    """A now-playing entry: a play queue being played, or a reading/game activity."""

    play_queue_id: str
    play_queue_item_id: str | None
    user_id: str
    device_id: str | None
    media_type: str | None
    media_id: str | None
    title: str | None
    duration_ms: int | None
    position_ms: int
    playing: bool
    updated_at: datetime
    controllable: bool
    artwork_image_id: str | None
    repeat_mode: str | None
    activity_kind: str
    progress_label: str | None
    # 0-100; None when the player (or the server) does not report one.
    volume: int | None = None

    @property
    def is_playback(self) -> bool:
        """False for reading and gaming, which have no transport to control."""
        return self.activity_kind == "PLAYBACK"

    @property
    def media_key(self) -> tuple[str, str] | None:
        """Identity of what plays, for the details cache."""
        if self.media_type and self.media_id:
            return (self.media_type, self.media_id)
        return None

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> IsterSession:
        updated = dt_util.parse_datetime(data.get("updatedAt") or "") or dt_util.utcnow()
        if updated.tzinfo is None:
            updated = updated.replace(tzinfo=dt_util.UTC)
        # A server clock that runs ahead must not make the position run backwards.
        updated = min(updated, dt_util.utcnow())
        return cls(
            play_queue_id=str(data["playQueueId"]),
            play_queue_item_id=data.get("playQueueItemId"),
            user_id=str(data.get("userId")),
            device_id=data.get("deviceId"),
            media_type=data.get("mediaType"),
            media_id=data.get("mediaId"),
            title=data.get("title"),
            duration_ms=data.get("durationInMilliseconds"),
            position_ms=int(data.get("progressInMilliseconds") or 0),
            playing=data.get("playState") == "PLAYING",
            updated_at=updated,
            controllable=bool(data.get("controllable")),
            artwork_image_id=data.get("artworkImageId"),
            repeat_mode=data.get("repeatMode"),
            activity_kind=data.get("activityKind") or "PLAYBACK",
            progress_label=data.get("progressLabel"),
            volume=data.get("volume"),
        )


@dataclass(frozen=True, slots=True)
class MediaDetails:
    """What the session itself does not carry: artist, album, show, numbering."""

    artist: str | None = None
    album: str | None = None
    album_artist: str | None = None
    track: int | None = None
    series: str | None = None
    season: int | None = None
    episode: int | None = None


@dataclass(frozen=True, slots=True)
class IsterData:
    """Coordinator state."""

    devices: dict[str, IsterDevice] = field(default_factory=dict)
    sessions: tuple[IsterSession, ...] = ()

    def session_for(self, user_id: str, device_id: str) -> IsterSession | None:
        """The user's session on a device; playback wins over an activity."""
        own = [
            s for s in self.sessions if s.device_id == device_id and s.user_id == user_id
        ]
        own.sort(key=lambda s: (not s.is_playback, not s.playing))
        return own[0] if own else None
