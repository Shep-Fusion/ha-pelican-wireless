"""Tests for planning writes to a thermostat's own schedule (fake data only)."""

from __future__ import annotations

import pytest

from custom_components.pelican.schedule import ScheduleError, mismatches, parse_time, plan, summarize


def entry(day, idx, time, system="Auto", heat="66", cool="76"):
    return {"dayOfWeek": day, "setTime": str(idx), "startTime": time, "system": system,
            "heatSetting": heat, "coolSetting": cool}


CURRENT = [entry("Monday", 1, "08:29"), entry("Monday", 2, "17:00", "Off", "55", "85"), entry("Monday", 3, "20:00", "Off")]


def test_parse_time():
    assert parse_time("7:05") == 425
    assert parse_time("07:05:00") == 425
    assert parse_time("5:00 PM") == 1020
    assert parse_time("12:00 AM") == 0
    with pytest.raises(ScheduleError):
        parse_time("25:00")


def test_plan_sorts_numbers_and_deletes_leftovers():
    ops = plan(CURRENT, {"Monday": [
        {"time": "17:00", "system": "off"},
        {"time": "7:45", "system": "auto", "heat": 68, "cool": 76},
    ]})
    assert ops == [
        {"op": "set", "day": "Monday", "set_time": 1,
         "values": {"startTime": "07:45", "system": "Auto", "heatSetting": 68, "coolSetting": 76}},
        {"op": "set", "day": "Monday", "set_time": 2, "values": {"startTime": "17:00", "system": "Off"}},
        {"op": "delete", "day": "Monday", "set_time": 3},
    ]


def test_plan_expands_groups_named_day_wins():
    ops = plan([], {"weekdays": [{"time": "8:00", "system": "Auto"}], "Fri": [{"time": "9:00", "system": "Heat"}]})
    days = [(o["day"], o["values"]["startTime"]) for o in ops]
    assert days == [("Monday", "08:00"), ("Tuesday", "08:00"), ("Wednesday", "08:00"),
                    ("Thursday", "08:00"), ("Friday", "09:00")]


def test_plan_follows_zero_based_indexes():
    ops = plan([entry("Sunday", 0, "08:00")], {"Sunday": [{"time": "9:00", "system": "Off"}]})
    assert ops[0]["set_time"] == 0


@pytest.mark.parametrize("bad", [
    {"Moonday": [{"time": "8:00", "system": "Auto"}]},
    {"Monday": [{"time": "8:00", "system": "Warm"}]},
    {"Monday": [{"time": "8:00"}]},
    {"Monday": [{"time": "8:00", "system": "Auto", "heat": 70, "cool": 71}]},
    {"Monday": [{"time": "8:00", "system": "Auto"}, {"time": "08:00", "system": "Off"}]},
    {"Monday": [{"time": f"{h}:00", "system": "Auto"} for h in range(13)]},
])
def test_plan_rejects_bad_schedules(bad):
    with pytest.raises(ScheduleError):
        plan([], bad)


def test_summarize_and_verify():
    assert summarize(CURRENT)["Monday"][0] == {"set_time": 1, "time": "08:29", "system": "Auto", "heat": "66", "cool": "76"}
    ops = plan(CURRENT, {"Monday": [{"time": "8:29", "system": "Auto", "heat": 66, "cool": 76}]})
    after_ok = [entry("Monday", 1, "8:29")]
    assert mismatches(ops, after_ok) == []
    after_bad = [entry("Monday", 1, "08:30"), entry("Monday", 2, "17:00", "Off")]
    problems = mismatches(ops, after_bad)
    assert any("startTime" in p for p in problems) and any("not deleted" in p for p in problems)
