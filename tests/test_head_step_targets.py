"""A room's target step follows its head's grid, and a target snaps to a setpoint the head holds.

Discussion #166 (a tester's report on 3.24.0b1, and the tester's Dec 1 2026 sweep): in a °F
home a CN105 through ESPHome holds 0.5 °C steps, 0.9 °F apart. On whole-°F targets some of
those steps have no target at all (22.5 °C, shown 72.5 °F), so MXZ wrote a press at the wall
back to the nearest whole °F; and most whole-°F targets are setpoints the head can't hold (a
target of 65 is held at 18.5 °C, shown 65.5; a target of 63 at 17.0 °C, shown 62.5), so the
wall, the head and MXZ showed different numbers. A room whose head holds a grid finer than a
whole °F now takes 0.5 °F targets, and each target snaps to the setpoint its head shows for it.

The heads are ``tests.test_parked_setpoint.ParkedHead`` (a CN105 as ESPHome presents it, shown
to a tenth of a °F), the same head shown to half a °F as the tester's were, and two °F heads on
0.5 °F and whole-°F grids. Every room, head, sensor and value is invented; the sweep values
pinned in ``tests/test_grid.py`` are the tester's published ones, not a result from this suite.
"""

from __future__ import annotations

import math
from typing import Any

import pytest
from homeassistant.const import PRECISION_HALVES, PRECISION_WHOLE, UnitOfTemperature
from homeassistant.core import HomeAssistant

from tests.cloud_heads import SENSORS, set_room
from tests.test_parked_setpoint import HELD, TARGET, House, ParkedHead, _house


class HalvesHead(ParkedHead):
    """A CN105 shown to half a °F, as the tester's heads show it: 18.5 °C reads 65.5 °F."""

    _attr_precision = PRECISION_HALVES


class WholeShownHead(ParkedHead):
    """A CN105 whose setpoint Home Assistant shows to a whole °F, its default in a °F home."""

    _attr_precision = PRECISION_WHOLE


class FahrenheitHead(ParkedHead):
    """A single-setpoint head native in °F, holding setpoints on ``grid`` °F, half up."""

    _attr_native_temperature_unit = UnitOfTemperature.FAHRENHEIT
    _attr_min_temp = 61.0
    _attr_max_temp = 88.0
    grid = 0.5

    def __init__(self, suffix: str, *, setpoint: float = 74.0) -> None:
        super().__init__(suffix, setpoint=setpoint)
        self._attr_target_temperature_step = self.grid

    async def async_set_temperature(self, **kwargs: Any) -> None:
        self.received.append(("set_temperature", dict(kwargs)))
        if (mode := kwargs.get("hvac_mode")) is not None:
            self._attr_hvac_mode = mode
        if (temperature := kwargs.get("temperature")) is not None:
            self._attr_native_target_temperature = (
                math.floor(temperature / self.grid + 0.5) * self.grid
            )
        self.async_write_ha_state()


class WholeFahrenheitHead(FahrenheitHead):
    grid = 1.0


def _setpoint_writes(house: House, since: int = 0) -> list[dict[str, Any]]:
    """Every set_temperature to the room's head after the first ``since`` writes."""
    return [data for service, data in house.sent()[since:] if service == "set_temperature"]


async def _press(house: House, setpoint: float) -> int:
    """A person turns the parked head on at the wall in heat and presses ``setpoint`` (in the
    head's own unit); the adopt hold runs out. Returns how many writes went before the press."""
    before = len(house.sent())
    house.head.person(mode="heat", setpoint=setpoint)
    await house.hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()
    return before


def _number(house: House, suffix: str = "_primary_target") -> Any:
    return house.hass.states.get(house.eid(suffix))


# -- a press at the wall is the setpoint the head holds -----------------------------------------


