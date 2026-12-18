"""The parked-head setpoint (Discussion #166, Ask 2) without Home Assistant.

Three pure parts, each tested on its own rule:

* ``planner.head_command`` says which parked heads get the room's target and which edge: a
  head parked ``off`` in an enabled room whose engage is not ``off``, outside a floor run, eco,
  a standby hold and an Allow Dry park. A single-target room's target is both edges; a
  dual-setpoint room's is Heat to in heat and Cool to in cool.
* ``grid.parked_setpoint_call`` is the one call such a head is sent: a bare
  ``set_temperature`` with the target held to the head's band, only to a single-setpoint head
  that shows ``off`` and a numeric setpoint, and nothing once it holds the target on its grid.
* ``parked_setpoint.ParkedSetpointGuard`` stops the writes at a head that refuses one, wakes
  from one or never shows one, and never lets a write repeat while the last one is unshown.
  What a person can also do (turn the head on soon after a write it showed, or leave it at the
  setpoint it had before the write) is the person's the first time in a run and stops the head
  the second time; a run while the room wants no setpoint of the head is its person's.

Each expectation is the rule stated here, worked out by hand, not read from the code. Every
head, room and value is invented.
"""

from __future__ import annotations

from typing import Any

import pytest

from custom_components.mxz_coordinator import grid as grid_module
from custom_components.mxz_coordinator.const import (
    ENGAGE_SATISFIED,
    MODE_COOL,
    MODE_DRY,
    MODE_FAN_ONLY,
    MODE_HEAT,
    MODE_OFF,
)
from custom_components.mxz_coordinator.grid import Call, Grid, parked_setpoint_call
from custom_components.mxz_coordinator.head_writes import (
    writes_expired,
    writes_outstanding,
)
from custom_components.mxz_coordinator.logic import HeadWriteMemory
from custom_components.mxz_coordinator.parked_setpoint import (
    ECHO_TIMEOUT,
    WAKE_WINDOW,
    ParkedSetpointGuard,
)
from custom_components.mxz_coordinator.planner import (
    SetpointSettings,
    head_command,
    no_parked_setpoint,
    wants_no_setpoint,
)
from tests.clocks import time_approx

SETTINGS = SetpointSettings(
    clamp_min=50.0, clamp_max=90.0, band=2.0, step=1.0,
    eco_cool_max=78.0, eco_heat_min=50.0,
)

# ClimateEntityFeature: TARGET_TEMPERATURE 1, TARGET_TEMPERATURE_RANGE 2, FAN_MODE 8,
# TURN_OFF 128, TURN_ON 256. Written out so the oracle does not read MXZ's constants.
SINGLE = 1 | 8 | 128 | 256
RANGE = 1 | 2 | 8 | 128 | 256
RANGE_ONLY = 2 | 8 | 128 | 256
NO_SETPOINT = 8 | 128 | 256

HEAD_A = "climate.invented_a"
HEAD_B = "climate.invented_b"


def _command(**changes: Any) -> Any:
    """A satisfied, enabled single-target room at 70 in a heat house, parked off."""
    args: dict[str, Any] = {
        "engage": ENGAGE_SATISFIED, "floor_run": None, "temp": 70.0, "enabled": True,
        "mode": MODE_HEAT, "idle": MODE_OFF, "eco": False, "target": 70.0, "drift": (1.0, 1.0),
        "heat_target": 70.0, "cool_target": 70.0, "taken": None, "settings": SETTINGS,
    }
    args.update(changes)
    return head_command(**args)


# ---------------------------------------------------------------------------
# planner.head_command: which parked heads get a target, and which edge
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mode", [MODE_HEAT, MODE_COOL])
def test_a_satisfied_room_parked_off_gets_its_target(mode: str) -> None:
    command = _command(mode=mode)
    assert (command.mode, command.parked_target) == (MODE_OFF, 70.0)


@pytest.mark.parametrize(("mode", "engage"), [(MODE_HEAT, MODE_COOL), (MODE_COOL, MODE_HEAT)])
def test_a_standoff_loser_parked_off_gets_its_target(mode: str, engage: str) -> None:
    """A room that wants the other mode is parked at its idle action; its head still shows the target."""
    command = _command(mode=mode, engage=engage)
    assert (command.mode, command.parked_target) == (MODE_OFF, 70.0)


@pytest.mark.parametrize(("mode", "edge"), [(MODE_HEAT, 66.0), (MODE_COOL, 76.0)])
def test_a_dual_setpoint_room_gets_the_edge_of_the_shared_mode(mode: str, edge: float) -> None:
    """Heat to while the house heats, Cool to while it cools, as a running head gets it."""
    command = _command(mode=mode, heat_target=66.0, cool_target=76.0)
    assert command.parked_target == edge


def test_the_target_is_held_to_the_clamp_band() -> None:
    assert _command(target=95.0, heat_target=95.0, cool_target=95.0).parked_target == 90.0


@pytest.mark.parametrize(
    "changes",
    [
        pytest.param({"idle": MODE_FAN_ONLY}, id="parked_in_fan_only"),
        pytest.param({"engage": MODE_HEAT}, id="running_heat"),
        pytest.param({"engage": MODE_COOL, "mode": MODE_COOL}, id="running_cool"),
        pytest.param({"enabled": False}, id="disabled_room"),
        pytest.param({"engage": MODE_OFF}, id="engage_off"),
        pytest.param({"eco": True}, id="eco"),
        pytest.param({"inhibited": True}, id="standby_hold"),
        pytest.param({"dry": True}, id="allow_dry_parked"),
        pytest.param({"floor_run": (MODE_HEAT, 55.0), "mode": MODE_COOL}, id="floor_run"),
        pytest.param({"enabled": False, "floor_run": (MODE_HEAT, 55.0)}, id="floor_disabled"),
    ],
)
def test_no_other_head_or_state_gets_a_parked_target(changes: dict[str, Any]) -> None:
    assert _command(**changes).parked_target is None


def test_the_parked_target_changes_nothing_else_of_the_command() -> None:
    """The mode, setpoints, delta and fan step are what they were before the parked target."""
    with_target = _command()
    without = _command(eco=False, dry=True)
    assert (with_target.mode, with_target.low, with_target.high, with_target.delta, with_target.fan) == (
        without.mode, without.low, without.high, without.delta, without.fan,
    )


SWITCHES = ("coordinator", "paused", "enabled", "eco", "inhibited")
# The switches as they read in a room that wants a setpoint of its head parked off.
WANTED = {"coordinator": True, "paused": False, "enabled": True, "eco": False, "inhibited": False}


def test_a_room_with_every_switch_as_set_for_a_setpoint_wants_one() -> None:
    assert wants_no_setpoint(**WANTED) is False
    assert no_parked_setpoint(enabled=True, eco=False, inhibited=False) is False


@pytest.mark.parametrize("switch", SWITCHES)
def test_any_one_switch_away_from_it_wants_no_setpoint(switch: str) -> None:
    """The Coordinator switch off, a door/window pause, the room disabled, eco or a standby
    hold, each alone: no setpoint is wanted of the head, whatever the plan."""
    assert wants_no_setpoint(**{**WANTED, switch: not WANTED[switch]}) is True


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("eco", [True, False])
@pytest.mark.parametrize("inhibited", [True, False])
def test_a_head_report_and_the_apply_read_the_rooms_switches_alike(
    enabled: bool, eco: bool, inhibited: bool,
) -> None:
    """The room's own switches that give a parked head no target in the apply are those that
    make a report of the head read as wanting no setpoint, with the Coordinator switch on and
    no pause (the gates the apply passes before a head's command)."""
    command = _command(enabled=enabled, eco=eco, inhibited=inhibited)
    report = wants_no_setpoint(
        coordinator=True, paused=False, enabled=enabled, eco=eco, inhibited=inhibited,
    )
    assert (command.parked_target is None) is report
    assert report is not (enabled and not eco and not inhibited)


# ---------------------------------------------------------------------------
# grid.parked_setpoint_call: the one call a parked head is sent
# ---------------------------------------------------------------------------

F_GRID = Grid(system_unit="°F", target_step=1.0, clamp_min=50.0, clamp_max=90.0)
# A CN105 as ESPHome presents it in a °F house: °C native, 0.5 °C steps, 16 to 31 °C.
CN105 = Grid(
    system_unit="°F", target_step=1.0, clamp_min=50.0, clamp_max=90.0,
    native=(16.0, 31.0, "°C"), native_step=0.5, native_unit="°C",
)


def _call(target: float, *, mode: str | None = MODE_OFF, grid: Grid = F_GRID, **attributes: Any) -> Call | None:
    shown: dict[str, Any] = {"supported_features": SINGLE, "temperature": 74.5, **attributes}
    return parked_setpoint_call(target, mode=mode, attributes=shown, grid=grid)


def test_an_off_single_setpoint_head_gets_a_bare_setpoint() -> None:
    """The hardware report on #166: 74.5 shown, 68 wanted, one set_temperature and no mode."""
    assert _call(68.0) == Call("set_temperature", {"temperature": 68.0})


def test_a_head_that_holds_the_target_gets_nothing() -> None:
    assert _call(68.0, temperature=68.0) is None


def test_on_a_cn105_grid_the_target_compares_on_the_heads_own_steps() -> None:
    """64 °F is 17.78 °C, which the head latches as 18.0 °C and shows as 64.4 °F."""
    assert _call(64.0, grid=CN105, temperature=64.4) is None
    # One 0.5 °C step off (17.5 °C shows as 63.5 °F) is not there yet.
    assert _call(64.0, grid=CN105, temperature=63.5) == Call("set_temperature", {"temperature": 64.0})


@pytest.mark.parametrize(("target", "sent"), [(90.0, 87.0), (55.0, 61.0)])
def test_the_target_is_held_to_the_heads_own_band(target: float, sent: float) -> None:
    """16 to 31 °C is 60.8 to 87.8 °F; whole °F inside it are 61 to 87."""
    assert _call(target, grid=CN105, temperature=70.0) == Call("set_temperature", {"temperature": sent})


@pytest.mark.parametrize(
    ("mode", "attributes"),
    [
        pytest.param(MODE_HEAT, {}, id="heating"),
        pytest.param(MODE_COOL, {}, id="cooling"),
        pytest.param(MODE_FAN_ONLY, {}, id="fan_only"),
        pytest.param("dry", {}, id="dry"),
        pytest.param("unavailable", {}, id="unavailable"),
        pytest.param(None, {}, id="no_state"),
        pytest.param(MODE_OFF, {"supported_features": RANGE}, id="range_head"),
        pytest.param(MODE_OFF, {"supported_features": RANGE_ONLY}, id="range_only_head"),
        pytest.param(MODE_OFF, {"supported_features": NO_SETPOINT}, id="no_setpoint_feature"),
        pytest.param(MODE_OFF, {"supported_features": None}, id="features_missing"),
        pytest.param(MODE_OFF, {"temperature": None}, id="temperature_none"),
        pytest.param(MODE_OFF, {"temperature": "unknown"}, id="temperature_not_a_number"),
    ],
)
def test_no_other_head_gets_a_parked_call(mode: str | None, attributes: dict[str, Any]) -> None:
    assert _call(68.0, mode=mode, **attributes) is None


def test_a_head_with_no_attributes_gets_nothing() -> None:
    assert parked_setpoint_call(68.0, mode=MODE_OFF, attributes=None, grid=F_GRID) is None


def test_the_setpoint_a_parked_head_is_to_show_is_its_target_in_its_band_shown_or_not() -> None:
    """``parked_setpoint`` is the value the call would carry, also once the head holds it (what
    the guard's record shows as not needed); None for a head that takes no bare setpoint."""
    single = {"supported_features": SINGLE, "temperature": 68.0}
    assert grid_module.parked_setpoint(68.0, mode=MODE_OFF, attributes=single, grid=F_GRID) == 68.0
    assert grid_module.parked_setpoint(
        90.0, mode=MODE_OFF, attributes={**single, "temperature": 87.8}, grid=CN105,
    ) == 87.0
    for mode, attributes in (
        (MODE_HEAT, single), (MODE_OFF, {**single, "supported_features": RANGE}),
        (MODE_OFF, {**single, "temperature": None}), (MODE_OFF, None),
    ):
        assert grid_module.parked_setpoint(68.0, mode=mode, attributes=attributes, grid=F_GRID) is None


# ---------------------------------------------------------------------------
# parked_setpoint.ParkedSetpointGuard
# ---------------------------------------------------------------------------


def _sent(guard: ParkedSetpointGuard, value: float = 68.0, at: float = 0.0, head: str = HEAD_A) -> None:
    assert guard.allow(head, value, 74.5, F_GRID, at) == "send"
    guard.sent(head, value, at, 74.5)


