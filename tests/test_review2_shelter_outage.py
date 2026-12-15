"""Shelter in place through a network drop and an unreachable thermostat (v0.5.7)."""
import asyncio
import unittest
import unittest.mock
import tests.conftest  # noqa: F401 - installs the offline package loader
from tests import test_review2_override as base
from custom_components.pelican.api import PelicanConnectionError, PelicanError
from custom_components.pelican.override import VENTILATION


class OutageChecks(unittest.IsolatedAsyncioTestCase):
    setUp = base.OverrideChecks.setUp

    def _three(self):
        self.c.data = {s: {VENTILATION: "On", "name": s} for s in ("A", "B", "C")}

    async def _poll(self):
        tasks = []
        self.entry.async_create_background_task.side_effect = lambda _, task, name: tasks.append(task)
        self.sh._after_poll()
        await asyncio.gather(*tasks)

    async def test_network_drop_stops_after_first_failure(self):
        self._three()
        self.api.set_attributes.side_effect = PelicanConnectionError("timeout")
        await self.sh.async_set_shelter(True)
        assert self.api.set_attributes.await_count == 1  # not one 20 s timeout per thermostat
        sh = self.sh.shelter
        assert sh["closing"] == ["A", "B", "C"] and not sh["failed"]
        attrs = self.switch.extra_state_attributes
        assert attrs["pelican_not_answering"] and attrs["refused"] == []
        assert "Not reached yet" in self.sh._notice and "Refused" not in self.sh._notice

    async def test_no_writes_after_failed_poll_then_catch_up(self):
        self._three()
        self.api.set_attributes.side_effect = PelicanConnectionError("timeout")
        await self.sh.async_set_shelter(True)
        self.api.set_attributes.reset_mock(side_effect=True)
        self.c.last_update_success = False
        await self._poll()
        self.api.set_attributes.assert_not_awaited()
        self.c.last_update_success = True
        await self._poll()
        assert self.api.set_attributes.await_count == 3
        assert not self.sh.shelter["closing"] and not self.sh.shelter["not_reached"]

    async def test_restore_stops_after_first_failure(self):
        self._three()
        await self.sh.async_set_shelter(True)
        self.api.set_attributes.reset_mock()
        self.api.set_attributes.side_effect = PelicanConnectionError("timeout")
        await self.sh.async_set_shelter(False)
        assert self.api.set_attributes.await_count == 1
        assert set(self.sh.restore) == {"A", "B", "C"}

    async def test_unreachable_thermostat_tried_once(self):
        self._three()
        self.c.data["C"]["statusDisplay"] = "Unreachable"
        self.api.set_attributes.side_effect = lambda serial, _: (_ for _ in ()).throw(PelicanError("offline")) if serial == "C" else None
        await self.sh.async_set_shelter(True)
        for s in ("A", "B"):
            self.c.data[s][VENTILATION] = "Off"
        self.api.set_attributes.reset_mock()
        self.c.boost = unittest.mock.Mock()
        for _ in range(3):
            await self._poll()
        self.api.set_attributes.assert_not_awaited()
        self.c.boost.assert_not_called()  # no minute-by-minute polling for it
        # Back online: closed again.
        self.api.set_attributes.side_effect = None
        self.c.data["C"]["statusDisplay"] = "Waiting"
        await self._poll()
        self.api.set_attributes.assert_awaited_once_with("C", {VENTILATION: "Off"})

