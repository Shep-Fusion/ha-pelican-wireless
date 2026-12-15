"""Schedule group failure modes from the second outside review (v0.5.6): interrupted and partial pushes, cleanup claims, pending thermostats."""
import asyncio
from unittest.mock import call

import pytest

from tests import conftest  # noqa: F401  # skip HA integration initialization
from tests import test_robustness as harness


@pytest.fixture
def site():
    state = harness.Checks()
    state.setUp()
    return state


@pytest.mark.asyncio
async def test_deleted_group_cannot_overwrite_reassigned_zone(site):
    site.entry.options.update(groups=[], fallback_schedule="Default")
    site.api.set_attributes.side_effect = harness.PelicanError("offline")
    await site.g.async_sync_all()
    site.api.set_attributes.reset_mock(side_effect=True)
    site.entry.options["groups"] = [dict(site.group, id="new", name="West")]
    await site.g.async_sync_all()
    assert site.api.set_attributes.await_args.args[1].get("schedule") == "HA West"


@pytest.mark.asyncio
async def test_cleanup_cannot_delete_a_different_group_using_the_same_name(site):
    site.entry.options.update(groups=[], fallback_schedule="Default")
    site.api.set_attributes.side_effect = harness.PelicanError("offline")
    await site.g.async_sync_all()
    site.api.set_attributes.reset_mock(side_effect=True)
    site.entry.options["groups"] = [dict(site.group, id="new")]
    await site.g.async_sync_all()
    delete = call("SharedSchedule", "name:HA East;", "scheduleDelete:Yes;")
    assert delete not in site.api.set_raw.await_args_list


@pytest.mark.asyncio
async def test_initial_push_keeps_counts_of_days_completed_before_error(site):
    site.g.pushed.clear()
    # Sunday has one slot, Monday three. The first write on Tuesday fails.
    site.api.set_raw.side_effect = [None] * 4 + [harness.PelicanError("timeout")]
    await site.g.async_sync_all()
    site.api.set_raw.reset_mock(side_effect=True)
    site.g._read_week.return_value = {}
    await site.g.async_sync_all()
    for n in (2, 3):
        selection = f"name:HA East;dayOfWeek:Monday;setTime:{n};"
        assert call("SharedSchedule", selection, "delete:Yes;") in site.api.set_raw.await_args_list


@pytest.mark.asyncio
async def test_deleting_a_partial_first_push_never_targets_an_empty_name(site):
    site.g.pushed.clear()
    site.api.set_raw.side_effect = [None, harness.PelicanError("timeout")]
    await site.g.async_sync_all()
    site.api.set_raw.reset_mock(side_effect=True)
    site.entry.options["groups"] = []
    await site.g.async_sync_all()
    delete = call("SharedSchedule", "name:;", "scheduleDelete:Yes;")
    assert delete not in site.api.set_raw.await_args_list


@pytest.mark.asyncio
async def test_tuesday_failure_does_not_skip_mondays_current_settings(site):
    # The repository test fixture sets local time to Monday 09:00.
    site.group["occupied"]["heat"] = 72
    site.week["tuesday"] = site.week["monday"]
    site.api.set_raw.side_effect = [None] * 3 + [harness.PelicanError("timeout")]
    await site.g.async_sync_all()
    site.api.set_raw.reset_mock(side_effect=True)
    await site.g.async_sync_all()
    assert call("T", {"system": "Heat", "heatSetting": 72}) in site.api.set_attributes.await_args_list


@pytest.mark.asyncio
async def test_pending_thermostat_missing_from_poll_does_not_report_success(site):
    site.group["occupied"]["heat"] = 72
    site.api.set_attributes.side_effect = harness.PelicanError("offline")
    await site.g.async_sync_all()
    site.api.set_attributes.reset_mock(side_effect=True)
    site.c.data = {}
    await site.g.async_sync_all()
    assert site.g.pushed["g"]["pending"] == ["T"]
    assert site.g.status["g"]["state"] != "In sync"


@pytest.mark.asyncio
async def test_interrupted_edit_can_be_reverted_after_restart(site):
    await site.g._save()
    site.group["occupied"]["heat"] = 72
    site.api.set_raw.side_effect = [None, None, asyncio.CancelledError()]
    with pytest.raises(asyncio.CancelledError):
        await site.g.async_sync_all()
    # Monday 08:00 was already changed to 72 before cancellation. Restore
    # HA's persisted record, then revert that change in the helper.
    site.g.pushed = (await site.g._store.async_load())["groups"]
    site.group["occupied"]["heat"] = 68
    site.api.set_raw.reset_mock(side_effect=True)
    await site.g.async_sync_all()
    assert any(
        "dayOfWeek:Monday;setTime:2;" in request.args[1] and "heatSetting:68;" in request.args[2]
        for request in site.api.set_raw.await_args_list
    )
