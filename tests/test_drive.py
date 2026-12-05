"""End-to-end actuator test: enable the coordinator and watch it drive real
ClimateEntity heads (decide -> act). Uses a mock climate platform so the full
service path (climate.set_temperature / climate.set_hvac_mode) actually runs.

Requires a Home Assistant test plugin (tests/ha_test.py).
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, ClassVar

import pytest
from homeassistant.components.climate import (
    ClimateEntityFeature,
    HVACMode,
)
from homeassistant.const import (
    ATTR_UNIT_OF_MEASUREMENT,
    EVENT_CALL_SERVICE,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util.unit_system import (
    METRIC_SYSTEM,
    US_CUSTOMARY_SYSTEM,
)

from custom_components.mxz_coordinator.cloud import CloudHead
from custom_components.mxz_coordinator.const import (
    CONF_ENGAGE_DEADBAND,
    CONF_FAN_BOOST_ENABLE,
    CONF_FAN_BOOST_MAX,
    CONF_IDLE_ACTION,
    CONF_INHIBIT_ACTION,
    CONF_INHIBIT_ACTIVE_STATE,
    CONF_INHIBIT_ENTITY,
    CONF_MODE_HYSTERESIS,
    CONF_PRIMARY_CLIMATE,
    CONF_PRIMARY_SENSOR,
    CONF_SECONDARY_CLIMATE,
    CONF_SECONDARY_SENSOR,
    DOMAIN,
    FAN_LADDER,
    IDLE_ACTION_FAN_ONLY,
    INHIBIT_ACTION_ECO,
    INHIBIT_ACTION_FAN_ONLY,
    INHIBIT_ACTION_OFF,
)
from custom_components.mxz_coordinator.grid import Grid
from custom_components.mxz_coordinator.heads import CloudDriver
from tests.dwell import expire_dwell
from tests.ha_test import (
    MockConfigEntry,
    MockModule,
    MockPlatform,
    mock_integration,
    mock_platform,
)
from tests.head_entity import HeadEntity
from tests.peek import armed, debug_view
from tests.restart import stopped
from tests.restore_store import find_stored_state, set_stored_states
from tests.room_state_store import forget_saved_fan

SENSOR_A = "sensor.room_a_temp"
SENSOR_B = "sensor.room_b_temp"


class MockHead(HeadEntity):
    """A minimal dual-setpoint head that records what it's told."""

    _attr_should_poll = False
    _attr_has_entity_name = False
    _attr_native_temperature_unit = UnitOfTemperature.FAHRENHEIT
    _attr_hvac_modes: ClassVar[list[HVACMode]] = [HVACMode.OFF, HVACMode.COOL, HVACMode.HEAT, HVACMode.FAN_ONLY]
    # RAW/unsorted order, as reported by the real head (includes "middle" and "high").
    _attr_fan_modes: ClassVar[list[str]] = ["auto", "low", "medium", "middle", "high", "quiet"]
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
        | ClimateEntityFeature.FAN_MODE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )
    _enable_turn_on_off_backwards_compatibility = False

    def __init__(self, suffix: str) -> None:
        self._attr_unique_id = f"mock_head_{suffix}"
        self._attr_name = f"Mock Head {suffix}"
        self._attr_hvac_mode = HVACMode.OFF
        self._attr_native_target_temperature_low = None
        self._attr_native_target_temperature_high = None
        self._attr_fan_mode = "auto"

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


class MockHeadC(MockHead):
    """A metric head: reports/accepts °C (matches a Celsius HA system)."""

    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS


async def _setup_mock_heads(
    hass: HomeAssistant, *, cls: type[MockHead] = MockHead
) -> tuple[str, str]:
    """Register two mock climate heads and return their entity_ids.

    They register on the ``esphome`` platform, as the CN105 heads they model
    do, so MXZ sends them its ESPHome calls.
    """
    heads = [cls("a"), cls("b")]

    async def _async_setup_platform(
        hass, config, async_add_entities, discovery_info=None
    ):
        async_add_entities(heads)

    mock_integration(hass, MockModule("esphome"))
    mock_platform(
        hass, "esphome.climate", MockPlatform(async_setup_platform=_async_setup_platform)
    )
    assert await async_setup_component(
        hass, "climate", {"climate": {"platform": "esphome"}}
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


async def test_coordinator_drives_heads(hass: HomeAssistant) -> None:
    """Enable the coordinator and assert it actually commands the heads."""
    hass.config.units = US_CUSTOMARY_SYSTEM  # keep setpoints in °F

    head_a, head_b = await _setup_mock_heads(hass)
    await _set_temp(hass, SENSOR_A, 70)
    await _set_temp(hass, SENSOR_B, 70)

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="MXZ Coordinator",
        data={
            CONF_IDLE_ACTION: IDLE_ACTION_FAN_ONLY,
            CONF_PRIMARY_CLIMATE: head_a,
            CONF_SECONDARY_CLIMATE: head_b,
            CONF_PRIMARY_SENSOR: SENSOR_A,
            CONF_SECONDARY_SENSOR: SENSOR_B,
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # Enable both rooms and the coordinator kill-switch (defaults are OFF).
    for suffix in ("_primary_enable", "_secondary_enable", "_coordinator_enable"):
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": _eid(hass, entry, suffix)}, blocking=True
        )
    await hass.async_block_till_done()

    # --- Scenario 1: primary hot (75 vs target 70 -> wants COOL), secondary satisfied ---
    await _set_temp(hass, SENSOR_A, 75)
    await _set_temp(hass, SENSOR_B, 70)
    await _recompute(hass, entry)

    a = hass.states.get(head_a)
    b = hass.states.get(head_b)
    print(f"\nS1 primary={a.state} low={a.attributes.get('target_temp_low')} "
          f"high={a.attributes.get('target_temp_high')} | secondary={b.state}")
    assert a.state == "cool"
    assert a.attributes["target_temp_high"] == 70  # high = target
    assert a.attributes["target_temp_low"] == 68  # low = target - 2
    assert b.state == "fan_only"  # satisfied -> idles, doesn't starve the other

    plan = hass.states.get(_eid(hass, entry, "_plan"))
    assert plan.state == "cool"
    assert plan.attributes["primary_engage"] == "cool"
    assert plan.attributes["secondary_engage"] == "satisfied"

    # --- Scenario 2: standoff. primary wants COOL (75), secondary wants HEAT (60).
    # Primary wins -> shared cool; secondary (wrong direction) idles in fan_only. ---
    await _set_temp(hass, SENSOR_A, 75)
    await _set_temp(hass, SENSOR_B, 60)
    await _recompute(hass, entry)

    a = hass.states.get(head_a)
    b = hass.states.get(head_b)
    print(f"S2 (standoff) primary={a.state} | secondary={b.state} "
          f"(plan standoff={hass.states.get(_eid(hass, entry, '_plan')).attributes['standoff']})")
    assert a.state == "cool"
    assert b.state == "fan_only"

    # --- Scenario 3: eco-idle. Both within the 50–78 protection band -> both OFF. ---
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": _eid(hass, entry, "_eco_idle")}, blocking=True
    )
    await _set_temp(hass, SENSOR_A, 70)
    await _set_temp(hass, SENSOR_B, 70)
    await _recompute(hass, entry)

    a = hass.states.get(head_a)
    b = hass.states.get(head_b)
    print(f"S3 (eco) primary={a.state} | secondary={b.state}")
    assert a.state == "off"
    assert b.state == "off"

    # --- Kill-switch: disable the coordinator, drift a head, confirm it does NOT fight ---
    await hass.services.async_call(
        "switch", "turn_off",
        {"entity_id": _eid(hass, entry, "_coordinator_enable")}, blocking=True
    )
    await hass.services.async_call(
        "switch", "turn_off",
        {"entity_id": _eid(hass, entry, "_eco_idle")}, blocking=True
    )
    await hass.async_block_till_done()
    # Force a head off-band; with the kill-switch OFF the coordinator must not touch it.
    # Use a mode the mock head advertises: HA >= 2025.4 rejects unsupported modes
    # in the set_hvac_mode service instead of warning.
    await hass.services.async_call(
        "climate", "set_hvac_mode",
        {"entity_id": head_a, "hvac_mode": "heat"}, blocking=True
    )
    await _set_temp(hass, SENSOR_A, 80)  # would normally trigger a cool command
    await _recompute(hass, entry)
    assert hass.states.get(head_a).state == "heat"  # untouched while disabled
    print("S4 (kill-switch off) primary stayed heat -> coordinator did not write")


async def test_heat_lockout_suppresses_then_floors(hass: HomeAssistant) -> None:
    """heat_lockout: a below-target room idles (fan_only) unless below the safety floor."""
    hass.config.units = US_CUSTOMARY_SYSTEM

    head_a, head_b = await _setup_mock_heads(hass)
    await _set_temp(hass, SENSOR_A, 70)
    await _set_temp(hass, SENSOR_B, 70)

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="MXZ Coordinator",
        data={
            CONF_IDLE_ACTION: IDLE_ACTION_FAN_ONLY,
            CONF_PRIMARY_CLIMATE: head_a,
            CONF_SECONDARY_CLIMATE: head_b,
            CONF_PRIMARY_SENSOR: SENSOR_A,
            CONF_SECONDARY_SENSOR: SENSOR_B,
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    # Hysteresis arms at startup now (#6): age the clock so this test's flip is allowed.
    expire_dwell(entry.runtime_data)

    for suffix in (
        "_primary_enable", "_secondary_enable", "_coordinator_enable", "_heat_lockout",
    ):
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": _eid(hass, entry, suffix)}, blocking=True
        )
    await hass.async_block_till_done()

    # Primary 64 (well below its 70 target -> would HEAT) but above the 58 floor.
    await _set_temp(hass, SENSOR_A, 64)
    await _recompute(hass, entry)
    assert hass.states.get(_eid(hass, entry, "_plan")).attributes["primary_demand"] == "neutral"
    assert hass.states.get(head_a).state == "fan_only"  # locked out -> idles, no heat

    # Drop below the safety floor -> heat kicks in regardless of the lockout.
    await _set_temp(hass, SENSOR_A, 57)
    await _recompute(hass, entry)
    assert hass.states.get(head_a).state == "heat"
    print("HEAT-LOCKOUT: 64F idled fan_only, 57F (< 58 floor) heated")


