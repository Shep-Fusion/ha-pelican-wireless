"""Sensors for Pelican zones (thermostats) and zone controllers (rooftop units)."""

from __future__ import annotations

import logging
import math
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfRatio,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, ECONOMIZER_MAX_V, ECONOMIZER_MIN_V
from .coordinator import PelicanCoordinator
from .group_entities import GroupStatusSensor
from .emergency_entities import emergency_entities
from .override_entities import override_entities
from .ipaws_entities import PublicAlertsSensor
from .web_entities import web_sensors
from .entity import (
    PelicanControllerEntity,
    PelicanEntity,
    controller_device_info,
    thermostat_device_info,
    friendly_run_status,
    is_waiting,
    parse_uptime,
    economizer_volts,
    remote_value,
    remotes,
    text,
)

_LOGGER = logging.getLogger(__name__)

_DEVICE_TYPES = {"CXR": "Gateway", "RXR": "Wireless repeater"}

PA_PER_INCH_WC = 249.0889

# Attributes already shown by other entities, left out of the System sensor.
_SHOWN_ELSEWHERE = {
    "name", "serialNo", "temperature", "humidity", "heatSetting", "coolSetting", "system", "fan",
    "runStatus", "setBy", "status", "frontKeypad", "statusDisplay", "co2Level", "slaves",
}


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator: PelicanCoordinator = entry.runtime_data
    entities: list[SensorEntity] = []
    for serial, d in coordinator.data.items():
        entities += [
            PelicanTemperatureSensor(coordinator, serial),
            PelicanRunStatusSensor(coordinator, serial),
            PelicanTextSensor(coordinator, serial, "setBy", "Set by", "mdi:account-arrow-right"),
            PelicanTextSensor(coordinator, serial, "status", "Occupancy", "mdi:account-group"),
            PelicanSystemSensor(coordinator, serial),
        ]
        if d.get("zoneController"):
            entities.append(PelicanWaitingSensor(coordinator, serial))
        if str(d.get("co2Level", "")).strip() not in ("", "0"):
            entities.append(PelicanCo2Sensor(coordinator, serial))
        seen: set[str] = set()
        discharge = False
        for remote in remotes(d):
            # The first temperature probe is the zone's discharge air sensor; any other probe (or a
            # repeated entry) gets its own entity keyed by its name and type, never a duplicate id.
            if "temperature" in remote["type"].lower() and not discharge:
                discharge = True
                entities.append(PelicanDischargeSensor(coordinator, serial, remote["name"], remote["type"]))
                continue
            sensor = PelicanRemoteSensor(coordinator, serial, remote["name"], remote["type"])
            if sensor._attr_unique_id in seen:
                continue
            seen.add(sensor._attr_unique_id)
            entities.append(sensor)
        if any("damper" in r["type"].lower() for r in remotes(d)):
            entities.append(PelicanDamperStatusSensor(coordinator, serial))
    entities += override_entities(coordinator.override, "sensor")
    entities += emergency_entities(coordinator.emergency, coordinator.override, "sensor")
    entities += [GroupStatusSensor(coordinator.groups, g) for g in coordinator.groups.groups]
    for serial, c in coordinator.controllers.items():
        entities += _controller_entities(coordinator, serial, c)
    for serial in coordinator.devices:
        try:
            entities.append(PelicanLastRestartSensor(coordinator, serial))
        except Exception:  # noqa: BLE001 - a device whose data isn't as expected is skipped, not every sensor
            _LOGGER.warning("Pelican: skipped the Last restart sensor of %s, its data was not as expected", serial, exc_info=True)
    if coordinator.web is not None:
        entities += web_sensors(
            coordinator.web, entry.entry_id, list(coordinator.data), list(coordinator.controller_device_ids)
        )
    if coordinator.ipaws is not None:
        entities.append(PublicAlertsSensor(coordinator.ipaws, entry.entry_id))
    async_add_entities(entities)


