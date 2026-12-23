"""A downgrade from entry v3.1: the release before it refuses the entry and touches nothing.

Run from a checkout of a release that stores entry v2.3, with this file copied into its
tests/ directory. It was run on tag v3.23.0, on a49082f (main at the merge of the
one-write-per-head series) and on 5995d66 (the last commit on main before entry v3.1):

    git worktree add /tmp/mxz-prev v3.23.0
    cp tests/fixtures/migration/downgrade_check_on_prev_release.py /tmp/mxz-prev/tests/
    cd /tmp/mxz-prev && MXZ_FIXTURES=$OLDPWD/tests/fixtures/migration \\
        python -m pytest -p no:cacheprovider -q tests/downgrade_check_on_prev_release.py

Three things are checked on the older release.

1. It does not load an entry this repository has migrated. Each entry in migrated_v3/,
   the sanitized install as its migration leaves it, and that install after a reorder
   and an added room, ends in a migration error. Its data, its options, every registry
   record, the device, each store and the heads are as they were.
2. The control: the sanitized install's two migrated entries one minor version above the
   older release's own, which it accepts. It finds no zones list in them and removes
   every room's registry records. The major version is what stops it before that, and
   the control shows that check 1 would see the damage.
3. It still loads what it saved itself: each entry in migrated/ (v2.3) and the sanitized
   install as saved load and command a head. A person who restores the backup taken
   before the upgrade is back on these.

What this repository's migration leaves is held to its code by
tests/test_room_id_migration.py: the entries in migrated_v3/ as committed, and the
sanitized install as its zones under the ids their places gave. Every head, sensor and
room is invented.
"""

from __future__ import annotations

import json
import os
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest
from homeassistant.components.climate import ClimateEntityFeature
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_CALL_SERVICE
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util.unit_system import METRIC_SYSTEM, US_CUSTOMARY_SYSTEM

from custom_components.mxz_coordinator.const import DOMAIN
from tests.ha_test import MockConfigEntry, async_mock_service, mock_restore_cache
from tests.test_drive import _eid, _recompute

SAVED = Path(os.environ["MXZ_FIXTURES"])
NAMES = ("saved_by_2_20_0", "saved_by_3_22_0_fahrenheit", "saved_by_3_22_0_switched_to_celsius")
HEAD_SERVICES = ("set_hvac_mode", "set_temperature", "set_fan_mode", "turn_off", "turn_on")
# unique_id suffix -> entity domain, for the records every room and every entry has.
ROOM_RECORDS = {
    "target": "number", "drift": "number", "drift_follow_global": "button",
    "enable": "switch", "fan_auto": "switch", "thermostat": "climate",
}
ENTRY_RECORDS = {
    "coordinator_enable": "switch", "eco_idle": "switch", "heat_lockout": "switch",
    "cool_lockout": "switch", "shared_mode": "select", "plan": "sensor",
}


def _slot(index: int) -> str:
    """The id a room's place gave it up to entry v2.3."""
    return ("primary", "secondary")[index] if index < 2 else f"zone_{index + 1}"


def _entry(saved: dict[str, Any]) -> dict[str, Any]:
    """What a config entry stores, from a saved one."""
    return {key: saved[key] for key in ("title", "unique_id", "version", "minor_version", "data", "options")}


def _saved_entry(name: str) -> dict[str, Any]:
    """One of the committed config entries: migrated/ is v2.3, migrated_v3/ is v3.1."""
    return _entry(json.loads((SAVED / f"{name}.json").read_text()))


def _sanitized_install() -> dict[str, Any]:
    """The install Home Assistant saved on 3.23.0: a v2.3 entry, its records and its stores."""
    return json.loads((SAVED / "room_ids" / "sanitized_install_v2_3.json").read_text())


def _migrated(entry: dict[str, Any]) -> dict[str, Any]:
    """A v2.3 entry as this repository's migration leaves it: v3.1, each room under its id."""
    data = deepcopy(entry["data"])
    zones = data.pop("zones")
    data["rooms"] = {_slot(i): {**zone, "id": _slot(i)} for i, zone in enumerate(zones)}
    data["priority_order"] = [_slot(i) for i in range(len(zones))]
    return {**entry, "data": data, "version": 3, "minor_version": 1}


