"""Hypothesis properties of the one-write record (head_writes.HeadWriteState), on the real core.

No Home Assistant: a model head with a wire of packets in send order, a model driver that keeps
the record's send gate (one active write in flight; stops, floor runs and parked setpoints go out
at once; a plan's mode and setpoint, then its fan speed, as two calls of one delivery; a fan
speed restored at a start sent once more), people who press values the driver never writes and
values it does, lost packets, refused calls (refused at once, or after other steps while the
call was out), time, and restarts through the record a store would keep
and a fan record that keeps the fan memory, holds the fan, or was saved before MXZ's last speed
went out. The driver keeps the head's lock as ``delivery.DeliveryQueue`` does (``_locked``):
while a call is out, no other call is registered but one cleanup off of a retiring coordinator,
and while that cleanup is out, none at all. Between a call and its refusal there are only
reports, landings, presses, time, a stop and that cleanup. The record relies on this.
The oracles are the model's own facts (which packet landed and when it was sent, what a person
pressed, what the head ever showed), never a second copy of the core's rules:

* a packet MXZ sent that lands within ECHO_TIMEOUT of being sent is never read as a person's
  (OwnWriteNeverAdopted), with these costs. A call that may have gone out though the head
  refused it counts no copy, so once any write of MXZ's of the field shows (and is read as
  MXZ's) or a person's change of it is adopted after the refusal, it can read as a person's
  (RefusedLeavesNoCopy, RefusedPressIsAPerson). A report is matched by value, so a value that
  reads as MXZ's uses up a copy whether or not it was that copy landing. A packet that landed
  unprotected (refused, or after its deadline) or that the head refused after it landed may
  have stood in for a later write of the same value, whose own echo then can read as a
  person's. A person's press of a value MXZ has on the wire that reads as MXZ's needs no
  refusal, loss or expiry: each landing of that value after it takes the next copy along, so
  one landing of that value can read as a person's, even of a packet sent after the press and
  never refused. Each such press excuses one landing, until no packet of that value is on the
  wire (``World.pressed_as_mxz``);
* a value a person pressed is always read as a person's, or as a first fan reading while MXZ
  has never written the fan (RefusedPressIsAPerson, GivenUpPressIsAPerson: such a value can be
  nothing of MXZ's);
* a person's press of a mode or setpoint MXZ also writes reads as MXZ's echo only while a copy
  of MXZ's of that value can still land: sent and not yet shown, or refused with no write of the
  field shown as MXZ's and no press adopted since the refusal, and MXZ sent or started within
  ECHO_TIMEOUT (a refused call and a field sent once more count no further copy than went out);
* what MXZ saw a head show is never forgotten, and is always something the head showed
  (ShownValueNeverForgotten, UnshownWriteNotKeptAsShown);
* a person's change is never taken before the adopt hold commits it (HoldBlocksWrite's part in
  the record: an ``external`` report changes nothing).

The model driver keeps the plan's gate (an active write waits while a write other than a parked
setpoint is in flight and before its deadline; a fan speed also waits while one is in flight),
but this file does not claim the wire depth that gate is for: the driver arrives with the
cutover (one-write PR 4), and the plan's gate, which counts only ``pending``, lets a second
active write out while a displaced one can still land (after a parked setpoint sent over it, or
a refused stop that displaced it). Stated bound: the record keeps the newest four displaced
writes of a field (``head_writes.DISPLACED_KEPT``), so the model driver sends nothing while five
of its calls sent within their echo wait are not yet shown: on the wire, still out and not yet
refused, out at a stop while the start's echo wait runs (the write the start restored still
counts that call's copy), or lost while its own echo wait runs (the record cannot tell a lost
call from one in flight, so it counts that copy until its deadline).
A start whose fan record holds the fan or was saved before MXZ's last speed went out drops the
fan speed from the write it restored, and the fan record owns the fan speeds sent before that
start: the model claims nothing of how they read when they land (with the fan held, the plan's
gate no longer waits on the dropped speed, so a refused fan call and another after it can roll
the fan memory past it; PR 4's gap). Integration-level
properties (the real driver, the adopt hold's timer, the fan hold) come with the cutover, as the
plan's PR 4 says.

Seeded from each test's name: for a wider search, MXZ_PROPERTY_EXAMPLES=2000 MXZ_PROPERTY_RANDOM=1.
"""

from __future__ import annotations

import itertools
import os
from dataclasses import dataclass, field
from typing import Any

from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st

from custom_components.mxz_coordinator.grid import Grid
from custom_components.mxz_coordinator.head_writes import (
    DISPLACED_KEPT,
    EXTERNAL,
    FAN_SEED,
    HEAD_WRITE_FIELDS,
    MXZ_ECHO,
    FanEchoState,
    HeadWriteState,
    Issued,
    PendingWrite,
    classify_report,
    expire_write,
    issue_or_extend_pending,
    mark_pressed,
    reconcile_startup,
    refuse_write,
    write_state_record,
    write_state_restored,
)
from custom_components.mxz_coordinator.parked_setpoint import ECHO_TIMEOUT
from tests.clocks import time_approx

EXAMPLES = int(os.environ.get("MXZ_PROPERTY_EXAMPLES", "0"))
PURE = settings(
    max_examples=EXAMPLES or 300, deadline=None, database=None,
    derandomize=not os.environ.get("MXZ_PROPERTY_RANDOM"),
    suppress_health_check=[HealthCheck.too_slow],
)
GRID = Grid(system_unit="°F", target_step=1.0, clamp_min=59.0, clamp_max=88.0)
WALL = 1_800_000_000.0
FIELDS = ("hvac_mode", "temperature", "fan")
# What MXZ writes. A person presses only values outside these, each one new.
MXZ_SETPOINTS = (66.0, 68.0, 70.0, 72.0)
MXZ_FANS = ("auto", "low", "high")
ACTIVE_MODES = ("cool", "heat")
STOP_MODES = ("off", "fan_only")
PERSON_MODES = ("dry", "heat_cool", "auto")
# The values a person can press that MXZ also writes, by field.
WRITTEN = {"hvac_mode": (*ACTIVE_MODES, *STOP_MODES), "temperature": MXZ_SETPOINTS}
WIRE_KEPT = DISPLACED_KEPT + 1
ACTIVE_KINDS = ("plan", "fan")
# A retiring coordinator's cleanup call (``DeliveryQueue.async_send_cleanup``): an off, sent
# outside the head's lock.
CLEANUP = "cleanup"
# A call the head refuses after other steps: its refusal comes with a ``refuse`` step.
LATER = "later"
Refuse = bool | str


@dataclass
class Packet:
    sent: float
    values: dict[str, Any]
    kind: str  # the model's: plan, fan, stop, floor, parked
    # When the head refused the call (``World.events``), or None while it has not.
    refused_at: int | None = None
    # Fields whose landing moved the head: that copy showed. A copy that landed on a value the
    # head already showed is not one the head can be seen to have used.
    shown: set[str] = field(default_factory=set)
    # A start's fan record was saved before MXZ's last speed went out: from then on the fan
    # record, not the one-write record, says whose this packet's fan speed is.
    fan_disowned: bool = False

    @property
    def refused(self) -> bool:
        return self.refused_at is not None


