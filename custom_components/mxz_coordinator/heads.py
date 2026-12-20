"""Each room's head driver: how one delivery's steps reach its head.

A local head waits for an active write to land before starting another.
An ESPHome head parked off also gets its single target through a guard that
stops at a head that refuses, wakes or ignores it, and that says when each
setpoint MXZ sent such a head can no longer land (``parked_setpoint``): MXZ
looks at the head then, on a wakeup of its own (``_look``). A cloud head (beta) is
written in batches through its ``cloud.CloudHead`` record, and a generic head
(beta) takes the same path with ``generic`` set (see ``cloud``). Both read what
the head accepts, its native band and its setpoint grid, through ``HeadGrid``.
The delivery queue runs a delivery through ``HeadDrivers.async_deliver``; the
coordinator reads a cloud head's record, control and stale reports through it.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable, Mapping
from dataclasses import asdict
from functools import partial
from typing import TYPE_CHECKING, Any, Protocol, cast

from homeassistant.components.climate import ClimateEntity
from homeassistant.const import STATE_UNAVAILABLE, UnitOfTemperature
from homeassistant.core import Event, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.entity_component import DATA_INSTANCES
from homeassistant.helpers.event import async_track_state_report_event
from homeassistant.util import dt as dt_util

from .cloud import (
    CLOUD_CONFIRMED,
    CLOUD_NOT_CONTROLLABLE,
    CLOUD_PENDING,
    CLOUD_UNCONFIRMED,
    CloudHead,
    drive_setpoint,
)
from .const import (
    CLOUD_SILENT_SECONDS,
    CLOUD_STALE_SECONDS,
    CLOUD_STEP_C,
    CLOUD_STEP_F,
    CONFIRM_WAIT_BOUNDS,
    DEFAULT_CONFIRM_WAIT,
    DEFAULT_DRIVE_OFFSET_C,
    DEFAULT_DRIVE_OFFSET_F,
    DEFAULT_WRITE_INTERVAL,
    DOMAIN,
    DRIVE_OFFSET_MAX_C,
    DRIVE_OFFSET_MAX_F,
    GENERIC_CONFIRM_WAIT,
    GENERIC_WRITE_INTERVAL,
    HEAD_TYPE_GENERIC,
    HEAD_TYPE_LOCAL,
    MODE_COOL,
    MODE_FAN_ONLY,
    MODE_HEAT,
    MODE_OFF,
    OFFSET_HEAD_TYPES,
    UNAVAILABLE_STATES,
    VOTE_BASIS_MODE,
    WRITE_INTERVAL_BOUNDS,
    unit_profile,
)
from .grid import Grid, convert, local_calls, parked_setpoint, parked_setpoint_call
from .head_writes import (
    HEAD_WRITE_FAN,
    HEAD_WRITE_MODE,
    CloudWindowState,
    cloud_batch_sent,
    expire_write,
    head_reading,
    write_states_of,
)
from .host import ControllerHost, Effect
from .leave_alone import Ineligible, LeaveAloneGuard, StopReason, Trip, ineligible
from .logic import as_float, bounded
from .parked_setpoint import ParkedSetpointGuard, ParkedStatus
from .planner import DeliverySteps, conditioning, delivery_steps, fan_act
from .timing import Arm, CancelAll, CloudWaits, cloud_arm
from .units import clamp, offset_in_unit, snap_to_step

if TYPE_CHECKING:
    from homeassistant.core import EventStateReportedData, State

    from .coordinator import Zone
    from .delivery import Delivery, DeliveryQueue, FloorReports
    from .fan_hold import FanHold
    from .grid import Call
    from .room_state import RoomStateStore

_LOGGER = logging.getLogger(__package__)
# Why an apply gave a head no delivery, when that also means its room wants no setpoint of it
# (``HeadDrivers.undelivered``).
_UNDELIVERED_NO_SETPOINT = frozenset({"coordinator_off", "landed", "handback", "dry", "paused"})

# HA 2026.11 renamed ClimateEntity.temperature_unit native_temperature_unit. The
# old name answers until 2027.11, but reading it logs a deprecation against this
# integration. Both return the same value.
_UNIT_MEMBER = (
    "native_temperature_unit"
    if hasattr(ClimateEntity, "native_temperature_unit")
    else "temperature_unit"
)


def _native_unit(entity: Any) -> Any:
    """A head entity object's own temperature unit (AttributeError if it has none)."""
    return getattr(entity, _UNIT_MEMBER)


class HeadsHost(ControllerHost, Protocol):
    """The coordinator members the drivers read or call, beyond every controller's.

    Read: the unit, the system's target step (a room's own is ``grid.room_step``) and clamp
    band, the standby hold, the idle action and eco (for the fan's hand-back), the delivery
    queue and the fan hold. Called:
    the publication of the plan's rows, the floor's record of an accepted
    command, the coil-dry dwell's note of what a head is being sent
    (``planner.delivery_steps`` says what it counts), the arming of a wakeup, and
    MXZ's write memory: the setpoints it still waits on or holds for a head, and taking back
    and forgetting one no write of which can land any more.
    """

    temp_unit: str
    celsius: bool
    target_step: float
    clamp_min: float
    clamp_max: float
    inhibited: bool
    idle_action: str
    deliveries: DeliveryQueue
    fan: FanHold
    room_state: RoomStateStore

    @property
    def floor(self) -> FloorReports: ...

    def eco_active(self) -> bool: ...
    def publish_delivery(self, climate_id: str | None = None) -> None: ...
    def note_head_act(self, climate_id: str, steps: DeliverySteps, act: str, at: float) -> None: ...
    def perform_arm(self, arm: Arm | CancelAll) -> None: ...
    def head_setpoints(self, climate_id: str) -> tuple[float, ...]: ...
    def arm_write_expiry(self, climate_id: str) -> None: ...
    def expire_head_write(self, climate_id: str, value: float, state: State | None) -> None: ...


