"""MXZ keeps each room's state in its own store, so a crash or a disabled helper changes nothing.

Before this store, targets, enables, the drift override, the dual-setpoint range, the global
switches and the fan hold were kept only in Home Assistant's restore data, which reaches disk
at a stop and every 15 minutes, and which an entity disabled in the registry never reads. Each
test here drives the real integration through its entities and a restart (``tests/restart.py``)
and reads what a person sees: the entities, the plan, and the heads. Rooms, heads and sensors
are invented.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from homeassistant.const import (
    ATTR_RESTORED,
    EVENT_HOMEASSISTANT_FINAL_WRITE,
    STATE_UNAVAILABLE,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_system import METRIC_SYSTEM

from custom_components.mxz_coordinator.const import ZONE_DUAL_SETPOINT, ZONE_HANDS_OFF
from custom_components.mxz_coordinator.room_state import (
    READINGS_SAVE_DELAY,
    SAVED_AT_KEY,
    RoomStateStore,
    _room_state_store,
    async_load_room_state,
)
from tests.ha_test import async_fire_time_changed
from tests.property_rig import Rig, open_rig
from tests.restart import stopped
from tests.room_state_store import forget_room_state, saved_section

# Time for a head to settle, far shorter than restore data's 15-minute dump.
LATER = 2


async def _next_moment(rig: Rig) -> None:
    """The event loop runs what is due now, with no time passing.

    Under the frozen test clock a write scheduled for now waits until time is fired.
    """
    await rig.later(0)


async def _number(rig: Rig, suffix: str, value: float) -> None:
    await rig.hass.services.async_call(
        "number", "set_value", {"entity_id": rig.eid(suffix), "value": value}, blocking=True
    )
    await rig.hass.async_block_till_done()
    await rig.settle()


async def _due_now(rig: Rig) -> None:
    """What is due now runs, with no time passing and no compute of the test's own.

    ``_next_moment`` computes after, which would save whatever the gesture left unsaved.
    """
    async_fire_time_changed(rig.hass, dt_util.utcnow())
    await rig.hass.async_block_till_done()


def _state(rig: Rig, suffix: str) -> str:
    return rig.hass.states.get(rig.eid(suffix)).state


async def _change_target(rig: Rig) -> None:
    await _number(rig, "_primary_target", 74)


def _target_kept(rig: Rig) -> bool:
    return rig.row(0)["target"] == 74 and float(_state(rig, "_primary_target")) == 74


async def _change_drift(rig: Rig) -> None:
    await _number(rig, "_primary_drift", 3)


def _drift_kept(rig: Rig) -> bool:
    return rig.row(0)["drift"] == 3 and rig.hass.states.get(rig.eid("_primary_drift")).attributes["override"]


async def _change_enable(rig: Rig) -> None:
    await rig.switch("_secondary_enable", False)


def _enable_kept(rig: Rig) -> bool:
    return rig.row(1)["enabled"] is False and _state(rig, "_secondary_enable") == "off"


async def _change_eco(rig: Rig) -> None:
    await rig.switch("_eco_idle", True)


def _eco_kept(rig: Rig) -> bool:
    return _state(rig, "_eco_idle") == "on" and rig.coord.eco_idle is True


async def _change_heat_lockout(rig: Rig) -> None:
    await rig.switch("_heat_lockout", True)


def _heat_lockout_kept(rig: Rig) -> bool:
    return _state(rig, "_heat_lockout") == "on" and rig.coord.heat_lockout is True


async def _change_cool_lockout(rig: Rig) -> None:
    await rig.switch("_cool_lockout", True)


def _cool_lockout_kept(rig: Rig) -> bool:
    return _state(rig, "_cool_lockout") == "on" and rig.coord.cool_lockout is True


async def _change_fan(rig: Rig) -> None:
    await rig.person_fan("high", 0)
    assert rig.fan_held(0)


def _fan_kept(rig: Rig) -> bool:
    return rig.fan_held(0) and rig.fan_auto_switch(0) == "off" and rig.heads[0].fan == "high"


async def _change_range(rig: Rig) -> None:
    await _number(rig, "_primary_target_low", 66)


def _range_kept(rig: Rig) -> bool:
    return rig.row(0)["target_low"] == 66 and float(_state(rig, "_primary_target_low")) == 66


CHANGES = {
    "target": (_change_target, _target_kept, None),
    "drift": (_change_drift, _drift_kept, None),
    "enable": (_change_enable, _enable_kept, None),
    "eco": (_change_eco, _eco_kept, None),
    "heat_lockout": (_change_heat_lockout, _heat_lockout_kept, None),
    "cool_lockout": (_change_cool_lockout, _cool_lockout_kept, None),
    "fan_hold": (_change_fan, _fan_kept, None),
    "range": (_change_range, _range_kept, {ZONE_DUAL_SETPOINT: True}),
}


@pytest.mark.parametrize("change", CHANGES)
async def test_a_crash_right_after_a_change_keeps_it(
    hass: HomeAssistant, freezer: Any, change: str
) -> None:
    """The change was made after the last restore data dump, and a crash followed at once."""
    make, kept, room = CHANGES[change]
    rig = await open_rig(hass, freezer, first_room=room)
    try:
        await rig.restart()  # restore data now holds everything from before the change
        await rig.later(1)
        await make(rig)
        assert kept(rig)
        await _next_moment(rig)
        await rig.restart(crash=True)
        assert kept(rig)
    finally:
        await rig.close()


async def _fan_auto_off(rig: Rig) -> None:
    """A person holds the speed boost chose, with the Fan auto switch."""
    await _boost(rig)
    assert rig.fan_auto_switch(0) == "on"


async def _fan_auto_on(rig: Rig) -> None:
    """A person hands a held speed back to boost, with the Fan auto switch."""
    await _change_fan(rig)
    assert rig.fan_auto_switch(0) == "off"


def _fan_auto_off_kept(rig: Rig) -> bool:
    return rig.fan_held(0) and rig.fan_auto_switch(0) == "off" and rig.heads[0].fan != "auto"


def _fan_auto_on_kept(rig: Rig) -> bool:
    return not rig.fan_held(0) and rig.fan_auto_switch(0) == "on"


@pytest.mark.parametrize(
    ("before", "on", "kept"),
    [(_fan_auto_off, False, _fan_auto_off_kept), (_fan_auto_on, True, _fan_auto_on_kept)],
    ids=["off_holds", "on_hands_back"],
)
async def test_a_crash_right_after_a_fan_auto_gesture_keeps_it(
    hass: HomeAssistant, freezer: Any, before: Any, on: bool, kept: Any
) -> None:
    """The switch asks for the debounced refresh, and a refresh has just run, so its own waits.

    In a house a head report or a sensor change runs that refresh. Nothing here refreshes
    after the gesture: what the crash keeps is what the gesture itself saved.
    """
    rig = await open_rig(hass, freezer)
    try:
        await rig.restart()  # restore data now holds everything from before the gesture
        await rig.later(1)
        await before(rig)
        await rig.coord.async_request_refresh()
        await rig.hass.async_block_till_done()
        await rig.hass.services.async_call(
            "switch", "turn_on" if on else "turn_off",
            {"entity_id": rig.eid("_primary_fan_auto")}, blocking=True,
        )
        await rig.hass.async_block_till_done()
        # The plan waits for the refresh; the switch and the fan memory show the gesture now.
        assert rig.fan_auto_switch(0) == ("on" if on else "off")
        assert rig.coord.fan.auto_is_on(rig.coord.zones[0].climate_id) is on
        await _due_now(rig)
        await rig.restart(crash=True)
        assert kept(rig)
    finally:
        await rig.close()


async def test_the_store_says_that_its_fan_records_keep_what_a_head_has_yet_to_show(
    hass: HomeAssistant, freezer: Any
) -> None:
    """A fan record with no list of unshown writes means "none" only when the release that
    wrote it keeps such a list. The store says so at its top, and a start reads that with the
    records. A store without it is an earlier release's, and no store says nothing either."""
    rig = await open_rig(hass, freezer)
    try:
        entry_id = rig.entry.entry_id
        await _next_moment(rig)
        store = _room_state_store(hass, entry_id)
        data = await store.async_load()
        assert data["fan_queues"] is True
        assert (await async_load_room_state(hass, entry_id)).fan_queues is True
        async with stopped(hass, rig.entry):
            store = _room_state_store(hass, entry_id)
            data = await store.async_load()
            del data["fan_queues"]
            await store.async_save(data)
            earlier = await async_load_room_state(hass, entry_id)
            assert earlier.fan_queues is False
            assert earlier.readable and "fan" in earlier.sections
            await forget_room_state(hass, rig.entry)
            assert (await async_load_room_state(hass, entry_id)).fan_queues is False
        # The start is done: this release has written its own store again, and says so.
        await _next_moment(rig)
        assert (await _room_state_store(hass, entry_id).async_load())["fan_queues"] is True
    finally:
        await rig.close()