@dataclass
class World:
    esphome: bool
    state: HeadWriteState = field(default_factory=lambda: HeadWriteState(fan=FanEchoState()))
    now: float = 0.0
    shown: dict[str, Any] = field(default_factory=lambda: {"hvac_mode": "off", "temperature": 64.0, "fan": "medium"})
    wire: list[Packet] = field(default_factory=list)
    ever_shown: dict[str, set[Any]] = field(default_factory=lambda: {f: set() for f in FIELDS})
    fan_written: bool = False
    # The fan memory and ``fan_written`` as they were before MXZ's last fan call: what a fan
    # record saved before that speed went out holds.
    fan_before: tuple[FanEchoState, bool] = field(default_factory=lambda: (FanEchoState(), False))
    # Passes and refusals in the order they happened: a pass and a refusal at the same moment
    # are still one before the other.
    events: itertools.count[int] = field(default_factory=itertools.count)
    # When (``events``) a write of MXZ's last showed in each field, or a person's change of it was
    # adopted.
    passed: dict[str, int] = field(default_factory=dict)
    # (sent, field, value) of each packet that landed refused or after its deadline.
    unprotected: list[tuple[float, str, Any]] = field(default_factory=list)
    # What the head showed at its last report: the next report's ``previous``.
    reported: dict[str, Any] | None = None
    fresh: itertools.count[int] = field(default_factory=lambda: itertools.count(1))
    calls: int = 0
    # Every call MXZ made, whether it went out, was lost or was refused (a refused call that
    # never went out is still one the record cannot tell from one that did, except an ESPHome
    # setpoint, which is left out of it).
    sent: list[Packet] = field(default_factory=list)
    # When MXZ last sent a call or Home Assistant last started: no write of MXZ's can still land
    # ECHO_TIMEOUT after the later of the two (a repeat extends a write's wait, and a start gives
    # every write it restores its own).
    last_sent: float = 0.0
    last_start: float = 0.0
    # For each (field, value), the presses of it that read as MXZ's while a packet of MXZ's of
    # that value was on the wire. Each used up a copy that a landing of that value would have
    # taken, so each later landing takes the next copy along, and one landing of the value, even
    # of a packet sent after the press, can find none left and read as a person's. Each press
    # excuses one such landing, and is dropped once no packet of the value is on the wire.
    pressed_as_mxz: dict[tuple[str, Any], int] = field(default_factory=dict)
    # Calls still out that the head will refuse, oldest first, with what each put in flight: a
    # report can be handled before the refusal comes back.
    out: list[tuple[Packet, Issued]] = field(default_factory=list)
    # Calls that were still out, and not on the wire, at a stop (``_restart``).
    stopped: list[Packet] = field(default_factory=list)
    # Packets the head dropped (``lose``).
    lost: list[Packet] = field(default_factory=list)

    def __post_init__(self) -> None:
        for name, value in self.shown.items():
            self.ever_shown[name].add(value)
        self.reported = self.reading()

    def reading(self) -> dict[str, Any]:
        return {**self.shown, "target_temp_low": None, "target_temp_high": None}


def _check(world: World) -> None:
    """The invariants that hold between any two steps."""
    state = world.state
    for name in HEAD_WRITE_FIELDS:
        value = getattr(state.confirmed, name)
        if value is not None:
            assert value in world.ever_shown.get(name, set()), (name, value)
    for kept in (state.preempted, state.refused):
        assert all(0 < len(entries) <= DISPLACED_KEPT for entries in kept.values())
    assert state.fan.last is None or state.fan.last in MXZ_FANS


def _report(world: World, moved: dict[str, Any]) -> dict[str, str]:
    before = world.state.confirmed
    seen = classify_report(
        world.state, world.reading(), previous=world.reported, grid=GRID, now=world.now, now_wall=WALL + world.now,
    )
    world.reported = world.reading()
    for name, actor in seen.field_actors.items():
        if actor == EXTERNAL and name in HEAD_WRITE_FIELDS:
            assert getattr(world.state.confirmed, name) == getattr(before, name), name
    for name, value in world.shown.items():
        if value is not None:
            world.ever_shown[name].add(value)
    return {name: seen.field_actors.get(name, "") for name in moved}


def _gate_open(world: World) -> bool:
    """The driver's send gate for an active delivery: nothing of MXZ's but a parked setpoint
    is still in flight (a write past its deadline no longer counts)."""
    pending = world.state.pending
    return pending is None or pending.kind == "parked_setpoint" or world.now >= pending.deadline


def _held(world: World, kind: str, values: dict[str, Any]) -> bool:
    """Whether the driver's gate holds an active call back (and owes the plan a refresh). A fan
    speed restored in flight at a start may go out once more (the plan's Rule 2b)."""
    if kind not in ACTIVE_KINDS:
        return False
    pending = world.state.pending
    if (
        kind == "fan" and pending is not None and pending.from_restart and "fan" in pending.unconfirmed
        and pending.written["fan"] == values.get("fan")
    ):
        return False
    fan_in_flight = (
        "fan" in values and pending is not None and "fan" in pending.unconfirmed and world.now < pending.deadline
    )
    if not _gate_open(world) or fan_in_flight:
        world.state.desired_deferred = True
        return True
    return False


def _locked(world: World, kind: str) -> bool:
    """Whether the head's lock (``delivery.DeliveryQueue``) keeps a call from being registered
    now. Every ordinary call holds the lock from before it is registered until it returns or
    is refused, and waits for a cleanup call still out; a cleanup call runs outside the lock,
    one at a time. A coordinator wakes a head only by a call that holds the lock, and parks it
    with one cleanup when it retires, so only a coordinator that woke the head before a call
    took the lock can send a cleanup while that call is out. So between a call and its refusal
    only reports, landings, presses, time, a stop and one cleanup off can happen: a cleanup is
    held back while a call still out was registered before a cleanup (or is one)."""
    if kind == CLEANUP:
        return any(_cleanups_since(world, packet) for packet, _issued in world.out)
    return bool(world.out)


def _cleanups_since(world: World, packet: Packet) -> int:
    """How many cleanup calls MXZ made from ``packet``'s on, ``packet`` included."""
    later = itertools.dropwhile(lambda sent: sent is not packet, world.sent)
    return sum(sent.kind == CLEANUP for sent in later)


def _call(
    world: World, kind: str, payload: dict[str, Any], *, delivery: int, refuse: Refuse, went_out: bool,
) -> None:
    """One call of a delivery goes to the head: put on the wire, or refused, at once or after
    other steps (``later``) while it may already be on the wire."""
    assert not _locked(world, kind), (kind, payload, world.out)
    unsent = frozenset({"temperature"}) if world.esphome else frozenset()
    if "fan" in payload:
        world.fan_before = (world.state.fan, world.fan_written)
    service = {("fan_mode" if name == "fan" else name): value for name, value in payload.items()}
    issued = issue_or_extend_pending(
        world.state, service, shown=world.reading(), grid=GRID,
        kind={"floor": "floor_safety", "parked": "parked_setpoint", CLEANUP: "vane_kick"}.get(kind, "delivery"),
        now=world.now, now_wall=WALL + world.now, delivery_id=delivery, unsent_fields=unsent,
    )
    world.last_sent = world.now
    if "fan" in payload:
        world.fan_written = True
    packet = Packet(world.now, payload, kind)
    world.sent.append(packet)
    if not refuse:
        world.wire.append(packet)
        return
    world.out.append((packet, issued))
    # An ESPHome head raises before it sends a setpoint, so none of that call went out; any other
    # may have sent it.
    if went_out and not (world.esphome and "temperature" in payload):
        world.wire.append(packet)
    if refuse != LATER:
        _refuse(world, len(world.out) - 1)


