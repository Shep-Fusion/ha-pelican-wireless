"""Override all: change every thermostat at once, as if someone walked up to each one.

Applying pushes the chosen mode, setpoints, fan and keypad lock straight to every
thermostat. Nothing is booked: each thermostat's own schedule takes over again at its next
set time, exactly as after a change at the wall.

Shelter in place turns Outside Ventilation off on every thermostat (the same setting Pelican's
own Shelter-in-Place uses), which closes the outside air damper. While it is on, Home Assistant
turns it off again on any thermostat a schedule switches back on. Turning it off restores each
thermostat's own earlier setting; a thermostat that refuses is retried after each poll
until it takes its setting back, and shelter in place stays off meanwhile.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Callable

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .api import PelicanError
from .const import DOMAIN
from .schedule import ScheduleError, group_settings

_LOGGER = logging.getLogger(__name__)

DEFAULTS = {"system": "Heat", "heat": 68, "cool": 76, "fan": "Auto", "keypad": "Unchanged"}
VENTILATION = "outsideVentilation"


def clamp(d: dict[str, Any], values: dict[str, Any]) -> dict[str, Any]:
    """Keep setpoints inside the thermostat's own limits, which Pelican enforces anyway."""
    out = dict(values)
    for attr, lo, hi in (
        ("heatSetting", "minHeatSetting", "maxHeatSetting"),
        ("coolSetting", "minCoolSetting", "maxCoolSetting"),
    ):
        if attr not in out:
            continue
        for limit, pick in ((lo, max), (hi, min)):
            try:
                out[attr] = pick(int(out[attr]), int(float(d[limit])))
            except (KeyError, TypeError, ValueError):
                pass
    return out


