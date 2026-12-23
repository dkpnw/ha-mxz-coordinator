"""Permanent room keys and the portable registry fixtures used to test migration."""

import json
import re
import subprocess
import sys
from copy import deepcopy
from pathlib import Path
from types import MappingProxyType
from unittest.mock import Mock

import pytest
from homeassistant.components.climate import const as climate_const
from homeassistant.const import EntityCategory
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import label_registry as lr
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from custom_components.mxz_coordinator import room_ids
from custom_components.mxz_coordinator.const import MAX_ZONES
from tests.ha_test import MockConfigEntry, common


def test_mint_skips_active_retired_and_registry_ids(monkeypatch):
    tokens = Mock(side_effect=["00000001", "00000002", "00000003", "abcd1234"])
    monkeypatch.setattr("secrets.token_hex", tokens)
    assert room_ids.mint_room_id(
        iter(["primary", "r_00000001"]), ["r_00000002"], {"r_00000003"}
    ) == "r_abcd1234"
    assert [call.args for call in tokens.call_args_list] == [(4,)] * 4
    assert room_ids.mint_room_id([], token_hex=lambda n: "ff" * n) == "r_ffffffff"


@pytest.mark.parametrize("value", [
    "primary", "secondary", "zone_3", "zone_9", "zone_10", "zone_200", "r_012aef89",
])
def test_valid_id(value):
    assert room_ids.is_valid_room_id(value)


@pytest.mark.parametrize("value", [
    None, 1, [], "", "zone_1", "zone_2", "zone_03", "zone_3١", "primary\n",
    "reordering_0", "r_0000000", "r_000000000", "r_abcdefg0", "r_ABCD0123",
])
def test_invalid_id(value):
    assert not room_ids.is_valid_room_id(value)


def test_convert_zones_keeps_slots_and_malformed_values():
    zone = MappingProxyType({"name": "Room A", "id": "wrong"})
    zones = [zone, None, {"climate": "climate.head_3"}, 42]
    result = {
        "rooms": {"primary": {"name": "Room A", "id": "primary"}, "secondary": None,
                  "zone_3": {"id": "zone_3", "climate": "climate.head_3"}, "zone_4": 42},
        "priority_order": ["primary", "secondary", "zone_3", "zone_4"],
    }
    assert room_ids.zones_to_v3(zones) == result
    assert room_ids.migrate_v2_to_v3({"zones": zones, "x": 1}) == {**result, "x": 1}
    assert zone["id"] == "wrong"
    assert room_ids.migrate_v2_to_v3({"zones": []}) == {"rooms": {}, "priority_order": []}
    assert room_ids.migrate_v2_to_v3({"zones": None}) == {}


def test_previous_save_wins_over_obsolete_zones():
    data = {"rooms": {"secondary": {"id": "primary"}, "primary": {}, "zone_3": False},
            "zones": [{}], "priority_order": ["primary", "secondary"],
            "retired_room_ids": ["r_00000001"], "notify_service": None}
    before = deepcopy(data)
    result = room_ids.migrate_v2_to_v3(data)
    assert data == before
    assert result == {
        "rooms": {"secondary": {"id": "secondary"}, "primary": {"id": "primary"}, "zone_3": False},
        "priority_order": ["primary", "secondary"], "retired_room_ids": ["r_00000001"],
        "notify_service": None,
    }
    assert room_ids.migrate_v2_to_v3(result) == result
    del data["priority_order"]
    data["retired_room_ids"] = []
    result = room_ids.migrate_v2_to_v3(data)
    assert result["priority_order"] == ["secondary", "primary", "zone_3"]
    assert "retired_room_ids" not in result


def test_order_repairs_divergence_without_mutating_config(caplog):
    rooms = {"secondary": {"id": "wrong"}, "zone_3": None, "primary": {}, "zone_4": {}}
    conf = {"rooms": rooms, "priority_order": ["primary", [], "unknown", "primary", "zone_3"]}
    expected = ["primary", "secondary", "zone_4"]
    assert list(room_ids.ordered_room_items(conf)) == [(rid, {"id": rid}) for rid in expected]
    for reason in ("duplicate", "unknown", "invalid", "missing"):
        assert reason in caplog.text.lower()
    assert room_ids.ordered_rooms(conf) == [{"id": rid} for rid in expected]
    assert rooms["secondary"]["id"] == "wrong"
    assert rooms["primary"] == {}


@pytest.mark.parametrize("order", [None, "primary", {}, []])
def test_invalid_order_retains_rooms_in_insertion_order(order, caplog):
    assert room_ids.ordered_rooms({"rooms": {"secondary": {}, "primary": {}},
                                   "priority_order": order}) == [{"id": "secondary"}, {"id": "primary"}]
    assert caplog.records
    assert room_ids.ordered_rooms({"rooms": 42}) == []


