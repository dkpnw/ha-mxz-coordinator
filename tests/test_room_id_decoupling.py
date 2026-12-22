"""Room identity (room_id) decoupled from priority rank (index / zone_slug(i)).

When a room's permanent ``room_id`` differs from its priority slot (for example
the first room in the priority order is stored under ``secondary`` and the
second under ``r_4e8a9c12``), entity unique_ids,
enable-switch icons, thermostat/button/in-place-dual lookups, per-room
controllers (floor, dry, openings), persisted ``mode.finish_wait_for``, and
diagnostics room keys follow ``room_id``, while ``Plan.to_attributes()`` and
``sensor.*_plan`` still publish ``primary_*`` / ``secondary_*`` and ``zones[]``
by priority rank.
"""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from typing import Any

from homeassistant.components.climate import HVACAction, HVACMode
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from custom_components.mxz_coordinator.const import (
    CONF_IDLE_ACTION,
    CONF_MODE_HYSTERESIS,
    CONF_PRIORITY_ORDER,
    CONF_ROOMS,
    CONF_ZONES,
    DOMAIN,
    DUAL_ZONE_ENTITY_SUFFIXES,
    IDLE_ACTION_FAN_ONLY,
    MODE_COOL,
    MODE_HEAT,
    OPENING_ZONE_ENTITY_SUFFIXES,
    ZONE_ALLOW_DRY,
    ZONE_CLIMATE,
    ZONE_DUAL_SETPOINT,
    ZONE_ENTITY_SUFFIXES,
    ZONE_FLOOR_LOW,
    ZONE_ID,
    ZONE_NAME,
    ZONE_OPENING_CLOSE_DELAY,
    ZONE_OPENING_ENTITY,
    ZONE_OPENING_OPEN_DELAY,
    ZONE_OPENING_PAUSE,
    ZONE_SENSOR,
)
from custom_components.mxz_coordinator.coordinator import _parse_zones
from custom_components.mxz_coordinator.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.mxz_coordinator.plan import Plan, RoomPlan, RoomReports
from custom_components.mxz_coordinator.resume import (
    FINISH_WAIT_FOR_KEY,
    FINISH_WAIT_MODE_KEY,
    FINISH_WAIT_SINCE_KEY,
    MODE_AT_KEY,
    MODE_BY_VOTES_KEY,
    MODE_KEY,
    SECTION_MODE,
    SECTION_ROOMS,
    SECTION_SWITCHES,
)
from custom_components.mxz_coordinator.room_state import ROOM_STATE_VERSION
from custom_components.mxz_coordinator.settings import entry_config
from tests.clocks import pass_time
from tests.ha_test import (
    MockConfigEntry,
    MockModule,
    MockPlatform,
    async_fire_time_changed,
    mock_integration,
    mock_platform,
)
from tests.head_entity import report_action
from tests.one_home import rooms_data
from tests.test_drive import MockHead, _recompute, _set_temp
from tests.test_dry_mode import DryHead
from tests.test_startup_continuity import _switch

SENSORS = ("sensor.room_a_temp", "sensor.room_b_temp", "sensor.room_c_temp")
WINDOW = "binary_sensor.room_a_window"


async def _register_heads(
    hass: HomeAssistant,
    count: int = 3,
    *,
    cls: type[MockHead] = MockHead,
) -> list[str]:
    """Register ``count`` mock ESPHome heads and return their entity IDs."""
    heads = [cls(f"decouple_{i}") for i in range(count)]

    async def _async_setup_platform(
        hass: HomeAssistant,
        config: Any,
        async_add_entities: Any,
        discovery_info: Any = None,
    ) -> None:
        async_add_entities(heads)

    mock_integration(hass, MockModule("esphome"))
    mock_platform(
        hass, "esphome.climate", MockPlatform(async_setup_platform=_async_setup_platform)
    )
    assert await async_setup_component(
        hass, "climate", {"climate": {"platform": "esphome"}}
    )
    await hass.async_block_till_done()
    return [head.entity_id for head in heads]


def _entry_by_unique_id(
    hass: HomeAssistant, entry: MockConfigEntry, suffix: str
) -> er.RegistryEntry:
    reg = er.async_get(hass)
    expected = f"{entry.entry_id}_{suffix}"
    for ent in er.async_entries_for_config_entry(reg, entry.entry_id):
        if ent.unique_id == expected:
            return ent
    raise AssertionError(f"no registry entry with unique_id {expected!r}")