def _controller_entities(coordinator: PelicanCoordinator, serial: str, c: dict[str, Any]) -> list[SensorEntity]:
    """Sensors of one zone controller; none if its (undocumented) data is not as expected."""
    try:
        entities: list[SensorEntity] = [
            ControllerStatusSensor(coordinator, serial),
            ControllerCountSensor(coordinator, serial, "heat", "Zones calling for heat", "mdi:fire"),
            ControllerCountSensor(coordinator, serial, "cool", "Zones calling for cooling", "mdi:snowflake"),
            ControllerCountSensor(coordinator, serial, "waiting", "Zones waiting", "mdi:timer-sand"),
        ]
        for kind, name in (("Supply", "Supply air"), ("Return", "Return air"), ("Outside", "Outside air")):
            if any(f"{kind.lower()} temperature" in r["type"].lower() for r in remotes(c)):
                entities.append(ControllerTemperatureSensor(coordinator, serial, kind, name))
        types = " ".join(r["type"].lower() for r in remotes(c))
        if "supply" in types and "return" in types:
            entities.append(ControllerDeltaSensor(coordinator, serial))
        if "pressure" in types:
            entities.append(ControllerPressureSensor(coordinator, serial))
        if "economizer" in types or "analog output" in types:
            entities.append(ControllerEconomizerSensor(coordinator, serial))
    except Exception:  # noqa: BLE001
        _LOGGER.warning("Pelican: skipped the sensors of zone controller %s, its data was not as expected", serial, exc_info=True)
        return []
    return entities


# ---------------------------------------------------------------- zones


class PelicanTemperatureSensor(PelicanEntity, SensorEntity):
    """The room temperature to 0.1°, as Pelican reports it.

    Home Assistant rounds a climate entity's current temperature to whole °F, so history built
    from it (InfluxDB, long-term statistics) loses the tenths. A sensor's value is kept as is.
    """

    _attr_name = "Temperature"
    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfTemperature.FAHRENHEIT
    _attr_suggested_display_precision = 1

    def __init__(self, coordinator: PelicanCoordinator, serial: str) -> None:
        super().__init__(coordinator, serial, "temperature")

    @property
    def native_value(self) -> float | None:
        try:
            value = float(self._d.get("temperature"))
        except (TypeError, ValueError):
            return None
        return value if math.isfinite(value) else None


class PelicanTextSensor(PelicanEntity, SensorEntity):
    """A Pelican attribute shown as text, e.g. setBy."""

    def __init__(self, coordinator: PelicanCoordinator, serial: str, attr: str, name: str, icon: str) -> None:
        super().__init__(coordinator, serial, attr.lower())
        self._source = attr
        self._attr_name = name
        self._attr_icon = icon

    @property
    def native_value(self) -> str | None:
        value = self._d.get(self._source)
        return value if isinstance(value, str) and value else None


class PelicanRunStatusSensor(PelicanTextSensor):
    """What the zone is calling for, in words: 'Heating – high (stage 2)'."""

    def __init__(self, coordinator: PelicanCoordinator, serial: str) -> None:
        super().__init__(coordinator, serial, "runStatus", "Run status", "mdi:hvac")

    @property
    def native_value(self) -> str | None:
        return friendly_run_status(super().native_value)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"raw": self._d.get("runStatus")}


class PelicanWaitingSensor(PelicanEntity, SensorEntity):
    """Whether the zone controller has this zone waiting (e.g. wants cooling while the unit heats)."""

    _attr_name = "Waiting"
    _attr_icon = "mdi:timer-sand"

    def __init__(self, coordinator: PelicanCoordinator, serial: str) -> None:
        super().__init__(coordinator, serial, "waiting")

    @property
    def native_value(self) -> str | None:
        zone = self._controller_zone
        if not zone and not self._d.get("zoneController"):
            return None
        if not is_waiting(zone, self._d.get("runStatus")):
            return "Not waiting"
        detail = str(zone.get("waitingStatus") or "None")
        return "Waiting" if detail.lower() == "none" else f"Waiting ({detail})"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        zone = self._controller_zone
        return {"request": zone.get("request"), "controller_run_status": zone.get("runStatus")}


