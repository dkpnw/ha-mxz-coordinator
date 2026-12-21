"""Permanent room keys and the portable registry fixtures used to test migration."""

from copy import deepcopy
from types import MappingProxyType
from unittest.mock import Mock

import pytest

from custom_components.mxz_coordinator import room_ids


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