class HeadGrid:
    """What each head accepts, read off its live climate entity (#10), as a ``grid.Grid``."""

    def __init__(self, host: HeadsHost) -> None:
        self._host = host

    def entity(self, climate_id: str) -> Any:
        """The head's live climate entity object, or None if not reachable."""
        component = (self._host.hass.data.get(DATA_INSTANCES) or {}).get("climate")
        return component.get_entity(climate_id) if component else None

    def native_limits(
        self, climate_id: str
    ) -> tuple[float, float, str] | None:
        """This head's UNROUNDED native (min, max, unit), or None if unknown."""
        return _native_limits(self.entity(climate_id))

    def read(self, climate_id: str) -> Grid:
        """This head's grid as its entity shows it now.

        The native band is read from the live entity object, the same values HA's own
        set_temperature validator range-checks against, because the head's min_temp/max_temp
        STATE ATTRIBUTES are display-rounded to the system unit's precision and so can read
        ABOVE the true native ceiling (a 26.0 °C max shows as 79 °F but rejects 79 °F). Only
        when that isn't known (no entity, an odd unit, an inverted band) are the state
        attributes read.
        """
        host = self._host
        entity = self.entity(climate_id)
        native = _native_limits(entity)
        shown_band = None
        if native is None and (st := host.hass.states.get(climate_id)) is not None:
            shown_band = (
                as_float(st.attributes.get("min_temp")), as_float(st.attributes.get("max_temp")),
            )
        try:
            step = float(entity.target_temperature_step)
            unit = _native_unit(entity)
        except (TypeError, ValueError, AttributeError):
            step, unit = 0.0, None
        return Grid.of_room(
            system_unit=host.temp_unit,
            profile_step=host.target_step,
            clamp_min=host.clamp_min,
            clamp_max=host.clamp_max,
            native=native,
            shown_band=shown_band,
            native_step=step,
            native_unit=unit,
            precision=_shown_precision(entity),
        )

    def safe_band(self, climate_id: str) -> tuple[float, float] | None:
        """The head's operating band as system-unit edges it will accept (``Grid.safe_band``)."""
        return self.read(climate_id).safe_band()

    def clamp(
        self, climate_id: str, low: float, high: float
    ) -> tuple[float, float]:
        """Clamp (low, high) into the head's accept-able band (``Grid.clamp``)."""
        return self.read(climate_id).clamp(low, high)

    def target_bounds(self, climate_id: str) -> tuple[float, float]:
        """UI setpoint bounds for a zone (``Grid.target_bounds``)."""
        return self.read(climate_id).target_bounds()

    def step(self, climate_id: str) -> float:
        """The target step of this head's room (``grid.room_step``)."""
        return self.read(climate_id).target_step

    def room_target(self, climate_id: str, value: float) -> float:
        """The target this head's room takes for ``value`` (``Grid.room_target``)."""
        return self.read(climate_id).room_target(value)

    def readable(self, climate_id: str) -> bool:
        """Whether this head's setpoint grid can be read (``Grid.readable``)."""
        return self.read(climate_id).readable()

    def restored_target(self, climate_id: str, value: float) -> float:
        """The target this head's room takes for a stored ``value`` at a start
        (``Grid.restored_target``)."""
        return self.read(climate_id).restored_target(value)

    def already_at(
        self, climate_id: str, reported: float | None, desired: float
    ) -> bool:
        """True if sending ``desired`` would leave the head's setpoint unchanged (``Grid.already_at``)."""
        return self.read(climate_id).already_at(reported, desired)


def _shown_precision(entity: Any) -> float:
    """What a head entity object shows its setpoint to, in the system unit; 0.0 if unknown."""
    try:
        return float(entity.precision)
    except (TypeError, ValueError, AttributeError):
        return 0.0


def _native_limits(entity: Any) -> tuple[float, float, str] | None:
    """An entity object's UNROUNDED native (min, max, unit), or None if unknown.

    Best-effort: a missing entity, an odd unit or an inverted band yields None and the caller
    falls back.
    """
    if entity is None:
        return None
    try:
        nmin = float(entity.min_temp)
        nmax = float(entity.max_temp)
        nunit = _native_unit(entity)
    except (TypeError, ValueError, AttributeError):
        return None
    if nunit not in (
        UnitOfTemperature.CELSIUS,
        UnitOfTemperature.FAHRENHEIT,
    ) or nmax <= nmin:
        return None
    return (nmin, nmax, nunit)


class HeadDriver(Protocol):
    """One head's driver: one delivery's steps at its head.

    Called once the delivery holds the head's turn and is still owned.
    ``engage`` None is a fixed standby park or a floor, with no fan machinery.
    ``parked_target`` is the target a head parked off shows (``planner.HeadCommand``).
    """

    climate_id: str

    async def async_deliver(
        self, delivery: Delivery, act: str,
        low: float, high: float, delta: float, engage: str | None,
        parked_target: float | None = None,
    ) -> None: ...


def _steps(host: HeadsHost, act: str, engage: str | None, state: State | None) -> DeliverySteps:
    """What this delivery does at its head besides the mode and setpoints (``planner.delivery_steps``)."""
    return delivery_steps(
        act, engage,
        idle_action=host.idle_action,
        eco=host.eco_active(),
        inhibited=host.inhibited,
        head_state=state.state if state is not None else None,
    )


# Why a head may not be left on, and why the leave-alone guard stopped one, each said of the
# head: for its log warning and the room's control reasons.
LEAVE_ALONE_INELIGIBLE_BECAUSE: dict[Ineligible, str] = {
    "not_esphome": "it is not a local ESPHome head",
    "range_head": "it shows a low and a high setpoint, not one",
    "no_hvac_action": "it has not reported what it is doing (hvac_action) since MXZ started",
}
LEAVE_ALONE_STOPPED_BECAUSE: dict[StopReason, str] = {
    "overrun": "it ran past the room's target three times in 24 hours",
    "mode_changes": "it changed mode without MXZ three times in an hour",
}

# The one wakeup per head the parked setpoint guard asks for (``ParkedSetpointGuard.next_due``).
_PARKED_WAIT = "parked_setpoint"
# The one wakeup per head the leave-alone guard asks for (``LeaveAloneGuard.next_due``): the
# overrun's deadline, when a compute checks it again (``timing.WAKEUPS``).
_LEAVE_ALONE_WAIT = "leave_alone"


def _warn_ignored(climate_id: str) -> None:
    _LOGGER.warning(
        "MXZ: %s never showed the setpoint MXZ sent it while parked off; "
        "MXZ sends it no more parked setpoints until the next start",
        climate_id,
    )


def _on_esphome(host: HeadsHost, climate_id: str) -> bool:
    """Whether this head is an ESPHome entity (one with no registry entry can't be identified).

    Home Assistant's ESPHome integration raises on a call only before the command is written to
    the device (the connection is not up, or the call fails validation), so a call it refused
    never went out (``HeadDrivers.unsent``). Only such a head is parked with a setpoint."""
    entry = er.async_get(host.hass).async_get(climate_id)
    return entry is not None and entry.platform == "esphome"


def _look(
    host: HeadsHost, parked: ParkedSetpointGuard, climate_id: str, *, esphome: bool,
    state: State | None,
) -> None:
    """MXZ looks at a head, at its start, before what it does with a report, a write or a park,
    and on the guard's wakeup. A local ESPHome head (``esphome``) is watched from the first look
    on (``ParkedSetpointGuard.watch``), whatever it shows. On a watched head, a parked write
    unshown ECHO_TIMEOUT stops it with one warning, and each setpoint no write of which can land
    any more has its copies taken back and is forgotten unless the head shows it (``_arm`` then
    times the next look). ``state``: the head as MXZ has read it, which for the look a report
    makes is the state before that report: the report itself is read after the look, and may
    be a person's press of the very value."""
    if esphome and not parked.watching(climate_id):
        parked.watch(climate_id)
    if not parked.watching(climate_id):
        return
    clock = host.clock()
    if parked.expire(climate_id, clock):
        _warn_ignored(climate_id)
    for value in parked.lapsed(climate_id, host.head_setpoints(climate_id), clock):
        host.expire_head_write(climate_id, value, state)


