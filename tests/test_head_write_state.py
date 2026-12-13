"""head_writes.HeadWriteState called directly: no pytest-homeassistant.

The one-write record of a head (one-write PR 1): at most one unconfirmed write of MXZ's per head
(``pending``), what the head last showed (``confirmed``), displaced and refused writes that can
still land (``preempted``, ``refused``), the two-speed fan echo memory (``fan``) and a cloud
head's confirm wait (``cloud``). Nothing in the integration calls it yet. Each expectation is
worked by hand from invented values on invented heads.
"""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from custom_components.mxz_coordinator.grid import Grid
from custom_components.mxz_coordinator.head_writes import (
    CLOUD_STALE,
    EXTERNAL,
    FAN_SEED,
    MXZ_ECHO,
    NO_CHANGE,
    STALE_BASELINE,
    CloudWindowState,
    Copy,
    FanEchoState,
    HeadSnapshot,
    HeadWriteState,
    PendingWrite,
    classify_report,
    cloud_batch_sent,
    expire_write,
    head_reading,
    issue_or_extend_pending,
    mark_pressed,
    next_deadline,
    reconcile_startup,
    refuse_write,
    write_state_from_legacy,
    write_state_record,
    write_state_restored,
    write_states_of,
)
from custom_components.mxz_coordinator.parked_setpoint import ECHO_TIMEOUT
from tests.clocks import time_approx

F = "°F"
PLAIN = Grid(system_unit=F, target_step=1.0, clamp_min=59.0, clamp_max=88.0)
# A 0.5 °C head in a °F house: a write of 70 °F latches 21.0 °C and reads back as 69.8 °F.
CN105 = Grid(system_unit=F, target_step=1.0, clamp_min=59.0, clamp_max=88.0, native_step=0.5, native_unit="°C")
WALL = 1_800_000_000.0
ESPHOME_TEMP = frozenset({"temperature"})


def shows(
    mode: str | None = None, temperature: float | None = None, *,
    low: float | None = None, high: float | None = None, fan: str | None = None,
) -> dict[str, Any]:
    """A head's reading, field by field (``head_reading``'s shape)."""
    return {
        "hvac_mode": mode, "temperature": temperature,
        "target_temp_low": low, "target_temp_high": high, "fan": fan,
    }


def issue(
    state: HeadWriteState, payload: dict[str, Any], shown: dict[str, Any], *, at: float = 0.0,
    kind: str = "delivery", grid: Grid = PLAIN, delivery: int | None = None,
    unsent: frozenset[str] = frozenset(), manual: bool = False,
):
    return issue_or_extend_pending(
        state, payload, shown=shown, grid=grid, kind=kind, now=at, now_wall=WALL + at,
        delivery_id=delivery, unsent_fields=unsent, manual=manual,
    )


def report(
    state: HeadWriteState, reading: dict[str, Any], *, at: float, grid: Grid = PLAIN,
    previous: dict[str, Any] | None = None,
):
    return classify_report(state, reading, previous=previous, grid=grid, now=at, now_wall=WALL + at)


def displaced(state: HeadWriteState) -> dict[str, list[tuple[Any, float]]]:
    """Each displaced write a report can still match, as (value, deadline), without its copy
    group and call number (the refusal tests check those)."""
    return {name: [(value, until) for value, until, *_rest in kept] for name, kept in state.preempted.items()}


def counts(pending: PendingWrite) -> dict[str, int]:
    """How often each field of the write in flight that went out more than once went out (the
    deadline and call of each copy are in ``pending.copies``)."""
    return {name: pending.copies_of(name) for name in pending.written if pending.copies_of(name) > 1}


def cooling_with(temperature: float, fan: str | None = None) -> HeadWriteState:
    """A head MXZ saw cooling at ``temperature`` (``confirmed``), with no write in flight."""
    return HeadWriteState(
        confirmed=HeadSnapshot(hvac_mode="cool", temperature=temperature),
        fan=FanEchoState(last=fan, prior=fan),
    )


# What a head shows -------------------------------------------------------------------------


def test_a_reading_is_each_field_the_head_shows() -> None:
    attributes = {"temperature": "70.0", "target_temp_low": None, "fan_mode": "low", "x": 1}
    assert head_reading("cool", attributes) == shows("cool", 70.0, fan="low")
    assert head_reading("unavailable", attributes) == shows()
    assert head_reading(None, attributes) == shows()
    assert head_reading("cool", {"fan_mode": 3}) == shows("cool")


def test_a_host_gets_one_map_of_records_made_on_first_use() -> None:
    host = SimpleNamespace()
    states = write_states_of(host)
    assert states["climate.a"] == HeadWriteState()
    assert write_states_of(host) is states
    assert host._write_states is states


def test_a_pending_write_is_never_empty() -> None:
    base = HeadSnapshot()
    with pytest.raises(ValueError):
        PendingWrite({}, base, frozenset(), 0.0, WALL, 60.0, "delivery")
    with pytest.raises(ValueError):
        PendingWrite({"temperature": 70.0}, base, frozenset(), 0.0, WALL, 60.0, "delivery")
    with pytest.raises(ValueError):
        PendingWrite({"temperature": 70.0}, base, frozenset({"fan"}), 0.0, WALL, 60.0, "delivery")
    with pytest.raises(ValueError):
        PendingWrite({"vane": "up"}, base, frozenset({"vane"}), 0.0, WALL, 60.0, "delivery")
    with pytest.raises(ValueError):
        PendingWrite({"temperature": 70.0}, base, frozenset({"temperature"}), 0.0, WALL, 60.0, "guess")
    # Each kept field went out at least once, every copy ends by the write's deadline, the one
    # that ends first first, and a field only of the write's own single copy is not kept.
    for copies in (
        {"temperature": ()},
        {"temperature": (Copy(60.0, 0),)},
        {"fan": (Copy(30.0, 1),)},
        {"temperature": (Copy(61.0, 1),)},
        {"temperature": (Copy(50.0, 2), Copy(40.0, 1))},
    ):
        with pytest.raises(ValueError):
            PendingWrite(
                {"temperature": 70.0}, base, frozenset({"temperature"}), 0.0, WALL, 60.0, "delivery", copies=copies,
            )
    two = PendingWrite(
        {"temperature": 70.0}, base, frozenset({"temperature"}), 0.0, WALL, 60.0, "delivery",
        copies={"temperature": (Copy(40.0, 1), Copy(60.0, 2))},
    )
    assert two.copies_of("temperature") == 2 and two.field_copies("temperature")[0] == Copy(time_approx(40.0), 1)
    # A copy group is numbered only for a field the write holds.
    with pytest.raises(ValueError):
        PendingWrite(
            {"temperature": 70.0}, base, frozenset({"temperature"}), 0.0, WALL, 60.0, "delivery", groups={"fan": 1},
        )
    assert PendingWrite(
        {"temperature": 70.0}, base, frozenset({"temperature"}), 0.0, WALL, 60.0, "delivery",
        groups={"temperature": 1},
    ).group_of("temperature") == 1


def test_a_write_of_an_unknown_kind_is_refused_before_it_touches_the_record() -> None:
    state = cooling_with(70.0)
    with pytest.raises(ValueError):
        issue(state, {"temperature": 72.0}, shows("cool", 70.0), kind="guess")
    assert state == cooling_with(70.0)


# A write and its echo, per head kind --------------------------------------------------------


def test_an_esphome_write_waits_only_on_the_setpoint_it_changes() -> None:
    state = cooling_with(70.0)
    issued = issue(
        state, {"hvac_mode": "cool", "temperature": 72.0}, shows("cool", 70.0, fan="low"),
        at=5.0, unsent=ESPHOME_TEMP,
    )
    pending = state.pending
    assert pending is not None
    # The head already shows cool: only the setpoint is in flight, so no mode is owed.
    assert dict(pending.written) == {"temperature": 72.0}
    assert pending.unconfirmed == {"temperature"}
    assert pending.baseline == HeadSnapshot(hvac_mode="cool", temperature=70.0)
    assert pending.deadline == time_approx(5.0 + ECHO_TIMEOUT)
    assert pending.unsent_fields == ESPHOME_TEMP
    assert dict(issued.fields) == {"temperature": 72.0}
    assert not state.mode_owed()

    seen = report(state, shows("cool", 72.0, fan="low"), at=5.6)
    assert seen.field_actors["temperature"] == MXZ_ECHO
    assert seen.field_actors["hvac_mode"] == STALE_BASELINE
    assert seen.confirmed_now and seen.changed
    assert state.pending is None
    assert state.confirmed == HeadSnapshot(hvac_mode="cool", temperature=72.0)
    assert state.last_confirmed_wall == time_approx(WALL + 5.6)


def test_a_write_of_what_the_head_shows_puts_nothing_in_flight() -> None:
    state = HeadWriteState()
    issued = issue(state, {"hvac_mode": "cool", "temperature": 70.0}, shows("cool", 70.0), at=1.0)
    assert state.pending is None
    assert dict(issued.fields) == {}
    # What it showed is now what MXZ last saw.
    assert state.confirmed == HeadSnapshot(hvac_mode="cool", temperature=70.0)


def test_a_dual_setpoint_echo_compares_on_the_heads_grid() -> None:
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="heat_cool", target_temp_low=62.0, target_temp_high=78.0))
    issue(
        state, {"hvac_mode": "heat_cool", "target_temp_low": 64.0, "target_temp_high": 76.0},
        shows("heat_cool", low=62.0, high=78.0), grid=CN105,
    )
    assert state.pending is not None
    assert state.pending.unconfirmed == {"target_temp_low", "target_temp_high"}
    # 64 °F latches 18.0 °C (64.4 °F); 76 °F latches 24.5 °C (76.1 °F).
    seen = report(state, shows("heat_cool", low=64.4, high=76.1), at=0.8, grid=CN105)
    assert seen.field_actors["target_temp_low"] == MXZ_ECHO
    assert seen.field_actors["target_temp_high"] == MXZ_ECHO
    assert state.pending is None
    assert state.confirmed.target_temp_low == 64.4


def test_the_calls_of_one_delivery_make_one_write() -> None:
    """A head that takes the mode and the setpoint in two calls: both are one write in flight."""
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="off", temperature=66.0))
    issue(state, {"hvac_mode": "heat"}, shows("off", 66.0), at=0.0, delivery=7)
    issue(state, {"temperature": 70.0}, shows("off", 66.0), at=0.2, delivery=7)
    pending = state.pending
    assert pending is not None
    assert dict(pending.written) == {"hvac_mode": "heat", "temperature": 70.0}
    assert pending.deadline == time_approx(0.2 + ECHO_TIMEOUT)
    assert state.preempted == {}
    assert state.mode_owed()

    first = report(state, shows("heat", 66.0), at=0.5)
    assert first.field_actors == {"hvac_mode": MXZ_ECHO, "temperature": STALE_BASELINE}
    assert not first.confirmed_now
    assert state.pending is not None and state.pending.unconfirmed == {"temperature"}
    assert not state.mode_owed()
    assert report(state, shows("heat", 70.0), at=0.9).confirmed_now
    assert state.confirmed == HeadSnapshot(hvac_mode="heat", temperature=70.0)


def test_a_confirmed_write_wakes_a_deferred_plan() -> None:
    state = cooling_with(70.0)
    issue(state, {"temperature": 72.0}, shows("cool", 70.0))
    state.desired_deferred = True
    assert not report(state, shows("cool", 70.0), at=0.3).refresh
    assert state.desired_deferred
    seen = report(state, shows("cool", 72.0), at=0.6)
    assert seen.refresh
    assert not state.desired_deferred


# Expiry -----------------------------------------------------------------------------------


def test_a_lost_write_expires_and_what_the_head_showed_stays() -> None:
    state = cooling_with(70.0)
    issue(state, {"temperature": 72.0}, shows("cool", 70.0), at=10.0)
    state.desired_deferred = True
    assert next_deadline(state) == time_approx(10.0 + ECHO_TIMEOUT)

    early = expire_write(state, now=69.9)
    assert not early.changed and early.dropped is None and not early.refresh
    gone = expire_write(state, now=70.0)
    assert gone.changed and gone.refresh
    assert gone.dropped is not None and dict(gone.dropped.written) == {"temperature": 72.0}
    assert state.pending is None
    assert state.confirmed == HeadSnapshot(hvac_mode="cool", temperature=70.0)
    assert next_deadline(state) is None
    # A press of the lost value afterwards is a person's.
    assert report(state, shows("cool", 72.0), at=75.0).field_actors["temperature"] == EXTERNAL


def test_a_report_at_the_deadline_reads_after_the_write_expired() -> None:
    """Expiry runs before the report is read: a press right at the deadline is a person's."""
    state = cooling_with(70.0)
    issue(state, {"temperature": 72.0}, shows("cool", 70.0), at=0.0)
    seen = report(state, shows("cool", 72.0), at=ECHO_TIMEOUT)
    assert seen.expired
    assert seen.field_actors["temperature"] == EXTERNAL
    assert state.confirmed.temperature == 70.0


def test_an_unavailable_report_forgets_nothing() -> None:
    state = cooling_with(70.0, fan="low")
    issue(state, {"temperature": 72.0}, shows("cool", 70.0, fan="low"), at=0.0)
    before = (state.pending, state.confirmed, state.fan)
    seen = report(state, shows(), at=5.0)
    assert dict(seen.field_actors) == {}
    assert not seen.changed
    assert (state.pending, state.confirmed, state.fan) == before
    # It comes back having taken the write.
    assert report(state, shows("cool", 72.0, fan="low"), at=12.0).field_actors["temperature"] == MXZ_ECHO


# A person's change --------------------------------------------------------------------------


def test_a_persons_change_waits_for_the_adopt_hold_to_count() -> None:
    state = cooling_with(70.0)
    first = report(state, shows("cool", 68.0), at=1.0)
    assert first.field_actors == {"hvac_mode": NO_CHANGE, "temperature": EXTERNAL}
    assert not first.changed
    assert state.confirmed.temperature == 70.0
    # A report of something else during the hold: still a person's, still not taken.
    assert report(state, shows("cool", 68.0), at=3.0).field_actors["temperature"] == EXTERNAL
    assert state.confirmed.temperature == 70.0

    assert mark_pressed(state, ("temperature",), shows("cool", 68.0), PLAIN)
    assert state.confirmed.temperature == 68.0
    assert report(state, shows("cool", 68.0), at=7.0).field_actors["temperature"] == NO_CHANGE


def test_a_press_on_a_field_mxz_never_wrote_leaves_it_unknown() -> None:
    state = HeadWriteState()
    assert report(state, shows("cool", 68.0), at=1.0).field_actors["temperature"] == EXTERNAL
    assert not mark_pressed(state, ("temperature", "hvac_mode"), shows("cool", 68.0), PLAIN)
    assert state.confirmed == HeadSnapshot()


def test_a_press_of_what_mxz_has_in_flight_is_not_taken_as_a_person() -> None:
    state = cooling_with(70.0)
    issue(state, {"temperature": 72.0}, shows("cool", 70.0))
    assert not mark_pressed(state, ("temperature",), shows("cool", 72.0), PLAIN)
    assert state.confirmed.temperature == 70.0
    assert mark_pressed(state, ("temperature",), shows("cool", None), PLAIN) is False


def test_the_value_before_a_write_is_its_baseline_only_while_that_field_is_in_flight() -> None:
    state = cooling_with(70.0, fan="low")
    issue(state, {"temperature": 72.0}, shows("cool", 70.0, fan="low"), delivery=1)
    issue(state, {"fan_mode": "medium"}, shows("cool", 70.0, fan="low"), delivery=1)
    # The head has not moved yet: its old setpoint is the write's baseline, not a press.
    assert report(state, shows("cool", 70.0, fan="low"), at=0.2).field_actors["temperature"] == STALE_BASELINE
    assert report(state, shows("cool", 72.0, fan="low"), at=0.5).field_actors["temperature"] == MXZ_ECHO
    pending = state.pending
    assert pending is not None and pending.unconfirmed == {"fan"}
    # Now only the fan waits: a press back to 70 is a person's, baseline or not.
    assert report(state, shows("cool", 70.0, fan="low"), at=2.0).field_actors["temperature"] == EXTERNAL


def test_an_adopted_press_clears_the_baseline_of_a_write_still_in_flight() -> None:
    state = cooling_with(70.0)
    issue(state, {"temperature": 72.0}, shows("cool", 70.0))
    assert report(state, shows("cool", 68.0), at=1.0).field_actors["temperature"] == EXTERNAL
    assert mark_pressed(state, ("temperature",), shows("cool", 68.0), PLAIN)
    pending = state.pending
    assert pending is not None and pending.baseline_cleared == {"temperature"}
    assert state.confirmed.temperature == 68.0
    # A press back to the write's baseline is a person's now.
    assert report(state, shows("cool", 70.0), at=8.0).field_actors["temperature"] == EXTERNAL
    # MXZ's slow write landing after the adoption is still MXZ's.
    assert report(state, shows("cool", 72.0), at=20.0).field_actors["temperature"] == MXZ_ECHO
    assert state.pending is None


def test_a_setpoint_on_a_half_degree_head_compares_on_its_grid() -> None:
    state = cooling_with(72.0)
    issue(state, {"temperature": 70.0}, shows("cool", 72.0), grid=CN105)
    assert report(state, shows("cool", 69.8), at=0.4, grid=CN105).field_actors["temperature"] == MXZ_ECHO
    assert state.confirmed.temperature == 69.8
    # The raw value read back: no change.
    assert report(state, shows("cool", 70.0), at=5.0, grid=CN105).field_actors["temperature"] == NO_CHANGE
    # A person moves it to 72 and the hold takes it; a press back to 69.8 is a person's.
    assert report(state, shows("cool", 72.0), at=9.0, grid=CN105).field_actors["temperature"] == EXTERNAL
    mark_pressed(state, ("temperature",), shows("cool", 72.0), CN105)
    assert report(state, shows("cool", 69.8), at=20.0, grid=CN105).field_actors["temperature"] == EXTERNAL


# The fan ----------------------------------------------------------------------------------


def test_a_fan_echo_keeps_the_speed_before_it() -> None:
    """A provisional auto followed by a late report of the speed before it is no hold."""
    state = cooling_with(72.0, fan="high")
    issue(state, {"fan_mode": "auto"}, shows("cool", 72.0, fan="high"), at=0.0)
    assert state.fan == FanEchoState(last="auto", prior="high")
    assert state.pending is not None and dict(state.pending.written) == {"fan": "auto"}
    assert report(state, shows("cool", 72.0, fan="auto"), at=0.5).field_actors["fan"] == MXZ_ECHO
    assert state.pending is None
    assert state.fan == FanEchoState(last="auto", prior="high")
    assert report(state, shows("cool", 72.0, fan="high"), at=2.0).field_actors["fan"] == STALE_BASELINE
    assert report(state, shows("cool", 72.0, fan="auto"), at=3.0).field_actors["fan"] == MXZ_ECHO
    assert report(state, shows("cool", 72.0, fan="medium"), at=4.0).field_actors["fan"] == EXTERNAL


def test_a_first_fan_reading_with_no_memory_is_a_seed() -> None:
    state = cooling_with(72.0)
    assert report(state, shows("cool", 72.0, fan="low"), at=1.0).field_actors["fan"] == FAN_SEED
    issue(state, {"temperature": 70.0}, shows("cool", 72.0, fan="low"))
    assert report(state, shows("cool", 72.0, fan="low"), at=2.0).field_actors["fan"] == FAN_SEED


def test_a_rewrite_of_the_speed_already_commanded_rolls_nothing() -> None:
    state = cooling_with(72.0, fan="medium")
    state.fan = FanEchoState(last="medium", prior="low", own_speeds=("low", "medium"))
    issue(state, {"fan_mode": "medium"}, shows("cool", 72.0, fan="low"))
    assert state.fan == FanEchoState(last="medium", prior="low", own_speeds=("low", "medium"))
    issue(state, {"fan_mode": "high"}, shows("cool", 72.0, fan="low"), delivery=None)
    assert state.fan == FanEchoState(last="high", prior="medium", own_speeds=("low", "medium"))
    # With no memory yet, a write starts it from itself.
    fresh = HeadWriteState()
    issue(fresh, {"fan_mode": "low"}, shows("cool", 72.0))
    assert fresh.fan == FanEchoState(last="low", prior="low")


def test_a_persons_fan_pick_on_the_thermostat_is_never_mxzs_write() -> None:
    state = cooling_with(72.0, fan="low")
    issue(state, {"fan_mode": "medium"}, shows("cool", 72.0, fan="low"))
    state.desired_deferred = True
    picked = issue(state, {"fan_mode": "quiet"}, shows("cool", 72.0, fan="low"), manual=True)
    # The fan-only write MXZ had in flight is gone, and the plan it held back may run.
    assert state.pending is None
    assert picked.refresh and dict(picked.fields) == {}
    assert not state.desired_deferred
    assert state.fan == FanEchoState(last="medium", prior="low")
    assert report(state, shows("cool", 72.0, fan="quiet"), at=0.5).field_actors["fan"] == EXTERNAL


