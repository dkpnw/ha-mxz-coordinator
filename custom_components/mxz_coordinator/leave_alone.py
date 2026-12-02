"""Whether a head may be left on at its room's target, and when that stops for good. No Home
Assistant.

A room with Leave the head on at target (Discussion #166, Ask 1) keeps its head in the shared
heat or cool at the room's target once its run ends, and the head's own thermostat idles it
(``planner.left_alone``). This module decides two things the plan does not.

Who may be left on (:func:`ineligible`): a local head on ESPHome, which shows one setpoint
without a range and has reported an ``hvac_action`` since MXZ started. Any other head parks as
it does without the option.

When a head misbehaves (:class:`LeaveAloneGuard`), per head, on MXZ's monotonic clock as the
caller hands it in, following Ask 2's guard (``parked_setpoint``):

* It keeps running past the target. While the plan leaves it on, the room reads past its
  target on the far side by the overrun line (2 °F or 1 °C, the unit profile's
  ``leave_alone_overrun``) and the head is confirmed running that way (``HeadSight.running``)
  for ``LEAVE_ALONE_OVERRUN_SECONDS``: a trip. The room then parks as it would without the
  option, and is left on again only after its next run ends. A head that is not running never
  trips, so a lowered target with the head idle never does.
* It changes mode with no command of MXZ's. While the plan leaves it on in a mode, the head
  shows another and is then put back in it (MXZ's off heal, band heal or re-apply, or the
  head's own return): one change. A change the plan answers by no longer leaving the head on
  (an off a person pressed that is adopted, or MXZ's own park after a flip) is dropped
  uncounted, and so is anything across a dropout, which keeps its existing path.

``LEAVE_ALONE_TRIPS`` trips inside ``LEAVE_ALONE_TRIP_WINDOW``, or ``LEAVE_ALONE_MODE_CHANGES``
changes inside ``LEAVE_ALONE_MODE_CHANGE_WINDOW``, stop the head: it is not left on again for
the guard's life, which is one start of the coordinator (``heads.HeadDrivers`` builds one per
start). Each window is half-open, as MXZ's others are: an event exactly the window old no longer
counts. The fallback is MXZ's behaviour without the option: the room parks.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from .const import (
    LEAVE_ALONE_MODE_CHANGE_WINDOW,
    LEAVE_ALONE_MODE_CHANGES,
    LEAVE_ALONE_OVERRUN_SECONDS,
    LEAVE_ALONE_TRIP_WINDOW,
    LEAVE_ALONE_TRIPS,
    MODE_COOL,
    MODE_HEAT,
    UNAVAILABLE_STATES,
)
from .grid import single_setpoint

# Why a head may not be left on (:func:`ineligible`).
type Ineligible = Literal["not_esphome", "range_head", "no_hvac_action"]
# Why a head was stopped (:meth:`LeaveAloneGuard.stopped`).
type StopReason = Literal["overrun", "mode_changes"]
# What an overrun check did (:meth:`LeaveAloneGuard.overrun`); None when it did neither.
type Trip = Literal["tripped", "stopped"]


def ineligible(
    *, esphome: bool, attributes: Mapping[str, Any] | None, reports_action: bool,
) -> Ineligible | None:
    """Why a head may not be left on at target, or None when it may.

    ``esphome``: a local head on ESPHome (the registry test Ask 2's parked setpoint uses).
    ``attributes``: what the head shows, None for no state; a head with no state to tell from is
    taken as one without a single setpoint. ``reports_action``: it has reported an
    ``hvac_action`` since MXZ started (``HeadSight.reports_action``). Checked in that order.
    """
    if not esphome:
        return "not_esphome"
    if not single_setpoint(attributes):
        return "range_head"
    if not reports_action:
        return "no_hvac_action"
    return None


def past(mode: str, temp: float, target: float, line: float) -> bool:
    """Whether ``temp`` is past ``target`` on the far side for ``mode`` by ``line`` or more:
    above it in heat, below it in cool. Never for any other mode."""
    if mode == MODE_HEAT:
        return temp >= target + line
    if mode == MODE_COOL:
        return temp <= target - line
    return False


@dataclass(frozen=True, slots=True)
class LeaveAloneStatus:
    """What the guard did with one head this start, for diagnostics: its trips and the mode
    changes it counted, and why it was stopped (None while it is not)."""

    trips: int
    mode_changes: int
    stopped_reason: StopReason | None


@dataclass(slots=True)
class _Head:
    """One head's record.

    ``alone``: the mode the plan leaves the head on in, or None. ``away``: it left ``alone``
    with no command of MXZ's and has not been put back. ``over_since``: when the overrun this stretch is timing was first seen.
    ``trips`` and ``changes``: when each counted one happened, inside its window.
    ``tripped`` and ``changed``: how many this start. ``stopped``: why it is stopped, or None.
    """

    alone: str | None = None
    away: bool = False
    over_since: float | None = None
    trips: deque[float] = field(default_factory=deque)
    changes: deque[float] = field(default_factory=deque)
    tripped: int = 0
    changed: int = 0
    stopped: StopReason | None = None

    def count(self, events: deque[float], clock: float, window: float, most: int) -> bool:
        """Count one event at ``clock`` in ``events``; True once ``most`` are inside ``window``."""
        while events and clock - events[0] >= window:
            events.popleft()
        events.append(clock)
        return len(events) >= most

    def stop(self, reason: StopReason) -> None:
        self.stopped = reason
        self.alone = None
        self.away = False
        self.over_since = None


class LeaveAloneGuard:
    """Each head's trips and mode changes this start, and whether it is stopped (see the module
    docstring). ``overrun_line``: how far past the target, on the far side, a left-on head may
    run (the unit profile's ``leave_alone_overrun``)."""

    def __init__(self, overrun_line: float) -> None:
        self._line = overrun_line
        self._heads: dict[str, _Head] = {}
        # The mode each head last showed (None: no state), from every report, also before the
        # plan first leaves it on: the plan leaves on only a head that shows the mode.
        self._shown: dict[str, str | None] = {}

    def _head(self, climate_id: str) -> _Head:
        return self._heads.setdefault(climate_id, _Head())

    def left(self, climate_id: str, mode: str | None) -> None:
        """What the plan does with the head this compute: leaves it on in ``mode``, or not
        (None). A change ends the stretch: a change of mode the head was away from is dropped
        uncounted (the plan, not the head, took it out) and the overrun time stops. A stopped
        head is never timed or counted again (:meth:`overrun`, :meth:`report`)."""
        head = self._heads.get(climate_id)
        if head is None:
            if mode is None:
                return
            head = self._head(climate_id)
        if mode == head.alone:
            return
        head.alone = mode
        head.away = False
        head.over_since = None

    def report(self, climate_id: str, mode: str | None, clock: float) -> bool:
        """The head shows ``mode`` (None or an unavailable state: no state) at ``clock``. True
        when this stops it (the mode change limit, said once).

        While the plan leaves it on, a head that goes from that mode straight to another is
        away; back in that mode while still left on, it was put back: one change counted. No
        state ends an away uncounted, and a head that comes back from no state is not away."""
        shown = None if mode is None or mode in UNAVAILABLE_STATES else mode
        before = self._shown.get(climate_id)
        self._shown[climate_id] = shown
        head = self._heads.get(climate_id)
        if head is None or head.stopped is not None or head.alone is None:
            return False
        if shown is None:
            head.away = False
        elif shown != head.alone:
            head.away = head.away or before == head.alone
        elif head.away:
            head.away = False
            head.changed += 1
            if head.count(
                head.changes, clock, LEAVE_ALONE_MODE_CHANGE_WINDOW, LEAVE_ALONE_MODE_CHANGES,
            ):
                head.stop("mode_changes")
                return True
        return False

    def overrun(
        self, climate_id: str, *, temp: float, target: float, running: str | None, clock: float,
    ) -> Trip | None:
        """Check a left-on head at ``clock``: the room reads ``temp`` against its ``target``
        (the side the head is left on at), and the head is confirmed ``running`` that mode
        (``HeadSight.running``). ``"tripped"`` once both have held for
        LEAVE_ALONE_OVERRUN_SECONDS from the first check that saw them, which ends the stretch
        (:meth:`left` starts the next); ``"stopped"`` when that trip is the limit's. None
        otherwise, also for a head not left on or stopped."""
        head = self._heads.get(climate_id)
        if head is None or head.stopped is not None or head.alone is None:
            return None
        if running != head.alone or not past(head.alone, temp, target, self._line):
            head.over_since = None
            return None
        if head.over_since is None:
            head.over_since = clock
        if clock - head.over_since < LEAVE_ALONE_OVERRUN_SECONDS:
            return None
        head.alone = None
        head.away = False
        head.over_since = None
        head.tripped += 1
        if head.count(head.trips, clock, LEAVE_ALONE_TRIP_WINDOW, LEAVE_ALONE_TRIPS):
            head.stop("overrun")
            return "stopped"
        return "tripped"

    def next_due(self, climate_id: str) -> float | None:
        """When the overrun being timed trips, if nothing changes: the one wakeup this head
        asks for. None when nothing is timed."""
        head = self._heads.get(climate_id)
        if head is None or head.over_since is None:
            return None
        return head.over_since + LEAVE_ALONE_OVERRUN_SECONDS

    def stopped(self, climate_id: str) -> StopReason | None:
        """Why the head is no longer left on this start, or None while it may be."""
        head = self._heads.get(climate_id)
        return None if head is None else head.stopped

    def status(self, climate_id: str) -> LeaveAloneStatus | None:
        """What the guard did with this head (:class:`LeaveAloneStatus`); None for a head it has
        never been told is left on."""
        head = self._heads.get(climate_id)
        if head is None:
            return None
        return LeaveAloneStatus(head.tripped, head.changed, head.stopped)