def _reordered_with_a_new_room(entry: dict[str, Any]) -> dict[str, Any]:
    """A v3.1 entry after its last room moved to the top and a room was added.

    What Reconfigure on entry v3.1 stores: the order changes and no room's id does, and
    the new room gets an id no place ever gave.
    """
    data = deepcopy(entry["data"])
    order = data["priority_order"]
    new = "r_0a1b2c3d"
    data["rooms"][new] = {
        "id": new, "name": "Room Z", "climate": "climate.head_26", "sensor": "sensor.room_z_temp",
    }
    data["priority_order"] = [order[-1], *order[:-1], new]
    heads = [data["rooms"][rid]["climate"] for rid in data["priority_order"]]
    return {**entry, "data": data, "unique_id": "|".join(heads)}


def _rooms(entry: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """An entry's rooms in priority order with their ids, from any layout it is stored in."""
    data = entry["data"]
    if "rooms" in data:
        return [(rid, data["rooms"][rid]) for rid in data["priority_order"]]
    zones = data.get("zones") or [
        {"climate": data[f"{slot}_climate"], "sensor": data[f"{slot}_sensor"]}
        for slot in ("primary", "secondary")
    ]
    return [(_slot(i), zone) for i, zone in enumerate(zones)]


def _records_of(entry: dict[str, Any]) -> list[tuple[str, str, str]]:
    """The records an entry's rooms own: (entity domain, unique_id key, object id)."""
    rows = [(domain, key, f"mxz_{key}") for key, domain in ENTRY_RECORDS.items()]
    for rid, room in _rooms(entry):
        name = room["climate"].split(".")[1]
        rows += [(domain, f"{rid}_{key}", f"mxz_{name}_{key}") for key, domain in ROOM_RECORDS.items()]
    return rows


def _household(hass: HomeAssistant, entry: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """Every head and sensor the entry names, each head off and each room at its target."""
    rooms = _rooms(entry)
    celsius = {**entry["data"], **entry["options"]}.get("saved_temp_unit") == "°C"
    hass.config.units = METRIC_SYSTEM if celsius else US_CUSTOMARY_SYSTEM
    unit = "°C" if celsius else "°F"
    for _, room in rooms:
        hass.states.async_set(room["climate"], "off", {
            "hvac_modes": ["off", "cool", "heat", "fan_only", "dry"],
            "supported_features": int(ClimateEntityFeature.FAN_MODE | ClimateEntityFeature.TARGET_TEMPERATURE),
            "fan_modes": ["auto", "quiet", "low", "medium", "middle", "high"],
            "temperature": 21 if celsius else 70, "min_temp": 16 if celsius else 61,
            "max_temp": 31 if celsius else 88,
        })
        hass.states.async_set(
            room["sensor"], "21" if celsius else "70",
            {"device_class": "temperature", "unit_of_measurement": unit},
        )
    return rooms


def _install(
    hass: HomeAssistant, hass_storage: dict[str, Any], entry: dict[str, Any],
    records: list[tuple[str, str, str]], stores: dict[str, Any],
) -> MockConfigEntry:
    """An entry in Home Assistant with its registry records, its device and its stores."""
    mock_restore_cache(hass, ())
    _household(hass, entry)
    installed = MockConfigEntry(domain=DOMAIN, entry_id="mxz_entry_01", **deepcopy(entry))
    installed.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=installed.entry_id, identifiers={(DOMAIN, installed.entry_id)},
        name="MXZ Coordinator", manufacturer="MXZ Coordinator",
    )
    registry = er.async_get(hass)
    for domain, key, object_id in records:
        registry.async_get_or_create(
            domain, DOMAIN, f"{installed.entry_id}_{key}", config_entry=installed,
            device_id=device.id, suggested_object_id=object_id,
        )
    for name, record in stores.items():
        key = f"{DOMAIN}.{installed.entry_id}.{name}"
        hass_storage[key] = {"version": 1, "minor_version": 1, "key": key, "data": deepcopy(record)}
    return installed


def _fixture_records(install: dict[str, Any]) -> list[tuple[str, str, str]]:
    """The sanitized install's own records, each under the entity id it was saved with."""
    prefix = install["entry"]["entry_id"] + "_"
    return [
        (row["domain"], row["unique_id"].removeprefix(prefix), row["entity_id"].split(".")[1])
        for row in install["entities"]
    ]


def _fixture_stores(install: dict[str, Any]) -> dict[str, Any]:
    return {name: record for name, record in install["stores"].items() if not name.startswith("core.")}


def _migrated_installs() -> dict[str, tuple[dict[str, Any], list[tuple[str, str, str]], dict[str, Any]]]:
    """Every v3.1 install checked: its entry, the records it owns, and its stores."""
    out = {}
    for name in NAMES:
        entry = _saved_entry(f"migrated_v3/{name}")
        out[name] = (entry, _records_of(entry), {})
    install = _sanitized_install()
    migrated = _migrated(_entry(install["entry"]))
    out["sanitized_install"] = (migrated, _fixture_records(install), _fixture_stores(install))
    grown = _reordered_with_a_new_room(migrated)
    new_room = [row for row in _records_of(grown) if row[1].startswith("r_")]
    assert len(new_room) == len(ROOM_RECORDS)
    out["sanitized_install_reordered_with_a_new_room"] = (
        grown, _fixture_records(install) + new_room, _fixture_stores(install),
    )
    return out


MIGRATED = _migrated_installs()


def _held(hass: HomeAssistant, hass_storage: dict[str, Any], entry: MockConfigEntry) -> dict[str, Any]:
    """Everything a start of the older release could change, for an exact comparison."""
    registry = er.async_get(hass)
    return {
        "entry": (
            entry.version, entry.minor_version, deepcopy(dict(entry.data)),
            deepcopy(dict(entry.options)), entry.title, entry.unique_id,
        ),
        "records": {
            record.entity_id: record
            for record in er.async_entries_for_config_entry(registry, entry.entry_id)
        },
        "devices": dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id),
        "stores": deepcopy({key: value for key, value in hass_storage.items() if key.startswith(DOMAIN)}),
        "states": {state.entity_id: (state.state, dict(state.attributes)) for state in hass.states.async_all()},
    }