def _eid_for(hass: HomeAssistant, entry: MockConfigEntry, suffix: str) -> str:
    return _entry_by_unique_id(hass, entry, suffix).entity_id


def _room_plan(slug: str, name: str, demand: str, engage: str, temp: float) -> RoomPlan:
    return RoomPlan(
        slug=slug,
        name=name,
        demand=demand,
        engage=engage,
        temp=temp,
        target=70.0,
        target_range=None,
        enabled=True,
        drift=1.5,
        drift_heat=1.5,
        drift_cool=1.5,
        start_points={"cool_above": 71.5, "heat_below": 68.5},
        sensor_health="healthy",
        sensor_age=5,
        hands_off=None,
        hands_off_vote=None,
        vote_status="live",
        lost_since=None,
        vote_basis={},
        safety_priority=False,
        comfort_priority_entity=None,
        comfort_priority=0.0,
        comfort_priority_status="off",
        floor_low=None,
        floor_high=None,
        floor_want=None,
        dry={},
        opening={},
    )


def _stored(rooms: list[dict[str, Any]]) -> dict[str, Any]:
    """Entry data (v3.1) holding ``rooms``, each naming its id, in this priority order."""
    return rooms_data(
        [{key: value for key, value in room.items() if key != ZONE_ID} for room in rooms],
        [room[ZONE_ID] for room in rooms],
    )


def _wiring(letter: str, number: int) -> dict[str, Any]:
    return {
        ZONE_NAME: f"Room {letter}",
        ZONE_CLIMATE: f"climate.head_{number}",
        ZONE_SENSOR: f"sensor.room_{letter.lower()}_temp",
    }


def test_parse_zones_takes_each_room_id_from_the_key_its_room_is_stored_under() -> None:
    """A room's id is the key it is stored under, and its rank is its place in the order.

    The id written inside the record is a copy: one that is missing, blank, no
    string, or names another room changes nothing.
    """
    rooms = {
        "secondary": {ZONE_ID: "secondary", **_wiring("A", 1)},
        "r_4e8a9c12": {ZONE_ID: "r_4e8a9c12", **_wiring("B", 2)},
        "zone_3": _wiring("C", 3),
        "zone_4": {ZONE_ID: "", **_wiring("D", 4)},
        "zone_5": {ZONE_ID: "   ", **_wiring("E", 5)},
        "zone_6": {ZONE_ID: 123, **_wiring("F", 6)},
        "primary": {ZONE_ID: "zone_3", **_wiring("G", 7)},
    }
    conf = {CONF_ROOMS: rooms, CONF_PRIORITY_ORDER: list(rooms)}
    zones = _parse_zones(conf, target_default=70.0, engage_bounds=(0.5, 4.0))
    assert [(z.index, z.slug, z.room_id, z.climate_id) for z in zones] == [
        (0, "secondary", "secondary", "climate.head_1"),
        (1, "r_4e8a9c12", "r_4e8a9c12", "climate.head_2"),
        (2, "zone_3", "zone_3", "climate.head_3"),
        (3, "zone_4", "zone_4", "climate.head_4"),
        (4, "zone_5", "zone_5", "climate.head_5"),
        (5, "zone_6", "zone_6", "climate.head_6"),
        (6, "primary", "primary", "climate.head_7"),
    ]

    reordered = {CONF_ROOMS: rooms, CONF_PRIORITY_ORDER: list(rooms)[::-1]}
    zones = _parse_zones(reordered, target_default=70.0, engage_bounds=(0.5, 4.0))
    assert [(z.index, z.room_id, z.climate_id) for z in zones] == [
        (0, "primary", "climate.head_7"),
        (1, "zone_6", "climate.head_6"),
        (2, "zone_5", "climate.head_5"),
        (3, "zone_4", "climate.head_4"),
        (4, "zone_3", "climate.head_3"),
        (5, "r_4e8a9c12", "climate.head_2"),
        (6, "secondary", "climate.head_1"),
    ]


