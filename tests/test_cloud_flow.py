"""Cloud heads (beta): choosing a head type in setup and on the room page.

Setup suggests the type from the head's entity platform (melcloud, kumo,
kumo_cloud) and the user confirms it; the room page suggests nothing, so a
room with no stored type shows local there. An ESPHome head is always local.
What is stored: ``head_type: cloud``, or ``head_type: local`` where the platform
suggested cloud and the user kept local, and otherwise nothing, so every
entry stored before this option, and every CN105 room, reads local and stores
exactly what it stored before.
"""

from __future__ import annotations

from typing import Any

import pytest
from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.util.unit_system import METRIC_SYSTEM, US_CUSTOMARY_SYSTEM

from custom_components.mxz_coordinator.const import (
    DOMAIN,
    HEAD_TYPE_CLOUD,
    HEAD_TYPE_LOCAL,
    VOTE_BASIS_ACTION,
    ZONE_CONFIRM_WAIT,
    ZONE_DRIFT_COOLER_BY,
    ZONE_DRIVE_OFFSET,
    ZONE_DRIVE_OFFSET_UNIT,
    ZONE_HEAD_TYPE,
    ZONE_WRITE_INTERVAL,
)
from tests.cloud_heads import (
    COMFORT,
    ESPHOME,
    MELCLOUD,
    SENSORS,
    ComfortHead,
    MelcloudHead,
    register,
    row,
    set_room,
    setup_rooms,
)
from tests.flow_pages import (
    default,
    fields,
    nest,
    open_options_page,
    prefilled,
    sections,
    submit,
)
from tests.one_home import room_ids, room_list, stored_rooms