def test_a_persons_fan_pick_leaves_the_setpoint_in_flight() -> None:
    state = cooling_with(70.0, fan="low")
    issue(state, {"temperature": 72.0}, shows("cool", 70.0, fan="low"), delivery=3)
    issue(state, {"fan_mode": "medium"}, shows("cool", 70.0, fan="low"), delivery=3)
    picked = issue(state, {"fan_mode": "high"}, shows("cool", 70.0, fan="low"), manual=True)
    assert not picked.refresh
    pending = state.pending
    assert pending is not None
    assert dict(pending.written) == {"temperature": 72.0}
    assert pending.unconfirmed == {"temperature"}
    # With nothing in flight it changes nothing.
    idle = cooling_with(70.0, fan="low")
    assert not issue(idle, {"fan_mode": "high"}, shows("cool", 70.0, fan="low"), manual=True).refresh
    assert idle.pending is None


def test_a_restart_lets_the_same_speed_be_sent_once_more() -> None:
    """A fan write restored after a restart may be sent again once; it rolls nothing."""
    state = cooling_with(72.0, fan="auto")
    state.fan = FanEchoState(last="auto", prior="high")
    state.pending = PendingWrite(
        {"fan": "auto"}, HeadSnapshot(), frozenset({"fan"}), 0.0, WALL, ECHO_TIMEOUT, "delivery",
        from_restart=True,
    )
    issued = issue(state, {"fan_mode": "auto"}, shows("cool", 72.0, fan="high"), at=30.0, delivery=4)
    pending = state.pending
    assert pending is not None
    assert not pending.from_restart
    assert pending.deadline == time_approx(30.0 + ECHO_TIMEOUT)
    assert pending.delivery_id == 4
    assert state.fan == FanEchoState(last="auto", prior="high")
    assert dict(issued.fields) == {"fan": "auto"}
    # Each copy keeps its own call's deadline and number (0: restored at the start).
    assert pending.copies == {"fan": (Copy(time_approx(ECHO_TIMEOUT), 0), Copy(time_approx(90.0), 1))}
    assert state.preempted == {}
    # Refused, the repeat takes back its own copy; the restored write is still in flight, until
    # the restored copy's deadline.
    refuse_write(state, issued, PLAIN, now=30.0)
    assert state.pending is not None and state.pending.unconfirmed == {"fan"}
    assert state.pending.copies == {"fan": (Copy(time_approx(ECHO_TIMEOUT), 0),)}


def test_a_fan_speed_sent_twice_keeps_both_copies_when_a_stop_carries_it() -> None:
    state = cooling_with(72.0, fan="high")
    state.fan = FanEchoState(last="auto", prior="high")
    state.pending = PendingWrite(
        {"fan": "auto"}, HeadSnapshot(), frozenset({"fan"}), 0.0, WALL, ECHO_TIMEOUT, "delivery",
        from_restart=True,
    )
    repeat = issue(state, {"fan_mode": "auto"}, shows("cool", 72.0, fan="high"), at=10.0)
    issue(state, {"hvac_mode": "off"}, shows("cool", 72.0, fan="high"), at=11.0)
    pending = state.pending
    assert pending is not None
    assert pending.copies == {
        "fan": (Copy(time_approx(ECHO_TIMEOUT), 0), Copy(time_approx(70.0), 1)),
        "hvac_mode": (Copy(time_approx(71.0), 2),),
    }
    # A refusal of the repeat that comes back now still leaves the first copy in flight.
    refuse_write(state, repeat, PLAIN, now=11.0)
    assert state.pending is not None and state.pending.unconfirmed == {"hvac_mode", "fan"}
    assert state.pending.copies == {
        "fan": (Copy(time_approx(ECHO_TIMEOUT), 0),),
        "hvac_mode": (Copy(time_approx(71.0), 2),),
    }


def test_a_fan_speed_shown_again_is_no_landing_and_ends_no_refused_speed() -> None:
    """A start finds the write's fan speed shown; the refused medium may still land. A person
    picks quiet and then high again: no copy of high is left to land, so the refused medium is
    still MXZ's when it shows."""
    record = {
        "v": 1, "confirmed": {"hvac_mode": "cool", "temperature": 70.0},
        "pending": {
            "written": {"temperature": 72.0, "fan": "high"}, "baseline": {"hvac_mode": "cool", "temperature": 70.0},
            "unconfirmed": ["fan", "temperature"], "sent_wall": WALL, "kind": "delivery",
        },
        "refused": {"fan": ["medium"]},
    }
    state = write_state_restored(record, now=0.0, deadline=ECHO_TIMEOUT)
    assert state is not None
    state.fan = FanEchoState(last="high", prior="low")
    assert reconcile_startup(state, shows("cool", 70.0, fan="high"), PLAIN, held=False)
    assert state.pending is not None and state.pending.unconfirmed == {"temperature"}
    report(state, shows("cool", 70.0, fan="quiet"), at=1.0, previous=shows("cool", 70.0, fan="high"))
    report(state, shows("cool", 70.0, fan="high"), at=2.0, previous=shows("cool", 70.0, fan="quiet"))
    assert state.refused == {"fan": [("medium", time_approx(ECHO_TIMEOUT))]}
    seen = report(state, shows("cool", 70.0, fan="medium"), at=3.0, previous=shows("cool", 70.0, fan="high"))
    assert seen.field_actors["fan"] == MXZ_ECHO


# Displacement -----------------------------------------------------------------------------


def test_a_stop_displaces_the_write_in_flight_and_its_echo_stays_mxzs() -> None:
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="heat", temperature=70.0))
    issue(state, {"hvac_mode": "cool", "temperature": 72.0}, shows("heat", 70.0), at=0.0)
    issue(state, {"hvac_mode": "off"}, shows("heat", 70.0), at=2.0)
    pending = state.pending
    assert pending is not None
    assert dict(pending.written) == {"hvac_mode": "off"}
    assert displaced(state) == {
        "hvac_mode": [("cool", time_approx(ECHO_TIMEOUT))],
        "temperature": [(72.0, time_approx(ECHO_TIMEOUT))],
    }
    assert state.mode_owed()
    assert next_deadline(state) == time_approx(ECHO_TIMEOUT)

    late = report(state, shows("cool", 72.0), at=3.0)
    assert late.field_actors == {"hvac_mode": MXZ_ECHO, "temperature": MXZ_ECHO}
    assert state.preempted == {}
    assert state.pending is not None
    assert state.confirmed == HeadSnapshot(hvac_mode="cool", temperature=72.0)
    assert report(state, shows("off", 72.0), at=3.5).confirmed_now
    assert not state.mode_owed()


def test_a_displaced_write_outlives_the_write_that_displaced_it() -> None:
    state = cooling_with(70.0)
    issue(state, {"temperature": 72.0}, shows("cool", 70.0), at=0.0)
    issue(state, {"hvac_mode": "fan_only"}, shows("cool", 70.0), at=1.0)
    assert report(state, shows("fan_only", 70.0), at=1.5).confirmed_now
    # The displaced 72 can still land until its own deadline, and is MXZ's.
    assert displaced(state) == {"temperature": [(72.0, time_approx(ECHO_TIMEOUT))]}
    assert next_deadline(state) == time_approx(ECHO_TIMEOUT)
    assert report(state, shows("fan_only", 72.0), at=30.0).field_actors["temperature"] == MXZ_ECHO
    # Gone once its deadline passes.
    issue(state, {"temperature": 74.0}, shows("fan_only", 72.0), at=31.0)
    issue(state, {"hvac_mode": "off"}, shows("fan_only", 72.0), at=32.0)
    assert expire_write(state, now=31.0 + ECHO_TIMEOUT).changed
    assert state.preempted == {}


def test_a_displacement_carries_the_fan_in_flight_without_rolling_it() -> None:
    state = cooling_with(70.0, fan="low")
    state.fan = FanEchoState(last="auto", prior="low")
    state.pending = PendingWrite(
        {"fan": "auto"}, HeadSnapshot(), frozenset({"fan"}), 0.0, WALL, ECHO_TIMEOUT, "delivery",
        from_restart=True,
    )
    issue(state, {"hvac_mode": "fan_only"}, shows("cool", 70.0, fan="low"), at=3.0)
    pending = state.pending
    assert pending is not None
    assert dict(pending.written) == {"hvac_mode": "fan_only", "fan": "auto"}
    assert pending.unconfirmed == {"hvac_mode", "fan"}
    assert pending.from_restart
    assert state.fan == FanEchoState(last="auto", prior="low")
    assert state.preempted == {}


def test_two_sent_copies_of_one_value_are_two_displaced_writes() -> None:
    """A parked setpoint sent, then sent again as a doubt probe, then displaced: each copy is
    its own entry, so the second echo is not read as a person's."""
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="off", temperature=68.0))
    issue(state, {"temperature": 70.0}, shows("off", 68.0), at=0.0, kind="parked_setpoint", unsent=ESPHOME_TEMP)
    issue(state, {"temperature": 70.0}, shows("off", 68.0), at=20.0, kind="parked_setpoint", unsent=ESPHOME_TEMP)
    assert displaced(state) == {"temperature": [(70.0, time_approx(ECHO_TIMEOUT))]}
    issue(state, {"hvac_mode": "cool", "temperature": 72.0}, shows("off", 68.0), at=25.0)
    assert displaced(state) == {"temperature": [(70.0, time_approx(ECHO_TIMEOUT)), (70.0, time_approx(20.0 + ECHO_TIMEOUT))]}
    assert report(state, shows("off", 70.0), at=26.0).field_actors["temperature"] == MXZ_ECHO
    # The head back at the setpoint it had before the cool write is that write's baseline.
    assert report(state, shows("off", 68.0), at=26.5).field_actors["temperature"] == STALE_BASELINE
    assert report(state, shows("off", 70.0), at=27.0).field_actors["temperature"] == MXZ_ECHO
    assert "temperature" not in state.preempted


def test_displaced_writes_keep_the_newest_four() -> None:
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="off", temperature=60.0))
    for at, value in enumerate((61.0, 62.0, 63.0, 64.0, 65.0, 66.0)):
        issue(state, {"temperature": value}, shows("off", 60.0), at=float(at), kind="parked_setpoint")
    assert [value for value, *_rest in state.preempted["temperature"]] == [62.0, 63.0, 64.0, 65.0]
    assert state.pending is not None and dict(state.pending.written) == {"temperature": 66.0}


def test_the_same_floor_target_again_refreshes_the_write_in_flight() -> None:
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="off", target_temp_low=55.0, target_temp_high=80.0))
    target = {"hvac_mode": "heat_cool", "target_temp_low": 59.0, "target_temp_high": 61.0}
    shown = shows("off", low=55.0, high=80.0)
    issue(state, target, shown, at=0.0, kind="floor_safety")
    issued = issue(state, target, shown, at=30.0, kind="floor_safety", delivery=9)
    pending = state.pending
    assert pending is not None
    assert pending.deadline == time_approx(30.0 + ECHO_TIMEOUT)
    assert pending.sent_at == time_approx(30.0) and pending.delivery_id == 9
    both = (Copy(time_approx(ECHO_TIMEOUT), 1), Copy(time_approx(90.0), 2))
    assert pending.copies == {"hvac_mode": both, "target_temp_low": both, "target_temp_high": both}
    assert state.preempted == {}
    # The repeat sent the whole target, so a refusal of it takes back its copy of each field
    # (test_a_refused_repeat_of_the_write_in_flight_takes_back_its_copy).
    assert dict(issued.fields) == target
    # A different floor target displaces the whole write in flight.
    issue(state, {**target, "target_temp_low": 62.0}, shown, at=40.0, kind="floor_safety")
    # Both copies of it went out, so each can still land, until its own call's deadline.
    assert displaced(state) == {
        "hvac_mode": [("heat_cool", time_approx(60.0)), ("heat_cool", time_approx(90.0))],
        "target_temp_low": [(59.0, time_approx(60.0)), (59.0, time_approx(90.0))],
        "target_temp_high": [(61.0, time_approx(60.0)), (61.0, time_approx(90.0))],
    }


def test_a_field_a_report_did_not_move_shows_no_write_landing() -> None:
    """The head moved to 72 when an earlier copy landed; a report that moves only the fan
    shows nothing new of the setpoint, so the write's own copy is still to come."""
    state = cooling_with(70.0, fan="low")
    issue(state, {"temperature": 72.0}, shows("cool", 70.0, fan="low"), at=0.0)
    issue(state, {"temperature": 72.0}, shows("cool", 70.0, fan="low"), at=10.0, delivery=2)
    first = report(state, shows("cool", 72.0, fan="low"), at=11.0, previous=shows("cool", 70.0, fan="low"))
    assert first.field_actors["temperature"] == MXZ_ECHO
    assert displaced(state) == {"temperature": [(72.0, time_approx(70.0))]}
    fan = report(state, shows("cool", 72.0, fan="high"), at=12.0, previous=shows("cool", 72.0, fan="low"))
    assert fan.field_actors["temperature"] == NO_CHANGE
    assert fan.field_actors["fan"] == EXTERNAL
    assert displaced(state) == {"temperature": [(72.0, time_approx(70.0))]}


def test_known_cost_a_write_no_report_can_show_waits_out_its_deadline() -> None:
    """(cool, 72) goes out and a stop displaces it; the 72 never lands. A write of (cool, 70)
    then goes out, its 70 too, because the displaced 72 can still land. The head shows cool at
    70 at once, but that report's cool is taken by the displaced cool, and its 70 moved nothing,
    so neither shows this write's own copy: the write waits on both until its deadline. Stated
    in WRITE-SUMMARY.md under "Known costs"; what it holds back is the send gate's (PR 4)."""
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="off", temperature=70.0))
    issue(state, {"hvac_mode": "cool", "temperature": 72.0}, shows("off", 70.0), at=0.0)
    issue(state, {"hvac_mode": "off"}, shows("off", 70.0), at=1.0)
    report(state, shows("off", 70.0), at=2.0, previous=shows("off", 70.0))
    issue(state, {"hvac_mode": "cool", "temperature": 70.0}, shows("off", 70.0), at=10.0)
    seen = report(state, shows("cool", 70.0), at=11.0, previous=shows("off", 70.0))
    assert seen.field_actors == {"hvac_mode": MXZ_ECHO, "temperature": STALE_BASELINE}
    assert not seen.confirmed_now
    pending = state.pending
    assert pending is not None and pending.unconfirmed == {"hvac_mode", "temperature"}
    assert pending.deadline == time_approx(10.0 + ECHO_TIMEOUT)
    assert expire_write(state, now=10.0 + ECHO_TIMEOUT).dropped is not None


def test_a_fan_speed_a_report_did_not_move_confirms_nothing() -> None:
    state = cooling_with(70.0, fan="low")
    issue(state, {"fan_mode": "medium"}, shows("cool", 70.0, fan="medium"), at=0.0)
    issue(state, {"fan_mode": "medium"}, shows("cool", 70.0, fan="low"), at=0.0)
    assert state.pending is not None
    seen = report(state, shows("cool", 71.0, fan="medium"), at=1.0, previous=shows("cool", 70.0, fan="medium"))
    assert seen.field_actors["fan"] == MXZ_ECHO
    assert state.pending is not None and state.pending.unconfirmed == {"fan"}


def test_a_write_sent_twice_stays_mxzs_after_its_first_copy_shows() -> None:
    """The first copy shows and confirms the write; the second can still land after a person's
    change, and is MXZ's until the write's deadline."""
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="dry", temperature=66.0))
    issue(state, {"hvac_mode": "fan_only"}, shows("dry", 66.0), at=0.0)
    issue(state, {"hvac_mode": "fan_only"}, shows("dry", 66.0), at=20.0)
    assert report(state, shows("fan_only", 66.0), at=21.0).confirmed_now
    assert displaced(state) == {"hvac_mode": [("fan_only", time_approx(80.0))]}
    assert report(state, shows("heat_cool", 66.0), at=22.0).field_actors["hvac_mode"] == EXTERNAL
    assert report(state, shows("fan_only", 66.0), at=23.0).field_actors["hvac_mode"] == MXZ_ECHO
    assert state.preempted == {}


def test_a_write_sent_twice_and_displaced_is_two_displaced_copies() -> None:
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="fan_only", temperature=66.0))
    issue(state, {"hvac_mode": "off"}, shows("fan_only", 66.0), at=0.0)
    issue(state, {"hvac_mode": "off"}, shows("fan_only", 66.0), at=10.0)
    issue(state, {"hvac_mode": "heat", "temperature": 68.0}, shows("fan_only", 66.0), at=20.0, kind="floor_safety")
    assert displaced(state) == {"hvac_mode": [("off", time_approx(60.0)), ("off", time_approx(70.0))]}


def a_restored_write_of_72_and_auto() -> HeadWriteState:
    """A start restored a write of 72 and auto still in flight; the fan record says auto is
    MXZ's last speed."""
    state = cooling_with(70.0, fan="low")
    state.fan = FanEchoState(last="auto", prior="low")
    state.pending = PendingWrite(
        {"temperature": 72.0, "fan": "auto"}, HeadSnapshot(hvac_mode="cool", temperature=70.0),
        frozenset({"temperature", "fan"}), 0.0, WALL, ECHO_TIMEOUT, "delivery", from_restart=True,
    )
    return state


def test_a_fan_speed_sent_again_after_a_start_is_no_copy_of_the_setpoint() -> None:
    """Only the fan goes out again (the plan's Rule 2b repeat). One 72 ever went out, so once it
    shows, a person's later 72 is the person's."""
    state = a_restored_write_of_72_and_auto()
    issue(state, {"fan_mode": "auto"}, shows("cool", 70.0, fan="low"), at=5.0)
    pending = state.pending
    assert pending is not None and counts(pending) == {"fan": 2}
    assert pending.copies == {
        "temperature": (Copy(time_approx(ECHO_TIMEOUT), 0),),
        "fan": (Copy(time_approx(ECHO_TIMEOUT), 0), Copy(time_approx(65.0), 1)),
    }
    seen = report(state, shows("cool", 72.0, fan="low"), at=6.0, previous=shows("cool", 70.0, fan="low"))
    assert seen.field_actors["temperature"] == MXZ_ECHO
    assert state.preempted == {}
    pressed = report(state, shows("cool", 74.0, fan="low"), at=7.0, previous=shows("cool", 72.0, fan="low"))
    assert pressed.field_actors["temperature"] == EXTERNAL
    mark_pressed(state, ("temperature",), shows("cool", 74.0, fan="low"), PLAIN)
    back = report(state, shows("cool", 72.0, fan="low"), at=8.0, previous=shows("cool", 74.0, fan="low"))
    assert back.field_actors["temperature"] == EXTERNAL


def test_a_call_of_one_delivery_that_sends_a_field_again_is_one_more_copy_of_it() -> None:
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="off", temperature=66.0))
    issue(state, {"hvac_mode": "heat"}, shows("off", 66.0), at=0.0, delivery=4)
    issue(state, {"hvac_mode": "heat", "temperature": 70.0}, shows("off", 66.0), at=0.1, delivery=4)
    pending = state.pending
    assert pending is not None and counts(pending) == {"hvac_mode": 2}
    assert pending.copies == {
        "hvac_mode": (Copy(time_approx(ECHO_TIMEOUT), 1), Copy(time_approx(60.1), 2)),
        "temperature": (Copy(time_approx(60.1), 2),),
    }
    assert report(state, shows("heat", 70.0), at=1.0, previous=shows("off", 66.0)).confirmed_now
    # Two heats went out and one showed: the other can still land, and is MXZ's.
    assert displaced(state) == {"hvac_mode": [("heat", time_approx(0.1 + ECHO_TIMEOUT))]}


def test_a_call_of_one_delivery_that_sends_another_value_displaces_the_first() -> None:
    state = cooling_with(70.0)
    issue(state, {"temperature": 72.0}, shows("cool", 70.0), at=0.0, delivery=5)
    issue(state, {"temperature": 74.0}, shows("cool", 70.0), at=0.1, delivery=5)
    pending = state.pending
    assert pending is not None and dict(pending.written) == {"temperature": 74.0}
    assert displaced(state) == {"temperature": [(72.0, time_approx(ECHO_TIMEOUT))]}
    assert report(state, shows("cool", 72.0), at=1.0, previous=shows("cool", 70.0)).field_actors["temperature"] == MXZ_ECHO


def test_a_call_of_one_delivery_that_sends_another_fan_speed_leaves_the_first_to_the_fan_memory() -> None:
    state = cooling_with(70.0, fan="low")
    issue(state, {"fan_mode": "medium"}, shows("cool", 70.0, fan="low"), at=0.0, delivery=5)
    issue(state, {"fan_mode": "high"}, shows("cool", 70.0, fan="low"), at=0.1, delivery=5)
    pending = state.pending
    assert pending is not None and dict(pending.written) == {"fan": "high"} and counts(pending) == {}
    assert pending.copies == {"fan": (Copy(time_approx(60.1), 2),)}
    assert state.preempted == {}
    assert state.fan == FanEchoState(last="high", prior="medium")
    late = report(state, shows("cool", 70.0, fan="medium"), at=1.0, previous=shows("cool", 70.0, fan="low"))
    assert late.field_actors["fan"] == STALE_BASELINE


def test_displaced_writes_of_a_field_expire_each_at_its_own_deadline() -> None:
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="off", temperature=60.0))
    issue(state, {"temperature": 61.0}, shows("off", 60.0), at=0.0, kind="parked_setpoint")
    issue(state, {"temperature": 62.0}, shows("off", 60.0), at=10.0, kind="parked_setpoint")
    issue(state, {"temperature": 63.0}, shows("off", 60.0), at=20.0, kind="parked_setpoint")
    assert displaced(state) == {"temperature": [(61.0, time_approx(ECHO_TIMEOUT)), (62.0, time_approx(10.0 + ECHO_TIMEOUT))]}
    assert expire_write(state, now=ECHO_TIMEOUT).changed
    assert displaced(state) == {"temperature": [(62.0, time_approx(10.0 + ECHO_TIMEOUT))]}


