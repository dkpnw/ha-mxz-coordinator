"""Finish-first through the real coordinator: what the plan and the thermostats show, the wait
clock across a restart, and a person's pick on the shared-mode select.

Two mock heads on one outdoor unit, no wait between mode switches. Primary (first in the room
order) cools from 76 °F; once it is back inside the Mode switch threshold, Secondary calls heat
at 66 °F (4 °F under its target, inside the default 6 °F distance cap). Every room and entity
here is invented.
"""

from __future__ import annotations

from typing import Any

import pytest
from homeassistant.core import HomeAssistant

from custom_components.mxz_coordinator.const import (
    CONF_FINISH_DISTANCE,
    CONF_FINISH_WAIT,
    CONF_ZONES,
    MODE_COOL,
    MODE_HEAT,
    ZONE_CLIMATE,
)
from tests.clocks import jump_wall_clock, pass_time
from tests.ha_test import MockConfigEntry
from tests.restart import stopped
from tests.test_comfort_priority import _setup
from tests.test_drive import SENSOR_A, SENSOR_B, _eid, _recompute, _set_temp

WAIT = 30 * 60  # the default wait cap, seconds
WAIT_KEYS = ("waiting_for", "waiting_until")


async def _primary_runs_then_secondary_calls(hass: HomeAssistant, **options: Any) -> MockConfigEntry:
    entry, head_a, _head_b = await _setup(hass, comfort=(None, None), **options)
    await _set_temp(hass, SENSOR_A, 76)
    await _recompute(hass, entry)
    assert hass.states.get(head_a).state == MODE_COOL
    await _set_temp(hass, SENSOR_A, 72)
    await _set_temp(hass, SENSOR_B, 66)
    await _recompute(hass, entry)
    return entry


def _plan(hass: HomeAssistant, entry: MockConfigEntry) -> Any:
    return hass.states.get(_eid(hass, entry, "_plan"))


def _tile(hass: HomeAssistant, entry: MockConfigEntry, slug: str) -> dict[str, Any]:
    return dict(hass.states.get(_eid(hass, entry, f"_{slug}_thermostat")).attributes)


def _stored_mode(entry: MockConfigEntry) -> dict[str, Any]:
    return dict(entry.runtime_data._mode_data or {})


async def test_the_plan_and_the_waiting_rooms_thermostat_say_it_waits_for_the_run(
    hass: HomeAssistant,
) -> None:
    entry = await _primary_runs_then_secondary_calls(hass)
    plan = _plan(hass, entry)
    assert plan.state == MODE_COOL
    primary, secondary = plan.attributes["zones"]
    assert (primary["demand"], primary["engage"]) == ("neutral", MODE_COOL)
    assert (secondary["demand"], secondary["engage"]) == (MODE_HEAT, MODE_HEAT)
    assert secondary["waiting_for"] == ["Primary"]
    assert isinstance(secondary["waiting_until"], str)
    assert not any(key in primary for key in WAIT_KEYS)
    tile = _tile(hass, entry, "secondary")
    assert tile["waiting_for"] == ["Primary"] and tile["waiting_until"] == secondary["waiting_until"]
    assert not any(key in _tile(hass, entry, "primary") for key in WAIT_KEYS)
    # The run ends at the target: Secondary gets heat and nothing waits any more.
    await _set_temp(hass, SENSOR_A, 70)
    await _recompute(hass, entry)
    plan = _plan(hass, entry)
    assert plan.state == MODE_HEAT
    assert not any(key in row for row in plan.attributes["zones"] for key in WAIT_KEYS)
    assert not any(key in _tile(hass, entry, "secondary") for key in WAIT_KEYS)


async def test_the_wait_cap_lets_the_call_in(hass: HomeAssistant) -> None:
    entry = await _primary_runs_then_secondary_calls(hass)
    coord = entry.runtime_data
    pass_time(coord, WAIT - 60)
    await _recompute(hass, entry)
    assert _plan(hass, entry).state == MODE_COOL
    pass_time(coord, 60)
    await _recompute(hass, entry)
    assert _plan(hass, entry).state == MODE_HEAT
    assert coord.current_shared_mode == MODE_HEAT


async def test_the_configured_wait_is_the_cap(hass: HomeAssistant) -> None:
    entry = await _primary_runs_then_secondary_calls(hass, **{CONF_FINISH_WAIT: 5})
    coord = entry.runtime_data
    assert coord.finish_wait == 300.0
    pass_time(coord, 240)
    await _recompute(hass, entry)
    assert _plan(hass, entry).state == MODE_COOL
    pass_time(coord, 60)
    await _recompute(hass, entry)
    assert _plan(hass, entry).state == MODE_HEAT


