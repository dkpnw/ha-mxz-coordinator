"""Entry v3.1: each room under a permanent id, by a migration that changes no record.

Up to entry v2.3 a room was its place in the ``zones`` list: the place gave it its
priority and the prefix of its entities' unique_ids (primary, secondary, zone_N), so a
reorder had to move every registry record. From v3.1 the entry stores ``rooms`` under
permanent ids and the priority apart, in ``priority_order``. A migrated room's id is the
prefix its entities already carry, so the migration writes the config entry and nothing
else, and a reorder writes one list.

What an entry should hold after the migration is worked out here from the saved file,
apart from settings.py and room_ids.py. Every head, sensor, room and service is invented.
"""

from __future__ import annotations

import json
import re
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import attr
import pytest
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from custom_components.mxz_coordinator import async_migrate_entry
from custom_components.mxz_coordinator.const import DOMAIN
from custom_components.mxz_coordinator.settings import (
    entry_config,
    one_home,
    one_home_v2,
)
from tests.flow_pages import open_options_page, prefilled, save_options, submit
from tests.ha_test import MockConfigEntry, async_fire_time_changed
from tests.one_home import assert_one_home, room_list, rooms_data, slot_id
from tests.restart import restart
from tests.test_drive import _recompute, _set_temp
from tests.test_one_home_migration import _household, _saved
from tests.test_one_home_migration import _meant as _meant_v2
from tests.test_room_id_decoupling import SENSORS, _register_heads
from tests.test_room_ids import scenario, seed_registry

MIGRATION = Path(__file__).parent / "fixtures" / "migration"
ROOM_STATE_KEY = "mxz_coordinator.{}.room_state"

# The synthetic installs (tests/fixtures/migration/room_ids): name -> (file, entry in it).
CASES: dict[str, tuple[str, int | None]] = {
    "eight_rooms": ("eight_rooms", None),
    "reordered_before": ("reordered_before", None),
    "renamed_disabled_custom": ("renamed_disabled_custom", None),
    "dual_and_opening": ("dual_and_opening", None),
    "cloud": ("cloud_and_generic", 0),
    "generic": ("cloud_and_generic", 1),
}


def _case(name: str, *, reconfigurable: bool = False) -> dict[str, Any]:
    """One saved install. ``reconfigurable``: with an idle action its heads list.

    The saved heads list off, heat and cool only, and Reconfigure refuses heads that
    cannot do the stored idle action; the default one needs a mode they lack.
    """
    file, index = CASES[name]
    saved = scenario(file)
    saved = saved if index is None else saved[index]
    if reconfigurable:
        saved["entry"]["options"]["idle_action"] = "off"
    return saved


def _meant(saved_entry: dict[str, Any]) -> dict[str, Any]:
    """The data a v2.3 entry holds once migrated: its zones under the ids their places gave."""
    data = deepcopy(saved_entry["data"])
    zones = data.pop("zones")
    data["rooms"] = {slot_id(i): {**zone, "id": slot_id(i)} for i, zone in enumerate(zones)}
    data["priority_order"] = [slot_id(i) for i in range(len(zones))]
    return data