def test_a_start_that_finds_a_write_sent_twice_shown_keeps_the_other_copy() -> None:
    """Both copies of 72 went out before Home Assistant stopped; the head shows one. The other
    can still land after a person's change, and is MXZ's until the start's echo wait ends."""
    state = cooling_with(70.0)
    issue(state, {"temperature": 72.0}, shows("cool", 70.0), at=0.0, kind="floor_safety")
    issue(state, {"temperature": 72.0}, shows("cool", 70.0), at=5.0, kind="floor_safety")
    restored = write_state_restored(write_state_record(state), now=100.0, deadline=160.0)
    assert restored is not None
    assert reconcile_startup(restored, shows("cool", 72.0), PLAIN, held=False)
    assert restored.pending is None
    assert displaced(restored) == {"temperature": [(72.0, time_approx(160.0))]}


def test_a_parked_setpoint_sent_again_is_never_a_refresh() -> None:
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="off", temperature=68.0))
    issue(state, {"temperature": 70.0}, shows("off", 68.0), at=0.0, kind="parked_setpoint")
    issue(state, {"temperature": 70.0}, shows("off", 68.0), at=30.0, kind="parked_setpoint")
    assert displaced(state) == {"temperature": [(70.0, time_approx(ECHO_TIMEOUT))]}
    assert state.pending is not None and state.pending.deadline == time_approx(30.0 + ECHO_TIMEOUT)


# Refusal ----------------------------------------------------------------------------------


def test_a_refused_esphome_setpoint_leaves_no_trace() -> None:
    state = cooling_with(70.0)
    state.desired_deferred = True
    issued = issue(state, {"hvac_mode": "cool", "temperature": 72.0}, shows("cool", 70.0), unsent=ESPHOME_TEMP)
    assert refuse_write(state, issued, PLAIN, now=0.0)
    assert state.pending is None
    assert state.refused == {} and state.preempted == {}
    assert state.confirmed == HeadSnapshot(hvac_mode="cool", temperature=70.0)
    assert not state.desired_deferred
    assert report(state, shows("cool", 72.0), at=1.0).field_actors["temperature"] == EXTERNAL


def test_a_refused_repeat_of_the_write_in_flight_takes_back_its_copy() -> None:
    """An ESPHome head: a floor run's target sent again and refused. Only the first call went
    out, so its one echo confirms the write and nothing of it is left to land: a refused call
    counts no copy, and a refused setpoint leaves no trace."""
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="off", temperature=55.0))
    target = {"hvac_mode": "heat", "temperature": 60.0}
    shown = shows("off", 55.0)
    issue(state, target, shown, at=0.0, kind="floor_safety", unsent=ESPHOME_TEMP)
    repeat = issue(state, target, shown, at=10.0, kind="floor_safety", unsent=ESPHOME_TEMP)
    assert dict(repeat.fields) == target
    refuse_write(state, repeat, PLAIN, now=10.0)
    pending = state.pending
    assert pending is not None and counts(pending) == {}
    # The first copy is still in flight, until its own deadline.
    assert pending.copies == {
        "hvac_mode": (Copy(time_approx(ECHO_TIMEOUT), 1),),
        "temperature": (Copy(time_approx(ECHO_TIMEOUT), 1),),
    }
    assert pending.unconfirmed == {"hvac_mode", "temperature"}
    # The refused mode may have gone out; the refused setpoint never did.
    assert state.refused == {"hvac_mode": [("heat", time_approx(10.0 + ECHO_TIMEOUT))]}
    assert report(state, shows("heat", 60.0), at=11.0, previous=shown).confirmed_now
    assert state.preempted == {} and state.refused == {}
    assert not state.mode_owed()
    # A person turns the head off and back to heat: both are the person's.
    off = report(state, shows("off", 60.0), at=12.0, previous=shows("heat", 60.0))
    assert off.field_actors["hvac_mode"] == EXTERNAL
    mark_pressed(state, ("hvac_mode",), shows("off", 60.0), PLAIN)
    heat = report(state, shows("heat", 60.0), at=13.0, previous=shows("off", 60.0))
    assert heat.field_actors["hvac_mode"] == EXTERNAL


def test_a_refused_repeat_leaves_the_write_only_until_its_first_copys_deadline() -> None:
    """A floor run's target goes out at t=0 and again at t=10, and the repeat is refused. The
    write's deadline stays where the repeat put it (70), but its fields wait only on the first
    call's copies: the record wakes at 60, and the write is gone then."""
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="off", temperature=55.0))
    target = {"hvac_mode": "heat", "temperature": 60.0}
    issue(state, target, shows("off", 55.0), at=0.0, kind="floor_safety")
    repeat = issue(state, target, shows("off", 55.0), at=10.0, kind="floor_safety")
    state.desired_deferred = True
    assert not refuse_write(state, repeat, PLAIN, now=10.0)
    pending = state.pending
    assert pending is not None and pending.deadline == time_approx(10.0 + ECHO_TIMEOUT)
    assert next_deadline(state) == time_approx(ECHO_TIMEOUT)
    assert not expire_write(state, now=ECHO_TIMEOUT - 0.5).changed
    expiry = expire_write(state, now=ECHO_TIMEOUT)
    assert expiry.changed and expiry.dropped == pending and expiry.refresh
    assert state.pending is None and state.refused == {
        "hvac_mode": [("heat", time_approx(10.0 + ECHO_TIMEOUT))],
        "temperature": [(60.0, time_approx(10.0 + ECHO_TIMEOUT))],
    }


def test_a_refused_repeat_whose_first_copy_showed_while_it_was_out_takes_back_its_copy() -> None:
    """The same floor run as above, but the head shows the target while the repeat's call is
    still out, and only then does the call raise. The echo moved the repeat's copy out of the
    write in flight; the refusal takes it back from there. The setpoint never went out, so it
    leaves nothing; the mode may have, so it is a refused value, which counts no copy."""
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="off", temperature=55.0))
    target = {"hvac_mode": "heat", "temperature": 60.0}
    shown = shows("off", 55.0)
    issue(state, target, shown, at=0.0, kind="floor_safety", unsent=ESPHOME_TEMP)
    repeat = issue(state, target, shown, at=10.0, kind="floor_safety", unsent=ESPHOME_TEMP)
    # The repeat's copies joined the first call's group of each field.
    assert dict(repeat.groups) == {"hvac_mode": 1, "temperature": 1}
    assert report(state, shows("heat", 60.0), at=11.0, previous=shown).confirmed_now
    # The echo showed one copy of each, the first call's, which ends first; the other is a
    # displaced write, still in that group: (value, deadline, group, call).
    assert state.preempted == {
        "hvac_mode": [("heat", time_approx(70.0), 1, 2)],
        "temperature": [(60.0, time_approx(70.0), 1, 2)],
    }
    refuse_write(state, repeat, PLAIN, now=11.0)
    assert state.pending is None
    assert state.preempted == {}
    assert state.refused == {"hvac_mode": [("heat", time_approx(10.0 + ECHO_TIMEOUT))]}
    assert not state.mode_owed()
    assert next_deadline(state) is None
    # A person turns the head off and back to heat: both are the person's.
    off = report(state, shows("off", 60.0), at=12.0, previous=shows("heat", 60.0))
    assert off.field_actors["hvac_mode"] == EXTERNAL
    mark_pressed(state, ("hvac_mode",), shows("off", 60.0), PLAIN)
    heat = report(state, shows("heat", 60.0), at=13.0, previous=shows("off", 60.0))
    assert heat.field_actors["hvac_mode"] == EXTERNAL


def test_a_refused_call_whose_only_copy_showed_while_it_was_out_changes_nothing() -> None:
    """The head showed the call's one copy before the call raised: the refusal has no copy left
    to take back, and what the head showed stays what MXZ last saw."""
    state = cooling_with(70.0)
    issued = issue(state, {"temperature": 72.0}, shows("cool", 70.0), at=0.0)
    assert report(state, shows("cool", 72.0), at=1.0, previous=shows("cool", 70.0)).confirmed_now
    assert not refuse_write(state, issued, PLAIN, now=1.0)
    assert state.pending is None and state.preempted == {} and state.refused == {}
    assert state.confirmed == HeadSnapshot(hvac_mode="cool", temperature=72.0)


def test_a_refused_calls_packet_that_moves_the_head_back_to_what_mxz_last_saw_ends_its_refused_value() -> None:
    """Under the head's lock: a person set the head to heat at 64. A stop's off goes out, and
    the same off again, whose call is still out when the first off shows. A person presses
    cool, which is not adopted, and the repeat's call is refused: its off may have gone out, so
    it is a refused value. Then the repeat's packet lands and moves the head from cool back to
    off, what MXZ last saw. A copy of MXZ's explains that report, so it takes the refused off,
    as a report that a displaced copy explains does. Once a floor run's heat is in flight, a
    person's off is the head back at what MXZ last saw, never an echo of MXZ's: both offs
    MXZ sent have shown."""
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="heat", temperature=64.0))
    issue(state, {"hvac_mode": "off"}, shows("heat", 64.0), at=0.0)
    repeat = issue(state, {"hvac_mode": "off"}, shows("heat", 64.0), at=0.0)
    assert report(state, shows("off", 64.0), at=0.5, previous=shows("heat", 64.0)).confirmed_now
    cool = report(state, shows("cool", 64.0), at=1.0, previous=shows("off", 64.0))
    assert cool.field_actors["hvac_mode"] == EXTERNAL
    assert not refuse_write(state, repeat, PLAIN, now=1.0)
    assert state.refused == {"hvac_mode": [("off", time_approx(ECHO_TIMEOUT))]}
    landed = report(state, shows("off", 64.0), at=2.0, previous=shows("cool", 64.0))
    assert landed.field_actors["hvac_mode"] == MXZ_ECHO
    assert state.refused == {} and state.pending is None and state.preempted == {}
    issue(state, FLOOR_66, shows("off", 64.0), at=3.0, kind="floor_safety")
    fan_only = report(state, shows("fan_only", 64.0), at=4.0, previous=shows("off", 64.0))
    assert fan_only.field_actors["hvac_mode"] == EXTERNAL
    off = report(state, shows("off", 64.0), at=5.0, previous=shows("fan_only", 64.0))
    assert off.field_actors["hvac_mode"] == STALE_BASELINE


@pytest.mark.parametrize("refused_first", [False, True])
def test_a_call_out_under_a_cleanup_off_refused_before_or_after_two_reports(refused_first: bool) -> None:
    """Under the head's lock, the one call that can follow a call still out is a retiring
    coordinator's cleanup off. A head left in fan_only at 64: a floor run's heat 66 is still out
    when the cleanup off displaces it. The head shows heat 66, then off, and the head refuses
    the floor run after both reports, or before either. Reports first: they took the floor
    run's copies, which showed, so the refusal finds nothing. Refusal first: its heat and 66,
    which may have gone out, are refused values, and the reports end them. Either way nothing
    of MXZ's can still land after the off shows, and a person's heat then is the person's."""
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="fan_only", temperature=64.0))
    floor = issue(state, FLOOR_66, shows("fan_only", 64.0), at=0.0, kind="floor_safety")
    issue(state, {"hvac_mode": "off"}, shows("fan_only", 64.0), at=0.5, kind="vane_kick")
    assert displaced(state) == {
        "hvac_mode": [("heat", time_approx(ECHO_TIMEOUT))],
        "temperature": [(66.0, time_approx(ECHO_TIMEOUT))],
    }
    if refused_first:
        assert not refuse_write(state, floor, PLAIN, now=0.5)
        assert state.preempted == {}
        assert state.refused == {
        "hvac_mode": [("heat", time_approx(ECHO_TIMEOUT))],
        "temperature": [(66.0, time_approx(ECHO_TIMEOUT))],
    }
    seen = report(state, shows("heat", 66.0), at=1.0, previous=shows("fan_only", 64.0))
    assert seen.field_actors == {"hvac_mode": MXZ_ECHO, "temperature": MXZ_ECHO}
    assert report(state, shows("off", 66.0), at=2.0, previous=shows("heat", 66.0)).confirmed_now
    if not refused_first:
        assert not refuse_write(state, floor, PLAIN, now=2.0)
    assert state.pending is None and state.preempted == {} and state.refused == {}
    assert state.confirmed == HeadSnapshot(hvac_mode="off", temperature=66.0)
    seen = report(state, shows("heat", 66.0), at=3.0, previous=shows("off", 66.0))
    assert seen.field_actors["hvac_mode"] == EXTERNAL


def a_repeated_off_out_when_its_first_copy_showed(cleanup_at: float) -> tuple[HeadWriteState, Any, Any]:
    """Under the head's lock: a head left in fan_only at 64. A stop's off goes out, and the same
    off again (one copy group), whose call is still out when the first off shows; its copy stays
    a displaced write of that group. A person presses fan_only, and a retiring coordinator's
    cleanup off goes out at ``cleanup_at``: no report can tell it from the repeat's copy, so it
    joins that group. Returns the record, the repeat's call and the cleanup's."""
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="fan_only", temperature=64.0))
    issue(state, {"hvac_mode": "off"}, shows("fan_only", 64.0), at=0.0)
    repeat = issue(state, {"hvac_mode": "off"}, shows("fan_only", 64.0), at=0.0)
    assert report(state, shows("off", 64.0), at=0.5, previous=shows("fan_only", 64.0)).confirmed_now
    assert displaced(state) == {"hvac_mode": [("off", time_approx(ECHO_TIMEOUT))]}
    person = report(state, shows("fan_only", 64.0), at=1.0, previous=shows("off", 64.0))
    assert person.field_actors["hvac_mode"] == EXTERNAL
    cleanup = issue(state, {"hvac_mode": "off"}, shows("fan_only", 64.0), at=cleanup_at, kind="vane_kick")
    assert dict(cleanup.groups) == dict(repeat.groups)
    pending = state.pending
    assert pending is not None and pending.deadline == time_approx(cleanup_at + ECHO_TIMEOUT)
    return state, repeat, cleanup


def a_persons_heat_then_off(state: HeadWriteState, at: float) -> str:
    """A person turns the head to heat, which is adopted, and then off: what the off reads as."""
    heat = report(state, shows("heat", 64.0), at=at, previous=shows("off", 64.0))
    assert heat.field_actors["hvac_mode"] == EXTERNAL
    mark_pressed(state, ("hvac_mode",), shows("heat", 64.0), PLAIN)
    return report(state, shows("off", 64.0), at=at + 0.5, previous=shows("heat", 64.0)).field_actors["hvac_mode"]


def test_a_cleanup_off_whose_copy_the_repeat_refused_after_its_landing_counts_no_copy() -> None:
    """The cleanup's off shows, and the report takes the group's oldest copy, the repeat's. Then
    the repeat's call is refused: the cleanup's copy is the group's last, so it is taken back as
    a refused value. Three offs were sent and two showed; once a person's change is adopted, a
    person's off is the person's."""
    state, repeat, _cleanup = a_repeated_off_out_when_its_first_copy_showed(cleanup_at=1.5)
    seen = report(state, shows("off", 64.0), at=2.0, previous=shows("fan_only", 64.0))
    assert seen.field_actors["hvac_mode"] == MXZ_ECHO
    assert state.preempted == {}
    assert not refuse_write(state, repeat, PLAIN, now=2.0)
    assert state.pending is None and state.preempted == {}
    assert state.refused == {"hvac_mode": [("off", time_approx(1.5 + ECHO_TIMEOUT))]}
    assert a_persons_heat_then_off(state, at=3.0) == EXTERNAL


def test_a_repeat_refused_before_the_cleanup_off_lands_takes_its_own_copy() -> None:
    """The repeat's call is refused before the cleanup's off shows. Its group holds the repeat's
    displaced copy, which can land until 60, and the cleanup's, until 61.5: the refusal takes
    the repeat's own, so the cleanup's off still holds the gate and is MXZ's when it lands. The
    cleanup refused after that finds its group empty."""
    state, repeat, cleanup = a_repeated_off_out_when_its_first_copy_showed(cleanup_at=1.5)
    assert not refuse_write(state, repeat, PLAIN, now=1.5)
    assert state.preempted == {} and state.refused == {"hvac_mode": [("off", time_approx(ECHO_TIMEOUT))]}
    pending = state.pending
    assert pending is not None and pending.unconfirmed == {"hvac_mode"}
    assert report(state, shows("off", 64.0), at=2.0, previous=shows("fan_only", 64.0)).confirmed_now
    assert state.refused == {}
    assert not refuse_write(state, cleanup, PLAIN, now=2.0)
    assert state.pending is None and state.preempted == {} and state.refused == {}
    assert a_persons_heat_then_off(state, at=3.0) == EXTERNAL


def test_a_cleanup_off_that_outlives_the_refused_repeats_copy_is_still_mxzs() -> None:
    """The cleanup's off goes out at t=40, the repeat's call is refused, and a person's heat is
    adopted (which ends the refused off). The repeat's copy could land only until 60; the
    cleanup's off shows at t=65, within its own echo wait, and is MXZ's."""
    state, repeat, _cleanup = a_repeated_off_out_when_its_first_copy_showed(cleanup_at=40.0)
    refuse_write(state, repeat, PLAIN, now=40.0)
    assert state.refused == {"hvac_mode": [("off", time_approx(ECHO_TIMEOUT))]}
    heat = report(state, shows("heat", 64.0), at=41.0, previous=shows("fan_only", 64.0))
    assert heat.field_actors["hvac_mode"] == EXTERNAL
    mark_pressed(state, ("hvac_mode",), shows("heat", 64.0), PLAIN)
    assert state.refused == {}
    seen = report(state, shows("off", 64.0), at=65.0, previous=shows("heat", 64.0))
    assert seen.field_actors["hvac_mode"] == MXZ_ECHO and seen.confirmed_now


def test_a_cleanup_off_refused_too_leaves_one_refused_off() -> None:
    """The cleanup's off shows and both calls are refused after it: the first refusal takes the
    group's last copy, the second finds the group empty. The repeat's off may still have gone
    out: it is a refused value until 61.5. After a person's fan_only that was not adopted, an
    off moves the head back to what MXZ last saw, and the refused off explains it: the report
    takes it, as the repeat's packet landing would. Once a person's heat is adopted, an off is
    the person's."""
    state, repeat, cleanup = a_repeated_off_out_when_its_first_copy_showed(cleanup_at=1.5)
    assert report(state, shows("off", 64.0), at=2.0, previous=shows("fan_only", 64.0)).field_actors["hvac_mode"] == MXZ_ECHO
    refuse_write(state, repeat, PLAIN, now=2.0)
    refuse_write(state, cleanup, PLAIN, now=2.0)
    assert state.pending is None and state.preempted == {}
    assert state.refused == {"hvac_mode": [("off", time_approx(1.5 + ECHO_TIMEOUT))]}
    fan_only = report(state, shows("fan_only", 64.0), at=2.5, previous=shows("off", 64.0))
    assert fan_only.field_actors["hvac_mode"] == EXTERNAL
    assert report(state, shows("off", 64.0), at=3.0, previous=shows("fan_only", 64.0)).field_actors["hvac_mode"] == MXZ_ECHO
    assert state.refused == {}
    assert a_persons_heat_then_off(state, at=4.0) == EXTERNAL


def test_a_refused_off_whose_copy_showed_leaves_a_cleanup_off_sent_after_it() -> None:
    """Under the head's lock: a stop's off goes out and shows while its call is still out, a
    person presses fan_only, and a retiring coordinator's cleanup off goes out. No copy of off
    could still land when it went out, so it opens a group of its own. The stop's call is then
    refused: its group is empty, and the cleanup's off stays in flight and is MXZ's when it
    shows. A refusal that matched by value would have taken the cleanup's copy."""
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="fan_only", temperature=64.0))
    stop = issue(state, {"hvac_mode": "off"}, shows("fan_only", 64.0), at=0.0)
    assert report(state, shows("off", 64.0), at=0.5, previous=shows("fan_only", 64.0)).confirmed_now
    assert report(state, shows("fan_only", 64.0), at=1.0, previous=shows("off", 64.0)).field_actors["hvac_mode"] == EXTERNAL
    cleanup = issue(state, {"hvac_mode": "off"}, shows("fan_only", 64.0), at=1.5, kind="vane_kick")
    assert dict(cleanup.groups) != dict(stop.groups)
    assert not refuse_write(state, stop, PLAIN, now=1.5)
    assert state.refused == {} and state.preempted == {}
    pending = state.pending
    assert pending is not None and pending.unconfirmed == {"hvac_mode"}
    seen = report(state, shows("off", 64.0), at=2.0, previous=shows("fan_only", 64.0))
    assert seen.field_actors["hvac_mode"] == MXZ_ECHO and seen.confirmed_now


