"""The manual fan hold's decision: whether a fan speed a head shows is a person's pick.

Standard library only, so the simulator and the tests call it without Home Assistant.
``fan_hold.FanHold`` reads the head, the settings and the clock, calls these, and keeps the
result. A person's pick latches the head, and MXZ makes no fan write to it until it is handed
back, on the room's Fan auto switch or by the head reading "auto". MXZ's own writes, which a
head can show late, never latch it (``FanEcho``).

A speed asked for on the room's thermostat has a known sender, so nothing is worked out from
the head's reports: ``fan_pick`` holds it from the moment it is asked for. Until the head shows
that speed, a report of anything it could still be showing from before the request changes
nothing (``_read_pick``); an auto that is none of those hands the fan back, as for any hold.
Once the head shows the speed it is a hold like any other. What a head could still be showing
is what it was last seen at and every write MXZ sent it since (``FanEcho.unshown``), which no
hold, gesture or start forgets: every record a start reads keeps them (``FanRecord.queue``).
A record an earlier release wrote does not, and a start from one keeps a place for the write
it does not know (``restored``).

One head's state is a ``FanLatch``. Each head report is first passed to
``FanLatch.echo.caught_up``, then ``observe_fan`` reads the speed for the next fan write, and
``fan_step`` reads it and says what a delivery writes (``cloud_fan_step`` for a cloud head).
Which speeds boost may write, and where it steps between them, is the head's own
``fan_ladder.FanLadder``. A start's record comes back through ``restored`` and a Fan auto
gesture through ``fan_auto``.
What the room state store and the Fan auto switch keep of a head's hold is a ``FanRecord``,
which ``fan_record`` builds.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any, Self

from .const import (
    CLOUD_FAN_STEP_SECONDS,
    FAN_AUTO,
    FAN_OLDER_WRITES,
    IDLE_ACTION_FAN_ONLY,
    IDLE_SEED_MIN_ENTRY_AGE,
    MODE_COOL,
    MODE_FAN_ONLY,
    MODE_HEAT,
)
from .fan_ladder import NO_LADDER, FanLadder
from .logic import fan_for_delta

# Echo baselines, including adopted observations and held user tokens; these
# historical attribute names do NOT prove command delivery or token ownership.
# Dual-channel persistence is a workaround for the frozen lifecycle read oracle:
# clean states must not read extra data. Unavailable states use extra data.
# Publish memory changes synchronously to keep clean/extra snapshots coherent.
# Neither channel is a delivery journal or an arbitrary-crash guarantee.
ATTR_LAST_FAN_COMMAND = "last_fan_command"
ATTR_PRIOR_FAN_COMMAND = "prior_fan_command"
ATTR_OLDER_FAN_COMMANDS = "older_fan_commands"
ATTR_FAN_ON_PENDING = "fan_on_pending"
ATTR_OWN_FAN_SPEEDS = "own_fan_speeds"
ATTR_FAN_PICKED = "fan_picked"
ATTR_FAN_QUEUE = "fan_queue"
ATTR_FAN_UPGRADE = "fan_upgrade_writes_left"


def stored_token(value: Any) -> str | None:
    """A restored fan token, or None for anything that is not one."""
    return value if isinstance(value, str) else None


def older_tokens(value: Any) -> tuple[str, ...]:
    """Restored older echo baselines; anything but a list of tokens is none."""
    if not isinstance(value, list) or not all(isinstance(token, str) for token in value):
        return ()
    return tuple(value)


def own_tokens(value: Any) -> tuple[str, ...] | None:
    """Restored own speeds; anything but a list of tokens is none said (None)."""
    if not isinstance(value, list) or not all(isinstance(token, str) for token in value):
        return None
    return tuple(value)


def queue_tokens(value: Any) -> tuple[str | None, ...]:
    """A restored ``FanRecord.queue``: the speed the head was last seen at, None for not
    known, then at least one write it has yet to show. The first of those alone may be None,
    a write that is not known (``QUEUE_NOT_KEPT``). Anything else is none."""
    if not isinstance(value, list) or len(value) < 2:
        return ()
    seen, first, *sent = value
    if not all(token is None or isinstance(token, str) for token in (seen, first)) or not all(
        isinstance(token, str) for token in sent
    ):
        return ()
    return (seen, first, *sent)


def upgrade_writes(value: Any) -> int:
    """A restored ``FanRecord.upgrade``: a count above none, else none (0)."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


# How many fan writes MXZ sends a head, from the first start on this release from an earlier
# release's record, before every write that release sent it is behind the head. No head lags
# further than MXZ remembers its writes (``FanEcho``, F1's bound, docs/formal/PARKED-FINDINGS.md):
# a write from before that start still on its way after this many since would put the head
# further behind than that.
UPGRADE_WRITES = FAN_OLDER_WRITES + 2

# What a start reads where a record should have a queue and its release kept none
# (``restored``): the head was last seen at a speed that is not known, and may have one write
# of MXZ's still to show, which is not known either.
QUEUE_NOT_KEPT: tuple[str | None, ...] = (None, None)
# That write's place in what a head may show before a speed asked for on the thermostat
# (``_still_to_show``, kept in ``FanEcho.older`` and so in a waiting record's ``older``). No
# head lists it as a fan speed.
FAN_NOT_KNOWN = "?"


def pending_handback(data: Any, held: bool) -> bool:
    """Only a well-formed explicit instruction can override token inference."""
    return (
        held is False and data.get(ATTR_FAN_ON_PENDING) is True
        and all(data.get(key) is None or isinstance(data.get(key), str)
                for key in (ATTR_LAST_FAN_COMMAND, ATTR_PRIOR_FAN_COMMAND))
    )