def _install(hass: HomeAssistant, hass_storage: dict[str, Any], saved: dict[str, Any]) -> MockConfigEntry:
    """A saved install as Home Assistant holds it before the upgraded release first starts."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    for state in saved["external_entities"]:
        hass.states.async_set(state["entity_id"], state["state"], state["attributes"])
    mxz = [row for row in saved["entities"] if row["platform"] == DOMAIN]
    entry = seed_registry(hass, {**saved, "entities": mxz})
    registry = er.async_get(hass)
    for row in saved["entities"]:
        if row["platform"] != DOMAIN:
            registry.async_get_or_create(row["domain"], row["platform"], row["unique_id"])
    for name, record in saved["stores"].items():
        key = f"mxz_coordinator.{entry.entry_id}.{name}"
        hass_storage[key] = {"version": 1, "minor_version": 1, "key": key, "data": deepcopy(record)}
    return entry


def _registry_events(hass: HomeAssistant) -> list[Any]:
    events: list[Any] = []
    for event in (er.EVENT_ENTITY_REGISTRY_UPDATED, dr.EVENT_DEVICE_REGISTRY_UPDATED):
        hass.bus.async_listen(event, events.append)
    return events


def _records(hass: HomeAssistant, entry: MockConfigEntry) -> dict[str, er.RegistryEntry]:
    """Every registry record of the entry, whole, by entity_id."""
    registry = er.async_get(hass)
    return {
        record.entity_id: record
        for record in er.async_entries_for_config_entry(registry, entry.entry_id)
    }


def _devices(hass: HomeAssistant, entry: MockConfigEntry) -> list[dr.DeviceEntry]:
    return dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)


async def _set_up(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


# --- the migration on each saved install ---------------------------------------------


@pytest.mark.parametrize("name", CASES)
async def test_a_v2_3_install_migrates_with_every_record_as_it_was(
    hass: HomeAssistant, hass_storage: dict[str, Any], name: str
) -> None:
    saved = _case(name)
    entry = _install(hass, hass_storage, saved)
    await hass.async_block_till_done()
    orphans = {
        row["entity_id"] for row in saved["entities"]
        if row["platform"] == DOMAIN and "_reordering_" in row["unique_id"]
    }
    before = _records(hass, entry)
    devices = _devices(hass, entry)
    others = {record.entity_id: record for record in er.async_get(hass).entities.values()
              if record.platform != DOMAIN}
    assert len(others) == sum(row["platform"] != DOMAIN for row in saved["entities"])
    events = _registry_events(hass)

    await _set_up(hass, entry)

    assert entry.state is ConfigEntryState.LOADED
    assert (entry.version, entry.minor_version) == (3, 1)
    assert entry.unique_id == saved["entry"]["unique_id"]
    assert dict(entry.data) == _meant(saved["entry"])
    assert dict(entry.options) == saved["entry"]["options"]
    assert_one_home(entry)
    # Each room is the one its place made it: same id as the prefix on its records, same head.
    zones = saved["entry"]["data"]["zones"]
    assert [(zone.room_id, zone.index, zone.climate_id) for zone in entry.runtime_data.zones] == [
        (slot_id(i), i, zone["climate"]) for i, zone in enumerate(zones)
    ]
    # Only a record no room owned (one an unfinished reorder left parked) goes, as before.
    assert [(e.data["action"], e.data["entity_id"]) for e in events] == [
        ("remove", entity_id) for entity_id in sorted(orphans)
    ]
    after = _records(hass, entry)
    assert after == {eid: record for eid, record in before.items() if eid not in orphans}
    assert _devices(hass, entry) == devices
    assert {eid: er.async_get(hass).async_get(eid) for eid in others} == others
    for entity_id, record in after.items():
        if record.disabled_by is None:
            assert hass.states.get(entity_id) is not None, entity_id



def _eid(hass: HomeAssistant, entry: MockConfigEntry, key: str) -> str:
    """The entity registered under ``<entry id>_<key>``."""
    entity_id = er.async_get(hass).async_get_entity_id(
        *_PLATFORM_OF[key.rsplit("_", 1)[-1]], f"{entry.entry_id}_{key}"
    )
    assert entity_id is not None, key
    return entity_id


# unique_id's last word -> (entity domain, platform).
_PLATFORM_OF = {
    "target": ("number", DOMAIN), "low": ("number", DOMAIN), "high": ("number", DOMAIN),
    "drift": ("number", DOMAIN), "enable": ("switch", DOMAIN), "auto": ("switch", DOMAIN),
    "override": ("switch", DOMAIN), "open": ("binary_sensor", DOMAIN),
    "thermostat": ("climate", DOMAIN), "mode": ("select", DOMAIN), "plan": ("sensor", DOMAIN),
}


def _kept_values(hass: HomeAssistant, entry: MockConfigEntry) -> dict[str, Any]:
    """What dual_and_opening's two rooms were saved with, as the running entry shows it."""
    def state(key: str) -> Any:
        return hass.states.get(_eid(hass, entry, key))

    return {
        "room A range": (state("primary_target_low").state, state("primary_target_high").state),
        "room A drift": (state("primary_drift").state, state("primary_drift").attributes["override"]),
        "room A enable": state("primary_enable").state,
        "room A fan auto": state("primary_fan_auto").state,
        "room A paused by its window": state("primary_paused_open").state,
        "room B target": state("secondary_target").state,
        "room B drift": (state("secondary_drift").state, state("secondary_drift").attributes["override"]),
        "room B enable": state("secondary_enable").state,
        "room B fan auto": state("secondary_fan_auto").state,
        "shared mode": state("shared_mode").state,
        "coordinator": state("coordinator_enable").state,
    }


async def test_saved_room_values_survive_the_migration_a_reload_and_a_restart(
    hass: HomeAssistant, hass_storage: dict[str, Any], freezer: Any
) -> None:
    """Every value the room state store held resumes on the room it was saved for.

    The store's per-room sections are keyed by head and are not rewritten: what this
    checks is that each room, found by its new id, is still handed its own head's record.
    """
    saved = _case("dual_and_opening")
    record = saved["stores"]["room_state"]
    freezer.move_to(dt_util.utc_from_timestamp(record["saved_at"] + 5))
    entry = _install(hass, hass_storage, saved)
    await _set_up(hass, entry)
    assert (entry.version, entry.minor_version) == (3, 1)

    rooms = record["rooms"]
    expected = {
        "room A range": (
            str(float(rooms["climate.head_1"]["target_low"])),
            str(float(rooms["climate.head_1"]["target_high"])),
        ),
        "room A drift": (str(rooms["climate.head_1"]["drift"]), True),
        "room A enable": "on",
        "room A fan auto": "off",  # a manual fan hold
        "room A paused by its window": "on",
        "room B target": str(float(rooms["climate.head_2"]["target"])),
        "room B drift": ("1.0", False),  # no override: the global drift
        "room B enable": "off",
        "room B fan auto": "on",
        "shared mode": record["mode"]["mode"],
        "coordinator": "on",
    }
    assert rooms["climate.head_1"]["enable"] is True and rooms["climate.head_2"]["enable"] is False
    assert record["fan"]["climate.head_1"]["held"] is True
    assert _kept_values(hass, entry) == expected
    coordinator = entry.runtime_data
    assert coordinator.openings.state_of("primary") == "paused"
    assert coordinator.openings.state_of("secondary") is None

    def stored() -> dict[str, Any]:
        freezer.tick(30)
        async_fire_time_changed(hass)
        return deepcopy(hass_storage[ROOM_STATE_KEY.format(entry.entry_id)]["data"])

    await hass.async_block_till_done()
    first = stored()
    # Still keyed by head (no store format change), and the freeze-floor run is still room B's.
    assert set(first["rooms"]) == {"climate.head_1", "climate.head_2"}
    assert first["floor"]["climate.head_2"]["floor_run"]["direction"] == "heat"
    assert first["fan"]["climate.head_1"]["held"] is True
    assert first["openings"]["rooms"]["climate.head_1"]["state"] == "paused"

    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert _kept_values(hass, entry) == expected
    assert entry.runtime_data.openings.state_of("primary") == "paused"

    await restart(hass, entry)
    await hass.async_block_till_done()
    assert _kept_values(hass, entry) == expected
    assert entry.runtime_data.openings.state_of("primary") == "paused"
    last = stored()
    await hass.async_block_till_done()
    assert last["floor"]["climate.head_2"]["floor_run"]["direction"] == "heat"
    assert last["fan"]["climate.head_1"]["held"] is True
    assert last["openings"]["rooms"]["climate.head_1"]["state"] == "paused"


