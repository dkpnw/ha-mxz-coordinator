"""One request to change a room is read whole, applied in one step and planned once.

A room can be changed from its thermostat (``climate.set_temperature``, ``set_hvac_mode``,
``turn_on``, ``turn_off``), its target number and its enable switch, by a person or by an
automation or script. Each of those is one request. The thermostat used to pass a combined
request on as two service calls to the room's own switch and number, and each call could ask
for a plan at once: enabling a room and setting its target in one call planned the room enabled
at its old target first.

The headline case is a public service call to a room that is off with a saved target of 25 °C,
in a house in cool whose mode-change hold is the normal 600 s: ``climate.set_temperature`` with
``hvac_mode: heat_cool`` and ``temperature: 18``. Before the fix MXZ sent the head heat at 25 and
fan high, ten seconds later fan auto and off, then the parked setpoint, and cool at 18 only once
the hold had run out at second 601: seven head commands, the first in the wrong direction.
Setting the target and then enabling the room sent cool at 18 and fan high, and nothing else.

Every room, head, sensor and value is invented; nothing here is a hardware result.
"""

from __future__ import annotations

from typing import Any

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.util.unit_system import METRIC_SYSTEM, US_CUSTOMARY_SYSTEM

from custom_components.mxz_coordinator.const import (
    CONF_IDLE_ACTION,
    CONF_MODE_HYSTERESIS,
    DEFAULT_IDLE_ACTION,
    DEFAULT_MODE_HYSTERESIS,
    ZONE_ALLOW_DRY,
    ZONE_DUAL_SETPOINT,
)
from custom_components.mxz_coordinator.coordinator import MXZCoordinator
from tests.cloud_heads import ESPHOME, record, register, setup_rooms, writes
from tests.left_on import LeftOnHead
from tests.test_drive import MockHead, MockHeadC, _eid, _set_target
from tests.test_parked_setpoint import ParkedHead, pass_time

ROOM = 21.0
SAVED = 25.0
ASKED = 18.0
# Past the mode-change hold: the last second the old sequence still sent a command in.
WATCHED = DEFAULT_MODE_HYSTERESIS + 1
HEADS = {
    "single_setpoint": lambda: [LeftOnHead("a"), LeftOnHead("b")],
    "range": lambda: [MockHeadC("a"), MockHeadC("b")],
}
# What the head is sent for cool at 18 °C, by the kind of head.
COOL_AT_ASKED = {
    "single_setpoint": ("set_temperature", {"hvac_mode": "cool", "temperature": ASKED}),
    "range": (
        "set_temperature",
        {"hvac_mode": "cool", "target_temp_low": ASKED - 1, "target_temp_high": ASKED},
    ),
}
FAN_HIGH = ("set_fan_mode", {"fan_mode": "high"})


class Home:
    """Two rooms in a °C house, and every service call since it was built."""

    def __init__(self, hass: HomeAssistant, entry: Any, heads: list[Any]) -> None:
        self.hass = hass
        self.entry = entry
        self.heads = heads
        self.calls = record(hass)

    @property
    def coord(self) -> MXZCoordinator:
        return self.entry.runtime_data

    def eid(self, suffix: str) -> str:
        return _eid(self.hass, self.entry, suffix)

    def state(self, suffix: str) -> Any:
        return self.hass.states.get(self.eid(suffix))

    def sent(self, index: int = 0) -> list[tuple[str, dict[str, Any]]]:
        """Every climate write to one room's head since the house was built."""
        return writes(self.calls, self.heads[index].entity_id)

    def own_calls(self) -> list[str]:
        """Every call to a number or switch of this entry, as ``domain.service``."""
        own = {
            item.entity_id
            for item in er.async_entries_for_config_entry(er.async_get(self.hass), self.entry.entry_id)
        }
        return [
            f"{call['domain']}.{call['service']}"
            for call in self.calls
            if call["domain"] in ("number", "switch")
            and call["service_data"].get("entity_id") in own
        ]

    async def thermostat(self, service: str, index: int = 0, **data: Any) -> None:
        slug = ("primary", "secondary")[index]
        await self.hass.services.async_call(
            "climate", service, {"entity_id": self.eid(f"_{slug}_thermostat"), **data}, blocking=True,
        )
        await self.hass.async_block_till_done()

    async def switch(self, suffix: str, on: bool) -> None:
        await self.hass.services.async_call(
            "switch", "turn_on" if on else "turn_off", {"entity_id": self.eid(suffix)}, blocking=True,
        )
        await self.hass.async_block_till_done()


