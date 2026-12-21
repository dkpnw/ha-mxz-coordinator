"""The planner: what one compute decides from what it read. No Home Assistant.

``MXZCoordinator._compute`` reads each room's sensor, head and controllers, hands the
readings to :func:`decide` as one :class:`RoomInput` per room and one :class:`Shared`,
and builds the plan from the :class:`Decision`. ``_apply`` does what :func:`apply_plan` yields,
one part at a time: each head's gates, its idle park (:func:`idle_for`) and
:func:`head_command` as :class:`HeadStep` values, then the plan's mode written back as
:func:`mode_write_back` says, stamped by :func:`stamp_mode_change`. Each head's driver then runs that command's
:func:`delivery_steps`.
Time comes in as numbers: the seconds since the last mode change, the hold's length,
the coil-dry clock, and the clocks a start reads (:func:`mode_change_stamp`).
The engage latch and the startup seeds come in as they are and go out advanced; nothing
here keeps state.
"""

from __future__ import annotations

from collections.abc import (
    Callable,
    Collection,
    Hashable,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from dataclasses import asdict, dataclass, field, replace
from typing import Any, Literal

from .const import (
    ADOPT_DELAY,
    BAND_DRIFT_DELAY,
    BANNED_MODES,
    DEFAULT_FINISH_WAIT,
    DEMAND_NEUTRAL,
    ENGAGE_SATISFIED,
    FINISH_DISTANCE_THRESHOLDS,
    HEALTH_UNHEALTHY,
    IDLE_ACTION_FAN_ONLY,
    IDLE_ACTION_OFF,
    IDLE_ACTION_OFF_AFTER_DRY,
    MODE_COOL,
    MODE_DRY,
    MODE_FAN_ONLY,
    MODE_HEAT,
    MODE_OFF,
    OFF_WHILE_ENABLED_DELAY,
    UNAVAILABLE_STATES,
    VOTE_EXPIRED,
)
from .grid import Grid
from .head_writes import HEAD_WRITE_MODE, HeadWriteState
from .logic import (
    PRIORITY_DEMAND,
    PRIORITY_FLOOR_HEAT,
    PRIORITY_SAFETY,
    PRIORITY_VOTE,
    STATE_UNAVAILABLE,
    Demand,
    Grant,
    arbitrate,
    as_float,
    comfort_boost,
    eco_clear_edges,
    engage_with_latch,
    finish_holds,
    head_action,
    range_delta,
    room_call,
    runs,
    setpoints,
)
from .plan import Plan, RoomPlan
from .timing import (
    Arm,
    Refresh,
    coil_dry_delay,
    head_refresh,
    head_shows_new,
    hold_end_arm,
    run_changed,
)


@dataclass(frozen=True, slots=True)
class CallLimits:
    """The lockouts and eco every room's call reads, as :func:`logic.room_call` takes them."""

    eco: bool
    eco_cool_max: float
    eco_heat_min: float
    heat_lockout: bool
    heat_lockout_floor: float
    cool_lockout: bool
    cool_lockout_ceiling: float


# Why a room with Leave the head on at target is parked rather than left alone
# (:func:`parked_because`, ``RoomPlan.leave_alone_reason`` for ``leave_alone_status`` "parked").
type ParkedBecause = Literal[
    "not_driving", "disabled", "no_reading", "paused", "dry", "floor", "eco", "calling",
    "fan_only", "lockout", "other_mode", "waiting_for_run",
]


@dataclass(frozen=True, slots=True)
class RoomInput:
    """One room as this compute read it."""

    slug: str
    enabled: bool
    # The reading, or the fallback when it was rejected; sensor_ok says which.
    temp: float
    # A valid reading that is not stale.
    sensor_ok: bool
    target: float
    # Each side's target: Heat to and Cool to, or the one target twice.
    heat_target: float
    cool_target: float
    heat_drift: float
    cool_drift: float
    # The head's reported state; None when it has none.
    head: str | None
    paused: bool
    dry: bool
    # A tripped floor's or ceiling's want.
    floor: str | None
    safety: bool
    # A released hands-off head's vote.
    vote: str | None
    # Whether the room's own demand and run still count (see holds()).
    holds: bool
    # Comfort priority (0 = none).
    boost: float
    # Leave the head on at target: the room's option, on, for a head that may take it.
    leave_alone: bool = False
    # The head's own hvac_action, read only for a leave-alone room (:func:`_seed_latch`).
    action: Any = None
    # The head shows a mode again after showing none, and no compute has read one since: this
    # is its first report after an outage, whether or not a compute ran during the outage
    # (:func:`may_be_on`).
    back: bool = False
    # The previous plan parked this room. An empty run latch alone says nothing
    # about whether the plan has ever controlled the head.
    was_parked: bool = False
    # MXZ declined the head as it is on now: a person turned it on during eco/away, a standby
    # hold or a door/window pause, or the heads have left the plan since (the Coordinator
    # switch, a fixed standby park). Its park is the documented answer, which the never-off
    # guard lets out (``NeverOff.declined``), so a switch does not take it as a parked head a
    # person turned on (:func:`left_alone`). A turn-on to the house's other mode is not one:
    # MXZ parks that head again, and a switch to its mode before that may take it.
    declined: bool = False
    # Last actual mode before an outage. It can rule out an other-mode
    # park but cannot establish a run on reconnect.
    last_visible: str | None = None


@dataclass(frozen=True, slots=True)
class Shared:
    """What every room's decision shares this compute."""

    limits: CallLimits
    demand_threshold: float
    # The shared mode now.
    mode: str
    # Seconds since the last real mode change; None when none is on record.
    elapsed: float | None
    # The hold: the least time between two real mode changes.
    hold: float
    resting: str | None
    # Whether hands-off votes alone set the shared mode.
    by_votes: bool
    # Coordinator on, and on before the start: a startup seed may resume a run.
    resume: bool
    accept_head_changes: bool
    # The plan drives the heads: the Coordinator switch on and no fixed standby park. Off,
    # no room is left alone (:func:`left_alone`).
    drives: bool = True
    # Finish-first's wait clock for this mode: seconds a call for the other mode has waited
    # for a run (:meth:`FinishWait.waited`); None while none waits. ``waited_for``: the rooms
    # whose runs that wait is for (:attr:`FinishWait.rooms`), empty while none waits.
    waited: float | None = None
    waited_for: frozenset[str] = frozenset()
    # The starvation cap (:func:`cut_in`): the longest wait, in seconds, and the distance from
    # its own target at which a waiting room cuts in (None: FINISH_DISTANCE_THRESHOLDS times
    # demand_threshold).
    finish_wait: float = DEFAULT_FINISH_WAIT * 60.0
    finish_distance: float | None = None
    # The mode the heads are planned in (:func:`planned_mode`): the shared mode as the last
    # applied plan left it, or as it was when the plan began to drive the heads again (the
    # Coordinator switch back on, the end of a fixed standby park). It differs from ``mode``
    # only where a person's pick on the shared-mode select changed the mode since. None: no
    # plan holds the heads (none applied since the start, the Coordinator switch off or a fixed
    # standby park), so it is ``mode``.
    planned: str | None = None
    # Recheck the start edges once when entering or leaving Away. A run that
    # qualifies again in the same mode is still under way for finish-first.
    away_changed: bool = False


@dataclass(frozen=True, slots=True)
class RoomDecision:
    demand: str
    engage: str
    # The demand and engage arbitration counts (see holds()).
    held_demand: str
    held_engage: str
    dry_vote: str | None


@dataclass(frozen=True, slots=True)
class Decision:
    rooms: tuple[RoomDecision, ...]
    # The engage latch and startup seeds, advanced by this compute.
    latch: dict[str, str]
    startup: dict[str, str | None]
    # A room let go of a run, or was taken out of left alone, this compute.
    coasted: bool
    state: str
    by_votes: bool
    by_safety: bool
    by_comfort: bool
    by_floor: bool
    standoff: bool
    allowed: bool
    # Each left-alone room's mode, advanced by this compute (:func:`left_alone`).
    left_alone: dict[str, str]
    # This compute turns the shared mode away from a mode a room was left alone in.
    left_alone_reversed: bool
    # The rooms left alone going into this compute that it takes out of left alone.
    left_alone_ended: frozenset[str]
    # The rooms whose head the plan keeps in a person's fan_only (:func:`keeps_fan_only`).
    kept_fan_only: frozenset[str]
    # The rooms a person's turn-on at the head in the decided mode leaves alone in it, as of
    # this compute (:func:`turned_on_alone`). The coordinator reads a turn-on from the room as
    # it is when the head reports (:func:`turned_on`), not from this set.
    alone_if_turned_on: frozenset[str]
    # Finish-first kept a call for the other mode out of this decision (the wait clock starts or
    # goes on).
    waiting: bool = False
    # An ordinary call for the other mode stands against a run under way: what finish-first
    # holds back, whether it or room order keeps the call out this compute (the wait clock,
    # once started, goes on; :func:`track_wait`).
    standing: bool = False
    # And the starvation cap let it in (:func:`cut_in`): the decision is the arbitration as
    # it was.
    cut_in: bool = False
    # While a call still waits (waiting, not cut in): the rooms whose call waits, and the
    # rooms running in the shared mode that it waits for, in room order. Empty otherwise.
    waiting_rooms: frozenset[str] = frozenset()
    waiting_for: tuple[str, ...] = ()
    # The rooms running in the shared mode (:func:`runs_on`), in room order, whatever keeps a
    # call out: what the wait clock keeps as the rooms it waits for (:func:`track_wait`).
    running_rooms: tuple[str, ...] = ()
    # Why each room with Leave the head on at target that this compute does not leave alone is
    # parked (:func:`parked_because`); no entry for a room left alone or without the option.
    parked_because: Mapping[str, ParkedBecause] = field(default_factory=dict)


def arbitration_mode(mode: str) -> str:
    """The shared mode arbitration starts from (cold start / junk -> cool)."""
    return mode if mode in (MODE_COOL, MODE_HEAT) else MODE_COOL


def demand_bands(threshold: float, heat_drift: float, cool_drift: float) -> tuple[float, float]:
    """How far a room may sit off each side's target before it calls.

    A room's demand vote respects its OWN drift (#18): a room told to tolerate a
    wide band must not steer the shared compressor inside it. max() reproduces
    the threshold exactly whenever drift <= threshold (the default). Per side, so
    a wide "warmer by" also holds back cool demand.
    """
    return max(threshold, heat_drift), max(threshold, cool_drift)


def holds(status: str | None, safety: bool, cloud_out: bool = False) -> bool:
    """Whether a room's own demand and run still count in arbitration.

    Not once its head's vote has expired: a long-lost head must not hold
    the shared mode for its room forever while a sibling waits. Kept as in
    3.10.0, pending a maintainer decision: a room marked Safety priority with its
    sensor on (its demand is a safety want), and a tripped floor or
    ceiling (its own entry, never dropped here). Likewise not while a
    cloud head is out of MXZ's control (``cloud_out``): MXZ can't run it,
    so its room's call would only hold the outdoor unit for nothing. A
    Safety priority room still calls from its room sensor.
    """
    return safety or (status != VOTE_EXPIRED and not cloud_out)


def arbitration_entries(
    *, demand: str, vote: str | None, safety: bool, index: int,
    floor: str | None = None, dry: str | None = None, boost: float = 0.0,
) -> tuple[Demand, ...]:
    """One zone's (demand, vote[, dry][, floor]) as :class:`Demand` entries.

    ``boost`` is the room's Comfort priority. It goes on the demand, the
    vote and the dry vote, never on a floor or ceiling entry, and
    :func:`logic.arbitrate` ignores it on a Safety priority entry.

    Shared by :func:`decide` (live) and the coordinator's dwell wakeup
    (replayed from the already-computed plan) so the priority-tier math lives
    in exactly one place. A dry head's cool (Allow Dry mode) is one more vote,
    always at PRIORITY_VOTE: the room's Safety priority sensor never lifts it. A
    tripped floor is a commanding entry: a freeze floor's heat at
    PRIORITY_FLOOR_HEAT, a ceiling's cool at PRIORITY_SAFETY (see
    :func:`logic.arbitrate`). It is independent of the room's own Safety
    priority sensor.
    """
    tier = PRIORITY_SAFETY if safety else None
    pair: tuple[Demand, ...] = (
        Demand(
            direction=demand if demand in (MODE_COOL, MODE_HEAT) else None,
            priority=(tier if tier is not None else PRIORITY_DEMAND, index),
            boost=boost,
        ),
        Demand(
            direction=vote,
            priority=(tier if tier is not None else PRIORITY_VOTE, index),
            read_only=True,
            boost=boost,
        ),
    )
    if dry is not None:
        pair = (
            *pair,
            Demand(
                direction=dry, priority=(PRIORITY_VOTE, index), read_only=True,
                boost=boost,
            ),
        )
    if floor not in (MODE_COOL, MODE_HEAT):
        return pair
    floor_tier = PRIORITY_FLOOR_HEAT if floor == MODE_HEAT else PRIORITY_SAFETY
    return (*pair, Demand(direction=floor, priority=(floor_tier, index)))


def held_back(rooms: Sequence[RoomPlan], *, current: str, resting: str | None) -> bool:
    """Whether the mode-change hold keeps the shared mode from changing: with the hold open,
    arbitration would pick another mode than ``current`` from these rooms.

    The rooms are a computed plan's, replayed as :func:`decide` counted them (:func:`holds`),
    so the dwell wakeup weighs exactly what that compute arbitrated.
    """
    demands: list[str] = []
    engages: list[str] = []
    for room in rooms:
        if holds(room.vote_status, room.safety_priority, room.cloud_out):
            demands.append(room.demand)
            engages.append(room.engage)
        else:
            demands.append(DEMAND_NEUTRAL)
            engages.append(room.engage if room.floor_want is not None else ENGAGE_SATISFIED)
    engaged = any(e in (MODE_COOL, MODE_HEAT) for e in engages)
    entries: list[Demand] = []
    for i, (room, demand) in enumerate(zip(rooms, demands)):
        entries.extend(
            arbitration_entries(
                demand=demand,
                vote=room.hands_off_vote,
                safety=room.safety_priority,
                index=i,
                floor=room.floor_want,
                dry=room.dry_vote,
                boost=room.comfort_priority,
            )
        )
    return arbitrate(
        entries, engaged=engaged, current=current, allowed=True,
        resting=resting, running=current in engages,
    ).direction != current


def runs_on(prior: str, engage: str, current: str) -> bool:
    """Whether a room is running for finish-first: its engage latch held the shared mode
    ``current`` going into this compute (``prior``, ``""`` for none) and its engage this
    compute (as arbitration counts it) still holds it.

    A run that only starts this compute is not under way, so room order and Comfort priority
    still settle a fresh standoff. A run that ends this compute (the room reached its target,
    was turned off, paused, or put in Dry) is not running either.
    """
    return current in (MODE_COOL, MODE_HEAT) and prior == current and engage == current


def room_engage(room: RoomInput, prior: str | None, limits: Mapping[str, Any]) -> str:
    """The room's engage with ``prior`` in its latch (:func:`logic.engage_with_latch`):
    ``limits`` is ``CallLimits`` as keywords."""
    return engage_with_latch(
        prior=prior,
        temp=room.temp, target=room.target, enabled=room.enabled,
        heat_target=room.heat_target, cool_target=room.cool_target,
        sensor_ok=room.sensor_ok, heat_band=room.heat_drift, cool_band=room.cool_drift,
        neutral=ENGAGE_SATISFIED,
        **limits,
    )


def vouched_run(
    room: RoomInput, shared: Shared, startup: Mapping[str, str | None], *, dry: bool,
) -> bool:
    """Whether finish-first takes a run in the shared mode as this room's latch going in
    (:func:`runs_on`) though the latch does not hold it.

    After a start the latch is empty until each room's seed sees its head (:func:`_seed_latch`).
    While a seed still lacks that evidence (``None``, not a known idle run ``""``), the run the
    room's head showed before the start is unknown. A wait the start read back from the mode
    record in the shared mode names the rooms whose runs it was for (``shared.waited_for``):
    such a room's run was under way when the record was written, so with its own call counting
    (``holds``), not paused and not in Dry, it is taken to run on until its head reports. No
    other room is: a room the wait was not for never ran as far as the record knows. A wait
    begun after the start can name only rooms that ran since (a late head's room only through
    the record's), so it vouches for no other. The wait cap still bounds the wait.
    """
    return (
        room.slug in startup and startup[room.slug] is None and room.slug in shared.waited_for
        and room.holds and not room.paused and not dry
    )


def off_target(room: RoomInput, direction: str, limits: CallLimits) -> float:
    """Distance past the Away limit or, in comfort, the target for this side."""
    if limits.eco:
        if direction == MODE_HEAT:
            return limits.eco_heat_min - room.temp
        return room.temp - limits.eco_cool_max
    if direction == MODE_HEAT:
        return room.heat_target - room.temp
    return room.temp - room.cool_target


def cut_in(
    rooms: Sequence[RoomInput], demands: Sequence[str], shared: Shared, *, current: str,
) -> bool:
    """Whether finish-first's starvation cap lets the waiting calls in now.

    ``demands`` is each room's demand as arbitration counts it. A call for the other mode
    than ``current`` cuts in once the wait clock (``shared.waited``) has run
    ``shared.finish_wait``, once a calling room is ``shared.finish_distance`` or more from its
    own target (:func:`off_target`; twice the Mode switch threshold when not set), or at once
    when it is a heat-anyway or cool-anyway call (its mode's season lockout is on, so it calls
    only past the safety line). A cap of 0 lets every call in at once.
    """
    if (shared.waited or 0.0) >= shared.finish_wait:
        return True
    distance = (
        FINISH_DISTANCE_THRESHOLDS * shared.demand_threshold
        if shared.finish_distance is None else shared.finish_distance
    )
    for room, demand in zip(rooms, demands, strict=True):
        if demand not in (MODE_COOL, MODE_HEAT) or demand == current:
            continue
        if not shared.limits.eco and locked_out(demand, shared.limits):
            return True
        if off_target(room, demand, shared.limits) >= distance:
            return True
    return False


@dataclass(frozen=True, slots=True)
class FinishWait:
    """Finish-first's wait clock: since when (``since`` on MXZ's clock, ``wall`` on the wall
    clock) a call for the other mode has waited for a run in the shared mode ``mode``, and the
    rooms whose runs it waits for (``rooms``, in room order, as the latest decision had them;
    a start vouches for these alone, :func:`vouched_run`)."""

    mode: str
    since: float
    wall: float
    rooms: tuple[str, ...]

    def waited(self, mode: str, clock: float) -> float | None:
        """Seconds waited as of ``clock`` in the shared mode ``mode``; None for another mode
        (the room newly served starts a wait of its own)."""
        return clock - self.since if mode == self.mode else None

    def waited_for(self, mode: str) -> frozenset[str]:
        """The rooms it waits for in the shared mode ``mode`` (``Shared.waited_for``); none for
        another mode."""
        return frozenset(self.rooms) if mode == self.mode else frozenset()


def track_wait(
    wait: FinishWait | None, *, waiting: bool, standing: bool, rooms: tuple[str, ...], mode: str,
    clock: float, wall: float,
) -> FinishWait | None:
    """The wait clock after a decision in the shared mode ``mode`` (``Decision.waiting``,
    ``Decision.standing`` and ``Decision.running_rooms``).

    It starts when a run first keeps the call out (``waiting``). It goes on while the call
    stands against a run under way (``standing``), also through a compute where room order
    alone keeps the call out, so the cap counts from the start of the wait; the rooms it waits
    for follow the decision's ``rooms`` without moving its start. It clears when the call goes
    away or no run is under way any more. A wait in another mode is over: the room newly
    served starts a wait of its own.
    """
    if not standing:
        return None
    if wait is not None and wait.mode == mode:
        return wait if wait.rooms == rooms else replace(wait, rooms=rooms)
    return FinishWait(mode=mode, since=clock, wall=wall, rooms=rooms) if waiting else None


def restored_wait(
    stored: tuple[float, str, tuple[str, ...]] | None, now: float, wall: float,
) -> FinishWait | None:
    """A stored wait (its wall-clock start, mode and rooms, ``resume.finish_wait_record``) on
    MXZ's clock read as ``now``, at a start whose wall clock reads ``wall``. As
    :func:`mode_change_stamp`, a start in the future counts as now."""
    if stored is None:
        return None
    started, mode, rooms = stored
    since = mode_change_stamp(started, now, wall)
    return None if since is None else FinishWait(mode=mode, since=since, wall=started, rooms=rooms)


def finish_left(
    wait: FinishWait | None, mode: str, clock: float, cap: float, *, waiting: bool,
) -> float | None:
    """Seconds until the wait cap lets a waiting call in, for the dwell wakeup and the waiting
    room's ``waiting_until``; None unless a call waits on a run in ``mode`` (``waiting``: the
    decision's run kept it out and the cap did not let it in, :func:`call_waits`).

    Only there can the cap's end change the answer. Where room order keeps the call out, the
    clock goes on (:func:`track_wait`) but the cap has nothing to let in, and the compute that
    can end that (the room's reading) asks for itself. A cap that ran out after the decision
    gives 0: the wakeup asks at once, as the hold's does.
    """
    waited = None if wait is None or not waiting else wait.waited(mode, clock)
    return None if waited is None else max(0.0, cap - waited)


def call_waits(rooms: Sequence[RoomPlan]) -> bool:
    """Whether a computed plan has a call waiting on a run (a room with ``waiting_for``)."""
    return any(room.waiting_for is not None for room in rooms)


def conditioning(act: str, engage: str | None) -> bool:
    """Whether MXZ is running a head it sends ``act``: heat or cool for its room's run
    (``engage`` is that mode) or for a floor run (a floor delivery carries no engage).

    The one test of "the head is in heat or cool, so MXZ is running it": the fan boost, the
    coil-dry clock's last run and a cloud head's drive offset read it. Three other deliveries
    carry no engage. A fixed standby park and a door/window pause's off never send heat or cool.
    A floor run's hand-back (``FloorGuard.queue_handback``) sends the person's own heat or cool
    once MXZ has given the head back, and it reads as a run here, as the old test read it: no
    engage tells it apart from a floor run.
    """
    return act in (MODE_COOL, MODE_HEAT) and engage in (act, None)


def fan_act(act: str, engage: str | None) -> str:
    """The mode a head's fan step reads for a delivery of ``act``.

    ``act`` for a run (:func:`conditioning`) and for anything but heat or cool. A head sent
    heat or cool that MXZ is not running gets fan_only: its fan is handed back to auto, as a
    head idling in fan_only has it (the convention a cloud batch's hand-back uses).
    """
    if act in (MODE_COOL, MODE_HEAT) and not conditioning(act, engage):
        return MODE_FAN_ONLY
    return act


def head_run(head: str | None, action: Any, *, by_action: bool) -> str | None:
    """The run a head shows: its mode while in heat or cool, else None.

    With ``by_action``, only while its own hvac_action says it runs that mode
    (:func:`logic.runs`): a head left in heat or cool at its setpoint, idling, shows no run.
    """
    if head not in (MODE_COOL, MODE_HEAT):
        return None
    if by_action and not runs(head, action):
        return None
    return head


def _seed_latch(
    room: RoomInput, shared: Shared, latch: dict[str, str], startup: dict[str, str | None],
    *, reread: bool = False,
) -> bool:
    """Put a resumed or retargeted room's run in the latch before its engage is decided;
    return whether the latch was seeded from the head now (a start's seed resumed, a target
    write's re-seed, or the first report of a head back from an outage, ``reread``).

    A start resumes each room's run from its head (``startup``), once the head
    reports and the room has a usable reading; missing startup evidence is kept
    apart from a known idle run. An enabled room with no latch (its target
    changed, or it was enabled again) takes the run its head shows. A room with
    Leave the head on at target, whose latch is also forgotten by a compute that
    could not judge it (``decide``), takes it only once it has a usable reading
    and its head reports: a head with no state is no evidence of a run or of
    none, so the latch stays forgotten until it reports. ``reread`` forgets the latch here, for
    a head back from an outage whose first report decides (:func:`may_be_on`): no compute
    need have run while it was away to forget it. With changes at the head accepted, a
    head a person flipped off the shared mode is no run of MXZ's: its heat/cool
    isn't adopted. A leave-alone room's head may sit in heat or cool at its setpoint,
    idling: its run is read from its own hvac_action (:func:`head_run`).
    """
    head = room.head
    seen = head is not None and head not in UNAVAILABLE_STATES
    run = head_run(head, room.action, by_action=room.leave_alone)
    if room.slug in startup:
        if not (room.enabled and shared.resume):
            startup.pop(room.slug)
        else:
            if startup[room.slug] is None and seen:
                startup[room.slug] = run or ""
            seed = startup[room.slug]
            if room.sensor_ok and seed is not None and seen:
                latch[room.slug] = seed
                startup.pop(room.slug)
                return True
    elif (room.slug not in latch or reread) and room.enabled and (
        not room.leave_alone or (room.sensor_ok and seen)
    ):
        latch[room.slug] = (
            run
            if run is not None and (not shared.accept_head_changes or run == shared.mode)
            else ""
        )
        return True
    return False


def kept_from_leaving(
    room: RoomInput, shared: Shared, *, demand: str, engage: str, dry: bool,
) -> ParkedBecause | None:
    """What keeps the plan from leaving a room's head as it is this compute, the first found;
    None when nothing does (:func:`may_leave`). ``demand`` and ``engage`` are the room's call
    and engage now and ``dry`` its Allow Dry.

    The plan must drive the heads, and the room must be enabled, with a usable reading, not
    paused for an opening, not in Dry, under no floor, out of eco, and with no call and no run.
    """
    checks: tuple[tuple[bool, ParkedBecause], ...] = (
        (not shared.drives, "not_driving"),
        (not room.enabled, "disabled"),
        (not room.sensor_ok, "no_reading"),
        (room.paused, "paused"),
        (dry, "dry"),
        (room.floor is not None, "floor"),
        (shared.limits.eco, "eco"),
        (demand != DEMAND_NEUTRAL or engage != ENGAGE_SATISFIED, "calling"),
    )
    return next((why for held, why in checks if held), None)


def may_leave(room: RoomInput, shared: Shared, *, demand: str, engage: str, dry: bool) -> bool:
    """Whether the plan may leave a room's head as it is this compute instead of parking it
    (:func:`left_alone`, :func:`keeps_fan_only`): a room with its option that nothing keeps
    from it (:func:`kept_from_leaving`)."""
    return room.leave_alone and kept_from_leaving(room, shared, demand=demand, engage=engage, dry=dry) is None


def may_be_on(shared: Shared, *, was: str | None) -> bool:
    """Whether a parked head that shows no mode, or is back from showing none, may have been
    turned on while it was away: changes at the head are accepted, and the room is not left
    alone already (``was`` is the mode it was left alone in, None for none).

    Such a head's first report decides whether the plan leaves it on, in a room the plan may
    leave (:func:`may_leave`): the latch is forgotten and seeded again from that report
    (:func:`_seed_latch`), so a head back on in the shared mode with no run is left on and any
    other is parked. A head already left alone keeps that decision.

    The outage is read from the head's reports, not from a compute that happened to run
    during it. ``decide`` forgets the latch in a compute that finds the head away, and in the
    first compute after the head is back (``RoomInput.back``) if none did. Either way the
    returning head is read once, before any park is repeated.
    """
    return was is None and shared.accept_head_changes


def planned_mode(shared: Shared) -> str:
    """The mode the heads were planned in going into this compute: the shared mode as the last
    applied plan left it, or as it was when the plan began to drive the heads again after the
    Coordinator switch was off or a fixed standby park (``Shared.planned``).

    A decision judges each head against this mode, not against the shared mode it starts from
    (``Shared.mode``). The two differ after a person's pick on the shared-mode select, which
    changes the shared mode before any compute runs. The pick is then a switch for every head, as
    one this decision's own arbitration makes is: a head left on or parked under the old mode is
    read against the picked one (:func:`left_alone`). A person's turn-on at a head is read
    against the same stored mode (:func:`turned_on`), so the two never read a pick differently.
    """
    return arbitration_mode(shared.mode) if shared.planned is None else shared.planned


def parked_because(
    shared: Shared, *, kept: ParkedBecause | None, fan_only: bool, mode: str | None,
) -> ParkedBecause:
    """Why a room with the option that :func:`left_alone` does not leave alone this compute is
    parked.

    ``kept`` is what kept it from being left (:func:`kept_from_leaving`), if anything did;
    ``fan_only`` whether its head is kept in a person's fan_only (:func:`keeps_fan_only`); ``mode``
    the mode to check for lockout (None defaults to the mode the heads were planned in,
    :func:`planned_mode`).
    A lockout holds the head off. Otherwise the room waits for its next run to end or
    for a person to turn its head on in the shared mode. If :func:`left_alone` returns
    a different mode from the one arbitration chose, ``decide`` reports ``other_mode``.
    """
    if kept is not None:
        return kept
    if fan_only:
        return "fan_only"
    if locked_out(mode if mode in (MODE_COOL, MODE_HEAT) else planned_mode(shared), shared.limits):
        return "lockout"
    return "waiting_for_run"


def left_alone(
    room: RoomInput, shared: Shared, *, state: str, was: str | None, ended: str, seeded: bool,
) -> str | None:
    """The mode a room the plan may leave (:func:`may_leave`) is left alone in this compute, if
    the shared mode is decided to be that mode; None when it parks as any room does.

    ``was`` is the mode it was left alone in before this compute (None for none), ``ended`` the
    run its latch held before this compute (``""`` for none) and ``seeded`` whether its latch
    was seeded from the head now (:func:`_seed_latch`).

    A head left alone stays so, in the mode it was left in (``was``) or, where ``state`` is
    another mode, in ``state`` if its head already shows that one. This compares the room's own
    memory with the decided mode, so it holds however the mode came to change: by this
    decision's arbitration or by a person's pick on the select before it.

    Any other head is judged against the mode the heads were planned in (:func:`planned_mode`).
    On a switch from it, a head already showing ``state`` can stay in it. A run ending now or a
    fresh seed needs no turn-on. A previously parked head needs Accept changes at the head for
    that turn-on, and a turn-on MXZ did not decline (``RoomInput.declined``): one made during
    eco/away, a standby hold or a door/window pause, or with the Coordinator switch off, is not
    adopted when that ends either, so a head it put in ``state`` parks as it would with no
    switch.

    Without a switch, a room can enter when its run ends with its head showing the
    mode, or when a seed from the head (a resumed start, or a target write that forgot its
    latch) finds its head on in the mode with no run. So after a park it waits for its
    next run to end, or for a target write whose re-seed finds its head on in the shared mode
    (a person turned it on at the wall, or the park has not been reported yet): a target write
    forgets the latch, so it cannot tell a parked room from one in its run. MXZ never turns a
    parked head on to idle it.

    Never under the mode's lockout, and never a head in fan_only.
    """
    if room.head == MODE_FAN_ONLY:
        # A person's fan_only at the head takes it out (:func:`keeps_fan_only`).
        return None
    planned = planned_mode(shared)
    if was in (MODE_COOL, MODE_HEAT):
        mode = state if room.head == state else was
    elif state != planned and room.head == state and (
        ended == planned or seeded
        or (room.was_parked and shared.accept_head_changes and not room.declined)
    ):
        mode = state
    elif room.head == planned and (ended == planned or seeded):
        mode = planned
    else:
        return None
    return None if locked_out(mode, shared.limits) else mode


# Why a room MXZ was running is no longer run (:func:`stopped_because`).
type StoppedBecause = Literal[
    "not_driving", "disabled", "paused", "no_reading", "dry", "other_mode", "eco", "lockout",
    "at_target",
]


def stopped_because(
    room: RoomInput, shared: Shared, decided: RoomDecision, ran: str,
) -> StoppedBecause:
    """Why a room whose head ran in ``ran`` is not run by this compute, the first found.

    For the record a person reads afterwards (``last_change.ChangeLog``); nothing is decided
    from it. In order: the plan does not drive the heads (the Coordinator switch is off, or a
    standby hold parks them); the room is off; it is paused for its door or window; its
    reading can't be used; a person runs its head in Dry; it still has a run or a call, so the
    mode decided is the other one; eco idle holds it; ``ran``'s lockout holds it. With none of
    those the room has no call left: it is at its target.
    """
    checks: tuple[tuple[bool, StoppedBecause], ...] = (
        (not shared.drives, "not_driving"),
        (not room.enabled, "disabled"),
        (room.paused, "paused"),
        (not room.sensor_ok, "no_reading"),
        (room.dry, "dry"),
        (decided.engage in (MODE_COOL, MODE_HEAT), "other_mode"),
        (shared.limits.eco, "eco"),
        (locked_out(ran, shared.limits), "lockout"),
    )
    return next((why for held, why in checks if held), "at_target")


def locked_out(mode: str, limits: CallLimits) -> bool:
    """Whether ``mode``'s lockout holds it off, so no head is left on in it.

    A lockout ends a run short of the target, as eco does: a head left on would go on heating or
    cooling, by its own thermostat, a room the lockout holds off.
    """
    return limits.heat_lockout if mode == MODE_HEAT else limits.cool_lockout


def turned_on_alone(
    leavable: Collection[str], kept: Mapping[str, str], state: str, limits: CallLimits,
) -> frozenset[str]:
    """The rooms a person's turn-on at the head in the decided mode ``state`` leaves alone in it
    (owner decision Q2, Nov 30): each room the plan may leave this compute (``leavable``,
    :func:`may_leave`) that it does not leave alone already (``kept``), unless ``state``'s lockout
    holds it off. Such a room is satisfied with no run, so its head is parked, or kept in a
    person's fan_only.

    The plan still parks those heads: MXZ never turns a parked head on to idle it. A person who
    turns one on in ``state`` is read by :func:`adopt_head_change`, whose adoption puts the room in
    the left-alone memory, and the next compute keeps it (:func:`left_alone`). That reading is
    made from the room as it is when the head reports (:func:`turned_on`), which is this rule
    without waiting for a compute.
    """
    if locked_out(state, limits):
        return frozenset()
    return frozenset(slug for slug in leavable if slug not in kept)


def keeps_fan_only(room: RoomInput, *, was: str | None, kept: bool) -> bool:
    """Whether the plan keeps the head of a room it may leave (:func:`may_leave`) in a person's
    fan_only: one pressed at a head the plan left alone (``was``, the mode it was left alone
    in), or one the plan kept already (``kept``). It stays a manual pick until the room next
    needs conditioning: the head is neither put back in the shared mode nor parked, and the
    run's end leaves the room alone again. A fan_only of MXZ's own (the coil-dry run, the idle
    action) is on a parked head, so it is never kept.
    """
    return room.head == MODE_FAN_ONLY and (was is not None or kept)


def decide(
    rooms: Sequence[RoomInput],
    shared: Shared,
    latch: Mapping[str, str],
    startup: Mapping[str, str | None],
    left: Mapping[str, str] | None = None,
    kept_fan_only: Collection[str] = (),
) -> Decision:
    """Each room's demand and engage, and the shared mode they arbitrate to.

    It advances each room's engage latch, any pending startup seed, the mode each leave-alone
    room is left alone in (``left``, :func:`left_alone`) and the rooms whose head it keeps in a
    person's fan_only (``kept_fan_only``, :func:`keeps_fan_only`), and returns them with the
    decision. Such a room asks nothing of arbitration: no demand, no run.
    """
    latch = dict(latch)
    startup = dict(startup)
    left = dict(left or {})
    fan_only: set[str] = set()
    limits = asdict(shared.limits)
    decided: list[RoomDecision] = []
    entries: list[Demand] = []
    # The rooms running in the shared mode (runs_on), by slug in room order.
    running_rooms: list[str] = []
    coasted = False
    found: dict[str, str] = {}
    # A satisfied room casts no vote. Decide what to leave on once we know
    # which mode the other rooms chose, retaining the run before its latch changed.
    leavable: dict[str, tuple[RoomInput, str, bool]] = {}
    parked: dict[str, ParkedBecause] = {}
    # Arbitration starts from the shared mode as it is now. Each head is judged against the mode
    # it was planned in, which a pick on the select leaves behind (planned_mode).
    current = arbitration_mode(shared.mode)
    planned = planned_mode(shared)
    for i, room in enumerate(rooms):
        heat_band, cool_band = demand_bands(shared.demand_threshold, room.heat_drift, room.cool_drift)
        demand = room_call(
            temp=room.temp, target=room.target, enabled=room.enabled,
            heat_target=room.heat_target, cool_target=room.cool_target,
            sensor_ok=room.sensor_ok,
            heat_band=heat_band,
            cool_band=cool_band,
            neutral=DEMAND_NEUTRAL,
            **limits,
        )
        # A parked head back from an outage is read as a compute during the outage would have
        # left it to be read (may_be_on), with the room as it is now and the latch as it stood.
        # A run of its own that ends in this compute needs no re-read: its end with the head
        # showing the mode leaves it on (left_alone), and it still counts as a coast.
        held = "" if shared.away_changed else latch.get(room.slug, "")
        reread = (
            room.back and held != planned
            and may_be_on(shared, was=left.get(room.slug))
            and may_leave(
                room, shared, demand=demand, engage=room_engage(room, held or None, limits),
                dry=room.dry and not room.paused,
            )
        )
        seeded = _seed_latch(room, shared, latch, startup, reread=reread)
        prior_engage = latch.get(room.slug, "")
        if seeded and not prior_engage and room.leave_alone and room.head == planned:
            # A start forgot the memory, or a target write the latch; the seed found this head
            # on in the mode it was planned in with no run: it is on going into this compute, as
            # a left-alone head is.
            found[room.slug] = planned
        # A head already running the new call has completed the reversal.
        # The old latch would force a coast and park it for one compute.
        if room.leave_alone and demand in (MODE_HEAT, MODE_COOL) and room.head == demand:
            engage = demand
        else:
            prior = None if shared.away_changed else prior_engage or None
            engage = room_engage(room, prior, limits)
        if room.slug in latch:
            latch[room.slug] = engage if engage in (MODE_COOL, MODE_HEAT) else ""
        if room.leave_alone and not (room.enabled and room.sensor_ok):
            # This compute cannot judge a room with the option (disabled, or no usable
            # reading): it has no run, and it forgets its latch, so the first compute that can
            # judge it again reads its head (_seed_latch), as after a target write: a head left
            # on in the shared mode with no run is left alone, not parked (#198, #199).
            latch.pop(room.slug, None)
        # Door/window pause: a paused room has no call and no run. It never
        # votes, so it can neither keep nor turn the shared mode, and it doesn't
        # hold Resting mode off; its run starts afresh on resume.
        if room.paused:
            demand, engage = DEMAND_NEUTRAL, ENGAGE_SATISFIED
            if room.slug in latch:
                latch[room.slug] = ""
            prior_engage = ""
        # Allow Dry mode (never while paused): a person runs this head in dry,
        # so the room's temperature goal pauses (no call, no run). Its vote is
        # the dry below. Out of dry it starts afresh.
        dry = room.dry and not room.paused
        if dry:
            demand, engage = DEMAND_NEUTRAL, ENGAGE_SATISFIED
            if room.slug in latch:
                latch[room.slug] = ""
            prior_engage = ""
        # This room let go of a run and is now coasting: it is parked at the
        # idle action, and only a later compute may engage it again. A disabled
        # room (MODE_OFF) is not coasting.
        if prior_engage and engage == ENGAGE_SATISFIED:
            coasted = True
        if may_leave(room, shared, demand=demand, engage=engage, dry=dry):
            leavable[room.slug] = room, prior_engage, seeded
        elif room.leave_alone:
            parked[room.slug] = parked_because(
                shared, kept=kept_from_leaving(room, shared, demand=demand, engage=engage, dry=dry),
                fan_only=False, mode=left.get(room.slug),
            )
        # A tripped floor is this disabled room's engage (the latch stays
        # untouched: it belongs to the room's own enabled runs).
        if room.floor is not None:
            engage = room.floor
        # A dry head runs the outdoor unit the cooling way: a cool vote at
        # hands-off rank, whatever the room's Safety priority sensor says, and
        # none at all under a cool lockout.
        dry_vote = MODE_COOL if dry and not shared.limits.cool_lockout else None
        held_demand = demand if room.holds else DEMAND_NEUTRAL
        held_engage = engage if room.holds or room.floor is not None else ENGAGE_SATISFIED
        entries.extend(
            arbitration_entries(
                demand=held_demand, vote=room.vote, safety=room.safety, index=i,
                floor=room.floor, dry=dry_vote, boost=room.boost,
            )
        )
        decided.append(RoomDecision(demand, engage, held_demand, held_engage, dry_vote))
        if vouched_run(room, shared, startup, dry=dry):
            # The record vouches for a run in the shared mode this room's head has not shown
            # yet: it runs on if it would with that run in its latch.
            prior_run, run = current, room_engage(room, current, limits)
        else:
            prior_run, run = prior_engage, held_engage
        if runs_on(prior_run, run, current):
            running_rooms.append(room.slug)

    held_engages = [room.held_engage for room in decided]
    allowed = shared.elapsed is None or shared.elapsed >= shared.hold
    engaged = any(e in (MODE_COOL, MODE_HEAT) for e in held_engages)
    # A room still running to its target in the shared mode keeps it from
    # Resting mode until it gets there (logic.arbitrate).
    running = current in held_engages

    calls = [room.held_demand for room in decided]

    def settle(demands: list[Demand]) -> tuple[Grant, bool, bool]:
        """The grant for ``demands``, whether finish-first keeps a call out (the wait clock
        runs), and whether the starvation cap lets it in.

        A run under way keeps the mode from an ordinary call for the other mode. That is what
        keeps the call out only where the arbitration without it answers otherwise; then the
        wait clock runs, and the cap may let the call in. Anywhere else the arbitration as it
        was decides, unchanged.
        """
        def grant_for(finish: bool) -> Grant:
            return arbitrate(
                demands, engaged=engaged, current=current, allowed=allowed,
                resting=shared.resting, running=running, finish=finish,
            )

        plain = grant_for(False)
        if not running_rooms:
            return plain, False, False
        finished = grant_for(True)
        if finished.direction == plain.direction:
            return plain, False, False
        if cut_in(rooms, calls, shared, current=current):
            return plain, True, True
        return finished, True, False

    grant, waiting, cut = settle(entries)
    standing = bool(running_rooms) and any(finish_holds(d, current) for d in entries)
    # Comfort priority earned the answer only if the same compute with
    # every boost at 0 answers differently. Run only when one counts.
    by_comfort = any(comfort_boost(d) > 0 for d in entries) and settle(
        [replace(d, boost=0.0) for d in entries],
    )[0].direction != grant.direction
    state, by_votes = grant.direction, grant.read_only
    if (
        not by_votes and shared.by_votes and state != current
        and not any(
            c in (MODE_COOL, MODE_HEAT)
            for c in (*(room.demand for room in decided), *(room.engage for room in decided))
        )
    ):
        by_votes = True
    kept: dict[str, str] = {}
    for slug, (room, prior_engage, seeded) in leavable.items():
        was_in = left.get(slug)
        away = room.head is None or room.head in UNAVAILABLE_STATES
        if away:
            # A head left on in the old mode may have reported the new one
            # just before going offline. The old mode no longer warrants a
            # park. Read the first fresh report before leaving it on again.
            if was_in not in (None, state) and room.last_visible == state:
                latch.pop(slug, None)
                parked[slug] = parked_because(shared, kept=None, fan_only=False, mode=state)
                continue
            if prior_engage == planned or may_be_on(shared, was=was_in):
                # A run may have ended offline, or a parked head may now be on.
                latch.pop(slug, None)
        alone_in = left_alone(room, shared, state=state, was=was_in, ended=prior_engage, seeded=seeded)
        if alone_in is not None:
            if alone_in == state:
                kept[slug] = state
            else:
                parked[slug] = "other_mode"
            continue
        if keeps_fan_only(room, was=was_in, kept=slug in kept_fan_only):
            fan_only.add(slug)
        parked[slug] = parked_because(
            shared, kept=None, fan_only=slug in fan_only, mode=state if room.head == state else was_in,
        )
    # The rooms left alone going into this compute, a head a seed found left on included.
    was = {**found, **{room.slug: left[room.slug] for room in rooms if room.slug in left}}
    ended = frozenset(slug for slug in was if slug not in kept)
    # A room taken out of left alone parks: the coast follow-up re-sends the park to a head
    # still showing the old mode (STATE-MACHINES.md SM-5).
    coasted = coasted or bool(ended)
    floors = [room.floor for room in rooms]
    asked = [
        *(room.held_demand for room in decided),
        *(room.vote for room in rooms),
        *(room.dry_vote for room in decided),
        *floors,
    ]
    return Decision(
        rooms=tuple(decided),
        latch=latch,
        startup=startup,
        coasted=coasted,
        state=state,
        by_votes=by_votes,
        by_safety=grant.by_safety,
        by_comfort=by_comfort,
        by_floor=state in floors,
        # Both directions physically asked of the one outdoor unit, a hands-off
        # head's and a floor's included (a room whose head's vote expired asks
        # nothing any more).
        standoff=MODE_COOL in asked and MODE_HEAT in asked,
        allowed=allowed,
        left_alone=kept,
        # A flip with a head left alone in the old mode reverses a head MXZ put there.
        left_alone_reversed=state != current and current in was.values(),
        left_alone_ended=ended,
        kept_fan_only=frozenset(fan_only),
        alone_if_turned_on=turned_on_alone(leavable, kept, state, shared.limits),
        waiting=waiting,
        standing=standing,
        cut_in=cut,
        waiting_rooms=frozenset(
            room.slug for room, d in zip(rooms, decided, strict=True)
            if d.held_demand in (MODE_COOL, MODE_HEAT) and d.held_demand != current
            and not room.safety
        ) if waiting and not cut else frozenset(),
        waiting_for=tuple(running_rooms) if waiting and not cut else (),
        running_rooms=tuple(running_rooms),
        parked_because=parked,
    )


@dataclass(frozen=True, slots=True)
class ModeWriteBack:
    """What one plan's mode does to the shared mode and its record."""

    mode: str
    by_votes: bool
    # The shared mode changed: the shared-mode select re-renders.
    changed: bool
    # Start the hold.
    stamp: bool
    # Write the record.
    record: bool


def mode_write_back(
    mode: str,
    by_votes: bool,
    *,
    state: str,
    by_hands_off: bool,
    calls: Collection[str],
    resting: str | None,
    reversed_left_alone: bool = False,
) -> ModeWriteBack:
    """The shared mode ``mode`` (set by votes alone if ``by_votes``) after a plan for ``state``.

    ``calls`` is every room's engage and demand in that plan. Stamp the flip only on
    a real mode change (cool<->heat). A flip only hands-off heads asked for is not
    one the coordinator caused, so it starts no dwell (see logic.arbitrate()), unless it
    takes a head left alone in the old mode out of it (``reversed_left_alone``): that head is
    coordinated, and the flip reverses the outdoor unit under it. Once
    a coordinated room runs in that mode, the mode is ours: stamp it then, as if
    that room had flipped it, so the next reversal is dwelled. The vote's undoing
    (back to the resting bias) starts no dwell either, but leaves a mode that owes
    the vote nothing: a run there is no flip.
    """
    if state != mode:
        return ModeWriteBack(
            mode=state,
            by_votes=by_hands_off and state != resting,
            changed=True,
            stamp=not by_hands_off or reversed_left_alone,
            record=True,
        )
    if by_votes and state in calls:
        return ModeWriteBack(
            mode=mode,
            by_votes=False,
            changed=False,
            stamp=True,
            record=True,
        )
    return ModeWriteBack(mode=mode, by_votes=by_votes, changed=False, stamp=False, record=False)


def mode_change_stamp(stored: float | None, now: float, wall: float) -> float | None:
    """The stamp on MXZ's clock, read as ``now``, for a stored wall-clock change time.

    ``wall`` is the wall clock read at the same start. The gate itself runs on
    the monotonic clock (an NTP step inside one run must not move it), so the
    stored time becomes "this many seconds ago" on that clock once, at startup.
    A stored time in the future (the clock was set back, or it ran ahead when
    the change was written) counts as now: the hold is then the full window
    from this start, never longer.
    """
    if stored is None:
        return None
    ago = max(0.0, wall - stored)
    return now - ago


@dataclass(frozen=True, slots=True)
class ModeStamp:
    """A real mode change, stamped: ``at`` on the monotonic clock and ``wall`` on the wall
    clock, and the hold-end wakeup it arms (None: a retired coordinator arms none)."""

    at: float
    wall: float
    hold_end: Arm | None


def stamp_mode_change(
    clock: Callable[[], float], wall: Callable[[], float], *, retired: bool, hold: float
) -> ModeStamp:
    """A real mode change happens now (:attr:`ModeWriteBack.stamp`): the hold starts.

    ``clock`` and ``wall`` read the clocks, in that order. The hold-end wakeup is armed for the
    hold left as the clock reads it again, the comparison the gate makes (``hold``, the
    hold's length). Its end only redraws the thermostats.
    """
    at = clock()
    when = wall()
    if retired:
        return ModeStamp(at=at, wall=when, hold_end=None)
    return ModeStamp(
        at=at, wall=when, hold_end=hold_end_arm(max(0.0, hold - (clock() - at)), retired=False),
    )


@dataclass(frozen=True, slots=True)
class SetpointSettings:
    """How a head's setpoints are built, in the system unit (see logic.setpoints).

    ``step`` is the system's target step; a head whose room has its own
    (``ApplyHead.grid``) builds them on that.
    """

    clamp_min: float
    clamp_max: float
    band: float
    step: float
    eco_cool_max: float
    eco_heat_min: float


@dataclass(frozen=True, slots=True)
class HeadCommand:
    """What one apply queues for a head."""

    mode: str
    low: float
    high: float
    # How far the room sits outside its range: the fan boost's distance.
    delta: float
    # The engage the delivery's fan step follows; None for a floor run, which
    # never writes the head's fan.
    fan: str | None
    # The setpoint a head parked off shows its room's target with (``grid.parked_setpoint_call``);
    # None for every other command (:func:`head_command` says which).
    parked_target: float | None = None


@dataclass(frozen=True, slots=True)
class LastRun:
    """The head's last run becomes ``run`` (its act and the clock reading it was sent at): the
    coil-dry memory the coil-dry run counts from."""

    run: tuple[str, float]


@dataclass(frozen=True, slots=True)
class DryNotice:
    """People are told, once, that the head's Dry is parked for another room's heat."""


@dataclass(frozen=True, slots=True)
class FanRead:
    """The head's fan is read for ``act`` (``fan_latch.fan_read``): MXZ sends it no fan, and a
    person's pick on it is kept."""

    act: str


@dataclass(frozen=True, slots=True)
class HandBack:
    """A released hands-off room's hand-back, if one is owed, is queued (P3)."""


@dataclass(frozen=True, slots=True)
class Landed:
    """The parking hands-off head has landed: it is someone else's now."""


@dataclass(frozen=True, slots=True)
class Queue:
    """``command`` is queued for the head; ``taken``: the floor expects it over a person's run."""

    command: HeadCommand
    taken: bool = False


# What a parking read (IdlePark.steps) or a delivery's note (DeliverySteps.note) does to a
# head's coil-dry memory: its last run kept, its coil-dry wakeup armed or cancelled.
type MemoryStep = LastRun | Arm
# One thing an apply does at one head (HeadApply.steps).
type HeadStep = MemoryStep | DryNotice | FanRead | HandBack | Landed | Queue


def idle_park(
    idle_action: str,
    last_run: tuple[str, float] | None,
    coil_dry_seconds: float,
    clock: float,
) -> tuple[str, float | None]:
    """The parking mode (fan_only|off) for a non-running head now, and the seconds
    its coil-dry run has left (None when none is owed).

    ``off_after_dry`` resolves per head from its last run (``last_run``, the mode
    and the clock reading it was sent at): off immediately unless the head was
    actively COOLING within the coil-dry window (a wet coil sealed behind closed
    vanes is what grows the smell), in which case it dwells in fan_only until the
    coil-dry clock runs out. The dwell is a clock comparison, so a restart can
    never strand a head in fan_only.
    """
    if idle_action == IDLE_ACTION_OFF:
        return MODE_OFF, None
    if idle_action != IDLE_ACTION_OFF_AFTER_DRY:
        return MODE_FAN_ONLY, None
    if last_run is None or last_run[0] != MODE_COOL:
        return MODE_OFF, None  # heat leaves no wet coil; never-ran owes no dwell
    remaining = coil_dry_seconds - (clock - last_run[1])
    if remaining <= 0:
        return MODE_OFF, None
    return MODE_FAN_ONLY, remaining


def rebuilt_last_run(shown: str | None, clock: float) -> tuple[str, float] | None:
    """A head's last run after a restart, rebuilt from the mode it shows (``shown``).

    A head seen still cooling was cooling until the restart; one seen in fan_only may be
    mid-dwell. Both owe the full coil-dry run from now, erring a few minutes toward coil dry,
    never stranding the head (the clock runs out regardless). Off, heat, no state and
    unavailable owe nothing.
    """
    if shown in (MODE_COOL, MODE_FAN_ONLY):
        return (MODE_COOL, clock)
    return None


@dataclass(frozen=True, slots=True)
class IdlePark:
    """A non-running head's parking mode and what it does to the coil-dry memory.

    ``seeded``: the last run rebuilt from what the head shows, to keep. ``arm``: the coil-dry
    wakeup to arm, None when none is owed or one is already armed.
    """

    idle: str
    seeded: tuple[str, float] | None
    arm: Arm | None

    @property
    def steps(self) -> tuple[MemoryStep, ...]:
        """What reading this park does, in order: the rebuilt memory kept, then the wakeup."""
        return (
            *((LastRun(self.seeded),) if self.seeded is not None else ()),
            *((self.arm,) if self.arm is not None else ()),
        )


def idle_for(
    head: Hashable,
    idle_action: str,
    last_run: tuple[str, float] | None,
    shown: str | None,
    coil_dry_seconds: float,
    clock: float,
    *,
    dry_waiting: bool,
) -> IdlePark:
    """:func:`idle_park` for one head (key ``head``), with its memory rebuilt after a restart.

    For ``off_after_dry`` a head with no last run on record has it rebuilt from what it shows
    (``rebuilt_last_run``). A coil-dry run with time left gets one wakeup just after its end,
    unless one is armed (``dry_waiting``): the stamp doesn't move while idle, and the wakeup
    only makes the end prompt.
    """
    seeded = None
    if last_run is None and idle_action == IDLE_ACTION_OFF_AFTER_DRY:
        seeded = last_run = rebuilt_last_run(shown, clock)
    idle, coil_dry = idle_park(idle_action, last_run, coil_dry_seconds, clock)
    arm = None
    if coil_dry is not None and not dry_waiting:
        arm = Arm("dry", head, coil_dry_delay(coil_dry))
    return IdlePark(idle=idle, seeded=seeded, arm=arm)


def no_parked_setpoint(*, enabled: bool, eco: bool, inhibited: bool) -> bool:
    """Whether a room's switches give its head parked off no setpoint (:func:`head_command`): the
    room disabled (a hands-off room too, and a room whose thermostat was turned off), eco, or a
    standby hold."""
    return not enabled or eco or inhibited


def wants_no_setpoint(
    *, coordinator: bool, paused: bool, enabled: bool, eco: bool, inhibited: bool,
) -> bool:
    """Whether a room wants no setpoint of its head, by the switches as they read now, whatever
    its plan: the Coordinator switch off (:func:`apply_gate`), a door/window pause
    (:func:`_head_apply`), or :func:`no_parked_setpoint`. A report of the head reads this at
    once: the refresh a switch asks for can wait out the request cooldown.
    """
    return not coordinator or paused or no_parked_setpoint(
        enabled=enabled, eco=eco, inhibited=inhibited,
    )


def head_command(
    *,
    engage: str,
    floor_run: tuple[str, float] | None,
    temp: float | None,
    enabled: bool,
    mode: str,
    idle: str,
    eco: bool,
    target: float,
    heat_target: float,
    cool_target: float,
    taken: tuple[float, float] | None,
    settings: SetpointSettings,
    drift: tuple[float, float],
    grid: Grid | None = None,
    inhibited: bool = False,
    dry: bool = False,
) -> HeadCommand:
    """The mode, setpoints, range delta, fan step and parked target one head is sent for the plan.

    ``engage`` and ``temp`` are the plan's room (its engage, and the reading it
    shows: None when rejected); ``mode`` is the plan's shared mode and ``idle`` the
    head's parking mode (:func:`idle_park`). ``floor_run`` is a tripped floor's
    want and its clear line; ``taken`` the low and high of a person's own run in
    the floor's direction that the run took over (P10). ``inhibited`` is a standby
    hold and ``dry`` an Allow Dry room's Dry being parked.

    A head parked off in an enabled room that is not off (a satisfied room, or a
    standoff loser) gets a parked target: the setpoint a running head would get in
    the shared mode, the high edge in cool and the low edge in heat (Cool to and
    Heat to in a dual-setpoint room). Not in a floor run, eco, a standby hold or a
    Dry park, where the head is off for another reason.
    """
    if not enabled:
        # A disabled room never idles in fan_only: a floor waiting out the mode
        # is held off. (Without a floor, engage is off and decides first.)
        idle = MODE_OFF
    act = head_action(engage=engage, mode=mode, eco=eco, idle=idle)
    if floor_run is not None:
        target = floor_run[1]
    elif eco:
        heat, cool = eco_clear_edges(settings.eco_heat_min, settings.eco_cool_max, *drift)
        target = cool if mode == MODE_COOL else heat
    comfort = floor_run is None and not eco
    low, high = setpoints(
        mode=mode,
        target=target,
        heat_target=heat_target if comfort else None,
        cool_target=cool_target if comfort else None,
        eco=eco and floor_run is None,
        clamp_min=settings.clamp_min,
        clamp_max=settings.clamp_max,
        band=settings.band,
        step=grid.target_step if grid else settings.step,
        eco_snap=grid.eco_target if grid else None,
    )
    if floor_run is not None and taken is not None:
        # A run taken over from a person's own heat keeps their setpoints where
        # those are warmer than the clear line's (cooler, for a ceiling over
        # their cool) (P10): their latest, if they changed them during the run
        # (P15).
        keep = max if floor_run[0] == MODE_HEAT else min
        low, high = keep(low, taken[0]), keep(high, taken[1])
    # How far the room sits outside its range (off its target, for a single
    # target, where the range is the target itself).
    delta = 0.0 if temp is None else range_delta(temp=temp, low=heat_target, high=cool_target)
    # A floor delivery takes the fan-free path (engage None, as the standby park
    # does): mode and setpoint only, so a manual fan pick is kept and MXZ never
    # writes this head's fan.
    parked = (
        act == MODE_OFF and engage != MODE_OFF and floor_run is None
        and not no_parked_setpoint(enabled=enabled, eco=eco, inhibited=inhibited) and not dry
    )
    return HeadCommand(
        mode=act, low=low, high=high, delta=delta, fan=engage if floor_run is None else None,
        parked_target=(high if mode == MODE_COOL else low) if parked else None,
    )


@dataclass(frozen=True, slots=True)
class CoilDryMemory:
    """A head's coil-dry memory: its last run (None when none is kept) and whether its coil-dry
    wakeup is armed."""

    last_run: tuple[str, float] | None
    waiting: bool


@dataclass(frozen=True, slots=True)
class ApplyHead:
    """One room's head as an apply reads it, when the apply reaches it.

    ``settling`` is whether a change made at the head still holds it (``holds_change``) and
    ``coil_dry`` the head's coil-dry memory. Both are called only when the apply reaches them,
    in that order: reading ``settling`` can rebuild that memory and arm its wakeup (``planned``
    reads the head's idle park), and a gate before either leaves both unread. ``head`` is the
    state the head shows (None for none), ``hands_off`` the room's hands-off phase,
    ``released`` whether its parking head has landed, ``busy`` whether a delivery runs on it,
    ``startup`` whether its mode at the start is still awaited (its startup seed waits, or it
    has shown no mode since the start and its room is on or a turn-on waits). ``floor_clear`` is a tripped floor's clear line
    (None without a floor want) and ``taken_over`` the person's run a floor run took over.
    ``grid`` supplies the room and native steps, or None for the system step.
    """

    climate_id: str
    vane_kick: bool
    settling: Callable[[], bool]
    paused: bool
    head: str | None
    hands_off: str | None
    released: bool
    busy: bool
    startup: bool
    enabled: bool
    target: float
    heat_target: float
    cool_target: float
    floor_clear: float | None
    taken_over: tuple[str, float, float] | None
    coil_dry: Callable[[], CoilDryMemory]
    grid: Grid | None = None
    turn_on_waits: bool = False


@dataclass(frozen=True, slots=True)
class ApplyShared:
    """What every head's apply reads.

    ``standby`` is the mode a fixed standby park sends every head (None when none parks them).
    ``mode``, ``by_votes`` and ``resting`` are what the write-back reads: the shared mode now,
    whether votes alone set it, and Resting mode.
    """

    retired: bool
    coordinator: bool
    standby: str | None
    inhibited: bool
    eco: bool
    idle_action: str
    coil_dry_seconds: float
    clock: float
    settings: SetpointSettings
    mode: str
    by_votes: bool
    resting: str | None


@dataclass(frozen=True, slots=True)
class HeadApply:
    """What one apply does at one head: ``steps``, performed in order.

    ``skip`` says why the head gets nothing more than its steps (``vane_kick``, ``settling``,
    ``paused``: a paused head with no state, ``unavailable``: a head with no state whose mode
    at the start is awaited, ``handback``: a released hands-off room's hand-back, if any, is all
    it gets, ``landed``: a parking hands-off head is off, ``dry``: a person's Dry is held); None
    for a head that is sent its command.
    """

    climate_id: str
    skip: str | None = None
    steps: tuple[HeadStep, ...] = ()


_VALID_ENGAGES = (MODE_COOL, MODE_HEAT, ENGAGE_SATISFIED, MODE_OFF)
# A paused head's off: the queue call _apply made, with no delta and no fan step.
_PAUSE_OFF = HeadCommand(mode=MODE_OFF, low=0.0, high=0.0, delta=0.0, fan=None)


def owes_coil_dry(room: RoomPlan, head: ApplyHead, state: str, *, eco: bool) -> bool:
    """Whether this apply's park of a leave-alone room's head owes the full coil-dry run from
    now: the option acts for the room and it is not left alone (``leave_alone_status``
    ``"parked"``), or this compute is the guard stop that took it out of left alone
    (``RoomPlan.left_alone_ended``); its head shows cool; and it parks at its idle action (not
    run in the plan's ``state``). Any such park counts, whichever compute ended left alone: one
    whose apply skipped the head (Coordinator off, a hold, a head unavailable) leaves the
    run owed to the next. A head that may not be left on, or one the guard stopped, parks from
    its last run, as without the option. A disabled room, eco and a door/window pause park off
    at once, as for any room."""
    return (
        room.leave_alone and (room.leave_alone_status == "parked" or room.left_alone_ended)
        and head.head == MODE_COOL and head.enabled
        and room.engage not in (MODE_OFF, state)
        and not (eco and room.engage == ENGAGE_SATISFIED)
    )


def _head_apply(
    room: RoomPlan, head: ApplyHead, state: str, shared: ApplyShared
) -> HeadApply:
    """One head's part of an apply: its gates in order, then its idle park and command."""
    cid = head.climate_id
    if head.vane_kick:
        return HeadApply(cid, skip="vane_kick")  # mid vane-kick: left alone until it finishes
    if head.settling():
        return HeadApply(cid, skip="settling")  # a change made at the head is holding
    if head.paused:
        # Door/window pause: straight to off (no coil-dry run, no fan, setpoint or vane
        # write), and only to a head that has a state. A person's fan pick on the off head is
        # still read, so it is kept for the resume.
        if head.head is None or head.head in UNAVAILABLE_STATES:
            return HeadApply(cid, skip="paused")
        return HeadApply(cid, steps=(FanRead(MODE_OFF), Queue(_PAUSE_OFF)))
    if head.hands_off in ("parking", "released") and not shared.inhibited:
        # (A floor run skips all of this: the head is MXZ's for the run. Any standby hold,
        # eco included, holds it off like any disabled room.)
        if head.released:
            # A floor run ended on a head a person was already running that way: theirs
            # again, as they had it (P3). Its off landed: the head is someone else's now.
            return HeadApply(cid, skip="handback", steps=(HandBack(),))
        if head.head == MODE_OFF and not head.busy:
            return HeadApply(cid, skip="landed", steps=(Landed(),))
        # Otherwise the ordinary disabled path below sends off again.
    if head.startup and (head.head is None or head.head in UNAVAILABLE_STATES):
        # Do not make up the missing startup mode with a park or write of MXZ's. A known
        # head still follows sensor-failure parking.
        return HeadApply(cid, skip="unavailable")
    memory = head.coil_dry()
    last_run = memory.last_run
    steps: list[HeadStep] = []
    left = room.left_alone == state
    calling = room.leave_alone_status == "parked" and room.engage == state and room.floor_want is None
    # When the reading recovers at target, the earlier safety park no
    # longer applies. Wait for the same report that will seed the latch.
    waiting = room.leave_alone_reason == "waiting_for_run"
    # A witnessed turn-on supersedes the old disable even if the timer
    # has ended and the press must wait for a report before adoption.
    press = head.turn_on_waits and room.floor_want is None and room.sensor_health not in HEALTH_UNHEALTHY
    if (left or calling or waiting or press) and (head.head is None or head.head in UNAVAILABLE_STATES):
        # HA drops a run command to an unavailable head. Counting it as a
        # write would hide a later remote turn-on as an echo. The reconnect
        # requests a new plan with the real mode, setpoint and fan speed.
        return HeadApply(cid, skip="unavailable")
    if owes_coil_dry(room, head, state, eco=shared.eco):
        # A head left alone in cool has been cooling until now, on its own: its park owes the
        # full coil-dry run from now, as leaving Dry does.
        last_run = (MODE_COOL, shared.clock)
        steps.append(LastRun(last_run))
    dry = room.dry_state
    if dry is not None:
        if head.head == MODE_DRY:
            # Dry wets the coil as cooling does: whenever the head leaves dry, the coil-dry
            # run is owed from then. (A Dry picked on the thermostat and not reported yet
            # hasn't.)
            last_run = (MODE_COOL, shared.clock)
            steps.append(LastRun(last_run))
        if dry == "held":
            # A person's dry: no mode, setpoint, fan or vane write.
            return HeadApply(
                cid, skip="dry", steps=(*steps, Arm("dry", cid, None), FanRead(MODE_DRY)),
            )
        # Another room won heat: park it at its idle action below, once told. Dry is never
        # sent back.
        steps.append(DryNotice())
    # A left-alone head idles in the shared mode at a run's setpoints, its fan handed back, and a
    # person's fan_only the plan keeps stays as it is: no park is read for either.
    kept = state if left else MODE_FAN_ONLY if room.kept_fan_only else None
    park = IdlePark(idle=kept, seeded=None, arm=None) if kept else idle_for(
        cid, shared.idle_action, last_run, head.head, shared.coil_dry_seconds, shared.clock,
        dry_waiting=memory.waiting,
    )
    floor = room.floor_want
    floor_run = None
    if floor:
        if head.floor_clear is None:
            raise ValueError(f"{cid}: a floor want needs its clear line")
        floor_run = (floor, head.floor_clear)
    taken = head.taken_over if floor == state else None
    command = head_command(
        engage=room.engage,
        floor_run=floor_run,
        temp=room.temp,
        enabled=head.enabled,
        mode=state,
        idle=park.idle,
        eco=shared.eco,
        target=head.target,
        heat_target=head.heat_target,
        cool_target=head.cool_target,
        taken=None if taken is None else (taken[1], taken[2]),
        drift=(room.drift_heat, room.drift_cool),
        settings=shared.settings,
        grid=head.grid,
        inhibited=shared.inhibited,
        dry=dry is not None,
    )
    return HeadApply(cid, steps=(*steps, *park.steps, Queue(command, taken=taken is not None)))


def planned_act(
    *,
    active: str | None,
    paused: bool,
    state: str | None,
    engage: str | None,
    enabled: bool,
    eco: bool,
    idle: Callable[[], str],
    left: str | None = None,
    kept_fan_only: bool = False,
) -> str | None:
    """The mode the plan wants a head in now; None when no plan says.

    ``active`` is the act of a delivery running on the head: a newer decision may already be
    published while the head still reports an older operation, and the delivery owns its
    writes. A paused room's head is off by plan, never drift. Otherwise the plan's (``state``,
    the room's ``engage``; None for a head no room of the plan runs) as the apply would send it,
    a disabled room parking off. ``idle`` is the head's parking mode (:func:`idle_for`), read
    for any room the plan runs, as the apply reads it, except a room the plan leaves alone in
    its mode (``left``, the plan's, never the head's), whose idle is the shared mode, and a room
    whose head the plan keeps in a person's fan_only (``kept_fan_only``), whose idle is fan_only.
    """
    if active is not None:
        return active
    if paused:
        return MODE_OFF
    if state not in (MODE_COOL, MODE_HEAT) or engage is None:
        return None
    if engage not in _VALID_ENGAGES:
        return None
    parked = state if left == state else MODE_FAN_ONLY if kept_fan_only else idle()
    return head_action(engage=engage, mode=state, eco=eco, idle=parked if enabled else MODE_OFF)


def apply_gate(plan: Plan, shared: ApplyShared) -> str | None:
    """Why an apply leaves the plan unapplied, in the order the gates run: this coordinator
    ``retired``, the Coordinator switch off (``coordinator_off``: the heads are left
    untouched), a fixed ``standby`` park (every head is sent its park mode instead), a plan
    ``not_ready`` and an engage this does not know (``unknown_engage``). None: the plan is
    applied."""
    if shared.retired:
        return "retired"
    if not shared.coordinator:
        return "coordinator_off"
    if shared.standby is not None:
        return "standby"
    if plan.state not in (MODE_COOL, MODE_HEAT):
        return "not_ready"
    if any(room.engage not in _VALID_ENGAGES for room in plan.rooms):
        return "unknown_engage"
    return None


def apply_plan(
    plan: Plan, heads: Iterable[ApplyHead], shared: ApplyShared
) -> Iterator[HeadApply | ModeWriteBack]:
    """What one apply does, in the order it is done: each head's part in room order, then the
    plan's mode write-back.

    ``heads`` is read one head at a time, as the apply reaches it, and each part is decided only
    once the part before it has been taken: the caller performs a part before asking for the
    next, so a head's gates read what the heads before it left (reading a head's ``settling``
    can arm its coil-dry wakeup). For a fixed standby park (:func:`apply_gate`) each head is
    sent the park mode, mode only (never the fan machinery, so a manual fan hold survives the
    hold), except one mid vane-kick, and nothing is written back. For any other gate nothing is
    done. The write-back comes after every head's part and before any head is sent anything:
    the heads' commands are only queued until then.
    """
    gate = apply_gate(plan, shared)
    if gate == "standby" and shared.standby is not None:
        park = HeadCommand(mode=shared.standby, low=0.0, high=0.0, delta=0.0, fan=None)
        for head in heads:
            if head.vane_kick:
                yield HeadApply(head.climate_id, skip="vane_kick")
            else:
                yield HeadApply(head.climate_id, steps=(Queue(park),))
        return
    if gate is not None:
        return
    state = plan.state
    for room, head in zip(plan.rooms, heads):
        yield _head_apply(room, head, state, shared)
    yield mode_write_back(
        shared.mode,
        shared.by_votes,
        state=state,
        by_hands_off=plan.mode_by_hands_off,
        calls=(*(room.engage for room in plan.rooms), *(room.demand for room in plan.rooms)),
        resting=shared.resting,
        reversed_left_alone=plan.left_alone_reversed,
    )


@dataclass(frozen=True, slots=True)
class DeliverySteps:
    """What one head's delivery does besides its mode and setpoints.

    ``handback``: the fan goes back to auto before the mode, on the way to off.
    ``last_run``: the act is the head's last run, which the coil-dry run counts from.
    ``ends_coil_dry``: the act ends a coil-dry run's wakeup.
    ``fan_machinery``: the delivery has a fan step at all (not a fixed standby
    park or a floor); :meth:`fan` says which.
    """

    handback: bool
    last_run: bool
    ends_coil_dry: bool
    fan_machinery: bool

    @property
    def order(self) -> tuple[str, ...]:
        """The delivery's steps at a local head, in order.

        ``"note"``: the coil-dry note (:meth:`note`). ``"handback"``, only
        with a hand-back: the fan back to auto (the fan boost step for fan_only). ``"setpoints"``:
        the mode and setpoints. ``"fan"``, only with fan machinery: :meth:`fan`, which reads
        the standby hold again when it runs. After each step that writes to the head, the
        delivery stops if it is no longer owned.
        """
        return (
            "note",
            *(("handback",) if self.handback else ()),
            "setpoints",
            *(("fan",) if self.fan_machinery else ()),
        )

    def note(self, head: Hashable, act: str, at: float) -> tuple[MemoryStep, ...]:
        """The coil-dry note: what sending ``head`` ``act`` at ``at`` does to its coil-dry
        memory, in order. ``act`` becomes its last run, then its coil-dry wakeup is cancelled."""
        return (
            *((LastRun((act, at)),) if self.last_run else ()),
            *((Arm("dry", head, None),) if self.ends_coil_dry else ()),
        )

    def fan(self, *, inhibited: bool) -> str | None:
        """The step after the mode and setpoints.

        ``"drop_rung"`` after a hand-back (the ladder starts from the bottom
        next run), ``"boost"`` (the fan boost step for the act) outside a
        standby hold, or None (no fan step). ``inhibited`` is the standby hold
        as read when this step runs. A local head reads it again after its mode
        write returns, so a hold that starts or ends during the write decides
        this step, while the hand-back, decided before the write, stands.
        """
        if not self.fan_machinery:
            return None
        if self.handback:
            return "drop_rung"
        return None if inhibited else "boost"


def delivery_steps(
    act: str,
    engage: str | None,
    *,
    idle_action: str,
    eco: bool,
    inhibited: bool,
    head_state: str | None,
) -> DeliverySteps:
    """What a delivery of ``act`` does at its head besides the mode and setpoints.

    ``engage`` None is a fixed standby park or a floor: no coil-dry note and no
    fan machinery. ``head_state`` is the state the head shows, None for none.

    A run (:func:`conditioning`) is the head's last run, and anything but fan_only ends a
    coil-dry run's wakeup. The fan goes back to auto before an off only on a
    head that is on now, parked off by the plan (an idle action other than
    fan_only, a room that is not off), outside eco and a standby hold
    (``inhibited``, as read before the delivery's first write). A local head is
    sent the hand-back, then the mode and setpoints, then the fan step
    (:meth:`DeliverySteps.fan`); a cloud head's batch carries the same decisions.
    """
    if engage is None:
        return DeliverySteps(
            handback=False, last_run=False, ends_coil_dry=False, fan_machinery=False,
        )
    handback = (
        act == MODE_OFF and idle_action != IDLE_ACTION_FAN_ONLY
        and engage != MODE_OFF and not eco and not inhibited
        and head_state is not None and head_state not in (MODE_OFF, *UNAVAILABLE_STATES)
    )
    return DeliverySteps(
        handback=handback,
        last_run=conditioning(act, engage),
        ends_coil_dry=act != MODE_FAN_ONLY,
        fan_machinery=True,
    )


def setpoint_field(mode: str, *, features: int | None, cloud: bool) -> str | None:
    """The head setpoint that carries the room's target in the mode the head shows.

    The one MXZ writes: the high edge in cool, the low edge in heat, or the one
    setpoint of a head without a range (``features`` lacks
    ``TARGET_TEMPERATURE_RANGE``, 2) or of a cloud head. None off heat and cool.
    """
    if mode not in (MODE_COOL, MODE_HEAT):
        return None
    if cloud or not int(features or 0) & 2:
        return "temperature"
    return "target_temp_high" if mode == MODE_COOL else "target_temp_low"


def head_moved(
    *,
    accept: bool,
    old_mode: str | None,
    new_mode: str | None,
    field: str | None,
    old_setpoint: Any,
    new_setpoint: Any,
) -> set[str]:
    """What a head's report moved that a person may have changed: "mode", "setpoint".

    ``field`` is the setpoint carrying the room's target in the new mode
    (:func:`setpoint_field`), and the setpoints are that field's values as
    reported, compared as they are. Nothing with Accept changes off, and nothing
    from or to no state or unavailable: that is the head (re)loading. A fan or
    vane report moves nothing.
    """
    if (
        not accept or old_mode is None or new_mode is None
        or old_mode in UNAVAILABLE_STATES or new_mode in UNAVAILABLE_STATES
    ):
        return set()
    moved = {"mode"} if old_mode != new_mode else set()
    if field is not None and old_setpoint != new_setpoint:
        moved.add("setpoint")
    return moved


@dataclass(frozen=True, slots=True)
class HeadChange:
    """A change a head shows, and its room, as :func:`adopt_head_change` reads them.

    ``moved`` is what moved since the hold began (:func:`head_moved`). The gates:
    Accept changes made at the head (``accept``), this coordinator retired, the
    Coordinator switch on (``coordinator``), a standby hold (``inhibited``),
    eco, a start still quiet (``starting``), a disabled hands-off room's head
    (``hands_off``), a floor run (``floor``), a door/window pause (``paused``),
    and a cloud head's report of an older mode (``stale``).

    ``mode`` is the mode the head shows, None for no state or unavailable,
    ``mode_own`` whether MXZ's own writes explain it, and ``mode_owed`` whether a
    mode write of MXZ's is still on its way to the head (True when not known: then
    ``mode_own`` alone decides). ``enabled`` is the room's
    enable, and ``planned`` the mode the plan wants for the head now, read only
    for an off pressed at an enabled room's head (reading it can arm the
    coil-dry wakeup). ``field`` is the setpoint carrying the room's target
    (:func:`setpoint_field`), ``setpoint`` its value, None if unreadable,
    ``setpoint_own`` whether MXZ's own writes explain it and ``setpoint_stale``
    whether it is a cloud head's poll from before MXZ's last batch. ``driven``
    is a cloud head run past the target by its drive offset. ``target`` is the
    room target on the room's step that leaves the head at ``setpoint``, held
    to the room's bounds, ``current`` the room's target on that side now, and
    ``step`` the target step. ``alone_in`` is the mode the head shows where a turn-on at it
    leaves its room alone, as the room reads now (:func:`turned_on`), else None; ``declines``
    whether the room's documented parks apply to such a turn-on now (:func:`turn_on_declined`).
    ``leave_alone``: Leave the head on at target acts for the room (``coordinator._leaves_alone``):
    a person's turn-on of its head is judged, not dropped (:func:`kept_turn_on`).
    """

    moved: Collection[str]
    accept: bool
    retired: bool
    coordinator: bool
    inhibited: bool
    eco: bool
    starting: bool
    hands_off: bool
    floor: bool
    paused: bool
    stale: bool
    mode: str | None
    mode_own: bool
    enabled: bool
    planned: Callable[[], str | None]
    field: str | None
    setpoint: float | None
    setpoint_own: bool
    setpoint_stale: bool
    driven: bool
    target: float | None
    current: float | None
    step: float
    alone_in: str | None = None
    mode_owed: bool = True
    leave_alone: bool = False
    declines: bool = False


@dataclass(frozen=True, slots=True)
class Adoption:
    """What a person's change at a head asks of its room: its new enable and target, and the
    mode it is left alone in (``left_alone``: a turn-on in the shared mode, :func:`adopt_head_change`).

    None of them is a person's change with nothing to adopt, like a heat/cool choice:
    the head still goes back on the plan. ``waits``: a turn-on :func:`kept_turn_on` keeps, made
    while Home Assistant starts. It asks nothing of the room yet, but it holds like a change that
    does (:func:`adopted`), so the apply leaves the head alone until it is judged.
    """

    enable: bool | None = None
    target: float | None = None
    left_alone: str | None = None
    waits: bool = False

    def as_dict(self) -> dict[str, Any]:
        """The change as the coordinator keeps and logs it: ``enable``, ``target``, then
        ``left_alone``."""
        change: dict[str, Any] = {} if self.enable is None else {"enable": self.enable}
        if self.target is not None:
            change["target"] = self.target
        if self.left_alone is not None:
            change["left_alone"] = self.left_alone
        return change


def adopt_head_change(change: HeadChange) -> Adoption | None:
    """What a change at a head asks of its room now; None if it isn't a person's.

    Only what moved counts, and only if MXZ's own writes can't explain it, so a
    mode change alone never reads the setpoint the head happened to be on as a
    new target. An off pressed at an enabled room's head disables the room,
    unless the plan itself wants the head off. Heat or cool pressed at a
    disabled room's head enables it. A setpoint pressed in heat or cool is the
    room's new target when it differs from the room's by half a step or more,
    except on a cloud head driven past the target. fan_only is the park, and
    heat_cool, auto and dry are healed: none is adopted. Heat or cool pressed at an
    enabled room's head is nothing to adopt either (MXZ picks the mode), except in a room
    MXZ leaves alone in that mode as it reads now (``alone_in``, :func:`turned_on`): the
    head stays on and the room is left alone in the mode. That turn-on is a person's also
    when the mode is the last one MXZ wrote, as long as no mode write of MXZ's is still on
    its way (``mode_owed``): a person's change MXZ neither adopted nor answered with a write
    (a kept fan_only, an off while the Coordinator switch was off) leaves MXZ's memory on it.

    While Home Assistant starts (``starting``) nothing is adopted: a head still loading can
    report anything. A turn-on :func:`kept_turn_on` keeps waits instead (``Adoption.waits``),
    and is judged by this rule once the start is over (owner decision A-judge, Dec 11 2026):
    MXZ's write memory, kept across the start, still tells its own late writes apart.
    """
    if (
        not change.accept or change.retired or not change.coordinator or change.inhibited
        or change.eco or change.mode is None
        # A disabled hands-off room's head is the person's, on purpose; a floor
        # run's is MXZ's until it ends; a paused room's has its own rule.
        or change.hands_off or change.floor or change.paused or change.stale
    ):
        return None
    if change.starting:
        return Adoption(waits=True) if kept_turn_on(change) else None
    mode_press = "mode" in change.moved and not change.mode_own
    if change.mode == MODE_OFF:
        if mode_press and change.enabled and change.planned() != MODE_OFF:
            return Adoption(enable=False)
        return None
    if change.field is None:
        return None
    alone = (
        "mode" in change.moved and (mode_press or not change.mode_owed)
        and change.enabled and change.mode == change.alone_in
    )
    if not change.enabled and not mode_press:
        return None
    setpoint_press = (
        "setpoint" in change.moved and change.setpoint is not None
        and not change.setpoint_own and not change.setpoint_stale
    )
    if not mode_press and not setpoint_press and not alone:
        return None
    target = None
    if (
        setpoint_press and not change.driven
        and change.target is not None and change.current is not None
        and abs(change.target - change.current) >= change.step / 2
    ):
        target = change.target
    return Adoption(
        enable=None if change.enabled else True, target=target,
        left_alone=change.mode if alone else None,
    )


def kept_turn_on(change: HeadChange) -> bool:
    """Whether ``change`` is a person's turn-on, in heat or cool, of the head of a room Leave the
    head on at target acts for (``leave_alone``): a mode change MXZ's writes do not explain, or
    one to the mode MXZ last wrote with no mode write of its own still on its way
    (``mode_owed``), as for a turn-on a room is left alone after (:func:`adopt_head_change`).

    Such a turn-on is judged, never dropped unjudged (owner decision A-judge, Dec 11 2026): it
    waits through startup quiet (:func:`adopt_head_change`) and outlasts a room change in Home
    Assistant inside its adopt hold (:func:`head_dropped`), so the plan never parks a head a
    person just turned on in a room it would leave on.
    """
    return (
        change.leave_alone and "mode" in change.moved and (not change.mode_own or not change.mode_owed)
        and change.mode in (MODE_COOL, MODE_HEAT)
    )


# How a person's turn-on at a head is read from its room as it is now (:func:`turned_on`).
type TurnedOn = Literal["alone", "parked"]


def turned_on(
    shows: str | None, mode: str, *, on: bool, declined: bool, dry: bool, reading: bool,
    call: str | None, limits: CallLimits,
) -> TurnedOn | None:
    """How a person's turn-on of a head that now shows ``shows`` is read from its room as it is
    at that moment: ``"alone"`` (the room is left alone in that mode,
    :func:`adopt_head_change`), ``"parked"`` (the room's documented parks apply, so the turn-on
    is declined, :func:`turn_on_declined`), or None where nothing is judged here.

    ``mode`` is the mode the heads are planned in now (:func:`planned_mode`): a person's pick
    on the select is no switch until a compute decides on it, and the person can undo it before
    one does. ``on``: the plan has the head on already, in a room it leaves alone or runs in the
    mode the head shows. ``declined``: MXZ declined the head as it is on now
    (``NeverOff.declined``). ``dry``: the head left a Dry its room let stay, or the room is in
    Dry. ``reading``: the room has a usable reading now. ``call``: the mode the room calls or
    runs for now (None: neither, or no usable reading). ``limits``: eco and the seasonal
    lockouts now.

    The room is read as the head reports and again as its adopt hold ends, never from the last
    plan. A press at the head asks for no compute, and a switch asks for one the refresh
    cooldown can hold back, so the newest plan can be older than the room's switches: its row
    said a turn-on would not be left alone when eco/away had just ended, and said nothing of a
    lockout that ended before the next compute (review 18). The gates a change at the head
    passes first (:class:`AdoptGates`) are read the same way.

    In order:

    * Nothing but heat or cool is a turn-on, and neither is the mode of a head the plan has on
      already: a room it leaves alone is kept, or parked, by the plan's own memory
      (:func:`left_alone`), and a head it runs shows MXZ's own write.
    * A turn-on MXZ declined stays declined for as long as the head stays on in that mode, and
      a head that leaves Dry dries its coil (docs/FEATURES.md, "Leaving Dry dries the coil"):
      both park, in either mode of the house.
    * A head in the other mode is parked for it, and a switch to its mode may still take it
      (:func:`left_alone`): not judged here.
    * In the planned mode the usual parks apply in a seasonal lockout of that mode and while the
      room waits for the other mode (docs/FEATURES.md, "Turning a parked head on yourself").
    * A room with no usable reading is the plan's to judge: it parks the room for as long as
      it has none, and reads the head again at the first compute with one (:func:`decide`).
    * Otherwise the head is left on. A room that began to call for the head's mode since the
      last plan is run by the next one; if that call ends before it, the head is on as one left
      on is.
    """
    if shows not in (MODE_COOL, MODE_HEAT) or on:
        return None
    if declined or dry:
        return "parked"
    if shows != mode:
        return None
    if locked_out(mode, limits) or call not in (None, mode):
        return "parked"
    return "alone" if reading else None


def turn_on_declined(change: HeadChange) -> bool:
    """Whether ``change`` is a person's turn-on (:func:`kept_turn_on`) that MXZ's documented
    rules park: one made during eco/away or a standby hold, or one the room's usual parks apply
    to as it reads now (``declines``, :func:`turned_on`: a seasonal lockout of the head's mode,
    the room waiting for the other mode, a head leaving Dry).

    Nothing made at the head during eco/away or a standby hold is adopted, and it is not adopted
    when the eco or the hold ends either (:func:`adopt_head_change`; docs/FEATURES.md, "Not
    adopted"). The same holds for the room's usual parks: a compute that falls while one holds
    parks the head, so one that falls after it has ended must too. So this turn-on is judged
    where it is made, and declined: the plan parks the head again, at its next compute during
    the exit or at the first one after it, and that park is the documented answer whenever it
    goes out. The coordinator tells the never-off guard, which lets it out, and a switch decided
    meanwhile does not take the head as one a person turned on (``RoomInput.declined``).

    The other gates end by an event of their own: the Coordinator switch coming back on parks
    every satisfied head, a start judges the turn-on once it is over (``Adoption.waits``), and a
    turn-on through a door/window pause takes the room over (:class:`TakenOver`).
    """
    return kept_turn_on(change) and (change.eco or change.inhibited or change.declines)


def adopted(adoption: Adoption | None) -> bool:
    """Whether a change at a head asks anything of its room: a person's change with a target
    or an enable in it, or a turn-on that waits to be judged (``Adoption.waits``). One with
    nothing to adopt, like a heat/cool choice, protects nothing."""
    return adoption is not None and (adoption.waits or bool(adoption.as_dict()))


def holds_change(holding: bool, adoption: Callable[[], Adoption | None]) -> bool:
    """Whether a person's change at a head is still holding (``holding``: its adopt hold is
    armed) and would still count: the apply leaves that head alone.

    ``adoption`` is :func:`adopt_head_change` for what moved since the hold began, read only
    while the hold is armed.
    """
    return holding and adopted(adoption())


@dataclass(frozen=True, slots=True)
class HeadReport:
    """What a head's report does to its adopt hold.

    ``pending``: what moved since the hold began, to keep for its end; None drops it.
    ``hold``: the hold armed for ``ADOPT_DELAY``, or cancelled. ``disown``: a command of MXZ's
    still waiting for the head is no longer owed (a person's change is newer). ``replan``: the
    report ended a hold with nothing adopted (a press taken back, say): the plan skipped the
    head while it held, and arming it disowned any command still waiting, so re-plan.
    ``seen``: the head-write fields whose memory takes what the head shows now
    (:class:`Pressed`), for a person's press a room change dropped (:func:`head_dropped`).
    ``declined``: what moved is a person's turn-on that MXZ's documented rules park
    (:func:`turn_on_declined`): it holds nothing, and the park that follows is let out.
    """

    pending: set[str] | None
    hold: Arm
    disown: bool
    replan: bool
    seen: tuple[str, ...] = ()
    declined: bool = False


def head_report(
    moved: set[str],
    pending: Collection[str],
    *,
    key: Hashable,
    holding: bool,
    adoption: Callable[[set[str]], Adoption | None],
    declined: Callable[[set[str]], bool] = lambda _moved: False,
) -> HeadReport | None:
    """A head's report against its adopt hold; None when it moved nothing (:func:`head_moved`).

    ``pending`` is what moved since the hold began, ``key`` the hold's key and ``holding``
    whether it is armed. Each report that moves the mode or the setpoint starts the hold over,
    with everything moved since it began; ``adoption`` judges that (:func:`adopt_head_change`).
    A change with nothing to adopt (a heat/cool flip alone) holds nothing: the head goes back
    on the plan at the next compute, as with the option off. ``declined`` says whether such a
    change is a turn-on MXZ's documented rules park (:func:`turn_on_declined`), read only for
    one.
    """
    if not moved:
        return None
    moved = moved | set(pending)
    if not adopted(adoption(moved)):
        return HeadReport(
            pending=None, hold=Arm("heal", key, None), disown=False, replan=holding, declined=declined(moved),
        )
    return HeadReport(pending=moved, hold=Arm("heal", key, ADOPT_DELAY), disown=True, replan=False)


@dataclass(frozen=True, slots=True)
class AdoptEnd:
    """What the end of an adopt hold writes.

    ``seen``: the head-write fields whose memory takes what the head shows now
    (``head_writes.mark_pressed``): ``HEAD_WRITE_MODE`` when the mode moved, the setpoint field when
    the setpoint did. ``number``: the room's number the target goes to (``target``, or a dual
    room's ``target_high`` in cool and ``target_low`` otherwise), None for no target.
    ``target`` and ``enable``: the room's new target and enable (None: unchanged).
    ``left_alone``: the mode the room is left alone in (None: no change). Then a compute is
    asked for.
    """

    seen: tuple[str, ...]
    number: str | None
    target: float | None
    enable: bool | None
    left_alone: str | None = None

    @property
    def steps(self) -> tuple[AdoptStep, ...]:
        """What the end writes, in order: the memory takes what the head shows, the room is
        left alone, the room's target, its enable, then the off heal is checked again against the
        room as it is now. The steps are one change: no compute runs between them, and the
        compute that follows (:class:`HoldEnd`) sees the room with all of them done."""
        return (
            Pressed(self.seen),
            *((LeftAlone(self.left_alone),) if self.left_alone is not None else ()),
            *((SetTarget(self.number, self.target),)
              if self.number is not None and self.target is not None else ()),
            *((SetEnable(self.enable),) if self.enable is not None else ()),
            OffHealRecheck(),
        )


@dataclass(frozen=True, slots=True)
class Pressed:
    """MXZ's write memory takes what the head shows for ``fields`` (``writes_pressed``): a
    person's change is what the head shows now, whatever MXZ wrote before it."""

    fields: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class LeftAlone:
    """The room is left alone in ``mode`` (the coordinator's left-alone memory, which
    :func:`decide` reads as ``left``): a person turned its parked head on in the shared mode."""

    mode: str


@dataclass(frozen=True, slots=True)
class SetTarget:
    """The room's ``number`` (``target``, ``target_high`` or ``target_low``) is set to ``value``,
    through the room's own number."""

    number: str
    value: float


@dataclass(frozen=True, slots=True)
class SetEnable:
    """The room's enable is set to ``on``, through the room's own switch."""

    on: bool


@dataclass(frozen=True, slots=True)
class OffHealRecheck:
    """The head's off heal, if armed, is checked again against the room as it is now
    (:func:`off_heal_recheck`): an off adopted as "disable the room" is the room's, not drift."""


type AdoptStep = Pressed | LeftAlone | SetTarget | SetEnable | OffHealRecheck


def pressed_fields(moved: Collection[str], field: str | None) -> tuple[str, ...]:
    """The head-write fields a person's press of ``moved`` sets (``HEAD_WRITE_MODE`` for the
    mode, ``field`` for the setpoint carrying the room's target, :func:`setpoint_field`)."""
    return (*((HEAD_WRITE_MODE,) if "mode" in moved else ()),
            *((field,) if "setpoint" in moved and field else ()))


def adopt_end(
    moved: Collection[str], adoption: Adoption, *, mode: str, field: str | None, dual: bool
) -> AdoptEnd:
    """The end of an adopt hold whose change still counts (``adoption``, judged again now).

    ``moved`` is what moved since the hold began, ``mode`` the mode the head shows and
    ``field`` the setpoint carrying the room's target in it (:func:`setpoint_field`).
    """
    seen = pressed_fields(moved, field)
    number = None
    if adoption.target is not None:
        number = "target"
        if dual:
            number += "_high" if mode == MODE_COOL else "_low"
    return AdoptEnd(
        seen=seen, number=number, target=adoption.target, enable=adoption.enable,
        left_alone=adoption.left_alone,
    )


@dataclass(frozen=True, slots=True)
class StartupReport:
    """What a head's report does to its room's startup seed: ``cancel`` it (the room resumes
    no run), and ``replan`` now."""

    cancel: bool
    replan: bool


def startup_report(
    mode: str | None,
    old_mode: str | None,
    *,
    planned: Callable[[], str | None],
    stale: Callable[[], bool],
) -> StartupReport:
    """A report from the head of a room whose startup seed is still pending.

    A reported off beyond MXZ's own sensor-failure park (``planned``, the mode the plan wants
    for the head) cancels the remembered startup run, just like an off present at restore,
    unless it is a cloud head's report of an older state (``stale``). Each is read only when
    it decides. A real mode, new since the last report, re-plans.
    """
    return StartupReport(
        cancel=mode == MODE_OFF and planned() != MODE_OFF and not stale(),
        replan=mode not in (None, *UNAVAILABLE_STATES) and mode != old_mode,
    )


@dataclass(frozen=True, slots=True)
class HoldEnd:
    """What the end of an adopt hold does: ``steps`` in order, then a compute asked for
    (``refresh``), also after a write that is refused. ``again``: the change waits for the start
    to be over (``Adoption.waits``): the hold is armed again with what moved, nothing is written
    and no compute is asked, and its first end after startup quiet judges it."""

    steps: tuple[AdoptStep, ...]
    refresh: Refresh = Refresh.REQUEST
    again: bool = False


def hold_end(
    moved: Collection[str],
    adoption: Adoption | None,
    *,
    mode: str | None,
    field: str | None,
    dual: bool,
) -> HoldEnd:
    """An adopt hold ends (its ``heal`` wakeup for ``(head, "adopt")`` ran).

    ``moved`` is the pending set, taken: the hold's end consumes it. ``adoption`` is the change
    judged again now (:func:`adopt_head_change` of :func:`head_change`); None adopts nothing and
    only asks for a compute. ``mode`` and ``field`` are what the head shows now and the setpoint
    carrying the room's target in it.
    """
    if adoption is not None and adoption.waits:
        return HoldEnd(steps=(), again=True)
    if adoption is None or mode is None:
        return HoldEnd(steps=())
    return HoldEnd(steps=adopt_end(moved, adoption, mode=mode, field=field, dual=dual).steps)


def head_dropped(
    key: Hashable, kept: Collection[str] = (), *, held: Collection[str] = (), field: str | None = None,
) -> HeadReport:
    """A change to the room in Home Assistant (its target, range or enable) during an adopt
    hold ends the hold with nothing adopted: the later change wins. ``key`` is the hold's.

    ``kept`` is what moved that still holds: a turn-on :func:`kept_turn_on` keeps (``{"mode"}``),
    which the coordinator finds still waiting in the hold. It is judged at the hold's end, the
    hold started over; anything else that moved (a setpoint) is dropped (owner decision
    A-judge, Dec 11 2026).

    ``held`` is what moved in the hold, a person's press (``field``: the setpoint carrying the
    room's target). What is dropped of it is not adopted, but it is still what the head shows:
    MXZ's write memory takes it (``seen``, :func:`pressed_fields`), as at a hold's end that
    adopts. Otherwise the memory keeps MXZ's last write, and the person's next change back to
    that value reads as MXZ's own (review 3, finding 2: an off pressed at the head, a disable
    inside its hold, then a turn-on that must enable the room)."""
    seen = pressed_fields(set(held) - set(kept), field)
    if kept:
        return HeadReport(
            pending=set(kept), hold=Arm("heal", key, ADOPT_DELAY), disown=False, replan=False, seen=seen,
        )
    return HeadReport(pending=None, hold=Arm("heal", key, None), disown=False, replan=False, seen=seen)


# -- a person's write to a room's target, range or enable ------------------------------------
@dataclass(frozen=True, slots=True)
class Latch:
    """The room's engage-latch entry becomes ``entry``: ``""`` decides afresh, None forgets it
    (the next compute that finds the room enabled, live and with a usable reading seeds it
    again from its head's mode, :func:`decide`)."""

    entry: str | None


@dataclass(frozen=True, slots=True)
class SeedDropped:
    """The room's startup seed, if one waits, is dropped: the room resumes no run."""


@dataclass(frozen=True, slots=True)
class ReleaseEnded:
    """A hands-off room is no longer released: the plan drives its head again."""


type RoomStep = HeadReport | ReleaseEnded | SeedDropped | Latch


def range_target(low: float, high: float) -> float:
    """A dual-setpoint room's target: the middle of its range."""
    return (low + high) / 2


def target_written(
    head: Hashable, *, startup: bool, coordinator: bool, enabled: bool, kept: Collection[str] = (),
    held: Collection[str] = (), field: str | None = None,
) -> tuple[RoomStep, ...]:
    """A person wrote a room's target, or its range (whose middle is the target,
    :func:`range_target`): a fresh decision. What it does, in order.

    ``head`` is the room's head. The adopt hold ends with nothing adopted, but for a turn-on it
    still judges (``kept``, :func:`head_dropped`); a press it drops (``held``, ``field``) is
    what the head shows. Then a room whose startup seed still waits (``startup``), under the
    Coordinator switch off (``coordinator`` False), or disabled (``enabled`` False) drops the
    seed and decides afresh: new intent must not revive an old pending run. Any other room
    forgets its latch, which its next compute seeds again from its head's mode.
    """
    if startup or not coordinator or not enabled:
        latch: tuple[RoomStep, ...] = (SeedDropped(), Latch(""))
    else:
        latch = (Latch(None),)
    return (head_dropped((head, "adopt"), kept, held=held, field=field), *latch)


def enable_written(
    head: Hashable, *, was_on: bool, on: bool, leave_alone: bool, kept: Collection[str] = (),
    held: Collection[str] = (), field: str | None = None, off: bool = False,
) -> tuple[RoomStep, ...]:
    """A person turned a room on or off (``on``; it was ``was_on``). What it does, in order,
    once the room's enable is ``on``.

    Turned on, a hands-off room's release ends: the plan drives its head again, and the next
    disablement parks afresh. Turned on from off, or off, is a fresh decision: its startup seed
    is dropped (it resumes no run of before) and its latch decides afresh. A room with Leave the
    head on at target (``leave_alone``) turned on from off forgets its latch instead: the first
    compute that can judge it reads its head again, as after a target write (``_seed_latch``).
    A head a disable parked shows off, so the room waits for its next run; a head someone turned
    on in the shared mode with no run, the room at its target, is left on (#198). Last, the
    adopt hold ends with nothing adopted (:func:`head_dropped`); ``head`` is the room's head. A
    turn-on it still judges (``kept``) holds on through an enable turned on; a disable is the
    person's later change, and drops it. A press it drops (``held``, ``field``) is still what the
    head shows (:func:`head_dropped`).

    ``off``: the room has Leave the head on at target acting and its head already shows off as
    the room is turned off. MXZ then sends it no park, so no write of its own would record that
    the head is off. The off is what the head shows, like a press the hold held: an off pressed
    at the head that no hold took (pressed while Home Assistant started, or its hold cut short
    by a reload or restart) would otherwise leave MXZ's memory on the mode it last wrote, and
    the person's next turn-on would read as MXZ's own and enable nothing (review 13, finding 1).
    """
    latch = Latch(None if on and leave_alone else "")
    shown = {*held, "mode"} if off and not on else held
    return (
        *((ReleaseEnded(),) if on else ()),
        *((SeedDropped(), latch) if not was_on or not on else ()),
        head_dropped((head, "adopt"), kept if on else (), held=shown, field=field),
    )


def band_drift(mode: str | None, *, hands_off_head: bool, dry_allowed: bool) -> bool:
    """A head in a mode MXZ never runs (``BANNED_MODES``), unless it is a released hands-off
    room's (``hands_off_head``) or in a Dry its room lets stay (``dry_allowed``)."""
    return mode in BANNED_MODES and not hands_off_head and not dry_allowed


def off_while_enabled(
    mode: str | None, *, enabled: bool, eco_idle: bool, planned: Callable[[], str | None]
) -> bool:
    """Off while its room is enabled and the plan wants it on: the off heal's drift. ``planned``
    (:func:`planned_act`) is read last, only for an off at an enabled room's head outside eco."""
    return mode == MODE_OFF and enabled and not eco_idle and planned() != MODE_OFF


def off_heal_recheck(
    head: Hashable,
    waiting: bool,
    mode: str | None,
    *,
    enabled: bool,
    eco_idle: bool,
    planned: Callable[[], str | None],
) -> Arm | None:
    """:class:`OffHealRecheck` at ``head``: an armed off heal (``waiting``) whose head no longer
    drifts (:func:`off_while_enabled`, ``mode`` as it shows now) is cancelled; None leaves it as
    it is. A later re-enable is read from the head's next report, not from this wait."""
    if waiting and not off_while_enabled(mode, enabled=enabled, eco_idle=eco_idle, planned=planned):
        return Arm("heal", (head, "off"), None)
    return None


def heal_due(
    kind: str,
    mode: str | None,
    *,
    hands_off_head: Callable[[], bool],
    dry_allowed: Callable[[], bool],
    enabled: bool,
    eco_idle: bool,
    planned: Callable[[], str | None],
    stale: Callable[[], bool],
    coordinator: bool,
    inhibited: bool,
) -> Refresh | None:
    """A ``band`` or ``off`` heal wait ran: if its drift still holds, the plan is applied to the
    head again, so it returns the compute to ask for (and someone is told); None does nothing.
    ``mode`` is what the head shows now; ``stale``, a cloud head's report of an older state, is
    not drift. Each read is made only when it decides."""
    if kind == "band":
        still = band_drift(mode, hands_off_head=hands_off_head(), dry_allowed=dry_allowed())
    else:
        still = off_while_enabled(mode, enabled=enabled, eco_idle=eco_idle, planned=planned)
    return Refresh.REQUEST if still and not stale() and coordinator and not inhibited else None


@dataclass(frozen=True, slots=True)
class AdoptGates:
    """What turns head-change adoption off for a head (:class:`HeadChange`'s gates): Accept
    changes made at the head (``accept``), this coordinator retired, the Coordinator switch on
    (``coordinator``), a standby hold (``inhibited``), eco, a start still quiet (``starting``),
    a disabled hands-off room (``hands_off``), a floor run (``floor``) and a door/window pause
    (``paused``)."""

    accept: bool
    retired: bool
    coordinator: bool
    inhibited: bool
    eco: bool
    starting: bool
    hands_off: bool
    floor: bool
    paused: bool


def head_change(
    moved: Collection[str],
    *,
    state: str | None,
    attributes: Mapping[str, Any],
    cloud: bool,
    gates: AdoptGates,
    enabled: bool,
    heat_target: float,
    cool_target: float,
    driven: bool,
    step: float,
    write_state: HeadWriteState | None,
    mode_echo: bool = False,
    grid: Grid,
    mode_stale: Callable[[str], bool],
    setpoint_stale: Callable[[float], bool],
    planned: Callable[[], str | None],
    alone_in: str | None = None,
    leave_alone: bool = False,
    declines: bool = False,
) -> HeadChange:
    """The :class:`HeadChange` a head shows (``state`` and ``attributes``, None and empty for no
    state) for what moved since its adopt hold began.

    The head's mode is what it shows, None for no state or unavailable; the setpoint is the one
    carrying the room's target in it (:func:`setpoint_field`), as a number. Whether MXZ's own
    writes explain each is read off ``write_state`` on the head's ``grid``. The candidate target is
    the target on the room's step that leaves the head where a person put it
    (``Grid.target_for_setpoint``), as the room takes it (``Grid.room_target``: held to the
    bounds a target may take on it, on the setpoint the head shows for it). ``current`` is
    the room's Cool to in cool and its Heat to otherwise. ``driven`` is a cloud head run past
    the target by its drive offset. ``mode_stale`` and ``setpoint_stale`` say whether a cloud
    head's poll is from before MXZ's last batch; ``step`` is the room's target step.
    ``alone_in``: the mode a turn-on at the head leaves its room alone in, if any, and
    ``declines``: whether the room's documented parks apply to one, both as the room reads now
    (:func:`turned_on`); ``leave_alone``: Leave the head on at target acts for the room.
    Whether a mode write of MXZ's is still on its way is read off ``write_state`` too
    (:func:`head_writes.HeadWriteState.mode_owed`).
    """
    mode = state if state is not None and state not in UNAVAILABLE_STATES else None
    field: str | None = None
    shown: float | None = None
    if mode is not None:
        field = setpoint_field(mode, features=attributes.get("supported_features"), cloud=cloud)
        shown = None if field is None else as_float(attributes.get(field))
    target = None if shown is None else grid.room_target(grid.target_for_setpoint(shown))
    return HeadChange(
        moved=moved,
        accept=gates.accept,
        retired=gates.retired,
        coordinator=gates.coordinator,
        inhibited=gates.inhibited,
        eco=gates.eco,
        starting=gates.starting,
        hands_off=gates.hands_off,
        floor=gates.floor,
        paused=gates.paused,
        stale=mode is not None and mode_stale(mode),
        mode=mode,
        mode_own=mode is not None and write_state is not None and write_state.owns(HEAD_WRITE_MODE, mode, grid),
        mode_owed=mode_echo or (write_state is not None and write_state.mode_owed()),
        enabled=enabled,
        planned=planned,
        field=field,
        setpoint=shown,
        setpoint_own=(
            shown is not None and field is not None and write_state is not None and write_state.owns(field, shown, grid)
        ),
        setpoint_stale=shown is not None and setpoint_stale(shown),
        driven=driven,
        target=target,
        current=cool_target if mode == MODE_COOL else heat_target,
        step=step,
        alone_in=alone_in,
        leave_alone=leave_alone,
        declines=declines,
    )


# -- a head's report -------------------------------------------------------------------------
# The attribute a head's run shows (Home Assistant's ATTR_HVAC_ACTION).
_HVAC_ACTION = "hvac_action"


@dataclass(frozen=True, slots=True)
class FanShown:
    """The head shows ``fan``: the fan writes before it are behind it (``FanHold.head_reported``)."""

    fan: Any


@dataclass(frozen=True, slots=True)
class WritesShown:
    """MXZ's mode and setpoint writes before this report are behind the head for good
    (``head_writes.classify_report``)."""


@dataclass(frozen=True, slots=True)
class SightLost:
    """MXZ loses sight of the head: what it showed just before (``observe_old``: the old state
    was in sight) is its last-known vote, then it is out of sight (``HeadSight``)."""

    observe_old: bool


@dataclass(frozen=True, slots=True)
class SightObserved:
    """The head's run as it shows it now is observed (``HeadSight.observe``): a parking
    hands-off head's run MXZ drove ends here."""


@dataclass(frozen=True, slots=True)
class SeedCancelled:
    """The room's startup seed is cancelled: it resumes no run."""


@dataclass(frozen=True, slots=True)
class FloorYielded:
    """A person's mode change takes a hands-off head back from the floor run (decision 8b)."""


@dataclass(frozen=True, slots=True)
class TakenOver:
    """A person's change at a paused room's head takes the room over until the opening
    closes."""


type ReportStep = (
    FanShown | WritesShown | SightLost | SightObserved | SeedCancelled | Landed | FloorYielded
    | TakenOver | Arm | LastRun | HeadReport | Refresh
)


@dataclass(frozen=True, slots=True)
class ReportedHead:
    """A head's report as MXZ reads it.

    ``key`` is the head. ``mode`` and ``attributes`` are what the new state shows (None and
    empty for none), ``old_mode`` and ``old_attributes`` the state before it. Read before the
    report does anything: ``accept`` (Accept changes made at the head), ``cloud`` (a cloud
    head), ``sight`` (MXZ keeps sight of it), ``released_by_action`` (a released hands-off room
    votes by its run), ``startup`` (its room's startup seed waits), ``owned_off`` (no command of
    MXZ's but an off runs on it), ``parking`` (its hands-off room is parking), ``kicking`` (a
    vane kick runs or just woke it), ``floor_run`` (a floor run has it), ``paused`` (its room
    is paused for an opening), ``stale`` (a cloud head's report of an older state), ``allow_dry``
    (its room offers Dry), ``dry_allowed`` (a Dry its room lets stay), ``enabled``,
    ``eco_idle``, ``inhibited`` (a standby hold), ``unresponsive`` (a cloud head out of control
    reported again), ``pending`` (what moved since its adopt hold began) and ``holding`` (the
    hold is armed).

    Read when the report reaches them, after what it did before: ``hands_off_head`` (its room
    is a released hands-off room: a floor run the report ended released it), ``dry_reported``
    (Dry's reading of the report, which keeps what it reads; true when it ends a room's Dry),
    ``planned`` (:func:`planned_act`; reading it can rebuild the head's coil-dry memory and arm
    its wakeup, ``IdlePark.steps``), ``clock``, ``adoption`` (:func:`adopt_head_change` of
    :func:`head_change` for what moved) and ``declined`` (:func:`turn_on_declined` of the same).
    """

    key: str
    mode: str | None
    attributes: Mapping[str, Any]
    old_mode: str | None
    old_attributes: Mapping[str, Any]
    accept: bool
    cloud: bool
    sight: bool
    released_by_action: bool
    startup: bool
    owned_off: bool
    parking: bool
    kicking: bool
    floor_run: bool
    paused: bool
    stale: bool
    allow_dry: bool
    dry_allowed: bool
    enabled: bool
    eco_idle: bool
    inhibited: bool
    unresponsive: bool
    pending: Collection[str]
    holding: bool
    hands_off_head: Callable[[], bool]
    dry_reported: Callable[[], bool]
    planned: Callable[[], str | None]
    clock: Callable[[], float]
    adoption: Callable[[set[str]], Adoption | None]
    mirrored_off: bool = False
    declined: Callable[[set[str]], bool] = lambda _moved: False


def report_steps(r: ReportedHead) -> Iterator[ReportStep]:
    """What a head's report does, in order; each step is done before the next is decided.

    The fan echo and MXZ's write memory catch up on what it shows. Out of sight: its last-known
    vote is kept. A startup seed it cancels (:func:`startup_report`). A parking hands-off head
    seen off with nothing of MXZ's but an off in flight has landed. A person's real mode change
    (between two available states, not a vane kick, not stale) to anything but what the plan
    wants takes a floor-run head back, and, to anything but off, a paused room over. The band
    heal wait is armed or cancelled (:func:`band_drift`); leaving dry owes the coil-dry run from
    now. The off heal wait (:func:`off_while_enabled`, outside a standby hold). The adopt hold
    (:func:`head_report`). Last, the compute it asks for (``timing.head_refresh``), if any: at
    once for a released room that votes by its run and started or stopped one, else for any
    step that re-plans or anything new the head shows.
    """
    mode, old_mode = r.mode, r.old_mode
    key = r.key
    if mode is not None:
        yield FanShown(r.attributes.get("fan_mode"))
        yield WritesShown()
    replan = False
    lost = mode in (None, STATE_UNAVAILABLE)
    if r.sight and lost:
        yield SightLost(observe_old=old_mode is not None and old_mode != STATE_UNAVAILABLE)
    if r.sight and lost != (old_mode is None or old_mode == STATE_UNAVAILABLE):
        # Out of sight, or back: unknown <-> unavailable recomputes the vote now too.
        replan = True
    run = False
    if mode is not None and old_mode is not None and r.released_by_action:
        run = run_changed(
            old_mode, mode, r.old_attributes.get(_HVAC_ACTION), r.attributes.get(_HVAC_ACTION),
        )
    if r.startup:
        seed = startup_report(mode, old_mode, planned=r.planned, stale=lambda: r.stale)
        if seed.cancel:
            yield SeedCancelled()
        if seed.replan:
            replan = True
    if mode == MODE_OFF and r.owned_off and r.parking:
        yield Landed()
        if r.sight:
            yield SightObserved()
    real = (
        mode != old_mode and mode not in (None, *UNAVAILABLE_STATES)
        and old_mode not in (None, *UNAVAILABLE_STATES) and not r.kicking and not r.stale
    )
    if real and r.floor_run and mode != r.planned():
        yield FloorYielded()
        replan = True
    if real and mode != MODE_OFF and r.paused and mode != r.planned():
        yield TakenOver()
        replan = True
    band = band_drift(mode, hands_off_head=r.hands_off_head(), dry_allowed=r.dry_allowed)
    yield Arm("heal", (key, "band"), BAND_DRIFT_DELAY if band and not r.stale else None)
    if (mode == MODE_DRY) != (old_mode == MODE_DRY) and r.allow_dry:
        replan = True
        if old_mode == MODE_DRY and not r.stale and mode not in (None, *UNAVAILABLE_STATES):
            # Dry wets the coil as cooling does: leaving it owes the coil-dry run from now.
            yield LastRun((MODE_COOL, r.clock()))
    if r.dry_reported():
        replan = True
    off = (
        off_while_enabled(mode, enabled=r.enabled, eco_idle=r.eco_idle, planned=r.planned)
        and not r.inhibited and not r.stale
    )
    yield Arm("heal", (key, "off"), OFF_WHILE_ENABLED_DELAY if off else None)
    field = None if mode is None else setpoint_field(
        mode, features=r.attributes.get("supported_features"), cloud=r.cloud,
    )
    moved = head_moved(
        accept=r.accept, old_mode=old_mode, new_mode=mode, field=field,
        old_setpoint=None if old_mode is None or field is None else r.old_attributes.get(field),
        new_setpoint=None if mode is None or field is None else r.attributes.get(field),
    )
    if r.accept and r.mirrored_off and old_mode in (None, *UNAVAILABLE_STATES) and mode in (MODE_HEAT, MODE_COOL):
        # A mirror follows the head in both directions. Judge only the returning
        # mode through the normal hold and write memory. Reconnecting never
        # overrides a deliberate disable or adopts the reconnect's setpoint.
        moved.add("mode")
    report = head_report(
        moved, r.pending, key=(key, "adopt"), holding=r.holding, adoption=r.adoption, declined=r.declined,
    )
    if report is not None:
        yield report
        replan = replan or report.replan
    if r.unresponsive:
        replan = True
    refresh = head_refresh(
        run_changed=run,
        moved=replan or head_shows_new(old_mode, mode, r.old_attributes, r.attributes),
    )
    if refresh is not None:
        yield refresh
