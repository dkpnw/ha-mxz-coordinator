"""Tests for the native single-target room thermostats (climate platform).

The climate entities are facades: they READ the coordinator's plan/targets and
WRITE by driving the integration's own number/switch entities. They must never
write the real heads directly (only the coordinator does, via recompute).

Requires a Home Assistant test plugin (tests/ha_test.py).
"""

from __future__ import annotations

from typing import Any, ClassVar

import pytest
from homeassistant.components.climate import (
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.const import (
    ATTR_UNIT_OF_MEASUREMENT,
    EVENT_CALL_SERVICE,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant, State, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from custom_components.mxz_coordinator.const import (
    CONF_FAN_BOOST_ENABLE,
    CONF_PRIMARY_CLIMATE,
    CONF_PRIMARY_SENSOR,
    CONF_PRIMARY_STAGE,
    CONF_PRIMARY_VANE_VERTICAL,
    CONF_SECONDARY_CLIMATE,
    CONF_SECONDARY_SENSOR,
    DOMAIN,
)
from tests.dwell import expire_dwell
from tests.ha_test import (
    MockConfigEntry,
    MockModule,
    MockPlatform,
    async_mock_service,
    mock_integration,
    mock_platform,
    mock_restore_cache,
)
from tests.head_entity import HeadEntity, report_action

SENSOR_A = "sensor.room_a_temp"
SENSOR_B = "sensor.room_b_temp"
STAGE_A = "sensor.room_a_stage"


class MockHead(HeadEntity):
    """A minimal dual-setpoint head that records what it's told."""

    _attr_should_poll = False
    _attr_has_entity_name = False
    _attr_native_temperature_unit = UnitOfTemperature.FAHRENHEIT
    _attr_hvac_modes: ClassVar[list[HVACMode]] = [HVACMode.OFF, HVACMode.COOL, HVACMode.HEAT, HVACMode.FAN_ONLY]
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
        | ClimateEntityFeature.FAN_MODE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )
    _attr_fan_modes: ClassVar[list[str]] = ["auto", "low", "high"]
    _enable_turn_on_off_backwards_compatibility = False

    def __init__(
        self,
        suffix: str,
        fan_modes: list[str] | None = None,
        fan_feature: bool = True,
    ) -> None:
        self._attr_unique_id = f"mock_head_{suffix}"
        self._attr_name = f"Mock Head {suffix}"
        if fan_modes is not None:
            self._attr_fan_modes = fan_modes
        if not fan_feature:
            self._attr_supported_features &= ~ClimateEntityFeature.FAN_MODE
            self._attr_fan_modes = None
        self._attr_hvac_mode = HVACMode.OFF
        self._attr_fan_mode = self._attr_fan_modes[0] if self._attr_fan_modes else None
        self._attr_native_target_temperature_low = None
        self._attr_native_target_temperature_high = None

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        self._attr_hvac_mode = hvac_mode
        self.async_write_ha_state()

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        self._attr_fan_mode = fan_mode
        self.async_write_ha_state()

    async def async_set_temperature(self, **kwargs: Any) -> None:
        if (mode := kwargs.get("hvac_mode")) is not None:
            self._attr_hvac_mode = mode
        if (low := kwargs.get("target_temp_low")) is not None:
            self._attr_native_target_temperature_low = low
        if (high := kwargs.get("target_temp_high")) is not None:
            self._attr_native_target_temperature_high = high
        self.async_write_ha_state()


async def _setup_mock_heads(
    hass: HomeAssistant,
    fan_modes: list[str] | None = None,
    fan_feature: bool = True,
) -> tuple[str, str]:
    """Register two mock climate heads and return their entity_ids."""
    heads = [MockHead("a", fan_modes, fan_feature), MockHead("b", fan_modes, fan_feature)]

    async def _async_setup_platform(
        hass, config, async_add_entities, discovery_info=None
    ):
        async_add_entities(heads)

    mock_integration(hass, MockModule("test"))
    mock_platform(
        hass, "test.climate", MockPlatform(async_setup_platform=_async_setup_platform)
    )
    assert await async_setup_component(
        hass, "climate", {"climate": {"platform": "test"}}
    )
    await hass.async_block_till_done()
    return heads[0].entity_id, heads[1].entity_id


def _eid(hass: HomeAssistant, entry: MockConfigEntry, suffix: str) -> str:
    """Resolve an mxz entity_id by its unique_id suffix."""
    reg = er.async_get(hass)
    for ent in reg.entities.values():
        if ent.config_entry_id == entry.entry_id and ent.unique_id.endswith(suffix):
            return ent.entity_id
    raise AssertionError(f"no mxz entity ending in {suffix}")


def _has_eid(hass: HomeAssistant, entry: MockConfigEntry, suffix: str) -> bool:
    """Whether this entry registered an entity with the unique-id suffix."""
    return any(
        ent.config_entry_id == entry.entry_id and ent.unique_id.endswith(suffix)
        for ent in er.async_get(hass).entities.values()
    )


async def _set_temp(hass: HomeAssistant, entity_id: str, value: float) -> None:
    hass.states.async_set(
        entity_id,
        str(value),
        {ATTR_UNIT_OF_MEASUREMENT: hass.config.units.temperature_unit},
    )
    await hass.async_block_till_done()


async def _recompute(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Force a deterministic compute+apply (production path is debounced)."""
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()


async def _setup(
    hass: HomeAssistant,
    *,
    fan_modes: list[str] | None = None,
    fan_feature: bool = True,
    **extra_data: Any,
) -> tuple[MockConfigEntry, str, str]:
    """Stand up the heads, sensors, and an mxz config entry."""
    hass.config.units = US_CUSTOMARY_SYSTEM  # keep setpoints in °F
    head_a, head_b = await _setup_mock_heads(hass, fan_modes, fan_feature)
    await _set_temp(hass, SENSOR_A, 70)
    await _set_temp(hass, SENSOR_B, 70)

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="MXZ Coordinator",
        data={
            CONF_PRIMARY_CLIMATE: head_a,
            CONF_SECONDARY_CLIMATE: head_b,
            CONF_PRIMARY_SENSOR: SENSOR_A,
            CONF_SECONDARY_SENSOR: SENSOR_B,
            **extra_data,
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry, head_a, head_b


async def _enable(
    hass: HomeAssistant, entry: MockConfigEntry, *suffixes: str
) -> None:
    for suffix in suffixes:
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": _eid(hass, entry, suffix)}, blocking=True
        )
    await hass.async_block_till_done()


async def test_thermostats_created(hass: HomeAssistant) -> None:
    """Two single-target thermostats exist with HomeKit-clean feature flags."""
    entry, _, _ = await _setup(hass)

    for suffix in ("_primary_thermostat", "_secondary_thermostat"):
        state = hass.states.get(_eid(hass, entry, suffix))
        assert state is not None
        assert set(state.attributes["hvac_modes"]) == {"off", "heat_cool"}
        feats = state.attributes["supported_features"]
        assert feats & ClimateEntityFeature.TARGET_TEMPERATURE
        assert feats & ClimateEntityFeature.TURN_ON
        assert feats & ClimateEntityFeature.TURN_OFF
        # The HomeKit single-tile guarantee: never a dual-threshold range.
        assert not (feats & ClimateEntityFeature.TARGET_TEMPERATURE_RANGE)
        # No vane configured -> no swing.
        assert not (feats & ClimateEntityFeature.SWING_MODE)


async def test_band_clamp_and_fan(hass: HomeAssistant) -> None:
    """The tile bounds to the firmware band and passes fan through to the head."""
    entry, head_a, _ = await _setup(hass)
    prim = _eid(hass, entry, "_primary_thermostat")
    st = hass.states.get(prim)

    # Setpoint slider clamps to the firmware operating band (defaults 59..88),
    # not the old 55..85.
    assert st.attributes["min_temp"] == 59
    assert st.attributes["max_temp"] == 88
    # And the underlying number entity matches, so the tile can set the full range.
    num = hass.states.get(_eid(hass, entry, "_primary_target"))
    assert num.attributes["min"] == 59
    assert num.attributes["max"] == 88

    # Fan is exposed and mirrors the head.
    assert st.attributes["supported_features"] & ClimateEntityFeature.FAN_MODE
    assert st.attributes["fan_modes"] == ["auto", "low", "high"]
    assert st.attributes["fan_mode"] == "auto"
    assert _has_eid(hass, entry, "_primary_fan_auto")

    # Setting the fan drives the head directly (coordinator owns mode, not fan).
    await hass.services.async_call(
        "climate", "set_fan_mode", {"entity_id": prim, "fan_mode": "high"},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert hass.states.get(head_a).attributes["fan_mode"] == "high"
    assert hass.states.get(prim).attributes["fan_mode"] == "high"


async def test_facade_omits_fan_controls_when_head_has_no_fan_feature(
    hass: HomeAssistant,
) -> None:
    """No underlying FAN_MODE means no facade feature, options, state, or handback."""
    entry, _, _ = await _setup(hass, fan_feature=False)
    prim = hass.states.get(_eid(hass, entry, "_primary_thermostat"))

    assert not (prim.attributes["supported_features"] & ClimateEntityFeature.FAN_MODE)
    assert "fan_modes" not in prim.attributes
    assert "fan_mode" not in prim.attributes
    assert _has_eid(hass, entry, "_primary_fan_auto")
    assert hass.states.get(_eid(hass, entry, "_primary_fan_auto")).state == (
        "unavailable"
    )


async def test_facade_preserves_vendor_fan_options_without_assuming_spelling(
    hass: HomeAssistant,
) -> None:
    """Manual fan control remains exact even without MXZ's auto/ladder tokens."""
    vendor_modes = ["Automatic", "Level 1"]
    entry, head_a, _ = await _setup(hass, fan_modes=vendor_modes)
    prim_id = _eid(hass, entry, "_primary_thermostat")
    prim = hass.states.get(prim_id)

    assert prim.attributes["supported_features"] & ClimateEntityFeature.FAN_MODE
    assert prim.attributes["fan_modes"] == vendor_modes
    assert prim.attributes["fan_mode"] == "Automatic"
    assert _has_eid(hass, entry, "_primary_fan_auto")
    assert hass.states.get(_eid(hass, entry, "_primary_fan_auto")).state == (
        "unavailable"
    )

    await hass.services.async_call(
        "climate",
        "set_fan_mode",
        {"entity_id": prim_id, "fan_mode": "Level 1"},
        blocking=True,
    )
    assert hass.states.get(head_a).attributes["fan_mode"] == "Level 1"


async def test_absent_ladder_token_is_never_commanded(
    hass: HomeAssistant,
) -> None:
    """Exact auto supports handback, but boost skips fan rungs the head lacks."""
    calls: list[dict[str, Any]] = []
    hass.bus.async_listen(
        EVENT_CALL_SERVICE, callback(lambda event: calls.append(dict(event.data)))
    )
    entry, head_a, _ = await _setup(hass, fan_modes=["auto", "Level 1"])
    assert _has_eid(hass, entry, "_primary_fan_auto")
    await _enable(
        hass,
        entry,
        "_primary_enable",
        "_secondary_enable",
        "_coordinator_enable",
    )
    await _set_temp(hass, SENSOR_A, 75)
    await _recompute(hass, entry)

    assert hass.states.get(head_a).state == "cool"
    assert hass.states.get(head_a).attributes["fan_mode"] == "auto"
    assert not any(
        call["domain"] == "climate"
        and call["service"] == "set_fan_mode"
        and call["service_data"].get("entity_id") == head_a
        for call in calls
    )


async def test_fan_auto_capability_loss_and_regain_keeps_registry_identity(
    hass: HomeAssistant,
) -> None:
    """The handback entity stays registered while live availability follows its head."""
    entry, head_a, _ = await _setup(hass)
    fan_auto = _eid(hass, entry, "_primary_fan_auto")
    registry = er.async_get(hass)
    registry_id = registry.async_get(fan_auto).id
    original = hass.states.get(head_a)

    without_fan = dict(original.attributes)
    without_fan["supported_features"] &= ~int(ClimateEntityFeature.FAN_MODE)
    without_fan.pop("fan_modes", None)
    without_fan.pop("fan_mode", None)
    hass.states.async_set(head_a, original.state, without_fan)
    await hass.async_block_till_done()

    assert registry.async_get(fan_auto).id == registry_id
    assert hass.states.get(fan_auto).state == "unavailable"

    hass.states.async_set(head_a, original.state, dict(original.attributes))
    await hass.async_block_till_done()

    assert registry.async_get(fan_auto).id == registry_id
    assert hass.states.get(fan_auto).state == "on"


@pytest.mark.parametrize(
    ("restored_fan_auto", "expected_on", "expected_hold"),
    [("off", False, True), ("on", True, False)],
)
async def test_late_head_restart_restores_fan_hold_without_extra_boost(
    hass: HomeAssistant,
    restored_fan_auto: str,
    expected_on: bool,
    expected_hold: bool,
) -> None:
    """A late head keeps entity identity and consumes held/unheld restore truth."""
    entry, head_a, _ = await _setup(
        hass, **{CONF_FAN_BOOST_ENABLE: True}
    )
    await _set_temp(hass, SENSOR_A, 75)
    fan_auto = _eid(hass, entry, "_primary_fan_auto")
    enable_ids = [
        _eid(hass, entry, suffix)
        for suffix in (
            "_primary_enable",
            "_secondary_enable",
            "_coordinator_enable",
        )
    ]
    registry = er.async_get(hass)
    registry_id = registry.async_get(fan_auto).id
    head = hass.data["entity_components"]["climate"].get_entity(head_a)

    assert await hass.config_entries.async_unload(entry.entry_id)
    hass.states.async_remove(head_a)
    mock_restore_cache(
        hass,
        [
            State(fan_auto, restored_fan_auto),
            *(State(entity_id, "on") for entity_id in enable_ids),
        ],
    )

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert registry.async_get(fan_auto).id == registry_id
    assert hass.states.get(fan_auto).state == "unavailable"

    calls: list[dict[str, Any]] = []
    hass.bus.async_listen(
        EVENT_CALL_SERVICE, callback(lambda event: calls.append(dict(event.data)))
    )
    head._attr_hvac_mode = HVACMode.COOL
    head._attr_fan_mode = "high"
    head._attr_native_target_temperature_low = 68
    head._attr_native_target_temperature_high = 70
    head.async_write_ha_state()
    await hass.async_block_till_done()

    assert registry.async_get(fan_auto).id == registry_id
    assert (hass.states.get(fan_auto).state == "on") is expected_on
    plan = hass.states.get(_eid(hass, entry, "_plan"))
    assert plan.attributes["zones"][0]["fan_hold"] is expected_hold
    assert hass.states.get(head_a).attributes["fan_mode"] == "high"
    assert not any(
        call["domain"] == "climate"
        and call["service"] == "set_fan_mode"
        and call["service_data"].get("entity_id") == head_a
        for call in calls
    )


async def _restart_without_fan_boost(
    hass: HomeAssistant, restored_fan_auto: str,
) -> tuple[MockConfigEntry, str, str]:
    """Restore a live, non-auto head while disabled boost leaves truth pending."""
    entry, head_a, _ = await _setup(hass, **{CONF_FAN_BOOST_ENABLE: False})
    fan_auto = _eid(hass, entry, "_primary_fan_auto")
    await hass.services.async_call(
        "climate", "set_fan_mode", {"entity_id": head_a, "fan_mode": "high"},
        blocking=True,
    )
    enable_ids = [
        _eid(hass, entry, suffix)
        for suffix in ("_primary_enable", "_secondary_enable", "_coordinator_enable")
    ]
    assert await hass.config_entries.async_unload(entry.entry_id)
    mock_restore_cache(
        hass,
        [State(fan_auto, restored_fan_auto), *(State(eid, "on") for eid in enable_ids)],
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.fan_boost_enable is False
    assert entry.runtime_data.fan._restore[head_a] is (restored_fan_auto == "off")
    return entry, head_a, fan_auto


@pytest.mark.parametrize("restored_fan_auto", ["off", "on"])
async def test_restored_fan_auto_display_with_boost_disabled(
    hass: HomeAssistant, restored_fan_auto: str,
) -> None:
    """The rendered switch retains held/unheld truth through disabled-boost refreshes."""
    entry, head_a, fan_auto = await _restart_without_fan_boost(hass, restored_fan_auto)
    assert hass.states.get(fan_auto).state == restored_fan_auto
    calls = async_mock_service(hass, "climate", "set_fan_mode")

    await _set_temp(hass, SENSOR_A, 75)
    await _recompute(hass, entry)

    assert hass.states.get(head_a).state == "cool"  # control: the coordinator runs
    assert hass.states.get(fan_auto).state == restored_fan_auto, (
        "pending restore must determine the rendered Fan auto state"
    )
    assert hass.states.get(head_a).attributes["fan_mode"] == "high"
    assert calls == []


async def test_live_fan_auto_handback_with_boost_disabled(hass: HomeAssistant) -> None:
    """A reachable switch.turn_on overrides a pending held restore and stays ON."""
    entry, head_a, fan_auto = await _restart_without_fan_boost(hass, "off")
    assert hass.states.get(fan_auto).state == "off"  # available, so HA dispatches ON
    calls = async_mock_service(hass, "climate", "set_fan_mode")

    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": fan_auto}, blocking=True,
    )
    await hass.async_block_till_done()
    assert hass.states.get(fan_auto).state == "on", (
        "live Fan auto handback must supersede the pending held restore"
    )
    await _set_temp(hass, SENSOR_A, 75)
    await _recompute(hass, entry)
    assert hass.states.get(fan_auto).state == "on"
    assert hass.states.get(head_a).state == "cool"
    assert hass.states.get(head_a).attributes["fan_mode"] == "high"
    assert calls == []


async def test_set_temperature_propagates(hass: HomeAssistant) -> None:
    """Setting the tile temperature drives the number entity and reaches the head."""
    entry, head_a, _ = await _setup(hass)
    await _enable(hass, entry, "_primary_enable", "_secondary_enable", "_coordinator_enable")
    await _set_temp(hass, SENSOR_A, 75)  # primary hot -> will want cool
    await _set_temp(hass, SENSOR_B, 70)

    prim = _eid(hass, entry, "_primary_thermostat")
    await hass.services.async_call(
        "climate", "set_temperature", {"entity_id": prim, "temperature": 72},
        blocking=True,
    )
    await hass.async_block_till_done()

    # The number entity (single source of truth) and coordinator both updated.
    assert float(hass.states.get(_eid(hass, entry, "_primary_target")).state) == 72.0
    assert entry.runtime_data.zones[0].target == 72

    # And a recompute reaches the head with the computed cool band (high=target).
    await _recompute(hass, entry)
    a = hass.states.get(head_a)
    assert a.state == "cool"
    assert a.attributes["target_temp_high"] == 72
    assert a.attributes["target_temp_low"] == 70


async def test_set_temperature_with_hvac_mode_turns_room_on(hass: HomeAssistant) -> None:
    """set_temperature carrying hvac_mode must apply the mode too (#17).

    HA's climate.set_temperature service passes hvac_mode straight through in
    kwargs, and a script that sends `hvac_mode: heat_cool` + a temperature to a
    room that is OFF expects the room to come on. The tile used to read only
    `temperature` and silently drop the mode, so the room stayed off.
    """
    entry, head_a, _ = await _setup(hass)
    # Secondary + kill-switch on; the PRIMARY room stays off (the repro).
    await _enable(hass, entry, "_secondary_enable", "_coordinator_enable")
    await _set_temp(hass, SENSOR_A, 75)  # primary hot -> will want cool once on
    await _set_temp(hass, SENSOR_B, 70)

    prim = _eid(hass, entry, "_primary_thermostat")
    assert hass.states.get(prim).state == "off"

    await hass.services.async_call(
        "climate", "set_temperature",
        {"entity_id": prim, "hvac_mode": "heat_cool", "temperature": 72},
        blocking=True,
    )
    await hass.async_block_till_done()

    # The mode landed on the room's enable switch (the facade's only write path)
    # and the setpoint landed on the number entity.
    assert hass.states.get(_eid(hass, entry, "_primary_enable")).state == "on"
    assert entry.runtime_data.zones[0].enable is True
    assert float(hass.states.get(_eid(hass, entry, "_primary_target")).state) == 72.0
    assert entry.runtime_data.zones[0].target == 72

    # Both halves reach the head on the next recompute, and the tile now reads
    # heat_cool (like every other facade write, it re-renders on that refresh).
    await _recompute(hass, entry)
    assert hass.states.get(prim).state == "heat_cool"
    a = hass.states.get(head_a)
    assert a.state == "cool"
    assert a.attributes["target_temp_high"] == 72

    # The other direction: hvac_mode off in the same call turns the room off.
    await hass.services.async_call(
        "climate", "set_temperature",
        {"entity_id": prim, "hvac_mode": "off", "temperature": 71},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert hass.states.get(_eid(hass, entry, "_primary_enable")).state == "off"
    assert entry.runtime_data.zones[0].enable is False
    assert float(hass.states.get(_eid(hass, entry, "_primary_target")).state) == 71.0
    await _recompute(hass, entry)
    assert hass.states.get(prim).state == "off"
    assert hass.states.get(head_a).state == "off"  # disabled room -> head off


async def test_turn_off_disables_room(hass: HomeAssistant) -> None:
    """Turning the tile off flips the room enable switch and stops the head."""
    entry, head_a, _ = await _setup(hass)
    await _enable(hass, entry, "_primary_enable", "_secondary_enable", "_coordinator_enable")
    await _set_temp(hass, SENSOR_A, 75)
    await _recompute(hass, entry)
    assert hass.states.get(head_a).state == "cool"  # running before

    prim = _eid(hass, entry, "_primary_thermostat")
    await hass.services.async_call(
        "climate", "turn_off", {"entity_id": prim}, blocking=True
    )
    await hass.async_block_till_done()
    assert hass.states.get(_eid(hass, entry, "_primary_enable")).state == "off"
    assert entry.runtime_data.zones[0].enable is False

    await _recompute(hass, entry)
    assert hass.states.get(head_a).state == "off"  # disabled room -> head off

    # And back on.
    await hass.services.async_call(
        "climate", "turn_on", {"entity_id": prim}, blocking=True
    )
    await hass.async_block_till_done()
    assert hass.states.get(_eid(hass, entry, "_primary_enable")).state == "on"
    assert entry.runtime_data.zones[0].enable is True


async def test_hvac_mode_and_action(hass: HomeAssistant) -> None:
    """hvac_mode follows the enable. hvac_action is the head's own report while MXZ runs the
    room, and the plan's idle or off while it does not."""
    entry, head_a, _ = await _setup(hass)
    await _enable(hass, entry, "_primary_enable", "_secondary_enable", "_coordinator_enable")
    prim = _eid(hass, entry, "_primary_thermostat")

    # Hot room -> enabled (heat_cool) and its head told to cool. The head has not said what it
    # is doing, so the tile claims nothing; once it reports cooling, the tile shows it.
    await _set_temp(hass, SENSOR_A, 75)
    await _set_temp(hass, SENSOR_B, 70)
    await _recompute(hass, entry)
    st = hass.states.get(prim)
    assert (st.state, hass.states.get(head_a).state) == ("heat_cool", "cool")
    assert "hvac_action" not in st.attributes
    await report_action(hass, head_a, "cooling")
    assert hass.states.get(prim).attributes["hvac_action"] == "cooling"
    await report_action(hass, head_a, None)

    # Satisfied -> idle.
    await _set_temp(hass, SENSOR_A, 70)
    await _recompute(hass, entry)
    assert hass.states.get(prim).attributes["hvac_action"] == "idle"

    # Kill-switch off -> action off (heads no longer driven), still enabled.
    await hass.services.async_call(
        "switch", "turn_off",
        {"entity_id": _eid(hass, entry, "_coordinator_enable")}, blocking=True,
    )
    await _recompute(hass, entry)
    assert hass.states.get(prim).attributes["hvac_action"] == "off"
    assert hass.states.get(prim).state == "heat_cool"


async def test_hvac_action_idle_while_parked_on_opposite_mode(hass: HomeAssistant) -> None:
    """A room engaged on the side the shared compressor ISN'T running reads idle.

    Regression for: in a standoff the higher-priority zone's demand wins the
    shared mode (see logic.shared_mode), so the lower-priority zone can be
    engaged (its own call is real) while its head sits parked off. That room's
    tile must report idle, not heating/cooling, until the compressor actually
    serves it.
    """
    entry, head_a, _ = await _setup(hass)
    await _enable(hass, entry, "_primary_enable", "_secondary_enable", "_coordinator_enable")

    # Hysteresis arms at startup (#6): age the clock so this test's flip is allowed.
    expire_dwell(entry.runtime_data)

    # Primary (higher priority) wants heat; secondary wants cool -> standoff,
    # primary wins the shared mode.
    await _set_temp(hass, SENSOR_A, 60)
    await _set_temp(hass, SENSOR_B, 80)
    await _recompute(hass, entry)

    assert hass.states.get(_eid(hass, entry, "_plan")).state == "heat"
    # The served room shows heating once its head reports it, and nothing before that.
    assert "hvac_action" not in hass.states.get(_eid(hass, entry, "_primary_thermostat")).attributes
    await report_action(hass, head_a, "heating")
    assert hass.states.get(_eid(hass, entry, "_primary_thermostat")).attributes["hvac_action"] == "heating"
    sec = hass.states.get(_eid(hass, entry, "_secondary_thermostat"))
    assert sec.attributes["hvac_action"] == "idle"


async def test_facade_never_writes_head_directly(hass: HomeAssistant) -> None:
    """With the kill-switch OFF, a tile write must not touch the head."""
    entry, head_a, _ = await _setup(hass)
    # Room enabled but coordinator kill-switch OFF (the default).
    await _enable(hass, entry, "_primary_enable", "_secondary_enable")
    await _set_temp(hass, SENSOR_A, 80)  # would normally want cool

    prim = _eid(hass, entry, "_primary_thermostat")
    await hass.services.async_call(
        "climate", "set_temperature", {"entity_id": prim, "temperature": 70},
        blocking=True,
    )
    await _recompute(hass, entry)

    # Number updated, but the head stayed at its initial OFF (only the
    # coordinator writes heads, and it's gated by the kill-switch).
    assert float(hass.states.get(_eid(hass, entry, "_primary_target")).state) == 70.0
    assert hass.states.get(head_a).state == "off"


async def test_auto_flip_updates_thermostat(hass: HomeAssistant) -> None:
    """A coordinator mode flip is reflected on the tile (CoordinatorEntity sync), and the head's
    own report of heating shows there as it arrives, with no compute in between."""
    entry, head_a, _ = await _setup(hass)
    await _enable(hass, entry, "_primary_enable", "_secondary_enable", "_coordinator_enable")
    prim = _eid(hass, entry, "_primary_thermostat")

    # Hysteresis arms at startup now (#6): age the clock so this test's flip is allowed.
    expire_dwell(entry.runtime_data)
    # Cold primary -> wants heat.
    await _set_temp(hass, SENSOR_A, 60)
    await _set_temp(hass, SENSOR_B, 70)
    await _recompute(hass, entry)

    assert hass.states.get(_eid(hass, entry, "_plan")).state == "heat"
    assert "hvac_action" not in hass.states.get(prim).attributes  # asked to heat; no report yet
    await report_action(hass, head_a, "heating")
    assert hass.states.get(prim).attributes["hvac_action"] == "heating"


async def test_vane_passthrough(hass: HomeAssistant) -> None:
    """A configured vane select is mirrored as swing mode and written through."""
    vane = "select.bedroom_vane"
    hass.states.async_set(vane, "swing", {"options": ["auto", "1", "2", "swing"]})

    entry, _, _ = await _setup(hass, **{CONF_PRIMARY_VANE_VERTICAL: vane})
    prim = _eid(hass, entry, "_primary_thermostat")

    st = hass.states.get(prim)
    assert st.attributes["supported_features"] & ClimateEntityFeature.SWING_MODE
    assert st.attributes["swing_modes"] == ["auto", "1", "2", "swing"]
    assert st.attributes["swing_mode"] == "swing"

    calls = async_mock_service(hass, "select", "select_option")
    await hass.services.async_call(
        "climate", "set_swing_mode", {"entity_id": prim, "swing_mode": "auto"},
        blocking=True,
    )
    assert len(calls) == 1
    assert calls[0].data["entity_id"] == vane
    assert calls[0].data["option"] == "auto"

    # Secondary has no vane -> no swing feature.
    sec = hass.states.get(_eid(hass, entry, "_secondary_thermostat"))
    assert not (sec.attributes["supported_features"] & ClimateEntityFeature.SWING_MODE)


# --- Airflow (stage) sensor -> honest fan display under firmware `auto` -------

_FULL_LADDER = ["auto", "quiet", "low", "medium", "middle", "high"]


async def _set_stage(hass: HomeAssistant, value: str) -> None:
    hass.states.async_set(STAGE_A, value)
    await hass.async_block_till_done()


async def test_stage_maps_to_rung_under_firmware_auto(hass: HomeAssistant) -> None:
    """Head commanded `auto` + a stage sensor -> the tile shows real airflow."""
    entry, head_a, _ = await _setup(
        hass, fan_modes=_FULL_LADDER, **{CONF_PRIMARY_STAGE: STAGE_A}
    )
    prim = _eid(hass, entry, "_primary_thermostat")

    # Head reports the firmware `auto` token (its default) -> the frozen case.
    assert hass.states.get(head_a).attributes["fan_mode"] == "auto"

    # GENTLE -> low.
    await _set_stage(hass, "GENTLE")
    assert hass.states.get(prim).attributes["fan_mode"] == "low"

    # MODERATE -> middle. A stage change alone re-renders the tile (no recompute).
    await _set_stage(hass, "MODERATE")
    assert hass.states.get(prim).attributes["fan_mode"] == "middle"

    # Lowercase / whitespace from a non-ESPHome source still maps.
    await _set_stage(hass, "  high ")
    assert hass.states.get(prim).attributes["fan_mode"] == "high"


async def test_commanded_speed_ignores_stage(hass: HomeAssistant) -> None:
    """An explicit commanded speed (hold/boost) always shows, stage or not."""
    entry, head_a, _ = await _setup(
        hass, fan_modes=_FULL_LADDER, **{CONF_PRIMARY_STAGE: STAGE_A}
    )
    prim = _eid(hass, entry, "_primary_thermostat")
    await _set_stage(hass, "GENTLE")  # would map to "low" IF commanded auto

    # A manual hold at high: commanded != auto -> show the commanded token.
    await hass.services.async_call(
        "climate", "set_fan_mode", {"entity_id": prim, "fan_mode": "high"},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert hass.states.get(head_a).attributes["fan_mode"] == "high"
    assert hass.states.get(prim).attributes["fan_mode"] == "high"


async def test_stage_unavailable_or_unmapped_falls_through(hass: HomeAssistant) -> None:
    """No/blank/unmapped stage -> the head's real commanded token (today's behavior)."""
    entry, head_a, _ = await _setup(
        hass, fan_modes=_FULL_LADDER, **{CONF_PRIMARY_STAGE: STAGE_A}
    )
    prim = _eid(hass, entry, "_primary_thermostat")
    assert hass.states.get(head_a).attributes["fan_mode"] == "auto"

    # Unavailable stage.
    await _set_stage(hass, "unavailable")
    assert hass.states.get(prim).attributes["fan_mode"] == "auto"

    # Unknown/garbage value -> fall through.
    await _set_stage(hass, "TURBO_NONSENSE")
    assert hass.states.get(prim).attributes["fan_mode"] == "auto"


async def test_no_stage_sensor_is_plain_passthrough(hass: HomeAssistant) -> None:
    """With no stage sensor configured, fan_mode is the head's token, unchanged."""
    entry, head_a, _ = await _setup(hass, fan_modes=_FULL_LADDER)
    prim = _eid(hass, entry, "_primary_thermostat")
    # Even with a matching sensor floating around, no wiring -> ignore it.
    await _set_stage(hass, "GENTLE")
    assert hass.states.get(head_a).attributes["fan_mode"] == "auto"
    assert hass.states.get(prim).attributes["fan_mode"] == "auto"


async def test_selecting_displayed_rung_forwards_as_hold(hass: HomeAssistant) -> None:
    """Picking the mapped-displayed speed forwards it to the head as a real hold."""
    entry, head_a, _ = await _setup(
        hass, fan_modes=_FULL_LADDER, **{CONF_PRIMARY_STAGE: STAGE_A}
    )
    prim = _eid(hass, entry, "_primary_thermostat")
    await _set_stage(hass, "GENTLE")  # tile displays "low"
    assert hass.states.get(prim).attributes["fan_mode"] == "low"

    # Selecting "low" is set_fan_mode low on the head = a deliberate manual hold.
    await hass.services.async_call(
        "climate", "set_fan_mode", {"entity_id": prim, "fan_mode": "low"},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert hass.states.get(head_a).attributes["fan_mode"] == "low"
    # Now commanded == low (not auto), so the tile shows the commanded token even
    # though the stage sensor still reads GENTLE.
    assert hass.states.get(prim).attributes["fan_mode"] == "low"


# -- Leave the head on at target (Discussion #166, Ask 1): the tile shows the head's action ----

async def test_a_room_left_on_shows_its_heads_own_action(hass: HomeAssistant, freezer: Any) -> None:
    from tests.left_on import LEAVE, house

    home = await house(hass, freezer, rooms=(LEAVE, {}))
    await home.left_on("heat")
    assert home.tile() == HVACAction.IDLE
    # Its own thermostat starts inside MXZ's drift: the tile says so, with no compute.
    home.heads[0].run(True)
    await hass.async_block_till_done()
    assert home.tile() == HVACAction.HEATING
    home.heads[0].run(False)
    await hass.async_block_till_done()
    assert home.tile() == HVACAction.IDLE


async def test_a_parked_room_still_reads_idle_whatever_its_head_says(hass: HomeAssistant, freezer: Any) -> None:
    """The negative: a room without the option reads the plan, not the head."""
    from tests.left_on import house

    home = await house(hass, freezer, rooms=({}, {}))
    await home.left_on("heat")
    assert home.shows()[0] == "off"
    home.heads[0].person(mode="heat")  # a head on by itself, before MXZ answers it
    home.heads[0].run(True)
    await hass.async_block_till_done()
    assert home.tile() == HVACAction.IDLE
