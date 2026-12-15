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
  turned back on at the head after it is not turned off again for that disable (#198). Turning
  off acceptance ends the mirror. A witnessed turn-on also supersedes a deliberate disable
  while it waits for adoption. When a freeze floor or overheat ceiling run turns on the head,
  MXZ ends the mirror (``_perform_step``) so it can park the head once the room recovers.
* A safety rule acts: the room's freeze floor or overheat ceiling is tripped, the room has no
  usable reading (a reading lost past the 90 s hold of #199, which a reading missing at a reload
  or restart gets from the start, or stale past its maximum age), or the head ran past its
  target long enough for the overrun check to trip. A live reading restores control immediately.
  A new loss gets its own hold after 10 continuous seconds of valid readings.
  While a head is unavailable, every park of a head last seen running
  still needs a current reason. A remote turn-on can still be waiting for its first report.
* The room is not left alone by its documented rules (docs/FEATURES.md "What still parks it"):
  a standby hold, eco/away, a door/window pause, Dry, the house in the other mode, a seasonal
  lockout of the head's mode, or the room calling for the other mode. Eco and lockouts
  allow a park only while their temperature limits permit the head to idle.
* The documented exits that make MXZ forget which rooms it leaves alone let out the
  park that follows for every head (``coordinator._forget_left_alone``): the Coordinator switch
  turned on again ("back on parks a satisfied room's head") and the start of a fixed standby
  park, even one that ends before a compute sees it. A turn-on the option does not take (an
  adoption declined, a head turned on during eco/away or a standby hold, whose turn-on is not
  adopted when that ends either, or a head turned on through a door/window pause) lets out the
  park that follows for that head the same way. So does a turn-on the room's usual parks apply
  to as it is made (in a seasonal lockout of its mode, while the room waits for the other
  mode, or leaving Dry, ``planner.turned_on``): the park goes out also when the lockout or the
  wait has ended before a compute. A release given because the head's turn-on is
  one MXZ's rules never take (made during eco/away, a standby hold or a pause, one the usual
  parks apply to, or before the heads left the plan) is read by the plan too
  (:meth:`NeverOff.declined`), so no switch leaves such a head on. An issued eco park also
  releases the head until the next run. Safety parks confer no permission on a retry. Releases
  end when the head reports another mode (:meth:`NeverOff.observe`; a head out of sight has
  not: its release holds until it shows one)
  and at the first compute whose plan does not park the head (:meth:`NeverOff.planned`), so a
  head the plan runs or leaves on is judged afresh however long it stays in one mode.
* Accept changes made at the head is off and the plan parks the room until its next run: a head
  turned on at the wall is parked again, as documented. Neither this rule nor a release
  permits a park once the room calls for the mode the head is running.

Anything else is refused: the call is not sent, the delivery's remaining steps are dropped, one
WARNING says which room, head, action and why (repeats of the same refusal inside
``NEVER_OFF_LOG_SECONDS`` are counted, not logged), and diagnostics keep the count and the newest
``NEVER_OFF_KEPT``. The coordinator then leaves the room on in the head's mode, so the plan says
what the head does. An error while judging refuses the park, logged as an ERROR with its
traceback under the same limit as the WARNING: the guard never raises, and a fault that recurs
on every compute cannot flood the log.

