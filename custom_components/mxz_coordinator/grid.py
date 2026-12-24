"""What a head accepts, and what a local head is sent for a command. No Home Assistant.

``heads.HeadGrid`` reads a head's live entity into a :class:`Grid`: its native band and unit,
its setpoint step, and the system's unit and clamp band, with the room's target step
(:func:`room_step`). The grid holds the rules every caller reads it by: the band the head will
accept in the system unit (:meth:`Grid.safe_band`), a command clamped into it, the bounds a
room's target may take, the target nearest a value that the head can hold
(:meth:`Grid.holdable`), the targets the head holds past a value in one direction
(:meth:`Grid.targets_beyond`), and whether a setpoint is already where a command would put it
on the head's own grid.
:func:`local_calls` is the service calls a local head gets for one command; ``LocalDriver``
sends them in order. :func:`parked_setpoint_call` is the one call a single-setpoint head parked
``off`` gets to show its room's target. :func:`convert` is Home Assistant's ``TemperatureConverter`` for °C and
°F (``tests/test_grid.py`` compares the two on every supported release).
"""

from __future__ import annotations

import math
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from itertools import groupby
from typing import Any, NamedTuple

from .const import MODE_COOL, MODE_HEAT, MODE_OFF
from .logic import as_float, outward
from .units import UNIT_C, UNIT_F, snap_to_step

# ClimateEntityFeature.TARGET_TEMPERATURE and TARGET_TEMPERATURE_RANGE.
_TARGET_TEMP = 1
_RANGE = 2


def convert(value: float, from_unit: str, to_unit: str) -> float:
    """A temperature in ``from_unit`` in ``to_unit``, as Home Assistant converts it.

    The same unit returns the value as it is. °C and °F only: anything else raises
    ``ValueError``.
    """
    if from_unit == to_unit:
        return value
    if from_unit == UNIT_C and to_unit == UNIT_F:
        return value * 1.8 + 32.0
    if from_unit == UNIT_F and to_unit == UNIT_C:
        return (value - 32.0) / 1.8
    raise ValueError(f"no conversion from {from_unit!r} to {to_unit!r}")


# The finest room target step in a °F system (Discussion #166).
HALF_STEP_F = 0.5


def _readable(native_step: float, native_unit: str | None) -> bool:
    """Whether a head's setpoint grid can be read: a step, in °C or °F. A head with no entity
    yet (its integration hasn't loaded) or one that reports no step has none."""
    return native_unit in (UNIT_C, UNIT_F) and native_step > 0 and math.isfinite(native_step)


def _half_degree_room(
    system_unit: str, native_step: float, native_unit: str | None, precision: float
) -> bool:
    """Whether a head on a ``native_step`` grid in ``native_unit``, its setpoint shown to
    ``precision``, takes half-°F targets in a °F system: it holds setpoints closer together than
    a whole °F, and shows a half degree, so a half-degree target can be read back off it. A grid
    that can't be read (no step, no °C or °F unit) or a head shown to whole °F does not."""
    if system_unit != UNIT_F or not _readable(native_step, native_unit):
        return False
    if not 0 < precision <= HALF_STEP_F:
        return False
    return (native_step * 9 / 5 if native_unit == UNIT_C else native_step) < 1.0


def room_step(
    system_unit: str,
    profile_step: float,
    native_step: float,
    native_unit: str | None,
    precision: float,
) -> float:
    """A room's target step: what its head's setpoint grid needs, in the system unit.

    In a °F system a head whose grid is finer than a whole °F (a CN105's 0.5 °C, 0.9 °F apart,
    or a 0.5 °F grid) gets half-°F targets, never finer, when Home Assistant shows its setpoint
    to half a °F or finer (``precision``; 0.0 for unknown). Any other head (whole °F, 1 °C, a
    grid that can't be read, or a setpoint shown to whole °F, Home Assistant's default in a °F
    system) keeps ``profile_step``, the system's, as does every room in a °C system.
    """
    if _half_degree_room(system_unit, native_step, native_unit, precision):
        return HALF_STEP_F
    return profile_step