async def test_a_crash_before_the_write_lands_loses_only_that_change(
    hass: HomeAssistant, freezer: Any
) -> None:
    """The boundary: a change whose write hasn't run yet is lost at a crash, and only it."""
    rig = await open_rig(hass, freezer)
    try:
        await rig.restart()
        await rig.later(1)
        await _change_drift(rig)
        await _next_moment(rig)
        await _change_target(rig)
        await rig.restart(crash=True)
        assert _drift_kept(rig)
        assert rig.row(0)["target"] == 70
    finally:
        await rig.close()


def _disable(rig: Rig, suffix: str) -> None:
    er.async_get(rig.hass).async_update_entity(
        rig.eid(suffix), disabled_by=er.RegistryEntryDisabler.USER
    )


def _not_live(rig: Rig, suffix: str) -> bool:
    """Home Assistant runs no entity for the helper.

    Unloading the entry leaves the registry's placeholder (unavailable, ``restored``) for
    each entity, and a disabled entity is never added again to replace it. Through 2026.10
    the placeholder stays; from 2026.11 the registry removes it when the entity is
    disabled (helpers/entity_registry.py ``sync_restored_state``), so there is no state.
    """
    state = rig.hass.states.get(rig.eid(suffix))
    return state is None or (
        state.state == STATE_UNAVAILABLE and state.attributes.get(ATTR_RESTORED) is True
    )