def test_a_cleanup_off_over_a_delivery_that_sends_a_setpoint_and_then_off_joins_the_offs_group() -> None:
    """One delivery sends 66 and then off, and its off call is still out when a retiring
    coordinator's cleanup off goes out: the cleanup displaces the delivery's write and joins
    its off's group. The head shows off, which takes the delivery's displaced copy; the
    delivery's off call is then refused, and its group's copy left, the cleanup's, is taken
    back as a refused value. Once a person's heat is adopted, a person's off is the person's."""
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="heat", temperature=64.0))
    issue(state, {"temperature": 66.0}, shows("heat", 64.0), at=0.0, delivery=9)
    off = issue(state, {"hvac_mode": "off"}, shows("heat", 64.0), at=0.1, delivery=9)
    cleanup = issue(state, {"hvac_mode": "off"}, shows("heat", 64.0), at=0.5, kind="vane_kick")
    assert dict(cleanup.groups) == dict(off.groups)
    # Each displaced copy keeps its own call's deadline: the 66 went out at t=0.
    assert displaced(state) == {
        "hvac_mode": [("off", time_approx(0.1 + ECHO_TIMEOUT))],
        "temperature": [(66.0, time_approx(ECHO_TIMEOUT))],
    }
    seen = report(state, shows("off", 64.0), at=1.0, previous=shows("heat", 64.0))
    assert seen.field_actors["hvac_mode"] == MXZ_ECHO
    assert not refuse_write(state, off, PLAIN, now=1.0)
    assert state.pending is None
    assert state.refused == {"hvac_mode": [("off", time_approx(0.5 + ECHO_TIMEOUT))]}
    assert displaced(state) == {"temperature": [(66.0, time_approx(ECHO_TIMEOUT))]}
    heat = report(state, shows("heat", 64.0), at=2.0, previous=shows("off", 64.0))
    assert heat.field_actors["hvac_mode"] == EXTERNAL
    mark_pressed(state, ("hvac_mode",), shows("heat", 64.0), PLAIN)
    assert report(state, shows("off", 64.0), at=3.0, previous=shows("heat", 64.0)).field_actors["hvac_mode"] == EXTERNAL


def test_a_cleanup_off_that_shows_after_the_repeats_copy_ended_is_mxzs() -> None:
    """The cleanup's off goes out at t=40 and shows at t=65, after the repeat's displaced copy
    could no longer land (60): it is the cleanup's own echo, and the repeat's refusal after it
    finds nothing to take back."""
    state, repeat, _cleanup = a_repeated_off_out_when_its_first_copy_showed(cleanup_at=40.0)
    seen = report(state, shows("off", 64.0), at=65.0, previous=shows("fan_only", 64.0))
    assert seen.field_actors["hvac_mode"] == MXZ_ECHO and seen.confirmed_now
    assert not refuse_write(state, repeat, PLAIN, now=65.0)
    assert state.pending is None and state.preempted == {} and state.refused == {}
    assert a_persons_heat_then_off(state, at=66.0) == EXTERNAL


@pytest.mark.parametrize("expired_first", [True, False])
def test_a_repeat_refused_after_its_copy_ended_leaves_the_cleanup_off_in_flight(expired_first: bool) -> None:
    """The cleanup's off goes out at t=40. At t=60, when the repeat's displaced copy can no
    longer land, the repeat's call is refused, with the record brought to t=60 first or not:
    the refusal brings it there itself. The repeat's copy ended with its own echo wait, so the
    refusal takes nothing. The cleanup's off still holds the gate, and after a person's heat is
    adopted it is MXZ's when it shows."""
    state, repeat, _cleanup = a_repeated_off_out_when_its_first_copy_showed(cleanup_at=40.0)
    if expired_first:
        assert expire_write(state, now=ECHO_TIMEOUT).changed and state.preempted == {}
    assert not refuse_write(state, repeat, PLAIN, now=ECHO_TIMEOUT)
    assert state.preempted == {} and state.refused == {}
    pending = state.pending
    assert pending is not None and pending.unconfirmed == {"hvac_mode"} and pending.deadline == time_approx(40.0 + ECHO_TIMEOUT)
    heat = report(state, shows("heat", 64.0), at=61.0, previous=shows("fan_only", 64.0))
    assert heat.field_actors["hvac_mode"] == EXTERNAL
    mark_pressed(state, ("hvac_mode",), shows("heat", 64.0), PLAIN)
    seen = report(state, shows("off", 64.0), at=62.0, previous=shows("heat", 64.0))
    assert seen.field_actors["hvac_mode"] == MXZ_ECHO and seen.confirmed_now


def test_a_repeat_refused_just_before_its_copy_ends_takes_that_copy() -> None:
    """The same refusal at t=59.5: the repeat's displaced copy can still land until 60, and it
    ends before the cleanup's (100), so the refusal takes it as a refused value until 60. The
    cleanup's off still holds the gate."""
    state, repeat, _cleanup = a_repeated_off_out_when_its_first_copy_showed(cleanup_at=40.0)
    assert not refuse_write(state, repeat, PLAIN, now=59.5)
    assert state.preempted == {} and state.refused == {"hvac_mode": [("off", time_approx(ECHO_TIMEOUT))]}
    pending = state.pending
    assert pending is not None and pending.unconfirmed == {"hvac_mode"} and pending.deadline == time_approx(40.0 + ECHO_TIMEOUT)


def a_stop_off_out_and_a_cleanup_off(cleanup_at: float, *, refused: bool) -> tuple[HeadWriteState, Any]:
    """Under the head's lock: a head in heat at 64; a stop's off goes out at t=0 and its call is
    still out when a retiring coordinator's cleanup off goes out at ``cleanup_at``. The cleanup
    sends again what the write waits on, so it goes on in that write: each copy keeps its own
    call's deadline and number. ``refused``: the head refuses the cleanup at once. Returns the
    record and the stop's call."""
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="heat", temperature=64.0))
    stop = issue(state, {"hvac_mode": "off"}, shows("heat", 64.0), at=0.0)
    cleanup = issue(state, {"hvac_mode": "off"}, shows("heat", 64.0), at=cleanup_at, kind="vane_kick")
    assert dict(cleanup.groups) == dict(stop.groups) and cleanup.call == stop.call + 1
    pending = state.pending
    assert pending is not None
    assert pending.field_copies("hvac_mode") == (
        Copy(time_approx(ECHO_TIMEOUT), stop.call),
        Copy(time_approx(cleanup_at + ECHO_TIMEOUT), cleanup.call),
    )
    assert next_deadline(state) == time_approx(ECHO_TIMEOUT)
    if refused:
        assert not refuse_write(state, cleanup, PLAIN, now=cleanup_at)
    return state, stop


def test_a_stop_refused_after_a_cleanup_off_showed_past_the_stops_copy_takes_nothing() -> None:
    """The cleanup goes out at t=20 and its off shows at t=65, after the stop's copy could no
    longer land (60): it is the cleanup's own echo. The stop is refused then, and takes nothing:
    no refused value is left, and after a person's adopted heat, a person's off is the person's."""
    state, stop = a_stop_off_out_and_a_cleanup_off(20.0, refused=False)
    seen = report(state, shows("off", 64.0), at=65.0, previous=shows("heat", 64.0))
    assert seen.field_actors["hvac_mode"] == MXZ_ECHO and seen.confirmed_now
    assert not refuse_write(state, stop, PLAIN, now=65.0)
    assert state.pending is None and state.preempted == {} and state.refused == {} and state.taken == {}
    assert a_persons_heat_then_off(state, at=66.0) == EXTERNAL


def test_a_cleanup_refused_at_once_takes_its_own_copy_not_the_stops_that_ends_first() -> None:
    """The cleanup goes out at t=40 and the head refuses it at once: the refusal takes the
    cleanup's own copy, a refused value until 100, and the stop's copy still holds the gate until
    60. The stop is refused at t=60, when its copy ends, and takes nothing."""
    state, stop = a_stop_off_out_and_a_cleanup_off(40.0, refused=True)
    assert state.refused == {"hvac_mode": [("off", time_approx(40.0 + ECHO_TIMEOUT))]}
    pending = state.pending
    assert pending is not None and pending.field_copies("hvac_mode") == (Copy(time_approx(ECHO_TIMEOUT), stop.call),)
    assert next_deadline(state) == time_approx(ECHO_TIMEOUT)
    assert not refuse_write(state, stop, PLAIN, now=ECHO_TIMEOUT)
    assert state.pending is None and state.refused == {"hvac_mode": [("off", time_approx(40.0 + ECHO_TIMEOUT))]}


def test_a_stop_whose_copy_a_cleanups_off_took_takes_the_cleanups_copy_when_refused() -> None:
    """The cleanup goes out at t=40 and an off shows at once: the report takes the stop's copy,
    which ends first, and the cleanup's stays MXZ's until 100. The stop is refused at t=60: its
    copy was taken, so the off that showed was the cleanup's, and the refusal takes the cleanup's
    copy as a refused value until 100. No copy of the group is left, so the take is forgotten."""
    state, stop = a_stop_off_out_and_a_cleanup_off(40.0, refused=False)
    seen = report(state, shows("off", 64.0), at=40.5, previous=shows("heat", 64.0))
    assert seen.field_actors["hvac_mode"] == MXZ_ECHO and seen.confirmed_now
    group = stop.groups["hvac_mode"]
    assert state.preempted == {"hvac_mode": [("off", time_approx(40.0 + ECHO_TIMEOUT), group, stop.call + 1)]}
    assert state.taken == {"hvac_mode": [(group, stop.call)]}
    assert not refuse_write(state, stop, PLAIN, now=ECHO_TIMEOUT)
    assert state.preempted == {} and state.taken == {}
    assert state.refused == {"hvac_mode": [("off", time_approx(40.0 + ECHO_TIMEOUT))]}
    assert a_persons_heat_then_off(state, at=61.0) == EXTERNAL


def test_a_take_is_forgotten_once_its_group_has_no_copy_left() -> None:
    """Heat goes out twice at t=0 and shows: the report takes the first call's copy, and the
    second's stays displaced until 60. Off goes out twice at t=1 and shows the same way. At 60
    the heat group has no copy left, so its take is forgotten, and the off group's stays until
    61."""
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="cool", temperature=70.0))
    heat = issue(state, {"hvac_mode": "heat"}, shows("cool", 70.0), at=0.0)
    issue(state, {"hvac_mode": "heat"}, shows("cool", 70.0), at=0.0)
    assert report(state, shows("heat", 70.0), at=0.5, previous=shows("cool", 70.0)).confirmed_now
    off = issue(state, {"hvac_mode": "off"}, shows("heat", 70.0), at=1.0)
    issue(state, {"hvac_mode": "off"}, shows("heat", 70.0), at=1.0)
    assert report(state, shows("off", 70.0), at=1.5, previous=shows("heat", 70.0)).confirmed_now
    heat_group, off_group = heat.groups["hvac_mode"], off.groups["hvac_mode"]
    assert state.taken == {"hvac_mode": [(heat_group, heat.call), (off_group, off.call)]}
    assert expire_write(state, now=ECHO_TIMEOUT).changed
    assert state.taken == {"hvac_mode": [(off_group, off.call)]}
    assert expire_write(state, now=1.0 + ECHO_TIMEOUT).changed and state.taken == {}


def test_a_field_keeps_the_newest_four_takes() -> None:
    """Heat goes out five times at t=0 and the head shows it, then a person's off and heat
    again three times: each heat takes a copy, and the group keeps one. Heat goes out once more
    and joins that group, and a fifth take forgets the oldest."""
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="off", temperature=70.0))
    calls = [issue(state, {"hvac_mode": "heat"}, shows("off", 70.0), at=0.0) for _ in range(5)]
    group = calls[0].groups["hvac_mode"]
    assert report(state, shows("heat", 70.0), at=0.5, previous=shows("off", 70.0)).confirmed_now
    for at in (1.0, 2.0, 3.0):
        assert report(state, shows("off", 70.0), at=at, previous=shows("heat", 70.0)).field_actors["hvac_mode"] == EXTERNAL
        assert report(state, shows("heat", 70.0), at=at + 0.5, previous=shows("off", 70.0)).field_actors["hvac_mode"] == MXZ_ECHO
    assert state.taken == {"hvac_mode": [(group, issued.call) for issued in calls[:4]]}
    assert state.preempted == {"hvac_mode": [("heat", time_approx(ECHO_TIMEOUT), group, calls[4].call)]}
    again = issue(state, {"hvac_mode": "heat"}, shows("heat", 70.0), at=4.0)
    assert dict(again.groups) == {"hvac_mode": group}
    assert report(state, shows("off", 70.0), at=5.0, previous=shows("heat", 70.0)).field_actors["hvac_mode"] == EXTERNAL
    assert report(state, shows("heat", 70.0), at=5.5, previous=shows("off", 70.0)).field_actors["hvac_mode"] == MXZ_ECHO
    assert state.taken == {"hvac_mode": [(group, issued.call) for issued in calls[1:]]}


def test_a_stop_still_out_keeps_its_take_behind_two_takes_of_another_group() -> None:
    """A head in heat: fan_only goes out four times at t=0 and shows, which takes the first
    copy. At t=1 a stop's off goes out with its call still out, and the one cleanup off the
    head's lock lets out joins its group. The off shows and takes the stop's copy, which ends
    first. Then fan_only shows twice around a person's change, taking two more copies of the
    fan_only group, which keeps one. The stop's take now has two takes newer than it, neither a
    cleanup's, and it is kept. The stop is refused at t=4: the refusal takes the cleanup's copy
    as a refused value, so once a person's heat is adopted, a person's off is the person's."""
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="heat", temperature=64.0))
    heat, fan_only, off = shows("heat", 64.0), shows("fan_only", 64.0), shows("off", 64.0)
    stops = [issue(state, {"hvac_mode": "fan_only"}, heat, at=0.0) for _ in range(4)]
    assert report(state, fan_only, at=0.5, previous=heat).confirmed_now
    stop = issue(state, {"hvac_mode": "off"}, fan_only, at=1.0)
    cleanup = issue(state, {"hvac_mode": "off"}, fan_only, at=1.0, kind="vane_kick")
    fan_group, off_group = stops[0].groups["hvac_mode"], stop.groups["hvac_mode"]
    assert dict(cleanup.groups) == {"hvac_mode": off_group} and off_group != fan_group
    assert report(state, off, at=1.5, previous=fan_only).field_actors["hvac_mode"] == MXZ_ECHO
    assert report(state, fan_only, at=2.0, previous=off).field_actors["hvac_mode"] == MXZ_ECHO
    person = shows("auto", 64.0)
    assert report(state, person, at=2.5, previous=fan_only).field_actors["hvac_mode"] == EXTERNAL
    assert report(state, fan_only, at=3.0, previous=person).field_actors["hvac_mode"] == MXZ_ECHO
    assert state.taken == {"hvac_mode": [
        (fan_group, stops[0].call), (off_group, stop.call), (fan_group, stops[1].call), (fan_group, stops[2].call),
    ]}
    assert state.preempted == {"hvac_mode": [
        ("fan_only", time_approx(ECHO_TIMEOUT), fan_group, stops[3].call), ("off", time_approx(1.0 + ECHO_TIMEOUT), off_group, cleanup.call),
    ]}
    assert not refuse_write(state, stop, PLAIN, now=4.0)
    assert state.refused == {"hvac_mode": [("off", time_approx(1.0 + ECHO_TIMEOUT))]}
    assert state.preempted == {"hvac_mode": [("fan_only", time_approx(ECHO_TIMEOUT), fan_group, stops[3].call)]}
    assert state.taken == {"hvac_mode": [(fan_group, issued.call) for issued in stops[:3]]}
    assert report(state, heat, at=5.0, previous=fan_only).field_actors["hvac_mode"] == EXTERNAL
    mark_pressed(state, ("hvac_mode",), heat, PLAIN)
    assert report(state, off, at=5.5, previous=heat).field_actors["hvac_mode"] == EXTERNAL


def test_a_field_whose_copies_all_ended_leaves_the_write_before_its_deadline() -> None:
    """One delivery sends heat at t=0 and 70 at t=30: the write can land until 90, but the heat
    only until 60. At t=60 the heat leaves the write, which waits on 70 alone, and a person's heat
    is the person's."""
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="off", temperature=66.0))
    issue(state, {"hvac_mode": "heat"}, shows("off", 66.0), at=0.0, delivery=3)
    issue(state, {"temperature": 70.0}, shows("off", 66.0), at=30.0, delivery=3)
    pending = state.pending
    assert pending is not None and pending.deadline == time_approx(30.0 + ECHO_TIMEOUT)
    assert next_deadline(state) == time_approx(ECHO_TIMEOUT)
    expiry = expire_write(state, now=ECHO_TIMEOUT)
    assert expiry.changed and expiry.dropped is None
    pending = state.pending
    assert pending is not None and dict(pending.written) == {"temperature": 70.0}
    assert pending.unconfirmed == {"temperature"} and next_deadline(state) == time_approx(30.0 + ECHO_TIMEOUT)
    heat = report(state, shows("heat", 66.0), at=61.0, previous=shows("off", 66.0))
    assert heat.field_actors["hvac_mode"] == EXTERNAL
    # The same field left without a wakeup first: the report brings the record to its time.
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="off", temperature=66.0))
    issue(state, {"hvac_mode": "heat"}, shows("off", 66.0), at=0.0, delivery=3)
    issue(state, {"temperature": 70.0}, shows("off", 66.0), at=30.0, delivery=3)
    heat = report(state, shows("heat", 66.0), at=61.0, previous=shows("off", 66.0))
    assert heat.field_actors["hvac_mode"] == EXTERNAL
    pending = state.pending
    assert pending is not None and pending.unconfirmed == {"temperature"}


def test_a_refused_call_displaced_while_it_was_out_takes_back_its_displaced_copy() -> None:
    """An ESPHome head: a plan write goes out, a stop is sent over it while its call is still
    out, and then the plan's call raises. Its displaced copies are taken back: the setpoint
    leaves nothing, the mode is a refused value, and only the stop can still land."""
    state = cooling_with(70.0)
    plan = issue(state, {"hvac_mode": "heat", "temperature": 72.0}, shows("cool", 70.0), at=0.0, unsent=ESPHOME_TEMP)
    issue(state, {"hvac_mode": "off"}, shows("cool", 70.0), at=1.0, unsent=ESPHOME_TEMP)
    assert displaced(state) == {
        "hvac_mode": [("heat", time_approx(ECHO_TIMEOUT))],
        "temperature": [(72.0, time_approx(ECHO_TIMEOUT))],
    }
    refuse_write(state, plan, PLAIN, now=1.0)
    assert state.preempted == {}
    assert state.refused == {"hvac_mode": [("heat", time_approx(ECHO_TIMEOUT))]}
    pending = state.pending
    assert pending is not None and dict(pending.written) == {"hvac_mode": "off"}
    # A person's 72 is the person's: no 72 of MXZ's went out.
    seen = report(state, shows("cool", 72.0), at=2.0, previous=shows("cool", 70.0))
    assert seen.field_actors["temperature"] == EXTERNAL


def test_a_refused_call_sent_while_an_older_copy_of_its_value_can_land_shares_its_group() -> None:
    """Under the head's lock: heat goes out at t=0 and is displaced by a stop; heat goes out
    again at t=10, and no report can tell it from the t=0 copy, so it joins that copy's group.
    The t=10 call raises: the refusal takes its own copy, which may still have gone out, as a
    refused value until 70, and the t=0 copy can still land until 60. Either copy that lands is
    MXZ's, and once one has, a person's heat after an adopted change is the person's."""
    state = cooling_with(70.0)
    shown = shows("cool", 70.0)
    first = issue(state, {"hvac_mode": "heat"}, shown, at=0.0)
    issue(state, {"hvac_mode": "off"}, shown, at=5.0)
    again = issue(state, {"hvac_mode": "heat"}, shown, at=10.0)
    assert dict(again.groups) == dict(first.groups) == {"hvac_mode": 1}
    assert not refuse_write(state, again, PLAIN, now=10.0)
    assert displaced(state) == {"hvac_mode": [("heat", time_approx(ECHO_TIMEOUT)), ("off", time_approx(5.0 + ECHO_TIMEOUT))]}
    assert state.refused == {"hvac_mode": [("heat", time_approx(10.0 + ECHO_TIMEOUT))]}
    assert state.pending is None
    heat_shown = report(state, shows("heat", 70.0), at=11.0, previous=shown)
    assert heat_shown.field_actors["hvac_mode"] == MXZ_ECHO
    assert state.refused == {} and displaced(state) == {"hvac_mode": [("off", time_approx(5.0 + ECHO_TIMEOUT))]}
    off = report(state, shows("off", 70.0), at=12.0, previous=shows("heat", 70.0))
    assert off.field_actors["hvac_mode"] == MXZ_ECHO
    dry = report(state, shows("dry", 70.0), at=13.0, previous=shows("off", 70.0))
    assert dry.field_actors["hvac_mode"] == EXTERNAL
    mark_pressed(state, ("hvac_mode",), shows("dry", 70.0), PLAIN)
    heat = report(state, shows("heat", 70.0), at=14.0, previous=shows("dry", 70.0))
    assert heat.field_actors["hvac_mode"] == EXTERNAL


