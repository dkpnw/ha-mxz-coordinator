"""Why a room with Leave the head on at target is parked, and how it comes back (#198, #199).

In the planner alone: no Home Assistant. ``Decision.parked_because`` names, for each room with
the option that the plan does not leave alone, why not; a room left alone, or without the
option, has no entry. A compute that cannot judge a room (disabled, or no usable reading)
forgets its engage latch, so the first compute that can judge it again reads its head, as after
a target write. Every room, head and value is invented.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from custom_components.mxz_coordinator.const import (
    MODE_COOL,
    MODE_FAN_ONLY,
    MODE_HEAT,
    MODE_OFF,
)
from custom_components.mxz_coordinator.planner import decide
from tests.test_leave_alone_plan import LIMITS, SHARED, room


def _parked(a: Any, shared: Any = SHARED, latch: dict[str, str] | None = None,
            left: dict[str, str] | None = None, **kwargs: Any) -> str | None:
    decision = decide([a], shared, {"a": ""} if latch is None else latch, {}, left or {}, **kwargs)
    return decision.parked_because.get("a")


@pytest.mark.parametrize(("changes", "because"), [
    ({"enabled": False}, "disabled"),
    ({"sensor_ok": False}, "no_reading"),
    ({"paused": True}, "paused"),
    ({"dry": True}, "dry"),
    ({"floor": MODE_HEAT}, "floor"),
    ({"temp": 67.0}, "calling"),
], ids=["disabled", "no_reading", "paused", "dry", "floor", "calling"])
def test_a_room_condition_that_parks_a_left_alone_room_is_named(
    changes: dict[str, Any], because: str,
) -> None:
    assert _parked(room(**changes), left={"a": MODE_HEAT}) == because


@pytest.mark.parametrize(("shared", "because"), [
    (replace(SHARED, drives=False), "not_driving"),
    (replace(SHARED, limits=replace(LIMITS, eco=True)), "eco"),
    (replace(SHARED, limits=replace(LIMITS, heat_lockout=True)), "lockout"),
], ids=["not_driving", "eco", "lockout"])
def test_a_house_condition_that_parks_a_left_alone_room_is_named(shared: Any, because: str) -> None:
    assert _parked(room(), shared, left={"a": MODE_HEAT}) == because


def test_a_room_left_alone_in_the_other_mode_is_parked_for_it() -> None:
    """Arbitration settles on cool (another room's call), so the room left alone in heat parks."""
    hot = replace(room("b", 74.0), leave_alone=False, head=MODE_OFF)
    decision = decide([room(), hot], replace(SHARED, mode=MODE_COOL), {"a": "", "b": ""}, {},
                      {"a": MODE_HEAT})
    assert decision.state == MODE_COOL
    assert decision.parked_because.get("a") == "other_mode"


def test_a_parked_room_waits_for_its_next_run_and_says_so() -> None:
    """No run, no memory, its head off: it waits for its next run to end."""
    assert _parked(room(head=MODE_OFF)) == "waiting_for_run"


def test_a_head_kept_in_a_persons_fan_only_says_so() -> None:
    assert _parked(room(head=MODE_FAN_ONLY), left={"a": MODE_HEAT}) == "fan_only"


def test_a_room_left_alone_or_without_the_option_has_no_reason() -> None:
    assert _parked(room(), left={"a": MODE_HEAT}) is None
    assert _parked(room(leave_alone=False, enabled=False)) is None


@pytest.mark.parametrize("changes", [{"enabled": False}, {"sensor_ok": False}],
                         ids=["disabled", "no_reading"])
def test_a_room_that_cannot_be_judged_forgets_its_latch_and_reads_its_head_on_return(
    changes: dict[str, Any],
) -> None:
    """The compute that cannot judge the room drops its left-alone memory and forgets its latch.
    The first compute that can judge it again seeds from the head: on in heat, idling, the room
    at its target, it is left alone; off, it is parked and waits for its next run."""
    out = decide([room(**changes)], SHARED, {"a": ""}, {}, {"a": MODE_HEAT})
    assert out.left_alone == {}
    assert "a" not in out.latch
    back = decide([room()], SHARED, out.latch, {}, out.left_alone)
    assert back.left_alone == {"a": MODE_HEAT}
    parked = decide([room(head=MODE_OFF)], SHARED, out.latch, {}, out.left_alone)
    assert parked.left_alone == {}
    assert parked.parked_because == {"a": "waiting_for_run"}


def test_a_room_that_can_be_judged_keeps_its_known_idle_latch() -> None:
    """The negative: an enabled room with a reading and no run keeps a known idle latch, so a
    head someone left on in heat after a park is not taken as left alone."""
    out = decide([room(head=MODE_OFF)], SHARED, {"a": ""}, {}, {})
    assert out.latch == {"a": ""}
    assert decide([room()], SHARED, out.latch, {}, {}).left_alone == {}