async def test_cool_lockout_suppresses_then_ceilings(hass: HomeAssistant) -> None:
    """cool_lockout: an above-target room idles unless above the safety ceiling."""
    hass.config.units = US_CUSTOMARY_SYSTEM

    head_a, head_b = await _setup_mock_heads(hass)
    await _set_temp(hass, SENSOR_A, 70)
    await _set_temp(hass, SENSOR_B, 70)

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="MXZ Coordinator",
        data={
            CONF_IDLE_ACTION: IDLE_ACTION_FAN_ONLY,
            CONF_PRIMARY_CLIMATE: head_a,
            CONF_SECONDARY_CLIMATE: head_b,
            CONF_PRIMARY_SENSOR: SENSOR_A,
            CONF_SECONDARY_SENSOR: SENSOR_B,
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    for suffix in (
        "_primary_enable", "_secondary_enable", "_coordinator_enable", "_cool_lockout",
    ):
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": _eid(hass, entry, suffix)}, blocking=True
        )
    await hass.async_block_till_done()

    # Primary 75 (above its 70 target -> would COOL) but below the 80 ceiling -> idle.
    await _set_temp(hass, SENSOR_A, 75)
    await _recompute(hass, entry)
    assert hass.states.get(_eid(hass, entry, "_plan")).attributes["primary_demand"] == "neutral"
    assert hass.states.get(head_a).state == "fan_only"  # locked out -> idles, no cool

    # Above the safety ceiling -> cool kicks in regardless of the lockout.
    await _set_temp(hass, SENSOR_A, 82)
    await _recompute(hass, entry)
    assert hass.states.get(head_a).state == "cool"
    print("COOL-LOCKOUT: 75F idled fan_only, 82F (> 80 ceiling) cooled")


async def _set_target(hass: HomeAssistant, entity_id: str, value: float) -> None:
    await hass.services.async_call(
        "number", "set_value", {"entity_id": entity_id, "value": value}, blocking=True
    )
    await hass.async_block_till_done()


async def _setup_fan_boost(
    hass: HomeAssistant,
    head_a: str,
    head_b: str,
    fan_boost_max: str | None = None,
) -> MockConfigEntry:
    """Fan-boost entry, coordinator + both rooms enabled, primary target 62."""
    data = {
        CONF_IDLE_ACTION: IDLE_ACTION_FAN_ONLY,
        CONF_PRIMARY_CLIMATE: head_a,
        CONF_SECONDARY_CLIMATE: head_b,
        CONF_PRIMARY_SENSOR: SENSOR_A,
        CONF_SECONDARY_SENSOR: SENSOR_B,
        CONF_FAN_BOOST_ENABLE: True,
    }
    if fan_boost_max is not None:
        data[CONF_FAN_BOOST_MAX] = fan_boost_max
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="MXZ Coordinator",
        data=data,
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    for suffix in ("_primary_enable", "_secondary_enable", "_coordinator_enable"):
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": _eid(hass, entry, suffix)}, blocking=True
        )
    await hass.async_block_till_done()
    await _set_target(hass, _eid(hass, entry, "_primary_target"), 62)
    return entry