def test_outside_the_lock_a_refused_call_takes_its_own_copy_of_its_group() -> None:
    """Heat goes out at t=0 and is displaced by a stop; heat goes out again at t=10 and joins
    the t=0 copy's group; a stop is sent while the t=10 call is out (which the head's lock never
    lets happen), and then that call raises. Each copy carries its call's number, so the refusal
    takes the t=10 call's own copy (70) as the refused value, and the t=0 copy can still land
    until 60."""
    state = cooling_with(70.0)
    shown = shows("cool", 70.0)
    issue(state, {"hvac_mode": "heat"}, shown, at=0.0)
    issue(state, {"hvac_mode": "off"}, shown, at=5.0)
    again = issue(state, {"hvac_mode": "heat"}, shown, at=10.0)
    issue(state, {"hvac_mode": "fan_only"}, shown, at=12.0)
    assert dict(again.groups) == {"hvac_mode": 1}
    assert state.preempted == {"hvac_mode": [
        ("heat", time_approx(ECHO_TIMEOUT), 1, 1), ("off", time_approx(5.0 + ECHO_TIMEOUT), 2, 2), ("heat", time_approx(10.0 + ECHO_TIMEOUT), 1, 3),
    ]}
    refuse_write(state, again, PLAIN, now=12.0)
    assert displaced(state) == {"hvac_mode": [("heat", time_approx(ECHO_TIMEOUT)), ("off", time_approx(5.0 + ECHO_TIMEOUT))]}
    assert state.refused == {"hvac_mode": [("heat", time_approx(10.0 + ECHO_TIMEOUT))]}


def test_outside_the_lock_a_refused_call_takes_its_own_copy_not_a_newer_one() -> None:
    """Heat goes out at t=10 and is displaced by a stop; heat goes out again at t=15, joins its
    group and is displaced by another, all while the t=10 call is out (which the head's lock
    never lets happen); then the t=10 call raises. Its own copy can land until 70, and is taken
    as a refused value; the t=15 heat still can until 75, and is kept."""
    state = cooling_with(70.0)
    shown = shows("cool", 70.0)
    first = issue(state, {"hvac_mode": "heat"}, shown, at=10.0)
    issue(state, {"hvac_mode": "off"}, shown, at=12.0)
    issue(state, {"hvac_mode": "heat"}, shown, at=15.0)
    issue(state, {"hvac_mode": "fan_only"}, shown, at=16.0)
    refuse_write(state, first, PLAIN, now=16.0)
    assert displaced(state) == {"hvac_mode": [("off", time_approx(12.0 + ECHO_TIMEOUT)), ("heat", time_approx(15.0 + ECHO_TIMEOUT))]}
    assert state.refused == {"hvac_mode": [("heat", time_approx(10.0 + ECHO_TIMEOUT))]}


def test_outside_the_lock_a_refused_call_displaced_before_its_value_went_out_again_leaves_the_new_write() -> None:
    """Heat goes out at t=10 and is displaced by a stop; heat goes out again at t=15, joins its
    group and is the write in flight, both while the t=10 call is out (which the head's lock never lets happen); then the t=10
    call raises. Its own copy is the displaced one (70): the t=15 heat still holds the gate
    until 75."""
    state = cooling_with(70.0)
    shown = shows("cool", 70.0)
    first = issue(state, {"hvac_mode": "heat"}, shown, at=10.0)
    issue(state, {"hvac_mode": "off"}, shown, at=12.0)
    issue(state, {"hvac_mode": "heat"}, shown, at=15.0)
    refuse_write(state, first, PLAIN, now=15.0)
    pending = state.pending
    assert pending is not None and pending.unconfirmed == {"hvac_mode"}
    assert pending.deadline == time_approx(15.0 + ECHO_TIMEOUT)
    assert displaced(state) == {"hvac_mode": [("off", time_approx(12.0 + ECHO_TIMEOUT))]}
    assert state.refused == {"hvac_mode": [("heat", time_approx(10.0 + ECHO_TIMEOUT))]}


def test_outside_the_lock_a_refusal_after_its_write_expired_leaves_a_new_write_of_the_value() -> None:
    """72 goes out at t=0 and never shows; its write's wait ends at 60. At t=61 a new write of
    72 goes out while the t=0 call is still out (which the head's lock never lets happen), and only then does the t=0 call raise. Its copy is gone with its write: the new
    72 stays in flight, and no refused value is kept."""
    state = cooling_with(70.0)
    first = issue(state, {"temperature": 72.0}, shows("cool", 70.0), at=0.0)
    issue(state, {"temperature": 72.0}, shows("cool", 70.0), at=61.0)
    assert not refuse_write(state, first, PLAIN, now=61.0)
    pending = state.pending
    assert pending is not None and pending.unconfirmed == {"temperature"}
    assert pending.deadline == time_approx(61.0 + ECHO_TIMEOUT)
    assert state.preempted == {} and state.refused == {}


def test_outside_the_lock_a_refusal_after_its_copy_showed_leaves_a_later_write_of_the_same_value() -> None:
    """72 goes out at t=0 and shows at t=1. A person's 80 is adopted, and MXZ sends 72 again
    at t=3, while the t=0 call is still out (which the head's lock never lets happen). Then the t=0 call raises: its one copy
    showed and no copy of 72 was left, so the new 72 is a group of its own and stays in
    flight."""
    state = cooling_with(70.0)
    first = issue(state, {"temperature": 72.0}, shows("cool", 70.0), at=0.0)
    assert report(state, shows("cool", 72.0), at=1.0, previous=shows("cool", 70.0)).confirmed_now
    assert report(state, shows("cool", 80.0), at=2.0, previous=shows("cool", 72.0)).field_actors["temperature"] == EXTERNAL
    mark_pressed(state, ("temperature",), shows("cool", 80.0), PLAIN)
    issue(state, {"temperature": 72.0}, shows("cool", 80.0), at=3.0)
    assert not refuse_write(state, first, PLAIN, now=3.0)
    pending = state.pending
    assert pending is not None and pending.unconfirmed == {"temperature"}
    assert state.preempted == {} and state.refused == {}


def test_outside_the_lock_a_refused_stop_takes_a_second_cleanups_copy_sent_after_the_report() -> None:
    """A head left in fan_only: a stop's off goes out with its call still out, and a cleanup off
    joins its group. The head shows off, which takes the stop's copy; a person's fan_only is not
    adopted. At t=40 a second cleanup off goes out over the stop still out, which the head's lock
    never lets happen (only a coordinator that woke the head before the stop took the lock can
    send a cleanup then, once). The stop is refused at t=60, after the first cleanup's copy ended:
    its own copy was taken, so the refusal takes the copy left, the second cleanup's, sent after
    the report, as a refused value. Once a person's heat is adopted, that cleanup's own off reads
    as a person's when it lands."""
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="fan_only", temperature=64.0))
    fan_only, off, heat = shows("fan_only", 64.0), shows("off", 64.0), shows("heat", 64.0)
    stop = issue(state, {"hvac_mode": "off"}, fan_only, at=0.0)
    first = issue(state, {"hvac_mode": "off"}, fan_only, at=0.0, kind="vane_kick")
    assert report(state, off, at=0.0, previous=fan_only).field_actors["hvac_mode"] == MXZ_ECHO
    group = stop.groups["hvac_mode"]
    assert state.taken == {"hvac_mode": [(group, stop.call)]}
    assert state.preempted == {"hvac_mode": [("off", time_approx(ECHO_TIMEOUT), group, first.call)]}
    assert report(state, fan_only, at=0.0, previous=off).field_actors["hvac_mode"] == EXTERNAL
    second = issue(state, {"hvac_mode": "off"}, fan_only, at=40.0, kind="vane_kick")
    assert dict(second.groups) == {"hvac_mode": group}
    assert not refuse_write(state, stop, PLAIN, now=60.0)
    assert state.pending is None and state.preempted == {} and state.taken == {}
    assert state.refused == {"hvac_mode": [("off", time_approx(40.0 + ECHO_TIMEOUT))]}
    assert report(state, heat, at=60.0, previous=fan_only).field_actors["hvac_mode"] == EXTERNAL
    mark_pressed(state, ("hvac_mode",), heat, PLAIN)
    assert report(state, off, at=60.0, previous=heat).field_actors["hvac_mode"] == EXTERNAL


def test_outside_the_lock_a_refused_stop_whose_take_a_fifth_take_forgot_takes_nothing() -> None:
    """A head left in fan_only: a stop's off goes out with its call still out, and five cleanup
    offs go out over it, which the head's lock never lets happen. Each shows and takes a copy of
    the group, the stop's first, and a person's fan_only follows each. The fifth take forgets
    the stop's, the oldest of the newest four kept. The stop is refused: neither its copy nor its
    take is left, so the refusal takes nothing, and the fifth cleanup's copy stays MXZ's until
    60. A person's off after an adopted heat then reads as MXZ's."""
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="fan_only", temperature=64.0))
    fan_only, off, heat = shows("fan_only", 64.0), shows("off", 64.0), shows("heat", 64.0)
    stop = issue(state, {"hvac_mode": "off"}, fan_only, at=0.0)
    group = stop.groups["hvac_mode"]
    cleanups = []
    for _ in range(5):
        cleanups.append(issue(state, {"hvac_mode": "off"}, fan_only, at=0.0, kind="vane_kick"))
        assert report(state, off, at=0.0, previous=fan_only).field_actors["hvac_mode"] == MXZ_ECHO
        report(state, fan_only, at=0.0, previous=off)
    assert state.taken == {"hvac_mode": [(group, issued.call) for issued in cleanups[:4]]}
    assert state.preempted == {"hvac_mode": [("off", time_approx(ECHO_TIMEOUT), group, cleanups[4].call)]}
    assert not refuse_write(state, stop, PLAIN, now=0.0)
    assert state.refused == {}
    assert state.preempted == {"hvac_mode": [("off", time_approx(ECHO_TIMEOUT), group, cleanups[4].call)]}
    assert report(state, heat, at=0.0, previous=fan_only).field_actors["hvac_mode"] == EXTERNAL
    mark_pressed(state, ("hvac_mode",), heat, PLAIN)
    assert report(state, off, at=0.0, previous=heat).field_actors["hvac_mode"] == MXZ_ECHO


def two_floor_runs_with_a_stop_between(*, unsent: frozenset[str]) -> tuple[HeadWriteState, Any]:
    """A head showing off at 64: a floor run's heat 66 goes out (its call still out), a stop is
    sent over it, and a second floor run sends heat 66 again: both are registered while the
    first call is out, which the head's lock never lets happen. The second run's copies join
    the first run's groups, which no report can tell apart. The head then shows heat 66, which
    the record matches to the oldest copies, the first run's displaced ones. Returns the record
    and the first run's call."""
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="off", temperature=64.0))
    target = {"hvac_mode": "heat", "temperature": 66.0}
    first = issue(state, target, shows("off", 64.0), at=0.0, kind="floor_safety", unsent=unsent)
    issue(state, {"hvac_mode": "fan_only"}, shows("off", 64.0), at=0.0, unsent=unsent)
    issue(state, target, shows("off", 64.0), at=1.0, kind="floor_safety", unsent=unsent)
    seen = report(state, shows("heat", 66.0), at=2.0, previous=shows("off", 64.0))
    assert seen.field_actors == {"hvac_mode": MXZ_ECHO, "temperature": MXZ_ECHO}
    assert displaced(state) == {"hvac_mode": [("fan_only", time_approx(ECHO_TIMEOUT))]}
    pending = state.pending
    assert pending is not None and pending.unconfirmed == {"hvac_mode", "temperature"}
    return state, first


def test_outside_the_lock_a_refused_esphome_setpoint_whose_copy_a_report_took_takes_the_other_runs() -> None:
    """The record relies on the head's lock. Without it, an ESPHome head refuses the first run's
    call only now: its 66 never went out, so the 66 the head showed was the second run's. The
    refusal takes the groups' copies left, the second run's: the setpoint leaves no trace, the
    heat (which may have gone out) is a refused value, and nothing holds the gate. A 66 after a
    person's 80 that was not adopted is what MXZ last saw."""
    state, first = two_floor_runs_with_a_stop_between(unsent=ESPHOME_TEMP)
    assert not refuse_write(state, first, PLAIN, now=2.0)
    assert state.pending is None
    assert displaced(state) == {"hvac_mode": [("fan_only", time_approx(ECHO_TIMEOUT))]}
    assert state.refused == {"hvac_mode": [("heat", time_approx(1.0 + ECHO_TIMEOUT))]}
    assert report(state, shows("heat", 80.0), at=3.0, previous=shows("heat", 66.0)).field_actors["temperature"] == EXTERNAL
    seen = report(state, shows("heat", 66.0), at=4.0, previous=shows("heat", 80.0))
    assert seen.field_actors["temperature"] == NO_CHANGE


def test_outside_the_lock_a_refused_call_whose_copy_a_report_took_takes_the_other_runs() -> None:
    """The same on a head where the refused call may have gone out: the refusal takes the
    second run's copies as refused values, and nothing holds the gate. Once a person's change
    of the setpoint is adopted, a 66 is the person's. Had the first run's copy been the one
    that showed, the second run's 66 would read as a person's when it lands: the plan's cost of
    a refused value standing in for a later write, reached here only outside the lock."""
    state, first = two_floor_runs_with_a_stop_between(unsent=frozenset())
    assert not refuse_write(state, first, PLAIN, now=2.0)
    assert state.pending is None
    assert state.refused == {
        "hvac_mode": [("heat", time_approx(1.0 + ECHO_TIMEOUT))],
        "temperature": [(66.0, time_approx(1.0 + ECHO_TIMEOUT))],
    }
    assert displaced(state) == {"hvac_mode": [("fan_only", time_approx(ECHO_TIMEOUT))]}
    assert report(state, shows("heat", 80.0), at=3.0, previous=shows("heat", 66.0)).field_actors["temperature"] == EXTERNAL
    mark_pressed(state, ("temperature",), shows("heat", 80.0), PLAIN)
    assert state.refused == {"hvac_mode": [("heat", time_approx(1.0 + ECHO_TIMEOUT))]}
    seen = report(state, shows("heat", 66.0), at=4.0, previous=shows("heat", 80.0))
    assert seen.field_actors["temperature"] == EXTERNAL
    assert expire_write(state, now=1.0 + ECHO_TIMEOUT).changed and state.refused == {}


def test_outside_the_lock_a_refused_esphome_setpoint_takes_the_copy_left_of_its_group() -> None:
    """Two floor runs of heat 66, each displaced by a stop, all while the first run's call is
    out (which the head's lock never lets happen); the second run's copies join the first's
    groups. The head shows 66: the record matches the oldest copy, the first run's. The first
    run's call raises: its 66 never went out, so the copy that showed was the second run's, and
    the refusal takes the group's copy left, so no 66 of MXZ's can still land. The first run's
    own heat, which may have gone out, is a refused value. A 66 then is
    what MXZ last saw, the head not yet at the stop's off."""
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="off", temperature=64.0))
    target = {"hvac_mode": "heat", "temperature": 66.0}
    shown = shows("off", 64.0)
    first = issue(state, target, shown, at=0.0, kind="floor_safety", unsent=ESPHOME_TEMP)
    issue(state, {"hvac_mode": "fan_only"}, shown, at=0.0, unsent=ESPHOME_TEMP)
    issue(state, target, shown, at=1.0, kind="floor_safety", unsent=ESPHOME_TEMP)
    issue(state, {"hvac_mode": "off"}, shown, at=1.0, unsent=ESPHOME_TEMP)
    assert displaced(state)["temperature"] == [(66.0, time_approx(ECHO_TIMEOUT)), (66.0, time_approx(1.0 + ECHO_TIMEOUT))]
    report(state, shows("off", 66.0), at=2.0, previous=shown)
    assert displaced(state)["temperature"] == [(66.0, time_approx(1.0 + ECHO_TIMEOUT))]
    refuse_write(state, first, PLAIN, now=2.0)
    assert "temperature" not in state.preempted
    assert state.refused == {"hvac_mode": [("heat", time_approx(ECHO_TIMEOUT))]}
    seen = report(state, shows("off", 66.0), at=4.0, previous=shows("off", 80.0))
    assert seen.field_actors["temperature"] == STALE_BASELINE


def test_outside_the_lock_a_refused_esphome_setpoint_never_takes_a_copy_sent_after_the_report() -> None:
    """A floor run's 66 is displaced by a stop and the head shows 66, which the record matches
    to that copy. A new write of 66 goes out after that report, while the floor run's call is
    still out (which the head's lock never lets happen), and only then does that call raise. No copy of 66 was left when the new
    one went out, so it is a group of its own: it stays in flight, and its echo is MXZ's."""
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="off", temperature=64.0))
    first = issue(
        state, {"hvac_mode": "heat", "temperature": 66.0}, shows("off", 64.0), at=0.0, kind="floor_safety",
        unsent=ESPHOME_TEMP,
    )
    issue(state, {"hvac_mode": "fan_only"}, shows("off", 64.0), at=0.0, unsent=ESPHOME_TEMP)
    report(state, shows("off", 66.0), at=1.0, previous=shows("off", 64.0))
    assert "temperature" not in state.preempted
    issue(state, {"temperature": 66.0}, shows("off", 80.0), at=2.0, unsent=ESPHOME_TEMP)
    refuse_write(state, first, PLAIN, now=2.0)
    pending = state.pending
    assert pending is not None and "temperature" in pending.unconfirmed
    seen = report(state, shows("fan_only", 66.0), at=3.0, previous=shows("fan_only", 80.0))
    assert seen.field_actors["temperature"] == MXZ_ECHO


def test_outside_the_lock_an_esphome_refusal_after_its_write_expired_leaves_a_new_write_of_the_value() -> None:
    """An ESPHome head: 72 goes out at t=0 and never shows, a new 72 goes out at t=61 while the
    t=0 call is still out (which the head's lock never lets happen), and only then does the t=0 call raise. No report took its copy, so the new 72 stays in flight."""
    state = cooling_with(70.0)
    first = issue(state, {"temperature": 72.0}, shows("cool", 70.0), at=0.0, unsent=ESPHOME_TEMP)
    issue(state, {"temperature": 72.0}, shows("cool", 70.0), at=61.0, unsent=ESPHOME_TEMP)
    assert not refuse_write(state, first, PLAIN, now=61.0)
    pending = state.pending
    assert pending is not None and pending.unconfirmed == {"temperature"}
    assert pending.deadline == time_approx(61.0 + ECHO_TIMEOUT)
    assert state.preempted == {} and state.refused == {}


def test_outside_the_lock_a_refusal_takes_a_later_runs_copy_and_one_whose_copies_showed_nothing() -> None:
    """An ESPHome head, with calls registered while others are out (which the head's lock never
    lets happen): a write of 65 is displaced by a stop and the head shows 65, matched to that
    displaced copy. Then the two floor runs of heat 66 go out (the second joins the first's
    groups, and the stop between them joins the first stop's) and the head shows heat 66,
    matched to the first run's copies. The first run's call raises: it takes the second run's
    copies left, a refused heat and no trace of the 66. Then the 65 call raises: its copy
    showed, and it changes nothing."""
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="off", temperature=64.0))
    earlier = issue(state, {"temperature": 65.0}, shows("off", 64.0), at=0.0, unsent=ESPHOME_TEMP)
    issue(state, {"hvac_mode": "fan_only"}, shows("off", 64.0), at=0.0, unsent=ESPHOME_TEMP)
    seen = report(state, shows("off", 65.0), at=0.5, previous=shows("off", 64.0))
    assert seen.field_actors["temperature"] == MXZ_ECHO and "temperature" not in state.preempted
    target = {"hvac_mode": "heat", "temperature": 66.0}
    first = issue(state, target, shows("off", 65.0), at=1.0, kind="floor_safety", unsent=ESPHOME_TEMP)
    issue(state, {"hvac_mode": "fan_only"}, shows("off", 65.0), at=1.0, unsent=ESPHOME_TEMP)
    issue(state, target, shows("off", 65.0), at=2.0, kind="floor_safety", unsent=ESPHOME_TEMP)
    report(state, shows("heat", 66.0), at=3.0, previous=shows("off", 65.0))
    assert not refuse_write(state, first, PLAIN, now=3.0)
    assert state.pending is None
    assert state.refused == {"hvac_mode": [("heat", time_approx(2.0 + ECHO_TIMEOUT))]}
    before = replace(state, preempted={name: list(kept) for name, kept in state.preempted.items()})
    assert displaced(before) == {"hvac_mode": [("fan_only", time_approx(ECHO_TIMEOUT)), ("fan_only", time_approx(1.0 + ECHO_TIMEOUT))]}
    assert not refuse_write(state, earlier, PLAIN, now=3.0)
    assert state.pending is None and state.preempted == before.preempted
    assert state.refused == before.refused
    assert state.confirmed == HeadSnapshot(hvac_mode="heat", temperature=66.0)


FLOOR_66 = {"hvac_mode": "heat", "temperature": 66.0}


def floor_run_then_stop(state: HeadWriteState, at: float, stop: str = "fan_only") -> Any:
    """An ESPHome floor run's heat 66, and a stop sent over it: its copies are displaced."""
    run = issue(state, FLOOR_66, shows("off", 64.0), at=at, kind="floor_safety", unsent=ESPHOME_TEMP)
    issue(state, {"hvac_mode": stop}, shows("off", 64.0), at=at, unsent=ESPHOME_TEMP)
    return run


