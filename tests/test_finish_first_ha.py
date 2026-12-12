"""Finish-first through the real coordinator: what the plan and the thermostats show, the wait
clock across a restart, and a person's pick on the shared-mode select.

Two mock heads on one outdoor unit, no wait between mode switches. Primary (first in the room
order) cools from 76 °F; once it is back inside the Mode switch threshold, Secondary calls heat
at 66 °F (4 °F under its target, inside the default 6 °F distance cap). Every room and entity
here is invented.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from custom_components.mxz_coordinator.const import (
    CONF_FINISH_DISTANCE,
    CONF_FINISH_WAIT,
    CONF_IDLE_ACTION,
    CONF_MODE_HYSTERESIS,
    CONF_ZONES,
    DOMAIN,
    IDLE_ACTION_FAN_ONLY,
    MODE_COOL,
    MODE_HEAT,
    SENSOR_DROPOUT_HOLD,
    ZONE_CLIMATE,
    ZONE_NAME,
    ZONE_SENSOR,
)
from tests.clocks import jump_wall_clock, pass_time, time_approx
from tests.ha_test import MockConfigEntry, async_fire_time_changed
from tests.peek import armed
from tests.restart import stopped
from tests.room_state_store import forget_saved_readings
from tests.test_comfort_priority import _set_target, _setup
from tests.test_drive import (
    SENSOR_A,
    SENSOR_B,
    _eid,
    _recompute,
    _set_temp,
    _setup_mock_heads,
)
from tests.test_dwell_wakeup import _count_refresh_requests, _quiesce
from tests.test_startup_continuity import _switch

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
    assert _stored_mode(entry)["finish_wait_since"] == time_approx(stored["finish_wait_since"])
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
    until_iso = _plan(hass, entry).attributes["zones"][1]["waiting_until"]
    pass_time(coord, WAIT - 60)
    jump_wall_clock(monkeypatch, WAIT - 60)
    await _set_temp(hass, SENSOR_A, 73.1)
    await _recompute(hass, entry)
    assert _plan(hass, entry).state == MODE_COOL
    primary, secondary = _plan(hass, entry).attributes["zones"]
    assert primary["demand"] == MODE_COOL
    assert not any(key in secondary for key in WAIT_KEYS)  # room order keeps it out, not the run
    assert _stored_mode(entry)["finish_wait_since"] == time_approx(since)
    pass_time(coord, 30)
    jump_wall_clock(monkeypatch, 30)
    await _set_temp(hass, SENSOR_A, 72.9)
    await _recompute(hass, entry)
    assert _plan(hass, entry).state == MODE_COOL
    secondary = _plan(hass, entry).attributes["zones"][1]
    assert secondary["waiting_for"] == ["Primary"] and secondary["waiting_until"] == until_iso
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
    assert _stored_mode(entry)["finish_wait_since"] == time_approx(since)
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


def _without_a_reading_primary_has_no_run(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Primary has no usable reading, so it is not running (its engage reads satisfied, as for
    any sensor dropout) and nothing keeps Secondary's call out. Secondary has heat, and the
    record holds no wait."""
    head_b = entry.data[CONF_ZONES][1][ZONE_CLIMATE]
    primary, secondary = _plan(hass, entry).attributes["zones"]
    assert primary["temp"] is None and primary["engage"] == "satisfied"
    assert not any(key in secondary for key in WAIT_KEYS)
    assert entry.runtime_data.current_shared_mode == MODE_HEAT
    assert hass.states.get(head_b).state == MODE_HEAT
    assert not any(key.startswith("finish_wait") for key in _stored_mode(entry))


