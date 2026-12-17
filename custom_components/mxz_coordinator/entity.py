"""Shared base for MXZ Coordinator entities (device grouping + unique ids)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity

from .const import DOMAIN
from .coordinator import MXZCoordinator, Zone
from .last_change import BY_AUTOMATION, BY_PERSON
from .room_request import RoomRequest

if TYPE_CHECKING:
    from datetime import datetime

    from homeassistant.core import Context, State


def requested_by(context: Context | None) -> str | None:
    """Who a service call's context says asked, where it says.

    A user: a signed-in person's own action, a script they ran included. A parent and no
    user: what Home Assistant gives an automation or script that another change set off. A
    context with neither (a time-triggered automation, Apple Home, a bare service call) could
    be anyone's, so it is None and never a guess.
    """
    if context is None:
        return None
    if context.user_id is not None:
        return BY_PERSON
    return BY_AUTOMATION if context.parent_id is not None else None


class MXZEntity(Entity):
    """Base: groups every helper under one device and names it via translations."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    # How many times Home Assistant has added this object. A restart and a
    # config entry reload build new objects, so they are always on their
    # first add. HA adds the SAME object again only when its entity ID is
    # changed and it removes and re-adds the entity to rename it, which it
    # does for MXZ on every release up to 2027.11.
    _adds = 0

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._adds += 1

    async def _async_request_room(self, zone: Zone, request: RoomRequest) -> None:
        """Hand the coordinator one request for a room, with who asked as this call's
        context says it (Home Assistant sets the context before it calls the entity)."""
        await self.coordinator.async_request_room(zone, request, by=requested_by(self._context))

    @property
    def _readded(self) -> bool:
        """True on the re-add of a rename: this object, and its room, never stopped.

        Its values and the coordinator's memory are current, so the add hooks
        restore and seed nothing; restored data could only be older (or, on HA
        before 2026.11, missing under the new ID), and seeding as restored
        would act as an HA start. They still register their listeners, which
        the removal unsubscribed.
        """
        return self._adds > 1

    def _restored_state_is_stale(self, last_state: State | None) -> bool:
        """True if a restored state predates this config entry.

        HA keeps restore data for removed entities ~7 days. When an entry is
        deleted and re-added, the new entities reuse the old entity ids and
        would resurrect the PREVIOUS install's values (#7) — stale targets, or
        worse, a stale kill-switch ON. A restore older than the entry's own
        creation belongs to a previous incarnation and must be ignored.
        """
        created = self.coordinator.config_entry.created_at
        return (
            last_state is not None
            and created is not None
            and last_state.last_updated < created
        )

    def _recorded_at(self, last_state: State | None) -> datetime | None:
        """When a usable restore record was last updated; None for none, or a stale one."""
        if last_state is None or self._restored_state_is_stale(last_state):
            return None
        return last_state.last_updated

    def __init__(self, coordinator: MXZCoordinator, key: str) -> None:
        self.coordinator = coordinator
        entry_id = coordinator.config_entry.entry_id
        self._attr_unique_id = f"{entry_id}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry_id)},
            name="MXZ Coordinator",
            manufacturer="MXZ Coordinator",
            model="Multi-zone mini-split coordinator",
            # "Visit" link on the device page -> the docs, incl. the Removing
            # section (the device intentionally has no Delete button — the
            # config entry is the removal handle; see issue #5).
            configuration_url="https://github.com/dkpnw/ha-mxz-coordinator#removing",
        )
