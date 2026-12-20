"""A room left alone at its target, in the planner alone: no Home Assistant.

A room with Leave the head on at target (``RoomInput.leave_alone``) whose own run ends at its
target, with its head still showing the shared mode, is left alone in that mode: the plan keeps
sending its head the shared mode with the setpoints a run would get, and the head's own
thermostat idles it. The room asks nothing of arbitration. Anything that parks a head today
parks it the normal way and takes the room out of left alone, and it is left alone again only
after its next run ends, or after a target write that finds its head on in the shared mode with no
run (owner decision, Dec 1). Nothing in the integration sets the option yet; these tests drive the
pure planner directly. Every room, head and value is invented.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace
from itertools import product
from typing import Any

import pytest

from custom_components.mxz_coordinator import planner
from custom_components.mxz_coordinator.const import (
    DEMAND_NEUTRAL,
    ENGAGE_SATISFIED,
    IDLE_ACTION_FAN_ONLY,
    IDLE_ACTION_OFF,
    IDLE_ACTION_OFF_AFTER_DRY,
    MODE_COOL,
    MODE_DRY,
    MODE_FAN_ONLY,
    MODE_HEAT,
    MODE_OFF,
)
from custom_components.mxz_coordinator.plan import Plan, RoomPlan, RoomReports
from custom_components.mxz_coordinator.planner import (
    Adoption,
    ApplyHead,
    ApplyShared,
    CallLimits,
    CoilDryMemory,
    Decision,
    HeadApply,
    HeadChange,
    HeadCommand,
    LastRun,
    ModeWriteBack,
    OffHealRecheck,
    Pressed,
    Queue,
    RoomInput,
    SetpointSettings,
    SetTarget,
    Shared,
    adopt_end,
    adopt_head_change,
    adopted,
    apply_plan,
    decide,
    head_command,
    mode_write_back,
    owes_coil_dry,
    planned_act,
)
from custom_components.mxz_coordinator.timing import Arm
from tests.clocks import time_approx

LIMITS = CallLimits(
    eco=False, eco_cool_max=85.0, eco_heat_min=55.0,
    heat_lockout=False, heat_lockout_floor=60.0,
    cool_lockout=False, cool_lockout_ceiling=80.0,
)
# Calls past 2 °F off target; engages past 1 °F; runs to the target once engaged.
SHARED = Shared(
    limits=LIMITS, demand_threshold=2.0, mode=MODE_HEAT, elapsed=None, hold=600.0,
    resting=None, by_votes=False, resume=True, accept_head_changes=True,
)
SETTINGS = SetpointSettings(
    clamp_min=50.0, clamp_max=88.0, band=2.0, step=1.0, eco_cool_max=78.0, eco_heat_min=50.0
)
CLOCK = 50_000.0
COIL_DRY = 600.0
OTHER = {MODE_HEAT: MODE_COOL, MODE_COOL: MODE_HEAT}


def room(slug: str = "a", temp: float = 70.0, **changes: Any) -> RoomInput:
    """An enabled room at its 70 °F target with the option on, its head in heat."""
    base = RoomInput(
        slug=slug, enabled=True, temp=temp, sensor_ok=True, target=70.0,
        heat_target=70.0, cool_target=70.0, heat_drift=1.0, cool_drift=1.0,
        head=MODE_HEAT, paused=False, dry=False, floor=None, safety=False,
        vote=None, holds=True, boost=0.0, leave_alone=True,
    )
    return replace(base, **changes)


def plain(slug: str, temp: float = 70.0, **changes: Any) -> RoomInput:
    """A room without the option, its head off."""
    return room(slug, temp, leave_alone=False, head=MODE_OFF, **changes)


# A row is rendered around what the room's other controllers report; these tests are about the
# plan's own keys.
NOTHING_REPORTED = RoomReports(fan_hold=False, control_reasons=[], floor={}, delivery={}, head={})


def _row(source: RoomInput, decision: Decision, index: int, dry: dict[str, Any]) -> RoomPlan:
    decided = decision.rooms[index]
    return RoomPlan(
        slug=source.slug, name=source.slug.upper(), demand=decided.demand, engage=decided.engage,
        temp=source.temp if source.sensor_ok else None, target=source.target, target_range=None,
        enabled=source.enabled, drift=1.0, drift_heat=source.heat_drift,
        drift_cool=source.cool_drift, start_points={}, sensor_health="ok", sensor_age=None,
        hands_off=None, hands_off_vote=source.vote, vote_status="none", lost_since=None,
        vote_basis={}, safety_priority=source.safety, comfort_priority_entity=None,
        comfort_priority=0.0, comfort_priority_status="off", floor_low=None, floor_high=None,
        floor_want=source.floor, dry=dry, opening={}, leave_alone=source.leave_alone,
        left_alone=decision.left_alone.get(source.slug),
        kept_fan_only=source.slug in decision.kept_fan_only,
        left_alone_ended=source.slug in decision.left_alone_ended,
        leave_alone_status=(
            ("left_alone" if source.slug in decision.left_alone else "parked") if source.leave_alone else None
        ),
    )


def plan_of(
    rooms: Sequence[RoomInput], decision: Decision, *, dry: dict[str, dict[str, Any]] | None = None,
) -> Plan:
    """The plan the coordinator builds from this decision (``MXZCoordinator._compute``)."""
    return Plan(
        rooms=[_row(source, decision, i, (dry or {}).get(source.slug, {})) for i, source in enumerate(rooms)],
        state=decision.state, standoff=decision.standoff, mode_by_hands_off=decision.by_votes,
        mode_by_safety=decision.by_safety, mode_by_comfort_priority=decision.by_comfort,
        mode_by_floor=decision.by_floor, sensors_ok=True, seconds_since_mode_change=None,
        mode_change_allowed=decision.allowed, inhibited=False,
        idle_action=IDLE_ACTION_OFF_AFTER_DRY, left_alone_reversed=decision.left_alone_reversed,
    )


def apply_head(
    source: RoomInput, *, last_run: tuple[str, float] | None = None, paused: bool | None = None,
    floor_clear: float | None = None,
) -> ApplyHead:
    return ApplyHead(
        climate_id=f"climate.{source.slug}", vane_kick=False, settling=lambda: False,
        paused=source.paused if paused is None else paused, head=source.head, hands_off=None,
        released=False, busy=False, startup=False, enabled=source.enabled, target=source.target,
        heat_target=source.heat_target, cool_target=source.cool_target, floor_clear=floor_clear,
        taken_over=None, coil_dry=lambda: CoilDryMemory(last_run=last_run, waiting=False),
    )


def apply_shared(shared: Shared = SHARED, **changes: Any) -> ApplyShared:
    base = ApplyShared(
        retired=False, coordinator=True, standby=None, inhibited=False, eco=shared.limits.eco,
        idle_action=IDLE_ACTION_OFF_AFTER_DRY, coil_dry_seconds=COIL_DRY, clock=CLOCK,
        settings=SETTINGS, mode=shared.mode, by_votes=shared.by_votes, resting=shared.resting,
    )
    return replace(base, **changes)


def apply(
    rooms: Sequence[RoomInput], decision: Decision, *, shared: Shared = SHARED,
    heads: Sequence[ApplyHead] | None = None, dry: dict[str, dict[str, Any]] | None = None,
    **changes: Any,
) -> tuple[list[HeadApply], ModeWriteBack | None]:
    parts = list(
        apply_plan(
            plan_of(rooms, decision, dry=dry),
            heads if heads is not None else [apply_head(source) for source in rooms],
            apply_shared(shared, **changes),
        )
    )
    write_backs = [part for part in parts if isinstance(part, ModeWriteBack)]
    return [part for part in parts if isinstance(part, HeadApply)], (write_backs or [None])[0]


def queued(part: HeadApply) -> HeadCommand:
    (command,) = [step.command for step in part.steps if isinstance(step, Queue)]
    return command


def run_command(source: RoomInput, mode: str) -> HeadCommand:
    """The command a running room in ``mode`` gets: the oracle for a left-alone head's."""
    return head_command(
        engage=mode, floor_run=None, temp=source.temp, enabled=True, mode=mode, idle=MODE_OFF,
        eco=False, target=source.target, heat_target=source.heat_target,
        cool_target=source.cool_target, taken=None, settings=SETTINGS,
        drift=(source.heat_drift, source.cool_drift),
    )


def left_alone_in(mode: str, *rooms: RoomInput, shared: Shared = SHARED) -> Decision:
    """A compute that finds room a already left alone in ``mode``."""
    return decide(rooms, replace(shared, mode=mode), {r.slug: "" for r in rooms}, {}, {"a": mode})


# -- 7, 8: entry ------------------------------------------------------------------------------

@pytest.mark.parametrize("mode", [MODE_HEAT, MODE_COOL])
def test_a_run_that_ends_at_target_leaves_the_head_in_the_shared_mode(mode: str) -> None:
    shared = replace(SHARED, mode=mode)
    a = room(head=mode)
    decision = decide([a], shared, {"a": mode}, {})
    assert decision.left_alone == {"a": mode}
    assert (decision.rooms[0].demand, decision.rooms[0].engage) == (DEMAND_NEUTRAL, ENGAGE_SATISFIED)
    (part,), _ = apply([a], decision, shared=shared)
    command = queued(part)
    running = run_command(a, mode)
    assert (command.mode, command.low, command.high) == (mode, running.low, running.high)
    assert command.parked_target is None
    # Its fan is handed back to auto (planner.fan_act), never boosted.
    assert command.fan == ENGAGE_SATISFIED
    # No park is read: no coil-dry memory kept and no coil-dry wakeup armed.
    assert part.steps == (Queue(command),)


def test_a_room_without_the_option_parks_as_before() -> None:
    a = room(leave_alone=False)
    decision = decide([a], SHARED, {"a": MODE_HEAT}, {})
    assert decision.left_alone == {}
    (part,), _ = apply([a], decision)
    command = queued(part)
    assert command.mode == MODE_OFF
    assert command.parked_target == 70.0


@pytest.mark.parametrize("shown", [MODE_OFF, MODE_FAN_ONLY, MODE_COOL, MODE_DRY, "unavailable", None])
def test_entry_needs_the_head_to_show_the_mode(shown: str | None) -> None:
    a = room(head=shown)
    decision = decide([a], SHARED, {"a": MODE_HEAT}, {})
    assert decision.left_alone == {}
    assert decision.coasted is True
    if shown not in ("unavailable", None):
        (part,), _ = apply([a], decision)
        assert queued(part).mode in (MODE_OFF, MODE_FAN_ONLY)


def test_a_left_alone_room_stays_left_alone_while_it_is_satisfied() -> None:
    a = room(temp=69.5)
    decision = left_alone_in(MODE_HEAT, a)
    assert decision.left_alone == {"a": MODE_HEAT}
    assert decision.coasted is False
    # Whatever its head shows now: a person's off press is read by adoption, not here.
    assert left_alone_in(MODE_HEAT, replace(a, head=MODE_OFF)).left_alone == {"a": MODE_HEAT}


