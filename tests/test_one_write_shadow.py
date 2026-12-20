"""Compare reports with the old ledgers before advancing them.

The write record drives the coordinator. A broken legacy step must leave wire calls,
manual changes and adoption intact. Synthetic faults exercise the comparison separately.
"""

from __future__ import annotations

import asyncio
import copy
import logging
import subprocess
import sys
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from homeassistant.components.climate import HVACMode
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import restore_state as rs
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_system import METRIC_SYSTEM, US_CUSTOMARY_SYSTEM

from custom_components.mxz_coordinator import coordinator
from custom_components.mxz_coordinator.const import (
    ADOPT_DELAY,
    HEAD_TYPE_CLOUD,
    ZONE_ALLOW_DRY,
    ZONE_HEAD_TYPE,
)
from custom_components.mxz_coordinator.grid import Grid
from custom_components.mxz_coordinator.head_writes import (
    CLOUD_STALE,
    EXTERNAL,
    MXZ_ECHO,
    SHADOW_CLOUD_EXPIRY,
    SHADOW_DIRECT_MUTATION,
    SHADOW_ERROR,
    SHADOW_LOCAL_EXPIRY,
    SHADOW_LOGGER,
    SHADOW_MULTI_WRITE,
    SHADOW_UNEXPECTED,
    STALE_BASELINE,
    CloudWindowState,
    FanEchoState,
    HeadWriteState,
    LegacyVerdict,
    ShadowMismatch,
    classify_report,
    compare_shadow,
    issue_or_extend_pending,
    mark_pressed,
    refuse_write,
    shadow_mismatch,
    shadow_step,
    shadow_tally_of,
    write_is_held,
    write_state_record,
    write_states_of,
)
from custom_components.mxz_coordinator.logic import HeadWriteMemory
from custom_components.mxz_coordinator.parked_setpoint import ECHO_TIMEOUT
from custom_components.mxz_coordinator.switch import FanHoldRestoreData
from tests.clocks import pass_time, time_approx
from tests.cloud_heads import (
    COMFORT,
    MELCLOUD,
    SENSORS,
    ComfortHead,
    MelcloudHead,
    past_startup,
    past_window,
    recompute,
    register,
    set_room,
    setup_rooms,
)
from tests.peek import armed, cloud_record, debug_view
from tests.property_rig import SENSORS as RIG_SENSORS
from tests.property_rig import TARGET, Rig, open_rig
from tests.restart import restart, stopped
from tests.restore_store import replace_stored_state
from tests.test_drive import _eid, _set_target, _set_temp
from tests.test_fan_lag_memory import _lagging_walk
from tests.test_parked_setpoint import (
    COLD,
    FailsTheNextHeatHead,
    RefusesRunsWhileUnknownHead,
    _house,
    _memory,
    _wall,
)
from tests.test_vane_kick import _bounded, _retire, _setup_kickable, _start_blocked_kick

F = "°F"
PLAIN = Grid(system_unit=F, target_step=1.0, clamp_min=59.0, clamp_max=88.0)
WALL = 1_800_000_000.0
PERSON = LegacyVerdict(person=True)
MXZ = LegacyVerdict(person=False)
# MXZ's, the legacy ledger holding a write of the value reported.
MXZ_HELD = LegacyVerdict(person=False, waiting=1, holds=True)


def shows(
    mode: str | None = None, temperature: float | None = None, *,
    low: float | None = None, high: float | None = None, fan: str | None = None,
) -> dict[str, Any]:
    return {
        "hvac_mode": mode, "temperature": temperature,
        "target_temp_low": low, "target_temp_high": high, "fan": fan,
    }


def issue(
    state: HeadWriteState, payload: dict[str, Any], shown: dict[str, Any], *, at: float = 0.0,
    kind: str = "delivery",
) -> None:
    issue_or_extend_pending(state, payload, shown=shown, grid=PLAIN, kind=kind, now=at, now_wall=WALL + at)


def compare(
    state: HeadWriteState, reading: dict[str, Any], legacy: dict[str, LegacyVerdict], *, at: float,
    previous: dict[str, Any] | None = None,
):
    """compare_shadow with a legacy confirm window that is the record's own, as in a real run."""
    return compare_shadow(
        state, reading, legacy, previous=previous, grid=PLAIN, now=at, now_wall=WALL + at,
        window=copy.deepcopy(state.cloud),
    )


# -- compare_shadow ---------------------------------------------------------------------------


def test_a_report_both_read_alike_is_no_mismatch() -> None:
    state = HeadWriteState()
    issue(state, {"temperature": 72.0}, shows("cool", 70.0))

    classification, mismatches = compare(
        state, shows("cool", 72.0), {"temperature": MXZ}, at=1.0, previous=shows("cool", 70.0),
    )

    assert classification.field_actors["temperature"] == MXZ_ECHO
    assert mismatches == ()


def test_the_classification_is_classify_reports_and_so_is_the_record_it_leaves() -> None:
    """compare_shadow classifies the report exactly once, as classify_report would."""
    state = HeadWriteState()
    issue(state, {"hvac_mode": "heat", "temperature": 68.0}, shows("cool", 72.0))
    twin = copy.deepcopy(state)
    reading, previous = shows("heat", 72.0), shows("cool", 72.0)

    classification, _ = compare(
        state, reading, {"hvac_mode": MXZ, "temperature": MXZ}, at=2.0, previous=previous,
    )
    expected = classify_report(twin, reading, previous=previous, grid=PLAIN, now=2.0, now_wall=WALL + 2.0)

    assert classification == expected
    assert state == twin


def test_a_field_the_legacy_ledgers_do_not_read_is_not_compared() -> None:
    state = HeadWriteState()
    issue(state, {"temperature": 72.0}, shows("cool", 70.0))

    _, mismatches = compare(state, shows("cool", 68.0), {}, at=1.0, previous=shows("cool", 70.0))

    assert mismatches == ()


def test_a_field_the_head_does_not_show_is_not_compared() -> None:
    state = HeadWriteState()

    _, mismatches = compare(state, shows("cool", 70.0), {"target_temp_low": MXZ}, at=1.0)

    assert mismatches == ()


def test_a_difference_with_no_structural_reason_is_unexpected() -> None:
    """One write, landed and confirmed; the head then shows a value no write of MXZ's
    explains: the record reads a person, and a legacy reading of MXZ's has no reason."""
    state = HeadWriteState()
    issue(state, {"temperature": 72.0}, shows("cool", 70.0))
    compare(state, shows("cool", 72.0), {}, at=1.0, previous=shows("cool", 70.0))

    classification, mismatches = compare(
        state, shows("cool", 66.0), {"temperature": MXZ}, at=2.0, previous=shows("cool", 72.0),
    )

    assert classification.field_actors["temperature"] == EXTERNAL
    assert mismatches == (ShadowMismatch("temperature", 66.0, False, EXTERNAL, SHADOW_UNEXPECTED),)


def test_a_person_the_record_reads_as_mxzs_with_no_reason_is_unexpected() -> None:
    state = HeadWriteState()
    issue(state, {"temperature": 72.0}, shows("cool", 70.0))

    _, mismatches = compare(
        state, shows("cool", 72.0), {"temperature": PERSON}, at=1.0, previous=shows("cool", 70.0),
    )

    assert mismatches == (ShadowMismatch("temperature", 72.0, True, MXZ_ECHO, SHADOW_UNEXPECTED),)


def test_two_writes_the_legacy_ledger_waits_on_are_a_multi_write_difference() -> None:
    state = HeadWriteState()
    issue(state, {"temperature": 72.0}, shows("cool", 70.0))
    compare(state, shows("cool", 72.0), {}, at=1.0, previous=shows("cool", 70.0))

    _, mismatches = compare(
        state, shows("cool", 66.0), {"temperature": LegacyVerdict(person=False, waiting=2)},
        at=2.0, previous=shows("cool", 72.0),
    )

    assert [m.tag for m in mismatches] == [SHADOW_MULTI_WRITE]


def test_a_write_landing_behind_the_one_in_flight_is_a_multi_write_difference() -> None:
    """72 goes out, then 74 while 72 is still on its way: 72 lands, and the head shows 70 again.
    The legacy ledger has passed 70 (a person); the record still reads it as the head not yet
    at 74 (the value it showed when 74 went out). Two writes in flight made the difference."""
    state = HeadWriteState()
    issue(state, {"temperature": 72.0}, shows("cool", 70.0), at=0.0)
    issue(state, {"temperature": 74.0}, shows("cool", 70.0), at=0.5)
    compare(state, shows("cool", 72.0), {}, at=1.0, previous=shows("cool", 70.0))

    classification, mismatches = compare(
        state, shows("cool", 70.0), {"temperature": PERSON}, at=2.0, previous=shows("cool", 72.0),
    )

    assert classification.field_actors["temperature"] == STALE_BASELINE
    assert mismatches == (ShadowMismatch("temperature", 70.0, True, STALE_BASELINE, SHADOW_MULTI_WRITE),)


def test_a_write_in_flight_past_its_wait_lands_nothing_behind_it() -> None:
    """72 goes out, then 74 while 72 is on its way, and 72 lands. 74 is never shown, and once
    its wait is over the head shows 70: the record has nothing in flight and reads a person.
    A write that can no longer land is no second write in flight, so a legacy reading of MXZ's
    has no structural reason."""
    state = HeadWriteState()
    issue(state, {"temperature": 72.0}, shows("cool", 70.0), at=0.0)
    issue(state, {"temperature": 74.0}, shows("cool", 70.0), at=0.5)
    compare(state, shows("cool", 72.0), {}, at=1.0, previous=shows("cool", 70.0))

    classification, mismatches = compare(
        state, shows("cool", 70.0), {"temperature": MXZ}, at=ECHO_TIMEOUT + 1.0, previous=shows("cool", 72.0),
    )

    assert classification.field_actors["temperature"] == EXTERNAL
    assert mismatches == (ShadowMismatch("temperature", 70.0, False, EXTERNAL, SHADOW_UNEXPECTED),)


