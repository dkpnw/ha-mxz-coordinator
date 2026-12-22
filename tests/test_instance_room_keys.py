"""The throwaway-instance driver's room keys on MXZ's real entities.

verification/instance names a room's entities by the room's place in the invented house:
``primary_target`` is the first room's target, ``zone_3_enable`` the third room's switch.
An install set up since entry v3.1 gives each room a minted id, so its unique_ids no longer
say which room is which; an install migrated from v2.3 keeps the ids its places gave.

Here both installs are real: one made by MXZ's own setup flow as journey 5.1 submits it,
one stored at v2.3 and migrated on setup. The driver reads the entity registry as Home
Assistant's ``config/entity_registry/list`` sends it. What each key should name is worked
out from the config entry, apart from the driver. Every room and entity here is invented.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from custom_components.mxz_coordinator.const import DOMAIN
from tests.ha_test import MockConfigEntry
from tests.test_setup_flow import _head, _press, _sensor, _to_review

INSTANCE = Path(__file__).parents[1] / "verification" / "instance"
if str(INSTANCE) not in sys.path:
    sys.path.append(str(INSTANCE))

import cards
from journeys.drive import ENTRY_KEYS, ROOM_KEYS, Drive

HOUSE = json.loads((INSTANCE / "invented_house" / "house.json").read_text())
NAMES = [room["name"] for room in HOUSE["rooms"]]
# The driver's key for each room of the house, in house order (cards.py and the journeys).
PLACES = ("primary", "secondary", "zone_3")
MINTED = re.compile(r"r_[0-9a-f]{8}")


class _Api:
    """The one call find_entities makes, answered as Home Assistant's websocket answers it."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass

    async def entities(self) -> list[dict[str, Any]]:
        listed = [record.partial_json_repr for record in er.async_get(self.hass).entities.values()]
        assert all(listed)
        return [json.loads(row) for row in listed]


def _driver(hass: HomeAssistant) -> Drive:
    """The driver for the invented house, with its heads and sensors published."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    drive = Drive(_Api(hass), None, None, HOUSE)
    for head, sensor, name in zip(drive.heads, drive.sensors, NAMES, strict=True):
        _head(hass, head, friendly_name=f"{name} head")
        _sensor(hass, sensor, "70.0", "°F")
    return drive


def _by_unique_id(hass: HomeAssistant, entry: ConfigEntry) -> dict[str, str]:
    """entity_id by unique_id, for the entry's own entities."""
    registry = er.async_get(hass)
    return {
        record.unique_id: record.entity_id
        for record in er.async_entries_for_config_entry(registry, entry.entry_id)
    }


def _meant(hass: HomeAssistant, entry: ConfigEntry) -> dict[str, str]:
    """What each of the driver's keys should name, from the rooms the entry stores and their ids."""
    room_called = {record["name"]: room for room, record in entry.data["rooms"].items()}
    assert sorted(room_called) == sorted(NAMES)
    found = _by_unique_id(hass, entry)
    meant = {key: found[f"{entry.entry_id}_{key}"] for key in ENTRY_KEYS}
    for place, name in zip(PLACES, NAMES, strict=True):
        meant |= {f"{place}_{key}": found[f"{entry.entry_id}_{room_called[name]}_{key}"] for key in ROOM_KEYS}
    return meant


async def _fresh_install(hass: HomeAssistant, drive: Drive) -> ConfigEntry:
    """MXZ set up through its flow with what journey 5.1 submits: heads, room names, sensors."""
    review = await _to_review(
        hass,
        heads=drive.heads,
        names={f"room_name_{place + 1}": name for place, name in enumerate(NAMES)},
        sensors=drive.sensors,
    )
    done = await _press(hass, review, "finish")
    assert done["type"] is FlowResultType.CREATE_ENTRY, done
    await hass.async_block_till_done()
    entry = done["result"]
    drive.entry_id = entry.entry_id
    return entry


def _target_names(hass: HomeAssistant, ids: dict[str, str]) -> list[str]:
    """The name Home Assistant shows for the target under each place's key."""
    return [hass.states.get(ids[f"{place}_target"]).name for place in PLACES]


async def test_a_fresh_install_s_entities_are_found_under_each_room_s_place(hass: HomeAssistant) -> None:
    drive = _driver(hass)
    entry = await _fresh_install(hass, drive)
    assert all(MINTED.fullmatch(room) for room in entry.data["priority_order"]), entry.data["priority_order"]
    ids = await drive.find_entities()
    # Journey 5.1's own check: each room has these five, the entry has these three.
    wanted = [f"{place}_{key}" for place in PLACES for key in ROOM_KEYS] + list(ENTRY_KEYS)
    assert [key for key in wanted if key not in ids] == []
    assert {key: ids[key] for key in wanted} == _meant(hass, entry)
    assert _target_names(hass, ids) == [f"MXZ Coordinator {name} target" for name in NAMES]
    for card in sorted(set(cards.CARDS) - {"stock"}):
        assert all(ids[f"{place}_target"] in cards.CARDS[card](ids) for place in PLACES), card


async def test_a_fresh_install_reordered_since_is_still_found_by_room(hass: HomeAssistant) -> None:
    """The house's first room stays ``primary`` for the driver wherever MXZ's priority puts it."""
    drive = _driver(hass)
    entry = await _fresh_install(hass, drive)
    before = _meant(hass, entry)
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, "priority_order": list(reversed(entry.data["priority_order"]))}
    )
    await hass.async_block_till_done()
    assert [zone.name for zone in entry.runtime_data.zones] == list(reversed(NAMES))
    ids = await drive.find_entities()
    assert {key: ids.get(key) for key in before} == before == _meant(hass, entry)
    assert _target_names(hass, ids) == [f"MXZ Coordinator {name} target" for name in NAMES]


async def test_a_migrated_install_s_entities_keep_the_keys_their_unique_ids_give(hass: HomeAssistant) -> None:
    drive = _driver(hass)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="MXZ Coordinator",
        version=2,
        minor_version=3,
        data={"zones": [
            {"name": name, "climate": head, "sensor": sensor}
            for name, head, sensor in zip(NAMES, drive.heads, drive.sensors, strict=True)
        ]},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert (entry.version, entry.minor_version) == (3, 1)
    assert entry.data["priority_order"] == list(PLACES)
    drive.entry_id = entry.entry_id
    ids = await drive.find_entities()
    meant = _meant(hass, entry)
    assert {key: ids.get(key) for key in meant} == meant
    assert _target_names(hass, ids) == [f"MXZ Coordinator {name} target" for name in NAMES]
    # Exactly what the driver found before rooms had ids: every entity under its unique_id's key.
    prefix = f"{entry.entry_id}_"
    assert ids == {unique.removeprefix(prefix): entity for unique, entity in _by_unique_id(hass, entry).items()}
