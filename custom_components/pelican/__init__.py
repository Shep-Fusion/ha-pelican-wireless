"""Pelican Wireless thermostats (cloud API)."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import PelicanApi
from .const import CONF_SITE
from .coordinator import PelicanCoordinator
from .entity import controller_device_info

PLATFORMS = [Platform.BINARY_SENSOR, Platform.CLIMATE, Platform.LOCK, Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    api = PelicanApi(
        async_get_clientsession(hass),
        entry.data[CONF_SITE],
        entry.data[CONF_USERNAME],
        entry.data[CONF_PASSWORD],
    )
    coordinator = PelicanCoordinator(hass, api, entry.data[CONF_SITE])
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    # Rooftop units first, so each zone's device can name the unit that serves it.
    devices = dr.async_get(hass)
    for serial, c in coordinator.controllers.items():
        devices.async_get_or_create(config_entry_id=entry.entry_id, **controller_device_info(serial, c))

    # Per-zone supply temperature sensors were replaced by the rooftop unit's supply sensor (v0.3.0).
    entities = er.async_get(hass)
    for ent in er.async_entries_for_config_entry(entities, entry.entry_id):
        if "_remote_" in ent.unique_id and ent.unique_id.endswith("_temperature"):
            entities.async_remove(ent.entity_id)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
