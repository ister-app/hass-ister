"""When a player was last connected to the server."""

from __future__ import annotations

from datetime import datetime

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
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
    """Add a last-seen sensor per device."""
    async_add_per_device(
        entry, async_add_entities, lambda coordinator, device: [IsterLastSeen(coordinator, device)]
    )


class IsterLastSeen(CoordinatorEntity[IsterCoordinator], SensorEntity):
    """The server's record of the device's last sign of life."""

    _attr_has_entity_name = True
    _attr_translation_key = "last_seen"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: IsterCoordinator, device: IsterDevice) -> None:
        super().__init__(coordinator)
        self._device_id = device.device_id
        self._attr_unique_id = f"{device_identifier(coordinator, device.device_id)}_last_seen"
        self._attr_device_info = device_info_for(coordinator, device)

    @property
    def available(self) -> bool:
        return super().available and self._device_id in self.coordinator.data.devices

    @property
    def native_value(self) -> datetime | None:
        device = self.coordinator.data.devices.get(self._device_id)
        return device.last_seen if device else None