def _refuse(world: World, index: int) -> None:
    """The head refuses a call still out. An ESPHome setpoint it refused never went out (the
    record keeps no trace of it). A copy of it that already showed is one the record cannot tell
    from another copy of that value: a later copy's own landing can then read as a person's."""
    if not world.out:
        return
    packet, issued = world.out.pop(index % len(world.out))
    refuse_write(world.state, issued, GRID, now=world.now)
    packet.refused_at = next(world.events)
    if world.esphome:
        packet.values = {name: value for name, value in packet.values.items() if name != "temperature"}
    world.unprotected.extend((packet.sent, name, packet.values[name]) for name in packet.shown)


def _depth(world: World) -> int:
    """How many of MXZ's calls the record may still count a copy of, each once: the packets on
    the wire, each call still out (the record counts its copy until the refusal comes back),
    each call that was out at a stop while the last start's echo wait runs (the restored write
    counts its copy, and no refusal comes back), and each lost packet not refused while its own
    echo wait runs (the record cannot tell it from one still in flight)."""
    stopped = world.stopped if world.now < world.last_start + ECHO_TIMEOUT else []
    lost = [packet for packet in world.lost if not packet.refused and world.now < packet.sent + ECHO_TIMEOUT]
    return len({id(packet) for packet in (*world.wire, *(packet for packet, _issued in world.out), *stopped, *lost)})


def _send(world: World, kind: str, values: dict[str, Any], *, refuse: Refuse, went_out: bool) -> None:
    payload = {name: value for name, value in values.items() if world.shown.get(name) != value}
    if not payload or _locked(world, kind) or _depth(world) >= WIRE_KEPT or _held(world, kind, payload):
        return
    world.calls += 1
    _call(world, kind, payload, delivery=world.calls, refuse=refuse, went_out=went_out)


def _deliver(
    world: World, mode: str, setpoint: float, fan: str, calls: tuple[tuple[Refuse, bool], tuple[Refuse, bool]],
) -> None:
    """A plan delivery of two calls on a head that takes them apart: the mode and setpoint,
    then the fan speed, both of one delivery (``_async_apply`` and then ``FanHold.async_apply``).
    The second waits for the first under the head's lock, so a first call still out ends the
    delivery (the head refuses it, and a refused call ends its delivery)."""
    payloads = [
        {name: value for name, value in values.items() if world.shown.get(name) != value}
        for values in ({"hvac_mode": mode, "temperature": setpoint}, {"fan": fan})
    ]
    if (
        not any(payloads) or _locked(world, "plan") or _depth(world) + 2 > WIRE_KEPT
        or _held(world, "plan", {"fan": fan})
    ):
        return
    world.calls += 1
    for payload, (refuse, went_out) in zip(payloads, calls, strict=True):
        if payload:
            _call(world, "plan", payload, delivery=world.calls, refuse=refuse, went_out=went_out)
            if refuse == LATER:
                return


def _land(world: World) -> None:
    if not world.wire:
        return
    packet = world.wire.pop(0)
    moved = {name: value for name, value in packet.values.items() if world.shown[name] != value}
    world.shown.update(packet.values)
    packet.shown.update(moved)
    actors = _report(world, moved)
    protected = world.now < packet.sent + ECHO_TIMEOUT
    for name, value in moved.items():
        stood_in = any(
            seen == name and old == value and sent <= packet.sent for sent, seen, old in world.unprotected
        )
        no_copy = packet.refused_at is not None and world.passed.get(name, -1) > packet.refused_at
        disowned = name == "fan" and packet.fan_disowned
        if protected and not stood_in and not no_copy and not disowned and actors[name] == EXTERNAL:
            pressed = world.pressed_as_mxz.get((name, value), 0)
            assert pressed, (name, packet, world.state)
            world.pressed_as_mxz[(name, value)] = pressed - 1
        if packet.refused or not protected:
            world.unprotected.append((packet.sent, name, value))
        # Read as a person's, the landing is a change the record saw no write of MXZ's in (it
        # waits for the adopt hold), so it ends no refused value of the field.
        if actors[name] == MXZ_ECHO:
            _pass(world, name)


def _press(world: World, name: str, adopt: bool) -> None:
    number = next(world.fresh)
    value = {
        "hvac_mode": PERSON_MODES[number % len(PERSON_MODES)] + f"_{number}",
        "temperature": 80.0 + number,
        "fan": f"speed_{number}",
    }[name]
    world.shown[name] = value
    actors = _report(world, {name: value})
    expected = {EXTERNAL} if name != "fan" or world.fan_written else {EXTERNAL, FAN_SEED}
    assert actors[name] in expected, (name, value, actors, world.state)
    if adopt and name != "fan":
        mark_pressed(world.state, (name,), world.reading(), GRID)
        _pass(world, name)


def _pass(world: World, name: str) -> None:
    """A write of MXZ's of this field showed and was read as MXZ's, or a person's change of it
    was adopted."""
    world.passed[name] = next(world.events)


def _can_still_land(world: World, name: str, value: Any) -> bool:
    """Whether a copy of MXZ's of this value can still land, by the model's own facts: a call
    that sent it has not shown it, and, if the head refused that call, no write of MXZ's of the
    field has shown and no person's change of it was adopted since the refusal (a refused call
    counts no copy); and MXZ sent or started within ECHO_TIMEOUT (a bound that is never shorter
    than the record's own deadline for any copy)."""
    if world.now >= max(world.last_sent, world.last_start) + ECHO_TIMEOUT:
        return False
    return any(
        packet.values.get(name) == value and name not in packet.shown
        and not (packet.refused_at is not None and world.passed.get(name, -1) > packet.refused_at)
        for packet in world.sent
    )


def _press_written(world: World, name: str, value: Any, adopt: bool) -> None:
    """A person presses a value MXZ also writes. It is MXZ's echo only while a copy of MXZ's of
    that value can still land (reports are matched by value): once every copy that went out has
    shown, it is the person's (or the head back at what MXZ last saw, or at the baseline of the
    write in flight, which the adopt hold then sorts out)."""
    if world.shown[name] == value:
        return
    world.shown[name] = value
    actor = _report(world, {name: value})[name]
    if actor == MXZ_ECHO:
        assert _can_still_land(world, name, value), (name, value, world.state)
        if any(packet.values.get(name) == value for packet in world.wire):
            world.pressed_as_mxz[(name, value)] = world.pressed_as_mxz.get((name, value), 0) + 1
        _pass(world, name)
    elif actor == EXTERNAL and adopt:
        mark_pressed(world.state, (name,), world.reading(), GRID)
        _pass(world, name)


