"""Tests for checking schedule and event settings (fake data only)."""

from __future__ import annotations

import pytest

from custom_components.pelican.schedule import ScheduleError, event_mismatches, event_values, parse_time


def test_parse_time():
    assert parse_time("7:05") == 425
    assert parse_time("07:05:00") == 425
    assert parse_time("5:00 PM") == 1020
    assert parse_time("12:00 AM") == 0
    with pytest.raises(ScheduleError):
        parse_time("25:00")


def test_event_values():
    assert event_values({"system": "auto", "heat": 68.4, "cool": 76, "fan": None}) == {
        "system": "Auto", "heatSetting": 68, "coolSetting": 76}
    for bad in ({"system": "Warm"}, {}, {"system": "Auto", "heat": 70, "cool": 71}, {"system": "Heat", "fan": "fast"}):
        with pytest.raises(ScheduleError):
            event_values(bad)


def test_event_mismatches():
    sent = {"eventId": "x", "title": "t", "startTime": "07:30:00", "endTime": "17:00:00", "system": "Auto", "heatSetting": 68}
    got = {"eventId": "x", "startTime": "7:30", "endTime": "17:00:00", "system": "auto", "heatSetting": "68"}
    assert event_mismatches(sent, got) == []
    assert event_mismatches(sent, None) == ["the event is not in Pelican's list"]
    assert event_mismatches(sent, {**got, "endTime": "16:00:00"}) == ["endTime is '16:00:00', expected '17:00:00'"]


from custom_components.pelican.schedule import (  # noqa: E402
    day_set_times,
    describe_day,
    group_settings,
    set_time_value,
    settings_at,
    week_set_times,
)

OCC = group_settings({"system": "Auto", "heat": 68, "cool": 74, "fan": "Auto"}, "occupied")
UNOCC = group_settings({"system": "Off", "heat": 55, "cool": 90, "fan": "Auto"}, "unoccupied")


def test_day_set_times_blocks():
    times = day_set_times(
        [{"from": "07:00:00", "to": "12:00:00"}, {"from": "12:00:00", "to": "17:30:00", "data": {"heat": 70}}],
        OCC,
        UNOCC,
    )
    assert [t["minutes"] for t in times] == [0, 420, 720, 1050]
    assert times[0]["system"] == "Off"
    assert times[1]["heatSetting"] == 68
    assert times[2]["heatSetting"] == 70 and times[2]["coolSetting"] == 74
    assert times[3] == {"minutes": 1050, **UNOCC}
    assert describe_day(times) == "00:00 Off · 07:00 Auto 68–74 · 12:00 Auto 70–74 · 17:30 Off"
    assert settings_at(times, 600) == OCC
    assert set_time_value(times[1]) == "startTime:07:00;system:Auto;heatSetting:68;coolSetting:74;fan:Auto;"


def test_day_set_times_edges():
    assert day_set_times([], OCC, UNOCC) == [{"minutes": 0, **UNOCC}]
    assert day_set_times([{"from": "00:00:00", "to": "24:00:00"}], OCC, UNOCC) == [{"minutes": 0, **OCC}]
    # back-to-back blocks with the same settings merge
    assert len(day_set_times([{"from": "08:00", "to": "10:00"}, {"from": "10:00", "to": "12:00"}], OCC, UNOCC)) == 3
    with pytest.raises(ScheduleError):
        day_set_times([{"from": f"{h:02d}:00", "to": f"{h:02d}:30"} for h in range(1, 8)], OCC, UNOCC)
    with pytest.raises(ScheduleError):
        day_set_times([{"from": "08:00", "to": "10:00"}, {"from": "09:00", "to": "11:00"}], OCC, UNOCC)


def test_week_set_times():
    week = week_set_times({"monday": [{"from": "07:00:00", "to": "17:00:00"}]}, OCC, UNOCC)
    assert list(week) == ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]
    assert len(week["Monday"]) == 3 and len(week["Sunday"]) == 1
    with pytest.raises(ScheduleError):
        group_settings({"system": "Sideways"}, "occupied")


def test_block_time_objects():
    from datetime import time

    times = day_set_times([{"from": time(7, 0), "to": time.max}], OCC, UNOCC)
    assert [t["minutes"] for t in times] == [0, 420]
