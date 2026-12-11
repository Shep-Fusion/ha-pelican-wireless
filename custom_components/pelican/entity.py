"""Shared base for Pelican entities."""

from __future__ import annotations

from typing import Any

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import PelicanCoordinator


class PelicanEntity(CoordinatorEntity[PelicanCoordinator]):
    """One entity of one thermostat."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: PelicanCoordinator, serial: str, key: str | None = None) -> None:
        super().__init__(coordinator)
        self._serial = serial
        self._attr_unique_id = f"pelican_{serial}" + (f"_{key}" if key else "")
        d = self._d
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, serial)},
            name=d.get("name") or serial,
            manufacturer="Pelican Wireless",
            model=d.get("modelNo") or None,
            sw_version=d.get("version") or None,
            serial_number=serial,
        )

    @property
    def _d(self) -> dict[str, Any]:
        return self.coordinator.data.get(self._serial, {})

    @property
    def available(self) -> bool:
        return (
            super().available
            and self._serial in self.coordinator.data
            and self._d.get("statusDisplay") != "Unreachable"
        )
