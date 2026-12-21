"""planner.conditioning and planner.fan_act, called directly: no Home Assistant.

MXZ is running a head (it is "conditioning") when it sends heat or cool for the room's own run
(the room's engage is that mode) or for a floor run (a floor delivery carries no engage). A head
sent heat or cool for any other reason is not run by MXZ: its fan goes back to auto, as a head
idling in fan_only has it, and it is no last run for the coil-dry clock.

Today the plan never sends heat or cool to a room that is not running, so every check of "the
head is in heat or cool" means "MXZ is running it". The first tests are the oracle for that:
over every command ``head_command`` can build, the new checks give exactly what the old test
``act in (cool, heat)`` gave. The rest state what the checks say for a satisfied room in heat or
cool, which a later change makes reachable. Every value is invented.
"""

from __future__ import annotations

import inspect
from dataclasses import replace
from datetime import timedelta
from itertools import product
from types import SimpleNamespace
from typing import Any

import pytest

from custom_components.mxz_coordinator.const import (
    ENGAGE_SATISFIED,
    FAN_AUTO,
    IDLE_ACTION_FAN_ONLY,
    MODE_COOL,
    MODE_FAN_ONLY,
    MODE_HEAT,
    MODE_OFF,
)
from custom_components.mxz_coordinator.delivery import DeliveryQueue
from custom_components.mxz_coordinator.fan_ladder import FanLadder
from custom_components.mxz_coordinator.fan_latch import (
    FanLatch,
    FanLimits,
    fan_step,
)
from custom_components.mxz_coordinator.floor import FloorGuard
from custom_components.mxz_coordinator.head_writes import FanEchoState
from custom_components.mxz_coordinator.logic import head_action
from custom_components.mxz_coordinator.plan import Plan, RoomPlan
from custom_components.mxz_coordinator.planner import (
    ApplyHead,
    ApplyShared,
    CoilDryMemory,
    HeadApply,
    Queue,
    SetpointSettings,
    apply_plan,
    conditioning,
    fan_act,
    head_command,
)

ENGAGES = (MODE_COOL, MODE_HEAT, ENGAGE_SATISFIED, MODE_OFF)
MODES = (MODE_COOL, MODE_HEAT)
IDLES = (MODE_FAN_ONLY, MODE_OFF)
SETTINGS = SetpointSettings(
    clamp_min=50.0, clamp_max=88.0, band=2.0, step=1.0, eco_cool_max=78.0, eco_heat_min=50.0
)
# A tripped floor's want and its clear line, or none.
FLOORS = (None, (MODE_HEAT, 52.0), (MODE_COOL, 84.0))
LOW = 1
# Boost steps up a rung at 1, 2, 3 and 4 °F off target and down below 0.5, 1.5, 2.5 and 3.5.
LIMITS = FanLimits(
    boost=True,
    ladder=FanLadder(
        "auto", ("quiet", "low", "medium", "middle", "high"), (1.0, 2.0, 3.0, 4.0), (0.5, 1.5, 2.5, 3.5),
    ),
    eco_idle=False, idle_action=IDLE_ACTION_FAN_ONLY, resumed=True, age=timedelta(days=30),
)


def _old_test(act: str) -> bool:
    """The check every routed site made before: a head sent heat or cool is being run."""
    return act in (MODE_COOL, MODE_HEAT)


@pytest.mark.parametrize(("engage", "mode", "eco", "idle"), product(ENGAGES, MODES, (False, True), IDLES))
def test_conditioning_equals_the_old_act_test_for_every_command_the_plan_can_send(
    engage: str, mode: str, eco: bool, idle: str,
) -> None:
    act = head_action(engage=engage, mode=mode, eco=eco, idle=idle)
    assert conditioning(act, engage) is _old_test(act)
    assert fan_act(act, engage) == act


