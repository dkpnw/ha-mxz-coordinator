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
from homeassistant.helpers.entity_component import DATA_INSTANCES
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_system import METRIC_SYSTEM

from custom_components.mxz_coordinator.const import CONF_IDLE_ACTION, IDLE_ACTION_OFF
from custom_components.mxz_coordinator.grid import Grid
from tests.cloud_heads import (
    ESPHOME,
    SENSORS,
    MelcloudHead,
    recompute,
    record,
    register,
    set_room,
    setup_rooms,
    writes,
)
from tests.ha_test import async_fire_time_changed
from tests.restart import stopped
from tests.test_drive import _eid, _set_target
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


@pytest.mark.parametrize(
    ("head", "target", "shown"),
    [
        (lambda: HalvesHead("h"), 65.5, 65.5),
        (lambda: ParkedHead("a"), 72.5, 72.5),
        (lambda: FahrenheitHead("f"), 70.5, 70.5),
        # A whole-°F room shows whole °F, as before.
        (lambda: WholeFahrenheitHead("w"), 71.0, 71),
        (lambda: WholeShownHead("s"), 72.0, 72),
    ],
    ids=["cn105_halves", "cn105_tenths", "f_half", "f_whole", "c_half_shown_whole"],
)
async def test_a_rooms_thermostat_shows_its_target_as_the_room_holds_it(
    hass: HomeAssistant, freezer: Any, head: Any, target: float, shown: float,
) -> None:
    """Home Assistant shows a °F thermostat's setpoints to a whole °F unless it says finer, so
    a room on half-°F steps shows its target to half a °F: 65.5, not 66."""
    house = await _house(hass, freezer, head=head())
    await house.target(target, temp=68.3)
    assert house.row()["target"] == target
    attributes = hass.states.get(house.eid("_primary_thermostat")).attributes
    assert attributes["temperature"] == shown
    step = attributes["target_temp_step"]
    # The room's reading is shown to the same step: 68.3 reads 68.5 on half-°F steps, 68 on whole.
    assert attributes["current_temperature"] == (68.5 if step == 0.5 else 68)


# Half a °F apart, two targets can land on the same 0.5 °C step, so one step up or down at the
# room's thermostat can come back to the target it started from. Worked out by hand, not by
# ``grid.py``: 69.5 °F is 20.83 °C, held at 21.0 °C (69.8, shown 70.0); 66.5 °F is 19.17 °C,
# held at 19.0 °C (66.2, shown 66.0); 65.0 °F is 18.33 °C, held at 18.5 °C (65.3, shown 65.5).
# The presses that do move it: 70.5 °F (21.39 °C) is held at 21.5 °C (70.7, shown 70.5), and
# 69.0 °F (20.56 °C) at 20.5 °C (68.9, shown 69.0).
@pytest.mark.parametrize(
    ("start", "asked", "target"),
    [
        (70.0, 69.5, 70.0),
        (66.0, 66.5, 66.0),
        (65.5, 65.0, 65.5),
        (70.0, 70.5, 70.5),
        (70.0, 69.0, 69.0),
    ],
)
async def test_one_step_at_a_cn105_rooms_thermostat_lands_on_the_setpoint_the_head_holds(
    hass: HomeAssistant, freezer: Any, start: float, asked: float, target: float,
) -> None:
    house = await _house(hass, freezer, head=HalvesHead("h"))
    thermostat = house.eid("_primary_thermostat")
    assert hass.states.get(thermostat).attributes["target_temp_step"] == 0.5
    await house.target(start, temp=start)
    assert house.row()["target"] == start
    await hass.services.async_call(
        "climate", "set_temperature", {"entity_id": thermostat, "temperature": asked}, blocking=True,
    )
    await house.recompute()
    assert house.row()["target"] == target
    assert hass.states.get(thermostat).attributes["temperature"] == target


