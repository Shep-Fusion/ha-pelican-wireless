"""Services: one-time Pelican events (create, list, delete), read-only API requests and history queries.

Pelican's API can write a thermostat's recurring schedule but not read it back, so Home
Assistant manages comfort periods as one-time events instead: Pelican stores and runs
them itself, and they can be read back to check and deleted. Outside an event the
thermostat follows its normal Pelican schedule.
"""

from __future__ import annotations

from datetime import date
import logging
from typing import Any

import voluptuous as vol

from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.service import async_register_admin_service

from .api import PelicanError
from .const import DOMAIN
from .history import MAX_ROWS_DEFAULT, MAX_ROWS_LIMIT, HistoryError, run_query
from .schedule import ScheduleError, event_mismatches, event_values, fmt_time, parse_time

_LOGGER = logging.getLogger(__name__)

SERVICE_GET_EVENTS = "get_events"
SERVICE_SET_EVENT = "set_event"
SERVICE_DELETE_EVENT = "delete_event"
SERVICE_API_GET = "api_get"
SERVICE_API_SET = "api_set"
SERVICE_HISTORY_QUERY = "history_query"
INFLUXDB_DOMAIN = "influxdb"

GET_EVENTS_SCHEMA = vol.Schema({vol.Optional("entity_id"): cv.entity_ids})
SET_EVENT_SCHEMA = vol.Schema(
    {
        vol.Required("entity_id"): cv.entity_ids,
        vol.Required("date"): cv.date,
        vol.Required("start"): cv.string,
        vol.Required("end"): cv.string,
        vol.Required("system"): cv.string,
        vol.Optional("heat"): vol.Coerce(float),
        vol.Optional("cool"): vol.Coerce(float),
        vol.Optional("fan"): cv.string,
        vol.Optional("keypad"): cv.string,
        vol.Optional("title", default="Home Assistant"): cv.string,
    }
)
DELETE_EVENT_SCHEMA = vol.Schema(
    {
        vol.Optional("event_id"): vol.All(cv.ensure_list, [cv.string]),
        vol.Optional("entity_id"): cv.entity_ids,
        vol.Optional("date"): cv.date,
    }
)
API_GET_SCHEMA = vol.Schema(
    {
        vol.Required("object"): cv.string,
        vol.Optional("selection", default=""): cv.string,
        vol.Optional("value", default=""): cv.string,
    }
)

API_SET_SCHEMA = vol.Schema(
    {
        vol.Required("object"): cv.string,
        vol.Required("selection"): cv.string,
        vol.Required("value"): cv.string,
    }
)

HISTORY_QUERY_SCHEMA = vol.Schema(
    {
        vol.Required("query"): cv.string,
        vol.Optional("database"): cv.string,
        vol.Optional("max_rows", default=MAX_ROWS_DEFAULT): vol.All(
            vol.Coerce(int), vol.Range(min=1, max=MAX_ROWS_LIMIT)
        ),
    }
)


def _influx_connection(hass: HomeAssistant) -> dict[str, Any]:
    """The connection the InfluxDB integration was set up with (v1 only)."""
    entries = hass.config_entries.async_entries(INFLUXDB_DOMAIN)
    v1 = [e for e in entries if str(e.data.get("api_version", "1")) == "1"]
    if not v1:
        if entries:
            raise ServiceValidationError("history_query supports InfluxDB v1 only")
        raise ServiceValidationError("Set up the InfluxDB integration first")
    return dict(v1[0].data)


def event_id(serial: str, day: date, start_minutes: int) -> str:
    """Home Assistant's events get predictable ids, so the same request updates rather than duplicates."""
    return f"ha-{serial}-{day:%Y%m%d}-{start_minutes // 60:02d}{start_minutes % 60:02d}"


def _coordinators(hass: HomeAssistant) -> list[Any]:
    return [
        e.runtime_data
        for e in hass.config_entries.async_entries(DOMAIN)
        if getattr(e, "runtime_data", None) is not None
    ]


