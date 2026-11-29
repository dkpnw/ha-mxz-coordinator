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
is stopped with one warning (and a turn-on is a wake, which MXZ does not adopt and parks
again). One person's action counts once: a head that a turn-on in doubt took off is not in
doubt again when it is parked back at that setpoint. While the room wants no setpoint of the
head (eco, a standby hold, a door/window pause, a disabled room, the Coordinator switch off, a
disabled hands-off room, a person's Dry held: :meth:`ParkedSetpointGuard.wants`), the head is
its person's, so a run in that time puts nothing in doubt. Off at any third setpoint, someone
set it, and it is sent the target once more. A reload or restart starts every head afresh.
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
    oldest one. ``kept``: the last value sent once the head has shown it, or has left off
    before showing it, and that setpoint from before it. ``seen``: the head has shown the last
    write while off. ``left``: it has left off since (someone's run or a dropout), and
    ``excused`` that leaving puts nothing in doubt (a person's run while the room wanted no
    setpoint of the head, or a turn-on already judged). ``idle``: the room wants no setpoint
    of the head now. ``wake_until``: the end of the last write's wake window. ``doubted``: one
    thing in doubt was taken as a person's this run. ``stopped``: no more parked writes this
    run.
    """

    stopped: bool = False
    doubted: bool = False
    pending: tuple[float, float, float | None] | None = None
    unshown: tuple[float, ...] = ()
    kept: tuple[float, float | None] | None = None
    seen: bool = False
    left: bool = False
    excused: bool = False
    idle: bool = False
    wake_until: float | None = None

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

    def leave(self, *, excused: bool) -> None:
        """The head left off, not run by MXZ: the last write is no longer waited for, and the
        setpoint the head shows once it is off again is judged (:meth:`ParkedSetpointGuard.allow`).
        ``excused``: this leaving puts nothing in doubt; a later report of the same run keeps
        an earlier excuse."""
        if self.pending is not None:
            written, _since, before = self.pending
            self.pending = None
            self.unshown = ()
            self.kept = (written, before)
        if self.kept is None:
            return
        self.excused = excused or (self.left and self.excused)
        self.left = True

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

    def stop(self, *, keep_unshown: bool = False) -> None:
        """No more parked writes. ``keep_unshown``: the head ignored them, and the writes it
        never showed are kept for :meth:`ParkedSetpointGuard.unshown`."""
        self.stopped = True
        self.pending = self.kept = self.wake_until = None
        if not keep_unshown:
            self.unshown = ()


class ParkedSetpointGuard:
    """Each head's parked writes this run, and whether it is stopped (see the module docstring)."""

    def __init__(self) -> None:
        self._heads: dict[str, _Head] = {}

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
                head.stop(keep_unshown=True)
                return "ignored"
            elif written == desired:
                return "hold"
            else:
                return "send"
        if grid.already_at(shown, desired):
            return "hold"
        if head.kept is not None:
            _written, before = head.kept
            back = before is not None and grid.already_at(shown, before)
            if back and not (head.left and head.excused):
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
        head.seen = head.left = head.excused = False
        head.wake_until = clock + WAKE_WINDOW

    def unshown(self, climate_id: str) -> tuple[float, ...]:
        """The writes an ignoring head never showed, once (for its write memory to take back)."""
        head = self._heads.get(climate_id)
        if head is None or not head.stopped:
            return ()
        values, head.unshown = head.unshown, ()
        return values

    def observe(
        self, climate_id: str, mode: str | None, shown: float | None, grid: Grid, clock: float,
    ) -> bool:
        """A head's report: ``mode`` and its setpoint ``shown``. True when it woke from a write.

        Off and showing the last write for the first time: taken. Unavailable, unknown or
        gone: the head left off. Any other mode inside the last write's wake window, with no
        command of MXZ's since (:meth:`active`), reads as ``_Head.turned_on`` says: a wake
        stops the head, and so does a second thing in doubt this run; the first is a person's
        run, as a third setpoint is. Outside the window, the head left off. A run or dropout
        while the room wants no setpoint of the head (:meth:`wants`) puts nothing in doubt.
        True only for the report that stops it.
        """
        head = self._heads.get(climate_id)
        if head is None or head.stopped:
            return False
        if mode is None or mode in UNAVAILABLE_STATES:
            head.leave(excused=head.idle)
            return False
        if mode == MODE_OFF:
            last = head.last()
            if last is not None and grid.already_at(shown, last[0]):
                head.take()
            return False
        if head.wake_until is not None and clock <= head.wake_until:
            head.wake_until = None
            reading = head.turned_on(shown, grid)
            if reading == "woke" or (reading == "doubt" and head.doubted):
                head.stop()
                return True
            if reading == "doubt":
                head.doubted = True
            head.leave(excused=True)
            return False
        head.wake_until = None
        head.leave(excused=head.idle)
        return False

    def active(self, climate_id: str) -> None:
        """MXZ is running the head (a call that leaves it in a mode other than off): what
        follows is MXZ's, not a wake, and the last write is behind it."""
        head = self._heads.get(climate_id)
        if head is not None:
            head.pending = head.kept = head.wake_until = None
            head.unshown = ()
            head.seen = head.left = head.excused = False

    def stop(self, climate_id: str) -> bool:
        """No more parked writes to this head this run. True the first time, to be said once."""
        head = self._head(climate_id)
        if head.stopped:
            return False
        head.stop()
        return True