@pytest.mark.parametrize(
    ("value", "target"), [(21.3, 21.5), (21.25, 21.5), (21.5, 21.5), (21.0, 21.0), (20.7, 20.5)],
)
async def test_a_celsius_target_off_the_half_degree_step_goes_onto_it_half_up(
    hass: HomeAssistant, value: float, target: float,
) -> None:
    """In a °C system every room keeps 0.5 °C steps. A target written off them (an automation)
    goes onto the step half up, as the head rounds, and that is the setpoint the parked head is
    sent; a target on the step is unchanged."""
    hass.config.units = METRIC_SYSTEM
    head, runner = ParkedHead("a"), ParkedHead("b", setpoint=21.0)
    await register(hass, {ESPHOME: [head, runner]})
    # The runner's room is cold, so the house heats; this room sits at its target, satisfied,
    # its head parked off.
    entry = await setup_rooms(
        hass, [(head, {}), (runner, {})], temps=(20.0, 18.0), options={CONF_IDLE_ACTION: IDLE_ACTION_OFF},
    )
    number = _eid(hass, entry, "_primary_target")
    assert hass.states.get(number).attributes["step"] == 0.5
    await _set_target(hass, number, 20.0)
    await recompute(hass, entry)
    assert hass.states.get(head.entity_id).state == "off"
    calls = record(hass)
    await _set_target(hass, number, value)
    await set_room(hass, SENSORS[0], value)
    await recompute(hass, entry)
    assert float(hass.states.get(number).state) == target
    sent = [data.get("temperature") for service, data in writes(calls, head.entity_id) if service == "set_temperature"]
    assert sent == [target]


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


async def _start_before_the_head_loads(house: House, monkeypatch: pytest.MonkeyPatch, *, crash: bool) -> None:
    """Home Assistant restarts, and MXZ starts before the head's integration has loaded: the
    head has no entity yet, and its state is the ``unavailable`` Home Assistant restores for it.
    Then the head loads. After a clean stop the target number's restore record is the newest and
    brings the target back; after a crash the room state store resumes it."""
    hass, head = house.hass, house.head
    component = hass.data[DATA_INSTANCES]["climate"]
    original = component.get_entity
    # The store's write has reached the disk; only one still on its way is lost to a crash.
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    async with stopped(hass, house.entry, crash=crash):
        monkeypatch.setattr(component, "get_entity", lambda eid: None if eid == head.entity_id else original(eid))
        hass.states.async_set(head.entity_id, "unavailable", {"restored": True})
    monkeypatch.setattr(component, "get_entity", original)
    head.async_write_ha_state()
    await hass.async_block_till_done()
    for _ in range(3):
        await house.recompute()


@pytest.mark.parametrize("crash", [False, True], ids=["restart", "crash"])
@pytest.mark.parametrize(
    ("head", "target", "native"),
    [
        (lambda: HalvesHead("h"), 65.5, 18.5),
        (lambda: HalvesHead("h"), 64.5, 18.0),
        (lambda: ParkedHead("a"), 72.5, 22.5),
        (lambda: HalvesHead("h"), 62.5, 17.0),
        (lambda: FahrenheitHead("f"), 70.5, 70.5),
    ],
    ids=["cn105_65_5", "cn105_64_5", "cn105_72_5", "cn105_62_5", "f_half_70_5"],
)
async def test_a_held_half_degree_target_is_kept_when_the_head_loads_after_mxz(
    hass: HomeAssistant, freezer: Any, monkeypatch: pytest.MonkeyPatch,
    head: Any, target: float, native: float, crash: bool,
) -> None:
    """Before the head loads its grid can't be read, so there is no step to snap a stored target
    to. The target stays as stored, and the head keeps the setpoint it holds: a whole-°F snap
    would have turned 65.5 into 66 and moved the head from 18.5 °C to 19.0 °C."""
    house = await _house(hass, freezer, head=head())
    await house.target(target, temp=target)
    assert house.row()["target"] == target
    assert house.head._attr_native_target_temperature == native
    await _start_before_the_head_loads(house, monkeypatch, crash=crash)
    assert house.row()["target"] == target
    assert float(_number(house).state) == target
    assert house.head._attr_native_target_temperature == native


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


# -- review round 2: a head that loads after MXZ; a head's lowest and highest setpoints ---------


async def _stored_by_an_earlier_version(
    house: House, monkeypatch: pytest.MonkeyPatch, target: float, native: float,
) -> None:
    """The room's stored target is ``target``, as a release before the snap kept it (it left a
    target where it was set), and the head holds ``native`` for it."""
    with monkeypatch.context() as patch:
        patch.setattr(Grid, "holdable", lambda self, value: value)
        await house.target(target, temp=target)
    assert house.row()["target"] == target
    assert house.head._attr_native_target_temperature == native


