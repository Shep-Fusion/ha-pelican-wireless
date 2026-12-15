"""Entities from the optional website details: rooftop unit outputs, schedules and holidays."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.const import PERCENTAGE, EntityCategory
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .web import analog_for, describe_week, relay_on, volts
from .web_coordinator import PelicanWebCoordinator

# Holiday ids the website uses for "no holiday schedule".
_NO_HOLIDAY = ("", "-1", "0")


class _WebEntity(CoordinatorEntity[PelicanWebCoordinator]):
    _attr_has_entity_name = True

    def _part(self, key: str) -> Any:
        return (self.coordinator.data or {}).get(key)


class _ControllerWebEntity(_WebEntity):
    """One reading of a zone controller (rooftop unit), on that unit's existing device."""

    def __init__(self, coordinator: PelicanWebCoordinator, serial: str, key: str) -> None:
        super().__init__(coordinator)
        self._serial = serial
        self._attr_unique_id = f"pelican_web_{serial}_{key}"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, serial)})

    @property
    def _outputs(self) -> dict[str, Any]:
        return (self._part("controllers") or {}).get(self._serial) or {}

    @property
    def available(self) -> bool:
        return super().available and bool(self._outputs)


class ControllerFanSpeedSensor(_ControllerWebEntity, SensorEntity):
    """The variable-speed fan signal as % of its 0–10 V range."""

    _attr_name = "Fan speed"
    _attr_icon = "mdi:fan"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: PelicanWebCoordinator, serial: str) -> None:
        super().__init__(coordinator, serial, "fan_speed")

    @property
    def _volts(self) -> float | None:
        key = analog_for(self._outputs, "Variable Speed Fan")
        return volts(self._outputs, key) if key else None

    @property
    def native_value(self) -> int | None:
        v = self._volts
        return None if v is None else round(max(0.0, min(10.0, v)) * 10)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"volts": self._volts}


class ControllerEconomizerEnabled(_ControllerWebEntity, BinarySensorEntity):
    """The rooftop unit's 'Economizer Enable' relay."""

    _attr_name = "Economizer enabled"
    _attr_icon = "mdi:air-filter"

    def __init__(self, coordinator: PelicanWebCoordinator, serial: str) -> None:
        super().__init__(coordinator, serial, "economizer_enabled")

    @property
    def is_on(self) -> bool | None:
        return relay_on(self._outputs, "Economizer Enable")


class ControllerEconomizerTestSensor(_ControllerWebEntity, SensorEntity):
    """The economizer's last self-test result, with its state and fault codes."""

    _attr_name = "Economizer self-test"
    _attr_icon = "mdi:clipboard-check-outline"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: PelicanWebCoordinator, serial: str) -> None:
        super().__init__(coordinator, serial, "economizer_test")

    @property
    def native_value(self) -> str | None:
        o = self._outputs
        if "economizerTestResult" not in o:
            return None
        message = str(o.get("economizerTestResultMessage") or "").strip()
        if message:
            return message[:255]
        return "No test result" if str(o.get("economizerTestResult")) == "0" else f"Result {o.get('economizerTestResult')}"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        o = self._outputs
        return {
            "test_result": o.get("economizerTestResult"),
            "economizer_state": o.get("economizerState"),
            "economizer_faults": o.get("economizerFaults"),
        }


class ZoneScheduleSensor(_WebEntity, SensorEntity):
    """Which Pelican schedule a thermostat is on, read back from Pelican."""

    _attr_name = "Pelican schedule"
    _attr_icon = "mdi:calendar-clock"

    def __init__(self, coordinator: PelicanWebCoordinator, serial: str) -> None:
        super().__init__(coordinator)
        self._serial = serial
        self._attr_unique_id = f"pelican_web_{serial}_schedule"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, serial)})

    @property
    def _assignment(self) -> dict[str, str] | None:
        return (self._part("assignments") or {}).get(self._serial)

    @property
    def available(self) -> bool:
        return super().available and self._assignment is not None

    @property
    def native_value(self) -> str | None:
        a = self._assignment or {}
        schedule = (self._part("schedules") or {}).get(a.get("schedule", ""))
        if schedule:
            return str(schedule.get("name") or a.get("schedule"))[:255]
        return "Own schedule" if a.get("schedule") else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        a = self._assignment or {}
        schedule = (self._part("schedules") or {}).get(a.get("schedule", "")) or {}
        holiday = None
        if a.get("holiday") not in _NO_HOLIDAY:
            h = (self._part("holiday_schedules") or {}).get(a.get("holiday", ""))
            holiday = h.get("name") if h else a.get("holiday")
        return {"schedule_id": a.get("schedule"), "holiday_schedule": holiday, "week": describe_week(schedule)}