async def _no_change(rig: Rig) -> None:
    pass


async def _boost(rig: Rig) -> None:
    await rig.temp(0, 76)
    assert rig.heads[0].fan != "auto"
    assert not rig.fan_held(0)


@pytest.mark.parametrize(
    ("suffix", "change", "kept"),
    [
        ("_primary_target", _change_target, lambda rig: rig.row(0)["target"] == 74),
        ("_secondary_enable", _no_change, lambda rig: rig.row(1)["enabled"] is True),
        ("_primary_fan_auto", _change_fan, lambda rig: rig.fan_held(0) and rig.heads[0].fan == "high"),
        ("_primary_fan_auto", _boost, lambda rig: not rig.fan_held(0)),
        ("_eco_idle", _change_eco, lambda rig: rig.coord.eco_idle is True),
        ("_heat_lockout", _change_heat_lockout, lambda rig: rig.coord.heat_lockout is True),
        ("_cool_lockout", _change_cool_lockout, lambda rig: rig.coord.cool_lockout is True),
    ],
    ids=["target", "enable", "fan_hold", "fan_boost", "eco", "heat_lockout", "cool_lockout"],
)
async def test_a_helper_disabled_in_the_registry_changes_no_control(
    hass: HomeAssistant, freezer: Any, suffix: str, change: Any, kept: Any
) -> None:
    """A disabled entity is never added, so it restores nothing; the room runs on as it was."""
    rig = await open_rig(hass, freezer)
    try:
        await change(rig)
        assert not _not_live(rig, suffix)
        async with stopped(hass, rig.entry):
            _disable(rig, suffix)
        await rig.settle()
        assert _not_live(rig, suffix)
        assert kept(rig)
        assert rig.coord.coordinator_enable is True
    finally:
        await rig.close()