The guard is a backstop. With the plan right, it refuses nothing; a refusal is a bug upstream.
"""

from __future__ import annotations

import logging
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from .const import (
    MODE_COOL,
    MODE_FAN_ONLY,
    MODE_HEAT,
    MODE_OFF,
    NEVER_OFF_KEPT,
    NEVER_OFF_LOG_SECONDS,
    UNAVAILABLE_STATES,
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
    ``calls_other`` and ``calls_same`` compare the room's live call or run with the head's mode.
    ``accept`` is Accept changes made at the head. ``turn_on_waits`` means MXZ witnessed a
    turn-on after the disable and still has to judge it.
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
    overrun_cleared: bool = False
    calls_same: bool = False
    turn_on_waits: bool = False
    last_visible: str | None = None


@dataclass(frozen=True, slots=True)
class Verdict:
    """Whether a park goes out, and why (:data:`Allowed` or :data:`Refused`)."""

    allowed: bool
    why: str


def verdict(act: str | None, facts: ParkFacts | None, repeat: bool) -> Verdict:
    """Whether ``act`` may be sent to a head whose room reads ``facts`` now (None: the head is
    in no room). ``repeat``: a documented release still applies to this head.
    The order is the module docstring's; the first that holds answers."""
    if act not in PARKS:
        return Verdict(True, "not_a_park")
    if facts is None or not facts.acts:
        return Verdict(True, "no_option")
    # Losing a report cannot confirm a park. Until the first mode is
    # known, still protect a witnessed press and pending sensor or idle retries.
    offline = facts.shows is None or facts.shows in UNAVAILABLE_STATES
    running = facts.last_visible if offline else facts.shows
    pending = offline and (facts.turn_on_waits or facts.reason in ("waiting_for_run", "no_reading"))
    if running not in RUNNING and not pending:
        return Verdict(True, "not_running")
    idle = not facts.calls_same
    exits: tuple[tuple[bool, Allowed], ...] = (
        (not facts.coordinator_on, "coordinator_off"),
        (not facts.enabled and not facts.disabled_at_head and not facts.turn_on_waits, "disabled"),
        (facts.floor, "floor"),
        (not facts.reading, "no_reading"),
        (facts.reason == "overrun" and not facts.overrun_cleared, "overrun"),
        (facts.standby, "standby"),
        (idle and facts.eco, "eco"),
        (facts.paused, "paused"),
        (facts.dry, "dry"),
        (running in RUNNING and running != facts.mode, "other_mode"),
        (idle and facts.locked_out, "lockout"),
        (running in RUNNING and facts.calls_other, "calling"),
        # A release cannot stand in for a safety condition that has cleared.
        (idle and repeat and facts.reason not in ("no_reading", "overrun"), "repeat"),
        (idle and not facts.accept and facts.reason == "waiting_for_run", "not_accepted"),
    )
    if (why := next((why for held, why in exits if held), None)) is not None:
        return Verdict(True, why)
    if not facts.enabled and facts.disabled_at_head:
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
        # Only releases from leave-alone control survive a delivery attempt.
        # Every other reason must hold again at each issue, including retries.
        self._let_out: set[str] = set()
        # Those of them whose head is on by a turn-on MXZ's rules never take (``declined``).
        self._declined: set[str] = set()
        # The mode each head last showed, for a report that follows an outage (:meth:`observe`).
        self._showed: dict[str, str] = {}
        self._logged: dict[tuple[str, str, str], float | None] = {}
        self._quiet: dict[tuple[str, str, str], int] = {}
        self.refused = 0
        self.recent: deque[Refusal] = deque(maxlen=NEVER_OFF_KEPT)

    def observe(self, climate_id: str, before: str | None, after: str | None) -> None:
        """The head reported: a change of mode starts a new stretch, judged afresh. The
        coordinator calls this first on every report of a head (``_on_head_change``).

        A head out of sight has not changed its mode: a park of it is judged by the mode it
        last showed (:func:`verdict`), so its stretch goes on through the outage and ends when
        it shows another mode. A head this guard first sees after an outage starts a new one."""
        if after is None or after in UNAVAILABLE_STATES:
            return
        if before is None or before in UNAVAILABLE_STATES:
            before = self._showed.get(climate_id)
        self._showed[climate_id] = after
        if before != after:
            self._let_out.discard(climate_id)
            self._declined.discard(climate_id)

    def release(self, climate_id: str, *, declined: bool = False) -> None:
        """The park MXZ makes of this head next is let out: a Coordinator switch turned on again
        parks every satisfied head (module docstring). It lasts until the head reports another
        mode or a compute's plan does not park it.

        ``declined``: the head is on by a turn-on MXZ's rules never take, made during eco/away,
        a standby hold or a door/window pause, where the room's usual parks apply
        (``planner.turned_on``), or before the heads left the plan (:meth:`declined`). A turn-on MXZ would take in another mode of the house is not one:
        the park that follows is let out, and a switch to the head's mode may still take it."""
        self._let_out.add(climate_id)
        if declined:
            self._declined.add(climate_id)

    def declined(self, climate_id: str) -> bool:
        """Whether this head, as it is on now, has a release given for a turn-on MXZ's rules
        never take. The plan reads it (``planner.RoomInput.declined``), so no switch leaves on
        a head whose park this guard lets out because its turn-on does not count."""
        return climate_id in self._declined

    def planned(self, acts: Mapping[str, str | None]) -> None:
        """A compute's plan wants each head in ``acts`` in its mode (None: no plan says). A head
        it does not park loses its release and its repeat: a later park of it is a new
        decision. A head not named keeps them."""
        self._let_out -= {climate_id for climate_id, act in acts.items() if act not in PARKS}
        self._declined &= self._let_out

    def allows(self, climate_id: str, payload: Mapping[str, Any], service: str = "") -> bool:
        """Check the service and any embedded mode together. Fail closed on bad input."""
        act = "invalid mode"
        facts: ParkFacts | None = None
        fault: Exception | None = None
        try:
            mode = MODE_OFF if service == "turn_off" else payload.get("hvac_mode")
            if mode is not None and not isinstance(mode, str):
                raise TypeError("hvac_mode must be a string")
            if mode not in PARKS:
                return True
            act = mode
            facts = self._facts(climate_id)
            judged = verdict(act, facts, climate_id in self._let_out)
        except Exception as err:  # noqa: BLE001 - any fault refuses the park (module docstring)
            fault = err
            judged = Verdict(False, "guard_error")
        if judged.allowed:
            if judged.why == "eco":
                self.release(climate_id)
            return True
        self.refused += 1
        try:
            self._refuse(climate_id, act, judged.why, facts, fault)
        except Exception:  # noqa: BLE001 - even a broken log handler must leave the send blocked
            return False
        return False

    def _refuse(
        self, climate_id: str, act: str, why: str, facts: ParkFacts | None, fault: Exception | None,
    ) -> None:
        """Record and log one refusal (``fault``: what made judging it fail), then leave the room
        on. The log is limited per head, action and reason (:meth:`_due`)."""
        room = climate_id if facts is None else facts.room
        reason = None if facts is None else facts.reason
        recording_fault = None
        try:
            now = self._clock()
        except Exception as err:  # noqa: BLE001 - keep counting without guessing elapsed time
            now, recording_fault = None, err
        quiet = self._due((climate_id, act, why), now)
        try:
            at = self._wall()
        except Exception as err:  # noqa: BLE001 - retain the refusal with a UTC timestamp
            at, recording_fault = datetime.now(UTC).isoformat(), err
        try:
            self.recent.append(Refusal(at, room, climate_id, act, why, reason))
        except Exception as err:  # noqa: BLE001 - the warning and keep-on still apply
            recording_fault = err
        if recording_fault is not None and quiet is not None:
            _LOGGER.error("MXZ: recording a refused %s for %s failed", act, climate_id, exc_info=recording_fault)
        if fault is not None and quiet is not None:
            _LOGGER.error("MXZ: judging a %s for %s failed; it is not sent", act, climate_id, exc_info=fault)
        if quiet is not None:
            _LOGGER.warning(
                "MXZ: not sending %s to %s (room %s): Leave the head on at target keeps a running "
                "head on unless a person asked or a safety rule acts, and %s%s",
                act, climate_id, room, _WHY_TEXT.get(why, why),
                f" ({quiet} more refused since the last warning)" if quiet else "",
            )
        if facts is not None and facts.shows in RUNNING:
            try:
                self._kept_on(climate_id, facts.shows)
            except Exception:
                if quiet is not None:
                    _LOGGER.exception("MXZ: keeping %s on after a refused %s failed", climate_id, act)

    def _due(self, key: tuple[str, str, str], now: float | None) -> int | None:
        """Whether a refusal under ``key`` (head, action, reason) is logged now: the count of
        those refused quietly since the last log, or None while inside ``NEVER_OFF_LOG_SECONDS``
        of it (this one is then counted)."""
        last = self._logged.get(key)
        if key not in self._logged or (last is not None and now is not None and now - last >= NEVER_OFF_LOG_SECONDS):
            self._logged[key] = now
            return self._quiet.pop(key, 0)
        if last is None:
            # The first warning had no clock. Start its quiet period on recovery.
            self._logged[key] = now
        self._quiet[key] = self._quiet.get(key, 0) + 1
        return None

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