async def _home(
    hass: HomeAssistant,
    heads: list[Any],
    *,
    first_room: dict[str, Any] | None = None,
    first_on: bool = False,
    saved: float = SAVED,
) -> Home:
    """The audit's house: both rooms at 21 °C, the house in cool with the normal 600 s hold and
    idle action, the first room off with a saved target of 25 °C, the second on and satisfied."""
    hass.config.units = METRIC_SYSTEM
    await register(hass, {ESPHOME: heads})
    entry = await setup_rooms(
        hass, [(heads[0], first_room or {}), (heads[1], {})], temps=(ROOM, ROOM),
        options={
            CONF_MODE_HYSTERESIS: DEFAULT_MODE_HYSTERESIS, CONF_IDLE_ACTION: DEFAULT_IDLE_ACTION,
        },
        enable=False,
    )
    await _set_target(hass, _eid(hass, entry, "_primary_target"), saved)
    await _set_target(hass, _eid(hass, entry, "_secondary_target"), ROOM)
    home = Home(hass, entry, heads)
    for suffix in (*(("_primary_enable",) if first_on else ()), "_secondary_enable", "_coordinator_enable"):
        await home.switch(suffix, True)
    assert home.coord.data.state == "cool"
    return home


async def _watch(home: Home, freezer: Any) -> None:
    """Time passes second by second, every timer firing when it falls due, through the last
    second the old sequence sent a command in."""
    await pass_time(home.hass, freezer, WATCHED + 1)


def _modes(sent: list[tuple[str, dict[str, Any]]]) -> list[str]:
    return [data["hvac_mode"] for _service, data in sent if "hvac_mode" in data]


async def _combined(home: Home) -> None:
    await home.thermostat("set_temperature", hvac_mode="heat_cool", temperature=ASKED)


async def _target_first(home: Home) -> None:
    """The control: the same change as two requests, the target before the enable."""
    await _set_target(home.hass, home.eid("_primary_target"), ASKED)
    await home.switch("_primary_enable", True)


# -- acceptance 1: the thermostat calls none of the room's own entities ----------------------
@pytest.mark.parametrize(
    ("service", "data", "first_on"),
    [
        ("set_temperature", {"hvac_mode": "heat_cool", "temperature": ASKED}, False),
        ("set_temperature", {"temperature": ASKED}, True),
        ("set_temperature", {"hvac_mode": "off", "temperature": ASKED}, True),
        ("set_hvac_mode", {"hvac_mode": "heat_cool"}, False),
        ("set_hvac_mode", {"hvac_mode": "off"}, True),
        ("turn_on", {}, False),
        ("turn_off", {}, True),
    ],
)
async def test_a_thermostat_request_calls_none_of_the_rooms_own_entities(
    hass: HomeAssistant, freezer: Any, service: str, data: dict[str, Any], first_on: bool,
) -> None:
    """A request on the thermostat reaches the room directly: no service call to the room's
    own switch or number, whose handlers each asked for a plan of their own. The combined
    request made two (the audit's count), every other one."""
    home = await _home(hass, HEADS["single_setpoint"](), first_on=first_on)
    await pass_time(hass, freezer, 61)
    home.calls.clear()
    await home.thermostat(service, **data)
    assert home.own_calls() == []
    zone = home.coord.zones[0]
    want_on = data.get("hvac_mode", "heat_cool" if service != "turn_off" else "off") != "off"
    assert zone.enable is want_on
    if "temperature" in data:
        assert zone.target == ASKED


async def test_a_range_request_on_the_thermostat_calls_none_of_the_rooms_own_entities(
    hass: HomeAssistant, freezer: Any,
) -> None:
    home = await _home(hass, HEADS["range"](), first_room={ZONE_DUAL_SETPOINT: True})
    await pass_time(hass, freezer, 61)
    home.calls.clear()
    await home.thermostat(
        "set_temperature", hvac_mode="heat_cool", target_temp_low=17.0, target_temp_high=19.0,
    )
    assert home.own_calls() == []
    zone = home.coord.zones[0]
    assert (zone.enable, zone.target_low, zone.target_high) == (True, 17.0, 19.0)


# -- acceptance 2: the head commands of the headline request ---------------------------------
@pytest.mark.parametrize("kind", sorted(HEADS))
async def test_the_combined_request_sends_cool_at_the_new_target_and_the_fan_and_nothing_else(
    hass: HomeAssistant, freezer: Any, kind: str,
) -> None:
    """Through second 601 the head is sent two commands: cool at 18 and fan high. Before the
    fix a single-setpoint head was sent seven, starting with heat at 25."""
    home = await _home(hass, HEADS[kind]())
    await pass_time(hass, freezer, 61)
    home.calls.clear()
    await _combined(home)
    await _watch(home, freezer)
    assert home.sent() == [COOL_AT_ASKED[kind], FAN_HIGH]
    assert home.sent(1) == []
    assert home.coord.data.state == "cool"