@dataclass(frozen=True)
class FanRecord:
    """A head's fan hold as a start reads it (``FanHold.record``).

    MXZ's room state store keeps it as the head's ``fan`` record, and the Fan
    auto switch carries the same beside its state (``fan_hold.FanHoldRestoreData``,
    this record as Home Assistant's restore data).

    ``held`` is the one bool that decides a restart: the switch's own state
    cannot always carry it. The switch is unavailable while the head is
    missing from the state machine, so a head whose integration is unloaded
    or failed at shutdown leaves ``unavailable`` persisted — not an answer to
    "was this room held?". HA stores extra restore data beside the state
    whatever the state says, so the hold survives the outage that hid it.

    ``last``/``prior`` are the coordinator's echo memory for the head, the
    last two commanded or adopted tokens (None before any baseline). They
    permit bounded echo tolerance, not proof that a token came from us.
    Readers before this field ignore it; a record without it restores the
    bool alone.

    ``older`` is that memory's older end, only while the head was behind at the
    stop, oldest first. Absent otherwise, so most records keep their old shape.

    ``own_speeds`` is which of those remembered speeds can be MXZ's own writes,
    judged on the limits in force when they were remembered (``fan_record``): a
    start reads the memory on it (``read_saved``), not on limits a person changed
    since, as a Configure save does just before the reload that reads it. None
    is nothing said (a record from before this field among them): the start
    reads the memory on the head's ladder as it finds it.

    ``on_pending`` is earned only by explicit ON with no usable speed. It
    survives a saved restart and is consumed once by the first usable report,
    or cancelled by later OFF. It is not own-command or delivery provenance.
    Legacy/malformed instructions are absent; held truth always takes priority.

    ``picked`` is a speed asked for on the room's thermostat that the head had not
    shown yet (``FanLatch.picked``), kept only with a hold and only until the head
    shows it, so every other record keeps its old shape. With it, ``older`` is
    everything the head may show before that speed, in order and whole, an auto
    at its front too (``_still_to_show``).

    ``queue`` is the speed the head was last seen at (None for not known) and then the
    writes MXZ sent it since that it has yet to show, in order (``FanEcho.shown``,
    ``FanEcho.unshown``). Every record has it while a write is unshown, whoever drives
    the fan: a speed can be asked for on the room's thermostat after the start, and the
    head's late report of an auto MXZ sent before it must not end that hold. A hold's
    record keeps it too: a hold forgets the echo memory, and the writes still on their
    way to the head are not part of that. Absent once the head has shown everything, so
    such a record keeps its old shape, and a record without it says nothing is unshown.

    That holds for a record this release wrote. One an earlier release wrote has no queue
    whatever its head had yet to show, and the two are told apart by what the room state
    store says of itself (``resume.SavedState.fan_queues``). A start from the earlier
    release's record keeps a first place for the write it does not know (None,
    ``QUEUE_NOT_KEPT``), and that place stays in every record made after it until the head
    shows a write sent since (``FanEcho.unshown_at``).

    ``upgrade`` is how many more fan writes MXZ sends the head before every write the earlier
    release sent it is behind it (``FanEcho.legacy``), from the first start on this release
    from that release's record. Every record made before then has it, so a later start reads
    the head as that run did. Absent (0) otherwise, so other records keep their shape.
    """

    held: bool
    last: str | None = None
    prior: str | None = None
    on_pending: bool = False
    older: tuple[str, ...] = ()
    own_speeds: tuple[str, ...] | None = None
    picked: str | None = None
    queue: tuple[str | None, ...] = ()
    upgrade: int = 0

    def as_dict(self) -> dict[str, Any]:
        """Serialize for the restore store."""
        data: dict[str, Any] = {
            "held": self.held,
            ATTR_LAST_FAN_COMMAND: self.last,
            ATTR_PRIOR_FAN_COMMAND: self.prior,
        }
        # Absent means false, preserving the legacy payload when no explicit
        # handback awaits a report. Contradictory held truth always wins.
        if self.on_pending is True and self.held is False:
            data[ATTR_FAN_ON_PENDING] = True
        if self.older:
            data[ATTR_OLDER_FAN_COMMANDS] = list(self.older)
        if self.own_speeds is not None:
            data[ATTR_OWN_FAN_SPEEDS] = list(self.own_speeds)
        if self.picked is not None and self.held is True:
            data[ATTR_FAN_PICKED] = self.picked
        if self.queue:
            data[ATTR_FAN_QUEUE] = list(self.queue)
        if self.upgrade > 0:
            data[ATTR_FAN_UPGRADE] = self.upgrade
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Self | None:
        """Rebuild from the store; anything but a clean bool is no answer.

        A token that is not a string is no memory, not a different answer.
        """
        held = data.get("held")
        if not isinstance(held, bool):
            return None
        return cls(
            held,
            stored_token(data.get(ATTR_LAST_FAN_COMMAND)),
            stored_token(data.get(ATTR_PRIOR_FAN_COMMAND)),
            pending_handback(data, held),
            older_tokens(data.get(ATTR_OLDER_FAN_COMMANDS)),
            own_tokens(data.get(ATTR_OWN_FAN_SPEEDS)),
            stored_token(data.get(ATTR_FAN_PICKED)) if held else None,
            queue_tokens(data.get(ATTR_FAN_QUEUE)),
            upgrade_writes(data.get(ATTR_FAN_UPGRADE)),
        )


