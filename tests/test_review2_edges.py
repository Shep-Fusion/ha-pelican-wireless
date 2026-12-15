"""API, coordinator, service and data-shape failure modes from the second outside review (v0.5.6)."""
from unittest.mock import AsyncMock, MagicMock, call
from types import SimpleNamespace as NS
from datetime import date
import pytest
from tests import conftest  # noqa: F401 - installs the offline package loader
from tests import test_robustness as h
from custom_components.pelican.api import PelicanConnectionError, PelicanError, PelicanApi
from custom_components.pelican.history import flatten
from custom_components.pelican.schedule import ScheduleError, event_values

# The stubs are removed once, by test_robustness (collected after these files).


@pytest.fixture
def site():
    state = h.Checks()
    state.setUp()
    return state


def client(status, body, password="dummy"):
    session = MagicMock()
    resp = session.get.return_value.__aenter__.return_value
    resp.status = status
    resp.text.return_value = f"<r>{body}</r>"
    return PelicanApi(session, "site", "user@example.com", password)


@pytest.mark.asyncio
async def test_xml_503_never_prompts_for_password(site):
    site.c.api = client(503, "<success>0</success><message>Authentication service temporarily unavailable</message>")
    for _ in range(2):
        with pytest.raises(h.UpdateFailed):
            await site.c._async_update_data()


@pytest.mark.asyncio
async def test_mask_before_collapsing_whitespace():
    api = client(403, "<message>Invalid login: FAKE  KEY</message>", "FAKE  KEY")
    with pytest.raises(PelicanError) as err:
        await api.get_thermostats()
    assert "FAKE KEY" not in str(err.value)


@pytest.mark.asyncio
async def test_503_cannot_verify_no_events():
    api = client(503, "<message>No events found matching selection criteria.</message>")
    with pytest.raises(PelicanError):
        await api.get_events()


@pytest.mark.asyncio
async def test_thermostat_name_is_not_a_serial():
    api = client(200, "<success>1</success><Thermostat><name>Lab</name></Thermostat>")
    try:
        rows = await api.get_thermostats()
    except PelicanError:
        return
    assert "Lab" not in rows


@pytest.mark.asyncio
async def test_outage_breaks_extended_refusal_streak(site):
    refused = PelicanError("Unknown attribute")
    outage = PelicanConnectionError("timeout")
    site.api.get_thermostats.side_effect = [refused, {"T": {}}, outage, refused, {"T": {}}, outage, refused, {"T": {}}]
    for _ in range(5):
        try:
            await site.c._async_update_data()
        except h.UpdateFailed:
            pass
    assert site.c._basic_until is None


@pytest.mark.asyncio
async def test_30_minute_reprobe_recovers(site, monkeypatch):
    from custom_components.pelican import coordinator
    fake_time = NS(monotonic=lambda: 1.0)
    monkeypatch.setattr(coordinator, "time", fake_time)
    site.api.get_thermostats.side_effect = [PelicanError("attribute"), {"T": {}}] * 3 + [{"T": {"scheduleName": "HA East"}}]
    for _ in range(3):
        await site.c._async_update_data()
    assert site.c._basic_until is not None
    fake_time.monotonic = lambda: 1810.0
    await site.c._async_update_data()
    assert site.c._basic_until is None
    assert "scheduleName" in site.api.get_thermostats.await_args.args[0]


@pytest.mark.asyncio
async def test_new_group_missing_schedule_name_not_claimed_in_sync(site):
    site.g.pushed.clear()
    site.c.data = {"T": {"schedule": "On"}}
    await site.g.async_sync_all()
    assert (site.g.status["g"]["state"] != "In sync" or
            any(req.args[1].get("schedule") == "HA East" for req in site.api.set_attributes.await_args_list))


@pytest.mark.asyncio
async def test_group_with_pending_fallback_does_not_delete_original_on_rename(site):
    site.group.update(name="West", thermostats=["U"])
    site.entry.options["fallback_schedule"] = "Default"
    site.c.data = {"U": {"scheduleName": "HA East", "schedule": "On"}}
    site.g.pushed["g"]["zones"] = ["T", "U"]
    async def apply(serial, values):
        if serial == "T":
            raise PelicanError("timeout")
    site.api.set_attributes.side_effect = apply
    await site.g.async_sync_all()
    site.c.data["U"]["scheduleName"] = "HA West"  # successful U migration reported at the next poll
    await site.g.async_sync_all()
    assert call("SharedSchedule", "name:HA East;", "scheduleDelete:Yes;") not in site.api.set_raw.await_args_list


