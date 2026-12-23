"""Leave the head on at target, live on the real integration (Discussion #166, Ask 1, PR 4).

A room with the option, on a single-setpoint ESPHome head that reports ``hvac_action``, keeps
its head in the shared heat or cool at the room's target once its own run ends there; the
head's own thermostat idles it. Every exit is the park MXZ makes without the option, and the
room is left on again only after its next run ends. A room without the option, and any head
that may not be left on, behaves exactly as before.

Design section 9 items 21-34 (``tests/left_on.py`` holds the house; the restart tests are in
``tests/test_startup_continuity.py``, the tile in ``tests/test_climate.py``, the row in
``tests/test_plan_attributes.py`` and the room page in ``tests/test_config_flow.py``). Every
room, head, sensor and value is invented; nothing here is a hardware result.
"""

from __future__ import annotations

from typing import Any

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from custom_components.mxz_coordinator.const import (
    ADOPT_DELAY,
    CONF_ACCEPT_HEAD_CHANGES,
    CONF_IDLE_ACTION,
    CONF_INHIBIT_ACTION,
    CONF_INHIBIT_ACTIVE_STATE,
    CONF_INHIBIT_ENTITY,
    CONF_MODE_HYSTERESIS,
    CONF_RESTING_MODE_BIAS,
    DEFAULT_COIL_DRY_MINUTES,
    DOMAIN,
    EVIDENCE_HA_WRITE,
    HEAD_TYPE_CLOUD,
    HEAD_TYPE_GENERIC,
    IDLE_ACTION_FAN_ONLY,
    INHIBIT_ACTION_ECO,
    INHIBIT_ACTION_FAN_ONLY,
    INHIBIT_ACTION_OFF,
    LEAVE_ALONE_OVERRUN_SECONDS,
    OFF_WHILE_ENABLED_DELAY,
    SENSOR_DROPOUT_HOLD,
    STARTUP_RECOVER_DELAY,
    ZONE_ALLOW_DRY,
    ZONE_DRIFT_COOLER_BY,
    ZONE_DRIFT_WARMER_BY,
    ZONE_DUAL_SETPOINT,
    ZONE_EVIDENCE_BASIS,
    ZONE_HANDS_OFF,
    ZONE_HEAD_TYPE,
    ZONE_MAX_AGE,
    ZONE_OPENING_ENTITY,
    ZONE_OPENING_OPEN_DELAY,
    ZONE_OPENING_PAUSE,
    ZONE_SENSOR,
)
from custom_components.mxz_coordinator.timing import (
    COAST_FOLLOWUP_DELAY,
)
from custom_components.mxz_coordinator.timing import (
    REQUEST_COOLDOWN as REFRESH_COOLDOWN,
)
from tests.clocks import time_approx
from tests.cloud_heads import COMFORT, ESPHOME, SENSORS, past_startup, set_room
from tests.flow_pages import open_options_page, prefilled, submit
from tests.left_on import COLD, HOT, LEAVE, TARGET, House, LeftOnHead, house
from tests.one_home import room_list
from tests.restart import restart
from tests.test_drive import MockHead, _set_target
from tests.test_parked_setpoint import pass_time

HOLD = "binary_sensor.invented_hold"
WINDOW = "binary_sensor.invented_window"
INVENTED = "invented_house"
COIL_DRY = DEFAULT_COIL_DRY_MINUTES * 60
# Settled: a head's report of its action counts only after this (ACTION_VOTE_SETTLE).
SETTLE = 16
# The other room keeps the house's mode (a hold between flips, so a stamp shows).
HOLD_OPTIONS = {CONF_MODE_HYSTERESIS: 600}


def _fan(writes: list[tuple[str, dict[str, Any]]]) -> list[str]:
    return [data["fan_mode"] for service, data in writes if service == "set_fan_mode"]


def _modes(writes: list[tuple[str, dict[str, Any]]]) -> list[str]:
    """Every mode a head was sent, by either call."""
    return [data["hvac_mode"] for _service, data in writes if "hvac_mode" in data]


def _status(home: House, index: int = 0) -> tuple[Any, Any, Any]:
    row = home.row(index)
    return row["left_alone"], row["leave_alone_status"], row["leave_alone_reason"]


async def _later(home: House, seconds: float) -> None:
    """Time passes timer by timer, each at its own due time, as in a house (``pass_time``).
    ``House.later`` runs every timer due at the end of one jump, in the order of the event
    loop's heap, and that order differs between Home Assistant versions. A wait that crosses
    an adopt hold's end, an opening's delay and the refresh cooldown's end depends on it."""
    await pass_time(home.hass, home.freezer, seconds)


def _reasons(home: House, index: int = 0) -> str:
    return " ".join(reason["reason"] for reason in home.row(index)["control_reasons"])


async def _parked_until_next_run(home: House, mode: str = "heat") -> None:
    """Rule 5: once parked, the room is left on again only after its next run ends."""
    for _ in range(2):
        await home.recompute()
    assert home.shows()[0] != mode
    assert home.row()["left_alone"] is None
    await home.left_on(mode)
    assert home.shows()[0] == mode
    assert home.row()["left_alone"] == mode


# -- items 21, 22: entry ---------------------------------------------------------------------

@pytest.mark.parametrize("mode", ["heat", "cool"])
async def test_a_run_that_ends_at_target_leaves_the_head_on_in_the_mode(
    hass: HomeAssistant, freezer: Any, mode: str,
) -> None:
    home = await house(hass, freezer)
    await home.room(0, COLD if mode == "heat" else HOT)
    assert home.shows()[0] == mode
    home.forget()
    await home.room(0, TARGET)
    # The head stays in the mode at the target; its fan goes back to auto, once. No off, no
    # fan_only coil-dry step.
    assert home.shows() == (mode, TARGET, "auto")
    assert home.sent() == [("set_fan_mode", {"fan_mode": "auto"})]
    row = home.row()
    assert (row["engage"], row["demand"]) == ("satisfied", "neutral")
    assert row["leave_alone"] is True
    assert _status(home) == (mode, "left_alone", None)
    # Satisfied: nothing more, however often MXZ computes or time passes.
    for _ in range(3):
        await home.recompute()
    await home.later(COIL_DRY + 60)
    assert home.sent() == [("set_fan_mode", {"fan_mode": "auto"})]
    assert home.shows()[0] == mode


async def test_a_room_without_the_option_parks_as_before(hass: HomeAssistant, freezer: Any) -> None:
    home = await house(hass, freezer, rooms=({}, {}))
    await home.left_on("heat")
    assert home.shows()[0] == "off"
    assert _modes(home.sent())[-1] == "off"
    assert "leave_alone" not in home.row()


async def test_a_room_that_calls_again_runs_from_the_head_it_left_on(
    hass: HomeAssistant, freezer: Any,
) -> None:
    home = await house(hass, freezer)
    await home.left_on("heat")
    home.forget()
    await home.room(0, COLD)
    assert home.row()["engage"] == "heat"
    assert _status(home) == (None, "parked", "calling")
    # Still heat at the target: no mode or setpoint call, only the fan boost's rung.
    assert _modes(home.sent()) == []
    assert _fan(home.sent()) and "auto" not in _fan(home.sent())
    await home.room(0, TARGET)
    assert _status(home) == ("heat", "left_alone", None)


# -- item 23: target changes and a wall press -------------------------------------------------

async def test_a_target_change_sends_one_setpoint_in_the_mode(hass: HomeAssistant, freezer: Any) -> None:
    home = await house(hass, freezer)
    await home.left_on("heat")
    await home.room(0, 20.8)  # inside the drift
    home.forget()
    await home.target(0, 20.5)
    assert home.sent() == [("set_temperature", {"hvac_mode": "heat", "temperature": 20.5})]
    assert _status(home) == ("heat", "left_alone", None)
    await home.recompute()
    assert len(home.sent()) == 1


async def test_a_wall_press_while_left_on_is_adopted_as_the_target(hass: HomeAssistant, freezer: Any) -> None:
    home = await house(hass, freezer)
    await home.left_on("heat")
    await home.room(0, 21.2)
    home.forget()
    home.heads[0].person(setpoint=21.5)
    await hass.async_block_till_done()
    await home.later(ADOPT_DELAY + 1)
    await home.recompute()
    row = home.row()
    assert (row["target"], row["target_source"]) == (21.5, "head")
    # Inside the drift: no run of MXZ's; the head's own thermostat has it.
    assert row["engage"] == "satisfied"
    assert _status(home) == ("heat", "left_alone", None)
    assert [w for w in home.sent() if w[0] != "set_fan_mode"] == []
    assert home.shows()[:2] == ("heat", 21.5)


# -- item 24: a wall OFF ------------------------------------------------------------------------

async def test_a_wall_off_while_left_on_disables_the_room(hass: HomeAssistant, freezer: Any) -> None:
    home = await house(hass, freezer)
    await home.left_on("heat")
    home.forget()
    home.heads[0].person(mode="off")
    await hass.async_block_till_done()
    await home.later(ADOPT_DELAY + 1)
    await home.recompute()
    assert hass.states.get(home.eid("_primary_enable")).state == "off"
    assert home.shows()[0] == "off"
    assert "heat" not in _modes(home.sent())


async def test_with_accept_changes_off_a_wall_off_is_healed_back_on(hass: HomeAssistant, freezer: Any) -> None:
    home = await house(hass, freezer, options={CONF_ACCEPT_HEAD_CHANGES: False})
    await home.left_on("heat")
    home.forget()
    home.heads[0].person(mode="off")
    await hass.async_block_till_done()
    await home.later(OFF_WHILE_ENABLED_DELAY - 5)
    assert home.shows()[0] == "off"
    await home.later(10)
    assert home.shows()[:2] == ("heat", TARGET)
    assert _modes(home.sent()) == ["heat"]
    assert hass.states.get(home.eid("_primary_enable")).state == "on"
    assert _status(home) == ("heat", "left_alone", None)


# -- item 25: flips park the head in the apply that records the mode -------------------------

async def test_a_demand_flip_parks_a_head_left_on_in_heat_and_starts_the_hold(
    hass: HomeAssistant, freezer: Any,
) -> None:
    home = await house(hass, freezer, options=HOLD_OPTIONS)
    await home.left_on("heat")
    await home.later(601)
    home.forget()
    await home.room(1, HOT)
    assert home.coord.data.state == "cool"
    # Parked in the same apply: heat leaves no wet coil, so off at once.
    assert home.shows()[0] == "off"
    assert _modes(home.sent()) == ["off"]
    assert home.coord.mode_hold_remaining() > 590
    assert _status(home) == (None, "parked", "other_mode")
    await home.room(1, TARGET)
    await _parked_until_next_run(home, "cool")


async def test_the_mode_hold_counts_fractional_seconds(hass: HomeAssistant, freezer: Any) -> None:
    home = await house(hass, freezer, options=HOLD_OPTIONS)
    await home.left_on("heat")
    await home.later(601)
    await home.room(1, HOT)
    await home.later(0.1)
    assert home.coord.mode_hold_remaining() == time_approx(599.9)


async def test_a_flip_out_of_cool_runs_the_full_coil_dry_then_off(hass: HomeAssistant, freezer: Any) -> None:
    home = await house(hass, freezer, options=HOLD_OPTIONS)
    await home.left_on("cool")
    # Left on in cool for longer than the coil-dry time: the run is owed from the park.
    await home.later(COIL_DRY + 601)
    home.forget()
    await home.room(1, COLD)
    assert home.coord.data.state == "heat"
    assert home.shows()[0] == "fan_only"
    await home.later(COIL_DRY - 30)
    assert home.shows()[0] == "fan_only"
    await home.later(60)
    assert home.shows()[0] == "off"
    assert _modes(home.sent()) == ["fan_only", "off"]


async def test_a_flip_to_resting_mode_parks_the_head_and_starts_the_hold(
    hass: HomeAssistant, freezer: Any,
) -> None:
    home = await house(hass, freezer, options={**HOLD_OPTIONS, CONF_RESTING_MODE_BIAS: "cool"})
    await home.left_on("heat")
    # The hold keeps heat until it ends; then Resting mode takes the house to cool.
    assert home.coord.data.state == "heat"
    home.forget()
    await home.later(601)
    await home.recompute()
    assert home.coord.data.state == "cool"
    assert home.shows()[0] == "off"
    assert _modes(home.sent()) == ["off"]
    assert home.coord.mode_hold_remaining() > 590


async def _votes_flip(home: House) -> None:
    """The other room is hands-off and disabled; a person turns its head to cool."""
    await home.switch("_secondary_enable", False)
    await home.recompute()
    await home.later(601)
    home.forget()
    home.heads[1].person(mode="cool")
    await home.hass.async_block_till_done()
    await home.recompute()


async def test_a_votes_only_flip_that_parks_a_head_left_on_starts_the_hold(
    hass: HomeAssistant, freezer: Any,
) -> None:
    home = await house(hass, freezer, rooms=(LEAVE, {ZONE_HANDS_OFF: True}), options=HOLD_OPTIONS)
    await home.left_on("heat")
    await _votes_flip(home)
    assert home.coord.data.state == "cool"
    assert home.coord.data.mode_by_hands_off is True
    assert home.shows()[0] == "off"
    assert _modes(home.sent()) == ["off"]
    assert home.coord.mode_hold_remaining() > 590