def test_outside_the_lock_refused_esphome_setpoints_leave_the_third_runs_heat_waiting() -> None:
    """Two floor runs of heat 66, each displaced by a stop, and a third in flight, all while the
    first run's call is out (which the head's lock never lets happen); the second and third
    runs join the first's groups. The head shows 66, matched to the oldest copy, the first
    run's. The first run's call raises: it takes the heat and the 66 of its groups that end
    first (the first run's heat, a refused value, and the second run's 66)."""
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="off", temperature=64.0))
    first = floor_run_then_stop(state, 0.0)
    second = floor_run_then_stop(state, 1.0, stop="off")
    issue(state, FLOOR_66, shows("off", 64.0), at=2.0, kind="floor_safety", unsent=ESPHOME_TEMP)
    report(state, shows("off", 66.0), at=3.0, previous=shows("off", 64.0))
    assert displaced(state)["temperature"] == [(66.0, time_approx(1.0 + ECHO_TIMEOUT))]
    refuse_write(state, first, PLAIN, now=3.0)
    assert "temperature" not in state.preempted
    assert state.refused == {"hvac_mode": [("heat", time_approx(ECHO_TIMEOUT))]}
    pending = state.pending
    assert pending is not None and pending.unconfirmed == {"hvac_mode", "temperature"}
    # The second run's call raises too: neither run's 66 went out, so the 66 that showed was the
    # third run's. The refusal takes the group's last 66 from the write in flight, which still
    # waits on the third run's heat.
    refuse_write(state, second, PLAIN, now=3.0)
    assert "temperature" not in state.preempted
    assert state.refused == {"hvac_mode": [("heat", time_approx(1.0 + ECHO_TIMEOUT))]}
    pending = state.pending
    assert pending is not None and pending.unconfirmed == {"hvac_mode"}


def test_outside_the_lock_a_refused_call_whose_copy_a_report_took_takes_the_next_copy() -> None:
    """66 goes out at t=0, 5 and 10, each displaced by a stop, all while the t=0 call is out
    (which the head's lock never lets happen): all three are one copy group. The head shows 66
    at t=11, matched to the oldest copy, the t=0 call's. Then the t=0 call raises: its own copy
    was taken, so it takes the copy left that ends first as a refused value (65), and the t=10
    copy can still land until 70."""
    state = cooling_with(70.0)
    shown = shows("cool", 70.0)
    first = issue(state, {"temperature": 66.0}, shown, at=0.0)
    for at, stop in ((0.0, "off"), (5.0, "fan_only"), (10.0, "off")):
        if at:
            issue(state, {"temperature": 66.0}, shown, at=at)
        issue(state, {"hvac_mode": stop}, shown, at=at)
    assert displaced(state)["temperature"] == [(66.0, time_approx(60.0)), (66.0, time_approx(65.0)), (66.0, time_approx(70.0))]
    report(state, shows("off", 66.0), at=11.0, previous=shown)
    refuse_write(state, first, PLAIN, now=11.0)
    assert displaced(state)["temperature"] == [(66.0, time_approx(70.0))]
    assert state.refused == {"temperature": [(66.0, time_approx(65.0))]}


def test_outside_the_lock_a_value_no_write_of_mxzs_explains_stands_in_for_a_later_copy() -> None:
    """Two ESPHome floor runs of heat 66, each displaced by a stop, and a new 66 sent and
    displaced in turn, all while the first run's call is out (which the head's lock never lets
    happen). The head shows 66 before the new one goes out, matched to the first run's copy, and
    the new 66 joins that group. Both runs raise: neither 66 went out, so the 66 that showed was
    no write of MXZ's, and it used up a copy the way a person's press of a value in flight does.
    The two refusals take the group's two copies left, and the new 66 reads as a person's when
    it shows. Under the lock the new 66 waits for both refusals, and goes out in a group of its
    own."""
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="off", temperature=64.0))
    first = floor_run_then_stop(state, 0.0)
    second = floor_run_then_stop(state, 1.0, stop="off")
    report(state, shows("fan_only", 66.0), at=2.0, previous=shows("off", 64.0))
    assert displaced(state)["temperature"] == [(66.0, time_approx(1.0 + ECHO_TIMEOUT))]
    late = issue(state, {"temperature": 66.0}, shows("off", 80.0), at=3.0, unsent=ESPHOME_TEMP)
    assert dict(late.groups) == {"temperature": first.groups["temperature"]}
    issue(state, {"hvac_mode": "fan_only"}, shows("off", 80.0), at=3.0, unsent=ESPHOME_TEMP)
    refuse_write(state, first, PLAIN, now=3.0)
    refuse_write(state, second, PLAIN, now=3.0)
    assert "temperature" not in state.preempted
    seen = report(state, shows("off", 66.0), at=4.0, previous=shows("off", 80.0))
    assert seen.field_actors["temperature"] == EXTERNAL


def test_a_value_sent_after_every_copy_of_it_was_refused_is_a_group_of_its_own() -> None:
    """The same under the head's lock: each floor run's call raises before the next call goes
    out, so the head shows 66 with no 66 of MXZ's that can still land, and the new 66 opens a
    group of its own. It stays MXZ's when it shows."""
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="off", temperature=64.0))
    for at, stop in ((0.0, "fan_only"), (1.0, "off")):
        run = issue(state, FLOOR_66, shows("off", 64.0), at=at, kind="floor_safety", unsent=ESPHOME_TEMP)
        refuse_write(state, run, PLAIN, now=at)
        issue(state, {"hvac_mode": stop}, shows("off", 64.0), at=at, unsent=ESPHOME_TEMP)
    assert "temperature" not in state.preempted and "temperature" not in state.refused
    seen = report(state, shows("fan_only", 66.0), at=2.0, previous=shows("off", 64.0))
    assert seen.field_actors["temperature"] == EXTERNAL
    late = issue(state, {"temperature": 66.0}, shows("off", 80.0), at=3.0, unsent=ESPHOME_TEMP)
    assert dict(late.groups) == {"temperature": state.last_group}
    issue(state, {"hvac_mode": "fan_only"}, shows("off", 80.0), at=3.0, unsent=ESPHOME_TEMP)
    assert displaced(state)["temperature"] == [(66.0, time_approx(3.0 + ECHO_TIMEOUT))]
    seen = report(state, shows("off", 66.0), at=4.0, previous=shows("off", 80.0))
    assert seen.field_actors["temperature"] == MXZ_ECHO


def test_outside_the_lock_a_refused_esphome_setpoint_leaves_another_value_in_flight() -> None:
    """A floor run's 66 is displaced by a plan write of 68 while the floor run's call is still
    out (which the head's lock never lets happen), and the head shows 66, matched to the floor run's copy. The floor run's call
    raises: the 68 in flight is another value, in another group, and it stays in flight."""
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="off", temperature=64.0))
    first = issue(state, FLOOR_66, shows("off", 64.0), at=0.0, kind="floor_safety", unsent=ESPHOME_TEMP)
    issue(state, {"temperature": 68.0}, shows("off", 64.0), at=1.0, unsent=ESPHOME_TEMP)
    report(state, shows("off", 66.0), at=2.0, previous=shows("off", 64.0))
    refuse_write(state, first, PLAIN, now=2.0)
    pending = state.pending
    assert pending is not None and dict(pending.written) == {"temperature": 68.0}
    assert report(state, shows("off", 68.0), at=3.0, previous=shows("off", 66.0)).confirmed_now


def test_outside_the_lock_a_refused_esphome_setpoint_never_takes_a_displaced_copy_sent_after_the_report() -> None:
    """A floor run's 66 is displaced by a stop and the head shows 66, matched to that copy. A new
    66 goes out after that report and is displaced in turn, while the floor run's call is still
    out (which the head's lock never lets happen), and only then does that call raise. No copy of 66 was left when the new one
    went out, so it is a group of its own: it stays MXZ's."""
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="off", temperature=64.0))
    first = floor_run_then_stop(state, 0.0)
    report(state, shows("off", 66.0), at=1.0, previous=shows("off", 64.0))
    issue(state, {"temperature": 66.0}, shows("off", 80.0), at=2.0, unsent=ESPHOME_TEMP)
    issue(state, {"hvac_mode": "fan_only"}, shows("off", 80.0), at=2.0, unsent=ESPHOME_TEMP)
    refuse_write(state, first, PLAIN, now=2.0)
    assert displaced(state)["temperature"] == [(66.0, time_approx(2.0 + ECHO_TIMEOUT))]
    seen = report(state, shows("off", 66.0), at=3.0, previous=shows("off", 80.0))
    assert seen.field_actors["temperature"] == MXZ_ECHO


def test_displaced_setpoints_each_shown_leave_nothing_displaced() -> None:
    """Six setpoints, each displaced by a stop and then shown: each report takes its setpoint's
    displaced copy, so no setpoint is left that can still land, and the last one shown is what
    MXZ last saw."""
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="cool", temperature=64.0))
    shown = shows("cool", 64.0)
    for step in range(6):
        value = 66.0 + step
        issue(state, {"temperature": value}, shown, at=float(step), unsent=ESPHOME_TEMP)
        issue(state, {"hvac_mode": "fan_only" if step % 2 else "off"}, shown, at=float(step), unsent=ESPHOME_TEMP)
        report(state, shows(shown["hvac_mode"], value), at=step + 0.5, previous=shown)
        shown = shows(shown["hvac_mode"], value)
    assert "temperature" not in state.preempted and state.confirmed.temperature == 71.0


def test_a_start_gives_each_field_of_the_write_it_restores_a_copy_group_of_its_own() -> None:
    """A call of this run that sends a restored field again adds to that field's group; each
    value the start keeps displaced is a group of its own after those, so a group holds one
    value, and the next new call opens a group after the restored ones."""
    record = {
        "v": 1, "confirmed": {"hvac_mode": "off", "temperature": 70.0},
        "pending": {"written": {"hvac_mode": "heat", "temperature": 72.0}, "unconfirmed": ["hvac_mode", "temperature"],
                    "kind": "delivery", "sent_wall": WALL},
        "preempted": {"temperature": [72.0, 68.0, 72.0]},
    }
    state = write_state_restored(record, now=0.0, deadline=60.0)
    assert state is not None and state.pending is not None
    assert dict(state.pending.groups) == {"hvac_mode": 1, "temperature": 2}
    assert state.preempted == {"temperature": [(72.0, time_approx(60.0), 3, 0), (68.0, time_approx(60.0), 4, 0), (72.0, time_approx(60.0), 3, 0)]}
    assert state.last_group == 4
    repeat = issue(state, {"hvac_mode": "heat", "temperature": 72.0}, shows("off", 70.0), at=5.0)
    assert dict(repeat.groups) == {"hvac_mode": 1, "temperature": 2}
    # Every call that sends anything takes the next number: the repeat took 5.
    new = issue(state, {"hvac_mode": "off"}, shows("off", 68.0), at=6.0)
    assert dict(new.groups) == {"hvac_mode": 6}

    built = legacy({"temperature": [[68.0, 0], [70.0, 1], [69.0, 2], [72.0, 1]], "hvac_mode": [["off", 0], ["heat", 1]]})
    assert built.pending is not None
    assert dict(built.pending.groups) == {"hvac_mode": 1, "temperature": 2} and built.last_group == 4
    assert built.preempted == {"temperature": [(70.0, time_approx(60.0), 3, 0), (69.0, time_approx(60.0), 4, 0), (69.0, time_approx(60.0), 4, 0)]}


def test_a_call_of_one_delivery_that_sends_again_a_value_still_displaced_joins_its_group() -> None:
    """One delivery sends heat, then heat and 70 (two copies of heat), and heat shows: the
    second copy is displaced and can land until 60.1. A third call of the delivery sends heat
    again: it joins that copy's group. The head refuses it at once: the refusal takes its own
    copy, a refused value until 62, so the write waits only on 70, and the second copy is still
    MXZ's until 60.1."""
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="off", temperature=66.0))
    first = issue(state, {"hvac_mode": "heat"}, shows("off", 66.0), at=0.0, delivery=7)
    issue(state, {"hvac_mode": "heat", "temperature": 70.0}, shows("off", 66.0), at=0.1, delivery=7)
    assert report(state, shows("heat", 66.0), at=1.0, previous=shows("off", 66.0)).field_actors["hvac_mode"] == MXZ_ECHO
    assert displaced(state) == {"hvac_mode": [("heat", time_approx(0.1 + ECHO_TIMEOUT))]}
    third = issue(state, {"hvac_mode": "heat"}, shows("heat", 66.0), at=2.0, delivery=7)
    assert dict(third.groups) == dict(first.groups) == {"hvac_mode": 1}
    assert not refuse_write(state, third, PLAIN, now=2.0)
    assert state.preempted == {"hvac_mode": [("heat", time_approx(0.1 + ECHO_TIMEOUT), 1, 2)]}
    assert state.refused == {"hvac_mode": [("heat", time_approx(2.0 + ECHO_TIMEOUT))]}
    pending = state.pending
    assert pending is not None and pending.unconfirmed == {"temperature"}
    assert pending.field_copies("temperature") == (Copy(time_approx(0.1 + ECHO_TIMEOUT), 2),)


def test_a_call_joins_the_newest_group_of_a_value_a_start_left_in_two() -> None:
    """A start keeps a displaced 72 (group 2) and a write in flight of 72 (its own group 1).
    A stop displaces the write; then a call sends 72, and joins the newest group of 72, the
    restored write's. A report of 72 takes the oldest copy (group 2); the head then refuses the
    call: it takes the call's own copy as a refused value until 70, and the restored write's
    copy can still land until 60."""
    record = {
        "v": 1, "confirmed": {"hvac_mode": "heat", "temperature": 70.0},
        "pending": {"written": {"temperature": 72.0}, "unconfirmed": ["temperature"], "kind": "delivery",
                    "sent_wall": WALL},
        "preempted": {"temperature": [72.0]},
    }
    state = write_state_restored(record, now=0.0, deadline=60.0)
    assert state is not None and state.pending is not None and dict(state.pending.groups) == {"temperature": 1}
    issue(state, {"hvac_mode": "off"}, shows("heat", 70.0), at=5.0)
    assert state.preempted == {"temperature": [(72.0, time_approx(60.0), 2, 0), (72.0, time_approx(60.0), 1, 0)]}
    sent = issue(state, {"temperature": 72.0}, shows("off", 70.0), at=10.0)
    assert dict(sent.groups) == {"temperature": 1}
    assert report(state, shows("off", 72.0), at=11.0, previous=shows("off", 70.0)).field_actors["temperature"] == MXZ_ECHO
    assert state.preempted["temperature"] == [(72.0, time_approx(60.0), 1, 0)]
    refuse_write(state, sent, PLAIN, now=11.0)
    assert state.preempted["temperature"] == [(72.0, time_approx(60.0), 1, 0)]
    assert state.refused == {"temperature": [(72.0, time_approx(10.0 + ECHO_TIMEOUT))]}
    assert state.pending is None


def test_a_call_that_sends_a_value_a_start_kept_displaced_joins_its_group() -> None:
    """A start keeps a displaced 72 (group 2, until 60) and a heat in flight (group 1). At t=5
    a call sends 72: no report can tell it from the start's copy, so it joins group 2. The head
    refuses it at once: the refusal takes the call's own copy, a refused value until 65, and the
    start's 72 can still land until 60 and is MXZ's when it shows."""
    record = {
        "v": 1, "confirmed": {"hvac_mode": "off", "temperature": 70.0},
        "pending": {"written": {"hvac_mode": "heat"}, "unconfirmed": ["hvac_mode"], "kind": "delivery",
                    "sent_wall": WALL},
        "preempted": {"temperature": [72.0]},
    }
    state = write_state_restored(record, now=0.0, deadline=60.0)
    assert state is not None
    sent = issue(state, {"temperature": 72.0}, shows("off", 70.0), at=5.0)
    assert dict(sent.groups) == {"temperature": 2}
    assert not refuse_write(state, sent, PLAIN, now=5.0)
    assert state.refused == {"temperature": [(72.0, time_approx(5.0 + ECHO_TIMEOUT))]}
    assert displaced(state) == {"hvac_mode": [("heat", time_approx(60.0))], "temperature": [(72.0, time_approx(60.0))]}
    assert state.pending is None
    seen = report(state, shows("off", 72.0), at=6.0, previous=shows("off", 70.0))
    assert seen.field_actors["temperature"] == MXZ_ECHO
    assert state.refused == {} and "temperature" not in state.preempted


@pytest.mark.parametrize("unsent", [frozenset(), ESPHOME_TEMP])
def test_a_call_refused_after_a_start_takes_back_only_a_copy_of_the_value_it_sent(unsent: frozenset[str]) -> None:
    """A start keeps two displaced setpoints, 68 and 70 (each until 60), and a fan_only in
    flight. At t=5 a parked 70 goes out, joins the start's copies of 70 and is refused at once:
    the refusal takes the call's own copy and never one of the start's, so the 68 and the
    start's 70 can still land until 60. On a head that may send a refused setpoint the 70 taken
    is a refused value until 65; on an ESPHome head it leaves no trace. After a person's
    adopted 80, the 68 is still MXZ's when it shows, and so is the 70."""
    record = {
        "v": 1, "confirmed": {"hvac_mode": "heat", "temperature": 64.0},
        "pending": {"written": {"hvac_mode": "fan_only"}, "unconfirmed": ["hvac_mode"], "kind": "delivery",
                    "sent_wall": WALL},
        "preempted": {"temperature": [68.0, 70.0]},
    }
    state = write_state_restored(record, now=0.0, deadline=60.0)
    assert state is not None
    parked = issue(state, {"temperature": 70.0}, shows("fan_only", 64.0), at=5.0, kind="parked_setpoint", unsent=unsent)
    assert not refuse_write(state, parked, PLAIN, now=5.0)
    assert displaced(state)["temperature"] == [(68.0, time_approx(60.0)), (70.0, time_approx(60.0))]
    assert state.refused == ({} if unsent else {"temperature": [(70.0, time_approx(5.0 + ECHO_TIMEOUT))]})
    assert state.pending is None
    person = report(state, shows("fan_only", 80.0), at=5.5, previous=shows("fan_only", 64.0))
    assert person.field_actors["temperature"] == EXTERNAL
    mark_pressed(state, ("temperature",), shows("fan_only", 80.0), PLAIN)
    seen = report(state, shows("fan_only", 68.0), at=6.0, previous=shows("fan_only", 80.0))
    assert seen.field_actors["temperature"] == MXZ_ECHO
    seen = report(state, shows("fan_only", 70.0), at=7.0, previous=shows("fan_only", 68.0))
    assert seen.field_actors["temperature"] == MXZ_ECHO and "temperature" not in state.preempted


def test_a_refused_fan_call_takes_back_the_speed_a_stop_carried_on() -> None:
    """High goes out; a stop is sent while its call is out and carries high on in its own
    write; then the fan call raises. The carried high was that call's copy: it leaves the
    write, a refused value until its own call's deadline (60), and only the stop is in
    flight."""
    state = cooling_with(72.0, fan="low")
    speed = issue(state, {"fan_mode": "high"}, shows("cool", 72.0, fan="low"), at=0.0)
    issue(state, {"hvac_mode": "off"}, shows("cool", 72.0, fan="low"), at=1.0)
    pending = state.pending
    assert pending is not None and pending.unconfirmed == {"hvac_mode", "fan"}
    refuse_write(state, speed, PLAIN, now=1.0)
    pending = state.pending
    assert pending is not None and pending.unconfirmed == {"hvac_mode"}
    assert state.refused == {"fan": [("high", time_approx(ECHO_TIMEOUT))]}


def test_outside_the_lock_a_refused_first_call_of_one_delivery_takes_back_the_value_the_second_displaced() -> None:
    """One delivery sends heat and then cool; the first call raises after the second went out
    (which the head's lock never lets happen). Its heat is the displaced write, not the cool in flight."""
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="off", temperature=66.0))
    first = issue(state, {"hvac_mode": "heat"}, shows("off", 66.0), at=0.0, delivery=4)
    issue(state, {"hvac_mode": "cool"}, shows("off", 66.0), at=0.1, delivery=4)
    refuse_write(state, first, PLAIN, now=0.1)
    pending = state.pending
    assert pending is not None and dict(pending.written) == {"hvac_mode": "cool"}
    assert pending.unconfirmed == {"hvac_mode"}
    assert state.preempted == {}
    assert state.refused == {"hvac_mode": [("heat", time_approx(ECHO_TIMEOUT))]}


def test_a_refused_call_still_in_flight_is_taken_from_the_write_in_flight() -> None:
    """Heat, a stop and heat again, all at t=0: the first heat and the refused second one can
    land until the same moment. The refused call's copy is the write in flight's, so nothing of
    heat holds the gate any longer, and the first heat is still a displaced write."""
    state = cooling_with(70.0)
    shown = shows("cool", 70.0)
    issue(state, {"hvac_mode": "heat"}, shown, at=0.0)
    issue(state, {"hvac_mode": "off"}, shown, at=0.0)
    again = issue(state, {"hvac_mode": "heat"}, shown, at=0.0)
    refuse_write(state, again, PLAIN, now=0.0)
    assert state.pending is None
    assert displaced(state) == {"hvac_mode": [("heat", time_approx(ECHO_TIMEOUT)), ("off", time_approx(ECHO_TIMEOUT))]}
    assert state.refused == {"hvac_mode": [("heat", time_approx(ECHO_TIMEOUT))]}


def test_a_refused_call_of_one_delivery_takes_back_only_its_own_copy() -> None:
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="off", temperature=66.0))
    issue(state, {"hvac_mode": "heat"}, shows("off", 66.0), at=0.0, delivery=4)
    second = issue(state, {"hvac_mode": "heat", "temperature": 70.0}, shows("off", 66.0), at=0.1, delivery=4)
    refuse_write(state, second, PLAIN, now=0.1)
    pending = state.pending
    assert pending is not None
    assert dict(pending.written) == {"hvac_mode": "heat"} and pending.copies == {"hvac_mode": (Copy(time_approx(ECHO_TIMEOUT), 1),)}
    assert pending.unconfirmed == {"hvac_mode"}
    # Both refused values may have gone out on this head.
    assert state.refused == {
        "hvac_mode": [("heat", time_approx(0.1 + ECHO_TIMEOUT))],
        "temperature": [(70.0, time_approx(0.1 + ECHO_TIMEOUT))],
    }
    assert report(state, shows("heat", 66.0), at=1.0, previous=shows("off", 66.0)).confirmed_now
    assert state.preempted == {} and state.refused == {"temperature": [(70.0, time_approx(0.1 + ECHO_TIMEOUT))]}


