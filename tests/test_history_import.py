"""Tests for importing Pelican's history into InfluxDB (fake Pelican and fake server only)."""

from __future__ import annotations

from datetime import date
from zoneinfo import ZoneInfo

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer
import pytest

from custom_components.pelican.history import HistoryError
from custom_components.pelican.history_import import Target, import_history, lines_for_row, write_lines

TZ = ZoneInfo("America/Los_Angeles")
ROW = {
    "zone": "Rooms 1, 2", "timestamp": "2026-01-02T00:01", "temperature": "60.1", "runStatus": "Heat-Stage1",
    "system": "Auto", "heatSetting": "66", "coolSetting": "", "fan": "Auto", "setBy": 'a "b"', "status": "",
}


def test_lines():
    full, sensor = lines_for_row(ROW, Target("rooms_1_2", "rooms_1_2_temperature"), TZ)
    # 00:01 in Los Angeles is 08:01 UTC.
    assert full == (
        'pelican_history,entity_id=rooms_1_2,zone=Rooms\\ 1\\,\\ 2 temperature=60.1,run_status="Heat-Stage1",'
        'system="Auto",heat_setting=66.0,fan="Auto",set_by="a \\"b\\"" 1767340860'
    )
    assert sensor == "°F,domain=sensor,entity_id=rooms_1_2_temperature value=60.1 1767340860"


def test_lines_celsius_no_sensor_and_bad_data():
    assert " value=15.61 " in lines_for_row(ROW, Target("z", "z_t", "°C"), TZ)[1]
    assert len(lines_for_row(ROW, Target("z"), TZ)) == 1
    assert "temperature=" not in lines_for_row({**ROW, "temperature": "nan"}, Target("z", "z_t"), TZ)[0]
    assert len(lines_for_row({**ROW, "temperature": ""}, Target("z", "z_t"), TZ)) == 1
    assert lines_for_row({**ROW, "timestamp": "soon"}, Target("z", "z_t"), TZ) == []
    assert lines_for_row({"zone": "Z", "timestamp": "2026-01-02T00:01"}, Target("z", "z_t"), TZ) == []


@pytest.fixture
async def influx():
    seen: list[dict] = []

    async def write(request: web.Request) -> web.Response:
        seen.append({"params": dict(request.query), "auth": request.headers.get("Authorization"),
                     "lines": (await request.text()).splitlines()})
        if request.query["db"] == "missing":
            return web.json_response({"error": "database not found"}, status=404)
        return web.Response(status=204)

    app = web.Application()
    app.router.add_post("/write", write)
    server = TestServer(app)
    await server.start_server()
    yield {"host": server.host, "port": server.port, "database": "HomeAssistant", "username": "u", "password": "p"}, seen
    await server.close()


class FakeApi:
    def __init__(self, bad: str = "") -> None:
        self.bad = bad

    async def get_raw(self, obj, selection, value):
        assert obj == "ThermostatHistory" and "serialNo;" in value
        start = selection.split(";")[0].removeprefix("startDateTime:")
        if self.bad and start.endswith(self.bad):
            raise RuntimeError("busy")
        return [
            {"name": "Zone A", "serialNo": "S1", "History": {"timestamp": start, "temperature": "60.1"}},
            {"name": "Zone B", "serialNo": "S2", "History": [{"timestamp": start, "temperature": "61.0", "runStatus": "Off"}]},
            {"name": "Offline", "serialNo": "S3"},
        ]


def target_for(serial, name):
    return Target("zone_a", "zone_a_temperature") if serial == "S1" else Target("zone_b")


async def test_import(influx):
    conn, seen = influx
    async with aiohttp.ClientSession() as session:
        answer = await import_history(
            FakeApi(bad="T06:00"), session, conn, date(2026, 1, 2), date(2026, 1, 2), TZ, target_for, pause=0
        )
    assert answer["readings"] == 6 and answer["zones"] == {"zone_a": 3, "zone_b": 3}
    assert answer["without_temperature_sensor"] == ["zone_b"]
    assert (answer["first"], answer["last"]) == ("2026-01-02T00:00", "2026-01-02T18:00")
    assert len(answer["errors"]) == 1 and "T06:00: busy" in answer["errors"][0]
    assert len(seen) == 3 and all(len(s["lines"]) == 3 for s in seen)
    assert seen[0]["params"] == {"db": "HomeAssistant", "precision": "s"} and seen[0]["auth"].startswith("Basic ")


async def test_influx_errors_stop_the_import(influx):
    conn, seen = influx
    async with aiohttp.ClientSession() as session:
        with pytest.raises(HistoryError, match="404.*database not found"):
            await import_history(FakeApi(), session, {**conn, "database": "missing"}, date(2026, 1, 2),
                                 date(2026, 1, 2), TZ, target_for, pause=0)
        assert len(seen) == 1
        with pytest.raises(HistoryError, match="Couldn't reach"):
            await write_lines(session, {**conn, "port": 1}, ["x v=1 1"])


async def test_batches(influx, monkeypatch):
    conn, seen = influx
    import custom_components.pelican.history_import as module

    monkeypatch.setattr(module, "BATCH_LINES", 2)
    async with aiohttp.ClientSession() as session:
        await write_lines(session, conn, ["a v=1 1", "a v=1 2", "a v=1 3"])
        await write_lines(session, conn, [])
    assert [len(s["lines"]) for s in seen] == [2, 1]
