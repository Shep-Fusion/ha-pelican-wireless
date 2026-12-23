"""Emergency controls entities: shutdown and keypad lock switches and a status summary.

They sit on the "Emergency controls" device with the shelter in place switch.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorEntity
from homeassistant.components.switch import SwitchEntity
from homeassistant.helpers.entity import Entity

from .emergency import EmergencyManager
from .override import OverrideManager
from .override_entities import emergency_device_info


class _EmergencyEntity(Entity):
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, emergency: EmergencyManager, key: str) -> None:
        self._emergency = emergency
        self._attr_unique_id = f"pelican_emergency_{emergency.entry.entry_id}_{key}"
        self._attr_device_info = emergency_device_info(emergency.entry.entry_id)

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._emergency.add_listener(self.async_write_ha_state))


class HoldSwitch(_EmergencyEntity, SwitchEntity):
    """Shut down a rooftop unit's zones (and shelter in place), or lock every keypad."""

    def __init__(self, emergency: EmergencyManager, key: str) -> None:
        super().__init__(emergency, key)
        self._key = key
        if key == "keypads":
            self._attr_name = "Lock all keypads"
            self._attr_icon = "mdi:lock"
        else:
            self._attr_name = f"Shut down {emergency.label(key)}"
            self._attr_icon = "mdi:hvac-off"

    @property
    def is_on(self) -> bool:
        return self._emergency.is_on(self._key)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        hold = self._emergency.holds.get(self._key) or {}
        report = self._emergency.report(self._key)
        activations = list(hold.get("activations") or [])
        return {
            "since": hold.get("since"),
            "thermostats": len(self._emergency.targets(self._key)),
            "holding": report["holding"],
            "not_yet": report["not_yet"],
            "unreachable": report["unreachable"],
            "refused": report["refused"],
            "not_restored_yet": report["not_restored_yet"],
            "source": activations[-1].get("source") if activations else None,
            "reason": activations[-1].get("reason") if activations else None,
        }

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._emergency.async_set(self._key, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._emergency.async_set(self._key, False)


class EmergencyStatusSensor(_EmergencyEntity, SensorEntity):
    """'Normal', or what is on: e.g. 'Shelter in place · Shut down AC-2 · Keypads locked'."""

    _attr_name = "Emergency status"
    _attr_icon = "mdi:shield-alert-outline"

    def __init__(self, emergency: EmergencyManager, override: OverrideManager) -> None:
        super().__init__(emergency, "status")
        self._override = override

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self._override.add_listener(self.async_write_ha_state))

    @property
    def native_value(self) -> str:
        parts = []
        if self._override.shelter is not None:
            parts.append("Shelter in place")
        for key in self._emergency.shutdown_keys():
            if self._emergency.is_on(key):
                parts.append(f"Shut down {self._emergency.label(key)}")
        if self._emergency.is_on("keypads"):
            parts.append("Keypads locked")
        return " · ".join(parts) or "Normal"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        sh = self._override.shelter or {}
        activations = list(sh.get("activations") or [])
        return {
            "shelter_in_place": self._override.shelter is not None,
            "shelter_since": sh.get("since"),
            "outside_air_closed": self._override.outside_air_closed(),
            "shut_down": [self._emergency.label(k) for k in self._emergency.shutdown_keys() if self._emergency.is_on(k)],
            "keypads_locked": self._emergency.is_on("keypads"),
            "source": activations[-1].get("source") if activations else None,
            "reason": activations[-1].get("reason") if activations else None,
            "email_senders": list(sh.get("email_senders") or []),
        }


def emergency_entities(emergency: EmergencyManager, override: OverrideManager, platform: str) -> list[Entity]:
    if platform == "switch":
        return [HoldSwitch(emergency, k) for k in emergency.shutdown_keys()] + [HoldSwitch(emergency, "keypads")]
    if platform == "sensor":
        return [EmergencyStatusSensor(emergency, override)]
    return []