MIGRATION = Path(__file__).parent / "fixtures" / "migration"
FIXTURES = MIGRATION / "room_ids"
RAW = FIXTURES / "synthetic_storage.json"
# The .storage Home Assistant wrote for an invented install that the real 3.23.0 saved
# (gen_ha_storage_saved_by_3_23_0.py), and the fixture the sanitizer makes of it.
SAVED_STORAGE = FIXTURES / "ha_storage_saved_by_3_23_0.json"
SANITIZED_INSTALL = FIXTURES / "sanitized_install_v2_3.json"
DOMAIN = "mxz_coordinator"


def run_cli(tmp_path, files):
    storage = tmp_path / ".storage"
    storage.mkdir()
    for key, value in files.items():
        (storage / key).write_text(json.dumps(value))
    out = tmp_path / "fixture.json"
    result = subprocess.run(
        [sys.executable, "tools/sanitize_registry_fixture.py", "--in", tmp_path, "--out", out],
        capture_output=True, text=True, check=False,
    )
    assert "FAKE" not in result.stdout + result.stderr
    return result, out


@pytest.fixture
def scrubbed(tmp_path):
    result, out = run_cli(tmp_path, json.loads(RAW.read_text()))
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "1 entry, 1 device, 16 entities, 0 leaks"
    text = out.read_text()
    assert not re.search("quartz|FAKE|context|serial_number|categories|user_id", text, re.IGNORECASE)
    return json.loads(text)


def test_registry_scrub(scrubbed):
    entry = scrubbed["entry"]
    assert entry["unique_id"] == "climate.head_1"
    assert entry["options"] == {"inhibit_entity": "binary_sensor.outdoor_inhibit",
                                "changeover_entity": "select.outdoor_changeover"}
    assert entry["data"]["notify_service"] == "notify.phone"
    zone, = entry["data"]["zones"]
    assert zone == {
        "name": "Room A", "climate": "climate.head_1", "sensor": "sensor.room_a_temp",
        "vane_vertical": "select.head_1_vane_v", "vane_horizontal": "select.head_1_vane_h",
        "stage_sensor": "sensor.head_1_stage", "dual_setpoint": True,
        "safety_priority_entity": "binary_sensor.room_a_safety",
        "comfort_priority_entity": "binary_sensor.room_a_comfort",
        "opening_entity": "binary_sensor.room_a_window", "opening_pause_enable": True,
        "opening_notify_service": "notify.room_a_phone",
    }
    device = scrubbed["device"]
    assert device["identifiers"] == [[DOMAIN, entry["entry_id"]]]
    assert device["area_id"] == "area_1"
    assert device["model"] == "Multi-zone mini-split coordinator"
    assert device["configuration_url"] == "https://github.com/dkpnw/ha-mxz-coordinator#removing"
    target = next(e for e in scrubbed["entities"] if e["translation_key"] == "zone_target")
    assert target["name"] == target["compat_name"] == "Custom Room A target"
    assert target["aliases"] == ["Room A alias 1"]
    assert target["compat_aliases"] == ["Room A compat alias 1"]
    assert target["previous_unique_id"] == entry["entry_id"] + "_secondary_target"
    assert target["area_id"] == device["area_id"]
    assert target["labels"] == ["label_1"]
    assert target["entity_id"] == "number.my_custom_target"
    assert target["original_name"] == target["object_id_base"] == "Room A target"
    assert target["original_name_unprefixed"] is None
    assert target["options"] == {"number": {"display_precision": 1}}
    external = {e["entity_id"]: e for e in scrubbed["external_entities"]}
    assert external["climate.head_1"]["attributes"] == {
        "hvac_modes": ["off", "heat", "cool"], "fan_modes": ["auto", "low", "medium", "high"],
        "min_temp": 60, "max_temp": 86, "target_temp_step": 1, "supported_features": 9,
        "unit_of_measurement": "°F",
    }
    assert external["sensor.room_a_temp"]["state"] == "70"
    assert external["binary_sensor.room_a_window"]["state"] == "off"
    stores = scrubbed["stores"]
    assert stores["mode_change"]["finish_wait_for"] == ["primary"]
    assert stores["openings"]["rooms"]["climate.head_1"]["state"] == "paused"
    state = stores["room_state"]
    assert state["fan"]["climate.head_1"] == {"held": True, "fan_queue": ["low"]}
    assert state["head_write_state"]["climate.head_1"]["confirmed"] == {"temperature": 70}
    record, = stores["core.restore_state"]
    assert record["state"]["entity_id"] == target["entity_id"]
    assert record["entity_registry_id"] == target["id"]
    assert record["state"]["attributes"] == {"friendly_name": "Room A target"}
    assert record["extra_data"] == {"native_value": 71}


