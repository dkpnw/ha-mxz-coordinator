"""The room state store's ``head_write_state`` section (one-write PR 2): how a start reads it.

Each head's one-write record (``head_writes.HeadWriteState``) is kept in its own section,
``head_write_state``, by head, beside the sections a store already has. The store's version
stays 1 (Decision 2A), so a rollback to 3.23.0 reads the store and ignores the section. A start
reads a head's record from that section; a store without one for the head (written by an
earlier release, or by an earlier release after a rollback) is migrated from what it does keep:
the legacy ``head_writes`` memory and the ``fan`` record. Nothing in the integration writes or
reads the section yet; PR 3 does.

Every head, value and fixture is invented. Expected records are worked by hand.
"""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from homeassistant.core import HomeAssistant

from custom_components.mxz_coordinator.fan_latch import FanRecord
from custom_components.mxz_coordinator.grid import Grid
from custom_components.mxz_coordinator.head_writes import (
    FanEchoState,
    HeadSnapshot,
    HeadWriteState,
    reconcile_startup,
    write_state_record,
)
from custom_components.mxz_coordinator.parked_setpoint import ECHO_TIMEOUT
from custom_components.mxz_coordinator.resume import (
    SECTION_FAN,
    SECTION_HEAD_WRITE_STATE,
    SECTION_HEAD_WRITES,
    Resume,
    RoomSlot,
    SavedState,
    resume,
    resumed_write_state,
    write_state_section,
)
from custom_components.mxz_coordinator.room_state import (
    ROOM_STATE_VERSION,
    async_load_room_state,
)
from tests.clocks import time_approx

FIXTURES = Path(__file__).parent / "fixtures/room_state"
F, C = "°F", "°C"
A, B = "climate.property_head_a", "climate.property_head_b"
NOW = 1_000.0  # the start's monotonic clock
WALL = 1_800_000_000.0  # and its wall clock
LOCAL_DEADLINE = NOW + ECHO_TIMEOUT
ESPHOME_TEMP = frozenset({"temperature"})
PLAIN = Grid(system_unit=F, target_step=1.0, clamp_min=59.0, clamp_max=88.0)
SLOTS = [RoomSlot(A, "primary", (61.0, 86.0)), RoomSlot(B, "secondary", (61.0, 86.0))]
SYSTEM = {"unit": F, "step": 1.0, "celsius": False, "engage_bounds": (0.5, 6.0)}


def saved(unit: str | None = F, **sections: dict[str, Any]) -> SavedState:
    return SavedState(saved_at=WALL - 60, unit=unit, sections=sections)


def start(
    store: SavedState, climate_id: str = A, *, fan: FanRecord | None = None,
    unsent: frozenset[str] = frozenset(), confirm_wait: float | None = None, now: float = NOW,
) -> HeadWriteState:
    return resumed_write_state(
        store, climate_id, unit=F, now=now, now_wall=WALL, fan=fan,
        unsent_fields=unsent, confirm_wait=confirm_wait,
    )


def in_flight_record() -> dict[str, Any]:
    """A head seen cooling at 72 °F, with MXZ's 74 still in flight and its 73 displaced: the
    record a store keeps (``head_writes.write_state_record``'s shape), written out by hand."""
    return {
        "v": 1,
        "confirmed": {"hvac_mode": "cool", "temperature": 72.0, "target_temp_low": None, "target_temp_high": None},
        "pending": {
            "written": {"temperature": 74.0, "fan": "high"},
            "baseline": {"hvac_mode": "cool", "temperature": 72.0},
            "unconfirmed": ["fan", "temperature"],
            "sent_wall": WALL - 90,
            "kind": "delivery",
            "unsent_fields": ["temperature"],
        },
        "preempted": {"temperature": [73.0]},
        "refused": {"hvac_mode": ["heat"]},
    }


# A head the store keeps nothing for --------------------------------------------------------


def test_a_head_the_store_keeps_nothing_for_starts_with_nothing_in_flight() -> None:
    assert start(saved()) == HeadWriteState()
    fan = FanRecord(False, "auto", "high", own_speeds=("low", "high"))
    assert start(saved(), fan=fan) == HeadWriteState(fan=FanEchoState("auto", "high", ("low", "high")))


# Migrating the legacy head_writes and fan records ------------------------------------------


