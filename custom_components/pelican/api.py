"""Minimal client for the Pelican Wireless cloud API (api.cgi, XML)."""

from __future__ import annotations

import logging
import re
from typing import Any
import xml.etree.ElementTree as ET

import aiohttp

from .const import READ_ATTRS

_LOGGER = logging.getLogger(__name__)


class PelicanError(Exception):
    """Generic API error."""


class PelicanAuthError(PelicanError):
    """Bad credentials."""


class PelicanApi:
    """Talks to https://<site>.officeclimatecontrol.net/api.cgi."""

    def __init__(self, session: aiohttp.ClientSession, site: str, username: str, password: str) -> None:
        self._session = session
        self._host = f"{site}.officeclimatecontrol.net"
        self._url = f"https://{self._host}/api.cgi"
        self._username = username
        self._password = password

    def _snippet(self, text: str) -> str:
        """Short, single-line excerpt of a response body, with credentials masked."""
        plain = " ".join(re.sub(r"<[^>]*>", " ", text).split())
        for secret in (self._password, self._username):
            if secret:
                plain = plain.replace(secret, "***")
        return plain[:200] or "(empty response)"

    async def _request(self, params: dict[str, str]) -> ET.Element:
        query = {"username": self._username, "password": self._password, **params}
        # Error texts never include the request URL: it carries the password.
        try:
            async with self._session.get(self._url, params=query, timeout=aiohttp.ClientTimeout(total=20)) as resp:
                status = resp.status
                text = await resp.text(errors="replace")
        except TimeoutError as err:
            raise PelicanError(f"Timed out connecting to {self._host}") from err
        except aiohttp.ClientError as err:
            raise PelicanError(f"Could not connect to {self._host} ({type(err).__name__})") from err

        try:
            root = ET.fromstring(text)
        except ET.ParseError as err:
            if status >= 400:
                raise PelicanError(f"HTTP {status} from {self._host}: {self._snippet(text)}") from err
            raise PelicanError(f"Unexpected (non-XML) response from Pelican: {self._snippet(text)}") from err

        success = (root.findtext("success") or "0").strip()
        message = (root.findtext("message") or "").strip()
        if status >= 400 or success != "1":
            _LOGGER.debug("Pelican request %s failed (HTTP %s): %s", params.get("request"), status, message)
            if any(w in message.lower() for w in ("password", "username", "login", "auth")):
                raise PelicanAuthError(message)
            detail = message or self._snippet(text)
            raise PelicanError(f"HTTP {status} from {self._host}: {detail}" if status >= 400 else detail)
        return root

    async def get_thermostats(self, attrs: list[str] | None = READ_ATTRS) -> dict[str, dict[str, Any]]:
        """Return {serialNo: {attr: value}} for every thermostat on the site.

        attrs=None leaves out the value parameter, asking Pelican for whatever
        it returns by default.
        """
        params = {"request": "get", "object": "Thermostat"}
        if attrs is not None:
            params["value"] = ";".join(attrs) + ";"
        root = await self._request(params)
        result: dict[str, dict[str, Any]] = {}
        for tstat in root.findall("Thermostat"):
            data: dict[str, Any] = {}
            for child in tstat:
                value = _element_value(child)
                if child.tag not in data:
                    data[child.tag] = value
                else:  # repeated element (e.g. one <slaves> per remote device): keep them all
                    prev = data[child.tag]
                    data[child.tag] = (prev if isinstance(prev, list) else [prev]) + (
                        value if isinstance(value, list) else [value]
                    )
            serial = data.get("serialNo") or data.get("name")
            if isinstance(serial, str) and serial:
                result[serial] = data
        return result

    async def probe(self, obj: str) -> str:
        """Diagnostics: GET an object with no selection/value and return a short, masked summary."""
        try:
            root = await self._request({"request": "get", "object": obj})
        except PelicanError as err:
            return f"refused: {err}"
        items = [c for c in root if c.tag not in ("success", "message")]
        parts = [f"{len(items)} element(s)"]
        for item in items[:3]:
            fields = "; ".join(f"{c.tag}={(c.text or '').strip()}" if not len(c) else f"{c.tag}=[...]" for c in item)
            parts.append(f"<{item.tag}> {fields}")
        return self._snippet_plain(" | ".join(parts), 1500)

    def _snippet_plain(self, text: str, limit: int) -> str:
        for secret in (self._password, self._username):
            if secret:
                text = text.replace(secret, "***")
        return text[:limit]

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


def _element_value(elem: ET.Element) -> Any:
    """Text of a leaf element; nested elements (e.g. remote sensors) as dicts/lists."""
    children = list(elem)
    if not children:
        return (elem.text or "").strip()
    tags = [c.tag for c in children]
    if len(set(tags)) < len(tags):  # repeated child tags: a list of entries
        return [_element_value(c) if len(c) else {c.tag: (c.text or "").strip()} for c in children]
    return {c.tag: _element_value(c) for c in children}
