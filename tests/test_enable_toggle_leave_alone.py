"""Issue #198: a satisfied leave-alone room whose enable goes off and back on keeps its head on.

The reporter's room (Accept changes made at the head on, Leave the head on at target, idle
action off_after_dry) was satisfied with its head left on in heat. A person turned the head
off at the remote; the adopt hold disabled the room. About a second later the person turned the
head back on in heat at a new setpoint; that adoption set the room's target and enabled it again.
MXZ then sent the head off and kept it off while the room sat at its target.

Every room, head, sensor and value is invented; nothing here is a hardware result.
"""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant

from custom_components.mxz_coordinator.const import ADOPT_DELAY
from custom_components.mxz_coordinator.timing import REQUEST_COOLDOWN
from tests.left_on import TARGET, House, house

# The person's new setpoint at the head: one 0.5 step above the room's target, with the room at
# the old target, so inside the heat drift (the reporter's 70.5 F target over a 70.0 F room).
PRESSED = TARGET + 0.5


def _modes(writes: list[tuple[str, dict[str, Any]]]) -> list[str]:
    """Every mode a head was sent, by either call."""
    return [data["hvac_mode"] for _service, data in writes if "hvac_mode" in data]


def _status(home: House) -> tuple[Any, Any]:
    row = home.row()
    return row["left_alone"], row["leave_alone_status"]


def _enable(home: House) -> str:
    return home.hass.states.get(home.eid("_primary_enable")).state


async def _settles(home: House) -> None:
    """Time passes and MXZ computes again, more than once: nothing more may change."""
    for _ in range(3):
        await home.later(REQUEST_COOLDOWN + 1)
        await home.recompute()


async def test_a_head_turned_off_then_on_at_the_remote_stays_on_in_heat(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """The reporter's sequence, on their timing: off at the head, its adoption disables the room
    after the hold, the head back on in heat at a new setpoint ~6 s after the off, its adoption
    sets the target and enables the room."""
    home = await house(hass, freezer)
    await home.left_on("heat")
    assert _status(home) == ("heat", "left_alone")
    home.forget()

    home.heads[0].person(mode="off")
    await hass.async_block_till_done()
    await home.later(ADOPT_DELAY)
    assert _enable(home) == "off"
    await home.later(1.3)
    home.heads[0].person(mode="heat", setpoint=PRESSED)
    await hass.async_block_till_done()
    await home.later(ADOPT_DELAY)
    assert _enable(home) == "on"
    assert float(hass.states.get(home.eid("_primary_target")).state) == PRESSED
    await _settles(home)

    assert "off" not in _modes(home.sent())
    assert home.shows()[:2] == ("heat", PRESSED)
    assert _status(home) == ("heat", "left_alone")

