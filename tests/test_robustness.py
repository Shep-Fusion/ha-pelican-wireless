"""Failure modes found in an outside review of v0.5.4, run without Home Assistant.

Home Assistant isn't installed for these tests, so its few modules the managers use are stubbed
for this test module only, and the real ones (if installed) are put back afterwards.
The scenarios: a transient Pelican error mustn't leave polling degraded; shelter in place keeps
the original ventilation settings whatever happens; group schedules recover from partial writes,
refusals and renames; services act on the right site; credentials never show in errors.
"""

from __future__ import annotations

import asyncio
import copy
from datetime import datetime
import sys
from types import ModuleType, SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, MagicMock, Mock, call

# The modules that import Home Assistant (the others are shared with the other test files).
_PURE = {f"custom_components.pelican.{m}" for m in ("api", "const", "history", "schedule")}


def _ha_modules() -> list[str]:
    return [
        k for k in sys.modules
        if k == "homeassistant" or k.startswith("homeassistant.")
        or (k.startswith("custom_components.pelican.") and k not in _PURE)
    ]


_SAVED = {k: sys.modules[k] for k in _ha_modules()}
for _k in list(_SAVED):
    del sys.modules[_k]


def module(name, **attrs):
    obj = sys.modules[name] = ModuleType(name)
    obj.__dict__.update(attrs)
    if "." in name:
        parent, child = name.rsplit(".", 1)
        setattr(sys.modules[parent], child, obj)
    return obj


class Coordinator:
    def __class_getitem__(cls, item):
        return cls

    def __init__(self, *args, **kwargs):
        self.data = None
        self.last_update_success = True
        self.async_request_refresh = AsyncMock()


class Store:
    def __init__(self, *args):
        self.saved = {}

    async def async_save(self, data):
        self.saved = copy.deepcopy(data)

    async def async_load(self):
        return copy.deepcopy(self.saved)


class AuthFailed(Exception):
    pass


class UpdateFailed(Exception):
    pass


def identity(x):
    return x


def register(hass, domain, name, handler, *args, **kwargs):
    hass.handlers[name] = handler


module("homeassistant")
module("homeassistant.core", CALLBACK_TYPE=object, Event=object, HomeAssistant=object,
       callback=identity, ServiceCall=object, ServiceResponse=object,
       SupportsResponse=NS(ONLY=1, OPTIONAL=2))
module("homeassistant.config_entries", ConfigEntry=object)
module("homeassistant.exceptions", ConfigEntryAuthFailed=AuthFailed,
       HomeAssistantError=RuntimeError, ServiceValidationError=ValueError)
module("homeassistant.helpers")
module("homeassistant.helpers.update_coordinator", DataUpdateCoordinator=Coordinator,
       UpdateFailed=UpdateFailed)
module("homeassistant.helpers.storage", Store=Store)
module("homeassistant.helpers.event", async_call_later=None,
       async_track_state_change_event=None, async_track_time_interval=None)
module("homeassistant.helpers.aiohttp_client", async_get_clientsession=None)
module("homeassistant.helpers.service", async_register_admin_service=register)
module("homeassistant.helpers.entity_registry", async_get=lambda hass: hass.registry)
module("homeassistant.helpers.config_validation", date=identity, string=str,
       ensure_list=identity, entity_ids=identity)
module("homeassistant.util", dt=NS(now=lambda: datetime(2026, 12, 14, 9, 0)))


from custom_components.pelican.api import PelicanApi, PelicanError  # noqa: E402
from custom_components.pelican.coordinator import PelicanCoordinator  # noqa: E402
from custom_components.pelican.groups import GroupManager  # noqa: E402
from custom_components.pelican.override import OverrideManager  # noqa: E402
from custom_components.pelican.services import async_setup_services  # noqa: E402


def teardown_module() -> None:
    """Put back the real Home Assistant modules (or none) for the other test files."""
    for name in _ha_modules():
        del sys.modules[name]
    sys.modules.update(_SAVED)


