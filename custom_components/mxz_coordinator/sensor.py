"""The MXZ Plan sensor (replaces the decision template sensor.mxz_plan).

State = the chosen shared mode (cool|heat). Attributes expose the decision internals
(demand/engage per room, standoff, sensors_ok, hysteresis) for debugging — the same
attributes the YAML template sensor published.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import KEY_PLAN
from .coordinator import MXZCoordinator
from .entity import MXZEntity

_ATTRS = (
    "primary_demand",
    "secondary_demand",
    "primary_engage",
    "secondary_engage",
    "zones",
    "standoff",
    "mode_by_hands_off",
    "mode_by_safety",
    "mode_by_comfort_priority",
    "mode_by_floor",
    "sensors_ok",
    "seconds_since_mode_change",
    "mode_change_allowed",
    "inhibited",
    "idle_action",
)
# Present only for an entry with a door/window pause (see _compute).
_OPENING_ATTRS = ("paused_rooms",)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the plan sensor."""
    coordinator: MXZCoordinator = entry.runtime_data
    async_add_entities([MXZPlanSensor(coordinator)])


class MXZPlanSensor(MXZEntity, CoordinatorEntity[MXZCoordinator], SensorEntity):
    """Read-only view of the coordinator's computed plan."""

    _attr_icon = "mdi:head-cog"
    # The Recorder stores a state's attributes whole or not at all, and not
    # over 16 KB, which the room rows of eight rooms can pass. So the rows stay
    # live only (each room thermostat records its own delivery, reasons and
    # start points), with the counter that differs on every compute. The
    # decision itself (standoff, the mode_by_* flags, the gate) is recorded.
    _unrecorded_attributes = frozenset({"zones", "seconds_since_mode_change"})

    def __init__(self, coordinator: MXZCoordinator) -> None:
        MXZEntity.__init__(self, coordinator, KEY_PLAN)
        CoordinatorEntity.__init__(self, coordinator)

    async def async_added_to_hass(self) -> None:
        """Publish delivery observations independently of completed refreshes."""
        await super().async_added_to_hass()
        self.async_on_remove(
            self.coordinator.async_add_delivery_listener(self.async_write_ha_state)
        )

    @property
    def available(self) -> bool:
        """Not until a plan is computed from restored inputs.

        The coordinator's seed predates them (its shared mode is only the
        default cool), so publishing it would show, for a moment on every
        start or reload, a mode MXZ never chose.
        """
        return super().available and self.coordinator.plan_ready

    @property
    def native_value(self) -> str | None:
        """The chosen shared mode."""
        plan = self.coordinator.data
        return plan.state if plan else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        plan = self.coordinator.data
        zones = self.coordinator.room_details()
        data = plan.to_attributes(zones) if plan else {}
        return {
            **{key: data.get(key) for key in _ATTRS},
            **{key: data[key] for key in _OPENING_ATTRS if key in data},
            "zones": zones,
        }
