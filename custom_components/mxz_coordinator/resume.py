"""Restart resume: what a start takes back from the room state store and the mode record.

Standard library only, so the simulator and the tests call it without Home Assistant.
``MXZCoordinator`` reads the store (:class:`SavedState`) and the mode record, gathers each
room's head and target bounds, and applies what these return through the same calls an
entity's restore data uses:

- :func:`mode_record` reads a stored mode record with the wall clock, and
  :func:`resumed_mode` weighs it against the shared-mode select's restore data;
- :func:`resume` reads every room's values, the switches, each head's fan hold and MXZ's
  memory of its head writes out of the store, and says which values the store resumes;
- :func:`resumed_enable` is what a resumed enable does to the engage latch and the startup
  seeds, the hands-off release and the floor record;
- :func:`resumed_write_state` reads one head's one-write record (``head_writes``) from its
  section, or builds it from the legacy memory and fan record of a store without one, and
  :func:`write_state_section` is that section as a store keeps it (not written yet).

Time comes in as numbers. Which source wins (the store, or an entity's newer restore data),
and when each is read, stays with the coordinator and the entities.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .const import (
    HEAD_WRITES_REMEMBERED,
    KEY_COOL_LOCKOUT,
    KEY_COORDINATOR_ENABLE,
    KEY_ECO_IDLE,
    KEY_HEAT_LOCKOUT,
    MODE_COOL,
    MODE_HEAT,
    TARGET_SOURCES,
)
from .fan_latch import FanRecord
from .head_writes import (
    HEAD_WRITE_FIELDS,
    FanEchoState,
    HeadWriteState,
    write_state_from_legacy,
    write_state_record,
    write_state_restored,
)
from .logic import HeadWriteMemory, SensorRecovery, finite_number
from .parked_setpoint import ECHO_TIMEOUT
from .units import offset_in_unit, snap_to_step, target_in_unit

# The room state store's sections (room_state.py says what each holds).
SECTION_ROOMS = "rooms"
SECTION_SWITCHES = "switches"
SECTION_FAN = "fan"
SECTION_FLOOR = "floor"
SECTION_MODE = "mode"
SECTION_OPENINGS = "openings"
SECTION_HEAD_WRITES = "head_writes"
# Each head's one-write record (head_writes.HeadWriteState), by head: what the head last showed
# and the writes of MXZ's that can still land. Added beside the others under the same store
# version, so a release that does not know it reads the rest of the store and leaves it out of
# its next save. Not written yet: the record runs in read-only shadow mode, and each start
# builds it from the legacy memory (``MXZCoordinator._resume_write_state``).
SECTION_HEAD_WRITE_STATE = "head_write_state"

# The switches the room state store keeps; each is a coordinator attribute of that name.
SWITCH_KEYS = (KEY_COORDINATOR_ENABLE, KEY_ECO_IDLE, KEY_HEAT_LOCKOUT, KEY_COOL_LOCKOUT)

# What MXZ remembers of its head writes (logic.HeadWriteMemory), by service field.

# The mode record: the room state store's ``mode`` section, and for one release also its
# own file (coordinator.py, where it is written and loaded). It holds the time of the last
# real change (MODE_CHANGE_KEY, absent while none was ever made) and the shared mode as of
# MODE_AT_KEY, with whether hands-off votes alone set it (MODE_BY_VOTES_KEY). Earlier
# versions wrote the time only; their records read as before, with no mode on record.
# Times are wall-clock UTC epoch seconds, the only clock that means anything to the next
# process.
MODE_CHANGE_KEY = "last_mode_change"
MODE_KEY = "mode"
MODE_AT_KEY = "mode_at"
MODE_BY_VOTES_KEY = "mode_by_votes"
# Finish-first's wait clock (planner.FinishWait), only while a call for the other mode waits
# for a run: since when (wall clock), in which shared mode, and the slugs of the rooms whose
# runs it waits for. Absent otherwise, so a record with no wait running is what earlier
# versions wrote.
FINISH_WAIT_SINCE_KEY = "finish_wait_since"
FINISH_WAIT_MODE_KEY = "finish_wait_mode"
FINISH_WAIT_FOR_KEY = "finish_wait_for"


@dataclass(frozen=True)
class SavedState:
    """What the store held at a start.

    ``readable`` is False for a store that can't be loaded, such as one a later
    release wrote: it is neither read nor written over. Without ``saved_at`` the store is older than any restore
    record.

    ``fan_queues`` is whether the store says its release keeps, in every fan record, the
    writes the head had yet to show (``fan_latch.FanRecord.queue``). Only then does a fan
    record with no such list mean there were none. It is False for a store an earlier release
    wrote, for no store and for one that can't be read, and it is said of the Fan auto
    switches' restore data too, which the same release wrote (``fan_latch.restored``).
    """

    saved_at: float | None = None
    unit: str | None = None
    sections: Mapping[str, dict[str, Any]] = field(default_factory=dict)
    readable: bool = True
    fan_queues: bool = False

    def section(self, name: str) -> dict[str, Any] | None:
        """One section as stored, or None."""
        return self.sections.get(name)

    def item(self, name: str, key: str) -> dict[str, Any] | None:
        """One head's (or one switch section's) record, or None if it isn't a record."""
        value = (self.sections.get(name) or {}).get(key)
        return value if isinstance(value, dict) else None

    def outranks(self, recorded_at: datetime | None) -> bool:
        """Whether this store is newer than a restore record taken at ``recorded_at``.

        No record (None) is always older. A record as new as the store or newer
        was written after it, by this release or by an earlier one after a
        rollback, and wins.
        """
        if recorded_at is None:
            return True
        return self.saved_at is not None and self.saved_at > recorded_at.timestamp()