def test_the_sanitized_install_is_the_sanitizers_output_for_the_saved_storage(tmp_path):
    """The committed fixture is made by the sanitizer, from the committed storage, and by nothing else.

    The storage is Home Assistant's own serialization, so this is also the sanitizer run
    on registries, a config entry, stores and restore data as a real install holds them.
    Everything the storage names is invented; none of it may reach the fixture.
    """
    raw = SAVED_STORAGE.read_text()
    files = json.loads(raw)
    result, out = run_cli(tmp_path, files)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "1 entry, 1 device, 34 entities, 0 leaks"
    made = out.read_text()
    assert made == SANITIZED_INSTALL.read_text()
    entry, = (e for e in files["core.config_entries"]["data"]["entries"] if e["domain"] == DOMAIN)
    device, = files["core.device_registry"]["data"]["devices"]
    named = [
        "FAKE-GROVE-TOKEN", "grove_cloud", entry["entry_id"], device["id"], "Grove", "Larch",
        "Juniper", "Loft", "Alder", "Cedar", "seasonal", "tablet", "loft_setpoint",
        *(e["id"] for e in files["core.entity_registry"]["data"]["entities"]),
    ]
    assert len(named) == 13 + 38
    for name in named:
        assert name.casefold() in raw.casefold(), name
        assert name.casefold() not in made.casefold(), name


def test_every_name_the_sanitizer_gives_a_named_entity_is_on_the_privacy_list(tmp_path):
    """A person's name on each entity of the synthetic storage, which has one of every kind.

    The sanitizer answers with the room or the device, and the field the unique id ends in.
    Those sixteen, for any room letter, are all the privacy check accepts for a named entity.
    """
    files = json.loads(RAW.read_text())
    named = 0
    for row in files["core.entity_registry"]["data"]["entities"]:
        if row.get("platform") == DOMAIN:
            named += 1
            row["name"], row["compat_name"] = f"FAKE-Name {named}", f"FAKE-Compat {named}"
    result, out = run_cli(tmp_path, files)
    assert result.returncode == 0, result.stderr
    fixture = json.loads(out.read_text())
    written = sorted(row["name"] for row in fixture["entities"])
    assert written == sorted(row["compat_name"] for row in fixture["entities"])
    assert written == sorted(
        [f"Custom Room A {field}" for field in ROOM_FIELDS]
        + [f"Custom MXZ Coordinator {field}" for field in UNIT_FIELDS]
    )
    assert len(written) == named == 16
    check_privacy(fixture)


@pytest.mark.parametrize("failure", ["leak", "ambiguous", "bad_id"])
def test_refuses_unsafe_output(tmp_path, failure):
    files = json.loads(RAW.read_text())
    entries = files["core.config_entries"]["data"]["entries"]
    entry = next(e for e in entries if e["domain"] == DOMAIN)
    if failure == "leak":
        # A source name token also occurs in a generated value, in another case.
        entry["data"]["zones"][0]["name"] = "Quartz pRiMaRy"
    elif failure == "ambiguous":
        entries.append(entry)
    else:
        files["core.entity_registry"]["data"]["entities"][0]["unique_id"] += "_FAKE"
    result, out = run_cli(tmp_path, files)
    assert result.returncode != 0
    assert not out.exists()


_CLIMATE_CAPABILITY_HAS_TEMP_UNIT = hasattr(
    getattr(climate_const, "ClimateEntityCapabilityAttribute", None),
    "TEMPERATURE_UNIT",
)


