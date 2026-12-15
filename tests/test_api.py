"""Tests for the Pelican cloud API client (fake data only).

A local aiohttp test server stands in for https://<site>.officeclimatecontrol.net.
"""

from __future__ import annotations

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer
import pytest

from custom_components.pelican.api import PelicanApi, PelicanAuthError, PelicanError
from custom_components.pelican.const import READ_ATTRS

TWO_THERMOSTATS = """<?xml version="1.0" encoding="UTF-8"?>
<result>
  <Thermostat>
    <name>Front Office</name>
    <serialNo>AAAA1111</serialNo>
    <temperature>71</temperature>
    <humidity>0</humidity>
    <heatSetting>68</heatSetting>
    <coolSetting>75</coolSetting>
    <system>Auto</system>
    <fan>Auto</fan>
    <runStatus>Off</runStatus>
  </Thermostat>
  <Thermostat>
    <name>Back Room</name>
    <serialNo>BBBB2222</serialNo>
    <temperature>66</temperature>
    <humidity>41</humidity>
    <heatSetting>70</heatSetting>
    <coolSetting>78</coolSetting>
    <system>Heat</system>
    <fan>On</fan>
    <runStatus>Heat-Stage1</runStatus>
  </Thermostat>
  <success>1</success>
  <message></message>
</result>
"""

SET_OK = "<result><success>1</success><message>Updated</message></result>"


class FakePelican:
    """Records each request's query and replies with a canned response."""

    def __init__(self) -> None:
        self.body = SET_OK
        self.status = 200
        self.content_type = "text/xml"
        self.requests: list[dict[str, str]] = []

    async def handler(self, request: web.Request) -> web.Response:
        self.requests.append(dict(request.query))
        return web.Response(text=self.body, status=self.status, content_type=self.content_type)


@pytest.fixture
async def fake():
    fake = FakePelican()
    app = web.Application()
    app.router.add_get("/api.cgi", fake.handler)
    server = TestServer(app)
    await server.start_server()
    fake.url = str(server.make_url("/api.cgi"))
    yield fake
    await server.close()


@pytest.fixture
async def api(fake):
    async with aiohttp.ClientSession() as session:
        client = PelicanApi(session, "testsite", "user@example.com", "not-a-real-password")
        assert client._url == "https://testsite.officeclimatecontrol.net/api.cgi"
        client._url = fake.url  # point at the local fake server
        yield client


async def test_get_thermostats_parses_multiple(api, fake):
    fake.body = TWO_THERMOSTATS
    result = await api.get_thermostats()

    assert set(result) == {"AAAA1111", "BBBB2222"}
    assert result["AAAA1111"]["name"] == "Front Office"
    assert result["AAAA1111"]["system"] == "Auto"
    assert result["BBBB2222"]["humidity"] == "41"
    assert result["BBBB2222"]["runStatus"] == "Heat-Stage1"
    assert result["BBBB2222"]["serialNo"] == "BBBB2222"

    assert len(fake.requests) == 1
    params = fake.requests[0]
    assert params["request"] == "get"
    assert params["object"] == "Thermostat"
    assert params["value"] == ";".join(READ_ATTRS) + ";"
    assert params["username"] == "user@example.com"
    assert params["password"] == "not-a-real-password"


async def test_set_attributes_request(api, fake):
    await api.set_attributes("AAAA1111", {"system": "Cool", "coolSetting": 74})

    assert len(fake.requests) == 1
    params = fake.requests[0]
    assert params["request"] == "set"
    assert params["object"] == "Thermostat"
    assert params["selection"] == "serialNo:AAAA1111;"
    assert params["value"] == "system:Cool;coolSetting:74;"


@pytest.mark.parametrize(
    "message",
    ["Invalid username or password", "Login failed", "Authentication required"],
)
async def test_auth_failure_raises_auth_error(api, fake, message):
    fake.body = f"<result><success>0</success><message>{message}</message></result>"
    with pytest.raises(PelicanAuthError):
        await api.get_thermostats()


async def test_other_failure_raises_pelican_error(api, fake):
    fake.body = "<result><success>0</success><message>Unknown object</message></result>"
    with pytest.raises(PelicanError) as exc:
        await api.get_thermostats()
    assert not isinstance(exc.value, PelicanAuthError)
    assert "Unknown object" in str(exc.value)


