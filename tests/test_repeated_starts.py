"""Repeated starts with the room's sensor missing do not keep an old reading alive.

A start (a reload or a restart) that finds a room's head running, its sensor with no usable
reading and a last good reading in the room state store holds that reading for 90 seconds from
the start, or until the room's startup grace ends if that is sooner. The hold belongs to the
loss, so a second start with no reading in between keeps the first start's end: two starts
80 seconds apart end the hold 90 seconds after the first, where each start used to grant
another 90 seconds. Ten continuous seconds of valid readings begin a new loss, as they do
mid-run, and that loss gets its own startup hold.

Every room, head, sensor and value is invented; nothing here is a hardware result.
"""

from __future__ import annotations

from typing import Any

import pytest
from homeassistant.components.climate import HVACMode
from homeassistant.core import HomeAssistant

from custom_components.mxz_coordinator.const import (
    HEALTH_AWAITING,
    HEALTH_CADENCE_UNKNOWN,
    HEALTH_HEALTHY,
    HEALTH_HOLDING,
    HEALTH_INVALID,
    SENSOR_DROPOUT_HOLD,
    ZONE_MAX_AGE,
    ZONE_STARTUP_GRACE,
)
from custom_components.mxz_coordinator.logic import (
    SENSOR_RECOVERY_SECONDS,
    SensorDropout,
    SensorRecovery,
)
from tests.clocks import time_approx
from tests.cloud_heads import SENSORS
from tests.left_on import LEAVE, TARGET, House, house
from tests.restart import restart, stopped
from tests.test_sensor_dropout import (
    ROOM,
    _head_available,
    _modes,
    _sensor_drops,
)

HOLD = 90
STARTS = ["reload", "restart"]


def test_the_hold_is_the_shipped_90_seconds() -> None:
    """The times below are written out, not read from the code they check."""
    assert SENSOR_DROPOUT_HOLD == HOLD
    assert SENSOR_RECOVERY_SECONDS == 10


async def _start(home: House, start: str) -> None:
    """A reload, a restart, or a restart after a crash (nothing written on the way down)."""
    if start == "reload":
        await home.reload()
        return
    await restart(home.hass, home.entry, crash=start == "crash")
    await home.recompute()


async def _left_on(hass: HomeAssistant, freezer: Any, grace: int | None, room: dict[str, Any] | None = None) -> House:
    """Room 0 left on in heat at its target, with a two-minute maximum age unless ``room`` says
    otherwise, and ``grace`` minutes of startup grace (None: the default)."""
    room = dict({**ROOM, ZONE_MAX_AGE: 2} if room is None else room)
    if grace is not None:
        room[ZONE_STARTUP_GRACE] = grace
    home = await house(hass, freezer, rooms=(room, {}))
    await home.left_on("heat")
    home.forget()
    return home


def _holding(home: House) -> None:
    assert home.row()["sensor_health"] == HEALTH_HOLDING
    assert home.row()["temp"] == TARGET
    assert home.shows()[0] == "heat"
    assert "off" not in _modes(home.sent())


def _invalid(home: House) -> None:
    assert home.row()["sensor_health"] == HEALTH_INVALID
    assert home.row()["temp"] is None
    assert home.shows()[0] == "off"
    assert _modes(home.sent()) == ["off"]


async def _ends_in(home: House, seconds: int) -> None:
    """The hold runs for exactly ``seconds`` more, then the room has no reading and its head parks."""
    await home.later(seconds - 1)
    await home.recompute()
    _holding(home)
    await home.later(1)
    await home.recompute()
    _invalid(home)


@pytest.mark.parametrize("start", STARTS)
@pytest.mark.parametrize(("grace", "hold"), [(None, 90), (2, 90), (1, 60)])
async def test_a_second_start_inside_the_startup_hold_keeps_the_first_starts_end(
    hass: HomeAssistant, freezer: Any, start: str, grace: int | None, hold: int,
) -> None:
    """The sensor is missing, MXZ starts, and starts again ten seconds before the hold ends,
    with no reading in between. The hold ends when the first start said."""
    home = await _left_on(hass, freezer, grace)
    await _sensor_drops(home)
    await _start(home, start)
    await home.later(hold - 10)
    await home.recompute()
    _holding(home)
    await _start(home, start)
    _holding(home)
    await _ends_in(home, 10)