def seed_registry(hass, fixture):
    entry = MockConfigEntry(**fixture["entry"])
    entry.add_to_hass(hass)
    d = fixture["device"]
    areas = ar.async_get(hass)
    labels = lr.async_get(hass)
    for area_id in (d.get("area_id"), *(row.get("area_id") for row in fixture["entities"])):
        if area_id and areas.async_get_area(area_id) is None:
            assert areas.async_create(area_id).id == area_id
    for label_id in (
        *(d.get("labels") or ()),
        *(lbl for row in fixture["entities"] for lbl in (row.get("labels") or ())),
    ):
        if labels.async_get_label(label_id) is None:
            assert labels.async_create(label_id).label_id == label_id
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={tuple(pair) for pair in d["identifiers"]},
        name=d["name"], manufacturer=d["manufacturer"], model=d["model"],
        configuration_url=d["configuration_url"],
    )
    if d.get("name_by_user") or d.get("area_id"):
        dr.async_get(hass).async_update_device(
            device.id, name_by_user=d["name_by_user"], area_id=d["area_id"])
    registry = er.async_get(hass)
    for row in fixture["entities"]:
        fields = {key: row[key] for key in (
            "capabilities", "entity_category", "has_entity_name", "original_device_class",
            "original_icon", "original_name", "supported_features", "translation_key",
            "unit_of_measurement", "suggested_object_id",
        )}
        if row["domain"] == "climate" and fields["capabilities"] is not None:
            caps = dict(fields["capabilities"])
            if _CLIMATE_CAPABILITY_HAS_TEMP_UNIT:
                caps.setdefault("temperature_unit", hass.config.units.temperature_unit)
            else:
                caps.pop("temperature_unit", None)
            fields["capabilities"] = caps
        if fields["entity_category"]:
            fields["entity_category"] = EntityCategory(fields["entity_category"])
        if hasattr(er.RegistryEntry, "object_id_base"):
            fields["object_id_base"] = row["object_id_base"]
        if hasattr(er.RegistryEntry, "original_unit_of_measurement"):
            fields["original_unit_of_measurement"] = (
                row["original_unit_of_measurement"]
                if "original_unit_of_measurement" in row
                else row["unit_of_measurement"]
            )
        entity = registry.async_get_or_create(
            row["domain"], row["platform"], row["unique_id"], config_entry=entry,
            device_id=device.id, **fields,
        )
        updates = {}
        if entity.entity_id != row["entity_id"]:
            updates["new_entity_id"] = row["entity_id"]
        if row["name"] is not None:
            updates["name"] = row["name"]
        if row["aliases"]:
            updates["aliases"] = row["aliases"] if hasattr(er, "COMPUTED_NAME") else set(row["aliases"])
        if row["area_id"] is not None:
            updates["area_id"] = row["area_id"]
        if row["labels"]:
            updates["labels"] = set(row["labels"])
        if row["icon"] is not None:
            updates["icon"] = row["icon"]
        if row["disabled_by"] is not None:
            updates["disabled_by"] = er.RegistryEntryDisabler(row["disabled_by"])
        if row["hidden_by"] is not None:
            updates["hidden_by"] = er.RegistryEntryHider(row["hidden_by"])
        if updates:
            registry.async_update_entity(entity.entity_id, **updates)
        for domain, options in row["options"].items():
            registry.async_update_entity_options(row["entity_id"], domain, options)
        if row["compat_name"] and hasattr(entity, "compat_name"):
            registry._async_update_entity(row["entity_id"], compat_name=row["compat_name"])
    return entry


async def test_setup_renamed_disabled_custom_prunes_only_orphan(hass):
    fixture = scenario("renamed_disabled_custom")
    hass.config.units = US_CUSTOMARY_SYSTEM
    for state in fixture["external_entities"]:
        hass.states.async_set(state["entity_id"], state["state"], state["attributes"])
    mxz_rows = [row for row in fixture["entities"] if row["platform"] == DOMAIN]
    other_rows = [row for row in fixture["entities"] if row["platform"] != DOMAIN]
    entry = seed_registry(hass, {**fixture, "entities": mxz_rows})
    entries = er.async_get(hass)
    for row in other_rows:
        entries.async_get_or_create(row["domain"], row["platform"], row["unique_id"])
    await hass.async_block_till_done()
    orphan_eid = next(r["entity_id"] for r in mxz_rows if "_reordering_" in r["unique_id"])
    retained = {
        r["entity_id"]: entries.async_get(r["entity_id"])
        for r in mxz_rows
        if "_reordering_" not in r["unique_id"]
    }
    unrelated = {r["entity_id"]: entries.async_get(r["entity_id"]) for r in other_rows}
    events = []
    hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, events.append)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert [(e.data["action"], e.data["entity_id"]) for e in events] == [("remove", orphan_eid)]
    assert entries.async_get(orphan_eid) is None
    assert {eid: entries.async_get(eid) for eid in retained} == retained
    assert {eid: entries.async_get(eid) for eid in unrelated} == unrelated


@pytest.mark.parametrize("case", [
    "scrubbed", "eight_rooms", "reordered_before", "dual_and_opening", "cloud", "generic",
])
async def test_setup_keeps_scrubbed_registries(hass, scrubbed, case):
    if case in ("cloud", "generic"):
        scrubbed = scenario("cloud_and_generic")[int(case == "generic")]
    elif case != "scrubbed":
        scrubbed = scenario(case)
    hass.config.units = US_CUSTOMARY_SYSTEM
    for state in scrubbed["external_entities"]:
        hass.states.async_set(state["entity_id"], state["state"], state["attributes"])
    entry = seed_registry(hass, scrubbed)
    await hass.async_block_till_done()
    devices = dr.async_get(hass)
    before = dr.async_entries_for_config_entry(devices, entry.entry_id)
    assert len(before) == 1
    entries = er.async_get(hass)
    saved = {row["entity_id"]: entries.async_get(row["entity_id"]) for row in scrubbed["entities"]}
    events = []
    for event in (er.EVENT_ENTITY_REGISTRY_UPDATED, dr.EVENT_DEVICE_REGISTRY_UPDATED):
        hass.bus.async_listen(event, events.append)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert events == []
    assert {eid: entries.async_get(eid) for eid in saved} == saved
    assert dr.async_entries_for_config_entry(devices, entry.entry_id) == before
    assert all(hass.states.get(e["entity_id"]) for e in scrubbed["entities"])