def test_a_target_change_inside_drift_sends_the_new_setpoint_in_the_mode() -> None:
    a = room(temp=70.0, target=71.0, heat_target=71.0, cool_target=71.0)
    decision = left_alone_in(MODE_HEAT, a)
    assert decision.left_alone == {"a": MODE_HEAT}
    (part,), _ = apply([a], decision)
    command = queued(part)
    assert (command.mode, command.low) == (MODE_HEAT, run_command(a, MODE_HEAT).low)


def test_a_room_that_calls_again_runs_and_is_no_longer_left_alone() -> None:
    a = room(temp=68.5)
    decision = left_alone_in(MODE_HEAT, a)
    assert decision.rooms[0].engage == MODE_HEAT
    assert decision.left_alone == {}
    assert decision.left_alone_reversed is False
    (part,), _ = apply([a], decision)
    assert queued(part).fan == MODE_HEAT  # a run: the fan boost follows it


# -- 9: each exit is a normal park ------------------------------------------------------------

def _exit(change: str) -> tuple[list[RoomInput], Shared, dict[str, Any]]:
    """Room a left alone in heat, and the change that takes it out."""
    a = room()
    rooms = [a, plain("b")]
    shared = SHARED
    extra: dict[str, Any] = {}
    if change == "flip":
        rooms[1] = plain("b", temp=72.5)  # demands cool
    elif change == "far_side":
        rooms[0] = replace(a, temp=71.5)  # past its cool drift, inside the demand band
    elif change == "sensor":
        rooms[0] = replace(a, sensor_ok=False)
    elif change == "paused":
        rooms[0] = replace(a, paused=True)
    elif change == "dry":
        rooms[0] = replace(a, dry=True, head=MODE_DRY)
        extra["dry"] = {"a": {"dry": "held", "dry_vote": MODE_COOL}}
    elif change == "disabled":
        rooms[0] = replace(a, enabled=False)
    elif change == "eco":
        shared = replace(SHARED, limits=replace(LIMITS, eco=True))
    elif change == "lockout":
        shared = replace(SHARED, limits=replace(LIMITS, heat_lockout=True))
    elif change == "floor":
        rooms[0] = replace(a, enabled=False, holds=False, floor=MODE_HEAT, temp=50.0)
    elif change == "coordinator":
        shared = replace(SHARED, drives=False)
    elif change == "option":
        rooms[0] = replace(a, leave_alone=False)
    return rooms, shared, extra


EXITS = [
    "flip", "far_side", "sensor", "paused", "dry", "disabled", "eco", "lockout", "floor",
    "coordinator", "option",
]


@pytest.mark.parametrize("change", EXITS)
def test_each_exit_takes_the_room_out_of_left_alone(change: str) -> None:
    rooms, shared, _ = _exit(change)
    before = decide(rooms[:1] if change == "flip" else [room()], SHARED, {"a": ""}, {}, {"a": MODE_HEAT})
    assert before.left_alone == {"a": MODE_HEAT}
    decision = decide(rooms, shared, {r.slug: "" for r in rooms}, {}, {"a": MODE_HEAT})
    assert decision.left_alone == {}


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ("flip", MODE_OFF),  # heat leaves no wet coil
        ("far_side", MODE_OFF),  # a standoff loser: the idle park
        ("sensor", MODE_OFF),
        ("paused", MODE_OFF),  # straight to off
        ("disabled", MODE_OFF),
        ("eco", MODE_OFF),
        ("lockout", MODE_OFF),  # held off by the lockout, as a run that ends under it
        ("option", MODE_OFF),
    ],
)
def test_each_exit_queues_the_park(change: str, expected: str) -> None:
    rooms, shared, extra = _exit(change)
    decision = decide(rooms, shared, {r.slug: "" for r in rooms}, {}, {"a": MODE_HEAT})
    parts, _ = apply(rooms, decision, shared=shared, **extra)
    command = queued(parts[0])
    assert command.mode == expected
    assert command.mode != decision.state


def test_dry_holds_the_head_and_is_not_left_alone() -> None:
    rooms, shared, extra = _exit("dry")
    decision = decide(rooms, shared, {"a": "", "b": ""}, {}, {"a": MODE_HEAT})
    assert decision.left_alone == {}
    parts, _ = apply(rooms, decision, shared=shared, **extra)
    assert parts[0].skip == "dry"


@pytest.mark.parametrize(
    ("mode", "limits"),
    [
        (MODE_COOL, LIMITS),  # Dry's cool vote keeps cool
        (MODE_HEAT, replace(LIMITS, cool_lockout=True)),  # a cool lockout drops Dry's vote
    ],
)
def test_dry_takes_a_left_alone_room_out_when_the_mode_stays(mode: str, limits: CallLimits) -> None:
    """Dry takes the room out even with no flip to do it (review 3): the head is the person's
    dry, never a left-alone head in the shared mode."""
    shared = replace(SHARED, mode=mode, limits=limits)
    rooms = [room(dry=True, head=MODE_DRY), plain("b")]
    decision = left_alone_in(mode, *rooms, shared=shared)
    assert decision.state == mode
    assert decision.left_alone == {}
    assert decision.coasted is True
    dry_vote = None if limits.cool_lockout else MODE_COOL
    assert decision.rooms[0].dry_vote == dry_vote
    parts, _ = apply(rooms, decision, shared=shared, dry={"a": {"dry": "held", "dry_vote": dry_vote}})
    assert parts[0].skip == "dry"


def test_a_floor_run_takes_the_head_over() -> None:
    rooms, shared, _ = _exit("floor")
    decision = decide(rooms, shared, {"b": ""}, {}, {"a": MODE_HEAT})
    assert decision.left_alone == {}
    parts, _ = apply(rooms, decision, shared=shared, heads=[
        apply_head(rooms[0], floor_clear=55.0), apply_head(rooms[1]),
    ])
    command = queued(parts[0])
    assert (command.mode, command.fan) == (MODE_HEAT, None)  # the floor's run, not the room's


def test_coordinator_off_or_a_standby_park_forgets_the_room() -> None:
    """The plan does not drive the heads: nothing is left alone, so the next live plan parks it."""
    rooms, shared, _ = _exit("coordinator")
    decision = decide(rooms, shared, {"a": "", "b": ""}, {}, {"a": MODE_HEAT})
    assert decision.left_alone == {}
    live = decide(rooms, SHARED, decision.latch, {}, decision.left_alone)
    assert live.left_alone == {}
    parts, _ = apply(rooms, live)
    assert queued(parts[0]).mode == MODE_OFF
    # A fixed standby park sends every head the park mode, mode only.
    parts, write_back = apply(rooms, decision, standby=MODE_OFF, inhibited=True)
    assert [queued(part).mode for part in parts] == [MODE_OFF, MODE_OFF]
    assert write_back is None


# A lockout ends a run the way reaching the target does (logic.engage_with_latch), but the room
# is not at its target: a head left on would go on heating or cooling a room the lockout holds
# off. It parks as eco does, and waits for its next run to end (or a target write, as eco does).

LOCKOUT = {
    MODE_HEAT: replace(LIMITS, heat_lockout=True),  # heat held off at or above 60 °F
    MODE_COOL: replace(LIMITS, cool_lockout=True),  # cool held off at or below 80 °F
}
SHORT = {MODE_HEAT: 67.0, MODE_COOL: 73.0}  # past the drift, short of the 70 °F target


@pytest.mark.parametrize("mode", [MODE_HEAT, MODE_COOL])
def test_a_run_a_lockout_ends_is_not_left_alone(mode: str) -> None:
    shared = replace(SHARED, mode=mode, limits=LOCKOUT[mode])
    a = room(temp=SHORT[mode], head=mode)
    decision = decide([a], shared, {"a": mode}, {})
    assert decision.rooms[0].engage == ENGAGE_SATISFIED
    assert decision.left_alone == {}
    (part,), _ = apply([a], decision, shared=shared)
    assert queued(part).mode in (MODE_OFF, MODE_FAN_ONLY)
    # The control: with the other side's lockout on, the same run end leaves it alone.
    other = replace(shared, limits=LOCKOUT[OTHER[mode]])
    assert decide([replace(a, temp=70.0)], other, {"a": mode}, {}).left_alone == {"a": mode}


@pytest.mark.parametrize("mode", [MODE_HEAT, MODE_COOL])
def test_a_lockout_takes_a_left_alone_room_out(mode: str) -> None:
    shared = replace(SHARED, mode=mode, limits=LOCKOUT[mode])
    a = room(temp=SHORT[mode], head=mode)
    decision = left_alone_in(mode, a, shared=shared)
    assert decision.left_alone == {}
    assert decision.coasted is True
    (part,), _ = apply([a], decision, shared=shared)
    assert queued(part).mode in (MODE_OFF, MODE_FAN_ONLY)
    # The other side's lockout leaves it alone.
    other = replace(shared, limits=LOCKOUT[OTHER[mode]])
    assert left_alone_in(mode, replace(a, temp=70.0), shared=other).left_alone == {"a": mode}


# -- 10: no wake to idle ----------------------------------------------------------------------

def test_after_a_park_the_room_stays_parked_until_its_next_run_ends() -> None:
    a, b = room(), plain("b")
    left = {"a": MODE_HEAT}
    latch = {"a": "", "b": ""}
    # A flip away parks it.
    away = decide([a, replace(b, temp=72.5)], SHARED, latch, {}, left)
    assert (away.state, away.left_alone) == (MODE_COOL, {})
    # The flip back finds it satisfied: it stays parked, whatever its head shows, until its next
    # run ends or a target write re-seeds it from a head on in the mode
    # (test_a_target_write_returns_a_parked_room_to_left_alone).
    for shown in (MODE_OFF, MODE_HEAT):
        back = decide(
            [replace(a, head=shown), replace(b, temp=67.5)],
            replace(SHARED, mode=MODE_COOL, elapsed=600.0), away.latch, {}, away.left_alone,
        )
        assert (back.state, back.left_alone) == (MODE_HEAT, {})
        parts, _ = apply([replace(a, head=shown), replace(b, temp=67.5)], back, shared=replace(
            SHARED, mode=MODE_COOL))
        assert queued(parts[0]).mode == MODE_OFF
        # Later computes in that mode, with no run, keep it parked too.
        still = decide([replace(a, head=shown), b], SHARED, back.latch, {}, back.left_alone)
        assert (still.state, still.left_alone) == (MODE_HEAT, {})
    # Its own next run, then its end, leave it alone again.
    run = decide([replace(a, temp=68.5, head=MODE_OFF), b], SHARED, back.latch, {}, back.left_alone)
    assert run.rooms[0].engage == MODE_HEAT and run.left_alone == {}
    ended = decide([a, b], SHARED, run.latch, {}, run.left_alone)
    assert ended.left_alone == {"a": MODE_HEAT}


