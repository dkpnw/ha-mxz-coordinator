"""A parked ESPHome head shows its room's current target (Discussion #166, Ask 2).

The report: a head MXZ has parked ``off`` keeps the setpoint of its last run, so a person who
turns it on at its wall controller sees a stale number (the room target had moved from 74 to
66; the head woke showing 74). The hardware test on the thread: a CN105 head through
ESPHome, off, sent ``climate.set_temperature`` with ``temperature`` and no ``hvac_mode``,
stayed off with no error and woke at the wall showing the new setpoint.

So a single-setpoint head on ESPHome that shows ``off``, in an enabled room MXZ parks there
(a satisfied room or a standoff loser), is sent that bare call when it shows something other
than the room's target on its own grid: the target in a single-target room, Heat to or
Cool to (the shared mode's edge) in a dual-setpoint room. A park from heat or cool sends
only the mode; the setpoint follows once the head shows ``off``. A head that refuses the
call, wakes from it or never shows it is not written again until the next start, and its
room carries on as before: no degraded zone, no ``rejected`` command status, no retry loop.
No other head or state is sent one.

``ParkedHead`` models only what the rule needs: a CN105 as ESPHome presents it (°C native,
0.5 °C steps, 16 to 31 °C, one setpoint, the mode inside ``set_temperature`` applied), plus
the ways another head could answer a parked write. Every room, head, sensor and value is
invented; nothing here is a hardware result.
"""

from __future__ import annotations

import asyncio
import logging
import math
from datetime import datetime, timedelta
from functools import partial
from typing import Any, ClassVar

import pytest
from homeassistant.components.climate import ClimateEntityFeature, HVACMode
from homeassistant.const import (
    EVENT_CALL_SERVICE,
    EVENT_STATE_CHANGED,
    PRECISION_TENTHS,
    UnitOfTemperature,
)
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util
from homeassistant.util.async_ import get_scheduled_timer_handles
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from custom_components.mxz_coordinator.const import (
    ADOPT_DELAY,
    BAND_DRIFT_DELAY,
    CONF_ACCEPT_HEAD_CHANGES,
    CONF_CLAMP_MAX,
    CONF_IDLE_ACTION,
    CONF_INHIBIT_ACTION,
    CONF_INHIBIT_ACTIVE_STATE,
    CONF_INHIBIT_ENTITY,
    CONF_MODE_HYSTERESIS,
    HEAD_TYPE_CLOUD,
    HEAD_TYPE_GENERIC,
    HEAD_WRITES_REMEMBERED,
    IDLE_ACTION_FAN_ONLY,
    IDLE_ACTION_OFF,
    INHIBIT_ACTION_ECO,
    INHIBIT_ACTION_OFF,
    ZONE_ALLOW_DRY,
    ZONE_DUAL_SETPOINT,
    ZONE_HANDS_OFF,
    ZONE_HEAD_TYPE,
    ZONE_OPENING_ENTITY,
    ZONE_OPENING_OPEN_DELAY,
    ZONE_OPENING_PAUSE,
)
from custom_components.mxz_coordinator.coordinator import MXZCoordinator
from custom_components.mxz_coordinator.logic import HeadWriteMemory
from custom_components.mxz_coordinator.parked_setpoint import ECHO_TIMEOUT, WAKE_WINDOW
from custom_components.mxz_coordinator.resume import SECTION_HEAD_WRITES
from tests.cloud_heads import (
    COMFORT,
    ESPHOME,
    SENSORS,
    past_startup,
    record,
    register,
    row,
    set_room,
    setup_rooms,
    writes,
)
from tests.ha_test import (
    MockConfigEntry,
    async_fire_time_changed,
    async_fire_time_changed_exact,
)
from tests.head_entity import HeadEntity
from tests.peek import debug_view
from tests.room_state_store import saved_section
from tests.test_drive import MockHead, _eid, _set_target

TARGET = 70.0
COLD = 65.0
HOT = 76.0
HELD = ADOPT_DELAY + 1
INVENTED = "invented_house"
HOLD_SENSOR = "binary_sensor.invented_hold"
WINDOW = "binary_sensor.invented_window"


def _latched(value: float) -> float:
    """A setpoint on the head's 0.5 °C grid, half up, as the CN105 latches it."""
    return math.floor(value / 0.5 + 0.5) * 0.5


class ParkedHead(HeadEntity):
    """A single-setpoint head with the CN105's grid (see the module docstring).

    ``parked`` is how it answers a setpoint while off with no mode: None takes it and stays
    off, as the hardware test found; ``"refuse"`` raises; ``"wake"`` takes it and turns on in
    ``woke_to`` at once; ``"ignore"`` drops it without a word. ``received`` is every call
    that reached it, in order, in its own unit.
    """

    _attr_should_poll = False
    _attr_has_entity_name = False
    _enable_turn_on_off_backwards_compatibility = False
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    # Shown to a tenth, as ESPHome shows a 0.5 °C head: 21.0 °C reads 69.8 °F.
    _attr_precision = PRECISION_TENTHS
    _attr_target_temperature_step = 0.5
    _attr_min_temp = 16.0
    _attr_max_temp = 31.0
    _attr_hvac_modes: ClassVar[list[HVACMode]] = [
        HVACMode.OFF, HVACMode.HEAT, HVACMode.COOL, HVACMode.DRY, HVACMode.FAN_ONLY,
    ]
    _attr_fan_modes: ClassVar[list[str]] = ["auto", "quiet", "low", "medium", "middle", "high"]
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.FAN_MODE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )

    def __init__(
        self, suffix: str, *, setpoint: float | None = 23.5, unique: bool = True,
        mode: HVACMode = HVACMode.OFF,
    ) -> None:
        self._attr_unique_id = f"parked_head_{suffix}" if unique else None
        self._attr_name = f"Parked Head {suffix}"
        self._attr_hvac_mode = mode
        self._attr_fan_mode = "auto"
        self._attr_native_target_temperature = setpoint
        self.parked: str | None = None
        self.woke_to = HVACMode.HEAT
        self.received: list[tuple[str, dict[str, Any]]] = []

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        self.received.append(("set_hvac_mode", {"hvac_mode": hvac_mode}))
        self._attr_hvac_mode = hvac_mode
        self.async_write_ha_state()

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        self.received.append(("set_fan_mode", {"fan_mode": fan_mode}))
        self._attr_fan_mode = fan_mode
        self.async_write_ha_state()

    async def async_set_temperature(self, **kwargs: Any) -> None:
        self.received.append(("set_temperature", dict(kwargs)))
        parked = kwargs.get("hvac_mode") is None and self._attr_hvac_mode == HVACMode.OFF
        if parked and self.parked == "refuse":
            raise HomeAssistantError("invented refusal: no setpoint while off")
        if parked and self.parked == "ignore":
            return
        if (mode := kwargs.get("hvac_mode")) is not None:
            self._attr_hvac_mode = mode
        if (temperature := kwargs.get("temperature")) is not None:
            self._attr_native_target_temperature = _latched(temperature)
        if parked and self.parked == "wake":
            self._attr_hvac_mode = self.woke_to
        self.async_write_ha_state()

    def person(self, *, mode: str | None = None, setpoint: float | None = None, fan: str | None = None) -> None:
        """A person at the wall controller (not a service call): °C, on the head's grid."""
        if mode is not None:
            self._attr_hvac_mode = mode
        if setpoint is not None:
            self._attr_native_target_temperature = setpoint
        if fan is not None:
            self._attr_fan_mode = fan
        self.async_write_ha_state()


async def pass_time(hass: HomeAssistant, freezer: Any, seconds: float) -> None:
    """``seconds`` pass on both clocks as they do in a house: the clock stops at each timer's due
    time, earliest first, runs the timers due then, and lets what they start settle before it
    moves on. A timer armed on the way runs at its own due time too, if that comes within
    ``seconds``; none due later runs. For a test whose outcome depends on the order timers run
    in (``House.later`` runs them all at the end of the jump)."""
    loop = hass.loop
    end = loop.time() + seconds
    while True:
        now = loop.time()
        due = min(
            (handle.when() for handle in get_scheduled_timer_handles(loop) if not handle.cancelled()),
            default=end,
        )
        stop = min(max(due, now), end)
        freezer.tick(timedelta(microseconds=math.ceil((stop - now) * 1_000_000)))
        async_fire_time_changed_exact(hass)
        await hass.async_block_till_done()
        await hass.async_block_till_done()
        if stop >= end:
            return


