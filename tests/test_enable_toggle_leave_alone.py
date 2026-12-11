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

import pytest
from homeassistant.core import HomeAssistant

from custom_components.mxz_coordinator.const import ADOPT_DELAY
from custom_components.mxz_coordinator.timing import REQUEST_COOLDOWN
from tests.left_on import COLD, TARGET, House, house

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


@pytest.mark.parametrize("pause", [2 * REQUEST_COOLDOWN, 3 * REQUEST_COOLDOWN, 60, 300])
async def test_a_head_turned_back_on_long_after_the_off_stays_on_in_heat(
    hass: HomeAssistant, freezer: Any, pause: float,
) -> None:
    """The same sequence with a longer pause before the head goes back on, so its adoption
    lands outside the request cooldown the off's adoption started. The adoption's target write
    and its enable are one change: no compute sees the room with its new target and still
    disabled, so the head the person turned on is not sent off. Time passes in one-second steps,
    so every wakeup and the cooldown's end fire when they fall due. Before the fix, 20, 60 and
    300 s each sent the off; 30 s did not, as the target write's compute happened to wait."""
    home = await house(hass, freezer)
    await home.left_on("heat")
    home.forget()

    home.heads[0].person(mode="off")
    await hass.async_block_till_done()
    await home.later(ADOPT_DELAY)
    assert _enable(home) == "off"
    for _ in range(int(pause)):
        await home.later(1)
    home.heads[0].person(mode="heat", setpoint=PRESSED)
    await hass.async_block_till_done()
    await home.later(ADOPT_DELAY)
    assert _enable(home) == "on"
    assert float(hass.states.get(home.eid("_primary_target")).state) == PRESSED
    await _settles(home)

    assert "off" not in _modes(home.sent())
    assert home.shows()[:2] == ("heat", PRESSED)
    assert _status(home) == ("heat", "left_alone")


async def test_a_toggle_before_any_compute_acts_on_the_off_keeps_the_head_on_in_heat(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """The guard for the plain toggle (it passes before the #198 fix too): the enable goes off
    and back on inside the request cooldown, so no compute ever sees the room disabled. The
    head stays left on in heat and is sent nothing."""
    home = await house(hass, freezer)
    await home.left_on("heat")
    await home.coord.async_request_refresh()  # starts the request cooldown
    await hass.async_block_till_done()
    home.forget()

    await home.switch("_primary_enable", False)
    await home.switch("_primary_enable", True)
    await _settles(home)

    assert home.sent() == []
    assert home.shows()[0] == "heat"
    assert _status(home) == ("heat", "left_alone")


async def test_a_persons_disable_parks_the_head_off_and_their_enable_leaves_it_parked(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """A real disable and enable, each computed: the disable is a person asking for off, so the
    head goes off at once and the row says why. The enable reads the head again: it is off,
    with no run, so the room stays parked, nothing more is sent, and the row says it waits for
    its next run."""
    home = await house(hass, freezer)
    await home.left_on("heat")
    home.forget()

    await home.switch("_primary_enable", False)
    await _settles(home)
    assert _modes(home.sent()) == ["off"]
    assert home.shows()[0] == "off"
    assert _status(home) == (None, "parked")
    assert home.row()["leave_alone_reason"] == "disabled"

    home.forget()
    await home.switch("_primary_enable", True)
    await _settles(home)
    assert home.sent() == []
    assert home.shows()[0] == "off"
    assert _status(home) == (None, "parked")
    assert home.row()["leave_alone_reason"] == "waiting_for_run"


async def test_a_left_alone_room_shows_no_parked_reason(hass: HomeAssistant, freezer: Any) -> None:
    """The negative of the reasons above: a room left alone carries no reason."""
    home = await house(hass, freezer)
    await home.left_on("heat")
    assert _status(home) == ("heat", "left_alone")
    assert home.row()["leave_alone_reason"] is None


async def test_a_head_mxz_runs_no_longer_reads_its_parked_setpoint_shown(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """The house parks the head off at its target at setup; the record says the head showed
    that setpoint while off. Once MXZ runs the head, that is no longer what it shows, so the
    row carries no parked record, until the next park writes one."""
    home = await house(hass, freezer)
    assert home.shows()[0] == "off"
    assert home.row()["parked_setpoint"]["status"] in ("shown", "not_needed")
    await home.left_on("heat")
    assert home.shows()[0] == "heat"
    assert "parked_setpoint" not in home.row()


async def test_a_head_a_person_turns_on_no_longer_reads_its_parked_setpoint_shown(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """The same for a person's turn-on at the remote, the reporter's case: the other room puts
    the house in heat, the parked head is turned on in heat with the room at its target, and MXZ
    leaves it on."""
    home = await house(hass, freezer)
    await home.room(1, COLD)
    assert home.coord.data.state == "heat"
    assert home.shows()[0] == "off"
    assert home.row()["parked_setpoint"]["status"] in ("shown", "not_needed")
    home.heads[0].person(mode="heat", setpoint=PRESSED)
    await hass.async_block_till_done()
    await home.later(ADOPT_DELAY)
    await _settles(home)
    assert home.shows()[0] == "heat"
    assert _status(home) == ("heat", "left_alone")
    assert "parked_setpoint" not in home.row()
