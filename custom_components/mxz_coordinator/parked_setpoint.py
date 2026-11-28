"""When a head parked off is sent its room's target, and when it is stopped for good. No Home Assistant.

A single-setpoint ESPHome head that MXZ parks ``off`` is sent the room's target
(``grid.parked_setpoint_call``) so it wakes at its wall controller showing it (Discussion
#166, Ask 2). Integrations other than the one tested may refuse that call, drop it, or turn
the head on. :class:`ParkedSetpointGuard` keeps one record per head, timed on MXZ's monotonic
clock with no wakeup of its own, so that a head that does any of those is written once and
then left alone for the rest of the coordinator's run, and no write is repeated while the last
one is still unshown. A reload or restart starts every head afresh.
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

# What allow() says of a parked write: send it, hold it, or the head ignored the last one
# (stopped now; said once).
type Verdict = Literal["send", "hold", "ignored"]


@dataclass(slots=True)
class _Head:
    """One head's parked writes.

    ``pending``: the last value sent and when the oldest write the head has not shown went
    out. ``attempted``: the last value sent, kept until the head shows it or MXZ runs the head,
    so a write lost to a dropout is not repeated. ``wake_until``: the end of the last write's
    wake window. ``stopped``: no more parked writes this run.
    """

    stopped: bool = False
    pending: tuple[float, float] | None = None
    attempted: float | None = None
    wake_until: float | None = None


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

        A head that shows the last write has taken it. Otherwise: held while stopped, while the
        last write is still unshown and within ``ECHO_TIMEOUT`` of the oldest unshown one (a new
        value may go, timed from that one), and when ``desired`` is the last value attempted.
        ``"ignored"`` once a write has stayed unshown past ``ECHO_TIMEOUT``: the head is
        stopped.
        """
        head = self._head(climate_id)
        if head.stopped:
            return "hold"
        if head.pending is not None:
            written, since = head.pending
            if grid.already_at(shown, written):
                head.pending = head.attempted = None
            elif clock - since >= ECHO_TIMEOUT:
                head.stopped = True
                head.pending = None
                return "ignored"
            elif written == desired:
                return "hold"
        if head.attempted == desired:
            return "hold"
        return "send"

    def sent(self, climate_id: str, value: float, clock: float) -> None:
        """``value`` went out at ``clock``: it waits for the head to show it."""
        head = self._head(climate_id)
        since = head.pending[1] if head.pending is not None else clock
        head.pending = (value, since)
        head.attempted = value
        head.wake_until = clock + WAKE_WINDOW

    def observe(
        self, climate_id: str, mode: str | None, shown: float | None, grid: Grid, clock: float,
    ) -> bool:
        """A head's report: ``mode`` and its setpoint ``shown``. True when it woke from a write.

        Off and showing the last write: taken. Unavailable, unknown or gone: the write is no
        longer waited for, and the head is not stopped. Any other mode inside the last write's
        wake window, with no command of MXZ's since (:meth:`active`): the head turned on
        because of it, and is stopped. True only for the report that stops it.
        """
        head = self._heads.get(climate_id)
        if head is None or head.stopped:
            return False
        if mode is None or mode in UNAVAILABLE_STATES:
            head.pending = None
            return False
        if mode == MODE_OFF:
            if head.pending is not None and grid.already_at(shown, head.pending[0]):
                head.pending = head.attempted = None
            return False
        woke = head.wake_until is not None and clock <= head.wake_until
        head.pending = None
        head.wake_until = None
        if woke:
            head.stopped = True
        return woke

    def active(self, climate_id: str) -> None:
        """MXZ is sending the head a mode other than off: what follows is MXZ's, not a wake."""
        head = self._heads.get(climate_id)
        if head is not None:
            head.pending = head.attempted = head.wake_until = None

    def stop(self, climate_id: str) -> bool:
        """No more parked writes to this head this run. True the first time, to be said once."""
        head = self._head(climate_id)
        if head.stopped:
            return False
        head.stopped = True
        head.pending = None
        return True
