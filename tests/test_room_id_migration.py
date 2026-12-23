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
from homeassistant import bootstrap, config_entries, loader
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import label_registry as lr
from homeassistant.helpers.json import json_dumps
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
from tests.clocks import pass_time, time_approx
from tests.flow_pages import (
    PAGE_FIELDS,
    open_options_page,
    prefilled,
    save_options,
    submit,
)
from tests.ha_test import (
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_load_restore_state_from_storage,
    common,
)
from tests.one_home import assert_one_home, room_list, rooms_data, slot_id
from tests.restart import restart
from tests.test_drive import _recompute, _set_temp
from tests.test_one_home_migration import SAVED, _household, _saved
from tests.test_one_home_migration import _entry as _saved_entry
from tests.test_one_home_migration import _meant as _meant_v2
from tests.test_room_id_decoupling import SENSORS, _register_heads
from tests.test_room_ids import scenario, seed_registry

MIGRATION = Path(__file__).parent / "fixtures" / "migration"
ROOM_STATE_KEY = "mxz_coordinator.{}.room_state"
RESTORE_KEY = "core.restore_state"

# The saved installs (tests/fixtures/migration/room_ids): name -> (file, entry in it).
# The first five files were written by hand. The last is the sanitizer's output for the
# .storage Home Assistant 2026.11.2 wrote for a four-room install that the real 3.23.0
# saved and reordered (tests/test_room_ids.py holds the file to that).
CASES: dict[str, tuple[str, int | None]] = {
    "eight_rooms": ("eight_rooms", None),
    "reordered_before": ("reordered_before", None),
    "renamed_disabled_custom": ("renamed_disabled_custom", None),
    "dual_and_opening": ("dual_and_opening", None),
    "cloud": ("cloud_and_generic", 0),
    "generic": ("cloud_and_generic", 1),
    "sanitized_install": ("sanitized_install", None),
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


def _heads_and_sensors(hass: HomeAssistant, saved: dict[str, Any]) -> None:
    """The unit system a saved install ran with, and its heads and sensors as it names them."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    for state in saved["external_entities"]:
        hass.states.async_set(state["entity_id"], state["state"], state["attributes"])


def _install(hass: HomeAssistant, hass_storage: dict[str, Any], saved: dict[str, Any]) -> MockConfigEntry:
    """A saved install as Home Assistant holds it before the upgraded release first starts.

    Restore data the install saved goes to storage under Home Assistant's own key, each
    record under the registry id its entity has here. A test that starts on it reads it in
    with ``async_mock_load_restore_state_from_storage``.
    """
    _heads_and_sensors(hass, saved)
    mxz = [row for row in saved["entities"] if row["platform"] == DOMAIN]
    entry = seed_registry(hass, {**saved, "entities": mxz})
    registry = er.async_get(hass)
    for row in saved["entities"]:
        if row["platform"] != DOMAIN:
            registry.async_get_or_create(row["domain"], row["platform"], row["unique_id"])
    for name, record in saved["stores"].items():
        key = name if name == RESTORE_KEY else f"mxz_coordinator.{entry.entry_id}.{name}"
        if name == RESTORE_KEY:
            record = [
                {**item, "entity_registry_id": registry.async_get(item["state"]["entity_id"]).id}
                for item in record
            ]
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
    await async_mock_load_restore_state_from_storage(hass)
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
    "idle": ("switch", DOMAIN), "lockout": ("switch", DOMAIN),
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
    """The values this install's store held resume on the room they were saved for: a paused
    dual-setpoint room with a manual fan hold, and a disabled room on a freeze-floor run.

    The store's per-room sections are keyed by head and are not rewritten: what this
    checks is that each room, found by its new id, is still handed its own head's record.

    The store also holds a finish wait and Room B's hands-off release, and this install keeps
    neither, on entry v2.3 as on v3.1. No room calls for the other mode against a run, so the
    first decision ends the wait; and Room B's freeze-floor run is MXZ's own, after which the
    room parks again. The next test follows those two values from a store whose install
    keeps them.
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
    # The two values this install ends (the docstring says why).
    assert record["mode"]["finish_wait_for"] == ["primary"]
    assert not [key for key in first["mode"] if key.startswith("finish_wait")]
    assert coordinator._waited_for() == frozenset()
    assert rooms["climate.head_2"]["hands_off_released"] is True
    assert first["rooms"]["climate.head_2"]["hands_off_released"] is False
    assert coordinator.hands_off_phase(coordinator.zones[1]) == "floor"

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


# --- the install Home Assistant saved ---------------------------------------------------
#
# sanitized_install is not written by hand: every registry record, the config entry, the
# stores and the restore data are what Home Assistant 2026.11.2 serialized for an install
# the real 3.23.0 saved, with each name replaced by the sanitizer. 3.23.0 had reordered
# its rooms. The sanitizer names each room for the place it had at the save, so a room's
# entity ids and unique_ids agree here, and the reorder is left in previous_unique_id
# (tests/test_room_ids.py holds the fixture to that). reordered_before is the install
# whose entity ids name one room and whose unique_ids another place.


def _shown(hass: HomeAssistant, entry: MockConfigEntry, key: str) -> Any:
    return hass.states.get(_eid(hass, entry, key))


def _stored_for_each_room(saved: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """What the saved room state store holds for each room's head, as its entities show it.

    Read from the fixture alone: room ``i`` of the saved zones list, its head's records in
    the store, under the id its place gave it.
    """
    record = saved["stores"]["room_state"]
    out: dict[str, dict[str, Any]] = {}
    for index, zone in enumerate(saved["entry"]["data"]["zones"]):
        head = zone["climate"]
        kept = record["rooms"][head]
        room: dict[str, Any] = {
            "enable": "on" if kept["enable"] else "off",
            "fan_auto": "off" if record["fan"][head]["held"] else "on",
            "drift override": kept["drift"],
        }
        if zone.get("dual_setpoint"):
            room["target_low"], room["target_high"] = (
                str(float(kept["target_low"])), str(float(kept["target_high"]))
            )
        else:
            room["target"] = str(float(kept["target"]))
        if zone.get("opening_pause_enable"):
            paused = record["openings"]["rooms"].get(head, {}).get("state") == "paused"
            room["paused_open"] = "on" if paused else "off"
        out[slot_id(index)] = room
    return out


def _shown_for_each_room(
    hass: HomeAssistant, entry: MockConfigEntry, meant: dict[str, dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    """The same values as each room's own entities show them, found by the room's id."""
    out: dict[str, dict[str, Any]] = {}
    for rid, room in meant.items():
        drift = _shown(hass, entry, f"{rid}_drift")
        out[rid] = {
            key: _shown(hass, entry, f"{rid}_{key}").state for key in room if key != "drift override"
        }
        out[rid]["drift override"] = float(drift.state) if drift.attributes["override"] else None
    return out


async def test_each_room_of_the_sanitized_install_resumes_what_was_saved_for_its_head(
    hass: HomeAssistant, hass_storage: dict[str, Any], freezer: Any
) -> None:
    """After the migration, a reload and a restart, no room has another room's values.

    The four rooms were saved with different values: Room A holds its fan, Room B has
    the range and the door pause, Room C a drift of its own, and Room D is switched off.
    Each must come back with what the store holds for its head, so a migration that
    gave one room another's id would show.
    """
    saved = _case("sanitized_install")
    record = saved["stores"]["room_state"]
    freezer.move_to(dt_util.utc_from_timestamp(record["saved_at"] + 5))
    entry = _install(hass, hass_storage, saved)
    await async_mock_load_restore_state_from_storage(hass)
    meant = _stored_for_each_room(saved)
    # The fixture is worth the check: four rooms, no two with the same saved values.
    assert len({json.dumps(room, sort_keys=True) for room in meant.values()}) == len(meant) == 4
    assert {"on", "off"} == {room["enable"] for room in meant.values()}
    assert [room["fan_auto"] for room in meant.values()].count("off") == 1
    assert [room.get("paused_open") for room in meant.values()].count("on") == 1
    assert sum("target_low" in room for room in meant.values()) == 1
    assert sum(room["drift override"] is not None for room in meant.values()) == 1

    await _set_up(hass, entry)

    assert (entry.version, entry.minor_version) == (3, 1)
    assert _shown_for_each_room(hass, entry, meant) == meant
    assert _shown(hass, entry, "shared_mode").state == record["mode"]["mode"]
    assert {key: _shown(hass, entry, key).state for key in record["switches"]} == {
        key: "on" if on else "off" for key, on in record["switches"].items()
    }
    # Each room's thermostat is the record named for that room, on that room's head.
    for zone in entry.runtime_data.zones:
        thermostat = _eid(hass, entry, f"{zone.room_id}_thermostat")
        letter = zone.name.removeprefix("Room ").lower()
        assert thermostat == f"climate.mxz_coordinator_room_{letter}_thermostat"
        assert zone.climate_id == f"climate.head_{ord(letter) - ord('a') + 1}"

    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert _shown_for_each_room(hass, entry, meant) == meant

    await restart(hass, entry)
    await hass.async_block_till_done()
    assert _shown_for_each_room(hass, entry, meant) == meant


def _to_storage(hass: HomeAssistant, hass_storage: dict[str, Any]) -> None:
    """Write the config entries and each registry to storage, as Home Assistant serializes them."""
    for owner in (
        hass.config_entries, ar.async_get(hass), lr.async_get(hass), dr.async_get(hass),
        er.async_get(hass),
    ):
        store = owner._store
        hass_storage[store.key] = {
            "key": store.key, "version": store.version, "minor_version": store.minor_version,
            "data": json.loads(json_dumps(owner._data_to_save())),
        }


@pytest.mark.parametrize("saved_icon", ["as 3.23.0 wrote it", "not what this release writes"])
async def test_an_install_read_back_from_storage_migrates_with_every_record_as_it_was(
    hass: HomeAssistant, hass_storage: dict[str, Any], saved_icon: str
) -> None:
    """The migration on registries Home Assistant has read from its own storage files.

    The other tests build the registry through its API. A real start reads
    ``core.entity_registry``, ``core.device_registry`` and ``core.config_entries`` from
    disk in the format of the running Home Assistant. Here the sanitized install is
    written to storage in that format and a second Home Assistant starts on it the way
    a start does (``bootstrap.async_load_base_functionality``), then sets the entry up.

    The control stores one record with an icon this release does not give it (the icon
    of the first place, on the fourth room's enable switch). Setup writes that one record,
    and the check must see exactly that write.
    """
    saved = _case("sanitized_install")
    wrong = next(row for row in saved["entities"] if row["unique_id"].endswith("_zone_4_enable"))
    assert wrong["original_icon"] == "mdi:home-thermometer-outline"
    if saved_icon != "as 3.23.0 wrote it":
        wrong["original_icon"] = "mdi:bed"
    seeded = _install(hass, hass_storage, saved)
    await hass.async_block_till_done()
    written = _records(hass, seeded)
    written_devices = _devices(hass, seeded)
    assert len(written) == len(saved["entities"]) == 34
    _to_storage(hass, hass_storage)

    async with common.async_test_home_assistant(load_registries=False) as fresh:
        try:
            fresh.data.pop(loader.DATA_CUSTOM_COMPONENTS, None)
            await bootstrap.async_load_base_functionality(fresh)
            _heads_and_sensors(fresh, saved)
            entry = fresh.config_entries.async_get_entry(seeded.entry_id)
            assert entry is not None and entry is not seeded
            assert (entry.version, entry.minor_version) == (2, 3)
            assert dict(entry.data) == saved["entry"]["data"]
            # Its own registries, read from storage, with every record whole.
            assert er.async_get(fresh) is not er.async_get(hass)
            assert dr.async_get(fresh) is not dr.async_get(hass)
            before = _records(fresh, entry)
            assert before == written
            devices = _devices(fresh, entry)
            assert devices == written_devices
            events = _registry_events(fresh)

            assert await fresh.config_entries.async_setup(entry.entry_id)
            await fresh.async_block_till_done()

            assert entry.state is ConfigEntryState.LOADED
            assert (entry.version, entry.minor_version) == (3, 1)
            assert dict(entry.data) == _meant(saved["entry"])
            assert dict(entry.options) == saved["entry"]["options"]
            zones = saved["entry"]["data"]["zones"]
            assert [(z.room_id, z.index, z.climate_id) for z in entry.runtime_data.zones] == [
                (slot_id(i), i, zone["climate"]) for i, zone in enumerate(zones)
            ]
            after = _records(fresh, entry)
            if saved_icon == "as 3.23.0 wrote it":
                assert events == []
                assert after == before
            else:
                assert [(e.data["action"], e.data["entity_id"], e.data["changes"]) for e in events] == [
                    ("update", wrong["entity_id"], {"original_icon": "mdi:bed"})
                ]
                assert after != before
                assert after[wrong["entity_id"]].original_icon == "mdi:home-thermometer-outline"
            assert _devices(fresh, entry) == devices
            for entity_id, record in before.items():
                if record.disabled_by is None:
                    assert fresh.states.get(entity_id) is not None, entity_id
            assert await fresh.config_entries.async_unload(entry.entry_id)
            await fresh.async_block_till_done()
        finally:
            await fresh.async_stop(force=True)


# --- a finish wait and a hands-off release the store held -----------------------------

WAIT_CAP = 30 * 60  # the default cap on a finish wait, seconds
WAITED = 10 * 60  # how long the stored wait had run when the store was saved
ROOMS_BY_ID = [("primary", "Room A"), ("secondary", "Room B"), ("zone_3", "Room C")]


def _wait_and_release_stores(
    heads: list[str], saved_at: float, since: float, *, wait: bool = True, released: bool = True,
) -> dict[str, dict[str, Any]]:
    """The two stores entry v2.3's release wrote for three rooms at one moment.

    Room B, second in the order, is cooling. Room A, first, calls heat and has waited for
    that run since ``since``: the wait names Room B by the id its place gave it. Room C is
    hands-off and disabled, MXZ's off has landed there (released), and a person has since
    put its head on fan only.

    These are that release's own writes: its code (main at 5995d66) was run to this moment
    on the same heads and both stores were read back. Here the head ids are filled in and
    the one instant of that run is spread over ``since`` and ``saved_at``. For the control,
    ``wait`` False leaves the wait out and ``released`` False records no release.
    """
    def room(reading: float, *, enable: bool = True, hands_off_released: bool = False) -> dict[str, Any]:
        return {
            "target": 70.0, "target_low": None, "target_high": None, "target_source": None,
            "target_set_at": None, "drift": None, "enable": enable,
            "hands_off_released": hands_off_released, "reading": reading,
        }

    def confirmed(mode: str | None = None, low: float | None = None, high: float | None = None) -> dict[str, Any]:
        return {"v": 1, "confirmed": {
            "hvac_mode": mode, "temperature": None, "target_temp_low": low, "target_temp_high": high,
        }}

    mode: dict[str, Any] = {"mode": "cool", "mode_at": since, "mode_by_votes": False}
    if wait:
        mode |= {"finish_wait_since": since, "finish_wait_mode": "cool", "finish_wait_for": ["secondary"]}
    room_state = {
        "saved_at": saved_at, "unit": "°F", "fan_queues": True,
        "rooms": {
            heads[0]: room(66.0),
            heads[1]: room(72.0),
            heads[2]: room(70.0, enable=False, hands_off_released=released),
        },
        "switches": {
            "coordinator_enable": True, "eco_idle": False, "heat_lockout": False, "cool_lockout": False,
        },
        "fan": {
            heads[0]: {"held": False, "last_fan_command": "auto", "prior_fan_command": "auto",
                       "own_fan_speeds": []},
            heads[1]: {"held": False, "last_fan_command": "medium", "prior_fan_command": "high",
                       "own_fan_speeds": ["high", "medium"]},
            heads[2]: {"held": False, "last_fan_command": None, "prior_fan_command": None},
        },
        "floor": {},
        "head_write_state": {
            heads[0]: confirmed(),
            heads[1]: {**confirmed("cool", 68.0, 70.0), "confirmed_wall": since},
            heads[2]: confirmed(),
        },
        "mode": mode,
        "openings": {"rooms": {}},
    }
    return {"room_state": room_state, "mode_change": deepcopy(mode)}


async def _install_a_wait_and_a_release(
    hass: HomeAssistant, hass_storage: dict[str, Any], freezer: Any, **left_out: bool,
) -> tuple[MockConfigEntry, list[str], float]:
    """Three rooms as entry v2.3's release left them mid-wait, before the upgrade first starts.

    The entry, its heads in room order, and when the stored wait began.
    """
    saved_at = 1_800_000_000.0
    since = saved_at - WAITED
    freezer.move_to(dt_util.utc_from_timestamp(saved_at + 5))
    hass.config.units = US_CUSTOMARY_SYSTEM
    heads = await _register_heads(hass, count=3)
    for sensor, reads in zip(SENSORS, (66.0, 72.0, 70.0), strict=True):
        await _set_temp(hass, sensor, reads)
    # The heads as they stand: Room B's cooling on MXZ's setpoints, Room C's on fan only.
    for service, data in (
        ("set_temperature", {"hvac_mode": "cool", "target_temp_low": 68, "target_temp_high": 70}),
        ("set_fan_mode", {"fan_mode": "medium"}),
    ):
        await hass.services.async_call("climate", service, {"entity_id": heads[1], **data}, blocking=True)
    await hass.services.async_call(
        "climate", "set_hvac_mode", {"entity_id": heads[2], "hvac_mode": "fan_only"}, blocking=True
    )
    entry = MockConfigEntry(
        domain=DOMAIN, version=2, minor_version=3, unique_id="|".join(heads),
        data={"zones": [
            {"name": "Room A", "climate": heads[0], "sensor": SENSORS[0]},
            {"name": "Room B", "climate": heads[1], "sensor": SENSORS[1]},
            {"name": "Room C", "climate": heads[2], "sensor": SENSORS[2], "hands_off": True},
        ]},
    )
    entry.add_to_hass(hass)
    for name, data in _wait_and_release_stores(heads, saved_at, since, **left_out).items():
        key = f"mxz_coordinator.{entry.entry_id}.{name}"
        hass_storage[key] = {"version": 1, "minor_version": 1, "key": key, "data": data}
    return entry, heads, since


def _wait_and_release_shown(
    hass: HomeAssistant, entry: MockConfigEntry, heads: list[str]
) -> dict[str, Any]:
    """What the running entry shows of the wait and of the release, and each head's mode."""
    plan = hass.states.get(_eid(hass, entry, "plan"))
    rows = {row["name"]: row for row in plan.attributes["zones"]}
    thermostat = hass.states.get(_eid(hass, entry, "primary_thermostat"))
    return {
        "shared mode": plan.state,
        "Room A waits for": rows["Room A"].get("waiting_for"),
        "Room A's thermostat says it waits for": thermostat.attributes.get("waiting_for"),
        "Room B waits for": rows["Room B"].get("waiting_for"),
        "Room C": rows["Room C"]["hands_off"],
        "heads": [hass.states.get(head).state for head in heads],
    }


async def _wait_and_release_stored(
    hass: HomeAssistant, hass_storage: dict[str, Any], freezer: Any, entry: MockConfigEntry,
    heads: list[str],
) -> dict[str, Any]:
    """What both stores hold of the wait and of each room's release, once pending writes land."""
    freezer.tick(30)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    room_state, mode_change = (
        hass_storage[f"mxz_coordinator.{entry.entry_id}.{name}"]["data"]
        for name in ("room_state", "mode_change")
    )

    def wait(record: dict[str, Any]) -> dict[str, Any]:
        return {key: value for key, value in record.items() if key.startswith("finish_wait")}

    return {
        "wait in the room state store": wait(room_state["mode"]),
        "wait in the mode record": wait(mode_change),
        "released": [room_state["rooms"][head]["hands_off_released"] for head in heads],
    }


@pytest.mark.parametrize("running_head", ["reporting", "late"])
async def test_a_stored_finish_wait_and_hands_off_release_survive_the_migration_a_reload_and_a_restart(
    hass: HomeAssistant, hass_storage: dict[str, Any], freezer: Any, running_head: str
) -> None:
    """A wait and a release a v2.3 store holds go on through the migration, a reload and a restart.

    ``mode.finish_wait_for`` is the one stored value that names rooms by id. The store says
    Room A has waited ten minutes for ``secondary``, and the migration gives Room B that id,
    so the upgraded release's first start keeps cool for Room B's run and sends Room A's head
    no heat. With Room B's head ``late`` (not reporting yet at that start) the stored id is
    all that says a run was under way. The wait keeps its start: the cap lets Room A in thirty
    minutes after the stored start, twenty after the upgrade.

    Room C's release is kept with it: its head stays on the fan only a person chose and is
    never written to. The control below shows what each value is kept from.
    """
    entry, heads, since = await _install_a_wait_and_a_release(hass, hass_storage, freezer)
    to_room_c: list[str] = []
    hass.bus.async_listen(
        "state_changed",
        lambda event: to_room_c.append(event.data["new_state"].state)
        if event.data["entity_id"] == heads[2] else None,
    )
    running = hass.states.get(heads[1])
    if running_head == "late":
        hass.states.async_set(heads[1], "unavailable", running.attributes)
        await hass.async_block_till_done()

    await _set_up(hass, entry)
    assert (entry.version, entry.minor_version) == (3, 1)
    assert [(zone.room_id, zone.name) for zone in entry.runtime_data.zones] == ROOMS_BY_ID

    shown = {
        "shared mode": "cool",
        "Room A waits for": ["Room B"],
        "Room A's thermostat says it waits for": ["Room B"],
        "Room B waits for": None,
        "Room C": "released",
        "heads": ["off", "cool", "fan_only"],
    }
    wait = {
        "finish_wait_since": time_approx(since), "finish_wait_mode": "cool",
        "finish_wait_for": ["secondary"],
    }
    kept = {
        "wait in the room state store": wait,
        "wait in the mode record": wait,
        "released": [False, False, True],
    }

    async def stored() -> dict[str, Any]:
        return await _wait_and_release_stored(hass, hass_storage, freezer, entry, heads)

    if running_head == "late":
        assert _wait_and_release_shown(hass, entry, heads) == {
            **shown, "heads": ["off", "unavailable", "fan_only"],
        }
        assert await stored() == kept
        hass.states.async_set(heads[1], running.state, running.attributes)
        await hass.async_block_till_done()
        await _recompute(hass, entry)
    assert _wait_and_release_shown(hass, entry, heads) == shown
    assert await stored() == kept

    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert _wait_and_release_shown(hass, entry, heads) == shown
    assert await stored() == kept

    await restart(hass, entry)
    await hass.async_block_till_done()
    assert _wait_and_release_shown(hass, entry, heads) == shown
    assert await stored() == kept

    # The cap counts from the stored start, so the time left is what the store's wait had left.
    coordinator = entry.runtime_data
    left = WAIT_CAP - (dt_util.utcnow().timestamp() - since)
    assert 60 < left < WAIT_CAP - WAITED
    pass_time(coordinator, left - 60)
    await _recompute(hass, entry)
    assert _wait_and_release_shown(hass, entry, heads) == shown
    pass_time(coordinator, 60)
    await _recompute(hass, entry)
    after = _wait_and_release_shown(hass, entry, heads)
    assert (after["shared mode"], after["Room A waits for"], after["heads"][0]) == ("heat", None, "heat")
    assert (after["Room C"], after["heads"][2]) == ("released", "fan_only")
    assert to_room_c == []
    assert await stored() == {
        "wait in the room state store": {}, "wait in the mode record": {},
        "released": [False, False, True],
    }


async def test_with_neither_in_the_store_the_wait_starts_over_and_room_cs_head_is_parked(
    hass: HomeAssistant, hass_storage: dict[str, Any], freezer: Any
) -> None:
    """The control for the test above: the same install, with neither value in its store.

    Room A's call still waits for Room B's run, but from this start: when the stored wait
    would have reached its cap, the call is still kept out. Room C is hands-off and disabled
    with no release on record, so MXZ parks it, and the fan only a person chose is turned off.
    """
    entry, heads, since = await _install_a_wait_and_a_release(
        hass, hass_storage, freezer, wait=False, released=False
    )
    started = dt_util.utcnow().timestamp()
    await _set_up(hass, entry)

    waiting = {
        "shared mode": "cool",
        "Room A waits for": ["Room B"],
        "Room A's thermostat says it waits for": ["Room B"],
        "Room B waits for": None,
        "Room C": "released",  # once its off has landed
        "heads": ["off", "cool", "off"],
    }
    await _recompute(hass, entry)
    assert _wait_and_release_shown(hass, entry, heads) == waiting
    stored = await _wait_and_release_stored(hass, hass_storage, freezer, entry, heads)
    assert stored["wait in the room state store"] == {
        "finish_wait_since": time_approx(started), "finish_wait_mode": "cool",
        "finish_wait_for": ["secondary"],
    }
    assert started - since == pytest.approx(WAITED + 5)

    pass_time(entry.runtime_data, WAIT_CAP - (dt_util.utcnow().timestamp() - since))
    await _recompute(hass, entry)
    assert _wait_and_release_shown(hass, entry, heads) == waiting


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


async def _reconfigure_to_review(
    hass: HomeAssistant, entry: MockConfigEntry, heads: list[str], sensors: list[str],
    notify: str | None = None,
) -> dict[str, Any]:
    """Drive the real Reconfigure flow to its review, the last step before the save."""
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
    return result


async def _reconfigure(
    hass: HomeAssistant, entry: MockConfigEntry, heads: list[str], sensors: list[str],
    notify: str | None = None,
) -> None:
    """Drive the real Reconfigure flow to its save, then let any reload land."""
    result = await _reconfigure_to_review(hass, entry, heads, sensors, notify)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "reconfigure_finish"}
    )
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
    ("sanitized_install", [3, 1, 0, 2]),   # a second reorder: 3.23.0 made the first
])
async def test_a_reorder_writes_the_priority_order_and_no_registry_record(
    hass: HomeAssistant, hass_storage: dict[str, Any], freezer: Any, name: str, order: list[int]
) -> None:
    saved = _case(name, reconfigurable=True)
    if "room_state" in saved["stores"]:
        freezer.move_to(dt_util.utc_from_timestamp(saved["stores"]["room_state"]["saved_at"] + 5))
    entry = _install(hass, hass_storage, saved)
    await async_mock_load_restore_state_from_storage(hass)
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

    The save writes the rooms in the new layout, so it migrates the entry first: the
    rooms and the v3.1 that tells an older release to leave them alone are stored
    together. Enabling the entry then finds nothing left to migrate, the rooms in the
    order Reconfigure gave them, and every registry record where it was.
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
            entry, data=deepcopy(written), options=deepcopy(options), version=3, minor_version=1
        )
    else:
        result = await save_options(hass, entry, {"finish_wait": 45})
        assert result["type"] is FlowResultType.CREATE_ENTRY, result
        assert (entry.version, entry.minor_version) == (3, 1)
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
    assert (entry.version, entry.minor_version) == (3, 1)
    assert dict(entry.data) == written
    assert dict(entry.options) == options
    # The saves wrote the config entry and nothing else.
    assert events == []
    assert _records(hass, entry) == records and _devices(hass, entry) == devices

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
    has not migrated it, and the save migrates it. Home Assistant 2027.1 aborts first,
    with its own ``entry_disabled``. An entry saved under an older Home Assistant can
    still be enabled under a newer one, so where the flow is refused the test stores
    what the save leaves, version included, which the same test holds the flow to
    wherever it does open.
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
    # The save migrates the entry first, so it leaves each key in its home with the idle
    # action the v2.2 step pins: the entry never stored one, and was running fan_only.
    written = (
        {"rooms": rooms, "priority_order": ["primary", "secondary"],
         "notify_service": was["notify_service"]},
        {key: value for key, value in was.items() if key not in ("zones", "notify_service")},
    )

    if await _configure_refuses_a_disabled_entry(hass, entry):
        hass.config_entries.async_update_entry(
            entry, data=deepcopy(written[0]), options=deepcopy(written[1]),
            version=3, minor_version=1,
        )
    else:
        page = await open_options_page(hass, entry, "room_2")
        result = await submit(
            hass.config_entries.options, page, {**prefilled(page), "floor_low": 52}
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY, result

    assert entry.state is ConfigEntryState.NOT_LOADED
    assert (entry.version, entry.minor_version) == (3, 1)
    assert (dict(entry.data), dict(entry.options)) == written
    assert written[1]["idle_action"] == "fan_only" and "primary_climate" not in written[1]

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


async def test_a_disabled_v1_entry_saved_from_both_flows_keeps_its_rooms_and_their_order_when_enabled(
    hass: HomeAssistant,
) -> None:
    """The oldest layout, saved from a room page and then reordered in Reconfigure.

    No start has migrated the entry when the first save lands, so that save runs every
    step of the migration and then stores its page. The entry is v3.1 from there on, and
    holds its rooms under their ids in the order Reconfigure gave them. Enabling it must
    leave those rooms and that order as saved, and find each room by the id its entities
    carry.
    """
    saved = _saved("saved_by_2_20_0")
    _household(hass, saved)
    hass.services.async_register("notify", "phone", lambda call: None)
    entry = MockConfigEntry(
        domain=DOMAIN, title=saved["title"], unique_id=saved["unique_id"],
        version=saved["version"], minor_version=saved["minor_version"],
        data=deepcopy(saved["data"]), options=deepcopy(saved["options"]),
        disabled_by=config_entries.ConfigEntryDisabler.USER,
    )
    entry.add_to_hass(hass)
    assert entry.version == 1
    was = _meant_v2(saved)
    living, bedroom = was["zones"]
    assert (living["climate"], bedroom["climate"]) == ("climate.living", "climate.bedroom")
    # The thermostats 2.20.0 registered, one per place: the living room's under primary.
    registry = er.async_get(hass)
    thermostats = {
        rid: registry.async_get_or_create(
            "climate", DOMAIN, f"{entry.entry_id}_{rid}_thermostat", config_entry=entry,
            suggested_object_id=f"{name}_thermostat",
        )
        for rid, name in (("primary", "living"), ("secondary", "bedroom"))
    }
    # A room page stores no key for wiring its room does not have; the other room is not touched.
    edited = {key: value for key, value in bedroom.items() if value is not None}
    rooms = {
        "primary": {**living, "id": "primary"},
        "secondary": {**edited, "id": "secondary", "floor_low": 52.0},
    }
    # The bedroom goes first. Its id stays secondary, and so does the key of its record.
    written = (
        {"rooms": rooms, "priority_order": ["secondary", "primary"],
         "notify_service": was["notify_service"]},
        {key: value for key, value in was.items() if key not in ("zones", "notify_service")},
    )

    if await _configure_refuses_a_disabled_entry(hass, entry):
        hass.config_entries.async_update_entry(
            entry, data=deepcopy(written[0]), options=deepcopy(written[1]),
            version=3, minor_version=1,
        )
    else:
        page = await open_options_page(hass, entry, "room_2")
        result = await submit(
            hass.config_entries.options, page, {**prefilled(page), "floor_low": 52}
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY, result
        assert entry.data["priority_order"] == ["primary", "secondary"]
        assert (entry.version, entry.minor_version) == (3, 1)
        await _reconfigure(
            hass, entry, [bedroom["climate"], living["climate"]],
            [bedroom["sensor"], living["sensor"]], notify=was["notify_service"],
        )

    assert entry.state is ConfigEntryState.NOT_LOADED
    assert (entry.version, entry.minor_version) == (3, 1)
    assert (dict(entry.data), dict(entry.options)) == written

    await hass.config_entries.async_set_disabled_by(entry.entry_id, None)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert (entry.version, entry.minor_version) == (3, 1)
    assert dict(entry.data) == written[0]
    assert_one_home(entry)
    # Every setting still means what 3.22.0 ran it as (the v2.2 step's idle action included).
    settings = {k: v for k, v in was.items() if k != "zones"}
    assert {k: v for k, v in entry_config(entry).items() if k not in ("rooms", "priority_order")} == settings
    assert room_list(entry) == [{**edited, "floor_low": 52.0}, living]
    assert [(z.room_id, z.index, z.climate_id, z.floor_low) for z in entry.runtime_data.zones] == [
        ("secondary", 0, bedroom["climate"], 52.0),
        ("primary", 1, living["climate"], None),
    ]
    # Each thermostat is the record it was, under the unique_id it had, and no room got a second one.
    for rid, record in thermostats.items():
        now = registry.async_get(record.entity_id)
        assert now is not None and (now.id, now.unique_id) == (record.id, record.unique_id), rid
        assert hass.states.get(record.entity_id) is not None, rid
    assert sorted(
        record.entity_id for record in _records(hass, entry).values() if record.domain == "climate"
    ) == sorted(record.entity_id for record in thermostats.values())


# --- a flow's save and the entry's version ----------------------------------------------
#
# An older release accepts any entry below v3 and reads its rooms from the zones list
# alone. Given rooms stored under their ids at v2.3 it finds no room, and its setup removes
# every room's entities. So a save never leaves the new layout below v3.

SAVES = ("a settings page", "a room page", "Reconfigure")


def _stored(entry: MockConfigEntry) -> tuple[Any, ...]:
    """Everything a config entry stores that a flow or a migration can write."""
    return (
        entry.version, entry.minor_version, deepcopy(dict(entry.data)),
        deepcopy(dict(entry.options)), entry.title, entry.unique_id,
    )


def _a_disabled_install(hass: HomeAssistant, saved: dict[str, Any]) -> MockConfigEntry:
    """A saved entry with its household, disabled before this release ever started it."""
    _household(hass, saved)
    hass.services.async_register("notify", "phone", lambda call: None)
    return _saved_entry(hass, saved, disabled_by=config_entries.ConfigEntryDisabler.USER)


@pytest.mark.parametrize("save", SAVES)
@pytest.mark.parametrize("left_by", ["", "migrated/"], ids=["as its release saved it", "at v2.3"])
@pytest.mark.parametrize("name", SAVED)
async def test_one_flow_save_on_an_entry_no_start_has_migrated_leaves_it_at_v3_1(
    hass: HomeAssistant, name: str, left_by: str, save: str
) -> None:
    """One save, from any page of either flow, on an entry of every older layout.

    The entry must end exactly as its migration leaves it (the committed ``migrated_v3``
    entry, made without this integration) plus the one change the page made: at v3.1,
    with no zones list. Enabling it then has nothing left to write.
    """
    saved, meant = _saved(left_by + name), _saved("migrated_v3/" + name)
    assert saved["version"] < 3 and (meant["version"], meant["minor_version"]) == (3, 1)
    entry = _a_disabled_install(hass, saved)
    before = _stored(entry)
    order = meant["data"]["priority_order"]
    rooms = [meant["data"]["rooms"][rid] for rid in order]
    notify = meant["data"]["notify_service"]
    if await _configure_refuses_a_disabled_entry(hass, entry):
        assert _stored(entry) == before
        return

    if save == "a settings page":
        result = await save_options(hass, entry, {"finish_wait": 45})
        assert result["type"] is FlowResultType.CREATE_ENTRY, result
        shown = PAGE_FIELDS["comfort"]
        assert dict(entry.data) == meant["data"]
        assert entry.options["finish_wait"] == 45
        assert {k: v for k, v in entry.options.items() if k not in shown} == {
            k: v for k, v in meant["options"].items() if k not in shown
        }
    elif save == "a room page":
        page = await open_options_page(hass, entry, "room_2")
        floor = rooms[1].get("floor_low", 50.0) + 1
        result = await submit(
            hass.config_entries.options, page, {**prefilled(page), "floor_low": floor}
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY, result
        assert dict(entry.options) == meant["options"]
        edited = entry.data["rooms"][order[1]]
        assert edited["floor_low"] == floor
        assert {k: edited[k] for k in ("id", "name", "climate", "sensor")} == {
            k: rooms[1][k] for k in ("id", "name", "climate", "sensor")
        }
        untouched = deepcopy(meant["data"])
        del untouched["rooms"][order[1]]
        assert {
            **entry.data, "rooms": {r: v for r, v in entry.data["rooms"].items() if r != order[1]}
        } == untouched
    else:
        await _reconfigure(
            hass, entry, [room["climate"] for room in rooms], [room["sensor"] for room in rooms],
            notify=notify,
        )
        assert dict(entry.data) == meant["data"]
        assert dict(entry.options) == meant["options"]

    assert (entry.version, entry.minor_version) == (3, 1)
    assert "zones" not in entry.data and "zones" not in entry.options
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert (entry.title, entry.unique_id) == (saved["title"], saved["unique_id"])

    left = _stored(entry)
    await hass.config_entries.async_set_disabled_by(entry.entry_id, None)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert _stored(entry) == left
    assert [zone.room_id for zone in entry.runtime_data.zones] == order


@pytest.mark.parametrize("left_by", ["", "migrated/"], ids=["as its release saved it", "at v2.3"])
@pytest.mark.parametrize("name", SAVED)
async def test_a_flow_that_saves_nothing_leaves_an_entry_no_start_has_migrated_as_it_was(
    hass: HomeAssistant, name: str, left_by: str
) -> None:
    """Looking is not saving: the migration belongs to the save and to the start.

    Configure is opened on a settings page, given values the page refuses, and closed;
    a room page is opened and closed; Reconfigure is taken to its review and closed. The
    entry is as it was stored, version included.
    """
    saved, meant = _saved(left_by + name), _saved("migrated_v3/" + name)
    entry = _a_disabled_install(hass, saved)
    before = _stored(entry)
    rooms = [meant["data"]["rooms"][rid] for rid in meant["data"]["priority_order"]]
    if await _configure_refuses_a_disabled_entry(hass, entry):
        assert _stored(entry) == before
        return

    page = await open_options_page(hass, entry, "limits")
    shown = prefilled(page)
    result = await submit(
        hass.config_entries.options, page,
        {**shown, "clamp_min": shown["clamp_max"], "clamp_max": shown["clamp_min"]},
    )
    assert result["type"] is FlowResultType.FORM, result
    assert result["errors"] == {"setpoint_range": "clamp_inverted"}, result
    hass.config_entries.options.async_abort(result["flow_id"])
    page = await open_options_page(hass, entry, "room_2")
    hass.config_entries.options.async_abort(page["flow_id"])
    review = await _reconfigure_to_review(
        hass, entry, [room["climate"] for room in reversed(rooms)],
        [room["sensor"] for room in reversed(rooms)],
    )
    hass.config_entries.flow.async_abort(review["flow_id"])
    await hass.async_block_till_done()

    assert _stored(entry) == before
    assert entry.state is ConfigEntryState.NOT_LOADED


@pytest.mark.parametrize("save", SAVES)
async def test_a_flow_save_on_an_entry_of_a_later_major_version_is_refused_and_writes_nothing(
    hass: HomeAssistant, save: str
) -> None:
    """An entry a newer release saved, met after a downgrade to this one.

    Its migration is refused, so the start leaves it alone. A save from a flow would
    store this release's layout under the newer version, so it is refused as well.
    """
    saved = {**_saved("migrated_v3/saved_by_3_22_0_fahrenheit"), "version": 4}
    saved["data"]["from_the_future"] = True
    _household(hass, _saved("saved_by_3_22_0_fahrenheit"))
    hass.services.async_register("notify", "phone", lambda call: None)
    entry = _saved_entry(hass, saved)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.MIGRATION_ERROR
    before = _stored(entry)
    assert before[:2] == (4, 1)
    rooms = [saved["data"]["rooms"][rid] for rid in saved["data"]["priority_order"]]

    options = hass.config_entries.options
    if save == "Reconfigure":
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_RECONFIGURE, "entry_id": entry.entry_id},
        )
        if result["type"] is not FlowResultType.ABORT:
            hass.config_entries.flow.async_abort(result["flow_id"])
            result = await _reconfigure_to_review(
                hass, entry, [room["climate"] for room in reversed(rooms)],
                [room["sensor"] for room in reversed(rooms)],
            )
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], {"next_step_id": "reconfigure_finish"}
            )
    else:
        result = await options.async_init(entry.entry_id)
        if result["type"] is not FlowResultType.ABORT:
            options.async_abort(result["flow_id"])
            page = await open_options_page(
                hass, entry, "comfort" if save == "a settings page" else "room_2"
            )
            change = {"finish_wait": 45} if save == "a settings page" else {"floor_low": 52}
            result = await submit(options, page, {**prefilled(page), **change})
    await hass.async_block_till_done()

    # Home Assistant 2027.1 refuses any flow on an entry that is not migrated, with its
    # own reason, before the integration is asked. Up to 2026.11 the refusal is the
    # integration's, at the save.
    assert result["type"] is FlowResultType.ABORT, result
    assert (result["reason"], result.get("translation_domain")) in (
        ("entry_not_current", None), ("entry_not_migrated", "homeassistant"),
    ), result
    assert _stored(entry) == before
    assert entry.state is ConfigEntryState.MIGRATION_ERROR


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