def _api(hass: HomeAssistant) -> Any:
    coordinators = _coordinators(hass)
    if not coordinators:
        raise ServiceValidationError("Pelican Wireless is not loaded")
    return coordinators[0].api


def _resolve(hass: HomeAssistant, entity_ids: list[str]) -> list[tuple[str, Any, str]]:
    """climate entity ids -> (entity_id, coordinator, serial)."""
    registry = er.async_get(hass)
    out = []
    for entity_id in entity_ids:
        entry = registry.async_get(entity_id)
        if entry is None or entry.platform != DOMAIN or entry.domain != "climate":
            raise ServiceValidationError(f"{entity_id} is not a Pelican thermostat")
        serial = entry.unique_id.removeprefix("pelican_")
        coordinator = next((c for c in _coordinators(hass) if serial in (c.data or {})), None)
        if coordinator is None:
            raise ServiceValidationError(f"{entity_id} is not loaded")
        out.append((entity_id, coordinator, serial))
    return out


def _serial_to_entity(hass: HomeAssistant) -> dict[str, str]:
    registry = er.async_get(hass)
    return {
        e.unique_id.removeprefix("pelican_"): e.entity_id
        for e in registry.entities.values()
        if e.platform == DOMAIN and e.domain == "climate"
    }


async def _events(api: Any, selection: str = "") -> list[dict[str, Any]]:
    try:
        return await api.get_events(selection)
    except PelicanError as err:
        raise HomeAssistantError(f"Pelican refused to list events: {err}") from err


