"""What one request changes in a room, or why it is refused (``room_request.checked``).

Worked by hand on two invented rooms: a °C room on half-degree steps from 16 to 31, and the
same room keeping a range of 20 to 23 with a minimum gap of 1. No Home Assistant.
"""

from __future__ import annotations

from typing import Any

import pytest

from custom_components.mxz_coordinator.grid import Grid
from custom_components.mxz_coordinator.room_request import (
    Refused,
    RoomChange,
    RoomRequest,
    checked,
)

GRID = Grid(system_unit="°C", target_step=0.5, clamp_min=16.0, clamp_max=31.0)
SINGLE: dict[str, Any] = {"grid": GRID, "dual": False, "low": None, "high": None, "gap": 1.0, "dry_refusal": None}
DUAL: dict[str, Any] = {**SINGLE, "dual": True, "low": 20.0, "high": 23.0}


@pytest.mark.parametrize(
    ("asked", "taken"),
    [(21.0, 21.0), (21.2, 21.0), (21.25, 21.5), (21.75, 22.0), (20.25, 20.5), (40.0, 31.0), (3.0, 16.0)],
)
def test_a_target_lands_on_the_rooms_step_inside_its_bounds_a_tie_half_up(asked: float, taken: float) -> None:
    assert checked(RoomRequest(target=asked), **SINGLE) == RoomChange(target=taken)


def test_the_mode_and_the_target_of_one_request_come_back_together() -> None:
    assert checked(RoomRequest(enable=True, dry=False, target=18.0), **SINGLE) == RoomChange(
        enable=True, dry=False, target=18.0,
    )


def test_a_single_target_room_has_no_edges_to_move() -> None:
    assert checked(RoomRequest(low=19.0, high=24.0), **SINGLE) == RoomChange()


def test_nothing_asked_changes_nothing() -> None:
    assert checked(RoomRequest(), **SINGLE) == RoomChange()
    assert checked(RoomRequest(), **DUAL) == RoomChange()


def test_a_range_room_takes_both_edges() -> None:
    assert checked(RoomRequest(low=19.0, high=24.0), **DUAL) == RoomChange(span=(19.0, 24.0))


def test_one_edge_asked_leaves_the_other_and_pushes_it_to_keep_the_gap() -> None:
    assert checked(RoomRequest(high=25.0), **DUAL) == RoomChange(span=(20.0, 25.0))
    assert checked(RoomRequest(low=22.5), **DUAL) == RoomChange(span=(22.5, 23.5))


def test_a_range_rooms_target_moves_the_range_keeping_its_width() -> None:
    assert checked(RoomRequest(target=25.0), **DUAL) == RoomChange(span=(23.5, 26.5))


def test_the_edges_win_over_a_target_sent_with_them() -> None:
    assert checked(RoomRequest(target=28.0, low=19.0, high=24.0), **DUAL) == RoomChange(span=(19.0, 24.0))


def test_a_range_not_restored_yet_has_nothing_to_move() -> None:
    unrestored = {**DUAL, "low": None, "high": None}
    assert checked(RoomRequest(enable=True, low=19.0, high=24.0), **unrestored) == RoomChange(enable=True)
    assert checked(RoomRequest(target=22.0), **unrestored) == RoomChange()


@pytest.mark.parametrize(
    ("request_", "reason"),
    [
        (RoomRequest(enable=True, low=22.0, high=22.5), "range_too_narrow"),
        (RoomRequest(low=24.0, high=21.0), "range_too_narrow"),
        (RoomRequest(low=10.0, high=23.0), "range_out_of_bounds"),
        (RoomRequest(low=30.5), "range_push_out_of_bounds"),
    ],
)
def test_a_range_the_rules_refuse_refuses_the_whole_request(request_: RoomRequest, reason: str) -> None:
    with pytest.raises(Refused) as refused:
        checked(request_, **DUAL)
    assert (refused.value.reason, refused.value.of_range) == (reason, True)


def test_a_range_wider_than_the_bounds_cannot_be_moved() -> None:
    wide = {**DUAL, "low": 16.0, "high": 31.0, "grid": Grid(
        system_unit="°C", target_step=0.5, clamp_min=18.0, clamp_max=30.0,
    )}
    with pytest.raises(Refused) as refused:
        checked(RoomRequest(target=22.0), **wide)
    assert (refused.value.reason, refused.value.of_range) == ("range_too_wide", True)


def test_a_dry_that_cannot_be_picked_refuses_the_target_sent_with_it() -> None:
    with pytest.raises(Refused) as refused:
        checked(RoomRequest(enable=True, dry=True, target=18.0), **{**SINGLE, "dry_refusal": "dry_not_offered"})
    assert (refused.value.reason, refused.value.of_range) == ("dry_not_offered", False)


def test_a_reason_dry_cannot_be_picked_refuses_only_a_dry_pick() -> None:
    """Heat/Cool or Off, which take a room out of Dry, and a plain target are not a pick."""
    blocked = {**SINGLE, "dry_refusal": "dry_not_offered"}
    assert checked(RoomRequest(enable=True, dry=False, target=18.0), **blocked) == RoomChange(
        enable=True, dry=False, target=18.0,
    )
    assert checked(RoomRequest(target=18.0), **blocked) == RoomChange(target=18.0)


def test_a_dry_that_can_be_picked_is_part_of_the_change() -> None:
    assert checked(RoomRequest(enable=True, dry=True), **SINGLE) == RoomChange(enable=True, dry=True)
