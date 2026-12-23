"""Save a lived-in MXZ install with the real 3.23.0, and write out Home Assistant's .storage.

Run from a checkout of tag v3.23.0, with this file copied into its tests/ directory, on
the newest Home Assistant the suite supports (the committed file was written on 2026.11.2):

    git worktree add /tmp/mxz-3.23.0 v3.23.0
    cp tests/fixtures/migration/gen_ha_storage_saved_by_3_23_0.py /tmp/mxz-3.23.0/tests/
    cd /tmp/mxz-3.23.0 && MXZ_FIXTURE_OUT=$OLDPWD/tests/fixtures/migration/room_ids \
        python -m pytest -p no:cacheprovider -q tests/gen_ha_storage_saved_by_3_23_0.py

It writes ha_storage_saved_by_3_23_0.json: each .storage file of the install under its
key, as Home Assistant's own code serialized it. The portable fixture is then made from
it by the sanitizer, and by nothing else:

    mkdir -p /tmp/mxz-saved/.storage && python3 - <<'SPLIT'
    import json, pathlib
    saved = json.loads(pathlib.Path(
        "tests/fixtures/migration/room_ids/ha_storage_saved_by_3_23_0.json").read_text())
    for key, value in saved.items():
        pathlib.Path("/tmp/mxz-saved/.storage", key).write_text(json.dumps(value))
    SPLIT
    python3 tools/sanitize_registry_fixture.py --in /tmp/mxz-saved \
        --out tests/fixtures/migration/room_ids/sanitized_install_v2_3.json

The install is four rooms set up through the 3.23.0 flows, then used the way an install
is: a dual-setpoint room with a door sensor, a hands-off room, rooms reordered in
Reconfigure (3.23.0 moves every room's registry records to its new place), entities
renamed, named, hidden, disabled, labelled and put in an area, targets and a drift set,
a fan speed held, a door left open, and one stop of Home Assistant.

Every head, sensor, room, area, label, service and token here is invented, and none is a
name the sanitizer writes, so the fixture shows what it replaced. The other integration's
entry carries an invented token the fixture must not contain.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, ClassVar

from homeassistant import config_entries
from homeassistant.components.climate import ClimateEntityFeature, HVACMode
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import label_registry as lr
from homeassistant.helpers import restore_state as rs
from homeassistant.helpers.json import json_dumps
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

from custom_components.mxz_coordinator.const import DOMAIN
from tests.cloud_heads import register
from tests.flow_pages import open_options_page, prefilled, press, setup_tuning, submit
from tests.ha_test import MockConfigEntry, async_fire_time_changed, async_mock_service
from tests.head_entity import HeadEntity
from tests.restart import restart
from tests.test_drive import _recompute

OUT = Path(os.environ["MXZ_FIXTURE_OUT"])
ROOMS = ("Larch", "Juniper Loft", "Alder", "Cedar")
SENSORS = (
    "sensor.larch_air", "sensor.juniper_loft_air", "sensor.alder_air", "sensor.cedar_air",
)
DOOR = "binary_sensor.larch_door"
GRID = "binary_sensor.grove_grid"


class SavedHead(HeadEntity):
    """A local head with one setpoint that shows each write at once."""

    _attr_should_poll = False
    _attr_has_entity_name = False
    _attr_native_temperature_unit = "°F"
    _attr_min_temp = 61
    _attr_max_temp = 88
    _attr_target_temperature_step = 1
    _attr_hvac_modes: ClassVar[list[HVACMode]] = [
        HVACMode.OFF, HVACMode.HEAT, HVACMode.COOL, HVACMode.DRY, HVACMode.FAN_ONLY,
    ]
    _attr_fan_modes: ClassVar[list[str]] = ["auto", "quiet", "low", "medium", "middle", "high"]
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.FAN_MODE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )
    _enable_turn_on_off_backwards_compatibility = False

    def __init__(self, room: str) -> None:
        self._attr_unique_id = f"grove-{room.lower().replace(' ', '-')}"
        self._attr_name = f"{room} head"
        self._attr_hvac_mode = HVACMode.OFF
        self._attr_fan_mode = "auto"
        self._attr_native_target_temperature = 70

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        self._attr_hvac_mode = hvac_mode
        self.async_write_ha_state()

    async def async_set_temperature(self, **kwargs: Any) -> None:
        if "hvac_mode" in kwargs:
            self._attr_hvac_mode = kwargs["hvac_mode"]
        if "temperature" in kwargs:
            self._attr_native_target_temperature = kwargs["temperature"]
        self.async_write_ha_state()

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        self._attr_fan_mode = fan_mode
        self.async_write_ha_state()

    async def async_turn_off(self) -> None:
        await self.async_set_hvac_mode(HVACMode.OFF)


def _room(hass: HomeAssistant, sensor: str, value: float) -> None:
    hass.states.async_set(
        sensor, str(value), {"device_class": "temperature", "unit_of_measurement": "°F"}
    )


async def _household(hass: HomeAssistant) -> list[SavedHead]:
    hass.config.units = US_CUSTOMARY_SYSTEM
    heads = [SavedHead(room) for room in ROOMS]
    await register(hass, {"esphome": heads})
    for sensor, value in zip(SENSORS, (70.0, 69.0, 71.0, 70.0), strict=True):
        _room(hass, sensor, value)
    hass.states.async_set(DOOR, "off", {"device_class": "door"})
    hass.states.async_set(GRID, "off")
    async_mock_service(hass, "notify", "larch_tablet")
    # Another integration's entry, with a credential, beside MXZ's in the same file.
    MockConfigEntry(
        domain="grove_cloud", title="Grove account", data={"token": "FAKE-GROVE-TOKEN"}
    ).add_to_hass(hass)
    return heads


async def _set_up(hass: HomeAssistant, heads: list[str]) -> config_entries.ConfigEntry:
    flow = hass.config_entries.flow
    result = await flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await submit(flow, result, {
        "heads": heads, "entry_title": "Grove unit", "notify_service": "notify.larch_tablet",
    })
    result = await submit(
        flow, result, {f"room_name_{i + 1}": name for i, name in enumerate(ROOMS)}
    )
    assert result["step_id"] == "sensors", result
    result = await submit(flow, result, {f"sensor_{i + 1}": s for i, s in enumerate(SENSORS)})
    result = await setup_tuning(hass, result, {
        "mode_hysteresis": 900, "idle_action": "off", "drift_cooler_by": 2.0,
        "inhibit_entity": GRID, "inhibit_active_state": "on", "inhibit_action": "fan_only",
    })
    assert result["step_id"] == "review", result
    result = await press(flow, result, "finish")
    assert result["type"] == "create_entry", result
    await hass.async_block_till_done()
    return hass.config_entries.async_entries(DOMAIN)[0]


async def _configure(hass: HomeAssistant, entry: config_entries.ConfigEntry) -> None:
    options = hass.config_entries.options
    for page, values in (
        ("room_1", {
            "dual_setpoint": True, "opening_entity": DOOR, "opening_pause_enable": True,
            "opening_open_delay": 30, "floor_low": 50,
        }),
        ("room_2", {"hands_off": True}),
    ):
        result = await open_options_page(hass, entry, page)
        result = await submit(options, result, {**prefilled(result), **values})
        assert result["type"] == "create_entry", result
        await hass.async_block_till_done()


async def _reorder(hass: HomeAssistant, entry: config_entries.ConfigEntry, heads: list[str]) -> None:
    """Alder to the top: 3.23.0 moves each room's registry records to its new place."""
    order = [2, 0, 1, 3]
    flow = hass.config_entries.flow
    result = await flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
    )
    result = await flow.async_configure(
        result["flow_id"],
        {"heads": [heads[i] for i in order], "notify_service": "notify.larch_tablet"},
    )
    assert result["step_id"] == "reconfigure_rooms", result
    result = await flow.async_configure(result["flow_id"], {})
    assert result["step_id"] == "reconfigure_sensors", result
    result = await flow.async_configure(
        result["flow_id"], {f"sensor_{n + 1}": SENSORS[i] for n, i in enumerate(order)}
    )
    assert result["step_id"] == "reconfigure_review", result
    result = await flow.async_configure(result["flow_id"], {"next_step_id": "reconfigure_finish"})
    assert result["reason"] == "reconfigure_successful", result
    await hass.async_block_till_done()
    assert [zone["name"] for zone in entry.data["zones"]] == [ROOMS[i] for i in order]


