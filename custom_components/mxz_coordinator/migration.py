"""Bring an entry saved by an older release to the current layout (entry v3.1).

Each step is the one its release ran, kept as it ran; a step never changes what a
stored value means. The entity registry and the stores are not touched: a room's id is
the prefix its entities already carry, so every record is found again where it is.
"""

from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import (
    CONF_IDLE_ACTION,
    CONF_PRIMARY_CLIMATE,
    CONF_PRIMARY_SENSOR,
    CONF_PRIMARY_STAGE,
    CONF_PRIMARY_VANE_HORIZONTAL,
    CONF_PRIMARY_VANE_VERTICAL,
    CONF_ROOMS,
    CONF_SECONDARY_CLIMATE,
    CONF_SECONDARY_SENSOR,
    CONF_SECONDARY_STAGE,
    CONF_SECONDARY_VANE_HORIZONTAL,
    CONF_SECONDARY_VANE_VERTICAL,
    CONF_ZONES,
    IDLE_ACTION_FAN_ONLY,
    ZONE_CLIMATE,
    ZONE_NAME,
    ZONE_SENSOR,
    ZONE_STAGE_SENSOR,
    ZONE_VANE_HORIZONTAL,
    ZONE_VANE_VERTICAL,
)
from .settings import one_home, one_home_v2

_LOGGER = logging.getLogger(__name__)


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Migrate older entries to the current v3.1 shape.

    v1 -> v2: the flat primary/secondary entry becomes the zones list.

    v2.1 -> v2.2: the idle-action default changed from fan_only to
    off_after_dry. An entry that never stored a choice was running fan_only, so
    it is pinned there explicitly; a stored choice is left alone.

    v2.2 -> v2.3: each key moves to its one home (``settings.one_home_v2``): the
    rooms, the drift-alert service and the saved-temperature unit in data,
    every Configure setting in options, each with the value it was read as.
    A flat vane key that still wired a room is folded into that room.

    v2.3 -> v3.1: the zones list becomes the rooms, each stored under its
    permanent id, and the ids in priority order (``settings.one_home``). A
    room's id is the slug its position gave it (primary, secondary, zone_N),
    which every one of its entities' unique_ids already carries, so no registry
    record and no stored room state changes. The major version is what stops an
    older release from loading the entry: it would read a room's identity from
    its position again.

    An entry can reach here below v3 and already hold rooms: one saved from
    Configure or Reconfigure while it was disabled. Those rooms are kept as
    saved: the v1 step builds no zones list beside them, and the v2.3 step
    leaves keys it does not know where they are.

    A major version above 3 is a downgrade from a future release: refused,
    and the entry is left as it is.

    So is an entry below v3 that stores, where its zones list belongs, something
    that is no list. That has no reading as rooms. Written out as v3.1 the
    entry would hold no room, and setup would remove every room's entities.
    Nothing stored (no key, or an empty value) reads as no rooms, as it always
    has.
    """
    if entry.version > 3:
        return False  # downgrade from a future version: bail
    stored = {**entry.data, **entry.options}
    zones = stored.get(CONF_ZONES)
    if entry.version < 3 and CONF_ROOMS not in stored and zones and not isinstance(zones, list):
        _LOGGER.error(
            "The rooms this MXZ Coordinator entry stores are not a list and cannot be "
            "read. The entry was left as it is and no entity was removed."
        )
        return False
    if entry.version == 1:
        data = dict(entry.data)
        if CONF_ZONES not in data and CONF_ROOMS not in data:
            data[CONF_ZONES] = [
                {
                    ZONE_NAME: "Primary",
                    ZONE_CLIMATE: data[CONF_PRIMARY_CLIMATE],
                    ZONE_SENSOR: data[CONF_PRIMARY_SENSOR],
                    ZONE_VANE_VERTICAL: data.get(CONF_PRIMARY_VANE_VERTICAL),
                    ZONE_VANE_HORIZONTAL: data.get(CONF_PRIMARY_VANE_HORIZONTAL),
                    ZONE_STAGE_SENSOR: data.get(CONF_PRIMARY_STAGE),
                },
                {
                    ZONE_NAME: "Secondary",
                    ZONE_CLIMATE: data[CONF_SECONDARY_CLIMATE],
                    ZONE_SENSOR: data[CONF_SECONDARY_SENSOR],
                    ZONE_VANE_VERTICAL: data.get(CONF_SECONDARY_VANE_VERTICAL),
                    ZONE_VANE_HORIZONTAL: data.get(CONF_SECONDARY_VANE_HORIZONTAL),
                    ZONE_STAGE_SENSOR: data.get(CONF_SECONDARY_STAGE),
                },
            ]
        hass.config_entries.async_update_entry(entry, data=data, version=2)
        _LOGGER.info("Migrated MXZ Coordinator entry to the v2 zones format")
    if entry.version == 2 and entry.minor_version < 2:
        data = dict(entry.data)
        options = dict(entry.options)
        if CONF_IDLE_ACTION not in {**data, **options}:
            # Mirror into data as an options save would; write options only
            # when it already holds the config, so an empty-options entry still
            # discloses that it is running from the data mirror.
            data[CONF_IDLE_ACTION] = IDLE_ACTION_FAN_ONLY
            if options:
                options[CONF_IDLE_ACTION] = IDLE_ACTION_FAN_ONLY
            _LOGGER.info(
                "MXZ Coordinator entry had no stored idle action; keeping the "
                "fan_only it was running under (new setups default to "
                "off_after_dry)"
            )
        hass.config_entries.async_update_entry(
            entry, data=data, options=options, minor_version=2
        )
    if entry.version == 2 and entry.minor_version < 3:
        data, options = one_home_v2(entry.data, entry.options)
        hass.config_entries.async_update_entry(
            entry, data=data, options=options, minor_version=3
        )
        _LOGGER.info("Moved each MXZ Coordinator setting to its one store (entry v2.3)")
    if entry.version == 2:
        data, options = one_home(entry.data, entry.options)
        hass.config_entries.async_update_entry(
            entry, data=data, options=options, version=3, minor_version=1
        )
        _LOGGER.info(
            "Gave each MXZ Coordinator room its permanent id (entry v3.1); "
            "no entity or stored value changed"
        )
    return True
