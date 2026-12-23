"""Polls FEMA's open IPAWS alert feed (see ipaws.py) every two minutes."""

from __future__ import annotations

from datetime import timedelta
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from . import ipaws
from .const import DOMAIN, EVENT_PUBLIC_ALERT, EVENT_PUBLIC_ALERT_ENDED, IPAWS_POLL_SECONDS

_LOGGER = logging.getLogger(__name__)
_OVERLAP = timedelta(minutes=2)  # re-ask a little before the last poll, so nothing falls in a gap


class IpawsCoordinator(DataUpdateCoordinator[list[dict[str, Any]]]):
    """Active public alerts for the configured counties and Home Assistant's home location.

    data = [summary(alert), ...], newest first. A new alert fires EVENT_PUBLIC_ALERT once.
    """

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, codes: list[str], test_feed: bool) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_ipaws",
            update_interval=timedelta(seconds=IPAWS_POLL_SECONDS),
        )
        self.codes = codes
        self.test_feed = test_feed
        self._environment = "test" if test_feed else "production"
        self._store: Store[dict[str, Any]] = Store(hass, 1, f"{DOMAIN}.{entry.entry_id}.ipaws")
        self._active: dict[str, dict[str, Any]] = {}
        self._since = None
        self._loaded = False

    def _home(self) -> tuple[float, float] | None:
        lat, lon = self.hass.config.latitude, self.hass.config.longitude
        return (lat, lon) if lat or lon else None

    async def _async_update_data(self) -> list[dict[str, Any]]:
        now = dt_util.utcnow()
        if not self._loaded:
            stored = await self._store.async_load() or {}
            if stored.get("environment") == self._environment:
                self._active = ipaws.from_store(stored.get("active"))
            self._loaded = True
        since = self._since or ipaws.first_since(now)
        try:
            incoming = await ipaws.fetch(async_get_clientsession(self.hass), self._environment, since)
        except ipaws.IpawsError as err:
            raise UpdateFailed(str(err)) from err
        ended: list[dict[str, Any]] = []
        added = ipaws.merge(self._active, incoming, self.codes, self._home(), now, everything=self.test_feed, ended=ended)
        self._since = now - _OVERLAP
        for alert in added:
            _LOGGER.info("Public alert: %s (%s)", alert["headline"] or alert["event"], alert["sender_name"])
            self.hass.bus.async_fire(EVENT_PUBLIC_ALERT, {**ipaws.summary(alert), "test_feed": self.test_feed})
        for alert in ended:
            _LOGGER.info("Public alert %s: %s (%s)", alert["msg_type"].lower(), alert["headline"] or alert["event"], alert["sender_name"])
            self.hass.bus.async_fire(
                EVENT_PUBLIC_ALERT_ENDED,
                {**ipaws.summary(alert), "in_area": alert["in_area"], "test_feed": self.test_feed},
            )
        self._store.async_delay_save(
            lambda: {"environment": self._environment, "active": ipaws.to_store(self._active)}, 5
        )
        alerts = sorted(self._active.values(), key=lambda a: a["sent"] or now, reverse=True)
        return [ipaws.summary(a) for a in alerts]
