"""Pure decision math for MXZ Coordinator — no Home Assistant dependency.

Mirrors the Jinja in the YAML package's ``sensor.mxz_plan`` and the setpoint/action
math in ``script.mxz_coordinate``. Kept HA-free so the validated truth table can be
unit-tested directly.
"""

from __future__ import annotations

import math
import operator
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from .const import (
    COMFORT_MISSING,
    COMFORT_NOT_A_NUMBER,
    COMFORT_NOT_SET,
    COMFORT_NUMBER,
    COMFORT_OFF,
    COMFORT_ON,
    COMFORT_ONOFF_DOMAINS,
    COMFORT_STALE,
    COMFORT_UNAVAILABLE,
    COMFORT_UNKNOWN,
    ECO_COOL_HIGH,
    ECO_COOL_LOW,
    ECO_HEAT_HIGH,
    ECO_HEAT_LOW,
    ENGAGE_SATISFIED,
    EVIDENCE_HA_WRITE,
    EVIDENCE_SAMPLE_TIMESTAMP,
    FLOOR_REARM_SECONDS,
    HEALTH_AWAITING,
    HEALTH_CADENCE_UNKNOWN,
    HEALTH_ELIGIBLE,
    HEALTH_HEALTHY,
    HEALTH_HOLDING,
    HEALTH_INVALID,
    HEALTH_STALE,
    MODE_COOL,
    MODE_FAN_ONLY,
    MODE_HEAT,
    MODE_OFF,
    OPENING_CLOSED,
    OPENING_CLOSING,
    OPENING_OPENING,
    OPENING_OVERRIDDEN,
    OPENING_PAUSED,
    OPENING_PAUSED_STATES,
    SENSOR_DROPOUT_HOLD,
    SENSOR_RECOVERY_SECONDS,
    STALE_MISSED_REPORTS,
    UNAVAILABLE_STATES,
    VOTE_EXPIRED,
    VOTE_LIVE,
    VOTE_STALE,
    VOTE_UNKNOWN,
)

# Home Assistant's own state strings (homeassistant.const), spelled out here
# so this module stays importable without Home Assistant.
STATE_ON = "on"
STATE_OFF = "off"
STATE_UNAVAILABLE = "unavailable"
STATE_UNKNOWN = "unknown"


def room_call(
    *,
    temp: float,
    target: float,
    enabled: bool,
    eco: bool,
    sensor_ok: bool,
    band: float | None = None,
    eco_cool_max: float,
    eco_heat_min: float,
    neutral: str,
    heat_lockout: bool = False,
    heat_lockout_floor: float = 0.0,
    cool_lockout: bool = False,
    cool_lockout_ceiling: float = 200.0,
    heat_band: float | None = None,
    cool_band: float | None = None,
    heat_target: float | None = None,
    cool_target: float | None = None,
) -> str:
    """Per-room call for one band (demand uses S/'neutral', engage uses D/'satisfied').

    Mirrors the primary/secondary_demand and primary/secondary_engage attributes.

    ``band`` is how far the room may sit off target either way. ``heat_band``
    (below target) and ``cool_band`` (above target) replace it for one side
    each; a side left None uses ``band``. Every side needs a value.

    ``heat_target`` / ``cool_target`` are a dual-setpoint room's Heat to and
    Cool to: the heat side measures from the first and the cool side from the
    second. Either left None uses ``target``, so a single-target room is the
    case where both equal ``target``.

    ``heat_lockout`` holds off the heat call (the room idles instead of heating — e.g.
    to let passive solar warm it in summer) UNLESS the room has dropped below
    ``heat_lockout_floor``, a safety floor so a genuinely cold room still gets heat.
    ``cool_lockout`` is the mirror for the cold season: it holds off the cool call
    (let the room drift down on its own) UNLESS it rises above ``cool_lockout_ceiling``.
    The eco extremes are unaffected; the two lockouts are independent.
    """
    heat_band = band if heat_band is None else heat_band
    cool_band = band if cool_band is None else cool_band
    if heat_band is None or cool_band is None:
        raise TypeError("room_call needs band, or both heat_band and cool_band")
    if not enabled:
        return MODE_OFF
    if not sensor_ok:
        return neutral
    # The comparisons read the same edges the plan shows (call_edges), so the
    # displayed start points and the decision cannot disagree.
    heat_below, cool_above = call_edges(
        target=target, heat_band=heat_band, cool_band=cool_band, eco=eco,
        heat_target=heat_target, cool_target=cool_target,
        eco_cool_max=eco_cool_max, eco_heat_min=eco_heat_min,
        heat_lockout=heat_lockout, heat_lockout_floor=heat_lockout_floor,
        cool_lockout=cool_lockout, cool_lockout_ceiling=cool_lockout_ceiling,
    )
    if temp > cool_above:
        return MODE_COOL
    if temp < heat_below:
        return MODE_HEAT
    return neutral


def call_edges(
    *,
    target: float,
    heat_band: float,
    cool_band: float,
    eco: bool,
    eco_cool_max: float,
    eco_heat_min: float,
    heat_lockout: bool,
    heat_lockout_floor: float,
    cool_lockout: bool,
    cool_lockout_ceiling: float,
    heat_target: float | None = None,
    cool_target: float | None = None,
) -> tuple[float, float]:
    """The two edges :func:`room_call` compares a reading to: (heat_below, cool_above).

    An enabled room with a usable reading calls cool iff ``temp > cool_above``
    (checked first), else heat iff ``temp < heat_below``. One function decides
    both the call and the start points the plan shows, so they can't drift.

    * Eco: the eco extremes, whatever the target, bands, or lockouts.
    * Otherwise ``heat_target - heat_band`` / ``cool_target + cool_band``,
      where each per-side target left None is ``target`` (a single-target
      room; a dual-setpoint room passes its Heat to and Cool to).
    * A lockout moves its side's edge out to the safety line: cool is held off
      while ``temp <= cool_lockout_ceiling`` and heat while
      ``temp >= heat_lockout_floor``, and with strict comparisons "past the
      comfort edge AND past the line" is exactly "past the farther of the two".
      The comfort edge is max()'s/min()'s FIRST argument, so a NaN on either
      side resolves as the original two comparisons did.

    Holding cool off can only leave a reading in the heat region if the two
    regions overlap: the cool comfort edge below the heat comfort edge
    (negative bands, or a Heat to above Cool to). The cool-first order
    answers "hold" for a reading past the cool edge, so there heat starts
    only AT OR BELOW the cool comfort edge. As a strict edge that is the
    next double above it, which the plan's six-place rounding shows as the
    cool edge itself. No caller passes this: drift is clamped positive, the
    demand band is at least the drift, the latch passes 0, and a
    dual-setpoint room's Heat to is always below its Cool to.
    """
    if eco:
        return eco_heat_min, eco_cool_max
    heat_from = target if heat_target is None else heat_target
    cool_from = target if cool_target is None else cool_target
    heat_below = heat_from - heat_band
    cool_above = cool_from + cool_band
    if cool_lockout and cool_above < heat_below:
        heat_below = math.nextafter(cool_above, math.inf)
    if heat_lockout:
        heat_below = min(heat_below, heat_lockout_floor)
    if cool_lockout:
        cool_above = max(cool_above, cool_lockout_ceiling)
    return heat_below, cool_above


def engage_with_latch(
    *,
    prior: str | None,
    band: float | None = None,
    neutral: str,
    heat_band: float | None = None,
    cool_band: float | None = None,
    **call_kwargs: Any,
) -> str:
    """Per-room engage with run-to-target hysteresis.

    The engage deadband exists so a satisfied room COASTS instead of flip-
    flopping — it was never meant to truncate the approach. Without a latch,
    a room cooling toward 63 would stop at 64 (target + band) and never reach
    the number the user actually set.

    * Not engaged (``prior`` is None): a room must drift PAST ``band`` to
      engage — unchanged behavior.
    * Engaged (``prior`` is cool|heat): the room runs all the way TO its
      target — satisfied means exactly the number the user set. Crossing the target — or a lockout / eco / disable /
      sensor dropout, all still evaluated via :func:`room_call` — disengages
      it back to ``neutral`` to coast until it drifts past ``band`` again.
    * A direction flip while engaged (overshoot, opened window) never
      whiplashes: anything other than continuing in ``prior``'s direction
      disengages to ``neutral`` first.

    Eco mode bypasses the latch entirely (protection extremes are already a
    wide band; run-to-extreme would defeat their purpose).

    ``heat_band`` / ``cool_band`` split ``band`` by side exactly as in
    :func:`room_call`. They only move where a run STARTS: every run still ends
    at the target, whichever side's drift started it.

    A dual-setpoint room passes ``heat_target`` / ``cool_target`` through
    ``call_kwargs``: a heat run then ends at Heat to and a cool run at Cool
    to (band 0 measured from each side's own target), then the room coasts.
    """
    if prior in (MODE_COOL, MODE_HEAT) and not call_kwargs.get("eco"):
        # Engaged phase: band 0 on both sides — the room runs exactly TO its
        # target, then coasts. The re-engage drift (``band``, or its per-side
        # split) is the only tunable here.
        raw = room_call(band=0.0, neutral=neutral, **call_kwargs)
        if raw == prior or raw == MODE_OFF:
            return raw
        return neutral  # target reached / lockout / direction flip -> coast
    return room_call(
        band=band, heat_band=heat_band, cool_band=cool_band, neutral=neutral,
        **call_kwargs,
    )


