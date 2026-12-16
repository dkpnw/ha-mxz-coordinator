"""Issue #199: a short room-sensor dropout mid-run does not park the head.

The reporter's rooms (Leave the head on at target, idle action off_after_dry) each read the
room temperature from a template over the head's own current temperature. An ESPHome update
rebooted two heads; each room's sensor went unknown for about 13 s and came back with the same
reading. MXZ marked each room as having no usable reading at once, and both heads were sent off
2-8 s after the sensor had already recovered, one of them while it was heating a room below its
target. They stayed off about 20 minutes.

A sensor that is really lost still takes the room out of automatic demand and parks its head,
with the reason shown.

Every room, head, sensor and value is invented; nothing here is a hardware result.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import pytest
from homeassistant.core import HomeAssistant

from custom_components.mxz_coordinator.const import (
    EVIDENCE_HA_WRITE,
    HEALTH_AWAITING,
    HEALTH_CADENCE_UNKNOWN,
    HEALTH_HEALTHY,
    HEALTH_HOLDING,
    HEALTH_INVALID,
    HEALTH_STALE,
    ZONE_EVIDENCE_BASIS,
    ZONE_MAX_AGE,
    ZONE_REPORT_INTERVAL,
    ZONE_STARTUP_GRACE,
)
from custom_components.mxz_coordinator.coordinator import MXZCoordinator
from custom_components.mxz_coordinator.logic import dropout_hold
from custom_components.mxz_coordinator.timing import (
    REQUEST_COOLDOWN,
    same_reading_refresh,
)
from tests.clocks import time_approx
from tests.cloud_heads import SENSORS, set_room
from tests.left_on import LEAVE, TARGET, House, house
from tests.restart import restart, stopped
from tests.test_sensor_freshness_edges import (
    SAMPLE_ATTR,
    SEQUENCE_ATTR,
    _iso,
    _report_marker,
    _sample_room,
    _sequence_room,
)

# The reporter's rooms: Leave the head on at target, and the sensor freshness profile setup
# stores (Maximum age 360 min, every update a new reading), so a reporting sensor is healthy.
ROOM = {**LEAVE, ZONE_MAX_AGE: 360, ZONE_EVIDENCE_BASIS: EVIDENCE_HA_WRITE}
# The reporter's dropouts: 13.07 s and 13.18 s.
DROPOUT = 13.0
# Far past a short dropout (the reporter suggested riding out 60-120 s): a lost sensor.
LOST = 15 * 60
# Below the target, inside the heat drift: the reporter's 67 F room under a 68 F target.
BELOW = TARGET - 0.5
# How long a room keeps its last good reading through a dropout (the reporter suggested 60-120 s).
HOLD = 90


def _modes(writes: list[tuple[str, dict[str, Any]]]) -> list[str]:
    """Every mode a head was sent, by either call."""
    return [data["hvac_mode"] for _service, data in writes if "hvac_mode" in data]


def _status(home: House) -> tuple[Any, Any]:
    row = home.row()
    return row["left_alone"], row["leave_alone_status"]


async def _sensor_drops(home: House) -> None:
    """Room 0's sensor goes unknown, as a template over an unavailable head renders it."""
    home.hass.states.async_set(SENSORS[0], "unknown")
    await home.hass.async_block_till_done()


def _head_available(home: House, available: bool) -> None:
    head = home.heads[0]
    head._attr_available = available
    head.async_write_ha_state()


async def _settles(home: House) -> None:
    """Time passes and MXZ computes again, more than once: nothing more may change."""
    for _ in range(3):
        await home.later(REQUEST_COOLDOWN + 1)
        await home.recompute()


async def _left_on_heat(hass: HomeAssistant, freezer: Any, *, running: bool) -> House:
    """Room 0 left on in heat at its target; with ``running`` the head's own thermostat is
    heating it, the room just under its target, as one of the reporter's rooms was."""
    home = await house(hass, freezer, rooms=(ROOM, {}))
    await home.left_on("heat")
    assert _status(home) == ("heat", "left_alone")
    if running:
        home.heads[0].run(True)
        await home.room(0, BELOW)
        assert _status(home) == ("heat", "left_alone")
    home.forget()
    return home


@pytest.mark.parametrize("running", [False, True], ids=["idling", "heating"])
async def test_a_13_s_sensor_dropout_leaves_the_head_on(
    hass: HomeAssistant, freezer: Any, running: bool,
) -> None:
    """The sensor goes unknown for 13 s while MXZ computes (each state change asks for one),
    then reports the same reading again. The head is never sent off and stays left alone."""
    home = await _left_on_heat(hass, freezer, running=running)
    reading = BELOW if running else TARGET

    await _sensor_drops(home)
    await home.recompute()
    await home.later(DROPOUT)
    await set_room(hass, SENSORS[0], reading)
    await home.recompute()
    await _settles(home)

    assert "off" not in _modes(home.sent())
    assert home.shows()[0] == "heat"
    assert _status(home) == ("heat", "left_alone")
    assert home.row()["sensor_health"] == "healthy"


