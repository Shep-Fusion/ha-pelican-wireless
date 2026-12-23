"""Schedule groups: Home Assistant schedule helpers pushed to Pelican shared schedules.

Each group (set up under the integration's Configure button) has a name, its thermostats,
a schedule helper and two sets of settings: occupied (inside the helper's blocks) and
unoccupied (outside them). Home Assistant turns the helper's week into a Pelican shared
schedule called "HA <group name>" and puts the group's thermostats on it, so Pelican runs
the schedule itself, even when Home Assistant is down.

Pelican can't read schedules back, so what was last written is kept in Home Assistant's
storage and only the days that changed are rewritten.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import logging
from typing import Any, Callable

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_call_later, async_track_state_change_event, async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .api import PelicanError
from .override import clamp
from .const import (
    CONF_FALLBACK,
    CONF_GROUPS,
    DAYS,
    DOMAIN,
    GROUP_CHECK_MINUTES,
    PELICAN_SCHEDULE_PREFIX,
)
from .schedule import (
    MAX_SET_TIMES,
    ScheduleError,
    describe_day,
    group_settings,
    set_time_value,
    settings_at,
    week_set_times,
)

_LOGGER = logging.getLogger(__name__)

STORE_VERSION = 1


async def read_week(hass: HomeAssistant, entity_id: str) -> dict[str, list[dict[str, Any]]]:
    """A schedule helper's week, as the group sync and the group form both read it."""
    if hass.states.get(entity_id) is None:
        raise ScheduleError(f"The schedule helper {entity_id} doesn't exist")
    try:
        resp = await hass.services.async_call(
            "schedule", "get_schedule", {"entity_id": entity_id}, blocking=True, return_response=True
        )
    except HomeAssistantError as err:
        raise ScheduleError(f"Couldn't read the schedule helper {entity_id}: {err}") from err
    week = (resp or {}).get(entity_id)
    if not isinstance(week, dict) or not all(isinstance(b, list) for b in week.values()):
        raise ScheduleError(f"Couldn't read the schedule helper {entity_id}")
    return week


def pelican_schedule_name(group: dict[str, Any]) -> str:
    return f"{PELICAN_SCHEDULE_PREFIX}{group['name']}".strip()


