"""A house for Leave the head on at target (Discussion #166, Ask 1), on the real integration.

``LeftOnHead`` is ``tests.test_parked_setpoint.ParkedHead`` (a CN105 as ESPHome presents it:
°C native, 0.5 °C steps, one setpoint, the mode inside ``set_temperature`` applied) that also
reports an ``hvac_action``: ``idle`` in heat or cool unless the test says its own thermostat is
running it (``running``), ``off`` when off, ``fan`` in fan_only, ``drying`` in dry. With
``reports_action`` False it reports none, as a head that cannot be left on.

``house`` builds two rooms in a °C system, both at the target: the first is the room under
test (its extra keys in ``rooms[0]``), the second a plain room that can turn the shared mode.
Every room, head, sensor and value is invented; nothing here is a hardware result.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from homeassistant.components.climate import HVACAction, HVACMode
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_system import METRIC_SYSTEM

from custom_components.mxz_coordinator.const import (
    CONF_IDLE_ACTION,
    IDLE_ACTION_OFF_AFTER_DRY,
)
from custom_components.mxz_coordinator.coordinator import MXZCoordinator
from tests.cloud_heads import (
    ESPHOME,
    SENSORS,
    record,
    register,
    row,
    set_room,
    setup_rooms,
    writes,
)
from tests.ha_test import MockConfigEntry, async_fire_time_changed
from tests.test_drive import _eid, _set_target
from tests.test_parked_setpoint import ParkedHead

TARGET = 21.0
# Past the heat and the cool drift and the demand threshold, from TARGET.
COLD = 18.0
HOT = 24.0
# The room's stored option, by its stored name (a contract: an older release ignores it).
LEAVE = {"leave_alone": True}


class LeftOnHead(ParkedHead):
    """A single-setpoint ESPHome head that reports its own hvac_action (module docstring)."""

    def __init__(self, suffix: str, **kwargs: Any) -> None:
        super().__init__(suffix, **kwargs)
        self.running = False
        self.reports_action = True

    @property
    def hvac_action(self) -> HVACAction | None:
        if not self.reports_action:
            return None
        mode = self._attr_hvac_mode
        if mode == HVACMode.OFF:
            return HVACAction.OFF
        if mode == HVACMode.FAN_ONLY:
            return HVACAction.FAN
        if mode == HVACMode.DRY:
            return HVACAction.DRYING
        if self.running and mode == HVACMode.HEAT:
            return HVACAction.HEATING
        if self.running and mode == HVACMode.COOL:
            return HVACAction.COOLING
        return HVACAction.IDLE

    def run(self, on: bool) -> None:
        """Its own thermostat starts (or stops) running it, as a report."""
        self.running = on
        self.async_write_ha_state()


class House:
    """The entry, its heads and every head write since setup (module docstring)."""

    def __init__(self, hass: HomeAssistant, freezer: Any, entry: MockConfigEntry, heads: list[Any]) -> None:
        self.hass = hass
        self.freezer = freezer
        self.entry = entry
        self.heads = heads
        self.calls = record(hass)

    @property
    def coord(self) -> MXZCoordinator:
        return self.entry.runtime_data

    def eid(self, suffix: str) -> str:
        return _eid(self.hass, self.entry, suffix)

    def row(self, index: int = 0) -> dict[str, Any]:
        return row(self.hass, self.entry, index)

    def sent(self, index: int = 0) -> list[tuple[str, dict[str, Any]]]:
        """Every climate write to one room's head since setup (or since :meth:`forget`)."""
        return writes(self.calls, self.heads[index].entity_id)

    def forget(self) -> None:
        self.calls.clear()

    def shows(self, index: int = 0) -> tuple[str, float | None, str | None]:
        state = self.hass.states.get(self.heads[index].entity_id)
        return state.state, state.attributes.get("temperature"), state.attributes.get("fan_mode")

    def tile(self, index: int = 0) -> str | None:
        """The room thermostat's hvac_action."""
        slug = ("primary", "secondary", "zone_3")[index]
        return self.hass.states.get(self.eid(f"_{slug}_thermostat")).attributes.get("hvac_action")

    async def recompute(self) -> None:
        await self.coord.async_refresh()
        await self.hass.async_block_till_done()

    async def later(self, seconds: float) -> None:
        """Time passes on both clocks; any wakeup that falls due fires."""
        self.freezer.tick(timedelta(seconds=seconds))
        async_fire_time_changed(self.hass, dt_util.utcnow())
        await self.hass.async_block_till_done()
        await self.hass.async_block_till_done()

    async def room(self, index: int, temp: float) -> None:
        """The room's sensor reads ``temp``; one compute."""
        await set_room(self.hass, SENSORS[index], temp)
        await self.recompute()

    async def target(self, index: int, value: float) -> None:
        slug = ("primary", "secondary", "zone_3")[index]
        await _set_target(self.hass, self.eid(f"_{slug}_target"), value)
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

    async def left_on(self, mode: str, index: int = 0) -> None:
        """The room runs ``mode`` from a reading past its drift, then reaches its target."""
        await self.room(index, COLD if mode == "heat" else HOT)
        assert self.shows(index)[0] == mode, self.shows(index)
        assert self.row(index)["engage"] == mode
        await self.room(index, TARGET)
        assert self.row(index)["engage"] == "satisfied"


async def house(
    hass: HomeAssistant,
    freezer: Any,
    *,
    rooms: tuple[dict[str, Any], ...] = (LEAVE, {}),
    heads: list[Any] | None = None,
    platforms: tuple[str, ...] | None = None,
    options: dict[str, Any] | None = None,
    temps: tuple[float, ...] | None = None,
) -> House:
    """``rooms`` (each one's extra stored keys) on ``heads`` (LeftOnHead by default) registered
    on ``platforms`` (ESPHome by default), all at TARGET, the coordinator and every room on."""
    hass.config.units = METRIC_SYSTEM
    heads = heads if heads is not None else [LeftOnHead(chr(ord("a") + i)) for i in range(len(rooms))]
    groups: dict[str, list[Any]] = {}
    for head, platform in zip(heads, platforms or (ESPHOME,) * len(heads)):
        groups.setdefault(platform, []).append(head)
    await register(hass, groups)
    entry = await setup_rooms(
        hass, list(zip(heads, rooms)), temps=temps or (TARGET,) * len(rooms),
        options={CONF_IDLE_ACTION: IDLE_ACTION_OFF_AFTER_DRY, **(options or {})}, enable=False,
    )
    slugs = ("primary", "secondary", "zone_3")[: len(rooms)]
    for slug in slugs:
        await _set_target(hass, _eid(hass, entry, f"_{slug}_target"), TARGET)
    built = House(hass, freezer, entry, heads)
    for suffix in (*(f"_{slug}_enable" for slug in slugs), "_coordinator_enable"):
        await built.switch(suffix, True)
    await built.recompute()
    return built
