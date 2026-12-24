"""One setpoint up or down from where a room is: the setpoints past a target, and the change a
step makes (``Grid.targets_beyond``, ``room_request.checked``). No Home Assistant.

Audit finding 21: on a CN105 shown to half a °F a request for the target plus or minus the
room's 0.5 °F step leaves the target where it was in 24 of 60 cases, because the head holds
the setpoint nearest the value asked. A step is a different request: the next setpoint the
head holds in that direction. A request for a value is answered as before.

The CN105's setpoints and the half °F each one shows are the table worked out by hand in
``tests.test_one_step_requests``, not a result of ``grid.py``. The ranges of the dual-setpoint
rooms are worked out by hand in each test. Every room and value is invented.
"""

from __future__ import annotations

from typing import Any

import pytest

from custom_components.mxz_coordinator.grid import Grid
from custom_components.mxz_coordinator.room_request import (
    Refused,
    RoomChange,
    RoomRequest,
    Step,
    checked,
)
from tests.test_one_step_requests import CN105, NOWHERE

C, F = "°C", "°F"

# The half °F a CN105 shows for each setpoint it holds, lowest first: 61.0, 61.5, 62.5 ... 88.0.
SHOWN = list(CN105.values())


def _room(native_step: float, native_unit: str | None, precision: float, **band: Any) -> Grid:
    """A room in a °F system, its targets held to 59 to 88, on the head given."""
    return Grid.of_room(
        system_unit=F, profile_step=1.0, clamp_min=59.0, clamp_max=88.0,
        native_step=native_step, native_unit=native_unit, precision=precision, **band,
    )


# A CN105 through ESPHome, 16.0 °C to 31.0 °C in 0.5 °C steps, shown to half a °F.
HALVES = _room(0.5, C, 0.5, native=(16.0, 31.0, C))
# A °C system's room: 0.5 °C targets from 16 to 31, whatever its head holds.
CELSIUS = Grid(system_unit=C, target_step=0.5, clamp_min=16.0, clamp_max=31.0)


def _steps(low: float, high: float, step: float) -> list[float]:
    return [low + step * k for k in range(round((high - low) / step) + 1)]


# -- the setpoints past a target ------------------------------------------------------------------


def test_the_cn105_room_is_the_one_the_table_was_worked_out_for() -> None:
    assert (HALVES.target_step, HALVES.target_bounds()) == (0.5, (61.0, 88.0))


def test_above_the_lowest_target_are_the_setpoints_a_cn105_holds_in_order() -> None:
    assert list(HALVES.targets_beyond(61.0, up=True)) == SHOWN[1:]


def test_below_the_highest_target_are_the_same_setpoints_downward() -> None:
    assert list(HALVES.targets_beyond(88.0, up=False)) == SHOWN[-2::-1]


def test_past_either_end_there_is_no_setpoint() -> None:
    assert list(HALVES.targets_beyond(88.0, up=True)) == []
    assert list(HALVES.targets_beyond(61.0, up=False)) == []


@pytest.mark.parametrize(
    ("start", "up", "first"),
    [(70.0, False, 69.0), (66.0, True, 67.0), (65.5, False, 64.5)],
    ids=["70_down", "66_up", "65_5_down"],
)
def test_the_audits_three_steps_reach_the_next_setpoint(start: float, up: bool, first: float) -> None:
    """Each is a step whose value, asked for outright, is held where the room already is."""
    assert (start, start + (0.5 if up else -0.5)) in NOWHERE
    assert next(HALVES.targets_beyond(start, up=up)) == first


def test_from_every_setpoint_a_cn105_holds_the_first_one_past_it_is_its_neighbour() -> None:
    """60 directions: the lowest has none below it and the highest none above. None of them is
    the setpoint it started from."""
    moved = 0
    for index, start in enumerate(SHOWN):
        if index + 1 < len(SHOWN):
            assert next(HALVES.targets_beyond(start, up=True)) == SHOWN[index + 1]
            moved += 1
        if index > 0:
            assert next(HALVES.targets_beyond(start, up=False)) == SHOWN[index - 1]
            moved += 1
    assert moved == 60