class GroupManager:
    """Keeps every group's Pelican shared schedule in step with its Home Assistant schedule helper."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, coordinator: Any) -> None:
        self.hass = hass
        self.entry = entry
        self.coordinator = coordinator
        self._store: Store[dict[str, Any]] = Store(hass, STORE_VERSION, f"{DOMAIN}.{entry.entry_id}.groups")
        self.pushed: dict[str, dict[str, Any]] = {}  # group id -> what was last written to Pelican
        self.status: dict[str, dict[str, Any]] = {}  # group id -> {"state", "error", "last_push", ...}
        self._lock = asyncio.Lock()
        self._unsubs: list[CALLBACK_TYPE] = []
        self._pending: CALLBACK_TYPE | None = None
        self._listeners: list[Callable[[], None]] = []

    @property
    def groups(self) -> list[dict[str, Any]]:
        return list(self.entry.options.get(CONF_GROUPS, []))

    @property
    def fallback(self) -> str:
        return str(self.entry.options.get(CONF_FALLBACK, "") or "").strip()

    def group(self, gid: str) -> dict[str, Any] | None:
        return next((g for g in self.groups if g["id"] == gid), None)

    # -- listeners for entities ------------------------------------------------------------

    @callback
    def add_listener(self, cb: Callable[[], None]) -> CALLBACK_TYPE:
        self._listeners.append(cb)
        return lambda: self._listeners.remove(cb)

    @callback
    def _notify(self) -> None:
        for cb in list(self._listeners):
            cb()

    # -- lifecycle -------------------------------------------------------------------------

    async def async_start(self) -> None:
        stored = await self._store.async_load() or {}
        self.pushed = stored.get("groups", {})
        helpers = [g["schedule_entity"] for g in self.groups if g.get("schedule_entity")]
        if helpers:
            self._unsubs.append(async_track_state_change_event(self.hass, helpers, self._helper_changed))
        self._unsubs.append(
            async_track_time_interval(self.hass, self._interval, timedelta(minutes=GROUP_CHECK_MINUTES))
        )
        self.entry.async_create_background_task(self.hass, self.async_sync_all(), f"{DOMAIN} group sync")

    @callback
    def async_stop(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        if self._pending:
            self._pending()
            self._pending = None

    @callback
    def _helper_changed(self, event: Event) -> None:
        # A helper's state also changes at every block boundary; the sync skips groups whose
        # week is unchanged, so this costs nothing but a local read. Wait a little, so a burst
        # of edits in the schedule editor is pushed once.
        if self._pending:
            self._pending()
        self._pending = async_call_later(self.hass, 20, self._run_pending)

    @callback
    def _run_pending(self, _now: datetime) -> None:
        self._pending = None
        self.entry.async_create_background_task(self.hass, self.async_sync_all(), f"{DOMAIN} group sync")

    async def _interval(self, _now: datetime) -> None:
        await self.async_sync_all()

    async def _save(self) -> None:
        await self._store.async_save({"groups": self.pushed})

    # -- syncing ---------------------------------------------------------------------------

    async def async_sync_all(self, force: bool = False) -> None:
        async with self._lock:
            for group in self.groups:
                await self._sync_group(group, force)
            await self._remove_deleted_groups()
        self._notify()

    async def async_sync_group(self, gid: str, force: bool = True) -> None:
        group = self.group(gid)
        if group is None:
            return
        async with self._lock:
            await self._sync_group(group, force)
        self._notify()

    async def _read_week(self, entity_id: str) -> dict[str, list[dict[str, Any]]]:
        return await read_week(self.hass, entity_id)

    def _plan(self, group: dict[str, Any], week: dict[str, list[dict[str, Any]]]) -> dict[str, list[dict[str, Any]]]:
        occupied = group_settings(group.get("occupied", {}), "Occupied settings")
        unoccupied = group_settings(group.get("unoccupied", {}), "Unoccupied settings")
        return week_set_times(week, occupied, unoccupied)

    def _members(self, group: dict[str, Any]) -> list[str]:
        data = self.coordinator.data or {}
        return [s for s in group.get("thermostats", []) if s in data]

    async def _sync_group(self, group: dict[str, Any], force: bool) -> None:
        """Sync one group; no error, expected or not, leaves it stuck at Pushing or stops the others."""
        status = self.status.setdefault(group["id"], {})
        try:
            await self._sync_group_inner(group, force, status)
        except Exception as err:  # noqa: BLE001
            status.update(state="Error", error=f"Unexpected error: {err}")
            _LOGGER.exception("Pelican group %s: sync failed", group.get("name"))

    async def _sync_group_inner(self, group: dict[str, Any], force: bool, status: dict[str, Any]) -> None:
        gid = group["id"]
        entity_id = group.get("schedule_entity")
        if not entity_id:
            status.update(state="No schedule helper", error=None)
            return
        try:
            days = self._plan(group, await self._read_week(entity_id))
        except ScheduleError as err:
            status.update(state="Error", error=str(err))
            _LOGGER.warning("Pelican group %s: %s", group["name"], err)
            return

        name = pelican_schedule_name(group)
        members = self._members(group)
        emergency = getattr(self.coordinator, "emergency", None)
        if emergency is not None:
            # A shutdown holds these thermostats off with their schedule off: leave them alone
            # until it ends (pushing the schedule would switch it back on).
            held = emergency.held_serials()
            members = [s for s in members if s not in held]
        prev = self.pushed.get(gid) or {}
        same_schedule = prev.get("pelican") == name
        data = self.coordinator.data or {}
        known_zones = set(prev.get("zones", [])) if same_schedule else set()

        def on_other_schedule(serial: str) -> bool:
            # A thermostat whose schedule name this poll didn't include is not treated as moved off
            # the group's schedule if Home Assistant already put it there (that would overwrite a
            # manual change); one it never placed is placed.
            current = data[serial].get("scheduleName")
            if not isinstance(current, str):
                return serial not in known_zones
            return current != name or str(data[serial].get("schedule", "On")).lower() == "off"

        off_schedule = [s for s in members if on_other_schedule(s)]
        # Removed means taken out of the group, not missing from this poll's data (a thermostat
        # Pelican left out of one answer must not be moved off its schedule).
        configured = set(group.get("thermostats", []))
        removed = [s for s in prev.get("zones", []) if s not in configured]
        # Thermostats that refused their settings or schedule (or missed them): retried until they take.
        pending = [s for s in prev.get("pending", []) if s in configured]
        # Old schedules of this group (it was renamed) still to delete once nothing uses them.
        cleanup = [n for n in prev.get("cleanup", []) if n and n != name]
        if prev.get("pelican") and not same_schedule and prev["pelican"] not in cleanup:
            cleanup.append(prev["pelican"])
        # Days whose last write was cut short (an error, or Home Assistant stopping): how many set
        # times may be on them in Pelican. Saved before each day is written.
        incomplete = dict((prev.get("incomplete") or {}).get(name) or {})
        # What schedule `name` holds, day by day. A schedule new to this group starts empty.
        if same_schedule:
            written_days: dict[str, Any] = dict(prev.get("days") or {})
        else:
            # A schedule new to this group starts empty, unless a deleted group's record shows it
            # already holds a week (a name reused): then that is what's there.
            reused = next(
                (r for g, r in self.pushed.items() if g != gid and r.get("pelican") == name and g not in {x["id"] for x in self.groups}),
                None,
            )
            written_days = dict(reused.get("days") or {}) if reused else {d: [] for d in DAYS}
        day_writes = [d for d in DAYS if force or d in incomplete or written_days.get(d) != days[d]]
        if not day_writes and not off_schedule and not removed and not pending and not cleanup:
            status.update(state="In sync", error=None, last_push=prev.get("last_push"))
            status["plan"] = {d: describe_day(t) for d, t in days.items()}
            return

        api = self.coordinator.api
        today = DAYS[(dt_util.now().weekday() + 1) % 7]

        def record(**changes: Any) -> dict[str, Any]:
            """The group's record as it stands; always under the schedule name being written."""
            rec = {
                "pelican": name,
                "days": written_days,
                "zones": sorted(set(prev.get("zones", [])) | set(members)),
                "last_push": prev.get("last_push"),
            }
            if pending:
                rec["pending"] = sorted(set(pending))
            if cleanup:
                rec["cleanup"] = list(cleanup)
            if incomplete:
                rec["incomplete"] = {name: dict(incomplete)}
            rec.update(changes)
            return {k: v for k, v in rec.items() if v not in (None, [], {})} | {"pelican": name, "days": written_days}

        if day_writes:
            status.update(state="Pushing", error=None)
            self._notify()
        try:
            for day in day_writes:
                old = written_days.get(day)
                if force or old is None:
                    left_over = MAX_SET_TIMES  # what's in Pelican for this day isn't known
                else:
                    left_over = max(len(old), incomplete.get(day, 0))
                # Noted and saved before writing: if Pelican stops partway, or Home Assistant stops,
                # the next sync knows this day may hold anything up to this many set times, and
                # writes it again whatever the helper says by then.
                incomplete[day] = max(left_over, len(days[day]), incomplete.get(day, 0))
                written_days.pop(day, None)
                if today == day:
                    pending = sorted(set(pending) | set(members))  # today's settings follow the day
                self.pushed[gid] = record()
                await self._save()
                for n, st in enumerate(days[day], start=1):
                    value = set_time_value(st)
                    if n == 1:
                        value = "scheduleRepeat:Weekly;" + value
                    await api.set_raw("SharedSchedule", f"name:{name};dayOfWeek:{day};setTime:{n};", value)
                # Remove set times left over from a longer earlier version of this day.
                for n in range(len(days[day]) + 1, left_over + 1):
                    await api.set_raw("SharedSchedule", f"name:{name};dayOfWeek:{day};setTime:{n};", "delete:Yes;")
                written_days[day] = days[day]
                incomplete.pop(day, None)
        except PelicanError as err:
            status.update(state="Error", error=f"Pelican refused part of the push: {err}")
            _LOGGER.warning("Pelican group %s: push failed: %s", group["name"], err)
            # Keep what is known to be written, and which days were cut short, so the next sync
            # finishes them (old set times included) instead of losing track of them.
            self.pushed[gid] = record()
            await self._save()
            return

        # Put the group's thermostats on the schedule. Pelican doesn't apply a schedule's current
        # settings when a thermostat joins it (only at the next set time), so apply them directly too.
        # Thermostats one by one: one that refuses (say it's offline) is reported and retried at
        # the next sync, without writing the week again.
        refused: dict[str, str] = {}
        now_settings = settings_at(days[today], _minute_now())
        apply_to = set(off_schedule) | set(pending)
        for serial in members:
            values: dict[str, Any] = {}
            if serial in off_schedule or (serial in pending and data[serial].get("scheduleName") != name):
                values["schedule"] = name
            if serial in apply_to:
                values.update(now_settings)
            if values:
                try:
                    await api.set_attributes(serial, clamp(data.get(serial, {}), values))
                except (PelicanError, ValueError) as err:
                    refused[serial] = str(err)
        # A pending thermostat missing from this poll stays pending.
        still_pending = sorted({s for s in pending if s not in members} | {s for s in refused if s in configured})

        # Group members missing from this poll's data stay in the record (they weren't removed).
        missing = [z for z in prev.get("zones", []) if z in configured and z not in members]
        not_moved: list[str] = []
        for serial in removed:
            if not self.fallback or self._claimed_by_other(serial, gid):
                continue
            try:
                await api.set_attributes(serial, {"schedule": self.fallback})
            except PelicanError as err:
                refused[serial] = str(err)
                not_moved.append(serial)  # kept in the record, so the next sync tries again

        # The group's old schedule (renamed group) goes once every member is confirmed on the new
        # one on a poll, every thermostat taken out is confirmed off it, and no other thermostat
        # or group uses it.
        all_moved = all(s in data and data[s].get("scheduleName") == name and s not in refused for s in configured)
        other_names = {pelican_schedule_name(g) for g in self.groups if g["id"] != gid}
        for old_name in list(cleanup):
            if old_name in other_names:
                cleanup.remove(old_name)  # another group writes that schedule now: not ours to delete
                continue
            removed_still_on = [
                s for s in removed
                if not self._claimed_by_other(s, gid)
                and (s in not_moved or s not in data or data[s].get("scheduleName") == old_name)
            ]
            if not all_moved or removed_still_on or any(d.get("scheduleName") == old_name for d in data.values()):
                continue
            try:
                await api.set_raw("SharedSchedule", f"name:{old_name};", "scheduleDelete:Yes;")
                cleanup.remove(old_name)
            except PelicanError as err:
                _LOGGER.warning("Pelican group %s: couldn't delete its old schedule %s: %s", group["name"], old_name, err)

        pending = still_pending
        stamp = dt_util.now().isoformat(timespec="seconds") if day_writes or off_schedule else prev.get("last_push")
        # Removed thermostats stay in the record while the old schedule may still hold them.
        keep_removed = [s for s in removed if s in not_moved or (cleanup and not self._claimed_by_other(s, gid))]
        self.pushed[gid] = record(zones=sorted(set(members + not_moved + missing + keep_removed)), last_push=stamp)
        await self._save()
        waiting = [s for s in still_pending if s not in refused]
        if refused or waiting:
            names = {s: self._display(data, s) for s in set(refused) | set(waiting)}
            parts = [f"{names[s]}: {e}" for s, e in refused.items()]
            parts += [f"{names[s]}: missing from Pelican's last answer" for s in waiting]
            status.update(state="Partly in sync", error="Retrying at the next sync: " + "; ".join(parts), last_push=stamp)
            _LOGGER.warning("Pelican group %s: %s", group["name"], status["error"])
        else:
            status.update(state="In sync", error=None, last_push=stamp)
        status["plan"] = {d: describe_day(t) for d, t in days.items()}
        _LOGGER.info(
            "Pelican group %s: pushed %s to schedule %s for %d thermostats",
            group["name"], ", ".join(day_writes) or "no day changes", name, len(members),
        )
        await self.coordinator.async_request_refresh()

    @staticmethod
    def _display(data: dict[str, Any], serial: str) -> str:
        name = (data.get(serial) or {}).get("name")
        return name.strip() if isinstance(name, str) and name.strip() else serial

    def _claimed_by_other(self, serial: str, gid: str | None) -> bool:
        """The thermostat is in another current group, which decides its schedule now."""
        return any(serial in g.get("thermostats", []) for g in self.groups if g["id"] != gid)

    async def _delete_pelican_schedule(self, name: str, leftover_zones: list[str]) -> list[str]:
        """Delete a schedule Home Assistant made, once no thermostat is left on it.

        Thermostats now in a current group are left to that group. Returns the leftover zones
        still to deal with (a failed move to the fallback schedule raises).
        """
        if not name or not name.startswith(PELICAN_SCHEDULE_PREFIX.strip()):
            return []  # never a nameless or non-Home Assistant schedule
        if name in {pelican_schedule_name(g) for g in self.groups}:
            return []  # a current group writes this schedule now
        data = self.coordinator.data or {}
        leftover = [s for s in leftover_zones if not self._claimed_by_other(s, None)]
        still_on = [s for s, d in data.items() if d.get("scheduleName") == name and s not in leftover]
        for serial in leftover:
            if self.fallback:
                await self.coordinator.api.set_attributes(serial, {"schedule": self.fallback})
                still_on = [s for s in still_on if s != serial]
            else:
                still_on.append(serial)
        if still_on:
            _LOGGER.info("Pelican schedule %s is still used by %d thermostats; keeping it", name, len(still_on))
            return still_on
        await self.coordinator.api.set_raw("SharedSchedule", f"name:{name};", "scheduleDelete:Yes;")
        return []

    async def _remove_deleted_groups(self) -> None:
        current = {g["id"] for g in self.groups}
        for gid in [g for g in self.pushed if g not in current]:
            prev = self.pushed[gid]
            try:
                left = await self._delete_pelican_schedule(prev.get("pelican", ""), prev.get("zones", []))
                for old_name in prev.get("cleanup", []):  # earlier names, if it was renamed
                    await self._delete_pelican_schedule(old_name, [])
            except PelicanError as err:
                _LOGGER.warning("Pelican: couldn't clean up the schedule of a deleted group: %s", err)
                # Thermostats another group has taken since are that group's now.
                prev["zones"] = [s for s in prev.get("zones", []) if not self._claimed_by_other(s, None)]
                await self._save()
                continue
            if left and self.fallback:
                # The group's own thermostats are moved; the schedule is deleted once nothing else uses it.
                if prev.get("zones"):
                    prev["zones"] = []
                    await self._save()
                continue
            self.pushed.pop(gid)
            self.status.pop(gid, None)
            await self._save()


def _minute_now() -> int:
    now = dt_util.now()
    return now.hour * 60 + now.minute
