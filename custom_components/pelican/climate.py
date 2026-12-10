"""Climate entities for Pelican thermostats."""

from __future__ import annotations

from typing import Any

from homeassistant.components.climate import (
    ATTR_TARGET_TEMP_HIGH,
    ATTR_TARGET_TEMP_LOW,
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import PelicanCoordinator
from .const import DOMAIN

MODE_TO_HA = {"Off": HVACMode.OFF, "Heat": HVACMode.HEAT, "Cool": HVACMode.COOL, "Auto": HVACMode.HEAT_COOL}
HA_TO_MODE = {v: k for k, v in MODE_TO_HA.items()}


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator: PelicanCoordinator = entry.runtime_data
    async_add_entities(PelicanThermostat(coordinator, serial) for serial in coordinator.data)


def _num(value: str | None) -> float | None:
    try:
        return float(value) if value not in (None, "") else None
    except ValueError:
        return None


class PelicanThermostat(CoordinatorEntity[PelicanCoordinator], ClimateEntity):
    _attr_has_entity_name = True
    _attr_name = None
    _attr_native_temperature_unit = UnitOfTemperature.FAHRENHEIT
    _attr_target_temperature_step = 1
    _attr_hvac_modes = [HVACMode.OFF, HVACMode.HEAT, HVACMode.COOL, HVACMode.HEAT_COOL]
    _attr_fan_modes = ["auto", "on"]
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
        | ClimateEntityFeature.FAN_MODE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )

    def __init__(self, coordinator: PelicanCoordinator, serial: str) -> None:
        super().__init__(coordinator)
        self._serial = serial
        self._attr_unique_id = f"pelican_{serial}"
        name = self._d.get("name") or serial
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, serial)},
            name=name,
            manufacturer="Pelican Wireless",
            serial_number=serial,
        )

    @property
    def _d(self) -> dict[str, str]:
        return self.coordinator.data.get(self._serial, {})

    @property
    def available(self) -> bool:
        return super().available and self._serial in self.coordinator.data and self._d.get("statusDisplay") != "Unreachable"

    @property
    def native_current_temperature(self) -> float | None:
        return _num(self._d.get("temperature"))

    @property
    def current_humidity(self) -> float | None:
        h = _num(self._d.get("humidity"))
        return h if h else None  # Pelican returns 0 when unsupported

    @property
    def hvac_mode(self) -> HVACMode | None:
        return MODE_TO_HA.get(self._d.get("system", ""))

    @property
    def hvac_action(self) -> HVACAction | None:
        run = self._d.get("runStatus", "")
        if run.startswith("Heat"):
            return HVACAction.HEATING
        if run.startswith("Cool"):
            return HVACAction.COOLING
        if run.startswith("Fan"):
            return HVACAction.FAN
        if self.hvac_mode == HVACMode.OFF:
            return HVACAction.OFF
        return HVACAction.IDLE

    @property
    def native_target_temperature(self) -> float | None:
        if self.hvac_mode == HVACMode.HEAT:
            return _num(self._d.get("heatSetting"))
        if self.hvac_mode == HVACMode.COOL:
            return _num(self._d.get("coolSetting"))
        return None

    @property
    def native_target_temperature_low(self) -> float | None:
        return _num(self._d.get("heatSetting")) if self.hvac_mode == HVACMode.HEAT_COOL else None

    @property
    def native_target_temperature_high(self) -> float | None:
        return _num(self._d.get("coolSetting")) if self.hvac_mode == HVACMode.HEAT_COOL else None

    @property
    def fan_mode(self) -> str | None:
        return (self._d.get("fan") or "").lower() or None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        d = self._d
        return {
            "run_status": d.get("runStatus"),
            "set_by": d.get("setBy"),
            "occupancy": d.get("status"),
            "schedule": d.get("schedule"),
            "keypad": d.get("frontKeypad"),
            "status_display": d.get("statusDisplay"),
            "serial_number": self._serial,
        }

    async def _set(self, values: dict[str, Any]) -> None:
        await self.coordinator.api.set_attributes(self._serial, values)
        await self.coordinator.async_request_refresh()

    async def async_set_temperature(self, **kwargs: Any) -> None:
        values: dict[str, Any] = {}
        if (mode := kwargs.get("hvac_mode")) is not None:
            values["system"] = HA_TO_MODE[mode]
        if ATTR_TARGET_TEMP_LOW in kwargs:
            values["heatSetting"] = round(kwargs[ATTR_TARGET_TEMP_LOW])
        if ATTR_TARGET_TEMP_HIGH in kwargs:
            values["coolSetting"] = round(kwargs[ATTR_TARGET_TEMP_HIGH])
        if ATTR_TEMPERATURE in kwargs:
            temp = round(kwargs[ATTR_TEMPERATURE])
            mode = kwargs.get("hvac_mode", self.hvac_mode)
            values["coolSetting" if mode == HVACMode.COOL else "heatSetting"] = temp
        if values:
            await self._set(values)

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        await self._set({"system": HA_TO_MODE[hvac_mode]})

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        await self._set({"fan": fan_mode.capitalize()})

    async def async_turn_on(self) -> None:
        await self._set({"system": "Auto"})

    async def async_turn_off(self) -> None:
        await self._set({"system": "Off"})
