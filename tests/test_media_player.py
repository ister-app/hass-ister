"""The media player entities against the fake server."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from homeassistant.components.media_player import (
    ATTR_MEDIA_ALBUM_NAME,
    ATTR_MEDIA_ARTIST,
    ATTR_MEDIA_DURATION,
    ATTR_MEDIA_POSITION,
    ATTR_MEDIA_TITLE,
    ATTR_MEDIA_TRACK,
    DOMAIN as MP_DOMAIN,
    MediaPlayerEntityFeature,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import ATTR_ENTITY_ID, ATTR_SUPPORTED_FEATURES
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.ister.const import CONF_TOKEN, DOMAIN

from .conftest import USER_ID, FakeIster, session_json, wait_for
from .test_config_flow import entry_for

PHONE = "media_player.pixel"
TV = "media_player.woonkamer"


@pytest.fixture
async def entry(hass: HomeAssistant, fake: FakeIster):
    """A loaded config entry; unloaded again so no socket outlives the test."""
    config_entry = entry_for(fake)
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    await wait_for(lambda: fake.ws_connections == 1)
    yield config_entry
    if config_entry.state is ConfigEntryState.LOADED:
        await hass.config_entries.async_unload(config_entry.entry_id)


async def _push(hass: HomeAssistant, fake: FakeIster, sessions: list[dict[str, Any]], state: str) -> None:
    await fake.push_sessions(sessions)
    await wait_for(lambda: hass.states.get(PHONE).state == state)
    await hass.async_block_till_done()


async def _call(hass: HomeAssistant, service: str, entity_id: str = PHONE, **data: Any) -> None:
    await hass.services.async_call(
        MP_DOMAIN, service, {ATTR_ENTITY_ID: entity_id, **data}, blocking=True
    )


async def test_devices_become_entities(hass: HomeAssistant, fake: FakeIster, entry) -> None:
    assert hass.states.get(PHONE).state == "idle"
    # Not online: the server would drop a command, so it shows as off.
    assert hass.states.get(TV).state == "off"
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    tv = next(d for d in devices if (DOMAIN, f"{USER_ID}_dev-tv") in d.identifiers)
    assert tv.name == "Woonkamer" and tv.model == "Android TV"


async def test_playing_state_and_details(hass: HomeAssistant, fake: FakeIster, entry) -> None:
    await _push(hass, fake, [session_json()], "playing")
    await wait_for(lambda: hass.states.get(PHONE).attributes.get(ATTR_MEDIA_ARTIST))
    attributes = hass.states.get(PHONE).attributes
    assert attributes[ATTR_MEDIA_TITLE] == "Blue in Green"
    assert attributes[ATTR_MEDIA_ARTIST] == "Miles Davis"
    assert attributes[ATTR_MEDIA_ALBUM_NAME] == "Kind of Blue"
    assert attributes[ATTR_MEDIA_TRACK] == 3
    assert attributes[ATTR_MEDIA_DURATION] == 337
    assert attributes[ATTR_MEDIA_POSITION] == 42
    assert attributes["entity_picture"].startswith(f"/api/media_player_proxy/{PHONE}")
    assert attributes[ATTR_SUPPORTED_FEATURES] & MediaPlayerEntityFeature.SEEK
    # The other device is untouched by the phone's session.
    assert hass.states.get(TV).state == "off"

    await _push(hass, fake, [session_json(playState="PAUSED")], "paused")
    # One lookup per item, not one per heartbeat.
    assert len(fake.calls("trackById")) == 1

    await _push(hass, fake, [], "idle")
    assert not hass.states.get(PHONE).attributes[ATTR_SUPPORTED_FEATURES] & MediaPlayerEntityFeature.SEEK


async def test_sessions_of_others_are_ignored(hass: HomeAssistant, fake: FakeIster, entry) -> None:
    # A device id is only unique per user: the same id under another user is another device.
    await fake.push_sessions([session_json(userId="user-2")])
    await hass.async_block_till_done()
    assert hass.states.get(PHONE).state == "idle"


async def test_reading_is_on_without_transport(hass: HomeAssistant, fake: FakeIster, entry) -> None:
    reading = session_json(activityKind="READING", mediaType="BOOK", controllable=False,
                           progressLabel="Chapter 4", durationInMilliseconds=None)
    await _push(hass, fake, [reading], "on")
    attributes = hass.states.get(PHONE).attributes
    assert attributes["activity"] == "reading" and attributes["progress"] == "Chapter 4"
    assert not attributes[ATTR_SUPPORTED_FEATURES] & MediaPlayerEntityFeature.PAUSE


async def test_transport_commands(hass: HomeAssistant, fake: FakeIster, entry) -> None:
    await _push(hass, fake, [session_json()], "playing")
    await _call(hass, "media_pause")
    await _call(hass, "media_play")
    await _call(hass, "media_next_track")
    await _call(hass, "media_previous_track")
    await _call(hass, "media_seek", seek_position=90.5)
    await _call(hass, "repeat_set", repeat="all")
    await _call(hass, "media_stop")
    sent = fake.calls("sendPlaybackCommand")
    assert [c["command"] for c in sent] == [
        "PAUSE", "PLAY", "NEXT", "PREVIOUS", "SEEK", "SET_REPEAT", "STOP"]
    assert all(c["playQueueId"] == "pq-1" for c in sent)
    assert sent[4]["positionInMilliseconds"] == 90500
    assert sent[5]["repeatMode"] == "ALL"


async def test_command_for_an_ended_session(hass: HomeAssistant, fake: FakeIster, entry) -> None:
    await _push(hass, fake, [session_json()], "playing")
    fake.responses["sendPlaybackCommand"] = {"sendPlaybackCommand": False}
    with pytest.raises(HomeAssistantError):
        await _call(hass, "media_pause")


@pytest.mark.parametrize(
    ("media_id", "expected"),
    [
        ("movie/m1", {"mediaType": "MOVIE", "mediaId": "m1", "startId": None}),
        ("show/s1", {"mediaType": "EPISODE", "mediaId": "s1", "startId": None}),
        ("episode/s1/e7", {"mediaType": "EPISODE", "mediaId": "s1", "startId": "e7"}),
        ("season/s1/se2", {"mediaType": "EPISODE", "mediaId": "s1", "startId": "e-first"}),
        ("album/a1", {"mediaType": "TRACK", "mediaId": "a1", "startId": None}),
        ("track/a1/t9", {"mediaType": "TRACK", "mediaId": "a1", "startId": "t9"}),
        ("book/b1", {"mediaType": "CHAPTER", "mediaId": "b1", "startId": None}),
        ("chapter/b1/c2", {"mediaType": "CHAPTER", "mediaId": "b1", "startId": "c2"}),
        ("podcast/p1", {"mediaType": "PODCAST_EPISODE", "mediaId": "p1", "startId": None}),
        ("podcast_episode/p1/pe3",
         {"mediaType": "PODCAST_EPISODE", "mediaId": "p1", "startId": "pe3"}),
    ],
)
async def test_play_media(
    hass: HomeAssistant, fake: FakeIster, entry, media_id: str, expected: dict[str, Any]
) -> None:
    fake.responses["seasonById"] = {"seasonById": {
        "id": "se2", "number": 2, "show": {"id": "s1", "name": "Show"},
        "episodes": [{"id": "e-second", "number": 2, "metadata": [], "images": []},
                     {"id": "e-first", "number": 1, "metadata": [], "images": []}]}}
    await _call(hass, "play_media", media_content_type="ister", media_content_id=media_id)
    assert fake.calls("sendDeviceCommand") == [
        {"deviceId": "dev-phone", "command": "PLAY_MEDIA", **expected}]


async def test_play_media_on_an_offline_device(hass: HomeAssistant, fake: FakeIster, entry) -> None:
    fake.responses["sendDeviceCommand"] = {"sendDeviceCommand": False}
    with pytest.raises(HomeAssistantError, match="offline"):
        await _call(hass, "play_media", TV, media_content_type="ister", media_content_id="movie/m1")


async def test_play_media_with_a_foreign_id(hass: HomeAssistant, fake: FakeIster, entry) -> None:
    with pytest.raises(HomeAssistantError):
        await _call(hass, "play_media", media_content_type="music",
                    media_content_id="media-source://tts/x")
    assert not fake.calls("sendDeviceCommand")


def _image(image_id: str, **extra: Any) -> dict[str, Any]:
    return {"id": image_id, "type": "COVER", "selected": False,
            "directory": {"servingNode": {"url": None}}} | extra


async def _browse(hass: HomeAssistant, hass_ws_client: Any, content_id: str | None = None) -> dict[str, Any]:
    client = await hass_ws_client(hass)
    message = {"id": 1, "type": "media_player/browse_media", "entity_id": PHONE}
    if content_id:
        message |= {"media_content_type": content_id.split("/")[0], "media_content_id": content_id}
    await client.send_json(message)
    response = await client.receive_json()
    assert response["success"], response
    return response["result"]


async def test_browse_root_lists_playable_libraries(
    hass: HomeAssistant, fake: FakeIster, entry, hass_ws_client: Any
) -> None:
    fake.responses["libraries"] = {"libraries": [
        {"id": "l1", "name": "Films", "type": "MOVIE"},
        {"id": "l2", "name": "Muziek", "type": "MUSIC"},
        {"id": "l3", "name": "Foto's", "type": "PHOTO"},
        {"id": "l4", "name": "Games", "type": "GAME"},
    ]}
    root = await _browse(hass, hass_ws_client)
    assert [(c["title"], c["media_content_id"]) for c in root["children"]] == [
        ("Films", "library/MOVIE/l1"), ("Muziek", "library/MUSIC/l2")]


async def test_browse_movies_pages_through_the_library(
    hass: HomeAssistant, fake: FakeIster, entry, hass_ws_client: Any
) -> None:
    fake.responses["libraries"] = {"libraries": [{"id": "l1", "name": "Films", "type": "MOVIE"}]}
    pages = [
        [{"id": "m1", "name": "Alien", "releaseYear": 1979,
          "images": [_image("img-b"), _image("img-a"), _image("img-z", selected=True),
                     _image("img-0", type="BACKGROUND")]}],
        [{"id": "m2", "name": "Brazil", "releaseYear": 1985, "images": []}],
    ]
    fake.responses["movies("] = lambda v: {
        "movies": {"totalPages": 2, "content": pages[v["page"]]}}
    result = await _browse(hass, hass_ws_client, "library/MOVIE/l1")
    assert result["title"] == "Films"
    alien, brazil = result["children"]
    assert (alien["title"], alien["media_content_id"], alien["can_play"]) == (
        "Alien (1979)", "movie/m1", True)
    assert brazil["thumbnail"] is None
    # The admin's selected cover wins over the lowest id.
    assert "media_image_id=img-z" in alien["thumbnail"]
    assert [c["page"] for c in fake.calls("movies(")] == [0, 1]


async def test_browse_album_orders_tracks(
    hass: HomeAssistant, fake: FakeIster, entry, hass_ws_client: Any
) -> None:
    fake.responses["albumById"] = {"albumById": {
        "id": "a1", "name": "Kind of Blue", "artist": {"id": "p1", "name": "Miles Davis"},
        "images": [_image("img-1")],
        "tracks": [
            {"id": "t2", "number": 1, "discNumber": 2, "artist": None, "metadata": []},
            {"id": "t1", "number": 2, "discNumber": 1, "artist": None,
             "metadata": [{"id": "x", "language": None, "title": "Freddie Freeloader"}]},
            {"id": "t0", "number": 1, "discNumber": 1, "artist": None,
             "metadata": [{"id": "y", "language": None, "title": "So What"}]},
        ]}}
    album = await _browse(hass, hass_ws_client, "album/a1")
    assert album["title"] == "Kind of Blue — Miles Davis" and album["can_play"]
    assert [(c["title"], c["media_content_id"]) for c in album["children"]] == [
        ("1. So What", "track/a1/t0"),
        ("2. Freddie Freeloader", "track/a1/t1"),
        ("1. Track 1", "track/a1/t2"),
    ]


async def test_browse_thumbnail_is_proxied_with_the_login(
    hass: HomeAssistant, fake: FakeIster, entry, hass_ws_client: Any, hass_client_no_auth: Any
) -> None:
    fake.responses["albumById"] = {"albumById": {
        "id": "a1", "name": "Kind of Blue", "artist": None, "tracks": [],
        "images": [_image("img-1", directory={"servingNode": {"url": f"{fake.base}/api"}})]}}
    album = await _browse(hass, hass_ws_client, "album/a1")
    client = await hass_client_no_auth()
    response = await client.get(album["thumbnail"])
    assert response.status == 200 and await response.read() == b"\x89PNG"
    assert fake.calls("GET-IMAGE") == [{"id": "img-1", "width": "320"}]


async def test_now_playing_artwork_is_proxied(
    hass: HomeAssistant, fake: FakeIster, entry, hass_client_no_auth: Any
) -> None:
    await _push(hass, fake, [session_json()], "playing")
    client = await hass_client_no_auth()
    picture = hass.states.get(PHONE).attributes["entity_picture"]
    for _ in range(2):
        response = await client.get(picture)
        assert response.status == 200 and await response.read() == b"\x89PNG"
    # Cached per image: the second request did not reach the server.
    assert fake.calls("GET-IMAGE") == [{"id": "img-1", "width": "640"}]


async def test_search(hass: HomeAssistant, fake: FakeIster, entry, hass_ws_client: Any) -> None:
    fake.responses["search("] = {"search": [
        {"__typename": "Movie", "id": "m1", "name": "Alien", "releaseYear": 1979, "images": []},
        {"__typename": "Episode", "id": "e7", "number": 7, "show": {"id": "s1", "name": "Seinfeld"},
         "season": {"id": "se4", "number": 4}, "images": [],
         "metadata": [{"id": "x", "language": None, "title": "The Bubble Boy"}]},
        {"__typename": "Track", "id": "t1", "number": 1, "artist": {"id": "p1", "name": "Miles Davis"},
         "album": {"id": "a1", "name": "Kind of Blue", "images": []},
         "metadata": [{"id": "y", "language": None, "title": "So What"}]},
        {"__typename": "Game", "id": "g1"},
    ]}
    client = await hass_ws_client(hass)
    await client.send_json({"id": 1, "type": "media_player/search_media", "entity_id": PHONE,
                            "search_query": "a"})
    response = await client.receive_json()
    assert response["success"], response
    assert [(r["title"], r["media_content_id"]) for r in response["result"]["result"]] == [
        ("Alien (1979)", "movie/m1"),
        ("Seinfeld S04E07 · The Bubble Boy", "episode/s1/e7"),
        ("So What — Miles Davis", "track/a1/t1"),
    ]
    assert fake.calls("search(")[0]["term"] == "a"


async def test_device_registered_later_gets_an_entity(
    hass: HomeAssistant, fake: FakeIster, entry
) -> None:
    fake.devices.append({"deviceId": "dev-laptop", "name": "Laptop", "platform": "LINUX",
                         "online": True, "lastSeenAt": "2026-12-13T10:00:00Z"})
    fake.devices[1]["online"] = True
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=31))
    await wait_for(lambda: hass.states.get("media_player.laptop"))
    assert hass.states.get("media_player.laptop").state == "idle"
    assert hass.states.get(TV).state == "idle"


async def test_refreshed_token_is_persisted(hass: HomeAssistant, fake: FakeIster) -> None:
    config_entry = entry_for(fake, expires_at=0)
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.data[CONF_TOKEN]["refresh_token"] == "refresh-r1"
    await hass.config_entries.async_unload(config_entry.entry_id)


async def test_revoked_login_starts_reauth(hass: HomeAssistant, fake: FakeIster) -> None:
    fake.refresh_fails = True
    config_entry = entry_for(fake, expires_at=0)
    config_entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    assert [f["context"]["source"] for f in hass.config_entries.flow.async_progress()] == ["reauth"]


async def test_pushes_do_not_postpone_the_device_poll(
    hass: HomeAssistant, fake: FakeIster, entry
) -> None:
    coordinator = entry.runtime_data.coordinator
    scheduled = coordinator._unsub_refresh
    assert scheduled is not None
    await _push(hass, fake, [session_json()], "playing")
    await _push(hass, fake, [session_json(playState="PAUSED")], "paused")
    assert coordinator._unsub_refresh is scheduled


async def test_volume(hass: HomeAssistant, fake: FakeIster, entry) -> None:
    assert "volume" in fake.subscriptions[0]
    await _push(hass, fake, [session_json(volume=60)], "playing")
    state = hass.states.get(PHONE)
    assert state.attributes["volume_level"] == 0.6
    assert state.attributes[ATTR_SUPPORTED_FEATURES] & MediaPlayerEntityFeature.VOLUME_SET

    await _call(hass, "volume_set", volume_level=0.35)
    await _call(hass, "volume_up")
    assert fake.calls("SET_VOLUME") == [
        {"playQueueId": "pq-1", "volume": 35},
        {"playQueueId": "pq-1", "volume": 70},
    ]


async def test_player_that_does_not_report_a_volume(
    hass: HomeAssistant, fake: FakeIster, entry
) -> None:
    # An older player on a new server: it would not act on the command either.
    await _push(hass, fake, [session_json(volume=None)], "playing")
    state = hass.states.get(PHONE)
    assert "volume_level" not in state.attributes
    assert not state.attributes[ATTR_SUPPORTED_FEATURES] & MediaPlayerEntityFeature.VOLUME_SET
    assert state.attributes[ATTR_SUPPORTED_FEATURES] & MediaPlayerEntityFeature.PAUSE


async def test_server_without_volume_still_works(hass: HomeAssistant, fake: FakeIster) -> None:
    fake.volume_field = False
    config_entry = entry_for(fake)
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await wait_for(lambda: fake.subscriptions)
    # Selecting an unknown field would fail the whole subscription.
    assert "volume" not in fake.subscriptions[0]
    await _push(hass, fake, [session_json(volume=None)], "playing")
    await hass.config_entries.async_unload(config_entry.entry_id)


@pytest.mark.parametrize(
    ("media_id", "enqueue", "document", "expected"),
    [
        ("track/a1/t9", "add", "addPlayQueueItem",
         {"playQueueId": "pq-1", "mediaType": "TRACK", "mediaId": "t9",
          "afterPlayQueueItemId": None}),
        ("track/a1/t9", "next", "addPlayQueueItem",
         {"playQueueId": "pq-1", "mediaType": "TRACK", "mediaId": "t9",
          "afterPlayQueueItemId": "item-1"}),
        ("episode/s1/e7", "next", "addPlayQueueItem",
         {"playQueueId": "pq-1", "mediaType": "EPISODE", "mediaId": "e7",
          "afterPlayQueueItemId": "item-1"}),
        ("movie/m1", "add", "addPlayQueueItem",
         {"playQueueId": "pq-1", "mediaType": "MOVIE", "mediaId": "m1",
          "afterPlayQueueItemId": None}),
        ("album/a1", "add", "addPlayQueueAlbum", {"playQueueId": "pq-1", "albumId": "a1"}),
    ],
)
async def test_enqueue(
    hass: HomeAssistant, fake: FakeIster, entry,
    media_id: str, enqueue: str, document: str, expected: dict[str, Any],
) -> None:
    await _push(hass, fake, [session_json()], "playing")
    await _call(hass, "play_media", media_content_type="ister", media_content_id=media_id,
                enqueue=enqueue)
    assert fake.calls(document) == [expected]
    # The running queue is extended, not replaced.
    assert not fake.calls("sendDeviceCommand")


@pytest.mark.parametrize(("media_id", "enqueue"), [("show/s1", "add"), ("album/a1", "next")])
async def test_enqueue_what_a_queue_cannot_take(
    hass: HomeAssistant, fake: FakeIster, entry, media_id: str, enqueue: str
) -> None:
    await _push(hass, fake, [session_json()], "playing")
    with pytest.raises(HomeAssistantError):
        await _call(hass, "play_media", media_content_type="ister", media_content_id=media_id,
                    enqueue=enqueue)
    assert not fake.calls("addPlayQueue") and not fake.calls("sendDeviceCommand")


async def test_enqueue_on_an_idle_player_starts_playback(
    hass: HomeAssistant, fake: FakeIster, entry
) -> None:
    await _call(hass, "play_media", media_content_type="ister", media_content_id="track/a1/t9",
                enqueue="add")
    assert not fake.calls("addPlayQueue")
    assert fake.calls("sendDeviceCommand")[0]["command"] == "PLAY_MEDIA"


async def _transfer(hass: HomeAssistant, source: str, target: str) -> None:
    await hass.services.async_call(
        DOMAIN, "transfer_playback", {ATTR_ENTITY_ID: source, "target": target}, blocking=True
    )


async def test_transfer_playback(hass: HomeAssistant, fake: FakeIster, entry) -> None:
    await _push(hass, fake, [session_json()], "playing")
    await _transfer(hass, PHONE, TV)
    # Sent to the playing device, which pushes its exact position to the target.
    assert fake.calls("sendDeviceCommand") == [{
        "deviceId": "dev-phone", "command": "HANDOFF_QUEUE", "playQueueId": "pq-1",
        "targetDeviceId": "dev-tv"}]


async def test_transfer_to_an_offline_player(hass: HomeAssistant, fake: FakeIster, entry) -> None:
    await _push(hass, fake, [session_json()], "playing")
    fake.responses["sendDeviceCommand"] = {"sendDeviceCommand": False}
    with pytest.raises(HomeAssistantError, match="Woonkamer is offline"):
        await _transfer(hass, PHONE, TV)


async def test_transfer_needs_something_playing_and_another_player(
    hass: HomeAssistant, fake: FakeIster, entry
) -> None:
    with pytest.raises(HomeAssistantError, match="not playing"):
        await _transfer(hass, PHONE, TV)
    await _push(hass, fake, [session_json()], "playing")
    with pytest.raises(HomeAssistantError, match="another Ister player"):
        await _transfer(hass, PHONE, PHONE)
    with pytest.raises(HomeAssistantError, match="another Ister player"):
        await _transfer(hass, PHONE, "media_player.something_else")
    assert not fake.calls("sendDeviceCommand")
