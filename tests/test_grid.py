"""grid.py called directly: no pytest-homeassistant.

Each expectation comes from the rule it states (a band edge snaps toward the head's interior and
must round-trip, a setpoint compares on the head's own grid, a mode change on a head that is not
ESPHome is its own call), worked out by hand from the numbers. Every head and value is invented.
The one comparison with Home Assistant is ``convert`` against its ``TemperatureConverter``, on
whichever release this suite runs.
"""

from __future__ import annotations

import math
from dataclasses import replace
from typing import Any

import pytest
from homeassistant.util.unit_conversion import TemperatureConverter

from custom_components.mxz_coordinator import grid as grid_module
from custom_components.mxz_coordinator.const import unit_profile
from custom_components.mxz_coordinator.grid import Call, Grid, convert, local_calls

C, F = "°C", "°F"


def _grid(**change: Any) -> Grid:
    return replace(Grid(system_unit=F, target_step=1.0, clamp_min=59.0, clamp_max=88.0), **change)


# -- the unit conversion --------------------------------------------------------------------


@pytest.mark.parametrize("value", [-40.0, 0.0, 15.5, 17.78, 18.0, 25.56, 26.0, 30.25, 100.0])
@pytest.mark.parametrize(("source", "target"), [(C, F), (F, C), (C, C), (F, F)])
def test_convert_is_home_assistants_conversion(value, source, target) -> None:
    assert convert(value, source, target) == TemperatureConverter.convert(value, source, target)


def test_convert_by_hand() -> None:
    assert convert(25.0, C, F) == 77.0
    assert convert(212.0, F, C) == 100.0
    assert convert(21.37, C, C) == 21.37


def test_convert_refuses_any_other_unit() -> None:
    with pytest.raises(ValueError, match="no conversion"):
        convert(300.0, "K", C)


# -- the band a head accepts -------------------------------------------------------------


def test_a_same_unit_band_is_its_native_edges() -> None:
    assert _grid(native=(61.0, 85.0, F)).safe_band() == (61.0, 85.0)


def test_a_native_band_snaps_inward_to_our_step() -> None:
    # 16 °C to 26 °C is 60.8 °F to 78.8 °F: the floor goes up to 61, the ceiling down to 78.
    assert _grid(native=(16.0, 26.0, C)).safe_band() == (61.0, 78.0)


def test_an_edge_that_would_round_trip_past_the_native_band_steps_in() -> None:
    # 78.8 °F is 26.000000000000004 °C: on a 0.5 °C step that snaps to 26.0, which converts
    # back past 78.8 °F, so the edge goes one step in. The floor round-trips and stays.
    grid = _grid(system_unit=C, target_step=0.5, native=(50.0, 78.8, F))
    assert convert(26.0, C, F) > 78.8
    assert grid.safe_band() == (10.0, 25.5)


def test_a_band_narrower_than_a_step_is_none() -> None:
    assert _grid(native=(70.2, 70.8, F)).safe_band() is None


def test_with_no_native_band_the_shown_band_is_used() -> None:
    assert _grid(shown_band=(60.4, 79.0)).safe_band() == (61.0, 79.0)
    assert _grid(shown_band=(60.0, None)).safe_band() is None
    assert _grid(shown_band=None).safe_band() is None


def test_a_native_band_wins_over_the_shown_one() -> None:
    assert _grid(native=(62.0, 80.0, F), shown_band=(50.0, 90.0)).safe_band() == (62.0, 80.0)


def test_a_zero_target_step_snaps_to_whole_degrees() -> None:
    assert _grid(target_step=0.0, native=(60.5, 80.5, F)).safe_band() == (61.0, 80.0)


def test_a_command_is_clamped_into_the_band_at_both_edges() -> None:
    grid = _grid(native=(62.0, 84.0, F))
    assert grid.clamp(50.0, 90.0) == (62.0, 84.0)
    # Each edge on its own: a whole range below the band, and one above it.
    assert grid.clamp(50.0, 55.0) == (62.0, 62.0)
    assert grid.clamp(86.0, 90.0) == (84.0, 84.0)
    assert grid.clamp(64.0, 70.0) == (64.0, 70.0)
    assert _grid().clamp(50.0, 90.0) == (50.0, 90.0)