def test_the_timings_are_the_designed_ones() -> None:
    assert (WAKE_WINDOW, ECHO_TIMEOUT) == (15.0, 60.0)


def test_a_first_write_is_sent() -> None:
    assert ParkedSetpointGuard().allow(HEAD_A, 68.0, 74.5, F_GRID, 0.0) == "send"


def test_a_write_waiting_for_its_echo_is_not_sent_again() -> None:
    guard = ParkedSetpointGuard()
    _sent(guard)
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 10.0) == "hold"
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, ECHO_TIMEOUT - 0.1) == "hold"


def test_a_write_never_shown_stops_the_head_once() -> None:
    guard = ParkedSetpointGuard()
    _sent(guard)
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, ECHO_TIMEOUT) == "ignored"
    # Stopped for good, and said only once.
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, ECHO_TIMEOUT + 1) == "hold"
    assert guard.allow(HEAD_A, 66.0, 74.5, F_GRID, 10 * ECHO_TIMEOUT) == "hold"
    assert guard.stop(HEAD_A) is False


def test_a_new_target_while_the_last_write_is_unshown_still_times_from_the_first() -> None:
    """A head that ignores every write is caught however often the target moves."""
    guard = ParkedSetpointGuard()
    _sent(guard, 68.0, at=0.0)
    _sent(guard, 67.0, at=30.0)
    assert guard.allow(HEAD_A, 66.0, 74.5, F_GRID, ECHO_TIMEOUT) == "ignored"


def test_an_echo_in_off_clears_the_write() -> None:
    guard = ParkedSetpointGuard()
    _sent(guard)
    assert guard.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 2.0) is False
    # Long after, the head shows something else (someone set it in Home Assistant): one write.
    assert guard.allow(HEAD_A, 68.0, 71.0, F_GRID, 500.0) == "send"


def test_an_echo_on_the_heads_grid_clears_the_write() -> None:
    guard = ParkedSetpointGuard()
    assert guard.allow(HEAD_A, 64.0, 70.0, CN105, 0.0) == "send"
    guard.sent(HEAD_A, 64.0, 0.0, 70.0)
    guard.observe(HEAD_A, MODE_OFF, 64.4, CN105, 1.0)
    # Past the echo timeout, set to something else in Home Assistant: sent again, not stopped.
    assert guard.allow(HEAD_A, 64.0, 66.0, CN105, ECHO_TIMEOUT + 1) == "send"


def test_a_report_of_something_else_leaves_the_write_waiting() -> None:
    guard = ParkedSetpointGuard()
    _sent(guard)
    guard.observe(HEAD_A, MODE_OFF, 74.5, F_GRID, 1.0)
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, ECHO_TIMEOUT) == "ignored"


def test_allow_reads_the_shown_setpoint_as_an_echo() -> None:
    """An echo whose report was missed is still an echo: the head shows the write."""
    guard = ParkedSetpointGuard()
    _sent(guard)
    assert guard.allow(HEAD_A, 67.0, 68.0, F_GRID, ECHO_TIMEOUT + 10) == "send"


@pytest.mark.parametrize("mode", ["unavailable", "unknown", None])
def test_a_dropout_forgets_the_wait_and_a_head_back_at_the_old_value_is_in_doubt(mode: str | None) -> None:
    guard = ParkedSetpointGuard()
    _sent(guard)
    assert guard.observe(HEAD_A, mode, None, F_GRID, 3.0) is False
    # Back, still showing the old value: someone may have set it while it was away, so the
    # write goes once more, and nothing stops.
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 10 * ECHO_TIMEOUT) == "send"
    guard.sent(HEAD_A, 68.0, 10 * ECHO_TIMEOUT, 74.5)
    # Away and back at the old value again, even with a new target: stopped, said once.
    assert guard.observe(HEAD_A, mode, None, F_GRID, 10 * ECHO_TIMEOUT + 3) is False
    assert guard.allow(HEAD_A, 67.0, 74.5, F_GRID, 20 * ECHO_TIMEOUT) == "dropped"
    assert guard.allow(HEAD_A, 67.0, 74.5, F_GRID, 21 * ECHO_TIMEOUT) == "hold"
    assert guard.stop(HEAD_A) is False


@pytest.mark.parametrize("mode", [MODE_HEAT, MODE_COOL, MODE_FAN_ONLY])
def test_a_head_that_leaves_off_just_after_a_write_woke_from_it(mode: str) -> None:
    guard = ParkedSetpointGuard()
    _sent(guard)
    assert guard.observe(HEAD_A, mode, 68.0, F_GRID, WAKE_WINDOW) is True
    assert guard.observe(HEAD_A, mode, 68.0, F_GRID, WAKE_WINDOW) is False
    assert guard.allow(HEAD_A, 66.0, 68.0, F_GRID, 1000.0) == "hold"


def test_a_head_that_shows_the_write_then_turns_on_in_the_window_is_in_doubt_once() -> None:
    """A head can take the setpoint, report it off, and turn itself on a poll later; a person
    can turn it on then too. The first time is the person's; the second time, after the next
    write, it woke from it."""
    guard = ParkedSetpointGuard()
    _sent(guard)
    assert guard.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 1.0) is False
    assert guard.observe(HEAD_A, MODE_HEAT, 68.0, F_GRID, 6.0) is False
    assert guard.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 30.0) is False
    assert guard.allow(HEAD_A, 66.0, 68.0, F_GRID, 100.0) == "send"
    guard.sent(HEAD_A, 66.0, 100.0, 68.0)
    assert guard.observe(HEAD_A, MODE_OFF, 66.0, F_GRID, 101.0) is False
    assert guard.observe(HEAD_A, MODE_HEAT, 66.0, F_GRID, 106.0) is True
    assert guard.allow(HEAD_A, 64.0, 66.0, F_GRID, 1000.0) == "hold"


def test_a_head_turned_on_after_the_wake_window_did_not_wake_from_the_write() -> None:
    guard = ParkedSetpointGuard()
    _sent(guard)
    assert guard.observe(HEAD_A, MODE_HEAT, 74.5, F_GRID, WAKE_WINDOW + 0.1) is False
    assert guard.allow(HEAD_A, 66.0, 74.5, F_GRID, 1000.0) == "send"


def test_a_head_mxz_turns_on_did_not_wake() -> None:
    guard = ParkedSetpointGuard()
    _sent(guard)
    guard.active(HEAD_A)
    assert guard.observe(HEAD_A, MODE_HEAT, 68.0, F_GRID, 1.0) is False
    # Parked again later, showing the old value: the same write may go once more.
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 300.0) == "send"


def test_a_report_with_no_write_waiting_wakes_nothing() -> None:
    guard = ParkedSetpointGuard()
    assert guard.observe(HEAD_A, MODE_HEAT, 70.0, F_GRID, 0.0) is False
    assert guard.allow(HEAD_A, 68.0, 70.0, F_GRID, 0.0) == "send"


def test_stop_is_said_once_and_holds() -> None:
    guard = ParkedSetpointGuard()
    assert guard.stop(HEAD_A) is True
    assert guard.stop(HEAD_A) is False
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 0.0) == "hold"
    # MXZ driving the head again does not lift it.
    guard.active(HEAD_A)
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 0.0) == "hold"


def test_each_head_is_guarded_on_its_own() -> None:
    guard = ParkedSetpointGuard()
    guard.stop(HEAD_A)
    _sent(guard, head=HEAD_B)
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 0.0) == "hold"
    assert guard.observe(HEAD_B, MODE_OFF, 68.0, F_GRID, 1.0) is False
    assert guard.allow(HEAD_B, 67.0, 68.0, F_GRID, 2.0) == "send"


# A head that shows a parked write and then drops it (review fix 1). An optimistic integration
# can show the value it was sent at once and then report what the unit holds on its next poll.


def _shown(guard: ParkedSetpointGuard, value: float = 68.0, before: float = 74.5) -> None:
    """``value`` sent while the head showed ``before``, and shown in off a second later."""
    assert guard.allow(HEAD_A, value, before, F_GRID, 0.0) == "send"
    guard.sent(HEAD_A, value, 0.0, before)
    assert guard.observe(HEAD_A, MODE_OFF, value, F_GRID, 1.0) is False


def test_a_shown_write_that_goes_back_to_the_old_setpoint_is_sent_once_more_then_stops_the_head() -> None:
    guard = ParkedSetpointGuard()
    _shown(guard)
    # Its next poll: off, the setpoint from before the write. Reports alone stop nothing.
    assert guard.observe(HEAD_A, MODE_OFF, 74.5, F_GRID, 5.0) is False
    # A person may have set it back: the next compute sends the same value once more.
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 65.0) == "send"
    guard.sent(HEAD_A, 68.0, 65.0, 74.5)
    assert guard.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 66.0) is False
    assert guard.observe(HEAD_A, MODE_OFF, 74.5, F_GRID, 70.0) is False
    # Back again: the head dropped it, and is stopped.
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 130.0) == "dropped"
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 190.0) == "hold"
    assert guard.allow(HEAD_A, 66.0, 74.5, F_GRID, 1000.0) == "hold"
    assert guard.stop(HEAD_A) is False


def test_a_shown_write_dropped_on_the_heads_grid_is_in_doubt() -> None:
    """70 °F is 21.0 °C on the CN105's grid and shows as 69.8: back at the old setpoint."""
    guard = ParkedSetpointGuard()
    assert guard.allow(HEAD_A, 64.0, 70.0, CN105, 0.0) == "send"
    guard.sent(HEAD_A, 64.0, 0.0, 70.0)
    guard.observe(HEAD_A, MODE_OFF, 64.4, CN105, 1.0)
    assert guard.allow(HEAD_A, 64.0, 69.8, CN105, 30.0) == "send"
    guard.sent(HEAD_A, 64.0, 30.0, 69.8)
    guard.observe(HEAD_A, MODE_OFF, 64.4, CN105, 31.0)
    assert guard.allow(HEAD_A, 64.0, 70.0, CN105, 60.0) == "dropped"


def test_a_shown_write_still_shown_is_neither_sent_nor_stopped() -> None:
    guard = ParkedSetpointGuard()
    _shown(guard)
    for at in (30.0, ECHO_TIMEOUT + 1, 10 * ECHO_TIMEOUT):
        assert guard.allow(HEAD_A, 68.0, 68.0, F_GRID, at) == "hold"
    assert guard.stop(HEAD_A) is True


def test_a_new_target_after_a_shown_write_is_sent() -> None:
    guard = ParkedSetpointGuard()
    _shown(guard)
    assert guard.allow(HEAD_A, 66.0, 68.0, F_GRID, 30.0) == "send"
    guard.sent(HEAD_A, 66.0, 30.0, 68.0)
    guard.observe(HEAD_A, MODE_OFF, 66.0, F_GRID, 31.0)
    # That one dropped back to the setpoint before it (the last write's) is in doubt the same
    # way: once more, then stopped.
    assert guard.allow(HEAD_A, 66.0, 68.0, F_GRID, 90.0) == "send"
    guard.sent(HEAD_A, 66.0, 90.0, 68.0)
    guard.observe(HEAD_A, MODE_OFF, 66.0, F_GRID, 91.0)
    assert guard.allow(HEAD_A, 66.0, 68.0, F_GRID, 150.0) == "dropped"


def test_a_shown_write_changed_to_a_third_value_is_sent_once_more_and_a_drop_after_it_is_in_doubt() -> None:
    """Someone set the parked head in Home Assistant: one write puts it back, and that puts
    nothing in doubt. A head that then drops that write is sent it once more, and stopped the
    time after."""
    guard = ParkedSetpointGuard()
    _shown(guard)
    assert guard.allow(HEAD_A, 68.0, 71.0, F_GRID, 300.0) == "send"
    guard.sent(HEAD_A, 68.0, 300.0, 71.0)
    guard.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 301.0)
    assert guard.allow(HEAD_A, 68.0, 71.0, F_GRID, 360.0) == "send"
    guard.sent(HEAD_A, 68.0, 360.0, 71.0)
    guard.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 361.0)
    assert guard.allow(HEAD_A, 68.0, 71.0, F_GRID, 420.0) == "dropped"


def test_mxz_running_the_head_after_a_shown_write_lets_it_be_written_again() -> None:
    guard = ParkedSetpointGuard()
    _shown(guard)
    guard.active(HEAD_A)
    # Parked again later, showing the setpoint MXZ ran it at: a fresh write, not a drop.
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 600.0) == "send"