def test_an_outstanding_legacy_mode_write_stays_owed() -> None:
    """``[["cool", 1]]``: MXZ wrote the mode the head last showed and the write is still
    counted. It stays in flight, so a wall turn-on is not read while it can still land."""
    state = start(saved(head_writes={A: {"hvac_mode": [["cool", 1]]}}))
    assert state.confirmed == HeadSnapshot(hvac_mode="cool")
    pending = state.pending
    assert pending is not None
    assert dict(pending.written) == {"hvac_mode": "cool"} and pending.unconfirmed == {"hvac_mode"}
    assert (pending.deadline, pending.sent_wall, pending.from_restart) == (time_approx(LOCAL_DEADLINE), time_approx(WALL), True)
    assert state.mode_owed()
    # The other head's record is its own.
    assert start(saved(head_writes={A: {"hvac_mode": [["cool", 1]]}}), B) == HeadWriteState()


def test_a_legacy_write_to_a_blank_head_has_nothing_shown() -> None:
    """``[None, 0]`` first: the head showed no setpoint when MXZ wrote 70 to it."""
    state = start(saved(head_writes={A: {"temperature": [[None, 0], [70.0, 1]]}}), unsent=ESPHOME_TEMP)
    assert state.confirmed == HeadSnapshot()
    assert state.pending is not None
    assert dict(state.pending.written) == {"temperature": 70.0}
    assert state.pending.unsent_fields == ESPHOME_TEMP


def test_legacy_writes_behind_the_last_and_refused_values_carry_over() -> None:
    """Two writes of a setpoint still counted (73, then 74) and a refused heat: 74 is in
    flight, 73 displaced, heat refused; each can land until the start's own deadline."""
    state = start(saved(head_writes={A: {
        "temperature": [[72.0, 0], [73.0, 1], [74.0, 1]],
        "hvac_mode": [["off", 0], ["heat", 0]],
    }}))
    assert state.confirmed == HeadSnapshot(hvac_mode="off", temperature=72.0)
    assert state.pending is not None and dict(state.pending.written) == {"temperature": 74.0}
    assert [entry[:2] for entry in state.preempted["temperature"]] == [(73.0, time_approx(LOCAL_DEADLINE))]
    assert state.refused == {"hvac_mode": [("heat", time_approx(LOCAL_DEADLINE))]}
    assert not state.mode_owed()


def test_a_legacy_record_that_is_not_one_is_no_memory() -> None:
    writes = {A: {"temperature": "junk", "hvac_mode": [["cool", -1]]}, B: "junk"}
    assert start(saved(head_writes=writes)) == HeadWriteState()
    assert start(saved(head_writes=writes), B) == HeadWriteState()


def test_older_fan_speeds_put_the_last_one_in_flight() -> None:
    """A fan record with older speeds: the head was still behind MXZ's last speed at the stop."""
    behind = FanRecord(False, "auto", "high", older=("medium",))
    state = start(saved(), fan=behind)
    assert state.fan == FanEchoState("auto", "high")
    assert state.pending is not None and dict(state.pending.written) == {"fan": "auto"}
    assert state.pending.from_restart and state.pending.deadline == time_approx(LOCAL_DEADLINE)
    # Not behind: nothing in flight.
    assert start(saved(), fan=FanRecord(False, "auto", "high")).pending is None
    # Held: the start's look drops it, as the fan record owns the speed (reconcile_startup).
    held = start(saved(), fan=replace(behind, held=True))
    assert held.pending is not None
    assert reconcile_startup(held, {"fan": "high"}, PLAIN, held=True)
    assert held.pending is None


# Reading the head_write_state section ------------------------------------------------------


def test_a_heads_record_is_read_back_whole() -> None:
    state = start(saved(head_write_state={A: in_flight_record()}), fan=FanRecord(False, "high", "auto"))
    assert state.confirmed == HeadSnapshot(hvac_mode="cool", temperature=72.0)
    pending = state.pending
    assert pending is not None
    assert dict(pending.written) == {"temperature": 74.0, "fan": "high"}
    assert pending.unconfirmed == {"temperature", "fan"}
    assert pending.baseline == HeadSnapshot(hvac_mode="cool", temperature=72.0)
    assert (pending.sent_wall, pending.unsent_fields, pending.from_restart) == (time_approx(WALL - 90), ESPHOME_TEMP, True)
    assert pending.deadline == time_approx(LOCAL_DEADLINE)
    assert [entry[:2] for entry in state.preempted["temperature"]] == [(73.0, time_approx(LOCAL_DEADLINE))]
    assert state.refused == {"hvac_mode": [("heat", time_approx(LOCAL_DEADLINE))]}
    # The record keeps no fan memory: the fan record the start restored does.
    assert state.fan == FanEchoState("high", "auto")