class FanEcho:
    """The fan speeds MXZ wrote to one head that the head may still show.

    ``last`` is the last speed commanded or adopted, and ``prior`` the one
    before it: a head can briefly still show that one, so a speed is a
    person's only if it is neither. A head can lag further than that (F1,
    docs/formal/PARKED-FINDINGS.md): ``older`` holds the speeds MXZ wrote that
    this head may yet show, in the order written, a speed written twice
    appearing twice. Its reports drop what came before them, so a head caught
    up leaves the last write alone in it (see ``caught_up``). ``None`` means no
    memory yet, and an empty ``older`` no older write.

    The latch sets its own baseline by starting a new one: a hold, an adopted
    speed, a stamp of ``auto``, a restore.

    ``own_speeds`` is what a start's record said of the memory it restored: which
    of its speeds can be MXZ's own (``FanRecord.own_speeds``), None for nothing
    said. It goes with that memory as it rolls, and a new baseline starts without it.

    All of that is tolerance for reading a report with no known sender, and a new
    baseline drops it. What MXZ sent the head is a fact, kept apart from it and through
    every baseline (``rebased``): ``shown`` is the speed the head was last seen at (None
    for not known), and ``unshown`` every write MXZ sent it since that its reports have
    not passed, in the order sent. A speed asked for on the room's thermostat is read on
    these (``_still_to_show``), so an auto MXZ sent is never taken for a person's. A
    start's record keeps both while a write is unshown (``queue``), so they are never
    worked out from the echo memory. The first of ``unshown`` is None after a start from a
    record that kept no queue (``restored``): one write from before that start, which is not
    known, may still be on its way.

    ``legacy`` is how many more writes MXZ sends the head before every write an earlier release
    sent it is behind it (``UPGRADE_WRITES`` from the first start on this release from that
    release's record, none otherwise). Each write sent counts one, and the count goes with the
    memory through every baseline and into every record (``FanRecord.upgrade``). While any are
    left, the head's late report of a speed asked for on the thermostat after an auto at its
    remote is read as the earlier release read it (``_read_pick``).
    """

    def __init__(
        self, last: str | None = None, prior: str | None = None, older: Iterable[str] = (),
        own_speeds: Iterable[str] | None = None, *,
        shown: str | None = None, unshown: Iterable[str | None] = (), legacy: int = 0,
        single: bool = False,
    ) -> None:
        self.single = single
        self.last = last
        self.prior = prior
        self.older: deque[str] = deque(older, maxlen=FAN_OLDER_WRITES + 2)
        self.own_speeds = None if own_speeds is None else tuple(own_speeds)
        self.shown = shown
        self.unshown: deque[str | None] = deque(unshown, maxlen=FAN_OLDER_WRITES + 2)
        self.legacy = legacy

    def rebased(self, observed: str | None = None, prior: str | None = None) -> FanEcho:
        """A new baseline at the speed the head shows, with what MXZ sent it kept.

        ``observed`` is that speed and ``prior`` the one remembered before it (None for
        the same speed). With no ``observed`` nothing is remembered at all, as after a
        standby hold. Either way the writes the head has yet to show stay (``unshown``):
        a hold, a Fan auto gesture or a stamp of auto is about who drives the fan, and
        changes nothing about what is still on its way to the head.
        """
        if observed is None:
            return FanEcho(shown=self.shown, unshown=self.unshown, legacy=self.legacy)
        return FanEcho(
            observed, observed if prior is None else prior,
            shown=observed, unshown=self.unshown_at(observed), legacy=self.legacy,
        )

    def unshown_at(self, observed: str) -> tuple[str | None, ...]:
        """The writes still unshown once the head is seen at ``observed``, oldest first.

        The speed it was already seen at passes nothing: it has not moved. A speed MXZ
        sent it is the earliest such write left, and that write and those before it are
        behind the head. Any other speed was set at the head and passes nothing either:
        every write MXZ sent is still on its way.

        While the first write is one that is not known (None), a speed MXZ sent since may
        be that one. It is the earliest it can be, so it alone is behind the head, and the
        writes sent since all stay.
        """
        unshown = tuple(self.unshown)
        if observed == self.shown or observed not in unshown:
            return unshown
        if unshown[0] is None:
            return unshown[1:]
        return unshown[unshown.index(observed) + 1:]

    def sending(self, token: str) -> None:
        """A fan speed is going out to the head: it joins the writes it has yet to show.

        Every one does, a rewrite of the write before it too: the head can show the first,
        then a speed set at its remote, then the rewrite. So does a write of the speed the
        head already shows: no report can show it arriving, so it stays unshown until the
        head shows a later write. Past the memory's length the oldest goes first (F1's
        limits, docs/formal/PARKED-FINDINGS.md). It is one of the writes still to send before
        an earlier release's writes are behind the head (``legacy``).
        """
        self.unshown.append(token)
        if self.legacy > 0:
            self.legacy -= 1

    def queue(self) -> tuple[str | None, ...]:
        """What a start's record keeps of these (``FanRecord.queue``): the speed the head was
        last seen at (None before it has been seen at any), then the unshown writes. Nothing
        once the head has shown everything it was sent."""
        if not self.unshown:
            return ()
        return (self.shown, *self.unshown)

    def _seen_at(self, observed: Any) -> None:
        """The head is seen at ``observed``: the writes it has passed leave ``unshown``."""
        if isinstance(observed, str) and observed != self.shown:
            self.unshown = deque(self.unshown_at(observed), maxlen=self.unshown.maxlen)
            self.shown = observed

    def wrote(self, token: str, *, single: bool = False) -> None:
        """Roll the memory for a fan speed MXZ is sending.

        A rewrite of the token already commanded rolls nothing (see
        ``FanHold._async_write``). With no memory yet, as after a start or a
        hold, it starts from the two before this one, which the head may still
        show (F1's cost, docs/formal/PARKED-FINDINGS.md). ``auto`` counts like a
        speed in it: a later report of ``auto`` may be that first one.
        """
        self.sending(token)
        self.single = single
        last = self.last
        if single:
            # The previous local command showed or expired before this one went out.
            # Keep the unchanged reading across lost calls, never a chain of lost
            # speeds. The thermostat's ordered queue (unshown) is independent.
            self.older.clear()
            if self.shown is not None and self.shown != token:
                self.older.append(self.shown)
            self.older.append(token)
        if token == last:
            return
        prev = self.prior
        self.prior = token if last is None else last
        self.last = token
        if last is None or single:
            return
        memory = self.older
        if not memory:
            memory.extend(dict.fromkeys(written for written in (prev, last) if written is not None))
        memory.append(token)

    def own(self, observed: str) -> bool:
        """Whether a speed the head shows can be one MXZ wrote: never a person's pick.

        One of the last two, or an older write the head's reports haven't
        passed yet. ``auto`` is not asked about: its report releases a hold
        whatever is remembered.
        """
        if observed in (self.last, self.prior):
            return True
        return observed in self.older_commands()

    def _pass_unknown(self, observed: Any) -> bool:
        """Replace a leading unknown write (``FAN_NOT_KNOWN``) with the first report that can
        be it: an auto, or a speed remembered after it."""
        memory = self.older
        if FAN_NOT_KNOWN not in memory:
            return False
        place = memory.index(FAN_NOT_KNOWN)
        if observed not in tuple(memory)[:place] and (observed == FAN_AUTO or observed in memory):
            after = tuple(memory)[place + 1:]
            memory.clear()
            memory.extend((observed, *after))
            return True
        return False

    def caught_up(self, observed: Any) -> bool:
        """A head's report: the writes before it are behind the head for good.

        A head shows its writes in order, so it can't show those again, and a
        pick of one from here is a pick. A speed written more than once counts as
        its earliest write left: this report may be that one, with the rest of
        the writes still coming. A report of ``prior`` drops nothing, which is
        wider than it has to be and only for a head still one write behind.

        A report of the last command with no other write left has caught up, and
        the memory stays as that one write. The next write adds to it, so a speed
        the head has passed doesn't come back. That can't tell a head that jumped
        straight to the last of two writes of a speed, so the writes between
        stay echoes until a report rules them out (F1's cost,
        docs/formal/PARKED-FINDINGS.md).

        What MXZ sent the head is read the same way and apart from that (``unshown_at``),
        and the record keeps it (``queue``).

        A memory with a place for a write that is not known (``FAN_NOT_KNOWN``, from a speed
        asked for on the thermostat after a start whose record kept no queue) takes the
        head's first report that can be that write as that write: an auto, or a speed
        remembered after the place. The report takes the place and passes what was before
        it, and everything after it is still to come.

        Returns whether the memory changed.
        """
        previous = self.shown
        self._seen_at(observed)
        if self.single and self.shown != previous:
            # The speed shown before this command is no longer an unchanged reading.
            # A bounce to the prior command still belongs to the command pair.
            if len(self.older) > 1:
                self.older.popleft()
                return True
            return False
        if self._pass_unknown(observed):
            return True
        memory = self.older
        if not memory or observed not in memory:
            return False
        changed = False
        if observed == self.last or observed != self.prior:
            changed = memory[0] != observed
            while memory[0] != observed:
                memory.popleft()
        return changed

    def older_commands(self) -> list[str]:
        """The older writes this adds to the last two, oldest first, each once.

        Never one of the last two, never auto, and never the place for a write not known.
        """
        skip = (self.last, self.prior, FAN_AUTO, FAN_NOT_KNOWN)
        return [token for token in dict.fromkeys(self.older) if token not in skip]


@dataclass(frozen=True, slots=True)
class FanLatch:
    """One head's manual fan hold, as a decision reads it and leaves it.

    ``held`` is None until something decides it, which reads as not held.
    ``restored`` is a start's held-or-not truth, not yet read against a speed
    the head shows. ``on_pending`` is a Fan auto on given while the head showed
    no speed, waiting for its first one. ``rung`` is the index into the head's
    ladder, None when none is kept. ``unread`` is whether ``echo`` is still a
    start's memory with every token its record kept, not yet read on the speeds
    MXZ could have written (``read_saved``): a start restores before a slow head
    has listed its speeds. The head's reports move that memory as they move any
    (``FanEcho.caught_up``); the read keeps what they left.

    ``picked`` is a speed asked for on the room's thermostat that the head has not
    shown yet (``fan_pick``). The head is held while it is set; ``echo.older`` is then
    what the head may show before that speed, with that speed last (``_still_to_show``).
    """

    echo: FanEcho
    held: bool | None = None
    restored: bool | None = None
    on_pending: bool = False
    rung: int | None = None
    unread: bool = False
    picked: str | None = None

    @property
    def holds(self) -> bool:
        """Whether the head counts as held: a start's truth not yet read wins over the latch.

        The Fan auto switch shows this (off is held), and a stop saves it.
        """
        return self.restored if self.restored is not None else self.held is True


@dataclass(frozen=True, slots=True)
class FanLimits:
    """What the decision reads of the head, the settings and the clock.

    ``boost`` is whether fan boost is on. ``ladder`` is what boost may write to
    this head: its own speeds within the room's and the entry's limits, its own
    auto, and the thresholds between the speeds (``fan_ladder.fan_ladder``).
    ``resumed`` is whether this entry's coordinator switch came back on at the
    start, and ``age`` how long the entry has existed (None when it doesn't know).
    """

    boost: bool
    ladder: FanLadder
    eco_idle: bool
    idle_action: str
    resumed: bool
    age: timedelta | None


