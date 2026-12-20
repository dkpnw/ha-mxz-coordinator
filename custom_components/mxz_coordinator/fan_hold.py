"""Fan boost and the manual fan hold: the speed MXZ writes to each head, and when it writes none.

Fan boost drives a running head's fan speed from how far its room is off target,
and hands a satisfied head back to the firmware's own "auto". A person who picks a
speed at the head keeps it: that head latches, and MXZ makes no fan write to it
until it is handed back, on the room's Fan auto switch or by the head reading
"auto". A speed asked for on the room's thermostat is held because it was asked for
(``FanHold.async_pick``), with nothing worked out from the head. The room state store
carries the latch and the echo memory across a restart (``FanHold.record``), and the
Fan auto switch's restore data does too.

Each head is driven on its own speeds (``fan_ladder``): its fan list as ``capabilities`` reads
it, cut by the room's own boost limits and the entry's maximum fan speed. The head's own word
for auto is read and written here; the decision (``fan_latch``) knows it as ``FAN_AUTO``.
"""

from __future__ import annotations

import logging
import math
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Any, Protocol

from homeassistant.helpers.restore_state import ExtraStoredData
from homeassistant.util import dt as dt_util

from .capabilities import head_fan_modes
from .const import FAN_AUTO, MODE_OFF
from .fan_ladder import FanLadder, fan_ladder
from .fan_latch import (
    EchoCaughtUp,
    FanEcho,
    FanLatch,
    FanLimits,
    FanRecord,
    KeepLatch,
    SendFan,
    WroteFan,
    cloud_fan_step,
    fan_auto,
    fan_boost,
    fan_pick,
    fan_read,
    fan_record,
    observe_fan,
    restored,
)
from .head_writes import HEAD_WRITE_FAN, FanEchoState, HeadWriteState, write_states_of
from .host import ControllerHost, HeadCommands

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry

    from .cloud import CloudHead, CloudRecords
    from .resume import SavedState
    from .room_state import RoomStateStore

_LOGGER = logging.getLogger(__package__)


@dataclass(frozen=True)
class FanHoldRestoreData(FanRecord, ExtraStoredData):
    """``fan_latch.FanRecord`` as the Fan auto switch's restore data."""


def _keep_or_drop[V](kept: dict[str, V], climate_id: str, value: V | None) -> None:
    """Set the head's value, or leave none for None."""
    if value is None:
        kept.pop(climate_id, None)
    else:
        kept[climate_id] = value


class FanHost(ControllerHost, Protocol):
    """The coordinator members the fan reads or calls, beyond every controller's.

    Read: the fan boost settings (each room's own boost limits through
    ``fan_boost_range``), eco idle, the idle action, whether this entry's
    coordinator switch came back on at a start, the entry (its age),
    what the room state store held at this start (whether its release kept each
    head's unshown writes), and a cloud head's write record through the head
    drivers (whether a fan report can be older than its last batch). Called: the delivery queue, for
    the head service a fan write sends, the room state store, which saves
    the fan record each time it is published, and ``publish_delivery``, which
    writes the room's row after a Fan auto gesture.
    """

    fan_boost_enable: bool
    fan_boost_max: str
    fan_up_at: tuple[float, ...]
    fan_down_at: tuple[float, ...]
    idle_action: str
    restored_coordinator_on: bool
    config_entry: ConfigEntry
    saved: SavedState
    room_state: RoomStateStore

    @property
    def deliveries(self) -> HeadCommands: ...
    @property
    def heads(self) -> CloudRecords: ...
    def eco_active(self) -> bool: ...
    def fan_boost_range(self, climate_id: str) -> tuple[str | None, str | None]:
        """The head's room's own lowest and highest boost speeds; None where unset."""
        ...
    def arm_write_expiry(self, climate_id: str) -> None: ...
    def publish_delivery(self, climate_id: str | None = None) -> None: ...