async def test_native_registry_round_trip(hass, hass_storage, scrubbed):
    from homeassistant.helpers.json import json_dumps

    seed_registry(hass, scrubbed)
    await hass.async_block_till_done()
    for module in (er, dr):
        registry = module.async_get(hass)
        store = registry._store
        hass_storage[store.key] = {
            "key": store.key, "version": store.version, "minor_version": store.minor_version,
            "data": json.loads(json_dumps(registry._data_to_save())),
        }
    async with common.async_test_home_assistant(load_registries=False) as fresh:
        try:
            if hasattr(dr, "async_setup"):
                dr.async_setup(fresh)
            await dr.async_load(fresh)
            await er.async_load(fresh)
            for row in scrubbed["entities"]:
                loaded = er.async_get(fresh).async_get(row["entity_id"])
                assert loaded.unique_id == row["unique_id"]
                assert loaded.id == er.async_get(hass).async_get(row["entity_id"]).id
                assert dr.async_get(fresh).async_get(loaded.device_id).model == scrubbed["device"]["model"]
        finally:
            await fresh.async_stop(force=True)


def scenario(name):
    return json.loads((FIXTURES / f"{name}_v2_3.json").read_text())


def test_synthetic_scenarios():
    eight = scenario("eight_rooms")
    assert len(eight["entry"]["data"]["zones"]) == 8
    assert {e["unique_id"].split("_thermostat")[0] for e in eight["entities"]
            if e["domain"] == "climate"} == {
        eight["entry"]["entry_id"] + "_" + key
        for key in ("primary", "secondary", "zone_3", "zone_4", "zone_5", "zone_6", "zone_7", "zone_8")
    }
    moved = scenario("reordered_before")
    assert len(moved["entry"]["data"]["zones"]) == 3
    assert any(e["entity_id"] == "climate.mxz_coordinator_room_b_thermostat"
               and e["unique_id"].endswith("_primary_thermostat") for e in moved["entities"])
    custom = scenario("renamed_disabled_custom")
    assert any(e["entity_id"] == "number.my_custom_target" and e["compat_name"] and e["name"]
               and e["area_id"] and e["aliases"] for e in custom["entities"])
    assert any(e.get("disabled_by") == e.get("hidden_by") == "user" for e in custom["entities"])
    assert any(e["unique_id"].endswith("_reordering_0_target") for e in custom["entities"])
    assert any(e["platform"] != DOMAIN for e in custom["entities"])
    dual = scenario("dual_and_opening")
    for suffix in ("target_low", "target_high", "window_override", "paused_open"):
        assert any(e["unique_id"].endswith("_primary_" + suffix) for e in dual["entities"])
    state = dual["stores"]["room_state"]
    assert state["mode"]["finish_wait_for"] == ["primary"]
    assert state["openings"]["rooms"]["climate.head_1"]["state"] == "paused"
    assert state["floor"]["climate.head_2"]["floor_run"]["direction"] == "heat"
    assert state["fan"]["climate.head_1"]["held"]
    cloud, generic = scenario("cloud_and_generic")
    head, = cloud["entry"]["data"]["zones"]
    assert head["head_type"] == "cloud" and head["drive_offset"] and head["write_interval"]
    assert cloud["external_entities"][0]["platform"] == "melcloud"
    other, = generic["entry"]["data"]["zones"]
    assert other["head_type"] == "generic" and other["climate"] != head["climate"]


def test_the_sanitized_install_shows_its_reorder_in_previous_unique_ids():
    """What 3.23.0's reorder left in the sanitized install, and what the sanitizer's names hide.

    The sanitizer names each room for the place it had when the install was saved, so a
    room's entity ids and unique ids agree, unlike reordered_before above. The reorder
    is in previous_unique_id: the id each moved room's records passed through, numbered
    by the place the room came from. The one entity id that names no room is the one a
    person chose.
    """
    install = scenario("sanitized_install")
    letters = {"primary": "a", "secondary": "b", "zone_3": "c", "zone_4": "d"}
    rooms = [
        (match[1], match[2], row) for row in install["entities"]
        if (match := re.fullmatch(r"mxz_entry_01_(primary|secondary|zone_[3-8])_(.+)", row["unique_id"]))
    ]
    assert len(rooms) == 28
    came_from = {place: set() for place in letters}
    for place, field, row in rooms:
        previous = re.fullmatch(rf"mxz_entry_01_(reordering_[0-7])_{field}", row["previous_unique_id"] or "")
        came_from[place].add(previous and previous[1])
    assert came_from == {
        "primary": {"reordering_2"}, "secondary": {"reordering_0"}, "zone_3": {"reordering_1"},
        "zone_4": {None},
    }
    assert [row["entity_id"] for place, _, row in rooms
            if f"_room_{letters[place]}_" not in row["entity_id"]] == ["number.my_custom_target"]