async def test_a_cn105_press_of_22_5_c_is_adopted_as_72_5_and_not_written_back(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """22.5 °C shows 72.5 °F. On whole °F MXZ adopted 73 and wrote it back (23.0 °C)."""
    house = await _house(hass, freezer)
    before = await _press(house, 22.5)
    assert house.shows() == ("heat", 72.5)
    assert (house.row()["target"], house.row()["target_source"]) == (72.5, "head")
    for _ in range(3):
        await house.recompute()
    assert _setpoint_writes(house, before) == []
    assert house.head._attr_native_target_temperature == 22.5
    # The room reaches it and MXZ parks the head: still nothing sent to move its setpoint.
    await set_room(hass, SENSORS[0], 72.5)
    await house.recompute()
    assert house.shows() == ("off", 72.5)
    assert _setpoint_writes(house, before) == []


async def test_a_half_degree_f_head_press_of_70_5_is_adopted_and_not_written_back(
    hass: HomeAssistant, freezer: Any,
) -> None:
    house = await _house(hass, freezer, head=FahrenheitHead("f"))
    before = await _press(house, 70.5)
    assert house.shows() == ("heat", 70.5)
    assert (house.row()["target"], house.row()["target_source"]) == (70.5, "head")
    for _ in range(3):
        await house.recompute()
    assert _setpoint_writes(house, before) == []


async def test_a_whole_degree_f_head_press_of_71_is_adopted_as_before(
    hass: HomeAssistant, freezer: Any,
) -> None:
    house = await _house(hass, freezer, head=WholeFahrenheitHead("w"))
    before = await _press(house, 71.0)
    assert (house.row()["target"], house.row()["target_source"]) == (71.0, "head")
    for _ in range(3):
        await house.recompute()
    assert _setpoint_writes(house, before) == []


async def test_the_testers_wall_press_from_66_to_65_5_is_adopted_as_65_5(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """The tester's report: 66.0 pressed down to 65.5 at the wall, adopted as 65.0 (step 1)."""
    house = await _house(hass, freezer, head=HalvesHead("h"))
    await house.target(66.0, temp=66.0)
    assert house.shows() == ("off", 66.0)
    before = await _press(house, 18.5)
    # The room sits at 66, past its new target: MXZ parks the head, at the setpoint pressed.
    assert house.shows() == ("off", 65.5)
    assert (house.row()["target"], house.row()["target_source"]) == (65.5, "head")
    assert _setpoint_writes(house, before) == []


# -- a target set in Home Assistant snaps to the setpoint the head shows --------------------------


@pytest.mark.parametrize(("requested", "held", "native"), [(65.0, 65.5, 18.5), (63.0, 62.5, 17.0)])
async def test_a_parked_cn105_target_snaps_and_the_wall_shows_the_same_number(
    hass: HomeAssistant, freezer: Any, requested: float, held: float, native: float,
) -> None:
    """The tester's sweep: a parked write of 65 came back 65.5, and of 63 came back 62.5."""
    house = await _house(hass, freezer, head=HalvesHead("h"))
    before = len(house.sent())
    await house.target(requested, temp=held)
    assert house.row()["target"] == held
    assert float(_number(house).state) == held
    assert _setpoint_writes(house, before) == [{"temperature": held}]
    assert house.shows() == ("off", held)
    assert house.head._attr_native_target_temperature == native
    for _ in range(3):
        await house.recompute()
    assert _setpoint_writes(house, before) == [{"temperature": held}]


async def test_a_running_cn105_is_sent_72_5_holds_22_5_c_and_is_not_sent_it_again(
    hass: HomeAssistant, freezer: Any,
) -> None:
    house = await _house(hass, freezer)
    before = len(house.sent())
    await house.target(72.5, temp=66.0)
    assert house.row()["target"] == 72.5
    assert _setpoint_writes(house, before) == [{"hvac_mode": "heat", "temperature": 72.5}]
    assert house.shows() == ("heat", 72.5)
    assert house.head._attr_native_target_temperature == 22.5
    for _ in range(3):
        await house.recompute()
    assert _setpoint_writes(house, before) == [{"hvac_mode": "heat", "temperature": 72.5}]


# -- what each room's numbers offer --------------------------------------------------------------


@pytest.mark.parametrize(
    ("head", "step"),
    [
        (lambda: ParkedHead("a"), 0.5),
        (lambda: FahrenheitHead("f"), 0.5),
        (lambda: WholeFahrenheitHead("w"), 1),
        (lambda: WholeShownHead("s"), 1),
    ],
    ids=["c_half", "f_half", "f_whole", "c_half_shown_whole"],
)
async def test_a_rooms_target_number_and_thermostat_step_follow_its_head(
    hass: HomeAssistant, freezer: Any, head: Any, step: float,
) -> None:
    house = await _house(hass, freezer, head=head())
    assert _number(house).attributes["step"] == step
    assert hass.states.get(house.eid("_primary_thermostat")).attributes["target_temp_step"] == step
    # The other room's head is a CN105 too: its own step, whatever this one's is.
    assert _number(house, "_secondary_target").attributes["step"] == 0.5


# -- restart ---------------------------------------------------------------------------------------


async def test_a_half_degree_target_restores_on_a_whole_degree_grid_snapped_half_up(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """A head whose grid went from 0.5 °F to 1.0 °F between starts: 72.5 comes back as 73."""
    head = FahrenheitHead("f")
    house = await _house(hass, freezer, head=head)
    await house.target(72.5, temp=72.5)
    assert house.row()["target"] == 72.5
    head._attr_target_temperature_step = 1.0
    await house.reload()
    assert house.row()["target"] == 73.0
    assert float(_number(house).state) == 73.0


@pytest.mark.parametrize(("head", "target"), [(lambda: FahrenheitHead("f"), 72.5), (lambda: ParkedHead("a"), 62.5)])
async def test_a_target_the_head_holds_restores_unchanged(
    hass: HomeAssistant, freezer: Any, head: Any, target: float,
) -> None:
    house = await _house(hass, freezer, head=head())
    await house.target(target, temp=target)
    assert house.row()["target"] == target
    await house.reload()
    assert house.row()["target"] == target
    assert float(_number(house).state) == target


async def test_a_cn105_shown_to_whole_degrees_keeps_a_whole_degree_target_and_sends_it_once(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """Shown to a whole °F, a half degree can't be read back off the head, so its room keeps
    whole °F: 72 is the target and the setpoint sent, once (22.0 °C, shown 72)."""
    house = await _house(hass, freezer, head=WholeShownHead("s"))
    before = len(house.sent())
    await house.target(72.0, temp=66.0)
    assert house.row()["target"] == 72.0
    for _ in range(3):
        await house.recompute()
    assert _setpoint_writes(house, before) == [{"hvac_mode": "heat", "temperature": 72.0}]
    assert house.shows() == ("heat", 72)


async def test_a_whole_degree_target_on_a_whole_degree_head_restores_unchanged(
    hass: HomeAssistant, freezer: Any,
) -> None:
    house = await _house(hass, freezer, head=WholeFahrenheitHead("w"))
    await house.target(TARGET + 1, temp=TARGET + 1)
    await house.reload()
    assert house.row()["target"] == TARGET + 1


# -- a stale sensor still gets a parked write (documented with this change) ---------------------


async def test_a_parked_head_whose_room_sensor_has_no_usable_reading_is_still_sent_the_target(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """A room with no usable reading counts as satisfied, so its parked head is still a parked
    head: a target change reaches it as a parked write, as in any satisfied room."""
    house = await _house(hass, freezer)
    hass.states.async_set(SENSORS[0], "unavailable")
    await hass.async_block_till_done()
    await house.recompute()
    assert house.shows()[0] == "off"
    before = len(house.sent())
    await house.target(66.0)
    assert _setpoint_writes(house, before) == [{"temperature": 66.0}]
    assert house.shows() == ("off", 66.2)