def _parked(how: str) -> tuple[RoomInput, RoomInput, dict[str, str]]:
    """Room a was left alone in heat and is now parked, satisfied, its head still showing heat
    (a person turned it on at the wall, or MXZ's park has not been reported yet). Its latch."""
    a, b = room(), plain("b")
    if how == "flip":
        # A flip away and back, as in test_after_a_park_the_room_stays_parked_until_its_next_run_ends.
        away = decide([a, replace(b, temp=72.5)], SHARED, {"a": "", "b": ""}, {}, {"a": MODE_HEAT})
        parked = decide(
            [a, replace(b, temp=67.5)], replace(SHARED, mode=MODE_COOL, elapsed=600.0),
            away.latch, {}, away.left_alone,
        )
        assert parked.state == MODE_HEAT
    else:
        # Eco parks it; the next compute is after eco ends (owner decision Q4).
        eco = replace(SHARED, limits=replace(LIMITS, eco=True))
        parked = decide([a, b], eco, {"a": "", "b": ""}, {}, {"a": MODE_HEAT})
    assert parked.left_alone == {}
    return a, b, parked.latch


@pytest.mark.parametrize("how", ["flip", "eco"])
@pytest.mark.parametrize("target", [70.0, 70.5])
def test_a_target_write_returns_a_parked_room_to_left_alone(how: str, target: float) -> None:
    """Owner decision (Dec 1): a setpoint or target write returns a room to left alone, a parked
    room included. The write forgets the latch, and the re-seed leaves alone a head it finds on in
    the shared mode with no run, the room satisfied. With no write the room stays parked."""
    a, b, latch = _parked(how)
    stays = decide([a, b], SHARED, latch, {}, {})
    assert stays.left_alone == {}
    parts, _ = apply([a, b], stays)
    assert queued(parts[0]).mode == MODE_OFF
    # The write (planner.target_written) forgets room a's latch.
    written = replace(a, target=target, heat_target=target, cool_target=target)
    forgot = {slug: run for slug, run in latch.items() if slug != "a"}
    decision = decide([written, b], SHARED, forgot, {}, {})
    assert decision.latch["a"] == ""
    assert decision.rooms[0].engage == ENGAGE_SATISFIED
    assert decision.left_alone == {"a": MODE_HEAT}
    parts, _ = apply([written, b], decision)
    command = queued(parts[0])
    running = run_command(written, MODE_HEAT)
    assert (command.mode, command.low, command.high) == (MODE_HEAT, running.low, running.high)


def test_a_run_that_ends_with_a_call_the_other_way_is_not_left_alone() -> None:
    """The reading jumps past the threshold on the other side as the run ends, with the hold
    still holding the mode: the room steps out of its run but calls, so it is not left alone
    (found by the mode-hold model's AloneHasNoCall)."""
    held = replace(SHARED, elapsed=10.0)
    decision = decide([room(temp=72.5)], held, {"a": MODE_HEAT}, {})
    assert decision.state == MODE_HEAT
    assert (decision.rooms[0].demand, decision.rooms[0].engage) == (MODE_COOL, ENGAGE_SATISFIED)
    assert decision.left_alone == {}


def test_a_run_that_ends_in_a_flip_is_not_left_alone() -> None:
    """The same compute ends the run and turns the shared mode: the room parks."""
    decision = decide([room(), plain("b", temp=72.5)], SHARED, {"a": MODE_HEAT, "b": ""}, {})
    assert decision.state == MODE_COOL
    assert decision.left_alone == {}


# -- 11: it asks nothing of arbitration ------------------------------------------------------

def test_a_left_alone_room_asks_nothing_of_arbitration() -> None:
    decision = left_alone_in(MODE_HEAT, room(), plain("b"))
    a = decision.rooms[0]
    assert (a.demand, a.engage, a.held_demand, a.held_engage, a.dry_vote) == (
        DEMAND_NEUTRAL, ENGAGE_SATISFIED, DEMAND_NEUTRAL, ENGAGE_SATISFIED, None,
    )
    assert decision.standoff is False
    # Resting mode on the other side flips once allowed, and parks it.
    resting = replace(SHARED, resting=MODE_COOL)
    rested = left_alone_in(MODE_HEAT, room(), plain("b"), shared=resting)
    assert (rested.state, rested.left_alone) == (MODE_COOL, {})
    parts, _ = apply([room(), plain("b")], rested, shared=resting)
    assert queued(parts[0]).mode == MODE_OFF
    # A room that is running keeps the mode from Resting mode: the control.
    running = decide([room(temp=69.5), plain("b")], resting, {"a": MODE_HEAT, "b": ""}, {})
    assert running.state == MODE_HEAT


# -- 12: a votes-only flip that reverses a left-alone head is stamped ------------------------

def _votes_flip(left: dict[str, str]) -> tuple[Decision, ModeWriteBack | None]:
    rooms = [room(), plain("b", enabled=False, vote=MODE_COOL)]
    decision = decide(rooms, SHARED, {"a": ""}, {}, left)
    _, write_back = apply(rooms, decision)
    return decision, write_back


def test_a_votes_only_flip_that_parks_a_left_alone_head_starts_the_hold() -> None:
    decision, write_back = _votes_flip({"a": MODE_HEAT})
    assert (decision.state, decision.by_votes, decision.left_alone_reversed) == (MODE_COOL, True, True)
    assert write_back is not None
    assert (write_back.changed, write_back.stamp, write_back.by_votes) == (True, True, True)


def test_a_votes_only_flip_with_no_left_alone_head_starts_no_hold() -> None:
    decision, write_back = _votes_flip({})
    assert (decision.state, decision.by_votes, decision.left_alone_reversed) == (MODE_COOL, True, False)
    assert write_back is not None
    assert (write_back.changed, write_back.stamp) == (True, False)


def _restart_votes_flip(
    mode: str, a: RoomInput, limits: CallLimits = LIMITS,
) -> tuple[Decision, HeadApply, ModeWriteBack | None]:
    """The first compute after a start: room a's head is found in ``mode``, idling, and a
    disabled room's hands-off vote asks for the other mode."""
    shared = replace(SHARED, mode=mode, limits=limits)
    rooms = [a, plain("b", enabled=False, vote=OTHER[mode])]
    decision = decide(rooms, shared, {}, {"a": None, "b": None})
    parts, write_back = apply(rooms, decision, shared=shared)
    return decision, parts[0], write_back


@pytest.mark.parametrize("mode", [MODE_HEAT, MODE_COOL])
def test_a_votes_only_flip_on_the_first_compute_after_a_start_starts_the_hold(mode: str) -> None:
    """A resumed start finds the head left on in the shared mode; a flip only votes asked for
    parks it in the same compute. It reverses a head MXZ left on, so the hold starts, and the
    coast follow-up re-sends the park."""
    decision, part, write_back = _restart_votes_flip(mode, room(head=mode, action="idle"))
    assert decision.startup == {}
    assert (decision.state, decision.by_votes) == (OTHER[mode], True)
    assert decision.left_alone == {}
    assert decision.left_alone_reversed is True
    assert decision.coasted is True
    assert write_back is not None
    assert (write_back.changed, write_back.stamp) == (True, True)
    assert queued(part).mode == (MODE_OFF if mode == MODE_HEAT else MODE_FAN_ONLY)


@pytest.mark.parametrize("mode", [MODE_HEAT, MODE_COOL])
@pytest.mark.parametrize("change", ["eco", "lockout"])
def test_a_head_a_start_found_left_on_counts_even_when_it_may_not_stay(mode: str, change: str) -> None:
    """The head was left on before the start; eco or the mode's lockout now parks it, and the
    flip in the same compute reverses it all the same."""
    limits = replace(LIMITS, eco=True) if change == "eco" else LOCKOUT[mode]
    decision, _, write_back = _restart_votes_flip(mode, room(head=mode, action="idle"), limits)
    assert (decision.state, decision.by_votes) == (OTHER[mode], True)
    assert (decision.left_alone, decision.left_alone_reversed, decision.coasted) == ({}, True, True)
    assert write_back is not None
    assert write_back.stamp is True


@pytest.mark.parametrize("mode", [MODE_HEAT, MODE_COOL])
@pytest.mark.parametrize("change", ["no_option", "head_off", "other_mode"])
def test_a_votes_only_flip_after_a_start_with_no_head_left_on_starts_no_hold(
    mode: str, change: str,
) -> None:
    a = {
        "no_option": room(head=mode, action="idle", leave_alone=False),
        "head_off": room(head=MODE_OFF, action="idle"),
        "other_mode": room(head=OTHER[mode], action="idle"),
    }[change]
    decision, _, write_back = _restart_votes_flip(mode, a)
    assert (decision.state, decision.by_votes) == (OTHER[mode], True)
    assert decision.left_alone_reversed is False
    assert write_back is not None
    assert (write_back.changed, write_back.stamp) == (True, False)


@pytest.mark.parametrize("by_hands_off", [True, False])
def test_mode_write_back_stamps_a_reversal_of_a_left_alone_head(by_hands_off: bool) -> None:
    step = mode_write_back(
        MODE_HEAT, False, state=MODE_COOL, by_hands_off=by_hands_off, calls=(), resting=None,
        reversed_left_alone=True,
    )
    assert step.stamp is True
    assert mode_write_back(
        MODE_HEAT, False, state=MODE_COOL, by_hands_off=by_hands_off, calls=(), resting=None,
    ).stamp is (not by_hands_off)


def test_a_compute_with_no_flip_reverses_nothing() -> None:
    assert left_alone_in(MODE_HEAT, room()).left_alone_reversed is False


def test_a_flip_back_to_the_mode_a_room_is_left_alone_in_reverses_nothing() -> None:
    """A person picked cool at the shared-mode select while room a was left alone in heat. Once
    the hold allows, a flip only votes ask for, back to heat, takes no head out of the mode it was
    left alone in: no hold starts, as on main, and the room stays left alone (review 3)."""
    shared = replace(SHARED, mode=MODE_COOL, elapsed=600.0)
    rooms = [room(), plain("b", enabled=False, vote=MODE_HEAT)]
    decision = decide(rooms, shared, {"a": ""}, {}, {"a": MODE_HEAT})
    assert (decision.state, decision.by_votes) == (MODE_HEAT, True)
    assert decision.left_alone == {"a": MODE_HEAT}
    assert decision.left_alone_reversed is False
    _, write_back = apply(rooms, decision, shared=shared)
    assert write_back is not None
    assert (write_back.changed, write_back.stamp) == (True, False)


def test_a_seed_in_a_room_without_the_option_reverses_nothing() -> None:
    """No recorded shared mode (arbitration starts from cool), a room without the option whose
    latch a target write forgot, its head in cool, and a disabled room voting heat. The head is not
    one MXZ left on, so the votes-only flip is no coast and starts no hold, as on main (review 3)."""
    shared = replace(SHARED, mode="")
    rooms = [room(head=MODE_COOL, leave_alone=False), plain("b", enabled=False, vote=MODE_HEAT)]
    decision = decide(rooms, shared, {}, {}, {})
    assert decision.latch == {"a": ""}
    assert (decision.state, decision.by_votes) == (MODE_HEAT, True)
    assert (decision.left_alone, decision.coasted, decision.left_alone_reversed) == ({}, False, False)
    _, write_back = apply(rooms, decision, shared=shared)
    assert write_back is not None
    assert (write_back.changed, write_back.stamp) == (True, False)


