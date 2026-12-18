"""Config and options flow tests (requires a Home Assistant test plugin, tests/ha_test.py)."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.components.climate import ClimateEntityFeature
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util.unit_system import METRIC_SYSTEM, US_CUSTOMARY_SYSTEM

from custom_components.mxz_coordinator.config_flow import (
    MXZOptionsFlow,
    _detect_stage,
    _detect_vanes,
    _tunables_schema,
)
from custom_components.mxz_coordinator.const import (
    CONF_CHANGEOVER_COOL_BELOW,
    CONF_CHANGEOVER_ENTITY,
    CONF_CHANGEOVER_HEAT_ABOVE,
    CONF_CLAMP_MAX,
    CONF_CLAMP_MIN,
    CONF_COIL_DRY_MINUTES,
    CONF_COOL_LOCKOUT_CEILING,
    CONF_DEMAND_THRESHOLD,
    CONF_ECO_COOL_MAX,
    CONF_ECO_HEAT_MIN,
    CONF_ENGAGE_DEADBAND,
    CONF_HEAT_LOCKOUT_FLOOR,
    CONF_IDLE_ACTION,
    CONF_INHIBIT_ENTITY,
    CONF_MODE_HYSTERESIS,
    CONF_NOTIFY_SERVICE,
    CONF_PRIMARY_CLIMATE,
    CONF_PRIMARY_SENSOR,
    CONF_SECONDARY_CLIMATE,
    CONF_SECONDARY_SENSOR,
    CONF_ZONES,
    DOMAIN,
    HEAD_TYPE_CLOUD,
    HEAD_TYPE_GENERIC,
    IDLE_ACTION_FAN_ONLY,
    IDLE_ACTION_OFF,
    IDLE_ACTION_OFF_AFTER_DRY,
    ZONE_CLIMATE,
    ZONE_EVIDENCE_BASIS,
    ZONE_HEAD_TYPE,
    ZONE_MAX_AGE,
    ZONE_NAME,
    ZONE_REPORT_INTERVAL,
    ZONE_SAMPLE_SEQUENCE_ATTR,
    ZONE_SAMPLE_TIMESTAMP_ATTR,
    ZONE_SENSOR,
    ZONE_STAGE_SENSOR,
    ZONE_STARTUP_GRACE,
    ZONE_VANE_HORIZONTAL,
    ZONE_VANE_VERTICAL,
    unit_profile,
)
from custom_components.mxz_coordinator.settings import tunable_errors
from tests.clocks import time_approx
from tests.flow_pages import (
    SECTION_FIELDS,
    fields,
    marker_of,
    nest,
    open_options_page,
    page_of,
    prefilled,
    save_options,
    save_options_page,
    sections,
    setup_tuning,
    submit,
    suggested,
)
from tests.ha_test import MockConfigEntry
from tests.one_home import DATA_KEYS, assert_one_home

_VALID = {
    CONF_PRIMARY_CLIMATE: "climate.primary",
    CONF_SECONDARY_CLIMATE: "climate.secondary",
    CONF_PRIMARY_SENSOR: "sensor.primary_temp",
    CONF_SECONDARY_SENSOR: "sensor.secondary_temp",
}

_HEADS = (
    "climate.primary",
    "climate.secondary",
    "climate.office",
    "climate.a",
    "climate.b",
    "climate.c",
    "climate.d",
    "climate.e",
    *(f"climate.head_{index}" for index in range(9)),
)


def _set_capabilities(
    hass: HomeAssistant,
    entity_id: str,
    *,
    hvac_modes: list[str] | None = None,
    fan_modes: list[str] | None = None,
    fan_feature: bool = True,
) -> None:
    """Publish the capability attributes a real HA climate entity exposes."""
    attrs = {
        "hvac_modes": hvac_modes or ["off", "cool", "heat", "fan_only"],
        "supported_features": int(ClimateEntityFeature.FAN_MODE) if fan_feature else 0,
    }
    if fan_modes is not None:
        attrs["fan_modes"] = fan_modes
    elif fan_feature:
        attrs["fan_modes"] = ["auto", "quiet", "low", "medium", "middle", "high"]
    hass.states.async_set(entity_id, "off", attrs)


_ROOM_SENSORS = (
    "sensor.primary_temp",
    "sensor.secondary_temp",
    "sensor.office_temp",
    "sensor.a_temp",
    "sensor.b_temp",
    "sensor.c_temp",
    "sensor.a_new",
    "sensor.b_new",
    "sensor.c_new",
    "sensor.a_corrected",
    "sensor.b_corrected",
    "sensor.d_corrected",
    *(f"sensor.head_{index}_temp" for index in range(9)),
)


@pytest.fixture(autouse=True)
def _advertise_default_head_capabilities(hass: HomeAssistant) -> None:
    """Keep legacy flow cases focused on ownership while using real HA semantics."""
    for entity_id in _HEADS:
        _set_capabilities(hass, entity_id)
    # The sensors step reads each pick, so these cases need real states: a
    # picker in a real Home Assistant only ever offers entities that have one.
    for entity_id in _ROOM_SENSORS:
        hass.states.async_set(
            entity_id,
            "20.0",
            {"device_class": "temperature", "unit_of_measurement": "°C"},
        )


def _zones(*heads: str) -> list[dict[str, str]]:
    """Build the stored v2 zone shape for ownership-flow tests."""
    return [
        {
            ZONE_NAME: head.rsplit(".", 1)[-1].title(),
            ZONE_CLIMATE: head,
            ZONE_SENSOR: f"sensor.{head.rsplit('.', 1)[-1]}_temp",
        }
        for head in heads
    ]


def _entry_snapshot(entry: MockConfigEntry) -> tuple[dict, dict, str | None]:
    """Capture fields that a rejected flow must not mutate."""
    return deepcopy(dict(entry.data)), deepcopy(dict(entry.options)), entry.unique_id


def _form_heads(result: config_entries.ConfigFlowResult) -> list[str]:
    """Return the head picker's submitted/default selection."""
    return result["data_schema"]({})["heads"]


def _form_suggested(
    result: config_entries.ConfigFlowResult, field: str
) -> str | None:
    """Return a form field's suggested value, inside a section or not."""
    return suggested(result, field)


def _select_options(
    result: config_entries.ConfigFlowResult, field: str
) -> list[str]:
    """Return the options exposed by one SelectSelector field."""
    _, field_selector = marker_of(result, field)
    return list(field_selector.config["options"])


def _form_has_field(result: config_entries.ConfigFlowResult, field: str) -> bool:
    """Whether one form schema displays a named field, inside a section or not."""
    return field in fields(result)


async def _start_user_flow(hass: HomeAssistant) -> config_entries.ConfigFlowResult:
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )


async def _pass_rooms(
    hass: HomeAssistant, result: config_entries.ConfigFlowResult, step: str = "rooms"
) -> config_entries.ConfigFlowResult:
    """Accept the naming step's pre-filled names and move on."""
    assert result["type"] is FlowResultType.FORM, result
    assert result["step_id"] == step, result
    return await hass.config_entries.flow.async_configure(result["flow_id"], {})


async def _press(
    hass: HomeAssistant, result: config_entries.ConfigFlowResult, option: str
) -> config_entries.ConfigFlowResult:
    """Press one button on a menu step."""
    assert result["type"] is FlowResultType.MENU, result
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": option}
    )


async def _start_reconfigure_flow(
    hass: HomeAssistant, entry: MockConfigEntry
) -> config_entries.ConfigFlowResult:
    return await hass.config_entries.flow.async_init(
        DOMAIN,
        context={
            "source": config_entries.SOURCE_RECONFIGURE,
            "entry_id": entry.entry_id,
        },
    )


async def test_sensor_labels_follow_every_room_slot_and_keep_the_map(
    hass: HomeAssistant,
) -> None:
    """The named field labels and the priority description have one source."""
    result = await _start_user_flow(hass)
    heads = [
        "climate.primary",
        "climate.secondary",
        "climate.office",
        "climate.a",
        "climate.b",
        "climate.c",
        "climate.d",
        "climate.e",
    ]
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"heads": heads}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "room_name_1": "Cobalt",
            "room_name_2": "Juniper",
            "room_name_3": "Orchid",
            "room_name_4": "Saffron",
            "room_name_5": "Marigold",
            "room_name_6": "Linden",
            "room_name_7": "Mica",
            "room_name_8": "Aster",
        },
    )

    assert result["step_id"] == "sensors"
    assert result["description_placeholders"] == {
        "rooms": (
            "1. Cobalt — climate.primary\n2. Juniper — climate.secondary"
            "\n3. Orchid — climate.office\n4. Saffron — climate.a"
            "\n5. Marigold — climate.b\n6. Linden — climate.c"
            "\n7. Mica — climate.d\n8. Aster — climate.e"
        ),
        "room_1": "Cobalt",
        "room_2": "Juniper",
        "room_3": "Orchid",
        "room_4": "Saffron",
        "room_5": "Marigold",
        "room_6": "Linden",
        "room_7": "Mica",
        "room_8": "Aster",
    }


def test_sensor_field_copy_uses_floor_supported_room_description_placeholders() -> None:
    """Each static field label has its own correctly mapped named-room helper."""
    import json
    from pathlib import Path

    import custom_components.mxz_coordinator as component

    folder = Path(component.__file__).parent
    raw = (folder / "strings.json").read_bytes()
    assert raw == (folder / "translations" / "en.json").read_bytes()
    strings = json.loads(raw.decode("utf-8"))

    for step_id in ("sensors", "reconfigure_sensors"):
        step = strings["config"]["step"][step_id]
        for index in range(1, 9):
            field = f"sensor_{index}"
            assert step["data"][field] == f"Room {index} temperature sensor"
            assert step["data_description"][field] == f"For **{{room_{index}}}**."


async def test_rejected_sensor_submit_keeps_matching_room_label_placeholders(
    hass: HomeAssistant,
) -> None:
    """A wrong sensor selection does not detach labels from the room names."""
    result = await _start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"heads": ["climate.primary", "climate.secondary"]}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"room_name_1": "Cobalt", "room_name_2": "Juniper"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"sensor_1": "sensor.primary_temp", "sensor_2": "sensor.not_loaded_temp"},
    )

    assert result["step_id"] == "sensors"
    assert result["errors"] == {"base": "sensor_missing"}
    assert result["description_placeholders"]["room_1"] == "Cobalt"
    assert result["description_placeholders"]["room_2"] == "Juniper"
    assert result["description_placeholders"]["rooms"].startswith(
        "1. Cobalt — climate.primary"
    )


async def test_setup_final_sensor_recheck_keeps_named_field_descriptions(
    hass: HomeAssistant,
) -> None:
    """A sensor lost on Review re-shows setup with both room associations."""
    result = await _start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"heads": ["climate.primary", "climate.secondary"]}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"room_name_1": "Cobalt", "room_name_2": "Juniper"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"sensor_1": "sensor.primary_temp", "sensor_2": "sensor.secondary_temp"},
    )
    hass.states.async_remove("sensor.secondary_temp")
    result = await _press(hass, result, "finish")

    assert result["step_id"] == "sensors"
    assert result["errors"] == {"base": "sensor_missing"}
    assert result["description_placeholders"]["room_1"] == "Cobalt"
    assert result["description_placeholders"]["room_2"] == "Juniper"
    assert _form_suggested(result, "sensor_1") == "sensor.primary_temp"
    assert _form_suggested(result, "sensor_2") == "sensor.secondary_temp"


async def test_reconfigure_sensor_labels_follow_reordered_stored_rooms(
    hass: HomeAssistant,
) -> None:
    """Reordering heads changes slots, not the room name carried by each label."""
    zones = _zones("climate.a", "climate.b")
    zones[0][ZONE_NAME] = "Cobalt"
    zones[1][ZONE_NAME] = "Juniper"
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_ZONES: zones}, version=2)
    entry.add_to_hass(hass)
    result = await _start_reconfigure_flow(hass, entry)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"heads": ["climate.b", "climate.a"]}
    )
    result = await _pass_rooms(hass, result, "reconfigure_rooms")

    assert result["step_id"] == "reconfigure_sensors"
    assert result["description_placeholders"]["room_1"] == "Juniper"
    assert result["description_placeholders"]["room_2"] == "Cobalt"
    assert result["description_placeholders"]["rooms"].startswith(
        "1. Juniper — climate.b"
    )


async def test_reconfigure_final_sensor_recheck_keeps_room_identity_and_answers(
    hass: HomeAssistant,
) -> None:
    """A late bad sensor re-shows reversed rooms without mutating the entry."""
    zones = _zones("climate.a", "climate.b")
    zones[0][ZONE_NAME] = "Cobalt"
    zones[1][ZONE_NAME] = "Juniper"
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_ZONES: zones},
        unique_id="climate.a|climate.b",
        version=2,
    )
    entry.add_to_hass(hass)
    entry_id = entry.entry_id
    before = _entry_snapshot(entry)

    result = await _start_reconfigure_flow(hass, entry)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"heads": ["climate.b", "climate.a"]}
    )
    result = await _pass_rooms(hass, result, "reconfigure_rooms")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"sensor_1": "sensor.b_new", "sensor_2": "sensor.a_new"},
    )
    hass.states.async_remove("sensor.a_new")
    result = await _press(hass, result, "reconfigure_finish")

    assert result["step_id"] == "reconfigure_sensors"
    assert result["errors"] == {"base": "sensor_missing"}
    assert result["description_placeholders"]["room_1"] == "Juniper"
    assert result["description_placeholders"]["room_2"] == "Cobalt"
    assert _form_suggested(result, "sensor_1") == "sensor.b_new"
    assert _form_suggested(result, "sensor_2") == "sensor.a_new"
    assert entry.entry_id == entry_id
    assert _entry_snapshot(entry) == before


async def test_detect_vanes_from_head_device(hass: HomeAssistant) -> None:
    """The head's vertical/horizontal vane selects are inferred from its device."""
    src = MockConfigEntry(domain="test")
    src.add_to_hass(hass)
    dev_reg = dr.async_get(hass)
    device = dev_reg.async_get_or_create(
        config_entry_id=src.entry_id, identifiers={("test", "head_a")}
    )
    ent_reg = er.async_get(hass)
    climate = ent_reg.async_get_or_create(
        "climate", "test", "head_a", device_id=device.id,
        suggested_object_id="head_a_heat_pump",
    )
    vv = ent_reg.async_get_or_create(
        "select", "test", "head_a_vv", device_id=device.id,
        suggested_object_id="head_a_vertical_vane",
    )
    hv = ent_reg.async_get_or_create(
        "select", "test", "head_a_hv", device_id=device.id,
        suggested_object_id="head_a_horizontal_vane",
    )
    # an unrelated select on the same device must be ignored
    ent_reg.async_get_or_create(
        "select", "test", "head_a_pre", device_id=device.id,
        suggested_object_id="head_a_preset",
    )

    found = _detect_vanes(hass, climate.entity_id)
    assert found["vertical"] == vv.entity_id
    assert found["horizontal"] == hv.entity_id


def test_detect_vanes_no_device_is_safe(hass: HomeAssistant) -> None:
    """A head with no registry/device entry just yields nothing (no crash)."""
    assert _detect_vanes(hass, "climate.not_registered") == {}


async def test_detect_stage_from_head_device(hass: HomeAssistant) -> None:
    """The head's airflow (`stage`) sensor is inferred from its own device."""
    src = MockConfigEntry(domain="test")
    src.add_to_hass(hass)
    dev_reg = dr.async_get(hass)
    device = dev_reg.async_get_or_create(
        config_entry_id=src.entry_id, identifiers={("test", "head_s")}
    )
    ent_reg = er.async_get(hass)
    climate = ent_reg.async_get_or_create(
        "climate", "test", "head_s", device_id=device.id,
        suggested_object_id="head_s_heat_pump",
    )
    stage = ent_reg.async_get_or_create(
        "sensor", "test", "head_s_stage", device_id=device.id,
        suggested_object_id="head_s_stage",
    )
    # An unrelated sensor on the same device must be ignored.
    ent_reg.async_get_or_create(
        "sensor", "test", "head_s_comp", device_id=device.id,
        suggested_object_id="head_s_compressor_frequency",
    )

    assert _detect_stage(hass, climate.entity_id) == stage.entity_id


