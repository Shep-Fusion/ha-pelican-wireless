"""Polling coordinator for a Pelican site."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import time
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import PelicanApi, PelicanAuthError, PelicanConnectionError, PelicanError
from .const import (
    BOOST_INTERVAL_SECONDS,
    BOOST_SECONDS,
    DEVICE_REFRESH_SECONDS,
    DOMAIN,
    EXTRA_ATTRS,
    READ_ATTRS,
    AUTH_FAILURES_BEFORE_REAUTH,
    BASIC_ATTRS_RETRY_SECONDS,
    CONTROLLER_STALE_POLLS,
    EXTENDED_REFUSALS_BEFORE_BASIC,
    SCAN_INTERVAL_SECONDS,
    WATCHED_SETTINGS,
)

_LOGGER = logging.getLogger(__name__)


class PelicanCoordinator(DataUpdateCoordinator[dict[str, dict[str, Any]]]):
    """Polls all thermostats on the site."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, api: PelicanApi, site: str) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_{site}",
            update_interval=timedelta(seconds=SCAN_INTERVAL_SECONDS),
        )
        self.api = api
        # Set up in __init__: schedule groups and the Override all control.
        self.groups: Any = None
        self.override: Any = None
        self.emergency: Any = None
        # Optional website details (PelicanWebCoordinator), or None.
        self.web: Any = None
        self.ipaws: Any = None
        self.site = site
        self.attrs: list[str] = READ_ATTRS + EXTRA_ATTRS
        self._discovered = False
        # The full attribute list refused on this many polls in a row (a timeout doesn't count).
        self._extended_refusals = 0
        # While Pelican keeps refusing the full list: monotonic time to try it again, else None.
        self._basic_until: float | None = None
        # Zone controllers (rooftop units), refreshed with every poll: {serialNo: {attr: value}}.
        self.controllers: dict[str, dict[str, Any]] = {}
        # Device-registry ids of the zone controllers' devices, so zones can link to them.
        self.controller_device_ids: dict[str, str] = {}
        self._controller_error_logged = False
        # Polls in a row in which the zone controller request failed.
        self._controller_failures = 0
        # Every device on the site with its uptime, refreshed every few minutes: {serialNo: {attr: value}}.
        self.devices: dict[str, dict[str, Any]] = {}
        self._devices_fetched: float | None = None
        # When self.devices was last read successfully (its uptimes are counted from then).
        self.devices_at: datetime | None = None
        # Polls in a row that Pelican answered with a login error.
        self._auth_failures = 0
        # Faster polling for a while after a change: monotonic time it ends, or None.
        self._boost_until: float | None = None

    def boost(self) -> None:
        """Poll every minute for the next 30 minutes (called after any change)."""
        if self._boost_until is None:
            _LOGGER.debug("Pelican: change seen, polling every %ss for %s minutes", BOOST_INTERVAL_SECONDS, BOOST_SECONDS // 60)
        self._boost_until = time.monotonic() + BOOST_SECONDS
        self.update_interval = timedelta(seconds=BOOST_INTERVAL_SECONDS)

    def _update_boost(self, new: dict[str, dict[str, Any]]) -> None:
        """Start fast polling when a setting changed outside the schedule; end it when it runs out."""
        old = self.data or {}
        for serial, d in new.items():
            before = old.get(serial)
            if before is None or str(d.get("setBy", "")).lower() == "schedule":
                continue
            if any(before.get(k) != d.get(k) for k in WATCHED_SETTINGS):
                self.boost()
                break
        if self._boost_until is not None and time.monotonic() >= self._boost_until:
            _LOGGER.debug("Pelican: back to polling every %ss", SCAN_INTERVAL_SECONDS)
            self._boost_until = None
            self.update_interval = timedelta(seconds=SCAN_INTERVAL_SECONDS)

    @property
    def fast_polling(self) -> bool:
        return self._boost_until is not None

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
            raw = await self.api.get_devices()
            self.devices = {s: d for s, d in raw.items() if isinstance(s, str) and isinstance(d, dict)}
            self.devices_at = datetime.now(UTC)
        except Exception as err:  # noqa: BLE001 - optional data: no failure in it, not even a login error, stops the thermostats
            _LOGGER.debug("Pelican device list unavailable, keeping last values: %s", err)

    async def _refresh_controllers(self) -> None:
        """Zone controllers are undocumented and optional: no failure or surprise in them stops the thermostats.

        After a few failed polls in a row the last values are dropped, so the
        rooftop unit's entities show as unavailable rather than stale.
        """
        try:
            raw = await self.api.get_zone_controllers()
            controllers = {s: c for s, c in raw.items() if isinstance(s, str) and isinstance(c, dict)}
        except Exception as err:  # noqa: BLE001 - an undocumented object can change in any way; its refusals
            # (even "Not authorized for ZoneController") say nothing about the login, which the
            # thermostat request alone decides.
            self._controller_failed(err)
            return
        if self._controller_failures >= CONTROLLER_STALE_POLLS:
            _LOGGER.info("Pelican zone controller data is back")
        self._controller_failures = 0
        self.controllers = controllers

    def _controller_failed(self, err: Exception) -> None:
        self._controller_failures += 1
        _LOGGER.debug("Pelican zone controller request failed (%s in a row): %s", self._controller_failures, err)
        if self._controller_failures != CONTROLLER_STALE_POLLS:
            return
        if self.controllers:
            _LOGGER.warning(
                "Pelican zone controller data unavailable (%s); rooftop unit entities are unavailable "
                "until it returns, thermostats are not affected",
                err,
            )
            self.controllers = {}
        elif not self._controller_error_logged:
            _LOGGER.info("Pelican zone controllers unavailable: %s", err)
            self._controller_error_logged = True

    async def _async_update_data(self) -> dict[str, dict[str, Any]]:
        try:
            data = await self._fetch()
        except ConfigEntryAuthFailed:
            # Only a login error twice in a row asks for the password again (which stops polling
            # until it is entered): one odd reply, such as a maintenance message, is just a failed poll.
            # At setup (no data yet) a login error asks straight away.
            self._auth_failures += 1
            if self.data is not None and self._auth_failures < AUTH_FAILURES_BEFORE_REAUTH:
                raise UpdateFailed("Pelican reported a login error; trying again at the next poll") from None
            raise
        except UpdateFailed:
            self._auth_failures = 0  # only login errors in a row count
            raise
        self._auth_failures = 0
        self._update_boost(data)
        return data

    async def _fetch(self) -> dict[str, dict[str, Any]]:
        """Thermostats first (required; the only request that decides whether the login works),
        then the optional zone controllers and device list."""
        try:
            if not self._discovered:
                await self._discover()
            data = await self._fetch_thermostats()
        except PelicanAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except PelicanError as err:
            raise UpdateFailed(str(err)) from err
        await self._refresh_controllers()
        await self._refresh_devices()
        return data

    async def _fetch_thermostats(self) -> dict[str, dict[str, Any]]:
        """The full attribute list, or the basic one for this poll if Pelican refuses the full one.

        A timeout or server error is just a failed poll: the next poll asks for the full list
        again. Only when Pelican itself refuses the full list several polls in a row (while the
        basic list works) does it stay on the basic list, and it tries the full one again every
        30 minutes. Fields missing from a basic answer (schedule name, outside ventilation,
        setpoint limits) are unknown, and the schedule groups and shelter in place treat them so.
        """
        now = time.monotonic()
        if self._basic_until is not None and now < self._basic_until:
            return await self.api.get_thermostats(list(READ_ATTRS))
        try:
            data = await self.api.get_thermostats(self.attrs)
        except PelicanConnectionError:
            # Only refusals in a row count: an outage between them says nothing about the full list.
            self._extended_refusals = 0
            raise
        except PelicanAuthError:
            raise
        except PelicanError as err:
            if self.attrs == READ_ATTRS:
                raise
            basic = await self.api.get_thermostats(list(READ_ATTRS))  # its failure is the poll's failure
            self._extended_refusals += 1
            if self._extended_refusals >= EXTENDED_REFUSALS_BEFORE_BASIC:
                self._basic_until = now + BASIC_ATTRS_RETRY_SECONDS
                _LOGGER.warning(
                    "Pelican keeps refusing the full attribute request (%s); using the basic attributes, "
                    "trying the full list again in %s minutes. Schedule names, outside ventilation and "
                    "setpoint limits are unknown meanwhile",
                    err,
                    BASIC_ATTRS_RETRY_SECONDS // 60,
                )
            else:
                _LOGGER.info("Pelican refused the full attribute request (%s); basic attributes for this poll", err)
            return basic
        if self._basic_until is not None:
            _LOGGER.info("Pelican accepts the full attribute request again")
        self._extended_refusals = 0
        self._basic_until = None
        return data