def test_a_head_run_after_a_shown_write_is_in_doubt_when_parked_again() -> None:
    """A person turns the head on well after the write and back to its old setpoint; MXZ parks
    it. Not stopped: the same value is sent once more. The same again stops the head."""
    guard = ParkedSetpointGuard()
    _shown(guard)
    assert guard.observe(HEAD_A, MODE_HEAT, 74.5, F_GRID, 120.0) is False
    assert guard.observe(HEAD_A, MODE_OFF, 74.5, F_GRID, 200.0) is False
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 260.0) == "send"
    guard.sent(HEAD_A, 68.0, 260.0, 74.5)
    assert guard.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 261.0) is False
    assert guard.observe(HEAD_A, MODE_HEAT, 74.5, F_GRID, 400.0) is False
    assert guard.observe(HEAD_A, MODE_OFF, 74.5, F_GRID, 460.0) is False
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 520.0) == "dropped"
    assert guard.stop(HEAD_A) is False


def test_a_dropout_after_a_shown_write_is_in_doubt_too() -> None:
    guard = ParkedSetpointGuard()
    _shown(guard)
    guard.observe(HEAD_A, "unavailable", None, F_GRID, 30.0)
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 90.0) == "send"
    guard.sent(HEAD_A, 68.0, 90.0, 74.5)
    guard.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 91.0)
    guard.observe(HEAD_A, "unavailable", None, F_GRID, 120.0)
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 180.0) == "dropped"


# Whether the room wants a setpoint of the head, told on every delivery (review fixes 2 and 5).
# Wanting one excuses nothing: a head back at its old setpoint is in doubt whatever the target.


def test_a_run_at_a_new_setpoint_lets_the_last_value_go_again() -> None:
    """68 was written and shown; a person ran the head at 72; MXZ parked it showing 72. A
    third setpoint: 68 is written again, and that puts nothing in doubt."""
    guard = ParkedSetpointGuard()
    _shown(guard)
    assert guard.observe(HEAD_A, MODE_HEAT, 72.0, F_GRID, 120.0) is False
    assert guard.observe(HEAD_A, MODE_OFF, 72.0, F_GRID, 600.0) is False
    guard.wants(HEAD_A, True)
    assert guard.allow(HEAD_A, 68.0, 72.0, F_GRID, 900.0) == "send"


def test_a_room_that_wants_a_setpoint_does_not_excuse_a_run_at_the_old_setpoint() -> None:
    """The late wake: a head that turns on at its old setpoint after the window and is parked
    again, while the room wants the setpoint of it all along: sent once more, then stopped."""
    guard = ParkedSetpointGuard()
    _shown(guard)
    guard.wants(HEAD_A, True)
    for at, verdict in ((120.0, "send"), (400.0, "dropped")):
        assert guard.observe(HEAD_A, MODE_HEAT, 74.5, F_GRID, at) is False
        assert guard.observe(HEAD_A, MODE_OFF, 74.5, F_GRID, at + 80) is False
        assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, at + 140) == verdict
        if verdict == "send":
            guard.sent(HEAD_A, 68.0, at + 140, 74.5)
            guard.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, at + 141)


def test_a_head_back_at_its_old_setpoint_is_read_on_its_own_grid() -> None:
    """87 °F was sent to a CN105 showing 70 °F; it ran and came back off at 21.0 °C, which it
    shows as 69.8 °F: on its grid that is 70, the setpoint from before the write."""
    guard = ParkedSetpointGuard()
    assert guard.allow(HEAD_A, 87.0, 70.0, CN105, 0.0) == "send"
    guard.sent(HEAD_A, 87.0, 0.0, 70.0)
    assert guard.observe(HEAD_A, MODE_HEAT, 69.8, CN105, 120.0) is False
    assert guard.observe(HEAD_A, MODE_OFF, 69.8, CN105, 130.0) is False
    assert guard.allow(HEAD_A, 87.0, 69.8, CN105, 200.0) == "send"
    guard.sent(HEAD_A, 87.0, 200.0, 69.8)
    assert guard.observe(HEAD_A, MODE_OFF, 87.8, CN105, 201.0) is False
    assert guard.observe(HEAD_A, MODE_HEAT, 69.8, CN105, 320.0) is False
    assert guard.observe(HEAD_A, MODE_OFF, 69.8, CN105, 330.0) is False
    assert guard.allow(HEAD_A, 87.0, 69.8, CN105, 400.0) == "dropped"


def test_a_moved_target_keeps_the_wait_for_an_unshown_write() -> None:
    """A moved target re-opens the value only: an unshown write still holds, and still times
    out from when it went."""
    guard = ParkedSetpointGuard()
    _sent(guard, 68.0, at=0.0)
    guard.wants(HEAD_A, True)
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 10.0) == "hold"
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, ECHO_TIMEOUT) == "ignored"


def test_a_room_that_wants_a_setpoint_keeps_the_doubt_and_a_stop() -> None:
    guard = ParkedSetpointGuard()
    _shown(guard)
    guard.wants(HEAD_A, True)
    # Back at the setpoint from before the write while off: in doubt, once more.
    assert guard.allow(HEAD_A, 66.0, 74.5, F_GRID, 30.0) == "send"
    guard.sent(HEAD_A, 66.0, 30.0, 74.5)
    guard.observe(HEAD_A, MODE_OFF, 66.0, F_GRID, 31.0)
    guard.observe(HEAD_A, MODE_OFF, 74.5, F_GRID, 35.0)
    guard.wants(HEAD_A, True)
    assert guard.allow(HEAD_A, 66.0, 74.5, F_GRID, 60.0) == "dropped"
    guard.wants(HEAD_A, True)
    assert guard.allow(HEAD_A, 64.0, 74.5, F_GRID, 90.0) == "hold"


def test_a_target_neither_blocks_a_first_write_nor_lifts_a_stop() -> None:
    guard = ParkedSetpointGuard()
    guard.wants(HEAD_B, True)
    assert guard.allow(HEAD_B, 66.0, 74.5, F_GRID, 0.0) == "send"
    assert guard.stop(HEAD_A) is True
    guard.wants(HEAD_A, True)
    assert guard.allow(HEAD_A, 66.0, 74.5, F_GRID, 1.0) == "hold"
    assert guard.stop(HEAD_A) is False


# The room wanting no setpoint of the parked head (eco, a standby hold, a door/window pause, a
# disabled room): a run in that time is its person's. An unshown write is still waited for, a
# head that goes back while it stays off is still in doubt, and a stop holds.


def test_no_target_while_the_head_ran_lets_the_last_value_go_again() -> None:
    """68 was written and shown; eco started and a person ran the head at 72, not adopted;
    MXZ parked it showing 72. Once eco ends, 68 is written again."""
    guard = ParkedSetpointGuard()
    _shown(guard)
    guard.wants(HEAD_A, False)
    assert guard.observe(HEAD_A, MODE_HEAT, 72.0, F_GRID, 120.0) is False
    assert guard.observe(HEAD_A, MODE_OFF, 72.0, F_GRID, 200.0) is False
    guard.wants(HEAD_A, False)
    guard.wants(HEAD_A, True)
    assert guard.allow(HEAD_A, 68.0, 72.0, F_GRID, 260.0) == "send"


def test_no_target_keeps_the_wait_for_an_unshown_write() -> None:
    guard = ParkedSetpointGuard()
    _sent(guard, 68.0, at=0.0)
    guard.wants(HEAD_A, False)
    guard.wants(HEAD_A, True)
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 10.0) == "hold"
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, ECHO_TIMEOUT) == "ignored"


def test_no_setpoint_wanted_does_not_excuse_a_drop_while_off() -> None:
    """The head stayed off and went back to its old setpoint: no one ran it, so the room
    wanting no setpoint in that time excuses nothing."""
    guard = ParkedSetpointGuard()
    _shown(guard)
    guard.wants(HEAD_A, False)
    guard.observe(HEAD_A, MODE_OFF, 74.5, F_GRID, 20.0)
    guard.wants(HEAD_A, True)
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 30.0) == "send"
    guard.sent(HEAD_A, 68.0, 30.0, 74.5)
    guard.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 31.0)
    guard.wants(HEAD_A, False)
    guard.observe(HEAD_A, MODE_OFF, 74.5, F_GRID, 40.0)
    guard.wants(HEAD_A, True)
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 60.0) == "dropped"
    guard.wants(HEAD_A, False)
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 90.0) == "hold"


def test_no_target_neither_blocks_a_first_write_nor_lifts_a_stop() -> None:
    guard = ParkedSetpointGuard()
    guard.wants(HEAD_B, False)
    assert guard.allow(HEAD_B, 66.0, 74.5, F_GRID, 0.0) == "send"
    assert guard.stop(HEAD_A) is True
    guard.wants(HEAD_A, False)
    assert guard.allow(HEAD_A, 66.0, 74.5, F_GRID, 1.0) == "hold"


# A head that leaves off and comes back (review fixes 4 and 5). Back at the last write, nothing
# is owed; back at the setpoint it had before that write, it may be a person's press or a head
# that went back by itself, so the value goes once more in a run and the second time the head
# is stopped; back at any third setpoint, someone set it, and the value goes once more. Inside
# the wake window, a head that had shown the write and turns on at another setpoint was set by
# someone too, and is not stopped; one that turns on at the write or at its old setpoint is in
# doubt.


@pytest.mark.parametrize("leave", [MODE_HEAT, MODE_FAN_ONLY, "auto", "unavailable"])
def test_a_head_back_off_at_a_third_setpoint_after_leaving_off_is_written_once_more(leave: str) -> None:
    guard = ParkedSetpointGuard()
    _shown(guard)
    assert guard.observe(HEAD_A, leave, 72.0, F_GRID, 120.0) is False
    assert guard.observe(HEAD_A, MODE_OFF, 72.0, F_GRID, 125.0) is False
    assert guard.allow(HEAD_A, 68.0, 72.0, F_GRID, 185.0) == "send"
    guard.sent(HEAD_A, 68.0, 185.0, 72.0)
    assert guard.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 186.0) is False
    assert guard.allow(HEAD_A, 68.0, 68.0, F_GRID, 300.0) == "hold"
    assert guard.stop(HEAD_A) is True


def test_a_head_back_at_the_setpoint_from_before_the_write_after_leaving_off_is_in_doubt() -> None:
    """The second write went over 72; a run back at 72 is sent once more, and the next one
    stops the head, said once."""
    guard = ParkedSetpointGuard()
    _shown(guard)
    guard.observe(HEAD_A, MODE_HEAT, 72.0, F_GRID, 120.0)
    guard.observe(HEAD_A, MODE_OFF, 72.0, F_GRID, 125.0)
    assert guard.allow(HEAD_A, 68.0, 72.0, F_GRID, 185.0) == "send"
    guard.sent(HEAD_A, 68.0, 185.0, 72.0)
    guard.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 186.0)
    for at, verdict in ((300.0, "send"), (600.0, "dropped"), (900.0, "hold")):
        assert guard.observe(HEAD_A, MODE_HEAT, 72.0, F_GRID, at) is False
        assert guard.observe(HEAD_A, MODE_OFF, 72.0, F_GRID, at + 10) is False
        assert guard.allow(HEAD_A, 68.0, 72.0, F_GRID, at + 60) == verdict
        if verdict == "send":
            guard.sent(HEAD_A, 68.0, at + 60, 72.0)
            guard.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, at + 61)
    assert guard.stop(HEAD_A) is False


def test_a_run_with_the_write_never_shown_is_judged_on_the_same_two_setpoints() -> None:
    guard = ParkedSetpointGuard()
    _sent(guard)
    assert guard.observe(HEAD_A, MODE_HEAT, 72.0, F_GRID, WAKE_WINDOW + 1) is False
    assert guard.observe(HEAD_A, MODE_OFF, 72.0, F_GRID, WAKE_WINDOW + 5) is False
    assert guard.allow(HEAD_A, 68.0, 72.0, F_GRID, 100.0) == "send"
    other = ParkedSetpointGuard()
    _sent(other)
    other.observe(HEAD_A, MODE_HEAT, 74.5, F_GRID, WAKE_WINDOW + 1)
    other.observe(HEAD_A, MODE_OFF, 74.5, F_GRID, WAKE_WINDOW + 5)
    assert other.allow(HEAD_A, 68.0, 74.5, F_GRID, 100.0) == "send"
    other.sent(HEAD_A, 68.0, 100.0, 74.5)
    other.observe(HEAD_A, MODE_HEAT, 74.5, F_GRID, 100.0 + WAKE_WINDOW + 1)
    other.observe(HEAD_A, MODE_OFF, 74.5, F_GRID, 100.0 + WAKE_WINDOW + 5)
    assert other.allow(HEAD_A, 68.0, 74.5, F_GRID, 200.0) == "dropped"


