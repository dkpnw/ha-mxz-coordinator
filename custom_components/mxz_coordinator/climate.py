"""Native single-target room thermostats (HomeKit/Google-facing facade).

Each room (primary, secondary) is exposed as a single-setpoint thermostat that
HomeKit/Google render as a clean Tesla/Nest-style "Auto" tile: one number, the
system picks heat vs cool. These entities own NO state of their own. They READ the
coordinator's plan/targets for display and WRITE by handing the coordinator one request
for the room (``MXZCoordinator.async_request_room``), whatever the call carries: a mode,
a target, or both together. The room's ``number.*_target`` and ``switch.*_enable``
entities hand it the same kind of request and show the same room, so the thermostat
never calls them and works with either one disabled. The coordinator stays the sole
writer to the real heads.

Optional vane ``select`` entities are mirrored as swing modes so the native tile
keeps vane control, removing the need for the proxy entirely.

An optional per-zone "airflow" (``stage``) sensor keeps the tile's fan display
HONEST while the coordinator has handed the fan back to the firmware's own
``auto`` ramp: the head then reports the token ``auto`` and the last real speed
freezes, so nobody upstream (a HomeKit slider especially) knows the physical
airflow. When such a sensor is wired, the tile mirrors the firmware's decoded
actual blower stage as the matching settable rung — display ONLY; it never
changes what the coordinator commands or what the latch machinery reads.

Every room's thermostat is a :class:`MXZRangeRoomClimate`. While its room is
opted in to a dual setpoint (Configure, Rooms, the room, Dual setpoint), it
offers the range in place of the single target, ``target_temp_low`` as its
Heat to and ``target_temp_high`` as its Cool to, still in ``heat_cool``,
still with MXZ choosing the direction. While it isn't, every override hands
straight back to :class:`MXZRoomClimate`, so the room is exactly as it was.
The same entity switches in place, so it never goes unavailable on the way.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any, ClassVar

import voluptuous as vol
from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE
from homeassistant.core import Event, HomeAssistant, State, callback
from homeassistant.helpers.entity_platform import (
    AddEntitiesCallback,
    async_get_current_platform,
)
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .capabilities import head_fan_modes
from .climate_attrs import (
    ATTR_HVAC_MODE,
    ATTR_TARGET_TEMP_HIGH,
    ATTR_TARGET_TEMP_LOW,
)
from .const import (
    ATTR_DIRECTION,
    FAN_AUTO,
    MODE_COOL,
    MODE_HEAT,
    SERVICE_STEP_TARGET,
    STAGE_TO_FAN,
    UNAVAILABLE_STATES,
)
from .coordinator import MXZCoordinator, Zone
from .entity import MXZEntity
from .room_request import RoomRequest, Step

# What a head is doing, from its mode, when it reports no hvac_action itself. Only the modes that
# do one thing: a head in heat or cool may be running or resting at its own setpoint, and its
# mode alone is never shown as Heating or Cooling.
_ACTION_FOR_MODE: dict[str, HVACAction] = {
    HVACMode.OFF: HVACAction.OFF,
    HVACMode.FAN_ONLY: HVACAction.FAN,
    HVACMode.DRY: HVACAction.DRYING,
}


def _reported_action(head: State) -> HVACAction | None:
    """What an available head says it is doing; None when it gives nothing to go on."""
    reported: Any = head.attributes.get("hvac_action")
    if reported in HVACAction.__members__.values():
        return HVACAction(reported)
    return _ACTION_FOR_MODE.get(head.state)


def _mode_request(hvac_mode: HVACMode | None) -> RoomRequest:
    """What picking ``hvac_mode`` on a room's thermostat asks of the room (None: nothing).

    Dry turns the room on and picks Dry. Heat/Cool turns it on and Off turns it off, and
    either takes the room out of a Dry it was in.
    """
    if hvac_mode is None:
        return RoomRequest()
    if hvac_mode == HVACMode.DRY:
        return RoomRequest(enable=True, dry=True)
    return RoomRequest(enable=hvac_mode != HVACMode.OFF, dry=False)


def _asked(value: Any) -> float | None:
    return None if value is None else float(value)


# Independent horizontal swing was added in HA 2024.12; guard for older cores.
_HAS_HORIZONTAL_SWING = hasattr(ClimateEntityFeature, "SWING_HORIZONTAL_MODE")

# HA 2026.11 renamed the temperature members native_* (native_temperature_unit,
# native_current_temperature, ...). It still serves a subclass that provides the
# old names, but logs a deprecation for it, and 2027.11 drops them. So each
# thermostat provides exactly the names its core reads, never both.
_NATIVE_TEMPERATURES = hasattr(ClimateEntity, "native_current_temperature")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up one room thermostat per zone (each can switch to a range in place).

    The thermostats also take ``mxz_coordinator.step_target``, registered here once for
    every entry's thermostats; the last entry to unload removes it (``__init__.py``).
    """
    coordinator: MXZCoordinator = entry.runtime_data
    async_add_entities(
        MXZRangeRoomClimate(coordinator, zone) for zone in coordinator.zones
    )
    async_get_current_platform().async_register_entity_service(
        SERVICE_STEP_TARGET,
        {vol.Required(ATTR_DIRECTION): vol.Coerce(Step)},
        MXZRoomClimate.async_step_target.__name__,
    )


