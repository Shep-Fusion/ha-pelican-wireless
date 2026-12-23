"""Pelican Wireless thermostats (cloud API)."""

from __future__ import annotations

import logging
import time
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, Platform
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_create_clientsession, async_get_clientsession
from homeassistant.helpers.event import async_call_later

from .api import PelicanApi
from .const import CONF_GROUPS, CONF_IPAWS, CONF_IPAWS_CODES, CONF_IPAWS_TEST, CONF_SITE, CONF_WEB, DOMAIN
from .coordinator import PelicanCoordinator
from .emergency import EmergencyManager
from .entity import controller_device_info, remotes
from .groups import GroupManager
from .ipaws import parse_codes
from .ipaws_coordinator import IpawsCoordinator
from .override import OverrideManager
from .services import async_setup_services
from .web import PelicanWeb
from .web_coordinator import PelicanWebCoordinator

_LOGGER = logging.getLogger(__name__)

# Reload at most this often to pick up thermostats, units, devices or sensors that appear later.
AUTO_RELOAD_SECONDS = 30 * 60
_last_auto_reload: dict[str, float] = {}


def discovered(coordinator: Any) -> set[tuple[str, ...]]:
    """What the entities are made from: every thermostat, CO2 reading, zone controller, device and remote sensor."""
    found: set[tuple[str, ...]] = set()
    for serial, d in (coordinator.data or {}).items():
        found.add(("thermostat", serial))
        if d.get("zoneController"):
            found.add(("waiting", serial))
        if str(d.get("co2Level", "")).strip() not in ("", "0"):
            # Only additions count, at most one reload per 30 minutes: a CO2 reading that drops
            # to 0 and back doesn't reload again once its sensor exists.
            found.add(("co2", serial))
        found.update(("remote", serial, r["name"], r["type"]) for r in remotes(d))
    for serial, c in coordinator.controllers.items():
        found.add(("controller", serial))
        # Pelican relabels the economizer's analog output when the economizer is switched off
        # ("Economizer Output" / "Analog Output"): outputs don't make entities of their own.
        found.update(("remote", serial, r["name"], r["type"]) for r in remotes(c) if "output" not in r["type"].lower())
    found.update(("device", serial) for serial in coordinator.devices)
    if coordinator.web is not None:
        web = coordinator.web.data or {}
        found.update(("web_schedule", sid) for sid in web.get("schedules") or {})
        found.update(("web_holiday", sid) for sid in web.get("holiday_schedules") or {})
    return found

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CLIMATE,
    Platform.LOCK,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    api = PelicanApi(
        async_get_clientsession(hass),
        entry.data[CONF_SITE],
        entry.data[CONF_USERNAME],
        entry.data[CONF_PASSWORD],
    )
    coordinator = PelicanCoordinator(hass, entry, api, entry.data[CONF_SITE])
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    coordinator.groups = GroupManager(hass, entry, coordinator)
    coordinator.override = OverrideManager(hass, entry, coordinator)
    coordinator.emergency = EmergencyManager(hass, entry, coordinator)

    # Rooftop units first, so each zone's device can name the unit that serves it.
    devices = dr.async_get(hass)
    # Zone controller data is undocumented: if its shape changes, set up without it.
    for serial, c in coordinator.controllers.items():
        try:
            device = devices.async_get_or_create_from_info(
                config_entry_id=entry.entry_id, device_info=controller_device_info(serial, c)
            )
        except Exception:  # noqa: BLE001
            _LOGGER.warning("Pelican: skipped zone controller %s, its data was not as expected", serial, exc_info=True)
            continue
        coordinator.controller_device_ids[serial] = device.id

    # Optional, read-only details from the Pelican website (its own login session, separate cookies).
    if entry.options.get(CONF_WEB):
        session = async_create_clientsession(hass)  # own cookies; Home Assistant detaches it on unload
        web = PelicanWeb(session, entry.data[CONF_SITE], entry.data[CONF_USERNAME], entry.data[CONF_PASSWORD])
        coordinator.web = PelicanWebCoordinator(hass, entry, web, list(coordinator.controller_device_ids))
        await coordinator.web.async_refresh()  # never blocks setup: its entities are unavailable until it works

    # Optional public emergency alerts from FEMA's open IPAWS feed (no Pelican login involved).
    if entry.options.get(CONF_IPAWS):
        coordinator.ipaws = IpawsCoordinator(
            hass,
            entry,
            parse_codes(entry.options.get(CONF_IPAWS_CODES, "")),
            bool(entry.options.get(CONF_IPAWS_TEST, False)),
        )
        await coordinator.ipaws.async_refresh()  # never blocks setup: its entities are unavailable until it works

    # Devices of schedule groups that were deleted.
    group_ids = {f"group_{g['id']}" for g in entry.options.get(CONF_GROUPS, [])}
    for device in dr.async_entries_for_config_entry(devices, entry.entry_id):
        if any(d == DOMAIN and i.startswith("group_") and i not in group_ids for d, i in device.identifiers):
            devices.async_remove_device(device.id)
        elif coordinator.ipaws is None and (DOMAIN, f"{entry.entry_id}_ipaws") in device.identifiers:
            devices.async_remove_device(device.id)

    await coordinator.override.async_start()
    await coordinator.emergency.async_start()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    async_setup_services(hass)
    await coordinator.groups.async_start()
    entry.async_on_unload(coordinator.groups.async_stop)
    entry.async_on_unload(entry.add_update_listener(_options_updated))

    # Something that wasn't there at setup (a new thermostat, a zone controller that answered
    # late, a first CO2 reading, a new remote sensor): reload, so its entities and device links
    # are created. New equipment reloads at once; readings that can come and go (CO2, remote
    # sensors) at most once per 30 minutes, the reload waiting for the end of that window.
    at_setup = discovered(coordinator)
    deferred: list[CALLBACK_TYPE] = []

    def _reload(new: set[tuple[str, ...]]) -> None:
        _last_auto_reload[entry.entry_id] = time.monotonic()
        _LOGGER.info("Pelican: new %s found, reloading to add them", ", ".join(sorted({n[0] for n in new})))
        hass.config_entries.async_schedule_reload(entry.entry_id)

    @callback
    def _check_new() -> None:
        new = discovered(coordinator) - at_setup
        if not new or deferred:
            return
        if any(n[0] in ("thermostat", "controller", "device", "waiting") for n in new):
            _reload(new)
            return
        last = _last_auto_reload.get(entry.entry_id)
        wait = 0.0 if last is None else AUTO_RELOAD_SECONDS - (time.monotonic() - last)
        if wait <= 0:
            _reload(new)
            return

        @callback
        def _later(_now: Any) -> None:
            deferred.clear()
            if found := discovered(coordinator) - at_setup:
                _reload(found)

        deferred.append(async_call_later(hass, wait, _later))

    entry.async_on_unload(lambda: [unsub() for unsub in deferred])
    entry.async_on_unload(coordinator.async_add_listener(_check_new))
    return True


async def _options_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Groups changed under Configure: reload, which pushes what changed to Pelican."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