def test_the_heads_record_wins_over_the_legacy_one() -> None:
    """Both are kept while the legacy one is still written (through PR 4); the record holds
    what the legacy memory cannot say, so it is the one read."""
    store = saved(
        head_write_state={A: in_flight_record()},
        head_writes={A: {"hvac_mode": [["off", 0], ["heat", 1]]}},
    )
    state = start(store, fan=FanRecord(False, "high", "auto", older=("low",)))
    assert state.pending is not None
    assert dict(state.pending.written) == {"temperature": 74.0, "fan": "high"}
    assert state.confirmed.hvac_mode == "cool"


@pytest.mark.parametrize(
    "record",
    [
        "junk",
        {},
        {**in_flight_record(), "v": 2},
        {**in_flight_record(), "confirmed": {"temperature": "warm"}},
        {**in_flight_record(), "pending": {**in_flight_record()["pending"], "written": {}}},
        {**in_flight_record(), "pending": {**in_flight_record()["pending"], "kind": "guess"}},
        {**in_flight_record(), "preempted": {"fan": ["low"]}},
        {**in_flight_record(), "refused": ["heat"]},
    ],
    ids=["not a record", "empty", "a later version", "a setpoint that is not one",
         "an empty write", "an unknown kind", "a displaced fan speed", "refusals not by field"],
)
def test_a_record_that_is_not_one_is_migrated_from_the_legacy_one(record: Any) -> None:
    legacy = {"hvac_mode": [["cool", 1]]}
    fan = FanRecord(False, "auto", "high", older=("medium",))
    from_legacy = start(saved(head_writes={A: legacy}), fan=fan)
    assert from_legacy.pending is not None
    assert dict(from_legacy.pending.written) == {"hvac_mode": "cool", "fan": "auto"}
    assert start(saved(head_write_state={A: record}, head_writes={A: legacy}), fan=fan) == from_legacy


def test_a_store_with_records_for_some_heads_migrates_the_rest() -> None:
    store = saved(head_write_state={B: in_flight_record()}, head_writes={A: {"hvac_mode": [["cool", 1]]}})
    pending = start(store, A).pending
    assert pending is not None and dict(pending.written) == {"hvac_mode": "cool"}
    assert start(store, B).confirmed == HeadSnapshot(hvac_mode="cool", temperature=72.0)


def test_the_section_reads_back_what_it_wrote() -> None:
    fan = FanRecord(False, "auto", "high", older=("medium",))
    states = {
        A: start(saved(head_writes={A: {
            "temperature": [[72.0, 0], [73.0, 1], [74.0, 1]], "hvac_mode": [["off", 0], ["heat", 0]],
        }}), fan=fan, unsent=ESPHOME_TEMP),
        B: HeadWriteState(confirmed=HeadSnapshot(hvac_mode="heat", target_temp_low=65.0, target_temp_high=77.0)),
    }
    section = write_state_section(states)
    assert set(section) == {A, B}
    assert section[B] == {
        "v": 1,
        "confirmed": {"hvac_mode": "heat", "temperature": None, "target_temp_low": 65.0, "target_temp_high": 77.0},
    }
    stored = json.loads(json.dumps(section))  # what the store's JSON file gives back
    later = NOW + 3_600.0
    for cid, state in states.items():
        restored = start(saved(head_write_state=stored), cid, fan=fan, now=later)
        assert write_state_record(restored) == write_state_record(state)
        assert restored.fan == FanEchoState("auto", "high")
        if restored.pending is not None:
            assert restored.pending.deadline == time_approx(later + ECHO_TIMEOUT) and restored.pending.from_restart
    restored_a = start(saved(head_write_state=stored), A, fan=fan, now=later)
    assert restored_a.pending is not None
    assert dict(restored_a.pending.written) == {"temperature": 74.0, "fan": "auto"}
    assert restored_a.pending.unsent_fields == ESPHOME_TEMP


# A °F/°C switch ---------------------------------------------------------------------------