def test_detect_stage_absent_is_none(hass: HomeAssistant) -> None:
    """No device / no stage sensor -> None (no crash)."""
    assert _detect_stage(hass, "climate.not_registered") is None


async def test_user_flow_creates_entry(hass: HomeAssistant) -> None:
    """Four-screen flow: heads -> rooms -> sensors -> review -> zones entry."""
    hass.config.units = US_CUSTOMARY_SYSTEM  # °F defaults on the tuning step
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"heads": ["climate.primary", "climate.secondary", "climate.office"]},
    )
    result = await _pass_rooms(hass, result)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "sensors"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "sensor_1": "sensor.primary_temp",
            "sensor_2": "sensor.secondary_temp",
            "sensor_3": "sensor.office_temp",
        },
    )
    # Step 4: review, the only save point. Saving without opening advanced
    # accepts the same defaults the advanced form would have submitted.
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "review"
    result = await _press(hass, result, "finish")
    assert result["type"] is FlowResultType.CREATE_ENTRY
    zones = result["data"][CONF_ZONES]
    assert [z[ZONE_CLIMATE] for z in zones] == [
        "climate.primary", "climate.secondary", "climate.office",
    ]
    assert zones[2][ZONE_SENSOR] == "sensor.office_temp"
    # defaults flowed into options, their one home
    assert result["options"][CONF_DEMAND_THRESHOLD] == 3.0
    assert set(result["data"]) <= DATA_KEYS
    assert not set(result["options"]) & DATA_KEYS


async def test_setup_tuning_accepts_overrides(hass: HomeAssistant) -> None:
    """A value changed on the setup tuning step lands in the entry."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"heads": ["climate.primary", "climate.secondary"]}
    )
    result = await _pass_rooms(hass, result)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"sensor_1": "sensor.primary_temp", "sensor_2": "sensor.secondary_temp"},
    )
    result = await setup_tuning(hass, result, {CONF_DEMAND_THRESHOLD: 5.0})
    result = await _press(hass, result, "finish")
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["options"][CONF_DEMAND_THRESHOLD] == 5.0


@pytest.mark.parametrize(
    "hvac_modes",
    [
        ["off", "heat", "fan_only"],
        ["off", "cool", "fan_only"],
    ],
)
async def test_setup_rejects_head_without_required_heat_and_cool(
    hass: HomeAssistant, hvac_modes: list[str]
) -> None:
    """A selected head must advertise both operating modes before setup advances."""
    _set_capabilities(hass, "climate.secondary", hvac_modes=hvac_modes)
    result = await _start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"heads": ["climate.primary", "climate.secondary"]},
    )

    assert result["step_id"] == "user"
    assert result["errors"] == {"heads": "head_missing_heat_cool"}
    assert result["description_placeholders"]["unsupported_heads"] == (
        "climate.secondary"
    )
    assert _form_heads(result) == ["climate.primary", "climate.secondary"]
    progress = next(
        item
        for item in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if item["flow_id"] == result["flow_id"]
    )
    assert "mxz_selected_heads" not in progress["context"]
    assert hass.config_entries.async_entries(DOMAIN) == []


async def test_setup_rejects_head_with_unavailable_capabilities(
    hass: HomeAssistant,
) -> None:
    """A missing state is unknown and produces a retryable, named error."""
    hass.states.async_remove("climate.secondary")
    result = await _start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"heads": ["climate.primary", "climate.secondary"]},
    )

    assert result["step_id"] == "user"
    assert result["errors"] == {"heads": "head_capabilities_unavailable"}
    assert result["description_placeholders"]["unsupported_heads"] == (
        "climate.secondary"
    )


async def test_setup_requires_explicit_supported_idle_alternative(
    hass: HomeAssistant,
) -> None:
    """No FAN_ONLY means the default is not silently rewritten to off."""
    for entity_id in ("climate.primary", "climate.secondary"):
        _set_capabilities(hass, entity_id, hvac_modes=["off", "cool", "heat"])
    result = await _start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"heads": ["climate.primary", "climate.secondary"]},
    )
    result = await _pass_rooms(hass, result)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"sensor_1": "sensor.primary_temp", "sensor_2": "sensor.secondary_temp"},
    )

    # Saving cannot fill the parking mode itself, so it opens Fan and idle.
    result = await _press(hass, result, "finish")
    assert result["step_id"] == "fan_idle"
    assert result["errors"] == {CONF_IDLE_ACTION: "idle_action_unsupported"}
    assert _select_options(result, CONF_IDLE_ACTION) == [IDLE_ACTION_OFF]
    idle_marker, _ = marker_of(result, CONF_IDLE_ACTION)
    assert idle_marker.default is vol.UNDEFINED

    result = await submit(
        hass.config_entries.flow, result, {CONF_IDLE_ACTION: IDLE_ACTION_OFF}
    )
    result = await _press(hass, await _press(hass, result, "review"), "finish")
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert CONF_IDLE_ACTION not in result["data"]
    assert result["options"][CONF_IDLE_ACTION] == IDLE_ACTION_OFF


async def test_setup_rechecks_idle_capability_at_final_save(
    hass: HomeAssistant,
) -> None:
    """A late FAN_ONLY loss cannot create an entry with an invalid default."""
    result = await _start_user_flow(hass)
    flow_id = result["flow_id"]
    result = await hass.config_entries.flow.async_configure(
        flow_id, {"heads": ["climate.primary", "climate.secondary"]}
    )
    result = await _pass_rooms(hass, result)
    result = await hass.config_entries.flow.async_configure(
        flow_id,
        {"sensor_1": "sensor.primary_temp", "sensor_2": "sensor.secondary_temp"},
    )
    result = await _press(hass, await _press(hass, result, "tuning"), "fan_idle")
    assert result["step_id"] == "fan_idle"

    _set_capabilities(
        hass, "climate.secondary", hvac_modes=["off", "cool", "heat"]
    )
    result = await submit(
        hass.config_entries.flow, result, {CONF_IDLE_ACTION: IDLE_ACTION_FAN_ONLY}
    )

    assert result["step_id"] == "fan_idle"
    assert result["errors"] == {CONF_IDLE_ACTION: "idle_action_unsupported"}
    # The choices are named as the dropdown shows them, not by stored token.
    assert result["description_placeholders"] == {
        "idle_action": "Fan only",
        "unsupported_heads": "climate.secondary",
        "supported_idle_actions": "Off",
    }
    assert _select_options(result, CONF_IDLE_ACTION) == [IDLE_ACTION_OFF]
    assert hass.config_entries.async_entries(DOMAIN) == []


async def test_rejects_duplicate_heads(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"heads": ["climate.primary", "climate.primary"]},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "duplicate_heads"}


@pytest.mark.parametrize(
    ("heads", "error"),
    [
        (["climate.a", "climate.a"], "duplicate_heads"),
        (["climate.a"], "need_two_heads"),
        ([f"climate.head_{index}" for index in range(9)], "too_many_heads"),
    ],
)
async def test_user_validation_errors_preserve_submitted_values(
    hass: HomeAssistant, heads: list[str], error: str
) -> None:
    """Every pre-existing picker error keeps the attempted heads and notify value."""
    result = await _start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"heads": heads, CONF_NOTIFY_SERVICE: "notify.mobile_app_test"},
    )

    assert result["step_id"] == "user"
    assert result["errors"] == {"base": error}
    assert _form_heads(result) == heads
    assert _form_suggested(result, CONF_NOTIFY_SERVICE) == "notify.mobile_app_test"


@pytest.mark.parametrize(
    ("heads", "error"),
    [
        (["climate.a", "climate.a"], "duplicate_heads"),
        (["climate.a"], "need_two_heads"),
        ([f"climate.head_{index}" for index in range(9)], "too_many_heads"),
    ],
)
async def test_reconfigure_validation_errors_preserve_submitted_values(
    hass: HomeAssistant, heads: list[str], error: str
) -> None:
    """Reconfigure keeps invalid submissions editable without changing the entry."""
    current = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_ZONES: _zones("climate.a", "climate.b")},
        options={CONF_DEMAND_THRESHOLD: 4.0},
        title="Current coordinator",
        unique_id="climate.a|climate.b",
        version=2,
    )
    current.add_to_hass(hass)
    before = _entry_snapshot(current)
    result = await _start_reconfigure_flow(hass, current)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"heads": heads, CONF_NOTIFY_SERVICE: "notify.mobile_app_test"},
    )

    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {"base": error}
    assert _form_heads(result) == heads
    assert _form_suggested(result, CONF_NOTIFY_SERVICE) == "notify.mobile_app_test"
    assert _entry_snapshot(current) == before


async def test_reconfigure_rejects_head_that_cannot_honor_stored_idle_action(
    hass: HomeAssistant,
) -> None:
    """Reconfigure preserves the stored policy and entry instead of switching it."""
    current = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_ZONES: _zones("climate.a", "climate.b")},
        options={CONF_IDLE_ACTION: IDLE_ACTION_OFF_AFTER_DRY},
        title="Current coordinator",
        unique_id="climate.a|climate.b",
        version=2,
    )
    current.add_to_hass(hass)
    before = _entry_snapshot(current)
    _set_capabilities(hass, "climate.c", hvac_modes=["off", "cool", "heat"])

    result = await _start_reconfigure_flow(hass, current)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"heads": ["climate.a", "climate.c"]}
    )

    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {"heads": "idle_action_unsupported"}
    assert result["description_placeholders"] == {
        "idle_action": "Dry the coil (fan only), then off",
        "unsupported_heads": "climate.c",
        "supported_idle_actions": "Off",
    }
    assert _form_heads(result) == ["climate.a", "climate.c"]
    assert _entry_snapshot(current) == before


async def test_reconfigure_rechecks_capabilities_before_update(
    hass: HomeAssistant,
) -> None:
    """A capability loss at final save releases M11's reservation and changes nothing."""
    current = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_ZONES: _zones("climate.a", "climate.b")},
        options={CONF_IDLE_ACTION: IDLE_ACTION_FAN_ONLY},
        title="Current coordinator",
        unique_id="climate.a|climate.b",
        version=2,
    )
    current.add_to_hass(hass)
    before = _entry_snapshot(current)
    result = await _start_reconfigure_flow(hass, current)
    flow_id = result["flow_id"]
    result = await hass.config_entries.flow.async_configure(
        flow_id, {"heads": ["climate.a", "climate.c"]}
    )
    result = await _pass_rooms(hass, result, "reconfigure_rooms")
    assert result["step_id"] == "reconfigure_sensors"

    _set_capabilities(hass, "climate.c", hvac_modes=["off", "cool", "heat"])
    result = await hass.config_entries.flow.async_configure(
        flow_id,
        {"sensor_1": "sensor.a_temp", "sensor_2": "sensor.c_temp"},
    )
    result = await _press(hass, result, "reconfigure_finish")

    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {"heads": "idle_action_unsupported"}
    assert _entry_snapshot(current) == before
    progress = next(
        item
        for item in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if item["flow_id"] == flow_id
    )
    assert "mxz_selected_heads" not in progress["context"]


@pytest.mark.parametrize(
    ("existing_data", "existing_version", "selection", "conflicts"),
    [
        (
            {CONF_ZONES: _zones("climate.a", "climate.b")},
            2,
            ["climate.b", "climate.a"],
            "climate.b, climate.a",
        ),
        (
            {CONF_ZONES: _zones("climate.a", "climate.b")},
            2,
            ["climate.b", "climate.c"],
            "climate.b",
        ),
        (
            {
                CONF_PRIMARY_CLIMATE: "climate.a",
                CONF_SECONDARY_CLIMATE: "climate.b",
                CONF_PRIMARY_SENSOR: "sensor.a_temp",
                CONF_SECONDARY_SENSOR: "sensor.b_temp",
            },
            1,
            ["climate.b", "climate.c"],
            "climate.b",
        ),
        (
            {
                CONF_ZONES: [],
                CONF_PRIMARY_CLIMATE: "climate.a",
                CONF_SECONDARY_CLIMATE: "climate.b",
                CONF_PRIMARY_SENSOR: "sensor.a_temp",
                CONF_SECONDARY_SENSOR: "sensor.b_temp",
            },
            2,
            ["climate.b", "climate.c"],
            "climate.b",
        ),
    ],
)
async def test_user_flow_rejects_heads_owned_by_another_entry(
    hass: HomeAssistant,
    existing_data: dict,
    existing_version: int,
    selection: list[str],
    conflicts: str,
) -> None:
    """Reversed/partial selections conflict with both stored entry schemas."""
    existing = MockConfigEntry(
        domain=DOMAIN,
        data=existing_data,
        options={CONF_DEMAND_THRESHOLD: 3.0},
        title="Existing coordinator",
        unique_id="climate.a|climate.b",
        version=existing_version,
    )
    existing.add_to_hass(hass)
    before = _entry_snapshot(existing)

    result = await _start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"heads": selection}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"heads": "heads_already_configured"}
    assert result["description_placeholders"]["conflicting_heads"] == conflicts
    assert _entry_snapshot(existing) == before


async def test_user_flow_allows_heads_disjoint_from_existing_entry(
    hass: HomeAssistant,
) -> None:
    """A separately identified head group remains valid."""
    existing = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_ZONES: _zones("climate.a", "climate.b")},
        title="Existing coordinator",
        unique_id="climate.a|climate.b",
        version=2,
    )
    existing.add_to_hass(hass)
    before = _entry_snapshot(existing)

    result = await _start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"heads": ["climate.c", "climate.d"]}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "rooms"
    assert _entry_snapshot(existing) == before


async def test_parallel_user_flows_reserve_selected_heads(
    hass: HomeAssistant,
) -> None:
    """An open flow reserves each selected head until HA finishes the flow."""
    first = await _start_user_flow(hass)
    second = await _start_user_flow(hass)

    first = await hass.config_entries.flow.async_configure(
        first["flow_id"], {"heads": ["climate.a", "climate.b"]}
    )
    assert first["step_id"] == "rooms"

    second = await hass.config_entries.flow.async_configure(
        second["flow_id"], {"heads": ["climate.b", "climate.c"]}
    )
    assert second["type"] is FlowResultType.FORM
    assert second["step_id"] == "user"
    assert second["errors"] == {"heads": "heads_reserved_by_flow"}
    assert second["description_placeholders"]["conflicting_heads"] == "climate.b"


async def test_flow_manager_abort_releases_reserved_heads(
    hass: HomeAssistant,
) -> None:
    """HA's real abort lifecycle removes the flow and its reservation."""
    first = await _start_user_flow(hass)
    second = await _start_user_flow(hass)
    first_id = first["flow_id"]
    second_id = second["flow_id"]

    first = await hass.config_entries.flow.async_configure(
        first_id, {"heads": ["climate.a", "climate.b"]}
    )
    assert first["step_id"] == "rooms"
    blocked = await hass.config_entries.flow.async_configure(
        second_id, {"heads": ["climate.b", "climate.c"]}
    )
    assert blocked["errors"] == {"heads": "heads_reserved_by_flow"}

    hass.config_entries.flow.async_abort(first_id)
    assert all(
        progress["flow_id"] != first_id
        for progress in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    )
    retry = await hass.config_entries.flow.async_configure(
        second_id, {"heads": ["climate.b", "climate.c"]}
    )
    assert retry["step_id"] == "rooms"


async def test_success_reclassifies_reservation_as_committed_ownership(
    hass: HomeAssistant,
) -> None:
    """A finished setup leaves an entry, not an in-progress reservation."""
    first = await _start_user_flow(hass)
    first_id = first["flow_id"]
    first = await hass.config_entries.flow.async_configure(
        first_id, {"heads": ["climate.a", "climate.b"]}
    )
    first = await _pass_rooms(hass, first)
    first = await hass.config_entries.flow.async_configure(
        first_id,
        {"sensor_1": "sensor.a_temp", "sensor_2": "sensor.b_temp"},
    )
    assert first["step_id"] == "review"
    first = await _press(hass, first, "finish")
    assert first["type"] is FlowResultType.CREATE_ENTRY
    assert all(
        progress["flow_id"] != first_id
        for progress in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    )

    second = await _start_user_flow(hass)
    second = await hass.config_entries.flow.async_configure(
        second["flow_id"], {"heads": ["climate.b", "climate.c"]}
    )
    assert second["errors"] == {"heads": "heads_already_configured"}
    assert second["description_placeholders"]["conflicting_heads"] == "climate.b"


