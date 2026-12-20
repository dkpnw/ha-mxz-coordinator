"""Decision + actuator + self-heal core for MXZ Coordinator.

This is the Python port of three pieces of ``packages/mxz_coordinator.yaml``:

* the decision ``template`` sensor ``sensor.mxz_plan``  -> :meth:`MXZCoordinator._compute`
* the actuator ``script.mxz_coordinate`` (sole head-writer) -> :meth:`MXZCoordinator._apply`
* the trigger + two self-heal ``automation``s             -> the listeners wired in
  :meth:`MXZCoordinator.async_setup`

The pure helpers (:func:`room_call`, :func:`shared_mode`, :func:`setpoints`,
:func:`head_action`) carry the decision math with no Home Assistant dependency so they
can be unit-tested directly against the package's validated truth table.
"""

from __future__ import annotations

import asyncio
import copy
import logging
import math
from collections.abc import Callable, Collection, Iterable, Mapping
from copy import deepcopy
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timedelta
from functools import partial
from typing import TYPE_CHECKING, Any, cast

from homeassistant.components.climate import ClimateEntityFeature
from homeassistant.const import (
    ATTR_UNIT_OF_MEASUREMENT,
    EVENT_CORE_CONFIG_UPDATE,
    EVENT_HOMEASSISTANT_FINAL_WRITE,
    EVENT_STATE_CHANGED,
    EVENT_STATE_REPORTED,
    STATE_ON,
    STATE_UNAVAILABLE,
    UnitOfTemperature,
)
from homeassistant.core import CoreState, Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.helpers.start import async_at_start
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import (
    REQUEST_REFRESH_DEFAULT_IMMEDIATE,
    DataUpdateCoordinator,
)
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import TemperatureConverter

from .capabilities import head_fan_modes, head_has_fan_auto
from .climate_attrs import ATTR_HVAC_ACTION
from .clock import Clock
from .const import (
    ACTION_VOTE_HOLD,
    ACTION_VOTE_SETTLE,
    ADOPT_DELAY,
    CHANGEOVER_INTERVAL_MINUTES,
    COMFORT_STALE_HOURS_BOUNDS,
    CONF_ACCEPT_HEAD_CHANGES,
    CONF_CHANGEOVER_COOL_BELOW,
    CONF_CHANGEOVER_ENTITY,
    CONF_CHANGEOVER_HEAT_ABOVE,
    CONF_CLAMP_MAX,
    CONF_CLAMP_MIN,
    CONF_COIL_DRY_MINUTES,
    CONF_COMFORT_STALE_HOURS,
    CONF_COOL_LOCKOUT_CEILING,
    CONF_DEMAND_THRESHOLD,
    CONF_DRIFT_COOLER_BY,
    CONF_DRIFT_WARMER_BY,
    CONF_ECO_COOL_MAX,
    CONF_ECO_DRIFT,
    CONF_ECO_HEAT_MIN,
    CONF_ENGAGE_DEADBAND,
    CONF_FAN_BOOST_ENABLE,
    CONF_FAN_BOOST_MAX,
    CONF_FINISH_DISTANCE,
    CONF_FINISH_WAIT,
    CONF_HEAT_LOCKOUT_FLOOR,
    CONF_IDLE_ACTION,
    CONF_INHIBIT_ACTION,
    CONF_INHIBIT_ACTIVE_STATE,
    CONF_INHIBIT_ENTITY,
    CONF_LOST_VOTE_TTL,
    CONF_MODE_HYSTERESIS,
    CONF_NOTIFY_SERVICE,
    CONF_RESTING_MODE_BIAS,
    CONF_SAVED_TEMP_UNIT,
    CONF_ZONES,
    DEFAULT_ACCEPT_HEAD_CHANGES,
    DEFAULT_COIL_DRY_MINUTES,
    DEFAULT_COMFORT_STALE_HOURS,
    DEFAULT_FAN_BOOST_ENABLE,
    DEFAULT_FAN_BOOST_MAX,
    DEFAULT_FINISH_WAIT,
    DEFAULT_IDLE_ACTION,
    DEFAULT_INHIBIT_ACTION,
    DEFAULT_INHIBIT_ACTIVE_STATE,
    DEFAULT_LOST_VOTE_TTL,
    DEFAULT_MODE_HYSTERESIS,
    DEFAULT_OPENING_CLOSE_DELAY,
    DEFAULT_OPENING_OPEN_DELAY,
    DEFAULT_RESTING_MODE_BIAS,
    DEMAND_NEUTRAL,
    DOMAIN,
    DUAL_HANDOFF_KEY,
    DUAL_ZONE_ENTITY_SUFFIXES,
    ENGAGE_SATISFIED,
    EVENT_RECOMPUTE,
    EVIDENCE_HA_WRITE,
    FAN_AUTO,
    FAN_LADDER,
    FINISH_WAIT_BOUNDS,
    FLOOR_RANGE_C,
    FLOOR_RANGE_F,
    HEAD_TYPE_LOCAL,
    HEAD_WRITES_REMEMBERED,
    HEAL_NOTICE_SECONDS,
    HEALTH_AWAITING,
    HEALTH_ELIGIBLE,
    HEALTH_HEALTHY,
    HEALTH_HOLDING,
    HEALTH_INVALID,
    HEALTH_STALE,
    HEALTH_UNHEALTHY,
    INHIBIT_ACTION_ECO,
    INHIBIT_ACTION_FAN_ONLY,
    INHIBIT_ACTION_OFF,
    KEY_COOL_LOCKOUT,
    KEY_COORDINATOR_ENABLE,
    KEY_HEAT_LOCKOUT,
    LOST_VOTE_TTL_BOUNDS,
    MODE_COOL,
    MODE_FAN_ONLY,
    MODE_HEAT,
    MODE_OFF,
    OFFSET_HEAD_TYPES,
    OPENING_CLOSE_DELAY_BOUNDS,
    OPENING_OPEN_DELAY_BOUNDS,
    STARTUP_RECOVER_DELAY,
    TARGET_SOURCE_HEAD,
    TARGET_SOURCE_HOME_ASSISTANT,
    UNAVAILABLE_STATES,
    VANE_KICK_APPLY,
    VANE_KICK_RETIRE_TIMEOUT,
    VANE_KICK_SPINUP,
    VOTE_BASIS_ACTION,
    VOTE_BASIS_MODE,
    ZONE_ALLOW_DRY,
    ZONE_CLIMATE,
    ZONE_COMFORT_PRIORITY_ENTITY,
    ZONE_CONFIRM_WAIT,
    ZONE_DRIFT_COOLER_BY,
    ZONE_DRIFT_WARMER_BY,
    ZONE_DRIVE_OFFSET,
    ZONE_DRIVE_OFFSET_UNIT,
    ZONE_DUAL_SETPOINT,
    ZONE_EVIDENCE_BASIS,
    ZONE_FAN_BOOST_MAX,
    ZONE_FAN_BOOST_MIN,
    ZONE_FLOOR_HIGH,
    ZONE_FLOOR_LOW,
    ZONE_HANDS_OFF,
    ZONE_HANDS_OFF_VOTE_BASIS,
    ZONE_HEAD_TYPE,
    ZONE_LEAVE_ALONE,
    ZONE_MAX_AGE,
    ZONE_NAME,
    ZONE_OPENING_CLOSE_DELAY,
    ZONE_OPENING_ENTITY,
    ZONE_OPENING_NOTIFY,
    ZONE_OPENING_NOTIFY_SERVICE,
    ZONE_OPENING_OPEN_DELAY,
    ZONE_OPENING_PAUSE,
    ZONE_REPORT_INTERVAL,
    ZONE_SAFETY_PRIORITY_ENTITY,
    ZONE_SAMPLE_SEQUENCE_ATTR,
    ZONE_SAMPLE_TIMESTAMP_ATTR,
    ZONE_SENSOR,
    ZONE_STAGE_SENSOR,
    ZONE_STARTUP_GRACE,
    ZONE_VANE_HORIZONTAL,
    ZONE_VANE_VERTICAL,
    ZONE_WRITE_INTERVAL,
    unit_profile,
    zone_slug,
)
from .delivery import DeliveryQueue
from .dry import DryMode
from .fan_hold import FanHold
from .fan_ladder import auto_token, boost_speeds, unlisted
from .floor import FloorGuard
from .head_writes import (
    CLOUD_STALE,
    HEAD_WRITE_FAN,
    HEAD_WRITE_FIELDS,
    HEAD_WRITE_MODE,
    MXZ_ECHO,
    CallWrites,
    CloudWindowState,
    HeadWriteState,
    LegacyVerdict,
    ReportClassification,
    classify_report,
    compare_shadow,
    expire_write,
    field_shows,
    head_reading,
    issue_or_extend_pending,
    mark_pressed,
    next_deadline,
    reconcile_startup,
    refuse_write,
    remember_writes,
    shadow_mismatch,
    shadow_step,
    shadow_tally_of,
    write_is_held,
    write_is_own,
    write_state_record,
    write_states_of,
    writes_caught_up,
    writes_expired,
    writes_outstanding,
    writes_pressed,
    writes_refused,
    writes_withdrawn,
)
from .heads import (
    LEAVE_ALONE_INELIGIBLE_BECAUSE,
    LEAVE_ALONE_STOPPED_BECAUSE,
    HeadDrivers,
)
from .host import Effect
from .last_change import BY_HEAD, REQUEST_OFF, REQUEST_ON, REQUEST_TARGET, ChangeLog
from .leave_alone import Ineligible, StopReason, past
from .logic import (
    HeadSight,
    HeadWriteMemory,
    RangeError,
    SensorDropout,
    bounded,
    call_edges,
    comfort_priority,
    engage_with_latch,
    evidence_contract,
    finite_number,
    floor_call,
    freshness_window,
    room_call,
    runs,
    sample_evidence,
    season_lockouts,
    sensor_health,
    shift_range,
    snapped_midpoint,
)
from .never_off import PARKS, NeverOff, ParkFacts
from .openings import OpeningPause, openings_store
from .parked_setpoint import STOPPED_BECAUSE
from .plan import Plan, RoomPlan, RoomReports
from .planner import (
    AdoptGates,
    Adoption,
    AdoptStep,
    ApplyHead,
    ApplyShared,
    CallLimits,
    CoilDryMemory,
    Decision,
    DeliverySteps,
    DryNotice,
    FanRead,
    FanShown,
    FinishWait,
    FloorYielded,
    HandBack,
    HeadApply,
    HeadChange,
    HeadReport,
    HeadStep,
    IdlePark,
    Landed,
    LastRun,
    Latch,
    LeftAlone,
    MemoryStep,
    ModeWriteBack,
    OffHealRecheck,
    Pressed,
    Queue,
    ReleaseEnded,
    ReportedHead,
    RoomInput,
    RoomStep,
    SeedCancelled,
    SeedDropped,
    SetEnable,
    SetpointSettings,
    SetTarget,
    Shared,
    SightLost,
    SightObserved,
    TakenOver,
    TurnedOn,
    WritesShown,
    adopt_head_change,
    apply_gate,
    apply_plan,
    arbitration_mode,
    call_waits,
    decide,
    demand_bands,
    enable_written,
    finish_left,
    head_change,
    head_report,
    heal_due,
    held_back,
    hold_end,
    holds,
    holds_change,
    idle_for,
    kept_turn_on,
    locked_out,
    mode_change_stamp,
    off_heal_recheck,
    off_while_enabled,
    planned_act,
    range_target,
    report_steps,
    restored_wait,
    setpoint_field,
    stamp_mode_change,
    stopped_because,
    target_written,
    track_wait,
    turn_on_declined,
    turned_on,
    wants_no_setpoint,
)
from .resume import (
    MODE_AT_KEY,
    MODE_BY_VOTES_KEY,
    MODE_CHANGE_KEY,
    MODE_KEY,
    SECTION_FAN,
    SECTION_FLOOR,
    SECTION_HEAD_WRITE_STATE,
    SECTION_HEAD_WRITES,
    SECTION_MODE,
    SECTION_OPENINGS,
    SECTION_ROOMS,
    SECTION_SWITCHES,
    SWITCH_KEYS,
    ModeRecord,
    RoomResume,
    RoomSlot,
    SavedState,
    finish_wait_record,
    mode_record,
    resume,
    resumed_enable,
    resumed_mode,
    resumed_write_state,
    wait_keys,
    write_state_section,
)
from .room_request import Refused, RoomChange, RoomRequest
from .room_request import checked as checked_room_request
from .room_state import RoomStateStore
from .settings import entry_config, one_home
from .timing import (
    HEARTBEAT,
    REQUEST_COOLDOWN,
    WAKEUPS,
    Arm,
    CancelAll,
    Refresh,
    Wakeups,
    Watched,
    arms,
    hold_end_arm,
    same_reading_refresh,
    startup_quiet,
)
from .units import offset_in_unit, snap_to_step, target_in_unit

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import EventStateChangedData, EventStateReportedData, State

    from .fan_latch import FanRecord

_LOGGER = logging.getLogger(__name__)

def read_room_temp(state: Any, system_unit: str) -> float | None:
    """Return a room sensor's finite temperature in ``system_unit``, else None.

    The ONE reader every room-sensor consumer shares — automatic demand and the
    thermostat facade both call it, so a tile can never show a number the
    coordinator has rejected, nor show it in the wrong unit.

    HA normally converts temperature SensorEntity states to their configured
    display unit before storing them. Read that State unit as authoritative:
    an already-normalized state needs no second conversion, while a supported
    per-entity unit override is converted once into the system unit. A sensor
    declaring NO unit keeps its long-standing system-unit reading (unitless
    template sensors have always worked); only an explicitly unsupported unit
    is rejected. So is a malformed one: HA stores whatever attribute a source
    publishes, and a ``[]`` or ``{}`` unit is not hashable, so it must be
    rejected by type BEFORE the membership test or that test itself raises and
    takes the whole refresh down. Non-finite values (``nan``, ``±inf``) are
    invalid: nothing can be compared against them and HA's own display
    rounding raises on them. Any finite temperature is accepted; climate
    plausibility limits are policy, not sensor validity.
    """
    if state is None or state.state in UNAVAILABLE_STATES:
        return None
    unit = state.attributes.get(ATTR_UNIT_OF_MEASUREMENT)
    if unit is None:
        unit = system_unit
    elif not isinstance(unit, str):
        return None
    if (
        unit not in TemperatureConverter.VALID_UNITS
        or system_unit not in TemperatureConverter.VALID_UNITS
    ):
        return None
    try:
        value = float(state.state)
    except (ValueError, TypeError):
        return None
    if not math.isfinite(value):
        return None
    if unit != system_unit:
        value = TemperatureConverter.convert(value, unit, system_unit)
    return value if math.isfinite(value) else None


@dataclass(frozen=True, slots=True)
class _SensorJudgement:
    """One room sensor's health and what it was judged from (``MXZCoordinator._judge_sensor``):
    ``held`` is when a dropout's hold of the last good reading ends (None: no hold)."""

    health: str
    held: float | None
    write_age: float | None
    evidence_age: float | None
    window: tuple[float, float] | None
    max_age: float | None
    grace_until: float | None

    def fresh_until(self, now: float) -> float | None:
        """When this report would age out, even if the sensor goes away first."""
        if self.health == HEALTH_HEALTHY and self.evidence_age is not None and self.max_age is not None:
            return now - self.evidence_age + self.max_age
        return None


def _without_readings(rooms: dict[str, Any]) -> dict[str, Any]:
    """The rooms record without each room's last good reading: the part whose change moves the
    store's ``saved_at`` (``RoomStateStore.track``). A reading has no restore data to weigh."""
    sensor_fields = {"reading", "lost_at", "valid_since", "recovery_until", "startup_until", "pending_start_at"}
    return {cid: {k: v for k, v in room.items() if k not in sensor_fields} for cid, room in rooms.items()}


def _read_temp(
    state: Any, fallback: float, system_unit: str
) -> tuple[bool, float]:
    """Demand-path adapter: ``(ok, value)``, with ``fallback`` when invalid.

    Plan and actuator arithmetic still needs a number for a room that gets no
    vote, so an invalid reading yields ``ok=False`` plus the fallback. ``ok`` is
    what keeps that fallback from voting (:func:`room_call`), and the fallback
    is never published as the room's temperature.
    """
    value = read_room_temp(state, system_unit)
    if value is None:
        return (False, fallback)
    return (True, value)


def _read_marker(value: Any, *, marker_is_a_time: bool) -> float | None:
    """One trusted sample marker as a comparable number, else None.

    A sample TIME is an aware datetime or an ISO string carrying an offset —
    HA stores whatever an integration publishes, and a time with no zone is
    not a time this can compare against a UTC clock. A sample SEQUENCE is any
    finite number (``True`` is a checkbox, not a sequence), kept as the number
    it is: an integer stays an integer, so a count already past 2**53 still
    advances by one instead of rounding back onto the last one accepted.
    Anything else is an unusable marker: the write it rides on then proves
    nothing.
    """
    if not marker_is_a_time:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        if isinstance(value, float) and not math.isfinite(value):
            return None
        return value
    if isinstance(value, str):
        value = dt_util.parse_datetime(value)
    if not isinstance(value, datetime) or value.tzinfo is None:
        return None
    return value.timestamp()


@dataclass
class Zone:
    """One indoor head + its room sensor (+ optional vanes) and runtime state.

    ``index`` is the standoff priority (0 = highest); ``slug`` is the stable
    unique-id fragment ("primary"/"secondary" for zones 0/1, zone_N beyond).
    ``target``/``enable`` are kept in the room state store (resumed at a start,
    set through the zone's number/switch entities).
    """

    index: int
    slug: str
    name: str
    climate_id: str
    sensor_id: str
    vane_vertical_id: str | None = None
    vane_horizontal_id: str | None = None
    stage_sensor_id: str | None = None
    target: float = 70.0
    # Where the target (or the range) last came from (TARGET_SOURCES) and when (wall
    # clock); None while no write is on record. Kept like the target, written only by
    # MXZCoordinator._stamp_target and restore_target_source; metadata, read by nothing
    # that decides what a head is sent.
    target_source: str | None = None
    target_set_at: float | None = None
    enable: bool = field(default=False)
    # Per-room re-engage drift override (#18). None = use the global
    # engage_deadband. Kept like target/enable and set through the zone's drift
    # number entity; automations write it (presence tiers etc.).
    drift: float | None = None
    # Hands-off opt-in (ZONE_HANDS_OFF), from config; only a stored True opts in.
    hands_off: bool = False
    # What its released head's vote follows (ZONE_HANDS_OFF_VOTE_BASIS), from
    # config; only a stored "action" opts in, anything else is "mode".
    vote_basis: str = VOTE_BASIS_MODE
    # Optional binary_sensor (ZONE_SAFETY_PRIORITY_ENTITY): "on" marks this
    # zone's Demand PRIORITY_SAFETY for this tick, regardless of whether its
    # direction comes from room_call() or a hands-off vote. Static wiring,
    # same tier as climate_id/sensor_id, not a live-adjustable number.
    safety_priority_entity: str | None = None
    # Optional Comfort priority entity (ZONE_COMFORT_PRIORITY_ENTITY): read
    # live every compute into this room's boost (logic.comfort_priority), which
    # orders its demand and votes inside their own tier. Static wiring, like
    # the Safety priority sensor.
    comfort_priority_entity: str | None = None
    # This SENSOR's reporting contract, as configured (durations in minutes,
    # or None when the room's cadence is unknown; the basis defaults to
    # unknown). Read once into the resolved freshness window and evidence
    # contract; kept raw here because config is not validated on the way in.
    report_interval: Any = None
    max_age: Any = None
    startup_grace: Any = None
    evidence_basis: Any = None
    sample_timestamp_attribute: Any = None
    sample_sequence_attribute: Any = None
    # Optional freeze floor / overheat ceiling (ZONE_FLOOR_LOW/HIGH), system
    # unit, acting only while the room is disabled. None = not configured; a
    # stored value that is not a finite number is none too.
    floor_low: float | None = None
    floor_high: float | None = None
    # This room's own uneven drift (ZONE_DRIFT_COOLER_BY/WARMER_BY), from
    # config, clamped into the unit profile's engage_bounds on load. None =
    # not set (or not a finite number): that side falls through.
    drift_cooler_by: float | None = None
    drift_warmer_by: float | None = None
    # This room's own fan boost limits (ZONE_FAN_BOOST_MIN/MAX), from config: speeds
    # as the head writes them, or None. Read into the head's ladder (fan_ladder.py),
    # where a speed the head doesn't list is not applied.
    fan_boost_min: str | None = None
    fan_boost_max: str | None = None
    # Dual setpoint (ZONE_DUAL_SETPOINT), from config; only a stored True opts
    # in. Then target_low / target_high are its Heat to and Cool to, set
    # through the room's heat-to and cool-to numbers (None until the pair
    # settles at a start), and target is their midpoint, kept in step by every
    # range write.
    dual: bool = False
    target_low: float | None = None
    target_high: float | None = None
    # The options flow's one-shot handoff for this room ({"seed_range": True}
    # when it was just switched on, {"target": t} when just switched off),
    # taken when the coordinator is built and read once by the numbers.
    handoff: dict[str, Any] | None = None
    # A restored range that no longer fit and was re-centered: the room's
    # detail says so until the range is next written.
    range_note: str | None = None
    # Head type (ZONE_HEAD_TYPE), from config; only a stored "cloud" or
    # "generic" opts in, and the coordinator turns an ESPHome head back to
    # local. A cloud or generic room's
    # drive offset (in drive_offset_unit, the unit it was set in, if stored)
    # and its write interval and confirm wait (seconds), as stored (None = the
    # default); resolved with the head type, the offset into the system unit.
    head_type: str = HEAD_TYPE_LOCAL
    drive_offset: float | None = None
    drive_offset_unit: str | None = None
    write_interval: float | None = None
    confirm_wait: float | None = None
    # Allow Dry mode (ZONE_ALLOW_DRY), from config; only a stored True opts in.
    allow_dry: bool = False
    # Leave the head on at target (ZONE_LEAVE_ALONE, beta), from config; only a stored True
    # opts in. It acts only for a head the per-head guard allows (MXZCoordinator._leave_alone_off).
    leave_alone: bool = False
    # Door/window pause (ZONE_OPENING_*), from config: the opening entity, the
    # pause (only a stored True opts in), its delays in seconds, and its
    # notices. It acts only with both an entity and the pause on.
    opening_entity: str | None = None
    opening_pause: bool = False
    opening_open_delay: float = float(DEFAULT_OPENING_OPEN_DELAY)
    opening_close_delay: float = float(DEFAULT_OPENING_CLOSE_DELAY)
    opening_notify: bool = False
    opening_notify_service: str | None = None

    @property
    def opening_active(self) -> bool:
        """Whether this room pauses for its door/window."""
        return bool(self.opening_entity) and self.opening_pause


# A room's optional wiring, read as ``z.get(key) or None``, so an empty value
# and no key are the same room. The config flow stores None when it detects no
# vane or stage sensor, and the room page drops an empty one on save.
_OPTIONAL_WIRING_KEYS = frozenset(
    (
        ZONE_VANE_VERTICAL, ZONE_VANE_HORIZONTAL, ZONE_STAGE_SENSOR,
        ZONE_SAFETY_PRIORITY_ENTITY, ZONE_COMFORT_PRIORITY_ENTITY,
        ZONE_OPENING_ENTITY, ZONE_OPENING_NOTIFY_SERVICE,
    )
)


def _without_dual(conf: dict[str, Any]) -> dict[str, Any]:
    """The config with each room's dual setpoint key and empty wiring left out (for comparing saves)."""
    raw = conf.get(CONF_ZONES)
    if not isinstance(raw, list):
        return conf
    return {
        **conf,
        CONF_ZONES: [
            {
                k: v for k, v in z.items()
                if k != ZONE_DUAL_SETPOINT and (v or k not in _OPTIONAL_WIRING_KEYS)
            }
            if isinstance(z, dict) else z
            for z in raw
        ],
    }


def _parse_zones(
    conf: dict[str, Any],
    target_default: float,
    engage_bounds: tuple[float, float],
) -> list[Zone]:
    """Build the ordered Zone list from the entry's rooms (``settings.entry_config``).

    List order is standoff priority. ``engage_bounds`` clamps a room's own
    uneven drift, exactly as it clamps the global sides.
    """
    raw = conf.get(CONF_ZONES) or []
    zones = [
        Zone(
            index=i,
            slug=zone_slug(i),
            name=_zone_name(z, i),
            climate_id=z[ZONE_CLIMATE],
            sensor_id=z[ZONE_SENSOR],
            vane_vertical_id=z.get(ZONE_VANE_VERTICAL) or None,
            vane_horizontal_id=z.get(ZONE_VANE_HORIZONTAL) or None,
            stage_sensor_id=z.get(ZONE_STAGE_SENSOR) or None,
            target=target_default,
            hands_off=z.get(ZONE_HANDS_OFF) is True,
            vote_basis=(
                VOTE_BASIS_ACTION
                if z.get(ZONE_HANDS_OFF_VOTE_BASIS) == VOTE_BASIS_ACTION
                else VOTE_BASIS_MODE
            ),
            safety_priority_entity=z.get(ZONE_SAFETY_PRIORITY_ENTITY) or None,
            comfort_priority_entity=z.get(ZONE_COMFORT_PRIORITY_ENTITY) or None,
            report_interval=z.get(ZONE_REPORT_INTERVAL),
            max_age=z.get(ZONE_MAX_AGE),
            startup_grace=z.get(ZONE_STARTUP_GRACE),
            evidence_basis=z.get(ZONE_EVIDENCE_BASIS),
            sample_timestamp_attribute=z.get(ZONE_SAMPLE_TIMESTAMP_ATTR),
            sample_sequence_attribute=z.get(ZONE_SAMPLE_SEQUENCE_ATTR),
            floor_low=_finite(z.get(ZONE_FLOOR_LOW)),
            floor_high=_finite(z.get(ZONE_FLOOR_HIGH)),
            drift_cooler_by=_drift_side(
                z.get(ZONE_DRIFT_COOLER_BY),
                *engage_bounds,
                f'"Let it get cooler by" for {_zone_name(z, i)}',
            ),
            drift_warmer_by=_drift_side(
                z.get(ZONE_DRIFT_WARMER_BY),
                *engage_bounds,
                f'"Let it get warmer by" for {_zone_name(z, i)}',
            ),
            fan_boost_min=_stored_speed(z.get(ZONE_FAN_BOOST_MIN)),
            fan_boost_max=_stored_speed(z.get(ZONE_FAN_BOOST_MAX)),
            dual=z.get(ZONE_DUAL_SETPOINT) is True,
            head_type=(
                z[ZONE_HEAD_TYPE] if z.get(ZONE_HEAD_TYPE) in OFFSET_HEAD_TYPES
                else HEAD_TYPE_LOCAL
            ),
            drive_offset=_finite(z.get(ZONE_DRIVE_OFFSET)),
            drive_offset_unit=z.get(ZONE_DRIVE_OFFSET_UNIT),
            write_interval=_finite(z.get(ZONE_WRITE_INTERVAL)),
            confirm_wait=_finite(z.get(ZONE_CONFIRM_WAIT)),
            allow_dry=z.get(ZONE_ALLOW_DRY) is True,
            leave_alone=z.get(ZONE_LEAVE_ALONE) is True,
            opening_entity=z.get(ZONE_OPENING_ENTITY) or None,
            opening_pause=z.get(ZONE_OPENING_PAUSE) is True,
            opening_open_delay=bounded(
                _stored_number(
                    z.get(ZONE_OPENING_OPEN_DELAY), f'"Open delay" for {_zone_name(z, i)}'
                ),
                DEFAULT_OPENING_OPEN_DELAY, OPENING_OPEN_DELAY_BOUNDS,
            ),
            opening_close_delay=bounded(
                _stored_number(
                    z.get(ZONE_OPENING_CLOSE_DELAY), f'"Close delay" for {_zone_name(z, i)}'
                ),
                DEFAULT_OPENING_CLOSE_DELAY, OPENING_CLOSE_DELAY_BOUNDS,
            ),
            opening_notify=z.get(ZONE_OPENING_NOTIFY) is True,
            opening_notify_service=z.get(ZONE_OPENING_NOTIFY_SERVICE) or None,
        )
        for i, z in enumerate(raw)
    ]
    return zones


# ---------------------------------------------------------------------------
# The last real mode change, kept across reloads and restarts
# ---------------------------------------------------------------------------
# The room state store's ``mode`` section, and for one release also its own
# small storage file per config entry as before, written whenever the shared
# mode changes (and when a room's run takes over a mode votes chose) and read
# once per setup. A Store, not the shared mode select's restore data: restore data
# reaches disk only at shutdown and every 15 minutes, so a crash soon after a
# change would forget it; a disabled select restores nothing at all; and it
# restores only after the first plan has been computed. Times are wall-clock
# UTC epoch seconds, the only clock that means anything to the next process.
#
# What the record holds, and how a start reads it, is resume.py's (ModeRecord,
# mode_record).
MODE_CHANGE_STORE_VERSION = 1


def _mode_change_store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, Any]]:
    """This entry's store, one instance per Home Assistant run.

    Shared by every coordinator incarnation of the entry, so a reload reads a
    change that is still waiting to be written (Store serves pending data).
    """
    stores: dict[str, Store[dict[str, Any]]] = hass.data.setdefault(
        f"{DOMAIN}_mode_change_stores", {}
    )
    if entry_id not in stores:
        stores[entry_id] = Store(
            hass, MODE_CHANGE_STORE_VERSION, f"{DOMAIN}.{entry_id}.mode_change"
        )
    return stores[entry_id]


async def async_load_mode_record(
    hass: HomeAssistant, entry_id: str, fallback: dict[str, Any] | None = None
) -> ModeRecord:
    """The entry's record of the shared mode and its last real change.

    The record's own file, or ``fallback`` (the room state store's copy) when
    there is no file: for one release the file is written beside the store, so
    an earlier release finds it after a rollback and its writes win here.
    ``resume.mode_record`` reads it; an unreadable change time counts as a
    change made now, and is reported.
    """
    return (await async_load_mode_records(hass, entry_id, fallback))[0]


async def async_load_mode_records(
    hass: HomeAssistant, entry_id: str, fallback: dict[str, Any] | None = None
) -> tuple[ModeRecord, tuple[float, str, tuple[str, ...]] | None]:
    """:func:`async_load_mode_record`, and finish-first's wait clock kept in the same record
    (``resume.finish_wait_record``)."""
    stored = await _mode_change_store(hass, entry_id).async_load()
    if stored is None:
        stored = fallback
    wait = finish_wait_record(stored)
    record, unreadable = mode_record(stored, dt_util.utcnow().timestamp())
    if unreadable:
        _LOGGER.warning(
            "MXZ: the stored time of the last mode change is unreadable (%r); "
            "holding the next cool/heat change for the full window",
            stored,
        )
    return record, wait