class OverrideManager:
    """The Override all settings, the last push, and shelter in place."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, coordinator: Any) -> None:
        self.hass = hass
        self.entry = entry
        self.coordinator = coordinator
        self._store: Store[dict[str, Any]] = Store(hass, 1, f"{DOMAIN}.{entry.entry_id}.override")
        self.settings: dict[str, Any] = dict(DEFAULTS)
        self.last: dict[str, Any] | None = None  # {"at", "settings", "count", "errors"}
        # Shelter in place: None when off, else {"since", "previous": {serial: "On"/"Off"}}.
        self.shelter: dict[str, Any] | None = None
        # After shelter in place: thermostats whose ventilation setting couldn't be restored yet.
        self.restore: dict[str, str] = {}
        self.busy = False
        self._lock = asyncio.Lock()
        self._listeners: list[Callable[[], None]] = []

    # -- listeners -------------------------------------------------------------------------

    @callback
    def add_listener(self, cb: Callable[[], None]) -> CALLBACK_TYPE:
        self._listeners.append(cb)
        return lambda: self._listeners.remove(cb)

    @callback
    def _notify(self) -> None:
        for cb in list(self._listeners):
            cb()

    # -- state -----------------------------------------------------------------------------

    async def async_start(self) -> None:
        stored = await self._store.async_load() or {}
        self.settings = {**DEFAULTS, **stored.get("settings", {})}
        self.settings.pop("duration", None)
        self.last = stored.get("last")
        self.shelter = stored.get("shelter")
        self.restore = dict(stored.get("restore") or {})
        self.entry.async_on_unload(self.coordinator.async_add_listener(self._after_poll))

    async def _save(self) -> None:
        await self._store.async_save(
            {"settings": self.settings, "last": self.last, "shelter": self.shelter, "restore": self.restore}
        )

    async def async_set(self, key: str, value: Any) -> None:
        self.settings[key] = value
        await self._save()
        self._notify()

    # -- override all ----------------------------------------------------------------------

    def _values(self) -> dict[str, Any]:
        """The override settings in Pelican's spelling; only the setpoints the mode uses."""
        s = self.settings
        wanted = {"system": s["system"], "fan": s["fan"]}
        if s["system"] in ("Heat", "Auto"):
            wanted["heat"] = s["heat"]
        if s["system"] in ("Cool", "Auto"):
            wanted["cool"] = s["cool"]
        try:
            return group_settings(wanted, "Override all")
        except ScheduleError as err:
            raise HomeAssistantError(str(err)) from err

    async def async_apply(self) -> None:
        """Push the Override all settings to every thermostat now."""
        values = self._values()
        keypad = {"Locked": "Off", "Unlocked": "On"}.get(self.settings.get("keypad", "Unchanged"))
        async with self._lock:
            self.busy = True
            self._notify()
            data = self.coordinator.data or {}
            errors: dict[str, str] = {}
            try:
                for serial, d in data.items():
                    push = clamp(d, values)
                    if keypad:
                        push["frontKeypad"] = keypad
                    try:
                        await self.coordinator.api.set_attributes(serial, push)
                    except PelicanError as err:
                        errors[d.get("name") or serial] = str(err)
                self.last = {
                    "at": dt_util.now().isoformat(timespec="seconds"),
                    "settings": dict(self.settings),
                    "count": len(data) - len(errors),
                    "total": len(data),
                    "errors": errors,
                }
                await self._save()
                _LOGGER.info("Pelican override all: %s pushed to %d of %d thermostats", values, len(data) - len(errors), len(data))
            finally:
                self.busy = False
        self.coordinator.boost()
        await self.coordinator.async_request_refresh()
        self._notify()

    # -- shelter in place ------------------------------------------------------------------

    async def async_set_shelter(self, on: bool) -> None:
        async with self._lock:
            data = self.coordinator.data or {}
            api = self.coordinator.api
            failed: list[str] = []
            if on:
                self.restore = {}
                if self.shelter is None:
                    self.shelter = {
                        "since": dt_util.now().isoformat(timespec="seconds"),
                        "previous": {s: d.get(VENTILATION) or "On" for s, d in data.items()},
                    }
                for serial, d in data.items():
                    try:
                        await api.set_attributes(serial, {VENTILATION: "Off"})
                    except PelicanError as err:
                        failed.append(d.get("name") or serial)
                        _LOGGER.error("Shelter in place: %s refused: %s", d.get("name") or serial, err)
                _LOGGER.warning("Pelican shelter in place ON: outside ventilation off on %d thermostats", len(data) - len(failed))
            elif self.shelter is not None:
                # Off at once, even if a thermostat refuses: otherwise the next poll would close
                # outside air again everywhere. Refusals are retried after each poll instead.
                previous = self.shelter.get("previous", {})
                self.shelter = None
                self.restore = {s: previous.get(s, "On") for s in data}
                failed = await self._restore_ventilation()
                if failed:
                    _LOGGER.warning(
                        "Pelican shelter in place OFF; ventilation not restored yet on %s, retrying after each poll",
                        ", ".join(failed),
                    )
                else:
                    _LOGGER.warning("Pelican shelter in place OFF: outside ventilation restored")
            if self.shelter is not None:
                self.shelter["failed"] = failed
            await self._save()
        self.coordinator.boost()
        await self.coordinator.async_request_refresh()
        self._notify()

    async def _restore_ventilation(self) -> list[str]:
        """Give each thermostat in self.restore its earlier ventilation setting; names of those that refused."""
        data = self.coordinator.data or {}
        failed: list[str] = []
        for serial, value in list(self.restore.items()):
            name = (data.get(serial) or {}).get("name") or serial
            try:
                await self.coordinator.api.set_attributes(serial, {VENTILATION: value})
            except PelicanError as err:
                failed.append(name)
                _LOGGER.debug("Shelter in place: couldn't restore %s yet: %s", name, err)
                continue
            self.restore.pop(serial, None)
        return failed

    async def _retry_restore(self) -> None:
        async with self._lock:
            if self.shelter is not None or not self.restore:
                return
            failed = await self._restore_ventilation()
            if not failed:
                _LOGGER.info("Shelter in place: outside ventilation restored on every thermostat")
            await self._save()
        self._notify()

    @callback
    def _after_poll(self) -> None:
        """While sheltering, switch ventilation off again wherever a schedule turned it on.

        After sheltering, retry restoring ventilation on thermostats that refused.
        """
        if self._lock.locked():
            return
        if self.shelter is None:
            if self.restore:
                self.entry.async_create_background_task(self.hass, self._retry_restore(), f"{DOMAIN} shelter restore")
            return
        reopened = [s for s, d in (self.coordinator.data or {}).items() if str(d.get(VENTILATION, "Off")).lower() == "on"]
        if reopened:
            self.entry.async_create_background_task(self.hass, self._reclose(reopened), f"{DOMAIN} shelter")

    async def _reclose(self, serials: list[str]) -> None:
        async with self._lock:
            if self.shelter is None:
                return
            for serial in serials:
                try:
                    await self.coordinator.api.set_attributes(serial, {VENTILATION: "Off"})
                    _LOGGER.warning("Shelter in place: outside ventilation was back on at %s; turned it off again", serial)
                except PelicanError as err:
                    _LOGGER.error("Shelter in place: couldn't turn ventilation off at %s: %s", serial, err)
