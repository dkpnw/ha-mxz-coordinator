"""MXZ never turns off a running head in a Leave the head on at target room unless a person
asked or a safety rule acts (#198, #199). No Home Assistant.

The rule. MXZ sends no ``off``, and no other idle-action park (``fan_only``), to the head of a
room whose Leave the head on at target acts for it (``coordinator._leaves_alone``) while that
head runs heat or cool and its room still calls in that mode or is at its target, left on.

The delivery queue asks :class:`NeverOff` about every call to a head as the call goes out
(``DeliveryQueue._async_issue``), the one place a command leaves MXZ for a head. The question is
answered from what the coordinator reads at that moment (:class:`ParkFacts`), not from the
compute that queued the call: a reason that held then and has cleared since (#199's off went out
after the reading came back) no longer counts.

A park to such a head goes out only when one of these holds now (:func:`verdict`):

* A person asked: the Coordinator switch is off (nothing is sent then, but a call already on its
  way is judged so), or the room is disabled. A disable MXZ made itself, mirroring an off pressed
  at the head (Accept changes made at the head), counts only while the head is still off: a head
  turned back on at the head after it is not turned off again for that disable (#198).
* A safety rule acts: the room's freeze floor or overheat ceiling is tripped, the room has no
  usable reading (a reading lost past the 90 s hold of #199, or stale past its maximum age), or
  the head ran past its target long enough for the overrun check to trip.
* The room is not left alone by its documented rules (docs/FEATURES.md "What still parks it"):
  a standby hold, eco/away, a door/window pause, Dry, the house in the other mode, a seasonal
  lockout of the head's mode, or the room calling for the other mode.
* The head is in the same stretch of being on that an earlier park was let out for (the head has
  not reported the park yet, or the park was lost): a repeat of a park already made, not a new
  decision. A stretch ends when the head reports another mode (:meth:`NeverOff.observe`). The
  documented exits that make MXZ forget which rooms it leaves alone let out the park that
  follows for every head's stretch (``coordinator._forget_left_alone``): the Coordinator switch
  turned on again ("back on parks a satisfied room's head") and the start of a fixed standby
  park, even one that ends before a compute sees it. A turn-on the option does not take (an
  adoption declined, or a head turned on through a door/window pause) lets out the park of
  that head's stretch the same way.
* Accept changes made at the head is off and the plan parks the room until its next run: a head
  turned on at the wall is parked again, as documented.

Anything else is refused: the call is not sent, the delivery's remaining steps are dropped, one
WARNING says which room, head, action and why (repeats of the same refusal inside
``NEVER_OFF_LOG_SECONDS`` are counted, not logged), and diagnostics keep the count and the newest
``NEVER_OFF_KEPT``. The coordinator then leaves the room on in the head's mode, so the plan says
what the head does. An error while judging refuses the park: the guard never raises.

The guard is a backstop. With the plan right, it refuses nothing; a refusal is a bug upstream.
"""

from __future__ import annotations

import logging
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from .const import (
    MODE_COOL,
    MODE_FAN_ONLY,
    MODE_HEAT,
    MODE_OFF,
    NEVER_OFF_KEPT,
    NEVER_OFF_LOG_SECONDS,
)

_LOGGER = logging.getLogger(__package__)

# The calls this guards: a mode that takes a running head out of heat or cool because its room
# is idle, as the plan's idle action, a park or a disable sends it.
PARKS = frozenset({MODE_OFF, MODE_FAN_ONLY})
RUNNING = frozenset({MODE_COOL, MODE_HEAT})

# Why a park may go out (:func:`verdict`).
type Allowed = Literal[
    # Not this rule's: not a park, no option acting for the head, or the head is not running.
    "not_a_park", "no_option", "not_running",
    # A person asked.
    "coordinator_off", "disabled",
    # A safety rule.
    "floor", "no_reading", "overrun",
    # Not left alone by the option's documented rules.
    "standby", "eco", "paused", "dry", "other_mode", "lockout", "calling",
    # A repeat of a park already made in this stretch, or a turn-on the option does not take.
    "repeat", "not_accepted",
]
# Why a park is refused: the plan leaves the room on, or the reason it parks for does not hold
# now. ``guard_error``: judging the park failed, so it is refused (fail safe).
type Refused = Literal["left_alone", "reason_cleared", "disabled_at_head", "guard_error"]


