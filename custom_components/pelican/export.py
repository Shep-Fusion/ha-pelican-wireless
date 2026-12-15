"""Export Pelican's thermostat history to a CSV file, for analysis outside Home Assistant.

Pelican keeps each thermostat's readings (every few minutes) on its own servers. This reads
them for a date range, all thermostats at once, a few hours per request, and writes one CSV
row per reading. Read-only: nothing on Pelican changes.

No Home Assistant imports, so it is easy to test.
"""

from __future__ import annotations

import asyncio
import csv
from datetime import date, datetime, timedelta
import os
from typing import Any

# What each reading carries. Pelican returns "" for anything it doesn't record.
FIELDS = ["temperature", "runStatus", "system", "heatSetting", "coolSetting", "fan", "setBy", "status"]
COLUMNS = ["zone", "timestamp", *FIELDS]
CHUNK_HOURS = 6
MAX_DAYS = 62
PAUSE_SECONDS = 1.0


class ExportError(Exception):
    """The export couldn't be made."""


def chunks(start: date, end: date, hours: int = CHUNK_HOURS) -> list[tuple[str, str]]:
    """(startDateTime, endDateTime) pairs covering start..end, both days included, in Pelican's format."""
    if end < start:
        raise ExportError("The end date is before the start date")
    if (end - start).days + 1 > MAX_DAYS:
        raise ExportError(f"Export at most {MAX_DAYS} days at a time")
    out: list[tuple[str, str]] = []
    t = datetime.combine(start, datetime.min.time())
    stop = datetime.combine(end + timedelta(days=1), datetime.min.time())
    step = timedelta(hours=hours)
    while t < stop:
        last = min(t + step, stop) - timedelta(minutes=1)
        out.append((t.strftime("%Y-%m-%dT%H:%M"), last.strftime("%Y-%m-%dT%H:%M")))
        t += step
    return out


def rows_from_items(items: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Pelican's ThermostatHistory answer -> one row per reading. A single reading comes as a dict, several as a list."""
    rows: list[dict[str, str]] = []
    for item in items:
        zone = str(item.get("name") or item.get("serialNo") or "").strip()
        history = item.get("History")
        if not zone or not history:
            continue
        for reading in history if isinstance(history, list) else [history]:
            if not isinstance(reading, dict) or not reading.get("timestamp"):
                continue
            row = {"zone": zone, "timestamp": str(reading["timestamp"]).strip()}
            for field in FIELDS:
                row[field] = str(reading.get(field) or "").strip()
            rows.append(row)
    return rows


def write_csv(path: str, rows: list[dict[str, str]]) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = f"{path}.part"
    with open(tmp, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    os.replace(tmp, path)


async def export_history(api: Any, start: date, end: date, path: str, pause: float = PAUSE_SECONDS) -> dict[str, Any]:
    """Read every thermostat's history for start..end and write it to path. Returns a summary."""
    seen: dict[tuple[str, str], dict[str, str]] = {}
    errors: list[str] = []
    value = "name;timestamp;" + ";".join(FIELDS) + ";"
    pairs = chunks(start, end)
    for i, (first, last) in enumerate(pairs):
        if i:
            await asyncio.sleep(pause)  # a gentle pace for Pelican's servers
        try:
            items = await api.get_raw("ThermostatHistory", f"startDateTime:{first};endDateTime:{last};", value)
        except Exception as err:  # noqa: BLE001 - one bad chunk shouldn't lose the rest
            errors.append(f"{first}: {err}")
            continue
        for row in rows_from_items(items):
            seen[(row["zone"], row["timestamp"])] = row
    if not seen and errors:
        raise ExportError("Pelican returned no history: " + "; ".join(errors[:3]))
    rows = sorted(seen.values(), key=lambda r: (r["timestamp"], r["zone"]))
    await asyncio.to_thread(write_csv, path, rows)
    return {
        "path": path,
        "rows": len(rows),
        "zones": sorted({r["zone"] for r in rows}),
        "first": rows[0]["timestamp"] if rows else None,
        "last": rows[-1]["timestamp"] if rows else None,
        "requests": len(pairs),
        "errors": errors,
    }