async def test_a_dropout_cleared_before_anything_lands_causes_no_action(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """The reporter's reboot: the head and the sensor that reads it drop out together. MXZ
    computes while both are out (nothing can reach the head), then both come back within 13 s.
    No command may follow from a dropout that has already cleared: in the reporter's log the off
    went out 2-8 s after the sensor recovered."""
    home = await _left_on_heat(hass, freezer, running=True)

    await _sensor_drops(home)
    _head_available(home, False)
    await hass.async_block_till_done()
    await home.recompute()
    await home.later(DROPOUT)
    _head_available(home, True)
    await set_room(hass, SENSORS[0], BELOW)
    await home.recompute()
    await _settles(home)

    assert home.sent() == []
    assert home.shows()[0] == "heat"
    assert _status(home) == ("heat", "left_alone")


async def test_a_sensor_lost_for_good_still_parks_the_head_and_says_why(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """The negative: a sensor that stays unknown well past any short-dropout allowance takes the
    room out of automatic demand, and the head parks at the idle action (off after heat), with
    the room's public state saying it has no usable reading."""
    home = await _left_on_heat(hass, freezer, running=False)

    await _sensor_drops(home)
    await home.recompute()
    await home.later(LOST)
    await home.recompute()
    await _settles(home)

    assert _modes(home.sent()) == ["off"]
    assert home.shows()[0] == "off"
    row = home.row()
    assert row["sensor_health"] == "invalid"
    assert row["left_alone"] is None
    assert any(
        reason["reason"] == f"Room sensor {SENSORS[0]} unavailable or invalid."
        for reason in row["control_reasons"]
    ), row["control_reasons"]


async def test_the_hold_shows_the_last_reading_and_ends_by_itself_after_90_s(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """While the hold lasts, the room keeps its last reading and its health says so; the hold is
    bounded and ends at 90 s with no other event (its own wakeup, whose compute waits out the
    request cooldown if one is running), and the room then parks as any room with no usable
    reading does, saying why."""
    home = await _left_on_heat(hass, freezer, running=False)

    await _sensor_drops(home)
    await home.recompute()
    row = home.row()
    assert row["sensor_health"] == "holding_last_reading"
    assert row["temp"] == TARGET
    assert _status(home) == ("heat", "left_alone")
    assert any("holds its last reading" in reason["reason"] for reason in row["control_reasons"])

    await home.later(HOLD - 1)
    assert home.sent() == []
    assert home.row()["sensor_health"] == "holding_last_reading"

    await home.later(REQUEST_COOLDOWN + 1)  # no compute asked for: the hold's own wakeup
    row = home.row()
    assert row["sensor_health"] == "invalid"
    assert row["temp"] is None
    assert _modes(home.sent()) == ["off"]
    assert _status(home) == (None, "parked")
    assert row["leave_alone_reason"] == "no_reading"


async def test_a_reading_already_bad_at_the_start_gets_no_hold(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """The hold is for a reading that went bad mid-run: a room whose sensor has no usable
    reading when MXZ starts has no last good reading to hold, and is out of demand at once."""
    home = await house(hass, freezer)
    await _sensor_drops(home)
    await home.reload()
    assert home.row()["sensor_health"] == "invalid"
    assert home.row()["temp"] is None


async def test_a_room_back_from_a_lost_sensor_reads_its_head_again(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """Past the hold, the room has no usable reading and leaves left alone; its park cannot reach
    the head, which is out at the same time (Home Assistant calls no unavailable entity). The
    reading comes back first, then the head, still on in heat and idling at the target: the room
    reads its head again once it reports, as after a re-enable, and leaves it on rather than
    sending it off."""
    home = await _left_on_heat(hass, freezer, running=False)
    head = home.heads[0]
    reached = len(head.received)

    _head_available(home, False)
    await hass.async_block_till_done()
    await _sensor_drops(home)
    await home.recompute()
    await home.later(LOST)
    await home.recompute()
    assert home.row()["sensor_health"] == "invalid"
    assert home.row()["left_alone"] is None
    assert home.row()["leave_alone_reason"] == "no_reading"

    await set_room(hass, SENSORS[0], TARGET)
    await home.recompute()
    home.forget()
    _head_available(home, True)
    await hass.async_block_till_done()
    await home.recompute()
    await _settles(home)

    # Nothing reached the head while it was out, and nothing is sent to it once it is back.
    assert head.received[reached:] == []
    assert home.sent() == []
    assert home.shows()[0] == "heat"
    assert _status(home) == ("heat", "left_alone")


async def test_a_head_left_alone_that_drops_out_alone_is_sent_nothing(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """The head alone drops out (its node reboots) while the room's sensor keeps reporting. A
    head left alone is sent nothing more, and one with no state has nothing to be told: MXZ
    makes no call while it is out, and none when it comes back as it was."""
    home = await _left_on_heat(hass, freezer, running=True)

    _head_available(home, False)
    await hass.async_block_till_done()
    await home.recompute()
    await home.later(DROPOUT)
    _head_available(home, True)
    await hass.async_block_till_done()
    await home.recompute()
    await _settles(home)

    assert home.sent() == []
    assert home.shows()[0] == "heat"
    assert _status(home) == ("heat", "left_alone")


async def test_a_parked_head_that_drops_out_is_still_parked(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """The negative: the skip is for a head left alone. A room that is parked with its head on
    (a person's heat in another mode's house would be parked again) still gets its park when the
    head is out, as before: here the room is disabled while the head is out."""
    home = await _left_on_heat(hass, freezer, running=False)
    _head_available(home, False)
    await hass.async_block_till_done()
    home.forget()
    await home.switch("_primary_enable", False)
    await home.recompute()
    assert "off" in _modes(home.sent())


def _tile_temp(home: House) -> Any:
    """Room 0's thermostat's room temperature."""
    return home.hass.states.get(home.eid("_primary_thermostat")).attributes.get("current_temperature")


async def test_the_room_thermostat_shows_the_reading_the_plan_acts_on_through_a_hold(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """The room thermostat shows the reading the plan acts on. While the hold lasts that is the
    held reading, as on the plan row; once the hold is over neither shows a reading; and when the
    sensor reports again both show the new one."""
    home = await _left_on_heat(hass, freezer, running=False)
    assert _tile_temp(home) == pytest.approx(TARGET)

    await _sensor_drops(home)
    await home.recompute()
    assert home.row()["sensor_health"] == "holding_last_reading"
    assert home.row()["temp"] == pytest.approx(TARGET)
    assert _tile_temp(home) == pytest.approx(TARGET)

    await home.later(HOLD + REQUEST_COOLDOWN)
    await home.recompute()
    assert home.row()["sensor_health"] == "invalid"
    assert home.row()["temp"] is None
    assert _tile_temp(home) is None

    await set_room(hass, SENSORS[0], BELOW)
    await home.recompute()
    assert home.row()["temp"] == pytest.approx(BELOW)
    assert _tile_temp(home) == pytest.approx(BELOW)


@pytest.mark.parametrize(
    ("fresh_until", "ends"),
    [(None, 190.0), (150.0, 150.0), (400.0, 190.0)],
    ids=["no_max_age", "max_age_first", "hold_first"],
)
def test_a_hold_ends_at_90_s_or_at_the_held_readings_max_age_whichever_is_first(
    fresh_until: float | None, ends: float,
) -> None:
    """A reading lost at 100 s is held to 190 s, or to when it would have gone stale by its
    maximum age if that comes first: the hold never stretches a maximum age."""
    def hold(now: float) -> float | None:
        return dropout_hold(
            previous=HEALTH_HEALTHY, until=None, lost_at=100.0, fresh_until=fresh_until,
            hold=HOLD, now=now,
        )

    assert hold(100.0) == time_approx(ends)
    assert hold(ends - 1) == time_approx(ends)
    assert hold(ends) is None


@pytest.mark.parametrize("previous", [None, HEALTH_INVALID, HEALTH_STALE, HEALTH_AWAITING])
def test_only_a_reading_that_was_usable_is_held(previous: str | None) -> None:
    """The negative: no last good reading, or a room that was already out of demand (no
    reading, a stale one, or one still awaiting its first report), gets no hold."""
    assert dropout_hold(
        previous=previous, until=None, lost_at=100.0, fresh_until=None, hold=HOLD, now=100.0,
    ) is None
    assert dropout_hold(
        previous=HEALTH_CADENCE_UNKNOWN, until=None, lost_at=100.0, fresh_until=None, hold=HOLD,
        now=100.0,
    ) == time_approx(100.0 + HOLD)


def test_a_start_holds_a_reading_missing_at_it_until_its_end() -> None:
    """Owner decision B-hold: a room with no usable reading at a start (no health before it, or
    one out of demand) holds its stored reading until ``started``, the start's hold end; not past
    it, and not at all without one."""
    def hold(previous: str | None, started: float | None, now: float) -> float | None:
        return dropout_hold(
            previous=previous, until=None, lost_at=now, fresh_until=None, hold=HOLD, now=now,
            started=started,
        )

    assert hold(None, 190.0, 100.0) == time_approx(190.0)
    assert hold(HEALTH_INVALID, 190.0, 189.0) == time_approx(190.0)
    assert hold(None, 190.0, 190.0) is None
    assert hold(HEALTH_INVALID, 190.0, 300.0) is None
    assert hold(None, None, 100.0) is None


def test_a_reading_lost_mid_run_is_held_from_its_loss_not_the_start() -> None:
    """A room that was eligible when its reading went bad gets the dropout's own hold, from the
    loss, whatever the start's hold says."""
    assert dropout_hold(
        previous=HEALTH_HEALTHY, until=None, lost_at=150.0, fresh_until=None, hold=HOLD, now=150.0,
        started=120.0,
    ) == time_approx(150.0 + HOLD)


def test_a_hold_under_way_keeps_its_end() -> None:
    """A later compute of the same dropout keeps the end the hold started with."""
    assert dropout_hold(
        previous=HEALTH_HOLDING, until=150.0, lost_at=140.0, fresh_until=None, hold=HOLD, now=149.0,
    ) == time_approx(150.0)
    assert dropout_hold(
        previous=HEALTH_HOLDING, until=150.0, lost_at=140.0, fresh_until=None, hold=HOLD, now=150.0,
    ) is None


async def test_a_reading_that_would_go_stale_first_is_held_only_to_its_max_age(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """A room with a 2 min maximum age whose last report is 100 s old when the sensor drops out:
    the reading would go stale 20 s later, so the hold ends then, not 90 s after the dropout,
    and the room leaves automatic demand with its head parked, as without the hold."""
    home = await house(hass, freezer, rooms=({**ROOM, ZONE_MAX_AGE: 2}, {}))
    await home.left_on("heat")
    await home.later(100)
    await home.recompute()
    assert home.row()["sensor_health"] == "healthy"
    home.forget()

    await _sensor_drops(home)
    await home.recompute()
    assert home.row()["sensor_health"] == "holding_last_reading"
    await home.later(30)
    await home.recompute()

    row = home.row()
    assert row["sensor_health"] == "invalid"
    assert row["temp"] is None
    assert _modes(home.sent()) == ["off"]
    assert _status(home) == (None, "parked")


def test_an_unchanged_report_during_a_hold_asks_for_nothing() -> None:
    """During a hold the sensor shows no usable reading, so a report that changes nothing
    repeats that and cannot end the hold: it asks for no compute. A changed reading ends the
    hold, and the hold's own wakeup ends it otherwise."""
    assert same_reading_refresh([HEALTH_HOLDING]) is None
    assert same_reading_refresh([HEALTH_HOLDING, HEALTH_INVALID]) is not None


@pytest.mark.parametrize("recovery", [9, 10, 11])
async def test_only_stable_recovery_earns_another_hold(
    hass: HomeAssistant, freezer: Any, recovery: int,
) -> None:
    """Valid reports restore control immediately. A change in value and a repeat in
    the middle of a recovery both count toward its continuous duration."""
    home = await _left_on_heat(hass, freezer, running=False)
    await _sensor_drops(home)
    await home.later(60)
    await home.room(0, BELOW)
    assert home.row()["sensor_health"] == "healthy"
    assert home.row()["temp"] == BELOW
    await home.later(5)
    await home.room(0, TARGET)
    await set_room(hass, SENSORS[0], TARGET)
    await home.later(recovery - 5)
    await _sensor_drops(home)
    await home.recompute()
    assert home.row()["sensor_health"] == "holding_last_reading"
    assert home.row()["temp"] == TARGET
    await home.later(29 - recovery)
    await home.recompute()
    assert home.shows()[0] == "heat"
    await home.later(1)
    await home.recompute()
    if recovery >= 10:
        assert home.row()["sensor_health"] == "holding_last_reading"
        await home.later(59 + recovery)
        await home.recompute()
        assert home.shows()[0] == "heat"
        await home.later(1)
        await home.recompute()
    assert home.row()["sensor_health"] == "invalid"
    assert _modes(home.sent()) == ["off"]


async def test_flaps_between_refreshes_keep_the_first_loss_and_latest_reading(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """Two brief recoveries cannot add up to a stable one, even when the intervening
    loss and the last good reading both fall between refreshes."""
    home = await _left_on_heat(hass, freezer, running=False)
    await _sensor_drops(home)
    await home.later(70)
    await home.room(0, TARGET)
    await home.later(6)
    await _sensor_drops(home)
    await set_room(hass, SENSORS[0], BELOW)
    await home.later(6)
    await set_room(hass, SENSORS[0], TARGET - 0.25)
    await _sensor_drops(home)
    await home.recompute()
    assert home.row()["sensor_health"] == "holding_last_reading"
    assert home.row()["temp"] == TARGET - 0.25
    await home.later(8)
    await home.recompute()
    assert home.row()["sensor_health"] == "invalid"
    assert _modes(home.sent()) == ["off"]


@pytest.mark.parametrize("recovery", [None, 9, 10])
async def test_a_head_refresh_reads_the_loss_before_the_sensor_callback(
    hass: HomeAssistant, freezer: Any, recovery: int | None,
) -> None:
    """A head update can run first even when HA already shows the missing reading."""
    home = await _left_on_heat(hass, freezer, running=False)
    if recovery is not None:
        await _sensor_drops(home)
        await home.later(60)
        await home.room(0, TARGET)
        await home.later(recovery)
    coord = home.coord
    zone = coord.zones[0]
    hass.states.async_set(SENSORS[0], "unknown")
    state = hass.states.get(SENSORS[0])
    assert state is not None
    at = state.last_changed.timestamp()
    remaining = HOLD - 60 - recovery if recovery is not None and recovery < 10 else HOLD
    assert coord._reading_now(zone) == (True, TARGET)
    assert coord._judge_sensor(zone, state, False, at + 1).held == time_approx(at + remaining)
    assert coord._judge_sensor(zone, state, False, at + remaining).held is None
    await hass.async_block_till_done()
    await home.later(remaining + 1)
    assert _modes(home.sent()) == ["off"]
    assert home.row()["sensor_health"] == HEALTH_INVALID


@pytest.mark.parametrize("lose", [True, False], ids=["loss", "recovery"])
async def test_a_sensor_change_during_entry_setup_sets_the_deadline(
    hass: HomeAssistant, freezer: Any, monkeypatch: pytest.MonkeyPatch, lose: bool,
) -> None:
    home = await house(hass, freezer)
    await home.left_on("heat")
    if not lose:
        await _sensor_drops(home)
    setup = MXZCoordinator.async_setup

    async def setup_after_report(coord: MXZCoordinator) -> None:
        if lose:
            await _sensor_drops(home)
        else:
            await set_room(hass, SENSORS[0], 18.0)
        await setup(coord)

    monkeypatch.setattr(MXZCoordinator, "async_setup", setup_after_report)
    await home.reload()
    if not lose:
        await home.later(120)
        await _sensor_drops(home)
    for seconds in (11, 70):
        await home.later(seconds)
        assert home.shows()[0] == "heat"
        assert home.row()["sensor_health"] == HEALTH_HOLDING
    for seconds in (10, 15):
        await home.later(seconds)
        assert home.shows()[0] == "off"
        assert home.row()["sensor_health"] == HEALTH_INVALID
        assert home.coord.never_off.refused == 0


@pytest.mark.parametrize("replay", [True, False])
async def test_a_stale_sample_does_not_count_toward_recovery(
    hass: HomeAssistant, freezer: Any, replay: bool,
) -> None:
    home = await house(hass, freezer, rooms=({**LEAVE, **_sequence_room()}, {}))

    async def report(counter: int, temp: float) -> None:
        await _report_marker(hass, temp, counter, attribute=SEQUENCE_ATTR, entity_id=SENSORS[0])
        await home.recompute()

    await report(42, 18)
    await report(43, 18)
    await report(44, TARGET)
    assert home.shows()[0] == "heat"
    await _sensor_drops(home)
    await home.recompute()
    await home.later(100)
    await home.recompute()
    assert home.row()["sensor_health"] == HEALTH_INVALID
    if replay:
        await report(44, TARGET)
        assert home.row()["sensor_health"] == HEALTH_STALE
    await home.later(15)
    await report(45, 18)
    assert home.row()["sensor_health"] == HEALTH_HEALTHY
    assert home.shows()[0] == "heat"
    await home.later(1)
    await _sensor_drops(home)
    await home.recompute()
    assert home.row()["sensor_health"] == HEALTH_INVALID
    assert home.shows()[0] == "off"


@pytest.mark.parametrize("recovery", [5, 9, 10, 11])
async def test_reload_during_witnessed_recovery_preserves_the_hold_without_a_new_report(
    hass: HomeAssistant, freezer: Any, recovery: int,
) -> None:
    home = await _left_on_heat(hass, freezer, running=False)
    await _sensor_drops(home)
    await home.later(60)
    await home.room(0, TARGET)
    assert home.row()["sensor_health"] == HEALTH_HEALTHY
    await home.later(2)
    await home.reload()
    await home.later(recovery - 2)
    assert home.row()["sensor_health"] == HEALTH_AWAITING
    await _sensor_drops(home)
    await home.recompute()
    assert home.row()["sensor_health"] == HEALTH_HOLDING
    remaining = 30 - recovery if recovery < 10 else HOLD
    await home.later(remaining - 1)
    await home.recompute()
    assert home.shows()[0] == "heat"
    await home.later(1)
    await home.recompute()
    assert home.row()["sensor_health"] == HEALTH_INVALID
    assert home.shows()[0] == "off"


async def test_an_interrupted_recovery_cannot_extend_the_last_reports_maximum_age(
    hass: HomeAssistant, freezer: Any,
) -> None:
    home = await house(hass, freezer, rooms=({**ROOM, ZONE_MAX_AGE: 1}, {}))
    await home.left_on("heat")
    await _sensor_drops(home)
    await home.later(30)
    await home.room(0, BELOW)
    await home.later(1)
    await home.room(0, TARGET)
    await home.later(2)
    await home.reload()
    await home.later(7)
    await _sensor_drops(home)
    await home.recompute()
    assert home.row()["sensor_health"] == HEALTH_HOLDING
    await home.later(50)
    await home.recompute()
    assert home.shows()[0] == "heat"
    await home.later(1)
    await home.recompute()
    assert home.row()["sensor_health"] == HEALTH_INVALID
    assert home.shows()[0] == "off"


@pytest.mark.parametrize("start", ["reload", "restart"])
@pytest.mark.parametrize("after", [2, 9, 10, 11, 15])
async def test_witnessed_cutoff_survives_a_start_either_side_of_recovery(
    hass: HomeAssistant, freezer: Any, start: str, after: int,
) -> None:
    home = await _left_on_heat(hass, freezer, running=False)
    await _sensor_drops(home)
    await home.later(60)
    await home.room(0, TARGET)
    assert home.row()["sensor_health"] == HEALTH_HEALTHY
    await home.later(after)
    if start == "reload":
        await home.reload()
    else:
        await restart(hass, home.entry)
    await home.later(16 - after)
    assert home.row()["sensor_health"] == HEALTH_AWAITING
    await _sensor_drops(home)
    await home.recompute()
    assert home.row()["sensor_health"] == HEALTH_HOLDING
    await home.later(HOLD - 1)
    await home.recompute()
    assert home.shows()[0] == "heat"
    await home.later(1)
    await home.recompute()
    assert home.row()["sensor_health"] == HEALTH_INVALID
    assert _modes(home.sent()) == ["off"]


@pytest.mark.parametrize("refresh", [False, True])
@pytest.mark.parametrize("age", [58, 0])
@pytest.mark.parametrize("explicit_loss", [False, True])
async def test_recovery_needs_continuous_freshness_between_reports(
    hass: HomeAssistant, freezer: Any, age: int, refresh: bool, explicit_loss: bool,
) -> None:
    home = await house(hass, freezer, rooms=({**LEAVE, **_sample_room(), ZONE_REPORT_INTERVAL: 1, ZONE_MAX_AGE: 1}, {}))

    async def sample(seconds_old: int) -> None:
        await _report_marker(hass, 18, _iso(-seconds_old), entity_id=SENSORS[0])
        await home.recompute()
        assert home.row()["sensor_health"] == HEALTH_HEALTHY

    await sample(0)
    await _sensor_drops(home)
    await home.later(100)
    await home.recompute()
    assert home.row()["sensor_health"] == HEALTH_INVALID
    await sample(age)
    freezer.tick(12)
    if refresh:
        await home.recompute()
        assert home.row()["sensor_health"] == (HEALTH_STALE if age else HEALTH_HEALTHY)
    if explicit_loss:
        await _sensor_drops(home)
    await sample(0)
    assert home.shows()[0] == "heat"
    await home.later(1)
    await _sensor_drops(home)
    await home.recompute()
    assert home.row()["sensor_health"] == (HEALTH_INVALID if age else HEALTH_HOLDING)
    assert home.shows()[0] == ("off" if age else "heat")


@pytest.mark.parametrize("start", ["reload", "restart"])
@pytest.mark.parametrize("refresh", [False, True])
async def test_latest_recovery_report_survives_a_start_between_computes(
    hass: HomeAssistant, freezer: Any, start: str, refresh: bool,
) -> None:
    home = await house(hass, freezer, rooms=({**ROOM, ZONE_MAX_AGE: 1}, {}))
    await home.left_on("heat")
    await _sensor_drops(home)
    await home.later(30)
    await set_room(hass, SENSORS[0], TARGET)
    freezer.tick(6)
    await set_room(hass, SENSORS[0], BELOW)
    if refresh:
        await home.recompute()
    freezer.tick(1)
    if start == "reload":
        await home.reload()
    else:
        await restart(hass, home.entry)
    await home.later(5)
    await _sensor_drops(home)
    await home.recompute()
    assert home.row()["sensor_health"] == HEALTH_HOLDING
    assert home.row()["temp"] == BELOW
    await home.later(53)
    await home.recompute()
    assert home.shows()[0] == "heat"
    await home.later(1)
    await home.recompute()
    assert home.row()["sensor_health"] == HEALTH_INVALID
    assert home.shows()[0] == "off"


@pytest.mark.parametrize("start", ["reload", "restart"])
@pytest.mark.parametrize("refresh", [False, True])
async def test_first_loss_preserves_the_latest_reading_between_computes(
    hass: HomeAssistant, freezer: Any, start: str, refresh: bool,
) -> None:
    home = await _left_on_heat(hass, freezer, running=False)
    await set_room(hass, SENSORS[0], 20.75)
    freezer.tick(1)
    await set_room(hass, SENSORS[0], 18)
    if refresh:
        await home.recompute()
    freezer.tick(1)
    await _sensor_drops(home)
    if start == "reload":
        await home.reload()
    else:
        await restart(hass, home.entry)
    assert home.row()["sensor_health"] == HEALTH_HOLDING
    assert home.row()["temp"] == 18
    assert home.row()["engage"] == home.shows()[0] == "heat"
    assert "off" not in _modes(home.sent())


@pytest.mark.parametrize("start", ["reload", "restart", None])
@pytest.mark.parametrize("grace", [1, 2])
async def test_missing_at_start_uses_startup_grace_instead_of_the_previous_report_age(
    hass: HomeAssistant, freezer: Any, start: str | None, grace: int,
) -> None:
    room = {**ROOM, ZONE_MAX_AGE: 2, ZONE_STARTUP_GRACE: grace}
    home = await house(hass, freezer, rooms=(room, {}))
    await home.left_on("heat")
    home.forget()
    await home.later(100)
    await _sensor_drops(home)
    await home.later(10)
    if start == "reload":
        await home.reload()
    elif start == "restart":
        await restart(hass, home.entry)
    # At age 110 a mid-run hold has 10 seconds left. A missing sensor
    # at a start gets 90 seconds from that start, capped by startup grace.
    remaining = min(HOLD, grace * 60) if start else 10
    if start:
        await home.later(11)
        await home.recompute()
        assert home.row()["sensor_health"] == HEALTH_HOLDING
        remaining -= 11
    await home.later(remaining - 1)
    await home.recompute()
    assert home.row()["sensor_health"] == HEALTH_HOLDING
    assert home.shows()[0] == "heat"
    assert "off" not in _modes(home.sent())
    await home.later(1)
    await home.recompute()
    assert home.row()["sensor_health"] == HEALTH_INVALID
    assert home.shows()[0] == "off"
    assert _modes(home.sent()) == ["off"]


async def test_first_loss_preserves_the_last_report_when_the_sensor_loads_late(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """There is no invalid report to trigger a save if the sensor disappears while stopped."""
    home = await _left_on_heat(hass, freezer, running=False)
    await set_room(hass, SENSORS[0], 20.75)
    freezer.tick(1)
    await set_room(hass, SENSORS[0], 18)
    async with stopped(hass, home.entry):
        hass.states.async_remove(SENSORS[0])
    assert home.row()["sensor_health"] == HEALTH_HOLDING
    assert home.row()["temp"] == 18
    assert home.row()["engage"] == home.shows()[0] == "heat"


@pytest.mark.parametrize("start", ["reload", "restart"])
async def test_a_report_between_batches_survives_a_start_without_arming_a_write_early(
    hass: HomeAssistant, freezer: Any, start: str,
) -> None:
    """Only a refresh starts the ordinary reading batch. A start can precede it."""
    home = await _left_on_heat(hass, freezer, running=False)
    await home.later(301)
    await home.coord.async_request_refresh()
    await home.later(1)
    assert not home.coord.room_state._write_due
    await set_room(hass, SENSORS[0], 18)
    assert home.row()["temp"] == TARGET
    assert not home.coord.room_state._write_due
    if start == "reload":
        await _sensor_drops(home)
        await home.reload()
    else:
        async with stopped(hass, home.entry):
            hass.states.async_remove(SENSORS[0])
    assert home.row()["sensor_health"] == HEALTH_HOLDING
    assert home.row()["temp"] == 18
    assert home.row()["engage"] == home.shows()[0] == "heat"


@pytest.mark.parametrize("marker", [SAMPLE_ATTR, SEQUENCE_ATTR])
@pytest.mark.parametrize("temp", [TARGET, 18])
@pytest.mark.parametrize("advance", [pytest.param(True, marks=pytest.mark.never_off_refusal), False])
async def test_marker_recovery_before_a_queued_park(
    hass: HomeAssistant, freezer: Any, marker: str, temp: float, advance: bool,
) -> None:
    timestamp = marker == SAMPLE_ATTR
    source = _sample_room() if timestamp else _sequence_room()
    home = await house(hass, freezer, rooms=({**LEAVE, **source}, {}))
    for number, reading in enumerate((18, 18, TARGET)):
        sample = _iso(number - 2) if timestamp else number
        await _report_marker(hass, reading, sample, attribute=marker, entity_id=SENSORS[0])
        await home.recompute()
    assert home.row()["sensor_health"] == HEALTH_HEALTHY
    assert home.shows()[0] == "heat"
    home.forget()
    await _sensor_drops(home)
    cid = home.heads[0].entity_id
    async with home.coord.deliveries._locks[cid]:
        freezer.tick(HOLD + 1)
        await home.coord.async_refresh()
        assert home.coord.deliveries.current(cid).act == "off"
        await asyncio.sleep(0)  # let the delivery wait on the lock
    # The report arrives after release but before the waiting delivery runs.
    if advance:
        sample = _iso() if timestamp else 3
    hass.states.async_set(SENSORS[0], str(temp), {"unit_of_measurement": "°C", marker: sample})
    await hass.async_block_till_done()
    await home.recompute()
    if advance:
        assert "off" not in _modes(home.sent())
        assert home.shows()[0] == "heat"
        assert home.row()["sensor_health"] == HEALTH_HEALTHY
        assert home.coord.never_off.refused == 1
    else:
        assert _modes(home.sent()) == ["off"]
        assert home.shows()[0] == "off"
        assert home.row()["sensor_health"] == HEALTH_STALE
        assert home.coord.never_off.refused == 0


@pytest.mark.parametrize("seconds", [9, 10])
async def test_recovery_first_seen_at_restart(
    hass: HomeAssistant, freezer: Any, seconds: int,
) -> None:
    home = await house(hass, freezer)
    await home.left_on("heat")
    reading = hass.states.get(SENSORS[0])
    await _sensor_drops(home)
    await home.later(80)
    async with stopped(hass, home.entry):
        hass.states.async_set(SENSORS[0], reading.state, reading.attributes)
    assert home.row()["sensor_health"] == HEALTH_CADENCE_UNKNOWN
    assert home.shows()[0] == "heat"
    home.forget()
    await home.later(seconds)
    await _sensor_drops(home)
    await home.later(11 - seconds)
    await home.recompute()
    if seconds < 10:
        assert home.row()["sensor_health"] == HEALTH_INVALID
        assert _modes(home.sent()) == ["off"]
    else:
        assert home.row()["sensor_health"] == HEALTH_HOLDING
        assert home.shows()[0] == "heat"
        assert "off" not in _modes(home.sent())
        await home.later(HOLD - 1)
        await home.recompute()
        assert _modes(home.sent()) == ["off"]


@pytest.mark.parametrize("running", [True, False])
async def test_reload_logs_the_actual_startup_hold(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, running: bool,
) -> None:
    home = await _left_on_heat(hass, freezer, running=False)
    await _sensor_drops(home)
    await home.later(30 if running else 120)
    assert home.shows()[0] == ("heat" if running else "off")
    home.forget()
    with caplog.at_level(logging.INFO, logger="custom_components.mxz_coordinator"):
        caplog.clear()
        await home.reload()
    messages = [r.getMessage() for r in caplog.records]
    summary, = [m for m in messages if "not retained across a reload" in m]
    warnings = [m for m in messages if "its head parks at the idle action" in m]
    assert len(warnings) == (0 if running else 1)
    assert f"{int(not running)} room(s) have no usable reading and are rejected at once" in summary
    assert home.row()["sensor_health"] == (HEALTH_HOLDING if running else HEALTH_INVALID)
    if running:
        assert "1 room(s) hold" in summary
        assert "off" not in _modes(home.sent())
        await home.later(HOLD)
        await home.recompute()
        assert _modes(home.sent()) == ["off"]
        assert sum("its head parks at the idle action" in r.getMessage() for r in caplog.records) == 1


@pytest.mark.parametrize("seconds", [9, 10])
async def test_a_start_with_the_head_off_preserves_the_loss_through_a_brief_return(
    hass: HomeAssistant, freezer: Any, seconds: int,
) -> None:
    home = await house(hass, freezer)
    await home.left_on("heat")
    await _sensor_drops(home)
    await home.later(120)
    assert home.shows()[0] == "off"
    await home.reload()
    await home.later(2)
    await home.room(0, 18)
    assert home.shows()[0] == "heat"
    await home.later(seconds)
    await _sensor_drops(home)
    await home.recompute()
    assert home.row()["sensor_health"] == (HEALTH_INVALID if seconds < 10 else HEALTH_HOLDING)
    assert home.shows()[0] == ("off" if seconds < 10 else "heat")


@pytest.mark.parametrize("cooldown", [False, True])
@pytest.mark.parametrize("counter", [43, 44])
async def test_marker_after_hold_expiry_is_judged_at_receipt(
    hass: HomeAssistant, freezer: Any, cooldown: bool, counter: int,
) -> None:
    home = await house(hass, freezer, rooms=({**LEAVE, **_sequence_room()}, {}))

    async def report(number: int) -> None:
        await _report_marker(hass, 18, number, attribute=SEQUENCE_ATTR, entity_id=SENSORS[0])

    await report(42)
    await report(43)
    await home.recompute()
    assert home.row()["sensor_health"] == HEALTH_HEALTHY
    await _sensor_drops(home)
    await home.recompute()
    if cooldown:
        await home.later(85)
        await home.switch("_secondary_enable", False)
        await home.later(6)
    else:
        await home.later(91)
    await report(counter)
    await home.later(12)
    await report(45)
    await home.later(1)
    await _sensor_drops(home)
    await home.recompute()
    assert home.row()["sensor_health"] == (HEALTH_INVALID if counter == 43 else HEALTH_HOLDING)
    assert home.shows()[0] == ("off" if counter == 43 else "heat")


@pytest.mark.parametrize("during_stop", [False, True])
@pytest.mark.parametrize("seconds", [1, 9, 10])
async def test_interrupted_return_with_head_off_at_restart(
    hass: HomeAssistant, freezer: Any, seconds: int, during_stop: bool,
) -> None:
    home = await house(hass, freezer)
    await home.left_on("heat")
    await _sensor_drops(home)
    await home.later(120)
    assert home.shows()[0] == "off"
    await home.room(0, TARGET)
    await home.later(1)
    if not during_stop:
        await _sensor_drops(home)
    async with stopped(hass, home.entry):
        if during_stop:
            await _sensor_drops(home)
    assert home.shows()[0] == "off"
    await home.room(0, 18)
    await home.later(seconds)
    await _sensor_drops(home)
    await home.later(40)
    await home.recompute()
    assert home.row()["sensor_health"] == (HEALTH_INVALID if seconds < 10 else HEALTH_HOLDING)
    assert home.shows()[0] == ("off" if seconds < 10 else "heat")


@pytest.mark.parametrize("start", ["reload", "restart"])
@pytest.mark.parametrize("seconds", [9, 10])
async def test_sample_expired_during_return_before_start(
    hass: HomeAssistant, freezer: Any, start: str, seconds: int,
) -> None:
    room = {**LEAVE, **_sample_room(), ZONE_REPORT_INTERVAL: 1, ZONE_MAX_AGE: 1}
    home = await house(hass, freezer, rooms=(room, {}))
    await _report_marker(hass, 18, _iso(), entity_id=SENSORS[0])
    await home.recompute()
    assert home.shows()[0] == "heat"
    await _sensor_drops(home)
    await home.later(120)
    assert home.shows()[0] == "off"
    await _report_marker(hass, TARGET, _iso(-58), entity_id=SENSORS[0])
    await home.recompute()
    assert home.row()["sensor_health"] == HEALTH_HEALTHY
    await home.later(3)
    if start == "reload":
        await home.reload()
    else:
        await restart(hass, home.entry)
    await _report_marker(hass, 18, _iso(), entity_id=SENSORS[0])
    await home.recompute()
    await home.later(seconds)
    await _sensor_drops(home)
    await home.later(40)
    await home.recompute()
    assert home.row()["sensor_health"] == (HEALTH_INVALID if seconds < 10 else HEALTH_HOLDING)
    assert home.shows()[0] == ("off" if seconds < 10 else "heat")


@pytest.mark.parametrize("start", ["reload", "restart"])
@pytest.mark.parametrize(("after", "seconds"), [(45, 9), (61, 1), (61, 9), (61, 10)])
async def test_startup_grace_cutoff_survives_a_brief_return(
    hass: HomeAssistant, freezer: Any, start: str, after: int, seconds: int,
) -> None:
    room = {**ROOM, ZONE_MAX_AGE: 2, ZONE_STARTUP_GRACE: 1}
    home = await house(hass, freezer, rooms=(room, {}))
    await home.left_on("heat")
    await _sensor_drops(home)
    if start == "reload":
        await home.reload()
    else:
        await restart(hass, home.entry)
    await home.later(after)
    await home.recompute()
    assert home.row()["sensor_health"] == (HEALTH_HOLDING if after < 60 else HEALTH_INVALID)
    assert home.shows()[0] == ("heat" if after < 60 else "off")
    await home.room(0, 18)
    assert home.shows()[0] == "heat"
    await home.later(seconds)
    await _sensor_drops(home)
    if after < 60:
        await home.later(59 - after - seconds)
        await home.recompute()
        assert home.row()["sensor_health"] == HEALTH_HOLDING
        await home.later(1)
    await home.recompute()
    assert home.row()["sensor_health"] == (HEALTH_INVALID if seconds < 10 else HEALTH_HOLDING)
    assert home.shows()[0] == ("off" if seconds < 10 else "heat")


@pytest.mark.parametrize("seconds", [9, 10])
async def test_reload_mid_return_preserves_shorter_grace(seconds: int, hass: HomeAssistant, freezer: Any) -> None:
    room = {**ROOM, ZONE_MAX_AGE: 2, ZONE_STARTUP_GRACE: 1}
    home = await house(hass, freezer, rooms=(room, {}))
    await home.left_on("heat")
    await _sensor_drops(home)
    await home.reload()
    await home.later(45)
    await home.room(0, 18)
    await home.later(2)
    await home.reload()
    await home.later(seconds - 2)
    await _sensor_drops(home)
    await home.later(15 - seconds)
    await home.recompute()
    assert home.row()["sensor_health"] == (HEALTH_INVALID if seconds < 10 else HEALTH_HOLDING)
    assert home.shows()[0] == ("off" if seconds < 10 else "heat")


@pytest.mark.parametrize("start", ["reload", "restart"])
async def test_first_dropout_after_start_keeps_the_witnessed_sample_until_its_original_cutoff(
    hass: HomeAssistant, freezer: Any, start: str,
) -> None:
    home = await house(hass, freezer, rooms=({**ROOM, ZONE_MAX_AGE: 1}, {}))
    await home.left_on("heat")
    home.forget()
    await home.room(0, 20.75)
    assert home.row()["sensor_health"] == HEALTH_HEALTHY
    await home.later(20)
    if start == "reload":
        await home.reload()
    else:
        await restart(hass, home.entry)
    await home.later(1)
    assert home.row()["sensor_health"] == HEALTH_AWAITING
    await _sensor_drops(home)
    await home.later(13)
    await home.recompute()
    assert home.shows()[0] == "heat"
    assert home.row()["sensor_health"] == HEALTH_HOLDING
    assert home.row()["temp"] == 20.75
    await home.later(25)
    await home.recompute()
    assert home.shows()[0] == "heat"
    assert _modes(home.sent()) == []
    await home.later(1)
    await home.recompute()
    assert home.row()["sensor_health"] == HEALTH_INVALID
    assert _modes(home.sent()) == ["off"]