@dataclass(frozen=True, slots=True)
class ParkFacts:
    """One head's room as the coordinator reads it as a park goes out.

    ``acts``: Leave the head on at target acts for the head (the room has it, the head is
    eligible and not stopped). ``shows``: the head's mode now (None: no state). ``mode``: the
    shared mode.
    ``reason``: why the latest compute parks the room (``planner.ParkedBecause``, or
    ``"overrun"``), None when it leaves it on. The rest are read now: ``enabled``, and
    ``disabled_at_head`` for a disable MXZ made mirroring an off at the head; ``reading``: the
    room has a usable reading (healthy, or held through a dropout); ``floor``: its freeze floor
    or overheat ceiling is tripped; ``locked_out``: the head's mode's seasonal lockout holds;
    ``calls_other``: the room calls, or runs, the other mode; ``accept``: Accept changes made at
    the head.
    """

    room: str
    acts: bool
    shows: str | None
    mode: str
    reason: str | None
    coordinator_on: bool
    standby: bool
    enabled: bool
    disabled_at_head: bool
    reading: bool
    floor: bool
    eco: bool
    paused: bool
    dry: bool
    locked_out: bool
    calls_other: bool
    accept: bool


@dataclass(frozen=True, slots=True)
class Verdict:
    """Whether a park goes out, and why (:data:`Allowed` or :data:`Refused`)."""

    allowed: bool
    why: str


def verdict(act: str | None, facts: ParkFacts | None, repeat: bool) -> Verdict:
    """Whether ``act`` may be sent to a head whose room reads ``facts`` now (None: the head is
    in no room). ``repeat``: an earlier park of this head was let out in the stretch it shows
    now. The order is the module docstring's; the first that holds answers."""
    if act not in PARKS:
        return Verdict(True, "not_a_park")
    if facts is None or not facts.acts:
        return Verdict(True, "no_option")
    if facts.shows not in RUNNING:
        return Verdict(True, "not_running")
    exits: tuple[tuple[bool, Allowed], ...] = (
        (not facts.coordinator_on, "coordinator_off"),
        (not facts.enabled and not facts.disabled_at_head, "disabled"),
        (facts.floor, "floor"),
        (not facts.reading, "no_reading"),
        (facts.reason == "overrun", "overrun"),
        (facts.standby, "standby"),
        (facts.eco, "eco"),
        (facts.paused, "paused"),
        (facts.dry, "dry"),
        (facts.shows != facts.mode, "other_mode"),
        (facts.locked_out, "lockout"),
        (facts.calls_other, "calling"),
        (repeat, "repeat"),
        (not facts.accept and facts.reason == "waiting_for_run", "not_accepted"),
    )
    if (why := next((why for held, why in exits if held), None)) is not None:
        return Verdict(True, why)
    if not facts.enabled:
        return Verdict(False, "disabled_at_head")
    return Verdict(False, "left_alone" if facts.reason is None else "reason_cleared")


@dataclass(frozen=True, slots=True)
class Refusal:
    """One refused park, for diagnostics: when (ISO 8601 UTC), the room, the head, the action,
    why (:data:`Refused`) and the reason the plan parked the room for (None: none)."""

    at: str
    room: str
    head: str
    action: str
    why: str
    plan_reason: str | None


