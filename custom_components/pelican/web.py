"""Read-only client for the Pelican website (the pages Pelican's own app uses).

The documented API (api.cgi) cannot read schedules back, holiday schedules or a zone
controller's individual outputs. The website can, through its own JSON pages, after a
normal login with the same username and password. This client only reads: it never sends
a request that changes anything.

These pages are not a published API. Everything here is optional: a failure or an
unexpected answer only makes the website-based entities unavailable.
"""

from __future__ import annotations

from datetime import date, timedelta
import json
import logging
import re
import time
from typing import Any

import aiohttp

_LOGGER = logging.getLogger(__name__)

_CSRF = re.compile(r'name="csrf"\s+value="([^"]+)"')
_TIMEOUT = aiohttp.ClientTimeout(total=30)
DAY_ORDER = ("Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday")


class PelicanWebError(Exception):
    """The website couldn't be read (connection, login or an unexpected answer)."""


class PelicanWebLoginError(PelicanWebError):
    """The website refused the login."""


class PelicanWeb:
    """Logs in to https://<site>.officeclimatecontrol.net and reads its JSON pages."""

    def __init__(self, session: aiohttp.ClientSession, site: str, username: str, password: str) -> None:
        self._session = session
        self.base = f"https://{site}.officeclimatecontrol.net"
        self._username = username
        self._password = password
        self._logged_in = False

    def _mask(self, text: str) -> str:
        for secret in (self._password, self._username):
            if secret and secret.strip():
                text = text.replace(secret, "***")
        return text

    async def _text(self, method: str, path: str, **kwargs: Any) -> str:
        try:
            async with self._session.request(method, f"{self.base}/{path}", timeout=_TIMEOUT, **kwargs) as resp:
                if resp.status >= 400:
                    raise PelicanWebError(f"HTTP {resp.status} from {path}")
                return await resp.text()
        except aiohttp.ClientError as err:
            raise PelicanWebError(self._mask(f"Connection error: {err}")) from err
        except TimeoutError as err:
            raise PelicanWebError(f"Timed out reading {path}") from err

    async def login(self) -> None:
        """The website's own login form: its page gives a one-time token, sent back with the login."""
        self._logged_in = False
        page = await self._text("GET", "")
        match = _CSRF.search(page)
        if not match:
            raise PelicanWebError("The login page was not as expected (no login token)")
        reply = await self._text(
            "POST",
            "login.cgi",
            data={"username": self._username, "password": self._password, "csrf": match.group(1), "Submit": "LOGIN"},
        )
        if "LoginForm" in reply:
            raise PelicanWebLoginError("The Pelican website refused the login")
        self._logged_in = True

    async def _json(self, path: str, params: dict[str, str]) -> Any:
        """A JSON page; logs in first, and once more if the session has expired."""
        for attempt in (1, 2):
            if not self._logged_in:
                await self.login()
            text = await self._text("GET", path, params={**params, "dummy": str(int(time.time() * 1000))})
            if "LoginForm" in text:
                self._logged_in = False
                if attempt == 1:
                    continue
                raise PelicanWebLoginError("The Pelican website asked for the login again")
            try:
                data = json.loads(text, strict=False)
            except ValueError as err:
                raise PelicanWebError(f"Unexpected (non-JSON) answer from {path}") from err
            if isinstance(data, dict) and data.get("status") not in (None, 0):
                raise PelicanWebError(f"{path} answered with status {data.get('status')}")
            return data
        raise PelicanWebError(f"Could not read {path}")  # not reached

    async def node_serials(self) -> dict[str, str]:
        """{website node name: serial number}, from the website's network map."""
        data = await self._json("netMap.cgi", {"section": "json"})
        nodes = ((data or {}).get("clientdata") or {}).get("nodes") or []
        return {n["id"]: n["serialNo"] for n in nodes if isinstance(n, dict) and n.get("id") and n.get("serialNo")}

    async def controller_outputs(self, node: str) -> dict[str, Any]:
        """A zone controller's outputs: relays, analog outputs and economizer status."""
        return await self._json(
            "ajaxZoneController.cgi",
            {"id": f"{node}:1:relays", "nodename": node, "endpoint": "1", "request": "GetOutputs"},
        )

    async def shared_schedules(self) -> dict[str, dict[str, Any]]:
        data = await self._json("ajaxSharedSchedule.cgi", {"request": "getSharedSchedulesIndexed"})
        return _indexed(data, "sharedIndexed")

    async def holiday_schedules(self) -> dict[str, dict[str, Any]]:
        data = await self._json("ajaxSharedSchedule.cgi", {"request": "getSharedHolidaySchedulesIndexed"})
        return _indexed(data, "holidayIndexed")

    async def assignments(self) -> dict[str, dict[str, str]]:
        """{website node name: {"name", "schedule", "holiday"}} for every thermostat."""
        data = await self._json(
            "ajaxSchedule.cgi", {"request": "getResources", "resourceType": "Shared Thermostats Power"}
        )
        found: dict[str, dict[str, str]] = {}
        for group in data if isinstance(data, list) else []:
            for child in (group.get("children") or []) if isinstance(group, dict) else []:
                if isinstance(child, dict) and isinstance(child.get("id"), str):
                    found[child["id"].split(":")[0]] = {
                        "name": str(child.get("title") or ""),
                        "schedule": str(child.get("schedule") or ""),
                        "holiday": str(child.get("holidayId") or ""),
                    }
        return found

    async def holidays(self, days: int = 365) -> list[dict[str, Any]]:
        """Holidays on the site's calendar from today on."""
        start = date.today()
        data = await self._json(
            "ajaxSchedule.cgi",
            {
                "request": "getScheduleCalendar6",
                "start": start.isoformat(),
                "end": (start + timedelta(days=days)).isoformat(),
                "resourceType": "Shared Thermostats Power",
            },
        )
        items = (data or {}).get("holidays") if isinstance(data, dict) else None
        return [h for h in items or [] if isinstance(h, dict)]