@pytest.mark.parametrize(
    ("engage", "mode", "eco", "idle", "enabled", "floor", "inhibited"),
    product(ENGAGES, MODES, (False, True), IDLES, (True, False), FLOORS, (False, True)),
)
def test_every_head_command_reads_as_it_did(
    engage: str, mode: str, eco: bool, idle: str, enabled: bool,
    floor: tuple[str, float] | None, inhibited: bool,
) -> None:
    """The act and engage a driver is handed (``HeadCommand.mode`` and ``.fan``), floor runs
    included, read the same through the new checks as through the old test."""
    command = head_command(
        engage=engage, floor_run=floor, temp=70.0, enabled=enabled, mode=mode, idle=idle,
        eco=eco, target=70.0, heat_target=70.0, cool_target=70.0, taken=None,
        settings=SETTINGS, drift=(1.0, 1.0), inhibited=inhibited,
    )
    assert conditioning(command.mode, command.fan) is _old_test(command.mode)
    assert fan_act(command.mode, command.fan) == command.mode


# The deliveries with no engage that ``head_command`` does not build: a fixed standby park and
# a door/window pause's off, both from ``apply_plan``, and a floor run's hand-back, from
# ``FloorGuard.queue_handback``.


def _room(engage: str) -> RoomPlan:
    return RoomPlan(
        slug="a", name="A", demand="neutral", engage=engage, temp=74.0, target=70.0,
        target_range=None, enabled=True, drift=1.0, drift_heat=1.0, drift_cool=1.0,
        start_points={}, sensor_health="ok", sensor_age=None, hands_off=None,
        hands_off_vote=None, vote_status="none", lost_since=None, vote_basis={},
        safety_priority=False, comfort_priority_entity=None, comfort_priority=0.0,
        comfort_priority_status="off", floor_low=None, floor_high=None, floor_want=None,
        dry={}, opening={},
    )


def _queued(engage: str, mode: str, head: str, *, paused: bool, standby: str | None) -> list[Any]:
    """The commands one apply queues for one room's head."""
    plan = Plan(
        rooms=[_room(engage)], state=mode, standoff=False, mode_by_hands_off=False,
        mode_by_safety=False, mode_by_comfort_priority=False, mode_by_floor=False,
        sensors_ok=True, seconds_since_mode_change=None, mode_change_allowed=True,
        inhibited=standby is not None, idle_action=IDLES[1],
    )
    apply_head = ApplyHead(
        climate_id="climate.a", vane_kick=False, settling=lambda: False, paused=paused, head=head,
        hands_off=None, released=False, busy=False, startup=False, enabled=True, target=70.0,
        heat_target=70.0, cool_target=70.0, floor_clear=None, taken_over=None,
        coil_dry=lambda: CoilDryMemory(last_run=None, waiting=False),
    )
    shared = ApplyShared(
        retired=False, coordinator=True, standby=standby, inhibited=standby is not None,
        eco=False, idle_action=IDLES[1], coil_dry_seconds=600.0, clock=5000.0, settings=SETTINGS,
        mode=mode, by_votes=False, resting=None,
    )
    return [
        step.command
        for part in apply_plan(plan, [apply_head], shared) if isinstance(part, HeadApply)
        for step in part.steps if isinstance(step, Queue)
    ]


@pytest.mark.parametrize(
    ("engage", "mode", "head", "standby"),
    product(ENGAGES, MODES, (MODE_COOL, MODE_HEAT, MODE_OFF), (None, MODE_OFF, MODE_FAN_ONLY)),
)
def test_a_pause_off_and_a_standby_park_read_as_they_did(
    engage: str, mode: str, head: str, standby: str | None,
) -> None:
    """A paused room's head (no standby) or every head under a fixed standby park: one command,
    with no engage, and the new checks read it as the old test did."""
    (command,) = _queued(engage, mode, head, paused=standby is None, standby=standby)
    assert command.fan is None
    assert command.mode == (MODE_OFF if standby is None else standby)
    assert conditioning(command.mode, command.fan) is _old_test(command.mode) is False
    assert fan_act(command.mode, command.fan) == command.mode


class _Deliveries:
    """Logs each queue call, read against ``DeliveryQueue.queue``'s own signature."""

    def __init__(self) -> None:
        self.queued: list[inspect.BoundArguments] = []

    def queue(self, *args: Any, **kwargs: Any) -> None:
        bound = inspect.signature(DeliveryQueue.queue).bind(None, *args, **kwargs)
        bound.apply_defaults()
        self.queued.append(bound)

    def current(self, climate_id: str) -> None:
        return None