async def async_load_last_mode_change(hass: HomeAssistant, entry_id: str) -> float | None:
    """The stored time of the last real mode change, or None if there is none."""
    return (await async_load_mode_record(hass, entry_id)).changed_at


async def async_remove_last_mode_change(hass: HomeAssistant, entry_id: str) -> None:
    """Delete a removed entry's record; a re-added entry starts with none."""
    await _mode_change_store(hass, entry_id).async_remove()
    hass.data.get(f"{DOMAIN}_mode_change_stores", {}).pop(entry_id, None)


# ---------------------------------------------------------------------------
# Door/window pause, kept across reloads and restarts
# What an entry saves in the system unit, by how it follows a °F/°C switch.
_SAVED_TEMPERATURES = (
    CONF_CLAMP_MIN,
    CONF_CLAMP_MAX,
    CONF_ECO_HEAT_MIN,
    CONF_ECO_COOL_MAX,
    CONF_HEAT_LOCKOUT_FLOOR,
    CONF_COOL_LOCKOUT_CEILING,
    CONF_CHANGEOVER_HEAT_ABOVE,
    CONF_CHANGEOVER_COOL_BELOW,
)
_SAVED_DRIFTS = (CONF_ENGAGE_DEADBAND, CONF_ECO_DRIFT, CONF_DRIFT_COOLER_BY, CONF_DRIFT_WARMER_BY)
_SAVED_ROOM_DRIFTS = (ZONE_DRIFT_COOLER_BY, ZONE_DRIFT_WARMER_BY)


def _convert_saved_temps(
    hass: HomeAssistant, entry: ConfigEntry, saved_in: str, unit: str
) -> None:
    """Move what the entry saved in the system unit from ``saved_in`` to ``unit``.

    A room's target converts where it restores (number.py), and can only be held
    to a range in the same unit. A floor runs a disabled room's head, and a
    lockout or Away limit decides what a room may do, so none can be read in the
    wrong one. Temperatures land on the target step. Differences, a room's own
    uneven drift among them, only scale, onto the step of the drift box, so Mode
    switch threshold keeps its place against Allowed drift. Their unit goes in the
    same write (``CONF_SAVED_TEMP_UNIT``), so a crash can't convert them twice. A
    floor and a drift are held to the new unit's range. With nothing saved and no
    unit on record there is nothing to record; a unit on record always moves, or
    the next save would convert again.
    """
    celsius = unit == UnitOfTemperature.CELSIUS
    profile = unit_profile(celsius)
    step = profile["target_step"]
    drift_min, drift_max = profile["engage_bounds"]
    low_min, low_max, high_min, high_max = FLOOR_RANGE_C if celsius else FLOOR_RANGE_F
    floors = {ZONE_FLOOR_LOW: (low_min, low_max), ZONE_FLOOR_HIGH: (high_min, high_max)}

    def moved(value: Any) -> Any:
        return target_in_unit(value, saved_in, unit, step) if finite_number(value) else value

    def scaled(value: float) -> float:
        return snap_to_step(offset_in_unit(value, saved_in, celsius), drift_min / 2)

    def field(key: str, value: Any) -> Any:
        if key in _SAVED_TEMPERATURES:
            return moved(value)
        if not finite_number(value):
            return value
        if key in (CONF_DEMAND_THRESHOLD, CONF_FINISH_DISTANCE):
            return scaled(value)
        if key in _SAVED_DRIFTS:
            return min(max(scaled(value), drift_min), drift_max)
        return value

    def room(zone: Any) -> Any:
        if not isinstance(zone, dict):
            return zone
        out = dict(zone)
        for key, (low, high) in floors.items():
            if finite_number(out.get(key)):
                out[key] = min(max(moved(out[key]), low), high)
        for key in _SAVED_ROOM_DRIFTS:
            if finite_number(out.get(key)):
                out[key] = min(max(scaled(out[key]), drift_min), drift_max)
        return out

    def section(values: Any) -> dict[str, Any]:
        out = {k: field(k, v) for k, v in values.items()}
        if isinstance(out.get(CONF_ZONES), list):
            out[CONF_ZONES] = [room(zone) for zone in out[CONF_ZONES]]
        return out

    data, options = one_home(entry.data, entry.options)
    conf = {**data, **options}
    zones = conf.get(CONF_ZONES)
    if (
        CONF_SAVED_TEMP_UNIT not in conf
        and not any(
            finite_number(conf.get(key))
            for key in (*_SAVED_TEMPERATURES, CONF_DEMAND_THRESHOLD, CONF_FINISH_DISTANCE, *_SAVED_DRIFTS)
        )
        and not any(
            isinstance(zone, dict) and finite_number(zone.get(key))
            for zone in (zones if isinstance(zones, list) else ())
            for key in (*floors, *_SAVED_ROOM_DRIFTS)
        )
    ):
        return
    hass.config_entries.async_update_entry(
        entry, data={**section(data), CONF_SAVED_TEMP_UNIT: unit}, options=section(options)
    )