class NeverOff:
    """The guard (module docstring). ``clock``: MXZ's monotonic clock, for the log's rate limit;
    ``wall``: the wall clock as ISO 8601 UTC, for the record; ``facts``: what the coordinator
    reads for a head now (None: the head is in no room); ``kept_on``: the coordinator's answer
    to a refusal, which leaves the room on in the head's mode."""

    def __init__(
        self,
        *,
        clock: Callable[[], float],
        wall: Callable[[], str],
        facts: Callable[[str], ParkFacts | None],
        kept_on: Callable[[str, str], None],
    ) -> None:
        self._clock = clock
        self._wall = wall
        self._facts = facts
        self._kept_on = kept_on
        # The heads let out a park in the stretch they show now; a head that changes mode
        # starts a new stretch (:meth:`observe`).
        self._let_out: set[str] = set()
        self._logged: dict[tuple[str, str, str], float] = {}
        self._quiet: dict[tuple[str, str, str], int] = {}
        self.refused = 0
        self.recent: deque[Refusal] = deque(maxlen=NEVER_OFF_KEPT)

    def observe(self, climate_id: str, before: str | None, after: str | None) -> None:
        """The head reported: a change of mode starts a new stretch, judged afresh. The
        coordinator calls this first on every report of a head (``_on_head_change``)."""
        if before != after:
            self._let_out.discard(climate_id)

    def release(self, climate_id: str) -> None:
        """The park MXZ makes of this head in the stretch it shows now is let out: a Coordinator
        switch turned on again parks every satisfied head (module docstring)."""
        self._let_out.add(climate_id)

    def allows(self, climate_id: str, payload: Mapping[str, Any]) -> bool:
        """Whether a call carrying ``payload`` may go to the head now. Never raises: a failure
        while judging a park refuses it."""
        act = payload.get("hvac_mode")
        if act not in PARKS:
            return True
        facts: ParkFacts | None = None
        try:
            facts = self._facts(climate_id)
            judged = verdict(act, facts, climate_id in self._let_out)
        except Exception:
            _LOGGER.exception("MXZ: judging a %s for %s failed; it is not sent", act, climate_id)
            judged = Verdict(False, "guard_error")
        if judged.allowed:
            if facts is not None and facts.shows in RUNNING:
                self._let_out.add(climate_id)
            return True
        try:
            self._refuse(climate_id, str(act), judged.why, facts)
        except Exception:
            _LOGGER.exception("MXZ: recording a refused %s for %s failed", act, climate_id)
        return False

    def _refuse(self, climate_id: str, act: str, why: str, facts: ParkFacts | None) -> None:
        """Record and log one refusal, then leave the room on."""
        room = climate_id if facts is None else facts.room
        reason = None if facts is None else facts.reason
        self.refused += 1
        self.recent.append(Refusal(self._wall(), room, climate_id, act, why, reason))
        key = (climate_id, act, why)
        now = self._clock()
        last = self._logged.get(key)
        if last is None or now - last >= NEVER_OFF_LOG_SECONDS:
            quiet = self._quiet.pop(key, 0)
            self._logged[key] = now
            _LOGGER.warning(
                "MXZ: not sending %s to %s (room %s): Leave the head on at target keeps a running "
                "head on unless a person asked or a safety rule acts, and %s%s",
                act, climate_id, room, _WHY_TEXT.get(why, why),
                f" ({quiet} more refused since the last warning)" if quiet else "",
            )
        else:
            self._quiet[key] = self._quiet.get(key, 0) + 1
        if facts is not None and facts.shows in RUNNING:
            self._kept_on(climate_id, facts.shows)

    def diagnostics(self) -> dict[str, Any]:
        """The count of refused parks this start and the newest ones."""
        return {
            "refused": self.refused,
            "recent": [
                {
                    "at": r.at, "room": r.room, "head": r.head, "action": r.action,
                    "why": r.why, "plan_reason": r.plan_reason,
                }
                for r in self.recent
            ],
        }


_WHY_TEXT = {
    "left_alone": "the plan leaves the room on",
    "reason_cleared": "the reason the plan parked the room for no longer holds",
    "disabled_at_head": "the room was disabled only for an off at the head, and the head is on again",
    "guard_error": "judging the park failed",
}
