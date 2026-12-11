"""Services: read Pelican data, and read or write a thermostat's own schedule."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.helpers.service import async_register_admin_service

from .api import PelicanError
from .const import DOMAIN
from .schedule import ScheduleError, mismatches, plan, summarize

_LOGGER = logging.getLogger(__name__)

SERVICE_GET_SCHEDULE = "get_schedule"
SERVICE_SET_SCHEDULE = "set_schedule"
SERVICE_API_GET = "api_get"

ENTRY = vol.Schema(
    {
        vol.Required("time"): cv.string,
        vol.Required("system"): cv.string,
        vol.Optional("heat"): vol.Coerce(float),
        vol.Optional("cool"): vol.Coerce(float),
        vol.Optional("fan"): cv.string,
        vol.Optional("keypad"): cv.string,
    }
)
GET_SCHEDULE_SCHEMA = vol.Schema({vol.Required("entity_id"): cv.entity_ids})
SET_SCHEDULE_SCHEMA = vol.Schema(
    {
        vol.Required("entity_id"): cv.entity_ids,
        vol.Required("schedule"): {cv.string: [ENTRY]},
        vol.Optional("repeat"): vol.In(["Daily", "Weekday", "Weekly"]),
        vol.Optional("activate", default=False): cv.boolean,
        vol.Optional("dry_run", default=True): cv.boolean,
    }
)
API_GET_SCHEMA = vol.Schema(
    {
        vol.Required("object"): cv.string,
        vol.Optional("selection", default=""): cv.string,
        vol.Optional("value", default=""): cv.string,
    }
)


def _coordinators(hass: HomeAssistant) -> list[Any]:
    return [
        e.runtime_data
        for e in hass.config_entries.async_entries(DOMAIN)
        if getattr(e, "runtime_data", None) is not None
    ]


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


def _schedule_state(coordinator: Any, serial: str) -> dict[str, Any]:
    d = coordinator.data.get(serial, {})
    return {k: d.get(k) for k in ("name", "schedule", "scheduleName", "scheduleRepeat")}


async def _read(coordinator: Any, serial: str) -> list[dict[str, Any]]:
    try:
        return await coordinator.api.get_schedule(serial)
    except PelicanError as err:
        raise HomeAssistantError(f"Pelican refused to read the schedule: {err}") from err


def async_setup_services(hass: HomeAssistant) -> None:
    if hass.services.has_service(DOMAIN, SERVICE_GET_SCHEDULE):
        return

    async def get_schedule(call: ServiceCall) -> ServiceResponse:
        result: dict[str, Any] = {}
        for entity_id, coordinator, serial in _resolve(hass, call.data["entity_id"]):
            entries = await _read(coordinator, serial)
            result[entity_id] = {
                **_schedule_state(coordinator, serial),
                "days": summarize(entries),
                "raw": entries,
            }
        return result

    async def set_schedule(call: ServiceCall) -> ServiceResponse:
        dry_run = call.data["dry_run"]
        result: dict[str, Any] = {}
        for entity_id, coordinator, serial in _resolve(hass, call.data["entity_id"]):
            before = await _read(coordinator, serial)
            try:
                ops = plan(before, call.data["schedule"])
            except ScheduleError as err:
                raise ServiceValidationError(str(err)) from err
            thermostat: dict[str, str] = {}
            if call.data.get("repeat"):
                thermostat["scheduleRepeat"] = call.data["repeat"]
            if call.data["activate"]:
                thermostat["schedule"] = "On"
            zone: dict[str, Any] = {
                **_schedule_state(coordinator, serial),
                "dry_run": dry_run,
                "before": summarize(before),
                "operations": ops,
                "thermostat_settings": thermostat,
            }
            if not dry_run:
                done = 0
                try:
                    for op in ops:
                        if op["op"] == "set":
                            await coordinator.api.set_schedule_entry(serial, op["day"], op["set_time"], op["values"])
                        else:
                            await coordinator.api.delete_schedule_entry(serial, op["day"], op["set_time"])
                        done += 1
                    if thermostat:
                        await coordinator.api.set_attributes(serial, thermostat)
                except PelicanError as err:
                    _LOGGER.warning("Pelican schedule write for %s stopped after %d of %d steps: %s",
                                    entity_id, done, len(ops), err)
                    zone["error"] = f"Stopped after {done} of {len(ops)} steps: {err}"
                after = await _read(coordinator, serial)
                zone["after"] = summarize(after)
                zone["problems"] = mismatches(ops[:done], after)
                zone["verified"] = "error" not in zone and not zone["problems"]
                await coordinator.async_request_refresh()
            result[entity_id] = zone
        return result

    async def api_get(call: ServiceCall) -> ServiceResponse:
        coordinators = _coordinators(hass)
        if not coordinators:
            raise ServiceValidationError("Pelican Wireless is not loaded")
        try:
            items = await coordinators[0].api.get_raw(call.data["object"], call.data["selection"], call.data["value"])
        except PelicanError as err:
            raise HomeAssistantError(f"Pelican refused the request: {err}") from err
        return {"count": len(items), "items": items}

    hass.services.async_register(
        DOMAIN, SERVICE_GET_SCHEDULE, get_schedule, GET_SCHEDULE_SCHEMA, supports_response=SupportsResponse.ONLY
    )
    # Writing schedules and raw reads are for administrators only.
    async_register_admin_service(
        hass, DOMAIN, SERVICE_SET_SCHEDULE, set_schedule, SET_SCHEDULE_SCHEMA, supports_response=SupportsResponse.OPTIONAL
    )
    async_register_admin_service(
        hass, DOMAIN, SERVICE_API_GET, api_get, API_GET_SCHEMA, supports_response=SupportsResponse.ONLY
    )