def _watch(hass: HomeAssistant) -> tuple[list[Any], list[tuple[str, Any]]]:
    """Registry events and head commands from here on.

    A head command is any call of a climate service, read from the bus, so it is seen
    whether the services are the ones registered here or the ones a setup registers.
    """
    events: list[Any] = []
    for event in (er.EVENT_ENTITY_REGISTRY_UPDATED, dr.EVENT_DEVICE_REGISTRY_UPDATED):
        hass.bus.async_listen(event, events.append)
    for service in HEAD_SERVICES:
        if not hass.services.has_service("climate", service):
            async_mock_service(hass, "climate", service)
    sent: list[tuple[str, Any]] = []

    @callback
    def head_command(event: Event) -> None:
        if event.data["domain"] == "climate":
            sent.append((event.data["service"], event.data["service_data"].get("entity_id")))

    hass.bus.async_listen(EVENT_CALL_SERVICE, head_command)
    return events, sent


@pytest.mark.parametrize("name", MIGRATED)
async def test_the_older_release_refuses_a_migrated_entry_and_touches_nothing(
    hass: HomeAssistant, hass_storage: dict[str, Any], name: str
) -> None:
    saved, records, stores = MIGRATED[name]
    assert (saved["version"], saved["minor_version"]) == (3, 1) and "zones" not in saved["data"]
    entry = _install(hass, hass_storage, saved, records, stores)
    await hass.async_block_till_done()
    before = _held(hass, hass_storage, entry)
    assert len(before["records"]) == len(records) and len(before["devices"]) == 1
    events, sent = _watch(hass)

    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.MIGRATION_ERROR
    assert _held(hass, hass_storage, entry) == before
    assert events == []
    assert sent == []
    assert getattr(entry, "runtime_data", None) is None


