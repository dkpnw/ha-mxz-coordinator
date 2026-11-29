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

Every write the guard stops waiting for before the head showed it (the head left off, woke,
was stopped, or MXZ ran it) is handed back once (:meth:`ParkedSetpointGuard.unshown`), so
MXZ's write memory takes back the copy it counted. The value itself stays remembered while the
write can still land late, as a refused call's does; the guard times that late window
(:meth:`ParkedSetpointGuard.late`), ``ECHO_TIMEOUT`` from the first look that found the value
given up, the same wait after which it takes an unshown write as ignored. Once the window has
ended, the value is forgotten, so a person's press of it is a press. That covers every setpoint
MXZ gave up on for a head it parks with a setpoint, a refused run's included. A reload or
restart starts every head afresh: a window runs again from the first park after it.
"""

from __future__ import annotations

from dataclasses import dataclass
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


@dataclass(slots=True)
class _Head:
    """One head's parked writes.

    ``pending``: the last value sent, when the oldest write the head has not shown went out,
    and the setpoint the head showed as it went; ``unshown`` every value sent since that
    oldest one; ``given_up`` the unshown writes no longer waited for, not yet handed back.
    ``kept``: the last value sent once the head has shown it, or has left off before showing
    it, and that setpoint from before it. ``seen``: the head has shown the last write while
    off. ``running``: it is away from off now, not run by MXZ (someone's run or a dropout).
    ``excused``: the head back at the setpoint from before the last write puts nothing in
    doubt (it got there in a person's run, or while the room wanted no setpoint of it).
    ``idle``: the room wants no setpoint of the head now. ``wake_until``: the end of the last
    write's wake window. ``doubted``: one thing in doubt was taken as a person's this run.
    ``stopped``: no more parked writes this run. ``waking``: the run a parked write woke is
    still on (from its stop until the head is off or gone, or MXZ runs it).
    """

    stopped: bool = False
    doubted: bool = False
    pending: tuple[float, float, float | None] | None = None
    unshown: tuple[float, ...] = ()
    given_up: tuple[float, ...] = ()
    kept: tuple[float, float | None] | None = None
    seen: bool = False
    running: bool = False
    excused: bool = False
    idle: bool = False
    wake_until: float | None = None
    waking: bool = False

    def last(self) -> tuple[float, float | None] | None:
        """The last value sent and the setpoint from before it, or None."""
        if self.pending is not None:
            return (self.pending[0], self.pending[2])
        return self.kept

    def take(self) -> None:
        """The head shows the last write, off, for the first time: it is no longer waited for."""
        if self.pending is not None:
            written, _since, before = self.pending
            self.pending = None
            self.unshown = ()
            self.kept = (written, before)
            self.seen = True

    def give_up(self) -> None:
        """The writes the head has not shown are no longer waited for: they are handed back."""
        self.given_up = (*self.given_up, *self.unshown)
        self.unshown = ()

    def leave(self, *, excused: bool) -> None:
        """The head left off, not run by MXZ: the last write is no longer waited for, and the
        setpoint the head shows once it is off again is judged (:meth:`ParkedSetpointGuard.allow`).
        ``excused``: this run puts nothing in doubt; a later report of the same run keeps an
        earlier excuse, and a new run starts with none."""
        if self.pending is not None:
            written, _since, before = self.pending
            self.pending = None
            self.give_up()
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

    def stop(self) -> None:
        """No more parked writes; the writes the head never showed are given up."""
        self.stopped = True
        self.pending = self.kept = self.wake_until = None
        self.give_up()


class ParkedSetpointGuard:
    """Each head's parked writes this run, and whether it is stopped (see the module docstring)."""

    def __init__(self) -> None:
        self._heads: dict[str, _Head] = {}
        # Per head MXZ parks with a setpoint: each value given up, and when its late window ends.
        self._late: dict[str, dict[float, float]] = {}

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
            written, since, _before = head.pending
            if grid.already_at(shown, written):
                head.take()
            elif clock - since >= ECHO_TIMEOUT:
                head.stop()
                return "ignored"
            elif written == desired:
                return "hold"
            else:
                return "send"
        if grid.already_at(shown, desired):
            head.settle()
            return "hold"
        if head.kept is not None:
            _written, before = head.kept
            back = before is not None and grid.already_at(shown, before)
            if back and not head.excused:
                if head.doubted:
                    head.stop()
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
        head.unshown = (*head.unshown, value)
        head.kept = None
        head.seen = head.running = head.excused = False
        head.wake_until = clock + WAKE_WINDOW

    def settled(self, climate_id: str) -> None:
        """MXZ parked the head off with a setpoint wanted and it needs no write: it shows the
        target (``_Head.settle``)."""
        head = self._heads.get(climate_id)
        if head is not None:
            head.settle()

    def unshown(self, climate_id: str) -> tuple[float, ...]:
        """The writes given up before the head showed them, each once, for its write memory to
        take back the copy it counted: the head left off, woke or was stopped, or MXZ ran it.
        Never a write still waited for, nor one the head refused (:meth:`stop`)."""
        head = self._heads.get(climate_id)
        if head is None:
            return ()
        values, head.given_up = head.given_up, ()
        return values

    def late(
        self, climate_id: str, given_up: tuple[float, ...], clock: float, *, park: bool = False,
    ) -> tuple[float, ...]:
        """MXZ looks at a head whose write memory holds ``given_up``, the setpoints it gave up
        on (every copy taken back). Returns those whose late window has ended, each once, to be
        forgotten: by then a write the head will still show has shown. Each other one has a
        window running, ``ECHO_TIMEOUT`` from the first look that found it; a value no longer
        given up (shown, or written again) has none.

        Only a head looked at for a parked setpoint this run (``park``: a look from
        ``LocalDriver._async_park_setpoint``, an ESPHome head) has windows; every later look at
        it keeps them. Any other head keeps what it gave up on, as MXZ's write memory always
        has: a cloud head's reports can come minutes late.
        """
        windows = self._late.get(climate_id)
        if windows is None:
            if not park:
                return ()
            windows = {}
        due = tuple(value for value in given_up if value in windows and windows[value] <= clock)
        self._late[climate_id] = {
            value: windows.get(value, clock + ECHO_TIMEOUT) for value in given_up if value not in due
        }
        return due

    def watching(self, climate_id: str) -> bool:
        """Whether this head has late windows (:meth:`late`): MXZ has parked it this run."""
        return climate_id in self._late

    def rewritten(self, climate_id: str, value: float) -> None:
        """MXZ is writing ``value`` again: it is no longer given up, and its late window ends.
        Given up again, a window runs from the look that finds it."""
        windows = self._late.get(climate_id)
        if windows is not None:
            windows.pop(value, None)

    def waking(self, climate_id: str) -> bool:
        """Whether the head is in a run a parked write woke (:meth:`observe` said so), until it
        is off or gone again or MXZ runs it: no report of that run is a person's."""
        head = self._heads.get(climate_id)
        return head is not None and head.waking

    def observe(
        self, climate_id: str, mode: str | None, shown: float | None, grid: Grid, clock: float,
        *, held: bool = False,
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
        """
        head = self._heads.get(climate_id)
        if head is None:
            return False
        if head.stopped:
            if mode is None or mode in UNAVAILABLE_STATES or mode == MODE_OFF:
                head.waking = False
            return False
        if mode is None or mode in UNAVAILABLE_STATES:
            head.leave(excused=head.idle)
            return False
        if mode == MODE_OFF:
            last = head.last()
            if last is not None and grid.already_at(shown, last[0]):
                head.take()
            head.off_at(shown, grid)
            return False
        window = head.wake_until is not None and clock <= head.wake_until
        head.wake_until = None
        if head.idle:
            head.leave(excused=True)
            return False
        if window:
            reading = head.turned_on(shown, grid)
            if reading == "woke" or (reading == "doubt" and head.doubted):
                head.stop()
                head.waking = True
                return True
            if reading == "doubt":
                head.doubted = True
            head.leave(excused=True)
            return False
        head.leave(excused=held)
        return False

    def active(self, climate_id: str) -> None:
        """MXZ is running the head (a call that leaves it in a mode other than off): what
        follows is MXZ's, not a wake, and the last write is behind it."""
        head = self._heads.get(climate_id)
        if head is not None:
            head.give_up()
            head.pending = head.kept = head.wake_until = None
            head.seen = head.running = head.excused = head.waking = False

    def stop(self, climate_id: str) -> bool:
        """The head refused the last write: no more parked writes to it this run. The refused
        write's copy is its call's to take back, so only the writes before it that the head
        never showed are given up (:meth:`unshown`). True the first time, to be said once."""
        head = self._head(climate_id)
        if head.stopped:
            return False
        head.unshown = head.unshown[:-1]
        head.stop()
        return True
