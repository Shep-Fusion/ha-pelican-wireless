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
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import PelicanError
from .coordinator import PelicanCoordinator
from .entity import PelicanEntity, text

MODE_TO_HA = {"Off": HVACMode.OFF, "Heat": HVACMode.HEAT, "Cool": HVACMode.COOL, "Auto": HVACMode.HEAT_COOL}
HA_TO_MODE = {v: k for k, v in MODE_TO_HA.items()}


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator: PelicanCoordinator = entry.runtime_data
    async_add_entities(PelicanThermostat(coordinator, serial) for serial in coordinator.data)


def _num(value: str | None) -> float | None:
    try:
        return float(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


AUTO_MIN_GAP = 2  # Pelican's minimum gap between heat and cool settings in Auto


class PelicanThermostat(PelicanEntity, ClimateEntity):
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

    @property
    def native_current_temperature(self) -> float | None:
        return _num(self._d.get("temperature"))

    @property
    def current_humidity(self) -> float | None:
        h = _num(self._d.get("humidity"))
        return h if h else None  # Pelican returns 0 when unsupported

    @property
    def hvac_mode(self) -> HVACMode | None:
        return MODE_TO_HA.get(text(self._d.get("system")))

    @property
    def hvac_action(self) -> HVACAction | None:
        run = text(self._d.get("runStatus"))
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

    def _limit(self, attr: str, default: float) -> float:
        value = _num(self._d.get(attr))
        return value if value else default

    @property
    def min_temp(self) -> float:
        """Pelican's own setpoint limits, so the controls never offer a value it would refuse."""
        if self.hvac_mode == HVACMode.COOL:
            return self._limit("minCoolSetting", 45)
        return self._limit("minHeatSetting", 45)

    @property
    def max_temp(self) -> float:
        if self.hvac_mode in (HVACMode.COOL, HVACMode.HEAT_COOL):
            return self._limit("maxCoolSetting", 95)
        return self._limit("maxHeatSetting", 95)

    @property
    def fan_mode(self) -> str | None:
        return text(self._d.get("fan")).lower() or None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        d = self._d
        return {
            "run_status": d.get("runStatus"),
            "heat_limits": f"{d.get('minHeatSetting')}–{d.get('maxHeatSetting')}" if d.get("maxHeatSetting") else None,
            "cool_limits": f"{d.get('minCoolSetting')}–{d.get('maxCoolSetting')}" if d.get("maxCoolSetting") else None,
            "set_by": d.get("setBy"),
            "occupancy": d.get("status"),
            "schedule": d.get("schedule"),
            "keypad": d.get("frontKeypad"),
            "status_display": d.get("statusDisplay"),
            "serial_number": self._serial,
        }

    async def _set(self, values: dict[str, Any]) -> None:
        try:
            await self.coordinator.api.set_attributes(self._serial, values)
        except PelicanError as err:
            raise HomeAssistantError(f"Pelican refused the change: {err}") from err
        self.coordinator.boost()
        await self.coordinator.async_request_refresh()

    async def async_set_temperature(self, **kwargs: Any) -> None:
        values: dict[str, Any] = {}
        if (mode := kwargs.get("hvac_mode")) is not None:
            if mode not in HA_TO_MODE:
                raise ServiceValidationError(f"Unsupported mode {mode}; use one of {', '.join(HA_TO_MODE)}")
            values["system"] = HA_TO_MODE[mode]
        if ATTR_TARGET_TEMP_LOW in kwargs:
            values["heatSetting"] = round(kwargs[ATTR_TARGET_TEMP_LOW])
        if ATTR_TARGET_TEMP_HIGH in kwargs:
            values["coolSetting"] = round(kwargs[ATTR_TARGET_TEMP_HIGH])
        mode = kwargs.get("hvac_mode", self.hvac_mode)
        if ATTR_TEMPERATURE in kwargs:
            if mode == HVACMode.HEAT_COOL and not values.keys() & {"heatSetting", "coolSetting"}:
                raise ServiceValidationError(
                    "In Auto mode give a low (heat) and a high (cool) target, not a single temperature"
                )
            temp = round(kwargs[ATTR_TEMPERATURE])
            values["coolSetting" if mode == HVACMode.COOL else "heatSetting"] = temp
        self._check_setpoints(values, mode)
        if values:
            await self._set(values)

    def _check_setpoints(self, values: dict[str, Any], mode: HVACMode | None) -> None:
        """Each setting within this thermostat's own limits, and in Auto heat at least 2° below cool."""
        for key, low, high, label in (
            ("heatSetting", "minHeatSetting", "maxHeatSetting", "Heat"),
            ("coolSetting", "minCoolSetting", "maxCoolSetting", "Cool"),
        ):
            if key not in values:
                continue
            lo, hi = self._limit(low, 45), self._limit(high, 95)
            if not lo <= values[key] <= hi:
                raise ServiceValidationError(f"{label} setting {values[key]}° is outside this thermostat's limits ({lo:g}–{hi:g}°)")
        if mode == HVACMode.HEAT_COOL:
            heat = values.get("heatSetting", _num(self._d.get("heatSetting")))
            cool = values.get("coolSetting", _num(self._d.get("coolSetting")))
            if heat is not None and cool is not None and cool - heat < AUTO_MIN_GAP:
                raise ServiceValidationError(
                    f"In Auto mode the cool setting ({cool:g}°) must be at least {AUTO_MIN_GAP}° above the heat setting ({heat:g}°)"
                )

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        if hvac_mode not in HA_TO_MODE:
            raise ServiceValidationError(f"Unsupported mode {hvac_mode}; use one of {', '.join(HA_TO_MODE)}")
        await self._set({"system": HA_TO_MODE[hvac_mode]})

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        await self._set({"fan": fan_mode.capitalize()})

    async def async_turn_on(self) -> None:
        await self._set({"system": "Auto"})

    async def async_turn_off(self) -> None:
        await self._set({"system": "Off"})