def _restart(world: World, fan_record: str) -> None:
    """HA stops and starts: the record a store keeps, the fan record a start restores, and a
    start's look at the head. The packets on the wire still land; a call still out ends with the
    stop, unrefused (the record a start restores cannot tell it went out from one that did).

    The fan record (``FAN_RECORDS``) keeps the run's fan memory (``kept``), keeps it with a
    person holding the fan (``held``), or is one saved before MXZ's last speed went out
    (``forgot``). In the last two a start takes the fan speed out of the write it restored (the
    plan's section 2.5), and the fan record owns every speed MXZ sent before that stop: the
    model claims nothing of how one reads when it lands. A record that forgot cannot prove a
    later speed was MXZ's; with the fan held, nothing waits on the dropped speed any more, so a
    refused fan call and another after it roll the fan memory past it (the plan's gap that
    PR 4's gate closes).

    A call still out at the stop is one the restored write still counts until the start's echo
    wait ends: it stays toward the bound (``_depth``)."""
    fan = world.state.fan
    if fan_record == "forgot":
        fan, world.fan_written = world.fan_before
    if fan_record != "kept":
        for packet in world.sent:
            packet.fan_disowned = packet.fan_disowned or "fan" in packet.values
    restored = write_state_restored(
        write_state_record(world.state), now=world.now, deadline=world.now + ECHO_TIMEOUT,
    )
    assert restored is not None
    restored.fan = fan
    reconcile_startup(restored, world.reading(), GRID, held=fan_record == "held")
    world.state = restored
    # A start restores every copy its record keeps with its own echo wait: a call that was out
    # at an earlier stop still counts while this start's wait runs.
    world.stopped = [
        *(packet for packet in world.stopped if world.now < world.last_start + ECHO_TIMEOUT),
        *(packet for packet, _issued in world.out if all(packet is not sent for sent in world.wire)),
    ]
    world.last_start = world.now
    world.out.clear()


# What the fan record a start restores says (``_restart``).
FAN_RECORDS = st.sampled_from(("kept", "held", "forgot"))
# Whether the head refuses a call: no, at once, or after other steps (``later``).
REFUSALS = st.sampled_from((False, True, LATER))
STEPS = st.one_of(
    st.tuples(st.just("plan"), st.sampled_from(ACTIVE_MODES), st.sampled_from(MXZ_SETPOINTS),
              REFUSALS, st.booleans()),
    st.tuples(st.just("fan"), st.sampled_from(MXZ_FANS), REFUSALS, st.booleans()),
    st.tuples(st.just("stop"), st.sampled_from(STOP_MODES), REFUSALS, st.booleans()),
    st.tuples(st.just("floor"), st.sampled_from(MXZ_SETPOINTS[:2]), REFUSALS, st.booleans()),
    st.tuples(st.just("parked"), st.sampled_from(MXZ_SETPOINTS), REFUSALS, st.booleans()),
    st.tuples(st.just(CLEANUP), REFUSALS, st.booleans()),
    st.tuples(st.just("refuse"), st.integers(0, 3)),
    st.tuples(st.just("land")),
    st.tuples(st.just("lose"), st.integers(0, WIRE_KEPT - 1)),
    st.tuples(st.just("press"), st.sampled_from(FIELDS), st.booleans()),
    st.tuples(st.just("press_written"), st.sampled_from(tuple(WRITTEN)), st.integers(0, 3), st.booleans()),
    st.tuples(
        st.just("deliver"), st.sampled_from(ACTIVE_MODES), st.sampled_from(MXZ_SETPOINTS), st.sampled_from(MXZ_FANS),
        st.tuples(REFUSALS, st.booleans()), st.tuples(REFUSALS, st.booleans()),
    ),
    st.tuples(st.just("wait"), st.sampled_from((0.5, 5.0, 20.0, 45.0, 61.0))),
    st.tuples(st.just("expire")),
    st.tuples(st.just("blank")),
    st.tuples(st.just("restart"), FAN_RECORDS),
)


def _kept_until_now(world: World, old: PendingWrite | None) -> None:
    """The write in flight after a report that showed nothing, when its own deadline has not come:
    each field still waits with exactly the copies of it whose own deadline has not come, and a
    field with none has left it. Nothing else changed."""
    pending = world.state.pending
    if old is None:
        assert pending is None
        return
    live = {name: tuple(copy for copy in old.field_copies(name) if world.now < copy.until) for name in old.unconfirmed}
    waiting = {name for name, copies in live.items() if copies}
    assert pending is not None and pending.unconfirmed == waiting, (old, pending)
    assert all(pending.field_copies(name) == live[name] for name in waiting), (old, pending)
    assert all(pending.written[name] == old.written[name] for name in pending.written), (old, pending)
    assert (pending.baseline, pending.kind, pending.sent_at) == (old.baseline, old.kind, time_approx(old.sent_at))


def _run(world: World, steps: list[tuple[Any, ...]]) -> None:
    for step in steps:
        match step:
            case ("plan", mode, setpoint, refuse, went_out):
                _send(world, "plan", {"hvac_mode": mode, "temperature": setpoint}, refuse=refuse, went_out=went_out)
            case ("fan", token, refuse, went_out):
                _send(world, "fan", {"fan": token}, refuse=refuse, went_out=went_out)
            case ("stop", mode, refuse, went_out):
                _send(world, "stop", {"hvac_mode": mode}, refuse=refuse, went_out=went_out)
            case ("floor", setpoint, refuse, went_out):
                _send(world, "floor", {"hvac_mode": "heat", "temperature": setpoint}, refuse=refuse, went_out=went_out)
            case ("parked", setpoint, refuse, went_out):
                _send(world, "parked", {"temperature": setpoint}, refuse=refuse, went_out=went_out)
            case ("cleanup", refuse, went_out):
                _send(world, CLEANUP, {"hvac_mode": "off"}, refuse=refuse, went_out=went_out)
            case ("deliver", mode, setpoint, token, first, second):
                _deliver(world, mode, setpoint, token, (first, second))
            case ("refuse", index):
                _refuse(world, index)
            case ("land",):
                _land(world)
            case ("lose", index):
                # The head drops any packet still on the wire, not only the oldest.
                if world.wire:
                    world.lost.append(world.wire.pop(index % len(world.wire)))
            case ("press", name, adopt):
                _press(world, name, adopt)
            case ("press_written", name, index, adopt):
                _press_written(world, name, WRITTEN[name][index], adopt)
            case ("wait", seconds):
                world.now += seconds
            case ("expire",):
                expire_write(world.state, now=world.now)
            case ("blank",):
                # The head drops out and comes back: nothing it showed or MXZ sent that can still
                # land is forgotten. Its next report is compared with what it showed before it went.
                before = (world.state.confirmed, world.state.pending, world.state.fan)
                blank = {name: None for name in (*HEAD_WRITE_FIELDS, "fan")}
                seen = classify_report(
                    world.state, blank, previous=world.reported, grid=GRID, now=world.now, now_wall=WALL + world.now,
                )
                assert not seen.field_actors
                assert (world.state.confirmed, world.state.fan) == before[::2]
                if not seen.expired:
                    _kept_until_now(world, before[1])
            case ("restart", fan_record):
                _restart(world, fan_record)
        _forget_presses(world)
        _check(world)


def _forget_presses(world: World) -> None:
    """A press read as MXZ's excuses a landing of its value only while a packet of MXZ's of that
    value is on the wire: once none is, the record's copies of it are no fewer than the packets
    of it that can still land, and a packet sent later brings its own copy."""
    on_wire = {(name, value) for packet in world.wire for name, value in packet.values.items()}
    world.pressed_as_mxz = {
        key: count for key, count in world.pressed_as_mxz.items() if count and key in on_wire
    }


