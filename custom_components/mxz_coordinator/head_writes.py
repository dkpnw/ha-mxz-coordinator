"""MXZ's memory of its own mode and setpoint writes to one head, field by field. No Home Assistant.

Each field MXZ writes (``HEAD_WRITE_FIELDS``) has its own ``logic.HeadWriteMemory``. A write is
remembered just before it goes out (:func:`issue_steps`, :func:`remember_writes`), a call the head
refuses takes back what it counted (:func:`writes_refused`; one that never went out leaves
nothing of its own: :func:`writes_withdrawn`), a head's report passes the writes before it
(:func:`writes_caught_up`) but one that can still land, a person's change the adopt hold took
replaces what the head last showed (:func:`writes_pressed`), and a value MXZ gave up on
(:func:`writes_given_up`) is forgotten once its write can no longer land
(:func:`writes_abandoned`). On an ESPHome head, a value no write of which can land any more
(:func:`writes_outstanding`, timed by the parked setpoint guard) has its copies taken back as well
(:func:`writes_expired`). Either forgets the first entry too when it was itself a write the
head does not show (:func:`field_shows`): one into an empty memory while the head showed no
setpoint. Such a field's memory keeps what the head showed apart from MXZ's writes of it, so
neither ever forgets a value the head showed. A report of a setpoint compares with a write on the head's own grid
(``grid.Grid.already_at``); the mode compares as it is.

HeadWriteState decides which calls can go out and which reports belong to MXZ.
The legacy memories above still read every report for comparison during the cutover.
"""

from __future__ import annotations

import logging
import operator
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Iterator, Mapping, MutableMapping
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, field, replace
from functools import partial
from itertools import pairwise
from typing import Any, NamedTuple

from .const import HEAD_WRITES_REMEMBERED, MODE_FAN_ONLY, MODE_OFF, UNAVAILABLE_STATES
from .grid import Grid
from .logic import HeadWriteMemory, as_float, finite_number
from .parked_setpoint import ECHO_TIMEOUT

HEAD_WRITE_MODE = "hvac_mode"
HEAD_WRITE_FIELDS = (HEAD_WRITE_MODE, "temperature", "target_temp_low", "target_temp_high")


def field_shown(mode: str | None, attributes: Mapping[str, Any] | None, name: str) -> Any:
    """What a head showing ``mode`` and ``attributes`` shows for this field; None if nothing
    usable (no state, or unavailable)."""
    if mode is None or mode in UNAVAILABLE_STATES:
        return None
    if name == HEAD_WRITE_MODE:
        return mode
    return as_float((attributes or {}).get(name))


def same_as(name: str, grid: Grid) -> Callable[[Any, Any], bool]:
    """How a report of this field compares with a write of it: a setpoint as the head's own steps
    read it, or exactly the one sent. A head can hold a value between the steps it names."""
    if name == HEAD_WRITE_MODE:
        return operator.eq
    return lambda shown, sent: shown == sent or grid.already_at(shown, sent)


def field_shows(
    mode: str | None, attributes: Mapping[str, Any] | None, grid: Grid, name: str, value: Any,
) -> bool:
    """Whether a head showing ``mode`` and ``attributes`` shows ``value`` for this field
    (:func:`field_shown`, compared as :func:`same_as` does); never when it shows nothing."""
    shown = field_shown(mode, attributes, name)
    return shown is not None and same_as(name, grid)(shown, value)


def remember_writes(
    memories: MutableMapping[str, HeadWriteMemory],
    payload: Mapping[str, Any],
    *,
    mode: str | None,
    attributes: Mapping[str, Any] | None,
    grid: Grid,
    size: int,
    apart: Collection[str] = (),
) -> dict[str, Any]:
    """Keep each field a call's ``payload`` writes, while the head shows ``mode`` and
    ``attributes``; return the fields that counted a copy (``HeadWriteMemory.wrote``), which a
    refusal takes back. A field in ``apart`` is one whose writes a refusal or an echo wait's
    end takes back (:func:`writes_withdrawn`, :func:`writes_expired`): its new memory keeps what
    the head showed apart from MXZ's writes of it (``HeadWriteMemory`` ``apart``)."""
    counted: dict[str, Any] = {}
    for name in HEAD_WRITE_FIELDS:
        if name in payload:
            remembered = memories.setdefault(name, HeadWriteMemory(size, apart=name in apart))
            if remembered.wrote(
                payload[name], field_shown(mode, attributes, name), same_as(name, grid),
            ):
                counted[name] = payload[name]
    return counted


def writes_refused(memories: Mapping[str, HeadWriteMemory], counted: Mapping[str, Any]) -> None:
    """The head refused a call: the copies it counted (:func:`remember_writes`) will never
    show (``HeadWriteMemory.refused``)."""
    for name, value in counted.items():
        if name in memories:
            memories[name].refused(value)


def writes_withdrawn(
    memories: Mapping[str, HeadWriteMemory], counted: Mapping[str, Any],
    *, shows: Callable[[str, Any], bool] | None = None,
) -> None:
    """The head refused a call that never went out: the copies it counted, and the entries
    they made, are gone (``HeadWriteMemory.withdrawn``). ``shows(name, value)``: whether the
    head shows that value of the field now (:func:`field_shows`)."""
    for name, value in counted.items():
        if name in memories:
            memories[name].withdrawn(value, None if shows is None else partial(shows, name))


@dataclass(frozen=True, slots=True)
class RememberWrites:
    """MXZ's write memory keeps each mode and setpoint field ``payload`` writes
    (:func:`remember_writes`), and what it counted, for a refusal."""

    payload: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class SendCall:
    """The call goes to the head. One the head refuses never shows: the copies
    :class:`RememberWrites` counted are taken back (:func:`writes_refused`)."""


class CallWrites(NamedTuple):
    """What one call put in MXZ's memory of its writes, for a refusal to take back: the fields
    the legacy memories counted a copy of (:func:`remember_writes`), and what the one-write
    record put in flight (:class:`Issued`; None before the call is remembered)."""

    counted: dict[str, Any]
    issued: Issued | None = None


def issue_steps(payload: Mapping[str, Any]) -> tuple[RememberWrites, SendCall]:
    """One call to a head with ``payload``, in order: its writes are remembered first, because
    the head's report can arrive while the call runs, then it is sent."""
    return (RememberWrites(payload), SendCall())


def writes_caught_up(
    memories: Mapping[str, HeadWriteMemory],
    *,
    old_mode: str | None,
    old_attributes: Mapping[str, Any] | None,
    mode: str | None,
    attributes: Mapping[str, Any] | None,
    grid: Grid,
    landing: Callable[[str, Any], bool] | None = None,
) -> None:
    """A head's report: the writes before what it shows now are behind it for good
    (``HeadWriteMemory.caught_up``), for each field it shows; ``moved`` is whether the field
    changed since the report before. ``landing(name, value)``: a write of that field's value
    can still land, so the report does not pass it."""
    for name, memory in memories.items():
        shown = field_shown(mode, attributes, name)
        if shown is not None:
            memory.caught_up(
                shown, same_as(name, grid),
                moved=shown != field_shown(old_mode, old_attributes, name),
                landing=None if landing is None else partial(landing, name),
            )


def writes_pressed(
    memories: Mapping[str, HeadWriteMemory],
    names: Collection[str],
    *,
    mode: str | None,
    attributes: Mapping[str, Any] | None,
    grid: Grid,
) -> None:
    """A person's change the adopt hold took (``planner.AdoptEnd.seen``): for each of these
    fields, what the head shows replaces what it last showed (``HeadWriteMemory.pressed``)."""
    for name in names:
        if name in memories:
            memories[name].pressed(field_shown(mode, attributes, name), same_as(name, grid))


def writes_given_up(memories: Mapping[str, HeadWriteMemory], name: str) -> tuple[Any, ...]:
    """The values of this field MXZ gave up on (``HeadWriteMemory.given_up``)."""
    memory = memories.get(name)
    return memory.given_up() if memory is not None else ()


def writes_abandoned(memories: Mapping[str, HeadWriteMemory], name: str, value: Any) -> bool:
    """Forget a value of this field MXZ gave up on, now that its write can no longer land
    (``HeadWriteMemory.abandoned``); whether it was forgotten."""
    memory = memories.get(name)
    return memory is not None and memory.abandoned(value)


def writes_outstanding(memories: Mapping[str, HeadWriteMemory], name: str) -> tuple[Any, ...]:
    """The values of this field the memory still waits on or holds as MXZ's, each once, oldest
    first: every one after what the head last showed, and that one while it counts a copy."""
    memory = memories.get(name)
    if memory is None:
        return ()
    found: list[Any] = []
    for index, (value, copies) in enumerate(memory.record()):
        if (index or copies) and value not in found:
            found.append(value)
    return tuple(found)


def writes_expired(
    memories: Mapping[str, HeadWriteMemory], name: str, value: Any,
    *, shows: Callable[[str, Any], bool] | None = None,
) -> bool:
    """No write of this value can land any more: every copy the memory still counts for it is
    taken back, and it is forgotten unless the head shows it (``HeadWriteMemory.expired``).
    ``shows(name, value)``: whether the head shows that value of the field now
    (:func:`field_shows`). Whether anything changed."""
    memory = memories.get(name)
    return memory is not None and memory.expired(value, None if shows is None else partial(shows, name))


def write_is_own(
    memories: Mapping[str, HeadWriteMemory], name: str, shown: Any, grid: Grid
) -> bool:
    """Whether MXZ's own writes of this field explain what the head shows."""
    memory = memories.get(name)
    return memory is not None and (
        (memory.offline_park and shown == MODE_OFF) or memory.own(shown, same_as(name, grid))
    )


def write_is_held(
    memories: Mapping[str, HeadWriteMemory], name: str, shown: Any, grid: Grid
) -> bool:
    """Whether MXZ's own writes of this field hold a write of what the head shows
    (``HeadWriteMemory.held``): an entry of that value that counts a copy, or any but the one of
    what the head was last seen to show (a write still to show, or a refused one, which counts
    no copy, also a refused write into a memory of nothing shown). A value MXZ's writes explain
    only as what the head last showed is not held."""
    memory = memories.get(name)
    return memory is not None and (
        (memory.offline_park and shown == MODE_OFF) or memory.held(shown, same_as(name, grid))
    )


# The one-write record ------------------------------------------------------------------------

