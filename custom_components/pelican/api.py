"""Minimal client for the Pelican Wireless cloud API (api.cgi, XML)."""

from __future__ import annotations

import logging
import re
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

    async def get_thermostats(self) -> dict[str, dict[str, str]]:
        """Return {serialNo: {attr: value}} for every thermostat on the site."""
        root = await self._request(
            {"request": "get", "object": "Thermostat", "value": ";".join(READ_ATTRS) + ";"}
        )
        result: dict[str, dict[str, str]] = {}
        for tstat in root.findall("Thermostat"):
            data = {child.tag: (child.text or "").strip() for child in tstat}
            serial = data.get("serialNo") or data.get("name")
            if serial:
                result[serial] = data
        return result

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