def test_target_bounds_are_the_clamp_band_held_to_the_head() -> None:
    assert _grid(native=(62.0, 84.0, F)).target_bounds() == (62.0, 84.0)
    assert _grid(native=(50.0, 95.0, F)).target_bounds() == (59.0, 88.0)
    assert _grid().target_bounds() == (59.0, 88.0)
    # Disjoint from the clamp band: the clamp band.
    assert _grid(native=(90.0, 95.0, F)).target_bounds() == (59.0, 88.0)


# -- the head's own grid ---------------------------------------------------------------------


CN105 = {"native_step": 0.5, "native_unit": C}


def test_a_setpoint_the_head_latched_on_its_grid_is_already_there() -> None:
    # 64 °F is 17.78 °C: the head latches 18.0 °C and shows 64.4 °F.
    grid = _grid(**CN105)
    assert grid.already_at(64.4, 64.0)
    # One native step off (18.5 °C, 65.3 °F) is not.
    assert not grid.already_at(65.3, 64.0)
    assert not grid.already_at(None, 64.0)


def test_a_setpoint_halfway_between_two_grid_steps_latches_half_up() -> None:
    # 21.25 °C on a 0.5 °C grid: the CN105 latches 21.5 (half up), not 21.0 (half to even).
    grid = _grid(system_unit=C, target_step=0.5, native_step=0.5, native_unit=C)
    assert grid.already_at(21.5, 21.25)
    assert not grid.already_at(21.0, 21.25)


@pytest.mark.parametrize("change", [{}, {"native_step": 0.0, "native_unit": C}, {"native_step": 0.5, "native_unit": "K"}])
def test_with_no_usable_native_grid_half_our_step_decides(change) -> None:
    grid = _grid(**change)
    assert grid.already_at(64.4, 64.0)
    assert not grid.already_at(64.5, 64.0)


def test_the_target_for_a_setpoint_is_the_one_the_head_holds_it_for() -> None:
    grid = _grid(**CN105)
    # 18.5 °C shows 65.5 °F; 66 °F would latch 19.0 °C, 65 °F latches 18.5 °C.
    assert grid.target_for_setpoint(65.5) == 65.0
    # Without a grid of its own: the nearest target, half up.
    assert _grid().target_for_setpoint(65.5) == 66.0
    assert _grid(target_step=0.5, system_unit=C).target_for_setpoint(21.3) == 21.5


def test_the_target_for_a_setpoint_can_be_the_step_above() -> None:
    # 78.4 °F is 25.78 °C. 78 °F latches 25.5 °C and 77 °F 25.0 °C, each more than a quarter
    # degree off; 79 °F latches 26.0 °C, 0.22 °C off: the step above holds it.
    assert _grid(**CN105).target_for_setpoint(78.4) == 79.0
    # Without a grid of its own: the nearest target.
    assert _grid().target_for_setpoint(78.4) == 78.0


# -- what a local head is sent -----------------------------------------------------------


RANGE = {"supported_features": 2, "target_temp_low": 68.0, "target_temp_high": 70.0}
SINGLE = {"supported_features": 1, "temperature": 70.0}


def _calls(act: str, low: float = 68.0, high: float = 70.0, *, mode: str | None = "cool",
           attributes: dict[str, Any] | None = None, grid: Grid | None = None,
           combined: bool = True) -> tuple[Call, ...]:
    return local_calls(
        act, low, high, mode=mode, attributes=RANGE if attributes is None else attributes,
        grid=grid or _grid(), combined=combined,
    )


def test_a_range_head_already_showing_the_command_is_sent_nothing() -> None:
    assert _calls("cool") == ()


@pytest.mark.parametrize(("low", "high"), [(67.0, 70.0), (68.0, 71.0)])
def test_one_edge_off_sends_both(low, high) -> None:
    assert _calls("cool", low, high) == (
        Call("set_temperature", {"hvac_mode": "cool", "target_temp_low": low, "target_temp_high": high}),
    )


def test_a_mode_change_on_an_esphome_head_is_one_call() -> None:
    assert _calls("heat", mode="fan_only") == (
        Call("set_temperature", {"hvac_mode": "heat", "target_temp_low": 68.0, "target_temp_high": 70.0}),
    )