async def test_a_crash_inside_the_startup_hold_keeps_the_first_starts_end(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """The first start's end is written when that start is done, so a crash later in the hold,
    which writes nothing on the way down, cannot lose it."""
    home = await _left_on(hass, freezer, None)
    await _sensor_drops(home)
    await _start(home, "restart")
    await home.later(80)
    await home.recompute()
    _holding(home)
    await _start(home, "crash")
    _holding(home)
    await _ends_in(home, 10)


@pytest.mark.parametrize("start", STARTS)
async def test_starts_every_40_s_do_not_carry_the_hold_past_the_first_starts_90_s(
    hass: HomeAssistant, freezer: Any, start: str,
) -> None:
    home = await _left_on(hass, freezer, None)
    await _sensor_drops(home)
    for _ in range(2):
        await _start(home, start)
        await home.later(40)
    await _start(home, start)
    _holding(home)
    await _ends_in(home, 10)


@pytest.mark.parametrize("start", STARTS)
@pytest.mark.parametrize("grace", [None, 1, 2])
async def test_a_start_after_the_hold_ran_out_stays_without_a_reading(
    hass: HomeAssistant, freezer: Any, start: str, grace: int | None,
) -> None:
    """The first start's hold ran out and parked the head. A second start 80 seconds after the
    first, and every moment after it, finds the room with no reading."""
    home = await _left_on(hass, freezer, grace)
    await _sensor_drops(home)
    await _start(home, start)
    await home.later(80)
    await home.recompute()
    if grace == 1:
        _invalid(home)
    else:
        _holding(home)
    await _start(home, start)
    for _ in range(12):
        await home.later(10)
        await home.recompute()
        _invalid(home)


@pytest.mark.parametrize("start", STARTS)
async def test_a_head_turned_on_again_gets_no_second_startup_hold_for_the_same_loss(
    hass: HomeAssistant, freezer: Any, start: str,
) -> None:
    """The first start's hold ran out and parked the head. Ten minutes later someone turns the
    head on at the wall while Home Assistant is down, and no reading has arrived: the restart
    does not hold the same old reading for another 90 seconds."""
    home = await _left_on(hass, freezer, None)
    await _sensor_drops(home)
    await _start(home, start)
    await home.later(HOLD)
    await home.recompute()
    _invalid(home)
    await home.later(600)
    async with stopped(hass, home.entry):
        home.heads[0].person(mode=HVACMode.HEAT)
        await hass.async_block_till_done()
        assert home.shows()[0] == "heat"
    for _ in range(3):
        await home.recompute()
        assert home.row()["sensor_health"] == HEALTH_INVALID
        assert home.row()["temp"] is None
        await home.later(10)


@pytest.mark.parametrize("start", STARTS)
async def test_a_head_out_of_sight_through_two_starts_is_held_from_the_first(
    hass: HomeAssistant, freezer: Any, start: str,
) -> None:
    """A head that is unavailable at a start is judged by the first mode it shows, and the 90
    seconds still run from that start. A second start while it is away does not move them."""
    home = await _left_on(hass, freezer, None)
    await _sensor_drops(home)
    _head_available(home, False)
    await hass.async_block_till_done()
    await _start(home, start)
    await home.later(80)
    await _start(home, start)
    await home.later(5)
    _head_available(home, True)
    await hass.async_block_till_done()
    await home.recompute()
    _holding(home)
    await _ends_in(home, 5)


@pytest.mark.parametrize("start", STARTS)
@pytest.mark.parametrize("seconds", [9, 10])
async def test_only_ten_seconds_of_readings_between_two_starts_earn_a_new_startup_hold(
    hass: HomeAssistant, freezer: Any, start: str, seconds: int,
) -> None:
    """A reading that comes back between two starts and stays ten seconds begins a new loss
    when it goes, and the second start holds that loss for its own 90 seconds. A shorter
    return leaves the first start's end where it was, as it does without a second start."""
    home = await _left_on(hass, freezer, None)
    await _sensor_drops(home)
    await _start(home, start)
    await home.later(30)
    await home.room(0, TARGET)
    assert home.row()["sensor_health"] == HEALTH_HEALTHY
    await home.later(seconds)
    await _sensor_drops(home)
    await home.later(20 - seconds)
    await _start(home, start)
    _holding(home)
    # 50 seconds after the first start: 40 are left of its hold, 90 of a new one.
    await _ends_in(home, HOLD if seconds >= 10 else 40)


@pytest.mark.parametrize("room", [{**ROOM, ZONE_MAX_AGE: 2}, ROOM, LEAVE], ids=["2_min", "360_min", "no_max_age"])
@pytest.mark.parametrize(
    ("start", "lost"),
    [
        ("reload", "before_the_stop"), ("restart", "before_the_stop"),
        ("restart", "while_stopped"), ("restart", "after_a_crash"),
    ],
)
async def test_a_later_single_start_still_gets_its_own_90_seconds(
    hass: HomeAssistant, freezer: Any, start: str, room: dict[str, Any], lost: str,
) -> None:
    """Restart continuity: a start held the reading, the sensor came back and kept reporting,
    and the next start finds it missing again (it went before the stop, or it is still loading
    after one). That start holds the reading for its own 90 seconds. So does a start after a
    crash, which writes nothing on the way down: the reading's return was written when it
    came, where a reading alone waits up to five minutes."""
    home = await _left_on(hass, freezer, None, room)
    await _sensor_drops(home)
    await _start(home, start)
    await home.later(20)
    await home.room(0, TARGET)
    assert home.row()["sensor_health"] in (HEALTH_HEALTHY, HEALTH_CADENCE_UNKNOWN)
    await home.later(60)
    await home.room(0, TARGET)
    await home.later(30)
    if lost == "before_the_stop":
        await _sensor_drops(home)
        await _start(home, start)
    else:
        async with stopped(hass, home.entry, crash=lost == "after_a_crash"):
            hass.states.async_set(SENSORS[0], "unavailable")
        await home.recompute()
    home.forget()
    _holding(home)
    await _ends_in(home, HOLD)


@pytest.mark.parametrize("start", STARTS)
async def test_a_reading_between_two_starts_is_used_at_once(
    hass: HomeAssistant, freezer: Any, start: str,
) -> None:
    """The fix removes hold time only. A reading that returns after the second start is used."""
    home = await _left_on(hass, freezer, None)
    await _sensor_drops(home)
    await _start(home, start)
    await home.later(80)
    await _start(home, start)
    await home.later(5)
    await home.room(0, TARGET)
    assert home.row()["sensor_health"] in (HEALTH_HEALTHY, HEALTH_AWAITING)
    assert home.row()["temp"] == TARGET
    await home.later(HOLD)
    await home.recompute()
    assert home.shows()[0] == "heat"
    assert _modes(home.sent()) == []


# -- the loss record itself (logic.SensorDropout), in wall seconds --------------------------

def _resumed(saved: dict[str, float], started: float) -> SensorDropout:
    """A new start's record: the sensor is missing at ``started``, then the saved one resumes."""
    loss = SensorDropout()
    loss.lost(started)
    loss.resume_recovery(
        SensorRecovery(
            lost_at=saved.get("lost_at"),
            pending_start_at=saved.get("pending_start_at"),
            startup_until=saved.get("startup_until"),
            valid_since=saved.get("valid_since"),
            recovery_until=saved.get("recovery_until"),
        ),
        started,
        None,
    )
    return loss


def test_a_start_alone_holds_for_90_s_from_itself_and_saves_the_loss_and_the_end() -> None:
    """Owner decision: a missing sensor at a start gets 90 seconds from that start, capped by
    the startup grace, whatever the age of the loss."""
    loss = _resumed({"lost_at": 400.0}, 1000.0)
    loss.start_hold(1000.0, None)
    assert loss.hold_until(1000.0, None) == time_approx(1090.0)
    assert loss.hold_until(1089.0, None) == time_approx(1090.0)
    assert loss.hold_until(1090.0, None) is None
    assert loss.recovery() == {"lost_at": time_approx(1000.0), "startup_until": time_approx(1090.0)}

    capped = _resumed({"lost_at": 400.0}, 1000.0)
    capped.start_hold(1000.0, 60.0)
    assert capped.hold_until(1000.0, None) == time_approx(1060.0)
    assert capped.recovery() == {"lost_at": time_approx(1000.0), "startup_until": time_approx(1060.0)}


@pytest.mark.parametrize("second", [1080.0, 1089.0])
def test_a_second_start_keeps_the_first_loss_time_and_the_first_end(second: float) -> None:
    first = _resumed({}, 1000.0)
    first.start_hold(1000.0, None)
    loss = _resumed(first.recovery(), second)
    loss.start_hold(second, None)
    assert loss.lost_at == time_approx(1000.0)
    assert loss.hold_until(second, None) == time_approx(1090.0)
    assert loss.hold_until(1090.0, None) is None
    assert loss.recovery() == first.recovery()


def test_a_second_start_after_the_end_holds_nothing_and_a_longer_grace_changes_nothing() -> None:
    first = _resumed({}, 1000.0)
    first.start_hold(1000.0, 60.0)
    for second in (1060.0, 1080.0, 90000.0):
        loss = _resumed(first.recovery(), second)
        loss.start_hold(second, 300.0)
        assert loss.hold_until(second, None) is None
        assert loss.recovery() == first.recovery()


@pytest.mark.parametrize(
    ("back", "limit", "new_loss"),
    [
        (1030.0, None, True),      # no maximum age: the reading stood until the start
        (1030.0, 9000.0, True),    # inside its maximum age at the start
        (1030.0, 1040.0, True),    # ran out of its maximum age after ten seconds
        (2991.0, None, False),     # stood nine seconds when the start found it gone
        (2990.0, None, True),      # stood ten
        (1030.0, 1039.0, False),   # ran out of its maximum age after nine seconds
    ],
)
def test_a_reading_that_stood_ten_seconds_before_the_start_begins_a_new_loss(
    back: float, limit: float | None, new_loss: bool,
) -> None:
    """The saved record of a start that held (to 1090), then a reading back at ``back`` and
    standing when MXZ stopped. The sensor is missing at the next start, at 3000."""
    saved = {"lost_at": 1000.0, "startup_until": 1090.0, "valid_since": back}
    if limit is not None:
        saved["recovery_until"] = limit
    loss = _resumed(saved, 3000.0)
    loss.start_hold(3000.0, None)
    if new_loss:
        assert loss.hold_until(3000.0, None) == time_approx(3090.0)
        assert loss.recovery() == {"lost_at": time_approx(3000.0), "startup_until": time_approx(3090.0)}
    else:
        assert loss.hold_until(3000.0, None) is None
        assert loss.recovery() == {"lost_at": time_approx(1000.0), "startup_until": time_approx(1090.0)}


def test_a_start_still_waiting_for_the_heads_mode_is_not_dated_again() -> None:
    """The first start saw no head. Its time is what the hold is dated from when a later start
    sees the head's mode."""
    waiting = _resumed({}, 1000.0)
    waiting.await_start_mode(1000.0)
    assert waiting.recovery() == {"lost_at": time_approx(1000.0), "pending_start_at": time_approx(1000.0)}
    loss = _resumed(waiting.recovery(), 1080.0)
    loss.await_start_mode(1080.0)
    assert loss.pending_start_at == time_approx(1000.0)
    loss.start_hold(loss.pending_start_at, None)
    assert loss.hold_until(1085.0, None) == time_approx(1090.0)


def test_a_save_from_before_startup_holds_were_kept_still_gets_its_hold() -> None:
    """An older save has the loss and nothing of a start: the first start after the upgrade
    holds for its own 90 seconds."""
    loss = _resumed({"lost_at": 400.0}, 1000.0)
    loss.await_start_mode(1000.0)
    assert loss.pending_start_at == time_approx(1000.0)
    loss.start_hold(1000.0, None)
    assert loss.hold_until(1000.0, None) == time_approx(1090.0)


@pytest.mark.parametrize(
    ("judged", "health", "returned"),
    [
        ("held", HEALTH_HEALTHY, True),
        ("held", HEALTH_CADENCE_UNKNOWN, True),
        ("waiting", HEALTH_HEALTHY, True),
        ("neither", HEALTH_HEALTHY, False),
    ],
)
def test_only_the_report_that_ends_a_loss_a_start_judged_is_one_to_write_at_once(
    judged: str, health: str, returned: bool,
) -> None:
    """``SensorDropout.reading`` says which report the room record writes at once: the first
    to stand after a loss a start held, or one whose start still waits for the head's mode.
    A loss no start judged has nothing for the next start to decide on."""
    loss = _resumed({}, 1000.0)
    if judged == "held":
        loss.start_hold(1000.0, None)
    elif judged == "waiting":
        loss.await_start_mode(1000.0)
    assert loss.reading(1020.0, health, None) is returned
    # Later reports of the same return are ordinary readings.
    assert loss.reading(1025.0, health, None) is False
    assert loss.reading(1100.0, health, None) is False


def test_a_report_that_proves_nothing_yet_is_not_the_return() -> None:
    """An awaiting report is no evidence of a reading. The first healthy one after it is."""
    loss = _resumed({}, 1000.0)
    loss.start_hold(1000.0, None)
    assert loss.reading(1020.0, HEALTH_AWAITING, None) is False
    assert loss.reading(1030.0, HEALTH_HEALTHY, None) is True


def test_a_new_loss_after_the_return_has_no_startup_hold_to_end() -> None:
    loss = _resumed({}, 1000.0)
    loss.start_hold(1000.0, None)
    assert loss.reading(1020.0, HEALTH_HEALTHY, None) is True
    loss.lost(1025.0)
    assert loss.reading(1027.0, HEALTH_HEALTHY, None) is True  # a short return: the same held loss
    loss.lost(1040.0)
    assert loss.reading(1050.0, HEALTH_HEALTHY, None) is False  # ten seconds stood: a new loss, not held