def test_a_head_back_off_at_the_last_write_after_leaving_off_is_still_judged_as_having_left() -> None:
    """A person ran the head at the write and parked it there; later it shows the setpoint
    from before the write. It left off since the write, so that is in doubt (sent once more),
    not a drop; and a third setpoint is written once."""
    guard = ParkedSetpointGuard()
    _shown(guard)
    guard.observe(HEAD_A, MODE_HEAT, 68.0, F_GRID, 120.0)
    guard.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 125.0)
    guard.observe(HEAD_A, MODE_OFF, 74.5, F_GRID, 130.0)
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 190.0) == "send"
    excused = ParkedSetpointGuard()
    _shown(excused)
    excused.wants(HEAD_A, False)
    excused.observe(HEAD_A, MODE_HEAT, 68.0, F_GRID, 120.0)
    excused.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 125.0)
    excused.observe(HEAD_A, MODE_OFF, 74.5, F_GRID, 130.0)
    excused.wants(HEAD_A, True)
    assert excused.allow(HEAD_A, 68.0, 74.5, F_GRID, 190.0) == "send"
    # That run was its person's (the room wanted no setpoint): the head's one doubt is unused.
    excused.sent(HEAD_A, 68.0, 190.0, 74.5)
    excused.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 191.0)
    excused.observe(HEAD_A, MODE_OFF, 74.5, F_GRID, 300.0)
    assert excused.allow(HEAD_A, 68.0, 74.5, F_GRID, 360.0) == "send"
    other = ParkedSetpointGuard()
    _shown(other)
    other.observe(HEAD_A, "unavailable", None, F_GRID, 120.0)
    other.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 125.0)
    other.observe(HEAD_A, MODE_OFF, 71.0, F_GRID, 130.0)
    assert other.allow(HEAD_A, 68.0, 71.0, F_GRID, 190.0) == "send"


@pytest.mark.parametrize("shown", [72.0, 74.5])
def test_a_head_that_showed_the_write_and_turns_on_at_another_setpoint_in_the_window_was_set(
    shown: float,
) -> None:
    """A person's press seconds after a write the head showed: not a wake, so not stopped,
    whether at a new setpoint or at the one from before the write."""
    guard = ParkedSetpointGuard()
    _shown(guard)
    assert guard.observe(HEAD_A, MODE_HEAT, shown, F_GRID, 5.0) is False
    assert guard.observe(HEAD_A, MODE_OFF, shown, F_GRID, 30.0) is False
    assert guard.allow(HEAD_A, 66.0, shown, F_GRID, 90.0) == "send"
    assert guard.stop(HEAD_A) is True


@pytest.mark.parametrize(
    ("shown", "woke"),
    [
        pytest.param(68.0, True, id="the_write"),
        pytest.param(74.5, True, id="the_setpoint_before"),
        pytest.param(None, True, id="no_setpoint"),
        pytest.param(72.0, False, id="a_third_setpoint"),
    ],
)
def test_a_head_that_turns_on_in_the_window_before_showing_the_write(
    shown: float | None, woke: bool,
) -> None:
    """Woke from the write: it shows the write, the setpoint it had, or none. A third
    setpoint is someone's press."""
    guard = ParkedSetpointGuard()
    _sent(guard)
    assert guard.observe(HEAD_A, MODE_HEAT, shown, F_GRID, 5.0) is woke
    assert guard.stop(HEAD_A) is (not woke)


def test_a_head_that_showed_the_write_and_turns_on_in_the_window_with_no_setpoint_woke() -> None:
    guard = ParkedSetpointGuard()
    _shown(guard)
    assert guard.observe(HEAD_A, MODE_HEAT, None, F_GRID, 5.0) is True


def test_a_turn_on_in_doubt_counts_once_when_the_head_is_parked_back_at_its_old_setpoint() -> None:
    """A person turns the head on at its old setpoint 5 s after a write it showed; MXZ parks
    it there. That one press is one doubt: the write goes once more and nothing stops. The next
    turn-on in doubt is a wake."""
    guard = ParkedSetpointGuard()
    _shown(guard)
    assert guard.observe(HEAD_A, MODE_HEAT, 74.5, F_GRID, 5.0) is False
    assert guard.observe(HEAD_A, MODE_OFF, 74.5, F_GRID, 30.0) is False
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 90.0) == "send"
    guard.sent(HEAD_A, 68.0, 90.0, 74.5)
    assert guard.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 91.0) is False
    assert guard.observe(HEAD_A, MODE_HEAT, 74.5, F_GRID, 96.0) is True
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 200.0) == "hold"


def test_one_doubt_of_each_kind_stops_the_head() -> None:
    """A turn-on in doubt, then later a head back at its old setpoint while off: the second
    thing in doubt this run, whatever its kind, stops the head."""
    guard = ParkedSetpointGuard()
    _shown(guard)
    assert guard.observe(HEAD_A, MODE_HEAT, 68.0, F_GRID, 5.0) is False
    assert guard.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 30.0) is False
    assert guard.allow(HEAD_A, 66.0, 68.0, F_GRID, 300.0) == "send"
    guard.sent(HEAD_A, 66.0, 300.0, 68.0)
    assert guard.observe(HEAD_A, MODE_OFF, 66.0, F_GRID, 301.0) is False
    assert guard.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 600.0) is False
    assert guard.allow(HEAD_A, 66.0, 68.0, F_GRID, 660.0) == "dropped"


def test_a_dropout_inside_the_window_keeps_that_the_head_showed_the_write() -> None:
    """Shown, then a 3 s dropout, then on at the setpoint from before the write inside the
    window: a person's press, as without the dropout; not a wake."""
    guard = ParkedSetpointGuard()
    _shown(guard)
    assert guard.observe(HEAD_A, "unavailable", None, F_GRID, 2.0) is False
    assert guard.observe(HEAD_A, MODE_HEAT, 74.5, F_GRID, 5.0) is False
    assert guard.stop(HEAD_A) is True


def test_a_dropout_while_the_room_wants_no_setpoint_is_not_in_doubt() -> None:
    """While the room wants no setpoint, a dropout is the head's person's, as a run is; later
    dropouts back at the old setpoint are in doubt as before."""
    guard = ParkedSetpointGuard()
    _shown(guard)
    guard.wants(HEAD_A, False)
    guard.observe(HEAD_A, "unavailable", None, F_GRID, 120.0)
    guard.observe(HEAD_A, MODE_OFF, 74.5, F_GRID, 150.0)
    guard.wants(HEAD_A, True)
    for at in (200.0, 400.0):
        assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, at) == "send"
        guard.sent(HEAD_A, 68.0, at, 74.5)
        guard.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, at + 1)
        guard.observe(HEAD_A, "unavailable", None, F_GRID, at + 100)
        guard.observe(HEAD_A, MODE_OFF, 74.5, F_GRID, at + 130)
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 600.0) == "dropped"


def test_an_ignoring_head_is_stopped_at_the_first_look_after_the_echo_wait() -> None:
    """A write the head has not shown ECHO_TIMEOUT after the oldest unshown one went out stops
    the head at the first look after that (``expire``), said once, also when no park has
    anything to send; a head stopped otherwise, one that showed the write, or a head never
    written is not stopped by it. (Review 8 finding 2: until fix 8 only ``allow`` timed it.)"""
    guard = ParkedSetpointGuard()
    _sent(guard, 68.0, at=0.0)
    _sent(guard, 67.0, at=30.0)
    assert guard.expire(HEAD_A, ECHO_TIMEOUT - 1) is False
    assert guard.expire(HEAD_A, ECHO_TIMEOUT) is True
    assert guard.expire(HEAD_A, ECHO_TIMEOUT + 1) is False
    assert guard.allow(HEAD_A, 66.0, 74.5, F_GRID, ECHO_TIMEOUT + 2) == "hold"
    refused = ParkedSetpointGuard()
    _sent(refused, 68.0)
    assert refused.stop(HEAD_A) is True
    assert refused.expire(HEAD_A, 10 * ECHO_TIMEOUT) is False
    shown = ParkedSetpointGuard()
    _sent(shown, 68.0, at=0.0)
    _sent(shown, 67.0, at=30.0)
    shown.observe(HEAD_A, MODE_OFF, 67.0, F_GRID, 31.0)
    assert shown.expire(HEAD_A, 10 * ECHO_TIMEOUT) is False
    assert shown.allow(HEAD_A, 66.0, 67.0, F_GRID, 10 * ECHO_TIMEOUT) == "send"
    assert guard.expire(HEAD_B, 10 * ECHO_TIMEOUT) is False


# Review fix 6. A turn-on while the room wants no setpoint of the head is its person's, inside a
# wake window too; a Dry the room holds is that from its first report, outside a wake window.
# An excuse covers the head where its run left it, at the setpoint from before the write, and
# ends when a run ends anywhere else (outside a no-setpoint spell) or MXZ finds the head at the
# target. Every report of a run a parked write woke is a wake. Every write given up before the
# head showed it is handed back once, except one the head refused.


def test_a_turn_on_in_the_wake_window_while_no_setpoint_is_wanted_puts_nothing_in_doubt() -> None:
    """Shown, then the room wants no setpoint, then a turn-on at the write 5 s after it: the
    person's run. The head's one doubt is unused, so a later drop is sent once more, and only
    the drop after that stops the head."""
    guard = ParkedSetpointGuard()
    _shown(guard)
    guard.wants(HEAD_A, False)
    assert guard.observe(HEAD_A, MODE_HEAT, 68.0, F_GRID, 5.0) is False
    assert guard.waking(HEAD_A) is False
    assert guard.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 30.0) is False
    guard.wants(HEAD_A, True)
    assert guard.allow(HEAD_A, 66.0, 68.0, F_GRID, 100.0) == "send"
    guard.sent(HEAD_A, 66.0, 100.0, 68.0)
    guard.observe(HEAD_A, MODE_OFF, 66.0, F_GRID, 101.0)
    guard.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 200.0)
    assert guard.allow(HEAD_A, 66.0, 68.0, F_GRID, 260.0) == "send"
    guard.sent(HEAD_A, 66.0, 260.0, 68.0)
    guard.observe(HEAD_A, MODE_OFF, 66.0, F_GRID, 261.0)
    guard.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 400.0)
    assert guard.allow(HEAD_A, 66.0, 68.0, F_GRID, 460.0) == "dropped"


def test_a_turn_on_before_the_echo_while_no_setpoint_is_wanted_is_not_a_wake() -> None:
    """An unshown write, then the room wants no setpoint, then a turn-on at the old setpoint
    5 s after the write: not a wake (one that came with a setpoint wanted would be)."""
    guard = ParkedSetpointGuard()
    _sent(guard, 68.0, at=0.0)
    guard.wants(HEAD_A, False)
    assert guard.observe(HEAD_A, MODE_HEAT, 74.5, F_GRID, 5.0) is False
    assert guard.stop(HEAD_A) is True
    wanted = ParkedSetpointGuard()
    _sent(wanted, 68.0, at=0.0)
    assert wanted.observe(HEAD_A, MODE_HEAT, 74.5, F_GRID, 5.0) is True


def test_a_report_read_with_no_setpoint_wanted_is_its_persons_before_any_apply_says_so() -> None:
    """The room's switches leave it wanting no setpoint (``idle``), told with the report itself,
    before any apply has told the guard (review 13, finding 1). A turn-on in the wake window,
    shown or not, is the person's: no wake, no doubt used. The same report without it is a wake
    of an unshown write and the head's one doubt for a shown one."""
    for shown in (False, True):
        guard, plain = ParkedSetpointGuard(), ParkedSetpointGuard()
        for each in (guard, plain):
            _sent(each, 68.0, at=0.0)
            if shown:
                each.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 1.0)
        assert guard.observe(HEAD_A, MODE_HEAT, 68.0, F_GRID, 5.0, idle=True) is False
        assert plain.observe(HEAD_A, MODE_HEAT, 68.0, F_GRID, 5.0) is (not shown)
        if shown:
            # The plain head's one doubt is used: a second turn-on in a later window stops it;
            # the other head's is not.
            for each, stops in ((guard, False), (plain, True)):
                each.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 30.0)
                assert each.allow(HEAD_A, 66.0, 68.0, F_GRID, 100.0) == "send"
                each.sent(HEAD_A, 66.0, 100.0, 68.0)
                each.observe(HEAD_A, MODE_OFF, 66.0, F_GRID, 101.0)
                assert each.observe(HEAD_A, MODE_HEAT, 66.0, F_GRID, 105.0) is stops


