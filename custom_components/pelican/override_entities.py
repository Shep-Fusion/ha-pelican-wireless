"""Override all entities, on one device so the dashboard and the device page show them together."""

from __future__ import annotations

from typing import Any

from homeassistant.components.button import ButtonEntity
from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.components.select import SelectEntity
from homeassistant.components.sensor import SensorEntity
from homeassistant.const import UnitOfTemperature
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity

from .const import DOMAIN, FAN_CHOICES, KEYPAD_CHOICES, OVERRIDE_DURATION_CHOICES, SYSTEM_CHOICES
from .override import OverrideManager


def override_device_info(entry_id: str) -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, f"override_{entry_id}")},
        name="Override all thermostats",
        manufacturer="Pelican Wireless",
        model="Building-wide override (Home Assistant)",
    )


class _OverrideEntity(Entity):
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, manager: OverrideManager, key: str) -> None:
        self._manager = manager
        self._attr_unique_id = f"pelican_override_{manager.entry.entry_id}_{key}"
        self._attr_device_info = override_device_info(manager.entry.entry_id)

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._manager.add_listener(self.async_write_ha_state))


class OverrideSelect(_OverrideEntity, SelectEntity):
    def __init__(self, manager: OverrideManager, key: str, name: str, options: list[str], icon: str) -> None:
        super().__init__(manager, key)
        self._key = key
        self._attr_name = name
        self._attr_options = options
        self._attr_icon = icon

    @property
    def current_option(self) -> str | None:
        return self._manager.settings.get(self._key)

    async def async_select_option(self, option: str) -> None:
        await self._manager.async_set(self._key, option)


class OverrideNumber(_OverrideEntity, NumberEntity):
    _attr_native_min_value = 45
    _attr_native_max_value = 90
    _attr_native_step = 1
    _attr_mode = NumberMode.BOX
    _attr_native_unit_of_measurement = UnitOfTemperature.FAHRENHEIT

    def __init__(self, manager: OverrideManager, key: str, name: str, icon: str) -> None:
        super().__init__(manager, key)
        self._key = key
        self._attr_name = name
        self._attr_icon = icon

    @property
    def native_value(self) -> float | None:
        return self._manager.settings.get(self._key)

    async def async_set_native_value(self, value: float) -> None:
        await self._manager.async_set(self._key, int(value))


class OverrideApplyButton(_OverrideEntity, ButtonEntity):
    _attr_name = "Apply to ALL thermostats"
    _attr_icon = "mdi:alert-octagon"

    def __init__(self, manager: OverrideManager) -> None:
        super().__init__(manager, "apply")

    async def async_press(self) -> None:
        await self._manager.async_apply()


class OverrideCancelButton(_OverrideEntity, ButtonEntity):
    _attr_name = "End override"
    _attr_icon = "mdi:calendar-refresh"

    def __init__(self, manager: OverrideManager) -> None:
        super().__init__(manager, "cancel")

    async def async_press(self) -> None:
        await self._manager.async_cancel()


class OverrideStatusSensor(_OverrideEntity, SensorEntity):
    """'Off', 'Applying…' or 'Active until 3:00 PM'."""

    _attr_name = "Override status"
    _attr_icon = "mdi:alert-octagon-outline"

    def __init__(self, manager: OverrideManager) -> None:
        super().__init__(manager, "status")

    @property
    def native_value(self) -> str:
        m = self._manager
        if m.busy:
            return "Applying…"
        if m.is_active and m.end:
            return f"Active until {m.end.strftime('%-I:%M %p').replace(':00 ', ' ')}" + (
                "" if m.end.date() == m.end.now(m.end.tzinfo).date() else f" {m.end.strftime('%a')}"
            )
        return "Off"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        m = self._manager
        active = m.active or {}
        return {
            "active": m.is_active,
            "start": active.get("start"),
            "end": active.get("end"),
            "settings": active.get("settings"),
            "thermostats_refused": len(active.get("errors") or {}),
            "error": m.last_error,
        }


def override_entities(manager: OverrideManager, platform: str) -> list[Entity]:
    if platform == "select":
        return [
            OverrideSelect(manager, "system", "Override mode", SYSTEM_CHOICES, "mdi:thermostat"),
            OverrideSelect(manager, "fan", "Override fan", FAN_CHOICES, "mdi:fan"),
            OverrideSelect(manager, "duration", "Override duration", OVERRIDE_DURATION_CHOICES, "mdi:timer-outline"),
            OverrideSelect(manager, "keypad", "Override keypads", KEYPAD_CHOICES, "mdi:dialpad"),
        ]
    if platform == "number":
        return [
            OverrideNumber(manager, "heat", "Override heat setting", "mdi:fire"),
            OverrideNumber(manager, "cool", "Override cool setting", "mdi:snowflake"),
        ]
    if platform == "button":
        return [OverrideApplyButton(manager), OverrideCancelButton(manager)]
    if platform == "sensor":
        return [OverrideStatusSensor(manager)]
    return []