HEAD_WRITE_FAN = "fan"
# Every field the record keeps: the mode and setpoints, and the fan speed.
WRITE_STATE_FIELDS = (*HEAD_WRITE_FIELDS, HEAD_WRITE_FAN)
# What sent a write: an ordinary delivery (a stop or park among them), a freeze floor or
# overheat ceiling run, a parked setpoint, a vane kick's wake or restore, a floor's hand-back, a
# person's Dry, a cloud head's batch.
WRITE_KINDS = frozenset({
    "delivery", "floor_safety", "parked_setpoint", "vane_kick", "floor_handback", "manual_dry",
    "cloud_batch",
})
# The displaced and refused writes kept per field, newest last; a fifth drops the oldest.
DISPLACED_KEPT = 4
WRITE_STATE_VERSION = 1

# What a report of one field is (:func:`classify_report`).
MXZ_ECHO = "mxz_echo"  # a write of MXZ's landing
STALE_BASELINE = "stale_baseline"  # what the head showed before a write still in flight
NO_CHANGE = "none"  # what MXZ last saw it show, with nothing in flight
FAN_SEED = "seed"  # a first fan speed, with no fan memory yet
EXTERNAL = "external"  # a person's change
CLOUD_STALE = "stale"  # a cloud poll from before MXZ's batch, inside its confirm wait

# A call's service data names the fan speed ``fan_mode``; the record calls it ``fan``.
_SERVICE_FIELDS = {"fan_mode": HEAD_WRITE_FAN}


def head_reading(mode: str | None, attributes: Mapping[str, Any] | None) -> dict[str, Any]:
    """Each field (``WRITE_STATE_FIELDS``) a head showing ``mode`` and ``attributes`` shows;
    None for one it shows nothing usable for, and for all while it is unavailable."""
    reading = {name: field_shown(mode, attributes, name) for name in HEAD_WRITE_FIELDS}
    fan = (attributes or {}).get("fan_mode") if reading[HEAD_WRITE_MODE] is not None else None
    reading[HEAD_WRITE_FAN] = fan if isinstance(fan, str) else None
    return reading


def _same(name: str, grid: Grid) -> Callable[[Any, Any], bool]:
    """How a report of this field compares with a write of it (:func:`same_as`; a fan speed as
    it is)."""
    return operator.eq if name == HEAD_WRITE_FAN else same_as(name, grid)


@dataclass(frozen=True, slots=True)
class HeadSnapshot:
    """The mode and setpoints a head showed; None for a field it never showed."""

    hvac_mode: str | None = None
    temperature: float | None = None
    target_temp_low: float | None = None
    target_temp_high: float | None = None

    @classmethod
    def of(cls, reading: Mapping[str, Any]) -> HeadSnapshot:
        """The mode and setpoints of a reading (:func:`head_reading`)."""
        return cls(*(reading.get(name) for name in HEAD_WRITE_FIELDS))

    def get(self, name: str) -> Any:
        return getattr(self, name)

    def with_value(self, name: str, value: Any) -> HeadSnapshot:
        return replace(self, **{name: value})


@dataclass(frozen=True, slots=True)
class FanEchoState:
    """The last fan speed MXZ commanded or adopted and the one before it (``fan_latch.FanEcho``'s
    last two). A head can still show the one before: a speed is a person's only if it is
    neither. Kept across an echo, so a provisional ``auto`` and then a late report of the speed
    before it is no hold. ``own_speeds``: which of them a start's fan record said can be MXZ's
    own (``fan_latch.FanRecord.own_speeds``); it goes with the memory as it rolls."""

    last: str | None = None
    prior: str | None = None
    own_speeds: tuple[str, ...] | None = None


class Copy(NamedTuple):
    """One copy of a field of the write in flight that went out: when it can no longer land
    (monotonic clock), and the number of the call that sent it (``HeadWriteState.last_group``;
    0 for one a start restored or built, which no refusal names)."""

    until: float
    call: int


def _explicit_copies(copies: tuple[Copy, ...], deadline: float) -> bool:
    """The write itself accounts for one restored copy through its deadline.

    Keep every earlier expiry, however close, and every numbered call.
    A later expiry is invalid and must never be silently dropped.
    """
    if len(copies) != 1:
        return bool(copies)
    copy = copies[0]
    if copy.until > deadline:
        raise ValueError("a copy cannot outlive its pending write")
    return copy.call != 0 or copy.until < deadline


@dataclass(frozen=True, slots=True)
class PendingWrite:
    """The one write of MXZ's to a head still waiting on its echo.

    ``written``: each field it changed (never one the head already showed). ``unconfirmed``: the
    ones not yet shown. ``baseline``: what the head showed as it went out; a report of that
    value of a field still unconfirmed is the head not there yet, until a person's change the
    adopt hold took clears it for that field (``baseline_cleared``). ``deadline``: no copy of it
    can land after it (monotonic clock); a field's copies can end sooner (``copies``).
    ``unsent_fields``: fields of its calls that a refusal proves never went out (an ESPHome
    head's setpoint), kept with the write in the record a store keeps; a refusal reads its own
    call's (``Issued.unsent``). ``from_restart``: restored at a start, which lets the same fan
    speed be sent once more. ``copies``: each copy of a field that went out (:class:`Copy`: its
    own call's deadline and number), the one that ends first first; a field not in it went out
    once, at a start, and can land until ``deadline``. A call that sends a field again with the
    value it waits on adds one copy of that field only, and a refusal of that call takes it
    back. Each copy beyond the first can still land after the first is shown, until its own
    deadline, and a copy whose deadline has come is no longer counted (:func:`expire_write`).
    ``groups``: the copy group of each field (:class:`HeadWriteState`), in memory only; a field
    not in it is in group 0.
    ``delivery_id``: the delivery whose calls extend it, in memory only.
    """

    written: Mapping[str, Any]
    baseline: HeadSnapshot
    unconfirmed: frozenset[str]
    sent_at: float
    sent_wall: float
    deadline: float
    kind: str
    unsent_fields: frozenset[str] = frozenset()
    baseline_cleared: frozenset[str] = frozenset()
    from_restart: bool = False
    copies: Mapping[str, tuple[Copy, ...]] = field(default_factory=dict)
    groups: Mapping[str, int] = field(default_factory=dict)
    delivery_id: int | None = None

    def __post_init__(self) -> None:
        if (
            not self.unconfirmed or not self.unconfirmed <= set(self.written)
            or not set(self.written) <= set(WRITE_STATE_FIELDS)
        ):
            raise ValueError(f"a pending write waits on some of its own fields: {self!r}")
        if self.kind not in WRITE_KINDS:
            raise ValueError(f"unknown write kind {self.kind!r}")
        if not all(
            name in self.written and _explicit_copies(copies, self.deadline)
            and all(left <= right for left, right in pairwise(copies))
            and copies[-1].until <= self.deadline
            for name, copies in self.copies.items()
        ):
            raise ValueError(f"a pending write keeps the copies of its own fields: {self!r}")
        if not set(self.groups) <= set(self.written):
            raise ValueError(f"a pending write numbers copy groups of its own fields: {self!r}")

    def field_copies(self, name: str) -> tuple[Copy, ...]:
        """Each copy of this field of the write that can still land, the one that ends first
        first."""
        return self.copies.get(name, (Copy(self.deadline, 0),))

    def copies_of(self, name: str) -> int:
        """How many copies of this field of the write can still land."""
        return len(self.field_copies(name))

    def group_of(self, name: str) -> int:
        """The copy group of this field of the write."""
        return self.groups.get(name, 0)


@dataclass(slots=True)
class CloudWindowState:
    """A cloud or generic head's confirm wait (``cloud.CloudHead``'s window): until
    ``window_until`` a report of a state from before MXZ's last batch is a stale poll, even after
    the integration's own cache showed the batch at once. A start opens one of its own
    (``startup``), in which any report can be stale. In memory only."""

    window_until: float
    confirm_wait: float = 90.0
    startup: bool = True
    # The last batch's (mode, setpoint or None, fan speed or None).
    intent: tuple[str, float | None, str | None] | None = None
    # What the head showed when that batch went out, and every earlier batch since the last
    # confirmation: a report of one of these inside the window is stale.
    older_modes: set[str] = field(default_factory=set)
    older_fans: set[str] = field(default_factory=set)
    older_setpoints: set[float] = field(default_factory=set)
    last_fan: str | None = None
    last_setpoint: float | None = None
    confirmed: bool = False
    confirmed_at: str | None = None

    def pending(self, now: float) -> bool:
        return now < self.window_until

    def stale(
        self, now: float, *, mode: str | None = None, fan: str | None = None,
        setpoint: float | None = None, same: Callable[[float, float], bool] = operator.eq,
    ) -> bool:
        if not self.pending(now):
            return False
        intended = self.intent[1] if self.intent is not None else None
        return (
            self.startup or (mode is not None and mode in self.older_modes)
            or (fan is not None and fan in self.older_fans)
            or (
                setpoint is not None and any(same(setpoint, old) for old in self.older_setpoints)
                and not (intended is not None and same(setpoint, intended))
            )
        )


