"""Per-zone setpoint target numbers (replaces input_number.hvac_*_target)."""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from homeassistant.components.number import NumberMode, RestoreNumber
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import MXZCoordinator, Zone
from .entity import MXZEntity
from .logic import RangeError, resolve_range, shift_range
from .units import offset_in_unit, snap_to_step, target_in_unit

if TYPE_CHECKING:
    from homeassistant.core import State


def range_error(coordinator: MXZCoordinator, zone: Zone, err: RangeError) -> ServiceValidationError:
    """A refused dual-setpoint write as a translated ServiceValidationError."""
    lo, hi = coordinator.heads.grid.target_bounds(zone.climate_id)
    unit = coordinator.temp_unit
    return ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key=err.reason,
        translation_placeholders={
            "zone": zone.name,
            "min": f"{lo:g}{unit}",
            "max": f"{hi:g}{unit}",
            "gap": f"{coordinator.dual_min_gap:g}{unit}",
        },
    )


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up one target number and one drift number per zone.

    A dual-setpoint room also gets its heat-to and cool-to numbers, added
    after every target (entities without update_before_add are added in list
    order), so a range seeded from the target reads the restored target. A
    room switched to a dual setpoint later gets them through
    ``coordinator.add_range_numbers``, without a reload.
    """
    coordinator: MXZCoordinator = entry.runtime_data
    entities: list[RestoreNumber] = [
        MXZRangeTargetNumber(coordinator, zone) for zone in coordinator.zones
    ]
    entities.extend(
        MXZDriftNumber(coordinator, zone) for zone in coordinator.zones
    )
    entities.extend(
        MXZRangeNumber(coordinator, zone, low)
        for zone in coordinator.zones if zone.dual
        for low in (True, False)
    )
    async_add_entities(entities)

    @callback
    def add_range_numbers(zone: Zone) -> None:
        async_add_entities(MXZRangeNumber(coordinator, zone, low) for low in (True, False))

    coordinator.add_range_numbers = add_range_numbers


class MXZTargetNumber(MXZEntity, RestoreNumber):
    """A restorable comfort-target setpoint, bounded to the firmware band."""

    _attr_mode = NumberMode.BOX
    _attr_icon = "mdi:thermostat"

    def __init__(self, coordinator: MXZCoordinator, zone: Zone) -> None:
        super().__init__(coordinator, f"{zone.slug}_target")
        self._zone = zone
        # Every zone uses the generic translated name with its own name
        # substituted in ("Bedroom target").
        self._attr_translation_key = "zone_target"
        self._attr_translation_placeholders = {"zone": zone.name}
        # Track the HA system temperature unit. Match the climate tile: bound the
        # target to the firmware operating band [clamp_min, clamp_max].
        self._attr_native_unit_of_measurement = coordinator.temp_unit
        lo, hi = coordinator.heads.grid.target_bounds(zone.climate_id)
        self._attr_native_value = min(max(coordinator.target_default, lo), hi)

    # [clamp_min, clamp_max] narrowed to what THIS head will actually accept
    # (its native operating band), so a rejectable target can't be entered from
    # the UI / HomeKit / voice in the first place (#10). LIVE properties, not
    # frozen at init: a head whose integration loads after ours would otherwise
    # keep the wide fallback bounds until a reload. Validation reads these at
    # set-time, so it is always against the head's real band; the UI slider
    # refreshes its cached bounds on the entity's next state write.
    @property
    def native_min_value(self) -> float:
        return self.coordinator.heads.grid.target_bounds(self._zone.climate_id)[0]

    @property
    def native_max_value(self) -> float:
        return self.coordinator.heads.grid.target_bounds(self._zone.climate_id)[1]

    # The room's step follows what its head holds (grid.room_step: half °F for a head on a
    # finer grid in a °F system, else the unit's whole °F or 0.5 °C), LIVE like the bounds.
    @property
    def native_step(self) -> float:
        return self.coordinator.heads.grid.step(self._zone.climate_id)

    # A target restored while its head's grid couldn't be read, kept as stored
    # (Grid.restored_target) until the grid can be read and it is snapped (_sync).
    _kept_as_stored = False

    async def async_added_to_hass(self) -> None:
        """Restore the last setpoint and seed the coordinator's zone.

        On a FRESH install (nothing to restore) the target seeds from the
        head's current setpoint instead of a hard default, so enabling the
        coordinator never plans against a temperature nobody chose (#6 —
        a 70 °F default vs a 66 °F room planned heat in July).

        A room just switched back from a dual setpoint takes the options
        flow's handoff instead: the range's snapped midpoint.

        The room state store resumed the target at the start unless this
        number's restore record is newer (``MXZCoordinator.store_resumes``).
        Where the target came from resumed with it; a newer restore record with
        another target leaves that unknown.

        A rename's re-add keeps the target it holds (see ``_readded``).

        Whatever it starts from, a target lands on a setpoint the room's head holds
        (``Grid.room_target``), as a target set here does. A restored one, from the store or
        this number's record, does once the head's grid can be read; before the head's
        integration loads it stays as it was (``Grid.restored_target``), and it is snapped
        when the grid can be read: here if the head loaded after the store resumed it, else
        on the first update after it loads (``_sync``).
        """
        await super().async_added_to_hass()
        self.async_on_remove(self.coordinator.async_add_listener(self._sync))
        if self._readded:
            return
        grid = self.coordinator.heads.grid
        cid = self._zone.climate_id
        from_save = True  # the store's target or this number's restore record
        last_state = await self.async_get_last_state()
        last = (
            None if self._restored_state_is_stale(last_state)
            else await self.async_get_last_number_data()
        )
        saved = None if last is None else last.native_value
        recorded_at = self._recorded_at(last_state) if saved is not None else None
        if (handoff := self._zone.handoff) is not None and "target" in handoff:
            self._attr_native_value = grid.room_target(cid, handoff["target"])
            from_save = False
        elif self.coordinator.store_resumes("target", self._zone.slug, recorded_at):
            # The store's target, as a restored one lands: the head may have loaded since the
            # store resumed it, kept as stored then because its grid couldn't be read.
            self._attr_native_value = grid.restored_target(cid, cast("float", self._zone.target))
        elif last is not None and saved is not None:
            # Clamp the restored value into the current bounds: a pre-narrowing
            # install can hand back a target the head would reject (a restored
            # 79 °F on a 26.0 °C-native head, #10), and it would otherwise sit
            # in zone.target steering the plan until the user touches the
            # slider. It lands on a setpoint the head holds, so a half degree
            # restored onto a head that now holds whole °F snaps half up.
            # Best-effort — if the head's integration hasn't loaded yet the bounds
            # are still the wide clamp band and the value isn't snapped (there is no
            # grid to snap it to), and the apply-time head-band clamp in
            # LocalDriver._async_apply backstops whatever gets through.
            # A value saved in the other unit is converted first; the save holds
            # the unit it was in, so this happens once per °F/°C switch.
            self.coordinator.note_saved_unit(last.native_unit_of_measurement)
            restored = target_in_unit(
                saved, last.native_unit_of_measurement,
                self.coordinator.temp_unit, grid.step(cid),
            )
            self._attr_native_value = grid.restored_target(cid, restored)
            if self._attr_native_value != self._zone.target:
                # Another target than the store's (a release that keeps no source
                # ran since): the source the store resumed isn't this target's.
                self.coordinator.restore_target_source(self._zone, None, None)
        elif (seed := self._head_setpoint()) is not None:
            self._attr_native_value = seed
            from_save = False
        else:
            from_save = False
        self._zone.target = cast("float", self._attr_native_value)
        self._kept_as_stored = from_save and not self._zone.dual and not grid.readable(cid)

    @callback
    def _sync(self) -> None:
        """After each update: snap a target kept as stored at the start once its head's grid
        can be read, and redraw when the value or step this number shows has changed.

        The snap is the one a set makes (``Grid.room_target``). It leaves the head where it
        is: a target and the setpoint it snaps to latch the same native setpoint, so a stored
        65 on a CN105, held at 18.5 °C, becomes 65.5. The step changes when a head that loads
        after MXZ turns out to hold half °F; the redraw also shows the bounds as they are then.
        """
        if self._kept_as_stored and self.coordinator.heads.grid.readable(self._zone.climate_id):
            self._kept_as_stored = False
            value = self.coordinator.heads.grid.room_target(
                self._zone.climate_id, cast("float", self._attr_native_value),
            )
            if not self._zone.dual and value != self._attr_native_value:
                self._attr_native_value = self._zone.target = value
                self.hass.async_create_task(self.coordinator.async_request_refresh())
        current = self.hass.states.get(self.entity_id)
        if (
            current is None
            or current.state != str(self.state)
            or current.attributes.get("step") != self.step
        ):
            self.async_write_ha_state()

    def _head_setpoint(self) -> float | None:
        """The head's current setpoint, on the room's step, as the room's target
        (``Grid.room_target``)."""
        state = self.hass.states.get(self._zone.climate_id)
        if state is None:
            return None
        attrs = state.attributes
        raw = attrs.get("temperature")
        if raw is None and attrs.get("target_temp_low") is not None:
            try:
                raw = (
                    float(attrs["target_temp_low"])
                    + float(attrs.get("target_temp_high", attrs["target_temp_low"]))
                ) / 2
            except (TypeError, ValueError):
                raw = None
        try:
            value = float(raw)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return None
        grid = self.coordinator.heads.grid
        step = grid.step(self._zone.climate_id)
        value = round(value / step) * step
        return grid.room_target(self._zone.climate_id, value)

    async def async_set_native_value(self, value: float) -> None:
        """User changed the target -> store it on a setpoint the head holds
        (``Grid.room_target``: a CN105 shows 65.5 for 65 °F, so the room's target is 65.5),
        the coordinator resets the latch and records the write, persist, recompute."""
        value = self.coordinator.heads.grid.room_target(self._zone.climate_id, value)
        self._attr_native_value = value
        self.coordinator.set_zone_target(self._zone, value)
        self.async_write_ha_state()
        await self.coordinator.async_user_changed()


class MXZDriftNumber(MXZEntity, RestoreNumber):
    """A room's re-engage drift band — per-room, automatable (#18).

    How far this room may wander past its target before conditioning resumes.
    Defaults to the global drift; write it from automations to widen an empty
    room's tolerance (presence tiers) and tighten it on arrival — tightening
    re-engages on the next compute. The zone's demand vote respects this band
    too, so a wide-tolerance room never steers the shared compressor inside
    its own comfort window. The room's follow-global button hands the band
    back. CONFIG category: on the device page and writable by automations, out
    of auto-populated dashboards and voice.
    """

    _attr_mode = NumberMode.BOX
    _attr_icon = "mdi:arrow-expand-vertical"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: MXZCoordinator, zone: Zone) -> None:
        super().__init__(coordinator, f"{zone.slug}_drift")
        self._zone = zone
        self._last_published_state: tuple[float, bool, float, float] | None = None
        self._attr_translation_key = "zone_drift"
        self._attr_translation_placeholders = {"zone": zone.name}
        self._attr_native_unit_of_measurement = coordinator.temp_unit
        lo, hi = coordinator._profile["engage_bounds"]
        self._attr_native_min_value = lo
        self._attr_native_max_value = hi
        # Same grain as the global drift's options selector, so any value the
        # global can hold can be copied into a room verbatim.
        self._attr_native_step = lo / 2

    # LIVE, not a frozen _attr: an untouched room (zone.drift is None) must
    # DISPLAY the global drift it actually follows — including a new global
    # after an options change — not the value seeded at construction.
    @property
    def native_value(self) -> float:
        return self.coordinator.zone_drift(self._zone)

    # ``override`` is persisted alongside the state so restore can tell a room
    # the user set apart from one merely displaying the global (RestoreNumber
    # saves the displayed value either way). ``drift_heat`` / ``drift_cool``
    # are read-only: the drift in use per side, which differs from the value
    # whenever uneven drift is set. Restore never reads them.
    @property
    def extra_state_attributes(self) -> dict[str, bool | float]:
        heat, cool = self.coordinator.zone_drift_sides(self._zone)
        return {
            "override": self._zone.drift is not None,
            "drift_heat": heat,
            "drift_cool": cool,
        }

    async def async_added_to_hass(self) -> None:
        """Restore the last per-room drift; absent/stale/not set -> the global.

        The room state store resumed it at the start unless this number's
        restore record is newer (``MXZCoordinator.store_resumes``).

        Only a state marked ``override`` restores: an untouched room's saved
        state is just yesterday's global, and writing it back would freeze the
        room on a copy. A restored value is clamped into the profile bounds
        (hand-edited or pre-upgrade values bypass the UI). A band saved in the
        other unit is a difference, so it only scales (2 °F is 1.125 °C on this
        number's step). zone.drift stays None otherwise, so the room follows the
        GLOBAL drift live. A rename's re-add keeps the room's drift as it is (see
        ``_readded``).
        """
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if not self._readded and not self.coordinator.store_resumes(
            "drift", self._zone.slug, self._recorded_at(last_state)
        ):
            self._zone.drift = await self._async_restored_drift(last_state)
        self._last_published_state = self._state_signature()
        self.async_on_remove(self.coordinator.async_add_listener(self._sync))

    async def _async_restored_drift(self, last_state: State | None) -> float | None:
        """The override in ``last_state``, in this unit and bounds; None follows the global."""
        if (
            last_state is None
            or self._restored_state_is_stale(last_state)
            or not last_state.attributes.get("override")
            or (last := await self.async_get_last_number_data()) is None
            or last.native_value is None
        ):
            return None
        restored = last.native_value
        # Only a real change of unit: same unit or none stored is as it was.
        scaled = offset_in_unit(
            restored, last.native_unit_of_measurement, self.coordinator.celsius
        )
        if scaled != restored:
            restored = snap_to_step(scaled, self._attr_native_step)
        return min(max(restored, self._attr_native_min_value), self._attr_native_max_value)

    def _state_signature(self) -> tuple[float, bool, float, float]:
        """Return the displayed value, the override flag, and the sides in use."""
        return (
            self.native_value,
            self._zone.drift is not None,
            *self.coordinator.zone_drift_sides(self._zone),
        )

    @callback
    def _sync(self) -> None:
        """Redraw a FOLLOWER, whose displayed value this entity doesn't own.

        A follower shows the global drift, which moves under it: the room's
        follow-global button hands the room back to it, and an options change
        replaces it. An override's value only ever changes when this entity is
        written, and that write already publishes its own state. The sides in
        use are in the signature too, so a change to them is redrawn as well.
        """
        state = self._state_signature()
        if state == self._last_published_state:
            return
        self._last_published_state = state
        self.async_write_ha_state()

    async def async_set_native_value(self, value: float) -> None:
        """An automation (or user) set this room's drift -> recompute.

        Tightening below the room's current wander re-engages on this very
        compute — the walk-in snap-back. The engage latch is deliberately NOT
        reset: a band change redraws the coast window, it does not invalidate
        a run already headed for the (unchanged) target.
        """
        self._zone.drift = value
        self._last_published_state = self._state_signature()
        self.async_write_ha_state()
        await self.coordinator.async_user_changed()


class MXZRangeTargetNumber(MXZTargetNumber):
    """A room's target number, which moves the range while the room is opted in.

    While the room isn't opted in to a dual setpoint, it is exactly
    :class:`MXZTargetNumber`. While it is, it's kept so presence automations
    and scripts that write a room's target still work: it shows the range's
    midpoint (which can be a half step, the center the range is built
    around), and writing it moves the whole range there, keeping its width
    and sliding back inside the bounds. It restores like any target; the
    range numbers then restore and set the midpoint from the pair. Turning
    the option on or off switches this same entity in place.
    """

    @property
    def native_value(self) -> float | None:
        return self._zone.target if self._zone.dual else super().native_value

    # True while this number shows a range's midpoint, until its first redraw
    # after the room is switched back to one target.
    _showing_midpoint = False

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._showing_midpoint = self._zone.dual

    @callback
    def _sync(self) -> None:
        """Redraw the midpoint when the range moved under it, then as any target number.

        In a single-target room the target is only ever written here, so
        nothing moves under it, except when the room was just switched back
        to one target: the coordinator has set the range's snapped midpoint,
        which this number then holds and restores.
        """
        zone = self._zone
        if not zone.dual and self._showing_midpoint:
            self._attr_native_value = zone.target
        self._showing_midpoint = zone.dual
        super()._sync()

    async def async_set_native_value(self, value: float) -> None:
        """Move the range so it's centered on ``value``, keeping its width."""
        zone = self._zone
        if not zone.dual:
            await super().async_set_native_value(value)
            return
        if zone.target_low is None or zone.target_high is None:
            return  # not restored yet (never reachable once added)
        try:
            low, high = shift_range(
                width=zone.target_high - zone.target_low, center=value,
                bounds=self.coordinator.heads.grid.target_bounds(zone.climate_id),
                step=self.coordinator.heads.grid.step(zone.climate_id),
            )
        except RangeError as err:
            raise range_error(self.coordinator, zone, err) from err
        self._attr_native_value = (low + high) / 2
        self.coordinator.set_zone_range(zone, low, high)
        self.async_write_ha_state()
        await self.coordinator.async_user_changed()


class MXZRangeNumber(MXZEntity, RestoreNumber):
    """A dual-setpoint room's Heat to (``low``) or Cool to, restorable.

    The restore layer and automation handle for one edge of the range, as the
    target number is for a single target. Writes follow the range rules
    (:func:`logic.resolve_range`): snapped to the room's step, inside the
    room's bounds, at least the minimum gap apart, pushing the other edge
    when this one moves too close, and refused, never clamped, otherwise.
    """

    _attr_mode = NumberMode.BOX

    def __init__(self, coordinator: MXZCoordinator, zone: Zone, low: bool) -> None:
        super().__init__(coordinator, f"{zone.slug}_target_{'low' if low else 'high'}")
        self._zone = zone
        self._low = low
        self._attr_translation_key = "zone_heat_to" if low else "zone_cool_to"
        self._attr_translation_placeholders = {"zone": zone.name}
        self._attr_icon = "mdi:fire" if low else "mdi:snowflake"
        self._attr_native_unit_of_measurement = coordinator.temp_unit

    @property
    def native_step(self) -> float:
        return self.coordinator.heads.grid.step(self._zone.climate_id)

    @property
    def native_min_value(self) -> float:
        return self.coordinator.heads.grid.target_bounds(self._zone.climate_id)[0]

    @property
    def native_max_value(self) -> float:
        return self.coordinator.heads.grid.target_bounds(self._zone.climate_id)[1]

    @property
    def native_value(self) -> float | None:
        return self._zone.target_low if self._low else self._zone.target_high

    async def async_added_to_hass(self) -> None:
        """Restore this edge; the second edge to restore settles the pair.

        A room just switched on takes the options flow's handoff (the range
        seeded around its target). Otherwise a restore that isn't stale is
        offered as it was saved, unless the room state store resumed a newer
        pair (``MXZCoordinator.store_resumes``); with neither, the pair is
        seeded around the target at the minimum gap. The coordinator then re-checks the pair
        against the current bounds (``finish_range_restore``). A number added
        when the room is switched on in place finds the range already seeded
        and restores nothing. Nor does a rename's re-add: its range is set.
        """
        await super().async_added_to_hass()
        zone = self._zone
        if zone.target_low is None or zone.target_high is None:
            restored: float | None = None
            last_state = await self.async_get_last_state()
            if (
                not self._restored_state_is_stale(last_state)
                and (last := await self.async_get_last_number_data())
                and last.native_value is not None
                and not self.coordinator.store_resumes(
                    "range", zone.slug, self._recorded_at(last_state)
                )
            ):
                self.coordinator.note_saved_unit(last.native_unit_of_measurement)
                restored = target_in_unit(
                    float(last.native_value), last.native_unit_of_measurement,
                    self.coordinator.temp_unit, self.coordinator.heads.grid.step(zone.climate_id),
                )
            self.coordinator.offer_range_restore(zone, self._low, restored)
        self.async_on_remove(self.coordinator.async_add_listener(self._sync))

    @callback
    def _sync(self) -> None:
        """Redraw when the range moved under this edge (a push, a shift, a restore).

        Not once the room is switched back to one target: this number is
        then being removed, and has no edge to show.
        """
        if not self._zone.dual:
            return
        current = self.hass.states.get(self.entity_id)
        if current is None or current.state != str(self.state):
            self.async_write_ha_state()

    async def async_set_native_value(self, value: float) -> None:
        """Write this edge -> validate the resulting pair, store it, recompute."""
        zone = self._zone
        low, high = zone.target_low, zone.target_high
        if low is None or high is None:
            return  # not restored yet (never reachable once added)
        try:
            new = resolve_range(
                low=low, high=high,
                new_low=value if self._low else low,
                new_high=high if self._low else value,
                gap=self.coordinator.dual_min_gap,
                bounds=self.coordinator.heads.grid.target_bounds(zone.climate_id),
                step=self.coordinator.heads.grid.step(zone.climate_id),
            )
        except RangeError as err:
            raise range_error(self.coordinator, zone, err) from err
        self.coordinator.set_zone_range(zone, *new)
        self.async_write_ha_state()
        await self.coordinator.async_user_changed()