@pytest.mark.parametrize("crash", [False, True], ids=["restart", "crash"])
@pytest.mark.parametrize(
    ("stored", "held", "native"),
    [(65.0, 65.5, 18.5), (63.0, 62.5, 17.0), (64.0, 64.5, 18.0), (62.0, 61.5, 16.5)],
    ids=["65", "63", "64", "62"],
)
async def test_a_stored_target_off_the_heads_grid_snaps_once_a_late_head_loads(
    hass: HomeAssistant, freezer: Any, monkeypatch: pytest.MonkeyPatch,
    stored: float, held: float, native: float, crash: bool,
) -> None:
    """Before the head loads its grid can't be read, so the stored target is kept. Once the
    head loads, the target snaps to the setpoint the head shows for it, as a set does, and the
    head isn't moved: the wall, the head and MXZ show one number."""
    house = await _house(hass, freezer, head=HalvesHead("h"))
    await _stored_by_an_earlier_version(house, monkeypatch, stored, native)
    before = len(house.sent())
    await _start_before_the_head_loads(house, monkeypatch, crash=crash)
    assert house.row()["target"] == held
    assert float(_number(house).state) == held
    assert house.shows() == ("off", held)
    assert house.head._attr_native_target_temperature == native
    assert _setpoint_writes(house, before) == []
    # The snapped target is what the next start restores.
    await house.reload()
    assert house.row()["target"] == held
    assert float(_number(house).state) == held


