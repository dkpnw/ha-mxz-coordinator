"""How a head's software delivery reaches the room surfaces: once a turn, and only where it shows.

``publish_delivery`` runs at every delivery sub-step (queued, pending, returned,
rejected, retired, a cloud head's batch and confirm). On 3.24.0b4 each call
wrote the plan sensor, every room thermostat and every window-override switch
at once. One mode flip on eight cloud heads (the first test below) made 48
calls in 2 event-loop turns: 48 plan writes and 41 plan ``state_changed``
events of about 17 KB each, 40 of them in one turn, and 384 thermostat writes.
Now a sub-step names its room; the plan and that room's surfaces are written
once, at the end of the turn. A state that lasts past a turn (a call still
pending at its head) is shown as before.

Home Assistant's own events are the oracle: ``state_changed`` for a write that
changed something, ``state_reported`` for one that did not. A test-side
``call_soon`` ticker numbers the loop turns.

Every room, head and sensor is invented; nothing here is a hardware result.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from typing import Any

from homeassistant.const import EVENT_STATE_CHANGED, EVENT_STATE_REPORTED
from homeassistant.core import HomeAssistant, callback

from tests.clocks import pass_time
from tests.cloud_heads import recompute
from tests.test_command_delivery import delivery as delivery_fixture
from tests.test_command_delivery import until
from tests.test_drive import _eid
from tests.test_plan_recorder import ROOMS, eight_cloud_rooms

# Reuse the held-handler rig without another fixture implementation.
delivery = delivery_fixture


class LoopTurns:
    """Numbers the event loop's turns: a callback that schedules itself once per turn."""

    def __init__(self) -> None:
        self.now = 0
        self._handle = asyncio.get_running_loop().call_soon(self._tick)

    def _tick(self) -> None:
        self.now += 1
        self._handle = asyncio.get_running_loop().call_soon(self._tick)

    def stop(self) -> None:
        self._handle.cancel()


def _writes(hass: HomeAssistant, entity_ids: set[str]) -> Counter[str]:
    """Every write to these entities from here on, changed or not, counted per entity."""
    written: Counter[str] = Counter()

    @callback
    def ours(data: Any) -> bool:
        return data["entity_id"] in entity_ids

    @callback
    def count(event: Any) -> None:
        written[event.data["entity_id"]] += 1

    hass.bus.async_listen(EVENT_STATE_CHANGED, count, event_filter=ours)
    hass.bus.async_listen(EVENT_STATE_REPORTED, count, event_filter=ours)
    return written


async def test_an_eight_head_mode_flip_writes_the_plan_once_a_turn(hass: HomeAssistant) -> None:
    """Every head is commanded and shows it; the plan changes at most once in any turn."""
    entry, heads = await eight_cloud_rooms(hass)
    coordinator = entry.runtime_data
    plan_id = _eid(hass, entry, "_plan")
    assert hass.states.get(plan_id).state == "cool"
    turns = LoopTurns()
    changed_in: list[int] = []

    @callback
    def plan_changed(event: Any) -> None:
        if event.data["entity_id"] == plan_id:
            changed_in.append(turns.now)

    unsub = hass.bus.async_listen(EVENT_STATE_CHANGED, plan_changed)
    for index in range(ROOMS):
        hass.states.async_set(f"sensor.room_{index}_temp", "60.0", {"unit_of_measurement": "°F"})
    pass_time(coordinator, 3600)  # past the mode-change hold and every write interval
    await recompute(hass, entry)
    unsub()
    turns.stop()

    plan = hass.states.get(plan_id)
    assert plan.state == "heat"
    # Control is as on 3.24.0b4: the flip commands all eight heads. The rooms
    # that were cooling are satisfied and parked off; the others start heating.
    # Every row says its last call returned.
    assert [row["engage"] for row in plan.attributes["zones"]] == ["satisfied", "heat"] * 4
    for index, head in enumerate(heads):
        if index % 2 == 0:
            assert head.received[-1] == ("set_hvac_mode", {"hvac_mode": "off"}), head.entity_id
        else:
            assert ("set_hvac_mode", {"hvac_mode": "heat"}) in head.received, head.entity_id
    assert [row["command_status"] for row in plan.attributes["zones"]] == ["returned"] * ROOMS
    assert changed_in, "the flip changed the plan in no turn"
    per_turn = Counter(changed_in)
    assert max(per_turn.values()) == 1, per_turn


async def test_one_heads_delivery_writes_only_its_room_and_the_plan(hass: HomeAssistant) -> None:
    """Two sub-steps for the first room in one turn: one write each to the plan and that room."""
    entry, _heads = await eight_cloud_rooms(hass)
    coordinator = entry.runtime_data
    first = coordinator.zones[0]
    plan_id = _eid(hass, entry, "_plan")
    surfaces = {
        zone.slug: {
            _eid(hass, entry, f"_{zone.slug}_thermostat"),
            _eid(hass, entry, f"_{zone.slug}_window_override"),
        }
        for zone in coordinator.zones
    }
    written = _writes(hass, {plan_id}.union(*surfaces.values()))
    coordinator.publish_delivery(first.climate_id)
    coordinator.publish_delivery(first.climate_id)
    await hass.async_block_till_done()
    assert written == Counter({plan_id: 1, **dict.fromkeys(surfaces[first.slug], 1)})


async def test_a_change_for_every_room_writes_every_surface_once(hass: HomeAssistant) -> None:
    """A sub-step that names no room (a retirement, a fault) still reaches every room."""
    entry, _heads = await eight_cloud_rooms(hass)
    coordinator = entry.runtime_data
    plan_id = _eid(hass, entry, "_plan")
    rooms = {
        _eid(hass, entry, f"_{zone.slug}_{kind}")
        for zone in coordinator.zones for kind in ("thermostat", "window_override")
    }
    written = _writes(hass, {plan_id, *rooms})
    coordinator.publish_delivery(coordinator.zones[1].climate_id)
    coordinator.publish_delivery()
    await hass.async_block_till_done()
    assert written == Counter(dict.fromkeys({plan_id, *rooms}, 1))


async def test_a_held_command_shows_pending_on_both_surfaces_until_it_returns(delivery) -> None:
    """A call its head holds open is shown pending, then returned, on the plan and the thermostat."""
    r = delivery
    thermostat = _eid(r.hass, r.entry, "_primary_thermostat")
    gate = r.arm()
    r.sensor()
    r.tick()
    await until(gate["entered"].is_set)
    await until(lambda: r.zone()["command_status"] == "pending")
    assert r.zone()["command_status"] == "pending"
    assert r.hass.states.get(thermostat).attributes["command_status"] == "pending"
    r.release(gate)
    await until(lambda: r.zone()["command_status"] == "returned")
    assert r.zone()["command_status"] == "returned"
    assert r.hass.states.get(thermostat).attributes["command_status"] == "returned"