def test_a_zones_list_reads_with_the_id_each_place_gave_its_entities() -> None:
    """An entry no migration has reached yet stores a zones list. No release wrote an id
    into one, so each room is read under the slug its place gave its entities, whatever
    its record says."""
    stored = SimpleNamespace(
        data={
            CONF_ZONES: [
                {ZONE_ID: "secondary", **_wiring("A", 1)},
                _wiring("B", 2),
                {ZONE_ID: "r_4e8a9c12", **_wiring("C", 3)},
            ]
        },
        options={},
    )
    zones = _parse_zones(entry_config(stored), target_default=70.0, engage_bounds=(0.5, 4.0))
    assert [(z.index, z.room_id, z.climate_id) for z in zones] == [
        (0, "primary", "climate.head_1"),
        (1, "secondary", "climate.head_2"),
        (2, "zone_3", "climate.head_3"),
    ]


def test_plan_to_attributes_keys_slots_by_priority_rank_and_keeps_room_row_unchanged() -> None:
    """Top-level plan attributes follow priority rank, while plan.room() uses room_id."""
    r0 = _room_plan("secondary", "Room A", MODE_COOL, MODE_COOL, 75.0)
    r1 = _room_plan("r_4e8a9c12", "Room B", MODE_HEAT, "parked", 65.0)
    r2 = _room_plan("primary", "Room C", "neutral", "satisfied", 70.0)
    plan = Plan(
        rooms=[r0, r1, r2],
        state=MODE_COOL,
        standoff=True,
        mode_by_hands_off=False,
        mode_by_safety=False,
        mode_by_comfort_priority=False,
        mode_by_floor=False,
        sensors_ok=True,
        seconds_since_mode_change=120,
        mode_change_allowed=True,
        inhibited=False,
        idle_action=IDLE_ACTION_FAN_ONLY,
    )
    reports = RoomReports(
        fan_hold=False, control_reasons=[], floor={}, delivery={}, head={}
    )
    rows = [room.to_attributes(reports) for room in plan.rooms]
    assert "room_id" not in rows[0] and "slug" not in rows[0]
    assert "room_id" not in rows[1] and "slug" not in rows[1]

    attrs = plan.to_attributes(rows)
    assert attrs["primary_demand"] == MODE_COOL
    assert attrs["primary_engage"] == MODE_COOL
    assert attrs["primary_temp"] == 75.0
    assert attrs["secondary_demand"] == MODE_HEAT
    assert attrs["secondary_engage"] == "parked"
    assert attrs["secondary_temp"] == 65.0
    assert attrs["zone_3_demand"] == "neutral"
    assert attrs["zone_3_engage"] == "satisfied"
    assert attrs["zone_3_temp"] == 70.0
    assert "r_4e8a9c12_demand" not in attrs
    assert [row["name"] for row in attrs["zones"]] == ["Room A", "Room B", "Room C"]

    assert plan.room("secondary") is r0
    assert plan.room("r_4e8a9c12") is r1
    assert plan.room("primary") is r2
    assert plan.room("zone_3") is None