def test_a_refused_value_pressed_after_an_adopted_press_is_a_person_while_the_write_is_in_flight() -> None:
    """The refused 70 counts no copy: once a person's change of the setpoint is adopted, a
    person's 70 is the person's, even with the rest of that delivery still in flight."""
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="off", temperature=66.0))
    issue(state, {"hvac_mode": "heat"}, shows("off", 66.0), at=0.0, delivery=4)
    refuse_write(state, issue(state, {"temperature": 70.0}, shows("off", 66.0), at=0.1, delivery=4), PLAIN, now=0.1)
    assert report(state, shows("off", 80.0), at=1.0, previous=shows("off", 66.0)).field_actors["temperature"] == EXTERNAL
    mark_pressed(state, ("temperature",), shows("off", 80.0), PLAIN)
    seen = report(state, shows("off", 70.0), at=2.0, previous=shows("off", 80.0))
    assert seen.field_actors["temperature"] == EXTERNAL
    assert state.pending is not None and state.pending.unconfirmed == {"hvac_mode"}


def test_a_field_of_the_write_in_flight_that_showed_has_no_copy_left() -> None:
    """The mode of a two-call delivery showed; its setpoint is still to come. The one heat that
    went out has landed, so a person's heat after an adopted change is the person's."""
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="off", temperature=66.0))
    issue(state, {"hvac_mode": "heat"}, shows("off", 66.0), at=0.0, delivery=6)
    issue(state, {"temperature": 70.0}, shows("off", 66.0), at=0.1, delivery=6)
    assert report(state, shows("heat", 66.0), at=1.0, previous=shows("off", 66.0)).field_actors["hvac_mode"] == MXZ_ECHO
    assert state.pending is not None and state.pending.unconfirmed == {"temperature"}
    assert report(state, shows("cool", 66.0), at=2.0, previous=shows("heat", 66.0)).field_actors["hvac_mode"] == EXTERNAL
    mark_pressed(state, ("hvac_mode",), shows("cool", 66.0), PLAIN)
    seen = report(state, shows("heat", 66.0), at=3.0, previous=shows("cool", 66.0))
    assert seen.field_actors["hvac_mode"] == EXTERNAL
    # Its adoption is the person's too: nothing of MXZ's explains it.
    assert mark_pressed(state, ("hvac_mode",), shows("heat", 66.0), PLAIN)
    assert state.confirmed.hvac_mode == "heat"


def test_a_refusal_with_nothing_in_flight_takes_nothing() -> None:
    state = cooling_with(70.0)
    issued = issue(state, {"temperature": 72.0}, shows("cool", 70.0), at=0.0)
    assert report(state, shows("cool", 72.0), at=1.0).confirmed_now
    after = write_state_record(state)
    assert not refuse_write(state, issued, PLAIN, now=1.0)
    assert write_state_record(state) == after and state.refused == {}


def test_a_refused_call_that_may_have_gone_out_stays_mxzs_until_its_deadline() -> None:
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="off", temperature=70.0))
    issued = issue(state, {"hvac_mode": "heat"}, shows("off", 70.0), at=0.0)
    assert not refuse_write(state, issued, PLAIN, now=0.0)
    assert state.pending is None
    assert state.refused == {"hvac_mode": [("heat", time_approx(ECHO_TIMEOUT))]}
    # Refused values never hold the send gate or arm a wakeup.
    assert next_deadline(state) is None
    assert report(state, shows("heat", 70.0), at=5.0).field_actors["hvac_mode"] == MXZ_ECHO
    assert state.refused == {}
    assert state.confirmed.hvac_mode == "heat"


def test_a_retry_after_a_refusal_is_confirmed_by_its_own_echo() -> None:
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="off", temperature=70.0))
    refuse_write(state, issue(state, {"hvac_mode": "heat"}, shows("off", 70.0), at=0.0), PLAIN, now=0.0)
    issue(state, {"hvac_mode": "heat"}, shows("off", 70.0), at=1.0)
    seen = report(state, shows("heat", 70.0), at=1.5)
    assert seen.confirmed_now
    assert state.pending is None and state.refused == {}


def test_a_write_in_flight_landing_passes_the_refused_calls_before_it() -> None:
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="off", temperature=70.0))
    refuse_write(state, issue(state, {"hvac_mode": "heat"}, shows("off", 70.0), at=0.0), PLAIN, now=0.0)
    refuse_write(state, issue(state, {"hvac_mode": "cool"}, shows("off", 70.0), at=1.0), PLAIN, now=1.0)
    issue(state, {"hvac_mode": "fan_only"}, shows("off", 70.0), at=2.0)
    assert report(state, shows("fan_only", 70.0), at=3.0).confirmed_now
    assert state.refused == {}
    assert report(state, shows("heat", 70.0), at=4.0).field_actors["hvac_mode"] == EXTERNAL


def test_a_refused_value_counts_no_copy() -> None:
    """The head shows heat: whichever call that was, a refused value counts no copy, so every
    refused value of the field is done (RefusedLeavesNoCopy)."""
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="off", temperature=70.0))
    refuse_write(state, issue(state, {"hvac_mode": "heat"}, shows("off", 70.0), at=0.0), PLAIN, now=0.0)
    refuse_write(state, issue(state, {"hvac_mode": "cool"}, shows("off", 70.0), at=1.0), PLAIN, now=1.0)
    issue(state, {"hvac_mode": "heat"}, shows("off", 70.0), at=2.0, kind="floor_safety")
    assert report(state, shows("heat", 70.0), at=3.0).confirmed_now
    assert state.refused == {} and state.preempted == {}
    assert report(state, shows("cool", 70.0), at=4.0).field_actors["hvac_mode"] == EXTERNAL


def test_a_refused_fan_speed_shown_ends_every_refused_speed() -> None:
    state = cooling_with(70.0, fan="low")
    refuse_write(state, issue(state, {"fan_mode": "high"}, shows("cool", 70.0, fan="low"), at=0.0), PLAIN, now=0.0)
    refuse_write(state, issue(state, {"fan_mode": "medium"}, shows("cool", 70.0, fan="low"), at=1.0), PLAIN, now=1.0)
    assert state.refused == {"fan": [("high", time_approx(60.0)), ("medium", time_approx(61.0))]}
    assert report(state, shows("cool", 70.0, fan="high"), at=2.0).field_actors["fan"] == MXZ_ECHO
    assert state.refused == {}
    refuse_write(state, issue(state, {"fan_mode": "quiet"}, shows("cool", 70.0, fan="high"), at=3.0), PLAIN, now=3.0)
    issue(state, {"fan_mode": "auto"}, shows("cool", 70.0, fan="high"), at=4.0)
    assert report(state, shows("cool", 70.0, fan="auto"), at=5.0).confirmed_now
    assert state.refused == {}


def test_a_refused_value_pressed_after_its_deadline_is_a_person() -> None:
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="off", temperature=70.0))
    refuse_write(state, issue(state, {"hvac_mode": "heat"}, shows("off", 70.0), at=0.0), PLAIN, now=0.0)
    assert report(state, shows("heat", 70.0), at=ECHO_TIMEOUT).field_actors["hvac_mode"] == EXTERNAL
    assert state.refused == {}


def test_an_adopted_press_forgets_a_refused_value() -> None:
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="off", temperature=70.0))
    refuse_write(state, issue(state, {"hvac_mode": "heat"}, shows("off", 70.0), at=0.0), PLAIN, now=0.0)
    assert mark_pressed(state, ("hvac_mode",), shows("cool", 70.0), PLAIN)
    assert state.refused == {}
    assert report(state, shows("heat", 70.0), at=10.0).field_actors["hvac_mode"] == EXTERNAL


def test_a_refused_value_refused_again_keeps_one_entry() -> None:
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="off", temperature=70.0))
    refuse_write(state, issue(state, {"hvac_mode": "heat"}, shows("off", 70.0), at=0.0), PLAIN, now=0.0)
    refuse_write(state, issue(state, {"hvac_mode": "heat"}, shows("off", 70.0), at=5.0), PLAIN, now=5.0)
    assert state.refused == {"hvac_mode": [("heat", time_approx(5.0 + ECHO_TIMEOUT))]}


def test_a_refusal_after_the_write_moved_on_takes_back_the_displaced_copy() -> None:
    """The refused 72 was displaced by a stop while its call was out. On a head that may send a
    call before it raises, it is a refused value, which counts no copy: it no longer holds the
    gate, and a stop's echo ends it. A refusal of the stop leaves the displaced 72 alone."""
    state = cooling_with(70.0)
    first = issue(state, {"temperature": 72.0}, shows("cool", 70.0), at=0.0)
    issue(state, {"hvac_mode": "off"}, shows("cool", 70.0), at=1.0)
    assert not refuse_write(state, first, PLAIN, now=1.0)
    assert state.preempted == {}
    assert state.refused == {"temperature": [(72.0, time_approx(ECHO_TIMEOUT))]}
    assert next_deadline(state) == time_approx(1.0 + ECHO_TIMEOUT)

    other = cooling_with(70.0)
    issue(other, {"temperature": 72.0}, shows("cool", 70.0), at=0.0)
    stop = issue(other, {"hvac_mode": "off"}, shows("cool", 70.0), at=1.0)
    assert refuse_write(other, stop, PLAIN, now=1.0) is False
    assert other.pending is None
    assert displaced(other) == {"temperature": [(72.0, time_approx(ECHO_TIMEOUT))]}
    assert other.refused == {"hvac_mode": [("off", time_approx(1.0 + ECHO_TIMEOUT))]}


def test_a_refused_fan_call_opens_the_gate_and_stays_mxzs_until_its_deadline() -> None:
    state = cooling_with(70.0, fan="low")
    issued = issue(state, {"fan_mode": "medium"}, shows("cool", 70.0, fan="low"))
    refuse_write(state, issued, PLAIN, now=0.0)
    assert state.pending is None
    assert state.fan == FanEchoState(last="medium", prior="low")
    assert state.refused == {"fan": [("medium", time_approx(ECHO_TIMEOUT))]}
    # Two more speeds roll it out of the fan memory; it can still land.
    issue(state, {"fan_mode": "high"}, shows("cool", 70.0, fan="low"), at=1.0)
    issue(state, {"fan_mode": "auto"}, shows("cool", 70.0, fan="low"), at=2.0)
    assert state.fan == FanEchoState(last="auto", prior="high")
    assert report(state, shows("cool", 70.0, fan="medium"), at=3.0).field_actors["fan"] == MXZ_ECHO
    assert "fan" not in state.refused


def test_a_refused_call_of_one_delivery_keeps_the_rest_of_it() -> None:
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="off", temperature=66.0))
    issue(state, {"hvac_mode": "heat"}, shows("off", 66.0), delivery=2)
    second = issue(state, {"temperature": 70.0}, shows("off", 66.0), delivery=2)
    refuse_write(state, second, PLAIN, now=0.0)
    pending = state.pending
    assert pending is not None
    assert pending.unconfirmed == {"hvac_mode"}
    assert state.refused == {"temperature": [(70.0, time_approx(ECHO_TIMEOUT))]}


# A blank head -----------------------------------------------------------------------------


def test_a_write_to_a_blank_head_is_never_taken_as_shown() -> None:
    state = HeadWriteState()
    issue(state, {"hvac_mode": "cool", "temperature": 72.0}, shows("cool", None), at=0.0)
    assert state.pending is not None and dict(state.pending.written) == {"temperature": 72.0}
    expire_write(state, now=ECHO_TIMEOUT)
    assert state.confirmed == HeadSnapshot(hvac_mode="cool")
    refused = HeadWriteState()
    refuse_write(refused, issue(refused, {"temperature": 72.0}, shows("off", None), unsent=ESPHOME_TEMP), PLAIN, now=0.0)
    assert refused.confirmed.temperature is None


def test_a_shown_value_is_never_forgotten() -> None:
    state = cooling_with(70.0)
    issue(state, {"temperature": 70.0}, shows("cool", None), at=0.0)
    expire_write(state, now=ECHO_TIMEOUT)
    assert state.confirmed.temperature == 70.0
    report(state, shows("unavailable"), at=61.0)
    assert state.confirmed.temperature == 70.0


# A cloud head ------------------------------------------------------------------------------


def cloud_head(*, startup: bool, at: float = 0.0, confirm_wait: float = 90.0) -> HeadWriteState:
    return HeadWriteState(
        confirmed=HeadSnapshot(hvac_mode="heat", temperature=68.0),
        fan=FanEchoState(last="low", prior="low"),
        cloud=CloudWindowState(window_until=at + confirm_wait, confirm_wait=confirm_wait, startup=startup),
    )


def test_a_cloud_write_waits_out_the_whole_confirm_wait() -> None:
    state = cloud_head(startup=False, confirm_wait=600.0)
    shown = shows("heat", 68.0, fan="low")
    cloud_batch_sent(state.cloud, 10.0, ("cool", 72.0, "medium"), shown)
    issue(state, {"hvac_mode": "cool"}, shown, at=10.0, kind="cloud_batch", delivery=1)
    pending = state.pending
    assert pending is not None and pending.deadline == time_approx(610.0)
    # A slow vendor cloud shows it after five minutes: still MXZ's.
    seen = report(state, shows("cool", 68.0, fan="low"), at=310.0)
    assert seen.field_actors["hvac_mode"] == MXZ_ECHO


def test_an_optimistic_cloud_echo_leaves_the_window_open() -> None:
    state = cloud_head(startup=False)
    shown = shows("heat", 68.0, fan="low")
    window = state.cloud
    assert window is not None
    cloud_batch_sent(window, 0.0, ("cool", 72.0, None), shown)
    issue(state, {"hvac_mode": "cool"}, shown, at=0.0, kind="cloud_batch", delivery=1)
    issue(state, {"temperature": 72.0}, shown, at=0.0, kind="cloud_batch", delivery=1)
    # The integration's own cache shows the batch at once.
    assert report(state, shows("cool", 72.0, fan="low"), at=0.1).confirmed_now
    assert state.pending is None
    assert window.window_until == time_approx(90.0) and not window.confirmed
    # A late poll from before the batch is stale, and takes nothing.
    late = report(state, shows("heat", 68.0, fan="low"), at=20.0)
    assert late.field_actors["hvac_mode"] == CLOUD_STALE
    assert late.field_actors["temperature"] == CLOUD_STALE
    assert state.confirmed == HeadSnapshot(hvac_mode="cool", temperature=72.0)
    # A value the head never had is a person's, window or not.
    assert report(state, shows("cool", 66.0, fan="low"), at=30.0).field_actors["temperature"] == EXTERNAL
    # Once the window closes, the old setpoint is a person's too.
    assert report(state, shows("cool", 68.0, fan="low"), at=90.0).field_actors["temperature"] == EXTERNAL


def test_every_report_in_a_cloud_heads_startup_window_is_stale_but_its_own_echo() -> None:
    state = cloud_head(startup=True)
    state.pending = PendingWrite(
        {"temperature": 72.0}, HeadSnapshot(hvac_mode="heat", temperature=68.0), frozenset({"temperature"}),
        0.0, WALL, 90.0, "cloud_batch", from_restart=True,
    )
    seen = report(state, shows("heat", 72.0, fan="medium"), at=5.0)
    assert seen.field_actors == {"hvac_mode": CLOUD_STALE, "temperature": MXZ_ECHO, "fan": CLOUD_STALE}
    assert state.pending is None
    assert report(state, shows("cool", 72.0), at=95.0).field_actors["hvac_mode"] == EXTERNAL


def test_a_cloud_batch_superseding_another_leaves_its_values_to_the_window() -> None:
    state = cloud_head(startup=False, confirm_wait=600.0)
    window = state.cloud
    assert window is not None
    shown = shows("heat", 68.0, fan="low")
    cloud_batch_sent(window, 0.0, ("heat", 70.0, "medium"), shown)
    issue(state, {"temperature": 70.0}, shown, at=0.0, kind="cloud_batch", delivery=1)
    issue(state, {"fan_mode": "medium"}, shown, at=0.0, kind="cloud_batch", delivery=1)
    cloud_batch_sent(window, 300.0, ("heat", 70.0, "high"), shown)
    issue(state, {"fan_mode": "high"}, shown, at=300.0, kind="cloud_batch", delivery=2)
    pending = state.pending
    assert pending is not None
    # The window keeps the superseded speed; the setpoint the first batch sent is still the
    # one MXZ wants, so it stays in flight with the new speed.
    assert state.preempted == {}
    assert dict(pending.written) == {"temperature": 70.0, "fan": "high"}
    assert pending.deadline == time_approx(900.0)
    assert window.older_fans == {"low", "medium"}
    assert window.older_setpoints == {68.0}
    late = report(state, shows("heat", 68.0, fan="medium"), at=320.0)
    assert late.field_actors["fan"] == CLOUD_STALE
    assert late.field_actors["temperature"] == CLOUD_STALE
    assert report(state, shows("heat", 70.0, fan="medium"), at=330.0).field_actors["temperature"] == MXZ_ECHO


def test_a_cloud_window_never_makes_a_range_bound_stale() -> None:
    state = cloud_head(startup=False)
    window = state.cloud
    assert window is not None
    cloud_batch_sent(window, 0.0, ("heat", 70.0, None), shows("heat", 68.0, fan="low"))
    assert window.older_setpoints == {68.0}
    # A batch never sends a range bound, so a bound that moves inside the window is a person's
    # even at a value the window counts as an older setpoint.
    seen = report(
        state, shows("heat", 68.0, low=68.0, fan="low"), at=10.0, previous=shows("heat", 68.0, fan="low"),
    )
    assert seen.field_actors["target_temp_low"] == EXTERNAL


def test_a_cloud_batch_to_a_blank_head_supersedes_no_mode() -> None:
    window = CloudWindowState(window_until=0.0, startup=False)
    cloud_batch_sent(window, 0.0, ("heat", 70.0, None), shows())
    assert window.older_modes == set()
    cloud_batch_sent(window, 10.0, ("cool", 70.0, None), shows())
    # The first batch's mode never showed but may still land: it is older now.
    assert window.older_modes == {"heat"}


def test_a_cloud_batch_after_a_confirmed_one_starts_a_fresh_window() -> None:
    window = CloudWindowState(window_until=0.0, startup=False)
    cloud_batch_sent(window, 0.0, ("heat", 70.0, "medium"), shows("cool", 72.0, fan="low"))
    assert window.older_modes == {"cool"} and window.older_fans == {"low"} and window.older_setpoints == {72.0}
    cloud_batch_sent(window, 100.0, ("heat", None, None), shows("heat", 70.0, fan="medium"))
    # Unconfirmed: the first batch's mode is older now; no fan or setpoint was superseded.
    assert window.older_modes == {"cool"}
    assert window.last_fan == "medium" and window.last_setpoint == 70.0
    window.confirmed = True
    cloud_batch_sent(window, 200.0, ("cool", 72.0, None), shows("heat", 70.0, fan="medium"))
    assert window.older_modes == {"heat"}
    assert window.older_setpoints == {70.0}
    assert window.older_fans == set()
    assert window.window_until == time_approx(290.0) and not window.confirmed and not window.startup


def test_a_cloud_deadline_is_never_before_the_window_closes() -> None:
    state = cloud_head(startup=True, confirm_wait=30.0, at=0.0)
    window = state.cloud
    assert window is not None
    window.window_until = 500.0
    issue(state, {"hvac_mode": "dry"}, shows("heat", 68.0), at=10.0, kind="manual_dry")
    assert state.pending is not None and state.pending.deadline == time_approx(500.0)
    window.window_until = 0.0
    issue(state, {"hvac_mode": "cool"}, shows("heat", 68.0), at=10.0, kind="manual_dry")
    assert state.pending is not None and state.pending.deadline == time_approx(10.0 + ECHO_TIMEOUT)


# Restart -----------------------------------------------------------------------------------


def in_flight() -> HeadWriteState:
    state = HeadWriteState(confirmed=HeadSnapshot(hvac_mode="cool", temperature=70.0))
    issue(state, {"hvac_mode": "cool", "temperature": 72.0}, shows("cool", 70.0), at=0.0, unsent=ESPHOME_TEMP)
    state.preempted = {"temperature": [(71.0, 50.0, 0)]}
    state.refused = {"hvac_mode": [("heat", 40.0)]}
    return state