class PelicanCo2Sensor(PelicanEntity, SensorEntity):
    _attr_name = "CO2"
    _attr_device_class = SensorDeviceClass.CO2
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfRatio.PARTS_PER_MILLION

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
        attrs["remote_devices"] = [f"{r['name']}: {r['type']} = {r.get('value', '')}" for r in remotes(self._d)]
        attrs["serial_number"] = self._serial
        return attrs


class PelicanRemoteSensor(PelicanEntity, SensorEntity):
    """A remote device reported in 'slaves', e.g. Damper Offset."""

    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: PelicanCoordinator, serial: str, remote: str, kind: str) -> None:
        super().__init__(coordinator, serial, f"remote_{remote}_{kind}".lower().replace(" ", "_"))
        self._remote = remote
        self._kind = kind
        self._attr_name = kind
        if "damper" in kind.lower():
            self._attr_icon = "mdi:valve"

    @property
    def native_value(self) -> float | None:
        for remote in remotes(self._d):
            if remote["name"] == self._remote and remote["type"] == self._kind:
                try:
                    return float(remote.get("value", ""))
                except (TypeError, ValueError):
                    return None
        return None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"remote_name": self._remote}


class PelicanDischargeSensor(PelicanRemoteSensor):
    """The zone's duct sensor (a TA1 in its terminal box): the air temperature leaving the box into the room."""

    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UnitOfTemperature.FAHRENHEIT

    def __init__(self, coordinator: PelicanCoordinator, serial: str, remote: str, kind: str) -> None:
        super().__init__(coordinator, serial, remote, kind)
        # New key: the earlier per-zone "Supply Temperature" entities were removed in v0.3.0.
        self._attr_unique_id = f"pelican_{serial}_discharge_air"
        self._attr_name = "Discharge air"
        self._attr_icon = None


class PelicanDamperStatusSensor(PelicanEntity, SensorEntity):
    """The damper in words, from its offset and what the zone is doing.

    The offset is the damper's commanded opening: the zone's Maximum Damper Position
    while heating or cooling, its Ventilation Damper Position on fan only, 0 when closed.
    """

    _attr_name = "Damper status"
    _attr_icon = "mdi:valve"

    def __init__(self, coordinator: PelicanCoordinator, serial: str) -> None:
        super().__init__(coordinator, serial, "damper_status")

    @property
    def native_value(self) -> str | None:
        offset = remote_value(self._d, "Damper")
        if offset is None:
            return None
        if offset <= 0:
            return "Closed"
        run = str(self._d.get("runStatus") or "").lower()
        if run.startswith(("heat", "cool")):
            return "Open – heating/cooling (max)"
        if run.startswith("fan"):
            return "Open – ventilation"
        return "Open"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"offset": remote_value(self._d, "Damper"), "damper_type": self._d.get("damperType") or None}


# ---------------------------------------------------------------- zone controller


def _calling(zone: dict[str, Any], what: str) -> bool:
    """Zone run status or request starts with 'heat' / 'cool'."""
    run = str(zone.get("runStatus") or "").lower()
    request = str(zone.get("request") or "").lower()
    return run.startswith(what) or request.startswith(what)


