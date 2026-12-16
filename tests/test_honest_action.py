"""A room thermostat's ``hvac_action`` says what its head reports, never what the plan hopes.

Home Assistant defines the action as what the device is doing now. The room thermostat used
to build it from the plan: a room MXZ was running for heat showed Heating whatever its head
said. The audit's eight observations: two ordinary heads that reported idle and two that
refused the request and reported off, each with its room at 18 °C and at 24 °C against a
target of 21, and then each made unavailable. All eight showed Heating or Cooling.

Now Heating and Cooling are shown only when the head itself reports that action. A head that
honestly reports idle shows idle. A head that is off, refused the request, is unavailable or
reports no action leaves the action blank: the entity's ``hvac_action`` is ``None``, and Home
Assistant then publishes no ``hvac_action`` attribute at all. The request stays readable where it
always was: the thermostat's mode and target, the plan sensor's ``engage`` for the room, and
the room's ``command_status`` for what became of the command.

Every room, head, sensor and value is invented; nothing here is a hardware result.
"""

from __future__ import annotations

from typing import Any

import pytest
from homeassistant.components.climate import HVACMode
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.template import Template

from tests.left_on import COLD, HOT, TARGET, House, LeftOnHead, house

ACTIVE = ("heating", "cooling", "preheating", "defrosting")
READINGS = {"heat": COLD, "cool": HOT}


class RefusingHead(LeftOnHead):
    """A head that refuses every request to heat or cool, and so stays off."""

    async def async_set_temperature(self, **kwargs: Any) -> None:
        if kwargs.get("hvac_mode") in (HVACMode.HEAT, HVACMode.COOL):
            raise HomeAssistantError("invented refusal: the head will not start")
        await super().async_set_temperature(**kwargs)

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        if hvac_mode in (HVACMode.HEAT, HVACMode.COOL):
            raise HomeAssistantError("invented refusal: the head will not start")
        await super().async_set_hvac_mode(hvac_mode)


HEADS = {"ordinary": LeftOnHead, "refusing": RefusingHead}


async def _calling(hass: HomeAssistant, freezer: Any, kind: str, mode: str) -> House:
    """Two plain rooms at 21; the first one's sensor then reads 18 (or 24), so it calls for
    heat (or cool) and MXZ commands its head."""
    home = await house(hass, freezer, rooms=({}, {}), heads=[HEADS[kind]("a"), LeftOnHead("b")])
    await home.room(0, READINGS[mode])
    assert home.row()["engage"] == mode
    assert home.coord.data.state == mode
    return home


def _thermostat(home: House) -> Any:
    return home.hass.states.get(home.eid("_primary_thermostat"))


async def _unavailable(home: House) -> None:
    home.heads[0]._attr_available = False
    home.heads[0].async_write_ha_state()
    await home.hass.async_block_till_done()
    await home.recompute()
    assert home.hass.states.get(home.heads[0].entity_id).state == "unavailable"


# -- acceptance 7: the eight observations ----------------------------------------------------
@pytest.mark.parametrize("mode", ["heat", "cool"])
@pytest.mark.parametrize("kind", sorted(HEADS))
@pytest.mark.parametrize("gone", [False, True], ids=["reporting", "unavailable"])
async def test_the_room_never_claims_heating_or_cooling_its_head_does_not_report(
    hass: HomeAssistant, freezer: Any, kind: str, mode: str, gone: bool,
) -> None:
    """Two ordinary heads reporting idle and two refusing heads reporting off, at 18 and at 24
    against 21, then each unavailable. None of the eight shows Heating or Cooling."""
    home = await _calling(hass, freezer, kind, mode)
    head = home.hass.states.get(home.heads[0].entity_id)
    assert head.attributes["hvac_action"] == ("idle" if kind == "ordinary" else "off")
    if gone:
        await _unavailable(home)
    assert _thermostat(home).attributes.get("hvac_action") not in ACTIVE


@pytest.mark.parametrize("mode", ["heat", "cool"])
async def test_a_head_that_reports_idle_shows_idle(hass: HomeAssistant, freezer: Any, mode: str) -> None:
    home = await _calling(hass, freezer, "ordinary", mode)
    assert home.tile() == "idle"


