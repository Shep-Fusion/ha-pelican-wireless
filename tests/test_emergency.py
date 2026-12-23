"""Emergency controls: economizer off with shelter in place, shutdown and keypad holds, email checks."""
import asyncio
import unittest
from unittest.mock import AsyncMock, Mock
from types import SimpleNamespace as NS
import tests.conftest  # noqa: F401 - installs the offline package loader
from tests import test_robustness as fixture

# The few Home Assistant names entity.py needs, missing from the shared test stubs.
fixture.module("homeassistant.helpers.device_registry", DeviceInfo=dict)
fixture.sys.modules["homeassistant.helpers.update_coordinator"].CoordinatorEntity = type(
    "CoordinatorEntity", (), {"__class_getitem__": classmethod(lambda cls, item: cls)}
)

from custom_components.pelican.emergency import (  # noqa: E402
    EmergencyManager, activation_record, dmarc_verified, forward_decision, key_matches, sender_key,
)
from custom_components.pelican.entity import economizer_volts  # noqa: E402
from custom_components.pelican.override import VENTILATION  # noqa: E402

GOOD = {"Authentication-Results": ("mx.google.com; dkim=pass header.i=@alerts.example.org; spf=pass smtp.mailfrom=alerts.example.org; "
                                   "dmarc=pass (p=REJECT sp=REJECT dis=NONE) header.from=alerts.example.org",)}
FORGED_BELOW = {"Authentication-Results": ("mx.google.com; dmarc=fail (p=NONE) header.from=alerts.example.org",
                                           "evil; dmarc=pass header.from=alerts.example.org")}
SENDER = "County Alerts <notify@alerts.example.org>"


def test_sender_keys():
    assert sender_key(SENDER) == "@alerts.example.org"
    assert sender_key("Someone <someone@gmail.com>") == "someone@gmail.com"  # public provider: exact address only
    assert sender_key("not an address") == ""
    assert key_matches("@alerts.example.org", "other@alerts.example.org")
    assert not key_matches("@alerts.example.org", "x@sub.alerts.example.org")
    assert not key_matches("someone@gmail.com", "else@gmail.com")


def test_dmarc_only_from_the_topmost_header():
    assert dmarc_verified(GOOD, SENDER)
    assert not dmarc_verified(FORGED_BELOW, SENDER)
    assert not dmarc_verified(GOOD, "x@other.example.com")  # header.from must be the sender's domain
    assert not dmarc_verified({}, SENDER) and not dmarc_verified(None, SENDER)
    assert dmarc_verified({"authentication-results": [GOOD["Authentication-Results"][0]]}, SENDER)


def test_activation_keeps_only_verified_senders():
    assert activation_record("email", "order", SENDER, GOOD)["email_key"] == "@alerts.example.org"
    unverified = activation_record("email", "order", SENDER, FORGED_BELOW)
    assert "email_key" not in unverified and unverified["email_verified"] is False
    assert "email_key" not in activation_record("fema", "warning")


def test_forwarding_has_no_other_route():
    shelter = {"email_senders": ["@alerts.example.org"]}
    assert forward_decision(shelter, "other@alerts.example.org", GOOD)[0]
    assert not forward_decision(None, SENDER, GOOD)[0]  # shelter off
    assert not forward_decision({"email_senders": []}, SENDER, GOOD)[0]  # started by FEMA/NWS/smoke
    assert not forward_decision(shelter, "no-reply@accounts.example.com", GOOD)[0]  # e.g. a sign-in code
    assert not forward_decision(shelter, SENDER, FORGED_BELOW)[0]  # spoofed county sender


def test_economizer_reading_survives_relabel():
    on = {"slaves": [{"name": "AE2", "type": "Economizer Output", "value": "2.4"}]}
    off = {"slaves": [{"name": "AE2", "type": "Analog Output", "value": "2.0"}, {"name": "T1", "type": "Supply Temperature", "value": "90"}]}
    assert economizer_volts(on) == 2.4 and economizer_volts(off) == 2.0
    assert economizer_volts({"slaves": [{"name": "A", "type": "Analog Output", "value": "1"},
                                        {"name": "B", "type": "Analog Output", "value": "2"}]}) is None


