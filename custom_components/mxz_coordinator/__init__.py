"""The MXZ Coordinator integration.

A software control layer for Mitsubishi MXZ multi-zone mini-splits (multiple indoor
heads on ONE outdoor unit) that fixes the "idle head starves the other" AUTO deadlock
and gives each room a single Tesla-style comfort target.

This is the config-flow / HACS port of the original YAML package
(``packages/mxz_coordinator.yaml``). Behavior is preserved 1:1; the package's helpers
become integration-owned ``number``/``switch``/``select`` entities and the decision
``template`` sensor + actuator ``script`` + trigger/self-heal ``automation``s become the
``MXZCoordinator`` in ``coordinator.py``.
"""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import entity_registry as er

from .const import (
    CONF_DEMAND_THRESHOLD,
    DOMAIN,
    DUAL_ZONE_ENTITY_SUFFIXES,
    OPENING_ZONE_ENTITY_SUFFIXES,
    PLATFORMS,
    SERVICE_RECOMPUTE,
    SERVICE_STEP_TARGET,
    ZONE_ENTITY_SUFFIXES,
)
from .coordinator import (
    MXZCoordinator,
    async_keep_saved_temps_in_unit,
    async_load_mode_records,
    async_remove_last_mode_change,
)
from .issues import async_clear_entry_issues, async_start_repair_monitor
from .migration import async_migrate_entry
from .openings import async_load_openings, async_remove_openings
from .resume import SECTION_MODE, SECTION_OPENINGS
from .room_ids import ordered_rooms
from .room_state import async_load_room_state, async_remove_room_state
from .settings import entry_config

_LOGGER = logging.getLogger(__name__)

# Home Assistant calls the migration by this name on the integration itself (migration.py).
__all__ = ["async_migrate_entry"]

# Typed config entry: the coordinator lives on entry.runtime_data.
MXZConfigEntry = ConfigEntry[MXZCoordinator]

# The states in which an entry has nothing set up: no thermostat to take step_target and no
# coordinator to answer recompute. Its next setup registers whichever action is missing.
_NOTHING_SET_UP = (
    ConfigEntryState.NOT_LOADED,
    ConfigEntryState.SETUP_ERROR,
    ConfigEntryState.SETUP_RETRY,
    ConfigEntryState.MIGRATION_ERROR,
)


async def async_setup_entry(hass: HomeAssistant, entry: MXZConfigEntry) -> bool:
    """Set up MXZ Coordinator from a config entry."""
    # Visibility: options carry the settings. If options is empty yet data
    # holds settings (written there by something other than MXZ since the v2.3
    # migration), they are read from data (settings.entry_config); disclose that
    # source. The stored record does not establish why options are empty.
    if not entry.options and CONF_DEMAND_THRESHOLD in entry.data:
        _LOGGER.warning(
            "MXZ Coordinator options are empty but the data mirror has the config; "
            "using the mirror. Review and save Configure to repopulate options."
        )

    async_keep_saved_temps_in_unit(hass, entry)

    # Each room's state (room_state.py), read before the first plan is
    # computed: the last real cool/heat change, so a reload or restart
    # continues its hold instead of starting a new one, the shared mode as last
    # written, each room's door/window pause, and every room's values. The mode
    # and door/window records come from their own files while those are kept.
    saved = await async_load_room_state(hass, entry.entry_id)
    record, wait = await async_load_mode_records(hass, entry.entry_id, saved.section(SECTION_MODE))
    coordinator = MXZCoordinator(
        hass,
        entry,
        record,
        await async_load_openings(hass, entry.entry_id, saved.section(SECTION_OPENINGS)),
        saved,
        wait,
    )
    entry.runtime_data = coordinator
    coordinator.observe_inputs()

    # A reconfigure can shrink the zone list; prune registry entities from
    # dropped zones so they don't linger as unavailable ghosts.
    _async_prune_stale_entities(hass, entry, coordinator)

    # Build the helper entities first; each takes its restore data where that
    # is newer than the store, so the coordinator must not start applying until
    # they exist. The kill-switch defaults OFF, so with nothing stored the
    # first refresh is a safe no-op regardless.
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    await coordinator.async_setup()

    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    _async_register_recompute_service(hass)
    async_start_repair_monitor(hass, entry, coordinator)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: MXZConfigEntry) -> bool:
    """Unload a config entry."""
    coordinator: MXZCoordinator = entry.runtime_data
    await coordinator.async_shutdown_listeners()
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)

    # Drop the shared services once no entry has anything set up. The climate platform
    # registers step_target again when an entry is next set up.
    if unload_ok and not _other_entries_set_up(hass, entry):
        for service in (SERVICE_RECOMPUTE, SERVICE_STEP_TARGET):
            hass.services.async_remove(DOMAIN, service)
    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: MXZConfigEntry) -> None:
    """Delete what the entry kept: its room state, mode-change and door/window records, and its issues."""
    await async_remove_room_state(hass, entry.entry_id)
    await async_remove_last_mode_change(hass, entry.entry_id)
    await async_remove_openings(hass, entry.entry_id)
    async_clear_entry_issues(hass, entry.entry_id)