# The historical snapshots predate the portable format and use fixed example names.
LEGACY = {
    "Living", "Bedroom", "Office", "Primary", "Secondary", "weather.home", "binary_sensor.grid",
    "binary_sensor.living_window", "select.living_vane_vertical", "select.bedroom_vane_horizontal",
    "sensor.bedroom_stage", "climate.living", "climate.bedroom", "climate.office",
    "sensor.living_temp", "sensor.bedroom_temp", "sensor.office_temp",
}
REFERENCE = re.compile(
    r"climate\.head_\d+|sensor\.(?:room_[a-z]_temp|head_\d+_stage)|area_\d+|Room [A-Z]"
    r"|select\.(?:head_\d+_vane_[hv]|outdoor_changeover)|notify\.(?:room_[a-z]_)?phone"
    r"|binary_sensor\.(?:outdoor_inhibit|room_[a-z]_(?:window|safety|comfort))"
    r"|(?:number|button|switch|climate|sensor|select|binary_sensor)\."
    r"(?:(?:mxz_coordinator|mxz_unit_[12])_(?:room_[a-z]_)?|my_custom_(?:room_[a-z]_)?|unrelated_)"
    r"(?:target|drift|follow_global_drift|enable|fan_auto|thermostat|heat_to|cool_to|"
    r"window_override|paused_open|coordinator_enable|eco_idle|heat_lockout|cool_lockout|shared_mode|plan)"
)


# What a unique id ends in: a room's fields and the unit's own.
ROOM_FIELDS = (
    "target", "target_low", "target_high", "drift", "drift_follow_global", "enable", "fan_auto",
    "thermostat", "window_override", "paused_open",
)
UNIT_FIELDS = ("coordinator_enable", "eco_idle", "heat_lockout", "cool_lockout", "shared_mode", "plan")
ROOM_FIELD, UNIT_FIELD = "|".join(ROOM_FIELDS), "|".join(UNIT_FIELDS)
# The name the sanitizer gives an entity a person named: its room and field, or the device and field.
CUSTOM_NAME = rf"Custom (?:Room [A-Z] (?:{ROOM_FIELD})|MXZ Coordinator (?:{UNIT_FIELD}))"
NAMES = {
    "title": r"MXZ (?:Coordinator|Unit 1)",
    "name_by_user": r"Custom MXZ Unit",
    "aliases": r"(?:Room [A-Z]|MXZ Coordinator) alias 1",
    "compat_aliases": r"(?:Room [A-Z]|MXZ Coordinator) compat alias 1",
    "compat_name": CUSTOM_NAME,
    "labels": r"label_[0-9]+",
    "device_id": r"mxz_device_0[12]",
    # A registry record's id, or the id a v3.1 entry stores each room under.
    "id": r"mxz_(?:device|ent)_[0-9]+|primary|secondary|zone_[3-8]|r_[0-9a-f]{8}",
    "entity_registry_id": r"mxz_ent_[0-9]+",
    "entry_id": r"mxz_entry_0[12]",
    "config_entry_id": r"mxz_entry_0[12]",
    "config_entries": r"mxz_entry_0[12]",
    "identifiers": r"mxz_entry_0[12]|mxz_coordinator",
    "configuration_url": r"https://github\.com/dkpnw/ha-mxz-coordinator#removing",
}
ORIGINAL_NAME = re.compile(
    "Room [A-Z] (?:thermostat|enable|fan auto|target|drift|follow global drift|window override|"
    "paused open|heat to|cool to)|Coordinator enable|Eco idle|Heat lockout|Cool lockout|Shared mode|Plan"
)