SEEDS = {"start": ({}, {"a": None}), "target_write": ({}, {})}  # (latch, startup)


@pytest.mark.parametrize("mode", [MODE_HEAT, MODE_COOL])
@pytest.mark.parametrize("seed", list(SEEDS))
def test_a_head_a_seed_finds_running_is_in_its_run_not_left_alone(mode: str, seed: str) -> None:
    """A start's or a target write's seed finds the head running the shared mode by its own
    action: the room is in its run, and it decides as a room whose latch held that run (review 3).
    A run still going is no coast; a run that ends in a flip only votes ask for starts no hold."""
    latch, startup = SEEDS[seed]
    action = "heating" if mode == MODE_HEAT else "cooling"
    shared = replace(SHARED, mode=mode)
    short = room(temp=69.8 if mode == MODE_HEAT else 70.2, head=mode, action=action)
    going = decide([short], shared, dict(latch), dict(startup))
    known = decide([short], shared, {"a": mode}, {})
    assert (going.latch, going.rooms[0].engage) == ({"a": mode}, mode)
    for decision in (going, known):
        assert (decision.left_alone, decision.coasted, decision.left_alone_reversed) == ({}, False, False)
    rooms = [room(head=mode, action=action), plain("b", enabled=False, vote=OTHER[mode])]
    ends = decide(rooms, shared, dict(latch), dict(startup))
    known = decide(rooms, shared, {"a": mode}, {})
    for decision in (ends, known):
        assert (decision.state, decision.by_votes) == (OTHER[mode], True)
        assert (decision.left_alone, decision.coasted, decision.left_alone_reversed) == ({}, True, False)
        _, write_back = apply(rooms, decision, shared=shared)
        assert write_back is not None
        assert (write_back.changed, write_back.stamp) == (True, False)


# -- 13: the coil-dry run when it leaves cool -------------------------------------------------

def _leave_cool(source: RoomInput, last_run: tuple[str, float] | None) -> HeadApply:
    """Room a left alone in cool; room b's heat demand flips the shared mode."""
    cool = replace(SHARED, mode=MODE_COOL)
    rooms = [source, plain("b", temp=67.5)]
    decision = decide(rooms, cool, {"a": "", "b": ""}, {}, {"a": MODE_COOL})
    assert decision.state == MODE_HEAT
    parts, _ = apply(rooms, decision, shared=cool, heads=[
        apply_head(rooms[0], last_run=last_run), apply_head(rooms[1]),
    ])
    return parts[0]


def test_leaving_cool_owes_the_full_coil_dry_run_from_now() -> None:
    part = _leave_cool(room(head=MODE_COOL), (MODE_COOL, CLOCK - 10 * COIL_DRY))
    assert part.steps[0] == LastRun((MODE_COOL, time_approx(CLOCK)))
    arms = [step for step in part.steps if isinstance(step, Arm)]
    assert len(arms) == 1 and arms[0].name == "dry" and arms[0].delay is not None
    assert queued(part).mode == MODE_FAN_ONLY


def test_leaving_heat_owes_none() -> None:
    a = room(head=MODE_HEAT)
    rooms = [a, plain("b", temp=72.5)]
    decision = decide(rooms, SHARED, {"a": "", "b": ""}, {}, {"a": MODE_HEAT})
    parts, _ = apply(rooms, decision, heads=[apply_head(a, last_run=None), apply_head(rooms[1])])
    assert not [step for step in parts[0].steps if isinstance(step, (LastRun, Arm))]
    assert queued(parts[0]).mode == MODE_OFF


def test_a_room_without_the_option_keeps_its_old_stamp() -> None:
    part = _leave_cool(room(head=MODE_COOL, leave_alone=False), (MODE_COOL, CLOCK - 10 * COIL_DRY))
    assert not [step for step in part.steps if isinstance(step, (LastRun, Arm))]
    assert queued(part).mode == MODE_OFF


@pytest.mark.parametrize(
    ("status", "ended", "owed"),
    [
        # The option acts now and the room is not left alone: any idle park of a head showing
        # cool owes the full run, whatever compute took it out of left alone (review 3).
        ("parked", False, True),
        # A head the option may not be used on, or one the guard stopped, keeps its last run.
        ("not_eligible", False, False),
        ("stopped", False, False),
        # The stop's own compute takes the head out of left alone: that park owes the run.
        ("stopped", True, True),
    ],
)
def test_a_cool_park_owes_the_full_coil_dry_run_while_the_option_acts(
    status: str, ended: bool, owed: bool,
) -> None:
    """``owes_coil_dry`` reads whether the option acts for the room now, not one compute's
    exit: a park whose compute did not take the room out of left alone still owes the run."""
    cool = replace(SHARED, mode=MODE_COOL)
    a = room(head=MODE_COOL)
    rooms = [a, plain("b", temp=67.5)]
    # No left-alone memory going in: this compute takes nothing out of left alone.
    decision = decide(rooms, cool, {"a": "", "b": ""}, {})
    assert decision.state == MODE_HEAT
    assert decision.left_alone == {} and decision.left_alone_ended == frozenset()
    row = replace(plan_of(rooms, decision).rooms[0], leave_alone_status=status, left_alone_ended=ended)
    assert row.engage == ENGAGE_SATISFIED
    head = apply_head(a, last_run=(MODE_COOL, CLOCK - 10 * COIL_DRY))
    assert owes_coil_dry(row, head, decision.state, eco=False) is owed
    # The rule's other conditions still hold it back: eco, a disabled head, a head not in cool.
    assert owes_coil_dry(row, head, decision.state, eco=True) is False
    assert owes_coil_dry(row, replace(head, enabled=False), decision.state, eco=False) is False
    assert owes_coil_dry(row, replace(head, head=MODE_HEAT), decision.state, eco=False) is False
    # A room without the option never owes it.
    assert owes_coil_dry(replace(row, leave_alone=False), head, decision.state, eco=False) is False


@pytest.mark.parametrize("change", ["disabled", "eco", "paused"])
def test_disable_eco_and_pause_still_park_off_at_once(change: str) -> None:
    cool = replace(SHARED, mode=MODE_COOL)
    a = room(head=MODE_COOL)
    if change == "disabled":
        a = replace(a, enabled=False)
    elif change == "paused":
        a = replace(a, paused=True)
    else:
        cool = replace(cool, limits=replace(LIMITS, eco=True))
    decision = decide([a], cool, {"a": ""}, {}, {"a": MODE_COOL})
    assert decision.left_alone == {}
    (part,), _ = apply([a], decision, shared=cool, heads=[apply_head(a, last_run=None)])
    assert queued(part).mode == MODE_OFF


# -- 14: the planned act is the shared mode ---------------------------------------------------

def _never() -> str:
    raise AssertionError("a left-alone head's idle park is not read")


def _planned(left: str | None, **changes: Any) -> str | None:
    kwargs: dict[str, Any] = {
        "active": None, "paused": False, "state": MODE_HEAT, "engage": ENGAGE_SATISFIED,
        "enabled": True, "eco": False, "idle": _never if left else (lambda: MODE_OFF), "left": left,
    }
    return planned_act(**{**kwargs, **changes})


def test_the_planned_act_of_a_left_alone_room_is_the_shared_mode_whatever_the_head_shows() -> None:
    assert _planned(MODE_HEAT) == MODE_HEAT
    # Not left alone: its idle park, as before.
    assert _planned(None) == MODE_OFF
    # A plan for the other mode leaves nothing alone in this one.
    assert _planned(MODE_COOL, idle=lambda: MODE_OFF) == MODE_OFF
    # Disabled, eco and a pause still want it off; a running delivery owns its act.
    assert _planned(MODE_HEAT, enabled=False) == MODE_OFF
    assert _planned(MODE_HEAT, eco=True) == MODE_OFF
    assert _planned(MODE_HEAT, paused=True) == MODE_OFF
    assert _planned(MODE_HEAT, active=MODE_FAN_ONLY) == MODE_FAN_ONLY


def _off_press(planned: Callable[[], str | None]) -> Adoption | None:
    return adopt_head_change(HeadChange(
        moved={"mode"}, accept=True, retired=False, coordinator=True, inhibited=False, eco=False,
        starting=False, hands_off=False, floor=False, paused=False, stale=False, mode=MODE_OFF,
        mode_own=False, enabled=True, planned=planned, field=None, setpoint=None,
        setpoint_own=False, setpoint_stale=False, driven=False, target=None, current=70.0, step=0.5,
    ))


def test_an_off_press_at_a_left_alone_head_disables_the_room() -> None:
    assert _off_press(lambda: _planned(MODE_HEAT)) == Adoption(enable=False)
    # Parked off by the plan, the same press is no person's change: the control.
    assert _off_press(lambda: _planned(None)) is None


# -- a person's fan_only at a left-alone head (owner decision, Nov 30 7:00 PM) -----------------
# It is kept as a manual pick until the room next needs conditioning: never put back in the
# shared mode, and never parked off. The room is not left alone while it is kept, and its next
# run's end leaves it alone again (review 2, finding 2).

IDLE_ACTIONS = [IDLE_ACTION_OFF_AFTER_DRY, IDLE_ACTION_OFF, IDLE_ACTION_FAN_ONLY]


@pytest.mark.parametrize("mode", [MODE_HEAT, MODE_COOL])
@pytest.mark.parametrize("idle_action", IDLE_ACTIONS)
def test_a_fan_only_press_at_a_left_alone_head_takes_it_out_and_keeps_fan_only(
    mode: str, idle_action: str,
) -> None:
    shared = replace(SHARED, mode=mode)
    a = room(head=MODE_FAN_ONLY)
    decision = left_alone_in(mode, a)
    assert decision.left_alone == {}
    assert decision.kept_fan_only == {"a"}
    (part,), _ = apply(
        [a], decision, shared=shared, idle_action=idle_action,
        heads=[apply_head(a, last_run=(mode, CLOCK - 60.0))],
    )
    assert queued(part).mode == MODE_FAN_ONLY
    # No park is read: no coil-dry wakeup that would turn it off later, no new last run.
    assert not [step for step in part.steps if isinstance(step, (LastRun, Arm))]


def test_the_planned_act_of_a_kept_fan_only_is_fan_only() -> None:
    assert _planned(None, kept_fan_only=True, idle=_never) == MODE_FAN_ONLY
    # Disabled, eco and a pause still want the head off, as for any room.
    assert _planned(None, kept_fan_only=True, idle=_never, enabled=False) == MODE_OFF
    assert _planned(None, kept_fan_only=True, idle=_never, eco=True) == MODE_OFF
    assert _planned(None, kept_fan_only=True, idle=_never, paused=True) == MODE_OFF


