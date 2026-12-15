"""Front keypad lock for Pelican thermostats."""

from __future__ import annotations

from typing import Any

from homeassistant.components.lock import LockEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import PelicanError
from .coordinator import PelicanCoordinator
from .entity import PelicanEntity, text


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator: PelicanCoordinator = entry.runtime_data
    async_add_entities(PelicanKeypadLock(coordinator, serial) for serial in coordinator.data)


class PelicanKeypadLock(PelicanEntity, LockEntity):
    """Pelican's frontKeypad: On = keypad usable (unlocked), Off = locked."""

    _attr_name = "Keypad"
    _attr_icon = "mdi:dialpad"

    def __init__(self, coordinator: PelicanCoordinator, serial: str) -> None:
        super().__init__(coordinator, serial, "keypad")

    @property
    def is_locked(self) -> bool | None:
        return {"Off": True, "On": False}.get(text(self._d.get("frontKeypad")))

    async def _set(self, value: str) -> None:
        try:
            await self.coordinator.api.set_attributes(self._serial, {"frontKeypad": value})
        except PelicanError as err:
            raise HomeAssistantError(f"Pelican refused the keypad change: {err}") from err
        self.coordinator.boost()
        await self.coordinator.async_request_refresh()

    async def async_lock(self, **kwargs: Any) -> None:
        await self._set("Off")

    async def async_unlock(self, **kwargs: Any) -> None:
        await self._set("On")
