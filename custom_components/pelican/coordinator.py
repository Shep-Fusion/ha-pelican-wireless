"""Polling coordinator for a Pelican site."""

from __future__ import annotations

from datetime import timedelta
import logging
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import PelicanApi, PelicanAuthError, PelicanError
from .const import DOMAIN, EXTRA_ATTRS, READ_ATTRS, SCAN_INTERVAL_SECONDS

_LOGGER = logging.getLogger(__name__)

PROBE_OBJECTS = [
    "ZoneController",
    "ZoneControllers",
    "Controller",
    "ZoneControl",
    "Zoning",
    "RTU",
    "Equipment",
    "Gateway",
    "Device",
    "PowerOutput",
]


class PelicanCoordinator(DataUpdateCoordinator[dict[str, dict[str, Any]]]):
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
        self.attrs: list[str] = READ_ATTRS + EXTRA_ATTRS
        self._discovered = False

    async def _discover(self) -> None:
        """Once per start: ask Pelican for its default attribute set and poll any extras too."""
        self._discovered = True
        try:
            everything = await self.api.get_thermostats(None)
        except PelicanError as err:
            _LOGGER.debug("Pelican attribute discovery failed: %s", err)
            return
        # Temporary diagnostics: look for objects beyond Thermostat (e.g. the zone
        # controller that runs the rooftop unit). Results go to the log once per start.
        for obj in PROBE_OBJECTS:
            _LOGGER.warning("Pelican probe object=%s: %s", obj, await self.api.probe(obj))
        keys = {k for tstat in everything.values() for k in tstat}
        extra = sorted(keys - set(self.attrs))
        if extra:
            _LOGGER.info("Pelican returned undocumented attributes, polling them too: %s", ", ".join(extra))
            self.attrs = self.attrs + extra

    async def _async_update_data(self) -> dict[str, dict[str, Any]]:
        try:
            if not self._discovered:
                await self._discover()
            try:
                return await self.api.get_thermostats(self.attrs)
            except PelicanAuthError:
                raise
            except PelicanError as err:
                if self.attrs == READ_ATTRS:
                    raise
                _LOGGER.warning(
                    "Pelican refused the extended attribute request (%s); "
                    "falling back to the basic attributes, so system information is unavailable",
                    err,
                )
                self.attrs = list(READ_ATTRS)
                return await self.api.get_thermostats(self.attrs)
        except PelicanAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except PelicanError as err:
            raise UpdateFailed(str(err)) from err