def test_a_run_outside_the_window_read_with_no_setpoint_wanted_is_excused() -> None:
    """A shown write, the head's one doubt used. Outside any window, with ``idle``, a run at
    the old setpoint is excused: parked again there, it is sent the target, not stopped. The
    same run without it stops the head."""
    results = []
    for idle in (True, False):
        guard = ParkedSetpointGuard()
        _shown(guard)
        guard.observe(HEAD_A, MODE_HEAT, 68.0, F_GRID, 5.0)
        guard.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 30.0)
        guard.observe(HEAD_A, MODE_HEAT, 74.5, F_GRID, 300.0, idle=idle)
        guard.observe(HEAD_A, MODE_OFF, 74.5, F_GRID, 302.0)
        results.append(guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 330.0))
    assert results == ["send", "dropped"]


def test_a_report_never_reads_a_setpoint_as_wanted_before_the_apply_says_so() -> None:
    """The room wanted no setpoint at the last apply; a report read without ``idle`` (the
    switch that ended it has asked for a refresh, still waiting) keeps that: a turn-on in the
    window is still the person's. Only the apply's ``wants`` ends it."""
    guard = ParkedSetpointGuard()
    _sent(guard, 68.0, at=0.0)
    guard.wants(HEAD_A, False)
    assert guard.observe(HEAD_A, MODE_HEAT, 74.5, F_GRID, 5.0) is False
    assert guard.observe(HEAD_A, MODE_OFF, 74.5, F_GRID, 7.0) is False
    guard.wants(HEAD_A, True)
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 30.0) == "send"
    guard.sent(HEAD_A, 68.0, 30.0, 74.5)
    assert guard.observe(HEAD_A, MODE_HEAT, 74.5, F_GRID, 35.0) is True


def test_a_turn_on_in_doubt_that_ends_at_the_write_leaves_no_excuse() -> None:
    """The one doubt is a turn-on at the write 5 s after it; the run ends off at the write.
    An hour later the head is off at its old setpoint: the second doubt, which stops it."""
    guard = ParkedSetpointGuard()
    _shown(guard)
    assert guard.observe(HEAD_A, MODE_HEAT, 68.0, F_GRID, 5.0) is False
    assert guard.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 30.0) is False
    assert guard.observe(HEAD_A, MODE_OFF, 74.5, F_GRID, 3600.0) is False
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 3660.0) == "dropped"


def test_a_turn_on_in_doubt_that_ends_at_the_old_setpoint_is_excused_there_once() -> None:
    """The negative: the run that used the doubt ends off at the old setpoint. That is where
    the person left it: sent once more with no second doubt. Back there after that write is
    the second doubt."""
    guard = ParkedSetpointGuard()
    _shown(guard)
    assert guard.observe(HEAD_A, MODE_HEAT, 74.5, F_GRID, 5.0) is False
    assert guard.observe(HEAD_A, MODE_OFF, 74.5, F_GRID, 30.0) is False
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 60.0) == "send"
    guard.sent(HEAD_A, 68.0, 60.0, 74.5)
    guard.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 61.0)
    guard.observe(HEAD_A, MODE_OFF, 74.5, F_GRID, 3600.0)
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 3660.0) == "dropped"


def test_an_excused_run_that_ends_at_the_write_does_not_excuse_a_later_drop() -> None:
    """The doubt used, then a run while the room wants no setpoint that ends off at the write;
    MXZ then finds the head at the target. Hours later, off at the old setpoint: stopped."""
    guard = ParkedSetpointGuard()
    _shown(guard)
    guard.observe(HEAD_A, MODE_HEAT, 68.0, F_GRID, 5.0)
    guard.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 30.0)
    assert guard.allow(HEAD_A, 66.0, 68.0, F_GRID, 100.0) == "send"
    guard.sent(HEAD_A, 66.0, 100.0, 68.0)
    guard.observe(HEAD_A, MODE_OFF, 66.0, F_GRID, 101.0)
    guard.wants(HEAD_A, False)
    guard.observe(HEAD_A, MODE_HEAT, 66.0, F_GRID, 200.0)
    guard.observe(HEAD_A, MODE_OFF, 66.0, F_GRID, 230.0)
    guard.wants(HEAD_A, True)
    assert guard.allow(HEAD_A, 66.0, 66.0, F_GRID, 260.0) == "hold"
    guard.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 3600.0)
    assert guard.allow(HEAD_A, 66.0, 68.0, F_GRID, 3660.0) == "dropped"


def test_a_head_found_at_the_target_keeps_no_excuse() -> None:
    """A run in doubt left the head excused at its old setpoint; MXZ then finds it showing the
    target with nothing to send (``settled``): a later drop there is the second doubt. Without
    that look it would be sent once more."""
    for looked, verdict in ((True, "dropped"), (False, "send")):
        guard = ParkedSetpointGuard()
        _shown(guard)
        guard.observe(HEAD_A, MODE_HEAT, 74.5, F_GRID, 5.0)
        guard.observe(HEAD_A, MODE_OFF, 74.5, F_GRID, 30.0)
        if looked:
            guard.settled(HEAD_A)
        assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 60.0) == verdict
    guard.settled(HEAD_B)
    assert guard.allow(HEAD_B, 68.0, 74.5, F_GRID, 0.0) == "send"


def test_a_dry_the_room_holds_is_its_persons_outside_the_wake_window_only() -> None:
    """Outside the wake window, a report of a Dry the room holds starts a run that puts nothing
    in doubt: back at the old setpoint after it, sent once more, and the doubt still unused.
    Inside the window it is any turn-on: a head can wake in its last mode."""
    guard = ParkedSetpointGuard()
    _shown(guard)
    assert guard.observe(HEAD_A, "dry", 74.5, F_GRID, 100.0, held=True) is False
    guard.wants(HEAD_A, False)
    guard.observe(HEAD_A, MODE_OFF, 74.5, F_GRID, 400.0)
    guard.wants(HEAD_A, True)
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 460.0) == "send"
    guard.sent(HEAD_A, 68.0, 460.0, 74.5)
    guard.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 461.0)
    guard.observe(HEAD_A, MODE_OFF, 74.5, F_GRID, 900.0)
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 960.0) == "send"
    unheld = ParkedSetpointGuard()
    _shown(unheld)
    unheld.observe(HEAD_A, "dry", 74.5, F_GRID, 100.0)
    unheld.observe(HEAD_A, MODE_OFF, 74.5, F_GRID, 400.0)
    assert unheld.allow(HEAD_A, 68.0, 74.5, F_GRID, 460.0) == "send"
    unheld.sent(HEAD_A, 68.0, 460.0, 74.5)
    unheld.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 461.0)
    unheld.observe(HEAD_A, MODE_OFF, 74.5, F_GRID, 900.0)
    assert unheld.allow(HEAD_A, 68.0, 74.5, F_GRID, 960.0) == "dropped"
    soon = ParkedSetpointGuard()
    _shown(soon)
    assert soon.observe(HEAD_A, "dry", 68.0, F_GRID, 5.0, held=True) is False
    soon.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 30.0)
    assert soon.allow(HEAD_A, 66.0, 68.0, F_GRID, 100.0) == "send"
    soon.sent(HEAD_A, 66.0, 100.0, 68.0)
    soon.observe(HEAD_A, MODE_OFF, 66.0, F_GRID, 101.0)
    assert soon.observe(HEAD_A, "dry", 66.0, F_GRID, 105.0, held=True) is True


def test_every_report_of_a_woken_run_is_a_wake_until_the_run_ends() -> None:
    """The report that stops a woken head and every later one of that run are a wake; once
    the head is off, gone, or run by MXZ, a report is a person's again."""
    for end in (MODE_OFF, "unavailable", "active"):
        guard = ParkedSetpointGuard()
        _sent(guard, 68.0, at=0.0)
        assert guard.observe(HEAD_A, MODE_HEAT, 74.5, F_GRID, 5.0) is True
        assert guard.waking(HEAD_A) is True
        assert guard.observe(HEAD_A, MODE_HEAT, 72.0, F_GRID, 6.0) is False
        assert guard.waking(HEAD_A) is True
        if end == "active":
            guard.active(HEAD_A)
        else:
            guard.observe(HEAD_A, end, None, F_GRID, 30.0)
        assert guard.waking(HEAD_A) is False
        assert guard.observe(HEAD_A, MODE_HEAT, 72.0, F_GRID, 3600.0) is False
        assert guard.waking(HEAD_A) is False
    assert ParkedSetpointGuard().waking(HEAD_B) is False


@pytest.mark.parametrize(
    "gone",
    ["dropout", "woke", "run", "active", "person_in_window", "no_setpoint"],
)
def test_a_write_given_up_before_it_was_shown_is_due_at_its_echo_wait_not_before(gone: str) -> None:
    """Two writes the head never showed, 68 then 67. However the guard stops waiting for them
    (the head drops out, wakes, is run by someone, is run by MXZ, is turned on at a third
    setpoint in the window, or is run while no setpoint is wanted), each can still land until
    ECHO_TIMEOUT after it went out, so its copies stay until then (``due``), and not a moment
    longer. (Review 8 finding 1a, SM-11 path (i): until fix 8 they were handed back at once.)"""
    guard = ParkedSetpointGuard()
    guard.watch(HEAD_A)
    _sent(guard, 68.0, at=0.0)
    guard.wrote(HEAD_A, 68.0, 0.0)
    assert guard.allow(HEAD_A, 67.0, 74.5, F_GRID, 2.0) == "send"
    guard.sent(HEAD_A, 67.0, 2.0, 74.5)
    guard.wrote(HEAD_A, 67.0, 2.0)
    if gone == "dropout":
        guard.observe(HEAD_A, "unavailable", None, F_GRID, 10.0)
    elif gone == "woke":
        assert guard.observe(HEAD_A, MODE_HEAT, 74.5, F_GRID, 5.0) is True
    elif gone == "run":
        guard.observe(HEAD_A, MODE_HEAT, 74.5, F_GRID, 30.0)
    elif gone == "active":
        guard.active(HEAD_A)
    elif gone == "person_in_window":
        guard.observe(HEAD_A, MODE_HEAT, 71.0, F_GRID, 5.0)
    else:
        guard.wants(HEAD_A, False)
        guard.observe(HEAD_A, MODE_HEAT, 74.5, F_GRID, 5.0)
    outstanding = (68.0, 67.0)
    assert guard.lapsed(HEAD_A, outstanding, 30.0) == ()
    assert guard.lapsed(HEAD_A, outstanding, ECHO_TIMEOUT - 1) == ()
    assert guard.lapsed(HEAD_A, outstanding, ECHO_TIMEOUT) == (68.0,)
    assert guard.lapsed(HEAD_A, outstanding, ECHO_TIMEOUT + 2) == (68.0, 67.0)
    assert guard.next_due(HEAD_A, outstanding, 30.0) == time_approx(ECHO_TIMEOUT)
    # Given up is no different from waited for: the expiry is the write's own.
    assert guard.expire(HEAD_A, ECHO_TIMEOUT + 2) is False


def test_a_refused_write_is_due_at_its_echo_wait_as_any_other() -> None:
    """The guard times a refused value as any other, and the refusal stops the head once. (On an
    ESPHome head MXZ's write memory keeps nothing of a refused call, which never went out:
    HeadDrivers.unsent. The guard's timing is the same either way, so a value the memory does
    hold, such as an earlier write of it that went out, still ends at its echo wait.)"""
    guard = ParkedSetpointGuard()
    guard.watch(HEAD_A)
    _sent(guard, 68.0, at=0.0)
    guard.wrote(HEAD_A, 68.0, 0.0)
    assert guard.allow(HEAD_A, 67.0, 74.5, F_GRID, 2.0) == "send"
    guard.sent(HEAD_A, 67.0, 2.0, 74.5)
    guard.wrote(HEAD_A, 67.0, 2.0)
    assert guard.stop(HEAD_A) is True
    assert guard.stop(HEAD_A) is False
    assert guard.lapsed(HEAD_A, (68.0, 67.0), ECHO_TIMEOUT + 1) == (68.0,)
    assert guard.lapsed(HEAD_A, (68.0, 67.0), ECHO_TIMEOUT + 2) == (68.0, 67.0)


def test_a_shown_write_stops_nothing_however_the_head_leaves_off_later() -> None:
    """The head showed the last write: nothing waits for it, so nothing expires it."""
    guard = ParkedSetpointGuard()
    _shown(guard)
    guard.observe(HEAD_A, "unavailable", None, F_GRID, 10.0)
    guard.active(HEAD_A)
    assert guard.expire(HEAD_A, 10 * ECHO_TIMEOUT) is False


