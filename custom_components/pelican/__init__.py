"""Pelican Wireless thermostats (cloud API)."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import PelicanApi
from .const import CONF_SITE
from .coordinator import PelicanCoordinator
from .entity import controller_device_info
from .services import async_setup_services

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

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    async_setup_services(hass)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