def test_a_record_restores_what_can_still_land() -> None:
    state = in_flight()
    record = write_state_record(state)
    assert record == {
        "v": 1,
        "confirmed": {"hvac_mode": "cool", "temperature": 70.0, "target_temp_low": None, "target_temp_high": None},
        "pending": {
            "written": {"temperature": 72.0},
            "baseline": {"hvac_mode": "cool", "temperature": 70.0},
            "unconfirmed": ["temperature"],
            "sent_wall": WALL,
            "kind": "delivery",
            "unsent_fields": ["temperature"],
        },
        "preempted": {"temperature": [71.0]},
        "refused": {"hvac_mode": ["heat"]},
    }
    restored = write_state_restored(record, now=500.0, deadline=560.0)
    assert restored is not None
    assert restored.confirmed == state.confirmed
    pending = restored.pending
    assert pending is not None
    assert dict(pending.written) == {"temperature": 72.0}
    assert pending.baseline == HeadSnapshot(hvac_mode="cool", temperature=70.0)
    assert pending.unsent_fields == ESPHOME_TEMP
    assert (pending.sent_at, pending.sent_wall, pending.deadline) == (time_approx(500.0), time_approx(WALL), time_approx(560.0))
    assert pending.from_restart and pending.delivery_id is None
    assert displaced(restored) == {"temperature": [(71.0, time_approx(560.0))]}
    assert restored.refused == {"hvac_mode": [("heat", time_approx(560.0))]}
    assert restored.fan == FanEchoState() and restored.cloud is None
    # An idle head keeps only what it showed.
    idle = cooling_with(70.0)
    idle.last_confirmed_wall = WALL
    assert write_state_record(idle) == {
        "v": 1, "confirmed_wall": WALL,
        "confirmed": {"hvac_mode": "cool", "temperature": 70.0, "target_temp_low": None, "target_temp_high": None},
    }
    again = write_state_restored(write_state_record(idle), now=0.0, deadline=60.0)
    assert again is not None and again.last_confirmed_wall == time_approx(WALL) and again.pending is None


def test_a_record_keeps_a_cleared_baseline() -> None:
    state = in_flight()
    mark_pressed(state, ("temperature",), shows("cool", 68.0), PLAIN)
    record = write_state_record(state)
    assert record["pending"]["baseline_cleared"] == ["temperature"]
    restored = write_state_restored(record, now=0.0, deadline=60.0)
    assert restored is not None and restored.pending is not None
    assert restored.pending.baseline_cleared == {"temperature"}


def test_a_record_keeps_how_often_the_write_went_out() -> None:
    state = cooling_with(70.0)
    issue(state, {"temperature": 72.0}, shows("cool", 70.0), at=0.0, kind="floor_safety")
    issue(state, {"temperature": 72.0}, shows("cool", 70.0), at=5.0, kind="floor_safety")
    record = write_state_record(state)
    assert record["pending"]["copies"] == {"temperature": 2}
    restored = write_state_restored(record, now=0.0, deadline=60.0)
    assert restored is not None and restored.pending is not None
    # A start knows how often each field went out, not when: each copy it restores ends with
    # the restored write and is no call's.
    assert restored.pending.copies == {"temperature": (Copy(time_approx(60.0), 0), Copy(time_approx(60.0), 0))}
    assert "copies" not in write_state_record(in_flight())["pending"]


def test_a_unit_switch_keeps_only_the_fan_in_flight() -> None:
    state = in_flight()
    record = write_state_record(state)
    assert write_state_restored(record, now=0.0, deadline=60.0, same_unit=False) == HeadWriteState()
    state.pending = PendingWrite(
        {"temperature": 72.0, "fan": "auto"}, HeadSnapshot(temperature=70.0),
        frozenset({"temperature", "fan"}), 0.0, WALL, 60.0, "delivery",
    )
    restored = write_state_restored(write_state_record(state), now=0.0, deadline=60.0, same_unit=False)
    assert restored is not None and restored.pending is not None
    assert dict(restored.pending.written) == {"fan": "auto"}
    assert restored.pending.baseline == HeadSnapshot()
    assert restored.confirmed == HeadSnapshot() and restored.preempted == {} and restored.refused == {}


def test_a_unit_switch_keeps_a_refused_fan_speed_with_nothing_in_flight() -> None:
    state = cooling_with(70.0, fan="low")
    refuse_write(state, issue(state, {"fan_mode": "high"}, shows("cool", 70.0, fan="low"), at=0.0), PLAIN, now=0.0)
    refuse_write(state, issue(state, {"temperature": 72.0}, shows("cool", 70.0, fan="low"), at=1.0), PLAIN, now=1.0)
    assert state.pending is None and set(state.refused) == {"fan", "temperature"}
    restored = write_state_restored(write_state_record(state), now=0.0, deadline=60.0, same_unit=False)
    assert restored is not None and restored.pending is None
    assert restored.refused == {"fan": [("high", time_approx(60.0))]}


def test_a_record_with_an_empty_list_keeps_no_entry() -> None:
    record = {"v": 1, "confirmed": {}, "preempted": {"temperature": []}, "refused": {"fan": []}}
    restored = write_state_restored(record, now=0.0, deadline=60.0)
    assert restored is not None and restored.preempted == {} and restored.refused == {}


@pytest.mark.parametrize("record", [
    None, [], {"v": 2, "confirmed": {}}, {"v": 1}, {"v": 1, "confirmed": []},
    {"v": 1, "confirmed": {"temperature": "warm"}},
    {"v": 1, "confirmed": {"hvac_mode": 3}},
    {"v": 1, "confirmed": {"temperature": float("nan")}},
    {"v": 1, "confirmed": {"temperature": True}},
    {"v": 1, "confirmed": {}, "confirmed_wall": "noon"},
    {"v": 1, "confirmed": {}, "pending": {"written": {}, "unconfirmed": []}},
    {"v": 1, "confirmed": {}, "pending": "x"},
    {"v": 1, "confirmed": {}, "pending": {"written": {"temperature": 72.0}, "unconfirmed": ["temperature"],
                                          "kind": "guess", "sent_wall": WALL}},
    {"v": 1, "confirmed": {}, "pending": {"written": {"temperature": 72.0}, "unconfirmed": ["fan"],
                                          "kind": "delivery", "sent_wall": WALL}},
    {"v": 1, "confirmed": {}, "pending": {"written": {"fan": 2}, "unconfirmed": ["fan"],
                                          "kind": "delivery", "sent_wall": WALL}},
    {"v": 1, "confirmed": {}, "pending": {"written": {"temperature": 72.0}, "unconfirmed": "temperature",
                                          "kind": "delivery", "sent_wall": WALL}},
    {"v": 1, "confirmed": {}, "pending": {"written": {"temperature": 72.0}, "unconfirmed": ["temperature"],
                                          "kind": "delivery", "sent_wall": None}},
    {"v": 1, "confirmed": {}, "pending": {"written": {"temperature": 72.0}, "unconfirmed": ["temperature"],
                                          "kind": "delivery", "sent_wall": WALL, "baseline": {"temperature": "x"}}},
    {"v": 1, "confirmed": {}, "pending": {"written": {"temperature": 72.0}, "unconfirmed": ["temperature"],
                                          "kind": "delivery", "sent_wall": WALL, "unsent_fields": ["vane"]}},
    {"v": 1, "confirmed": {}, "pending": {"written": {"temperature": 72.0}, "unconfirmed": ["temperature"],
                                          "kind": "delivery", "sent_wall": WALL, "copies": 2}},
    {"v": 1, "confirmed": {}, "pending": {"written": {"temperature": 72.0}, "unconfirmed": ["temperature"],
                                          "kind": "delivery", "sent_wall": WALL, "copies": {"temperature": 0}}},
    {"v": 1, "confirmed": {}, "pending": {"written": {"temperature": 72.0}, "unconfirmed": ["temperature"],
                                          "kind": "delivery", "sent_wall": WALL, "copies": {"temperature": 1}}},
    {"v": 1, "confirmed": {}, "pending": {"written": {"temperature": 72.0}, "unconfirmed": ["temperature"],
                                          "kind": "delivery", "sent_wall": WALL, "copies": {"temperature": 2.0}}},
    {"v": 1, "confirmed": {}, "pending": {"written": {"temperature": 72.0}, "unconfirmed": ["temperature"],
                                          "kind": "delivery", "sent_wall": WALL, "copies": {"fan": 2}}},
    {"v": 1, "confirmed": {}, "preempted": {"fan": ["low"]}},
    {"v": 1, "confirmed": {}, "preempted": {"temperature": 71.0}},
    {"v": 1, "confirmed": {}, "refused": {"temperature": ["x"]}},
    {"v": 1, "confirmed": {}, "refused": []},
])
def test_a_record_that_is_not_one_restores_nothing(record: Any) -> None:
    assert write_state_restored(record, now=0.0, deadline=60.0) is None


def test_a_start_confirms_a_write_the_head_took_while_ha_was_down() -> None:
    state = write_state_restored(write_state_record(in_flight()), now=0.0, deadline=60.0)
    assert state is not None
    assert reconcile_startup(state, shows("cool", 72.0), PLAIN, held=False)
    assert state.pending is None
    assert state.confirmed.temperature == 72.0


def test_a_start_does_not_take_what_the_head_showed_before_for_the_write_landing() -> None:
    state = cooling_with(72.0)
    state.pending = PendingWrite(
        {"temperature": 72.0}, HeadSnapshot(hvac_mode="cool", temperature=70.0), frozenset({"temperature"}),
        0.0, WALL, 60.0, "floor_safety", from_restart=True,
    )
    assert not reconcile_startup(state, shows("cool", 72.0), PLAIN, held=False)
    assert state.pending is not None
    state.confirmed = HeadSnapshot(hvac_mode="cool", temperature=70.0)
    state.preempted = {"temperature": [(72.0, 60.0, 0)]}
    assert not reconcile_startup(state, shows("cool", 72.0), PLAIN, held=False)
    state.preempted = {}
    state.refused = {"temperature": [(72.0, 60.0)]}
    assert not reconcile_startup(state, shows("cool", 72.0), PLAIN, held=False)
    assert state.pending is not None


def test_a_start_keeps_waiting_on_a_head_that_shows_something_else() -> None:
    state = write_state_restored(write_state_record(in_flight()), now=0.0, deadline=60.0)
    assert state is not None
    assert not reconcile_startup(state, shows("cool", 74.0), PLAIN, held=False)
    assert state.pending is not None and state.pending.unconfirmed == {"temperature"}
    assert state.confirmed.temperature == 70.0
    assert not reconcile_startup(HeadWriteState(), shows("cool", 74.0), PLAIN, held=False)


def fan_restart(last: str, shown_fan: str | None, *, held: bool) -> tuple[HeadWriteState, bool]:
    state = HeadWriteState(fan=FanEchoState(last=last, prior="high"))
    state.pending = PendingWrite(
        {"fan": "auto", "temperature": 72.0}, HeadSnapshot(temperature=70.0),
        frozenset({"fan", "temperature"}), 0.0, WALL, 60.0, "delivery", from_restart=True,
    )
    return state, reconcile_startup(state, shows("cool", 70.0, fan=shown_fan), PLAIN, held=held)


def test_a_start_keeps_a_fan_write_only_where_the_fan_record_owns_it() -> None:
    waiting, changed = fan_restart("auto", "high", held=False)
    assert not changed
    assert waiting.pending is not None and waiting.pending.unconfirmed == {"fan", "temperature"}
    landed, changed = fan_restart("auto", "auto", held=False)
    assert changed
    assert landed.pending is not None and landed.pending.unconfirmed == {"temperature"}
    assert landed.fan == FanEchoState(last="auto", prior="high")
    for last, held in (("auto", True), ("quiet", False)):
        dropped, changed = fan_restart(last, "high", held=held)
        assert changed
        assert dropped.pending is not None and dict(dropped.pending.written) == {"temperature": 72.0}
        assert dropped.fan.last == last


def test_a_start_with_only_a_disowned_fan_in_flight_has_nothing_in_flight() -> None:
    state = HeadWriteState(fan=FanEchoState(last="auto", prior="high"))
    state.pending = PendingWrite(
        {"fan": "auto"}, HeadSnapshot(), frozenset({"fan"}), 0.0, WALL, 60.0, "delivery", from_restart=True,
    )
    assert reconcile_startup(state, shows("cool", 70.0, fan="high"), PLAIN, held=True)
    assert state.pending is None


# A head showing cool 70 at high, and what a fan record a start restores can say of the fan
# speed in flight: a person holds the fan, or its last speed is not the one MXZ sent.
STARTING_AT_HIGH = shows("cool", 70.0, fan="high")
DISOWNED_FAN = pytest.mark.parametrize(
    ("held", "fan_memory"),
    [(True, FanEchoState(last="auto", prior="high")), (False, FanEchoState(last="quiet", prior="high"))],
    ids=["fan_held", "fan_record_without_the_speed"],
)


def temperature_and_fan_restored(*, temperature_copies: int, fan_copies: int) -> HeadWriteState:
    """One delivery sent 72 and then auto to a head at cool 70 and high, each field as often as
    asked, and HA stopped with both in flight: the record a start restores from it."""
    state = cooling_with(70.0, fan="high")
    for _copy in range(temperature_copies):
        issue(state, {"temperature": 72.0}, STARTING_AT_HIGH, at=0.0, delivery=1)
    for _copy in range(fan_copies):
        issue(state, {"fan_mode": "auto"}, STARTING_AT_HIGH, at=0.0, delivery=1)
    pending = state.pending
    assert pending is not None and pending.unconfirmed == {"temperature", "fan"}
    assert pending.copies_of("temperature") == temperature_copies and pending.copies_of("fan") == fan_copies
    restored = write_state_restored(write_state_record(state), now=100.0, deadline=160.0)
    assert restored is not None
    return restored


def assert_waits_on_72_alone(state: HeadWriteState, fan_memory: FanEchoState) -> None:
    pending = state.pending
    assert pending is not None
    assert dict(pending.written) == {"temperature": 72.0} and pending.unconfirmed == {"temperature"}
    assert pending.copies == {} and set(pending.groups) == {"temperature"}
    assert pending.from_restart and pending.deadline == time_approx(160.0)
    assert state.fan == fan_memory
    assert "fan" not in write_state_record(state)["pending"]["written"]
    seen = report(state, shows("cool", 72.0, fan="high"), at=101.0, previous=STARTING_AT_HIGH)
    assert seen.field_actors["temperature"] == MXZ_ECHO
    assert state.pending is None and state.confirmed.temperature == 72.0


@DISOWNED_FAN
@pytest.mark.parametrize("fan_copies", [1, 2], ids=["fan_sent_once", "fan_sent_twice"])
def test_a_start_drops_a_restored_fan_speed_the_fan_record_does_not_own(
    held: bool, fan_memory: FanEchoState, fan_copies: int,
) -> None:
    """A start drops the fan speed from the write it restored, with the copies it counted and
    the copy group it had, and keeps waiting on the setpoint."""
    state = temperature_and_fan_restored(temperature_copies=1, fan_copies=fan_copies)
    state.fan = fan_memory
    assert reconcile_startup(state, STARTING_AT_HIGH, PLAIN, held=held)
    assert state.preempted == {} and state.refused == {}
    assert_waits_on_72_alone(state, fan_memory)


@DISOWNED_FAN
def test_a_start_drops_a_fan_speed_a_legacy_record_left_in_flight(held: bool, fan_memory: FanEchoState) -> None:
    """The same for the write a start builds from the legacy records: a setpoint in flight, and a
    fan record that kept older speeds, so its last one is in flight too."""
    state = legacy({"temperature": [[70.0, 0], [72.0, 1]]}, fan=FanEchoState(last="auto", prior="high"), fan_behind=True)
    assert state.pending is not None and dict(state.pending.written) == {"temperature": 72.0, "fan": "auto"}
    state.fan = fan_memory
    state.pending = replace(state.pending, deadline=160.0)
    assert reconcile_startup(state, STARTING_AT_HIGH, PLAIN, held=held)
    assert_waits_on_72_alone(state, fan_memory)


@DISOWNED_FAN
def test_a_start_that_sees_the_setpoint_landed_and_drops_the_fan_has_nothing_in_flight(
    held: bool, fan_memory: FanEchoState,
) -> None:
    """72 went out twice and the head shows it: it is confirmed, the second copy is MXZ's until
    the start's deadline, and once the fan speed is dropped nothing is left in flight."""
    state = temperature_and_fan_restored(temperature_copies=2, fan_copies=2)
    state.fan = fan_memory
    assert reconcile_startup(state, shows("cool", 72.0, fan="high"), PLAIN, held=held)
    assert state.pending is None
    assert state.confirmed.temperature == 72.0
    assert [entry[:2] for entry in state.preempted["temperature"]] == [(72.0, time_approx(160.0))]
    assert set(state.preempted) == {"temperature"}
    assert state.fan == fan_memory


@DISOWNED_FAN
def test_a_start_that_sees_one_field_landed_and_drops_the_fan_keeps_the_rest(
    held: bool, fan_memory: FanEchoState,
) -> None:
    """A delivery sent heat and 72 (72 twice), then auto, and the head shows 72 but still cool: a
    start confirms 72 and keeps its second copy as MXZ's once, waits on heat, and drops the fan
    speed."""
    state = cooling_with(70.0, fan="high")
    issue(state, {"hvac_mode": "heat", "temperature": 72.0}, STARTING_AT_HIGH, at=0.0, delivery=1)
    issue(state, {"temperature": 72.0}, STARTING_AT_HIGH, at=0.0, delivery=1)
    issue(state, {"fan_mode": "auto"}, STARTING_AT_HIGH, at=0.0, delivery=1)
    restored = write_state_restored(write_state_record(state), now=100.0, deadline=160.0)
    assert restored is not None
    restored.fan = fan_memory
    assert reconcile_startup(restored, shows("cool", 72.0, fan="high"), PLAIN, held=held)
    pending = restored.pending
    assert pending is not None
    assert dict(pending.written) == {"hvac_mode": "heat", "temperature": 72.0}
    assert pending.unconfirmed == {"hvac_mode"} and set(pending.groups) == {"hvac_mode", "temperature"}
    assert "fan" not in pending.copies
    assert restored.confirmed.temperature == 72.0
    assert [entry[:2] for entry in restored.preempted["temperature"]] == [(72.0, time_approx(160.0))]
    assert set(restored.preempted) == {"temperature"}
    assert restored.fan == fan_memory


# The record main keeps today --------------------------------------------------------------


def legacy(records: dict[str, Any], **kwargs: Any) -> HeadWriteState:
    return write_state_from_legacy(records, now=0.0, now_wall=WALL, deadline=60.0, **kwargs)


def test_a_legacy_write_of_the_shown_value_is_still_in_flight() -> None:
    state = legacy({"temperature": [[70.0, 1]], "hvac_mode": [["cool", 1]]})
    assert state.confirmed == HeadSnapshot(hvac_mode="cool", temperature=70.0)
    pending = state.pending
    assert pending is not None
    assert dict(pending.written) == {"hvac_mode": "cool", "temperature": 70.0}
    assert pending.deadline == time_approx(60.0) and pending.from_restart
    assert pending.baseline == state.confirmed
    assert state.mode_owed()


def test_a_legacy_record_of_a_write_to_a_blank_head_has_nothing_shown() -> None:
    state = legacy({"temperature": [[None, 0], [70.0, 1]]}, unsent_fields=ESPHOME_TEMP)
    assert state.confirmed == HeadSnapshot()
    assert state.pending is not None and dict(state.pending.written) == {"temperature": 70.0}
    assert state.pending.unsent_fields == ESPHOME_TEMP


def test_legacy_writes_behind_the_last_are_displaced_writes() -> None:
    state = legacy({"temperature": [[68.0, 0], [70.0, 1], [72.0, 2]]})
    assert state.confirmed.temperature == 68.0
    assert state.pending is not None and dict(state.pending.written) == {"temperature": 72.0}
    assert displaced(state) == {"temperature": [(70.0, time_approx(60.0)), (72.0, time_approx(60.0))]}


def test_a_legacy_value_with_no_copy_left_is_a_refused_one() -> None:
    state = legacy({"hvac_mode": [["off", 0], ["heat", 0], ["off", 0]], "temperature": [[70.0, 0]]})
    assert state.confirmed == HeadSnapshot(hvac_mode="off", temperature=70.0)
    assert state.pending is None
    assert state.refused == {"hvac_mode": [("heat", time_approx(60.0))]}


def test_a_legacy_record_that_is_not_one_is_skipped() -> None:
    state = legacy({"temperature": [[70.0, -1]], "hvac_mode": "cool", "fan": [["low", 1]], "target_temp_low": []})
    assert state == HeadWriteState()


def test_a_legacy_fan_behind_the_head_is_a_fan_write_in_flight() -> None:
    fan = FanEchoState(last="auto", prior="high", own_speeds=("low", "high"))
    state = legacy({}, fan=fan, fan_behind=True)
    assert state.fan == fan
    assert state.pending is not None and dict(state.pending.written) == {"fan": "auto"}
    # A start then reads it against the fan record and the head, as for any restored write.
    assert reconcile_startup(state, shows("cool", 70.0, fan="auto"), PLAIN, held=False)
    assert state.pending is None and state.fan == fan
    assert legacy({}, fan=FanEchoState(), fan_behind=True).pending is None
    assert legacy({}, fan=fan).pending is None


def test_a_restored_copy_just_short_of_the_deadline_keeps_its_own_expiry() -> None:
    """Only the write's single unnumbered copy through its full lifetime is implicit."""
    earlier = 60.0 + 0.3
    later = 60.1 + 0.2
    assert earlier < later
    pending = PendingWrite(
        {"temperature": 70.0}, shows("heat", 65.0), frozenset({"temperature"}),
        0.0, WALL, later, "delivery", copies={"temperature": (Copy(earlier, 0),)},
    )
    assert pending.field_copies("temperature")[0].until < pending.deadline
    with pytest.raises(ValueError):
        replace(pending, deadline=earlier, copies={"temperature": (Copy(later, 0),)})
    numbered = replace(pending, copies={"temperature": (Copy(later, 2),)})
    assert numbered.field_copies("temperature")[0].call == 2