async def test_time_passes_timer_by_timer_in_the_order_each_falls_due(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """``pass_time`` runs each timer at its own due time, earliest first, and none due after the
    time it passes. Armed at 1 s, 40 s and 10 s, the 10 s timer runs 30 s before the 40 s one;
    one at 40.4 s waits for the next second. Firing every due timer after a single 40 s jump
    (``House.later``) runs them all at 40 s, in the order of the event loop's timer heap, which
    is not the order they fall due: there the request debouncer's 10 s cooldown could run after
    the 40 s startup recompute, and the next room reading then computed at once instead of
    waiting out the cooldown
    (``test_a_value_written_again_inside_its_window_is_given_a_new_window``)."""
    loop = hass.loop
    start = loop.time()
    ran: list[tuple[float, float]] = []

    @callback
    def _ran(delay: float, _now: datetime) -> None:
        ran.append((delay, round(loop.time() - start, 3)))

    for delay in (1, 40, 10, 40.4):
        async_call_later(hass, delay, partial(_ran, delay))
    await pass_time(hass, freezer, 40)
    assert ran == [(1, 1.0), (10, 10.0), (40, 40.0)]
    await pass_time(hass, freezer, 1)
    assert ran[3:] == [(40.4, 40.4)]


class House:
    """Two rooms: the parked head's (first) and a cold room that keeps the house in heat."""

    def __init__(self, hass: HomeAssistant, freezer: Any, entry: MockConfigEntry, heads: list[Any]) -> None:
        self.hass = hass
        self.freezer = freezer
        self.entry = entry
        self.head, self.runner = heads
        self.calls = record(hass)
        # Each set_temperature to the parked head with no mode, and the mode the head showed
        # as the call went out (the event fires before the head's handler runs).
        self._bare: list[tuple[dict[str, Any], str | None]] = []

        @callback
        def _note(event: Event[Any]) -> None:
            data = event.data.get("service_data", {})
            if (
                event.data.get("domain") == "climate" and event.data.get("service") == "set_temperature"
                and data.get("entity_id") == self.head.entity_id and "hvac_mode" not in data
            ):
                shown = hass.states.get(self.head.entity_id)
                self._bare.append((
                    {k: v for k, v in data.items() if k != "entity_id"},
                    shown.state if shown is not None else None,
                ))

        hass.bus.async_listen(EVENT_CALL_SERVICE, _note)

    @property
    def coord(self) -> MXZCoordinator:
        return self.entry.runtime_data

    def eid(self, suffix: str) -> str:
        return _eid(self.hass, self.entry, suffix)

    def row(self, index: int = 0) -> dict[str, Any]:
        return row(self.hass, self.entry, index)

    def sent(self) -> list[tuple[str, dict[str, Any]]]:
        """Every write to the parked head since setup, fan writes left out."""
        return [w for w in writes(self.calls, self.head.entity_id) if w[0] != "set_fan_mode"]

    def parked_writes(self) -> list[dict[str, Any]]:
        """Every set_temperature with no mode sent to the parked head while it showed off."""
        return [data for data, shown in self._bare if shown == "off"]

    def shows(self) -> tuple[str, float | None]:
        state = self.hass.states.get(self.head.entity_id)
        return state.state, state.attributes.get("temperature")

    async def recompute(self) -> None:
        await self.coord.async_refresh()
        await self.hass.async_block_till_done()

    async def later(self, seconds: float) -> None:
        """Time passes on both clocks in one jump; any wakeup that falls due fires at the end of
        it, in the order of the event loop's timer heap, not the order they fall due. A test
        whose outcome depends on that order passes its time with ``pass_time``."""
        self.freezer.tick(timedelta(seconds=seconds))
        async_fire_time_changed(self.hass, dt_util.utcnow())
        await self.hass.async_block_till_done()
        await self.hass.async_block_till_done()

    async def target(self, value: float, *, temp: float | None = None, suffix: str = "_primary_target") -> None:
        """The room's target is set in Home Assistant (a schedule); the room sits at ``temp``."""
        if temp is not None:
            await set_room(self.hass, SENSORS[0], temp)
        await _set_target(self.hass, self.eid(suffix), value)
        await self.recompute()

    async def switch(self, suffix: str, on: bool) -> None:
        await self.hass.services.async_call(
            "switch", "turn_on" if on else "turn_off", {"entity_id": self.eid(suffix)}, blocking=True,
        )
        await self.hass.async_block_till_done()

    async def reload(self) -> None:
        assert await self.hass.config_entries.async_reload(self.entry.entry_id)
        await self.hass.async_block_till_done()
        await self.recompute()


async def _house(
    hass: HomeAssistant,
    freezer: Any,
    *,
    head: Any = None,
    platform: str = ESPHOME,
    room: dict[str, Any] | None = None,
    options: dict[str, Any] | None = None,
    temps: tuple[float, float] = (TARGET, COLD),
    enable_room: bool = True,
    before_enable: Any = None,
) -> House:
    """Both targets set to 70 in Home Assistant, then the coordinator and rooms enabled.

    The parked head starts off at 23.5 °C (74.3 °F), a stale setpoint from an earlier run.
    The runner's room sits at 65, so the house heats and the parked room is satisfied.
    """
    hass.config.units = US_CUSTOMARY_SYSTEM
    head = head if head is not None else ParkedHead("a")
    runner = ParkedHead("b", setpoint=21.0)
    groups: dict[str, list[Any]] = {ESPHOME: [runner]}
    groups.setdefault(platform, []).insert(0, head)
    await register(hass, groups)
    entry = await setup_rooms(
        hass, [(head, room or {}), (runner, {})], temps=temps,
        options={CONF_IDLE_ACTION: IDLE_ACTION_OFF, **(options or {})}, enable=False,
    )
    for slug in ("primary", "secondary"):
        await _set_target(hass, _eid(hass, entry, f"_{slug}_target"), TARGET)
    house = House(hass, freezer, entry, [head, runner])
    if before_enable is not None:
        await before_enable(house)
    for suffix in (
        *(("_primary_enable",) if enable_room else ()), "_secondary_enable", "_coordinator_enable",
    ):
        await house.switch(suffix, True)
    await house.recompute()
    return house


def _bare(value: float) -> dict[str, Any]:
    return {"temperature": value}


# ---------------------------------------------------------------------------
# The rule
# ---------------------------------------------------------------------------


async def test_a_parked_head_already_off_is_sent_the_room_target_and_stays_off(
    hass: HomeAssistant, freezer: Any,
) -> None:
    house = await _house(hass, freezer)
    assert house.coord.data.state == "heat"
    assert house.row()["engage"] == "satisfied"
    # One bare setpoint, no mode; the head is still off and shows 70 on its grid (21.0 °C).
    assert house.sent() == [("set_temperature", _bare(TARGET))]
    service, data = house.head.received[-1]
    assert (service, data["temperature"]) == ("set_temperature", pytest.approx(21.11, abs=0.01))
    assert "hvac_mode" not in data
    assert house.shows() == ("off", 69.8)
    # Shown: nothing more, however often MXZ computes.
    for _ in range(3):
        await house.recompute()
    assert house.sent() == [("set_temperature", _bare(TARGET))]
    # The runner is untouched by any of this: heat, with its mode inside the call.
    assert writes(house.calls, house.runner.entity_id)[0] == (
        "set_temperature", {"hvac_mode": "heat", "temperature": TARGET},
    )


async def test_a_target_change_while_parked_follows_once_per_change(hass: HomeAssistant, freezer: Any) -> None:
    """The report's case: a schedule moves the target while the head is parked."""
    house = await _house(hass, freezer)
    await house.target(66.0, temp=66.0)
    await house.target(68.0, temp=68.0)
    await house.recompute()
    assert house.parked_writes() == [_bare(TARGET), _bare(66.0), _bare(68.0)]
    assert house.shows() == ("off", 68.0)
    assert house.head.received.count(("set_hvac_mode", {"hvac_mode": "off"})) == 0


async def test_on_the_heads_half_degree_grid_a_target_it_holds_is_not_sent_again(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """A target of 64 °F snaps to 64.5, which latches as 18.0 °C and shows as 64.4 °F: held, so
    nothing is re-sent."""
    house = await _house(hass, freezer)
    await house.target(64.0, temp=64.0)
    assert house.shows() == ("off", 64.4)
    for _ in range(3):
        await house.recompute()
    assert house.parked_writes() == [_bare(TARGET), _bare(64.5)]


async def test_a_standoff_loser_parked_off_shows_its_own_target(hass: HomeAssistant, freezer: Any) -> None:
    """The parked room wants cool while the mode-change hold keeps the house in heat: its head
    is parked off, and shows its target (in heat, the target itself)."""
    house = await _house(hass, freezer, options={CONF_MODE_HYSTERESIS: 600})
    assert house.parked_writes() == [_bare(TARGET)]
    await set_room(hass, SENSORS[0], HOT)
    await house.target(72.0)
    plan = house.coord.data
    assert plan.state == "heat"
    assert plan.room("primary").demand == "cool"
    assert house.shows()[0] == "off"
    assert house.parked_writes() == [_bare(TARGET), _bare(71.5)]


async def test_a_dual_setpoint_room_shows_heat_to_in_heat_and_cool_to_in_cool(
    hass: HomeAssistant, freezer: Any,
) -> None:
    async def _range(house: House) -> None:
        await _set_target(hass, house.eid("_primary_target_low"), 66)
        await _set_target(hass, house.eid("_primary_target_high"), 74)

    house = await _house(hass, freezer, room={ZONE_DUAL_SETPOINT: True}, before_enable=_range)
    assert house.coord.data.state == "heat"
    assert house.parked_writes() == [_bare(66.0)]
    # The runner's room turns hot: the house flips to cool and the parked head shows Cool to.
    await set_room(hass, SENSORS[1], HOT + 2)
    await house.recompute()
    assert house.coord.data.state == "cool"
    assert house.shows()[0] == "off"
    assert house.parked_writes() == [_bare(66.0), _bare(74.0)]
    # Cool to moves while parked: it follows.
    await house.target(73.0, suffix="_primary_target_high")
    assert house.parked_writes() == [_bare(66.0), _bare(74.0), _bare(73.0)]


def _by_delivery(house: House, monkeypatch: pytest.MonkeyPatch) -> list[list[tuple[str, dict[str, Any]]]]:
    """What the parked head receives, grouped by the delivery that sent it (filled as it runs)."""
    heads = house.coord.heads
    original = heads.async_deliver
    groups: list[list[tuple[str, dict[str, Any]]]] = []

    async def marked(climate_id: str, delivery: Any, act: str, *args: Any, **kwargs: Any) -> None:
        if climate_id != house.head.entity_id:
            await original(climate_id, delivery, act, *args, **kwargs)
            return
        start = len(house.head.received)
        try:
            await original(climate_id, delivery, act, *args, **kwargs)
        finally:
            groups.append([
                call for call in house.head.received[start:] if call[0] != "set_fan_mode"
            ])

    monkeypatch.setattr(heads, "async_deliver", marked)
    return groups


async def test_a_park_from_heat_sends_the_mode_alone_and_the_setpoint_once_the_head_is_off(
    hass: HomeAssistant, freezer: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    house = await _house(hass, freezer, temps=(COLD, COLD))
    assert house.shows() == ("heat", 69.8)
    assert house.parked_writes() == []
    deliveries = _by_delivery(house, monkeypatch)
    coasts = len(house.coord.clock.armed("coast"))
    # The target drops below the room: satisfied, parked off.
    await house.target(64.0)
    assert house.coord.data.room("primary").engage == "satisfied"
    await house.recompute()
    # The delivery that parks it is the mode alone; a later one, which found it off, syncs it.
    off = ("set_hvac_mode", {"hvac_mode": "off"})
    parks = [group for group in deliveries if off in group]
    assert parks == [[off]]
    syncs = [group for group in deliveries if any(c[0] == "set_temperature" for c in group)]
    assert len(syncs) == 1
    assert deliveries.index(syncs[0]) > deliveries.index(parks[0])
    assert syncs[0][0][0] == "set_temperature" and "hvac_mode" not in syncs[0][0][1]
    assert house.parked_writes() == [_bare(64.5)]
    assert house.shows() == ("off", 64.4)
    # The park is one the coast wakeup follows.
    assert len(house.coord.clock.armed("coast")) > coasts


async def test_the_write_memory_catches_up_and_a_press_at_the_head_is_still_adopted(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """MXZ's own parked write is never a person's; a person's press after it is."""
    house = await _house(hass, freezer)
    memory = house.coord._head_writes_record()[house.head.entity_id]["temperature"]
    assert all(copies == 0 for _value, copies in memory), memory
    assert house.row()["target"] == TARGET
    # A while later, the wall controller is turned on in heat and the old setpoint (23.5 °C)
    # pressed: a person's change, adopted.
    await house.later(WAKE_WINDOW + 5)
    house.head.person(mode="heat", setpoint=23.5)
    await hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()
    assert house.row()["target"] == 74.5
    assert house.row()["target_source"] == "head"


async def test_a_parked_write_shown_by_the_head_is_not_adopted(hass: HomeAssistant, freezer: Any) -> None:
    house = await _house(hass, freezer)
    before = (house.row()["target"], house.row()["target_source"], house.row()["target_set_at"])
    await house.later(HELD)
    await house.recompute()
    assert (house.row()["target"], house.row()["target_source"], house.row()["target_set_at"]) == before
    assert before[1] == "home_assistant"


async def test_a_manual_fan_pick_survives_the_park_and_the_parked_write(hass: HomeAssistant, freezer: Any) -> None:
    house = await _house(hass, freezer, temps=(COLD, COLD))
    assert house.shows()[0] == "heat"
    house.head.person(fan="quiet")
    await hass.async_block_till_done()
    await house.recompute()
    assert house.row()["fan_hold"] is True
    fans_before = [w for w in writes(house.calls, house.head.entity_id) if w[0] == "set_fan_mode"]
    await house.target(64.0)
    await house.recompute()
    assert house.parked_writes() == [_bare(64.5)]
    assert [w for w in writes(house.calls, house.head.entity_id) if w[0] == "set_fan_mode"] == fans_before
    assert house.row()["fan_hold"] is True
    assert house.hass.states.get(house.head.entity_id).attributes["fan_mode"] == "quiet"


async def test_a_reload_finds_the_head_synced_and_sends_nothing(hass: HomeAssistant, freezer: Any) -> None:
    house = await _house(hass, freezer)
    await house.reload()
    await house.recompute()
    assert house.parked_writes() == [_bare(TARGET)]
    # A change after the reload still follows.
    await house.target(69.0, temp=69.0)
    assert house.parked_writes() == [_bare(TARGET), _bare(69.0)]


# ---------------------------------------------------------------------------
# Heads that answer a parked write badly
# ---------------------------------------------------------------------------


def _degraded(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if "zone degraded" in r.getMessage()]


def _notes(caplog: pytest.LogCaptureFixture) -> list[str]:
    """MXZ's warnings about parked setpoints."""
    return [
        r.getMessage() for r in caplog.records
        if r.name.startswith("custom_components.mxz_coordinator") and r.levelno >= logging.WARNING
        and "parked" in r.getMessage()
    ]


def _honest(house: House) -> None:
    """The room carries on: no rejected status, no degraded plan, still satisfied and off."""
    assert house.row()["command_status"] != "rejected"
    assert not any("rejected" in reason.get("reason", "") for reason in house.row()["control_reasons"])
    assert house.coord.last_update_success is True
    assert house.row()["engage"] == "satisfied"


async def _more_targets(house: House) -> None:
    """Three schedule steps of 1 °F, the room following: never far enough off to call heat or cool."""
    for value in (69.0, 68.0, 67.0):
        await house.target(value, temp=value)
        await house.later(90)


async def test_a_head_that_refuses_a_parked_write_is_asked_once(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    head = ParkedHead("a")
    head.parked = "refuse"
    house = await _house(hass, freezer, head=head)
    assert house.parked_writes() == [_bare(TARGET)]
    assert house.shows() == ("off", 74.3)
    _honest(house)
    await _more_targets(house)
    assert house.parked_writes() == [_bare(TARGET)]
    _honest(house)
    assert _degraded(caplog) == []
    assert len(_notes(caplog)) == 1
    # The refused write left no copy waiting in MXZ's write memory.
    memory = house.coord._head_writes_record()[house.head.entity_id]["temperature"]
    assert all(copies == 0 for _value, copies in memory), memory
    # The next start asks once more, and only once.
    await house.reload()
    await _more_targets(house)
    assert len(house.parked_writes()) == 2


async def test_a_head_that_wakes_from_a_parked_write_is_put_back_off_and_left_alone(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    head = ParkedHead("a")
    head.parked = "wake"
    house = await _house(hass, freezer, head=head)
    assert house.parked_writes() == [_bare(TARGET)]
    # Put back off by the compute its report asked for, well inside the adopt hold. (Before
    # Home Assistant 2025.11 that compute waits on a 0 s wait on MXZ's clock, so a second
    # passes here.)
    await house.later(1)
    assert 1 < ADOPT_DELAY
    assert head.received[-2:] == [
        ("set_temperature", head.received[-2][1]), ("set_hvac_mode", {"hvac_mode": "off"}),
    ]
    assert house.shows()[0] == "off"
    await house.later(HELD)
    await house.recompute()
    assert house.shows()[0] == "off"
    assert ("set_hvac_mode", {"hvac_mode": "off"}) in house.sent()
    await _more_targets(house)
    assert house.parked_writes() == [_bare(TARGET)]
    assert house.shows()[0] == "off"
    _honest(house)
    assert _degraded(caplog) == []
    assert len(_notes(caplog)) == 1


async def test_a_head_that_turns_on_soon_after_each_parked_write_is_left_alone_the_second_time(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """The wake reported a few seconds later, on the head's next poll, after it showed the
    write. A person turning the head on looks the same, so the first is theirs: put back off
    and not stopped. The head that does it again after the next write is stopped, with one
    warning, and put back off."""
    house = await _house(hass, freezer)
    assert house.parked_writes() == [_bare(TARGET)]
    for value in (TARGET, 69.0):
        if value != TARGET:
            await house.later(WAKE_WINDOW + 60)
            await house.target(value, temp=value)
        await house.later(5)
        house.head.person(mode="cool")
        await hass.async_block_till_done()
        await house.later(HELD)
        await house.recompute()
        assert house.shows()[0] == "off"
        assert len(_notes(caplog)) == (0 if value == TARGET else 1), _notes(caplog)
    assert "turned on" in _notes(caplog)[0]
    await _more_targets(house)
    assert house.parked_writes() == [_bare(TARGET), _bare(69.0)]
    assert house.row()["target"] == 67.0
    _honest(house)
    assert len(_notes(caplog)) == 1


async def test_a_head_that_never_shows_a_parked_write_is_asked_once(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    head = ParkedHead("a")
    head.parked = "ignore"
    house = await _house(hass, freezer, head=head)
    assert house.parked_writes() == [_bare(TARGET)]
    for _ in range(4):
        await house.later(30)
        await house.recompute()
    assert house.parked_writes() == [_bare(TARGET)]
    await _more_targets(house)
    assert house.parked_writes() == [_bare(TARGET)]
    assert house.shows() == ("off", 74.3)
    _honest(house)
    assert len(_notes(caplog)) == 1
    # The one unshown write's copy is taken back from MXZ's write memory when the head is
    # stopped, and no more build up.
    memory = house.coord._head_writes_record()[house.head.entity_id]["temperature"]
    assert sum(copies for _value, copies in memory) == 0, memory


async def test_a_head_with_no_setpoint_shown_is_sent_nothing(hass: HomeAssistant, freezer: Any) -> None:
    house = await _house(hass, freezer, head=ParkedHead("a", setpoint=None))
    assert house.shows() == ("off", None)
    await _more_targets(house)
    assert house.parked_writes() == []
    _honest(house)


async def test_a_head_mxz_runs_just_after_a_parked_write_did_not_wake(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """The room calls heat seconds after its head was synced: MXZ's own run is not a wake."""
    house = await _house(hass, freezer)
    assert house.parked_writes() == [_bare(TARGET)]
    await house.later(2)
    await set_room(hass, SENSORS[0], COLD)
    await house.recompute()
    assert house.shows()[0] == "heat"
    assert _notes(caplog) == []
    # Satisfied again at a new target: parked, then synced as before.
    await house.target(64.0)
    await house.later(30)
    await house.recompute()
    assert house.shows() == ("off", 64.4)
    assert house.parked_writes() == [_bare(TARGET), _bare(64.5)]
    assert _notes(caplog) == []


async def test_a_head_that_turns_on_later_is_a_person_and_parking_carries_on(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """Well after the write, a person turning the head on is not a wake: later parks still sync."""
    house = await _house(hass, freezer)
    await house.later(120)
    house.head.person(mode="heat")
    await hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()
    assert house.shows()[0] == "off"
    await house.target(66.0, temp=66.0)
    await house.recompute()
    assert house.parked_writes()[-1] == _bare(66.0)
    assert _notes(caplog) == []


# ---------------------------------------------------------------------------
# Every other head and state: no parked write
# ---------------------------------------------------------------------------


class RangeHead(MockHead):
    """A range head on ESPHome, off, showing a stale pair."""

    def __init__(self, suffix: str) -> None:
        super().__init__(suffix)
        self._attr_native_target_temperature_low = 74.0
        self._attr_native_target_temperature_high = 76.0


async def _hold_on(house: House) -> None:
    hass = house.hass
    hass.states.async_set(HOLD_SENSOR, "on")
    await hass.async_block_till_done()


async def _window_open(house: House) -> None:
    house.hass.states.async_set(WINDOW, "on")
    await house.hass.async_block_till_done()


EXCLUDED = [
    pytest.param({"options": {CONF_IDLE_ACTION: IDLE_ACTION_FAN_ONLY}}, "fan_only", id="parked_in_fan_only"),
    pytest.param({"head": RangeHead("a")}, "off", id="range_head"),
    pytest.param({"platform": INVENTED}, "off", id="local_head_off_esphome"),
    pytest.param({"head": ParkedHead("a", unique=False)}, "off", id="no_registry_entry"),
    pytest.param(
        {"platform": COMFORT, "room": {ZONE_HEAD_TYPE: HEAD_TYPE_CLOUD}}, "off", id="cloud_head",
    ),
    pytest.param(
        {"platform": INVENTED, "room": {ZONE_HEAD_TYPE: HEAD_TYPE_GENERIC}}, "off", id="generic_head",
    ),
    pytest.param({"enable_room": False}, "off", id="disabled_room"),
    pytest.param({"enable_room": False, "room": {ZONE_HANDS_OFF: True}}, "off", id="hands_off_room"),
    pytest.param(
        {
            "options": {
                CONF_INHIBIT_ENTITY: HOLD_SENSOR, CONF_INHIBIT_ACTIVE_STATE: "on",
                CONF_INHIBIT_ACTION: INHIBIT_ACTION_OFF,
            },
            "before_enable": _hold_on,
        },
        "off", id="standby_off",
    ),
    pytest.param(
        {
            "options": {
                CONF_INHIBIT_ENTITY: HOLD_SENSOR, CONF_INHIBIT_ACTIVE_STATE: "on",
                CONF_INHIBIT_ACTION: INHIBIT_ACTION_ECO,
            },
            "before_enable": _hold_on,
        },
        "off", id="standby_eco",
    ),
]


@pytest.mark.parametrize(("kwargs", "mode"), EXCLUDED)
async def test_no_other_head_or_state_is_sent_a_parked_write(
    hass: HomeAssistant, freezer: Any, kwargs: dict[str, Any], mode: str,
) -> None:
    house = await _house(hass, freezer, **kwargs)
    if kwargs.get("room", {}).get(ZONE_HEAD_TYPE):
        await past_startup(hass, house.entry)
    await _more_targets(house)
    assert house.shows()[0] == mode
    assert house.parked_writes() == []
    # Not vacuous: the head shows a setpoint other than its room's target the whole time.
    shown = house.hass.states.get(house.head.entity_id).attributes
    assert shown.get("temperature", shown.get("target_temp_low")) not in (None, 67.0)


async def test_eco_sends_no_parked_write(hass: HomeAssistant, freezer: Any) -> None:
    house = await _house(hass, freezer, before_enable=lambda h: h.switch("_eco_idle", True))
    await _more_targets(house)
    assert house.shows()[0] == "off"
    assert house.parked_writes() == []


async def test_a_door_window_pause_sends_no_parked_write(hass: HomeAssistant, freezer: Any) -> None:
    room = {ZONE_OPENING_ENTITY: WINDOW, ZONE_OPENING_PAUSE: True, ZONE_OPENING_OPEN_DELAY: 60}
    house = await _house(hass, freezer, room=room, temps=(COLD, COLD), before_enable=_window_open)
    await house.later(61)
    await house.recompute()
    assert house.shows()[0] == "off"
    assert house.row()["engage"] != "satisfied" or house.coord.openings.paused(house.coord.zones[0])
    await _more_targets(house)
    assert house.coord.openings.paused(house.coord.zones[0])
    assert house.parked_writes() == []


async def test_allow_dry_held_sends_no_parked_write(hass: HomeAssistant, freezer: Any) -> None:
    """A person's Dry on an Allow Dry room's head is left alone: no setpoint either."""
    head = ParkedHead("a", mode=HVACMode.DRY)
    house = await _house(hass, freezer, head=head, room={ZONE_ALLOW_DRY: True}, temps=(TARGET, TARGET))
    assert house.row()["dry"] == "held"
    await _more_targets(house)
    assert house.shows()[0] == "dry"
    assert house.parked_writes() == []


async def test_allow_dry_parked_for_heat_sends_no_setpoint_with_the_park(hass: HomeAssistant, freezer: Any) -> None:
    """Another room wins heat: the dry head is parked off, with the mode alone."""
    head = ParkedHead("a", mode=HVACMode.DRY)
    house = await _house(hass, freezer, head=head, room={ZONE_ALLOW_DRY: True})
    assert house.coord.data.state == "heat"
    assert house.shows()[0] == "off"
    assert ("set_hvac_mode", {"hvac_mode": "off"}) in house.sent()
    sent_with_the_park = house.sent()[: house.sent().index(("set_hvac_mode", {"hvac_mode": "off"})) + 1]
    assert all("hvac_mode" in data for _service, data in sent_with_the_park)


# ---------------------------------------------------------------------------
# Review fixes: a head that drops a write it showed; MXZ's own commands outside a delivery
# ---------------------------------------------------------------------------


class RevertHead(ParkedHead):
    """Shows a parked write at once, then its next poll shows the setpoint from before it.

    An integration that shows what it was sent before the unit confirms it, on a unit that
    drops a setpoint while off, would look like this. Invented; no head is known to.
    """

    def __init__(self, suffix: str) -> None:
        super().__init__(suffix)
        self.before: float | None = None

    async def async_set_temperature(self, **kwargs: Any) -> None:
        self.before = self._attr_native_target_temperature
        await super().async_set_temperature(**kwargs)

    def poll(self) -> None:
        if self.before is not None and self._attr_hvac_mode == HVACMode.OFF:
            self._attr_native_target_temperature = self.before
        self.async_write_ha_state()


async def test_a_head_that_shows_a_parked_write_then_drops_it_is_asked_twice(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """Half an hour of polls and room readings. Going back once may be a person setting the
    head back, so the target is sent once more; going back again stops the head: two
    writes, one warning, the target kept."""
    head = RevertHead("a")
    house = await _house(hass, freezer, head=head)
    assert house.parked_writes() == [_bare(TARGET)]
    for minute in range(30):
        head.poll()
        await hass.async_block_till_done()
        await house.later(60)
        await set_room(hass, SENSORS[0], TARGET + (0.1 if minute % 2 else 0.0))
        await house.later(1)
    assert house.parked_writes() == [_bare(TARGET), _bare(TARGET)]
    assert house.shows() == ("off", 74.3)
    _honest(house)
    assert _degraded(caplog) == []
    notes = _notes(caplog)
    assert len(notes) == 1 and "went back" in notes[0], notes
    # The head going back is not a person's change: the room's target is still 70.
    assert float(hass.states.get(house.eid("_primary_target")).state) == TARGET
    memory = house.coord._head_writes_record()[house.head.entity_id]["temperature"]
    assert all(copies == 0 for _value, copies in memory), memory
    # A new target is not sent either: the head is stopped until the next start.
    await house.target(66.0, temp=66.0)
    await house.recompute()
    assert house.parked_writes() == [_bare(TARGET), _bare(TARGET)]
    await house.reload()
    assert house.parked_writes()[-1] == _bare(66.0)


async def test_a_vane_kick_soon_after_a_parked_write_is_mxz_not_a_wake(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """A swing pick seconds after the head was synced: MXZ runs it in fan_only to move the vane."""
    house = await _house(hass, freezer)
    assert house.parked_writes() == [_bare(TARGET)]

    async def _vane(_call: Any) -> None:
        return None

    hass.services.async_register("select", "select_option", _vane)
    coord = house.coord
    coord._vane_kick_spinup = 0
    coord._vane_kick_apply = 0
    await house.later(3)
    await coord.async_apply_vane(house.head.entity_id, "select.invented_vane", "SWING")
    await hass.async_block_till_done()
    await house.later(1)
    assert ("set_hvac_mode", {"hvac_mode": "fan_only"}) in house.head.received
    assert house.shows()[0] == "off"
    assert _notes(caplog) == []
    # Still synced on the next target change: a schedule step of 1 °F, the room following.
    await house.later(60)
    await house.target(69.0, temp=69.0)
    assert house.parked_writes() == [_bare(TARGET), _bare(69.0)]
    assert _notes(caplog) == []


async def test_a_dry_pick_soon_after_a_parked_write_is_mxz_not_a_wake(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    house = await _house(hass, freezer, room={ZONE_ALLOW_DRY: True})
    assert house.parked_writes() == [_bare(TARGET)]
    await house.later(3)
    await hass.services.async_call(
        "climate", "set_hvac_mode",
        {"entity_id": house.eid("_primary_thermostat"), "hvac_mode": "dry"}, blocking=True,
    )
    await hass.async_block_till_done()
    await house.later(1)
    assert house.shows()[0] == "dry"
    assert _notes(caplog) == []


async def test_a_head_that_turns_on_well_after_each_parked_write_is_written_once_more_then_stopped(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """Accept changes made at the head off. A head that turns on 20 s after each write,
    outside the wake window, back at its old setpoint, and is parked again. A person pressing
    that setpoint looks the same, so the first time the target is sent once more; the second
    time the head is stopped with one warning. Two writes in all: no write-wake-park cycle,
    and a new target is not sent until the next start."""
    house = await _house(hass, freezer, options={CONF_ACCEPT_HEAD_CHANGES: False})
    assert house.parked_writes() == [_bare(TARGET)]
    for turn in range(5):
        await house.later(WAKE_WINDOW + 5)
        house.head.person(mode="heat", setpoint=23.5)
        await hass.async_block_till_done()
        await house.later(HELD)
        await house.recompute()
        await house.later(30)
        await house.recompute()
        assert house.shows() == ("off", 69.8 if turn == 0 else 74.3), (turn, house.shows())
        assert len(house.parked_writes()) == 2, (turn, house.parked_writes())
        assert len(_notes(caplog)) == (0 if turn == 0 else 1), (turn, _notes(caplog))
    assert "went back" in _notes(caplog)[0]
    await house.target(69.0, temp=69.0)
    assert house.parked_writes() == [_bare(TARGET), _bare(TARGET)]
    assert [mode for _data, mode in house._bare if mode != "off"] == []
    _honest(house)


async def _a_wall_run_that_moves_the_target(house: House, pressed: float, adopted: float, reached: float) -> int:
    """A person turns the synced parked head on at the wall and presses ``pressed`` °C, which
    becomes the room's target ``adopted``; the room then reaches ``reached`` and MXZ parks the
    head. Returns how many calls the head had received when the park went out."""
    await house.later(WAKE_WINDOW + 60)
    house.head.person(mode="heat", setpoint=pressed)
    await house.hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()
    assert (house.row()["target"], house.row()["target_source"]) == (adopted, "head")
    assert house.shows()[0] == "heat"
    await set_room(house.hass, SENSORS[0], reached)
    await house.recompute()
    assert house.shows()[0] == "off"
    return len(house.head.received)


@pytest.mark.parametrize(("pressed", "adopted", "reached"), [(22.0, 71.5, 72.0), (21.5, 70.5, 71.0)])
async def test_a_target_back_at_the_last_parked_value_after_a_wall_run_is_sent(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
    pressed: float, adopted: float, reached: float,
) -> None:
    """Review 2: the target was 70 and the parked head showed it; a person's run at the wall
    moved it to the setpoint they pressed; once MXZ has parked the head again, a schedule
    that moves the target back to 70 is sent, as any target change while parked is."""
    house = await _house(hass, freezer)
    assert house.parked_writes() == [_bare(TARGET)]
    parked = await _a_wall_run_that_moves_the_target(house, pressed, adopted, reached)
    # The head is parked showing the person's setpoint, which is the target: nothing to send.
    await house.later(30)
    await house.recompute()
    assert house.parked_writes() == [_bare(TARGET)]
    await house.target(TARGET)
    await house.later(30)
    await house.recompute()
    assert house.row()["target"] == TARGET
    assert house.shows() == ("off", 69.8)
    assert house.parked_writes() == [_bare(TARGET), _bare(TARGET)]
    # MXZ did not run the head after the park: the one bare setpoint is all that reached it.
    assert [(service, "hvac_mode" in data) for service, data in house.head.received[parked:]] == [
        ("set_temperature", False),
    ]
    assert _notes(caplog) == []
    # Honest state; at 72 the room wants cool and is a standoff loser, so not "satisfied".
    assert house.row()["command_status"] != "rejected"
    assert house.coord.last_update_success is True


async def test_a_target_moved_back_during_the_run_and_parked_is_sent(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """The same, with the schedule moving the target back to 70 while the head still runs at
    the person's 22.0 °C (adopted as 71.5), which leaves the room satisfied: MXZ parks it with
    the mode alone, and the parked head, showing 71.6, is sent 70 though no parked delivery
    ever had 71.5."""
    house = await _house(hass, freezer)
    assert house.parked_writes() == [_bare(TARGET)]
    await house.later(WAKE_WINDOW + 60)
    house.head.person(mode="heat", setpoint=22.0)
    await hass.async_block_till_done()
    await house.later(HELD)
    await set_room(hass, SENSORS[0], 71.0)
    await house.recompute()
    assert (house.row()["target"], house.row()["target_source"]) == (71.5, "head")
    assert house.shows() == ("heat", 71.6)
    parked = len(house.head.received)
    await house.target(TARGET)
    assert house.row()["engage"] == "satisfied"
    await house.later(30)
    await house.recompute()
    assert house.shows() == ("off", 69.8)
    assert house.parked_writes() == [_bare(TARGET), _bare(TARGET)]
    # The park, then the one bare setpoint (fan hand-backs left out).
    assert [
        (service, data.get("hvac_mode")) for service, data in house.head.received[parked:]
        if service != "set_fan_mode"
    ] == [("set_hvac_mode", "off"), ("set_temperature", None)]
    assert _notes(caplog) == []
    _honest(house)


# ---------------------------------------------------------------------------
# Review fix 3: a wall press while the room is in eco, a standby hold or a door/window pause
# ---------------------------------------------------------------------------

STANDBY = {
    CONF_INHIBIT_ENTITY: HOLD_SENSOR, CONF_INHIBIT_ACTIVE_STATE: "on",
    CONF_INHIBIT_ACTION: INHIBIT_ACTION_OFF,
}
PAUSING = {ZONE_OPENING_ENTITY: WINDOW, ZONE_OPENING_PAUSE: True, ZONE_OPENING_OPEN_DELAY: 60}


async def _state_house(hass: HomeAssistant, freezer: Any, state: str, head: Any = None) -> House:
    """A house whose parked head is synced to 70, with the option or room ``state`` needs."""
    if state == "standby":
        return await _house(hass, freezer, head=head, options=STANDBY)
    if state == "pause":
        hass.states.async_set(WINDOW, "off")
        return await _house(hass, freezer, head=head, room=PAUSING)
    return await _house(hass, freezer, head=head)


async def _enter(house: House, state: str) -> None:
    """Eco, a standby hold (off) or a door/window pause starts, and MXZ has acted on it."""
    hass = house.hass
    if state == "eco":
        await house.switch("_eco_idle", True)
    elif state == "standby":
        hass.states.async_set(HOLD_SENSOR, "on")
        await hass.async_block_till_done()
    else:
        hass.states.async_set(WINDOW, "on")
        await hass.async_block_till_done()
        await house.later(61)
        assert house.coord.openings.paused(house.coord.zones[0])
    await house.recompute()
    await house.later(30)
    await house.recompute()


async def _leave(house: House, state: str) -> None:
    """The state ends and MXZ has acted on it."""
    hass = house.hass
    if state == "eco":
        await house.switch("_eco_idle", False)
    elif state == "standby":
        hass.states.async_set(HOLD_SENSOR, "off")
        await hass.async_block_till_done()
    else:
        hass.states.async_set(WINDOW, "off")
        await hass.async_block_till_done()
        await house.later(120)
        assert not house.coord.openings.paused(house.coord.zones[0])
    await house.recompute()
    await house.later(30)
    await house.recompute()


async def _press_at_the_wall(house: House, setpoint: float = 22.0) -> None:
    """A person turns the parked head on at the wall and presses ``setpoint`` °C; MXZ turns
    it off again once the adopt hold has run."""
    house.head.person(mode="heat", setpoint=setpoint)
    await house.hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()


STATES = ["eco", "standby", "pause"]


@pytest.mark.parametrize("state", STATES)
async def test_a_wall_press_during_eco_a_standby_hold_or_a_pause_is_not_left_on_the_parked_head(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, state: str,
) -> None:
    """Review 3: synced at 70, the state starts, a person presses 72 at the wall; MXZ turns
    the head off and does not adopt the press. Once the state ends and the head is parked in
    an ordinary state again, it is sent the target once, so it no longer shows 72."""
    house = await _state_house(hass, freezer, state)
    assert house.parked_writes() == [_bare(TARGET)]
    assert house.shows() == ("off", 69.8)
    await house.later(WAKE_WINDOW + 60)
    await _enter(house, state)
    await _press_at_the_wall(house)
    # The head is off again and the press is not the target.
    assert house.row()["target"] == TARGET
    assert house.shows()[0] == "off"
    if state == "pause":
        # A person's change at the head takes the room over from the pause until the window
        # reads closed (``OpeningPause.take_over``): the room is parked as any satisfied room,
        # and that park is the one that sends the target.
        assert not house.coord.openings.paused(house.coord.zones[0])
        assert house.shows() == ("off", 69.8)
        assert house.parked_writes() == [_bare(TARGET), _bare(TARGET)]
    else:
        # Eco and the standby hold still hold: no parked write goes while they do.
        assert house.shows() == ("off", 71.6)
        assert house.parked_writes() == [_bare(TARGET)]
    # The schedule sets the target it already had (the reviewer's probe does this).
    await house.target(TARGET)
    await house.later(30)
    await house.recompute()
    assert len(house.parked_writes()) == (2 if state == "pause" else 1)
    await _leave(house, state)
    assert house.row()["target"] == TARGET
    assert house.shows() == ("off", 69.8)
    assert house.parked_writes() == [_bare(TARGET), _bare(TARGET)]
    # No bare setpoint ever went to a head that was not off.
    assert [mode for _data, mode in house._bare if mode != "off"] == []
    # Twenty minutes of room readings and computes add nothing.
    received = len(house.head.received)
    for minute in range(20):
        await house.later(60)
        await set_room(hass, SENSORS[0], TARGET + (0.1 if minute % 2 else 0.0))
        await house.recompute()
    assert house.head.received[received:] == []
    memory = house.coord._head_writes_record()[house.head.entity_id]["temperature"]
    assert all(copies == 0 for _value, copies in memory), memory
    assert _notes(caplog) == []
    assert _degraded(caplog) == []
    _honest(house)


@pytest.mark.parametrize("state", STATES)
async def test_a_head_left_at_the_target_through_the_state_is_sent_nothing_after_it(
    hass: HomeAssistant, freezer: Any, state: str,
) -> None:
    """No press: the head still shows the target when the state ends, so nothing is sent."""
    house = await _state_house(hass, freezer, state)
    assert house.parked_writes() == [_bare(TARGET)]
    await house.later(WAKE_WINDOW + 60)
    await _enter(house, state)
    await _leave(house, state)
    assert house.shows() == ("off", 69.8)
    assert house.parked_writes() == [_bare(TARGET)]


@pytest.mark.parametrize("state", STATES)
async def test_an_ignoring_head_is_still_stopped_once_however_often_the_state_comes_and_goes(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, state: str,
) -> None:
    """A head that never shows a parked write: the state ending does not let the same unshown
    write go again, and it is stopped at the echo timeout with one warning."""
    head = ParkedHead("a")
    head.parked = "ignore"
    house = await _state_house(hass, freezer, state, head=head)
    assert house.parked_writes() == [_bare(TARGET)]
    for _ in range(3):
        await _enter(house, state)
        await _leave(house, state)
    assert house.parked_writes() == [_bare(TARGET)]
    assert len(_notes(caplog)) == 1
    assert _degraded(caplog) == []
    memory = house.coord._head_writes_record()[house.head.entity_id]["temperature"]
    assert sum(copies for _value, copies in memory) == 0, memory
    _honest(house)


async def test_a_head_that_drops_a_shown_write_is_still_stopped_once_across_eco(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """Shown, then dropped while eco held: the first parked delivery after eco sends the
    target once more (a person may have set the head back). Dropped again while eco held:
    the first parked delivery after that eco stops the head, with one warning and no third
    write, however often eco comes and goes."""
    head = RevertHead("a")
    house = await _house(hass, freezer, head=head)
    assert house.parked_writes() == [_bare(TARGET)]
    await house.later(WAKE_WINDOW + 60)
    for count in (2, 2):
        await _enter(house, "eco")
        head.poll()
        await hass.async_block_till_done()
        assert house.shows() == ("off", 74.3)
        await _leave(house, "eco")
        assert len(house.parked_writes()) == count
    for _ in range(3):
        await _enter(house, "eco")
        await _leave(house, "eco")
    assert house.parked_writes() == [_bare(TARGET), _bare(TARGET)]
    assert house.shows() == ("off", 74.3)
    notes = _notes(caplog)
    assert len(notes) == 1 and "went back" in notes[0], notes
    assert _degraded(caplog) == []


async def test_a_late_waking_head_is_stopped_the_second_time_and_eco_spells_add_nothing(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """Accept changes made at the head off. A head that turns on at its old setpoint 20 s
    after every parked write: the first time it is sent the target once more, the second
    time it is stopped with one warning, and neither ticks nor eco spells that come and go
    send it anything after that."""
    house = await _house(hass, freezer, options={CONF_ACCEPT_HEAD_CHANGES: False})
    assert house.parked_writes() == [_bare(TARGET)]
    for spell in range(3):
        await house.later(WAKE_WINDOW + 5)
        await _press_at_the_wall(house, 23.5)
        for _ in range(5):
            await house.later(60)
            await house.recompute()
        assert len(house.parked_writes()) == 2, (spell, house.parked_writes())
        assert house.shows() == ("off", 69.8 if spell == 0 else 74.3), (spell, house.shows())
        await _enter(house, "eco")
        await _leave(house, "eco")
        assert len(house.parked_writes()) == 2
        assert len(_notes(caplog)) == (0 if spell == 0 else 1), (spell, _notes(caplog))
    assert [mode for _data, mode in house._bare if mode != "off"] == []
    assert _degraded(caplog) == []


# ---------------------------------------------------------------------------
# Review 4: states whose head gets no delivery at all (Coordinator enable off, a disabled
# hands-off room, Allow Dry held at the wall) also end the parked spell
# ---------------------------------------------------------------------------


def _resynced_and_quiet(house: House, caplog: pytest.LogCaptureFixture) -> None:
    """One more parked write of the target, never to a head that was not off; no warning,
    no buildup, no degraded zone, and the press was not adopted."""
    assert house.row()["target"] == TARGET
    assert house.shows() == ("off", 69.8), (house.shows(), house.parked_writes())
    assert house.parked_writes() == [_bare(TARGET), _bare(TARGET)]
    assert [mode for _data, mode in house._bare if mode != "off"] == []
    memory = house.coord._head_writes_record().get(house.head.entity_id, {}).get("temperature", [])
    assert all(copies == 0 for _value, copies in memory), memory
    assert _notes(caplog) == []
    assert _degraded(caplog) == []


async def _twenty_quiet_minutes(house: House) -> None:
    """Twenty minutes of room readings and computes send the parked head nothing."""
    received = len(house.head.received)
    for minute in range(20):
        await house.later(60)
        await set_room(house.hass, SENSORS[0], TARGET + (0.1 if minute % 2 else 0.0))
        await house.recompute()
    assert house.head.received[received:] == []


@pytest.mark.parametrize("turn_off_at_wall", [True, False])
async def test_r4_coordinator_off_wall_press_then_coordinator_on(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, turn_off_at_wall: bool,
) -> None:
    """Default settings. Synced at 70, Coordinator enable goes off, a person runs the head at
    72 (not adopted: the heads are theirs), then Coordinator enable goes back on while the room
    is satisfied. Nothing is written while it is off; once it is back on and the head is parked
    off, the head is sent the target once."""
    house = await _house(hass, freezer)
    assert house.parked_writes() == [_bare(TARGET)]
    assert house.shows() == ("off", 69.8)
    await house.later(WAKE_WINDOW + 60)
    await house.switch("_coordinator_enable", False)
    await house.recompute()
    await house.later(30)
    await house.recompute()
    received = len(house.head.received)
    house.head.person(mode="heat", setpoint=22.0)
    await hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()
    assert house.row()["target"] == TARGET
    if turn_off_at_wall:
        house.head.person(mode="off")
        await hass.async_block_till_done()
        await house.later(30)
        await house.recompute()
    # While the coordinator is off, the head is not written at all.
    for _ in range(5):
        await house.later(60)
        await house.recompute()
    assert house.head.received[received:] == []
    assert house.parked_writes() == [_bare(TARGET)]
    await house.switch("_coordinator_enable", True)
    await house.recompute()
    await house.later(30)
    await house.recompute()
    await house.later(30)
    await house.recompute()
    _resynced_and_quiet(house, caplog)
    await _twenty_quiet_minutes(house)
    assert house.parked_writes() == [_bare(TARGET), _bare(TARGET)]
    _honest(house)


@pytest.mark.parametrize("turn_off_at_wall", [True, False])
@pytest.mark.parametrize("accept", [True, False])
async def test_r4_hands_off_disabled_room_wall_press_then_reenable(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
    turn_off_at_wall: bool, accept: bool,
) -> None:
    """A hands-off room ("Let its own remote run it while disabled") synced at 70 is disabled
    while its head is already off (no delivery: it lands and is released), a person runs the
    head at 72 (not adopted), and the room is enabled again while satisfied. Nothing is written
    while it is disabled; once it is parked off again, the head is sent the target once."""
    house = await _house(
        hass, freezer, room={ZONE_HANDS_OFF: True}, options={CONF_ACCEPT_HEAD_CHANGES: accept},
    )
    assert house.parked_writes() == [_bare(TARGET)]
    assert house.shows() == ("off", 69.8)
    await house.later(WAKE_WINDOW + 60)
    await house.switch("_primary_enable", False)
    await house.recompute()
    await house.later(30)
    await house.recompute()
    assert house.row()["hands_off"] == "released"
    received = len(house.head.received)
    house.head.person(mode="heat", setpoint=22.0)
    await hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()
    assert house.row()["target"] == TARGET
    assert house.shows() == ("heat", 71.6)
    if turn_off_at_wall:
        house.head.person(mode="off")
        await hass.async_block_till_done()
        await house.later(30)
        await house.recompute()
        assert house.shows() == ("off", 71.6)
    # While the room is disabled and handed back, the head is not written at all.
    for _ in range(5):
        await house.later(60)
        await house.recompute()
    assert house.head.received[received:] == []
    await house.switch("_primary_enable", True)
    await house.recompute()
    await house.later(30)
    await house.recompute()
    await house.later(30)
    await house.recompute()
    _resynced_and_quiet(house, caplog)
    await _twenty_quiet_minutes(house)
    assert house.parked_writes() == [_bare(TARGET), _bare(TARGET)]
    _honest(house)


async def test_r4_allow_dry_wall_press_then_off(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """Default settings, an Allow Dry room in a cooling house, synced at 70. A person switches
    the head to Dry at 72 at the wall (held: not adopted, nothing written), then back off. The
    head is sent the target once; a second Dry spell at the target sends nothing more."""
    house = await _house(hass, freezer, room={ZONE_ALLOW_DRY: True}, temps=(TARGET, HOT + 4))
    assert house.coord.data.state == "cool"
    assert house.parked_writes() == [_bare(TARGET)]
    assert house.shows() == ("off", 69.8)
    await house.later(WAKE_WINDOW + 60)
    received = len(house.head.received)
    house.head.person(mode="dry", setpoint=22.0)
    await hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()
    assert house.row()["dry"] == "held"
    assert house.row()["target"] == TARGET
    # While Dry is held, the head is not written at all.
    for _ in range(5):
        await house.later(60)
        await house.recompute()
    assert house.head.received[received:] == []
    house.head.person(mode="off")
    await hass.async_block_till_done()
    await house.later(30)
    await house.recompute()
    await house.later(30)
    await house.recompute()
    _resynced_and_quiet(house, caplog)
    await _twenty_quiet_minutes(house)
    # Dry again at the target it shows, and off: the head already shows it, so nothing goes.
    house.head.person(mode="dry")
    await hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()
    house.head.person(mode="off")
    await hass.async_block_till_done()
    await house.later(30)
    await house.recompute()
    await _twenty_quiet_minutes(house)
    assert house.parked_writes() == [_bare(TARGET), _bare(TARGET)]
    assert _notes(caplog) == []


@pytest.mark.parametrize(
    ("why", "excused"),
    [
        *((why, True) for why in ("coordinator_off", "landed", "handback", "dry")),
        *(
            (other, False)
            for other in ("vane_kick", "settling", "unavailable", "standby", "not_ready", "retired", None)
        ),
    ],
)
async def test_only_a_state_that_wants_no_setpoint_excuses_a_run_at_the_old_setpoint(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
    why: str | None, excused: bool,
) -> None:
    """Accept changes made at the head off. A person runs the synced head at its old setpoint
    (74.3) once: the target is sent once more, and that was the head's one benefit of the
    doubt. The apply then skips the head for ``why`` and the person runs it at 74.3 again.
    One of the four reasons that mean the room wants no setpoint of the head makes the run
    the person's: the target is sent once more, with no warning, and the head is not stopped.
    For any other reason the run is in doubt a second time, and the head is stopped with one
    warning and sent nothing."""
    house = await _house(hass, freezer, options={CONF_ACCEPT_HEAD_CHANGES: False})
    assert house.parked_writes() == [_bare(TARGET)]
    await house.later(WAKE_WINDOW + 5)
    await _press_at_the_wall(house, 23.5)
    await house.later(60)
    await house.recompute()
    assert house.shows() == ("off", 69.8)
    assert house.parked_writes() == [_bare(TARGET), _bare(TARGET)]
    assert _notes(caplog) == []
    await house.later(WAKE_WINDOW + 60)
    house.coord.heads.undelivered(house.head.entity_id, why)
    await _press_at_the_wall(house, 23.5)
    await house.later(60)
    await house.recompute()
    if excused:
        assert house.shows() == ("off", 69.8)
        assert house.parked_writes() == [_bare(TARGET)] * 3
        assert _notes(caplog) == []
        # Still not stopped: a schedule change is sent.
        await house.target(69.0, temp=69.0)
        assert house.parked_writes()[-1] == _bare(69.0)
    else:
        assert house.shows() == ("off", 74.3)
        assert house.parked_writes() == [_bare(TARGET)] * 2
        notes = _notes(caplog)
        assert len(notes) == 1 and "went back" in notes[0], notes
        await house.target(69.0, temp=69.0)
        assert house.parked_writes() == [_bare(TARGET)] * 2
    assert _degraded(caplog) == []
    _honest(house)


# ---------------------------------------------------------------------------
# Review fix 4, second part: a press MXZ does not adopt in an ordinary parked spell, a press
# soon after a parked write, and a head back from a dropout at another setpoint
# ---------------------------------------------------------------------------


async def test_a_press_turned_back_off_before_it_is_adopted_is_replaced_with_the_target(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """Default settings. A person turns the synced head on at 72 and back off 2 s later,
    before the adopt hold: not adopted, so the head is off showing 72. It is sent the target
    once, and nothing after."""
    house = await _house(hass, freezer)
    assert house.parked_writes() == [_bare(TARGET)]
    await house.later(WAKE_WINDOW + 60)
    house.head.person(mode="heat", setpoint=22.0)
    await hass.async_block_till_done()
    await house.later(2)
    house.head.person(mode="off")
    await hass.async_block_till_done()
    await house.later(HELD + 30)
    await house.recompute()
    _resynced_and_quiet(house, caplog)
    await _twenty_quiet_minutes(house)
    assert house.parked_writes() == [_bare(TARGET), _bare(TARGET)]
    _honest(house)


@pytest.mark.parametrize("mode", ["fan_only", "auto"])
async def test_a_press_in_fan_only_or_auto_is_replaced_with_the_target(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, mode: str,
) -> None:
    """Default settings. A person sets the synced head to fan_only or auto at 72. Neither is
    adopted, and MXZ puts the head back off; it is then sent the target once."""
    house = await _house(hass, freezer)
    assert house.parked_writes() == [_bare(TARGET)]
    await house.later(WAKE_WINDOW + 60)
    house.head.person(mode=mode, setpoint=22.0)
    await hass.async_block_till_done()
    await house.later(BAND_DRIFT_DELAY + 5)
    await house.recompute()
    await house.later(30)
    await house.recompute()
    # auto is healed after the band-drift wait, and that heal is logged; it is not a warning
    # about parked setpoints (the invented head's id has "parked" in it).
    heals = [note for note in _notes(caplog) if note.startswith("MXZ heal:")]
    assert len(heals) == (1 if mode == "auto" else 0), heals
    assert all("band drift, reported auto" in note for note in heals)
    for entry in list(caplog.records):
        if entry.getMessage() in heals:
            caplog.records.remove(entry)
    _resynced_and_quiet(house, caplog)
    await _twenty_quiet_minutes(house)
    assert house.parked_writes() == [_bare(TARGET), _bare(TARGET)]
    assert _notes(caplog) == []
    _honest(house)


async def test_with_accept_off_each_wall_press_is_replaced_with_the_target(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """Accept changes made at the head off: MXZ is the only writer. A person runs the synced
    head at 72, then later at 72.5 and at 72 again; each run is written over and the parked
    head is sent the target once after each, and nothing in between."""
    house = await _house(hass, freezer, options={CONF_ACCEPT_HEAD_CHANGES: False})
    assert house.parked_writes() == [_bare(TARGET)]
    await house.later(WAKE_WINDOW + 60)
    await _press_at_the_wall(house, 22.0)
    await house.later(30)
    await house.recompute()
    _resynced_and_quiet(house, caplog)
    await _twenty_quiet_minutes(house)
    for count, pressed in ((3, 22.5), (4, 22.0)):
        await _press_at_the_wall(house, pressed)
        await house.later(30)
        await house.recompute()
        assert house.row()["target"] == TARGET
        assert house.shows() == ("off", 69.8), (pressed, house.shows())
        assert house.parked_writes() == [_bare(TARGET)] * count
        await _twenty_quiet_minutes(house)
    assert [mode for _data, mode in house._bare if mode != "off"] == []
    assert _notes(caplog) == []
    assert _degraded(caplog) == []
    _honest(house)


async def _second_press_after_the_take_over_write(house: House, gap: int) -> None:
    """Default settings, the window open and the room paused. A person turns the head on at
    22.0 °C; that takes the room over, MXZ parks the head and sends it 70. ``gap`` seconds after
    that write the person turns it on at 22.0 °C again and leaves it on."""
    await house.later(WAKE_WINDOW + 60)
    await _enter(house, "pause")
    await _press_at_the_wall(house, 22.0)
    assert house.shows() == ("off", 69.8)
    assert house.parked_writes() == [_bare(TARGET), _bare(TARGET)]
    await house.later(gap)
    house.head.person(mode="heat", setpoint=22.0)
    await house.hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()


@pytest.mark.parametrize("gap", [5, 20])
async def test_a_second_press_soon_after_the_take_over_write_is_a_person_not_a_wake(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, gap: int,
) -> None:
    """Review 4 check: the second press, inside or outside the 15 s after the take-over write,
    is handled as any press while the room is taken over: adopted, and no warning. The head
    is not stopped: once it is parked, a schedule change is sent."""
    hass.states.async_set(WINDOW, "off")
    house = await _house(hass, freezer, room=PAUSING)
    assert house.parked_writes() == [_bare(TARGET)]
    await _second_press_after_the_take_over_write(house, gap)
    assert (house.row()["target"], house.row()["target_source"]) == (71.5, "head")
    assert _notes(caplog) == []
    # The room reaches 72 and MXZ parks the head; the window closes; the schedule sets 68.
    await set_room(hass, SENSORS[0], 72.0)
    await house.recompute()
    await house.later(60)
    await house.recompute()
    await _leave(house, "pause")
    written = len(house.parked_writes())
    await house.target(68.0, temp=68.0)
    for _ in range(10):
        await house.later(60)
        await house.recompute()
    assert house.row()["target"] == 68.0
    assert house.row()["engage"] == "satisfied"
    assert house.shows() == ("off", 68.0)
    assert house.parked_writes()[written:] == [_bare(68.0)]
    assert [mode for _data, mode in house._bare if mode != "off"] == []
    assert _notes(caplog) == []
    assert _degraded(caplog) == []
    _honest(house)


async def test_a_head_back_from_a_dropout_at_another_setpoint_is_sent_the_target(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """Accept changes made at the head off. The synced head drops out, and comes back off
    showing 72 (someone set it while it was away). It is sent the target once."""
    house = await _house(hass, freezer, options={CONF_ACCEPT_HEAD_CHANGES: False})
    assert house.parked_writes() == [_bare(TARGET)]
    await house.later(WAKE_WINDOW + 60)
    house.head._attr_available = False
    house.head.async_write_ha_state()
    await hass.async_block_till_done()
    await house.later(30)
    house.head._attr_available = True
    house.head.person(setpoint=22.0)
    # Read as it comes back, before the compute its report asks for can run and send the
    # target (which may run inside the next wait).
    assert house.shows() == ("off", 71.6)
    await hass.async_block_till_done()
    await house.later(30)
    await house.recompute()
    _resynced_and_quiet(house, caplog)
    await _twenty_quiet_minutes(house)
    assert house.parked_writes() == [_bare(TARGET), _bare(TARGET)]
    _honest(house)


async def _dropout_back_at(house: House, setpoint: float) -> None:
    """The head drops out for 30 s and comes back off showing ``setpoint`` °C; then twenty
    minutes of readings and computes."""
    house.head._attr_available = False
    house.head.async_write_ha_state()
    await house.hass.async_block_till_done()
    await house.later(30)
    house.head._attr_available = True
    house.head.person(setpoint=setpoint)
    await house.hass.async_block_till_done()
    for minute in range(20):
        await house.later(60)
        await set_room(house.hass, SENSORS[0], house.row()["target"] + (0.1 if minute % 2 else 0.0))
        await house.recompute()


async def test_a_head_back_from_a_dropout_at_its_setpoint_from_before_the_write_is_resent_once(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """The negative of the one above: back at 74.3, the setpoint it had before MXZ's write. A
    person may have set it while it was away, so the target is sent once more. A head that
    comes back at 74.3 again after that one may be going back by itself: it is stopped with one
    warning, and a new target is not sent."""
    house = await _house(hass, freezer, options={CONF_ACCEPT_HEAD_CHANGES: False})
    assert house.parked_writes() == [_bare(TARGET)]
    await house.later(WAKE_WINDOW + 60)
    await _dropout_back_at(house, 23.5)
    assert house.parked_writes() == [_bare(TARGET), _bare(TARGET)]
    assert house.shows() == ("off", 69.8)
    assert _notes(caplog) == []
    await _dropout_back_at(house, 23.5)
    assert house.parked_writes() == [_bare(TARGET), _bare(TARGET)]
    assert house.shows() == ("off", 74.3)
    notes = _notes(caplog)
    assert len(notes) == 1 and "went back" in notes[0], notes
    await house.target(69.0, temp=69.0)
    assert house.parked_writes() == [_bare(TARGET), _bare(TARGET)]
    assert _degraded(caplog) == []


def _f(celsius: float) -> float:
    """A °C setpoint as the head shows it in this °F house, to a tenth."""
    return round(celsius * 9 / 5 + 32, 1)


class ShowThenWakeHead(ParkedHead):
    """Shows each parked write while off, and is turned on 5 s later in heat at the setpoint
    it had before the write (``before``). Invented; no head is known to."""

    def __init__(self, suffix: str) -> None:
        super().__init__(suffix)
        self.before: float | None = None

    async def async_set_temperature(self, **kwargs: Any) -> None:
        if kwargs.get("hvac_mode") is None and self._attr_hvac_mode == HVACMode.OFF:
            self.before = self._attr_native_target_temperature
        await super().async_set_temperature(**kwargs)


async def _show_then_wake(house: House, head: ShowThenWakeHead, values: tuple[float, ...]) -> None:
    """The schedule sets each of ``values`` in turn, with half an hour of readings and computes
    after each; 5 s after every parked write the head is turned on in heat at the setpoint it
    had before that write."""
    hass = house.hass
    seen = len(house.parked_writes())
    for value in values:
        await house.target(value, temp=value)
        for minute in range(30):
            if len(house.parked_writes()) > seen:
                seen = len(house.parked_writes())
                await house.later(5)
                head.person(mode="heat", setpoint=head.before)
                await hass.async_block_till_done()
            await house.later(60)
            await set_room(hass, SENSORS[0], value + (0.1 if minute % 2 else 0.0))
            await house.recompute()


async def test_a_head_that_turns_on_at_its_old_setpoint_soon_after_each_shown_write_is_stopped_the_second_time(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """Accept off. A head that shows each parked write and turns on 5 s later at its old
    setpoint. The first time is what a person pressing that setpoint back does (the
    second-press test), so it is not a wake: the head is parked and sent the target once more.
    The second time it is a wake: one warning, the head parked off again, no more parked
    writes, not even for a new target."""
    head = ShowThenWakeHead("a")
    house = await _house(hass, freezer, head=head, options={CONF_ACCEPT_HEAD_CHANGES: False})
    assert house.parked_writes() == [_bare(TARGET)]
    await house.later(WAKE_WINDOW + 60)
    await _show_then_wake(house, head, (69.0, 68.0))
    assert house.parked_writes() == [_bare(TARGET), _bare(69.0), _bare(69.0)]
    assert house.shows() == ("off", _f(_latched((70.0 - 32) * 5 / 9)))
    notes = _notes(caplog)
    assert len(notes) == 1 and "turned on" in notes[0], notes
    assert house.row()["target"] == 68.0
    assert [mode for _data, mode in house._bare if mode != "off"] == []
    assert _degraded(caplog) == []
    _honest(house)


# ---------------------------------------------------------------------------
# Review fix 5: what a person can also do is a person's the first time, and stops the head
# the second time; a press at the setpoint from before MXZ's last write is not left on the head
# ---------------------------------------------------------------------------


def _copies(house: House) -> int:
    """The copies MXZ's write memory still counts for the parked head's setpoint."""
    memory = house.coord._head_writes_record().get(house.head.entity_id, {}).get("temperature", [])
    return sum(copies for _value, copies in memory)


def _only_off_bare(house: House) -> None:
    assert [mode for _data, mode in house._bare if mode != "off"] == []


async def _unadopted_press(house: House, kind: str, setpoint: float) -> None:
    """A press at ``setpoint`` °C that MXZ does not adopt (default settings): turned back off
    within 2 s, or made in fan_only, auto or dry; MXZ has acted on it."""
    hass = house.hass
    if kind == "short_press":
        house.head.person(mode="heat", setpoint=setpoint)
        await hass.async_block_till_done()
        await house.later(2)
        house.head.person(mode="off")
        await hass.async_block_till_done()
        await house.later(HELD + 30)
        await house.recompute()
    else:
        house.head.person(mode=kind, setpoint=setpoint)
        await hass.async_block_till_done()
        await house.later(BAND_DRIFT_DELAY + 5)
        await house.recompute()
        await house.later(30)
        await house.recompute()


def _drop_heals(caplog: pytest.LogCaptureFixture) -> None:
    """Take MXZ's own band-drift heal lines out of the log: the invented head's id has
    "parked" in it, and they are not warnings about parked setpoints."""
    for entry in list(caplog.records):
        if entry.getMessage().startswith("MXZ heal:"):
            caplog.records.remove(entry)


@pytest.mark.parametrize("kind", ["short_press", "fan_only", "auto", "dry"])
async def test_an_unadopted_press_at_the_setpoint_from_before_the_write_is_replaced(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, kind: str,
) -> None:
    """Default settings. The head started at 23.5 °C (74.3) and was synced to 70. An hour
    later a person makes a press MXZ does not adopt at 23.5 °C, the setpoint from before the
    write: it is replaced with the target, with no warning."""
    house = await _house(hass, freezer)
    assert house.parked_writes() == [_bare(TARGET)]
    await house.later(3600)
    await _unadopted_press(house, kind, 23.5)
    _drop_heals(caplog)
    assert house.row()["target"] == TARGET
    assert house.shows() == ("off", 69.8), (house.shows(), house.parked_writes())
    assert house.parked_writes() == [_bare(TARGET), _bare(TARGET)]
    assert _notes(caplog) == []
    _only_off_bare(house)
    assert _copies(house) == 0


@pytest.mark.parametrize("kind", ["short_press", "fan_only", "auto"])
async def test_the_same_unadopted_press_twice_is_replaced_each_time(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, kind: str,
) -> None:
    """Default settings. A press at 22.0 °C that MXZ does not adopt is replaced with the
    target; the replacing write went out over 71.6, so the same press an hour later is at the
    setpoint from before that write. It is replaced too."""
    house = await _house(hass, freezer)
    assert house.parked_writes() == [_bare(TARGET)]
    for attempt in (1, 2):
        await house.later(3600)
        await _unadopted_press(house, kind, 22.0)
        assert house.row()["target"] == TARGET
        assert house.shows() == ("off", 69.8), (attempt, house.shows(), house.parked_writes())
        assert len(house.parked_writes()) == 1 + attempt
    _drop_heals(caplog)
    assert _notes(caplog) == []
    _only_off_bare(house)


async def test_with_accept_off_the_same_press_twice_is_replaced_each_time(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """Accept off. A press at 22.0 °C an hour after the sync, and the same press an hour after
    that: each is replaced with the target."""
    house = await _house(hass, freezer, options={CONF_ACCEPT_HEAD_CHANGES: False})
    assert house.parked_writes() == [_bare(TARGET)]
    for attempt in (1, 2):
        await house.later(3600)
        await _press_at_the_wall(house, 22.0)
        await house.later(30)
        await house.recompute()
        assert house.row()["target"] == TARGET
        assert house.shows() == ("off", 69.8), (attempt, house.shows())
        assert len(house.parked_writes()) == 1 + attempt
    assert _notes(caplog) == []
    _only_off_bare(house)
    assert _copies(house) == 0


async def test_a_press_above_the_clamp_band_twice_is_replaced_each_time(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """The clamp band tops out at 77 and so does the target. A press at 27.0 °C (80.6) is
    held to 77, so the target does not move; the head is sent 77 after each of two such
    presses an hour apart."""
    house = await _house(hass, freezer, options={CONF_CLAMP_MAX: 77.0}, temps=(77.0, COLD))
    await house.target(77.0, temp=77.0)
    await house.later(30)
    await house.recompute()
    assert house.shows() == ("off", 77.0)
    for attempt in (1, 2):
        await house.later(3600)
        await _press_at_the_wall(house, 27.0)
        await house.later(30)
        await house.recompute()
        assert house.row()["target"] == 77.0
        assert house.shows() == ("off", 77.0), (attempt, house.shows(), house.parked_writes())
    assert _notes(caplog) == []
    _only_off_bare(house)


async def _dual(house: House) -> None:
    await _set_target(house.hass, house.eid("_primary_target_low"), 66)
    await _set_target(house.hass, house.eid("_primary_target_high"), 74)


async def test_a_dual_setpoint_head_pressed_back_to_cool_to_after_a_flip_to_heat_is_replaced(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """Default settings, Heat to 66 and Cool to 74. The house cools (the head shows 74.3), then
    heats (sent 66 over 74.3). An hour later a person turns the head on in cool at 23.5 °C,
    which is Cool to already: nothing to adopt, and MXZ parks it. It is sent Heat to again."""
    house = await _house(
        hass, freezer, room={ZONE_DUAL_SETPOINT: True}, temps=(70.0, HOT + 4), before_enable=_dual,
    )
    assert house.coord.data.state == "cool"
    assert house.shows() == ("off", 74.3)
    await set_room(hass, SENSORS[1], COLD)
    await house.recompute()
    assert house.coord.data.state == "heat"
    assert house.shows() == ("off", 66.2)
    await house.later(3600)
    house.head.person(mode="cool", setpoint=23.5)
    await hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()
    await house.later(30)
    await house.recompute()
    assert house.coord.data.state == "heat"
    assert house.shows() == ("off", 66.2), (house.shows(), house.parked_writes())
    assert _notes(caplog) == []
    _only_off_bare(house)


async def test_a_dual_setpoint_standoff_loser_pressed_to_cool_to_twice_is_replaced(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """Default settings, Heat to 66 and Cool to 74, held in heat by the mode-change hold. A
    press in cool at 22.0 °C makes Cool to 72, and the parked head is sent Heat to over 71.6.
    The same press an hour later moves nothing; the head is sent Heat to again."""
    house = await _house(
        hass, freezer, room={ZONE_DUAL_SETPOINT: True}, options={CONF_MODE_HYSTERESIS: 600},
        temps=(70.0, COLD), before_enable=_dual,
    )
    assert house.coord.data.state == "heat"
    assert house.shows() == ("off", 66.2)
    for attempt in (1, 2):
        await house.later(3600)
        house.head.person(mode="cool", setpoint=22.0)
        await hass.async_block_till_done()
        await house.later(HELD)
        await house.recompute()
        await house.later(30)
        await house.recompute()
        assert house.coord.data.state == "heat"
        assert house.shows() == ("off", 66.2), (attempt, house.shows(), house.parked_writes())
    assert _notes(caplog) == []
    _only_off_bare(house)


async def test_a_head_back_from_a_dropout_hours_later_at_its_old_setpoint_is_sent_the_target(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """Default settings. Synced from 74.3 to 70; an hour later the head drops out and comes
    back off at 23.5 °C (74.3), as a unit that restores an older setpoint might. It is sent
    the target, with no warning."""
    house = await _house(hass, freezer)
    assert house.shows() == ("off", 69.8)
    await house.later(3600)
    await _dropout_back_at(house, 23.5)
    assert house.shows() == ("off", 69.8), (house.shows(), house.parked_writes())
    assert house.parked_writes() == [_bare(TARGET), _bare(TARGET)]
    assert _notes(caplog) == []


async def test_a_dropout_inside_the_wake_window_does_not_make_a_second_press_a_wake(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """The second-press case with a 3 s dropout between the take-over write and the press: the
    head had shown the write, so the press is a person's and nothing is stopped. (A report
    straight out of unavailable is never adopted; that is MXZ's rule for a head reloading.)
    Once the window closes, a schedule change is sent."""
    hass.states.async_set(WINDOW, "off")
    house = await _house(hass, freezer, room=PAUSING)
    await house.later(WAKE_WINDOW + 60)
    await _enter(house, "pause")
    await _press_at_the_wall(house, 22.0)
    assert house.shows() == ("off", 69.8)
    assert house.parked_writes() == [_bare(TARGET), _bare(TARGET)]
    await house.later(2)
    house.head._attr_available = False
    house.head.async_write_ha_state()
    await hass.async_block_till_done()
    await house.later(3)
    house.head._attr_available = True
    house.head.person(mode="heat", setpoint=22.0)
    await hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()
    assert _notes(caplog) == []
    await _leave(house, "pause")
    await house.target(68.0, temp=68.0)
    for _ in range(5):
        await house.later(60)
        await house.recompute()
    assert house.shows() == ("off", 68.0), (house.shows(), house.parked_writes())
    assert house.parked_writes()[-1] == _bare(68.0)
    assert _notes(caplog) == []
    _only_off_bare(house)


async def test_a_run_at_the_written_value_while_the_coordinator_is_off_is_not_a_drop(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """Synced from 74.3 to 70. With Coordinator enable off, a person runs the head at 21.0 °C
    (the written value), turns it off, and then sets the off head to 23.5 °C (74.3). Once
    Coordinator enable is on again, the head is sent the target: no warning, not stopped."""
    house = await _house(hass, freezer)
    assert house.shows() == ("off", 69.8)
    await house.later(WAKE_WINDOW + 60)
    await house.switch("_coordinator_enable", False)
    await house.recompute()
    house.head.person(mode="heat", setpoint=21.0)
    await hass.async_block_till_done()
    await house.later(30)
    house.head.person(mode="off", setpoint=21.0)
    await hass.async_block_till_done()
    await house.later(30)
    house.head.person(mode="off", setpoint=23.5)
    await hass.async_block_till_done()
    await house.switch("_coordinator_enable", True)
    await house.recompute()
    await house.later(30)
    await house.recompute()
    assert _notes(caplog) == []
    assert house.shows() == ("off", 69.8), (house.shows(), house.parked_writes())
    assert house.parked_writes() == [_bare(TARGET), _bare(TARGET)]
    # Not stopped, and the run while the coordinator was off used no benefit of the doubt: a
    # later press back at the old setpoint that MXZ does not adopt (turned back off within
    # 2 s) is replaced with no warning; only the next one stops the head.
    await house.later(3600)
    await _unadopted_press(house, "short_press", 23.5)
    assert house.shows() == ("off", 69.8)
    assert house.parked_writes() == [_bare(TARGET)] * 3
    assert _notes(caplog) == []
    await house.later(3600)
    await _unadopted_press(house, "short_press", 23.5)
    assert house.shows() == ("off", 74.3)
    assert house.parked_writes() == [_bare(TARGET)] * 3
    notes = _notes(caplog)
    assert len(notes) == 1 and "went back" in notes[0], notes


async def test_a_plain_turn_on_soon_after_a_schedule_write_does_not_stop_the_head(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """Default settings. The schedule moves the target to 69 and the parked head is sent it;
    5 s later a person turns the head on without touching the setpoint. That is not a wake:
    MXZ parks the head, no warning, and the next schedule change is sent."""
    house = await _house(hass, freezer)
    await house.later(WAKE_WINDOW + 60)
    await house.target(69.0, temp=69.0)
    assert house.parked_writes() == [_bare(TARGET), _bare(69.0)]
    await house.later(5)
    house.head.person(mode="heat")
    await hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()
    await house.later(60)
    await house.recompute()
    assert _notes(caplog) == []
    await house.target(68.0, temp=68.0)
    for _ in range(5):
        await house.later(60)
        await house.recompute()
    assert _notes(caplog) == []
    assert house.shows() == ("off", 68.0), (house.shows(), house.parked_writes())
    assert house.parked_writes() == [_bare(TARGET), _bare(69.0), _bare(68.0)]
    _only_off_bare(house)


class WakeAtOnceHead(ParkedHead):
    """Turns on at once on a parked write, without taking its value. Invented."""

    async def async_set_temperature(self, **kwargs: Any) -> None:
        if kwargs.get("hvac_mode") is None and self._attr_hvac_mode == HVACMode.OFF:
            self.received.append(("set_temperature", dict(kwargs)))
            self._attr_hvac_mode = HVACMode.HEAT
            self.async_write_ha_state()
            return
        await super().async_set_temperature(**kwargs)


@pytest.mark.parametrize("kind", ["soon", "at_once"])
async def test_a_head_that_turns_on_at_its_old_setpoint_before_showing_the_write_is_stopped_and_not_adopted(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, kind: str,
) -> None:
    """Default settings. The head never shows the parked write and turns on at the setpoint it
    had, 74.3: 5 s later (a head that ignores writes) or during the call. That is a wake the
    first time: one warning, and the room's target stays 70, set in Home Assistant."""
    head: ParkedHead = WakeAtOnceHead("a") if kind == "at_once" else ParkedHead("a")
    if kind == "soon":
        head.parked = "ignore"
    house = await _house(hass, freezer, head=head)
    assert house.parked_writes() == [_bare(TARGET)]
    if kind == "soon":
        await house.later(5)
        head.person(mode="heat")
        await hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()
    await house.later(60)
    await house.recompute()
    notes = _notes(caplog)
    assert len(notes) == 1 and "turned on" in notes[0], notes
    assert (house.row()["target"], house.row()["target_source"]) == (TARGET, "home_assistant")
    assert house.shows()[0] == "off"


async def test_with_default_settings_a_head_that_turns_on_at_its_old_setpoint_after_each_shown_write_is_adopted_once(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """Default settings. The head shows each parked write and 5 s later turns on in heat at
    the setpoint it had before it. The first time is what a person pressing that setpoint does
    (the second-press test): adopted. After the next parked write, the second time is a wake:
    one warning, the head parked off again, and nothing in that report adopted. No more parked
    writes after that."""
    head = ShowThenWakeHead("a")
    house = await _house(hass, freezer, head=head)
    assert house.parked_writes() == [_bare(TARGET)]
    assert head.before == 23.5
    await house.later(5)
    head.person(mode="heat", setpoint=head.before)
    await hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()
    assert (house.row()["target"], house.row()["target_source"]) == (74.5, "head")
    assert _notes(caplog) == []
    # The schedule sets 69, the room reaches it, and the parked head is sent it.
    await set_room(hass, SENSORS[0], 69.0)
    await house.target(69.0)
    for _ in range(6):
        if len(house.parked_writes()) == 2:
            break
        await house.later(30)
        await house.recompute()
    assert house.parked_writes() == [_bare(TARGET), _bare(69.0)]
    assert house.shows()[0] == "off"
    target_time_iso = house.row()["target_set_at"]
    # 5 s after that write, inside the wake window.
    await house.later(5)
    head.person(mode="heat", setpoint=head.before)
    await hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()
    assert house.shows()[0] == "off"
    assert house.row()["target"] == 69.0
    assert house.row()["target_source"] == "home_assistant"
    assert house.row()["target_set_at"] == target_time_iso
    notes = _notes(caplog)
    assert len(notes) == 1 and "turned on" in notes[0], notes
    await house.target(68.0, temp=68.0)
    for _ in range(5):
        await house.later(60)
        await house.recompute()
    assert house.parked_writes() == [_bare(TARGET), _bare(69.0)]
    assert house.shows()[0] == "off"
    _only_off_bare(house)
    assert _degraded(caplog) == []


@pytest.mark.parametrize("accept", [True, False])
async def test_a_head_that_turns_on_at_its_old_setpoint_after_each_shown_write_is_bounded_over_six_changes(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, accept: bool,
) -> None:
    """Six schedule changes, the head turned on 5 s after every parked write at its old
    setpoint: at most two writes come before it is stopped with one warning, at most one turn-on
    is adopted, none is a bare setpoint to a head that is not off, and no copy is left behind."""
    head = ShowThenWakeHead("a")
    house = await _house(hass, freezer, head=head, options={CONF_ACCEPT_HEAD_CHANGES: accept})
    seen = len(house.parked_writes())
    adopted = 0
    for value in (69.0, 68.0, 69.0, 70.0, 68.0, 69.0):
        await house.target(value, temp=value)
        for minute in range(20):
            if len(house.parked_writes()) > seen:
                seen = len(house.parked_writes())
                await house.later(5)
                head.person(mode="heat", setpoint=head.before)
                await hass.async_block_till_done()
            await house.later(60)
            await set_room(hass, SENSORS[0], house.row()["target"] + (0.1 if minute % 2 else 0.0))
            await house.recompute()
        if house.row()["target_source"] == "head" and house.row()["target"] != value:
            adopted += 1
    assert len(house.parked_writes()) <= 3, house.parked_writes()
    assert adopted <= 1
    notes = _notes(caplog)
    assert len(notes) == 1 and "turned on" in notes[0], notes
    _only_off_bare(house)
    assert _degraded(caplog) == []
    assert _copies(house) == 0


async def test_a_head_that_turns_on_at_its_old_setpoint_after_every_write_is_stopped_under_a_flapping_target(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """Accept off. The head turns on at 23.5 °C 20 s after every parked write, and the target
    flips between 72 and 70 every 3 minutes for an hour, so each schedule write goes out over
    a different setpoint. The head is still stopped, with one warning, and the writes stop
    growing after the first ten minutes: no write per target change, none per compute."""
    house = await _house(hass, freezer, options={CONF_ACCEPT_HEAD_CHANGES: False})
    seen, due, counts = len(house.parked_writes()), None, []
    for second in range(10, 3601, 10):
        await house.later(10)
        if len(house.parked_writes()) > seen:
            seen, due = len(house.parked_writes()), second + 20
        if due is not None and second >= due:
            due = None
            house.head.person(mode="heat", setpoint=23.5)
            await hass.async_block_till_done()
        if second % 60 == 0:
            await house.recompute()
        if second % 180 == 0:
            await house.target(72.0 if (second // 180) % 2 else TARGET, temp=73.0)
        if second % 600 == 0:
            counts.append(len(house.parked_writes()))
    assert counts == [counts[0]] * 6, counts
    assert counts[0] <= 4, counts
    notes = _notes(caplog)
    assert len(notes) == 1 and "went back" in notes[0], notes
    _only_off_bare(house)
    assert _degraded(caplog) == []


# ---------------------------------------------------------------------------
# Review fix 6: every parked write the guard gives up before the head showed it goes back to
# MXZ's write memory; a run while the room wants no setpoint of the head is its person's, also
# inside a wake window and for a Dry the room holds; a run's excuse ends with the run; and no
# report of a run a parked write woke is adopted
# ---------------------------------------------------------------------------


async def _dropout(house: House, *, away: float = 5) -> None:
    """The head drops out for ``away`` s and comes back as it was."""
    house.head._attr_available = False
    house.head.async_write_ha_state()
    await house.hass.async_block_till_done()
    await house.later(away)
    house.head._attr_available = True
    house.head.async_write_ha_state()
    await house.hass.async_block_till_done()


@pytest.mark.parametrize("kind", ["soon", "at_once"])
async def test_a_head_that_turns_on_before_showing_a_parked_write_hands_back_its_copy(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, kind: str,
) -> None:
    """The head never shows the parked write and turns on at its old setpoint (5 s later, or
    during the call): a wake, one warning. The copy MXZ's write memory counted for the write is
    taken back, so none is left waiting for a report that will never come."""
    head: ParkedHead = WakeAtOnceHead("a") if kind == "at_once" else ParkedHead("a")
    if kind == "soon":
        head.parked = "ignore"
    house = await _house(hass, freezer, head=head)
    assert house.parked_writes() == [_bare(TARGET)]
    if kind == "soon":
        assert _copies(house) == 1
        await house.later(5)
        head.person(mode="heat")
        await hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()
    await house.later(60)
    await house.recompute()
    notes = _notes(caplog)
    assert len(notes) == 1 and "turned on" in notes[0], notes
    assert house.shows()[0] == "off"
    assert _copies(house) == 0


async def test_an_ignoring_head_that_drops_out_before_the_echo_wait_ends_hands_back_both_copies(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """An ignoring head drops out 20 s after the parked write and comes back off at its old
    setpoint: a doubt, so the target is sent once more. It ignores that one too and is stopped
    60 s later with one warning. Neither write's copy is left in MXZ's write memory once neither
    can land. (Review fix 8: until then each copy stays, since a write the head gave no sign of
    can still land; SM-11 path (i) needs it. Until fix 8 the first was handed back at the
    dropout, and this test asserted 0 and then 1 copy.)"""
    head = ParkedHead("a")
    head.parked = "ignore"
    house = await _house(hass, freezer, head=head)
    assert house.parked_writes() == [_bare(TARGET)]
    await house.later(20)
    await _dropout(house)
    assert _copies(house) == 1
    await house.later(30)
    await house.recompute()
    assert house.parked_writes() == [_bare(TARGET), _bare(TARGET)]
    assert _copies(house) == 2
    await house.later(ECHO_TIMEOUT + 5)
    await house.recompute()
    notes = _notes(caplog)
    assert len(notes) == 1 and "never showed" in notes[0], notes
    assert _copies(house) == 0
    assert _degraded(caplog) == []


async def test_an_ignoring_head_that_drops_out_twice_before_the_echo_wait_ends_leaves_no_copy(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """The same head drops out 20 s after each of the two writes: the second time back at its
    old setpoint stops it with one warning, and neither write's copy is left behind once the
    second can no longer land, ECHO_TIMEOUT after it went out. (Review fix 8: until fix 8 both
    were handed back at their dropouts, and this test asserted no copy at the stop.)"""
    head = ParkedHead("a")
    head.parked = "ignore"
    house = await _house(hass, freezer, head=head)
    assert house.parked_writes() == [_bare(TARGET)]
    for _ in range(2):
        await house.later(20)
        await _dropout(house)
        await house.later(30)
        await house.recompute()
    assert house.parked_writes() == [_bare(TARGET), _bare(TARGET)]
    notes = _notes(caplog)
    assert len(notes) == 1 and "went back" in notes[0], notes
    # The second write went out 55 s ago and can still land.
    assert _copies(house) == 2
    await house.later(ECHO_TIMEOUT)
    assert _copies(house) == 0
    assert len(_notes(caplog)) == 1


async def test_an_ignoring_head_that_mxz_runs_before_the_echo_wait_ends_hands_back_its_copy(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """20 s after a parked write the head never shows, its room turns cold and MXZ runs the
    head, then parks it again. The unshown write's copy is taken back when MXZ runs the head:
    after the run, MXZ's write memory waits for nothing."""
    head = ParkedHead("a")
    head.parked = "ignore"
    house = await _house(hass, freezer, head=head)
    assert house.parked_writes() == [_bare(TARGET)]
    assert _copies(house) == 1
    await house.later(20)
    await set_room(hass, SENSORS[0], COLD)
    await house.recompute()
    await house.later(30)
    await house.recompute()
    assert house.shows()[0] == "heat"
    await set_room(hass, SENSORS[0], TARGET)
    await house.recompute()
    for _ in range(2):
        await house.later(120)
        await house.recompute()
    assert house.shows()[0] == "off"
    assert _copies(house) == 0, house.coord._head_writes_record().get(house.head.entity_id)
    assert _degraded(caplog) == []


async def _dry_at_the_wall(house: House, setpoint: float | None, *, report: str | None = None) -> None:
    """A person picks Dry at the wall (at ``setpoint`` °C), MXZ holds it, and later turns it
    off at the wall; ``report``: a fan the head reports while Dry is held."""
    hass = house.hass
    house.head.person(mode="dry", setpoint=setpoint)
    await hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()
    assert house.row()["dry"] == "held"
    if report is not None:
        house.head.person(fan=report)
        await hass.async_block_till_done()
        await house.later(30)
    house.head.person(mode="off")
    await hass.async_block_till_done()
    for _ in range(2):
        await house.later(30)
        await house.recompute()


@pytest.mark.parametrize("report", [None, "low"])
async def test_dry_picked_at_the_wall_at_the_old_setpoint_twice_does_not_stop_the_head(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, report: str | None,
) -> None:
    """A cooling house, a room that allows Dry. Twice an hour apart, a person picks Dry at the
    wall at 23.5 °C (74.3, the setpoint from before MXZ's write) and later turns the head off,
    with or without another report while Dry is held. A Dry the room holds is its person's
    from the report that starts it: each time the target is sent once more, with no warning."""
    house = await _house(hass, freezer, room={ZONE_ALLOW_DRY: True}, temps=(TARGET, HOT + 4))
    assert house.coord.data.state == "cool"
    assert house.shows() == ("off", 69.8)
    for cycle in (1, 2):
        await house.later(3600)
        await _dry_at_the_wall(house, 23.5, report=report)
        assert house.shows() == ("off", 69.8), (cycle, house.parked_writes(), _notes(caplog))
    assert house.parked_writes() == [_bare(TARGET)] * 3
    assert _notes(caplog) == []
    _only_off_bare(house)
    assert _degraded(caplog) == []


async def test_dry_picked_at_the_wall_at_another_setpoint_three_times_does_not_stop_the_head(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """The same at 22.0 °C (71.6) three times: the first leaves 71.6 as the setpoint from before
    the next write, so the later two are at the old setpoint. None stops the head."""
    house = await _house(hass, freezer, room={ZONE_ALLOW_DRY: True}, temps=(TARGET, HOT + 4))
    assert house.shows() == ("off", 69.8)
    for cycle in (1, 2, 3):
        await house.later(3600)
        await _dry_at_the_wall(house, 22.0)
        assert house.shows() == ("off", 69.8), (cycle, house.parked_writes(), _notes(caplog))
    assert house.parked_writes() == [_bare(TARGET)] * 4
    assert _notes(caplog) == []


async def test_a_dry_pick_at_the_wall_soon_after_each_parked_write_is_stopped_the_second_time(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """The negative of the two above. A head that a parked write wakes may wake in its last
    mode, Dry, and a room that allows Dry holds it there. So a Dry 5 s after a parked write, at
    the write, reads as any turn-on in the wake window: the first is a person's, the second
    stops the head with one warning, and that Dry is MXZ's doing, so the room does not hold it
    and MXZ parks the head off again. After that no target is sent, and nothing loops. (Review
    8 finding 4: until fix 8 the room held the second Dry too, and this test asserted that and
    then turned the head off at the wall.)"""
    house = await _house(hass, freezer, room={ZONE_ALLOW_DRY: True}, temps=(TARGET, HOT + 4))
    assert house.coord.data.state == "cool"
    await house.later(3600)
    await house.target(69.0, temp=69.0)
    await house.later(5)
    await _dry_at_the_wall(house, None)
    await house.later(3600)
    await house.target(68.0, temp=68.0)
    await house.later(5)
    house.head.person(mode="dry")
    await hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()
    assert house.row()["dry"] is None
    assert house.shows()[0] == "off"
    notes = _notes(caplog)
    assert len(notes) == 1 and "turned on (dry)" in notes[0], notes
    assert house.parked_writes() == [_bare(TARGET), _bare(69.0), _bare(68.0)]
    for value in (67.0, 66.0):
        await house.target(value, temp=value)
        await house.later(30)
        await house.recompute()
    assert house.parked_writes() == [_bare(TARGET), _bare(69.0), _bare(68.0)]
    _only_off_bare(house)
    assert _degraded(caplog) == []


async def _enter_no_setpoint(house: House, state: str) -> None:
    """``state`` starts at once: the room wants no setpoint of the parked head. No refresh is
    forced: the one ``state`` asks for may wait out the cooldown of the one before it."""
    hass = house.hass
    if state == "coordinator_off":
        await house.switch("_coordinator_enable", False)
    elif state == "eco":
        await house.switch("_eco_idle", True)
    elif state == "standby":
        hass.states.async_set(HOLD_SENSOR, "on")
        await hass.async_block_till_done()
    elif state == "pause":
        hass.states.async_set(WINDOW, "on")
        await hass.async_block_till_done()
    else:
        await house.switch("_primary_enable", False)


async def _leave_no_setpoint(house: House, state: str) -> None:
    hass = house.hass
    if state == "coordinator_off":
        await house.switch("_coordinator_enable", True)
    elif state == "eco":
        await house.switch("_eco_idle", False)
    elif state == "standby":
        hass.states.async_set(HOLD_SENSOR, "off")
        await hass.async_block_till_done()
    elif state == "pause":
        hass.states.async_set(WINDOW, "off")
        await hass.async_block_till_done()
        await house.later(120)
    elif state == "hands_off":
        await house.switch("_primary_enable", True)
    await house.recompute()


NO_SETPOINT_STATES = ["coordinator_off", "eco", "standby", "pause", "hands_off", "disabled"]


async def _no_setpoint_house(hass: HomeAssistant, freezer: Any, state: str, head: Any = None) -> House:
    if state == "standby":
        return await _house(hass, freezer, head=head, options=STANDBY)
    if state == "pause":
        hass.states.async_set(WINDOW, "off")
        return await _house(hass, freezer, head=head, room={**PAUSING, ZONE_OPENING_OPEN_DELAY: 0})
    if state == "hands_off":
        return await _house(hass, freezer, head=head, room={ZONE_HANDS_OFF: True})
    return await _house(hass, freezer, head=head)


@pytest.mark.parametrize("state", NO_SETPOINT_STATES)
async def test_a_turn_on_in_the_wake_window_while_the_room_wants_no_setpoint_is_its_persons(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, state: str,
) -> None:
    """Default settings. The head's one benefit of the doubt is used (a plain turn-on 5 s after
    the first write). The schedule then sets 69 and the head shows it; 2 s later ``state``
    starts, and 3 s after that, still inside the write's wake window, a person turns the head
    on at the wall. The room wants no setpoint of the head, so that run is the person's: no
    warning, the head is not stopped, and in a disabled room the turn-on enables it again as
    any turn-on at the head does. Once the state ends, a new target is sent."""
    house = await _no_setpoint_house(hass, freezer, state)
    assert house.parked_writes() == [_bare(TARGET)]
    await house.later(5)
    house.head.person(mode="heat")
    await hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()
    await house.later(60)
    await house.recompute()
    assert _notes(caplog) == []
    # As a schedule sets it: the refresh runs at once and starts the request cooldown, so the
    # one ``state`` asks for waits until it ends (``house.target`` would cancel the cooldown).
    await set_room(hass, SENSORS[0], 69.0)
    await _quiet(house)
    await _set_target(hass, house.eid("_primary_target"), 69.0)
    await hass.async_block_till_done()
    assert house.parked_writes() == [_bare(TARGET), _bare(69.0)]
    assert house.shows() == ("off", 68.9)
    await house.later(2)
    await _enter_no_setpoint(house, state)
    await house.later(3)
    if state == "pause":
        assert house.coord.openings.paused(house.coord.zones[0])
    house.head.person(mode="heat")
    await hass.async_block_till_done()
    assert _notes(caplog) == []
    await house.later(HELD)
    await house.recompute()
    if state == "disabled":
        assert hass.states.get(house.eid("_primary_enable")).state == "on"
    assert _notes(caplog) == []
    await _leave_no_setpoint(house, state)
    for _ in range(2):
        await house.later(30)
        await house.recompute()
    await house.target(68.0, temp=68.0)
    await house.later(30)
    await house.recompute()
    assert house.shows() == ("off", 68.0), (house.shows(), house.parked_writes())
    assert _notes(caplog) == []
    _only_off_bare(house)
    assert _degraded(caplog) == []


async def test_a_turn_on_before_the_echo_just_after_the_coordinator_is_switched_off_is_not_a_wake(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """A head that has not shown the parked write yet; 2 s after it, Coordinator enable is
    switched off, and 3 s later a person turns the head on. With the coordinator off, that run
    is the person's: no warning. The write's copy is taken back, as the head left off."""
    head = ParkedHead("a")
    head.parked = "ignore"
    house = await _house(hass, freezer, head=head)
    assert house.parked_writes() == [_bare(TARGET)]
    await house.later(2)
    await house.switch("_coordinator_enable", False)
    await house.recompute()
    await house.later(3)
    head.person(mode="heat")
    await hass.async_block_till_done()
    await house.later(60)
    assert _notes(caplog) == []
    assert house.shows()[0] == "heat"
    assert _copies(house) == 0


# ---------------------------------------------------------------------------
# Review 13, finding 1: a switch that leaves the room wanting no setpoint asks for a refresh
# through Home Assistant's request debouncer, which waits out REQUEST_COOLDOWN (10 s) after the
# last refresh. A person at the head in that time is the person's, as at once after the refresh.
# Each case changes the state through its real service or sensor and lets time pass; none calls
# a refresh itself.
# ---------------------------------------------------------------------------

# A door/window pause reaches MXZ at once (its own wakeup, not the debouncer): the control.
COOLDOWN_STATES = ["coordinator_off", "eco", "standby", "hands_off", "disabled", "thermostat_off", "pause"]


async def _cooldown_house(hass: HomeAssistant, freezer: Any, state: str) -> House:
    return await _no_setpoint_house(hass, freezer, "disabled" if state == "thermostat_off" else state)


async def _quiet(house: House) -> None:
    """Long enough for any refresh the debouncer holds back, and its own cooldown, to pass."""
    for _ in range(2):
        await house.later(15)


async def _switch_to_no_setpoint(house: House, state: str) -> None:
    """``state`` starts as a person or a sensor starts it: no refresh is forced."""
    hass = house.hass
    if state == "coordinator_off":
        await house.switch("_coordinator_enable", False)
    elif state == "eco":
        await house.switch("_eco_idle", True)
    elif state == "standby":
        hass.states.async_set(HOLD_SENSOR, "on")
        await hass.async_block_till_done()
    elif state == "pause":
        hass.states.async_set(WINDOW, "on")
        await hass.async_block_till_done()
    elif state == "thermostat_off":
        await hass.services.async_call(
            "climate", "set_hvac_mode",
            {"entity_id": house.eid("_primary_thermostat"), "hvac_mode": HVACMode.OFF}, blocking=True,
        )
        await hass.async_block_till_done()
    else:
        await house.switch("_primary_enable", False)


async def _switch_back(house: House, state: str) -> None:
    """``state`` ends (a disabled room is enabled again), and MXZ has acted on it."""
    hass = house.hass
    if state == "coordinator_off":
        await house.switch("_coordinator_enable", True)
    elif state == "eco":
        await house.switch("_eco_idle", False)
    elif state == "standby":
        hass.states.async_set(HOLD_SENSOR, "off")
        await hass.async_block_till_done()
    elif state == "pause":
        hass.states.async_set(WINDOW, "off")
        await hass.async_block_till_done()
        await house.later(120)
    elif hass.states.get(house.eid("_primary_enable")).state == "off":
        await house.switch("_primary_enable", True)
    await _quiet(house)


async def _first_doubt_used(house: House) -> None:
    """A plain turn-on 5 s after the first parked write: the head's one benefit of the doubt."""
    assert house.parked_writes() == [_bare(TARGET)]
    await house.later(5)
    house.head.person(mode="heat")
    await house.hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()
    await house.later(60)
    await house.recompute()


async def _schedule_sets_69(house: House) -> None:
    """The room reads 69.5, then, with the debouncer quiet, the schedule sets 69: that refresh
    runs at once (the parked write of 69 goes out) and starts the 10 s cooldown."""
    await set_room(house.hass, SENSORS[0], 69.5)
    await _quiet(house)
    await _set_target(house.hass, house.eid("_primary_target"), 69.0)
    await house.hass.async_block_till_done()
    assert house.parked_writes()[-1] == _bare(69.0)


async def _parked_setpoints_go_on(
    house: House, caplog: pytest.LogCaptureFixture, target: float = 68.0, shown: float = 68.0,
) -> None:
    """The schedule sets ``target`` with the room half a degree above it: the parked head is
    sent it and shows ``shown``, with no warning. The head was not stopped."""
    await set_room(house.hass, SENSORS[0], target + 0.5)
    await _quiet(house)
    await _set_target(house.hass, house.eid("_primary_target"), target)
    await house.hass.async_block_till_done()
    await _quiet(house)
    assert (house.shows(), _notes(caplog)) == (("off", shown), [])
    _only_off_bare(house)
    assert _degraded(caplog) == []


def _enabled(house: House) -> str:
    return house.hass.states.get(house.eid("_primary_enable")).state


@pytest.mark.parametrize("state", COOLDOWN_STATES)
@pytest.mark.parametrize("wait", [3, 10])
async def test_a_turn_on_in_the_wake_window_inside_the_refresh_cooldown_is_its_persons(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, state: str, wait: int,
) -> None:
    """Default settings, the head's one benefit of the doubt used. The schedule sets 69 (shown
    as 68.9), starting the cooldown; 2 s later ``state`` starts, and ``wait`` s after that a
    person turns the head on at the wall, inside the write's wake window: with ``wait`` 3 the
    refresh for ``state`` has not run yet, with 10 it has. The room wants no setpoint of the head
    either way, so the run is the person's: no warning, and a turn-on in a disabled room (also
    one whose thermostat was turned off) enables it. Once the state ends, parked setpoints go
    on."""
    house = await _cooldown_house(hass, freezer, state)
    await _first_doubt_used(house)
    assert _notes(caplog) == []
    await _schedule_sets_69(house)
    assert house.shows() == ("off", 68.9)
    await house.later(2)
    await _switch_to_no_setpoint(house, state)
    await house.later(wait)
    house.head.person(mode="heat")
    await hass.async_block_till_done()
    assert _notes(caplog) == []
    await house.later(HELD + 15)
    if state in ("disabled", "thermostat_off"):
        assert _enabled(house) == "on"
    assert _notes(caplog) == []
    await _switch_back(house, state)
    await _parked_setpoints_go_on(house, caplog)


@pytest.mark.parametrize("state", COOLDOWN_STATES)
@pytest.mark.parametrize("wait", [3, 10])
async def test_a_turn_on_before_the_echo_inside_the_refresh_cooldown_is_its_persons(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, state: str, wait: int,
) -> None:
    """No benefit of the doubt used yet, and the head has not shown the write of 69 (it drops
    it). 2 s after it ``state`` starts, and ``wait`` s later a person turns the head on: the
    person's, as above, with no warning; a disabled room is enabled by it; parked setpoints go
    on."""
    house = await _cooldown_house(hass, freezer, state)
    assert house.parked_writes() == [_bare(TARGET)]
    house.head.parked = "ignore"
    await _schedule_sets_69(house)
    house.head.parked = None
    assert house.shows() == ("off", 69.8)
    await house.later(2)
    await _switch_to_no_setpoint(house, state)
    await house.later(wait)
    house.head.person(mode="heat")
    await hass.async_block_till_done()
    assert _notes(caplog) == []
    await house.later(HELD + 15)
    if state in ("disabled", "thermostat_off"):
        assert _enabled(house) == "on"
    assert _notes(caplog) == []
    await _switch_back(house, state)
    await _parked_setpoints_go_on(house, caplog)


@pytest.mark.parametrize("state", COOLDOWN_STATES)
@pytest.mark.parametrize("wait", [3, 10])
async def test_a_short_run_inside_the_refresh_cooldown_uses_no_benefit_of_the_doubt(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, state: str, wait: int,
) -> None:
    """No benefit of the doubt used, and the head shows the write of 69. 2 s after it ``state``
    starts; ``wait`` s later a person turns the head on, and off again 2 s after. That run is the
    person's and puts nothing in doubt, so once the state ends, a plain turn-on 5 s after the next
    parked write is the head's one benefit of the doubt, not a second thing in doubt: no warning,
    and the write after it is sent too."""
    house = await _cooldown_house(hass, freezer, state)
    assert house.parked_writes() == [_bare(TARGET)]
    await _schedule_sets_69(house)
    assert house.shows() == ("off", 68.9)
    await house.later(2)
    await _switch_to_no_setpoint(house, state)
    await house.later(wait)
    house.head.person(mode="heat")
    await hass.async_block_till_done()
    await house.later(2)
    house.head.person(mode="off")
    await hass.async_block_till_done()
    await _quiet(house)
    await _switch_back(house, state)
    assert _notes(caplog) == []
    await set_room(hass, SENSORS[0], 68.5)
    await _quiet(house)
    await _set_target(hass, house.eid("_primary_target"), 68.0)
    await hass.async_block_till_done()
    assert house.shows() == ("off", 68.0)
    await house.later(5)
    house.head.person(mode="heat")
    await hass.async_block_till_done()
    assert _notes(caplog) == []
    await house.later(HELD)
    await house.recompute()
    await _parked_setpoints_go_on(house, caplog, 67.0, 67.1)


@pytest.mark.parametrize("state", COOLDOWN_STATES)
@pytest.mark.parametrize("wait", [3, 10])
async def test_a_run_at_the_old_setpoint_inside_the_refresh_cooldown_is_excused(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, state: str, wait: int,
) -> None:
    """Outside any wake window. The head's one benefit of the doubt is used by a run at its old
    setpoint (23.5 °C, 74.3) after the first write, and it is parked back at 69.8. Two minutes
    later the room reads 70.6 (a refresh, which starts the cooldown); 2 s after that ``state``
    starts, and ``wait`` s later a person runs the head at 23.5 °C for 2 s. The room wants no
    setpoint of the head, so that run is excused: once the state ends the head is sent the target
    again, with no "went back" warning, and parked setpoints go on."""
    house = await _cooldown_house(hass, freezer, state)
    assert house.parked_writes() == [_bare(TARGET)]
    await house.later(30)
    house.head.person(mode="heat", setpoint=23.5)
    await hass.async_block_till_done()
    await house.later(2)
    house.head.person(mode="off", setpoint=23.5)
    await hass.async_block_till_done()
    await house.later(20)
    await house.recompute()
    assert (house.shows(), _notes(caplog)) == (("off", 69.8), [])
    await house.later(120)
    await _quiet(house)
    await set_room(hass, SENSORS[0], 70.6)
    await hass.async_block_till_done()
    await house.later(2)
    await _switch_to_no_setpoint(house, state)
    await house.later(wait)
    house.head.person(mode="heat", setpoint=23.5)
    await hass.async_block_till_done()
    await house.later(2)
    house.head.person(mode="off", setpoint=23.5)
    await hass.async_block_till_done()
    await _quiet(house)
    await _switch_back(house, state)
    assert (house.shows(), _notes(caplog)) == (("off", 69.8), [])
    await _parked_setpoints_go_on(house, caplog)


async def test_a_turn_on_in_doubt_parked_back_at_the_write_leaves_no_excuse_for_a_later_drop(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """A head that shows each parked write and goes back to its old setpoint at its next poll.
    5 s after the first write it is turned on at the write: the head's one benefit of the
    doubt. MXZ parks it back at the write. An hour later its poll shows 74.3 again: the second
    thing in doubt, with no target change in between. It is stopped with one warning and sent
    nothing more."""
    head = RevertHead("a")
    house = await _house(hass, freezer, head=head)
    assert house.parked_writes() == [_bare(TARGET)]
    await house.later(5)
    head.person(mode="heat")
    await hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()
    assert house.shows() == ("off", 69.8)
    assert _notes(caplog) == []
    await house.later(3600)
    head.poll()
    await hass.async_block_till_done()
    assert house.shows() == ("off", 74.3)
    await house.later(60)
    await house.recompute()
    notes = _notes(caplog)
    assert len(notes) == 1 and "went back" in notes[0], notes
    assert house.parked_writes() == [_bare(TARGET)]
    await house.target(69.0, temp=69.0)
    assert house.parked_writes() == [_bare(TARGET)]
    assert _degraded(caplog) == []


async def test_a_wake_reported_in_two_steps_is_not_adopted(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """Default settings, the head's one benefit of the doubt used. 5 s after the next parked
    write (69 over 69.8) the head turns on at the write and, before any compute parks it, then
    reports the setpoint it had before (21.0 °C, 69.8): two reports of one wake. The first stops
    the head with one warning; neither is adopted. The room's target stays 69, set in Home
    Assistant, and the head is parked off."""
    house = await _house(hass, freezer)
    assert house.parked_writes() == [_bare(TARGET)]
    await house.later(5)
    house.head.person(mode="heat")
    await hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()
    await house.later(WAKE_WINDOW + 60)
    await house.target(69.0, temp=69.0)
    assert house.shows() == ("off", 68.9)
    target_time_iso = house.row()["target_set_at"]
    await house.later(5)
    house.head.person(mode="heat")
    house.head.person(setpoint=21.0)
    await hass.async_block_till_done()
    notes = _notes(caplog)
    assert len(notes) == 1 and "turned on" in notes[0], notes
    await house.later(HELD + 5)
    await house.recompute()
    assert (house.row()["target"], house.row()["target_source"]) == (69.0, "home_assistant")
    assert house.row()["target_set_at"] == target_time_iso
    assert house.shows()[0] == "off"
    # The run is over: a later turn-on at the head is a person's again, and adopted.
    await house.later(3600)
    house.head.person(mode="heat", setpoint=22.0)
    await hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()
    assert (house.row()["target"], house.row()["target_source"]) == (71.5, "head")
    assert _degraded(caplog) == []


# ---------------------------------------------------------------------------
# A person's press at the value of a parked write the head never showed is the person's
# (review 6, finding 1a). MXZ's write memory forgets a write it gave up on
# (``HeadWriteMemory.abandoned``, fix round 7, under Owner amendment 2).
# ---------------------------------------------------------------------------


async def _press_at_the_given_up_value(house: House) -> None:
    """An hour later the schedule sets 68, and a person turns the head on at 21.0 °C (70, the
    value MXZ wrote and the head never showed). The target moves before the room reads 68: the
    other way round, a compute between the two sees the room 2 below 70 and MXZ runs the head
    at 70 itself, so it shows 70 and a turn-on there is no press."""
    await house.later(3600)
    await _set_target(house.hass, house.eid("_primary_target"), 68.0)
    await set_room(house.hass, SENSORS[0], 68.0)
    await house.recompute()
    assert house.shows()[0] == "off", house.shows()
    house.head.person(mode="heat", setpoint=21.0)
    await house.hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()


@pytest.mark.parametrize("answer", ["ignore", "refuse"])
async def test_a_press_at_the_value_a_head_never_showed_is_adopted(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, answer: str,
) -> None:
    """A head that ignores or refuses its parked write of 70 is stopped with one warning. A
    later press at 70 is a person's: adopted, as any other press is. A refused call to an
    ESPHome head never went out, so it leaves no copy at the refusal (fix round 9; fix round 8
    kept the copy until ECHO_TIMEOUT after the call, and this test asserted one copy then)."""
    head = ParkedHead("a")
    head.parked = answer
    house = await _house(hass, freezer, head=head)
    assert house.parked_writes() == [_bare(TARGET)]
    if answer == "refuse":
        assert len(_notes(caplog)) == 1
        assert _copies(house) == 0
    await house.later(ECHO_TIMEOUT + 5)
    await house.recompute()
    assert len(_notes(caplog)) == 1
    assert _copies(house) == 0
    await _press_at_the_given_up_value(house)
    assert (house.row()["target"], house.row()["target_source"]) == (70, "head"), (
        house.coord._head_writes_record().get(house.head.entity_id)
    )


@pytest.mark.parametrize("kind", ["soon", "at_once"])
async def test_a_press_at_the_value_a_head_woke_before_showing_is_adopted(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, kind: str,
) -> None:
    """The head woke before it showed the write of 70 and is stopped with one warning. A later
    press at 70 is a person's: adopted."""
    head: ParkedHead = WakeAtOnceHead("a") if kind == "at_once" else ParkedHead("a")
    if kind == "soon":
        head.parked = "ignore"
    house = await _house(hass, freezer, head=head)
    if kind == "soon":
        await house.later(5)
        head.person(mode="heat")
        await hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()
    assert len(_notes(caplog)) == 1
    assert house.shows()[0] == "off"
    await _press_at_the_given_up_value(house)
    assert (house.row()["target"], house.row()["target_source"]) == (70, "head")


# ---------------------------------------------------------------------------
# Review fix 7 (review 6, finding 1a): a setpoint MXZ gave up on is forgotten once a late report
# of it can no longer come, on a head MXZ parks with a setpoint. Since fix round 8 that is
# ECHO_TIMEOUT after MXZ last sent it (after the start, for one sent before a reload); fix 7
# timed it from the first look that found it given up
# ---------------------------------------------------------------------------


async def test_a_press_at_a_refused_value_after_a_reload_inside_its_late_window_is_adopted(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """The head refuses its parked write of 70 and is stopped with one warning. Ten seconds
    later the entry reloads; a value kept from before the start is timed from the start. An
    hour later a press at 70 is a person's: adopted."""
    head = ParkedHead("a")
    head.parked = "refuse"
    house = await _house(hass, freezer, head=head)
    assert house.parked_writes() == [_bare(TARGET)]
    assert len(_notes(caplog)) == 1
    await house.later(10)
    await house.reload()
    await _press_at_the_given_up_value(house)
    assert (house.row()["target"], house.row()["target_source"]) == (70, "head"), (
        house.coord._head_writes_record().get(house.head.entity_id)
    )


async def test_a_press_at_a_refused_value_inside_its_echo_wait_is_a_persons(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """A refused call to an ESPHome head never went out (fix round 9), so it has no echo wait:
    30 s after the refusal, with the schedule at 68, the head turns on at 21.0 °C (70), and that
    is a person's, adopted. (This test was
    test_a_press_at_a_refused_value_inside_its_late_window_still_reads_as_mxzs: until fix round
    9 a refused call was taken as one that might still land, so the press read as MXZ's and the
    target stayed 68 from Home Assistant.)"""
    head = ParkedHead("a")
    head.parked = "refuse"
    house = await _house(hass, freezer, head=head)
    assert len(_notes(caplog)) == 1
    await house.later(20)
    # The target moves before the room reads 68, so MXZ never runs the head at 70 itself.
    await _set_target(hass, house.eid("_primary_target"), 68.0)
    await set_room(hass, SENSORS[0], 68.0)
    await house.recompute()
    assert house.shows() == ("off", 74.3)
    head.person(mode="heat", setpoint=21.0)
    await hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()
    assert (house.row()["target"], house.row()["target_source"]) == (70, "head")


class RefusesRunsHead(ParkedHead):
    """A parked head that refuses any setpoint MXZ sends while running it (with a mode, or
    while not off), and takes a bare setpoint while off as the hardware does. ``refused`` is
    each refused setpoint, in the head's own unit."""

    def __init__(self, suffix: str) -> None:
        super().__init__(suffix)
        self.refused: list[float] = []

    async def async_set_temperature(self, **kwargs: Any) -> None:
        if kwargs.get("hvac_mode") is not None or self._attr_hvac_mode != HVACMode.OFF:
            self.received.append(("set_temperature", dict(kwargs)))
            self.refused.append(kwargs["temperature"])
            raise HomeAssistantError("invented refusal: no setpoint while running")
        await super().async_set_temperature(**kwargs)


async def _refused_run_then_parked(house: House) -> None:
    """The room calls for heat at a target of 71.5, and the head refuses each setpoint MXZ sends
    it to run. The target goes back to 70 before the room warms, so no parked setpoint is ever
    71.5. The room reaches 70 and MXZ parks the head. Two minutes later a person turns the head
    on at 22.0 °C (71.5, the refused runs' value)."""
    head = house.head
    await house.target(71.5, temp=COLD)
    # In the head's own unit: 71.5 °F is 21.9 °C.
    assert any(math.isclose(value, 21.944, abs_tol=0.01) for value in head.refused), head.refused
    await house.target(TARGET)
    await set_room(house.hass, SENSORS[0], TARGET)
    await house.recompute()
    for _ in range(2):
        await house.later(60)
        await house.recompute()
    assert house.shows()[0] == "off"
    assert not any(math.isclose(data["temperature"], 71.5) for data in house.parked_writes())
    head.person(mode="heat", setpoint=22.0)
    await house.hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()


async def test_a_refused_run_setpoint_on_a_head_mxz_parks_is_forgotten_too(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """Not only parked writes: on an ESPHome head MXZ parks with a setpoint, every setpoint it
    gave up on, a refused run's included, is forgotten once no write of it can land, so the
    person's turn-on at 71.5 two minutes after the park is adopted. (MXZ's write memory took
    back each refused copy and kept the value, so before this the turn-on read as MXZ's.)"""
    house = await _house(hass, freezer, head=RefusesRunsHead("a"))
    await _refused_run_then_parked(house)
    assert (house.row()["target"], house.row()["target_source"]) == (71.5, "head"), (
        house.coord._head_writes_record().get(house.head.entity_id)
    )


async def test_a_refused_setpoint_on_a_head_mxz_does_not_park_with_one_stays_remembered(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """A head off ESPHome is never sent a parked setpoint, so it keeps the rule MXZ has always
    had: a refused setpoint stays remembered until a later write of MXZ's shows, and the
    person's turn-on at 71.5 reads as MXZ's own."""
    house = await _house(hass, freezer, head=RefusesRunsHead("a"), platform="invented_local")
    await _refused_run_then_parked(house)
    assert house.parked_writes() == []
    assert (house.row()["target"], house.row()["target_source"]) == (TARGET, "home_assistant"), (
        house.coord._head_writes_record().get(house.head.entity_id)
    )


async def test_a_value_given_up_before_a_reload_is_forgotten_at_a_park_that_sends_nothing(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """The head refuses its parked write of 70 and is stopped. The target moves to 74, which the
    head already shows (23.5 °C), and the entry reloads. After the reload every park finds the
    head at the target and sends nothing; that park still looks, so 70 is forgotten a minute
    after the first one, and a person's turn-on at 21.0 °C (70) is adopted."""
    head = ParkedHead("a")
    head.parked = "refuse"
    house = await _house(hass, freezer, head=head)
    assert len(_notes(caplog)) == 1
    # The room reads 74 before the target moves there, so it never calls for heat.
    await set_room(hass, SENSORS[0], 74.0)
    await _set_target(hass, house.eid("_primary_target"), 74.0)
    await house.recompute()
    await house.reload()
    sent = len(house.parked_writes())
    for _ in range(2):
        await house.later(ECHO_TIMEOUT)
        await house.recompute()
    assert len(house.parked_writes()) == sent
    assert house.shows() == ("off", 74.3)
    head.person(mode="heat", setpoint=21.0)
    await hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()
    assert (house.row()["target"], house.row()["target_source"]) == (70, "head"), (
        house.coord._head_writes_record().get(house.head.entity_id)
    )


async def test_a_refused_parked_value_is_forgotten_at_the_turn_on_that_enables_its_disabled_room(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """The head refuses its parked write of 70 and is stopped, and its room is disabled, so MXZ
    parks it no more. An hour later a person turns the head on at 21.0 °C (70). That report is
    the first look at the head since the window ended: 70 is forgotten before the report is read,
    so the turn-on enables the room with 70, a person's setpoint."""
    head = ParkedHead("a")
    head.parked = "refuse"
    house = await _house(hass, freezer, head=head)
    assert len(_notes(caplog)) == 1
    await _set_target(hass, house.eid("_primary_target"), 68.0)
    await house.switch("_primary_enable", False)
    await house.recompute()
    await house.later(3600)
    assert house.shows() == ("off", 74.3)
    head.person(mode="heat", setpoint=21.0)
    await hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()
    assert hass.states.get(house.eid("_primary_enable")).state == "on"
    assert (house.row()["target"], house.row()["target_source"]) == (70, "head"), (
        house.coord._head_writes_record().get(house.head.entity_id)
    )


class RefusesEverySetpointHead(RefusesRunsHead):
    """Refuses every setpoint MXZ sends: a run's, and a bare one while off."""

    def __init__(self, suffix: str) -> None:
        super().__init__(suffix)
        self.parked = "refuse"


class LosesEverySetpointHead(ParkedHead):
    """Takes every setpoint MXZ sends with no error and never shows it: a bare one while off,
    and the setpoint of a run, whose mode it does apply. ``lost`` is each, in its own unit."""

    def __init__(self, suffix: str) -> None:
        super().__init__(suffix)
        self.lost: list[float] = []

    async def async_set_temperature(self, **kwargs: Any) -> None:
        self.received.append(("set_temperature", dict(kwargs)))
        self.lost.append(kwargs["temperature"])
        if (mode := kwargs.get("hvac_mode")) is not None:
            self._attr_hvac_mode = mode
            self.async_write_ha_state()


async def test_a_value_written_again_inside_its_window_is_given_a_new_window(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """The head loses the parked write of 70, and 40 s later the run MXZ sends it at 70 too. Each
    lost write can still land late, so 70's window runs again from the last of them, not from
    the parked write. 65 s after the parked write, with the schedule at 68, the head turns on at
    21.0 °C (70): that may be the run's write landing, so it is read as MXZ's own and adopts
    nothing. (Until fix round 9 this head refused every setpoint, which fix round 8 took as calls
    that might still land; a refused call to an ESPHome head never went out, so a lost write is
    the one that keeps a window.)

    Time passes with ``pass_time``: the startup recompute is due at 40 s, and the cooldown of the
    debounced refresh before it at 10 s. ``House.later(40)`` ran both at 40 s in either order;
    with the cooldown last, the cold room computed at once and the recompute after it sent the
    head 70 a third time, a correct re-send to a head that does not show it, but not the run
    this test describes."""
    head = LosesEverySetpointHead("a")
    house = await _house(hass, freezer, head=head)
    assert house.parked_writes() == [_bare(TARGET)]
    await pass_time(hass, freezer, 40)
    await set_room(hass, SENSORS[0], COLD)
    await house.recompute()
    assert house.shows() == ("heat", 74.3)
    assert sum(math.isclose(value, 21.111, abs_tol=0.01) for value in head.lost) == 2, head.lost
    await set_room(hass, SENSORS[0], TARGET)
    await house.recompute()
    await pass_time(hass, freezer, 25)
    await _set_target(hass, house.eid("_primary_target"), 68.0)
    await set_room(hass, SENSORS[0], 68.0)
    await house.recompute()
    assert house.shows() == ("off", 74.3)
    head.person(mode="heat", setpoint=21.0)
    await hass.async_block_till_done()
    await pass_time(hass, freezer, HELD)
    await house.recompute()
    assert (house.row()["target"], house.row()["target_source"]) == (68, "home_assistant"), (
        house.coord._head_writes_record().get(house.head.entity_id)
    )


# ---------------------------------------------------------------------------
# Review fix 8: every setpoint MXZ sends a head it parks with one is MXZ's until its write can no
# longer land, ECHO_TIMEOUT after MXZ last sent it (or after the start, for one sent before it),
# whatever later call happens to come; then its copies are taken back and it is forgotten. A
# head woken into Dry is put back off. A head that shows no setpoint while off keeps main's rule.
# ---------------------------------------------------------------------------


class LaggingHead(ParkedHead):
    """While ``lagging``, holds each call and shows them in order, one per ``show_next``."""

    def __init__(self, suffix: str) -> None:
        super().__init__(suffix)
        self.lagging = False
        self.queue: list[tuple[str, dict[str, Any]]] = []

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        if not self.lagging:
            await super().async_set_hvac_mode(hvac_mode)
            return
        self.received.append(("set_hvac_mode", {"hvac_mode": hvac_mode}))
        self.queue.append(("set_hvac_mode", {"hvac_mode": hvac_mode}))

    async def async_set_temperature(self, **kwargs: Any) -> None:
        if not self.lagging:
            await super().async_set_temperature(**kwargs)
            return
        self.received.append(("set_temperature", dict(kwargs)))
        self.queue.append(("set_temperature", dict(kwargs)))

    def show_next(self) -> None:
        """The oldest call it holds lands, and it reports."""
        service, kwargs = self.queue.pop(0)
        if service == "set_hvac_mode":
            self._attr_hvac_mode = kwargs["hvac_mode"]
        else:
            if (mode := kwargs.get("hvac_mode")) is not None:
                self._attr_hvac_mode = mode
            if (temperature := kwargs.get("temperature")) is not None:
                self._attr_native_target_temperature = _latched(temperature)
        self.async_write_ha_state()


async def _parked_write_then_run_at_that_value(house: House, head: LaggingHead) -> None:
    """The head shows calls late. The target moves to 74 (snapped to 74.5, 23.5 °C) while the
    room is satisfied, then the room turns cold 5 s later and MXZ runs the head at 74.5."""
    hass = house.hass
    head.lagging = True
    await set_room(hass, SENSORS[0], 74.0)
    await _set_target(hass, house.eid("_primary_target"), 74.0)
    await house.recompute()
    await house.later(5)
    await set_room(hass, SENSORS[0], COLD)
    await hass.async_block_till_done()


async def test_a_parked_write_still_queued_when_mxz_runs_the_head_at_its_value_is_not_adopted_later(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """Review 8 finding 1a, SM-11 path (i). Both writes of 74.5, the parked one and the run's, can
    still land, so MXZ's write memory counts a copy for each. The first lands; a person turns the
    head on at 22.0 °C (71.5) and it is adopted; the second 74.5 lands after the press and is
    MXZ's own, not adopted over the person's 71.5."""
    head = LaggingHead("a")
    house = await _house(hass, freezer, head=head)
    assert house.shows() == ("off", 69.8)
    await _parked_write_then_run_at_that_value(house, head)
    assert len(head.queue) == 2 and "hvac_mode" not in head.queue[0][1]
    assert head.queue[1][1].get("hvac_mode") == HVACMode.HEAT
    assert _copies(house) == 2
    head.show_next()
    await hass.async_block_till_done()
    assert house.shows() == ("off", 74.3)
    head.person(mode="heat", setpoint=22.0)
    await hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()
    assert (house.row()["target"], house.row()["target_source"]) == (71.5, "head")
    head.show_next()
    await hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()
    assert (house.row()["target"], house.row()["target_source"]) == (71.5, "head"), (
        house.coord._head_writes_record().get(head.entity_id)
    )


async def test_a_run_at_a_value_with_no_parked_write_before_it_keeps_the_press(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """The control: a head off ESPHome is sent no parked write, so only the run's calls (its
    mode, then 74.5) can land; a person's press after they land is adopted and stays."""
    head = LaggingHead("a")
    house = await _house(hass, freezer, head=head, platform="invented_local")
    await _parked_write_then_run_at_that_value(house, head)
    # The run's mode, then its setpoint: no parked write before them.
    assert [call[0] for call in head.queue] == ["set_hvac_mode", "set_temperature"]
    while head.queue:
        head.show_next()
        await hass.async_block_till_done()
    head.person(mode="heat", setpoint=22.0)
    await hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()
    assert (house.row()["target"], house.row()["target_source"]) == (71.5, "head")


class LaggingRefusingHead(LaggingHead):
    """A lagging head that refuses a setpoint at ``refuse_c`` °C."""

    def __init__(self, suffix: str) -> None:
        super().__init__(suffix)
        self.refuse_c: float | None = None

    async def async_set_temperature(self, **kwargs: Any) -> None:
        value = kwargs.get("temperature")
        if self.refuse_c is not None and value is not None and math.isclose(value, self.refuse_c, abs_tol=0.15):
            self.received.append(("set_temperature", dict(kwargs)))
            raise HomeAssistantError("invented refusal")
        await super().async_set_temperature(**kwargs)


async def _queued_then_refused(house: House, head: LaggingRefusingHead) -> None:
    """The head heats at 74.3 and starts to lag: MXZ's 70 waits there, then its 71.5 is refused."""
    await _set_target(house.hass, house.eid("_primary_target"), 74.0)
    await set_room(house.hass, SENSORS[0], COLD)
    await house.recompute()
    assert house.shows() == ("heat", 74.3)
    head.lagging = True
    await house.target(TARGET)
    assert len(head.queue) == 1
    head.refuse_c = 21.944
    await house.target(71.5)
    assert len(head.queue) == 1
    head.refuse_c = None


@pytest.mark.parametrize(
    ("presses", "kept"), [((22.0,), (71.5, "home_assistant")), ((22.0, 23.0), (73.5, "head"))],
    ids=["refused_value", "refused_value_then_another"],
)
async def test_a_press_of_a_refused_value_is_a_persons_and_passes_no_write_still_queued(
    hass: HomeAssistant, freezer: Any, presses: tuple[float, ...], kept: tuple[Any, Any],
) -> None:
    """Review 8 finding 1b, SM-11 path (ii) for a refused write, fixed in fix round 9. An ESPHome
    head's refused call never went out, so ten seconds after MXZ's 71.5 was refused a press of
    exactly 22.0 °C (71.5) is a person's, not that write landing: it passes nothing. Alone it is
    the target already; with a press of 23.0 °C (73.5) after it, 73.5 is adopted. Either way the 70
    still queued is MXZ's own when it lands, and the person's value stays. (This test was
    test_known_cost_a_press_of_a_refused_value_within_its_echo_wait_reads_as_mxzs, which pinned
    the old behaviour: the press of 72 passed the 70, and the 70 was adopted over the 73.)"""
    head = LaggingRefusingHead("a")
    house = await _house(hass, freezer, head=head)
    await _queued_then_refused(house, head)
    assert not any(value == 71.5 for value, _copies in _memory(house)), _memory(house)
    await house.later(10)
    await _wall(house, *presses)
    assert _target_and_source(house) == kept
    head.show_next()
    await hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()
    assert _target_and_source(house) == kept, _memory(house)


async def test_a_press_of_another_value_after_a_refusal_keeps_the_write_still_queued(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """The negative of the known cost: a press of 23.0 °C (73.5) alone passes nothing, so the 70
    landing after it is MXZ's own and the person's 73.5 stays."""
    head = LaggingRefusingHead("a")
    house = await _house(hass, freezer, head=head)
    await _queued_then_refused(house, head)
    await house.later(10)
    head.person(mode="heat", setpoint=23.0)
    await hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()
    assert (house.row()["target"], house.row()["target_source"]) == (73.5, "head")
    head.show_next()
    await hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()
    assert (house.row()["target"], house.row()["target_source"]) == (73.5, "head")


class RefusesRunningSetpointHead(ParkedHead):
    """Takes a mode and setpoint from off, and refuses a setpoint change while it runs."""

    def __init__(self, suffix: str) -> None:
        super().__init__(suffix)
        self.refused: list[float] = []

    async def async_set_temperature(self, **kwargs: Any) -> None:
        if self._attr_hvac_mode != HVACMode.OFF:
            self.received.append(("set_temperature", dict(kwargs)))
            self.refused.append(kwargs["temperature"])
            raise HomeAssistantError("invented refusal: no setpoint change while running")
        await super().async_set_temperature(**kwargs)


def _room_report(head: ParkedHead, value: float) -> None:
    """The head reports a new room temperature and nothing else."""
    head._attr_current_temperature = value
    head.async_write_ha_state()


async def _refused_while_running(house: House) -> None:
    """MXZ runs the head in heat at 70, then sends 71.5, which it refuses; the target goes back
    to 70 while it still heats."""
    head = house.head
    await set_room(house.hass, SENSORS[0], COLD)
    await house.recompute()
    assert house.shows() == ("heat", 69.8)
    await house.target(71.5)
    assert any(math.isclose(value, 21.944, abs_tol=0.01) for value in head.refused), head.refused
    await house.target(TARGET)
    assert house.shows() == ("heat", 69.8)


@pytest.mark.parametrize("reports", [0, 1, 2])
async def test_a_setpoint_a_running_head_refused_is_forgotten_a_minute_after_it_was_sent(
    hass: HomeAssistant, freezer: Any, reports: int,
) -> None:
    """Review 8 finding 3a. Its window is timed from the write, not from a later look: an hour
    later, with ``reports`` room-temperature reports or none in between, a person's 22.0 °C
    (71.5) at the wall is adopted."""
    house = await _house(hass, freezer, head=RefusesRunningSetpointHead("a"))
    await _refused_while_running(house)
    for n in range(reports):
        await house.later(300)
        _room_report(house.head, 19.0 + n)
        await hass.async_block_till_done()
    await house.later(3600)
    house.head.person(mode="heat", setpoint=22.0)
    await hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()
    assert (house.row()["target"], house.row()["target_source"]) == (71.5, "head"), (
        house.coord._head_writes_record().get(house.head.entity_id)
    )


async def test_a_press_of_another_value_after_a_refused_running_setpoint_is_adopted(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """The control: a press of 22.5 °C (72.5) is adopted as before."""
    house = await _house(hass, freezer, head=RefusesRunningSetpointHead("a"))
    await _refused_while_running(house)
    await house.later(3600)
    house.head.person(mode="heat", setpoint=22.5)
    await hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()
    assert (house.row()["target"], house.row()["target_source"]) == (72.5, "head")


async def test_a_refused_run_setpoint_is_forgotten_at_the_turn_on_that_enables_its_disabled_room(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """Review 8 finding 3a. The head, off at 69.8, refuses the one call that would run it at
    71.5, and its room is disabled before MXZ sends anything more. An hour later a person turns
    it on in cool at 22.0 °C (71.5): the room is enabled with 71.5, a person's setpoint."""
    head = RefusesRunsHead("a")
    house = await _house(hass, freezer, head=head)
    assert house.shows() == ("off", 69.8)
    await house.target(71.5)
    assert len(head.refused) == 1 and math.isclose(head.refused[0], 21.944, abs_tol=0.01), head.refused
    await house.switch("_primary_enable", False)
    await house.target(68.0)
    assert house.shows() == ("off", 69.8)
    await house.later(3600)
    head.person(mode="cool", setpoint=22.0)
    await hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()
    assert hass.states.get(house.eid("_primary_enable")).state == "on"
    assert (house.row()["target"], house.row()["target_source"]) == (71.5, "head"), (
        house.coord._head_writes_record().get(head.entity_id)
    )


@pytest.mark.parametrize("reports", [0, 3])
async def test_an_ignored_parked_write_is_given_up_when_the_target_comes_back_to_what_the_head_shows(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, reports: int,
) -> None:
    """Review 8 finding 2. The head ignores its parked write of 70; 20 s later the target goes
    back to 74, which it already shows, so no park has anything to send. The write is still given
    up once it has gone unshown for ECHO_TIMEOUT: one warning, no copy left an hour later, and
    a person's turn-on at 21.0 °C (70) is adopted."""
    head = ParkedHead("a")
    head.parked = "ignore"
    house = await _house(hass, freezer, head=head)
    assert house.parked_writes() == [_bare(TARGET)]
    assert _copies(house) == 1
    await house.later(20)
    await set_room(hass, SENSORS[0], 74.0)
    await _set_target(hass, house.eid("_primary_target"), 74.0)
    await house.recompute()
    for n in range(3):
        await house.later(1200)
        if n < reports:
            _room_report(head, 22.0 + n)
            await hass.async_block_till_done()
        await house.recompute()
    assert _copies(house) == 0
    notes = _notes(caplog)
    assert len(notes) == 1 and "never showed" in notes[0], notes
    head.person(mode="heat", setpoint=21.0)
    await hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()
    assert (house.row()["target"], house.row()["target_source"]) == (70, "head")
    assert house.parked_writes() == [_bare(TARGET)]


async def test_an_ignored_parked_write_is_given_up_while_its_room_is_disabled(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """Review 8 finding 2. The head ignores its parked write of 70; 10 s later the target moves
    to 68 and the room is disabled. An hour later no copy is left, and a person's turn-on at
    21.0 °C (70) enables the room with 70."""
    head = ParkedHead("a")
    head.parked = "ignore"
    house = await _house(hass, freezer, head=head)
    assert _copies(house) == 1
    await house.later(10)
    await _set_target(hass, house.eid("_primary_target"), 68.0)
    await house.switch("_primary_enable", False)
    await house.recompute()
    await house.later(3600)
    assert _copies(house) == 0
    head.person(mode="heat", setpoint=21.0)
    await hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()
    assert hass.states.get(house.eid("_primary_enable")).state == "on"
    assert (house.row()["target"], house.row()["target_source"]) == (70, "head"), (
        house.coord._head_writes_record().get(head.entity_id)
    )


class BlanksSetpointHead(ParkedHead):
    """Answers a bare setpoint while off by showing no setpoint at all, and stays off."""

    async def async_set_temperature(self, **kwargs: Any) -> None:
        if kwargs.get("hvac_mode") is None and self._attr_hvac_mode == HVACMode.OFF:
            self.received.append(("set_temperature", dict(kwargs)))
            self._attr_native_target_temperature = None
            self.async_write_ha_state()
            return
        await super().async_set_temperature(**kwargs)


async def test_a_head_that_shows_no_setpoint_after_a_parked_write_is_stopped_once_and_keeps_no_copy(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """Review 8 check, added A. The head never shows the write, so it is stopped with one
    warning once the write has gone unshown for ECHO_TIMEOUT, and no copy is left."""
    head = BlanksSetpointHead("a")
    house = await _house(hass, freezer, head=head)
    assert house.parked_writes() == [_bare(TARGET)]
    assert house.shows() == ("off", None)
    for _ in range(5):
        await house.later(120)
        await house.recompute()
    assert house.shows() == ("off", None)
    notes = _notes(caplog)
    assert len(notes) == 1 and "never showed" in notes[0], notes
    assert _copies(house) == 0, house.coord._head_writes_record().get(head.entity_id)
    assert house.parked_writes() == [_bare(TARGET)]


class WakesIntoDryHead(ParkedHead):
    """Turns on in Dry during a bare setpoint while off, without taking its value."""

    async def async_set_temperature(self, **kwargs: Any) -> None:
        if kwargs.get("hvac_mode") is None and self._attr_hvac_mode == HVACMode.OFF:
            self.received.append(("set_temperature", dict(kwargs)))
            self._attr_hvac_mode = HVACMode.DRY
            self.async_write_ha_state()
            return
        await super().async_set_temperature(**kwargs)


async def test_a_head_that_wakes_into_dry_in_a_room_that_allows_dry_is_put_back_off(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """Review 8 finding 4. A cooling house, a room that allows Dry. The head turns on in Dry
    during its parked write: a wake, one warning. That Dry is MXZ's doing, not a person's, so
    the room does not hold it, and the head is parked off again."""
    head = WakesIntoDryHead("a")
    house = await _house(hass, freezer, head=head, room={ZONE_ALLOW_DRY: True}, temps=(TARGET, HOT + 4))
    assert house.coord.data.state == "cool"
    await house.later(60)
    await house.recompute()
    notes = _notes(caplog)
    assert len(notes) == 1 and "turned on (dry)" in notes[0], notes
    assert house.shows()[0] == "off"
    assert house.row()["dry"] is None
    assert house.coord.heads.waking(head.entity_id) is False
    assert _degraded(caplog) == []


async def test_a_second_dry_soon_after_a_parked_write_is_put_back_off_and_a_later_switch_to_cool_is_adopted(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """Review 8 finding 4. As in the test above it: the second Dry 5 s after a parked write stops
    the head with one warning. The head is put back off, so its woken run ends there, and a
    person's switch to cool at 22.0 °C (71.5) twenty minutes later is adopted."""
    house = await _house(hass, freezer, room={ZONE_ALLOW_DRY: True}, temps=(TARGET, HOT + 4))
    assert house.coord.data.state == "cool"
    await house.later(3600)
    await house.target(69.0, temp=69.0)
    await house.later(5)
    await _dry_at_the_wall(house, None)
    assert _notes(caplog) == []
    await house.later(3600)
    await house.target(68.0, temp=68.0)
    await house.later(5)
    house.head.person(mode="dry")
    await hass.async_block_till_done()
    await house.later(60)
    await house.recompute()
    notes = _notes(caplog)
    assert len(notes) == 1 and "turned on (dry)" in notes[0], notes
    assert house.shows()[0] == "off"
    await house.later(1200)
    house.head.person(mode="cool", setpoint=22.0)
    await hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()
    assert (house.row()["target"], house.row()["target_source"]) == (71.5, "head")


class NoSetpointWhenOffHead(RefusesRunningSetpointHead):
    """Shows no setpoint whenever it is off, so MXZ never sends it a parked one."""

    @property
    def target_temperature(self) -> float | None:
        if self._attr_hvac_mode == HVACMode.OFF:
            return None
        return self._attr_native_target_temperature


async def test_an_esphome_head_that_shows_no_setpoint_while_off_forgets_a_setpoint_it_refused(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """Review 8 finding 5a. Such a head is never parked with a setpoint. It is an ESPHome head,
    so a setpoint it refused while running never went out (fix round 9): it is forgotten, and a
    later turn-on at it (22.0 °C, 71.5) is a person's, adopted. (Until fix round 9 this test
    asserted main's rule, which kept the refused value as MXZ's: the turn-on read as MXZ's and
    the target stayed 70 from Home Assistant.)"""
    head = NoSetpointWhenOffHead("a")
    house = await _house(hass, freezer, head=head)
    assert house.shows() == ("off", None)
    assert house.parked_writes() == []
    await set_room(hass, SENSORS[0], COLD)
    await house.recompute()
    assert house.shows() == ("heat", 69.8)
    await house.target(71.5)
    assert any(math.isclose(value, 21.944, abs_tol=0.01) for value in head.refused), head.refused
    await _set_target(hass, house.eid("_primary_target"), TARGET)
    await set_room(hass, SENSORS[0], TARGET)
    await house.recompute()
    for _ in range(2):
        await house.later(60)
        await house.recompute()
    assert house.shows() == ("off", None)
    assert house.parked_writes() == []
    head.person(mode="heat", setpoint=22.0)
    await hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()
    assert (house.row()["target"], house.row()["target_source"]) == (71.5, "head"), (
        house.coord._head_writes_record().get(head.entity_id)
    )


async def test_a_refused_parked_value_from_before_a_reload_is_forgotten_with_no_park_since(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """The head refuses its parked write of 70, its room is disabled, and the entry reloads, so
    MXZ never parks it again. A value sent before the start is timed from the start: an hour
    later a person's turn-on at 21.0 °C (70) enables the room with 70."""
    head = ParkedHead("a")
    head.parked = "refuse"
    house = await _house(hass, freezer, head=head)
    assert len(_notes(caplog)) == 1
    await _set_target(hass, house.eid("_primary_target"), 68.0)
    await house.switch("_primary_enable", False)
    await house.recompute()
    await house.later(10)
    await house.reload()
    await house.later(3600)
    assert house.shows() == ("off", 74.3)
    head.person(mode="heat", setpoint=21.0)
    await hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()
    assert hass.states.get(house.eid("_primary_enable")).state == "on"
    assert (house.row()["target"], house.row()["target_source"]) == (70, "head"), (
        house.coord._head_writes_record().get(head.entity_id)
    )


async def test_a_parked_write_given_up_at_a_dropout_keeps_its_copy_until_it_can_no_longer_land(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """SM-11 path (i) at a dropout. A head that shows calls late drops out 20 s after its parked
    write of 70 and comes back off at its old setpoint, so the target is sent once more. Both
    writes can still land, so both copies stay; the first lands, a person's 22.0 °C (71.5) is
    adopted, and the second 70 landing after it is MXZ's own."""
    head = LaggingHead("a")
    house = await _house(hass, freezer, head=head, before_enable=_lag_from_the_start)
    assert len(head.queue) == 1
    await house.later(20)
    await _dropout(house)
    await house.later(30)
    await house.recompute()
    assert len(head.queue) == 2 and not any("hvac_mode" in call[1] for call in head.queue)
    assert _copies(house) == 2
    head.show_next()
    await hass.async_block_till_done()
    assert house.shows() == ("off", 69.8)
    head.person(mode="heat", setpoint=22.0)
    await hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()
    assert (house.row()["target"], house.row()["target_source"]) == (71.5, "head")
    head.show_next()
    await hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()
    assert (house.row()["target"], house.row()["target_source"]) == (71.5, "head"), (
        house.coord._head_writes_record().get(head.entity_id)
    )


async def _lag_from_the_start(house: House) -> None:
    house.head.lagging = True


class RefusesBareWhileLaggingHead(LaggingHead):
    """While lagging, refuses a bare setpoint while off, as Home Assistant's ESPHome
    integration refuses a call it cannot send: nothing of it reaches the head."""

    async def async_set_temperature(self, **kwargs: Any) -> None:
        if self.lagging and kwargs.get("hvac_mode") is None and self._attr_hvac_mode == HVACMode.OFF:
            self.received.append(("set_temperature", dict(kwargs)))
            raise HomeAssistantError("invented refusal: the connection is down")
        await super().async_set_temperature(**kwargs)


async def test_a_refused_parked_write_leaves_no_copy_and_the_run_at_its_value_stays_mxzs(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """SM-11 path (i) through a refused call, on an ESPHome head. The parked write of 74.5 is
    refused (one warning); 5 s later MXZ runs the head at 74.5. Home Assistant's ESPHome
    integration raises only before it sends, so the refused 74.5 never went out: MXZ's write
    memory counts only the run's copy. The run lands; a person's 22.0 °C (71.5) is adopted and
    stays. (This test was
    test_a_refused_parked_write_that_went_through_keeps_its_copy_for_a_later_write_of_its_value,
    whose head raised after it had taken the call and kept both copies: fix round 8 took any
    refused call as one that might still land. The ESPHome integration cannot do that, and
    keeping the refused copy broke main's rule that a refused write leaves no copy, review 9
    finding 1.)"""
    head = RefusesBareWhileLaggingHead("a")
    house = await _house(hass, freezer, head=head)
    assert house.shows() == ("off", 69.8)
    await _parked_write_then_run_at_that_value(house, head)
    notes = _notes(caplog)
    assert len(notes) == 1 and "refused" in notes[0], notes
    # The run's mode and setpoint, one call to an ESPHome head.
    assert len(head.queue) == 1 and head.queue[0][1].get("hvac_mode") == HVACMode.HEAT
    assert _copies(house) == 1
    while head.queue:
        head.show_next()
        await hass.async_block_till_done()
    assert house.shows() == ("heat", 74.3)
    await _wall(house, 22.0)
    assert (house.row()["target"], house.row()["target_source"]) == (71.5, "head")
    assert _degraded(caplog) == []


async def test_a_value_kept_from_before_a_reload_leaves_the_store_a_minute_after_the_start_with_no_report(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """The head takes its parked write of 70 with no error and never shows it, so its copy stays
    for the minute after it. The target moves to 74, which the head already shows, and the entry
    reloads. The head reports nothing and is sent nothing after the start; the guard looks at
    the head at the start and arms its wakeup, so a minute after the start 70 is gone from MXZ's
    write memory and from the room state store, with no report to look at. (Until fix round 9
    this head refused the write, whose copy fix round 8 kept; a refused call now leaves none.)"""
    head = ParkedHead("a")
    head.parked = "ignore"
    house = await _house(hass, freezer, head=head)
    await set_room(hass, SENSORS[0], 74.0)
    await _set_target(hass, house.eid("_primary_target"), 74.0)
    await house.recompute()
    await house.reload()
    sent = len(house.parked_writes())
    memory = house.coord._head_writes_record()[head.entity_id]["temperature"]
    assert any(value == 70.0 for value, _copies in memory), memory
    await house.later(ECHO_TIMEOUT + 1)
    memory = house.coord._head_writes_record()[head.entity_id]["temperature"]
    assert not any(value == 70.0 for value, _copies in memory), memory
    assert len(house.parked_writes()) == sent
    assert house.shows() == ("off", 74.3)


# ---------------------------------------------------------------------------
# Review 9. A call an ESPHome head refused never went out: Home Assistant's ESPHome integration
# raises only before the command is written to the device (the connection is not up, or the
# call fails validation), so the copy the call counted is taken back and the entry it added is
# forgotten at once, on any ESPHome head, running, parked or unavailable, before or after a
# reload (finding 1 and Fable's added A; SM-11 path (ii) for a refused write). A setpoint MXZ
# sent with no error that the head never shows keeps its copy until its echo wait ends, the
# guard looks at every ESPHome head from the start, so that wait also ends across a reload
# whatever the head or its room is doing, and a report never passes it while it can still land
# (SM-11 path (ii) for a lost write). An expired value leaves no entry behind but the one the
# head shows (finding 2), and a pause that starts while the head has no state wants no setpoint
# of it (finding 3).
# ---------------------------------------------------------------------------


def _memory(house: House) -> list[list[Any]]:
    """MXZ's write memory of the parked head's setpoint, as the store keeps it."""
    return house.coord._head_writes_record().get(house.head.entity_id, {}).get("temperature", [])


async def _stored(house: House) -> list[list[Any]]:
    """The parked head's setpoint memory in the room state store."""
    saved = await saved_section(house.hass, house.entry, SECTION_HEAD_WRITES)
    return saved.get(house.head.entity_id, {}).get("temperature", [])


async def _wall(house: House, *setpoints: float) -> None:
    """A person presses each setpoint (°C) at the wall in turn, the head heating, and the adopt
    hold ends."""
    for setpoint in setpoints:
        house.head.person(mode="heat", setpoint=setpoint)
        await house.hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()


def _target_and_source(house: House) -> tuple[Any, Any]:
    return house.row()["target"], house.row()["target_source"]


class RefusesTheNextRunningSetpointHead(ParkedHead):
    """Refuses the next setpoint MXZ sends while it runs, once ``refuse_next`` is set."""

    def __init__(self, suffix: str) -> None:
        super().__init__(suffix)
        self.refuse_next = False
        self.refused: list[float] = []

    async def async_set_temperature(self, **kwargs: Any) -> None:
        if self.refuse_next and self._attr_hvac_mode != HVACMode.OFF:
            self.refuse_next = False
            self.received.append(("set_temperature", dict(kwargs)))
            self.refused.append(kwargs["temperature"])
            raise HomeAssistantError("invented refusal: one setpoint while running")
        await super().async_set_temperature(**kwargs)


@pytest.mark.parametrize("platform", [ESPHOME, "invented_local"])
async def test_a_running_setpoint_refused_before_a_reload_leaves_no_copy_and_a_later_press_of_it_is_adopted(
    hass: HomeAssistant, freezer: Any, platform: str,
) -> None:
    """Review 9 finding 1a (main's rule, test_a_refused_write_leaves_no_copy_in_the_store). The
    head heats at 70 and refuses MXZ's 74.5 (a target of 74) once; the entry reloads 5 s later
    while it still heats, and the retry of 74.5 lands. An hour later no copy is left, and a
    person's 22.0 °C (71.5) and then 23.5 °C (74.5) are both adopted. (At 49bd1a8 the ESPHome
    head kept the refused copy in the store, and the press of 74 read as MXZ's.) A head off
    ESPHome, the control, keeps main's rule."""
    head = RefusesTheNextRunningSetpointHead("a")
    house = await _house(hass, freezer, head=head, platform=platform)
    await set_room(hass, SENSORS[0], COLD)
    await house.recompute()
    assert house.shows() == ("heat", 69.8)
    head.refuse_next = True
    await house.target(74.0)
    assert len(head.refused) == 1
    assert house.shows() == ("heat", 69.8)
    assert _copies(house) == 0
    assert await _stored(house) == _memory(house)
    await house.later(5)
    await house.reload()
    assert house.shows() == ("heat", 74.3)
    await house.later(3600)
    assert _copies(house) == 0, _memory(house)
    await _wall(house, 22.0)
    assert _target_and_source(house) == (71.5, "head")
    await house.later(600)
    await _wall(house, 23.5)
    assert _target_and_source(house) == (74.5, "head"), _memory(house)


async def test_a_running_setpoint_refused_and_left_before_a_reload_is_forgotten_and_a_press_of_it_adopted(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """Review 9 finding 1b. The head heating at 70 refuses MXZ's 71.5; the target goes back to
    70 and the entry reloads 10 s later while the head still heats. An hour later a person's
    22.0 °C (71.5) is adopted: the refused 71.5 never went out, so nothing of it is MXZ's."""
    head = RefusesRunningSetpointHead("a")
    house = await _house(hass, freezer, head=head)
    await _refused_while_running(house)
    assert not any(value == 71.5 for value, _copies in _memory(house)), _memory(house)
    await house.later(10)
    await house.reload()
    assert house.shows() == ("heat", 69.8)
    await house.later(3600)
    assert _copies(house) == 0
    await _wall(house, 22.0)
    assert _target_and_source(house) == (71.5, "head"), _memory(house)


async def test_a_refused_parked_value_leaves_no_entry_across_a_reload_while_the_head_is_unavailable(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """Review 9 finding 1b. The head refuses its parked 70 (one warning); the target moves to
    74 with the room there, the head is unavailable across a reload and comes back heating at
    74.3 with the room cold. An hour later a person's 21.0 °C (70) is adopted."""
    head = ParkedHead("a")
    head.parked = "refuse"
    house = await _house(hass, freezer, head=head)
    assert len(_notes(caplog)) == 1
    assert not any(value == 70.0 for value, _copies in _memory(house)), _memory(house)
    await set_room(hass, SENSORS[0], 74.0)
    await _set_target(hass, house.eid("_primary_target"), 74.0)
    await house.recompute()
    head._attr_available = False
    head.async_write_ha_state()
    await hass.async_block_till_done()
    await house.later(10)
    await house.reload()
    await set_room(hass, SENSORS[0], COLD)
    head._attr_available = True
    head._attr_hvac_mode = HVACMode.HEAT
    head.async_write_ha_state()
    await hass.async_block_till_done()
    await house.recompute()
    assert house.shows() == ("heat", 74.3)
    await house.later(3600)
    assert _copies(house) == 0
    await _wall(house, 21.0)
    assert _target_and_source(house) == (70, "head"), _memory(house)


@pytest.mark.parametrize("switch", ["_primary_enable", "_coordinator_enable"])
async def test_a_refused_parked_value_is_not_in_the_store_after_a_reload_with_no_park(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, switch: str,
) -> None:
    """Review 9 finding 1c. The head refuses its parked 70; its room is disabled (or the
    Coordinator switch turned off) and the entry reloads, so nothing parks the head. Two
    minutes later 70 is in neither MXZ's write memory nor the room state store."""
    head = ParkedHead("a")
    head.parked = "refuse"
    house = await _house(hass, freezer, head=head)
    assert len(_notes(caplog)) == 1
    await _set_target(hass, house.eid("_primary_target"), 68.0)
    await house.switch(switch, False)
    await house.recompute()
    await house.later(10)
    await house.reload()
    assert house.shows() == ("off", 74.3)
    await house.later(ECHO_TIMEOUT + 60)
    memory, stored = _memory(house), await _stored(house)
    assert not any(value == 70.0 for value, _copies in memory + stored), (memory, stored)


@pytest.mark.parametrize("state", ["running", "unavailable", "disabled", "coordinator_off"])
async def test_a_lost_parked_value_kept_across_a_reload_leaves_the_store_a_minute_after_the_start(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, state: str,
) -> None:
    """Review 9 finding 1b and 1c, for a write that went out. The head takes MXZ's parked 70
    with no error and never shows it, so its copy stays for its echo wait. Twenty seconds later
    the head heats at a person's 71.5, is unavailable, or its room is disabled or the Coordinator
    switch off, and the entry reloads. A value kept from before the start is timed
    from the start, whatever the head or its room is doing: a minute after the reload 70 is in
    neither MXZ's write memory nor the room state store. (At 49bd1a8 the guard only watched a
    head it had seen off with a setpoint since the start, and armed no wakeup at the start.)"""
    head = ParkedHead("a")
    head.parked = "ignore"
    house = await _house(hass, freezer, head=head)
    assert house.parked_writes() == [_bare(TARGET)]
    assert _copies(house) == 1
    await house.later(20)
    if state == "running":
        # A person turns the head on at 22.0 °C (71.5), adopted; the room is below it, so the
        # head heats on across the reload and MXZ sends it nothing that could pass 70.
        await _wall(house, 22.0)
        assert _target_and_source(house) == (71.5, "head")
        assert house.shows() == ("heat", 71.6)
    elif state == "unavailable":
        head._attr_available = False
        head.async_write_ha_state()
    elif state == "disabled":
        await house.switch("_primary_enable", False)
    else:
        await house.switch("_coordinator_enable", False)
    await hass.async_block_till_done()
    await house.reload()
    memory = _memory(house)
    assert any(value == 70.0 for value, _copies in memory), memory
    if state == "running":
        assert house.shows() == ("heat", 71.6)
    await house.later(ECHO_TIMEOUT + 1)
    memory, stored = _memory(house), await _stored(house)
    assert not any(value == 70.0 for value, _copies in memory + stored), (state, memory, stored)


@pytest.mark.parametrize("reload", [False, True], ids=["no_reload", "reload"])
async def test_a_head_that_refuses_every_running_setpoint_counts_no_copy_of_it(
    hass: HomeAssistant, freezer: Any, reload: bool,
) -> None:
    """Fable's added A (review 9). The head heats and refuses MXZ's 71.5 at every compute, 30 s
    apart, for ten minutes: MXZ's write memory counts no copy at any time (at 49bd1a8 one more
    per retry, 22 in ten minutes). The target goes back to 70, and with or without a reload 5 s
    later, an hour later nothing of 71.5 is left."""
    head = RefusesRunningSetpointHead("a")
    house = await _house(hass, freezer, head=head)
    await set_room(hass, SENSORS[0], COLD)
    await house.recompute()
    assert house.shows() == ("heat", 69.8)
    await house.target(71.5)
    counts = [_copies(house)]
    for _ in range(20):
        await house.later(30)
        await house.recompute()
        counts.append(_copies(house))
    assert len(head.refused) > 10
    assert max(counts) == 0, counts
    await house.target(TARGET)
    await house.later(5)
    if reload:
        await house.reload()
    await house.later(3600)
    assert _copies(house) == 0
    assert not any(value == 71.5 for value, _copies in _memory(house)), _memory(house)


async def _ignored_then_run_at_the_shown_value(house: House) -> None:
    """The head, off showing 70, ignores MXZ's parked 71.5; the target goes back to 70 and the
    room turns cold, so MXZ runs the head at 70, the value it shows."""
    hass, head = house.hass, house.head
    head.parked = "ignore"
    await set_room(hass, SENSORS[0], 71.0)
    await _set_target(hass, house.eid("_primary_target"), 71.5)
    await house.recompute()
    assert house.shows() == ("off", 69.8)
    await _set_target(hass, house.eid("_primary_target"), TARGET)
    await set_room(hass, SENSORS[0], COLD)
    await house.recompute()
    assert house.shows() == ("heat", 69.8)
    head.parked = None


async def test_an_expired_write_of_the_shown_value_leaves_no_second_entry_to_take_a_press_after_a_reload(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """Review 9 finding 2a. The head shows 70, its parked 71.5 is ignored, and MXZ runs it at 70
    (memory [70, 71.5 (one copy), 70 (one copy)]). Ten minutes later both echo waits are long
    over: only the 70 the head shows is left, so after the head parks and the entry reloads a
    person's turn-on at 23.5 °C (74.5) and then 21.0 °C (70) are both adopted. (At 49bd1a8 a
    second [70, 0] was left, which the reload gave a new wait, and it took the press of 70.)"""
    head = ParkedHead("a")
    house = await _house(hass, freezer, head=head)
    assert _memory(house) == [[70.0, 0]]
    await _ignored_then_run_at_the_shown_value(house)
    await house.later(600)
    await set_room(hass, SENSORS[0], TARGET)
    await house.recompute()
    assert house.shows() == ("off", 69.8)
    assert _memory(house) == [[70.0, 0]]
    await house.reload()
    await house.later(5)
    await _wall(house, 23.5)
    assert _target_and_source(house) == (74.5, "head")
    await _wall(house, 21.0)
    assert _target_and_source(house) == (70, "head"), _memory(house)


async def test_a_clean_memory_after_a_reload_adopts_a_press_back_to_its_value(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """Review 9's control for finding 2a: from [70, 0] alone, after the same wait and reload, a
    person's 22.0 °C (71.5) and then 21.0 °C (70) are both adopted."""
    house = await _house(hass, freezer, head=ParkedHead("a"))
    assert _memory(house) == [[70.0, 0]]
    await house.later(600)
    await house.reload()
    await house.later(5)
    await _wall(house, 22.0)
    assert _target_and_source(house) == (71.5, "head")
    await _wall(house, 21.0)
    assert _target_and_source(house) == (70, "head")


async def test_ignored_writes_followed_by_a_run_at_the_shown_value_leave_one_entry_however_often(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """Review 9 finding 2b. Three times over, the head ignores a parked 71.5 and MXZ then runs it
    at the 70 it shows; a minute later it parks. MXZ's write memory and the store hold only the
    70 the head shows (at 49bd1a8 one more [70, 0] per cycle)."""
    head = ParkedHead("a")
    house = await _house(hass, freezer, head=head)
    for _ in range(3):
        await _ignored_then_run_at_the_shown_value(house)
        await house.later(ECHO_TIMEOUT + 10)
        await set_room(hass, SENSORS[0], TARGET)
        await house.recompute()
        assert house.shows() == ("off", 69.8)
    assert _memory(house) == [[70.0, 0]]
    assert await _stored(house) == [[70.0, 0]]


async def _unavailable(house: House) -> None:
    house.head._attr_available = False
    house.head.async_write_ha_state()
    await house.hass.async_block_till_done()


async def _back_heating(house: House) -> None:
    house.head._attr_available = True
    house.head._attr_hvac_mode = HVACMode.HEAT
    house.head.async_write_ha_state()
    await house.hass.async_block_till_done()


_PAUSE_ROOM = {ZONE_OPENING_PAUSE: True, ZONE_OPENING_ENTITY: WINDOW, ZONE_OPENING_OPEN_DELAY: 0}


async def test_a_pause_that_starts_while_the_head_is_unavailable_wants_no_setpoint_of_it(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """Review 9 finding 3. The head drops out 2 s after a parked write it has not shown; the
    window opens 2 s later, so the room is paused while the head has no state; the head is back
    heating 2 s after that, inside the wake window. The pause wants no setpoint of the head, so
    the turn-on puts nothing in doubt: no warning. (At 49bd1a8 the paused head with no state
    was skipped as if at a start, the guard was never told, and the head was stopped as woken.)"""
    hass.states.async_set(WINDOW, "off")
    head = ParkedHead("a")
    head.parked = "ignore"
    house = await _house(hass, freezer, head=head, room=_PAUSE_ROOM)
    assert house.parked_writes() == [_bare(TARGET)]
    await house.later(2)
    await _unavailable(house)
    await house.later(2)
    hass.states.async_set(WINDOW, "on")
    await hass.async_block_till_done()
    await house.recompute()
    assert house.coord.openings.paused(house.coord.zones[0])
    await house.later(2)
    await _back_heating(house)
    assert _notes(caplog) == []


async def test_a_pause_that_starts_while_the_head_shows_its_state_wants_no_setpoint_of_it(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """Review 9's control for finding 3: the same with no dropout. The pause's off tells the
    guard, so a person's turn-on 6 s after the parked write logs nothing."""
    hass.states.async_set(WINDOW, "off")
    head = ParkedHead("a")
    head.parked = "ignore"
    house = await _house(hass, freezer, head=head, room=_PAUSE_ROOM)
    assert house.parked_writes() == [_bare(TARGET)]
    await house.later(4)
    hass.states.async_set(WINDOW, "on")
    await hass.async_block_till_done()
    await house.recompute()
    assert house.coord.openings.paused(house.coord.zones[0])
    await house.later(2)
    head.person(mode="heat")
    await hass.async_block_till_done()
    assert _notes(caplog) == []


async def test_a_head_back_from_unavailable_in_a_pause_is_parked_by_it_with_no_warning_and_its_parked_setpoints_go_on(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """Review 9 finding 3, decided. The head shows MXZ's parked 70, drops out, the window
    opens while it has no state, and it is back heating 6 s after the write. A head back from
    unavailable is no person (test_a_head_coming_back_from_unavailable_is_no_person), so the
    pause turns it off, with no warning, and nothing of that run counts against the head. Once
    the window closes it is parked with the target, a new target is sent to it, and a person's
    turn-on at that setpoint inside its wake window is the first thing in doubt this run: the
    person's, not a wake. (At 49bd1a8 the return used up that one doubt, so the turn-on stopped
    the head with a warning.)"""
    hass.states.async_set(WINDOW, "off")
    head = ParkedHead("a")
    house = await _house(hass, freezer, head=head, room=_PAUSE_ROOM)
    assert house.parked_writes() == [_bare(TARGET)]
    assert house.shows() == ("off", 69.8)
    await house.later(2)
    await _unavailable(house)
    await house.later(2)
    hass.states.async_set(WINDOW, "on")
    await hass.async_block_till_done()
    await house.recompute()
    await house.later(2)
    await _back_heating(house)
    await house.later(HELD)
    await house.recompute()
    assert house.shows()[0] == "off"
    assert _notes(caplog) == []
    hass.states.async_set(WINDOW, "off")
    await hass.async_block_till_done()
    await house.later(house.coord.zones[0].opening_close_delay + 1)
    await house.recompute()
    assert not house.coord.openings.paused(house.coord.zones[0])
    assert house.shows() == ("off", 69.8)
    await house.target(68.0)
    assert house.parked_writes()[-1] == _bare(68.0)
    assert house.shows() == ("off", 68.0)
    await house.later(5)
    head.person(mode="heat")
    await hass.async_block_till_done()
    assert _notes(caplog) == []


class LaggingDroppingHead(LaggingHead):
    """A lagging head that takes a setpoint at ``drop_c`` °C with no error and never shows it:
    a write that went out and was lost."""

    def __init__(self, suffix: str) -> None:
        super().__init__(suffix)
        self.drop_c: float | None = None

    async def async_set_temperature(self, **kwargs: Any) -> None:
        value = kwargs.get("temperature")
        if self.drop_c is not None and value is not None and math.isclose(value, self.drop_c, abs_tol=0.15):
            self.received.append(("set_temperature", dict(kwargs)))
            return
        await super().async_set_temperature(**kwargs)


async def test_a_press_of_a_lost_value_within_its_echo_wait_passes_no_write_still_queued(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """SM-11 path (ii) for a lost write (review 9 finding 4b). The head heats at 74.3 and lags:
    MXZ's 70 waits there; MXZ's 71.5 goes out with no error and the head loses it. Ten seconds
    later a person presses 22.0 °C (71.5), which MXZ cannot tell from its 71.5 landing, then
    23.0 °C (73.5), which is adopted. The 70 still queued can still land, so the press of 71.5
    passes it by: when it lands it is MXZ's own and the person's 73.5 stays. (At 49bd1a8 the press of 72
    passed the 70, which was adopted over the 73 when it landed.)"""
    head = LaggingDroppingHead("a")
    house = await _house(hass, freezer, head=head)
    await _set_target(hass, house.eid("_primary_target"), 74.0)
    await set_room(hass, SENSORS[0], COLD)
    await house.recompute()
    assert house.shows() == ("heat", 74.3)
    head.lagging = True
    await house.target(TARGET)
    assert len(head.queue) == 1
    head.drop_c = 21.944
    await house.target(71.5)
    head.drop_c = None
    assert len(head.queue) == 1
    await house.later(10)
    await _wall(house, 22.0, 23.0)
    assert _target_and_source(house) == (73.5, "head")
    head.show_next()
    await hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()
    assert _target_and_source(house) == (73.5, "head"), _memory(house)


# ---------------------------------------------------------------------------
# Review 10. A refused call never went out, so it changes no echo wait: a lost write of its value
# still leaves a minute after it went out (finding 1). A write into an empty memory while the
# head shows no setpoint sits first, where nothing but a report of it says the head showed it:
# refused, it leaves nothing, and lost, it is forgotten once its echo wait ends (finding 2). And
# a delivery tells the guard whether the room wants a setpoint of the head before it sends
# anything, so a refused off call still counts (finding 3, and the check's added A).
# ---------------------------------------------------------------------------


class LosesOneThenRefusesRunsHead(ParkedHead):
    """Takes the next running setpoint with no error and never shows it (``lose_next``; every
    one while ``lose_runs`` is set), and refuses every running setpoint while ``refuse_runs``
    is set, and every setpoint or mode call while ``refuse_all`` is (the connection is down)."""

    def __init__(self, suffix: str) -> None:
        super().__init__(suffix)
        self.lose_next = False
        self.lose_runs = False
        self.refuse_runs = False
        self.refuse_all = False
        self.refused_count = 0
        self.lost_count = 0

    async def async_set_temperature(self, **kwargs: Any) -> None:
        if self._attr_hvac_mode != HVACMode.OFF and (self.lose_next or self.lose_runs):
            self.lose_next = False
            self.received.append(("set_temperature", dict(kwargs)))
            self.lost_count += 1
            return
        if self.refuse_all or (self._attr_hvac_mode != HVACMode.OFF and self.refuse_runs):
            self.received.append(("set_temperature", dict(kwargs)))
            self.refused_count += 1
            raise HomeAssistantError("invented ESPHome refusal: connection down")
        await super().async_set_temperature(**kwargs)

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        if self.refuse_all:
            self.received.append(("set_hvac_mode", {"hvac_mode": str(hvac_mode)}))
            self.refused_count += 1
            raise HomeAssistantError("invented ESPHome refusal: connection down")
        await super().async_set_hvac_mode(hvac_mode)


async def _a_lost_71_5_then(house: House, head: LosesOneThenRefusesRunsHead) -> None:
    """The head heats at 69.8 (70); MXZ's 71.5 goes out with no error at t = 0 and is lost, and
    the target goes back to 70."""
    await set_room(house.hass, SENSORS[0], COLD)
    await house.recompute()
    assert house.shows() == ("heat", 69.8)
    head.lose_next = True
    await house.target(71.5)
    assert head.lost_count == 1
    assert _memory(house) == [[70.0, 0], [71.5, 1]]
    await _set_target(house.hass, house.eid("_primary_target"), TARGET)
    await house.recompute()
    assert _memory(house) == [[70.0, 0], [71.5, 1]]


async def test_a_refused_retry_does_not_restart_the_echo_wait_of_a_lost_write_of_its_value(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """Review 10 finding 1a. MXZ's 71.5 is lost at t = 0. At t = 40 one retry of 71.5 is refused:
    it never went out. At t = 65, 65 s after the only 71.5 that went out, the 71.5 has left the
    memory and a person's press of 22.0 °C (71.5) is adopted. (At cb0caa6 the refusal restarted 72's
    echo wait, so 72 was still held at t = 65 and the press read as MXZ's.)"""
    head = LosesOneThenRefusesRunsHead("a")
    house = await _house(hass, freezer, head=head)
    await _a_lost_71_5_then(house, head)
    await house.later(40)
    head.refuse_runs = True
    await house.target(71.5)
    assert head.refused_count == 1
    assert _memory(house) == [[70.0, 0], [71.5, 1]]
    await house.later(5)
    head.refuse_runs = False
    await house.target(TARGET)
    await house.later(20)
    at_65 = _memory(house)
    await _wall(house, 22.0)
    assert (at_65, _target_and_source(house)) == ([[70.0, 0]], (71.5, "head")), _memory(house)


async def test_a_lost_write_leaves_the_memory_at_the_end_of_its_echo_wait_with_no_retry(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """The same steps as the test above, with no refused retry: at t = 65 the lost 71.5 has left
    the memory and the press of 71.5 is adopted."""
    head = LosesOneThenRefusesRunsHead("a")
    house = await _house(hass, freezer, head=head)
    await _a_lost_71_5_then(house, head)
    await house.later(65)
    at_65 = _memory(house)
    await _wall(house, 22.0)
    assert (at_65, _target_and_source(house)) == ([[70.0, 0]], (71.5, "head")), _memory(house)


async def test_a_refused_call_with_no_setpoint_leaves_the_echo_wait_of_a_lost_write(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """The negative of the test above: a refused call that sends no setpoint (the off call of a
    room disabled 20 s after MXZ's lost 71.5) changes no echo wait. MXZ starts two minutes before
    the 71.5 goes out, so a wait timed from the start would be over at once. A person's press of
    22.0 °C (71.5) 30 s after the 71.5 went out still reads as MXZ's 71.5 landing, as any press
    of a lost value inside its echo wait does, and a minute after the 71.5 went out it has left
    the memory. (The head loses every 71.5, so whether one compute or two sent it, all are
    lost.)"""
    head = LosesOneThenRefusesRunsHead("a")
    house = await _house(hass, freezer, head=head)
    await house.later(120)
    await set_room(hass, SENSORS[0], COLD)
    await house.recompute()
    assert house.shows() == ("heat", 69.8)
    head.lose_runs = True
    await house.target(71.5)
    head.lose_runs = False
    assert head.lost_count >= 1
    lost = _memory(house)
    assert lost[0] == [70.0, 0] and lost[-1][0] == 71.5 and lost[-1][1] >= 1, lost
    await _set_target(hass, house.eid("_primary_target"), TARGET)
    await house.recompute()
    await house.later(20)
    head.refuse_all = True
    await house.switch("_primary_enable", False)
    await house.recompute()
    head.refuse_all = False
    assert ("set_hvac_mode", {"hvac_mode": "off"}) in head.received
    assert _memory(house) == lost
    await house.switch("_primary_enable", True)
    await house.later(10)
    head.person(mode="heat", setpoint=22.0)
    await hass.async_block_till_done()
    assert any(value == 71.5 for value, _ in _memory(house)), _memory(house)
    await house.later(ECHO_TIMEOUT - 30)
    assert not any(value == 71.5 and copies for value, copies in _memory(house)), _memory(house)


async def test_refused_retries_for_ten_minutes_do_not_keep_a_lost_write(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """Review 10 finding 1b. MXZ's 71.5 is lost at t = 0 and every retry of it, 30 s apart for ten
    minutes, is refused. The 71.5 leaves the memory and the store a minute after the one that
    went out, and no retry ever counts a second copy. (At cb0caa6 each refusal restarted the
    wait, so the 72 was still held with a copy after ten minutes.)"""
    head = LosesOneThenRefusesRunsHead("a")
    house = await _house(hass, freezer, head=head)
    await set_room(hass, SENSORS[0], COLD)
    await house.recompute()
    assert house.shows() == ("heat", 69.8)
    head.lose_next = True
    await house.target(71.5)
    assert head.lost_count == 1
    assert _copies(house) == 1
    head.refuse_runs = True
    seen = []
    for _ in range(20):
        await house.later(30)
        await house.recompute()
        seen.append(_copies(house))
    assert head.refused_count >= 20
    assert set(seen[1:]) == {0}, seen
    assert max(seen) <= 1, seen
    assert not any(value == 71.5 for value, _ in _memory(house)), _memory(house)
    assert not any(value == 71.5 for value, _ in await _stored(house)), await _stored(house)


async def test_a_refused_retry_after_a_reload_does_not_restart_the_wait_of_a_value_kept_from_before_it(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """Review 10 finding 1c. A lost parked 70 is kept across a reload, so its echo wait ends a
    minute after the start. A retry of 70 refused 40 s after the start never went out: at 65 s
    the 70 has left the memory and a person's press of 21.0 °C (70) is adopted. (At cb0caa6 the
    refusal restarted 70's wait and the press read as MXZ's.)"""
    head = LosesOneThenRefusesRunsHead("a")
    head.parked = "ignore"
    house = await _house(hass, freezer, head=head)
    assert house.parked_writes() == [_bare(TARGET)]
    assert _memory(house) == [[74.3, 0], [70.0, 1]]
    await set_room(hass, SENSORS[0], 74.0)
    await _set_target(hass, house.eid("_primary_target"), 74.0)
    await house.recompute()
    await house.later(20)
    await house.reload()
    assert _memory(house) == [[74.3, 0], [70.0, 1]]
    await house.later(40)
    head.parked = None
    head.refuse_all = True
    await set_room(hass, SENSORS[0], COLD)
    await _set_target(hass, house.eid("_primary_target"), TARGET)
    await house.recompute()
    assert head.refused_count == 1
    assert _memory(house) == [[74.3, 0], [70.0, 1]]
    await house.later(5)
    await set_room(hass, SENSORS[0], 74.0)
    await _set_target(hass, house.eid("_primary_target"), 74.0)
    await house.recompute()
    head.refuse_all = False
    assert _memory(house) == [[74.3, 0], [70.0, 1]]
    await house.later(20)
    at_65 = _memory(house)
    await _wall(house, 21.0)
    assert (at_65, _target_and_source(house)) == ([[74.3, 0]], (70, "head")), _memory(house)


class NoSetpointFirstHeatHead(NoSetpointWhenOffHead):
    """Shows no setpoint while off, and refuses (``first="refuse"``) or takes with no error and
    loses (``first="lose"``) the first call that turns it to heat."""

    def __init__(self, suffix: str, *, first: str) -> None:
        super().__init__(suffix)
        self.first = first
        self.first_done = False

    async def async_set_temperature(self, **kwargs: Any) -> None:
        if not self.first_done and kwargs.get("hvac_mode") == HVACMode.HEAT:
            self.first_done = True
            self.received.append(("set_temperature", dict(kwargs)))
            if self.first == "refuse":
                raise HomeAssistantError("invented ESPHome refusal: connection down")
            return
        await super().async_set_temperature(**kwargs)


async def _first_heat_then_satisfied(house: House) -> None:
    """The room calls for heat at 70 with MXZ's write memory empty and the head off showing no
    setpoint; the first heat call is refused or lost, and the target drops to 64."""
    assert house.shows() == ("off", None)
    assert _memory(house) == []
    await set_room(house.hass, SENSORS[0], COLD)
    await house.recompute()
    assert house.head.first_done is True
    assert house.shows() == ("off", None)
    await _set_target(house.hass, house.eid("_primary_target"), 64.0)
    await house.recompute()
    assert house.shows() == ("off", None)


async def test_a_refused_first_write_while_the_head_shows_no_setpoint_leaves_no_entry(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """Review 10 finding 2a. The first write into an empty memory, while the head shows no
    setpoint, is refused: it never went out, so the memory and the store keep nothing of it,
    and an hour and a reload later a turn-on at 21.0 °C (70) is a person's, adopted. (At
    cb0caa6 the write sat first, where the forget step never looked, and [[70.0, 0]] stayed for
    good.)"""
    head = NoSetpointFirstHeatHead("a", first="refuse")
    house = await _house(hass, freezer, head=head)
    await _first_heat_then_satisfied(house)
    now = (_memory(house), await _stored(house))
    await house.later(3600)
    await house.reload()
    await house.later(10)
    await _wall(house, 21.0)
    assert (now, _target_and_source(house)) == (([], []), (70, "head")), _memory(house)


async def test_a_refused_first_write_while_the_head_shows_a_setpoint_leaves_no_entry(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """The same with the head showing 74.3 before the refused write: only that is left, and a
    turn-on at 21.0 °C (70) an hour and a reload later is adopted."""
    head = ParkedHead("a")
    head.parked = "refuse"
    house = await _house(hass, freezer, head=head)
    assert _memory(house) == [[74.3, 0]]
    await _set_target(hass, house.eid("_primary_target"), 64.0)
    await house.recompute()
    await house.later(3600)
    await house.reload()
    await house.later(10)
    await _wall(house, 21.0)
    assert _target_and_source(house) == (70, "head"), _memory(house)


async def test_a_lost_first_write_while_the_head_shows_no_setpoint_is_forgotten_after_its_echo_wait(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """Review 10 finding 2b. The first write into an empty memory, while the head shows no
    setpoint, goes out with no error and is lost. A minute later it has left the memory and the
    store (the head never showed it), and a turn-on at 21.0 °C (70) is a person's, adopted. (At
    cb0caa6 [[70.0, 0]] stayed for good.)"""
    head = NoSetpointFirstHeatHead("a", first="lose")
    house = await _house(hass, freezer, head=head)
    await _first_heat_then_satisfied(house)
    assert _memory(house) == [[None, 0], [70.0, 1]]
    await house.later(ECHO_TIMEOUT + 1)
    after = (_memory(house), await _stored(house))
    await house.later(7200)
    await _wall(house, 21.0)
    assert (after, _target_and_source(house)) == (([], []), (70, "head")), _memory(house)


async def test_a_lost_first_write_kept_across_a_reload_is_forgotten_a_minute_after_the_start(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """Finding 2b across a reload: the lost first write is in the store at the reload, and it
    leaves a minute after the start, the head still showing no setpoint."""
    head = NoSetpointFirstHeatHead("a", first="lose")
    house = await _house(hass, freezer, head=head)
    await _first_heat_then_satisfied(house)
    await house.later(10)
    await house.reload()
    assert _memory(house) == [[None, 0], [70.0, 1]]
    await house.later(ECHO_TIMEOUT + 1)
    assert (_memory(house), await _stored(house)) == ([], [])
    await _wall(house, 21.0)
    assert _target_and_source(house) == (70, "head"), _memory(house)


async def test_a_lost_first_write_while_the_head_shows_a_setpoint_is_forgotten_after_its_echo_wait(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """The same with the head showing 74.3 before the lost write: the 70 leaves after its echo
    wait and a turn-on at 21.0 °C (70) is adopted."""
    head = ParkedHead("a")
    head.parked = "ignore"
    house = await _house(hass, freezer, head=head)
    assert house.parked_writes() == [_bare(TARGET)]
    await _set_target(hass, house.eid("_primary_target"), 64.0)
    await house.recompute()
    await house.later(7200)
    assert not any(value == TARGET for value, _ in _memory(house)), _memory(house)
    await _wall(house, 21.0)
    assert _target_and_source(house) == (70, "head"), _memory(house)


async def test_a_first_write_the_head_shows_stays_as_what_it_shows(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """The forget step's other side: a first write into an empty memory that the head takes
    and shows stays, as what the head shows, after its echo wait. A turn-on at it later is the
    head's own setpoint, as on main, and is not adopted."""
    head = NoSetpointWhenOffHead("a")
    house = await _house(hass, freezer, head=head)
    assert house.shows() == ("off", None)
    assert _memory(house) == []
    await set_room(hass, SENSORS[0], COLD)
    await house.recompute()
    assert house.shows() == ("heat", 69.8)
    await house.later(ECHO_TIMEOUT + 1)
    assert _memory(house) == [[70.0, 0]]


def _guard_notes(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The parked setpoint guard's warnings alone: a refused off call to a head is its room's
    degraded command, as on main, and is logged as such."""
    return [message for message in _notes(caplog) if "parked setpoints" in message]


class RefusesOffWhileUnknownHead(ParkedHead):
    """Reports ``unknown`` while its mode is None (ESPHome before its first climate state), and
    refuses a mode call then (the connection is not up)."""

    def __init__(self, suffix: str) -> None:
        super().__init__(suffix)
        self.refused_off = 0

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        if self._attr_hvac_mode is None:
            self.refused_off += 1
            self.received.append(("set_hvac_mode", {"hvac_mode": str(hvac_mode)}))
            raise HomeAssistantError("invented ESPHome refusal: connection not up")
        await super().async_set_hvac_mode(hvac_mode)


async def _unknown(house: House, *, stays: bool = True) -> None:
    """The head reports ``unknown``; ``stays``: it is still unknown once MXZ has answered (a head
    that takes the off MXZ sends it at once is not)."""
    house.head._attr_hvac_mode = None
    house.head.async_write_ha_state()
    await house.hass.async_block_till_done()
    if stays:
        assert house.hass.states.get(house.head.entity_id).state == "unknown"


@pytest.mark.parametrize("state", ["eco", "standby", "disabled"])
async def test_a_refused_off_call_still_tells_the_guard_the_room_wants_no_setpoint(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, state: str,
) -> None:
    """Review 10 finding 3. Two seconds after an unshown parked write the head reports unknown;
    eco, a standby hold or disabling the room then starts, and the off call MXZ sends is
    refused. The room wants no setpoint of the head all the same, so the head reporting heat
    inside the wake window is its person's run, with no warning. (At cb0caa6 the guard was told
    only once the off call had gone through, and the head was stopped as woken.)"""
    head = RefusesOffWhileUnknownHead("a")
    head.parked = "ignore"
    options = STANDBY if state == "standby" else None
    if state == "standby":
        hass.states.async_set(HOLD_SENSOR, "off")
    house = await _house(hass, freezer, head=head, options=options)
    assert house.parked_writes() == [_bare(TARGET)]
    await house.later(2)
    await _unknown(house)
    await house.later(2)
    if state == "eco":
        await house.switch("_eco_idle", True)
    elif state == "standby":
        hass.states.async_set(HOLD_SENSOR, "on")
        await hass.async_block_till_done()
    else:
        await house.switch("_primary_enable", False)
    await house.recompute()
    assert head.refused_off >= 1
    await house.later(2)
    head._attr_hvac_mode = HVACMode.HEAT
    head.async_write_ha_state()
    await hass.async_block_till_done()
    assert _guard_notes(caplog) == []
    assert house.coord.heads._parked._heads[head.entity_id].stopped is False


async def test_a_turn_on_after_a_refused_off_call_in_a_disabled_room_enables_it(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """Review 10 finding 3, what a person sees. The room is disabled while the head is unknown
    and the off call is refused; the head comes back off and a person turns it on at 21.0 °C
    (70) inside the wake window. The turn-on enables the room, with no warning. (At cb0caa6 it
    was read as a wake: a warning, and the room stayed disabled.)"""
    head = RefusesOffWhileUnknownHead("a")
    head.parked = "ignore"
    house = await _house(hass, freezer, head=head)
    assert house.parked_writes() == [_bare(TARGET)]
    await house.later(2)
    await _unknown(house)
    await house.later(2)
    await house.switch("_primary_enable", False)
    await house.recompute()
    assert head.refused_off >= 1
    head._attr_hvac_mode = HVACMode.OFF
    head.async_write_ha_state()
    head.person(mode="heat", setpoint=21.0)
    await hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()
    assert (_guard_notes(caplog), house.coord.zones[0].enable) == ([], True)


async def test_a_pause_that_starts_while_the_head_is_unknown_and_refuses_off_wants_no_setpoint(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """The same steps under a door/window pause, which skips a head with no state and tells the
    guard so: no warning."""
    hass.states.async_set(WINDOW, "off")
    head = RefusesOffWhileUnknownHead("a")
    head.parked = "ignore"
    room = {ZONE_OPENING_PAUSE: True, ZONE_OPENING_ENTITY: WINDOW, ZONE_OPENING_OPEN_DELAY: 0}
    house = await _house(hass, freezer, head=head, room=room)
    assert house.parked_writes() == [_bare(TARGET)]
    await house.later(2)
    await _unknown(house)
    await house.later(2)
    hass.states.async_set(WINDOW, "on")
    await hass.async_block_till_done()
    await house.recompute()
    assert house.coord.openings.paused(house.coord.zones[0])
    await house.later(2)
    head._attr_hvac_mode = HVACMode.HEAT
    head.async_write_ha_state()
    await hass.async_block_till_done()
    assert _guard_notes(caplog) == []


@pytest.mark.parametrize("refuses", [True, False], ids=["off_refused", "off_taken"])
async def test_a_run_during_eco_after_a_refused_off_call_puts_nothing_in_doubt(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, refuses: bool,
) -> None:
    """Review 10 check, added A: finding 3 outside the wake window. Twice, 20 s after a shown
    parked write, the head reports unknown and eco starts; a person runs the head at 23.5 °C
    (74.3), its setpoint from before the write, during eco. The room wants no setpoint of the
    head in eco, whether or not the off call went through, so neither run puts anything in
    doubt: no warning, and the head ends parked at the target. (At cb0caa6, with the off call
    refused, the first run used the run's one benefit of the doubt and the second stopped the
    head at 74.3.)"""
    head = RefusesOffWhileUnknownHead("a") if refuses else ParkedHead("a")
    house = await _house(hass, freezer, head=head)
    assert house.parked_writes() == [_bare(TARGET)]
    assert house.shows() == ("off", 69.8)
    guard = house.coord.heads._parked
    spells = []
    for _ in range(2):
        await house.later(20)
        await _unknown(house, stays=refuses)
        await house.later(2)
        await house.switch("_eco_idle", True)
        await house.recompute()
        idle = guard._heads[head.entity_id].idle
        head.person(mode="heat", setpoint=23.5)
        await hass.async_block_till_done()
        await house.recompute()
        await house.later(30)
        await house.recompute()
        assert house.shows()[0] == "off", house.shows()
        await house.switch("_eco_idle", False)
        await house.recompute()
        await house.later(30)
        await house.recompute()
        state = guard._heads[head.entity_id]
        spells.append((idle, state.doubted, state.stopped))
    assert spells == [(True, False, False)] * 2
    assert _guard_notes(caplog) == []
    assert house.shows() == ("off", 69.8)


async def test_a_press_read_before_the_wakeup_after_a_lost_first_write_is_adopted(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """Finding 2b when the person's turn-on at the lost value is the report that finds its echo
    wait over, before the guard's wakeup has run: the look that report makes judges the first
    entry by what the head showed before it (no setpoint), not by the press itself, so the 70 is
    forgotten and the turn-on at 21.0 °C (70) is adopted."""
    head = NoSetpointFirstHeatHead("a", first="lose")
    house = await _house(hass, freezer, head=head)
    await _first_heat_then_satisfied(house)
    assert _memory(house) == [[None, 0], [70.0, 1]]
    freezer.tick(timedelta(seconds=ECHO_TIMEOUT + 1))
    head.person(mode="heat", setpoint=21.0)
    await hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()
    assert _target_and_source(house) == (70, "head"), _memory(house)


# ---------------------------------------------------------------------------
# Review 11: a setpoint the head showed stays MXZ's when a later write of it fails while the head
# shows none, and a refused call that would have run the head changes nothing the guard knows.


class FailsTheNextHeatHead(NoSetpointWhenOffHead):
    """Shows no setpoint while off; ``fail_next`` makes it refuse (``"refuse"``) or take with no
    error and lose (``"lose"``) the next call that turns it to heat."""

    def __init__(self, suffix: str) -> None:
        super().__init__(suffix)
        self.fail_next: str | None = None
        self.failed = 0

    async def async_set_temperature(self, **kwargs: Any) -> None:
        if self.fail_next is not None and kwargs.get("hvac_mode") == HVACMode.HEAT:
            outcome, self.fail_next = self.fail_next, None
            self.failed += 1
            self.received.append(("set_temperature", dict(kwargs)))
            if outcome == "refuse":
                raise HomeAssistantError("invented ESPHome refusal: connection down")
            return
        await super().async_set_temperature(**kwargs)


async def _shown_then_parked_blank(house: House) -> None:
    """The head runs at 21.0 °C (69.8), so MXZ's write memory holds 70 as what it showed, then is
    parked and shows no setpoint."""
    await set_room(house.hass, SENSORS[0], COLD)
    await house.recompute()
    assert house.shows() == ("heat", 69.8)
    assert _memory(house) == [[70.0, 0]]
    await set_room(house.hass, SENSORS[0], 72.0)
    await house.recompute()
    assert (house.shows(), _memory(house)) == (("off", None), [[70.0, 0]])


async def _a_failed_heat_at_the_shown_value(house: House, outcome: str) -> None:
    """The room calls for heat again and the heat call at 70 fails (``outcome``); then the
    schedule lowers the target to 64 (held as 64.5) and the room is satisfied."""
    house.head.fail_next = outcome
    await set_room(house.hass, SENSORS[0], COLD)
    await house.recompute()
    assert house.head.failed == 1
    assert house.shows() == ("off", None)
    await _set_target(house.hass, house.eid("_primary_target"), 64.0)
    await house.recompute()
    assert house.shows() == ("off", None)


@pytest.mark.parametrize("outcome", ["refuse", "lose"])
async def test_a_setpoint_the_head_showed_is_kept_when_a_heat_call_at_it_fails_while_it_shows_none(
    hass: HomeAssistant, freezer: Any, outcome: str,
) -> None:
    """Review 11 finding 1. The head showed 70 while it ran, then parked off showing no setpoint.
    A later heat call at 70 is refused, or lost and its echo wait ends. The 70 was what the head
    showed, so MXZ's write memory keeps it, and a plain turn-on at the wall at the head's old
    21.0 °C (69.8) is no change: the schedule's 64 (held as 64.5) stays. (At f944ab1 the failed write merged into
    the shown entry and the forget step took both, so the turn-on was adopted as 70 from the
    head.)"""
    head = FailsTheNextHeatHead("a")
    house = await _house(hass, freezer, head=head)
    await _shown_then_parked_blank(house)
    await _a_failed_heat_at_the_shown_value(house, outcome)
    await house.later(ECHO_TIMEOUT + 5)
    kept = (_memory(house), await _stored(house))
    await _wall(house, 21.0)
    assert (kept, _target_and_source(house)) == (
        ([[70.0, 0]], [[70.0, 0]]), (64.5, "home_assistant"),
    )


async def test_a_setpoint_the_head_showed_is_kept_across_a_reload_when_a_lost_heat_at_it_ends_after(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """Finding 1 across a reload. The lost heat call at the shown 70 is still waited on when the
    integration reloads: the store keeps the shown 70 apart from the write of it, so the start
    forgets only the write once its wait ends, and the plain turn-on at 21.0 °C is no change."""
    head = FailsTheNextHeatHead("a")
    house = await _house(hass, freezer, head=head)
    await _shown_then_parked_blank(house)
    await _a_failed_heat_at_the_shown_value(house, "lose")
    stored = await _stored(house)
    await house.reload()
    await house.later(ECHO_TIMEOUT + 5)
    kept = _memory(house)
    await _wall(house, 21.0)
    assert (stored, kept, _target_and_source(house)) == (
        [[70.0, 0], [70.0, 1]], [[70.0, 0]], (64.5, "home_assistant"),
    )


async def test_a_setpoint_the_head_showed_after_a_lost_then_landed_heat_is_kept(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """Review 11 check, added A. The heat call at the shown 70 is lost, the retry five seconds
    later lands and the head shows 69.8 while it heats. The schedule lowers the target, the head
    parks and shows no setpoint, and the lost write's echo wait ends: the 70 the head showed is
    kept, so a plain turn-on at 21.0 °C ten minutes later is no change."""
    head = FailsTheNextHeatHead("a")
    house = await _house(hass, freezer, head=head)
    await _shown_then_parked_blank(house)
    head.fail_next = "lose"
    await set_room(hass, SENSORS[0], COLD)
    await house.recompute()
    assert head.failed == 1
    await house.later(5)
    await house.recompute()
    assert house.shows() == ("heat", 69.8)
    await house.later(10)
    await _set_target(hass, house.eid("_primary_target"), 64.0)
    await house.recompute()
    assert house.shows() == ("off", None)
    await house.later(ECHO_TIMEOUT + 5)
    kept = _memory(house)
    await _wall(house, 21.0)
    for _ in range(10):
        await house.later(60)
        await house.recompute()
    assert (kept, _target_and_source(house)) == ([[70.0, 0]], (64.5, "home_assistant"))


class RefusesRunsWhileUnknownHead(ParkedHead):
    """Keeps its setpoint while off, reports ``unknown`` while its mode is None, and refuses a
    call then (the connection is not up)."""

    def __init__(self, suffix: str) -> None:
        super().__init__(suffix)
        self.refused = 0

    async def async_set_temperature(self, **kwargs: Any) -> None:
        if self._attr_hvac_mode is None:
            self.refused += 1
            self.received.append(("set_temperature", dict(kwargs)))
            raise HomeAssistantError("invented ESPHome refusal: connection not up")
        await super().async_set_temperature(**kwargs)

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        if self._attr_hvac_mode is None:
            self.refused += 1
            self.received.append(("set_hvac_mode", {"hvac_mode": hvac_mode}))
            raise HomeAssistantError("invented ESPHome refusal: connection not up")
        await super().async_set_hvac_mode(hvac_mode)


async def test_a_heat_call_refused_while_the_head_is_unknown_keeps_the_setpoint_it_showed(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """Review 11 check, narrowing of finding 1. A head that keeps its setpoint while off shows
    none while it is unknown. A heat call at the 70 it showed, refused then, never went out and
    takes nothing the head showed: the memory keeps 70, and the head coming back running at its
    old 21.0 °C is no change."""
    head = RefusesRunsWhileUnknownHead("a")
    house = await _house(hass, freezer, head=head)
    assert (house.shows(), _memory(house)) == (("off", 69.8), [[70.0, 0]])
    await house.later(ECHO_TIMEOUT + 5)
    head._attr_hvac_mode = None
    head.async_write_ha_state()
    await hass.async_block_till_done()
    await set_room(hass, SENSORS[0], COLD)
    await house.recompute()
    assert head.refused >= 1
    await _set_target(hass, house.eid("_primary_target"), 64.0)
    await house.recompute()
    await house.later(ECHO_TIMEOUT + 5)
    kept = _memory(house)
    head._attr_hvac_mode = HVACMode.HEAT
    head.async_write_ha_state()
    await hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()
    assert (kept, _target_and_source(house)) == ([[70.0, 0]], (64.5, "home_assistant"))


class RefusesHeatHead(ParkedHead):
    """Refuses every call that turns it to heat while ``refuse_heat`` (the connection is down)."""

    def __init__(self, suffix: str) -> None:
        super().__init__(suffix)
        self.refuse_heat = False
        self.heat_refused = 0

    async def async_set_temperature(self, **kwargs: Any) -> None:
        if self.refuse_heat and kwargs.get("hvac_mode") == HVACMode.HEAT:
            self.heat_refused += 1
            self.received.append(("set_temperature", dict(kwargs)))
            raise HomeAssistantError("invented ESPHome refusal: connection down")
        await super().async_set_temperature(**kwargs)


async def _a_refused_heat(house: House) -> None:
    """The room dips and MXZ's heat call is refused, so the head stays as it was."""
    house.head.refuse_heat = True
    await set_room(house.hass, SENSORS[0], COLD)
    await house.recompute()
    assert house.head.heat_refused >= 1
    house.head.refuse_heat = False


async def test_a_wake_inside_the_window_after_a_refused_heat_call_still_stops_the_head(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """Review 11 finding 2a. A head ignores the parked 70 sent at the start; three seconds later
    a heat call is refused, so it never went out; at five seconds the head turns on at its old
    23.5 °C. That is a wake from the parked write: the head is stopped with one warning and sent
    no more parked setpoints. (At f944ab1 the refused call had cleared the guard's record of the
    write before it was sent: no warning, and two more parked writes.)"""
    head = RefusesHeatHead("a")
    head.parked = "ignore"
    house = await _house(hass, freezer, head=head)
    assert house.parked_writes() == [_bare(TARGET)]
    await house.later(3)
    await _a_refused_heat(house)
    await house.later(2)
    head.person(mode="heat", setpoint=23.5)
    await hass.async_block_till_done()
    await set_room(hass, SENSORS[0], 71.0)
    await house.recompute()
    await house.target(68.0)
    assert (len(_guard_notes(caplog)), len(house.parked_writes())) == (1, 1)


async def test_refused_heat_calls_do_not_restart_the_wait_for_an_ignored_parked_write(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """Review 11 finding 2b. A head ignores the parked 70. Every 30 s the room dips, MXZ's heat
    call is refused, and the room warms again. None of those calls went out, so the parked write
    is still the one waited for: one write, and the head is stopped with one warning a minute
    after it. (At f944ab1 each refused call restarted the wait: six writes and no warning.)"""
    head = RefusesHeatHead("a")
    head.parked = "ignore"
    house = await _house(hass, freezer, head=head)
    assert house.parked_writes() == [_bare(TARGET)]
    counts = []
    for _ in range(5):
        await house.later(25)
        await _a_refused_heat(house)
        head.refuse_heat = True
        await house.later(5)
        await set_room(hass, SENSORS[0], 71.0)
        await house.recompute()
        counts.append(len(house.parked_writes()))
    head.refuse_heat = False
    for _ in range(5):
        await house.later(60)
        await house.recompute()
    assert (counts, len(house.parked_writes()), len(_guard_notes(caplog))) == ([1] * 5, 1, 1)


async def test_the_second_report_of_a_woken_run_is_not_adopted_after_a_refused_heat_call(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """Review 11 finding 2c. A parked write wakes the head (one warning). Before MXZ parks it
    again, a heat call is refused, and the woken run's second report (24.5 °C, 76) comes: it is
    still the run the write woke, so nothing is adopted. (At f944ab1 the refused call ended the
    woken run in the guard's record, and 76 was adopted from the head.)"""
    head = RefusesHeatHead("a")
    head.parked = "ignore"
    house = await _house(hass, freezer, head=head)
    assert house.parked_writes() == [_bare(TARGET)]
    await house.later(2)
    head.person(mode="heat", setpoint=23.5)
    await hass.async_block_till_done()
    assert len(_guard_notes(caplog)) == 1
    await _a_refused_heat(house)
    head.person(mode="heat", setpoint=24.5)
    await hass.async_block_till_done()
    await house.later(HELD)
    await house.recompute()
    assert (_target_and_source(house), len(_guard_notes(caplog))) == ((TARGET, "home_assistant"), 1)


async def test_a_woken_dry_is_parked_off_after_a_refused_heat_call(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """Review 11 finding 2d. In a room that allows Dry, a parked write wakes the head into Dry.
    A heat call refused before MXZ parks it leaves the run the write woke: once the room is
    satisfied again the woken Dry is parked off, not held as a person's. (At f944ab1 it was
    held.)"""
    head = RefusesHeatHead("a")
    head.parked = "ignore"
    house = await _house(hass, freezer, head=head, room={ZONE_ALLOW_DRY: True})
    assert house.parked_writes() == [_bare(TARGET)]
    await set_room(hass, SENSORS[1], 72.0)
    await house.later(2)
    head.person(mode="dry", setpoint=23.5)
    await hass.async_block_till_done()
    assert len(_guard_notes(caplog)) == 1
    await _a_refused_heat(house)
    await set_room(hass, SENSORS[0], 71.0)
    await house.recompute()
    assert house.shows()[0] == "off", house.shows()


async def test_a_refused_heat_call_does_not_reset_a_head_back_at_its_old_setpoint(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """Review 11 finding 2e. The head showed the parked 70 and went back to its old 23.5 °C once
    (the run's one doubt, a second write). A heat call is then refused. When the head goes back
    to 23.5 °C a second time it is stopped with one warning: two parked writes, not three. (At
    f944ab1 the refused call wiped the guard's record of the second write.)"""
    head = RefusesHeatHead("a")
    house = await _house(hass, freezer, head=head)
    assert house.shows() == ("off", 69.8)
    await house.later(WAKE_WINDOW + 5)
    head.person(mode="off", setpoint=23.5)
    await hass.async_block_till_done()
    await house.recompute()
    assert (house.shows(), len(house.parked_writes()), _guard_notes(caplog)) == (("off", 69.8), 2, [])
    await _a_refused_heat(house)
    head.person(mode="off", setpoint=23.5)
    await hass.async_block_till_done()
    await set_room(hass, SENSORS[0], 71.0)
    await house.recompute()
    assert (len(house.parked_writes()), len(_guard_notes(caplog))) == (2, 1)


async def test_a_refused_parked_write_leaves_no_guard_wakeup_armed(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """Review 11 finding 2, the timer case. A head that refuses its parked write is stopped, and
    the refused call never went out, so nothing waits: no wakeup of the guard is left armed for
    it. (At f944ab1 one stayed armed for a minute and fired doing nothing.)"""
    head = ParkedHead("a")
    head.parked = "refuse"
    house = await _house(hass, freezer, head=head)
    assert house.coord.head_setpoints(head.entity_id) == ()
    assert house.coord.clock.waiting("parked_setpoint", head.entity_id) is False


# Review 12. Finding 1: a 0.5 °C head in a °F house shows MXZ's write of 70 as 69.8, and the
# parked setpoint's memory must count that write off when it shows, or a press back to 21.0 °C
# inside the next minute reads as the write. Finding 2: a refused call that would run the head
# puts back the guard's record without undoing what happened while it was out. Finding 3: a
# write that lands while MXZ reloads is shown, not forgotten, once its echo wait ends. Finding 4:
# a record main saved (``[[70.0, 1]]``: 70 shown, a write of it to come) is read as main wrote it.


class BlankWhileOffHead(ParkedHead):
    """Takes every call, and shows no setpoint while off (as some ESPHome heads do)."""

    @property
    def target_temperature(self) -> float | None:
        if self._attr_hvac_mode == HVACMode.OFF:
            return None
        return self._attr_native_target_temperature


async def _press_back_to_21_after_a_write_of_70_and_a_raise(house: House) -> None:
    """The head heats at 72 (71.6), a person lowers it to 21.0 °C (69.8, adopted as 70), the room
    warms and MXZ parks it, the room cools and MXZ heats it at 70 (it shows 69.8 at once), the
    target goes to 72 five seconds later (71.6 at once), and five seconds after that the person
    lowers it to 21.0 °C again."""
    hass = house.hass
    await _set_target(hass, house.eid("_primary_target"), 72.0)
    await set_room(hass, SENSORS[0], COLD)
    await house.recompute()
    assert house.shows() == ("heat", 71.6)
    await _wall(house, 21.0)
    assert _target_and_source(house) == (70.0, "head")
    assert _memory(house) == [[69.8, 0]]


async def _heat_at_70_then_raise_then_press(house: House) -> None:
    hass = house.hass
    await set_room(hass, SENSORS[0], COLD)
    await house.recompute()
    assert house.shows() == ("heat", 69.8)
    await house.later(5)
    await _set_target(hass, house.eid("_primary_target"), 72.0)
    await house.recompute()
    assert house.shows() == ("heat", 71.6)
    await house.later(5)
    await _wall(house, 21.0)


async def test_a_press_back_to_the_value_a_write_showed_as_on_the_head_grid_is_adopted(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """Finding 1a: the head blanks its setpoint while off, so MXZ's heat at 70 is written while it
    shows none. No call is refused, lost or late, and the press back to 21.0 °C is a person's."""
    head = BlankWhileOffHead("a")
    house = await _house(hass, freezer, head=head)
    await _press_back_to_21_after_a_write_of_70_and_a_raise(house)
    await set_room(hass, SENSORS[0], 72.0)
    await house.recompute()
    assert house.shows() == ("off", None)
    await _heat_at_70_then_raise_then_press(house)
    assert _target_and_source(house) == (70.0, "head"), _memory(house)
    assert _memory(house) == [[69.8, 0]]


async def test_a_press_back_to_the_value_a_write_showed_as_is_adopted_after_a_head_went_unknown(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """Finding 1b: a head that keeps its setpoint while off, but reports ``unknown`` once before
    MXZ heats it at 70."""
    head = ParkedHead("a")
    house = await _house(hass, freezer, head=head)
    await _press_back_to_21_after_a_write_of_70_and_a_raise(house)
    head._attr_hvac_mode = None
    head.async_write_ha_state()
    await hass.async_block_till_done()
    await house.recompute()
    assert house.shows() == ("heat", 69.8)
    await house.later(5)
    await _set_target(hass, house.eid("_primary_target"), 72.0)
    await house.recompute()
    assert house.shows() == ("heat", 71.6)
    await house.later(5)
    await _wall(house, 21.0)
    assert _target_and_source(house) == (70.0, "head"), _memory(house)


async def test_a_press_back_to_the_value_a_write_showed_as_is_adopted_a_minute_later_too(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """Finding 1a's control: with the raise a minute after the write, the press is adopted (as it
    was before this round too)."""
    head = BlankWhileOffHead("a")
    house = await _house(hass, freezer, head=head)
    await _press_back_to_21_after_a_write_of_70_and_a_raise(house)
    await set_room(hass, SENSORS[0], 72.0)
    await house.recompute()
    await set_room(hass, SENSORS[0], COLD)
    await house.recompute()
    await house.later(ECHO_TIMEOUT + 5)
    await _set_target(hass, house.eid("_primary_target"), 72.0)
    await house.recompute()
    await house.later(5)
    await _wall(house, 21.0)
    assert _target_and_source(house) == (70.0, "head"), _memory(house)


class SlowRefusedHeatHead(ParkedHead):
    """Holds the next heat call, once ``hold_heat`` is set, until ``release`` is set, then refuses
    it. (Home Assistant's ESPHome climate refuses without waiting; this head waits so that
    something can happen while the call is out.)"""

    def __init__(self, suffix: str) -> None:
        super().__init__(suffix)
        self.hold_heat = False
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.heat_refused = 0

    async def async_set_temperature(self, **kwargs: Any) -> None:
        if self.hold_heat and kwargs.get("hvac_mode") == HVACMode.HEAT:
            self.hold_heat = False
            self.received.append(("set_temperature", dict(kwargs)))
            self.entered.set()
            await self.release.wait()
            self.heat_refused += 1
            raise HomeAssistantError("invented ESPHome refusal")
        await super().async_set_temperature(**kwargs)


async def test_the_coordinator_switched_off_while_a_refused_heat_call_is_out_stays_off_for_the_guard(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """Finding 2a: while the heat call is out, the Coordinator switch goes off; the call is then
    refused. Three seconds later, inside the parked write's wake window, a person turns the head
    on: the room wants no setpoint of it, so that is the person's run, not a wake."""
    head = SlowRefusedHeatHead("a")
    head.parked = "ignore"
    house = await _house(hass, freezer, head=head)
    assert house.parked_writes() == [_bare(TARGET)]
    await house.later(3)
    head.hold_heat = True
    await set_room(hass, SENSORS[0], COLD)
    refresh = asyncio.create_task(house.coord.async_refresh())
    await head.entered.wait()
    await hass.services.async_call(
        "switch", "turn_off", {"entity_id": house.eid("_coordinator_enable")}, blocking=True,
    )
    await asyncio.sleep(0)
    head.release.set()
    await refresh
    await hass.async_block_till_done()
    assert head.heat_refused == 1
    assert house.coord.coordinator_enable is False
    await house.later(3)
    head.person(mode="heat", setpoint=23.5)
    await hass.async_block_till_done()
    assert _guard_notes(caplog) == []


async def test_the_coordinator_switched_off_after_a_refused_heat_call_stays_off_for_the_guard(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """Finding 2a's control: the switch goes off after the refusal."""
    head = SlowRefusedHeatHead("a")
    head.parked = "ignore"
    house = await _house(hass, freezer, head=head)
    await house.later(3)
    head.hold_heat = True
    head.release.set()
    await set_room(hass, SENSORS[0], COLD)
    await house.recompute()
    assert head.heat_refused == 1
    await house.switch("_coordinator_enable", False)
    await house.recompute()
    await house.later(3)
    head.person(mode="heat", setpoint=23.5)
    await hass.async_block_till_done()
    assert _guard_notes(caplog) == []


async def test_a_woken_run_turned_off_while_a_refused_heat_call_is_out_is_over(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """Finding 2b: a parked write wakes the head into Dry (stopped, one warning). While MXZ's heat
    call is out, a person turns the head off and the room warms; the call is then refused. Ten
    minutes later the person turns the head on at 24.5 °C: that is a person's change, adopted,
    not the woken run, which ended when the head went off."""
    head = SlowRefusedHeatHead("a")
    head.parked = "ignore"
    house = await _house(hass, freezer, head=head)
    assert house.parked_writes() == [_bare(TARGET)]
    await house.later(2)
    head.person(mode="dry", setpoint=23.5)
    await hass.async_block_till_done()
    assert len(_guard_notes(caplog)) == 1
    head.hold_heat = True
    hass.states.async_set(SENSORS[0], str(COLD))
    refresh = asyncio.create_task(house.coord.async_refresh())
    await head.entered.wait()
    head.person(mode="off", setpoint=23.5)
    hass.states.async_set(SENSORS[0], "71.0")
    await asyncio.sleep(0)
    head.release.set()
    await refresh
    await hass.async_block_till_done()
    assert head.heat_refused == 1
    assert house.shows()[0] == "off"
    assert house.coord.heads.waking(head.entity_id) is False
    await house.later(600)
    await _wall(house, 24.5)
    assert _target_and_source(house) == (76.0, "head"), house.shows()
    assert len(_guard_notes(caplog)) == 1


async def test_a_woken_run_turned_off_after_a_refused_heat_call_is_over(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """Finding 2b's control: the person turns the head off after the refusal."""
    head = SlowRefusedHeatHead("a")
    head.parked = "ignore"
    house = await _house(hass, freezer, head=head)
    await house.later(2)
    head.person(mode="dry", setpoint=23.5)
    await hass.async_block_till_done()
    assert len(_guard_notes(caplog)) == 1
    head.hold_heat = True
    head.release.set()
    await set_room(hass, SENSORS[0], COLD)
    await house.recompute()
    assert head.heat_refused == 1
    head.person(mode="off", setpoint=23.5)
    await set_room(hass, SENSORS[0], 71.0)
    await house.recompute()
    await house.later(600)
    await _wall(house, 24.5)
    assert _target_and_source(house) == (76.0, "head")


async def test_a_write_that_landed_while_mxz_reloaded_is_kept_as_shown_after_its_echo_wait(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """Finding 3: MXZ's first heat at 70 goes out while the head shows no setpoint and is not
    shown before a reload. It lands during the reload (the head heats at 21.0 °C, 69.8) and the
    room is at 70.5, so the start parks the head off, blank, with no other report between. The
    head did show 70: a minute later it is still MXZ's, and a plain turn-on at 21.0 °C is no
    change to the lowered target."""
    head = FailsTheNextHeatHead("a")
    house = await _house(hass, freezer, head=head)
    head.fail_next = "lose"
    await set_room(hass, SENSORS[0], 68.5)
    await house.recompute()
    assert _memory(house)[-1] == [70.0, 1]
    await hass.config_entries.async_unload(house.entry.entry_id)
    await hass.async_block_till_done()
    head._attr_hvac_mode = HVACMode.HEAT
    head._attr_native_target_temperature = 21.0
    head._attr_fan_mode = "auto"
    head.async_write_ha_state()
    await set_room(hass, SENSORS[0], 70.5)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_setup(house.entry.entry_id)
    await hass.async_block_till_done()
    assert house.shows() == ("off", None)
    await _set_target(hass, house.eid("_primary_target"), 69.0)
    await house.recompute()
    assert house.shows() == ("off", None)
    await house.later(ECHO_TIMEOUT + 5)
    kept = _memory(house)
    await _wall(house, 21.0)
    assert (kept, _target_and_source(house)) == ([[70.0, 0]], (69.0, "home_assistant"))


async def test_a_write_that_landed_while_mxz_reloaded_is_kept_as_shown_while_the_head_shows_it(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """Finding 3's control: the head still shows 21.0 °C a minute after the start."""
    head = FailsTheNextHeatHead("a")
    house = await _house(hass, freezer, head=head)
    head.fail_next = "lose"
    await set_room(hass, SENSORS[0], COLD)
    await house.recompute()
    assert _memory(house)[-1] == [70.0, 1]
    await hass.config_entries.async_unload(house.entry.entry_id)
    await hass.async_block_till_done()
    head._attr_hvac_mode = HVACMode.HEAT
    head._attr_native_target_temperature = 21.0
    head.async_write_ha_state()
    await hass.async_block_till_done()
    assert await hass.config_entries.async_setup(house.entry.entry_id)
    await hass.async_block_till_done()
    assert house.shows() == ("heat", 69.8)
    await house.later(ECHO_TIMEOUT + 5)
    await _set_target(hass, house.eid("_primary_target"), 64.0)
    await set_room(hass, SENSORS[0], 65.0)
    await house.recompute()
    assert house.shows() == ("off", None)
    kept = _memory(house)
    await _wall(house, 21.0)
    assert (kept, _target_and_source(house)) == ([[70.0, 0]], (64.5, "home_assistant"))


async def test_a_record_main_saved_of_a_shown_setpoint_with_a_write_of_it_to_come_is_read_as_main_wrote_it(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """Finding 4: main saved ``[[70.0, 1]]`` for a head that showed 70 and was then written 70
    while it showed no setpoint. Read at the first start after the update, with the head off and
    blank, the write of 70 goes a minute later and the 70 stays: a plain turn-on at 21.0 °C is no
    change to the lowered target."""
    head = BlankWhileOffHead("a")
    house = await _house(hass, freezer, head=head)
    main = HeadWriteMemory.restored(HEAD_WRITES_REMEMBERED, [[70.0, 1]])
    assert main is not None
    house.coord._head_writes[head.entity_id] = {"temperature": main}
    house.coord.room_state.changed()
    await hass.async_block_till_done()
    await set_room(hass, SENSORS[0], 65.0)
    await _set_target(hass, house.eid("_primary_target"), 64.0)
    await house.recompute()
    assert house.shows() == ("off", None)
    assert await _stored(house) == [[70.0, 1]]
    await house.reload()
    assert _memory(house) == [[70.0, 0], [70.0, 1]]
    await house.later(ECHO_TIMEOUT + 5)
    kept = _memory(house)
    await _wall(house, 21.0)
    assert (kept, _target_and_source(house)) == ([[70.0, 0]], (64.5, "home_assistant"))


# ---------------------------------------------------------------------------
# What the guard did, on the room's surfaces (Discussion #166, a tester's 3.24.0b1 report: after
# two parked setpoints landed, the room's ``command_status``, ``command_attempted_at`` and
# ``command_returned_at`` all still read ``not yet recorded``, and "there's no way to tell from
# the plan sensor whether a parked write happened, was refused, or silently didn't fire").
# ---------------------------------------------------------------------------

PLAN_SENSOR = "sensor.mxz_coordinator_plan"

COMMAND_FIELDS = (
    "command_status", "command_attempted_at", "command_returned_at", "command_failed_at",
    "command_error",
)


def _commands(attributes: dict[str, Any]) -> dict[str, Any]:
    return {key: attributes[key] for key in COMMAND_FIELDS}


def _thermostat(house: House, suffix: str = "_primary_thermostat") -> dict[str, Any]:
    return dict(house.hass.states.get(house.eid(suffix)).attributes)


async def _diagnostics_rows(house: House) -> list[dict[str, Any]]:
    """Each room's ``last_decision`` in the diagnostics download, in room order."""
    rooms = (await debug_view(house.hass, house.entry))["rooms"]
    return [rooms[zone.slug]["last_decision"] for zone in house.coord.zones]


def _stopped_reasons(house: House) -> list[dict[str, str]]:
    return [
        reason for reason in house.row()["control_reasons"]
        if house.head.entity_id in reason["reason"] and "parked" in reason["reason"]
    ]


async def test_a_parked_write_that_lands_shows_on_the_room_as_shown_with_its_value_and_times(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """The report's case: parked off, the target changed, the bare setpoint landed. The target
    moves 1 °F below the room, which stays satisfied, so the head never runs in between."""
    house = await _house(hass, freezer)
    before = _commands(house.row())
    await house.later(120)
    asked = dt_util.utcnow()
    await house.target(69.0)
    await house.recompute()
    assert house.parked_writes() == [_bare(TARGET), _bare(69.0)]
    assert house.sent() == [("set_temperature", _bare(TARGET)), ("set_temperature", _bare(69.0))]
    assert house.shows() == ("off", 68.9)
    block = house.row()["parked_setpoint"]
    assert (block["status"], block["value"], block["stopped_reason"]) == ("shown", 69.0, None)
    sent_at, shown_at = datetime.fromisoformat(block["sent_at"]), datetime.fromisoformat(block["shown_at"])
    assert asked <= sent_at <= shown_at <= dt_util.utcnow()
    # The same block on the room thermostat and in diagnostics, next to the command fields.
    assert _thermostat(house)["parked_setpoint"] == block
    assert (await _diagnostics_rows(house))[0]["parked_setpoint"] == block
    # The command fields keep their meaning: a parked write never shows up there.
    assert _commands(house.row()) == before
    assert _stopped_reasons(house) == []
    # The running room's head was never parked: no block.
    assert "parked_setpoint" not in house.row(1)
    assert "parked_setpoint" not in _thermostat(house, "_secondary_thermostat")


async def test_a_refused_parked_write_shows_stopped_refused_and_a_control_reason_until_the_next_start(
    hass: HomeAssistant, freezer: Any,
) -> None:
    head = ParkedHead("a")
    head.parked = "refuse"
    house = await _house(hass, freezer, head=head)
    assert house.parked_writes() == [_bare(TARGET)]
    block = house.row()["parked_setpoint"]
    assert (block["status"], block["value"], block["shown_at"], block["stopped_reason"]) == (
        "stopped", TARGET, None, "refused",
    )
    assert block["sent_at"] is not None
    (reason,) = _stopped_reasons(house)
    assert "refused" in reason["reason"]
    assert "next start" in reason["next_step"]
    assert _thermostat(house)["parked_setpoint"] == block
    assert (await _diagnostics_rows(house))[0]["parked_setpoint"] == block
    # The refusal is the parked step's alone: the command status is not rejected.
    _honest(house)
    # The next start clears it: a head that now takes the write shows it, and the reason is gone.
    head.parked = None
    await house.reload()
    assert house.row()["parked_setpoint"]["status"] == "shown"
    assert _stopped_reasons(house) == []


@pytest.mark.parametrize(("kwargs", "mode"), EXCLUDED)
async def test_a_head_never_sent_a_parked_write_shows_no_parked_block(
    hass: HomeAssistant, freezer: Any, kwargs: dict[str, Any], mode: str,
) -> None:
    """A range head, a head on another integration, a cloud or generic head, and every state
    that sends no parked write: no key at all, so their rows are as they were."""
    house = await _house(hass, freezer, **kwargs)
    if kwargs.get("room", {}).get(ZONE_HEAD_TYPE):
        await past_startup(hass, house.entry)
    await _more_targets(house)
    assert house.parked_writes() == []
    for index in (0, 1):
        assert "parked_setpoint" not in house.row(index)
    assert "parked_setpoint" not in _thermostat(house)
    assert all("parked_setpoint" not in row for row in await _diagnostics_rows(house))


def _guard_record(house: House) -> dict[str, Any]:
    """The guard's own record of the parked head, read straight from it."""
    return house.coord.heads.parked_attributes(house.head.entity_id)["parked_setpoint"]


def _room_changes(house: House) -> list[str]:
    """Each room thermostat state change from now on, by entity id (the list fills as they come)."""
    changed: list[str] = []
    room = house.eid("_primary_thermostat")
    house.hass.bus.async_listen(
        EVENT_STATE_CHANGED,
        callback(lambda event: changed.append(event.data["entity_id"])
                 if event.data["entity_id"] == room else None),
    )
    return changed


async def test_a_write_the_head_shows_after_the_call_returns_reads_shown_on_the_room_at_once(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """An ESPHome head reports a setpoint a moment after the service call returns, with no
    compute after it. The room's surfaces read what the guard recorded from that report, not
    ``sent`` until the next compute (independent review, round 1)."""
    head = ParkedHead("a")
    house = await _house(hass, freezer, head=head)
    await house.later(120)
    head.parked = "ignore"                       # the call returns with no report yet
    await house.target(69.0)
    # ``House.target`` computes twice, and the second may park again or not, depending on
    # whether the first delivery has ended. One more compute, with every delivery ended,
    # parks again and holds the unshown write.
    await house.recompute()
    assert house.parked_writes() == [_bare(TARGET), _bare(69.0)]
    held = house.row()["parked_setpoint"]
    assert (held["status"], held["value"], held["shown_at"]) == ("held", 69.0, None)
    assert _thermostat(house)["parked_setpoint"] == held == _guard_record(house)
    changes = _room_changes(house)
    freezer.tick(0.8)
    head._attr_native_target_temperature = 20.5  # the head's own report: 69 °F on its grid
    head.async_write_ha_state()
    await hass.async_block_till_done()
    assert house.shows() == ("off", 68.9)
    record = _guard_record(house)
    assert (record["status"], record["value"]) == ("shown", 69.0)
    assert house.row()["parked_setpoint"] == record
    assert _thermostat(house)["parked_setpoint"] == record
    assert changes, "the room thermostat was not re-rendered for the report"
    assert record["sent_at"] == held["sent_at"]
    assert house.sent()[-1] == ("set_temperature", _bare(69.0))
    # Still so later, with no compute in between.
    await house.later(30)
    assert house.row()["parked_setpoint"] == _guard_record(house) == record


async def test_a_write_never_shown_reads_stopped_on_the_room_when_the_guards_wakeup_stops_it(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """The guard's own wakeup stops a head that never showed a parked write, with no compute
    after it: the room reads ``stopped``/``ignored`` with its control reason at once."""
    head = ParkedHead("a")
    house = await _house(hass, freezer, head=head)
    await house.later(120)
    head.parked = "ignore"
    await house.target(69.0)
    changes = _room_changes(house)
    await house.later(ECHO_TIMEOUT + 1)          # the guard's own wakeup stops the head
    assert len(_notes(caplog)) == 1
    record = _guard_record(house)
    assert (record["status"], record["value"], record["stopped_reason"]) == ("stopped", 69.0, "ignored")
    assert house.row()["parked_setpoint"] == record
    assert _thermostat(house)["parked_setpoint"] == record
    (reason,) = _stopped_reasons(house)
    assert "didn't show one" in reason["reason"]
    assert any(
        reason["reason"].startswith("Parked setpoints")
        for reason in _thermostat(house)["control_reasons"]
    )
    assert changes, "the room thermostat was not re-rendered for the stop"


async def test_a_head_report_that_changes_no_parked_record_adds_no_room_thermostat_event(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """The room surfaces are published for a report only when it changes the guard's record:
    an attribute-only report from a parked head with a settled record adds no room thermostat
    event (``test_head_attribute_only_update_adds_no_room_thermostat_event``) and no plan
    sensor event. The plan sensor is the surface a needless publish shows on: the room
    thermostat's attributes don't change for such a report, so its state is written unchanged
    and fires nothing (independent review, round 2)."""
    head = ParkedHead("a")
    house = await _house(hass, freezer, head=head)
    await house.later(120)
    record = _guard_record(house)
    assert record["status"] == "shown"
    changes = _room_changes(house)
    plan: list[str] = []
    hass.bus.async_listen(
        EVENT_STATE_CHANGED,
        callback(lambda event: plan.append(event.data["entity_id"])
                 if event.data["entity_id"] == PLAN_SENSOR else None),
    )
    head._attr_native_current_temperature = 21.5  # the room tile shows the room sensor
    head.async_write_ha_state()
    await hass.async_block_till_done()
    assert hass.states.get(PLAN_SENSOR) is not None
    assert _guard_record(house) == record
    assert changes == []
    assert plan == []


def _surfaces_read_the_guard(house: House) -> dict[str, Any]:
    """The plan row and the room thermostat both read the guard's own record now; returns it."""
    record = _guard_record(house)
    assert house.row()["parked_setpoint"] == record
    assert _thermostat(house)["parked_setpoint"] == record
    return record


async def test_a_head_that_ignores_a_write_reads_stopped_for_that_write_after_the_target_moves_to_what_it_shows(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """A head that ignores parked setpoints shows 74.3. MXZ sends it 70; twenty seconds later
    the target is set to 74, which it shows, so the park sends nothing. The guard still waits
    for the 70, so the room reads that write, not ``not_needed``, and the stop a minute after
    it is for the 70, with its time (independent review, round 2)."""
    head = ParkedHead("a")
    head.parked = "ignore"
    house = await _house(hass, freezer, head=head)
    sent = _surfaces_read_the_guard(house)
    assert (sent["status"], sent["value"]) in {("sent", TARGET), ("held", TARGET)}
    assert sent["sent_at"] is not None
    await house.later(20)
    await house.target(74.0, temp=76.0)
    assert house.parked_writes() == [_bare(TARGET)]
    # The room reading 76 computes first, with the target still 70: that park may hold the 70.
    waiting = _surfaces_read_the_guard(house)
    assert waiting["status"] in ("sent", "held")
    assert (waiting["value"], waiting["sent_at"], waiting["shown_at"]) == (TARGET, sent["sent_at"], None)
    await house.later(ECHO_TIMEOUT)
    record = _surfaces_read_the_guard(house)
    assert (record["status"], record["stopped_reason"]) == ("stopped", "ignored")
    assert (record["value"], record["sent_at"], record["shown_at"]) == (TARGET, sent["sent_at"], None)
    (reason,) = _stopped_reasons(house)
    assert "didn't show one" in reason["reason"]


async def test_a_head_woken_by_a_write_reads_stopped_for_that_write_after_the_target_moves_back(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """MXZ sends 69, which the head doesn't show; three seconds later the target goes back to
    70, which it shows; then it turns on at 69. The stop is for the 69 MXZ sent, with its time
    (independent review, round 2)."""
    head = ParkedHead("a")
    house = await _house(hass, freezer, head=head)
    await house.later(120)
    head.parked = "ignore"
    await house.target(69.0)
    sent = _surfaces_read_the_guard(house)
    assert (sent["value"], sent["shown_at"]) == (69.0, None)
    await house.later(3)
    await house.target(TARGET)
    assert house.parked_writes() == [_bare(TARGET), _bare(69.0)]
    waiting = _surfaces_read_the_guard(house)
    assert (waiting["value"], waiting["sent_at"]) == (69.0, sent["sent_at"])
    assert waiting["status"] in ("sent", "held")
    freezer.tick(2)
    head.person(mode=HVACMode.HEAT, setpoint=20.5)  # on at 69 °F, inside the wake window
    await hass.async_block_till_done()
    record = _surfaces_read_the_guard(house)
    assert (record["status"], record["stopped_reason"]) == ("stopped", "woke")
    assert (record["value"], record["sent_at"]) == (69.0, sent["sent_at"])
    (reason,) = _stopped_reasons(house)
    assert "turned on right after one" in reason["reason"]


async def test_after_a_start_that_finds_the_head_at_the_target_the_next_target_reads_its_write(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """A reload finds the parked head already at the target, so the room reads ``not_needed``.
    The next target change sends a write, and the room reads that write, shown, with both
    times (independent review, round 3)."""
    head = ParkedHead("a")
    house = await _house(hass, freezer, head=head)
    await house.later(120)
    await house.reload()
    await house.later(120)
    found = _surfaces_read_the_guard(house)
    assert (found["status"], found["value"], found["sent_at"], found["shown_at"]) == (
        "not_needed", TARGET, None, None,
    )
    asked = dt_util.utcnow()
    await house.target(69.0)
    await house.recompute()
    assert house.parked_writes()[-1] == _bare(69.0)
    record = _surfaces_read_the_guard(house)
    assert (record["status"], record["value"], record["stopped_reason"]) == ("shown", 69.0, None)
    sent_at, shown_at = datetime.fromisoformat(record["sent_at"]), datetime.fromisoformat(record["shown_at"])
    assert asked <= sent_at <= shown_at <= dt_util.utcnow()