def observe_fan(
    latch: FanLatch, observed: str, act: str, delta: float, limits: FanLimits
) -> FanLatch:
    """Read the speed a head shows (``observed``, never None) for the manual fan hold.

    ``act`` is the mode this head is run in and ``delta`` how far its room is
    off target; the returned latch's ``held`` says whether MXZ leaves the fan
    alone. The report was passed to ``latch.echo.caught_up`` first, as every
    head report is. The hold moves off that OBSERVED speed:

    * a pending restore (the first speed observed after a restart, reload or
      standby release) is reconciled by ``reconcile_restored_hold``:
      restored truth beats token guessing
    * observed "auto"                 -> released (user handed control back)
    * observed token MXZ can't have written -> latched (a user departure;
      ``FanEcho.own`` absorbs the echo race where the head still reports
      the token we wrote one cycle ago, or an older write the head's
      reports haven't passed yet)
    * no echo memory yet (first compute with nothing restored): a
      non-"auto" reading seeds LATCHED, mirroring the engage-latch's "resume
      from the head's own state" — a manual pick that predates the restart
      is honored — UNLESS the reading is a speed the ladder would hold at
      the current delta, which is our own boost speed echoing back (see
      ``seed_matches_boost``), or our own fan_only idle on an established
      entry (see ``seed_is_own_idle``).

    A hold ends ONLY on a gesture: the Fan-auto switch, or an observed "auto".
    Room drift, target changes, and slider moves between speeds never release
    one, at any speed including max.

    History, because this rule got simpler twice: through v2.17.0 a slider-set
    hold at the head's top token ALSO merged back into auto on any cycle where
    the ladder would have commanded max anyway — a hold releasing itself with
    no user gesture. Through v2.18.0 a *departure* to that top token was
    likewise read as "hand it back", because HomeKit's fan slider has no
    "auto" stop and a user who latched a zone from Apple Home had no on-slider
    way out. The per-zone Fan-auto switch bridges to HomeKit as a plain toggle
    and is that way out, so both readings of "max means give it back" are
    gone: max now holds like any other speed.

    Because the coordinator only sees observed state per cycle — not events —
    a re-gesture to the SAME token the head already reports is invisible; that
    limitation is accepted. It is the remote's: a speed asked for on the room's
    thermostat is held by ``fan_pick``, and until the head shows it its reports are
    read by ``_read_pick`` and nothing below is.
    """
    if latch.picked is not None:
        return _read_pick(latch, observed)
    latch = read_saved(latch, limits.ladder)
    if latch.on_pending:
        return adopt(replace(latch, on_pending=False, restored=None), observed, limits.ladder.top)
    if latch.restored is not None:
        return reconcile_restored_hold(
            replace(latch, restored=None), observed, latch.restored, act, limits
        )

    echo = latch.echo
    if observed == FAN_AUTO:
        # Observed auto releases everything.
        if echo.last is None:
            # Baseline stamp: without it a head idle-at-auto since startup
            # keeps an empty command memory (the return-to-auto write is
            # idempotency-skipped), so a LATER live pick would arrive as an
            # ambiguous seed instead of a clean departure.
            echo = echo.rebased(FAN_AUTO)
        return replace(latch, held=False, echo=echo)

    seeding = echo.last is None
    departed = not seeding and not echo.own(observed)
    if not (seeding or departed):
        # A standing hold: no gesture this cycle, so nothing changes.
        return latch

    # A seed at exactly the speed the ladder would command right now is our
    # own boost speed echoing back, not a manual pick -> adopt it and keep
    # driving. A DEPARTURE never adopts: every slider move is a hold.
    if seeding:
        if seed_is_own_idle(observed, act, limits):
            # Baseline stamped so a slow echo of this token isn't a
            # departure; the return-to-auto write then proceeds.
            return replace(latch, held=False, echo=echo.rebased(observed))
        idx = seed_matches_boost(observed, act, delta, limits)
        if idx is not None:
            return adopt(latch, observed, idx)

    # Seed latched (not at auto, not our rung); a departure always latches.
    return hold_at(latch, observed)


def fan_pick(
    latch: FanLatch, token: str, observed: str | None, ladder: FanLadder
) -> FanLatch:
    """A fan speed asked for on the room's thermostat: the latch from that moment.

    ``token`` is the speed, the head's auto as ``FAN_AUTO``, and ``observed`` what the head
    shows now (None for none). The sender is known, so nothing is inferred: a person or an
    automation asked for exactly this, and the call goes to the head after it.

    A speed is held at once and waits to be shown (``picked``). Until the head shows it the
    hold stands through every report that can be from before the request (``_read_pick``): its
    old speed, an older write of MXZ's it had yet to show, MXZ's own auto among them, or nothing
    at all because it refused the call. So asking for the speed boost is running, or one it ran
    before, holds like any other. The memory becomes what the head may show before this speed,
    in order (``_still_to_show``), with this one last.

    Auto hands the fan back to boost, as the Fan auto switch does, and is remembered as a
    write of MXZ's own, so the head's report of it, and of anything it had yet to show, is no
    pick. A head that was held resumes from the ladder's top.

    Either one is sent to the head whatever it shows, so it joins the writes the head has yet
    to show (``FanEcho.unshown``) even when it is the speed the head shows already.

    Either replaces a restored truth still waiting for a speed, and a Fan auto on still
    waiting for one; a start's memory is read against the head's ``ladder`` first
    (``read_saved``), as for a Fan auto gesture.
    """
    was_held = latch.holds
    latch = replace(
        read_saved(latch, ladder), restored=None, on_pending=False, picked=None, unread=False,
    )
    echo = latch.echo
    shown = echo.shown if observed is None else observed
    unshown = tuple(echo.unshown) if observed is None else echo.unshown_at(observed)
    if token == FAN_AUTO:
        memory = FanEcho(
            echo.last, echo.prior, echo.older, echo.own_speeds,
            shown=shown, unshown=unshown, legacy=echo.legacy,
        )
        memory.wrote(FAN_AUTO)
        return replace(
            latch, held=False, echo=memory, rung=ladder.top if was_held else latch.rung,
        )
    to_come = (*_still_to_show(echo, observed), token)
    memory = FanEcho(token, token, to_come, shown=shown, unshown=unshown, legacy=echo.legacy)
    memory.sending(token)
    return replace(latch, held=True, picked=token, echo=memory)


def _still_to_show(echo: FanEcho, observed: str | None) -> tuple[str, ...]:
    """What a head showing ``observed`` may show before a write made now, oldest first.

    First what it shows, which a late report can repeat. Then every write MXZ sent it that it
    has not passed (``FanEcho.unshown_at``), in the order sent, so an auto among them keeps
    its place. That is whatever a hold, a Fan auto gesture or a start did to the echo memory
    since those writes went out: none of them takes a write back.

    A head showing no speed (None) may show its own auto first, and then the speed it was last
    seen at: what it shows next is not known, so a report of auto from it is not taken for a
    person's.

    A write from before a start that is not known (None in ``FanEcho.unshown``) keeps its
    place as ``FAN_NOT_KNOWN``. It may be an auto, or the very speed asked for, so the head's
    first report of either is taken for it and for nothing sent since (``FanEcho.caught_up``).
    """
    if observed is None:
        seen = () if echo.shown is None else (echo.shown,)
        first, unshown = (FAN_AUTO, *seen), tuple(echo.unshown)
    else:
        first, unshown = (observed,), echo.unshown_at(observed)
    return (*first, *(FAN_NOT_KNOWN if written is None else written for written in unshown))


