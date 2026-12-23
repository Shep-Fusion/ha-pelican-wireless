"""Emergency controls: shelter in place, shutdown of each rooftop unit's zones, keypad lock."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .emergency_entities import emergency_entities
from .override_entities import override_entities


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator = entry.runtime_data
    async_add_entities(
        override_entities(coordinator.override, "switch")
        + emergency_entities(coordinator.emergency, coordinator.override, "switch")
    )