def test_a_mode_change_on_another_head_is_the_mode_then_the_setpoints() -> None:
    assert _calls("heat", mode="fan_only", combined=False) == (
        Call("set_hvac_mode", {"hvac_mode": "heat"}),
        Call("set_temperature", {"target_temp_low": 68.0, "target_temp_high": 70.0}),
    )


def test_the_same_mode_on_another_head_is_still_one_call() -> None:
    assert _calls("cool", 66.0, 69.0, combined=False) == (
        Call("set_temperature", {"hvac_mode": "cool", "target_temp_low": 66.0, "target_temp_high": 69.0}),
    )


def test_a_command_past_the_band_goes_out_at_its_edges() -> None:
    grid = _grid(native=(62.0, 84.0, F))
    assert _calls("cool", 60.0, 86.0, mode="off", grid=grid) == (
        Call("set_temperature", {"hvac_mode": "cool", "target_temp_low": 62.0, "target_temp_high": 84.0}),
    )


def test_the_skip_compares_on_the_heads_grid() -> None:
    grid = _grid(**CN105)
    # 64.5 °F is 18.06 °C, the 18.0 °C 64 °F latches; on whole °F it is half a degree off.
    shows = {"supported_features": 2, "target_temp_low": 64.5, "target_temp_high": 68.0}
    assert _calls("cool", 64.0, 68.0, attributes=shows, grid=grid) == ()
    assert _calls("cool", 64.0, 68.0, attributes=shows) != ()


def test_a_single_setpoint_head_gets_its_edge_for_the_mode() -> None:
    assert _calls("cool", 66.0, 69.0, mode="off", attributes=SINGLE) == (
        Call("set_temperature", {"hvac_mode": "cool", "temperature": 69.0}),
    )
    assert _calls("heat", 66.0, 69.0, mode="off", attributes=SINGLE, combined=False) == (
        Call("set_hvac_mode", {"hvac_mode": "heat"}), Call("set_temperature", {"temperature": 66.0}),
    )


def test_a_single_setpoint_head_showing_it_is_sent_nothing() -> None:
    assert _calls("cool", 66.0, 70.0, attributes=SINGLE) == ()
    assert _calls("heat", 70.0, 72.0, attributes=SINGLE) != ()


def test_a_head_with_no_state_is_sent_the_mode_and_its_setpoint() -> None:
    assert local_calls("cool", 68.0, 70.0, mode=None, attributes=None, grid=_grid(), combined=False) == (
        Call("set_hvac_mode", {"hvac_mode": "cool"}), Call("set_temperature", {"temperature": 70.0}),
    )


@pytest.mark.parametrize("act", ["off", "fan_only"])
def test_a_park_is_the_mode_alone_and_nothing_once_shown(act) -> None:
    assert _calls(act, mode="cool", combined=False) == (Call("set_hvac_mode", {"hvac_mode": act}),)
    assert _calls(act, mode=act) == ()


# -- a room's target step and the setpoints its head can hold (Discussion #166) ----------------
#
# The step function and the snap are reached through the module, so every test above still runs
# where they don't exist yet. The three heads are the ones the step is decided for: a °C head on
# a 0.5 °C grid (a CN105 through ESPHome), a °F head on a 0.5 °F grid, and a °F head on a whole
# °F grid, each shown to half a °F (``HALVES``) unless a test says otherwise. Home Assistant
# shows a °F home's setpoints to a whole °F unless the head's integration says finer. The sweep
# below is a tester's published hardware result, not a value worked out here.

HALVES, TENTHS, WHOLE = 0.5, 0.1, 1.0

PROFILE_F = unit_profile(False)["target_step"]
PROFILE_C = unit_profile(True)["target_step"]


def _room_step(
    system_unit: str, native_step: float, native_unit: str | None, precision: float = HALVES,
) -> float:
    profile = PROFILE_C if system_unit == C else PROFILE_F
    return grid_module.room_step(system_unit, profile, native_step, native_unit, precision)