def test_the_fan_only_is_kept_until_the_room_next_runs_and_that_run_end_leaves_it_alone() -> None:
    a = room(head=MODE_FAN_ONLY)
    first = left_alone_in(MODE_HEAT, a)
    again = decide([a], SHARED, first.latch, {}, first.left_alone, kept_fan_only=first.kept_fan_only)
    assert (again.left_alone, again.kept_fan_only) == ({}, {"a"})
    assert again.coasted is False
    # Dropping the room from left alone is not enough: the idle park would send off.
    for idle_action in IDLE_ACTIONS:
        (part,), _ = apply([a], again, idle_action=idle_action, heads=[apply_head(a, last_run=None)])
        assert queued(part).mode == MODE_FAN_ONLY
    # Its next run takes the head into the mode, and that run's end leaves it alone again.
    calls = replace(a, temp=68.5)
    run = decide([calls], SHARED, again.latch, {}, again.left_alone, kept_fan_only=again.kept_fan_only)
    assert run.rooms[0].engage == MODE_HEAT
    assert (run.left_alone, run.kept_fan_only) == ({}, frozenset())
    (part,), _ = apply([calls], run)
    assert queued(part).mode == MODE_HEAT
    ended = decide(
        [room(head=MODE_HEAT)], SHARED, run.latch, {}, run.left_alone, kept_fan_only=run.kept_fan_only,
    )
    assert (ended.left_alone, ended.kept_fan_only) == ({"a": MODE_HEAT}, frozenset())


@pytest.mark.parametrize("idle_action", IDLE_ACTIONS)
def test_a_fan_only_head_the_plan_did_not_leave_alone_parks_as_before(idle_action: str) -> None:
    """MXZ's own fan_only on a parked head (the coil-dry run, or the idle action) is no person's
    pick: the park goes on as before."""
    a = room(head=MODE_FAN_ONLY)
    decision = decide([a], SHARED, {"a": ""}, {}, {})
    assert (decision.left_alone, decision.kept_fan_only) == ({}, frozenset())
    (part,), _ = apply(
        [a], decision, idle_action=idle_action,
        heads=[apply_head(a, last_run=(MODE_COOL, CLOCK - 10 * COIL_DRY))],
    )
    assert queued(part).mode == (MODE_FAN_ONLY if idle_action == IDLE_ACTION_FAN_ONLY else MODE_OFF)


@pytest.mark.parametrize("shown", [MODE_OFF, MODE_COOL])
def test_the_kept_fan_only_ends_when_the_head_shows_something_else(shown: str) -> None:
    """The head parks as a room the plan never kept parks (cool first owes its coil-dry run)."""
    a = room(head=shown)
    decision = decide([a], SHARED, {"a": ""}, {}, {}, kept_fan_only={"a"})
    assert (decision.left_alone, decision.kept_fan_only) == ({}, frozenset())
    (part,), _ = apply([a], decision)
    (never,), _ = apply([a], decide([a], SHARED, {"a": ""}, {}, {}))
    assert part == never


@pytest.mark.parametrize("change", EXITS)
def test_each_exit_but_a_flip_or_a_lockout_ends_the_kept_fan_only(change: str) -> None:
    """A flip or a lockout leaves a fan_only head nothing to undo; anything else that parks a
    head parks this one."""
    rooms, shared, _ = _exit(change)
    if change != "dry":
        rooms[0] = replace(rooms[0], head=MODE_FAN_ONLY)
    decision = decide(
        rooms, shared, {r.slug: "" for r in rooms if r.enabled}, {}, {}, kept_fan_only={"a"},
    )
    assert decision.left_alone == {}
    kept = change in ("flip", "lockout")
    assert decision.kept_fan_only == ({"a"} if kept else frozenset())
    if kept:
        parts, _ = apply(rooms, decision, shared=shared)
        assert queued(parts[0]).mode == MODE_FAN_ONLY


# -- 15: the coast follow-up -----------------------------------------------------------------

@pytest.mark.parametrize("change", EXITS)
def test_taking_a_room_out_of_left_alone_arms_the_coast_follow_up(change: str) -> None:
    rooms, shared, _ = _exit(change)
    decision = decide(rooms, shared, {r.slug: "" for r in rooms if r.enabled}, {}, {"a": MODE_HEAT})
    assert decision.left_alone == {}
    assert decision.coasted is True


def test_staying_left_alone_is_no_coast() -> None:
    assert left_alone_in(MODE_HEAT, room(), plain("b")).coasted is False


# -- 16: a start -----------------------------------------------------------------------------

@pytest.mark.parametrize("mode", [MODE_HEAT, MODE_COOL])
def test_a_resumed_start_leaves_a_head_found_in_the_shared_mode(mode: str) -> None:
    shared = replace(SHARED, mode=mode)
    temp = 69.8 if mode == MODE_HEAT else 70.2  # inside drift, short of the target
    a = room(temp=temp, head=mode, action="idle")
    decision = decide([a], shared, {}, {"a": None})
    assert decision.startup == {}
    assert decision.latch == {"a": ""}
    assert decision.rooms[0].engage == ENGAGE_SATISFIED
    assert decision.left_alone == {"a": mode}
    (part,), _ = apply([a], decision, shared=shared)
    assert queued(part).mode == mode


@pytest.mark.parametrize("mode", [MODE_HEAT, MODE_COOL])
def test_a_resumed_start_joins_a_head_that_shows_its_run(mode: str) -> None:
    """A head whose own action says it runs is seeded as a run, which MXZ joins to the target."""
    shared = replace(SHARED, mode=mode)
    temp = 69.8 if mode == MODE_HEAT else 70.2
    action = "heating" if mode == MODE_HEAT else "cooling"
    decision = decide([room(temp=temp, head=mode, action=action)], shared, {}, {"a": None})
    assert decision.latch == {"a": mode}
    assert decision.rooms[0].engage == mode
    assert decision.left_alone == {}


def test_a_room_without_the_option_is_seeded_from_the_mode_as_before() -> None:
    decision = decide([room(temp=69.8, leave_alone=False, action="idle")], SHARED, {}, {"a": None})
    assert decision.latch == {"a": MODE_HEAT}
    assert decision.left_alone == {}


def test_a_resumed_start_does_not_leave_a_head_in_the_other_mode() -> None:
    decision = decide([room(head=MODE_COOL, action="idle")], SHARED, {}, {"a": None})
    assert decision.left_alone == {}


def test_a_first_live_enable_does_not() -> None:
    first = replace(SHARED, resume=False)
    a = room(temp=69.8, action="idle")
    decision = decide([a], first, {}, {"a": None})
    assert decision.startup == {}
    assert decision.left_alone == {}
    (part,), _ = apply([a], decision, shared=first)
    assert queued(part).mode == MODE_OFF


def test_a_retargeted_room_reads_its_run_from_the_head_action() -> None:
    """A target write forgets the latch; a leave-alone room's head idling at its setpoint is no
    run, so a room inside its drift starts none (section 2.2)."""
    decision = decide([room(temp=69.5, action="idle")], SHARED, {}, {}, {"a": MODE_HEAT})
    assert decision.latch == {"a": ""}
    assert decision.rooms[0].engage == ENGAGE_SATISFIED
    assert decision.left_alone == {"a": MODE_HEAT}


# A target write forgets the latch of a room in its own run (planner.target_written), and the next
# compute re-seeds it from the head, as a start's seed does (review 2, finding 3).
RETARGET = {MODE_HEAT: (69.5, 70.2), MODE_COOL: (70.5, 69.8)}  # (reading, new target): inside drift


def _retargeted(mode: str, **changes: Any) -> RoomInput:
    temp, target = RETARGET[mode]
    return room(**{
        "temp": temp, "target": target, "heat_target": target, "cool_target": target, "head": mode,
        **changes,
    })


@pytest.mark.parametrize("mode", [MODE_HEAT, MODE_COOL])
@pytest.mark.parametrize("action", ["idle", None])
def test_a_target_write_during_a_run_leaves_alone_a_head_found_idling_in_the_mode(
    mode: str, action: str | None,
) -> None:
    """The head is on in the shared mode and its own action shows no run (or has not been
    reported), and the room is inside its drift of the new target: it is left alone there, so the
    head stays in the mode at the new setpoint, as a room without the option is run to it. It is
    never parked."""
    shared = replace(SHARED, mode=mode)
    a = _retargeted(mode, action=action)
    decision = decide([a], shared, {}, {}, {})
    assert decision.latch == {"a": ""}
    assert decision.rooms[0].engage == ENGAGE_SATISFIED
    assert decision.left_alone == {"a": mode}
    (part,), _ = apply([a], decision, shared=shared)
    command = queued(part)
    running = run_command(a, mode)
    assert (command.mode, command.low, command.high) == (mode, running.low, running.high)
    # The control, as on main: without the option the head's mode is the run, run to the target.
    plain_room = decide([replace(a, leave_alone=False)], shared, {}, {}, {})
    assert (plain_room.latch, plain_room.rooms[0].engage, plain_room.left_alone) == ({"a": mode}, mode, {})


@pytest.mark.parametrize("mode", [MODE_HEAT, MODE_COOL])
@pytest.mark.parametrize("change", ["running", "head_off", "other_mode"])
def test_a_target_write_leaves_alone_only_a_head_on_in_the_mode_with_no_run(mode: str, change: str) -> None:
    a = {
        "running": _retargeted(mode, action="heating" if mode == MODE_HEAT else "cooling"),
        "head_off": _retargeted(mode, head=MODE_OFF, action="off"),
        "other_mode": _retargeted(mode, head=OTHER[mode], action="idle"),
    }[change]
    decision = decide([a], replace(SHARED, mode=mode), {}, {}, {})
    assert decision.left_alone == {}
    if change == "running":
        # A head that shows its run is seeded as one, which MXZ joins to the new target.
        assert (decision.latch, decision.rooms[0].engage) == ({"a": mode}, mode)


@pytest.mark.parametrize("mode", [MODE_HEAT, MODE_COOL])
def test_a_votes_only_flip_on_a_target_write_over_a_head_found_idling_starts_the_hold(mode: str) -> None:
    """The re-seeded head is on in the old mode with no run, as a start's is: a flip only votes
    asked for parks it in the same compute, so the hold starts and the coast follow-up re-sends
    the park."""
    shared = replace(SHARED, mode=mode)
    rooms = [_retargeted(mode, action="idle"), plain("b", enabled=False, vote=OTHER[mode])]
    decision = decide(rooms, shared, {}, {}, {})
    assert (decision.state, decision.by_votes) == (OTHER[mode], True)
    assert (decision.left_alone, decision.left_alone_reversed, decision.coasted) == ({}, True, True)
    _, write_back = apply(rooms, decision, shared=shared)
    assert write_back is not None
    assert (write_back.changed, write_back.stamp) == (True, True)


# -- the row --------------------------------------------------------------------------------

def test_the_row_shows_the_state_only_for_a_room_with_the_option() -> None:
    rooms = [room(), plain("b")]
    decision = left_alone_in(MODE_HEAT, *rooms)
    plan = plan_of(rooms, decision)
    a, b = (row.to_attributes(NOTHING_REPORTED) for row in plan.rooms)
    assert (a["leave_alone"], a["left_alone"], a["kept_fan_only"]) == (True, MODE_HEAT, False)
    assert "leave_alone" not in b and "left_alone" not in b and "kept_fan_only" not in b
    assert "left_alone_reversed" not in plan.to_attributes([a, b])