# A floor run's target sent again and refused on an ESPHome head: only one heat went out, so
# once it shows, a person's heat after an adopted off is the person's.
REFUSED_REPEAT = [
    ("floor", 66.0, False, True), ("floor", 66.0, True, False), ("land",),
    ("press_written", "hvac_mode", 2, True), ("press_written", "hvac_mode", 1, False),
]
# The same, but the first heat shows while the repeat's call is still out, and only then does the
# head refuse it: the repeat's copy is taken back from wherever the echo left it.
REFUSED_REPEAT_AFTER_ITS_ECHO = [
    ("floor", 66.0, False, True), ("floor", 66.0, LATER, False), ("land",), ("refuse", 0),
    ("press_written", "hvac_mode", 2, True), ("press_written", "hvac_mode", 1, False),
]
# A delivery's cool 68 never goes out, and the head refuses its call only after the write's echo
# wait has ended. The head's lock holds the new write of cool 68 back until that refusal (the
# record's side of a new write sent over such a call is pinned in the unit tests).
REFUSED_AFTER_ITS_WRITE_EXPIRED = [
    ("deliver", "cool", 68.0, "auto", (LATER, False), (False, False)), ("land",), ("wait", 61.0),
    ("plan", "cool", 68.0, False, False), ("refuse", 0), ("plan", "cool", 66.0, False, False),
    ("press", "temperature", True), ("land",),
]
# A refused 68 that went out anyway lands after a person's adopted press, and reads as a
# person's change (it counts no copy). The record sees no write of MXZ's show in that, so a
# refused 66 that may have gone out is still MXZ's when a person presses 66.
REFUSED_LANDING_READ_AS_A_PERSONS = [
    ("plan", "cool", 66.0, False, False), ("land",), ("plan", "cool", 68.0, True, True),
    ("press", "temperature", True), ("floor", 66.0, True, False), ("land",),
    ("press_written", "temperature", 0, False),
]
# A delivery of cool 72 and auto, a restart with it all in flight, and the fan alone sent once
# more (Rule 2b): one 72 ever went out, so once it shows, a person's 72 later is the person's.
FAN_REPEAT_AFTER_A_START = [
    ("deliver", "cool", 72.0, "auto", (False, True), (False, True)), ("restart", "kept"),
    ("fan", "auto", False, True), ("land",),
    ("press_written", "temperature", 0, True), ("press_written", "temperature", 3, False),
]
# The same delivery with a fan record at the start that holds the fan, or that was saved before
# auto went out: the start drops auto and waits on cool and 72, which are still MXZ's when they
# land.
FAN_HELD_AT_A_START = [
    ("deliver", "cool", 72.0, "auto", (False, True), (False, True)), ("restart", "held"), ("land",), ("land",),
]
FAN_FORGOTTEN_AT_A_START = [
    ("deliver", "cool", 72.0, "auto", (False, True), (False, True)), ("restart", "forgot"), ("land",), ("land",),
    ("press", "fan", False),
]
# A fan speed in flight at a start that holds the fan, and two more speeds after it: the start
# dropped high, a refused low and then auto roll the fan memory past it, and high lands. The
# fan record owns it from the start on.
FAN_SPEEDS_AFTER_A_HELD_START = [
    ("fan", "high", False, False), ("restart", "held"),
    ("deliver", "cool", 66.0, "low", (False, False), (True, False)),
    ("stop", "fan_only", True, False), ("fan", "auto", False, False), ("land",),
]
# Four calls on the wire and a fifth still out at a stop: the record a start restores still
# counts the fifth's copy, so the driver holds the stop back while the start's echo wait runs (a
# fifth displaced setpoint would drop the 68 still on the wire), and the 68 lands as MXZ's.
A_CALL_OUT_AT_A_STOP = [
    ("parked", 68.0, False, False), ("plan", "cool", 66.0, False, False), ("floor", 66.0, False, False),
    ("parked", 66.0, False, False), ("plan", "cool", 66.0, LATER, False), ("restart", "kept"),
    ("stop", "fan_only", False, False), ("land",),
]
# An ESPHome head: a floor run's heat 66 is still out. The head's lock holds a stop and a second
# floor run back until its call raises; the 66 never went out, so a person's 66 is the person's.
A_REFUSED_SETPOINT_WHOSE_COPY_A_REPORT_TOOK = [
    ("floor", 66.0, LATER, False), ("stop", "fan_only", LATER, False), ("floor", 66.0, False, False), ("land",),
    ("refuse", 0), ("press", "temperature", False), ("press_written", "temperature", 0, False),
]
# A plan's heat 66 is still out. The head's lock holds a floor run's heat 68 back until the head
# refuses the plan's call; once a person's cool is adopted, a person's heat is the person's.
A_REFUSED_CALL_WHOSE_COPY_A_REPORT_TOOK = [
    ("plan", "heat", 66.0, LATER, False), ("floor", 68.0, False, False), ("refuse", 0),
    ("press_written", "hvac_mode", 0, True), ("press_written", "hvac_mode", 1, False),
]

# Five parked setpoints go out and the head drops the newest. The record cannot tell a lost call
# from one in flight, so it still counts that copy: a sixth setpoint would make a fifth
# displaced one and drop the 68 still on the wire, which then lands as a person's. The lost call
# counts toward the bound until its echo wait ends.
A_NEWER_PACKET_LOST = [
    ("parked", 68.0, False, False), ("parked", 66.0, False, False), ("parked", 70.0, False, False),
    ("parked", 72.0, False, False), ("parked", 66.0, False, False), ("lose", 4), ("parked", 70.0, False, False),
    ("land",),
]

