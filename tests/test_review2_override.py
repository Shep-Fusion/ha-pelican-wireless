"""Shelter in place and Override all failure modes from the second outside review (v0.5.6)."""
import asyncio
import unittest
from unittest.mock import Mock
from types import SimpleNamespace
import tests.conftest  # noqa: F401 - installs the offline package loader
from tests import test_robustness as fixture

# Fill in only the entity classes missing from the repository's HA test stubs.
module = fixture.module
module("homeassistant.components", persistent_notification=Mock())
for name in ("button", "number", "select", "sensor", "switch"):
    module("homeassistant.components." + name,
           **{name.title() + "Entity": type(name, (), {})},
           NumberMode=SimpleNamespace(BOX=1))
module("homeassistant.const", UnitOfTemperature=SimpleNamespace(FAHRENHEIT=1))
module("homeassistant.helpers.device_registry", DeviceInfo=dict)
module("homeassistant.helpers.entity", Entity=type("Entity", (), {}))
from custom_components.pelican.override_entities import ShelterInPlaceSwitch
from custom_components.pelican.override import VENTILATION

class OverrideChecks(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        fixture.Checks.setUp(self)
        self.sh.hass = SimpleNamespace()  # let notification code run
        self.switch = ShelterInPlaceSwitch(self.sh)

    async def test_confirmation_lost_when_poll_fails(self):
        self.c.data["T"][VENTILATION] = "Off"
        await self.sh.async_set_shelter(True)
        assert self.switch.extra_state_attributes["confirmed"]
        self.c.last_update_success = False
        self.sh._after_poll()
        assert not self.switch.extra_state_attributes["confirmed"]
        assert self.sh._notice

    async def test_empty_snapshot_does_not_confirm(self):
        self.c.data = {}
        await self.sh.async_set_shelter(True)
        self.api.set_attributes.assert_not_awaited()
        assert not self.switch.extra_state_attributes["confirmed"]
        assert self.sh._notice

    async def test_missing_fields_after_interruption(self):
        self.c.data = {"A": {}, "B": {}, "C": {}}
        self.api.set_attributes.side_effect = [None, asyncio.CancelledError()]
        with self.assertRaises(asyncio.CancelledError):
            await self.sh.async_set_shelter(True)
        self.api.set_attributes.reset_mock(side_effect=True)
        saved = await self.sh._store.async_load()
        self.sh = fixture.OverrideManager(self.sh.hass, self.entry, self.c)
        self.sh._store.saved = saved
        self.c.async_add_listener = Mock()
        self.entry.async_on_unload = Mock()
        await self.sh.async_start()
        tasks = []
        self.entry.async_create_background_task.side_effect = lambda _, task, name: tasks.append(task)
        self.sh._after_poll()
        await asyncio.gather(*tasks)
        # No close attempt for C took place before the interruption.
        self.api.set_attributes.assert_any_await("C", {VENTILATION: "Off"})

    async def test_non_string_name_does_not_prevent_closure(self):
        self.c.data["T"][VENTILATION] = "Off"
        await self.sh.async_set_shelter(True)
        self.api.set_attributes.reset_mock()
        self.c.data["T"].update({VENTILATION: "On", "name": ["East", "East"]})
        tasks = []
        self.entry.async_create_background_task.side_effect = lambda _, task, name: tasks.append(task)
        self.sh._after_poll()
        await asyncio.gather(*tasks)
        self.api.set_attributes.assert_any_await("T", {VENTILATION: "Off"})

    async def test_gap_is_valid_after_clamping(self):
        self.c.data = {"T": {"minHeatSetting": "74"}}
        self.sh.settings.update(system="Auto", heat=70, cool=75)
        await self.sh.async_apply()
        for _, values in [c.args for c in self.api.set_attributes.await_args_list]:
            assert values["coolSetting"] - values["heatSetting"] >= 2

    async def test_invalid_limit_cannot_stop_other_thermostats(self):
        self.c.data = {"A": {}, "B": {"maxHeatSetting":"1e999"}, "C": {}}
        await self.sh.async_apply()
        assert "C" in [c.args[0] for c in self.api.set_attributes.await_args_list]

# The stubs are removed once, by test_robustness (collected after these files).


class StorageChecks(unittest.IsolatedAsyncioTestCase):
    """Home Assistant only logs a failed write: the shelter record is read back and a failure shown."""

    setUp = OverrideChecks.setUp

    async def test_failed_save_is_reported_and_cleared(self):
        real_load = self.sh._store.async_load
        self.sh._store.async_load = Mock(side_effect=lambda: asyncio.sleep(0, result=None))  # nothing on disk
        await self.sh.async_set_shelter(True)
        self.api.set_attributes.assert_any_await("T", {VENTILATION: "Off"})  # outside air still closed
        assert self.sh.storage_error
        assert "storage" in self.sh._notice
        self.sh._store.async_load = real_load
        await self.sh.async_set_shelter(False)
        assert self.sh.storage_error is None

    async def test_legacy_on_is_not_restored(self):
        self.sh._store.saved = {"shelter": {"since": "2026-12-01", "previous": {"T": "On"}, "failed": []}}
        self.entry.async_on_unload = Mock()
        self.c.async_add_listener = Mock()
        await self.sh.async_start()
        await self.sh.async_set_shelter(False)
        assert self.sh.unknown_originals == ["T"]