def test_the_row_shows_a_kept_fan_only() -> None:
    a = room(head=MODE_FAN_ONLY)
    row = plan_of([a], left_alone_in(MODE_HEAT, a)).rooms[0].to_attributes(NOTHING_REPORTED)
    assert (row["leave_alone"], row["left_alone"], row["kept_fan_only"]) == (True, None, True)


# -- PR 5: a parked head a person turns on at the head in the shared mode stays on -------------
# Owner decision Q2 (Nov 30): in a room with the option, a head MXZ parked that a person turns on
# at the wall (or the head) in the shared mode while the room is satisfied is left on, and the
# room is left alone in that mode. Any other turn-on is read as before.

def _parked_room(mode: str, *rooms: RoomInput, **changes: Any) -> Decision:
    """A compute in ``mode`` over room a, satisfied, its head parked off, with no run and no
    left-alone memory (the next run has not ended since MXZ parked it)."""
    a = room(head=MODE_OFF, **changes)
    sources = [a, *rooms]
    return decide(sources, replace(SHARED, mode=mode), {r.slug: "" for r in sources}, {})


@pytest.mark.parametrize("mode", [MODE_HEAT, MODE_COOL])
def test_a_parked_satisfied_room_takes_a_turn_on_in_the_decided_mode(mode: str) -> None:
    decision = _parked_room(mode)
    assert decision.left_alone == {}
    assert decision.alone_if_turned_on == {"a"}
    # The plan still parks its head this compute: rule 5, MXZ never turns it on.
    (part,), _ = apply([room(head=MODE_OFF)], decision, shared=replace(SHARED, mode=mode))
    assert queued(part).mode == MODE_OFF


def test_the_turn_on_is_for_the_mode_the_compute_decides() -> None:
    """A flip in the same compute: the room takes a turn-on in the new mode, not the old one."""
    decision = _parked_room(MODE_HEAT, plain("b", temp=72.5))
    assert decision.state == MODE_COOL
    assert decision.alone_if_turned_on == {"a"}


def _not_on(change: str) -> tuple[list[RoomInput], Shared, dict[str, str]]:
    """Room a with its head parked off and one reason a turn-on there is read as before."""
    a = room(head=MODE_OFF)
    shared = SHARED
    left: dict[str, str] = {}
    if change == "left_alone":
        a, left = room(), {"a": MODE_HEAT}  # on already: nothing to turn on
    elif change == "calling":
        a = replace(a, temp=67.5)
    elif change == "far_side":
        a = replace(a, temp=71.5)  # past its cool drift: it engages the other way
    elif change == "option":
        a = replace(a, leave_alone=False)  # no option, a head that may not, or one stopped
    elif change == "sensor":
        a = replace(a, sensor_ok=False)
    elif change == "paused":
        a = replace(a, paused=True)
    elif change == "dry":
        # A cool lockout drops Dry's cool vote, so the house stays in heat.
        a = replace(a, dry=True)
        shared = replace(SHARED, limits=replace(LIMITS, cool_lockout=True))
    elif change == "disabled":
        a = replace(a, enabled=False)
    elif change == "floor":
        a = replace(a, enabled=False, holds=False, floor=MODE_HEAT, temp=50.0)
    elif change == "eco":
        shared = replace(SHARED, limits=replace(LIMITS, eco=True))
    elif change == "lockout":
        shared = replace(SHARED, limits=replace(LIMITS, heat_lockout=True))
    elif change == "coordinator":
        shared = replace(SHARED, drives=False)  # Coordinator off, or a fixed standby park
    return [a], shared, left


NOT_ON = [
    "left_alone", "calling", "far_side", "option", "sensor", "paused", "dry", "disabled", "floor",
    "eco", "lockout", "coordinator",
]


@pytest.mark.parametrize("change", NOT_ON)
def test_no_other_room_takes_a_turn_on(change: str) -> None:
    rooms, shared, left = _not_on(change)
    decision = decide(rooms, shared, {"a": ""}, {}, left)
    assert decision.state == MODE_HEAT
    assert decision.alone_if_turned_on == frozenset()


def test_a_kept_fan_only_takes_a_turn_on() -> None:
    """A person's fan_only the plan keeps is no run either: a turn-on in the mode leaves it on."""
    a = room(head=MODE_FAN_ONLY)
    decision = left_alone_in(MODE_HEAT, a)
    assert decision.kept_fan_only == {"a"}
    assert decision.alone_if_turned_on == {"a"}


def _turned_on(mode: str = MODE_HEAT, **changes: Any) -> HeadChange:
    """A person turned room a's parked head on in ``mode`` at its 70 °F setpoint; the plan's
    mode is heat and a turn-on there leaves the room alone (``alone_in``)."""
    base = HeadChange(
        moved={"mode"}, accept=True, retired=False, coordinator=True, inhibited=False, eco=False,
        starting=False, hands_off=False, floor=False, paused=False, stale=False, mode=mode,
        mode_own=False, enabled=True, planned=lambda: MODE_OFF, field="temperature",
        setpoint=70.0, setpoint_own=False, setpoint_stale=False, driven=False, target=70.0,
        current=70.0, step=0.5,
    )
    return replace(base, **{"alone_in": MODE_HEAT, **changes})


def test_a_turn_on_in_the_shared_mode_leaves_the_room_alone() -> None:
    adoption = adopt_head_change(_turned_on())
    assert adoption == Adoption(left_alone=MODE_HEAT)
    # Nothing else: no enable, no target, so Ask 3's target source is not touched.
    assert adoption.as_dict() == {"left_alone": MODE_HEAT}
    # It is adopted, so the adopt hold keeps the apply off the head until it ends.
    assert adopted(adoption)


def test_a_turn_on_with_a_new_setpoint_also_adopts_the_target() -> None:
    change = _turned_on(moved={"mode", "setpoint"}, setpoint=72.5, target=72.5)
    assert adopt_head_change(change) == Adoption(target=72.5, left_alone=MODE_HEAT)


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"mode": MODE_COOL, "alone_in": MODE_HEAT}, Adoption()),  # the other mode: put back
        ({"alone_in": None}, Adoption()),  # a room the plan would not leave alone: put back
        ({"enabled": False}, Adoption(enable=True)),  # a disabled room's head: enabled, as before
        ({"moved": {"setpoint"}, "setpoint": 72.5, "target": 72.5}, Adoption(target=72.5)),
        ({"mode_own": True}, None),  # MXZ's own write of the mode is no press
    ],
)
def test_any_other_change_is_read_as_before(changes: dict[str, Any], expected: Adoption | None) -> None:
    assert adopt_head_change(_turned_on(**changes)) == expected
    # The same change in a room the plan would not leave alone reads the same: as on main.
    assert adopt_head_change(_turned_on(**{**changes, "alone_in": None})) == expected


def test_a_turn_on_into_the_mode_mxz_last_wrote_with_none_of_its_writes_to_come_is_a_persons() -> None:
    """MXZ's mode memory keeps the last mode it wrote until the head shows a later write of
    MXZ's. A person's change MXZ neither adopts nor answers (a kept fan_only, an off while
    Coordinator enable is off) leaves the memory on that mode (``mode_own``). With no write of
    MXZ's still to reach the head (``mode_owed``), a turn-on back into it is a person's (review of
    PR 5, finding 1)."""
    assert adopt_head_change(_turned_on(mode_own=True, mode_owed=False)) == Adoption(left_alone=MODE_HEAT)
    with_target = _turned_on(
        moved={"mode", "setpoint"}, setpoint=72.5, target=72.5, mode_own=True, mode_owed=False,
    )
    assert adopt_head_change(with_target) == Adoption(target=72.5, left_alone=MODE_HEAT)
    # While a write of MXZ's is still on its way, the report may be that write: no press.
    assert adopt_head_change(_turned_on(mode_own=True, mode_owed=True)) is None
    # Only a turn-on that leaves the room alone reads it so; every other change reads as on main.
    for changes in ({"alone_in": None}, {"alone_in": MODE_COOL}, {"enabled": False}):
        assert adopt_head_change(_turned_on(mode_own=True, mode_owed=False, **changes)) is None


def test_a_head_change_knows_whether_a_mode_write_of_mxz_is_still_on_its_way() -> None:
    from custom_components.mxz_coordinator.grid import Grid
    from custom_components.mxz_coordinator.head_writes import (
        HeadSnapshot,
        HeadWriteState,
        issue_or_extend_pending,
    )
    from custom_components.mxz_coordinator.planner import AdoptGates, head_change

    grid = Grid(
        system_unit="°F", target_step=0.5, clamp_min=59.0, clamp_max=88.0,
        native=(16.0, 30.0, "°C"), native_step=0.5, native_unit="°C",
    )
    gates = AdoptGates(
        accept=True, retired=False, coordinator=True, inhibited=False, eco=False,
        starting=False, hands_off=False, floor=False, paused=False,
    )

    def change(memory: HeadWriteState | None) -> HeadChange:
        return head_change(
            {"mode"}, state=MODE_HEAT, attributes={"temperature": 70.0}, cloud=False, gates=gates,
            enabled=True, heat_target=70.0, cool_target=74.0, driven=False, step=0.5,
            write_state=memory, grid=grid,
            mode_stale=lambda mode: False, setpoint_stale=lambda shown: False,
            planned=lambda: MODE_OFF, alone_in=MODE_HEAT,
        )

    # MXZ wrote heat, the head showed it, and nothing of MXZ's is still to come.
    shown = HeadWriteState(confirmed=HeadSnapshot(hvac_mode=MODE_HEAT))
    assert (change(shown).mode_own, change(shown).mode_owed) == (True, False)
    # MXZ wrote heat and the head has not shown it yet.
    waited = HeadWriteState()
    issue_or_extend_pending(
        waited, {"hvac_mode": MODE_HEAT}, shown={"hvac_mode": MODE_OFF}, grid=grid, kind="delivery", now=0, now_wall=0,
    )
    assert (change(waited).mode_own, change(waited).mode_owed) == (True, True)
    # MXZ wrote off after heat: that off is still on its way, so any mode report may be behind it.
    parking = HeadWriteState()
    issue_or_extend_pending(
        parking, {"hvac_mode": MODE_OFF}, shown={"hvac_mode": MODE_HEAT}, grid=grid, kind="delivery", now=0, now_wall=0,
    )
    assert (change(parking).mode_own, change(parking).mode_owed) == (True, True)
    # No memory: nothing of MXZ's.
    assert (change(None).mode_own, change(None).mode_owed) == (False, False)


@pytest.mark.parametrize(
    "gate",
    [
        {"accept": False}, {"retired": True}, {"coordinator": False}, {"inhibited": True},
        {"eco": True}, {"starting": True}, {"hands_off": True}, {"floor": True},
        {"paused": True}, {"stale": True},
    ],
)
def test_each_gate_still_adopts_nothing(gate: dict[str, Any]) -> None:
    assert adopt_head_change(_turned_on(**gate)) is None


