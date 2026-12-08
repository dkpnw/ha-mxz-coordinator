"""Hypothesis properties of the one-write record (head_writes.HeadWriteState), on the real core.

No Home Assistant: a model head with a wire of packets in send order, a model driver that keeps
the record's send gate (one active write in flight; stops, floor runs and parked setpoints go out
at once), people who press values the driver never writes, lost packets, refused calls, time,
and restarts through the record a store would keep. The oracles are the model's own facts (which
packet landed and when it was sent, what a person pressed, what the head ever showed), never a
second copy of the core's rules:

* a packet MXZ sent that lands within ECHO_TIMEOUT of being sent is never read as a person's
  (OwnWriteNeverAdopted), with the plan's two costs of a call that may have gone out though the
  head refused it: such a call counts no copy, so once any write of MXZ's of the field shows or
  a person's change of it is adopted, it can read as a person's (RefusedLeavesNoCopy,
  RefusedPressIsAPerson); and a report is matched by value, so a packet that landed unprotected
  (refused, or after its deadline) may have stood in for a later write of the same value, whose
  own echo then can read as a person's;
* a value a person pressed is always read as a person's, or as a first fan reading while MXZ
  has never written the fan (RefusedPressIsAPerson, GivenUpPressIsAPerson: such a value can be
  nothing of MXZ's);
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
packets are on the wire. Integration-level properties (the real driver,
the adopt hold's timer, the fan hold) come with the cutover, as the plan's PR 4 says.

Seeded from each test's name: for a wider search, MXZ_PROPERTY_EXAMPLES=2000 MXZ_PROPERTY_RANDOM=1.
"""

from __future__ import annotations