@dataclass(slots=True)
class HeadWriteState:
    """MXZ's one record of its writes to one head and what the head showed.

    ``confirmed``: what MXZ last saw the head show of each field; never forgotten, and never a
    value only written. ``pending``: at most one write still waiting on its echo. ``preempted``:
    each field's other writes of MXZ's that can still land (displaced by a later one while still
    in flight, or a further copy of the write in flight once its first copy showed), as (value,
    deadline, copy group, call number), oldest first, each sent copy its own entry.
    ``refused``: values of calls the head refused that may still have gone out, and values sent
    while the head already showed its own step for them, as (value, deadline), each once. A report of either before its deadline is MXZ's.
    ``desired_deferred``: a delivery waited for an earlier run still in flight, so the gate
    opening owes it a refresh. ``fan_deferred``: the same for a fan step that waited for an
    earlier speed, which holds back no mode or setpoint.

    A copy group is the copies of one value of one field that went out one after another and
    that no report can tell apart. Every call that sends anything takes the next number
    (``last_group``, in memory). A field it sends with a value of which a copy of MXZ's can
    still land, the write in flight's or a displaced one, adds a copy to that copy's group
    (:func:`_copy_group`); a field it sends anew opens a group with the call's number. So a
    group stays open while any copy of it can land, and a new group of a value opens only once
    none can; the one exception is a start, which restores each field of the write in flight in
    a group of its own beside a group for each value it keeps displaced (:func:`_numbered`), and
    a report takes a value's displaced copies, the older group's first, before the write in
    flight's. A field carried into the next write keeps its group, and a displaced or further
    copy takes it along, so a refusal finds its call's group wherever it is.

    Every copy keeps its own call's deadline and number. A report takes the oldest displaced
    copy of the value, or else the write in flight's copy that ends first. ``taken``: each copy
    a report took, as (copy group, call number), while a copy of that group can still land,
    the newest four of each field (in memory only). A report cannot tell which copy of a group
    it showed, so the refusal of a call whose copy a report took takes another copy of the
    group instead, and the take passes to that copy's call (:func:`refuse_write`).

    The record relies on the head's lock (``delivery.DeliveryQueue``): a call is registered
    (:func:`issue_or_extend_pending`) and sent while it holds the lock, and its refusal
    (:func:`refuse_write`) is handled before the lock is let go. So no other call is registered
    between a call and its refusal, but for one cleanup ``off`` of a retiring coordinator, which
    runs outside the lock and which every later call waits for. Reports, presses, time and a
    restart can come in between.
    """

    confirmed: HeadSnapshot = field(default_factory=HeadSnapshot)
    pending: PendingWrite | None = None
    fan: FanEchoState = field(default_factory=FanEchoState)
    cloud: CloudWindowState | None = None
    preempted: dict[str, list[tuple[Any, float, int, int]]] = field(default_factory=dict)
    refused: dict[str, list[tuple[Any, float]]] = field(default_factory=dict)
    desired_deferred: bool = False
    fan_deferred: bool = False
    last_confirmed_wall: float | None = None
    last_group: int = 0
    taken: dict[str, list[tuple[int, int]]] = field(default_factory=dict)
    offline_park_until: float | None = None

    # Parked copies share the displaced FIFO but never hold back conditioning.
    parked_calls: set[int] = field(default_factory=set)
    # A thermostat request can follow several manual commands or pre-upgrade
    # writes. Those speeds may show before the requested speed.
    before_pick: tuple[str, ...] = ()
    # The fan record at a start can disown a speed still on the wire.
    dropped_fan: tuple[str, float] | None = None
    # Unshown cloud writes outlive their confirm window. A later echo passes them.
    late: dict[str, list[Any]] = field(default_factory=dict)
    # Expiry timers can run before comparison. Keep evidence for the legacy
    # comparator only, so it can identify the same expiry on either path.
    expired_local: dict[str, list[tuple[Any, float]]] = field(default_factory=dict, compare=False)
    # When a local send preserves ``fan.prior`` past an expired command, the unmodified
    # legacy FanEcho still rolls ``prior`` to that expired speed and drops this baseline
    # once the new speed lands. Keep it for reverse-shadow until ``fan`` rolls or rebases.
    preserved_fan_prior: str | None = field(default=None, compare=False)

    def blocks_delivery(self) -> bool:
        """After expiry, does a local delivery still have to wait?"""
        if self.pending is not None and self.pending.kind != "parked_setpoint":
            return True
        return any(
            _active_copy(name, entry, self.parked_calls)
            for name, kept in self.preempted.items() for entry in kept
        )

    def fan_sent(self, token: str, *, shown: str | None = None, fresh: bool | None = None) -> None:
        """Publish the outgoing speed before the service can echo it synchronously."""
        if token == self.fan.last:
            return
        prev_last = self.fan.last
        is_fresh = (self.cloud is None and not self.fan_in_flight()) if fresh is None else fresh
        expired = self.expired_local.get(HEAD_WRITE_FAN, ())
        keep_prior = (
            is_fresh and shown is not None and shown == self.fan.prior and shown != token
            and any(value == prev_last for value, _until in expired)
        )
        self.fan = _fan_wrote(self.fan, token, shown=shown if is_fresh else None, keep_prior=keep_prior)
        if keep_prior:
            self.preserved_fan_prior = self.fan.prior
        else:
            self.preserved_fan_prior = None
            if is_fresh and shown is not None and shown == prev_last:
                self.expired_local.pop(HEAD_WRITE_FAN, None)

    def blocks_fan(self, token: str) -> bool:
        """Only a restored speed can be retried once while it is still on the wire."""
        pending = self.pending
        return self.dropped_fan is not None or (
            pending is not None and HEAD_WRITE_FAN in pending.unconfirmed
            and not (pending.from_restart and token == pending.written[HEAD_WRITE_FAN])
        )

    def fan_evaluated(self) -> None:
        """The first usable fan decision after restart spends the one retry.

        Sending the restored speed already spent it in issue_or_extend_pending.
        A different decision waits even if the head already shows the wanted speed.
        """
        pending = self.pending
        if pending is not None and pending.from_restart and HEAD_WRITE_FAN in pending.unconfirmed:
            self.pending = replace(pending, from_restart=False)
            self.fan_deferred = True

    def fan_in_flight(self) -> bool:
        """Whether a speed of MXZ's that the next one must wait for can still show."""
        return self.dropped_fan is not None or (
            self.pending is not None and HEAD_WRITE_FAN in self.pending.unconfirmed
        )

    def release_fan(self) -> bool:
        """Remove just the fan step when superseded by a gesture or standby release."""
        if self.pending is not None and HEAD_WRITE_FAN in self.pending.written:
            self.pending = _without(self.pending, frozenset({HEAD_WRITE_FAN}))
        return _settle(self)

    def owns(self, name: str, value: Any, grid: Grid) -> bool:
        last = self.confirmed.get(name)
        return (last is not None and _same(name, grid)(value, last)) or _mxz_value(self, name, value, grid)

    def attempted_park(self, now: float) -> None:
        """Only the first report back can show an off attempted while unavailable.

        No copy entered the local head's queue. Leave earlier writes intact.
        """
        self.offline_park_until = _call_deadline(self, now)

    def mode_owed(self) -> bool:
        """Whether a mode write of MXZ's can still land: one in flight or one it displaced."""
        return (
            self.pending is not None and HEAD_WRITE_MODE in self.pending.unconfirmed
        ) or bool(self.preempted.get(HEAD_WRITE_MODE))


@dataclass(frozen=True, slots=True)
class Issued:
    """What one call put in flight (:func:`issue_or_extend_pending`): the fields a refusal takes
    back (:func:`refuse_write`), and whether a plan the gate held back is owed a refresh now.
    ``groups``: the copy group the call's copy of each field went into. ``unsent``: the fields
    a refusal of this call proves never went out. ``call``: the call's number, which each copy
    it sent carries (:class:`Copy`)."""

    fields: Mapping[str, Any]
    refresh: bool = False
    groups: Mapping[str, int] = field(default_factory=dict)
    unsent: frozenset[str] = frozenset()
    call: int = 0


@dataclass(frozen=True, slots=True)
class Expiry:
    """What :func:`expire_write` did: whether the record changed, the write in flight it dropped,
    and whether a plan the gate held back is owed a refresh now."""

    changed: bool
    dropped: PendingWrite | None
    refresh: bool


@dataclass(frozen=True, slots=True)
class ReportClassification:
    """What a head's report is, field by field (``MXZ_ECHO`` ... ``CLOUD_STALE``), for each
    field it shows; whether the write in flight expired before it was read or was confirmed by
    it; whether a plan the gate held back is owed a refresh; whether the record changed."""

    field_actors: Mapping[str, str]
    expired: bool
    confirmed_now: bool
    refresh: bool
    changed: bool


def write_states_of(host: Any) -> defaultdict[str, HeadWriteState]:
    """``host``'s record of each head, by climate entity id, made on first use."""
    states: defaultdict[str, HeadWriteState] | None = getattr(host, "_write_states", None)
    if states is None:
        states = defaultdict(HeadWriteState)
        host._write_states = states
    return states


def _active_copy(name: str, entry: tuple[Any, float, int, int], parked: Collection[int]) -> bool:
    """A displaced stop or cosmetic setpoint can land without holding up the next run."""
    if name == HEAD_WRITE_MODE:
        return entry[0] not in (MODE_OFF, MODE_FAN_ONLY)
    return name != "temperature" or entry[3] not in parked


def _keep(
    entries: dict[str, list[tuple[Any, float, int, int]]], name: str, value: Any, copy: Copy, group: int,
    parked: Collection[int] = (),
) -> None:
    """One more displaced write of this field: a copy, with its group; past ``DISPLACED_KEPT``,
    drop the oldest non-active copy (preferring a duplicate value over the sole copy of another
    displaced value), else the oldest duplicate or oldest entry."""
    kept = entries.setdefault(name, [])
    kept.append((value, copy.until, group, copy.call))
    if len(kept) > DISPLACED_KEPT:
        # A burst of parks must never evict the active copy that holds the gate, and repeated
        # copies of one value must not crowd out the sole copy of another value still on the wire.
        candidates = [i for i, entry in enumerate(kept) if not _active_copy(name, entry, parked)]
        if not candidates:
            candidates = list(range(len(kept)))
        counts = Counter(entry[0] for entry in kept)
        index = next((i for i in candidates if counts[kept[i][0]] > 1), candidates[0])
        kept.pop(index)


def _keep_refused(
    state: HeadWriteState, name: str, value: Any, deadline: float, same: Callable[[Any, Any], bool],
) -> None:
    """A refused value of this field, once, with the latest deadline any refusal of it gave."""
    kept = state.refused.get(name, [])
    latest = max([deadline, *(until for old, until in kept if same(value, old))])
    kept = [(old, until) for old, until in kept if not same(value, old)]
    kept.append((value, latest))
    state.refused[name] = kept[-DISPLACED_KEPT:]


def _take[E: (tuple[Any, float], tuple[Any, float, int, int])](
    entries: dict[str, list[E]], name: str, value: Any, same: Callable[[Any, Any], bool],
) -> E | None:
    """Take the oldest entry of this field that matches ``value``; None if none does."""
    kept = entries.get(name, [])
    index = next((i for i, entry in enumerate(kept) if same(value, entry[0])), None)
    if index is None:
        return None
    entry = kept.pop(index)
    if not kept:
        del entries[name]
    return entry


