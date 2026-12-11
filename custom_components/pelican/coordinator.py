"""Polling coordinator for a Pelican site."""

from __future__ import annotations

from datetime import timedelta
import time
import logging
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import PelicanApi, PelicanAuthError, PelicanError
from .const import DEVICE_REFRESH_SECONDS, DOMAIN, EXTRA_ATTRS, READ_ATTRS, SCAN_INTERVAL_SECONDS

_LOGGER = logging.getLogger(__name__)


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
        # Zone controllers (rooftop units), refreshed with every poll: {serialNo: {attr: value}}.
        self.controllers: dict[str, dict[str, Any]] = {}
        self._controller_error_logged = False
        # Every device on the site with its uptime, refreshed every few minutes: {serialNo: {attr: value}}.
        self.devices: dict[str, dict[str, Any]] = {}
        self._devices_fetched: float | None = None

    async def _discover(self) -> None:
        """Once per start: ask Pelican for its default attribute set and poll any extras too."""
        self._discovered = True
        try:
            everything = await self.api.get_thermostats(None)
        except PelicanError as err:
            _LOGGER.debug("Pelican attribute discovery failed: %s", err)
            return
        keys = {k for tstat in everything.values() for k in tstat}
        extra = sorted(keys - set(self.attrs))
        if extra:
            _LOGGER.info("Pelican returned undocumented attributes, polling them too: %s", ", ".join(extra))
            self.attrs = self.attrs + extra

    async def _refresh_devices(self) -> None:
        """Device list (uptime changes slowly): optional, so a failure keeps the last values."""
        if self._devices_fetched is not None and time.monotonic() - self._devices_fetched < DEVICE_REFRESH_SECONDS:
            return
        self._devices_fetched = time.monotonic()
        try:
            self.devices = await self.api.get_devices()
        except PelicanAuthError:
            raise
        except PelicanError as err:
            _LOGGER.debug("Pelican device list unavailable, keeping last values: %s", err)

    async def _refresh_controllers(self) -> None:
        """Zone controllers are optional: a refusal only disables them, never the thermostats."""
        try:
            self.controllers = await self.api.get_zone_controllers()
        except PelicanAuthError:
            raise
        except PelicanError as err:
            if not self._controller_error_logged:
                _LOGGER.info("Pelican zone controllers unavailable, keeping last values: %s", err)
                self._controller_error_logged = True

    async def _async_update_data(self) -> dict[str, dict[str, Any]]:
        try:
            if not self._discovered:
                await self._discover()
            await self._refresh_controllers()
            await self._refresh_devices()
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
