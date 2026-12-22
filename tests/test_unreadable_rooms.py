"""A stored room that cannot be read stops the entry, and nothing of the room is removed.

Setup removes the registry records of every room the entry no longer has. A room whose
stored record is damaged (a hand edit, a broken store) is still a room of the entry: its
entities carry entity ids, names, areas and disabled flags a person set. So an entry that
stores a room it cannot read does not load, says which room, and keeps every record, and
it loads again as it was once the record is put back.

What is damaged, and what the registry must still hold, is written here on the stored
entry and the registry records themselves. Every head, sensor and room is invented.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import entity_registry as er
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from custom_components.mxz_coordinator.const import DOMAIN
from custom_components.mxz_coordinator.coordinator import _parse_zones
from tests.ha_test import MockConfigEntry
from tests.test_drive import _set_temp
from tests.test_one_home_migration import _household, _saved
from tests.test_room_id_decoupling import SENSORS, _register_heads
from tests.test_room_id_migration import (
    _case,
    _devices,
    _install,
    _records,
    _registry_events,
)

# One room a migration kept, one a new install minted, one more: (id, name).
ROOMS = (("primary", "Room A"), ("r_4e8a9c12", "Room B"), ("zone_3", "Room C"))
DAMAGED = "r_4e8a9c12"
# The global records of an entry, and those of each room with no option switched on.
GLOBAL_RECORDS = 6
ROOM_RECORDS = 6


async def _loaded(hass: HomeAssistant) -> MockConfigEntry:
    """A three-room entry (v3.1), loaded once so the registry holds every record."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    heads = await _register_heads(hass, count=3)
    for sensor in SENSORS:
        await _set_temp(hass, sensor, 70.0)
    rooms = {
        rid: {"id": rid, "name": name, "climate": head, "sensor": sensor}
        for (rid, name), head, sensor in zip(ROOMS, heads, SENSORS, strict=True)
    }
    entry = MockConfigEntry(
        domain=DOMAIN, version=3, minor_version=1,
        data={"rooms": rooms, "priority_order": [rid for rid, _ in ROOMS]},
        options={"idle_action": "fan_only"},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert len(_records(hass, entry)) == GLOBAL_RECORDS + ROOM_RECORDS * len(ROOMS)
    return entry


def _of_room(records: dict[str, er.RegistryEntry], entry: MockConfigEntry, rid: str) -> list[str]:
    """The entity ids of one room's records, found by the room id in each unique_id."""
    prefix = f"{entry.entry_id}_{rid}_"
    return sorted(eid for eid, record in records.items() if record.unique_id.startswith(prefix))


def _personalize(hass: HomeAssistant, entry: MockConfigEntry, rid: str) -> None:
    """Give one room's records what only its owner can give back: a name and a disabled flag."""
    registry = er.async_get(hass)
    thermostat, target = (
        registry.async_get_entity_id(domain, DOMAIN, f"{entry.entry_id}_{rid}_{suffix}")
        for domain, suffix in (("climate", "thermostat"), ("number", "target"))
    )
    assert thermostat and target
    registry.async_update_entity(thermostat, name="Upstairs heat")
    registry.async_update_entity(target, disabled_by=er.RegistryEntryDisabler.USER)


def _damage_the_record(data: dict[str, Any], value: Any) -> dict[str, Any]:
    return {**data, "rooms": {**data["rooms"], DAMAGED: value}}


def _damage_the_rooms(data: dict[str, Any], value: Any) -> dict[str, Any]:
    return {**data, "rooms": value}


@pytest.mark.parametrize(("damage", "value", "named"), [
    (_damage_the_record, "not a room", DAMAGED),
    (_damage_the_record, None, DAMAGED),
    (_damage_the_record, ["climate.head", "sensor.temp"], DAMAGED),
    (_damage_the_record, 42, DAMAGED),
    (_damage_the_rooms, "not rooms", None),
    (_damage_the_rooms, None, None),
    (_damage_the_rooms, [{"name": "Room A"}], None),
], ids=["text", "none", "list", "number", "rooms-text", "rooms-none", "rooms-list"])
@pytest.mark.parametrize("while_loaded", [False, True], ids=["stopped", "loaded"])
async def test_an_entry_with_a_room_it_cannot_read_does_not_load_and_keeps_every_record(
    hass: HomeAssistant, damage: Any, value: Any, named: str | None, while_loaded: bool
) -> None:
    """Damage found at a start, and damage that arrives while the entry runs (a reload)."""
    entry = await _loaded(hass)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    _personalize(hass, entry, DAMAGED)
    if while_loaded:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED
    intact = deepcopy(dict(entry.data))
    records, devices = _records(hass, entry), _devices(hass, entry)
    assert len(_of_room(records, entry, DAMAGED)) == ROOM_RECORDS
    damaged = damage(intact, value)
    events = _registry_events(hass)

    hass.config_entries.async_update_entry(entry, data=deepcopy(damaged))
    if not while_loaded:
        assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert events == []
    assert _records(hass, entry) == records
    assert _devices(hass, entry) == devices
    assert dict(entry.data) == damaged
    assert entry.reason and "cannot be read" in entry.reason, entry.reason
    if named is not None:
        assert repr(named) in entry.reason, entry.reason
        # The rooms that can be read are not named as damaged.
        assert not any(repr(rid) in entry.reason for rid, _ in ROOMS if rid != named), entry.reason

    # The record put back, the entry is what it was: every room, every record.
    hass.config_entries.async_update_entry(entry, data=deepcopy(intact))
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert [zone.room_id for zone in entry.runtime_data.zones] == [rid for rid, _ in ROOMS]
    assert events == []
    assert _records(hass, entry) == records
    assert _devices(hass, entry) == devices


async def test_a_v2_3_entry_with_a_room_it_cannot_read_is_migrated_whole_and_does_not_load(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """The same damage in the list entry v2.3 stored, met by the upgraded release's first start.

    The migration keeps the damaged value in its place, so the rooms after it keep the ids
    their entities carry. Setup then refuses, and the records of all three rooms stay.
    """
    saved = _case("reordered_before")
    zones = saved["entry"]["data"]["zones"]
    assert len(zones) == 3
    zones[1] = "not a room"
    entry = _install(hass, hass_storage, saved)
    _personalize(hass, entry, "secondary")
    await hass.async_block_till_done()
    records, devices = _records(hass, entry), _devices(hass, entry)
    assert all(_of_room(records, entry, rid) for rid in ("primary", "secondary", "zone_3"))
    events = _registry_events(hass)

    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert (entry.version, entry.minor_version) == (3, 1)
    assert entry.data["rooms"] == {
        "primary": {**zones[0], "id": "primary"},
        "secondary": "not a room",
        "zone_3": {**zones[2], "id": "zone_3"},
    }
    assert entry.data["priority_order"] == ["primary", "secondary", "zone_3"]
    assert events == []
    assert _records(hass, entry) == records
    assert _devices(hass, entry) == devices
    assert entry.reason and repr("secondary") in entry.reason, entry.reason


@pytest.mark.parametrize("value", [
    "not rooms", 42, {"primary": {"name": "Room A", "climate": "climate.head_1"}}, "", {}, 0, False,
], ids=["text", "number", "mapping", "empty-text", "empty-mapping", "zero", "false"])
@pytest.mark.parametrize("version", [(2, 3), (2, 2), (2, 1)], ids=["v2.3", "v2.2", "v2.1"])
async def test_an_older_entry_whose_rooms_are_no_list_is_not_migrated_and_keeps_every_record(
    hass: HomeAssistant, hass_storage: dict[str, Any], value: Any, version: tuple[int, int]
) -> None:
    """Up to entry v2.3 the rooms were one list. Anything else stored there, empty or not,
    has no reading as rooms, and a migration that wrote the entry without it would leave
    no room and no way back. The entry is refused where it stands: not one key of it is
    rewritten, no step of the migration runs, and every record stays."""
    saved = _case("reordered_before")
    saved["entry"]["data"]["zones"] = value
    saved["entry"]["version"], saved["entry"]["minor_version"] = version
    entry = _install(hass, hass_storage, saved)
    _personalize(hass, entry, "secondary")
    await hass.async_block_till_done()
    stored = deepcopy((dict(entry.data), dict(entry.options)))
    records, devices = _records(hass, entry), _devices(hass, entry)
    assert len(records) == 24
    events = _registry_events(hass)

    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.MIGRATION_ERROR
    assert (entry.version, entry.minor_version) == version
    assert (dict(entry.data), dict(entry.options)) == stored
    assert entry.data["zones"] == value
    assert events == []
    assert _records(hass, entry) == records
    assert _devices(hass, entry) == devices


@pytest.mark.parametrize("data", [
    {},
    {"zones": None},
    {"zones": []},
    # Rooms saved while the entry was disabled are the rooms: a value left under the old
    # key beside them is not read, so it stops nothing.
    {"rooms": {}, "priority_order": [], "zones": "left behind"},
], ids=["no-key", "none", "empty-list", "rooms-beside"])
async def test_an_older_entry_that_stores_no_room_is_migrated_and_loads_with_none(
    hass: HomeAssistant, data: dict[str, Any]
) -> None:
    """The control. No key, nothing under it and an empty list all say the entry has no
    room, which is not damage: there is nothing the migration could leave out."""
    entry = MockConfigEntry(
        domain=DOMAIN, version=2, minor_version=3, data=deepcopy(data),
        options={"idle_action": "fan_only"},
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert (entry.version, entry.minor_version) == (3, 1)
    assert "zones" not in entry.data
    assert entry.runtime_data.zones == []


@pytest.mark.parametrize("value", ["", {}, 0, False], ids=["text", "mapping", "zero", "false"])
async def test_a_v1_entry_with_an_empty_value_beside_its_flat_rooms_is_read_from_the_flat_keys(
    hass: HomeAssistant, value: Any
) -> None:
    """The control for the oldest layout. Its rooms are the flat keys, and every release
    has read them past an empty value under the newer key. Nothing is left out, so the
    entry migrates and loads with both rooms."""
    saved = _saved("saved_by_2_20_0")
    _household(hass, saved)
    entry = MockConfigEntry(
        domain=DOMAIN, version=saved["version"], minor_version=saved["minor_version"],
        data={**deepcopy(saved["data"]), "zones": value}, options=deepcopy(saved["options"]),
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert (entry.version, entry.minor_version) == (3, 1)
    assert [(zone.room_id, zone.climate_id) for zone in entry.runtime_data.zones] == [
        ("primary", saved["data"]["primary_climate"]),
        ("secondary", saved["data"]["secondary_climate"]),
    ]


@pytest.mark.parametrize(("order", "loads_as"), [
    (["zone_3"], ["zone_3", "primary", "r_4e8a9c12"]),
    (["zone_3", "r_00000000", "zone_3", "primary"], ["zone_3", "primary", "r_4e8a9c12"]),
    ("zone_3", ["primary", "r_4e8a9c12", "zone_3"]),
    (None, ["primary", "r_4e8a9c12", "zone_3"]),
], ids=["short", "unknown-and-twice", "text", "none"])
async def test_a_damaged_priority_order_loses_no_room_so_the_entry_still_loads(
    hass: HomeAssistant, order: Any, loads_as: list[str]
) -> None:
    """The control. An order that leaves rooms out or names them wrongly hides no room:
    each room that is named keeps its place and the others follow as stored, so the entry
    loads with every room and removes no record."""
    entry = await _loaded(hass)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    _personalize(hass, entry, DAMAGED)
    records = _records(hass, entry)
    events = _registry_events(hass)

    hass.config_entries.async_update_entry(entry, data={**entry.data, "priority_order": order})
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert [zone.room_id for zone in entry.runtime_data.zones] == loads_as
    assert events == []
    assert _records(hass, entry) == records


ROOM = {"name": "Room A", "climate": "climate.head_1", "sensor": "sensor.room_a_temp"}


@pytest.mark.parametrize("rooms", [
    {"primary": ROOM, "secondary": "not a room"},
    {"primary": ROOM, "secondary": None},
    {"secondary": [], "primary": ROOM},
    {"primary": ROOM, 2: ROOM},
    "not rooms",
    None,
    [ROOM],
], ids=["text", "none", "list", "key", "rooms-text", "rooms-none", "rooms-list"])
def test_the_coordinators_rooms_are_every_stored_room_or_none_are_built(rooms: Any) -> None:
    conf = {"rooms": rooms, "priority_order": ["primary", "secondary"]}
    with pytest.raises(ConfigEntryError, match="cannot be read"):
        _parse_zones(conf, target_default=70.0, engage_bounds=(0.5, 4.0))


@pytest.mark.parametrize("conf", [{}, {"rooms": {}}, {"rooms": {}, "priority_order": []}])
def test_an_entry_that_stores_no_room_has_none(conf: dict[str, Any]) -> None:
    """No room is not a damaged room: there is nothing a start could lose."""
    assert _parse_zones(conf, target_default=70.0, engage_bounds=(0.5, 4.0)) == []