@pytest.mark.parametrize("mode", ["heat", "cool"])
async def test_a_head_that_refused_and_reports_off_shows_no_action_and_the_refusal(
    hass: HomeAssistant, freezer: Any, mode: str,
) -> None:
    """The request, the command's result and the head's report are each readable and none is
    dressed as another: the mode and target are the request, the plan row has the room's call
    and the rejected command, and the action is blank because the head is off."""
    home = await _calling(hass, freezer, "refusing", mode)
    shown = _thermostat(home)
    assert "hvac_action" not in shown.attributes
    assert (shown.state, shown.attributes["temperature"]) == ("heat_cool", TARGET)
    assert shown.attributes["command_status"] == "rejected"
    assert (home.row()["engage"], home.row()["command_status"]) == (mode, "rejected")


@pytest.mark.parametrize("kind", sorted(HEADS))
@pytest.mark.parametrize("mode", ["heat", "cool"])
async def test_an_unavailable_head_shows_no_action_and_the_request_stays(
    hass: HomeAssistant, freezer: Any, kind: str, mode: str,
) -> None:
    home = await _calling(hass, freezer, kind, mode)
    await _unavailable(home)
    shown = _thermostat(home)
    assert "hvac_action" not in shown.attributes
    assert (shown.state, shown.attributes["temperature"]) == ("heat_cool", TARGET)
    assert home.row()["engage"] == mode


# -- the head's own report is what shows -----------------------------------------------------
@pytest.mark.parametrize(("mode", "action"), [("heat", "heating"), ("cool", "cooling")])
async def test_heating_and_cooling_show_when_the_head_reports_them(
    hass: HomeAssistant, freezer: Any, mode: str, action: str,
) -> None:
    """The positive case, with no compute in between: the head's own thermostat starts and the
    room shows it; it stops and the room shows idle again."""
    home = await _calling(hass, freezer, "ordinary", mode)
    home.heads[0].run(True)
    await hass.async_block_till_done()
    assert home.tile() == action
    home.heads[0].run(False)
    await hass.async_block_till_done()
    assert home.tile() == "idle"


@pytest.mark.parametrize("mode", ["heat", "cool"])
async def test_a_head_that_reports_no_action_shows_none_while_it_runs(
    hass: HomeAssistant, freezer: Any, mode: str,
) -> None:
    """A head in heat that says nothing about what it is doing may be heating or resting at its
    own setpoint. Its mode alone is not a report of heating."""
    home = await house(hass, freezer, rooms=({}, {}))
    home.heads[0].reports_action = False
    await home.room(0, READINGS[mode])
    head = home.hass.states.get(home.heads[0].entity_id)
    assert (head.state, head.attributes.get("hvac_action")) == (mode, None)
    assert home.tile() is None
    assert home.row()["engage"] == mode


@pytest.mark.parametrize("mode", ["heat", "cool"])
@pytest.mark.parametrize("kind", sorted(HEADS))
async def test_the_documented_template_says_which_room_mxz_runs(
    hass: HomeAssistant, freezer: Any, kind: str, mode: str,
) -> None:
    """docs/FEATURES.md, "What the thermostat's action shows": an automation that took Heating
    as "MXZ is running this room" reads the plan sensor instead. The template printed there is
    true for the room MXZ runs, whatever its head does about it, false for the other mode, and
    false for the room at its target."""
    home = await _calling(hass, freezer, kind, mode)
    plan = home.eid("_plan")

    def runs(room: str, asked: str) -> bool:
        text = f"{{{{ is_state('{plan}', '{asked}') and is_state_attr('{plan}', '{room}_engage', '{asked}') }}}}"
        return Template(text, hass).async_render() is True

    other = "cool" if mode == "heat" else "heat"
    assert runs("primary", mode)
    assert not runs("primary", other)
    assert not runs("secondary", mode)
    assert not runs("secondary", other)


async def test_a_satisfied_room_still_shows_idle_and_a_room_turned_off_shows_off(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """Unchanged: neither is a claim of heating or cooling. A satisfied room's head is parked by
    the plan, and a room turned off is off."""
    home = await house(hass, freezer, rooms=({}, {}))
    assert home.row()["engage"] == "satisfied"
    assert home.tile() == "idle"
    await home.switch("_primary_enable", False)
    assert (_thermostat(home).state, home.tile()) == ("off", "off")
