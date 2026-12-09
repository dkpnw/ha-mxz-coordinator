"""A rollback to 3.23.0 from a store with the head_write_state section (one-write PR 2).

Run from a copy of tag v3.23.0, with this file copied into its tests/ directory:

    mkdir /tmp/mxz-3.23.0 && git archive v3.23.0 | tar -x -C /tmp/mxz-3.23.0
    cp tests/fixtures/room_state/rollback_check_on_3_23_0.py /tmp/mxz-3.23.0/tests/
    cd /tmp/mxz-3.23.0 && MXZ_FIXTURES=$OLDPWD/tests/fixtures/room_state \\
        python -m pytest -p no:cacheprovider -q tests/rollback_check_on_3_23_0.py

saved_with_head_write_state.json is what gen_saved_with_head_write_state.py left: the room
state store at version 1 with writes in flight in its legacy records and the head_write_state
section. 3.23.0 starts on it once without the section and once with it. Both starts must read
the store (no unreadable-store warning), resume every value, keep the same head write memory,
send the heads the same commands and save the same store, which leaves the section out. Every
head, sensor and window is invented.
"""

from __future__ import annotations

import json
import os
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from homeassistant.const import EVENT_HOMEASSISTANT_START, EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from custom_components.mxz_coordinator.const import DOMAIN
from tests.cloud_heads import register
from tests.ha_test import MockConfigEntry, async_mock_load_restore_state_from_storage
from tests.property_rig import _HEADS, SENSORS, WINDOW, Rig, RigHead
from tests.test_drive import _set_temp

SAVED = json.loads((Path(os.environ["MXZ_FIXTURES"]) / "saved_with_head_write_state.json").read_text())
ENTRY = SAVED["entry"]
STORE = f"{DOMAIN}.{ENTRY['entry_id']}.room_state"
SECTION = "head_write_state"
SEEN: dict[bool, Any] = {}


@pytest.mark.parametrize("with_section", [False, True], ids=["without the section", "with the section"])
async def test_3_23_0_reads_a_store_with_the_head_write_state_section(
    hass: HomeAssistant, freezer: Any, hass_storage: dict, caplog: pytest.LogCaptureFixture, with_section: bool
) -> None:
    freezer.move_to("2026-11-13 19:06:00+00:00")
    hass.config.units = US_CUSTOMARY_SYSTEM
    heads = [RigHead("a"), RigHead("b")]
    await register(hass, {"esphome": heads})
    hass.data[_HEADS] = heads
    for head in heads:
        head.reset()
        head.person_mode(SAVED["heads"][head.entity_id]["state"])
        head.person_fan(SAVED["heads"][head.entity_id]["fan_mode"])
    await _set_temp(hass, SENSORS[0], 70)
    await _set_temp(hass, SENSORS[1], 45)
    hass.states.async_set(WINDOW, "off", {"friendly_name": "Property window"})
    storage = deepcopy(SAVED["storage"])
    assert SECTION in storage[STORE]["data"]
    if not with_section:
        del storage[STORE]["data"][SECTION]
    hass_storage.update(storage)
    await async_mock_load_restore_state_from_storage(hass)
    entry = MockConfigEntry(
        domain=DOMAIN, title=ENTRY["title"], data=ENTRY["data"], options=ENTRY["options"],
        version=ENTRY["version"], minor_version=ENTRY["minor_version"], entry_id=ENTRY["entry_id"],
    )
    entry.add_to_hass(hass)
    entry.created_at = datetime.fromisoformat(ENTRY["created_at"])
    hass.set_state(CoreState.not_running)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    hass.set_state(CoreState.starting)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_START)
    await hass.async_block_till_done()
    hass.set_state(CoreState.running)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()
    rig = Rig(hass, freezer, entry, heads)
    try:
        await rig.later(0)
        assert "room state store can't be read" not in caplog.text
        study, den = rig.row(0), rig.row(1)
        assert (study["target"], study["drift"], study["enabled"]) == (73, 3, True)
        assert rig.fan_held(0)
        assert (den["enabled"], den["target_low"], den["target_high"]) == (False, 65, 77)
        assert rig.coord.floor.record("secondary")["floor_run"]["driven"] >= 121
        assert rig.coord.eco_idle is True and rig.coord.heat_lockout is True
        assert rig.coord.current_shared_mode == "cool"
        # 3.23.0 reads the legacy head write memory the store keeps beside the section.
        memory = rig.coord._head_writes_record()
        assert memory[heads[0].entity_id]["temperature"][-1] == [74.0, 1]
        await rig.later(120)
        stored = deepcopy(hass_storage[STORE])
        assert (stored["version"], stored["minor_version"]) == (1, 1)
        data = stored["data"]
        assert SECTION not in data
        assert set(data) == {
            "saved_at", "unit", "rooms", "switches", "fan", "floor", "mode", "openings", "head_writes",
        }
        data.pop("saved_at")
        seen = {
            "rows": [rig.row(0), rig.row(1)],
            "fan_held": [rig.fan_held(0), rig.fan_held(1)],
            "memory": memory,
            "heads": [
                (head.hvac_mode, head.fan_mode, head.mode_writes, head.fan_writes,
                 head.target_temperature, head.target_temperature_low, head.target_temperature_high)
                for head in heads
            ],
            "saved": data,
        }
        SEEN[with_section] = seen
        if with_section:
            assert seen == SEEN[False]
    finally:
        await rig.close()