def _room_grid(
    native_step: float, native_unit: str | None, system_unit: str = F, precision: float = HALVES,
    **change: Any,
) -> Grid:
    """A room's grid as ``heads.HeadGrid.read`` builds it: its step from its head's grid."""
    profile = PROFILE_C if system_unit == C else PROFILE_F
    built = grid_module.Grid.of_room(
        system_unit=system_unit, profile_step=profile, clamp_min=59.0, clamp_max=88.0,
        native_step=native_step, native_unit=native_unit, precision=precision,
    )
    assert built.target_step == _room_step(system_unit, native_step, native_unit, precision)
    return replace(built, **change)


@pytest.mark.parametrize(
    ("system_unit", "native_step", "native_unit", "precision", "step"),
    [
        # The three heads.
        (F, 0.5, C, HALVES, 0.5),  # a CN105: 0.5 °C is 0.9 °F, finer than a whole °F
        (F, 0.5, C, TENTHS, 0.5),
        (F, 0.5, F, HALVES, 0.5),
        (F, 1.0, F, HALVES, 1.0),
        # Coarser, or no grid to read: whole °F (CLOUD_STEP_F's path in heads.py).
        (F, 1.0, C, HALVES, 1.0),  # 1 °C is 1.8 °F
        (F, 0.0, None, HALVES, 1.0),
        (F, 0.5, None, HALVES, 1.0),
        (F, 0.0, C, HALVES, 1.0),
        (F, 0.5, "K", HALVES, 1.0),
        # A setpoint shown to whole °F (Home Assistant's default in a °F home), or shown to
        # nothing known: a half degree could never be read back off the head.
        (F, 0.5, C, WHOLE, 1.0),
        (F, 0.5, F, WHOLE, 1.0),
        (F, 0.5, C, 0.0, 1.0),
        # Never finer than half a °F.
        (F, 0.1, F, TENTHS, 0.5),
        (F, 0.1, C, TENTHS, 0.5),
        # A °C system keeps its profile step, whatever the head holds.
        (C, 0.5, C, TENTHS, 0.5),
        (C, 1.0, C, TENTHS, 0.5),
        (C, 0.5, F, HALVES, 0.5),
        (C, 1.0, F, WHOLE, 0.5),
        (C, 0.0, None, 0.0, 0.5),
    ],
)
def test_a_rooms_target_step_follows_what_its_head_holds(
    system_unit, native_step, native_unit, precision, step,
) -> None:
    assert _room_step(system_unit, native_step, native_unit, precision) == step


def _shown(native: float, native_unit: str, precision: float) -> float:
    """What Home Assistant shows in °F for a native setpoint, at the head's display precision."""
    return round(round(convert(native, native_unit, F) / precision) * precision, 1)


def _native_steps(low: float, high: float, step: float) -> list[float]:
    return [low + i * step for i in range(round((high - low) / step) + 1)]


# The three heads' native setpoints across their bands, each shown as Home Assistant shows it.
HEAD_STATES = [
    *((0.5, C, _shown(n, C, 0.5)) for n in _native_steps(16.0, 31.0, 0.5)),  # shown to 0.5 °F
    *((0.5, C, _shown(n, C, 0.1)) for n in _native_steps(16.0, 31.0, 0.5)),  # shown to 0.1 °F
    *((0.5, F, n) for n in _native_steps(61.0, 88.0, 0.5)),
    *((1.0, F, n) for n in _native_steps(61.0, 88.0, 1.0)),
]


@pytest.mark.parametrize(("native_step", "native_unit", "shown"), HEAD_STATES)
def test_every_setpoint_a_head_holds_has_a_room_target_that_leaves_it_there(native_step, native_unit, shown) -> None:
    grid = _room_grid(native_step, native_unit)
    target = grid.target_for_setpoint(shown)
    assert grid.already_at(shown, target), (shown, target)


def test_a_cn105_pressed_to_22_5_c_is_adopted_as_72_5_not_73() -> None:
    # 22.5 °C shows 72.5 °F. On whole °F no target holds it: 72 latches 22.0 °C, 73 latches
    # 23.0 °C, and MXZ would write 73 back over the press.
    grid = _room_grid(0.5, C)
    assert grid.target_for_setpoint(72.5) == 72.5
    assert grid.already_at(72.5, 72.5)


