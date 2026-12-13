"""The per-device connectivity and last-seen entities."""

from __future__ import annotations

from datetime import timedelta

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from .conftest import FakeIster, wait_for
from .test_media_player import entry  # noqa: F401  (fixture)


async def test_connected_follows_the_server(hass: HomeAssistant, fake: FakeIster, entry) -> None:
    assert hass.states.get("binary_sensor.pixel_connected").state == "on"
    assert hass.states.get("binary_sensor.woonkamer_connected").state == "off"

    fake.devices[0]["online"] = False
    fake.devices[1]["online"] = True
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=31))
    await wait_for(lambda: hass.states.get("binary_sensor.pixel_connected").state == "off")

    assert hass.states.get("binary_sensor.woonkamer_connected").state == "on"


async def test_last_seen_is_a_timestamp(hass: HomeAssistant, fake: FakeIster, entry) -> None:
    state = hass.states.get("sensor.woonkamer_last_seen")
    assert dt_util.parse_datetime(state.state) == dt_util.parse_datetime("2026-12-13T09:00:00+00:00")
    assert state.attributes["device_class"] == "timestamp"


async def test_sensors_share_the_players_device(hass: HomeAssistant, fake: FakeIster, entry) -> None:
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert len(devices) == 2
    registry = er.async_get(hass)
    for device in devices:
        domains = sorted(e.domain for e in er.async_entries_for_device(registry, device.id))
        assert domains == ["binary_sensor", "media_player", "sensor"]


async def test_a_device_registered_later_gets_its_sensors(hass: HomeAssistant, fake: FakeIster, entry) -> None:
    fake.devices.append({"deviceId": "dev-deck", "name": "Deck", "platform": "LINUX",
                         "online": True, "lastSeenAt": "2026-12-13T11:00:00Z"})
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=31))
    await wait_for(lambda: hass.states.get("binary_sensor.deck_connected"))

    assert hass.states.get("binary_sensor.deck_connected").state == "on"
    assert hass.states.get("sensor.deck_last_seen") is not None
    assert hass.states.get("media_player.deck") is not None