@pytest.mark.parametrize("name", ["sanitized_install", "sanitized_install_reordered_with_a_new_room"])
async def test_control_a_minor_version_the_older_release_accepts_loses_records(
    hass: HomeAssistant, hass_storage: dict[str, Any], name: str
) -> None:
    """The same entry at v2.4: the older release loads it, finds no zones list, and removes
    every room's registry records. The major version is what stops it before this."""
    saved, records, stores = MIGRATED[name]
    entry = _install(hass, hass_storage, {**saved, "version": 2, "minor_version": 4}, records, stores)
    await hass.async_block_till_done()
    before = _held(hass, hass_storage, entry)
    events, _ = _watch(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is not ConfigEntryState.MIGRATION_ERROR
    after = _held(hass, hass_storage, entry)
    rooms = {rid for rid, _ in _rooms(saved)}
    lost = {
        record.unique_id for entity_id, record in before["records"].items()
        if entity_id not in after["records"]
    }
    owned = {
        record.unique_id for record in before["records"].values()
        if record.unique_id.removeprefix(entry.entry_id + "_").startswith(tuple(f"{rid}_" for rid in rooms))
    }
    assert owned and lost == owned
    assert {event.data["action"] for event in events} >= {"remove"}


def _v2_3_installs() -> dict[str, tuple[dict[str, Any], list[tuple[str, str, str]], dict[str, Any]]]:
    """Every v2.3 install checked, as it was before the upgrade."""
    out = {}
    for name in NAMES:
        entry = _saved_entry(f"migrated/{name}")
        out[name] = (entry, _records_of(entry), {})
    install = _sanitized_install()
    out["sanitized_install"] = (
        _entry(install["entry"]), _fixture_records(install), _fixture_stores(install),
    )
    return out


SAVED_V2_3 = _v2_3_installs()


@pytest.mark.parametrize("name", SAVED_V2_3)
async def test_the_older_release_loads_what_it_saved(
    hass: HomeAssistant, hass_storage: dict[str, Any], freezer: Any, name: str
) -> None:
    """The entry as it was before the upgrade (the backup): loaded, unchanged, and in control."""
    saved, records, stores = SAVED_V2_3[name]
    assert (saved["version"], saved["minor_version"]) == (2, 3)
    if "room_state" in stores:
        freezer.move_to("2026-11-20 18:10:00+00:00")  # ten minutes after the store was saved
    entry = _install(hass, hass_storage, saved, records, stores)
    await hass.async_block_till_done()
    before = _held(hass, hass_storage, entry)
    events, sent = _watch(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    after = _held(hass, hass_storage, entry)
    assert after["entry"] == before["entry"]
    # Every record is still its room's, under the id and unique_id it had. The release
    # may add the records of a dual-setpoint or door/window room, which no list here has.
    assert {e: (after["records"][e].id, after["records"][e].unique_id) for e in before["records"]} == {
        e: (r.id, r.unique_id) for e, r in before["records"].items()
    }
    assert "remove" not in {event.data["action"] for event in events}
    rooms = _rooms(saved)
    assert [(zone.slug, zone.climate_id) for zone in entry.runtime_data.zones] == [
        (rid, room["climate"]) for rid, room in rooms
    ]
    # The first room is cold: with it and the Coordinator on, its head is told to heat.
    celsius = hass.config.units is METRIC_SYSTEM
    hass.states.async_set(
        rooms[0][1]["sensor"], "15" if celsius else "58",
        {"device_class": "temperature", "unit_of_measurement": "°C" if celsius else "°F"},
    )
    for suffix in ("_coordinator_enable", "_primary_enable"):
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": _eid(hass, entry, suffix)}, blocking=True
        )
    await _recompute(hass, entry)
    await hass.async_block_till_done()
    head = rooms[0][1]["climate"]
    assert {("set_temperature", head), ("set_hvac_mode", head)} & set(sent), sent
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
