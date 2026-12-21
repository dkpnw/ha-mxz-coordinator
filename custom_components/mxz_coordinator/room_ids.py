"""Room identity survives priority changes. Existing rooms keep their registry slugs."""

import logging
import re
import secrets
from collections.abc import Callable, Iterable, Iterator, Mapping
from typing import Any

from .const import (
    CONF_PRIORITY_ORDER,
    CONF_RETIRED_ROOM_IDS,
    CONF_ROOMS,
    CONF_ZONES,
    ZONE_ID,
    zone_slug,
)

_LOGGER = logging.getLogger(__name__)


def is_valid_room_id(value: object) -> bool:
    """Accept canonical legacy slots (including future slots) and minted IDs."""
    return isinstance(value, str) and re.fullmatch(
        r"primary|secondary|zone_(?:[3-9]|[1-9][0-9]+)|r_[0-9a-f]{8}", value
    ) is not None


def mint_room_id(
    existing: Iterable[str],
    retired: Iterable[str] = (),
    registry_ids: Iterable[str] = (),
    *,
    token_hex: Callable[[int], str] | None = None,
) -> str:
    """Reserve even removed rooms and registry records left behind after removal."""
    taken = set(existing).union(retired, registry_ids)
    generate = token_hex or secrets.token_hex
    while True:
        candidate = f"r_{generate(4)}"
        if candidate not in taken:
            return candidate


def _stamp(rooms: Mapping[str, Any]) -> dict[str, Any]:
    # Preserve malformed slots during conversion so later rooms keep their IDs.
    return {
        rid: {**room, ZONE_ID: rid} if isinstance(room, Mapping) else room
        for rid, room in rooms.items()
    }


def zones_to_v3(zones: Iterable[Any]) -> dict[str, Any]:
    """Adopt each room's current entity registry prefix exactly once."""
    rooms = {zone_slug(i): zone for i, zone in enumerate(zones)}
    return {CONF_ROOMS: _stamp(rooms), CONF_PRIORITY_ORDER: list(rooms)}


def migrate_v2_to_v3(data: Mapping[str, Any]) -> dict[str, Any]:
    """A disabled entry can already have rooms saved by a newer flow."""
    result = dict(data)
    zones = result.pop(CONF_ZONES, None)
    rooms = result.get(CONF_ROOMS)
    if isinstance(rooms, Mapping):
        result[CONF_ROOMS] = _stamp(rooms)
        result.setdefault(CONF_PRIORITY_ORDER, list(rooms))
    elif isinstance(zones, list):
        result.update(zones_to_v3(zones))
    if not result.get(CONF_RETIRED_ROOM_IDS):
        result.pop(CONF_RETIRED_ROOM_IDS, None)
    return result


def ordered_room_items(conf: Mapping[str, Any]) -> Iterator[tuple[str, dict[str, Any]]]:
    """Read each usable room once, appending omitted rooms in saved order."""
    rooms = conf.get(CONF_ROOMS, {})
    if not isinstance(rooms, Mapping):
        _LOGGER.warning("Invalid rooms mapping")
        return
    remaining = {}
    for rid, room in rooms.items():
        if isinstance(rid, str) and isinstance(room, Mapping):
            remaining[rid] = {**room, ZONE_ID: rid}
        else:
            _LOGGER.warning("Skipping invalid room record")
    order = conf.get(CONF_PRIORITY_ORDER, [])
    if not isinstance(order, list):
        _LOGGER.warning("Invalid priority order")
        order = []
    for rid in order:
        if not isinstance(rid, str) or rid not in rooms:
            _LOGGER.warning("Skipping unknown room in priority order")
        elif rid in remaining:
            yield rid, remaining.pop(rid)
        elif isinstance(rooms[rid], Mapping):
            _LOGGER.warning("Skipping duplicate room in priority order")
    if remaining:
        _LOGGER.warning("Appending %d rooms missing from priority order", len(remaining))
        yield from remaining.items()


def ordered_rooms(conf: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return rooms in priority order with their authoritative IDs."""
    return [room for _, room in ordered_room_items(conf)]