async def test_parallel_reconfigure_flows_for_same_entry_do_not_self_conflict(
    hass: HomeAssistant,
) -> None:
    """Two flows editing one entry ignore each other's early reservation."""
    current = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_ZONES: _zones("climate.a", "climate.b")},
        title="Current coordinator",
        unique_id="climate.a|climate.b",
        version=2,
    )
    current.add_to_hass(hass)
    first = await _start_reconfigure_flow(hass, current)
    second = await _start_reconfigure_flow(hass, current)

    first = await hass.config_entries.flow.async_configure(
        first["flow_id"], {"heads": ["climate.a", "climate.b"]}
    )
    second = await hass.config_entries.flow.async_configure(
        second["flow_id"], {"heads": ["climate.b", "climate.a"]}
    )

    assert first["step_id"] == "reconfigure_rooms"
    assert second["step_id"] == "reconfigure_rooms"


async def test_parallel_reconfigure_flows_for_different_entries_conflict(
    hass: HomeAssistant,
) -> None:
    """Separate entries may not reserve the same newly selected head."""
    first_entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_ZONES: _zones("climate.a", "climate.b")},
        title="First coordinator",
        unique_id="climate.a|climate.b",
        version=2,
    )
    second_entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_ZONES: _zones("climate.c", "climate.d")},
        title="Second coordinator",
        unique_id="climate.c|climate.d",
        version=2,
    )
    first_entry.add_to_hass(hass)
    second_entry.add_to_hass(hass)
    first = await _start_reconfigure_flow(hass, first_entry)
    second = await _start_reconfigure_flow(hass, second_entry)

    first = await hass.config_entries.flow.async_configure(
        first["flow_id"], {"heads": ["climate.a", "climate.e"]}
    )
    second = await hass.config_entries.flow.async_configure(
        second["flow_id"], {"heads": ["climate.c", "climate.e"]}
    )

    assert first["step_id"] == "reconfigure_rooms"
    assert second["step_id"] == "reconfigure"
    assert second["errors"] == {"heads": "heads_reserved_by_flow"}
    assert second["description_placeholders"]["conflicting_heads"] == "climate.e"


async def test_reconfigure_rejects_other_entry_overlap_without_changes(
    hass: HomeAssistant,
) -> None:
    """A rejected reconfigure leaves both coordinators byte-for-byte equivalent."""
    current = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_ZONES: _zones("climate.a", "climate.b")},
        options={CONF_DEMAND_THRESHOLD: 4.0},
        title="Current coordinator",
        unique_id="climate.a|climate.b",
        version=2,
    )
    other = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_ZONES: _zones("climate.c", "climate.d")},
        options={CONF_DEMAND_THRESHOLD: 5.0},
        title="Other coordinator",
        unique_id="climate.c|climate.d",
        version=2,
    )
    current.add_to_hass(hass)
    other.add_to_hass(hass)
    before = (_entry_snapshot(current), _entry_snapshot(other))

    result = await _start_reconfigure_flow(hass, current)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"heads": ["climate.b", "climate.c"]}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {"heads": "heads_already_configured"}
    assert result["description_placeholders"]["conflicting_heads"] == "climate.c"
    assert (_entry_snapshot(current), _entry_snapshot(other)) == before


async def test_reconfigure_grandfathers_current_preexisting_overlap(
    hass: HomeAssistant,
) -> None:
    """An entry may retain its already-stored overlap and correct its sensors."""
    current_zones = _zones("climate.a", "climate.b")
    current_zones[0][ZONE_NAME] = "Living room"
    current_zones[0][ZONE_VANE_VERTICAL] = "select.a_vertical"
    current = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_ZONES: current_zones, "sentinel": "data"},
        options={CONF_DEMAND_THRESHOLD: 4.0, "sentinel": "options"},
        title="Current coordinator",
        unique_id="climate.a|climate.b",
        version=2,
    )
    other = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_ZONES: _zones("climate.b", "climate.c")},
        title="Older overlapping coordinator",
        unique_id="climate.b|climate.c",
        version=2,
    )
    current.add_to_hass(hass)
    other.add_to_hass(hass)
    entry_id = current.entry_id
    options_before = deepcopy(dict(current.options))
    other_before = _entry_snapshot(other)

    result = await _start_reconfigure_flow(hass, current)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"heads": ["climate.a", "climate.b"]}
    )
    result = await _pass_rooms(hass, result, "reconfigure_rooms")
    assert result["step_id"] == "reconfigure_sensors"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"sensor_1": "sensor.a_corrected", "sensor_2": "sensor.b_corrected"},
    )
    result = await _press(hass, result, "reconfigure_finish")

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert current.entry_id == entry_id
    assert dict(current.options) == options_before
    assert current.data["sentinel"] == "data"
    assert current.data[CONF_ZONES][0][ZONE_NAME] == "Living room"
    assert current.data[CONF_ZONES][0][ZONE_VANE_VERTICAL] == "select.a_vertical"
    assert [zone[ZONE_SENSOR] for zone in current.data[CONF_ZONES]] == [
        "sensor.a_corrected",
        "sensor.b_corrected",
    ]
    assert _entry_snapshot(other) == other_before


async def test_reconfigure_repairs_preexisting_overlap_without_deleting_entry(
    hass: HomeAssistant,
) -> None:
    """Dropping the shared head repairs ownership in place."""
    current_zones = _zones("climate.a", "climate.b")
    current_zones[0][ZONE_NAME] = "Living room"
    current_zones[0][ZONE_VANE_HORIZONTAL] = "select.a_horizontal"
    current = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_ZONES: current_zones},
        options={CONF_DEMAND_THRESHOLD: 4.0, "sentinel": "kept"},
        title="Current coordinator",
        unique_id="climate.a|climate.b",
        version=2,
    )
    other = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_ZONES: _zones("climate.b", "climate.c")},
        title="Older overlapping coordinator",
        unique_id="climate.b|climate.c",
        version=2,
    )
    current.add_to_hass(hass)
    other.add_to_hass(hass)
    entry_id = current.entry_id
    options_before = deepcopy(dict(current.options))
    other_before = _entry_snapshot(other)

    result = await _start_reconfigure_flow(hass, current)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"heads": ["climate.a", "climate.d"]}
    )
    result = await _pass_rooms(hass, result, "reconfigure_rooms")
    assert result["step_id"] == "reconfigure_sensors"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"sensor_1": "sensor.a_corrected", "sensor_2": "sensor.d_corrected"},
    )
    result = await _press(hass, result, "reconfigure_finish")

    assert result["reason"] == "reconfigure_successful"
    assert current.entry_id == entry_id
    assert dict(current.options) == options_before
    assert current.unique_id == "climate.a|climate.d"
    assert current.data[CONF_ZONES][0][ZONE_NAME] == "Living room"
    assert current.data[CONF_ZONES][0][ZONE_VANE_HORIZONTAL] == "select.a_horizontal"
    assert [zone[ZONE_CLIMATE] for zone in current.data[CONF_ZONES]] == [
        "climate.a",
        "climate.d",
    ]
    assert [zone[ZONE_SENSOR] for zone in current.data[CONF_ZONES]] == [
        "sensor.a_corrected",
        "sensor.d_corrected",
    ]
    assert _entry_snapshot(other) == other_before
    assert len(hass.config_entries.async_entries(DOMAIN)) == 2


async def test_reconfigure_cannot_expand_preexisting_overlap(
    hass: HomeAssistant,
) -> None:
    """Grandfathering does not permit adding another head from the other entry."""
    current = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_ZONES: _zones("climate.a", "climate.b")},
        options={CONF_DEMAND_THRESHOLD: 4.0},
        title="Current coordinator",
        unique_id="climate.a|climate.b",
        version=2,
    )
    other = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_ZONES: _zones("climate.b", "climate.c")},
        title="Older overlapping coordinator",
        unique_id="climate.b|climate.c",
        version=2,
    )
    current.add_to_hass(hass)
    other.add_to_hass(hass)
    before = (_entry_snapshot(current), _entry_snapshot(other))

    result = await _start_reconfigure_flow(hass, current)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"heads": ["climate.a", "climate.b", "climate.c"]},
    )

    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {"heads": "heads_already_configured"}
    assert result["description_placeholders"]["conflicting_heads"] == "climate.c"
    assert _form_heads(result) == ["climate.a", "climate.b", "climate.c"]
    assert (_entry_snapshot(current), _entry_snapshot(other)) == before


async def test_reconfigure_allows_reordered_heads_owned_by_current_entry(
    hass: HomeAssistant,
) -> None:
    """The current entry may keep and reorder its own heads."""
    current = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_ZONES: _zones("climate.a", "climate.b")},
        title="Current coordinator",
        unique_id="climate.a|climate.b",
        version=2,
    )
    current.add_to_hass(hass)
    entry_id = current.entry_id

    result = await _start_reconfigure_flow(hass, current)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"heads": ["climate.b", "climate.a"]}
    )
    result = await _pass_rooms(hass, result, "reconfigure_rooms")
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure_sensors"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"sensor_1": "sensor.b_new", "sensor_2": "sensor.a_new"},
    )
    result = await _press(hass, result, "reconfigure_finish")
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert current.unique_id == "climate.b|climate.a"
    assert current.entry_id == entry_id
    assert [zone[ZONE_CLIMATE] for zone in current.data[CONF_ZONES]] == [
        "climate.b",
        "climate.a",
    ]
    assert [zone[ZONE_NAME] for zone in current.data[CONF_ZONES]] == ["B", "A"]
    assert [zone[ZONE_SENSOR] for zone in current.data[CONF_ZONES]] == [
        "sensor.b_new",
        "sensor.a_new",
    ]


async def test_user_flow_rechecks_ownership_before_create(
    hass: HomeAssistant,
) -> None:
    """A head claimed while setup is open prevents the later create."""
    result = await _start_user_flow(hass)
    flow_id = result["flow_id"]
    result = await hass.config_entries.flow.async_configure(
        flow_id, {"heads": ["climate.a", "climate.b"]}
    )
    result = await _pass_rooms(hass, result)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"sensor_1": "sensor.a_temp", "sensor_2": "sensor.b_temp"},
    )
    assert result["step_id"] == "review"

    winner = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_ZONES: _zones("climate.b", "climate.c")},
        title="Interleaved winner",
        unique_id="climate.b|climate.c",
        version=2,
    )
    winner.add_to_hass(hass)
    before = _entry_snapshot(winner)
    result = await _press(hass, result, "finish")

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"heads": "heads_already_configured"}
    assert result["description_placeholders"]["conflicting_heads"] == "climate.b"
    assert hass.config_entries.async_entries(DOMAIN) == [winner]
    assert _entry_snapshot(winner) == before
    progress = next(
        item
        for item in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if item["flow_id"] == flow_id
    )
    assert "mxz_selected_heads" not in progress["context"]


async def test_reconfigure_rechecks_ownership_before_update(
    hass: HomeAssistant,
) -> None:
    """A head claimed while reconfigure is open prevents its later update."""
    current = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_ZONES: _zones("climate.a", "climate.b")},
        options={CONF_DEMAND_THRESHOLD: 4.0},
        title="Current coordinator",
        unique_id="climate.a|climate.b",
        version=2,
    )
    current.add_to_hass(hass)
    current_before = _entry_snapshot(current)

    result = await _start_reconfigure_flow(hass, current)
    flow_id = result["flow_id"]
    result = await hass.config_entries.flow.async_configure(
        flow_id, {"heads": ["climate.a", "climate.c"]}
    )
    result = await _pass_rooms(hass, result, "reconfigure_rooms")
    assert result["step_id"] == "reconfigure_sensors"

    winner = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_ZONES: _zones("climate.c", "climate.d")},
        title="Interleaved winner",
        unique_id="climate.c|climate.d",
        version=2,
    )
    winner.add_to_hass(hass)
    winner_before = _entry_snapshot(winner)
    result = await hass.config_entries.flow.async_configure(
        flow_id,
        {"sensor_1": "sensor.a_new", "sensor_2": "sensor.c_new"},
    )
    result = await _press(hass, result, "reconfigure_finish")

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {"heads": "heads_already_configured"}
    assert result["description_placeholders"]["conflicting_heads"] == "climate.c"
    assert _entry_snapshot(current) == current_before
    assert _entry_snapshot(winner) == winner_before
    progress = next(
        item
        for item in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if item["flow_id"] == flow_id
    )
    assert "mxz_selected_heads" not in progress["context"]


async def test_rejects_single_head(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"heads": ["climate.primary"]}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "need_two_heads"}


