"""Issue #199: a short room-sensor dropout mid-run does not park the head.

The reporter's rooms (Leave the head on at target, idle action off_after_dry) each read the
room temperature from a template over the head's own current temperature. An ESPHome update
rebooted two heads; each room's sensor went unknown for about 13 s and came back with the same
reading. MXZ marked each room as having no usable reading at once, and both heads were sent off
2-8 s after the sensor had already recovered, one of them while it was heating a room below its
target. They stayed off about 20 minutes.

A sensor that is really lost still takes the room out of automatic demand and parks its head,
with the reason shown.

Every room, head, sensor and value is invented; nothing here is a hardware result.
"""

from __future__ import annotations

from typing import Any

import pytest
from homeassistant.core import HomeAssistant

from custom_components.mxz_coordinator.timing import REQUEST_COOLDOWN
from tests.cloud_heads import SENSORS, set_room
from tests.left_on import TARGET, House, house

# The reporter's dropouts: 13.07 s and 13.18 s.
DROPOUT = 13.0
# Far past a short dropout (the reporter suggested riding out 60-120 s): a lost sensor.
LOST = 15 * 60
# Below the target, inside the heat drift: the reporter's 67 F room under a 68 F target.
BELOW = TARGET - 0.5


def _modes(writes: list[tuple[str, dict[str, Any]]]) -> list[str]:
    """Every mode a head was sent, by either call."""
    return [data["hvac_mode"] for _service, data in writes if "hvac_mode" in data]


def _status(home: House) -> tuple[Any, Any]:
    row = home.row()
    return row["left_alone"], row["leave_alone_status"]


async def _sensor_drops(home: House) -> None:
    """Room 0's sensor goes unknown, as a template over an unavailable head renders it."""
    home.hass.states.async_set(SENSORS[0], "unknown")
    await home.hass.async_block_till_done()


def _head_available(home: House, available: bool) -> None:
    head = home.heads[0]
    head._attr_available = available
    head.async_write_ha_state()


async def _settles(home: House) -> None:
    """Time passes and MXZ computes again, more than once: nothing more may change."""
    for _ in range(3):
        await home.later(REQUEST_COOLDOWN + 1)
        await home.recompute()


async def _left_on_heat(hass: HomeAssistant, freezer: Any, *, running: bool) -> House:
    """Room 0 left on in heat at its target; with ``running`` the head's own thermostat is
    heating it, the room just under its target (the reporter's Mat Room)."""
    home = await house(hass, freezer)
    await home.left_on("heat")
    assert _status(home) == ("heat", "left_alone")
    if running:
        home.heads[0].run(True)
        await home.room(0, BELOW)
        assert _status(home) == ("heat", "left_alone")
    home.forget()
    return home


@pytest.mark.parametrize("running", [False, True], ids=["idling", "heating"])
async def test_a_13_s_sensor_dropout_leaves_the_head_on(
    hass: HomeAssistant, freezer: Any, running: bool,
) -> None:
    """The sensor goes unknown for 13 s while MXZ computes (each state change asks for one),
    then reports the same reading again. The head is never sent off and stays left alone."""
    home = await _left_on_heat(hass, freezer, running=running)
    reading = BELOW if running else TARGET

    await _sensor_drops(home)
    await home.recompute()
    await home.later(DROPOUT)
    await set_room(hass, SENSORS[0], reading)
    await home.recompute()
    await _settles(home)

    assert "off" not in _modes(home.sent())
    assert home.shows()[0] == "heat"
    assert _status(home) == ("heat", "left_alone")
    assert home.row()["sensor_health"] == "healthy"


async def test_a_dropout_cleared_before_anything_lands_causes_no_action(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """The reporter's reboot: the head and the sensor that reads it drop out together. MXZ
    computes while both are out (nothing can reach the head), then both come back within 13 s.
    No command may follow from a dropout that has already cleared: in the reporter's log the off
    went out 2-8 s after the sensor recovered."""
    home = await _left_on_heat(hass, freezer, running=True)

    await _sensor_drops(home)
    _head_available(home, False)
    await hass.async_block_till_done()
    await home.recompute()
    await home.later(DROPOUT)
    _head_available(home, True)
    await set_room(hass, SENSORS[0], BELOW)
    await home.recompute()
    await _settles(home)

    assert home.sent() == []
    assert home.shows()[0] == "heat"
    assert _status(home) == ("heat", "left_alone")


async def test_a_sensor_lost_for_good_still_parks_the_head_and_says_why(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """The negative: a sensor that stays unknown well past any short-dropout allowance takes the
    room out of automatic demand, and the head parks at the idle action (off after heat), with
    the room's public state saying it has no usable reading."""
    home = await _left_on_heat(hass, freezer, running=False)

    await _sensor_drops(home)
    await home.recompute()
    await home.later(LOST)
    await home.recompute()
    await _settles(home)

    assert _modes(home.sent()) == ["off"]
    assert home.shows()[0] == "off"
    row = home.row()
    assert row["sensor_health"] == "invalid"
    assert row["left_alone"] is None
    assert any(
        reason["reason"] == f"Room sensor {SENSORS[0]} unavailable or invalid."
        for reason in row["control_reasons"]
    ), row["control_reasons"]
