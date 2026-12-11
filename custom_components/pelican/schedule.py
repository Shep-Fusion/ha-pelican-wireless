"""Planning writes to a thermostat's own Pelican schedule (no Home Assistant imports, so it is easy to test)."""

from __future__ import annotations

import re
from typing import Any

from .const import DAYS, MAX_SET_TIMES

DAY_GROUPS = {
    "daily": DAYS,
    "every day": DAYS,
    "weekdays": DAYS[1:6],
    "weekend": [DAYS[0], DAYS[6]],
}

# Service field -> Pelican ThermostatSchedule attribute.
FIELDS = {
    "system": "system",
    "heat": "heatSetting",
    "cool": "coolSetting",
    "fan": "fan",
    "keypad": "keypad",
}
CHOICES = {
    "system": {"auto": "Auto", "heat": "Heat", "cool": "Cool", "off": "Off"},
    "fan": {"auto": "Auto", "on": "On"},
    "keypad": {"on": "On", "off": "Off", "unlocked": "On", "locked": "Off"},
}


class ScheduleError(ValueError):
    """The requested schedule is not valid."""


def parse_time(value: Any) -> int:
    """'7:05', '07:05', '07:05:00' or '7:05 AM' -> minutes after midnight."""
    text = str(value).strip().upper()
    m = re.fullmatch(r"(\d{1,2}):(\d{2})(?::\d{2})?\s*(AM|PM)?", text)
    if not m:
        raise ScheduleError(f"Can't read the time {value!r}; use HH:MM (24-hour)")
    hour, minute, ampm = int(m.group(1)), int(m.group(2)), m.group(3)
    if ampm:
        if not 1 <= hour <= 12:
            raise ScheduleError(f"Can't read the time {value!r}")
        hour = hour % 12 + (12 if ampm == "PM" else 0)
    if hour > 23 or minute > 59:
        raise ScheduleError(f"Can't read the time {value!r}")
    return hour * 60 + minute


def fmt_time(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def expand_days(schedule: dict[str, list[dict[str, Any]]]) -> dict[str, list[dict[str, Any]]]:
    """{'weekdays': [...], 'Saturday': [...]} -> one entry list per day name. Named days win over groups."""
    out: dict[str, list[dict[str, Any]]] = {}
    named: dict[str, list[dict[str, Any]]] = {}
    for key, entries in schedule.items():
        k = str(key).strip().lower()
        if k in DAY_GROUPS:
            for day in DAY_GROUPS[k]:
                out[day] = entries
            continue
        day = next((d for d in DAYS if d.lower() == k or d.lower()[:3] == k), None)
        if day is None:
            raise ScheduleError(f"Unknown day {key!r}")
        named[day] = entries
    out.update(named)
    return out


def normalize_entry(entry: dict[str, Any]) -> dict[str, Any]:
    """One requested set time -> {'minutes': int, attr: value, ...} in Pelican's spelling."""
    if "time" not in entry:
        raise ScheduleError(f"Set time without a time: {entry}")
    out: dict[str, Any] = {"minutes": parse_time(entry["time"])}
    for field, attr in FIELDS.items():
        if entry.get(field) in (None, ""):
            continue
        value = entry[field]
        if field in CHOICES:
            key = str(value).strip().lower()
            if key not in CHOICES[field]:
                raise ScheduleError(f"{field} must be one of {', '.join(CHOICES[field].values())}")
            value = CHOICES[field][key]
        else:
            try:
                value = int(round(float(value)))
            except (TypeError, ValueError) as err:
                raise ScheduleError(f"{field} must be a number") from err
        out[attr] = value
    if out.get("system") is None:
        raise ScheduleError(f"Set time at {entry['time']} needs a system (Auto, Heat, Cool or Off)")
    heat, cool = out.get("heatSetting"), out.get("coolSetting")
    if heat is not None and cool is not None and cool - heat < 2:
        raise ScheduleError(f"At {entry['time']} the cool setting must be at least 2° above the heat setting")
    return out


def current_by_day(entries: list[dict[str, Any]]) -> dict[str, dict[int, dict[str, Any]]]:
    """Pelican's entries -> {day: {setTime: entry}}."""
    out: dict[str, dict[int, dict[str, Any]]] = {}
    for e in entries:
        day = next((d for d in DAYS if d.lower() == str(e.get("dayOfWeek", "")).strip().lower()), None)
        try:
            idx = int(str(e.get("setTime", "")).strip())
        except ValueError:
            continue
        if day:
            out.setdefault(day, {})[idx] = e
    return out


def index_base(entries: list[dict[str, Any]]) -> int:
    """Pelican numbers set times from 1 (per its docs); follow 0 if the thermostat already uses it."""
    idxs = [i for day in current_by_day(entries).values() for i in day]
    return 0 if idxs and min(idxs) == 0 else 1


def plan(current: list[dict[str, Any]], schedule: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """Operations that make the given days of the schedule match; other days are left alone.

    Each day's set times are sorted by time and written to indexes base, base+1, ...;
    indexes left over from a longer old day are deleted afterwards.
    """
    days = expand_days(schedule)
    base = index_base(current)
    existing = current_by_day(current)
    ops: list[dict[str, Any]] = []
    for day in DAYS:
        if day not in days:
            continue
        wanted = sorted((normalize_entry(e) for e in days[day]), key=lambda e: e["minutes"])
        if len(wanted) > MAX_SET_TIMES:
            raise ScheduleError(f"{day} has {len(wanted)} set times; Pelican allows {MAX_SET_TIMES}")
        if len({e["minutes"] for e in wanted}) < len(wanted):
            raise ScheduleError(f"{day} has two set times at the same time")
        for n, e in enumerate(wanted):
            values = {"startTime": fmt_time(e["minutes"])}
            values.update({k: v for k, v in e.items() if k != "minutes"})
            ops.append({"op": "set", "day": day, "set_time": base + n, "values": values})
        for idx in sorted(existing.get(day, {})):
            if idx >= base + len(wanted):
                ops.append({"op": "delete", "day": day, "set_time": idx})
    return ops


def summarize(entries: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Pelican's entries -> {day: [{time, system, heat, cool, fan, keypad}, ...]} sorted by time."""
    out: dict[str, list[dict[str, Any]]] = {}
    for day, by_idx in current_by_day(entries).items():
        rows = []
        for idx in sorted(by_idx):
            e = by_idx[idx]
            row: dict[str, Any] = {"set_time": idx, "time": e.get("startTime", "")}
            for field, attr in FIELDS.items():
                if e.get(attr) not in (None, ""):
                    row[field] = e[attr]
            rows.append(row)
        out[day] = rows
    return {d: out[d] for d in DAYS if d in out}


def mismatches(ops: list[dict[str, Any]], after: list[dict[str, Any]]) -> list[str]:
    """What the read-back schedule got wrong compared with the operations that were sent."""
    got = current_by_day(after)
    problems: list[str] = []
    for op in ops:
        entry = got.get(op["day"], {}).get(op["set_time"])
        where = f"{op['day']} set time {op['set_time']}"
        if op["op"] == "delete":
            if entry is not None:
                problems.append(f"{where} was not deleted")
            continue
        if entry is None:
            problems.append(f"{where} is missing")
            continue
        for attr, want in op["values"].items():
            have = entry.get(attr)
            if attr == "startTime":
                try:
                    same = parse_time(have) == parse_time(want)
                except ScheduleError:
                    same = False
            else:
                same = str(have).strip().lower() == str(want).strip().lower()
            if not same:
                problems.append(f"{where}: {attr} is {have!r}, expected {want!r}")
    return problems