def freshness_window(
    *,
    report_interval: Any,
    max_age: Any,
    startup_grace: Any,
) -> tuple[float, float] | None:
    """Resolve one sensor's ``(maximum_age, startup_grace)``, or None.

    Same duration unit in and out (the coordinator passes minutes). ``None``
    means the sensor's cadence is UNKNOWN — no age cutoff applies to it, which
    is the honest default for a change-only or uncontracted source. There is no
    universal fallback interval to invent one from.

    * ``report_interval`` (P) alone -> ``3P``: stale at the third due instant.
    * an explicit ``max_age`` wins over that derivation, and must be at least
      P: a window narrower than one report would park a healthy room on its
      first quiet interval.
    * ``max_age`` alone is enough: a documented maximum age needs no cadence.
    * ``startup_grace`` defaults to the resolved maximum age.

    An input that is set must be a real, finite, positive number. A profile
    with one that is not — or with a maximum age shorter than its interval —
    is INVALID as a whole, and an invalid profile is no profile: ``None``,
    exactly as if nothing had been configured. Nothing in it is read as
    unset, raised, rounded or otherwise coerced into a cutoff the person did
    not write (the caller reports the rejection once).
    """
    durations: list[float | None] = []
    for value in (report_interval, max_age, startup_grace):
        if value is not None and (value := _positive(value)) is None:
            return None
        durations.append(value)
    interval, window, grace = durations
    if window is None:
        window = None if interval is None else interval * STALE_MISSED_REPORTS
    elif interval is not None and window < interval:
        return None
    if window is None:
        return None
    return (window, window if grace is None else grace)


def evidence_contract(
    *,
    basis: Any,
    sample_timestamp_attribute: Any,
    sample_sequence_attribute: Any,
) -> tuple[str, str | None, bool] | None:
    """Resolve one sensor's evidence basis, or None when nothing is trusted.

    Returns ``(basis, marker_attribute, marker_is_a_time)``. ``None`` is both
    the default and the answer to every unrecognised or unusable declaration:
    an untrusted source shows its age and is never enforced, however precise
    its configured cadence is.

    ``ha_state_write`` is a claim about the SOURCE, not about Home Assistant:
    it may be declared only where every accepted write — including the first
    one after setup or reload — is a current acquisition. ``sample_timestamp``
    needs exactly one marker attribute named; naming both is ambiguous, and an
    ambiguous marker is not trustworthy evidence.
    """
    if basis == EVIDENCE_HA_WRITE:
        return (EVIDENCE_HA_WRITE, None, False)
    if basis == EVIDENCE_SAMPLE_TIMESTAMP:
        stamp = _attribute(sample_timestamp_attribute)
        sequence = _attribute(sample_sequence_attribute)
        if stamp is not None and sequence is None:
            return (EVIDENCE_SAMPLE_TIMESTAMP, stamp, True)
        if sequence is not None and stamp is None:
            return (EVIDENCE_SAMPLE_TIMESTAMP, sequence, False)
    return None


def _attribute(name: Any) -> str | None:
    """``name`` as a usable attribute name, else None."""
    return name if isinstance(name, str) and name else None


def sample_evidence(
    *,
    marker: float | None,
    last: float | None,
    now: float,
    receipt: float | None,
    marker_is_a_time: bool,
) -> tuple[float | None, float | None]:
    """One marker observation -> ``(marker to remember, evidence time)``.

    Pure, and the whole of the marker contract. ``marker`` is the trusted
    marker carried by this write (a POSIX sample time, or a sample sequence
    number, compared exactly as the number it is — an integer sequence is
    never rounded through a float); ``last`` is the last marker accepted for
    this sensor.

    * a missing, equal or older marker is a cached or replayed write: it is
      diagnostic only, moves no deadline and recovers nothing;
    * a sample TIME later than the evaluation clock is not evidence either —
      it is a clock fault, and accepting it would grant a free window;
    * an accepted sample time IS the evidence time, so a genuinely old sample
      arrives already aged and recovers nothing;
    * a sample SEQUENCE has no wall-clock meaning, so its evidence time is the
      HA receipt time of the write that carried the advance. The first
      sequence seen is a baseline only: nothing has advanced yet.
    """
    if marker is None or (last is not None and marker <= last):
        return (last, None)
    if marker_is_a_time:
        if marker > now:
            return (last, None)
        return (marker, marker)
    if last is None or receipt is None:
        return (marker, None)
    return (marker, min(receipt, now))


def finite_number(value: Any) -> bool:
    """Whether a stored value is a finite number (a bool is not one)."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def as_float(value: Any) -> float | None:
    """Best-effort float() of a state attribute for idempotency comparison."""
    try:
        return float(value)
    except (ValueError, TypeError):
        return None


def bounded(value: float | None, default: float, bounds: tuple[float, float]) -> float:
    """A stored setting inside ``bounds``; None (not set) is ``default``."""
    if value is None:
        return float(default)
    return float(min(max(value, bounds[0]), bounds[1]))


def _positive(value: Any) -> float | None:
    """``value`` as a finite positive float, else None (unset or unusable)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        return None
    return number


def sensor_health(
    *,
    valid: bool,
    max_age: float | None,
    evidence_age: float | None,
    in_grace: bool,
    holding: bool = False,
) -> str:
    """Classify one room sensor. Pure; the whole freshness decision lives here.

    Evaluation order is validity, then basis, then age — M13's value handling
    precedes every age question, so freshness can never make a bad value good.

    ``max_age`` is None for every sensor that is not enforcement-capable: no
    trusted evidence basis, or no maximum age. Such a room is
    ``cadence_unknown`` — its age is shown and no cutoff exists for it.

    ``evidence_age`` is how long ago this incarnation witnessed a qualifying
    report, or ``None`` when it has witnessed none. A report qualifies when it
    is a state write of a valid value that this incarnation saw; it is FRESH —
    the word every recovery rule turns on — when its own deadline is still in
    the future, so a backlog flush delivering an already-aged report recovers
    nothing. A negative age is a write stamped in the future: not evidence.

    ``in_grace`` is the bounded startup grace. It makes a configured room
    provisionally eligible while it awaits its first witnessed report; it never
    claims the current value is fresh, and it never excuses an invalid one.

    ``holding``: the reading is not valid, and a short dropout's hold of the last
    good one is under way (:func:`dropout_hold`). The room is ``holding_last_reading``:
    the invalid value is never read, the last valid one stands in for it.
    """
    if not valid:
        return HEALTH_HOLDING if holding else HEALTH_INVALID
    if max_age is None:
        return HEALTH_CADENCE_UNKNOWN
    if evidence_age is not None and 0.0 <= evidence_age < max_age:
        return HEALTH_HEALTHY
    if in_grace:
        return HEALTH_AWAITING
    return HEALTH_STALE


@dataclass(frozen=True, slots=True)
class SensorRecovery:
    """The saved sample, any loss, and a startup decision waiting for a head report."""

    lost_at: float | None
    pending_start_at: float | None
    startup_until: float | None
    valid_since: float | None
    recovery_until: float | None