@dataclass(frozen=True, slots=True)
class Grid:
    """What one head accepts, read off its live entity (#10).

    ``native``: the head's unrounded native (min, max, unit), None if unknown. ``shown_band``:
    the min and max its state shows, in the system unit (None for no state, an edge of None
    for one it lacks), read only when ``native`` is unknown. ``native_step`` and
    ``native_unit``: its setpoint step and unit (0.0 and None when it has none readable).
    ``precision``: what Home Assistant shows its setpoint to, in the system unit (0.0 unknown).
    ``system_unit``, ``clamp_min`` and ``clamp_max``: MXZ's. ``target_step``: the room's
    target step (:func:`room_step`).
    """

    system_unit: str
    target_step: float
    clamp_min: float
    clamp_max: float
    native: tuple[float, float, str] | None = None
    shown_band: tuple[float | None, float | None] | None = None
    native_step: float = 0.0
    native_unit: str | None = None
    precision: float = 0.0

    @classmethod
    def of_room(
        cls,
        *,
        system_unit: str,
        profile_step: float,
        clamp_min: float,
        clamp_max: float,
        native: tuple[float, float, str] | None = None,
        shown_band: tuple[float | None, float | None] | None = None,
        native_step: float = 0.0,
        native_unit: str | None = None,
        precision: float = 0.0,
    ) -> Grid:
        """A room's grid: the system's ``profile_step`` turned into the room's target step for
        this head's native grid (:func:`room_step`), with everything else as given."""
        return cls(
            system_unit=system_unit,
            target_step=room_step(system_unit, profile_step, native_step, native_unit, precision),
            clamp_min=clamp_min,
            clamp_max=clamp_max,
            native=native,
            shown_band=shown_band,
            native_step=native_step,
            native_unit=native_unit,
            precision=precision,
        )

    def safe_band(self) -> tuple[float, float] | None:
        """The head's operating band as system-unit edges it will ACCEPT.

        Convert the head's native limits into the system unit and snap the ceiling DOWN / the
        floor UP to our step, so every edge round-trips back through HA's unit conversion
        still inside the native band (78.8 °F -> 78 °F, which converts to 25.56 °C <= the
        26.0 °C native max). For a head already native to the system unit this is a no-op on
        whole values. Falls back to the display-rounded band the state shows when the native
        one isn't known (keeps the common same-unit case correct).
        """
        temp_unit = self.system_unit
        native = self.native
        lo: float | None
        hi: float | None
        if native is not None:
            nmin, nmax, nunit = native
            lo = convert(nmin, nunit, temp_unit)
            hi = convert(nmax, nunit, temp_unit)
        else:
            if self.shown_band is None:
                return None
            lo, hi = self.shown_band
            if lo is None or hi is None:
                return None
        step = self.target_step or 1.0
        # +/-1e-9 absorbs float noise so an exact 26.0/0.5 doesn't fall a step.
        safe_low = math.ceil(lo / step - 1e-9) * step
        safe_high = math.floor(hi / step + 1e-9) * step
        if native is not None and nunit != temp_unit:
            # Verify each snapped edge round-trips through the SAME conversion HA's validator
            # performs: the noise epsilon can promote an edge a float-ulp past the true native
            # limit (a 78.8 °F native max in a °C system snaps to 26.0 °C, which converts back
            # to 78.800…01). One extra step inward always clears a 1-ulp overshoot.
            if convert(safe_high, temp_unit, nunit) > nmax:
                safe_high -= step
            if convert(safe_low, temp_unit, nunit) < nmin:
                safe_low += step
        if safe_low > safe_high:
            return None  # degenerate band (narrower than a step) -> don't clamp
        return (safe_low, safe_high)

    def clamp(self, low: float, high: float) -> tuple[float, float]:
        """Clamp (low, high) into the head's accept-able band; pass through if unknown."""
        band = self.safe_band()
        if band is None:
            return (low, high)
        safe_low, safe_high = band
        return (
            min(max(low, safe_low), safe_high),
            min(max(high, safe_low), safe_high),
        )

    def target_bounds(self) -> tuple[float, float]:
        """UI setpoint bounds for a zone: [clamp_min, clamp_max] narrowed to the head's own
        accept-able band, so the number/thermostat facade never offers a target the head
        would reject (#10). If the head band is unknown or disjoint from the clamp band, fall
        back to the plain clamp band.

        Each edge is then the outermost target inside the clamp band that leaves the head
        showing that target once it is sent held into the band above (:meth:`holdable`), so
        every setpoint the head holds there has a target. On a CN105 whose native band runs from 17.0 °C to 26.0 °C,
        the band it accepts on half °F is 63.0 to 78.5: 63.0 latches 17.0 °C, shown 62.5, so the
        bottom target is 62.5 (sent as 63.0), and 78.5 latches 26.0 °C, shown 79.0, so the top
        target is 79.0 (sent as 78.5). A shown value past the clamp band has no target: with a
        highest setpoint of 78.5 the top target is 78.0 (25.5 °C). On any other head an edge on
        the room's step stays where it is.
        """
        lo, hi = float(self.clamp_min), float(self.clamp_max)
        band = self.safe_band()
        if band is not None:
            safe_low, safe_high = band
            if max(lo, safe_low) <= min(hi, safe_high):
                lo, hi = max(lo, safe_low), min(hi, safe_high)
        step = self.target_step or 1.0
        first = math.ceil(self.clamp_min / step - 1e-9)
        last = math.floor(self.clamp_max / step + 1e-9)

        def held(target: float) -> bool:
            return self.holdable(min(max(target, lo), hi)) == target

        held_low = next((k * step for k in range(first, last + 1) if held(k * step)), None)
        held_high = next((k * step for k in range(last, first - 1, -1) if held(k * step)), None)
        if held_low is None or held_high is None:
            return (lo, hi)
        return (held_low, held_high)

    def eco_target(self, value: float, mode: str) -> float:
        """The Away setpoint for a stop at ``value``: on the room's step, and held by the head
        at or beyond ``value`` in the direction of travel.

        The room's step is what the head's setpoint is shown to, so :meth:`already_at` sees the
        setpoint settle, as it does a comfort target. A native step between two room steps
        would not: on a 0.5 °C head shown in whole °F, 63.5 °F holds 17.5 °C, shown as 64,
        which reads as 18.0 °C. So the head is sent the room step nearest the first native step
        at or past the stop, and the next one out while the head would hold that short of the
        stop. A stop of 63 °F there is 64, held as 18.0 °C (64.4 °F); 63 would be held as
        17.0 °C (62.6 °F). On a whole-degree head in a °C home a stop of 17.25 is 18, the
        native step itself, rather than 17.5 left to the head's rounding.
        """
        unit = self.native_unit
        if unit is None or not self.readable():
            return outward(value, mode, self.target_step or 1.0)
        sign = -1 if mode == MODE_COOL else 1
        step = self.target_step or 1.0
        native = outward(convert(value, self.system_unit, unit), mode, self.native_step)
        setpoint = snap_to_step(convert(native, unit, self.system_unit), step)
        # Each step outward moves the held setpoint outward too, so this ends within a native
        # step. The 1e-9 allows for conversion noise on an exact step, as in outward().
        while sign * (self._held(setpoint, unit) - native) < -1e-9:
            setpoint += sign * step
        return setpoint

    def _held(self, desired: float, unit: str) -> float:
        """The setpoint in its native ``unit`` that the head holds when sent ``desired``: onto
        its own grid half up, as the CN105 firmware rounds (round() is half to even)."""
        step = self.native_step
        return math.floor(convert(desired, self.system_unit, unit) / step + 0.5) * step

    def holdable(self, value: float) -> float:
        """The room target nearest ``value`` that this head holds: what it shows once sent it.

        A head that takes half-°F targets in a °F system (:func:`room_step`) holds only
        its own native steps, and rounds a setpoint onto them half up (as :meth:`already_at`
        reads it). So ``value`` goes to the native unit, onto the native step, and back onto
        the room's half-°F step, as the head shows it: on a CN105 a target of 65 °F latches
        18.5 °C and shows 65.5, and 63 latches 17.0 °C and shows 62.5. Sending the result
        leaves the head where sending ``value`` would. Any other head's target is ``value``
        on the room's step (half up), which leaves a target already on it as it is.
        """
        step, unit = self.native_step, self.native_unit
        if unit is not None and _half_degree_room(self.system_unit, step, unit, self.precision):
            value = convert(
                snap_to_step(convert(value, self.system_unit, unit), step), unit, self.system_unit,
            )
        return snap_to_step(value, self.target_step)

    def room_target(self, value: float) -> float:
        """The target a room takes when ``value`` is set, restored or adopted: inside
        :meth:`target_bounds`, on a setpoint the head holds (:meth:`holdable`)."""
        lo, hi = self.target_bounds()
        return self.holdable(min(max(value, lo), hi))

    def _setpoint_targets(self) -> tuple[float, ...]:
        """The room's target for each setpoint this head holds inside :meth:`target_bounds`,
        lowest first.

        Every value on the room's step is read as a request for it is (:meth:`room_target`),
        and the targets that gives are grouped by the setpoint the head holds for each (onto
        its own grid, half up). A setpoint held for one target has that target. A head that
        holds fewer setpoints than its room offers targets holds some of them for two: whole
        °C in a °C system holds 21 for 20.5 and 21.0, and on whole °F it holds 21 °C
        (69.8 °F) for 69 and 70. Such a setpoint's target is the one nearest it, 21.0 and 70,
        the higher on a tie. A head whose grid can't be read holds what it is sent as far as
        MXZ knows, so every step is a target.
        """
        lo, hi = self.target_bounds()
        step = self.target_step or 1.0
        # +/-1e-9 absorbs float noise so a bound on a step is not read as just past it.
        first, last = math.ceil(lo / step - 1e-9), math.floor(hi / step + 1e-9)
        targets = [self.room_target(k * step) for k in range(first, last + 1)]
        unit = self.native_unit
        if unit is None or not self.readable():
            return tuple(targets)

        def held(target: float) -> float:
            return self._held(target, unit)

        def nearest(setpoint: float, group: Iterator[float]) -> float:
            shown = convert(setpoint, unit, self.system_unit)
            return min(reversed(tuple(group)), key=lambda target: abs(target - shown))

        return tuple(nearest(setpoint, group) for setpoint, group in groupby(targets, key=held))

    def targets_beyond(self, value: float, *, up: bool) -> Iterator[float]:
        """Each room target this head holds past ``value``, nearest first: above it for ``up``,
        else below it, as far as :meth:`target_bounds`.

        One target for each setpoint the head holds (:meth:`_setpoint_targets`), each of them a
        target a request for that value keeps. On a CN105 shown to half a °F, 69.5 below 70.0
        is held at 21.0 °C, shown 70.0, which is not below 70.0; 69.0 is held at 20.5 °C, so
        69.0 comes first, then 68.0 (20.0 °C). On a head that holds whole °C in a °C system,
        above 20.0 come 21.0 and 22.0, not 20.5, which the head holds at 21. Where the head
        holds a setpoint of its own for every step the room offers (0.5 °C steps in a °C
        system, °F steps in a °F system, a CN105 on whole °F) these are the room's own steps. A
        ``value`` between two of them, which a request for a value can leave a room on, has
        the one either side of it: above 20.5 is 21.0, though the head holds 21 for both. A
        ``value`` outside the bounds comes back to the end it is past; nothing lies past
        either end.
        """
        targets = self._setpoint_targets()
        # 1e-9 absorbs float noise so a value on a target is not read as just short of it.
        for target in targets if up else reversed(targets):
            if (target - value if up else value - target) > 1e-9:
                yield target

    def readable(self) -> bool:
        """Whether this head's setpoint grid can be read: a step, in °C or °F. Before its
        integration loads, or on a head that reports no step, it can't."""
        return _readable(self.native_step, self.native_unit)

    def restored_target(self, value: float) -> float:
        """The target a stored ``value`` comes back as at a start: :meth:`room_target`, as a
        set does, when the head's grid can be read.

        When it can't (the head's integration hasn't loaded yet, or the head reports no step)
        there is no step to snap to, so ``value`` stays as stored, held to
        :meth:`target_bounds`. Snapping it to whole °F would move a half degree a CN105 holds:
        65.5 (18.5 °C) would become 66 and the head would be sent 19.0 °C. A target set before
        the head loads still goes on the whole-°F step (:meth:`room_target`). The room's target
        number snaps a target kept this way once the head's grid can be read.
        """
        if self.readable():
            return self.room_target(value)
        lo, hi = self.target_bounds()
        return min(max(value, lo), hi)

    def already_at(self, reported: float | None, desired: float) -> bool:
        """True if sending ``desired`` would leave the head's setpoint unchanged.

        A head can only hold setpoints on its own native grid. A °C-native 0.5 °C head
        (ESPHome CN105) in a °F system latches 18.0 °C for a commanded 64 °F (17.78 °C) and
        reports it back as 64.4 °F, displayed 64.5 °F. That is the closest it can get to
        64 °F, so comparing whole °F never matches and every cycle re-sends a value that
        changes nothing.

        So compare on the head's grid: convert ``desired`` to the native unit and snap it to
        the native step (the value the head will latch); the head already holds it when
        ``reported`` converts back to within half a native step. The reported value's display
        rounding (at most 0.14 °C at 0.5 °F precision) and the raw commanded value the head
        publishes just before its echo (at most 0.22 °C from the grid for a whole °F) both
        stay inside that half step; a head one native step off does not. With no known native
        unit/step, fall back to half our own step.

        Known limits: this assumes the head rounds to the nearest step, as the CN105 does; a
        head that truncated to its grid would still re-send. It also assumes the entity
        displays at 0.5 °F or finer; at whole-°F display precision a one-step move on a
        0.5 °C head can read as already there (the old whole-°F check had the same blind
        spot).
        """
        if reported is None:
            return False
        step, unit = self.native_step, self.native_unit
        if step <= 0 or unit not in (UNIT_C, UNIT_F):
            return abs(reported - desired) < self.target_step / 2
        held = convert(reported, self.system_unit, unit)
        return abs(held - self._held(desired, unit)) < step / 2

    def target_for_setpoint(self, shown: float) -> float:
        """The target on our step that leaves this head where a person put it.

        18.5 °C on a CN105 reads 65.5 °F here, whose nearest whole °F is 66, and 66 °F would
        move the head on to 19 °C. So the nearest target the head would hold ``shown`` for, a
        step either side if need be; with none, the nearest.
        """
        step = self.target_step or 1.0
        nearest = snap_to_step(shown, step)
        return next(
            (
                target for target in (nearest, nearest - step, nearest + step)
                if self.already_at(shown, target)
            ),
            nearest,
        )