@pytest.mark.parametrize("kept_in", [C, None], ids=["kept in °C", "kept in no unit"])
@pytest.mark.parametrize("source", ["head_write_state", "head_writes"])
def test_in_another_unit_only_a_fan_speed_in_flight_comes_back(kept_in: str | None, source: str) -> None:
    """A remembered 72 °F is no report in °C: every mode and setpoint is dropped, as the
    legacy memory always was (``resume``). A fan speed has no unit."""
    sections: dict[str, dict[str, Any]] = {
        "head_write_state": {A: in_flight_record()},
        "head_writes": {A: {"hvac_mode": [["cool", 1]], "temperature": [[72.0, 0], [74.0, 1]]}},
    }
    store = saved(kept_in, **{source: sections[source]})
    behind = FanRecord(False, "high", "auto", older=("low",))
    state = start(store, fan=behind if source == "head_writes" else FanRecord(False, "high", "auto"))
    assert state.confirmed == HeadSnapshot()
    assert state.preempted == {} and state.refused == {}
    assert state.pending is not None
    assert dict(state.pending.written) == {"fan": "high"} and state.pending.baseline == HeadSnapshot()
    # With no fan speed in flight, nothing comes back but the fan memory.
    setpoint_only = in_flight_record()
    setpoint_only["pending"] = {
        **setpoint_only["pending"], "written": {"temperature": 74.0}, "unconfirmed": ["temperature"],
    }
    no_fan = {"head_write_state": {A: setpoint_only}, "head_writes": sections["head_writes"]}
    assert start(saved(kept_in, **{source: no_fan[source]}), fan=FanRecord(False, "high", "auto")) == (
        HeadWriteState(fan=FanEchoState("high", "auto"))
    )
    # In the system's unit the same record keeps its setpoint (the drop is the unit's).
    assert start(saved(F, **{source: no_fan[source]}), fan=FanRecord(False, "high", "auto")).pending is not None


# The start's own deadline -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("confirm_wait", "deadline"),
    [(None, NOW + 60.0), (30.0, NOW + 60.0), (90.0, NOW + 90.0), (600.0, NOW + 600.0)],
    ids=["local head", "generic head", "cloud head", "slow cloud head"],
)
@pytest.mark.parametrize("source", ["head_write_state", "head_writes"])
def test_every_restored_write_can_land_until_the_starts_own_wait_ends(
    confirm_wait: float | None, deadline: float, source: str
) -> None:
    """``ECHO_TIMEOUT`` from the start on a local head; on a cloud or generic head never
    before its confirm wait ends (plan 2.5: pre-start writes are timed from the start)."""
    sections: dict[str, dict[str, Any]] = {
        "head_write_state": {A: in_flight_record()},
        "head_writes": {A: {"temperature": [[72.0, 0], [73.0, 1], [74.0, 1]], "hvac_mode": [["off", 0], ["heat", 0]]}},
    }
    state = start(saved(**{source: sections[source]}), confirm_wait=confirm_wait)
    assert state.pending is not None and state.pending.deadline == time_approx(deadline)
    assert [entry[1] for entry in state.preempted["temperature"]] == [time_approx(deadline)]
    assert state.refused == {"hvac_mode": [("heat", time_approx(deadline))]}


# The stores earlier releases left ---------------------------------------------------------


def _fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / f"{name}.json").read_text())


async def _loaded(hass: HomeAssistant, hass_storage: dict[str, Any], fixture: dict[str, Any]) -> SavedState:
    hass_storage.update(deepcopy(fixture["storage"]))
    return await async_load_room_state(hass, fixture["entry"]["entry_id"])


def _started(store: SavedState) -> dict[str, HeadWriteState]:
    """Each head's record as a start reads it, with the fan record the store resumes and
    ESPHome heads' setpoints (the rig's heads)."""
    rooms = resume(store, SLOTS, **SYSTEM).rooms
    return {
        slot.climate_id: resumed_write_state(
            store, slot.climate_id, unit=F, now=NOW, now_wall=WALL, fan=room.fan, unsent_fields=ESPHOME_TEMP,
        )
        for slot, room in zip(SLOTS, rooms, strict=True)
    }


