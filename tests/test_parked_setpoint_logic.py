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

Each expectation is the rule stated here, worked out by hand, not read from the code. Every
head, room and value is invented.
"""

from __future__ import annotations

from typing import Any

import pytest

from custom_components.mxz_coordinator.const import (
    ENGAGE_SATISFIED,
    MODE_COOL,
    MODE_FAN_ONLY,
    MODE_HEAT,
    MODE_OFF,
)
from custom_components.mxz_coordinator.grid import Call, Grid, parked_setpoint_call
from custom_components.mxz_coordinator.parked_setpoint import (
    ECHO_TIMEOUT,
    WAKE_WINDOW,
    ParkedSetpointGuard,
)
from custom_components.mxz_coordinator.planner import SetpointSettings, head_command

SETTINGS = SetpointSettings(
    clamp_min=50.0, clamp_max=90.0, band=2.0, step=1.0,
    eco_cool=(76.0, 78.0), eco_heat=(59.0, 61.0),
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
        "mode": MODE_HEAT, "idle": MODE_OFF, "eco": False, "target": 70.0,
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
def test_a_dropout_forgets_the_wait_but_never_resends_the_same_value(mode: str | None) -> None:
    guard = ParkedSetpointGuard()
    _sent(guard)
    assert guard.observe(HEAD_A, mode, None, F_GRID, 3.0) is False
    # Back, still showing the old value: the same write is not tried again, and nothing stops.
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 10 * ECHO_TIMEOUT) == "hold"
    # A new target is a new write.
    assert guard.allow(HEAD_A, 67.0, 74.5, F_GRID, 10 * ECHO_TIMEOUT) == "send"


@pytest.mark.parametrize("mode", [MODE_HEAT, MODE_COOL, MODE_FAN_ONLY])
def test_a_head_that_leaves_off_just_after_a_write_woke_from_it(mode: str) -> None:
    guard = ParkedSetpointGuard()
    _sent(guard)
    assert guard.observe(HEAD_A, mode, 68.0, F_GRID, WAKE_WINDOW) is True
    assert guard.observe(HEAD_A, mode, 68.0, F_GRID, WAKE_WINDOW) is False
    assert guard.allow(HEAD_A, 66.0, 68.0, F_GRID, 1000.0) == "hold"


def test_a_head_that_shows_the_write_then_turns_on_in_the_window_woke_from_it() -> None:
    """A head can take the setpoint, report it off, and turn itself on a poll later."""
    guard = ParkedSetpointGuard()
    _sent(guard)
    assert guard.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 1.0) is False
    assert guard.observe(HEAD_A, MODE_HEAT, 68.0, F_GRID, 6.0) is True
    assert guard.allow(HEAD_A, 66.0, 68.0, F_GRID, 1000.0) == "hold"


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


def test_a_shown_write_that_goes_back_to_the_old_setpoint_stops_the_head_once() -> None:
    guard = ParkedSetpointGuard()
    _shown(guard)
    # Its next poll: off, the setpoint from before the write. Reports alone stop nothing.
    assert guard.observe(HEAD_A, MODE_OFF, 74.5, F_GRID, 5.0) is False
    # The next compute would send the same value again: the head dropped it, and is stopped.
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 65.0) == "dropped"
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 125.0) == "hold"
    assert guard.allow(HEAD_A, 66.0, 74.5, F_GRID, 1000.0) == "hold"
    assert guard.stop(HEAD_A) is False


def test_a_shown_write_dropped_on_the_heads_grid_stops_the_head() -> None:
    guard = ParkedSetpointGuard()
    assert guard.allow(HEAD_A, 64.0, 70.0, CN105, 0.0) == "send"
    guard.sent(HEAD_A, 64.0, 0.0, 70.0)
    guard.observe(HEAD_A, MODE_OFF, 64.4, CN105, 1.0)
    assert guard.allow(HEAD_A, 64.0, 69.8, CN105, 30.0) == "dropped"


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
    # And that one dropped back to the last kept value is a drop too.
    assert guard.allow(HEAD_A, 66.0, 68.0, F_GRID, 90.0) == "dropped"


def test_a_shown_write_changed_to_a_third_value_is_sent_once_more_then_a_drop_stops() -> None:
    """Someone set the parked head in Home Assistant: one write puts it back. A head that
    then drops that write too is stopped."""
    guard = ParkedSetpointGuard()
    _shown(guard)
    assert guard.allow(HEAD_A, 68.0, 71.0, F_GRID, 300.0) == "send"
    guard.sent(HEAD_A, 68.0, 300.0, 71.0)
    guard.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 301.0)
    assert guard.allow(HEAD_A, 68.0, 71.0, F_GRID, 360.0) == "dropped"


def test_mxz_running_the_head_after_a_shown_write_lets_it_be_written_again() -> None:
    guard = ParkedSetpointGuard()
    _shown(guard)
    guard.active(HEAD_A)
    # Parked again later, showing the setpoint MXZ ran it at: a fresh write, not a drop.
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 600.0) == "send"


def test_a_head_run_after_a_shown_write_does_not_read_as_a_drop_when_parked_again() -> None:
    """A person turns the head on well after the write and back to its old setpoint; MXZ parks
    it. Not a drop, and the same value is not sent again."""
    guard = ParkedSetpointGuard()
    _shown(guard)
    assert guard.observe(HEAD_A, MODE_HEAT, 74.5, F_GRID, 120.0) is False
    assert guard.observe(HEAD_A, MODE_OFF, 74.5, F_GRID, 200.0) is False
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 260.0) == "hold"
    assert guard.stop(HEAD_A) is True


def test_a_dropout_after_a_shown_write_does_not_read_as_a_drop() -> None:
    guard = ParkedSetpointGuard()
    _shown(guard)
    guard.observe(HEAD_A, "unavailable", None, F_GRID, 30.0)
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 90.0) == "hold"
    assert guard.stop(HEAD_A) is True


# The room's target, told on every parked delivery (review fix 2). A parked spell lasts while
# the target stays put; a moved target starts a new one, so a later move back to the last
# value written is written again.


def test_a_target_moved_while_the_head_ran_lets_the_last_value_go_again() -> None:
    """68 was written and shown; a person ran the head at 72, which became the target; MXZ
    parked it showing 72. A schedule back to 68 is a target change, and is written."""
    guard = ParkedSetpointGuard()
    _shown(guard)
    assert guard.observe(HEAD_A, MODE_HEAT, 72.0, F_GRID, 120.0) is False
    assert guard.observe(HEAD_A, MODE_OFF, 72.0, F_GRID, 600.0) is False
    guard.target(HEAD_A, 72.0, F_GRID)
    assert guard.allow(HEAD_A, 68.0, 72.0, F_GRID, 900.0) == "send"


def test_an_unmoved_target_still_holds_the_last_value() -> None:
    """The late wake: a head that turns on at its old setpoint after the window and is parked
    again, with the target still 68, is not written 68 again."""
    guard = ParkedSetpointGuard()
    _shown(guard)
    assert guard.observe(HEAD_A, MODE_HEAT, 74.5, F_GRID, 120.0) is False
    assert guard.observe(HEAD_A, MODE_OFF, 74.5, F_GRID, 200.0) is False
    guard.target(HEAD_A, 68.0, F_GRID)
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 260.0) == "hold"


def test_a_target_compares_on_the_heads_band() -> None:
    """90 and 95 °F both send 87 to a CN105 (its top whole °F): the target has not moved."""
    guard = ParkedSetpointGuard()
    assert guard.allow(HEAD_A, 87.0, 70.0, CN105, 0.0) == "send"
    guard.sent(HEAD_A, 87.0, 0.0, 70.0)
    assert guard.observe(HEAD_A, MODE_HEAT, 70.0, CN105, 120.0) is False
    guard.target(HEAD_A, 95.0, CN105)
    assert guard.allow(HEAD_A, 87.0, 70.0, CN105, 200.0) == "hold"


def test_a_moved_target_keeps_the_wait_for_an_unshown_write() -> None:
    """A moved target re-opens the value only: an unshown write still holds, and still times
    out from when it went."""
    guard = ParkedSetpointGuard()
    _sent(guard, 68.0, at=0.0)
    guard.target(HEAD_A, 66.0, F_GRID)
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 10.0) == "hold"
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, ECHO_TIMEOUT) == "ignored"


def test_a_moved_target_keeps_a_drop_check_and_a_stop() -> None:
    guard = ParkedSetpointGuard()
    _shown(guard)
    guard.target(HEAD_A, 66.0, F_GRID)
    # Back at the setpoint from before the write: still a drop.
    assert guard.allow(HEAD_A, 66.0, 74.5, F_GRID, 30.0) == "dropped"
    guard.target(HEAD_A, 64.0, F_GRID)
    assert guard.allow(HEAD_A, 64.0, 74.5, F_GRID, 60.0) == "hold"


def test_a_target_neither_blocks_a_first_write_nor_lifts_a_stop() -> None:
    guard = ParkedSetpointGuard()
    guard.target(HEAD_B, 66.0, F_GRID)
    assert guard.allow(HEAD_B, 66.0, 74.5, F_GRID, 0.0) == "send"
    assert guard.stop(HEAD_A) is True
    guard.target(HEAD_A, 66.0, F_GRID)
    assert guard.allow(HEAD_A, 66.0, 74.5, F_GRID, 1.0) == "hold"
    assert guard.stop(HEAD_A) is False


# The room wanting no setpoint of the parked head (eco, a standby hold, a door/window pause, a
# disabled room) ends the parked spell, as a moved target does.


def test_no_target_while_the_head_ran_lets_the_last_value_go_again() -> None:
    """68 was written and shown; eco started and a person ran the head at 72, not adopted;
    MXZ parked it showing 72. Once eco ends, 68 is written again."""
    guard = ParkedSetpointGuard()
    _shown(guard)
    guard.target(HEAD_A, None, F_GRID)
    assert guard.observe(HEAD_A, MODE_HEAT, 72.0, F_GRID, 120.0) is False
    assert guard.observe(HEAD_A, MODE_OFF, 72.0, F_GRID, 200.0) is False
    guard.target(HEAD_A, None, F_GRID)
    guard.target(HEAD_A, 68.0, F_GRID)
    assert guard.allow(HEAD_A, 68.0, 72.0, F_GRID, 260.0) == "send"


def test_no_target_keeps_the_wait_for_an_unshown_write() -> None:
    guard = ParkedSetpointGuard()
    _sent(guard, 68.0, at=0.0)
    guard.target(HEAD_A, None, F_GRID)
    guard.target(HEAD_A, 68.0, F_GRID)
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 10.0) == "hold"
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, ECHO_TIMEOUT) == "ignored"


def test_no_target_keeps_a_drop_check_and_a_stop() -> None:
    guard = ParkedSetpointGuard()
    _shown(guard)
    guard.target(HEAD_A, None, F_GRID)
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 30.0) == "dropped"
    guard.target(HEAD_A, None, F_GRID)
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 60.0) == "hold"


def test_no_target_neither_blocks_a_first_write_nor_lifts_a_stop() -> None:
    guard = ParkedSetpointGuard()
    guard.target(HEAD_B, None, F_GRID)
    assert guard.allow(HEAD_B, 66.0, 74.5, F_GRID, 0.0) == "send"
    assert guard.stop(HEAD_A) is True
    guard.target(HEAD_A, None, F_GRID)
    assert guard.allow(HEAD_A, 66.0, 74.5, F_GRID, 1.0) == "hold"


# A head that leaves off and comes back (review fix 4, second part). Back at the last write,
# nothing is owed; back at the setpoint it had before that write, it may be a head that went
# back by itself, so the value is held; back at any third setpoint, someone set it, and the
# value goes once more. Inside the wake window, a head that had shown the write and turns on
# at another setpoint was set by someone too, and is not stopped.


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


def test_a_head_back_at_the_setpoint_from_before_the_write_after_leaving_off_is_held() -> None:
    """The second write went over 72; a run back at 72 is held, not written again and not
    stopped, however often it comes."""
    guard = ParkedSetpointGuard()
    _shown(guard)
    guard.observe(HEAD_A, MODE_HEAT, 72.0, F_GRID, 120.0)
    guard.observe(HEAD_A, MODE_OFF, 72.0, F_GRID, 125.0)
    assert guard.allow(HEAD_A, 68.0, 72.0, F_GRID, 185.0) == "send"
    guard.sent(HEAD_A, 68.0, 185.0, 72.0)
    guard.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 186.0)
    for at in (300.0, 600.0, 900.0):
        assert guard.observe(HEAD_A, MODE_HEAT, 72.0, F_GRID, at) is False
        assert guard.observe(HEAD_A, MODE_OFF, 72.0, F_GRID, at + 10) is False
        assert guard.allow(HEAD_A, 68.0, 72.0, F_GRID, at + 60) == "hold"
    assert guard.stop(HEAD_A) is True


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
    assert other.allow(HEAD_A, 68.0, 74.5, F_GRID, 100.0) == "hold"


def test_a_head_back_off_at_the_last_write_after_leaving_off_is_judged_as_before() -> None:
    """Back off showing the write, the head is as it was before it left: going back to the
    setpoint from before the write is then a drop, and a third setpoint is written once."""
    guard = ParkedSetpointGuard()
    _shown(guard)
    guard.observe(HEAD_A, MODE_HEAT, 68.0, F_GRID, 120.0)
    guard.observe(HEAD_A, MODE_OFF, 68.0, F_GRID, 125.0)
    guard.observe(HEAD_A, MODE_OFF, 74.5, F_GRID, 130.0)
    assert guard.allow(HEAD_A, 68.0, 74.5, F_GRID, 190.0) == "dropped"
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
