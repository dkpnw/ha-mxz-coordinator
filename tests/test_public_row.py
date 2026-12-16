"""Each fact on a room's public row has one owner, read when the row is shown.

A plan is what one compute decided. A room's row on the plan sensor also shows what other
controllers know now: whether a fan speed is held, the reasons, the last command's
delivery, the freeze floor and a cloud head's write state. The plan used to carry a copy
of each of those five, and the coordinator wrote over the copies after planning: twice
after the apply, four times on every published delivery. A copy that nothing had written
over yet was stale, so the row said the fan was not held for seconds after the Fan auto
switch said it was.

Now the plan keeps the decision only and can't be written after it is made. Each of the
five is read from its controller when a row is rendered, so every surface shows the same
thing at the same moment, with no new plan needed: a held fan speed, and a command a head
refused.

Every room, head, sensor and value is invented; nothing here is a hardware result.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import FrozenInstanceError, asdict, fields
from typing import Any

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from custom_components.mxz_coordinator.const import MODE_COOL, MODE_HEAT
from custom_components.mxz_coordinator.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.mxz_coordinator.plan import Plan, RoomPlan
from custom_components.mxz_coordinator.planner import held_back
from tests.property_rig import TARGET, Rig, open_rig
from tests.test_apply_plan import _room

# The five facts other controllers own.
REPORTED = {"fan_hold", "control_reasons", "floor", "delivery", "head"}


async def _cooling(hass: HomeAssistant, freezer: Any) -> Rig:
    rig = await open_rig(hass, freezer, temps=(TARGET + 6, TARGET))
    assert (rig.heads[0].mode, rig.fan_auto_switch(), rig.row()["fan_hold"]) == ("cool", "on", False)
    return rig


async def _ask_fan(rig: Rig, speed: str) -> None:
    """``climate.set_fan_mode`` on the first room's thermostat. No time passes after it, so no
    new plan is computed."""
    await rig.hass.services.async_call(
        "climate", "set_fan_mode",
        {"entity_id": rig.eid("_primary_thermostat"), "fan_mode": speed}, blocking=True,
    )
    await rig.hass.async_block_till_done()


async def _diagnostics_row(rig: Rig) -> dict[str, Any]:
    """The first room's row as diagnostics shows it (its ``last_decision``)."""
    shown = await async_get_config_entry_diagnostics(rig.hass, rig.entry)
    return shown["rooms"]["primary"]["last_decision"]


def _decided(plan: Plan | None) -> dict[str, Any]:
    assert plan is not None
    return deepcopy(asdict(plan))


# -- the plan is the decision, and nothing else ----------------------------------------------
def test_the_plan_row_keeps_no_copy_of_what_other_controllers_report() -> None:
    """A second copy is a second owner. The five are not fields of the plan's room."""
    assert not REPORTED & {field.name for field in fields(RoomPlan)}


async def test_a_plan_cannot_be_written_after_it_is_decided(hass: HomeAssistant, freezer: Any) -> None:
    """No rewrite after planning, by construction: the plan and its rooms are frozen."""
    rig = await _cooling(hass, freezer)
    plan = rig.coord.data
    with pytest.raises(FrozenInstanceError):
        plan.state = MODE_HEAT
    with pytest.raises(FrozenInstanceError):
        plan.rooms[0].engage = MODE_HEAT
    assert (plan.state, plan.rooms[0].engage) == (MODE_COOL, MODE_COOL)
    await rig.close()


def test_the_dwell_replay_counts_a_room_as_its_compute_counted_it() -> None:
    """The mode-change hold's wakeup replays the arbitration from the plan. Whether a cloud
    head was out of MXZ's control is part of that decision, so the plan keeps it; it used to
    be read back out of the row's head report. A room calling for heat holds the plan back
    from heat while the hold is closed; the same room with its head out does not count."""
    calling = _room(demand=MODE_HEAT, engage=MODE_HEAT)
    assert held_back([calling], current=MODE_COOL, resting=None)
    assert not held_back([_room(demand=MODE_HEAT, engage=MODE_HEAT, cloud_out=True)], current=MODE_COOL, resting=None)
    # Safety priority still counts it, as in the compute (planner.holds).
    out_but_safety = _room(demand=MODE_HEAT, engage=MODE_HEAT, cloud_out=True, safety_priority=True)
    assert held_back([out_but_safety], current=MODE_COOL, resting=None)