# --- what the migration is, step by step ---------------------------------------------


async def test_a_second_migration_and_a_later_minor_version_change_nothing(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Migrating a v3 entry again writes nothing: no entry update, no registry record, no store."""
    entry = _install(hass, hass_storage, _case("reordered_before"))
    await _set_up(hass, entry)
    before = (deepcopy(dict(entry.data)), deepcopy(dict(entry.options)), entry.unique_id)
    records = _records(hass, entry)
    events = _registry_events(hass)

    for minor in (1, 2):
        hass.config_entries.async_update_entry(entry, minor_version=minor)
        with (
            patch.object(hass.config_entries, "async_update_entry") as entry_update,
            patch.object(Store, "async_delay_save") as store_write,
            patch.object(Store, "async_save") as store_write_now,
        ):
            assert await async_migrate_entry(hass, entry) is True
        assert not entry_update.called
        assert not store_write.called and not store_write_now.called
        assert (entry.version, entry.minor_version) == (3, minor)
        assert (dict(entry.data), dict(entry.options), entry.unique_id) == before
    await hass.async_block_till_done()
    assert events == []
    assert _records(hass, entry) == records


async def test_a_later_major_version_is_refused_and_left_as_it_is(hass: HomeAssistant) -> None:
    data = {"rooms": {"r_0a1b2c3d": {"id": "r_0a1b2c3d", "climate": "climate.head_1"}},
            "priority_order": ["r_0a1b2c3d"], "from_the_future": True}
    entry = MockConfigEntry(domain=DOMAIN, data=deepcopy(data), options={"x": 1}, version=4)
    entry.add_to_hass(hass)
    assert await async_migrate_entry(hass, entry) is False
    assert (entry.version, entry.minor_version) == (4, 1)
    assert dict(entry.data) == data and dict(entry.options) == {"x": 1}
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.MIGRATION_ERROR
    assert dict(entry.data) == data and dict(entry.options) == {"x": 1}
    assert er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id) == []


# --- the two layouts, read as one ----------------------------------------------------

ZONE_A = {"name": "Room A", "climate": "climate.head_1", "sensor": "sensor.room_a_temp"}
ZONE_B = {"name": "Room B", "climate": "climate.head_2", "sensor": "sensor.room_b_temp",
          "floor_low": 50}
ZONE_C = {"name": "Room C", "climate": "climate.head_3", "sensor": "sensor.room_c_temp"}


def test_a_zones_list_reads_as_rooms_under_the_ids_their_places_gave() -> None:
    data, options = one_home({"zones": [ZONE_A, ZONE_B, ZONE_C], "notify_service": None},
                             {"finish_wait": 30})
    assert data == {
        "rooms": {
            "primary": {**ZONE_A, "id": "primary"},
            "secondary": {**ZONE_B, "id": "secondary"},
            "zone_3": {**ZONE_C, "id": "zone_3"},
        },
        "priority_order": ["primary", "secondary", "zone_3"],
        "notify_service": None,
    }
    assert options == {"finish_wait": 30}
    assert one_home(data, options) == (data, options)


def test_stored_rooms_are_kept_and_an_older_zones_list_beside_them_is_dropped() -> None:
    """Rooms an entry stores are the rooms; a zones list left in either store never shadows them."""
    stored = {
        "rooms": {"r_0a1b2c3d": {**ZONE_B, "id": "r_0a1b2c3d"}, "primary": {**ZONE_A, "id": "primary"}},
        "priority_order": ["r_0a1b2c3d", "primary"],
        "retired_room_ids": ["secondary"],
        "saved_temp_unit": "°F",
    }
    for stale in ({"data": [ZONE_C]}, {"options": [ZONE_C]}):
        data, options = one_home(
            {**stored, **({"zones": stale["data"]} if "data" in stale else {})},
            {"finish_wait": 30, **({"zones": stale["options"]} if "options" in stale else {})},
        )
        assert data == stored
        assert options == {"finish_wait": 30}


def test_the_outer_key_is_a_rooms_id_and_missing_parts_are_filled_in() -> None:
    data, _ = one_home(
        {"rooms": {"primary": {**ZONE_A, "id": "zone_9"}, "r_0a1b2c3d": dict(ZONE_B)},
         "retired_room_ids": []},
        {},
    )
    assert data == {
        "rooms": {"primary": {**ZONE_A, "id": "primary"}, "r_0a1b2c3d": {**ZONE_B, "id": "r_0a1b2c3d"}},
        "priority_order": ["primary", "r_0a1b2c3d"],
    }


def test_rooms_in_options_win_and_go_home_to_data() -> None:
    """Options win over data, as every release has read the two stores."""
    newer = rooms_data([ZONE_B, ZONE_A], ["secondary", "primary"])
    data, options = one_home(rooms_data([ZONE_A, ZONE_B]), {**newer, "finish_wait": 30})
    assert data == newer
    assert options == {"finish_wait": 30}


def test_a_v1_flat_entry_reads_as_rooms_and_its_flat_keys_go() -> None:
    flat = {
        "primary_climate": "climate.head_1", "primary_sensor": "sensor.room_a_temp",
        "secondary_climate": "climate.head_2", "secondary_sensor": "sensor.room_b_temp",
        "primary_vane_vertical": "select.head_1_vane_v",
    }
    data, options = one_home(flat, {})
    assert options == {}
    assert data == {
        "rooms": {
            "primary": {"id": "primary", "name": "Primary", "climate": "climate.head_1",
                        "sensor": "sensor.room_a_temp", "vane_vertical": "select.head_1_vane_v",
                        "vane_horizontal": None, "stage_sensor": None},
            "secondary": {"id": "secondary", "name": "Secondary", "climate": "climate.head_2",
                          "sensor": "sensor.room_b_temp", "vane_vertical": None,
                          "vane_horizontal": None, "stage_sensor": None},
        },
        "priority_order": ["primary", "secondary"],
    }


@pytest.mark.parametrize(("stored", "meant"), [
    ({}, {}),
    ({"zones": []}, {"rooms": {}, "priority_order": []}),
    ({"zones": None}, {}),
    ({"zones": [ZONE_A, "not a room", ZONE_C]}, {
        "rooms": {"primary": {**ZONE_A, "id": "primary"}, "secondary": "not a room",
                  "zone_3": {**ZONE_C, "id": "zone_3"}},
        "priority_order": ["primary", "secondary", "zone_3"],
    }),
])
def test_no_rooms_empty_rooms_and_a_value_that_is_no_room(stored: dict[str, Any], meant: dict[str, Any]) -> None:
    """A value that is no room keeps its place, so the rooms after it keep their ids."""
    assert one_home(stored, {}) == (meant, {})


def test_the_v2_3_step_is_kept_as_it_ran_and_leaves_stored_rooms_alone() -> None:
    """one_home_v2 is entry v2.3's layout: a zones list in data. Rooms a newer save left pass through."""
    assert one_home_v2({"zones": [ZONE_A, ZONE_B], "finish_wait": 30}, {}) == (
        {"zones": [ZONE_A, ZONE_B]}, {"finish_wait": 30},
    )
    newer = {**rooms_data([ZONE_B, ZONE_A], ["secondary", "primary"]), "retired_room_ids": ["zone_3"]}
    assert one_home_v2({**newer, "finish_wait": 30}, {}) == (newer, {"finish_wait": 30})


def test_the_accessor_reads_either_layout_in_the_new_one() -> None:
    entry = SimpleNamespace(data={"zones": [ZONE_A, ZONE_B]}, options={"finish_wait": 30})
    assert entry_config(entry) == {**rooms_data([ZONE_A, ZONE_B]), "finish_wait": 30}


# --- Reconfigure after the migration --------------------------------------------------


async def _reconfigure(
    hass: HomeAssistant, entry: MockConfigEntry, heads: list[str], sensors: list[str],
    notify: str | None = None,
) -> None:
    """Drive the real Reconfigure flow to its save, then let any reload land."""
    flow = hass.config_entries.flow
    result = await flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
    )
    answer: dict[str, Any] = {"heads": list(heads)}
    if notify is not None:
        answer["notify_service"] = notify
    result = await flow.async_configure(result["flow_id"], answer)
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "reconfigure_rooms", result
    result = await flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "reconfigure_sensors", result
    result = await flow.async_configure(
        result["flow_id"], {f"sensor_{i + 1}": sensor for i, sensor in enumerate(sensors)}
    )
    assert result["type"] is FlowResultType.MENU and result["step_id"] == "reconfigure_review", result
    result = await flow.async_configure(result["flow_id"], {"next_step_id": "reconfigure_finish"})
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "reconfigure_successful", result
    await hass.async_block_till_done()


