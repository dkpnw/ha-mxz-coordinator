"""``mxz_coordinator.step_target``: one setpoint up or down, aimed at a room's thermostat.

Audit finding 21: on a CN105 shown to half a °F, 24 of the 60 one-step requests a room's
controls can make leave the target where it was (``tests.test_one_step_requests``, which still
holds: a request for a value is answered with the setpoint the head holds nearest it). Home
Assistant's own arrows send a value, so they stay as they are. This action is the step: it
moves the room to the next setpoint its head holds in the direction asked, through the same
request a target takes.

The heads are ``tests.test_head_step_targets``'s. Each test reads what the head itself holds
after a step, in its own unit, against the CN105 table worked out by hand in
``tests.test_one_step_requests``; the dual-setpoint ranges are worked out by hand here. Every
room, head, sensor and value is invented.
"""

from __future__ import annotations

import asyncio
import json
import math
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
import voluptuous as vol
from homeassistant.config_entries import ConfigEntryDisabler, ConfigEntryState
from homeassistant.const import PRECISION_WHOLE
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.util.unit_system import METRIC_SYSTEM, US_CUSTOMARY_SYSTEM
from homeassistant.util.yaml import load_yaml

from custom_components.mxz_coordinator.const import (
    CONF_FAN_BOOST_ENABLE,
    CONF_IDLE_ACTION,
    CONF_MODE_HYSTERESIS,
    CONF_ZONES,
    DOMAIN,
    IDLE_ACTION_OFF,
    ZONE_CLIMATE,
    ZONE_DUAL_SETPOINT,
    ZONE_NAME,
    ZONE_SENSOR,
)
from custom_components.mxz_coordinator.coordinator import MXZCoordinator
from tests.cloud_heads import (
    ESPHOME,
    SENSORS,
    recompute,
    register,
    set_room,
    setup_rooms,
)
from tests.ha_test import MockConfigEntry
from tests.never_off_house import _person
from tests.test_drive import _eid, _set_target
from tests.test_head_step_targets import (
    FahrenheitHead,
    HalvesHead,
    WholeFahrenheitHead,
    WholeShownHead,
    _setpoint_writes,
)
from tests.test_one_step_requests import CN105, CONTROLS, _ask, _held, _shown
from tests.test_parked_setpoint import House, ParkedHead, _house

STEP_TARGET = "step_target"
COMPONENT = Path(__file__).resolve().parents[1] / "custom_components" / "mxz_coordinator"

# The setpoints a CN105 holds, lowest first, and the half °F each shows.
NATIVE = list(CN105)


async def _call(
    hass: HomeAssistant, thermostat: str, direction: Any, context: Context | None = None,
) -> None:
    await hass.services.async_call(
        DOMAIN, STEP_TARGET, {"entity_id": thermostat, "direction": direction}, blocking=True, context=context,
    )
    await hass.async_block_till_done()


async def _step(house: House, direction: str, *, sits_at: float, context: Context | None = None) -> None:
    """One step asked of the first room's thermostat. The room sits at ``sits_at``, the target
    the step is to reach, so its head stays parked and shows the target it is sent."""
    await set_room(house.hass, SENSORS[0], sits_at)
    await _call(house.hass, house.eid("_primary_thermostat"), direction, context)
    await house.recompute()


def _secondary(house: House) -> tuple[float, float]:
    """The other room's target, on its row and its target number."""
    return house.row(1)["target"], float(house.hass.states.get(house.eid("_secondary_target")).state)


# -- the audit's cases ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("start", "direction", "walk"),
    [
        # Each (target, the setpoint the head holds for it in °C) after one more step.
        (70.0, "down", [(69.0, 20.5), (68.0, 20.0), (67.0, 19.5), (66.0, 19.0)]),
        (66.0, "up", [(67.0, 19.5), (68.0, 20.0), (69.0, 20.5), (70.0, 21.0)]),
        (65.5, "down", [(64.5, 18.0), (63.5, 17.5), (62.5, 17.0), (61.5, 16.5)]),
    ],
    ids=["70_down", "66_up", "65_5_down"],
)
async def test_four_steps_each_move_a_cn105_room_to_the_next_setpoint_its_head_holds(
    hass: HomeAssistant, freezer: Any, start: float, direction: str, walk: list[tuple[float, float]],
) -> None:
    """The audit's request for 69.5 came back 70.0 four times. Four steps down from 70.0 are
    69.0, 68.0, 67.0 and 66.0, each a new setpoint on the head, and the other room is left as
    it was."""
    house = await _house(hass, freezer, head=HalvesHead("h"))
    await house.target(start, temp=start)
    assert _shown(house) == (start, start, start)
    other = _secondary(house)
    for target, native in walk:
        before = len(house.sent())
        await _step(house, direction, sits_at=target)
        assert _shown(house) == (target, target, target)
        assert _held(house) == native
        assert len(_setpoint_writes(house, before)) == 1
    assert _secondary(house) == other


