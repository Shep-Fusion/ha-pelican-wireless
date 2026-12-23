"""Public emergency alerts from FEMA's IPAWS All-Hazards Information Feed.

The feed is open: no registration or PIN (FEMA dropped the PIN in February 2024). It returns
CAP 1.2 XML for every alert sent through IPAWS in the last 30 minutes. FEMA asks for at most
one request every two minutes, and that alerts are shown as issued (never altered or used
for advertising).

This module has no Home Assistant imports, so it can be tested on its own.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import math
from typing import Any
import xml.etree.ElementTree as ET

import aiohttp

FEED_URLS = {
    "production": "https://apps.fema.gov/IPAWSOPEN_EAS_SERVICE/rest/public/recent/{since}",
    "test": "https://tdl.apps.fema.gov/IPAWSOPEN_EAS_SERVICE/rest/public/recent/{since}",
}
CAP_NS = "urn:oasis:names:tc:emergency:cap:1.2"
_NS = {"cap": CAP_NS}
TIMEOUT_SECONDS = 30
TEXT_LIMIT = 2000  # description and instruction are kept up to this many characters


class IpawsError(Exception):
    """The feed could not be read."""


def feed_url(environment: str, since: datetime) -> str:
    stamp = since.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return FEED_URLS[environment].format(since=stamp)


async def fetch(session: aiohttp.ClientSession, environment: str, since: datetime) -> list[dict[str, Any]]:
    """Every alert on the feed sent after `since`."""
    try:
        async with session.get(
            feed_url(environment, since), timeout=aiohttp.ClientTimeout(total=TIMEOUT_SECONDS)
        ) as resp:
            if resp.status != 200:
                raise IpawsError(f"FEMA IPAWS feed answered HTTP {resp.status}")
            text = await resp.text()
    except (aiohttp.ClientError, TimeoutError) as err:
        raise IpawsError(f"Could not reach the FEMA IPAWS feed: {err}") from err
    return parse_alerts(text)


def _text(el: ET.Element | None, tag: str) -> str:
    if el is None:
        return ""
    found = el.find(f"cap:{tag}", _NS)
    return (found.text or "").strip() if found is not None and found.text else ""


def parse_time(value: str) -> datetime | None:
    try:
        when = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _pick_info(alert: ET.Element) -> ET.Element | None:
    """The English <info> block (every IPAWS alert has one), else the first."""
    infos = alert.findall("cap:info", _NS)
    for info in infos:
        if _text(info, "language").lower().startswith("en"):
            return info
    return infos[0] if infos else None


def _polygon(text: str) -> list[tuple[float, float]]:
    points = []
    for pair in text.split():
        lat, _, lon = pair.partition(",")
        try:
            points.append((float(lat), float(lon)))
        except ValueError:
            return []
    return points if len(points) >= 3 else []


def _circle(text: str) -> tuple[float, float, float] | None:
    centre, _, radius = text.strip().partition(" ")
    lat, _, lon = centre.partition(",")
    try:
        return float(lat), float(lon), float(radius)
    except ValueError:
        return None


def parse_alerts(xml_text: str) -> list[dict[str, Any]]:
    """CAP alerts as plain dicts. Malformed alerts are skipped, not fatal."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as err:
        raise IpawsError("The FEMA IPAWS feed did not answer with XML") from err
    alerts = []
    for el in root.iter(f"{{{CAP_NS}}}alert"):
        identifier = _text(el, "identifier")
        if not identifier:
            continue
        info = _pick_info(el)
        expires = [parse_time(_text(i, "expires")) for i in el.findall("cap:info", _NS)]
        areas = []
        for area in info.findall("cap:area", _NS) if info is not None else []:
            areas.append(
                {
                    "description": _text(area, "areaDesc"),
                    "polygons": [p for p in (_polygon(x.text or "") for x in area.findall("cap:polygon", _NS)) if p],
                    "circles": [c for c in (_circle(x.text or "") for x in area.findall("cap:circle", _NS)) if c],
                    "same": [
                        _text(g, "value")
                        for g in area.findall("cap:geocode", _NS)
                        if _text(g, "valueName").upper() == "SAME"
                    ],
                }
            )
        alerts.append(
            {
                "identifier": identifier,
                "sender": _text(el, "sender"),
                "sent": parse_time(_text(el, "sent")),
                "status": _text(el, "status"),
                "msg_type": _text(el, "msgType"),
                "scope": _text(el, "scope"),
                "references": [r.split(",")[1] for r in _text(el, "references").split() if r.count(",") >= 2],
                "event": _text(info, "event"),
                "event_codes": sorted(
                    {_text(c, "value").upper() for c in (info.findall("cap:eventCode", _NS) if info is not None else []) if _text(c, "value")}
                ),
                "response_types": [
                    (r.text or "").strip() for r in (info.findall("cap:responseType", _NS) if info is not None else []) if r.text
                ],
                "headline": _text(info, "headline"),
                "description": _text(info, "description")[:TEXT_LIMIT],
                "instruction": _text(info, "instruction")[:TEXT_LIMIT],
                "severity": _text(info, "severity"),
                "urgency": _text(info, "urgency"),
                "certainty": _text(info, "certainty"),
                "sender_name": _text(info, "senderName"),
                "expires": max((e for e in expires if e), default=None),
                "areas": areas,
            }
        )
    return alerts


