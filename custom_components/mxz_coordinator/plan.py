"""The plan one compute decides, and the attributes it is shown as.

``Plan`` and ``RoomPlan`` are the decision record the apply, the mode's
writeback, the dwell wakeup and the room thermostat read back. Both are frozen:
nothing writes a plan after its compute made it. ``to_attributes`` renders them
as the plan sensor, the room rows and diagnostics show them; key order is part
of what they show (``tests/plan_attributes.json`` records it).

A room's row shows more than the decision. What the compute read from other
controllers and decided with (the room's Dry and door/window state, its start
points and vote basis) is on the plan, each as the dict its controller
rendered then. What other controllers know now, and can change while the
plan stands (whether a fan speed is held, the reasons, the last command's
delivery, the freeze floor, a cloud head's write state), is not: those are
``RoomReports``, read from their owners each time a row is rendered and never
kept, so a row can't show an old copy of them.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .const import zone_slug


@dataclass(frozen=True, slots=True)
class RoomReports:
    """What a room's other controllers report now, for one rendering of its row.

    ``fan_hold``: a fan speed is held (the Fan auto switch is off). ``control_reasons``:
    the current reasons with next steps. ``floor``: the freeze floor and overheat
    ceiling's state. ``delivery``: the last command's progress, a refusal included.
    ``head``: a cloud room's head type, write state and settings (nothing for a local one).
    """

    fan_hold: bool
    control_reasons: list[dict[str, str]]
    floor: dict[str, Any]
    delivery: dict[str, Any]
    head: dict[str, Any]


@dataclass(frozen=True, slots=True)
class RoomPlan:
    """One room's part of a plan, in the order its row shows it."""

    slug: str
    name: str
    demand: str
    engage: str
    # The reading as shown: None when it was rejected (a stale one is shown).
    temp: float | None
    target: float
    # A dual-setpoint room's Heat to and Cool to; None for a single target.
    target_range: tuple[float | None, float | None] | None
    enabled: bool
    drift: float
    drift_heat: float
    drift_cool: float
    start_points: dict[str, Any]
    sensor_health: str
    sensor_age: int | None
    hands_off: str | None
    hands_off_vote: str | None
    vote_status: str
    lost_since: str | None
    vote_basis: dict[str, Any]
    safety_priority: bool
    comfort_priority_entity: str | None
    comfort_priority: float
    comfort_priority_status: str
    floor_low: float | None
    floor_high: float | None
    floor_want: str | None
    dry: dict[str, Any]
    opening: dict[str, Any]
    # The compute found its cloud head out of MXZ's control, so its call did not count
    # (``planner.holds``). Not shown here: the row's ``cloud_status`` says it.
    cloud_out: bool = False
    # Where the room's target came from ("head", "home_assistant", or None while no
    # write is on record) and when (ISO 8601 UTC). Defaults, so a builder that has no
    # record (the simulator) shows none.
    target_source: str | None = None
    target_set_at: str | None = None
    # Leave the head on at target (the room's option) and the mode the plan leaves the room
    # alone in (None while it is not). Shown only for a room with the option.
    leave_alone: bool = False
    left_alone: str | None = None
    # The plan keeps its head in a person's fan_only until the room next runs (planner.keeps_fan_only).
    kept_fan_only: bool = False
    # This compute took the room out of left alone. Not shown. owes_coil_dry reads it for the
    # guard stop's own park; any other park of a room whose option acts reads leave_alone_status.
    left_alone_ended: bool = False
    # Whether the option acts now: "left_alone", "parked" (not left on this compute: running, or
    # parked as without the option), "not_eligible" or "stopped" (by the per-head guard, until
    # the next start), and why for the last two (leave_alone.Ineligible, leave_alone.StopReason).
    leave_alone_status: str | None = None
    leave_alone_reason: str | None = None
    # Finish-first: while this room's call for the other mode waits for a run, the running
    # rooms' names and when the wait cap lets it in (ISO 8601 UTC). Shown only then.
    waiting_for: list[str] | None = None
    waiting_until: str | None = None

    @property
    def dry_state(self) -> str | None:
        """An Allow Dry room's dry state as the row shows it; None for any other room."""
        return self.dry.get("dry")

    @property
    def dry_vote(self) -> str | None:
        """An Allow Dry room's dry vote as the row shows it; None for any other room."""
        return self.dry.get("dry_vote")

    def to_attributes(self, reports: RoomReports) -> dict[str, Any]:
        """The room's row, as the plan sensor shows it: this decision, and around it what
        the room's other controllers report as the row is rendered."""
        return {
            "name": self.name,
            "demand": self.demand,
            "engage": self.engage,
            "temp": self.temp,
            "target": self.target,
            **(
                {"target_low": self.target_range[0], "target_high": self.target_range[1]}
                if self.target_range is not None else {}
            ),
            "target_source": self.target_source,
            "target_set_at": self.target_set_at,
            "enabled": self.enabled,
            "drift": self.drift,
            "drift_heat": self.drift_heat,
            "drift_cool": self.drift_cool,
            **self.start_points,
            "fan_hold": reports.fan_hold,
            "sensor_health": self.sensor_health,
            "sensor_age": self.sensor_age,
            "control_reasons": reports.control_reasons,
            "hands_off": self.hands_off,
            "hands_off_vote": self.hands_off_vote,
            "vote_status": self.vote_status,
            "lost_since": self.lost_since,
            **self.vote_basis,
            "safety_priority": self.safety_priority,
            "comfort_priority_entity": self.comfort_priority_entity,
            "comfort_priority": self.comfort_priority,
            "comfort_priority_status": self.comfort_priority_status,
            "floor_low": self.floor_low,
            "floor_high": self.floor_high,
            **reports.floor,
            "floor_want": self.floor_want,
            **reports.delivery,
            **reports.head,
            **self.dry,
            **self.opening,
            **(
                {
                    "leave_alone": True, "left_alone": self.left_alone,
                    "kept_fan_only": self.kept_fan_only,
                    "leave_alone_status": self.leave_alone_status,
                    "leave_alone_reason": self.leave_alone_reason,
                }
                if self.leave_alone else {}
            ),
            **(
                {"waiting_for": self.waiting_for, "waiting_until": self.waiting_until}
                if self.waiting_for is not None else {}
            ),
        }


