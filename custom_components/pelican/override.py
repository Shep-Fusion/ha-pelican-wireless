"""Override all: change every thermostat at once, as if someone walked up to each one.

Applying pushes the chosen mode, setpoints, fan and keypad lock straight to every
thermostat. Nothing is booked: each thermostat's own schedule takes over again at its next
set time, exactly as after a change at the wall.

Shelter in place turns Outside Ventilation off on every thermostat (the same setting Pelican's
own Shelter-in-Place uses) and the economizer off on every zone controller, which closes the
outside air damper whatever the rooftop unit is doing (free cooling included). While it is on, Home Assistant
turns it off again on any thermostat a schedule switches back on. Turning it off restores each
thermostat's own earlier setting; a thermostat that refuses is retried after each poll
until it takes its setting back, and shelter in place stays off meanwhile.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
from typing import Any, Callable

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .api import PelicanConnectionError, PelicanError
from .const import DOMAIN
from .emergency import add_activation
from .schedule import ScheduleError, group_settings

_LOGGER = logging.getLogger(__name__)


def text(value: Any) -> str:
    """A field Pelican normally returns as text; anything else as ''."""
    return value if isinstance(value, str) else ""


def display_name(d: dict[str, Any] | None, serial: str) -> str:
    """A thermostat's name if it is text, else its serial number."""
    return text((d or {}).get("name")).strip() or serial


DEFAULTS = {"system": "Heat", "heat": 68, "cool": 76, "fan": "Auto", "keypad": "Unchanged"}
VENTILATION = "outsideVentilation"


AUTO_MIN_GAP = 2  # Pelican's minimum gap between the heat and cool settings


class LimitError(ValueError):
    """The settings can't be fitted inside this thermostat's own limits."""


def _limit(d: dict[str, Any], key: str) -> int | None:
    """A thermostat's limit as a whole number; missing, malformed or non-finite ones are ignored."""
    try:
        value = float(d[key])
    except (KeyError, TypeError, ValueError):
        return None
    return int(value) if math.isfinite(value) else None


