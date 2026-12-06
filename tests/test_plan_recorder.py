"""What Home Assistant's Recorder keeps of the plan sensor on an 8-room outdoor unit.

The Recorder stores a state's attributes as one JSON row and refuses a row over
``MAX_STATE_ATTRS_BYTES`` (16,384 bytes): it logs a warning and stores ``{}``,
so that state's history has no attributes at all. The plan sensor's ``zones``
list carries a full row per room, about 1.9 to 2.1 KB each, so eight rooms sit
just under the limit, and anything that lengthens the rows pushes the plan
over it. A cloud outage does: every head goes unavailable at once and every
row gains a reason. That is when the plan's history matters most, and the
Recorder kept nothing of it.

These tests run HA's real Recorder on an in-memory database and read the plan
sensor's history back, so the oracle is what HA stored, not MXZ's own idea of
it. The live state keeps every attribute; only the Recorder's copy leaves out
the unrecorded ones (``MXZPlanSensor._unrecorded_attributes``).

Every room, head and sensor is invented; nothing here is a hardware result.
"""

from __future__ import annotations

from datetime import datetime
from functools import partial
from typing import Any

import pytest
from homeassistant.components.recorder import get_instance, history
from homeassistant.components.recorder.db_schema import MAX_STATE_ATTRS_BYTES
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers.json import json_bytes
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from custom_components.mxz_coordinator import sensor as plan_sensor
from custom_components.mxz_coordinator.config_flow import _cloud_defaults
from custom_components.mxz_coordinator.const import (
    CONF_FAN_BOOST_ENABLE,
    CONF_IDLE_ACTION,
    CONF_ZONES,
    DOMAIN,
    HEAD_TYPE_CLOUD,
    IDLE_ACTION_OFF_AFTER_DRY,
    ZONE_ALLOW_DRY,
    ZONE_CLIMATE,
    ZONE_COMFORT_PRIORITY_ENTITY,
    ZONE_DUAL_SETPOINT,
    ZONE_FLOOR_HIGH,
    ZONE_FLOOR_LOW,
    ZONE_HEAD_TYPE,
    ZONE_NAME,
    ZONE_OPENING_ENTITY,
    ZONE_OPENING_PAUSE,
    ZONE_SAFETY_PRIORITY_ENTITY,
    ZONE_SENSOR,
)
from tests.cloud_heads import COMFORT, ComfortHead, past_startup, recompute, register
from tests.ha_test import MockConfigEntry
from tests.test_drive import _eid

ROOMS = 8


