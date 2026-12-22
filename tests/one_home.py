"""Each key an entry stores lives in one store (entry v3.1), written out apart from settings.py.

Data holds what setup and Reconfigure answer (the rooms, each under its permanent id, the
priority order, the ids of removed rooms, the drift-alert service) and the unit the saved
temperatures were last converted to. Options hold every Configure setting.

The helpers below read and write an entry's rooms straight from and to ``entry.data``, so a
test's premise and its assertions do not pass through the code they check.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from homeassistant.core import HomeAssistant

from custom_components.mxz_coordinator.const import (
    CONF_NOTIFY_SERVICE,
    CONF_SAVED_TEMP_UNIT,
)

ROOMS = "rooms"
PRIORITY_ORDER = "priority_order"
RETIRED_ROOM_IDS = "retired_room_ids"
ROOM_ID = "id"
ROOM_KEYS = frozenset({ROOMS, PRIORITY_ORDER, RETIRED_ROOM_IDS})
DATA_KEYS = ROOM_KEYS | {CONF_NOTIFY_SERVICE, CONF_SAVED_TEMP_UNIT}


def assert_one_home(entry: Any) -> None:
    """Data holds only the data keys, and options hold none of them."""
    assert set(entry.data) <= DATA_KEYS, sorted(set(entry.data) - DATA_KEYS)
    assert not set(entry.options) & DATA_KEYS, sorted(set(entry.options) & DATA_KEYS)
    assert "zones" not in entry.options


def slot_id(index: int) -> str:
    """The id a room migrated from a zones list has: the slug its place gave its entities."""
    return ("primary", "secondary")[index] if index < 2 else f"zone_{index + 1}"


def rooms_data(zones: Iterable[Any], ids: Iterable[str] | None = None) -> dict[str, Any]:
    """``zones``, given in priority order, as entry data stores rooms.

    Each room is stored under ``ids`` in turn (by default the id its place would have
    given it before v3.1) and carries that id. A value that is no room record is stored
    as it is.
    """
    zones = list(zones)
    ids = [slot_id(index) for index in range(len(zones))] if ids is None else list(ids)
    assert len(ids) == len(zones) == len(set(ids)), (ids, len(zones))
    return {
        ROOMS: {
            rid: {**zone, ROOM_ID: rid} if isinstance(zone, Mapping) else zone
            for rid, zone in zip(ids, zones, strict=True)
        },
        PRIORITY_ORDER: ids,
    }


def stored_room_ids(data: Mapping[str, Any]) -> list[str]:
    """The room ids entry data stores, in priority order: every room once, and no other id."""
    order = list(data[PRIORITY_ORDER])
    assert sorted(order) == sorted(data[ROOMS]), (order, sorted(data[ROOMS]))
    return order


def stored_rooms(data: Mapping[str, Any]) -> list[Any]:
    """The rooms entry data stores, in priority order, each without its id.

    What the zones list held before v3.1, so an assertion written against that list
    reads the same. Every room record must carry the id it is stored under, and no
    zones list may be left beside the rooms.
    """
    assert "zones" not in data, sorted(data)
    rooms = []
    for rid in stored_room_ids(data):
        room = data[ROOMS][rid]
        if isinstance(room, Mapping):
            assert room[ROOM_ID] == rid, (rid, room)
            room = {key: value for key, value in room.items() if key != ROOM_ID}
        rooms.append(room)
    return rooms


def room_ids(entry: Any) -> list[str]:
    """The entry's room ids, in priority order, as its data stores them."""
    return stored_room_ids(entry.data)


def room_list(entry: Any) -> list[Any]:
    """The entry's stored rooms, in priority order, each without its id (``stored_rooms``)."""
    return stored_rooms(entry.data)


def set_rooms(hass: HomeAssistant, entry: Any, zones: Iterable[Any]) -> None:
    """Rewrite the entry's rooms as ``zones`` (in priority order), keeping every other key.

    The rooms keep the ids the entry stores, in order; a room beyond those gets the id
    its place would have given it. For an entry that stores no rooms yet, that is every room.
    """
    zones = list(zones)
    stored = list(entry.data.get(PRIORITY_ORDER, ()))
    ids = [stored[index] if index < len(stored) else slot_id(index) for index in range(len(zones))]
    kept = {key: value for key, value in entry.data.items() if key not in ROOM_KEYS | {"zones"}}
    hass.config_entries.async_update_entry(entry, data={**kept, **rooms_data(zones, ids)})
