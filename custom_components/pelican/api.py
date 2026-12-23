"""Minimal client for the Pelican Wireless cloud API (api.cgi, XML)."""

from __future__ import annotations

import logging
import re
from typing import Any
import xml.etree.ElementTree as ET

import aiohttp

from .const import CONTROLLER_ATTRS, DEVICE_ATTRS, EVENT_ATTRS, READ_ATTRS

_LOGGER = logging.getLogger(__name__)


class PelicanError(Exception):
    """Generic API error."""


class PelicanAuthError(PelicanError):
    """Bad credentials."""


class PelicanConnectionError(PelicanError):
    """Pelican couldn't be reached or answered with a server error: worth retrying as is."""


# Words in Pelican's message that mean the login itself was refused. Deliberately not a bare
# "auth": "Not authorized for <object>" is a refusal of one object, not of the login.
_LOGIN_WORDS = ("password", "username", "login", "log in", "authenticat", "credential")


class PelicanApi:
    """Talks to https://<site>.officeclimatecontrol.net/api.cgi."""

    def __init__(self, session: aiohttp.ClientSession, site: str, username: str, password: str) -> None:
        self._session = session
        self._host = f"{site}.officeclimatecontrol.net"
        self._url = f"https://{self._host}/api.cgi"
        self._username = username
        self._password = password

    def _mask(self, text: str) -> str:
        """The text with the password and username replaced, so it is safe in logs and errors.

        Also their whitespace-collapsed forms, since messages are collapsed to one line.
        """
        for secret in (self._password, self._username):
            if not secret:
                continue
            for form in {secret, " ".join(secret.split())}:
                if form.strip():
                    text = text.replace(form, "***")
        return text

    def _one_line(self, text: str) -> str:
        """Masked first, then collapsed, then masked again: no form of a credential survives."""
        return self._mask(" ".join(self._mask(text).split()))

    def _snippet(self, text: str) -> str:
        """Short, single-line excerpt of a response body, with credentials masked."""
        return self._one_line(re.sub(r"<[^>]*>", " ", text))[:200] or "(empty response)"

    async def _request(self, params: dict[str, str]) -> ET.Element:
        query = {"username": self._username, "password": self._password, **params}
        # Error texts never include the request URL: it carries the password.
        try:
            async with self._session.get(self._url, params=query, timeout=aiohttp.ClientTimeout(total=20)) as resp:
                status = resp.status
                text = await resp.text(errors="replace")
        except TimeoutError as err:
            raise PelicanConnectionError(f"Timed out connecting to {self._host}") from err
        except aiohttp.ClientError as err:
            raise PelicanConnectionError(f"Could not connect to {self._host} ({type(err).__name__})") from err

        try:
            root = ET.fromstring(text)
        except ET.ParseError as err:
            # Not Pelican's API answering (a server error page, a proxy, maintenance): transient.
            if status >= 400:
                raise PelicanConnectionError(f"HTTP {status} from {self._host}: {self._snippet(text)}") from err
            raise PelicanConnectionError(f"Unexpected (non-XML) response from Pelican: {self._snippet(text)}") from err

        success = (root.findtext("success") or "0").strip()
        message = self._one_line(root.findtext("message") or "")[:300]
        if status >= 400 or success != "1":
            _LOGGER.debug("Pelican request %s failed (HTTP %s): %s", params.get("request"), status, message)
            detail = message or self._snippet(text)
            # A server error is transient whatever it says ("Authentication service temporarily
            # unavailable" is an outage, not a wrong password): checked before the login words.
            if status >= 500:
                raise PelicanConnectionError(f"HTTP {status} from {self._host}: {detail}")
            if any(w in message.lower() for w in _LOGIN_WORDS):
                raise PelicanAuthError(message)
            raise PelicanError(f"HTTP {status} from {self._host}: {detail}" if status >= 400 else detail)
        return root

    async def get_thermostats(self, attrs: list[str] | None = READ_ATTRS) -> dict[str, dict[str, Any]]:
        """Return {serialNo: {attr: value}} for every thermostat on the site.

        attrs=None leaves out the value parameter, asking Pelican for whatever
        it returns by default.
        """
        return await self._get_objects("Thermostat", attrs)

    async def get_zone_controllers(self, attrs: list[str] = CONTROLLER_ATTRS) -> dict[str, dict[str, Any]]:
        """Return {serialNo: {attr: value}} for every zone controller (rooftop unit) on the site."""
        return await self._get_objects("ZoneController", attrs)

    async def get_devices(self) -> dict[str, dict[str, Any]]:
        """Every device on the site (thermostats, zone controllers, repeaters, gateway): type, model, uptime."""
        return await self._get_objects("Device", DEVICE_ATTRS)

    async def _get_objects(self, obj: str, attrs: list[str] | None) -> dict[str, dict[str, Any]]:
        params = {"request": "get", "object": obj}
        if attrs is not None:
            params["value"] = ";".join(attrs) + ";"
        root = await self._request(params)
        result: dict[str, dict[str, Any]] = {}
        for item in root.findall(obj):
            data = _collect(item)
            # Keyed by serial number only: a name isn't a stable identity to write to.
            serial = data.get("serialNo")
            if isinstance(serial, str) and serial.strip():
                result[serial.strip()] = data
            else:
                _LOGGER.debug("Pelican returned a %s without a serial number; skipped", obj)
        return result

    async def get_raw(self, obj: str, selection: str = "", value: str = "") -> list[dict[str, Any]]:
        """Read-only GET of any object; every returned <obj> element as a dict (for diagnostics)."""
        params = {"request": "get", "object": obj}
        if selection:
            params["selection"] = selection
        if value:
            params["value"] = value
        root = await self._request(params)
        return [_collect(item) for item in root.findall(obj)]

    async def set_raw(self, obj: str, selection: str, value: str) -> str:
        """SET on any object (for testing undocumented features); returns Pelican's message."""
        root = await self._request({"request": "set", "object": obj, "selection": selection, "value": value})
        return (root.findtext("message") or "").strip()

    async def get_events(self, selection: str = "") -> list[dict[str, Any]]:
        """Current and upcoming one-time events (ThermostatEvent), including ones made in the Pelican app."""
        try:
            return await self.get_raw("ThermostatEvent", f"origin:all;{selection}", ";".join(EVENT_ATTRS) + ";")
        except PelicanConnectionError:
            raise  # an outage can't confirm there are no events
        except PelicanError as err:
            if "no events found" in str(err).lower():
                return []
            raise

    async def set_event(self, serial: str, values: dict[str, str | int]) -> None:
        """Create (or update, for an existing eventId) a one-time event on one thermostat."""
        await self._request(
            {
                "request": "set",
                "object": "ThermostatEvent",
                "selection": f"serialNo:{serial};",
                "value": "".join(f"{k}:{v};" for k, v in values.items()),
            }
        )

    async def delete_event(self, event_id: str) -> None:
        """Delete one event by its eventId."""
        await self._request(
            {
                "request": "set",
                "object": "ThermostatEvent",
                "selection": f"eventId:{event_id};",
                "value": "delete:Yes;",
            }
        )

    async def set_attributes(self, serial: str, values: dict[str, str | int]) -> None:
        """Set attributes on one thermostat, selected by serial number."""
        value = "".join(f"{k}:{v};" for k, v in values.items())
        await self._request(
            {
                "request": "set",
                "object": "Thermostat",
                "selection": f"serialNo:{serial};",
                "value": value,
            }
        )


    async def set_controller(self, serial: str, values: dict[str, str | int]) -> None:
        """Set attributes on one zone controller (the undocumented ZoneController object), by serial number."""
        value = "".join(f"{k}:{v};" for k, v in values.items())
        await self._request(
            {
                "request": "set",
                "object": "ZoneController",
                "selection": f"serialNo:{serial};",
                "value": value,
            }
        )


def _collect(item: ET.Element) -> dict[str, Any]:
    """Fields of one object; a repeated element (e.g. one <slaves> per remote device) becomes a list."""
    data: dict[str, Any] = {}
    for child in item:
        value = _element_value(child)
        if child.tag not in data:
            data[child.tag] = value
        else:
            prev = data[child.tag]
            data[child.tag] = (prev if isinstance(prev, list) else [prev]) + (
                value if isinstance(value, list) else [value]
            )
    return data


def _element_value(elem: ET.Element) -> Any:
    """Text of a leaf element; nested elements (e.g. remote sensors) as dicts/lists."""
    children = list(elem)
    if not children:
        return (elem.text or "").strip()
    tags = [c.tag for c in children]
    if len(set(tags)) < len(tags):  # repeated child tags: a list of entries
        return [_element_value(c) if len(c) else {c.tag: (c.text or "").strip()} for c in children]
    return {c.tag: _element_value(c) for c in children}