import itertools
import os
from dataclasses import dataclass, field
from typing import Any

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from custom_components.mxz_coordinator.grid import Grid
from custom_components.mxz_coordinator.head_writes import (
    DISPLACED_KEPT,
    EXTERNAL,
    FAN_SEED,
    HEAD_WRITE_FIELDS,
    FanEchoState,
    HeadWriteState,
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
WIRE_KEPT = DISPLACED_KEPT + 1
ACTIVE_KINDS = ("plan", "fan")


@dataclass
class Packet:
    sent: float
    values: dict[str, Any]
    kind: str  # the model's: plan, fan, stop, floor, parked
    refused: bool


@dataclass
class World:
    esphome: bool
    state: HeadWriteState = field(default_factory=lambda: HeadWriteState(fan=FanEchoState()))
    now: float = 0.0
    shown: dict[str, Any] = field(default_factory=lambda: {"hvac_mode": "off", "temperature": 64.0, "fan": "medium"})
    wire: list[Packet] = field(default_factory=list)
    ever_shown: dict[str, set[Any]] = field(default_factory=lambda: {f: set() for f in FIELDS})
    fan_written: bool = False
    # When a write of MXZ's last showed in each field, or a person's change of it was adopted.
    passed: dict[str, float] = field(default_factory=dict)
    # (sent, field, value) of each packet that landed refused or after its deadline.
    unprotected: list[tuple[float, str, Any]] = field(default_factory=list)
    # What the head showed at its last report: the next report's ``previous``.
    reported: dict[str, Any] | None = None
    fresh: itertools.count[int] = field(default_factory=lambda: itertools.count(1))
    calls: int = 0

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


def _send(world: World, kind: str, values: dict[str, Any], *, refuse: bool, went_out: bool) -> None:
    payload = {name: value for name, value in values.items() if world.shown.get(name) != value}
    if not payload:
        return
    if len(world.wire) >= WIRE_KEPT:
        return
    pending = world.state.pending
    fan_in_flight = (
        kind == "fan" and pending is not None and "fan" in pending.unconfirmed and world.now < pending.deadline
    )
    if kind in ACTIVE_KINDS and (not _gate_open(world) or fan_in_flight):
        world.state.desired_deferred = True
        return

    world.calls += 1
    unsent = frozenset({"temperature"}) if world.esphome else frozenset()
    service = {("fan_mode" if name == "fan" else name): value for name, value in payload.items()}
    issued = issue_or_extend_pending(
        world.state, service, shown=world.reading(), grid=GRID,
        kind={"floor": "floor_safety", "parked": "parked_setpoint"}.get(kind, "delivery"),
        now=world.now, now_wall=WALL + world.now, delivery_id=world.calls, unsent_fields=unsent,
    )
    if "fan" in payload:
        world.fan_written = True
    if refuse:
        refuse_write(world.state, issued, GRID)
        # An ESPHome head raises before it sends a setpoint; any other may have sent it.
        if not went_out or (world.esphome and "temperature" in payload):
            return
    world.wire.append(Packet(world.now, payload, kind, refuse))


def _land(world: World) -> None:
    if not world.wire:
        return
    packet = world.wire.pop(0)
    moved = {name: value for name, value in packet.values.items() if world.shown[name] != value}
    world.shown.update(packet.values)
    actors = _report(world, moved)
    protected = world.now < packet.sent + ECHO_TIMEOUT
    for name, value in moved.items():
        stood_in = any(
            seen == name and old == value and sent <= packet.sent for sent, seen, old in world.unprotected
        )
        no_copy = packet.refused and world.passed.get(name, -1.0) >= packet.sent
        if protected and not stood_in and not no_copy:
            assert actors[name] != EXTERNAL, (name, packet, world.state)
        if packet.refused or not protected:
            world.unprotected.append((packet.sent, name, value))
        world.passed[name] = world.now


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
        world.passed[name] = world.now


def _restart(world: World) -> None:
    """HA stops and starts: the record a store keeps, the fan memory the fan record keeps, and
    a start's look at the head. The packets on the wire still land."""
    fan = world.state.fan
    restored = write_state_restored(
        write_state_record(world.state), now=world.now, deadline=world.now + ECHO_TIMEOUT,
    )
    assert restored is not None
    restored.fan = fan
    reconcile_startup(restored, world.reading(), GRID, held=False)
    world.state = restored


STEPS = st.one_of(
    st.tuples(st.just("plan"), st.sampled_from(ACTIVE_MODES), st.sampled_from(MXZ_SETPOINTS),
              st.booleans(), st.booleans()),
    st.tuples(st.just("fan"), st.sampled_from(MXZ_FANS), st.booleans(), st.booleans()),
    st.tuples(st.just("stop"), st.sampled_from(STOP_MODES), st.booleans(), st.booleans()),
    st.tuples(st.just("floor"), st.sampled_from(MXZ_SETPOINTS[:2]), st.booleans(), st.booleans()),
    st.tuples(st.just("parked"), st.sampled_from(MXZ_SETPOINTS), st.booleans(), st.booleans()),
    st.tuples(st.just("land")),
    st.tuples(st.just("lose")),
    st.tuples(st.just("press"), st.sampled_from(FIELDS), st.booleans()),
    st.tuples(st.just("wait"), st.sampled_from((0.5, 5.0, 20.0, 45.0, 61.0))),
    st.tuples(st.just("expire")),
    st.tuples(st.just("blank")),
    st.tuples(st.just("restart")),
)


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
            case ("land",):
                _land(world)
            case ("lose",):
                if world.wire:
                    world.wire.pop(0)
            case ("press", name, adopt):
                _press(world, name, adopt)
            case ("wait", seconds):
                world.now += seconds
            case ("expire",):
                expire_write(world.state, now=world.now)
            case ("blank",):
                # The head drops out and comes back: nothing it showed or MXZ sent is forgotten.
                # Its next report is compared with what it showed before it went.
                before = (world.state.confirmed, world.state.pending, world.state.fan)
                blank = {name: None for name in (*HEAD_WRITE_FIELDS, "fan")}
                seen = classify_report(
                    world.state, blank, previous=world.reported, grid=GRID, now=world.now, now_wall=WALL + world.now,
                )
                assert not seen.field_actors
                assert (world.state.confirmed, world.state.fan) == before[::2]
                if not seen.expired:
                    assert world.state.pending == before[1]
            case ("restart",):
                _restart(world)
        _check(world)


@PURE
@given(st.booleans(), st.lists(STEPS, max_size=40))
def test_mxzs_own_writes_and_a_persons_presses_are_told_apart(esphome: bool, steps: list[tuple[Any, ...]]) -> None:
    _run(World(esphome=esphome), steps)


@PURE
@given(st.lists(st.sampled_from(FIELDS), min_size=1, max_size=6), st.lists(STEPS, max_size=30))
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
