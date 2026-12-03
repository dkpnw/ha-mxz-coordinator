"""Each place a room's own step or snap reaches, seen on a half-°F room (Discussion #166).

A room whose head holds a 0.5 °C grid, shown to half a °F or finer, in a °F system takes
0.5 °F targets, and each target snaps to the setpoint the head shows for it
(``tests/test_head_step_targets.py``). These tests check each place that step and snap are
read, one by one, by what a person sees: the step a number offers, a half-degree Heat to or
Cool to that stays where it was set, a range moved or seeded on half degrees, a target taken
from a head or a range that lands on a setpoint the head holds, and what comes back after a
°F/°C switch. Worked values are by hand, not by ``grid.py``: on a CN105 a target of 65 °F is
18.33 °C, held at 18.5 °C, shown 65.5 °F.

The heads are ``tests.test_parked_setpoint.ParkedHead`` (a CN105 as ESPHome shows it, to a
tenth of a °F), a range head on the same grid, and a range head on a 0.5 °F grid. Every room,
head, sensor and value is invented.
"""

from __future__ import annotations

from typing import Any

import pytest
from homeassistant.const import PRECISION_HALVES, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from custom_components.mxz_coordinator.const import ZONE_DUAL_SETPOINT
from tests.cloud_heads import ESPHOME, SENSORS, register, set_room, setup_rooms
from tests.pin_scenario import room_page_pass
from tests.restart import stopped
from tests.test_drive import MockHead, _eid, _set_target
from tests.test_head_step_targets import (
    HalvesHead,
    _number,
    _press,
    _setpoint_writes,
    _stored_by_an_earlier_version,
)
from tests.test_parked_setpoint import House, ParkedHead, _house


class RangeHalfCelsiusHead(MockHead):
    """A range head on a CN105's grid: °C native, 0.5 °C steps, shown to half a °F."""

    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_target_temperature_step = 0.5
    _attr_precision = PRECISION_HALVES
    _attr_min_temp = 16.0
    _attr_max_temp = 31.0


class RangeHalfFahrenheitHead(MockHead):
    """A range head native in °F on a 0.5 °F grid, shown to half a °F."""

    _attr_target_temperature_step = 0.5
    _attr_precision = PRECISION_HALVES


async def _dual_house(hass: HomeAssistant, freezer: Any, low: float, high: float) -> House:
    """``tests.test_parked_setpoint._house`` with the first room on a dual setpoint, Heat to
    ``low`` and Cool to ``high``."""

    async def _range(house: House) -> None:
        await _set_target(hass, house.eid("_primary_target_high"), high)
        await _set_target(hass, house.eid("_primary_target_low"), low)

    house = await _house(hass, freezer, room={ZONE_DUAL_SETPOINT: True}, before_enable=_range)
    assert _pair(house) == (low, high)
    return house


def _pair(house: House) -> tuple[float | None, float | None]:
    zone = house.coord.zones[0]
    return zone.target_low, zone.target_high


def _shown_pair(house: House) -> tuple[float, float]:
    return (
        float(_number(house, "_primary_target_low").state),
        float(_number(house, "_primary_target_high").state),
    )


# -- a target taken from somewhere else lands on a setpoint the head holds ----------------------