# -- what the controllers report shows at once, the same everywhere ---------------------------
async def test_a_held_fan_speed_shows_on_the_row_at_once(hass: HomeAssistant, freezer: Any) -> None:
    """A speed asked for on the thermostat is held from that moment. The row, the Fan auto
    switch and diagnostics all say so before any new plan, and all say it is handed back the
    moment Auto is asked for."""
    rig = await _cooling(hass, freezer)
    plan, decided = rig.coord.data, _decided(rig.coord.data)
    await _ask_fan(rig, "low")
    assert rig.coord.data is plan  # no compute in between
    assert (rig.fan_auto_switch(), rig.row()["fan_hold"]) == ("off", True)
    assert await _diagnostics_row(rig) == rig.row()
    await _ask_fan(rig, "auto")
    assert rig.coord.data is plan
    assert (rig.fan_auto_switch(), rig.row()["fan_hold"]) == ("on", False)
    assert await _diagnostics_row(rig) == rig.row()
    assert _decided(rig.coord.data) == decided  # the reports changed; the decision did not
    await rig.close()


async def test_the_fan_auto_switch_and_the_row_never_disagree(hass: HomeAssistant, freezer: Any) -> None:
    """Fan auto turned off holds the speed the head shows; turned on, it hands the fan back.
    Neither sends the head anything, and the recompute each asks for can wait out a cooldown.
    The row shows what the switch shows from the same moment, on the plan that stood."""
    rig = await _cooling(hass, freezer)
    plan = rig.coord.data
    for on in (False, True):
        await hass.services.async_call(
            "switch", "turn_on" if on else "turn_off", {"entity_id": rig.eid("_primary_fan_auto")}, blocking=True,
        )
        await hass.async_block_till_done()
        assert rig.coord.data is plan  # no compute in between
        assert (rig.fan_auto_switch(), rig.row()["fan_hold"]) == ("on" if on else "off", not on)
        assert rig.row(1)["fan_hold"] is False  # the other room's row is its own
    await rig.close()


async def test_a_refused_command_shows_on_the_room_at_once_and_everywhere(
    hass: HomeAssistant, freezer: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A send its head refuses is never shown as fine. The room's row, its thermostat and
    diagnostics show the refusal and the head's message, with no new plan, and the plan
    itself is unchanged by it. The control: before the refusal all three say returned."""
    rig = await _cooling(hass, freezer)
    plan, decided = rig.coord.data, _decided(rig.coord.data)
    thermostat = rig.eid("_primary_thermostat")
    assert rig.row()["command_status"] == "returned"
    assert hass.states.get(thermostat).attributes["command_status"] == "returned"
    assert (await _diagnostics_row(rig))["command_status"] == "returned"

    async def refuse(fan_mode: str) -> None:
        raise HomeAssistantError("invented refusal: no such speed today")

    monkeypatch.setattr(rig.heads[0], "async_set_fan_mode", refuse)
    with pytest.raises(HomeAssistantError, match="invented refusal"):
        await _ask_fan(rig, "low")
    await hass.async_block_till_done()
    assert rig.coord.data is plan
    row, tile, diagnosed = rig.row(), hass.states.get(thermostat).attributes, await _diagnostics_row(rig)
    for shown in (row, tile, diagnosed):
        assert shown["command_status"] == "rejected"
        assert "invented refusal" in shown["command_error"]
        assert shown["command_failed_at"] != "not yet recorded"
    assert row == diagnosed
    assert row["control_reasons"] == tile["control_reasons"]
    assert _decided(rig.coord.data) == decided
    await rig.close()
