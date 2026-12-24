"""One step up or down at a room's controls is a request for a value, and is answered as one.

Audit finding 21: on a CN105 shown to half a °F, 24 of the 60 one-step requests a room's
controls can make leave the target where it was. From 70.0, the target less the advertised
0.5 °F four times came back 70.0 each time, and a request for 69.0 moved it.

Home Assistant delivers a step as the value it works out. Its thermostat control adds the
step to the target it shows and calls ``climate.set_temperature`` with the sum, and its number
row calls ``number.set_value`` with the field's value, stepped or typed. A script that asks
for the same value makes the same call, so MXZ gives all of them one answer: the setpoint
the head holds nearest the value asked. These tests pin that answer on the room's thermostat
and on its target number, count the requests that go nowhere, and show that a °C room, a
half-°F head and a whole-°F room have none.

The heads are ``tests.test_head_step_targets``'s. Each test reads what the head itself holds
after a request, in its own unit; the CN105's setpoints and the half °F each one shows are
worked out by hand below, not by ``grid.py``. Every room, head, sensor and value is invented.
"""

from __future__ import annotations

from typing import Any

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.util.unit_system import METRIC_SYSTEM

from custom_components.mxz_coordinator.const import CONF_IDLE_ACTION, IDLE_ACTION_OFF
from tests.cloud_heads import (
    ESPHOME,
    SENSORS,
    recompute,
    register,
    set_room,
    setup_rooms,
)
from tests.test_drive import _eid, _set_target
from tests.test_head_step_targets import (
    FahrenheitHead,
    HalvesHead,
    WholeFahrenheitHead,
    WholeShownHead,
    _setpoint_writes,
)
from tests.test_parked_setpoint import House, ParkedHead, _house

# A CN105 holds 16.0 °C to 31.0 °C in 0.5 °C steps, 0.9 °F apart. Each setpoint, with the half
# °F it shows as: 16.0 °C is 60.8 °F, shown 61.0; 16.5 °C is 61.7, shown 61.5; 17.0 °C is
# 62.6, shown 62.5; and so on, every fifth setpoint a whole °F (20.0 °C is 68.0, 25.0 °C is
# 77.0). Six pairs of neighbours show half a °F apart and twenty-four show a whole °F apart.
CN105 = {
    16.0: 61.0, 16.5: 61.5, 17.0: 62.5, 17.5: 63.5, 18.0: 64.5, 18.5: 65.5, 19.0: 66.0,
    19.5: 67.0, 20.0: 68.0, 20.5: 69.0, 21.0: 70.0, 21.5: 70.5, 22.0: 71.5, 22.5: 72.5,
    23.0: 73.5, 23.5: 74.5, 24.0: 75.0, 24.5: 76.0, 25.0: 77.0, 25.5: 78.0, 26.0: 79.0,
    26.5: 79.5, 27.0: 80.5, 27.5: 81.5, 28.0: 82.5, 28.5: 83.5, 29.0: 84.0, 29.5: 85.0,
    30.0: 86.0, 30.5: 87.0, 31.0: 88.0,
}

# Between two neighbours a whole °F apart sits one half-°F value, a step from each. It is
# nearer one of them in °C, and from that one the step goes nowhere: 69.5 °F is 20.83 °C,
# nearer 21.0 °C (70.0) than 20.5 °C (69.0), so 70.0 less a step stays 70.0 and 69.0 plus a
# step moves to 70.0. Each pair is (the target before, the value one step away that is asked).
NOWHERE = {
    (61.5, 62.0), (62.5, 63.0), (64.5, 64.0), (65.5, 65.0), (66.0, 66.5), (67.0, 67.5),
    (69.0, 68.5), (70.0, 69.5), (70.5, 71.0), (71.5, 72.0), (73.5, 73.0), (74.5, 74.0),
    (75.0, 75.5), (76.0, 76.5), (78.0, 77.5), (79.0, 78.5), (79.5, 80.0), (80.5, 81.0),
    (82.5, 82.0), (83.5, 83.0), (84.0, 84.5), (85.0, 85.5), (87.0, 86.5), (88.0, 87.5),
}