@pytest.mark.parametrize(
    ("value", "above", "below"),
    [
        # 69.5 is held at 21.0 °C (70.0); 62.0 is 16.67 °C, held at 16.5 °C (61.5).
        (69.5, 70.0, 69.0),
        (62.0, 62.5, 61.5),
        # A value on no step at all: 70.2 sits between 70.0 and 70.5.
        (70.2, 70.5, 70.0),
    ],
)
def test_past_a_value_the_head_does_not_hold_are_the_setpoints_either_side(
    value: float, above: float, below: float,
) -> None:
    assert next(HALVES.targets_beyond(value, up=True)) == above
    assert next(HALVES.targets_beyond(value, up=False)) == below


def test_a_value_outside_the_rooms_bounds_comes_back_inside_them() -> None:
    assert list(HALVES.targets_beyond(50.0, up=True)) == SHOWN
    assert list(HALVES.targets_beyond(95.0, up=False)) == SHOWN[::-1]
    assert list(HALVES.targets_beyond(50.0, up=False)) == []
    assert list(HALVES.targets_beyond(95.0, up=True)) == []


@pytest.mark.parametrize(
    ("grid", "low", "high", "step"),
    [
        (CELSIUS, 16.0, 31.0, 0.5),
        (_room(0.5, F, 0.5, native=(61.0, 88.0, F)), 61.0, 88.0, 0.5),  # a half-°F head
        (_room(1.0, F, 0.5, native=(61.0, 88.0, F)), 61.0, 88.0, 1.0),  # a whole-°F head
        # A CN105 shown to a whole °F: 87 is its highest whole-°F target (31.0 °C is 87.8 °F).
        (_room(0.5, C, 1.0, native=(16.0, 31.0, C)), 61.0, 87.0, 1.0),
        (_room(0.0, None, 0.0), 59.0, 88.0, 1.0),  # a head whose steps can't be read
    ],
    ids=["celsius", "f_half", "f_whole", "c_half_shown_whole", "unreadable"],
)
def test_on_any_other_room_the_setpoints_past_a_target_are_its_own_steps(
    grid: Grid, low: float, high: float, step: float,
) -> None:
    """A °C room, a head native in °F and a room on whole °F hold every step they offer, so
    one setpoint up or down is one step."""
    assert (grid.target_step, grid.target_bounds()) == (step, (low, high))
    every = _steps(low, high, step)
    assert list(grid.targets_beyond(low, up=True)) == every[1:]
    assert list(grid.targets_beyond(high, up=False)) == every[-2::-1]
    middle = every[len(every) // 2]
    assert next(grid.targets_beyond(middle, up=True)) == middle + step
    assert next(grid.targets_beyond(middle, up=False)) == middle - step


# -- the change a step makes: a room with one target ---------------------------------------------


def _single(grid: Grid, target: float | None) -> dict[str, Any]:
    return {
        "grid": grid, "dual": False, "target": target, "low": None, "high": None, "gap": 2.0,
        "dry_refusal": None,
    }


def _dual(grid: Grid, low: float | None, high: float | None, gap: float = 2.0) -> dict[str, Any]:
    target = None if low is None or high is None else (low + high) / 2
    return {
        "grid": grid, "dual": True, "target": target, "low": low, "high": high, "gap": gap,
        "dry_refusal": None,
    }


@pytest.mark.parametrize(
    ("start", "step", "taken"),
    [(70.0, Step.DOWN, 69.0), (66.0, Step.UP, 67.0), (65.5, Step.DOWN, 64.5), (70.0, Step.UP, 70.5)],
)
def test_a_step_takes_a_cn105_room_to_the_next_setpoint_its_head_holds(
    start: float, step: Step, taken: float,
) -> None:
    assert checked(RoomRequest(step=step), **_single(HALVES, start)) == RoomChange(target=taken)


def test_four_steps_down_from_70_each_move_the_room() -> None:
    """The audit asked 69.5 four times and stayed at 70.0. Four steps down are 20.5, 20.0, 19.5
    and 19.0 °C."""
    target, walked = 70.0, []
    for _ in range(4):
        target = checked(RoomRequest(step=Step.DOWN), **_single(HALVES, target)).target
        walked.append(target)
    assert walked == [69.0, 68.0, 67.0, 66.0]


def test_a_step_past_the_end_of_the_rooms_bounds_changes_nothing() -> None:
    assert checked(RoomRequest(step=Step.UP), **_single(HALVES, 88.0)) == RoomChange()
    assert checked(RoomRequest(step=Step.DOWN), **_single(HALVES, 61.0)) == RoomChange()
    assert checked(RoomRequest(step=Step.UP), **_single(CELSIUS, 31.0)) == RoomChange()


def test_a_step_on_a_celsius_room_is_one_step_of_its_own() -> None:
    assert checked(RoomRequest(step=Step.UP), **_single(CELSIUS, 21.0)) == RoomChange(target=21.5)
    assert checked(RoomRequest(step=Step.DOWN), **_single(CELSIUS, 21.0)) == RoomChange(target=20.5)


def test_a_mode_asked_with_a_step_comes_back_with_it() -> None:
    assert checked(RoomRequest(enable=True, dry=False, step=Step.DOWN), **_single(HALVES, 70.0)) == RoomChange(
        enable=True, dry=False, target=69.0,
    )


def test_a_room_whose_target_is_not_given_has_nothing_to_step_from() -> None:
    assert checked(RoomRequest(step=Step.UP), **_single(HALVES, None)) == RoomChange()


@pytest.mark.parametrize("target", [61.0, 69.0, 70.0, 88.0])
@pytest.mark.parametrize(("asked", "taken"), [(69.5, 70.0), (66.5, 66.0), (65.0, 65.5), (69.0, 69.0)])
def test_a_value_asked_for_is_answered_as_before_wherever_the_room_is(
    target: float, asked: float, taken: float,
) -> None:
    """A request for a value still gets the setpoint the head holds nearest it: 69.5 is 70.0
    from 70.0, from 69.0 and from anywhere else."""
    assert checked(RoomRequest(target=asked), **_single(HALVES, target)) == RoomChange(target=taken)


def test_a_value_asked_with_a_step_is_the_one_answered() -> None:
    assert checked(RoomRequest(target=69.5, step=Step.DOWN), **_single(HALVES, 70.0)) == RoomChange(target=70.0)


@pytest.mark.parametrize("step", list(Step))
def test_a_step_lands_where_a_request_for_that_value_lands(step: Step) -> None:
    """From every setpoint a CN105 holds, the target a step takes is one a direct request for
    it keeps."""
    for start in SHOWN:
        taken = checked(RoomRequest(step=step), **_single(HALVES, start)).target
        if taken is not None:
            assert checked(RoomRequest(target=taken), **_single(HALVES, start)) == RoomChange(target=taken)


# -- the change a step makes: a dual-setpoint room ------------------------------------------------


@pytest.mark.parametrize(
    ("step", "span"),
    [
        # The middle is 70.0. The setpoint below it is 69.0 and the one above is 70.5.
        (Step.DOWN, (67.0, 71.0)),
        (Step.UP, (68.5, 72.5)),
    ],
)
def test_a_step_moves_a_range_to_the_next_setpoint_past_its_middle_keeping_its_width(
    step: Step, span: tuple[float, float],
) -> None:
    assert checked(RoomRequest(step=step), **_dual(HALVES, 68.0, 72.0)) == RoomChange(span=span)


def test_a_step_moves_a_range_whose_middle_is_on_no_step() -> None:
    """68.0 to 72.5 is 4.5 wide and its middle is 70.25. Up, the next setpoint is 70.5, and the
    range centered there is 68.5 to 73.0. Down, the next is 70.0, but a range 4.5 wide centered
    on 70.0 is 68.0 to 72.5 again (Heat to rounds half up), so the step goes on to 69.0:
    67.0 to 71.5."""
    assert checked(RoomRequest(step=Step.UP), **_dual(HALVES, 68.0, 72.5)) == RoomChange(span=(68.5, 73.0))
    assert checked(RoomRequest(step=Step.DOWN), **_dual(HALVES, 68.0, 72.5)) == RoomChange(span=(67.0, 71.5))


def _walked(low: float, high: float, step: Step) -> list[tuple[float, float]]:
    """The ranges six steps one way give, from ``low`` to ``high``, up to the first step that
    changes nothing."""
    walked: list[tuple[float, float]] = []
    for _ in range(6):
        span = checked(RoomRequest(step=step), **_dual(HALVES, low, high)).span
        if span is None:
            break
        low, high = span
        walked.append(span)
    return walked


def test_steps_walk_a_range_to_the_end_of_the_bounds_and_stop_there() -> None:
    """From 82.0 to 86.0 (middle 84.0) the setpoints above are 85.0 and 86.0; a range centered
    on 86.0 ends at the highest target, 88.0. Nothing is above that. From 62.5 to 66.5 the
    middle is 64.5; below it are 63.5, 62.5, 61.5 and 61.0, and a range centered on 62.5 or
    lower starts at the lowest target, 61.0."""
    assert _walked(82.0, 86.0, Step.UP) == [(83.0, 87.0), (84.0, 88.0)]
    assert _walked(62.5, 66.5, Step.DOWN) == [(61.5, 65.5), (61.0, 65.0)]


def test_a_range_always_moves_but_one_of_its_edges_can_stay_on_the_setpoint_the_head_holds() -> None:
    """A known limit. A dual-setpoint room's edges stay on the room's step and are not moved
    onto setpoints the head holds, here as when they are set directly. From 62.0 to 64.0 the
    middle is 63.0, held at 17.0 °C and shown 62.5, so the next setpoint up is 63.5 and the
    range becomes 62.5 to 64.5. Heat to went from 16.5 °C (62.0 is 16.67 °C) to 17.0 °C
    (62.5 is 16.94 °C). Cool to went from 64.0 (17.78 °C) to 64.5 (18.06 °C), and the head
    holds 18.0 °C for both. One more step moves it: 65.5 is 18.61 °C, held at 18.5 °C."""
    assert checked(RoomRequest(step=Step.UP), **_dual(HALVES, 62.0, 64.0)) == RoomChange(span=(62.5, 64.5))
    assert checked(RoomRequest(step=Step.UP), **_dual(HALVES, 62.5, 64.5)) == RoomChange(span=(63.5, 65.5))


def test_a_step_on_a_celsius_range_moves_it_one_step() -> None:
    assert checked(RoomRequest(step=Step.UP), **_dual(CELSIUS, 20.0, 23.0)) == RoomChange(span=(20.5, 23.5))
    assert checked(RoomRequest(step=Step.DOWN), **_dual(CELSIUS, 20.0, 23.0)) == RoomChange(span=(19.5, 22.5))


def test_an_edge_or_a_value_asked_with_a_step_is_the_one_answered() -> None:
    room = _dual(CELSIUS, 20.0, 23.0, gap=1.0)
    assert checked(RoomRequest(high=25.0, step=Step.DOWN), **room) == RoomChange(span=(20.0, 25.0))
    assert checked(RoomRequest(target=25.0, step=Step.DOWN), **room) == RoomChange(span=(23.5, 26.5))


def test_a_range_not_restored_yet_has_nothing_to_step() -> None:
    assert checked(RoomRequest(enable=True, step=Step.UP), **_dual(CELSIUS, None, None)) == RoomChange(enable=True)


def test_a_range_wider_than_the_bounds_cannot_be_stepped() -> None:
    narrow = Grid(system_unit=C, target_step=0.5, clamp_min=18.0, clamp_max=30.0)
    with pytest.raises(Refused) as refused:
        checked(RoomRequest(step=Step.UP), **_dual(narrow, 16.0, 31.0))
    assert (refused.value.reason, refused.value.of_range) == ("range_too_wide", True)