def _prune[E: (tuple[Any, float], tuple[Any, float, int, int])](entries: dict[str, list[E]], now: float) -> bool:
    """Forget every entry whose deadline has come; whether any was."""
    changed = False
    for name in list(entries):
        kept = [entry for entry in entries[name] if now < entry[1]]
        if len(kept) != len(entries[name]):
            changed = True
            if kept:
                entries[name] = kept
            else:
                del entries[name]
    return changed


def _copies(deadline: float, copies: Mapping[str, tuple[Copy, ...]]) -> dict[str, tuple[Copy, ...]]:
    """Each field's copies as a write that can land until ``deadline`` keeps them
    (``PendingWrite.copies``): sorted, and a start's one copy that ends at ``deadline`` left
    implied. A field with no copy is left out; the caller takes it out of the write."""
    return {
        name: tuple(sorted(kept)) for name, kept in copies.items() if _explicit_copies(kept, deadline)
    }


def _remember_late(state: HeadWriteState, name: str, values: list[Any]) -> None:
    """Cloud writes leave the send gate before the head necessarily shows them."""
    state.late[name] = [*state.late.get(name, ()), *values][-HEAD_WRITES_REMEMBERED:]


def _pass_late(state: HeadWriteState, name: str, value: Any, same: Callable[[Any, Any], bool]) -> bool:
    """A late echo passes the first matching batch and all earlier batches of this field."""
    for index, old in enumerate(state.late.get(name, ())):
        if same(value, old):
            del state.late[name][:index + 1]
            if not state.late[name]:
                del state.late[name]
            return True
    return False


def _expire(state: HeadWriteState, now: float) -> tuple[bool, PendingWrite | None]:
    """Drop the write in flight once its deadline comes, each copy of it whose own deadline has
    come (a field with no copy left leaves it), and every displaced or refused value whose
    deadline has: whether anything changed, and the write dropped. What the head showed
    stays."""
    dropped = None
    pending = state.pending
    if pending is not None and now >= pending.deadline:
        dropped, state.pending = pending, None
    elif pending is not None:
        live = {name: tuple(copy for copy in kept if now < copy.until) for name, kept in pending.copies.items()}
        if live != pending.copies:
            ended = frozenset(name for name, kept in live.items() if not kept) & pending.unconfirmed
            state.pending = _without(replace(pending, copies=_copies(pending.deadline, live)), ended)
            dropped = pending if state.pending is None else None
    if state.cloud is None:
        for name in WRITE_STATE_FIELDS:
            elapsed = [(value, end) for value, end in _kept_writes(state, name, pending) if end <= now]
            if elapsed:
                state.expired_local[name] = [*state.expired_local.get(name, ()), *elapsed][-DISPLACED_KEPT:]
    else:
        for name in HEAD_WRITE_FIELDS:
            expired = [
                entry[0] for entries in (state.preempted, state.refused)
                for entry in entries.get(name, ()) if entry[1] <= now
            ]
            if pending is not None and name in pending.unconfirmed and (
                state.pending is None or name not in state.pending.unconfirmed
            ):
                expired.append(pending.written[name])
            if expired:
                _remember_late(state, name, expired)
    fan_ended = state.dropped_fan is not None and now >= state.dropped_fan[1]
    if fan_ended:
        state.dropped_fan = None
    displaced = _prune(state.preempted, now)
    refused = _prune(state.refused, now)
    forgot = _forget_taken(state)
    return state.pending != pending or displaced or refused or forgot or fan_ended, dropped


def _forget_taken(state: HeadWriteState) -> bool:
    """Forget each copy a report took whose group has no copy left that can land: no refusal
    can take another copy of it. Whether any was. The newest four of a field are kept, which
    never forgets a take whose call can still be refused. Under the head's lock, the only call
    sent while a call is out is one cleanup, and no copy ends before one sent earlier, so a
    report takes a group's copies in the order they went out. Once a call's own copy is taken,
    the only copy of its group that can still land is that cleanup's (with none, its take is
    forgotten anyway). So each newer take that is kept took a copy of another group that was
    displaced by then. Once the call's own copy is taken, at most three of the four displaced
    copies the record keeps of a field are of other groups, and a take is kept only while its
    group has a copy left, so at most two takes newer than the call's own are kept."""
    changed = False
    pending = state.pending
    state.parked_calls.intersection_update(entry[3] for entry in state.preempted.get("temperature", ()))
    for name in list(state.taken):
        live = {group for _value, _until, group, _call in state.preempted.get(name, [])}
        if pending is not None and name in pending.unconfirmed:
            live.add(pending.group_of(name))
        kept = [entry for entry in state.taken[name] if entry[0] in live][-DISPLACED_KEPT:]
        if kept != state.taken[name]:
            changed = True
            if kept:
                state.taken[name] = kept
            else:
                del state.taken[name]
    return changed


def _settle(state: HeadWriteState, dropped: PendingWrite | None = None) -> bool:
    """Replan a lost local command even when no newer request waited behind it.
    The parked setpoint guard handles its own timeout and cloud heads have their own pacing.
    """
    owed = state.cloud is None and dropped is not None and dropped.kind != "parked_setpoint"
    if state.desired_deferred and not state.blocks_delivery():
        state.desired_deferred, owed = False, True
    if state.fan_deferred and not state.fan_in_flight():
        state.fan_deferred, owed = False, True
    return owed


def expire_write(state: HeadWriteState, *, now: float) -> Expiry:
    """The record at ``now``: a write in flight whose deadline came is dropped, and so is each
    displaced or refused value whose deadline came. ``confirmed`` is never forgotten."""
    changed, dropped = _expire(state, now)
    return Expiry(changed, dropped, _settle(state, dropped))


def next_deadline(state: HeadWriteState) -> float | None:
    """When the write in flight or a displaced one next stops being able to land; None for
    neither. A refused value never holds the gate, so it waits for no wakeup."""
    deadlines = [entry[1] for kept in state.preempted.values() for entry in kept]
    if state.dropped_fan is not None:
        deadlines.append(state.dropped_fan[1])
    pending = state.pending
    if pending is not None:
        deadlines.append(pending.deadline)
        deadlines.extend(copy.until for name in pending.unconfirmed for copy in pending.field_copies(name))
    return min(deadlines, default=None)


def _call_deadline(state: HeadWriteState, now: float) -> float:
    """When a call sent now can no longer land: ``ECHO_TIMEOUT`` on a local head; on a cloud or
    generic head, never before its confirm wait ends."""
    deadline = now + ECHO_TIMEOUT
    if state.cloud is not None:
        deadline = max(deadline, now + state.cloud.confirm_wait, state.cloud.window_until)
    return deadline


def _fan_wrote(
    fan: FanEchoState, token: str, *, shown: str | None = None, keep_prior: bool = False,
) -> FanEchoState:
    """The fan memory rolled for a speed MXZ sends (``fan_latch.FanEcho.wrote``'s last two): a
    rewrite of the speed already commanded rolls nothing, and with no memory yet it starts from
    this one. On a fresh local send after the previous command expired unshown, keep ``prior``
    while the head still shows it instead of the expired command."""
    if token == fan.last:
        return fan
    prior = fan.prior if keep_prior and shown is not None and shown == fan.prior and shown != token else fan.last
    return FanEchoState(token, token if prior is None else prior, fan.own_speeds)


def _without(pending: PendingWrite, names: frozenset[str]) -> PendingWrite | None:
    """The write in flight without these fields; None if it waits on nothing else."""
    unconfirmed = pending.unconfirmed - names
    if not unconfirmed:
        return None
    return replace(
        pending, written={name: value for name, value in pending.written.items() if name not in names},
        unconfirmed=unconfirmed, unsent_fields=pending.unsent_fields - names,
        copies={name: kept for name, kept in pending.copies.items() if name not in names},
        groups={name: group for name, group in pending.groups.items() if name not in names},
    )


def _displace_copy(state: HeadWriteState, pending: PendingWrite, name: str, copy: Copy) -> None:
    """Keep one copy of ``pending``'s field in ``preempted``. A restored parked setpoint copy
    carries call 0, so it gets a fresh non-zero call id before entering ``parked_calls`` and
    never collides with restored active copies (also call 0)."""
    if pending.kind == "parked_setpoint" and name == "temperature":
        if copy.call == 0:
            state.last_group += 1
            copy = Copy(copy.until, state.last_group)
        state.parked_calls.add(copy.call)
    _keep(state.preempted, name, pending.written[name], copy, pending.group_of(name), state.parked_calls)


def _displace(state: HeadWriteState, pending: PendingWrite, name: str) -> None:
    """Each copy of this field of the write in flight that went out is a displaced write, with
    its own deadline."""
    for copy in pending.field_copies(name):
        _displace_copy(state, pending, name, copy)


def _copy_group(state: HeadWriteState, name: str, value: Any, grid: Grid, group: int) -> int:
    """The copy group a call's copy of this value of the field goes into, when the write in
    flight does not wait on that value: the group of a displaced copy of the same value that can
    still land (the newest one's), which no report can tell it from; else the call's new
    ``group``."""
    same = _same(name, grid)
    return next((entry[2] for entry in reversed(state.preempted.get(name, [])) if same(value, entry[0])), group)


def _supersede(state: HeadWriteState, pending: PendingWrite, name: str, kind: str) -> None:
    """A replaced cloud target keeps its place in report order without holding the gate."""
    if state.cloud is not None and kind == pending.kind == "cloud_batch":
        _remember_late(state, name, [pending.written[name]])
    else:
        _displace(state, pending, name)


def _sent_again(
    state: HeadWriteState, pending: PendingWrite, changed: Mapping[str, Any], grid: Grid, call: Copy,
) -> PendingWrite:
    """The write in flight with one more call's fields in it, each a copy ``call`` (the call's
    deadline and number, which also opens a group); the write can land until the later of that
    and its own deadline. A field it waits on, sent again with that value, is one more copy of
    that field, in its group; sent with another
    value, its copies are displaced (a fan speed's earlier one stays in the fan memory) and the
    new value goes out once, in its copy group (:func:`_copy_group`). Any other field joins it
    the same way. Every earlier copy keeps its own deadline."""
    written = dict(pending.written)
    copies = {name: pending.field_copies(name) for name in pending.written}
    groups = dict(pending.groups)
    for name, value in changed.items():
        if name in pending.unconfirmed:
            if _same(name, grid)(value, pending.written[name]):
                copies[name] = (*copies[name], call)
                continue
            if name != HEAD_WRITE_FAN:
                _supersede(state, pending, name, pending.kind)
        written[name] = value
        copies[name] = (call,)
        groups[name] = _copy_group(state, name, value, grid, call.call)
    latest = max(pending.deadline, call.until)
    return replace(
        pending, written=written, copies=_copies(latest, copies), groups=groups, deadline=latest,
        unconfirmed=pending.unconfirmed | changed.keys(),
    )


