"""A scripted 3.9.0 scenario whose every output is recorded (the off-means-3.9.0 pin).

``run_scenario`` drives one install through heat, cool (including a cool run
a few tenths above the target), idle, a restart with restore, a two-room
standoff, fan auto, eco, both lockouts, the freeze floor, hands-off and a
target write, in °F or °C, using only what a person or an
automation can reach: services, the options flow and sensor reports. After
every step it records every entity the entry owns (state and full attribute
dict), the entity registry's unique IDs, the stored entry data and options,
and every climate service call made to a head since the step before.

``tests/pin_3_9_0.json`` holds that record captured on main ``abd946e``
(3.9.0); ``tests/test_dual_setpoint_pin.py`` replays it. Run that test with
``MXZ_PIN_CAPTURE=1`` to rewrite the file (only ever on 3.9.0 itself).

Only values that change with the wall clock or the host's uptime are
normalized, the same way on both sides: ISO timestamps (``<time>``) and the
integer second counters ``seconds_since_mode_change`` and ``*sensor_age``
(``<seconds>``). Nothing else is filtered.

The second room is driven only at temperatures that sit far outside any
comfort band or exactly on its target, so a room switched to a dual setpoint
there makes the same calls as the single target it replaced. That lets the
mixed-install test hold the first room's outputs against this same record.
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from copy import deepcopy
from enum import Enum
from typing import Any

from homeassistant.components.climate import const as climate_const
from homeassistant.const import ATTR_UNIT_OF_MEASUREMENT, EVENT_CALL_SERVICE
from homeassistant.core import HomeAssistant, State, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.util.unit_system import METRIC_SYSTEM, US_CUSTOMARY_SYSTEM

from custom_components.mxz_coordinator.const import (
    CONF_FAN_BOOST_ENABLE,
    CONF_IDLE_ACTION,
    CONF_MODE_HYSTERESIS,
    CONF_ZONES,
    DOMAIN,
    IDLE_ACTION_FAN_ONLY,
    ZONE_CLIMATE,
    ZONE_FLOOR_LOW,
    ZONE_HANDS_OFF,
    ZONE_NAME,
    ZONE_SENSOR,
)
from tests.dwell import expire_dwell
from tests.flow_pages import open_options_page, prefilled, submit
from tests.ha_test import (
    MockConfigEntry,
    mock_restore_cache_with_extra_data,
)
from tests.one_home import PRIORITY_ORDER, ROOMS, slot_id, stored_room_ids, stored_rooms
from tests.test_drive import MockHead, MockHeadC, _setup_mock_heads

SENSOR_A = "sensor.room_a_temp"
SENSOR_B = "sensor.room_b_temp"

# Per unit: the restored targets, then each step's two sensor readings. The
# first room does the interesting things; the second is only ever far off its
# target (60/80 °F, 8/27 °C) or exactly on it (70 °F, 21 °C).
UNITS: dict[str, dict[str, Any]] = {
    "F": {
        "system": US_CUSTOMARY_SYSTEM,
        "head": MockHead,
        "targets": (68.0, 70.0),
        "target_write": 72.0,
        "floor_low": 50.0,
        "temps": {
            "boot": (68, 70),
            "heat": (63, 70),
            "heat_run": (67.5, 70),
            "heat_done": (68, 70),
            "cool": (74, 70),
            "cool_run": (68.3, 70),
            "idle": (68, 70),
            "standoff": (63, 80),
            "heat_lockout_held": (63, 70),
            "heat_lockout_floor": (56, 70),
            "cool_lockout_held": (74, 70),
            "cool_lockout_ceiling": (82, 70),
            "freeze_floor": (68, 45),
            "freeze_floor_clear": (68, 70),
        },
    },
    "C": {
        "system": METRIC_SYSTEM,
        "head": MockHeadC,
        "targets": (20.0, 21.0),
        "target_write": 22.0,
        "floor_low": 10.0,
        "temps": {
            "boot": (20, 21),
            "heat": (18, 21),
            "heat_run": (19.7, 21),
            "heat_done": (20, 21),
            "cool": (22, 21),
            "cool_run": (20.2, 21),
            "idle": (20, 21),
            "standoff": (18, 27),
            "heat_lockout_held": (18, 21),
            "heat_lockout_floor": (13, 21),
            "cool_lockout_held": (22, 21),
            "cool_lockout_ceiling": (28, 21),
            "freeze_floor": (20, 8),
            "freeze_floor_clear": (20, 21),
        },
    },
}

_ISO = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:[+-]\d\d:\d\d|Z)?")
_SECONDS_KEYS = re.compile(r"(^|_)(seconds_since_mode_change|sensor_age)$")


def normalize(value: Any, key: str = "") -> Any:
    """JSON-ready, with only the wall-clock and uptime values replaced."""
    if isinstance(value, dict):
        return {str(k): normalize(v, str(k)) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))}
    if isinstance(value, (list, tuple)):
        return [normalize(v) for v in value]
    if isinstance(value, Enum):
        return normalize(value.value, key)
    if _SECONDS_KEYS.search(key) and isinstance(value, int) and not isinstance(value, bool):
        return "<seconds>"
    if isinstance(value, str):
        return _ISO.sub("<time>", value)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return _ISO.sub("<time>", str(value))


class Recorder:
    """Collects the steps of one run."""

    def __init__(self, hass: HomeAssistant, heads: tuple[str, str]) -> None:
        self.hass = hass
        self.heads = heads
        self.calls: list[dict[str, Any]] = []
        self.steps: list[dict[str, Any]] = []
        hass.bus.async_listen(EVENT_CALL_SERVICE, callback(lambda event: self._on_call(event)))

    def _on_call(self, event: Any) -> None:
        data = dict(event.data)
        if data.get("domain") != "climate":
            return
        target = data.get("service_data", {}).get("entity_id")
        targets = [target] if isinstance(target, str) else list(target or [])
        if any(head in targets for head in self.heads):
            self.calls.append(
                {"service": data["service"], "service_data": data.get("service_data", {})}
            )

    def snapshot(self, name: str, entry: MockConfigEntry) -> None:
        registry = er.async_get(self.hass)
        entities = {}
        for ent in sorted(
            er.async_entries_for_config_entry(registry, entry.entry_id),
            key=lambda e: e.unique_id,
        ):
            key = ent.unique_id.removeprefix(f"{entry.entry_id}_")
            state = self.hass.states.get(ent.entity_id)
            entities[key] = {
                "entity_id": ent.entity_id,
                "state": None if state is None else state.state,
                "attributes": None if state is None else dict(state.attributes),
            }
        heads = {}
        for head in self.heads:
            state = self.hass.states.get(head)
            heads[head] = {"state": state.state, "attributes": dict(state.attributes)}
        self.steps.append(
            normalize(
                {
                    "step": name,
                    "entities": entities,
                    "heads": heads,
                    "calls": self.calls,
                    "data": dict(entry.data),
                    "options": dict(entry.options),
                }
            )
        )
        self.calls = []


async def _temps(hass: HomeAssistant, a: float, b: float) -> None:
    unit = hass.config.units.temperature_unit
    for sensor, value in ((SENSOR_A, a), (SENSOR_B, b)):
        hass.states.async_set(sensor, str(value), {ATTR_UNIT_OF_MEASUREMENT: unit})
    await hass.async_block_till_done()


def _eid(hass: HomeAssistant, entry: MockConfigEntry, suffix: str) -> str:
    unique_id = f"{entry.entry_id}_{suffix}"
    for ent in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id):
        if ent.unique_id == unique_id:
            return ent.entity_id
    raise AssertionError(f"no entity {unique_id}")


async def _call(hass: HomeAssistant, domain: str, service: str, data: dict[str, Any]) -> None:
    await hass.services.async_call(domain, service, data, blocking=True)
    await hass.async_block_till_done()


async def _switch(hass: HomeAssistant, entry: MockConfigEntry, key: str, on: bool) -> None:
    await _call(
        hass, "switch", "turn_on" if on else "turn_off", {"entity_id": _eid(hass, entry, key)}
    )


async def _compute(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """One deterministic compute and apply, with any mode-change hold run out."""
    expire_dwell(entry.runtime_data)
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()


async def room_page_pass(
    hass: HomeAssistant, entry: MockConfigEntry, room: int, changes: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Open one room's page, submit what it shows (plus ``changes``), as the frontend does."""
    result = await open_options_page(hass, entry, f"room_{room}")
    values = {**prefilled(result), **(changes or {})}
    result = await submit(hass.config_entries.options, result, values)
    await hass.async_block_till_done()
    return result