async def test_non_xml_raises_pelican_error(api, fake):
    fake.body = "<html><body>Service unavailable"
    fake.content_type = "text/html"
    with pytest.raises(PelicanError) as exc:
        await api.get_thermostats()
    assert not isinstance(exc.value, PelicanAuthError)


async def test_http_error_raises_pelican_error(api, fake):
    fake.status = 500
    fake.body = "Internal Server Error"
    with pytest.raises(PelicanError) as exc:
        await api.get_thermostats()
    assert not isinstance(exc.value, PelicanAuthError)


async def test_http_error_message_hides_password(api, fake):
    fake.status = 503
    with pytest.raises(PelicanError) as exc:
        await api.get_thermostats()
    assert "503" in str(exc.value)
    assert "not-a-real-password" not in str(exc.value)


async def test_connection_error_message_hides_password(api, fake):
    api._url = "http://127.0.0.1:1/api.cgi"  # nothing listens on port 1
    with pytest.raises(PelicanError) as exc:
        await api.get_thermostats()
    assert "not-a-real-password" not in str(exc.value)


async def test_http_error_shows_body_without_credentials(api, fake):
    fake.status = 403
    fake.content_type = "text/html"
    fake.body = (
        "<html><body><h1>Forbidden</h1><p>Access denied for user@example.com "
        "with not-a-real-password</p></body></html>"
    )
    with pytest.raises(PelicanError) as exc:
        await api.get_thermostats()
    text = str(exc.value)
    assert "HTTP 403" in text
    assert "Forbidden" in text and "Access denied" in text
    assert "not-a-real-password" not in text
    assert "user@example.com" not in text


async def test_http_error_with_xml_auth_message_raises_auth_error(api, fake):
    fake.status = 403
    fake.body = "<result><success>0</success><message>Invalid password</message></result>"
    with pytest.raises(PelicanAuthError):
        await api.get_thermostats()


async def test_http_error_with_xml_message_shows_it(api, fake):
    fake.status = 403
    fake.body = "<result><success>0</success><message>API access not enabled</message></result>"
    with pytest.raises(PelicanError) as exc:
        await api.get_thermostats()
    assert "API access not enabled" in str(exc.value)


async def test_get_thermostats_custom_and_default_attrs(api, fake):
    fake.body = TWO_THERMOSTATS
    await api.get_thermostats(["name", "serialNo", "version"])
    await api.get_thermostats(None)
    assert fake.requests[0]["value"] == "name;serialNo;version;"
    assert "value" not in fake.requests[1]


async def test_nested_elements_are_parsed(api, fake):
    fake.body = """<result><Thermostat>
      <serialNo>AAAA1111</serialNo><frontKeypad>Off</frontKeypad>
      <slaves><slave><name>Probe</name><temperature>64</temperature></slave>
              <slave><name>Duct</name><temperature>55</temperature></slave></slaves>
      <gateway><serialNo>GW1</serialNo></gateway>
    </Thermostat><success>1</success></result>"""
    data = (await api.get_thermostats())["AAAA1111"]
    assert data["frontKeypad"] == "Off"
    assert data["slaves"] == [{"name": "Probe", "temperature": "64"}, {"name": "Duct", "temperature": "55"}]
    assert data["gateway"] == {"serialNo": "GW1"}


async def test_repeated_elements_are_all_kept(api, fake):
    fake.body = """<result><Thermostat>
      <serialNo>AAAA1111</serialNo>
      <slaves><name>rthrm0101</name><type>Damper Offset</type><value>4</value></slaves>
      <slaves><name>Supply</name><type>Supply Temperature</type><value>91.2</value></slaves>
    </Thermostat><success>1</success></result>"""
    data = (await api.get_thermostats())["AAAA1111"]
    assert data["slaves"] == [
        {"name": "rthrm0101", "type": "Damper Offset", "value": "4"},
        {"name": "Supply", "type": "Supply Temperature", "value": "91.2"},
    ]