def clamp(d: dict[str, Any], values: dict[str, Any]) -> dict[str, Any]:
    """Keep setpoints inside the thermostat's own limits, which Pelican enforces anyway.

    When both setpoints are sent, the gap between them is checked again after the limits are
    applied (a heat minimum can push heat up to the cool setting): the cool setting moves up,
    or failing that the heat setting down, and LimitError if neither fits.
    """
    out = dict(values)
    bounds: dict[str, tuple[int | None, int | None]] = {}
    for attr, lo, hi in (
        ("heatSetting", "minHeatSetting", "maxHeatSetting"),
        ("coolSetting", "minCoolSetting", "maxCoolSetting"),
    ):
        low, high = _limit(d, lo), _limit(d, hi)
        bounds[attr] = (low, high)
        if attr not in out:
            continue
        value = int(out[attr])
        if low is not None:
            value = max(value, low)
        if high is not None:
            value = min(value, high)
        out[attr] = value
    if "heatSetting" in out and "coolSetting" in out and out["coolSetting"] - out["heatSetting"] < AUTO_MIN_GAP:
        heat, cool = out["heatSetting"], out["coolSetting"]
        cool_max = bounds["coolSetting"][1]
        heat_min = bounds["heatSetting"][0]
        if cool_max is None or heat + AUTO_MIN_GAP <= cool_max:
            out["coolSetting"] = heat + AUTO_MIN_GAP
        elif heat_min is None or cool - AUTO_MIN_GAP >= heat_min:
            out["heatSetting"] = cool - AUTO_MIN_GAP
        else:
            raise LimitError(
                f"heat {heat}° and cool {cool}° can't be {AUTO_MIN_GAP}° apart within this thermostat's limits"
            )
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
        # When saving the shelter record last failed (None: saved fine).
        self.storage_error: str | None = None
        # When every thermostat last reported outside ventilation off on a fresh poll while sheltering.
        self.confirmed_at: str | None = None
        # After shelter in place: zone controllers whose economizer is still to be switched back on.
        self.restore_economizer: dict[str, str] = {}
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
            self.shelter.setdefault("previous", {})
            self.shelter.setdefault("unknown", [])
            self.shelter.setdefault("closing", [])
            self.shelter.setdefault("economizer", {})
            self.shelter.setdefault("economizer_failed", {})
            if not isinstance(self.shelter.get("failed"), dict):
                # Saved before v0.5.6, which recorded an unknown setting as "On": an "On" there may
                # be a guess, so it isn't restored; it's reported for someone to check instead.
                self.shelter["failed"] = {}
                guessed = [s for s, v in self.shelter["previous"].items() if v == "On"]
                for serial in guessed:
                    self.shelter["previous"].pop(serial)
                self.shelter["unknown"] = sorted(set(self.shelter["unknown"]) | set(guessed))
        self.restore = dict(stored.get("restore") or {})
        self.unknown_originals = list(stored.get("unknown_originals") or [])
        self.restore_economizer = dict(stored.get("restore_economizer") or {})
        self.entry.async_on_unload(self.coordinator.async_add_listener(self._after_poll))

    def _stored(self) -> dict[str, Any]:
        return {
            "settings": self.settings,
            "last": self.last,
            "shelter": self.shelter,
            "restore": self.restore,
            "unknown_originals": self.unknown_originals,
            "restore_economizer": self.restore_economizer,
        }

    async def _save(self, verify: bool = False) -> None:
        """Save. With verify (shelter in place records), read it back: Home Assistant only logs a
        failed write, so a full disk would otherwise go unnoticed until a restart lost the record."""
        data = self._stored()
        await self._store.async_save(data)
        if not verify:
            return
        try:
            ok = await self._store.async_load() == json.loads(json.dumps(data))
        except Exception as err:  # noqa: BLE001 - any failure to read back means not saved
            _LOGGER.debug("Shelter in place: reading the saved record back failed: %s", err)
            ok = False
        if ok != (self.storage_error is None):
            self.storage_error = None if ok else dt_util.now().isoformat(timespec="seconds")
            if not ok:
                _LOGGER.error(
                    "Shelter in place: couldn't save its record to disk; if Home Assistant restarts, "
                    "each thermostat's earlier ventilation setting may be lost"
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
                    try:
                        push = clamp(d, values)
                        if keypad:
                            push["frontKeypad"] = keypad
                        await self.coordinator.api.set_attributes(serial, push)
                    except (PelicanError, LimitError) as err:
                        errors[serial] = {"name": display_name(d, serial), "error": str(err)}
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

    def zone_report(self) -> dict[str, Any]:
        """Each thermostat's outside air as last polled: closed, open, unknown or unreachable (names).

        After a failed poll every thermostat counts as unknown: an old reading confirms nothing.
        """
        data = self.coordinator.data or {}
        fresh = bool(getattr(self.coordinator, "last_update_success", True))
        report: dict[str, Any] = {"closed": [], "open": [], "unknown": [], "unreachable": [], "fresh": fresh}
        for serial, d in data.items():
            name = display_name(d, serial)
            if not fresh:
                report["unknown"].append(name)
            elif text(d.get("statusDisplay")) == "Unreachable":
                report["unreachable"].append(name)
            else:
                value = text(d.get(VENTILATION)).lower()
                report["closed" if value == "off" else "open" if value == "on" else "unknown"].append(name)
        sh = self.shelter or {}
        covered = set(sh.get("previous", {})) | set(sh.get("unknown", [])) | set(sh.get("closing", []))
        report["unknown"] += sorted(s for s in covered if s not in data)  # left out of the last poll
        return report

    def confirmed(self) -> bool:
        """Shelter in place is on and a fresh poll shows outside ventilation off on every thermostat,
        with nothing refused or still being closed. Never with no thermostats or after a failed poll."""
        sh = self.shelter
        if sh is None or sh.get("failed") or sh.get("closing"):
            return False
        report = self.zone_report()
        econ = self.economizer_report()
        return bool(
            report["fresh"] and report["closed"] and not (report["open"] or report["unknown"] or report["unreachable"])
            and not (econ["on"] or econ["unknown"] or sh.get("economizer_failed"))
        )

    def outside_air_closed(self) -> bool:
        """Shelter in place is on, and on a fresh poll every thermostat that answers has outside
        ventilation off and every zone controller has its economizer off, with nothing refused or
        still being closed. Unlike confirmed(), a thermostat that is offline (and so can't open
        anything) doesn't hold this back."""
        sh = self.shelter
        if sh is None or sh.get("failed") or sh.get("economizer_failed"):
            return False
        if sh.get("closing") and set(sh["closing"]) - set(sh.get("tried_unreachable", [])):
            return False
        report = self.zone_report()
        econ = self.economizer_report()
        return bool(
            report["fresh"] and report["closed"] and not (report["open"] or report["unknown"])
            and not (econ["on"] or econ["unknown"])
        )

    def _name(self, serial: str) -> str:
        return display_name((self.coordinator.data or {}).get(serial), serial)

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

    async def async_set_shelter(self, on: bool, activation: dict[str, Any] | None = None) -> None:
        async with self._lock:
            if on:
                await self._shelter_on(activation)
            elif self.shelter is not None:
                await self._shelter_off()
        self.coordinator.boost()
        await self.coordinator.async_request_refresh()
        self._notify()
        self._update_notice()

    async def _close(self, serials: list[str]) -> int:
        """Close outside air on each thermostat; how many Pelican accepted. The list is saved first
        as "closing", and each is taken off only once Pelican accepts it, so an interruption (a
        restart, a cancelled task, Pelican not answering) leaves the rest to be closed after the
        next good poll. The first connection failure ends the pass: with the network down every
        other thermostat would only wait out its own timeout, holding up shelter off for minutes."""
        sh = self.shelter
        assert sh is not None
        sh["closing"] = sorted(set(sh.get("closing", [])) | set(serials))
        await self._save(verify=True)  # before touching any thermostat
        failed = sh.setdefault("failed", {})
        data = self.coordinator.data or {}
        tried = set(sh.get("tried_unreachable", []))
        accepted = 0
        try:
            for serial in serials:
                if text((data.get(serial) or {}).get("statusDisplay")) == "Unreachable":
                    tried.add(serial)  # tried once; again only once it's reachable
                try:
                    await self.coordinator.api.set_attributes(serial, {VENTILATION: "Off"})
                except PelicanConnectionError as err:
                    sh["not_reached"] = True
                    _LOGGER.warning(
                        "Shelter in place: Pelican didn't answer (%s); the rest will be closed after the next good poll", err
                    )
                    break
                except PelicanError as err:
                    failed[serial] = self._name(serial)
                    _LOGGER.error("Shelter in place: couldn't close outside air at %s: %s", self._name(serial), err)
                    continue
                accepted += 1
                sh["not_reached"] = False
                failed.pop(serial, None)
                sh["closing"] = [s for s in sh["closing"] if s != serial]
        finally:
            sh["tried_unreachable"] = sorted(tried)
            await self._save(verify=True)
        return accepted

    async def _shelter_on(self, activation: dict[str, Any] | None = None) -> None:
        data = dict(self.coordinator.data or {})
        if self.shelter is None:
            self.shelter = {
                "since": dt_util.now().isoformat(timespec="seconds"),
                "previous": {}, "unknown": [], "failed": {}, "closing": [],
                "economizer": {}, "economizer_failed": {},
            }
            self.confirmed_at = None
        add_activation(self.shelter, activation)
        self._record_originals(list(data))
        self.unknown_originals = []  # from an earlier shelter; this one notes its own
        # Restores still pending for thermostats this poll left out are originals too.
        for serial, value in list(self.restore.items()):
            self.shelter["previous"].setdefault(serial, value)
        self.restore = {}
        self.shelter["failed"] = {}
        self.shelter["tried_unreachable"] = []
        await self._close(list(data))
        await self._close_economizers(list(self._controllers()))
        if not data:
            _LOGGER.error("Pelican shelter in place ON, but no thermostats were in the last poll: nothing was closed yet")
        _LOGGER.warning(
            "Pelican shelter in place ON: outside ventilation off on %d of %d thermostats",
            len(set(data) - set(self.shelter["failed"]) - set(self.shelter["closing"])), len(data),
        )

    async def _shelter_off(self) -> None:
        # Off at once, even if a thermostat refuses: otherwise the next poll would close outside
        # air again everywhere. What's left to restore is saved first and retried after each poll.
        sh = self.shelter or {}
        self.restore = {**self.restore, **sh.get("previous", {})}
        self.restore_economizer = {
            **self.restore_economizer, **{s: v for s, v in (sh.get("economizer") or {}).items() if v == "On"}
        }
        self.unknown_originals = sorted(set(self.unknown_originals) | set(sh.get("unknown", [])))
        self.shelter = None
        self.confirmed_at = None
        await self._save(verify=True)
        failed = await self._restore_ventilation()
        failed += await self._restore_economizers()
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

    # -- the economizer (outside air damper on each zone controller) -------------------------

    def _controllers(self) -> dict[str, dict[str, Any]]:
        controllers = getattr(self.coordinator, "controllers", None)
        return controllers if isinstance(controllers, dict) else {}

    def _controller_name(self, serial: str) -> str:
        return display_name(self._controllers().get(serial), serial)

    def economizer_report(self) -> dict[str, list[str]]:
        """Each zone controller's economizer setting as last polled (names)."""
        out: dict[str, list[str]] = {"off": [], "on": [], "unknown": []}
        for serial, c in self._controllers().items():
            value = text(c.get("economizer")).lower()
            out["off" if value == "off" else "on" if value == "on" else "unknown"].append(self._controller_name(serial))
        return {k: sorted(v) for k, v in out.items()}

    async def _close_economizers(self, serials: list[str]) -> int:
        """Switch the economizer off on each zone controller, its earlier setting saved first."""
        sh = self.shelter
        assert sh is not None
        previous = sh.setdefault("economizer", {})
        failed = sh.setdefault("economizer_failed", {})
        controllers = self._controllers()
        for serial in serials:
            if serial not in previous:
                if serial in self.restore_economizer:
                    previous[serial] = self.restore_economizer.pop(serial)
                else:
                    value = text((controllers.get(serial) or {}).get("economizer"))
                    previous[serial] = value if value in ("On", "Off") else ""
        await self._save(verify=True)
        accepted = 0
        try:
            for serial in serials:
                try:
                    await self.coordinator.api.set_controller(serial, {"economizer": "Off"})
                except PelicanConnectionError as err:
                    _LOGGER.warning("Shelter in place: Pelican didn't answer closing the economizer (%s); retrying", err)
                    break
                except PelicanError as err:
                    failed[serial] = self._controller_name(serial)
                    _LOGGER.error("Shelter in place: couldn't switch the economizer off at %s: %s", self._controller_name(serial), err)
                    continue
                failed.pop(serial, None)
                accepted += 1
        finally:
            await self._save(verify=True)
        return accepted

    async def _restore_economizers(self) -> list[str]:
        """Switch back on the economizers that were on before shelter in place; names of those that refused."""
        left: list[str] = []
        try:
            for serial, value in list(self.restore_economizer.items()):
                try:
                    await self.coordinator.api.set_controller(serial, {"economizer": value})
                except PelicanConnectionError:
                    left += [self._controller_name(s) for s in self.restore_economizer]
                    break
                except PelicanError as err:
                    left.append(self._controller_name(serial))
                    _LOGGER.debug("Shelter in place: couldn't restore the economizer at %s yet: %s", serial, err)
                    continue
                self.restore_economizer.pop(serial, None)
        finally:
            await self._save(verify=True)
        return left

    async def _restore_ventilation(self) -> list[str]:
        """Give each thermostat in self.restore its earlier setting; names of those that refused. Saves progress."""
        failed: list[str] = []
        try:
            for serial, value in list(self.restore.items()):
                try:
                    await self.coordinator.api.set_attributes(serial, {VENTILATION: value})
                except PelicanConnectionError as err:
                    failed += [self._name(s) for s in self.restore]
                    _LOGGER.debug("Shelter in place: Pelican didn't answer, restoring later: %s", err)
                    break
                except PelicanError as err:
                    failed.append(self._name(serial))
                    _LOGGER.debug("Shelter in place: couldn't restore %s yet: %s", self._name(serial), err)
                    continue
                self.restore.pop(serial, None)
        finally:
            await self._save(verify=True)
        return failed

    async def _retry_restore(self) -> None:
        async with self._lock:
            if self.shelter is not None or not (self.restore or self.restore_economizer):
                return
            if not (await self._restore_ventilation() + await self._restore_economizers()):
                _LOGGER.info("Shelter in place: outside ventilation restored on every thermostat")
        self._notify()
        self._update_notice()

    @callback
    def _after_poll(self) -> None:
        """While sheltering, close outside air again wherever it's open (a schedule, someone at the
        wall, a new thermostat) or where closing was cut short; afterwards, retry restores that were
        refused. Every poll also refreshes what the shelter switch shows."""
        try:
            if self.confirmed():
                self.confirmed_at = dt_util.now().isoformat(timespec="seconds")
            self._notify()
            self._update_notice()
        except Exception:  # noqa: BLE001 - reporting must never stop the closing below
            _LOGGER.exception("Shelter in place: couldn't update its status")
        if self._lock.locked() or not getattr(self.coordinator, "last_update_success", True):
            return  # nothing to act on after a failed poll: its readings are old
        if self.shelter is None:
            if self.restore or self.restore_economizer:
                self.entry.async_create_background_task(self.hass, self._retry_restore(), f"{DOMAIN} shelter restore")
            return
        data = self.coordinator.data or {}
        sh = self.shelter
        # An unreachable thermostat is tried once, then left until it answers again: its reported
        # setting is the last one Pelican heard, so retrying every poll would only repeat the write.
        unreachable = {s for s, d in data.items() if text(d.get("statusDisplay")) == "Unreachable"}
        tried = [s for s in sh.get("tried_unreachable", []) if s in unreachable]
        if tried != sh.get("tried_unreachable", []):
            sh["tried_unreachable"] = tried
        todo = [
            s for s, d in data.items()
            if s not in tried
            and (
                text(d.get(VENTILATION)).lower() == "on"
                or s in sh.get("failed", {})
                or s in sh.get("closing", [])
                or (s not in sh.get("previous", {}) and s not in sh.get("unknown", []))
            )
        ]
        controllers = self._controllers()
        econ = [
            s for s, c in controllers.items()
            if text(c.get("economizer")).lower() == "on" or s in sh.get("economizer_failed", {})
            or s not in sh.get("economizer", {})
        ]
        if todo or econ:
            self.entry.async_create_background_task(self.hass, self._reclose(todo, econ), f"{DOMAIN} shelter")

    async def _reclose(self, serials: list[str], economizers: list[str] | None = None) -> None:
        async with self._lock:
            if self.shelter is None:
                return
            accepted = 0
            if serials:
                self._record_originals(serials)  # saved by _close before any write
                accepted = await self._close(serials)
            if economizers:
                accepted += await self._close_economizers(economizers)
        if accepted:
            self.coordinator.boost()
        self._notify()
        self._update_notice()

    def _notice_lines(self) -> tuple[str, list[str]]:
        lines: list[str] = []
        if self.storage_error:
            lines.append(
                f"- **Couldn't save the shelter record to Home Assistant's storage** (since {self.storage_error}). "
                "Outside air is still closed, but if Home Assistant restarts now the earlier ventilation "
                "settings may be lost; check the disk."
            )
        if self.shelter is not None:
            report = self.zone_report()
            if not report["fresh"]:
                lines.append("- **Pelican didn't answer the last poll:** no thermostat can be confirmed right now.")
            elif not report["closed"] and not report["unknown"] and not report["open"] and not report["unreachable"]:
                lines.append("- **No thermostats reported:** nothing can be confirmed.")
            refused = sorted((self.shelter.get("failed") or {}).values())
            not_reached = (
                [self._name(s) for s in self.shelter.get("closing", [])] if self.shelter.get("not_reached") else []
            )
            econ = self.economizer_report()
            for label, names in (
                ("Economizer still on", econ["on"]),
                ("Economizer refused to switch off", sorted((self.shelter.get("economizer_failed") or {}).values())),
                ("Not reached yet (Pelican didn't answer; retried after the next good poll)", not_reached),
                ("Outside air still open", report["open"]),
                ("Refused to close", refused),
                ("Unreachable (setting can't be confirmed)", report["unreachable"]),
                ("Ventilation setting unknown", report["unknown"] if report["fresh"] else []),
            ):
                if names:
                    lines.append(f"- **{label}:** {', '.join(sorted(set(names)))}")
            return "Shelter in place: not confirmed everywhere", lines
        if self.restore:
            lines.append(f"- **Not restored yet (retrying):** {', '.join(sorted(self._name(s) for s in self.restore))}")
        if self.restore_economizer:
            lines.append(
                "- **Economizer not switched back on yet (retrying):** "
                + ", ".join(sorted(self._controller_name(s) for s in self.restore_economizer))
            )
        if self.unknown_originals:
            lines.append(
                "- **Earlier setting unknown, left off; check these:** "
                + ", ".join(sorted(self._name(s) for s in self.unknown_originals))
            )
        return "Shelter in place: ventilation not fully restored", lines

    @callback
    def _update_notice(self) -> None:
        """A Home Assistant notification whenever shelter in place can't be confirmed, its record
        couldn't be saved, or a restore is pending; removed once all is well."""
        title, lines = self._notice_lines()
        message = "\n".join(lines)
        if message == self._notice:
            return
        self._notice = message
        if self.hass is None:
            return
        from homeassistant.components import persistent_notification  # noqa: PLC0415

        if message:
            persistent_notification.async_create(self.hass, message, title, f"{DOMAIN}_{self.entry.entry_id}_shelter")
        else:
            persistent_notification.async_dismiss(self.hass, f"{DOMAIN}_{self.entry.entry_id}_shelter")
