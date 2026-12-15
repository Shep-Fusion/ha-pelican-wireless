"""Tests for the read-only Pelican website client (fake data only).

A local aiohttp server stands in for https://<site>.officeclimatecontrol.net: a login form
with a one-time token, a session cookie, and the JSON pages the client reads.
"""

from __future__ import annotations

import json

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer
import pytest

from custom_components.pelican.web import (
    PelicanWeb,
    PelicanWebError,
    PelicanWebLoginError,
    analog_for,
    describe_week,
    relay_on,
    volts,
)

LOGIN_PAGE = """<html><form name="LoginForm" action="login.cgi" method="post" >
<input type="text" name="username" value=""><input type="password" name="password" value="">
<input type="hidden" name="csrf" value="tok123" /></form></html>"""

OUTPUTS = {
    "status": 0,
    "devicename": "Unit A",
    "y": {"value": "Off", "relayFunction": "Cool"},
    "w": {"value": "On", "relayFunction": "Heat"},
    "g": {"value": "On", "relayFunction": "Fan"},
    "g2": {"value": "On", "relayFunction": "Economizer Enable"},
    "an1": {"value": "6.2", "relayFunction": "Variable<br>Speed Fan"},
    "an2": {"value": "10.0", "relayFunction": "Economizer<br>Damper"},
    "economizerFaults": 0,
    "economizerState": 5,
    "economizerTestResult": 0,
    "economizerTestResultMessage": "",
}

SHARED = {
    "status": 0,
    "sharedIndexed": {
        "3": {
            "name": "Office hours",
            "id": 3,
            "repeat": "Weekly",
            "minHeatSetting": 56,
            "maxHeatSetting": 80,
            "minCoolSetting": 60,
            "maxCoolSetting": 86,
            "daySchedules": {
                "1": {"dayLabel": "Monday", "setTimes": {
                    "0": {"startTime": "12:00:AM", "system": "Off", "heatSetting": 55, "coolSetting": 85, "fan": "Auto"},
                    "1": {"startTime": "8:30:AM", "system": "Auto", "heatSetting": 66, "coolSetting": 76, "fan": "On"},
                }},
                "0": {"dayLabel": "Sunday", "setTimes": {
                    "0": {"startTime": "12:00:AM", "system": "Off", "heatSetting": 55, "coolSetting": 85, "fan": "Auto"},
                }},
            },
        }
    },
}

RESOURCES = [
    {"id": "_SHARED_:3", "title": "Office hours", "groupId": "Shared"},
    {"id": "Climate_Control:0", "title": "Climate Control", "children": [
        {"id": "thrmAAAA:1", "title": "Front Office", "schedule": "3", "holidayId": "-1"},
        {"id": "thrmBBBB:1", "title": "Back Room", "schedule": "", "holidayId": "5000"},
    ]},
]

NETMAP = {"status": 0, "clientdata": {"nodes": [
    {"id": "thrmAAAA", "serialNo": "AAAA1111"},
    {"id": "zcmCCCC", "serialNo": "CCCC3333"},
]}}


class FakeSite:
    def __init__(self) -> None:
        self.logins: list[dict[str, str]] = []
        self.requests: list[dict[str, str]] = []
        self.accept = True
        self.expire_next = False

    async def root(self, request: web.Request) -> web.Response:
        return web.Response(text=LOGIN_PAGE, content_type="text/html")

    async def login(self, request: web.Request) -> web.Response:
        form = dict(await request.post())
        self.logins.append(form)
        if not self.accept or form.get("csrf") != "tok123":
            return web.Response(text=LOGIN_PAGE, content_type="text/html")
        resp = web.Response(text="<html>welcome</html>", content_type="text/html")
        resp.set_cookie("session", "s1")
        return resp

    def _page(self, request: web.Request, body: object) -> web.Response:
        self.requests.append({"path": request.path, **request.query})
        if request.cookies.get("session") != "s1" or self.expire_next:
            self.expire_next = False
            return web.Response(text=LOGIN_PAGE, content_type="text/html")
        return web.Response(text=json.dumps(body), content_type="text/html")

    async def zone(self, request: web.Request) -> web.Response:
        return self._page(request, OUTPUTS)

    async def shared(self, request: web.Request) -> web.Response:
        if request.query.get("request") == "getSharedHolidaySchedulesIndexed":
            return self._page(request, {"status": 0, "holidayIndexed": {}})
        return self._page(request, SHARED)

    async def schedule(self, request: web.Request) -> web.Response:
        if request.query.get("request") == "getScheduleCalendar6":
            return self._page(request, {"holidays": [{"title": "New Year", "start": "2030-01-01"}], "events": []})
        return self._page(request, RESOURCES)

    async def netmap(self, request: web.Request) -> web.Response:
        return self._page(request, NETMAP)