# A tester's sweep on a CN105 through ESPHome in a °F home (Discussion #166, Dec 1 2026): the
# room target MXZ sent, and the setpoint the head then showed.
SWEEP = [(66.0, 66.0), (65.0, 65.5), (64.0, 64.5), (63.0, 62.5), (62.0, 61.5), (61.0, 61.0)]


@pytest.mark.parametrize(("requested", "shown"), SWEEP)
def test_a_cn105_target_snaps_to_the_setpoint_the_head_shows(requested, shown) -> None:
    grid = _room_grid(0.5, C, native=(10.0, 31.0, C))
    assert grid.holdable(requested) == shown
    assert grid.room_target(requested) == shown
    # The head holds the snapped target where it holds the request.
    assert grid.already_at(shown, requested)


ROOM_TARGETS = _native_steps(61.0, 86.0, 0.5)


@pytest.mark.parametrize(("native_step", "native_unit"), [(0.5, C), (0.5, F), (1.0, F)])
def test_a_snapped_target_is_one_the_head_holds_and_snaps_to_itself(native_step, native_unit) -> None:
    grid = _room_grid(native_step, native_unit)
    for value in ROOM_TARGETS:
        held = grid.holdable(value)
        assert grid.holdable(held) == held, value
        # Sent, the request leaves the head where the snapped target says.
        assert grid.already_at(held, value), value
        # Never more than half a degree from what was asked.
        assert abs(held - value) <= 0.5, value


@pytest.mark.parametrize(
    "change",
    [
        {"native_step": 1.0, "native_unit": F},
        {"native_step": 1.0, "native_unit": C},
        {"native_step": 0.0, "native_unit": None},
    ],
    ids=["f_whole", "c_whole", "no_grid"],
)
def test_a_whole_degree_target_on_a_whole_degree_room_is_left_as_it_is(change) -> None:
    grid = _room_grid(change["native_step"], change["native_unit"])
    assert grid.target_step == 1.0
    for value in _native_steps(59.0, 88.0, 1.0):
        assert grid.holdable(value) == value
        assert grid.room_target(value) == value
    # 1 °C heads hold 69.8 °F for 69 °F; the room still keeps whole °F as it did.
    assert grid.holdable(69.0) == 69.0


@pytest.mark.parametrize(("native_step", "native_unit"), [(0.5, C), (1.0, C), (0.5, F), (1.0, F), (0.0, None)])
def test_a_celsius_room_keeps_its_half_degree_targets(native_step, native_unit) -> None:
    grid = _room_grid(native_step, native_unit, system_unit=C, precision=TENTHS, clamp_min=15.0, clamp_max=31.0)
    assert grid.target_step == 0.5
    for value in _native_steps(15.0, 31.0, 0.5):
        assert grid.holdable(value) == value


def test_a_half_degree_left_by_a_finer_grid_snaps_half_up_on_a_whole_degree_one() -> None:
    # A head whose grid went from 0.5 to 1.0 °F between starts: 72.5 restores as 73.
    assert _room_grid(1.0, F).room_target(72.5) == 73.0
    assert _room_grid(0.0, None).room_target(72.5) == 73.0


def test_a_cn105_rooms_bounds_are_setpoints_its_head_holds_inside_its_band() -> None:
    # 16 °C to 26 °C: 60.8 °F to 78.8 °F, so the band it accepts on half °F is 61.0 to 78.5.
    # 61.0 latches 16.0 °C and shows 61.0. 78.5 latches 26.0 °C and shows 79.0, past the band
    # (79 °F is 26.1 °C, which the head refuses), so the top target is 79.0, sent held into
    # the band as 78.5, which latches 26.0 °C (review round 2; it was 78.0, 25.5 °C).
    grid = _room_grid(0.5, C, native=(16.0, 26.0, C))
    assert grid.safe_band() == (61.0, 78.5)
    assert grid.target_bounds() == (61.0, 79.0)
    assert grid.room_target(90.0) == 79.0
    assert grid.clamp(79.0, 79.0) == (78.5, 78.5)
    assert grid.room_target(50.0) == 61.0
    # A clamp edge the head doesn't hold moves inward too: 74 shows 74.5 (23.5 °C), 73.5 is held.
    assert _room_grid(0.5, C, clamp_max=74.0).target_bounds() == (59.0, 73.5)