@dataclass(frozen=True)
class ModeRecord:
    """The entry's mode-change record, as a start reads it.

    ``changed_at`` is the last real cool/heat change (None: none on record).
    ``mode`` is the shared mode when the record was written at ``mode_at``,
    and ``by_votes`` whether hands-off votes alone had set it; ``mode`` is
    None when the record has no readable mode (an earlier version wrote it).
    Finish-first's wait clock, kept beside it, is :func:`finish_wait_record`'s.
    """

    changed_at: float | None = None
    mode: str | None = None
    mode_at: float = 0.0
    by_votes: bool = False

    def stored(self) -> dict[str, Any] | None:
        """The record as it is written; None for no record."""
        data: dict[str, Any] = {}
        if self.mode is not None:
            data = {MODE_KEY: self.mode, MODE_AT_KEY: self.mode_at, MODE_BY_VOTES_KEY: self.by_votes}
        if self.changed_at is not None:
            data[MODE_CHANGE_KEY] = self.changed_at
        return data or None


def wait_keys(since: float, mode: str, rooms: tuple[str, ...]) -> dict[str, Any]:
    """Finish-first's wait clock as the mode record keeps it: when it started (wall clock), the
    shared mode it waits in, and the rooms (slugs) whose runs it waits for."""
    return {FINISH_WAIT_SINCE_KEY: since, FINISH_WAIT_MODE_KEY: mode, FINISH_WAIT_FOR_KEY: list(rooms)}


def finish_wait_record(stored: Any) -> tuple[float, str, tuple[str, ...]] | None:
    """Finish-first's wait clock in a stored mode record, as (wall-clock start, shared mode,
    rooms); None when the record holds none or its start or mode is unreadable (no call
    waits). Unreadable rooms read as none: the wait and its cap stand, and a start vouches for
    no room's run on it (``planner.vouched_run``)."""
    data: Any = stored if isinstance(stored, dict) else {}
    since, mode = data.get(FINISH_WAIT_SINCE_KEY), data.get(FINISH_WAIT_MODE_KEY)
    if not (finite_number(since) and mode in (MODE_COOL, MODE_HEAT)):
        return None
    rooms = data.get(FINISH_WAIT_FOR_KEY)
    if not (isinstance(rooms, list) and all(isinstance(slug, str) for slug in rooms)):
        rooms = []
    return float(since), mode, tuple(rooms)


def mode_record(stored: Any, now: float) -> tuple[ModeRecord, bool]:
    """The mode record a start reads from ``stored``, and whether its change time was unreadable.

    ``stored`` is the record as loaded (None: there is none) and ``now`` the wall clock.

    No change time means no change was ever recorded (a fresh install, the
    first start on a version that did not keep it, or a record that so far
    holds only a mode votes chose): there is nothing to wait out. A record
    that is there but whose time is unreadable is not a fresh install; it
    counts as a change made now, so the hold is the full window, as it was
    before this was kept. A mode that is not readable is no mode on record.
    """
    if stored is None:
        return ModeRecord(), False
    data: Any = stored if isinstance(stored, dict) else {}
    mode, mode_at, by_votes = (
        data.get(MODE_KEY), data.get(MODE_AT_KEY), data.get(MODE_BY_VOTES_KEY)
    )
    has_mode = (
        mode in (MODE_COOL, MODE_HEAT) and finite_number(mode_at)
        and isinstance(by_votes, bool)
    )
    shared: dict[str, Any] = (
        {"mode": mode, "mode_at": float(mode_at), "by_votes": by_votes} if has_mode else {}
    )
    value = data.get(MODE_CHANGE_KEY)
    if finite_number(value):
        return ModeRecord(changed_at=float(value), **shared), False
    if has_mode and MODE_CHANGE_KEY not in data:
        return ModeRecord(changed_at=None, **shared), False
    return ModeRecord(changed_at=now, **shared), True