@dataclass(slots=True)
class SensorDropout:
    """The first loss and the latest valid report, independent of refresh timing.

    A valid reading takes effect immediately. Only the next loss needs to know
    how long it stayed valid, so recovery needs no timer or extra refresh.
    """

    lost_at: float | None = None
    pending_start_at: float | None = None
    startup_until: float | None = None
    valid_since: float | None = None
    health: str | None = None
    fresh_until: float | None = None
    # A witnessed report may still be held after a reload, even while the
    # new coordinator awaits its first report. It supplies no freshness evidence.
    resumed_until: float | None = None

    def recovery(self) -> dict[str, float]:
        """Keep the recovery interval and the latest report's absolute hold limit."""
        record: dict[str, float] = {}
        if self.lost_at is not None:
            record["lost_at"] = self.lost_at
            if self.pending_start_at is not None:
                record["pending_start_at"] = self.pending_start_at
            if self.startup_until is not None:
                record["startup_until"] = self.startup_until
        # A witnessed sample can outlive this start even before the first loss.
        if self.valid_since is not None and (self.lost_at is not None or self.cutoff is not None):
            record["valid_since"] = self.valid_since
            if (limit := self.cutoff) is not None:
                record["recovery_until"] = limit
        return record

    @property
    def cutoff(self) -> float | None:
        """The latest witnessed reading's expiry, including across a restart."""
        return self.resumed_until if self.resumed_until is not None else self.fresh_until

    def resume_recovery(
        self, recovery: SensorRecovery, started: float, grace_until: float | None,
    ) -> None:
        """Restore the loss even when the return did not survive the start."""
        lost = recovery.lost_at
        if lost is not None:
            if lost > started:
                return
            self.lost_at = lost
            self.startup_until = recovery.startup_until
            if (pending := recovery.pending_start_at) is not None and lost <= pending <= started:
                self.pending_start_at = pending
        back, limit = recovery.valid_since, recovery.recovery_until
        if back is None or back > started or (lost is not None and back < lost):
            return
        if limit is not None and started >= limit:
            # The previous sample expired. Count only the interval it covered.
            if lost is not None and limit >= back + SENSOR_RECOVERY_SECONDS:
                self.lost_at = limit
                self.pending_start_at = None
                self.startup_until = None
            return
        if self.health == HEALTH_AWAITING and limit is not None and grace_until is not None:
            self.resumed_until = min(limit, grace_until)
        elif self.health not in HEALTH_ELIGIBLE:
            return
        self.valid_since = back

    def start_hold(self, started: float, grace: float | None) -> None:
        """A running head with a saved reading gets one hold from startup."""
        # A later loss means the sensor already earned a new hold before
        # the head returned. Otherwise date the original loss from startup
        # without replacing the health or expiry of an intervening sample.
        if self.lost_at is not None and self.lost_at > started:
            return
        self.lost_at = started
        if self.health not in HEALTH_ELIGIBLE:
            self.health = HEALTH_HOLDING
        duration = SENSOR_DROPOUT_HOLD if grace is None else min(SENSOR_DROPOUT_HOLD, grace)
        self.startup_until = started + duration

    def hold_until(self, now: float, until: float | None) -> float | None:
        """A short return can replace the sample but cannot lengthen the startup hold."""
        end = dropout_hold(
            previous=self.health, until=until, lost_at=self.lost_at, fresh_until=self.fresh_until,
            resumed_until=self.resumed_until, hold=SENSOR_DROPOUT_HOLD, now=now,
            started=self.startup_until if self.health == HEALTH_HOLDING else None,
        )
        if end is None or self.startup_until is None:
            return end
        return min(end, self.startup_until) if now < self.startup_until else None

    def reading(self, at: float, health: str, fresh_until: float | None) -> None:
        # Only reports advance recovery. Account for silence between them
        # even if no refresh ran at expiry. A replacement right at the
        # cutoff leaves no gap in coverage.
        limit = self.cutoff
        if self.valid_since is not None and limit is not None and at > limit:
            self.lost(at)
        if health not in HEALTH_ELIGIBLE:
            self.valid_since = None
        elif self.valid_since is None:
            self.valid_since = at
        self.health = health
        self.fresh_until = fresh_until
        self.resumed_until = None

    def loss_time(self, at: float) -> float:
        """Which loss governs a missing reading at this instant, even before its callback."""
        # A late unknown report cannot extend the preceding sample's validity.
        if self.valid_since is not None and (limit := self.cutoff) is not None:
            at = min(at, limit)
        if self.lost_at is None or (
            self.valid_since is not None and at >= self.valid_since + SENSOR_RECOVERY_SECONDS
        ):
            return at
        return self.lost_at

    def lost(self, at: float) -> None:
        lost_at = self.loss_time(at)
        if self.lost_at is None or lost_at > self.lost_at:
            self.startup_until = None
            self.pending_start_at = None
        self.lost_at = lost_at
        self.valid_since = None


def dropout_hold(
    *,
    previous: str | None,
    until: float | None,
    lost_at: float | None,
    fresh_until: float | None,
    hold: float,
    now: float,
    started: float | None = None,
    resumed_until: float | None = None,
) -> float | None:
    """When the hold of a room's last good reading ends, for a reading that is not valid
    now; None for no hold. Pure.

    ``previous`` is the health of the last valid report (None when it had no last good
    reading) and ``until`` the end of a hold already under way (None for none). A hold needs
    an eligible report. During recovery across a start, ``resumed_until`` limits how long the
    report witnessed before the start can be held while awaiting a new one. A cached reading
    alone cannot start a hold. The hold lasts ``hold`` seconds from
    ``lost_at``, when the reading went bad, and never past ``fresh_until``, when the held
    reading would have gone stale by its maximum age (None for no cutoff), so a hold never
    stretches a maximum age. A start is the other case (``started``, None for none): a room
    whose head a reload or restart finds running, with a last good reading kept from before
    it and no usable reading now, holds that reading until ``started``, the same hold measured
    from the start. Once the hold ends, the room is ``invalid``.
    """
    if until is None:
        if lost_at is not None and (previous in HEALTH_ELIGIBLE or resumed_until is not None):
            until = lost_at + hold
            limit = resumed_until if resumed_until is not None else fresh_until
            if limit is not None:
                until = min(until, limit)
        elif started is not None:
            until = started
        else:
            return None
    return until if now < until else None


def season_lockouts(
    *, outdoor_high: float | None, heat_above: float, cool_below: float
) -> tuple[bool, bool]:
    """Derive (heat_lockout, cool_lockout) from the local outdoor daily-high temp.

    The decision is driven by *local weather*, not the calendar: pass the forecast
    daily high (from a weather entity) or an outdoor temperature reading.

    * high >= ``heat_above`` -> warm season -> heat_lockout on (don't actively heat).
    * high <= ``cool_below`` -> cold season -> cool_lockout on (don't actively cool).
    * in between (shoulder season) -> neither -> normal heat + cool.

    The gap between the two thresholds is the hysteresis band — the forecast has to
    swing across the whole shoulder zone to flip a lockout, so it won't chatter.
    ``None`` (no signal — weather unavailable) yields no lockout (safe: normal auto).
    """
    if outdoor_high is None:
        return (False, False)
    if outdoor_high >= heat_above:
        return (True, False)
    if outdoor_high <= cool_below:
        return (False, True)
    return (False, False)


def shared_mode(
    *,
    demands: list[str],
    current: str,
    allowed: bool,
    resting: str | None = None,
) -> str:
    """Choose the shared mode (cool|heat). Mirrors the mxz_plan state template.

    ``demands`` is one demand per zone in PRIORITY ORDER (index 0 = highest).
    ``current`` must already be normalized to cool|heat (cold start -> cool).
    ``allowed`` is the hysteresis gate. In a standoff (some zones calling cool
    while others call heat) the HIGHEST-PRIORITY calling zone wins — the N-zone
    generalization of "the primary room wins".

    ``resting`` biases the mode used when NO room is calling. ``None`` (or any
    non cool|heat value) keeps the original behavior — rest at ``current`` (the
    last called mode). Set it to cool|heat to always settle there when idle; a
    genuine opposite demand still flips the mode (the bias only changes the
    neutral fallback, gated by the same hysteresis as any other flip).
    """
    rest = resting if resting in (MODE_COOL, MODE_HEAT) else current
    any_cool = MODE_COOL in demands
    any_heat = MODE_HEAT in demands
    standoff = any_cool and any_heat

    if standoff:
        proposed = next(
            (d for d in demands if d in (MODE_COOL, MODE_HEAT)), current
        )
    elif any_cool:
        proposed = MODE_COOL
    elif any_heat:
        proposed = MODE_HEAT
    else:
        proposed = rest

    still = (current == MODE_COOL and any_cool) or (current == MODE_HEAT and any_heat)
    if proposed != current and allowed and (standoff or not still):
        return proposed
    return current


# Demand.priority tiers: lower sorts first / wins a standoff. These are the
# ONLY thing that encodes "a real demand beats a vote" -- it falls out of
# comparing (PRIORITY_VOTE, i) > (PRIORITY_DEMAND, j) for any i, j, not a
# hardcoded rule, which is what lets PRIORITY_SAFETY override either kind
# without a special case (see arbitrate()'s docstring).
PRIORITY_SAFETY = -1
PRIORITY_DEMAND = 0
PRIORITY_VOTE = 1
# A tripped freeze floor (a disabled room's heat at its floor) outranks every
# other want, a PRIORITY_SAFETY one included: freeze first. A tripped overheat
# ceiling sits at PRIORITY_SAFETY with its room index, so it settles against a
# safety room by room order. Nothing else ever carries this tier.
PRIORITY_FLOOR_HEAT = -2


@dataclass(frozen=True)
class Demand:
    """One zone's current want for the shared compressor's direction this tick.

    ``direction`` is :data:`MODE_COOL`, :data:`MODE_HEAT`, or ``None`` (wants nothing).
    ``priority`` is ``(tier, configured_index)``; lower sorts first.
    ``read_only`` is True for an advisory want (a vote): it is never sent to the
    voting head, though a safety vote that wins can still park another room's
    head (see :class:`Grant`). False for a coordinated room's own demand.
    ``boost`` is the room's Comfort priority (0 = none; higher sorts first
    within the same tier). :func:`arbitrate` ignores it at PRIORITY_SAFETY and
    above, and reads anything not a positive finite number as 0.
    """

    direction: str | None
    priority: tuple[int, int]
    read_only: bool = False
    boost: float = 0.0


