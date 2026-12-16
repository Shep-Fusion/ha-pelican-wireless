"""Damper open/closed indicator for Pelican zones, and the optional public-alert indicator."""

from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import PelicanCoordinator
from .entity import PelicanEntity, remote_value, remotes
from .ipaws_entities import BuildingAlertBinarySensor
from .web_entities import web_binary_sensors


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator: PelicanCoordinator = entry.runtime_data
    entities: list[BinarySensorEntity] = [
        PelicanDamperOpen(coordinator, serial)
        for serial, d in coordinator.data.items()
        if any("damper" in r["type"].lower() for r in remotes(d))
    ]
    if coordinator.web is not None:
        entities += web_binary_sensors(coordinator.web, list(coordinator.controller_device_ids))
    if coordinator.ipaws is not None:
        entities.append(BuildingAlertBinarySensor(coordinator.ipaws, entry.entry_id))
    async_add_entities(entities)


class PelicanDamperOpen(PelicanEntity, BinarySensorEntity):
    """On (open) while the zone's damper offset is above 0, off (closed) at 0."""

    _attr_name = "Damper"
    _attr_device_class = BinarySensorDeviceClass.OPENING

    def __init__(self, coordinator: PelicanCoordinator, serial: str) -> None:
        super().__init__(coordinator, serial, "damper_open")

    @property
    def is_on(self) -> bool | None:
        offset = remote_value(self._d, "Damper")
        return None if offset is None else offset > 0

    @property
    def extra_state_attributes(self) -> dict[str, float | None]:
        return {"offset": remote_value(self._d, "Damper")}
