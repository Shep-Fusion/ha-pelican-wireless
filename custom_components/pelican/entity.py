"""Shared base classes and helpers for Pelican entities."""

from __future__ import annotations

from datetime import timedelta
import re
from typing import Any

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import PelicanCoordinator

_DURATION = re.compile(
    r"^\+?P(?:(?P<w>\d+)W)?(?:(?P<d>\d+)D)?(?:T?(?P<h>\d+)H)?(?:(?P<m>\d+)M)?(?:(?P<s>\d+)S)?$"
)
_STAGE = re.compile(r"^(heat|cool)\W*stage\s*(\d)", re.IGNORECASE)


def text(value: Any) -> str:
    """A field Pelican normally returns as text; anything else (missing, nested) as ''."""
    return value if isinstance(value, str) else ""


def friendly_run_status(raw: str | None) -> str | None:
    """'Heat-Stage2' -> 'Heating – high (stage 2)'; unknown values are passed through."""
    if not isinstance(raw, str) or not raw:
        return None
    if raw.lower() in ("off", "none", "idle"):
        return "Off"
    if raw.lower() == "waiting":
        return "Waiting for the unit"
    if raw.lower().startswith("fan"):
        return "Fan only (high)" if raw.endswith("2") else "Fan only"
    if m := _STAGE.match(raw):
        verb = "Heating" if m.group(1).lower() == "heat" else "Cooling"
        level = {"1": "low", "2": "high"}.get(m.group(2), "")
        return f"{verb} – {level} (stage {m.group(2)})" if level else f"{verb} (stage {m.group(2)})"
    return raw


def parse_uptime(value: str | None) -> timedelta | None:
    """Pelican uptime such as '+P9W2D13H42M0S' (ISO 8601 duration with weeks) as a timedelta."""
    if not isinstance(value, str):
        return None
    m = _DURATION.match(value.strip())
    if not m or not any(m.groupdict().values()):
        return None
    g = {k: int(v or 0) for k, v in m.groupdict().items()}
    return timedelta(weeks=g["w"], days=g["d"], hours=g["h"], minutes=g["m"], seconds=g["s"])


def remotes(d: dict[str, Any]) -> list[dict[str, str]]:
    """Remote sensors/devices from the 'slaves' attribute: one dict, or a list of them."""
    slaves = d.get("slaves")
    if isinstance(slaves, dict):
        slaves = [slaves]
    if not isinstance(slaves, list):
        return []
    return [
        s for s in slaves
        if isinstance(s, dict) and isinstance(s.get("name"), str) and s["name"] and isinstance(s.get("type"), str) and s["type"]
    ]


def remote_value(d: dict[str, Any], kind: str) -> float | None:
    """Numeric value of the first remote device whose type contains `kind` (case-insensitive)."""
    for remote in remotes(d):
        if kind.lower() in remote["type"].lower():
            try:
                return float(remote.get("value", ""))
            except (TypeError, ValueError):
                return None
    return None


def economizer_volts(c: dict[str, Any]) -> float | None:
    """The economizer actuator signal of a zone controller. Pelican labels it "Economizer Output",
    but "Analog Output" while the economizer is switched off: then the controller's only analog
    output is read instead."""
    value = remote_value(c, "Economizer")
    if value is not None:
        return value
    outputs = [r for r in remotes(c) if r["type"].lower() == "analog output"]
    if len(outputs) == 1:
        try:
            return float(outputs[0].get("value", ""))
        except (TypeError, ValueError):
            return None
    return None


def is_waiting(zone: dict[str, Any], run_status: str | None = None) -> bool:
    """A zone is waiting when the controller says so, or when its own run status is 'Waiting'."""
    waiting = str(zone.get("waitingStatus") or "None").lower() not in ("none", "")
    run = str(run_status or zone.get("runStatus") or "").lower()
    return waiting or run == "waiting"


def as_list(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    return [value] if value else []


class PelicanEntity(CoordinatorEntity[PelicanCoordinator]):
    """One entity of one thermostat (zone)."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: PelicanCoordinator, serial: str, key: str | None = None) -> None:
        super().__init__(coordinator)
        self._serial = serial
        self._attr_unique_id = f"pelican_{serial}" + (f"_{key}" if key else "")
        self._attr_device_info = thermostat_device_info(coordinator, serial)

    @property
    def _d(self) -> dict[str, Any]:
        return self.coordinator.data.get(self._serial, {})

    @property
    def _controller_zone(self) -> dict[str, Any]:
        """This zone's entry in its zone controller's zone list (request, run and waiting status)."""
        serial = self._d.get("zoneController")
        controller = self.coordinator.controllers.get(serial, {}) if isinstance(serial, str) else {}
        for zone in as_list(controller.get("zones")):
            if isinstance(zone, dict) and zone.get("serialNo") == self._serial:
                return zone
        return {}

    @property
    def available(self) -> bool:
        return (
            super().available
            and self._serial in self.coordinator.data
            and self._d.get("statusDisplay") != "Unreachable"
        )


def thermostat_device_info(coordinator: PelicanCoordinator, serial: str) -> DeviceInfo:
    d = coordinator.data.get(serial, {})
    controller = d.get("zoneController")
    return DeviceInfo(
        identifiers={(DOMAIN, serial)},
        name=text(d.get("name")) or serial,
        manufacturer="Pelican Wireless",
        model=text(d.get("modelNo")) or None,
        sw_version=text(d.get("version")) or None,
        serial_number=serial,
        via_device_id=coordinator.controller_device_ids.get(controller) if isinstance(controller, str) else None,
    )


def controller_device_info(serial: str, c: dict[str, Any]) -> DeviceInfo:
    name = c.get("name") if isinstance(c.get("name"), str) and c.get("name") else serial
    version = c.get("version")
    return DeviceInfo(
        identifiers={(DOMAIN, serial)},
        name=f"{name} rooftop unit" if "rooftop" not in name.lower() else name,
        manufacturer="Pelican Wireless",
        model="Zone Controller",
        sw_version=version if isinstance(version, str) and version else None,
        serial_number=serial,
    )


class PelicanControllerEntity(CoordinatorEntity[PelicanCoordinator]):
    """One entity of one zone controller (the rooftop unit it runs)."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: PelicanCoordinator, serial: str, key: str) -> None:
        super().__init__(coordinator)
        self._serial = serial
        self._attr_unique_id = f"pelican_zc_{serial}_{key}"
        self._attr_device_info = controller_device_info(serial, self._c)

    @property
    def _c(self) -> dict[str, Any]:
        return self.coordinator.controllers.get(self._serial, {})

    @property
    def _zones(self) -> list[dict[str, Any]]:
        return [z for z in as_list(self._c.get("zones")) if isinstance(z, dict)]

    @property
    def available(self) -> bool:
        return super().available and bool(self._c)