async def _restart_without_fan_memory(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Restart with no Fan auto record in the restore data, every other record kept.

    MXZ then has no memory of its fan writes and no hold to restore, so the
    first compute seeds each head's hold from what the head shows: a start
    after restore data without that record (lost, or never written). The room
    state store keeps no fan hold either (tests/room_state_store.py).
    """
    fan_auto = {_eid(hass, entry, f"_{room}_fan_auto") for room in ("primary", "secondary")}
    async with stopped(hass, entry):
        kept = {
            item.entity_id: stored
            for item in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
            if item.entity_id not in fan_auto
            and (stored := find_stored_state(hass, item.entity_id)) is not None
        }
        set_stored_states(hass, kept)
        await forget_saved_fan(hass, entry)


async def _user_set_fan(hass: HomeAssistant, climate_id: str, token: str) -> None:
    """Simulate the user reaching in and picking a fan speed on a head."""
    await hass.services.async_call(
        "climate", "set_fan_mode",
        {"entity_id": climate_id, "fan_mode": token}, blocking=True
    )
    await hass.async_block_till_done()


async def test_manual_fan_latch_holds_while_conditioning(
    hass: HomeAssistant,
) -> None:
    """User picks a speed on a conditioning head -> the coordinator stops writing fan."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    head_a, head_b = await _setup_mock_heads(hass)
    await _set_temp(hass, SENSOR_A, 70)
    await _set_temp(hass, SENSOR_B, 70)
    entry = await _setup_fan_boost(hass, head_a, head_b)

    # Cooling hard: boost drives the primary to "high".
    await _set_temp(hass, SENSOR_A, 67)
    await _recompute(hass, entry)
    assert hass.states.get(head_a).attributes["fan_mode"] == "high"

    # User overrides to "quiet" while it's still cooling -> that must stick.
    await _user_set_fan(hass, head_a, "quiet")
    await _set_temp(hass, SENSOR_A, 67.1)  # still a big cooling delta
    await _recompute(hass, entry)
    assert hass.states.get(head_a).attributes["fan_mode"] == "quiet"
    await _recompute(hass, entry)  # a second cycle must not stomp it either
    assert hass.states.get(head_a).attributes["fan_mode"] == "quiet"
    # Surfaced for dashboards as a per-zone hold flag.
    plan = hass.states.get(_eid(hass, entry, "_plan"))
    assert plan.attributes["zones"][0]["fan_hold"] is True


async def test_manual_fan_latch_suppresses_return_to_auto(
    hass: HomeAssistant,
) -> None:
    """A latched head that goes satisfied/fan_only is NOT dragged back to auto."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    head_a, head_b = await _setup_mock_heads(hass)
    await _set_temp(hass, SENSOR_A, 70)
    await _set_temp(hass, SENSOR_B, 70)
    entry = await _setup_fan_boost(hass, head_a, head_b)

    await _set_temp(hass, SENSOR_A, 67)
    await _recompute(hass, entry)
    await _user_set_fan(hass, head_a, "medium")

    # Room reaches target -> head idles fan_only. Without the latch this branch
    # would force "auto"; latched, the user's "medium" survives.
    await _set_temp(hass, SENSOR_A, 62)
    await _recompute(hass, entry)
    a = hass.states.get(head_a)
    assert a.state == "fan_only"
    assert a.attributes["fan_mode"] == "medium"


async def test_manual_fan_latch_releases_on_auto(hass: HomeAssistant) -> None:
    """Setting the head back to 'auto' hands control back; boost resumes at once."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    head_a, head_b = await _setup_mock_heads(hass)
    await _set_temp(hass, SENSOR_A, 70)
    await _set_temp(hass, SENSOR_B, 70)
    entry = await _setup_fan_boost(hass, head_a, head_b)

    await _set_temp(hass, SENSOR_A, 67)
    await _recompute(hass, entry)
    await _user_set_fan(hass, head_a, "quiet")
    await _recompute(hass, entry)
    assert hass.states.get(head_a).attributes["fan_mode"] == "quiet"  # latched

    # User hands control back.
    await _user_set_fan(hass, head_a, "auto")
    await _set_temp(hass, SENSOR_A, 67)  # still a big cooling delta
    await _recompute(hass, entry)
    assert hass.states.get(head_a).attributes["fan_mode"] == "high"  # boost resumed
    plan = hass.states.get(_eid(hass, entry, "_plan"))
    assert plan.attributes["zones"][0]["fan_hold"] is False


async def test_manual_fan_latch_ignores_own_echo(hass: HomeAssistant) -> None:
    """The coordinator's own just-written token, echoed back, must not latch.

    Drives the delta down the ladder so the coordinator writes several different
    tokens across cycles; each write leaves the head reporting the token from the
    PRIOR cycle for one beat. That echo must never read as a user departure.
    """
    hass.config.units = US_CUSTOMARY_SYSTEM
    head_a, head_b = await _setup_mock_heads(hass)
    await _set_temp(hass, SENSOR_A, 70)
    await _set_temp(hass, SENSOR_B, 70)
    entry = await _setup_fan_boost(hass, head_a, head_b)

    # Walk the room in toward target so the ladder eases high -> ... over cycles.
    for temp in (67, 66, 65, 64, 63.4, 63.0, 62.6):
        await _set_temp(hass, SENSOR_A, temp)
        await _recompute(hass, entry)
        await _recompute(hass, entry)  # extra cycle: exercise the echo read path
        plan = hass.states.get(_eid(hass, entry, "_plan"))
        assert plan.attributes["zones"][0]["fan_hold"] is False  # never false-latched
    # Fan still coordinator-controlled (a real ladder token), not stuck.
    assert hass.states.get(head_a).attributes["fan_mode"] in FAN_LADDER


async def test_manual_fan_latch_tolerates_one_cycle_state_lag(
    hass: HomeAssistant,
) -> None:
    """The real echo race: a slow head still reporting the PRIOR commanded token.

    MockHead echoes writes instantly, so this test forges the lag by hand: after
    the coordinator has written two different ladder tokens, the head is made to
    report the older one again (ESPHome state lag / unavailable-restore replay).
    That must NOT latch — but a token the coordinator never wrote still must.
    """
    hass.config.units = US_CUSTOMARY_SYSTEM
    head_a, head_b = await _setup_mock_heads(hass)
    await _set_temp(hass, SENSOR_A, 70)
    await _set_temp(hass, SENSOR_B, 70)
    entry = await _setup_fan_boost(hass, head_a, head_b)

    await _set_temp(hass, SENSOR_A, 67)  # big delta -> "high"
    await _recompute(hass, entry)
    assert hass.states.get(head_a).attributes["fan_mode"] == "high"
    await _set_temp(hass, SENSOR_A, 63.4)  # eases down the ladder
    await _recompute(hass, entry)
    assert hass.states.get(head_a).attributes["fan_mode"] == "low"

    def _forge_fan(token: str) -> None:
        st = hass.states.get(head_a)
        hass.states.async_set(head_a, st.state, {**st.attributes, "fan_mode": token})

    # Lagged echo of the PRIOR write ("high" while cmd is "low") -> absorbed.
    _forge_fan("high")
    await hass.async_block_till_done()
    await _recompute(hass, entry)
    plan = hass.states.get(_eid(hass, entry, "_plan"))
    assert plan.attributes["zones"][0]["fan_hold"] is False  # not a departure
    assert hass.states.get(head_a).attributes["fan_mode"] == "low"  # re-asserted

    # A token we NEVER commanded ("quiet") -> a genuine user departure, latches.
    _forge_fan("quiet")
    await hass.async_block_till_done()
    await _recompute(hass, entry)
    plan = hass.states.get(_eid(hass, entry, "_plan"))
    assert plan.attributes["zones"][0]["fan_hold"] is True
    assert hass.states.get(head_a).attributes["fan_mode"] == "quiet"  # untouched


async def test_manual_fan_latch_seeds_from_head_on_restart(
    hass: HomeAssistant,
) -> None:
    """First compute with no memory: non-auto head seeds latched; auto seeds free."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    head_a, head_b = await _setup_mock_heads(hass)
    await _set_temp(hass, SENSOR_A, 70)
    await _set_temp(hass, SENSOR_B, 70)
    entry = await _setup_fan_boost(hass, head_a, head_b)

    # A restart mid-manual-pick: head sitting at "medium", no fan memory.
    await _user_set_fan(hass, head_a, "medium")
    await _restart_without_fan_memory(hass, entry)

    await _set_temp(hass, SENSOR_A, 67)  # a delta that WOULD boost to "high"
    await _recompute(hass, entry)
    assert hass.states.get(head_a).attributes["fan_mode"] == "medium"  # seeded latched

    # Head b was at "auto" across the same restart -> seeds free, boost applies.
    await _set_target(hass, _eid(hass, entry, "_secondary_target"), 62)
    await _set_temp(hass, SENSOR_B, 67)
    await _recompute(hass, entry)
    assert hass.states.get(head_b).attributes["fan_mode"] == "high"  # seeded free


async def test_manual_fan_latch_isolated_per_zone(hass: HomeAssistant) -> None:
    """One zone latched by a manual pick while another keeps boosting normally."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    head_a, head_b = await _setup_mock_heads(hass)
    await _set_temp(hass, SENSOR_A, 70)
    await _set_temp(hass, SENSOR_B, 70)
    entry = await _setup_fan_boost(hass, head_a, head_b)
    await _set_target(hass, _eid(hass, entry, "_secondary_target"), 62)

    # Both cooling hard -> both boost.
    await _set_temp(hass, SENSOR_A, 67)
    await _set_temp(hass, SENSOR_B, 67)
    await _recompute(hass, entry)
    assert hass.states.get(head_a).attributes["fan_mode"] == "high"
    assert hass.states.get(head_b).attributes["fan_mode"] == "high"

    # User latches A on "low"; B must keep tracking the ladder.
    await _user_set_fan(hass, head_a, "low")
    await _set_temp(hass, SENSOR_A, 67)
    await _set_temp(hass, SENSOR_B, 63.4)  # B eases down the ladder
    await _recompute(hass, entry)
    assert hass.states.get(head_a).attributes["fan_mode"] == "low"  # held
    assert hass.states.get(head_b).attributes["fan_mode"] == "low"  # boosted (walk 4->1)
    plan = hass.states.get(_eid(hass, entry, "_plan"))
    assert plan.attributes["zones"][0]["fan_hold"] is True
    assert plan.attributes["zones"][1]["fan_hold"] is False


async def test_manual_fan_latch_inert_without_auto_token(
    hass: HomeAssistant,
) -> None:
    """A head whose fan_modes lack 'auto' never engages the latch machinery."""
    hass.config.units = US_CUSTOMARY_SYSTEM

    class NoAutoHead(MockHead):
        _attr_fan_modes: ClassVar[list[str]] = ["low", "medium", "high"]  # no "auto"

        def __init__(self, suffix: str) -> None:
            super().__init__(suffix)
            self._attr_fan_mode = "low"

    head_a, head_b = await _setup_mock_heads(hass, cls=NoAutoHead)
    await _set_temp(hass, SENSOR_A, 70)
    await _set_temp(hass, SENSOR_B, 70)
    entry = await _setup_fan_boost(hass, head_a, head_b)

    await _set_temp(hass, SENSOR_A, 67)
    await _recompute(hass, entry)
    # Fan never written (no auto to key off), no latch surfaced.
    assert hass.states.get(head_a).attributes["fan_mode"] == "low"
    plan = hass.states.get(_eid(hass, entry, "_plan"))
    assert plan.attributes["zones"][0]["fan_hold"] is False


async def _set_fan_auto(
    hass: HomeAssistant, entity_id: str, on: bool
) -> None:
    """Flip a zone's Fan auto switch."""
    await hass.services.async_call(
        "switch",
        "turn_on" if on else "turn_off",
        {"entity_id": entity_id},
        blocking=True,
    )
    await hass.async_block_till_done()


async def test_fan_auto_switch_mirrors_latch(hass: HomeAssistant) -> None:
    """The Fan auto switch reflects the latch: manual speed -> OFF, auto -> ON."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    head_a, head_b = await _setup_mock_heads(hass)
    await _set_temp(hass, SENSOR_A, 70)
    await _set_temp(hass, SENSOR_B, 70)
    entry = await _setup_fan_boost(hass, head_a, head_b)
    sw = _eid(hass, entry, "_primary_fan_auto")

    # Boost driving -> switch reads ON.
    await _set_temp(hass, SENSOR_A, 67)
    await _recompute(hass, entry)
    assert hass.states.get(sw).state == "on"

    # Manual pick latches -> switch flips OFF by itself (it's a mirror).
    await _user_set_fan(hass, head_a, "quiet")
    await _recompute(hass, entry)
    assert hass.states.get(sw).state == "off"

    # Observed auto releases -> switch flips back ON.
    await _user_set_fan(hass, head_a, "auto")
    await _recompute(hass, entry)
    assert hass.states.get(sw).state == "on"


async def test_fan_auto_switch_on_releases_latch(hass: HomeAssistant) -> None:
    """Turning Fan auto ON releases the hold; boost resumes with no re-latch."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    head_a, head_b = await _setup_mock_heads(hass)
    await _set_temp(hass, SENSOR_A, 70)
    await _set_temp(hass, SENSOR_B, 70)
    entry = await _setup_fan_boost(hass, head_a, head_b)
    sw = _eid(hass, entry, "_primary_fan_auto")

    # Latch on "quiet" while cooling hard.
    await _set_temp(hass, SENSOR_A, 67)
    await _recompute(hass, entry)
    await _user_set_fan(hass, head_a, "quiet")
    await _recompute(hass, entry)
    assert hass.states.get(head_a).attributes["fan_mode"] == "quiet"  # held
    assert hass.states.get(sw).state == "off"

    # Turn the switch ON -> latch released, boost writes resume next cycle.
    await _set_fan_auto(hass, sw, True)
    assert hass.states.get(sw).state == "on"
    await _recompute(hass, entry)
    assert hass.states.get(head_a).attributes["fan_mode"] == "high"  # boost resumed
    # The still-at-speed head must NOT re-latch as a fresh departure.
    await _recompute(hass, entry)
    assert hass.states.get(sw).state == "on"
    plan = hass.states.get(_eid(hass, entry, "_plan"))
    assert plan.attributes["zones"][0]["fan_hold"] is False


async def test_fan_auto_switch_off_latches_at_current_speed(
    hass: HomeAssistant,
) -> None:
    """Turning Fan auto OFF while boost drives holds the head's current speed."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    head_a, head_b = await _setup_mock_heads(hass)
    await _set_temp(hass, SENSOR_A, 70)
    await _set_temp(hass, SENSOR_B, 70)
    entry = await _setup_fan_boost(hass, head_a, head_b)
    sw = _eid(hass, entry, "_primary_fan_auto")

    # Boost eases the head to a mid-ladder speed (target 62, ~1.5 F out -> "low").
    await _set_temp(hass, SENSOR_A, 63.5)
    await _recompute(hass, entry)
    assert hass.states.get(head_a).attributes["fan_mode"] == "low"

    # Flip Fan auto OFF -> latch at the current (non-top) speed; no further fan
    # writes even as the delta grows (boost would otherwise ramp up).
    await _set_fan_auto(hass, sw, False)
    assert hass.states.get(sw).state == "off"
    await _set_temp(hass, SENSOR_A, 57)  # would boost to "high" if not held
    await _recompute(hass, entry)
    await _recompute(hass, entry)
    assert hass.states.get(head_a).attributes["fan_mode"] == "low"  # held, not boosted
    plan = hass.states.get(_eid(hass, entry, "_plan"))
    assert plan.attributes["zones"][0]["fan_hold"] is True


async def test_fan_auto_switch_off_at_auto_is_noop(hass: HomeAssistant) -> None:
    """OFF while the head is at 'auto' is a no-op: nothing to hold, switch stays ON."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    head_a, head_b = await _setup_mock_heads(hass)
    await _set_temp(hass, SENSOR_A, 70)
    await _set_temp(hass, SENSOR_B, 70)
    entry = await _setup_fan_boost(hass, head_a, head_b)
    sw = _eid(hass, entry, "_primary_fan_auto")

    # Head satisfied (at target 62) -> boost returns it to firmware "auto".
    await _set_temp(hass, SENSOR_A, 62)
    await _recompute(hass, entry)
    assert hass.states.get(head_a).attributes["fan_mode"] == "auto"
    assert hass.states.get(sw).state == "on"

    # Turning OFF here is meaningless -> no-op, switch remains ON, no latch.
    await _set_fan_auto(hass, sw, False)
    assert hass.states.get(sw).state == "on"
    await _recompute(hass, entry)
    plan = hass.states.get(_eid(hass, entry, "_plan"))
    assert plan.attributes["zones"][0]["fan_hold"] is False


async def test_fan_auto_switch_off_at_top_speed_sticks(hass: HomeAssistant) -> None:
    """A switch-OFF hold at the head's TOP token sticks.

    OFF means hold — even at max, even while boost keeps demanding max — until
    the switch flips back ON (or the fan is observed at "auto"). This was the
    original reason switch holds needed an exemption from the top-token standing
    merge; the merge is gone, so it now holds for the same reason every other
    hold does, and this test pins that it stays that way.
    """
    hass.config.units = US_CUSTOMARY_SYSTEM
    head_a, head_b = await _setup_mock_heads(hass)
    await _set_temp(hass, SENSOR_A, 70)
    await _set_temp(hass, SENSOR_B, 70)
    entry = await _setup_fan_boost(hass, head_a, head_b)
    sw = _eid(hass, entry, "_primary_fan_auto")

    # Far off target (delta 5) -> boost drives the head to its top token.
    await _set_temp(hass, SENSOR_A, 67)
    await _recompute(hass, entry)
    assert hass.states.get(head_a).attributes["fan_mode"] == "high"

    # Flip OFF right there, with boost still demanding max — the case the old
    # slider merge released instantly. An explicit switch hold never did, and now
    # nothing does.
    await _set_fan_auto(hass, sw, False)
    assert hass.states.get(sw).state == "off"
    await _recompute(hass, entry)
    await _recompute(hass, entry)
    assert hass.states.get(sw).state == "off"  # no bounce-back
    plan = hass.states.get(_eid(hass, entry, "_plan"))
    assert plan.attributes["zones"][0]["fan_hold"] is True
    assert hass.states.get(head_a).attributes["fan_mode"] == "high"  # held

    # Switch ON releases it; boost resumes (still max here) with no re-latch.
    await _set_fan_auto(hass, sw, True)
    await _recompute(hass, entry)
    assert hass.states.get(sw).state == "on"
    plan = hass.states.get(_eid(hass, entry, "_plan"))
    assert plan.attributes["zones"][0]["fan_hold"] is False


async def test_hold_survives_slider_moves_until_a_release_gesture(
    hass: HomeAssistant,
) -> None:
    """A hold is only released by a gesture: the switch, or an observed "auto".

    Moving the slider around while held re-aims the hold but never releases it —
    including a move to the top token, which through v3.0.0-beta.17 folded the hold
    back into auto (a hold releasing itself with no user gesture, the surprise
    this removed). Each move re-latches at the new token and records it as the
    baseline, so the hold simply follows the slider.
    """
    hass.config.units = US_CUSTOMARY_SYSTEM
    head_a, head_b = await _setup_mock_heads(hass)
    await _set_temp(hass, SENSOR_A, 70)
    await _set_temp(hass, SENSOR_B, 70)
    entry = await _setup_fan_boost(hass, head_a, head_b)
    sw = _eid(hass, entry, "_primary_fan_auto")

    # Boost at max (delta 5) -> explicit switch hold at the top token sticks.
    await _set_temp(hass, SENSOR_A, 67)
    await _recompute(hass, entry)
    await _set_fan_auto(hass, sw, False)
    await _recompute(hass, entry)
    assert hass.states.get(sw).state == "off"

    # User moves the slider to "quiet": a departure -> still held, now at quiet.
    await _user_set_fan(hass, head_a, "quiet")
    await _recompute(hass, entry)
    assert hass.states.get(sw).state == "off"
    assert hass.states.get(head_a).attributes["fan_mode"] == "quiet"

    # Back to the top token while boost would command max: still held. No
    # self-release without a gesture.
    await _user_set_fan(hass, head_a, "high")
    await _recompute(hass, entry)
    assert hass.states.get(sw).state == "off"
    plan = hass.states.get(_eid(hass, entry, "_plan"))
    assert plan.attributes["zones"][0]["fan_hold"] is True

    # The gesture releases it: set the head back to "auto".
    await _user_set_fan(hass, head_a, "auto")
    await _recompute(hass, entry)
    assert hass.states.get(sw).state == "on"
    plan = hass.states.get(_eid(hass, entry, "_plan"))
    assert plan.attributes["zones"][0]["fan_hold"] is False


async def test_fan_auto_switch_isolated_per_zone(hass: HomeAssistant) -> None:
    """Zone 1's Fan auto switch doesn't touch zone 2's latch."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    head_a, head_b = await _setup_mock_heads(hass)
    await _set_temp(hass, SENSOR_A, 70)
    await _set_temp(hass, SENSOR_B, 70)
    entry = await _setup_fan_boost(hass, head_a, head_b)
    await _set_target(hass, _eid(hass, entry, "_secondary_target"), 62)
    sw_a = _eid(hass, entry, "_primary_fan_auto")
    sw_b = _eid(hass, entry, "_secondary_fan_auto")

    # A eases to a non-top speed; B boosts hard. Both driven by boost -> both ON.
    await _set_temp(hass, SENSOR_A, 63.5)  # ~1.5 F out -> "low"
    await _set_temp(hass, SENSOR_B, 67)
    await _recompute(hass, entry)
    assert hass.states.get(head_a).attributes["fan_mode"] == "low"
    assert hass.states.get(sw_a).state == "on"
    assert hass.states.get(sw_b).state == "on"

    # Hold A (at its non-top speed) via its switch; B keeps boosting untouched.
    await _set_fan_auto(hass, sw_a, False)
    await _recompute(hass, entry)
    assert hass.states.get(sw_a).state == "off"
    assert hass.states.get(sw_b).state == "on"
    assert hass.states.get(head_b).attributes["fan_mode"] == "high"  # still boosting
    plan = hass.states.get(_eid(hass, entry, "_plan"))
    assert plan.attributes["zones"][0]["fan_hold"] is True
    assert plan.attributes["zones"][1]["fan_hold"] is False


async def test_fan_auto_switch_seeds_from_head_on_restart(
    hass: HomeAssistant,
) -> None:
    """After a restart the latch seeds from head state -> switch matches on compute."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    head_a, head_b = await _setup_mock_heads(hass)
    await _set_temp(hass, SENSOR_A, 70)
    await _set_temp(hass, SENSOR_B, 70)
    entry = await _setup_fan_boost(hass, head_a, head_b)
    sw = _eid(hass, entry, "_primary_fan_auto")

    # Restart mid-manual-pick: head at "medium", no fan memory.
    await _user_set_fan(hass, head_a, "medium")
    await _restart_without_fan_memory(hass, entry)

    await _set_temp(hass, SENSOR_A, 67)  # a delta that WOULD boost to "high"
    await _recompute(hass, entry)
    assert hass.states.get(head_a).attributes["fan_mode"] == "medium"  # seeded latched
    assert hass.states.get(sw).state == "off"  # switch reflects the seeded hold


async def test_picking_the_speed_already_showing_is_invisible(
    hass: HomeAssistant,
) -> None:
    """Re-picking the speed a head already reports registers no gesture at all.

    Fan state is read once per cycle rather than off slider events, so a pick that
    changes no token is indistinguishable from no pick: boost keeps driving and
    keeps ramping. This is the documented limitation the README calls out ("change
    to something else first"), and it is why sliding to max under an already
    flat-out boost cannot latch — there is no change to see. Asserts a NO-OP, so
    it necessarily passes with the pick deleted; that is what it is pinning.
    """
    hass.config.units = US_CUSTOMARY_SYSTEM
    head_a, head_b = await _setup_mock_heads(hass)
    await _set_temp(hass, SENSOR_A, 70)
    await _set_temp(hass, SENSOR_B, 70)
    entry = await _setup_fan_boost(hass, head_a, head_b)

    # Cooling hard: boost drives to the top token "high".
    await _set_temp(hass, SENSOR_A, 67)
    await _recompute(hass, entry)
    assert hass.states.get(head_a).attributes["fan_mode"] == "high"

    # User "sets" the speed it is already on -> no token change -> no gesture.
    await _user_set_fan(hass, head_a, "high")
    await _recompute(hass, entry)
    plan = hass.states.get(_eid(hass, entry, "_plan"))
    assert plan.attributes["zones"][0]["fan_hold"] is False  # nothing observed, so nothing latched

    # Boost never lost the head: it eases down the ladder as the room closes in.
    for temp in (64, 63.4, 62.4):
        await _set_temp(hass, SENSOR_A, temp)
        await _recompute(hass, entry)
    assert hass.states.get(head_a).attributes["fan_mode"] == "quiet"
    plan = hass.states.get(_eid(hass, entry, "_plan"))
    assert plan.attributes["zones"][0]["fan_hold"] is False  # never latched


async def test_sliding_a_hold_up_to_max_still_holds(hass: HomeAssistant) -> None:
    """Sliding a hold up to max is a request for more air, not a handback.

    Through v2.18.0 a slide to the top token while the ladder would command it
    read as "you drive" — the HomeKit escape hatch from before the Fan-auto
    switch existed. The switch is the handback now, so max holds like any other
    speed: the user asked for max air and gets it until they hand control back.
    """
    hass.config.units = US_CUSTOMARY_SYSTEM
    head_a, head_b = await _setup_mock_heads(hass)
    await _set_temp(hass, SENSOR_A, 70)
    await _set_temp(hass, SENSOR_B, 70)
    entry = await _setup_fan_boost(hass, head_a, head_b)

    # Boost settles at "middle" (delta 3); user picks "low" -> a non-top hold.
    await _set_temp(hass, SENSOR_A, 65)
    await _recompute(hass, entry)
    assert hass.states.get(head_a).attributes["fan_mode"] == "middle"
    await _user_set_fan(hass, head_a, "low")
    await _recompute(hass, entry)
    plan = hass.states.get(_eid(hass, entry, "_plan"))
    assert plan.attributes["zones"][0]["fan_hold"] is True

    # Room drifts hard (delta 5): drift alone never releases a hold -> still held.
    await _set_temp(hass, SENSOR_A, 67)
    await _recompute(hass, entry)
    plan = hass.states.get(_eid(hass, entry, "_plan"))
    assert plan.attributes["zones"][0]["fan_hold"] is True

    # User slides the hold up to "high": still a hold, now at max.
    await _user_set_fan(hass, head_a, "high")
    await _recompute(hass, entry)
    plan = hass.states.get(_eid(hass, entry, "_plan"))
    assert plan.attributes["zones"][0]["fan_hold"] is True
    assert hass.states.get(head_a).attributes["fan_mode"] == "high"

    # The room reaching target does NOT ramp it down — the hold is still theirs.
    await _set_temp(hass, SENSOR_A, 62.4)
    await _recompute(hass, entry)
    assert hass.states.get(head_a).attributes["fan_mode"] == "high"
    plan = hass.states.get(_eid(hass, entry, "_plan"))
    assert plan.attributes["zones"][0]["fan_hold"] is True

    # Only a gesture ends it.
    await _user_set_fan(hass, head_a, "auto")
    await _recompute(hass, entry)
    plan = hass.states.get(_eid(hass, entry, "_plan"))
    assert plan.attributes["zones"][0]["fan_hold"] is False


async def test_restart_adopts_a_rung_held_by_hysteresis(hass: HomeAssistant) -> None:
    """A restart mid-ramp-down must not park the head as "held".

    As a room closes on target, DOWN_AT hysteresis holds the fan a rung (or two)
    above what a cold ladder read would pick — that is the boost's NORMAL resting
    state. v2.19.0/beta.18 compared the seed against the cold read only, so a
    restart here still latched the head. The seed check now accepts any rung
    the ladder would STAY on at the current delta.
    """
    hass.config.units = US_CUSTOMARY_SYSTEM
    head_a, head_b = await _setup_mock_heads(hass)
    await _set_temp(hass, SENSOR_A, 70)
    await _set_temp(hass, SENSOR_B, 70)
    entry = await _setup_fan_boost(hass, head_a, head_b)

    # Ramp up at delta 3, then close to delta 1.5: DOWN_AT holds "medium" — one
    # rung above the cold read ("low").
    await _set_temp(hass, SENSOR_A, 65)
    await _recompute(hass, entry)
    await _set_temp(hass, SENSOR_A, 63.5)
    await _recompute(hass, entry)
    assert hass.states.get(head_a).attributes["fan_mode"] == "medium"

    # Restart: decision memory gone, head still at the hysteresis-held rung.
    await _restart_without_fan_memory(hass, entry)
    await _recompute(hass, entry)
    plan = hass.states.get(_eid(hass, entry, "_plan"))
    assert plan.attributes["zones"][0]["fan_hold"] is False  # adopted, not held

    # And the adopted index is the OBSERVED rung, so the ramp continues from
    # where the head actually is: closing further steps it down normally.
    await _set_temp(hass, SENSOR_A, 62.4)
    await _recompute(hass, entry)
    assert hass.states.get(head_a).attributes["fan_mode"] == "quiet"

    # A hold OUTSIDE the band still latches: park the head above the band.
    await _set_temp(hass, SENSOR_A, 63.5)
    await _recompute(hass, entry)
    await _user_set_fan(hass, head_a, "high")  # delta 1.5: high is past the band
    await _recompute(hass, entry)
    await _restart_without_fan_memory(hass, entry)
    await _recompute(hass, entry)
    plan = hass.states.get(_eid(hass, entry, "_plan"))
    assert plan.attributes["zones"][0]["fan_hold"] is True  # genuine hold kept


async def test_restart_mid_boost_keeps_boost_driving(hass: HomeAssistant) -> None:
    """A restart while boost is driving must not park the head as "held".

    The latch seeds from whatever the head reports, and after a restart a
    boost-driven head is reporting OUR speed. Seeding that as a manual hold turns
    Fan auto OFF and stops boost driving the zone until a human intervenes —
    after EVERY restart that catches a room conditioning, including the weekly
    update. Observed live: a head at "low" came back held while its neighbour at
    the top token self-healed (the old adopt only covered max).

    So a seed matching what the ladder would command right now is adopted, at any
    speed. Regression test for that gap.
    """
    hass.config.units = US_CUSTOMARY_SYSTEM
    head_a, head_b = await _setup_mock_heads(hass)
    await _set_temp(hass, SENSOR_A, 70)
    await _set_temp(hass, SENSOR_B, 70)
    entry = await _setup_fan_boost(hass, head_a, head_b)

    # Mid-ladder delta (temp 65, target 62): boost drives a NON-top token.
    await _set_temp(hass, SENSOR_A, 65)
    await _recompute(hass, entry)
    assert hass.states.get(head_a).attributes["fan_mode"] == "middle"  # not the top

    # Restart: decision memory gone, head still sitting at the boost speed.
    await _restart_without_fan_memory(hass, entry)
    await _recompute(hass, entry)
    plan = hass.states.get(_eid(hass, entry, "_plan"))
    assert plan.attributes["zones"][0]["fan_hold"] is False  # adopted, not held

    # Boost is genuinely still driving: a bigger delta moves the fan up.
    await _set_temp(hass, SENSOR_A, 67)
    await _recompute(hass, entry)
    assert hass.states.get(head_a).attributes["fan_mode"] == "high"
    plan = hass.states.get(_eid(hass, entry, "_plan"))
    assert plan.attributes["zones"][0]["fan_hold"] is False


async def test_hold_seeded_by_a_restart_survives_drift(hass: HomeAssistant) -> None:
    """A hold that predates a restart doesn't self-release when the room drifts.

    The seed path records the head's token as the baseline command, so the zone
    leaves the seeding state on the first cycle. Without that a seeded hold reads
    as a fresh seed forever, and every cycle re-litigates a decision the user
    already made — which is how a hold ends up releasing itself once the seed
    adopt starts matching. The baseline is what makes the hold standing.
    """
    hass.config.units = US_CUSTOMARY_SYSTEM
    head_a, head_b = await _setup_mock_heads(hass)
    await _set_temp(hass, SENSOR_A, 70)
    await _set_temp(hass, SENSOR_B, 70)
    entry = await _setup_fan_boost(hass, head_a, head_b)

    # Near target, so picking "high" is a genuine request for more air -> holds.
    await _set_temp(hass, SENSOR_A, 63)
    await _recompute(hass, entry)
    await _user_set_fan(hass, head_a, "high")
    await _recompute(hass, entry)
    plan = hass.states.get(_eid(hass, entry, "_plan"))
    assert plan.attributes["zones"][0]["fan_hold"] is True

    # Restart: decision memory gone, head still sitting at "high" -> seeds held.
    await _restart_without_fan_memory(hass, entry)
    await _recompute(hass, entry)
    plan = hass.states.get(_eid(hass, entry, "_plan"))
    assert plan.attributes["zones"][0]["fan_hold"] is True

    # Room drifts out to where boost would command "high" itself: still held.
    await _set_temp(hass, SENSOR_A, 67)
    await _recompute(hass, entry)
    plan = hass.states.get(_eid(hass, entry, "_plan"))
    assert plan.attributes["zones"][0]["fan_hold"] is True
    assert hass.states.get(head_a).attributes["fan_mode"] == "high"

    # And the gesture still releases it.
    await _user_set_fan(hass, head_a, "auto")
    await _recompute(hass, entry)
    plan = hass.states.get(_eid(hass, entry, "_plan"))
    assert plan.attributes["zones"][0]["fan_hold"] is False


async def test_seed_at_max_adopts_on_restart(hass: HomeAssistant) -> None:
    """Restart mid-boost at the TOP token with a max-demanding delta -> adopt.

    The max end of ``seed_matches_boost``; the mid-ladder end is
    test_restart_mid_boost_keeps_boost_driving. A seed the ladder would NOT
    command right now still latches (test_manual_fan_latch_seeds_from_head_on_restart)."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    head_a, head_b = await _setup_mock_heads(hass)
    await _set_temp(hass, SENSOR_A, 70)
    await _set_temp(hass, SENSOR_B, 70)
    entry = await _setup_fan_boost(hass, head_a, head_b)

    # Boost to "high", then restart with no fan memory.
    await _set_temp(hass, SENSOR_A, 67)
    await _recompute(hass, entry)
    assert hass.states.get(head_a).attributes["fan_mode"] == "high"
    await _restart_without_fan_memory(hass, entry)

    # First compute post-restart: delta still demands max -> adopt, not latch.
    await _recompute(hass, entry)
    plan = hass.states.get(_eid(hass, entry, "_plan"))
    assert plan.attributes["zones"][0]["fan_hold"] is False
    assert hass.states.get(head_a).attributes["fan_mode"] == "high"

    # And it ramps down, because boost is driving it again.
    await _set_temp(hass, SENSOR_A, 62.4)
    await _recompute(hass, entry)
    assert hass.states.get(head_a).attributes["fan_mode"] == "quiet"


async def test_sliding_to_max_near_target_latches(hass: HomeAssistant) -> None:
    """User sets MAX while the ladder sits below it -> a departure, so it holds."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    head_a, head_b = await _setup_mock_heads(hass)
    await _set_temp(hass, SENSOR_A, 70)
    await _set_temp(hass, SENSOR_B, 70)
    entry = await _setup_fan_boost(hass, head_a, head_b)

    # Small cooling delta: ladder sits low, not at "high".
    await _set_temp(hass, SENSOR_A, 63)
    await _recompute(hass, entry)
    assert hass.states.get(head_a).attributes["fan_mode"] != "high"

    # User sets "high" -> a token change the coordinator can see -> latches.
    await _user_set_fan(hass, head_a, "high")
    await _recompute(hass, entry)
    assert hass.states.get(head_a).attributes["fan_mode"] == "high"
    await _recompute(hass, entry)  # no fan writes after
    assert hass.states.get(head_a).attributes["fan_mode"] == "high"
    plan = hass.states.get(_eid(hass, entry, "_plan"))
    assert plan.attributes["zones"][0]["fan_hold"] is True


async def test_sliding_to_max_while_satisfied_latches(hass: HomeAssistant) -> None:
    """User sets MAX on a satisfied/fan_only head -> latches (no ramp exists)."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    head_a, head_b = await _setup_mock_heads(hass)
    await _set_temp(hass, SENSOR_A, 70)
    await _set_temp(hass, SENSOR_B, 70)
    entry = await _setup_fan_boost(hass, head_a, head_b)

    # Room at target -> head idles fan_only, no boost ramp.
    await _set_temp(hass, SENSOR_A, 62)
    await _recompute(hass, entry)
    assert hass.states.get(head_a).state == "fan_only"

    # Setting "high" on an idling head is a departure like any other -> latch.
    await _user_set_fan(hass, head_a, "high")
    await _recompute(hass, entry)
    assert hass.states.get(head_a).attributes["fan_mode"] == "high"
    plan = hass.states.get(_eid(hass, entry, "_plan"))
    assert plan.attributes["zones"][0]["fan_hold"] is True


async def test_sliding_to_max_above_the_boost_ceiling_latches(
    hass: HomeAssistant,
) -> None:
    """fan_boost_max capped at "medium": a user "high" holds, far off target or not.

    Pinned separately from the uncapped case because the ceiling is what keeps
    ``seed_matches_boost`` honest — the ladder can never pick "high" here, so a
    head sitting on it is never ours."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    head_a, head_b = await _setup_mock_heads(hass)
    await _set_temp(hass, SENSOR_A, 70)
    await _set_temp(hass, SENSOR_B, 70)
    entry = await _setup_fan_boost(hass, head_a, head_b, fan_boost_max="medium")

    # Far off target, but the cap holds the ladder at "medium".
    await _set_temp(hass, SENSOR_A, 67)
    await _recompute(hass, entry)
    assert hass.states.get(head_a).attributes["fan_mode"] == "medium"

    # User sets "high", above the ceiling the ladder can ever reach -> latch.
    await _user_set_fan(hass, head_a, "high")
    await _recompute(hass, entry)
    assert hass.states.get(head_a).attributes["fan_mode"] == "high"
    plan = hass.states.get(_eid(hass, entry, "_plan"))
    assert plan.attributes["zones"][0]["fan_hold"] is True


# This test used to pin a false hold: boost skipped "middle" on a head without it, so a start
# with no fan memory compared the head's "medium" with the full ladder's "middle" and held it.
# That is the bug #184 reports. Boost now runs the head's own speeds (fan_ladder.py), so the
# head's "medium" at 3 degrees off is boost's own; the invariant the test guarded, that a start
# never adopts a speed boost would not have written, keeps its negative case below.
@pytest.mark.parametrize(("shown", "held"), [("medium", False), ("low", True)], ids=["boosts_own", "picked"])
async def test_seed_adopt_reads_a_partial_ladder_with_the_heads_own_speeds(
    hass: HomeAssistant, shown: str, held: bool,
) -> None:
    """A head without "middle", 3 degrees off target: boost runs it at "medium" (middle's band
    is covered by the speed below). A start with no fan memory adopts that "medium" as boost's
    own and keeps boosting. A "low" a person picked there is no speed boost would have left
    on at 3 degrees off, so it seeds held."""
    hass.config.units = US_CUSTOMARY_SYSTEM

    class GappyHead(MockHead):
        _attr_fan_modes: ClassVar[list[str]] = ["auto", "quiet", "low", "medium", "high"]

    head_a, head_b = await _setup_mock_heads(hass, cls=GappyHead)
    await _set_temp(hass, SENSOR_A, 70)
    await _set_temp(hass, SENSOR_B, 70)
    entry = await _setup_fan_boost(hass, head_a, head_b)

    await _set_temp(hass, SENSOR_A, 64)  # 2 off: medium
    await _recompute(hass, entry)
    await _set_temp(hass, SENSOR_A, 65)  # 3 off: still medium on this head
    await _recompute(hass, entry)
    assert hass.states.get(head_a).attributes["fan_mode"] == "medium"
    if shown != "medium":
        await _user_set_fan(hass, head_a, shown)

    await _restart_without_fan_memory(hass, entry)
    await _recompute(hass, entry)
    plan = hass.states.get(_eid(hass, entry, "_plan"))
    assert plan.attributes["zones"][0]["fan_hold"] is held
    await _set_temp(hass, SENSOR_A, 66)  # 4 off: high, unless held
    await _recompute(hass, entry)
    assert hass.states.get(head_a).attributes["fan_mode"] == (shown if held else "high")


async def test_max_hold_survives_a_target_move(hass: HomeAssistant) -> None:
    """A target change never releases a hold, even one at the top token.

    This is the scenario the old standing merge was built for: held at max near
    target, then the target moves so the ladder would command max anyway. It used
    to fold the hold into auto — a hold releasing itself with nothing from the
    user. Now it holds. (Note this survived the v2.18.0 merge removal: a
    departure-latched hold never recorded its baseline, so the identical reading
    re-read as a fresh departure every cycle and re-ran the max handback.)
    """
    hass.config.units = US_CUSTOMARY_SYSTEM
    head_a, head_b = await _setup_mock_heads(hass)
    await _set_temp(hass, SENSOR_A, 70)
    await _set_temp(hass, SENSOR_B, 70)
    entry = await _setup_fan_boost(hass, head_a, head_b)

    # Small cooling delta (temp 64, target 62): the ladder sits below "high".
    await _set_temp(hass, SENSOR_A, 64)
    await _recompute(hass, entry)
    assert hass.states.get(head_a).attributes["fan_mode"] != "high"

    # User picks "high" here -> a genuine request for more air -> latches.
    await _user_set_fan(hass, head_a, "high")
    await _recompute(hass, entry)
    plan = hass.states.get(_eid(hass, entry, "_plan"))
    assert plan.attributes["zones"][0]["fan_hold"] is True

    # Now drop the TARGET so the delta grows to where the ladder commands max.
    await _set_target(hass, _eid(hass, entry, "_primary_target"), 60)  # delta 4
    await _recompute(hass, entry)
    plan = hass.states.get(_eid(hass, entry, "_plan"))
    assert plan.attributes["zones"][0]["fan_hold"] is True  # no self-release
    assert hass.states.get(head_a).attributes["fan_mode"] == "high"

    # And the room reaching the new target doesn't release it either.
    await _set_target(hass, _eid(hass, entry, "_primary_target"), 64)  # satisfied
    await _recompute(hass, entry)
    plan = hass.states.get(_eid(hass, entry, "_plan"))
    assert plan.attributes["zones"][0]["fan_hold"] is True


async def test_max_hold_stays_latched_when_delta_grows_only_partway(
    hass: HomeAssistant,
) -> None:
    """Latched at the top token, then the target moves only enough that the ladder
    would command a MIDDLE rung -> the hold stays latched. Drift of any size is
    not a gesture; this pins the partway case alongside the full-delta one."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    head_a, head_b = await _setup_mock_heads(hass)
    await _set_temp(hass, SENSOR_A, 70)
    await _set_temp(hass, SENSOR_B, 70)
    entry = await _setup_fan_boost(hass, head_a, head_b)

    # Small delta -> user "high" latches (ladder is below high).
    await _set_temp(hass, SENSOR_A, 64)
    await _recompute(hass, entry)
    await _user_set_fan(hass, head_a, "high")
    await _recompute(hass, entry)
    plan = hass.states.get(_eid(hass, entry, "_plan"))
    assert plan.attributes["zones"][0]["fan_hold"] is True

    # Target down to 61 -> delta 3 -> fresh ladder commands "middle", not "high".
    await _set_target(hass, _eid(hass, entry, "_primary_target"), 61)
    await _recompute(hass, entry)
    plan = hass.states.get(_eid(hass, entry, "_plan"))
    assert plan.attributes["zones"][0]["fan_hold"] is True  # not max -> still held
    assert hass.states.get(head_a).attributes["fan_mode"] == "high"  # untouched


async def test_a_slower_hold_survives_drift(hass: HomeAssistant) -> None:
    """Latched below the top token, then the delta grows to where the ladder would
    command max -> stays latched. Drift is not a gesture, at any speed."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    head_a, head_b = await _setup_mock_heads(hass)
    await _set_temp(hass, SENSOR_A, 70)
    await _set_temp(hass, SENSOR_B, 70)
    entry = await _setup_fan_boost(hass, head_a, head_b)

    # Boost sits at "middle"; user picks "low" (a non-top token, below what boost
    # commands) -> a departure -> latches.
    await _set_temp(hass, SENSOR_A, 65)  # delta 3 -> boost "middle"
    await _recompute(hass, entry)
    assert hass.states.get(head_a).attributes["fan_mode"] == "middle"
    await _user_set_fan(hass, head_a, "low")
    await _recompute(hass, entry)
    plan = hass.states.get(_eid(hass, entry, "_plan"))
    assert plan.attributes["zones"][0]["fan_hold"] is True

    # Grow the delta hard (target 59 -> delta 6, where the ladder would be "high").
    await _set_target(hass, _eid(hass, entry, "_primary_target"), 59)
    await _recompute(hass, entry)
    plan = hass.states.get(_eid(hass, entry, "_plan"))
    assert plan.attributes["zones"][0]["fan_hold"] is True  # drift is not a gesture
    assert hass.states.get(head_a).attributes["fan_mode"] == "low"  # untouched


async def test_a_max_hold_above_the_boost_ceiling_survives_drift(
    hass: HomeAssistant,
) -> None:
    """fan_boost_max capped below the head's top token: held at the head's top
    token, then a huge delta -> stays held. Belt and braces on
    test_max_hold_survives_a_target_move for the capped-ladder case."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    head_a, head_b = await _setup_mock_heads(hass)
    await _set_temp(hass, SENSOR_A, 70)
    await _set_temp(hass, SENSOR_B, 70)
    entry = await _setup_fan_boost(hass, head_a, head_b, fan_boost_max="medium")

    # Far off target, but the cap holds the ladder at "medium"; user "high" latches.
    await _set_temp(hass, SENSOR_A, 67)  # delta 5, but capped at "medium"
    await _recompute(hass, entry)
    assert hass.states.get(head_a).attributes["fan_mode"] == "medium"
    await _user_set_fan(hass, head_a, "high")
    await _recompute(hass, entry)
    plan = hass.states.get(_eid(hass, entry, "_plan"))
    assert plan.attributes["zones"][0]["fan_hold"] is True

    # Even a huge delta can't push the (capped) ladder to "high" -> stays latched.
    await _set_target(hass, _eid(hass, entry, "_primary_target"), 59)  # delta 8
    await _recompute(hass, entry)
    plan = hass.states.get(_eid(hass, entry, "_plan"))
    assert plan.attributes["zones"][0]["fan_hold"] is True
    assert hass.states.get(head_a).attributes["fan_mode"] == "high"  # untouched


async def test_fan_boost_drives_speed(hass: HomeAssistant) -> None:
    """fan boost: a conditioning head's fan tracks how far the room is off-target."""
    hass.config.units = US_CUSTOMARY_SYSTEM

    head_a, head_b = await _setup_mock_heads(hass)
    await _set_temp(hass, SENSOR_A, 70)
    await _set_temp(hass, SENSOR_B, 70)

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="MXZ Coordinator",
        data={
            CONF_IDLE_ACTION: IDLE_ACTION_FAN_ONLY,
            CONF_PRIMARY_CLIMATE: head_a,
            CONF_SECONDARY_CLIMATE: head_b,
            CONF_PRIMARY_SENSOR: SENSOR_A,
            CONF_SECONDARY_SENSOR: SENSOR_B,
            CONF_FAN_BOOST_ENABLE: True,
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    for suffix in ("_primary_enable", "_secondary_enable", "_coordinator_enable"):
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": _eid(hass, entry, suffix)}, blocking=True
        )
    await hass.async_block_till_done()

    # Primary target 62; secondary stays at its 70 default (satisfied).
    await _set_target(hass, _eid(hass, entry, "_primary_target"), 62)

    # --- Big delta: room 67 vs target 62 (delta 5, cooling) -> MAX fan "high". ---
    await _set_temp(hass, SENSOR_A, 67)
    await _set_temp(hass, SENSOR_B, 70)
    await _recompute(hass, entry)
    a = hass.states.get(head_a)
    b = hass.states.get(head_b)
    print(f"FAN-BOOST big-delta: primary={a.state} fan={a.attributes.get('fan_mode')} "
          f"| secondary={b.state} fan={b.attributes.get('fan_mode')}")
    assert a.state == "cool"
    assert a.attributes["fan_mode"] == "high"
    # Satisfied/fan_only secondary -> firmware "auto".
    assert b.state == "fan_only"
    assert b.attributes["fan_mode"] == "auto"

    # --- Room closes to 63.4 (delta 1.4, still cooling past the 1F deadband) ->
    # the fan eases down the ladder toward "low" via the hysteresis walk 4->1. ---
    await _set_temp(hass, SENSOR_A, 63.4)
    await _recompute(hass, entry)
    a = hass.states.get(head_a)
    print(f"FAN-BOOST small-delta: primary={a.state} fan={a.attributes.get('fan_mode')}")
    assert a.state == "cool"
    assert a.attributes["fan_mode"] == "low"  # hysteresis walk 4->1


async def test_fan_boost_disabled_leaves_fan_alone(hass: HomeAssistant) -> None:
    """With fan boost explicitly opted OUT, the coordinator never touches the fan."""
    hass.config.units = US_CUSTOMARY_SYSTEM

    head_a, head_b = await _setup_mock_heads(hass)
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
            CONF_FAN_BOOST_ENABLE: False,  # explicit opt-out (default is ON)
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    for suffix in ("_primary_enable", "_secondary_enable", "_coordinator_enable"):
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": _eid(hass, entry, suffix)}, blocking=True
        )
    await hass.async_block_till_done()

    await _set_target(hass, _eid(hass, entry, "_primary_target"), 62)
    # Big delta that WOULD boost to "high" if the feature were on.
    await _set_temp(hass, SENSOR_A, 67)
    await _recompute(hass, entry)
    a = hass.states.get(head_a)
    assert a.state == "cool"
    assert a.attributes["fan_mode"] == "auto"  # untouched -> stays at the default
    print("FAN-BOOST opted out: fan stayed 'auto' despite a 5F delta")