def parse_codes(raw: str) -> list[str]:
    """'048201, 6075' -> ['048201', '006075']: six-digit SAME codes (a leading 0 = whole county)."""
    codes = []
    for part in raw.replace(";", ",").replace(" ", ",").split(","):
        digits = part.strip()
        if digits.isdigit() and len(digits) <= 6:
            codes.append(digits.zfill(6))
    return codes


def _same_match(alert_code: str, wanted: str) -> bool:
    """Same county, and the alert covers the wanted part of it (or the whole county)."""
    if len(alert_code) != 6 or not alert_code.isdigit() or alert_code[1:] != wanted[1:]:
        return False
    return alert_code[0] == "0" or wanted[0] == "0" or alert_code[0] == wanted[0]


def _in_polygon(lat: float, lon: float, polygon: list[tuple[float, float]]) -> bool:
    inside = False
    j = len(polygon) - 1
    for i, (yi, xi) in enumerate(polygon):
        yj, xj = polygon[j]
        if (yi > lat) != (yj > lat) and lon < (xj - xi) * (lat - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def _km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 6371.0 * 2 * math.asin(math.sqrt(a))


def _segment_km(home: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> float:
    """Shortest distance from home to the segment a-b, on a flat local map (fine at these scales)."""
    k_lat, k_lon = 110.574, 111.320 * math.cos(math.radians(home[0]))
    ax, ay = (a[1] - home[1]) * k_lon, (a[0] - home[0]) * k_lat
    bx, by = (b[1] - home[1]) * k_lon, (b[0] - home[0]) * k_lat
    dx, dy = bx - ax, by - ay
    length = dx * dx + dy * dy
    t = 0.0 if length == 0 else max(0.0, min(1.0, -(ax * dx + ay * dy) / length))
    return math.hypot(ax + t * dx, ay + t * dy)


def distance_km(alert: dict[str, Any], home: tuple[float, float] | None) -> float | None:
    """How far home is from the nearest edge of the alert's drawn areas: 0 inside one.

    None without a home location or without any polygon or circle (a whole-county alert).
    """
    if home is None:
        return None
    best: float | None = None
    for area in alert["areas"]:
        for poly in area["polygons"]:
            if _in_polygon(home[0], home[1], poly):
                return 0.0
            edges = list(zip(poly, poly[1:] + poly[:1]))
            d = min(_segment_km(home, a, b) for a, b in edges)
            best = d if best is None else min(best, d)
        for lat, lon, radius in area["circles"]:
            d = max(0.0, _km(home[0], home[1], lat, lon) - radius)
            best = d if best is None else min(best, d)
    return best


def coverage(alert: dict[str, Any], codes: list[str], home: tuple[float, float] | None) -> tuple[bool, bool]:
    """(in_area, at_home) for an alert.

    in_area: one of its areas names a wanted county (SAME code), or its shape covers home.
    at_home: an area's polygon or circle covers home; or the area has no shape and names a
    wanted county, so it covers that whole county.
    """
    in_area = at_home = False
    for area in alert["areas"]:
        named = any(_same_match(c, w) for c in area["same"] for w in codes)
        shaped = bool(area["polygons"] or area["circles"])
        covers = home is not None and (
            any(_in_polygon(home[0], home[1], p) for p in area["polygons"])
            or any(_km(home[0], home[1], c[0], c[1]) <= c[2] for c in area["circles"])
        )
        if named or covers:
            in_area = True
        if covers or (named and not shaped):
            at_home = True
    return in_area, at_home


def relevant(alert: dict[str, Any]) -> bool:
    """Real, public alerts and updates. Cancels only retire what they reference."""
    return (
        alert["status"].lower() == "actual"
        and alert["scope"].lower() == "public"
        and alert["msg_type"].lower() in ("alert", "update")
    )


def merge(
    active: dict[str, dict[str, Any]],
    incoming: list[dict[str, Any]],
    codes: list[str],
    home: tuple[float, float] | None,
    now: datetime,
    everything: bool = False,
    ended: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Fold new feed alerts into `active` (by identifier). Returns the ones added.

    Updates and cancels retire the alerts they reference; expired alerts are dropped quietly
    (an expiry time is the issuer's estimate, not an all-clear). An added update carries the
    alerts it replaced in "replaces". When `ended` is given, it collects the cancels of alerts
    being tracked, and updates that no longer cover the area, each with the alerts it retired.
    With `everything` (the test feed), area filtering is skipped.
    """
    added = []
    for alert in sorted(incoming, key=lambda a: a["sent"] or now):
        kind = alert["msg_type"].lower()
        retired = []
        if kind in ("update", "cancel"):
            for ref in alert["references"]:
                if (old := active.pop(ref, None)) is not None:
                    retired.append(old)
        replaces = [{"identifier": r["identifier"], "event": r["event"], "headline": r["headline"]} for r in retired]
        if kind == "cancel":
            if retired and ended is not None:
                ended.append({**alert, "replaces": replaces, "in_area": True})
            continue
        if not relevant(alert) or alert["identifier"] in active:
            continue
        if alert["expires"] and alert["expires"] <= now:
            continue
        in_area, at_home = coverage(alert, codes, home)
        if not (in_area or everything):
            if retired and ended is not None:
                ended.append({**alert, "replaces": replaces, "in_area": False})
            continue
        stored = {
            **alert, "in_area": in_area, "at_home": at_home, "distance_km": distance_km(alert, home), "replaces": replaces,
        }
        active[alert["identifier"]] = stored
        added.append(stored)
    for identifier in [i for i, a in active.items() if a["expires"] and a["expires"] <= now]:
        del active[identifier]
    return added


def summary(alert: dict[str, Any]) -> dict[str, Any]:
    """What entities and events show: plain values, times as ISO text."""
    return {
        "identifier": alert["identifier"],
        "event": alert["event"],
        "event_codes": alert.get("event_codes", []),
        "response_types": alert.get("response_types", []),
        "headline": alert["headline"],
        "severity": alert["severity"],
        "urgency": alert["urgency"],
        "certainty": alert["certainty"],
        "sender_name": alert["sender_name"],
        "area": "; ".join(a["description"] for a in alert["areas"] if a["description"]),
        "at_building": bool(alert.get("at_home")),
        "distance_mi": None if alert.get("distance_km") is None else round(alert["distance_km"] * 0.621371, 2),
        "sent": alert["sent"].isoformat() if alert["sent"] else None,
        "expires": alert["expires"].isoformat() if alert["expires"] else None,
        "instruction": alert["instruction"],
        "description": alert["description"],
        # Alert, Update or Cancel; an update or cancel lists the alerts it replaced.
        "msg_type": alert.get("msg_type", ""),
        "replaces": list(alert.get("replaces") or []),
    }


def to_store(active: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {**a, "sent": a["sent"].isoformat() if a["sent"] else None, "expires": a["expires"].isoformat() if a["expires"] else None}
        for a in active.values()
    ]


def from_store(items: list[dict[str, Any]] | None) -> dict[str, dict[str, Any]]:
    active = {}
    for item in items or []:
        try:
            active[item["identifier"]] = {
                **item,
                "sent": parse_time(item.get("sent") or ""),
                "expires": parse_time(item.get("expires") or ""),
                "areas": [{**a, "polygons": [[tuple(p) for p in poly] for poly in a["polygons"]], "circles": [tuple(c) for c in a["circles"]]} for a in item["areas"]],
            }
        except (KeyError, TypeError):
            continue
    return active


def first_since(now: datetime) -> datetime:
    """On startup, look back an hour (the feed only holds the last 30 minutes)."""
    return now - timedelta(hours=1)
