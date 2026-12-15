"""Pelican Wireless thermostats (cloud API)."""

from __future__ import annotations

import logging
import time
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import PelicanApi
from .const import CONF_GROUPS, CONF_SITE, DOMAIN
from .coordinator import PelicanCoordinator
from .entity import controller_device_info, remotes
from .groups import GroupManager
from .override import OverrideManager
from .services import async_setup_services

_LOGGER = logging.getLogger(__name__)

# Reload at most this often to pick up thermostats, units, devices or sensors that appear later.
AUTO_RELOAD_SECONDS = 30 * 60
_last_auto_reload: dict[str, float] = {}


def discovered(coordinator: Any) -> set[tuple[str, ...]]:
    """What the entities are made from: every thermostat, zone controller, device and remote sensor.

    (Not CO2 readings: a sensor that drops to 0 and back would reload over and over.)"""
    found: set[tuple[str, ...]] = set()
    for serial, d in (coordinator.data or {}).items():
        found.add(("thermostat", serial))
        if d.get("zoneController"):
            found.add(("waiting", serial))
        found.update(("remote", serial, r["name"], r["type"]) for r in remotes(d))
    for serial, c in coordinator.controllers.items():
        found.add(("controller", serial))
        found.update(("remote", serial, r["name"], r["type"]) for r in remotes(c))
    found.update(("device", serial) for serial in coordinator.devices)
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

    # Devices of schedule groups that were deleted.
    group_ids = {f"group_{g['id']}" for g in entry.options.get(CONF_GROUPS, [])}
    for device in dr.async_entries_for_config_entry(devices, entry.entry_id):
        if any(d == DOMAIN and i.startswith("group_") and i not in group_ids for d, i in device.identifiers):
            devices.async_remove_device(device.id)

    await coordinator.override.async_start()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    async_setup_services(hass)
    await coordinator.groups.async_start()
    entry.async_on_unload(coordinator.groups.async_stop)
    entry.async_on_unload(entry.add_update_listener(_options_updated))

    # Something that wasn't there at setup (a new thermostat, a zone controller that answered
    # late, a new remote sensor): reload, so its entities and device links are created.
    at_setup = discovered(coordinator)

    def _check_new() -> None:
        new = discovered(coordinator) - at_setup
        if not new:
            return
        last = _last_auto_reload.get(entry.entry_id)
        if last is not None and time.monotonic() - last < AUTO_RELOAD_SECONDS:
            return
        _last_auto_reload[entry.entry_id] = time.monotonic()
        _LOGGER.info("Pelican: new %s found, reloading to add them", ", ".join(sorted({n[0] for n in new})))
        hass.config_entries.async_schedule_reload(entry.entry_id)

    entry.async_on_unload(coordinator.async_add_listener(_check_new))
    return True


async def _options_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Groups changed under Configure: reload, which pushes what changed to Pelican."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