@pytest.fixture
async def site():
    fake = FakeSite()
    app = web.Application()
    app.router.add_get("/", fake.root)
    app.router.add_post("/login.cgi", fake.login)
    app.router.add_get("/ajaxZoneController.cgi", fake.zone)
    app.router.add_get("/ajaxSharedSchedule.cgi", fake.shared)
    app.router.add_get("/ajaxSchedule.cgi", fake.schedule)
    app.router.add_get("/netMap.cgi", fake.netmap)
    server = TestServer(app)
    await server.start_server()
    fake.base = str(server.make_url("")).rstrip("/")
    yield fake
    await server.close()


@pytest.fixture
async def client(site):
    async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as session:
        c = PelicanWeb(session, "testsite", "user@example.com", "not-a-real-password")
        assert c.base == "https://testsite.officeclimatecontrol.net"
        c.base = site.base
        yield c


async def test_login_sends_form_with_token(client, site):
    await client.login()
    assert site.logins == [
        {"username": "user@example.com", "password": "not-a-real-password", "csrf": "tok123", "Submit": "LOGIN"}
    ]


async def test_refused_login(client, site):
    site.accept = False
    with pytest.raises(PelicanWebLoginError):
        await client.shared_schedules()


async def test_reads_only_with_get(client, site):
    await client.controller_outputs("zcmCCCC")
    await client.shared_schedules()
    await client.assignments()
    await client.holidays()
    # Only the login is a POST; every page read is a GET of a "get" request.
    assert all(r["request"].lower().startswith("get") for r in site.requests if "request" in r)


async def test_logs_in_again_when_session_expires(client, site):
    await client.shared_schedules()
    site.expire_next = True
    assert "3" in await client.shared_schedules()
    assert len(site.logins) == 2


async def test_controller_outputs_and_helpers(client):
    out = await client.controller_outputs("zcmCCCC")
    key = analog_for(out, "Variable Speed Fan")
    assert key == "an1"
    assert volts(out, key) == 6.2
    assert analog_for(out, "Economizer Damper") == "an2"
    assert relay_on(out, "Economizer Enable") is True
    assert relay_on(out, "Cool") is False
    assert relay_on(out, "Heat Stage 2") is None


async def test_assignments_and_node_serials(client):
    assert await client.node_serials() == {"thrmAAAA": "AAAA1111", "zcmCCCC": "CCCC3333"}
    a = await client.assignments()
    assert a["thrmAAAA"] == {"name": "Front Office", "schedule": "3", "holiday": "-1"}
    assert a["thrmBBBB"]["holiday"] == "5000"


async def test_holidays(client):
    assert await client.holidays() == [{"title": "New Year", "start": "2030-01-01"}]


async def test_non_json_page_is_an_error(client, site):
    await client.login()

    async def broken(request: web.Request) -> web.Response:
        return web.Response(text="<html>maintenance</html>", content_type="text/html")

    # Point one page at a server answer that isn't JSON.
    client.base = site.base
    app = web.Application()
    app.router.add_get("/ajaxSharedSchedule.cgi", broken)
    server = TestServer(app)
    await server.start_server()
    try:
        client.base = str(server.make_url("")).rstrip("/")
        with pytest.raises(PelicanWebError):
            await client._json("ajaxSharedSchedule.cgi", {"request": "getSharedSchedulesIndexed"})
    finally:
        await server.close()


def test_describe_week_orders_days_and_formats():
    week = describe_week(SHARED["sharedIndexed"]["3"])
    assert list(week) == ["Sunday", "Monday"]
    assert week["Monday"] == "12:00 AM Off · 8:30 AM Auto 66–76 fan On"
    assert week["Sunday"] == "12:00 AM Off"