def _arm(host: HeadsHost, parked: ParkedSetpointGuard, climate_id: str) -> None:
    """Only the first unshown park times the ignored warning. Each copy has its own expiry."""
    clock = host.clock()
    at = parked.next_due(climate_id, (), clock)
    if at is None:
        if host.clock.waiting(_PARKED_WAIT, climate_id):
            host.clock.cancel(_PARKED_WAIT, climate_id)
    else:
        host.clock.call_later(
            at - clock, partial(_on_parked_due, host, parked, climate_id),
            name=_PARKED_WAIT, key=climate_id,
        )


def _publish_if_changed(
    host: HeadsHost, parked: ParkedSetpointGuard, climate_id: str, was: ParkedStatus | None,
) -> None:
    """Publish the room surfaces when the guard's record of this head is no longer ``was``.

    For a step outside a delivery (a head's report, the guard's wakeup): a delivery's own
    steps are published when it ends (``DeliveryQueue._finish``). A report or wakeup that
    leaves the record as it was publishes nothing, so it adds no room state event."""
    if parked.status(climate_id) != was:
        host.publish_delivery(climate_id)


def _on_parked_due(host: HeadsHost, parked: ParkedSetpointGuard, climate_id: str) -> None:
    """The guard's wakeup, armed only for a watched head: look at it, arm the next, and
    publish a stop it made (``_publish_if_changed``)."""
    was = parked.status(climate_id)
    _look(host, parked, climate_id, esphome=True, state=host.hass.states.get(climate_id))
    _arm(host, parked, climate_id)
    _publish_if_changed(host, parked, climate_id, was)


def _wants_setpoint(act: str, parked_target: float | None) -> bool:
    """Whether the room wants a setpoint of a single-setpoint head for this command.

    Heat and cool (the setpoint ``grid.local_calls`` sends), and a parked head that has a
    ``parked_target``. Not any other off (eco, a standby hold, a door/window pause, a disabled
    room) nor fan_only.
    """
    return act in (MODE_HEAT, MODE_COOL) or parked_target is not None


class LocalDriver:
    """A local head: each command sent at once, skipped where the head shows it already.

    The mode and setpoints first, then the fan, or the fan's hand-back to auto
    first on the way to off. ``parked`` guards the setpoint a head parked off is
    sent (``parked_setpoint.ParkedSetpointGuard``, shared by every local head).
    """

    def __init__(
        self, climate_id: str, host: HeadsHost, grid: HeadGrid, parked: ParkedSetpointGuard,
    ) -> None:
        self.climate_id = climate_id
        self._host = host
        self._grid = grid
        self._parked = parked

    async def async_deliver(
        self, delivery: Delivery, act: str,
        low: float, high: float, delta: float, engage: str | None,
        parked_target: float | None = None,
    ) -> None:
        """One delivery's steps at this head, in the order ``DeliverySteps.order`` gives.

        After the mode and setpoints of an off, the parked target, if the head
        showed off as the delivery started (``_async_park_setpoint``); a park from
        heat or cool waits for the next delivery, which finds the head off. Each
        delivery tells the guard whether the room wants a setpoint of the head
        (``_wants_setpoint``) before it sends anything, so also when nothing is sent
        and when the head refuses a call: what the room wants is the command's, not
        the call's. While it wants none, a run at the head is its person's
        (``ParkedSetpointGuard.wants``).
        """
        host = self._host
        climate_id = self.climate_id
        at = host.clock()
        start = host.hass.states.get(climate_id)
        steps = _steps(host, act, engage, start)
        self._parked.wants(climate_id, _wants_setpoint(act, parked_target))
        record = write_states_of(host)[climate_id]
        if expire_write(record, now=at).changed:
            # A delivery can run at the deadline before the timer gets a turn. Its end arms
            # the next one (DeliveryQueue._finish).
            host.room_state.changed()
        if (
            getattr(delivery, "kind", "delivery") == "delivery"
            and act not in (MODE_OFF, MODE_FAN_ONLY) and record.blocks_delivery()
        ):
            pending = record.pending
            calls = self._calls(act, low, high)
            if steps.fan(inhibited=host.inhibited) is not None:
                if (
                    pending is not None and pending.from_restart and pending.unconfirmed == {HEAD_WRITE_FAN}
                    and not record.preempted and not calls
                ):
                    await host.fan.async_apply(climate_id, fan_act(act, engage), delta)
                else:
                    host.fan.read(climate_id, fan_act(act, engage), delta=delta)
            if record.blocks_delivery():
                # Owed even when the head shows this target now: the write in flight will replace it.
                # With only displaced copies left and nothing to send, nothing waited.
                record.desired_deferred = record.pending is not None or bool(calls)
                return
        record.desired_deferred = record.fan_deferred = False
        for step in steps.order:
            if step == "note":
                host.note_head_act(climate_id, steps, act, at)
                continue
            if step == "handback":
                await host.fan.async_apply(climate_id, MODE_FAN_ONLY, delta)
            elif step == "setpoints":
                await self._async_apply(act, low, high)
                host.floor.accepted(climate_id, delivery)
                if (
                    act == MODE_OFF and parked_target is not None
                    and start is not None and start.state == MODE_OFF
                    and host.deliveries.owned(delivery)
                ):
                    await self._async_park_setpoint(parked_target)
            else:
                # The standby hold as it reads now, after the write: a hold that started
                # or ended during the write decides the fan step.
                fan = steps.fan(inhibited=host.inhibited)
                if fan == "drop_rung":
                    host.fan.drop_rung(climate_id)
                elif fan == "boost":
                    await host.fan.async_apply(climate_id, fan_act(act, engage), delta)
            if not host.deliveries.owned(delivery):
                return

    async def _async_apply(self, act: str, low: float, high: float) -> None:
        for service, data in self._calls(act, low, high):
            await self._host.deliveries.async_send(self.climate_id, service, data)

    def _calls(self, act: str, low: float, high: float) -> tuple[Call, ...]:
        host = self._host
        climate_id = self.climate_id
        state = host.hass.states.get(climate_id)
        entry = er.async_get(host.hass).async_get(climate_id)
        return local_calls(
            act, low, high,
            mode=state.state if state else None,
            attributes=state.attributes if state else None,
            grid=self._grid.read(climate_id),
            combined=entry is None or entry.platform == "esphome",
        )

    async def _async_park_setpoint(self, target: float) -> None:
        """Have this head, parked off, show ``target``: one bare setpoint, if it needs one.

        Only an ESPHome head (one with no registry entry can't be identified), and
        only what ``grid.parked_setpoint_call`` says, when the guard lets it go. Each
        park first looks at the head (``_look``). A refusal is this step's alone: the
        head is stopped and it is logged once, the call never went out
        (``HeadDrivers.unsent``), and the room and the head's command status are as they
        were. A
        head that turns on because of the call is caught by its report
        (``HeadDrivers.observe_parked``), which Home Assistant delivers while the
        call is still running if the head reports at once.
        """
        host = self._host
        climate_id = self.climate_id
        if not _on_esphome(host, climate_id):
            return
        state = host.hass.states.get(climate_id)
        _look(host, self._parked, climate_id, esphome=True, state=state)
        _arm(host, self._parked, climate_id)
        grid = self._grid.read(climate_id)
        call = parked_setpoint_call(
            target, mode=state.state if state is not None else None,
            attributes=state.attributes if state is not None else None, grid=grid,
        )
        if state is None:
            return
        if call is None:
            if state.state == MODE_OFF:
                # Nothing to send: it shows the target (or takes no bare setpoint: None).
                self._parked.settled(climate_id, parked_setpoint(
                    target, mode=state.state, attributes=state.attributes, grid=grid,
                ))
            return
        value = call.data["temperature"]
        shown = as_float(state.attributes.get("temperature"))
        verdict = self._parked.allow(climate_id, value, shown, grid, host.clock())
        if verdict == "ignored":
            _warn_ignored(climate_id)
        elif verdict == "dropped":
            _LOGGER.warning(
                "MXZ: %s went back to %s, the setpoint it had before MXZ sent it one while "
                "parked off, for the second time this run; MXZ sends it no more parked "
                "setpoints until the next start",
                climate_id, state.attributes.get("temperature"),
            )
        if verdict != "send":
            return
        self._parked.sent(climate_id, value, host.clock(), shown)
        try:
            await host.deliveries.async_send(
                climate_id, call.service, call.data, best_effort=True, kind="parked_setpoint",
            )
        except HomeAssistantError as err:
            if self._parked.stop(climate_id):
                _LOGGER.warning(
                    "MXZ: %s refused a setpoint while parked off (%s); MXZ sends it no "
                    "more parked setpoints until the next start",
                    climate_id, err,
                )
            # Stopped, it waits for no parked write: the wakeup is for the echo waits alone.
            _arm(host, self._parked, climate_id)
            return