class FanHold:
    """Fan boost and the manual fan hold of every head, with what a restart restores of them.

    Per head: the boost ladder's rung, the echo memory (``FanEcho``), whether
    a person's pick is held, the Fan auto switch's restored truth until the
    first speed read settles it, an explicit Fan auto on still waiting for a
    speed, the switch's state writer, and why a restore record could not be
    used.

    The coordinator calls it from a delivery (``async_apply``, ``cloud_token``,
    ``sent``, ``drop_rung``), the apply for a head it sends no fan (``read``),
    a head's report (``head_reported``), the plan and the delivery intent
    (``auto_is_on``), the standby release (``reseed_after_standby``), its
    control reasons and diagnostics. The Fan auto switch calls ``restore``,
    ``restore_failed``, ``attach``, ``command_memory``, ``older_record``,
    ``on_pending``, ``auto_is_on`` and ``async_set_auto``. The room thermostat calls
    ``async_pick``.
    """

    def __init__(self, host: FanHost) -> None:
        """Nothing written, held or restored yet."""
        self._host = host
        self._idx: dict[str, int] = {}  # the ladder's rung (hysteresis state)
        self._echo: defaultdict[str, FanEcho] = defaultdict(FanEcho)
        self._latched: dict[str, bool] = {}
        # Pre-restart latch truth restored by the Fan auto switch
        # (RestoreEntity), consumed once at the first seed observation per
        # head. Reconciliation always reads the token from the OBSERVED head
        # state; explicit pending ON is a separate saved instruction. Absent or
        # stale restore data -> plain seeding (see _observe_latch).
        self._restore: dict[str, bool] = {}
        # Explicit ON with no current speed is an instruction, not evidence
        # that the first speed subsequently reported was a manual departure.
        self._on_pending: set[str] = set()
        # The Fan auto entities publish clean state and extra data from the
        # same synchronous memory change, even mid-apply. This is
        # observation/intent, not evidence that a service reached hardware.
        self._writers: dict[str, Callable[[], None]] = {}
        # A restore record that existed but could not be used (stale or
        # malformed), set by the Fan auto switch. No record at all — a fresh
        # install or newly added room — is not a problem and adds no reason.
        self._restore_problem: dict[str, str] = {}
        # Heads whose echo memory is still a start's, not yet read against the
        # head's ladder (fan_latch.read_saved): a start restores before a head
        # lists its speeds.
        self._unread: set[str] = set()
        # A speed asked for on the room's thermostat that the head hasn't shown yet.
        self._picked: dict[str, str] = {}
        # Heads still draining pre-cutover older_fan_commands restored at startup.
        self._legacy_older: set[str] = set()

    # -- boost: what a delivery sends -----------------------------------------
    async def async_apply(self, climate_id: str, act: str, delta: float) -> None:
        """Drive the head's fan speed from ``delta`` (°F off-target). Idempotent.

        Only active when fan boost is enabled. An actively-conditioning head
        (cool/heat, not eco-idle) gets a ladder speed proportional to how far the
        room is off target; a satisfied/fan_only head (or eco-idle) is returned to
        the firmware's own "auto"; an off head is left alone.

        A manual pick latches (see ``fan_latch.observe_fan``): while a head is
        latched the coordinator makes NO fan writes to it, so a user's chosen
        speed survives every apply cycle. ``fan_latch.fan_boost`` says what to do, in
        order: the head's report is read first (``FanEcho.caught_up``), then
        ``fan_latch.fan_step`` decides; the hold is published before the write goes
        out.
        """
        host = self._host
        ladder = self.ladder(climate_id)
        steps = fan_boost(
            partial(self._latch, climate_id), self._shown(climate_id, ladder), act, delta,
            boost=host.fan_boost_enable, auto=ladder.auto, limits=partial(self._limits, ladder),
        )
        if not steps:
            return
        record = write_states_of(host)[climate_id]
        for step in steps:
            match step:
                case EchoCaughtUp():
                    self.publish(climate_id)
                case KeepLatch(latch):
                    self._keep(climate_id, latch)
                    self.publish(climate_id)
                case WroteFan(token):
                    if record.blocks_fan(ladder.command(token)):
                        record.fan_deferred = True
                        break
                    self._wrote(climate_id, token)
                case SendFan(token):
                    # Registering the call publishes the fan record with the write record
                    # before the call goes out (``remember_head_write``), in one save. The
                    # save below is for a call that was not sent.
                    await host.deliveries.async_send(
                        climate_id, "set_fan_mode", {"fan_mode": ladder.command(token)},
                    )
                    host.room_state.changed()
        record.fan_evaluated()

    def cloud_token(
        self, climate_id: str, cloud: CloudHead, state: Any, fan_act: str,
        delta: float, clock: float,
    ) -> str | None:
        """The fan token this cloud batch carries, else None (no fan write).

        ``fan_act`` is the batch's mode as the fan step reads it
        (``planner.fan_act``: fan_only for heat or cool MXZ is not running),
        or fan_only for a hand-back to auto on the way to off (the delivery
        decides that, as for a local head).

        Local fan boost, with two differences. No fan decision on a report of
        an older fan inside a confirm wait: it is a poll from before the last
        batch, and the manual-fan latch must not read it as a person's pick
        (a fan the head never had is read as usual). And a boost speed is
        written at most once per CLOUD_FAN_STEP_SECONDS, one speed of the
        head's ladder at a time (``fan_latch.cloud_fan_step``; a start counts
        as a write); a step held back sends nothing and wakes the plan when
        due. The speed is committed by ``sent``, once the batch goes out.
        """
        host = self._host
        if not host.fan_boost_enable:
            return None
        ladder = self.ladder(climate_id)
        shown = state.attributes.get("fan_mode")
        observed = ladder.reading(shown)
        window = write_states_of(host)[climate_id].cloud
        if ladder.auto is None or observed is None or (window is not None and window.stale(clock, fan=shown)):
            # Nothing to decide on: no auto to hand back to, no speed, or a late
            # report of an older one inside the confirm wait (not a person's pick).
            return None
        self.head_reported(climate_id, shown)
        since = clock - (cloud.fan_at if cloud.fan_at is not None else -math.inf)
        latch, token, wait = cloud_fan_step(
            self._latch(climate_id), observed, fan_act, delta,
            limits=self._limits(ladder), since=since,
        )
        self._keep(climate_id, latch)
        self.publish(climate_id)
        if wait is not None:
            # Not yet: the head keeps the fan it has, and the plan wakes when
            # the step is due.
            cloud.release_at = clock + wait
        return None if token is None else ladder.command(token)

    def sent(self, climate_id: str, token: str) -> None:
        """A cloud batch carrying this fan token went out.

        A boost rung counts only once it goes out: a batch the write interval
        held must not climb on while it waits. The echo memory rolls exactly
        as a local fan write rolls it. ``token`` is as the head was sent it.
        """
        ladder = self.ladder(climate_id)
        sent = ladder.reading(token) or token  # a token always reads as one
        if sent in ladder.rungs:
            self._idx[climate_id] = ladder.rungs.index(sent)
        self._wrote(climate_id, sent)
        self.publish(climate_id)

    def drop_rung(self, climate_id: str) -> None:
        """A local hand-back to auto went out: the ladder starts from the bottom next run."""
        self._idx.pop(climate_id, None)

    def read(self, climate_id: str, act: str, delta: float = 0.0) -> None:
        """Read the fan of a head MXZ sends no fan, for the manual-fan hold; write nothing.

        A head paused for an open door or window (act off), or one a person
        runs in dry under Allow Dry (act dry). A speed a person picks there is
        theirs: it holds from then on, on the Fan auto switch and across a
        restart, as one picked in a run does, so the resume, a park for heat
        and every apply after keep that pick. ``fan_latch.fan_read`` reads it,
        after the report is passed to the echo memory (``head_reported``). A
        cloud head's late report of an older speed is not read at all (as in a
        cloud batch).
        """
        host = self._host
        if not host.fan_boost_enable:
            return
        state = host.hass.states.get(climate_id)
        if state is None:
            return
        ladder = self.ladder(climate_id)
        shown = state.attributes.get("fan_mode")
        observed = ladder.reading(shown)
        if ladder.auto is None or observed is None:
            return
        window = write_states_of(host)[climate_id].cloud
        if window is not None and window.stale(host.clock(), fan=shown):
            return
        self.head_reported(climate_id, shown)
        self._keep(climate_id, fan_read(
            self._latch(climate_id), observed, act, delta, limits=self._limits(ladder)
        ))
        self.publish(climate_id)

    def ladder(self, climate_id: str) -> FanLadder:
        """What boost may write to this head now (``fan_ladder.fan_ladder``).

        The head's fan list as ``capabilities`` reads it (none without fan control
        advertised), the room's own boost limits, and the entry's maximum fan speed.
        """
        host = self._host
        floor, top = host.fan_boost_range(climate_id)
        return fan_ladder(
            head_fan_modes(host.hass, climate_id), up_at=host.fan_up_at, down_at=host.fan_down_at,
            ceiling=host.fan_boost_max, floor=floor, top=top,
        )

    def _wrote(self, climate_id: str, token: str) -> None:
        """Remember a fan_mode write going out (last + prior, for the echo race).

        The caller publishes it.

        A REWRITE of the token already commanded (the idempotency path retrying
        a write a slow head hasn't applied yet) must NOT roll the memory: prior
        keeps the pre-write token for as long as the head lags, so the stale
        reading stays echo-tolerated instead of counting as a user departure.
        Rolling it was #14 — at the satisfied auto-handback, a compute burst
        rewrote auto until prior==last==auto and the head's own stale boost
        token latched as a manual hold with no user anywhere near it.

        prior therefore survives until the next DISTINCT command — the original
        design's invariant. The cost is unchanged from what the README already
        documents: a user re-pick of the token prior remembers is invisible.
        A local step starts from what the head actually shows. Cloud batches
        can overlap and keep their older commands through the confirm window.
        """
        record = write_states_of(self._host)[climate_id]
        ladder = self.ladder(climate_id)
        shown = self._shown(climate_id, ladder)
        if record.cloud is None and not record.fan_in_flight():
            self._legacy_older.discard(climate_id)
        record.fan_sent(ladder.command(token), shown=None if shown is None else ladder.command(shown))
        echo = self._echo[climate_id]
        if not echo.older and not echo.unshown and echo.last is not None:
            # A prompt head's saved queue proves the previous command landed.
            # Don't put the speed before it back on the wire after a restart.
            echo.older.append(echo.last)
        echo.wrote(token)

    # -- the manual-fan latch -------------------------------------------------
    def head_reported(self, climate_id: str, shown: Any) -> None:
        """A head's report of a speed: the writes before it are behind it (``FanEcho.caught_up``).

        ``shown`` is the fan as the head shows it (its own auto read as ``FAN_AUTO``
        here). It is checked on the head's own report, not only at the next
        compute: a pick can arrive before that compute runs. A report that passes a write
        MXZ sent changes what the record keeps of them (``FanEcho.queue``), so it is
        published as a change to the echo memory is.
        """
        echo = self._echo[climate_id]
        unshown = echo.queue()
        ladder = self.ladder(climate_id)
        if echo.caught_up(ladder.reading(shown)) or echo.queue() != unshown:
            if climate_id in self._legacy_older and not echo.older_commands():
                self._legacy_older.discard(climate_id)
            if climate_id in self._picked:
                record = write_states_of(self._host)[climate_id]
                record.before_pick = tuple(ladder.command(speed) for speed in echo.older_commands())
            self.publish(climate_id)

    def observe_report(self, climate_id: str, shown: Any) -> None:
        """Capture a departure even if the next report arrives before the next compute."""
        host = self._host
        if not host.fan_boost_enable:
            return
        record = write_states_of(host)[climate_id]
        window = record.cloud
        if window is not None and host.clock() < window.window_until and (
            window.startup or (window.intent is not None and window.intent[2] is not None)
        ):
            return
        ladder = self.ladder(climate_id)
        observed = ladder.reading(shown)
        latch = self._latch(climate_id)
        if (
            ladder.auto is None or observed is None or latch.echo.last is None
            or latch.on_pending or latch.restored is not None or latch.unread
        ):
            return
        updated = observe_fan(latch, observed, MODE_OFF, 0.0, self._limits(ladder))
        if updated != latch:
            if self._keep(climate_id, updated):
                host.hass.async_create_task(host.async_request_refresh())
            self.publish(climate_id)

    def _uses_older(self, climate_id: str) -> bool:
        """Whether this head's authoritative latch still reads the legacy fan queue."""
        return (
            climate_id in self._picked or climate_id in self._unread
            or climate_id in self._restore or climate_id in self._legacy_older
            or write_states_of(self._host)[climate_id].cloud is not None
        )

    def _latch(self, climate_id: str) -> FanLatch:
        """This head's hold as ``fan_latch`` reads it."""
        # The command pair belongs to the write record. The legacy queue is kept
        # out of normal local heads and used only for thermostat picks, cloud
        # heads, and records restored from an earlier release.
        memory = write_states_of(self._host)[climate_id].fan
        ladder = self.ladder(climate_id)
        history = self._echo[climate_id]
        keep_older = self._uses_older(climate_id)
        echo = FanEcho(
            ladder.reading(memory.last), ladder.reading(memory.prior),
            history.older if keep_older else (), memory.own_speeds, shown=history.shown,
            unshown=history.unshown, legacy=history.legacy,
        )
        return FanLatch(
            echo=echo,
            held=self._latched.get(climate_id),
            restored=self._restore.get(climate_id),
            on_pending=climate_id in self._on_pending,
            rung=self._idx.get(climate_id),
            unread=climate_id in self._unread,
            picked=self._picked.get(climate_id),
        )

    def _release_held_fan(self, climate_id: str, record: HeadWriteState) -> bool:
        """Drop any in-flight MXZ fan step once a hold takes over, and update the expiry timer."""
        had_pending = record.pending
        refresh = record.release_fan()
        if record.pending != had_pending:
            self._host.arm_write_expiry(climate_id)
        return refresh

    def _keep(self, climate_id: str, latch: FanLatch, *, restoring: bool = False) -> bool:
        """Keep what ``fan_latch`` left of this head's hold; a None leaves nothing set.

        Returns whether releasing a held head's pending fan write cleared a waiting delivery.
        """
        echo = latch.echo
        ladder = self.ladder(climate_id)
        record = write_states_of(self._host)[climate_id]
        memory = record.fan
        old = self._echo[climate_id]
        unchanged_local = (
            not self._uses_older(climate_id) and latch.picked is None and not latch.unread
            and (latch.held == self._latched.get(climate_id) or latch.restored is not None)
            and echo.last == ladder.reading(memory.last)
            and echo.prior == ladder.reading(memory.prior)
            and echo.own_speeds == memory.own_speeds
        )
        if unchanged_local:
            old.shown = echo.shown
            old.unshown = echo.unshown
            old.legacy = echo.legacy
        else:
            self._echo[climate_id] = echo
            record.expired_local.pop(HEAD_WRITE_FAN, None)
            record.preserved_fan_prior = None
        if latch.held or not echo.older_commands():
            self._legacy_older.discard(climate_id)
        record.before_pick = tuple(ladder.command(speed) for speed in echo.older_commands()) if latch.picked else ()
        record.fan = FanEchoState(
            None if echo.last is None else ladder.command(echo.last),
            None if echo.prior is None else ladder.command(echo.prior),
            echo.own_speeds,
        )
        _keep_or_drop(self._latched, climate_id, latch.held)
        _keep_or_drop(self._restore, climate_id, latch.restored)
        _keep_or_drop(self._idx, climate_id, latch.rung)
        _keep_or_drop(self._picked, climate_id, latch.picked)
        for flag, ids in ((latch.on_pending, self._on_pending), (latch.unread, self._unread)):
            if flag:
                ids.add(climate_id)
            else:
                ids.discard(climate_id)
        if not restoring and latch.held:
            return self._release_held_fan(climate_id, record)
        return False

    def _limits(self, ladder: FanLadder) -> FanLimits:
        """The head's ladder, the settings and the clock reading the fan hold's decision reads."""
        host = self._host
        created = host.config_entry.created_at
        return FanLimits(
            boost=host.fan_boost_enable,
            ladder=ladder,
            eco_idle=host.eco_active(),
            idle_action=host.idle_action,
            resumed=host.restored_coordinator_on,
            age=None if created is None else dt_util.utcnow() - created,
        )

    # -- what a restart carries (the Fan auto switch's restore data) ----------
    def restore(
        self,
        climate_id: str,
        held: bool,
        *,
        last: str | None = None,
        prior: str | None = None,
        older: Iterable[str] = (),
        on_pending: bool = False,
        own_speeds: Iterable[str] | None = None,
        picked: str | None = None,
        queue: Iterable[str | None] = (),
        queue_kept: bool = True,
        upgrade: int = 0,
    ) -> None:
        """Record the restored pre-restart latch truth, replacing any restored before.

        Called at a start, BEFORE the coordinator's first compute, from the
        room state store or from the Fan auto switch's restore data, whichever
        is newer, and consumed once by the seed, which reconciles it against the
        observed head state. Stale restores (older than the entry) are
        filtered by the switch and never reach here. With fan boost disabled
        the data is simply never consumed (the fan machinery is inert). What it
        keeps of the record is ``fan_latch.restored``'s rule; its memory is read
        on ``own_speeds`` (or, with none said, the head's ladder) when the restored
        truth is first read.
        """
        self._restore_problem.pop(climate_id, None)
        self._keep(climate_id, restored(
            self._latch(climate_id), held,
            last=last, prior=prior, older=older, on_pending=on_pending, own_speeds=own_speeds,
            picked=picked, queue=queue, queue_kept=queue_kept, upgrade=upgrade,
        ), restoring=True)
        if not held and self._echo[climate_id].older_commands():
            self._legacy_older.add(climate_id)

    def restore_record(self, climate_id: str, record: FanRecord) -> None:
        """``restore`` from a saved record; replaces what an earlier record restored.

        An explicit Fan auto on still waiting counts only on an entry that
        knows when it was created. Whether a record with no list of unshown writes
        had none is what the room state store said of its release at this start
        (``SavedState.fan_queues``), for the store's record and the Fan auto
        switch's alike: the same release wrote both.
        """
        self.restore(
            climate_id,
            held=record.held,
            last=record.last,
            prior=record.prior,
            older=record.older,
            on_pending=record.on_pending and self._host.config_entry.created_at is not None,
            own_speeds=record.own_speeds,
            picked=record.picked,
            queue=record.queue,
            queue_kept=self._host.saved.fan_queues,
            upgrade=record.upgrade,
        )

    def record(self, climate_id: str) -> FanHoldRestoreData:
        """What a start needs back of this head's hold and echo memory (``fan_latch.fan_record``)."""
        ladder = self.ladder(climate_id)
        record = fan_record(self._latch(climate_id), self._shown(climate_id, ladder), ladder)
        return FanHoldRestoreData(
            held=record.held,
            last=record.last,
            prior=record.prior,
            on_pending=record.on_pending,
            older=record.older,
            own_speeds=record.own_speeds,
            picked=record.picked,
            queue=record.queue,
            upgrade=record.upgrade,
        )

    def _shown(self, climate_id: str, ladder: FanLadder | None = None) -> str | None:
        """The fan speed the head shows, its auto read as ``FAN_AUTO``; None for none, or no head."""
        head = self._host.hass.states.get(climate_id)
        if head is None:
            return None
        return (ladder or self.ladder(climate_id)).reading(head.attributes.get("fan_mode"))

    def restore_failed(self, climate_id: str, reason: str) -> None:
        """The Fan auto switch found a restore record it could not use, and why."""
        self._restore_problem[climate_id] = reason

    def command_memory(self, climate_id: str) -> tuple[str | None, str | None]:
        """The last two command/adopted-observation baselines: ``(last, prior)``.

        ``None`` where no baseline exists. A start's memory is read against the
        head's ladder, a token off it reading as auto; this is echo-tolerance state, NOT an
        audit of sent or delivered commands. Published by the Fan-auto switch
        so the memory rides a restart (see ``restore``).
        """
        echo = self._latch(climate_id).echo
        return (echo.last, echo.prior)

    def legacy_commands(self, climate_id: str) -> tuple[str | None, str | None]:
        """Independent verdict for the reverse comparison before the report."""
        echo = self._echo[climate_id]
        return echo.last, echo.prior

    def older_commands(self, climate_id: str) -> list[str]:
        """Older echo baselines of a head still behind, oldest first (``FanEcho.older_commands``)."""
        return self._echo[climate_id].older_commands()

    def older_record(self, climate_id: str) -> list[str]:
        """What a start needs back of the older writes, oldest first (``fan_latch.fan_record``).

        Unlike ``older_commands`` it's the writes in order, trimmed against the
        fan the head shows.
        """
        return list(self.record(climate_id).older)

    def reseed_after_standby(self, climate_ids: Iterable[str]) -> None:
        """Release edge: carry each head's pre-hold latch truth into the restore
        slot and clear the per-head command memory, so the next fan observation
        reconciles restored-truth-vs-observed (the same path a restart takes)
        instead of reading the fan the hold left behind as a fresh user
        departure and latching a phantom hold.

        A speed asked for on the room's thermostat that the head has yet to show is left as
        it is, as a start leaves it (``fan_latch.restored``): it is held because it was asked
        for, so there is nothing to reconcile, and its memory of what the head may show first
        is what keeps MXZ's own auto from ending it. For every other head the echo memory
        goes and the writes it has yet to show stay (``FanEcho.rebased``).
        """
        for cid in climate_ids:
            if cid in self._picked:
                continue
            # An UNCONSUMED startup restore outranks the latch: a restart during
            # the hold seeds the restore slot before any fan write can consume it
            # (fan writes are frozen while held), and the latch is empty at that
            # point — overwriting the slot here would drop a pre-restart manual
            # hold on release. Only fill the slot when it is empty.
            if cid not in self._restore:
                self._restore[cid] = self._latched.get(cid, False)
            self._echo[cid] = self._echo[cid].rebased()
            self._legacy_older.discard(cid)
            record = write_states_of(self._host)[cid]
            record.fan = FanEchoState()
            record.expired_local.pop(HEAD_WRITE_FAN, None)
            record.preserved_fan_prior = None
            # The standby release already asks for a plan. Keep any other fields on the wire.
            if record.pending is not None and HEAD_WRITE_FAN in record.pending.written:
                record.release_fan()
                self._host.arm_write_expiry(cid)
            self._unread.discard(cid)
            self._latched.pop(cid, None)
            self._idx.pop(cid, None)
            self.publish(cid)

    # -- the Fan auto switch (the discoverable manual-hold handback) ----------
    def attach(self, climate_id: str, writer: Callable[[], None]) -> Callable[[], None]:
        """The Fan auto switch's state writer for this head; returns its detach."""
        self._writers[climate_id] = writer

        def detach() -> None:
            self._writers.pop(climate_id, None)

        return detach

    def publish(self, climate_id: str) -> None:
        """Keep both saved channels current before yielding.

        The Fan auto switch writes its state and restore data, and the room
        state store saves the fan record now. The store is written after a
        refresh too, but a Fan auto gesture only asks for a debounced one, which
        can wait out its cooldown: a crash in that wait would lose the gesture.

        The room's row on the plan sensor reads the hold from here each time it is
        written (``MXZCoordinator.room_reports``). A compute writes it when it ends, and
        a fan write publishes its delivery, so only a Fan auto gesture, which does
        neither, asks for the row itself (``async_set_auto``).
        """
        self._host.room_state.changed()
        if writer := self._writers.get(climate_id):
            writer()

    def on_pending(self, climate_id: str) -> bool:
        """An explicit Fan auto on is waiting for the head to report a speed."""
        return climate_id in self._on_pending

    def restore_problem(self, climate_id: str) -> str | None:
        """Why this head's restore record could not be used, if it couldn't."""
        return self._restore_problem.get(climate_id)

    def auto_is_on(self, climate_id: str) -> bool:
        """True when boost drives this head's fan (zone NOT manually held).

        The switch is a live mirror of the latch: ON = auto/boost in charge,
        OFF = a manual speed is being held. The latch machinery is the single
        source of truth while running; across restarts the switch restores the
        held/not-held bool and hands it back via ``restore``.
        """
        return not self._latch(climate_id).holds

    async def async_set_auto(self, climate_id: str, on: bool) -> None:
        """Drive the fan-auto switch: ON hands control back, OFF holds the speed.

        The gesture's rule is ``fan_latch.fan_auto``, against the speed the head
        shows now. ON also clears a restore problem. A gesture that acted is
        published and asks for a recompute, so boost reasserts promptly; one that
        was ignored (OFF at ``auto``, or with no speed and no ON waiting) is only
        logged. With boost disabled, restored truth stays pending even with a
        live head, and a switch gesture supersedes it.
        """
        ladder = self.ladder(climate_id)
        observed = self._shown(climate_id, ladder)
        if on:
            self._restore_problem.pop(climate_id, None)
        latch, acted = fan_auto(self._latch(climate_id), observed, on, ladder)
        self._keep(climate_id, latch)
        if not acted:
            _LOGGER.debug(
                "fan-auto OFF for %s ignored: head at %s (nothing to hold)",
                climate_id,
                observed,
            )
            return
        self.publish(climate_id)
        # The recompute asked for below can wait out its cooldown; the room's row shows
        # the hold as the switch does, now.
        self._host.publish_delivery(climate_id)
        await self._host.async_request_refresh()

    async def async_pick(self, climate_id: str, fan_mode: str) -> None:
        """A fan speed asked for on the room's thermostat: held from now, then sent to the head.

        ``fan_mode`` is the head's own word for it. The request says who chose the speed, so
        the hold is set here and not worked out afterwards from what the head reports
        (``fan_latch.fan_pick``): a speed holds, the one boost is running included, and the
        head's auto hands the fan back. It is published before the call goes out, so a stop
        or a crash while the head has yet to answer keeps it. On a head with no auto there
        is no hold to keep or hand back, and the call is only passed on.

        The call is a person's (``manual``). If the head refuses it the caller gets the
        error, the room shows the command rejected, and the hold stands: the speed is still
        what was asked for, and MXZ writes no other until Auto. Either way a recompute is
        asked for, so a fan handed back is driven again promptly.
        """
        host = self._host
        ladder = self.ladder(climate_id)
        token = ladder.reading(fan_mode)
        if ladder.auto is not None and token is not None:
            if token == FAN_AUTO:
                self._restore_problem.pop(climate_id, None)
            self._keep(climate_id, fan_pick(
                self._latch(climate_id), token, self._shown(climate_id, ladder), ladder,
            ))
            self.publish(climate_id)
        try:
            await host.deliveries.async_send(
                climate_id, "set_fan_mode", {"fan_mode": fan_mode}, manual=True,
            )
        finally:
            await host.async_request_refresh()

    def picked(self, climate_id: str) -> str | None:
        """A speed asked for on the room's thermostat that the head hasn't shown yet."""
        return self._picked.get(climate_id)

    def diagnostics(self, climate_id: str) -> dict[str, Any]:
        """The hold and echo memory of one head, as the diagnostics download shows them."""
        echo = self._latch(climate_id).echo
        return {
            "latched": self._latched.get(climate_id, False),
            "commanded": echo.last,
            "previous": echo.prior,
            "older": echo.older_commands(),
            "ladder_index": self._idx.get(climate_id),
            "turn_on_pending": climate_id in self._on_pending,
            "restored_latch": self._restore.get(climate_id),
            "restore_problem": self._restore_problem.get(climate_id),
        }