CONTROLS = ("thermostat", "number")


async def _ask(house: House, control: str, value: float) -> None:
    """``value`` is asked of the room's thermostat or its target number, as a step press, a
    typed value and a script all ask it; the room sits at ``value``, so its head stays parked."""
    await set_room(house.hass, SENSORS[0], value)
    if control == "thermostat":
        await house.hass.services.async_call(
            "climate", "set_temperature",
            {"entity_id": house.eid("_primary_thermostat"), "temperature": value}, blocking=True,
        )
    else:
        await _set_target(house.hass, house.eid("_primary_target"), value)
    await house.recompute()


def _shown(house: House) -> tuple[float, float, float]:
    """The room's target as its row, its thermostat and its target number each show it."""
    hass = house.hass
    return (
        house.row()["target"],
        hass.states.get(house.eid("_primary_thermostat")).attributes["temperature"],
        float(hass.states.get(house.eid("_primary_target")).state),
    )


def _held(house: House) -> float:
    """The setpoint the head itself holds, in its own unit."""
    return house.head._attr_native_target_temperature


# -- the audit's case ----------------------------------------------------------------------------


@pytest.mark.parametrize("control", CONTROLS)
@pytest.mark.parametrize(
    ("start", "step", "native", "direct", "moved", "moved_native"),
    [
        (70.0, -0.5, 21.0, 69.0, 69.0, 20.5),
        (66.0, +0.5, 19.0, 67.0, 67.0, 19.5),
        (65.5, -0.5, 18.5, 64.5, 64.5, 18.0),
    ],
    ids=["70_down", "66_up", "65_5_down"],
)
async def test_four_presses_of_a_step_that_goes_nowhere_each_come_back_and_a_direct_request_moves_it(
    hass: HomeAssistant, freezer: Any, control: str, start: float, step: float, native: float,
    direct: float, moved: float, moved_native: float,
) -> None:
    """The audit asked the shown target less the advertised 0.5 °F four times from 70.0 and got
    70.0 each time; a direct request for 69.0 worked. The head already holds the setpoint
    nearest each press, so nothing is sent to it."""
    house = await _house(hass, freezer, head=HalvesHead("h"))
    for suffix, attribute in (("_primary_thermostat", "target_temp_step"), ("_primary_target", "step")):
        assert hass.states.get(house.eid(suffix)).attributes[attribute] == 0.5
    await house.target(start, temp=start)
    assert _shown(house) == (start, start, start)
    assert _held(house) == native
    before = len(house.sent())
    for _ in range(4):
        await _ask(house, control, start + step)
        assert _shown(house) == (start, start, start)
        assert _held(house) == native
    assert _setpoint_writes(house, before) == []
    await _ask(house, control, direct)
    assert _shown(house) == (moved, moved, moved)
    assert _held(house) == moved_native


# -- every one-step request on a CN105 room -----------------------------------------------------


