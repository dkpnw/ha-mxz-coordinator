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

from dataclasses import replace
from datetime import timedelta
from itertools import product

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
from custom_components.mxz_coordinator.fan_latch import (
    FanEcho,
    FanLatch,
    FanLimits,
    fan_step,
)
from custom_components.mxz_coordinator.logic import head_action
from custom_components.mxz_coordinator.planner import (
    SetpointSettings,
    conditioning,
    fan_act,
    head_command,
)

ENGAGES = (MODE_COOL, MODE_HEAT, ENGAGE_SATISFIED, MODE_OFF)
MODES = (MODE_COOL, MODE_HEAT)
IDLES = (MODE_FAN_ONLY, MODE_OFF)
SETTINGS = SetpointSettings(
    clamp_min=50.0, clamp_max=88.0, band=2.0, step=1.0, eco_cool=(76.0, 78.0), eco_heat=(59.0, 61.0)
)
# A tripped floor's want and its clear line, or none.
FLOORS = (None, (MODE_HEAT, 52.0), (MODE_COOL, 84.0))
LADDER = ["auto", "quiet", "low", "medium", "middle", "high"]
LOW = 1
# Boost steps up a rung at 1, 2, 3 and 4 °F off target and down below 0.5, 1.5, 2.5 and 3.5.
LIMITS = FanLimits(
    boost=True, ceiling=4, up_at=(1.0, 2.0, 3.0, 4.0), down_at=(0.5, 1.5, 2.5, 3.5),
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
        settings=SETTINGS, inhibited=inhibited,
    )
    assert conditioning(command.mode, command.fan) is _old_test(command.mode)
    assert fan_act(command.mode, command.fan) == command.mode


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
    boosted = FanLatch(echo=FanEcho("low"), held=False, rung=LOW)
    latch, token = fan_step(
        boosted, "low", fan_act(MODE_HEAT, ENGAGE_SATISFIED), 0.2, modes=LADDER, limits=LIMITS,
    )
    assert (token, latch.rung) == (FAN_AUTO, None)
    _, as_a_run = fan_step(boosted, "low", MODE_HEAT, 0.2, modes=LADDER, limits=LIMITS)
    assert as_a_run == "quiet"


def test_a_held_fan_is_not_written_by_the_hand_back() -> None:
    """A speed a person holds is kept through the hand-back as through a run."""
    held = replace(FanLatch(echo=FanEcho("low")), held=True)
    latch, token = fan_step(
        held, "high", fan_act(MODE_COOL, ENGAGE_SATISFIED), 0.2, modes=LADDER, limits=LIMITS,
    )
    assert token is None
    assert latch.held is True