def _refreshes(pending: PendingWrite, changed: Mapping[str, Any], kind: str, grid: Grid) -> bool:
    """Whether a call sends again exactly what the write in flight waits on, so that write goes
    on with a new deadline instead of being displaced: the same fan speed once more after a
    start, or the same mode and setpoints (a park repeated over a stubborn head, a floor run's
    retry). A parked setpoint sent again is a copy of its own, never this."""
    if (
        pending.from_restart and HEAD_WRITE_FAN in pending.unconfirmed
        and dict(changed) == {HEAD_WRITE_FAN: pending.written[HEAD_WRITE_FAN]}
    ):
        return True
    if kind == "parked_setpoint" or HEAD_WRITE_FAN in changed:
        return False
    target = {name: pending.written[name] for name in pending.unconfirmed if name != HEAD_WRITE_FAN}
    return bool(target) and target.keys() == changed.keys() and all(
        _same(name, grid)(changed[name], value) for name, value in target.items()
    )


def issue_or_extend_pending(
    state: HeadWriteState,
    payload: Mapping[str, Any],
    *,
    shown: Mapping[str, Any],
    grid: Grid,
    kind: str,
    now: float,
    now_wall: float,
    delivery_id: int | None = None,
    unsent_fields: frozenset[str] = frozenset(),
    manual: bool = False,
) -> Issued:
    """A call with service data ``payload`` goes to a head that shows ``shown`` (a
    :func:`head_reading`), just before it is sent; returns what it put in flight.

    What the head shows of each field the call writes becomes what MXZ last saw. A field the
    head already shows is no write, unless MXZ still has a write of it that can land. Of the
    rest, a call of the delivery the write in flight belongs to (``delivery_id``) joins it; one
    that sends again exactly what that write waits on (:func:`_refreshes`) goes on in it, with a
    new deadline; either way a field sent again with the value the write waits on is one more
    copy of that field (:func:`_sent_again`). Any other call displaces the write in flight: each
    of its mode and setpoint fields still unconfirmed is kept as a displaced write with its own
    deadline, once per copy of it that went out, and a fan speed still unconfirmed goes on in
    the new write unless the call sends one. On a cloud head, a batch after a batch leaves the
    earlier one's superseded values in report order beyond the confirm wait and its
    still-wanted ones in flight. A field sent with a value of which a displaced copy can still
    land joins that copy's group (:func:`_copy_group`). A fan speed MXZ sends rolls the fan
    memory. The returned :class:`Issued` names every field the call sent, its copy groups, the
    call's number, which each copy it sent carries, and the fields a refusal would prove unsent,
    so a refusal takes back the call's own copy of each field while it can still land, wherever
    its group is kept by then.

    ``manual``: a person's call, whose fan speed is never MXZ's: it takes any fan speed of
    MXZ's out of the write in flight, and the fan memory stays. ``unsent_fields``: fields a
    refusal of this call proves never went out.
    """
    if kind not in WRITE_KINDS:
        raise ValueError(f"unknown write kind {kind!r}")
    _expire(state, now)
    call = {
        _SERVICE_FIELDS.get(key, key): value for key, value in payload.items()
        if _SERVICE_FIELDS.get(key, key) in WRITE_STATE_FIELDS
    }
    refresh = False
    if manual and call.pop(HEAD_WRITE_FAN, None) is not None:
        refresh = state.release_fan()
    pending = state.pending
    owed = pending.unconfirmed if pending is not None else frozenset()
    deadline = _call_deadline(state, now)
    changed: dict[str, Any] = {}
    for name, value in call.items():
        seen = shown.get(name)
        if seen is not None and name != HEAD_WRITE_FAN:
            state.confirmed = state.confirmed.with_value(name, seen)
        same = _same(name, grid)
        if seen is not None and same(seen, value) and name not in owed and name not in state.preempted and name not in state.late:
            if not same(value, seen):
                # A value between the head's steps. It moves nothing, but the head can show it
                # as sent before it shows its step again.
                _keep_refused(state, name, value, deadline, same)
            continue
        changed[name] = value
    if not changed:
        return Issued({}, refresh)
    fan_flying = state.fan_in_flight()
    state.last_group += 1
    sent = Copy(deadline, state.last_group)
    if pending is not None and delivery_id is not None and pending.delivery_id == delivery_id:
        state.pending = replace(
            _sent_again(state, pending, changed, grid, sent),
            unsent_fields=pending.unsent_fields | (unsent_fields & changed.keys()),
            from_restart=pending.from_restart and HEAD_WRITE_FAN not in changed,
        )
    elif pending is not None and _refreshes(pending, changed, kind, grid):
        state.pending = replace(
            _sent_again(state, pending, changed, grid, sent), sent_at=now, sent_wall=now_wall,
            kind=kind, delivery_id=delivery_id,
            from_restart=pending.from_restart and HEAD_WRITE_FAN not in changed,
        )
    else:
        carried: dict[str, Any] = {}
        if pending is not None:
            if state.cloud is not None and kind == pending.kind == "cloud_batch":
                going_on = pending.unconfirmed - changed.keys()
            else:
                going_on = pending.unconfirmed & {HEAD_WRITE_FAN}
            for name in sorted(pending.unconfirmed - going_on - {HEAD_WRITE_FAN}):
                _supersede(state, pending, name, kind)
            carried = {name: pending.written[name] for name in going_on if name not in changed}
        copies = {
            **({name: pending.field_copies(name) for name in carried} if pending is not None else {}),
            **{name: (sent,) for name in changed},
        }
        latest = max(copy.until for kept in copies.values() for copy in kept)
        state.pending = PendingWrite(
            {**carried, **changed}, HeadSnapshot.of(shown), frozenset(carried) | changed.keys(),
            now, now_wall, latest, kind,
            unsent_fields=(unsent_fields & changed.keys()) | (
                pending.unsent_fields & carried.keys() if pending is not None else frozenset()
            ),
            from_restart=pending is not None and pending.from_restart and HEAD_WRITE_FAN in carried,
            copies=_copies(latest, copies),
            groups={
                **({name: pending.group_of(name) for name in carried} if pending is not None else {}),
                **{name: _copy_group(state, name, value, grid, sent.call) for name, value in changed.items()},
            },
            delivery_id=delivery_id,
        )
    if HEAD_WRITE_FAN in changed:
        state.fan_sent(
            changed[HEAD_WRITE_FAN], shown=shown.get(HEAD_WRITE_FAN),
            fresh=state.cloud is None and not fan_flying,
        )
    groups = {name: state.pending.group_of(name) for name in changed}
    return Issued(changed, refresh, groups, unsent_fields & changed.keys(), sent.call)


def refuse_write(state: HeadWriteState, issued: Issued, grid: Grid, *, now: float) -> bool:
    """The head refused the call that put ``issued`` in flight, and says so at ``now``. The
    record is first brought to ``now`` (:func:`expire_write`). For each field the call sent,
    one copy of the copy group it went into (``issued.groups``) is taken back, wherever that
    group is by now: the write in flight while it still waits on the field, and a displaced
    write (``preempted``) once a later call displaced it or a report showed an earlier copy.

    The copy taken is the call's own (``issued.call``). If a report took that copy (``taken``),
    the copy that showed was another one of the group, so the group's copy that ends first is
    taken instead (the write in flight's on a tie), the report's take passes to that copy's
    call, and every other copy stays MXZ's until its own deadline. If neither, the call's copy
    ended with its own deadline unshown, or an earlier refusal took it, and nothing is taken:
    every copy left in the group is another call's. A field of the write in flight with no copy
    left leaves it (and no longer holds the gate).

    A field the call never sent (``issued.unsent``) leaves no trace. Any other may still have
    gone out: a report of it is MXZ's until the copy's deadline (``refused``), unless any write
    of MXZ's of the field shows or a person's change of it is adopted first: a refused value
    counts no copy. Returns whether a plan the gate held back is owed a refresh now."""
    _expire(state, now)
    pending = state.pending
    left: dict[str, tuple[Copy, ...]] = {}
    for name, group in sorted(issued.groups.items()):
        kept = state.preempted.get(name, [])
        flying = (
            pending.field_copies(name)
            if pending is not None and name in pending.unconfirmed and pending.group_of(name) == group else ()
        )
        # (deadline, 0 for the write in flight's or 1 for a displaced one, call, place in preempted)
        copies = [(copy.until, 0, copy.call, -1) for copy in flying] + [
            (until, 1, call, i) for i, (_value, until, of, call) in enumerate(kept) if of == group
        ]
        own = [copy for copy in copies if copy[2] == issued.call]
        taken = state.taken.get(name, [])
        if own:
            until, displaced, call, index = min(own)
        elif (group, issued.call) in taken and copies:
            until, displaced, call, index = min(copies)
            # The copy that showed was another: the one taken in this one's stead.
            taken[taken.index((group, issued.call))] = (group, call)
        else:
            continue
        if displaced or pending is None:
            value = kept.pop(index)[0]
            if not kept:
                del state.preempted[name]
        else:
            value = pending.written[name]
            rest = list(flying)
            rest.remove(Copy(until, call))
            left[name] = tuple(rest)
        if name not in issued.unsent:
            _keep_refused(state, name, value, until, _same(name, grid))
    if pending is not None and left:
        state.pending = _without(
            replace(pending, copies=_copies(pending.deadline, {**pending.copies, **left})),
            frozenset(name for name, kept in left.items() if not kept),
        )
    _forget_taken(state)
    return _settle(state)


