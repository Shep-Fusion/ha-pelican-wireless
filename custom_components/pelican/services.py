"""Services: one-time Pelican events (create, list, delete), read-only API requests, and history queries, exports and imports.

Pelican's API can write a thermostat's recurring schedule but not read it back, so Home
Assistant manages comfort periods as one-time events instead: Pelican stores and runs
them itself, and they can be read back to check and deleted. Outside an event the
thermostat follows its normal Pelican schedule.
"""

from __future__ import annotations

from datetime import date
import logging
import re
from typing import Any

import voluptuous as vol

from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.util import dt as dt_util

from .api import PelicanError
from .const import DOMAIN
from .emergency import activation_record, forward_decision
from .export import ExportError, export_history
from .history import MAX_ROWS_DEFAULT, MAX_ROWS_LIMIT, HistoryError, run_query
from .history_import import Target, import_history
from .schedule import ScheduleError, event_mismatches, event_values, fmt_time, parse_time

_LOGGER = logging.getLogger(__name__)

SERVICE_GET_EVENTS = "get_events"
SERVICE_SET_EVENT = "set_event"
SERVICE_DELETE_EVENT = "delete_event"
SERVICE_API_GET = "api_get"
SERVICE_API_SET = "api_set"
SERVICE_HISTORY_QUERY = "history_query"
SERVICE_EXPORT_HISTORY = "export_history"
SERVICE_IMPORT_HISTORY = "import_history"
SERVICE_ACTIVATE_EMERGENCY = "activate_emergency"
SERVICE_CHECK_EMAIL = "check_emergency_email"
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
        vol.Optional("site"): cv.string,
        vol.Required("object"): cv.string,
        vol.Optional("selection", default=""): cv.string,
        vol.Optional("value", default=""): cv.string,
    }
)

