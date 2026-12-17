"""The last change in MXZ's control of each room: what was asked, and what MXZ did.

Two records per room, shown on the room's thermostat, whose history Home Assistant keeps
(the plan sensor's history leaves the room rows out to stay under the Recorder's size limit):

- the last request: what was last asked of the room (turned on, turned off, a new target),
  who asked when that is known, and when. The request path writes it
  (``MXZCoordinator.async_request_room``).
- the last run change: what MXZ last did with the room's head (started it in heat or cool,
  or stopped running it), why, and when. Each compute writes it (:meth:`ChangeLog.ran`).

They are two facts with two owners, so neither is written over by the other: a room a person
turned off shows who asked, and that its head stopped because the room is off.

Kept in memory only. After a start both are empty until something changes, and the first
compute records nothing: what the room did before the start is not known here. No Home
Assistant.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

# What a request changed.
REQUEST_ON = "turned_on"
REQUEST_OFF = "turned_off"
REQUEST_TARGET = "target"

# Who asked. A request that came through Home Assistant with nothing to say who has None.
BY_PERSON = "person"  # a signed-in user's own action
BY_AUTOMATION = "automation"  # an automation or script, set off by another change
BY_HEAD = "head"  # a change made at the head, adopted (Accept changes made at the head)

# What MXZ did with the head: started it in a mode (the mode's own word), or this.
RUN_STOPPED = "stopped"
# Why it started: the room's own call, or its freeze floor or overheat ceiling.
REASON_CALL = "call"
REASON_FLOOR = "floor"

ATTR_LAST_REQUEST = "last_request"
ATTR_LAST_RUN_CHANGE = "last_run_change"


def _iso(stamp: float) -> str:
    return datetime.fromtimestamp(stamp, UTC).isoformat(timespec="seconds")


@dataclass(frozen=True, slots=True)
class Request:
    """The last thing asked of a room."""

    change: str
    by: str | None
    at: float

    def attributes(self) -> dict[str, Any]:
        return {"change": self.change, "by": self.by, "at": _iso(self.at)}


@dataclass(frozen=True, slots=True)
class RunChange:
    """The last thing MXZ did with a room's head."""

    change: str
    reason: str
    at: float

    def attributes(self) -> dict[str, Any]:
        return {"change": self.change, "reason": self.reason, "at": _iso(self.at)}


class ChangeLog:
    """Each room's last request and last run change, by the room's slug."""

    def __init__(self) -> None:
        self._requests: dict[str, Request] = {}
        self._runs: dict[str, RunChange] = {}
        # The mode each room's head was run in at the last compute (None: not run). A room
        # no compute has judged since the start is absent.
        self._running: dict[str, str | None] = {}

    def requested(self, slug: str, change: str, by: str | None, at: float) -> None:
        """A request changed the room: ``change`` is one of the ``REQUEST_`` words."""
        self._requests[slug] = Request(change, by, at)

    def ran(
        self, slug: str, mode: str | None, at: float, *, floor: bool, stopped: Callable[[str], str],
    ) -> None:
        """What this compute decided for the room's head: run it in ``mode``, or not (None).

        Recorded only when that differs from the compute before. ``floor``: the run is the
        room's freeze floor's or overheat ceiling's. ``stopped`` says why a room that was
        running no longer is, given the mode it ran in (``planner.stopped_because``), and is
        asked only then.
        """
        known = slug in self._running
        was = self._running.get(slug)
        self._running[slug] = mode
        if not known or mode == was:
            return
        if mode is None:
            assert was is not None  # it differs from mode, and the room is known
            self._runs[slug] = RunChange(RUN_STOPPED, stopped(was), at)
        else:
            self._runs[slug] = RunChange(mode, REASON_FLOOR if floor else REASON_CALL, at)

    def attributes(self, slug: str) -> dict[str, Any]:
        """The room's two records as its thermostat shows them; None for one not on record."""
        request, run = self._requests.get(slug), self._runs.get(slug)
        return {
            ATTR_LAST_REQUEST: None if request is None else request.attributes(),
            ATTR_LAST_RUN_CHANGE: None if run is None else run.attributes(),
        }
