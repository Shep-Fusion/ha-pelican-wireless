"""Status and system-information sensors for Pelican thermostats."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONCENTRATION_PARTS_PER_MILLION, EntityCategory, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import PelicanCoordinator
from .entity import PelicanEntity

# Attributes already shown by the climate, lock and status entities.
_SHOWN_ELSEWHERE = {
    "name", "serialNo", "temperature", "humidity", "heatSetting", "coolSetting", "system", "fan",
    "runStatus", "setBy", "status", "frontKeypad", "statusDisplay", "co2Level",
}


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator: PelicanCoordinator = entry.runtime_data
    entities: list[SensorEntity] = []
    for serial, d in coordinator.data.items():
        entities += [
            PelicanTextSensor(coordinator, serial, "runStatus", "Run status", "mdi:hvac"),
            PelicanTextSensor(coordinator, serial, "setBy", "Set by", "mdi:account-arrow-right"),
            PelicanTextSensor(coordinator, serial, "status", "Occupancy", "mdi:account-group"),
            PelicanSystemSensor(coordinator, serial),
        ]
        if str(d.get("co2Level", "")).strip() not in ("", "0"):
            entities.append(PelicanCo2Sensor(coordinator, serial))
        for remote in _remotes(d):
            entities.append(PelicanRemoteSensor(coordinator, serial, remote["name"], remote["type"]))
    async_add_entities(entities)


def _remotes(d: dict[str, Any]) -> list[dict[str, str]]:
    """Remote sensors/devices from the 'slaves' attribute: one dict, or a list of them."""
    slaves = d.get("slaves")
    if isinstance(slaves, dict):
        slaves = [slaves]
    if not isinstance(slaves, list):
        return []
    return [s for s in slaves if isinstance(s, dict) and s.get("name") and s.get("type")]


class PelicanTextSensor(PelicanEntity, SensorEntity):
    """A Pelican attribute shown as text, e.g. runStatus."""

    def __init__(self, coordinator: PelicanCoordinator, serial: str, attr: str, name: str, icon: str) -> None:
        super().__init__(coordinator, serial, attr.lower())
        self._source = attr
        self._attr_name = name
        self._attr_icon = icon

    @property
    def native_value(self) -> str | None:
        value = self._d.get(self._source)
        return value if isinstance(value, str) and value else None


class PelicanCo2Sensor(PelicanEntity, SensorEntity):
    _attr_name = "CO2"
    _attr_device_class = SensorDeviceClass.CO2
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = CONCENTRATION_PARTS_PER_MILLION

    def __init__(self, coordinator: PelicanCoordinator, serial: str) -> None:
        super().__init__(coordinator, serial, "co2")

    @property
    def native_value(self) -> float | None:
        try:
            return float(self._d.get("co2Level"))
        except (TypeError, ValueError):
            return None


class PelicanSystemSensor(PelicanEntity, SensorEntity):
    """Equipment and configuration: state is the system type, the rest are attributes."""

    _attr_name = "System"
    _attr_icon = "mdi:information-outline"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: PelicanCoordinator, serial: str) -> None:
        super().__init__(coordinator, serial, "system_info")

    @property
    def native_value(self) -> str | None:
        return self._d.get("systemType") or self._d.get("modelNo") or None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        attrs = {k: v for k, v in self._d.items() if k not in _SHOWN_ELSEWHERE and v not in ("", None)}
        attrs["serial_number"] = self._serial
        return attrs


class PelicanRemoteSensor(PelicanEntity, SensorEntity):
    """A remote sensor or device reported in 'slaves', e.g. Supply Temperature or Damper Offset."""

    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: PelicanCoordinator, serial: str, remote: str, kind: str) -> None:
        super().__init__(coordinator, serial, f"remote_{remote}_{kind}".lower().replace(" ", "_"))
        self._remote = remote
        self._kind = kind
        self._attr_name = kind
        if "temperature" in kind.lower():
            self._attr_device_class = SensorDeviceClass.TEMPERATURE
            self._attr_native_unit_of_measurement = UnitOfTemperature.FAHRENHEIT
        elif "damper" in kind.lower():
            self._attr_icon = "mdi:valve"

    @property
    def native_value(self) -> float | None:
        for remote in _remotes(self._d):
            if remote["name"] == self._remote and remote["type"] == self._kind:
                try:
                    return float(remote.get("value", ""))
                except ValueError:
                    return None
        return None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"remote_name": self._remote}