async def test_options_flow_round_trips(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(domain=DOMAIN, data=_VALID, title="MXZ Coordinator")
    entry.add_to_hass(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.MENU

    result = await save_options(hass, entry, {CONF_DEMAND_THRESHOLD: 4.0})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_DEMAND_THRESHOLD] == 4.0


async def test_options_flow_round_trips_idle_action(hass: HomeAssistant) -> None:
    """The idle_action select saves and reads back through the options flow."""
    entry = MockConfigEntry(domain=DOMAIN, data=_VALID, title="MXZ Coordinator")
    entry.add_to_hass(hass)

    result = await save_options(hass, entry, {CONF_IDLE_ACTION: "off_after_dry"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_IDLE_ACTION] == "off_after_dry"


async def test_options_flow_rejects_unsupported_idle_without_mutation(
    hass: HomeAssistant,
) -> None:
    """An options save cannot install a parking command a configured head rejects."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=_VALID,
        options={CONF_IDLE_ACTION: IDLE_ACTION_OFF},
        title="MXZ Coordinator",
    )
    entry.add_to_hass(hass)
    before = _entry_snapshot(entry)
    result = await open_options_page(hass, entry, "fan_idle")
    assert IDLE_ACTION_OFF_AFTER_DRY in _select_options(result, CONF_IDLE_ACTION)

    # The displayed choice becomes invalid before the user submits it. This
    # reaches the in-flow recheck through HA's public schema-validated API.
    _set_capabilities(
        hass, "climate.secondary", hvac_modes=["off", "cool", "heat"]
    )
    result = await submit(
        hass.config_entries.options,
        result,
        {CONF_IDLE_ACTION: IDLE_ACTION_OFF_AFTER_DRY},
    )

    assert result["step_id"] == "fan_idle"
    assert result["errors"] == {CONF_IDLE_ACTION: "idle_action_unsupported"}
    assert result["description_placeholders"] == {
        "idle_action": "Dry the coil (fan only), then off",
        "unsupported_heads": "climate.secondary",
        "supported_idle_actions": "Off",
    }
    assert _select_options(result, CONF_IDLE_ACTION) == [IDLE_ACTION_OFF]
    assert _entry_snapshot(entry) == before


@pytest.mark.parametrize(
    ("missing_state", "error"),
    [
        (True, "head_capabilities_unavailable"),
        (False, "head_missing_idle_modes"),
    ],
)
async def test_options_flow_keeps_recovery_form_when_no_idle_choice_is_known(
    hass: HomeAssistant, missing_state: bool, error: str
) -> None:
    """Configure renders an authored recovery error instead of its menu.

    No page can be opened while the heads cannot be coordinated, so nothing
    can be saved; the form has no fields to fill in.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=_VALID,
        options={
            CONF_IDLE_ACTION: IDLE_ACTION_FAN_ONLY,
            CONF_DEMAND_THRESHOLD: 4.0,
        },
        title="MXZ Coordinator",
    )
    entry.add_to_hass(hass)
    before = _entry_snapshot(entry)
    if missing_state:
        hass.states.async_remove("climate.secondary")
    else:
        for entity_id in ("climate.primary", "climate.secondary"):
            _set_capabilities(hass, entity_id, hvac_modes=["cool", "heat"])

    result = await hass.config_entries.options.async_init(entry.entry_id)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"
    assert result["errors"] == {"base": error}
    assert result["description_placeholders"]["unsupported_heads"] == (
        "climate.secondary"
        if missing_state
        else "climate.primary, climate.secondary"
    )
    assert fields(result) == []
    assert _entry_snapshot(entry) == before

    # A submit while the heads remain unresolved stays on the same actionable
    # public form and still cannot mutate stored data, options, or identity.
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert result["step_id"] == "init"
    assert result["errors"] == {"base": error}
    assert fields(result) == []
    assert _entry_snapshot(entry) == before


async def test_options_flow_preserves_incompatible_stored_idle_until_explicit_change(
    hass: HomeAssistant,
) -> None:
    """Existing bytes stay intact and the compatible alternative has no silent default."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=_VALID,
        options={
            CONF_IDLE_ACTION: IDLE_ACTION_FAN_ONLY,
            CONF_DEMAND_THRESHOLD: 4.0,
        },
        title="MXZ Coordinator",
    )
    entry.add_to_hass(hass)
    before = _entry_snapshot(entry)
    for entity_id in ("climate.primary", "climate.secondary"):
        _set_capabilities(hass, entity_id, hvac_modes=["off", "cool", "heat"])

    result = await open_options_page(hass, entry, "fan_idle")
    assert result["step_id"] == "fan_idle"
    assert _select_options(result, CONF_IDLE_ACTION) == [IDLE_ACTION_OFF]
    idle_marker, _ = marker_of(result, CONF_IDLE_ACTION)
    assert idle_marker.default is vol.UNDEFINED
    assert _entry_snapshot(entry) == before

    result = await submit(
        hass.config_entries.options, result, {CONF_IDLE_ACTION: IDLE_ACTION_OFF}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_IDLE_ACTION] == IDLE_ACTION_OFF
    assert result["data"][CONF_DEMAND_THRESHOLD] == 4.0


async def test_options_flow_merges_and_mirrors_to_data(hass: HomeAssistant) -> None:
    """A save merges onto existing options and keeps each key in its one home.

    Resilience: a field left out of the submit (here changeover_entity) is
    PRESERVED. The settings are stored in options only; entry.data keeps the
    rooms (here built from this v1 entry's flat keys) and nothing else.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=_VALID,
        options={CONF_CHANGEOVER_ENTITY: "weather.home", CONF_DEMAND_THRESHOLD: 3.0},
        title="MXZ Coordinator",
    )
    entry.add_to_hass(hass)

    result = await save_options(hass, entry, {CONF_DEMAND_THRESHOLD: 5.0})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    # merge: the un-submitted changeover_entity survives; the new value applies.
    assert result["data"][CONF_CHANGEOVER_ENTITY] == "weather.home"
    assert result["data"][CONF_DEMAND_THRESHOLD] == 5.0
    # one home: the settings are in options, and data holds no copy of them.
    assert entry.options[CONF_CHANGEOVER_ENTITY] == "weather.home"
    assert entry.options[CONF_DEMAND_THRESHOLD] == 5.0
    assert_one_home(entry)
    assert [zone[ZONE_CLIMATE] for zone in entry.data[CONF_ZONES]] == [
        "climate.primary", "climate.secondary",
    ]


async def test_options_flow_zone_override_folds_into_zones(hass: HomeAssistant) -> None:
    """A per-zone override (here the airflow/stage sensor) folds into the zones
    list in entry.data — never persisted as a flat key, which would shadow the
    zones list in the coordinator's {**data, **options} merge."""
    zones = [
        {
            ZONE_NAME: "Primary",
            ZONE_CLIMATE: "climate.primary",
            ZONE_SENSOR: "sensor.primary_temp",
        },
        {
            ZONE_NAME: "Secondary",
            ZONE_CLIMATE: "climate.secondary",
            ZONE_SENSOR: "sensor.secondary_temp",
        },
    ]
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_ZONES: zones},
        options={CONF_DEMAND_THRESHOLD: 3.0},
        title="MXZ Coordinator",
        version=2,
    )
    entry.add_to_hass(hass)

    result = await save_options_page(
        hass, entry, "room_1", {"stage": "sensor.primary_stage"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    # Folded into the zones list, wired to the right zone only.
    assert entry.data[CONF_ZONES][0][ZONE_STAGE_SENSOR] == "sensor.primary_stage"
    assert ZONE_STAGE_SENSOR not in entry.data[CONF_ZONES][1]
    # Never stored flat (options or the data mirror).
    for key in ("stage", "primary_stage", "freshness"):
        assert key not in entry.options
        assert key not in entry.data


async def test_options_flow_clears_inhibit_entity(hass: HomeAssistant) -> None:
    """A Standby hold submit with the hold field cleared actually clears it.

    The page always renders the field and a pre-filled value is submitted back,
    so an absent key on a non-empty submit is a deliberate clear — the
    resilience merge must not resurrect the old entity (in options OR the data
    mirror). The coordinator then reads it as "no standby hold configured".
    Pages that don't show the field keep it (test_configure_menu).
    """
    from custom_components.mxz_coordinator.coordinator import MXZCoordinator

    entry = MockConfigEntry(
        domain=DOMAIN,
        data=_VALID,
        options={CONF_INHIBIT_ENTITY: "binary_sensor.grid", CONF_DEMAND_THRESHOLD: 3.0},
        title="MXZ Coordinator",
    )
    entry.add_to_hass(hass)

    result = await open_options_page(hass, entry, "standby")
    assert _form_suggested(result, CONF_INHIBIT_ENTITY) == "binary_sensor.grid"
    result = await submit(
        hass.config_entries.options, result, {"inhibit_active_state": "off"}
    )  # inhibit field cleared
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_INHIBIT_ENTITY] is None
    assert entry.options[CONF_INHIBIT_ENTITY] is None
    assert_one_home(entry)  # no copy left behind in data
    assert result["data"]["inhibit_active_state"] == "off"
    assert result["data"][CONF_DEMAND_THRESHOLD] == 3.0  # merge still merges

    coordinator = MXZCoordinator(hass, entry)
    assert coordinator.inhibit_entity is None


async def test_options_flow_refuses_empty(hass: HomeAssistant) -> None:
    """An empty page submit on an empty-options entry aborts instead of persisting {}."""
    entry = MockConfigEntry(domain=DOMAIN, data=_VALID, title="MXZ Coordinator")
    entry.add_to_hass(hass)
    flow = MXZOptionsFlow()
    flow.hass = hass
    flow.handler = entry.entry_id
    result = await flow.async_step_comfort(user_input={})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "empty_options"


async def test_coordinator_recovers_config_from_data_mirror(hass: HomeAssistant) -> None:
    """With options wiped to {}, the coordinator reads its config from the data mirror."""
    from custom_components.mxz_coordinator.coordinator import MXZCoordinator

    entry = MockConfigEntry(
        domain=DOMAIN,
        data={**_VALID, CONF_CHANGEOVER_ENTITY: "weather.home", CONF_DEMAND_THRESHOLD: 5.0},
        options={},  # wiped out-of-band
        title="MXZ Coordinator",
    )
    entry.add_to_hass(hass)
    coordinator = MXZCoordinator(hass, entry)
    assert coordinator.changeover_entity == "weather.home"
    assert coordinator.demand_threshold == 5.0


async def test_options_flow_clears_auto_detected_zone_override(
    hass: HomeAssistant,
) -> None:
    """A per-zone override the user clears in Configure is removed from the zone.

    Every vane/stage field is rendered for every zone, so an absent key on
    submit means the user cleared it. Regression: an auto-detected vane could
    never be removed (the flow skipped absent keys, so it stuck forever) — e.g.
    a ducted air handler that has no vane still advertised a phantom one.
    """
    zones = [
        {
            ZONE_NAME: "Primary",
            ZONE_CLIMATE: "climate.primary",
            ZONE_SENSOR: "sensor.primary_temp",
            ZONE_VANE_VERTICAL: "select.primary_vane",  # auto-detected at setup
        },
        {
            ZONE_NAME: "Secondary",
            ZONE_CLIMATE: "climate.secondary",
            ZONE_SENSOR: "sensor.secondary_temp",
        },
    ]
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_ZONES: zones},
        options={CONF_DEMAND_THRESHOLD: 3.0},
        title="MXZ Coordinator",
        version=2,
    )
    entry.add_to_hass(hass)

    result = await open_options_page(hass, entry, "room_1")
    assert _form_suggested(result, "vane_vertical") == "select.primary_vane"
    # Submit without the primary vane field — i.e. the user cleared it.
    result = await submit(hass.config_entries.options, result, {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    # The auto-detected vane is gone from the zone (cleared, not stuck).
    assert entry.data[CONF_ZONES][0].get(ZONE_VANE_VERTICAL) is None


async def test_options_flow_preserves_untouched_zone_override(
    hass: HomeAssistant,
) -> None:
    """A pre-filled override left untouched is resubmitted with its value and kept.

    The frontend submits a suggested-value field the user does not clear, so
    unchanged wiring survives a save (only an explicit clear removes it).
    """
    zones = [
        {
            ZONE_NAME: "Primary",
            ZONE_CLIMATE: "climate.primary",
            ZONE_SENSOR: "sensor.primary_temp",
            ZONE_VANE_VERTICAL: "select.primary_vane",
        },
        {
            ZONE_NAME: "Secondary",
            ZONE_CLIMATE: "climate.secondary",
            ZONE_SENSOR: "sensor.secondary_temp",
        },
    ]
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_ZONES: zones},
        options={CONF_DEMAND_THRESHOLD: 3.0},
        title="MXZ Coordinator",
        version=2,
    )
    entry.add_to_hass(hass)

    result = await open_options_page(hass, entry, "room_1")
    result = await submit(hass.config_entries.options, result, prefilled(result))
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.data[CONF_ZONES][0][ZONE_VANE_VERTICAL] == "select.primary_vane"


async def test_reconfigure_save_reloads_the_entry_exactly_once(
    hass: HomeAssistant,
) -> None:
    """#15: one reconfigure save = one reload; an unchanged save = zero.

    async_update_reload_and_abort fired the update listener AND scheduled its
    own reload — two full back-to-back reloads per save, the reconfigure twin
    of #14's options-save double. The entry is now updated directly and the
    listener does the single reload.
    """
    from unittest.mock import patch

    from homeassistant import config_entries

    from tests.test_drive import (
        SENSOR_A,
        SENSOR_B,
        _set_temp,
        _setup_fan_boost,
        _setup_mock_heads,
    )

    hass.config.units = US_CUSTOMARY_SYSTEM
    head_a, head_b = await _setup_mock_heads(hass)
    await _set_temp(hass, SENSOR_A, 70)
    await _set_temp(hass, SENSOR_B, 70)
    entry = await _setup_fan_boost(hass, head_a, head_b)

    reloads = 0
    real_reload = hass.config_entries.async_reload

    async def _counting_reload(entry_id):
        nonlocal reloads
        reloads += 1
        return await real_reload(entry_id)

    async def _run_reconfigure(first: str, second: str) -> None:
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={
                "source": config_entries.SOURCE_RECONFIGURE,
                "entry_id": entry.entry_id,
            },
        )
        assert result["step_id"] == "reconfigure"
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"heads": [head_a, head_b]}
        )
        result = await _pass_rooms(hass, result, "reconfigure_rooms")
        assert result["step_id"] == "reconfigure_sensors"
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {"sensor_1": first, "sensor_2": second},
        )
        result = await _press(hass, result, "reconfigure_finish")
        assert result["reason"] == "reconfigure_successful"
        await hass.async_block_till_done()

    with patch.object(
        hass.config_entries, "async_reload", side_effect=_counting_reload
    ):
        # A real change: the two rooms' sensors are swapped. They stay
        # distinct, because one sensor may not drive two rooms.
        await _run_reconfigure(SENSOR_B, SENSOR_A)
        assert reloads == 1, f"changed reconfigure ran {reloads} reloads"
        await _run_reconfigure(SENSOR_B, SENSOR_A)  # identical submit
        assert reloads == 1, f"unchanged reconfigure ran {reloads - 1} extra reloads"


# --- M18: tuning validation (invalid values can't reach stored options) -------


def _tuning_defaults(celsius: bool) -> dict[str, float]:
    """The effective tunable defaults for a unit system, read from const.py.

    An independent oracle: these tests must not restate the numbers the flow
    itself fills in, and the °F and °C profiles hold different ones.
    """
    return dict(unit_profile(celsius)["defaults"])


_FAHRENHEIT = _tuning_defaults(celsius=False)


@pytest.mark.parametrize(
    ("submission", "expected_errors"),
    [
        # Non-finite / non-numeric: `NumberSelector` coerces with float(), which
        # accepts "nan"/"inf" and passes them straight through — NaN then fails
        # every comparison, so no min/max bound can catch it downstream.
        ({CONF_DEMAND_THRESHOLD: float("nan")}, {CONF_DEMAND_THRESHOLD: "not_a_number"}),
        ({CONF_CLAMP_MAX: float("inf")}, {CONF_CLAMP_MAX: "not_a_number"}),
        ({CONF_ECO_COOL_MAX: float("-inf")}, {CONF_ECO_COOL_MAX: "not_a_number"}),
        ({CONF_DEMAND_THRESHOLD: "nan"}, {CONF_DEMAND_THRESHOLD: "not_a_number"}),
        # Negative where the quantity is a magnitude or a duration.
        ({CONF_DEMAND_THRESHOLD: -1.0}, {CONF_DEMAND_THRESHOLD: "must_not_be_negative"}),
        ({CONF_MODE_HYSTERESIS: -1}, {CONF_MODE_HYSTERESIS: "must_not_be_negative"}),
        (
            {CONF_COIL_DRY_MINUTES: -0.5},
            {CONF_COIL_DRY_MINUTES: "must_not_be_negative"},
        ),
        # Inverted pairs: both members are named, because either one of them can
        # be the number the user got wrong.
        (
            {CONF_ECO_HEAT_MIN: _FAHRENHEIT[CONF_ECO_COOL_MAX] + 1.0},
            {
                CONF_ECO_HEAT_MIN: "eco_band_inverted",
                CONF_ECO_COOL_MAX: "eco_band_inverted",
            },
        ),
        (
            {CONF_CLAMP_MIN: _FAHRENHEIT[CONF_CLAMP_MAX] + 1.0},
            {CONF_CLAMP_MIN: "clamp_inverted", CONF_CLAMP_MAX: "clamp_inverted"},
        ),
        (
            {CONF_HEAT_LOCKOUT_FLOOR: _FAHRENHEIT[CONF_COOL_LOCKOUT_CEILING] + 1.0},
            {
                CONF_HEAT_LOCKOUT_FLOOR: "lockout_inverted",
                CONF_COOL_LOCKOUT_CEILING: "lockout_inverted",
            },
        ),
        (
            {CONF_CHANGEOVER_COOL_BELOW: _FAHRENHEIT[CONF_CHANGEOVER_HEAT_ABOVE] + 1.0},
            {
                CONF_CHANGEOVER_COOL_BELOW: "changeover_inverted",
                CONF_CHANGEOVER_HEAT_ABOVE: "changeover_inverted",
            },
        ),
        # Equal changeover thresholds are rejected too: the gap between them is
        # the shoulder season logic.season_lockouts documents as its hysteresis,
        # and a zero-width shoulder flips the heat lockout to the cool lockout on
        # a single forecast reading.
        (
            {CONF_CHANGEOVER_COOL_BELOW: _FAHRENHEIT[CONF_CHANGEOVER_HEAT_ABOVE]},
            {
                CONF_CHANGEOVER_COOL_BELOW: "changeover_inverted",
                CONF_CHANGEOVER_HEAT_ABOVE: "changeover_inverted",
            },
        ),
    ],
    ids=[
        "nan",
        "inf",
        "negative_inf",
        "nan_string",
        "negative_demand_threshold",
        "negative_mode_hysteresis",
        "negative_coil_dry_minutes",
        "eco_band_inverted",
        "clamp_inverted",
        "lockout_inverted",
        "changeover_inverted",
        "changeover_equal",
    ],
)
async def test_options_flow_rejects_invalid_tuning_and_preserves_last_valid(
    hass: HomeAssistant, submission, expected_errors
) -> None:
    """Every invalid class shows its field error and leaves the entry untouched.

    The browser number widget can't produce most of these, but a raw
    WebSocket/API client submits whatever it likes, and the last valid options
    must survive it.
    """
    hass.config.units = US_CUSTOMARY_SYSTEM
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=_VALID,
        options={CONF_DEMAND_THRESHOLD: 3.0, CONF_CLAMP_MAX: 88.0},
        title="MXZ Coordinator",
    )
    entry.add_to_hass(hass)
    before = _entry_snapshot(entry)

    result = await save_options(hass, entry, submission)

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == page_of(next(iter(submission)))
    # A field inside a collapsed section reports on the section key (the
    # frontend renders no field error inside a section), and that section
    # re-opens; fields outside sections keep their own keys.
    owner = {
        field: key for key, owned in SECTION_FIELDS.items() for field in owned
    }
    assert result["errors"] == {
        owner.get(field, field): error for field, error in expected_errors.items()
    }
    assert _entry_snapshot(entry) == before
    # The rejected form still renders the field the user must correct.
    for field in expected_errors:
        assert _form_has_field(result, field)
        if field in owner:
            assert sections(result)[owner[field]].options["collapsed"] is False