def check_privacy(value, legacy=False, key=""):
    if isinstance(value, dict):
        for k, v in value.items():
            if "." in k and k != "core.restore_state":
                assert REFERENCE.fullmatch(k)
            check_privacy(v, legacy, k)
    elif isinstance(value, list):
        for item in value:
            check_privacy(item, legacy, key)
    elif isinstance(value, str):
        if key == "entity_id":
            assert REFERENCE.fullmatch(value)
            return
        # Both keys carry reordering_0 to reordering_7. 3.23.0's reorder parked a moved room's
        # records there, numbered by the place the room came from. previous_unique_id keeps it
        # once the record has moved on, and unique_id keeps it for a record that never did.
        if key in ("unique_id", "previous_unique_id") and "." not in value:
            assert re.fullmatch(
                r"mxz_entry_0[12]_(?:(?:primary|secondary|zone_[3-8]|reordering_[0-7])_"
                rf"(?:{ROOM_FIELD})|{UNIT_FIELD})|unrelated_target", value)
            return
        assert not re.search(r"(?:\d{1,3}\.){3}\d{1,3}|(?:[a-f\d]{2}:){5}[a-f\d]{2}|"
                             r"FAKE-|token|secret|password|[a-z\d]{32,}|[a-z\d_-]{40,}", value, re.IGNORECASE)
        if key in NAMES:
            assert (legacy and key == "title" and value == "Upstairs") or re.fullmatch(NAMES[key], value)
        elif key in ("original_name", "original_name_unprefixed", "object_id_base", "friendly_name"):
            assert ORIGINAL_NAME.fullmatch(value)
        elif key == "name":
            # A room, the device, or the name the sanitizer gives an entity a person named.
            assert (legacy and value in LEGACY) or re.fullmatch(
                r"MXZ Coordinator|Room [A-Z]|" + CUSTOM_NAME, value)
        elif key in ("area_id", "waiting_for", "paused_rooms", "sensor", "climate") or key.endswith(
            ("_service", "_entity", "_sensor", "_climate", "vane_vertical", "vane_horizontal")
        ) or (
            "." in value and not value.startswith("https://") and not value[0].isdigit()
        ):
            for part in value.split("|"):
                assert (legacy and part in LEGACY) or REFERENCE.fullmatch(part)


def test_migration_fixture_privacy(scrubbed):
    check_privacy(scrubbed)
    for path in MIGRATION.rglob("*.json"):
        # The two sanitizer inputs name what the sanitizer must replace. The output of one
        # is checked above. The other's is the committed sanitized install, checked here.
        if path not in (RAW, SAVED_STORAGE):
            check_privacy(json.loads(path.read_text()), legacy=path.parent != FIXTURES)
    assert SANITIZED_INSTALL in MIGRATION.rglob("*.json")


@pytest.mark.parametrize(("key", "value"), [
    ("name", "Nonstandard"), ("entity_id", "sensor.unknown"), ("notify_service", "notify.unknown"),
    ("area_id", "unknown"), ("comment", "FAKE-SECRET"), ("aliases", ["Nonstandard"]),
    ("compat_name", "Nonstandard"), ("sensor", "Nonstandard"), ("device_id", "unknown"),
    ("comment", "a" * 32), ("original_name", "Nonstandard"), ("id", "unknown"), ("id", "r_bedroom"),
    ("name", "Custom Nonstandard target"), ("name", "Custom Room A Nonstandard"),
    ("name", "Room A thermostat"), ("name", "Custom Room A nonstandard"),
    ("name", "Custom MXZ Coordinator nonstandard"), ("compat_name", "Custom Room A nonstandard"),
    ("name", "Custom Room A plan"), ("name", "Custom MXZ Coordinator thermostat"),
    ("name", "Custom Room A heat_to"),
])
def test_privacy_rejects_unmapped_references(key, value):
    with pytest.raises(AssertionError):
        check_privacy([{key: value}])


@pytest.mark.parametrize("key", ["unique_id", "previous_unique_id"])
def test_a_record_a_reorder_parked_is_kept_from_every_place_under_either_key(tmp_path, key):
    """3.23.0's reorder parks a moved room's records at reordering_<the place it came from>.

    A place is 0 to MAX_ZONES - 1. previous_unique_id carries the parked id once the record
    has moved to its new place. unique_id carries it when the room was removed in the same
    save (the next setup prunes the record) or the save was cut short. The sanitizer keeps
    the id under either key, from every place, and the privacy check accepts what the
    sanitizer wrote. One place past the last is nothing 3.23.0 writes: the sanitizer refuses
    it as a unique id and drops it as a previous one, and the check refuses it under both.
    """
    def parked(place):
        files = json.loads(RAW.read_text())
        entry, = (e for e in files["core.config_entries"]["data"]["entries"] if e["domain"] == DOMAIN)
        target = files["core.entity_registry"]["data"]["entities"][0]
        assert target["unique_id"] == f"{entry['entry_id']}_primary_target"
        target[key] = f"{entry['entry_id']}_reordering_{place}_target"
        folder = tmp_path / str(place)
        folder.mkdir()
        return run_cli(folder, files)

    for place in range(MAX_ZONES):
        result, out = parked(place)
        assert result.returncode == 0, (place, result.stderr)
        fixture = json.loads(out.read_text())
        assert fixture["entities"][0][key] == f"mxz_entry_01_reordering_{place}_target"
        check_privacy(fixture)

    result, out = parked(MAX_ZONES)
    if key == "unique_id":
        assert result.returncode != 0
        assert not out.exists()
    else:
        assert result.returncode == 0, result.stderr
        assert json.loads(out.read_text())["entities"][0]["previous_unique_id"] is None
    with pytest.raises(AssertionError):
        check_privacy([{key: f"mxz_entry_01_reordering_{MAX_ZONES}_target"}])
    check_privacy([{key: f"mxz_entry_01_reordering_{MAX_ZONES - 1}_target"}])