def resumed_mode(
    record: ModeRecord, restored: str | None, restored_at: float | None
) -> tuple[str, bool]:
    """The shared mode a start resumes in, and whether votes alone set it.

    ``restored`` is the shared-mode select's restored option (None: no restore
    data) and ``restored_at`` when that state last changed (wall clock). The
    record is written at every change, at once, and restore data only every
    15 minutes and at a stop, so where the two disagree the record wins unless
    the restore data is newer: then the mode changed while a version that did
    not keep it in the record ran, and it is not known whether votes set it.
    Where they agree the record also says whether votes set the mode (the
    select's state is written anew at every start, so its time says nothing
    then).
    """
    if record.mode is None:
        mode, by_votes = restored or MODE_COOL, False
    elif (
        restored in (None, record.mode)
        or restored_at is None
        or record.mode_at >= restored_at
    ):
        mode, by_votes = record.mode, record.by_votes
    else:
        mode, by_votes = restored, False
    return mode, by_votes


def _as_is(value: float) -> float:
    return value


@dataclass(frozen=True, slots=True)
class RoomSlot:
    """A room as resume reads it: its head, its slug, its head's target bounds, and the target
    its room takes for a stored one (``grid.Grid.restored_target``; as it is by default)."""

    climate_id: str
    slug: str
    bounds: tuple[float, float]
    restore: Callable[[float], float] = _as_is


@dataclass(frozen=True, slots=True)
class RoomResume:
    """What the store resumes of one room; None (and ``has_drift`` False) where it holds nothing.

    ``target`` is in the system unit, held to the head's bounds, on a setpoint it holds once
    its grid can be read;
    ``target_range`` is the Heat to / Cool to pair, only when both edges are stored.
    ``target_source`` and ``target_set_at`` (wall clock) are where that target came from
    and when; both or neither, and only with a resumed target, which they describe.
    ``drift`` None with ``has_drift`` is a stored "follow the global". ``enable_record``
    is the floor record, the hands-off release and, only when set, the mark that a disable was
    MXZ's mirror of an off at the head (``disabled_at_head``) that go with a stored enable.
    ``reading`` is the room's last good reading, in the system unit as it was read (not on a
    step): a start whose room has no usable reading holds it (``logic.dropout_hold``).
    ``recovery``: the loss, any return and any limit on holding the last report, in wall seconds.
    ``turn_on_waits``: a person's turn-on of the room's head was waiting in its adopt hold
    (``planner.kept_turn_on``); the start arms the hold again, so the turn-on is still judged.
    """

    target: float | None = None
    target_range: tuple[float, float] | None = None
    target_source: str | None = None
    target_set_at: float | None = None
    has_drift: bool = False
    drift: float | None = None
    enable: bool | None = None
    enable_record: dict[str, Any] = field(default_factory=dict)
    fan: FanRecord | None = None
    head_writes: dict[str, HeadWriteMemory] = field(default_factory=dict)
    reading: float | None = None
    recovery: SensorRecovery | None = None
    turn_on_waits: bool = False


@dataclass(frozen=True, slots=True)
class Resume:
    """What the store resumes: the switches, each room in order, and which values it holds.

    ``resumed`` names each value as ``MXZCoordinator.store_resumes`` does: ("switch", key),
    ("target" | "range" | "drift" | "enable", slug), ("fan", climate_id).
    """

    switches: dict[str, bool]
    rooms: tuple[RoomResume, ...]
    resumed: frozenset[tuple[str, str]]


def _saved_time(value: Any) -> float | None:
    """A finite wall time from the room record."""
    return float(value) if finite_number(value) else None


def saved_temperature(value: Any, saved_in: str | None, unit: str, step: float) -> float | None:
    """A stored temperature in ``unit``, on ``step``; None if it isn't one."""
    if not finite_number(value):
        return None
    return target_in_unit(float(value), saved_in, unit, step)


