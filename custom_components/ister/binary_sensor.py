"""Whether a player is connected to the server right now."""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import IsterConfigEntry, IsterCoordinator
from .entity import async_add_per_device, device_identifier, device_info_for
from .models import IsterDevice

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: IsterConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a connectivity sensor per device."""
    async_add_per_device(
        entry, async_add_entities, lambda coordinator, device: [IsterConnected(coordinator, device)]
    )


class IsterConnected(CoordinatorEntity[IsterCoordinator], BinarySensorEntity):
    """On while the Ister app on the device is open and listening to the server.

    This is what decides whether a command arrives: the server delivers
    "play this" only to a device that is connected, and drops it otherwise.
    """

    _attr_has_entity_name = True
    _attr_translation_key = "connected"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: IsterCoordinator, device: IsterDevice) -> None:
        super().__init__(coordinator)
        self._device_id = device.device_id
        self._attr_unique_id = f"{device_identifier(coordinator, device.device_id)}_connected"
        self._attr_device_info = device_info_for(coordinator, device)

    @property
    def available(self) -> bool:
        return super().available and self._device_id in self.coordinator.data.devices

    @property
    def is_on(self) -> bool | None:
        device = self.coordinator.data.devices.get(self._device_id)
        return device.online if device else None