class Checks(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.group = dict(id="g", name="East", schedule_entity="schedule.east",
                          thermostats=["T"], occupied={"system": "Heat", "heat": 68},
                          unoccupied={"system": "Off"})
        self.entry = NS(entry_id="one", options={"groups": [self.group]},
                        async_create_background_task=Mock())
        self.api = AsyncMock()
        self.api.get_zone_controllers.return_value = {}
        self.api.get_devices.return_value = {}
        self.c = PelicanCoordinator(None, self.entry, self.api, "site")
        self.c._discovered = True
        self.c.data = {"T": {"scheduleName": "HA East", "schedule": "On",
                             "outsideVentilation": "On"}}
        self.sh = OverrideManager(None, self.entry, self.c)
        self.g = GroupManager(None, self.entry, self.c)
        self.week = {"monday": [{"from": "08:00", "to": "17:00"}]}
        self.g._read_week = AsyncMock(return_value=self.week)
        self.g.pushed["g"] = dict(pelican="HA East", zones=["T"],
                                  days=self.g._plan(self.group, self.week))

    async def test_01_timeout_recovers_extended_fields(self):
        self.api.get_thermostats.side_effect = [PelicanError("timeout"), {}, {}]
        for _ in range(2):
            try:
                await self.c._async_update_data()
            except UpdateFailed:
                pass
        attrs = self.api.get_thermostats.call_args.args[0]
        self.assertTrue({"outsideVentilation", "scheduleName"}.issubset(attrs),
                        "Even the next poll omits ventilation and schedule name")

    async def test_02_missing_name_does_not_override_manual_settings(self):
        self.c.data["T"].pop("scheduleName")
        for _ in range(2):
            await self.g.async_sync_all()
        self.api.set_attributes.assert_not_awaited()

    async def test_03_shelter_off_retains_absent_zone(self):
        await self.sh.async_set_shelter(True)
        self.c.data = {"B": {"outsideVentilation": "Off"}}
        await self.sh.async_set_shelter(False)
        restored = call("T", {"outsideVentilation": "On"}) in self.api.set_attributes.await_args_list
        self.assertTrue(restored or self.sh.restore.get("T") == "On",
                        "T was neither restored nor queued")

    async def test_04_reactivation_preserves_pending_restore(self):
        await self.sh.async_set_shelter(True)
        self.c.data["T"]["outsideVentilation"] = "Off"
        self.api.set_attributes.side_effect = PelicanError("offline")
        await self.sh.async_set_shelter(False)
        self.api.set_attributes.side_effect = None
        await self.sh.async_set_shelter(True)
        await self.sh.async_set_shelter(False)
        self.api.set_attributes.assert_awaited_with("T", {"outsideVentilation": "On"})

    async def test_05_shelter_interrupted_before_second_write(self):
        self.c.data["B"] = {"outsideVentilation": "On"}
        self.api.set_attributes.side_effect = [None, asyncio.CancelledError()]
        with self.assertRaises(asyncio.CancelledError):
            await self.sh.async_set_shelter(True)
        saved = await self.sh._store.async_load()
        self.assertEqual((saved.get("shelter") or {}).get("previous", {}).get("T"), "On")

    async def test_06_failed_cleanup_retries_old_slots(self):
        self.g._read_week.return_value = {}
        self.api.set_raw.side_effect = [None, PelicanError("delete failed")]
        await self.g.async_sync_all()
        self.assertEqual(self.g.status["g"]["state"], "Error")
        self.api.set_raw.reset_mock(side_effect=True)
        await self.g.async_sync_all()
        for n in (2, 3):
            self.assertIn(call("SharedSchedule", f"name:HA East;dayOfWeek:Monday;setTime:{n};",
                               "delete:Yes;"), self.api.set_raw.await_args_list,
                          f"Monday slot {n} was never cleared. Status {self.g.status['g']['state']}")

    async def test_07_retry_failed_current_settings(self):
        self.group["occupied"]["heat"] = 70
        self.api.set_attributes.side_effect = [PelicanError("offline"), None]
        await self.g.async_sync_all()
        self.assertEqual(self.g.status["g"]["state"], "Partly in sync")
        await self.g.async_sync_all()
        self.assertEqual(self.api.set_attributes.await_count, 2, self.g.status["g"]["state"])

    async def test_08_missing_member_on_rename_is_not_removed(self):
        self.c.data = {"another": {}}
        self.group["name"] = "New East"
        self.entry.options["fallback_schedule"] = "Default"
        await self.g.async_sync_all()
        self.api.set_attributes.assert_not_awaited()
        self.assertNotIn(call("SharedSchedule", "name:HA East;", "scheduleDelete:Yes;"),
                         self.api.set_raw.await_args_list)

    async def test_09_delete_routes_to_owning_site(self):
        first, second = AsyncMock(), AsyncMock()
        a = NS(api=first, data={"A": {}})
        b = NS(api=second, data={"B": {}})
        entries = [NS(runtime_data=a, entry_id="a"), NS(runtime_data=b, entry_id="b")]
        entity = NS(platform="pelican", domain="climate", unique_id="pelican_B",
                    config_entry_id="b")
        hass = NS(handlers={}, config_entries=NS(async_entries=lambda _: entries),
                  registry=NS(async_get=lambda _: entity))
        hass.services = NS(has_service=lambda *_: False,
                           async_register=lambda *a, **kw: register(hass, *a, **kw))
        async_setup_services(hass)
        eid = "ha-B-20261214-0800"
        first.get_events.return_value = []
        second.get_events.side_effect = [[{"eventId": eid, "serialNo": "B"}], []]
        result = await hass.handlers["delete_event"](NS(data={"entity_id": ["climate.b"]}))
        self.assertEqual(first.delete_event.await_count, 0, f"wrong site received delete, result {result}")
        second.delete_event.assert_awaited_once_with(eid)

    async def test_10_optional_denial_allows_thermostat_read(self):
        def get(url, params, **kw):
            zc = params["object"] == "ZoneController"
            body = ("<success>0</success><message>Not authorized for ZoneController</message>"
                    if zc else "<success>1</success><Thermostat><serialNo>T</serialNo></Thermostat>")
            ctx = MagicMock()
            ctx.__aenter__.return_value = NS(status=403 if zc else 200,
                                             text=AsyncMock(return_value=f"<r>{body}</r>"))
            return ctx
        self.c.api = PelicanApi(NS(get=get), "site", "user", "secret")
        outcomes = []
        for _ in range(2):
            try:
                outcomes.append("T" in await self.c._async_update_data())
            except (UpdateFailed, AuthFailed) as err:
                outcomes.append(type(err).__name__)
        self.assertEqual(outcomes, [True, True])

    async def test_11_redact_xml_error(self):
        ctx = MagicMock()
        text = "<r><success>0</success><message>Invalid login FAKE-SECRET</message></r>"
        ctx.__aenter__.return_value = NS(status=403, text=AsyncMock(return_value=text))
        api = PelicanApi(NS(get=lambda *a, **kw: ctx), "site", "user", "FAKE-SECRET")
        with self.assertRaises(PelicanError) as err:
            await api.get_thermostats()
        self.assertNotIn("FAKE-SECRET", str(err.exception))

    async def test_12_unknown_ventilation_is_not_restored_to_on(self):
        self.c.data["T"].pop("outsideVentilation")
        await self.sh.async_set_shelter(True)
        await self.sh.async_set_shelter(False)
        self.assertNotIn(call("T", {"outsideVentilation": "On"}),
                         self.api.set_attributes.await_args_list)




class MoreChecks(unittest.IsolatedAsyncioTestCase):
    """Further cases around the same fixes."""

    setUp = Checks.setUp

    async def test_extended_refusal_falls_back_then_retries(self):
        # Pelican refusing the extra attributes (not a timeout) uses the basic list for that poll;
        # after 3 refusals in a row it keeps to it for a while, then tries the full list again.
        refused = PelicanError("Unknown attribute minCoolSetting")
        self.api.get_thermostats.side_effect = lambda attrs: (_ for _ in ()).throw(refused) if "scheduleName" in attrs else {"T": {}}
        for _ in range(3):
            assert "T" in await self.c._async_update_data()
        assert self.c._basic_until is not None
        self.api.get_thermostats.reset_mock()
        await self.c._async_update_data()
        assert "scheduleName" not in self.api.get_thermostats.call_args.args[0]

    async def test_login_counter_resets_on_other_failures(self):
        from custom_components.pelican.api import PelicanAuthError, PelicanConnectionError

        self.c.data = {"T": {}}
        self.api.get_thermostats.side_effect = [
            PelicanAuthError("Invalid login"), PelicanConnectionError("timeout"), PelicanAuthError("Invalid login")
        ]
        for _ in range(3):
            with self.assertRaises(UpdateFailed):
                await self.c._async_update_data()

    async def test_shelter_saved_before_any_write(self):
        saved_before: list = []

        async def write(serial, values):
            saved_before.append(copy.deepcopy(self.sh._store.saved))

        self.api.set_attributes.side_effect = write
        await self.sh.async_set_shelter(True)
        assert saved_before[0]["shelter"]["previous"] == {"T": "On"}

    async def test_shelter_reclose_failure_shown(self):
        await self.sh.async_set_shelter(True)
        self.api.set_attributes.side_effect = PelicanError("offline")
        await self.sh._reclose(["T"])
        assert self.sh.shelter["failed"] == {"T": "T"}
        assert self.sh.zone_report()["open"] == ["T"]

    async def test_group_pending_survives_missing_poll(self):
        self.group["occupied"]["heat"] = 70
        self.api.set_attributes.side_effect = PelicanError("offline")
        await self.g.async_sync_all()
        self.c.data = {}
        self.api.set_attributes.side_effect = None
        await self.g.async_sync_all()
        assert self.g.pushed["g"]["pending"] == ["T"]
        assert self.api.set_attributes.await_count == 1

    async def test_rename_cleanup_after_move_confirmed(self):
        self.group["name"] = "New East"
        await self.g.async_sync_all()
        assert ("SharedSchedule", "name:HA East;", "scheduleDelete:Yes;") not in [c.args for c in self.api.set_raw.await_args_list]
        assert self.g.pushed["g"]["cleanup"] == ["HA East"]
        self.c.data["T"]["scheduleName"] = "HA New East"
        await self.g.async_sync_all()
        assert call("SharedSchedule", "name:HA East;", "scheduleDelete:Yes;") in self.api.set_raw.await_args_list
        assert "cleanup" not in self.g.pushed["g"]

    async def test_override_errors_keyed_by_serial(self):
        self.c.data = {"T": {"name": "Same"}, "U": {"name": "Same"}}
        self.api.set_attributes.side_effect = PelicanError("offline")
        self.sh.settings.update(system="Heat", heat=68)
        await self.sh.async_apply()
        assert set(self.sh.last["errors"]) == {"T", "U"}
        assert self.sh.last["count"] == 0

    async def test_api_site_must_be_named_with_two_sites(self):
        a, b = NS(api=AsyncMock(), site="one", data={}), NS(api=AsyncMock(), site="two", data={})
        entries = [NS(runtime_data=a, entry_id="a", title="one"), NS(runtime_data=b, entry_id="b", title="two")]
        hass = NS(handlers={}, config_entries=NS(async_entries=lambda _: entries), registry=NS(async_get=lambda _: None))
        hass.services = NS(has_service=lambda *_: False, async_register=lambda *a, **kw: register(hass, *a, **kw))
        async_setup_services(hass)
        with self.assertRaises(ValueError):
            await hass.handlers["api_get"](NS(data={"object": "Thermostat", "selection": "", "value": ""}))
        b.api.get_raw.return_value = []
        await hass.handlers["api_get"](NS(data={"site": "two", "object": "Thermostat", "selection": "", "value": ""}))
        b.api.get_raw.assert_awaited_once()
        a.api.get_raw.assert_not_awaited()

    async def test_bulk_delete_only_this_thermostats_events(self):
        api = AsyncMock()
        coord = NS(api=api, site="one", data={"B": {}})
        entries = [NS(runtime_data=coord, entry_id="a", title="one")]
        entity = NS(platform="pelican", domain="climate", unique_id="pelican_B", config_entry_id="a")
        hass = NS(handlers={}, config_entries=NS(async_entries=lambda _: entries), registry=NS(async_get=lambda _: entity))
        hass.services = NS(has_service=lambda *_: False, async_register=lambda *a, **kw: register(hass, *a, **kw))
        async_setup_services(hass)
        # Pelican answering with another thermostat's event (say a selection it ignored) isn't deleted.
        api.get_events.side_effect = [[{"eventId": "ha-B-20261214-0800"}, {"eventId": "ha-BX-20261214-0800"}, {"eventId": "mine"}], []]
        await hass.handlers["delete_event"](NS(data={"entity_id": ["climate.b"]}, return_response=True))
        api.delete_event.assert_awaited_once_with("ha-B-20261214-0800")

    async def test_failed_write_raises_without_response(self):
        api = AsyncMock()
        coord = NS(api=api, site="one", data={"B": {}})
        entries = [NS(runtime_data=coord, entry_id="a", title="one")]
        entity = NS(platform="pelican", domain="climate", unique_id="pelican_B", config_entry_id="a")
        hass = NS(handlers={}, config_entries=NS(async_entries=lambda _: entries), registry=NS(async_get=lambda _: entity))
        hass.services = NS(has_service=lambda *_: False, async_register=lambda *a, **kw: register(hass, *a, **kw))
        async_setup_services(hass)
        api.set_event.side_effect = PelicanError("offline")
        data = {"entity_id": ["climate.b"], "date": datetime(2026, 12, 20).date(), "start": "08:00", "end": "09:00",
                "system": "Heat", "heat": 68, "title": "HA"}
        result = await hass.handlers["set_event"](NS(data=data, return_response=True))
        assert result["climate.b"]["written"] is False
        with self.assertRaises(RuntimeError):
            await hass.handlers["set_event"](NS(data=data, return_response=False))