async def test_a_stored_target_off_the_heads_grid_snaps_at_a_normal_start(
    hass: HomeAssistant, freezer: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The same stored 65 with the head loaded first: it snaps at the start (an oracle for the
    late-head case above)."""
    house = await _house(hass, freezer, head=HalvesHead("h"))
    await _stored_by_an_earlier_version(house, monkeypatch, 65.0, 18.5)
    before = len(house.sent())
    await house.reload()
    assert house.row()["target"] == 65.5
    assert float(_number(house).state) == 65.5
    assert _setpoint_writes(house, before) == []


@pytest.mark.parametrize("crash", [False, True], ids=["restart", "crash"])
@pytest.mark.parametrize(
    ("head", "target", "step", "bounds"),
    [
        # 16 °C to 31 °C: 61.0 (16.0 °C) to 88.0 (31.0 °C, sent held into the band as 87.5).
        (lambda: HalvesHead("h"), 65.5, 0.5, (61.0, 88.0)),
        (lambda: FahrenheitHead("f"), 70.5, 0.5, (61.0, 88.0)),
    ],
    ids=["cn105", "f_half"],
)
async def test_a_rooms_target_number_shows_its_heads_step_once_a_late_head_loads(
    hass: HomeAssistant, freezer: Any, monkeypatch: pytest.MonkeyPatch,
    head: Any, target: float, step: float, bounds: tuple[float, float], crash: bool,
) -> None:
    house = await _house(hass, freezer, head=head())
    await house.target(target, temp=target)
    await _start_before_the_head_loads(house, monkeypatch, crash=crash)
    await house.later(3600)
    attributes = _number(house).attributes
    assert (attributes["step"], attributes["min"], attributes["max"]) == (step, *bounds)
    thermostat = hass.states.get(house.eid("_primary_thermostat")).attributes
    assert thermostat["target_temp_step"] == step
    assert float(_number(house).state) == target


async def test_a_whole_degree_rooms_target_number_is_left_as_it_was_when_a_late_head_loads(
    hass: HomeAssistant, freezer: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A whole-°F room's step doesn't change when its head loads, and its number isn't redrawn
    for it: its bounds refresh on its next state write, as before."""
    house = await _house(hass, freezer, head=WholeFahrenheitHead("w"))
    await house.target(TARGET + 1, temp=TARGET + 1)
    await _start_before_the_head_loads(house, monkeypatch, crash=False)
    attributes = _number(house).attributes
    assert (attributes["step"], attributes["min"], attributes["max"]) == (1.0, 59.0, 88.0)
    assert float(_number(house).state) == TARGET + 1


def _edge_head(low: float, high: float) -> HalvesHead:
    """A CN105 shown to half a °F whose setpoints run from ``low`` to ``high`` °C."""
    head = HalvesHead("e")
    head._attr_min_temp, head._attr_max_temp = low, high
    return head


@pytest.mark.parametrize(
    ("low", "high", "press", "shown"),
    [
        (17.0, 31.0, 17.0, 62.5),
        (16.5, 31.0, 16.5, 61.5),
        (16.0, 26.0, 26.0, 79.0),
        (16.0, 31.0, 31.0, 88.0),
    ],
    ids=["lowest_17", "lowest_16_5", "highest_26", "highest_31"],
)
async def test_a_press_to_a_cn105s_lowest_or_highest_setpoint_is_kept(
    hass: HomeAssistant, freezer: Any, low: float, high: float, press: float, shown: float,
) -> None:
    """On whole °F a press to 17.0 °C was adopted as 63, which also latches 17.0 °C. The head's
    own end setpoints have a target: the shown value, sent held into the band the head accepts.
    The room sits warmer than the lowest targets, so MXZ turns those heads to cool: the setpoint
    it sends with that (63.0 for 62.5, 62.0 for 61.5) latches the pressed setpoint."""
    house = await _house(hass, freezer, head=_edge_head(low, high))
    before = await _press(house, press)
    for _ in range(3):
        await house.recompute()
    assert house.row()["target"] == shown
    assert house.head._attr_native_target_temperature == press
    assert house.shows()[1] == shown
    latched = {math.floor((w["temperature"] - 32) / 1.8 / 0.5 + 0.5) * 0.5 for w in _setpoint_writes(house, before)}
    assert latched <= {press}


# -- review round 3: the head loads between the store's resume and the target number -----------


async def _head_loads_between_resume_and_number(
    house: House, monkeypatch: pytest.MonkeyPatch, *, crash: bool,
) -> None:
    """Home Assistant restarts. MXZ's room state store resumes the room's target while the head
    has no entity yet (its integration hasn't loaded), and the head's entity arrives before the
    room's target number is added; then the head writes its state. After a clean stop the
    number's restore record is newer than the store and brings the target back; after a crash
    the store's resumed target is the one the number takes."""
    from custom_components.mxz_coordinator import number as number_module

    hass, head = house.hass, house.head
    component = hass.data[DATA_INSTANCES]["climate"]
    original = component.get_entity
    added = number_module.MXZTargetNumber.async_added_to_hass

    async def head_loads_first(self: Any) -> None:
        if self.entity_id == house.eid("_primary_target"):
            monkeypatch.setattr(component, "get_entity", original)
        await added(self)

    # The store's write has reached the disk; only one still on its way is lost to a crash.
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    async with stopped(hass, house.entry, crash=crash):
        monkeypatch.setattr(component, "get_entity", lambda eid: None if eid == head.entity_id else original(eid))
        monkeypatch.setattr(number_module.MXZTargetNumber, "async_added_to_hass", head_loads_first)
        hass.states.async_set(head.entity_id, "unavailable", {"restored": True})
    monkeypatch.setattr(component, "get_entity", original)
    head.async_write_ha_state()
    await hass.async_block_till_done()
    for _ in range(3):
        await house.recompute()


@pytest.mark.parametrize("crash", [False, True], ids=["restart", "crash"])
@pytest.mark.parametrize(
    ("stored", "held", "native"),
    [(65.0, 65.5, 18.5), (63.0, 62.5, 17.0)],
    ids=["65", "63"],
)
async def test_a_stored_target_off_the_heads_grid_snaps_when_the_head_loads_between_resume_and_number(
    hass: HomeAssistant, freezer: Any, monkeypatch: pytest.MonkeyPatch,
    stored: float, held: float, native: float, crash: bool,
) -> None:
    """The store resumes the target before the head can be read, so it keeps it as stored; the
    head can be read by the time the target number is added, so the number snaps it, as it does
    a target from its own restore record. The head isn't moved, and the snapped target is what
    the next start restores."""
    house = await _house(hass, freezer, head=HalvesHead("h"))
    await _stored_by_an_earlier_version(house, monkeypatch, stored, native)
    before = len(house.sent())
    await _head_loads_between_resume_and_number(house, monkeypatch, crash=crash)
    await house.later(3600)
    assert house.row()["target"] == held
    assert float(_number(house).state) == held
    assert _number(house).attributes["step"] == 0.5
    assert house.shows() == ("off", held)
    assert house.head._attr_native_target_temperature == native
    assert _setpoint_writes(house, before) == []
    await house.reload()
    assert house.row()["target"] == held
    assert float(_number(house).state) == held


@pytest.mark.parametrize("crash", [False, True], ids=["restart", "crash"])
async def test_a_held_target_is_unchanged_when_the_head_loads_between_resume_and_number(
    hass: HomeAssistant, freezer: Any, monkeypatch: pytest.MonkeyPatch, crash: bool,
) -> None:
    """A stored target the head already holds comes back as it was in the same start order."""
    house = await _house(hass, freezer, head=HalvesHead("h"))
    await house.target(64.5, temp=64.5)
    assert house.head._attr_native_target_temperature == 18.0
    before = len(house.sent())
    await _head_loads_between_resume_and_number(house, monkeypatch, crash=crash)
    assert house.row()["target"] == 64.5
    assert float(_number(house).state) == 64.5
    assert house.head._attr_native_target_temperature == 18.0
    assert _setpoint_writes(house, before) == []


# -- review round 3, owner decisions: the clamp at a late head, off-step bounds, cloud heads ------


class WideWholeFahrenheitHead(WholeFahrenheitHead):
    """A whole-°F head whose setpoints run past MXZ's Lowest and Highest setpoint."""

    _attr_min_temp = 50.0
    _attr_max_temp = 95.0


@pytest.mark.parametrize("crash", [False, True], ids=["restart", "crash"])
async def test_a_stored_target_past_a_late_heads_band_goes_to_its_end_and_can_turn_it_to_cool(
    hass: HomeAssistant, freezer: Any, monkeypatch: pytest.MonkeyPatch, crash: bool,
) -> None:
    """A whole-°F room stores 86 while its head reaches 88. Between starts the head's top
    becomes 80, and the head loads after MXZ. Once it can be read, the target goes to the top
    the head takes, 80, as at a normal start. The room sits at 86, above 80, so it now calls for
    cool and its head, parked off, turns to cool at 80."""
    house = await _house(hass, freezer, head=WholeFahrenheitHead("w"))
    await house.target(86.0, temp=86.0)
    assert house.row()["target"] == 86.0
    assert house.shows() == ("off", 86.0)
    house.head._attr_max_temp = 80.0
    await _start_before_the_head_loads(house, monkeypatch, crash=crash)
    await house.later(3600)
    assert house.row()["target"] == 80.0
    assert float(_number(house).state) == 80.0
    assert _number(house).attributes["max"] == 80.0
    assert house.coord.data.room("primary").demand == "cool"
    assert house.shows() == ("cool", 80.0)


@pytest.mark.parametrize(
    ("units", "head", "lowest", "highest", "bounds"),
    [
        ("us_customary", lambda: WideWholeFahrenheitHead("w"), 59.5, 78.5, (60.0, 78.0)),
        ("metric", lambda: ParkedHead("c", setpoint=21.0), 16.3, 30.7, (16.5, 30.5)),
    ],
    ids=["whole_f", "celsius"],
)
async def test_a_lowest_or_highest_setpoint_off_the_rooms_step_bounds_the_target_on_the_step(
    hass: HomeAssistant, units: str, head: Any, lowest: float, highest: float,
    bounds: tuple[float, float],
) -> None:
    """Configure takes a Lowest or Highest setpoint off the room's step. The room's lowest and
    highest targets are then the steps just inside it: 59.5 / 78.5 °F give 60 / 78 on a
    whole-°F room, and 16.3 / 30.7 °C give 16.5 / 30.5 in a °C system."""
    from tests.flow_pages import save_options

    await hass.config.async_update(unit_system=units)
    room, runner = head(), ParkedHead("b", setpoint=21.0)
    await register(hass, {ESPHOME: [room, runner]})
    entry = await setup_rooms(hass, [(room, {}), (runner, {})])
    result = await save_options(hass, entry, {"clamp_min": lowest, "clamp_max": highest})
    assert result["type"] == "create_entry", result
    await hass.async_block_till_done()
    assert (entry.options["clamp_min"], entry.options["clamp_max"]) == (lowest, highest)
    number = hass.states.get(_eid(hass, entry, "_primary_target"))
    assert (number.attributes["min"], number.attributes["max"]) == bounds
    thermostat = hass.states.get(_eid(hass, entry, "_primary_thermostat"))
    assert (thermostat.attributes["min_temp"], thermostat.attributes["max_temp"]) == bounds
    # A target past either end lands on that end.
    await _set_target(hass, _eid(hass, entry, "_primary_target"), bounds[1])
    await recompute(hass, entry)
    assert entry.runtime_data.zones[0].target == bounds[1]


class HalvesCloudHead(MelcloudHead):
    """A cloud-type head on a 0.5 °C grid that shows its setpoint to half a °F and reports at
    once; the device holds what it is sent on its own grid, half up."""

    delayed = False

    def __init__(self, suffix: str, *, precision: float) -> None:
        super().__init__(suffix, mode="heat")
        self._attr_precision = precision

    async def async_set_temperature(self, **kwargs: Any) -> None:
        if (value := kwargs.get("temperature")) is not None:
            kwargs = {**kwargs, "temperature": math.floor(value / 0.5 + 0.5) * 0.5}
        await super().async_set_temperature(**kwargs)


# A cloud head is driven past the target by its drive offset (2 °F) while it runs. Worked out by
# hand: a target of 62.5 is driven at 64.5 °F, 18.06 °C, held at 18.0 °C (sent as 64.4 °F); a
# target of 63 would have been driven at 65 °F, 18.33 °C, held at 18.5 °C (65.3 °F). Shown to a
# whole °F, the same head keeps whole-°F targets: 63 stays 63, driven at 18.5 °C.
@pytest.mark.parametrize(
    ("precision", "step", "target", "sent", "native"),
    [(PRECISION_HALVES, 0.5, 62.5, 64.4, 18.0), (PRECISION_WHOLE, 1, 63.0, 65.3, 18.5)],
    ids=["shown_to_halves", "shown_to_whole"],
)
async def test_a_cloud_head_on_a_half_degree_c_grid_shown_to_halves_makes_a_half_degree_room(
    hass: HomeAssistant, precision: float, step: float, target: float, sent: float, native: float,
) -> None:
    """A target of 63 on that room becomes 62.5, and the setpoint the head is driven at moves
    one native step, to 18.0 °C, sent once and not again."""
    from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

    from custom_components.mxz_coordinator.const import HEAD_TYPE_CLOUD, ZONE_HEAD_TYPE
    from tests.cloud_heads import MELCLOUD, past_startup, past_window, row

    hass.config.units = US_CUSTOMARY_SYSTEM
    heads = [HalvesCloudHead("a", precision=precision), HalvesCloudHead("b", precision=precision)]
    await register(hass, {MELCLOUD: heads})
    cloud = {ZONE_HEAD_TYPE: HEAD_TYPE_CLOUD}
    entry = await setup_rooms(hass, [(heads[0], cloud), (heads[1], cloud)])
    calls = record(hass)
    for sensor in SENSORS[:2]:
        await set_room(hass, sensor, 55)
    await past_startup(hass, entry)
    number = _eid(hass, entry, "_primary_target")
    assert hass.states.get(number).attributes["step"] == step
    before = len(writes(calls, heads[0].entity_id))
    await _set_target(hass, number, 63.0)
    for _ in range(6):
        past_window(entry, heads[0].entity_id)
        await recompute(hass, entry)
        heads[0].poll()
        await hass.async_block_till_done()
    assert row(hass, entry, 0)["target"] == target
    assert float(hass.states.get(number).state) == target
    sets = [data for service, data in writes(calls, heads[0].entity_id)[before:] if service == "set_temperature"]
    assert sets == [{"temperature": sent}]
    assert heads[0].device["temperature"] == native


@pytest.mark.parametrize(
    ("head_cls", "mode", "reading", "command", "native", "moved", "shown_moved"),
    [
        # Stop 63 °F. A whole-°F room sends 64, held as 18.0 °C and shown 64; 63 would be held
        # as 17.0 °C (62.6 °F), short of the stop. A half-°F room sends 63.5, held as 17.5 °C.
        (WholeShownHead, "heat", 61.9, 64, 18.0, 18.5, 65),
        (HalvesHead, "heat", 61.9, 63.5, 17.5, 18.0, 64.5),
        # Stop 73 °F. 72 is held as 22.0 °C (71.6 °F); 73 would be held as 23.0 °C (73.4 °F).
        (WholeShownHead, "cool", 74.1, 72, 22.0, 21.5, 71),
        (HalvesHead, "cool", 74.1, 72.5, 22.5, 22.0, 71.5),
    ],
)
async def test_away_writes_once_and_puts_back_a_setpoint_moved_at_the_head(
    hass: HomeAssistant, freezer: Any, head_cls: type[ParkedHead], mode: str, reading: float,
    command: float, native: float, moved: float, shown_moved: float,
) -> None:
    house = await _house(
        hass, freezer, head=head_cls("s"),
        options={"eco_heat_min": 62, "eco_cool_max": 74, "eco_drift": 1},
    )
    await house.switch("_eco_idle", True)
    before = len(house.sent())
    await set_room(hass, SENSORS[0], reading)
    await house.recompute()
    for _ in range(3):
        await house.recompute()
    assert house.shows() == (mode, command)
    assert house.head._attr_native_target_temperature == native
    write = {"hvac_mode": mode, "temperature": command}
    assert _setpoint_writes(house, before) == [write]

    # A person moves the head a native step; MXZ puts it back once.
    house.head.person(setpoint=moved)
    await hass.async_block_till_done()
    assert house.shows() == (mode, shown_moved)
    await house.recompute()
    await house.recompute()
    assert _setpoint_writes(house, before) == [write, write]
    assert house.head._attr_native_target_temperature == native


@pytest.mark.parametrize(("mode", "reading", "expected"), [("heat", 49.9, 60), ("cool", 80.1, 78)])
async def test_away_uses_the_whole_step_inside_an_off_step_clamp(
    hass: HomeAssistant, freezer: Any, mode: str, reading: float, expected: float,
) -> None:
    house = await _house(
        hass, freezer, head=WideWholeFahrenheitHead("w"),
        options={"clamp_min": 59.25, "clamp_max": 78.5, "eco_heat_min": 50, "eco_cool_max": 80, "eco_drift": 1},
    )
    await house.switch("_eco_idle", True)
    before = len(house.sent())
    await set_room(hass, SENSORS[0], reading)
    await house.recompute()
    await house.recompute()
    assert house.shows() == (mode, expected)
    assert _setpoint_writes(house, before) == [{"hvac_mode": mode, "temperature": expected}]


@pytest.mark.parametrize(("reading", "offset", "expected", "native"), [
    # Stop 63 °F: the Away setpoint is 64 (see the test above). With no offset the head gets
    # 64 on its 0.5 °C grid, 18.0 °C (64.4 °F); with the default 2 °F offset 66, 19.0 °C.
    (61.9, 0, 64.4, 18.0),
    (61.9, None, 66.2, 19.0),
    # Stop 73 °F: the Away setpoint is 72, 22.0 °C (71.6 °F); less 2 °F, 70, 21.0 °C.
    (74.1, 0, 71.6, 22.0),
    (74.1, None, 69.8, 21.0),
])
async def test_away_cloud_setpoint_takes_the_drive_offset_and_settles(
    hass: HomeAssistant, reading: float, offset: float | None, expected: float, native: float,
) -> None:
    from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

    from custom_components.mxz_coordinator.const import HEAD_TYPE_CLOUD, ZONE_HEAD_TYPE
    from tests.cloud_heads import MELCLOUD, past_startup, past_window

    hass.config.units = US_CUSTOMARY_SYSTEM
    heads = [HalvesCloudHead(suffix, precision=PRECISION_WHOLE) for suffix in ("a", "b")]
    await register(hass, {MELCLOUD: heads})
    # The head shows whole °F, so each echo reads back rounded to the room's step.
    cloud: dict[str, Any] = {ZONE_HEAD_TYPE: HEAD_TYPE_CLOUD}
    if offset is not None:
        cloud["drive_offset"] = offset
    entry = await setup_rooms(
        hass, [(head, cloud) for head in heads],
        options={"eco_heat_min": 62, "eco_cool_max": 74, "eco_drift": 1},
    )
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": _eid(hass, entry, "_eco_idle")}, blocking=True,
    )
    await set_room(hass, SENSORS[0], reading)
    calls = record(hass)
    await past_startup(hass, entry)
    for _ in range(3):
        past_window(entry, heads[0].entity_id)
        await recompute(hass, entry)
        heads[0].poll()
        await hass.async_block_till_done()
    sets = [data for service, data in writes(calls, heads[0].entity_id) if service == "set_temperature"]
    assert sets == [{"temperature": expected}]
    assert heads[0].device["temperature"] == native