@pytest.mark.parametrize(
    "submission",
    [
        # Just inside each ordering bound.
        {CONF_ECO_HEAT_MIN: _FAHRENHEIT[CONF_ECO_COOL_MAX] - 0.1},
        {CONF_CLAMP_MIN: _FAHRENHEIT[CONF_CLAMP_MAX] - 0.1},
        {CONF_HEAT_LOCKOUT_FLOOR: _FAHRENHEIT[CONF_COOL_LOCKOUT_CEILING] - 0.1},
        {CONF_CHANGEOVER_COOL_BELOW: _FAHRENHEIT[CONF_CHANGEOVER_HEAT_ABOVE] - 0.1},
        # Exactly ON the bound: a zero-width band is degenerate but consistent,
        # and these three consumers handle it, so it stays accepted rather than
        # being tightened away. Only the changeover pair is refused, because its
        # gap is the documented shoulder season.
        {CONF_ECO_HEAT_MIN: _FAHRENHEIT[CONF_ECO_COOL_MAX]},
        {CONF_CLAMP_MIN: _FAHRENHEIT[CONF_CLAMP_MAX]},
        {CONF_HEAT_LOCKOUT_FLOOR: _FAHRENHEIT[CONF_COOL_LOCKOUT_CEILING]},
        # Zero stays a legal duration/magnitude (no dwell, no coil-dry period,
        # flip on any deviation) — this change must not redefine it.
        {CONF_DEMAND_THRESHOLD: 0.0},
        {CONF_MODE_HYSTERESIS: 0},
        {CONF_COIL_DRY_MINUTES: 0},
    ],
    ids=[
        "eco_just_inside",
        "clamp_just_inside",
        "lockout_just_inside",
        "changeover_just_inside",
        "eco_equal",
        "clamp_equal",
        "lockout_equal",
        "zero_demand_threshold",
        "zero_mode_hysteresis",
        "zero_coil_dry_minutes",
    ],
)
async def test_options_flow_accepts_boundary_tuning_values(
    hass: HomeAssistant, submission
) -> None:
    """A value at or just inside a bound saves exactly as submitted."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    entry = MockConfigEntry(domain=DOMAIN, data=_VALID, title="MXZ Coordinator")
    entry.add_to_hass(hass)

    result = await save_options(hass, entry, submission)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    key, value = next(iter(submission.items()))
    assert result["data"][key] == value
    assert entry.options[key] == value


async def test_options_flow_keeps_every_untouched_tunable_on_rejection(
    hass: HomeAssistant,
) -> None:
    """A rejected submit preserves the OTHER stored tunables, not just the entry.

    The stored set here is deliberately non-default, so a silent revert to the
    profile defaults would be visible.
    """
    hass.config.units = US_CUSTOMARY_SYSTEM
    stored = {
        CONF_DEMAND_THRESHOLD: 4.5,
        CONF_MODE_HYSTERESIS: 900,
        CONF_CLAMP_MIN: 60.0,
        CONF_CLAMP_MAX: 86.0,
    }
    entry = MockConfigEntry(
        domain=DOMAIN, data=_VALID, options=dict(stored), title="MXZ Coordinator"
    )
    entry.add_to_hass(hass)

    result = await save_options(
        hass, entry, {CONF_CLAMP_MIN: 90.0}  # above the stored clamp_max
    )

    # Both members sit in the setpoint range section, so the error is its.
    assert result["errors"] == {"setpoint_range": "clamp_inverted"}
    assert dict(entry.options) == stored


# --- M41: per-room sensor freshness profiles ---------------------------------


def _freshness_submission(**overrides: object) -> dict[str, object]:
    """Return one complete trusted sample-time profile for a room page."""
    profile: dict[str, object] = {
        "report_interval": 60.0,
        "max_age": 180.0,
        "startup_grace": 180.0,
        "evidence_basis": "sample_timestamp",
        "sample_timestamp_attribute": "sampled_at",
        "sample_sequence_attribute": "",
    }
    profile.update(overrides)
    return profile


async def test_options_flow_round_trips_freshness_profile_into_zone_config(
    hass: HomeAssistant,
) -> None:
    """The six form values retain the exact M36 zone keys and values."""
    zones = [
        {ZONE_NAME: "Primary", ZONE_CLIMATE: "climate.primary", ZONE_SENSOR: "sensor.primary_temp"},
        {ZONE_NAME: "Secondary", ZONE_CLIMATE: "climate.secondary", ZONE_SENSOR: "sensor.secondary_temp"},
    ]
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_ZONES: zones}, title="MXZ Coordinator")
    entry.add_to_hass(hass)

    result = await save_options_page(hass, entry, "room_1", _freshness_submission())

    assert result["type"] is FlowResultType.CREATE_ENTRY
    profile = entry.data[CONF_ZONES][0]
    assert profile[ZONE_REPORT_INTERVAL] == 60.0
    assert profile[ZONE_MAX_AGE] == 180.0
    assert profile[ZONE_STARTUP_GRACE] == 180.0
    assert profile[ZONE_EVIDENCE_BASIS] == "sample_timestamp"
    assert profile[ZONE_SAMPLE_TIMESTAMP_ATTR] == "sampled_at"
    assert "sample_sequence_attribute" not in profile


@pytest.mark.parametrize(
    "units", [US_CUSTOMARY_SYSTEM, METRIC_SYSTEM], ids=["fahrenheit", "celsius"]
)
async def test_options_flow_displayed_minutes_reach_coordinator_deadline(
    hass: HomeAssistant, units
) -> None:
    """F1: form minutes reach M36's real deadline in both unit systems."""
    from homeassistant.util import dt as dt_util

    from custom_components.mxz_coordinator.coordinator import MXZCoordinator

    hass.config.units = units
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_ZONES: _zones("climate.primary", "climate.secondary")},
        title="MXZ Coordinator",
        version=2,
    )
    entry.add_to_hass(hass)
    sample = dt_util.utcnow()
    state = hass.states.get("sensor.primary_temp")
    assert state is not None
    hass.states.async_set(
        "sensor.primary_temp",
        state.state,
        {**state.attributes, "sampled_at": sample.isoformat()},
    )

    result = await open_options_page(hass, entry, "room_1")
    submitted = result["data_schema"](
        nest(result, _freshness_submission(startup_grace=90.0))
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], submitted
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    coordinator = MXZCoordinator(hass, entry)
    assert coordinator._freshness["primary"] == (180.0 * 60.0, 90.0 * 60.0)
    assert coordinator._fresh_deadline["primary"] == time_approx(
        sample.timestamp() + 180.0 * 60.0
    )


async def test_options_profile_in_options_saves_and_reaches_consumer(
    hass: HomeAssistant,
) -> None:
    """F2: the effective options profile is prefilled, saved and consumed."""
    from custom_components.mxz_coordinator.coordinator import MXZCoordinator

    data_zones = _zones("climate.primary", "climate.secondary")
    data_zones[0]["data_state"] = "kept"
    option_zones = deepcopy(data_zones)
    option_zones[0].update(
        {
            ZONE_REPORT_INTERVAL: 2.0,
            ZONE_MAX_AGE: 6.0,
            ZONE_EVIDENCE_BASIS: "ha_state_write",
            "option_state": "kept",
        }
    )
    option_zones[1]["peer_state"] = "untouched"
    peer = deepcopy(option_zones[1])
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_ZONES: data_zones},
        options={
            CONF_ZONES: option_zones,
            CONF_DEMAND_THRESHOLD: 4.5,
            "unrelated_option": "kept",
        },
        title="MXZ Coordinator",
        version=2,
    )
    entry.add_to_hass(hass)
    assert MXZCoordinator(hass, entry)._freshness["primary"] == (360.0, 360.0)

    result = await open_options_page(hass, entry, "room_1")
    assert _form_suggested(result, "report_interval") == 2.0
    result = await submit(
        hass.config_entries.options,
        result,
        _freshness_submission(
            report_interval=1.0,
            max_age=3.0,
            startup_grace=2.0,
            evidence_basis="ha_state_write",
            sample_timestamp_attribute="",
        ),
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    expected = {
        ZONE_REPORT_INTERVAL: 1.0,
        ZONE_MAX_AGE: 3.0,
        ZONE_STARTUP_GRACE: 2.0,
        ZONE_EVIDENCE_BASIS: "ha_state_write",
    }
    # The rooms options held are the ones saved, now in their home, data.
    zones = entry.data[CONF_ZONES]
    assert {key: zones[0][key] for key in expected} == expected
    assert zones[0]["data_state"] == "kept"
    assert zones[0]["option_state"] == "kept"
    assert zones[1] == peer
    assert CONF_ZONES not in entry.options
    assert entry.options["unrelated_option"] == "kept"
    assert entry.options[CONF_DEMAND_THRESHOLD] == 4.5
    assert MXZCoordinator(hass, entry)._freshness["primary"] == (180.0, 120.0)


async def test_options_profile_in_options_clears_and_reaches_consumer(
    hass: HomeAssistant,
) -> None:
    """F2: clearing removes the effective profile without touching its peer."""
    from custom_components.mxz_coordinator.coordinator import MXZCoordinator

    option_zones = _zones("climate.primary", "climate.secondary")
    option_zones[0].update(
        {
            ZONE_REPORT_INTERVAL: 2.0,
            ZONE_MAX_AGE: 6.0,
            ZONE_STARTUP_GRACE: 4.0,
            ZONE_EVIDENCE_BASIS: "sample_timestamp",
            ZONE_SAMPLE_SEQUENCE_ATTR: "sample_sequence",
            "option_state": "kept",
        }
    )
    option_zones[1]["peer_state"] = "untouched"
    peer = deepcopy(option_zones[1])
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_ZONES: _zones("climate.primary", "climate.secondary")},
        options={CONF_ZONES: option_zones, "unrelated_option": "kept"},
        title="MXZ Coordinator",
        version=2,
    )
    entry.add_to_hass(hass)

    result = await open_options_page(hass, entry, "room_1")
    assert _form_suggested(result, "sample_sequence_attribute") == "sample_sequence"
    result = await submit(
        hass.config_entries.options, result, {"evidence_basis": "unknown"}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    freshness_keys = {
        ZONE_REPORT_INTERVAL,
        ZONE_MAX_AGE,
        ZONE_STARTUP_GRACE,
        ZONE_EVIDENCE_BASIS,
        ZONE_SAMPLE_TIMESTAMP_ATTR,
        ZONE_SAMPLE_SEQUENCE_ATTR,
    }
    zones = entry.data[CONF_ZONES]
    assert not freshness_keys.intersection(zones[0])
    assert zones[0]["option_state"] == "kept"
    assert zones[1] == peer
    assert CONF_ZONES not in entry.options
    assert entry.options["unrelated_option"] == "kept"
    assert "primary" not in MXZCoordinator(hass, entry)._freshness


async def test_options_profile_in_options_rejection_is_atomic(
    hass: HomeAssistant,
) -> None:
    """F2/F4: an invalid profile rolls back every change on its room page.

    The page's wiring edit is refused with the profile, in both stores.
    """
    option_zones = _zones("climate.primary", "climate.secondary")
    option_zones[0].update(
        {
            ZONE_REPORT_INTERVAL: 2.0,
            ZONE_MAX_AGE: 6.0,
            ZONE_EVIDENCE_BASIS: "ha_state_write",
        }
    )
    option_zones[1]["peer_state"] = "untouched"
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_ZONES: _zones("climate.primary", "climate.secondary")},
        options={CONF_ZONES: option_zones, CONF_DEMAND_THRESHOLD: 3.0},
        title="MXZ Coordinator",
        version=2,
    )
    entry.add_to_hass(hass)
    before = _entry_snapshot(entry)

    result = await save_options_page(
        hass,
        entry,
        "room_1",
        {
            **_freshness_submission(report_interval=0.0),
            "stage": "sensor.primary_stage",
        },
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "freshness_profile_invalid"}
    assert _entry_snapshot(entry) == before


async def test_reconfigure_review_discloses_effective_freshness_profiles(
    hass: HomeAssistant,
) -> None:
    """F3: configured truth and an unconfigured peer share the review."""
    from custom_components.mxz_coordinator.config_flow import _freshness_summary

    derived = _freshness_summary(
        {
            ZONE_REPORT_INTERVAL: 2.0,
            ZONE_EVIDENCE_BASIS: "ha_state_write",
        }
    )
    assert "maximum age 6 min (three expected reports)" in derived
    assert "startup grace 6 min (defaults to maximum age)" in derived

    data_zones = _zones("climate.primary", "climate.secondary")
    option_zones = deepcopy(data_zones)
    option_zones[0].update(
        {
            ZONE_REPORT_INTERVAL: 1.0,
            ZONE_MAX_AGE: 3.0,
            ZONE_STARTUP_GRACE: 2.0,
            ZONE_EVIDENCE_BASIS: "ha_state_write",
        }
    )
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_ZONES: data_zones},
        options={CONF_ZONES: option_zones},
        title="MXZ Coordinator",
        version=2,
    )
    entry.add_to_hass(hass)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={
            "source": config_entries.SOURCE_RECONFIGURE,
            "entry_id": entry.entry_id,
        },
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"heads": ["climate.primary", "climate.secondary"]},
    )
    result = await _pass_rooms(hass, result, "reconfigure_rooms")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "sensor_1": "sensor.primary_temp",
            "sensor_2": "sensor.secondary_temp",
        },
    )

    assert result["type"] is FlowResultType.MENU
    summary = result["description_placeholders"]["summary"]
    assert summary.count("Never counts as stale.") == 1
    assert "expected every 1 min" in summary
    assert "maximum age 3 min (explicit; overrides three-report default)" in summary
    assert "startup grace 2 min (explicit)" in summary
    assert "evidence: each HA state write (source contract required)" in summary


async def test_options_freshness_error_has_english_copy() -> None:
    """F4: the one emitted profile error resolves in both English files.

    The empty-maximum-age rule lives in Maximum age's own help, and the unit
    is minutes: shown in each duration box, so no label needs to say it.
    """
    import json
    from pathlib import Path

    from custom_components.mxz_coordinator.config_flow import _room_schema

    messages = []
    root = Path("custom_components/mxz_coordinator")
    for path in (root / "strings.json", root / "translations/en.json"):
        data = json.loads(path.read_text())
        message = data["options"]["error"]["freshness_profile_invalid"]
        assert "finite positive minutes" in message
        assert "Nothing was saved" not in message
        freshness = data["options"]["step"]["room"]["sections"]["freshness"]
        assert "three missed reports" not in freshness["description"]
        assert "empty means three report intervals" in freshness["data_description"]["max_age"]
        durations = ("report_interval", "max_age", "startup_grace")
        assert all(freshness["data"][key] for key in durations)
        assert not [
            label
            for label in freshness["data"].values()
            if "seconds" in label or "hours" in label
        ]
        messages.append(message)
    assert messages[0] == messages[1]

    form = {"data_schema": _room_schema({})}
    for key in ("report_interval", "max_age", "startup_grace"):
        _, number = marker_of(form, key)
        assert number.config["unit_of_measurement"] == "min", key