# -- acceptance 3: no wrong-direction start in any of the three shapes -----------------------
@pytest.mark.parametrize(
    ("kind", "request_"),
    [
        ("single_setpoint", _combined),
        ("range", _combined),
        ("single_setpoint", _target_first),
    ],
    ids=["single_setpoint_head", "range_head", "target_set_first"],
)
async def test_no_shape_of_the_request_starts_the_head_in_the_wrong_direction(
    hass: HomeAssistant, freezer: Any, kind: str, request_: Any,
) -> None:
    """A room at 21 asked for 18 cools. The first and only mode the head is sent is cool, and
    the old target of 25 is never sent, whether the request is one combined call to a
    single-setpoint head or to a head that takes a range, or the target set before the enable."""
    home = await _home(hass, HEADS[kind]())
    await pass_time(hass, freezer, 61)
    home.calls.clear()
    await request_(home)
    await _watch(home, freezer)
    sent = home.sent()
    assert _modes(sent) == ["cool"]
    for _service, data in sent:
        assert SAVED not in data.values(), sent


@pytest.mark.parametrize("kind", sorted(HEADS))
async def test_the_combined_request_sends_what_setting_the_target_first_sends(
    hass: HomeAssistant, freezer: Any, kind: str,
) -> None:
    """One combined call and the two-step control end with the same head commands."""
    home = await _home(hass, HEADS[kind]())
    await pass_time(hass, freezer, 61)
    home.calls.clear()
    await _target_first(home)
    await _watch(home, freezer)
    assert home.sent() == [COOL_AT_ASKED[kind], FAN_HIGH]


