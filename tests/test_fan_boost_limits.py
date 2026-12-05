"""A room's own fan boost limits (#184): the slowest and fastest of its head's speeds boost runs.

The room page offers them only for a head that lists a speed boost can write, as a dropdown of
that head's own speeds. Blank stores nothing and leaves the room as it was: its head's whole
range, up to the entry's Fan boost top speed. The limits bound boost alone: a speed someone
picks is held wherever it is, and the room thermostat keeps listing every speed of the head.
Boost bands on a full head: up into low, medium, middle and high at 1, 2, 3 and 4 °F off
target, down below 0.5, 1.5, 2.5 and 3.5. Every room, head and value is invented.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.mxz_coordinator.const import (
    CONF_ZONES,
    ZONE_DRIFT_WARMER_BY,
    ZONE_FAN_BOOST_MAX,
    ZONE_FAN_BOOST_MIN,
)
from tests.flow_pages import (
    fields,
    marker_of,
    open_options_page,
    prefilled,
    sections,
    submit,
    suggested,
)
from tests.property_rig import TARGET, Rig, open_rig

FULL = ["auto", "quiet", "low", "medium", "middle", "high"]
CASSETTE = ["auto", "low", "medium", "high"]


async def _head_lists(rig: Rig, modes: list[str]) -> None:
    head = rig.heads[0]
    head._attr_fan_modes = modes
    head.async_write_ha_state()
    await rig.hass.async_block_till_done()
    await rig.settle()


def _room(rig: Rig) -> dict[str, Any]:
    return rig.entry.data[CONF_ZONES][0]


# -- the room page -------------------------------------------------------------------------------


async def test_the_room_page_offers_the_heads_own_speeds_blank_by_default(
    hass: HomeAssistant, freezer: Any
) -> None:
    rig = await open_rig(hass, freezer)
    try:
        await _head_lists(rig, ["auto", "High", "low", "Medium", "turbo"])
        before = dict(_room(rig))
        result = await open_options_page(hass, rig.entry, "room_1")
        assert set(sections(result)["fan"].schema.schema) == {"room_fan_boost_min", "room_fan_boost_max"}
        for key in ("room_fan_boost_min", "room_fan_boost_max"):
            assert marker_of(result, key)[1].config["options"] == ["low", "Medium", "High"]
            assert suggested(result, key) is None
        result = await submit(hass.config_entries.options, result, prefilled(result))
        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert _room(rig) == before  # an untouched save stores nothing new
    finally:
        await rig.close()


async def test_limits_are_stored_as_picked_and_a_blank_clears_one(
    hass: HomeAssistant, freezer: Any
) -> None:
    rig = await open_rig(hass, freezer)
    manager = hass.config_entries.options
    try:
        result = await open_options_page(hass, rig.entry, "room_1")
        await submit(manager, result, {
            **prefilled(result), "room_fan_boost_min": "medium", "room_fan_boost_max": "middle",
        })
        await hass.async_block_till_done()
        assert (_room(rig)[ZONE_FAN_BOOST_MIN], _room(rig)[ZONE_FAN_BOOST_MAX]) == ("medium", "middle")
        result = await open_options_page(hass, rig.entry, "room_1")
        assert (suggested(result, "room_fan_boost_min"), suggested(result, "room_fan_boost_max")) == (
            "medium", "middle",
        )
        cleared = {key: value for key, value in prefilled(result).items() if key != "room_fan_boost_min"}
        await submit(manager, result, cleared)  # a cleared dropdown is left out of the form
        await hass.async_block_till_done()
        assert ZONE_FAN_BOOST_MIN not in _room(rig)
        assert _room(rig)[ZONE_FAN_BOOST_MAX] == "middle"
    finally:
        await rig.close()


@pytest.mark.parametrize(("low", "high", "refused"), [
    ("high", "low", True),
    ("middle", "medium", True),  # middle is the faster of the two
    ("medium", "middle", False),
    ("medium", "medium", False),
])
async def test_a_slowest_speed_faster_than_the_fastest_is_refused(
    hass: HomeAssistant, freezer: Any, low: str, high: str, refused: bool
) -> None:
    rig = await open_rig(hass, freezer)
    try:
        before = dict(_room(rig))
        result = await open_options_page(hass, rig.entry, "room_1")
        result = await submit(hass.config_entries.options, result, {
            **prefilled(result), "room_fan_boost_min": low, "room_fan_boost_max": high,
        })
        await hass.async_block_till_done()
        if refused:
            assert result["type"] is FlowResultType.FORM
            assert result["errors"] == {"fan": "fan_boost_inverted"}
            assert _room(rig) == before
        else:
            assert result["type"] is FlowResultType.CREATE_ENTRY
            assert (_room(rig)[ZONE_FAN_BOOST_MIN], _room(rig)[ZONE_FAN_BOOST_MAX]) == (low, high)
    finally:
        await rig.close()


@pytest.mark.parametrize("modes", [["auto", "turbo", "silent"], None], ids=["unordered", "no_fan"])
async def test_a_head_without_a_boost_speed_shows_no_limits_and_keeps_the_stored_ones(
    hass: HomeAssistant, freezer: Any, modes: list[str] | None
) -> None:
    rig = await open_rig(hass, freezer, first_room={ZONE_FAN_BOOST_MIN: "low"})
    try:
        await _head_lists(rig, modes)  # type: ignore[arg-type]
        result = await open_options_page(hass, rig.entry, "room_1")
        assert not {"room_fan_boost_min", "room_fan_boost_max"} & set(fields(result))
        # No section either: the frontend draws an empty section as a heading with nothing in it.
        assert "fan" not in sections(result)
        await submit(hass.config_entries.options, result, prefilled(result))
        await hass.async_block_till_done()
        assert _room(rig)[ZONE_FAN_BOOST_MIN] == "low"
    finally:
        await rig.close()


async def test_a_stored_limit_the_head_no_longer_lists_is_offered_and_kept(
    hass: HomeAssistant, freezer: Any
) -> None:
    """Saving the page for something else never drops it; clearing it is the person's call."""
    rig = await open_rig(hass, freezer, first_room={ZONE_FAN_BOOST_MAX: "middle"})
    try:
        await _head_lists(rig, CASSETTE)
        result = await open_options_page(hass, rig.entry, "room_1")
        assert marker_of(result, "room_fan_boost_max")[1].config["options"] == [
            "low", "medium", "high", "middle",
        ]
        assert marker_of(result, "room_fan_boost_min")[1].config["options"] == ["low", "medium", "high"]
        await submit(hass.config_entries.options, result, prefilled(result))
        await hass.async_block_till_done()
        assert _room(rig)[ZONE_FAN_BOOST_MAX] == "middle"
    finally:
        await rig.close()