@pytest.mark.parametrize("theirs", [MODE_HEAT, MODE_COOL])
def test_a_floor_run_hand_back_reads_as_a_run_as_it_did(theirs: str) -> None:
    """A person's own heat or cool, given back when a floor run ends, carries no engage. It reads
    as a run, which is what the old test read; nothing tells it apart from a floor run."""
    deliveries = _Deliveries()
    head = SimpleNamespace(state=MODE_OFF, attributes={"temperature": 70.0})
    host = SimpleNamespace(
        hass=SimpleNamespace(states=SimpleNamespace(get=lambda climate_id: head)),
        deliveries=deliveries,
    )
    floor = FloorGuard(host, "invented_entry", [], 2.0)  # type: ignore[arg-type]
    zone = SimpleNamespace(climate_id="climate.a", slug="a")
    floor.queue_handback(zone, ((theirs, 68.0, 68.0), 1, None))  # type: ignore[arg-type]
    (call,) = deliveries.queued
    act, engage = call.arguments["act"], call.arguments["engage"]
    assert (act, engage) == (theirs, None)
    assert conditioning(act, engage) is _old_test(act) is True
    assert fan_act(act, engage) == act


@pytest.mark.parametrize("act", [MODE_HEAT, MODE_COOL])
def test_a_head_in_heat_for_a_satisfied_room_is_not_conditioning(act: str) -> None:
    assert conditioning(act, ENGAGE_SATISFIED) is False
    # Nor for a room that is off or wants the other mode.
    assert conditioning(act, MODE_OFF) is False
    assert conditioning(act, MODE_COOL if act == MODE_HEAT else MODE_HEAT) is False


@pytest.mark.parametrize("act", [MODE_HEAT, MODE_COOL])
def test_a_run_and_a_floor_run_are_conditioning(act: str) -> None:
    assert conditioning(act, act) is True
    # A floor delivery carries no engage: it is still MXZ running the head.
    assert conditioning(act, None) is True


@pytest.mark.parametrize("act", [MODE_OFF, MODE_FAN_ONLY, "dry", "auto", "unavailable"])
@pytest.mark.parametrize("engage", [*ENGAGES, None])
def test_nothing_but_heat_or_cool_is_conditioning(act: str, engage: str | None) -> None:
    assert conditioning(act, engage) is False


@pytest.mark.parametrize("act", [MODE_HEAT, MODE_COOL])
def test_the_fan_of_a_head_in_heat_or_cool_without_a_run_is_handed_back(act: str) -> None:
    assert fan_act(act, ENGAGE_SATISFIED) == MODE_FAN_ONLY
    assert fan_act(act, act) == act
    assert fan_act(act, None) == act


@pytest.mark.parametrize("act", [MODE_OFF, MODE_FAN_ONLY])
@pytest.mark.parametrize("engage", [*ENGAGES, None])
def test_the_fan_act_of_a_park_is_the_park(act: str, engage: str | None) -> None:
    assert fan_act(act, engage) == act


def test_a_satisfied_head_left_in_heat_gets_auto_not_a_ladder_rung() -> None:
    """The fan step a driver runs with ``fan_act``: a head MXZ boosted to low, its room now
    0.2 °F off target and satisfied, goes back to auto and drops its rung. Read as a run, as the
    old test read it, the same head would be stepped down to quiet."""
    boosted = FanLatch(echo=FanEchoState("low"), held=False, rung=LOW)
    latch, token = fan_step(
        boosted, "low", fan_act(MODE_HEAT, ENGAGE_SATISFIED), 0.2, limits=LIMITS,
    )
    assert (token, latch.rung) == (FAN_AUTO, None)
    _, as_a_run = fan_step(boosted, "low", MODE_HEAT, 0.2, limits=LIMITS)
    assert as_a_run == "quiet"


def test_a_held_fan_is_not_written_by_the_hand_back() -> None:
    """A speed a person holds is kept through the hand-back as through a run."""
    held = replace(FanLatch(echo=FanEchoState("low")), held=True)
    latch, token = fan_step(
        held, "high", fan_act(MODE_COOL, ENGAGE_SATISFIED), 0.2, limits=LIMITS,
    )
    assert token is None
    assert latch.held is True
