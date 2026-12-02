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
    INHIBIT_ACTION_ECO,
    INHIBIT_ACTION_FAN_ONLY,
    INHIBIT_ACTION_OFF,
    LEAVE_ALONE_OVERRUN_SECONDS,
    OFF_WHILE_ENABLED_DELAY,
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
from tests.cloud_heads import COMFORT, ESPHOME, SENSORS, past_startup, set_room
from tests.flow_pages import open_options_page, prefilled, submit
from tests.left_on import COLD, HOT, LEAVE, TARGET, House, LeftOnHead, house
from tests.test_drive import MockHead, _set_target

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
    assert _status(home) == (None, "parked", None)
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
    assert _status(home) == (None, "parked", None)
    await home.room(1, TARGET)
    await _parked_until_next_run(home, "cool")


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
    assert home.coord.mode_hold_remaining() == 0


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
    assert "leave_alone" not in home.entry.data["zones"][0]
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
    # echo (FanEcho.own), for any head, as it does without the option.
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
    assert _status(home, 1) == (None, "parked", None)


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
    assert _status(home) == (None, "parked", None)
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
    assert _status(home) == (None, "parked", None)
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
    assert _status(home) == (None, "parked", None)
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
    assert _status(home) == (None, "parked", None)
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
