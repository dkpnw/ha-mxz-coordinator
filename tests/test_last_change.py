"""The last change in MXZ's control of a room: what was asked, what MXZ did, why, who, when.

The plan sensor's history leaves the room rows out to stay under the Recorder's 16,384-byte
limit, so nobody looking back at yesterday could see why a room's head stopped. Each room's
thermostat, whose history is kept, now shows two small records:

- ``last_request``: the last thing asked of the room (``turned_on``, ``turned_off`` or
  ``target``), who asked if that is known (``person``, ``automation``, ``head``), and when.
- ``last_run_change``: the last thing MXZ did with the room's head (``heat``, ``cool`` or
  ``stopped``), why, and when.

Two records, because they are two facts with two owners: the request path knows who asked, and
the plan knows why a head runs or stops. Neither is stored: after a start both read ``null``
until something changes, and the first plan after a start records nothing, since nothing it
could compare with is known. The plan sensor's rows carry neither.

Every room, head, sensor and value is invented; nothing here is a hardware result.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from typing import Any

import pytest
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import ServiceValidationError

from custom_components.mxz_coordinator.const import MODE_COOL, MODE_HEAT
from custom_components.mxz_coordinator.last_change import ChangeLog
from custom_components.mxz_coordinator.planner import RoomDecision, stopped_because
from tests.left_on import COLD, LEAVE, TARGET, House, house
from tests.never_off_house import _person
from tests.test_leave_alone_plan import LIMITS, SHARED, room

KEYS = ("last_request", "last_run_change")


# -- why a room stopped (pure) ---------------------------------------------------------------
RESTING = RoomDecision("neutral", "satisfied", "neutral", "satisfied", None)
STILL_WANTS_HEAT = RoomDecision("heat", MODE_HEAT, "heat", MODE_HEAT, None)


def _why(given: Any = None, shared: Any = SHARED, decided: RoomDecision = RESTING, ran: str = MODE_HEAT) -> str:
    return stopped_because(given or room(), shared, decided, ran=ran)


def test_a_room_with_no_call_left_stopped_at_its_target() -> None:
    assert _why() == "at_target"


@pytest.mark.parametrize(
    ("given", "shared", "decided", "why"),
    [
        (room(), replace(SHARED, drives=False), RESTING, "not_driving"),
        (room(enabled=False), SHARED, RESTING, "disabled"),
        (room(paused=True), SHARED, RESTING, "paused"),
        (room(sensor_ok=False), SHARED, RESTING, "no_reading"),
        (room(dry=True), SHARED, RESTING, "dry"),
        (room(), SHARED, STILL_WANTS_HEAT, "other_mode"),
        (room(), replace(SHARED, limits=replace(LIMITS, eco=True)), RESTING, "eco"),
        (room(), replace(SHARED, limits=replace(LIMITS, heat_lockout=True)), RESTING, "lockout"),
    ],
)
def test_each_reason_a_room_stops_for(given: Any, shared: Any, decided: RoomDecision, why: str) -> None:
    assert _why(given, shared, decided) == why


def test_a_lockout_of_the_other_mode_is_not_why_a_heat_run_stopped() -> None:
    cool_locked = replace(SHARED, limits=replace(LIMITS, cool_lockout=True))
    assert _why(shared=cool_locked, ran=MODE_HEAT) == "at_target"
    assert _why(shared=cool_locked, ran=MODE_COOL) == "lockout"


def test_the_first_reason_found_is_given() -> None:
    """The heads not being driven comes before the room's own state, and the room being off
    before anything about its reading."""
    off_and_blind = room(enabled=False, sensor_ok=False, paused=True)
    assert _why(off_and_blind) == "disabled"
    assert _why(off_and_blind, replace(SHARED, drives=False)) == "not_driving"


# -- the two records (pure) ------------------------------------------------------------------
def _stopped(why: str, ran: str = MODE_COOL) -> Any:
    """A stop for ``why``, which must be asked with the mode the room ran in."""

    def because(mode: str) -> str:
        assert mode == ran
        return why

    return because


def _never(ran: str) -> str:
    raise AssertionError("a stop's reason was asked for with no stop")


def test_the_first_plan_after_a_start_records_nothing() -> None:
    log = ChangeLog()
    assert log.attributes("a") == dict.fromkeys(KEYS)
    log.ran("a", MODE_HEAT, 100.0, floor=False, stopped=_never)
    assert log.attributes("a") == dict.fromkeys(KEYS)
    log.ran("a", MODE_HEAT, 160.0, floor=False, stopped=_never)  # still running: no change
    assert log.attributes("a") == dict.fromkeys(KEYS)


def test_a_start_a_stop_and_a_change_of_mode_are_each_recorded_once() -> None:
    log = ChangeLog()
    log.ran("a", None, 0.0, floor=False, stopped=_never)
    log.ran("a", MODE_HEAT, 60.0, floor=False, stopped=_never)
    assert log.attributes("a")["last_run_change"] == {
        "change": "heat", "reason": "call", "at": "1970-01-01T00:01:00+00:00",
    }
    log.ran("a", MODE_HEAT, 90.0, floor=False, stopped=_never)
    assert log.attributes("a")["last_run_change"]["at"] == "1970-01-01T00:01:00+00:00"
    log.ran("a", MODE_COOL, 120.0, floor=False, stopped=_never)
    assert log.attributes("a")["last_run_change"] == {
        "change": "cool", "reason": "call", "at": "1970-01-01T00:02:00+00:00",
    }
    log.ran("a", None, 180.0, floor=False, stopped=_stopped("paused"))
    assert log.attributes("a")["last_run_change"] == {
        "change": "stopped", "reason": "paused", "at": "1970-01-01T00:03:00+00:00",
    }
    log.ran("a", None, 240.0, floor=False, stopped=_never)  # still stopped: not asked again
    assert log.attributes("a")["last_run_change"]["at"] == "1970-01-01T00:03:00+00:00"
    assert log.attributes("a")["last_request"] is None


def test_a_floor_run_says_so_and_each_room_has_its_own_records() -> None:
    log = ChangeLog()
    for slug in ("a", "b"):
        log.ran(slug, None, 0.0, floor=False, stopped=_never)
    log.ran("a", MODE_HEAT, 60.0, floor=True, stopped=_never)
    log.requested("b", "turned_off", "person", 61.0)
    assert log.attributes("a") == {
        "last_request": None,
        "last_run_change": {"change": "heat", "reason": "floor", "at": "1970-01-01T00:01:00+00:00"},
    }
    assert log.attributes("b") == {
        "last_request": {"change": "turned_off", "by": "person", "at": "1970-01-01T00:01:01+00:00"},
        "last_run_change": None,
    }


# -- on the room's thermostat ----------------------------------------------------------------
def _shown(home: House, index: int = 0) -> dict[str, Any]:
    slug = ("primary", "secondary")[index]
    attributes = home.hass.states.get(home.eid(f"_{slug}_thermostat")).attributes
    return {key: attributes[key] for key in KEYS}


def _when(record: dict[str, Any]) -> datetime:
    return datetime.fromisoformat(record["at"])


# The house is set up by turning each room on with a bare service call, which is itself a
# request by nobody Home Assistant can name. It is what every room has on record at first.
SET_UP = {"change": "turned_on", "by": None}


def _request(home: House, index: int = 0) -> dict[str, Any]:
    """The room's last request without its time."""
    asked = _shown(home, index)["last_request"]
    return {key: asked[key] for key in ("change", "by")}


