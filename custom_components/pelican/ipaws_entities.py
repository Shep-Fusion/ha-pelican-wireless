"""Entities for public emergency alerts (FEMA IPAWS), on their own device."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.components.sensor import SensorEntity
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .ipaws_coordinator import IpawsCoordinator

MAX_LISTED = 10  # alerts listed in attributes


def ipaws_device(entry_id: str) -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, f"{entry_id}_ipaws")},
        name="Public alerts (FEMA IPAWS)",
        manufacturer="FEMA",
        model="IPAWS All-Hazards Information Feed",
        entry_type=DeviceEntryType.SERVICE,
        configuration_url="https://www.fema.gov/emergency-managers/practitioners/integrated-public-alert-warning-system",
    )


class _IpawsEntity(CoordinatorEntity[IpawsCoordinator]):
    _attr_has_entity_name = True

    def __init__(self, coordinator: IpawsCoordinator, entry_id: str, key: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"pelican_{entry_id}_ipaws_{key}"
        self._attr_device_info = ipaws_device(entry_id)

    @property
    def _alerts(self) -> list[dict[str, Any]]:
        return self.coordinator.data or []


class PublicAlertsSensor(_IpawsEntity, SensorEntity):
    """How many public alerts are active for the area; the alerts themselves as attributes."""

    _attr_name = "Active alerts"
    _attr_icon = "mdi:alert-octagon-outline"

    def __init__(self, coordinator: IpawsCoordinator, entry_id: str) -> None:
        super().__init__(coordinator, entry_id, "active")

    @property
    def native_value(self) -> int:
        return len(self._alerts)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        latest = self._alerts[0] if self._alerts else {}
        return {
            "latest_headline": latest.get("headline") or latest.get("event"),
            "alerts": self._alerts[:MAX_LISTED],
            "counties": self.coordinator.codes,
            "test_feed": self.coordinator.test_feed,
        }


class BuildingAlertBinarySensor(_IpawsEntity, BinarySensorEntity):
    """On while an active alert's area covers Home Assistant's home location."""

    _attr_name = "Alert at this building"
    _attr_device_class = BinarySensorDeviceClass.SAFETY

    def __init__(self, coordinator: IpawsCoordinator, entry_id: str) -> None:
        super().__init__(coordinator, entry_id, "at_building")

    @property
    def _here(self) -> list[dict[str, Any]]:
        return [a for a in self._alerts if a["at_building"]]

    @property
    def is_on(self) -> bool:
        return bool(self._here)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        here = self._here
        first = here[0] if here else {}
        return {
            "event": first.get("event"),
            "headline": first.get("headline"),
            "instruction": first.get("instruction"),
            "sender_name": first.get("sender_name"),
            "expires": first.get("expires"),
            "alerts": here[:MAX_LISTED],
        }