# Review 5's two sequences: each sends further calls while the first is out, which the head's
# lock holds back. They failed while the model let them out (the record then had to follow a
# chain of reports that each took another call's copy).
CALLS_WHILE_A_SETPOINT_IS_OUT = [
    ("floor", 66.0, LATER, False), ("stop", "fan_only", False, False), ("floor", 66.0, False, False), ("land",),
    ("land",), ("parked", 70.0, False, False), ("land",), ("parked", 66.0, False, False), ("land",), ("refuse", 0),
    ("press", "temperature", False), ("press_written", "temperature", 0, False),
]
CALLS_WHILE_A_MODE_IS_OUT = [
    ("plan", "heat", 66.0, LATER, False), ("stop", "fan_only", False, False), ("floor", 68.0, False, False),
    ("land",), ("land",), ("stop", "off", False, False), ("land",), ("floor", 68.0, False, False), ("land",),
    ("refuse", 0), ("press_written", "hvac_mode", 0, True), ("press_written", "hvac_mode", 1, False),
]
# A head left in fan_only: a floor run's heat 66 goes out and its call is still out when a
# retiring coordinator's cleanup off displaces it. Both land, and only then is the floor run
# refused: its copy showed, so no heat of MXZ's can still land, and a person's heat is the
# person's.
A_CLEANUP_OVER_A_CALL_OUT = [
    ("stop", "fan_only", False, False), ("land",), ("floor", 66.0, LATER, True), (CLEANUP, False, False),
    ("land",), ("land",), ("refuse", 0), ("press_written", "hvac_mode", 1, False),
]
# The same floor run never goes out, and the cleanup off is out too. The off shows, the cleanup
# is refused, then the floor run: its heat may have gone out and is a refused value, so a heat
# after that is still MXZ's.
TWO_CALLS_OUT_REFUSED_AFTER_A_REPORT = [
    ("stop", "fan_only", False, False), ("land",), ("floor", 66.0, LATER, False), (CLEANUP, LATER, True),
    ("land",), ("refuse", 1), ("refuse", 0), ("press_written", "hvac_mode", 1, False),
]
# Review 6's sequence and the next steps of its chain. A head left in fan_only: a stop's off
# goes out, and the same off again, whose call is still out when the first off shows. A person
# presses fan_only, and a retiring coordinator's cleanup off goes out over the repeat's call.
# The cleanup's off is a copy no report can tell from the repeat's.
A_REPEATED_OFF_OUT = [
    ("stop", "fan_only", False, False), ("land",), ("stop", "off", False, False), ("stop", "off", LATER, False),
    ("land",), ("press_written", "hvac_mode", 3, False),
]
# The cleanup's off shows, then the repeat is refused: three offs went out or were refused and
# two showed, so once a person's heat is adopted, a person's off is the person's.
A_CLEANUP_OFF_SHOWN_BEFORE_THE_REPEATS_REFUSAL = [
    *A_REPEATED_OFF_OUT, (CLEANUP, False, False), ("land",), ("refuse", 0),
    ("press_written", "hvac_mode", 1, True), ("press_written", "hvac_mode", 2, False),
]
# The repeat is refused before the cleanup's off shows.
A_CLEANUP_OFF_SHOWN_AFTER_THE_REPEATS_REFUSAL = [
    *A_REPEATED_OFF_OUT, (CLEANUP, False, False), ("refuse", 0), ("land",),
    ("press_written", "hvac_mode", 1, True), ("press_written", "hvac_mode", 2, False),
]
# The cleanup is refused as well, after its off showed. The repeat's off may still have gone
# out: a person's off after a person's fan_only takes that refused off, and once a person's
# heat is adopted, a person's off is the person's.
A_CLEANUP_OFF_REFUSED_TOO = [
    *A_REPEATED_OFF_OUT, (CLEANUP, LATER, True), ("land",), ("refuse", 0), ("refuse", 0),
    ("press_written", "hvac_mode", 3, False), ("press_written", "hvac_mode", 2, False),
    ("press_written", "hvac_mode", 1, True), ("press_written", "hvac_mode", 2, False),
]
# The cleanup goes out at t=40 and the repeat is refused; a person's heat is adopted. The
# cleanup's off shows at t=60, after the repeat's copy could land, but within its own echo wait.
A_CLEANUP_OFF_THAT_OUTLIVES_THE_REPEATS_COPY = [
    *A_REPEATED_OFF_OUT, ("wait", 20.0), ("wait", 20.0), (CLEANUP, False, False), ("refuse", 0),
    ("press_written", "hvac_mode", 1, True), ("wait", 20.0), ("land",),
]
# The same, with the cleanup's off shown at t=60 before the repeat is refused.
A_CLEANUP_OFF_SHOWN_AFTER_THE_REPEATS_COPY_ENDED = [
    *A_REPEATED_OFF_OUT, ("wait", 20.0), ("wait", 20.0), (CLEANUP, False, False), ("wait", 20.0), ("land",),
    ("refuse", 0), ("press_written", "hvac_mode", 1, True), ("press_written", "hvac_mode", 2, False),
]
# Review 6's second sequence: a floor run's heat 66 is on the wire when a person presses heat,
# which reads as MXZ's and takes that run's copy. Half a second later a person's off is
# adopted, a stop goes out, and a second floor run sends heat 68. The first run's heat lands
# and takes the second run's copy; the second run's heat, sent after the press and never
# refused, then reads as a person's.
A_PRESS_READ_AS_MXZS_SHIFTS_LATER_LANDINGS = [
    ("floor", 66.0, False, False), ("press_written", "hvac_mode", 1, False), ("wait", 0.5),
    ("press_written", "hvac_mode", 2, True), ("stop", "fan_only", False, False), ("floor", 68.0, False, False),
    ("land",), ("land",), ("land",),
]
# A floor run's heat 66 sent twice and displaced by a stop: two copies of each. The first
# shows, a person's change is adopted, and the second copy is still MXZ's when it lands.
A_REPEAT_LANDING_AFTER_AN_ADOPTED_PRESS = [
    ("floor", 66.0, False, False), ("floor", 66.0, False, False), ("stop", "fan_only", False, False), ("land",),
    ("press", "hvac_mode", True), ("land",),
]
# The same without the stop: the first copy shows while the write is in flight, and the second
# is still MXZ's when it lands after a person's adopted change.
A_REPEAT_SHOWN_THEN_AN_ADOPTED_PRESS = [
    ("floor", 66.0, False, False), ("floor", 66.0, False, False), ("land",), ("press", "hvac_mode", True), ("land",),
]
# A floor run's heat is displaced by a stop and never lands: once its echo wait is over, a
# person's heat is the person's.
A_DISPLACED_WRITE_PAST_ITS_DEADLINE = [
    ("floor", 66.0, False, False), ("stop", "fan_only", False, False), ("lose", 0), ("wait", 61.0),
    ("press_written", "hvac_mode", 1, False),
]
# The same two copies of heat, and a person's heat read as MXZ's before either lands: it used up
# one copy, so one of the two landings after adopted changes can read as a person's, never both.
A_PRESS_READ_AS_MXZS_EXCUSES_ONE_LANDING = [
    ("floor", 66.0, False, False), ("floor", 66.0, False, False), ("stop", "fan_only", False, False),
    ("press_written", "hvac_mode", 1, False), ("press", "hvac_mode", True), ("land",), ("press", "hvac_mode", True),
    ("land",),
]
# A person's heat is adopted, a stop's off goes out, and the same off again, whose call is still
# out. The first off shows, a person presses cool (not adopted), and the repeat is refused: its
# off is a refused value. The repeat's packet then lands and moves the head back to off, what
# MXZ last saw: it takes the refused off. Once a floor run's heat is in flight, a person's off is
# no echo of MXZ's, since both offs MXZ sent have shown.
A_REFUSED_PACKET_LANDING_ON_WHAT_MXZ_LAST_SAW = [
    ("press_written", "hvac_mode", 1, True), ("stop", "off", False, False), ("stop", "off", LATER, True),
    ("land",), ("press_written", "hvac_mode", 0, False), ("refuse", 0), ("land",), ("floor", 66.0, False, False),
    ("press_written", "hvac_mode", 3, False), ("press_written", "hvac_mode", 2, False),
]
# The same with a parked setpoint sent twice on a head that may send a refused setpoint.
A_REFUSED_SETPOINT_LANDING_ON_WHAT_MXZ_LAST_SAW = [
    ("parked", 70.0, False, False), ("parked", 70.0, LATER, True), ("land",),
    ("press_written", "temperature", 0, False), ("refuse", 0), ("land",), ("floor", 68.0, False, False),
    ("press_written", "temperature", 3, False), ("press_written", "temperature", 2, False),
]
# A floor run's 68 and a parked 70 are displaced by a stop, and HA restarts with all three on the
# wire. At t=5 a parked 70 goes out and the head refuses it: its refusal takes back a copy of
# 70, never the 68, which is MXZ's when it lands (on a plain head, after a person's adopted
# setpoint too, since the refused value is then forgotten).
A_REFUSAL_AFTER_A_START_WITH_TWO_DISPLACED_VALUES = [
    ("floor", 68.0, False, False), ("parked", 70.0, False, False), ("stop", "fan_only", False, False),
    ("restart", "kept"), ("wait", 5.0), ("parked", 70.0, True, False), ("land",),
]
# The repeated off's chain once more: the cleanup goes out at t=40, the record is brought to
# t=60, when the repeat's displaced copy ends, and only then is the repeat refused. Its copy
# ended with its echo wait, so the refusal takes nothing, and once a person's heat is adopted the
# cleanup's off is still MXZ's when it lands. The same without the record brought to t=60 first.
A_REPEAT_REFUSED_AFTER_ITS_COPY_ENDED = [
    *A_REPEATED_OFF_OUT, ("wait", 20.0), ("wait", 20.0), (CLEANUP, False, False), ("wait", 20.0), ("expire",),
    ("refuse", 0), ("press_written", "hvac_mode", 1, True), ("land",),
]
A_REPEAT_REFUSED_WHEN_ITS_COPY_ENDS = [step for step in A_REPEAT_REFUSED_AFTER_ITS_COPY_ENDED if step != ("expire",)]
A_REFUSAL_AFTER_A_START_WITH_TWO_DISPLACED_VALUES_AND_A_PRESS = [
    *A_REFUSAL_AFTER_A_START_WITH_TWO_DISPLACED_VALUES[:-1], ("press", "temperature", True), ("land",),
]
# A stop's off with its call still out, and a cleanup off at t=40 that goes on in the same write.
# At t=60 the head reports nothing: the stop's copy ended with its own deadline and leaves the
# write, and the cleanup's still waits until 100.
A_BLANK_REPORT_AFTER_A_COPY_ENDED = [
    ("stop", "fan_only", False, False), ("land",), ("stop", "off", LATER, False), ("wait", 20.0), ("wait", 20.0),
    (CLEANUP, False, False), ("wait", 20.0), ("blank",),
]
# A delivery whose mode and setpoint call is refused and whose fan speed goes out at t=0; a floor
# run at t=20 carries the fan speed on with its own copy (until 60). At t=65 the head reports
# nothing: the fan leaves the write, and the floor run's heat and 66 still wait until 80.
A_BLANK_REPORT_AFTER_A_CARRIED_FAN_SPEED_ENDED = [
    ("deliver", "heat", 72.0, "auto", (True, False), (False, False)), ("wait", 20.0), ("floor", 66.0, False, False),
    ("wait", 45.0), ("blank",),
]
# A stop's off goes out with its call still out, and a cleanup off at t=20 goes on in the same
# write: each copy keeps its own call's deadline (60 and 80). Only the cleanup's packet is on the
# wire, and it shows at t=65, after the stop's copy ended. The stop is refused then: its copy
# ended unshown, so the refusal takes nothing, and once a person's heat is adopted a person's
# off is the person's.
A_STOP_REFUSED_AFTER_A_CLEANUP_LANDED = [
    ("press_written", "hvac_mode", 0, False), ("stop", "off", LATER, False), ("wait", 20.0),
    (CLEANUP, False, False), ("wait", 45.0), ("land",), ("refuse", 0), ("press_written", "hvac_mode", 1, True),
    ("press_written", "hvac_mode", 2, False),
]
# A stop's off with its call still out, and at t=40 a cleanup off that the head refuses at once:
# its refusal takes its own copy (a refused value until 100), never the stop's, which ends first.
# The stop is refused at t=60, when its copy ends, and takes nothing; after a person's adopted
# heat, a person's off is the person's.
A_CLEANUP_REFUSED_OVER_A_STOP_STILL_OUT = [
    ("stop", "fan_only", False, False), ("land",), ("stop", "off", LATER, False), ("wait", 20.0), ("wait", 20.0),
    (CLEANUP, True, False), ("wait", 20.0), ("refuse", 0), ("press_written", "hvac_mode", 1, True),
    ("press_written", "hvac_mode", 2, False),
]
# A stop's off with its call still out, and at t=40 a cleanup off whose packet shows at once: the
# report takes the stop's copy, which ends first, and the cleanup's stays MXZ's until 100. The
# stop is refused at t=60: its copy was taken, so the refusal takes the cleanup's instead as a
# refused value, and after a person's adopted heat, a person's off is the person's.
A_STOP_REFUSED_AFTER_ITS_COPY_SHOWED_FOR_A_CLEANUP = [
    ("press_written", "hvac_mode", 1, True), ("stop", "off", LATER, False), ("wait", 20.0), ("wait", 20.0),
    (CLEANUP, False, False), ("land",), ("wait", 20.0), ("refuse", 0), ("press_written", "hvac_mode", 1, True),
    ("press_written", "hvac_mode", 2, False),
]
# A stop's off with its call still out, and a cleanup off that shows at once and takes the stop's
# copy. A second cleanup off at t=40 is held back by the head's lock: only one retiring coordinator
# can have woken the head before the stop took its turn. The stop is refused at t=60, after the
# first cleanup's copy ended, and the refusal finds nothing left to take; a person's adopted heat
# then ends what MXZ last saw. Had the second cleanup gone out, it would be the copy the refusal
# took, and its off would read as a person's when it lands (the record's ``outside_the_lock``
# tests pin that).
A_SECOND_CLEANUP_OVER_A_STOP_STILL_OUT = [
    ("stop", "fan_only", False, False), ("land",), ("stop", "off", LATER, False), (CLEANUP, False, False), ("land",),
    ("press_written", "hvac_mode", 3, False), ("wait", 20.0), ("wait", 20.0), (CLEANUP, False, False),
    ("wait", 20.0), ("refuse", 0), ("press_written", "hvac_mode", 1, True), ("land",),
]
# The same stop's off still out, and five cleanup offs, each shown and each followed by a person's
# fan_only. Only the first goes out; the others wait for the stop's refusal. Had all five gone out,
# the fifth take would push the stop's off the record's newest four, and a person's off after the
# refusal and an adopted heat would read as MXZ's.
FIVE_CLEANUPS_OVER_A_STOP_STILL_OUT = [
    ("stop", "fan_only", False, False), ("land",), ("stop", "off", LATER, False),
    *[(CLEANUP, False, False), ("land",), ("press_written", "hvac_mode", 3, False)] * 5,
    ("refuse", 0), ("press_written", "hvac_mode", 1, True), ("press_written", "hvac_mode", 2, False),
]