def comfort_boost(demand: Demand) -> float:
    """The Comfort priority :func:`arbitrate` actually sorts ``demand`` by.

    0 for any entry at PRIORITY_SAFETY or above (a freeze floor, a Safety
    priority room, an overheat ceiling): those settle by room order alone,
    whatever a caller put on them. 0 too for anything that isn't a positive
    finite number, so a boost can raise an entry and never push it down.
    """
    boost = demand.boost
    if demand.priority[0] <= PRIORITY_SAFETY or isinstance(boost, bool):
        return 0.0
    if not isinstance(boost, (int, float)) or not math.isfinite(boost) or boost <= 0:
        return 0.0
    return float(boost)


def _rank(demand: Demand) -> tuple[int, float, int]:
    """Sort key: (tier, -comfort priority, room index); lower sorts first."""
    return (demand.priority[0], -comfort_boost(demand), demand.priority[1])


def comfort_priority(
    domain: str | None,
    state: str | None,
    *,
    age: float | None = None,
    stale_after: float | None = None,
) -> tuple[float, str]:
    """A Comfort priority entity's reading as ``(boost, status)``.

    ``domain`` is the entity's domain, or None when no entity is set.
    ``state`` is its state string, or None when the entity doesn't exist.
    ``age`` is seconds since its state last changed (None = unknown, read as
    fresh). ``stale_after`` is the stale limit in seconds (None = no limit).

    An on/off entity (``COMFORT_ONOFF_DOMAINS``) is 1 while exactly "on" and
    0 otherwise; an "on" older than ``stale_after`` is 0 and ``stale``. Any
    other domain is read as a number: its own value, where negative is 0 and
    NaN, infinity or text are 0 and ``not_a_number``. The stale limit never
    applies to a number. Unavailable, unknown and missing are 0. A reading
    can only ever raise a room, never lower it.
    """
    if domain is None:
        return 0.0, COMFORT_NOT_SET
    if state is None:
        return 0.0, COMFORT_MISSING
    if state == STATE_UNAVAILABLE:
        return 0.0, COMFORT_UNAVAILABLE
    if state == STATE_UNKNOWN:
        return 0.0, COMFORT_UNKNOWN
    if domain in COMFORT_ONOFF_DOMAINS:
        if state != STATE_ON:
            return 0.0, COMFORT_OFF
        if stale_after is not None and age is not None and age >= stale_after:
            return 0.0, COMFORT_STALE
        return 1.0, COMFORT_ON
    try:
        value = float(state)
    except (TypeError, ValueError):
        return 0.0, COMFORT_NOT_A_NUMBER
    if not math.isfinite(value):
        return 0.0, COMFORT_NOT_A_NUMBER
    return max(value, 0.0), COMFORT_NUMBER


def comfort_stale_in(
    domain: str | None,
    state: str | None,
    *,
    age: float | None,
    stale_after: float | None,
) -> float | None:
    """Seconds until a counting "on" goes stale, or None when nothing will.

    The recheck moment for :func:`comfort_priority`: positive only for an
    on/off entity reading "on" with a known age under a set limit.
    """
    if (
        domain not in COMFORT_ONOFF_DOMAINS or state != STATE_ON
        or stale_after is None or age is None or age >= stale_after
    ):
        return None
    return stale_after - age


@dataclass(frozen=True)
class Grant:
    """The arbitrated outcome for one tick.

    ``read_only`` is True only when THIS tick's answer differs from what it
    would be considering commanding Demands alone (an advisory want is the
    reason the answer moved, not merely that one happens to be active) AND
    the ordinary vote gate was open: no commanding Demand had a direction
    and no room was engaged. Such a flip runs no coordinated head into a
    reversal, so it is exempt from the dwell stamp. A safety vote that moves
    the answer while a coordinated room is calling or engaged mid-run parks
    that room's head, so it reads False and is stamped like any other flip.
    Once the answer settles (nothing is actively changing it any more), this
    reads False again, even while a vote is still what the settled answer
    agrees with -- there is nothing left to exempt from the dwell clock once
    nothing is proposing a change.

    ``by_safety`` is True while a PRIORITY_SAFETY (or freeze floor) Demand
    with a direction is active and that direction is the answer. It does not
    claim the safety tier changed the answer: the same answer may follow from
    order or the dwell alone.
    """

    direction: str
    read_only: bool
    by_safety: bool


def finish_holds(d: Demand, current: str) -> bool:
    """Whether finish-first holds ``d`` back while a run in ``current`` is under way
    (:func:`arbitrate`'s ``finish``): a commanding Demand at an ordinary tier (above
    PRIORITY_SAFETY) for another direction. A freeze floor, an overheat ceiling, a Safety
    priority want and a read-only vote are never held back."""
    return (
        not d.read_only and d.priority[0] > PRIORITY_SAFETY and d.direction not in (None, current)
    )


def arbitrate(
    demands: list[Demand],
    *,
    engaged: bool,
    current: str,
    allowed: bool,
    resting: str | None = None,
    running: bool = False,
    finish: bool = False,
) -> Grant:
    """:func:`shared_mode`, generalized over a priority-ordered Demand list.

    Reproduces the original ``shared_mode_with_votes``'s precedence exactly
    as the degenerate case where every Demand sits at PRIORITY_DEMAND or
    PRIORITY_VOTE and none at PRIORITY_SAFETY. What it fixes: today's "a
    real demand always fully preempts every vote, unconditionally" was a
    hardcoded wall, not a priority relationship -- so a hands-off zone's
    safety-tier vote could never preempt an enabled zone's merely-comfort
    demand, no matter how urgently it needed to. Here a PRIORITY_SAFETY
    Demand -- from EITHER a coordinated room or a hands-off vote -- outranks
    every ordinary Demand structurally, because ``(-1, i) < (0, j)`` always,
    not via a special case, and participates regardless of ``engaged`` or
    whether anything else is commanding.

    ``engaged`` mirrors the original gate's other half: a room mid-run
    toward its target (its own demand back inside the band, but still
    engaged) must not have the mode taken from it by a mere vote, even
    though its demand itself has gone quiet. It only ever suppresses an
    ORDINARY vote (PRIORITY_VOTE, read_only) -- never a safety one.

    ``running`` is narrower: a room is engaged in ``current`` itself, so its
    head is running toward its target in the shared mode. Resting mode then
    waits: with nothing calling, the mode stays ``current`` until that run
    ends, and only then rests. It changes nothing else: a real call for the
    other mode or a safety want still decides as before (an ordinary vote is
    already shut out, since a running room is engaged), and a person's pick
    never comes through here. A room engaged in the other mode is not
    running (its head is parked) and does not keep the mode.

    A tripped floor is one more commanding Demand: a freeze floor at
    PRIORITY_FLOOR_HEAT (ahead of every safety want), an overheat ceiling at
    PRIORITY_SAFETY. A standoff goes to the first ranked direction, so heat
    from a floor beats cool from a ceiling whatever their rooms' order, and
    two trips of one kind settle by room order.

    Comfort priority (``Demand.boost``) orders entries inside one tier only:
    the key is ``(tier, -boost, room index)``, so a boosted lower room's
    demand wins a standoff against an unboosted higher one, and a boosted
    vote wins among votes. It never crosses a tier, so a boosted vote still
    can't beat a real demand, and it is ignored at PRIORITY_SAFETY and above
    (:func:`comfort_boost`). It changes only which direction is proposed;
    ``allowed`` still holds every flip. All boosts 0 is exactly the old order.

    ``finish`` is finish-first: a room's run in ``current`` is under way and
    nothing has let a waiting call cut in (the caller decides both, see
    ``planner.decide``). Then a commanding Demand at an ordinary tier (above
    PRIORITY_SAFETY) for any other direction is left out, at any room order
    or Comfort priority, so the run keeps the mode until it ends. A freeze
    floor, an overheat ceiling and a Safety priority want are never left
    out: finish-first sits strictly below them. An ordinary vote is already
    shut out while a room is engaged.
    """
    if running:
        resting = None  # rest where the run is until it ends
    ranked = sorted(demands, key=_rank)
    if finish:
        ranked = [d for d in ranked if not finish_holds(d, current)]
    commanding = [d for d in ranked if not d.read_only]
    safety_votes = [
        d for d in ranked if d.read_only and d.priority[0] <= PRIORITY_SAFETY
    ]
    ordinary_votes = [
        d for d in ranked if d.read_only and d.priority[0] > PRIORITY_SAFETY
    ]
    commanding_silent = not any(d.direction for d in commanding)
    gate_open = commanding_silent and not engaged
    active = sorted(
        commanding + safety_votes + (ordinary_votes if gate_open else []),
        key=_rank,
    )
    full = shared_mode(
        demands=[d.direction for d in active if d.direction],
        current=current, allowed=allowed, resting=resting,
    )
    by_safety = any(
        d.direction == full and d.priority[0] <= PRIORITY_SAFETY for d in active
    )
    if not any(d.read_only and d.direction for d in active):
        return Grant(direction=full, read_only=False, by_safety=by_safety)
    plain = shared_mode(
        demands=[d.direction for d in active if d.direction and not d.read_only],
        current=current, allowed=allowed, resting=resting,
    )
    # Exempt from the dwell stamp only when the vote gate was open: no
    # commanding room calling AND none still engaged mid-run. A safety vote
    # that takes the mode from a calling room or from an engaged run that is
    # coasting inside its band parks a running head -- a real reversal the
    # coordinator causes -- so it stamps like any other flip.
    read_only = full != plain and gate_open
    return Grant(direction=full, read_only=read_only, by_safety=by_safety)