@callback
def async_keep_saved_temps_in_unit(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Before a load: an entry that has been through a switch follows the next one.

    An entry that hasn't has no unit on record. Its first switch is found when a
    room's target restores (``MXZCoordinator.note_saved_unit``).
    """
    saved_in = entry_config(entry).get(CONF_SAVED_TEMP_UNIT)
    unit = str(hass.config.units.temperature_unit)
    if saved_in in (UnitOfTemperature.CELSIUS, UnitOfTemperature.FAHRENHEIT) and saved_in != unit:
        _convert_saved_temps(hass, entry, saved_in, unit)


# ---------------------------------------------------------------------------
# Coordinator
# ---------------------------------------------------------------------------
class MXZCoordinator(DataUpdateCoordinator[Plan | None]):
    """Owns the decision state, drives the heads, and self-heals drift."""

    config_entry: ConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        record: ModeRecord | None = None,
        openings: dict[str, Any] | None = None,
        saved: SavedState | None = None,
        wait: tuple[float, str, tuple[str, ...]] | None = None,
    ) -> None:
        """Initialise from the config entry (data) and options (tunables).

        ``record`` is the entry's stored mode record (``async_load_mode_record``):
        the wall-clock time of the last real mode change, and the shared mode
        as last written. None is no record. ``openings`` is the entry's stored
        door/window record (``openings.async_load_openings``), by head.
        ``saved`` is the rest of the entry's room state store
        (``room_state.async_load_room_state``); None is none. ``wait`` is
        finish-first's wait clock kept in the mode record
        (``async_load_mode_records``); None is none.
        """
        # Home Assistant's own request debouncer, made here so the delivery
        # queue holds it without reaching into the base class.
        debouncer: Debouncer[Any] = Debouncer(
            hass,
            _LOGGER,
            cooldown=REQUEST_COOLDOWN,
            immediate=REQUEST_REFRESH_DEFAULT_IMMEDIATE,
        )
        super().__init__(
            hass,
            _LOGGER,
            name="MXZ Plan",
            update_interval=None,  # all updates are event/heartbeat-driven, not polled
            config_entry=entry,
            request_refresh_debouncer=debouncer,
        )
        # The one clock every hold, wait, time limit and rate limit reads, and
        # every wait is armed on (see clock.py).
        self.clock = Clock(hass)
        conf: dict[str, Any] = entry_config(entry)

        # Operate in the HA system temperature unit. The °F profile reproduces
        # every legacy default exactly; a °C system gets clean metric defaults,
        # a 1° setpoint band, metric eco edges, and 0.5° display resolution.
        self.temp_unit: str = hass.config.units.temperature_unit
        self.celsius: bool = self.temp_unit == UnitOfTemperature.CELSIUS
        self._profile: dict[str, Any] = unit_profile(self.celsius)
        _defaults: dict[str, Any] = self._profile["defaults"]
        self.target_default: float = self._profile["target_default"]
        self.target_step: float = self._profile["target_step"]
        self.setpoint_band: float = self._profile["setpoint_band"]
        self.fan_up_at: tuple[float, ...] = self._profile["fan_up_at"]
        self.fan_down_at: tuple[float, ...] = self._profile["fan_down_at"]

        # Ordered zone list (index 0 = highest standoff priority). Each zone
        # carries its head/sensor/vane ids plus its target/enable.
        self.zones: list[Zone] = _parse_zones(
            conf, self.target_default, self._profile["engage_bounds"]
        )
        # This coordinator's start, on the wall clock: a room sensor's grace
        # (see the freshness below) and a cloud head with no state count from it.
        self._started_ts: float = dt_util.utcnow().timestamp()
        # Each room's head driver, local or cloud (see heads.HeadDrivers). It
        # settles each room's head type now, before anything reads it.
        self.heads = HeadDrivers(self, entry.entry_id, self.zones, self._started_ts)
        self.dual_min_gap: float = self._profile["dual_min_gap"]
        handoffs: dict[tuple[str, str], dict[str, Any]] = hass.data.setdefault(
            DUAL_HANDOFF_KEY, {}
        )
        for zone in self.zones:
            zone.handoff = handoffs.pop((entry.entry_id, zone.climate_id), None)
        # A dual room's restored edges until both have arrived (see
        # offer_range_restore): {slug: {is_low: value or None}}.
        self._range_offers: dict[str, dict[bool, float | None]] = {}
        # Rooms whose target number is being written to adopt a change made at
        # their head (_perform_adopt_step), so _stamp_target records "head".
        self._adopting_target: set[str] = set()
        # Adopt holds whose end is writing to their room (_async_adopt_head_change). Those writes
        # are one change: a compute asked for meanwhile waits for the end's own
        # (async_request_refresh).
        self._adopt_writes = 0
        # The config this coordinator was built from, so a save that only
        # switches rooms to or from a dual setpoint can be told apart from
        # every other change (see async_switch_dual_in_place).
        self._built_conf: dict[str, Any] = copy.deepcopy(conf)
        # Adds a room's heat-to and cool-to numbers after setup (set by the
        # number platform).
        self.add_range_numbers: Callable[[Zone], None] | None = None
        self.notify_service: str | None = conf.get(CONF_NOTIFY_SERVICE) or None

        # Unit-dependent tunables fall back to the system-unit profile default;
        # unit-free ones (hysteresis seconds, resting bias, fan boost) keep their
        # plain DEFAULT_*.
        self._read_saved_tunables(conf)
        self.hysteresis: int = conf.get(CONF_MODE_HYSTERESIS, DEFAULT_MODE_HYSTERESIS)
        # Finish-first's longest wait, in seconds (planner.cut_in).
        self.finish_wait: float = 60.0 * _finish_wait_minutes(conf.get(CONF_FINISH_WAIT))
        # How long a lost head's last-known vote still counts, in seconds.
        # Blank (no key) is the default; a stored value is clamped into the
        # UI's bounds, and one that isn't a finite number reads as blank.
        self.lost_vote_ttl: float = 60.0 * _lost_vote_minutes(conf.get(CONF_LOST_VOTE_TTL))
        # How long an on/off Comfort priority entity's "on" counts, in seconds
        # by its own last_changed; None = no limit (a stored 0). Blank is the
        # default, read like the lost-vote limit above.
        self.comfort_stale_after: float | None = _comfort_stale_seconds(
            conf.get(CONF_COMFORT_STALE_HOURS)
        )
        # How long an action-basis vote still counts after its head stops
        # running, in seconds (see logic.HeadSight.action_vote).
        self.action_vote_hold: float = float(ACTION_VOTE_HOLD)
        self.clamp_min: float = float(conf.get(CONF_CLAMP_MIN, _defaults[CONF_CLAMP_MIN]))
        self.clamp_max: float = float(conf.get(CONF_CLAMP_MAX, _defaults[CONF_CLAMP_MAX]))
        self.resting_mode_bias: str = conf.get(
            CONF_RESTING_MODE_BIAS, DEFAULT_RESTING_MODE_BIAS
        )
        # Optional local-weather seasonal changeover (auto-drives the lockouts).
        self.changeover_entity: str | None = conf.get(CONF_CHANGEOVER_ENTITY) or None
        # Until the source is read once, or the first hourly re-read, a start keeps the
        # lockouts it restored: a source still loading is no reading (SM-7).
        self._changeover_waiting = self.changeover_entity is not None
        # Optional external inhibit / low-power standby (grid-down, load-shed):
        # while the watched entity reads `inhibit_active_state` the coordinator
        # parks its heads at `inhibit_action` and self-restores on release.
        # Orthogonal to the enable kill-switch -> no prior state to snapshot.
        self.inhibit_entity: str | None = conf.get(CONF_INHIBIT_ENTITY) or None
        self.inhibit_active_state: str = conf.get(
            CONF_INHIBIT_ACTIVE_STATE, DEFAULT_INHIBIT_ACTIVE_STATE
        )
        self.inhibit_action: str = conf.get(
            CONF_INHIBIT_ACTION, DEFAULT_INHIBIT_ACTION
        )
        self.inhibited: bool = False
        # How a satisfied (or standoff-parked) head idles: fan_only, off, or
        # (default) off after a coil-dry fan run following active cooling. Airflow
        # only — the refrigerant valve position is the same either way.
        self.idle_action: str = conf.get(CONF_IDLE_ACTION, DEFAULT_IDLE_ACTION)
        self.coil_dry_seconds: float = 60.0 * float(
            conf.get(CONF_COIL_DRY_MINUTES, DEFAULT_COIL_DRY_MINUTES)
        )
        # Per-head memory of the last ACTIVE mode we commanded (mode, ts),
        # re-stamped every apply cycle while running — so the timestamp reads
        # as "when conditioning stopped". Drives the off_after_dry dwell.
        # Monotonic, like the mode-change dwell: a wall-clock step must not
        # cut the coil-dry wait short or stretch it. In memory only.
        self._last_active: dict[str, tuple[str, float]] = {}
        # Delta-proportional fan boost (overrides the firmware's weak "auto").
        # Adopt a setpoint or on/off set at a head instead of writing over it.
        self.accept_head_changes: bool = bool(
            conf.get(CONF_ACCEPT_HEAD_CHANGES, DEFAULT_ACCEPT_HEAD_CHANGES)
        )
        self.fan_boost_enable: bool = bool(
            conf.get(CONF_FAN_BOOST_ENABLE, DEFAULT_FAN_BOOST_ENABLE)
        )
        self.fan_boost_max: str = conf.get(CONF_FAN_BOOST_MAX, DEFAULT_FAN_BOOST_MAX)
        # Fan boost and the manual fan hold, per head (fan_hold.py).
        self.fan = FanHold(self)
        # Each room's last request and last run change, shown on its thermostat. Not stored.
        self.changes = ChangeLog()

        # Engage latch (decision state, like the fan's rung): "" = coasting, cool|heat
        # = mid-run toward target (the head may still be parked in fan_only by a
        # shared-mode mismatch; the run resumes when the mode returns). Seeded
        # from the head only with restored zone AND coordinator ON intent.
        # Construction and first live enable have no prior run to adopt.
        self._away_changed = False
        self._engage_latch: dict[str, str] = {zone.slug: "" for zone in self.zones}
        self.restored_coordinator_on = False
        # None = head evidence unknown; "" = known idle; cool/heat = observed
        # run awaiting a usable sensor. Keep that observation across our own
        # sensor-failure park, without changing the ordinary dropout policy.
        self._startup_resume: dict[str, str | None] = {}
        # Leave the head on at target (decision state, like the engage latch): the mode each
        # room is left alone in, and the rooms whose head the plan keeps in a person's fan_only
        # (planner.decide). In memory only: a start rebuilds it from the heads (planner.left_alone),
        # and it is forgotten when the Coordinator switch changes or a fixed standby park
        # begins, so neither relights a head.
        self._left_alone: dict[str, str] = {}
        self._kept_fan_only: frozenset[str] = frozenset()
        # The plan may wait for a missing head. A trip still belongs to the
        # run that triggered it until a visible report settles that run.
        self._overrun_modes: dict[str, str] = {}
        self._park_reasons: dict[str, str] = {}
        # Rooms disabled only by MXZ's own mirror of an off pressed at their head (Accept changes
        # made at the head), until their enable is written again (set_room_enable).
        self._disabled_at_head: set[str] = set()
        # Rooms whose enable switch is being written to adopt a change made at their head
        # (_perform_adopt_step), so set_room_enable knows the disable is MXZ's mirror.
        self._adopting_enable: set[str] = set()
        # The never-off guard every call to a head passes (never_off.py): MXZ turns off no
        # running head in a room with Leave the head on at target unless a person asked or a
        # safety rule acts.
        self.never_off = NeverOff(
            clock=self.clock, wall=lambda: dt_util.utcnow().isoformat(),
            facts=self._park_facts, kept_on=self._kept_on,
        )
        # Hands-off rooms (opted in, disabled) whose off has LANDED: the head
        # was seen off with none of our other commands still in flight. From
        # then on the coordinator leaves that head alone — nothing tells a
        # person's later change from an off that never arrived, so the line is
        # drawn at the first off seen. A disabled hands-off room NOT in here is
        # still parking, and its off is re-sent every cycle, a rejected one
        # included, exactly as an opted-out room's is. Cleared when the room is
        # enabled again; restored across a restart by its enable switch.
        self._hands_off_released: set[str] = set()
        # The shared mode was last moved by hands-off votes alone. Going back
        # from it while no coordinated room calls is undoing the vote, not a
        # flip of ours, so that starts no dwell either (see _compute).
        self._mode_by_votes = False
        # Freeze floor / overheat ceiling, for a disabled room that sets one
        # (see floor.FloorGuard). Built before the seed compute below, which
        # it only shows: it decides from async_setup on. Its clear line's
        # margin is the unit's default demand threshold.
        self.floor = FloorGuard(
            self, entry.entry_id, self.zones, float(_defaults[CONF_DEMAND_THRESHOLD])
        )
        # Whether a plan has been computed since async_setup, from restored
        # inputs. The seed is not one: its shared mode is only the default.
        self.plan_ready = False

        # Vane-kick bookkeeping: heads mid-kick are skipped by _apply so the
        # plan doesn't turn them back off while the louvre is still traveling.
        # One entry per head with a kick in flight, holding that kick's task —
        # the single owner record. A kick owns its head while (and only while)
        # this maps the head to its own task.
        self._vane_kicks: dict[str, asyncio.Task[None]] = {}
        # Heads this coordinator ran up to fan_only for a kick and has not
        # parked again yet. Retirement finishes that job (see _restore_woken).
        self._vane_kick_woken: set[str] = set()
        self._vane_pending: dict[str, tuple[str, str]] = {}
        self._vane_kick_spinup: float = VANE_KICK_SPINUP
        self._vane_kick_apply: float = VANE_KICK_APPLY
        self._vane_kick_retire: float = VANE_KICK_RETIRE_TIMEOUT
        # Set once this incarnation is unloaded: it must never write again.
        self.retired: bool = False
        # Per head: what MXZ last saw of it and since when it has been out of
        # sight (see logic.HeadSight). On the monotonic clock, like the dwell:
        # a wall-clock step must not shorten or stretch the time limit (the
        # wall-clock copy is display only). In memory only: after a restart or
        # a reload a head is unknown until it is seen, timed from that start.
        # One wait for the nearest expiry (see timing.arms), and one
        # for the nearest end of a settle window (see timing.arms).
        started = self.clock()
        started_wall = dt_util.utcnow().timestamp()
        self._sight: dict[str, HeadSight] = {
            zone.climate_id: HeadSight(started, started_wall, ACTION_VOTE_SETTLE)
            for zone in self.zones
        }

        # Helper values (kept in the room state store and resumed at a start,
        # set through the switch/select entities). Kill-switch defaults OFF for
        # safety. Per-zone target/enable live on the Zone objects.
        self.coordinator_enable: bool = False
        self.eco_idle: bool = False
        self.heat_lockout: bool = False
        self.cool_lockout: bool = False
        self.current_shared_mode: str = MODE_COOL  # restored by the select entity
        # The shared mode as the last applied plan left it (_write_back_mode), which is the mode
        # the heads were planned in. A person's pick on the select changes current_shared_mode
        # and not this, so the next decision reads each head against the mode it was planned in
        # (planner.planned_mode). None while no plan holds the heads: until one is applied after
        # a start, and from the heads leaving the plan (_forget_left_alone) until the plan
        # drives them again (_back_in_plan), which sets it to the shared mode as it is then.
        self._planned_mode: str | None = None

        # When the last real mode change was, on the monotonic clock: an NTP
        # step correction must not be able to transiently defeat or prematurely
        # satisfy the dwell gate. A reload or restart does not restart the
        # dwell: it is timed from the stored wall-clock time of that change,
        # converted once here (a future time counts as now, see
        # mode_change_stamp). None is no change on record — a fresh install —
        # so the first decision has nothing to wait out and the plan reports
        # no time since a change (never an invented one; #6 was a ~56,000-year
        # dwell read off a 0.0 stand-in).
        record = record or ModeRecord()
        self._last_mode_change_ts: float | None = mode_change_stamp(
            record.changed_at, self.clock(), dt_util.utcnow().timestamp()
        )
        # The same change on the wall clock, written back with every record.
        self._last_mode_change_at: float | None = record.changed_at
        # Finish-first's wait clock (planner.FinishWait): kept in the record while a call for
        # the other mode waits for a run, and read back onto MXZ's clock as the hold is.
        self._finish_wait: FinishWait | None = restored_wait(
            wait, self.clock(), dt_util.utcnow().timestamp()
        )
        # The record as last written, for the room state store.
        self._mode_data: dict[str, Any] | None = record.stored()
        if wait is not None:
            self._mode_data = {**(self._mode_data or {}), **wait_keys(*wait)}
        # The shared mode resumes from the record (written at each change),
        # unless the select's restore data is newer (restore_shared_mode). So
        # does whether votes alone set it: a room's run in that mode then
        # starts the hold, as it would have without the reload or restart.
        self._mode_record = record
        if record.mode is not None:
            self.current_shared_mode = record.mode
            self._mode_by_votes = record.by_votes
        # Whether the last compute let go of an engage latch, so a room that
        # coasts through a direction flip is re-evaluated on a head that echoes
        # nothing back (see timing.arms).
        self._coasted = False
        # Allow Dry mode, per room (see dry.DryMode).
        self.dry = DryMode(self, self.zones)
        # Door/window pause, per room (see openings.OpeningPause).
        self.openings = OpeningPause(self, self.zones, openings, self._started_ts)
        # Each room's state in one store (see room_state.py). What it held at
        # this start resumes after the seed compute below; each entity's
        # restore data then wins where it is newer (store_resumes).
        saved = saved or SavedState()
        self.saved = saved
        self._resumed: set[tuple[str, str]] = set()
        self._saved_ranges: dict[str, tuple[float, float]] = {}
        self.room_state = RoomStateStore(
            hass, entry.entry_id, self.temp_unit, writable=saved.readable
        )
        self.room_state.track(SECTION_ROOMS, self._rooms_record, stamped=_without_readings)
        self.room_state.track(SECTION_SWITCHES, self._switches_record)
        self.room_state.track(SECTION_FAN, self._fan_record)
        self.room_state.track(SECTION_FLOOR, self._floor_record)
        self.room_state.track(SECTION_HEAD_WRITES, self._head_writes_record)
        self.room_state.track(SECTION_HEAD_WRITE_STATE, partial(write_state_section, write_states_of(self)))
        self.room_state.track(
            SECTION_MODE, lambda: self._mode_data, _mode_change_store(hass, entry.entry_id)
        )
        self.room_state.track(
            SECTION_OPENINGS, self.openings.stored, openings_store(hass, entry.entry_id)
        )
        # Per-sensor freshness. NOTHING about sensor health survives a reload:
        # a new coordinator re-derives each room's validity, last write time
        # and sample marker from HA state, and a write it did not witness is
        # not evidence of a current report (an existing value can be a restored
        # or cached one). So a configured room opens in `awaiting_report` with
        # exactly one bounded, visibly provisional grace period — the
        # availability tradeoff the policy makes deliberately, not knowledge of
        # pre-reload health — unless its sensor already carries a sample TIME
        # inside its maximum age, which dates itself and starts the room
        # healthy on that time. A room with no usable reading is invalid at
        # once, with no grace, as at any other time (the notice after the
        # first compute below reports what each room actually started as).
        self._freshness: dict[str, tuple[float, float]] = {}  # slug -> (max age, grace) s
        # slug -> (basis, marker attribute, marker is a time); only the
        # enforcement-capable sensors are in here, and only they have a cutoff.
        self._evidence: dict[str, tuple[str, str | None, bool]] = {}
        # The per-sensor evidence RECORD of a sample-marker source, written
        # only at an observation boundary (_observe_report) and read by every
        # compute: the last ACCEPTED marker, the time of the evidence it
        # proved, and whether an unhealthy evaluation has since spent it.
        self._sample_marker: dict[str, float] = {}
        self._evidence_ts: dict[str, float] = {}
        self._evidence_spent: set[str] = set()
        self._health: dict[str, str] = {}
        # slug -> the window (s) a stale room's last report ran out: its
        # maximum age, or its startup grace when no report was witnessed.
        self._stale_window: dict[str, float] = {}
        self._grace_until: dict[str, float] = {}
        self._fresh_deadline: dict[str, float] = {}
        self._unhealthy_logged: set[str] = set()
        # A short dropout mid-run (logic.dropout_hold): each room's last good reading, and the
        # end of a hold of it under way. The room state store keeps the last good reading, so
        # a room with no usable reading at a reload or restart, whose head is running, holds it
        # from the start. SensorDropout keeps that cutoff through brief returns.
        self._dropouts = {zone.slug: SensorDropout() for zone in self.zones}
        self._last_good: dict[str, float] = {}
        self._held_until: dict[str, float] = {}
        self._awaiting_start_mode: dict[str, Zone] = {}
        # The heads a report showed with no mode and whose mode no decision has read since.
        # The compute that next reads a mode knows the head is back from an outage, however
        # short (``RoomInput.back``), and its decision takes the head out.
        self._away: set[str] = set()
        # Set up before HA is running, a room sensor can be missing, unavailable
        # or unknown only because its integration is still loading. The room is
        # out of demand at once, as always; only its "no usable reading"
        # WARNING waits for the post-start recompute (_on_startup_timer), which
        # logs it then if it still applies. A reload while running warns at once.
        self._set_up_running = hass.state is CoreState.running
        self._startup_quiet = startup_quiet(running=self._set_up_running, startup_ran=False)
        self._quiet_unusable: set[str] = set()
        self._arm_freshness(self._started_ts)
        for zone in self.zones:
            self._observe_reading(zone, self.hass.states.get(zone.sensor_id), self._started_ts, None)
        self._setup_reports: list[Event[EventStateChangedData]] | None = []
        self._unsubs: list[Any] = []
        # When each head's last heal notice went out (monotonic), for the hourly limit.
        self._heal_notice_at: dict[str, float] = {}
        # State callbacks may run inside a service call or one loop turn later.
        # Keep the current decision, while each delivery slot separately owns
        # its head's applicable action until those pending reports are dispatched.
        self._applying_plan: Plan | None = None
        # Each delivery listener and the head of the room it shows (None: every room).
        self._delivery_listeners: dict[Callable[[], None], str | None] = {}
        # The rooms published since the last flush (None: every room), and the flush.
        self._unpublished: set[str | None] = set()
        self._publish_task: asyncio.Task[None] | None = None
        self.deliveries = DeliveryQueue(self, debouncer, super().async_request_refresh)
        # MXZ's memory of its mode and setpoint writes, by head and field. The room
        # state store keeps it, so a reload or a restart keeps what a head may still
        # report (_resume).
        self._head_writes: dict[str, dict[str, HeadWriteMemory]] = {}
        # What moved at each head since its adopt timer was armed: "mode", "setpoint".
        self._adopt_moved: dict[str, set[str]] = {}
        # A turn-on witnessed before the head went offline still needs a decision.
        # The timer may expire while it is away. Its next report resumes the wait.
        self._turn_on_waits: set[str] = set()
        self._resume(saved)
        if self._freshness:
            # The seed plan includes any startup hold from the room store.
            starts = [self._health[slug] for slug in self._freshness]
            _LOGGER.info(
                "MXZ: sensor health is not retained across a reload; %d room(s) "
                "are provisionally eligible until their first witnessed report "
                "or the end of their startup grace, %d room(s) start healthy "
                "on a sample time already in Home Assistant that is inside their "
                "maximum age, %d room(s) hold their last reading, and "
                "%d room(s) have no usable reading and are "
                "rejected at once, with no grace",
                starts.count(HEALTH_AWAITING),
                starts.count(HEALTH_HEALTHY),
                starts.count(HEALTH_HOLDING),
                starts.count(HEALTH_INVALID),
            )

    def _arm_freshness(self, started: float) -> None:
        """Resolve each sensor's evidence contract and window; open its grace.

        A room is enforcement-capable only when BOTH halves of the approved
        configuration are present: a trusted evidence basis, and a maximum age
        (its own or the one its cadence derives). Either half alone is an
        unknown cadence — age shown, nothing enforced — because a duration
        describes how often a source promises to write, and a basis is what
        says a write is a report at all. An invalid profile — a duration that
        is not a finite positive number, or a maximum age shorter than the
        interval — is reported once and is no profile at all: nothing in it is
        rounded, raised or read past into a cutoff nobody asked for.
        """
        for zone in self.zones:
            window = freshness_window(
                report_interval=zone.report_interval,
                max_age=zone.max_age,
                startup_grace=zone.startup_grace,
            )
            configured = (zone.report_interval, zone.max_age, zone.startup_grace)
            if window is None:
                if any(value is not None for value in configured):
                    _LOGGER.warning(
                        "MXZ: %s sensor %s has no usable reporting interval or "
                        "maximum age (interval, maximum age, grace = %s): that "
                        "is not a freshness profile, so nothing of it is "
                        "enforced; the sensor's age is shown but never enforced",
                        zone.name,
                        zone.sensor_id,
                        configured,
                    )
                continue
            contract = evidence_contract(
                basis=zone.evidence_basis,
                sample_timestamp_attribute=zone.sample_timestamp_attribute,
                sample_sequence_attribute=zone.sample_sequence_attribute,
            )
            if contract is None:
                _LOGGER.warning(
                    "MXZ: %s sensor %s has a maximum age but no trusted evidence "
                    "basis (%s); its age is shown but never enforced. A source "
                    "gets a cutoff only when its own contract says every write "
                    "is a current reading, or it publishes an advancing sample "
                    "marker",
                    zone.name,
                    zone.sensor_id,
                    zone.evidence_basis,
                )
                continue
            self._evidence[zone.slug] = contract
            max_age, grace = (window[0] * 60.0, window[1] * 60.0)
            self._freshness[zone.slug] = (max_age, grace)
            self._grace_until[zone.slug] = started + grace

    # -- lifecycle ----------------------------------------------------------
    @callback
    def observe_inputs(self) -> None:
        """Watch from the initial read, before platform setup can yield to another report.

        The first plan reads these observations after restore. The entry owns the
        listeners so they also go away if platform setup fails.
        """
        # Some versions defer the keyed state helpers by one loop turn.
        # Observe presses and sensor evidence in write order, before delivery
        # can acquire a lock and judge a new state with the previous evidence.
        heads = {z.climate_id for z in self.zones if z.leave_alone}
        sensors = {z.sensor_id for z in self.zones}

        @callback
        def sensor(data: Mapping[str, Any]) -> bool:
            return data["entity_id"] in sensors

        @callback
        def watched(data: Mapping[str, Any]) -> bool:
            entity_id = data["entity_id"]
            return entity_id in heads or entity_id in self._awaiting_start_mode or entity_id in sensors

        @callback
        def changed(event: Event[EventStateChangedData]) -> None:
            entity_id = event.data["entity_id"]
            if self.retired:
                return
            if entity_id in sensors:
                self._observe_input(event)
            if entity_id in self._awaiting_start_mode:
                self._start_mode(self._awaiting_start_mode[entity_id], event.data.get("new_state"))
            if entity_id in heads:
                if self._setup_reports is None:
                    self._on_head_change(event)
                else:
                    self._setup_reports.append(event)

        self.config_entry.async_on_unload(
            self.hass.bus.async_listen(EVENT_STATE_CHANGED, changed, event_filter=watched)
        )
        # Keep HA's normal refresh scheduling separate from the observation.
        # A queued delivery may still be publishing the plan that it just applied.
        self.config_entry.async_on_unload(
            async_track_state_change_event(self.hass, sensors, self._on_input_change)
        )
        if self._freshness:
            # Only rooms with a cutoff need unchanged reports.
            self.config_entry.async_on_unload(
                self.hass.bus.async_listen(EVENT_STATE_REPORTED, self._on_input_report, event_filter=sensor)
            )

    async def async_setup(self) -> None:
        """Wire up listeners and run the first compute/apply."""
        for zone in self.zones:
            if zone.dual and zone.target_low is None:
                # An edge that never restored (its number disabled in the
                # registry, say): settle the pair now, seeded, so the room
                # never advertises a range it doesn't have.
                self._settle_range(zone)
            if zone.handoff is not None:
                # Just switched to or from a dual setpoint: a fresh decision,
                # exactly as a target write makes one (the switches have
                # restored by now, so this sees the room's real state).
                self.reset_engage_latch(zone.slug)
                zone.handoff = None
        # Every value is settled now: the store writes it, and each change after.
        self.room_state.go_live()
        self._unsubs.append(self.async_add_listener(self.room_state.changed))
        self._unsubs.append(
            self.hass.bus.async_listen(EVENT_HOMEASSISTANT_FINAL_WRITE, self.room_state.async_final_write)
        )
        self.floor.start()  # the switches have restored by now
        self.openings.start()
        self.heads.start()  # the write memory restored in __init__
        # Reconcile the initial state first. A press during platform restore
        # belongs to the new start, after its switches and write memory settle.
        reports, self._setup_reports = self._setup_reports or [], None
        initial: dict[str, State | None] = {}
        for event in reports:
            initial.setdefault(event.data["entity_id"], event.data.get("old_state"))
        self._head_writes_started(initial)
        for event in reports:
            self._on_head_change(event)
        self._resume_mirrors()
        other_heads = [z.climate_id for z in self.zones if not z.leave_alone]
        if other_heads:
            self._unsubs.append(async_track_state_change_event(self.hass, other_heads, self._on_head_change))
        if (unsub := self.heads.track_reports()) is not None:
            self._unsubs.append(unsub)
        self._unsubs.append(
            async_track_time_interval(
                self.hass, self._on_heartbeat, timedelta(seconds=HEARTBEAT)
            )
        )
        # Keep the mxz_recompute event so the echavet proxy companion can poke us.
        self._unsubs.append(
            self.hass.bus.async_listen(EVENT_RECOMPUTE, self._on_recompute_event)
        )
        self._unsubs.append(
            self.hass.bus.async_listen(EVENT_CORE_CONFIG_UPDATE, self._on_core_config_update)
        )
        # Optional local-weather seasonal changeover: re-read on the weather entity's
        # own updates + hourly, and drive the lockout switches from it.
        if self.changeover_entity:
            self._unsubs.append(
                async_track_state_change_event(
                    self.hass, [self.changeover_entity], self._on_changeover_change
                )
            )
            self._unsubs.append(
                async_track_time_interval(
                    self.hass,
                    self._on_changeover_timer,
                    timedelta(minutes=CHANGEOVER_INTERVAL_MINUTES),
                )
            )
            self.hass.async_create_task(self._evaluate_changeover())
        # Optional external inhibit / low-power standby: re-read on the watched
        # entity's own updates and evaluate the initial state.
        if self.inhibit_entity:
            self._unsubs.append(
                async_track_state_change_event(
                    self.hass, [self.inhibit_entity], self._on_inhibit_change
                )
            )
            if self.inhibit_action == INHIBIT_ACTION_ECO:
                # Seed the first plan in the band already in force at startup.
                self.inhibited = self._read_inhibit()
            else:
                self.hass.async_create_task(self._evaluate_inhibit())
        # React to a safety-priority sensor immediately rather than waiting
        # for the next unrelated temp report/heartbeat.
        safety_entities = _distinct(zone.safety_priority_entity for zone in self.zones)
        if safety_entities:
            self._unsubs.append(
                async_track_state_change_event(
                    self.hass, safety_entities, self._on_safety_change
                )
            )
        # And to a Comfort priority entity, the same way.
        comfort_entities = _distinct(zone.comfort_priority_entity for zone in self.zones)
        if comfort_entities:
            self._unsubs.append(
                async_track_state_change_event(
                    self.hass, comfort_entities, self._on_comfort_change
                )
            )
        # A door/window reading pauses or resumes its room: react at once,
        # then the delay wakeups (OpeningPause.dues, timing.arms) take it from there.
        openings = _distinct(zone.opening_entity for zone in self.zones if zone.opening_active)
        if openings:
            self._unsubs.append(
                async_track_state_change_event(
                    self.hass, openings, self.openings.on_change
                )
            )
        self._unsubs.append(async_at_start(self.hass, self._on_ha_start))
        self._arm_hold_end_timer()  # a hold carried over from the last run
        await self.async_refresh()

    def _read_saved_tunables(self, conf: dict[str, Any]) -> None:
        """Read the tunables a °F/°C switch converts, from a load or a first switch."""
        _defaults: dict[str, Any] = self._profile["defaults"]
        self.demand_threshold: float = conf.get(
            CONF_DEMAND_THRESHOLD, _defaults[CONF_DEMAND_THRESHOLD]
        )
        # Re-engage drift: clamped to the unit profile's sane range so a
        # hand-edited or legacy value can't collapse the coast window or park
        # rooms degrees off target. The UI enforces the same bounds. One that
        # isn't a finite number is the unit's default: setup must not fail on
        # it, and the Configure menu names it so it can be fixed.
        _emin, _emax = self._profile["engage_bounds"]
        _allowed = _stored_number(conf.get(CONF_ENGAGE_DEADBAND), '"Allowed drift"')
        if _allowed is None:
            _allowed = float(_defaults[CONF_ENGAGE_DEADBAND])
        self.engage_deadband: float = min(max(_allowed, _emin), _emax)
        # Uneven drift: None (no key) means Allowed drift on that side. A
        # stored value is clamped into the same bounds, for the same reason,
        # and one that isn't a finite number reads as blank.
        self.drift_cooler_by: float | None = _drift_side(
            conf.get(CONF_DRIFT_COOLER_BY), _emin, _emax, '"Let it get cooler by"'
        )
        self.drift_warmer_by: float | None = _drift_side(
            conf.get(CONF_DRIFT_WARMER_BY), _emin, _emax, '"Let it get warmer by"'
        )
        # Finish-first's distance cap (planner.cut_in): None (blank, or not a finite number)
        # is twice the Mode switch threshold.
        _distance = _stored_number(conf.get(CONF_FINISH_DISTANCE), '"Cut in this far from target"')
        self.finish_distance: float | None = None if _distance is None else max(0.0, _distance)
        self.eco_drift = _drift_side(conf.get(CONF_ECO_DRIFT), _emin, _emax, '"Away drift"')
        self.eco_cool_max: float = conf.get(
            CONF_ECO_COOL_MAX, _defaults[CONF_ECO_COOL_MAX]
        )
        self.eco_heat_min: float = conf.get(
            CONF_ECO_HEAT_MIN, _defaults[CONF_ECO_HEAT_MIN]
        )
        self.heat_lockout_floor: float = conf.get(
            CONF_HEAT_LOCKOUT_FLOOR, _defaults[CONF_HEAT_LOCKOUT_FLOOR]
        )
        self.cool_lockout_ceiling: float = conf.get(
            CONF_COOL_LOCKOUT_CEILING, _defaults[CONF_COOL_LOCKOUT_CEILING]
        )
        self.changeover_heat_above: float = conf.get(
            CONF_CHANGEOVER_HEAT_ABOVE, _defaults[CONF_CHANGEOVER_HEAT_ABOVE]
        )
        self.changeover_cool_below: float = conf.get(
            CONF_CHANGEOVER_COOL_BELOW, _defaults[CONF_CHANGEOVER_COOL_BELOW]
        )

    def note_saved_unit(self, saved_in: str | None) -> None:
        """A room's value restored from the other unit: this is the entry's first switch.

        Called before that value is held to its bounds, so they convert first.
        Once the entry has a unit on record, ``async_keep_saved_temps_in_unit``
        has already dealt with this load, and a restore data dump older than the
        switch (a crash) can't convert anything a second time.
        """
        entry = self.config_entry
        if (
            saved_in not in (UnitOfTemperature.CELSIUS, UnitOfTemperature.FAHRENHEIT)
            or saved_in == self.temp_unit
            or CONF_SAVED_TEMP_UNIT in entry_config(entry)
        ):
            return
        _convert_saved_temps(self.hass, entry, saved_in, self.temp_unit)
        conf = entry_config(entry)
        defaults = self._profile["defaults"]
        self.clamp_min = float(conf.get(CONF_CLAMP_MIN, defaults[CONF_CLAMP_MIN]))
        self.clamp_max = float(conf.get(CONF_CLAMP_MAX, defaults[CONF_CLAMP_MAX]))
        self._read_saved_tunables(conf)
        drift_min, drift_max = self._profile["engage_bounds"]
        for zone, room in zip(self.zones, conf.get(CONF_ZONES) or (), strict=False):
            if isinstance(room, dict):
                zone.floor_low = _finite(room.get(ZONE_FLOOR_LOW))
                zone.floor_high = _finite(room.get(ZONE_FLOOR_HIGH))
                zone.drift_cooler_by = _drift_side(
                    room.get(ZONE_DRIFT_COOLER_BY),
                    drift_min,
                    drift_max,
                    f'"Let it get cooler by" for {zone.name}',
                )
                zone.drift_warmer_by = _drift_side(
                    room.get(ZONE_DRIFT_WARMER_BY),
                    drift_min,
                    drift_max,
                    f'"Let it get warmer by" for {zone.name}',
                )
        self._built_conf = copy.deepcopy(conf)

    @callback
    def _on_core_config_update(self, _event: Event[Any]) -> None:
        """Home Assistant's temperature unit changed: reload this entry, once.

        Everything here works in the unit it loaded with, and Home Assistant now
        reads what MXZ sends in the new one, so this incarnation writes nothing
        more. The load that follows converts what was saved in the old unit.
        Any other change to Home Assistant's core config is ignored.
        """
        if self.retired or self.hass.config.units.temperature_unit == self.temp_unit:
            return
        _LOGGER.info(
            "Home Assistant's temperature unit changed from %s to %s: reloading MXZ",
            self.temp_unit, self.hass.config.units.temperature_unit,
        )
        self.retired = True
        self.room_state.retire()
        self.deliveries.retire()
        self.hass.config_entries.async_schedule_reload(self.config_entry.entry_id)

    async def async_shutdown_listeners(self) -> None:
        """Retire this context, then cancel its listeners, timers, and kick tasks.

        ``retired`` first, so nothing this incarnation already scheduled can
        write a head again. Every wait on the clock is cancelled here, and the
        clock arms none again: a refresh still in flight re-syncs its waits on
        the way out, and a callback the loop already took does nothing. Retiring
        kicks is last: the existing own-wake guard parks a head still reporting
        fan_only (see _restore_woken_heads).
        """
        self.retired = True
        self.room_state.retire()
        self.deliveries.retire()
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        self.clock.retire()
        self.deliveries.drop_followup()
        self.heads.retire()
        await self._async_retire_vane_kicks()

    # -- decision (mirrors sensor.mxz_plan) ---------------------------------
    def _resting_bias(self) -> str | None:
        """The mode to settle at when no room is calling, or None for "last".

        "last" (or anything not cool|heat) -> None keeps the last-mode behavior.
        """
        return (
            self.resting_mode_bias
            if self.resting_mode_bias in (MODE_COOL, MODE_HEAT)
            else None
        )

    def _compute(self) -> tuple[Plan, list[Effect]]:
        """Recompute the plan from current inputs. Commands nothing.

        It reads each room, its head and its controllers, and
        :func:`planner.decide` decides from those readings; the per-zone engage
        latch and any pending startup seed advance with the decision. Missing
        startup evidence is retained separately from a known idle run. What it
        decides beyond the plan (door/window and floor notices, the Dry a
        resume puts back, the door/window store write, a cloud head's repair
        issue) comes back as effects, in the order decided, for the caller to
        make.
        """
        effects: list[Effect] = []
        limits = self._call_limits()
        common = asdict(limits)
        now = dt_util.utcnow().timestamp()
        # The lost-vote clock (see logic.HeadSight); `now` above is wall-clock.
        clock = self.clock()
        inputs: list[RoomInput] = []
        statuses: list[str] = []
        cloud_outs: list[bool] = []
        healths: list[str] = []
        ages: list[int | None] = []
        shown: list[float | None] = []
        sides: list[tuple[float, float]] = []
        starts: list[dict[str, Any]] = []
        comforts: list[tuple[float, str]] = []
        # The rooms this compute takes out of left alone for an overrun (their row's reason).
        overran: set[str] = set()
        all_ok = True
        for zone in self.zones:
            sight = self._watch_head(zone.climate_id, clock, now)
            status = sight.status(clock, self.lost_vote_ttl)
            # A cloud head out of MXZ's control (never a local one).
            cloud_out = self.heads.watch(zone, now, effects)
            state: Any = self.hass.states.get(zone.sensor_id)
            valid, temp = _read_temp(state, self.target_default, self.temp_unit)
            health, age = self._sensor_health(zone, state, valid, now)
            # The freeze floor reads the sensor as it is, never a held reading: a floor run
            # still ends blind the moment its reading goes bad (a safety rule the hold leaves).
            floor_temp, floor_ok = temp, valid and health != HEALTH_STALE
            if health == HEALTH_HOLDING:
                # A short dropout: the room keeps its last good reading, shown with its health.
                valid, temp = True, self._last_good[zone.slug]
            # A stale room votes exactly like a room with no reading at all:
            # no demand, no engagement, its head parked by the ordinary idle
            # path. The reading itself is still valid, so it is still SHOWN —
            # what the room loses is authority, not its last measurement.
            ok = valid and health != HEALTH_STALE
            all_ok = all_ok and ok
            (heat_drift, heat_from), (cool_drift, cool_from) = (
                self.zone_drift_sides_from(zone)
            )
            sides.append((heat_drift, cool_drift))
            # Each side measures from its own target: Heat to and Cool to in
            # a dual-setpoint room, the one target (twice) otherwise.
            heat_target, cool_target = self.zone_side_targets(zone)
            # Shown, not decided: the edges the room's calls compare against.
            starts.append(
                _start_points(
                    zone, common,
                    sides=(heat_drift, cool_drift),
                    demand_bands=demand_bands(self.demand_threshold, heat_drift, cool_drift),
                    sources=(heat_from, cool_from),
                    targets=(heat_target, cool_target),
                )
            )
            head = self.hass.states.get(zone.climate_id)
            # (Evaluated before Dry: a resume can put a Dry back.)
            paused = self.openings.step(zone, now, effects)
            # A Dry a parked setpoint woke is MXZ's doing, not a person's: it is parked again.
            dry = not paused and self.dry.in_dry(zone) and not self.heads.waking(zone.climate_id)
            floor = self.floor.want(zone, floor_temp, floor_ok, now, effects)
            safety = self._zone_safety(zone)
            vote = self._hands_off_vote(zone, clock, safety=safety)
            comfort = self._zone_comfort(zone, now)
            comforts.append(comfort)
            alone = self._left_alone.get(zone.slug)
            leave = self._leaves_alone(zone)
            # A trip ends the timing interval immediately. The park can still be
            # queued or lost. Until the head changes mode, keep judging that trip
            # against the current run without counting a second trip.
            if zone.slug in self._overrun_modes:
                if not leave or not ok:
                    self._overrun_modes.pop(zone.slug)
                elif self._check_overrun(zone, head, temp):
                    overran.add(zone.slug)
            if leave and alone is not None and ok and (
                self.heads.leave_alone_overrun(
                    zone.climate_id, temp=temp,
                    target=heat_target if alone == MODE_HEAT else cool_target,
                    running=sight.running(), clock=clock,
                ) is not None
            ):
                # The head ran past the target for too long: this compute takes the room out
                # of left alone, as a stop does, so decide parks it and arms the coast
                # follow-up (design 2.8).
                self._overrun_modes[zone.slug] = alone
                overran.add(zone.slug)
            if zone.slug in overran:
                leave = False
            inputs.append(
                RoomInput(
                    slug=zone.slug,
                    enabled=zone.enable,
                    temp=temp,
                    sensor_ok=ok,
                    target=zone.target,
                    heat_target=heat_target,
                    cool_target=cool_target,
                    heat_drift=heat_drift,
                    cool_drift=cool_drift,
                    head=None if head is None else head.state,
                    paused=paused,
                    dry=dry,
                    floor=floor,
                    safety=safety,
                    vote=vote,
                    holds=holds(status, safety, cloud_out),
                    boost=comfort[0],
                    leave_alone=leave,
                    action=head.attributes.get(ATTR_HVAC_ACTION) if leave and head is not None else None,
                    back=self._back(zone.climate_id, head),
                    was_parked=zone.slug in self._park_reasons,
                    declined=self.never_off.declined(zone.climate_id),
                    last_visible=sight.last_visible,
                )
            )
            statuses.append(status)
            cloud_outs.append(cloud_out)
            healths.append(health)
            ages.append(None if age is None else int(age))
            # Display only: a rejected reading publishes NO temperature. The
            # fallback stays inside the arithmetic above (and in _apply's
            # delta) instead of being shown as the room's measured value. A
            # STALE reading is a real measurement and keeps being shown — with
            # its health and its age beside it; so is the last good reading a
            # short dropout holds, with its health. No value is ever invented.
            shown.append(temp if valid else None)

        # Monotonic delta, not derived from `now` above (wall-clock, used for
        # display/freshness elsewhere) — an NTP step must not perturb dwell.
        elapsed = self._mode_change_elapsed()
        shared = Shared(
            limits=limits,
            demand_threshold=self.demand_threshold,
            mode=self.current_shared_mode,
            planned=self._planned_mode,
            elapsed=elapsed,
            hold=self.hysteresis,
            resting=self._resting_bias(),
            by_votes=self._mode_by_votes,
            resume=self.coordinator_enable and self.restored_coordinator_on,
            accept_head_changes=self.accept_head_changes,
            drives=self.coordinator_enable and not self.parked_by_standby(),
            waited=self._waited(),
            waited_for=self._waited_for(),
            finish_wait=self.finish_wait,
            finish_distance=self.finish_distance,
            away_changed=self._away_changed,
        )
        decision = decide(
            inputs,
            shared,
            self._engage_latch,
            self._startup_resume,
            self._left_alone,
            self._kept_fan_only,
        )
        self._engage_latch = decision.latch
        self._away_changed = False
        self._startup_resume = decision.startup
        # The decision read every head that shows a mode. A head still away keeps its mark
        # for the compute that finds it back.
        self._away -= {
            zone.climate_id for zone, room in zip(self.zones, inputs, strict=True)
            if room.head is not None and room.head not in UNAVAILABLE_STATES
        }
        waiting_until = self._track_finish_wait(decision, effects)
        self._left_alone = decision.left_alone
        self._kept_fan_only = decision.kept_fan_only
        self._park_reasons = dict(decision.parked_because)
        for zone in self.zones:
            if zone.leave_alone:
                self.heads.leave_alone_left(zone.climate_id, decision.left_alone.get(zone.slug))
        self._coasted = decision.coasted
        state = decision.state
        decided = decision.rooms
        # For the person who looks back: each room's head is run in the decided mode or it
        # is not, and a change from the compute before goes on record with why.
        for zone, given, room in zip(self.zones, inputs, decided, strict=True):
            runs = shared.drives and state in (MODE_COOL, MODE_HEAT) and room.engage == state
            self.changes.ran(
                zone.slug, state if runs else None, now, floor=given.floor is not None,
                stopped=partial(stopped_because, given, shared, room),
            )
        self.floor.settle([room.floor for room in inputs], state)
        self.dry.settle(
            [room.dry for room in inputs],
            state,
            [room.held_demand for room in decided],
            [room.held_engage for room in decided],
            [room.vote for room in inputs],
        )
        rooms = [
            RoomPlan(
                slug=zone.slug,
                name=zone.name,
                demand=decided[i].demand,
                engage=decided[i].engage,
                temp=shown[i],
                target=zone.target,
                # A dual-setpoint room's Heat to and Cool to (its target
                # above is their midpoint).
                target_range=(zone.target_low, zone.target_high) if zone.dual else None,
                target_source=zone.target_source,
                target_set_at=self._iso_second(zone.target_set_at),
                enabled=zone.enable,
                drift=self.zone_drift(zone),
                # The drift in use below / above target (the same as drift
                # unless uneven drift is set).
                drift_heat=sides[i][0],
                drift_cool=sides[i][1],
                start_points=starts[i],
                sensor_health=healths[i],
                sensor_age=ages[i],
                hands_off=self.hands_off_phase(zone),
                hands_off_vote=inputs[i].vote,
                # How far this room's head vote can be trusted now, and since
                # when MXZ has not seen the head (None while it is in sight).
                vote_status=statuses[i],
                cloud_out=cloud_outs[i],
                lost_since=self._lost_since(zone.climate_id),
                # A room that votes by action: what its vote follows now, and
                # when a stopped head's held vote drops.
                vote_basis=self._vote_basis_row(zone, clock, now),
                safety_priority=self._zone_safety(zone),
                # The Comfort priority entity, the boost this compute read
                # from it (0 = none), and why (see logic.comfort_priority).
                # The dwell wakeup replays it.
                comfort_priority_entity=zone.comfort_priority_entity,
                comfort_priority=comforts[i][0],
                comfort_priority_status=comforts[i][1],
                floor_low=zone.floor_low,
                floor_high=zone.floor_high,
                floor_want=inputs[i].floor,
                dry=self.dry.attributes(zone, decided[i].dry_vote),
                opening=self.openings.attributes(zone),
                **self._leave_alone_row(
                    zone, decision.left_alone, decision.kept_fan_only,
                    "overrun" if zone.slug in overran else decision.parked_because.get(zone.slug),
                ),
                left_alone_ended=zone.slug in decision.left_alone_ended,
                **self._waiting_row(zone, decision, waiting_until),
            )
            for i, zone in enumerate(self.zones)
        ]
        return Plan(
            rooms=rooms,
            state=state,
            standoff=decision.standoff,
            mode_by_hands_off=decision.by_votes,
            mode_by_safety=decision.by_safety,
            mode_by_comfort_priority=decision.by_comfort,
            mode_by_floor=decision.by_floor,
            sensors_ok=all_ok,
            seconds_since_mode_change=None if elapsed is None else int(elapsed),
            mode_change_allowed=decision.allowed,
            inhibited=self.inhibited,
            idle_action=self.idle_action,
            # Only an entry with a door/window pause has the list, so every
            # other entry's plan is exactly what it was before the feature.
            paused_rooms=(
                [zone.name for zone in self.zones if self.openings.paused(zone)]
                if self.openings.any_room else None
            ),
            left_alone_reversed=decision.left_alone_reversed,
        ), effects

    def _back(self, climate_id: str, head: State | None) -> bool:
        """Whether the head shows a mode again and no decision has read one since a report
        showed it with none (``RoomInput.back``): it is back from an outage, whether or not a
        compute ran during it."""
        return climate_id in self._away and head is not None and head.state not in UNAVAILABLE_STATES

    def _call_limits(self) -> CallLimits:
        """Eco and the seasonal lockouts as every room's call reads them now."""
        return CallLimits(
            eco=self.eco_active(),
            eco_cool_max=self.eco_cool_max,
            eco_heat_min=self.eco_heat_min,
            heat_lockout=self.heat_lockout,
            heat_lockout_floor=self.heat_lockout_floor,
            cool_lockout=self.cool_lockout,
            cool_lockout_ceiling=self.cool_lockout_ceiling,
        )

    # -- the never-off guard (never_off.py) --------------------------------------
    def _check_overrun(self, zone: Zone, head: State | None, temp: float) -> bool:
        """Settle a pending trip only when the head reports a mode."""
        if head is None or head.state in UNAVAILABLE_STATES:
            return False
        if self._overrun_live(zone, head, temp):
            return True
        if self._overrun_modes.pop(zone.slug) == head.state:
            # The head never parked and the trip cleared before delivery.
            self._left_alone[zone.slug] = head.state
        return False

    def _overrun_live(self, zone: Zone, head: State, temp: float) -> bool:
        """Does the head still report the same run past the trip line?"""
        if head.state != self._overrun_modes.get(zone.slug):
            return False
        heat, cool = self.zone_side_targets(zone)
        target = heat if head.state == MODE_HEAT else cool
        return runs(head.state, head.attributes.get(ATTR_HVAC_ACTION)) and past(
            head.state, temp, target, self._profile["leave_alone_overrun"],
        )

    def _floor_live(self, zone: Zone, shows: str | None, usable: bool, temp: float) -> bool:
        """A safety run needs a disabled room, a visible head and a live sample."""
        if zone.enable or not usable or shows is None or shows in UNAVAILABLE_STATES:
            return False
        if not self.floor.tripped(zone.slug):
            return False
        _, found = self._plan_room(zone.climate_id)
        prior = found[1].floor_want if found else None
        return prior is not None and floor_call(
            temp=temp, sensor_ok=read_room_temp(self.hass.states.get(zone.sensor_id), self.temp_unit) is not None,
            low=zone.floor_low, high=zone.floor_high, prior=prior, margin=self.floor.margin,
        ) == prior

    def _park_facts(self, climate_id: str) -> ParkFacts | None:
        """A head's room as it reads now, for the never-off guard; None for a head in no room.

        Everything is read at the call, not taken from the compute that queued it: the room's
        switches, its reading and its call from the sensor as it is now (``_reading_now``), and
        the plan's latest reason to park it (``_park_reasons``).
        """
        zone = self._zone_of(climate_id)
        if zone is None:
            return None
        head = self.hass.states.get(climate_id)
        shows = None if head is None else head.state
        last_visible = self._sight[climate_id].last_visible
        running = last_visible if shows is None or shows in UNAVAILABLE_STATES else shows
        mode = arbitration_mode(self.current_shared_mode)
        acts = self._leaves_alone(zone)
        usable, temp = self._reading_now(zone) if acts else (True, zone.target)
        limits = self._call_limits()
        reason = "overrun" if zone.slug in self._overrun_modes else self._park_reasons.get(zone.slug)
        call = self._park_call(zone, temp, limits) if acts and usable else None
        return ParkFacts(
            room=zone.name,
            acts=acts,
            shows=shows,
            last_visible=last_visible,
            mode=mode,
            reason=reason,
            overrun_cleared=reason == "overrun" and (head is None or not self._overrun_live(zone, head, temp)),
            coordinator_on=self.coordinator_enable and not self.retired,
            standby=self.parked_by_standby(),
            enabled=zone.enable,
            disabled_at_head=zone.slug in self._disabled_at_head,
            turn_on_waits=climate_id in self._turn_on_waits,
            reading=usable,
            floor=self._floor_live(zone, shows, usable, temp),
            eco=limits.eco,
            paused=self.openings.paused(zone),
            dry=self.dry.in_dry(zone),
            locked_out=running in (MODE_COOL, MODE_HEAT) and locked_out(str(running), limits),
            calls_other=call is not None and call != running,
            calls_same=call is not None and call == running,
            accept=self.accept_head_changes,
        )

    def _reading_now(self, zone: Zone) -> tuple[bool, float]:
        """Whether the room has a usable reading now, and the reading a compute now would act
        on (the last good one through a dropout's hold), judged as ``_compute`` judges it but
        changing nothing (``_judge_sensor``)."""
        state: Any = self.hass.states.get(zone.sensor_id)
        valid, temp = _read_temp(state, self.target_default, self.temp_unit)
        judged = self._judge_sensor(zone, state, valid, dt_util.utcnow().timestamp())
        if judged.held is not None:
            valid, temp = True, self._last_good[zone.slug]
        return valid and judged.health != HEALTH_STALE, temp

    def _park_call(self, zone: Zone, temp: float, limits: CallLimits) -> str | None:
        """Read both calls without advancing the planner's latch.

        A room can start its own run before it votes to change the shared mode.
        Its previous run counts only while the live reading still sustains it.
        """
        heat_drift, cool_drift = self.zone_drift_sides(zone)
        heat_band, cool_band = demand_bands(self.demand_threshold, heat_drift, cool_drift)
        heat_target, cool_target = self.zone_side_targets(zone)
        inputs = dict(
            temp=temp, target=zone.target, enabled=zone.enable, sensor_ok=True,
            heat_target=heat_target, cool_target=cool_target, **asdict(limits),
        )
        demand = room_call(heat_band=heat_band, cool_band=cool_band, neutral=DEMAND_NEUTRAL, **inputs)
        if demand in (MODE_HEAT, MODE_COOL):
            return demand
        run = engage_with_latch(
            prior=None if self._away_changed else self._engage_latch.get(zone.slug) or None,
            heat_band=heat_drift, cool_band=cool_drift,
            neutral=ENGAGE_SATISFIED, **inputs,
        )
        return run if run in (MODE_HEAT, MODE_COOL) else None

    def _kept_on(self, climate_id: str, mode: str) -> None:
        """The never-off guard refused to park this head, which runs ``mode``: its room is left
        on in it, as a head the plan left on is, so the plan says what the head does. The next
        compute keeps it on, or parks it for a reason that holds then."""
        if (zone := self._zone_of(climate_id)) is not None:
            self._left_alone = {**self._left_alone, zone.slug: mode}
            self._overrun_modes.pop(zone.slug, None)
            self._park_reasons.pop(zone.slug, None)

    # -- finish-first's wait clock ----------------------------------------------
    def _waited(self) -> float | None:
        """Seconds a call for the other mode has waited for a run in the shared mode; None
        while none waits (planner.FinishWait)."""
        wait = self._finish_wait
        return None if wait is None else wait.waited(
            arbitration_mode(self.current_shared_mode), self.clock()
        )

    def _waited_for(self) -> frozenset[str]:
        """The rooms whose runs that wait is for (planner.FinishWait.rooms); none while no call
        waits in the shared mode."""
        wait = self._finish_wait
        return frozenset() if wait is None else wait.waited_for(arbitration_mode(self.current_shared_mode))

    def _track_finish_wait(self, decision: Decision, effects: list[Effect]) -> str | None:
        """Advance the wait clock after ``decision`` (planner.track_wait), and write the mode
        record after the compute (an effect) when it starts or ends; return when the wait cap
        lets the waiting call in (ISO 8601 UTC), or None while no call waits.

        Only a decision the plan drives the heads by moves it (the Coordinator switch on, no
        fixed standby park, not retired). Otherwise it stays as it is: the compute a start runs
        before the switches are restored knows no run yet, and must not end a wait the record
        kept.
        """
        mode = arbitration_mode(self.current_shared_mode)
        clock, wall = self.clock(), dt_util.utcnow().timestamp()
        wait = self._finish_wait
        if self.coordinator_enable and not self.parked_by_standby() and not self.retired:
            wait = track_wait(
                wait, waiting=decision.waiting, standing=decision.standing,
                rooms=decision.running_rooms, mode=mode, clock=clock, wall=wall,
            )
        if wait != self._finish_wait:
            self._finish_wait = wait
            effects.append(self._record_mode)
        left = finish_left(wait, mode, clock, self.finish_wait, waiting=bool(decision.waiting_rooms))
        return None if left is None else self._iso_second(wall + left)

    def _waiting_row(self, zone: Zone, decision: Decision, until: str | None) -> dict[str, Any]:
        """A room whose call waits for a run: the running rooms' names and when the wait cap
        lets it in (``plan.RoomPlan``); nothing for any other room."""
        if zone.slug not in decision.waiting_rooms:
            return {}
        names = {known.slug: known.name for known in self.zones}
        return {"waiting_for": [names[slug] for slug in decision.waiting_for], "waiting_until": until}

    def waiting_attributes(self, zone: Zone) -> dict[str, Any]:
        """The room thermostat's ``waiting_for`` and ``waiting_until`` from the latest plan,
        while its call waits for a run; nothing otherwise."""
        room = self.data.room(zone.slug) if self.data else None
        if room is None or room.waiting_for is None:
            return {}
        return {"waiting_for": room.waiting_for, "waiting_until": room.waiting_until}

    def _leave_alone_off(self, zone: Zone, *, reported: State | None = None) -> tuple[str, str] | None:
        """Why Leave the head on at target does not act for this room's head now, as the row's
        (status, reason): ("stopped", why) once the per-head guard stopped it until the next
        start, ("not_eligible", why) for a head it may not be used on
        (``HeadDrivers.leave_alone_ineligible``, with the head's hvac_action as MXZ has seen it
        since the start); None when it acts."""
        cid = zone.climate_id
        if (stopped := self.heads.leave_alone_stopped(cid)) is not None:
            return "stopped", stopped
        # During setup the next report may already have replaced this one.
        # Check the setpoint and the first action on the same report as the press.
        head = reported if reported is not None else self.hass.states.get(cid)
        sight = self._sight[cid]
        # A head that has shown nothing since the start has given no evidence either way about
        # its hvac_action. Its first report judges it; until then the room keeps the option,
        # so no plan treats it as an ordinary room and parks its head (review 13, finding 2).
        unseen = sight.last_visible is None and (head is None or head.state in UNAVAILABLE_STATES)
        reports_action = unseen or sight.reports_action or (
            head is not None and isinstance(head.attributes.get(ATTR_HVAC_ACTION), str)
        )
        why = self.heads.leave_alone_ineligible(cid, reports_action=reports_action, reported=head)
        return None if why is None else ("not_eligible", why)

    def leave_alone_eligible(self, climate_id: str) -> bool | None:
        """Whether ``climate_id`` may be offered Leave the head on at target on its room page:
        a local ESPHome head with one setpoint that has reported ``hvac_action`` since MXZ
        started (or is reporting one now). None if this coordinator does not track the head."""
        sight = self._sight.get(climate_id)
        if sight is None:
            return None
        head = self.hass.states.get(climate_id)
        reports_action = sight.reports_action or (
            head is not None and isinstance(head.attributes.get(ATTR_HVAC_ACTION), str)
        )
        return (
            self.heads.leave_alone_ineligible(
                climate_id, reports_action=reports_action, reported=head,
            )
            is None
        )

    def _leaves_alone(self, zone: Zone, *, reported: State | None = None) -> bool:
        """Whether Leave the head on at target acts for this room's head now: the room has the
        option and the per-head guard allows it (:meth:`_leave_alone_off`)."""
        return zone.leave_alone and self._leave_alone_off(zone, reported=reported) is None

    def _leave_alone_row(
        self, zone: Zone, left: Mapping[str, str], kept_fan_only: Collection[str],
        parked: str | None,
    ) -> dict[str, Any]:
        """A room with the option's row fields (``plan.RoomPlan``); nothing for any other room.
        ``parked`` is why the plan parks the room this compute (``Decision.parked_because``, or
        ``overrun`` for a head that ran past the target), None when it is left alone."""
        if not zone.leave_alone:
            return {}
        off = self._leave_alone_off(zone)
        alone = left.get(zone.slug)
        status, reason = off if off is not None else (
            ("left_alone", None) if alone else ("parked", parked)
        )
        return {
            "leave_alone": True,
            "left_alone": alone,
            "kept_fan_only": zone.slug in kept_fan_only,
            "leave_alone_status": status,
            "leave_alone_reason": reason,
        }

    def _control_reasons(self, zone: Zone) -> list[dict[str, str]]:
        """Room detail on the existing plan, including unavailable Fan-auto.

        These describe lookup, intent and software delivery, never hardware receipt.
        The plan itself can be unavailable after a global update failure.
        """
        reasons = []

        def add(reason: str, next_step: str) -> None:
            reasons.append({"reason": reason, "next_step": next_step})

        head = self.hass.states.get(zone.climate_id)
        if head is None or head.state in UNAVAILABLE_STATES:
            add(f"Head {zone.climate_id} unavailable.",
                "Restore the configured head's connection and wait for its report.")
        else:
            features = head.attributes.get("supported_features")
            modes = head.attributes.get("fan_modes")
            if not isinstance(features, int) or isinstance(features, bool):
                add("Fan capabilities unavailable or malformed.",
                    "Wait for valid capability metadata from the head integration.")
            elif not features & ClimateEntityFeature.FAN_MODE:
                add("Fan control is not advertised by this head.",
                    "Use the head's own controls; Fan auto requires advertised auto support.")
            elif not isinstance(modes, (list, tuple)) or not any(
                isinstance(mode, str) for mode in modes
            ):
                add("Fan capabilities unavailable or malformed.",
                    "Wait for valid fan options from the head integration.")
            elif any(not isinstance(mode, str) for mode in modes):
                supported = head_has_fan_auto(self.hass, zone.climate_id)
                add("Malformed fan options ignored; " + (
                    "advertised auto remains available." if supported
                    else "no supported auto option is advertised."
                ), "Review capability metadata in the head integration.")
            elif not head_has_fan_auto(self.hass, zone.climate_id):
                add("Fan auto is not supported by this head.",
                    "Use the head's own fan controls; no auto option is invented.")
            elif head.attributes.get("fan_mode") is None:
                add("Current fan speed unavailable; fan intent is retained.",
                    "Wait for a usable head report; no blind fan command is sent.")
            modes = head_fan_modes(self.hass, zone.climate_id)
            if not self.fan_boost_enable or modes is None:
                pass
            elif auto_token(modes) is not None and not boost_speeds(modes):
                add("Fan boost has no speed to set on this head: it lists none whose order MXZ "
                    "knows (quiet, low, medium, middle, high, or numbered).",
                    "Pick a speed at the head or on the room thermostat; Fan auto hands it back "
                    "to the head's auto.")
            elif missing := unlisted(modes, zone.fan_boost_min, zone.fan_boost_max):
                add(f"This room's fan boost limit {missing[0]} is not a speed the head lists, "
                    "so boost doesn't apply it." if len(missing) == 1 else
                    f"This room's fan boost limits {missing[0]} and {missing[1]} are not speeds "
                    "the head lists, so boost doesn't apply them.",
                    "Choose the room's boost speeds again in Configure → Rooms.")
        sensor = self.hass.states.get(zone.sensor_id)
        held = self._held_until.get(zone.slug)
        if read_room_temp(sensor, self.temp_unit) is None and held is not None:
            add(f"Room sensor {zone.sensor_id} unavailable or invalid; MXZ holds its last reading "
                f"until {self._iso_second(held)}.",
                "If no reading comes by then, the room leaves automatic demand and its head "
                "parks at the idle action.")
        elif read_room_temp(sensor, self.temp_unit) is None:
            add(f"Room sensor {zone.sensor_id} unavailable or invalid.",
                "Restore a numeric temperature report with a supported unit.")
        if zone.range_note:
            add(zone.range_note,
                "Check this room's heat to and cool to; writing either one clears this note.")
        if problem := self.fan.restore_problem(zone.climate_id):
            add(problem, "Reported speed is the conservative fallback; turn Fan auto ON to hand back control.")
        if self.fan.on_pending(zone.climate_id):
            add("Explicit Fan auto ON is waiting for a usable speed report.",
                "Wait for the report, or turn Fan auto OFF to cancel the handback.")
        if not self.data or not self.last_update_success:
            add("Current plan unavailable.",
                "Check the integration error and restore its inputs, then recompute.")
        if self.heads.grid.native_limits(zone.climate_id) is None:
            if self.heads.grid.safe_band(zone.climate_id) is not None:
                add("Native head limits unavailable; using the reported state band.",
                    "Restore native limit metadata; displayed limits can be rounded.")
            else:
                add("Head limits unavailable; using configured temperature clamps.",
                    "Restore valid head limits; configured clamps do not prove hardware acceptance.")
        observed = self.deliveries.attributes(zone.climate_id)
        status = observed["command_status"]
        if status == "pending":
            add(f"Command to {zone.climate_id} pending since {observed['command_attempted_at']}.",
                "Wait for the existing handler to return; ordinary replacements remain queued.")
        if cleanup := observed["vane_retirement_cleanup"]:
            add(f"Own-wake vane retirement parking call {cleanup['command_status']}.",
                "This guarded cleanup does not prove the wake handler returned or the head physically stopped.")
        if observed["command_deferred"]:
            add("Newest room intent deferred behind the pending command.",
                "It will be recomputed from current inputs after that handler returns.")
        if status == "rejected":
            add(f"Last command to {zone.climate_id} rejected at {observed['command_failed_at']}: "
                f"{observed['command_error']}",
                "Check the head integration; the next ordinary update may try again.")
        if status == "cancelled; outcome unknown":
            add("Command cancelled; external outcome unknown.",
                "Check the head integration and its report before relying on delivery.")
        if observed["command_ownership_retired"] and status == "pending":
            add(f"Command ownership retired at {observed['command_retired_at']}.",
                "Already accepted work may return late; retired follow-on commands are suppressed.")
        parked = self.heads.parked_attributes(zone.climate_id).get("parked_setpoint")
        if parked is not None and parked["status"] == "stopped":
            add(f"Parked setpoints to {zone.climate_id} stopped: "
                f"{STOPPED_BECAUSE[parked['stopped_reason']]}.",
                "MXZ tries again after the next start (a reload or restart).")
        if zone.leave_alone and (off := self._leave_alone_off(zone)) is not None:
            status, why = off
            if status == "stopped":
                stopped = LEAVE_ALONE_STOPPED_BECAUSE[cast("StopReason", why)]
                add(f"Leave the head on at target is stopped for {zone.climate_id} until the next "
                    f"start: {stopped}.",
                    "MXZ parks the head at target until then; a reload or restart tries again.")
            else:
                because = LEAVE_ALONE_INELIGIBLE_BECAUSE[cast("Ineligible", why)]
                add(f"Leave the head on at target is not used for {zone.climate_id}: {because}.",
                    "MXZ parks the head at target. It works only for a local ESPHome head with "
                    "one setpoint that reports what it is doing.")
        entry = self.config_entry
        if not entry.options and CONF_DEMAND_THRESHOLD in entry.data:
            add("Options are empty; settings are read from the data mirror.",
                "Review and save Configure to repopulate options.")
        conf = entry_config(entry)
        absent = [label for key, label in (
            (CONF_FAN_BOOST_ENABLE, "fan boost"), (CONF_FAN_BOOST_MAX, "maximum fan speed"),
        ) if key not in conf]
        if absent:
            add(f"Default fan settings used for: {', '.join(absent)}.",
                "The stored entry does not establish whether defaults were intended; review Configure.")
        if (
            CONF_FAN_BOOST_ENABLE in conf and not isinstance(conf[CONF_FAN_BOOST_ENABLE], bool)
            or CONF_FAN_BOOST_MAX in conf and conf[CONF_FAN_BOOST_MAX] not in FAN_LADDER
        ):
            add("Stored fan settings are invalid.",
                "Review and save valid fan settings in Configure.")
        return reasons

    # -- room-sensor freshness ----------------------------------------------
    def room_temp(self, zone: Zone) -> float | None:
        """The room's temperature as the plan acts on it, in the system unit: its sensor's
        reading (:func:`read_room_temp`), or its last good reading while a short dropout is held
        (``logic.dropout_hold``); None when there is neither."""
        temp = read_room_temp(self.hass.states.get(zone.sensor_id), self.temp_unit)
        if temp is None and zone.slug in self._held_until:
            return self._last_good.get(zone.slug)
        return temp

    def _judge_sensor(
        self, zone: Zone, state: Any, valid: bool, now: float, *, receipt: float | None = None,
    ) -> _SensorJudgement:
        """One room sensor's health at ``now`` and what it was judged from, changing nothing:
        :meth:`_sensor_health` stores and logs it, and the never-off guard reads it as a park
        goes out (``_reading_now``)."""
        window = self._freshness.get(zone.slug)
        max_age = None if window is None else window[0]
        reported = receipt
        if reported is None and state is not None:
            reported = state.last_reported.timestamp()
        write_age = None if reported is None else now - reported
        # A report qualifies only if the reading it carries is valid; an
        # invalid write is an M13 failure, not fresher evidence.
        evidence_age = (
            self._evidence_age(zone, reported, now)
            if valid and max_age is not None
            else None
        )
        grace_until = self._grace_until.get(zone.slug)
        loss = self._dropouts[zone.slug]
        if not valid and loss.valid_since is not None:
            # A head refresh can see the changed state before the sensor
            # callback. Use the write's time. A removed entity has no state
            # until its removal event supplies the time and ends valid_since.
            loss = copy.copy(loss)
            loss.lost(state.last_updated.timestamp() if state is not None else now)
        held = None if valid else loss.hold_until(now, self._held_until.get(zone.slug))
        health = sensor_health(
            valid=valid,
            max_age=max_age,
            evidence_age=evidence_age,
            in_grace=grace_until is not None and now < grace_until,
            holding=held is not None,
        )
        return _SensorJudgement(
            health=health, held=held, write_age=write_age, evidence_age=evidence_age,
            window=window, max_age=max_age, grace_until=grace_until,
        )

    def _sensor_health(
        self, zone: Zone, state: Any, valid: bool, now: float
    ) -> tuple[str, float | None]:
        """Classify one room sensor; log its episode edges; arm its deadline.

        Returns ``(health, write_age)``. ``write_age`` is a DIAGNOSTIC: how
        long ago Home Assistant last wrote this entity's state, changed or
        unchanged, whoever wrote it. It is published for every room, including
        the ones no cutoff applies to — visible age is what an unknown-cadence
        room gets instead of an invented deadline.

        Evidence is the narrower thing, and what counts as evidence is the
        sensor's declared basis (:func:`evidence_contract`), never the mere
        existence of a duration.
        """
        judged = self._judge_sensor(zone, state, valid, now)
        window, grace_until = judged.window, judged.grace_until
        health, held, write_age, evidence_age = judged.health, judged.held, judged.write_age, judged.evidence_age
        if held is None:
            self._held_until.pop(zone.slug, None)
        else:
            self._held_until[zone.slug] = held
        if health != HEALTH_AWAITING:
            self._grace_until.pop(zone.slug, None)  # one grace per incarnation
        self._log_health(zone, health, write_age, evidence_age)
        self._health[zone.slug] = health
        if health == HEALTH_STALE:
            self._stale_window[zone.slug] = cast("tuple[float, float]", window)[0 if evidence_age is not None else 1]
        if (deadline := judged.fresh_until(now)) is not None:
            self._fresh_deadline[zone.slug] = deadline
        elif health == HEALTH_AWAITING:
            self._fresh_deadline[zone.slug] = cast("float", grace_until)
        elif held is not None:
            # The hold's end wakes a compute: a reading still bad then is invalid.
            self._fresh_deadline[zone.slug] = held
        else:
            self._fresh_deadline.pop(zone.slug, None)
        if health in HEALTH_UNHEALTHY:
            # An unhealthy evaluation SPENDS the marker evidence on record:
            # whatever it proved, it did not keep this room healthy, and the
            # room comes back only on an advance observed after this. The
            # marker itself stays as the baseline, so the same sample cannot
            # come back as a new one (a cached value returning unchanged after
            # an outage is the same reading it was).
            self._evidence_spent.add(zone.slug)
        return (health, write_age)

    def _observe_reading(
        self, zone: Zone, state: Any, now: float, receipt: float | None
    ) -> None:
        """Record each change at its source, including reports between two refreshes.

        The state at startup has no witnessed receipt. Later reports have an
        immutable event timestamp even when another write has updated the state.
        """
        loss = self._dropouts[zone.slug]
        temp = read_room_temp(state, self.temp_unit)
        if temp is None:
            loss.lost(now)
            if loss.pending_start_at is None:
                self._awaiting_start_mode.pop(zone.climate_id, None)
            if zone.slug in self._last_good:
                self.room_state.stage_reading()
            return
        self._observe_report(zone, state, now, receipt)
        judged = self._judge_sensor(zone, state, True, now, receipt=receipt)
        loss.reading(now, judged.health, judged.fresh_until(now))
        previous = self._last_good.get(zone.slug)
        if judged.health != HEALTH_STALE:
            self._last_good[zone.slug] = temp
        self._held_until.pop(zone.slug, None)
        # A live reading restores control immediately. The first visible
        # mode still decides the cutoff if this recovery proves brief.
        if loss.lost_at is not None:
            # Recovery has a witnessed cutoff to restore even if a reload
            # precedes the next compute. A repeat can move just that cutoff.
            self.room_state.changed()
        elif judged.health != HEALTH_STALE and (previous != temp or loss.cutoff is not None):
            self.room_state.stage_reading()

    def _observe_report(
        self, zone: Zone, state: Any, now: float, receipt: float | None
    ) -> None:
        """One observation of a sample-marker sensor, at its observation boundary.

        Evidence is captured HERE, from the write that carried it and with the
        receipt that write's own event stamped — never re-derived from the
        state machine at compute time. ``State.last_reported`` is mutable: an
        unchanged write moves it in place, so a compute re-reading it would
        date a sequence advance from the cache flush that followed it; and a
        marker rejected once for being in the future would be accepted by
        whichever compute ran after the clock caught up with it, with no new
        report at all. So a write is looked at once, as itself, and the record
        it leaves is small: the last ACCEPTED marker and the time of the
        evidence it proved. An observation that does not advance is diagnostic
        only and leaves both alone; so does a rejected one.

        A changed and an unchanged write are observed alike, each at its own
        receipt. An unchanged write carries the marker of the write before it
        — which is not necessarily the marker on RECORD: a write rejected for
        a sample time still in the future left the record alone, so the next
        report of that same sample, judged at its own receipt, can be the
        first acceptable one. A rewrite of a marker already accepted moves
        nothing, by the marker rule above.

        ``receipt`` is None for the state found at startup — that write was
        not witnessed, so a sequence found there is a baseline only, while a
        sample TIME still dates itself (:func:`sample_evidence`). A source on
        the ``ha_state_write`` basis keeps no record: every write it makes is
        a report by contract, and HA's write time is the one it proves.
        """
        contract = self._evidence.get(zone.slug)
        if contract is None or contract[0] == EVIDENCE_HA_WRITE:
            return
        # Judge the preceding gap before this write replaces the missing state.
        # The refresh at hold expiry may still be waiting on its cooldown.
        loss = self._dropouts[zone.slug]
        if loss.valid_since is None and loss.hold_until(now, self._held_until.get(zone.slug)) is None:
            self._evidence_spent.add(zone.slug)
        _basis, attribute, marker_is_a_time = contract
        accepted, evidence_ts = sample_evidence(
            marker=_read_marker(
                state.attributes.get(attribute), marker_is_a_time=marker_is_a_time
            ),
            last=self._sample_marker.get(zone.slug),
            now=now,
            receipt=receipt,
            marker_is_a_time=marker_is_a_time,
        )
        if accepted is not None:
            self._sample_marker[zone.slug] = accepted
        if evidence_ts is not None:
            self._evidence_ts[zone.slug] = evidence_ts
            self._evidence_spent.discard(zone.slug)

    def _evidence_age(
        self, zone: Zone, reported: float | None, now: float
    ) -> float | None:
        """How long ago this sensor's basis last proved a current reading.

        ``None`` means it has proved none yet — the state may be perfectly
        valid, but nothing here has established that it is a REPORT.

        * ``ha_state_write``: the HA write itself, and only one this
          incarnation witnessed. That is the whole of what a reload costs (see
          ``__init__``): a value already sitting in the state machine could be
          a restored or cached one, so it is not treated as a report.
        * ``sample_timestamp``: the evidence on record (:meth:`_observe_report`),
          unless an unhealthy evaluation has spent it — then nothing on record
          is fresh, whatever the clock says, until the next observed advance.
        """
        basis = self._evidence[zone.slug][0]
        if basis == EVIDENCE_HA_WRITE:
            if reported is None or reported < self._started_ts:
                return None
            return now - reported
        if zone.slug in self._evidence_spent:
            return None
        taken = self._evidence_ts.get(zone.slug)
        return None if taken is None else now - taken

    def _log_health(
        self,
        zone: Zone,
        health: str,
        write_age: float | None,
        evidence_age: float | None,
    ) -> None:
        """One line per episode edge — never per tick, never twice per episode.

        EVERY unhealthy entry opens the episode, with the reason it entered on:
        a room whose sensor drops out or goes non-numeric has stopped steering
        the house exactly as surely as one that went quiet, and the recovery
        line has to have something to close. A continuous run of unhealthy
        states is still ONE episode however its subtype changes inside it (a
        stale room whose sensor then disappears does not deserve a second
        failure line). Recovery to an ELIGIBLE state closes it once — `healthy`
        for an enforcement-capable sensor, `cadence_unknown` for a room that
        never had a cutoff to come back to.

        A stale entry names what actually expired: the evidence (with its age
        against the maximum age), or the startup grace with no report
        witnessed inside it. HA's own write age is given beside it as a
        diagnostic only — for a cached source the two differ, and the write
        age is the one that lies.
        """
        opened = zone.slug in self._unhealthy_logged
        held = self._held_until.get(zone.slug)
        if health == HEALTH_HOLDING:
            if self._health.get(zone.slug) != HEALTH_HOLDING:
                _LOGGER.debug(
                    "MXZ: %s sensor %s has no usable reading; the room keeps its last "
                    "reading until %s, then leaves automatic demand if no reading comes",
                    zone.name,
                    zone.sensor_id,
                    self._iso_second(held),
                )
            return
        if self._health.get(zone.slug) == HEALTH_HOLDING and health in HEALTH_ELIGIBLE:
            _LOGGER.debug(
                "MXZ: %s sensor %s is reporting again within its hold (%s)",
                zone.name,
                zone.sensor_id,
                health,
            )
            return
        if health == HEALTH_INVALID and not opened and self._startup_quiet:
            if zone.slug not in self._quiet_unusable:
                self._quiet_unusable.add(zone.slug)
                _LOGGER.debug(
                    "MXZ: %s sensor %s has no usable reading yet while Home "
                    "Assistant starts; the room is out of automatic demand. "
                    "Logged as a warning if it persists after startup",
                    zone.name,
                    zone.sensor_id,
                )
        elif health in HEALTH_UNHEALTHY and not opened:
            self._unhealthy_logged.add(zone.slug)
            if health == HEALTH_STALE and evidence_age is not None:
                _LOGGER.warning(
                    "MXZ: %s sensor %s: its last qualifying report is %ds old, "
                    "past its %ds maximum age (Home Assistant last wrote the "
                    "entity %ds ago): the room is out of automatic demand and "
                    "its head parks at the idle action. Other rooms are "
                    "unaffected",
                    zone.name,
                    zone.sensor_id,
                    int(evidence_age),
                    int(self._freshness[zone.slug][0]),
                    int(write_age or 0),
                )
            elif health == HEALTH_STALE:
                _LOGGER.warning(
                    "MXZ: %s sensor %s: no report was witnessed within its %ds "
                    "startup grace (Home Assistant last wrote the entity %ds "
                    "ago): the room is out of automatic demand and its head "
                    "parks at the idle action. Other rooms are unaffected",
                    zone.name,
                    zone.sensor_id,
                    int(self._freshness[zone.slug][1]),
                    int(write_age or 0),
                )
            else:
                _LOGGER.warning(
                    "MXZ: %s sensor %s has no usable reading (missing, "
                    "unavailable or not a finite number): the room is out of "
                    "automatic demand and its head parks at the idle action. "
                    "Other rooms are unaffected",
                    zone.name,
                    zone.sensor_id,
                )
        elif opened and health in HEALTH_ELIGIBLE:
            self._unhealthy_logged.discard(zone.slug)
            _LOGGER.info(
                "MXZ: %s sensor %s is reporting again (%s): automatic demand resumes",
                zone.name,
                zone.sensor_id,
                health,
            )

    @callback
    def wake(self, name: str) -> None:
        """A wait ran out: ask for what ``timing.WAKEUPS`` says, which re-reads everything."""
        if not self.retired:
            self.ask(WAKEUPS[name])

    @callback
    def ask(self, refresh: Refresh | None) -> None:
        """Ask for a compute the way ``refresh`` says; None asks nothing."""
        if refresh is Refresh.NOW:
            self.hass.async_create_task(self.async_refresh_now())
        elif refresh is Refresh.REPORT:
            self.deliveries.request_for_report()
        elif refresh is Refresh.REQUEST:
            self.hass.async_create_task(self.async_request_refresh())

    async def async_request_refresh(self) -> None:
        """Retain current inputs independently of HA's debounce timer.

        While an adopt hold's end is writing to its room, a compute asked for waits: the end asks
        for one once its last write has landed (``_async_adopt_head_change``), and that compute
        reads everything this one would have.
        """
        if self._adopt_writes:
            return
        await self.deliveries.async_request()

    async def _async_ask(self, refresh: Refresh) -> None:
        """Ask for a compute the way ``refresh`` says, waiting for a ``REQUEST`` to be taken
        (``async_request_refresh``) where ``ask`` only schedules it."""
        if refresh is Refresh.REQUEST:
            await self.async_request_refresh()
        else:
            self.ask(refresh)

    async def async_refresh_now(self) -> None:
        """Recompute at once, without waiting out the request cooldown.

        A plan already running is released from waiting on its deliveries,
        as by any new input, and this one computes next.
        """
        if self.retired:
            return
        self.deliveries.release()
        await self.async_refresh()

    async def _async_update_data(self) -> Plan:
        """Serialize plan decisions on every supported HA version."""
        async with self.deliveries.deciding():
            return await self._async_update_data_once()

    async def _async_update_data_once(self) -> Plan:
        """Recompute and apply one plan."""
        plan, effects = self._compute()
        self._applying_plan = plan
        # The never-off guard's releases and repeats last only while the plan parks their head.
        # Read only: the apply below performs the plan, in its own order.
        self.never_off.planned({
            zone.climate_id: self._planned_act_for(zone.climate_id, plan_only=True) for zone in self.zones
        })
        # Before the plan's commands, with this plan as the one being applied
        # (``_plan_room``), while the entities still show the last plan until
        # this one is published below.
        for effect in effects:
            effect()
        # This is computed intent, not delivery confirmation. Per-head software
        # status accompanies it, and in-flight action ownership remains separate.
        self.data = plan
        self.plan_ready = self.plan_ready or self.floor.live
        # Resolve an existing coast wakeup as soon as the decision resolves it;
        # an unrelated pending transport must not postpone its cancellation.
        if not self._coasted:
            self.clock.cancel("coast")
        try:
            await self._apply(plan)
            return plan
        finally:
            self._applying_plan = None
            for arm in arms(self._wakeups(plan)):
                self.perform_arm(arm)

    def _wakeups(self, plan: Plan) -> Wakeups:
        """What the wakeups armed after this compute read (``timing.Wakeups``).

        A head command is an await, so the dwell can run out between the compute and this
        read: ``plan`` deferred the flip while the clock has since passed its end. That wakes
        at once (``timing.dwell_delay``), and the compute it asks for has the dwell over, so
        this cannot chain. A sensor that stops reporting, a head that stays lost, an entity
        that stays "on" and a cloud head that reports nothing new emit nothing, so each has
        its wakeup here; nothing about the room is captured.
        """
        elapsed = self._mode_change_elapsed()
        clock = self.clock()
        wall = dt_util.utcnow().timestamp()
        return Wakeups(
            retired=self.retired,
            clock_retired=self.clock.retired,
            coordinator=self.coordinator_enable,
            standby=self.parked_by_standby(),
            clock=clock,
            wall=wall,
            remaining=-math.inf if elapsed is None else self.hysteresis - elapsed,
            allowed=plan.mode_change_allowed,
            held_back=lambda: held_back(
                plan.rooms,
                current=arbitration_mode(self.current_shared_mode),
                resting=self._resting_bias(),
            ),
            finish_left=finish_left(
                self._finish_wait, arbitration_mode(self.current_shared_mode), clock,
                self.finish_wait, waiting=call_waits(plan.rooms),
            ),
            coasted=self._coasted,
            fresh=list(self._fresh_deadline.values()),
            sights=list(self._sight.values()),
            rooms=[
                Watched(
                    sight=self._sight[zone.climate_id],
                    by_action=zone.hands_off and zone.vote_basis == VOTE_BASIS_ACTION,
                    released=self.hands_off_phase(zone) == "released",
                )
                for zone in self.zones
            ],
            lost_ttl=self.lost_vote_ttl,
            action_hold=self.action_vote_hold,
            comfort_stale_after=self.comfort_stale_after,
            comfort=[self._zone_comfort_reading(zone, wall) for zone in self.zones],
            clouds=self.heads.cloud_waits(clock),
            openings=self.openings.dues(),
        )

    # -- the mode-change hold: clock, record, display -------------------------
    def _mode_change_elapsed(self) -> float | None:
        """Seconds since the last real mode change; None when none is on record."""
        if self._last_mode_change_ts is None:
            return None
        return self.clock() - self._last_mode_change_ts

    def mode_hold_remaining(self) -> float:
        """Seconds the gate still holds a cool/heat change back (0 when it does not).

        The same comparison the plan's ``mode_change_allowed`` makes, read now.
        """
        elapsed = self._mode_change_elapsed()
        return 0.0 if elapsed is None else max(0.0, self.hysteresis - elapsed)

    def mode_hold_attributes(self) -> dict[str, Any]:
        """The thermostats' view of the hold: whole seconds left, and until when.

        Seconds round up, so 0 means the gate is open, never "almost".
        """
        remaining = self.mode_hold_remaining()
        if remaining <= 0:
            return {"mode_change_hold_remaining": 0, "mode_change_hold_until": None}
        until = dt_util.utcnow() + timedelta(seconds=remaining)
        return {
            "mode_change_hold_remaining": math.ceil(remaining),
            "mode_change_hold_until": until.isoformat(timespec="seconds"),
        }

    def _stamp_mode_change(self) -> None:
        """A real mode change happened now: start the hold.

        The caller writes the record (``_record_mode``) once the shared mode
        and the select show the change.
        """
        stamp = stamp_mode_change(
            self.clock, lambda: dt_util.utcnow().timestamp(),
            retired=self.retired, hold=self.hysteresis,
        )
        self._last_mode_change_ts, self._last_mode_change_at = stamp.at, stamp.wall
        if stamp.hold_end is not None:
            self._arm_hold_end(stamp.hold_end)

    def _record_mode(self) -> None:
        """Write the shared mode, whether votes alone set it, the last real
        change's time and finish-first's wait clock to the record, at once.

        The write itself is scheduled; a reload in between reads it from the
        shared store, and Home Assistant flushes it on shutdown. Called after
        the shared-mode select has shown the change, so for any change made
        here the record is never older than the select's restore data
        (restore_shared_mode compares the two).
        """
        if self.retired:
            return
        data: dict[str, Any] = {
            MODE_KEY: self.current_shared_mode,
            MODE_AT_KEY: dt_util.utcnow().timestamp(),
            MODE_BY_VOTES_KEY: self._mode_by_votes,
        }
        if self._last_mode_change_at is not None:
            data[MODE_CHANGE_KEY] = self._last_mode_change_at
        # Finish-first's wait clock, while a call waits in this mode. A wait in another mode
        # ended with the change: the room newly served starts a wait of its own.
        if self._finish_wait is not None and self._finish_wait.mode != arbitration_mode(
            self.current_shared_mode
        ):
            self._finish_wait = None
        if (wait := self._finish_wait) is not None:
            data.update(wait_keys(wait.wall, wait.mode, wait.rooms))
        self._mode_data = data
        self.room_state.save_now(SECTION_MODE)

    def restore_shared_mode(self, restored: str | None, restored_at: float | None) -> str:
        """The shared mode a start resumes in; the select calls this once.

        ``restored`` is the select's restored option (None: no restore data)
        and ``restored_at`` when that state last changed (wall clock). The
        record is written at every change, at once, and restore data only
        every 15 minutes and at a stop, so where the two disagree the record
        wins unless the restore data is newer: then the mode changed while a
        version that did not keep it in the record ran, it is not known
        whether votes set it, and the record is brought up to date. Where they
        agree the record also says whether votes set the mode (the select's
        state is written anew at every start, so its time says nothing then).
        ``resume.resumed_mode`` decides.
        """
        record = self._mode_record
        mode, by_votes = resumed_mode(record, restored, restored_at)
        self.current_shared_mode = mode
        self._mode_by_votes = by_votes
        if record.mode not in (None, mode):
            self._record_mode()
        return mode

    def _arm_hold_end_timer(self) -> None:
        """Re-render the entities when the hold ends, and do nothing else.

        It asks for no refresh and decides nothing: a flip the hold deferred
        has the dwell wakeup for that. This only keeps the hold attributes
        honest when nothing else would write them at the end.
        """
        self._arm_hold_end(hold_end_arm(self.mode_hold_remaining(), retired=self.retired))

    def _arm_hold_end(self, arm: Arm) -> None:
        """Arm the hold-end re-render ``arm`` says, or cancel it for a delay of None."""
        delay = arm.delay
        if delay is None:
            self.clock.cancel("hold_end")
            return

        @callback
        def _fire() -> None:
            if not self.retired:
                self.async_update_listeners()

        self.clock.call_later(delay, _fire, name="hold_end")

    # -- actuator (mirrors script.mxz_coordinate) ---------------------------
    async def _apply(self, plan: Plan) -> None:
        """Schedule each head's ordered plan writes, record the mode, then wait; idempotent.

        :func:`planner.apply_plan` decides each head's part and the write-back, one at a time;
        this performs each part before it asks for the next, so each head is read when the
        apply reaches it, after the heads before it were done. Nothing is awaited between the
        compute and the mode's writeback, so a person's pick is either read by this plan or
        made after its record, and no head's outcome, a reload or a new input can skip the
        record of a change already sent to the heads.
        """
        # A hand-back (P3) is for this apply only: one skipped (Coordinator off, a standby
        # park, no plan yet) leaves the head as MXZ left it.
        handbacks = self.floor.take_handbacks()
        shared = self._apply_shared()
        gate = apply_gate(plan, shared)
        if gate not in (None, "standby"):
            for zone in self.zones:
                self.heads.undelivered(zone.climate_id, gate)
            return
        zones = iter(self.zones)
        tasks = []
        for part in apply_plan(
            plan,
            (self._apply_head(zone, room) for zone, room in zip(self.zones, plan.rooms)),
            shared,
        ):
            if isinstance(part, ModeWriteBack):
                self._write_back_mode(part)
                continue
            task = self._perform_head(next(zones), part, plan.state, handbacks)
            self.heads.undelivered(part.climate_id, part.skip)
            if task is not None:
                tasks.append(task)
        await self.deliveries.async_wait(tasks)
        if gate is None:
            await self.openings.async_restore_vanes()

    def _apply_head(self, zone: Zone, room: RoomPlan) -> ApplyHead:
        """One room's head as the apply reads it when it reaches it (``planner.ApplyHead``)."""
        cid = zone.climate_id
        head = self.hass.states.get(cid)
        heat_target, cool_target = self.zone_side_targets(zone)
        floor = room.floor_want
        return ApplyHead(
            climate_id=cid,
            vane_kick=cid in self._vane_kicks,
            settling=partial(self._head_change_settling, cid),
            turn_on_waits=cid in self._turn_on_waits,
            paused=self.openings.paused(zone),
            head=None if head is None else head.state,
            hands_off=self.hands_off_phase(zone),
            released=zone.slug in self._hands_off_released,
            busy=self.deliveries.busy(cid),
            # The head's first mode since the start is still awaited, and the room is on or
            # a witnessed turn-on waits for adoption in a disabled room: MXZ makes up no
            # command for a mode it has not seen (planner._head_apply skips the head while it
            # shows no state). A room a person turned off still parks.
            startup=zone.slug in self._startup_resume or (
                cid in self._awaiting_start_mode and (zone.enable or cid in self._turn_on_waits)
            ),
            enabled=zone.enable,
            target=float(zone.target),
            heat_target=float(heat_target),
            cool_target=float(cool_target),
            floor_clear=self.floor.clear(zone, floor) if floor else None,
            taken_over=self.floor.taken_over(zone.slug),
            coil_dry=partial(self._coil_dry_memory, cid),
            grid=self.heads.grid.read(cid),
        )

    def _coil_dry_memory(self, climate_id: str) -> CoilDryMemory:
        """This head's coil-dry memory as it is now (``planner.CoilDryMemory``)."""
        return CoilDryMemory(
            last_run=self._last_active.get(climate_id),
            waiting=self.clock.waiting("dry", climate_id),
        )

    def _apply_shared(self) -> ApplyShared:
        """What every head's apply reads (``planner.ApplyShared``)."""
        return ApplyShared(
            retired=self.retired,
            coordinator=self.coordinator_enable,
            standby=(
                (MODE_OFF if self.inhibit_action == INHIBIT_ACTION_OFF else MODE_FAN_ONLY)
                if self.parked_by_standby() else None
            ),
            inhibited=self.inhibited,
            eco=self.eco_active(),
            idle_action=self.idle_action,
            coil_dry_seconds=self.coil_dry_seconds,
            clock=self.clock(),
            settings=SetpointSettings(
                clamp_min=self.clamp_min,
                clamp_max=self.clamp_max,
                band=self.setpoint_band,
                step=self.target_step,
                eco_cool_max=self.eco_cool_max,
                eco_heat_min=self.eco_heat_min,
            ),
            mode=self.current_shared_mode,
            by_votes=self._mode_by_votes,
            resting=self._resting_bias(),
        )

    def _perform_head(
        self, zone: Zone, head: HeadApply, state: str,
        handbacks: dict[str, tuple[tuple[str, float, float], int, tuple[Any, ...] | None]],
    ) -> asyncio.Task[Any] | None:
        """Do one head's part of the apply, step by step; return the delivery queued, if any."""
        task = None
        for step in head.steps:
            task = self._perform_step(zone, step, state, handbacks) or task
        return task

    def _perform_step(
        self, zone: Zone, step: HeadStep, state: str,
        handbacks: dict[str, tuple[tuple[str, float, float], int, tuple[Any, ...] | None]],
    ) -> asyncio.Task[Any] | None:
        """Do one step of a head's part of the apply; return the delivery it queued, if any."""
        cid = zone.climate_id
        match step:
            case DryNotice():
                self.dry.notice_parked(zone)
            case FanRead(act):
                self.fan.read(cid, act)
            case HandBack():
                # A floor run ended on a head a person was already running that way: theirs
                # again, as they had it (P3).
                return self.floor.queue_handback(zone, handbacks.get(zone.slug))
            case Landed():
                self._hands_off_released.add(zone.slug)
            case Queue(command, taken):
                if not zone.enable and command.mode in (MODE_HEAT, MODE_COOL):
                    # A disabled room's head runs only for its freeze floor or overheat ceiling:
                    # the head is on by MXZ from here, not by a person, so a disable that
                    # mirrored an off at the head is an ordinary disable again and the park
                    # that ends the run goes out (never_off.py).
                    self._disabled_at_head.discard(zone.slug)
                args = (cid, command.mode, command.low, command.high, command.delta, command.fan, command.parked_target)
                if command.mode in (MODE_HEAT, MODE_COOL) and command.fan is None and self.floor.tripped(zone.slug):
                    task = self.deliveries.queue(*args, kind="floor_safety")
                else:
                    task = self.deliveries.queue(*args)
                if task is not None and taken:
                    self.floor.expect_command(zone, state, command.low, command.high)
                return task
            case _:
                self.perform_head_step(cid, step)
        return None

    def perform_head_step(self, climate_id: str, step: MemoryStep) -> None:
        """Keep this head's last run, or arm or cancel one of its wakeups."""
        if isinstance(step, LastRun):
            self._last_active[climate_id] = step.run
        else:
            self.perform_arm(step)

    def perform_arm(self, arm: Arm | CancelAll) -> None:
        """Arm this wakeup, which asks what ``timing.WAKEUPS`` says when it runs; cancel it for
        a delay of None, or every one of its name for ``CancelAll``."""
        if isinstance(arm, CancelAll):
            self.clock.cancel_all(arm.name)
        elif arm.delay is None:
            self.clock.cancel(arm.name, arm.key)
        else:
            self.clock.call_later(
                arm.delay, partial(self.wake, arm.name), name=arm.name, key=arm.key
            )

    def _write_back_mode(self, step: ModeWriteBack) -> None:
        """The plan's mode becomes the shared mode, stamped and recorded.

        Called with the heads' commands queued and none of them run yet.
        :func:`planner.mode_write_back` said what changes, whether the hold starts, and
        whether the record is written; this does it, in that order.
        """
        self.current_shared_mode, self._mode_by_votes = step.mode, step.by_votes
        self._planned_mode = step.mode
        if step.stamp:
            self._stamp_mode_change()
        if step.changed:
            self.async_update_listeners()  # let the shared-mode select re-render
        if step.record:
            self._record_mode()

    def room_reports(self, zone: Zone) -> RoomReports:
        """What this room's other controllers report now (``plan.RoomReports``).

        Each fact is read from the controller that owns it, here and nowhere else, each
        time a row is rendered: the fan hold is the truth the Fan auto switch shows, a
        pending restore first, and a failed or refused send is in the delivery.
        """
        return RoomReports(
            fan_hold=not self.fan.auto_is_on(zone.climate_id),
            control_reasons=self._control_reasons(zone),
            floor=self.floor.attributes(zone),
            delivery=self.deliveries.attributes(zone.climate_id),
            head=self.heads.attributes(zone),
        )

    def room_rows(self) -> list[dict[str, Any]]:
        """The current plan's room rows, each around its room's current reports."""
        rooms = self.data.rooms if self.data else []
        return [room.to_attributes(self.room_reports(zone)) for room, zone in zip(rooms, self.zones)]

    def plan_attributes(self) -> dict[str, Any]:
        """The current plan with its room rows, as diagnostics shows it; nothing before one."""
        return self.data.to_attributes(self.room_rows()) if self.data else {}

    def room_details(self) -> list[dict[str, Any]]:
        """Each room's row as the plan sensor shows it, useful even without a current plan.

        Only the plan sensor carries the head's ``last_updated``, as of this publish.
        The room thermostat re-renders on every head event, so a live copy
        there would turn each head attribute-only update into a state event and
        recorder row; the head entity already shows its own time.
        """
        rooms = self.data.rooms if self.data else []
        details = []
        for i, zone in enumerate(self.zones):
            reports = self.room_reports(zone)
            head = self.hass.states.get(zone.climate_id)
            details.append({
                **(rooms[i].to_attributes(reports) if i < len(rooms) else {"name": zone.name}),
                # Already in a plan's row, at its place there. A room with no plan yet shows them too.
                **reports.delivery,
                **self.heads.parked_attributes(zone.climate_id),
                "head_state_updated_at": head.last_updated.isoformat() if head else "not yet recorded",
                "control_reasons": reports.control_reasons,
            })
        return details

    def start_points(self, zone: Zone) -> dict[str, Any]:
        """This room's start points as of the latest computed plan.

        Read from the plan the room thermostat shares with the plan sensor, so
        both change together on the recompute a settings change requests. Each
        key reads None until a plan exists.
        """
        rooms = self.data.rooms if self.data else []
        points: dict[str, Any] = next(
            (rooms[i].start_points for i, known in enumerate(self.zones)
             if known is zone and i < len(rooms)),
            {},
        )
        return {key: points.get(key) for key in START_POINT_KEYS}

    @callback
    def redraw_rooms(self) -> None:
        """Re-render the room surfaces (each thermostat, the plan sensor) now.

        Only a re-render, no decision: the plan and the head writes are unchanged.
        """
        for listener in tuple(self._delivery_listeners):
            listener()

    @callback
    def async_add_delivery_listener(
        self, listener: Callable[[], None], climate_id: str | None = None,
    ) -> Callable[[], None]:
        """Observe software delivery without a refresh-completion notification.

        ``climate_id``: the head of the room the listener shows, so it is called
        for that room's changes only. None (the plan sensor): for every room's.
        """
        self._delivery_listeners[listener] = climate_id

        @callback
        def unsubscribe() -> None:
            self._delivery_listeners.pop(listener, None)

        return unsubscribe

    def publish_delivery(self, climate_id: str | None = None) -> None:
        """Publish changed diagnostics, without another decision.

        ``climate_id`` names the head whose delivery changed; None, every head
        (a retirement, a fault). Nothing is copied onto the plan: each surface
        reads the room's reports as it is written (``room_reports``). The room
        surfaces are written at the end of this event-loop turn, once however
        many steps publish in it, and only the plan sensor and the named rooms'
        surfaces. A step that lasts past the turn (a call its head has not
        returned) is shown while it lasts; a state that changes again in the
        same turn is shown as the turn leaves it. The flush is a task Home
        Assistant tracks, so whatever waits for HA's pending work waits for it.
        """
        self._unpublished.add(climate_id)
        if self._publish_task is None:
            self._publish_task = self.hass.async_create_task(
                self._async_flush_delivery(), "mxz_coordinator publish delivery", eager_start=False,
            )
        successor = getattr(self.config_entry, "runtime_data", None)
        if isinstance(successor, MXZCoordinator) and successor is not self and not successor.retired:
            # The old handler may return after unload; publish that software
            # observation on the current incarnation's existing room surfaces.
            successor.publish_delivery(climate_id)

    async def _async_flush_delivery(self) -> None:
        """Write each listener whose room was published since the last flush, once."""
        self._publish_task = None
        rooms, self._unpublished = self._unpublished, set()
        for listener, shows in tuple(self._delivery_listeners.items()):
            if shows is None or None in rooms or shows in rooms:
                listener()

    def parked_by_standby(self) -> bool:
        """Whether an inhibit hold is parking every head at one fixed mode.

        The `eco` hold is not a park: it falls through to the normal plan.
        """
        return self.inhibited and self.inhibit_action in (
            INHIBIT_ACTION_OFF,
            INHIBIT_ACTION_FAN_ONLY,
        )

    def eco_active(self) -> bool:
        """Whether the eco protection band is in effect: the user's eco-idle
        switch, OR an external inhibit hold configured to hold at the eco band."""
        return self.eco_idle or (
            self.inhibited and self.inhibit_action == INHIBIT_ACTION_ECO
        )

    # -- idle action (fan_only / off / off_after_dry) -----------------------
    def _idle_park(self, climate_id: str) -> IdlePark:
        """What :func:`planner.idle_for` says of this head now, changing nothing."""
        state = self.hass.states.get(climate_id)
        return idle_for(
            climate_id, self.idle_action, self._last_active.get(climate_id),
            state.state if state is not None else None, self.coil_dry_seconds, self.clock(),
            dry_waiting=self.clock.waiting("dry", climate_id),
        )

    def _idle_act_for(self, climate_id: str) -> str:
        """The terminal parking mode (fan_only|off) for a non-running head now.

        :func:`planner.idle_for` decides (``_idle_park``), with the coil-dry memory rebuilt from
        what the head shows after a restart; this performs what reading it does
        (``IdlePark.steps``): the rebuilt memory kept, the coil-dry wakeup armed.
        """
        park = self._idle_park(climate_id)
        for step in park.steps:
            self.perform_head_step(climate_id, step)
        return park.idle

    def note_head_act(self, climate_id: str, steps: DeliverySteps, act: str, at: float) -> None:
        """A head driver is sending this head ``act`` for the plan, at ``at``.

        ``steps`` (``planner.delivery_steps``) says what that does to its coil-dry memory
        (``DeliverySteps.note``): the act kept as its last run, which the coil-dry dwell
        counts from, and its coil-dry wakeup cancelled.
        """
        for step in steps.note(climate_id, act, at):
            self.perform_head_step(climate_id, step)

    def _planned_act_for(self, entity_id: str, *, plan_only: bool = False) -> str | None:
        """The action owning this head's writes, else the current plan's action
        (``planner.planned_act``). With ``plan_only``, the plan's alone, read without changing
        anything: no delivery running on the head counts, and the head's idle park is read
        (``_idle_park``), not performed.

        Lets the off-drift self-heal tell a plan-parked off head (idle_action off, eco) from a
        genuine wall-remote off during an active call: the former must not be "healed" back
        awake.
        """
        active = None if plan_only else self.deliveries.current(entity_id)
        plan, found = self._plan_room(entity_id)
        return planned_act(
            active=active.act if active else None,
            paused=any(
                zone.climate_id == entity_id and self.openings.paused(zone) for zone in self.zones
            ),
            state=plan.state if plan else None,
            engage=None if found is None else found[1].engage,
            enabled=found is not None and found[0].enable,
            eco=self.eco_active(),
            idle=(lambda: self._idle_park(entity_id).idle) if plan_only else partial(self._idle_act_for, entity_id),
            left=None if found is None else found[1].left_alone,
            kept_fan_only=found is not None and found[1].kept_fan_only,
        )

    def _plan_room(self, entity_id: str) -> tuple[Plan | None, tuple[Zone, RoomPlan] | None]:
        """The plan being applied, else the current one, and this head's room and its row in it
        (None for a head no room of it has)."""
        plan = self._applying_plan if self._applying_plan is not None else self.data
        found = None if plan is None else next(
            ((zone, room) for zone, room in zip(self.zones, plan.rooms) if zone.climate_id == entity_id),
            None,
        )
        return plan, found

    def _zone_of(self, climate_id: str) -> Zone | None:
        return next((zone for zone in self.zones if zone.climate_id == climate_id), None)

    def fan_boost_range(self, climate_id: str) -> tuple[str | None, str | None]:
        """The head's room's own lowest and highest boost speeds (``fan_hold.FanHost``)."""
        zone = self._zone_of(climate_id)
        return (None, None) if zone is None else (zone.fan_boost_min, zone.fan_boost_max)

    # -- vane apply / kick ----------------------------------------------------
    async def async_apply_vane(self, climate_id: str, vane_id: str, option: str) -> None:
        """Apply a vane option for a head, kicking an OFF head awake to do it.

        A powered-off head can't move its louvre and forgets vane commands on
        power-up, so when the head is off (eco/away, or a disabled zone) the
        coordinator briefly runs it in fan_only, commands the vane, then hands
        the head back to the plan. A running head just gets the select write
        (the firmware applies it live). With the kill-switch off we never touch
        the head — best-effort select write only.
        """
        if self.retired:
            return
        zone = self._zone_of(climate_id)
        if (
            zone is not None and self.openings.paused(zone)
            and self.coordinator_enable and not self.inhibited
        ):
            # Door/window pause: no kick (it would run the head with the
            # window open). The pick is kept for the resume, which sends it.
            self.openings.keep_vane(zone, vane_id, option)
            self.redraw_rooms()
            return
        state = self.hass.states.get(climate_id)
        running = state is not None and state.state not in (
            MODE_OFF,
            *UNAVAILABLE_STATES,
        )
        # Suppress the kick while held: a kick runs an off head in fan_only,
        # which would wake a head the standby hold deliberately parked. A
        # best-effort select write only (a powered-off head ignores it).
        if running or not self.coordinator_enable or self.inhibited:
            await self._select_option(vane_id, option)
            return
        self._vane_pending[climate_id] = (vane_id, option)
        if climate_id in self._vane_kicks:
            return  # the in-flight kick will pick up the newest pending option
        # eager_start=False so the registry entry — which *is* the kick's
        # ownership token — exists before the coroutine's first ownership check.
        self._vane_kicks[climate_id] = self.hass.async_create_task(
            self._vane_kick(climate_id),
            eager_start=False,
        )

    async def _vane_kick(self, climate_id: str) -> None:
        """fan_only -> apply pending vane option(s) -> off -> re-assert plan.

        Every await here is a real Home Assistant service call or a real delay,
        so the kill-switch, the standby hold or an unload can land between any
        two steps. Ownership is rechecked after each one: a kick that has been
        retired stops commanding, and the retiring path — not this task — parks
        the head it woke.
        """
        try:
            if not self._owns_vane_kick(climate_id):
                return
            # The guard records wake ownership immediately before issuance,
            # after the call has acquired this head's delivery lock.
            await self.deliveries.async_send(
                climate_id, "set_hvac_mode", {"hvac_mode": MODE_FAN_ONLY},
                guard=partial(self._vane_kick_issues, climate_id, waking=True), kind="vane_kick",
            )
            if not self._owns_vane_kick(climate_id):
                return
            woke = climate_id in self._vane_kick_woken
            if woke:
                await asyncio.sleep(self._vane_kick_spinup)
                if not self._owns_vane_kick(climate_id):
                    return
            while (pending := self._vane_pending.pop(climate_id, None)) is not None:
                await self._select_option(*pending)
                if not self._owns_vane_kick(climate_id):
                    return
                await asyncio.sleep(self._vane_kick_apply)
                if not self._owns_vane_kick(climate_id):
                    return
            if not woke:
                return  # The head was already running. Only the vane pick was ours.
            await self.deliveries.async_send(
                climate_id, "set_hvac_mode", {"hvac_mode": MODE_OFF},
                guard=partial(self._vane_kick_issues, climate_id, waking=False), kind="vane_kick",
            )
            self._vane_kick_woken.discard(climate_id)  # parked, nothing owed
            if not self._owns_vane_kick(climate_id):
                return
            await self.async_request_refresh()
        finally:
            # Only the current owner cleans up: a retired task must not erase a
            # newer kick's entry, and must leave an unparked head to retirement.
            if self._vane_kicks.get(climate_id) is asyncio.current_task():
                self._vane_kicks.pop(climate_id, None)
                self._vane_pending.pop(climate_id, None)

    def _vane_kick_issues(self, climate_id: str, *, waking: bool) -> bool:
        """Whether the kick still owns its head as its call is sent; a wake is recorded then.

        A wake takes ownership only if the head still shows off when its turn comes.
        The off that ends it goes only to a head still showing the kick's fan_only, read
        as the call goes out: a head showing anything else was taken over (a person turned it
        on at the wall during the kick, say), and that choice stands, as it does for the
        retiring path's cleanup (``_restore_woken_heads``). The plan then judges the head.
        """
        if not self._owns_vane_kick(climate_id):
            return False
        state = self.hass.states.get(climate_id)
        if state is None or state.state != (MODE_OFF if waking else MODE_FAN_ONLY):
            return False
        if waking:
            self._vane_kick_woken.add(climate_id)
        return True

    def _owns_vane_kick(self, climate_id: str) -> bool:
        """True while the calling task still owns this head's live kick."""
        return (
            not self.retired
            and self.coordinator_enable
            and not self.inhibited
            and self._vane_kicks.get(climate_id) is asyncio.current_task()
        )

    async def _async_retire_vane_kicks(self) -> None:
        """Disown, cancel and bound-wait every kick, then park what it woke.

        Dropping the registry entry first is what actually stops the commands:
        a task that resumes after this can never pass _owns_vane_kick again,
        whether or not it honors the cancellation.
        """
        tasks = tuple(self._vane_kicks.values())
        for climate_id in tuple(self._vane_kicks):
            task = self._vane_kicks.pop(climate_id, None)
            self._vane_pending.pop(climate_id, None)
            self.deliveries.disown_task(climate_id, task)
        self.publish_delivery()
        for task in tasks:
            task.cancel()
        if tasks:
            # asyncio.wait, not wait_for/gather: cancellation is a request, and
            # a third-party service handler that defers it must not hold up an
            # unload. A deferred task is disowned already and cannot command.
            _done, pending = await asyncio.wait(tasks, timeout=self._vane_kick_retire)
            if pending:
                _LOGGER.warning(
                    "MXZ: %d vane kick(s) did not unwind within %ss; "
                    "they are disowned and can no longer command a head",
                    len(pending),
                    self._vane_kick_retire,
                )
        await self._restore_woken_heads()

    async def _restore_woken_heads(self) -> None:
        """Park heads this coordinator ran up to fan_only for a kick.

        The kick's own ``off`` restore is what hands a temporarily woken head
        back to the plan; a retired kick never gets to send it, so the retiring
        path sends it here instead. Only a head
        still sitting in the fan_only *we* commanded is parked — anything else
        means someone took the head over, and that choice stands. This existing
        cleanup can run while its wake handler is still pending. It neither
        releases that handler's lock nor admits ordinary queued replacements.
        """
        for climate_id in tuple(self._vane_kick_woken):
            self._vane_kick_woken.discard(climate_id)
            state = self.hass.states.get(climate_id)
            if state is None or state.state != MODE_FAN_ONLY:
                continue
            try:
                # Keep this exception inside the own-wake/reported-mode guard.
                # Its return must not overwrite an outstanding wake's status.
                await self.deliveries.async_send_cleanup(
                    climate_id, "set_hvac_mode", {"hvac_mode": MODE_OFF}, kind="vane_kick",
                )
            except HomeAssistantError as err:
                _LOGGER.error(
                    "MXZ: parking %s after its vane kick failed "
                    "(zone degraded, others continue): %s",
                    climate_id,
                    err,
                )

    async def _select_option(self, vane_id: str, option: str) -> None:
        await self.hass.services.async_call(
            "select",
            "select_option",
            {"entity_id": vane_id, "option": option},
            blocking=True,
        )

    # -- triggers -----------------------------------------------------------
    @callback
    def _on_input_change(self, _event: Event[EventStateChangedData]) -> None:
        """Request a refresh for the reading already recorded at the state write."""
        if self.retired or not self.plan_ready:
            return
        generation = self.deliveries.generation

        async def _request_current_input() -> None:
            # A decision since this receipt already read the current sensor
            # states. Do not turn the rest of that burst into a delivery retry.
            if self.deliveries.generation == generation:
                await self.async_request_refresh()

        self.hass.async_create_task(_request_current_input(), eager_start=False)

    @callback
    def _on_input_report(self, event: Event[EventStateReportedData]) -> None:
        """A temp sensor re-reported the SAME value.

        It is observed first, exactly as a changed write is, at its own
        immutable receipt (:meth:`_observe_input`): an unchanged write carries
        the marker of the write before it, and when that write was rejected —
        a sample time still in the future when it arrived — the record still
        holds the older accepted marker, so this new report of the same sample
        is the one that can recover the room. A rewrite of an accepted marker
        moves neither the receipt nor the deadline (:func:`sample_evidence`).

        Then: an unchanged write is exactly the report an unhealthy or
        provisional room is waiting for: it recovers a stale or invalid room,
        and it replaces a provisional room's startup grace with that report's
        own evidence deadline — which can be much sooner than the grace. A
        healthy or unknown-cadence room learns nothing from it (the value did
        not change, and its deadline is re-read when it next matters), so a
        chatty sensor cannot turn this stream into a recompute treadmill.
        """
        if self.retired:
            return
        self._observe_input(event)
        if not self.plan_ready:
            return
        entity_id: str = event.data["entity_id"]
        self.ask(same_reading_refresh(
            self._health.get(zone.slug) for zone in self.zones if zone.sensor_id == entity_id
        ))

    @callback
    def _observe_input(
        self, event: Event[EventStateChangedData] | Event[EventStateReportedData]
    ) -> None:
        """Record one sensor write as the observation it is (:meth:`_observe_report`).

        The event's ``time_fired`` is the instant HA stamped into this write's
        ``last_reported`` — and, unlike that field, it never moves.
        """
        entity_id: str = event.data["entity_id"]
        receipt = event.time_fired_timestamp
        for zone in self.zones:
            if zone.sensor_id == entity_id:
                self._observe_reading(zone, event.data.get("new_state"), receipt, receipt)
                if zone.leave_alone and self._park_reasons.get(zone.slug) == "no_reading":
                    # The offline planner waits for a mode on recovery. Its
                    # previous safety park must not survive that wait.
                    head = self.hass.states.get(zone.climate_id)
                    if (head is None or head.state in UNAVAILABLE_STATES) and self._reading_now(zone)[0]:
                        self._cancel_park(zone)

    @callback
    def _on_heartbeat(self, _now: Any) -> None:
        """15-min drift re-assert."""
        self.hass.async_create_task(self.async_request_refresh())

    @callback
    def _on_recompute_event(self, _event: Event) -> None:
        """mxz_recompute event (manual / proxy) -> recompute."""
        self.hass.async_create_task(self.async_request_refresh())

    @callback
    def _on_ha_start(self, _hass: HomeAssistant) -> None:
        """After HA start, recompute once entities have had time to settle."""
        self.clock.call_later(STARTUP_RECOVER_DELAY, self._on_startup_timer, name="startup")

    @callback
    def _on_startup_timer(self) -> None:
        # Startup has settled: this recompute logs any room still unusable.
        self._startup_quiet = startup_quiet(running=self._set_up_running, startup_ran=True)
        self.wake("startup")

    # -- self-heal A (band drift) -------------------------------------------
    @callback
    def _on_head_change(self, event: Event[EventStateChangedData]) -> None:
        """A head reported: do what :func:`planner.report_steps` says, step by step.

        It tracks the head's inputs (its fan echo, MXZ's write memory, its sight), its
        startup seed, a floor run or a paused room a person takes back, and the band, off and
        adopt holds, then asks for the compute the report needs. A report of a run a parked
        setpoint woke (``HeadDrivers.observe_parked``, read first, told whether the room holds
        the report's Dry and whether its switches as they read now want no setpoint of the head,
        ``planner.wants_no_setpoint``) is MXZ's doing, not a person's change: nothing in it is
        adopted, and it asks for a compute, which parks the head again (its Dry is no Dry the
        plan holds).
        """
        entity_id: str = event.data["entity_id"]
        new_state = event.data.get("new_state")
        old_state = event.data.get("old_state")
        mode = new_state.state if new_state else None
        if mode is None or mode in UNAVAILABLE_STATES:
            self._away.add(entity_id)
        self.heads.observe_features(entity_id, new_state)
        self.never_off.observe(entity_id, old_state.state if old_state else None, mode)
        dry_allowed = self.dry.allowed(entity_id, mode)
        zone = self._zone_of(entity_id)
        if (
            zone is not None and zone.slug in self._overrun_modes
            and mode is not None and mode not in UNAVAILABLE_STATES
        ):
            if mode != self._overrun_modes[zone.slug]:
                self._overrun_modes.pop(zone.slug)
            else:
                usable, temp = self._reading_now(zone)
                if usable and not self._check_overrun(zone, new_state, temp):
                    self._cancel_park(zone)
        woke = self.heads.observe_parked(
            entity_id, new_state, self.clock(), held=dry_allowed, before=old_state,
            idle=zone is not None and wants_no_setpoint(
                coordinator=self.coordinator_enable, paused=self.openings.paused(zone),
                enabled=zone.enable, eco=self.eco_active(), inhibited=self.inhibited,
            ),
        )
        if zone is not None and zone.leave_alone and self.heads.leave_alone_report(
            entity_id, mode, self.clock(),
        ):
            # The guard stopped the head for changing mode without MXZ: the plan parks it.
            self.ask(Refresh.REQUEST)
        sight = self._sight.get(entity_id)
        active = self.deliveries.current(entity_id)
        stale = self.heads.stale_report(entity_id, mode=mode)
        key = (entity_id, "adopt")
        if (
            entity_id in self._turn_on_waits and entity_id not in self._adopt_moved
            and mode not in (None, *UNAVAILABLE_STATES)
        ):
            self._resume_turn_on(entity_id)
        cloud = self.heads.cloud(entity_id)
        # During restore several reports can arrive before we judge the
        # first. A later outage cannot erase an already witnessed turn-on.
        reported = new_state if zone is not None and zone.leave_alone else None
        classification = self._read_report(entity_id, old_state, new_state) if new_state is not None else None
        actors = classification.field_actors if classification else {}
        mode_echo = actors.get(HEAD_WRITE_MODE) == MXZ_ECHO
        report = ReportedHead(
            key=entity_id,
            mode=mode,
            attributes=new_state.attributes if new_state else {},
            old_mode=old_state.state if old_state else None,
            old_attributes=old_state.attributes if old_state else {},
            accept=self.accept_head_changes and not woke,
            mirrored_off=zone is not None and zone.slug in self._disabled_at_head
            and self._leaves_alone(zone, reported=reported),
            cloud=cloud is not None,
            sight=sight is not None,
            released_by_action=zone is not None and zone.vote_basis == VOTE_BASIS_ACTION
            and self.hands_off_phase(zone) == "released",
            startup=zone is not None and zone.slug in self._startup_resume,
            owned_off=active is None or active.act == MODE_OFF,
            parking=zone is not None and self.hands_off_phase(zone) == "parking",
            kicking=entity_id in self._vane_kicks or entity_id in self._vane_kick_woken,
            floor_run=zone is not None and self.hands_off_phase(zone) == "floor",
            paused=zone is not None and self.openings.paused(zone),
            stale=stale,
            allow_dry=zone is not None and zone.allow_dry,
            dry_allowed=dry_allowed,
            enabled=self._enable_for(entity_id),
            eco_idle=self.eco_idle,
            inhibited=self.inhibited,
            unresponsive=cloud is not None and cloud.unresponsive,
            pending=self._adopt_moved.get(entity_id, set()),
            holding=self.clock.waiting("heal", key),
            hands_off_head=partial(self._hands_off_head, entity_id),
            dry_reported=partial(self.dry.head_reported, entity_id, old_state, new_state, stale=stale),
            planned=partial(self._planned_act_for, entity_id),
            clock=self.clock,
            adoption=partial(self._adoption, entity_id, reported=reported, mode_echo=mode_echo),
            declined=partial(self._turn_on_declined, entity_id, reported=reported),
        )
        for step in report_steps(report):
            match step:
                case FanShown(fan):
                    self.fan.head_reported(entity_id, fan)
                    if (
                        actors.get(HEAD_WRITE_FAN) != CLOUD_STALE and mode not in UNAVAILABLE_STATES
                        and not self.inhibited and not report.kicking and not self.retired
                        and zone is not None and self.hands_off_phase(zone) is None
                        and not self.floor.tripped(zone.slug) and not report.unresponsive
                        and self.coordinator_enable
                    ):
                        self.fan.observe_report(entity_id, fan)
                case WritesShown():
                    self._head_writes_caught_up(entity_id, old_state, new_state)
                    if (
                        mode == MODE_OFF and report.old_mode != MODE_OFF and zone is not None
                        and (not zone.enable or report.old_mode in (None, *UNAVAILABLE_STATES))
                        and self._leaves_alone(zone, reported=reported)
                    ):
                        # Neither a reconnect nor an off in an already disabled
                        # room gets an adopt hold. Remember the reported off even
                        # if it arrived before MXZ needed to send its own park.
                        self._head_change_seen(entity_id, new_state, (HEAD_WRITE_MODE,))
                case SightLost(observe_old):
                    # Lost sight of it: what it showed just before is its last-known vote,
                    # even if no compute ran in between.
                    clock = self.clock()
                    if observe_old:
                        old = cast("State", old_state)
                        cast("HeadSight", sight).observe(
                            old.state, old.attributes.get(ATTR_HVAC_ACTION), clock
                        )
                    cast("HeadSight", sight).lose(clock, dt_util.utcnow().timestamp())
                case SeedCancelled():
                    self._startup_resume[cast("Zone", zone).slug] = ""
                case Landed():
                    self._hands_off_released.add(cast("Zone", zone).slug)
                case SightObserved():
                    # Any run MXZ drove ends here, not at the next compute: a person's heat
                    # before that one is not that run stopping, so it starts no hold.
                    cast("HeadSight", sight).observe(
                        cast("str", mode), cast("State", new_state).attributes.get(ATTR_HVAC_ACTION),
                        self.clock(),
                    )
                case FloorYielded():
                    self.floor.yield_to_person(cast("Zone", zone), dt_util.utcnow().timestamp())
                case TakenOver():
                    self.openings.take_over(cast("Zone", zone))
                    if new_state is not None and new_state.state in (MODE_COOL, MODE_HEAT):
                        # A head turned on through a door/window pause is no head MXZ left on:
                        # the plan parks it again where the room is at its target (docs:
                        # "parked again ... during a door/window pause"), and the never-off
                        # guard lets that park out for this stretch. No switch takes it as a
                        # parked head a person turned on either.
                        self.never_off.release(entity_id, declined=True)
                case Arm():
                    self._heal(step)
                case LastRun(run):
                    self._last_active[entity_id] = run
                case HeadReport():
                    if mode_echo and step.pending and "mode" not in report.pending:
                        step = replace(step, pending=step.pending - {"mode"})
                    self._perform_head_report(entity_id, step, reported=reported)
                case Refresh():
                    self.ask(step)
        if classification is not None and classification.changed:
            self.room_state.changed()
            self.arm_write_expiry(entity_id)
        if classification is not None and classification.refresh:
            self.ask(Refresh.NOW if classification.expired else Refresh.REPORT)
        elif woke:
            self.ask(Refresh.REQUEST)

    @callback
    def _arm_or_cancel(
        self, entity_id: str, kind: str, condition: bool, delay: float
    ) -> None:
        """(Re)arm a debounce wait for a drift condition, or cancel it if cleared."""
        key = (entity_id, kind)
        if condition:
            self.clock.call_later(delay, partial(self._on_heal_timer, key), name="heal", key=key)
        else:
            self.clock.cancel("heal", key)

    @callback
    def _on_heal_timer(self, key: tuple[str, str]) -> None:
        """A heal wait ran: an adopt hold ends, or a drift that persisted past its debounce
        window is healed (``planner.heal_due``)."""
        entity_id, kind = key
        if kind == "adopt":
            self.hass.async_create_task(self._async_adopt_head_change(entity_id))
            return
        state = self.hass.states.get(entity_id)
        mode = state.state if state else None
        refresh = heal_due(
            kind, mode,
            hands_off_head=partial(self._hands_off_head, entity_id),
            dry_allowed=partial(self.dry.allowed, entity_id, mode),
            enabled=self._enable_for(entity_id),
            eco_idle=self.eco_idle,
            planned=partial(self._planned_act_for, entity_id),
            stale=partial(self.heads.stale_report, entity_id, mode=mode),
            coordinator=self.coordinator_enable,
            inhibited=self.inhibited,
        )
        if refresh is not None:
            self.hass.async_create_task(self._heal_and_notify(entity_id, kind, mode, refresh))

    def _off_while_enabled(self, entity_id: str, mode: str | None) -> bool:
        """Off while its room is enabled and the plan wants it on (``planner.off_while_enabled``)."""
        return off_while_enabled(
            mode, enabled=self._enable_for(entity_id), eco_idle=self.eco_idle,
            planned=partial(self._planned_act_for, entity_id),
        )

    # -- accept changes made at the head ---------------------------------------
    # From @BHSPitMonkey's fork (Discussion #103), rebuilt on MXZ's write memory: a
    # report MXZ's own writes can explain is never a person, however late it comes.
    def remember_head_write(
        self, climate_id: str, payload: Mapping[str, Any], *,
        kind: str = "delivery", manual: bool = False, delivery: int | None = None,
    ) -> CallWrites:
        """Keep a mode or setpoint MXZ is sending, as ``FanEcho.wrote`` does a fan.

        Every call MXZ sends a head passes here, so the parked setpoint guard hears of each
        one too (``HeadDrivers.note_write``), and so does the write record
        (``head_writes.issue_or_extend_pending``: ``kind``, ``manual`` and the ``delivery``
        the call is a step of). A delivery's call to a cloud or generic head is a call of its
        batch (``cloud_batch``). Returns what the call counted in each (the legacy memories'
        fields that counted a copy, ``head_writes.remember_writes``, and the record's
        ``Issued``), for :meth:`take_back_head_write`.
        """
        state = self.hass.states.get(climate_id)
        self.heads.note_write(climate_id, payload)
        if (
            payload.get(HEAD_WRITE_MODE) == MODE_OFF
            and (state is None or state.state in UNAVAILABLE_STATES)
            and (zone := self._zone_of(climate_id)) is not None and zone.leave_alone
            and self.heads.cloud(climate_id) is None
        ):
            # Still send the park. HA can drop it before it reaches the head.
            # Only the first report back can be its echo. Counting a pending
            # copy here would hide a later off at the remote.
            memories = self._head_writes.setdefault(climate_id, {})
            memories.setdefault(HEAD_WRITE_MODE, HeadWriteMemory(HEAD_WRITES_REMEMBERED)).offline_park = True
            write_states_of(self)[climate_id].attempted_park(self.clock())
            return CallWrites({})
        grid = self.heads.grid.read(climate_id)
        apart = self._head_writes_apart(climate_id)
        counted: dict[str, Any] = {}
        with shadow_step(self, climate_id, "legacy issue"):
            counted = remember_writes(
                self._head_writes.setdefault(climate_id, {}), payload,
                mode=state.state if state is not None else None,
                attributes=state.attributes if state is not None else None,
                grid=grid,
                size=HEAD_WRITES_REMEMBERED,
                apart=apart,
            )
        issued = issue_or_extend_pending(
            write_states_of(self)[climate_id], payload,
            shown=head_reading(
                state.state if state is not None else None, state.attributes if state is not None else None,
            ),
            grid=grid, now=self.clock(), now_wall=dt_util.utcnow().timestamp(),
            kind="cloud_batch" if kind == "delivery" and self.heads.cloud(climate_id) is not None else kind,
            delivery_id=delivery, unsent_fields=frozenset(apart), manual=manual,
        )
        if "fan_mode" in payload and not manual and self.heads.cloud(climate_id) is None:
            # The fan step rolled its memory for this speed. Both records go out in one save.
            self.fan.publish(climate_id)
        else:
            self.room_state.changed()
        if issued.refresh:
            self.ask(Refresh.NOW)
        return CallWrites(counted, issued)

    def arm_write_expiry(self, climate_id: str) -> None:
        """Wake when a local head's next unshown copy can no longer land.

        While this coordinator's delivery to the head runs, its replies are still coming in and
        nothing else can go out behind it. ``DeliveryQueue._finish`` arms once, after them, so a
        head that answers at once never has a wakeup. An older incarnation's delivery still
        running arms nothing here, so it holds nothing back.
        """
        record = write_states_of(self)[climate_id]
        if record.cloud is not None or self.retired:
            return
        current = self.deliveries.current(climate_id)
        if current is not None and current.owner is self.deliveries:
            return
        deadline = next_deadline(record)
        if deadline is None:
            if self.clock.waiting("head_write_expiry", climate_id):
                self.clock.cancel("head_write_expiry", climate_id)
            return
        self.clock.call_later(
            max(0.0, deadline - self.clock()), partial(self._on_write_expired, climate_id, deadline),
            name="head_write_expiry", key=climate_id,
        )

    @callback
    def _on_write_expired(self, climate_id: str, deadline: float) -> None:
        self.heads.expire_setpoints(climate_id)
        # The clock has fired this deadline. The callback can also be late
        # enough that several copies have expired together.
        expired = expire_write(write_states_of(self)[climate_id], now=max(deadline, self.clock()))
        if expired.changed:
            self.room_state.changed()
        self.arm_write_expiry(climate_id)
        if expired.refresh:
            self.ask(Refresh.NOW)

    def _read_report(self, climate_id: str, old_state: State | None, state: State) -> ReportClassification:
        """Read once before either the fan hold or the legacy memories see the report."""
        record = write_states_of(self)[climate_id]
        before = deepcopy(record)
        reading = head_reading(state.state, state.attributes)
        previous = None if old_state is None else head_reading(old_state.state, old_state.attributes)
        classification = classify_report(
            record, reading, previous=previous, grid=self.heads.grid.read(climate_id), now=self.clock(),
            now_wall=dt_util.utcnow().timestamp(),
        )
        with shadow_step(self, climate_id, "report"):
            self._shadow_report(climate_id, before, reading, previous, classification)
        return classification

    def _shadow_report(
        self, climate_id: str, record: HeadWriteState, reading: dict[str, Any],
        previous: dict[str, Any] | None, classification: ReportClassification,
    ) -> None:
        """Compare each moved field with the legacy verdict before advancing those memories."""
        ladder = self.fan.ladder(climate_id)
        last, prior = self.fan.legacy_commands(climate_id)
        grid = self.heads.grid.read(climate_id)
        memories = self._head_writes.get(climate_id, {})
        legacy: dict[str, LegacyVerdict] = {}
        for name, value in reading.items():
            if value is None or (previous is not None and previous[name] == value):
                continue
            if name == HEAD_WRITE_FAN:
                observed = ladder.reading(value)
                if observed == FAN_AUTO:
                    continue
                older = self.fan.older_commands(climate_id)
                legacy[name] = LegacyVerdict(
                    person=last is not None and observed not in (last, prior, *older)
                    and not self.heads.legacy_stale_report(climate_id, fan=value),
                    waiting=0 if last is None else 1 + len(older),
                    known=last is not None,
                    holds=last is not None and observed in (last, prior, *older),
                )
                continue
            stale = (
                self.heads.legacy_stale_report(climate_id, mode=value) if name == HEAD_WRITE_MODE
                else name == "temperature" and self.heads.legacy_stale_report(climate_id, setpoint=value)
            )
            memory = memories.get(name)
            legacy[name] = LegacyVerdict(
                person=not stale and not write_is_own(memories, name, value, grid),
                waiting=0 if memory is None else sum(copies for _value, copies in memory.record()),
                known=memory is not None,
                holds=write_is_held(memories, name, value, grid),
            )
        cloud = self.heads.cloud(climate_id)
        _classification, mismatches = compare_shadow(
            record, reading, legacy, previous=previous, grid=grid, now=self.clock(), classification=classification,
            now_wall=dt_util.utcnow().timestamp(),
            window=None if cloud is None else CloudWindowState(
                cloud.window_until, cloud.confirm_wait, cloud.startup, cloud.intent,
                set(cloud.older_modes), set(cloud.older_fans), set(cloud.older_setpoints),
                cloud.last_fan, cloud.last_setpoint, cloud.confirmed, cloud.confirmed_at,
            ),
        )
        for mismatch in mismatches:
            shadow_mismatch(self, climate_id, mismatch)

    def head_write_diagnostics(self, climate_id: str) -> dict[str, Any]:
        """The one-write record of this head as a store would keep it (None before it has one),
        and the report fields it read apart from the legacy ledgers by reason, with its shadow
        steps that raised (``head_writes.SHADOW_ERROR``)."""
        record = write_states_of(self).get(climate_id)
        return {
            "record": None if record is None else write_state_record(record),
            "shadow_mismatches": dict(shadow_tally_of(self).get(climate_id, {})),
        }

    def _head_writes_apart(self, climate_id: str) -> tuple[str, ...]:
        """The fields of this head whose refused writes never went out (``HeadDrivers.unsent``),
        the ones a refusal or an echo wait's end takes back: their memories keep what the head
        showed apart from MXZ's writes of it (``HeadWriteMemory`` ``apart``)."""
        return tuple(name for name in HEAD_WRITE_FIELDS if self.heads.unsent(climate_id, name))

    def take_back_head_write(self, climate_id: str, counted: CallWrites) -> None:
        """The head refused the call: the copies it counted will never show. An ESPHome head's
        refused setpoint never went out, so the entry it made goes too, unless the head shows
        it (``HeadDrivers.unsent``, ``head_writes.writes_withdrawn``), and it changes no echo
        wait (``HeadDrivers.note_refused``). The one-write record takes back what the call put
        in flight (``head_writes.refuse_write``)."""
        memories = self._head_writes.get(climate_id, {})
        written = counted.counted
        unsent = {name: value for name, value in written.items() if self.heads.unsent(climate_id, name)}
        shows = self._head_shows(climate_id, self.hass.states.get(climate_id))
        writes_withdrawn(memories, unsent, shows=shows)
        writes_refused(memories, {name: value for name, value in written.items() if name not in unsent})
        if counted.issued is not None and refuse_write(
            write_states_of(self)[climate_id], counted.issued, self.heads.grid.read(climate_id), now=self.clock(),
        ):
            self.ask(Refresh.NOW)
        if written or counted.issued is not None:
            self.room_state.changed()
        self.heads.note_refused(climate_id)

    def _head_shows(self, climate_id: str, state: Any) -> Callable[[str, Any], bool]:
        """Whether ``state``, a state of this head, shows a value of a field
        (``head_writes.field_shows``)."""
        return partial(
            field_shows,
            state.state if state is not None else None,
            state.attributes if state is not None else None,
            self.heads.grid.read(climate_id),
        )

    def head_setpoints(self, climate_id: str) -> tuple[float, ...]:
        """The setpoints MXZ's write memory still waits on or holds for this head
        (``head_writes.writes_outstanding``)."""
        return writes_outstanding(self._head_writes.get(climate_id, {}), "temperature")

    def expire_head_write(self, climate_id: str, value: float, state: Any) -> None:
        """No write of this setpoint can land any more (timed by ``HeadDrivers``' parked guard):
        its copies are taken back and it is forgotten unless ``state``, the head as MXZ has read
        it, shows it, so a report of it is a person's (``head_writes.writes_expired``)."""
        if writes_expired(
            self._head_writes.get(climate_id, {}), "temperature", value,
            shows=self._head_shows(climate_id, state),
        ):
            self.room_state.changed()

    def _head_writes_caught_up(
        self, climate_id: str, old_state: Any, state: Any,
        memories: Mapping[str, HeadWriteMemory] | None = None,
    ) -> None:
        """A head's report: the writes before it are behind the head for good
        (``head_writes.writes_caught_up``), in each of its memories or the ones given."""
        if memories is None:
            memories = self._head_writes.get(climate_id, {})
        if memories:
            writes_caught_up(
                memories,
                old_mode=old_state.state if old_state is not None else None,
                old_attributes=old_state.attributes if old_state is not None else None,
                mode=state.state if state is not None else None,
                attributes=state.attributes if state is not None else None,
                grid=self.heads.grid.read(climate_id),
                landing=partial(self._head_write_landing, climate_id),
            )
            self.room_state.changed()

    def _head_writes_started(self, initial: Mapping[str, State | None]) -> None:
        """Reconcile calls that landed during the stop before planning or reading a report.

        The old memory also needs that observation for each newly confirmed field.
        Otherwise it counts a second copy that never went out.
        """
        for zone in self.zones:
            climate_id = zone.climate_id
            state = initial.get(climate_id, self.hass.states.get(climate_id))
            record = write_states_of(self)[climate_id]
            before = record.confirmed
            reconcile_startup(
                record,
                head_reading(
                    state.state if state is not None else None, state.attributes if state is not None else None,
                ),
                self.heads.grid.read(climate_id),
                held=not self.fan.auto_is_on(climate_id),
                auto=self.fan.ladder(climate_id).auto,
            )
            self.arm_write_expiry(climate_id)
            apart = self._head_writes_apart(climate_id)
            memories = {
                name: memory for name, memory in self._head_writes.get(climate_id, {}).items()
                if name in apart or before.get(name) != record.confirmed.get(name)
            }
            if memories:
                self._head_writes_caught_up(climate_id, state, state, memories)

    def _head_write_landing(self, climate_id: str, name: str, value: Any) -> bool:
        """Whether MXZ's write of this setpoint can still land, so a report does not pass it
        (``HeadDrivers.landing``): the guard times the head's setpoint only."""
        return name == "temperature" and self.heads.landing(climate_id, value)

    def _head_setpoint_field(self, climate_id: str, state: Any) -> str | None:
        """The setpoint carrying the room's target in the mode this head shows (``planner.setpoint_field``)."""
        return setpoint_field(
            state.state,
            features=state.attributes.get("supported_features"),
            cloud=self.heads.cloud(climate_id) is not None,
        )

    def _head_adoption(self, climate_id: str, moved: set[str]) -> dict[str, Any] | None:
        """What this head's change asks of its room now, as a dict; None if it isn't a person's.

        ``enable`` and ``target`` are the room's new enable and target (``_adoption``).
        """
        adoption = self._adoption(climate_id, moved)
        return None if adoption is None else adoption.as_dict()

    def _adoption(
        self, climate_id: str, moved: set[str], *, reported: State | None = None, mode_echo: bool = False,
    ) -> Adoption | None:
        """What this head's change asks of its room now; None if it isn't a person's.

        :func:`planner.adopt_head_change` decides on the change the head shows
        (``_head_change``). An empty result is a person's change with nothing to adopt, like a
        heat/cool choice: the head still goes back on the plan.
        """
        change = self._head_change(climate_id, moved, reported=reported, mode_echo=mode_echo)
        return None if change is None else adopt_head_change(change)

    def _turn_on_declined(
        self, climate_id: str, moved: set[str], *, reported: State | None = None,
    ) -> bool:
        """Whether this head's change is a person's turn-on that MXZ's documented rules park,
        as the room reads now (:func:`planner.turn_on_declined` of the change the head shows)."""
        change = self._head_change(climate_id, moved, reported=reported)
        return change is not None and turn_on_declined(change)

    def _kept_turn_on(self, climate_id: str) -> frozenset[str]:
        """What a room change in Home Assistant keeps of the change holding at this head
        (``planner.head_dropped``): a person's turn-on still waiting in its adopt hold, in a
        room Leave the head on at target acts for (``planner.kept_turn_on``); else nothing."""
        return frozenset({"mode"}) if climate_id in self._turn_on_waits else frozenset()

    def _resume_mirrors(self) -> None:
        """A head already back at startup has no reconnect event to start its adopt hold.

        Check only the mode, after restoring both the room switch and the head's write memory.
        A deliberate disable has no mirror and a witnessed turn-on already has its own hold.
        """
        for zone in self.zones:
            cid = zone.climate_id
            if zone.slug not in self._disabled_at_head or cid in self._turn_on_waits:
                continue
            state = self.hass.states.get(cid)
            if state is None or state.state not in (MODE_HEAT, MODE_COOL) or not self._leaves_alone(zone):
                continue
            report = head_report(
                {"mode"}, (), key=(cid, "adopt"), holding=False, adoption=partial(self._adoption, cid),
            )
            if report is not None:
                self._perform_head_report(cid, report)

    def _resume_turn_on(self, climate_id: str) -> None:
        """Resume a witnessed turn-on after a start or a missing head's return."""
        self._turn_on_waits.add(climate_id)
        self._adopt_moved[climate_id] = {"mode"}
        self._heal(Arm("heal", (climate_id, "adopt"), ADOPT_DELAY))

    def _held_press(self, climate_id: str) -> tuple[frozenset[str], str | None]:
        """What a person's press waiting in this head's adopt hold moved, and the setpoint field
        carrying the room's target as the head shows it now: what a room change in Home
        Assistant that drops the press still records as seen (``planner.head_dropped``). Nothing
        while no hold is armed."""
        if not self.clock.waiting("heal", (climate_id, "adopt")):
            return frozenset(), None
        state = self.hass.states.get(climate_id)
        field = None if state is None else self._head_setpoint_field(climate_id, state)
        return frozenset(self._adopt_moved.get(climate_id, set())), field

    def _head_change(
        self, climate_id: str, moved: set[str], *, reported: State | None = None, mode_echo: bool = False,
    ) -> HeadChange | None:
        """Read the report that starts a hold, or the live head when judging it later."""
        zone = self._zone_of(climate_id)
        if zone is None:
            return None
        state = reported if reported is not None else self.hass.states.get(climate_id)
        heat_target, cool_target = self.zone_side_targets(zone)
        cloud = self.heads.cloud(climate_id) is not None
        grid = self.heads.grid.read(climate_id)
        leave = self._leaves_alone(zone, reported=state)
        # A turn-on is read from the room as it is now, never from the last plan's row.
        read = self._turned_on(zone, state) if leave and state is not None else None
        return head_change(
            moved,
            state=None if state is None else state.state,
            attributes={} if state is None else state.attributes,
            cloud=cloud,
            gates=AdoptGates(
                accept=self.accept_head_changes,
                retired=self.retired,
                coordinator=self.coordinator_enable,
                inhibited=self.inhibited,
                eco=self.eco_active(),
                starting=self._startup_quiet,
                hands_off=self.hands_off_phase(zone) is not None,
                floor=self.floor.tripped(zone.slug),
                paused=self.openings.paused(zone),
            ),
            enabled=zone.enable,
            heat_target=heat_target,
            cool_target=cool_target,
            driven=cloud and bool(zone.drive_offset),
            step=grid.target_step,
            write_state=write_states_of(self).get(climate_id), mode_echo=mode_echo,
            grid=grid,
            mode_stale=lambda mode: self.heads.stale_report(climate_id, mode=mode),
            # A cloud head's poll from before MXZ's last batch, as for its mode.
            setpoint_stale=lambda shown: self.heads.stale_report(climate_id, setpoint=shown),
            planned=partial(self._planned_act_for, climate_id),
            alone_in=state.state if state is not None and read == "alone" else None,
            declines=read == "parked",
            leave_alone=leave,
        )

    def _turned_on(self, zone: Zone, head: State) -> TurnedOn | None:
        """How a person's turn-on of this room's head, as ``head`` shows it, is read now
        (``planner.turned_on``): from eco and the lockouts, and the room's reading and call as
        they are at this moment (``_reading_now``, ``_park_call``), as the never-off guard
        reads them when a park goes out (``_park_facts``). The mode is the one the heads are
        planned in (``_planned_mode``): the select can show a person's pick that no compute has
        decided on, and that the person can undo before one does. That mode is unset only while
        no plan drives the heads, when no turn-on is taken (``AdoptGates``), and before the
        first plan of a start; the select is then what the first plan starts from. From the end
        of a standby park, or the Coordinator switch back on, it is set (``_back_in_plan``), so
        a pick made in the cooldown before the next plan is not what the turn-on is compared
        with. The plan's own memory says whether it has the head on already (it leaves the room
        alone, or the plan being applied or the current one runs it in that mode), the guard
        whether MXZ declined the head as it is on now, and Dry whether the head just left it."""
        limits = self._call_limits()
        usable, temp = self._reading_now(zone)
        _, found = self._plan_room(zone.climate_id)
        return turned_on(
            head.state, self._planned_mode or arbitration_mode(self.current_shared_mode),
            on=zone.slug in self._left_alone or (found is not None and found[1].engage == head.state),
            declined=self.never_off.declined(zone.climate_id),
            dry=self.dry.left(zone) or self.dry.in_dry(zone),
            reading=usable,
            call=self._park_call(zone, temp, limits) if usable else None,
            limits=limits,
        )

    def _perform_head_report(
        self, climate_id: str, report: HeadReport, *, reported: State | None = None,
    ) -> None:
        """Do what a report (or a change to the room) does to the head's adopt hold
        (``planner.head_report``, ``head_dropped``): keep or drop what moved, arm or cancel the
        hold, and disown a command of MXZ's still waiting for the head. A press a room change
        dropped is what the head shows (``report.seen``)."""
        if report.seen:
            self._head_change_seen(climate_id, self.hass.states.get(climate_id), report.seen)
        if report.declined:
            # A turn-on made during eco/away or a standby hold, in a seasonal lockout of its
            # mode, while the room waits for the other mode, or leaving Dry, is not adopted
            # when that ends either: the plan parks the head again, whenever it next computes,
            # and the never-off guard lets that park out for this stretch of the head being on.
            # No switch takes the head as a parked one a person turned on either.
            self.never_off.release(climate_id, declined=True)
        if report.pending is None:
            self._turn_on_waits.discard(climate_id)
            self._heal(report.hold)
            self._adopt_moved.pop(climate_id, None)
        else:
            self._adopt_moved[climate_id] = report.pending
            self._heal(report.hold)
            if report.disown:
                # Capture the press while the head can still show it. A room write
                # that keeps the press only restarts its timer.
                change = self._head_change(climate_id, report.pending, reported=reported)
                if change is not None and kept_turn_on(change):
                    self._turn_on_waits.add(climate_id)
                else:
                    self._turn_on_waits.discard(climate_id)
                # A person's change is newer than a command of ours still to be sent. Whoever
                # ends the hold re-plans: an adoption does, and so does a hold that ends with
                # nothing adopted.
                self.deliveries.disown(climate_id)
        # The room record says whether a turn-on waits in the hold (``_rooms_record``).
        self.room_state.changed()

    def _heal(self, arm: Arm) -> None:
        """Arm a heal wait (band, off or adopt, keyed by head and kind), or cancel it for None."""
        entity_id, kind = cast("tuple[str, str]", arm.key)
        self._arm_or_cancel(entity_id, kind, arm.delay is not None, arm.delay or 0.0)

    def _head_change_settling(self, climate_id: str) -> bool:
        """Whether a person's change at this head is still holding, and would still count
        (``planner.holds_change``)."""
        return holds_change(
            self.clock.waiting("heal", (climate_id, "adopt")),
            partial(self._adoption, climate_id, self._adopt_moved.get(climate_id, set())),
        )

    def _head_change_seen(self, climate_id: str, state: Any, names: tuple[str, ...]) -> None:
        """Record a press or an off that needs no adoption.
        Both memories retain any writes that can still land."""
        mode = state.state if state is not None else None
        attributes = state.attributes if state is not None else None
        grid = self.heads.grid.read(climate_id)
        with shadow_step(self, climate_id, "legacy press"):
            writes_pressed(self._head_writes.get(climate_id, {}), names, mode=mode, attributes=attributes, grid=grid)
        mark_pressed(write_states_of(self)[climate_id], names, head_reading(mode, attributes), grid)
        self.room_state.changed()

    def _sibling_entity(self, platform: str, key: str) -> str | None:
        """One of this entry's own entities by its key, under whatever it was renamed to."""
        return er.async_get(self.hass).async_get_entity_id(
            platform, DOMAIN, f"{self.config_entry.entry_id}_{key}"
        )

    async def _async_adopt_head_change(self, climate_id: str) -> None:
        """A change at a head held past the delay: copy it to the room, then re-plan.

        Does what :func:`planner.hold_end` says, through the room's own number and switch, so
        it follows their rules and restores like any other change. Those writes are one change:
        a compute any of them asks for waits (``async_request_refresh``), so no compute sees the
        room half adopted (a new target on a room still disabled), and the end asks for one
        compute once all of them have landed. The apply this ends then
        puts the head on the plan's mode, with the new target. If a write is refused, nothing
        more is adopted and that apply overwrites the head, as it would with the option off.
        """
        moved = self._adopt_moved.pop(climate_id, set())
        state = self.hass.states.get(climate_id)
        if climate_id in self._turn_on_waits and (state is None or state.state in UNAVAILABLE_STATES):
            # No polling while the head is away. Only the mode press survives.
            return
        adoption = self._adoption(climate_id, moved)
        zone = self._zone_of(climate_id)
        end = hold_end(
            moved, adoption,
            mode=None if state is None else state.state,
            field=None if state is None else self._head_setpoint_field(climate_id, state),
            dual=zone is not None and zone.dual,
        )
        if end.again:
            # A turn-on that waits for the start to be over: it holds on, and is judged at the
            # first end of its hold after startup quiet (planner.adopt_head_change).
            self._adopt_moved[climate_id] = moved
            self._heal(Arm("heal", (climate_id, "adopt"), ADOPT_DELAY))
            return
        self._turn_on_waits.discard(climate_id)
        if self._turn_on_declined(climate_id, moved):
            # Eco/away, a standby hold or one of the room's usual parks began inside the
            # turn-on's hold, or the turn-on held for a setpoint pressed with it: it is not
            # adopted, as one made during any of them (_perform_head_report).
            self.never_off.release(climate_id, declined=True)
        elif (
            adoption is not None and "mode" in moved and adoption.enable is None
            and adoption.left_alone is None and state is not None
            and state.state in (MODE_COOL, MODE_HEAT)
        ):
            # A person turned the head on, and the plan does not leave it on as things are: the
            # room is enabled and the turn-on is to another mode or in a room the plan would not
            # leave alone. Parking it again is the documented answer, so the never-off guard lets
            # that park out for this stretch. A switch to the head's mode may still take it.
            self.never_off.release(climate_id)
        self._adopt_writes += 1
        try:
            for step in end.steps:
                await self._perform_adopt_step(climate_id, cast("Zone", zone), state, step)
                if isinstance(step, Pressed) and adoption is not None and (change := adoption.as_dict()):
                    _LOGGER.info("MXZ: adopting a change made at %s: %s", climate_id, change)
        except HomeAssistantError as err:
            _LOGGER.warning("MXZ: couldn't adopt a change made at %s: %s", climate_id, err)
        finally:
            self._adopt_writes -= 1
            if not self.retired:
                await self._async_ask(end.refresh)

    async def _perform_adopt_step(
        self, climate_id: str, zone: Zone, state: State | None, step: AdoptStep
    ) -> None:
        """Do one step of an adopt hold's end (``planner.AdoptEnd.steps``)."""
        match step:
            case Pressed(fields):
                self._head_change_seen(climate_id, state, fields)
            case LeftAlone(left_mode):
                # In memory, as a run's end leaves it (planner.decide): the compute this hold's
                # end asks for keeps the head on, or parks it if the room no longer may be left.
                self._left_alone = {**self._left_alone, zone.slug: left_mode}
            case SetTarget(number, value):
                if eid := self._sibling_entity("number", f"{zone.slug}_{number}"):
                    # Through the number, so its rules and restore apply; the mark
                    # makes the write it lands record "head". A write that never
                    # lands leaves no mark for the next one.
                    self._adopting_target.add(zone.slug)
                    try:
                        await self.hass.services.async_call(
                            "number", "set_value", {"entity_id": eid, "value": value}, blocking=True,
                        )
                    finally:
                        self._adopting_target.discard(zone.slug)
            case SetEnable(on):
                if eid := self._sibling_entity("switch", f"{zone.slug}_enable"):
                    # The mark tells set_room_enable this write mirrors the head (never_off).
                    self._adopting_enable.add(zone.slug)
                    try:
                        await self.hass.services.async_call(
                            "switch", "turn_on" if on else "turn_off", {"entity_id": eid}, blocking=True,
                        )
                    finally:
                        self._adopting_enable.discard(zone.slug)
            case OffHealRecheck():
                # A refused adopt never gets here: the off heal stays armed, as with the
                # option off.
                head = self.hass.states.get(climate_id)
                mode = head.state if head is not None else None
                cancel = off_heal_recheck(
                    climate_id, self.clock.waiting("heal", (climate_id, "off")), mode,
                    enabled=self._enable_for(climate_id), eco_idle=self.eco_idle,
                    planned=partial(self._planned_act_for, climate_id),
                )
                if cancel is not None:
                    self._heal(cancel)

    async def _heal_and_notify(
        self, entity_id: str, kind: str, mode: str | None, refresh: Refresh,
    ) -> None:
        """Re-apply the plan to a head that drifted (ask ``refresh``, ``planner.heal_due``); log
        it, and tell someone once an hour.

        Every heal is logged. The notice names the room and head, and goes out
        at most once per head per HEAL_NOTICE_SECONDS, as floor notices are
        limited per room, so a head that keeps drifting can't flood anyone.
        """
        zone = self._zone_of(entity_id)
        room = zone.name if zone is not None else entity_id
        now = self.clock()
        last = self._heal_notice_at.get(entity_id)
        held = bool(self.notify_service) and last is not None and now - last < HEAL_NOTICE_SECONDS
        _LOGGER.warning(
            "MXZ heal: room %s, head %s: %s drift, reported %s; re-applying the plan%s",
            room, entity_id, kind, mode,
            " (notice not sent: one heal notice per head per hour)" if held else "",
        )
        if not held:
            self._heal_notice_at[entity_id] = now
        await self._async_ask(refresh)
        if held:
            return
        if kind == "off":
            what = "was off while its room is enabled"
        else:
            what = f"was in {mode}, off its coordinated mode"
        await self.notify(f"{room}: {entity_id} {what} - re-applying via the coordinator.")

    async def notify(self, message: str, target: str | None = None) -> None:
        target = target or self.notify_service
        if not target:
            return
        domain, _, service = target.partition(".")
        if not service:
            return
        await self.hass.services.async_call(
            domain,
            service,
            {"title": "HVAC Update", "message": message},
            blocking=False,
        )

    def _enable_for(self, climate_id: str) -> bool:
        return any(
            zone.enable for zone in self.zones if zone.climate_id == climate_id
        )

    # -- hands-off rooms (opt-in) --------------------------------------------
    def hands_off_phase(self, zone: Zone) -> str | None:
        """None unless the room is opted in AND disabled; then parking|released,
        or floor while its tripped floor has MXZ running the head."""
        if not zone.hands_off or zone.enable:
            return None
        if self.floor.tripped(zone.slug):
            return "floor"
        return "released" if zone.slug in self._hands_off_released else "parking"

    def _hands_off_head(self, climate_id: str) -> bool:
        """True when this head belongs to a released hands-off room.

        A person's dry or auto on a floor-run head is not healed either: the
        yield in :meth:`_on_head_change` releases the room before the band
        check reads this.
        """
        return any(
            zone.climate_id == climate_id and self.hands_off_phase(zone) == "released"
            for zone in self.zones
        )

    def _hands_off_vote(self, zone: Zone, clock: float, *, safety: bool) -> str | None:
        """What a released hands-off head is running, if it is heat or cool.

        Before the off lands, the head's mode is ours or stale, so it has no
        vote. Every other reported state (fan_only, dry, auto, heat_cool, off,
        unknown) asks nothing of the outdoor unit's direction. A head MXZ has
        lost sight of (unavailable, or gone) keeps the vote it last showed,
        stale, until the time limit runs out; then it has none (see
        logic.HeadSight, adapted from @csingley's ha-climate-zone-sequencer).
        A head not seen since MXZ started has no last vote at all.

        A room that votes by action counts that heat or cool only while its
        head's own hvac_action says it is running it, and for the hold after
        (logic.HeadSight.action_vote). Votes read from observations, not
        configuration, is @csingley's idea (ha-climate-zone-sequencer f911e4a,
        "derive zone votes from observations, not event recency"); filtering
        by the running action is MXZ's extension of it. A room with its Safety
        priority sensor on votes its mode, running or not: safety never waits
        on the filter.
        """
        if self.hands_off_phase(zone) != "released" or self.inhibited:
            return None  # (a standby hold is holding it off)
        sight = self._sight[zone.climate_id]
        if (cloud := self.heads.cloud(zone.climate_id)) is not None and (
            cloud.unresponsive or cloud.stale(clock, mode=sight.mode)
        ):
            # A cloud head out of control, or reporting what may be an older
            # state inside its confirm wait, shows nothing to vote on.
            return None
        if safety or self._vote_basis(zone) != VOTE_BASIS_ACTION:
            return sight.vote(clock, self.lost_vote_ttl)
        return sight.action_vote(clock, self.lost_vote_ttl, self.action_vote_hold)

    def _vote_basis(self, zone: Zone) -> str:
        """What this room's head vote follows now: its mode, or its action.

        Action only for a room set to it whose head reports an hvac_action of
        its own; a head seen, but never seen reporting one since MXZ started,
        votes by its mode. A head that has reported one stays on action even
        if a later report lacks it, so a dropped attribute can't hand it a
        vote it isn't running for. Only the head's own attribute counts: MXZ's
        thermostat shows nothing as heating or cooling without it.
        """
        if zone.vote_basis != VOTE_BASIS_ACTION:
            return VOTE_BASIS_MODE
        sight = self._sight[zone.climate_id]
        if sight.mode is not None and not sight.reports_action:
            return VOTE_BASIS_MODE
        return VOTE_BASIS_ACTION

    def _vote_basis_row(self, zone: Zone, clock: float, wall: float) -> dict[str, Any]:
        """A hands-off action-basis room's vote_basis and vote_hold_until; else nothing.

        Display only. vote_hold_until is when a stopped head's held vote
        drops, as an ISO time, while that hold is running.
        """
        if not zone.hands_off or zone.vote_basis != VOTE_BASIS_ACTION:
            return {}
        basis = self._vote_basis(zone)
        left = (
            self._sight[zone.climate_id].hold_ends_in(clock, self.action_vote_hold)
            if basis == VOTE_BASIS_ACTION else None
        )
        return {
            "vote_basis": basis,
            "vote_hold_until": (
                None if left is None
                # To the second: the two clocks drift apart by microseconds
                # between computes, and the row should not.
                else dt_util.utc_from_timestamp(round(wall + left)).isoformat()
            ),
        }

    # -- lost heads: a stale, then an expired vote ----------------------------
    def _watch_head(self, climate_id: str, clock: float, wall: float) -> HeadSight:
        """Record what this compute sees of the head, and return its record.

        Only unavailable, or no state at all (the entity is gone), is out of
        sight: MXZ can neither read nor steer such a head. Every other state is
        a sighting, unknown included: the head is there and takes commands,
        and its vote is what it shows now (unknown asks for no direction, as
        it always has). A head that only reports nothing new is still in
        sight: nothing here times a quiet head.
        """
        sight = self._sight[climate_id]
        head = self.hass.states.get(climate_id)
        if head is None or head.state == STATE_UNAVAILABLE:
            sight.lose(clock, wall)
        else:
            sight.observe(head.state, head.attributes.get(ATTR_HVAC_ACTION), clock)
        return sight

    @staticmethod
    def _iso_second(stamp: float | None) -> str | None:
        """A wall-clock time as ISO 8601 UTC to the second, or None."""
        return None if stamp is None else dt_util.utc_from_timestamp(stamp).isoformat(timespec="seconds")

    def _lost_since(self, climate_id: str) -> str | None:
        """When MXZ last lost sight of the head (or started, if never seen), or None."""
        wall = self._sight[climate_id].lost_wall
        return None if wall is None else dt_util.utc_from_timestamp(wall).isoformat()

    def _zone_safety(self, zone: Zone) -> bool:
        """Whether this zone's Demand carries PRIORITY_SAFETY this tick.

        Reads ``zone.safety_priority_entity`` (a binary_sensor) regardless of
        enable/hands_off -- either a coordinated room's own demand or a
        hands-off room's vote may be marked safety. Unset, missing, or any
        state but exactly ``on`` (off, unavailable, unknown): False, i.e.
        fail-safe -- no information, no override.
        """
        if zone.safety_priority_entity is None:
            return False
        state = self.hass.states.get(zone.safety_priority_entity)
        return state is not None and state.state == STATE_ON

    def _zone_comfort_reading(self, zone: Zone, now: float) -> tuple[str | None, str | None, float | None]:
        """This room's Comfort priority entity as (domain, state, age seconds).

        (None, None, None) when none is set; a state of None when the entity
        doesn't exist. The age is by Home Assistant's own last_changed on the
        wall clock (a clock stepped back reads negative: fresh).
        """
        entity_id = zone.comfort_priority_entity
        if entity_id is None:
            return None, None, None
        domain = entity_id.split(".", 1)[0]
        state = self.hass.states.get(entity_id)
        if state is None:
            return domain, None, None
        return domain, state.state, now - state.last_changed.timestamp()

    def _zone_comfort(self, zone: Zone, now: float) -> tuple[float, str]:
        """This room's Comfort priority this compute: (boost, status).

        Read live, never stored. Any reading that isn't a usable "on" or a
        positive number is no boost (see logic.comfort_priority): it never
        blocks a decision or pushes the room down.
        """
        domain, state, age = self._zone_comfort_reading(zone, now)
        return comfort_priority(domain, state, age=age, stale_after=self.comfort_stale_after)

    # -- room state: what a start resumes, and what the store keeps ----------
    def _resume(self, saved: SavedState) -> None:
        """Resume every value the room state store holds.

        ``resume.resume`` reads them out of the store, in this unit and held to
        each head's bounds; they are applied here through the same methods an
        entity's restore data uses, so either one replaces what the other set;
        an entity whose restore data is newer then takes its value
        (``store_resumes``). The unit is noted first: a first °F/°C switch
        converts the entry's clamps, and the bounds are read after it.
        """
        if saved.unit is not None:
            self.note_saved_unit(saved.unit)
        slots = []
        for zone in self.zones:
            grid = self.heads.grid.read(zone.climate_id)
            slots.append(RoomSlot(zone.climate_id, zone.slug, grid.target_bounds(), grid.restored_target))
        stored = resume(
            saved,
            slots,
            unit=self.temp_unit,
            step=self.target_step,
            celsius=self.celsius,
            engage_bounds=cast("tuple[float, float]", self._profile["engage_bounds"]),
        )
        for zone, room in zip(self.zones, stored.rooms, strict=True):
            self._resume_sensor(zone, room)
        # Seed data so entities have something to read before the first refresh.
        # Only a cloud head already out of MXZ's control has an effect here.
        self.data, effects = self._compute()
        for effect in effects:
            effect()
        # That compute read rooms not yet restored, so it is no basis for the rooms' record:
        # the first plan made after the restore below is (``ChangeLog.ran``).
        self.changes = ChangeLog()
        for key, on in stored.switches.items():
            self.restore_switch(key, on)
        for zone, room in zip(self.zones, stored.rooms, strict=True):
            if room.target is not None:
                zone.target = room.target
                self.restore_target_source(zone, room.target_source, room.target_set_at)
            if room.target_range is not None:
                self._saved_ranges[zone.slug] = room.target_range
            if room.has_drift:
                zone.drift = room.drift
            if room.enable is not None:
                self.restore_room_enable(zone, room.enable, room.enable_record)
            if room.turn_on_waits and self.accept_head_changes:
                # A person's turn-on was waiting in its adopt hold when MXZ stopped: the hold
                # starts over, and its end judges the head as it is then (owner decision
                # A-judge: a turn-on is judged, never dropped; a restart's waits out startup
                # quiet first, planner.adopt_head_change).
                self._resume_turn_on(zone.climate_id)
            apart = self._head_writes_apart(zone.climate_id)
            for name, memory in room.head_writes.items():
                if name in apart:
                    memory.keep_apart()
                self._head_writes.setdefault(zone.climate_id, {})[name] = memory
            self._resume_write_state(saved, zone, room.fan, frozenset(apart))
            if room.fan is not None:
                self.fan.restore_record(zone.climate_id, room.fan)
        self._resumed |= stored.resumed

    def _resume_sensor(self, zone: Zone, room: RoomResume) -> None:
        """Settle the reading before the seed plan classifies or logs this room."""
        loss = self._dropouts[zone.slug]
        if room.recovery is not None:
            loss.resume_recovery(room.recovery, self._started_ts, self._grace_until.get(zone.slug))
            if loss.resumed_until is not None and room.reading is not None:
                # Only the witnessed pre-start value can be held while awaiting a report.
                self._last_good[zone.slug] = room.reading
        if room.reading is not None and zone.slug not in self._last_good:
            self._last_good[zone.slug] = room.reading
            loss.pending_start_at = self._started_ts
        # A start during a brief return inherits the earlier decision.
        if loss.pending_start_at is not None:
            self._start_mode(zone, self.hass.states.get(zone.climate_id))

    def _start_mode(self, zone: Zone, head: State | None) -> None:
        """Only the first visible mode decides eligibility. Waiting costs hold time."""
        if head is None or head.state in UNAVAILABLE_STATES:
            self._awaiting_start_mode[zone.climate_id] = zone
            return
        self._awaiting_start_mode.pop(zone.climate_id, None)
        loss = self._dropouts[zone.slug]
        started, loss.pending_start_at = loss.pending_start_at, None
        if started is not None and head.state in (MODE_HEAT, MODE_COOL):
            window = self._freshness.get(zone.slug)
            loss.start_hold(started, None if window is None else window[1])
        self.room_state.stage_reading()

    def _resume_write_state(
        self, saved: SavedState, zone: Zone, fan: FanRecord | None, unsent: frozenset[str],
    ) -> None:
        """A start takes back the head's one-write record (``resume.resumed_write_state``): its
        own section if the store has one, else built from the legacy write memory and the fan
        record, as the legacy memories come back. A cloud or generic head keeps the confirm
        window its driver opened for this start."""
        states = write_states_of(self)
        climate_id = zone.climate_id
        window = states[climate_id].cloud
        record = resumed_write_state(
            saved, climate_id, unit=self.temp_unit, now=self.clock(),
            now_wall=dt_util.utcnow().timestamp(), fan=fan, unsent_fields=unsent,
            confirm_wait=None if window is None else window.confirm_wait,
        )
        record.cloud = window
        states[climate_id] = record

    def store_resumes(self, kind: str, key: str, recorded_at: datetime | None) -> bool:
        """Whether the room state store, not an entity's restore data, resumes this value.

        ``kind`` and ``key`` name the value ("target", "drift", "range", "enable"
        by room slug; "fan" by head; "switch" by key). ``recorded_at`` is when
        the entity's usable restore record was last updated (None: it has
        none). The store resumes a value it holds unless that record is as new
        as the store or newer: every start writes every entity's state, so a
        record from a later run, an earlier release's after a rollback among
        them, is newer than the store, and one from before a crash is older.
        """
        return (kind, key) in self._resumed and self.saved.outranks(recorded_at)

    def restore_switch(self, key: str, on: bool) -> None:
        """A start resumed the Coordinator, eco or a lockout switch."""
        setattr(self, key, on)
        if key == KEY_COORDINATOR_ENABLE:
            self.restored_coordinator_on = on

    def _reset_on_eco_change(self, was_eco: bool) -> None:
        """A live change of limits starts fresh, even if the old head still runs."""
        if was_eco != self.eco_active():
            # The next plan must still know which runs were in progress for finish-first.
            self._away_changed = True
            self._startup_resume.clear()

    def set_switch(self, key: str, on: bool) -> None:
        """A person (or the seasonal changeover) set the Coordinator, eco or a lockout switch.

        Turning the Coordinator on, or off, ends any resume from the start.
        """
        was_on = getattr(self, key)
        was_eco = self.eco_active()
        setattr(self, key, on)
        self._reset_on_eco_change(was_eco)
        if key == KEY_COORDINATOR_ENABLE and (not was_on or not on):
            self.restored_coordinator_on = False
            self._startup_resume.clear()
            # Off leaves the heads as they are; back on is a first live enable, which parks a
            # satisfied room's head as it does without the option.
            self._forget_left_alone()

    def restore_room_enable(self, zone: Zone, on: bool, saved: dict[str, Any]) -> None:
        """A start resumed a room's enable, and a disabled room's release and floor.

        ``saved`` holds ``hands_off_released``, the floor record
        (``FloorGuard.record``) and, when set, ``disabled_at_head``. An enabled room
        resumes a run its head shows; a disabled one has no run. A disabled hands-off
        room is released only if its off had landed, and a disabled room's floor run or
        yield comes back only for a floor it still sets. A disable that was MXZ's mirror
        of an off at the head stays a mirror only while head changes are accepted.
        """
        zone.enable = on
        seed = resumed_enable(
            zone.slug, on, zone.hands_off, saved, self._engage_latch, self._startup_resume
        )
        self._engage_latch, self._startup_resume = seed.latch, seed.startup
        self.set_hands_off_released(zone.slug, seed.released)
        self.floor.restore(zone.slug, seed.floor)
        # With adoption off, the room stays disabled regardless of the head.
        if seed.at_head and self.accept_head_changes:
            self._disabled_at_head.add(zone.slug)
        else:
            self._disabled_at_head.discard(zone.slug)

    def _cancel_park(self, zone: Zone) -> None:
        """Withdraw only a park still owned by this queue. The new input requests a fresh plan."""
        active = self.deliveries.current(zone.climate_id)
        if active is not None and active.act in PARKS:
            self.deliveries.disown(zone.climate_id)

    def set_room_enable(self, zone: Zone, on: bool) -> None:
        """A person enabled or disabled a room.

        Enabled, the plan drives the head again and the next disablement parks
        afresh. Turning a room on from off, or off, is a fresh decision.
        """
        was_on = zone.enable
        zone.enable = on
        if on and not was_on and zone.leave_alone:
            # A disable and any safety run it allowed both end here.
            self._cancel_park(zone)
        if not on and zone.leave_alone:
            # A disable ends the interval now. Reports during the refresh
            # cooldown no longer count as reversals of a head left on.
            self.heads.leave_alone_left(zone.climate_id, None)
        # HA supplies a service context even for a bare call. Only MXZ's own
        # mirror restricts the park to a head that still shows off.
        if not on and zone.slug in self._adopting_enable:
            self._disabled_at_head.add(zone.slug)
        else:
            self._disabled_at_head.discard(zone.slug)
        held, field = self._held_press(zone.climate_id)
        leaves = self._leaves_alone(zone)
        # A head left on that already shows off gets no park at a disable, so the off it
        # shows is recorded here (planner.enable_written).
        head = self.hass.states.get(zone.climate_id)
        self._perform_room_steps(zone, enable_written(
            zone.climate_id, was_on=was_on, on=on, leave_alone=leaves,
            kept=self._kept_turn_on(zone.climate_id), held=held, field=field,
            off=leaves and head is not None and head.state == MODE_OFF,
        ))

    def _rooms_record(self) -> dict[str, Any]:
        """Each room's values, by head (``room_state.SECTION_ROOMS``)."""
        return {
            zone.climate_id: {
                "target": zone.target,
                "target_low": zone.target_low,
                "target_high": zone.target_high,
                "target_source": zone.target_source,
                "target_set_at": zone.target_set_at,
                "drift": zone.drift,
                "enable": zone.enable,
                "hands_off_released": zone.slug in self._hands_off_released,
                # Stored only while set or held, so a room with neither stores what it did.
                **({"disabled_at_head": True} if zone.slug in self._disabled_at_head else {}),
                **self._dropouts[zone.slug].recovery(),
                **({"reading": reading} if (reading := self._last_good.get(zone.slug)) is not None else {}),
                # A person's turn-on waiting in its adopt hold: a start arms the hold again.
                **({"turn_on_waits": True} if self._kept_turn_on(zone.climate_id) else {}),
            }
            for zone in self.zones
        }

    def _switches_record(self) -> dict[str, Any]:
        """The Coordinator, eco and lockout switches (``room_state.SECTION_SWITCHES``)."""
        return {key: getattr(self, key) for key in SWITCH_KEYS}

    def _fan_record(self) -> dict[str, Any]:
        """Each head's fan hold and echo memory (``room_state.SECTION_FAN``)."""
        return {zone.climate_id: self.fan.record(zone.climate_id).as_dict() for zone in self.zones}

    def _head_writes_record(self) -> dict[str, Any]:
        """Each head's memory of MXZ's writes (``room_state.SECTION_HEAD_WRITES``)."""
        return {
            cid: {name: memory.record() for name, memory in fields.items()}
            for cid, fields in self._head_writes.items()
        }

    def _floor_record(self) -> dict[str, Any]:
        """Each disabled room's floor run or yield, by head (``room_state.SECTION_FLOOR``)."""
        return {
            zone.climate_id: record
            for zone in self.zones
            if (record := self.floor.record(zone.slug))
        }

    def hands_off_released(self, slug: str) -> bool:
        """Whether this room's park landed (what the enable switch persists)."""
        return slug in self._hands_off_released

    def disabled_at_head(self, slug: str) -> bool:
        """Whether this room's disable is MXZ's mirror of an off at its head (what the enable
        switch persists beside the release)."""
        return slug in self._disabled_at_head

    def set_hands_off_released(self, slug: str, released: bool) -> None:
        """A floor run takes a released room's head (not released) or gives
        it back to its person or yields it (released)."""
        if released:
            self._hands_off_released.add(slug)
        else:
            self._hands_off_released.discard(slug)

    @property
    def startup_quiet(self) -> bool:
        """Whether Home Assistant is still starting (see _on_startup_timer)."""
        return self._startup_quiet

    def stale_window(self, slug: str) -> float | None:
        """The freshness window this room's sensor ran out of, while it reads
        stale; None while it does not."""
        if self._health.get(slug) != HEALTH_STALE:
            return None
        return self._stale_window[slug]

    def vane_kick_running(self, climate_id: str) -> bool:
        """Whether a vane kick owns this head now."""
        return climate_id in self._vane_kicks

    # -- entity-driven mutations --------------------------------------------
    def zone_drift(self, zone: Zone) -> float:
        """The zone's re-engage drift: its own override, else the global.

        The symmetric value the room's drift number shows; what starts a run
        on each side is :meth:`zone_drift_sides`.

        Clamped to the unit profile's bounds at READ, same as the global — a
        restored or hand-edited value must not collapse the coast window or
        park a room degrees off target.
        """
        if zone.drift is None:
            return self.engage_deadband
        lo, hi = self._profile["engage_bounds"]
        return cast("float", min(max(float(zone.drift), lo), hi))

    def zone_drift_sides(self, zone: Zone) -> tuple[float, float]:
        """The drift in use per side: (below target before heat, above before cool).

        The one place that decides it; every start decision reads it. Per
        side, the first of these that is set wins: the room's own "cooler by"
        / "warmer by", the room's drift number (an explicit write, never the
        global it displays while following), the global "cooler by" /
        "warmer by", then Allowed drift. With nothing set this is
        (zone_drift, zone_drift), exactly the single drift of before.
        """
        (heat, _), (cool, _) = self.zone_drift_sides_from(zone)
        return heat, cool

    def zone_drift_sides_from(
        self, zone: Zone
    ) -> tuple[tuple[float, str], tuple[float, str]]:
        """:meth:`zone_drift_sides`, each side paired with where it came from.

        The precedence lives here only, so the plan's ``drift_heat_from`` /
        ``drift_cool_from`` name the same branch that chose the value:
        ``room_cooler_by`` / ``room_warmer_by`` (the room's own side),
        ``room`` (the room's drift number), ``cooler_by`` / ``warmer_by``
        (the global side), or ``allowed_drift`` (nothing else set).
        In Away an explicit Away drift replaces both sides for every room.
        """
        if self.eco_drift is not None and self.eco_active():
            away = self.eco_drift, CONF_ECO_DRIFT
            return away, away

        def side(
            own: float | None, own_from: str, glob: float | None, glob_from: str
        ) -> tuple[float, str]:
            if own is not None:
                return own, own_from
            if zone.drift is not None:
                return self.zone_drift(zone), "room"
            if glob is not None:
                return glob, glob_from
            return self.engage_deadband, "allowed_drift"

        return (
            side(zone.drift_cooler_by, "room_cooler_by", self.drift_cooler_by, "cooler_by"),
            side(zone.drift_warmer_by, "room_warmer_by", self.drift_warmer_by, "warmer_by"),
        )

    def zone_side_targets(self, zone: Zone) -> tuple[float, float]:
        """The target each side measures from: (heat side, cool side).

        A dual-setpoint room's Heat to and Cool to; a single-target room's
        target, twice (so every decision computes exactly what it did before
        dual setpoints existed). A dual room whose numbers haven't restored
        yet reads its target until they do.
        """
        if zone.dual and zone.target_low is not None and zone.target_high is not None:
            return zone.target_low, zone.target_high
        return zone.target, zone.target

    def set_zone_target(self, zone: Zone, value: float) -> None:
        """Store a single-target room's target, as its target number was given it.

        The engage latch resets (a fresh decision) and the write is recorded
        (``_stamp_target``). The caller redraws and requests the recompute.
        """
        zone.target = value
        self.reset_engage_latch(zone.slug)
        self._stamp_target(zone)

    def set_zone_range(self, zone: Zone, low: float, high: float) -> None:
        """Store a dual-setpoint room's validated range; nothing is checked here.

        The target becomes the midpoint, the engage latch resets exactly as a
        target write resets it, any restore note is spent and the write is
        recorded (``_stamp_target``). The caller redraws and requests the
        recompute, as for ``set_zone_target``: a redraw here would show the new
        range before the rest of its request is applied.
        """
        zone.target_low, zone.target_high = low, high
        zone.target = range_target(low, high)
        zone.range_note = None
        self.reset_engage_latch(zone.slug)
        self._stamp_target(zone)

    def _stamp_target(self, zone: Zone) -> None:
        """Record where a room's new target or range came from, and when.

        ``"head"`` for the write that adopts a change made at the head (it
        spends the mark ``_perform_adopt_step`` set), ``"home_assistant"`` for
        any other: every other write comes through MXZ's number or room
        thermostat entities. Nothing reads it to decide what a head is sent.
        """
        adopting = zone.slug in self._adopting_target
        self._adopting_target.discard(zone.slug)
        zone.target_source = TARGET_SOURCE_HEAD if adopting else TARGET_SOURCE_HOME_ASSISTANT
        zone.target_set_at = dt_util.utcnow().timestamp()

    def restore_target_source(
        self, zone: Zone, source: str | None, set_at: float | None
    ) -> None:
        """A start resumed where the room's target came from and when (None: unknown)."""
        zone.target_source, zone.target_set_at = source, set_at

    def dual_switches(self) -> list[Zone] | None:
        """The rooms an options save switched to or from a dual setpoint, if that's all it did.

        Compares the entry's config now with the config this coordinator was
        built from, leaving out each room's dual setpoint key and any empty
        vane, stage, or safety wiring (the same room either way). If anything
        else differs, or no room was switched, it returns None.
        """
        entry = self.config_entry
        new = entry_config(entry)
        if _without_dual(new) != _without_dual(self._built_conf):
            return None
        raw = new.get(CONF_ZONES)
        if not isinstance(raw, list) or len(raw) != len(self.zones):
            return None
        switched = [
            zone for zone, z in zip(self.zones, raw, strict=True)
            if zone.dual != (z.get(ZONE_DUAL_SETPOINT) is True)
        ]
        return switched or None

    async def async_switch_dual_in_place(self) -> bool:
        """Apply an options save that only switched rooms to or from a dual setpoint.

        The room's entities stay in place and available, so its thermostat's
        features change on one state write (HomeKit rebuilds its accessory
        only then; a reload passes through unavailable, and it doesn't). The
        outcome is the reload's: switched on, a range seeded around the target
        at the minimum gap and new heat-to and cool-to numbers; switched off,
        the target at the range's snapped midpoint and those numbers removed
        from the registry. Both give the room a fresh engage decision, and the
        plan is recomputed at once. Returns False, changing nothing, for any other
        save; the caller then reloads the entry exactly as before.
        """
        switched = self.dual_switches()
        if switched is None or self.add_range_numbers is None:
            return False
        entry = self.config_entry
        # The options flow's one-shot note is for a reload; this replaces it.
        handoffs = self.hass.data.get(DUAL_HANDOFF_KEY, {})
        for zone in switched:
            handoffs.pop((entry.entry_id, zone.climate_id), None)
            if zone.dual:
                if zone.target_low is not None and zone.target_high is not None:
                    grid = self.heads.grid.read(zone.climate_id)
                    zone.target = grid.room_target(snapped_midpoint(
                        low=zone.target_low, high=zone.target_high, step=grid.target_step,
                    ))
                zone.dual = False
                zone.target_low = zone.target_high = None
                zone.range_note = None
            else:
                zone.dual = True
                zone.target_low, zone.target_high = self._seeded_range(zone)
                self.finish_range_restore(zone)
            _LOGGER.info(
                "%s switched %s a dual setpoint in place",
                zone.name, "to" if zone.dual else "from",
            )
            # A fresh decision, never a run resumed from the head's mode:
            # what the reload's latch reset left (it ran while the room was
            # still resuming from startup).
            self._startup_resume.pop(zone.slug, None)
            self._engage_latch[zone.slug] = ""
        self._built_conf = entry_config(entry)
        # One state write per entity: the thermostat's new features, range,
        # and target together.
        self.async_update_listeners()
        registry = er.async_get(self.hass)
        for zone in switched:
            if zone.dual:
                self.add_range_numbers(zone)
                continue
            for suffix in DUAL_ZONE_ENTITY_SUFFIXES:
                if entity_id := registry.async_get_entity_id(
                    "number", DOMAIN, f"{entry.entry_id}_{zone.slug}_{suffix}"
                ):
                    registry.async_remove(entity_id)
        await self.async_user_changed(at_once=True)
        return True

    def offer_range_restore(
        self, zone: Zone, is_low: bool, restored: float | None
    ) -> None:
        """One edge's restored value (None: nothing usable); the second settles both.

        The pair is decided as a whole, so a range never mixes one restored
        edge with one seeded edge: both restored edges, unless the room was
        just switched on (the options flow's handoff) or either is missing;
        then the pair the room state store resumed, or with none a range
        seeded around the (already restored) target at the minimum gap, never
        one an earlier opt-in left in the restore data.
        :meth:`finish_range_restore` then re-checks it, and the room's
        entities redraw.
        """
        offers = self._range_offers.setdefault(zone.slug, {})
        offers[is_low] = restored
        if len(offers) == 2:
            self._settle_range(zone)

    def _settle_range(self, zone: Zone) -> None:
        """Decide a dual room's pair from the edges offered so far (see above).

        Two offered edges, else the pair the room state store resumed, else seeded.
        """
        offers: dict[bool, Any] = self._range_offers.pop(zone.slug, {})
        fresh = zone.handoff is not None and zone.handoff.get("seed_range") is True
        saved = self._saved_ranges.get(zone.slug)
        if not fresh and offers.get(True) is not None and offers.get(False) is not None:
            low, high = offers[True], offers[False]
        elif not fresh and saved is not None:
            low, high = saved
        else:
            low, high = self._seeded_range(zone)
        zone.target_low, zone.target_high = float(low), float(high)
        self.finish_range_restore(zone)
        self.async_update_listeners()

    def _seeded_range(self, zone: Zone) -> tuple[float, float]:
        """A new range: centered on the room's target at the minimum gap, inside its bounds."""
        bounds = self.heads.grid.target_bounds(zone.climate_id)
        try:
            return shift_range(
                width=self.dual_min_gap, center=zone.target,
                bounds=bounds, step=self.heads.grid.step(zone.climate_id),
            )
        except RangeError:
            return bounds  # a head band narrower than the gap

    def finish_range_restore(self, zone: Zone) -> None:
        """Re-check a dual room's range once both of its numbers have restored.

        Each edge is clamped into the head's current bounds. If that leaves
        the pair narrower than the minimum gap, the range is re-centered at
        the minimum gap around its midpoint (sliding inside the bounds), and
        the room's detail says so once, until the range is next written.
        """
        if zone.target_low is None or zone.target_high is None:
            return
        lo, hi = self.heads.grid.target_bounds(zone.climate_id)
        low = min(max(zone.target_low, lo), hi)
        high = min(max(zone.target_high, lo), hi)
        if high - low < self.dual_min_gap - 1e-9:
            was = (zone.target_low, zone.target_high)
            try:
                low, high = shift_range(
                    width=self.dual_min_gap, center=(low + high) / 2,
                    bounds=(lo, hi), step=self.heads.grid.step(zone.climate_id),
                )
            except RangeError:
                low, high = lo, hi  # a head band narrower than the gap
            zone.range_note = (
                f"Restored heat to {was[0]:g} and cool to {was[1]:g} didn't fit"
                f" this head's limits {lo:g} to {hi:g} with the minimum gap,"
                f" so the range was re-centered at {low:g} to {high:g}."
            )
            _LOGGER.warning("%s: %s", zone.name, zone.range_note)
        zone.target_low, zone.target_high = low, high
        zone.target = range_target(low, high)

    def reset_engage_latch(self, slug: str) -> None:
        """Forget a zone's engage latch (its target changed -> fresh decision).

        An enabled, live room re-seeds from its head's mode, preserving existing
        retargeting behavior. A disabled room or a still-unresolved startup gets
        a fresh decision; new intent must not revive an old pending run.
        """
        for zone in self.zones:
            if zone.slug == slug:
                held, field = self._held_press(zone.climate_id)
                self._perform_room_steps(zone, target_written(
                    zone.climate_id, startup=slug in self._startup_resume,
                    coordinator=self.coordinator_enable, enabled=zone.enable,
                    kept=self._kept_turn_on(zone.climate_id), held=held, field=field,
                ))

    def _perform_room_steps(self, zone: Zone, steps: tuple[RoomStep, ...]) -> None:
        """Do what a person's write to a room does (``planner.target_written``,
        ``enable_written``), step by step."""
        for step in steps:
            match step:
                case HeadReport():
                    self._perform_head_report(zone.climate_id, step)
                case ReleaseEnded():
                    self._hands_off_released.discard(zone.slug)
                case SeedDropped():
                    self._startup_resume.pop(zone.slug, None)
                case Latch(entry) if entry is None:
                    self._engage_latch.pop(zone.slug, None)
                case Latch(entry) if entry is not None:
                    self._engage_latch[zone.slug] = entry

    async def async_request_room(
        self, zone: Zone, request: RoomRequest, *, by: str | None = None,
    ) -> None:
        """One request to change a room: checked whole, applied in one step, planned once.

        Every entrance comes through here: the room's thermostat, its target, heat-to and
        cool-to numbers and its enable switch, whoever called them (a person, an automation,
        a script, or MXZ adopting a change made at the head through the number and the switch).

        The whole request is checked first (``room_request.checked``), so a refused one raises
        a translated error with the room exactly as it was. Then everything it asks for is
        written before control is given up: a Dry pick or release, the target or the range,
        then the enable, which is the order of setting a room's target and then turning it on.
        No plan can read a room turned on at its old target, and nothing is redrawn until all
        of it is written, so no entity shows half of it. Then one save, one redraw of the
        room's entities and one request for a plan (``async_user_changed``; a new range's
        numbers, which that does not redraw, just before it), and last the one head write a
        Dry pick makes.

        ``by`` is who asked, when the entity called can tell (``entity.requested_by``). A
        request that turns the room on or off, or moves its target, goes on the room's record
        with it (``last_change.ChangeLog``); a change adopted from the head is the head's.
        """
        change = self._checked_room_request(zone, request)
        if change == RoomChange():
            return  # nothing asked for that this room takes: nothing to save or plan
        asked = self._asked(zone, change)
        if zone.slug in self._adopting_target or zone.slug in self._adopting_enable:
            by = BY_HEAD
        send_dry = False
        if change.dry:
            send_dry = self.dry.start_pick(zone)
        elif change.dry is not None:
            self.dry.release(zone)
        if change.span is not None:
            self.set_zone_range(zone, *change.span)
        if change.target is not None:
            self.set_zone_target(zone, change.target)
        if change.enable is not None:
            self.set_room_enable(zone, change.enable)
        if asked is not None:
            self.changes.requested(zone.slug, asked, by, dt_util.utcnow().timestamp())
        if change.span is not None:
            # Heat to, Cool to and the midpoint target show the range it moved under them.
            self.async_update_listeners()
        await self.async_user_changed()
        if send_dry:
            await self.dry.async_send(zone)

    @staticmethod
    def _asked(zone: Zone, change: RoomChange) -> str | None:
        """What ``change`` asks of the room as it is, for its record; None if nothing differs.

        Turning it on or off comes first: a mode and a temperature asked together are one
        request, to turn the room on.
        """
        if change.enable is not None and change.enable != zone.enable:
            return REQUEST_ON if change.enable else REQUEST_OFF
        moved = (change.target is not None and change.target != zone.target) or (
            change.span is not None and change.span != (zone.target_low, zone.target_high)
        )
        return REQUEST_TARGET if moved else None

    def _checked_room_request(self, zone: Zone, request: RoomRequest) -> RoomChange:
        """What ``request`` changes in the room, or the translated refusal to raise."""
        grid = self.heads.grid.read(zone.climate_id)
        try:
            return checked_room_request(
                request, grid=grid, dual=zone.dual, low=zone.target_low, high=zone.target_high,
                gap=self.dual_min_gap,
                dry_refusal=self.dry.pick_refusal(zone) if request.dry else None,
            )
        except Refused as err:
            placeholders = {"zone": zone.name}
            if err.of_range:
                lo, hi = grid.target_bounds()
                unit = self.temp_unit
                placeholders |= {
                    "min": f"{lo:g}{unit}", "max": f"{hi:g}{unit}",
                    "gap": f"{self.dual_min_gap:g}{unit}",
                }
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key=err.reason,
                translation_placeholders=placeholders,
            ) from err

    async def async_user_changed(self, *, at_once: bool = False) -> None:
        """A helper entity changed by the user -> recompute + act.

        ``at_once`` skips the request debounce (a room switched to or from a
        dual setpoint in place is recomputed at once, as a reload would be).

        The room surfaces (each thermostat, the plan sensor) re-render first,
        so a room's new enable, target or range shows at once rather than
        when the plan that follows finishes: a dashboard card showing the old
        value invites a second tap that undoes the first. Only a re-render,
        no decision; the plan itself is unchanged.
        """
        self.room_state.changed()
        if not self.coordinator_enable:
            self.deliveries.retire()
            await self._async_retire_vane_kicks()
        self.redraw_rooms()
        if at_once:
            await self.async_refresh()
        else:
            await self.async_request_refresh()

    async def async_select_shared_mode(self, mode: str) -> None:
        """A person asked for a shared direction (stamps the hysteresis clock).

        The request is then handled by the existing arbitration, unchanged: a
        changed direction stamps the mode-flip clock exactly as an automatic
        flip does, and what happens once that dwell elapses is arbitration's
        answer, not a rule of this method's. Nothing here gives the request an
        expiry, a renewal, a hold or any storage of its own.

        The heads stay as the last plan left them, in the old mode (``_planned_mode``). The
        compute this asks for reads each head against that mode, so the pick is a switch for
        them as one arbitration makes is (``planner.planned_mode``). With the Coordinator switch
        off or in a fixed standby park no plan holds the heads, and the pick is no switch: they
        come back to the plan in the mode the select shows then (``_back_in_plan``).

        The choice picks a direction and nothing else. It does not turn the
        coordinator on, wake a disabled room, or lift a lockout, the eco band, a
        standby hold or a setpoint clamp.
        """
        if mode != self.current_shared_mode:
            self.current_shared_mode = mode
            self._mode_by_votes = False
            self._stamp_mode_change()
            self._record_mode()
        await self.async_request_refresh()

    # -- seasonal changeover (optional, from local weather) -----------------
    @callback
    def _on_changeover_change(self, _event: Event[Any]) -> None:
        """The changeover weather entity updated -> re-evaluate the season."""
        self.hass.async_create_task(self._evaluate_changeover())

    @callback
    def _on_changeover_timer(self, _now: Any) -> None:
        """Hourly changeover re-read (forecasts refresh slowly)."""
        self._changeover_waiting = False
        self.hass.async_create_task(self._evaluate_changeover())

    async def _evaluate_changeover(self) -> None:
        """Read local weather and auto-drive the heat/cool lockout switches.

        No reading means no lockout, except after a start: the lockouts it
        restored stay until the source is read, or until the first hourly re-read.
        """
        if not self.changeover_entity:
            return
        outdoor_high = await self._read_outdoor_high()
        if outdoor_high is None and self._changeover_waiting:
            return
        self._changeover_waiting = False
        heat_lock, cool_lock = season_lockouts(
            outdoor_high=outdoor_high,
            heat_above=self.changeover_heat_above,
            cool_below=self.changeover_cool_below,
        )
        await self._drive_lockout(KEY_HEAT_LOCKOUT, heat_lock)
        await self._drive_lockout(KEY_COOL_LOCKOUT, cool_lock)

    async def _read_outdoor_high(self) -> float | None:
        """Local daily-high °F: a weather entity's forecast, or a temp entity's state."""
        entity_id = self.changeover_entity
        state = self.hass.states.get(entity_id) if entity_id else None
        if state is None or state.state in UNAVAILABLE_STATES:
            return None
        if cast("str", entity_id).startswith("weather."):
            try:
                resp: Any = await self.hass.services.async_call(
                    "weather",
                    "get_forecasts",
                    {"entity_id": entity_id, "type": "daily"},
                    blocking=True,
                    return_response=True,
                )
                forecast = (resp or {}).get(entity_id, {}).get("forecast") or []
                return float(forecast[0]["temperature"])
            except (HomeAssistantError, KeyError, IndexError, ValueError, TypeError):
                _LOGGER.warning(
                    "MXZ changeover: could not read a daily forecast from %s", entity_id
                )
                return None
        try:
            return float(state.state)
        except (ValueError, TypeError):
            return None

    async def _drive_lockout(self, key: str, desired: bool) -> None:
        """Set a lockout switch to ``desired`` (idempotent — only on a change)."""
        registry = er.async_get(self.hass)
        eid = registry.async_get_entity_id(
            "switch", DOMAIN, f"{self.config_entry.entry_id}_{key}"
        )
        if eid is None:
            return
        state = self.hass.states.get(eid)
        is_on = state is not None and state.state == "on"
        if is_on == desired:
            return
        await self.hass.services.async_call(
            "switch",
            "turn_on" if desired else "turn_off",
            {"entity_id": eid},
            blocking=True,
        )

    # -- external inhibit / low-power standby --------------------------------
    def _read_inhibit(self) -> bool:
        """True iff the watched entity is in its active state.

        A missing entity, or one reading unavailable/unknown, is NOT held: fail
        toward normal coordination — a stuck or dropped sensor must never park
        the house. A genuine "off" from an inverted grid sensor is a real state,
        not a dropout, so it still holds when inhibit_active_state == "off".
        """
        if not self.inhibit_entity:
            return False
        st = self.hass.states.get(self.inhibit_entity)
        if st is None or st.state in UNAVAILABLE_STATES:
            return False
        return st.state == self.inhibit_active_state

    @callback
    def _on_inhibit_change(self, _event: Event[Any]) -> None:
        """The watched inhibit entity changed -> re-evaluate the hold."""
        self.hass.async_create_task(self._evaluate_inhibit())

    @callback
    def _on_safety_change(self, _event: Event[Any]) -> None:
        """A zone's safety-priority sensor changed -> recompute now."""
        self.hass.async_create_task(self.async_request_refresh())

    @callback
    def _on_comfort_change(self, _event: Event[Any]) -> None:
        """A zone's Comfort priority entity changed -> recompute now."""
        self.hass.async_create_task(self.async_request_refresh())

    def _forget_left_alone(self) -> None:
        """No room is left alone, and no person's fan_only is kept, from now until a room's next
        run ends (``planner.left_alone``).

        Each caller is a documented exit (docs/FEATURES.md "What still parks it": the
        Coordinator switch turned on again, a fixed standby park), so the never-off guard lets
        out the park that follows for each head's stretch of being on now, even when the exit
        has ended before a compute sees it.

        Each room that was left alone, or kept in a person's fan_only, is parked for the exit
        from this moment (``not_driving``, as a plan made during the exit says), not from the
        first plan that says so: an exit can end inside one refresh cooldown, and its room is
        then one a plan parked (``RoomInput.was_parked``) all the same, so a person who turns
        its head on afterwards is read as at any parked head.

        No plan holds the heads through either exit, so none is the mode they were planned in
        (``_planned_mode``): a pick on the select made during it is no switch for them at the
        next plan, which judges them as the first plan after a start does. The Coordinator
        switch turned on again ends its exit at once (``_back_in_plan``).
        """
        for slug in (*self._left_alone, *self._kept_fan_only):
            self._park_reasons.setdefault(slug, "not_driving")
        self._left_alone = {}
        self._kept_fan_only = frozenset()
        self._planned_mode = None
        for zone in self.zones:
            self.never_off.release(zone.climate_id, declined=True)
        self._back_in_plan()

    def _back_in_plan(self) -> None:
        """The plan drives the heads again from now, if nothing still keeps them from it (the
        Coordinator switch on, no fixed standby park): they are planned in the shared mode as
        it is at this moment (``_planned_mode``).

        The plan that says so can wait out the refresh cooldown. Until it is applied, a turn-on
        at a head (``_turned_on``) and that plan (``planner.planned_mode``) both read this one
        mode. Left unset, each read the select at its own moment, and a pick made and undone in
        between gave them two answers: the turn-on was a head in the other mode, the plan saw no
        switch, nothing judged the turn-on and the never-off guard had to stop the park (review
        19). So a pick after this moment is a pick like any other: undone before a compute it
        changes nothing, and one that stands is a switch for the heads.
        """
        if self._planned_mode is None and self.coordinator_enable and not self.parked_by_standby():
            self._planned_mode = arbitration_mode(self.current_shared_mode)

    async def _evaluate_inhibit(self) -> None:
        """Re-read the inhibit entity; act only on a change of hold state.

        On the RELEASE edge, reseed the fan latch (the fan the hold left behind
        must not read as a manual departure) before re-applying the live plan.
        """
        new = self._read_inhibit()
        if new == self.inhibited:
            return
        released = self.inhibited and not new
        was_eco = self.eco_active()
        self.inhibited = new
        self._reset_on_eco_change(was_eco)
        if self.parked_by_standby():
            # A fixed park sends every head its park mode; its release must not relight one.
            self._forget_left_alone()
        elif released:
            # The end of a fixed park puts the heads back in the plan, in the mode the select
            # shows now. Any other hold never took them out of it.
            self._back_in_plan()
        if new:
            await self._async_retire_vane_kicks()
        elif released:
            self.fan.reseed_after_standby(zone.climate_id for zone in self.zones)
        await self.async_request_refresh()