Hook = Callable[[HomeAssistant, MockConfigEntry], Awaitable[None]]


async def run_scenario(
    hass: HomeAssistant, unit: str, *, after_room_pages: Hook | None = None
) -> list[dict[str, Any]]:
    """Run the whole scenario in ``unit`` ("F" or "C"); return the recorded steps.

    ``after_room_pages`` replaces the second room's untouched room-page pass
    (the mixed-install test switches that room to a dual setpoint there).
    """
    spec = UNITS[unit]
    temps = spec["temps"]
    hass.config.units = spec["system"]
    head_a, head_b = await _setup_mock_heads(hass, cls=spec["head"])
    rec = Recorder(hass, (head_a, head_b))
    await _temps(hass, *temps["boot"])

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="MXZ Coordinator",
        version=2,
        minor_version=2,
        entry_id="pinentry",
        data={
            CONF_ZONES: [
                {
                    ZONE_NAME: "Living",
                    ZONE_CLIMATE: head_a,
                    ZONE_SENSOR: SENSOR_A,
                    ZONE_HANDS_OFF: True,
                },
                {
                    ZONE_NAME: "Bedroom",
                    ZONE_CLIMATE: head_b,
                    ZONE_SENSOR: SENSOR_B,
                    ZONE_FLOOR_LOW: spec["floor_low"],
                },
            ],
        },
        options={
            CONF_IDLE_ACTION: IDLE_ACTION_FAN_ONLY,
            CONF_FAN_BOOST_ENABLE: True,
            CONF_MODE_HYSTERESIS: 0,
        },
    )
    entry.add_to_hass(hass)
    # A restart with restore: both targets and both room switches come back
    # from the last run; the coordinator itself was off.
    registry = er.async_get(hass)
    restored = []
    for slug, target in zip(("primary", "secondary"), spec["targets"], strict=True):
        number = registry.async_get_or_create(
            "number", DOMAIN, f"pinentry_{slug}_target", config_entry=entry,
            suggested_object_id=f"{slug}_target",
        ).entity_id
        switch = registry.async_get_or_create(
            "switch", DOMAIN, f"pinentry_{slug}_enable", config_entry=entry,
            suggested_object_id=f"{slug}_enable",
        ).entity_id
        unit = hass.config.units.temperature_unit
        restored.append((State(number, str(target)), {
            "native_max_value": None, "native_min_value": None, "native_step": None,
            "native_unit_of_measurement": unit, "native_value": target,
        }))
        restored.append((State(switch, "on"), {}))
    mock_restore_cache_with_extra_data(hass, restored)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    rec.snapshot("boot", entry)

    # An options-flow pass over both room pages that changes nothing.
    await room_page_pass(hass, entry, 1)
    if after_room_pages is None:
        await room_page_pass(hass, entry, 2)
    else:
        await after_room_pages(hass, entry)
    rec.snapshot("room_pages", entry)

    await _switch(hass, entry, "coordinator_enable", True)
    await _compute(hass, entry)
    rec.snapshot("coordinator_on", entry)

    async def step(name: str) -> None:
        await _temps(hass, *temps[name])
        await _compute(hass, entry)
        rec.snapshot(name, entry)

    await step("heat")
    await step("heat_run")

    # Restart in the middle of the heat run (an entry reload restores from
    # what the entities saved on removal).
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    await _compute(hass, entry)
    rec.snapshot("restart_mid_heat", entry)

    await step("heat_done")
    await step("cool")
    # Still cooling a few tenths above the target: a small cool-side fan
    # boost distance, where an off-by-a-half would change the fan speed.
    await step("cool_run")
    await step("idle")
    await step("standoff")

    # Fan auto off (a hold at the current speed), then back on.
    await _switch(hass, entry, "primary_fan_auto", False)
    await _compute(hass, entry)
    rec.snapshot("fan_auto_off", entry)
    await _switch(hass, entry, "primary_fan_auto", True)
    await _compute(hass, entry)
    rec.snapshot("fan_auto_on", entry)

    await _switch(hass, entry, "eco_idle", True)
    await _compute(hass, entry)
    rec.snapshot("eco", entry)
    await _switch(hass, entry, "eco_idle", False)
    await step("idle")

    await _switch(hass, entry, "heat_lockout", True)
    await step("heat_lockout_held")
    await step("heat_lockout_floor")
    await _switch(hass, entry, "heat_lockout", False)
    await step("idle")

    await _switch(hass, entry, "cool_lockout", True)
    await step("cool_lockout_held")
    await step("cool_lockout_ceiling")
    await _switch(hass, entry, "cool_lockout", False)
    await step("idle")

    # The freeze floor: the second room is switched off and gets cold.
    await _switch(hass, entry, "secondary_enable", False)
    await step("freeze_floor")
    await step("freeze_floor_clear")
    await _switch(hass, entry, "secondary_enable", True)
    await step("idle")

    # Hands-off: the first room is switched off, its head is released, and
    # someone runs it from its own remote.
    await _switch(hass, entry, "primary_enable", False)
    await _compute(hass, entry)
    rec.snapshot("hands_off_release", entry)
    await _call(hass, "climate", "set_hvac_mode", {"entity_id": head_a, "hvac_mode": "heat"})
    await _compute(hass, entry)
    rec.snapshot("hands_off_vote", entry)
    await _switch(hass, entry, "primary_enable", True)
    await step("idle")

    # A target write (an automation or the room's slider).
    await _call(
        hass, "number", "set_value",
        {"entity_id": _eid(hass, entry, "primary_target"), "value": spec["target_write"]},
    )
    await _compute(hass, entry)
    rec.snapshot("target_write", entry)
    await step("heat")
    return rec.steps


