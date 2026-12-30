"""Copy Pelican's thermostat history into the InfluxDB v1 database Home Assistant records to.

Pelican keeps about four weeks of readings (0.1°, every few minutes) on its own servers. This
writes them to InfluxDB twice:

- the room temperature, into the same series the zone's Temperature sensor records to, so that
  series simply starts earlier;
- every reading in full, into the "pelican_history" measurement (temperature, run status, mode,
  setpoints, fan, set by and occupancy), one series per zone.

Points are keyed by zone and time, so importing the same days again overwrites, never duplicates.
Nothing is deleted, and nothing on Pelican changes.

No Home Assistant imports, so it is easy to test.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, tzinfo
import math
from typing import Any

import aiohttp

from .export import FIELDS, PAUSE_SECONDS, chunks, rows_from_items
from .history import TIMEOUT_SECONDS, HistoryError, auth_headers, base_url

MEASUREMENT = "pelican_history"
BATCH_LINES = 5000

# Pelican's field -> the name and kind stored in InfluxDB.
_STORED = {
    "temperature": ("temperature", float),
    "runStatus": ("run_status", str),
    "system": ("system", str),
    "heatSetting": ("heat_setting", float),
    "coolSetting": ("cool_setting", float),
    "fan": ("fan", str),
    "setBy": ("set_by", str),
    "status": ("occupancy", str),
}


@dataclass(frozen=True)
class Target:
    """Where one thermostat's readings go."""

    entity_id: str  # the zone's short name, e.g. wellness_215
    sensor: str | None = None  # its Temperature sensor's name without "sensor.", if it has one
    unit: str = "°F"  # the unit that sensor records in


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _escape(value: str, chars: str) -> str:
    value = " ".join(value.split()).rstrip("\\")
    for char in chars:
        value = value.replace(char, "\\" + char)
    return value


def _quote(value: str) -> str:
    return '"' + " ".join(value.split()).replace("\\", "\\\\").replace('"', '\\"') + '"'


def lines_for_row(row: dict[str, str], target: Target, tz: tzinfo) -> list[str]:
    """One reading -> its InfluxDB line protocol, with times in seconds. Pelican's times are local."""
    try:
        when = int(datetime.fromisoformat(row["timestamp"]).replace(tzinfo=tz).timestamp())
    except ValueError:
        return []
    fields = []
    for source, (name, kind) in _STORED.items():
        raw = row.get(source) or ""
        if kind is float:
            if (number := _number(raw)) is not None:
                fields.append(f"{name}={number}")
        elif raw:
            fields.append(f"{name}={_quote(raw)}")
    if not fields:
        return []
    out = [
        f"{MEASUREMENT},entity_id={_escape(target.entity_id, ',= ')},zone={_escape(row['zone'], ',= ')} "
        f"{','.join(fields)} {when}"
    ]
    temperature = _number(row.get("temperature"))
    if target.sensor and temperature is not None:
        if target.unit == "°C":
            temperature = round((temperature - 32) / 1.8, 2)
        out.append(
            f"{_escape(target.unit, ', ')},domain=sensor,entity_id={_escape(target.sensor, ',= ')} "
            f"value={temperature} {when}"
        )
    return out


async def write_lines(session: aiohttp.ClientSession, conn: dict[str, Any], lines: list[str]) -> None:
    """Write line protocol to the integration's database, a batch at a time."""
    ssl: Any = None if conn.get("verify_ssl", True) else False
    for i in range(0, len(lines), BATCH_LINES):
        try:
            async with session.post(
                f"{base_url(conn)}/write",
                params={"db": conn.get("database") or "home_assistant", "precision": "s"},
                data="\n".join(lines[i : i + BATCH_LINES]).encode(),
                headers=auth_headers(conn),
                ssl=ssl,
                timeout=aiohttp.ClientTimeout(total=TIMEOUT_SECONDS),
            ) as resp:
                if resp.status >= 300:
                    detail = (await resp.text(errors="replace"))[:300]
                    raise HistoryError(f"InfluxDB refused the write (HTTP {resp.status}): {detail}")
        except (aiohttp.ClientError, TimeoutError) as err:
            raise HistoryError(f"Couldn't reach InfluxDB: {err}") from err


async def import_history(
    api: Any,
    session: aiohttp.ClientSession,
    conn: dict[str, Any],
    start: date,
    end: date,
    tz: tzinfo,
    target_for: Callable[[str, str], Target],
    pause: float = PAUSE_SECONDS,
) -> dict[str, Any]:
    """Read every thermostat's history for start..end and write it to InfluxDB. Returns a summary.

    target_for(serial, name) says where a thermostat's readings go. A stretch Pelican refuses is
    listed in errors and the rest goes on; an InfluxDB error stops the import.
    """
    value = "name;serialNo;timestamp;" + ";".join(FIELDS) + ";"
    pairs = chunks(start, end)
    errors: list[str] = []
    counts: dict[str, int] = {}
    sensors: dict[str, str | None] = {}
    times: list[str] = []
    for i, (first, last) in enumerate(pairs):
        if i:
            await asyncio.sleep(pause)  # a gentle pace for Pelican's servers
        try:
            items = await api.get_raw("ThermostatHistory", f"startDateTime:{first};endDateTime:{last};", value)
        except Exception as err:  # noqa: BLE001 - one bad chunk shouldn't lose the rest
            errors.append(f"{first}: {err}")
            continue
        lines: list[str] = []
        for item in items:
            rows = rows_from_items([item])
            if not rows:
                continue
            target = target_for(str(item.get("serialNo") or ""), rows[0]["zone"])
            sensors[target.entity_id] = target.sensor
            for row in rows:
                if made := lines_for_row(row, target, tz):
                    lines += made
                    counts[target.entity_id] = counts.get(target.entity_id, 0) + 1
                    times.append(row["timestamp"])
        await write_lines(session, conn, lines)
        times = [min(times), max(times)] if times else []
    if not counts and errors:
        raise HistoryError("Pelican returned no history: " + "; ".join(errors[:3]))
    return {
        "readings": sum(counts.values()),
        "zones": dict(sorted(counts.items())),
        "without_temperature_sensor": sorted(z for z, sensor in sensors.items() if not sensor),
        "first": times[0] if times else None,
        "last": times[-1] if times else None,
        "measurement": MEASUREMENT,
        "database": conn.get("database"),
        "requests": len(pairs),
        "errors": errors,
    }
