"""Minimal client for the Pelican Wireless cloud API (api.cgi, XML)."""

from __future__ import annotations

import logging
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
        self._url = f"https://{site}.officeclimatecontrol.net/api.cgi"
        self._username = username
        self._password = password

    async def _request(self, params: dict[str, str]) -> ET.Element:
        query = {"username": self._username, "password": self._password, **params}
        try:
            async with self._session.get(self._url, params=query, timeout=aiohttp.ClientTimeout(total=20)) as resp:
                resp.raise_for_status()
                text = await resp.text()
        except aiohttp.ClientError as err:
            raise PelicanError(f"Connection error: {err}") from err

        try:
            root = ET.fromstring(text)
        except ET.ParseError as err:
            raise PelicanError("Unexpected (non-XML) response from Pelican") from err

        success = (root.findtext("success") or "0").strip()
        message = (root.findtext("message") or "").strip()
        if success != "1":
            if any(w in message.lower() for w in ("password", "username", "login", "auth")):
                raise PelicanAuthError(message)
            raise PelicanError(message or "Request failed")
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