async def _async_options_updated(hass: HomeAssistant, entry: MXZConfigEntry) -> None:
    """Reload the entry when its options (tunable constants) change.

    A save that only switches rooms to or from a dual setpoint is applied in
    place instead, so each room thermostat stays available while its features
    change (HomeKit rebuilds an accessory on a feature change only then). A
    save that mixes that switch with anything else reloads, as every other
    change does. A room whose Dry the save ends (Allow Dry mode turned off)
    is told so first, while this coordinator still knows it was in Dry.
    """
    if await entry.runtime_data.async_switch_dual_in_place():
        return
    entry.runtime_data.dry.option_turned_off(ordered_rooms(entry_config(entry)))
    await hass.config_entries.async_reload(entry.entry_id)


def _other_entries_set_up(hass: HomeAssistant, entry: MXZConfigEntry) -> bool:
    """Return True while any OTHER entry of this domain is loaded, being set up or being unloaded.

    One being set up may have its thermostats already: they found step_target registered and
    did not register it again, so removing it now would leave that entry without it. One
    being unloaded asks this question in its turn, when it is done.
    """
    return any(
        e.entry_id != entry.entry_id and e.state not in _NOTHING_SET_UP
        for e in hass.config_entries.async_entries(DOMAIN)
    )


def _async_prune_stale_entities(
    hass: HomeAssistant, entry: MXZConfigEntry, coordinator: MXZCoordinator
) -> None:
    """Remove registry entities this entry no longer provides.

    A dropped room's, and a dual-setpoint room's heat-to and cool-to numbers
    once that room is switched back to one target.
    """
    valid = {f"{entry.entry_id}_{key}" for key in (
        "coordinator_enable", "eco_idle", "heat_lockout", "cool_lockout",
        "shared_mode", "plan",
    )}
    # Every per-zone suffix the platforms register (ZONE_ENTITY_SUFFIXES, whose
    # comment records what a missing suffix costs). A record outside this set
    # belongs to a room this entry no longer has: a dropped room, or one a
    # release before entry v3.1 left parked by a reorder it never finished.
    for zone in coordinator.zones:
        for suffix in (
            *ZONE_ENTITY_SUFFIXES,
            *(DUAL_ZONE_ENTITY_SUFFIXES if zone.dual else ()),
            *(OPENING_ZONE_ENTITY_SUFFIXES if zone.opening_active else ()),
        ):
            valid.add(f"{entry.entry_id}_{zone.room_id}_{suffix}")
    registry = er.async_get(hass)
    for entity in er.async_entries_for_config_entry(registry, entry.entry_id):
        if entity.unique_id not in valid:
            _LOGGER.info("Pruning stale entity %s (no longer provided)", entity.entity_id)
            registry.async_remove(entity.entity_id)


def _async_register_recompute_service(hass: HomeAssistant) -> None:
    """Register the domain-wide ``mxz_coordinator.recompute`` service once."""
    if hass.services.has_service(DOMAIN, SERVICE_RECOMPUTE):
        return

    async def _handle_recompute(call: ServiceCall) -> None:
        """Force every loaded coordinator to recompute and re-apply now."""
        for entry in hass.config_entries.async_loaded_entries(DOMAIN):
            coordinator: MXZCoordinator = entry.runtime_data
            await coordinator.async_request_refresh()

    hass.services.async_register(DOMAIN, SERVICE_RECOMPUTE, _handle_recompute)
