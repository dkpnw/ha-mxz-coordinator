"""Leave the head on at target (beta).

The first room has the option on and an ESPHome head with one setpoint that reports its
hvac_action (``tests/left_on.py``). When its heat run ends at the target, MXZ leaves the head
in heat at the target instead of parking it, hands its fan back to auto and sends nothing
more; the room's thermostat shows the head's own action. A setpoint pressed at the head is
adopted as the room's target. A reload sends the head nothing. When the other room turns the
house to cool, the head is parked off like any other, and stays parked.
"""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant

from custom_components.mxz_coordinator.const import ADOPT_DELAY
from tests.left_on import COLD, HOT, TARGET, house

FEATURE = "leave-head-on-at-target"


async def test_a_head_left_on_at_target_holds_the_room_until_the_house_flips(
    hass: HomeAssistant, freezer: Any, journal,
) -> None:
    home = await house(hass, freezer)
    head = home.heads[0]
    tile = home.eid("_primary_thermostat")
    log = journal(hass, home.entry, FEATURE, heads=[h.entity_id for h in home.heads])
    shown = log.step("setup: the first room has Leave the head on at target; both rooms at 21")
    assert shown["plan"]["zones"][0]["leave_alone_status"] == "parked"
    assert "leave_alone_status" not in hass.states.get(home.eid("_plan")).attributes["zones"][1]

    await home.room(0, COLD)
    shown = log.step("sensor: the first room reads 18")
    assert shown["heads"][head.entity_id]["state"] == "heat"

    await home.room(0, TARGET)
    shown = log.step("sensor: the first room is back at 21")
    row = shown["plan"]["zones"][0]
    assert (row["engage"], row["left_alone"], row["leave_alone_status"]) == (
        "satisfied", "heat", "left_alone",
    )
    assert shown["heads"][head.entity_id]["state"] == "heat"  # not parked
    assert shown["heads"][head.entity_id]["temperature"] == TARGET
    assert [c["call"] for c in shown["calls"] if c["to_head"]] == ["climate.set_fan_mode"]
    assert shown["thermostats"][tile]["hvac_action"] == "idle"

    head.run(True)
    await home.recompute()
    shown = log.step("head: its own thermostat starts heating")
    assert shown["thermostats"][tile]["hvac_action"] == "heating"
    assert [c for c in shown["calls"] if c["to_head"]] == []
    head.run(False)

    head.person(setpoint=21.5)
    await hass.async_block_till_done()
    await home.later(ADOPT_DELAY + 1)
    await home.recompute()
    shown = log.step("person: presses 21.5 at the head's wall controller")
    row = shown["plan"]["zones"][0]
    assert (row["target"], row["target_source"], row["left_alone"]) == (21.5, "head", "heat")
    assert [c for c in shown["calls"] if c["to_head"] and c["call"] != "climate.set_fan_mode"] == []

    await home.reload()
    shown = log.step("Home Assistant: MXZ Coordinator is reloaded")
    assert shown["plan"]["zones"][0]["left_alone"] == "heat"
    assert [c for c in shown["calls"] if c["to_head"]] == []

    await home.room(1, HOT)
    shown = log.step("sensor: the second room reads 24, and the house turns to cool")
    assert shown["plan"]["state"] == "cool"
    assert shown["heads"][head.entity_id]["state"] == "off"
    assert shown["plan"]["zones"][0]["leave_alone_status"] == "parked"

    await home.room(1, TARGET)
    await home.recompute()
    shown = log.step("sensor: the second room is back at 21; nothing relights the first head")
    assert shown["heads"][head.entity_id]["state"] == "off"
