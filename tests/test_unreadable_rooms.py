"""A stored room that cannot be read stops the entry, and nothing of the room is removed.

Setup removes the registry records of every room the entry no longer has. A room whose
stored record is damaged (a hand edit, a broken store) is still a room of the entry: its
entities carry entity ids, names, areas and disabled flags a person set. So an entry that
stores a room it cannot read does not load, says which room, and keeps every record, and
it loads again as it was once the record is put back.

Reconfigure saves the whole room list, and the start after it removes the records of a room
that is no longer in it. So Reconfigure refuses the same entries by the same rule, and
writes nothing. Configure writes one page and leaves every stored room where it is.

What is damaged, and what the registry must still hold, is written here on the stored
entry and the registry records themselves. Every head, sensor and room is invented.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    ConfigEntryDisabler,
    ConfigEntryState,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import entity_registry as er
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from custom_components.mxz_coordinator.const import DOMAIN
from custom_components.mxz_coordinator.coordinator import _parse_zones
from custom_components.mxz_coordinator.room_ids import UnreadableRooms
from custom_components.mxz_coordinator.settings import entry_rooms
from tests.flow_pages import open_options_page, prefilled, save_options, submit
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


# --- Reconfigure and Configure on an entry with a room that cannot be read ---

STRINGS = Path(__file__).parents[1] / "custom_components" / "mxz_coordinator" / "strings.json"

RECORD_DAMAGE = [
    (_damage_the_record, "not a room", DAMAGED),
    (_damage_the_record, None, DAMAGED),
    (_damage_the_record, ["climate.head", "sensor.temp"], DAMAGED),
    (_damage_the_record, 42, DAMAGED),
]
ROOMS_DAMAGE = [
    (_damage_the_rooms, "not rooms", None),
    (_damage_the_rooms, None, None),
    (_damage_the_rooms, [{"name": "Room A"}], None),
]
RECORD_IDS = ["text", "none", "list", "number"]
ROOMS_IDS = ["rooms-text", "rooms-none", "rooms-list"]


async def _restart(hass: HomeAssistant, entry: MockConfigEntry) -> bool:
    """A Home Assistant restart as the entry sees it: it starts not loaded and is set up."""
    if entry.state is ConfigEntryState.LOADED:
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
    entry.mock_state(hass, ConfigEntryState.NOT_LOADED)
    loaded = await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return loaded


async def _ask_reconfigure_to_save(
    hass: HomeAssistant, entry: MockConfigEntry, rooms: list[dict[str, Any]],
    at_the_review: Callable[[], Awaitable[None]] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Take Reconfigure as far as it goes, answering each page with ``rooms`` as they are.

    Returns what the flow answered last and the pages it showed before that. A flow that
    refuses stops early; one that does not is taken through Save and finish, which is what
    a person who sees only the rooms on the screen would press.
    """
    flow = hass.config_entries.flow
    result = await flow.async_init(
        DOMAIN, context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
    )
    answers = [
        {"heads": [room["climate"] for room in rooms]},
        {},
        {f"sensor_{place + 1}": room["sensor"] for place, room in enumerate(rooms)},
        {"next_step_id": "reconfigure_finish"},
    ]
    shown: list[str] = []
    for answer in answers:
        if result["type"] is FlowResultType.ABORT:
            break
        shown.append(result["step_id"])
        if result["step_id"] == "reconfigure_review" and at_the_review is not None:
            await at_the_review()
        result = await flow.async_configure(result["flow_id"], answer)
    await hass.async_block_till_done()
    return result, shown


def _assert_refused(result: dict[str, Any], named: list[str], others: list[str]) -> None:
    """The flow stopped, saying the rooms cannot be read and naming exactly the damaged ones.

    The text a person reads is the strings file's, with the flow's own placeholders.
    """
    assert result["type"] is FlowResultType.ABORT, result
    reason = "room_record_unreadable" if named else "rooms_unreadable"
    assert result["reason"] == reason, result
    text = json.loads(STRINGS.read_text(encoding="utf-8"))["config"]["abort"][reason]
    shown = text.format(**(result["description_placeholders"] or {}))
    assert "cannot be read" in shown, shown
    assert "nothing" in shown and "no entity" in shown, shown
    assert all(repr(rid) in shown for rid in named), shown
    assert not any(repr(rid) in shown for rid in others), shown