def test_a_whole_degree_rooms_bounds_are_unchanged() -> None:
    assert _room_grid(1.0, F, native=(62.0, 84.0, F)).target_bounds() == (62.0, 84.0)
    assert _room_grid(0.0, None).target_bounds() == (59.0, 88.0)


def test_a_cn105_shown_to_whole_degrees_keeps_whole_degree_targets_as_they_are() -> None:
    # Shown to a whole °F, 22.5 °C reads 72 or 73, never 72.5: the room stays on whole °F and
    # a target is left where it is set, as before.
    grid = _room_grid(0.5, C, precision=WHOLE)
    assert grid.target_step == 1.0
    for value in _native_steps(59.0, 88.0, 1.0):
        assert grid.holdable(value) == value
        assert grid.room_target(value) == value


# A head whose grid can't be read at a start (its integration hasn't loaded yet, or it reports
# no step) gives no step to snap a stored target to. A stored target stays as stored, held to the
# bounds, as it did before this change: snapping it to whole °F would move a half degree that a
# CN105 holds (65.5, 18.5 °C) to 66 (19.0 °C). A target set while the grid can't be read still
# goes on the whole-°F step, and a readable grid snaps a stored target as a set does.

_UNREADABLE = [(0.0, None), (0.5, None), (0.0, C), (0.5, "K")]


@pytest.mark.parametrize(("native_step", "native_unit"), _UNREADABLE)
@pytest.mark.parametrize("stored", [65.5, 64.5, 72.5, 62.5, 70.5, 70.0, 70.3])
def test_a_stored_target_is_kept_when_its_heads_grid_cannot_be_read(native_step, native_unit, stored) -> None:
    grid = _room_grid(native_step, native_unit)
    assert grid.target_step == 1.0
    assert grid.restored_target(stored) == stored
    assert grid.room_target(stored) == float(int(stored + 0.5))


@pytest.mark.parametrize(("native_step", "native_unit"), _UNREADABLE)
def test_a_stored_target_on_an_unreadable_grid_is_still_held_to_the_bounds(native_step, native_unit) -> None:
    grid = _room_grid(native_step, native_unit)
    assert grid.restored_target(95.5) == 88.0
    assert grid.restored_target(50.5) == 59.0


@pytest.mark.parametrize(
    ("native_step", "native_unit", "precision"),
    [(0.5, C, HALVES), (0.5, C, TENTHS), (0.5, F, HALVES), (1.0, F, HALVES), (1.0, C, HALVES), (0.5, C, WHOLE)],
    ids=["cn105", "cn105_tenths", "f_half", "f_whole", "c_whole", "cn105_shown_whole"],
)
def test_a_stored_target_on_a_readable_grid_restores_as_a_set_does(native_step, native_unit, precision) -> None:
    grid = _room_grid(native_step, native_unit, precision=precision)
    for value in _native_steps(55.0, 92.0, 0.25):
        assert grid.restored_target(value) == grid.room_target(value)
    # The tester's sweep, and a half degree on a whole-°F grid, still snap at a start.
    if grid.target_step == 0.5 and native_unit == C:
        assert [grid.restored_target(v) for v in (66.0, 65.0, 64.0, 63.0, 62.0, 61.0)] == [
            66.0, 65.5, 64.5, 62.5, 61.5, 61.0,
        ]
    if grid.target_step == 1.0:
        assert grid.restored_target(72.5) == 73.0


def test_a_celsius_room_whose_heads_grid_cannot_be_read_keeps_a_stored_target() -> None:
    grid = _room_grid(0.0, None, system_unit=C, precision=0.0, clamp_min=15.0, clamp_max=31.0)
    assert grid.restored_target(21.3) == 21.3
    assert grid.room_target(21.3) == 21.5


# -- every setpoint the head holds inside the clamp band has a target (review round 2) ----------
# A CN105 shows its lowest setpoint, 17.0 °C (62.6 °F), as 62.5, and 62.5 °F is 16.94 °C, below
# the head's minimum. The head still holds it: a target of 62.5 is sent held into the band it
# accepts (63.0), which latches 17.0 °C. On whole °F the target was 63 and the head held 17.0 °C.