def test_a_new_run_starts_with_no_excuse() -> None:
    """A turn-on in doubt that ends at the old setpoint is excused there, but a new run
    before MXZ looks again (outside the wake window, with no setpoint wanted) is someone's
    run of its own: back at the old setpoint after it is the second doubt."""
    guard = ParkedSetpointGuard()
    _shown(guard)
    guard.observe(HEAD_A, MODE_HEAT, 74.5, F_GRID, 5.0)
    guard.observe(HEAD_A, MODE_OFF, 74.5, F_GRID, 30.0)
    guard.observe(HEAD_A, MODE_HEAT, 74.5, F_GRID, 40.0)
    guard.observe(HEAD_A, MODE_OFF, 74.5, F_GRID, 50.0)
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 60.0) == "dropped"
    same = ParkedSetpointGuard()
    _shown(same)
    same.observe(HEAD_A, MODE_HEAT, 74.5, F_GRID, 5.0)
    same.observe(HEAD_A, MODE_HEAT, 73.0, F_GRID, 20.0)
    same.observe(HEAD_A, MODE_HEAT, 74.5, F_GRID, 25.0)
    same.observe(HEAD_A, MODE_OFF, 74.5, F_GRID, 30.0)
    assert same.allow(HEAD_A, 68.0, 74.5, F_GRID, 60.0) == "send"


@pytest.mark.parametrize(
    ("mode", "attributes", "takes"),
    [
        (MODE_OFF, {"supported_features": SINGLE, "temperature": 74.5}, True),
        (MODE_OFF, {"supported_features": SINGLE, "temperature": "74.5"}, True),
        (MODE_OFF, {"supported_features": SINGLE, "temperature": None}, False),
        (MODE_OFF, {"supported_features": SINGLE}, False),
        (MODE_OFF, {"supported_features": RANGE, "temperature": 74.5}, False),
        (MODE_OFF, {"supported_features": RANGE_ONLY, "temperature": 74.5}, False),
        (MODE_OFF, {"supported_features": NO_SETPOINT, "temperature": 74.5}, False),
        (MODE_HEAT, {"supported_features": SINGLE, "temperature": 74.5}, False),
        (MODE_FAN_ONLY, {"supported_features": SINGLE, "temperature": 74.5}, False),
        (None, {"supported_features": SINGLE, "temperature": 74.5}, False),
        (MODE_OFF, None, False),
    ],
)
def test_only_a_single_setpoint_head_off_and_showing_a_setpoint_takes_a_parked_one(
    mode: str | None, attributes: dict[str, Any] | None, takes: bool,
) -> None:
    """The heads the parked setpoint and its write deadlines are for (review 8 finding 5a): a
    head that shows no setpoint while off is never sent one, so it is not one of them."""
    assert grid_module.takes_parked_setpoint(mode, attributes) is takes
    if not takes:
        assert parked_setpoint_call(68.0, mode=mode, attributes=attributes, grid=F_GRID) is None


# ---------------------------------------------------------------------------
# Review fix 8 (review 8, findings 1 to 3 and A): a setpoint MXZ sent a head it parks with one is
# due ECHO_TIMEOUT after MXZ last sent it, or after the start for one sent before it, whatever
# later look finds it (until fix 8, ECHO_TIMEOUT after the first look that found it given up)
# ---------------------------------------------------------------------------


def test_a_value_is_due_echo_timeout_after_mxz_last_sent_it() -> None:
    guard = ParkedSetpointGuard()
    guard.watch(HEAD_A)
    guard.wrote(HEAD_A, 70.0, 0.0)
    assert guard.lapsed(HEAD_A, (70.0,), 0.0) == ()
    assert guard.lapsed(HEAD_A, (70.0,), ECHO_TIMEOUT - 1) == ()
    assert guard.lapsed(HEAD_A, (70.0,), ECHO_TIMEOUT) == (70.0,)
    # Found by a look an hour later, it is due then: the hour does not start a new wait.
    assert guard.lapsed(HEAD_A, (70.0,), 60 * ECHO_TIMEOUT) == (70.0,)


def test_only_a_watched_head_has_due_values() -> None:
    """A head MXZ never found taking a parked setpoint this run (a cloud or generic head, one off
    ESPHome, one that shows no setpoint while off) keeps every value, as MXZ's write memory
    always has."""
    guard = ParkedSetpointGuard()
    guard.wrote(HEAD_B, 70.0, 0.0)
    for clock in (0.0, ECHO_TIMEOUT, 10 * ECHO_TIMEOUT):
        assert guard.lapsed(HEAD_B, (70.0,), clock) == ()
        assert guard.next_due(HEAD_B, (70.0,), clock) is None
    assert guard.watching(HEAD_B) is False
    guard.watch(HEAD_A)
    assert guard.watching(HEAD_A) is True
    guard.wrote(HEAD_A, 70.0, 0.0)
    assert guard.lapsed(HEAD_A, (70.0,), ECHO_TIMEOUT) == (70.0,)
    assert guard.lapsed(HEAD_B, (70.0,), 20 * ECHO_TIMEOUT) == ()


def test_each_value_is_timed_from_its_own_last_write() -> None:
    guard = ParkedSetpointGuard()
    guard.watch(HEAD_A)
    guard.wrote(HEAD_A, 70.0, 0.0)
    guard.wrote(HEAD_A, 68.0, 30.0)
    assert guard.lapsed(HEAD_A, (70.0, 68.0), ECHO_TIMEOUT - 1) == ()
    assert guard.lapsed(HEAD_A, (70.0, 68.0), ECHO_TIMEOUT) == (70.0,)
    assert guard.lapsed(HEAD_A, (70.0, 68.0), 30.0 + ECHO_TIMEOUT - 1) == (70.0,)
    assert guard.lapsed(HEAD_A, (70.0, 68.0), 30.0 + ECHO_TIMEOUT) == (70.0, 68.0)
    assert guard.next_due(HEAD_A, (70.0, 68.0), 10.0) == time_approx(ECHO_TIMEOUT)
    assert guard.next_due(HEAD_A, (68.0,), 10.0) == time_approx(30.0 + ECHO_TIMEOUT)


def test_a_value_written_again_is_timed_from_the_later_write() -> None:
    """MXZ writes 70 again 50 s after the first: either can still land until ECHO_TIMEOUT after
    the second. A write to another head changes nothing here."""
    guard = ParkedSetpointGuard()
    guard.watch(HEAD_A)
    guard.wrote(HEAD_A, 70.0, 0.0)
    guard.wrote(HEAD_A, 70.0, 50.0)
    assert guard.lapsed(HEAD_A, (70.0,), ECHO_TIMEOUT) == ()
    assert guard.lapsed(HEAD_A, (70.0,), 50.0 + ECHO_TIMEOUT - 1) == ()
    assert guard.lapsed(HEAD_A, (70.0,), 50.0 + ECHO_TIMEOUT) == (70.0,)
    guard.wrote(HEAD_B, 70.0, 100.0)
    assert guard.lapsed(HEAD_A, (70.0,), 50.0 + ECHO_TIMEOUT) == (70.0,)


def test_a_value_from_before_the_start_is_timed_from_the_start() -> None:
    """A reload or restart starts the guard afresh: a value MXZ's write memory kept from before
    it was sent before the start, so it is due ECHO_TIMEOUT after the start, whenever the head
    is first found taking a parked setpoint; one sent again after the start is timed from that
    write."""
    guard = ParkedSetpointGuard(started=100.0)
    guard.watch(HEAD_A)
    assert guard.lapsed(HEAD_A, (70.0,), 100.0 + ECHO_TIMEOUT - 1) == ()
    assert guard.lapsed(HEAD_A, (70.0,), 100.0 + ECHO_TIMEOUT) == (70.0,)
    guard.wrote(HEAD_A, 68.0, 150.0)
    assert guard.lapsed(HEAD_A, (70.0, 68.0), 100.0 + ECHO_TIMEOUT) == (70.0,)
    assert guard.lapsed(HEAD_A, (70.0, 68.0), 150.0 + ECHO_TIMEOUT) == (70.0, 68.0)
    assert guard.next_due(HEAD_A, (70.0, 68.0), 120.0) == time_approx(100.0 + ECHO_TIMEOUT)


def test_the_next_look_is_the_earliest_of_an_unshown_write_and_a_due_value() -> None:
    """The guard's one wakeup per head: the first moment a value is due or the parked write
    waited for has gone unshown for ECHO_TIMEOUT; None when nothing waits."""
    guard = ParkedSetpointGuard()
    guard.watch(HEAD_A)
    assert guard.next_due(HEAD_A, (), 0.0) is None
    guard.wrote(HEAD_A, 70.0, 0.0)
    _sent(guard, 68.0, at=20.0)
    guard.wrote(HEAD_A, 68.0, 20.0)
    assert guard.next_due(HEAD_A, (70.0, 68.0), 30.0) == time_approx(ECHO_TIMEOUT)
    assert guard.next_due(HEAD_A, (68.0,), 30.0) == time_approx(20.0 + ECHO_TIMEOUT)
    # Past due: the look that asks has already acted on it, so it asks for no wakeup for it
    # (one it could not act on must not wake the head again at once, in a loop).
    assert guard.next_due(HEAD_A, (70.0,), 100.0) is None
    assert guard.next_due(HEAD_A, (70.0, 68.0), 70.0) == time_approx(20.0 + ECHO_TIMEOUT)
    assert guard.expire(HEAD_A, 20.0 + ECHO_TIMEOUT) is True
    assert guard.next_due(HEAD_A, (), 20.0 + ECHO_TIMEOUT) is None


def test_a_due_value_the_head_also_shows_asks_for_no_wakeup_again() -> None:
    """The head shows 70 and MXZ's write memory also holds a later 70 with no copy left. Once
    70's echo wait has ended, the look forgets that later entry and keeps the first (review 9
    finding 2, as the model's Abandon; until fix round 9 the later entry was left), and the
    wakeup it asks for is the next end still to come, never one already past: a wakeup that
    could act on nothing must not run again at once, in a loop."""
    memory = HeadWriteMemory.restored(8, [[70.0, 0], [68.0, 1], [70.0, 0]])
    assert memory is not None
    memories = {"temperature": memory}
    guard = ParkedSetpointGuard()
    guard.watch(HEAD_A)
    guard.wrote(HEAD_A, 70.0, 0.0)
    guard.wrote(HEAD_A, 68.0, 50.0)
    outstanding = writes_outstanding(memories, "temperature")
    assert outstanding == (68.0, 70.0)
    assert guard.lapsed(HEAD_A, outstanding, ECHO_TIMEOUT) == (70.0,)
    assert writes_expired(memories, "temperature", 70.0) is True
    assert memory.record() == [[70.0, 0], [68.0, 1]]
    # Asked with what was outstanding before the look, or with what is left: the same answer.
    left = writes_outstanding(memories, "temperature")
    assert left == (68.0,)
    for values in (outstanding, left):
        assert guard.next_due(HEAD_A, values, ECHO_TIMEOUT) == time_approx(50.0 + ECHO_TIMEOUT)
        assert guard.next_due(HEAD_A, values, 50.0 + ECHO_TIMEOUT) is None


def test_a_value_can_land_until_its_echo_wait_ends_and_only_on_a_watched_head() -> None:
    """SM-11 path (ii): a report does not pass a write of a value that can still land
    (``ParkedSetpointGuard.landing``), ECHO_TIMEOUT after MXZ last sent it, or after the start
    for one sent before it; never on a head the guard does not watch."""
    guard = ParkedSetpointGuard(100.0)
    guard.wrote(HEAD_A, 70.0, 110.0)
    assert guard.landing(HEAD_A, 70.0, 111.0) is False
    guard.watch(HEAD_A)
    assert guard.landing(HEAD_A, 70.0, 110.0 + ECHO_TIMEOUT - 1) is True
    assert guard.landing(HEAD_A, 70.0, 110.0 + ECHO_TIMEOUT) is False
    # A value from before the start.
    assert guard.landing(HEAD_A, 72.0, 100.0 + ECHO_TIMEOUT - 1) is True
    assert guard.landing(HEAD_A, 72.0, 100.0 + ECHO_TIMEOUT) is False


# Review 10 finding 1. A call the head refused never went out (``ParkedSetpointGuard.unsent``): the
# echo wait of its value is what it was before the call, so a refused retry never keeps an
# earlier lost write of the value waiting.


def test_a_refused_retry_leaves_the_echo_wait_of_an_earlier_write_of_its_value() -> None:
    guard = ParkedSetpointGuard()
    guard.watch(HEAD_A)
    guard.wrote(HEAD_A, 72.0, 0.0)
    guard.wrote(HEAD_A, 72.0, 40.0)
    guard.unsent(HEAD_A, 72.0)
    assert guard.landing(HEAD_A, 72.0, ECHO_TIMEOUT - 1) is True
    assert guard.landing(HEAD_A, 72.0, ECHO_TIMEOUT) is False
    assert guard.lapsed(HEAD_A, (72.0,), ECHO_TIMEOUT) == (72.0,)
    assert guard.next_due(HEAD_A, (72.0,), 40.0) == time_approx(ECHO_TIMEOUT)