def _home_assistant_refused(result: dict[str, Any]) -> bool:
    """Whether Home Assistant itself stopped the flow because the entry is not migrated.

    From 2027.1 it lets no flow write an entry whose migration has not run, and aborts
    with its own ``entry_not_migrated``. Up to 2026.11 it opens the flow on such an entry,
    so there the refusal has to be this integration's.
    """
    return (result["type"], result.get("reason"), result.get("translation_domain")) == (
        FlowResultType.ABORT, "entry_not_migrated", "homeassistant",
    )


@pytest.mark.parametrize(
    ("damage", "value", "named"), RECORD_DAMAGE + ROOMS_DAMAGE, ids=RECORD_IDS + ROOMS_IDS
)
@pytest.mark.parametrize("dialog", ["opened-after", "open-at-the-review"])
async def test_reconfigure_refuses_an_entry_with_a_room_it_cannot_read_and_writes_nothing(
    hass: HomeAssistant, damage: Any, value: Any, named: str | None, dialog: str
) -> None:
    """Reconfigure saved on an entry the start refused, with the rooms it shows left as they are.

    Saved, the entry would hold only the rooms that could be read, and the next start would
    remove the records of the one that could not. Reconfigure stops instead: when it is
    opened on such an entry, and at Save and finish when the damage arrived while the
    dialog was open at the review.
    """
    entry = await _loaded(hass)
    _personalize(hass, entry, DAMAGED)
    intact = deepcopy(dict(entry.data))
    damaged = damage(intact, value)
    readable = [
        room for rid, room in intact["rooms"].items()
        if isinstance(damaged["rooms"], dict) and isinstance(damaged["rooms"][rid], dict)
    ]

    async def _damage() -> None:
        hass.config_entries.async_update_entry(entry, data=deepcopy(damaged))
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.SETUP_ERROR

    records, devices = _records(hass, entry), _devices(hass, entry)
    assert len(_of_room(records, entry, DAMAGED)) == ROOM_RECORDS
    if dialog == "opened-after":
        await _damage()
        events = _registry_events(hass)
        # What the screen offers: the rooms that can be read, or none, and then a person
        # picks the heads they know the entry has.
        result, shown = await _ask_reconfigure_to_save(
            hass, entry, readable or list(intact["rooms"].values())
        )
        assert shown == [], "Reconfigure opened on an entry whose rooms it cannot read"
    else:
        events = _registry_events(hass)
        result, shown = await _ask_reconfigure_to_save(
            hass, entry, list(intact["rooms"].values()), at_the_review=_damage
        )
        assert shown[-1] == "reconfigure_review", shown
    stored = (deepcopy(dict(entry.data)), deepcopy(dict(entry.options)), entry.title, entry.unique_id)

    _assert_refused(
        result, [named] if named else [], [rid for rid, _ in ROOMS if rid != named]
    )
    assert stored[0] == damaged
    assert "retired_room_ids" not in entry.data
    assert entry.state is ConfigEntryState.SETUP_ERROR

    # The next start finds the entry as the damage left it and removes nothing.
    assert not await _restart(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert (dict(entry.data), dict(entry.options), entry.title, entry.unique_id) == stored
    assert events == []
    assert _records(hass, entry) == records
    assert _devices(hass, entry) == devices

    # The record put back, the entry is what it was, and Reconfigure opens on it again.
    hass.config_entries.async_update_entry(entry, data=deepcopy(intact))
    assert await _restart(hass, entry)
    assert [zone.room_id for zone in entry.runtime_data.zones] == [rid for rid, _ in ROOMS]
    assert events == []
    assert _records(hass, entry) == records
    result, shown = await _ask_reconfigure_to_save(hass, entry, list(intact["rooms"].values()))
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "reconfigure_successful"
    assert shown == [
        "reconfigure", "reconfigure_rooms", "reconfigure_sensors", "reconfigure_review",
    ]
    assert dict(entry.data) == {**intact, "notify_service": None}
    assert _records(hass, entry) == records


async def test_reconfigure_after_the_upgrade_of_a_v2_3_entry_with_a_room_it_cannot_read(
    hass: HomeAssistant, hass_storage: dict[str, Any]
) -> None:
    """A three-room v2.3 install whose second stored room is a text, upgraded, then reconfigured.

    The start migrates the entry whole and refuses it. Reconfigure submitted with the two
    rooms that can be read must not save them as the entry's rooms: all 24 records are
    still there after the next start.
    """
    saved = _case("reordered_before", reconfigurable=True)
    zones = saved["entry"]["data"]["zones"]
    readable = [deepcopy(zones[0]), deepcopy(zones[2])]
    zones[1] = "not a room"
    entry = _install(hass, hass_storage, saved)
    _personalize(hass, entry, "secondary")
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert (entry.version, entry.minor_version) == (3, 1)
    stored = (deepcopy(dict(entry.data)), deepcopy(dict(entry.options)), entry.title, entry.unique_id)
    assert stored[0]["rooms"]["secondary"] == "not a room"
    records, devices = _records(hass, entry), _devices(hass, entry)
    assert len(records) == 24
    events = _registry_events(hass)

    result, shown = await _ask_reconfigure_to_save(hass, entry, readable)

    _assert_refused(result, ["secondary"], ["primary", "zone_3"])
    assert shown == []
    assert (dict(entry.data), dict(entry.options), entry.title, entry.unique_id) == stored
    assert not await _restart(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert (dict(entry.data), dict(entry.options), entry.title, entry.unique_id) == stored
    assert events == []
    assert _records(hass, entry) == records
    assert _devices(hass, entry) == devices


@pytest.mark.parametrize("value", [
    "not rooms", 42, {"primary": {"name": "Room A", "climate": "climate.head_1"}}, "", {}, 0,
], ids=["text", "number", "mapping", "empty-text", "empty-mapping", "zero"])
async def test_reconfigure_refuses_an_older_entry_whose_rooms_are_no_list_and_writes_nothing(
    hass: HomeAssistant, hass_storage: dict[str, Any], value: Any
) -> None:
    """The entry the migration refused. Reconfigure reads no room from it, so a person
    would pick its heads again and save them as new rooms; the migration would then pass,
    and the start would remove the records of all three rooms the entry had."""
    saved = _case("reordered_before", reconfigurable=True)
    rooms = deepcopy(saved["entry"]["data"]["zones"])
    saved["entry"]["data"]["zones"] = value
    entry = _install(hass, hass_storage, saved)
    _personalize(hass, entry, "secondary")
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.MIGRATION_ERROR
    stored = (deepcopy(dict(entry.data)), deepcopy(dict(entry.options)), entry.title, entry.unique_id)
    records, devices = _records(hass, entry), _devices(hass, entry)
    assert len(records) == 24
    events = _registry_events(hass)

    result, shown = await _ask_reconfigure_to_save(hass, entry, rooms)

    if not _home_assistant_refused(result):
        _assert_refused(result, [], ["primary", "secondary", "zone_3"])
    assert shown == []
    assert (dict(entry.data), dict(entry.options), entry.title, entry.unique_id) == stored
    assert not await _restart(hass, entry)
    assert entry.state is ConfigEntryState.MIGRATION_ERROR
    assert (entry.version, entry.minor_version) == (2, 3)
    assert (dict(entry.data), dict(entry.options), entry.title, entry.unique_id) == stored
    assert events == []
    assert _records(hass, entry) == records
    assert _devices(hass, entry) == devices


@pytest.mark.parametrize(("damaged", "named"), [
    (lambda zones: [zones[0], "not a room", zones[2]], ["secondary"]),
    (lambda zones: "not rooms", []),
], ids=["record", "rooms"])
async def test_reconfigure_of_an_entry_no_start_has_migrated_damaged_at_the_review_writes_nothing(
    hass: HomeAssistant, hass_storage: dict[str, Any], damaged: Callable[[list[Any]], Any],
    named: list[str],
) -> None:
    """A disabled v2.3 entry whose stored rooms are damaged while Reconfigure waits at the review.

    The save migrates an entry no start has migrated before it writes it. It reads every
    stored room first, so a save it refuses leaves the entry as it is stored, at v2.3: no
    step of the migration is written either.
    """
    saved = _case("reordered_before", reconfigurable=True)
    saved["entry"]["disabled_by"] = ConfigEntryDisabler.USER
    zones = deepcopy(saved["entry"]["data"]["zones"])
    entry = _install(hass, hass_storage, saved)
    await hass.async_block_till_done()
    records, devices = _records(hass, entry), _devices(hass, entry)
    assert len(records) == 24
    events = _registry_events(hass)

    async def damage() -> None:
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, "zones": damaged(deepcopy(zones))}
        )

    result, shown = await _ask_reconfigure_to_save(hass, entry, zones, damage)

    if shown:
        assert shown == [
            "reconfigure", "reconfigure_rooms", "reconfigure_sensors", "reconfigure_review",
        ]
        _assert_refused(result, named, [rid for rid in ("primary", "secondary", "zone_3") if rid not in named])
        assert entry.data["zones"] == damaged(zones)
    else:
        # Home Assistant 2027.1 opens no flow on a disabled entry.
        assert (result["type"], result["reason"], result.get("translation_domain")) == (
            FlowResultType.ABORT, "entry_disabled", "homeassistant",
        ), result
        assert entry.data["zones"] == zones
    assert (entry.version, entry.minor_version) == (2, 3)
    assert {key: value for key, value in entry.data.items() if key != "zones"} == {
        key: value for key, value in saved["entry"]["data"].items() if key != "zones"
    }
    assert dict(entry.options) == saved["entry"]["options"]
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert events == []
    assert _records(hass, entry) == records
    assert _devices(hass, entry) == devices