# One door/window reading: open, closed, or neither (unknown).
OPEN_READ = "open"
CLOSED_READ = "closed"


def opening_reading(state: str | None) -> str | None:
    """An opening entity's state as a reading: on is open, off is closed.

    Anything else (unavailable, unknown, a missing entity, any other text) is
    no reading at all, and no reading never starts a pause.
    """
    if state == STATE_ON:
        return OPEN_READ
    if state == STATE_OFF:
        return CLOSED_READ
    return None


def opening_state(
    *,
    raw: str | None,
    since: float,
    now: float,
    open_delay: float,
    close_delay: float,
    prior: str,
    override: bool,
) -> str:
    """A room's door/window state now. Pure; the whole pause decision lives here.

    ``raw`` is the reading (:func:`opening_reading`), held since ``since``
    (seconds, the same clock as ``now``). ``prior`` is the state the last
    evaluation found. ``override`` is a person running the room anyway: a
    manual change on its head during a pause, or its Window Override switch.

    * Open for the open delay pauses (PAUSED); open for less is OPENING, and
      a close then is CLOSED again with no pause.
    * A paused room that reads closed is CLOSING until it has read closed for
      the close delay, then CLOSED (resume). Opening again while CLOSING is
      PAUSED, and the close delay starts over at the next closed reading.
    * No reading (unavailable, unknown, missing) never starts a pause: an
      unpaused room is CLOSED. A paused room stays PAUSED: no reading is not
      proof that the opening closed.
    * An override is OVERRIDDEN while the opening is not closed: the room is
      never paused then. A closed reading ends it at once (CLOSED), so the
      next opening pauses again. An override with no pause to override (the
      room was CLOSED or OPENING, and there is no reading) leaves the room
      CLOSED.
    """
    paused = prior in OPENING_PAUSED_STATES
    if raw == CLOSED_READ:
        if paused and not override:
            return OPENING_CLOSED if now - since >= close_delay else OPENING_CLOSING
        return OPENING_CLOSED
    if override:
        if raw == OPEN_READ or paused or prior == OPENING_OVERRIDDEN:
            return OPENING_OVERRIDDEN
        return OPENING_CLOSED
    if raw == OPEN_READ:
        if paused:
            return OPENING_PAUSED
        return OPENING_PAUSED if now - since >= open_delay else OPENING_OPENING
    return OPENING_PAUSED if paused else OPENING_CLOSED


def opening_due(
    *, state: str, since: float, open_delay: float, close_delay: float
) -> float | None:
    """When ``state`` next changes by time alone, or None when it can't.

    The end of the open delay while OPENING, the end of the close delay while
    CLOSING (the room's resume time); nothing else changes without a reading.
    """
    if state == OPENING_OPENING:
        return since + open_delay
    if state == OPENING_CLOSING:
        return since + close_delay
    return None