def test_twenty_refused_retries_leave_the_wait_where_the_write_that_went_out_put_it() -> None:
    guard = ParkedSetpointGuard()
    guard.watch(HEAD_A)
    guard.wrote(HEAD_A, 72.0, 0.0)
    for retry in range(1, 21):
        guard.wrote(HEAD_A, 72.0, 30.0 * retry)
        guard.unsent(HEAD_A, 72.0)
    assert guard.lapsed(HEAD_A, (72.0,), ECHO_TIMEOUT) == (72.0,)


def test_a_refused_first_write_of_a_value_leaves_it_timed_from_the_start() -> None:
    """A value with no write that went out this run (kept from before the start, or never
    written) is timed from the start, as before the refused call."""
    guard = ParkedSetpointGuard(100.0)
    guard.watch(HEAD_A)
    guard.wrote(HEAD_A, 70.0, 140.0)
    guard.unsent(HEAD_A, 70.0)
    assert guard.landing(HEAD_A, 70.0, 100.0 + ECHO_TIMEOUT - 1) is True
    assert guard.landing(HEAD_A, 70.0, 100.0 + ECHO_TIMEOUT) is False


def test_an_unsent_value_changes_only_the_last_write_and_only_once() -> None:
    """Only the call just sent can be the one refused: a value other than the last write's, a
    second refusal of the same call, or another head, changes nothing."""
    guard = ParkedSetpointGuard()
    guard.watch(HEAD_A)
    guard.watch(HEAD_B)
    guard.wrote(HEAD_A, 70.0, 0.0)
    guard.wrote(HEAD_A, 72.0, 10.0)
    guard.unsent(HEAD_A, 70.0)
    assert guard.landing(HEAD_A, 70.0, ECHO_TIMEOUT - 1) is True
    assert guard.landing(HEAD_A, 72.0, 10.0 + ECHO_TIMEOUT - 1) is True
    guard.wrote(HEAD_A, 72.0, 30.0)
    guard.unsent(HEAD_A, 72.0)
    guard.unsent(HEAD_A, 72.0)
    assert guard.landing(HEAD_A, 72.0, 10.0 + ECHO_TIMEOUT - 1) is True
    assert guard.landing(HEAD_A, 72.0, 10.0 + ECHO_TIMEOUT) is False
    guard.unsent(HEAD_B, 72.0)
    assert guard.landing(HEAD_A, 72.0, 10.0 + ECHO_TIMEOUT - 1) is True


# Review 11 finding 2. A call that would run the head (``active``) and is refused never went out
# on an ESPHome head (``refused_run``): the guard's record of the head is what it was before it.


def test_a_refused_run_leaves_a_parked_write_waited_for_and_its_wake_window() -> None:
    guard = ParkedSetpointGuard()
    _sent(guard)
    guard.active(HEAD_A)
    guard.refused_run(HEAD_A)
    # The head turns on at its old setpoint inside the window: the write woke it.
    assert guard.observe(HEAD_A, MODE_HEAT, 74.5, F_GRID, 5.0) is True
    assert guard.waking(HEAD_A) is True
    assert guard.allow(HEAD_A, 66.0, 74.5, F_GRID, 300.0) == "hold"


def test_a_refused_run_leaves_the_echo_wait_of_an_ignored_write() -> None:
    guard = ParkedSetpointGuard()
    _sent(guard)
    for at in (25.0, 55.0):
        guard.active(HEAD_A)
        guard.refused_run(HEAD_A)
        assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, at) == "hold"
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, ECHO_TIMEOUT) == "ignored"


def test_a_refused_run_leaves_a_woken_run_woken() -> None:
    guard = ParkedSetpointGuard()
    _sent(guard)
    assert guard.observe(HEAD_A, MODE_HEAT, 74.5, F_GRID, 2.0) is True
    guard.active(HEAD_A)
    guard.refused_run(HEAD_A)
    assert guard.waking(HEAD_A) is True
    # A run that goes out ends it, as before.
    guard.active(HEAD_A)
    assert guard.waking(HEAD_A) is False


def test_a_refused_run_leaves_the_setpoint_from_before_the_last_write_in_doubt() -> None:
    guard = ParkedSetpointGuard()
    _sent(guard)
    assert guard.allow(HEAD_A, 68.0, 68.0, F_GRID, WAKE_WINDOW + 1) == "hold"
    # Back at 74.5: the run's one doubt, and the write once more.
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, WAKE_WINDOW + 2) == "send"
    guard.sent(HEAD_A, 68.0, WAKE_WINDOW + 2, 74.5)
    assert guard.allow(HEAD_A, 68.0, 68.0, F_GRID, 2 * WAKE_WINDOW + 4) == "hold"
    guard.active(HEAD_A)
    guard.refused_run(HEAD_A)
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 2 * WAKE_WINDOW + 6) == "dropped"


def test_a_refused_run_puts_back_only_the_last_run_and_only_once() -> None:
    """Only the call just sent can be the one refused: with no run before it, a second refusal of
    the same call, or another head, nothing changes; after two runs, the record is the one the
    second found."""
    guard = ParkedSetpointGuard()
    _sent(guard)
    _sent(guard, head=HEAD_B)
    guard.refused_run(HEAD_A)
    guard.active(HEAD_A)
    guard.active(HEAD_A)
    guard.refused_run(HEAD_A)
    guard.refused_run(HEAD_B)
    assert guard.observe(HEAD_A, MODE_HEAT, 74.5, F_GRID, 5.0) is False
    assert guard.observe(HEAD_B, MODE_HEAT, 74.5, F_GRID, 5.0) is True
    later = ParkedSetpointGuard()
    _sent(later)
    later.active(HEAD_A)
    later.refused_run(HEAD_A)
    later.refused_run(HEAD_A)
    assert later.observe(HEAD_A, MODE_HEAT, 74.5, F_GRID, 5.0) is True


# Review 12 finding 2. While a refused call that would have run the head was out, the room can
# stop wanting a setpoint of the head (``wants``) and the head can report off or drop out. The
# record put back is the one from before the call with those applied, as if the call had never
# been made: ``refused_run`` never undoes them.


def test_a_refused_run_keeps_what_the_room_wants_now() -> None:
    guard = ParkedSetpointGuard()
    _sent(guard)
    guard.active(HEAD_A)
    guard.wants(HEAD_A, False)
    guard.refused_run(HEAD_A)
    # The room wants no setpoint of the head: a run at its old setpoint is its person's.
    assert guard.observe(HEAD_A, MODE_HEAT, 74.5, F_GRID, 5.0) is False
    assert guard.waking(HEAD_A) is False
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 300.0) == "send"


def test_a_refused_run_keeps_a_woken_run_that_ended_while_the_call_was_out() -> None:
    guard = ParkedSetpointGuard()
    _sent(guard)
    assert guard.observe(HEAD_A, MODE_DRY, 74.5, F_GRID, 2.0) is True
    guard.active(HEAD_A)
    guard.observe(HEAD_A, MODE_OFF, 74.5, F_GRID, 3.0)
    guard.refused_run(HEAD_A)
    assert guard.waking(HEAD_A) is False
    # Gone from sight while the call was out: the woken run is over too.
    gone = ParkedSetpointGuard()
    _sent(gone)
    assert gone.observe(HEAD_A, MODE_DRY, 74.5, F_GRID, 2.0) is True
    gone.active(HEAD_A)
    gone.observe(HEAD_A, "unavailable", None, F_GRID, 3.0)
    gone.refused_run(HEAD_A)
    assert gone.waking(HEAD_A) is False


def test_a_refused_run_keeps_a_parked_write_the_head_showed_while_the_call_was_out() -> None:
    """Off at the parked write while the call was out: the head has taken it, so it is no longer
    waited for and nothing ignores it."""
    guard = ParkedSetpointGuard()
    _sent(guard)
    guard.active(HEAD_A)
    guard.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 3.0)
    guard.refused_run(HEAD_A)
    assert guard.expire(HEAD_A, ECHO_TIMEOUT + 5) is False
    assert guard.allow(HEAD_A, 68.0, 68.0, F_GRID, ECHO_TIMEOUT + 5) == "hold"
    # Still the run's own record otherwise: back at 74.5 is in doubt, as before the call.
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, ECHO_TIMEOUT + 6) == "send"


# ---------------------------------------------------------------------------
# What the guard did, as a tester reads it (Discussion #166, Dan's 3.24.0b1 report: "there's no
# way to tell from the plan sensor whether a parked write happened, was refused, or silently
# didn't fire"). ``ParkedSetpointGuard.status`` reads the guard's record of a head; it decides
# nothing. Each expectation is the transition named in the test, worked out by hand.
# ---------------------------------------------------------------------------


class _Wall:
    """A wall clock the test sets: ISO strings with no relation to the guard's monotonic clock,
    so a time read from that clock instead can't pass."""

    def __init__(self) -> None:
        self.now = "2030-01-01T00:00:00+00:00"

    def __call__(self) -> str:
        return self.now


def _watched() -> tuple[ParkedSetpointGuard, _Wall]:
    wall = _Wall()
    return ParkedSetpointGuard(wall=wall), wall


def _view(guard: ParkedSetpointGuard, head: str = HEAD_A) -> tuple[Any, ...] | None:
    status = guard.status(head)
    if status is None:
        return None
    return (status.status, status.value, status.sent_at, status.shown_at, status.stopped_reason)


SENT_AT = "2030-01-01T08:00:00+00:00"
SHOWN_AT = "2030-01-01T08:00:02+00:00"


def _sent_at(guard: ParkedSetpointGuard, wall: _Wall, value: float = 68.0, at: float = 0.0) -> None:
    wall.now = SENT_AT
    assert guard.allow(HEAD_A, value, 74.5, F_GRID, at) == "send"
    guard.sent(HEAD_A, value, at, 74.5)


def test_no_parked_write_decided_shows_nothing() -> None:
    """Told only what every local head is told (the room's wants, a report, MXZ running it, a
    watch), or parked on a head that takes no bare setpoint: no record to show."""
    guard, _wall = _watched()
    guard.wants(HEAD_A, True)
    guard.watch(HEAD_A)
    guard.observe(HEAD_A, MODE_OFF, 74.5, F_GRID, 1.0)
    guard.active(HEAD_A)
    guard.settled(HEAD_A, None)
    assert _view(guard) is None
    assert _view(guard, HEAD_B) is None


def test_a_sent_write_reads_sent_then_shown_when_the_head_shows_it_off() -> None:
    guard, wall = _watched()
    _sent_at(guard, wall)
    assert _view(guard) == ("sent", 68.0, SENT_AT, None, None)
    wall.now = SHOWN_AT
    guard.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 2.0)
    assert _view(guard) == ("shown", 68.0, SENT_AT, SHOWN_AT, None)
    # The next park finds the head at the target: still the write it showed, not "not needed".
    wall.now = "2030-01-01T09:00:00+00:00"
    guard.settled(HEAD_A, 68.0)
    assert guard.allow(HEAD_A, 68.0, 68.0, F_GRID, 300.0) == "hold"
    assert _view(guard) == ("shown", 68.0, SENT_AT, SHOWN_AT, None)


def test_a_write_whose_report_was_missed_reads_shown_when_the_next_park_sees_it() -> None:
    guard, wall = _watched()
    _sent_at(guard, wall)
    wall.now = SHOWN_AT
    assert guard.allow(HEAD_A, 67.0, 68.0, F_GRID, 30.0) == "send"
    # Shown, then the next value went out: the record follows the newest write.
    assert _view(guard) == ("shown", 68.0, SENT_AT, SHOWN_AT, None)
    later = "2030-01-01T08:00:30+00:00"
    wall.now = later
    guard.sent(HEAD_A, 67.0, 30.0, 68.0)
    assert _view(guard) == ("sent", 67.0, later, None, None)


def test_a_park_while_the_write_is_unshown_reads_held() -> None:
    guard, wall = _watched()
    _sent_at(guard, wall)
    wall.now = "2030-01-01T08:00:20+00:00"
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 20.0) == "hold"
    assert _view(guard) == ("held", 68.0, SENT_AT, None, None)
    # Shown after all: shown, at the time it showed.
    wall.now = SHOWN_AT
    guard.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 25.0)
    assert _view(guard) == ("shown", 68.0, SENT_AT, SHOWN_AT, None)


