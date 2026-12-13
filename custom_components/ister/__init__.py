"""Ister: the players of an Ister media server as media players."""

from __future__ import annotations

from typing import Any

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from . import queries
from .api import IsterClient
from .auth import TokenManager
from .const import CONF_OIDC_URL, CONF_SERVER_URL, CONF_TOKEN, CONF_USER_ID, DOMAIN
from .coordinator import IsterConfigEntry, IsterCoordinator, IsterRuntime
from .errors import IsterAuthError, IsterError

PLATFORMS = [Platform.BINARY_SENSOR, Platform.MEDIA_PLAYER, Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: IsterConfigEntry) -> bool:
    """Set up one account on one server."""
    session = async_get_clientsession(hass)

    @callback
    def _store_token(token: dict[str, Any]) -> None:
        # Every refresh may hand out a new refresh token; the old one can be
        # revoked by then, so the newest must survive a restart.
        hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_TOKEN: token})

    tokens = TokenManager(session, entry.data[CONF_OIDC_URL], entry.data[CONF_TOKEN], _store_token)
    client = IsterClient(session, entry.data[CONF_SERVER_URL], tokens.async_get_access_token)

    try:
        me = (await client.async_query(queries.ME))["me"]
    except IsterAuthError as err:
        raise ConfigEntryAuthFailed(str(err)) from err
    except (IsterError, KeyError) as err:
        raise ConfigEntryNotReady(str(err)) from err
    if str(me["id"]) != entry.data[CONF_USER_ID]:
        raise ConfigEntryAuthFailed("The stored login belongs to another user")

    coordinator = IsterCoordinator(hass, entry, client, entry.data[CONF_USER_ID])
    await coordinator.async_detect_features()
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = IsterRuntime(client=client, tokens=tokens, coordinator=coordinator)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    coordinator.start_subscription()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: IsterConfigEntry) -> bool:
    """Unload a config entry."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.coordinator.async_shutdown()
    return unloaded


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: IsterConfigEntry, device: dr.DeviceEntry
) -> bool:
    """Allow removing a player the server no longer lists."""
    known = entry.runtime_data.coordinator.data.devices
    prefix = f"{entry.data[CONF_USER_ID]}_"
    return not any(
        domain == DOMAIN and identifier.removeprefix(prefix) in known
        for domain, identifier in device.identifiers
    )