def _eid(hass: HomeAssistant, entry: config_entries.ConfigEntry, domain: str, key: str) -> str:
    entity_id = er.async_get(hass).async_get_entity_id(domain, DOMAIN, f"{entry.entry_id}_{key}")
    assert entity_id is not None, key
    return entity_id


def _customize(hass: HomeAssistant, entry: config_entries.ConfigEntry) -> None:
    """What a person does in Home Assistant's own settings, by the registries' own calls."""
    area = ar.async_get(hass).async_create("Grove wing")
    label = lr.async_get(hass).async_create("Seasonal")
    devices = dr.async_get(hass)
    device, = dr.async_entries_for_config_entry(devices, entry.entry_id)
    devices.async_update_device(device.id, area_id=area.id, name_by_user="Grove heat pump")
    registry = er.async_get(hass)
    # After the reorder: primary is Alder, secondary Larch, zone_3 Juniper Loft, zone_4 Cedar.
    registry.async_update_entity(
        _eid(hass, entry, "number", "zone_3_target"), new_entity_id="number.loft_setpoint"
    )
    registry.async_update_entity(
        _eid(hass, entry, "climate", "primary_thermostat"),
        name="Alder climate", area_id=area.id, labels={label.label_id},
        aliases=["Alder heat"] if hasattr(er, "COMPUTED_NAME") else {"Alder heat"},
    )
    registry.async_update_entity(_eid(hass, entry, "switch", "secondary_enable"), icon="mdi:star")
    registry.async_update_entity(
        _eid(hass, entry, "switch", "eco_idle"), hidden_by=er.RegistryEntryHider.USER
    )
    registry.async_update_entity(
        _eid(hass, entry, "button", "zone_4_drift_follow_global"),
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    registry.async_update_entity_options(
        _eid(hass, entry, "number", "primary_target"), "number", {"display_precision": 1}
    )


async def _use(
    hass: HomeAssistant, entry: config_entries.ConfigEntry, alder: SavedHead, freezer: Any
) -> None:
    """Targets, a drift, a held fan speed and an open door, with three rooms enabled."""
    async def call(domain: str, service: str, key: str, **data: Any) -> None:
        await hass.services.async_call(
            domain, service, {"entity_id": _eid(hass, entry, domain, key), **data}, blocking=True
        )

    for key in ("coordinator_enable", "primary_enable", "secondary_enable", "zone_3_enable"):
        await call("switch", "turn_on", key)
    await call("number", "set_value", "primary_target", value=72)
    await call("number", "set_value", "secondary_target_low", value=66)
    await call("number", "set_value", "secondary_target_high", value=75)
    await call("number", "set_value", "zone_3_target", value=69)
    await call("number", "set_value", "zone_4_target", value=64)
    await call("number", "set_value", "zone_3_drift", value=2.5)
    # Alder is cold: the house heats, and a person sets its fan to low at the head.
    _room(hass, SENSORS[2], 66.0)
    await _recompute(hass, entry)
    await alder.async_set_fan_mode("low")
    await hass.async_block_till_done()
    await _recompute(hass, entry)
    assert hass.states.get(_eid(hass, entry, "switch", "primary_fan_auto")).state == "off"
    # Larch's door stays open past its delay.
    hass.states.async_set(DOOR, "on", {"device_class": "door"})
    await hass.async_block_till_done()
    freezer.tick(45)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    await _recompute(hass, entry)
    assert entry.runtime_data.openings.state_of("secondary") == "paused"
    assert entry.runtime_data.current_shared_mode == "heat"


def _storage(hass: HomeAssistant, hass_storage: dict[str, Any]) -> dict[str, Any]:
    """Each .storage file under its key: the registries and entries as they serialize now."""
    saved = {}
    for owner in (hass.config_entries, dr.async_get(hass), er.async_get(hass)):
        store = owner._store
        saved[store.key] = {
            "version": store.version, "minor_version": store.minor_version, "key": store.key,
            "data": json.loads(json_dumps(owner._data_to_save())),
        }
    for key, value in hass_storage.items():
        if key == "core.restore_state" or key.startswith(DOMAIN + "."):
            saved[key] = json.loads(json_dumps(value))
    return saved


async def test_save_an_install_with_3_23_0(
    hass: HomeAssistant, hass_storage: dict[str, Any], freezer: Any
) -> None:
    freezer.move_to("2026-11-20 18:00:00+00:00")
    installed = await _household(hass)
    heads = [head.entity_id for head in installed]
    entry = await _set_up(hass, heads)
    assert (entry.version, entry.minor_version) == (2, 3)
    await _configure(hass, entry)
    await _reorder(hass, entry, heads)
    _customize(hass, entry)
    await hass.async_block_till_done()
    await _use(hass, entry, installed[2], freezer)
    # One stop and start: the restore data and every store reach the disk.
    await restart(hass, entry)
    freezer.tick(60)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    await rs.async_get(hass).async_dump_states()
    saved = _storage(hass, hass_storage)
    assert f"{DOMAIN}.{entry.entry_id}.room_state" in saved
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "ha_storage_saved_by_3_23_0.json").write_text(
        json.dumps(saved, indent=1, ensure_ascii=False) + "\n"
    )