async def test_a_votes_only_flip_with_no_head_left_on_starts_no_hold(hass: HomeAssistant, freezer: Any) -> None:
    """The negative of the one above: the same flip over a parked room is not stamped."""
    home = await house(hass, freezer, rooms=({}, {ZONE_HANDS_OFF: True}), options=HOLD_OPTIONS)
    await home.left_on("heat")
    await _votes_flip(home)
    assert home.coord.data.state == "cool"
    assert home.coord.mode_hold_remaining() == time_approx(0.0)


# -- item 26: a reload ----------------------------------------------------------------------------

async def test_a_reload_finds_the_head_left_on_and_sends_it_nothing(hass: HomeAssistant, freezer: Any) -> None:
    home = await house(hass, freezer)
    await home.left_on("heat")
    await home.room(0, 20.8)  # inside the drift, below the target
    home.forget()
    await home.reload()
    await home.recompute()
    assert home.sent() == []
    assert home.row()["engage"] == "satisfied"
    assert _status(home) == ("heat", "left_alone", None)


async def test_saving_the_option_off_reloads_and_parks_the_head(hass: HomeAssistant, freezer: Any) -> None:
    home = await house(hass, freezer)
    await home.left_on("cool")
    result = await open_options_page(hass, home.entry, "room_1")
    assert prefilled(result)["leave_alone"] is True
    await submit(hass.config_entries.options, result, {**prefilled(result), "leave_alone": False})
    await hass.async_block_till_done()
    assert "leave_alone" not in room_list(home.entry)[0]
    home.forget()
    await home.recompute()
    await home.recompute()
    assert "leave_alone" not in home.row()
    # The start reads the head in cool as cooling until now: the full coil-dry run, then off.
    assert home.shows()[0] == "fan_only"
    await home.later(COIL_DRY + 30)
    assert home.shows()[0] == "off"


# -- item 27: a manual fan pick ----------------------------------------------------------------

async def test_a_fan_pick_while_left_on_is_kept_through_a_run_a_park_and_a_reload(
    hass: HomeAssistant, freezer: Any,
) -> None:
    home = await house(hass, freezer)
    await home.left_on("heat")
    # The pick is made at a head left on (without the option it would be parked off).
    assert home.shows()[0] == "heat"
    assert _status(home) == ("heat", "left_alone", None)
    home.forget()
    # Not the run's last rung: a report of the speed MXZ wrote one write ago reads as its own
    # echo (FanLatch.own), for any head, as it does without the option.
    home.heads[0].person(fan="low")
    await hass.async_block_till_done()
    await home.recompute()
    assert home.row()["fan_hold"] is True
    await home.left_on("heat")  # the next run, and its end
    await home.room(1, HOT)  # a flip parks it
    assert home.shows()[0] == "off"
    await home.room(1, TARGET)
    await home.reload()
    assert _fan(home.sent()) == []
    assert home.shows()[2] == "low"


async def test_a_fan_only_press_while_left_on_is_kept_until_the_room_next_needs_conditioning(
    hass: HomeAssistant, freezer: Any,
) -> None:
    # Owner decision (Nov 30): a person's fan_only at a head left on is a manual pick. MXZ
    # neither puts the head back in the shared mode nor parks it, until the room next calls.
    home = await house(hass, freezer)
    await home.left_on("heat")
    assert _status(home) == ("heat", "left_alone", None)
    home.forget()
    home.heads[0].person(mode="fan_only")
    await hass.async_block_till_done()
    # Past every wait a report can start: the adopt hold, the off heal, the request cooldown.
    await home.later(max(ADOPT_DELAY, OFF_WHILE_ENABLED_DELAY, REFRESH_COOLDOWN) + 1)
    for _ in range(3):
        await home.recompute()
    # A later report from the head (a fan press) is still the plan's fan_only, not drift.
    home.heads[0].person(fan="low")
    await hass.async_block_till_done()
    await home.later(max(ADOPT_DELAY, OFF_WHILE_ENABLED_DELAY, REFRESH_COOLDOWN) + 1)
    await home.recompute()
    assert home.shows()[0] == "fan_only"
    assert _modes(home.sent()) == []
    row = home.row()
    assert (row["left_alone"], row["kept_fan_only"], row["leave_alone_status"]) == (None, True, "parked")
    assert hass.states.get(home.eid("_primary_enable")).state == "on"
    # The room needs heat: MXZ runs the head, and the run's end leaves it on again.
    await home.left_on("heat")
    assert home.shows()[0] == "heat"
    assert _status(home) == ("heat", "left_alone", None)
    assert home.row()["kept_fan_only"] is False