@dataclass(frozen=True, slots=True)
class Plan:
    """One compute's decision: the shared mode, why, and each room's part."""

    rooms: list[RoomPlan]
    state: str
    standoff: bool
    mode_by_hands_off: bool
    mode_by_safety: bool
    mode_by_comfort_priority: bool
    mode_by_floor: bool
    sensors_ok: bool
    seconds_since_mode_change: int | None
    mode_change_allowed: bool
    inhibited: bool
    idle_action: str
    # Only an entry with a door/window pause has the list.
    paused_rooms: list[str] | None = field(default=None)
    # This plan turns the shared mode away from a mode a room was left alone in: the
    # write-back stamps the flip (planner.mode_write_back). Not shown.
    left_alone_reversed: bool = False

    def room(self, slug: str) -> RoomPlan | None:
        """The room with this slug, if the plan has it."""
        return next((room for room in self.rooms if room.slug == slug), None)

    def to_attributes(self, zones: list[dict[str, Any]]) -> dict[str, Any]:
        """The plan as the plan sensor and diagnostics show it, around its rooms' rows.

        ``zones``: the rows, from whoever can read each room's current reports
        (``MXZCoordinator.room_rows``); a plan alone cannot render one.
        """
        attributes: dict[str, Any] = {}
        for index, room in enumerate(self.rooms):
            slot = zone_slug(index)
            attributes[f"{slot}_demand"] = room.demand
            attributes[f"{slot}_engage"] = room.engage
            attributes[f"{slot}_temp"] = room.temp
            attributes[f"{slot}_sensor_health"] = room.sensor_health
            attributes[f"{slot}_sensor_age"] = room.sensor_age
        attributes.update(
            {
                "state": self.state,
                "zones": zones,
                "standoff": self.standoff,
                "mode_by_hands_off": self.mode_by_hands_off,
                "mode_by_safety": self.mode_by_safety,
                "mode_by_comfort_priority": self.mode_by_comfort_priority,
                "mode_by_floor": self.mode_by_floor,
                "sensors_ok": self.sensors_ok,
                "seconds_since_mode_change": self.seconds_since_mode_change,
                "mode_change_allowed": self.mode_change_allowed,
                "inhibited": self.inhibited,
                "idle_action": self.idle_action,
            }
        )
        if self.paused_rooms is not None:
            attributes["paused_rooms"] = self.paused_rooms
        return attributes