@pytest.mark.parametrize(("order", "shown_as"), [
    (["zone_3"], ["zone_3", "primary", "r_4e8a9c12"]),
    ("zone_3", ["primary", "r_4e8a9c12", "zone_3"]),
], ids=["short", "text"])
async def test_reconfigure_of_an_entry_with_a_damaged_priority_order_keeps_every_room(
    hass: HomeAssistant, order: Any, shown_as: list[str]
) -> None:
    """The control. A damaged order hides no room, so Reconfigure opens with all three,
    and saving them as shown stores every room under its id and retires none."""
    entry = await _loaded(hass)
    _personalize(hass, entry, DAMAGED)
    hass.config_entries.async_update_entry(entry, data={**entry.data, "priority_order": order})
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    rooms = deepcopy(dict(entry.data["rooms"]))
    records = _records(hass, entry)
    events = _registry_events(hass)

    flow = hass.config_entries.flow
    opened = await flow.async_init(
        DOMAIN, context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
    )
    assert opened["type"] is FlowResultType.FORM, opened
    assert prefilled(opened)["heads"] == [rooms[rid]["climate"] for rid in shown_as]
    flow.async_abort(opened["flow_id"])
    result, _ = await _ask_reconfigure_to_save(hass, entry, [rooms[rid] for rid in shown_as])

    assert result["type"] is FlowResultType.ABORT and result["reason"] == "reconfigure_successful"
    assert entry.data["rooms"] == rooms
    assert entry.data["priority_order"] == shown_as
    assert "retired_room_ids" not in entry.data
    assert entry.state is ConfigEntryState.LOADED
    assert [zone.room_id for zone in entry.runtime_data.zones] == shown_as
    assert events == []
    assert _records(hass, entry) == records