@pytest.mark.parametrize(
    "submission",
    [
        _freshness_submission(report_interval=0),
        _freshness_submission(max_age=float("inf")),
        _freshness_submission(max_age=30),
        _freshness_submission(evidence_basis="not_a_basis"),
        _freshness_submission(sample_timestamp_attribute="", sample_sequence_attribute=""),
        _freshness_submission(evidence_basis="ha_state_write"),
    ],
    ids=["nonpositive", "nonfinite", "max_below_interval", "bad_basis", "missing_marker", "marker_for_ha_write"],
)
async def test_options_flow_rejects_invalid_freshness_profile_without_mutation(
    hass: HomeAssistant, submission: dict[str, object]
) -> None:
    """Scenario 19 submission: one form error and the valid profile survives."""
    stored_zone = {
        ZONE_NAME: "Primary",
        ZONE_CLIMATE: "climate.primary",
        ZONE_SENSOR: "sensor.primary_temp",
        ZONE_REPORT_INTERVAL: 120.0,
        ZONE_MAX_AGE: 360.0,
        ZONE_EVIDENCE_BASIS: "ha_state_write",
    }
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_ZONES: [stored_zone, {ZONE_NAME: "Secondary", ZONE_CLIMATE: "climate.secondary", ZONE_SENSOR: "sensor.secondary_temp"}]},
        options={CONF_DEMAND_THRESHOLD: 3.0},
        title="MXZ Coordinator",
    )
    entry.add_to_hass(hass)
    before = _entry_snapshot(entry)

    result = await save_options_page(hass, entry, "room_1", submission)

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "freshness_profile_invalid"}
    assert _entry_snapshot(entry) == before


async def test_options_flow_clears_freshness_profile_to_unknown_cadence(
    hass: HomeAssistant,
) -> None:
    """Clearing all six fields removes cadence and evidence from the room."""
    zones = [
        {ZONE_NAME: "Primary", ZONE_CLIMATE: "climate.primary", ZONE_SENSOR: "sensor.primary_temp", ZONE_REPORT_INTERVAL: 60.0, ZONE_MAX_AGE: 180.0, ZONE_EVIDENCE_BASIS: "ha_state_write"},
        {ZONE_NAME: "Secondary", ZONE_CLIMATE: "climate.secondary", ZONE_SENSOR: "sensor.secondary_temp"},
    ]
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_ZONES: zones}, title="MXZ Coordinator")
    entry.add_to_hass(hass)
    clear = {"evidence_basis": "unknown"}
    result = await save_options_page(hass, entry, "room_1", clear)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert not set(entry.data[CONF_ZONES][0]).intersection({ZONE_REPORT_INTERVAL, ZONE_MAX_AGE, ZONE_STARTUP_GRACE, ZONE_EVIDENCE_BASIS, ZONE_SAMPLE_TIMESTAMP_ATTR})


@pytest.mark.parametrize(
    "celsius", [False, True], ids=["fahrenheit", "celsius"]
)
async def test_setup_flow_rejects_then_accepts_symmetrically_per_unit(
    hass: HomeAssistant, celsius: bool
) -> None:
    """The same relative case behaves identically in °F and °C at setup.

    °C and °F have different default tunables (const.unit_profile), so the
    thresholds are derived per unit rather than hardcoded. An inverted clamp
    pair creates no entry; resubmitting the equal-value boundary does.
    """
    hass.config.units = METRIC_SYSTEM if celsius else US_CUSTOMARY_SYSTEM
    defaults = _tuning_defaults(celsius)
    clamp_max = float(defaults[CONF_CLAMP_MAX])

    result = await _start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"heads": ["climate.primary", "climate.secondary"]}
    )
    result = await _pass_rooms(hass, result)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"sensor_1": "sensor.primary_temp", "sensor_2": "sensor.secondary_temp"},
    )
    result = await setup_tuning(hass, result, {CONF_CLAMP_MIN: clamp_max + 1.0})

    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "limits"
    # Both members sit in the setpoint range section, so the error is its.
    assert result["errors"] == {"setpoint_range": "clamp_inverted"}
    assert hass.config_entries.async_entries(DOMAIN) == []

    result = await submit(
        hass.config_entries.flow, result, {CONF_CLAMP_MIN: clamp_max}
    )
    result = await _press(hass, await _press(hass, result, "review"), "finish")

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["options"][CONF_CLAMP_MIN] == clamp_max
    assert result["options"][CONF_CLAMP_MAX] == clamp_max
    # The unit's own defaults still fill everything the user didn't touch.
    assert result["options"][CONF_ECO_HEAT_MIN] == defaults[CONF_ECO_HEAT_MIN]


async def test_options_flow_validates_symmetrically_in_celsius(
    hass: HomeAssistant,
) -> None:
    """A sub-zero eco extreme is legal in °C; only inverting the band is not.

    Temperatures must never be caught by the negative-value rule — below zero is
    an ordinary Celsius reading.
    """
    hass.config.units = METRIC_SYSTEM
    defaults = _tuning_defaults(celsius=True)
    entry = MockConfigEntry(domain=DOMAIN, data=_VALID, title="MXZ Coordinator")
    entry.add_to_hass(hass)
    before = _entry_snapshot(entry)

    result = await open_options_page(hass, entry, "limits")
    assert prefilled(result)[CONF_ECO_COOL_MAX] == defaults[CONF_ECO_COOL_MAX]
    result = await submit(
        hass.config_entries.options,
        result,
        {CONF_ECO_HEAT_MIN: float(defaults[CONF_ECO_COOL_MAX]) + 1.0},
    )
    assert result["errors"] == {
        CONF_ECO_HEAT_MIN: "eco_band_inverted",
        CONF_ECO_COOL_MAX: "eco_band_inverted",
    }
    assert _entry_snapshot(entry) == before

    result = await submit(
        hass.config_entries.options, result, {CONF_ECO_HEAT_MIN: -5.0}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_ECO_HEAT_MIN] == -5.0


def test_validate_tunables_covers_a_field_its_selector_already_bounds() -> None:
    """The deadband's own selector rejects negatives, so the flow never sees one.

    Kept in the validator anyway: it is the only check that survives a schema
    change, and the schema's own refusal is an exception (InvalidData), not a
    field error a user can read. Asserted here directly because no flow
    submission can reach it.
    """
    engage_min, engage_max = unit_profile(celsius=False)["engage_bounds"]
    schema = _tunables_schema({}, engage_min, engage_max)
    with pytest.raises(vol.Invalid):
        schema({CONF_ENGAGE_DEADBAND: -1.0})
    assert tunable_errors({CONF_ENGAGE_DEADBAND: -1.0}) == {
        CONF_ENGAGE_DEADBAND: "must_not_be_negative"
    }
    # A value problem outranks an ordering it would make meaningless.
    assert tunable_errors(
        {CONF_CLAMP_MIN: float("nan"), CONF_CLAMP_MAX: 50.0}
    ) == {CONF_CLAMP_MIN: "not_a_number"}


async def test_migration_does_not_revalidate_stored_tuning(hass: HomeAssistant) -> None:
    """A v1->v2 migration never re-validates stored tuning.

    Validation runs at flow-submit time only. A legacy entry already holding a
    combination the validator would now reject on resubmit (an inverted eco
    band) must still migrate unchanged — an upgrade may not turn a working
    install into a broken one.
    """
    from custom_components.mxz_coordinator import async_migrate_entry

    stored = {CONF_ECO_HEAT_MIN: 90.0, CONF_ECO_COOL_MAX: 78.0}
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=1,
        title="MXZ Coordinator",
        data=dict(_VALID),
        options=dict(stored),
    )
    entry.add_to_hass(hass)

    assert await async_migrate_entry(hass, entry)

    assert entry.version == 2
    # The tuning is untouched; the only addition is the idle action this
    # pre-3.3 entry was running under, now stored (v2.2).
    assert dict(entry.options) == {**stored, CONF_IDLE_ACTION: IDLE_ACTION_FAN_ONLY}
    assert entry.data[CONF_ZONES][0][ZONE_CLIMATE] == _VALID[CONF_PRIMARY_CLIMATE]
    # The same combination IS rejected when a human resubmits it.
    assert tunable_errors(stored) == {
        CONF_ECO_HEAT_MIN: "eco_band_inverted",
        CONF_ECO_COOL_MAX: "eco_band_inverted",
    }


def _stored_freshness_entry(
    hass: HomeAssistant, profile: dict, options_owned: bool
) -> MockConfigEntry:
    """Give the effective profile a conflicting data control when options owns it."""
    zones = _zones("climate.primary", "climate.secondary")
    zones[0].update(profile)
    data_zones = deepcopy(zones)
    options = {CONF_DEMAND_THRESHOLD: 3.0, "unrelated_option": "retained"}
    if options_owned:
        data_zones = _zones("climate.primary", "climate.secondary")
        data_zones[0].update(report_interval=20.0, evidence_basis="ha_state_write")
        options[CONF_ZONES] = deepcopy(zones)
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        data={CONF_ZONES: data_zones},
        options=options,
        title="Stored profile",
    )
    entry.add_to_hass(hass)
    return entry


async def _stored_freshness_review(
    hass: HomeAssistant, entry: MockConfigEntry
) -> str:
    """Read the actual heads → rooms → sensors → review disclosure."""
    result = await _start_reconfigure_flow(hass, entry)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"heads": ["climate.primary", "climate.secondary"]}
    )
    result = await _pass_rooms(hass, result, "reconfigure_rooms")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"sensor_1": "sensor.primary_temp", "sensor_2": "sensor.secondary_temp"},
    )
    assert result["type"] is FlowResultType.MENU
    summary = result["description_placeholders"]["summary"]
    hass.config_entries.flow.async_abort(result["flow_id"])
    return summary


@pytest.mark.parametrize("options_owned", [False, True], ids=["data", "options"])
@pytest.mark.parametrize(
    "marker",
    [None, ZONE_SAMPLE_TIMESTAMP_ATTR, ZONE_SAMPLE_SEQUENCE_ATTR],
    ids=["clean", "timestamp", "sequence"],
)
async def test_reconfigure_stored_ha_write_profile_matches_consumer(
    hass: HomeAssistant, options_owned: bool, marker: str | None
) -> None:
    """An ignored stored marker cannot hide the consumer's six-minute cutoff."""
    from custom_components.mxz_coordinator.coordinator import MXZCoordinator

    profile = {ZONE_REPORT_INTERVAL: 2.0, ZONE_EVIDENCE_BASIS: "ha_state_write"}
    if marker is not None:
        profile[marker] = "previous_marker"
    entry = _stored_freshness_entry(hass, profile, options_owned)
    before = _entry_snapshot(entry)
    coord = MXZCoordinator(hass, entry)
    assert coord._freshness == {"primary": (360.0, 360.0)}
    assert coord._evidence["primary"] == ("ha_state_write", None, False)
    assert coord._fresh_deadline["primary"] - coord._started_ts == pytest.approx(360.0)
    state = hass.states.get("sensor.primary_temp")
    for elapsed, expected in [(359.0, "awaiting_report"), (360.0, "stale"), (361.0, "stale")]:
        health, _ = coord._sensor_health(
            coord.zones[0], state, True, coord._started_ts + elapsed
        )
        assert health == expected

    summary = await _stored_freshness_review(hass, entry)
    primary, secondary = summary.split("Priority 1", 1)[1].split("Priority 2", 1)
    assert "does not time out" not in primary, "Review denies the enforced cutoff"
    assert "invalid stored profile" not in primary
    assert "expected every 2 min" in primary
    assert "maximum age 6 min (three expected reports)" in primary
    assert "startup grace 6 min (defaults to maximum age)" in primary
    assert "evidence: each HA state write (source contract required)" in primary
    assert "Never counts as stale." in secondary
    assert _entry_snapshot(entry) == before


@pytest.mark.parametrize("options_owned", [False, True], ids=["data", "options"])
@pytest.mark.parametrize(
    "marker", [ZONE_SAMPLE_TIMESTAMP_ATTR, ZONE_SAMPLE_SEQUENCE_ATTR],
    ids=["timestamp", "sequence"],
)
async def test_options_ha_write_unused_marker_rejection_preserves_entry(
    hass: HomeAssistant, options_owned: bool, marker: str
) -> None:
    """New HA-write submissions still reject either marker and every accompanying edit."""
    from custom_components.mxz_coordinator.coordinator import MXZCoordinator

    entry = _stored_freshness_entry(
        hass, {ZONE_REPORT_INTERVAL: 2.0, ZONE_EVIDENCE_BASIS: "ha_state_write"},
        options_owned,
    )
    before = _entry_snapshot(entry)
    result = await open_options_page(hass, entry, "room_1")
    flat = {
        "report_interval": 2.0,
        "evidence_basis": "ha_state_write",
        marker: "previous_marker",
        "stage": "sensor.primary_stage",
    }
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], result["data_schema"](nest(result, flat))
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "freshness_profile_invalid"}
    assert _entry_snapshot(entry) == before
    assert MXZCoordinator(hass, entry)._freshness == {"primary": (360.0, 360.0)}
    # Removing the marker permits the same form to save the accompanying edit.
    flat.pop(marker)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], result["data_schema"](nest(result, flat))
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    zones = {**entry.data, **entry.options}[CONF_ZONES]
    assert zones[0][ZONE_STAGE_SENSOR] == "sensor.primary_stage"
    assert entry.options[CONF_DEMAND_THRESHOLD] == 3.0
    assert entry.options["unrelated_option"] == "retained"
    assert MXZCoordinator(hass, entry)._freshness == {"primary": (360.0, 360.0)}


@pytest.mark.parametrize("options_owned", [False, True], ids=["data", "options"])
@pytest.mark.parametrize(
    ("profile", "disclosure"),
    [
        ({}, "Never counts as stale."),
        ({ZONE_REPORT_INTERVAL: 2.0, ZONE_MAX_AGE: 1.0,
          ZONE_EVIDENCE_BASIS: "ha_state_write"}, "Cadence: invalid stored profile"),
        ({ZONE_REPORT_INTERVAL: 2.0, ZONE_EVIDENCE_BASIS: "sample_timestamp",
          ZONE_SAMPLE_TIMESTAMP_ATTR: "sample_time",
          ZONE_SAMPLE_SEQUENCE_ATTR: "sample_number"}, "Cadence: invalid stored profile"),
        ({ZONE_REPORT_INTERVAL: "2.0", ZONE_EVIDENCE_BASIS: "ha_state_write"},
         "no maximum age"),
    ],
    ids=["unknown", "inverted-duration", "ambiguous-marker", "numeric-string"],
)
async def test_reconfigure_unenforced_profile_matches_consumer(
    hass: HomeAssistant, options_owned: bool, profile: dict, disclosure: str
) -> None:
    """Unknown and consumer-rejected stored profiles must still disclose no cutoff."""
    from custom_components.mxz_coordinator.coordinator import MXZCoordinator

    entry = _stored_freshness_entry(hass, profile, options_owned)
    before = _entry_snapshot(entry)
    coord = MXZCoordinator(hass, entry)
    assert coord._freshness == {}
    assert "primary" not in coord._fresh_deadline
    assert "primary" not in coord._grace_until
    health, _ = coord._sensor_health(
        coord.zones[0], hass.states.get("sensor.primary_temp"), True,
        coord._started_ts + 361.0,
    )
    assert health == "cadence_unknown"
    summary = await _stored_freshness_review(hass, entry)
    primary = summary.split("Priority 1", 1)[1].split("Priority 2", 1)[0]
    assert disclosure in primary
    if profile:
        assert "does not time out this sensor" in primary
    else:
        assert "Counts as stale after" not in primary
    assert _entry_snapshot(entry) == before


_FLOW_SOURCES = ("config_flow.py", "capabilities.py", "settings.py")
_FLOW_SECTIONS = (
    ("config", "abort"),
    ("config", "error"),
    ("options", "abort"),
    ("options", "error"),
)