def _room_values(hass: HomeAssistant, entry: MockConfigEntry) -> dict[str, dict[str, Any]]:
    """Each room's settings as its own entities show them: {room id: {entity_id: value}}.

    A room's entities are the records whose unique_id carries its id, read from the
    registry and not from the running coordinator.
    """
    out: dict[str, dict[str, Any]] = {}
    for rid in entry.data["rooms"]:
        prefix = f"{entry.entry_id}_{rid}_"
        out[rid] = {}
        for entity_id, record in _records(hass, entry).items():
            if not record.unique_id.startswith(prefix) or record.disabled_by is not None:
                continue
            if record.domain not in ("number", "switch", "binary_sensor"):
                continue
            state = hass.states.get(entity_id)
            out[rid][entity_id] = (state.state, state.attributes.get("override"))
        assert out[rid], rid
    return out


@pytest.mark.parametrize(("name", "order"), [
    ("dual_and_opening", [1, 0]),          # a swap
    ("reordered_before", [1, 2, 0]),       # a three-room cycle
    ("eight_rooms", [7, 6, 5, 4, 3, 2, 1, 0]),  # every room moves
])
async def test_a_reorder_writes_the_priority_order_and_no_registry_record(
    hass: HomeAssistant, hass_storage: dict[str, Any], freezer: Any, name: str, order: list[int]
) -> None:
    saved = _case(name, reconfigurable=True)
    if "room_state" in saved["stores"]:
        freezer.move_to(dt_util.utc_from_timestamp(saved["stores"]["room_state"]["saved_at"] + 5))
    entry = _install(hass, hass_storage, saved)
    await _set_up(hass, entry)
    zones = saved["entry"]["data"]["zones"]
    ids = [slot_id(i) for i in range(len(zones))]
    # No two rooms alike: a setting that changed rooms would show.
    for index, rid in enumerate(ids):
        if not zones[index].get("dual_setpoint"):
            await hass.services.async_call(
                "number", "set_value",
                {"entity_id": _eid(hass, entry, f"{rid}_target"), "value": 62 + index}, blocking=True,
            )
        if index % 2:
            await hass.services.async_call(
                "number", "set_value",
                {"entity_id": _eid(hass, entry, f"{rid}_drift"), "value": 1.5 + index / 2}, blocking=True,
            )
        hass.states.async_set(zones[index]["sensor"], str(60 + index), {"unit_of_measurement": "°F"})
    if "room_state" not in saved["stores"]:
        # The room about to take first place is the one room that calls for heat.
        for key in ("coordinator_enable", f"{ids[order[0]]}_enable"):
            await hass.services.async_call(
                "switch", "turn_on", {"entity_id": _eid(hass, entry, key)}, blocking=True
            )
    await _recompute(hass, entry)
    plan = hass.states.get(_eid(hass, entry, "plan")).attributes
    demand = {room["name"]: room["demand"] for room in plan["zones"]}
    assert demand[zones[order[0]]["name"]] != demand[zones[0]["name"]], demand
    assert plan["primary_demand"] == demand[zones[0]["name"]]
    values = _room_values(hass, entry)
    assert len({json.dumps(room, sort_keys=True) for room in (
        {eid.split(".")[0] + str(n): v for n, (eid, v) in enumerate(sorted(room.items()))}
        for room in values.values()
    )}) == len(zones)
    rooms = deepcopy(dict(entry.data["rooms"]))
    rest = {k: deepcopy(v) for k, v in entry.data.items() if k not in ("rooms", "priority_order")}
    options = deepcopy(dict(entry.options))
    records, devices = _records(hass, entry), _devices(hass, entry)
    events = _registry_events(hass)

    moved = [zones[i] for i in order]
    await _reconfigure(
        hass, entry, [zone["climate"] for zone in moved], [zone["sensor"] for zone in moved]
    )

    assert events == []
    assert _records(hass, entry) == records
    assert _devices(hass, entry) == devices
    # The save wrote the order, the alert service the form always writes, and nothing else.
    assert entry.data["priority_order"] == [ids[i] for i in order]
    assert entry.data["rooms"] == rooms
    assert {k: v for k, v in entry.data.items() if k not in ("rooms", "priority_order")} == {
        **rest, "notify_service": None,
    }
    assert dict(entry.options) == options
    assert entry.unique_id == "|".join(zone["climate"] for zone in moved)
    assert [(zone.room_id, zone.index, zone.climate_id) for zone in entry.runtime_data.zones] == [
        (ids[i], rank, zones[i]["climate"]) for rank, i in enumerate(order)
    ]
    # Every room still shows its own settings, on its own entities.
    assert _room_values(hass, entry) == values
    await _recompute(hass, entry)
    # The plan sensor's public attributes follow the new priority order.
    plan = hass.states.get(_eid(hass, entry, "plan")).attributes
    assert [room["name"] for room in plan["zones"]] == [zone["name"] for zone in moved]
    assert [room["temp"] for room in plan["zones"]] == [60 + i for i in order]
    assert {room["name"]: room["demand"] for room in plan["zones"]} == demand
    assert plan["primary_demand"] == demand[moved[0]["name"]]
    assert plan["secondary_demand"] == demand[moved[1]["name"]]