# -- boost on the running integration --------------------------------------------------------------


async def _climb_and_settle(rig: Rig) -> list[str]:
    """6 °F off, down through 2.2 and 1.2, then at target: what the head was sent."""
    for off in (6, 2.2, 1.2, 0):
        await rig.temp(0, TARGET + off)
    return rig.heads[0].fan_writes


@pytest.mark.parametrize(("room", "sent"), [
    ({}, ["high", "medium", "low", "auto"]),
    ({ZONE_FAN_BOOST_MIN: "medium", ZONE_FAN_BOOST_MAX: "middle"}, ["middle", "medium", "auto"]),
    ({ZONE_FAN_BOOST_MAX: "low"}, ["low", "auto"]),
], ids=["blank_is_the_whole_range", "medium_to_middle", "at_most_low"])
async def test_boost_runs_between_the_rooms_limits(
    hass: HomeAssistant, freezer: Any, room: dict[str, str], sent: list[str]
) -> None:
    rig = await open_rig(hass, freezer, first_room=room)
    try:
        assert await _climb_and_settle(rig) == sent
        assert rig.fan_held() is False
    finally:
        await rig.close()


async def test_a_small_run_starts_on_the_rooms_slowest_speed(
    hass: HomeAssistant, freezer: Any
) -> None:
    """0.7 °F off is quiet's band on a full head; this room's slowest boost speed is medium."""
    rig = await open_rig(
        hass, freezer, first_room={ZONE_DRIFT_WARMER_BY: 0.5, ZONE_FAN_BOOST_MIN: "medium"},
    )
    try:
        await rig.temp(0, TARGET + 0.7)
        assert rig.heads[0].mode == "cool"
        assert rig.heads[0].fan == "medium"
    finally:
        await rig.close()


@pytest.mark.parametrize(("entry_top", "room", "fan"), [
    ("medium", {ZONE_FAN_BOOST_MAX: "high"}, "high"),  # the room's top replaces the entry's
    ("high", {ZONE_FAN_BOOST_MAX: "low"}, "low"),
    ("low", {ZONE_FAN_BOOST_MIN: "middle"}, "middle"),  # a room's slowest above it wins
    ("medium", {}, "medium"),  # nothing set: the entry's top, as before
])
async def test_the_rooms_limits_and_the_entrys_top_speed(
    hass: HomeAssistant, freezer: Any, entry_top: str, room: dict[str, str], fan: str
) -> None:
    rig = await open_rig(hass, freezer, fan_max=entry_top, first_room=room)
    try:
        await rig.temp(0, TARGET + 6)
        assert rig.heads[0].fan == fan
    finally:
        await rig.close()


async def test_a_speed_picked_outside_the_limits_is_held(hass: HomeAssistant, freezer: Any) -> None:
    rig = await open_rig(hass, freezer, first_room={ZONE_FAN_BOOST_MIN: "medium"})
    try:
        await rig.temp(0, TARGET + 2.2)
        assert rig.heads[0].fan == "medium"
        await rig.person_fan("quiet")
        await rig.temp(0, TARGET + 6)
        assert rig.heads[0].fan == "quiet"
        assert rig.fan_held() is True
        assert rig.fan_auto_switch() == "off"
        assert rig.heads[0].fan_writes == ["medium"]
    finally:
        await rig.close()


async def test_the_room_thermostat_still_lists_every_speed_of_the_head(
    hass: HomeAssistant, freezer: Any
) -> None:
    rig = await open_rig(
        hass, freezer, first_room={ZONE_FAN_BOOST_MIN: "medium", ZONE_FAN_BOOST_MAX: "middle"},
    )
    try:
        room = hass.states.get(rig.eid("_primary_thermostat"))
        assert room.attributes["fan_modes"] == FULL
    finally:
        await rig.close()


async def test_a_limit_the_head_doesnt_list_is_named_and_not_applied(
    hass: HomeAssistant, freezer: Any
) -> None:
    rig = await open_rig(hass, freezer, first_room={ZONE_FAN_BOOST_MAX: "middle"})
    try:
        await _head_lists(rig, CASSETTE)
        await rig.temp(0, TARGET + 6)
        assert rig.heads[0].fan == "high"
        reasons = json.dumps(rig.row(0)["control_reasons"])
        assert "fan boost limit middle is not a speed the head lists" in reasons
        assert "fan boost limit" not in json.dumps(rig.row(1)["control_reasons"])
    finally:
        await rig.close()