def _flow_reasons(sources: dict[str, str]) -> dict[tuple[str, str], set[str]]:
    """Statically collect every abort/error reason each flow class can produce.

    Direct sites inside a ConfigFlow/OptionsFlow class: ``async_abort(reason=)``,
    ``AbortFlow(...)``, ``_abort_if_unique_id_configured()`` (HA's
    ``already_configured``), ``errors[...] = "..."`` and ``errors={...}``.
    Indirect sites: every module-level ``*_problem``/``*_error(s)``/``_validate_*``
    helper the class names contributes the literals it returns or stores in
    ``errors`` — including those unpacked from a constant table such as
    ``settings.ORDERED_PAIRS``.
    """
    import ast
    import re

    def literal(node: ast.AST | None) -> str | None:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        return None

    def is_errors_slot(node: ast.AST) -> bool:
        return (
            isinstance(node, ast.Subscript)
            and isinstance(node.value, ast.Name)
            and node.value.id == "errors"
        )

    constants: dict[str, ast.AST] = {}
    helpers: dict[str, ast.FunctionDef] = {}
    classes: list[ast.ClassDef] = []
    for text in sources.values():
        for node in ast.parse(text).body:
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        constants[target.id] = node.value
            elif isinstance(node, ast.AnnAssign) and node.value is not None:
                if isinstance(node.target, ast.Name):
                    constants[node.target.id] = node.value
            elif isinstance(node, ast.FunctionDef) and re.search(
                r"(_problem|_errors?)$|^_validate_", node.name
            ):
                helpers[node.name] = node
            elif isinstance(node, ast.ClassDef):
                classes.append(node)

    def direct(scope: ast.AST) -> tuple[set[str], set[str]]:
        aborts: set[str] = set()
        errors: set[str] = set()
        for node in ast.walk(scope):
            if isinstance(node, ast.Call):
                func = node.func
                name = func.attr if isinstance(func, ast.Attribute) else getattr(
                    func, "id", None
                )
                if name == "async_abort":
                    aborts.update(
                        value
                        for keyword in node.keywords
                        if keyword.arg == "reason"
                        and (value := literal(keyword.value))
                    )
                elif name == "AbortFlow" and node.args:
                    if value := literal(node.args[0]):
                        aborts.add(value)
                elif name == "_abort_if_unique_id_configured":
                    aborts.add("already_configured")
                for keyword in node.keywords:
                    if keyword.arg == "errors" and isinstance(keyword.value, ast.Dict):
                        errors.update(
                            value
                            for item in keyword.value.values
                            if (value := literal(item))
                        )
            elif (
                isinstance(node, ast.Assign)
                and any(is_errors_slot(target) for target in node.targets)
                and (value := literal(node.value))
            ):
                errors.add(value)
        return aborts, errors

    def helper_reasons(function: ast.FunctionDef) -> set[str]:
        found = set(direct(function)[1])
        for node in ast.walk(function):
            if isinstance(node, ast.Return) and node.value is not None:
                value = node.value
                if isinstance(value, ast.Tuple) and value.elts:
                    value = value.elts[0]
                if reason := literal(value):
                    found.add(reason)
            elif (
                isinstance(node, ast.For)
                and isinstance(node.iter, ast.Name)
                and isinstance(node.target, ast.Tuple)
                and isinstance(table := constants.get(node.iter.id), ast.Tuple)
            ):
                stored = {
                    assign.value.id
                    for assign in ast.walk(node)
                    if isinstance(assign, ast.Assign)
                    and isinstance(assign.value, ast.Name)
                    and any(is_errors_slot(target) for target in assign.targets)
                }
                for index, element in enumerate(node.target.elts):
                    if isinstance(element, ast.Name) and element.id in stored:
                        for row in table.elts:
                            if isinstance(row, ast.Tuple) and (
                                reason := literal(row.elts[index])
                            ):
                                found.add(reason)
        return found

    reasons: dict[tuple[str, str], set[str]] = {key: set() for key in _FLOW_SECTIONS}
    for flow in classes:
        bases = {getattr(base, "id", getattr(base, "attr", "")) for base in flow.bases}
        if any("OptionsFlow" in base for base in bases):
            section = "options"
        elif any("ConfigFlow" in base for base in bases):
            section = "config"
        else:
            continue
        aborts, errors = direct(flow)
        reasons[section, "abort"] |= aborts
        reasons[section, "error"] |= errors
        # Each helper the class names, and each helper those name in turn.
        pending = [
            node.id
            for node in ast.walk(flow)
            if isinstance(node, ast.Name) and node.id in helpers
        ]
        reached: set[str] = set()
        while pending:
            if (name := pending.pop()) in reached:
                continue
            reached.add(name)
            reasons[section, "error"] |= helper_reasons(helpers[name])
            pending += [
                node.id
                for node in ast.walk(helpers[name])
                if isinstance(node, ast.Name) and node.id in helpers
            ]
    return reasons


def _shipped_flow_reasons():
    from pathlib import Path

    import custom_components.mxz_coordinator as component

    folder = Path(component.__file__).parent
    sources = {name: (folder / name).read_text(encoding="utf-8") for name in _FLOW_SOURCES}
    return folder, _flow_reasons(sources)


def test_flow_reason_scan_finds_every_kind_of_site() -> None:
    """Negative oracle for the scan: each site shape lands in its own section."""
    source = '''
class Flow(ConfigFlow, domain="x"):
    async def async_step_a(self, user_input=None):
        errors = {}
        errors["base"] = "literal_error"
        if problem := _thing_problem():
            errors["base"] = problem[0]
        self._abort_if_unique_id_configured()
        if user_input:
            raise AbortFlow("raised_abort")
        return self.async_abort(reason="never_translated")


class Options(OptionsFlow):
    async def async_step_init(self, user_input=None):
        if errors := _validate_input(user_input):
            return self.async_show_form(step_id="init", errors=errors)
        return self.async_show_form(step_id="init", errors={"base": "options_literal"})


_PAIRS = (("low", "high", "pair_error"),)


def _thing_problem():
    if _inner_error():
        return "tuple_error", {}
    return None


def _inner_error():
    return "nested_error"


def _unused_problem():
    return "never_reachable"


def _validate_input(data):
    errors = {}
    for low, high, error in _PAIRS:
        errors[low] = errors[high] = error
    return errors
'''
    reasons = _flow_reasons({"flow.py": source})
    assert reasons == {
        ("config", "abort"): {"already_configured", "raised_abort", "never_translated"},
        ("config", "error"): {"literal_error", "tuple_error", "nested_error"},
        ("options", "abort"): set(),
        ("options", "error"): {"options_literal", "pair_error"},
    }
    # A strings file that lacks the new reasons is reported, not passed.
    shipped = {"config": {"abort": {"already_configured": "Already configured."}}}
    missing = reasons["config", "abort"] - set(shipped["config"]["abort"])
    assert missing == {"raised_abort", "never_translated"}


def test_every_flow_reason_has_a_local_string() -> None:
    """Every reason a flow can abort or error with has text in every strings file.

    A custom integration has no access to Home Assistant's shared abort strings,
    so a missing key shows the user the raw reason (``reconfigure_successful``).
    """
    import json

    folder, reasons = _shipped_flow_reasons()
    # The scan must actually reach each section and each indirect path.
    assert {"already_configured", "reconfigure_successful"} <= reasons["config", "abort"]
    assert "empty_options" in reasons["options", "abort"]
    assert {
        "duplicate_heads",
        "heads_already_configured",
        "room_name_empty",
        "sensor_missing",
        "head_missing_idle_modes",
        "not_a_number",
        "clamp_inverted",
    } <= reasons["config", "error"]
    assert {
        "freshness_profile_invalid",
        "idle_action_unsupported",
        "must_not_be_negative",
        "changeover_inverted",
        "opening_notify_service_invalid",
        "single_head_needs_generic",
    } <= reasons["options", "error"]

    paths = [folder / "strings.json", *sorted((folder / "translations").glob("*.json"))]
    assert len(paths) > 1
    for path in paths:
        data = json.loads(path.read_text(encoding="utf-8"))
        for (section, kind), keys in reasons.items():
            shipped = data.get(section, {}).get(kind, {})
            missing = sorted(keys - set(shipped))
            assert not missing, f"{path.name} {section}.{kind} lacks {missing}"
            assert all(isinstance(shipped[key], str) and shipped[key] for key in keys)
            assert not any("[%key:" in shipped[key] for key in keys)


def test_translation_files_share_flow_reason_keys() -> None:
    """Every translation carries exactly the flow abort/error keys strings.json has."""
    import json

    folder, _ = _shipped_flow_reasons()
    strings = json.loads((folder / "strings.json").read_text(encoding="utf-8"))
    paths = sorted((folder / "translations").glob("*.json"))
    assert paths
    for path in paths:
        data = json.loads(path.read_text(encoding="utf-8"))
        for section, kind in _FLOW_SECTIONS:
            expected = strings[section].get(kind, {})
            actual = data.get(section, {}).get(kind, {})
            assert set(actual) == set(expected), f"{path.name} {section}.{kind}"
            if path.name == "en.json":
                assert actual == expected


async def test_every_flow_reason_resolves_through_home_assistant(
    hass: HomeAssistant,
) -> None:
    """Home Assistant's own translation loader finds text for every reason."""
    from homeassistant.helpers.translation import async_get_translations

    _, reasons = _shipped_flow_reasons()
    for (section, kind), keys in reasons.items():
        translations = await async_get_translations(hass, "en", section, [DOMAIN])
        for reason in keys:
            text = translations.get(f"component.{DOMAIN}.{section}.{kind}.{reason}")
            assert text and text != reason, (section, kind, reason)


async def test_reconfigure_success_shows_a_sentence_not_the_reason_key(
    hass: HomeAssistant,
) -> None:
    """The finished reconfigure dialog resolves to the shipped English text."""
    from homeassistant.helpers.translation import async_get_translations

    current = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_ZONES: _zones("climate.a", "climate.b")},
        title="Current coordinator",
        unique_id="climate.a|climate.b",
        version=2,
    )
    current.add_to_hass(hass)

    result = await _start_reconfigure_flow(hass, current)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"heads": ["climate.a", "climate.b"]}
    )
    result = await _pass_rooms(hass, result, "reconfigure_rooms")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"sensor_1": "sensor.a_corrected", "sensor_2": "sensor.b_corrected"},
    )
    result = await _press(hass, result, "reconfigure_finish")

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    translations = await async_get_translations(hass, "en", "config", [DOMAIN])
    assert (
        translations[f"component.{DOMAIN}.config.abort.{result['reason']}"]
        == "Reconfiguration was successful."
    )


# -- Leave the head on at target (Discussion #166, Ask 1): the room page -----------------------

async def _left_on_house(hass: HomeAssistant, freezer: Any, **kwargs: Any) -> Any:
    from tests.left_on import house

    return await house(hass, freezer, **kwargs)


async def test_the_leave_alone_flag_is_offered_for_an_eligible_head_and_off_by_default(
    hass: HomeAssistant, freezer: Any,
) -> None:
    home = await _left_on_house(hass, freezer, rooms=({}, {}))
    entry = home.entry
    before = [dict(zone) for zone in entry.data[CONF_ZONES]]
    result = await open_options_page(hass, entry, "room_1")
    assert "leave_alone" in fields(result)
    assert prefilled(result)["leave_alone"] is False
    await submit(hass.config_entries.options, result, prefilled(result))
    await hass.async_block_till_done()
    assert entry.data[CONF_ZONES] == before  # off stores no key
    result = await open_options_page(hass, entry, "room_1")
    await submit(hass.config_entries.options, result, {**prefilled(result), "leave_alone": True})
    await hass.async_block_till_done()
    assert entry.data[CONF_ZONES] == [{**before[0], "leave_alone": True}, before[1]]
    for store in (entry.data, entry.options):
        assert "leave_alone" not in store
    assert [zone.leave_alone for zone in entry.runtime_data.zones] == [True, False]


@pytest.mark.parametrize("kind", ["range", "local_not_esphome", "cloud", "generic", "no_hvac_action"])
async def test_the_leave_alone_flag_is_hidden_for_any_other_head_and_a_save_keeps_the_key(
    hass: HomeAssistant, freezer: Any, kind: str,
) -> None:
    from tests.cloud_heads import COMFORT, ESPHOME
    from tests.left_on import LEAVE, LeftOnHead
    from tests.test_drive import MockHead

    heads = [LeftOnHead("a"), LeftOnHead("b")]
    platforms = (ESPHOME, ESPHOME)
    room: dict[str, Any] = {}
    if kind == "range":
        heads = [MockHead("a"), MockHead("b")]
    elif kind == "local_not_esphome":
        platforms = ("invented_house", ESPHOME)
    elif kind == "cloud":
        platforms, room = (COMFORT, ESPHOME), {ZONE_HEAD_TYPE: HEAD_TYPE_CLOUD}
    elif kind == "generic":
        platforms, room = ("invented_house", ESPHOME), {ZONE_HEAD_TYPE: HEAD_TYPE_GENERIC}
    else:
        heads[0].reports_action = False
    home = await _left_on_house(
        hass, freezer, rooms=({**LEAVE, **room}, {}), heads=heads, platforms=platforms,
    )
    entry = home.entry
    before = [dict(zone) for zone in entry.data[CONF_ZONES]]
    result = await open_options_page(hass, entry, "room_1")
    assert "leave_alone" not in fields(result)
    await submit(hass.config_entries.options, result, prefilled(result))
    await hass.async_block_till_done()
    assert entry.data[CONF_ZONES] == before  # the stored key is left as it was


@pytest.mark.parametrize("kind", ["eligible", "range", "local_not_esphome", "cloud_type", "no_hvac_action"])
async def test_a_raw_save_turning_leave_alone_on_is_refused_where_it_cannot_work(
    hass: HomeAssistant, freezer: Any, kind: str,
) -> None:
    from custom_components.mxz_coordinator.config_flow import _room_problem
    from tests.cloud_heads import ESPHOME
    from tests.left_on import LeftOnHead
    from tests.test_drive import MockHead

    heads = [LeftOnHead("a"), LeftOnHead("b")]
    platforms = (ESPHOME, ESPHOME)
    values: dict[str, Any] = {"leave_alone": True}
    if kind == "range":
        heads = [MockHead("a"), MockHead("b")]
    elif kind == "local_not_esphome":
        platforms = ("invented_house", ESPHOME)
    elif kind == "cloud_type":
        platforms = ("invented_house", ESPHOME)
        values["head_type"] = HEAD_TYPE_CLOUD
    elif kind == "no_hvac_action":
        heads[0].reports_action = False
    home = await _left_on_house(hass, freezer, rooms=({}, {}), heads=heads, platforms=platforms)
    head = home.heads[0].entity_id
    unit = str(hass.config.units.temperature_unit)
    problem = _room_problem(hass, head, values, unit, 2)
    if kind == "eligible":
        assert problem is None
    else:
        assert problem == ("leave_alone_unsupported", "base", frozenset())
    # Off is never refused.
    assert _room_problem(hass, head, {**values, "leave_alone": False}, unit, 2) is None


# The approved L5 text (PROPOSAL.md L5, Discussion #166), written here independently of
# strings.json so a drift in either copy fails.
L5_ERROR = (
    "Leave the head on at target needs an ESPHome head with one setpoint that reports what it is"
    " doing."
)


def test_the_leave_alone_copy_is_translated_and_labelled_beta() -> None:
    root = Path("custom_components/mxz_coordinator")
    copies = []
    for path in (root / "strings.json", root / "translations/en.json"):
        strings = json.loads(path.read_text())
        room = strings["options"]["step"]["room"]
        assert "leave_alone" not in room["data"]
        assert "leave_alone" not in room["data_description"]
        assert next(iter(room["sections"])) == "at_target"
        at_target = room["sections"]["at_target"]
        copies.append((
            at_target["name"],
            at_target["data"]["leave_alone"],
            at_target["data_description"]["leave_alone"],
            strings["options"]["error"]["leave_alone_unsupported"],
        ))
    assert copies[0] == copies[1]
    section_name, label, description, error = copies[0]
    assert section_name == "When this room reaches target"
    assert label == "Leave the head on at target (beta)"
    assert "(beta)" in label
    assert "{leave_on_url}" in description
    assert "cool" in description.lower() and "wall controller" in description
    assert "both or neither" in description
    assert error == L5_ERROR