@pytest.mark.parametrize("notify", [None, "notify.phone"])
@pytest.mark.parametrize("retired", [[], ["zone_4", "r_0a1b2c3d"]])
async def test_reconfigure_submitted_unchanged_writes_nothing_and_reloads_nothing(
    hass: HomeAssistant, hass_storage: dict[str, Any], notify: str | None, retired: list[str]
) -> None:
    saved = _case("reordered_before", reconfigurable=True)
    saved["entry"]["data"]["notify_service"] = notify
    hass.services.async_register("notify", "phone", lambda call: None)
    entry = _install(hass, hass_storage, saved)
    await _set_up(hass, entry)
    if retired:
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, "retired_room_ids": retired}
        )
        await hass.async_block_till_done()
    assert entry.data["notify_service"] == notify
    assert entry.data.get("retired_room_ids", []) == retired
    before = (deepcopy(dict(entry.data)), deepcopy(dict(entry.options)), entry.unique_id)
    coordinator = entry.runtime_data
    records = _records(hass, entry)
    events = _registry_events(hass)
    zones = saved["entry"]["data"]["zones"]

    with patch.object(
        hass.config_entries, "async_reload", wraps=hass.config_entries.async_reload
    ) as reload:
        await _reconfigure(
            hass, entry, [zone["climate"] for zone in zones], [zone["sensor"] for zone in zones],
            notify=notify,
        )

    assert (dict(entry.data), dict(entry.options), entry.unique_id) == before
    assert not reload.called
    assert entry.runtime_data is coordinator
    assert events == []
    assert _records(hass, entry) == records