async def _thermostat(home: House, service: str, context: Context | None = None, **data: Any) -> None:
    await home.hass.services.async_call(
        "climate", service, {"entity_id": home.eid("_primary_thermostat"), **data}, blocking=True, context=context,
    )
    await home.hass.async_block_till_done()


async def test_a_run_and_its_end_show_on_the_thermostat(hass: HomeAssistant, freezer: Any) -> None:
    """No run change is on record at first. The room gets cold and MXZ starts its head: heat,
    for the room's call. It reaches its target: stopped, at target, later. Nobody asked for
    anything meanwhile, the other room's head did nothing, and the plan sensor's rows carry
    none of it."""
    home = await house(hass, freezer, rooms=({}, {}))
    asked = _shown(home)["last_request"]
    assert (_request(home), _shown(home)["last_run_change"]) == (SET_UP, None)
    await home.room(0, COLD)
    started = _shown(home)["last_run_change"]
    assert (started["change"], started["reason"]) == ("heat", "call")
    await home.later(600)
    await home.room(0, TARGET)
    stopped = _shown(home)["last_run_change"]
    assert (stopped["change"], stopped["reason"]) == ("stopped", "at_target")
    assert (_when(stopped) - _when(started)).total_seconds() == pytest.approx(600, abs=2)
    assert _shown(home)["last_request"] == asked
    assert _shown(home, 1)["last_run_change"] is None
    assert not set(KEYS) & set(home.row())


async def test_a_person_turning_the_room_off_is_on_record_with_the_stop(hass: HomeAssistant, freezer: Any) -> None:
    """A signed-in person turns a running room off on its thermostat. The request says who and
    the run change says why the head stopped, and neither hides the other."""
    home = await house(hass, freezer, rooms=({}, {}))
    await home.room(0, COLD)
    await _thermostat(home, "set_hvac_mode", await _person(hass), hvac_mode="off")
    await home.recompute()
    shown = _shown(home)
    assert (shown["last_request"]["change"], shown["last_request"]["by"]) == ("turned_off", "person")
    assert (shown["last_run_change"]["change"], shown["last_run_change"]["reason"]) == ("stopped", "disabled")
    await _thermostat(home, "turn_on", await _person(hass))
    await home.recompute()
    shown = _shown(home)
    assert (shown["last_request"]["change"], shown["last_request"]["by"]) == ("turned_on", "person")
    assert (shown["last_run_change"]["change"], shown["last_run_change"]["reason"]) == ("heat", "call")


