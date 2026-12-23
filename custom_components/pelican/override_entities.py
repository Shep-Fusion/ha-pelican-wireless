"""Override all entities, on one device so the dashboard and the device page show them together."""

from __future__ import annotations

from typing import Any

from homeassistant.components.button import ButtonEntity
from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.components.select import SelectEntity
from homeassistant.components.sensor import SensorEntity
from homeassistant.components.switch import SwitchEntity
from homeassistant.const import UnitOfTemperature
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.util import dt as dt_util

from .const import DOMAIN, FAN_CHOICES, KEYPAD_CHOICES, SYSTEM_CHOICES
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


class OverrideStatusSensor(_OverrideEntity, SensorEntity):
    """What was last pushed to every thermostat, e.g. 'Heat 70° at 3:15 AM (22 of 22)'."""

    _attr_name = "Last override"
    _attr_icon = "mdi:alert-octagon-outline"

    def __init__(self, manager: OverrideManager) -> None:
        super().__init__(manager, "status")

    @property
    def native_value(self) -> str:
        m = self._manager
        if m.busy:
            return "Applying…"
        if not m.last:
            return "Never"
        st = m.last.get("settings", {})
        sp = {"Heat": f" {st.get('heat')}°", "Cool": f" {st.get('cool')}°", "Auto": f" {st.get('heat')}–{st.get('cool')}°"}.get(st.get("system"), "")
        when = dt_util.parse_datetime(m.last["at"])
        at = dt_util.as_local(when).strftime("%-I:%M %p %a") if when else ""
        return f"{st.get('system')}{sp} at {at} ({m.last.get('count')} of {m.last.get('total')})"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        last = self._manager.last or {}
        errors = last.get("errors") or {}
        # Saved before v0.5.6 as {name: error}; now {serial: {"name", "error"}}.
        refused = {(v.get("name") if isinstance(v, dict) else k): (v.get("error") if isinstance(v, dict) else v) for k, v in errors.items()}
        return {"at": last.get("at"), "settings": last.get("settings"), "refused": refused, "refused_serials": [k for k, v in errors.items() if isinstance(v, dict)]}


def emergency_device_info(entry_id: str) -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, f"emergency_{entry_id}")},
        name="Emergency controls",
        manufacturer="Pelican Wireless",
        model="Shelter in place and shutdown (Home Assistant)",
    )


class ShelterInPlaceSwitch(_OverrideEntity, SwitchEntity):
    """On: outside ventilation off on every thermostat and the economizer off on every zone
    controller (closes the outside air damper); the fans keep recirculating indoor air."""

    _attr_name = "Shelter in place (close outside air)"
    _attr_icon = "mdi:shield-home"

    def __init__(self, manager: OverrideManager) -> None:
        super().__init__(manager, "shelter")
        self._attr_device_info = emergency_device_info(manager.entry.entry_id)

    @property
    def is_on(self) -> bool:
        return self._manager.shelter is not None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """On means shelter was requested; these say where it is confirmed and where it isn't."""
        m = self._manager
        sh = m.shelter or {}
        report = m.zone_report()
        econ = m.economizer_report()
        activations = list(sh.get("activations") or [])
        return {
            "since": sh.get("since"),
            # True only on a fresh poll with every thermostat reporting outside ventilation off.
            "confirmed": m.confirmed(),
            "confirmed_at": m.confirmed_at if m.shelter is not None else None,
            "pelican_reachable": report["fresh"],
            "ventilation_off": report["closed"],
            "ventilation_on": report["open"],
            "ventilation_unknown": report["unknown"],
            "unreachable": report["unreachable"],
            "refused": sorted((sh.get("failed") or {}).values()),
            "still_closing": sorted(m._name(s) for s in sh.get("closing", [])),
            "pelican_not_answering": bool(sh.get("not_reached")),
            "not_restored_yet": sorted(m._name(s) for s in m.restore),
            "original_unknown": sorted(m._name(s) for s in m.unknown_originals),
            "storage_error_since": m.storage_error,
            # Every thermostat that answers closed and every economizer off (offline thermostats aside).
            "outside_air_closed": m.outside_air_closed(),
            "economizer_off": econ["off"],
            "economizer_on": econ["on"],
            "economizer_unknown": econ["unknown"],
            "economizer_refused": sorted((sh.get("economizer_failed") or {}).values()),
            "economizer_not_restored_yet": sorted(m._controller_name(s) for s in m.restore_economizer),
            # What turned it on, newest last: source (nws, fema, email, smoke, manual...), reason, email sender.
            "source": activations[-1].get("source") if activations else None,
            "reason": activations[-1].get("reason") if activations else None,
            "activations": activations,
            # Senders (a domain, or an exact address at a public mail provider) whose verified emails are forwarded.
            "email_senders": list(sh.get("email_senders") or []),
        }

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._manager.async_set_shelter(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._manager.async_set_shelter(False)


def override_entities(manager: OverrideManager, platform: str) -> list[Entity]:
    if platform == "select":
        return [
            OverrideSelect(manager, "system", "Override mode", SYSTEM_CHOICES, "mdi:thermostat"),
            OverrideSelect(manager, "fan", "Override fan", FAN_CHOICES, "mdi:fan"),
            OverrideSelect(manager, "keypad", "Override keypads", KEYPAD_CHOICES, "mdi:dialpad"),
        ]
    if platform == "number":
        return [
            OverrideNumber(manager, "heat", "Override heat setting", "mdi:fire"),
            OverrideNumber(manager, "cool", "Override cool setting", "mdi:snowflake"),
        ]
    if platform == "button":
        return [OverrideApplyButton(manager)]
    if platform == "sensor":
        return [OverrideStatusSensor(manager)]
    if platform == "switch":
        return [ShelterInPlaceSwitch(manager)]
    return []
