"""Buttons: Override all (apply, end) and each schedule group's "push now"."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .group_entities import GroupPushButton
from .override_entities import override_entities


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator = entry.runtime_data
    entities = override_entities(coordinator.override, "button")
    entities += [GroupPushButton(coordinator.groups, g) for g in coordinator.groups.groups]
    async_add_entities(entities)
