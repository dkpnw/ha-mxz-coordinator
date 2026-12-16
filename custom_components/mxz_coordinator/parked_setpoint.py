"""When a head parked off is sent its room's target, and when it is stopped for good. No Home Assistant.

A single-setpoint ESPHome head that MXZ parks ``off`` is sent the room's target
(``grid.parked_setpoint_call``) so it wakes at its wall controller showing it (Discussion
#166, Ask 2). Integrations other than the one tested may refuse that call, ignore it, turn the
head on, or show it and then go back to the setpoint the head had. :class:`ParkedSetpointGuard`
keeps one record per head, timed on MXZ's monotonic clock with no wakeup of its own, so that a
head that does any of those is stopped, with one warning, and left alone for the rest of the
coordinator's run, and so that nothing is written per compute: a write goes once, and again
only after something the head shows calls for it.

Some of what such a head does, a person can also do, and the head's state alone cannot tell
the two apart. A refusal, a write never shown, and a head that turns on soon after a write
before it has shown it (or showing no setpoint) are the head's: it is stopped at once. Two
things are in doubt:

* a head that showed the write and turns on within ``WAKE_WINDOW`` of it, at the write or at
  the setpoint it had before the write (a person may have turned it on, or pressed back the
  value MXZ replaced);
* a head off again at the setpoint it had before the write, after it showed the write while
  off, or after it left off (someone's run, a dropout) since the write (a person may have set
  it back).

The first time in a run either happens, it is taken as a person's: the turn-on is not a wake,
and a head back at its old setpoint is sent the target once more. The second time, the head
is stopped with one warning (and a turn-on is a wake: no report of that run is adopted, and
MXZ parks the head again). One person's action counts once: a head that a turn-on in doubt
took off is not in doubt again when that run ends at that setpoint; a run that ends anywhere
else leaves nothing excused. While the room wants no setpoint of the head (eco, a standby
hold, a door/window pause, a disabled room, the Coordinator switch off, a disabled hands-off
room, a person's Dry held: :meth:`ParkedSetpointGuard.wants`), the head is its person's: a
run or a setpoint set on it in that time puts nothing in doubt, also inside a wake window. A
Dry the room holds, picked at the head outside a wake window, is such a run from its first
report. Off at any third setpoint, someone set it, and it is sent the target once more.

Every setpoint MXZ sends an ESPHome head (one the guard watches from MXZ's start:
:meth:`ParkedSetpointGuard.watch`) can land until ``ECHO_TIMEOUT`` after MXZ last sent that value
in a call the head did not refuse, the same wait after which the guard takes an unshown parked write as ignored, and never later. So
MXZ's write memory keeps every copy it counted for the value until then, also once the guard has
stopped waiting for the write (the head woke, left off or was stopped, or MXZ ran it), and no
report passes such a write while it can still land (:meth:`ParkedSetpointGuard.landing`): a
press of a value whose write was lost reads as that write landing, and the writes still on
their way before it stay MXZ's. Once that wait has ended (:meth:`ParkedSetpointGuard.lapsed`), the
copies are taken back and the value is forgotten unless the head shows it, so a person's press of
it is a press. A value kept from before a reload or restart was sent before the start: its wait
ends ``ECHO_TIMEOUT`` after it. The guard's one wakeup per head
(:meth:`ParkedSetpointGuard.next_due`) is when the next of these waits ends, or when the parked
write it waits for has gone unshown for ``ECHO_TIMEOUT``, so no copy outlasts its wait for want
of a later report, compute or write. A call the head refused has no wait: Home Assistant's
ESPHome integration raises only before it sends, so the call never went out, MXZ's write
memory keeps nothing of its setpoint (``HeadDrivers.unsent``), and the value's echo wait is
what it was before the call (:meth:`ParkedSetpointGuard.unsent`): a refused retry never keeps
an earlier lost write of the value waiting longer.

What the guard did with a head's parked writes is kept as one :class:`ParkedStatus` per head
(:meth:`ParkedSetpointGuard.status`), for a person to read on the room's surfaces. It records
the decisions above as they are made and is read by none of them. Its times are wall-clock
strings read at the moment of each step (the guard's ``wall``), not MXZ's monotonic clock.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Literal

from .const import MODE_OFF, UNAVAILABLE_STATES
from .grid import Grid

# A head that turns on this soon after a parked write (s) may have turned on because of it.
WAKE_WINDOW = 15.0
# A parked write the head has not shown this long after it went out (s) was ignored.
ECHO_TIMEOUT = 60.0

# What allow() says of a parked write: send it, hold it, or stop the head (said once): it
# ignored the last write, or it is back at its old setpoint a second time.
type Verdict = Literal["send", "hold", "ignored", "dropped"]
# How a turn-on inside the wake window reads (``_Head.turned_on``).
type TurnOn = Literal["woke", "doubt", "person"]
# What became of a head's parked writes (``ParkedStatus.status``).
type Status = Literal["sent", "shown", "held", "not_needed", "stopped"]
# Why a head was stopped (``ParkedStatus.stopped_reason``).
type StopReason = Literal["refused", "ignored", "woke", "dropped"]

# Each stop reason, said of the head, for the room's control reason and the docs.
STOPPED_BECAUSE: dict[StopReason, str] = {
    "refused": "it refused one",
    "ignored": "it didn't show one within a minute",
    "woke": "it turned on right after one",
    "dropped": "it went back to its old setpoint a second time",
}


@dataclass(frozen=True, slots=True)
class ParkedStatus:
    """What the guard did with one head's parked writes this run.

    ``status``: ``"sent"`` once the last write went out and until the head shows it while off
    (the guard waits for that only while the head stays off and MXZ does not run it, so a head
    that leaves off first is never stopped as ``ignored``, and reads ``"sent"``, or ``"held"``
    if a park held the write, until it shows the write off or the next park); ``"shown"`` once
    the head showed it while off, until the head is on again; ``"held"`` when a park found that
    write still unshown and sent it no second time; ``"not_needed"`` when a park found the head
    already at the target, sent nothing for it, and waited for no write (while a write is waited
    for, the record stays on it), until the head is on again; ``"stopped"`` once the head gets no more parked writes this run, for
    ``stopped_reason`` (:data:`STOPPED_BECAUSE`). ``value``: the setpoint the last write sent,
    or the target the head already showed; once stopped, the write the stop was for.
    ``sent_at``: when MXZ made that write's call, also for a call the head refused, which never
    went out. ``shown_at``: when the head showed it. Each is None when it did not happen, and
    an ISO 8601 UTC string otherwise.
    """

    status: Status
    value: float | None
    sent_at: str | None = None
    shown_at: str | None = None
    stopped_reason: StopReason | None = None


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


@dataclass(slots=True)
class _Head:
    """One head's parked writes.

    ``pending``: the last value sent, when the oldest write the head has not shown went out,
    and the setpoint the head showed as it went. ``kept``: the last value sent once the head has
    shown it, or has left off before showing it, and that setpoint from before it. ``seen``:
    the head has shown the last write while off. ``running``: it is away from off now, not run
    by MXZ (someone's run or a dropout). ``excused``: the head back at the setpoint from before
    the last write puts nothing in doubt (it got there in a person's run, or while the room
    wanted no setpoint of it). ``idle``: the room wants no setpoint of the head now.
    ``wake_until``: the end of the last write's wake window. ``doubted``: one thing in doubt was
    taken as a person's this run. ``stopped``: no more parked writes this run. ``waking``: the
    run a parked write woke is still on (from its stop until the head is off or gone, or MXZ
    runs it). ``write``: the last parked write as it went (sent, held, shown, or the one the
    head was stopped for); ``found``: the target a park last found the head at, with no write
    waited for and nothing sent, until the next write or stop. Both are for a person to read
    (:meth:`record`); no decision reads them.
    """

    stopped: bool = False
    doubted: bool = False
    pending: tuple[float, float, float | None] | None = None
    kept: tuple[float, float | None] | None = None
    seen: bool = False
    running: bool = False
    excused: bool = False
    idle: bool = False
    wake_until: float | None = None
    waking: bool = False
    write: ParkedStatus | None = None
    found: float | None = None

    def record(self) -> ParkedStatus | None:
        """What the guard did, as a person reads it (:class:`ParkedStatus`)."""
        if self.found is not None:
            return ParkedStatus("not_needed", self.found)
        return self.write

    def last(self) -> tuple[float, float | None] | None:
        """The last value sent and the setpoint from before it, or None."""
        if self.pending is not None:
            return (self.pending[0], self.pending[2])
        return self.kept

    def take(self, at: str) -> None:
        """The head shows the last write, off, at wall time ``at``: it is no longer waited for,
        the first time (and not again after the head left off before showing it: ``leave``).
        Either way the record reads it shown, once (:meth:`shown`)."""
        last = self.last()
        if self.pending is not None:
            written, _since, before = self.pending
            self.pending = None
            self.kept = (written, before)
            self.seen = True
        if last is not None:
            self.shown(last[0], at)

    def shown(self, written: float, at: str) -> None:
        """The record alone: a write of ``written`` it still reads unshown (``sent``,
        ``held``) was shown at ``at``. Also after the guard stopped waiting for it, so a write
        the head showed is never left reading ``sent``."""
        write = self.write
        if write is not None and write.value == written and write.status in ("sent", "held"):
            self.write = replace(write, status="shown", shown_at=at)

    def leave(self, *, excused: bool) -> None:
        """The head left off, not run by MXZ: the last write is no longer waited for, and the
        setpoint the head shows once it is off again is judged (:meth:`ParkedSetpointGuard.allow`).
        ``excused``: this run puts nothing in doubt; a later report of the same run keeps an
        earlier excuse, and a new run starts with none."""
        if self.pending is not None:
            written, _since, before = self.pending
            self.pending = None
            self.kept = (written, before)
        if self.kept is None:
            return
        self.excused = excused or (self.running and self.excused)
        self.running = True

    def off_at(self, shown: float | None, grid: Grid) -> None:
        """Off again, showing ``shown``: a run has ended. An excuse covers the head at the
        setpoint from before the last write, where the run left it. A run that ends anywhere
        else leaves nothing to excuse, unless the room wants no setpoint of the head now: what
        a person does with it in that time, up to MXZ's next look (:meth:`settle`), is one use
        of it."""
        self.running = False
        if self.pending is not None or self.kept is None or self.idle:
            return
        before = self.kept[1]
        if before is None or not grid.already_at(shown, before):
            self.excused = False

    def on(self) -> None:
        """The head is on, by a person or run by MXZ: a record of what it showed while off
        (``shown``, ``not_needed``) no longer says what it shows, so it goes, until the next park
        writes one (#198). A write it never showed still reads as sent or held, and a stop
        stands."""
        self.found = None
        if self.write is not None and self.write.status == "shown":
            self.write = None

    def settle(self) -> None:
        """MXZ parks the head with a setpoint wanted and finds it at the target: whatever it
        did before is behind it, so no excuse is left for later."""
        self.excused = False

    def turned_on(self, shown: float | None, grid: Grid) -> TurnOn:
        """How a turn-on showing ``shown`` inside the wake window reads (module docstring)."""
        last = self.last()
        if last is None:
            return "person"
        written, before = last
        if shown is None:
            return "woke"
        if not grid.already_at(shown, written) and (before is None or not grid.already_at(shown, before)):
            return "person"
        return "doubt" if self.seen else "woke"

    def stop(self, reason: StopReason) -> None:
        """No more parked writes, for ``reason``. Every reason is about the last write (it was
        refused, went unshown, woke the head, or the head went back to the setpoint it had
        before it), so the record reads that write, stopped."""
        self.stopped = True
        self.pending = self.kept = self.wake_until = None
        self.found = None
        self.write = replace(
            self.write or ParkedStatus("stopped", None), status="stopped", stopped_reason=reason,
        )

    def not_needed(self, value: float) -> None:
        """A park finds the head off at ``value``, the target, and sends nothing for it. The
        record stays on a write still waited for, whatever its value, and on a write of that
        value the head has shown."""
        if self.stopped or self.pending is not None:
            return
        write = self.write
        if self.found is None and write is not None and write.value == value and write.status == "shown":
            return
        self.found = value

    def ignored(self, clock: float) -> bool:
        """The write waited for has gone unshown for ECHO_TIMEOUT, timed from the oldest unshown
        one: the head is stopped. True when it does."""
        if self.pending is None or clock - self.pending[1] < ECHO_TIMEOUT:
            return False
        self.stop("ignored")
        return True


def _off_or_gone(
    head: _Head, mode: str | None, shown: float | None, grid: Grid, wall: Callable[[], str],
) -> bool:
    """A report of off, or of no state (unavailable, unknown, gone), in ``head``'s record: none
    of these judges a wake. A stopped head's woken run is over; off, the head has taken the last
    write if it shows it (at ``wall``'s time), and a run has ended (``_Head.off_at``); with no
    state, it left off (``_Head.leave``). False, and nothing done, for any other mode."""
    if mode is not None and mode not in UNAVAILABLE_STATES and mode != MODE_OFF:
        return False
    if head.stopped:
        head.waking = False
    elif mode == MODE_OFF:
        last = head.last()
        if last is not None and grid.already_at(shown, last[0]):
            head.take(wall())
        head.off_at(shown, grid)
    else:
        head.leave(excused=head.idle)
    return True


class ParkedSetpointGuard:
    """Each head's parked writes this run, whether it is stopped, and when each setpoint MXZ
    sent it can no longer land (see the module docstring). ``started``: this run's start on
    MXZ's clock, before which every value kept from an earlier run was sent. ``wall``: the time
    now as an ISO 8601 UTC string, for :meth:`status` alone."""

    def __init__(self, started: float = 0.0, *, wall: Callable[[], str] = _utc_now) -> None:
        self._heads: dict[str, _Head] = {}
        self._started = started
        self._wall = wall
        # The heads that take a parked setpoint (watch), and, per head, when MXZ last sent each
        # setpoint value it may still show.
        self._watched: set[str] = set()
        self._sent: dict[str, dict[float, float]] = {}
        # Per head, the value of the last write (:meth:`wrote`) and when MXZ had sent that value
        # before it (None: not this run), for a refusal of that call (:meth:`unsent`).
        self._last: dict[str, tuple[float, float | None]] = {}
        # Per head, its record as the last call that runs it found it (:meth:`active`), for a
        # refusal of that call (:meth:`refused_run`).
        self._before_run: dict[str, _Head] = {}

    def _head(self, climate_id: str) -> _Head:
        return self._heads.setdefault(climate_id, _Head())

    def allow(
        self, climate_id: str, desired: float, shown: float | None, grid: Grid, clock: float,
    ) -> Verdict:
        """Whether to send ``desired`` to a head that shows ``shown``, at ``clock``.

        A head that shows the last write has taken it. Held while stopped, and while the last
        write is still unshown and within ``ECHO_TIMEOUT`` of the oldest unshown one (a new
        value may go, timed from that one); ``"ignored"`` once a write has stayed unshown past
        ``ECHO_TIMEOUT``. A head back at the setpoint it had before the last write is in doubt
        unless its leaving was excused: sent once in a run, ``"dropped"`` the second time.
        ``"ignored"`` and ``"dropped"`` stop the head. Held when the head shows ``desired``;
        anything else it shows is sent.
        """
        head = self._head(climate_id)
        if head.stopped:
            return "hold"
        if head.pending is not None:
            written, _since, _before = head.pending
            if grid.already_at(shown, written):
                head.take(self._wall())
            elif head.ignored(clock):
                return "ignored"
            elif written == desired:
                if head.write is not None:
                    head.write = replace(head.write, status="held")
                return "hold"
            else:
                return "send"
        if grid.already_at(shown, desired):
            head.settle()
            head.not_needed(desired)
            return "hold"
        if head.kept is not None:
            _written, before = head.kept
            back = before is not None and grid.already_at(shown, before)
            if back and not head.excused:
                if head.doubted:
                    head.stop("dropped")
                    return "dropped"
                head.doubted = True
        return "send"

    def wants(self, climate_id: str, setpoint: bool) -> None:
        """Whether the room wants a setpoint of this head now, running or parked off.

        Not while the head is off for another reason (eco, a standby hold, a door/window
        pause, a disabled room), in fan_only, or given no delivery at all (the Coordinator
        switch off, a disabled hands-off room, a person's Dry held). Then the head is its
        person's: a run in that time puts nothing in doubt (:meth:`observe`).
        """
        self._head(climate_id).idle = not setpoint

    def sent(self, climate_id: str, value: float, clock: float, before: float | None) -> None:
        """``value`` went out at ``clock`` to a head showing ``before``: it waits for the head
        to show it."""
        head = self._head(climate_id)
        since = head.pending[1] if head.pending is not None else clock
        head.pending = (value, since, before)
        head.kept = None
        head.seen = head.running = head.excused = False
        head.wake_until = clock + WAKE_WINDOW
        head.write = ParkedStatus("sent", value, self._wall())
        head.found = None

    def settled(self, climate_id: str, setpoint: float | None = None) -> None:
        """MXZ parked the head off with a setpoint wanted and it needs no write: it shows the
        target ``setpoint`` (``_Head.settle``), or takes no bare setpoint (None)."""
        head = self._heads.get(climate_id)
        if head is None and setpoint is None:
            return
        head = self._head(climate_id)
        head.settle()
        if setpoint is not None:
            head.not_needed(setpoint)

    def watch(self, climate_id: str) -> None:
        """This is a local ESPHome head, the only kind MXZ parks with a setpoint: from now on,
        this run, each setpoint MXZ sent it is MXZ's only until it can no longer land
        (:meth:`lapsed`)."""
        self._watched.add(climate_id)

    def watching(self, climate_id: str) -> bool:
        """Whether this head is watched (:meth:`watch`). Any other head keeps every
        setpoint MXZ wrote it until a later write shows, as MXZ's write memory always has: a
        cloud head's reports can come minutes late."""
        return climate_id in self._watched

    def wrote(self, climate_id: str, value: float, clock: float) -> None:
        """MXZ is sending the head setpoint ``value`` at ``clock``, from any path: the value can
        land until ``ECHO_TIMEOUT`` after this, unless the head refuses the call (:meth:`unsent`).
        A value whose wait has ended is dropped here, as the start then times it the same
        (:meth:`lapsed`)."""
        sent = self._sent.get(climate_id, {})
        self._last[climate_id] = (value, sent.get(value))
        self._sent[climate_id] = {
            other: at for other, at in sent.items() if at + ECHO_TIMEOUT > clock
        } | {value: clock}

    def unsent(self, climate_id: str, value: float) -> None:
        """The call that sent ``value`` to this head, the last :meth:`wrote` of it, was refused and
        never went out (``HeadDrivers.unsent``): nothing of it can land, so the value's echo wait
        is what it was before that call. A write of the value that went out before still lands
        until ECHO_TIMEOUT after it went out, and one from before the start until ECHO_TIMEOUT after
        the start; a refused retry never makes it wait longer. Only the last write's call can be
        the one refused (MXZ sends a head one call at a time), and only once."""
        last = self._last.get(climate_id)
        if last is None or last[0] != value:
            return
        del self._last[climate_id]
        sent = self._sent.setdefault(climate_id, {})
        before = last[1]
        if before is None:
            sent.pop(value, None)
        else:
            sent[value] = before

    def _lands_until(self, climate_id: str, value: float) -> float:
        """When a write of ``value`` to this head can no longer land: ECHO_TIMEOUT after MXZ last
        sent it, or after the start for one sent before it."""
        return self._sent.get(climate_id, {}).get(value, self._started) + ECHO_TIMEOUT

    def landing(self, climate_id: str, value: float, clock: float) -> bool:
        """Whether a write of ``value`` to this head can still land at ``clock``: a watched head,
        and its value's echo wait not over. No report passes such a write (SM-11 path (ii))."""
        return climate_id in self._watched and self._lands_until(climate_id, value) > clock

    def lapsed(self, climate_id: str, values: tuple[float, ...], clock: float) -> tuple[float, ...]:
        """Of ``values``, the setpoints MXZ's write memory still waits on or holds for this head,
        those no write of which can land any more, in their order: their copies are to be taken
        back and the value forgotten, unless the head shows it. None on a head not watched."""
        if climate_id not in self._watched:
            return ()
        return tuple(value for value in values if self._lands_until(climate_id, value) <= clock)

    def expire(self, climate_id: str, clock: float) -> bool:
        """MXZ looks at the head at ``clock``: a parked write it has not shown ECHO_TIMEOUT after
        the oldest unshown one went out stops it, whatever call comes next. True the once it
        does, to be said once."""
        head = self._heads.get(climate_id)
        return head is not None and not head.stopped and head.ignored(clock)

    def next_due(self, climate_id: str, values: tuple[float, ...], clock: float) -> float | None:
        """When MXZ must next look at this head (:meth:`lapsed`, :meth:`expire`), asked right after a
        look at ``clock``: the first end still to come, or None. An end already past was that
        look's to act on; one it could not (a value the head also shows) waits for the next look,
        which comes before any report of the head is read or any write remembered."""
        if climate_id not in self._watched:
            return None
        times = [self._lands_until(climate_id, value) for value in values]
        head = self._heads.get(climate_id)
        if head is not None and not head.stopped and head.pending is not None:
            times.append(head.pending[1] + ECHO_TIMEOUT)
        ahead = [at for at in times if at > clock]
        return min(ahead) if ahead else None

    def waking(self, climate_id: str) -> bool:
        """Whether the head is in a run a parked write woke (:meth:`observe` said so), until it
        is off or gone again or MXZ runs it: no report of that run is a person's."""
        head = self._heads.get(climate_id)
        return head is not None and head.waking

    def observe(
        self, climate_id: str, mode: str | None, shown: float | None, grid: Grid, clock: float,
        *, held: bool = False, idle: bool = False,
    ) -> bool:
        """A head's report: ``mode`` and its setpoint ``shown``. True when it woke from a write.

        Off and showing the last write for the first time: taken; off at all, a run has ended
        (``_Head.off_at``). Unavailable, unknown or gone: the head left off. Any other mode
        while the room wants no setpoint of the head (:meth:`wants`) is its person's run, and
        puts nothing in doubt. Otherwise, inside the last write's wake window, with no command
        of MXZ's since (:meth:`active`), it reads as ``_Head.turned_on`` says: a wake stops the
        head, and so does a second thing in doubt this run; the first is a person's run, as a
        third setpoint is. Outside the window, the head left off; ``held``: the report is of a
        mode its room holds as its person's (a Dry the room allows), so that run puts nothing
        in doubt either. True only for the report that stops the head; :meth:`waking` says
        whether a later report is of the same run.

        While a call that runs the head is out (:meth:`active`), a report of off or of no state
        also goes into the record kept for that call's refusal (:meth:`refused_run`): it judges
        nothing, and the head is off or gone whatever became of the call.

        ``idle``: the room's switches as they read now want no setpoint of the head
        (``planner.wants_no_setpoint``). The report is read as after :meth:`wants` with False,
        which the next apply would tell; a switch that ends such a state waits for that apply.
        """
        head = self._heads.get(climate_id)
        if head is None:
            return False
        if idle:
            head.idle = True
        before = self._before_run.get(climate_id)
        if before is not None:
            before.idle = head.idle
            _off_or_gone(before, mode, shown, grid, self._wall)
        if _off_or_gone(head, mode, shown, grid, self._wall) or head.stopped:
            return False
        window = head.wake_until is not None and clock <= head.wake_until
        head.wake_until = None
        if head.idle:
            head.leave(excused=True)
        elif window:
            reading = head.turned_on(shown, grid)
            if reading == "woke" or (reading == "doubt" and head.doubted):
                head.stop("woke")
                head.waking = True
                return True
            if reading == "doubt":
                head.doubted = True
            head.leave(excused=True)
        else:
            head.leave(excused=held)
        head.on()
        return False

    def active(self, climate_id: str) -> None:
        """MXZ is running the head (a call that leaves it in a mode other than off), told before
        the call goes out: what follows is MXZ's, not a wake, and the last write is behind it.
        The record as it was is kept for a refusal of that call (:meth:`refused_run`), until the
        next such call; a report of off or of no state goes into it too (:meth:`observe`)."""
        head = self._heads.get(climate_id)
        if head is not None:
            self._before_run[climate_id] = replace(head)
            head.pending = head.kept = head.wake_until = None
            head.seen = head.running = head.excused = head.waking = False
            head.on()

    def refused_run(self, climate_id: str) -> None:
        """The call that ran the head, the last :meth:`active`, was refused and never went out
        (``HeadDrivers.unsent``): MXZ did not run the head, so its record is what it was before
        that call. A parked write is still waited for and its wake window still open, a woken
        run is still the write's, and the setpoint from before the last write is still in
        doubt, as if the call had never been made. What happened while the call was out stands:
        whether the room wants a setpoint of the head now (:meth:`wants`), and every report of
        off or of no state (:meth:`observe`), so a head seen off since is off, and a woken run
        that ended is over. Only the last run's call can be the one refused (MXZ sends a head
        one call at a time), and only once."""
        before = self._before_run.pop(climate_id, None)
        if before is not None:
            head = self._heads.get(climate_id)
            if head is not None:
                before.idle = head.idle
            self._heads[climate_id] = before

    def stop(self, climate_id: str) -> bool:
        """The head refused the last write: no more parked writes to it this run. True the
        first time, to be said once. The refused call never went out, so MXZ's write memory
        keeps nothing of its setpoint (``HeadDrivers.unsent``)."""
        head = self._head(climate_id)
        if head.stopped:
            return False
        head.stop("refused")
        return True

    def status(self, climate_id: str) -> ParkedStatus | None:
        """What the guard did with this head's parked writes this run (:class:`ParkedStatus`);
        None until a park has sent it one, held one back, found it at the target or stopped it.
        Reads nothing else and changes nothing."""
        head = self._heads.get(climate_id)
        return head.record() if head is not None else None
