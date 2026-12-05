"""Fan boost on heads that list their own fan speeds (#184), on the real integration.

The reporter's ceiling cassettes don't list every speed of MXZ's standard five (quiet, low,
medium, middle, high). Each test drives a real entry whose head lists fewer, other or
differently written speeds, and reads what the head was sent and shows. The expectation is the
rule fan boost states: a running head gets one of its own speeds, chosen by how far its room is
off target, and a satisfied head gets its own auto back. The bands are those of a full head:
up into low, medium, middle and high at 1, 2, 3 and 4 °F off target, back down below 0.5, 1.5,
2.5 and 3.5. A head that lacks a speed covers that band with the speed below it (the bottom
speed covers everything under it). Every room, head and value is invented; nothing here is a
hardware result.
"""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.util.unit_system import METRIC_SYSTEM, US_CUSTOMARY_SYSTEM

from custom_components.mxz_coordinator.const import (
    HEAD_TYPE_CLOUD,
    STARTUP_RECOVER_DELAY,
    ZONE_DRIFT_WARMER_BY,
    ZONE_HEAD_TYPE,
)
from tests.cloud_heads import (
    COMFORT,
    MELCLOUD,
    SENSORS,
    ComfortHead,
    MelcloudHead,
    past_startup,
    past_window,
    recompute,
    record,
    register,
    setup_rooms,
    writes,
)
from tests.property_rig import TARGET, Rig, open_rig
from tests.restart import stopped
from tests.test_cloud_heads import _driven
from tests.test_fan_hold_restore import _plant_stale_fan_auto

CASSETTE = ["auto", "low", "medium", "high"]  # no quiet, no middle
NO_HIGH = ["auto", "quiet", "low", "medium", "middle"]
NO_MIDDLE = ["auto", "quiet", "low", "medium", "high"]


async def _head_lists(rig: Rig, modes: list[str], shown: str | None = None) -> None:
    head = rig.heads[0]
    head._attr_fan_modes = modes
    if shown is not None:
        head._attr_fan_mode = shown
    head.async_write_ha_state()
    await rig.hass.async_block_till_done()
    await rig.settle()


async def test_a_cassette_without_middle_comes_down_off_high(hass: HomeAssistant, freezer: Any) -> None:
    """Coming down from high to 3.2 °F off, a full head steps to middle (below 3.5). A head
    without middle takes the speed below it, medium. Base wrote nothing and left high on."""
    rig = await open_rig(hass, freezer)
    try:
        await _head_lists(rig, CASSETTE)
        await rig.temp(0, TARGET + 6)
        assert rig.heads[0].fan == "high"
        await rig.temp(0, TARGET + 3.2)
        assert rig.heads[0].fan == "medium"
        assert rig.heads[0].fan_writes == ["high", "medium"]
        await rig.temp(0, TARGET + 0.7)
        assert rig.heads[0].fan == "low"
        await rig.temp(0, TARGET)
        assert rig.heads[0].fan == "auto"
        assert rig.fan_held() is False
    finally:
        await rig.close()


async def test_a_cassette_without_quiet_starts_a_small_run_on_low(
    hass: HomeAssistant, freezer: Any
) -> None:
    """A room set to start cooling 0.5 °F over target runs at 0.7 °F: a full head gets quiet.
    A head without quiet gets its slowest speed, low. Base wrote nothing: the head stayed on
    its own auto while boost counted it as driven."""
    rig = await open_rig(hass, freezer, first_room={ZONE_DRIFT_WARMER_BY: 0.5})
    try:
        await _head_lists(rig, CASSETTE)
        await rig.temp(0, TARGET + 0.7)
        assert rig.heads[0].mode == "cool"
        assert rig.heads[0].fan == "low"
    finally:
        await rig.close()


async def test_a_head_without_high_runs_its_fastest_speed_far_off_target(
    hass: HomeAssistant, freezer: Any
) -> None:
    """6 °F off, a full head runs high. A head without high runs middle. Base wrote nothing and
    left the head on its own auto exactly when the room needed the most air."""
    rig = await open_rig(hass, freezer)
    try:
        await _head_lists(rig, NO_HIGH)
        await rig.temp(0, TARGET + 6)
        assert rig.heads[0].fan == "middle"
        assert rig.fan_held() is False
    finally:
        await rig.close()