# Every plan zones row gained these after 3.10.0 (the lost-head vote): the
# 3.9.0 record predates them. A replay takes them out of each recorded row
# with take_vote_rows and checks them on their own, then compares the rest of
# the step to the record unchanged.
VOTE_ROW_KEYS = ("vote_status", "lost_since")


def take_vote_rows(step: dict[str, Any]) -> tuple[dict[str, Any], list[tuple[Any, ...]]]:
    """``step`` without VOTE_ROW_KEYS in its plan rows, and each row's values of them.

    A row missing a key reads ``"<missing>"`` for it, so a replay that expects
    the keys fails on a row without them instead of passing on a default.
    """
    step = json.loads(json.dumps(step))
    taken = [
        tuple(row.pop(key, "<missing>") for key in VOTE_ROW_KEYS)
        for row in step["entities"]["plan"]["attributes"]["zones"]
    ]
    return step, taken


# Every plan zones row gained these after 3.18 (Comfort priority), and the plan
# gained COMFORT_PLAN_KEY: the 3.9.0 record predates them. A replay takes them
# out with take_comfort and checks them on their own: with no Comfort priority
# entity on any room, every row reads (None, 0.0, "not_set") and the flag False.
COMFORT_ROW_KEYS = ("comfort_priority_entity", "comfort_priority", "comfort_priority_status")
COMFORT_PLAN_KEY = "mode_by_comfort_priority"
COMFORT_OFF_ROW = (None, 0.0, "not_set")