def _fan_actor(state: HeadWriteState, value: str, owed: set[str], *, moved: bool) -> str:
    """What a report of this fan speed is: MXZ's write in flight or a refused one landing (only
    a speed the report ``moved`` to shows a write landing), the last speed MXZ commanded, the
    one before it, a first speed with no fan memory, or a person's pick. A speed dropped at a
    start still clears its gate when it lands, then leaves ownership to the fan memory."""
    pending = state.pending
    if (
        moved and pending is not None and HEAD_WRITE_FAN in pending.unconfirmed
        and pending.written[HEAD_WRITE_FAN] == value
    ):
        owed.discard(HEAD_WRITE_FAN)
        state.refused.pop(HEAD_WRITE_FAN, None)
        if state.preserved_fan_prior is None:
            state.expired_local.pop(HEAD_WRITE_FAN, None)
        return MXZ_ECHO
    if moved and state.dropped_fan is not None and value == state.dropped_fan[0]:
        state.dropped_fan = None
    if moved and _take(state.refused, HEAD_WRITE_FAN, value, operator.eq) is not None:
        state.refused.pop(HEAD_WRITE_FAN, None)
        return MXZ_ECHO
    if value == state.fan.last:
        return MXZ_ECHO
    if value == state.fan.prior or value in state.before_pick:
        return STALE_BASELINE
    return FAN_SEED if state.fan.last is None else EXTERNAL


def classify_report(
    state: HeadWriteState,
    reading: Mapping[str, Any],
    *,
    previous: Mapping[str, Any] | None = None,
    grid: Grid,
    now: float,
    now_wall: float,
) -> ReportClassification:
    """What a head's report showing ``reading`` (:func:`head_reading`) is, field by field.
    ``previous``: what the head showed at its last report that showed anything (an unavailable
    head shows nothing, so a head coming back is compared with what it showed before it went);
    None: not known, so every field moved.

    The record is first brought to ``now`` (:func:`expire_write`), so a report at a write's
    deadline reads as if that write had never been sent. A report of an unavailable head reads
    as nothing and forgets nothing. For each field the head shows, in order: a write MXZ
    displaced, the write in flight (a field it still waits on), a value the head refused, then
    what MXZ last saw it show (with a write in flight, the value before it as well); anything
    else is a person's. Only a field the report moved shows a write landing: one it did not
    move shows nothing new, so it takes no copy of a write that can still land. One it moved
    takes a copy that explains it even when it moved back to what MXZ last saw, so a refused
    value whose own packet lands there ends.

    A write of MXZ's that lands becomes what MXZ last saw; a person's change never does here:
    the adopt hold commits it (:func:`mark_pressed`). The write in flight is confirmed once
    every field it waits on is shown; a field shown is no longer in flight, and each further
    copy of that field that went out stays MXZ's as a displaced write until its deadline. A
    refused value counts no copy: any write of MXZ's the field shows ends every refused value
    of it. Inside a cloud head's confirm wait, a report of an older
    state is stale whatever it was otherwise, unless it is a write of MXZ's landing.
    """
    changed, dropped = _expire(state, now)
    actors: dict[str, str] = {}
    if reading.get(HEAD_WRITE_MODE) is None:
        return ReportClassification(actors, dropped is not None, False, _settle(state, dropped), changed)
    offline_park = state.offline_park_until is not None and now < state.offline_park_until
    state.offline_park_until = None
    pending = state.pending
    owed = set(pending.unconfirmed) if pending is not None else set()
    confirmed = state.confirmed
    for name in WRITE_STATE_FIELDS:
        value = reading.get(name)
        if value is None:
            continue
        moved = previous is None or previous.get(name) != value
        if name == HEAD_WRITE_FAN:
            dropped_fan = state.dropped_fan
            refused = HEAD_WRITE_FAN in state.refused
            actors[name] = _fan_actor(state, value, owed, moved=moved)
            changed = changed or dropped_fan != state.dropped_fan or refused != (HEAD_WRITE_FAN in state.refused)
            continue
        same = _same(name, grid)
        last = confirmed.get(name)
        before = pending.baseline.get(name) if pending is not None else None
        late = moved and _pass_late(state, name, value, same)
        if late:
            actor = MXZ_ECHO
        elif moved and (entry := _take(state.preempted, name, value, same)) is not None:
            actor = MXZ_ECHO
            state.taken.setdefault(name, []).append((entry[2], entry[3]))
        elif (
            moved and pending is not None and name in pending.unconfirmed
            and same(value, pending.written[name])
        ):
            actor = MXZ_ECHO
            owed.discard(name)
            first, *rest = pending.field_copies(name)
            state.taken.setdefault(name, []).append((pending.group_of(name), first.call))
            for copy in rest:
                _displace_copy(state, pending, name, copy)
        elif (
            (moved and _take(state.refused, name, value, same) is not None)
            or (offline_park and name == HEAD_WRITE_MODE and value == MODE_OFF)
        ):
            actor = MXZ_ECHO
        elif pending is None and last is not None and same(value, last):
            actor = NO_CHANGE
        elif pending is not None and (
            (
                name in pending.unconfirmed and name not in pending.baseline_cleared
                and before is not None and same(value, before)
            )
            or (last is not None and same(value, last))
        ):
            actor = STALE_BASELINE
        else:
            actor = EXTERNAL
        if actor == MXZ_ECHO:
            changed = True
            state.refused.pop(name, None)
            if not late:
                state.late.pop(name, None)
            state.expired_local.pop(name, None)
            confirmed = confirmed.with_value(name, value)
        actors[name] = actor
    state.confirmed = confirmed
    confirmed_now = False
    if pending is not None and owed != pending.unconfirmed:
        changed = True
        if owed:
            state.pending = replace(pending, unconfirmed=frozenset(owed))
        else:
            state.pending = None
            state.last_confirmed_wall = now_wall
            confirmed_now = True
    _forget_taken(state)
    window = state.cloud
    if window is not None and now < window.window_until:
        for name, actor in actors.items():
            if actor != MXZ_ECHO and window.stale(
                now, mode=reading[name] if name == HEAD_WRITE_MODE else None,
                fan=reading[name] if name == HEAD_WRITE_FAN else None,
                setpoint=reading[name] if name == "temperature" else None, same=grid.already_at,
            ):
                actors[name] = CLOUD_STALE
    return ReportClassification(actors, dropped is not None, confirmed_now, _settle(state, dropped), changed)


# Why the legacy ledgers and the record read a field of a report differently (compare_shadow).
# The legacy ledgers send a lagging head several writes and keep each; the record keeps one in
# flight and the ones it displaced, so two in flight can be read apart.
SHADOW_MULTI_WRITE = "expected_multi_write_shadow"
# A local head's write past ECHO_TIMEOUT: the record drops it, the legacy ledger times only an
# ESPHome head's setpoint and keeps the rest until a report passes them, so it still holds that
# write (LegacyVerdict.holds).
SHADOW_LOCAL_EXPIRY = "expected_local_expiry_shadow"
# A cloud or generic head's batch the head shows only after the record's deadline for it (its
# confirm wait, or ECHO_TIMEOUT if longer): the record drops it, the legacy write memory keeps
# a cloud head's write until a report passes it, so it still holds that write.
# Named apart from a local head's expiry: the approved plan expects that one and not this, so
# the cutover has to decide it.
SHADOW_CLOUD_EXPIRY = "expected_cloud_expiry_shadow"
# One of the two keeps something of the field and the other nothing, or a cloud head's legacy
# confirm window is not the record's: a legacy ledger was written or cleared without a call to
# the head (a test's setup). Every call, batch, refusal and confirmation reaches both.
SHADOW_DIRECT_MUTATION = "expected_direct_mutation_shadow"
SHADOW_UNEXPECTED = "unexpected_shadow_mismatch"


@dataclass(frozen=True, slots=True)
class LegacyVerdict:
    """What the legacy ledgers say of one field of a head's report, read before the report
    passes them: whether they take it for a person's change (a value no write of MXZ's, and no
    stale cloud poll, explains), how many writes of MXZ's of the field they still wait on,
    whether they keep anything of the field at all, and whether they hold a write of MXZ's of
    the value reported (:func:`write_is_held`), not only that value as what the head last
    showed."""

    person: bool
    waiting: int = 0
    known: bool = True
    holds: bool = False


@dataclass(frozen=True, slots=True)
class ShadowMismatch:
    """A field of a report the legacy ledgers and the record read differently: its value,
    whether the legacy ledgers took it for a person's, what the record took it for
    (:func:`classify_report`), and why the two differ (``SHADOW_*``)."""

    field: str
    value: Any
    legacy_person: bool
    actor: str
    tag: str


def _kept_writes(state: HeadWriteState, name: str, pending: PendingWrite | None) -> list[tuple[Any, float]]:
    """Each value of this field of a write of MXZ's the record keeps, with when it can no longer
    land, whether or not that time has come: the write in flight (each copy), the displaced
    ones and the refused ones."""
    kept = [(entry[0], entry[1]) for entries in (state.preempted, state.refused) for entry in entries.get(name, ())]
    if name == HEAD_WRITE_MODE and state.offline_park_until is not None:
        kept.append((MODE_OFF, state.offline_park_until))
    if name == HEAD_WRITE_FAN and state.dropped_fan is not None:
        kept.append(state.dropped_fan)
    if pending is not None and name in pending.unconfirmed:
        kept.extend((pending.written[name], copy.until) for copy in pending.field_copies(name))
    return kept


def _in_flight(state: HeadWriteState, name: str, now: float) -> int:
    """How many copies of MXZ's writes of this field can still land at ``now``: the write in
    flight's and the displaced ones. A refused call counts no copy, as in the legacy ledgers."""
    pending = state.pending
    copies = [copy.until for copy in pending.field_copies(name)] if (
        pending is not None and name in pending.unconfirmed
    ) else []
    copies.extend(entry[1] for entry in state.preempted.get(name, ()))
    return sum(1 for until in copies if now < until)