async def test_who_asked_is_said_only_when_home_assistant_knows(hass: HomeAssistant, freezer: Any) -> None:
    """A call an automation makes for a change that set it off carries that change as its
    parent: ``automation``. A call with neither a user nor a parent (a time-triggered
    automation, Apple Home, a bare service call) could be anyone's: ``null``, never a guess.
    The target number and the enable switch record the same way as the thermostat."""
    home = await house(hass, freezer, rooms=({}, {}))
    await _thermostat(home, "set_temperature", Context(parent_id=Context().id), temperature=TARGET + 1)
    assert _request(home) == {"change": "target", "by": "automation"}
    await _thermostat(home, "set_temperature", temperature=TARGET + 2)
    assert _request(home) == {"change": "target", "by": None}
    await hass.services.async_call(
        "number", "set_value", {"entity_id": home.eid("_primary_target"), "value": TARGET},
        blocking=True, context=await _person(hass),
    )
    await hass.async_block_till_done()
    assert _request(home) == {"change": "target", "by": "person"}
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": home.eid("_primary_enable")},
        blocking=True, context=Context(parent_id=Context().id),
    )
    await hass.async_block_till_done()
    assert _request(home) == {"change": "turned_off", "by": "automation"}
    assert _request(home, 1) == SET_UP  # the other room's record is its own


async def test_a_mode_and_a_temperature_asked_together_are_one_request(hass: HomeAssistant, freezer: Any) -> None:
    """Turning a room on with a new temperature in one call is recorded as the turn-on."""
    home = await house(hass, freezer, rooms=({}, {}))
    await _thermostat(home, "turn_off")
    assert _request(home) == {"change": "turned_off", "by": None}
    await _thermostat(home, "set_temperature", await _person(hass), hvac_mode="heat_cool", temperature=TARGET + 1)
    assert _request(home) == {"change": "turned_on", "by": "person"}


async def test_a_refused_request_and_one_that_changes_nothing_leave_no_record(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """The record stays the one from setup, time and all: a person's refused temperature, their
    turn-on of a room already on, and the target it already has, each change nothing."""
    home = await house(hass, freezer, rooms=({}, {}))
    before = _shown(home)["last_request"]
    await home.later(60)
    with pytest.raises(ServiceValidationError):
        await _thermostat(home, "set_temperature", await _person(hass), temperature=500)
    assert _shown(home)["last_request"] == before
    await _thermostat(home, "turn_on", await _person(hass))  # already on
    assert _shown(home)["last_request"] == before
    await _thermostat(home, "set_temperature", await _person(hass), temperature=TARGET)  # already there
    assert _shown(home)["last_request"] == before


async def test_off_at_the_heads_own_remote_is_recorded_as_the_head(hass: HomeAssistant, freezer: Any) -> None:
    """Accept changes made at the head is on by default: a running head turned off at its
    remote turns the room off. Nobody called Home Assistant, and the record says the head."""
    home = await house(hass, freezer, rooms=({}, {}))
    await home.room(0, COLD)
    head = home.heads[0]
    head._attr_hvac_mode = "off"
    head.async_write_ha_state()
    await hass.async_block_till_done()
    await home.later(30)
    assert hass.states.get(home.eid("_primary_enable")).state == "off"
    assert _request(home) == {"change": "turned_off", "by": "head"}
    assert _shown(home)["last_run_change"]["change"] == "stopped"


async def test_the_coordinator_switch_going_off_is_why_every_running_room_stopped(
    hass: HomeAssistant, freezer: Any,
) -> None:
    home = await house(hass, freezer, rooms=({}, {}))
    await home.room(0, COLD)
    await home.switch("_coordinator_enable", False)
    await home.recompute()
    stopped = _shown(home)["last_run_change"]
    assert (stopped["change"], stopped["reason"]) == ("stopped", "not_driving")
    assert _shown(home, 1)["last_run_change"] is None  # it was not running: nothing changed for it


async def test_a_room_left_on_at_its_target_is_on_record_as_stopped(hass: HomeAssistant, freezer: Any) -> None:
    """The record is of MXZ's run for the room, not of the head. With Leave the head on at
    target the head stays in heat when the room's call ends, and the record still says the
    run stopped at the target."""
    home = await house(hass, freezer, rooms=(LEAVE, {}))
    await home.left_on("heat")
    assert home.row()["left_alone"] == "heat"
    assert hass.states.get(home.heads[0].entity_id).state == "heat"
    stopped = _shown(home)["last_run_change"]
    assert (stopped["change"], stopped["reason"]) == ("stopped", "at_target")


async def test_neither_record_is_kept_across_a_reload(hass: HomeAssistant, freezer: Any) -> None:
    """Nothing new is stored. After a reload both read null, and the first plan records nothing
    even though the room is still running: what came before the start is not known."""
    home = await house(hass, freezer, rooms=({}, {}))
    await _thermostat(home, "set_temperature", await _person(hass), temperature=TARGET + 1)
    await home.room(0, COLD)
    assert all(_shown(home).values())
    await home.reload()
    assert home.row()["engage"] == "heat"
    assert _shown(home) == dict.fromkeys(KEYS)
    await home.later(600)
    await home.room(0, TARGET + 1)
    assert _shown(home)["last_run_change"]["reason"] == "at_target"