@pytest.mark.parametrize("control", CONTROLS)
async def test_24_of_the_60_one_step_requests_on_a_cn105_room_leave_the_target_where_it_was(
    hass: HomeAssistant, freezer: Any, control: str,
) -> None:
    """From each of the 31 targets the head holds, the target plus and minus the room's step
    is asked (60 requests: the lowest target has no step down and the highest none up). The
    head ends on the setpoint nearest the value asked, the room shows what the head holds, and
    the same value gets the same target whichever side it is asked from, so between two
    neighbours a whole °F apart one of the two steps goes nowhere."""
    house = await _house(hass, freezer, head=HalvesHead("h"))
    number = hass.states.get(house.eid("_primary_target")).attributes
    assert (number["min"], number["max"], number["step"]) == (61.0, 88.0, 0.5)
    targets = list(CN105.values())
    asked_of: dict[float, set[float]] = {}
    nowhere: set[tuple[float, float]] = set()
    requests = 0
    for native, start in CN105.items():
        for asked in (start - 0.5, start + 0.5):
            if not targets[0] <= asked <= targets[-1]:
                continue
            requests += 1
            await house.target(start, temp=start)
            assert _shown(house) == (start, start, start)
            assert _held(house) == native
            await _ask(house, control, asked)
            held = _held(house)
            assert held == min(CN105, key=lambda setpoint: abs(setpoint - (asked - 32) / 1.8))
            target = CN105[held]
            assert _shown(house) == (target, target, target)
            asked_of.setdefault(asked, set()).add(target)
            if target == start:
                nowhere.add((start, asked))
    assert requests == 60
    assert nowhere == NOWHERE
    assert len(nowhere) == 24
    assert all(len(answers) == 1 for answers in asked_of.values())


# -- rooms where every step moves: unchanged ------------------------------------------------------


@pytest.mark.parametrize("control", CONTROLS)
@pytest.mark.parametrize(
    ("head", "low", "high", "step"),
    [
        (lambda: FahrenheitHead("f"), 61.0, 88.0, 0.5),
        (lambda: WholeFahrenheitHead("w"), 61.0, 88.0, 1.0),
        (lambda: WholeShownHead("s"), 61.0, 87.0, 1.0),
    ],
    ids=["f_half", "f_whole", "c_half_shown_whole"],
)
async def test_every_step_on_a_fahrenheit_room_whose_step_is_its_heads_moves_the_target_one_step(
    hass: HomeAssistant, freezer: Any, control: str, head: Any, low: float, high: float, step: float,
) -> None:
    """A head native in °F holds every step its room offers, and a CN105 shown to a whole °F
    keeps whole-°F targets more than one of its own steps apart. Walked from the lowest target
    to the highest and back a step at a time, each request becomes the target and moves the
    head's own setpoint the same way."""
    house = await _house(hass, freezer, head=head())
    number = hass.states.get(house.eid("_primary_target")).attributes
    assert (number["min"], number["max"], number["step"]) == (low, high, step)
    await house.target(low, temp=low)
    assert _shown(house) == (low, low, low)
    steps = round((high - low) / step)
    walk = [low + step * k for k in range(1, steps + 1)] + [high - step * k for k in range(1, steps + 1)]
    target, held = low, _held(house)
    for asked in walk:
        await _ask(house, control, asked)
        assert _shown(house) == (asked, asked, asked)
        assert (_held(house) > held) == (asked > target)
        assert _held(house) != held
        target, held = asked, _held(house)
    assert target == low


@pytest.mark.parametrize("control", CONTROLS)
async def test_every_step_on_a_celsius_room_moves_the_target_and_the_head_one_step(
    hass: HomeAssistant, control: str,
) -> None:
    """In a °C system a CN105 room's step is the head's own 0.5 °C: each of the 60 steps
    between 16.0 and 31.0, up and back down, is the target and the setpoint the head holds."""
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
    assert hass.states.get(thermostat).attributes["target_temp_step"] == 0.5
    await _set_target(hass, number, 16.0)
    await recompute(hass, entry)
    assert head._attr_native_target_temperature == 16.0
    walk = [16.0 + 0.5 * k for k in range(1, 31)] + [31.0 - 0.5 * k for k in range(1, 31)]
    for asked in walk:
        await set_room(hass, SENSORS[0], asked)
        if control == "thermostat":
            await hass.services.async_call(
                "climate", "set_temperature", {"entity_id": thermostat, "temperature": asked}, blocking=True,
            )
        else:
            await _set_target(hass, number, asked)
        await recompute(hass, entry)
        assert float(hass.states.get(number).state) == asked
        assert hass.states.get(thermostat).attributes["temperature"] == asked
        assert head._attr_native_target_temperature == asked
    assert len(walk) == 60