def test_the_heads_lock_lets_one_cleanup_off_out_while_a_call_is_out() -> None:
    """A cleanup off goes out over a stop still out; a second one is held back until the stop is
    refused, and then goes out. A cleanup still out holds back another, and with no call out, a
    cleanup off follows one that returned."""
    world = World(esphome=False)
    _run(world, [
        ("stop", "fan_only", False, False), ("land",), ("stop", "off", LATER, False), (CLEANUP, False, False),
        ("land",), ("press_written", "hvac_mode", 3, False), (CLEANUP, False, False),
    ])
    assert [packet.kind for packet in world.sent] == ["stop", "stop", CLEANUP]
    _run(world, [("refuse", 0), (CLEANUP, LATER, False), (CLEANUP, False, False)])
    assert [packet.kind for packet in world.sent] == ["stop", "stop", CLEANUP, CLEANUP]
    _run(world, [("refuse", 0), (CLEANUP, False, False), ("land",), ("press_written", "hvac_mode", 3, False)])
    _run(world, [(CLEANUP, False, False)])
    assert [packet.kind for packet in world.sent] == ["stop", "stop", CLEANUP, CLEANUP, CLEANUP, CLEANUP]


@PURE
@given(st.booleans(), st.lists(STEPS, max_size=40))
@example(esphome=True, steps=REFUSED_REPEAT)
@example(esphome=True, steps=REFUSED_REPEAT_AFTER_ITS_ECHO)
@example(esphome=False, steps=REFUSED_LANDING_READ_AS_A_PERSONS)
@example(esphome=False, steps=REFUSED_AFTER_ITS_WRITE_EXPIRED)
@example(esphome=False, steps=FAN_REPEAT_AFTER_A_START)
@example(esphome=False, steps=FAN_HELD_AT_A_START)
@example(esphome=True, steps=FAN_FORGOTTEN_AT_A_START)
@example(esphome=False, steps=FAN_SPEEDS_AFTER_A_HELD_START)
@example(esphome=False, steps=A_CALL_OUT_AT_A_STOP)
@example(esphome=True, steps=A_REFUSED_SETPOINT_WHOSE_COPY_A_REPORT_TOOK)
@example(esphome=False, steps=A_NEWER_PACKET_LOST)
@example(esphome=True, steps=CALLS_WHILE_A_SETPOINT_IS_OUT)
@example(esphome=False, steps=CALLS_WHILE_A_MODE_IS_OUT)
@example(esphome=False, steps=A_CLEANUP_OVER_A_CALL_OUT)
@example(esphome=False, steps=TWO_CALLS_OUT_REFUSED_AFTER_A_REPORT)
@example(esphome=False, steps=A_CLEANUP_OFF_SHOWN_BEFORE_THE_REPEATS_REFUSAL)
@example(esphome=True, steps=A_CLEANUP_OFF_SHOWN_BEFORE_THE_REPEATS_REFUSAL)
@example(esphome=False, steps=A_CLEANUP_OFF_SHOWN_AFTER_THE_REPEATS_REFUSAL)
@example(esphome=False, steps=A_CLEANUP_OFF_REFUSED_TOO)
@example(esphome=False, steps=A_CLEANUP_OFF_THAT_OUTLIVES_THE_REPEATS_COPY)
@example(esphome=False, steps=A_CLEANUP_OFF_SHOWN_AFTER_THE_REPEATS_COPY_ENDED)
@example(esphome=False, steps=A_PRESS_READ_AS_MXZS_SHIFTS_LATER_LANDINGS)
@example(esphome=True, steps=A_PRESS_READ_AS_MXZS_SHIFTS_LATER_LANDINGS)
@example(esphome=False, steps=A_REPEAT_LANDING_AFTER_AN_ADOPTED_PRESS)
@example(esphome=False, steps=A_PRESS_READ_AS_MXZS_EXCUSES_ONE_LANDING)
@example(esphome=False, steps=A_REPEAT_SHOWN_THEN_AN_ADOPTED_PRESS)
@example(esphome=False, steps=A_DISPLACED_WRITE_PAST_ITS_DEADLINE)
@example(esphome=False, steps=A_REFUSED_PACKET_LANDING_ON_WHAT_MXZ_LAST_SAW)
@example(esphome=True, steps=A_REFUSED_PACKET_LANDING_ON_WHAT_MXZ_LAST_SAW)
@example(esphome=False, steps=A_REFUSED_SETPOINT_LANDING_ON_WHAT_MXZ_LAST_SAW)
@example(esphome=True, steps=A_REFUSAL_AFTER_A_START_WITH_TWO_DISPLACED_VALUES)
@example(esphome=False, steps=A_REFUSAL_AFTER_A_START_WITH_TWO_DISPLACED_VALUES_AND_A_PRESS)
@example(esphome=True, steps=A_REFUSAL_AFTER_A_START_WITH_TWO_DISPLACED_VALUES_AND_A_PRESS)
@example(esphome=False, steps=A_REPEAT_REFUSED_AFTER_ITS_COPY_ENDED)
@example(esphome=True, steps=A_REPEAT_REFUSED_AFTER_ITS_COPY_ENDED)
@example(esphome=False, steps=A_REPEAT_REFUSED_WHEN_ITS_COPY_ENDS)
@example(esphome=False, steps=A_BLANK_REPORT_AFTER_A_COPY_ENDED)
@example(esphome=False, steps=A_BLANK_REPORT_AFTER_A_CARRIED_FAN_SPEED_ENDED)
@example(esphome=False, steps=A_STOP_REFUSED_AFTER_A_CLEANUP_LANDED)
@example(esphome=True, steps=A_STOP_REFUSED_AFTER_A_CLEANUP_LANDED)
@example(esphome=False, steps=A_CLEANUP_REFUSED_OVER_A_STOP_STILL_OUT)
@example(esphome=True, steps=A_CLEANUP_REFUSED_OVER_A_STOP_STILL_OUT)
@example(esphome=False, steps=A_STOP_REFUSED_AFTER_ITS_COPY_SHOWED_FOR_A_CLEANUP)
@example(esphome=True, steps=A_STOP_REFUSED_AFTER_ITS_COPY_SHOWED_FOR_A_CLEANUP)
@example(esphome=False, steps=A_SECOND_CLEANUP_OVER_A_STOP_STILL_OUT)
@example(esphome=True, steps=A_SECOND_CLEANUP_OVER_A_STOP_STILL_OUT)
@example(esphome=False, steps=FIVE_CLEANUPS_OVER_A_STOP_STILL_OUT)
@example(esphome=True, steps=FIVE_CLEANUPS_OVER_A_STOP_STILL_OUT)
def test_mxzs_own_writes_and_a_persons_presses_are_told_apart(esphome: bool, steps: list[tuple[Any, ...]]) -> None:
    _run(World(esphome=esphome), steps)


@PURE
@given(st.lists(st.sampled_from(FIELDS), min_size=1, max_size=6), st.lists(STEPS, max_size=30))
@example(order=["hvac_mode"], steps=A_REFUSED_CALL_WHOSE_COPY_A_REPORT_TOOK)
def test_a_slow_head_that_shows_every_write_late_never_looks_like_a_person(
    order: list[str], steps: list[tuple[Any, ...]],
) -> None:
    """Every packet lands, in order, just before its echo wait ends: none is a person's, and
    every press still is."""
    world = World(esphome=False)
    for step in steps:
        if step[0] in ("lose", "wait", "restart"):
            continue
        _run(world, [step])
        while world.wire:
            world.now = max(world.now, world.wire[0].sent + ECHO_TIMEOUT - 0.1)
            _run(world, [("land",)])
    for name in order:
        _run(world, [("press", name, True)])