ACTIVATE_EMERGENCY_SCHEMA = vol.Schema(
    {
        vol.Required("action"): vol.In(["shelter", "shutdown", "lock_keypads"]),
        vol.Optional("source", default="manual"): cv.string,
        vol.Optional("reason", default=""): cv.string,
        vol.Optional("email_sender", default=""): cv.string,
        vol.Optional("email_headers"): dict,
    }
)
CHECK_EMAIL_SCHEMA = vol.Schema({vol.Required("sender"): cv.string, vol.Optional("headers"): dict})
API_SET_SCHEMA = vol.Schema(
    {
        vol.Optional("site"): cv.string,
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
            raise ServiceValidationError("Only InfluxDB v1 is supported")
        raise ServiceValidationError("Set up the InfluxDB integration first")
    return dict(v1[0].data)

EXPORT_HISTORY_SCHEMA = vol.Schema(
    {
        vol.Optional("site"): cv.string,
        vol.Required("start"): cv.date,
        vol.Optional("end"): cv.date,
    }
)


def event_id(serial: str, day: date, start_minutes: int) -> str:
    """Home Assistant's events get predictable ids, so the same request updates rather than duplicates."""
    return f"ha-{serial}-{day:%Y%m%d}-{start_minutes // 60:02d}{start_minutes % 60:02d}"


def _entries(hass: HomeAssistant) -> list[Any]:
    return [e for e in hass.config_entries.async_entries(DOMAIN) if getattr(e, "runtime_data", None) is not None]


def _coordinators(hass: HomeAssistant) -> list[Any]:
    return [e.runtime_data for e in _entries(hass)]


def _site_name(entry: Any) -> str:
    return str(getattr(getattr(entry, "runtime_data", None), "site", "") or entry.entry_id)


def _api(hass: HomeAssistant, site: str | None = None) -> Any:
    """The API of the site asked for; with no site, the only one (more than one must be named)."""
    entries = _entries(hass)
    if not entries:
        raise ServiceValidationError("Pelican Wireless is not loaded")
    if site:
        wanted = site.strip().lower()
        # By entry id or Pelican site name only: a title is free text and could match another site.
        matches = [e for e in entries if wanted in (e.entry_id.lower(), _site_name(e).lower())]
        if len(matches) == 1:
            return matches[0].runtime_data.api
        if matches:
            raise ServiceValidationError(f"More than one Pelican site matches {site}; use its entry id")
        raise ServiceValidationError(f"No Pelican site {site}; loaded: {', '.join(_site_name(e) for e in entries)}")
    if len(entries) > 1:
        raise ServiceValidationError(
            f"More than one Pelican site is loaded; say which with site ({', '.join(_site_name(e) for e in entries)})"
        )
    return entries[0].runtime_data.api


def _resolve(hass: HomeAssistant, entity_ids: list[str]) -> list[tuple[str, Any, str]]:
    """climate entity ids -> (entity_id, coordinator, serial), the coordinator of the site the entity belongs to."""
    registry = er.async_get(hass)
    entries = {e.entry_id: e for e in _entries(hass)}
    out = []
    for entity_id in entity_ids:
        entry = registry.async_get(entity_id)
        if entry is None or entry.platform != DOMAIN or entry.domain != "climate":
            raise ServiceValidationError(f"{entity_id} is not a Pelican thermostat")
        serial = entry.unique_id.removeprefix("pelican_")
        owner = entries.get(getattr(entry, "config_entry_id", None))
        coordinator = owner.runtime_data if owner is not None else None
        if coordinator is None or serial not in (coordinator.data or {}):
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


_OWN_EVENT = re.compile(r"ha-(?P<serial>.+)-(?P<day>\d{8})-\d{4}")


def _is_own_event(eid: str, serial: str, day: date | None) -> bool:
    """An id exactly as set_event makes it, for this thermostat (and day, if given)."""
    m = _OWN_EVENT.fullmatch(eid)
    return bool(m and m["serial"] == serial and (day is None or m["day"] == f"{day:%Y%m%d}"))


def _raise_unless_returned(call: ServiceCall, failures: dict[str, Any]) -> None:
    """An automation that doesn't ask for the response still has to see a failure."""
    failures = {k: v for k, v in failures.items() if v}
    if failures and not getattr(call, "return_response", True):
        raise HomeAssistantError(
            "Pelican refused: " + "; ".join(f"{k}: {v}" for k, v in failures.items())
        )


def async_setup_services(hass: HomeAssistant) -> None:
    if hass.services.has_service(DOMAIN, SERVICE_GET_EVENTS):
        return

    async def get_events(call: ServiceCall) -> ServiceResponse:
        names = _serial_to_entity(hass)
        items = []
        if call.data.get("entity_id"):
            for _, coordinator, serial in _resolve(hass, call.data["entity_id"]):
                for item in await _events(coordinator.api, f"serialNo:{serial};"):
                    items.append({**item, "site": coordinator.site})
        else:
            if not _entries(hass):
                raise ServiceValidationError("Pelican Wireless is not loaded")
            for coordinator in _coordinators(hass):
                for item in await _events(coordinator.api):
                    items.append({**item, "site": coordinator.site})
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
        # Without a response, an automation must still see an event that wasn't written, didn't
        # check out, or couldn't be checked: only a verified event counts as done.
        _raise_unless_returned(
            call,
            {
                k: z.get("error") or ("didn't check out: " + "; ".join(z.get("problems") or ["not verified"]))
                for k, z in result.items()
                if z.get("verified") is not True
            },
        )
        return result

    async def delete_event(call: ServiceCall) -> ServiceResponse:
        # Every event is deleted and checked on the site it belongs to.
        targets: dict[str, Any] = {}  # event id -> the coordinator of its site
        errors: dict[str, str] = {}
        explicit: list[str] = list(call.data.get("event_id", []))
        if explicit:
            coordinators = _coordinators(hass)
            if not coordinators:
                raise ServiceValidationError("Pelican Wireless is not loaded")
            if len(coordinators) == 1:
                targets.update({eid: coordinators[0] for eid in explicit})
            else:
                found: dict[str, list[Any]] = {eid: [] for eid in explicit}
                for coordinator in coordinators:  # find which site has each event
                    try:
                        have = {str(e.get("eventId", "")) for e in await _events(coordinator.api)}
                    except HomeAssistantError as err:
                        errors[coordinator.site] = str(err)
                        continue
                    for eid in explicit:
                        if eid in have:
                            found[eid].append(coordinator)
                for eid, owners in found.items():
                    if len(owners) == 1 and not errors:
                        targets[eid] = owners[0]
                    elif len(owners) > 1:
                        errors[eid] = "On more than one Pelican site; not deleted (delete it from its thermostat instead)"
                    elif errors:
                        errors[eid] = "Not deleted: a site couldn't be checked, so its owner isn't certain"
                    else:
                        errors[eid] = "Not found on any Pelican site"
        if call.data.get("entity_id"):
            day: date | None = call.data.get("date")
            for entity_id, coordinator, serial in _resolve(hass, call.data["entity_id"]):
                try:
                    found_events = await _events(coordinator.api, f"serialNo:{serial};")
                except HomeAssistantError as err:
                    errors[entity_id] = str(err)
                    continue
                # Only Home Assistant's own events for this thermostat (ids exactly as set_event makes
                # them), never ones made in the Pelican app.
                for e in found_events:
                    eid = str(e.get("eventId", ""))
                    if _is_own_event(eid, serial, day):
                        targets.setdefault(eid, coordinator)
        if not targets:
            _raise_unless_returned(call, errors)
            return {"deleted": [], "remaining": [], "errors": errors}
        sites: dict[int, Any] = {}
        for eid, coordinator in targets.items():
            sites[id(coordinator)] = coordinator
            try:
                await coordinator.api.delete_event(eid)
            except PelicanError as err:
                errors[eid] = str(err)
        # Checked site by site: one site that can't be listed doesn't hide what another shows.
        left: set[str] = set()
        unchecked: set[str] = set()
        check_errors: dict[str, str] = {}
        for coordinator in sites.values():
            ids_here = {eid for eid, c in targets.items() if c is coordinator}
            try:
                left |= ids_here & {str(e.get("eventId")) for e in await _events(coordinator.api)}
            except HomeAssistantError as err:
                check_errors[coordinator.site] = str(err)
                unchecked |= ids_here
        ids = list(targets)
        result: dict[str, Any] = {
            "deleted": [i for i in ids if i not in left and i not in errors and i not in unchecked],
            "remaining": [i for i in ids if i in left],
            "unverified": [i for i in ids if i in unchecked and i not in errors],
            "errors": errors,
        }
        if check_errors:
            result["check_error"] = "Couldn't list events afterwards to check: " + "; ".join(check_errors.values())
        _raise_unless_returned(
            call,
            {
                **errors,
                **{i: "Still there after the delete" for i in result["remaining"] if i not in errors},
                **{i: "Sent, but couldn't be checked" for i in result["unverified"]},
            },
        )
        return result

    async def api_get(call: ServiceCall) -> ServiceResponse:
        try:
            items = await _api(hass, call.data.get("site")).get_raw(call.data["object"], call.data["selection"], call.data["value"])
        except PelicanError as err:
            raise HomeAssistantError(f"Pelican refused the request: {err}") from err
        return {"count": len(items), "items": items}

    async def api_set(call: ServiceCall) -> ServiceResponse:
        obj, selection, value = call.data["object"], call.data["selection"], call.data["value"]
        _LOGGER.warning("Raw Pelican set request: object=%s selection=%s value=%s", obj, selection, value)
        try:
            message = await _api(hass, call.data.get("site")).set_raw(obj, selection, value)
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

    async def export_history_call(call: ServiceCall) -> ServiceResponse:
        start = call.data["start"]
        end = call.data.get("end") or dt_util.now().date()
        path = hass.config.path("pelican_exports", f"pelican_history_{start:%Y%m%d}_{end:%Y%m%d}.csv")
        try:
            return await export_history(_api(hass, call.data.get("site")), start, end, path)
        except ExportError as err:
            raise HomeAssistantError(f"History export: {err}") from err

    async def import_history_call(call: ServiceCall) -> ServiceResponse:
        api = _api(hass, call.data.get("site"))
        registry = er.async_get(hass)

        def target_for(serial: str, name: str) -> Target:
            """The zone's own entities, found by serial number, so renamed ones are followed."""
            climate = registry.async_get_entity_id("climate", DOMAIN, f"pelican_{serial}")
            sensor = registry.async_get_entity_id("sensor", DOMAIN, f"pelican_{serial}_temperature")
            state = hass.states.get(sensor) if sensor else None
            return Target(
                climate.split(".", 1)[1] if climate else re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_"),
                sensor.split(".", 1)[1] if sensor else None,
                (state.attributes.get("unit_of_measurement") if state else None) or "°F",
            )

        try:
            return await import_history(
                api,
                async_get_clientsession(hass),
                _influx_connection(hass),
                call.data["start"],
                call.data.get("end") or dt_util.now().date(),
                dt_util.get_default_time_zone(),
                target_for,
            )
        except (ExportError, HistoryError) as err:
            raise HomeAssistantError(f"History import: {err}") from err

    async def activate_emergency(call: ServiceCall) -> ServiceResponse:
        """Turn on shelter in place, a shutdown of every rooftop unit (with shelter in place), or the
        keypad lock, noting what asked for it. Only people turn these off again."""
        activation = activation_record(
            call.data["source"], call.data["reason"], call.data["email_sender"], call.data.get("email_headers")
        )
        coordinators = _coordinators(hass)
        if not coordinators:
            raise HomeAssistantError("No Pelican site is set up")
        for coordinator in coordinators:
            if call.data["action"] == "shelter":
                await coordinator.override.async_set_shelter(True, activation)
            elif call.data["action"] == "lock_keypads":
                await coordinator.emergency.async_set("keypads", True, activation)
            else:
                for key in coordinator.emergency.shutdown_keys():
                    await coordinator.emergency.async_set(key, True, activation)
        _LOGGER.warning(
            "Pelican emergency: %s requested by %s (%s)", call.data["action"], activation["source"], activation["reason"]
        )
        return {
            "action": call.data["action"],
            "email_forwarding": activation.get("email_key"),
            "email_verified": activation.get("email_verified"),
        }

    async def check_emergency_email(call: ServiceCall) -> ServiceResponse:
        """Whether an email may go to Slack: shelter in place is on, the email is from the sender
        that turned it on, and Gmail verified that sender (DMARC pass)."""
        for coordinator in _coordinators(hass):
            forward, why = forward_decision(coordinator.override.shelter, call.data["sender"], call.data.get("headers"))
            if forward:
                return {"forward": True, "reason": why}
        return {"forward": False, "reason": why if _coordinators(hass) else "no Pelican site is set up"}

    async_register_admin_service(
        hass, DOMAIN, SERVICE_ACTIVATE_EMERGENCY, activate_emergency, ACTIVATE_EMERGENCY_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN, SERVICE_CHECK_EMAIL, check_emergency_email, CHECK_EMAIL_SCHEMA, supports_response=SupportsResponse.ONLY
    )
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
        hass, DOMAIN, SERVICE_EXPORT_HISTORY, export_history_call, EXPORT_HISTORY_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    async_register_admin_service(
        hass, DOMAIN, SERVICE_IMPORT_HISTORY, import_history_call, EXPORT_HISTORY_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    async_register_admin_service(
        hass, DOMAIN, SERVICE_HISTORY_QUERY, history_query, HISTORY_QUERY_SCHEMA, supports_response=SupportsResponse.ONLY
    )