# The drift_*_from values that come from the room itself (its own side, or its
# drift number): either one makes drift_source "room".
ROOM_DRIFT_SOURCES = frozenset({"room", "room_cooler_by", "room_warmer_by"})

# The per-room start-point keys, in the plan's room rows and on the room
# thermostat (read from the plan, never recomputed there).
START_POINT_KEYS = (
    "drift_source",
    "drift_heat_from",
    "drift_cool_from",
    "heat_start",
    "cool_start",
    "heat_demand_below",
    "cool_demand_above",
    "start_points_mode",
    "start_points_lockouts",
)


def _start_points(
    zone: Zone,
    common: dict[str, Any],
    *,
    sides: tuple[float, float],
    demand_bands: tuple[float, float],
    sources: tuple[str, str],
    targets: tuple[float, float],
) -> dict[str, Any]:
    """One room's start points: the edges its engage and demand calls compare to.

    ``common``, ``sides``, ``demand_bands``, and ``targets`` (each side's
    target) are exactly what this compute passed to room_call /
    engage_with_latch, and :func:`call_edges` is the one
    place those turn into edges, so the numbers shown are the numbers used.
    The start edges are where a coasting room starts a run (a running room
    still runs all the way to its target). A disabled room makes no call, so
    it has no edges; a missing reading doesn't move them.
    """
    eco = common["eco"]
    points: dict[str, Any] = {
        "drift_source": "room" if ROOM_DRIFT_SOURCES & set(sources) else "global",
        "drift_heat_from": sources[0],
        "drift_cool_from": sources[1],
        "heat_start": None,
        "cool_start": None,
        "heat_demand_below": None,
        "cool_demand_above": None,
        "start_points_mode": None,
        "start_points_lockouts": [],
    }
    if not zone.enable:
        return points
    edges = (
        *call_edges(
            target=zone.target, heat_band=sides[0], cool_band=sides[1],
            heat_target=targets[0], cool_target=targets[1], **common,
        ),
        *call_edges(
            target=zone.target, heat_band=demand_bands[0], cool_band=demand_bands[1],
            heat_target=targets[0], cool_target=targets[1], **common,
        ),
    )
    points.update(
        {
            # Rounded for display only: target - threshold can carry binary
            # noise (62 - 4.02 is 57.980000000000004). Six places keep any
            # setting entered to six decimals or fewer exact; finer ones are
            # shown to within a millionth of a degree. The plan's other
            # temperatures are entered values, shown as stored.
            **{
                key: round(edge, 6)
                for key, edge in zip(
                    ("heat_start", "cool_start", "heat_demand_below", "cool_demand_above"),
                    edges, strict=True,
                )
            },
            "start_points_mode": "eco" if eco else "comfort",
            # Eco ignores the lockouts, so they move nothing while it's on.
            "start_points_lockouts": [] if eco else [
                side for side, on in (
                    (MODE_HEAT, common["heat_lockout"]),
                    (MODE_COOL, common["cool_lockout"]),
                ) if on
            ],
        }
    )
    return points