async def test_fan_boost_defaults_on(hass: HomeAssistant) -> None:
    """An entry with no fan_boost option gets the feature ON (v3 default)."""
    head_a, head_b = await _setup_mock_heads(hass)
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
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.fan_boost_enable is True


async def test_coordinator_drives_heads_metric(hass: HomeAssistant) -> None:
    """On a °C system the coordinator adopts metric defaults and drives °C setpoints."""
    hass.config.units = METRIC_SYSTEM

    head_a, head_b = await _setup_mock_heads(hass, cls=MockHeadC)
    await _set_temp(hass, SENSOR_A, 21)
    await _set_temp(hass, SENSOR_B, 21)

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="MXZ Coordinator",
        data={
            CONF_IDLE_ACTION: IDLE_ACTION_FAN_ONLY,
            CONF_PRIMARY_CLIMATE: head_a,
            CONF_SECONDARY_CLIMATE: head_b,
            CONF_PRIMARY_SENSOR: SENSOR_A,
            CONF_SECONDARY_SENSOR: SENSOR_B,
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # The coordinator resolved the metric profile, not the °F legacy defaults.
    coord = entry.runtime_data
    assert coord.celsius is True
    assert coord.target_default == 21.0
    assert coord.target_step == 0.5
    assert coord.clamp_min == 15.0
    assert coord.clamp_max == 31.0
    assert coord.demand_threshold == 1.5
    # The number/climate entities report °C.
    tgt = hass.states.get(_eid(hass, entry, "_primary_target"))
    assert tgt.attributes["unit_of_measurement"] == UnitOfTemperature.CELSIUS

    for suffix in ("_primary_enable", "_secondary_enable", "_coordinator_enable"):
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": _eid(hass, entry, suffix)}, blocking=True
        )
    await hass.async_block_till_done()

    # Primary 24 (hot vs the 21 default target -> COOL); band=1 -> (20, 21).
    await _set_temp(hass, SENSOR_A, 24)
    await _set_temp(hass, SENSOR_B, 21)
    await _recompute(hass, entry)
    a = hass.states.get(head_a)
    b = hass.states.get(head_b)
    print(f"\nMETRIC S1 primary={a.state} low={a.attributes.get('target_temp_low')} "
          f"high={a.attributes.get('target_temp_high')} | secondary={b.state}")
    assert a.state == "cool"
    assert a.attributes["target_temp_high"] == 21.0  # high = target
    assert a.attributes["target_temp_low"] == 20.0  # low = target - 1 (metric band)
    assert b.state == "fan_only"  # satisfied idles, no starvation

    # 0.5° resolution: target 21.5, room 25 -> cool band -> (20.5, 21.5).
    await _set_target(hass, _eid(hass, entry, "_primary_target"), 21.5)
    await _set_temp(hass, SENSOR_A, 25)
    await _recompute(hass, entry)
    a = hass.states.get(head_a)
    print(f"METRIC S2 half-step low={a.attributes.get('target_temp_low')} "
          f"high={a.attributes.get('target_temp_high')}")
    assert a.attributes["target_temp_low"] == 20.5
    assert a.attributes["target_temp_high"] == 21.5