def _shadow_tag(
    state: HeadWriteState, name: str, value: Any, legacy: LegacyVerdict, grid: Grid, now: float,
    window: CloudWindowState | None,
) -> str:
    """Why the two read this field differently, from the record before the report, the legacy
    verdict and the legacy confirm window: a test's direct write of a legacy ledger, a local
    or a cloud head's write of the value reported that the record let expire and the legacy
    ledger still holds, more than one write of the field that can still land, on either side,
    or none of these."""
    kept = _kept_writes(state, name, state.pending) + state.expired_local.get(name, [])
    known = bool(kept) or bool(state.late.get(name)) or (
        state.fan.last is not None if name == HEAD_WRITE_FAN else state.confirmed.get(name) is not None
    )
    if legacy.known != known or window != state.cloud:
        return SHADOW_DIRECT_MUTATION
    same = _same(name, grid)
    if legacy.holds and any(same(value, kept_value) and now >= until for kept_value, until in kept):
        return SHADOW_LOCAL_EXPIRY if state.cloud is None else SHADOW_CLOUD_EXPIRY
    if (
        state.cloud is None and name == HEAD_WRITE_FAN and legacy.person
        and state.preserved_fan_prior is not None and value == state.preserved_fan_prior
        and value == state.fan.prior
        and any(now >= until for _kept_value, until in state.expired_local.get(HEAD_WRITE_FAN, ()))
    ):
        return SHADOW_LOCAL_EXPIRY
    pending = state.pending
    landed_behind = (
        pending is not None and name in pending.unconfirmed and name != HEAD_WRITE_FAN
        and any(now < copy.until for copy in pending.field_copies(name))
        and name not in pending.baseline_cleared
        and (before := pending.baseline.get(name)) is not None
        and (last := state.confirmed.get(name)) is not None and not same(before, last)
    )
    if legacy.waiting >= 2 or _in_flight(state, name, now) >= 2 or landed_behind:
        return SHADOW_MULTI_WRITE
    return SHADOW_UNEXPECTED


def compare_shadow(
    state: HeadWriteState,
    reading: Mapping[str, Any],
    legacy: Mapping[str, LegacyVerdict],
    *,
    previous: Mapping[str, Any] | None = None,
    grid: Grid,
    now: float,
    now_wall: float,
    window: CloudWindowState | None = None,
    classification: ReportClassification | None = None,
) -> tuple[ReportClassification, tuple[ShadowMismatch, ...]]:
    """A head's report read by the record (:func:`classify_report`, which moves the record as it
    always does) and compared, field by field, with what the legacy ledgers read (``legacy``,
    for the fields they read). A field the record takes for a person's change (``EXTERNAL``)
    and the legacy ledgers do not, or the other way round, is a :class:`ShadowMismatch`, with
    the reason read off the record as it stood before the report. A field the head does not
    show is not compared. ``window``: a cloud or generic head's legacy confirm window, as the
    record keeps one (None for a local head)."""
    compared = [name for name in legacy if reading.get(name) is not None]
    before = state
    if classification is None:
        before = deepcopy(state) if compared else state
        classification = classify_report(state, reading, previous=previous, grid=grid, now=now, now_wall=now_wall)
    mismatches = []
    for name in compared:
        actor = classification.field_actors.get(name)
        verdict = legacy[name]
        if actor is not None and (actor == EXTERNAL) != verdict.person:
            tag = _shadow_tag(before, name, reading[name], verdict, grid, now, window)
            mismatches.append(ShadowMismatch(name, reading[name], verdict.person, actor, tag))
    return classification, tuple(mismatches)


# A shadow step that raised (shadow_step): counted with the mismatches, by head.
SHADOW_ERROR = "shadow_error"
SHADOW_LOGGER = logging.getLogger(f"{__name__}.shadow")


def shadow_tally_of(host: Any) -> defaultdict[str, Counter[str]]:
    """``host``'s count of each head's shadow mismatches by reason (``SHADOW_*``) and of its
    shadow steps that raised (``SHADOW_ERROR``), by climate entity id, made on first use."""
    tally: defaultdict[str, Counter[str]] | None = getattr(host, "_shadow_tally", None)
    if tally is None:
        tally = defaultdict(Counter)
        host._shadow_tally = tally
    return tally


def shadow_mismatch(host: Any, climate_id: str, mismatch: ShadowMismatch) -> None:
    """Count a report field the record read apart from the legacy ledgers, and log it at debug
    level with the mismatch attached (``mxz_shadow``)."""
    shadow_tally_of(host)[climate_id][mismatch.tag] += 1
    SHADOW_LOGGER.debug(
        "MXZ: %s reported %s %r: the write record reads %s, the legacy ledgers %s (%s)",
        climate_id, mismatch.field, mismatch.value, mismatch.actor,
        "a person's change" if mismatch.legacy_person else "no person's change", mismatch.tag,
        extra={"mxz_shadow": mismatch, "mxz_climate_id": climate_id},
    )


@contextmanager
def shadow_step(host: Any, climate_id: str, step: str) -> Iterator[None]:
    """Count and log a failure of the legacy comparison without stopping the live call."""
    try:
        yield
    except Exception:
        shadow_tally_of(host)[climate_id][SHADOW_ERROR] += 1
        SHADOW_LOGGER.debug(
            "MXZ: legacy comparison step %s raised for %s", step, climate_id,
            exc_info=True, extra={"mxz_shadow_error": step, "mxz_climate_id": climate_id},
        )


def _mxz_value(state: HeadWriteState, name: str, value: Any, grid: Grid) -> bool:
    """Whether a write of MXZ's that can still land explains this value of the field."""
    same = _same(name, grid)
    pending = state.pending
    return (
        (pending is not None and name in pending.unconfirmed and same(value, pending.written[name]))
        or any(same(value, old) for old in state.late.get(name, ()))
        or any(same(value, entry[0]) for kept in (state.preempted, state.refused) for entry in kept.get(name, ()))
    )


def mark_pressed(
    state: HeadWriteState, fields: Collection[str], reading: Mapping[str, Any], grid: Grid,
) -> bool:
    """A person's change of these fields that the adopt hold took (``planner.AdoptEnd.seen``),
    while the head shows ``reading``. Each field's value becomes what MXZ last saw, where MXZ
    keeps anything of that field (a field it never wrote or saw stays unknown), unless a write
    of MXZ's that can still land explains it. A refused value of the field is forgotten, and a
    write still in flight no longer takes its old value of the field as the head not there
    yet. Returns whether the record changed."""
    changed = False
    for name in fields:
        value = reading.get(name)
        if name not in HEAD_WRITE_FIELDS or value is None or _mxz_value(state, name, value, grid):
            continue
        pending = state.pending
        remembered = (
            state.confirmed.get(name) is not None or name in state.preempted or name in state.refused
            or name in state.late or (pending is not None and name in pending.written)
        )
        if remembered and state.confirmed.get(name) != value:
            state.confirmed = state.confirmed.with_value(name, value)
            changed = True
        if state.refused.pop(name, None) is not None:
            changed = True
        state.expired_local.pop(name, None)
        if pending is not None and name not in pending.baseline_cleared:
            state.pending = replace(pending, baseline_cleared=pending.baseline_cleared | {name})
            changed = True
    return changed


def reconcile_startup(
    state: HeadWriteState, reading: Mapping[str, Any], grid: Grid, *, held: bool,
    auto: str | None = None,
) -> bool:
    """A start's look at a head showing ``reading``, with the record restored. Each mode and
    setpoint of the write in flight the head already shows landed while Home Assistant was down,
    unless something else explains it (what the head showed before, or another write of MXZ's
    of that value): it is confirmed, and each further copy of it that went out stays MXZ's as a
    displaced write until the write's deadline. Its fan speed goes on only while the fan record
    (``held``, and the fan memory's last speed, which it restored) says it is still MXZ's to
    wait on; shown, it is confirmed, and the fan memory stays. A value the head shows that the write does not explain
    changes nothing. A fan speed the fan record does not own leaves the write as
    :func:`_without` takes a field out, with its copies and copy group. Returns whether the
    record changed."""
    pending = state.pending
    if pending is None:
        return False
    shown: list[str] = []
    for name in sorted(pending.unconfirmed - {HEAD_WRITE_FAN}):
        value = reading.get(name)
        same = _same(name, grid)
        if value is None or not same(value, pending.written[name]):
            continue
        last = state.confirmed.get(name)
        if (last is not None and same(value, last)) or any(
            same(value, old) for old in state.late.get(name, ())
        ) or any(
            same(value, entry[0]) for kept in (state.preempted, state.refused) for entry in kept.get(name, ())
        ):
            continue
        shown.append(name)
    dropped: frozenset[str] = frozenset()
    if HEAD_WRITE_FAN in pending.unconfirmed:
        fan = pending.written[HEAD_WRITE_FAN]
        if held or (state.fan.last != fan and (auto is None or fan != auto)):
            dropped = frozenset({HEAD_WRITE_FAN})
            if reading.get(HEAD_WRITE_FAN) != fan:
                state.dropped_fan = (fan, max(copy.until for copy in pending.field_copies(HEAD_WRITE_FAN)))
        elif reading.get(HEAD_WRITE_FAN) == fan:
            shown.append(HEAD_WRITE_FAN)
    if not shown and not dropped:
        return False
    owed = pending.unconfirmed - dropped - set(shown)
    rest = _without(pending, dropped) if owed else None
    state.pending = replace(rest, unconfirmed=owed) if rest is not None else None
    for name in shown:
        if name == HEAD_WRITE_FAN:
            continue
        state.confirmed = state.confirmed.with_value(name, reading[name])
        for copy in pending.field_copies(name)[1:]:
            _displace_copy(state, pending, name, copy)
    return True


def cloud_batch_sent(
    window: CloudWindowState, now: float, intent: tuple[str, float | None, str | None],
    shown: Mapping[str, Any],
) -> None:
    """A cloud head's batch went out while it showed ``shown`` (:func:`head_reading`): a new
    confirm wait, and the states the batch supersedes (``cloud.CloudHead.sent``). A batch with no
    fan supersedes no fan: the fan the head shows then, and the last one MXZ sent even if
    unconfirmed, is the one it should keep showing. The same for a batch with no setpoint."""
    if window.confirmed:
        window.older_modes.clear()
        window.older_fans.clear()
        window.older_setpoints.clear()
        window.last_fan = None
        window.last_setpoint = None
    elif window.intent is not None:
        window.older_modes.add(window.intent[0])
    shown_mode = shown.get(HEAD_WRITE_MODE)
    if shown_mode is not None:
        window.older_modes.add(shown_mode)
    window.older_modes.discard(intent[0])
    mode, setpoint, fan = intent
    if fan is not None:
        window.older_fans.update(f for f in (window.last_fan, shown.get(HEAD_WRITE_FAN)) if f is not None)
        window.older_fans.discard(fan)
        window.last_fan = fan
    if setpoint is not None:
        window.older_setpoints.update(
            v for v in (window.last_setpoint, shown.get("temperature")) if v is not None
        )
        window.older_setpoints.discard(setpoint)
        window.last_setpoint = setpoint
    window.intent = (mode, setpoint, fan)
    window.window_until = now + window.confirm_wait
    window.startup = False
    window.confirmed = False


