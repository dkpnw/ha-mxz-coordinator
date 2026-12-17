"""Make MXZ's room state store agree with a test's premise about what was saved.

Before ``custom_components/mxz_coordinator/room_state.py`` the only saved room state was
Home Assistant's restore data. A test whose premise is set up there alone (no record, a
record that can't be used, a record an earlier release wrote, an older dump that survived)
says nothing about MXZ's own store, which holds the current record. The store has none
of it when that premise is true: a release before the store never wrote one, and a
re-added entry starts with none. These helpers take it out, so the test's premise holds
with no change to what it asserts. Call them while Home Assistant is down
(``tests/restart.py``) or before a reload.
"""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import restore_state as rs
from homeassistant.util import dt as dt_util

from custom_components.mxz_coordinator.resume import SECTION_FAN, SECTION_ROOMS
from custom_components.mxz_coordinator.room_state import (
    _room_state_store,
    async_remove_room_state,
)
from tests.ha_test import async_fire_time_changed
from tests.restore_store import find_stored_state, replace_stored_state

# What the release before a fan record kept the writes its head has yet to show wrote, read
# from that release's own code (main at f0984f5): the keys of the room state store
# (``RoomStateStore._data`` and the sections ``MXZCoordinator`` tracks), of a head's fan record
# (``FanRecord.as_dict``), and of the Fan auto switch's state attributes
# (``MXZZoneFanAutoSwitch.extra_state_attributes``, with the two Home Assistant adds).
EARLIER_STORE_KEYS = frozenset({
    "saved_at", "unit", "rooms", "switches", "fan", "floor", "mode", "openings", "head_writes",
})
EARLIER_FAN_RECORD_KEYS = frozenset({
    "held", "last_fan_command", "prior_fan_command", "fan_on_pending", "older_fan_commands",
    "own_fan_speeds",
})
EARLIER_FAN_AUTO_ATTRIBUTES = EARLIER_FAN_RECORD_KEYS - {"held"} | {
    "fan_control_reason", "friendly_name", "icon",
}


async def forget_room_state(hass: HomeAssistant, entry: Any) -> None:
    """No room state store: an install whose saved state is all restore data.

    A write still waiting lands first, so it can't bring the store back after
    (the test storage's remove leaves it scheduled, and a frozen clock holds it).
    """
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    await async_remove_room_state(hass, entry.entry_id)


async def forget_saved_fan(hass: HomeAssistant, entry: Any, climate_ids: list[str] | None = None) -> None:
    """The store keeps no fan hold for these heads (every head when None)."""
    store = _room_state_store(hass, entry.entry_id)
    data = await store.async_load()
    if not isinstance(data, dict) or not isinstance(data.get(SECTION_FAN), dict):
        return
    fan = data[SECTION_FAN]
    for climate_id in list(fan) if climate_ids is None else climate_ids:
        fan.pop(climate_id, None)
    await store.async_save(data)


def _only(record: dict[str, Any], keys: frozenset[str], taken: list[str], where: str) -> dict[str, Any]:
    taken.extend(f"{where}: {key}" for key in record if key not in keys)
    return {key: value for key, value in record.items() if key in keys}


async def fan_saved_as_the_earlier_release_left_it(
    hass: HomeAssistant, entry: Any, fan_auto_switches: list[str], *, store: bool = True,
) -> list[str]:
    """What is saved of every fan hold becomes what the earlier release would have written.

    The room state store keeps only that release's keys, at its top and in each head's fan
    record, and each Fan auto switch's restore record only that release's state attributes and
    extra data. Nothing is added or changed: a key this release wrote and that one did not
    is taken out, and the rest is left as it is. With ``store`` False there is no room state
    store at all, as before a release that had one. Returns what was taken out, as
    ``"<where>: <key>"``. Call it while Home Assistant is down (``tests/restart.py``).
    """
    taken: list[str] = []
    saved = _room_state_store(hass, entry.entry_id)
    data = await saved.async_load()
    if not store:
        await forget_room_state(hass, entry)
    elif isinstance(data, dict):
        data = _only(data, EARLIER_STORE_KEYS, taken, "store")
        data[SECTION_FAN] = {
            climate_id: _only(record, EARLIER_FAN_RECORD_KEYS, taken, f"store {climate_id}")
            for climate_id, record in data.get(SECTION_FAN, {}).items()
        }
        await saved.async_save(data)
    for entity_id in fan_auto_switches:
        stored = find_stored_state(hass, entity_id)
        if stored is None or stored.state is None:
            continue
        was = stored.state
        attributes = _only(dict(was.attributes), EARLIER_FAN_AUTO_ATTRIBUTES, taken, f"{entity_id} state")
        extra = stored.extra_data
        if extra is not None:
            extra = rs.RestoredExtraData(
                _only(extra.as_dict(), EARLIER_FAN_RECORD_KEYS, taken, f"{entity_id} extra data")
            )
        state = State(entity_id, was.state, attributes, was.last_changed, was.last_updated)
        replace_stored_state(hass, entity_id, rs.StoredState(state, extra, stored.last_seen))
    return taken


async def forget_saved_readings(hass: HomeAssistant, entry: Any) -> None:
    """The store keeps no room's last good reading, as one written before it kept them: a start
    with no usable reading then has none to hold."""
    store = _room_state_store(hass, entry.entry_id)
    data = await store.async_load()
    if not isinstance(data, dict) or not isinstance(data.get(SECTION_ROOMS), dict):
        return
    for room in data[SECTION_ROOMS].values():
        if isinstance(room, dict):
            room.pop("reading", None)
    await store.async_save(data)


async def saved_section(hass: HomeAssistant, entry: Any, name: str) -> dict[str, Any]:
    """One section of what the store holds now, a write still waiting included."""
    data = await _room_state_store(hass, entry.entry_id).async_load()
    section = data.get(name) if isinstance(data, dict) else None
    return section if isinstance(section, dict) else {}