class HeadWriteMemory:
    """MXZ's own writes of one setting to one head, in order, until reports pass them.

    The rule of the fan memory (F1, docs/formal/PARKED-FINDINGS.md), for a head's
    mode and each of its setpoints: a head shows its writes in order, so a report
    of a remembered value is MXZ's own and ends every write older than it. A report
    of a value not remembered is a person's. The first value is what the head last
    showed, and the rest are writes it hasn't shown yet. (A write into an empty memory
    while the head shows nothing sits first, as a write: ``withdrawn`` and ``expired``
    forget it unless the head shows it.)

    ``apart``: the memory of a field whose writes a refusal or an echo wait's end takes
    back (``withdrawn``, ``expired``: the parked setpoint, ``HeadDrivers.unsent``). It
    keeps what the head showed apart from MXZ's writes of that value, so taking a write
    back never takes what the head showed: the first entry counts no copy, a write of it
    follows it as an entry of its own (``wrote``), and a report puts the value it shows
    first with none and its copies still to come after it (``caught_up``), also when it
    shows the write's value on its own grid (``same``: a 0.5 °C head shows a write of 70 °F
    as 69.8). Only a write into an empty memory while the head showed nothing sits first
    counting a copy, so that is the one first entry ``withdrawn`` and ``expired`` may forget;
    full, the memory drops the oldest write, not the value the head showed. The record keeps
    the two entries, so a reload or restart tells them apart too, and writes a first entry
    that counts a copy behind a blank one (``[None, 0]``: the head showed nothing), because a
    memory that merges keeps the value the head showed, with writes of it still to come, in
    that same shape: a record main saved is read as main reads it (``keep_apart``). Any
    other memory merges a write of the shown value into its entry, as on main.

    Each value also counts its copies: the writes of it the head hasn't been seen
    to show. A head that takes a copy while it already shows the value shows
    nothing new, so a copy is known to be behind the head only once a report
    passes it.

    ``same(reported, written)`` compares a report with a write. A head can hold a
    setpoint only on its own grid, so for a setpoint it isn't equality. Its costs
    are F1's: while a head is behind, a person's pick of one of these older values
    reads as MXZ's own; a value written twice stays remembered, with the writes
    between, until a report rules them out; and a value MXZ wrote again before the
    head showed it keeps its last copy, so once a person's value replaces it, a
    press back to it reads as MXZ's own until a later write of MXZ's shows.
    """

    def __init__(self, size: int, *, apart: bool = False) -> None:
        self._size = size
        self._apart = apart
        self._entries: deque[list[Any]] = deque(maxlen=size)  # [value, copies]
        # A local service call while the entity is unavailable can explain
        # its first report back. It owes no later echo, even across a start.
        self.offline_park = False
        # The entry of the value the head was last seen to show (a report, a person's value, or
        # a restored record's first entry); None when no entry is. Only ``held`` reads it.
        self._shown: list[Any] | None = None

    def keep_apart(self) -> None:
        """From now on keep what the head showed apart from MXZ's writes of it (``apart``),
        for a memory restored from a record of the field (``restored``).

        A record such a memory wrote is restored apart already. Any other was written by a
        memory that merges a write of the shown value into its entry (main's), where a first
        entry that counts a copy is the value the head showed with that many writes of it
        still to come: it is read so, the writes now an entry of their own."""
        if not self._apart and self._entries and self._entries[0][1]:
            self._split(self._entries[0][0])
        self._apart = True

    def _split(self, written: Any) -> None:
        """The first entry's copies follow it as an entry of their own, under ``written``, the
        value they were written as; full, the oldest of the rest is dropped."""
        first, *rest = self._entries
        coming = [written, first[1]]
        first[1] = 0
        del rest[: max(0, 2 + len(rest) - self._size)]
        self._entries = deque([first, coming, *rest], maxlen=self._size)

    @property
    def values(self) -> tuple[Any, ...]:
        """What is remembered, oldest first."""
        return tuple(value for value, _ in self._entries)

    def record(self) -> list[list[Any]]:
        """What a store keeps: each value with its copies, oldest first. In an ``apart`` memory
        a first entry that counts a copy, a write the head never showed, follows a blank entry
        (``[None, 0]``: the head showed nothing), so the record is never one a memory that
        merges could have written (``keep_apart``)."""
        entries = [list(entry) for entry in self._entries]
        if self._apart and entries and entries[0][1]:
            return [[None, 0], *entries]
        return entries

    @classmethod
    def restored(cls, size: int, record: Any) -> HeadWriteMemory | None:
        """The memory ``record`` keeps, or None if it isn't one. A record that starts with a
        blank entry was written by an ``apart`` memory (``record``), and is restored as one."""
        if not isinstance(record, list) or not record:
            return None
        first = record[0]
        blank = (
            isinstance(first, list) and len(first) == 2 and first[0] is None
            and type(first[1]) is int and first[1] == 0
        )
        entries = record[1:] if blank else record
        if not entries:
            return None
        memory = cls(size, apart=blank)
        for entry in entries[-size:]:
            if not (
                isinstance(entry, list) and len(entry) == 2
                and (isinstance(entry[0], str) or finite_number(entry[0]))
                and type(entry[1]) is int and entry[1] >= 0
            ):
                return None
            memory._entries.append([entry[0], entry[1]])
        if blank and not memory._entries[0][1]:
            return None
        if not blank:
            memory._shown = memory._entries[0]
        return memory

    def wrote(
        self, value: Any, shown: Any = None, same: Callable[[Any, Any], bool] = operator.eq
    ) -> bool:
        """A write is going out while the head shows ``shown`` (None: nothing known).

        What the head shows before a write stays remembered until it reports a
        later one: until then the same report can come again. A rewrite of the
        last value is one more copy of it, not a new place in the order, except in a
        memory that keeps what the head showed ``apart``: there a write of the value the
        head showed (the first, with no copy), while the head shows nothing, follows it
        as an entry of its own, so a refusal or an echo wait's end that takes the write
        back leaves what the head showed; there a write into a full memory drops the oldest
        write, not the value the head showed. A write of what the head shows adds nothing
        when the shown value is the last one remembered and no value before it counts a
        copy: as far as the memory knows, nothing else of MXZ's is still to come, so the
        head shows nothing new for it and no report could ever count it off. In every
        other case it counts a copy, as any write does. Returns whether the write
        counted a copy.
        """
        if shown is not None and not self.own(shown, same):
            self.seen(shown)
        if (
            shown is not None and same(shown, value) and same(shown, self._entries[-1][0])
            and not any(copies for _, copies in list(self._entries)[:-1])
        ):
            return False
        if self._entries and self._entries[-1][0] == value and (
            not self._apart or len(self._entries) > 1 or self._entries[-1][1]
        ):
            self._entries[-1][1] += 1
        else:
            if self._apart and 1 < len(self._entries) == self._size and not self._entries[0][1]:
                del self._entries[1]
            self._entries.append([value, 1])
        return True

    def refused(self, value: Any) -> None:
        """The head refused a write that counted a copy: it will never show that copy.

        The copy is taken back, so no press of the value waits on it. The value
        stays remembered, as the base kept it: on a head whose integration may
        send a call before it raises, a refused call can still have gone through,
        and its late report is MXZ's own. Once that report can no longer come, the
        caller may forget it (``abandoned``). A call that never went out leaves
        nothing (``withdrawn``). A write of the shown value that follows it (``apart``)
        and is left with no copy is the shown value again, and goes.
        """
        for index in range(len(self._entries) - 1, -1, -1):
            entry = self._entries[index]
            if entry[0] == value and entry[1]:
                entry[1] -= 1
                if index == 1 and not entry[1] and self._entries[0][0] == value:
                    del self._entries[1]
                return

    def withdrawn(self, value: Any, shows: Callable[[Any], bool] | None = None) -> None:
        """A call that counted a copy of ``value`` never went out (a head whose integration
        raises only before it sends: ``HeadDrivers.unsent``). Its copy is taken back
        (``refused``), and so is its place: an entry left with no copy is forgotten, unless it
        is the first and the head shows its value now (``shows``; not given: it is kept). The
        first entry is what the head last showed, but a write into an empty memory while the
        head showed no setpoint sits first too, and the head never showed it. No report of the
        value is MXZ's for it."""
        for index in range(len(self._entries) - 1, -1, -1):
            entry = self._entries[index]
            if entry[0] == value and entry[1]:
                entry[1] -= 1
                if not entry[1] and (index or (shows is not None and not shows(value))):
                    del self._entries[index]
                return

    def expired(self, value: Any, shows: Callable[[Any], bool] | None = None) -> bool:
        """No write of ``value`` can land any more (timed by the parked setpoint guard): every
        copy still counted for it is taken back (``refused``) and the value is forgotten
        (``abandoned``). The first entry goes too when it was itself a write still waited on (it
        counted a copy) and the head does not show its value now (``shows``; not given: it
        stays): a write into an empty memory while the head showed no setpoint sits first, and
        nothing says the head ever showed it. A first entry that counted no copy is what the
        head showed, and stays. Returns whether anything changed."""
        waited_first = (
            shows is not None and bool(self._entries)
            and self._entries[0][0] == value and self._entries[0][1] > 0 and not shows(value)
        )
        took = False
        while any(kept == value and copies for kept, copies in self._entries):
            self.refused(value)
            took = True
        forgot = self.abandoned(value)
        if waited_first:
            self._entries.popleft()
            forgot = True
        return forgot or took

    def given_up(self) -> tuple[Any, ...]:
        """The values MXZ gave up on, oldest first: every copy of each taken back (a refused
        call, or a write the head never showed: ``refused``), and none of them the value the
        head last showed (the first). A report of one is still MXZ's, as long as its write
        can still land (``abandoned``)."""
        entries = list(self._entries)
        if not entries:
            return ()
        waited = {value for value, copies in entries if copies}
        found: list[Any] = []
        for value, _copies in entries[1:]:
            if value != entries[0][0] and value not in waited and value not in found:
                found.append(value)
        return tuple(found)

    def abandoned(self, value: Any) -> bool:
        """Forget a value MXZ gave up on, every copy of it taken back, once its write can no
        longer land: a report of it is then a person's. Every entry of it goes but the first
        (what the head last showed, also when it is the value), as the model's Abandon does.
        Any other value is kept, and so is the order of the rest. Returns whether an entry was
        forgotten."""
        if not self._entries or any(kept == value and copies for kept, copies in self._entries):
            return False
        first, *rest = self._entries
        left = [entry for entry in rest if entry[0] != value]
        if len(left) == len(rest):
            return False
        self._entries = deque([first, *left], maxlen=self._size)
        return True

    def own(self, reported: Any, same: Callable[[Any, Any], bool] = operator.eq) -> bool:
        """Whether this report can be one of MXZ's writes (or the value before them)."""
        return any(same(reported, value) for value, _ in self._entries)

    def held(self, reported: Any, same: Callable[[Any, Any], bool] = operator.eq) -> bool:
        """Whether this memory holds a write of MXZ's of this report's value, not only that
        value as what the head was last seen to show: an entry of it that counts a copy, or any
        entry of it but the one the head showed (a write still to show, or a refused one, which
        counts no copy). A write into an empty memory while the head showed nothing sits first
        and is such an entry, also once a refusal took back its copy; so is a write a full
        memory moved first. Read only to name why the one-write record reads a report apart
        (``head_writes.write_is_held``); everywhere else the first entry still reads as the value
        the head last showed. A record keeps no mark of which entry the head showed, so a memory
        restored from one with no blank entry takes its first entry for shown, as main does."""
        for entry in self._entries:
            value, copies = entry
            if value is not None and same(reported, value) and (copies or entry is not self._shown):
                return True
        return False

    def caught_up(
        self, reported: Any, same: Callable[[Any, Any], bool] = operator.eq, *, moved: bool = True,
        landing: Callable[[Any], bool] | None = None,
    ) -> None:
        """A report of a remembered value: the writes older than it are behind the head.

        A value written twice counts as its earliest write left: this report may
        be that one, with the writes after it still coming. One copy of it is
        shown now, unless the report shows the first value remembered and didn't
        move the setting (``moved``), which shows nothing new. A write of the shown
        value that followed it (the shown entry counts no copy, and the next is the same
        value, or in an ``apart`` memory one the report shows on the head's own grid) is that
        value's copies too. A memory that keeps what the head showed apart puts the value
        first with no copy and the copies still to come after it, as one entry under the
        value they were written as; any other keeps them on it.

        ``landing(value)``: a write of that value can still land (on a head whose writes have
        an echo wait, ``ParkedSetpointGuard.landing``). A report that would pass an older write
        that still counts a copy and can still land is not taken as MXZ's write of the value
        landing: it may be a person's press of a value whose write was lost, with that older
        write still on its way. The value goes first, as what the head shows, with no copy
        counted, and every write from the first such one on stays in its order, the reported
        value's own entry included, until it shows or can no longer land. (The writes in
        between that count no copy, or can no longer land, are passed. Full, the memory keeps
        the newest of them.)
        """
        self.offline_park = False
        if not self.own(reported, same):
            return
        entries = list(self._entries)
        index = next(i for i, (value, _copies) in enumerate(entries) if same(reported, value))
        kept = [entry for entry in entries[:index] if entry[1] and landing is not None and landing(entry[0])]
        del kept[: max(0, 1 + len(kept) + len(entries) - index - self._size)]
        if kept:
            self._entries = deque([[entries[index][0], 0], *kept, *entries[index:]], maxlen=self._size)
            self._shown = self._entries[0]
            return
        passed = False
        while not same(reported, self._entries[0][0]):
            self._entries.popleft()
            passed = True
        written = self._entries[0][0]
        if (
            len(self._entries) > 1 and not self._entries[0][1]
            and (
                self._entries[1][0] == self._entries[0][0]
                or (self._apart and same(reported, self._entries[1][0]))
            )
        ):
            written = self._entries[1][0]
            self._entries[0][1] += self._entries[1][1]
            del self._entries[1]
        if (passed or moved) and self._entries[0][1]:
            self._entries[0][1] -= 1
        if self._apart and self._entries[0][1]:
            self._split(written)
        self._shown = self._entries[0]

    def seen(self, shown: Any) -> None:
        """The head shows a value of a person's: it replaces the last one it showed.

        The writes it hasn't shown yet stay, since they can still arrive after
        it, and so does the value it showed while copies of it are still to come.
        """
        if self._entries and (not self._entries[0][1] or len(self._entries) == self._size):
            self._entries.popleft()
        self._entries.appendleft([shown, 0])
        self._shown = self._entries[0]

    def pressed(self, shown: Any, same: Callable[[Any, Any], bool] = operator.eq) -> None:
        """A person's change the hold adopted: what the head shows now replaces what it last
        showed (``seen``), unless nothing is shown or MXZ's own writes explain it."""
        if shown is not None and not self.own(shown, same):
            self.seen(shown)