def _indexed(data: Any, key: str) -> dict[str, dict[str, Any]]:
    items = (data or {}).get(key) if isinstance(data, dict) else None
    return {str(k): v for k, v in (items or {}).items() if isinstance(v, dict)}


def describe_week(schedule: dict[str, Any]) -> dict[str, str]:
    """{day label: '12:00 AM Off · 8:30 AM Auto 66–76 fan On · ...'} of a website schedule."""
    week: dict[str, str] = {}
    for day in (schedule.get("daySchedules") or {}).values():
        if not isinstance(day, dict):
            continue
        times = []
        for t in (day.get("setTimes") or {}).values():
            if not isinstance(t, dict):
                continue
            start = str(t.get("startTime", "")).replace(":AM", " AM").replace(":PM", " PM")
            system = t.get("system", "")
            part = f"{start} {system}"
            if system == "Heat":
                part += f" {t.get('heatSetting')}"
            elif system == "Cool":
                part += f" {t.get('coolSetting')}"
            elif system == "Auto":
                part += f" {t.get('heatSetting')}–{t.get('coolSetting')}"
            if t.get("fan") == "On":
                part += " fan On"
            times.append(part)
        week[str(day.get("dayLabel", ""))] = " · ".join(times) or "no set times"
    order = {d: i for i, d in enumerate(DAY_ORDER)}
    return dict(sorted(week.items(), key=lambda kv: order.get(kv[0], -1)))


def volts(outputs: dict[str, Any], key: str) -> float | None:
    """An analog output's voltage, e.g. an1 (variable-speed fan) or an2 (economizer damper)."""
    value = (outputs.get(key) or {}).get("value") if isinstance(outputs.get(key), dict) else None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def relay_on(outputs: dict[str, Any], function: str) -> bool | None:
    """Whether the relay assigned to this function (e.g. 'Economizer Enable') is on."""
    for value in outputs.values():
        if isinstance(value, dict) and str(value.get("relayFunction", "")).lower() == function.lower():
            state = str(value.get("value", "")).lower()
            return state == "on" if state in ("on", "off") else None
    return None


def analog_for(outputs: dict[str, Any], function: str) -> str | None:
    """The analog output key (an1, an2) assigned to a function, matching across the page's <br>."""
    want = function.lower().replace(" ", "")
    for key, value in outputs.items():
        if key.startswith("an") and isinstance(value, dict):
            if str(value.get("relayFunction", "")).lower().replace("<br>", "").replace(" ", "") == want:
                return key
    return None