def take_comfort(step: dict[str, Any]) -> tuple[dict[str, Any], list[tuple[Any, ...]], Any]:
    """``step`` without the Comfort priority row keys and plan flag, and their values.

    A missing key reads ``"<missing>"``, so a replay that expects the keys
    fails on a plan without them instead of passing on a default.
    """
    step = deepcopy(step)
    attributes = step["entities"]["plan"]["attributes"]
    rows = [
        tuple(row.pop(key, "<missing>") for key in COMFORT_ROW_KEYS)
        for row in attributes["zones"]
    ]
    return step, rows, attributes.pop(COMFORT_PLAN_KEY, "<missing>")


# Every plan zones row gained these after 3.22 (where the target came from and
# when, Discussion #166): the 3.9.0 record predates them. A replay takes them
# out with take_provenance and checks them against provenance: the targets come
# back from restore with no source on record, and the only write is the
# scenario's target write to the first room, through its number.
PROVENANCE_ROW_KEYS = ("target_source", "target_set_at")
NO_PROVENANCE = (None, None)
HOME_ASSISTANT_WRITE = ("home_assistant", "<time>")
FIRST_TARGET_WRITE = "target_write"


def take_provenance(step: dict[str, Any]) -> tuple[dict[str, Any], list[tuple[Any, ...]]]:
    """``step`` without PROVENANCE_ROW_KEYS in its plan rows, and each row's values of them.

    A missing key reads ``"<missing>"``, so a replay that expects the keys
    fails on a plan without them instead of passing on a default.
    """
    step = deepcopy(step)
    rows = [
        tuple(row.pop(key, "<missing>") for key in PROVENANCE_ROW_KEYS)
        for row in step["entities"]["plan"]["attributes"]["zones"]
    ]
    return step, rows