def test_the_hold_end_leaves_the_room_alone_before_it_writes_the_target() -> None:
    """The left-alone memory is set first, so any compute the target write starts already
    keeps the head on; the target is written only when it changed (Ask 3)."""
    end = adopt_end(
        {"mode", "setpoint"}, Adoption(target=72.5, left_alone=MODE_HEAT),
        mode=MODE_HEAT, field="temperature", dual=False,
    )
    assert end.steps == (
        Pressed(("hvac_mode", "temperature")), planner.LeftAlone(MODE_HEAT),
        SetTarget("target", 72.5), OffHealRecheck(),
    )
    alone = adopt_end({"mode"}, Adoption(left_alone=MODE_COOL), mode=MODE_COOL, field="temperature", dual=False)
    assert alone.steps == (Pressed(("hvac_mode",)), planner.LeftAlone(MODE_COOL), OffHealRecheck())
    # Any other adoption writes no left-alone step.
    plain_end = adopt_end({"mode"}, Adoption(enable=True), mode=MODE_HEAT, field="temperature", dual=False)
    assert not [step for step in plain_end.steps if isinstance(step, planner.LeftAlone)]


@pytest.mark.parametrize("mode", [MODE_HEAT, MODE_COOL])
def test_after_the_turn_on_the_room_is_left_alone_and_its_head_sent_its_run_setpoints(mode: str) -> None:
    """End to end in the planner: parked, turned on in the mode, the hold's end puts the room in
    the left-alone memory, and the next compute keeps the head in the mode at the setpoints a
    run would get, with no park."""
    shared = replace(SHARED, mode=mode)
    parked = _parked_room(mode)
    assert "a" in parked.alone_if_turned_on
    adoption = adopt_head_change(_turned_on(mode, alone_in=parked.state))
    assert adoption is not None and adoption.left_alone == mode
    on = room(head=mode)
    decision = decide([on], shared, parked.latch, {}, {**parked.left_alone, "a": adoption.left_alone})
    assert decision.left_alone == {"a": mode}
    assert decision.coasted is False
    (part,), _ = apply([on], decision, shared=shared)
    running = run_command(on, mode)
    command = queued(part)
    assert (command.mode, command.low, command.high) == (mode, running.low, running.high)
    assert not [step for step in part.steps if isinstance(step, (LastRun, Arm))]
    # The control: with no adoption, the same compute parks it again.
    again = decide([on], shared, parked.latch, {}, parked.left_alone)
    assert again.left_alone == {}
    (part,), _ = apply([on], again, shared=shared)
    assert queued(part).mode != mode


# -- a head back from an outage (review 14 of the never-off lane) ------------------------------
# The rule under test: a head that showed no mode and shows one again is read the same way
# whether or not a compute ran while it showed none. The oracle is the planner's own two
# computes, one during the outage and one after it; the flag (``RoomInput.back``) must give
# the same room in one.
_BACK_HEADS = [
    (MODE_HEAT, "idle"), (MODE_HEAT, "heating"), (MODE_OFF, "off"), (MODE_FAN_ONLY, "fan"),
    (MODE_COOL, "idle"), (MODE_DRY, "drying"),
]
_BACK_ROOMS: dict[str, dict[str, Any]] = {
    "at_target": {},
    "inside_the_band": {"temp": 69.5},
    "calling": {"temp": 66.0},
    "disabled": {"enabled": False},
    "no_reading": {"sensor_ok": False},
    "paused": {"paused": True},
    "dry": {"dry": True},
    "floor": {"floor": MODE_HEAT, "enabled": False},
    "no_option": {"leave_alone": False},
}
_ECO = replace(SHARED, limits=replace(LIMITS, eco=True))
_LOCKOUT = replace(SHARED, limits=replace(LIMITS, heat_lockout=True))
_NO_ACCEPT = replace(SHARED, accept_head_changes=False)


def _outcome(decision: Decision) -> tuple[Any, ...]:
    """What a compute decided for its rooms and what the next compute starts from."""
    return (
        decision.rooms, decision.state, decision.latch, decision.startup, decision.left_alone,
        decision.kept_fan_only, decision.parked_because, decision.alone_if_turned_on,
    )


def _seen_and_unseen(
    back: RoomInput, shared: Shared, latch: dict[str, str], left: dict[str, str], *,
    before: tuple[str, str], away: str | None,
) -> tuple[Decision, Decision]:
    """The compute after an outage a compute saw (the head showing ``away`` in it), and the one
    compute after the same outage that none saw. Both start from what a compute before the
    outage left, the head showing ``before`` (its mode and action) in it, so the only thing
    that differs between them is whether a compute ran while the head was away."""
    b = plain("b")
    mode, action = before
    settled = decide([replace(back, head=mode, action=action), b], shared, latch, {}, left)
    memory = (settled.latch, settled.startup, settled.left_alone, settled.kept_fan_only)
    during = decide([replace(back, head=away, action=None), b], shared, *memory)
    seen = decide([back, b], shared, during.latch, during.startup, during.left_alone, during.kept_fan_only)
    unseen = decide([replace(back, back=True), b], shared, *memory)
    return seen, unseen


@pytest.mark.parametrize("shared", [SHARED, _NO_ACCEPT, _ECO, _LOCKOUT], ids=["accept", "no_accept", "eco", "lockout"])
@pytest.mark.parametrize("situation", list(_BACK_ROOMS))
def test_a_head_back_from_an_outage_is_read_the_same_whether_or_not_a_compute_saw_it(
    situation: str, shared: Shared,
) -> None:
    """Every head the outage can begin and end on, with or without a run in the room's latch,
    the room parked or left alone before it, and each way a head shows no mode."""
    differ = []
    for before, (head, action), run, was, away in product(
        _BACK_HEADS[:3], _BACK_HEADS, ("", MODE_HEAT, MODE_COOL), (None, MODE_HEAT), ("unavailable", "unknown", None),
    ):
        back = room(head=head, action=action, **_BACK_ROOMS[situation])
        left = {} if was is None else {"a": was}
        seen, unseen = _seen_and_unseen(back, shared, {"a": run, "b": ""}, left, before=before, away=away)
        if _outcome(unseen) != _outcome(seen):
            differ.append((before, head, action, run, was, away))
    assert differ == []


@pytest.mark.parametrize("run", ["", MODE_HEAT], ids=["parked", "run_ended"])
@pytest.mark.parametrize("action", ["idle", "heating"])
def test_a_parked_head_back_in_the_shared_mode_is_left_on_and_one_that_never_left_is_parked(
    run: str, action: str,
) -> None:
    """The finding itself, in the planner: the room is on and at its target with its head parked,
    and the head comes back from an outage in the shared mode. Its first report decides, so it
    is left on. The control: the same head with no outage behind it (``back`` False) and no run
    of its own is parked, as a head MXZ parked that shows the mode again is."""
    on = room(head=MODE_HEAT, action=action)
    decision = decide([replace(on, back=True)], SHARED, {"a": run}, {})
    assert decision.left_alone == {"a": MODE_HEAT}
    assert "a" not in decision.parked_because
    (part,), _ = apply([on], decision)
    assert queued(part).mode == MODE_HEAT
    stays = decide([on], SHARED, {"a": ""}, {})
    assert stays.left_alone == {}
    assert stays.parked_because == {"a": "waiting_for_run"}
    (part,), _ = apply([on], stays)
    assert queued(part).mode == MODE_OFF


@pytest.mark.parametrize("head", [MODE_OFF, MODE_FAN_ONLY, MODE_COOL, MODE_DRY])
def test_a_parked_head_back_in_any_other_mode_stays_parked(head: str) -> None:
    decision = decide([room(head=head, back=True)], SHARED, {"a": ""}, {})
    assert decision.left_alone == {}
    assert decision.parked_because == {"a": "waiting_for_run"}


@pytest.mark.parametrize(
    ("changes", "shared", "why"),
    [
        ({"enabled": False}, SHARED, "disabled"),
        ({"sensor_ok": False}, SHARED, "no_reading"),
        ({"paused": True}, SHARED, "paused"),
        ({}, _ECO, "eco"),
        ({}, _LOCKOUT, "lockout"),
        ({}, _NO_ACCEPT, "waiting_for_run"),
    ],
)
def test_a_head_back_in_the_shared_mode_is_still_parked_where_the_room_may_not_be_left(
    changes: dict[str, Any], shared: Shared, why: str,
) -> None:
    """The negative side: coming back takes nothing back. A room a person turned off (decision
    D), one with no reading, a paused one, eco, a lockout, and a room that does not accept
    changes at the head and had no run, all park the returning head as before."""
    decision = decide([room(head=MODE_HEAT, action="idle", back=True, **changes)], shared, {"a": ""}, {})
    assert decision.left_alone == {}
    assert decision.parked_because == {"a": why}


@pytest.mark.parametrize("mode", [MODE_HEAT, MODE_COOL])
@pytest.mark.parametrize("previous", ["parked", "left", "seed", "run"])
def test_a_switch_to_the_mode_already_on_at_the_head_keeps_it_in_the_same_plan(
    mode: str, previous: str,
) -> None:
    shared = replace(SHARED, mode=OTHER[mode])
    a = room(head=mode, action="idle")
    if previous == "parked":
        a = replace(a, was_parked=True)
    rooms = [a, plain("b", 67.0 if mode == MODE_HEAT else 73.0)]
    latch = {} if previous == "seed" else {"a": OTHER[mode] if previous == "run" else ""}
    left = {"a": OTHER[mode]} if previous == "left" else {}
    decision = decide(rooms, shared, latch, {}, left)
    assert decision.state == mode
    assert decision.left_alone == {"a": mode}
    assert "a" not in decision.parked_because
    assert "a" not in decision.alone_if_turned_on
    assert "a" not in decision.left_alone_ended
    parts, _ = apply(rooms, decision, shared=shared)
    assert queued(parts[0]).mode == mode


@pytest.mark.parametrize("mode", [MODE_HEAT, MODE_COOL])
def test_a_switch_does_not_take_a_parked_head_whose_turn_on_was_declined(mode: str) -> None:
    """A parked head put in the new mode during eco/away, a standby hold or a door/window pause,
    or with the Coordinator switch off, is not adopted when that ends either (docs/FEATURES.md,
    "Not adopted"; ``RoomInput.declined``). A switch decided then does not take it as a head a
    person turned on: it parks, as it would with no switch (review 17, finding 2)."""
    shared = replace(SHARED, mode=OTHER[mode])
    rooms = [
        room(head=mode, action="idle", declined=True, was_parked=True),
        plain("b", 67.0 if mode == MODE_HEAT else 73.0),
    ]
    decision = decide(rooms, shared, {"a": ""}, {})
    assert decision.state == mode
    assert decision.left_alone == {}
    assert decision.parked_because == {"a": "waiting_for_run"}
    parts, _ = apply(rooms, decision, shared=shared)
    assert queued(parts[0]).mode in (MODE_OFF, MODE_FAN_ONLY)