class EmergencyChecks(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        fixture.Checks.setUp(self)
        self.c.boost = Mock()
        self.c.controllers = {"Z": {"name": "AC-2", "economizer": "On"}}
        self.c.data = {
            "T1": {"name": "Zone 1", "zoneController": "Z", "system": "Heat", "schedule": "On",
                   "frontKeypad": "On", VENTILATION: "On"},
            "T2": {"name": "Zone 2", "zoneController": "Z", "system": "Auto", "schedule": "On",
                   "frontKeypad": "On", VENTILATION: "On", "statusDisplay": "Unreachable"},
            "F1": {"name": "Floor 1", "system": "Cool", "schedule": "On", "frontKeypad": "Off", VENTILATION: "On"},
        }
        self.c.override = self.sh
        self.em = EmergencyManager(None, self.entry, self.c)
        self.c.emergency = self.em
        self.tasks = []
        self.entry.async_create_background_task.side_effect = lambda _, task, name: self.tasks.append(task)

    async def run_tasks(self):
        while self.tasks:
            await self.tasks.pop(0)

    async def test_shelter_switches_economizer_off_and_back_on(self):
        await self.sh.async_set_shelter(True, activation_record("fema", "Shelter in Place Warning"))
        self.api.set_controller.assert_awaited_with("Z", {"economizer": "Off"})
        assert self.sh.shelter["economizer"] == {"Z": "On"}
        assert self.sh.shelter["activations"][-1]["source"] == "fema"
        # The controller reports On again (someone at the unit): closed again after the poll.
        self.api.set_controller.reset_mock()
        self.sh._after_poll()
        await self.run_tasks()
        self.api.set_controller.assert_awaited_with("Z", {"economizer": "Off"})
        await self.sh.async_set_shelter(False)
        self.api.set_controller.assert_awaited_with("Z", {"economizer": "On"})
        assert self.sh.restore_economizer == {}

    async def test_economizer_that_was_off_stays_off(self):
        self.c.controllers["Z"]["economizer"] = "Off"
        await self.sh.async_set_shelter(True)
        await self.sh.async_set_shelter(False)
        assert ("Z", {"economizer": "On"}) not in [c.args for c in self.api.set_controller.await_args_list]

    async def test_outside_air_closed_ignores_offline_thermostat(self):
        await self.sh.async_set_shelter(True)
        for serial in ("T1", "F1"):
            self.c.data[serial][VENTILATION] = "Off"
        self.c.controllers["Z"]["economizer"] = "Off"
        assert self.sh.outside_air_closed()
        assert not self.sh.confirmed()  # strict check still waits for Zone 2
        self.c.controllers["Z"]["economizer"] = "On"
        assert not self.sh.outside_air_closed()

    async def test_email_sender_recorded_only_when_verified(self):
        await self.sh.async_set_shelter(True, activation_record("email", "order", SENDER, FORGED_BELOW))
        assert not self.sh.shelter.get("email_senders")
        await self.sh.async_set_shelter(True, activation_record("email", "order", SENDER, GOOD))
        assert self.sh.shelter["email_senders"] == ["@alerts.example.org"]

    async def test_shutdown_holds_unit_zones_and_restores(self):
        assert self.em.shutdown_keys() == ["shutdown_Z", "shutdown_standalone"]
        assert self.em.label("shutdown_standalone") == "Floor 1" and self.em.label("shutdown_Z") == "AC-2"
        await self.em.async_set("shutdown_Z", True, activation_record("fema", "Hazardous Materials Warning"))
        sent = {c.args[0]: c.args[1] for c in self.api.set_attributes.await_args_list if "system" in c.args[1]}
        assert sent == {"T1": {"system": "Off", "schedule": "Off"}, "T2": {"system": "Off", "schedule": "Off"}}
        assert self.sh.shelter is not None  # shutdown includes shelter in place
        assert self.em.held_serials() == {"T1", "T2"}
        # A schedule switches Zone 1 back on: held again after the poll; the offline zone is left alone.
        self.c.data["T1"].update(system="Heat", schedule="On")
        self.c.data["T2"].update(system="Off", schedule="Off")
        self.api.set_attributes.reset_mock()
        self.em._after_poll()
        await self.run_tasks()
        assert [c.args for c in self.api.set_attributes.await_args_list] == [("T1", {"system": "Off", "schedule": "Off"})]
        self.api.set_attributes.reset_mock()
        await self.em.async_set("shutdown_Z", False)
        restored = {c.args[0]: c.args[1] for c in self.api.set_attributes.await_args_list}
        assert restored == {"T1": {"system": "Heat", "schedule": "On"}, "T2": {"system": "Auto", "schedule": "On"}}
        assert self.sh.shelter is not None  # shelter in place is released separately

    async def test_refused_restore_is_retried(self):
        await self.em.async_set("keypads", True)
        self.api.set_attributes.side_effect = fixture.PelicanError("busy")
        await self.em.async_set("keypads", False)
        assert set(self.em.restore) == {"T1", "T2"}  # Floor 1 was already locked: nothing to restore there
        assert self.em.restore["T1"] == {"frontKeypad": "On"}
        self.api.set_attributes.side_effect = None
        self.em._after_poll()
        await self.run_tasks()
        assert self.em.restore == {}

    async def test_originals_survive_restart(self):
        await self.em.async_set("keypads", True)
        saved = await self.em._store.async_load()
        again = EmergencyManager(None, self.entry, self.c)
        again._store.saved = saved
        self.c.async_add_listener = Mock()
        self.entry.async_on_unload = Mock()
        await again.async_start()
        assert again.holds["keypads"]["previous"]["T1"] == {"frontKeypad": "On"}