async def eight_cloud_rooms(hass: HomeAssistant) -> tuple[MockConfigEntry, list[ComfortHead]]:
    """Eight Kumo Cloud rooms with the usual options on, run past their startup wait.

    Each room is stored as the config flow stores a cloud room (head type and
    the cloud defaults) with a door/window pause, floor limits, Allow Dry,
    Comfort and Safety priority and the dual setpoint opt-in. Half the rooms
    read warm and half cool; the first room's window is open.
    """
    hass.config.units = US_CUSTOMARY_SYSTEM
    heads = [ComfortHead(f"room_{index}") for index in range(ROOMS)]
    await register(hass, {COMFORT: heads})
    zones = []
    for index, head in enumerate(heads):
        sensor = f"sensor.room_{index}_temp"
        opening = f"binary_sensor.room_{index}_window"
        comfort = f"binary_sensor.room_{index}_occupied"
        safety = f"binary_sensor.room_{index}_safety"
        hass.states.async_set(
            sensor, "78.0" if index % 2 == 0 else "64.0", {"unit_of_measurement": "°F"}
        )
        hass.states.async_set(opening, "on" if index == 0 else "off")
        hass.states.async_set(comfort, "on")
        hass.states.async_set(safety, "off")
        zones.append({
            ZONE_NAME: f"Bedroom Suite {index + 1}",
            ZONE_CLIMATE: head.entity_id,
            ZONE_SENSOR: sensor,
            ZONE_DUAL_SETPOINT: True,
            ZONE_ALLOW_DRY: True,
            ZONE_OPENING_PAUSE: True,
            ZONE_OPENING_ENTITY: opening,
            ZONE_COMFORT_PRIORITY_ENTITY: comfort,
            ZONE_SAFETY_PRIORITY_ENTITY: safety,
            ZONE_FLOOR_LOW: 48.0,
            ZONE_FLOOR_HIGH: 88.0,
            ZONE_HEAD_TYPE: HEAD_TYPE_CLOUD,
            **_cloud_defaults(hass.config.units.temperature_unit),
        })
    entry = MockConfigEntry(
        domain=DOMAIN, version=2, minor_version=3, title="Eight Rooms",
        data={CONF_ZONES: zones},
        options={CONF_FAN_BOOST_ENABLE: True, CONF_IDLE_ACTION: IDLE_ACTION_OFF_AFTER_DRY},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coordinator = entry.runtime_data
    coordinator.set_switch("coordinator_enable", True)
    for zone in coordinator.zones:
        coordinator.set_room_enable(zone, True)
    await past_startup(hass, entry)
    return entry, heads


async def _cloud_outage(hass: HomeAssistant) -> MockConfigEntry:
    """The eight rooms above, then the cloud drops every head and the plan is computed again."""
    entry, heads = await eight_cloud_rooms(hass)
    for head in heads:
        head.go_unavailable()
    await recompute(hass, entry)
    return entry


async def _recorded(hass: HomeAssistant, entity_id: str, since: datetime) -> list[State]:
    """Every state of the entity the Recorder stored, attribute-only changes too, oldest first.

    The test plugin's Recorder commits each event as it is written (commit
    interval 0), so an empty queue means the rows are in the database.
    """
    await hass.async_block_till_done()
    recorder = get_instance(hass)
    await recorder.async_add_executor_job(recorder.block_till_done)
    found = await recorder.async_add_executor_job(
        partial(
            history.get_significant_states, hass, since, entity_ids=[entity_id],
            significant_changes_only=False,
        )
    )
    return found.get(entity_id, [])


async def test_a_cloud_outage_on_eight_rooms_keeps_the_plan_in_history(
    recorder_mock: Any, hass: HomeAssistant
) -> None:
    """The Recorder keeps the plan's own attributes; the live state keeps every room's row.

    On 3.24.0b4 the live attributes ran past the Recorder's limit (17,177
    bytes measured on HA 2026.11.2) and the recorded plan had no attributes.
    """
    since = dt_util.utcnow()
    entry = await _cloud_outage(hass)
    plan_id = _eid(hass, entry, "_plan")
    live = hass.states.get(plan_id)
    assert live is not None and live.state in ("cool", "heat")
    # The live state is the whole plan: a row for every room, each showing the outage.
    rows = live.attributes["zones"]
    assert len(rows) == ROOMS
    for zone, row in zip(entry.runtime_data.zones, rows):
        assert {"reason": f"Head {zone.climate_id} unavailable.",
                "next_step": "Restore the configured head's connection and wait for its report."
                } in row["control_reasons"]
    # The precondition: recorded whole, this plan is more than the Recorder takes.
    assert len(json_bytes(dict(live.attributes))) > MAX_STATE_ATTRS_BYTES

    recorded = await _recorded(hass, plan_id, since)
    assert recorded, "the Recorder stored no plan state"
    last = recorded[-1]
    assert last.state == live.state
    unrecorded = plan_sensor.MXZPlanSensor._unrecorded_attributes
    # What the Recorder kept is the live state less the unrecorded keys:
    # everything the plan decided stays in history.
    assert dict(last.attributes) == {
        key: value for key, value in live.attributes.items() if key not in unrecorded
    }
    for key in (
        "standoff", "mode_by_safety", "mode_by_comfort_priority", "mode_by_floor",
        "sensors_ok", "mode_change_allowed", "inhibited", "idle_action", "paused_rooms",
    ):
        assert key in last.attributes, key
    assert len(json_bytes(dict(last.attributes))) < MAX_STATE_ATTRS_BYTES


async def test_the_recorder_drops_the_outage_plan_if_it_must_record_it_whole(
    recorder_mock: Any, hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control for the test above: the same plan with every attribute recorded is refused.

    It shows the overflow is real on this Home Assistant (its limit and its
    serializer), so the test above passes because of the unrecorded keys, not
    because the plan happened to be small.
    """

    class RecordsEverything(plan_sensor.MXZPlanSensor):
        _unrecorded_attributes = frozenset()

    monkeypatch.setattr(plan_sensor, "MXZPlanSensor", RecordsEverything)
    since = dt_util.utcnow()
    entry = await _cloud_outage(hass)
    plan_id = _eid(hass, entry, "_plan")
    live = hass.states.get(plan_id)
    assert len(live.attributes["zones"]) == ROOMS

    recorded = await _recorded(hass, plan_id, since)
    assert recorded, "the Recorder stored no plan state"
    assert recorded[-1].state == live.state
    assert dict(recorded[-1].attributes) == {}
