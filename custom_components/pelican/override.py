"""Override all: one set of settings applied to every thermostat for a while.

Applying sets every thermostat directly (so it takes effect within a poll) and also books a
Pelican one-time event per thermostat from a few minutes later until the chosen end, so the thermostats' schedules
don't undo the override in the meantime and Pelican ends it on time by itself. Pelican events
can't cross midnight, so a longer override is booked as two events.

When an event ends, Pelican puts each thermostat back on its own schedule's current settings by
itself; ending early cuts the events short, since deleting a running event leaves the
thermostat on the event's settings.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import logging
from typing import Any, Callable

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_point_in_time
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .api import PelicanError
from .const import DOMAIN, OVERRIDE_DURATIONS, OVERRIDE_EVENT_PREFIX
from .schedule import ScheduleError, fmt_time, group_settings, parse_time

_LOGGER = logging.getLogger(__name__)

# Pelican ignores an event that starts within moments of being booked, so the events start a few
# minutes later; the direct change covers the gap.
EVENT_LEAD_MINUTES = 5
# Ending early: today's events are cut to end this many minutes from now.
END_LEAD_MINUTES = 2

DEFAULTS = {"system": "Heat", "heat": 68, "cool": 76, "fan": "Auto", "duration": "2 hours", "keypad": "Unchanged"}


def override_end(start: datetime, duration: str) -> datetime:
    """When an override started at `start` with a duration choice ends (local time)."""
    if duration == "Until midnight":
        return (start + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    hours = OVERRIDE_DURATIONS[duration]
    return (start + timedelta(hours=hours)).replace(second=0, microsecond=0)


def event_spans(start: datetime, end: datetime) -> list[tuple[datetime, int, int]]:
    """Split [start, end) into same-day pieces: [(day, start minute, end minute)].

    Pelican's last minute of a day is 23:59, so a piece that runs to midnight ends there.
    """
    spans = []
    cursor = start.replace(second=0, microsecond=0)
    while cursor < end:
        midnight = (cursor + timedelta(days=1)).replace(hour=0, minute=0)
        stop = min(end, midnight)
        start_min = cursor.hour * 60 + cursor.minute
        stop_min = 24 * 60 - 1 if stop == midnight else stop.hour * 60 + stop.minute
        if stop_min > start_min:
            spans.append((cursor.replace(hour=0, minute=0), start_min, stop_min))
        cursor = stop
    return spans


class OverrideManager:
    """The Override all settings, and the override that is running, if any."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, coordinator: Any, groups: Any) -> None:
        self.hass = hass
        self.entry = entry
        self.coordinator = coordinator
        self.groups = groups
        self._store: Store[dict[str, Any]] = Store(hass, 1, f"{DOMAIN}.{entry.entry_id}.override")
        self.settings: dict[str, Any] = dict(DEFAULTS)
        self.active: dict[str, Any] | None = None  # {"start", "end", "settings", "events", "errors"}
        self.last_error: str | None = None
        self.busy = False
        self._lock = asyncio.Lock()
        self._listeners: list[Callable[[], None]] = []
        self._end_timer: CALLBACK_TYPE | None = None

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

    @property
    def is_active(self) -> bool:
        return self.active is not None and dt_util.now() < dt_util.parse_datetime(self.active["end"])

    @property
    def end(self) -> datetime | None:
        return dt_util.parse_datetime(self.active["end"]) if self.active else None

    async def async_start(self) -> None:
        stored = await self._store.async_load() or {}
        self.settings = {**DEFAULTS, **stored.get("settings", {})}
        self.active = stored.get("active")
        self.groups.override_active = lambda: self.is_active
        if self.active:
            if self.is_active:
                self._schedule_end()
            else:
                self.entry.async_create_background_task(self.hass, self.async_finish(), f"{DOMAIN} override end")

    @callback
    def async_stop(self) -> None:
        if self._end_timer:
            self._end_timer()
            self._end_timer = None

    async def _save(self) -> None:
        await self._store.async_save({"settings": self.settings, "active": self.active})

    async def async_set(self, key: str, value: Any) -> None:
        self.settings[key] = value
        await self._save()
        self._notify()

    @callback
    def _schedule_end(self) -> None:
        if self._end_timer:
            self._end_timer()
        end = self.end
        if end is not None:
            self._end_timer = async_track_point_in_time(self.hass, self._on_end, end)

    async def _on_end(self, _now: datetime) -> None:
        self._end_timer = None
        await self.async_finish()

    # -- actions ---------------------------------------------------------------------------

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
        """Apply the Override all settings to every thermostat until the chosen end."""
        values = self._values()
        keypad = {"Locked": "Off", "Unlocked": "On"}.get(self.settings.get("keypad", "Unchanged"))
        async with self._lock:
            self.busy = True
            self._notify()
            try:
                if self.active:
                    # The new events replace the old ones, so deleting is enough here.
                    await self._delete_events([e["event"]["eventId"] for e in self.active.get("events", [])])
                start = dt_util.now().replace(second=0, microsecond=0)
                end = override_end(start, self.settings["duration"])
                api = self.coordinator.api
                serials = list(self.coordinator.data or {})
                errors: dict[str, str] = {}
                events: list[dict[str, Any]] = []
                from .groups import _clamp  # noqa: PLC0415 - shared helper

                for serial in serials:
                    d = (self.coordinator.data or {}).get(serial, {})
                    zone = _clamp(d, values)
                    direct = dict(zone)
                    if keypad:
                        direct["frontKeypad"] = keypad
                    try:
                        await api.set_attributes(serial, direct)
                    except PelicanError as err:
                        errors[serial] = str(err)
                        continue
                    for day, a, b in event_spans(start + timedelta(minutes=EVENT_LEAD_MINUTES), end):
                        eid = f"{OVERRIDE_EVENT_PREFIX}{serial}-{day:%Y%m%d}-{a // 60:02d}{a % 60:02d}"
                        event = {
                            "eventId": eid,
                            "title": "Override all (Home Assistant)",
                            "startDate": day.date().isoformat(),
                            "startTime": fmt_time(a),
                            "endTime": fmt_time(b),
                            **zone,
                            "keypad": keypad or d.get("frontKeypad") or "On",
                        }
                        try:
                            await api.set_event(serial, event)
                            events.append({"serial": serial, "event": event})
                        except PelicanError as err:
                            errors[serial] = str(err)
                self.active = {
                    "start": start.isoformat(),
                    "end": end.isoformat(),
                    "settings": dict(self.settings),
                    "events": events,
                    "errors": errors,
                }
                self.last_error = (
                    f"Pelican refused {len(errors)} of {len(serials)} thermostats" if errors else None
                )
                await self._save()
                self._schedule_end()
                _LOGGER.info("Pelican override all: %s until %s (%d thermostats)", values, end, len(serials))
            finally:
                self.busy = False
        self.coordinator.boost()
        await self.coordinator.async_request_refresh()
        self._notify()

    async def async_cancel(self) -> None:
        """End the override now."""
        await self.async_finish(cancelled=True)

    async def async_finish(self, cancelled: bool = False) -> None:
        async with self._lock:
            if self._end_timer:
                self._end_timer()
                self._end_timer = None
            active, self.active = self.active, None
            if active and cancelled:
                await self._end_events(active.get("events", []))
            await self._save()
        self.coordinator.boost()
        await self.coordinator.async_request_refresh()
        self._notify()

    async def _delete_events(self, ids: list[str]) -> None:
        for eid in ids:
            try:
                await self.coordinator.api.delete_event(eid)
            except PelicanError as err:
                _LOGGER.warning("Pelican override all: couldn't delete event %s: %s", eid, err)

    async def _end_events(self, events: list[dict[str, Any]]) -> None:
        """End the override's events in a couple of minutes.

        Pelican puts a thermostat back on its schedule when an event ends, but not when a running
        event is deleted (the thermostat keeps the event's settings). So today's events are cut
        short instead, and only events on later days are deleted.
        """
        now = dt_util.now()
        soon = now.hour * 60 + now.minute + END_LEAD_MINUTES
        for item in events:
            event = dict(item["event"])
            day = event["startDate"]
            if day > now.date().isoformat():
                await self._delete_events([event["eventId"]])
                continue
            if day < now.date().isoformat():
                continue
            start, end = parse_time(event["startTime"]), parse_time(event["endTime"])
            new_end = min(max(soon, start + 1), 24 * 60 - 1)
            if new_end >= end:
                continue
            event["endTime"] = fmt_time(new_end)
            try:
                await self.coordinator.api.set_event(item["serial"], event)
            except PelicanError as err:
                _LOGGER.warning("Pelican override all: couldn't end event %s: %s", event["eventId"], err)