async def test_a_removed_rooms_id_is_retired_and_a_new_room_gets_one_never_used(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    saved = _case("reordered_before", reconfigurable=True)
    entry = _install(hass, hass_storage, saved)
    await _set_up(hass, entry)
    first, second, third = saved["entry"]["data"]["zones"]
    gone = {eid for eid, record in _records(hass, entry).items()
            if record.unique_id.startswith(f"{entry.entry_id}_primary_")}
    assert len(gone) == 6
    survivors = {eid: record for eid, record in _records(hass, entry).items() if eid not in gone}
    events = _registry_events(hass)

    # The top-priority room goes: the two below move up, under the ids they had.
    await _reconfigure(
        hass, entry, [second["climate"], third["climate"]], [second["sensor"], third["sensor"]]
    )

    assert entry.data["priority_order"] == ["secondary", "zone_3"]
    assert set(entry.data["rooms"]) == {"secondary", "zone_3"}
    assert entry.data["retired_room_ids"] == ["primary"]
    assert sorted((e.data["action"], e.data["entity_id"]) for e in events) == sorted(
        ("remove", entity_id) for entity_id in gone
    )
    assert _records(hass, entry) == survivors
    assert [(z.room_id, z.index, z.climate_id) for z in entry.runtime_data.zones] == [
        ("secondary", 0, second["climate"]), ("zone_3", 1, third["climate"]),
    ]

    # The same head comes back as a new room: a fresh id, never the retired one.
    events.clear()
    await _reconfigure(
        hass, entry,
        [first["climate"], second["climate"], third["climate"]],
        [first["sensor"], second["sensor"], third["sensor"]],
    )

    new_id = entry.data["priority_order"][0]
    assert re.fullmatch(r"r_[0-9a-f]{8}", new_id), new_id
    assert entry.data["priority_order"] == [new_id, "secondary", "zone_3"]
    assert set(entry.data["rooms"]) == {new_id, "secondary", "zone_3"}
    assert entry.data["rooms"][new_id]["id"] == new_id
    assert entry.data["rooms"][new_id]["climate"] == first["climate"]
    assert entry.data["retired_room_ids"] == ["primary"]
    created = {e.data["entity_id"] for e in events}
    assert {e.data["action"] for e in events} == {"create"}
    now = _records(hass, entry)
    assert {eid: record for eid, record in now.items() if eid not in created} == survivors
    assert {now[eid].unique_id.rsplit("_", 1)[0].removesuffix("_drift_follow").removesuffix("_fan")
            for eid in created} == {f"{entry.entry_id}_{new_id}"}
    assert len(created) == 6
    # A room beyond the first two shows the plain icon, whatever its place.
    assert now[_eid(hass, entry, f"{new_id}_enable")].original_icon == "mdi:home-thermometer-outline"


async def test_a_minted_id_skips_retired_ids_and_ids_left_in_the_registry(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    saved = _case("dual_and_opening", reconfigurable=True)
    extra = {"climate": "climate.head_9", "sensor": "sensor.room_a_temp"}
    hass.states.async_set(extra["climate"], "off", saved["external_entities"][0]["attributes"])
    entry = _install(hass, hass_storage, saved)
    await _set_up(hass, entry)
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, "retired_room_ids": ["r_00000001"]}
    )
    # A record a removed room left behind under an id the entry no longer lists anywhere.
    er.async_get(hass).async_get_or_create(
        "number", DOMAIN, f"{entry.entry_id}_r_00000002_target", config_entry=entry,
    )
    await hass.async_block_till_done()
    first, second = saved["entry"]["data"]["zones"]
    drawn = iter(["00000001", "00000002", "00000003", "00000004"])

    with patch(
        "custom_components.mxz_coordinator.room_ids.secrets.token_hex", lambda size: next(drawn)
    ):
        await _reconfigure(
            hass, entry,
            [first["climate"], second["climate"], extra["climate"]],
            [first["sensor"], second["sensor"], extra["sensor"]],
        )

    assert entry.data["priority_order"] == ["primary", "secondary", "r_00000003"]
    assert entry.data["retired_room_ids"] == ["r_00000001"]