def test_a_write_in_flight_whose_old_value_a_person_cleared_lands_nothing_behind_it() -> None:
    """72 goes out, then 74 while the head shows 70, and 72 lands. A person's 68 follows, and
    the adopt hold takes it: the record no longer reads 70 as the head not yet at 74. When the
    head then shows 70 the record reads a person while 74 is still in its wait. Nothing lands
    behind 74 that would show its old value, so a legacy reading of MXZ's has no structural
    reason."""
    state = HeadWriteState()
    issue(state, {"temperature": 72.0}, shows("cool", 70.0), at=0.0)
    issue(state, {"temperature": 74.0}, shows("cool", 70.0), at=0.5)
    compare(state, shows("cool", 72.0), {}, at=1.0, previous=shows("cool", 70.0))
    compare(state, shows("cool", 68.0), {"temperature": PERSON}, at=2.0, previous=shows("cool", 72.0))
    assert mark_pressed(state, {"temperature"}, shows("cool", 68.0), PLAIN)
    assert state.pending is not None and "temperature" in state.pending.baseline_cleared

    classification, mismatches = compare(
        state, shows("cool", 70.0), {"temperature": MXZ}, at=3.0, previous=shows("cool", 68.0),
    )

    assert "temperature" in state.pending.unconfirmed
    assert classification.field_actors["temperature"] == EXTERNAL
    assert mismatches == (ShadowMismatch("temperature", 70.0, False, EXTERNAL, SHADOW_UNEXPECTED),)


def test_a_field_the_head_already_shows_lands_nothing_behind_the_rest_of_its_call() -> None:
    """One call sends heat and 72 to a head showing cool at 70. The head shows 72 while heat is
    still on its way, so 72 is confirmed and only the mode is in flight. When the head then
    shows 66, no write of the setpoint is in flight to land behind, so a legacy reading of
    MXZ's has no structural reason."""
    state = HeadWriteState()
    issue(state, {"hvac_mode": "heat", "temperature": 72.0}, shows("cool", 70.0), at=0.0)
    compare(state, shows("cool", 72.0), {}, at=1.0, previous=shows("cool", 70.0))
    assert state.pending is not None and state.pending.unconfirmed == {"hvac_mode"}

    classification, mismatches = compare(
        state, shows("cool", 66.0), {"temperature": MXZ}, at=2.0, previous=shows("cool", 72.0),
    )

    assert classification.field_actors["temperature"] == EXTERNAL
    assert mismatches == (ShadowMismatch("temperature", 66.0, False, EXTERNAL, SHADOW_UNEXPECTED),)


def test_two_writes_past_their_wait_are_no_writes_in_flight() -> None:
    """72 goes out, then 74 while 72 is on its way; neither shows. Once both waits are over the
    record keeps neither as a write that can land, so a person's 66 the legacy ledger reads as
    MXZ's, holding no write of it, has no structural reason."""
    state = HeadWriteState()
    issue(state, {"temperature": 72.0}, shows("cool", 70.0), at=0.0)
    issue(state, {"temperature": 74.0}, shows("cool", 70.0), at=0.5)
    assert [entry[0] for entry in state.preempted["temperature"]] == [72.0]

    _, mismatches = compare(
        state, shows("cool", 66.0), {"temperature": MXZ}, at=ECHO_TIMEOUT + 1.0, previous=shows("cool", 70.0),
    )

    assert mismatches == (ShadowMismatch("temperature", 66.0, False, EXTERNAL, SHADOW_UNEXPECTED),)


def test_a_displaced_write_the_record_keeps_is_a_multi_write_difference() -> None:
    state = HeadWriteState()
    issue(state, {"temperature": 72.0}, shows("cool", 70.0), at=0.0)
    issue(state, {"temperature": 74.0}, shows("cool", 70.0), at=0.5)

    _, mismatches = compare(
        state, shows("cool", 72.0), {"temperature": PERSON}, at=1.0, previous=shows("cool", 70.0),
    )

    assert [m.tag for m in mismatches] == [SHADOW_MULTI_WRITE]


def test_a_local_write_past_its_echo_wait_is_a_local_expiry_difference() -> None:
    """A local head's mode write the head shows only after ECHO_TIMEOUT: the record has
    dropped it (a person's), the legacy ledger never times a mode and still holds it (MXZ's)."""
    state = HeadWriteState()
    issue(state, {"hvac_mode": "heat"}, shows("off"))

    classification, mismatches = compare(
        state, shows("heat"), {"hvac_mode": MXZ_HELD}, at=ECHO_TIMEOUT + 1.0, previous=shows("off"),
    )

    assert classification.expired
    assert mismatches == (ShadowMismatch("hvac_mode", "heat", False, EXTERNAL, SHADOW_LOCAL_EXPIRY),)


def test_a_local_write_past_its_echo_wait_the_legacy_ledger_no_longer_holds_is_unexpected() -> None:
    """The record let the write expire, but the legacy ledger reads MXZ's without holding a
    write of the value: it has taken the value as shown, so the expiry is no reason (as when
    the record missed the start look that confirmed the write)."""
    state = HeadWriteState()
    issue(state, {"hvac_mode": "heat"}, shows("off"))

    _, mismatches = compare(
        state, shows("heat"), {"hvac_mode": MXZ}, at=ECHO_TIMEOUT + 1.0, previous=shows("off"),
    )

    assert mismatches == (ShadowMismatch("hvac_mode", "heat", False, EXTERNAL, SHADOW_UNEXPECTED),)


def test_a_cloud_write_past_its_wait_the_legacy_ledger_no_longer_holds_is_unexpected() -> None:
    state = HeadWriteState(cloud=CloudWindowState(window_until=0.0, confirm_wait=90.0, startup=False))
    issue(state, {"hvac_mode": "heat"}, shows("off"), kind="cloud_batch")

    _, mismatches = compare(state, shows("heat"), {"hvac_mode": PERSON}, at=91.0, previous=shows("off"))

    assert [m.tag for m in mismatches] == [SHADOW_UNEXPECTED]


@pytest.mark.parametrize(
    ("record", "held"),
    [
        ([["off", 0], ["heat", 1]], True),  # a write still to show
        ([["off", 0], ["heat", 0]], True),  # a refused write, kept as MXZ's
        ([["heat", 2]], True),  # what the head showed, with writes of it still to come
        ([["heat", 0]], False),  # only what the head last showed
        ([["off", 0], ["cool", 1]], False),  # no write of this value
    ],
)
def test_a_legacy_memory_holds_a_write_of_a_value_only_as_a_write(record: list[list[Any]], held: bool) -> None:
    memory = HeadWriteMemory.restored(4, record)
    assert memory is not None

    assert write_is_held({"hvac_mode": memory}, "hvac_mode", "heat", PLAIN) is held
    assert write_is_held({}, "hvac_mode", "heat", PLAIN) is False


def _refused_into_nothing(memory: HeadWriteMemory) -> None:
    """Heat written while the head shows nothing, refused."""
    memory.wrote("heat", None)
    memory.refused("heat")


def _refused_into_nothing_then_off(memory: HeadWriteMemory) -> None:
    """Heat and then off written while the head shows nothing, each refused."""
    _refused_into_nothing(memory)
    memory.wrote("off", None)
    memory.refused("off")


def _refused_into_nothing_then_shown(memory: HeadWriteMemory) -> None:
    """Heat written while the head shows nothing and refused; the head then shows heat."""
    _refused_into_nothing(memory)
    memory.caught_up("heat")


def _written_and_shown(memory: HeadWriteMemory) -> None:
    """MXZ writes cool to a head showing heat, which shows it; then heat, which it shows."""
    memory.wrote("cool", "heat")
    memory.caught_up("cool")
    memory.wrote("heat", "cool")
    memory.caught_up("heat")


def _first_shown_dropped(memory: HeadWriteMemory) -> None:
    """The head shows off; four writes of MXZ's go out while it does, and a full memory drops
    off, so the oldest write, cool, sits first; its call is refused."""
    for value in ("cool", "fan_only", "dry", "heat"):
        memory.wrote(value, "off")
    memory.refused("cool")


def _written_while_shown(memory: HeadWriteMemory) -> None:
    """MXZ writes heat to a head showing cool."""
    memory.wrote("heat", "cool")


def _a_person_over_a_write_into_nothing(memory: HeadWriteMemory) -> None:
    """Heat written while the head shows nothing; a person's cool at the head."""
    memory.wrote("heat", None)
    memory.seen("cool")


def _shown_ahead_of_a_write_that_can_land(memory: HeadWriteMemory) -> None:
    """Cool and then heat written to a head showing off. It shows heat while cool can still
    land, so heat goes first as what it showed, ahead of cool (``caught_up`` ``landing``);
    MXZ's heat is refused and given up."""
    memory.wrote("cool", "off")
    memory.wrote("heat", "off")
    memory.caught_up("heat", landing=lambda _value: True)
    memory.refused("heat")
    memory.abandoned("heat")