async def test_a_3_22_0_install_has_no_store_and_starts_with_nothing_in_flight(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    store = await _loaded(hass, hass_storage, _fixture("saved_by_3_22_0"))
    assert store == SavedState()
    assert _started(store) == {A: HeadWriteState(), B: HeadWriteState()}


async def test_a_store_without_the_section_starts_from_its_fan_records(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    store = await _loaded(hass, hass_storage, _fixture("saved_by_this_release"))
    assert store.readable and SECTION_HEAD_WRITE_STATE not in store.sections
    assert _started(store) == {
        A: HeadWriteState(fan=FanEchoState("high", "high")),
        B: HeadWriteState(fan=FanEchoState("auto", "auto")),
    }


# Rollback: 3.23.0 reads a store with the section -------------------------------------------
#
# saved_with_head_write_state.json is saved_by_this_release.json with writes still in flight at
# the stop (legacy head_writes and fan older speeds) and the head_write_state section this
# release's helpers build from them (gen_saved_with_head_write_state.py). 3.23.0 was started on
# it with rollback_check_on_3_23_0.py, run on tag v3.23.0 (PR description): it resumes the same
# state with or without the section and its first save leaves the section out.


def migrated_store(fixture: dict[str, Any]) -> dict[str, Any]:
    """``fixture``'s store with the head_write_state section a start of this release builds
    from its legacy records, as ``write_state_section`` writes it."""
    entry_id = fixture["entry"]["entry_id"]
    key = f"mxz_coordinator.{entry_id}.room_state"
    data = deepcopy(fixture["storage"][key]["data"])
    data.pop(SECTION_HEAD_WRITE_STATE, None)
    store = SavedState(saved_at=data["saved_at"], unit=data["unit"], sections={
        name: value for name, value in data.items() if isinstance(value, dict)
    })
    rooms = resume(store, SLOTS, **SYSTEM).rooms
    states = {
        slot.climate_id: resumed_write_state(
            store, slot.climate_id, unit=F, now=0.0, now_wall=data["saved_at"], fan=room.fan,
            unsent_fields=ESPHOME_TEMP,
        )
        for slot, room in zip(SLOTS, rooms, strict=True)
    }
    return {**data, SECTION_HEAD_WRITE_STATE: write_state_section(states)}


def _kept(resumed: Resume) -> tuple[Any, ...]:
    """Everything ``resume`` resumes, with each head write memory as the record it keeps
    (``HeadWriteMemory`` has no equality of its own)."""
    rooms = [
        (replace(room, head_writes={}), {name: memory.record() for name, memory in room.head_writes.items()})
        for room in resumed.rooms
    ]
    return rooms, resumed.switches, resumed.resumed


def test_the_store_version_stays_1() -> None:
    """Decision 2A: a later version makes 3.23.0's Store raise and throw the whole store away
    (every target, enable, switch and fan hold); an added section does not."""
    assert ROOM_STATE_VERSION == 1
    fixture = _fixture("saved_with_head_write_state")
    stored = fixture["storage"][f"mxz_coordinator.{fixture['entry']['entry_id']}.room_state"]
    assert (stored["version"], stored["minor_version"]) == (1, 1)


def test_the_rollback_fixture_is_what_this_release_writes() -> None:
    """A change to the record's shape fails here: rerun the rollback check on 3.23.0 with a
    regenerated fixture before changing this."""
    fixture = _fixture("saved_with_head_write_state")
    stored = fixture["storage"][f"mxz_coordinator.{fixture['entry']['entry_id']}.room_state"]["data"]
    assert migrated_store(fixture) == stored
    section = stored[SECTION_HEAD_WRITE_STATE]
    # Something is in flight on each head, so the check reads more than empty records.
    assert section[A]["pending"]["written"] == {"hvac_mode": "cool", "temperature": 74.0}
    assert section[A]["preempted"] == {"temperature": [73.0]}
    assert section[B]["pending"]["written"] == {"fan": "auto"}
    assert section[B]["refused"] == {"hvac_mode": ["heat"]}


async def test_the_section_changes_nothing_else_a_start_resumes(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    store = await _loaded(hass, hass_storage, _fixture("saved_with_head_write_state"))
    assert store.readable and SECTION_HEAD_WRITE_STATE in store.sections
    without = replace(store, sections={
        name: value for name, value in store.sections.items() if name != SECTION_HEAD_WRITE_STATE
    })
    with_section, without_section = resume(store, SLOTS, **SYSTEM), resume(without, SLOTS, **SYSTEM)
    assert [room.head_writes.keys() for room in with_section.rooms] == [
        {"hvac_mode", "temperature"}, {"hvac_mode"},
    ]
    assert {
        cid: {name: memory.record() for name, memory in room.head_writes.items()}
        for cid, room in zip((A, B), with_section.rooms, strict=True)
    } == store.sections[SECTION_HEAD_WRITES]
    assert with_section.rooms[1].fan == FanRecord(False, "auto", "auto", older=("high",))
    assert SECTION_FAN in store.sections
    assert _kept(with_section) == _kept(without_section)
    # And the section reads back as the records a start of this release builds.
    assert {cid: write_state_record(state) for cid, state in _started(store).items()} == (
        store.sections[SECTION_HEAD_WRITE_STATE]
    )