class Call(NamedTuple):
    """One climate service call to a head: the service and its data (no entity id)."""

    service: str
    data: dict[str, Any]


def _mode_and_setpoints(
    act: str, mode: str | None, setpoints: dict[str, float], *, combined: bool
) -> tuple[Call, ...]:
    """Cool/heat and its setpoint(s) the way this head will honor them.

    An ESPHome head (the CN105) applies the hvac_mode HA passes along inside set_temperature,
    so it gets one combined call. Other integrations may drop it: Kumo Cloud heads through
    comfort_HA parked in fan_only never woke. So a mode change on those goes first as its own
    set_hvac_mode, then set_temperature carries only the setpoint(s). A failed mode call
    raises before the setpoint write and the next compute retries. ``combined`` is a head
    that takes the one call (ESPHome, or one with no registry entry, which can't be
    identified); a head already in the mode always does.
    """
    if mode == act or combined:
        return (Call("set_temperature", {"hvac_mode": act, **setpoints}),)
    return (Call("set_hvac_mode", {"hvac_mode": act}), Call("set_temperature", setpoints))


def local_calls(
    act: str,
    low: float,
    high: float,
    *,
    mode: str | None,
    attributes: Mapping[str, Any] | None,
    grid: Grid,
    combined: bool,
) -> tuple[Call, ...]:
    """The calls a local head is sent for ``act`` with setpoints (``low``, ``high``), in order.

    ``mode`` and ``attributes`` are what the head shows (None for no state). None at all when
    the head already shows the command on its own grid.

    Heat and cool are clamped, edge by edge, to what THIS head will actually accept: the
    global clamp band can exceed an individual head's, and HA validates set_temperature by
    converting our (system-unit) value into the head's NATIVE unit and range-checking there,
    so a °C-native head whose native max is 26.0 °C rejects 79 °F (26.11 °C) even though it
    REPORTS max_temp = 79 °F (78.8 rounded up). Clamping in the head's native band (rounded
    toward the safe interior) keeps a head-exceeding target from erroring every cycle /
    degrading the zone (#10). A head without a setpoint range (single-setpoint, common on MXZ
    indoor units) rejects target_temp_low/high, so it gets the one setpoint it accepts (#6):
    the clamped room target, the high edge in cool and the low edge in heat. fan_only and off
    are a set_hvac_mode alone: some integrations refuse a setpoint while a head is off or in
    fan_only, drop it, or turn the head on. A parked ESPHome head's setpoint is its own call,
    sent once the head shows off (:func:`parked_setpoint_call`).
    """
    if act in (MODE_COOL, MODE_HEAT):
        low, high = grid.clamp(low, high)
        features = int(attributes.get("supported_features") or 0) if attributes is not None else 0
        if not features & _RANGE:
            setpoint = high if act == MODE_COOL else low
            cur = as_float(attributes.get("temperature")) if attributes is not None else None
            if mode == act and grid.already_at(cur, setpoint):
                return ()
            return _mode_and_setpoints(act, mode, {"temperature": setpoint}, combined=combined)
        cur_low = as_float(attributes.get("target_temp_low")) if attributes is not None else None
        cur_high = as_float(attributes.get("target_temp_high")) if attributes is not None else None
        if mode == act and grid.already_at(cur_low, low) and grid.already_at(cur_high, high):
            return ()
        return _mode_and_setpoints(
            act, mode, {"target_temp_low": low, "target_temp_high": high}, combined=combined,
        )
    if mode == act:
        return ()
    return (Call("set_hvac_mode", {"hvac_mode": act}),)


