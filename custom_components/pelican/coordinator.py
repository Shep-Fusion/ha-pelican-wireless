"""Polling coordinator for a Pelican site."""

from __future__ import annotations

import asyncio
from datetime import timedelta
import logging
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import PelicanApi, PelicanAuthError, PelicanError
from .const import DOMAIN, EXTRA_ATTRS, READ_ATTRS, SCAN_INTERVAL_SECONDS
from .probes import HISTORY_FIELDS, build_probes, history_probe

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

    async def _discover(self) -> None:
        """Once per start: ask Pelican for its default attribute set and poll any extras too."""
        self._discovered = True
        # Temporary diagnostics, run in the background so setup isn't delayed.
        self.hass.async_create_background_task(self._run_probes(), "pelican_probes")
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

    async def _run_probes(self) -> None:
        """Round-3 diagnostics (see probes.py); each result is logged once per start."""
        await asyncio.sleep(10)  # let the first poll finish so the thermostats are known
        now = dt_util.now()
        tstats = self.data or {}
        zone = next((s for s, d in tstats.items() if d.get("zoneController")), next(iter(tstats), None))
        probes = build_probes(now, zone)
        for n, (label, params) in enumerate(probes, 1):
            for line in await self.api.probe(params):
                _LOGGER.warning("Pelican probe %d/%d [%s]: %s", n, len(probes), label, line)
        if zone:  # raw layout of one history reply, so the summaries below can be checked
            for line in (await self.api.probe(history_probe(now, zone)))[:12]:
                _LOGGER.warning("Pelican probe history layout: %s", line)
        for serial in tstats:
            for line in await self.api.history_summary(history_probe(now, serial), HISTORY_FIELDS):
                _LOGGER.warning("Pelican probe occupancy yesterday: %s", line)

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