@pytest.mark.asyncio
async def test_legacy_unknown_setting_warns_before_restore(site):
    # Old releases stored both unknown and known-On as "On" with list-shaped failures.
    site.sh._store.saved = {"shelter": {"since": "2026-12-01", "previous": {"T": "On"}, "failed": []}}
    site.entry.async_on_unload = MagicMock()
    site.c.async_add_listener = MagicMock()
    site.c.data["T"]["outsideVentilation"] = "Off"
    await site.sh.async_start()
    await site.sh.async_set_shelter(False)
    assert call("T", {"outsideVentilation": "On"}) not in site.api.set_attributes.await_args_list or site.sh.unknown_originals or site.sh._notice


def sites(title_a="North", title_b="South"):
    a = NS(api=AsyncMock(), site="one", data={"A": {}})
    b = NS(api=AsyncMock(), site="two", data={"B": {}})
    entries = [NS(runtime_data=a, entry_id="x", title=title_a), NS(runtime_data=b, entry_id="y", title=title_b)]
    registry = NS(async_get=lambda e: NS(platform="pelican", domain="climate", unique_id="pelican_"+e[-1].upper(),
                                         config_entry_id="x" if e.endswith("a") else "y"))
    hass = NS(handlers={}, config_entries=NS(async_entries=lambda _: entries), registry=registry)
    hass.services = NS(has_service=lambda *_: False, async_register=lambda *args, **kw: h.register(hass, *args, **kw))
    h.async_setup_services(hass)
    return hass.handlers, a.api, b.api


@pytest.mark.asyncio
async def test_ambiguous_explicit_id_stops_before_delete():
    handlers, a, b = sites()
    for api in [a, b]:
        api.get_events.side_effect = [[{"eventId": "local42"}], []]
    try:
        await handlers["delete_event"](NS(data={"event_id": ["local42"]}, return_response=True))
    except (RuntimeError, ValueError):
        pass
    a.delete_event.assert_not_awaited()
    b.delete_event.assert_not_awaited()


@pytest.mark.asyncio
async def test_title_does_not_shadow_site():
    handlers, a, b = sites(title_a="two")
    a.get_raw.return_value = b.get_raw.return_value = []
    try:
        await handlers["api_get"](NS(data={"object": "Thermostat", "selection": "", "value": "", "site": "two"}))
    except ValueError:
        pass
    a.get_raw.assert_not_awaited()


@pytest.mark.asyncio
async def test_mixed_delete_verification_preserves_confirmed_failure():
    handlers, a, b = sites()
    ea = {"eventId": "ha-A-20300121-0800"}
    eb = {"eventId": "ha-B-20300121-0800"}
    a.get_events.side_effect = [[ea], [ea]]
    b.get_events.side_effect = [[eb], PelicanConnectionError("timeout")]
    with pytest.raises(RuntimeError):
        await handlers["delete_event"](NS(data={"entity_id": ["climate.a", "climate.b"]}, return_response=False))


@pytest.mark.asyncio
async def test_bulk_delete_does_not_target_unrelated_id():
    handlers, a, b = sites()
    a.get_events.side_effect = [[{"eventId": "ha-A-special"}], []]
    await handlers["delete_event"](NS(data={"entity_id": ["climate.a"]}, return_response=True))
    a.delete_event.assert_not_awaited()


@pytest.mark.asyncio
async def test_verified_readback_mismatch_raises_without_response():
    handlers, a, b = sites()
    day = date(2030, 1, 21)
    data = dict(entity_id=["climate.a"], date=day, start="08:00", end="09:00", heat=68, system="Heat", title="Lab")
    a.get_events.return_value = [dict(eventId="ha-A-20300121-0800", startDate=day.isoformat(),
                                      startTime="08:00", endTime="09:00", system="Heat", heatSetting="60")]
    with pytest.raises(RuntimeError):
        await handlers["set_event"](NS(data=data, return_response=False))


def test_non_finite_setting_is_validation_error():
    with pytest.raises(ScheduleError):
        event_values({"system": "Heat", "heat": "inf"})


def test_partial_influx_series_is_flagged():
    data = {"results": [{"series": [{"name": "x", "columns": ["value"], "values": [[10]], "partial": True}]}]}
    assert flatten(data, 2000)["truncated"]