async def test_engage_latch_runs_to_target_then_coasts(hass: HomeAssistant) -> None:
    """The reported scenario: target 67->63 runs ALL the way to 63, then coasts."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    head_a, head_b = await _setup_mock_heads(hass)
    await _set_temp(hass, SENSOR_A, 67)
    await _set_temp(hass, SENSOR_B, 63)

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="MXZ Coordinator",
        data={
            CONF_IDLE_ACTION: IDLE_ACTION_FAN_ONLY,
            CONF_PRIMARY_CLIMATE: head_a,
            CONF_SECONDARY_CLIMATE: head_b,
            CONF_PRIMARY_SENSOR: SENSOR_A,
            CONF_SECONDARY_SENSOR: SENSOR_B,
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    for suffix in ("_primary_enable", "_secondary_enable", "_coordinator_enable"):
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": _eid(hass, entry, suffix)}, blocking=True
        )
    await hass.async_block_till_done()

    await _set_target(hass, _eid(hass, entry, "_primary_target"), 63)
    await _set_target(hass, _eid(hass, entry, "_secondary_target"), 63)
    await _recompute(hass, entry)
    assert hass.states.get(head_a).state == "cool"  # 67 vs 63 -> engage

    # Inside the old static band (63 < t <= 64) the run now CONTINUES.
    await _set_temp(hass, SENSOR_A, 63.5)
    await _recompute(hass, entry)
    assert hass.states.get(head_a).state == "cool"  # would have parked at 64 before

    # Target reached -> coast in fan_only.
    await _set_temp(hass, SENSOR_A, 63.0)
    await _recompute(hass, entry)
    assert hass.states.get(head_a).state == "fan_only"

    # Drifting inside the band stays coasting; past the band re-engages.
    await _set_temp(hass, SENSOR_A, 63.8)
    await _recompute(hass, entry)
    assert hass.states.get(head_a).state == "fan_only"
    await _set_temp(hass, SENSOR_A, 64.5)
    await _recompute(hass, entry)
    assert hass.states.get(head_a).state == "cool"

    # The neighbor sat at its target the whole time and never got dragged in.
    assert hass.states.get(head_b).state == "fan_only"


async def test_engage_latch_survives_shared_mode_flip(hass: HomeAssistant) -> None:
    """A latched zone parked by a shared-mode flip resumes its run when the mode returns."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    head_a, head_b = await _setup_mock_heads(hass)
    await _set_temp(hass, SENSOR_A, 67)
    await _set_temp(hass, SENSOR_B, 63)

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="MXZ Coordinator",
        data={
            CONF_PRIMARY_CLIMATE: head_a,
            CONF_SECONDARY_CLIMATE: head_b,
            CONF_PRIMARY_SENSOR: SENSOR_A,
            CONF_SECONDARY_SENSOR: SENSOR_B,
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    for suffix in ("_primary_enable", "_secondary_enable", "_coordinator_enable"):
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": _eid(hass, entry, suffix)}, blocking=True
        )
    await hass.async_block_till_done()

    await _set_target(hass, _eid(hass, entry, "_primary_target"), 63)
    await _set_target(hass, _eid(hass, entry, "_secondary_target"), 63)
    await _recompute(hass, entry)
    assert hass.states.get(head_a).state == "cool"
    await _set_temp(hass, SENSOR_A, 63.5)
    await _recompute(hass, entry)
    assert hass.states.get(head_a).state == "cool"  # mid-run, latched

    # B goes cold enough to DEMAND heat; hysteresis elapsed -> shared mode flips.
    await _set_temp(hass, SENSOR_B, 55)
    expire_dwell(entry.runtime_data)
    await _recompute(hass, entry)
    assert hass.states.get(head_b).state == "heat"
    # A's run is parked (mode mismatch), but the latch remembers it...
    assert hass.states.get(head_a).state == "fan_only"
    plan = hass.states.get(_eid(hass, entry, "_plan"))
    assert plan.attributes["primary_engage"] == "cool"

    # ...so when the shared mode returns to cool (B now too warm), A — still at
    # 63.5, INSIDE the deadband — resumes straight to its target.
    await _set_temp(hass, SENSOR_B, 67)
    expire_dwell(entry.runtime_data)
    await _recompute(hass, entry)
    assert hass.states.get(head_a).state == "cool"

    # And the run still ends at the target, coasting from there.
    await _set_temp(hass, SENSOR_A, 63.0)
    await _recompute(hass, entry)
    assert hass.states.get(head_a).state == "fan_only"


