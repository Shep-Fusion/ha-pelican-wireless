"""Checking and converting schedule and event settings (no Home Assistant imports, so it is easy to test)."""

from __future__ import annotations

import math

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


# Setpoints accepted anywhere (°F); each thermostat's own, narrower limits apply on top.
SETPOINT_MIN = 40
SETPOINT_MAX = 99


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
                number = float(value)
            except (TypeError, ValueError) as err:
                raise ScheduleError(f"{field} must be a number") from err
            if not math.isfinite(number) or not SETPOINT_MIN <= number <= SETPOINT_MAX:
                raise ScheduleError(f"{field} must be between {SETPOINT_MIN} and {SETPOINT_MAX}°")
            value = int(round(number))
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


# ---------------------------------------------------------------------------
# Schedule groups: a Home Assistant schedule helper's weekly blocks -> Pelican set times.

MAX_SET_TIMES = 12  # Pelican allows up to 12 set times a day
HA_DAYS = ["sunday", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday"]  # same order as DAYS


def group_settings(settings: dict[str, Any], label: str) -> dict[str, Any]:
    """{'system': 'Auto', 'heat': 68, 'cool': 74, 'fan': 'Auto'} -> Pelican attributes, checked."""
    try:
        out = normalize_entry({**settings, "time": "00:00"})
    except ScheduleError as err:
        raise ScheduleError(f"{label}: {err}") from err
    out.pop("minutes")
    out.pop("keypad", None)
    return out


def _block_minutes(value: Any) -> int:
    """A block's from/to: a time object (from the schedule helper; time.max is 24:00) or text."""
    if hasattr(value, "hour") and hasattr(value, "minute"):
        if (value.hour, value.minute) == (23, 59) and getattr(value, "second", 0) == 59:
            return 24 * 60
        return value.hour * 60 + value.minute
    text = str(value).strip()
    if text.startswith("24:00"):
        return 24 * 60
    return parse_time(text)


def day_set_times(
    blocks: list[dict[str, Any]], occupied: dict[str, Any], unoccupied: dict[str, Any]
) -> list[dict[str, Any]]:
    """One day's schedule-helper blocks -> Pelican set times [{'minutes', attr: value}], in order.

    A block starts the occupied settings (a block's own data, such as heat: 70, overrides them for
    that block) and its end starts the unoccupied settings. Every day starts with a set time at
    midnight, so each day stands on its own whatever the day before did.
    """
    spans = []
    for b in blocks:
        start, end = _block_minutes(b.get("from")), _block_minutes(b.get("to"))
        if end <= start:
            raise ScheduleError(f"A block from {b.get('from')} to {b.get('to')} ends before it starts")
        data = b.get("data") or {}
        settings = group_settings({**_plain(occupied), **_plain(data)}, f"Block {b.get('from')}–{b.get('to')}") if data else occupied
        spans.append((start, end, settings))
    spans.sort(key=lambda s: s[0])
    points: list[tuple[int, dict[str, Any]]] = []

    def add(minute: int, settings: dict[str, Any]) -> None:
        if points and points[-1][0] == minute:
            points[-1] = (minute, settings)
        elif not points or points[-1][1] != settings:
            points.append((minute, settings))

    if not spans or spans[0][0] > 0:
        add(0, unoccupied)
    for i, (start, end, settings) in enumerate(spans):
        if points and start < points[-1][0]:
            raise ScheduleError("Two blocks overlap")
        add(start, settings)
        next_start = spans[i + 1][0] if i + 1 < len(spans) else None
        if end < 24 * 60 and next_start != end:
            add(end, unoccupied)
    if len(points) > MAX_SET_TIMES:
        raise ScheduleError(
            f"{len(points)} changes in one day; Pelican allows {MAX_SET_TIMES} (each block adds 2 and every day starts with one at midnight: at most 5 blocks a day, 6 if one starts at midnight)"
        )
    return [{"minutes": m, **s} for m, s in points]


def _plain(settings: dict[str, Any]) -> dict[str, Any]:
    """Pelican attribute names back to field names, so block data and group settings can be merged."""
    reverse = {v: k for k, v in FIELDS.items()}
    return {reverse.get(k, k): v for k, v in settings.items() if reverse.get(k, k) in FIELDS}


def week_set_times(
    week: dict[str, list[dict[str, Any]]], occupied: dict[str, Any], unoccupied: dict[str, Any]
) -> dict[str, list[dict[str, Any]]]:
    """A schedule helper's week ({'monday': [blocks], ...}) -> {Pelican day name: set times}."""
    out = {}
    for ha_day, day in zip(HA_DAYS, DAYS):
        try:
            out[day] = day_set_times(week.get(ha_day) or [], occupied, unoccupied)
        except ScheduleError as err:
            raise ScheduleError(f"{day}: {err}") from err
    return out


def settings_at(set_times: list[dict[str, Any]], minute: int) -> dict[str, Any]:
    """The settings in force at a minute of the day."""
    current = set_times[0]
    for st in set_times:
        if st["minutes"] <= minute:
            current = st
    return {k: v for k, v in current.items() if k != "minutes"}


def set_time_value(st: dict[str, Any]) -> str:
    """One set time as Pelican's value string: 'startTime:07:00;system:Auto;heatSetting:68;...'."""
    parts = [f"startTime:{fmt_time(st['minutes'])}"]
    parts += [f"{k}:{v}" for k, v in st.items() if k != "minutes"]
    return "".join(p + ";" for p in parts)


def describe_day(set_times: list[dict[str, Any]]) -> str:
    """'00:00 Off · 07:00 Auto 68–74 · 17:30 Off' for status attributes."""
    out = []
    for st in set_times:
        text = f"{fmt_time(st['minutes'])} {st.get('system', '')}"
        if st.get("system") in ("Auto",) and "heatSetting" in st and "coolSetting" in st:
            text += f" {st['heatSetting']}–{st['coolSetting']}"
        elif st.get("system") == "Heat" and "heatSetting" in st:
            text += f" {st['heatSetting']}"
        elif st.get("system") == "Cool" and "coolSetting" in st:
            text += f" {st['coolSetting']}"
        out.append(text)
    return " · ".join(out)