async def test_entities_icons_pruning_plan_sensor_and_diagnostics_follow_decoupled_room_ids(
    hass: HomeAssistant,
) -> None:
    """Unique IDs, icons, pruning, plan sensor slots, and diagnostics honor decoupled IDs."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    heads = await _register_heads(hass, count=3)
    for sensor_id, temp in zip(SENSORS, (75.0, 65.0, 70.0), strict=True):
        await _set_temp(hass, sensor_id, temp)
    hass.states.async_set(WINDOW, "off")

    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        minor_version=1,
        data=_stored(
            [
                {
                    ZONE_ID: "secondary",
                    ZONE_NAME: "Room A",
                    ZONE_CLIMATE: heads[0],
                    ZONE_SENSOR: SENSORS[0],
                    ZONE_OPENING_ENTITY: WINDOW,
                    ZONE_OPENING_PAUSE: True,
                },
                {
                    ZONE_ID: "r_4e8a9c12",
                    ZONE_NAME: "Room B",
                    ZONE_CLIMATE: heads[1],
                    ZONE_SENSOR: SENSORS[1],
                    ZONE_DUAL_SETPOINT: True,
                },
                {
                    ZONE_ID: "primary",
                    ZONE_NAME: "Room C",
                    ZONE_CLIMATE: heads[2],
                    ZONE_SENSOR: SENSORS[2],
                },
            ]
        ),
        options={CONF_MODE_HYSTERESIS: 0, CONF_IDLE_ACTION: IDLE_ACTION_FAN_ONLY},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    coord = entry.runtime_data
    assert [(z.index, z.room_id) for z in coord.zones] == [
        (0, "secondary"),
        (1, "r_4e8a9c12"),
        (2, "primary"),
    ]

    reg = er.async_get(hass)
    actual_uids = {
        ent.unique_id for ent in er.async_entries_for_config_entry(reg, entry.entry_id)
    }
    expected_uids = {
        f"{entry.entry_id}_{key}"
        for key in (
            "coordinator_enable",
            "eco_idle",
            "heat_lockout",
            "cool_lockout",
            "shared_mode",
            "plan",
        )
    }
    for rid, extra in (
        ("secondary", OPENING_ZONE_ENTITY_SUFFIXES),
        ("r_4e8a9c12", DUAL_ZONE_ENTITY_SUFFIXES),
        ("primary", ()),
    ):
        for suffix in (*ZONE_ENTITY_SUFFIXES, *extra):
            expected_uids.add(f"{entry.entry_id}_{rid}_{suffix}")
    assert actual_uids == expected_uids

    # Icons follow permanent room_id, never priority index.
    assert _entry_by_unique_id(hass, entry, "secondary_enable").original_icon == "mdi:sofa"
    assert (
        _entry_by_unique_id(hass, entry, "r_4e8a9c12_enable").original_icon
        == "mdi:home-thermometer-outline"
    )
    assert _entry_by_unique_id(hass, entry, "primary_enable").original_icon == "mdi:bed"

    # Enable coordinator and all three rooms: Room A (index 0, id="secondary") calls cool,
    # Room B (index 1, id="r_4e8a9c12") calls heat -> standoff won by priority index 0.
    await _switch(hass, _eid_for(hass, entry, "coordinator_enable"), True)
    for rid in ("secondary", "r_4e8a9c12", "primary"):
        await _switch(hass, _eid_for(hass, entry, f"{rid}_enable"), True)
    await _recompute(hass, entry)

    plan_state = hass.states.get(_eid_for(hass, entry, "plan"))
    assert plan_state is not None
    assert plan_state.state == MODE_COOL
    assert plan_state.attributes["primary_demand"] == MODE_COOL
    assert plan_state.attributes["primary_engage"] == MODE_COOL
    assert plan_state.attributes["secondary_demand"] == MODE_HEAT
    assert plan_state.attributes["secondary_engage"] == MODE_HEAT
    assert plan_state.attributes["standoff"] is True
    assert [row["name"] for row in plan_state.attributes["zones"]] == [
        "Room A",
        "Room B",
        "Room C",
    ]
    assert all("room_id" not in row for row in plan_state.attributes["zones"])

    # Diagnostics keys rooms by room_id, exposes priority index, and keeps plan by slot.
    diag = await async_get_config_entry_diagnostics(hass, entry)
    assert list(diag["rooms"]) == ["secondary", "r_4e8a9c12", "primary"]
    assert diag["rooms"]["secondary"]["index"] == 0
    assert diag["rooms"]["r_4e8a9c12"]["index"] == 1
    assert diag["rooms"]["primary"]["index"] == 2
    assert "room_id" not in diag["rooms"]["secondary"]["settings"]
    assert diag["coordinator"]["plan"]["primary_demand"] == MODE_COOL
    assert diag["coordinator"]["plan"]["secondary_demand"] == MODE_HEAT
    assert diag["coordinator"]["plan"]["zone_3_demand"] == "neutral"


async def test_thermostat_drift_button_and_dual_switch_in_place_follow_room_id(
    hass: HomeAssistant,
) -> None:
    """Room thermostat, follow-global drift button, and dual switch in place use room_id."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    heads = await _register_heads(hass, count=2)
    await _set_temp(hass, SENSORS[0], 75.0)
    await _set_temp(hass, SENSORS[1], 70.0)

    zones = [
        {
            ZONE_ID: "secondary",
            ZONE_NAME: "Room A",
            ZONE_CLIMATE: heads[0],
            ZONE_SENSOR: SENSORS[0],
        },
        {
            ZONE_ID: "r_4e8a9c12",
            ZONE_NAME: "Room B",
            ZONE_CLIMATE: heads[1],
            ZONE_SENSOR: SENSORS[1],
        },
    ]
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        minor_version=1,
        data=_stored(zones),
        options={CONF_MODE_HYSTERESIS: 0, CONF_IDLE_ACTION: IDLE_ACTION_FAN_ONLY},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    coord = entry.runtime_data
    await _switch(hass, _eid_for(hass, entry, "coordinator_enable"), True)

    # Room thermostat write updates the right room's target and enable siblings.
    tile_b = _eid_for(hass, entry, "r_4e8a9c12_thermostat")
    await hass.services.async_call(
        "climate",
        "set_temperature",
        {"entity_id": tile_b, "temperature": 73, "hvac_mode": HVACMode.HEAT_COOL},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert coord.zones[1].target == 73.0
    assert coord.zones[1].enable is True
    assert coord.zones[0].enable is False
    assert float(hass.states.get(_eid_for(hass, entry, "r_4e8a9c12_target")).state) == 73.0
    assert hass.states.get(_eid_for(hass, entry, "r_4e8a9c12_enable")).state == "on"

    # Follow-global drift button tracks and resets {entry_id}_r_4e8a9c12_drift.
    drift_eid = _eid_for(hass, entry, "r_4e8a9c12_drift")
    button_eid = _eid_for(hass, entry, "r_4e8a9c12_drift_follow_global")
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": drift_eid, "value": 2.5},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert coord.zones[1].drift == 2.5

    await hass.services.async_call(
        "button", "press", {"entity_id": button_eid}, blocking=True
    )
    await hass.async_block_till_done()
    assert coord.zones[1].drift is None

    reg = er.async_get(hass)
    reg.async_update_entity(drift_eid, disabled_by=er.RegistryEntryDisabler.USER)
    await hass.async_block_till_done()
    assert hass.states.get(button_eid).state == "unavailable"
    reg.async_update_entity(drift_eid, disabled_by=None)
    await hass.async_block_till_done()

    # In-place dual setpoint switch creates and removes r_4e8a9c12_target_low/high only,
    # keeping the coordinator instance in place (no reload).
    updated_on = [dict(zones[0]), {**zones[1], ZONE_DUAL_SETPOINT: True}]
    hass.config_entries.async_update_entry(entry, data=_stored(updated_on))
    await hass.async_block_till_done()
    assert entry.runtime_data is coord
    assert coord.zones[1].dual is True
    for suffix in DUAL_ZONE_ENTITY_SUFFIXES:
        assert (
            reg.async_get_entity_id(
                "number", DOMAIN, f"{entry.entry_id}_r_4e8a9c12_{suffix}"
            )
            is not None
        )

    updated_off = [dict(zones[0]), dict(zones[1])]
    hass.config_entries.async_update_entry(entry, data=_stored(updated_off))
    await hass.async_block_till_done()
    assert entry.runtime_data is coord
    assert coord.zones[1].dual is False
    for suffix in DUAL_ZONE_ENTITY_SUFFIXES:
        assert (
            reg.async_get_entity_id(
                "number", DOMAIN, f"{entry.entry_id}_r_4e8a9c12_{suffix}"
            )
            is None
        )
    assert (
        reg.async_get_entity_id("number", DOMAIN, f"{entry.entry_id}_secondary_target")
        is not None
    )


async def test_floor_guard_follows_room_id(hass: HomeAssistant) -> None:
    """Freeze floor tracks tripped state by room_id even when room_id != slot."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    heads = await _register_heads(hass, count=2)
    await _set_temp(hass, SENSORS[0], 50.0)
    await _set_temp(hass, SENSORS[1], 70.0)

    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        minor_version=1,
        data=_stored(
            [
                {
                    ZONE_ID: "r_4e8a9c12",
                    ZONE_NAME: "Room A",
                    ZONE_CLIMATE: heads[0],
                    ZONE_SENSOR: SENSORS[0],
                    ZONE_FLOOR_LOW: 55.0,
                },
                {
                    ZONE_ID: "primary",
                    ZONE_NAME: "Room B",
                    ZONE_CLIMATE: heads[1],
                    ZONE_SENSOR: SENSORS[1],
                },
            ]
        ),
        options={CONF_MODE_HYSTERESIS: 0, CONF_IDLE_ACTION: IDLE_ACTION_FAN_ONLY},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    coord = entry.runtime_data
    await _switch(hass, _eid_for(hass, entry, "coordinator_enable"), True)
    await _recompute(hass, entry)

    assert coord.floor.tripped("r_4e8a9c12") is True
    assert coord.floor.tripped("primary") is False
    assert hass.states.get(heads[0]).state == MODE_HEAT

    await report_action(hass, heads[0], HVACAction.HEATING)
    await hass.async_block_till_done()
    tile = hass.states.get(_eid_for(hass, entry, "r_4e8a9c12_thermostat"))
    assert tile is not None
    assert tile.state == HVACMode.OFF
    assert tile.attributes["hvac_action"] == HVACAction.HEATING


async def test_dry_mode_follows_room_id(hass: HomeAssistant) -> None:
    """Allow Dry tracks held Dry state by room_id even when room_id != slot."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    heads = await _register_heads(hass, count=2, cls=DryHead)
    await _set_temp(hass, SENSORS[0], 70.0)
    await _set_temp(hass, SENSORS[1], 70.0)

    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        minor_version=1,
        data=_stored(
            [
                {
                    ZONE_ID: "r_4e8a9c12",
                    ZONE_NAME: "Room A",
                    ZONE_CLIMATE: heads[0],
                    ZONE_SENSOR: SENSORS[0],
                    ZONE_ALLOW_DRY: True,
                },
                {
                    ZONE_ID: "primary",
                    ZONE_NAME: "Room B",
                    ZONE_CLIMATE: heads[1],
                    ZONE_SENSOR: SENSORS[1],
                },
            ]
        ),
        options={CONF_MODE_HYSTERESIS: 0, CONF_IDLE_ACTION: IDLE_ACTION_FAN_ONLY},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    coord = entry.runtime_data
    await _switch(hass, _eid_for(hass, entry, "coordinator_enable"), True)
    tile_eid = _eid_for(hass, entry, "r_4e8a9c12_thermostat")
    await hass.services.async_call(
        "climate",
        "set_hvac_mode",
        {"entity_id": tile_eid, "hvac_mode": HVACMode.DRY},
        blocking=True,
    )
    await hass.async_block_till_done()
    await _recompute(hass, entry)

    assert hass.states.get(heads[0]).state == HVACMode.DRY
    assert coord.dry.state("r_4e8a9c12") == "held"
    assert coord.dry.state("primary") is None
    assert hass.states.get(tile_eid).state == HVACMode.DRY


async def test_openings_pause_and_override_follow_room_id(
    hass: HomeAssistant, freezer: Any
) -> None:
    """Door/window pause, binary sensor, and override switch follow room_id."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    heads = await _register_heads(hass, count=2)
    await _set_temp(hass, SENSORS[0], 76.0)
    await _set_temp(hass, SENSORS[1], 70.0)
    hass.states.async_set(WINDOW, "off")

    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        minor_version=1,
        data=_stored(
            [
                {
                    ZONE_ID: "secondary",
                    ZONE_NAME: "Room A",
                    ZONE_CLIMATE: heads[0],
                    ZONE_SENSOR: SENSORS[0],
                    ZONE_OPENING_ENTITY: WINDOW,
                    ZONE_OPENING_PAUSE: True,
                    ZONE_OPENING_OPEN_DELAY: 30,
                    ZONE_OPENING_CLOSE_DELAY: 60,
                },
                {
                    ZONE_ID: "r_4e8a9c12",
                    ZONE_NAME: "Room B",
                    ZONE_CLIMATE: heads[1],
                    ZONE_SENSOR: SENSORS[1],
                },
            ]
        ),
        options={CONF_MODE_HYSTERESIS: 0, CONF_IDLE_ACTION: IDLE_ACTION_FAN_ONLY},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    coord = entry.runtime_data
    await _switch(hass, _eid_for(hass, entry, "coordinator_enable"), True)
    await _switch(hass, _eid_for(hass, entry, "secondary_enable"), True)
    await _recompute(hass, entry)

    hass.states.async_set(WINDOW, "on")
    await hass.async_block_till_done()
    freezer.tick(timedelta(seconds=31))
    pass_time(coord, 31)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    await _recompute(hass, entry)

    assert coord.openings.paused(coord.zones[0]) is True
    assert coord.openings.record("secondary") is not None
    assert coord.openings.record("primary") is None
    assert hass.states.get(_eid_for(hass, entry, "secondary_paused_open")).state == "on"

    await _switch(hass, _eid_for(hass, entry, "secondary_window_override"), True)
    await _recompute(hass, entry)
    assert coord.openings.paused(coord.zones[0]) is False
    assert coord.openings.override_on("secondary") is True
    assert hass.states.get(_eid_for(hass, entry, "secondary_paused_open")).state == "off"


async def test_finish_wait_for_persists_and_restores_by_room_id(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """mode.finish_wait_for stores and restores running rooms by room_id, not slot."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    heads = await _register_heads(hass, count=2)
    await _set_temp(hass, SENSORS[0], 76.0)
    await _set_temp(hass, SENSORS[1], 70.0)

    zones = [
        {
            ZONE_ID: "secondary",
            ZONE_NAME: "Room A",
            ZONE_CLIMATE: heads[0],
            ZONE_SENSOR: SENSORS[0],
        },
        {
            ZONE_ID: "r_4e8a9c12",
            ZONE_NAME: "Room B",
            ZONE_CLIMATE: heads[1],
            ZONE_SENSOR: SENSORS[1],
        },
    ]
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        minor_version=1,
        data=_stored(zones),
        options={CONF_MODE_HYSTERESIS: 0, CONF_IDLE_ACTION: IDLE_ACTION_FAN_ONLY},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    coord = entry.runtime_data
    await _switch(hass, _eid_for(hass, entry, "coordinator_enable"), True)
    await _switch(hass, _eid_for(hass, entry, "secondary_enable"), True)
    await _switch(hass, _eid_for(hass, entry, "r_4e8a9c12_enable"), True)
    await _recompute(hass, entry)
    assert hass.states.get(heads[0]).state == MODE_COOL

    # Room A (index 0, id="secondary") is still running cool toward target; Room B
    # (index 1, id="r_4e8a9c12") calls heat -> finish-first waits for Room A's room_id.
    await _set_temp(hass, SENSORS[0], 72.0)
    await _set_temp(hass, SENSORS[1], 66.0)
    await _recompute(hass, entry)

    assert coord._mode_data is not None
    assert coord._mode_data[FINISH_WAIT_FOR_KEY] == ["secondary"]
    tile_b = hass.states.get(_eid_for(hass, entry, "r_4e8a9c12_thermostat"))
    assert tile_b is not None
    assert tile_b.attributes["waiting_for"] == ["Room A"]
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    # Restore a persisted wait keyed by minted room_id "r_4e8a9c12" (at index 1):
    # Room B (index 1, id="r_4e8a9c12") is cooling toward target while Room A
    # (index 0, id="secondary") calls heat.
    await hass.services.async_call(
        "climate", "set_hvac_mode", {"entity_id": heads[0], "hvac_mode": HVACMode.OFF},
        blocking=True,
    )
    await hass.services.async_call(
        "climate", "set_hvac_mode", {"entity_id": heads[1], "hvac_mode": MODE_COOL},
        blocking=True,
    )
    await _set_temp(hass, SENSORS[0], 66.0)
    await _set_temp(hass, SENSORS[1], 72.0)

    now_wall = dt_util.utcnow().timestamp()
    entry2 = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        minor_version=1,
        data=_stored(zones),
        options={CONF_MODE_HYSTERESIS: 0, CONF_IDLE_ACTION: IDLE_ACTION_FAN_ONLY},
    )
    entry2.add_to_hass(hass)
    store_key = f"{DOMAIN}.{entry2.entry_id}.room_state"
    hass_storage[store_key] = {
        "version": ROOM_STATE_VERSION,
        "minor_version": 1,
        "key": store_key,
        "data": {
            "saved_at": now_wall,
            SECTION_SWITCHES: {
                "coordinator_enable": True,
                "eco_idle": False,
                "heat_lockout": False,
                "cool_lockout": False,
            },
            SECTION_ROOMS: {
                heads[0]: {"target": 70.0, "enable": True},
                heads[1]: {"target": 70.0, "enable": True},
            },
            SECTION_MODE: {
                MODE_KEY: MODE_COOL,
                MODE_AT_KEY: now_wall - 60,
                MODE_BY_VOTES_KEY: False,
                FINISH_WAIT_SINCE_KEY: now_wall - 60,
                FINISH_WAIT_MODE_KEY: MODE_COOL,
                FINISH_WAIT_FOR_KEY: ["r_4e8a9c12"],
            },
        },
    }
    assert await hass.config_entries.async_setup(entry2.entry_id)
    await hass.async_block_till_done()

    coord2 = entry2.runtime_data
    assert coord2._waited_for() == frozenset({"r_4e8a9c12"})
    assert "secondary" not in coord2._waited_for()
    assert "primary" not in coord2._waited_for()