async def test_target_change_resets_latch(hass: HomeAssistant) -> None:
    """A target change mid-run: same direction continues seamlessly, a direction
    change coasts — it never whiplashes into the opposite mode."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    head_a, head_b = await _setup_mock_heads(hass)
    await _set_temp(hass, SENSOR_A, 67)
    await _set_temp(hass, SENSOR_B, 63)

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="MXZ Coordinator",
        data={
            CONF_PRIMARY_CLIMATE: head_a,
            CONF_SECONDARY_CLIMATE: head_b,
            CONF_PRIMARY_SENSOR: SENSOR_A,
            CONF_SECONDARY_SENSOR: SENSOR_B,
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    for suffix in ("_primary_enable", "_secondary_enable", "_coordinator_enable"):
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": _eid(hass, entry, suffix)}, blocking=True
        )
    await hass.async_block_till_done()

    await _set_target(hass, _eid(hass, entry, "_primary_target"), 63)
    await _set_target(hass, _eid(hass, entry, "_secondary_target"), 63)
    await _recompute(hass, entry)
    await _set_temp(hass, SENSOR_A, 63.5)
    await _recompute(hass, entry)
    assert hass.states.get(head_a).state == "cool"  # mid-run, latched

    # Lower the target mid-run: latch resets, re-seeds from the head's own cool
    # mode, and the run continues seamlessly toward the NEW number.
    await _set_target(hass, _eid(hass, entry, "_primary_target"), 62)
    await _recompute(hass, entry)
    assert hass.states.get(head_a).state == "cool"

    # Raise the target ABOVE the room mid-run: fresh decision, and the stale
    # cool run disengages to coast — never a whiplash into heat.
    await _set_target(hass, _eid(hass, entry, "_primary_target"), 64)
    await _recompute(hass, entry)
    assert hass.states.get(head_a).state == "fan_only"


async def test_engage_deadband_clamped_to_profile_bounds(hass: HomeAssistant) -> None:
    """A hand-edited re-engage drift is clamped into the sane range (0.5-5 F)."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    head_a, head_b = await _setup_mock_heads(hass)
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
            CONF_ENGAGE_DEADBAND: 40.0,  # absurd -> clamped to 5.0
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.engage_deadband == 5.0