_CN105_BANDS = [(16.5, 31.0), (17.0, 31.0), (16.0, 26.0), (16.0, 31.0), (10.0, 31.0), (19.0, 30.0), (17.0, 26.0)]


def _latched(grid: Grid, target: float) -> float:
    """The °C setpoint a CN105 latches for a room ``target``: sent held into its band, half up."""
    sent, _ = grid.clamp(target, target)
    return math.floor(convert(sent, F, C) / 0.5 + 0.5) * 0.5


@pytest.mark.parametrize(("low", "high"), _CN105_BANDS)
@pytest.mark.parametrize("precision", [HALVES, TENTHS])
def test_every_setpoint_a_cn105_holds_inside_the_clamp_band_has_a_target_a_press_keeps(
    low: float, high: float, precision: float,
) -> None:
    grid = _room_grid(0.5, C, precision=precision, native=(low, high, C))
    bottom, top = grid.target_bounds()
    for native in _native_steps(low, high, 0.5):
        shown = _shown(native, C, precision)
        if not 59.0 <= shown <= 88.0:
            continue
        target = grid.room_target(grid.target_for_setpoint(shown))
        assert bottom <= target <= top, (native, shown, target)
        assert _latched(grid, target) == native, (native, shown, target)
        assert grid.already_at(shown, target)


@pytest.mark.parametrize(
    ("low", "high", "bounds"),
    [
        # 16.5 °C is 61.7 °F, shown 61.5; 17.0 °C is 62.6, shown 62.5. On whole °F the bottom
        # target was 62 or 63, which latched the same setpoint.
        ((16.5, 31.0, (61.5, 88.0))),
        ((17.0, 31.0, (62.5, 88.0))),
        # 31.0 °C is 87.8 °F, shown 88.0; 26.0 °C is 78.8, shown 79.0. Each is sent held into
        # the band (87.5, 78.5), which latches it.
        ((16.0, 31.0, (61.0, 88.0))),
        ((16.0, 26.0, (61.0, 79.0))),
        ((10.0, 31.0, (59.0, 88.0))),
    ],
)
def test_a_cn105_rooms_bounds_are_the_setpoints_it_holds_at_each_end(low, high, bounds) -> None:
    grid = _room_grid(0.5, C, native=(low, high, C))
    assert grid.target_bounds() == bounds
    lo, hi = bounds
    assert grid.room_target(40.0) == lo
    assert grid.room_target(95.0) == hi
    assert _latched(grid, lo) == low or lo == 59.0
    assert _latched(grid, hi) == high or hi == 88.0


def test_a_cn105_setpoint_shown_past_the_clamp_band_has_no_target() -> None:
    # The clamp band is a person's: 26.0 °C shows 79.0, past a highest setpoint of 78.5, so the
    # top target stays 78.0 (25.5 °C). 16.0 °C shows 61.0, below a lowest setpoint of 61.5, so
    # the bottom target is 61.5 (16.5 °C).
    grid = _room_grid(0.5, C, native=(16.0, 26.0, C), clamp_min=61.5, clamp_max=78.5)
    assert grid.target_bounds() == (61.5, 78.0)
    assert grid.room_target(79.0) == 78.0
    assert grid.room_target(61.0) == 61.5


@pytest.mark.parametrize(
    ("native", "bounds"),
    [((62.0, 84.0, F), (62.0, 84.0)), ((16.0, 26.0, C), (61.0, 78.0)), ((17.0, 31.0, C), (63.0, 87.0))],
)
@pytest.mark.parametrize(("native_step", "native_unit", "precision"), [(1.0, F, HALVES), (0.5, C, WHOLE), (0.0, None, HALVES)])
def test_a_whole_degree_rooms_bounds_stay_inside_the_band_the_head_accepts(
    native, bounds, native_step, native_unit, precision,
) -> None:
    grid = _room_grid(native_step, native_unit, precision=precision, native=native)
    assert grid.target_bounds() == bounds


