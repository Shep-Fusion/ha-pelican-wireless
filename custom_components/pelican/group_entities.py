"""Entities for schedule groups: a status sensor and a "push now" button on one device per group."""

from __future__ import annotations

from typing import Any

from homeassistant.components.button import ButtonEntity
from homeassistant.components.sensor import SensorEntity
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity

from .const import DOMAIN
from .groups import GroupManager, pelican_schedule_name


def group_device_info(group: dict[str, Any]) -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, f"group_{group['id']}")},
        name=f"Schedule group: {group['name']}",
        manufacturer="Pelican Wireless",
        model="Schedule group (Home Assistant)",
    )


class _GroupEntity(Entity):
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, manager: GroupManager, group: dict[str, Any], key: str) -> None:
        self._manager = manager
        self._gid = group["id"]
        self._attr_unique_id = f"pelican_group_{group['id']}_{key}"
        self._attr_device_info = group_device_info(group)

    @property
    def _group(self) -> dict[str, Any]:
        return self._manager.group(self._gid) or {}

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self._manager.add_listener(self.async_write_ha_state))


class GroupStatusSensor(_GroupEntity, SensorEntity):
    """In sync / Pushing / Error / No schedule helper, with the week as Pelican has it."""

    _attr_name = "Schedule status"
    _attr_icon = "mdi:calendar-sync"

    def __init__(self, manager: GroupManager, group: dict[str, Any]) -> None:
        super().__init__(manager, group, "status")

    @property
    def native_value(self) -> str:
        return self._manager.status.get(self._gid, {}).get("state", "Waiting")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        g = self._group
        status = self._manager.status.get(self._gid, {})
        names = self._manager.coordinator.data or {}
        return {
            "pelican_schedule": pelican_schedule_name(g) if g else None,
            "schedule_helper": g.get("schedule_entity") or None,
            "thermostats": [names.get(s, {}).get("name", s) for s in g.get("thermostats", [])],
            "occupied": g.get("occupied"),
            "unoccupied": g.get("unoccupied"),
            "last_push": status.get("last_push"),
            "error": status.get("error"),
            "week": status.get("plan"),
        }


class GroupPushButton(_GroupEntity, ButtonEntity):
    """Write the whole week to Pelican again and put every thermostat back on it."""

    _attr_name = "Push schedule now"
    _attr_icon = "mdi:calendar-arrow-right"

    def __init__(self, manager: GroupManager, group: dict[str, Any]) -> None:
        super().__init__(manager, group, "push")

    async def async_press(self) -> None:
        await self._manager.async_sync_group(self._gid, force=True)