async def test_engage_deadband_floor_keeps_coast_window(hass: HomeAssistant) -> None:
    """A zero/negative drift can't collapse the coast window (clamped up to 0.5 F)."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    head_a, head_b = await _setup_mock_heads(hass)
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
            CONF_ENGAGE_DEADBAND: 0.0,  # would flip-flop at target -> clamped to 0.5
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.engage_deadband == 0.5


async def test_fan_change_triggers_prompt_refresh(hass: HomeAssistant) -> None:
    """A manual fan pick refreshes the coordinator promptly (no heartbeat wait).

    The latch itself was always safe (observation runs before any fan write),
    but without a refresh on fan_mode changes the Fan auto switch mirror sat
    stale until the next unrelated trigger — up to a full heartbeat.
    """
    import datetime

    from homeassistant.util import dt as dt_util

    from tests.ha_test import (
        async_fire_time_changed,
    )

    hass.config.units = US_CUSTOMARY_SYSTEM
    head_a, head_b = await _setup_mock_heads(hass)
    await _set_temp(hass, SENSOR_A, 70)
    await _set_temp(hass, SENSOR_B, 70)
    entry = await _setup_fan_boost(hass, head_a, head_b)
    sw = _eid(hass, entry, "_primary_fan_auto")

    await _set_temp(hass, SENSOR_A, 67)
    await _recompute(hass, entry)
    assert hass.states.get(sw).state == "on"

    # Manual pick -> NO explicit recompute. The head's state-change event alone
    # must drive the refresh (through the debouncer) and flip the mirror.
    await _user_set_fan(hass, head_a, "quiet")
    async_fire_time_changed(
        hass, dt_util.utcnow() + datetime.timedelta(seconds=15)
    )
    await hass.async_block_till_done()
    assert hass.states.get(sw).state == "off"

    # Handing back via the slider gets the same promptness.
    await _user_set_fan(hass, head_a, "auto")
    async_fire_time_changed(
        hass, dt_util.utcnow() + datetime.timedelta(seconds=15)
    )
    await hass.async_block_till_done()
    assert hass.states.get(sw).state == "on"


# ---------------------------------------------------------------------------
# External inhibit / low-power standby hold (#12)
# ---------------------------------------------------------------------------
INHIBIT = "binary_sensor.grid_hold"


async def _setup_inhibit(
    hass: HomeAssistant, action: str, active_state: str = "on"
) -> tuple[MockConfigEntry, str, str]:
    """Heads + an inhibit-configured entry, coordinator and both rooms enabled.

    Mode hysteresis is pinned to 0 so a cool<->heat flip inside a test isn't
    gated. The watched entity starts in its NOT-held state.
    """
    hass.config.units = US_CUSTOMARY_SYSTEM  # keep setpoints/targets in °F
    head_a, head_b = await _setup_mock_heads(hass)
    await _set_temp(hass, SENSOR_A, 70)
    await _set_temp(hass, SENSOR_B, 70)
    hass.states.async_set(INHIBIT, "off" if active_state == "on" else "on")
    await hass.async_block_till_done()
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="MXZ Coordinator",
        data={
            CONF_PRIMARY_CLIMATE: head_a,
            CONF_SECONDARY_CLIMATE: head_b,
            CONF_PRIMARY_SENSOR: SENSOR_A,
            CONF_SECONDARY_SENSOR: SENSOR_B,
            CONF_INHIBIT_ENTITY: INHIBIT,
            CONF_INHIBIT_ACTION: action,
            CONF_INHIBIT_ACTIVE_STATE: active_state,
            CONF_MODE_HYSTERESIS: 0,
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    for suffix in ("_primary_enable", "_secondary_enable", "_coordinator_enable"):
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": _eid(hass, entry, suffix)}, blocking=True
        )
    await hass.async_block_till_done()
    return entry, head_a, head_b


def _inhibited(hass: HomeAssistant, entry: MockConfigEntry) -> bool:
    return hass.states.get(_eid(hass, entry, "_plan")).attributes["inhibited"]


async def _set_hold(hass: HomeAssistant, state: str) -> None:
    hass.states.async_set(INHIBIT, state)
    await hass.async_block_till_done()


async def test_inhibit_off_parks_and_resumes(hass: HomeAssistant) -> None:
    """An `off` hold parks every coordinated head off, and normal coordination
    resumes on release. The plan surfaces the held state both ways."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    entry, head_a, head_b = await _setup_inhibit(hass, INHIBIT_ACTION_OFF)

    await _set_temp(hass, SENSOR_A, 76)  # primary hot -> wants cool
    await _recompute(hass, entry)
    assert hass.states.get(head_a).state == "cool"
    assert _inhibited(hass, entry) is False

    await _set_hold(hass, "on")  # grid down
    await _recompute(hass, entry)
    assert hass.states.get(head_a).state == "off"
    assert hass.states.get(head_b).state == "off"
    assert _inhibited(hass, entry) is True

    await _set_hold(hass, "off")  # grid restored
    await _recompute(hass, entry)
    assert hass.states.get(head_a).state == "cool"
    assert _inhibited(hass, entry) is False