async def test_a_request_for_a_value_is_answered_as_before_after_a_step(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """A step down from 70.0 reaches 69.0. A request for 69.5, on the thermostat or the target
    number, is still held at 21.0 °C, shown 70.0, from either side."""
    house = await _house(hass, freezer, head=HalvesHead("h"))
    await house.target(70.0, temp=70.0)
    await _step(house, "down", sits_at=69.0)
    assert (_shown(house), _held(house)) == ((69.0, 69.0, 69.0), 20.5)
    for control in ("thermostat", "number"):
        await _ask(house, control, 69.5)
        assert (_shown(house), _held(house)) == ((70.0, 70.0, 70.0), 21.0)
        await _ask(house, control, 69.5)
        assert (_shown(house), _held(house)) == ((70.0, 70.0, 70.0), 21.0)
        await _step(house, "down", sits_at=69.0)
        assert (_shown(house), _held(house)) == ((69.0, 69.0, 69.0), 20.5)


# -- every one-step direction on a CN105 room ---------------------------------------------------


async def test_none_of_the_60_one_step_directions_on_a_cn105_room_goes_nowhere(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """From each of the 31 targets the head holds, one step up and one step down. The lowest
    has no setpoint below it and the highest none above, which leaves 60 directions: each ends
    on the neighbouring setpoint, 0.5 °C away on the head, and the room shows what the head
    holds. Asked for as a value, 24 of the same 60 stay where they were."""
    house = await _house(hass, freezer, head=HalvesHead("h"))
    number = hass.states.get(house.eid("_primary_target")).attributes
    assert (number["min"], number["max"], number["step"]) == (61.0, 88.0, 0.5)
    moved, nowhere = 0, []
    for index, native in enumerate(NATIVE):
        start = CN105[native]
        for direction, neighbour in (("down", index - 1), ("up", index + 1)):
            if not 0 <= neighbour < len(NATIVE):
                continue
            await house.target(start, temp=start)
            assert _shown(house) == (start, start, start)
            assert _held(house) == native
            reached = CN105[NATIVE[neighbour]]
            await _step(house, direction, sits_at=reached)
            assert _held(house) == NATIVE[neighbour]
            assert abs(_held(house) - native) == 0.5
            assert _shown(house) == (reached, reached, reached)
            if _shown(house)[0] == start:
                nowhere.append((start, direction))
            moved += 1
    assert moved == 60
    assert nowhere == []


@pytest.mark.parametrize(("end", "direction"), [(88.0, "up"), (61.0, "down")])
async def test_a_step_past_the_end_of_a_rooms_bounds_changes_and_sends_nothing(
    hass: HomeAssistant, freezer: Any, end: float, direction: str,
) -> None:
    house = await _house(hass, freezer, head=HalvesHead("h"))
    await house.target(end, temp=end)
    held, before = _held(house), len(house.sent())
    asked = hass.states.get(house.eid("_primary_thermostat")).attributes["last_request"]
    await _step(house, direction, sits_at=end)
    assert _shown(house) == (end, end, end)
    assert _held(house) == held
    assert house.sent()[before:] == []
    assert hass.states.get(house.eid("_primary_thermostat")).attributes["last_request"] == asked


# -- rooms where every step is a setpoint: a step is one step ------------------------------------


@pytest.mark.parametrize(
    ("head", "low", "high", "step"),
    [
        (lambda: FahrenheitHead("f"), 61.0, 88.0, 0.5),
        (lambda: WholeFahrenheitHead("w"), 61.0, 88.0, 1.0),
        (lambda: WholeShownHead("s"), 61.0, 87.0, 1.0),
    ],
    ids=["f_half", "f_whole", "c_half_shown_whole"],
)
async def test_a_step_on_a_fahrenheit_room_whose_step_is_its_heads_is_one_step(
    hass: HomeAssistant, freezer: Any, head: Any, low: float, high: float, step: float,
) -> None:
    """A head native in °F holds every step its room offers, and a CN105 shown to a whole °F
    keeps whole-°F targets more than one of its own steps apart. Stepped from the lowest target
    to the highest and back, each step moves the target by the room's step and the head's own
    setpoint the same way; one more at either end changes nothing."""
    house = await _house(hass, freezer, head=head())
    number = hass.states.get(house.eid("_primary_target")).attributes
    assert (number["min"], number["max"], number["step"]) == (low, high, step)
    await house.target(low, temp=low)
    assert _shown(house) == (low, low, low)
    steps = round((high - low) / step)
    target, held = low, _held(house)
    for direction, sign in (("up", 1), ("down", -1)):
        for _ in range(steps):
            await _step(house, direction, sits_at=target + sign * step)
            target += sign * step
            assert _shown(house) == (target, target, target)
            assert (_held(house) - held) * sign > 0
            held = _held(house)
        assert target == (high if sign > 0 else low)
        await _step(house, direction, sits_at=target)
        assert (_shown(house), _held(house)) == ((target, target, target), held)


async def test_a_step_on_a_celsius_room_is_one_half_degree(hass: HomeAssistant) -> None:
    """In a °C system a CN105 room's step is the head's own 0.5 °C: 30 steps up from 16.0 and
    30 back down each move the target and the head's setpoint by 0.5."""
    hass.config.units = METRIC_SYSTEM
    head, runner = ParkedHead("a"), ParkedHead("b", setpoint=21.0)
    await register(hass, {ESPHOME: [head, runner]})
    # The runner's room is cold, so the house heats; this room sits at its target, satisfied,
    # its head parked off.
    entry = await setup_rooms(
        hass, [(head, {}), (runner, {})], temps=(16.0, 14.0), options={CONF_IDLE_ACTION: IDLE_ACTION_OFF},
    )
    number, thermostat = _eid(hass, entry, "_primary_target"), _eid(hass, entry, "_primary_thermostat")
    attributes = hass.states.get(number).attributes
    assert (attributes["min"], attributes["max"], attributes["step"]) == (16.0, 31.0, 0.5)
    await _set_target(hass, number, 16.0)
    await recompute(hass, entry)
    assert head._attr_native_target_temperature == 16.0
    walk = [("up", 16.0 + 0.5 * k) for k in range(1, 31)] + [("down", 31.0 - 0.5 * k) for k in range(1, 31)]
    for direction, reached in walk:
        await set_room(hass, SENSORS[0], reached)
        await _call(hass, thermostat, direction)
        await recompute(hass, entry)
        assert float(hass.states.get(number).state) == reached
        assert hass.states.get(thermostat).attributes["temperature"] == reached
        assert head._attr_native_target_temperature == reached
    assert len(walk) == 60


# -- a head that holds whole °C: fewer setpoints than its room offers targets ---------------------


class WholeCelsiusHead(ParkedHead):
    """A single-setpoint head that holds whole °C only, half up, shown to a whole degree."""

    _attr_target_temperature_step = 1.0
    _attr_precision = PRECISION_WHOLE

    async def async_set_temperature(self, **kwargs: Any) -> None:
        self.received.append(("set_temperature", dict(kwargs)))
        if (mode := kwargs.get("hvac_mode")) is not None:
            self._attr_hvac_mode = mode
        if (temperature := kwargs.get("temperature")) is not None:
            self._attr_native_target_temperature = float(math.floor(temperature + 0.5))
        self.async_write_ha_state()


# Each whole °C from 16 to 31 with the whole °F nearest it, worked out by hand: 17 °C is
# 62.6 °F, nearest 63; 21 °C is 69.8, nearest 70; 23 °C is 73.4, nearest 73. 31 °C is 87.8,
# nearest 88, past the room's highest target, so its target is 87 (30.56 °C, held at 31).
WHOLE_C_SHOWN = {
    16.0: 61.0, 17.0: 63.0, 18.0: 64.0, 19.0: 66.0, 20.0: 68.0, 21.0: 70.0, 22.0: 72.0, 23.0: 73.0,
    24.0: 75.0, 25.0: 77.0, 26.0: 79.0, 27.0: 81.0, 28.0: 82.0, 29.0: 84.0, 30.0: 86.0, 31.0: 87.0,
}


async def _step_whole(hass: HomeAssistant, thermostat: str, direction: str, sits_at: float) -> None:
    """One step, with the room at or above its target throughout so its head stays parked in a
    house that heats: the room moves to ``sits_at``, the target the step is to reach, before a
    step up and after a step down. A whole °C below its target a room starts a run, which
    the half degree of the other walks does not. The caller recomputes."""
    if direction == "up":
        await set_room(hass, SENSORS[0], sits_at)
    await _call(hass, thermostat, direction)
    if direction == "down":
        await set_room(hass, SENSORS[0], sits_at)


async def test_a_step_on_a_whole_celsius_head_in_a_celsius_system_is_one_whole_degree(
    hass: HomeAssistant,
) -> None:
    """Review finding 1. The room offers 0.5 °C targets and the head holds whole °C, so 20.5
    and 21.0 are both held at 21. A step is the head's: 15 up from 16.0 and 15 back down each
    move the target and the head's setpoint one whole degree, and the room shows the number
    the head holds. A step past either end sends nothing."""
    hass.config.units = METRIC_SYSTEM
    head, runner = WholeCelsiusHead("a", setpoint=20.0), ParkedHead("b", setpoint=21.0)
    await register(hass, {ESPHOME: [head, runner]})
    entry = await setup_rooms(
        hass, [(head, {}), (runner, {})], temps=(16.0, 14.0), options={CONF_IDLE_ACTION: IDLE_ACTION_OFF},
    )
    number, thermostat = _eid(hass, entry, "_primary_target"), _eid(hass, entry, "_primary_thermostat")
    attributes = hass.states.get(number).attributes
    assert (attributes["min"], attributes["max"], attributes["step"]) == (16.0, 31.0, 0.5)
    await _set_target(hass, number, 16.0)
    await recompute(hass, entry)
    assert head._attr_native_target_temperature == 16.0

    async def step(direction: str, sits_at: float) -> tuple[float, float, float]:
        await _step_whole(hass, thermostat, direction, sits_at)
        await recompute(hass, entry)
        return (
            float(hass.states.get(number).state),
            hass.states.get(thermostat).attributes["temperature"],
            head._attr_native_target_temperature,
        )

    for direction, sign, start, end in (("up", 1, 16.0, 31.0), ("down", -1, 31.0, 16.0)):
        for degrees in range(1, 16):
            reached = start + sign * degrees
            assert await step(direction, reached) == (reached, reached, reached)
        sent = len(head.received)
        assert await step(direction, end) == (end, end, end)
        assert head.received[sent:] == []


async def test_a_value_between_two_whole_degrees_is_kept_and_a_step_from_it_reaches_the_setpoint_either_side(
    hass: HomeAssistant,
) -> None:
    """A value asked for keeps its meaning on this head: 20.5 stays 20.5 and the head holds
    21. From there the setpoint above is 21.0, where the head already is, so that step moves
    the target and sends the head nothing; the next one moves the head to 22. Below 20.5 is
    20.0, and the head moves to 20."""
    hass.config.units = METRIC_SYSTEM
    head, runner = WholeCelsiusHead("a", setpoint=20.0), ParkedHead("b", setpoint=21.0)
    await register(hass, {ESPHOME: [head, runner]})
    entry = await setup_rooms(
        hass, [(head, {}), (runner, {})], temps=(20.0, 14.0), options={CONF_IDLE_ACTION: IDLE_ACTION_OFF},
    )
    number, thermostat = _eid(hass, entry, "_primary_target"), _eid(hass, entry, "_primary_thermostat")

    def shown() -> tuple[float, float]:
        return float(hass.states.get(number).state), head._attr_native_target_temperature

    async def value(asked: float) -> None:
        """A value written to the target number, the room at or above its target throughout."""
        lower = asked < float(hass.states.get(number).state)
        if not lower:
            await set_room(hass, SENSORS[0], asked)
        await _set_target(hass, number, asked)
        if lower:
            await set_room(hass, SENSORS[0], asked)
        await recompute(hass, entry)

    async def step(direction: str, sits_at: float) -> None:
        await _step_whole(hass, thermostat, direction, sits_at)
        await recompute(hass, entry)

    await value(20.0)
    assert shown() == (20.0, 20.0)
    await value(20.5)
    assert shown() == (20.5, 21.0)
    sent = len(head.received)
    await step("up", 21.0)
    assert shown() == (21.0, 21.0)
    assert head.received[sent:] == []
    await step("up", 22.0)
    assert shown() == (22.0, 22.0)
    await value(20.5)
    assert shown() == (20.5, 21.0)
    await step("down", 20.0)
    assert shown() == (20.0, 20.0)
    await value(21.0)
    assert shown() == (21.0, 21.0)


async def test_a_step_on_a_whole_celsius_head_in_a_fahrenheit_system_moves_the_head_one_degree(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """Review finding 1. Whole °C are 1.8 °F apart and the room is on whole °F, so 69 and 70
    are both held at 21 °C and 71 and 72 at 22 °C: four of nine steps up from 68 used to leave
    the head where it was. Stepped from 61 to 87 and back, each step moves the head one whole
    °C and the room takes the whole °F nearest it. A value asked for is kept: 69 stays 69."""
    house = await _house(hass, freezer, head=WholeCelsiusHead("w", setpoint=20.0))
    number = hass.states.get(house.eid("_primary_target")).attributes
    assert (number["min"], number["max"], number["step"]) == (61.0, 87.0, 1.0)
    await house.target(61.0, temp=61.0)
    assert (_shown(house), _held(house)) == ((61.0, 61.0, 61.0), 16.0)

    async def step(direction: str, sits_at: float) -> None:
        await _step_whole(hass, house.eid("_primary_thermostat"), direction, sits_at)
        await house.recompute()

    setpoints = list(WHOLE_C_SHOWN)
    stayed = 0
    for direction, order in (("up", setpoints[1:]), ("down", setpoints[-2::-1])):
        for native in order:
            target, before, held = WHOLE_C_SHOWN[native], len(house.sent()), _held(house)
            await step(direction, target)
            assert _shown(house) == (target, target, target)
            assert _held(house) == native
            assert len(_setpoint_writes(house, before)) == 1
            stayed += _held(house) == held
        end, before = _shown(house), len(house.sent())
        await step(direction, end[0])
        assert _shown(house) == end
        assert house.sent()[before:] == []
    assert stayed == 0
    # Back up to 68 by steps (a room 7 °F over its target would start a cool run). Then values
    # from 68 to 72 on each control: every one is kept, and two neighbours share a setpoint.
    # Three steps down from 72, held at 22 °C, are 70 (21 °C), 68 (20 °C) and 66 (19 °C).
    for target in (63.0, 64.0, 66.0, 68.0):
        await step("up", target)
    for control in CONTROLS:
        for asked, native in ((68.0, 20.0), (69.0, 21.0), (70.0, 21.0), (71.0, 22.0), (72.0, 22.0)):
            await _ask(house, control, asked)
            assert (_shown(house), _held(house)) == ((asked, asked, asked), native)
        for target, native in ((70.0, 21.0), (68.0, 20.0), (66.0, 19.0)):
            await step("down", target)
            assert (_shown(house), _held(house)) == ((target, target, target), native)


# -- a dual-setpoint room ------------------------------------------------------------------------


def _range(house: House) -> tuple[tuple[float, float], tuple[float, float], float]:
    """The room's range on its thermostat and on its Heat to and Cool to numbers, and the
    middle its target number shows."""
    hass = house.hass
    thermostat = hass.states.get(house.eid("_primary_thermostat")).attributes
    return (
        (thermostat["target_temp_low"], thermostat["target_temp_high"]),
        (
            float(hass.states.get(house.eid("_primary_target_low")).state),
            float(hass.states.get(house.eid("_primary_target_high")).state),
        ),
        float(hass.states.get(house.eid("_primary_target")).state),
    )


async def test_a_step_moves_a_dual_setpoint_rooms_range_keeping_its_width(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """A CN105 room keeping 68.0 to 72.0: the middle is 70.0, and the setpoints the head holds
    either side of it are 69.0 and 70.5. A step down centers the range on 69.0 (67.0 to 71.0)
    and a step up from there on 70.0 again; another up centers it on 70.5 (68.5 to 72.5). The
    house is in heat, so the parked head shows Heat to: 20.0 °C, 19.5 °C, 20.0 °C, 20.5 °C."""

    async def _keep(house: House) -> None:
        await _set_target(hass, house.eid("_primary_target_low"), 68)
        await _set_target(hass, house.eid("_primary_target_high"), 72)

    house = await _house(hass, freezer, head=HalvesHead("h"), room={ZONE_DUAL_SETPOINT: True}, before_enable=_keep)
    assert _range(house) == ((68.0, 72.0), (68.0, 72.0), 70.0)
    assert _held(house) == 20.0
    for direction, span, middle, native in (
        ("down", (67.0, 71.0), 69.0, 19.5),
        ("up", (68.0, 72.0), 70.0, 20.0),
        ("up", (68.5, 72.5), 70.5, 20.5),
    ):
        await _step(house, direction, sits_at=70.0)
        assert _range(house) == (span, span, middle)
        assert _held(house) == native


async def test_a_step_past_the_end_leaves_a_dual_setpoint_rooms_range_where_it_was(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """83.0 to 87.0 has its middle on 85.0; the next setpoint up is 86.0, and the range centered
    there ends at the highest target, 88.0. Nothing is above that, so one more step changes
    nothing. The room sits at 85.0 from the start, inside its range, so its head is parked in
    a house that heats and shows Heat to: 28.5 °C for 83.0, then 29.0 °C for 84.0."""

    async def _keep(house: House) -> None:
        await _set_target(hass, house.eid("_primary_target_high"), 87)
        await _set_target(hass, house.eid("_primary_target_low"), 83)

    house = await _house(
        hass, freezer, head=HalvesHead("h"), room={ZONE_DUAL_SETPOINT: True}, before_enable=_keep,
        temps=(85.0, 65.0),
    )
    assert _range(house) == ((83.0, 87.0), (83.0, 87.0), 85.0)
    assert (house.shows()[0], _held(house)) == ("off", 28.5)
    await _step(house, "up", sits_at=85.0)
    assert _range(house) == ((84.0, 88.0), (84.0, 88.0), 86.0)
    assert (house.shows()[0], _held(house)) == ("off", 29.0)
    before = len(house.sent())
    await _step(house, "up", sits_at=85.0)
    assert _range(house) == ((84.0, 88.0), (84.0, 88.0), 86.0)
    assert (house.shows()[0], _held(house)) == ("off", 29.0)
    assert house.sent()[before:] == []


# -- the action itself ---------------------------------------------------------------------------


async def test_a_step_is_on_the_rooms_record_with_who_asked(hass: HomeAssistant, freezer: Any) -> None:
    """A step is a request for the room's target, recorded as one: by a signed-in person, by an
    automation another change set off, or by nobody Home Assistant can name."""
    house = await _house(hass, freezer, head=HalvesHead("h"))
    await house.target(70.0, temp=70.0)

    def asked() -> tuple[str, str | None]:
        record = hass.states.get(house.eid("_primary_thermostat")).attributes["last_request"]
        return record["change"], record["by"]

    await _step(house, "down", sits_at=69.0, context=await _person(hass))
    assert asked() == ("target", "person")
    await _step(house, "down", sits_at=68.0, context=Context(parent_id=Context().id))
    assert asked() == ("target", "automation")
    await _step(house, "up", sits_at=69.0)
    assert asked() == ("target", None)


@pytest.mark.parametrize("direction", ["sideways", "", None, 1, "UP"])
async def test_a_direction_that_is_not_up_or_down_is_refused_and_changes_nothing(
    hass: HomeAssistant, freezer: Any, direction: Any,
) -> None:
    house = await _house(hass, freezer, head=HalvesHead("h"))
    await house.target(70.0, temp=70.0)
    before = len(house.sent())
    with pytest.raises(vol.Invalid):
        await _call(hass, house.eid("_primary_thermostat"), direction)
    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN, STEP_TARGET, {"entity_id": house.eid("_primary_thermostat")}, blocking=True,
        )
    await house.recompute()
    assert (_shown(house), _held(house)) == ((70.0, 70.0, 70.0), 21.0)
    assert house.sent()[before:] == []


async def test_a_step_aimed_at_the_other_room_moves_only_that_room(hass: HomeAssistant, freezer: Any) -> None:
    house = await _house(hass, freezer, head=HalvesHead("h"))
    await house.target(70.0, temp=70.0)
    assert _secondary(house) == (70.0, 70.0)
    await _call(hass, house.eid("_secondary_thermostat"), "up")
    await house.recompute()
    # The other room's head is a CN105 shown to a tenth of a °F: above 70.0 it holds 70.5.
    assert _secondary(house) == (70.5, 70.5)
    assert _shown(house) == (70.0, 70.0, 70.0)


async def test_a_step_a_dual_setpoint_room_cannot_take_is_refused_as_a_target_is(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """A range wider than the room's bounds can't be moved by a target, and a step says the
    same thing the same way: a translated error, with the range as it was."""

    async def _keep(house: House) -> None:
        await _set_target(hass, house.eid("_primary_target_low"), 62)
        await _set_target(hass, house.eid("_primary_target_high"), 87)

    house = await _house(hass, freezer, head=HalvesHead("h"), room={ZONE_DUAL_SETPOINT: True}, before_enable=_keep)
    assert _range(house) == ((62.0, 87.0), (62.0, 87.0), 74.5)
    # The head's band narrows under the range: 17.0 °C to 26.0 °C is 62.5 to 79.0.
    house.head._attr_min_temp, house.head._attr_max_temp = 17.0, 26.0
    house.head.async_write_ha_state()
    await hass.async_block_till_done()
    refusals = []
    for ask in (
        lambda: _call(hass, house.eid("_primary_thermostat"), "up"),
        lambda: _set_target(hass, house.eid("_primary_target"), 70.0),
    ):
        with pytest.raises(ServiceValidationError) as refused:
            await ask()
        refusals.append((refused.value.translation_key, refused.value.translation_placeholders))
    assert refusals[0] == refusals[1]
    assert refusals[0][0] == "range_too_wide"
    assert _range(house)[1] == (62.0, 87.0)


async def test_the_action_adds_no_entity_and_goes_when_the_last_entry_is_unloaded(
    hass: HomeAssistant, freezer: Any,
) -> None:
    house = await _house(hass, freezer, head=HalvesHead("h"))
    assert hass.services.has_service(DOMAIN, STEP_TARGET)
    registry = er.async_get(hass)
    entities = er.async_entries_for_config_entry(registry, house.entry.entry_id)
    assert not [entity.unique_id for entity in entities if "step" in entity.unique_id]
    assert sorted(entity.domain for entity in entities if entity.unique_id.endswith("_primary_thermostat")) == ["climate"]
    assert await hass.config_entries.async_unload(house.entry.entry_id)
    await hass.async_block_till_done()
    assert not hass.services.has_service(DOMAIN, STEP_TARGET)
    assert not hass.services.has_service(DOMAIN, "recompute")
    # Set up again, the action is back and steps the room.
    assert await hass.config_entries.async_setup(house.entry.entry_id)
    await hass.async_block_till_done()
    assert hass.services.has_service(DOMAIN, STEP_TARGET)
    before = house.row()["target"]
    await _call(hass, house.eid("_primary_thermostat"), "up")
    assert house.row()["target"] > before


# -- more than one entry: the action is every entry's -----------------------------------------------


def _one_room(
    hass: HomeAssistant, title: str, head: Any, sensor: str, *, version: int = 2, rooms: Any = None,
) -> MockConfigEntry:
    """An entry of its own for one room, as a home with a second outdoor unit has, added to
    Home Assistant and not yet set up. ``version`` and ``rooms`` store something else than a
    v2 entry with that one room."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=title,
        data={
            CONF_ZONES: rooms or [{ZONE_NAME: "Room 1", ZONE_CLIMATE: head.entity_id, ZONE_SENSOR: sensor}],
            CONF_FAN_BOOST_ENABLE: True,
            CONF_IDLE_ACTION: IDLE_ACTION_OFF,
            CONF_MODE_HYSTERESIS: 0,
        },
        version=version,
        minor_version=2,
    )
    entry.add_to_hass(hass)
    return entry


async def _start(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """A set-up entry's room given a target of 70.0, the room and the coordinator turned on."""
    await _set_target(hass, _eid(hass, entry, "_primary_target"), 70.0)
    for suffix in ("_primary_enable", "_coordinator_enable"):
        await hass.services.async_call("switch", "turn_on", {"entity_id": _eid(hass, entry, suffix)}, blocking=True)
    await recompute(hass, entry)


async def _two_units(hass: HomeAssistant) -> tuple[list[Any], list[MockConfigEntry]]:
    """Two CN105 heads shown to half a °F, each the one room of its own entry, each room at
    70.0 with a target of 70.0. Both entries are set up and on."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    heads = [HalvesHead("one"), HalvesHead("two")]
    await register(hass, {ESPHOME: heads})
    entries = []
    for index, head in enumerate(heads):
        await set_room(hass, SENSORS[index], 70.0)
        entry = _one_room(hass, f"Unit {index + 1}", head, SENSORS[index])
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        await _start(hass, entry)
        entries.append(entry)
    return heads, entries


def _registered(hass: HomeAssistant) -> tuple[bool, bool]:
    """Whether ``step_target`` and ``recompute`` are registered."""
    return hass.services.has_service(DOMAIN, STEP_TARGET), hass.services.has_service(DOMAIN, "recompute")


async def test_the_action_stays_while_another_entry_is_loaded_and_goes_with_the_last(
    hass: HomeAssistant,
) -> None:
    """Review 2, finding 1. Two entries share the one action, which the first to set up
    registers. Each entry's thermostat steps its own room, and one call can step both. With
    either entry unloaded the action is still there and steps the other's room; an entry set
    up again steps too. Deleting one entry leaves the action for the other, and deleting the
    last removes it, with ``recompute``. Each target is the CN105's, with the setpoint the
    room's own head then holds: 70.0 is 21.0 °C, 69.0 is 20.5 °C, 68.0 is 20.0 °C, 67.0 is
    19.5 °C and 70.5 is 21.5 °C."""
    heads, entries = await _two_units(hass)
    first, second = entries
    thermostats = [_eid(hass, entry, "_primary_thermostat") for entry in entries]
    assert thermostats[0] != thermostats[1]

    def room(index: int) -> tuple[float, float, float]:
        """An entry's room target on its target number and its thermostat, and the setpoint
        its head holds in °C."""
        return (
            float(hass.states.get(_eid(hass, entries[index], "_primary_target")).state),
            hass.states.get(thermostats[index]).attributes["temperature"],
            heads[index]._attr_native_target_temperature,
        )

    async def step(direction: str, reach: dict[int, float]) -> None:
        """One call aimed at the thermostat of each entry in ``reach``. Each of those rooms
        sits at the target its step is to reach, so its head stays parked and shows the
        setpoint it is sent."""
        for index, reached in reach.items():
            await set_room(hass, SENSORS[index], reached)
        await _call(hass, [thermostats[index] for index in reach], direction)
        for index in reach:
            await recompute(hass, entries[index])

    async def gone(entry: MockConfigEntry, *, deleted: bool = False) -> None:
        if deleted:
            assert (await hass.config_entries.async_remove(entry.entry_id))["require_restart"] is False
        else:
            assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()

    async def back(entry: MockConfigEntry) -> None:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert (room(0), room(1)) == ((70.0, 70.0, 21.0), (70.0, 70.0, 21.0))
    await step("down", {0: 69.0})
    assert (room(0), room(1)) == ((69.0, 69.0, 20.5), (70.0, 70.0, 21.0))
    await step("up", {1: 70.5})
    assert (room(0), room(1)) == ((69.0, 69.0, 20.5), (70.5, 70.5, 21.5))
    await step("down", {0: 68.0, 1: 70.0})
    assert (room(0), room(1)) == ((68.0, 68.0, 20.0), (70.0, 70.0, 21.0))

    # The entry whose thermostats registered the action is unloaded: the other's still steps.
    await gone(first)
    assert _registered(hass) == (True, True)
    await step("down", {1: 69.0})
    assert room(1) == (69.0, 69.0, 20.5)
    # Set up again, the first steps from the target it kept.
    await back(first)
    assert room(0) == (68.0, 68.0, 20.0)
    await step("down", {0: 67.0})
    assert (room(0), room(1)) == ((67.0, 67.0, 19.5), (69.0, 69.0, 20.5))

    # The other way round: the second unloaded and the first steps, then both loaded again.
    await gone(second)
    assert _registered(hass) == (True, True)
    await step("up", {0: 68.0})
    assert room(0) == (68.0, 68.0, 20.0)
    await back(second)
    assert room(1) == (69.0, 69.0, 20.5)

    # The first entry deleted: the action is there for the second. The last deleted: gone.
    await gone(first, deleted=True)
    assert _registered(hass) == (True, True)
    await step("up", {1: 70.0})
    assert room(1) == (70.0, 70.0, 21.0)
    await gone(second, deleted=True)
    assert _registered(hass) == (False, False)


def _target(hass: HomeAssistant, entry: MockConfigEntry) -> float:
    return float(hass.states.get(_eid(hass, entry, "_primary_target")).state)


async def _left_disabled(hass: HomeAssistant, head: Any) -> MockConfigEntry:
    """Set up, then disabled by its owner in Settings."""
    entry = _one_room(hass, "Unit 2", head, SENSORS[1])
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await hass.config_entries.async_set_disabled_by(entry.entry_id, ConfigEntryDisabler.USER)
    return entry


async def _left_unreadable(hass: HomeAssistant, head: Any) -> MockConfigEntry:
    """It stores a room MXZ cannot read, so its setup is refused."""
    entry = _one_room(hass, "Unit 2", head, SENSORS[1], rooms=["no room"])
    assert not await hass.config_entries.async_setup(entry.entry_id)
    return entry


async def _left_newer(hass: HomeAssistant, head: Any) -> MockConfigEntry:
    """It was written by a later release than this one, which refuses to migrate it."""
    entry = _one_room(hass, "Unit 2", head, SENSORS[1], version=4)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    return entry


async def _left_waiting(hass: HomeAssistant, head: Any) -> MockConfigEntry:
    """Its setup said it was not ready, and Home Assistant will try it again later."""
    entry = _one_room(hass, "Unit 2", head, SENSORS[1])
    with patch("custom_components.mxz_coordinator.async_load_room_state", side_effect=ConfigEntryNotReady):
        assert not await hass.config_entries.async_setup(entry.entry_id)
    return entry


@pytest.mark.parametrize(
    ("left", "state"),
    [
        (_left_disabled, ConfigEntryState.NOT_LOADED),
        (_left_unreadable, ConfigEntryState.SETUP_ERROR),
        (_left_newer, ConfigEntryState.MIGRATION_ERROR),
        (_left_waiting, ConfigEntryState.SETUP_RETRY),
    ],
    ids=["disabled", "unreadable", "newer", "waiting"],
)
async def test_the_actions_go_with_the_last_entry_set_up_when_another_is_there_and_not_set_up(
    hass: HomeAssistant, left: Any, state: ConfigEntryState,
) -> None:
    """Review 2, found while testing finding 1. A second entry that is disabled, or whose
    setup failed, has no thermostat and no coordinator. While the first is loaded the actions
    are there and step its room. Once the first is unloaded too, nothing is set up and both
    actions are gone: they used to stay, with nothing to act on. Set up again, the first has
    them back and steps: 69.0 below 70.0, then 68.0."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    heads = [HalvesHead("one"), HalvesHead("two")]
    await register(hass, {ESPHOME: heads})
    await set_room(hass, SENSORS[0], 70.0)
    first = _one_room(hass, "Unit 1", heads[0], SENSORS[0])
    assert await hass.config_entries.async_setup(first.entry_id)
    await hass.async_block_till_done()
    await _start(hass, first)
    second = await left(hass, heads[1])
    await hass.async_block_till_done()
    assert (first.state, second.state) == (ConfigEntryState.LOADED, state)

    assert _registered(hass) == (True, True)
    await _call(hass, _eid(hass, first, "_primary_thermostat"), "down")
    assert _target(hass, first) == 69.0
    assert await hass.config_entries.async_unload(first.entry_id)
    await hass.async_block_till_done()
    assert (first.state, second.state) == (ConfigEntryState.NOT_LOADED, state)
    assert _registered(hass) == (False, False)

    assert await hass.config_entries.async_setup(first.entry_id)
    await hass.async_block_till_done()
    assert _registered(hass) == (True, True)
    await _call(hass, _eid(hass, first, "_primary_thermostat"), "down")
    assert _target(hass, first) == 68.0


async def test_an_entry_unloaded_while_another_is_being_set_up_leaves_it_the_actions(
    hass: HomeAssistant,
) -> None:
    """Review 2, found while testing finding 1. The second entry's thermostats are set up
    and its coordinator's own setup is still running when the first entry finishes unloading.
    The second's thermostats found the action registered and did not register it again, so
    removing it there left a loaded entry whose room could not be stepped. The actions stay,
    and the second entry's room steps: 69.0 below 70.0, held at 20.5 °C."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    heads = [HalvesHead("one"), HalvesHead("two")]
    await register(hass, {ESPHOME: heads})
    for sensor in SENSORS[:2]:
        await set_room(hass, sensor, 70.0)
    first = _one_room(hass, "Unit 1", heads[0], SENSORS[0])
    assert await hass.config_entries.async_setup(first.entry_id)
    await hass.async_block_till_done()
    second = _one_room(hass, "Unit 2", heads[1], SENSORS[1])

    platforms_up, first_unloaded = asyncio.Event(), asyncio.Event()
    coordinator_setup = MXZCoordinator.async_setup

    async def held(coordinator: MXZCoordinator) -> None:
        """The second entry's coordinator setup, which runs after its platforms', waits here
        until the first entry is unloaded."""
        platforms_up.set()
        await asyncio.wait_for(first_unloaded.wait(), 10)
        await coordinator_setup(coordinator)

    with patch.object(MXZCoordinator, "async_setup", held):
        setting_up = hass.async_create_task(hass.config_entries.async_setup(second.entry_id))
        await asyncio.wait_for(platforms_up.wait(), 10)
        assert second.state is ConfigEntryState.SETUP_IN_PROGRESS
        assert hass.states.get(_eid(hass, second, "_primary_thermostat")) is not None
        assert await hass.config_entries.async_unload(first.entry_id)
        first_unloaded.set()
        assert await setting_up
        await hass.async_block_till_done()

    assert (first.state, second.state) == (ConfigEntryState.NOT_LOADED, ConfigEntryState.LOADED)
    assert _registered(hass) == (True, True)
    await _start(hass, second)
    await set_room(hass, SENSORS[1], 69.0)
    await _call(hass, _eid(hass, second, "_primary_thermostat"), "down")
    await recompute(hass, second)
    assert (_target(hass, second), heads[1]._attr_native_target_temperature) == (69.0, 20.5)


async def test_two_entries_unloaded_at_once_remove_the_actions_once(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture,
) -> None:
    """Both entries unloading together: neither is set up when the second finishes, so the
    actions are gone, and each was removed one time (Home Assistant warns about a removal of
    an action that is not there). Set up again, both rooms step."""
    _heads, entries = await _two_units(hass)
    assert _registered(hass) == (True, True)
    assert await asyncio.gather(*(hass.config_entries.async_unload(entry.entry_id) for entry in entries)) == [True, True]
    await hass.async_block_till_done()
    assert [entry.state for entry in entries] == [ConfigEntryState.NOT_LOADED] * 2
    assert _registered(hass) == (False, False)
    assert "Unable to remove unknown service" not in caplog.text
    for entry in entries:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert _registered(hass) == (True, True)
    await _call(hass, [_eid(hass, entry, "_primary_thermostat") for entry in entries], "down")
    assert [_target(hass, entry) for entry in entries] == [69.0, 69.0]


async def test_an_entry_unloaded_while_another_is_part_way_through_its_unload_leaves_it_the_actions(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture,
) -> None:
    """Two entries unloaded at once finish one after the other, so the test above never has
    one ask while the other is part-way. Here the first entry's unload has started and is
    held before it takes its thermostats down, and the second entry is unloaded meanwhile.
    The first still has its thermostat, so the actions stay and its room steps: 69.0 below
    70.0. When the first is done both actions are gone, each removed one time."""
    _heads, entries = await _two_units(hass)
    first, second = entries
    thermostat = _eid(hass, first, "_primary_thermostat")
    number = _eid(hass, first, "_primary_target")
    started, second_unloaded = asyncio.Event(), asyncio.Event()
    shutdown = MXZCoordinator.async_shutdown_listeners

    async def held(coordinator: MXZCoordinator) -> None:
        """The first step of an unload. The first entry's waits here for the second's unload."""
        if coordinator.config_entry.entry_id == first.entry_id:
            started.set()
            await asyncio.wait_for(second_unloaded.wait(), 10)
        await shutdown(coordinator)

    with patch.object(MXZCoordinator, "async_shutdown_listeners", held):
        unloading = hass.async_create_task(hass.config_entries.async_unload(first.entry_id))
        await asyncio.wait_for(started.wait(), 10)
        assert await hass.config_entries.async_unload(second.entry_id)
        assert second.state is ConfigEntryState.NOT_LOADED
        assert first.state is not ConfigEntryState.NOT_LOADED
        assert _registered(hass) == (True, True)
        # Called here without waiting for every task to finish: the held unload is one.
        await hass.services.async_call(
            DOMAIN, STEP_TARGET, {"entity_id": thermostat, "direction": "down"}, blocking=True,
        )
        assert float(hass.states.get(number).state) == 69.0
        second_unloaded.set()
        assert await unloading
        await hass.async_block_till_done()

    assert [entry.state for entry in entries] == [ConfigEntryState.NOT_LOADED] * 2
    assert _registered(hass) == (False, False)
    assert "Unable to remove unknown service" not in caplog.text


def test_the_action_is_described_for_home_assistants_pickers() -> None:
    """``services.yaml`` aims it at this integration's thermostats and offers the two
    directions; the strings name the action, its field and each direction, in the source
    strings and the English translation alike."""
    described = load_yaml(str(COMPONENT / "services.yaml"))[STEP_TARGET]
    assert described["target"] == {"entity": {"integration": DOMAIN, "domain": "climate"}}
    direction = described["fields"]["direction"]
    assert direction["required"] is True
    select = direction["selector"]["select"]
    assert select["options"] == ["up", "down"]
    for name in ("strings.json", "translations/en.json"):
        strings = json.loads((COMPONENT / name).read_text())
        service = strings["services"][STEP_TARGET]
        assert service["name"] and service["description"]
        assert service["fields"]["direction"]["name"] and service["fields"]["direction"]["description"]
        assert set(strings["selector"][select["translation_key"]]["options"]) == {"up", "down"}