@pytest.mark.parametrize(
    ("steps", "record", "value", "held"),
    [
        # First and counting no copy, but a write the head never showed.
        (_refused_into_nothing, [["heat", 0]], "heat", True),
        (_refused_into_nothing_then_off, [["heat", 0], ["off", 0]], "heat", True),
        (_first_shown_dropped, [["cool", 0], ["fan_only", 1], ["dry", 1], ["heat", 1]], "cool", True),
        # What the head last showed.
        (_refused_into_nothing_then_shown, [["heat", 0]], "heat", False),
        (_written_and_shown, [["heat", 0]], "heat", False),
        (_written_while_shown, [["cool", 0], ["heat", 1]], "cool", False),
        (_a_person_over_a_write_into_nothing, [["cool", 0], ["heat", 1]], "cool", False),
        (_shown_ahead_of_a_write_that_can_land, [["heat", 0], ["cool", 1]], "heat", False),
    ],
)
def test_a_legacy_memory_holds_a_value_as_a_write_unless_it_is_what_the_head_showed(
    steps: Any, record: list[list[Any]], value: str, held: bool,
) -> None:
    """A write into an empty memory while the head shows nothing sits first, as a write
    (``HeadWriteMemory``), and so does a write a full memory moved first. A refusal takes back
    its copy, and the record left looks like what the head last showed; the memory still holds
    it as a write the head never showed. The entry a report or a person's value put first does
    not hold a write."""
    memory = HeadWriteMemory(4)
    steps(memory)

    assert memory.record() == record
    assert write_is_held({"hvac_mode": memory}, "hvac_mode", value, PLAIN) is held


def test_a_write_still_in_its_echo_wait_is_no_local_expiry() -> None:
    state = HeadWriteState()
    issue(state, {"hvac_mode": "heat"}, shows("off"))
    issue(state, {"hvac_mode": "cool"}, shows("off"), at=1.0)

    _, mismatches = compare(
        state, shows("fan_only"), {"hvac_mode": MXZ}, at=ECHO_TIMEOUT - 1.0, previous=shows("off"),
    )

    assert [m.tag for m in mismatches] == [SHADOW_MULTI_WRITE]


def test_a_cloud_heads_write_past_its_wait_is_still_its_own() -> None:
    """The window closes before the poll arrives. The head still shows MXZ's batch."""
    state = HeadWriteState(cloud=CloudWindowState(window_until=0.0, confirm_wait=90.0, startup=False))
    issue(state, {"hvac_mode": "heat"}, shows("off"), kind="cloud_batch")

    classification, mismatches = compare(
        state, shows("heat"), {"hvac_mode": MXZ_HELD}, at=91.0, previous=shows("off"),
    )

    assert classification.expired
    assert mismatches == ()
    assert classification.field_actors["hvac_mode"] == MXZ_ECHO
    assert state.pending is None


def test_a_cloud_heads_write_in_its_wait_is_no_cloud_expiry() -> None:
    """Past ECHO_TIMEOUT but inside the batch's 90 s confirm wait, the record still holds the
    write and reads MXZ's echo: a legacy reading of a person has no structural reason."""
    state = HeadWriteState(cloud=CloudWindowState(window_until=0.0, confirm_wait=90.0, startup=False))
    issue(state, {"hvac_mode": "heat"}, shows("off"), kind="cloud_batch")

    _, mismatches = compare(
        state, shows("heat"), {"hvac_mode": PERSON}, at=ECHO_TIMEOUT + 1.0, previous=shows("off"),
    )

    assert mismatches == (ShadowMismatch("hvac_mode", "heat", True, MXZ_ECHO, SHADOW_UNEXPECTED),)


def test_a_local_heads_write_past_its_wait_is_no_cloud_expiry() -> None:
    state = HeadWriteState()
    issue(state, {"hvac_mode": "heat"}, shows("off"))

    _, mismatches = compare(
        state, shows("heat"), {"hvac_mode": MXZ_HELD}, at=ECHO_TIMEOUT + 1.0, previous=shows("off"),
    )

    assert [m.tag for m in mismatches] == [SHADOW_LOCAL_EXPIRY]


def test_one_write_the_legacy_ledger_waits_on_is_no_multi_write_difference() -> None:
    """72 lands and is confirmed. The head then shows 66, which the legacy ledger holds as its
    one write still to show and the record never sent. One write that one of the two missed is
    not two in flight: no structural reason."""
    state = HeadWriteState()
    issue(state, {"temperature": 72.0}, shows("cool", 70.0))
    compare(state, shows("cool", 72.0), {}, at=1.0, previous=shows("cool", 70.0))

    _, mismatches = compare(
        state, shows("cool", 66.0), {"temperature": MXZ_HELD}, at=2.0, previous=shows("cool", 72.0),
    )

    assert mismatches == (ShadowMismatch("temperature", 66.0, False, EXTERNAL, SHADOW_UNEXPECTED),)


def test_a_write_the_record_still_keeps_is_no_local_expiry_where_the_legacy_ledger_holds_it() -> None:
    """compare_shadow compares every field the legacy ledgers read, moved or not. A report that
    did not move the mode shows no write landing, so the record reads heat as no echo of its
    write of heat, which is still inside its wait; the legacy ledger holds that write. The
    record let no write of heat expire, so the expiry tag does not apply."""
    state = HeadWriteState()
    issue(state, {"hvac_mode": "heat"}, shows("off"))

    _, mismatches = compare(state, shows("heat"), {"hvac_mode": MXZ_HELD}, at=1.0, previous=shows("heat"))

    assert mismatches == (ShadowMismatch("hvac_mode", "heat", False, EXTERNAL, SHADOW_UNEXPECTED),)


def test_an_expired_write_of_another_value_is_no_local_expiry() -> None:
    """The record let MXZ's heat expire. The head shows cool, which the legacy ledger holds as
    a write and the record never sent: the write that expired does not explain it."""
    state = HeadWriteState()
    issue(state, {"hvac_mode": "heat"}, shows("off"))

    _, mismatches = compare(
        state, shows("cool"), {"hvac_mode": MXZ_HELD}, at=ECHO_TIMEOUT + 1.0, previous=shows("off"),
    )

    assert mismatches == (ShadowMismatch("hvac_mode", "cool", False, EXTERNAL, SHADOW_UNEXPECTED),)


def test_a_preserved_fan_prior_past_expiry_is_local_expiry_and_an_unexpired_prior_is_unexpected() -> None:
    """After an expired local fan write, a fresh send while the head still shows prior keeps
    prior; once that send lands, both bouncing to prior and picking the expired speed are
    expected_local_expiry_shadow, whereas a legacy disagreement on an unpreserved prior is not."""
    state = HeadWriteState(fan=FanEchoState("high", "high"))
    issue(state, {"fan_mode": "medium"}, shows("cool", fan="high"), at=0.0)
    issue(state, {"fan_mode": "low"}, shows("cool", fan="high"), at=ECHO_TIMEOUT + 1.0)
    compare(state, shows("cool", fan="low"), {}, at=ECHO_TIMEOUT + 2.0, previous=shows("cool", fan="high"))
    assert state.fan == FanEchoState("low", "high")

    _, bounce = compare(
        state, shows("cool", fan="high"), {"fan": PERSON}, at=ECHO_TIMEOUT + 3.0, previous=shows("cool", fan="low"),
    )
    assert bounce == (ShadowMismatch("fan", "high", True, STALE_BASELINE, SHADOW_LOCAL_EXPIRY),)

    _, expired_pick = compare(
        state, shows("cool", fan="medium"), {"fan": MXZ_HELD}, at=ECHO_TIMEOUT + 4.0, previous=shows("cool", fan="high"),
    )
    assert expired_pick == (ShadowMismatch("fan", "medium", False, EXTERNAL, SHADOW_LOCAL_EXPIRY),)

    # Without an expired local fan write, a legacy disagreement on prior is still unexpected.
    clean = HeadWriteState(fan=FanEchoState("high", "high"))
    issue(clean, {"fan_mode": "low"}, shows("cool", fan="high"), at=0.0)
    compare(clean, shows("cool", fan="low"), {}, at=1.0, previous=shows("cool", fan="high"))
    _, unexpected = compare(
        clean, shows("cool", fan="high"), {"fan": PERSON}, at=2.0, previous=shows("cool", fan="low"),
    )
    assert unexpected == (ShadowMismatch("fan", "high", True, STALE_BASELINE, SHADOW_UNEXPECTED),)


def test_refused_calls_are_no_writes_in_flight() -> None:
    """Heat and then heat again, each refused: the record keeps heat as a refused call until its
    latest deadline. A refused call counts no copy, on either side, so a person's heat the record
    reads as that call landing is no multi-write difference."""
    state = HeadWriteState()
    for at in (0.0, 1.0):
        issued = issue_or_extend_pending(
            state, {"hvac_mode": "heat"}, shown=shows("off"), grid=PLAIN, kind="delivery", now=at,
            now_wall=WALL + at,
        )
        refuse_write(state, issued, PLAIN, now=at)
    issued = issue_or_extend_pending(
        state, {"hvac_mode": "cool"}, shown=shows("off"), grid=PLAIN, kind="delivery", now=2.0, now_wall=WALL + 2.0,
    )
    refuse_write(state, issued, PLAIN, now=2.0)
    assert state.pending is None
    assert sorted(value for value, _until in state.refused["hvac_mode"]) == ["cool", "heat"]

    _, mismatches = compare(state, shows("heat"), {"hvac_mode": PERSON}, at=3.0, previous=shows("off"))

    assert mismatches == (ShadowMismatch("hvac_mode", "heat", True, MXZ_ECHO, SHADOW_UNEXPECTED),)