async def _target_72(rig: Rig) -> None:
    await _number(rig, "_primary_target", 72)


async def _drift_2(rig: Rig) -> None:
    await _number(rig, "_primary_drift", 2)


async def _range_64_76(rig: Rig) -> None:
    await _number(rig, "_primary_target_low", 64)
    await _number(rig, "_primary_target_high", 76)


@pytest.mark.parametrize(
    ("first_room", "suffix", "change", "after"),
    [
        # Never 72 °C, held to the head's top.
        ({}, "_primary_target", _target_72, {"target": 22}),
        # A difference: scaled, never 2 °C.
        ({}, "_primary_drift", _drift_2, {"drift": 1.125}),
        # One edge offered, so the store's pair decides both (_settle_range): 17.8 and 24.4
        # on the 0.5 °C step, never 64 and 76 °C.
        (
            {ZONE_DUAL_SETPOINT: True},
            "_primary_target_high",
            _range_64_76,
            {"target_low": 18, "target_high": 24.5},
        ),
    ],
    ids=["target", "drift", "range"],
)
async def test_a_helper_disabled_in_the_registry_keeps_its_temperature_across_a_unit_switch(
    hass: HomeAssistant,
    freezer: Any,
    first_room: dict[str, Any],
    suffix: str,
    change: Any,
    after: dict[str, float],
) -> None:
    """The store is the only source here, so its own °F reading must be converted to °C.

    A disabled entity restores nothing, and the entry's saved temperatures don't hold a
    room's target, range or drift: the store's unit is all that tells 72 °F from 72 °C.
    """
    rig = await open_rig(hass, freezer, first_room=first_room)
    try:
        await change(rig)
        async with stopped(hass, rig.entry):
            _disable(rig, suffix)
            hass.config.units = METRIC_SYSTEM
        await rig.settle()
        assert _not_live(rig, suffix)
        zone = rig.coord.zones[0]
        assert {key: getattr(zone, key) for key in after} == after
        assert {key: rig.row(0)[key] for key in after} == after
    finally:
        await rig.close()


async def test_a_disabled_coordinator_switch_keeps_the_coordinator_on(
    hass: HomeAssistant, freezer: Any
) -> None:
    rig = await open_rig(hass, freezer)
    try:
        async with stopped(hass, rig.entry):
            _disable(rig, "_coordinator_enable")
        await rig.settle()
        assert rig.coord.coordinator_enable is True
        assert rig.row(0)["enabled"] is True
    finally:
        await rig.close()


async def test_a_hands_off_room_released_after_the_last_dump_stays_released_after_a_crash(
    hass: HomeAssistant, freezer: Any
) -> None:
    """Released: the room's off landed, so MXZ leaves its head to its person from then on.

    The off lands after the last restore data dump. After the crash the person's own
    change at the head must stand: a room that forgot its release would park it again.
    """
    rig = await open_rig(hass, freezer, first_room={ZONE_HANDS_OFF: True})
    try:
        await rig.later(1)
        rig.heads[0].lags_commands = True
        await rig.switch("_primary_enable", False)
        assert rig.heads[0].unreported_commands  # the off is sent and has not landed
        assert rig.heads[0].mode != "off"
        await rig.restart()
        await rig.later(1)
        while await rig.report_next_command(0):
            pass
        rig.heads[0].lags_commands = False
        await rig.settle()
        assert rig.heads[0].mode == "off"
        await rig.person_mode("heat", 0)
        await rig.later(LATER)
        assert rig.heads[0].mode == "heat"
        writes = len(rig.heads[0].mode_writes)
        await rig.restart(crash=True)
        await rig.later(LATER)
        assert rig.heads[0].mode == "heat"
        assert rig.heads[0].mode_writes[writes:] == []
    finally:
        await rig.close()


