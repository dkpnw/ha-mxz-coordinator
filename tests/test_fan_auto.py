"""Focused Fan auto restore and registry-pruning controls.

These unit tests exercise the production switch and coordinator with a state
reader and service recorder. The HA restore/service lifecycle is covered in
test_climate.py; refresh scheduling is deliberately outside this unit boundary.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call, patch

import pytest
from homeassistant.components.climate import ClimateEntityFeature
from homeassistant.core import State

from custom_components.mxz_coordinator import _async_prune_stale_entities
from custom_components.mxz_coordinator.const import (
    FAN_BOOST_DOWN_AT,
    FAN_BOOST_UP_AT,
    FAN_LADDER,
)
from custom_components.mxz_coordinator.coordinator import MXZCoordinator, Zone
from custom_components.mxz_coordinator.fan_hold import FanHold
from custom_components.mxz_coordinator.room_state import RoomStateStore
from custom_components.mxz_coordinator.switch import MXZZoneFanAutoSwitch

HEAD = "climate.test_head"


def _pending_restore(held: bool) -> tuple[MXZCoordinator, MXZZoneFanAutoSwitch]:
    """A live, supported head with boost off and unconsumed restore truth."""
    head = State(HEAD, "cool", {
        "supported_features": int(ClimateEntityFeature.FAN_MODE),
        "fan_modes": ["auto", "low", "high"],
        "fan_mode": "high",
    })
    coordinator = object.__new__(MXZCoordinator)
    coordinator.hass = SimpleNamespace(
        states=SimpleNamespace(get={HEAD: head}.get),
        services=SimpleNamespace(async_call=AsyncMock()),
    )
    coordinator.config_entry = SimpleNamespace(entry_id="test_entry")
    coordinator.last_update_success = True
    coordinator.fan_boost_enable = False
    coordinator.fan_boost_max = FAN_LADDER[-1]
    coordinator.fan_up_at = FAN_BOOST_UP_AT  # the head's ladder is read for a gesture
    coordinator.fan_down_at = FAN_BOOST_DOWN_AT
    coordinator.zones = []  # no room limits: fan_hold.FanHost.fan_boost_range
    coordinator.room_state = Mock(spec=RoomStateStore)  # saves the fan record it publishes
    coordinator.publish_delivery = Mock()  # a Fan auto gesture writes the room's row
    coordinator.fan = FanHold(coordinator)
    coordinator.fan.restore_failed(HEAD, "Previous fan hold is missing or malformed.")
    coordinator.async_request_refresh = AsyncMock()
    coordinator.fan.restore(HEAD, held)
    switch = MXZZoneFanAutoSwitch(
        coordinator, SimpleNamespace(slug="primary", name="Primary", climate_id=HEAD)
    )
    switch.hass = coordinator.hass
    return coordinator, switch


@pytest.mark.parametrize(("held", "expected_on"), [(True, False), (False, True)])
async def test_pending_restore_display_with_boost_disabled(
    held: bool, expected_on: bool,
) -> None:
    """Held and unheld restores display correctly while fan seeding is inert."""
    coordinator, switch = _pending_restore(held)
    await coordinator.fan.async_apply(HEAD, "cool", 20.0)

    assert coordinator.fan._restore == {HEAD: held}  # the pending path is reached
    assert switch.available
    assert switch.is_on is expected_on, "pending restore must determine Fan auto display"
    coordinator.hass.services.async_call.assert_not_awaited()


async def test_handback_supersedes_pending_restore_with_boost_disabled() -> None:
    """An available switch accepts ON even before boost consumes its restore."""
    coordinator, switch = _pending_restore(True)
    assert switch.available
    assert switch.is_on is False

    await switch.async_turn_on()
    await coordinator.fan.async_apply(HEAD, "cool", 20.0)

    assert switch.is_on is True, "live Fan auto handback must supersede pending hold"
    assert coordinator.hass.states.get(HEAD).attributes["fan_mode"] == "high"
    coordinator.async_request_refresh.assert_awaited_once_with()
    coordinator.publish_delivery.assert_called_once_with(HEAD)  # the row, for this room only
    coordinator.hass.services.async_call.assert_not_awaited()


def test_prune_keeps_retained_fan_auto_and_removes_dropped_zone() -> None:
    """Pruning itself keeps retained Fan auto entries, before HA can recreate them."""
    entry = SimpleNamespace(entry_id="test_entry")
    coordinator = SimpleNamespace(
        zones=[Zone(index=0, slug="primary", name="Primary", climate_id=HEAD, sensor_id="sensor.a")]
    )
    registry = Mock()
    entries = [
        SimpleNamespace(
            unique_id="test_entry_primary_fan_auto", entity_id="switch.retained_fan_auto"
        ),
        SimpleNamespace(
            unique_id="test_entry_dropped_fan_auto", entity_id="switch.dropped_fan_auto"
        ),
    ]
    with (
        patch("custom_components.mxz_coordinator.er.async_get", return_value=registry),
        patch(
            "custom_components.mxz_coordinator.er.async_entries_for_config_entry",
            return_value=entries,
        ),
    ):
        _async_prune_stale_entities(SimpleNamespace(), entry, coordinator)

    assert registry.async_remove.call_args_list == [call("switch.dropped_fan_auto")], (
        "pruning must remove the dropped zone and retain the current zone's Fan auto"
    )


def test_prune_keeps_what_a_dual_room_and_a_door_window_room_still_provide() -> None:
    """Their heat-to and cool-to numbers and their window entities stay; another room's go."""
    entry = SimpleNamespace(entry_id="test_entry")
    dual = Zone(index=0, slug="primary", name="Primary", climate_id=HEAD, sensor_id="sensor.a")
    dual.dual = True
    window = Zone(index=1, slug="secondary", name="Secondary", climate_id="climate.b", sensor_id="sensor.b")
    window.opening_entity, window.opening_pause = "binary_sensor.window", True
    kept = [
        f"test_entry_primary_{suffix}" for suffix in ("target_low", "target_high")
    ] + [f"test_entry_secondary_{suffix}" for suffix in ("window_override", "paused_open")]
    gone = ["test_entry_secondary_target_low", "test_entry_primary_window_override"]
    registry = Mock()
    with (
        patch("custom_components.mxz_coordinator.er.async_get", return_value=registry),
        patch(
            "custom_components.mxz_coordinator.er.async_entries_for_config_entry",
            return_value=[SimpleNamespace(unique_id=uid, entity_id=uid) for uid in kept + gone],
        ),
    ):
        _async_prune_stale_entities(
            SimpleNamespace(), entry, SimpleNamespace(zones=[dual, window])
        )

    assert registry.async_remove.call_args_list == [call(uid) for uid in gone]

