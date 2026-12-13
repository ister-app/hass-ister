"""What every entity of an Ister player shares."""

from __future__ import annotations

from collections.abc import Callable, Iterable

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import CONF_SERVER_URL, DOMAIN
from .coordinator import IsterConfigEntry, IsterCoordinator
from .models import IsterDevice

_PLATFORM_MODEL = {
    "ANDROID": "Android",
    "ANDROID_TV": "Android TV",
    "IOS": "iOS",
    "LINUX": "Linux",
    "MACOS": "macOS",
    "WINDOWS": "Windows",
    "WEB": "Web",
}


def device_identifier(coordinator: IsterCoordinator, device_id: str) -> str:
    """A device id is only unique per user, hence the user in the identifier."""
    return f"{coordinator.user_id}_{device_id}"


def device_info_for(coordinator: IsterCoordinator, device: IsterDevice) -> DeviceInfo:
    """The Home Assistant device all entities of one player hang under."""
    return DeviceInfo(
        identifiers={(DOMAIN, device_identifier(coordinator, device.device_id))},
        name=device.name,
        manufacturer="Ister",
        model=_PLATFORM_MODEL.get(device.platform, "Player"),
        configuration_url=coordinator.config_entry.data[CONF_SERVER_URL],
    )


@callback
def async_add_per_device(
    entry: IsterConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
    factory: Callable[[IsterCoordinator, IsterDevice], Iterable[Entity]],
) -> None:
    """Add entities for every device, and for every device registered later."""
    coordinator = entry.runtime_data.coordinator
    known: set[str] = set()

    @callback
    def _add_new() -> None:
        new = [d for d in coordinator.data.devices.values() if d.device_id not in known]
        if new:
            known.update(d.device_id for d in new)
            async_add_entities(entity for d in new for entity in factory(coordinator, d))

    _add_new()
    entry.async_on_unload(coordinator.async_add_listener(_add_new))