async def test_a_disabled_range_number_keeps_the_rooms_whole_range(
    hass: HomeAssistant, freezer: Any
) -> None:
    """With the store, a disabled Cool to number leaves the room's own range, not a seeded one.

    Without a store (an install from before it) the pair is seeded, never half restored:
    tests/test_dual_setpoint.py.
    """
    rig = await open_rig(hass, freezer, first_room={ZONE_DUAL_SETPOINT: True})
    try:
        await _number(rig, "_primary_target_low", 64)
        await _number(rig, "_primary_target_high", 76)
        _disable(rig, "_primary_target_high")
        await rig.reload()
        assert (rig.row(0)["target_low"], rig.row(0)["target_high"]) == (64, 76)
    finally:
        await rig.close()


async def test_an_older_dump_cant_make_a_later_boost_speed_a_hold(
    hass: HomeAssistant, freezer: Any
) -> None:
    """F4 at a crash: restore data holds an older speed, the store the one boost wrote since.

    Without a store, the later speed can't be proven MXZ's and is held, conservatively
    (tests/test_startup_continuity.py, test_older_store_cannot_prove_a_later_rung_is_owned).
    """
    rig = await open_rig(hass, freezer)
    try:
        await rig.temp(0, 73)
        first = rig.heads[0].fan
        await rig.restart()  # restore data holds the speed boost wrote at 73
        await rig.later(1)
        await rig.temp(0, 77)
        assert rig.heads[0].fan not in ("auto", first)
        assert not rig.fan_held(0)
        await _next_moment(rig)
        await rig.restart(crash=True)
        assert not rig.fan_held(0)
        await rig.temp(0, 70)
        assert rig.heads[0].fan == "auto"  # boost still drives it
    finally:
        await rig.close()


async def test_a_reading_alone_is_written_without_moving_saved_at(
    hass: HomeAssistant, hass_storage: dict[str, Any], freezer: Any,
) -> None:
    """A room's last good reading is written when it changes, but ``saved_at``, which a start
    weighs against each entity's restore data, moves only when a value with restore data does."""
    rooms: dict[str, Any] = {"climate.invented": {"target": 70.0, "reading": 69.5}}
    store = RoomStateStore(hass, "invented_entry", "°F")
    store.track(
        "rooms", lambda: {cid: dict(room) for cid, room in rooms.items()},
        stamped=lambda record: {cid: {k: v for k, v in room.items() if k != "reading"} for cid, room in record.items()},
    )
    key = "mxz_coordinator.invented_entry.room_state"

    async def written() -> dict[str, Any]:
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done()
        return hass_storage[key]["data"]

    store.go_live()
    first = await written()
    freezer.tick(timedelta(minutes=5))
    rooms["climate.invented"]["reading"] = 69.0
    store.changed()
    # A reading alone waits READINGS_SAVE_DELAY (review 2, finding 5).
    assert (await written())["rooms"]["climate.invented"]["reading"] == 69.5
    freezer.tick(timedelta(seconds=READINGS_SAVE_DELAY))
    reading = await written()
    assert reading["rooms"]["climate.invented"]["reading"] == 69.0
    assert reading[SAVED_AT_KEY] == pytest.approx(first[SAVED_AT_KEY], abs=1e-6)
    freezer.tick(timedelta(minutes=5))
    rooms["climate.invented"]["target"] = 72.0
    store.changed()
    target = await written()
    assert target[SAVED_AT_KEY] == pytest.approx(first[SAVED_AT_KEY] + 600 + READINGS_SAVE_DELAY, abs=1e-6)
    store.retire()


def _reading_store(hass: HomeAssistant, entry_id: str) -> tuple[RoomStateStore, dict[str, Any]]:
    """A store with one room whose reading alone leaves ``saved_at`` where it is."""
    rooms: dict[str, Any] = {"climate.invented": {"target": 70.0, "reading": 69.5}}
    store = RoomStateStore(hass, entry_id, "°F")
    store.track(
        "rooms", lambda: {cid: dict(room) for cid, room in rooms.items()},
        stamped=lambda record: {cid: {k: v for k, v in room.items() if k != "reading"} for cid, room in record.items()},
    )
    return store, rooms["climate.invented"]


