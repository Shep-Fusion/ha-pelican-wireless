"""Minimal client for the Pelican Wireless cloud API (api.cgi, XML)."""

from __future__ import annotations

import logging
import re
from typing import Any
import xml.etree.ElementTree as ET

import aiohttp

from .const import CONTROLLER_ATTRS, READ_ATTRS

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
        return await self._get_objects("Thermostat", attrs)

    async def get_zone_controllers(self, attrs: list[str] = CONTROLLER_ATTRS) -> dict[str, dict[str, Any]]:
        """Return {serialNo: {attr: value}} for every zone controller (rooftop unit) on the site."""
        return await self._get_objects("ZoneController", attrs)

    async def _get_objects(self, obj: str, attrs: list[str] | None) -> dict[str, dict[str, Any]]:
        params = {"request": "get", "object": obj}
        if attrs is not None:
            params["value"] = ";".join(attrs) + ";"
        root = await self._request(params)
        result: dict[str, dict[str, Any]] = {}
        for item in root.findall(obj):
            data = _collect(item)
            serial = data.get("serialNo") or data.get("name")
            if isinstance(serial, str) and serial:
                result[serial] = data
        return result

    async def probe(self, params: dict[str, str]) -> list[str]:
        """Diagnostics: run one GET; return short, masked lines (one per element field)."""
        try:
            root = await self._request({"request": "get", **params})
        except PelicanError as err:
            return [f"REFUSED: {err}"]
        items = [c for c in root if c.tag not in ("success", "message")]
        message = (root.findtext("message") or "").strip()
        lines = [f"OK, {len(items)} element(s)" + (f", message={message}" if message else "")]
        for i, item in enumerate(items[:3], 1):
            empty = []
            for c in item:
                value = _flatten(c)
                if value:
                    lines.append(f"#{i} <{item.tag}> {c.tag} = {value}"[:600])
                else:
                    empty.append(c.tag)
            if empty:
                lines.append(f"#{i} <{item.tag}> empty: {', '.join(empty)}"[:600])
        return [self._mask(line) for line in lines]

    async def remote_history(self, params: dict[str, str]) -> list[str]:
        """Diagnostics: per run status, how each remote device's value was distributed (one line per device)."""
        try:
            root = await self._request({"request": "get", **params})
        except PelicanError as err:
            return [f"REFUSED: {err}"]
        lines = []
        for item in (c for c in root if c.tag not in ("success", "message")):
            name = (item.findtext("name") or "?").strip()
            stats: dict[str, dict[str, list[float]]] = {}
            records = 0
            for rec in item:
                if not len(rec):
                    continue
                records += 1
                run = (rec.findtext("runStatus") or "?").strip()
                for slave in rec.iter("slaves"):
                    kind = (slave.findtext("type") or "?").strip()
                    try:
                        value = float((slave.findtext("value") or "").strip())
                    except ValueError:
                        continue
                    stats.setdefault(kind, {}).setdefault(run, []).append(value)
            if not stats:
                lines.append(self._mask(f"{name}: {records} records, no remote device values"))
            for kind, by_run in stats.items():
                parts = []
                for run, vals in sorted(by_run.items()):
                    distinct = sorted(set(vals))
                    shown = ",".join(f"{v:g}" for v in distinct[:8]) + ("…" if len(distinct) > 8 else "")
                    parts.append(f"{run} n={len(vals)} min={min(vals):g} max={max(vals):g} avg={sum(vals)/len(vals):.1f} [{shown}]")
                lines.append(self._mask(f"{name} / {kind}: " + " | ".join(parts))[:900])
        return lines or ["OK, nothing returned"]

    def _mask(self, text: str) -> str:
        for secret in (self._password, self._username):
            if secret:
                text = text.replace(secret, "***")
        return text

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


def _flatten(elem: ET.Element) -> str:
    """One-line text of an element, including nested children."""
    if not len(elem):
        return (elem.text or "").strip()
    inner = ", ".join(f"{c.tag}:{_flatten(c)}" for c in elem)
    return "{" + inner + "}"
