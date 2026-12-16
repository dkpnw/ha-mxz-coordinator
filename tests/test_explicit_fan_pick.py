"""A fan speed asked for on the room's thermostat is held until Auto is asked for.

``climate.set_fan_mode`` on an MXZ room thermostat, from a person or an automation, names a
speed. MXZ used to send it on and then work out from the head's next report whether a person
had picked it, the way it has to for a press on the wall remote. A report of a speed MXZ wrote
itself is never read as a pick, so asking for the speed boost was already running, or for the
one it ran just before, held nothing: boost wrote over it at the next change of temperature.
Of five automatic speeds by five asked-for speeds, 16 of 25 held.

The request now carries the fact. The speed is held from the moment it is asked for: before
the head shows it, if the head refuses it, across a restart, and whatever older write of MXZ's
a slow head shows in between. Auto on the thermostat, or the room's Fan auto switch, hands the
fan back. Once the head has shown the speed, the hold is an ordinary one, and a change at the
wall remote is read as it always was.

All rooms, heads, sensors and values are invented; nothing here is a hardware result.
"""

from __future__ import annotations

from typing import Any

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from custom_components.mxz_coordinator.const import FAN_LADDER
from tests.property_rig import TARGET, Rig, open_rig

# A room this far over its target in cool runs boost at this speed, reached from high.
AUTOMATIC = {
    "high": TARGET + 6,
    "middle": TARGET + 3.2,
    "medium": TARGET + 2.2,
    "low": TARGET + 1.2,
    "quiet": TARGET + 0.3,
}
# Where the audit looked: Fan auto fifteen seconds after the request.
LOOKED_AFTER = 15


async def _running_at(hass: HomeAssistant, freezer: Any, speed: str, **kwargs: Any) -> Rig:
    """The first room cooling with boost at ``speed``, come down to from high as its room
    closed in on the target; the head shows it."""
    rig = await open_rig(hass, freezer, temps=(AUTOMATIC["high"], TARGET), **kwargs)
    assert rig.heads[0].fan == "high"
    await rig.temp(0, AUTOMATIC[speed])
    assert (rig.heads[0].mode, rig.heads[0].fan) == ("cool", speed)
    assert rig.fan_auto_switch() == "on"
    return rig


async def _ask(rig: Rig, speed: str) -> None:
    """``climate.set_fan_mode`` on the first room's thermostat, as a person or an automation
    calls it."""
    await rig.hass.services.async_call(
        "climate", "set_fan_mode",
        {"entity_id": rig.eid("_primary_thermostat"), "fan_mode": speed}, blocking=True,
    )
    await rig.hass.async_block_till_done()


async def _boost_would_move(rig: Rig, held: str) -> None:
    """The room's temperature moves to where boost would write another speed than ``held``."""
    await rig.temp(0, AUTOMATIC["low" if held == "high" else "high"])


def _held(rig: Rig) -> bool:
    return rig.fan_auto_switch() == "off" and rig.fan_held()


# -- acceptance 4: the five by five ----------------------------------------------------------
@pytest.mark.parametrize("asked", FAN_LADDER)
@pytest.mark.parametrize("automatic", FAN_LADDER)
async def test_a_speed_asked_for_on_the_thermostat_holds_from_any_automatic_speed(
    hass: HomeAssistant, freezer: Any, automatic: str, asked: str,
) -> None:
    """Five automatic speeds by five asked-for speeds. Each is held fifteen seconds later and
    after the temperature moves: Fan auto is off, the head keeps the speed and MXZ writes it
    no other. Before the fix nine of the 25 were written over: the five that asked for the
    speed boost was running, and the four that asked for high, which boost ran just before."""
    rig = await _running_at(hass, freezer, automatic)
    head = rig.heads[0]
    await _ask(rig, asked)
    written = len(head.fan_writes)
    await rig.later(LOOKED_AFTER)
    assert _held(rig)
    await _boost_would_move(rig, asked)
    assert _held(rig)
    assert head.fan == asked
    assert head.fan_writes[written:] == []
    await rig.close()


# -- Auto hands the fan back -----------------------------------------------------------------
@pytest.mark.parametrize("asked", ["medium", "high"])
async def test_auto_on_the_thermostat_releases_the_hold(
    hass: HomeAssistant, freezer: Any, asked: str,
) -> None:
    rig = await _running_at(hass, freezer, "medium")
    await _ask(rig, asked)
    await rig.later(LOOKED_AFTER)
    assert _held(rig)
    await _ask(rig, "auto")
    await rig.settle()
    assert rig.fan_auto_switch() == "on"
    assert rig.fan_held() is False
    await rig.temp(0, AUTOMATIC["low"])
    assert rig.heads[0].fan == "low"  # boost drives the fan again
    await rig.close()


async def test_the_fan_auto_switch_releases_the_hold(hass: HomeAssistant, freezer: Any) -> None:
    rig = await _running_at(hass, freezer, "medium")
    await _ask(rig, "medium")
    assert _held(rig)
    await rig.switch("_primary_fan_auto", True)
    assert rig.fan_held() is False
    await rig.temp(0, AUTOMATIC["high"])
    assert rig.heads[0].fan == "high"
    await rig.close()