async def test_numbered_speeds_are_boosted(hass: HomeAssistant, freezer: Any) -> None:
    """A head listing auto and 1 to 5 (as the MELCloud head in tests/cloud_heads.py does) runs 5
    far off target, 3 at 2.2 °F (five numbered speeds have the five standard bands) and is
    handed back auto at target. Base never wrote it a speed."""
    rig = await open_rig(hass, freezer)
    try:
        await _head_lists(rig, ["auto", "1", "2", "3", "4", "5"])
        await rig.temp(0, TARGET + 6)
        assert rig.heads[0].fan == "5"
        await rig.temp(0, TARGET + 2.2)
        assert rig.heads[0].fan == "3"
        await rig.temp(0, TARGET)
        assert rig.heads[0].fan == "auto"
        assert rig.heads[0].fan_writes == ["5", "3", "auto"]
    finally:
        await rig.close()


async def test_three_numbered_speeds_spread_over_the_bands(hass: HomeAssistant, freezer: Any) -> None:
    """Three numbered speeds sit where quiet, medium and high would on a five-speed head spread
    evenly: 3 from 4 °F, 2 from 2 °F (back down below 3.5 and 1.5)."""
    rig = await open_rig(hass, freezer)
    try:
        await _head_lists(rig, ["auto", "3", "1", "2"])  # Home Assistant doesn't sort the list
        await rig.temp(0, TARGET + 6)
        assert rig.heads[0].fan == "3"
        await rig.temp(0, TARGET + 2.2)
        assert rig.heads[0].fan == "2"
        await rig.temp(0, TARGET + 1.2)
        assert rig.heads[0].fan == "1"
    finally:
        await rig.close()


async def test_capitalized_speeds_and_auto_are_driven_with_the_heads_own_words(
    hass: HomeAssistant, freezer: Any
) -> None:
    """A head that writes its speeds capitalized gets them written back the same way, its Fan
    auto switch works, and a person's pick is held. Base found no "auto" and left it alone."""
    rig = await open_rig(hass, freezer)
    try:
        await _head_lists(rig, ["Auto", "Quiet", "Low", "Medium", "Middle", "High"], shown="Auto")
        assert rig.fan_auto_switch() == "on"
        await rig.temp(0, TARGET + 6)
        assert rig.heads[0].fan == "High"
        await rig.temp(0, TARGET)
        assert rig.heads[0].fan == "Auto"
        await rig.temp(0, TARGET + 2.2)
        assert rig.heads[0].fan == "Medium"
        await rig.person_fan("Quiet")
        assert rig.fan_held() is True
        assert rig.fan_auto_switch() == "off"
        await rig.temp(0, TARGET + 6)
        assert rig.heads[0].fan == "Quiet"
        assert rig.heads[0].fan_writes == ["High", "Auto", "Medium"]
    finally:
        await rig.close()


async def test_a_start_with_nothing_saved_reads_a_reduced_heads_speed_as_boosts(
    hass: HomeAssistant, freezer: Any
) -> None:
    """MXZ left a head without middle on medium 3.2 °F off target (it steps up to high at 4).
    A start that lost the fan record reads that medium as boost's own speed, not a person's.
    Base compared it with the full ladder, where 3.2 °F is middle, and held it."""
    rig = await open_rig(hass, freezer)
    try:
        await _head_lists(rig, NO_MIDDLE)
        await rig.temp(0, TARGET + 2.2)
        await rig.temp(0, TARGET + 3.2)
        assert rig.heads[0].fan == "medium"
        async with stopped(hass, rig.entry):
            await _plant_stale_fan_auto(hass, rig.entry, "on")
        await rig.later(STARTUP_RECOVER_DELAY + 1)  # the first apply reads the head
        assert rig.heads[0].fan == "medium"
        assert rig.fan_held() is False
        assert rig.fan_auto_switch() == "on"
        await rig.temp(0, TARGET + 4.2)
        assert rig.heads[0].fan == "high"
    finally:
        await rig.close()