def saved_drift(
    value: float | None, saved_in: str | None, celsius: bool, bounds: tuple[float, float]
) -> float | None:
    """A stored drift override in the system unit, held to ``bounds``; None follows the global.

    A band is a difference, so it only scales, onto the drift number's step.
    """
    if value is None:
        return None
    lo, hi = bounds
    scaled = offset_in_unit(float(value), saved_in, celsius)
    if scaled != value:
        scaled = snap_to_step(scaled, lo / 2)
    return min(max(scaled, lo), hi)


def resume(
    saved: SavedState,
    rooms: Sequence[RoomSlot],
    *,
    unit: str,
    step: float,
    celsius: bool,
    engage_bounds: tuple[float, float],
) -> Resume:
    """Every value the room state store holds, as a start resumes it.

    ``unit`` is the system's temperature unit (``celsius`` whether it is °C), ``step`` the
    target step and ``engage_bounds`` the drift's bounds. Temperatures saved in the other
    unit are converted, as a restored target number's are, and a target is held to its
    head's bounds, on a setpoint the head holds once its grid can be read. MXZ's memory of
    its head writes resumes only in the unit it was kept in: a remembered 70 °F is no report
    in °C. A fan record counts only if it is usable.
    """
    resumed: set[tuple[str, str]] = set()
    stored_switches = saved.section(SECTION_SWITCHES) or {}
    switches: dict[str, bool] = {}
    for key in SWITCH_KEYS:
        if isinstance(on := stored_switches.get(key), bool):
            switches[key] = on
            resumed.add(("switch", key))
    resumed_rooms: list[RoomResume] = []
    for slot in rooms:
        cid, slug = slot.climate_id, slot.slug
        room = saved.item(SECTION_ROOMS, cid) or {}
        target = None
        if (value := saved_temperature(room.get("target"), saved.unit, unit, step)) is not None:
            lo, hi = slot.bounds
            target = slot.restore(min(max(value, lo), hi))
            resumed.add(("target", slug))
        source, set_at = room.get("target_source"), room.get("target_set_at")
        if target is None or source not in TARGET_SOURCES or not finite_number(set_at):
            source, set_at = None, None
        target_range = None
        low = saved_temperature(room.get("target_low"), saved.unit, unit, step)
        high = saved_temperature(room.get("target_high"), saved.unit, unit, step)
        if low is not None and high is not None:
            target_range = (low, high)
            resumed.add(("range", slug))
        has_drift, drift = False, None
        stored_drift = room.get("drift")
        if (stored_drift is None and "drift" in room) or finite_number(stored_drift):
            has_drift, drift = True, saved_drift(stored_drift, saved.unit, celsius, engage_bounds)
            resumed.add(("drift", slug))
        enable, enable_record = None, {}
        if isinstance(on := room.get("enable"), bool):
            floor = saved.item(SECTION_FLOOR, cid) or {}
            released = room.get("hands_off_released") is True
            enable, enable_record = on, {**floor, "hands_off_released": released}
            if not on and room.get("disabled_at_head") is True:
                enable_record["disabled_at_head"] = True
            resumed.add(("enable", slug))
        recovery = None
        lost = _saved_time(room.get("lost_at"))
        cutoff = _saved_time(room.get("recovery_until"))
        if lost is not None or cutoff is not None:
            recovery = SensorRecovery(
                lost_at=lost,
                pending_start_at=_saved_time(room.get("pending_start_at")),
                startup_until=_saved_time(room.get("startup_until")),
                valid_since=_saved_time(room.get("valid_since")),
                recovery_until=cutoff,
            )
        stored_reading: Any = room.get("reading")
        # A reading is converted, never put on a step (a step of 0 leaves it as it is).
        reading = (
            target_in_unit(float(stored_reading), saved.unit, unit, 0.0) if finite_number(stored_reading) else None
        )
        fan = None
        if (stored_fan := saved.item(SECTION_FAN, cid)) is not None and (
            fan := FanRecord.from_dict(stored_fan)
        ) is not None:
            resumed.add(("fan", cid))
        writes = (saved.item(SECTION_HEAD_WRITES, cid) or {}) if saved.unit == unit else {}
        memories: dict[str, HeadWriteMemory] = {}
        for name in HEAD_WRITE_FIELDS:
            memory = HeadWriteMemory.restored(HEAD_WRITES_REMEMBERED, writes.get(name))
            if memory is not None:
                memories[name] = memory
        resumed_rooms.append(
            RoomResume(
                target=target,
                target_range=target_range,
                target_source=source,
                target_set_at=None if set_at is None else float(set_at),
                has_drift=has_drift,
                drift=drift,
                enable=enable,
                enable_record=enable_record,
                fan=fan,
                head_writes=memories,
                reading=reading,
                recovery=recovery,
                turn_on_waits=room.get("turn_on_waits") is True,
            )
        )
    return Resume(switches=switches, rooms=tuple(resumed_rooms), resumed=frozenset(resumed))


