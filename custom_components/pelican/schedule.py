"""Checking and converting schedule and event settings (no Home Assistant imports, so it is easy to test)."""

from __future__ import annotations

import re
from typing import Any

from .const import DAYS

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


def event_values(entry: dict[str, Any]) -> dict[str, Any]:
    """Requested event settings -> Pelican ThermostatEvent attributes (without date, times or id)."""
    out = normalize_entry({**entry, "time": entry.get("start", "00:00")})
    out.pop("minutes")
    return out


def event_mismatches(sent: dict[str, Any], got: dict[str, Any] | None) -> list[str]:
    """What Pelican's copy of an event got wrong compared with what was sent."""
    if got is None:
        return ["the event is not in Pelican's list"]
    problems = []
    for attr, want in sent.items():
        if attr in ("eventId", "title"):
            continue
        have = got.get(attr)
        if attr in ("startTime", "endTime"):
            try:
                same = parse_time(have) == parse_time(want)
            except ScheduleError:
                same = False
        else:
            same = str(have).strip().lower() == str(want).strip().lower()
        if not same:
            problems.append(f"{attr} is {have!r}, expected {want!r}")
    return problems