async def test_inhibit_fan_only_parks_fan_only(hass: HomeAssistant) -> None:
    """A `fan_only` hold parks every coordinated head in fan_only."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    entry, head_a, head_b = await _setup_inhibit(hass, INHIBIT_ACTION_FAN_ONLY)
    await _set_temp(hass, SENSOR_A, 76)
    await _set_hold(hass, "on")
    await _recompute(hass, entry)
    assert hass.states.get(head_a).state == "fan_only"
    assert hass.states.get(head_b).state == "fan_only"


async def test_inhibit_eco_holds_protection_band(hass: HomeAssistant) -> None:
    """The default `eco` hold: a room inside the 50-78 protection band parks off,
    but a room past the extreme still runs — freeze/overheat safe."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    entry, head_a, head_b = await _setup_inhibit(hass, INHIBIT_ACTION_ECO)
    await _set_temp(hass, SENSOR_A, 70)
    await _set_temp(hass, SENSOR_B, 70)
    await _set_hold(hass, "on")
    await _recompute(hass, entry)
    assert hass.states.get(head_a).state == "off"  # comfortable -> off
    assert hass.states.get(head_b).state == "off"

    await _set_temp(hass, SENSOR_A, 45)  # below the 50 eco heat extreme
    await _recompute(hass, entry)
    assert hass.states.get(head_a).state == "heat"  # still protects (freeze-safe)


async def test_inhibit_eco_hold_freezes_fan(hass: HomeAssistant) -> None:
    """Fan writes are skipped while held, even on the eco path's protection run:
    the boost/latch machinery stays frozen so standby residue can't accumulate
    (it reconciles on release via the reseed)."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    entry, head_a, _b = await _setup_inhibit(hass, INHIBIT_ACTION_ECO)
    await _set_hold(hass, "on")
    await _set_temp(hass, SENSOR_A, 45)  # far past the 50 eco heat extreme
    await _recompute(hass, entry)
    assert hass.states.get(head_a).state == "heat"  # protection still runs
    # ... but the huge delta must NOT ramp the fan: it stays where the hold
    # found it (firmware auto), untouched until release.
    assert hass.states.get(head_a).attributes["fan_mode"] == "auto"


async def test_inhibit_unavailable_fails_safe(hass: HomeAssistant) -> None:
    """A watched entity that drops out reads as NOT held: fail toward normal
    coordination. A stuck/dropped sensor must never park the house."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    entry, head_a, _b = await _setup_inhibit(hass, INHIBIT_ACTION_OFF)
    await _set_temp(hass, SENSOR_A, 76)
    await _set_hold(hass, "on")
    await _recompute(hass, entry)
    assert hass.states.get(head_a).state == "off"  # held

    await _set_hold(hass, "unavailable")  # sensor dropout
    await _recompute(hass, entry)
    assert _inhibited(hass, entry) is False
    assert hass.states.get(head_a).state == "cool"  # resumed, not parked


async def test_inhibit_inverted_active_state(hass: HomeAssistant) -> None:
    """A grid sensor that reads 'off' when down: inhibit_active_state='off'
    holds on 'off' and runs on 'on'."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    entry, head_a, _b = await _setup_inhibit(
        hass, INHIBIT_ACTION_OFF, active_state="off"
    )
    await _set_temp(hass, SENSOR_A, 76)
    await _recompute(hass, entry)
    assert hass.states.get(head_a).state == "cool"  # "on" = grid up = not held

    await _set_hold(hass, "off")  # grid down (inverted)
    await _recompute(hass, entry)
    assert hass.states.get(head_a).state == "off"
    assert _inhibited(hass, entry) is True


async def test_inhibit_stands_down_off_heal(hass: HomeAssistant) -> None:
    """Heads parked off by the hold must not arm the off-while-enabled self-heal:
    a head the hold parked is not drift. The head is actively cooling first so
    the park is a real running->off transition (the drift listener's trigger)."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    entry, head_a, head_b = await _setup_inhibit(hass, INHIBIT_ACTION_OFF)
    await _set_temp(hass, SENSOR_A, 76)
    await _recompute(hass, entry)
    assert hass.states.get(head_a).state == "cool"  # running pre-hold

    await _set_hold(hass, "on")
    await _recompute(hass, entry)
    assert hass.states.get(head_a).state == "off"  # parked: cool->off observed
    coord = entry.runtime_data
    assert not armed(coord, "heal", (head_a, "off"))
    assert not armed(coord, "heal", (head_b, "off"))


async def test_inhibit_active_at_startup_parks_immediately(hass: HomeAssistant) -> None:
    """The watched entity is ALREADY active when the entry loads: the initial
    evaluate must park the heads without waiting for a state-change event."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    entry, head_a, head_b = await _setup_inhibit(
        hass, INHIBIT_ACTION_OFF, active_state="off"
    )
    # active_state="off" and the helper seeds the entity at "on" (not held), so
    # this entry has only ever seen the initial evaluate... flip it before a
    # fresh reload to model "already active at startup" with no event edge.
    hass.states.async_set(INHIBIT, "off")
    await hass.async_block_till_done()
    await _set_temp(hass, SENSOR_A, 76)  # would want cool if not held
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    await _recompute(hass, entry)
    assert _inhibited(hass, entry) is True
    assert hass.states.get(head_a).state == "off"
    assert hass.states.get(head_b).state == "off"


async def test_inhibit_suppresses_vane_kick(hass: HomeAssistant) -> None:
    """A vane change during a hold does not wake a parked head (no kick)."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    entry, head_a, _b = await _setup_inhibit(hass, INHIBIT_ACTION_OFF)

    async def _noop(call: Any) -> None:
        return None

    hass.services.async_register("select", "select_option", _noop)
    await _set_hold(hass, "on")
    await _recompute(hass, entry)
    assert hass.states.get(head_a).state == "off"

    # Capture every service call from here: a kick would set_hvac_mode fan_only
    # on the parked head — and a completed kick cleans up after itself, so
    # inspecting _vane_kicks afterwards can't tell "suppressed" from "ran".
    calls: list[dict[str, Any]] = []
    hass.bus.async_listen(
        EVENT_CALL_SERVICE, callback(lambda e: calls.append(dict(e.data)))
    )
    coord = entry.runtime_data
    await coord.async_apply_vane(head_a, "select.dummy_vane", "SWING")
    await hass.async_block_till_done()
    view = await debug_view(hass, entry)
    assert view["rooms"]["primary"]["holds"]["vane_kick_running"] is False  # no kick scheduled
    assert hass.states.get(head_a).state == "off"  # not woken to fan_only
    assert any(c["domain"] == "select" for c in calls)  # best-effort write sent
    assert not any(  # and the head itself was never touched (no fan_only kick)
        c["domain"] == "climate" and c["service"] == "set_hvac_mode" for c in calls
    )


# -- the cloud drive offset: only on a run --------------------------------------------


class _Grid:
    """A head's grid with no readable step: the cloud step (1 °F) and no band."""

    def read(self, climate_id: str) -> Grid:
        return Grid(system_unit=UnitOfTemperature.FAHRENHEIT, target_step=1.0,
                    clamp_min=50.0, clamp_max=88.0)


def _cloud_driver(offset: float) -> CloudDriver:
    """A real CloudDriver over invented stand-ins: only ``setpoint`` is called."""
    zone = SimpleNamespace(climate_id="climate.invented_cloud", drive_offset=offset)
    host = SimpleNamespace(temp_unit=UnitOfTemperature.FAHRENHEIT, celsius=False)
    return CloudDriver(
        zone, host, _Grid(),  # type: ignore[arg-type]
        CloudHead(write_interval=60.0, confirm_wait=60.0, window_until=0.0),
        "invented_issue", 0.0, lambda: None,
    )


@pytest.mark.parametrize(("act", "low", "high"), [("heat", 68.0, 68.0), ("cool", 75.0, 75.0)])
def test_no_drive_offset_without_a_run(act: str, low: float, high: float) -> None:
    """A cloud head sent heat or cool for a room that is not running it gets the bare target:
    MXZ never pushes an idling head past it. Its room's run and a floor run still get the
    offset (a floor delivery carries no engage)."""
    driver = _cloud_driver(2.0)
    target = low if act == "heat" else high
    driven = target + 2.0 if act == "heat" else target - 2.0
    assert driver.setpoint(act, "satisfied", low, high) == target
    assert driver.setpoint(act, act, low, high) == driven
    assert driver.setpoint(act, None, low, high) == driven