class CloudDriver:
    """A cloud head (beta), or a generic one: its write record, batches and control.

    ``record`` is what MXZ last sent the head and what it is waiting to see
    (see cloud.CloudHead). ``wake`` re-arms the one wakeup the cloud heads share.

    The write record owns the confirm window. CloudHead keeps transport pacing,
    health and a second window for comparing reports.
    """

    def __init__(
        self,
        zone: Zone,
        host: HeadsHost,
        grid: HeadGrid,
        record: CloudHead,
        issue_id: str,
        started: float,
        wake: Callable[[], None],
    ) -> None:
        self.climate_id = zone.climate_id
        self.zone = zone
        self.record = record
        self.issue_id = issue_id
        self._host = host
        self._grid = grid
        self._started = started
        self._wake = wake
        self.window()

    def window(self) -> CloudWindowState:
        """The confirm window of the head's one-write record, opened from the cloud record's
        own the first time it is asked for."""
        state = write_states_of(self._host)[self.climate_id]
        if state.cloud is None:
            record = self.record
            state.cloud = CloudWindowState(
                window_until=record.window_until, confirm_wait=record.confirm_wait, startup=record.startup,
            )
        return state.cloud

    def setpoint(self, act: str, engage: str | None, low: float, high: float) -> float:
        """The one setpoint a cloud head gets for heat or cool.

        The room's target as a single-setpoint head gets it (the high edge in
        cool, the low one in heat), pushed past by the room's drive offset
        while MXZ runs the head (``planner.conditioning``; never past the
        target of a head it is not running), on the head's own setpoint grid
        (its target_temp_step in its own unit; with none, 1 °F or 0.5 °C),
        then inside the band the head accepts.
        """
        host = self._host
        offset = (self.zone.drive_offset or 0.0) if conditioning(act, engage) else 0.0
        value = drive_setpoint(
            act=act, target=high if act == MODE_COOL else low, offset=offset
        )
        grid = self._grid.read(self.climate_id)
        step, unit = grid.native_step, grid.native_unit
        if step > 0 and math.isfinite(step) and unit in (
            UnitOfTemperature.CELSIUS, UnitOfTemperature.FAHRENHEIT,
        ):
            native = snap_to_step(convert(value, host.temp_unit, unit), step)
            # Two places: a whole °C step back in °F is 69.8, not 69.80000000000001.
            value = round(convert(native, unit, host.temp_unit), 2)
        else:
            value = snap_to_step(value, CLOUD_STEP_C if host.celsius else CLOUD_STEP_F)
        return clamp(value, grid.safe_band())

    def watch(self, wall: float, out: list[Effect]) -> bool:
        """Whether this head is out of MXZ's control now.

        Out once it has been unavailable (or has no state at all, timed from
        this coordinator's start) for CLOUD_STALE_SECONDS, or available but
        sending no report at all, not even an unchanged one, for
        CLOUD_SILENT_SECONDS (never, for a generic head). Each edge is logged
        once, and a repair issue stands while it lasts: its creation or
        deletion goes to ``out``.
        """
        cloud = self.record
        zone = self.zone
        since, limit = self.seen()
        out_of_control = limit is not None and wall - since >= limit
        if out_of_control != cloud.unresponsive:
            cloud.unresponsive = out_of_control
            kind = "generic" if cloud.generic else "cloud"
            if out_of_control:
                minutes = (limit or 0) // 60
                _LOGGER.warning(
                    "MXZ: %s head %s (%s) has been unavailable or silent for "
                    "%d minutes; MXZ stops writing it and its room's call no "
                    "longer counts (unless its Safety priority sensor is on)",
                    kind, zone.climate_id, zone.name, minutes,
                )
                out.append(partial(
                    ir.async_create_issue, self._host.hass, DOMAIN, self.issue_id,
                    is_fixable=False,
                    severity=ir.IssueSeverity.WARNING,
                    translation_key=f"{kind}_head_unresponsive",
                    translation_placeholders={
                        "room": zone.name,
                        "head": zone.climate_id,
                        "minutes": str(minutes),
                    },
                ))
            else:
                _LOGGER.info(
                    "MXZ: %s head %s (%s) is reporting again; MXZ controls it again",
                    kind, zone.climate_id, zone.name,
                )
                out.append(partial(ir.async_delete_issue, self._host.hass, DOMAIN, self.issue_id))
        return out_of_control

    def seen(self) -> tuple[float, int | None]:
        """When this head last showed it is there (wall clock), and the limit.

        Its last report, changed or not, while available (CLOUD_SILENT_SECONDS;
        None for a generic head, which silence never puts out); the moment it
        went unavailable while it is, or this coordinator's start if it has no
        state (CLOUD_STALE_SECONDS).
        """
        head = self._host.hass.states.get(self.climate_id)
        if head is None:
            return self._started, CLOUD_STALE_SECONDS
        if head.state == STATE_UNAVAILABLE:
            return head.last_changed.timestamp(), CLOUD_STALE_SECONDS
        reported = getattr(head, "last_reported", None) or head.last_updated
        if self.record.generic:
            return reported.timestamp(), None
        return reported.timestamp(), CLOUD_SILENT_SECONDS

    def stale(
        self, *, mode: str | None = None, fan: str | None = None,
        setpoint: float | None = None,
    ) -> bool:
        """Whether this report of the head can be an older state, not a person.

        A setpoint compares on the head's grid, as its writes do.
        """
        return self.window().stale(
            self._host.clock(), mode=mode, fan=fan, setpoint=setpoint,
            same=partial(self._grid.already_at, self.climate_id),
        )

    def attributes(self) -> dict[str, Any]:
        """The room row's head type, write state and settings."""
        cloud = self.record
        zone = self.zone
        clock = self._host.clock()
        window = self.window()
        left = window.window_until - clock
        if cloud.unresponsive:
            status = CLOUD_NOT_CONTROLLABLE
        elif window.pending(clock) and (window.startup or window.intent is not None):
            status = CLOUD_PENDING
        else:
            status = CLOUD_CONFIRMED if window.confirmed else CLOUD_UNCONFIRMED
        return {
            "head_type": zone.head_type,
            # pending / confirmed / unconfirmed / not_controllable
            "cloud_status": status,
            "cloud_pending_until": (
                dt_util.utc_from_timestamp(round(dt_util.utcnow().timestamp() + left)).isoformat()
                if status == CLOUD_PENDING else None
            ),
            "cloud_confirmed_at": window.confirmed_at,
            "drive_offset": zone.drive_offset,
            "write_interval": zone.write_interval,
            "confirm_wait": zone.confirm_wait,
        }

    async def async_deliver(
        self, delivery: Delivery, act: str,
        low: float, high: float, delta: float, engage: str | None,
        parked_target: float | None = None,
    ) -> None:
        """One cloud head's write batch, or nothing. A cloud head is never sent a parked target.

        Nothing while the head is out of control or not reporting a mode,
        nothing in the confirm wait a new coordinator opens, and nothing while
        its last batch carried this same mode and setpoint and its confirm
        wait is still running, except a fan when that batch was heat or cool
        and sent no fan. Otherwise the batch holds only
        what the head doesn't already show: the mode on its own call first
        (comfort_HA drops one inside set_temperature), then one setpoint,
        then the fan (before the mode when handing the fan back to auto on
        the way to off, as a local head gets it). A batch that has to wait
        out the write interval goes out later as whatever the plan wants
        then. A head showing everything wanted, once its window is over, is
        confirmed.
        """
        host = self._host
        climate_id = self.climate_id
        cloud = self.record
        clock = host.clock()
        state = host.hass.states.get(climate_id)
        if cloud.unresponsive or state is None or state.state in UNAVAILABLE_STATES:
            return
        steps = _steps(host, act, engage, state)
        host.note_head_act(climate_id, steps, act, clock)
        setpoint = (
            self.setpoint(act, engage, low, high)
            if act in (MODE_COOL, MODE_HEAT) else None
        )
        window = self.window()
        waiting = window.pending(clock) and (
            window.startup
            or window.intent is not None and window.intent[:2] == (act, setpoint)
        )
        if waiting and (
            window.startup or cast("tuple[Any, ...]", window.intent)[2] is not None
            or act not in (MODE_COOL, MODE_HEAT)
        ):
            # Sent, and waiting for the head to report it; or just started,
            # when MXZ can't know what it sent before (a batch a moment
            # before a reload is still pending at the head).
            host.floor.accepted(climate_id, delivery)
            return
        # Waiting on a heat or cool batch that sent no fan: the mode and
        # setpoint aren't sent again, but the fan is still decided, so a
        # speed someone picks is read and a boost step that comes due goes
        # out (both limits still apply).
        fan = None
        if steps.fan(inhibited=host.inhibited) is not None:
            fan = host.fan.cloud_token(
                climate_id, cloud, state,
                MODE_FAN_ONLY if steps.handback else fan_act(act, engage), delta, clock,
            )
        cur_mode = state.state
        calls: list[tuple[str, dict[str, Any]]] = []
        if not waiting and cur_mode != act:
            calls.append(("set_hvac_mode", {"hvac_mode": act}))
        if not waiting and setpoint is not None and (
            cur_mode != act or not self._grid.already_at(
                climate_id, as_float(state.attributes.get("temperature")), setpoint
            )
        ):
            calls.append(("set_temperature", {"temperature": setpoint}))
        if fan is not None:
            # Before the off of a hand-back to auto, after everything else.
            calls.insert(0 if act == MODE_OFF else len(calls), ("set_fan_mode", {"fan_mode": fan}))
        if not calls:
            host.floor.accepted(climate_id, delivery)
            if not window.pending(clock) and not window.confirmed:
                window.confirmed = True
                window.confirmed_at = dt_util.utcnow().isoformat()
                cloud.confirmed, cloud.confirmed_at = True, window.confirmed_at
                host.publish_delivery(climate_id)
            return
        if (wait := cloud.wait_for_slot(clock)) > 0:
            cloud.release_at = clock + wait
            _LOGGER.debug(
                "MXZ: cloud head %s waits %.0f s for its write interval", climate_id, wait
            )
            return
        shown_fan = state.attributes.get("fan_mode")
        cloud.sent(
            clock, (act, setpoint, fan), cur_mode,
            shown_fan if isinstance(shown_fan, str) else None,
            as_float(state.attributes.get("temperature")),
        )
        cloud_batch_sent(window, clock, (act, setpoint, fan), head_reading(cur_mode, state.attributes))
        if fan is not None:
            if conditioning(act, engage):
                cloud.fan_at = clock
            host.fan.sent(climate_id, fan)
        _LOGGER.debug("MXZ: cloud head %s batch %s", climate_id, calls)
        host.publish_delivery(climate_id)
        try:
            for service, payload in calls:
                if not host.deliveries.owned(delivery):
                    return
                await host.deliveries.async_send(climate_id, service, payload)
        except HomeAssistantError:
            now = host.clock()
            cloud.refused(now)
            window.intent = None
            # Nothing waits on a refused batch, so nothing else may wake the
            # plan for the next: wake it when the write interval lets that one
            # out, or now if the refusal itself took longer than the interval.
            if cloud.wait_for_slot(now) > 0:
                self._wake()
            elif not host.retired:
                host.hass.async_create_task(host.async_request_refresh())
            raise
        host.floor.accepted(climate_id, delivery)