async def _settled(hass: HomeAssistant) -> None:
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()


async def test_readings_alone_are_written_at_most_once_per_delay(
    hass: HomeAssistant, hass_storage: dict[str, Any], freezer: Any,
) -> None:
    """Review 2, finding 5: every reading change asks for a compute, and the reading rides in the
    store's room record, so each one rewrote the whole file. A change of readings alone is now
    written once, ``READINGS_SAVE_DELAY`` after the first, with the newest reading: 20 changes
    10 s apart make no write before then and one at it, and the next 20 the same again."""
    store, room = _reading_store(hass, "invented_entry")
    key = "mxz_coordinator.invented_entry.room_state"
    store.go_live()
    await _settled(hass)
    seen = [hass_storage[key]["data"]]
    for burst in range(2):
        started = dt_util.utcnow()
        for step in range(20):
            freezer.tick(timedelta(seconds=10))
            room["reading"] = round(69.0 - burst - step / 10, 1)
            store.changed()
            await _settled(hass)
            if hass_storage[key]["data"] is not seen[-1]:
                seen.append(hass_storage[key]["data"])
        assert len(seen) == 1 + burst
        freezer.tick(started + timedelta(seconds=10 + READINGS_SAVE_DELAY) - dt_util.utcnow())
        await _settled(hass)
        seen.append(hass_storage[key]["data"])
        assert seen[-1]["rooms"]["climate.invented"]["reading"] == room["reading"]
        assert seen[-1][SAVED_AT_KEY] == pytest.approx(seen[0][SAVED_AT_KEY], abs=1e-6)
    assert len(seen) == 3
    store.retire()


async def test_any_other_change_writes_at_once_with_the_newest_reading(
    hass: HomeAssistant, hass_storage: dict[str, Any], freezer: Any,
) -> None:
    """A change that moves ``saved_at`` is not held back by a reading waiting to be written: it
    is written at once, with that reading, and the next reading alone waits a fresh delay."""
    store, room = _reading_store(hass, "invented_entry")
    key = "mxz_coordinator.invented_entry.room_state"
    store.go_live()
    await _settled(hass)
    room["reading"] = 69.0
    store.changed()
    freezer.tick(timedelta(seconds=10))
    room["target"] = 72.0
    store.changed()
    await _settled(hass)
    assert hass_storage[key]["data"]["rooms"]["climate.invented"] == {"target": 72.0, "reading": 69.0}
    room["reading"] = 68.5
    store.changed()
    freezer.tick(timedelta(seconds=READINGS_SAVE_DELAY - 1))
    await _settled(hass)
    assert hass_storage[key]["data"]["rooms"]["climate.invented"]["reading"] == 69.0
    freezer.tick(timedelta(seconds=1))
    await _settled(hass)
    assert hass_storage[key]["data"]["rooms"]["climate.invented"]["reading"] == 68.5
    store.retire()


async def test_a_reading_the_next_start_decides_on_is_written_at_once_without_moving_saved_at(
    hass: HomeAssistant, hass_storage: dict[str, Any], freezer: Any,
) -> None:
    """A reading alone waits ``READINGS_SAVE_DELAY``, where a crash loses it. The report that
    ends a loss a start held is asked for at once: it is written now, also when another
    reading is already waiting, and ``saved_at`` stays where it was. The next plain reading
    waits again, and asking at once with nothing changed writes nothing."""
    store, room = _reading_store(hass, "invented_entry")
    key = "mxz_coordinator.invented_entry.room_state"
    store.go_live()
    await _settled(hass)
    first = hass_storage[key]["data"]
    freezer.tick(timedelta(seconds=10))
    room["reading"] = 69.0
    store.changed()
    await _settled(hass)
    assert hass_storage[key]["data"] is first
    freezer.tick(timedelta(seconds=10))
    room["reading"] = 68.0
    store.changed(at_once=True)
    await _settled(hass)
    second = hass_storage[key]["data"]
    assert second["rooms"]["climate.invented"]["reading"] == 68.0
    assert second[SAVED_AT_KEY] == pytest.approx(first[SAVED_AT_KEY], abs=1e-6)
    store.changed(at_once=True)
    await _settled(hass)
    assert hass_storage[key]["data"] is second
    room["reading"] = 67.0
    store.changed()
    freezer.tick(timedelta(seconds=READINGS_SAVE_DELAY - 1))
    await _settled(hass)
    assert hass_storage[key]["data"] is second
    freezer.tick(timedelta(seconds=1))
    await _settled(hass)
    assert hass_storage[key]["data"]["rooms"]["climate.invented"]["reading"] == 67.0
    store.retire()