def _read_pick(latch: FanLatch, observed: str) -> FanLatch:
    """A head's report read while a speed asked for on the thermostat waits to be shown.

    ``latch.echo.older`` is what the head may show from before the request, then the speed
    itself; the report has already moved it (``FanEcho.caught_up``).

    * The speed asked for, with nothing before it still to come: it is shown. It becomes a
      standing hold (``hold_at``), read from then on as any hold is.
    * Auto, when no auto is still to come: the head was sent none and showed none when the
      speed was asked for, so a person set it at the remote. It hands the fan back, as the
      head's auto does for any hold. The memory stays, so the writes the head had yet to show,
      the speed asked for among them, are not read as picks when they arrive.

      Until MXZ has sent the head ``UPGRADE_WRITES`` writes since the first start on this
      release from an earlier release's record (``FanEcho.legacy``), that auto can instead be
      one the earlier release sent, still on its way from a head further behind at the upgrade
      stop than the one place that start kept. The two can't be told apart, so the fan is
      handed back and the memory starts again at auto, as that release had it: the head's
      later report of the speed asked for is then held, as that release held it, whoever set
      the auto.
    * Anything else changes nothing and the hold stands: a write of MXZ's on its way, an auto
      that can be MXZ's own or the one the head showed when asked, that speed where it may be
      an earlier write, or another speed set at the remote. While a write from before a start
      is not known (``FAN_NOT_KNOWN`` still to come), the first auto and the first report of
      the speed asked for are each read as that write.

    So a head that never shows the speed (it refused the call, dropped it, or jumped past a
    write so its report reads as an earlier one) stays held until auto is set at its remote,
    Auto is asked for on the thermostat or Fan auto is turned on. The cost that is left: while
    an auto from before the request is still to come and the head never passes it, auto at
    the remote cannot be told from it and does not hand the fan back.
    """
    to_come = latch.echo.older
    if observed == latch.picked and all(written == observed for written in to_come):
        return hold_at(replace(latch, picked=None, restored=None), observed)
    if observed == FAN_AUTO and FAN_AUTO not in to_come:
        echo = latch.echo.rebased(FAN_AUTO) if latch.echo.legacy else latch.echo
        return replace(latch, held=False, picked=None, restored=None, echo=echo)
    return replace(latch, held=True, restored=None)


def fan_record(latch: FanLatch, observed: str | None, ladder: FanLadder) -> FanRecord:
    """What a start needs back of a head's hold and echo memory (``FanHold.record``).

    ``observed`` is the speed the head shows (None for none, or no head), and
    ``ladder`` what boost may write to it now (for ``own_speeds``). ``held`` is
    ``FanLatch.holds``. ``older`` is the older writes in the order written, so
    a last-two speed written earlier too keeps that place and a late report of it
    isn't read as the last write. The trailing last two are left out: the restore
    puts them back. So is a leading auto, which the head is showing or has
    passed, and which MXZ won't write again while it's showing.

    ``older`` is empty for a head showing the last write with no older speed
    left to read as an echo. That's what a prompt head looks like, and its record
    keeps its old shape. A head in the same state that was really showing an
    earlier write of that speed loses its place (F1's limits,
    docs/formal/PARKED-FINDINGS.md).

    ``queue`` is what MXZ sent the head that it has yet to show, behind the speed it was last
    seen at, until the head has shown it all (``FanEcho.queue``). None of it is trimmed, and
    every record has it: a hold's, and one with nothing asked for on the thermostat.

    A speed asked for on the thermostat and still waiting to be shown has its own record
    (``_waiting_record``).
    """
    if latch.picked is not None and latch.holds:
        return _waiting_record(latch)
    echo = latch.echo
    older = [] if not echo.older_commands() and observed == echo.last else _older_writes(echo)[0]
    while older and older[0] == FAN_AUTO:
        del older[0]
    return FanRecord(
        held=latch.holds,
        last=echo.last,
        prior=echo.prior,
        on_pending=latch.on_pending,
        older=tuple(older),
        own_speeds=_own_speeds(latch, ladder),
        queue=echo.queue(),
        upgrade=echo.legacy,
    )


def _waiting_record(latch: FanLatch) -> FanRecord:
    """The record of a hold whose speed, asked for on the thermostat, the head has yet to show.

    ``older`` is everything the head may show before that speed, as the latch keeps it
    (``FanLatch.picked``) less the speed itself, which ``restored`` puts back. Nothing is
    trimmed: an auto at its front is what tells a start that the head's report of auto is from
    before the request (``_read_pick``). ``queue`` is as in every record: the next request,
    or a hold that takes this one's place, reads what the head has yet to show from it.
    """
    echo = latch.echo
    return FanRecord(
        held=True, last=echo.last, prior=echo.prior, older=tuple(echo.older)[:-1],
        picked=latch.picked, queue=echo.queue(), upgrade=echo.legacy,
    )


def _own_speeds(latch: FanLatch, ladder: FanLadder) -> tuple[str, ...] | None:
    """Which remembered speeds a start may read as MXZ's own (``FanRecord.own_speeds``).

    A remembered speed is listed when boost may write it to the head now, or when
    the start's record listed it. MXZ wrote each of its own speeds on the limits
    in force at the time, and limits change only at a start, so this covers every
    speed MXZ can have written. A speed a Fan auto on adopted from a person, and
    that boost could not write, is in neither, so it stays a pick across a start
    (S11b, ``read_saved``).

    The list is oldest write first (the older writes, the prior, the last), each
    speed once, and never has auto: a start reads auto as auto whatever the record says. The record says
    nothing (None) when it carries no memory (a hold, or nothing remembered), when
    a start's memory is still unread and its record said nothing either, or when
    the head lists no speed now. Those are read on the head's ladder at the next
    start, as before this field.
    """
    echo = latch.echo
    if latch.holds or echo.last is None:
        return None
    if latch.unread:
        vouched = echo.own_speeds
    elif ladder == NO_LADDER:
        return None
    else:
        vouched = (*(echo.own_speeds or ()), *ladder.rungs)
    if vouched is None:
        return None
    remembered = dict.fromkeys((*_older_writes(echo)[0], echo.prior, echo.last))
    return tuple(token for token in remembered if token in vouched and token != FAN_AUTO)


def _older_writes(echo: FanEcho) -> tuple[list[str], list[str]]:
    """``echo.older`` split into the older writes and the last two at its end.

    The memory ends with the last write when it has one, the prior before it
    unless a report has dropped it (``FanEcho.caught_up``), so the second list
    is those two, the last alone, or nothing.
    """
    older = list(echo.older)
    last_two: list[str] = []
    for written in (echo.last, echo.prior):
        if older and older[-1] == written:
            last_two.insert(0, older.pop())
    return older, last_two


def fan_read(
    latch: FanLatch,
    observed: str | None,
    act: str,
    delta: float = 0.0,
    *,
    limits: FanLimits,
) -> FanLatch:
    """The manual fan hold read on a head MXZ sends no fan, and nothing written.

    A head paused for an open door or window (``act`` off), or one a person runs in dry
    under Allow Dry (``act`` dry). ``observed`` is the speed it shows, its auto read as
    ``FAN_AUTO`` (``FanLadder.reading``); the report was passed to ``latch.echo.caught_up``
    first. MXZ set no speed there, so the read has no delta. With boost off, no auto on the
    head, or no speed showing, nothing is read.
    """
    if not limits.boost or limits.ladder.auto is None or observed is None:
        return latch
    return observe_fan(latch, observed, act, delta, limits)