def write_state_section(states: Mapping[str, HeadWriteState]) -> dict[str, Any]:
    """The ``head_write_state`` section: each head's record as a store keeps it
    (``head_writes.write_state_record``), by climate id."""
    return {climate_id: write_state_record(state) for climate_id, state in states.items()}


def resumed_write_state(
    saved: SavedState,
    climate_id: str,
    *,
    unit: str,
    now: float,
    now_wall: float,
    fan: FanRecord | None,
    unsent_fields: frozenset[str] = frozenset(),
    confirm_wait: float | None = None,
) -> HeadWriteState:
    """One head's write record as a start at ``now`` (monotonic; ``now_wall`` the wall clock)
    takes it back from the store.

    The head's ``head_write_state`` record, if it is one. Otherwise, as a store from before
    it or one an earlier release saved after a rollback holds none, it is built from the legacy
    ``head_writes`` memory and the fan record (``head_writes.write_state_from_legacy``). Either
    way, kept in another unit (``unit`` is the system's), only a fan speed in flight comes back:
    a remembered 70 °F is no report in °C.

    ``fan`` is the fan record the start restored (the store's, or the Fan auto switch's newer
    restore data); its memory is the record's fan memory, which the section does not keep, and
    older speeds in it mean the head was behind its last speed at the stop. ``unsent_fields``
    are the fields a refusal of this head withdraws (``PendingWrite.unsent_fields``).
    ``confirm_wait`` is a cloud or generic head's (None for a local head): every write
    restored can land until ``ECHO_TIMEOUT`` after the start, and on a cloud or generic head
    not before its confirm wait ends.
    """
    deadline = now + (ECHO_TIMEOUT if confirm_wait is None else max(ECHO_TIMEOUT, confirm_wait))
    same_unit = saved.unit == unit
    memory = FanEchoState() if fan is None else FanEchoState(fan.last, fan.prior, fan.own_speeds)
    record = saved.item(SECTION_HEAD_WRITE_STATE, climate_id)
    if record is not None and (
        state := write_state_restored(record, now=now, deadline=deadline, same_unit=same_unit)
    ) is not None:
        state.fan = memory
        return state
    legacy = (saved.item(SECTION_HEAD_WRITES, climate_id) or {}) if same_unit else {}
    return write_state_from_legacy(
        legacy, now=now, now_wall=now_wall, deadline=deadline, unsent_fields=unsent_fields,
        fan=memory, fan_behind=fan is not None and bool(fan.older),
    )


@dataclass(frozen=True, slots=True)
class EnableResume:
    """What a resumed enable leaves: the engage latch and startup seeds, the hands-off
    release, the floor record ``FloorGuard.restore`` takes, and whether the room's disable was
    MXZ's own mirror of an off pressed at its head (``at_head``)."""

    latch: dict[str, str]
    startup: dict[str, str | None]
    released: bool
    floor: dict[str, Any]
    at_head: bool = False


def resumed_enable(
    slug: str,
    on: bool,
    hands_off: bool,
    saved: dict[str, Any],
    latch: Mapping[str, str],
    startup: Mapping[str, str | None],
) -> EnableResume:
    """A start resumed a room's enable, and a disabled room's release and floor.

    ``saved`` holds ``hands_off_released``, the floor record (``FloorGuard.record``) and, when
    set, ``disabled_at_head``; ``hands_off`` is whether the room is opted in now. An enabled
    room resumes a run its head shows: it waits in ``startup`` for its head's first report
    (``planner.decide`` seeds its latch from it). A disabled one has no run. A disabled
    hands-off room is released only if its off had landed, and a disabled room's floor run or
    yield comes back only for a floor it still sets (``FloorGuard.restore`` checks that). A
    disable MXZ made mirroring an off at the head is still MXZ's after the start, so the
    never-off guard reads it as before. The latch and the seeds come in as they are and go out
    advanced, as copies.
    """
    latch, startup = dict(latch), dict(startup)
    if on:
        startup[slug] = None
    else:
        startup.pop(slug, None)
        latch[slug] = ""
    return EnableResume(
        latch=latch,
        startup=startup,
        released=not on and hands_off and saved.get("hands_off_released") is True,
        floor={} if on else saved,
        at_head=not on and saved.get("disabled_at_head") is True,
    )