def test_refused_calls_past_their_wait_are_no_writes_in_flight() -> None:
    """Heat and then cool, each refused, both past their wait: the record keeps neither as a
    write that can land. With no legacy write held either, the two read heat apart for no
    structural reason."""
    state = HeadWriteState()
    for at, mode in ((0.0, "heat"), (1.0, "cool")):
        issued = issue_or_extend_pending(
            state, {"hvac_mode": mode}, shown=shows("off"), grid=PLAIN, kind="delivery", now=at, now_wall=WALL + at,
        )
        refuse_write(state, issued, PLAIN, now=at)
    assert len(state.refused["hvac_mode"]) == 2

    _, mismatches = compare(state, shows("heat"), {"hvac_mode": MXZ}, at=ECHO_TIMEOUT + 2.0, previous=shows("off"))

    assert mismatches == (ShadowMismatch("hvac_mode", "heat", False, EXTERNAL, SHADOW_UNEXPECTED),)


def test_a_legacy_memory_the_record_never_heard_of_is_a_direct_mutation_difference() -> None:
    state = HeadWriteState()

    _, mismatches = compare(state, shows("cool", 72.0), {"temperature": MXZ}, at=1.0, previous=shows("cool", 70.0))

    assert mismatches == (ShadowMismatch("temperature", 72.0, False, EXTERNAL, SHADOW_DIRECT_MUTATION),)


def test_a_record_write_the_legacy_memory_lost_is_a_direct_mutation_difference() -> None:
    """A test cleared the legacy memory: the record still reads its own write landing."""
    state = HeadWriteState()
    issue(state, {"hvac_mode": "off"}, shows("cool", 72.0))

    _, mismatches = compare(
        state, shows("off"), {"hvac_mode": LegacyVerdict(person=True, known=False)},
        at=1.0, previous=shows("cool", 72.0),
    )

    assert mismatches == (ShadowMismatch("hvac_mode", "off", True, MXZ_ECHO, SHADOW_DIRECT_MUTATION),)


def test_no_legacy_memory_either_is_no_direct_mutation() -> None:
    state = HeadWriteState()

    _, mismatches = compare(
        state, shows("cool", 72.0), {"temperature": LegacyVerdict(person=False, known=False)},
        at=1.0, previous=shows("cool", 70.0),
    )

    assert [m.tag for m in mismatches] == [SHADOW_UNEXPECTED]


def test_a_fan_speed_the_record_remembers_is_no_direct_mutation() -> None:
    state = HeadWriteState(fan=FanEchoState("low", "medium"))

    _, mismatches = compare(
        state, shows("cool", 72.0, fan="high"), {"fan": MXZ}, at=1.0, previous=shows("cool", 72.0, fan="low"),
    )

    assert mismatches == (ShadowMismatch("fan", "high", False, EXTERNAL, SHADOW_UNEXPECTED),)


def test_a_legacy_confirm_window_the_record_never_saw_is_a_direct_mutation_difference() -> None:
    """A test sent the legacy cloud record a batch directly: its window holds a fan speed as
    stale that the record's window, which saw no batch, does not."""
    window = CloudWindowState(window_until=100.0, confirm_wait=90.0, startup=False)
    legacy_window = CloudWindowState(
        window_until=100.0, confirm_wait=90.0, startup=False, intent=("heat", 72.0, "high"),
        older_modes={"heat"}, older_fans={"low"}, last_fan="high",
    )
    state = HeadWriteState(fan=FanEchoState("high", "medium"), cloud=window)

    _, mismatches = compare_shadow(
        state, shows("heat", fan="low"), {"fan": MXZ}, previous=shows("heat", fan="high"),
        grid=PLAIN, now=10.0, now_wall=WALL + 10.0, window=legacy_window,
    )

    assert mismatches == (ShadowMismatch("fan", "low", False, EXTERNAL, SHADOW_DIRECT_MUTATION),)


def test_the_same_confirm_window_is_no_direct_mutation() -> None:
    window = CloudWindowState(window_until=100.0, confirm_wait=90.0, startup=False)
    state = HeadWriteState(fan=FanEchoState("high", "medium"), cloud=window)

    _, mismatches = compare_shadow(
        state, shows("heat", fan="low"), {"fan": MXZ}, previous=shows("heat", fan="high"),
        grid=PLAIN, now=10.0, now_wall=WALL + 10.0,
        window=CloudWindowState(window_until=100.0, confirm_wait=90.0, startup=False),
    )

    assert [m.tag for m in mismatches] == [SHADOW_UNEXPECTED]


def test_a_stale_cloud_poll_both_read_as_no_person_is_no_mismatch() -> None:
    state = HeadWriteState(cloud=CloudWindowState(window_until=100.0, confirm_wait=90.0, startup=True))

    classification, mismatches = compare(
        state, shows("heat", 68.0), {"hvac_mode": MXZ, "temperature": MXZ}, at=10.0,
        previous=shows("cool", 72.0),
    )

    assert classification.field_actors == {"hvac_mode": CLOUD_STALE, "temperature": CLOUD_STALE}
    assert mismatches == ()


EXPECTED_TAGS = (SHADOW_MULTI_WRITE, SHADOW_LOCAL_EXPIRY, SHADOW_CLOUD_EXPIRY, SHADOW_DIRECT_MUTATION)


@pytest.mark.parametrize("tag", EXPECTED_TAGS)
def test_each_expected_tag_is_named_apart_from_unexpected(tag: str) -> None:
    assert tag != SHADOW_UNEXPECTED
    assert tag.startswith("expected_")


def test_the_expected_tags_are_four_names() -> None:
    assert len(set(EXPECTED_TAGS)) == len(EXPECTED_TAGS)


# The record's shadow bookkeeping: what a mismatch and a raising step leave behind.


class _Host:
    """Anything a record and its tally hang off, as the coordinator is."""


def test_a_mismatch_is_counted_by_head_and_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    # Feed invented events to their own sink, separate from live report comparisons.
    logged = []
    monkeypatch.setattr(SHADOW_LOGGER, "debug", lambda *args, extra: logged.append(extra["mxz_shadow"]))
    host = _Host()
    mismatch = ShadowMismatch("hvac_mode", "cool", False, EXTERNAL, SHADOW_MULTI_WRITE)

    shadow_mismatch(host, "climate.invented_a", mismatch)
    shadow_mismatch(host, "climate.invented_a", mismatch)
    shadow_mismatch(host, "climate.invented_b", ShadowMismatch("fan", "low", True, MXZ_ECHO, SHADOW_LOCAL_EXPIRY))

    assert logged[:2] == [mismatch, mismatch]
    assert len(logged) == 3
    assert shadow_tally_of(host) == {
        "climate.invented_a": {SHADOW_MULTI_WRITE: 2},
        "climate.invented_b": {SHADOW_LOCAL_EXPIRY: 1},
    }


@pytest.mark.shadow_fault
def test_a_step_that_raises_is_counted_and_goes_no_further() -> None:
    host = _Host()
    reached: list[str] = []

    with shadow_step(host, "climate.invented_a", "issue"):
        reached.append("before")
        raise RuntimeError("invented fault")
    reached.append("after")

    assert reached == ["before", "after"]
    assert shadow_tally_of(host) == {"climate.invented_a": {SHADOW_ERROR: 1}}


def test_a_step_that_returns_counts_nothing() -> None:
    host = _Host()

    with shadow_step(host, "climate.invented_a", "issue"):
        pass

    assert shadow_tally_of(host) == {}


def test_a_step_lets_a_cancellation_through() -> None:
    """Only an error of the step is kept from its caller; a task's cancellation is not one."""
    with pytest.raises(asyncio.CancelledError), shadow_step(_Host(), "climate.invented_a", "issue"):
        raise asyncio.CancelledError


# On a real Home Assistant: every call, refusal, report, press, start and batch reaches the
# record, and the legacy ledgers still decide. The rig's first room is hot, so its head cools.
HOT = TARGET + 5
HELD = ADOPT_DELAY + 1


async def _hot(hass: HomeAssistant, freezer: Any) -> Rig:
    rig = await open_rig(hass, freezer, temps=(HOT, TARGET))
    assert rig.heads[0].mode == "cool"
    return rig


def _record(rig: Rig) -> HeadWriteState:
    return write_states_of(rig.coord)[rig.heads[0].entity_id]


def _target(rig: Rig) -> float:
    return float(rig.hass.states.get(rig.eid("_primary_target")).state)