def test_a_head_already_at_the_target_reads_not_needed() -> None:
    guard, _wall = _watched()
    guard.settled(HEAD_A, 68.0)
    assert _view(guard) == ("not_needed", 68.0, None, None, None)
    # The guard's own at-target branch reads the same.
    other, _ = _watched()
    assert other.allow(HEAD_A, 68.0, 68.0, F_GRID, 0.0) == "hold"
    assert _view(other) == ("not_needed", 68.0, None, None, None)


def test_a_new_target_the_head_already_shows_after_a_shown_write_reads_not_needed() -> None:
    guard, wall = _watched()
    _sent_at(guard, wall)
    guard.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 2.0)
    guard.settled(HEAD_A, 66.0)
    assert _view(guard) == ("not_needed", 66.0, None, None, None)


def test_an_unshown_write_mxz_ran_past_reads_not_needed_once_the_head_shows_the_target() -> None:
    """MXZ ran the head before it showed the parked write; parked again at the target, nothing
    was sent for it, so the record does not claim a write still waits."""
    guard, wall = _watched()
    _sent_at(guard, wall)
    guard.active(HEAD_A)
    guard.settled(HEAD_A, 68.0)
    assert _view(guard) == ("not_needed", 68.0, None, None, None)


def test_a_refused_write_reads_stopped_refused() -> None:
    guard, wall = _watched()
    _sent_at(guard, wall)
    assert guard.stop(HEAD_A) is True
    assert _view(guard) == ("stopped", 68.0, SENT_AT, None, "refused")


def test_a_write_never_shown_reads_stopped_ignored_from_the_park_or_the_wakeup() -> None:
    guard, wall = _watched()
    _sent_at(guard, wall)
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, ECHO_TIMEOUT) == "ignored"
    assert _view(guard) == ("stopped", 68.0, SENT_AT, None, "ignored")
    woken, wall = _watched()
    _sent_at(woken, wall)
    assert woken.expire(HEAD_A, ECHO_TIMEOUT) is True
    assert _view(woken) == ("stopped", 68.0, SENT_AT, None, "ignored")


def test_a_head_that_wakes_from_a_write_reads_stopped_woke() -> None:
    guard, wall = _watched()
    _sent_at(guard, wall)
    assert guard.observe(HEAD_A, MODE_HEAT, 68.0, F_GRID, 3.0) is True
    assert _view(guard) == ("stopped", 68.0, SENT_AT, None, "woke")


def test_a_head_back_at_its_old_setpoint_a_second_time_reads_stopped_dropped() -> None:
    guard, wall = _watched()
    _sent_at(guard, wall)
    wall.now = SHOWN_AT
    guard.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 1.0)
    guard.observe(HEAD_A, MODE_OFF, 74.5, F_GRID, 5.0)
    second = "2030-01-01T08:01:05+00:00"
    wall.now = second
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 65.0) == "send"
    guard.sent(HEAD_A, 68.0, 65.0, 74.5)
    third = "2030-01-01T08:01:06+00:00"
    wall.now = third
    guard.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 66.0)
    assert _view(guard) == ("shown", 68.0, second, third, None)
    guard.observe(HEAD_A, MODE_OFF, 74.5, F_GRID, 70.0)
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 130.0) == "dropped"
    assert _view(guard) == ("stopped", 68.0, second, third, "dropped")


def test_a_stopped_head_stays_stopped_whatever_comes_next() -> None:
    guard, wall = _watched()
    _sent_at(guard, wall)
    guard.stop(HEAD_A)
    guard.settled(HEAD_A, 66.0)
    assert guard.allow(HEAD_A, 66.0, 74.5, F_GRID, 500.0) == "hold"
    guard.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 501.0)
    guard.active(HEAD_A)
    assert _view(guard) == ("stopped", 68.0, SENT_AT, None, "refused")


def test_each_heads_record_is_its_own() -> None:
    guard, wall = _watched()
    _sent_at(guard, wall)
    guard.stop(HEAD_A)
    guard.settled(HEAD_B, 70.0)
    assert _view(guard, HEAD_A)[0] == "stopped"
    assert _view(guard, HEAD_B) == ("not_needed", 70.0, None, None, None)


def test_a_write_shown_after_the_head_left_off_reads_shown_and_stays_the_write_mxz_sent() -> None:
    """The head goes unavailable before it shows the write, so the guard stops waiting for it,
    then comes back off showing it: the write was shown, and a later park at the target keeps
    the write MXZ sent rather than reading ``not_needed`` with its time erased (independent
    review, round 1)."""
    guard, wall = _watched()
    _sent_at(guard, wall)
    guard.observe(HEAD_A, "unavailable", None, F_GRID, 1.0)
    assert _view(guard) == ("sent", 68.0, SENT_AT, None, None)
    wall.now = SHOWN_AT
    guard.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 2.0)
    assert _view(guard) == ("shown", 68.0, SENT_AT, SHOWN_AT, None)
    # Off again and again at it: shown once, at the first time.
    wall.now = "2030-01-01T08:00:09+00:00"
    guard.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 9.0)
    assert guard.allow(HEAD_A, 68.0, 68.0, F_GRID, 300.0) == "hold"
    guard.settled(HEAD_A, 68.0)
    assert _view(guard) == ("shown", 68.0, SENT_AT, SHOWN_AT, None)


def test_a_write_the_head_left_off_before_showing_stays_sent_while_it_shows_another_setpoint() -> None:
    """Back off at any other setpoint, the write was not shown: the record says only that it
    was sent, and the next park's write replaces it."""
    guard, wall = _watched()
    _sent_at(guard, wall)
    guard.observe(HEAD_A, "unavailable", None, F_GRID, 1.0)
    wall.now = SHOWN_AT
    guard.observe(HEAD_A, MODE_OFF, 74.5, F_GRID, 2.0)
    assert _view(guard) == ("sent", 68.0, SENT_AT, None, None)
    later = "2030-01-01T08:01:00+00:00"
    wall.now = later
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 60.0) == "send"
    guard.sent(HEAD_A, 68.0, 60.0, 74.5)
    assert _view(guard) == ("sent", 68.0, later, None, None)


def test_a_write_still_waited_for_reads_as_sent_when_the_target_moves_to_what_the_head_shows() -> None:
    """The target moves to the setpoint the head already shows while a write is still unshown:
    the guard still waits for that write, so the record stays on it rather than reading
    ``not_needed``, and the stop for it carries the write's value and time (independent review,
    round 2)."""
    guard, wall = _watched()
    _sent_at(guard, wall)
    wall.now = "2030-01-01T08:00:20+00:00"
    guard.settled(HEAD_A, 74.5)
    assert _view(guard) == ("sent", 68.0, SENT_AT, None, None)
    assert guard.expire(HEAD_A, ECHO_TIMEOUT) is True
    assert _view(guard) == ("stopped", 68.0, SENT_AT, None, "ignored")


def test_a_wake_after_the_target_moves_to_what_the_head_shows_carries_the_write_that_woke_it() -> None:
    guard, wall = _watched()
    _sent_at(guard, wall)
    guard.settled(HEAD_A, 74.5)
    assert guard.observe(HEAD_A, MODE_HEAT, 68.0, F_GRID, 3.0) is True
    assert _view(guard) == ("stopped", 68.0, SENT_AT, None, "woke")


def test_a_dropped_stop_after_a_park_found_another_target_carries_the_write_the_head_left() -> None:
    """The head showed the write of 68, the target then moved to 69, which the head showed, and
    the head went back to 74.5, the setpoint from before the 68, a second time: the stop is for
    the 68 write, so it carries that write's value and times, not the 69 nothing was sent for."""
    guard, wall = _watched()
    _sent_at(guard, wall)
    guard.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 1.0)
    guard.observe(HEAD_A, MODE_OFF, 74.5, F_GRID, 5.0)
    second = "2030-01-01T08:01:05+00:00"
    wall.now = second
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 65.0) == "send"
    guard.sent(HEAD_A, 68.0, 65.0, 74.5)
    third = "2030-01-01T08:01:06+00:00"
    wall.now = third
    guard.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 66.0)
    guard.observe(HEAD_A, MODE_OFF, 69.0, F_GRID, 100.0)
    guard.settled(HEAD_A, 69.0)
    assert _view(guard) == ("not_needed", 69.0, None, None, None)
    guard.observe(HEAD_A, MODE_OFF, 74.5, F_GRID, 200.0)
    assert guard.allow(HEAD_A, 69.0, 74.5, F_GRID, 201.0) == "dropped"
    assert _view(guard) == ("stopped", 68.0, second, third, "dropped")


def test_a_write_no_longer_waited_for_gives_way_to_not_needed_for_another_target() -> None:
    """The head left off before showing the write, so the guard no longer waits for it: a park
    that finds the head at another target reads ``not_needed``. Passes before and after the
    round-2 fix; it keeps that fix from holding the record on every unshown write."""
    guard, wall = _watched()
    _sent_at(guard, wall)
    guard.observe(HEAD_A, "unavailable", None, F_GRID, 1.0)
    guard.observe(HEAD_A, MODE_OFF, 66.0, F_GRID, 2.0)
    guard.settled(HEAD_A, 66.0)
    assert _view(guard) == ("not_needed", 66.0, None, None, None)


def test_a_write_after_the_head_was_found_at_the_target_reads_that_write() -> None:
    """A park found the head at the target, so the record reads ``not_needed``. The target then
    moves and a write goes out: the record reads that write, sent and then shown, not the
    target found before it (independent review, round 3)."""
    guard, wall = _watched()
    guard.settled(HEAD_A, 74.5)
    assert _view(guard) == ("not_needed", 74.5, None, None, None)
    _sent_at(guard, wall)
    assert _view(guard) == ("sent", 68.0, SENT_AT, None, None)
    wall.now = SHOWN_AT
    guard.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 2.0)
    assert _view(guard) == ("shown", 68.0, SENT_AT, SHOWN_AT, None)


def test_a_park_that_finds_the_head_back_at_a_shown_writes_value_reads_that_value() -> None:
    """The head showed the write of 68; a park then found it at 66, another target, and a later
    park finds it at 68 again with nothing sent: the record reads ``not_needed`` at 68, not the
    66 of the park before (independent review, round 3)."""
    guard, wall = _watched()
    _sent_at(guard, wall)
    wall.now = SHOWN_AT
    guard.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 2.0)
    guard.observe(HEAD_A, MODE_OFF, 66.0, F_GRID, 100.0)
    guard.settled(HEAD_A, 66.0)
    assert _view(guard) == ("not_needed", 66.0, None, None, None)
    guard.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 200.0)
    guard.settled(HEAD_A, 68.0)
    assert _view(guard) == ("not_needed", 68.0, None, None, None)


def test_a_shown_write_no_longer_reads_shown_once_the_head_is_on() -> None:
    """``shown`` and ``not_needed`` say what the head shows while off. Turned on by a person (a
    report of heat outside the wake window) or run by MXZ, it no longer does: no record, until
    the next park writes one (#198)."""
    guard, wall = _watched()
    _sent_at(guard, wall)
    wall.now = SHOWN_AT
    guard.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 2.0)
    assert _view(guard) == ("shown", 68.0, SENT_AT, SHOWN_AT, None)
    guard.observe(HEAD_A, MODE_HEAT, 70.0, F_GRID, WAKE_WINDOW + 10)
    assert _view(guard) is None
    # MXZ running the head clears a not_needed record the same way.
    other, _ = _watched()
    other.settled(HEAD_A, 68.0)
    assert _view(other) == ("not_needed", 68.0, None, None, None)
    other.active(HEAD_A)
    assert _view(other) is None


def test_a_write_not_shown_or_stopped_is_kept_when_the_head_is_on() -> None:
    """The negatives: a write the head never showed still reads ``sent`` while the head runs
    (it was sent, and never shown), a stop stands for the rest of the run, and a call MXZ makes
    that the head refuses puts back the record it had before."""
    guard, wall = _watched()
    _sent_at(guard, wall)
    guard.observe(HEAD_A, MODE_HEAT, 70.0, F_GRID, WAKE_WINDOW + 10)
    assert _view(guard) == ("sent", 68.0, SENT_AT, None, None)
    stopped, _ = _watched()
    stopped.stop(HEAD_A)
    stopped.observe(HEAD_A, MODE_HEAT, 70.0, F_GRID, WAKE_WINDOW + 10)
    assert _view(stopped)[0] == "stopped"
    refused, wall = _watched()
    _sent_at(refused, wall)
    wall.now = SHOWN_AT
    refused.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 2.0)
    refused.active(HEAD_A)
    assert _view(refused) is None
    refused.refused_run(HEAD_A)
    assert _view(refused) == ("shown", 68.0, SENT_AT, SHOWN_AT, None)
