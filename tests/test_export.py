"""Tests for the thermostat history export (fake data only)."""

from __future__ import annotations

import csv
from datetime import date

import pytest

from custom_components.pelican.export import ExportError, chunks, export_history, rows_from_items


def test_chunks_cover_each_day_in_six_hour_pieces():
    pairs = chunks(date(2026, 1, 2), date(2026, 1, 3))
    assert len(pairs) == 8
    assert pairs[0] == ("2026-01-02T00:00", "2026-01-02T05:59")
    assert pairs[-1] == ("2026-01-03T18:00", "2026-01-03T23:59")


def test_chunks_refuse_bad_ranges():
    with pytest.raises(ExportError):
        chunks(date(2026, 1, 3), date(2026, 1, 2))
    with pytest.raises(ExportError):
        chunks(date(2026, 1, 1), date(2026, 6, 1))


def test_rows_from_items_handles_one_or_many_readings():
    items = [
        {"name": "Zone A", "History": {"timestamp": "2026-01-02T00:01", "temperature": "60.1", "runStatus": "Off"}},
        {"name": "Zone B", "History": [
            {"timestamp": "2026-01-02T00:02", "temperature": "61.0"},
            {"timestamp": "2026-01-02T00:05", "temperature": "61.1", "runStatus": "Heat-Stage1"},
        ]},
        {"name": "Zone C"},  # no readings in this window
    ]
    rows = rows_from_items(items)
    assert [(r["zone"], r["timestamp"]) for r in rows] == [
        ("Zone A", "2026-01-02T00:01"), ("Zone B", "2026-01-02T00:02"), ("Zone B", "2026-01-02T00:05"),
    ]
    assert rows[2]["runStatus"] == "Heat-Stage1"
    assert rows[1]["runStatus"] == ""


class FakeApi:
    def __init__(self, fail_first: bool = False):
        self.calls: list[tuple[str, str, str]] = []
        self.fail_first = fail_first

    async def get_raw(self, obj, selection, value):
        self.calls.append((obj, selection, value))
        if self.fail_first and len(self.calls) == 1:
            raise RuntimeError("timeout")
        start = selection.split("startDateTime:")[1].split(";")[0]
        # The same reading at a chunk edge comes back twice; the export keeps one.
        return [{"name": "Zone A", "History": [
            {"timestamp": start, "temperature": "60"},
            {"timestamp": "2026-01-02T00:00", "temperature": "60"},
        ]}]


async def test_export_writes_sorted_unique_rows(tmp_path):
    api = FakeApi()
    path = str(tmp_path / "out" / "h.csv")
    summary = await export_history(api, date(2026, 1, 2), date(2026, 1, 2), path, pause=0)
    assert len(api.calls) == 4
    assert api.calls[0][0] == "ThermostatHistory"
    assert api.calls[0][2].startswith("name;timestamp;temperature;")
    with open(path, newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert [r["timestamp"] for r in rows] == [
        "2026-01-02T00:00", "2026-01-02T06:00", "2026-01-02T12:00", "2026-01-02T18:00",
    ]
    assert summary["rows"] == 4 and summary["zones"] == ["Zone A"] and summary["errors"] == []


async def test_export_keeps_going_past_a_failed_chunk(tmp_path):
    summary = await export_history(FakeApi(fail_first=True), date(2026, 1, 2), date(2026, 1, 2), str(tmp_path / "h.csv"), pause=0)
    assert len(summary["errors"]) == 1 and summary["rows"] == 4