def schedules_device(entry_id: str) -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, f"{entry_id}_schedules")},
        name="Pelican schedules",
        manufacturer="Pelican Wireless",
        entry_type=DeviceEntryType.SERVICE,
    )


class SharedScheduleSensor(_WebEntity, SensorEntity):
    """One Pelican shared schedule: how many thermostats use it, and its week."""

    _attr_icon = "mdi:calendar-week"
    _attr_native_unit_of_measurement = "zones"

    def __init__(self, coordinator: PelicanWebCoordinator, entry_id: str, schedule_id: str, name: str) -> None:
        super().__init__(coordinator)
        self._id = schedule_id
        self._attr_name = f"Schedule {name}"
        self._attr_unique_id = f"pelican_web_{entry_id}_schedule_{schedule_id}"
        self._attr_device_info = schedules_device(entry_id)

    @property
    def _schedule(self) -> dict[str, Any] | None:
        return (self._part("schedules") or {}).get(self._id)

    @property
    def available(self) -> bool:
        return super().available and self._schedule is not None

    @property
    def native_value(self) -> int:
        return sum(1 for a in (self._part("assignments") or {}).values() if a.get("schedule") == self._id)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        s = self._schedule or {}
        zones = sorted(a["name"] for a in (self._part("assignments") or {}).values() if a.get("schedule") == self._id)
        return {
            "name": s.get("name"),
            "repeat": s.get("repeat"),
            "zones": zones,
            "week": describe_week(s),
            "heat_limits": [s.get("minHeatSetting"), s.get("maxHeatSetting")],
            "cool_limits": [s.get("minCoolSetting"), s.get("maxCoolSetting")],
        }


class HolidayScheduleSensor(_WebEntity, SensorEntity):
    """One Pelican holiday schedule: the day it runs on a holiday."""

    _attr_icon = "mdi:calendar-star"

    def __init__(self, coordinator: PelicanWebCoordinator, entry_id: str, schedule_id: str, name: str) -> None:
        super().__init__(coordinator)
        self._id = schedule_id
        self._attr_name = f"Holiday schedule {name}"
        self._attr_unique_id = f"pelican_web_{entry_id}_holiday_{schedule_id}"
        self._attr_device_info = schedules_device(entry_id)

    @property
    def _schedule(self) -> dict[str, Any] | None:
        return (self._part("holiday_schedules") or {}).get(self._id)

    @property
    def available(self) -> bool:
        return super().available and self._schedule is not None

    @property
    def native_value(self) -> str | None:
        week = describe_week(self._schedule or {})
        return " / ".join(week.values())[:255] or None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        s = self._schedule or {}
        return {"name": s.get("name"), "repeat": s.get("repeat"), "week": describe_week(s)}


class UpcomingHolidaysSensor(_WebEntity, SensorEntity):
    """Holidays on Pelican's calendar in the next year."""

    _attr_name = "Upcoming holidays"
    _attr_icon = "mdi:calendar-star"
    _attr_native_unit_of_measurement = "holidays"

    def __init__(self, coordinator: PelicanWebCoordinator, entry_id: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"pelican_web_{entry_id}_holidays"
        self._attr_device_info = schedules_device(entry_id)

    @property
    def available(self) -> bool:
        return super().available and self._part("holidays") is not None

    @property
    def native_value(self) -> int:
        return len(self._part("holidays") or [])

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        keep = ("title", "start", "end", "allDay")
        return {"holidays": [{k: h.get(k) for k in keep if k in h} or h for h in (self._part("holidays") or [])[:50]]}


def web_sensors(web: PelicanWebCoordinator, entry_id: str, thermostats: list[str], controllers: list[str]) -> list[SensorEntity]:
    data = web.data or {}
    entities: list[SensorEntity] = []
    for serial in controllers:
        entities += [ControllerFanSpeedSensor(web, serial), ControllerEconomizerTestSensor(web, serial)]
    entities += [ZoneScheduleSensor(web, serial) for serial in thermostats]
    entities += [
        SharedScheduleSensor(web, entry_id, sid, str(s.get("name") or sid)) for sid, s in (data.get("schedules") or {}).items()
    ]
    entities += [
        HolidayScheduleSensor(web, entry_id, sid, str(s.get("name") or sid))
        for sid, s in (data.get("holiday_schedules") or {}).items()
    ]
    entities.append(UpcomingHolidaysSensor(web, entry_id))
    return entities


def web_binary_sensors(web: PelicanWebCoordinator, controllers: list[str]) -> list[BinarySensorEntity]:
    return [ControllerEconomizerEnabled(web, serial) for serial in controllers]