# --- an entry saved before it was ever migrated -----------------------------------------


async def test_a_disabled_v2_3_entry_saved_from_both_flows_keeps_its_rooms_when_enabled(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """Configure and Reconfigure can save an entry Home Assistant has not migrated yet.

    The save writes the rooms in the new layout while the version stays where it was.
    The migration that runs when the entry is enabled must keep those rooms, and the
    order a Reconfigure gave them, and find every registry record where it was.
    """
    saved = _case("reordered_before", reconfigurable=True)
    saved["entry"]["disabled_by"] = config_entries.ConfigEntryDisabler.USER
    entry = _install(hass, hass_storage, saved)
    await hass.async_block_till_done()
    zones = saved["entry"]["data"]["zones"]
    records, devices = _records(hass, entry), _devices(hass, entry)
    events = _registry_events(hass)
    rooms = {
        "primary": {**zones[0], "id": "primary"},
        "secondary": {**zones[1], "id": "secondary", "floor_low": 52.0},
        "zone_3": {**zones[2], "id": "zone_3"},
    }
    written = {
        "rooms": rooms,
        "priority_order": ["secondary", "zone_3", "primary"],
        "saved_temp_unit": "°F",
        "notify_service": None,
    }
    # The Comfort page stores the fields it shows, the untouched ones at their defaults.
    options = {
        **saved["entry"]["options"],
        "finish_wait": 45.0,
        "accept_head_changes": True,
        "demand_threshold": 3.0,
        "engage_deadband": 1.0,
        "mode_hysteresis": 600.0,
        "resting_mode_bias": "last",
    }
    assert saved["entry"]["options"] == {"idle_action": "off"}

    if await _configure_refuses_a_disabled_entry(hass, entry):
        hass.config_entries.async_update_entry(
            entry, data=deepcopy(written), options=deepcopy(options)
        )
    else:
        result = await save_options(hass, entry, {"finish_wait": 45})
        assert result["type"] is FlowResultType.CREATE_ENTRY, result
        page = await open_options_page(hass, entry, "room_2")
        result = await submit(
            hass.config_entries.options, page, {**prefilled(page), "floor_low": 52}
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY, result
        moved = [zones[1], zones[2], zones[0]]
        await _reconfigure(
            hass, entry, [zone["climate"] for zone in moved], [zone["sensor"] for zone in moved]
        )

    assert entry.state is ConfigEntryState.NOT_LOADED
    assert (entry.version, entry.minor_version) == (2, 3)
    assert dict(entry.data) == written
    assert dict(entry.options) == options

    await hass.config_entries.async_set_disabled_by(entry.entry_id, None)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert (entry.version, entry.minor_version) == (3, 1)
    assert dict(entry.data) == written
    assert dict(entry.options) == options
    assert [(z.room_id, z.index, z.climate_id, z.floor_low) for z in entry.runtime_data.zones] == [
        ("secondary", 0, zones[1]["climate"], 52.0),
        ("zone_3", 1, zones[2]["climate"], None),
        ("primary", 2, zones[0]["climate"], None),
    ]
    # Enabling an entry is Home Assistant's own registry write: where it set the disabled
    # flag on the device and its entities it lifts it (HA 2026.2.3 fires no event here).
    # No other registry event may fire, and nothing else about any record may differ.
    assert {(e.data["action"], *e.data["changes"]) for e in events} <= {("update", "disabled_by")}
    assert _but_for_the_disabled_flag(_records(hass, entry)) == _but_for_the_disabled_flag(records)
    assert _but_for_the_disabled_flag(
        {device.id: device for device in _devices(hass, entry)}
    ) == _but_for_the_disabled_flag({device.id: device for device in devices})


async def _configure_refuses_a_disabled_entry(hass: HomeAssistant, entry: MockConfigEntry) -> bool:
    """Whether this Home Assistant refuses to open Configure on a disabled entry.

    Up to 2026.11 it opens the flow, so a disabled entry can be saved by a release that
    has not migrated it. Home Assistant 2027.1 aborts first, with its own
    ``entry_disabled``. An entry saved that way under an older Home Assistant still
    reaches this migration, so where the flow is refused the test stores what the flow
    writes, which the same test holds the flow to wherever it does open.
    """
    result = await hass.config_entries.options.async_init(entry.entry_id)
    if result["type"] is FlowResultType.MENU:
        hass.config_entries.options.async_abort(result["flow_id"])
        return False
    assert (result["type"], result["reason"], result.get("translation_domain")) == (
        FlowResultType.ABORT, "entry_disabled", "homeassistant",
    ), result
    return True


def _but_for_the_disabled_flag(records: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Every public field of each registry record but its disabled flag and edit time."""
    return {
        key: {
            field.name: getattr(record, field.name)
            for field in attr.fields(type(record))
            if field.name not in ("disabled_by", "modified_at") and not field.name.startswith("_")
        }
        for key, record in records.items()
    }


async def test_a_disabled_v1_entry_saved_from_configure_keeps_its_rooms_when_enabled(
    hass: HomeAssistant,
) -> None:
    """The oldest layout: flat keys, saved by 2.20.0, then saved again before any migration."""
    saved = _saved("saved_by_2_20_0")
    _household(hass, saved)
    entry = MockConfigEntry(
        domain=DOMAIN, title=saved["title"], unique_id=saved["unique_id"],
        version=saved["version"], minor_version=saved["minor_version"],
        data=deepcopy(saved["data"]), options=deepcopy(saved["options"]),
        disabled_by=config_entries.ConfigEntryDisabler.USER,
    )
    entry.add_to_hass(hass)
    assert entry.version == 1
    was = _meant_v2(saved)
    # A room page stores no key for wiring its room does not have; the other room is not touched.
    edited = {key: value for key, value in was["zones"][1].items() if value is not None}
    rooms = {
        "primary": {**was["zones"][0], "id": "primary"},
        "secondary": {**edited, "id": "secondary", "floor_low": 52.0},
    }
    # The save leaves each key in its home. The idle action is not among them: the entry
    # never stored one, and the v2.2 step has not run yet.
    written = (
        {"rooms": rooms, "priority_order": ["primary", "secondary"],
         "notify_service": was["notify_service"]},
        {key: value for key, value in was.items()
         if key not in ("zones", "notify_service", "idle_action")},
    )

    if await _configure_refuses_a_disabled_entry(hass, entry):
        hass.config_entries.async_update_entry(
            entry, data=deepcopy(written[0]), options=deepcopy(written[1])
        )
    else:
        page = await open_options_page(hass, entry, "room_2")
        result = await submit(
            hass.config_entries.options, page, {**prefilled(page), "floor_low": 52}
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY, result

    assert entry.version == 1
    assert (dict(entry.data), dict(entry.options)) == written
    assert "idle_action" not in written[1] and "primary_climate" not in written[1]

    await hass.config_entries.async_set_disabled_by(entry.entry_id, None)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert (entry.version, entry.minor_version) == (3, 1)
    assert entry.data["rooms"] == rooms
    assert entry.data["priority_order"] == ["primary", "secondary"]
    assert_one_home(entry)
    # Every setting still means what 3.22.0 ran it as (the v2.2 step's idle action included).
    settings = {k: v for k, v in was.items() if k != "zones"}
    assert {k: v for k, v in entry_config(entry).items() if k not in ("rooms", "priority_order")} == settings
    assert [z.room_id for z in entry.runtime_data.zones] == ["primary", "secondary"]
    assert room_list(entry) == [was["zones"][0], {**edited, "floor_low": 52.0}]


# --- the one stored value that was keyed by a room's place ------------------------------


async def test_a_finish_wait_stays_on_its_room_through_a_reorder(hass: HomeAssistant) -> None:
    """The rooms a mode change waits for are stored by room id (``mode.finish_wait_for``).

    Up to v2.3 that id was the room's place, so a reorder while a wait was on left the
    stored wait naming whichever room took the place. Room A is cooling and Room B waits
    for it; moving Room B to the top must leave Room B waiting for Room A.
    """
    hass.config.units = US_CUSTOMARY_SYSTEM
    heads = await _register_heads(hass, count=2)
    sensors = list(SENSORS[:2])
    await _set_temp(hass, sensors[0], 76.0)
    await _set_temp(hass, sensors[1], 70.0)
    entry = MockConfigEntry(
        domain=DOMAIN, version=2, minor_version=3, unique_id="|".join(heads),
        data={"zones": [
            {"name": "Room A", "climate": heads[0], "sensor": sensors[0]},
            {"name": "Room B", "climate": heads[1], "sensor": sensors[1]},
        ]},
        options={"mode_hysteresis": 0, "idle_action": "fan_only"},
    )
    entry.add_to_hass(hass)
    await _set_up(hass, entry)
    assert (entry.version, entry.minor_version) == (3, 1)
    for key in ("coordinator_enable", "primary_enable", "secondary_enable"):
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": _eid(hass, entry, key)}, blocking=True
        )
    await _recompute(hass, entry)
    assert hass.states.get(heads[0]).state == "cool"
    # Room A is still on its way down; Room B now wants heat, and waits for Room A to finish.
    await _set_temp(hass, sensors[0], 72.0)
    await _set_temp(hass, sensors[1], 66.0)
    await _recompute(hass, entry)
    assert entry.runtime_data._waited_for() == frozenset({"primary"})
    room_b = _eid(hass, entry, "secondary_thermostat")
    assert hass.states.get(room_b).attributes["waiting_for"] == ["Room A"]

    await _reconfigure(hass, entry, heads[::-1], sensors[::-1])

    coordinator = entry.runtime_data
    assert [(z.room_id, z.name) for z in coordinator.zones] == [
        ("secondary", "Room B"), ("primary", "Room A"),
    ]
    assert coordinator._waited_for() == frozenset({"primary"})
    await _recompute(hass, entry)
    assert coordinator._waited_for() == frozenset({"primary"})
    assert hass.states.get(room_b).attributes["waiting_for"] == ["Room A"]
    assert hass.states.get(heads[0]).state == "cool"