def test_older_storage_and_flat_config(tmp_path):
    files = json.loads(RAW.read_text())
    entry = files["core.config_entries"]["data"]["entries"][1]
    entry.update(version=1, minor_version=1, data={
        "primary_climate": "climate.quartz_hvac", "primary_sensor": "sensor.quartz_degrees",
        "primary_stage": "sensor.quartz_stage", "primary_vane_vertical": "select.quartz_vert",
        "secondary_climate": "climate.synthetic_second", "secondary_sensor": "sensor.synthetic_other",
    }, options={"idle_action": "off_after_dry", "inhibit_action": "eco"})
    device = files["core.device_registry"]["data"]["devices"][0]
    device["config_entries"] = [device.pop("config_entry_id")]
    target = files["core.entity_registry"]["data"]["entities"][0]
    del target["aliases_v2"]
    target["has_entity_name"] = False
    del files["core.restore_state"]
    result, out = run_cli(tmp_path, files)
    assert result.returncode == 0
    fixture = json.loads(out.read_text())
    assert fixture["entry"]["unique_id"] == "climate.head_1|climate.head_2"
    assert fixture["entry"]["data"]["primary_stage"] == "sensor.head_1_stage"
    assert fixture["entry"]["options"] == entry["options"]
    assert fixture["entities"][0]["original_name_unprefixed"] == "Room A target"
    assert fixture["entities"][0]["aliases"] == ["Room A alias 1"]
    assert "core.restore_state" not in fixture["stores"]


def test_unsafe_nested_values_never_pass_through(tmp_path):
    files = json.loads(RAW.read_text())
    target = files["core.entity_registry"]["data"]["entities"][0]
    target["options"]["number"]["display_precision"] = "FAKE-OPTION"
    target["icon"] = "mdi:FAKE-ICON"
    target["original_unit_of_measurement"] = "FAKE-UNIT"
    target["capabilities"]["options"] = [{"nested": "FAKE-OPTION"}]
    target["capabilities"]["temperature_unit"] = "FAKE-UNIT"
    state = files["core.restore_state"]["data"][3]["state"]
    state["attributes"].update(zones=[{"name": "Quartz", "text": "FAKE"}],
                               waiting_for=["Quartz"], paused_rooms=["Quartz"])
    state["state"] = "FAKE-STATE"
    result, out = run_cli(tmp_path, files)
    assert result.returncode == 0
    assert "FAKE" not in out.read_text()
    saved = json.loads(out.read_text())["stores"]["core.restore_state"][0]["state"]
    assert saved["attributes"]["zones"] == [{"name": "Room A"}]
    assert saved["attributes"]["waiting_for"] == saved["attributes"]["paused_rooms"] == ["Room A"]


def test_sanitizer_handles_common_room_word_subentries_and_manual_dry(tmp_path):
    files = json.loads(RAW.read_text())
    entry = files["core.config_entries"]["data"]["entries"][1]
    entry["data"]["zones"][0]["name"] = "Quartz Room"
    device = files["core.device_registry"]["data"]["devices"][0]
    source_id = device.pop("config_entry_id")
    device["config_entries_subentries"] = {source_id: [None]}
    target = files["core.entity_registry"]["data"]["entities"][0]
    target["original_name"] = None
    target["original_unit_of_measurement"] = "°F"
    target["aliases"] = None
    target["aliases_v2"] = None
    target["labels"] = None
    climate = next(
        e for e in files["core.entity_registry"]["data"]["entities"]
        if e.get("domain") == "climate" or str(e.get("entity_id", "")).startswith("climate.")
    )
    climate["capabilities"]["temperature_unit"] = "°F"
    files[f"{DOMAIN}.{source_id}.room_state"]["data"]["head_write_state"]["climate.quartz_hvac"][
        "pending"
    ] = {"unconfirmed": ["hvac_mode"], "sent_wall": 100.0, "kind": "manual_dry", "written": {"hvac_mode": "dry"}}
    result, out = run_cli(tmp_path, files)
    assert result.returncode == 0
    fixture = json.loads(out.read_text())
    assert "quartz" not in out.read_text().casefold()
    assert fixture["entry"]["data"]["zones"][0]["name"] == "Room A"
    assert fixture["entities"][0]["original_unit_of_measurement"] == "°F"
    scrubbed_climate = next(e for e in fixture["entities"] if e["domain"] == "climate")
    assert scrubbed_climate["capabilities"]["temperature_unit"] == "°F"
    assert (
        fixture["stores"]["room_state"]["head_write_state"]["climate.head_1"]["pending"]["kind"]
        == "manual_dry"
    )
    check_privacy(fixture)