class MXZRoomClimate(MXZEntity, CoordinatorEntity[MXZCoordinator], ClimateEntity):
    """A single-target thermostat facade over one zone."""

    # ClassVar for ruff's RUF012; Home Assistant declares this as an instance attribute.
    _attr_hvac_modes: ClassVar[list[HVACMode]] = [HVACMode.OFF, HVACMode.HEAT_COOL]  # type: ignore[misc]
    _attr_icon = "mdi:home-thermometer"
    _enable_turn_on_off_backwards_compatibility = False
    # A countdown changes on every write while it runs; the recorder keeps
    # neither it nor its end time (the plan sensor records the gate itself).
    _unrecorded_attributes = frozenset(
        {"mode_change_hold_remaining", "mode_change_hold_until"}
    )

    def __init__(self, coordinator: MXZCoordinator, zone: Zone) -> None:
        MXZEntity.__init__(self, coordinator, f"{zone.slug}_thermostat")
        CoordinatorEntity.__init__(self, coordinator)
        self._zone = zone
        self._attr_translation_key = "zone_thermostat"
        self._attr_translation_placeholders = {"zone": zone.name}

        # Report the HA system temperature unit (the room's step follows its
        # head: target_temperature_step below).
        if _NATIVE_TEMPERATURES:
            self._attr_native_temperature_unit = coordinator.temp_unit
        else:
            self._attr_temperature_unit = coordinator.temp_unit

        # Setpoint-slider bounds are derived live from the head (see min_temp /
        # max_temp below): [clamp_min, clamp_max] narrowed to the head's own
        # native operating band, so HomeKit/Google won't offer targets the head
        # can't actually reach (#10).

        # The underlying head this tile passes fan/vane control through to.
        self._head_id = zone.climate_id
        self._vane_vertical_id = zone.vane_vertical_id
        self._vane_horizontal_id = zone.vane_horizontal_id
        # Optional actual-airflow (stage) sensor for honest fan display under
        # firmware `auto` (see module docstring + fan_mode below).
        self._stage_sensor_id = zone.stage_sensor_id

        self._base_features = (
            ClimateEntityFeature.TARGET_TEMPERATURE
            | ClimateEntityFeature.TURN_ON
            | ClimateEntityFeature.TURN_OFF
        )
        if self._vane_vertical_id:
            self._base_features |= ClimateEntityFeature.SWING_MODE
        if self._vane_horizontal_id and _HAS_HORIZONTAL_SWING:
            self._base_features |= ClimateEntityFeature.SWING_HORIZONTAL_MODE

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Room explanations, software command observations, and start points.

        The start points are plain read-only attributes from the plan. They
        are never target_temp_low/high: the tile stays a single target.

        The mode-change hold is the shared outdoor unit's: how long the gate
        still holds a cool/heat change back, read from the gate when written
        (0 and None when it holds nothing). The same on every room.

        A room with a door/window pause adds its state: ``opening_state``,
        ``paused_reason`` ("door/window open" while paused), ``window_override``,
        ``paused_since`` and ``resumes_at`` (while the close delay runs). A
        room without one adds nothing. A head MXZ parks off with a setpoint adds
        ``parked_setpoint`` (``HeadDrivers.parked_attributes``); any other adds nothing.
        A room whose call for the other mode waits for a running room to finish adds
        ``waiting_for`` and ``waiting_until`` (``MXZCoordinator.waiting_attributes``).

        Last, ``last_request`` and ``last_run_change``: what was last asked of the room, by
        whom if known, and what MXZ last did with its head and why (``last_change.ChangeLog``).
        They are here and not on the plan sensor's row because this entity's history is kept.
        """
        return {
            **self.coordinator.deliveries.attributes(self._head_id),
            **self.coordinator.heads.parked_attributes(self._head_id),
            "control_reasons": self.coordinator._control_reasons(self._zone),
            **self.coordinator.start_points(self._zone),
            **self.coordinator.mode_hold_attributes(),
            **self.coordinator.openings.attributes(self._zone),
            **self.coordinator.waiting_attributes(self._zone),
            **self.coordinator.changes.attributes(self._zone.slug),
        }

    @property
    def supported_features(self) -> ClimateEntityFeature:
        """Advertise fan control only when the underlying head really does."""
        if head_fan_modes(self.hass, self._head_id) is not None:
            return self._base_features | ClimateEntityFeature.FAN_MODE
        return self._base_features

    async def async_added_to_hass(self) -> None:
        """Re-render when the underlying head changes (fan/vane reflected live)."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self.coordinator.async_add_delivery_listener(self.async_write_ha_state, self._head_id)
        )
        # Track the head (fan/vane) and, when wired, the stage sensor so the
        # airflow display is live as the firmware ramps its own `auto` — no
        # coordinator refresh required.
        tracked = [self._head_id]
        if self._stage_sensor_id:
            tracked.append(self._stage_sensor_id)
        self.async_on_remove(
            async_track_state_change_event(
                self.hass, tracked, self._handle_head_change
            )
        )

    @callback
    def _handle_head_change(self, _event: Event[Any]) -> None:
        self.async_write_ha_state()

    # -- room-state plumbing ------------------------------------------------
    @property
    def _enabled(self) -> bool:
        return self._zone.enable

    # -- display ------------------------------------------------------------
    def _current_temperature(self) -> float | None:
        """The room temperature the coordinator acts on; None when it has none.

        Asks the coordinator (``room_temp``), so the tile shows exactly what the
        plan acted on, in the unit this entity declares: the sensor's reading,
        or its last good reading while a short dropout is held. A reading the
        coordinator rejected (dropout past the hold, non-numeric,
        ``nan``/``±inf``, an unsupported unit) shows as unknown rather than as a
        fake room temperature — and a non-finite one never reaches HA's
        ``display_temp``, whose ``round()`` would raise inside
        ``async_write_ha_state``.
        """
        return self.coordinator.room_temp(self._zone)

    @property
    def min_temp(self) -> float:
        """Low slider bound: clamp_min narrowed to the head's native floor (#10)."""
        return self.coordinator.heads.grid.target_bounds(self._head_id)[0]

    @property
    def max_temp(self) -> float:
        """High slider bound: clamp_max narrowed to the head's native ceiling (#10)."""
        return self.coordinator.heads.grid.target_bounds(self._head_id)[1]

    @property
    def target_temperature_step(self) -> float:
        """The room's step: half °F for a head on a finer grid in a °F system, else the
        unit's whole °F or 0.5 °C (``grid.room_step``)."""
        return self.coordinator.heads.grid.step(self._head_id)

    @property
    def precision(self) -> float:
        """Shown at least as finely as the room's step. Home Assistant shows a °F thermostat
        to whole degrees by default, which would show a 65.5 target as 66."""
        return min(super().precision, self.target_temperature_step)

    def _target_temperature(self) -> float | None:
        return self._zone.target

    if _NATIVE_TEMPERATURES:
        native_current_temperature = property(lambda self: self._current_temperature())
        native_target_temperature = property(lambda self: self._target_temperature())
    else:
        current_temperature = property(lambda self: self._current_temperature())
        target_temperature = property(lambda self: self._target_temperature())

    @property
    def hvac_modes(self) -> list[HVACMode]:
        """Off and Heat/Cool; Dry too while the room offers it (3.16.0).

        Dry only with the room's Allow Dry mode on and its head listing dry
        now, a cool lockout or not. Every other room offers exactly the two.
        """
        if self.coordinator.dry.offered(self._zone):
            return [*self._attr_hvac_modes, HVACMode.DRY]
        return self._attr_hvac_modes

    @property
    def hvac_mode(self) -> HVACMode:
        """OFF when the room is disabled; otherwise the single-target auto mode.

        Hands-off rooms too: this mode is the room's coordinator switch (OFF =
        the coordinator is not running this room), it is what turning the tile
        on/off writes, and HEAT_COOL is its other mode. What a person is
        running on the head shows in ``hvac_action`` instead. The one
        exception is a room that offers Dry: while MXZ keeps its head in dry
        (held, or parked for heat while the park is on its way), however it
        got there, the mode is DRY, from the moment Dry is picked to the
        moment Heat/Cool or Off is.
        """
        if self.coordinator.dry.in_dry(self._zone):
            return HVACMode.DRY
        return HVACMode.HEAT_COOL if self._enabled else HVACMode.OFF

    @property
    def hvac_action(self) -> HVACAction | None:
        """What this room's head is doing now, as far as the head itself says.

        Heating and Cooling are the head's own report, never the plan's hope: a head MXZ asked
        to heat may have refused, may still be off, or may be resting at its own setpoint. A
        room MXZ is running in the shared mode shows what its head reports, and nothing
        (``None``) when the head is off or reports no action. An enabled room whose head is
        unavailable shows nothing either. What was asked for stays where it always was: this
        entity's mode and target, the room's ``engage`` on the plan sensor, and
        ``command_status`` for what became of the command.

        What the room itself is doing needs no head: off when the room or the coordinator is
        off, off while paused for its door/window (the mode stays the room's own), and idle when
        the plan rests it (satisfied, parked for the opposite mode, or neutral).

        A disabled hands-off room shows its head as it is: someone may be
        running it on its own remote, and the tile's action must not say off
        while it heats. (hvac_mode stays OFF, so HomeKit's target state does
        too; only its current state follows the head.) So does a disabled room
        whose freeze/overheat floor is tripped: MXZ may be running its head.
        So does an enabled room whose head a person runs in dry (Allow Dry
        mode): it shows drying, not idle. That reads the same live Dry as
        ``hvac_mode``, so a pick or a release shows its action with its mode,
        before the plan settles the room held; parked stays the plan's idle.
        So does a room the plan leaves on at its target in the shared mode
        (Leave the head on at target): its head may start and stop on its own.
        """
        head = self._head()
        if not self._enabled and (
            self._zone.hands_off or self.coordinator.floor.tripped(self._zone.slug)
        ):
            return _reported_action(head) if head else None
        if not self.coordinator.coordinator_enable or not self._enabled:
            return HVACAction.OFF
        if head is None:
            return None
        if self.coordinator.openings.paused(self._zone):
            return HVACAction.OFF
        if self.coordinator.dry.in_dry(self._zone) and self.coordinator.dry.state(
            self._zone.slug
        ) != "parked":
            # Allow Dry mode: a person runs the head in dry, so show the head.
            # (Parked for heat, its engage is satisfied: idle, below.)
            return _reported_action(head)
        plan = self.coordinator.data
        room = plan.room(self._zone.slug) if plan else None
        shared = plan.state if plan else None
        if room is not None and room.left_alone is not None and room.left_alone == shared:
            # Leave the head on at target: the head's own thermostat runs it, so show the head.
            return _reported_action(head)
        if room is not None and room.engage == shared and shared in (MODE_COOL, MODE_HEAT):
            # MXZ asked this head to run. Only the head can say whether it does; a head still
            # off (the command refused, lost or on its way) is not doing what the room asks.
            action = _reported_action(head)
            return None if action is HVACAction.OFF else action
        return HVACAction.IDLE  # satisfied / parked (opposite mode) / neutral

    def _head(self) -> State | None:
        """The head as Home Assistant has it; None while it is missing or unavailable."""
        head = self.hass.states.get(self._head_id)
        return None if head is None or head.state in UNAVAILABLE_STATES else head

    # -- vane / swing (optional passthrough to a select entity) -------------
    @property
    def swing_modes(self) -> list[str] | None:
        return self._vane_options(self._vane_vertical_id)

    @property
    def swing_mode(self) -> str | None:
        return self._vane_state(self._vane_vertical_id)

    async def async_set_swing_mode(self, swing_mode: str) -> None:
        await self._set_vane(self._vane_vertical_id, swing_mode)

    @property
    def swing_horizontal_modes(self) -> list[str] | None:
        return self._vane_options(self._vane_horizontal_id)

    @property
    def swing_horizontal_mode(self) -> str | None:
        return self._vane_state(self._vane_horizontal_id)

    async def async_set_swing_horizontal_mode(
        self, swing_horizontal_mode: str
    ) -> None:
        await self._set_vane(self._vane_horizontal_id, swing_horizontal_mode)

    def _vane_options(self, vane_id: str | None) -> list[str] | None:
        if not vane_id:
            return None
        state = self.hass.states.get(vane_id)
        return state.attributes.get("options") if state else None

    def _vane_state(self, vane_id: str | None) -> str | None:
        if not vane_id:
            return None
        state = self.hass.states.get(vane_id)
        if state is None or state.state in UNAVAILABLE_STATES:
            return None
        return state.state

    async def _set_vane(self, vane_id: str | None, option: str) -> None:
        if not vane_id:
            return
        # The coordinator applies it — and if the head is OFF (eco/away), it
        # briefly kicks the head into fan_only so the louvre physically moves,
        # then hands the head back to the plan.
        await self.coordinator.async_apply_vane(self._head_id, vane_id, option)

    # -- fan (passthrough to the underlying head) ---------------------------
    @property
    def fan_modes(self) -> list[str] | None:
        return head_fan_modes(self.hass, self._head_id)

    @property
    def fan_mode(self) -> str | None:
        """The head's commanded fan token — with actual airflow shown under `auto`.

        DISPLAY ONLY. When the head's COMMANDED fan is `auto` (the coordinator
        has handed the fan back to the firmware's own ramp) and a stage sensor
        is wired, show the firmware's decoded ACTUAL blower speed mapped to the
        matching settable rung, so the tile/HomeKit slider reflects real airflow
        instead of freezing on the token `auto`. Any other commanded token, an
        unavailable/unmapped stage, or no stage sensor -> the head's real
        commanded token (today's behavior). The latch machinery in the
        coordinator always reads the HEAD's fan_mode, never this mapped value.
        """
        state = self.hass.states.get(self._head_id)
        commanded: str | None = state.attributes.get("fan_mode") if state else None
        if commanded != FAN_AUTO or not self._stage_sensor_id:
            return commanded
        stage_state = self.hass.states.get(self._stage_sensor_id)
        if stage_state is None or stage_state.state in UNAVAILABLE_STATES:
            return commanded
        # ESPHome text sensors report uppercase ("GENTLE"); normalize.
        rung = STAGE_TO_FAN.get(stage_state.state.strip().upper())
        # Only surface a rung the tile actually offers (must be in fan_modes so
        # HomeKit renders it); otherwise fall through to the commanded token.
        modes = self.fan_modes
        if rung is not None and (modes is None or rung in modes):
            return rung
        return commanded

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        """A fan speed asked for here is held until Auto is asked for (``FanHold.async_pick``).

        The fan is independent of the coordinator's mode and setpoints, so the speed goes to
        the head as asked. Whoever calls this, a person or an automation, chose the speed:
        the hold is recorded with the request and not worked out from the head's next report,
        so asking for the speed the head already shows, or one boost ran before, holds too.
        Auto hands the fan back to boost.

        If the tile is DISPLAYING a mapped rung (e.g. "low" mirrored from stage GENTLE while
        the firmware runs its own `auto`) and the user selects that same "low", this sends
        low to the head and holds it there, exactly as intended."""
        await self.coordinator.fan.async_pick(self._head_id, fan_mode)

    # -- write paths (one request to the room; never a head) -----------------
    async def async_set_temperature(self, **kwargs: Any) -> None:
        """A target, with a mode when the caller sends one, as one request to the room.

        HA's ``climate.set_temperature`` service passes ``hvac_mode`` straight through in
        kwargs, and entities are expected to apply it, so a script that sends
        ``hvac_mode: heat_cool`` + a temperature to a room that is OFF turns the room on
        rather than silently dropping the mode (#17).

        Both go to the room together (``MXZCoordinator.async_request_room``): checked before
        anything is written, so a refused call changes nothing, its mode included, and
        written in one step, so no plan sees the room turned on at its old target.
        """
        await self._async_request_room(
            self._zone, self._with_temperatures(_mode_request(kwargs.get(ATTR_HVAC_MODE)), kwargs)
        )

    def _with_temperatures(self, request: RoomRequest, kwargs: dict[str, Any]) -> RoomRequest:
        """``request`` with the temperatures a ``set_temperature`` call asks for."""
        return replace(request, target=_asked(kwargs.get(ATTR_TEMPERATURE)))

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """The room on or off, and (3.16.0) the head's Dry for a room that offers it.

        Dry enables the room and sends the head dry once, nothing else (no
        fan, vane or setpoint write), checked before anything is written.
        Heat/Cool or Off from Dry takes the head out of it: Heat/Cool back to
        the plan, Off with the room disabled.
        """
        await self._async_request_room(self._zone, _mode_request(hvac_mode))

    async def async_step_target(self, direction: Step) -> None:
        """``mxz_coordinator.step_target``: the room's target one setpoint up or down.

        Home Assistant's own arrows work out a value and send it with ``set_temperature``,
        and a value is answered with the setpoint the head holds nearest it, which can be
        the one the room is already on. This asks for the direction instead, as one request
        to the room, so the target moves to the next setpoint the head holds that way
        (``room_request.Step``). A dual-setpoint room's range moves with it, keeping its
        width.
        """
        await self._async_request_room(self._zone, RoomRequest(step=direction))

    async def async_turn_on(self) -> None:
        await self._async_request_room(self._zone, RoomRequest(enable=True))

    async def async_turn_off(self) -> None:
        await self._async_request_room(self._zone, _mode_request(HVACMode.OFF))