# -- before the head shows it ----------------------------------------------------------------
async def test_the_hold_stands_while_a_slow_head_still_shows_older_speeds(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """The head is slow: it has shown high, and medium, low and auto are still on their way to
    it when low is asked for. It then shows each write in turn. None of them ends the hold,
    the auto MXZ wrote itself included, and MXZ writes nothing over the speed asked for."""
    rig = await open_rig(hass, freezer, temps=(AUTOMATIC["high"], TARGET), lags=True)
    head = rig.heads[0]
    assert await rig.report_next_fan()
    assert head.fan == "high"
    await rig.temp(0, AUTOMATIC["medium"])
    await rig.temp(0, AUTOMATIC["low"])
    await rig.temp(0, TARGET - 1)  # satisfied: the fan is handed back to auto
    assert head.fan == "high"
    assert list(dict.fromkeys(head.fan_writes)) == ["high", "medium", "low", "auto"]
    await _ask(rig, "low")
    written = len(head.fan_writes)
    assert head.fan_writes[-1] == "low"
    assert _held(rig)
    shown = []
    while await rig.report_next_fan():
        shown.append(head.fan)
        assert _held(rig), shown
    assert shown[-1] == "low"
    assert "auto" in shown  # MXZ's own earlier hand-back came through on the way
    await rig.temp(0, AUTOMATIC["high"])
    assert _held(rig)
    assert head.fan_writes[written:] == []
    await rig.close()


async def test_once_the_head_shows_the_speed_auto_at_the_remote_releases_it_as_before(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """The inference for the wall remote is unchanged: after the head has shown the speed
    asked for, a person's auto there hands the fan back and another speed there moves the hold."""
    rig = await _running_at(hass, freezer, "medium")
    await _ask(rig, "medium")
    await rig.later(LOOKED_AFTER)
    assert _held(rig)
    await rig.person_fan("quiet")
    assert _held(rig)
    await _boost_would_move(rig, "quiet")
    assert rig.heads[0].fan == "quiet"
    await rig.person_fan("auto")
    assert rig.fan_auto_switch() == "on"
    assert rig.fan_held() is False
    await rig.close()


async def test_a_speed_boost_wrote_shown_at_the_remote_is_still_not_read_as_a_pick(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """The caution kept for a change with no known sender: the head showing the speed boost
    ran just before can be a late report of MXZ's own write, so it holds nothing."""
    rig = await _running_at(hass, freezer, "medium")
    await rig.person_fan("high")
    assert rig.fan_auto_switch() == "on"
    assert rig.fan_held() is False
    await rig.close()


# -- a head that refuses it ------------------------------------------------------------------
async def test_a_refused_speed_is_still_held_and_the_refusal_is_shown(
    hass: HomeAssistant, freezer: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The head refuses the call. The caller gets the error, the room shows the command as
    rejected, and the fan is still the person's: MXZ writes it no speed until Auto."""
    rig = await _running_at(hass, freezer, "medium")
    head = rig.heads[0]

    async def refuse(fan_mode: str) -> None:
        raise HomeAssistantError("the head refused the fan speed")

    monkeypatch.setattr(head, "async_set_fan_mode", refuse)
    with pytest.raises(HomeAssistantError, match="refused the fan speed"):
        await _ask(rig, "medium")
    monkeypatch.undo()
    await rig.settle()
    assert _held(rig)
    assert rig.row()["command_status"] == "rejected"
    written = len(head.fan_writes)
    await _boost_would_move(rig, "medium")
    assert _held(rig)
    assert head.fan_writes[written:] == []
    await _ask(rig, "auto")
    await rig.settle()
    assert rig.fan_held() is False
    await rig.close()


# -- across a restart ------------------------------------------------------------------------
@pytest.mark.parametrize("crash", [False, True], ids=["restart", "crash"])
async def test_the_hold_survives_a_restart(hass: HomeAssistant, freezer: Any, crash: bool) -> None:
    """The speed boost was running, asked for and so held, is held after a stop and a start,
    and after a crash that wrote nothing at its end."""
    rig = await _running_at(hass, freezer, "medium")
    await _ask(rig, "medium")
    await rig.later(LOOKED_AFTER)
    assert _held(rig)
    await rig.restart(crash=crash)
    assert _held(rig)
    head = rig.heads[0]
    written = len(head.fan_writes)
    await _boost_would_move(rig, "medium")
    assert _held(rig)
    assert (head.fan, head.fan_writes[written:]) == ("medium", [])
    await rig.close()


async def test_a_speed_the_head_has_not_shown_yet_is_held_across_a_restart(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """Asked for on a slow head and not shown yet when Home Assistant stops: after the start
    the head still shows the older speed, then MXZ's own auto, then the speed asked for. It is
    held through all of them."""
    rig = await open_rig(hass, freezer, temps=(AUTOMATIC["high"], TARGET), lags=True)
    head = rig.heads[0]
    assert await rig.report_next_fan()
    await rig.temp(0, TARGET - 1)  # auto is written, and not shown yet
    await rig.temp(0, AUTOMATIC["high"])
    assert head.fan == "high"
    await _ask(rig, "low")
    assert _held(rig)
    await rig.restart()
    assert _held(rig)
    shown = []
    while await rig.report_next_fan():
        shown.append(head.fan)
        assert _held(rig), shown
    assert shown[-1] == "low"
    written = len(head.fan_writes)
    await rig.temp(0, AUTOMATIC["middle"])
    assert _held(rig)
    assert head.fan_writes[written:] == []
    await rig.close()