@pytest.fixture
def shadow_log() -> Iterator[list[ShadowMismatch]]:
    """Each mismatch the record logs during the test."""
    found: list[ShadowMismatch] = []

    class _Found(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            if (mismatch := getattr(record, "mxz_shadow", None)) is not None:
                found.append(mismatch)

    handler = _Found(logging.DEBUG)
    SHADOW_LOGGER.addHandler(handler)
    yield found
    SHADOW_LOGGER.removeHandler(handler)


async def test_a_call_waits_in_the_record_until_the_head_shows_it(hass: HomeAssistant, freezer: Any) -> None:
    rig = await open_rig(hass, freezer)
    head = rig.heads[0]
    head.lags_commands = True
    try:
        await rig.temp(0, HOT)

        pending = _record(rig).pending
        assert pending is not None
        assert {name: pending.written[name] for name in pending.unconfirmed} == {
            "hvac_mode": "cool", "target_temp_low": TARGET - 2, "target_temp_high": TARGET,
        }
        assert head.mode == "fan_only"

        while await rig.report_next_command():
            pass

        record = _record(rig)
        assert record.pending is None
        assert (record.confirmed.hvac_mode, record.confirmed.target_temp_low, record.confirmed.target_temp_high) == (
            "cool", TARGET - 2, TARGET,
        )
    finally:
        await rig.close()


async def test_a_refused_call_is_kept_as_refused_in_the_record(hass: HomeAssistant, freezer: Any) -> None:
    rig = await open_rig(hass, freezer)
    head = rig.heads[0]

    async def refuse(**kwargs: Any) -> None:
        raise HomeAssistantError("invented refusal")

    head.async_set_temperature = refuse  # type: ignore[method-assign]
    try:
        await rig.temp(0, HOT)

        record = _record(rig)
        assert head.mode == "fan_only"
        assert record.pending is None
        assert {name: [kept[0] for kept in entries] for name, entries in record.refused.items()} == {
            "hvac_mode": ["cool"], "target_temp_low": [TARGET - 2], "target_temp_high": [TARGET],
        }
    finally:
        await rig.close()


async def test_a_change_the_adopt_hold_takes_is_pressed_into_the_record(
    hass: HomeAssistant, freezer: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The record takes a person's change once the hold adopts it, not when it is first seen. The
    room cools, so the hold adopts the head's high setpoint alone."""
    rig = await _hot(hass, freezer)
    pressed: list[tuple[tuple[str, ...], tuple[Any, Any], tuple[Any, Any]]] = []
    real = coordinator.mark_pressed

    def mark_pressed(state: HeadWriteState, names: Any, reading: Any, grid: Any) -> bool:
        before = (state.confirmed.target_temp_low, state.confirmed.target_temp_high)
        changed = real(state, names, reading, grid)
        pressed.append((tuple(sorted(names)), before, (state.confirmed.target_temp_low, state.confirmed.target_temp_high)))
        return changed

    monkeypatch.setattr(coordinator, "mark_pressed", mark_pressed)
    try:
        rig.heads[0].person_setpoint(low=60.0, high=78.0)
        await hass.async_block_till_done()
        await rig.settle()
        assert pressed == []
        assert (_record(rig).confirmed.target_temp_low, _record(rig).confirmed.target_temp_high) == (TARGET - 2, TARGET)

        await rig.later(HELD)

        assert _target(rig) == 78.0
        assert pressed == [(("target_temp_high",), (TARGET - 2, TARGET), (TARGET - 2, 78.0))]
    finally:
        await rig.close()


async def test_a_restart_takes_the_call_in_flight_back_into_the_record(hass: HomeAssistant, freezer: Any) -> None:
    rig = await open_rig(hass, freezer)
    head = rig.heads[0]
    head.lags_commands = True
    try:
        await rig.temp(0, HOT)
        assert _record(rig).pending is not None
        freezer.tick(timedelta(seconds=20))

        await rig.restart()

        pending = _record(rig).pending
        assert pending is not None
        assert pending.from_restart is True
        assert {name: pending.written[name] for name in pending.unconfirmed} == {
            "hvac_mode": "cool", "target_temp_low": TARGET - 2, "target_temp_high": TARGET,
        }
    finally:
        await rig.close()


async def test_a_restart_with_nothing_in_flight_starts_a_record_with_nothing_in_flight(
    hass: HomeAssistant, freezer: Any,
) -> None:
    rig = await _hot(hass, freezer)
    try:
        await rig.restart()

        record = _record(rig)
        assert record.pending is None
        assert (record.confirmed.hvac_mode, record.confirmed.target_temp_low, record.confirmed.target_temp_high) == (
            "cool", TARGET - 2, TARGET,
        )
    finally:
        await rig.close()


async def test_a_cloud_batch_moves_the_records_confirm_window_with_the_legacy_one(hass: HomeAssistant) -> None:
    hass.config.units = US_CUSTOMARY_SYSTEM
    head = ComfortHead("a")
    await register(hass, {COMFORT: [head]})
    entry = await setup_rooms(hass, [(head, {ZONE_HEAD_TYPE: HEAD_TYPE_CLOUD})], temps=(70.0,))
    coord = entry.runtime_data
    window = write_states_of(coord)[head.entity_id].cloud
    assert window is not None
    assert window.startup is True
    started = window.window_until

    await past_startup(hass, entry)
    await set_room(hass, SENSORS[0], 75.0)
    await recompute(hass, entry)

    sent = [call for call in head.received if call[0] == "set_hvac_mode"]
    assert sent
    window = write_states_of(coord)[head.entity_id].cloud
    legacy = cloud_record(coord, head.entity_id)
    assert window is not None
    assert window.startup is False
    assert window.window_until > started
    assert window.window_until == time_approx(legacy.window_until)
    assert window.intent is not None
    assert window.intent[0] == sent[-1][1]["hvac_mode"]
    assert shadow_tally_of(coord) == {}
    assert await hass.config_entries.async_remove(entry.entry_id)


async def test_a_cloud_batch_shown_after_its_confirm_wait_is_still_mxzs(
    hass: HomeAssistant, shadow_log: list[ShadowMismatch],
) -> None:
    """Both records recognize the delayed batch after the wait."""
    hass.config.units = METRIC_SYSTEM
    head = MelcloudHead("a", mode="fan_only")
    await register(hass, {MELCLOUD: [head]})
    entry = await setup_rooms(hass, [(head, {ZONE_HEAD_TYPE: HEAD_TYPE_CLOUD})], temps=(18.0,))
    coord = entry.runtime_data
    await past_startup(hass, entry)
    assert head.device["mode"] == "heat"
    assert hass.states.get(head.entity_id).state == "fan_only"
    assert shadow_log == []

    pass_time(coord, cloud_record(coord, head.entity_id).confirm_wait + 1.0)
    head.poll()
    await hass.async_block_till_done()

    assert shadow_log == []
    assert write_states_of(coord)[head.entity_id].confirmed.hvac_mode == "heat"
    assert not armed(coord, "heal", (head.entity_id, "adopt"))
    assert shadow_tally_of(coord) == {}
    assert await hass.config_entries.async_remove(entry.entry_id)


def _legacy_window(coord: Any, climate_id: str) -> CloudWindowState:
    """A cloud head's legacy confirm window (``cloud.CloudHead``), read as the record keeps one."""
    cloud = cloud_record(coord, climate_id)
    return CloudWindowState(
        cloud.window_until, cloud.confirm_wait, cloud.startup, cloud.intent,
        set(cloud.older_modes), set(cloud.older_fans), set(cloud.older_setpoints),
        cloud.last_fan, cloud.last_setpoint, cloud.confirmed, cloud.confirmed_at,
    )


async def _comfort(hass: HomeAssistant) -> tuple[ComfortHead, Any]:
    """A cloud head in a room at 70 °F, past its start's confirm wait and its first batch's, so
    the next batch can go out at once; nothing it was sent so far is kept in ``received``."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    head = ComfortHead("a")
    await register(hass, {COMFORT: [head]})
    entry = await setup_rooms(hass, [(head, {ZONE_HEAD_TYPE: HEAD_TYPE_CLOUD})], temps=(70.0,))
    await past_startup(hass, entry)
    past_window(entry, head.entity_id)
    await recompute(hass, entry)
    head.received.clear()
    return head, entry


async def test_a_cloud_heads_confirmation_confirms_the_records_window_too(hass: HomeAssistant) -> None:
    """The batch lands at once and the confirm wait passes: the legacy window is confirmed at
    the next compute, and the record's window with it, at the same moment."""
    head, entry = await _comfort(hass)
    coord = entry.runtime_data
    await set_room(hass, SENSORS[0], 75.0)
    await recompute(hass, entry)
    assert cloud_record(coord, head.entity_id).confirmed is False

    past_window(entry, head.entity_id)
    await recompute(hass, entry)

    legacy = cloud_record(coord, head.entity_id)
    assert legacy.confirmed is True
    assert legacy.confirmed_at is not None
    assert write_states_of(coord)[head.entity_id].cloud == _legacy_window(coord, head.entity_id)
    assert shadow_tally_of(coord) == {}
    assert await hass.config_entries.async_remove(entry.entry_id)


async def test_a_cloud_heads_refused_batch_leaves_the_records_window_waiting_on_nothing(
    hass: HomeAssistant,
) -> None:
    """The head refuses the batch: the legacy window waits on no batch (its intent is gone, the
    window stays open), and the record's window with it."""
    head, entry = await _comfort(hass)
    coord = entry.runtime_data

    async def refuse(hvac_mode: Any) -> None:
        head.received.append(("set_hvac_mode", {"hvac_mode": hvac_mode}))
        raise HomeAssistantError("invented cloud refusal")

    head.async_set_hvac_mode = refuse  # type: ignore[method-assign]
    await set_room(hass, SENSORS[0], 75.0)
    await recompute(hass, entry)

    assert [call[0] for call in head.received] == ["set_hvac_mode"]
    legacy = cloud_record(coord, head.entity_id)
    assert legacy.intent is None
    assert legacy.startup is False
    window = write_states_of(coord)[head.entity_id].cloud
    assert window is not None
    assert window.intent is None
    assert window == _legacy_window(coord, head.entity_id)
    assert await hass.config_entries.async_remove(entry.entry_id)


async def test_a_write_that_landed_while_mxz_was_down_is_confirmed_by_the_start_look(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """A lagging head is sent cool and its setpoints once, and shows them only while the entry
    is unloaded. The start finds the head showing the write: the record's start look confirms
    its mode, so the mode is no longer in flight and what MXZ last saw is cool. (The setpoints
    come back from the legacy memory as already shown, so the start look leaves them alone.)"""
    rig = await open_rig(hass, freezer)
    head = rig.heads[0]
    head.lags_commands = True
    try:
        await _set_temp(hass, RIG_SENSORS[0], HOT)
        await hass.async_block_till_done()
        assert len(head.unreported_commands) == 1
        pending = _record(rig).pending
        assert pending is not None
        written = {name: pending.written[name] for name in pending.unconfirmed}
        assert written == {"hvac_mode": "cool", "target_temp_low": TARGET - 2, "target_temp_high": TARGET}

        assert await hass.config_entries.async_unload(rig.entry.entry_id)
        await hass.async_block_till_done()
        while head.report_next_command():
            await hass.async_block_till_done()
        assert await hass.config_entries.async_setup(rig.entry.entry_id)
        await hass.async_block_till_done()

        record = _record(rig)
        assert record.confirmed.hvac_mode == "cool"
        assert record.pending is None or "hvac_mode" not in record.pending.unconfirmed
        assert shadow_tally_of(rig.coord) == {}
    finally:
        await rig.close()


async def test_a_start_with_the_write_not_yet_shown_keeps_it_in_flight(hass: HomeAssistant, freezer: Any) -> None:
    """The start look's negative: the head shows nothing of the write across the reload, so the
    write is still in flight after the start."""
    rig = await open_rig(hass, freezer)
    head = rig.heads[0]
    head.lags_commands = True
    try:
        await _set_temp(hass, RIG_SENSORS[0], HOT)
        await hass.async_block_till_done()
        assert len(head.unreported_commands) == 1
        assert await hass.config_entries.async_unload(rig.entry.entry_id)
        await hass.async_block_till_done()
        assert await hass.config_entries.async_setup(rig.entry.entry_id)
        await hass.async_block_till_done()

        record = _record(rig)
        assert record.confirmed.hvac_mode == "fan_only"
        assert record.pending is not None
        assert record.pending.from_restart is True
        assert record.pending.written["hvac_mode"] == "cool"
        assert "hvac_mode" in record.pending.unconfirmed
    finally:
        await rig.close()


@pytest.mark.parametrize("look", [True, False], ids=["with_the_start_look", "without_it"])
async def test_a_missed_start_look_is_no_expiry_once_the_legacy_ledger_has_the_write_as_shown(
    hass: HomeAssistant, freezer: Any, monkeypatch: pytest.MonkeyPatch, look: bool,
) -> None:
    """MXZ's heat at 70 °F goes to a head showing no setpoint and is lost; the head shows it
    (21.0 °C, 69.8 °F) only while MXZ reloads, and the start parks the head off, blank. A minute
    later the legacy memory has 70 only as what the head showed (``[[70.0, 0]]``), so it holds
    no write of it, and a person's 21.0 °C at the wall is no person's change to it.

    With the start look, the record took 70 as shown too and reads the same. Without it, the
    record still has 70 in flight past its echo wait and reads a person's change: a missed
    step, which the expiry tag must not explain, since the legacy ledger does not hold the write
    (``LegacyVerdict.holds``, filled from the legacy memory). This test collects what the record
    logs itself, so the suite's watch does not fail it for the unexpected row it provokes."""
    found: list[ShadowMismatch] = []
    monkeypatch.setattr(coordinator, "shadow_mismatch", lambda _host, _head, mismatch: found.append(mismatch))
    if not look:
        monkeypatch.setattr(coordinator, "reconcile_startup", lambda *_args, **_kwargs: False)
    head = FailsTheNextHeatHead("a")
    house = await _house(hass, freezer, head=head)
    head.fail_next = "lose"
    await set_room(hass, SENSORS[0], 68.5)
    await house.recompute()
    assert _memory(house)[-1] == [70.0, 1]
    assert await hass.config_entries.async_unload(house.entry.entry_id)
    await hass.async_block_till_done()
    head._attr_hvac_mode = HVACMode.HEAT
    head._attr_native_target_temperature = 21.0
    head.async_write_ha_state()
    await set_room(hass, SENSORS[0], 70.5)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_setup(house.entry.entry_id)
    await hass.async_block_till_done()
    assert house.shows() == ("off", None)
    await house.later(ECHO_TIMEOUT + 5)
    assert _memory(house) == [[70.0, 0]]

    await _wall(house, 21.0)

    setpoint = [(m.value, m.legacy_person, m.actor, m.tag) for m in found if m.field == "temperature"]
    assert setpoint == ([] if look else [(69.8, False, EXTERNAL, SHADOW_UNEXPECTED)])


@pytest.mark.parametrize(
    ("off_too", "legacy_mode"),
    [(False, [["heat", 0]]), (True, [["heat", 0], ["off", 0]])],
    ids=["heat_refused", "heat_then_off_refused"],
)
async def test_a_call_refused_while_the_head_shows_nothing_and_shown_past_its_wait_is_a_local_expiry(
    hass: HomeAssistant, freezer: Any, shadow_log: list[ShadowMismatch], off_too: bool, legacy_mode: list[list[Any]],
) -> None:
    """A head that shows ``unknown`` refuses MXZ's heat (and, once its room's target drops, the
    off after it and that off's retry) and shows heat a minute later. MXZ never saw the head show a mode, so its
    heat sits first in the legacy memory as a write; the refusal took back its copy, and the
    legacy ledger still holds that write. The record let it expire with its echo wait: a local
    expiry, also with off refused behind it, where nothing is in flight on either side."""
    head = RefusesRunsWhileUnknownHead("a")
    house = await _house(hass, freezer, head=head)
    await house.later(ECHO_TIMEOUT + 5)
    # The jump may or may not have run out Home Assistant's request cooldown. Out of it, the
    # report of ``unknown`` would compute at once, while the room is satisfied, and send off
    # (refused) before heat, so heat would not go into an empty memory. A request now starts
    # the cooldown either way, and the plan computed next is the cold room's.
    await house.coord.async_request_refresh()
    await hass.async_block_till_done()
    assert house.coord._debounced_refresh._timer_task is not None
    head._attr_hvac_mode = None
    head.async_write_ha_state()
    await hass.async_block_till_done()
    sent = len(head.received)
    await set_room(hass, SENSORS[0], COLD)
    await house.recompute()
    if off_too:
        await _set_target(hass, house.eid("_primary_target"), 64.0)
        await house.recompute()
    calls = [data.get("hvac_mode") for _name, data in head.received[sent:]]
    assert list(dict.fromkeys(calls)) == (["heat", "off"] if off_too else ["heat"])  # retries aside
    assert head.refused == len(calls)
    await house.later(ECHO_TIMEOUT + 5)
    assert house.coord._head_writes_record()[head.entity_id]["hvac_mode"] == legacy_mode
    shadow_log.clear()

    head._attr_hvac_mode = HVACMode.HEAT
    head.async_write_ha_state()
    await hass.async_block_till_done()

    assert [(m.field, m.value, m.legacy_person, m.actor, m.tag) for m in shadow_log] == [
        ("hvac_mode", "heat", False, EXTERNAL, SHADOW_LOCAL_EXPIRY),
    ]


async def test_a_fan_speed_read_apart_with_one_legacy_fan_write_has_no_structural_reason(
    hass: HomeAssistant, freezer: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MXZ has sent the head its fan speeds with no older write behind the last two, and the
    head showed them. A person picks another speed, and the legacy fan check is made to read
    it as a stale cloud poll, a step the record does not take: the legacy ledgers read no
    person's pick, the record reads one. The legacy fan memory waits on one write, not two, so
    the difference has no structural reason. This test collects what the record logs itself,
    so the suite's watch does not fail it for the unexpected row it provokes."""
    found: list[ShadowMismatch] = []
    monkeypatch.setattr(coordinator, "shadow_mismatch", lambda _host, _head, mismatch: found.append(mismatch))
    rig = await _hot(hass, freezer)
    try:
        climate_id = rig.heads[0].entity_id
        fan = rig.coord.fan
        last, prior = fan.command_memory(climate_id)
        assert last is not None
        assert fan.older_commands(climate_id) == []
        ladder = fan.ladder(climate_id)
        pick = next(
            token for token in rig.heads[0]._attr_fan_modes
            if token != "auto" and ladder.reading(token) not in (last, prior)
        )
        monkeypatch.setattr(
            rig.coord.heads, "legacy_stale_report",
            lambda _climate_id, *, mode=None, fan=None, setpoint=None: fan is not None,
        )

        await rig.person_fan(pick)

        assert [(m.field, m.value, m.legacy_person, m.actor, m.tag) for m in found] == [
            ("fan", pick, False, EXTERNAL, SHADOW_UNEXPECTED),
        ]
    finally:
        await rig.close()


# What a start takes back into the record, read at its start look (``reconcile_startup``): the
# record the store rebuilt (``resumed_write_state``), whether the fan hold holds the fan, and
# what the look left. PR 4 makes these decide.


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> list[tuple[HeadWriteState, bool, Any, Any]]:
    """Each start look of the test: the head's record, whether the fan was held, and its write in
    flight before and after the look."""
    looks: list[tuple[HeadWriteState, bool, Any, Any]] = []
    real = coordinator.reconcile_startup

    def spy(state: HeadWriteState, reading: Any, grid: Any, *, held: bool, **kwargs: Any) -> bool:
        before = state.pending
        changed = real(state, reading, grid, held=held, **kwargs)
        looks.append((state, held, before, state.pending))
        return changed

    monkeypatch.setattr(coordinator, "reconcile_startup", spy)
    return looks


def _look(looks: list[tuple[HeadWriteState, bool, Any, Any]], coord: Any, climate_id: str) -> tuple[bool, Any, Any]:
    """The one start look of this head's record: whether its fan was held, and its write in
    flight before and after."""
    record = write_states_of(coord)[climate_id]
    (found,) = [(held, before, after) for state, held, before, after in looks if state is record]
    return found


async def test_a_start_keeps_a_fan_speed_in_flight_while_fan_auto_drives_the_fan(
    hass: HomeAssistant, freezer: Any, started: list[tuple[HeadWriteState, bool, Any, Any]],
) -> None:
    """A lagging head shows high with medium and low written after it, and MXZ restarts. The fan
    record kept the speeds still to show, so the record restored low in flight, from the fan
    record's last speed. Fan auto is on, so the start look keeps it in flight; a local head's
    restored write can land for ECHO_TIMEOUT."""
    rig = await _lagging_walk(hass, freezer)
    head = rig.heads[0]
    try:
        started.clear()
        await rig.restart()

        held, before, after = _look(started, rig.coord, head.entity_id)
        assert held is False
        assert before is not None
        assert (dict(before.written), before.from_restart) == ({"fan": "low"}, True)
        assert before.deadline == time_approx(before.sent_at + ECHO_TIMEOUT)
        assert after is not None
        assert (dict(after.written), set(after.unconfirmed)) == ({"fan": "low"}, {"fan"})
    finally:
        await rig.close()


async def test_a_start_drops_a_fan_speed_in_flight_while_a_person_holds_the_fan(
    hass: HomeAssistant, freezer: Any, started: list[tuple[HeadWriteState, bool, Any, Any]],
) -> None:
    """The same lagging head, but the Fan auto switch's restore record is newer than the store
    and holds the fan (as one an earlier release's run saves after a rollback does). The
    record still restores low in flight from the store's fan record; the fan hold holds the
    fan at the start look, so MXZ has no fan speed of its own in flight any more."""
    rig = await _lagging_walk(hass, freezer)
    head = rig.heads[0]
    switch = rig.eid("_primary_fan_auto")
    try:
        started.clear()
        async with stopped(hass, rig.entry):
            freezer.tick(timedelta(seconds=1))
            when = dt_util.utcnow()
            replace_stored_state(hass, switch, rs.StoredState(
                State(switch, "off", last_changed=when, last_updated=when),
                rs.RestoredExtraData(FanHoldRestoreData(True, "low", "medium").as_dict()), when,
            ))
        await rig.settle()

        assert rig.fan_held() is True
        held, before, after = _look(started, rig.coord, head.entity_id)
        assert held is True
        assert before is not None
        assert dict(before.written) == {"fan": "low"}
        assert after is None
    finally:
        await rig.close()


async def test_a_cloud_heads_write_restored_at_a_start_can_land_until_its_confirm_wait_ends(
    hass: HomeAssistant, started: list[tuple[HeadWriteState, bool, Any, Any]],
) -> None:
    """A cloud head that reports only when polled is sent heat at 22 °C and shows none of it
    when MXZ restarts. The record restores the batch in flight until the head's confirm wait
    ends, longer than a local head's ECHO_TIMEOUT. A refusal of a cloud head's call proves
    nothing about what went out, so no field of it is unsent."""
    hass.config.units = METRIC_SYSTEM
    head = MelcloudHead("a", mode="fan_only")
    await register(hass, {MELCLOUD: [head]})
    entry = await setup_rooms(hass, [(head, {ZONE_HEAD_TYPE: HEAD_TYPE_CLOUD})], temps=(18.0,))
    await past_startup(hass, entry)
    assert hass.states.get(head.entity_id).state == "fan_only"
    started.clear()

    await restart(hass, entry)

    coord = entry.runtime_data
    wait = cloud_record(coord, head.entity_id).confirm_wait
    assert wait > ECHO_TIMEOUT
    _held, before, _after = _look(started, coord, head.entity_id)
    assert before is not None
    assert (dict(before.written), before.from_restart) == ({"hvac_mode": "heat", "temperature": 22.0}, True)
    assert before.deadline == time_approx(before.sent_at + wait)
    assert before.unsent_fields == frozenset()
    assert await hass.config_entries.async_remove(entry.entry_id)


async def test_an_esphome_heads_setpoint_in_flight_at_a_start_is_one_a_refusal_proves_unsent(
    hass: HomeAssistant, freezer: Any, started: list[tuple[HeadWriteState, bool, Any, Any]],
) -> None:
    """MXZ's heat at 70 °F is lost by an ESPHome head showing no setpoint, and MXZ reloads. The
    record restores the call in flight. That integration raises only before it sends, so a
    refusal proves the setpoint never went out (``HeadDrivers.unsent``); the mode is not such a
    field. The cloud test above is the negative for another kind of head."""
    head = FailsTheNextHeatHead("a")
    house = await _house(hass, freezer, head=head)
    head.fail_next = "lose"
    await set_room(hass, SENSORS[0], 68.5)
    await house.recompute()
    assert _memory(house)[-1] == [70.0, 1]
    started.clear()

    await house.reload()

    _held, before, _after = _look(started, house.coord, head.entity_id)
    assert before is not None
    assert dict(before.written) == {"hvac_mode": "heat", "temperature": 70.0, "fan": "low"}
    assert set(before.unsent_fields) == {"temperature"}


# What sent each call, as the record is told (``kind``): PR 4's gate reads it.


@pytest.fixture
def issued(monkeypatch: pytest.MonkeyPatch) -> list[tuple[HeadWriteState, dict[str, Any], str]]:
    """Each call the record is told of during the test: the head's record, the call's service
    data and its kind."""
    calls: list[tuple[HeadWriteState, dict[str, Any], str]] = []
    real = coordinator.issue_or_extend_pending

    def spy(state: HeadWriteState, payload: Any, **kwargs: Any) -> Any:
        calls.append((state, dict(payload), kwargs["kind"]))
        return real(state, payload, **kwargs)

    monkeypatch.setattr(coordinator, "issue_or_extend_pending", spy)
    return calls


def _kinds(
    calls: list[tuple[HeadWriteState, dict[str, Any], str]], coord: Any, climate_id: str,
) -> list[tuple[dict[str, Any], str]]:
    """The calls to this head the record was told of, with their kind."""
    record = write_states_of(coord)[climate_id]
    return [(payload, kind) for state, payload, kind in calls if state is record]


async def test_a_vane_kicks_wake_and_park_are_labeled_vane_kick(
    hass: HomeAssistant, issued: list[tuple[HeadWriteState, dict[str, Any], str]],
) -> None:
    """A vane change on a head MXZ parked off: the kick runs it in fan_only and parks it off
    again, both labeled ``vane_kick``."""
    entry, heads, vane = await _setup_kickable(hass)
    coord = entry.runtime_data
    head = heads[0].entity_id
    issued.clear()

    await hass.services.async_call(
        "climate", "set_swing_mode", {"entity_id": _eid(hass, entry, "_primary_thermostat"), "swing_mode": "—"},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert vane.history == ["—"]
    assert _kinds(issued, coord, head) == [({"hvac_mode": "fan_only"}, "vane_kick"), ({"hvac_mode": "off"}, "vane_kick")]


async def test_a_retiring_coordinators_park_of_a_kicked_head_is_labeled_vane_kick(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest,
    issued: list[tuple[HeadWriteState, dict[str, Any], str]],
) -> None:
    """The coordinator is turned off while a kick holds its head in fan_only: the retiring
    path's cleanup ``off`` (``async_send_cleanup``) is labeled ``vane_kick`` too."""
    entry, heads, vane = await _setup_kickable(hass, inhibitable=True)
    coord = entry.runtime_data
    head = heads[0].entity_id
    issued.clear()
    harness = await _start_blocked_kick(hass, entry, heads[0], vane, "wake", monkeypatch, request)

    retire = await _retire(hass, entry, "disable", monkeypatch)
    await _bounded(harness.barrier.cancel_requested.wait(), "retirement to cancel the live kick")
    harness.barrier.release.set()
    await _bounded(retire, "the disable path to finish")

    assert harness.at_retirement == [[("head", "fan_only"), ("head", "off")]]
    assert _kinds(issued, coord, head) == [({"hvac_mode": "fan_only"}, "vane_kick"), ({"hvac_mode": "off"}, "vane_kick")]


async def test_a_parked_setpoint_is_labeled_parked_setpoint(
    hass: HomeAssistant, freezer: Any, issued: list[tuple[HeadWriteState, dict[str, Any], str]],
) -> None:
    """A satisfied room's head MXZ keeps off is sent the room's target alone, labeled
    ``parked_setpoint``; the running room's head gets ``delivery`` calls."""
    house = await _house(hass, freezer)

    parked = _kinds(issued, house.coord, house.head.entity_id)
    assert parked == [({"temperature": TARGET}, "parked_setpoint")]
    running = _kinds(issued, house.coord, house.runner.entity_id)
    assert running
    assert {kind for _payload, kind in running} == {"delivery"}


async def test_a_persons_dry_pick_is_labeled_manual_dry(
    hass: HomeAssistant, freezer: Any, issued: list[tuple[HeadWriteState, dict[str, Any], str]],
) -> None:
    """A person picks Dry on a room's thermostat: the head is sent dry, labeled ``manual_dry``."""
    house = await _house(hass, freezer, room={ZONE_ALLOW_DRY: True})
    issued.clear()

    await hass.services.async_call(
        "climate", "set_hvac_mode", {"entity_id": house.eid("_primary_thermostat"), "hvac_mode": "dry"},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert house.shows()[0] == "dry"
    assert _kinds(issued, house.coord, house.head.entity_id) == [({"hvac_mode": "dry"}, "manual_dry")]


async def test_a_cloud_heads_batch_is_labeled_cloud_batch(
    hass: HomeAssistant, issued: list[tuple[HeadWriteState, dict[str, Any], str]],
) -> None:
    """Each call of a cloud head's batch is labeled ``cloud_batch``, not ``delivery``."""
    head, entry = await _comfort(hass)
    coord = entry.runtime_data
    issued.clear()

    await set_room(hass, SENSORS[0], 75.0)
    await recompute(hass, entry)

    sent = [{key: value for key, value in data.items() if key != "entity_id"} for _service, data in head.received]
    calls = _kinds(issued, coord, head.entity_id)
    assert [payload for payload, _kind in calls] == sent
    assert calls
    assert {kind for _payload, kind in calls} == {"cloud_batch"}
    assert await hass.config_entries.async_remove(entry.entry_id)


async def test_the_diagnostics_show_each_heads_record_and_its_mismatches(hass: HomeAssistant, freezer: Any) -> None:
    rig = await _hot(hass, freezer)
    try:
        view = await debug_view(hass, rig.entry)

        shown = view["rooms"]["primary"]["holds"]["head_write_state"]
        assert shown == {"record": write_state_record(_record(rig)), "shadow_mismatches": {}}
        assert shown["record"]["confirmed"]["hvac_mode"] == "cool"
    finally:
        await rig.close()


async def _four_setpoints_shown_late(hass: HomeAssistant, freezer: Any, shadow_log: list[ShadowMismatch]) -> Rig:
    """Four changes coalesce behind the first call."""
    rig = await _hot(hass, freezer)
    rig.heads[0].lags_commands = True
    for target in (71.0, 72.0, 73.0, 74.0):
        await _set_target(hass, rig.eid("_primary_target"), target)
        await rig.settle()
        await rig.later(HELD)
    assert shadow_log == []
    assert len(rig.heads[0].unreported_commands) == 1
    assert await rig.report_next_command()
    await rig.later(HELD)
    return rig


async def test_both_records_recognize_the_first_write_after_four_changes(
    hass: HomeAssistant, freezer: Any, shadow_log: list[ShadowMismatch],
) -> None:
    rig = await _four_setpoints_shown_late(hass, freezer, shadow_log)
    head = rig.heads[0]
    try:
        assert shadow_log == []
        assert [cmd["target_temp_high"] for cmd in head.unreported_commands] == [74]
        assert _target(rig) == 74.0
        assert not armed(rig.coord, "heal", (head.entity_id, "adopt"))
        assert not shadow_tally_of(rig.coord)
    finally:
        await rig.close()


async def test_the_diagnostics_count_each_mismatch_the_record_logged(
    hass: HomeAssistant, freezer: Any, shadow_log: list[ShadowMismatch],
) -> None:
    """An expired local write is the remaining expected difference."""
    rig = await _hot(hass, freezer)
    try:
        head = rig.heads[0]
        head.lags_commands = True
        await _set_target(hass, rig.eid("_primary_target"), 71)
        await rig.settle()
        await _set_target(hass, rig.eid("_primary_target"), 74)
        await rig.later(ECHO_TIMEOUT + 1)
        assert await rig.report_next_command()
        view = await debug_view(hass, rig.entry)
        assert shadow_log
        assert {m.tag for m in shadow_log} == {SHADOW_LOCAL_EXPIRY}
        assert view["rooms"]["primary"]["holds"]["head_write_state"]["shadow_mismatches"] == {
            SHADOW_LOCAL_EXPIRY: len(shadow_log),
        }
        assert view["rooms"]["secondary"]["holds"]["head_write_state"]["shadow_mismatches"] == {}
    finally:
        await rig.close()


@pytest.mark.shadow_fault
async def test_the_diagnostics_count_each_shadow_step_that_raised(
    hass: HomeAssistant, freezer: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every report's comparison raises: the room's diagnostics count each one."""

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("invented shadow fault")

    rig = await _hot(hass, freezer)
    try:
        monkeypatch.setattr(coordinator, "compare_shadow", broken)
        rig.heads[0].person_setpoint(low=60.0, high=78.0)
        await hass.async_block_till_done()
        raised = shadow_tally_of(rig.coord)[rig.heads[0].entity_id][SHADOW_ERROR]

        view = await debug_view(hass, rig.entry)

        assert raised >= 1
        assert view["rooms"]["primary"]["holds"]["head_write_state"]["shadow_mismatches"] == {SHADOW_ERROR: raised}
    finally:
        await rig.close()


async def _cool_then_press(hass: HomeAssistant, freezer: Any) -> tuple[list[str], Any, float, int]:
    """A hot room's head cools, then a person sets 60-78 °F at it and the hold adopts that:
    the head's mode writes and setpoints, the room's target, and the shadow steps that raised."""
    rig = await _hot(hass, freezer)
    head = rig.heads[0]
    try:
        head.person_setpoint(low=60.0, high=78.0)
        await hass.async_block_till_done()
        await rig.settle()
        await rig.later(HELD)
        setpoints = (head.target_temperature_low, head.target_temperature_high)
        raised = shadow_tally_of(rig.coord)[head.entity_id][SHADOW_ERROR]
        return [str(mode) for mode in head.mode_writes], setpoints, _target(rig), raised
    finally:
        await rig.close()


@pytest.mark.shadow_fault
@pytest.mark.parametrize("step", ["remember_writes", "compare_shadow", "writes_pressed"])
async def test_a_shadow_step_that_raises_changes_no_write_and_no_adoption(
    hass: HomeAssistant, freezer: Any, monkeypatch: pytest.MonkeyPatch, step: str,
) -> None:
    """The same run with and without a fault in one step of the record: the head is sent the same
    writes and the room adopts the same target."""

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("invented shadow fault")

    writes, setpoints, target, raised = await _cool_then_press(hass, freezer)
    assert target == 78.0
    assert raised == 0

    with monkeypatch.context() as patch:
        patch.setattr(coordinator, step, broken)
        if step == "remember_writes":
            # With every legacy issue deliberately broken the comparator has
            # no legacy entries. Check each resulting diagnostic here.
            mismatches = []
            patch.setattr(coordinator, "shadow_mismatch", lambda _host, _head, m: mismatches.append(m))
        faulted = await _cool_then_press(hass, freezer)

    assert faulted[:3] == (writes, setpoints, target)
    assert faulted[3] >= 1
    if step == "remember_writes":
        assert {m.tag for m in mismatches} == {SHADOW_DIRECT_MUTATION}


# The suite's watch (tests/conftest.py), run on invented tests in a child pytest.
_WATCHED = """
import pytest

from custom_components.mxz_coordinator.head_writes import (
    EXTERNAL, SHADOW_DIRECT_MUTATION, SHADOW_LOCAL_EXPIRY, SHADOW_MULTI_WRITE, SHADOW_UNEXPECTED, ShadowMismatch,
    shadow_mismatch, shadow_step,
)


class Host:
    pass


def report(tag):
    shadow_mismatch(Host(), "climate.invented_head", ShadowMismatch("hvac_mode", "cool", False, EXTERNAL, tag))


def raise_in_step():
    with shadow_step(Host(), "climate.invented_head", "issue"):
        raise RuntimeError("invented fault")


def test_unexpected_mismatch():
    report(SHADOW_UNEXPECTED)


def test_expected_mismatch():
    report(SHADOW_LOCAL_EXPIRY)


def test_multi_write():
    report(SHADOW_MULTI_WRITE)


def test_step_raised():
    raise_in_step()


@pytest.mark.shadow_fault
def test_step_raised_on_purpose():
    raise_in_step()


def test_nothing():
    pass


def test_direct_mutation_unmarked():
    report(SHADOW_DIRECT_MUTATION)


@pytest.mark.shadow_direct_mutation
def test_direct_mutation_marked():
    report(SHADOW_DIRECT_MUTATION)


@pytest.mark.shadow_fault
def test_direct_mutation_after_a_raising_step():
    raise_in_step()
    report(SHADOW_DIRECT_MUTATION)


@pytest.mark.shadow_direct_mutation
def test_unexpected_mismatch_marked_direct():
    report(SHADOW_UNEXPECTED)
"""


def test_the_suite_fails_a_test_on_an_unexpected_mismatch_or_a_raising_step(tmp_path: Path) -> None:
    """An unexpected mismatch fails any test. A direct-mutation one fails a test unless it says
    it writes a legacy ledger directly (``shadow_direct_mutation``) or breaks a shadow step on
    purpose (``shadow_fault``): every call reaches both memories, so in any other test it is a
    shadow step that was missed. A raising step fails a test not marked ``shadow_fault``."""
    root = Path(__file__).parents[1]
    (tmp_path / "conftest.py").write_bytes((root / "tests/conftest.py").read_bytes())
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    (tmp_path / "test_watched.py").write_text(_WATCHED)
    env = {
        "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "TZ": "UTC",
        "PYTHONDONTWRITEBYTECODE": "1", "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", "PYTHONPATH": str(root),
    }
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "test_watched.py", "-q", "-rA", "-p", "no:cacheprovider"],
        cwd=tmp_path, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False,
        timeout=120,
    )
    lines = result.stdout.splitlines()
    errored = sorted(line.split("::")[1].split()[0] for line in lines if line.startswith("ERROR test_watched.py::"))
    passed = sorted(line.split("::")[1].split()[0] for line in lines if line.startswith("PASSED test_watched.py::"))

    assert result.returncode == 1, result.stdout + result.stderr
    assert errored == [
        "test_direct_mutation_unmarked", "test_multi_write", "test_step_raised", "test_unexpected_mismatch",
        "test_unexpected_mismatch_marked_direct",
    ], result.stdout
    assert set(passed) >= {
        "test_direct_mutation_after_a_raising_step", "test_direct_mutation_marked", "test_expected_mismatch",
        "test_nothing", "test_step_raised_on_purpose",
    }, result.stdout