async def test_a_reading_alone_never_pushes_back_a_change_still_on_its_way_to_disk(
    hass: HomeAssistant, hass_storage: dict[str, Any], freezer: Any,
) -> None:
    """A change written at once is still waiting for the loop when a reading alone changes in
    the same moment (a sensor report's compute right after the change's). The reading must not
    move that write ``READINGS_SAVE_DELAY`` later, where a crash would lose the change: the
    write lands at once and carries the reading."""
    store, room = _reading_store(hass, "invented_entry")
    key = "mxz_coordinator.invented_entry.room_state"
    store.go_live()
    await _settled(hass)
    room["target"] = 72.0
    store.changed()
    room["reading"] = 68.0
    store.changed()
    freezer.tick(timedelta(seconds=1))
    await _settled(hass)
    assert hass_storage[key]["data"]["rooms"]["climate.invented"] == {"target": 72.0, "reading": 68.0}
    store.retire()


async def test_a_reading_waiting_to_be_written_is_written_as_home_assistant_stops(
    hass: HomeAssistant, hass_storage: dict[str, Any], freezer: Any,
) -> None:
    """Home Assistant's final write takes a reading still waiting, so a clean restart holds the
    newest one (decision B-hold); only a crash can lose up to ``READINGS_SAVE_DELAY`` of it."""
    store, room = _reading_store(hass, "invented_entry")
    key = "mxz_coordinator.invented_entry.room_state"
    store.go_live()
    await _settled(hass)
    room["reading"] = 67.5
    store.changed()
    await _settled(hass)
    assert hass_storage[key]["data"]["rooms"]["climate.invented"]["reading"] == 69.5
    hass.bus.async_fire(EVENT_HOMEASSISTANT_FINAL_WRITE)
    await hass.async_block_till_done()
    assert hass_storage[key]["data"]["rooms"]["climate.invented"]["reading"] == 67.5
    store.retire()


async def test_a_coordinator_writes_no_store_for_readings_inside_the_delay(
    hass: HomeAssistant, hass_storage: dict[str, Any], freezer: Any,
) -> None:
    """Review 2's measurement on the real integration: 20 reading changes of 0.1 degree, each with
    its compute, wrote the store 19 times. Now none inside the delay, and what a start would read
    holds the newest reading (Home Assistant serves a write still waiting to the next load)."""
    rig = await open_rig(hass, freezer)
    try:
        key = f"mxz_coordinator.{rig.entry.entry_id}.room_state"
        await rig.later(READINGS_SAVE_DELAY)
        before = hass_storage[key]["data"]
        # Readings 0.1 °F apart around the room's target: nothing else changes, no run starts.
        for reading in [70.1, 70.2] * 10:
            await rig.later(11)
            await rig.temp(0, reading)
        assert hass_storage[key]["data"] is before
        assert before["rooms"][rig.heads[0].entity_id]["reading"] == pytest.approx(70.0, abs=1e-6)
        stored = await saved_section(hass, rig.entry, "rooms")
        assert stored[rig.heads[0].entity_id]["reading"] == pytest.approx(70.2, abs=1e-6)
    finally:
        await rig.close()