@pytest.mark.parametrize(("damage", "value", "named"), RECORD_DAMAGE, ids=RECORD_IDS)
async def test_configure_saves_on_an_entry_with_a_damaged_record_leave_the_record_where_it_is(
    hass: HomeAssistant, damage: Any, value: Any, named: str
) -> None:
    """The control for Configure. A page saves its own settings, and a room page its own
    room; the damaged record stays under its id in its place, so the entry is still
    refused and no record is removed."""
    entry = await _loaded(hass)
    _personalize(hass, entry, DAMAGED)
    intact = deepcopy(dict(entry.data))
    damaged = damage(intact, value)
    hass.config_entries.async_update_entry(entry, data=deepcopy(damaged))
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    records = _records(hass, entry)
    events = _registry_events(hass)

    result = await save_options(hass, entry, {"finish_wait": 45})
    assert result["type"] is FlowResultType.CREATE_ENTRY, result
    await hass.async_block_till_done()
    page = await open_options_page(hass, entry, "room_1")
    result = await submit(hass.config_entries.options, page, {**prefilled(page), "floor_low": 52})
    assert result["type"] is FlowResultType.CREATE_ENTRY, result
    await hass.async_block_till_done()

    assert entry.options["finish_wait"] == 45
    assert dict(entry.data) == {
        **damaged, "rooms": {**damaged["rooms"], "primary": {**intact["rooms"]["primary"], "floor_low": 52}},
    }
    assert list(entry.data["rooms"]) == [rid for rid, _ in ROOMS]
    assert not await _restart(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert entry.reason and repr(named) in entry.reason, entry.reason
    assert events == []
    assert _records(hass, entry) == records


@pytest.mark.parametrize(("damage", "value", "named"), ROOMS_DAMAGE, ids=ROOMS_IDS)
async def test_configure_offers_nothing_to_save_on_an_entry_whose_rooms_cannot_be_read(
    hass: HomeAssistant, damage: Any, value: Any, named: None
) -> None:
    """The control for Configure when no room can be read: it shows a form with no field,
    and submitting it writes nothing."""
    entry = await _loaded(hass)
    damaged = damage(deepcopy(dict(entry.data)), value)
    hass.config_entries.async_update_entry(entry, data=deepcopy(damaged))
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    options = deepcopy(dict(entry.options))
    records = _records(hass, entry)
    events = _registry_events(hass)

    manager = hass.config_entries.options
    result = await manager.async_init(entry.entry_id)
    for _ in range(2):
        assert result["type"] is FlowResultType.FORM, result
        assert result["errors"] and not result["data_schema"].schema, result
        result = await manager.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()

    assert (dict(entry.data), dict(entry.options)) == (damaged, options)
    assert not await _restart(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert events == []
    assert _records(hass, entry) == records


@pytest.mark.parametrize("value", ["not rooms", {}], ids=["text", "empty-mapping"])
async def test_configure_offers_nothing_to_save_on_an_older_entry_whose_rooms_are_no_list(
    hass: HomeAssistant, hass_storage: dict[str, Any], value: Any
) -> None:
    """The same control on the entry the migration refused: a save from Configure would
    write the entry without the value, and it is not offered one. Home Assistant 2027.1
    does not open Configure on such an entry at all."""
    saved = _case("reordered_before", reconfigurable=True)
    saved["entry"]["data"]["zones"] = value
    entry = _install(hass, hass_storage, saved)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.MIGRATION_ERROR
    stored = (deepcopy(dict(entry.data)), deepcopy(dict(entry.options)))
    records = _records(hass, entry)
    events = _registry_events(hass)

    manager = hass.config_entries.options
    result = await manager.async_init(entry.entry_id)
    for _ in range(0 if _home_assistant_refused(result) else 2):
        assert result["type"] is FlowResultType.FORM, result
        assert result["errors"] and not result["data_schema"].schema, result
        result = await manager.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()

    assert (dict(entry.data), dict(entry.options)) == stored
    assert not await _restart(hass, entry)
    assert entry.state is ConfigEntryState.MIGRATION_ERROR
    assert (dict(entry.data), dict(entry.options)) == stored
    assert events == []
    assert _records(hass, entry) == records


def _entry(data: dict[str, Any], options: dict[str, Any] | None = None) -> Any:
    return SimpleNamespace(data=data, options=options or {})


@pytest.mark.parametrize(("data", "named"), [
    ({"rooms": {"primary": ROOM, "secondary": "not a room"}}, ["secondary"]),
    ({"rooms": {"secondary": None, "primary": ROOM, "zone_3": 42}}, ["secondary", "zone_3"]),
    ({"rooms": {"primary": ROOM, 2: ROOM}}, [2]),
    ({"rooms": "not rooms"}, []),
    ({"rooms": None}, []),
    # Not migrated yet: a list entry v2.3 stored, read under the ids the places give.
    ({"zones": [ROOM, "not a room", ROOM]}, ["secondary"]),
    ({"zones": [None, ROOM]}, ["primary"]),
    ({"zones": "not rooms"}, []),
    ({"zones": {"primary": ROOM}}, []),
    ({"zones": 0}, []),
], ids=[
    "record", "two-records", "key", "rooms-text", "rooms-none",
    "v2-record", "v2-first-record", "v2-text", "v2-mapping", "v2-zero",
])
def test_the_stored_rooms_of_an_entry_are_every_room_or_an_error_naming_the_damaged_ones(
    data: dict[str, Any], named: list[Any]
) -> None:
    """The reader a step uses when what it is not given is removed: migrated entry or not."""
    with pytest.raises(UnreadableRooms, match="cannot be read") as refusal:
        entry_rooms(_entry(data))
    assert list(refusal.value.room_ids) == named
    assert all(repr(rid) in str(refusal.value) for rid in named)
    if not named:
        assert str(refusal.value) == "The rooms this entry stores cannot be read."


V1 = {
    "primary_climate": "climate.head_1", "primary_sensor": "sensor.room_a_temp",
    "secondary_climate": "climate.head_2", "secondary_sensor": "sensor.room_b_temp",
}


@pytest.mark.parametrize(("data", "options", "ids"), [
    ({}, {}, []),
    ({"rooms": {}}, {}, []),
    ({"zones": None}, {}, []),
    ({"zones": []}, {}, []),
    ({"rooms": {"r_4e8a9c12": ROOM, "primary": ROOM}}, {}, ["r_4e8a9c12", "primary"]),
    (
        {"rooms": {"r_4e8a9c12": ROOM, "primary": ROOM, "zone_3": ROOM}, "priority_order": ["zone_3"]},
        {}, ["zone_3", "r_4e8a9c12", "primary"],
    ),
    ({"zones": [ROOM, ROOM, ROOM]}, {}, ["primary", "secondary", "zone_3"]),
    ({"zones": [ROOM]}, {"zones": [ROOM, ROOM]}, ["primary", "secondary"]),
    ({**V1, "zones": ""}, {}, ["primary", "secondary"]),
    ({"rooms": {"primary": ROOM}, "zones": "left behind"}, {}, ["primary"]),
], ids=[
    "nothing", "no-rooms", "v2-none", "v2-empty", "rooms", "short-order", "v2-list",
    "v2-options", "v1-flat", "rooms-beside",
])
def test_the_stored_rooms_of_an_entry_that_can_be_read_are_all_there_in_order(
    data: dict[str, Any], options: dict[str, Any], ids: list[str]
) -> None:
    """The control: no room is not a damaged room, and a damaged order hides none."""
    rooms = entry_rooms(_entry(data, options))
    assert [room["id"] for room in rooms] == ids
    assert all(room["climate"] for room in rooms)
