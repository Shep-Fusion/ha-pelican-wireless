"""Pelican Wireless thermostats (cloud API)."""

from __future__ import annotations

from datetime import timedelta
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import PelicanApi, PelicanAuthError, PelicanError
from .const import CONF_SITE, DOMAIN, SCAN_INTERVAL_SECONDS

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.CLIMATE]


class PelicanCoordinator(DataUpdateCoordinator[dict[str, dict[str, str]]]):
    """Polls all thermostats on the site."""

    def __init__(self, hass: HomeAssistant, api: PelicanApi, site: str) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_{site}",
            update_interval=timedelta(seconds=SCAN_INTERVAL_SECONDS),
        )
        self.api = api
        self.site = site

    async def _async_update_data(self) -> dict[str, dict[str, str]]:
        try:
            return await self.api.get_thermostats()
        except PelicanAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except PelicanError as err:
            raise UpdateFailed(str(err)) from err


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
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