class HeadSight:
    """What MXZ last saw of one head, and since when it has been out of sight.

    Adapted from ``Zone.observe`` / ``lost`` / ``status`` / ``vote`` in
    @csingley's ha-climate-zone-sequencer, commit f911e4a (``models.py``,
    MIT License; see NOTICE). The idea is his: out of sight, a head keeps its
    last-known vote for a time limit, because it may still be running that
    want and nothing can steer it either way, so dropping the vote at once
    would let a sibling contend blind. Past the limit the vote lapses.

    What differs here: the caller's clock is monotonic seconds; the boundary
    is half-open, as for a sensor's freshness cutoff (expired AT the limit,
    not after it); and a head not seen since MXZ started is timed from that
    start (:meth:`status` reads unknown until then, expired after), because
    every head is briefly unavailable while Home Assistant boots.

    It also keeps what the head was last seen running, for a room that votes
    by action (:meth:`action_vote`). That filter is MXZ's own extension of
    Chris's observed vote, not part of his design. ``settle`` is how long
    after a mode change a report of running is unconfirmed (see
    :meth:`observe`); 0 confirms every report at once.
    """

    def __init__(self, started: float, started_wall: float, settle: float = 0.0) -> None:
        self.mode: str | None = None  # the state last seen; None if never seen
        # An unknown report ends a vote but cannot confirm a park.
        self.last_visible: str | None = None
        # The head's own hvac_action last seen; None if it reported none.
        self.action: str | None = None
        # Whether it has reported one at all since MXZ started: a head that
        # has can't fall back to its mode by dropping it for one report.
        self.reports_action = False
        self.lost_at: float | None = started  # monotonic; None while in sight
        self.lost_wall: float | None = started_wall  # the same moment, for display
        # The heat or cool the head was last seen running in its own mode,
        # and when it was first seen no longer running it (None while it runs).
        self.ran: str | None = None
        self.stopped_at: float | None = None
        self.settle = settle
        # When its mode was last seen to change (monotonic); None if never.
        self.changed_at: float | None = None

    def observe(self, mode: str, action: Any = None, now: float | None = None) -> None:
        """Record the head's state and its own hvac_action, seen just now.

        A run counts only when the action agrees with the mode: heating in
        heat, cooling in cool. A head's action lags a mode change, so it can
        read heating in off or cooling in fan_only for a poll; such a
        contradiction is never a run, so it can't start, extend, or refresh
        one. A head that leaves the mode it ran in ends that run, hold and
        all; one that stops running in the same mode starts its hold, timed
        from the first sighting that shows it stopped. ``now`` is monotonic;
        without it a stop has no time to start a hold from, so it ends the
        run instead (no hold, no vote). A hold already running keeps its own
        start either way.

        A head's action can also lag the other way: just after a mode change
        it can read running in its new mode, carried over from the run
        before. So a run that starts within ``settle`` of the mode last
        changing is unconfirmed: no run, no vote, and stopping it starts no
        hold. It counts only if a sighting at or past the end of that window
        (:meth:`settles_in`) still shows it running. A run in the mode it
        already ran in, held or not, counts at once (that run was confirmed
        after the last change, so the window is over), as does any run while
        the mode has not changed since MXZ first saw the head.
        """
        if now is not None and self.mode is not None and mode != self.mode:
            self.changed_at = now
        self.mode = mode
        if mode not in UNAVAILABLE_STATES:
            self.last_visible = mode
        self.action = action if isinstance(action, str) else None
        self.reports_action = self.reports_action or self.action is not None
        self.lost_at = None
        self.lost_wall = None
        if runs(mode, self.action) and (
            now is None or self.changed_at is None or now - self.changed_at >= self.settle
        ):
            self.ran, self.stopped_at = mode, None
        elif mode != self.ran or (now is None and self.stopped_at is None):
            self.ran, self.stopped_at = None, None
        elif self.stopped_at is None:
            self.stopped_at = now

    def running(self) -> str | None:
        """The heat or cool the head is confirmed running now: in sight, past its settle
        (:meth:`observe`), and not in the hold after it stopped. None otherwise."""
        if self.lost_at is not None or self.stopped_at is not None:
            return None
        return self.ran

    def lose(self, now: float, wall: float) -> None:
        """Record that the head can't be seen; the limit runs from the first call."""
        if self.lost_at is None:
            self.lost_at = now
            self.lost_wall = wall

    def status(self, now: float, ttl: float) -> str:
        """live, stale, expired, or unknown (see VOTE_* in const)."""
        if self.lost_at is None:
            return VOTE_LIVE
        if now - self.lost_at >= ttl:
            return VOTE_EXPIRED
        return VOTE_UNKNOWN if self.mode is None else VOTE_STALE

    def expires_in(self, now: float, ttl: float) -> float | None:
        """Seconds until the vote expires, or None (in sight or already expired)."""
        if self.lost_at is None or now - self.lost_at >= ttl:
            return None
        return ttl - (now - self.lost_at)

    def vote(self, now: float, ttl: float) -> str | None:
        """The heat or cool that counts right now: the last seen, live or stale."""
        if self.status(now, ttl) not in (VOTE_LIVE, VOTE_STALE):
            return None
        return self.mode if self.mode in (MODE_COOL, MODE_HEAT) else None

    def action_vote(self, now: float, ttl: float, hold: float) -> str | None:
        """:meth:`vote`, counted only while the head runs it, or for ``hold`` after.

        Never more than :meth:`vote`: this only drops a vote, it never makes
        one. A lost head is judged as it was last seen (the moment it was
        lost), so it keeps the vote it last had, running or held, stale until
        the time limit, exactly as :meth:`vote` does. The hold is half-open,
        like the time limit: over AT ``hold``, not after it.
        """
        vote = self.vote(now, ttl)
        if vote is None or vote != self.ran:
            return None
        if self.stopped_at is None:
            return vote
        seen = now if self.lost_at is None else self.lost_at
        return vote if seen - self.stopped_at < hold else None

    def hold_ends_in(self, now: float, hold: float) -> float | None:
        """Seconds until a stopped head's held vote drops, or None (no hold running).

        None while the head is out of sight: its vote is then kept as last
        seen, and :meth:`expires_in` times it.
        """
        if self.lost_at is not None or self.ran is None or self.stopped_at is None:
            return None
        left = hold - (now - self.stopped_at)
        return left if left > 0 else None

    def settles_in(self, now: float) -> float | None:
        """Seconds until an unconfirmed run's window ends (0: it has), or None.

        None unless the head was last seen, in sight, running a mode it is
        not counted as running (see :meth:`observe`). Past the window it is 0:
        a sighting is due to confirm it.
        """
        if (
            self.lost_at is not None
            or self.changed_at is None
            or self.mode == self.ran  # confirmed (or never in a window)
            or not runs(self.mode, self.action)
        ):
            return None
        return max(0.0, self.settle - (now - self.changed_at))


# The head's own hvac_action that means it is running its mode.
_RUNNING = {MODE_HEAT: "heating", MODE_COOL: "cooling"}


def runs(mode: Any, action: Any) -> bool:
    """Whether a head's own hvac_action says it runs its mode: heating in
    heat, cooling in cool. Anything else, a lagging action included, is not
    a run."""
    return isinstance(action, str) and _RUNNING.get(mode) == action


def floor_call(
    *,
    temp: float,
    sensor_ok: bool,
    low: float | None,
    high: float | None,
    prior: str | None,
    margin: float,
) -> str | None:
    """A disabled room's floor want: heat, cool, or None. Pure.

    Untripped (``prior`` None): heat below ``low``, cool above ``high``.
    Tripped heat holds until the room reaches ``low + margin`` (the clear
    line), tripped cool until ``high - margin``; then the floor is untripped
    and re-trips only past the floor again. The margin is the whole minimum
    run: no separate timer. Without a usable reading there is no want, from
    any prior: a floor never acts blind. ``None`` for ``low``/``high`` is no
    floor/ceiling.
    """
    if not sensor_ok:
        return None
    if prior == MODE_HEAT and low is not None and temp < low + margin:
        return MODE_HEAT
    if prior == MODE_COOL and high is not None and temp > high - margin:
        return MODE_COOL
    if low is not None and temp < low:
        return MODE_HEAT
    if high is not None and temp > high:
        return MODE_COOL
    return None


@dataclass(frozen=True)
class FloorRun:
    """One tripped floor's progress record (the no-progress cap's state).

    ``mark`` is the best reading credited this run (highest for heat, lowest
    for cool), moved only by a whole ``step``; ``driven`` is how many seconds
    MXZ has driven the head in the floor's direction since the mark last
    moved; ``worst`` is the worst reading (lowest for heat) in the last
    ``FLOOR_REARM_SECONDS`` of that driving, frozen once the run stalls, so
    only a genuinely new low past it re-arms the run. ``recent`` holds the
    readings that window needs, as (``driven`` when read, reading), oldest
    first: only those that are still in it and worse than every later one.
    """

    direction: str
    mark: float
    worst: float
    driven: float = 0.0
    stalled: bool = False
    recent: tuple[tuple[float, float], ...] = ()