def fan_step(
    latch: FanLatch,
    observed: str | None,
    act: str,
    delta: float,
    *,
    limits: FanLimits,
    one_rung: bool = False,
) -> tuple[FanLatch, str | None]:
    """One delivery's fan boost step at a head: the latch it leaves, and the token to write.

    ``observed`` is the speed the head shows, its auto read as ``FAN_AUTO``
    (``FanLadder.reading``); the report was passed to ``latch.echo.caught_up``
    first. ``act`` is the mode the delivery runs and ``delta`` how far the room
    is off target. None is no write; a token is the hold's own (``FAN_AUTO``
    for the head's auto, ``FanLadder.command``). The caller rolls the echo
    memory as it writes the token (``FanEcho.wrote``).

    With boost off, no auto on the head (no way to release a hold or hand a
    satisfied head back), or no speed showing, nothing is read or written.
    Otherwise ``observe_fan`` reads the hold first, because a hold also stops
    the hand-back to auto. A head held gets no write. A head in cool or heat
    outside eco idle gets the speed of its ladder for ``delta``, stepping from
    the rung it keeps (``one_rung``: one speed at most, as a cloud head steps);
    a head whose ladder has no speed keeps the fan it has. Fan_only or eco idle
    gets auto and drops the rung; off drops the rung and gets no write. Every
    rung is a speed the head lists, so the only other no-write is a token it
    already shows.
    """
    if not limits.boost or limits.ladder.auto is None or observed is None:
        return latch, None
    latch = observe_fan(latch, observed, act, delta, limits)
    return _step(latch, observed, act, delta, limits, one_rung=one_rung)


def _step(
    latch: FanLatch, observed: str, act: str, delta: float, limits: FanLimits,
    *, one_rung: bool,
) -> tuple[FanLatch, str | None]:
    """``fan_step``'s decision on a latch ``observe_fan`` has read."""
    ladder = limits.ladder
    if latch.held is True:
        return latch, None
    if act in (MODE_COOL, MODE_HEAT) and not limits.eco_idle:
        if ladder.top is None:
            return replace(latch, rung=None), None
        cur = 0 if latch.rung is None else min(latch.rung, ladder.top)
        rung = fan_for_delta(
            delta=delta, cur_idx=cur, up_at=ladder.up_at, down_at=ladder.down_at,
            max_idx=ladder.top,
        )
        if one_rung and rung != cur:
            rung = cur + (1 if rung > cur else -1)
        latch = replace(latch, rung=rung)
        token = ladder.rungs[rung]
    elif act == MODE_FAN_ONLY or limits.eco_idle:
        latch = replace(latch, rung=None)
        token = FAN_AUTO
    else:
        return replace(latch, rung=None), None
    if observed == token:
        return latch, None
    return latch, token


def cloud_fan_step(
    latch: FanLatch,
    observed: str,
    act: str,
    delta: float,
    *,
    limits: FanLimits,
    since: float,
) -> tuple[FanLatch, str | None, float | None]:
    """A cloud batch's fan step: the latch it leaves, the token it carries, and the wait.

    ``fan_step`` one speed at a time. A boost speed goes out at most once per
    ``CLOUD_FAN_STEP_SECONDS``; ``since`` is the time since the last one (a start
    counts as one). A speed held back carries nothing and returns the seconds
    until it is due, so the plan wakes then. A boost speed's rung is not kept
    here: it counts once the batch goes out (``FanHold.sent``), so a batch the
    write interval holds doesn't climb on while it waits. The latch is left as
    ``observe_fan`` read it, with the rung that read found (a start's or a
    waiting Fan auto on's, read from the speed the head shows), and the next
    step goes on from there. Everything else (the hold, a hand-back to auto, a
    speed the head already shows, off) is kept as ``fan_step`` leaves it.
    """
    if not limits.boost or limits.ladder.auto is None:
        return latch, None, None
    latch = observe_fan(latch, observed, act, delta, limits)
    stepped, token = _step(latch, observed, act, delta, limits, one_rung=True)
    if token is None or token == FAN_AUTO:
        return stepped, token, None
    if since < CLOUD_FAN_STEP_SECONDS:
        return latch, None, CLOUD_FAN_STEP_SECONDS - since
    return latch, token, None


@dataclass(frozen=True, slots=True)
class EchoCaughtUp:
    """The head's report of a speed put MXZ's earlier fan writes behind it
    (``FanEcho.caught_up`` changed the memory): the hold is published."""


@dataclass(frozen=True, slots=True)
class KeepLatch:
    """The hold :func:`fan_step` left is kept, and published."""

    latch: FanLatch


@dataclass(frozen=True, slots=True)
class WroteFan:
    """``token`` is remembered as MXZ's own (``FanEcho.wrote``), and published, before it goes
    out: the head's report of it can come back while the write is running."""

    token: str


@dataclass(frozen=True, slots=True)
class SendFan:
    """The head is sent ``set_fan_mode`` with ``token``."""

    token: str


type BoostStep = EchoCaughtUp | KeepLatch | WroteFan | SendFan


def fan_boost(
    latch: Callable[[], FanLatch],
    observed: str | None,
    act: str,
    delta: float,
    *,
    boost: bool,
    auto: str | None,
    limits: Callable[[], FanLimits],
) -> tuple[BoostStep, ...]:
    """A local delivery's fan boost step at a head (``"boost"``, or the hand-back), in order.

    ``observed`` is the speed the head shows (None with no state), its auto read as
    ``FAN_AUTO``, and ``auto`` the head's own auto token (``FanLadder.auto``). Nothing at all
    with fan boost off (``boost``); with no auto on the head (no way to release a hold or
    return a satisfied head to auto: the head's fan is left entirely alone); or with no speed
    showing (a head
    still loading: nothing to reconcile a restored hold or the latch against, and a write would
    override a speed nobody can see; restored truth stays pending and a standing hold stands).

    Otherwise the head's hold (``latch``, read now) takes the report first
    (``FanEcho.caught_up``), then :func:`fan_step` decides, with ``limits`` read after that. Its
    hold is kept, and a token to send is remembered before it is sent.
    """
    if not boost or auto is None or observed is None:
        return ()
    held = latch()
    caught = held.echo.caught_up(observed)
    held, token = fan_step(held, observed, act, delta, limits=limits())
    return (
        *((EchoCaughtUp(),) if caught else ()),
        KeepLatch(held),
        *((WroteFan(token), SendFan(token)) if token is not None else ()),
    )


