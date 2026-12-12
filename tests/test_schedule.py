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