def provenance(steps: list[dict[str, Any]]) -> list[list[tuple[Any, ...]]]:
    """What take_provenance must find, step by step, in a replay of the scenario ``steps``."""
    names = [s["step"] for s in steps]
    written = names.index(FIRST_TARGET_WRITE)
    return [
        [HOME_ASSISTANT_WRITE if i >= written else NO_PROVENANCE, NO_PROVENANCE]
        for i in range(len(names))
    ]


# Home Assistant 2026.11 publishes temperature_unit, the system unit, on every
# climate entity (the thermostats and the heads alike); the 3.9.0 record
# predates it. A replay takes it out of each climate entity's attributes with
# take_climate_units and checks it on its own. On an older core every entity
# reads "<missing>", so a unit that appears there fails as well.
HA_PUBLISHES_CLIMATE_UNIT = hasattr(
    getattr(climate_const, "ClimateEntityStateAttribute", None), "TEMPERATURE_UNIT"
)


def _climate_attributes(step: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Each climate entity's attributes in ``step`` (the dicts themselves), by name."""
    return {
        name: entity["attributes"]
        for group in ("entities", "heads")
        for name, entity in step[group].items()
        if entity["attributes"] is not None and "hvac_modes" in entity["attributes"]
    }


def take_climate_units(step: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """``step`` without temperature_unit on its climate entities, and each one's value."""
    step = deepcopy(step)
    taken = {
        name: attributes.pop("temperature_unit", "<missing>")
        for name, attributes in _climate_attributes(step).items()
    }
    return step, taken


def climate_units(recorded: dict[str, Any], unit: str) -> dict[str, Any]:
    """What take_climate_units must find, on this core, in a replay of ``recorded``."""
    value = ("°F" if unit == "F" else "°C") if HA_PUBLISHES_CLIMATE_UNIT else "<missing>"
    return dict.fromkeys(_climate_attributes(recorded), value)


# Each room's Fan auto switch shows own_fan_speeds (#184, a save of Fan boost limits): which of
# its remembered speeds a start may read as MXZ's own writes. The 3.9.0 record predates it. A
# replay takes it out with take_own_fan_speeds and checks it against own_fan_speeds, read off
# the record: a switch that is on, with a speed remembered, lists its remembered speeds other
# than auto, oldest first (both heads list all five speeds and no room sets limits); a switch
# that is off (a hold) or remembers nothing has none.
OWN_FAN_SPEEDS = "own_fan_speeds"


def _fan_auto_switches(step: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Each Fan auto switch in ``step`` (the entity dicts themselves), by name."""
    return {
        name: entity
        for name, entity in step["entities"].items()
        if entity["attributes"] is not None and "last_fan_command" in entity["attributes"]
    }


def take_own_fan_speeds(step: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """``step`` without own_fan_speeds on its Fan auto switches, and each one's value."""
    step = deepcopy(step)
    taken = {
        name: entity["attributes"].pop(OWN_FAN_SPEEDS, "<missing>")
        for name, entity in _fan_auto_switches(step).items()
    }
    return step, taken


def own_fan_speeds(recorded: dict[str, Any]) -> dict[str, Any]:
    """What take_own_fan_speeds must find in a replay of ``recorded``."""
    want: dict[str, Any] = {}
    for name, entity in _fan_auto_switches(recorded).items():
        attributes = entity["attributes"]
        last, prior = attributes["last_fan_command"], attributes["prior_fan_command"]
        if entity["state"] != "on" or last is None:
            want[name] = "<missing>"
        else:
            want[name] = [token for token in dict.fromkeys((prior, last)) if token != "auto"]
    return want


# A room thermostat shows Heating or Cooling only when its head reports them. 3.9.0 took both
# from the plan (and, for a head a person runs, from the head's mode), and this scenario's heads
# report no hvac_action at all. A replay takes hvac_action out of each room thermostat with
# take_room_actions and checks it against room_actions, read off the record: where 3.9.0 showed
# heating or cooling the thermostat now has no action, and its idle and off stand as recorded.
ACTIONS_ONLY_A_HEAD_REPORTS = ("heating", "cooling")


def _room_thermostats(step: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Each room thermostat's attributes in ``step`` (the dicts themselves), by name."""
    return {
        name: entity["attributes"]
        for name, entity in step["entities"].items()
        if name.endswith("_thermostat") and entity["attributes"] is not None
    }


def take_room_actions(step: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """``step`` without hvac_action on its room thermostats, and each one's value."""
    step = deepcopy(step)
    taken = {
        name: attributes.pop("hvac_action", "<missing>")
        for name, attributes in _room_thermostats(step).items()
    }
    return step, taken


def room_actions(recorded: dict[str, Any]) -> dict[str, Any]:
    """What take_room_actions must find in a replay of ``recorded``."""
    assert not any("hvac_action" in head["attributes"] for head in recorded["heads"].values())
    return {
        name: "<missing>" if action in ACTIONS_ONLY_A_HEAD_REPORTS else action
        for name, action in take_room_actions(recorded)[1].items()
    }


# Each room thermostat shows last_request and last_run_change: the last thing asked of the
# room, and the last thing MXZ did with its head and why. The 3.9.0 record predates both. A
# replay takes them out with take_last_changes and checks them against last_changes, read off
# the record step by step:
# - Nothing is kept across a start, and the first plan after one records nothing: both are
#   None at "boot" and at the restart, whatever the room was doing.
# - A request is on record from the step a room's switch or target differs from the step
#   before. The scenario makes bare service calls, so nobody is named.
# - A room's head is run when the plan's mode is heat or cool and the room's row engages in
#   it. A step where that differs from the step before is a run change: a start, for the
#   room's floor where the row's floor_want is that mode and for its own call otherwise, or a
#   stop. A room in this scenario stops for one of three reasons, each on the recorded step:
#   the room is off, eco idle is on, or neither (its call ended at its target).
LAST_CHANGE_KEYS = ("last_request", "last_run_change")
STARTS = ("boot", "restart_mid_heat")
ROOM_SLUGS = ("primary", "secondary")
STAMPED = "<time>"


def take_last_changes(step: dict[str, Any]) -> tuple[dict[str, Any], dict[str, tuple[Any, ...]]]:
    """``step`` without the two records on its room thermostats, and each one's pair."""
    step = deepcopy(step)
    taken = {
        name: tuple(attributes.pop(key, "<missing>") for key in LAST_CHANGE_KEYS)
        for name, attributes in _room_thermostats(step).items()
    }
    return step, taken


def _room_run(step: dict[str, Any], index: int) -> str | None:
    """The mode the room's head is run in at a recorded ``step``, or None."""
    plan = step["entities"]["plan"]
    engage = plan["attributes"]["zones"][index]["engage"]
    return engage if plan["state"] in ("heat", "cool") and engage == plan["state"] else None


def _run_change(step: dict[str, Any], index: int, mode: str | None) -> dict[str, Any]:
    row = step["entities"]["plan"]["attributes"]["zones"][index]
    if mode is not None:
        reason = "floor" if row["floor_want"] == mode else "call"
        return {"change": mode, "reason": reason, "at": STAMPED}
    if not row["enabled"]:
        reason = "disabled"
    elif step["entities"]["eco_idle"]["state"] == "on":
        reason = "eco"
    else:
        reason = "at_target"
    return {"change": "stopped", "reason": reason, "at": STAMPED}


def _request(before: dict[str, Any], step: dict[str, Any], slug: str) -> dict[str, Any] | None:
    """The request the recorded ``step`` made of the room since ``before``, if it made one."""
    was, now = before["entities"], step["entities"]
    if now[f"{slug}_enable"]["state"] != was[f"{slug}_enable"]["state"]:
        change = "turned_on" if now[f"{slug}_enable"]["state"] == "on" else "turned_off"
    elif now[f"{slug}_target"]["state"] != was[f"{slug}_target"]["state"]:
        change = "target"
    else:
        return None
    return {"change": change, "by": None, "at": STAMPED}


def last_changes(steps: list[dict[str, Any]]) -> list[dict[str, tuple[Any, ...]]]:
    """What take_last_changes must find, step by step, in a replay of the scenario ``steps``."""
    wanted: list[dict[str, tuple[Any, ...]]] = []
    requests: dict[str, Any] = {}
    runs: dict[str, Any] = {}
    for at, step in enumerate(steps):
        if step["step"] in STARTS:
            requests, runs = dict.fromkeys(ROOM_SLUGS), dict.fromkeys(ROOM_SLUGS)
        else:
            for index, slug in enumerate(ROOM_SLUGS):
                requests[slug] = _request(steps[at - 1], step, slug) or requests[slug]
                mode = _room_run(step, index)
                if mode != _room_run(steps[at - 1], index):
                    runs[slug] = _run_change(step, index, mode)
        wanted.append({f"{slug}_thermostat": (requests[slug], runs[slug]) for slug in ROOM_SLUGS})
    return wanted


# 3.18 keeps the time of the last real mode change and shows the hold it sets
# on every room thermostat (mode_change_hold_remaining, mode_change_hold_until);
# the 3.9.0 record predates both. A replay takes them out with take_mode_hold
# and checks them on their own against mode_hold, which reads the expectation
# off the record: the scenario runs with no wait (mode_hysteresis 0), so a
# thermostat never shows a hold, and a head never carries the attributes.
#
# The plan's seconds_since_mode_change is taken out too. 3.9.0 counted it from
# startup; a fresh install now has no mode change on record and shows None
# until the first one. In this scenario that is every step before the first
# flip, to heat; after them the pinned "<seconds>" stands.
HOLD_KEYS = ("mode_change_hold_remaining", "mode_change_hold_until")
BEFORE_ANY_MODE_CHANGE = ("boot", "room_pages", "coordinator_on")


def take_entry(step: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """``step`` without its stored data and options, what they mean, and the stores themselves.

    What they mean is how every release up to 3.22.0 read them: ``{**data, **options}``.
    From entry v2.3 each key is stored in one of the two (tests/one_home.py), so a replay
    of a record captured before that compares what the entry means, not where it is kept.

    From entry v3.1 the rooms are stored each under its id, with the ids in priority order.
    What that means to those releases is the rooms as a list in that order (``zones``), and
    it is given here that way. The scenario's entry was stored before v3.1, so each room's
    id must be the slug its place gave its entities, which is how the record names them.
    """
    step = deepcopy(step)
    data, options = step.pop("data"), step.pop("options")
    meant = {**data, **options}
    if ROOMS in data:
        rooms = stored_rooms(data)
        assert stored_room_ids(data) == [slot_id(place) for place in range(len(rooms))]
        del meant[ROOMS], meant[PRIORITY_ORDER]
        meant["zones"] = rooms
    return step, meant, {"data": data, "options": options}


def take_mode_hold(step: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], Any]:
    """``step`` without the hold attributes and the plan's seconds since a change.

    Returns each climate entity's hold values ("<missing>" where absent) and
    the plan's seconds_since_mode_change ("<missing>" if the plan lacks it).
    """
    step = deepcopy(step)
    holds = {
        name: tuple(attributes.pop(key, "<missing>") for key in HOLD_KEYS)
        for name, attributes in _climate_attributes(step).items()
    }
    since = step["entities"]["plan"]["attributes"].pop("seconds_since_mode_change", "<missing>")
    return step, holds, since


def mode_hold(recorded: dict[str, Any]) -> tuple[dict[str, Any], Any]:
    """What take_mode_hold must find in a replay of ``recorded``."""
    thermostats = set(recorded["entities"])
    holds = {
        name: (0, None) if name in thermostats else ("<missing>", "<missing>")
        for name in _climate_attributes(recorded)
    }
    since = (
        None if recorded["step"] in BEFORE_ANY_MODE_CHANGE
        else recorded["entities"]["plan"]["attributes"]["seconds_since_mode_change"]
    )
    return holds, since


def dumps(record: dict[str, Any]) -> str:
    return json.dumps(record, indent=1, sort_keys=True) + "\n"
