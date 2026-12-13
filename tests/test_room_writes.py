"""A person's write to a room's target, range or enable, called directly: no pytest-homeassistant.

planner.target_written, enable_written and range_target: what the write does to the room's
adopt hold, engage latch, startup seed and hands-off release, in order. Each expectation is
the rule the coordinator states (``reset_engage_latch``, ``set_room_enable``,
``set_zone_range``), worked by hand; each branch has a case where it is taken and one where it
is not. Every head and value is invented.
"""

from __future__ import annotations

import itertools

from custom_components.mxz_coordinator.const import ADOPT_DELAY
from custom_components.mxz_coordinator.head_writes import HEAD_WRITE_MODE
from custom_components.mxz_coordinator.planner import (
    HeadReport,
    Latch,
    ReleaseEnded,
    SeedDropped,
    enable_written,
    range_target,
    target_written,
)
from custom_components.mxz_coordinator.timing import Arm

HEAD = "climate.a"
DROP = HeadReport(pending=None, hold=Arm("heal", (HEAD, "adopt"), None), disown=False, replan=False)
FRESH = (SeedDropped(), Latch(""))
# A turn-on from off of a room with Leave the head on at target drops the seed and forgets the
# latch: the next compute that can judge the room reads its head (#198).
FORGOTTEN = (SeedDropped(), Latch(None))


def test_a_target_write_on_a_live_enabled_room_forgets_its_latch() -> None:
    assert target_written(HEAD, startup=False, coordinator=True, enabled=True) == (DROP, Latch(None))


def test_a_target_write_decides_afresh_while_a_seed_waits_the_switch_is_off_or_the_room_is_off() -> None:
    for startup, coordinator, enabled in itertools.product((False, True), repeat=3):
        if not startup and coordinator and enabled:
            continue
        steps = target_written(HEAD, startup=startup, coordinator=coordinator, enabled=enabled)
        assert steps == (DROP, *FRESH), (startup, coordinator, enabled)


def test_a_target_write_ends_the_adopt_hold_first() -> None:
    assert target_written("climate.b", startup=True, coordinator=True, enabled=True)[0] == HeadReport(
        pending=None, hold=Arm("heal", ("climate.b", "adopt"), None), disown=False, replan=False,
    )


def test_turning_a_room_on_from_off_ends_its_release_and_decides_afresh() -> None:
    assert enable_written(HEAD, was_on=False, on=True, leave_alone=False) == (ReleaseEnded(), *FRESH, DROP)


def test_turning_a_leave_alone_room_on_from_off_ends_its_release_and_forgets_its_latch() -> None:
    assert enable_written(HEAD, was_on=False, on=True, leave_alone=True) == (ReleaseEnded(), *FORGOTTEN, DROP)


def test_turning_an_enabled_room_on_again_only_ends_its_release() -> None:
    for leave_alone in (False, True):
        assert enable_written(HEAD, was_on=True, on=True, leave_alone=leave_alone) == (ReleaseEnded(), DROP)


def test_turning_a_room_off_decides_afresh_and_keeps_its_release() -> None:
    for leave_alone in (False, True):
        assert enable_written(HEAD, was_on=True, on=False, leave_alone=leave_alone) == (*FRESH, DROP)
        assert enable_written(HEAD, was_on=False, on=False, leave_alone=leave_alone) == (*FRESH, DROP)


# A person's turn-on of a Leave the head on at target room's head, still holding: a room change
# in Home Assistant ends the hold for anything else, but the turn-on is still judged at the
# hold's end (owner decision A-judge), its hold started over.
KEPT = HeadReport(pending={"mode"}, hold=Arm("heal", (HEAD, "adopt"), ADOPT_DELAY), disown=False, replan=False)


def test_a_target_write_keeps_a_turn_on_it_still_judges() -> None:
    assert target_written(HEAD, startup=False, coordinator=True, enabled=True, kept={"mode"}) == (KEPT, Latch(None))


def test_turning_a_room_on_keeps_a_turn_on_it_still_judges() -> None:
    assert enable_written(HEAD, was_on=True, on=True, leave_alone=True, kept={"mode"}) == (ReleaseEnded(), KEPT)
    assert enable_written(HEAD, was_on=False, on=True, leave_alone=True, kept={"mode"}) == (
        ReleaseEnded(), *FORGOTTEN, KEPT,
    )


def test_turning_a_room_off_drops_a_turn_on_inside_its_hold() -> None:
    """The negative: a person's disable in Home Assistant is the later change, and wins."""
    assert enable_written(HEAD, was_on=True, on=False, leave_alone=True, kept={"mode"}) == (*FRESH, DROP)


def test_a_room_write_records_a_press_it_drops_as_seen() -> None:
    """Review 3, finding 2: an off pressed at the head, then the room turned off inside its hold.
    The press is dropped but seen; a target write does the same. A turn-on kept through an
    enable turned on is not seen yet: it is judged at its hold's end."""
    seen = HeadReport(
        pending=None, hold=Arm("heal", (HEAD, "adopt"), None), disown=False, replan=False, seen=(HEAD_WRITE_MODE,),
    )
    assert enable_written(HEAD, was_on=True, on=False, leave_alone=True, held={"mode"}, field="temperature") == (
        *FRESH, seen,
    )
    assert target_written(HEAD, startup=False, coordinator=True, enabled=True, held={"mode"}, field="temperature") == (
        seen, Latch(None),
    )
    assert enable_written(
        HEAD, was_on=True, on=True, leave_alone=True, kept={"mode"}, held={"mode"}, field="temperature",
    ) == (ReleaseEnded(), KEPT)


def test_a_ranges_target_is_its_middle() -> None:
    assert range_target(66.0, 74.0) == 70.0
    assert range_target(20.5, 23.0) == 21.75
    assert range_target(68.0, 71.0) == 69.5


def test_turning_off_a_room_whose_head_already_shows_off_records_the_off_as_seen() -> None:
    """Review 13, finding 1: an off pressed at the head that no adopt hold took (pressed while
    Home Assistant started, or its hold cut short by a start), then the room turned off. MXZ
    sends an off head no park, so the disable is the last chance to record what the head shows:
    the mode is seen, and the person's next turn-on is not read as MXZ's own."""
    seen = HeadReport(
        pending=None, hold=Arm("heal", (HEAD, "adopt"), None), disown=False, replan=False, seen=(HEAD_WRITE_MODE,),
    )
    for was_on in (True, False):
        assert enable_written(HEAD, was_on=was_on, on=False, leave_alone=True, off=True) == (*FRESH, seen)
    # With a press still held, the off is recorded once, beside the held setpoint.
    both = enable_written(
        HEAD, was_on=True, on=False, leave_alone=True, off=True, held={"mode", "setpoint"}, field="temperature",
    )
    assert both[-1].seen == (HEAD_WRITE_MODE, "temperature")


def test_only_a_disable_records_the_off_a_head_shows() -> None:
    """The negative: a head that shows anything else, and a room turned on, record nothing."""
    assert enable_written(HEAD, was_on=True, on=False, leave_alone=True, off=False) == (*FRESH, DROP)
    assert enable_written(HEAD, was_on=False, on=True, leave_alone=True, off=True) == (ReleaseEnded(), *FORGOTTEN, DROP)
    assert enable_written(HEAD, was_on=True, on=True, leave_alone=True, off=True) == (ReleaseEnded(), DROP)