async def test_a_wait_of_zero_lets_the_call_in_at_once(hass: HomeAssistant) -> None:
    entry = await _primary_runs_then_secondary_calls(hass, **{CONF_FINISH_WAIT: 0})
    plan = _plan(hass, entry)
    assert plan.state == MODE_HEAT
    assert not any(key in row for row in plan.attributes["zones"] for key in WAIT_KEYS)


@pytest.mark.parametrize(("distance", "state"), [(4.0, MODE_HEAT), (4.5, MODE_COOL)])
async def test_the_configured_distance_lets_a_room_that_far_off_in(
    hass: HomeAssistant, distance: float, state: str
) -> None:
    """Secondary calls heat 4 °F under its target: a distance of 4 lets it in, 4.5 doesn't."""
    entry = await _primary_runs_then_secondary_calls(hass, **{CONF_FINISH_DISTANCE: distance})
    assert entry.runtime_data.finish_distance == distance
    assert _plan(hass, entry).state == state


async def test_a_restart_keeps_the_wait_clock(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """25 minutes into the wait, Home Assistant restarts. The wait is in the mode record, so the
    new coordinator counts from when it began: 5 more minutes let the call in. Had the restart
    reset the clock, the call would still wait then."""
    entry = await _primary_runs_then_secondary_calls(hass)
    stored = _stored_mode(entry)
    assert stored["finish_wait_mode"] == MODE_COOL
    assert isinstance(stored["finish_wait_since"], float)
    jump_wall_clock(monkeypatch, 25 * 60)
    async with stopped(hass, entry):
        pass
    coord = entry.runtime_data
    await _recompute(hass, entry)
    assert _plan(hass, entry).state == MODE_COOL
    assert _plan(hass, entry).attributes["zones"][1]["waiting_for"] == ["Primary"]
    assert _stored_mode(entry)["finish_wait_since"] == stored["finish_wait_since"]
    pass_time(coord, 5 * 60)
    await _recompute(hass, entry)
    assert _plan(hass, entry).state == MODE_HEAT
    # The wait ended with the change: the record no longer holds it.
    assert not any(key in _stored_mode(entry) for key in ("finish_wait_since", "finish_wait_mode"))


async def test_the_running_rooms_own_call_coming_back_does_not_restart_the_wait(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """29 minutes into the wait, Primary reads 73.1 °F: its own cool call is back, and as first
    in the room order it keeps cool by room order for that compute. A minute later it is back at
    72.9 and the run keeps the call out again. The wait is still the one that began 30 minutes
    ago, so the cap lets Secondary in now. Had the room-order compute ended the wait, Secondary
    would wait another 30 minutes, and again after every such reading."""
    entry = await _primary_runs_then_secondary_calls(hass)
    coord = entry.runtime_data
    since = _stored_mode(entry)["finish_wait_since"]
    until = _plan(hass, entry).attributes["zones"][1]["waiting_until"]
    pass_time(coord, WAIT - 60)
    jump_wall_clock(monkeypatch, WAIT - 60)
    await _set_temp(hass, SENSOR_A, 73.1)
    await _recompute(hass, entry)
    assert _plan(hass, entry).state == MODE_COOL
    primary, secondary = _plan(hass, entry).attributes["zones"]
    assert primary["demand"] == MODE_COOL
    assert not any(key in secondary for key in WAIT_KEYS)  # room order keeps it out, not the run
    assert _stored_mode(entry)["finish_wait_since"] == since
    pass_time(coord, 30)
    jump_wall_clock(monkeypatch, 30)
    await _set_temp(hass, SENSOR_A, 72.9)
    await _recompute(hass, entry)
    assert _plan(hass, entry).state == MODE_COOL
    secondary = _plan(hass, entry).attributes["zones"][1]
    assert secondary["waiting_for"] == ["Primary"] and secondary["waiting_until"] == until
    pass_time(coord, 30)
    jump_wall_clock(monkeypatch, 30)
    await _recompute(hass, entry)
    assert _plan(hass, entry).state == MODE_HEAT


async def test_the_wait_ends_when_the_waiting_call_goes_away(hass: HomeAssistant) -> None:
    """Secondary's call goes away (68 °F, inside the threshold) while Primary still runs: the
    wait is over and the record drops it. When Secondary calls again, its wait starts afresh."""
    entry = await _primary_runs_then_secondary_calls(hass)
    coord = entry.runtime_data
    pass_time(coord, 20 * 60)
    await _set_temp(hass, SENSOR_B, 68)
    await _recompute(hass, entry)
    assert _plan(hass, entry).state == MODE_COOL
    assert not any(key in _stored_mode(entry) for key in ("finish_wait_since", "finish_wait_mode"))
    await _set_temp(hass, SENSOR_B, 66)
    await _recompute(hass, entry)
    pass_time(coord, 20 * 60)
    await _recompute(hass, entry)
    assert _plan(hass, entry).state == MODE_COOL
    assert _plan(hass, entry).attributes["zones"][1]["waiting_for"] == ["Primary"]


@pytest.mark.parametrize("late", ["unavailable", "removed"])
async def test_a_restart_with_the_running_head_late_keeps_the_mode_and_the_wait(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch, late: str
) -> None:
    """5 minutes into the wait Home Assistant restarts, and Primary's head has not reported
    (unavailable, or not there at all). The record held the wait, so a cool run was under way:
    the start keeps cool for it, sends Secondary's head no heat, and keeps the wait's start.
    The cap still bounds it on the clock the record kept: 25 more minutes let Secondary in,
    with Primary's head still late."""
    entry = await _primary_runs_then_secondary_calls(hass)
    head_a, head_b = (zone[ZONE_CLIMATE] for zone in entry.data[CONF_ZONES])
    since = _stored_mode(entry)["finish_wait_since"]
    shown_b = hass.states.get(head_b).state
    assert shown_b != MODE_HEAT
    jump_wall_clock(monkeypatch, 5 * 60)
    saved = hass.states.get(head_a)
    async with stopped(hass, entry):
        if late == "removed":
            hass.states.async_remove(head_a)
        else:
            hass.states.async_set(head_a, "unavailable", saved.attributes)
    coord = entry.runtime_data
    assert coord.current_shared_mode == MODE_COOL
    assert hass.states.get(head_b).state == shown_b
    assert _stored_mode(entry)["finish_wait_since"] == since
    await _set_temp(hass, SENSOR_B, 65.9)  # a room sensor reports, as one soon does
    await hass.async_block_till_done()
    assert coord.current_shared_mode == MODE_COOL
    assert _plan(hass, entry).attributes["zones"][1]["waiting_for"] == ["Primary"]
    assert hass.states.get(head_b).state == shown_b
    pass_time(coord, 25 * 60 - 60)
    await _recompute(hass, entry)
    assert _plan(hass, entry).state == MODE_COOL
    pass_time(coord, 60)
    await _recompute(hass, entry)
    assert _plan(hass, entry).state == MODE_HEAT
    assert hass.states.get(head_b).state == MODE_HEAT


async def test_a_late_head_that_reports_its_run_over_lets_the_call_in(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The restart finds Primary's head late and keeps cool for the stored wait. Then the head
    reports off: Primary's run is over, nothing keeps the call out any more, and Secondary gets
    heat at once, well inside the cap."""
    entry = await _primary_runs_then_secondary_calls(hass)
    head_a, head_b = (zone[ZONE_CLIMATE] for zone in entry.data[CONF_ZONES])
    jump_wall_clock(monkeypatch, 5 * 60)
    saved = hass.states.get(head_a)
    async with stopped(hass, entry):
        hass.states.async_set(head_a, "unavailable", saved.attributes)
    coord = entry.runtime_data
    assert coord.current_shared_mode == MODE_COOL
    hass.states.async_set(head_a, "off", saved.attributes)
    await hass.async_block_till_done()
    await _recompute(hass, entry)
    assert _plan(hass, entry).state == MODE_HEAT
    assert hass.states.get(head_b).state == MODE_HEAT


async def test_a_pick_on_the_shared_mode_select_takes_the_mode_at_once(hass: HomeAssistant) -> None:
    entry = await _primary_runs_then_secondary_calls(hass)
    assert _plan(hass, entry).state == MODE_COOL
    await hass.services.async_call(
        "select", "select_option",
        {"entity_id": _eid(hass, entry, "_shared_mode"), "option": MODE_HEAT}, blocking=True,
    )
    await hass.async_block_till_done()
    await _recompute(hass, entry)
    assert entry.runtime_data.current_shared_mode == MODE_HEAT
    assert _plan(hass, entry).state == MODE_HEAT