def reconcile_restored_hold(
    latch: FanLatch, observed: str, held: bool, act: str, limits: FanLimits
) -> FanLatch:
    """Consume a restored hold truth (``held``) against the first speed the head reports.

    The Fan-auto switch restores the held/not-held bool and, for a zone that
    was not held, the previous incarnation's command/observation baselines
    (already in the echo memory, see ``restored``). The token itself is
    always taken from the OBSERVED head.

    * observed "auto": released — including a hold the user let go of during
      the outage. Restored command memory stays, so a late report of a
      pre-restart token is still read as our own echo, not a departure.
    * held: still held, at the observed token (same token: the hold simply
      survived; different non-auto token: the user moved the hold during the
      outage — theirs either way).
    * not held: boost was driving. A token boost could never have written
      holds, even if remembered: memory can contain user picks (S11b). Which
      tokens boost could have written is what the record said
      (``FanEcho.own_speeds``: on the limits they were written under, so a
      Configure save that narrowed them doesn't turn MXZ's own speed into a
      pick), else the head's ladder (``limits.ladder.rungs``). A token boost
      could have written is ours when it is remembered. A token on the ladder is
      also ours when there is no memory, or when the
      room is idling in fan_only under idle_action fan_only (#25): such a
      head can report a speed of its own while idling, and a hold there never
      self-corrects because the room never reads a clean "auto". Otherwise
      (an active room, another idle action) a nonmatching token
      conservatively holds; a stale dump can cause a false hold, so this is
      NOT proof of a manual gesture. The documented edge: a pick made while
      HA itself was down is indistinguishable from residue wherever the
      token is read as ours. Never a fixed-point guess: a mere change of
      delta is not a manual gesture. An active room resumes the ladder from
      the observed rung, or for MXZ's own speed outside limits changed since,
      from the nearer end of the ladder (``FanLadder.rung_for``).
    """
    echo = latch.echo
    if observed == FAN_AUTO:
        if echo.last is None:
            echo = echo.rebased(FAN_AUTO)
        return replace(latch, held=False, echo=echo)
    if held:
        return hold_at(latch, observed)
    remembered = echo.own(observed)
    rungs = limits.ladder.rungs
    writable = rungs if echo.own_speeds is None else echo.own_speeds
    ours = (remembered and observed in writable) or (
        observed in rungs
        and (
            echo.last is None
            or (act == MODE_FAN_ONLY and limits.idle_action == IDLE_ACTION_FAN_ONLY)
        )
    )
    if not ours:
        return hold_at(latch, observed)
    if not remembered:
        # Baseline stamped so a slow echo of this token isn't a departure.
        echo = echo.rebased(observed)
    rung = latch.rung
    if act in (MODE_COOL, MODE_HEAT):
        rung = limits.ladder.rung_for(observed)
    return replace(latch, held=False, echo=echo, rung=rung)


def hold_at(latch: FanLatch, observed: str) -> FanLatch:
    """Latch the head at the token it reports, as a STANDING hold.

    Records the held token as the command baseline so the zone stays held
    next cycle (the same trick a Fan auto off uses). Without this
    the identical reading re-reads as a fresh seed/departure every cycle and
    the latch decision is re-litigated forever — which is how the v2.18.0
    "standing merge" removal was defeated for slider holds: the departure
    branch kept re-running the max handback, so a max hold still released
    itself on drift.

    The baseline is new; the writes MXZ sent the head that it has yet to show are kept
    (``FanEcho.rebased``). The hold reads none of them, and a speed asked for on the
    thermostat later needs every one.
    """
    return replace(latch, held=True, echo=latch.echo.rebased(observed))


def adopt(latch: FanLatch, observed: str, rung: int | None) -> FanLatch:
    """Release the latch and adopt the observed token into the boost's memory.

    Rolls prior, records the observed token as the last command, and pins
    the rung so the ladder continues from where the head actually is: the
    natural ramp proceeds idempotently under DOWN_AT hysteresis, and the head
    doesn't read as a fresh departure and re-latch once the ladder steps off
    that token. ``rung`` is the ladder index to resume from — the seed adopt
    passes the index it matched; the Fan-auto switch passes the ladder's top,
    which only ever ramps down from there (None on a head with no speed).

    The writes MXZ sent the head that it has yet to show are kept, as for a hold
    (``FanEcho.rebased``).
    """
    echo = latch.echo
    return replace(latch, held=False, echo=echo.rebased(observed, echo.last), rung=rung)


def seed_matches_boost(observed: str, act: str, delta: float, limits: FanLimits) -> int | None:
    """Ladder index if a seed reading is our own boost speed, else ``None``.

    The latch seeds from whatever the head reports on the first compute after
    a restart, and a head boost had been driving is reporting OUR speed — not
    a manual pick. Latching that parks the zone silently (Fan auto reads OFF,
    boost stops driving it) until a human hands it back, after EVERY restart
    that catches a room conditioning — including the weekly update.

    So: while actively conditioning, if the observed token is a rung the
    ladder would STAY on at the current delta — a fixed point under the
    UP_AT/DOWN_AT hysteresis — it's a speed the boost could legitimately
    have parked the head at, so it's ours: adopt it and keep driving. The
    hysteresis makes this a BAND, not a single value (as a room closes in,
    DOWN_AT holds the fan a rung or two above what a cold read would pick;
    that is the boost's normal resting state, not a manual hold). Checking
    only the cold read (cur_idx=0) — as v2.19.0/beta.18 did — matched just
    the bottom rung of that band, so a restart mid-ramp-down still parked
    the head as "held".

    A real manual hold that predates the restart reads as a token OUTSIDE
    the band — off the head's ladder (outside the limits, or a speed boost
    never writes), or past a hysteresis edge — so it still latches. The band
    is the head's own: a speed covering for one the head lacks is in it. The accepted tradeoff: a hold deliberately placed inside
    the band is indistinguishable from the boost's own speed and is lost to
    adoption. Only reachable on a seed — a departure is always a hold.
    """
    ladder = limits.ladder
    if act not in (MODE_COOL, MODE_HEAT) or limits.eco_idle:
        return None
    if observed not in ladder.rungs:
        return None  # off the head's ladder: never ours
    obs_idx = ladder.rungs.index(observed)
    idx = fan_for_delta(
        delta=delta,
        cur_idx=obs_idx,
        up_at=ladder.up_at,
        down_at=ladder.down_at,
        max_idx=len(ladder.rungs) - 1,
    )
    return obs_idx if idx == obs_idx else None


def seed_is_own_idle(observed: str, act: str, limits: FanLimits) -> bool:
    """True if a seed with no restore data is our own fan_only idle (#25).

    idle_action="fan_only" drives a satisfied head to "auto" every cycle,
    yet a real head can report a concrete token while idling that way.
    Seeding that as a hold never self-corrects: unlike an active seed, the
    zone never leaves fan_only for a clean "auto" reading. So on a restart
    of an ESTABLISHED coordinator — this entry's own coordinator switch
    restored ON (it was running before), and the entry at least
    ``IDLE_SEED_MIN_ENTRY_AGE`` old — a speed on the head's ladder boost
    could have written is read as ours. A first-ever compute (fresh
    install or re-added entry: nothing restored ON; or a first live
    enable, however long after install) keeps honoring a pre-install
    manual pick (S10). The accepted edge: a pick made while the zone
    idled in fan_only, followed by a restart that loses the Fan-auto
    restore, is indistinguishable and is not held.
    """
    if (
        act != MODE_FAN_ONLY
        or limits.idle_action != IDLE_ACTION_FAN_ONLY
        or not limits.resumed
        or observed not in limits.ladder.rungs
    ):
        return False
    return limits.age is not None and limits.age >= timedelta(seconds=IDLE_SEED_MIN_ENTRY_AGE)