class ControllerStatusSensor(PelicanControllerEntity, SensorEntity):
    """What the rooftop unit is doing: 'Heating – low (stage 1)', 'Fan only', 'Off'."""

    _attr_name = "Status"

    def __init__(self, coordinator: PelicanCoordinator, serial: str) -> None:
        super().__init__(coordinator, serial, "status")

    @property
    def native_value(self) -> str | None:
        return friendly_run_status(self._c.get("runStatus"))

    @property
    def icon(self) -> str:
        value = (self.native_value or "").lower()
        if value.startswith("heating"):
            return "mdi:fire"
        if value.startswith("cooling"):
            return "mdi:snowflake"
        if value.startswith("fan"):
            return "mdi:fan"
        return "mdi:hvac-off"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        c = self._c
        zones = self._zones
        weights = {}
        for d in self.coordinator.data.values():
            if d.get("zoneController") == self._serial and d.get("weight") not in (None, ""):
                weights[d.get("name")] = d.get("weight")
        calling = {
            z.get("name"): z.get("runStatus") if str(z.get("runStatus") or "Off") != "Off" else z.get("request")
            for z in zones
            if _calling(z, "heat") or _calling(z, "cool")
        }
        return {
            "raw": c.get("runStatus"),
            "status_display": c.get("statusDisplay") or None,
            "description": c.get("description"),
            "zones_served": len(zones),
            "zones_calling": calling,
            "economizer_enabled": c.get("economizer"),
            "system_type": c.get("systemType"),
            "heat_stages": c.get("heatStages"),
            "cool_stages": c.get("coolStages"),
            "fan_stages": c.get("fanStages"),
            "aux_heat": c.get("auxHeat"),
            "heat_needs_fan": c.get("heatNeedsFan"),
            "zone_weights": weights,
            "remote_devices": [f"{r['name']}: {r['type']} = {r.get('value', '')}" for r in remotes(c)],
            "gateway": c.get("gateway"),
            "install_date": c.get("installDate"),
        }


class ControllerCountSensor(PelicanControllerEntity, SensorEntity):
    """How many zones are calling for heat or cooling, or waiting; their names as an attribute."""

    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = "zones"

    def __init__(self, coordinator: PelicanCoordinator, serial: str, what: str, name: str, icon: str) -> None:
        super().__init__(coordinator, serial, f"zones_{what}")
        self._what = what
        self._attr_name = name
        self._attr_icon = icon

    def _matching(self) -> list[dict[str, Any]]:
        if self._what == "waiting":
            runs = {s: d.get("runStatus") for s, d in self.coordinator.data.items()}
            return [z for z in self._zones if is_waiting(z, runs.get(z.get("serialNo")))]
        return [z for z in self._zones if _calling(z, self._what)]

    @property
    def native_value(self) -> int | None:
        return len(self._matching()) if self._c else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        zones = self._matching()
        attrs: dict[str, Any] = {"zones": [z.get("name") for z in zones]}
        if self._what != "waiting":
            attrs["stage_2"] = [z.get("name") for z in zones if str(z.get("runStatus") or "").endswith("2")]
        else:
            attrs["waiting_for"] = {z.get("name"): z.get("waitingStatus") for z in zones}
        return attrs


class ControllerTemperatureSensor(PelicanControllerEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfTemperature.FAHRENHEIT

    def __init__(self, coordinator: PelicanCoordinator, serial: str, kind: str, name: str) -> None:
        super().__init__(coordinator, serial, f"{kind.lower()}_temperature")
        self._kind = kind
        self._attr_name = name

    @property
    def native_value(self) -> float | None:
        return remote_value(self._c, f"{self._kind} Temperature")


class ControllerDeltaSensor(PelicanControllerEntity, SensorEntity):
    """Supply minus return air: positive while heating, negative while cooling; size shows how hard."""

    _attr_name = "Supply-return difference"
    _attr_icon = "mdi:thermometer-lines"
    _attr_state_class = SensorStateClass.MEASUREMENT
    # A difference, so no temperature device class (that would convert it as an absolute temperature).
    _attr_native_unit_of_measurement = "°F"
    _attr_suggested_display_precision = 1

    def __init__(self, coordinator: PelicanCoordinator, serial: str) -> None:
        super().__init__(coordinator, serial, "supply_return_delta")

    @property
    def native_value(self) -> float | None:
        supply = remote_value(self._c, "Supply")
        ret = remote_value(self._c, "Return")
        return None if supply is None or ret is None else round(supply - ret, 1)


class ControllerPressureSensor(PelicanControllerEntity, SensorEntity):
    """Duct static pressure in inches of water; Pelican reports pascals (kept as an attribute)."""

    _attr_name = "Static pressure"
    _attr_icon = "mdi:gauge"
    _attr_state_class = SensorStateClass.MEASUREMENT
    # No pressure device class: Home Assistant has no inches-of-water unit and would convert to psi.
    _attr_native_unit_of_measurement = "in. w.c."
    _attr_suggested_display_precision = 2

    def __init__(self, coordinator: PelicanCoordinator, serial: str) -> None:
        super().__init__(coordinator, serial, "static_pressure")

    @property
    def native_value(self) -> float | None:
        pa = remote_value(self._c, "Pressure")
        return None if pa is None else round(pa / PA_PER_INCH_WC, 3)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"pascals": remote_value(self._c, "Pressure")}