async def test_a_reload_does_not_keep_a_fan_only_pick_and_parks_it_after_the_coil_dry_time(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """What a start does with a kept fan_only (review 2, finding 2). The pick is in memory
    only, so a start cannot tell it from MXZ's own coil-dry fan_only: it reads the head as
    mid-dwell, runs the full coil-dry time from the start, then parks it off. The room stays
    on, and its next run's end leaves the head on again."""
    home = await house(hass, freezer)
    await home.left_on("heat")
    home.heads[0].person(mode="fan_only")
    await hass.async_block_till_done()
    await home.later(max(ADOPT_DELAY, OFF_WHILE_ENABLED_DELAY, REFRESH_COOLDOWN) + 1)
    await home.recompute()
    assert home.row()["kept_fan_only"] is True
    home.forget()
    await home.reload()
    row = home.row()
    assert (row["left_alone"], row["kept_fan_only"], row["leave_alone_status"]) == (None, False, "parked")
    assert home.shows()[0] == "fan_only"
    await home.later(COIL_DRY - 60)
    assert home.shows()[0] == "fan_only"
    assert _modes(home.sent()) == []
    await home.later(120)
    assert home.shows()[0] == "off"
    assert _modes(home.sent()) == ["off"]
    assert hass.states.get(home.eid("_primary_enable")).state == "on"
    await _parked_until_next_run(home)


async def test_an_off_pressed_while_a_fan_only_is_kept_disables_the_room(
    hass: HomeAssistant, freezer: Any,
) -> None:
    # The plan wants the kept fan_only, not the park (planner.planned_act), so an off at the
    # head is a person's off and disables the room, as it does for a head left on.
    home = await house(hass, freezer)
    await home.left_on("heat")
    home.heads[0].person(mode="fan_only")
    await hass.async_block_till_done()
    await home.later(max(ADOPT_DELAY, OFF_WHILE_ENABLED_DELAY, REFRESH_COOLDOWN) + 1)
    await home.recompute()
    assert home.row()["kept_fan_only"] is True
    assert hass.states.get(home.eid("_primary_enable")).state == "on"
    home.forget()
    home.heads[0].person(mode="off")
    await hass.async_block_till_done()
    await home.later(ADOPT_DELAY + 1)
    await home.recompute()
    assert hass.states.get(home.eid("_primary_enable")).state == "off"
    assert home.shows()[0] == "off"
    assert _modes(home.sent()) == []


# -- item 28: each interaction parks it, and it stays parked until its next run ---------------

async def test_a_door_window_pause_parks_it_off(hass: HomeAssistant, freezer: Any) -> None:
    hass.states.async_set(WINDOW, "off")
    room = {**LEAVE, ZONE_OPENING_ENTITY: WINDOW, ZONE_OPENING_PAUSE: True, ZONE_OPENING_OPEN_DELAY: 60}
    home = await house(hass, freezer, rooms=(room, {}))
    await home.left_on("cool")
    home.forget()
    hass.states.async_set(WINDOW, "on")
    await hass.async_block_till_done()
    await home.later(61)
    await home.recompute()
    assert home.shows()[0] == "off"
    assert _modes(home.sent()) == ["off"]  # no coil-dry run, as for any paused room
    hass.states.async_set(WINDOW, "off")
    await hass.async_block_till_done()
    await home.later(120)
    await _parked_until_next_run(home, "cool")


async def test_eco_parks_it_off(hass: HomeAssistant, freezer: Any) -> None:
    home = await house(hass, freezer)
    await home.left_on("heat")
    home.forget()
    await home.switch("_eco_idle", True)
    await home.recompute()
    assert home.shows()[0] == "off"
    assert _status(home)[0] is None
    await home.switch("_eco_idle", False)
    await _parked_until_next_run(home)


@pytest.mark.parametrize(
    ("action", "parked"),
    [(INHIBIT_ACTION_OFF, "off"), (INHIBIT_ACTION_FAN_ONLY, "fan_only"), (INHIBIT_ACTION_ECO, "off")],
)
async def test_a_standby_hold_parks_it_and_release_does_not_relight_it(
    hass: HomeAssistant, freezer: Any, action: str, parked: str,
) -> None:
    hass.states.async_set(HOLD, "off")
    home = await house(hass, freezer, options={
        CONF_INHIBIT_ENTITY: HOLD, CONF_INHIBIT_ACTIVE_STATE: "on", CONF_INHIBIT_ACTION: action,
    })
    await home.left_on("heat")
    home.forget()
    hass.states.async_set(HOLD, "on")
    await hass.async_block_till_done()
    await home.recompute()
    assert home.shows()[0] == parked
    assert _status(home)[0] is None
    hass.states.async_set(HOLD, "off")
    await hass.async_block_till_done()
    await home.recompute()
    assert "heat" not in _modes(home.sent())
    await _parked_until_next_run(home)


@pytest.mark.parametrize("action", [INHIBIT_ACTION_OFF, INHIBIT_ACTION_FAN_ONLY])
async def test_a_fixed_standby_park_that_ends_before_any_compute_still_parks_it(
    hass: HomeAssistant, freezer: Any, action: str,
) -> None:
    """The hold starts and ends inside Home Assistant's refresh cooldown, so no compute sees it.
    MXZ forgets the left-alone state when the park begins, so the next compute parks the head
    as after any standby park, whatever the timing."""
    hass.states.async_set(HOLD, "off")
    home = await house(hass, freezer, options={
        CONF_INHIBIT_ENTITY: HOLD, CONF_INHIBIT_ACTIVE_STATE: "on", CONF_INHIBIT_ACTION: action,
    })
    await home.left_on("heat")
    await home.coord.async_request_refresh()  # starts the cooldown
    await hass.async_block_till_done()
    computed = home.coord.data
    hass.states.async_set(HOLD, "on")
    await hass.async_block_till_done()
    hass.states.async_set(HOLD, "off")
    await hass.async_block_till_done()
    assert home.coord.data is computed  # no compute saw the hold
    assert home.shows()[0] == "heat"
    await home.later(REFRESH_COOLDOWN + 1)
    assert home.shows()[0] != "heat"
    await _parked_until_next_run(home)


async def test_disabling_the_room_parks_it_off(hass: HomeAssistant, freezer: Any) -> None:
    home = await house(hass, freezer)
    await home.left_on("heat")
    home.forget()
    await home.switch("_primary_enable", False)
    await home.recompute()
    assert home.shows()[0] == "off"
    await home.switch("_primary_enable", True)
    await _parked_until_next_run(home)


async def test_a_hands_off_room_disabled_parks_off_and_is_released(hass: HomeAssistant, freezer: Any) -> None:
    home = await house(hass, freezer, rooms=({**LEAVE, ZONE_HANDS_OFF: True}, {}))
    await home.left_on("heat")
    home.forget()
    await home.switch("_primary_enable", False)
    await home.recompute()
    await home.recompute()
    assert home.shows()[0] == "off"
    assert home.row()["hands_off"] == "released"
    assert _status(home)[0] is None
    assert _modes(home.sent()) == ["off"]


async def test_a_stale_room_sensor_parks_it(hass: HomeAssistant, freezer: Any) -> None:
    room = {**LEAVE, ZONE_MAX_AGE: 10, ZONE_EVIDENCE_BASIS: EVIDENCE_HA_WRITE}
    home = await house(hass, freezer, rooms=(room, {}))
    await home.left_on("heat")
    home.forget()
    await home.later(11 * 60)
    await set_room(hass, SENSORS[1], TARGET)  # the other room keeps reporting
    await home.recompute()
    assert home.row()["sensor_health"] == "stale"
    assert home.shows()[0] == "off"
    assert _status(home)[0] is None
    await _parked_until_next_run(home)


async def test_an_invalid_room_sensor_parks_it(hass: HomeAssistant, freezer: Any) -> None:
    home = await house(hass, freezer)
    await home.left_on("cool")
    home.forget()
    hass.states.async_set(SENSORS[0], "unavailable")
    await hass.async_block_till_done()
    await home.recompute()
    # The last good reading is held through a short dropout (#199): still left alone in cool.
    assert home.row()["sensor_health"] == "holding_last_reading"
    assert home.shows()[0] == "cool"
    assert _status(home)[0] == "cool"
    await home.later(SENSOR_DROPOUT_HOLD + REFRESH_COOLDOWN)
    assert home.row()["sensor_health"] == "invalid"
    assert home.row()["leave_alone_reason"] == "no_reading"
    # Out of cool: the full coil-dry run first, as any park from cool.
    assert home.shows()[0] == "fan_only"
    assert _status(home)[0] is None
    await _parked_until_next_run(home, "cool")


async def test_allow_dry_held_then_parked_for_heat(hass: HomeAssistant, freezer: Any) -> None:
    home = await house(hass, freezer, rooms=({**LEAVE, ZONE_ALLOW_DRY: True}, {}))
    await home.left_on("heat")
    home.forget()
    home.heads[0].person(mode="dry")
    await hass.async_block_till_done()
    await home.recompute()
    assert home.row()["dry"] == "held"
    assert _status(home)[0] is None
    assert home.sent() == []
    # Another room needs heat: the Dry is parked by the idle action, never put back in heat.
    await home.room(1, COLD)
    await home.recompute()
    assert home.shows()[0] in ("fan_only", "off")
    assert "heat" not in _modes(home.sent())


async def test_a_standoff_loser_is_parked(hass: HomeAssistant, freezer: Any) -> None:
    home = await house(hass, freezer, rooms=({}, LEAVE))
    await home.left_on("heat", 1)
    await home.room(0, COLD)
    home.forget()
    await home.room(1, HOT)
    assert home.coord.data.standoff is True
    assert home.coord.data.state == "heat"
    assert home.shows(1)[0] == "off"
    assert _status(home, 1) == (None, "parked", "calling")


async def test_the_coordinator_switch_leaves_the_head_then_a_live_enable_parks_it(
    hass: HomeAssistant, freezer: Any,
) -> None:
    home = await house(hass, freezer)
    await home.left_on("heat")
    home.forget()
    await home.switch("_coordinator_enable", False)
    await home.recompute()
    assert home.sent() == []
    assert home.shows()[0] == "heat"  # untouched, as every head is
    await home.switch("_coordinator_enable", True)
    await home.recompute()
    assert home.shows()[0] == "off"
    await _parked_until_next_run(home)


async def test_the_coordinator_switch_off_and_on_before_any_compute_still_parks_it(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """Off and on inside Home Assistant's refresh cooldown, so no compute sees the switch off:
    back on is still a live enable, which parks the satisfied room's head."""
    home = await house(hass, freezer)
    await home.left_on("heat")
    await home.coord.async_request_refresh()  # starts the cooldown
    await hass.async_block_till_done()
    computed = home.coord.data
    await home.switch("_coordinator_enable", False)
    await home.switch("_coordinator_enable", True)
    assert home.coord.data is computed  # no compute saw the switch off
    assert home.shows()[0] == "heat"
    await home.later(REFRESH_COOLDOWN + 1)
    assert home.shows()[0] == "off"
    await _parked_until_next_run(home)


async def _pick(home: House, mode: str) -> None:
    """A person picks the shared mode on its select in Home Assistant."""
    await home.hass.services.async_call(
        "select", "select_option", {"entity_id": home.eid("_shared_mode"), "option": mode}, blocking=True,
    )
    await home.hass.async_block_till_done()


@pytest.mark.parametrize("pick_first", [False, True], ids=["press-then-pick", "pick-then-press"])
async def test_a_pick_while_the_coordinator_switch_is_off_keeps_no_head_on_when_it_is_back_on(
    hass: HomeAssistant, freezer: Any, pick_first: bool,
) -> None:
    """Back on parks a satisfied room's head as at a first start, and a change made at the head
    while the switch is off is not adopted when it comes back on. No plan held the heads in
    between, so a pick on the select made then is no switch for them: a head someone put in the
    picked mode is parked like any other, where with the switch on the same press and pick
    leave it on (tests/test_never_off.py)."""
    home = await house(hass, freezer)
    await home.left_on("heat")
    await _coordinator_off(home)
    if pick_first:
        await _pick(home, "cool")
    home.heads[0].person(mode="cool")
    await hass.async_block_till_done()
    if not pick_first:
        await _pick(home, "cool")
    await home.later(30)
    await home.recompute()
    assert home.shows()[0] == "cool"  # untouched, as every head is
    assert hass.states.get(home.eid("_shared_mode")).state == "cool"
    assert _status(home) == (None, "parked", "not_driving")
    await home.switch("_coordinator_enable", True)
    await home.recompute()
    assert home.shows()[0] == "fan_only"  # a cool head's park: it dries its coil, then off
    assert _status(home) == (None, "parked", "waiting_for_run")
    assert home.coord.never_off.refused == 0
    await _parked_until_next_run(home, "cool")


async def test_a_run_that_ends_unseen_while_the_coordinator_switch_is_off_is_no_run_end_at_a_pick(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """The room is still running heat at the last compute made with the switch off. Inside one
    refresh cooldown it then reaches its target, someone puts its head in cool and picks cool,
    and the switch comes back on. No plan held the heads in between, so the pick is no switch
    for them and the heat run's end is not a run ending at a switch with its head already in the
    new mode: the head is parked, as back on parks any satisfied room's head. (The first plan
    after the heads leave the plan reads them against no planned mode, ``_forget_left_alone``;
    since review 17 the pick test above no longer depends on that alone.)"""
    home = await house(hass, freezer)
    await home.room(0, COLD)
    assert home.shows()[0] == "heat"
    await _coordinator_off(home)
    await _later(home, 30)
    await home.recompute()
    assert home.row()["engage"] == "heat"
    await home.coord.async_request_refresh()  # starts the cooldown
    await hass.async_block_till_done()
    computed = home.coord.data
    home.forget()
    await set_room(hass, SENSORS[0], TARGET)
    home.heads[0].person(mode="cool")
    await hass.async_block_till_done()
    await _pick(home, "cool")
    await home.switch("_coordinator_enable", True)
    assert home.coord.data is computed  # no compute saw the run end, the press or the pick
    await _later(home, REFRESH_COOLDOWN + 1)
    assert home.coord.data.state == "cool"
    assert _modes(home.sent()) == ["fan_only"]  # a cool head's park: it dries its coil, then off
    assert _status(home) == (None, "parked", "waiting_for_run")
    assert home.coord.never_off.refused == 0


async def _back_on_inside_a_cooldown(home: House, *, parked: bool, picked_while_off: str | None = None) -> Any:
    """The Coordinator switch goes off and, a second later, on again, so the plan back on asks
    for waits out the refresh cooldown. Room 0's head is off by then: ``parked`` by an earlier
    back on, or turned off by a person while the switch is off. Returns the newest plan."""
    hass = home.hass
    if parked:
        await home.switch("_coordinator_enable", False)
        await _later(home, 13)
        await home.switch("_coordinator_enable", True)
        await _later(home, 13)
        assert home.shows()[0] == "off"
    await home.switch("_coordinator_enable", False)  # its compute starts the cooldown
    if not parked:
        await _press(home, "off")
    await _later(home, 1)
    if picked_while_off is not None:
        await _pick(home, picked_while_off)
    computed = home.coord.data
    await home.switch("_coordinator_enable", True)
    assert hass.states.get(home.heads[0].entity_id).state == "off"
    return computed


@pytest.mark.parametrize("parked", [False, True], ids=["turned-off-while-off", "parked-by-an-earlier-back-on"])
@pytest.mark.parametrize("picked", ["after-back-on", "while-off"])
async def test_a_turn_on_just_after_the_coordinator_switch_is_back_on_is_read_against_the_mode_it_came_back_in(
    hass: HomeAssistant, freezer: Any, picked: str, parked: bool,
) -> None:
    """Review 19, finding 1, with the Coordinator switch in place of a standby hold. The switch
    is back on and the plan that asks for waits out the refresh cooldown. Cool is on the select,
    picked just after back on or while the switch was off; a person turns the head on in heat
    and picks heat again. The heads are back in the plan from back on, in the mode the select
    showed then. A pick made after it and undone changes nothing, so the turn-on is one in the
    house's mode; a pick made while the switch was off is the mode the heads came back in, so
    picking heat is a switch that takes the head already in heat. Either way the head is left
    on, and no park is refused."""
    home = await house(hass, freezer)
    await home.left_on("heat")
    computed = await _back_on_inside_a_cooldown(
        home, parked=parked, picked_while_off="cool" if picked == "while-off" else None,
    )
    if picked == "after-back-on":
        await _pick(home, "cool")
    await _press(home, "heat")
    await _pick(home, "heat")
    assert home.coord.data is computed  # no compute saw the switch back on, the picks or the press
    await _later(home, 45)
    assert home.coord.never_off.refused == 0
    assert home.shows()[0] == "heat"
    assert _status(home) == ("heat", "left_alone", None)


@pytest.mark.parametrize("pick_first", [False, True], ids=["press-then-pick", "pick-then-press"])
async def test_a_turn_on_after_the_coordinator_switch_went_off_and_on_unseen_is_taken_by_a_pick_that_stands(
    hass: HomeAssistant, freezer: Any, pick_first: bool,
) -> None:
    """Off and on inside one refresh cooldown, so no plan was made with the switch off and none
    parked the room. Back on took the room out of the left-alone memory all the same, so its
    head is a parked one from then: a person who puts it in cool and picks cool, in either
    order, is left on in cool, as when a compute saw the switch off. Read only from the last
    plan's reasons, the room was neither left alone nor parked, the switch to cool could not
    take its head, and only the guard stopped the park."""
    home = await house(hass, freezer)
    await home.left_on("heat")
    await home.coord.async_request_refresh()  # starts the cooldown
    await hass.async_block_till_done()
    computed = home.coord.data
    await home.switch("_coordinator_enable", False)
    await home.switch("_coordinator_enable", True)
    if pick_first:
        await _pick(home, "cool")
    await _press(home, "cool")
    if not pick_first:
        await _pick(home, "cool")
    assert home.coord.data is computed  # no compute saw the switch off, the press or the pick
    await _later(home, 45)
    assert home.coord.never_off.refused == 0
    assert home.coord.data.state == "cool"
    assert home.shows()[0] == "cool"
    assert _status(home) == ("cool", "left_alone", None)


@pytest.mark.parametrize(("pick", "press", "final", "left"), [
    pytest.param(None, "heat", "heat", "heat", id="no-pick"),
    pytest.param("cool", "heat", "off", None, id="a-standing-pick-parks-a-heat-head"),
    pytest.param("cool", "cool", "cool", "cool", id="a-standing-pick-takes-a-cool-head"),
])
async def test_a_turn_on_just_after_the_coordinator_switch_is_back_on_follows_a_pick_as_with_the_switch_on(
    hass: HomeAssistant, freezer: Any, pick: str | None, press: str, final: str, left: str | None,
) -> None:
    """The controls of the test above, each as on the head review 19 read: with no pick the
    turn-on is left on, a pick that stands parks a head turned on in the mode the house leaves,
    and it keeps on a head turned on in the picked mode."""
    home = await house(hass, freezer)
    await home.left_on("heat")
    computed = await _back_on_inside_a_cooldown(home, parked=False)
    if pick is not None:
        await _pick(home, pick)
    await _press(home, press)
    assert home.coord.data is computed
    await _later(home, 45)
    assert home.coord.never_off.refused == 0
    assert home.shows()[0] == final
    assert _status(home)[:2] == (left, "parked" if left is None else "left_alone")


async def test_a_pick_after_the_coordinator_switch_is_back_on_is_a_switch_for_a_run_that_ended_unseen(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """The test above with the pick made after back on, not before it. The heads are back in
    the plan from back on, in heat, so this pick is a switch for them as it is with the switch
    on all along. The room's heat run ends in the plan that switches, with its head already in
    cool, and a head whose own run ends at a switch stays on with no turn-on to judge
    (tests/test_leave_alone_plan.py,
    ``test_a_switch_still_takes_a_head_that_needs_no_turn_on_whatever_was_declined``). Before
    fix round 19 no pick was a switch until the first plan after back on, and this head was
    parked."""
    home = await house(hass, freezer)
    await home.room(0, COLD)
    assert home.shows()[0] == "heat"
    await _coordinator_off(home)
    await _later(home, 30)
    await home.recompute()
    assert home.row()["engage"] == "heat"
    await home.coord.async_request_refresh()  # starts the cooldown
    await hass.async_block_till_done()
    computed = home.coord.data
    home.forget()
    await set_room(hass, SENSORS[0], TARGET)
    await _press(home, "cool")
    await home.switch("_coordinator_enable", True)
    await _pick(home, "cool")
    assert home.coord.data is computed  # no compute saw the run end, the press or the pick
    await _later(home, REFRESH_COOLDOWN + 1)
    assert home.coord.data.state == "cool"
    assert _modes(home.sent()) == []  # no park, and no mode: the head shows cool already
    assert home.shows()[0] == "cool"
    assert _status(home) == ("cool", "left_alone", None)
    assert home.coord.never_off.refused == 0


@pytest.mark.parametrize("off_first", [False, True], ids=["cool-press", "off-then-cool"])
@pytest.mark.parametrize("gap", [3, 30])
async def test_another_rooms_switch_while_the_coordinator_switch_is_off_keeps_no_head_on_when_it_is_back_on(
    hass: HomeAssistant, freezer: Any, off_first: bool, gap: int,
) -> None:
    """Review 17, finding 2. As the pick above, with the house turned by room 2's reading
    instead: the first plan after the switch is back on decides the switch to cool itself, and
    still does not take a head someone put in cool while the switch was off. MXZ sent that head
    nothing in between, so the rows it showed then (``not_driving``) are no park a person turned
    the head on from."""
    home = await house(hass, freezer)
    await home.left_on("heat")
    await _coordinator_off(home)
    await _later(home, 30)
    if off_first:
        home.heads[0].person(mode="off")
        await hass.async_block_till_done()
        await _later(home, 30)
    home.forget()
    home.heads[0].person(mode="cool")
    await hass.async_block_till_done()
    await _later(home, gap)
    await set_room(hass, SENSORS[1], HOT)
    await _later(home, 30)
    assert home.shows()[0] == "cool"  # untouched, as every head is
    assert home.sent() == []
    assert _status(home) == (None, "parked", "not_driving")
    await home.switch("_coordinator_enable", True)
    await home.recompute()
    assert home.coord.data.state == "cool"
    assert home.shows()[0] == "fan_only"  # a cool head's park: it dries its coil, then off
    assert _status(home) == (None, "parked", "waiting_for_run")
    assert home.coord.never_off.refused == 0
    await _later(home, 300)
    assert home.shows()[0] != "cool"
    await _parked_until_next_run(home, "cool")


# -- item 29: Ask 2 takes over once parked ----------------------------------------------------

async def test_after_a_flip_parks_it_off_a_target_change_is_a_parked_setpoint(
    hass: HomeAssistant, freezer: Any,
) -> None:
    home = await house(hass, freezer)
    await home.left_on("heat")
    # Left on before the flip (without the option it would be parked off already).
    assert home.shows()[0] == "heat"
    assert _status(home) == ("heat", "left_alone", None)
    await home.room(1, HOT)
    assert home.shows()[0] == "off"
    home.forget()
    await home.target(0, 22.0)
    assert home.sent() == [("set_temperature", {"temperature": 22.0})]
    assert home.shows()[:2] == ("off", 22.0)


# -- item 30: cloud, generic, range and non-ESPHome heads are unchanged -----------------------

PAIRS = [
    pytest.param(
        lambda: [LeftOnHead("a"), LeftOnHead("b")], (COMFORT, COMFORT), {ZONE_HEAD_TYPE: HEAD_TYPE_CLOUD},
        "not_esphome", id="cloud",
    ),
    pytest.param(
        lambda: [LeftOnHead("a"), LeftOnHead("b")], (INVENTED, INVENTED), {ZONE_HEAD_TYPE: HEAD_TYPE_GENERIC},
        "not_esphome", id="generic",
    ),
    pytest.param(
        lambda: [LeftOnHead("a"), LeftOnHead("b")], (INVENTED, INVENTED), {}, "not_esphome",
        id="local_not_esphome",
    ),
    pytest.param(lambda: [MockHead("a"), MockHead("b")], (ESPHOME, ESPHOME), {}, "range_head", id="range"),
]


@pytest.mark.parametrize(("heads", "platforms", "room", "reason"), PAIRS)
async def test_cloud_and_generic_heads_are_unchanged(
    hass: HomeAssistant, freezer: Any, heads: Any, platforms: tuple[str, str], room: dict[str, Any],
    reason: str,
) -> None:
    """Two rooms of one kind, the option stored on the first only, driven the same: each head is
    sent the same calls, and the first room says why it is not left on."""
    home = await house(
        hass, freezer, rooms=({**LEAVE, **room}, room), heads=heads(), platforms=platforms,
    )
    if room:
        await past_startup(hass, home.entry)
    for temp in (COLD, TARGET):
        await set_room(hass, SENSORS[0], temp)
        await set_room(hass, SENSORS[1], temp)
        await home.recompute()
        await home.later(60)
        await home.recompute()
    assert home.sent(0) == home.sent(1)
    assert "heat" in _modes(home.sent(0))
    assert home.shows(0)[0] == home.shows(1)[0] != "heat"
    assert _status(home) == (None, "not_eligible", reason)
    assert "leave_alone" not in home.row(1)


def _silent(suffix: str) -> LeftOnHead:
    """A single-setpoint ESPHome head that reports no hvac_action."""
    head = LeftOnHead(suffix)
    head.reports_action = False
    return head


COOL_PAIRS = [
    *PAIRS,
    pytest.param(
        lambda: [_silent("a"), _silent("b")], (ESPHOME, ESPHOME), {}, "no_hvac_action",
        id="no_hvac_action",
    ),
]


async def _cool_park_trace(home: House, quiet: float) -> list[tuple[str, str]]:
    """Both rooms cool, then ``quiet`` seconds pass with no compute (no reading changes, no
    wakeup fires) before both reach the target at once: what each head shows every 10 s after
    that park, until the coil-dry time has passed."""
    for i in (0, 1):
        await set_room(home.hass, SENSORS[i], HOT)
    await home.recompute()
    assert (home.shows(0)[0], home.shows(1)[0]) == ("cool", "cool")
    home.freezer.tick(quiet)
    # Both readings land together, so the next compute is the park of both.
    for i in (0, 1):
        home.hass.states.async_set(
            SENSORS[i], str(TARGET), {"unit_of_measurement": home.hass.config.units.temperature_unit},
        )
    await home.recompute()
    trace = []
    for _ in range(COIL_DRY // 10 + 6):
        trace.append((home.shows(0)[0], home.shows(1)[0]))
        await home.later(10)
    return trace


def _changes(trace: list[tuple[str, str]]) -> list[tuple[int, str, str]]:
    """The trace as (seconds after the park, what each head shows) at each change."""
    return [(i * 10, *shown) for i, shown in enumerate(trace) if i == 0 or shown != trace[i - 1]]


@pytest.mark.parametrize("quiet", [300, 700])
@pytest.mark.parametrize(("heads", "platforms", "room", "reason"), COOL_PAIRS)
async def test_a_head_that_may_not_be_left_on_parks_after_cool_as_before(
    hass: HomeAssistant, freezer: Any, heads: Any, platforms: tuple[str, str], room: dict[str, Any],
    reason: str, quiet: float,
) -> None:
    """Item 30 in cool: the option stored on the first room changes nothing about its park. The
    coil-dry run is owed from the last cooling MXZ sent, as without the option: after a quiet
    300 s the head dries for the rest of it; after a quiet 700 s it is already owed none and
    goes straight off (review 2, finding 1)."""
    home = await house(
        hass, freezer, rooms=({**LEAVE, **room}, room), heads=heads(), platforms=platforms,
    )
    if room:
        await past_startup(hass, home.entry)
    trace = await _cool_park_trace(home, quiet)
    assert [first for first, _ in trace] == [second for _, second in trace], _changes(trace)
    assert home.sent(0) == home.sent(1)
    assert _status(home) == (None, "not_eligible", reason)
    # The oracle both heads share: the rest of the coil-dry time after 300 s, none after 700 s.
    shown = [first for first, _ in trace]
    if quiet < COIL_DRY:
        dried = shown.index("off") * 10
        assert shown[0] == "fan_only"
        assert COIL_DRY - quiet - 30 <= dried <= COIL_DRY - quiet + 30
    else:
        assert set(shown) == {"off"}


async def test_a_stopped_head_parks_after_cool_as_a_room_without_the_option(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """A head the guard stopped: the stop's own park owes the full coil-dry run from then, as
    any exit from left alone in cool does; its later runs park as a room without the option."""
    home = await house(hass, freezer, options={CONF_ACCEPT_HEAD_CHANGES: False})
    await home.left_on("cool")
    await home.later(COIL_DRY + 60)
    for _ in range(3):
        home.heads[0].person(mode="off")
        await hass.async_block_till_done()
        await home.later(OFF_WHILE_ENABLED_DELAY + 1)
        await home.later(REFRESH_COOLDOWN + 1)
    assert _status(home) == (None, "stopped", "mode_changes")
    # Left on in cool until the stop: the full coil-dry run from the stop.
    assert home.shows()[0] == "fan_only"
    await home.later(COIL_DRY - 60)
    assert home.shows()[0] == "fan_only"
    await home.later(120)
    assert home.shows()[0] == "off"
    for quiet in (300, 700):
        home.forget()
        trace = await _cool_park_trace(home, quiet)
        assert [first for first, _ in trace] == [second for _, second in trace], (quiet, _changes(trace))
        assert home.sent(0) == home.sent(1)
        assert _status(home) == (None, "stopped", "mode_changes")


async def test_an_overrun_trip_in_cool_owes_the_full_coil_dry_run(hass: HomeAssistant, freezer: Any) -> None:
    """Design, the cooling answer: a guard trip takes a head left on in cool out of cool, so
    its park owes the full coil-dry run from the trip, however long ago MXZ last sent cool."""
    home = await house(hass, freezer, rooms=({**LEAVE, ZONE_DRIFT_COOLER_BY: 2.0}, {}))
    await home.left_on("cool")
    await home.later(COIL_DRY + 60)
    home.heads[0].run(True)
    await home.later(SETTLE)
    await home.room(0, TARGET - 1.0)
    assert _status(home) == ("cool", "left_alone", None)
    home.forget()
    await home.later(LEAVE_ALONE_OVERRUN_SECONDS + 1)
    home.heads[0].run(False)
    assert _status(home) == (None, "parked", "overrun")
    assert home.shows()[0] == "fan_only"
    await home.later(COIL_DRY - 60)
    assert home.shows()[0] == "fan_only"
    await home.later(120)
    assert home.shows()[0] == "off"
    assert _modes(home.sent()) == ["fan_only", "off"]


async def _dries_the_full_coil_dry_time_then_off(home: House) -> None:
    """The park the cooling answer owes a head left on in cool: fan_only from now for the whole
    coil-dry time, then off, and no other mode sent (the oracle is the design's, not the last
    run MXZ remembers)."""
    assert home.shows()[0] == "fan_only", (home.shows(), _modes(home.sent()))
    await home.later(COIL_DRY - 30)
    assert home.shows()[0] == "fan_only"
    await home.later(60)
    assert home.shows()[0] == "off"
    assert _modes(home.sent()) == ["fan_only", "off"]


async def _left_on_in_cool_past_the_coil_dry_time(home: House) -> None:
    await home.left_on("cool")
    await home.later(COIL_DRY + 601)
    assert home.shows()[0] == "cool"
    assert _status(home) == ("cool", "left_alone", None)
    home.forget()


async def test_the_coordinator_switch_off_and_on_from_cool_owes_the_full_coil_dry_run(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """Review 3, finding 1: off forgets the left-alone state and the apply sends nothing, so
    the park comes from the live enable. The head has been cooling until then, so it owes the
    full run from that park, not what is left of a last run long gone."""
    home = await house(hass, freezer)
    await _left_on_in_cool_past_the_coil_dry_time(home)
    await home.switch("_coordinator_enable", False)
    await home.recompute()
    assert home.sent() == []
    await home.later(60)
    assert home.shows()[0] == "cool"
    await home.switch("_coordinator_enable", True)
    await home.recompute()
    await home.later(REFRESH_COOLDOWN + 1)
    assert _status(home) == (None, "parked", "waiting_for_run")
    await _dries_the_full_coil_dry_time_then_off(home)


async def test_a_flip_inside_a_wall_press_hold_owes_the_full_coil_dry_run(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """Review 3, finding 1: the flip's compute takes the room out of left alone while a
    setpoint pressed at the head is held, so that apply skips the head; the park after the
    hold still owes the full run."""
    home = await house(hass, freezer)
    await _left_on_in_cool_past_the_coil_dry_time(home)
    home.heads[0].person(setpoint=21.5)
    await hass.async_block_till_done()
    await home.room(1, COLD)
    assert home.coord.data.state == "heat"
    assert home.shows()[0] == "cool"  # the hold: nothing sent yet
    assert _modes(home.sent()) == []
    await home.later(ADOPT_DELAY + 1)
    await home.later(REFRESH_COOLDOWN + 1)
    await home.recompute()
    await _dries_the_full_coil_dry_time_then_off(home)


async def test_a_flip_while_the_head_is_unavailable_owes_the_full_coil_dry_run_when_it_returns_in_cool(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """Review 3, finding 1: the flip's compute takes the room out of left alone while the head
    shows unavailable, so nothing is restamped then; it comes back still in cool, and that park
    owes the full run."""
    home = await house(hass, freezer)
    await _left_on_in_cool_past_the_coil_dry_time(home)
    head = home.heads[0]
    head._attr_available = False
    head.async_write_ha_state()
    await hass.async_block_till_done()
    await home.room(1, COLD)
    assert home.coord.data.state == "heat"
    await home.later(30)
    head._attr_available = True
    head.async_write_ha_state()
    await hass.async_block_till_done()
    assert home.shows()[0] == "cool"
    home.forget()
    await home.later(REFRESH_COOLDOWN + 1)
    await home.recompute()
    await _dries_the_full_coil_dry_time_then_off(home)


async def test_the_pair_check_tells_an_eligible_head_apart(hass: HomeAssistant, freezer: Any) -> None:
    """The control for the test above: on eligible heads the same drive sends different calls."""
    home = await house(hass, freezer, rooms=(LEAVE, {}))
    for temp in (COLD, TARGET):
        await set_room(hass, SENSORS[0], temp)
        await set_room(hass, SENSORS[1], temp)
        await home.recompute()
    assert home.sent(0) != home.sent(1)
    assert (home.shows(0)[0], home.shows(1)[0]) == ("heat", "off")


# -- item 31: a dual-setpoint room on a single-setpoint head ----------------------------------

async def test_a_dual_setpoint_room_is_left_on_at_heat_to_and_parked_on_the_flip(
    hass: HomeAssistant, freezer: Any,
) -> None:
    home = await house(hass, freezer, rooms=({**LEAVE, ZONE_DUAL_SETPOINT: True}, {}))
    await _set_target(hass, home.eid("_primary_target_low"), 20.0)
    await _set_target(hass, home.eid("_primary_target_high"), 23.0)
    await home.room(0, COLD)
    assert home.shows()[:2] == ("heat", 20.0)
    await home.room(0, 20.0)
    assert _status(home) == ("heat", "left_alone", None)
    await home.room(0, 21.0)  # between the edges, still satisfied
    assert home.shows()[:2] == ("heat", 20.0)
    await home.room(1, HOT)
    assert home.shows()[0] == "off"
    assert "cool" not in _modes(home.sent())


# -- item 32: one wall controller over two heads, as far as it is testable here ----------------

@pytest.mark.parametrize("both", [True, False], ids=["both_opted_in", "one_opted_in"])
async def test_two_rooms_sharing_a_sensor_and_target(hass: HomeAssistant, freezer: Any, both: bool) -> None:
    second = {**(LEAVE if both else {}), ZONE_SENSOR: SENSORS[0]}
    home = await house(hass, freezer, rooms=(LEAVE, second))
    await home.room(0, COLD)
    assert (home.shows(0)[0], home.shows(1)[0]) == ("heat", "heat")
    home.forget()
    await home.room(0, TARGET)
    await home.recompute()
    assert home.shows(0)[0] == "heat"
    assert home.sent(0) == [("set_fan_mode", {"fan_mode": "auto"})]
    if both:
        assert home.shows(1)[0] == "heat"
        assert home.sent(1) == [("set_fan_mode", {"fan_mode": "auto"})]
    else:
        assert home.shows(1)[0] == "off"


# -- the per-head guard, live -------------------------------------------------------------------

def _issues(hass: HomeAssistant) -> list[str]:
    return [
        issue.translation_key for (domain, _id), issue in ir.async_get(hass).issues.items()
        if domain == DOMAIN and issue.translation_key.startswith("leave_alone")
    ]


async def _overrun(home: House) -> None:
    """Left on, its own thermostat runs the room past the target by the line, for the time."""
    await home.left_on("heat")
    assert _status(home)[0] == "heat"
    home.heads[0].run(True)
    await home.later(SETTLE)
    await home.room(0, TARGET + 1.0)
    assert _status(home)[0] == "heat"
    await home.later(LEAVE_ALONE_OVERRUN_SECONDS + 1)
    home.heads[0].run(False)


async def test_a_head_that_keeps_running_past_target_is_parked_then_stopped(
    hass: HomeAssistant, freezer: Any,
) -> None:
    # A wide "warmer by", so the room's own far-side edge is beyond the overrun line.
    home = await house(hass, freezer, rooms=({**LEAVE, ZONE_DRIFT_WARMER_BY: 2.0}, {}))
    await _overrun(home)
    assert home.shows()[0] == "off"
    assert _status(home) == (None, "parked", "overrun")
    await _overrun(home)
    assert home.shows()[0] == "off"
    assert _issues(hass) == []
    await _overrun(home)
    assert home.shows()[0] == "off"
    assert _status(home) == (None, "stopped", "overrun")
    assert "Leave the head on at target" in _reasons(home)
    assert _issues(hass) == ["leave_alone_overrun"]
    # Stopped: its next run ends in the park MXZ makes without the option.
    await home.left_on("heat")
    assert home.shows()[0] == "off"
    assert _status(home) == (None, "stopped", "overrun")


class DropsAnOff(LeftOnHead):
    """A head that drops the next ``drops`` off commands it is sent, without a word."""

    def __init__(self, suffix: str) -> None:
        super().__init__(suffix)
        self.drops = 0

    def _dropped(self, mode: Any) -> bool:
        if mode == "off" and self.drops:
            self.drops -= 1
            return True
        return False

    async def async_set_hvac_mode(self, hvac_mode: Any) -> None:
        if not self._dropped(hvac_mode):
            await super().async_set_hvac_mode(hvac_mode)

    async def async_set_temperature(self, **kwargs: Any) -> None:
        if not self._dropped(kwargs.get("hvac_mode")):
            await super().async_set_temperature(**kwargs)


async def test_an_overrun_park_a_head_drops_is_sent_again_by_the_coast_follow_up(
    hass: HomeAssistant, freezer: Any,
) -> None:
    # Design 2.8: a room the guard takes out of left alone parks as any other exit does, and
    # the coast follow-up re-sends the park to a head still showing the mode.
    heads = [DropsAnOff("a"), LeftOnHead("b")]
    home = await house(hass, freezer, rooms=({**LEAVE, ZONE_DRIFT_WARMER_BY: 2.0}, {}), heads=heads)
    await home.left_on("heat")
    home.heads[0].run(True)
    await home.later(SETTLE)
    await home.room(0, TARGET + 1.0)
    assert _status(home) == ("heat", "left_alone", None)
    home.forget()
    heads[0].drops = 1
    await home.later(LEAVE_ALONE_OVERRUN_SECONDS + 1)
    # The trip parks it; the head drops that off and still shows heat.
    assert _status(home) == (None, "parked", "overrun")
    assert _modes(home.sent()) == ["off"]
    assert home.shows()[0] == "heat"
    await home.later(COAST_FOLLOWUP_DELAY + 1)
    assert _modes(home.sent()) == ["off", "off"]
    assert home.shows()[0] == "off"


async def test_a_head_that_keeps_leaving_its_mode_is_stopped(hass: HomeAssistant, freezer: Any) -> None:
    home = await house(hass, freezer, options={CONF_ACCEPT_HEAD_CHANGES: False})
    await home.left_on("heat")
    cid = home.heads[0].entity_id
    for changes in (1, 2, 3):
        home.heads[0].person(mode="off")
        await hass.async_block_till_done()
        # The off heal, and before Home Assistant 2025.11 the request cooldown the report
        # waits out during a plan.
        await home.later(OFF_WHILE_ENABLED_DELAY + 1)
        await home.later(REFRESH_COOLDOWN + 1)
        assert home.coord.heads.leave_alone_attributes(cid)["leave_alone"]["mode_changes"] == changes
        if changes < 3:
            assert home.shows()[0] == "heat"  # healed back on, still left on
            assert _status(home) == ("heat", "left_alone", None)
    # No compute by hand: the report that stops the guard asks for one, and that parks it.
    assert _status(home) == (None, "stopped", "mode_changes")
    assert home.shows()[0] == "off"
    assert _issues(hass) == ["leave_alone_mode_changes"]


async def test_a_head_that_reports_no_action_is_not_eligible(hass: HomeAssistant, freezer: Any) -> None:
    heads = [LeftOnHead("a"), LeftOnHead("b")]
    heads[0].reports_action = False
    home = await house(hass, freezer, heads=heads)
    await home.left_on("heat")
    assert home.shows()[0] == "off"
    assert _status(home) == (None, "not_eligible", "no_hvac_action")
    assert "Leave the head on at target" in _reasons(home)
    assert "leave_alone" not in home.row(1)


@pytest.mark.parametrize("start", ["reload", "restart"])
@pytest.mark.parametrize("reports_action", [True, False])
async def test_a_head_not_seen_since_the_start_is_judged_at_its_first_report(
    hass: HomeAssistant, freezer: Any, start: str, reports_action: bool,
) -> None:
    """Review 13, finding 2: a head that is unavailable when MXZ starts has reported no
    hvac_action since the start because it has reported nothing. That is not a head that may
    not be left on: MXZ waits for its first report, sends it nothing meanwhile, and judges it
    then. A head that comes back on and reports what it is doing is left on; one that reports
    no action is not eligible and is parked as usual (the negative)."""
    heads = [LeftOnHead("a"), LeftOnHead("b")]
    home = await house(hass, freezer, heads=heads)
    await home.left_on("heat")
    heads[0]._attr_available = False
    heads[0].async_write_ha_state()
    await hass.async_block_till_done()
    if start == "reload":
        await home.reload()
    else:
        await restart(hass, home.entry)
    home.forget()
    await home.later(STARTUP_RECOVER_DELAY + 1)
    await home.recompute()
    assert _status(home)[1:] == ("parked", "waiting_for_run")
    assert "Leave the head on at target" not in _reasons(home)
    assert home.sent() == []
    heads[0].reports_action = reports_action
    heads[0]._attr_available = True
    heads[0].async_write_ha_state()
    await hass.async_block_till_done()
    await home.later(REFRESH_COOLDOWN + 1)
    await home.recompute()
    if reports_action:
        assert _status(home) == ("heat", "left_alone", None)
        assert home.shows()[0] == "heat"
        assert _modes(home.sent()) == []
    else:
        assert _status(home) == (None, "not_eligible", "no_hvac_action")
        assert home.shows()[0] == "off"
        assert _modes(home.sent()) == ["off"]


# -- PR 5: a parked head a person turns on at the wall in the shared mode stays on --------------
# Owner decision Q2 (Nov 30). Room 0 is satisfied and parked off at the first live enable; room 1
# runs the mode, so the house is in it. A person turns room 0's head on at the wall.

async def _parked_in(hass: HomeAssistant, freezer: Any, mode: str, **kwargs: Any) -> House:
    home = await house(hass, freezer, **kwargs)
    await home.room(1, COLD if mode == "heat" else HOT)
    assert home.coord.data.state == mode
    assert home.shows()[0] == "off"
    assert home.row()["engage"] == "satisfied"
    return home


async def _turn_on(home: House, mode: str, **person: Any) -> None:
    """A person turns room 0's head on at the wall in ``mode``; the adopt hold runs out."""
    home.forget()
    home.heads[0].person(mode=mode, **person)
    await home.hass.async_block_till_done()
    await home.later(ADOPT_DELAY + 1)
    await home.recompute()


@pytest.mark.parametrize("mode", ["heat", "cool"])
async def test_a_parked_head_turned_on_at_the_wall_in_the_shared_mode_stays_on(
    hass: HomeAssistant, freezer: Any, mode: str,
) -> None:
    home = await _parked_in(hass, freezer, mode)
    before = home.row()
    await _turn_on(home, mode)
    # Left on, with nothing sent: the head already shows the mode, the target and auto.
    assert home.shows() == (mode, TARGET, "auto")
    assert home.sent() == []
    assert _status(home) == (mode, "left_alone", None)
    row = home.row()
    assert (row["engage"], row["demand"]) == ("satisfied", "neutral")
    assert hass.states.get(home.eid("_primary_enable")).state == "on"
    # No mode press is adopted into the target or its source (Ask 3): the target did not change.
    assert (row["target"], row["target_source"], row["target_set_at"]) == (
        before["target"], before["target_source"], before["target_set_at"],
    )
    # And it stays so, however often MXZ computes or time passes.
    for _ in range(3):
        await home.recompute()
    await home.later(COIL_DRY + 60)
    assert home.sent() == []
    assert _status(home) == (mode, "left_alone", None)


@pytest.mark.parametrize("pressed", ["cool", "fan_only"])
async def test_a_wall_turn_on_in_another_mode_is_parked_again(
    hass: HomeAssistant, freezer: Any, pressed: str,
) -> None:
    """Parked as without the option: a head seen in cool or fan_only owes the coil-dry run under
    off_after_dry, so it dries in fan_only for the coil-dry time, then goes off."""
    home = await _parked_in(hass, freezer, "heat")
    await _turn_on(home, pressed)
    assert home.shows()[0] == "fan_only"
    assert _status(home) == (None, "parked", "waiting_for_run")
    await home.later(COIL_DRY + 60)
    assert home.shows()[0] == "off"
    assert _modes(home.sent())[-1] == "off"
    assert not {"heat", "cool"} & set(_modes(home.sent()))
    assert _status(home) == (None, "parked", "waiting_for_run")
    assert hass.states.get(home.eid("_primary_enable")).state == "on"


async def test_without_the_option_a_wall_turn_on_is_parked_again(hass: HomeAssistant, freezer: Any) -> None:
    home = await _parked_in(hass, freezer, "heat", rooms=({}, {}))
    await _turn_on(home, "heat")
    assert home.shows()[0] == "off"
    assert _modes(home.sent()) == ["off"]
    assert "leave_alone" not in home.row()


async def test_a_head_that_may_not_be_left_on_is_parked_again(hass: HomeAssistant, freezer: Any) -> None:
    heads = [LeftOnHead("a"), LeftOnHead("b")]
    heads[0].reports_action = False
    home = await _parked_in(hass, freezer, "heat", heads=heads)
    await _turn_on(home, "heat")
    assert home.shows()[0] == "off"
    assert _modes(home.sent()) == ["off"]
    assert _status(home) == (None, "not_eligible", "no_hvac_action")


async def test_a_head_its_guard_stopped_is_parked_again(hass: HomeAssistant, freezer: Any) -> None:
    home = await house(hass, freezer, rooms=({**LEAVE, ZONE_DRIFT_WARMER_BY: 2.0}, {}))
    for _ in range(3):
        await _overrun(home)
    assert _status(home) == (None, "stopped", "overrun")
    await _turn_on(home, "heat")
    assert home.shows()[0] == "off"
    assert _modes(home.sent()) == ["off"]
    assert _status(home) == (None, "stopped", "overrun")


async def test_a_wall_turn_on_then_an_overrun_is_a_trip(hass: HomeAssistant, freezer: Any) -> None:
    home = await _parked_in(hass, freezer, "heat", rooms=({**LEAVE, ZONE_DRIFT_WARMER_BY: 2.0}, {}))
    await _turn_on(home, "heat")
    assert _status(home) == ("heat", "left_alone", None)
    home.heads[0].run(True)
    await home.later(SETTLE)
    await home.room(0, TARGET + 1.0)
    assert _status(home) == ("heat", "left_alone", None)
    await home.later(LEAVE_ALONE_OVERRUN_SECONDS + 1)
    assert home.shows()[0] == "off"
    assert _status(home) == (None, "parked", "overrun")
    guard = home.coord.heads.leave_alone_attributes(home.heads[0].entity_id)["leave_alone"]
    # The person's turn-on is no mode change of the head's own: only the trip counts.
    assert (guard["trips"], guard["mode_changes"]) == (1, 0)


async def test_a_fan_picked_at_the_wall_with_the_turn_on_is_kept(hass: HomeAssistant, freezer: Any) -> None:
    home = await _parked_in(hass, freezer, "heat")
    await _turn_on(home, "heat", fan="high")
    assert home.shows() == ("heat", TARGET, "high")
    assert home.sent() == []
    assert home.row()["fan_hold"] is True
    assert _status(home) == ("heat", "left_alone", None)
    # Its next run and that run's end leave the pick alone too.
    await home.left_on("heat")
    assert _fan(home.sent()) == []
    assert home.shows()[2] == "high"


async def test_a_reload_after_a_wall_turn_on_keeps_it_left_on(hass: HomeAssistant, freezer: Any) -> None:
    home = await _parked_in(hass, freezer, "heat")
    await _turn_on(home, "heat")
    assert _status(home) == ("heat", "left_alone", None)
    # The plan left it on: the never-off guard had nothing to refuse (it would keep the room on
    # too, and hide a plan that parked it).
    assert home.coord.never_off.refused == 0
    home.forget()
    await home.reload()
    await home.recompute()
    assert home.sent() == []
    assert home.shows()[0] == "heat"
    assert _status(home) == ("heat", "left_alone", None)
    assert home.coord.never_off.refused == 0


# Each of these turns the head on while it is read exactly as without the option: the same
# outcome with the option on (``True``) and off (``False``).

async def _pause(home: House) -> None:
    hass = home.hass
    hass.states.async_set(WINDOW, "on")
    await hass.async_block_till_done()
    await home.later(61)
    await home.recompute()


async def _eco(home: House) -> None:
    await home.switch("_eco_idle", True)
    await home.recompute()


async def _standby(home: House) -> None:
    home.hass.states.async_set(HOLD, "on")
    await home.hass.async_block_till_done()
    await home.recompute()


async def _stale(home: House) -> None:
    await home.later(11 * 60)
    await set_room(home.hass, SENSORS[1], COLD)  # the other room keeps reporting
    await home.recompute()
    assert home.row()["sensor_health"] == "stale"


async def _disabled(home: House) -> None:
    await home.switch("_primary_enable", False)
    await home.recompute()


async def _coordinator_off(home: House) -> None:
    await home.switch("_coordinator_enable", False)
    await home.recompute()


INTERACTIONS = {
    # (what happens first, extra room keys, extra options, the head's mode after the turn-on)
    "pause": (_pause, {ZONE_OPENING_ENTITY: WINDOW, ZONE_OPENING_PAUSE: True, ZONE_OPENING_OPEN_DELAY: 60}, {}, "off"),
    "eco": (_eco, {}, {}, "off"),
    "standby": (_standby, {}, {
        CONF_INHIBIT_ENTITY: HOLD, CONF_INHIBIT_ACTIVE_STATE: "on", CONF_INHIBIT_ACTION: INHIBIT_ACTION_OFF,
    }, "off"),
    "stale": (_stale, {ZONE_MAX_AGE: 10, ZONE_EVIDENCE_BASIS: EVIDENCE_HA_WRITE}, {}, "off"),
    "coordinator_off": (_coordinator_off, {}, {}, "heat"),
}


@pytest.mark.parametrize("option", [True, False], ids=["option", "no_option"])
@pytest.mark.parametrize("interaction", list(INTERACTIONS))
async def test_a_wall_turn_on_during_an_interaction_is_read_as_without_the_option(
    hass: HomeAssistant, freezer: Any, interaction: str, option: bool,
) -> None:
    hass.states.async_set(WINDOW, "off")
    hass.states.async_set(HOLD, "off")
    first, keys, options, after = INTERACTIONS[interaction]
    room = {**(LEAVE if option else {}), **keys}
    home = await _parked_in(hass, freezer, "heat", rooms=(room, {}), options=options)
    await first(home)
    assert home.shows()[0] == "off"
    await _turn_on(home, "heat")
    await home.later(REFRESH_COOLDOWN + 1)
    assert home.shows()[0] == after
    assert "heat" not in _modes(home.sent())
    if option:
        assert home.row()["left_alone"] is None


# -- review 17: a turn-on made during eco/away or a standby hold is not taken when it ends ------
# docs/FEATURES.md, "Not adopted": a change made at the head during Eco idle or a standby hold
# "isn't adopted when it ends either". The test above forces a compute while the exit still
# holds. These end the exit first, with timers only in between: a press at the head asks for no
# compute, so the first plan after the press is made with the exit over.

def _hold(action: str) -> dict[str, Any]:
    return {CONF_INHIBIT_ENTITY: HOLD, CONF_INHIBIT_ACTIVE_STATE: "on", CONF_INHIBIT_ACTION: action}


# Each exit: its options, the park it makes of a head in heat, and why its row says it parks.
EXITS = {
    "eco": ({}, "off", "eco"),
    "standby_off": (_hold(INHIBIT_ACTION_OFF), "off", "not_driving"),
    "standby_fan_only": (_hold(INHIBIT_ACTION_FAN_ONLY), "fan_only", "not_driving"),
    "standby_eco": (_hold(INHIBIT_ACTION_ECO), "off", "eco"),
}


async def _exit(home: House, name: str, on: bool) -> None:
    """Eco/away, or the standby hold, begins or ends. No compute is forced."""
    if name == "eco":
        await home.switch("_eco_idle", on)
    else:
        home.hass.states.async_set(HOLD, "on" if on else "off")
        await home.hass.async_block_till_done()


async def _in_exit(hass: HomeAssistant, freezer: Any, name: str, **kwargs: Any) -> House:
    """Room 0 left on in heat, then ``name`` for a minute: its head is parked for it."""
    hass.states.async_set(HOLD, "off")
    options, parked, reason = EXITS[name]
    home = await house(hass, freezer, options=options, **kwargs)
    await home.left_on("heat")
    await _later(home, 30)
    await _exit(home, name, True)
    await _later(home, 60)
    assert home.shows()[0] == parked
    assert _status(home) == (None, "parked", reason)
    home.forget()
    return home


async def _press(home: House, mode: str) -> None:
    home.heads[0].person(mode=mode)
    await home.hass.async_block_till_done()


async def _stays_parked(home: House, mode: str = "heat") -> None:
    """No park was refused, and the head stays out of ``mode`` until the room's next run ends."""
    assert home.coord.never_off.refused == 0
    assert _status(home) == (None, "parked", "waiting_for_run")
    await _later(home, 300)
    assert home.shows()[0] != mode
    assert home.coord.never_off.refused == 0
    await _parked_until_next_run(home, mode)


@pytest.mark.parametrize("gap", [0, 3, 20, 120])
@pytest.mark.parametrize("name", list(EXITS))
async def test_a_turn_on_during_eco_or_a_standby_hold_is_parked_when_it_ends_before_a_compute(
    hass: HomeAssistant, freezer: Any, name: str, gap: int,
) -> None:
    """Review 17, finding 1 (its sequences E and S). The plan made when the exit ends parks the
    head, as documented, and the park goes out: the turn-on was declined when it was made."""
    home = await _in_exit(hass, freezer, name)
    computed = home.coord.data
    await _press(home, "heat")
    await _later(home, gap)
    assert home.coord.data is computed  # no compute saw the head on
    assert home.shows()[0] == "heat"
    await _exit(home, name, False)
    await _later(home, REFRESH_COOLDOWN + 1)
    assert _modes(home.sent()) == ["off"]
    assert home.shows()[0] == "off"
    await _stays_parked(home)


@pytest.mark.parametrize("name", list(EXITS))
async def test_a_turn_on_during_eco_or_a_standby_hold_is_parked_again_by_a_compute_during_it(
    hass: HomeAssistant, freezer: Any, name: str,
) -> None:
    """The control: room 2 reports a new value, still at its target, between the press and the
    end of the exit. That compute parks the head again while the exit holds, and its end sends
    the head nothing more."""
    home = await _in_exit(hass, freezer, name)
    await _press(home, "heat")
    await set_room(hass, SENSORS[1], TARGET + 0.1)
    await _later(home, REFRESH_COOLDOWN + 1)
    assert home.shows()[0] == EXITS[name][1]
    assert _modes(home.sent()) == [EXITS[name][1]]
    home.forget()
    await _exit(home, name, False)
    await _later(home, REFRESH_COOLDOWN + 1)
    assert "heat" not in _modes(home.sent())
    assert home.shows()[0] != "heat"
    await _stays_parked(home)


@pytest.mark.parametrize("gap", [0, 20])
@pytest.mark.parametrize("name", list(EXITS))
async def test_a_cool_press_during_eco_or_a_standby_hold_is_parked_for_the_other_mode_when_it_ends(
    hass: HomeAssistant, freezer: Any, name: str, gap: int,
) -> None:
    """The control: the house is in heat, so a head put in cool is parked whenever a plan is
    next made, with or without the exit."""
    home = await _in_exit(hass, freezer, name)
    await _press(home, "cool")
    await _later(home, gap)
    assert home.shows()[0] == "cool"
    await _exit(home, name, False)
    await _later(home, REFRESH_COOLDOWN + 1)
    assert _modes(home.sent()) == ["fan_only"]  # a cool head's park: it dries its coil, then off
    assert home.coord.data.state == "heat"
    await _stays_parked(home, "cool")


@pytest.mark.parametrize("gap", [0, 3])
@pytest.mark.parametrize("name", list(EXITS))
async def test_a_cool_press_during_eco_or_a_standby_hold_is_not_taken_by_a_switch_as_it_ends(
    hass: HomeAssistant, freezer: Any, name: str, gap: int,
) -> None:
    """Review 17, finding 2, in the other exits. Room 2 turns hot after the press and the exit
    ends before any compute, so the first plan decides the switch to cool with the head already
    in cool. The press was made during the exit: the switch does not take it, and it is parked."""
    home = await _in_exit(hass, freezer, name)
    await home.coord.async_request_refresh()  # starts the cooldown
    await hass.async_block_till_done()
    computed = home.coord.data
    await _press(home, "cool")
    await set_room(hass, SENSORS[1], HOT)
    await _later(home, gap)
    assert home.coord.data is computed  # no compute saw the press or room 2
    await _exit(home, name, False)
    await _later(home, REFRESH_COOLDOWN + 1)
    assert home.coord.data.state == "cool"
    assert _modes(home.sent()) == ["fan_only"]
    assert home.shows()[0] == "fan_only"
    await _stays_parked(home, "cool")


@pytest.mark.parametrize("press", ["heat", "cool"])
@pytest.mark.parametrize("gap", [0, 20])
async def test_a_turn_on_through_a_door_window_pause_is_parked_when_it_closes(
    hass: HomeAssistant, freezer: Any, press: str, gap: int,
) -> None:
    """The control: a door/window pause as the exit. The turn-on takes the paused room over, the
    plan parks the head at once, and closing the opening leaves it parked."""
    hass.states.async_set(WINDOW, "off")
    home = await house(hass, freezer, rooms=(
        {**LEAVE, ZONE_OPENING_ENTITY: WINDOW, ZONE_OPENING_PAUSE: True, ZONE_OPENING_OPEN_DELAY: 60}, {},
    ))
    await home.left_on("heat")
    await _later(home, 30)
    hass.states.async_set(WINDOW, "on")
    await hass.async_block_till_done()
    await _later(home, 90)
    assert home.shows()[0] == "off"
    assert _status(home) == (None, "parked", "paused")
    home.forget()
    await _press(home, press)
    await _later(home, gap)
    hass.states.async_set(WINDOW, "off")
    await hass.async_block_till_done()
    await _later(home, REFRESH_COOLDOWN + 1)
    assert _modes(home.sent()) == ["off" if press == "heat" else "fan_only"]
    await _stays_parked(home, press)


@pytest.mark.parametrize("start", ["left", "parked"])
async def test_a_turn_on_through_a_door_window_pause_is_not_taken_by_a_switch_inside_one_cooldown(
    hass: HomeAssistant, freezer: Any, start: str,
) -> None:
    """A cool press takes the paused room over while the refresh cooldown runs, and room 2 turns
    the house to cool before the next compute. That plan is the first to see the press and
    decides the switch itself. The head was turned on during the pause, so it is no parked head a
    person turned on: it parks, as with no switch and as on f14c60b (the reviewed head of round
    17 left it on in cool)."""
    hass.states.async_set(WINDOW, "off")
    home = await house(hass, freezer, rooms=(
        {**LEAVE, ZONE_OPENING_ENTITY: WINDOW, ZONE_OPENING_PAUSE: True, ZONE_OPENING_OPEN_DELAY: 30}, {},
    ))
    if start == "left":
        await home.left_on("heat")
    else:
        await home.room(1, COLD)
        await _later(home, 30)
        await home.room(1, TARGET)
    await _later(home, 60)
    hass.states.async_set(WINDOW, "on")
    await hass.async_block_till_done()
    await _later(home, 91)
    assert home.shows()[0] == "off"
    assert _status(home) == (None, "parked", "paused")
    await home.coord.async_request_refresh()  # starts the cooldown
    await hass.async_block_till_done()
    computed = home.coord.data
    home.forget()
    await _press(home, "cool")
    await set_room(hass, SENSORS[1], HOT)
    await hass.async_block_till_done()
    assert home.coord.data is computed  # no compute has seen the press or room 2's reading
    await _later(home, REFRESH_COOLDOWN + 1)
    assert home.coord.data.state == "cool"
    assert _modes(home.sent()) == ["fan_only"]  # a cool head's park: it dries its coil, then off
    assert _status(home) == (None, "parked", "waiting_for_run")
    assert home.coord.never_off.refused == 0
    hass.states.async_set(WINDOW, "off")
    await hass.async_block_till_done()
    await _later(home, 300)
    assert home.shows()[0] != "cool"
    await _parked_until_next_run(home, "cool")


async def _parked_at_target(hass: HomeAssistant, freezer: Any, **kwargs: Any) -> House:
    """Room 0 at its target with its head parked off, the house in heat after room 1's run, and
    Home Assistant's refresh cooldown just started: what follows inside it meets no compute."""
    hass.states.async_set(HOLD, "off")
    home = await _parked_in(hass, freezer, "heat", **kwargs)
    await _later(home, 30)
    await home.room(1, TARGET)
    await _later(home, 60)
    assert home.shows()[0] == "off"
    assert _status(home) == (None, "parked", "waiting_for_run")
    await home.coord.async_request_refresh()
    await hass.async_block_till_done()
    home.forget()
    return home


PACKED = {
    "eco": ({}, "_eco_idle", True),
    "standby": (_hold(INHIBIT_ACTION_OFF), None, True),
    "coordinator": ({}, "_coordinator_enable", False),
}


@pytest.mark.parametrize("turned", [False, True], ids=["heat", "cool-and-room-2-hot"])
@pytest.mark.parametrize("name", list(PACKED))
async def test_a_turn_on_inside_an_exit_no_compute_saw_is_parked(
    hass: HomeAssistant, freezer: Any, name: str, turned: bool,
) -> None:
    """The exit begins, a person turns the parked head on and the exit ends, all inside one
    refresh cooldown, so no plan was made with the exit on. The turn-on was still made during
    it: the head is parked, in the shared mode and across a switch room 2 asks for meanwhile."""
    options, switch, on = PACKED[name]
    home = await _parked_at_target(hass, freezer, options=options)
    computed = home.coord.data

    async def flip(begin: bool) -> None:
        if switch is None:
            await _exit(home, "standby_off", begin)
        else:
            await home.switch(switch, on if begin else not on)

    await flip(True)
    await _later(home, 1)
    await _press(home, "cool" if turned else "heat")
    await _later(home, 1)
    if turned:
        await set_room(hass, SENSORS[1], HOT)
    await _later(home, 1)
    await flip(False)
    assert home.coord.data is computed  # no compute saw the exit
    await _later(home, REFRESH_COOLDOWN + 1)
    assert home.coord.data.state == ("cool" if turned else "heat")
    assert _modes(home.sent()) == ["fan_only" if turned else "off"]
    await _stays_parked(home, "cool" if turned else "heat")


@pytest.mark.parametrize(("into", "held"), [(1, 6), (3, 2), (3, 6)])
async def test_a_turn_on_whose_adopt_hold_ends_during_eco_is_parked_when_eco_ends(
    hass: HomeAssistant, freezer: Any, into: int, held: int,
) -> None:
    """A person turns the parked head on, eco/away begins inside the 5 s adopt hold and is still
    on when the hold ends, so nothing is adopted. Eco ends before any compute: the head is
    parked, as a turn-on made during eco is."""
    home = await _parked_at_target(hass, freezer)
    await _press(home, "heat")
    await _later(home, into)
    await home.switch("_eco_idle", True)
    await _later(home, held)
    assert home.shows()[0] == "heat"
    await home.switch("_eco_idle", False)
    await _later(home, REFRESH_COOLDOWN + 1)
    assert _modes(home.sent()) == ["off"]
    await _stays_parked(home)


async def test_a_turn_on_whose_adopt_hold_outlasts_eco_is_adopted(hass: HomeAssistant, freezer: Any) -> None:
    """The negative: eco/away begins and ends inside the adopt hold. The hold's end judges the
    turn-on with eco over, and the head is left on."""
    home = await _parked_at_target(hass, freezer)
    await _press(home, "heat")
    await _later(home, 1)
    await home.switch("_eco_idle", True)
    await _later(home, 2)
    await home.switch("_eco_idle", False)
    await _later(home, REFRESH_COOLDOWN + 1)
    assert home.sent() == []
    assert home.shows()[0] == "heat"
    assert _status(home) == ("heat", "left_alone", None)
    assert home.coord.never_off.refused == 0


# -- review 18: a turn-on is judged from the room as it reads then, not from the last plan ------
# A press at the head asks for no compute, and a switch asks for one that the refresh cooldown
# can hold back for 10 s. So the newest plan can be older than the room's switches when a person
# turns the head on. Judged against that plan's row, a turn-on made just after an exit ended was
# not adopted (the row was made with the exit on), and one made during a seasonal lockout, or
# leaving Dry, was neither adopted nor declined: the next plan parked the head and only the
# never-off guard stopped it.

# What ends, as ``_flip`` names it: eco/away, a fixed standby park, the Heat lockout switch.
ENDED = {"eco": {}, "standby_off": _hold(INHIBIT_ACTION_OFF), "heat_lockout": {}}


async def _flip(home: House, name: str, on: bool) -> None:
    """Eco/away, the standby hold or a seasonal lockout switch begins or ends. No compute is
    forced."""
    if name.endswith("_lockout"):
        await home.switch(f"_{name}", on)
    else:
        await _exit(home, name, on)


@pytest.mark.parametrize("after", [0, 1, 4])
@pytest.mark.parametrize("cooldown", [True, False], ids=["in_a_cooldown", "no_cooldown"])
@pytest.mark.parametrize("name", list(ENDED))
async def test_a_turn_on_just_after_an_exit_ends_is_left_on_whenever_the_next_compute_comes(
    hass: HomeAssistant, freezer: Any, name: str, cooldown: bool, after: int,
) -> None:
    """Review 18, finding 1. Room 2 reports a new value, still at its target, 4 s before the exit
    ends: the compute the end asks for waits out the refresh cooldown, and the person turns the
    head on before it. The exit is over when they do, so the head is left on, as it is with no
    cooldown running (the control), where the compute runs as the exit ends."""
    hass.states.async_set(HOLD, "off")
    home = await house(hass, freezer, options=ENDED[name])
    await home.left_on("heat")
    await _later(home, 30)
    await _flip(home, name, True)
    await _later(home, 300)
    assert home.shows()[0] == "off"
    if cooldown:
        await set_room(hass, SENSORS[1], TARGET + 0.1)
        await _later(home, 4)
    computed = home.coord.data
    await _flip(home, name, False)
    await _later(home, after)
    # In a cooldown the newest plan is still the one made with the exit on.
    assert (home.coord.data is computed) is cooldown
    home.forget()
    await _press(home, "heat")
    await _later(home, REFRESH_COOLDOWN + ADOPT_DELAY + 1)
    assert home.sent() == []
    assert home.shows()[0] == "heat"
    assert _status(home) == ("heat", "left_alone", None)
    assert home.coord.never_off.refused == 0
    await _later(home, 600)
    assert home.sent() == []
    assert _status(home) == ("heat", "left_alone", None)
    assert home.coord.never_off.refused == 0


async def _locked_out(hass: HomeAssistant, freezer: Any, mode: str) -> tuple[House, str]:
    """Room 0 left on in ``mode``, then that mode's lockout switch for a minute: its head is
    parked for it. Returns the house and the park a head in ``mode`` gets."""
    home = await house(hass, freezer)
    await home.left_on(mode)
    await _later(home, 30)
    await _flip(home, f"{mode}_lockout", True)
    await _later(home, 60)
    parked = "off" if mode == "heat" else "fan_only"  # a cool head dries its coil, then off
    assert home.shows()[0] == parked
    assert _status(home) == (None, "parked", "lockout")
    home.forget()
    return home, parked


@pytest.mark.parametrize("gap", [0, 3, 20, 120])
@pytest.mark.parametrize("mode", ["heat", "cool"])
async def test_a_turn_on_during_a_seasonal_lockout_is_parked_when_it_ends_before_a_compute(
    hass: HomeAssistant, freezer: Any, mode: str, gap: int,
) -> None:
    """Review 18, finding 2. The usual parks apply to a head turned on in a seasonal lockout of
    its mode (docs/FEATURES.md), so the turn-on is declined when it is made. The lockout ends
    with timers only in between: the plan made then parks the head, and the park goes out."""
    home, parked = await _locked_out(hass, freezer, mode)
    computed = home.coord.data
    await _press(home, mode)
    await _later(home, gap)
    assert home.coord.data is computed  # no compute saw the head on
    assert home.shows()[0] == mode
    await _flip(home, f"{mode}_lockout", False)
    await _later(home, REFRESH_COOLDOWN + 1)
    assert _modes(home.sent()) == [parked]
    assert home.shows()[0] == parked
    await _stays_parked(home, mode)


@pytest.mark.parametrize("mode", ["heat", "cool"])
async def test_a_turn_on_during_a_seasonal_lockout_is_parked_again_by_a_compute_during_it(
    hass: HomeAssistant, freezer: Any, mode: str,
) -> None:
    """The control: room 2 reports a new value, still at its target, between the press and the
    lockout's end. That compute parks the head again while the lockout holds, and its end sends
    the head nothing more. The outcome is the same with or without that compute."""
    home, parked = await _locked_out(hass, freezer, mode)
    await _press(home, mode)
    await set_room(hass, SENSORS[1], TARGET + 0.1)
    await _later(home, REFRESH_COOLDOWN + 1)
    assert _modes(home.sent()) == [parked]
    assert home.shows()[0] == parked
    home.forget()
    await _flip(home, f"{mode}_lockout", False)
    await _later(home, REFRESH_COOLDOWN + 1)
    assert mode not in _modes(home.sent())
    assert home.shows()[0] != mode
    await _stays_parked(home, mode)


@pytest.mark.parametrize("mode", ["heat", "cool"])
async def test_a_turn_on_whose_adopt_hold_ends_in_a_seasonal_lockout_is_parked_when_it_ends(
    hass: HomeAssistant, freezer: Any, mode: str,
) -> None:
    """The lockout begins inside the 5 s adopt hold of a turn-on and is still on when the hold
    ends, so the head is not left on; the lockout ends before any compute. The head is parked,
    as one turned on during the lockout is."""
    home = await _parked_in(hass, freezer, mode)
    await _later(home, 30)
    await home.room(1, TARGET)
    await _later(home, 60)
    await home.coord.async_request_refresh()  # starts the cooldown
    await hass.async_block_till_done()
    home.forget()
    await _press(home, mode)
    await _later(home, 1)
    await _flip(home, f"{mode}_lockout", True)
    await _later(home, 6)
    assert home.shows()[0] == mode
    await _flip(home, f"{mode}_lockout", False)
    await _later(home, REFRESH_COOLDOWN + 1)
    assert _modes(home.sent()) == ["off" if mode == "heat" else "fan_only"]
    await _stays_parked(home, mode)


async def _in_dry(hass: HomeAssistant, freezer: Any, via: str) -> House:
    """Room 0, with Allow Dry mode, left on in cool; then a person puts its head in Dry, at the
    head or on the room's thermostat, and the room holds it."""
    home = await house(hass, freezer, rooms=({**LEAVE, ZONE_ALLOW_DRY: True}, {}))
    await home.left_on("cool")
    await _later(home, 30)
    if via == "head":
        await _press(home, "dry")
    else:
        await hass.services.async_call(
            "climate", "set_hvac_mode", {"entity_id": home.eid("_primary_thermostat"), "hvac_mode": "dry"},
            blocking=True,
        )
        await hass.async_block_till_done()
    await _later(home, 30)
    assert home.shows()[0] == "dry"
    assert _status(home) == (None, "parked", "dry")
    assert home.row()["dry"] == "held"
    home.forget()
    return home


@pytest.mark.parametrize("computed", [False, True], ids=["timers_only", "a_compute_after"])
@pytest.mark.parametrize("via", ["head", "thermostat"])
async def test_leaving_dry_for_cool_at_the_head_dries_the_coil(
    hass: HomeAssistant, freezer: Any, via: str, computed: bool,
) -> None:
    """Review 18, finding 3. docs/FEATURES.md, "Leaving Dry dries the coil": the head is parked
    after Dry, in a room with the option too ("a head someone puts in Dry" still parks it). A
    cool press at the head that leaves Dry is no turn-on of a parked head, so it is declined:
    the plan parks the head in fan_only for the coil-drying time, and the park goes out."""
    home = await _in_dry(hass, freezer, via)
    await _press(home, "cool")
    if computed:
        await home.recompute()
    await _later(home, REFRESH_COOLDOWN + ADOPT_DELAY + 1)
    assert _modes(home.sent()) == ["fan_only"]
    assert home.shows()[0] == "fan_only"
    assert home.coord.never_off.refused == 0
    assert _status(home) == (None, "parked", "waiting_for_run")
    await _later(home, COIL_DRY + 60)
    assert home.shows()[0] == "off"
    assert "cool" not in _modes(home.sent())
    assert home.coord.never_off.refused == 0
    assert _status(home) == (None, "parked", "waiting_for_run")


@pytest.mark.parametrize("via", ["head", "thermostat"])
async def test_leaving_dry_for_cool_with_a_new_setpoint_is_read_by_the_target_write_as_before(
    hass: HomeAssistant, freezer: Any, via: str,
) -> None:
    """The control: a setpoint pressed with the cool is adopted as the room's target, and a
    target write makes the plan read the head again, as it always has (a target write forgets
    the room's run, ``planner.left_alone``): it finds the head on in cool with the room at its
    target and leaves it on. Nothing is parked and nothing is refused, on this change and
    before it."""
    home = await _in_dry(hass, freezer, via)
    home.heads[0].person(mode="cool", setpoint=TARGET + 0.5)
    await hass.async_block_till_done()
    await _later(home, REFRESH_COOLDOWN + ADOPT_DELAY + 1)
    assert home.sent() == []
    assert home.row()["target"] == TARGET + 0.5
    assert _status(home) == ("cool", "left_alone", None)
    assert home.coord.never_off.refused == 0


async def test_a_head_put_in_dry_and_back_in_cool_before_any_compute_stays_left_on(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """The negative: no plan was made with the room in Dry, so the plan still leaves the head on
    in cool by its own memory, and a head back in cool is left on. Nothing is parked and
    nothing is refused."""
    home = await house(hass, freezer, rooms=({**LEAVE, ZONE_ALLOW_DRY: True}, {}))
    await home.left_on("cool")
    await _later(home, 30)
    await home.coord.async_request_refresh()  # starts the cooldown
    await hass.async_block_till_done()
    computed = home.coord.data
    home.forget()
    await _press(home, "dry")
    await _later(home, 2)
    await _press(home, "cool")
    assert home.coord.data is computed
    await _later(home, REFRESH_COOLDOWN + ADOPT_DELAY + 1)
    assert home.sent() == []
    assert _status(home) == ("cool", "left_alone", None)
    assert home.coord.never_off.refused == 0


async def test_a_turn_on_while_the_room_waits_for_the_other_mode_is_parked_when_the_wait_ends(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """The same gap with no switch in it. The house heats for room 2, and room 0 reads warm
    enough to call for cool: it waits. A person turns its parked head on in heat. The usual
    parks apply while the room waits for the other mode (docs/FEATURES.md), so the turn-on is
    declined. The room is back at its target before the next compute, whose plan parks the
    head; the park goes out."""
    home = await house(hass, freezer, options=HOLD_OPTIONS)
    await home.room(1, COLD)
    assert home.coord.data.state == "heat"
    await home.room(0, HOT)
    assert home.row()["demand"] == "cool"
    assert home.shows()[0] == "off"
    await _later(home, 30)
    await home.coord.async_request_refresh()  # starts the cooldown
    await hass.async_block_till_done()
    computed = home.coord.data
    home.forget()
    await _press(home, "heat")
    await _later(home, 2)
    await set_room(hass, SENSORS[0], TARGET)
    await hass.async_block_till_done()
    assert home.coord.data is computed  # no compute saw the head on while the room waited
    await _later(home, REFRESH_COOLDOWN + 1)
    assert home.coord.data.state == "heat"
    assert _modes(home.sent()) == ["off"]
    assert home.coord.never_off.refused == 0
    assert _status(home) == (None, "parked", "waiting_for_run")


@pytest.mark.parametrize("option", [True, False], ids=["option", "no_option"])
async def test_a_wall_turn_on_in_a_disabled_room_enables_it_and_reads_its_head(
    hass: HomeAssistant, freezer: Any, option: bool,
) -> None:
    """A person disables the room (its head parks off), then turns the head on in heat at the
    wall; with Accept changes on, that enables the room. The enable reads the head again (#198):
    with the option, the room at its target and the head on in the shared mode with no run, the
    head is left on, as for any parked head turned on at the wall. Without the option the room
    parks it off as before. Either way MXZ itself sends no heat. (Before #198 the option made no
    difference here: the enable decided afresh without reading the head.)"""
    room = LEAVE if option else {}
    home = await _parked_in(hass, freezer, "heat", rooms=(room, {}))
    await _disabled(home)
    assert home.shows()[0] == "off"
    await _turn_on(home, "heat")
    await home.later(REFRESH_COOLDOWN + 1)
    assert hass.states.get(home.eid("_primary_enable")).state == "on"
    assert "heat" not in _modes(home.sent())
    if option:
        assert home.shows()[0] == "heat"
        assert _status(home) == ("heat", "left_alone", None)
    else:
        assert home.shows()[0] == "off"
        assert "off" in _modes(home.sent())


# -- PR 5 on a CN105 in a °F home: the turn-on is adopted through the room's own step ----------
# (Added Nov 30: room target steps follow the head's grid, #179.) A CN105 holds 0.5 °C steps; its
# room takes 0.5 °F targets. A person turns it on at 22.5 °C, which Home Assistant shows as 72.5.

async def _cn105_turned_on_at_72_5(hass: HomeAssistant, freezer: Any, target: float) -> Any:
    from tests.test_parked_setpoint import HELD, _house

    home = await _house(hass, freezer, head=LeftOnHead("a"), room=LEAVE, temps=(72.0, 65.0))
    await _set_target(hass, home.eid("_primary_target"), target)
    await home.recompute()
    assert home.shows()[0] == "off"
    assert home.coord.data.state == "heat"
    home.calls.clear()
    home.head.person(mode="heat", setpoint=22.5)
    await hass.async_block_till_done()
    await home.later(HELD)
    await home.recompute()
    return home


@pytest.mark.parametrize("target", [72.5, 71.5], ids=["target_already_72_5", "target_71_5"])
async def test_a_cn105_turned_on_at_the_wall_at_72_5_stays_on_and_is_not_moved(
    hass: HomeAssistant, freezer: Any, target: float,
) -> None:
    home = await _cn105_turned_on_at_72_5(hass, freezer, target)
    assert home.shows() == ("heat", 72.5)
    assert home.head._attr_native_target_temperature == 22.5
    row = home.row()
    assert row["target"] == 72.5
    # The source is the head's only when the press changed the target (Ask 3).
    assert row["target_source"] == ("home_assistant" if target == 72.5 else "head")
    assert (row["left_alone"], row["leave_alone_status"]) == ("heat", "left_alone")
    for _ in range(3):
        await home.recompute()
    # Nothing moves its setpoint (to 73 or anywhere) and nothing parks it.
    assert [data for service, data in home.sent() if service == "set_temperature"] == []
    assert _modes(home.sent()) == []
    assert home.shows() == ("heat", 72.5)


# -- PR 5: a turn-on after MXZ last wrote that mode to the head ----------------------------------
# MXZ's mode memory keeps the last mode it wrote to the head until the head shows a later write
# of MXZ's. A person's change MXZ neither adopts nor answers (a kept fan_only, an off while
# Coordinator enable is off) leaves the memory on that mode, so the person's turn-on back into it
# is still a person's: the room is left alone, as from a parked start (review of PR 5, finding 1).

async def test_heat_turned_on_at_a_kept_fan_only_after_a_run_stays_on(
    hass: HomeAssistant, freezer: Any,
) -> None:
    home = await house(hass, freezer)
    await home.left_on("heat")
    assert _status(home) == ("heat", "left_alone", None)
    await _turn_on(home, "fan_only")
    assert home.row()["kept_fan_only"] is True
    assert home.sent() == []
    await _turn_on(home, "heat")
    assert home.shows() == ("heat", TARGET, "auto")
    assert home.sent() == []
    assert _status(home) == ("heat", "left_alone", None)
    await home.later(COIL_DRY + 60)
    await home.recompute()
    assert home.sent() == []
    assert _status(home) == ("heat", "left_alone", None)


async def test_a_head_turned_off_while_the_coordinator_was_off_and_on_again_stays_on(
    hass: HomeAssistant, freezer: Any,
) -> None:
    home = await house(hass, freezer)
    await home.left_on("heat")
    await home.room(1, COLD)
    assert home.coord.data.state == "heat"
    await _coordinator_off(home)
    # Someone turns it off while MXZ is switched off; MXZ sends nothing when it is back.
    await _turn_on(home, "off")
    await home.later(60)
    await home.switch("_coordinator_enable", True)
    await home.recompute()
    await home.later(60)
    await home.recompute()
    assert home.shows()[0] == "off"
    assert home.coord.data.state == "heat"
    assert hass.states.get(home.eid("_primary_enable")).state == "on"
    await _turn_on(home, "heat")
    assert home.shows() == ("heat", TARGET, "auto")
    assert home.sent() == []
    assert _status(home) == ("heat", "left_alone", None)


async def test_a_head_mxz_parked_after_a_run_turned_on_again_stays_on(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """MXZ parks the head (eco here), so its last write is off: a turn-on in heat is a person's."""
    home = await house(hass, freezer)
    await home.left_on("heat")
    await _eco(home)
    await home.later(30)
    assert home.shows()[0] == "off"
    await home.switch("_eco_idle", False)
    await home.recompute()
    await home.room(1, COLD)
    assert home.coord.data.state == "heat"
    assert home.shows()[0] == "off"
    await _turn_on(home, "heat")
    assert home.shows() == ("heat", TARGET, "auto")
    assert _modes(home.sent()) == []
    assert _status(home) == ("heat", "left_alone", None)


async def test_a_turn_on_from_a_fan_only_park_at_another_setpoint_is_sent_the_target(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """A fan_only park sends no setpoint, so the head keeps the one it had. Turned on there, it
    stays on in the mode, and the room's target, which did not change, is sent to it once."""
    home = await house(hass, freezer, options={CONF_IDLE_ACTION: IDLE_ACTION_FAN_ONLY})
    await home.room(1, COLD)
    assert home.coord.data.state == "heat"
    assert home.shows()[0] == "fan_only"
    assert home.shows()[1] != TARGET
    assert home.row()["target"] == TARGET
    await _turn_on(home, "heat")
    assert home.shows()[:2] == ("heat", TARGET)
    assert _status(home) == ("heat", "left_alone", None)
    assert [data for service, data in home.sent() if service == "set_temperature"] == [
        {"hvac_mode": "heat", "temperature": TARGET},
    ]
    for _ in range(3):
        await home.recompute()
    assert len([1 for service, _ in home.sent() if service == "set_temperature"]) == 1


async def test_an_overrun_survives_a_second_compute_before_delivery(hass: HomeAssistant, freezer: Any) -> None:
    home = await house(hass, freezer, rooms=({**LEAVE, ZONE_DRIFT_WARMER_BY: 2.0}, {}))
    await home.left_on("heat")
    home.heads[0].run(True)
    await home.later(SETTLE)
    await home.room(0, TARGET + 1.0)
    home.forget()
    cid = home.heads[0].entity_id
    async with home.coord.deliveries._locks[cid]:
        freezer.tick(LEAVE_ALONE_OVERRUN_SECONDS + 1)
        await home.coord.async_refresh()
        assert _status(home) == (None, "parked", "overrun")
        assert home.coord.deliveries.current(cid).act == "off"
        await home.coord.async_refresh()
        assert not home.sent()
        assert _status(home) == (None, "parked", "overrun")
        assert home.coord.heads.leave_alone_attributes(cid)["leave_alone"]["trips"] == 1
    await hass.async_block_till_done()
    assert _modes(home.sent()) == ["off"]
    assert home.shows()[0] == "off"
    assert home.coord.never_off.refused == 0