def restored(
    latch: FanLatch,
    held: bool,
    *,
    last: str | None,
    prior: str | None,
    older: Iterable[str],
    on_pending: bool,
    own_speeds: Iterable[str] | None = None,
    picked: str | None = None,
    queue: Iterable[str | None] = (),
    queue_kept: bool = True,
    upgrade: int = 0,
) -> FanLatch:
    """A start's record of the head's hold, waiting for the first speed it reports.

    It replaces any record restored before. ``held`` is the pre-restart truth,
    which ``observe_fan`` reconciles against the observed head state.

    ``last``/``prior`` are command/adopted-observation baselines from the
    previous incarnation, when the record carried them. For a zone that was
    NOT held they re-arm the echo tolerance across the restart, so a head that
    reports a pre-restart token late — after a provisional ``auto``, or once
    its missing speed arrives — is read as our own echo, not as a departure. A
    held zone's memory is the held token itself: the seed records it from the
    observed head, so nothing is carried for it (a hold released during the
    outage stays released, and a later non-auto report on it is a new hold
    either way).

    ``older`` is the same for a head that was further behind at the stop
    (``FanHold.older_record``). Only speeds boost could write are taken back.
    Which those are is ``own_speeds`` when the record says (``FanRecord.own_speeds``),
    else the head's ladder, which a start may not know yet: the echo memory keeps
    every saved token (``unread``) and is read when the restored truth is first
    read (``read_saved``).

    Only a strictly parsed fresh not-held record can carry an explicit waiting
    Fan auto on (``on_pending``). It adopts ONE first usable report, including
    a user token off the ladder, just like a live Fan auto on; it proves no
    own echo.

    A held record with ``picked`` is a speed asked for on the room's thermostat that the
    head had not shown at the stop. It has nothing to reconcile: it is held as it was,
    still waiting for the head to show it, after what it may show first (``older``).

    ``queue`` is the speed the head was last seen at (None for not known) and the writes MXZ
    sent it since that it had yet to show at the stop (``FanRecord.queue``). It comes back
    whatever else the record says, a hold's too: the head can still show those writes. A
    record without it has nothing unshown, if its release kept queues (``queue_kept``,
    ``resume.SavedState.fan_queues``).

    A record with none from a release that kept none (the first start after an upgrade)
    says nothing of what its head had yet to show. Its hold and echo memory are read as that
    release read them, which is all of the above. For a speed asked for on the thermostat
    after this start, the head is taken to be one write behind at the most, as the echo
    memory's last two take it (``FanEcho``): the queue starts with a place for that write
    (``QUEUE_NOT_KEPT``). The write may be an auto, so the head's report of auto does not
    end that hold (``_still_to_show``, ``FanEcho.caught_up``), where the earlier release
    held the speed again when the head showed it. The place goes at the head's first report
    of a write sent since the start (``FanEcho.unshown_at``).

    The head may have been further behind than that, and nothing says how far. So from that
    start until MXZ has sent the head ``UPGRADE_WRITES`` writes, more than any head lags, an
    auto at its remote while a speed asked for on the thermostat waits is read as the earlier
    release read it (``FanEcho.legacy``, ``_read_pick``). ``upgrade`` is how many of those
    writes are left, from a record made before they were all sent (``FanRecord.upgrade``), so
    no later start ends that early. A record that still has the place and does not say starts
    the count again.
    """
    seen, *unshown = tuple(queue) or ((None,) if queue_kept else QUEUE_NOT_KEPT)
    legacy = upgrade or (UPGRADE_WRITES if None in unshown else 0)
    if held and picked is not None:
        return replace(
            latch,
            echo=FanEcho(
                picked, picked, (*older, picked), shown=seen, unshown=unshown, legacy=legacy,
            ),
            unread=False, restored=None, held=True, on_pending=False, picked=picked,
        )
    unread = False
    echo = FanEcho(shown=seen, unshown=unshown, legacy=legacy)
    if not held and last is not None:
        unread = True
        before = last if prior is None else prior
        kept = tuple(older)
        echo = FanEcho(
            last, before, (*kept, *dict.fromkeys((before, last))) if kept else (), own_speeds,
            shown=seen, unshown=unshown, legacy=legacy,
        )
    return replace(
        latch, echo=echo, unread=unread, restored=held,
        on_pending=on_pending is True and held is False, picked=None,
    )


def read_saved(latch: FanLatch, ladder: FanLadder) -> FanLatch:
    """A start's echo memory read on the speeds MXZ could have written, once (see ``restored``).

    Memory includes adopted user tokens, not just MXZ's commands. S11b wins
    even when an impossible token is reported AFTER a provisional auto: a
    token boost could not have written cannot arm restored echo tolerance. It
    reads as ``auto`` in the last two and is dropped from the older writes.

    Which speeds those are is what the record said (``FanEcho.own_speeds``),
    judged on the limits the memory was written under. A record that said
    nothing is read on the head's ``ladder`` as it is now.

    The memory read is the one the head's reports have left since the start
    (``FanEcho.caught_up``), read where it stands: a write a report put behind
    the head stays behind it, and a memory a report left as the last write alone
    stays that one write, so the next write adds to it and doesn't bring back the
    prior. A record that said nothing, on a head that lists no speed yet
    (``NO_LADDER``), has no ladder to read it on, and leaves it unread.
    """
    echo = latch.echo
    own = echo.own_speeds
    if not latch.unread or (own is None and ladder == NO_LADDER):
        return latch
    speeds = ladder.rungs if own is None else own

    def eligible(token: str | None) -> str:
        return token if token in speeds else FAN_AUTO

    older, last_two = _older_writes(echo)
    kept = [token for token in older if eligible(token) == token]
    read = FanEcho(
        eligible(echo.last), eligible(echo.prior),
        (*kept, *dict.fromkeys(eligible(token) for token in last_two)), own,
        shown=echo.shown, unshown=echo.unshown, legacy=echo.legacy,
    )
    return replace(latch, echo=read, unread=False)


def fan_auto(
    latch: FanLatch, observed: str | None, on: bool, ladder: FanLadder
) -> tuple[FanLatch, bool]:
    """A Fan auto gesture against the speed the head shows: the new latch, and whether it acted.

    ON  -> release the latch and ADOPT the head's current observed token into
           the boost memory, so the still-at-manual-speed head doesn't read as
           a fresh departure and immediately re-latch. With no speed showing it
           waits for the first one (``on_pending``).
    OFF -> latch at whatever the head is doing right now (a deliberate hold).
           Latching "at auto" is meaningless, so an observed ``auto`` is
           ignored (the switch stays ON), and so is no speed with no Fan auto
           on waiting. With one waiting, OFF cancels it without guessing a
           token: the first non-auto report becomes the held speed, and an
           observed auto still releases as usual. The echo memory is seeded
           with the observed token so the observation treats the hold as
           already accounted for, not a new departure. The hold sticks at any
           speed, max included, until the switch (or an observed ``auto``)
           releases it.

    A gesture replaces a restored truth still waiting for a speed. With fan
    boost disabled the fan machinery is inert: OFF still records the latch (it
    simply has no effect until boost is re-enabled), and ON still clears it —
    the switch stays honest either way. Ignored, nothing is published, and the
    echo memory is left as it is. ON resumes from the ladder's top.

    A gesture at a speed builds its memory from the last speed remembered, so
    a start's memory is read against the head's ``ladder`` first
    (``read_saved``), and what the gesture leaves is its own: nothing of the
    start's is read again (``unread`` ends). On a head that lists no speed yet
    the last speed is kept as saved.

    A speed asked for on the thermostat and not shown yet (``picked``) stops waiting
    at either gesture that acts. ON keeps its memory, which already holds every speed
    the head may still show on the way to it, so none of them reads as a pick.
    """
    if on:
        waiting = latch.picked is not None
        latch = replace(latch, restored=None, on_pending=False, picked=None)
        if observed is None:
            return replace(latch, held=False, on_pending=True), True
        if waiting:
            return replace(latch, held=False, rung=ladder.top, unread=False), True
        return replace(adopt(read_saved(latch, ladder), observed, ladder.top), unread=False), True
    if observed is None or observed == FAN_AUTO:
        if observed is None and latch.on_pending:
            return replace(latch, on_pending=False, restored=True, held=True), True
        if observed == FAN_AUTO:
            latch = replace(latch, restored=None)
        return latch, False
    last = read_saved(latch, ladder).echo.last
    return replace(
        latch,
        restored=None,
        echo=latch.echo.rebased(observed, last),
        held=True,
        on_pending=False,
        unread=False,
        picked=None,
    ), True
