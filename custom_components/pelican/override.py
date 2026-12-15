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


def text(value: Any) -> str:
    """A field Pelican normally returns as text; anything else as ''."""
    return value if isinstance(value, str) else ""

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
        # After shelter in place: thermostats whose earlier setting was never known (left off).
        self.unknown_originals: list[str] = []
        self._notice = ""  # the shelter notification last shown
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
        if self.shelter is not None:
            # Before v0.5.6 "failed" was a list of names, and unknown settings were saved as "On".
            if not isinstance(self.shelter.get("failed"), dict):
                self.shelter["failed"] = {}
            self.shelter.setdefault("previous", {})
            self.shelter.setdefault("unknown", [])
        self.restore = dict(stored.get("restore") or {})
        self.unknown_originals = list(stored.get("unknown_originals") or [])
        self.entry.async_on_unload(self.coordinator.async_add_listener(self._after_poll))

    async def _save(self) -> None:
        await self._store.async_save(
            {
                "settings": self.settings,
                "last": self.last,
                "shelter": self.shelter,
                "restore": self.restore,
                "unknown_originals": self.unknown_originals,
            }
        )

    async def async_set(self, key: str, value: Any) -> None:
        self.settings[key] = value
        await self._save()
        self._notify()

    # -- override all ----------------------------------------------------------------------

    def _values(self, s: dict[str, Any]) -> dict[str, Any]:
        """The override settings in Pelican's spelling; only the setpoints the mode uses."""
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
        settings = dict(self.settings)  # what is sent is what the summary reports, even if edited meanwhile
        values = self._values(settings)
        keypad = {"Locked": "Off", "Unlocked": "On"}.get(settings.get("keypad", "Unchanged"))
        async with self._lock:
            self.busy = True
            self._notify()
            data = dict(self.coordinator.data or {})
            errors: dict[str, dict[str, str]] = {}  # by serial: two thermostats can share a name
            try:
                for serial, d in data.items():
                    push = clamp(d, values)
                    if keypad:
                        push["frontKeypad"] = keypad
                    try:
                        await self.coordinator.api.set_attributes(serial, push)
                    except PelicanError as err:
                        errors[serial] = {"name": d.get("name") or serial, "error": str(err)}
                self.last = {
                    "at": dt_util.now().isoformat(timespec="seconds"),
                    "settings": settings,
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
    #
    # Stored: self.shelter while on: {"since", "previous": {serial: "On"/"Off"}, "unknown": [serials
    # whose setting wasn't known], "failed": {serial: name}}; self.restore after it: {serial:
    # setting still to put back}; self.unknown_originals: serials whose earlier setting was never
    # known, so they are left as they are for someone to check. Originals are saved before any
    # thermostat is touched, and are kept by serial, whatever a later poll leaves out.

    def zone_report(self) -> dict[str, list[str]]:
        """Each thermostat's outside air as last polled: closed, open, unknown or unreachable (names)."""
        data = self.coordinator.data or {}
        report: dict[str, list[str]] = {"closed": [], "open": [], "unknown": [], "unreachable": []}
        for serial, d in data.items():
            name = d.get("name") or serial
            if d.get("statusDisplay") == "Unreachable":
                report["unreachable"].append(name)
                continue
            value = text(d.get(VENTILATION)).lower()
            report["closed" if value == "off" else "open" if value == "on" else "unknown"].append(name)
        covered = set((self.shelter or {}).get("previous", {})) | set((self.shelter or {}).get("unknown", []))
        report["unknown"] += sorted(s for s in covered if s not in data)  # left out of the last poll
        return report

    def _name(self, serial: str) -> str:
        return ((self.coordinator.data or {}).get(serial) or {}).get("name") or serial

    def _record_originals(self, serials: list[str]) -> bool:
        """Note the current ventilation of thermostats the shelter doesn't know yet; True if any were added."""
        sh = self.shelter
        if sh is None:
            return False
        data = self.coordinator.data or {}
        previous, unknown = sh.setdefault("previous", {}), set(sh.get("unknown", []))
        added = False
        for serial in serials:
            if serial in previous or serial in unknown:
                continue  # the original from when shelter started is kept
            if serial in self.restore:
                previous[serial] = self.restore.pop(serial)  # still waiting to be restored: that's the original
            elif (value := text((data.get(serial) or {}).get(VENTILATION))) in ("On", "Off"):
                previous[serial] = value
            else:
                unknown.add(serial)  # never guessed: it won't be switched on afterwards
            added = True
        sh["unknown"] = sorted(unknown)
        return added

    async def async_set_shelter(self, on: bool) -> None:
        async with self._lock:
            if on:
                await self._shelter_on()
            elif self.shelter is not None:
                await self._shelter_off()
        self.coordinator.boost()
        await self.coordinator.async_request_refresh()
        self._notify()
        self._update_notice()

    async def _shelter_on(self) -> None:
        data = dict(self.coordinator.data or {})
        if self.shelter is None:
            self.shelter = {"since": dt_util.now().isoformat(timespec="seconds"), "previous": {}, "unknown": [], "failed": {}}
        self._record_originals(list(data))
        self.unknown_originals = []  # from an earlier shelter; this one notes its own
        # Restores still pending for thermostats this poll left out are originals too.
        for serial, value in list(self.restore.items()):
            self.shelter["previous"].setdefault(serial, value)
        self.restore = {}
        await self._save()  # before touching any thermostat
        failed: dict[str, str] = {}
        try:
            for serial in data:
                try:
                    await self.coordinator.api.set_attributes(serial, {VENTILATION: "Off"})
                except PelicanError as err:
                    failed[serial] = self._name(serial)
                    _LOGGER.error("Shelter in place: %s refused: %s", self._name(serial), err)
        finally:
            self.shelter["failed"] = failed
            await self._save()
        _LOGGER.warning("Pelican shelter in place ON: outside ventilation off on %d of %d thermostats", len(data) - len(failed), len(data))

    async def _shelter_off(self) -> None:
        # Off at once, even if a thermostat refuses: otherwise the next poll would close outside
        # air again everywhere. What's left to restore is saved first and retried after each poll.
        sh = self.shelter or {}
        self.restore = {**self.restore, **sh.get("previous", {})}
        self.unknown_originals = sorted(set(self.unknown_originals) | set(sh.get("unknown", [])))
        self.shelter = None
        await self._save()
        failed = await self._restore_ventilation()
        if failed:
            _LOGGER.warning(
                "Pelican shelter in place OFF; ventilation not restored yet on %s, retrying after each poll",
                ", ".join(failed),
            )
        else:
            _LOGGER.warning("Pelican shelter in place OFF: outside ventilation restored")
        if self.unknown_originals:
            _LOGGER.warning(
                "Pelican shelter in place: the earlier ventilation setting of %s was unknown, so it was left off; check it",
                ", ".join(self._name(s) for s in self.unknown_originals),
            )

    async def _restore_ventilation(self) -> list[str]:
        """Give each thermostat in self.restore its earlier setting; names of those that refused. Saves progress."""
        failed: list[str] = []
        try:
            for serial, value in list(self.restore.items()):
                try:
                    await self.coordinator.api.set_attributes(serial, {VENTILATION: value})
                except PelicanError as err:
                    failed.append(self._name(serial))
                    _LOGGER.debug("Shelter in place: couldn't restore %s yet: %s", self._name(serial), err)
                    continue
                self.restore.pop(serial, None)
        finally:
            await self._save()
        return failed

    async def _retry_restore(self) -> None:
        async with self._lock:
            if self.shelter is not None or not self.restore:
                return
            if not await self._restore_ventilation():
                _LOGGER.info("Shelter in place: outside ventilation restored on every thermostat")
        self._notify()
        self._update_notice()

    @callback
    def _after_poll(self) -> None:
        """While sheltering, close outside air again wherever it's open (a schedule, someone at the
        wall, a new thermostat); afterwards, retry restores that were refused. Every poll also
        refreshes what the shelter switch shows."""
        self._notify()
        self._update_notice()
        if self._lock.locked():
            return
        if self.shelter is None:
            if self.restore:
                self.entry.async_create_background_task(self.hass, self._retry_restore(), f"{DOMAIN} shelter restore")
            return
        data = self.coordinator.data or {}
        sh = self.shelter
        todo = [
            s for s, d in data.items()
            if text(d.get(VENTILATION)).lower() == "on"
            or s in sh.get("failed", {})
            or (s not in sh.get("previous", {}) and s not in sh.get("unknown", []))
        ]
        if todo:
            self.entry.async_create_background_task(self.hass, self._reclose(todo), f"{DOMAIN} shelter")

    async def _reclose(self, serials: list[str]) -> None:
        async with self._lock:
            if self.shelter is None:
                return
            if self._record_originals(serials):
                await self._save()  # before closing a thermostat the shelter didn't know
            failed = self.shelter.setdefault("failed", {})
            for serial in serials:
                try:
                    await self.coordinator.api.set_attributes(serial, {VENTILATION: "Off"})
                except PelicanError as err:
                    failed[serial] = self._name(serial)
                    _LOGGER.error("Shelter in place: couldn't close outside air at %s: %s", self._name(serial), err)
                    continue
                failed.pop(serial, None)
                _LOGGER.warning("Shelter in place: outside air was open at %s; closed it again", self._name(serial))
            await self._save()
        self.coordinator.boost()
        self._notify()
        self._update_notice()

    @callback
    def _update_notice(self) -> None:
        """A Home Assistant notification whenever shelter in place can't be confirmed, or a restore is pending."""
        if self.hass is None:
            return
        lines: list[str] = []
        if self.shelter is not None:
            report = self.zone_report()
            refused = sorted(self.shelter.get("failed", {}).values())
            for label, names in (
                ("Outside air still open", report["open"]),
                ("Refused to close", refused),
                ("Unreachable (setting can't be confirmed)", report["unreachable"]),
                ("Ventilation setting unknown", report["unknown"]),
            ):
                if names:
                    lines.append(f"- **{label}:** {', '.join(sorted(set(names)))}")
            title = "Shelter in place: not confirmed everywhere"
        else:
            if self.restore:
                lines.append(f"- **Not restored yet (retrying):** {', '.join(sorted(self._name(s) for s in self.restore))}")
            if self.unknown_originals:
                lines.append(
                    "- **Earlier setting unknown, left off; check these:** "
                    + ", ".join(sorted(self._name(s) for s in self.unknown_originals))
                )
            title = "Shelter in place: ventilation not fully restored"
        message = "\n".join(lines)
        if message == self._notice:
            return
        self._notice = message
        from homeassistant.components import persistent_notification  # noqa: PLC0415

        if message:
            persistent_notification.async_create(self.hass, message, title, f"{DOMAIN}_{self.entry.entry_id}_shelter")
        else:
            persistent_notification.async_dismiss(self.hass, f"{DOMAIN}_{self.entry.entry_id}_shelter")