class ControllerEconomizerSensor(PelicanControllerEntity, SensorEntity):
    """Outside-air damper, % open, from the economizer actuator signal (2 V closed, 10 V open)."""

    _attr_name = "Economizer"
    _attr_icon = "mdi:air-filter"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = PERCENTAGE

    def __init__(self, coordinator: PelicanCoordinator, serial: str) -> None:
        super().__init__(coordinator, serial, "economizer")

    @property
    def native_value(self) -> int | None:
        volts = economizer_volts(self._c)
        if volts is None:
            return None
        pct = (volts - ECONOMIZER_MIN_V) / (ECONOMIZER_MAX_V - ECONOMIZER_MIN_V) * 100
        return round(min(100, max(0, pct)))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"volts": economizer_volts(self._c), "enabled": self._c.get("economizer")}


# ---------------------------------------------------------------- every device


class PelicanLastRestartSensor(CoordinatorEntity[PelicanCoordinator], SensorEntity):
    """When a device last restarted, from the uptime in Pelican's device list.

    Thermostats and zone controllers get it on their own device; repeaters and the
    gateway get a device of their own.
    """

    _attr_has_entity_name = True
    _attr_name = "Last restart"
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:restart"

    def __init__(self, coordinator: PelicanCoordinator, serial: str) -> None:
        super().__init__(coordinator)
        self._serial = serial
        self._attr_unique_id = f"pelican_device_{serial}_last_restart"
        self._restart = None
        d = coordinator.devices.get(serial, {})
        if serial in coordinator.data:
            self._attr_device_info = thermostat_device_info(coordinator, serial)
        elif serial in coordinator.controllers:
            self._attr_device_info = controller_device_info(serial, coordinator.controllers[serial])
        else:
            kind = _DEVICE_TYPES.get(text(d.get("deviceType")), text(d.get("deviceType")) or "Device")
            model = text(d.get("modelNo")) or None
            self._attr_device_info = DeviceInfo(
                identifiers={(DOMAIN, serial)},
                name=text(d.get("name")) or f"Pelican {kind.lower()}" + (f" ({model})" if model else ""),
                manufacturer="Pelican Wireless",
                model=model,
                sw_version=text(d.get("version")) or None,
                serial_number=serial,
            )

    @property
    def _dev(self) -> dict[str, Any]:
        return self.coordinator.devices.get(self._serial, {})

    @property
    def native_value(self):
        uptime = parse_uptime(self._dev.get("uptime"))
        sampled = self.coordinator.devices_at
        if uptime is None or sampled is None:
            return self._restart
        # Counted from when the uptime was read, so an outage that keeps old values doesn't
        # look like a restart.
        restart = (sampled - uptime).replace(second=0, microsecond=0)
        # Uptime is reported in steps, so small drifts are not a restart: keep the earlier time.
        if self._restart is None or abs((restart - self._restart).total_seconds()) > 900:
            self._restart = restart
        return self._restart

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        d = self._dev
        return {
            "uptime": d.get("uptime"),
            "uptime_read_at": self.coordinator.devices_at.isoformat(timespec="seconds") if self.coordinator.devices_at else None,
            "device_type": d.get("deviceType"),
            "model": d.get("modelNo"),
            "firmware": d.get("version"),
            "node_name": d.get("nodeName"),
        }

    @property
    def available(self) -> bool:
        return super().available and bool(self._dev)