# -- one step, one plan -----------------------------------------------------------------------
async def test_no_plan_sees_half_of_a_combined_request(
    hass: HomeAssistant, freezer: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every plan computed after the request reads the room enabled at 18: none reads it enabled
    at the old 25, or still off at 18. The request asks for one plan, not one per half."""
    home = await _home(hass, HEADS["single_setpoint"]())
    await pass_time(hass, freezer, 61)
    coord = home.coord
    zone = coord.zones[0]
    seen: list[tuple[bool, float]] = []
    asked: list[tuple[bool, float]] = []
    compute = coord._compute
    request = coord.async_request_refresh

    def _compute() -> Any:
        seen.append((zone.enable, zone.target))
        return compute()

    async def _request() -> None:
        asked.append((zone.enable, zone.target))
        await request()

    monkeypatch.setattr(coord, "_compute", _compute)
    monkeypatch.setattr(coord, "async_request_refresh", _request)
    await _combined(home)
    assert asked == [(True, ASKED)]
    assert seen and set(seen) == {(True, ASKED)}


def _watch_thermostat(home: Home) -> list[tuple[Any, ...]]:
    """Each state the first room's thermostat is written with from now on, as an automation
    triggered on it reads it: its mode and its target, or its Heat to and Cool to."""
    shown: list[tuple[Any, ...]] = []
    thermostat = home.eid("_primary_thermostat")

    def _changed(event: Any) -> None:
        state = event.data["new_state"]
        if event.data["entity_id"] == thermostat and state is not None:
            shown.append((
                state.state, *(state.attributes.get(key) for key in (
                    "temperature", "target_temp_low", "target_temp_high",
                )),
            ))

    home.hass.bus.async_listen("state_changed", _changed)
    return shown


async def test_the_thermostat_never_shows_half_of_a_combined_request(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """A room that is off is turned on at a new target in one call. Its thermostat goes from
    off at the old target to on at the new one, with no state between them."""
    home = await _home(hass, HEADS["single_setpoint"]())
    await pass_time(hass, freezer, 61)
    shown = _watch_thermostat(home)
    await _combined(home)
    assert shown
    assert set(shown) == {("heat_cool", ASKED, None, None)}


async def test_a_range_rooms_thermostat_never_shows_half_of_a_combined_request(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """The same for a dual-setpoint room turned on with a new Heat to and Cool to. Its
    thermostat showed the new range with the room still off first, for one state write."""
    home = await _home(hass, HEADS["range"](), first_room={ZONE_DUAL_SETPOINT: True})
    await pass_time(hass, freezer, 61)
    shown = _watch_thermostat(home)
    await home.thermostat(
        "set_temperature", hvac_mode="heat_cool", target_temp_low=17.0, target_temp_high=19.0,
    )
    assert shown
    assert set(shown) == {("heat_cool", None, 17.0, 19.0)}
    # The range's own numbers show it at once too, with no plan needed first.
    assert float(home.state("_primary_target_low").state) == 17.0
    assert float(home.state("_primary_target_high").state) == 19.0


async def test_the_rooms_switch_and_number_show_what_a_thermostat_request_did(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """The switch and the number keep their entity IDs and show the result at once, as state
    changes an automation can trigger on, with no plan needed first."""
    home = await _home(hass, HEADS["single_setpoint"]())
    await pass_time(hass, freezer, 61)
    number, switch = home.eid("_primary_target"), home.eid("_primary_enable")
    changes: list[tuple[str, str]] = []
    hass.bus.async_listen(
        "state_changed",
        lambda event: changes.append((event.data["entity_id"], event.data["new_state"].state)),
    )
    await _combined(home)
    assert (number, str(ASKED)) in changes
    assert (switch, "on") in changes
    assert float(hass.states.get(number).state) == ASKED
    assert hass.states.get(switch).state == "on"
    assert home.coord.zones[0].target_source == "home_assistant"
    await home.thermostat("turn_off")
    assert hass.states.get(switch).state == "off"
    assert home.eid("_primary_target") == number
    assert home.eid("_primary_enable") == switch


# -- a refused request leaves nothing half applied -------------------------------------------
async def test_a_refused_range_leaves_the_room_off_and_its_range_as_it_was(
    hass: HomeAssistant, freezer: Any,
) -> None:
    home = await _home(hass, HEADS["range"](), first_room={ZONE_DUAL_SETPOINT: True})
    zone = home.coord.zones[0]
    before = (zone.enable, zone.target, zone.target_low, zone.target_high)
    assert before[0] is False
    home.calls.clear()
    with pytest.raises(ServiceValidationError) as refused:
        await home.thermostat(
            "set_temperature", hvac_mode="heat_cool",
            target_temp_low=zone.target_low + 2, target_temp_high=zone.target_low + 2.5,
        )
    assert refused.value.translation_key == "range_too_narrow"
    assert (zone.enable, zone.target, zone.target_low, zone.target_high) == before
    assert home.state("_primary_enable").state == "off"
    assert home.sent() == []


async def test_a_refused_dry_pick_leaves_the_target_as_it_was(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """Dry asked for with a new target on a room that does not offer Dry: the mode is refused,
    and the target that came with it is not applied either."""
    heads = [ParkedHead("a"), ParkedHead("b")]
    home = await _home(hass, heads, first_room={ZONE_ALLOW_DRY: True})
    await home.switch("_coordinator_enable", False)  # Dry is refused while the Coordinator is off
    zone = home.coord.zones[0]
    with pytest.raises(ServiceValidationError) as refused:
        await home.thermostat("set_temperature", hvac_mode="dry", temperature=ASKED)
    assert refused.value.translation_key == "dry_coordinator_off"
    assert (zone.enable, zone.target) == (False, SAVED)
    assert float(home.state("_primary_target").state) == SAVED


# -- acceptance 5: the thermostat works with the room's helper entities disabled -------------
async def _disable_and_reload(home: Home, *suffixes: str) -> None:
    registry = er.async_get(home.hass)
    for suffix in suffixes:
        registry.async_update_entity(home.eid(suffix), disabled_by=er.RegistryEntryDisabler.USER)
    assert await home.hass.config_entries.async_reload(home.entry.entry_id)
    await home.hass.async_block_till_done()
    for suffix in suffixes:
        assert home.hass.states.get(home.eid(suffix)) is None, f"{suffix} is still running"


async def _f_home(hass: HomeAssistant) -> Home:
    """A °F house, both rooms on at 70 °F."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    heads = [MockHead("a"), MockHead("b")]
    await register(hass, {ESPHOME: heads})
    entry = await setup_rooms(hass, [(heads[0], {}), (heads[1], {})], temps=(70.0, 70.0), enable=False)
    for slug in ("primary", "secondary"):
        await _set_target(hass, _eid(hass, entry, f"_{slug}_target"), 70.0)
    home = Home(hass, entry, heads)
    for suffix in ("_primary_enable", "_secondary_enable", "_coordinator_enable"):
        await home.switch(suffix, True)
    return home


async def test_set_temperature_works_with_the_target_number_disabled(hass: HomeAssistant) -> None:
    """The audit's first case: the target number disabled in the entity registry, a reload,
    then 74 °F asked on the thermostat. It stayed at 70 and the call returned without error."""
    home = await _f_home(hass)
    await _disable_and_reload(home, "_primary_target")
    assert home.coord.zones[0].target == 70.0
    await home.thermostat("set_temperature", temperature=74)
    assert home.coord.zones[0].target == 74.0
    assert home.state("_primary_thermostat").attributes["temperature"] == 74
    await home.coord.async_refresh()
    await hass.async_block_till_done()
    assert home.hass.states.get(home.eid("_plan")).attributes["zones"][0]["target"] == 74.0


async def test_turn_off_works_with_the_enable_switch_disabled(hass: HomeAssistant) -> None:
    """The audit's second case: the enable switch disabled, a reload, then Off on the
    thermostat. The room stayed enabled and the call returned without error."""
    home = await _f_home(hass)
    await _disable_and_reload(home, "_primary_enable")
    assert home.coord.zones[0].enable is True
    assert home.state("_primary_thermostat").state == "heat_cool"
    await home.thermostat("turn_off")
    assert home.coord.zones[0].enable is False
    assert home.state("_primary_thermostat").state == "off"
    await home.thermostat("set_hvac_mode", hvac_mode="heat_cool")
    assert home.coord.zones[0].enable is True
    assert home.state("_primary_thermostat").state == "heat_cool"


async def test_a_combined_request_works_with_both_helpers_disabled_and_survives_a_reload(
    hass: HomeAssistant,
) -> None:
    """With both disabled the room's state has no entity of its own to restore from: the room
    state store keeps it, so a second reload finds what the thermostat was asked for."""
    home = await _f_home(hass)
    await home.thermostat("turn_off")
    await _disable_and_reload(home, "_primary_target", "_primary_enable")
    await home.thermostat("set_temperature", hvac_mode="heat_cool", temperature=74)
    zone = home.coord.zones[0]
    assert (zone.enable, zone.target) == (True, 74.0)
    assert await hass.config_entries.async_reload(home.entry.entry_id)
    await hass.async_block_till_done()
    zone = home.coord.zones[0]
    assert (zone.enable, zone.target) == (True, 74.0)
    assert home.state("_primary_thermostat").state == "heat_cool"


# -- acceptance 6: the thermostat and the target number round the same way --------------------
QUARTERS_C = (20.25, 20.75, 21.25, 21.75, 22.25)
# Half up, the rule the head's own grid uses (units.snap_to_step).
HALF_UP_C = (20.5, 21.0, 21.5, 22.0, 22.5)


async def _asked_both_ways(home: Home, value: float, elsewhere: float) -> tuple[float, float]:
    """The target the room takes for ``value`` asked on its thermostat, and on its number, the
    target moved ``elsewhere`` in between."""
    zone = home.coord.zones[0]
    await home.thermostat("set_temperature", temperature=value)
    by_thermostat = zone.target
    await _set_target(home.hass, home.eid("_primary_target"), elsewhere)
    assert zone.target == elsewhere
    await _set_target(home.hass, home.eid("_primary_target"), value)
    return by_thermostat, zone.target


@pytest.mark.parametrize(("asked", "rounded"), list(zip(QUARTERS_C, HALF_UP_C, strict=True)))
async def test_a_quarter_degree_rounds_the_same_on_the_thermostat_and_the_number(
    hass: HomeAssistant, asked: float, rounded: float,
) -> None:
    """The audit's five temperatures on a 0.5 °C room: three of them split (21.25 gave 21.0 on
    the thermostat and 21.5 on the number), because the thermostat rounded a tie to the even
    step before the shared rule saw it."""
    home = await _home(hass, HEADS["single_setpoint"](), first_on=True, saved=ROOM)
    assert await _asked_both_ways(home, asked, 24.0) == (rounded, rounded)


async def test_every_quarter_degree_fahrenheit_rounds_the_same_on_a_half_degree_head(
    hass: HomeAssistant,
) -> None:
    """The Fahrenheit display case: a 16 to 31 °C head on 0.5 °C steps in a °F house, shown to
    half a degree. Every quarter degree from 62 to 86 lands on the same target either way."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    heads = [ParkedHead("a"), ParkedHead("b")]
    await register(hass, {ESPHOME: heads})
    entry = await setup_rooms(hass, [(heads[0], {}), (heads[1], {})], temps=(70.0, 70.0), enable=False)
    home = Home(hass, entry, heads)
    assert home.state("_primary_thermostat").attributes["target_temp_step"] == 0.5
    low, high = (home.state("_primary_target").attributes[key] for key in ("min", "max"))
    split = {}
    value = max(low, 62.0)
    while value <= min(high, 86.0):
        by_thermostat, by_number = await _asked_both_ways(home, value, low)
        if by_thermostat != by_number:
            split[value] = (by_thermostat, by_number)
        value += 0.25
    assert split == {}