async def _primary_reports_again(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Half a minute later Primary reads 72 °F again, 2 °F short of its target and inside the
    threshold. It has no call, so the mode stays heat and Primary does not cool."""
    head_a = entry.data[CONF_ZONES][0][ZONE_CLIMATE]
    pass_time(entry.runtime_data, 30)
    await _set_temp(hass, SENSOR_A, 72)
    await _recompute(hass, entry)
    assert _plan(hass, entry).state == MODE_HEAT
    assert _plan(hass, entry).attributes["zones"][0]["demand"] == "neutral"
    assert hass.states.get(head_a).state != MODE_COOL


async def test_the_running_rooms_sensor_lost_mid_wait_lets_the_call_in(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A minute into the wait, Primary's room sensor goes unavailable. Its last good reading is
    held through a short dropout (#199), so its run goes on for that while; once the hold ends a
    room with no usable reading has no run, so Secondary gets heat then, well inside the cap."""
    entry = await _primary_runs_then_secondary_calls(hass)
    assert _plan(hass, entry).attributes["zones"][1]["waiting_for"] == ["Primary"]
    pass_time(entry.runtime_data, 60)
    hass.states.async_set(SENSOR_A, "unavailable")
    await hass.async_block_till_done()
    await _recompute(hass, entry)
    assert _plan(hass, entry).attributes["zones"][1]["waiting_for"] == ["Primary"]
    jump_wall_clock(monkeypatch, SENSOR_DROPOUT_HOLD)
    pass_time(entry.runtime_data, SENSOR_DROPOUT_HOLD)
    await _recompute(hass, entry)
    _without_a_reading_primary_has_no_run(hass, entry)
    await _primary_reports_again(hass, entry)


async def test_a_restart_with_the_running_rooms_sensor_late_keeps_the_wait_through_the_hold(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """5 minutes into the wait Home Assistant restarts. Primary's head reports cool, but its
    room sensor is unavailable at the start. The start holds Primary's last good reading (72
    °F, kept in the room state store) for 90 s, as a dropout's is (#199), so Primary's run and
    the stored wait go on through the hold. Once it ends a room with no usable reading has no
    run: Secondary gets heat and the wait is dropped."""
    entry = await _primary_runs_then_secondary_calls(hass)
    head_a = entry.data[CONF_ZONES][0][ZONE_CLIMATE]
    assert _stored_mode(entry)["finish_wait_for"] == ["primary"]
    assert hass.states.get(head_a).state == MODE_COOL
    jump_wall_clock(monkeypatch, 5 * 60)
    async with stopped(hass, entry):
        hass.states.async_set(SENSOR_A, "unavailable")
    jump_wall_clock(monkeypatch, SENSOR_DROPOUT_HOLD - 5)
    pass_time(entry.runtime_data, SENSOR_DROPOUT_HOLD - 5)
    await _recompute(hass, entry)
    primary, secondary = _plan(hass, entry).attributes["zones"]
    assert primary["temp"] == 72.0
    assert secondary["waiting_for"] == ["Primary"]
    assert entry.runtime_data.current_shared_mode == MODE_COOL
    assert _stored_mode(entry)["finish_wait_for"] == ["primary"]
    assert hass.states.get(head_a).state == MODE_COOL
    jump_wall_clock(monkeypatch, 5)
    pass_time(entry.runtime_data, 5)
    await _recompute(hass, entry)
    _without_a_reading_primary_has_no_run(hass, entry)
    await _primary_reports_again(hass, entry)


async def test_a_restart_with_the_running_rooms_sensor_late_and_no_kept_reading_does_not_keep_the_wait(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As above, but the store keeps no reading for Primary, as one written before readings
    were kept. The stored wait names Primary, yet only a late head is vouched for, never a
    missing reading: with no reading to hold, the start finds no run, gives Secondary heat and
    drops the wait."""
    entry = await _primary_runs_then_secondary_calls(hass)
    assert _stored_mode(entry)["finish_wait_for"] == ["primary"]
    assert hass.states.get(entry.data[CONF_ZONES][0][ZONE_CLIMATE]).state == MODE_COOL
    jump_wall_clock(monkeypatch, 5 * 60)
    async with stopped(hass, entry):
        await forget_saved_readings(hass, entry)
        hass.states.async_set(SENSOR_A, "unavailable")
    _without_a_reading_primary_has_no_run(hass, entry)
    await _primary_reports_again(hass, entry)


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


async def test_once_the_cap_has_run_out_while_room_order_keeps_the_mode_nothing_wakes(
    hass: HomeAssistant,
) -> None:
    """Secondary's call waits for Primary's run. Then Primary's own call comes back (73.5 °F,
    first in the room order) and stays past the cap: room order keeps cool, so the cap has
    nothing to let in and no wakeup is left armed for it. Five quiet minutes ask for no
    compute at all. When Primary's reading drops back inside the threshold, the cap that ran
    out lets Secondary in at once."""
    entry = await _primary_runs_then_secondary_calls(hass)
    coord = entry.runtime_data
    await _quiesce(hass, coord)
    assert armed(coord, "dwell")  # the cap's end, while the run keeps the call out
    await _set_temp(hass, SENSOR_A, 73.5)
    await _recompute(hass, entry)
    pass_time(coord, WAIT + 60)
    await _recompute(hass, entry)
    assert _plan(hass, entry).state == MODE_COOL
    assert not any(key in _plan(hass, entry).attributes["zones"][1] for key in WAIT_KEYS)
    assert not armed(coord, "dwell")
    now = dt_util.utcnow()
    with _count_refresh_requests(coord) as requests:
        for second in range(1, 301):
            pass_time(coord, 1)
            async_fire_time_changed(hass, now + timedelta(seconds=second))
            await hass.async_block_till_done()
    assert requests == []
    assert _plan(hass, entry).state == MODE_COOL
    await _set_temp(hass, SENSOR_A, 72.9)
    await _recompute(hass, entry)
    assert _plan(hass, entry).state == MODE_HEAT


SENSOR_C = "sensor.room_c_temp"
HEAD_C = "climate.room_c_head"


async def _three_rooms(hass: HomeAssistant) -> MockConfigEntry:
    """Primary, Secondary and Loft (the third, its head a bare state) at 70 °F, target 70."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    head_a, head_b = await _setup_mock_heads(hass)
    hass.states.async_set(HEAD_C, "off", {
        "hvac_modes": ["off", "heat", "cool", "fan_only"], "temperature": 70,
        "min_temp": 60, "max_temp": 88,
    })
    for sensor in (SENSOR_A, SENSOR_B, SENSOR_C):
        await _set_temp(hass, sensor, 70)
    zones = [
        {ZONE_NAME: "Primary", ZONE_CLIMATE: head_a, ZONE_SENSOR: SENSOR_A},
        {ZONE_NAME: "Secondary", ZONE_CLIMATE: head_b, ZONE_SENSOR: SENSOR_B},
        {ZONE_NAME: "Loft", ZONE_CLIMATE: HEAD_C, ZONE_SENSOR: SENSOR_C},
    ]
    entry = MockConfigEntry(domain=DOMAIN, title="MXZ Coordinator", version=2, data={
        CONF_IDLE_ACTION: IDLE_ACTION_FAN_ONLY, CONF_ZONES: zones, CONF_MODE_HYSTERESIS: 0,
    })
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    for suffix in ("_primary_enable", "_secondary_enable", "_zone_3_enable", "_coordinator_enable"):
        await _switch(hass, _eid(hass, entry, suffix), True)
    for suffix in ("_primary_target", "_secondary_target", "_zone_3_target"):
        await _set_target(hass, _eid(hass, entry, suffix), 70)
    await _recompute(hass, entry)
    return entry


@pytest.mark.parametrize("wait", ["after the restart", "before the restart"])
async def test_a_late_head_whose_room_never_ran_is_not_waited_for(
    hass: HomeAssistant, wait: str
) -> None:
    """Loft reads 70.5 against 70: no call and no run. Primary runs cool. Home Assistant
    restarts and Loft's head stays unavailable. Secondary calls heat at 66 and waits for
    Primary's run, whether its wait began before the restart (the record keeps it, and the
    rooms it waits for) or after. Loft never ran, so nothing vouches for it: Secondary waits
    for Primary alone, and gets heat the moment Primary reaches its target."""
    entry = await _three_rooms(hass)
    await _set_temp(hass, SENSOR_C, 70.5)
    await _set_temp(hass, SENSOR_A, 76)
    await _recompute(hass, entry)
    head_b = entry.data[CONF_ZONES][1][ZONE_CLIMATE]
    assert _plan(hass, entry).attributes["zones"][2]["engage"] == "satisfied"

    async def secondary_calls() -> None:
        await _set_temp(hass, SENSOR_A, 72.5)
        await _set_temp(hass, SENSOR_B, 66)
        await _recompute(hass, entry)
        assert _plan(hass, entry).attributes["zones"][1]["waiting_for"] == ["Primary"]

    if wait == "before the restart":
        await secondary_calls()
        assert _stored_mode(entry)["finish_wait_for"] == ["primary"]
    async with stopped(hass, entry):
        hass.states.async_set(HEAD_C, "unavailable")
    coord = entry.runtime_data
    await _recompute(hass, entry)
    assert _plan(hass, entry).state == MODE_COOL
    if wait == "after the restart":
        assert "finish_wait_since" not in _stored_mode(entry)
        await secondary_calls()
    pass_time(coord, 120)
    await _recompute(hass, entry)
    plan = _plan(hass, entry)
    assert plan.state == MODE_COOL
    assert plan.attributes["zones"][1]["waiting_for"] == ["Primary"]
    assert _stored_mode(entry)["finish_wait_for"] == ["primary"]
    await _set_temp(hass, SENSOR_A, 70)
    await _recompute(hass, entry)
    plan = _plan(hass, entry)
    assert plan.state == MODE_HEAT
    assert (plan.attributes["zones"][2]["demand"], plan.attributes["zones"][2]["engage"]) == (
        "neutral", "satisfied",
    )
    assert hass.states.get(head_b).state == MODE_HEAT