@pytest.mark.parametrize(("value", "mode", "expected"), [
    # 78 °F holds 25.5 °C (77.9 °F); 79 °F holds 26.0 °C (78.8 °F), a stop of 78.8 exactly.
    (78.8, "cool", 79.0), (78.79, "cool", 78.0), (79.0, "cool", 79.0),
    # 26 °C is 78.8 °F. Converting back gives just under it in binary floating point.
    (78.8, "heat", 79.0), (78.81, "heat", 80.0),
    # A stop of 63 °F: 63 holds 17.0 °C (62.6 °F) and 64 holds 18.0 °C (64.4 °F).
    (63.0, "heat", 64.0), (73.0, "cool", 72.0),
])
def test_away_sends_a_room_step_the_head_holds_at_or_past_the_stop(value, mode, expected) -> None:
    grid = _grid(native_unit=C, native_step=0.5)
    assert grid.eco_target(value, mode) == expected


def test_a_native_step_sent_to_a_whole_degree_room_never_settles() -> None:
    """Why the Away setpoint stays on the room's step: 63.5 °F holds 17.5 °C, which a whole-°F
    room shows as 64, and 64 is held as 18.0 °C, a native step away. 64 itself settles."""
    grid = _grid(native_unit=C, native_step=0.5)
    assert not grid.already_at(64.0, 63.5)
    assert grid.already_at(64.0, 64.0)


@pytest.mark.parametrize(("value", "mode", "expected"), [
    (17.25, "heat", 18.0), (17.0, "heat", 17.0), (25.75, "cool", 25.0), (26.0, "cool", 26.0),
])
def test_away_sends_a_whole_degree_head_its_own_step_in_a_celsius_home(value, mode, expected) -> None:
    """17.5 would also be held as 18 by a head that rounds half up; 18 leaves nothing to that."""
    grid = _grid(system_unit=C, target_step=0.5, native_unit=C, native_step=1.0)
    assert grid.eco_target(value, mode) == expected


def test_away_rounds_outward_on_the_room_step_when_the_head_grid_is_unknown() -> None:
    grid = _grid(native_unit=None, native_step=0.0, target_step=0.5)
    assert grid.eco_target(63.2, "heat") == 63.5
    assert grid.eco_target(63.2, "cool") == 63.0
    assert grid.eco_target(63.5, "heat") == 63.5


def _held_by_hand(sent: float, system: str, native: str, native_step: float) -> float:
    """What a head that rounds half up onto its own grid holds, back in the system unit."""
    value = sent if system == native else (sent - 32) / 1.8 if native == C else sent * 1.8 + 32
    held = math.floor(value / native_step + 0.5) * native_step
    return held if system == native else held * 1.8 + 32 if native == C else (held - 32) / 1.8


@pytest.mark.parametrize(("system", "native", "native_step", "step"), [
    (F, C, 0.5, 1.0), (F, C, 0.5, 0.5), (F, F, 1.0, 1.0), (C, C, 0.5, 0.5), (C, F, 1.0, 0.5),
    (C, C, 1.0, 0.5),
])
@pytest.mark.parametrize("mode", ["heat", "cool"])
def test_every_away_setpoint_is_the_nearest_room_step_held_past_the_stop_and_reads_back(
    system, native, native_step, step, mode,
) -> None:
    grid = _grid(system_unit=system, native_unit=native, native_step=native_step, target_step=step)
    sign = 1 if mode == "heat" else -1
    for tenth in range(100, 300) if system == C else range(500, 900):
        stop = tenth / 10
        sent = grid.eco_target(stop, mode)
        assert sent / step == pytest.approx(round(sent / step))
        assert sign * (_held_by_hand(sent, system, native, native_step) - stop) >= -1e-9
        # By brute force over the room steps nearby: the head holds the innermost setpoint
        # any of them reaches at or past the stop, and no room step nearer that setpoint holds it.
        held = {sent + k * step: _held_by_hand(sent + k * step, system, native, native_step)
                for k in range(-6, 7)}
        past = [h for h in held.values() if sign * (h - stop) >= -1e-9]
        innermost = min(past) if sign > 0 else max(past)
        assert held[sent] == pytest.approx(innermost)
        nearest = min(abs(c - innermost) for c, h in held.items() if h == pytest.approx(innermost))
        assert abs(sent - innermost) <= nearest + 1e-9
        # Shown on the room's step, the held setpoint settles: nothing is sent again.
        shown = round(_held_by_hand(sent, system, native, native_step) / step) * step
        assert grid.already_at(shown, sent)