class MXZRangeRoomClimate(MXZRoomClimate):
    """A room thermostat that shows Heat to and Cool to while its room is opted in.

    While the room isn't opted in to a dual setpoint, each override below
    hands straight back to :class:`MXZRoomClimate`. While it is, the range
    feature replaces the single target, never both: a feature with no value
    would be dishonest, and HomeKit, Alexa, and Google each handle "both, one
    of them empty" differently. Everything else (modes, bounds, step, action,
    fan, swing, and the start-point attributes) is the room thermostat's own.
    It owns no state: writes land on the coordinator's range, which the
    room's heat-to and cool-to numbers display and restore.

    Turning the option on or off switches this same entity, which stays
    available: its features, range, and target change on one state write.
    """

    @property
    def supported_features(self) -> ClimateEntityFeature:
        features = super().supported_features
        if not self._zone.dual:
            return features
        return (
            features & ~ClimateEntityFeature.TARGET_TEMPERATURE
        ) | ClimateEntityFeature.TARGET_TEMPERATURE_RANGE

    def _target_temperature(self) -> float | None:
        return None if self._zone.dual else super()._target_temperature()

    def _target_temperature_low(self) -> float | None:
        return self._zone.target_low if self._zone.dual else None

    def _target_temperature_high(self) -> float | None:
        return self._zone.target_high if self._zone.dual else None

    if _NATIVE_TEMPERATURES:
        native_target_temperature_low = property(lambda self: self._target_temperature_low())
        native_target_temperature_high = property(lambda self: self._target_temperature_high())
    else:
        target_temperature_low = property(lambda self: self._target_temperature_low())
        target_temperature_high = property(lambda self: self._target_temperature_high())

    def _with_temperatures(self, request: RoomRequest, kwargs: dict[str, Any]) -> RoomRequest:
        """A dual-setpoint room is asked for its edges, never a single target.

        HA only reaches a dual room's ``set_temperature`` with both edges (or neither: a
        mode-only call), already inside min_temp/max_temp. A HomeKit threshold change
        arrives as a pair with the other edge unchanged, so the push rule applies to it; a
        pair that moves both edges too close together, or crosses them, is refused with a
        translated error (``room_request.checked``). The pair is stored at once, not one
        number at a time, so no recompute sees half a move.
        """
        if not self._zone.dual:
            return super()._with_temperatures(request, kwargs)
        return replace(
            request,
            low=_asked(kwargs.get(ATTR_TARGET_TEMP_LOW)),
            high=_asked(kwargs.get(ATTR_TARGET_TEMP_HIGH)),
        )