@pytest.mark.parametrize("mode", [MODE_HEAT, MODE_COOL])
@pytest.mark.parametrize("previous", ["left", "seed", "run"])
def test_a_switch_still_takes_a_head_that_needs_no_turn_on_whatever_was_declined(mode: str, previous: str) -> None:
    """The negative: a head MXZ already left on, one whose own run ends in this plan and one a
    seed read from the head stay on through the switch without any turn-on to judge, so nothing
    declined changes them (reviews 15 and 16; the model's ``candAl``)."""
    shared = replace(SHARED, mode=OTHER[mode])
    rooms = [room(head=mode, action="idle", declined=True), plain("b", 67.0 if mode == MODE_HEAT else 73.0)]
    latch = {} if previous == "seed" else {"a": OTHER[mode] if previous == "run" else ""}
    left = {"a": OTHER[mode]} if previous == "left" else {}
    decision = decide(rooms, shared, latch, {}, left)
    assert decision.state == mode
    assert decision.left_alone == {"a": mode}
    assert "a" not in decision.parked_because


@pytest.mark.parametrize("mode", [MODE_HEAT, MODE_COOL])
def test_with_no_switch_a_head_left_on_stays_on_whatever_was_declined(mode: str) -> None:
    """The negative: declining a change is no reason to park a head the plan already leaves on
    in the mode it still shows (a press away and back inside an exit no compute saw)."""
    shared = replace(SHARED, mode=mode)
    rooms = [room(head=mode, action="idle", declined=True), plain("b")]
    decision = decide(rooms, shared, {"a": ""}, {}, {"a": mode})
    assert decision.left_alone == {"a": mode}
    assert decision.parked_because == {}


@pytest.mark.parametrize("change", ["disabled", "no_reading", "paused", "no_accept", "eco", "lockout", "off"])
def test_a_switch_cannot_undo_an_independent_reason_to_park(change: str) -> None:
    a = room(head=MODE_OFF if change == "off" else MODE_COOL, was_parked=True,
             enabled=change != "disabled", sensor_ok=change != "no_reading", paused=change == "paused")
    shared = replace(SHARED, accept_head_changes=change != "no_accept",
                     limits=replace(LIMITS, eco=change == "eco", cool_lockout=change == "lockout"))
    rooms = [a, plain("b", 90.0)]
    decision = decide(rooms, shared, {"a": ""}, {})
    assert decision.state == MODE_COOL
    assert decision.left_alone == {}
    parts, _ = apply(rooms, decision, shared=shared)
    assert queued(parts[0]).mode in (MODE_OFF, MODE_FAN_ONLY)


@pytest.mark.parametrize("mode", [MODE_HEAT, MODE_COOL])
def test_a_switch_to_the_heads_locked_out_mode_reports_the_lockout(mode: str) -> None:
    # Room b is beyond the lockout limit. The satisfied room is still subject to it.
    limits = replace(LIMITS, heat_lockout=mode == MODE_HEAT, cool_lockout=mode == MODE_COOL)
    shared = replace(SHARED, mode=OTHER[mode], limits=limits)
    rooms = [room(head=mode, was_parked=True), plain("b", 50.0 if mode == MODE_HEAT else 90.0)]
    decision = decide(rooms, shared, {"a": ""}, {})
    assert decision.state == mode
    assert decision.left_alone == {}
    assert decision.parked_because["a"] == "lockout"
    assert "a" not in decision.alone_if_turned_on


@pytest.mark.parametrize("mode", [MODE_HEAT, MODE_COOL])
@pytest.mark.parametrize("accept", [True, False])
def test_a_switch_during_an_outage_waits_for_the_head_last_seen_in_the_new_mode(
    mode: str, accept: bool,
) -> None:
    shared = replace(SHARED, mode=OTHER[mode], accept_head_changes=accept)
    b = plain("b", 67.0 if mode == MODE_HEAT else 73.0)
    away = room(head="unavailable", last_visible=mode)
    switch = decide([away, b], shared, {"a": ""}, {}, {"a": OTHER[mode]})
    assert switch.state == mode
    assert switch.parked_because == {"a": "waiting_for_run"}
    assert "a" not in switch.latch
    # The old report rules out an opposite-mode park. Only a fresh one can
    # establish that the head is still on.
    for reported in (MODE_OFF, mode):
        back = room(head=reported, action="idle", back=True)
        decision = decide([back, b], replace(shared, mode=mode), switch.latch, switch.startup, switch.left_alone)
        assert decision.left_alone == ({} if reported == MODE_OFF else {"a": mode})


# A person's pick on the shared-mode select changes the shared mode before a compute runs
# (review 16): ``Shared.mode`` is the picked mode already and ``Shared.planned`` the mode the last
# applied plan left, which the heads were planned in.
def _judged(decision: Decision) -> tuple[Any, ...]:
    """What a decision makes of room a's head."""
    return (
        decision.state, decision.left_alone.get("a"), decision.parked_because.get("a"),
        "a" in decision.kept_fan_only, "a" in decision.alone_if_turned_on, "a" in decision.left_alone_ended,
        decision.coasted, decision.latch.get("a"),
    )


def _before_the_switch(mode: str, previous: str, head: str | None, shared: Shared) -> tuple[Any, ...]:
    """Room a as the last plan in the other mode than ``mode`` left it (``previous``), its head
    now showing ``head``; with room b calling for ``mode``, the latch and the left-alone memory."""
    a = room(head=head, action="idle", was_parked=previous == "parked", last_visible=None if head == "unavailable" else head)
    rooms = [a, plain("b", 67.0 if mode == MODE_HEAT else 73.0)]
    latch = {} if previous == "seed" else {"a": OTHER[mode] if previous == "run" else ""}
    left = {"a": OTHER[mode]} if previous == "left" else {}
    return rooms, replace(shared, mode=OTHER[mode]), latch, left


@pytest.mark.parametrize("mode", [MODE_HEAT, MODE_COOL])
@pytest.mark.parametrize("previous", ["parked", "left", "seed", "run"])
@pytest.mark.parametrize("shows", ["new", "old", MODE_OFF, MODE_FAN_ONLY, "unavailable"])
@pytest.mark.parametrize("shared", [SHARED, _NO_ACCEPT], ids=["accept", "no_accept"])
def test_a_pick_on_the_select_judges_each_head_as_a_switch_decided_in_the_compute_does(
    mode: str, previous: str, shows: str, shared: Shared,
) -> None:
    """The same room, head and history, with the house going from the other mode to ``mode``:
    once by this decision's arbitration (room b calls for it), once by a pick the select made
    before the compute. Room a's head is judged the same either way."""
    head = {"new": mode, "old": OTHER[mode]}.get(shows, shows)
    rooms, before, latch, left = _before_the_switch(mode, previous, head, shared)
    decided = decide(rooms, before, latch, {}, left)
    picked = decide(rooms, replace(before, mode=mode, planned=OTHER[mode], elapsed=0.0), latch, {}, left)
    assert decided.state == picked.state == mode
    assert _judged(picked) == _judged(decided)
    # The select stamped the hold at the pick; this decision flips nothing.
    assert not picked.left_alone_reversed


@pytest.mark.parametrize("mode", [MODE_HEAT, MODE_COOL])
@pytest.mark.parametrize("previous", ["parked", "left", "seed", "run"])
def test_a_pick_of_the_mode_already_on_at_the_head_keeps_it_in_the_same_plan(mode: str, previous: str) -> None:
    """No room calls: only the pick asks for ``mode``."""
    rooms, before, latch, left = _before_the_switch(mode, previous, mode, SHARED)
    rooms = [rooms[0], plain("b")]
    shared = replace(before, mode=mode, planned=OTHER[mode], elapsed=0.0)
    decision = decide(rooms, shared, latch, {}, left)
    assert decision.state == mode
    assert decision.left_alone == {"a": mode}
    assert "a" not in decision.parked_because
    assert "a" not in decision.left_alone_ended
    parts, _ = apply(rooms, decision, shared=shared)
    assert queued(parts[0]).mode == mode


@pytest.mark.parametrize("mode", [MODE_HEAT, MODE_COOL])
def test_a_pick_away_from_the_mode_a_head_is_left_on_in_parks_it_for_the_other_mode(mode: str) -> None:
    rooms = [room(head=OTHER[mode], action="idle"), plain("b")]
    shared = replace(SHARED, mode=mode, planned=OTHER[mode], elapsed=0.0)
    decision = decide(rooms, shared, {"a": ""}, {}, {"a": OTHER[mode]})
    assert decision.state == mode
    assert decision.left_alone == {}
    assert decision.parked_because == {"a": "other_mode"}
    assert decision.left_alone_ended == {"a"}
    assert decision.coasted
    parts, _ = apply(rooms, decision, shared=shared)
    assert queued(parts[0]).mode in (MODE_OFF, MODE_FAN_ONLY)


@pytest.mark.parametrize("mode", [MODE_HEAT, MODE_COOL])
@pytest.mark.parametrize("planned", [None, "same"])
def test_with_no_pick_a_parked_head_on_in_the_shared_mode_still_waits_to_be_adopted(
    mode: str, planned: str | None,
) -> None:
    """The mode the heads were planned in is the shared mode (or none is on record, after a
    start): no switch, so a parked head a person turned on is the adoption's to judge
    (``adopt_head_change``), which can tell a person's press from a park still on its way."""
    shared = replace(SHARED, mode=mode, planned=None if planned is None else mode)
    rooms = [room(head=mode, action="idle", was_parked=True), plain("b")]
    decision = decide(rooms, shared, {"a": ""}, {})
    assert decision.left_alone == {}
    assert decision.parked_because == {"a": "waiting_for_run"}
    assert "a" in decision.alone_if_turned_on


@pytest.mark.parametrize("mode", [MODE_HEAT, MODE_COOL])
@pytest.mark.parametrize("accept", [True, False])
def test_a_pick_during_an_outage_waits_for_the_head_last_seen_in_the_picked_mode(mode: str, accept: bool) -> None:
    shared = replace(SHARED, mode=mode, planned=OTHER[mode], elapsed=0.0, accept_head_changes=accept)
    away = room(head="unavailable", last_visible=mode)
    pick = decide([away, plain("b")], shared, {"a": ""}, {}, {"a": OTHER[mode]})
    assert pick.state == mode
    assert pick.parked_because == {"a": "waiting_for_run"}
    assert "a" not in pick.latch
    for reported in (MODE_OFF, mode):
        back = room(head=reported, action="idle", back=True)
        decision = decide(
            [back, plain("b")], replace(shared, planned=mode), pick.latch, pick.startup, pick.left_alone,
        )
        assert decision.left_alone == ({} if reported == MODE_OFF else {"a": mode})


def test_a_head_left_on_and_adopted_in_the_picked_mode_before_the_compute_stays_on_through_an_outage() -> None:
    """A turn-on in the picked mode can be adopted before the pick's compute runs. The room's own
    memory then says the picked mode, so an outage is no reason to read the head afresh."""
    shared = replace(SHARED, mode=MODE_HEAT, planned=MODE_COOL, elapsed=0.0)
    away = room(head="unavailable", last_visible=MODE_HEAT)
    decision = decide([away, plain("b")], shared, {"a": ""}, {}, {"a": MODE_HEAT})
    assert decision.left_alone == {"a": MODE_HEAT}
    assert decision.parked_because == {}