def _distinct(entity_ids: Iterable[str | None]) -> list[str]:
    """Each configured entity once, in order, for one listener.

    Home Assistant calls a listener once per time its entity is listed, and
    several rooms may name the same sensor, Safety priority, Comfort priority
    or door/window entity.
    """
    return list(dict.fromkeys(entity_id for entity_id in entity_ids if entity_id))


def _zone_name(z: dict[str, Any], index: int) -> str:
    """A stored room's name, or the one its slug gives it."""
    return z.get(ZONE_NAME) or zone_slug(index).replace("_", " ").title()


def _stored_number(value: Any, label: str) -> float | None:
    """A stored drift read by ``float()`` (a numeric string counts), else None.

    None (blank) is None quietly. Anything else that isn't a finite number is
    None too, logged once per load naming ``label``, never a failed setup.
    """
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = math.nan
    if math.isfinite(number):
        return number
    _LOGGER.warning(
        "MXZ: the saved %s is %r, which isn't a number; ignoring it."
        " Configure names it so it can be fixed",
        label,
        value,
    )
    return None


def _drift_side(value: Any, low: float, high: float, label: str) -> float | None:
    """A stored uneven-drift side clamped into ``[low, high]``, or None (blank).

    Read like Allowed drift; anything that isn't a finite number is blank.
    """
    number = _stored_number(value, label)
    return None if number is None else min(max(number, low), high)