def async_setup_services(hass: HomeAssistant) -> None:
    if hass.services.has_service(DOMAIN, SERVICE_GET_EVENTS):
        return

    async def get_events(call: ServiceCall) -> ServiceResponse:
        api = _api(hass)
        names = _serial_to_entity(hass)
        if call.data.get("entity_id"):
            items = []
            for _, coordinator, serial in _resolve(hass, call.data["entity_id"]):
                items += await _events(coordinator.api, f"serialNo:{serial};")
        else:
            items = await _events(api)
        for item in items:
            item["entity_id"] = names.get(str(item.get("serialNo", "")))
        return {"count": len(items), "events": items}

    async def set_event(call: ServiceCall) -> ServiceResponse:
        try:
            start, end = parse_time(call.data["start"]), parse_time(call.data["end"])
            settings = event_values({k: call.data.get(k) for k in ("system", "heat", "cool", "fan", "keypad")})
        except ScheduleError as err:
            raise ServiceValidationError(str(err)) from err
        if end <= start:
            raise ServiceValidationError("The event must end after it starts, on the same day (Pelican events can't cross midnight)")
        day: date = call.data["date"]
        result: dict[str, Any] = {}
        for entity_id, coordinator, serial in _resolve(hass, call.data["entity_id"]):
            eid = event_id(serial, day, start)
            values = {
                "eventId": eid,
                "title": call.data["title"],
                "startDate": day.isoformat(),
                "startTime": fmt_time(start),  # HH:MM; Pelican misreads HH:MM:SS
                "endTime": fmt_time(end),
                **settings,
            }
            zone: dict[str, Any] = {"event_id": eid, "sent": values}
            try:
                await coordinator.api.set_event(serial, values)
            except PelicanError as err:
                zone.update(written=False, verified=False, error=str(err))
                result[entity_id] = zone
                continue
            # Written: from here on a failure only means it couldn't be checked, and the
            # remaining thermostats still get their event.
            try:
                found = next(
                    (e for e in await _events(coordinator.api, f"serialNo:{serial};") if e.get("eventId") == eid),
                    None,
                )
            except HomeAssistantError as err:
                zone.update(written=True, verified=None, error=f"Written, but couldn't read it back to check: {err}")
                result[entity_id] = zone
                continue
            zone["written"] = True
            zone["pelican"] = found
            zone["problems"] = event_mismatches(values, found)
            zone["verified"] = not zone["problems"]
            if not zone["verified"]:
                _LOGGER.warning("Pelican event %s for %s did not check out: %s", eid, entity_id, zone["problems"])
            result[entity_id] = zone
        return result

    async def delete_event(call: ServiceCall) -> ServiceResponse:
        api = _api(hass)
        ids: list[str] = list(call.data.get("event_id", []))
        errors: dict[str, str] = {}
        if call.data.get("entity_id"):
            day: date | None = call.data.get("date")
            for entity_id, coordinator, serial in _resolve(hass, call.data["entity_id"]):
                try:
                    found = await _events(coordinator.api, f"serialNo:{serial};")
                except HomeAssistantError as err:
                    errors[entity_id] = str(err)
                    continue
                for e in found:
                    eid = str(e.get("eventId", ""))
                    if not eid.startswith("ha-"):
                        continue  # only Home Assistant's own events, never ones made in the Pelican app
                    if day is None or eid.split("-")[2:3] == [f"{day:%Y%m%d}"]:
                        ids.append(eid)
        if not ids:
            return {"deleted": [], "remaining": [], "errors": errors}
        for eid in ids:
            try:
                await api.delete_event(eid)
            except PelicanError as err:
                errors[eid] = str(err)
        try:
            left = {str(e.get("eventId")) for e in await _events(api)}
        except HomeAssistantError as err:
            # The deletes were sent; only the check failed.
            return {
                "deleted": None,
                "sent": [i for i in ids if i not in errors],
                "remaining": None,
                "errors": errors,
                "check_error": f"Couldn't list events afterwards to check: {err}",
            }
        return {
            "deleted": [i for i in ids if i not in left and i not in errors],
            "remaining": [i for i in ids if i in left],
            "errors": errors,
        }

    async def api_get(call: ServiceCall) -> ServiceResponse:
        try:
            items = await _api(hass).get_raw(call.data["object"], call.data["selection"], call.data["value"])
        except PelicanError as err:
            raise HomeAssistantError(f"Pelican refused the request: {err}") from err
        return {"count": len(items), "items": items}

    async def api_set(call: ServiceCall) -> ServiceResponse:
        obj, selection, value = call.data["object"], call.data["selection"], call.data["value"]
        _LOGGER.warning("Raw Pelican set request: object=%s selection=%s value=%s", obj, selection, value)
        try:
            message = await _api(hass).set_raw(obj, selection, value)
        except PelicanError as err:
            raise HomeAssistantError(f"Pelican refused the request: {err}") from err
        for coordinator in _coordinators(hass):
            await coordinator.async_request_refresh()
        return {"message": message}

    async def history_query(call: ServiceCall) -> ServiceResponse:
        try:
            return await run_query(
                async_get_clientsession(hass),
                _influx_connection(hass),
                call.data["query"],
                call.data.get("database"),
                call.data["max_rows"],
            )
        except HistoryError as err:
            raise HomeAssistantError(f"InfluxDB: {err}") from err

    hass.services.async_register(
        DOMAIN, SERVICE_GET_EVENTS, get_events, GET_EVENTS_SCHEMA, supports_response=SupportsResponse.ONLY
    )
    # Changing the building's settings and raw reads are for administrators only.
    async_register_admin_service(
        hass, DOMAIN, SERVICE_SET_EVENT, set_event, SET_EVENT_SCHEMA, supports_response=SupportsResponse.OPTIONAL
    )
    async_register_admin_service(
        hass, DOMAIN, SERVICE_DELETE_EVENT, delete_event, DELETE_EVENT_SCHEMA, supports_response=SupportsResponse.OPTIONAL
    )
    async_register_admin_service(
        hass, DOMAIN, SERVICE_API_GET, api_get, API_GET_SCHEMA, supports_response=SupportsResponse.ONLY
    )
    async_register_admin_service(
        hass, DOMAIN, SERVICE_API_SET, api_set, API_SET_SCHEMA, supports_response=SupportsResponse.OPTIONAL
    )
    async_register_admin_service(
        hass, DOMAIN, SERVICE_HISTORY_QUERY, history_query, HISTORY_QUERY_SCHEMA, supports_response=SupportsResponse.ONLY
    )