def floor_progress(
    run: FloorRun, *, temp: float, driven_for: float, step: float, cap: float
) -> FloorRun:
    """Advance one floor run by one reading. Pure.

    ``driven_for`` is the time the head was actually driven in the run's
    direction since the last reading (0 while it waited). A reading one
    ``step`` past the mark moves the mark there and restarts the clock; a
    clock that reaches ``cap`` stalls the run. A stalled run re-arms (as a
    new run) only on a reading one step past its worst one in the last
    ``FLOOR_REARM_SECONDS`` of driving before the stall (decision 11, P9);
    reaching the clear line is the caller's other way out
    (:func:`floor_call`). The window is on the run's own clock (driven
    time), so a dip an hour of driving or more before the stall no longer
    counts. ``worst`` restarts at each gain and is frozen while stalled, so
    a room that keeps cooling in sub-step increments re-arms once it is one
    step below it. A sensor flickering between two adjacent values does
    neither: its low is in the window, and is already the window's worst,
    while that low recurs within each ``FLOOR_REARM_SECONDS`` of driving. A
    value held longer than that with nothing worse, then a reading one step
    past it, re-arms (P14).
    """
    sign = 1.0 if run.direction == MODE_HEAT else -1.0
    if run.stalled:
        if sign * (run.worst - temp) >= step - 1e-9:
            return FloorRun(direction=run.direction, mark=temp, worst=temp)
        return run
    gained = sign * (temp - run.mark) >= step - 1e-9
    if gained:
        return replace(run, mark=temp, worst=temp, driven=0.0, recent=())
    driven = run.driven + max(driven_for, 0.0)
    # A reading leaves the window once older than its span, or once a later
    # one is as bad or worse (it can no longer be the window's worst).
    recent = (
        *(
            (at, seen) for at, seen in run.recent
            if at >= driven - FLOOR_REARM_SECONDS and sign * (temp - seen) > 0
        ),
        (driven, temp),
    )
    return replace(
        run, worst=recent[0][1], driven=driven, stalled=driven >= cap, recent=recent
    )


def setpoints(
    *,
    mode: str,
    target: float,
    eco: bool,
    clamp_min: float,
    clamp_max: float,
    band: float = 2.0,
    step: float = 1.0,
    eco_cool: tuple[float, float] = (float(ECO_COOL_LOW), float(ECO_COOL_HIGH)),
    eco_heat: tuple[float, float] = (float(ECO_HEAT_LOW), float(ECO_HEAT_HIGH)),
    heat_target: float | None = None,
    cool_target: float | None = None,
) -> tuple[float, float]:
    """Return (low, high) setpoint edges, clamped. Mirrors the actuator's edge math.

    Unit-agnostic: ``band``/``step``/``eco_*`` carry the temperature unit. The
    defaults reproduce the original °F behavior (2° band, whole-degree steps,
    76/78 & 59/61 eco edges); a °C caller passes a 1° band, 0.5° step, and metric
    eco edges. Edges are rounded to ``step`` and clamped to [clamp_min, clamp_max].

    A dual-setpoint room builds them from ``cool_target`` (Cool to) while the
    mode is cool and from ``heat_target`` (Heat to) otherwise; either left
    None uses ``target``.
    """
    if eco:
        return eco_cool if mode == MODE_COOL else eco_heat
    side = cool_target if mode == MODE_COOL else heat_target
    tc = max(min(target if side is None else side, clamp_max), clamp_min)
    if mode == MODE_COOL:
        low, high = max(tc - band, clamp_min), tc
    else:
        low, high = tc, min(tc + band, clamp_max)
    return (_round_to(low, step), _round_to(high, step))


def range_delta(*, temp: float, low: float, high: float) -> float:
    """How far ``temp`` sits outside ``[low, high]``: the fan boost's distance.

    ``low - temp`` below the range, ``temp - high`` above it, 0 inside. A
    single target is ``low == high == target``, where this is
    ``abs(temp - target)`` exactly (IEEE subtraction is antisymmetric).
    """
    if temp < low:
        return low - temp
    if temp > high:
        return temp - high
    return 0.0


class RangeError(ValueError):
    """A dual-setpoint write that is refused; ``reason`` is its translation key."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


# RangeError reasons (each is an exception translation key in strings.json).
RANGE_OUT_OF_BOUNDS = "range_out_of_bounds"
RANGE_TOO_NARROW = "range_too_narrow"
RANGE_PUSH_OUT_OF_BOUNDS = "range_push_out_of_bounds"
RANGE_TOO_WIDE = "range_too_wide"


def resolve_range(
    *,
    low: float,
    high: float,
    new_low: float,
    new_high: float,
    gap: float,
    bounds: tuple[float, float],
    step: float,
) -> tuple[float, float]:
    """The (Heat to, Cool to) a dual-setpoint write lands on, or RangeError.

    ``low``/``high`` are the current pair and ``new_low``/``new_high`` the
    asked-for one (pass the current value for an edge that isn't written).
    Writes are refused, never silently clamped:

    * each edge snaps to ``step`` (the climate tile's snap) and must sit
      inside ``bounds``;
    * a pair at least ``gap`` wide is taken as it is;
    * when only ONE edge moved and the pair got too narrow (or crossed), the
      other edge is pushed to keep exactly ``gap``, the way ecobee and Nest
      behave; a push past ``bounds`` is refused;
    * when BOTH moved and the pair is too narrow or inverted, it's refused.
    """
    lo, hi = bounds
    nl, nh = _round_to(new_low, step), _round_to(new_high, step)
    if not (lo <= nl <= hi and lo <= nh <= hi):
        raise RangeError(RANGE_OUT_OF_BOUNDS)
    if nh - nl >= gap - 1e-9:
        return nl, nh
    low_moved, high_moved = nl != low, nh != high
    if low_moved and not high_moved:
        nh = nl + gap
        if nh > hi:
            raise RangeError(RANGE_PUSH_OUT_OF_BOUNDS)
        return nl, nh
    if high_moved and not low_moved:
        nl = nh - gap
        if nl < lo:
            raise RangeError(RANGE_PUSH_OUT_OF_BOUNDS)
        return nl, nh
    raise RangeError(RANGE_TOO_NARROW)


def shift_range(
    *,
    width: float,
    center: float,
    bounds: tuple[float, float],
    step: float,
) -> tuple[float, float]:
    """A ``width``-wide (Heat to, Cool to) centered on ``center``, inside ``bounds``.

    What writing a dual-setpoint room's target does, and how a range is
    seeded and re-centered. Heat to snaps to ``step`` (halves round up, so a
    range whose width is an odd number of steps sits half a step above
    ``center`` rather than flipping with Python's half-to-even rounding);
    Cool to is Heat to plus ``width`` exactly. A range that would cross a
    bound slides back inside, still ``width`` wide; one wider than the
    bounds is refused.
    """
    lo, hi = bounds
    if width > hi - lo + 1e-9:
        raise RangeError(RANGE_TOO_WIDE)
    low = center - width / 2
    if step > 0:
        low = math.floor(low / step + 0.5) * step
    low = min(max(low, lo), hi - width)
    return low, low + width


def snapped_midpoint(*, low: float, high: float, step: float) -> float:
    """The target a dual-setpoint room returns to: its midpoint, on ``step``.

    The climate tile's own snap (``round(x / step) * step``).
    """
    return _round_to((low + high) / 2, step)


def _round_to(value: float, step: float) -> float:
    """Round ``value`` to the nearest multiple of ``step`` (step<=0 -> unchanged)."""
    if step <= 0:
        return value
    return round(value / step) * step


def fan_for_delta(
    *,
    delta: float,
    cur_idx: int,
    up_at: tuple[float, ...],
    down_at: tuple[float, ...],
    max_idx: int,
) -> int:
    """Pick a fan-ladder INDEX (0..) from how far the room is off-target.

    Tesla-style: a big ``delta`` steps the fan up toward ``max_idx``; as the room
    closes on target the fan eases down. ``up_at``/``down_at`` carry a 0.5 °F
    hysteresis band so the speed doesn't chatter on the boundary. The caller owns
    persisting ``cur_idx`` between calls (per head).
    """
    # step UP as far as delta allows, never above max_idx
    while cur_idx < len(up_at) and cur_idx < max_idx and delta >= up_at[cur_idx]:
        cur_idx += 1
    # step DOWN only once delta clears the lower rung's down-threshold
    while cur_idx > 0 and delta < down_at[cur_idx - 1]:
        cur_idx -= 1
    return min(cur_idx, max_idx)


def head_action(*, engage: str, mode: str, eco: bool, idle: str = MODE_FAN_ONLY) -> str:
    """Map a head's engage state to the mode to command. Mirrors p_act/s_act.

    ``idle`` is the pre-resolved parking mode (fan_only or off) for a head that
    is neither disabled nor running — satisfied rooms and standoff losers both
    land there. Precedence: disabled > eco-satisfied > running > idle.
    """
    if engage == MODE_OFF:
        return MODE_OFF
    if eco and engage == ENGAGE_SATISFIED:
        return MODE_OFF
    if engage == mode:
        return mode
    return idle