def _lost_vote_minutes(value: Any) -> float:
    """A stored lost-vote time limit in minutes, clamped into the UI's bounds.

    Blank (None) is the default; anything that isn't a finite number reads as
    blank rather than failing setup.
    """
    low, high = LOST_VOTE_TTL_BOUNDS
    try:
        number = float(value)
    except (TypeError, ValueError):
        return float(DEFAULT_LOST_VOTE_TTL)
    if not math.isfinite(number):
        return float(DEFAULT_LOST_VOTE_TTL)
    return min(max(number, float(low)), float(high))


def _finish_wait_minutes(value: Any) -> float:
    """A stored finish-first wait in minutes, clamped into the UI's bounds. Blank, or anything
    that isn't a finite number, is the default rather than a failed setup."""
    low, high = FINISH_WAIT_BOUNDS
    number = _stored_number(value, '"Longest wait for a running room"')
    return float(DEFAULT_FINISH_WAIT) if number is None else min(max(number, float(low)), float(high))


def _comfort_stale_seconds(value: Any) -> float | None:
    """A stored Comfort priority stale limit (hours) in seconds; 0 is None (no limit).

    Blank (None) is the default; anything that isn't a finite number reads as
    blank rather than failing setup. A stored value is clamped into the UI's
    bounds, so a negative one reads as 0.
    """
    low, high = COMFORT_STALE_HOURS_BOUNDS
    try:
        hours = float(value)
    except (TypeError, ValueError):
        hours = float(DEFAULT_COMFORT_STALE_HOURS)
    if isinstance(value, bool) or not math.isfinite(hours):
        hours = float(DEFAULT_COMFORT_STALE_HOURS)
    hours = min(max(hours, float(low)), float(high))
    return None if hours == 0 else 3600.0 * hours


def _finite(value: Any) -> float | None:
    """A stored number as a finite float, else None (a bool is not a number)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def _stored_speed(value: Any) -> str | None:
    """A stored room fan boost limit: a non-empty token, else None (no limit)."""
    return value if isinstance(value, str) and value else None
