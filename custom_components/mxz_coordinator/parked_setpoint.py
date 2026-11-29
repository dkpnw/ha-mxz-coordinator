"""When a head parked off is sent its room's target, and when it is stopped for good. No Home Assistant.

A single-setpoint ESPHome head that MXZ parks ``off`` is sent the room's target
(``grid.parked_setpoint_call``) so it wakes at its wall controller showing it (Discussion
#166, Ask 2). Integrations other than the one tested may refuse that call, drop it, or turn
the head on, or show it and then go back to the setpoint it had. :class:`ParkedSetpointGuard`
keeps one record per head, timed on MXZ's monotonic clock with no wakeup of its own, so that a
head that does any of those is written once and then left alone for the rest of the
coordinator's run, and a value is written once per parked spell: not again while it is
unshown, nor after the head has shown it, until the target moves or MXZ runs the head. The
driver tells the guard the setpoint the room wants of the head on every delivery
(:meth:`ParkedSetpointGuard.target`), also when the head needs no write, and the head
drivers tell it when an apply gives the head no delivery because its room wants no setpoint
of it: so a target that moves and comes back is written again, and so is one the room
stopped wanting of the head for a while (eco, a standby hold, a door/window pause, the
Coordinator switch off, a disabled hands-off room, a person's Dry held), when a press at the
wall in that time was not adopted.

A head that leaves ``off`` after a parked write, run by someone other than MXZ or dropped out,
is judged by the setpoint it shows once it is off again. Back at the write, nothing is owed.
Back at the setpoint it had before the write, it may be a head that went back by itself, so
that value is not written again in the spell (a head that turns on by itself after each write
is not written in a loop). At any third setpoint someone set it, and the value is written once
more: a press MXZ did not adopt does not stay on the head. Inside the wake window, a head that
turns on showing the write, no setpoint, or (before it has shown the write) the setpoint it
had, woke from the write; one that had shown the write and turns on at another setpoint, or
turns on at a third setpoint, was set by someone, and is not stopped. A reload or restart
starts every head afresh.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from .const import MODE_OFF, UNAVAILABLE_STATES
from .grid import Grid

# A head that leaves off this soon after a parked write (s) turned on because of it.
WAKE_WINDOW = 15.0
# A parked write the head has not shown this long after it went out (s) was ignored.
ECHO_TIMEOUT = 60.0

# What allow() says of a parked write: send it, hold it, or the head ignored the last one or
# went back from it to its old setpoint (stopped now; said once).
type Verdict = Literal["send", "hold", "ignored", "dropped"]


@dataclass(slots=True)
class _Head:
    """One head's parked writes.

    ``pending``: the last value sent, when the oldest write the head has not shown went out,
    and the setpoint the head showed as it went. ``kept``: the last value sent once the head
    has shown it, or has left off before showing it, and that setpoint from before it.
    ``left``: the head has left off since (someone else's run or a dropout) and has not been
    off showing the write again, so ``kept`` is not a write it showed. ``attempted``: the last value sent, kept
    until the room's target moves or it wants no setpoint of the head, MXZ runs the head or
    the head is set to some other value, so the same value is not written twice in one parked spell. ``wake_until``: the end of the last write's wake window.
    ``stopped``: no more parked writes this run.
    """

    stopped: bool = False
    pending: tuple[float, float, float | None] | None = None
    kept: tuple[float, float | None] | None = None
    left: bool = False
    attempted: float | None = None
    wake_until: float | None = None

    def last(self) -> tuple[float, float | None] | None:
        """The last value sent this spell and the setpoint from before it, or None."""
        if self.pending is not None:
            return (self.pending[0], self.pending[2])
        return self.kept

    def take(self) -> None:
        """The head shows the last write, off: it is no longer waited for, and is kept."""
        if self.pending is not None:
            written, _since, before = self.pending
            self.pending = None
            self.kept = (written, before)
        self.left = False

    def leave(self) -> None:
        """The head left off, not run by MXZ: the last write is no longer waited for, and is
        judged by the setpoint the head shows once it is off again (:meth:`ParkedSetpointGuard.allow`)."""
        if self.pending is not None:
            written, _since, before = self.pending
            self.pending = None
            self.kept = (written, before)
        self.left = self.kept is not None

    def set_by_someone(self, shown: float | None, grid: Grid) -> bool:
        """A head that turns on showing ``shown`` was set by someone, not woken by the last
        write: it shows a setpoint other than the write, and that is not the setpoint it had
        before the write unless it had already shown the write off."""
        last = self.last()
        if last is None or shown is None or grid.already_at(shown, last[0]):
            return False
        written_shown = self.kept is not None and not self.left
        before = last[1]
        return written_shown or before is None or not grid.already_at(shown, before)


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

        A head that shows the last write has taken it. Held while stopped, while the last write
        is still unshown and within ``ECHO_TIMEOUT`` of the oldest unshown one (a new value may
        go, timed from that one), and when ``desired`` is the last value attempted.
        ``"ignored"`` once a write has stayed unshown past ``ECHO_TIMEOUT``, and ``"dropped"``
        when a head that showed the last write shows the setpoint from before it again: the head
        is stopped. A head that left off since and shows that setpoint now is not stopped, and
        the value is still held. A head that shows some third value since was set by someone
        else, and may be written once more.
        """
        head = self._head(climate_id)
        if head.stopped:
            return "hold"
        if head.pending is not None:
            written, since, _before = head.pending
            if grid.already_at(shown, written):
                head.take()
            elif clock - since >= ECHO_TIMEOUT:
                head.stopped = True
                head.pending = None
                return "ignored"
            elif written == desired:
                return "hold"
        if head.kept is not None and not grid.already_at(shown, head.kept[0]):
            before = head.kept[1]
            if before is None or not grid.already_at(shown, before):
                head.kept = head.attempted = None
                head.left = False
            elif not head.left:
                head.stopped = True
                head.kept = None
                return "dropped"
        if head.attempted == desired:
            return "hold"
        return "send"

    def target(self, climate_id: str, target: float | None, grid: Grid) -> None:
        """The setpoint the room wants of this head, running or parked off, is ``target``.

        None when it wants none: the head is off for another reason (eco, a standby hold, a
        door/window pause, a disabled room), in fan_only, or given no delivery at all (the
        Coordinator switch off, a disabled hands-off room, a person's Dry held). Held to the
        head's band as ``grid.parked_setpoint_call`` holds it. None, or a value other than the
        last one attempted, is a moved target and starts a new parked spell: any value may be
        written again. Only ``attempted`` changes; an unshown write is still waited for and timed, a
        shown one still checked for a drop, and a stopped head stays stopped.
        """
        head = self._heads.get(climate_id)
        if head is None or head.attempted is None:
            return
        if target is None or grid.clamp(target, target)[0] != head.attempted:
            head.attempted = None

    def sent(self, climate_id: str, value: float, clock: float, before: float | None) -> None:
        """``value`` went out at ``clock`` to a head showing ``before``: it waits for the head
        to show it."""
        head = self._head(climate_id)
        since = head.pending[1] if head.pending is not None else clock
        head.pending = (value, since, before)
        head.kept = None
        head.left = False
        head.attempted = value
        head.wake_until = clock + WAKE_WINDOW

    def observe(
        self, climate_id: str, mode: str | None, shown: float | None, grid: Grid, clock: float,
    ) -> bool:
        """A head's report: ``mode`` and its setpoint ``shown``. True when it woke from a write.

        Off and showing the last write: taken (whether it is then dropped is :meth:`allow`'s,
        when it would write again). Unavailable, unknown or gone: the head left off; the write
        is no longer waited for, it is judged by the setpoint the head shows once off again,
        and the head is not stopped. Any other mode inside the last write's wake window, with no
        command of MXZ's since (:meth:`active`): the head turned on because of the write, and is
        stopped, unless it was set by someone (``_Head.set_by_someone``). Outside the window, or
        set by someone, the head left off. True only for the report that stops it.
        """
        head = self._heads.get(climate_id)
        if head is None or head.stopped:
            return False
        if mode is None or mode in UNAVAILABLE_STATES:
            head.leave()
            return False
        if mode == MODE_OFF:
            last = head.last()
            if last is not None and grid.already_at(shown, last[0]):
                head.take()
            return False
        woke = (
            head.wake_until is not None and clock <= head.wake_until
            and not head.set_by_someone(shown, grid)
        )
        head.wake_until = None
        if woke:
            head.stopped = True
            head.pending = head.kept = None
            return True
        head.leave()
        return False

    def active(self, climate_id: str) -> None:
        """MXZ is running the head (a call that leaves it in a mode other than off): what
        follows is MXZ's, not a wake, and the next park starts a new parked spell."""
        head = self._heads.get(climate_id)
        if head is not None:
            head.pending = head.kept = head.attempted = head.wake_until = None
            head.left = False

    def stop(self, climate_id: str) -> bool:
        """No more parked writes to this head this run. True the first time, to be said once."""
        head = self._head(climate_id)
        if head.stopped:
            return False
        head.stopped = True
        head.pending = head.kept = None
        return True