class HeadDrivers:
    """Each room's head driver, and the upkeep the cloud heads share.

    Built with the coordinator: it settles each room's head type, and a cloud
    or generic room's settings, before anything reads them. The coordinator
    calls it from the queue (``async_deliver``), the compute (``watch``,
    ``attributes``, ``cloud``), a head's report (``stale_report``, ``cloud``,
    ``observe_parked``), each call MXZ sends a head (``note_write``) and each it refuses
    (``note_refused``), the end of an update (``sync_timer``), its setup
    (``track_reports``) and its teardown (``retire``). It owns the guard on
    parked setpoints for this run, and shows what it did per head (``parked_attributes``).
    It also owns the guard on heads left on at target for this run (``leave_alone``):
    which heads may be (``leave_alone_ineligible``), what the plan does with each
    (``leave_alone_left``), each report (``leave_alone_report``), each overrun check
    (``leave_alone_overrun``) and its one wakeup per head at the deadline
    (``leave_alone_due``, ``_leave_alone_wake``), a stop's warning and
    repair issue, and what it did per head (``leave_alone_attributes``). The coordinator
    calls them for a room with the option on.
    """

    def __init__(
        self, host: HeadsHost, entry_id: str, zones: list[Zone], started: float,
    ) -> None:
        """``started`` is the coordinator's start, on the wall clock.

        Each cloud head opens with one confirm window: a poll from before this
        start is not a person's change. One wakeup serves them all (see
        ``sync_timer``).
        """
        self._host = host
        self.grid = HeadGrid(host)
        self._parked = ParkedSetpointGuard(host.clock(), wall=lambda: dt_util.utcnow().isoformat())
        self._overrun_line = unit_profile(host.celsius)["leave_alone_overrun"]
        self._leave = LeaveAloneGuard(self._overrun_line)
        self._features: dict[str, int] = {}
        self._entry_id = entry_id
        self._rooms = {zone.climate_id: zone.name for zone in zones}
        # Per head, the call MXZ is sending it now (``note_write``): its setpoint, or None, and
        # whether it runs the head; for a refusal of that call (``note_refused``).
        self._sending: dict[str, tuple[float | None, bool]] = {}
        self._drivers: dict[str, HeadDriver] = {}
        # Cloud heads (beta), by head. A local head is never in here.
        self._clouds: dict[str, CloudDriver] = {}
        clock = host.clock()
        for zone in zones:
            self._resolve(zone, entry_id, started, clock)
            if zone.leave_alone:
                self.observe_features(zone.climate_id, host.hass.states.get(zone.climate_id))

    def _resolve(self, zone: Zone, entry_id: str, started: float, clock: float) -> None:
        """Settle one room's head type, its settings for a cloud head, and its driver.

        Only a stored cloud or generic opts in. An ESPHome head is the CN105
        path and is always local, whatever is stored. A generic head (beta)
        is a cloud head here in every way but two: its write interval and
        confirm wait default to 30 s, and silence never puts it out of
        control (see CloudDriver.seen). A cloud room gets no vanes (so no
        vane kick), no airflow sensor and no dual setpoint, and a hands-off
        vote by mode: a cloud integration has no vane selects MXZ can kick
        safely, no stage sensor, one setpoint here, and an hvac_action that
        is missing or minutes late. Its numbers are clamped into the room
        page's ranges, so a hand-edited value can't make it write faster.
        """
        host = self._host
        self._drivers[zone.climate_id] = LocalDriver(zone.climate_id, host, self.grid, self._parked)
        if zone.head_type not in OFFSET_HEAD_TYPES:
            return
        generic = zone.head_type == HEAD_TYPE_GENERIC
        entry = er.async_get(host.hass).async_get(zone.climate_id)
        if entry is not None and entry.platform == "esphome":
            if generic:
                _LOGGER.warning(
                    "MXZ: %s's head %s is on ESPHome, so it stays local; "
                    "generic (beta) is for heads that are not on ESPHome",
                    zone.name, zone.climate_id,
                )
            else:
                _LOGGER.warning(
                    "MXZ: %s's head %s is on ESPHome, so it stays local; cloud "
                    "(beta) is for heads behind a cloud integration",
                    zone.name, zone.climate_id,
                )
            zone.head_type = HEAD_TYPE_LOCAL
            return
        zone.vane_vertical_id = zone.vane_horizontal_id = None
        zone.stage_sensor_id = None
        zone.dual = False
        zone.vote_basis = VOTE_BASIS_MODE
        offset, most = (
            (DEFAULT_DRIVE_OFFSET_C, DRIVE_OFFSET_MAX_C) if host.celsius
            else (DEFAULT_DRIVE_OFFSET_F, DRIVE_OFFSET_MAX_F)
        )
        # A set offset follows a °F/°C switch: converted from the unit it was
        # set in, then held inside this unit's range.
        zone.drive_offset = (
            offset if zone.drive_offset is None
            else min(max(
                offset_in_unit(zone.drive_offset, zone.drive_offset_unit, host.celsius), 0.0,
            ), most)
        )
        zone.write_interval = bounded(
            zone.write_interval,
            GENERIC_WRITE_INTERVAL if generic else DEFAULT_WRITE_INTERVAL,
            WRITE_INTERVAL_BOUNDS,
        )
        zone.confirm_wait = bounded(
            zone.confirm_wait,
            GENERIC_CONFIRM_WAIT if generic else DEFAULT_CONFIRM_WAIT,
            CONFIRM_WAIT_BOUNDS,
        )
        record = CloudHead(
            write_interval=zone.write_interval,
            confirm_wait=zone.confirm_wait,
            generic=generic,
            window_until=clock + zone.confirm_wait,
            # A start counts as a fan step: MXZ can't know when it last
            # stepped this head, so its first boost step waits the full limit.
            fan_at=clock,
        )
        driver = CloudDriver(
            zone, host, self.grid, record,
            f"cloud_head_unresponsive_{entry_id}_{zone.climate_id}",
            started, self.sync_timer,
        )
        self._clouds[zone.climate_id] = driver
        self._drivers[zone.climate_id] = driver

    async def async_deliver(
        self, climate_id: str, delivery: Delivery, act: str,
        low: float, high: float, delta: float, engage: str | None,
        parked_target: float | None = None,
    ) -> None:
        """One delivery's steps at its head, once it holds the head's turn and is still owned."""
        await self._drivers[climate_id].async_deliver(
            delivery, act, low, high, delta, engage, parked_target,
        )

    def observe_parked(
        self, climate_id: str, state: State | None, clock: float, *, before: State | None,
        held: bool = False, idle: bool = False,
    ) -> bool:
        """A head's report, for its parked setpoints. True for each report of a run a parked
        setpoint woke (:meth:`waking`), until the head is off or gone again or MXZ runs it.

        The first such report stops the head's parked setpoints (logged once); the caller
        adopts nothing from any of them and asks for the compute that parks the head again.
        ``held``: the report is of a mode the room holds as its person's (a Dry it allows).
        ``idle``: the room's switches as they read now want no setpoint of the head
        (``planner.wants_no_setpoint``, ``ParkedSetpointGuard.observe``). Then MXZ looks at the
        head (``_look``), before the report is read: as ``before``, the state the report
        replaces. A report that changes the head's record (``parked_attributes``) publishes
        the room surfaces (``_publish_if_changed``).
        """
        was = self._parked.status(climate_id)
        mode = state.state if state is not None else None
        shown = as_float(state.attributes.get("temperature")) if state is not None else None
        woke = self._parked.observe(
            climate_id, mode, shown, self.grid.read(climate_id), clock, held=held, idle=idle,
        )
        if woke:
            _LOGGER.warning(
                "MXZ: %s turned on (%s) after a setpoint MXZ sent it while parked off; MXZ "
                "sends it no more parked setpoints until the next start",
                climate_id, mode,
            )
        _look(
            self._host, self._parked, climate_id, esphome=self._esphome(climate_id), state=before,
        )
        _arm(self._host, self._parked, climate_id)
        _publish_if_changed(self._host, self._parked, climate_id, was)
        return self._parked.waking(climate_id)

    def waking(self, climate_id: str) -> bool:
        """Whether the head is in a run a parked setpoint woke (``ParkedSetpointGuard.waking``):
        that run is MXZ's doing, so its Dry is no person's either, and it is parked again."""
        return self._parked.waking(climate_id)

    def _esphome(self, climate_id: str) -> bool:
        """Whether this is a local head on ESPHome (``_on_esphome``); a cloud or generic head
        never is, whatever its entity."""
        return climate_id not in self._clouds and _on_esphome(self._host, climate_id)

    def unsent(self, climate_id: str, name: str) -> bool:
        """Whether MXZ's write memory treats this field of a call the head refused as never sent:
        the single setpoint (``temperature``, the field the parked guard times) of a local
        ESPHome head (``_on_esphome``: that integration raises only before it sends). The
        memory then keeps nothing of it (``HeadWriteMemory.withdrawn``), so no report of the
        value is MXZ's for it. Every other field and head keeps main's rule: the copy is taken
        back and the value stays MXZ's, since another integration may have sent the call before
        it raised, and a mode or a Heat to / Cool to pair is outside the parked setpoint."""
        return name == "temperature" and self._esphome(climate_id)

    def expire_setpoints(self, climate_id: str) -> None:
        """Advance the old setpoint memory at the write record's wakeup as well."""
        if self._parked.watching(climate_id):
            _on_parked_due(self._host, self._parked, climate_id)

    def landing(self, climate_id: str, value: float) -> bool:
        """Whether a setpoint MXZ sent this head can still land (``ParkedSetpointGuard.landing``):
        a report then does not pass it (``HeadWriteMemory.caught_up``)."""
        return self._parked.landing(climate_id, value, self._host.clock())

    def start(self) -> None:
        """MXZ's start: look at each local head once (``_look``), so a local ESPHome head is
        watched from now on, whatever it shows or its room does, and arm the guard's wakeup for
        the values MXZ's write memory kept from before the start, timed from it."""
        for climate_id, driver in self._drivers.items():
            if isinstance(driver, LocalDriver):
                _look(
                    self._host, self._parked, climate_id, esphome=self._esphome(climate_id),
                    state=self._host.hass.states.get(climate_id),
                )
                _arm(self._host, self._parked, climate_id)

    def undelivered(self, climate_id: str, why: str | None) -> None:
        """The apply gave this head no delivery, because of ``why``: a gate of the whole
        apply (``planner.apply_gate``) or the head's own skip (``planner.HeadApply.skip``).

        For the Coordinator switch off, a disabled hands-off room's head (``landed``,
        ``handback``), a person's Dry held (``dry``) and a paused head with no state
        (``paused``), the room wants no setpoint of the head, as it wants none of a head it
        parks for eco, a standby hold or a pause: the
        guard is told (``ParkedSetpointGuard.wants``), so a person's run at the head in that
        time puts nothing in doubt, and a press it leaves there, which is not adopted, is
        replaced with the target at the next park. Nothing is sent.
        """
        if why in _UNDELIVERED_NO_SETPOINT:
            self._parked.wants(climate_id, False)

    def note_write(self, climate_id: str, payload: Mapping[str, Any]) -> None:
        """MXZ is sending a head a call with ``payload``, from any path, before it is remembered.

        MXZ looks at the head first (``_look``). A setpoint it sends can land until
        ECHO_TIMEOUT after this (``ParkedSetpointGuard.wrote``). A call that sends a mode other
        than off is MXZ running the head: a vane kick, a Dry pick, a delivery. Its report is
        then no wake from a parked setpoint (``ParkedSetpointGuard.active``). A call with no
        mode (a fan or setpoint write, or a fan's hand-back on the way to off) is not: it
        neither runs an off head nor may let a head that keeps turning on after its parked
        writes be written again.
        """
        host = self._host
        written = as_float(payload.get("temperature"))
        mode = payload.get(HEAD_WRITE_MODE)
        runs = mode is not None and mode != MODE_OFF
        self._sending[climate_id] = (written, runs)
        _look(
            host, self._parked, climate_id, esphome=self._esphome(climate_id),
            state=host.hass.states.get(climate_id),
        )
        if written is not None:
            self._parked.wrote(climate_id, written, host.clock())
        if runs:
            self._parked.active(climate_id)
        _arm(host, self._parked, climate_id)

    def note_refused(self, climate_id: str) -> None:
        """The head refused MXZ's call, the last one :meth:`note_write` heard of (MXZ sends a
        head one call at a time), once MXZ's write memory has taken back what it counted
        (``MXZCoordinator.take_back_head_write``). On a head on which a refused call never went
        out (``unsent``) the call changes nothing the guard knows: a call that would have run
        the head leaves the head's record as it was before it, with what happened while the
        call was out (the room's wants, the head off or gone) kept
        (``ParkedSetpointGuard.refused_run``), and its setpoint changes no echo wait: the
        value's wait is what it was before the call (``ParkedSetpointGuard.unsent``). Then MXZ
        looks at the head again (``_look``) and arms the guard's wakeup for the waits as they
        are now (``_arm``). On any other head the call may have gone out before it raised, and
        it stands."""
        written, runs = self._sending.pop(climate_id, (None, False))
        if not self.unsent(climate_id, "temperature"):
            return
        if runs:
            self._parked.refused_run(climate_id)
        if written is not None:
            self._parked.unsent(climate_id, written)
        _look(
            self._host, self._parked, climate_id, esphome=True,
            state=self._host.hass.states.get(climate_id),
        )
        _arm(self._host, self._parked, climate_id)

    def parked_attributes(self, climate_id: str) -> dict[str, Any]:
        """What the parked setpoint guard did with this head this run, as one
        ``parked_setpoint`` block (``ParkedSetpointGuard.status``); nothing for a head it
        has no record of, so every other head's surfaces are as they were."""
        status = self._parked.status(climate_id)
        return {} if status is None else {"parked_setpoint": asdict(status)}

    def observe_features(self, climate_id: str, state: State | None) -> None:
        """An omitted capability report says nothing about the previous one."""
        if state is not None and isinstance(features := state.attributes.get("supported_features"), int):
            self._features[climate_id] = features

    def leave_alone_ineligible(
        self, climate_id: str, *, reports_action: bool, reported: State | None = None,
    ) -> Ineligible | None:
        """Why this head may not be left on at target, or None (``leave_alone.ineligible``): on
        ESPHome by the registry test the parked setpoint uses (``_esphome``; never a cloud or
        generic head), one setpoint at the latest capability report, and an ``hvac_action`` reported since
        the start (``reports_action``, ``HeadSight.reports_action``)."""
        state = reported if reported is not None else self._host.hass.states.get(climate_id)
        attributes = state.attributes if state is not None else {}
        features = attributes.get("supported_features", self._features.get(climate_id))
        return ineligible(
            esphome=self._esphome(climate_id),
            attributes={"supported_features": features},
            reports_action=reports_action,
        )

    def leave_alone_left(self, climate_id: str, mode: str | None) -> None:
        """What the plan does with this head this compute (``LeaveAloneGuard.left``); a change
        stops the overrun time, and with it the wakeup (``_leave_alone_wake``)."""
        self._leave.left(climate_id, mode)
        self._leave_alone_wake(climate_id, None)

    def leave_alone_report(self, climate_id: str, mode: str | None, clock: float) -> bool:
        """A head's report of ``mode`` at ``clock`` (``LeaveAloneGuard.report``); a stop it
        makes is logged and raised (``_leave_alone_stop``) and ends the overrun time and its
        wakeup. True when this report stopped the head: the plan must park it."""
        if not self._leave.report(climate_id, mode, clock):
            return False
        self._leave_alone_stop(climate_id, "mode_changes")
        self._leave_alone_wake(climate_id, None)
        return True

    def leave_alone_overrun(
        self, climate_id: str, *, temp: float, target: float, running: str | None, clock: float,
    ) -> Trip | None:
        """One overrun check (``LeaveAloneGuard.overrun``) at ``clock``; a stop it makes is logged
        and raised (``_leave_alone_stop``). The wakeup is armed at the deadline it leaves, or
        cancelled when nothing is timed (``_leave_alone_wake``)."""
        trip = self._leave.overrun(climate_id, temp=temp, target=target, running=running, clock=clock)
        if trip == "stopped":
            self._leave_alone_stop(climate_id, "overrun")
        self._leave_alone_wake(climate_id, clock)
        return trip

    def _leave_alone_wake(self, climate_id: str, clock: float | None) -> None:
        """Keep this head's one overrun wakeup at the guard's deadline
        (``LeaveAloneGuard.next_due``), so a compute checks the overrun again then; cancel it
        when nothing is timed. ``clock``: the reading the deadline was set against, None where
        the call can only have ended the time (the plan's change, a stop) and arms nothing.
        The clock cancels it at retire."""
        due = self._leave.next_due(climate_id)
        if due is None:
            self._host.perform_arm(Arm(_LEAVE_ALONE_WAIT, climate_id, None))
        elif clock is not None:
            self._host.perform_arm(Arm(_LEAVE_ALONE_WAIT, climate_id, due - clock))

    def leave_alone_due(self, climate_id: str) -> float | None:
        """When this head's overrun trips if nothing changes (``LeaveAloneGuard.next_due``)."""
        return self._leave.next_due(climate_id)

    def leave_alone_stopped(self, climate_id: str) -> StopReason | None:
        """Why this head is no longer left on this run (``LeaveAloneGuard.stopped``), or None."""
        return self._leave.stopped(climate_id)

    def leave_alone_attributes(self, climate_id: str) -> dict[str, Any]:
        """What the guard did with this head this run, as one ``leave_alone`` block
        (``LeaveAloneGuard.status``); nothing for a head it has no record of, so every other
        head's diagnostics are as they were."""
        status = self._leave.status(climate_id)
        return {} if status is None else {"leave_alone": asdict(status)}

    def _leave_alone_issue(self, climate_id: str) -> str:
        return f"leave_alone_stopped_{self._entry_id}_{climate_id}"

    def _leave_alone_stop(self, climate_id: str, reason: StopReason) -> None:
        """The guard has stopped this head (it says so once): one warning, and one repair issue
        (a warning, not fixable) that stands until the coordinator retires (``retire``)."""
        room = self._rooms.get(climate_id, climate_id)
        _LOGGER.warning(
            "MXZ: %s (%s) is no longer left on at target until the next start: %s; MXZ parks "
            "it when the room reaches its target",
            climate_id, room, LEAVE_ALONE_STOPPED_BECAUSE[reason],
        )
        placeholders = {"room": room, "head": climate_id}
        if reason == "overrun":
            placeholders["overrun"] = f"{self._overrun_line:g} {self._host.temp_unit}"
        ir.async_create_issue(
            self._host.hass, DOMAIN, self._leave_alone_issue(climate_id),
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=f"leave_alone_{reason}",
            translation_placeholders=placeholders,
        )

    def cloud(self, climate_id: str) -> CloudHead | None:
        """This head's cloud write record; None for a local head."""
        driver = self._clouds.get(climate_id)
        return driver.record if driver is not None else None

    def watch(self, zone: Zone, wall: float, out: list[Effect]) -> bool:
        """Whether a cloud room's head is out of MXZ's control now (never a local one).

        A repair issue it opens or closes goes to ``out``.
        """
        driver = self._clouds.get(zone.climate_id)
        return driver is not None and driver.watch(wall, out)

    def stale_report(
        self, climate_id: str, *, mode: str | None = None, fan: str | None = None,
        setpoint: float | None = None,
    ) -> bool:
        """Whether this report of a cloud head can be an older state, not a person.

        Always False for a local head, so no local check changes.
        """
        driver = self._clouds.get(climate_id)
        return driver is not None and driver.stale(mode=mode, fan=fan, setpoint=setpoint)

    def legacy_stale_report(
        self, climate_id: str, *, mode: str | None = None, fan: str | None = None,
        setpoint: float | None = None,
    ) -> bool:
        """The legacy report verdict, kept independent for the reverse comparison."""
        cloud = self.cloud(climate_id)
        return cloud is not None and cloud.stale(
            self._host.clock(), mode=mode, fan=fan, setpoint=setpoint,
            same=partial(self.grid.already_at, climate_id),
        )

    def attributes(self, zone: Zone) -> dict[str, Any]:
        """A cloud room's head type, write state and settings; nothing for a local one.

        A local row stays exactly what it was before cloud heads existed (the
        3.9.0 pins hold it), so a row with no head_type is a local head.
        """
        driver = self._clouds.get(zone.climate_id)
        return driver.attributes() if driver is not None else {}

    def cloud_waits(self, clock: float) -> list[CloudWaits]:
        """Each cloud head's deadlines on MXZ's clock read as ``clock`` (``timing.CloudWaits``)."""
        return [
            CloudWaits(
                pending=driver.window().pending(clock),
                window_until=driver.window().window_until,
                release_at=driver.record.release_at,
                unresponsive=driver.record.unresponsive,
                seen=None if driver.record.unresponsive else driver.seen(),
            )
            for driver in self._clouds.values()
        ]

    def sync_timer(self) -> None:
        """Keep one wakeup armed for the nearest cloud head deadline (``timing.cloud_arm``).

        A cloud head that reports nothing new emits nothing, so without this each deadline
        would wait for an unrelated update. A compute arms it with every other wakeup; a
        refused batch arms it here.
        """
        host = self._host
        clock = host.clock()
        host.perform_arm(cloud_arm(
            host.retired, self.cloud_waits(clock), clock, dt_util.utcnow().timestamp(),
        ))

    def track_reports(self) -> Callable[[], None] | None:
        """Listen for every report from a cloud head, changed or not; None with no cloud head.

        An unchanged report fires no state change, and it is the one a quiet
        cloud head that came back sends.
        """
        if not self._clouds:
            return None
        return async_track_state_report_event(
            self._host.hass, list(self._clouds), self._on_report
        )

    @callback
    def _on_report(self, event: Event[EventStateReportedData]) -> None:
        """A cloud head reported, changed or not: one out of control is back."""
        cloud = self.cloud(event.data["entity_id"])
        if cloud is not None and cloud.unresponsive:
            self._host.hass.async_create_task(self._host.async_request_refresh())

    def retire(self) -> None:
        """Clear each cloud head's repair issue (the clock cancels the wakeup), and each
        stopped left-on head's.

        A stale head's issue is raised again by the next setup, if it is still
        stale then; a removed entry leaves none behind. A stopped left-on head is
        not stopped in the next run, which starts a new guard.
        """
        for driver in self._clouds.values():
            ir.async_delete_issue(self._host.hass, DOMAIN, driver.issue_id)
        for climate_id in self._rooms:
            if self._leave.stopped(climate_id) is not None:
                ir.async_delete_issue(self._host.hass, DOMAIN, self._leave_alone_issue(climate_id))