async def test_a_start_with_nothing_saved_still_holds_a_speed_off_the_band(
    hass: HomeAssistant, freezer: Any
) -> None:
    """The control for the test above: on the same head, a speed boost would not stay on at
    3.2 °F (low) is a person's pick from before the start, and holds."""
    rig = await open_rig(hass, freezer)
    try:
        await _head_lists(rig, NO_MIDDLE)
        await rig.temp(0, TARGET + 3.2)
        async with stopped(hass, rig.entry):
            await _plant_stale_fan_auto(hass, rig.entry, "on")
            rig.heads[0].person_fan("low")
        await rig.later(STARTUP_RECOVER_DELAY + 1)
        assert rig.fan_held() is True
        assert rig.heads[0].fan == "low"
    finally:
        await rig.close()


async def test_fan_auto_off_tapped_while_a_started_head_lists_no_speeds_holds_nothing(
    hass: HomeAssistant, freezer: Any
) -> None:
    """Boost left the head on medium, 2.2 °F off. It starts listing only its auto and showing
    no speed, and Fan auto off is tapped then: nothing to hold, so it is ignored. The head then
    lists its speeds and shows medium, MXZ's own speed from before the stop. Boost keeps
    driving it. (With no list at all the switch is unavailable and the tap never arrives.)"""
    rig = await open_rig(hass, freezer, temps=(TARGET + 2.2, TARGET))
    head = rig.heads[0]
    try:
        assert head.fan == "medium"
        async with stopped(hass, rig.entry):
            head._attr_fan_modes = ["auto"]
            head._attr_fan_mode = None
            head.async_write_ha_state()
        await rig.switch("_primary_fan_auto", False)
        assert rig.fan_auto_switch() == "on"
        await _head_lists(rig, NO_MIDDLE, shown="medium")
        assert rig.fan_held() is False
        assert rig.fan_auto_switch() == "on"
        await rig.temp(0, TARGET + 4.2)
        assert head.fan == "high"
    finally:
        await rig.close()


def _fans(calls: Any, head: Any) -> list[str]:
    return [w[1]["fan_mode"] for w in writes(calls, head.entity_id) if w[0] == "set_fan_mode"]


async def test_a_cloud_head_spends_no_step_on_a_speed_it_doesnt_list(hass: HomeAssistant) -> None:
    """comfort_HA's Kumo head lists no middle. Climbing 10 °F off, one speed per five minutes,
    it gets low, medium and high in three steps. Base spent a fourth step passing middle."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    heads = [ComfortHead("a", mode="fan_only"), ComfortHead("b", mode="fan_only")]
    for head in heads:
        head.delayed = False
    await register(hass, {COMFORT: heads})
    entry = await setup_rooms(hass, [(head, {ZONE_HEAD_TYPE: HEAD_TYPE_CLOUD}) for head in heads])
    a = heads[0]
    await past_startup(hass, entry)
    calls = record(hass)
    await _driven(hass, entry, SENSORS[0], 60)
    past_window(entry, a.entity_id, 210)  # 300 s since the start, which counts as a step
    await recompute(hass, entry)
    assert _fans(calls, a) == ["low"]
    past_window(entry, a.entity_id, 300)
    await recompute(hass, entry)
    assert _fans(calls, a) == ["low", "medium"]
    past_window(entry, a.entity_id, 300)
    await recompute(hass, entry)
    assert _fans(calls, a) == ["low", "medium", "high"]
    assert a.device["fan"] == "high"


async def test_a_melcloud_head_is_boosted(hass: HomeAssistant) -> None:
    """A MELCloud head (auto, 1 to 5) 5 °C under target climbs one numbered speed per step,
    from one above its slowest, as a Kumo head's climb starts at low. Base never sent it a
    fan speed."""
    hass.config.units = METRIC_SYSTEM
    heads = [MelcloudHead("a", mode="fan_only"), MelcloudHead("b", mode="fan_only")]
    await register(hass, {MELCLOUD: heads})
    entry = await setup_rooms(hass, [(head, {ZONE_HEAD_TYPE: HEAD_TYPE_CLOUD}) for head in heads])
    a = heads[0]
    await past_startup(hass, entry)
    calls = record(hass)
    await _driven(hass, entry, SENSORS[0], 16)
    for _ in range(3):
        past_window(entry, a.entity_id, 300)
        await recompute(hass, entry)
        a.poll()
        await hass.async_block_till_done()
    assert _fans(calls, a) == ["2", "3", "4"]
    assert a.device["fan"] == "4"