async def test_a_target_snapped_at_a_start_keeps_where_it_came_from(
    hass: HomeAssistant, freezer: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stored 65 from an earlier release comes back as 65.5 from both the room state store
    and the target number's restore record. They agree, so the target keeps where it came from
    (a target set in Home Assistant), as a target that doesn't move keeps it."""
    house = await _house(hass, freezer, head=HalvesHead("h"))
    await _stored_by_an_earlier_version(house, monkeypatch, 65.0, 18.5)
    source = house.row()["target_source"]
    assert source == "home_assistant"
    await house.reload()
    assert house.row()["target"] == 65.5
    assert house.row()["target_source"] == source


async def test_a_disabled_target_number_still_resumes_a_snapped_target(
    hass: HomeAssistant, freezer: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With the room's target number disabled, the room state store alone brings the target
    back at a start: a stored 65 resumes as 65.5, and the head isn't moved."""
    house = await _house(hass, freezer, head=HalvesHead("h"))
    await _stored_by_an_earlier_version(house, monkeypatch, 65.0, 18.5)
    er.async_get(hass).async_update_entity(
        house.eid("_primary_target"), disabled_by=er.RegistryEntryDisabler.USER,
    )
    await hass.async_block_till_done()
    before = len(house.sent())
    async with stopped(hass, house.entry):
        pass
    for _ in range(3):
        await house.recompute()
    assert hass.states.get(house.eid("_primary_target")) is None
    assert house.row()["target"] == 65.5
    assert house.head._attr_native_target_temperature == 18.5
    assert _setpoint_writes(house, before) == []


async def test_a_setpoint_a_head_reports_off_its_own_steps_is_adopted_as_one_it_holds(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """A head on a 0.5 °C grid that reports 18.3 °C (set by something other than its remote)
    shows 64.9 °F. The room adopts 65.5, the target that leaves the head where it is (both
    land on 18.5 °C), and sends nothing back. The room sits at 70, so its head is parked off."""
    house = await _house(hass, freezer)
    before = await _press(house, 18.3)
    assert house.shows()[1] == 64.9
    assert house.head._attr_native_target_temperature == 18.3
    assert (house.row()["target"], house.row()["target_source"]) == (65.5, "head")
    assert _setpoint_writes(house, before) == []


async def test_a_fresh_room_takes_the_heads_range_as_a_target_it_holds(hass: HomeAssistant) -> None:
    """Nothing stored: the room's target starts from its head's setpoint. A range head heating
    between 17.5 °C (63.5 °F) and 19.0 °C (66.2 °F) gives the midpoint 64.85, 65.0 on the room's
    step, which the head holds at 18.5 °C: the target is 65.5."""
    from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

    hass.config.units = US_CUSTOMARY_SYSTEM
    head, runner = RangeHalfCelsiusHead("r"), ParkedHead("b", setpoint=21.0)
    head._attr_hvac_mode = "heat"
    head._attr_native_target_temperature_low = 17.5
    head._attr_native_target_temperature_high = 19.0
    await register(hass, {ESPHOME: [head, runner]})
    entry = await setup_rooms(hass, [(head, {}), (runner, {})], enable=False)
    number = hass.states.get(_eid(hass, entry, "_primary_target"))
    assert number.attributes["step"] == 0.5
    assert float(number.state) == 65.5
    assert entry.runtime_data.zones[0].target == 65.5


# -- a dual-setpoint room's Heat to and Cool to on half degrees ----------------------------------


async def test_heat_to_and_cool_to_offer_the_rooms_half_degree_step(
    hass: HomeAssistant, freezer: Any,
) -> None:
    house = await _dual_house(hass, freezer, 66.0, 74.0)
    assert _number(house, "_primary_target_low").attributes["step"] == 0.5
    assert _number(house, "_primary_target_high").attributes["step"] == 0.5


@pytest.mark.parametrize(
    ("suffix", "value", "pair"),
    [("_primary_target_low", 64.5, (64.5, 74.0)), ("_primary_target_high", 70.5, (66.0, 70.5))],
    ids=["heat_to", "cool_to"],
)
async def test_heat_to_or_cool_to_set_to_a_half_degree_stays_there(
    hass: HomeAssistant, freezer: Any, suffix: str, value: float, pair: tuple[float, float],
) -> None:
    house = await _dual_house(hass, freezer, 66.0, 74.0)
    await house.target(value, suffix=suffix)
    assert _pair(house) == pair
    assert _shown_pair(house) == pair


async def test_a_range_set_at_the_rooms_thermostat_keeps_its_half_degrees(
    hass: HomeAssistant, freezer: Any,
) -> None:
    house = await _dual_house(hass, freezer, 66.0, 74.0)
    await hass.services.async_call(
        "climate", "set_temperature",
        {"entity_id": house.eid("_primary_thermostat"), "target_temp_low": 64.5, "target_temp_high": 67.5},
        blocking=True,
    )
    await house.recompute()
    assert _pair(house) == (64.5, 67.5)
    attributes = hass.states.get(house.eid("_primary_thermostat")).attributes
    assert (attributes["target_temp_low"], attributes["target_temp_high"]) == (64.5, 67.5)


async def test_a_dual_rooms_target_moves_its_range_by_half_degrees(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """The target number of a dual-setpoint room moves its range, keeping its width: from 64
    to 66, a target of 66.5 is 65.5 to 67.5."""
    house = await _dual_house(hass, freezer, 64.0, 66.0)
    await house.target(66.5)
    assert _pair(house) == (65.5, 67.5)
    assert _shown_pair(house) == (65.5, 67.5)


async def test_a_dual_room_adopts_a_head_report_off_its_own_steps_as_a_heat_to_it_holds(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """A dual-setpoint room at Heat to 66, Cool to 74, in heat, its head parked off. The head
    reports 18.3 °C (64.9 °F), off its own steps, turned to heat at the wall. Heat to takes
    65.5, the setpoint the head holds for it (18.5 °C), and nothing is sent back. The room sits
    at 70, past its new Heat to, so its head is parked off again."""
    house = await _dual_house(hass, freezer, 66.0, 74.0)
    before = await _press(house, 18.3)
    assert house.head._attr_native_target_temperature == 18.3
    assert _pair(house) == (65.5, 74.0)
    assert _shown_pair(house) == (65.5, 74.0)
    assert house.row()["target_source"] == "head"
    assert _setpoint_writes(house, before) == []


# -- switching a room to and from a dual setpoint ------------------------------------------------


async def test_a_range_switched_on_in_place_is_seeded_on_half_degrees(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """A target of 65.5 seeds a range at the 2 °F minimum gap around it: 64.5 to 66.5."""
    house = await _house(hass, freezer)
    await house.target(65.5)
    coordinator = house.coord
    result = await room_page_pass(hass, house.entry, 1, {"dual_setpoint": True})
    assert result["type"] == "create_entry", result
    assert house.entry.runtime_data is coordinator  # in place, no reload
    assert _pair(house) == (64.5, 66.5)
    assert _shown_pair(house) == (64.5, 66.5)


# The target a room switched back from a dual setpoint takes: the range's midpoint on the room's
# step (64 to 67 gives 65.5, held at 18.5 °C), then the setpoint the head holds for it (64 to 66
# gives 65.0, which the head holds at 18.5 °C, shown 65.5).
SWITCHED_OFF = pytest.mark.parametrize(
    ("low", "high", "target"), [(64.0, 66.0, 65.5), (64.0, 67.0, 65.5)], ids=["64_66", "64_67"],
)


@SWITCHED_OFF
async def test_a_range_switched_off_in_place_leaves_a_target_the_head_holds(
    hass: HomeAssistant, freezer: Any, low: float, high: float, target: float,
) -> None:
    house = await _dual_house(hass, freezer, low, high)
    coordinator = house.coord
    result = await room_page_pass(hass, house.entry, 1, {"dual_setpoint": False})
    assert result["type"] == "create_entry", result
    assert house.entry.runtime_data is coordinator  # in place, no reload
    await house.recompute()
    assert house.row()["target"] == target
    assert float(_number(house).state) == target


@SWITCHED_OFF
async def test_a_range_switched_off_with_another_change_leaves_a_target_the_head_holds(
    hass: HomeAssistant, freezer: Any, low: float, high: float, target: float,
) -> None:
    """The same switch saved with another change reloads the entry; the options flow hands the
    midpoint to the room's target number."""
    house = await _dual_house(hass, freezer, low, high)
    coordinator = house.coord
    result = await room_page_pass(
        hass, house.entry, 1, {"dual_setpoint": False, "room_cooler_by": 1.5},
    )
    assert result["type"] == "create_entry", result
    assert house.entry.runtime_data is not coordinator  # reloaded
    await house.recompute()
    assert house.row()["target"] == target
    assert float(_number(house).state) == target


# -- a °F/°C switch ------------------------------------------------------------------------------


async def _switch_units(house: House, units: str, temps: tuple[float, float]) -> None:
    """Home Assistant's unit system is switched, live (MXZ reloads); the rooms read ``temps``."""
    await house.hass.config.async_update(unit_system=units)
    await house.hass.async_block_till_done()
    for sensor, value in zip(SENSORS, temps, strict=False):
        await set_room(house.hass, sensor, value)
    await house.recompute()


async def test_a_celsius_target_the_head_holds_comes_back_exactly_after_a_switch_to_fahrenheit(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """17.5 °C is 63.5 °F, which a CN105 holds at 17.5 °C: the target is 63.5 and the head
    stays where it is. On whole °F it would come back as 64, which the head holds at 18.0 °C."""
    house = await _house(hass, freezer)
    await _switch_units(house, "metric", (17.5, 18.0))
    await house.target(17.5)
    assert house.row()["target"] == 17.5
    assert house.head._attr_native_target_temperature == 17.5
    await _switch_units(house, "us_customary", (63.5, 64.4))
    assert house.row()["target"] == 63.5
    assert float(_number(house).state) == 63.5
    assert house.head._attr_native_target_temperature == 17.5


async def test_a_celsius_range_comes_back_on_half_degrees_after_a_switch_to_fahrenheit(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """Heat to 18.0 °C and Cool to 19.0 °C (1 °C apart, the °C minimum gap) come back as 64.5
    and 66.0 on the room's step (64.4 and 66.2 °F). That is narrower than the 2 °F minimum gap,
    so the range is re-centered at it around 65.25: 64.5 to 66.5."""

    house = await _dual_house(hass, freezer, 64.0, 68.0)
    await _switch_units(house, "metric", (18.5, 18.0))
    await house.target(19.0, suffix="_primary_target_high")
    await house.target(18.0, suffix="_primary_target_low")
    assert _pair(house) == (18.0, 19.0)
    await _switch_units(house, "us_customary", (65.3, 64.4))
    assert _pair(house) == (64.5, 66.5)
    assert _shown_pair(house) == (64.5, 66.5)


# -- a floor run's clear line --------------------------------------------------------------------


async def test_a_late_report_of_a_floor_runs_half_degree_clear_line_is_mxzs_own(
    hass: HomeAssistant,
) -> None:
    """P17 on a head with a 0.5 °F grid: a guest room's floor of 56.5 °F gives a clear line of
    59.5 / 61.5, which MXZ sends. The person raises to 64 / 66; a late report of 59.5 / 61.5 is
    MXZ's own clear line, not the person's, so 64 / 66 stays theirs and is on the head at clear."""
    from tests.test_floor import (
        SENSOR_B,
        _person_sets,
        _remote_sets,
        _run,
        _setpoint_commands,
        _setup,
        _theirs,
    )

    f = await _setup(
        hass, hands_off=(False, True), floors=((None, None), (56.5, 90.0)),
        head_cls=RangeHalfFahrenheitHead,
    )
    assert hass.states.get(_eid(hass, f.entry, "_secondary_target")).attributes["step"] == 0.5
    await f.compute()
    await _person_sets(hass, f.b, "heat", 56, 58)
    await f.compute()
    sent = _setpoint_commands(hass, f.b)
    await f.temp(SENSOR_B, 45)
    assert (f.zone(1)["hands_off"], _run(hass, f.b), sent) == (
        "floor", ("heat", 59.5, 61.5), [("heat", 59.5, 61.5)],
    )
    await _remote_sets(hass, f.b, 64, 66)
    await f.compute()
    assert _theirs(f) == ("heat", 64, 66)
    await _remote_sets(hass, f.b, 59.5, 61.5)
    await f.compute()
    assert (_theirs(f), _run(hass, f.b)) == (("heat", 64, 66), ("heat", 64, 66))
    await f.temp(SENSOR_B, 60)  # past the clear line
    assert (_run(hass, f.b), f.zone(1)["hands_off"], sent[1:]) == (
        ("heat", 64, 66), "released", [("heat", 64, 66)],
    )