# The record a store keeps --------------------------------------------------------------------


class _NotARecord(ValueError):
    """A stored record of a head's writes that is not one."""


def write_state_record(state: HeadWriteState) -> dict[str, Any]:
    """What a store keeps of a head's record: what it showed, and the writes that can still
    land. Deadlines, the fan memory (the fan record keeps it) and a cloud head's confirm wait
    (a start opens its own) are not kept."""
    record: dict[str, Any] = {
        "v": WRITE_STATE_VERSION,
        "confirmed": {name: state.confirmed.get(name) for name in HEAD_WRITE_FIELDS},
    }
    if state.last_confirmed_wall is not None:
        record["confirmed_wall"] = state.last_confirmed_wall
    pending = state.pending
    if pending is not None:
        saved: dict[str, Any] = {
            "written": dict(pending.written),
            "baseline": {
                name: pending.baseline.get(name) for name in HEAD_WRITE_FIELDS
                if pending.baseline.get(name) is not None
            },
            "unconfirmed": sorted(pending.unconfirmed),
            "sent_wall": pending.sent_wall,
            "kind": pending.kind,
        }
        if pending.unsent_fields:
            saved["unsent_fields"] = sorted(pending.unsent_fields)
        if pending.baseline_cleared:
            saved["baseline_cleared"] = sorted(pending.baseline_cleared)
        copies = {name: len(kept) for name, kept in pending.copies.items() if len(kept) > 1}
        if copies:
            saved["copies"] = copies
        record["pending"] = saved
    for key, entries in (("preempted", state.preempted), ("refused", state.refused)):
        if entries:
            record[key] = {name: [entry[0] for entry in kept] for name, kept in entries.items()}
    parked = [
        i for i, entry in enumerate(state.preempted.get("temperature", ()))
        if state.parked_calls and entry[3] in state.parked_calls
    ]
    if parked:
        record["parked"] = parked
    if state.dropped_fan is not None:
        record["dropped_fan"] = state.dropped_fan[0]
    if state.expired_local:
        record["expired"] = {name: [value for value, _ in kept] for name, kept in state.expired_local.items()}
    if state.late:
        record["late"] = {name: list(values) for name, values in state.late.items()}
    return record


def _value(name: str, value: Any) -> Any:
    """A stored value of this field, or :class:`_NotARecord`."""
    good = finite_number(value) if name in HEAD_WRITE_FIELDS[1:] else isinstance(value, str)
    if not good:
        raise _NotARecord(name)
    return value


def _names(data: Any, allowed: Collection[str]) -> frozenset[str]:
    if not isinstance(data, list) or not all(isinstance(name, str) and name in allowed for name in data):
        raise _NotARecord("names")
    return frozenset(data)


def _snapshot(data: Any) -> HeadSnapshot:
    if not isinstance(data, dict):
        raise _NotARecord("snapshot")
    return HeadSnapshot(*(
        None if data.get(name) is None else _value(name, data[name]) for name in HEAD_WRITE_FIELDS
    ))


def _pending(data: Any, now: float, deadline: float) -> PendingWrite:
    if not isinstance(data, dict) or not isinstance(data.get("written"), dict) or not data["written"]:
        raise _NotARecord("pending")
    written = {name: _value(name, value) for name, value in data["written"].items()}
    if not set(written) <= set(WRITE_STATE_FIELDS) or data.get("kind") not in WRITE_KINDS:
        raise _NotARecord("pending")
    if not finite_number(data.get("sent_wall")):
        raise _NotARecord("sent_wall")
    copies = data.get("copies", {})
    if not isinstance(copies, dict) or not all(type(count) is int for count in copies.values()):
        raise _NotARecord("copies")
    try:
        return PendingWrite(
            written, _snapshot(data.get("baseline", {})), _names(data.get("unconfirmed"), written),
            now, data["sent_wall"], deadline, data["kind"],
            unsent_fields=_names(data.get("unsent_fields", []), WRITE_STATE_FIELDS),
            baseline_cleared=_names(data.get("baseline_cleared", []), HEAD_WRITE_FIELDS),
            from_restart=True, copies={name: (Copy(deadline, 0),) * count for name, count in copies.items()},
        )
    except ValueError as err:
        raise _NotARecord("pending") from err


def _values(data: Any, allowed: Collection[str], limit: int = DISPLACED_KEPT) -> dict[str, list[Any]]:
    if not isinstance(data, dict):
        raise _NotARecord("entries")
    entries: dict[str, list[Any]] = {}
    for name, values in data.items():
        if name not in allowed or not isinstance(values, list):
            raise _NotARecord(name)
        if values:
            entries[name] = [_value(name, value) for value in values[-limit:]]
    return entries


def _numbered(state: HeadWriteState) -> HeadWriteState:
    """A record a start restored or built, with its copy groups numbered (1, 2, ...): each field
    of the write in flight is a group of its own, and so is each value of a field the start
    keeps displaced, so a group holds one value. A call of this run that sends one of those
    values again adds to its group (:func:`_sent_again`, :func:`_copy_group`)."""
    state.last_group = 0
    if state.pending is not None:
        names = sorted(state.pending.written)
        state.pending = replace(state.pending, groups={name: number for number, name in enumerate(names, 1)})
        state.last_group = len(names)
    for name, kept in sorted(state.preempted.items()):
        groups: dict[Any, int] = {}
        for value, *_rest in kept:
            if value not in groups:
                state.last_group += 1
                groups[value] = state.last_group
        state.preempted[name] = [(value, until, groups[value], call) for value, until, _group, call in kept]
    return state


def write_state_restored(
    record: Any, *, now: float, deadline: float, same_unit: bool = True,
) -> HeadWriteState | None:
    """The record a store kept (:func:`write_state_record`), restored at a start at ``now``;
    None if it is not one. Every write it keeps can land until ``deadline`` (the start's own
    echo wait), and the one in flight may send its fan speed once more (``from_restart``).
    Saved in the other temperature unit (``same_unit`` false), it keeps only a fan speed in
    flight: its modes and setpoints are another unit's."""
    try:
        if not isinstance(record, dict) or record.get("v") != WRITE_STATE_VERSION:
            raise _NotARecord("version")
        confirmed = _snapshot(record.get("confirmed"))
        late = _values(record.get("late", {}), HEAD_WRITE_FIELDS, HEAD_WRITES_REMEMBERED)
        expired = _values(record.get("expired", {}), WRITE_STATE_FIELDS)
        speed = _value(HEAD_WRITE_FAN, record["dropped_fan"]) if "dropped_fan" in record else None
        parked = record.get("parked", [])
        if not isinstance(parked, list) or not all(type(index) is int for index in parked):
            raise _NotARecord("parked")
        wall = record.get("confirmed_wall")
        if wall is not None and not finite_number(wall):
            raise _NotARecord("confirmed_wall")
        pending = _pending(record["pending"], now, deadline) if "pending" in record else None
        preempted = {
            name: [(value, deadline, 0, 0) for value in values]
            for name, values in _values(record.get("preempted", {}), HEAD_WRITE_FIELDS).items()
        }
        refused = {
            name: [(value, deadline) for value in values]
            for name, values in _values(record.get("refused", {}), WRITE_STATE_FIELDS).items()
        }
    except _NotARecord:
        return None
    if not same_unit:
        confirmed = HeadSnapshot()
        preempted = {}
        refused = {name: kept for name, kept in refused.items() if name == HEAD_WRITE_FAN}
        if pending is not None:
            fan_only = _without(pending, frozenset(HEAD_WRITE_FIELDS))
            pending = None if fan_only is None else replace(fan_only, baseline=HeadSnapshot())
    state = _numbered(HeadWriteState(
        confirmed=confirmed, pending=pending, preempted=preempted, refused=refused, last_confirmed_wall=wall,
        dropped_fan=None if speed is None else (speed, deadline), late=late if same_unit else {},
        expired_local={name: [(value, now) for value in values] for name, values in expired.items()} if same_unit else {},
    ))
    for i, (value, until, group, _) in enumerate(preempted.get("temperature", ())):
        if i in parked:
            state.last_group += 1
            state.parked_calls.add(state.last_group)
            preempted["temperature"][i] = value, until, group, state.last_group
    return state


def write_state_from_legacy(
    records: Mapping[str, Any],
    *,
    now: float,
    now_wall: float,
    deadline: float,
    unsent_fields: frozenset[str] = frozenset(),
    fan: FanEchoState | None = None,
    fan_behind: bool = False,
) -> HeadWriteState:
    """A head's record built from what a store kept before it (each field's ``HeadWriteMemory``
    record, by field), at a start at ``now``. The value the head showed first in a record (none
    behind a blank entry) is what MXZ last saw. Every copy the record still counts is a write
    that can still land until ``deadline``: the last one in flight, the ones before it
    displaced. A value with no copy left after the first is a refused one. A record that is
    not one is skipped. ``fan``: the fan memory the fan record restored; ``fan_behind``: that
    record kept older speeds, so the head was still behind its last one, which is in flight
    (:func:`reconcile_startup` then reads it against the fan record and the head)."""
    state = HeadWriteState(fan=fan if fan is not None else FanEchoState())
    written: dict[str, Any] = {}
    for name in HEAD_WRITE_FIELDS:
        record = records.get(name)
        if not isinstance(record, list) or HeadWriteMemory.restored(len(record), record) is None:
            continue
        blank = record[0][0] is None
        entries = record[1:] if blank else record
        shown = None if blank else entries[0][0]
        if shown is not None:
            state.confirmed = state.confirmed.with_value(name, shown)
        flying = [value for value, copies in entries for _copy in range(copies)]
        if flying:
            written[name] = flying[-1]
            for value in flying[:-1]:
                _keep(state.preempted, name, value, Copy(deadline, 0), 0)
        for value, copies in entries[1:]:
            if not copies and value != shown and value not in flying:
                _keep_refused(state, name, value, deadline, operator.eq)
    if fan_behind and state.fan.last is not None:
        written[HEAD_WRITE_FAN] = state.fan.last
    if written:
        state.pending = PendingWrite(
            written, state.confirmed, frozenset(written), now, now_wall, deadline, "delivery",
            unsent_fields=unsent_fields & written.keys(), from_restart=True,
        )
    return _numbered(state)