def single_setpoint(attributes: Mapping[str, Any] | None) -> bool:
    """Whether a head showing ``attributes`` (None for no state) takes one setpoint:
    TARGET_TEMPERATURE without TARGET_TEMPERATURE_RANGE. The line both a parked setpoint
    (:func:`takes_parked_setpoint`) and leaving a head on at target (``leave_alone``) draw."""
    if attributes is None:
        return False
    features = int(attributes.get("supported_features") or 0)
    return bool(features & _TARGET_TEMP) and not features & _RANGE


def takes_parked_setpoint(mode: str | None, attributes: Mapping[str, Any] | None) -> bool:
    """Whether a head showing ``mode`` and ``attributes`` (None for no state) is one a parked
    setpoint is for: off, with one setpoint (:func:`single_setpoint`) and a numeric
    ``temperature``."""
    if mode != MODE_OFF or attributes is None or not single_setpoint(attributes):
        return False
    return as_float(attributes.get("temperature")) is not None


def parked_setpoint(
    target: float,
    *,
    mode: str | None,
    attributes: Mapping[str, Any] | None,
    grid: Grid,
) -> float | None:
    """The setpoint a head parked off is to show for ``target``; None when it can't take one.

    ``mode`` and ``attributes`` are what the head shows (None for no state). Only a head that
    takes a parked setpoint (:func:`takes_parked_setpoint`) has one: ``target`` held to the band
    the head accepts, as a running head's is, whether or not the head shows it already.
    """
    if attributes is None or not takes_parked_setpoint(mode, attributes):
        return None
    setpoint, _ = grid.clamp(target, target)
    return setpoint


def parked_setpoint_call(
    target: float,
    *,
    mode: str | None,
    attributes: Mapping[str, Any] | None,
    grid: Grid,
) -> Call | None:
    """The call that has a head parked off show ``target``; None when it needs none or can't take one.

    The setpoint is :func:`parked_setpoint`'s, and nothing is sent once the head holds it on its
    own grid. The call is a bare ``set_temperature`` with no ``hvac_mode``, so the head stays
    off (Discussion #166: a CN105 through ESPHome took it, stayed off and woke at the wall
    showing it).
    """
    setpoint = parked_setpoint(target, mode=mode, attributes=attributes, grid=grid)
    if attributes is None or setpoint is None:
        return None
    if grid.already_at(as_float(attributes.get("temperature")), setpoint):
        return None
    return Call("set_temperature", {"temperature": setpoint})
