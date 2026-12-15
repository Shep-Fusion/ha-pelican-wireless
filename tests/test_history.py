"""Tests for read-only InfluxDB history queries (fake server only)."""

from __future__ import annotations

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer
import pytest

from custom_components.pelican.history import HistoryError, base_url, check_query, flatten, run_query


@pytest.mark.parametrize(
    "query",
    [
        "SELECT * FROM \"°F\" LIMIT 5",
        "  select mean(value) from \"°F\" where time > now() - 1d group by time(1h);  ",
        "SHOW MEASUREMENTS",
        "SHOW TAG VALUES FROM \"°F\" WITH KEY = \"entity_id\"",
        # Forbidden words and semicolons inside quotes don't count.
        "SELECT * FROM \"state\" WHERE \"entity_id\" = 'drop_into; delete'",
    ],
)
def test_allowed(query):
    assert check_query(query) == query.strip().rstrip(";").strip()


@pytest.mark.parametrize(
    "query, message",
    [
        ("", "empty"),
        ("DROP DATABASE HomeAssistant", "Only SELECT and SHOW"),
        ("DELETE FROM \"°F\"", "Only SELECT and SHOW"),
        ("CREATE USER x WITH PASSWORD 'y'", "Only SELECT and SHOW"),
        ("SELECT * INTO copy FROM \"°F\"", "INTO"),
        ("SELECT * FROM \"°F\"; DROP DATABASE HomeAssistant", "one statement"),
        ("SHOW MEASUREMENTS; GRANT ALL TO x", "one statement"),
    ],
)
def test_refused(query, message):
    with pytest.raises(HistoryError, match=message):
        check_query(query)


BODY = {
    "results": [
        {
            "statement_id": 0,
            "series": [
                {"name": "°F", "tags": {"entity_id": "a"}, "columns": ["time", "mean"], "values": [[1, 60], [2, 61], [3, 62]]},
                {"name": "°F", "tags": {"entity_id": "b"}, "columns": ["time", "mean"], "values": [[1, 70], [2, 71]]},
            ],
        }
    ]
}


def test_flatten_and_truncate():
    full = flatten(BODY, 100)
    assert full["rows"] == 5 and not full["truncated"]
    assert full["series"][1]["tags"] == {"entity_id": "b"}

    cut = flatten(BODY, 4)
    assert cut["rows"] == 4 and cut["truncated"] and cut["total_rows"] == 5
    assert [len(s["values"]) for s in cut["series"]] == [3, 1]


def test_flatten_errors():
    with pytest.raises(HistoryError, match="database not found"):
        flatten({"results": [{"statement_id": 0, "error": "database not found: x"}]}, 10)
    assert flatten({"results": [{"statement_id": 0}]}, 10) == {"series": [], "rows": 0, "truncated": False}


def test_base_url():
    assert base_url({"host": "a0d7b954-influxdb", "port": 8086, "ssl": False, "path": "/"}) == "http://a0d7b954-influxdb:8086"
    assert base_url({"host": "db", "port": 443, "ssl": True, "path": "/influx/"}) == "https://db:443/influx"


@pytest.fixture
async def influx():
    seen: list[dict] = []

    async def query(request: web.Request) -> web.Response:
        seen.append({"params": dict(request.query), "auth": request.headers.get("Authorization")})
        if request.query.get("db") == "missing":
            return web.json_response({"results": [{"statement_id": 0, "error": "database not found: missing"}]})
        if request.headers.get("Authorization") is None:
            return web.json_response({"error": "unable to parse authentication credentials"}, status=401)
        return web.json_response(BODY)

    app = web.Application()
    app.router.add_get("/query", query)
    server = TestServer(app)
    await server.start_server()
    conn = {"host": server.host, "port": server.port, "ssl": False, "database": "HomeAssistant",
            "username": "HomeAssistant", "password": "secret", "verify_ssl": False}
    yield conn, seen
    await server.close()


async def test_run_query(influx):
    conn, seen = influx
    async with aiohttp.ClientSession() as session:
        answer = await run_query(session, conn, "SELECT mean(value) FROM \"°F\" GROUP BY time(1h);", max_rows=4)
    assert answer["rows"] == 4 and answer["truncated"]
    assert answer["database"] == "HomeAssistant"
    assert seen[0]["params"] == {"q": "SELECT mean(value) FROM \"°F\" GROUP BY time(1h)", "db": "HomeAssistant"}
    assert seen[0]["auth"].startswith("Basic ")


async def test_run_query_errors(influx):
    conn, seen = influx
    async with aiohttp.ClientSession() as session:
        with pytest.raises(HistoryError, match="database not found"):
            await run_query(session, conn, "SHOW MEASUREMENTS", database="missing")
        with pytest.raises(HistoryError, match="authentication"):
            await run_query(session, {**conn, "username": None}, "SHOW MEASUREMENTS")
        with pytest.raises(HistoryError, match="Only SELECT"):
            await run_query(session, conn, "DROP DATABASE HomeAssistant")
    assert len(seen) == 2  # the refused query never reached the server


async def test_run_query_size_cap(influx, monkeypatch):
    conn, _ = influx
    import custom_components.pelican.history as history

    monkeypatch.setattr(history, "MAX_RESPONSE_BYTES", 50)  # the test answer is larger than this
    async with aiohttp.ClientSession() as session:
        with pytest.raises(HistoryError, match="narrow the query"):
            await run_query(session, conn, "SHOW MEASUREMENTS")