async def test_at_target_section_is_first_and_opens_when_stored_on(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """L1: 'When this room reaches target' is first among room sections, collapsed when off,
    open by itself when stored on, and passes leave_on_url."""
    from tests.left_on import LEAVE

    home = await _left_on_house(hass, freezer, rooms=(LEAVE, {}))
    entry = home.entry

    on_page = await open_options_page(hass, entry, "room_1")
    on_sections = sections(on_page)
    assert next(iter(on_sections)) == "at_target"
    assert on_sections["at_target"].options["collapsed"] is False
    assert on_page["description_placeholders"]["leave_on_url"].endswith(
        "docs/FEATURES.md#leave-the-head-on-at-target-beta"
    )
    hass.config_entries.options.async_abort(on_page["flow_id"])

    off_page = await open_options_page(hass, entry, "room_2")
    off_sections = sections(off_page)
    assert next(iter(off_sections)) == "at_target"
    assert off_sections["at_target"].options["collapsed"] is True
    hass.config_entries.options.async_abort(off_page["flow_id"])


async def test_room_page_groups_top_fields_into_sections_and_routes_section_errors(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """C1: top fields are grouped into Head and wiring, Priority, and Own remote sections,
    leaving Allow Dry mode top-level; errors on sectioned fields map to their section keys."""
    from custom_components.mxz_coordinator.config_flow import _errors_by_section
    from custom_components.mxz_coordinator.settings import room_section_groups

    home = await _left_on_house(hass, freezer, rooms=({}, {}))
    page = await open_options_page(hass, home.entry, "room_1")
    top_keys = [
        marker.schema
        for marker, value in page["data_schema"].schema.items()
        if marker.schema not in sections(page)
    ]
    assert top_keys == ["allow_dry"]
    assert list(sections(page))[:4] == ["at_target", "wiring", "priority", "own_remote"]
    hass.config_entries.options.async_abort(page["flow_id"])

    groups = room_section_groups()
    assert _errors_by_section(groups, {"head_type": "e1"}) == {"wiring": "e1"}
    assert _errors_by_section(groups, {"stage": "e2"}) == {"wiring": "e2"}
    assert _errors_by_section(groups, {"safety_priority_entity": "e3"}) == {"priority": "e3"}
    assert _errors_by_section(groups, {"hands_off": "e4"}) == {"own_remote": "e4"}
    assert _errors_by_section(groups, {"leave_alone": "e5"}) == {"at_target": "e5"}
    assert _errors_by_section(groups, {"allow_dry": "e6"}) == {"allow_dry": "e6"}


@pytest.mark.parametrize(
    "stored",
    [
        {},
        {ZONE_HEAD_TYPE: "local"},
        {ZONE_HEAD_TYPE: HEAD_TYPE_CLOUD, "drive_offset": 3.0},
        {ZONE_HEAD_TYPE: HEAD_TYPE_GENERIC, "drive_offset": 2.5},
    ],
    ids=["none", "local", "cloud_with_offset", "generic_with_offset"],
)
async def test_c2_esphome_save_hides_head_type_and_preserves_stored_value(
    hass: HomeAssistant, stored: dict[str, Any],
) -> None:
    """C2: an ESPHome room page hides Head type, and saving from it keeps any stored
    head_type and cloud settings untouched."""
    from tests.cloud_heads import ESPHOME, register, setup_rooms
    from tests.test_drive import MockHead

    heads = [MockHead("a"), MockHead("b")]
    await register(hass, {ESPHOME: heads})
    entry = await setup_rooms(hass, [(heads[0], stored), (heads[1], {})])
    before = [dict(zone) for zone in entry.data[CONF_ZONES]]

    result = await open_options_page(hass, entry, "room_1")
    assert "head_type" not in fields(result)
    saved = await submit(hass.config_entries.options, result, prefilled(result))
    assert saved["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.data[CONF_ZONES] == before


async def test_c2_single_head_rule_neither_trips_nor_bypasses_when_head_type_hidden(
    hass: HomeAssistant,
) -> None:
    """C2: on a 1-head entry whose head is on ESPHome (Head type hidden), a save with stored
    head_type=generic succeeds and keeps it, while a save with stored local/absent still trips
    single_head_needs_generic."""
    from tests.cloud_heads import ESPHOME

    registry = er.async_get(hass)
    head_id = registry.async_get_or_create(
        "climate", ESPHOME, "single_esphome_c2", suggested_object_id="single_c2",
    ).entity_id
    hass.states.async_set(
        head_id, "heat",
        {
            "hvac_modes": ["off", "heat", "cool"],
            "supported_features": int(ClimateEntityFeature.TARGET_TEMPERATURE),
        },
    )
    hass.states.async_set("sensor.single_c2_temp", "70", {"unit_of_measurement": "°F"})

    # Stored generic: save succeeds and keeps head_type=generic.
    generic_entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_ZONES: [
                {
                    ZONE_NAME: "Solo",
                    ZONE_CLIMATE: head_id,
                    ZONE_SENSOR: "sensor.single_c2_temp",
                    ZONE_HEAD_TYPE: HEAD_TYPE_GENERIC,
                }
            ]
        },
        title="Single generic on ESPHome",
        version=2,
    )
    generic_entry.add_to_hass(hass)
    page = await open_options_page(hass, generic_entry, "room_1")
    assert "head_type" not in fields(page)
    saved = await submit(hass.config_entries.options, page, prefilled(page))
    assert saved["type"] is FlowResultType.CREATE_ENTRY
    assert generic_entry.data[CONF_ZONES][0][ZONE_HEAD_TYPE] == HEAD_TYPE_GENERIC

    # Stored local/absent on 1-head entry: save must NOT bypass single_head_needs_generic.
    local_entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_ZONES: [
                {
                    ZONE_NAME: "Solo Local",
                    ZONE_CLIMATE: head_id,
                    ZONE_SENSOR: "sensor.single_c2_temp",
                }
            ]
        },
        title="Single local on ESPHome",
        version=2,
    )
    local_entry.add_to_hass(hass)
    page = await open_options_page(hass, local_entry, "room_1")
    assert "head_type" not in fields(page)
    refused = await submit(hass.config_entries.options, page, prefilled(page))
    assert refused["type"] is FlowResultType.FORM
    assert refused["errors"] == {"base": "single_head_needs_generic"}


def test_approved_copy_l3_c7_c11_and_setup_configure_parity() -> None:
    """L3, C7, C11 wording matches the approved copy in strings.json and en.json,
    and setup/Configure shared pages stay identical."""
    root = Path("custom_components/mxz_coordinator")
    raw_strings = (root / "strings.json").read_bytes()
    raw_en = (root / "translations/en.json").read_bytes()
    assert raw_strings == raw_en
    data = json.loads(raw_strings)

    # L3: Fan and idle pointer (both setup and Configure copies).
    expected_idle = (
        "Fan only keeps air moving. Off stops the fan and closes the vanes. "
        "Dry the coil (fan only), then off runs the fan for a while after cooling, "
        "or after the head's own Dry mode, then turns off, which helps prevent a musty smell. "
        "One room can leave its head on instead (beta, for an ESPHome head with one setpoint): "
        "Configure → Rooms → the room → When this room reaches target."
    )
    assert data["config"]["step"]["fan_idle"]["data_description"]["idle_action"] == expected_idle
    assert data["options"]["step"]["fan_idle"]["data_description"]["idle_action"] == expected_idle

    # C7: Away/eco subtitle and help (both setup and Configure copies).
    expected_subtitle = "Limits while Eco idle is on, and the heads' setpoint range"
    expected_heat = (
        "With Eco idle on, or during an Eco standby hold, heating starts below this temperature."
    )
    expected_cool = (
        "With Eco idle on, or during an Eco standby hold, cooling starts above this temperature."
    )
    assert data["config"]["step"]["tuning"]["menu_option_descriptions"]["limits"] == expected_subtitle
    assert data["options"]["step"]["init"]["menu_option_descriptions"]["limits"] == expected_subtitle
    for section_key in ("config", "options"):
        desc = data[section_key]["step"]["limits"]["data_description"]
        assert desc["eco_heat_min"] == expected_heat
        assert desc["eco_cool_max"] == expected_cool
        assert desc["eco_drift"] == (
            "How far back inside the Away limits a room gets before its head turns off. "
            "Leave blank to use each room's usual drift for heating and cooling. "
            "Set a value to use it for both in every room. Each run stops by the midpoint between the limits."
        )

    # C11: notify_service description (both setup and Reconfigure copies).
    expected_notify = (
        "A notify service, such as notify.mobile_app_phone, for MXZ's notices. "
        "With none set, freeze floor and overheat ceiling notices go to Home Assistant's notifications."
    )
    assert data["config"]["step"]["user"]["data_description"]["notify_service"] == expected_notify
    assert data["config"]["step"]["reconfigure"]["data_description"]["notify_service"] == expected_notify


async def test_leave_alone_stays_offered_when_loaded_head_goes_unavailable(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """L6 repro: an eligible ESPHome head that reported hvac_action since MXZ started
    still offers Leave the head on at target while temporarily unavailable."""
    home = await _left_on_house(hass, freezer, rooms=({}, {}))
    entry = home.entry
    head_id = home.heads[0].entity_id
    initial = hass.states.get(head_id)
    assert initial is not None and initial.attributes.get("hvac_action") is not None

    home.heads[0]._attr_available = False
    home.heads[0].async_write_ha_state()
    await hass.async_block_till_done()

    offline = hass.states.get(head_id)
    assert offline is not None and offline.state == "unavailable"
    assert offline.attributes.get("hvac_action") is None

    result = await open_options_page(hass, entry, "room_1")
    assert "leave_alone" in fields(result)

    saved = await submit(
        hass.config_entries.options, result, {**prefilled(result), "leave_alone": True},
    )
    assert saved["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.data[CONF_ZONES][0]["leave_alone"] is True


async def test_leave_alone_stays_offered_when_loaded_head_drops_hvac_action(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """L6 repro: a loaded ESPHome head that already reported hvac_action since MXZ started
    still offers Leave the head on at target if a later state update omits hvac_action."""
    home = await _left_on_house(hass, freezer, rooms=({}, {}))
    entry = home.entry
    head_id = home.heads[0].entity_id
    assert hass.states.get(head_id).attributes.get("hvac_action") is not None

    home.heads[0].reports_action = False
    home.heads[0].async_write_ha_state()
    await hass.async_block_till_done()
    assert hass.states.get(head_id).attributes.get("hvac_action") is None

    result = await open_options_page(hass, entry, "room_1")
    assert "leave_alone" in fields(result)


@pytest.mark.parametrize("kind", ["never_reported_offline", "not_esphome", "range"])
async def test_leave_alone_remains_hidden_for_ineligible_loaded_heads(
    hass: HomeAssistant, freezer: Any, kind: str,
) -> None:
    """L6 companion: a loaded head that never reported hvac_action (even after going
    unavailable), is not ESPHome, or uses a low/high setpoint still hides leave_alone."""
    from tests.cloud_heads import ESPHOME
    from tests.left_on import LeftOnHead
    from tests.test_drive import MockHead

    heads: list[Any] = [LeftOnHead("a"), LeftOnHead("b")]
    platforms = (ESPHOME, ESPHOME)
    if kind == "never_reported_offline":
        heads[0].reports_action = False
    elif kind == "not_esphome":
        platforms = ("invented_house", ESPHOME)
    else:
        heads = [MockHead("a"), LeftOnHead("b")]

    home = await _left_on_house(hass, freezer, rooms=({}, {}), heads=heads, platforms=platforms)
    if kind == "never_reported_offline":
        heads[0]._attr_available = False
        heads[0].async_write_ha_state()
        await hass.async_block_till_done()
    assert "leave_alone" not in fields(await open_options_page(hass, home.entry, "room_1"))


async def test_leave_alone_unloaded_entry_falls_back_to_live_state(
    hass: HomeAssistant,
) -> None:
    """L6 companion: when the config entry is not loaded, room-page eligibility falls back
    to checking the head's current state (platform, single setpoint, live hvac_action)."""
    from tests.cloud_heads import ESPHOME

    registry = er.async_get(hass)
    esphome_head = registry.async_get_or_create(
        "climate", ESPHOME, "unloaded_esphome_head", suggested_object_id="unloaded_a",
    ).entity_id
    other_head = registry.async_get_or_create(
        "climate", "invented_house", "unloaded_other_head", suggested_object_id="unloaded_b",
    ).entity_id
    hass.states.async_set(
        esphome_head, "heat",
        {
            "hvac_modes": ["off", "heat", "cool"],
            "supported_features": int(ClimateEntityFeature.TARGET_TEMPERATURE),
            "hvac_action": "idle",
        },
    )
    hass.states.async_set(
        other_head, "heat",
        {
            "hvac_modes": ["off", "heat", "cool"],
            "supported_features": int(ClimateEntityFeature.TARGET_TEMPERATURE),
            "hvac_action": "idle",
        },
    )
    unloaded = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_ZONES: _zones(esphome_head, other_head)},
        title="Unloaded MXZ",
        version=2,
    )
    unloaded.add_to_hass(hass)
    assert getattr(unloaded, "runtime_data", None) is None

    assert "leave_alone" in fields(await open_options_page(hass, unloaded, "room_1"))
    assert "leave_alone" not in fields(await open_options_page(hass, unloaded, "room_2"))

    # Unloaded entry with head offline (hvac_action absent) falls back to live check -> hidden.
    hass.states.async_set(
        esphome_head, "unavailable",
        {
            "hvac_modes": ["off", "heat", "cool"],
            "supported_features": int(ClimateEntityFeature.TARGET_TEMPERATURE),
        },
    )
    assert "leave_alone" not in fields(await open_options_page(hass, unloaded, "room_1"))

    # Unloaded entry with range head -> hidden.
    hass.states.async_set(
        esphome_head, "heat",
        {
            "hvac_modes": ["off", "heat", "cool"],
            "supported_features": int(ClimateEntityFeature.TARGET_TEMPERATURE_RANGE),
            "hvac_action": "idle",
        },
    )
    assert "leave_alone" not in fields(await open_options_page(hass, unloaded, "room_1"))


async def test_leave_alone_unsupported_error_agrees_with_returned_form_after_head_changes(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """L5 repro: if the head stops qualifying between opening the room page and submitting,
    the error text and the returned form must agree."""
    from homeassistant.helpers.translation import async_get_translations

    home = await _left_on_house(hass, freezer, rooms=({}, {}))
    entry = home.entry
    result = await open_options_page(hass, entry, "room_1")
    assert "leave_alone" in fields(result)

    # Head switches to low/high range setpoint before submit.
    head_id = home.heads[0].entity_id
    current = hass.states.get(head_id)
    assert current is not None
    hass.states.async_set(
        head_id, current.state,
        {
            **current.attributes,
            "supported_features": int(ClimateEntityFeature.TARGET_TEMPERATURE_RANGE),
        },
    )
    await hass.async_block_till_done()

    returned = await submit(
        hass.config_entries.options, result, {**prefilled(result), "leave_alone": True},
    )
    assert returned["type"] is FlowResultType.FORM
    assert returned["errors"] == {"base": "leave_alone_unsupported"}

    translations = await async_get_translations(hass, "en", "options", [DOMAIN])
    error_text = translations[f"component.{DOMAIN}.options.error.leave_alone_unsupported"]
    # The returned form hides the toggle, so the error must not name it: it is the approved
    # L5 sentence, which states the requirement and asks for no action on the page.
    assert "leave_alone" not in fields(returned)
    assert error_text == L5_ERROR


async def test_leave_alone_unsupported_error_agrees_with_returned_form_on_raw_save(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """L5 repro: a raw save turning leave_alone on for an ineligible head returns an error
    that agrees with the returned form (which hides leave_alone)."""
    from homeassistant.helpers.translation import async_get_translations

    from tests.cloud_heads import ESPHOME
    from tests.left_on import LeftOnHead
    from tests.test_drive import MockHead

    home = await _left_on_house(
        hass, freezer, rooms=({}, {}),
        heads=[MockHead("a"), LeftOnHead("b")],
        platforms=(ESPHOME, ESPHOME),
    )
    flow = MXZOptionsFlow()
    flow.hass = hass
    flow.handler = home.entry.entry_id
    flow._room_head = home.heads[0].entity_id

    returned = await flow.async_step_room({"leave_alone": True})
    assert returned["type"] is FlowResultType.FORM
    assert returned["errors"] == {"base": "leave_alone_unsupported"}

    translations = await async_get_translations(hass, "en", "options", [DOMAIN])
    error_text = translations[f"component.{DOMAIN}.options.error.leave_alone_unsupported"]
    # The returned form hides the toggle, so the error must not name it: it is the approved
    # L5 sentence, which states the requirement and asks for no action on the page.
    assert "leave_alone" not in fields(returned)
    assert error_text == L5_ERROR