async def _heads(hass: HomeAssistant, platforms: list[str]) -> list[Any]:
    """One head per platform, in this order, registered on that platform."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    heads = [
        (MelcloudHead if platform == MELCLOUD else ComfortHead)(chr(ord("a") + index), mode="fan_only")
        for index, platform in enumerate(platforms)
    ]
    groups: dict[str, list[Any]] = {}
    for platform, head in zip(platforms, heads):
        groups.setdefault(platform, []).append(head)
    await register(hass, groups)
    for sensor in SENSORS[: len(heads)]:
        await set_room(hass, sensor, 70)
    return heads


async def _setup_to_names(hass: HomeAssistant, heads: list[Any]) -> dict[str, Any]:
    manager = hass.config_entries.flow
    result = await manager.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await manager.async_configure(
        result["flow_id"], {"heads": [head.entity_id for head in heads]}
    )
    assert result["step_id"] == "rooms", result
    return await manager.async_configure(result["flow_id"], {})


async def _finish(hass: HomeAssistant, result: dict[str, Any], count: int) -> dict[str, Any]:
    manager = hass.config_entries.flow
    assert result["step_id"] == "sensors", result
    result = await manager.async_configure(
        result["flow_id"], {f"sensor_{i + 1}": SENSORS[i] for i in range(count)}
    )
    assert result["step_id"] == "review", result
    summary = result["description_placeholders"]["summary"]
    result = await manager.async_configure(result["flow_id"], {"next_step_id": "finish"})
    assert result["type"] is FlowResultType.CREATE_ENTRY, result
    result["summary"] = summary
    return result


async def test_setup_asks_only_for_the_cloud_platform_heads(hass: HomeAssistant) -> None:
    heads = await _heads(hass, [ESPHOME, MELCLOUD, COMFORT])
    result = await _setup_to_names(hass, heads)
    assert result["step_id"] == "head_type"
    assert fields(result) == ["head_type_2", "head_type_3"]
    assert default(result, "head_type_2") == HEAD_TYPE_CLOUD  # pre-filled
    assert default(result, "head_type_3") == HEAD_TYPE_CLOUD
    assert "(melcloud)" in result["description_placeholders"]["rooms"]
    assert "(kumo_cloud)" in result["description_placeholders"]["rooms"]
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"head_type_2": HEAD_TYPE_CLOUD, "head_type_3": HEAD_TYPE_LOCAL}
    )
    result = await _finish(hass, result, 3)
    zones = stored_rooms(result["data"])
    assert ZONE_HEAD_TYPE not in zones[0]  # ESPHome: never asked, nothing stored
    assert zones[1][ZONE_HEAD_TYPE] == HEAD_TYPE_CLOUD
    assert (zones[1]["vane_vertical"], zones[1]["vane_horizontal"], zones[1]["stage_sensor"]) == (
        None, None, None,
    )
    assert zones[2][ZONE_HEAD_TYPE] == HEAD_TYPE_LOCAL  # suggested cloud, kept local
    assert result["summary"].count("Head type: cloud (beta)") == 1
    for key in ("head_type_2", "head_type_3"):
        assert key not in {**result["data"], **result["options"]}


async def test_setup_with_no_cloud_platform_head_has_no_new_step(hass: HomeAssistant) -> None:
    heads = await _heads(hass, [ESPHOME, ESPHOME])
    result = await _setup_to_names(hass, heads)
    result = await _finish(hass, result, 2)
    assert all(ZONE_HEAD_TYPE not in zone for zone in stored_rooms(result["data"]))
    assert "Head type" not in result["summary"]


async def _entry(hass: HomeAssistant, platforms: list[str], extras: list[dict] | None = None):
    heads = await _heads(hass, platforms)
    extras = extras or [{} for _ in heads]
    return heads, await setup_rooms(hass, list(zip(heads, extras)), enable=False)


@pytest.mark.parametrize(
    ("platform", "stored", "shown"),
    [
        (MELCLOUD, None, HEAD_TYPE_LOCAL),  # never asked: local, no suggestion
        (COMFORT, None, HEAD_TYPE_LOCAL),
        ("kumo", None, HEAD_TYPE_LOCAL),
        (ESPHOME, None, None),  # C2: Head type is hidden on ESPHome
        ("mqtt", None, HEAD_TYPE_LOCAL),
        (MELCLOUD, HEAD_TYPE_LOCAL, HEAD_TYPE_LOCAL),  # answered: kept
        ("mqtt", HEAD_TYPE_CLOUD, HEAD_TYPE_CLOUD),
    ],
)
async def test_room_page_shows_the_stored_type_or_local(
    hass: HomeAssistant, platform: str, stored: str | None, shown: str | None
) -> None:
    extra = {} if stored is None else {ZONE_HEAD_TYPE: stored}
    _h, entry = await _entry(hass, [platform, ESPHOME], [extra, {}])
    result = await open_options_page(hass, entry, "room_1")
    if shown is None:
        assert "head_type" not in fields(result)
    else:
        assert default(result, "head_type") == shown
    assert sections(result)["cloud"].options["collapsed"] is (shown != HEAD_TYPE_CLOUD)
    hass.config_entries.options.async_abort(result["flow_id"])


async def test_room_page_saves_cloud_settings_and_local_clears_them(hass: HomeAssistant) -> None:
    _h, entry = await _entry(hass, [MELCLOUD, ESPHOME])
    result = await open_options_page(hass, entry, "room_1")
    assert default(result, "head_type") == HEAD_TYPE_LOCAL
    values = {
        **prefilled(result), "head_type": HEAD_TYPE_CLOUD,
        "drive_offset": 3.0, "write_interval": 120, "confirm_wait": 300,
    }
    await submit(hass.config_entries.options, result, values)
    await hass.async_block_till_done()
    zone = room_list(entry)[0]
    assert zone[ZONE_HEAD_TYPE] == HEAD_TYPE_CLOUD
    assert (zone[ZONE_DRIVE_OFFSET], zone[ZONE_WRITE_INTERVAL], zone[ZONE_CONFIRM_WAIT]) == (
        3.0, 120.0, 300.0,
    )
    for key in ("head_type", "drive_offset", "write_interval", "confirm_wait", "cloud"):
        assert key not in entry.options and key not in entry.data
    assert entry.runtime_data.zones[0].drive_offset == 3.0

    result = await open_options_page(hass, entry, "room_1")
    assert default(result, "head_type") == HEAD_TYPE_CLOUD
    await submit(hass.config_entries.options, result, {**prefilled(result), "head_type": HEAD_TYPE_LOCAL})
    await hass.async_block_till_done()
    zone = room_list(entry)[0]
    # Kept local on a cloud platform: remembered, and the settings are gone.
    assert zone[ZONE_HEAD_TYPE] == HEAD_TYPE_LOCAL
    assert not {ZONE_DRIVE_OFFSET, ZONE_WRITE_INTERVAL, ZONE_CONFIRM_WAIT} & set(zone)
    assert entry.runtime_data.heads._clouds == {}


async def test_settings_left_at_their_defaults_store_nothing_and_follow_the_unit(
    hass: HomeAssistant,
) -> None:
    """Cloud chosen with the boxes untouched: no setting is stored.

    So the default offset follows the unit: after a switch to Celsius the room
    drives by 1 °C, not by a stored 2 read as 2 °C. A changed box is stored.
    """
    _h, entry = await _entry(hass, [MELCLOUD, ESPHOME])
    result = await open_options_page(hass, entry, "room_1")
    values = {**prefilled(result), "head_type": HEAD_TYPE_CLOUD}
    assert (values["drive_offset"], values["write_interval"], values["confirm_wait"]) == (
        2.0, 60.0, 90.0,
    )
    await submit(hass.config_entries.options, result, values)
    await hass.async_block_till_done()
    zone = room_list(entry)[0]
    assert zone[ZONE_HEAD_TYPE] == HEAD_TYPE_CLOUD
    assert not {ZONE_DRIVE_OFFSET, ZONE_WRITE_INTERVAL, ZONE_CONFIRM_WAIT} & set(zone)
    assert entry.runtime_data.zones[0].drive_offset == 2.0

    hass.config.units = METRIC_SYSTEM
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.zones[0].drive_offset == 1.0

    result = await open_options_page(hass, entry, "room_1")
    await submit(
        hass.config_entries.options, result,
        {**prefilled(result), "drive_offset": 1.5, "write_interval": 60},
    )
    await hass.async_block_till_done()
    zone = room_list(entry)[0]
    assert zone[ZONE_DRIVE_OFFSET] == 1.5
    assert not {ZONE_WRITE_INTERVAL, ZONE_CONFIRM_WAIT} & set(zone)
    assert entry.runtime_data.zones[0].drive_offset == 1.5


async def _reload_in(hass: HomeAssistant, entry, units) -> None:
    hass.config.units = units
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()


async def test_a_set_offset_follows_a_unit_switch(hass: HomeAssistant) -> None:
    """Cloud review NIT 4: an offset you set is stored with the unit it was
    set in, and after a °F/°C switch it is converted, not read as the same
    number in the new unit. 4 °F drives by 2.22 °C (an offset is a
    difference: 5/9, no 32° shift), the room page shows 2.22, and the
    switch back gives 4 again. The switch itself rewrites nothing."""
    _h, entry = await _entry(hass, [MELCLOUD, ESPHOME])
    result = await open_options_page(hass, entry, "room_1")
    await submit(
        hass.config_entries.options, result,
        {**prefilled(result), "head_type": HEAD_TYPE_CLOUD, "drive_offset": 4.0},
    )
    await hass.async_block_till_done()
    zone = room_list(entry)[0]
    assert (zone[ZONE_DRIVE_OFFSET], zone[ZONE_DRIVE_OFFSET_UNIT]) == (4.0, "°F")
    assert entry.runtime_data.zones[0].drive_offset == 4.0

    await _reload_in(hass, entry, METRIC_SYSTEM)
    assert entry.runtime_data.zones[0].drive_offset == 2.22
    assert row(hass, entry, 0)["drive_offset"] == 2.22
    zone = room_list(entry)[0]
    assert (zone[ZONE_DRIVE_OFFSET], zone[ZONE_DRIVE_OFFSET_UNIT]) == (4.0, "°F")
    result = await open_options_page(hass, entry, "room_1")
    assert prefilled(result)["drive_offset"] == 2.22
    hass.config_entries.options.async_abort(result["flow_id"])

    await _reload_in(hass, entry, US_CUSTOMARY_SYSTEM)
    assert entry.runtime_data.zones[0].drive_offset == 4.0
    assert row(hass, entry, 0)["drive_offset"] == 4.0


async def test_a_converted_offset_is_held_to_the_new_units_range(hass: HomeAssistant) -> None:
    """6 °F, the °F maximum, is 3.33 °C: held to 3, the °C maximum, both
    where MXZ drives by it and on the room page (so the page still saves).
    Saving that page in °C stores 3 in °C; back in °F that is 5.4."""
    _h, entry = await _entry(hass, [MELCLOUD, ESPHOME])
    result = await open_options_page(hass, entry, "room_1")
    await submit(
        hass.config_entries.options, result,
        {**prefilled(result), "head_type": HEAD_TYPE_CLOUD, "drive_offset": 6.0},
    )
    await hass.async_block_till_done()
    await _reload_in(hass, entry, METRIC_SYSTEM)
    assert entry.runtime_data.zones[0].drive_offset == 3.0
    result = await open_options_page(hass, entry, "room_1")
    assert prefilled(result)["drive_offset"] == 3.0
    result = await submit(hass.config_entries.options, result, prefilled(result))
    assert result["type"] is FlowResultType.CREATE_ENTRY, result
    await hass.async_block_till_done()
    zone = room_list(entry)[0]
    assert (zone[ZONE_DRIVE_OFFSET], zone[ZONE_DRIVE_OFFSET_UNIT]) == (3.0, "°C")
    await _reload_in(hass, entry, US_CUSTOMARY_SYSTEM)
    assert entry.runtime_data.zones[0].drive_offset == 5.4


async def test_the_offset_unit_goes_with_the_offset(hass: HomeAssistant) -> None:
    """Negative: the unit is stored only beside a stored offset. Back to the
    default, or the room back to local, and neither key is left."""
    _h, entry = await _entry(hass, [MELCLOUD, ESPHOME])
    result = await open_options_page(hass, entry, "room_1")
    await submit(
        hass.config_entries.options, result,
        {**prefilled(result), "head_type": HEAD_TYPE_CLOUD, "drive_offset": 3.0},
    )
    await hass.async_block_till_done()
    assert room_list(entry)[0][ZONE_DRIVE_OFFSET_UNIT] == "°F"
    result = await open_options_page(hass, entry, "room_1")
    await submit(hass.config_entries.options, result, {**prefilled(result), "drive_offset": 2.0})
    await hass.async_block_till_done()
    assert not {ZONE_DRIVE_OFFSET, ZONE_DRIVE_OFFSET_UNIT} & set(room_list(entry)[0])
    result = await open_options_page(hass, entry, "room_1")
    await submit(hass.config_entries.options, result, {**prefilled(result), "drive_offset": 3.0})
    await hass.async_block_till_done()
    assert room_list(entry)[0][ZONE_DRIVE_OFFSET_UNIT] == "°F"
    result = await open_options_page(hass, entry, "room_1")
    await submit(
        hass.config_entries.options, result, {**prefilled(result), "head_type": HEAD_TYPE_LOCAL}
    )
    await hass.async_block_till_done()
    assert not {ZONE_DRIVE_OFFSET, ZONE_DRIVE_OFFSET_UNIT} & set(room_list(entry)[0])


async def test_an_offset_stored_without_a_unit_reads_as_before(hass: HomeAssistant) -> None:
    """An offset saved before its unit was stored has no record of that unit,
    so it is read in the system unit, as it always was (2.5 stays 2.5 after a
    switch to °C), until the room page is saved again."""
    _h, entry = await _entry(
        hass, [MELCLOUD, ESPHOME], [{ZONE_HEAD_TYPE: HEAD_TYPE_CLOUD, ZONE_DRIVE_OFFSET: 2.5}, {}]
    )
    assert entry.runtime_data.zones[0].drive_offset == 2.5
    await _reload_in(hass, entry, METRIC_SYSTEM)
    assert entry.runtime_data.zones[0].drive_offset == 2.5
    result = await open_options_page(hass, entry, "room_1")
    assert prefilled(result)["drive_offset"] == 2.5
    await submit(hass.config_entries.options, result, prefilled(result))
    await hass.async_block_till_done()
    zone = room_list(entry)[0]
    assert (zone[ZONE_DRIVE_OFFSET], zone[ZONE_DRIVE_OFFSET_UNIT]) == (2.5, "°C")
    await _reload_in(hass, entry, US_CUSTOMARY_SYSTEM)
    assert entry.runtime_data.zones[0].drive_offset == 4.5


@pytest.mark.parametrize("platform", [MELCLOUD, COMFORT, "kumo"])
async def test_an_unrelated_save_leaves_a_never_asked_cloud_platform_room_local(
    hass: HomeAssistant, platform: str
) -> None:
    """An upgraded entry: a cloud-platform room with no stored type, saved for a drift change.

    The room stays local and stores no head type: only the drift changes.
    """
    _h, entry = await _entry(hass, [platform, ESPHOME])
    before = dict(room_list(entry)[0])
    assert ZONE_HEAD_TYPE not in before
    result = await open_options_page(hass, entry, "room_1")
    result = await submit(
        hass.config_entries.options, result, {**prefilled(result), "room_cooler_by": 1.5}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert room_list(entry)[0] == {**before, ZONE_DRIFT_COOLER_BY: 1.5}
    assert entry.runtime_data.heads._clouds == {}
    assert entry.runtime_data.zones[0].head_type == HEAD_TYPE_LOCAL


async def test_a_cn105_room_page_save_stores_what_it_stored_before(hass: HomeAssistant) -> None:
    _h, entry = await _entry(hass, [ESPHOME, ESPHOME])
    before = [dict(zone) for zone in room_list(entry)]
    result = await open_options_page(hass, entry, "room_2")
    assert "head_type" not in fields(result)
    await submit(hass.config_entries.options, result, prefilled(result))
    await hass.async_block_till_done()
    assert room_list(entry) == before


@pytest.mark.parametrize(
    ("platform", "change", "error"),
    [
        (ESPHOME, {}, "cloud_esphome_head"),
        (MELCLOUD, {"vane_vertical": "select.vane"}, "cloud_unsupported_options"),
        (MELCLOUD, {"stage": "sensor.stage"}, "cloud_unsupported_options"),
        (MELCLOUD, {"dual_setpoint": True}, "cloud_unsupported_options"),
        (MELCLOUD, {"hands_off_vote_basis": VOTE_BASIS_ACTION}, "cloud_unsupported_options"),
    ],
)
async def test_room_page_refuses_what_a_cloud_head_cannot_do(
    hass: HomeAssistant, platform: str, change: dict, error: str
) -> None:
    from custom_components.mxz_coordinator.config_flow import MXZOptionsFlow

    hass.states.async_set("select.vane", "auto", {"options": ["auto"]})
    hass.states.async_set("sensor.stage", "LOW")
    heads, entry = await _entry(hass, [platform, ESPHOME])
    before = [dict(zone) for zone in room_list(entry)]
    result = await open_options_page(hass, entry, "room_1")
    if platform == ESPHOME:
        # C2 hides Head type in the UI for ESPHome heads; a raw save must still be refused.
        assert "head_type" not in fields(result)
        hass.config_entries.options.async_abort(result["flow_id"])
        flow = MXZOptionsFlow()
        flow.hass = hass
        flow.handler = entry.entry_id
        assert room_list(entry)[0]["climate"] == heads[0].entity_id
        flow._room_id = room_ids(entry)[0]  # the page is open on the first room
        result = await flow.async_step_room({"head_type": HEAD_TYPE_CLOUD, **change})
        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {"base": error}
        assert room_list(entry) == before
        return
    result = await submit(
        hass.config_entries.options, result,
        {**prefilled(result), "head_type": HEAD_TYPE_CLOUD, **change},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}
    assert room_list(entry) == before
    # Local takes the same wiring.
    result = await submit(
        hass.config_entries.options, result,
        {**prefilled(result), "head_type": HEAD_TYPE_LOCAL, **change},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_room_page_refuses_a_setting_that_is_not_a_number(hass: HomeAssistant) -> None:
    _h, entry = await _entry(hass, [MELCLOUD, ESPHOME])
    result = await open_options_page(hass, entry, "room_1")
    flat = {**prefilled(result), "head_type": HEAD_TYPE_CLOUD, "drive_offset": float("nan")}
    result = await hass.config_entries.options.async_configure(result["flow_id"], nest(result, flat))
    assert result["errors"] == {"cloud": "not_a_number"}


async def test_an_existing_entry_reads_local(hass: HomeAssistant) -> None:
    """No stored key: local, even on a MELCloud head (the upgrade changes nothing).

    What a local MELCloud head is sent: tests/test_cloud_cn105.py.
    """
    _h, entry = await _entry(hass, [MELCLOUD, ESPHOME])
    assert entry.runtime_data.heads._clouds == {}
    assert [zone.head_type for zone in entry.runtime_data.zones] == ["local", "local"]
    assert ZONE_HEAD_TYPE not in room_list(entry)[0]


async def test_a_stored_cloud_esphome_head_stays_local(hass: HomeAssistant) -> None:
    _h, entry = await _entry(hass, [ESPHOME, ESPHOME], [{ZONE_HEAD_TYPE: HEAD_TYPE_CLOUD}, {}])
    assert entry.runtime_data.heads._clouds == {}
    assert entry.runtime_data.zones[0].head_type == HEAD_TYPE_LOCAL