async def test_get_zone_controllers(api, fake):
    fake.body = """<result><ZoneController>
      <name>AC</name><serialNo>ZC1</serialNo><runStatus>Heat-Stage1</runStatus>
      <zones><name>Front Office</name><serialNo>AAAA1111</serialNo><request>Heat</request>
        <runStatus>Heat-Stage2</runStatus><waitingStatus>None</waitingStatus></zones>
      <zones><name>Back Room</name><serialNo>BBBB2222</serialNo><request>None</request>
        <runStatus>Off</runStatus><waitingStatus>None</waitingStatus></zones>
      <slaves><name>T1</name><type>Supply Temperature</type><value>90.1</value></slaves>
    </ZoneController><success>1</success></result>"""
    data = (await api.get_zone_controllers())["ZC1"]
    assert fake.requests[0]["object"] == "ZoneController" and "zones;" in fake.requests[0]["value"]
    assert data["runStatus"] == "Heat-Stage1"
    assert [z["serialNo"] for z in data["zones"]] == ["AAAA1111", "BBBB2222"]
    assert data["slaves"] == {"name": "T1", "type": "Supply Temperature", "value": "90.1"}


async def test_get_devices(api, fake):
    fake.body = """<result>
      <Device><name>Front Office</name><serialNo>AAAA1111</serialNo><deviceType>THRM</deviceType>
        <modelNo>TS200</modelNo><uptime>+P9W2D13H42M0S</uptime></Device>
      <Device><name></name><serialNo>GW1</serialNo><deviceType>CXR</deviceType><modelNo>GW400</modelNo></Device>
      <success>1</success></result>"""
    devices = await api.get_devices()
    assert fake.requests[0]["object"] == "Device" and "uptime;" in fake.requests[0]["value"]
    assert set(devices) == {"AAAA1111", "GW1"} and devices["AAAA1111"]["uptime"] == "+P9W2D13H42M0S"



EVENTS = """<result>
<ThermostatEvent><serialNo>AAAA1111</serialNo><eventId>ha-AAAA1111-20261212-0730</eventId><startDate>2026-12-12</startDate><startTime>07:30:00</startTime><endTime>17:00:00</endTime><system>Auto</system></ThermostatEvent>
<success>1</success><message>Retrieved attributes for 1 events.</message></result>"""
SCHEDULE = EVENTS.replace("ThermostatEvent", "ThermostatSchedule")


async def test_events(api, fake):
    fake.body = EVENTS
    events = await api.get_events("serialNo:AAAA1111;")
    assert events[0]["eventId"] == "ha-AAAA1111-20261212-0730"
    q = fake.requests[-1]
    assert q["object"] == "ThermostatEvent" and q["selection"] == "origin:all;serialNo:AAAA1111;"

    fake.body = "<result><success>0</success><message>No events found matching selection criteria.</message></result>"
    assert await api.get_events() == []

    fake.body = SET_OK
    await api.set_event("AAAA1111", {"eventId": "x", "startTime": "07:30", "system": "Auto"})
    q = fake.requests[-1]
    assert q["request"] == "set" and q["selection"] == "serialNo:AAAA1111;"
    assert q["value"] == "eventId:x;startTime:07:30;system:Auto;"
    await api.delete_event("x")
    assert fake.requests[-1]["selection"] == "eventId:x;" and fake.requests[-1]["value"] == "delete:Yes;"


async def test_get_raw(api, fake):
    fake.body = SCHEDULE
    items = await api.get_raw("ThermostatSchedule", "name:Lobby;")
    assert len(items) == 1 and fake.requests[-1]["selection"] == "name:Lobby;"
    assert "value" not in fake.requests[-1]


async def test_set_raw(api, fake):
    fake.body = SET_OK
    assert await api.set_raw("SharedSchedule", "name:Test;", "scheduleRepeat:Weekly;") == "Updated"
    q = fake.requests[-1]
    assert (q["request"], q["object"], q["selection"], q["value"]) == ("set", "SharedSchedule", "name:Test;", "scheduleRepeat:Weekly;")


def test_errors_mask_the_password():
    from custom_components.pelican.api import PelicanApi

    api = PelicanApi(None, "site", "user@example.com", "S3cret!pw")
    assert "S3cret!pw" not in api._mask("Invalid login S3cret!pw for user@example.com")
