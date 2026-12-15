"""Polls the optional website details (see web.py) on its own schedule."""

from __future__ import annotations

from datetime import timedelta
import logging
import time
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DOMAIN, WEB_OUTPUTS_SECONDS, WEB_SCHEDULES_SECONDS
from .web import PelicanWeb, PelicanWebError, PelicanWebLoginError

_LOGGER = logging.getLogger(__name__)


class PelicanWebCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Zone controller outputs every few minutes; schedules and holidays every half hour.

    data = {
        "controllers": {serial: outputs page},
        "schedules": {id: shared schedule}, "holiday_schedules": {id: holiday schedule},
        "assignments": {serial: {"name", "schedule", "holiday"}}, "holidays": [calendar entries],
    }
    """

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, web: PelicanWeb, controllers: list[str]) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_web",
            update_interval=timedelta(seconds=WEB_OUTPUTS_SECONDS),
        )
        self.web = web
        self._controllers = controllers  # serial numbers from the API
        self._nodes: dict[str, str] = {}  # serial -> website node name
        self._schedules_at: float | None = None
        self._login_warned = False

    def refresh_schedules_soon(self) -> None:
        """Re-read schedules at the next poll (after Home Assistant pushed one)."""
        self._schedules_at = None

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            data = await self._fetch()
        except PelicanWebLoginError as err:
            if not self._login_warned:
                _LOGGER.warning("Pelican website details unavailable: %s. Thermostats are not affected", err)
                self._login_warned = True
            raise UpdateFailed(str(err)) from err
        except PelicanWebError as err:
            raise UpdateFailed(str(err)) from err
        except Exception as err:  # noqa: BLE001 - unpublished pages can change in any way
            _LOGGER.debug("Pelican website answer not as expected", exc_info=True)
            raise UpdateFailed(f"Unexpected answer from the Pelican website: {err}") from err
        self._login_warned = False
        return data

    async def _fetch(self) -> dict[str, Any]:
        data = dict(self.data or {})
        if not self._nodes:
            self._nodes = {serial: node for node, serial in (await self.web.node_serials()).items()}
        controllers: dict[str, Any] = {}
        for serial in self._controllers:
            if node := self._nodes.get(serial):
                controllers[serial] = await self.web.controller_outputs(node)
        data["controllers"] = controllers

        if self._schedules_at is None or time.monotonic() - self._schedules_at >= WEB_SCHEDULES_SECONDS:
            by_node = await self.web.assignments()
            data["schedules"] = await self.web.shared_schedules()
            data["holiday_schedules"] = await self.web.holiday_schedules()
            data["assignments"] = {
                serial: by_node[node] for serial, node in self._nodes.items() if node in by_node
            }
            data["holidays"] = await self.web.holidays()
            self._schedules_at = time.monotonic()
        return data
