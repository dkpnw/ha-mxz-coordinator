"""Registration, restart, refusal and diagnostics on the coordinator write path."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from homeassistant.components.climate import HVACMode
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import restore_state as rs
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_system import METRIC_SYSTEM, US_CUSTOMARY_SYSTEM

from custom_components.mxz_coordinator import coordinator
from custom_components.mxz_coordinator.const import (
    ADOPT_DELAY,
    HEAD_TYPE_CLOUD,
    ZONE_ALLOW_DRY,
    ZONE_HEAD_TYPE,
)
from custom_components.mxz_coordinator.grid import Grid
from custom_components.mxz_coordinator.head_writes import (
    EXTERNAL,
    HeadWriteState,
    issue_or_extend_pending,
    write_state_record,
    write_states_of,
)
from custom_components.mxz_coordinator.parked_setpoint import ECHO_TIMEOUT
from custom_components.mxz_coordinator.switch import FanHoldRestoreData
from tests.clocks import pass_time, time_approx
from tests.cloud_heads import (
    COMFORT,
    MELCLOUD,
    SENSORS,
    ComfortHead,
    MelcloudHead,
    past_startup,
    past_window,
    recompute,
    register,
    set_room,
    setup_rooms,
)
from tests.peek import armed, cloud_record, debug_view
from tests.property_rig import SENSORS as RIG_SENSORS
from tests.property_rig import TARGET, Rig, open_rig
from tests.restart import restart, stopped
from tests.restore_store import replace_stored_state
from tests.test_drive import _eid, _set_target, _set_temp
from tests.test_fan_lag_memory import _lagging_walk
from tests.test_parked_setpoint import (
    COLD,
    FailsTheNextHeatHead,
    RefusesRunsWhileUnknownHead,
    _house,
    _memory,
    _wall,
)
from tests.test_vane_kick import _bounded, _retire, _setup_kickable, _start_blocked_kick

F = "°F"
PLAIN = Grid(system_unit=F, target_step=1.0, clamp_min=59.0, clamp_max=88.0)
WALL = 1_800_000_000.0

def shows(
    mode: str | None = None, temperature: float | None = None, *,
    low: float | None = None, high: float | None = None, fan: str | None = None,
) -> dict[str, Any]:
    return {
        "hvac_mode": mode, "temperature": temperature,
        "target_temp_low": low, "target_temp_high": high, "fan": fan,
    }


def issue(
    state: HeadWriteState, payload: dict[str, Any], shown: dict[str, Any], *, at: float = 0.0,
    kind: str = "delivery",
) -> None:
    issue_or_extend_pending(state, payload, shown=shown, grid=PLAIN, kind=kind, now=at, now_wall=WALL + at)


HOT = TARGET + 5
HELD = ADOPT_DELAY + 1


async def _hot(hass: HomeAssistant, freezer: Any) -> Rig:
    rig = await open_rig(hass, freezer, temps=(HOT, TARGET))
    assert rig.heads[0].mode == "cool"
    return rig


def _record(rig: Rig) -> HeadWriteState:
    return write_states_of(rig.coord)[rig.heads[0].entity_id]


def _target(rig: Rig) -> float:
    return float(rig.hass.states.get(rig.eid("_primary_target")).state)


async def test_a_call_waits_in_the_record_until_the_head_shows_it(hass: HomeAssistant, freezer: Any) -> None:
    rig = await open_rig(hass, freezer)
    head = rig.heads[0]
    head.lags_commands = True
    try:
        await rig.temp(0, HOT)

        pending = _record(rig).pending
        assert pending is not None
        assert {name: pending.written[name] for name in pending.unconfirmed} == {
            "hvac_mode": "cool", "target_temp_low": TARGET - 2, "target_temp_high": TARGET,
        }
        assert head.mode == "fan_only"

        while await rig.report_next_command():
            pass

        record = _record(rig)
        assert record.pending is None
        assert (record.confirmed.hvac_mode, record.confirmed.target_temp_low, record.confirmed.target_temp_high) == (
            "cool", TARGET - 2, TARGET,
        )
    finally:
        await rig.close()


async def test_a_refused_call_is_kept_as_refused_in_the_record(hass: HomeAssistant, freezer: Any) -> None:
    rig = await open_rig(hass, freezer)
    head = rig.heads[0]

    async def refuse(**kwargs: Any) -> None:
        raise HomeAssistantError("invented refusal")

    head.async_set_temperature = refuse  # type: ignore[method-assign]
    try:
        await rig.temp(0, HOT)

        record = _record(rig)
        assert head.mode == "fan_only"
        assert record.pending is None
        assert {name: [kept[0] for kept in entries] for name, entries in record.refused.items()} == {
            "hvac_mode": ["cool"], "target_temp_low": [TARGET - 2], "target_temp_high": [TARGET],
        }
    finally:
        await rig.close()


async def test_a_change_the_adopt_hold_takes_is_pressed_into_the_record(
    hass: HomeAssistant, freezer: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The record takes a person's change once the hold adopts it, not when it is first seen. The
    room cools, so the hold adopts the head's high setpoint alone."""
    rig = await _hot(hass, freezer)
    pressed: list[tuple[tuple[str, ...], tuple[Any, Any], tuple[Any, Any]]] = []
    real = coordinator.mark_pressed

    def mark_pressed(state: HeadWriteState, names: Any, reading: Any, grid: Any) -> bool:
        before = (state.confirmed.target_temp_low, state.confirmed.target_temp_high)
        changed = real(state, names, reading, grid)
        pressed.append((tuple(sorted(names)), before, (state.confirmed.target_temp_low, state.confirmed.target_temp_high)))
        return changed

    monkeypatch.setattr(coordinator, "mark_pressed", mark_pressed)
    try:
        rig.heads[0].person_setpoint(low=60.0, high=78.0)
        await hass.async_block_till_done()
        await rig.settle()
        assert pressed == []
        assert (_record(rig).confirmed.target_temp_low, _record(rig).confirmed.target_temp_high) == (TARGET - 2, TARGET)

        await rig.later(HELD)

        assert _target(rig) == 78.0
        assert pressed == [(("target_temp_high",), (TARGET - 2, TARGET), (TARGET - 2, 78.0))]
    finally:
        await rig.close()


async def test_a_restart_takes_the_call_in_flight_back_into_the_record(hass: HomeAssistant, freezer: Any) -> None:
    rig = await open_rig(hass, freezer)
    head = rig.heads[0]
    head.lags_commands = True
    try:
        await rig.temp(0, HOT)
        assert _record(rig).pending is not None
        freezer.tick(timedelta(seconds=20))

        await rig.restart()

        pending = _record(rig).pending
        assert pending is not None
        assert pending.from_restart is True
        assert {name: pending.written[name] for name in pending.unconfirmed} == {
            "hvac_mode": "cool", "target_temp_low": TARGET - 2, "target_temp_high": TARGET,
        }
    finally:
        await rig.close()


async def test_a_restart_with_nothing_in_flight_starts_a_record_with_nothing_in_flight(
    hass: HomeAssistant, freezer: Any,
) -> None:
    rig = await _hot(hass, freezer)
    try:
        await rig.restart()

        record = _record(rig)
        assert record.pending is None
        assert (record.confirmed.hvac_mode, record.confirmed.target_temp_low, record.confirmed.target_temp_high) == (
            "cool", TARGET - 2, TARGET,
        )
    finally:
        await rig.close()


async def test_a_cloud_batch_moves_the_records_confirm_window(hass: HomeAssistant) -> None:
    hass.config.units = US_CUSTOMARY_SYSTEM
    head = ComfortHead("a")
    await register(hass, {COMFORT: [head]})
    entry = await setup_rooms(hass, [(head, {ZONE_HEAD_TYPE: HEAD_TYPE_CLOUD})], temps=(70.0,))
    coord = entry.runtime_data
    window = write_states_of(coord)[head.entity_id].cloud
    assert window is not None
    assert window.startup is True
    started = window.window_until

    await past_startup(hass, entry)
    await set_room(hass, SENSORS[0], 75.0)
    await recompute(hass, entry)

    sent = [call for call in head.received if call[0] == "set_hvac_mode"]
    assert sent
    window = write_states_of(coord)[head.entity_id].cloud
    transport = cloud_record(coord, head.entity_id)
    assert window is not None
    assert window.startup is False
    assert window.window_until > started
    assert window.window_until == time_approx(transport.last_batch + transport.confirm_wait)
    assert window.intent is not None
    assert window.intent[0] == sent[-1][1]["hvac_mode"]
    assert await hass.config_entries.async_remove(entry.entry_id)


async def test_a_cloud_batch_shown_after_its_confirm_wait_is_still_mxzs(
    hass: HomeAssistant,
) -> None:
    """Both records recognize the delayed batch after the wait."""
    hass.config.units = METRIC_SYSTEM
    head = MelcloudHead("a", mode="fan_only")
    await register(hass, {MELCLOUD: [head]})
    entry = await setup_rooms(hass, [(head, {ZONE_HEAD_TYPE: HEAD_TYPE_CLOUD})], temps=(18.0,))
    coord = entry.runtime_data
    await past_startup(hass, entry)
    assert head.device["mode"] == "heat"
    assert hass.states.get(head.entity_id).state == "fan_only"

    pass_time(coord, cloud_record(coord, head.entity_id).confirm_wait + 1.0)
    head.poll()
    await hass.async_block_till_done()

    assert write_states_of(coord)[head.entity_id].confirmed.hvac_mode == "heat"
    assert not armed(coord, "heal", (head.entity_id, "adopt"))
    assert await hass.config_entries.async_remove(entry.entry_id)


async def _comfort(hass: HomeAssistant) -> tuple[ComfortHead, Any]:
    """A cloud head in a room at 70 °F, past its start's confirm wait and its first batch's, so
    the next batch can go out at once; nothing it was sent so far is kept in ``received``."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    head = ComfortHead("a")
    await register(hass, {COMFORT: [head]})
    entry = await setup_rooms(hass, [(head, {ZONE_HEAD_TYPE: HEAD_TYPE_CLOUD})], temps=(70.0,))
    await past_startup(hass, entry)
    past_window(entry, head.entity_id)
    await recompute(hass, entry)
    head.received.clear()
    return head, entry


async def test_a_cloud_heads_confirmation_confirms_the_records_window_too(hass: HomeAssistant) -> None:
    """After the wait, the next compute confirms a batch that landed at once."""
    head, entry = await _comfort(hass)
    coord = entry.runtime_data
    await set_room(hass, SENSORS[0], 75.0)
    await recompute(hass, entry)
    assert write_states_of(coord)[head.entity_id].cloud.confirmed is False

    past_window(entry, head.entity_id)
    await recompute(hass, entry)

    window = write_states_of(coord)[head.entity_id].cloud
    assert window.confirmed is True
    assert window.confirmed_at is not None
    assert await hass.config_entries.async_remove(entry.entry_id)


async def test_a_cloud_heads_refused_batch_leaves_the_records_window_waiting_on_nothing(
    hass: HomeAssistant,
) -> None:
    """A refusal clears intent while the stale report window remains open."""
    head, entry = await _comfort(hass)
    coord = entry.runtime_data

    async def refuse(hvac_mode: Any) -> None:
        head.received.append(("set_hvac_mode", {"hvac_mode": hvac_mode}))
        raise HomeAssistantError("invented cloud refusal")

    head.async_set_hvac_mode = refuse  # type: ignore[method-assign]
    await set_room(hass, SENSORS[0], 75.0)
    await recompute(hass, entry)

    assert [call[0] for call in head.received] == ["set_hvac_mode"]
    window = write_states_of(coord)[head.entity_id].cloud
    assert window is not None
    assert window.intent is None
    assert window.startup is False and window.pending(coord.clock())
    assert await hass.config_entries.async_remove(entry.entry_id)


async def test_a_write_that_landed_while_mxz_was_down_is_confirmed_by_the_start_look(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """A lagging head is sent cool and its setpoints once, and shows them only while the entry
    is unloaded. The start finds the head showing the write: the record's start look confirms
    its mode, so the mode is no longer in flight and what MXZ last saw is cool."""
    rig = await open_rig(hass, freezer)
    head = rig.heads[0]
    head.lags_commands = True
    try:
        await _set_temp(hass, RIG_SENSORS[0], HOT)
        await hass.async_block_till_done()
        assert len(head.unreported_commands) == 1
        pending = _record(rig).pending
        assert pending is not None
        written = {name: pending.written[name] for name in pending.unconfirmed}
        assert written == {"hvac_mode": "cool", "target_temp_low": TARGET - 2, "target_temp_high": TARGET}

        assert await hass.config_entries.async_unload(rig.entry.entry_id)
        await hass.async_block_till_done()
        while head.report_next_command():
            await hass.async_block_till_done()
        assert await hass.config_entries.async_setup(rig.entry.entry_id)
        await hass.async_block_till_done()

        record = _record(rig)
        assert record.confirmed.hvac_mode == "cool"
        assert record.pending is None or "hvac_mode" not in record.pending.unconfirmed
    finally:
        await rig.close()


async def test_a_start_with_the_write_not_yet_shown_keeps_it_in_flight(hass: HomeAssistant, freezer: Any) -> None:
    """The start look's negative: the head shows nothing of the write across the reload, so the
    write is still in flight after the start."""
    rig = await open_rig(hass, freezer)
    head = rig.heads[0]
    head.lags_commands = True
    try:
        await _set_temp(hass, RIG_SENSORS[0], HOT)
        await hass.async_block_till_done()
        assert len(head.unreported_commands) == 1
        assert await hass.config_entries.async_unload(rig.entry.entry_id)
        await hass.async_block_till_done()
        assert await hass.config_entries.async_setup(rig.entry.entry_id)
        await hass.async_block_till_done()

        record = _record(rig)
        assert record.confirmed.hvac_mode == "fan_only"
        assert record.pending is not None
        assert record.pending.from_restart is True
        assert record.pending.written["hvac_mode"] == "cool"
        assert "hvac_mode" in record.pending.unconfirmed
    finally:
        await rig.close()


@pytest.mark.parametrize("look", [True, False], ids=["with_the_start_look", "without_it"])
async def test_a_start_look_recognizes_the_setpoint_shown_during_reload(
    hass: HomeAssistant, freezer: Any, monkeypatch: pytest.MonkeyPatch, look: bool,
) -> None:
    """Without startup reconciliation the same report becomes an external change."""
    if not look:
        monkeypatch.setattr(coordinator, "reconcile_startup", lambda *_args, **_kwargs: False)
    head = FailsTheNextHeatHead("a")
    house = await _house(hass, freezer, head=head)
    head.fail_next = "lose"
    await set_room(hass, SENSORS[0], 68.5)
    await house.recompute()
    assert _memory(house)[-1] == [70.0, 1]
    assert await hass.config_entries.async_unload(house.entry.entry_id)
    await hass.async_block_till_done()
    head._attr_hvac_mode = HVACMode.HEAT
    head._attr_native_target_temperature = 21.0
    head.async_write_ha_state()
    await set_room(hass, SENSORS[0], 70.5)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_setup(house.entry.entry_id)
    await hass.async_block_till_done()
    assert house.shows() == ("off", None)
    await house.later(ECHO_TIMEOUT + 5)
    assert _memory(house) == ([[69.8, 0]] if look else [])
    seen = []
    read = house.coord._read_report

    def observe(*args):
        result = read(*args)
        seen.append(result.field_actors.get("temperature"))
        return result

    monkeypatch.setattr(house.coord, "_read_report", observe)
    await _wall(house, 21.0)
    assert seen and (seen[0] == EXTERNAL) is not look


@pytest.mark.parametrize("off_too", [False, True])
async def test_a_call_refused_while_the_head_shows_nothing_and_shown_past_its_wait_is_a_local_expiry(
    hass: HomeAssistant, freezer: Any, off_too: bool, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Heat arriving after a refusal expires is an external change."""
    head = RefusesRunsWhileUnknownHead("a")
    house = await _house(hass, freezer, head=head)
    await house.later(ECHO_TIMEOUT + 5)
    # The jump may or may not have run out Home Assistant's request cooldown. Out of it, the
    # report of ``unknown`` would compute at once, while the room is satisfied, and send off
    # (refused) before heat, so heat would not go into an empty memory. A request now starts
    # the cooldown either way, and the plan computed next is the cold room's.
    await house.coord.async_request_refresh()
    await hass.async_block_till_done()
    assert house.coord._debounced_refresh._timer_task is not None
    head._attr_hvac_mode = None
    head.async_write_ha_state()
    await hass.async_block_till_done()
    sent = len(head.received)
    await set_room(hass, SENSORS[0], COLD)
    await house.recompute()
    if off_too:
        await _set_target(hass, house.eid("_primary_target"), 64.0)
        await house.recompute()
    calls = [data.get("hvac_mode") for _name, data in head.received[sent:]]
    assert list(dict.fromkeys(calls)) == (["heat", "off"] if off_too else ["heat"])  # retries aside
    assert head.refused == len(calls)
    await house.later(ECHO_TIMEOUT + 5)
    seen = []
    read = house.coord._read_report

    def observe(*args):
        result = read(*args)
        seen.append(result.field_actors.get("hvac_mode"))
        return result

    monkeypatch.setattr(house.coord, "_read_report", observe)

    head._attr_hvac_mode = HVACMode.HEAT
    head.async_write_ha_state()
    await hass.async_block_till_done()

    assert seen[0] == EXTERNAL



# What a start takes back into the record, read at its start look (``reconcile_startup``): the
# record the store rebuilt (``resumed_write_state``), whether the fan hold holds the fan, and
# what the look left. PR 4 makes these decide.


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> list[tuple[HeadWriteState, bool, Any, Any]]:
    """Each start look of the test: the head's record, whether the fan was held, and its write in
    flight before and after the look."""
    looks: list[tuple[HeadWriteState, bool, Any, Any]] = []
    real = coordinator.reconcile_startup

    def spy(state: HeadWriteState, reading: Any, grid: Any, *, held: bool, **kwargs: Any) -> bool:
        before = state.pending
        changed = real(state, reading, grid, held=held, **kwargs)
        looks.append((state, held, before, state.pending))
        return changed

    monkeypatch.setattr(coordinator, "reconcile_startup", spy)
    return looks


def _look(looks: list[tuple[HeadWriteState, bool, Any, Any]], coord: Any, climate_id: str) -> tuple[bool, Any, Any]:
    """The one start look of this head's record: whether its fan was held, and its write in
    flight before and after."""
    record = write_states_of(coord)[climate_id]
    (found,) = [(held, before, after) for state, held, before, after in looks if state is record]
    return found


async def test_a_start_keeps_a_fan_speed_in_flight_while_fan_auto_drives_the_fan(
    hass: HomeAssistant, freezer: Any, started: list[tuple[HeadWriteState, bool, Any, Any]],
) -> None:
    """A lagging head shows high with medium and low written after it, and MXZ restarts. The fan
    record kept the speeds still to show, so the record restored low in flight, from the fan
    record's last speed. Fan auto is on, so the start look keeps it in flight; a local head's
    restored write can land for ECHO_TIMEOUT."""
    rig = await _lagging_walk(hass, freezer)
    head = rig.heads[0]
    try:
        started.clear()
        await rig.restart()

        held, before, after = _look(started, rig.coord, head.entity_id)
        assert held is False
        assert before is not None
        assert (dict(before.written), before.from_restart) == ({"fan": "low"}, True)
        assert before.deadline == time_approx(before.sent_at + ECHO_TIMEOUT)
        assert after is not None
        assert (dict(after.written), set(after.unconfirmed)) == ({"fan": "low"}, {"fan"})
    finally:
        await rig.close()


async def test_a_start_drops_a_fan_speed_in_flight_while_a_person_holds_the_fan(
    hass: HomeAssistant, freezer: Any, started: list[tuple[HeadWriteState, bool, Any, Any]],
) -> None:
    """The same lagging head, but the Fan auto switch's restore record is newer than the store
    and holds the fan (as one an earlier release's run saves after a rollback does). The
    record still restores low in flight from the store's fan record; the fan hold holds the
    fan at the start look, so MXZ has no fan speed of its own in flight any more."""
    rig = await _lagging_walk(hass, freezer)
    head = rig.heads[0]
    switch = rig.eid("_primary_fan_auto")
    try:
        started.clear()
        async with stopped(hass, rig.entry):
            freezer.tick(timedelta(seconds=1))
            when = dt_util.utcnow()
            replace_stored_state(hass, switch, rs.StoredState(
                State(switch, "off", last_changed=when, last_updated=when),
                rs.RestoredExtraData(FanHoldRestoreData(True, "low", "medium").as_dict()), when,
            ))
        await rig.settle()

        assert rig.fan_held() is True
        held, before, after = _look(started, rig.coord, head.entity_id)
        assert held is True
        assert before is not None
        assert dict(before.written) == {"fan": "low"}
        assert after is None
    finally:
        await rig.close()


async def test_a_cloud_heads_write_restored_at_a_start_can_land_until_its_confirm_wait_ends(
    hass: HomeAssistant, started: list[tuple[HeadWriteState, bool, Any, Any]],
) -> None:
    """A cloud head that reports only when polled is sent heat at 22 °C and shows none of it
    when MXZ restarts. The record restores the batch in flight until the head's confirm wait
    ends, longer than a local head's ECHO_TIMEOUT. A refusal of a cloud head's call proves
    nothing about what went out, so no field of it is unsent."""
    hass.config.units = METRIC_SYSTEM
    head = MelcloudHead("a", mode="fan_only")
    await register(hass, {MELCLOUD: [head]})
    entry = await setup_rooms(hass, [(head, {ZONE_HEAD_TYPE: HEAD_TYPE_CLOUD})], temps=(18.0,))
    await past_startup(hass, entry)
    assert hass.states.get(head.entity_id).state == "fan_only"
    started.clear()

    await restart(hass, entry)

    coord = entry.runtime_data
    wait = cloud_record(coord, head.entity_id).confirm_wait
    assert wait > ECHO_TIMEOUT
    _held, before, _after = _look(started, coord, head.entity_id)
    assert before is not None
    assert (dict(before.written), before.from_restart) == ({"hvac_mode": "heat", "temperature": 22.0}, True)
    assert before.deadline == time_approx(before.sent_at + wait)
    assert before.unsent_fields == frozenset()
    assert await hass.config_entries.async_remove(entry.entry_id)


async def test_an_esphome_heads_setpoint_in_flight_at_a_start_is_one_a_refusal_proves_unsent(
    hass: HomeAssistant, freezer: Any, started: list[tuple[HeadWriteState, bool, Any, Any]],
) -> None:
    """MXZ's heat at 70 °F is lost by an ESPHome head showing no setpoint, and MXZ reloads. The
    record restores the call in flight. That integration raises only before it sends, so a
    refusal proves the setpoint never went out (``HeadDrivers.unsent``); the mode is not such a
    field. The cloud test above is the negative for another kind of head."""
    head = FailsTheNextHeatHead("a")
    house = await _house(hass, freezer, head=head)
    head.fail_next = "lose"
    await set_room(hass, SENSORS[0], 68.5)
    await house.recompute()
    assert _memory(house)[-1] == [70.0, 1]
    started.clear()

    await house.reload()

    _held, before, _after = _look(started, house.coord, head.entity_id)
    assert before is not None
    assert dict(before.written) == {"hvac_mode": "heat", "temperature": 70.0, "fan": "low"}
    assert set(before.unsent_fields) == {"temperature"}


# What sent each call, as the record is told (``kind``): PR 4's gate reads it.


@pytest.fixture
def issued(monkeypatch: pytest.MonkeyPatch) -> list[tuple[HeadWriteState, dict[str, Any], str]]:
    """Each call the record is told of during the test: the head's record, the call's service
    data and its kind."""
    calls: list[tuple[HeadWriteState, dict[str, Any], str]] = []
    real = coordinator.issue_or_extend_pending

    def spy(state: HeadWriteState, payload: Any, **kwargs: Any) -> Any:
        calls.append((state, dict(payload), kwargs["kind"]))
        return real(state, payload, **kwargs)

    monkeypatch.setattr(coordinator, "issue_or_extend_pending", spy)
    return calls


def _kinds(
    calls: list[tuple[HeadWriteState, dict[str, Any], str]], coord: Any, climate_id: str,
) -> list[tuple[dict[str, Any], str]]:
    """The calls to this head the record was told of, with their kind."""
    record = write_states_of(coord)[climate_id]
    return [(payload, kind) for state, payload, kind in calls if state is record]


async def test_a_vane_kicks_wake_and_park_are_labeled_vane_kick(
    hass: HomeAssistant, issued: list[tuple[HeadWriteState, dict[str, Any], str]],
) -> None:
    """A vane change on a head MXZ parked off: the kick runs it in fan_only and parks it off
    again, both labeled ``vane_kick``."""
    entry, heads, vane = await _setup_kickable(hass)
    coord = entry.runtime_data
    head = heads[0].entity_id
    issued.clear()

    await hass.services.async_call(
        "climate", "set_swing_mode", {"entity_id": _eid(hass, entry, "_primary_thermostat"), "swing_mode": "—"},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert vane.history == ["—"]
    assert _kinds(issued, coord, head) == [({"hvac_mode": "fan_only"}, "vane_kick"), ({"hvac_mode": "off"}, "vane_kick")]


async def test_a_retiring_coordinators_park_of_a_kicked_head_is_labeled_vane_kick(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest,
    issued: list[tuple[HeadWriteState, dict[str, Any], str]],
) -> None:
    """The coordinator is turned off while a kick holds its head in fan_only: the retiring
    path's cleanup ``off`` (``async_send_cleanup``) is labeled ``vane_kick`` too."""
    entry, heads, vane = await _setup_kickable(hass, inhibitable=True)
    coord = entry.runtime_data
    head = heads[0].entity_id
    issued.clear()
    harness = await _start_blocked_kick(hass, entry, heads[0], vane, "wake", monkeypatch, request)

    retire = await _retire(hass, entry, "disable", monkeypatch)
    await _bounded(harness.barrier.cancel_requested.wait(), "retirement to cancel the live kick")
    harness.barrier.release.set()
    await _bounded(retire, "the disable path to finish")

    assert harness.at_retirement == [[("head", "fan_only"), ("head", "off")]]
    assert _kinds(issued, coord, head) == [({"hvac_mode": "fan_only"}, "vane_kick"), ({"hvac_mode": "off"}, "vane_kick")]


async def test_a_parked_setpoint_is_labeled_parked_setpoint(
    hass: HomeAssistant, freezer: Any, issued: list[tuple[HeadWriteState, dict[str, Any], str]],
) -> None:
    """A satisfied room's head MXZ keeps off is sent the room's target alone, labeled
    ``parked_setpoint``; the running room's head gets ``delivery`` calls."""
    house = await _house(hass, freezer)

    parked = _kinds(issued, house.coord, house.head.entity_id)
    assert parked == [({"temperature": TARGET}, "parked_setpoint")]
    running = _kinds(issued, house.coord, house.runner.entity_id)
    assert running
    assert {kind for _payload, kind in running} == {"delivery"}


async def test_a_persons_dry_pick_is_labeled_manual_dry(
    hass: HomeAssistant, freezer: Any, issued: list[tuple[HeadWriteState, dict[str, Any], str]],
) -> None:
    """A person picks Dry on a room's thermostat: the head is sent dry, labeled ``manual_dry``."""
    house = await _house(hass, freezer, room={ZONE_ALLOW_DRY: True})
    issued.clear()

    await hass.services.async_call(
        "climate", "set_hvac_mode", {"entity_id": house.eid("_primary_thermostat"), "hvac_mode": "dry"},
        blocking=True,
    )
    await hass.async_block_till_done()

    assert house.shows()[0] == "dry"
    assert _kinds(issued, house.coord, house.head.entity_id) == [({"hvac_mode": "dry"}, "manual_dry")]


async def test_a_cloud_heads_batch_is_labeled_cloud_batch(
    hass: HomeAssistant, issued: list[tuple[HeadWriteState, dict[str, Any], str]],
) -> None:
    """Each call of a cloud head's batch is labeled ``cloud_batch``, not ``delivery``."""
    head, entry = await _comfort(hass)
    coord = entry.runtime_data
    issued.clear()

    await set_room(hass, SENSORS[0], 75.0)
    await recompute(hass, entry)

    sent = [{key: value for key, value in data.items() if key != "entity_id"} for _service, data in head.received]
    calls = _kinds(issued, coord, head.entity_id)
    assert [payload for payload, _kind in calls] == sent
    assert calls
    assert {kind for _payload, kind in calls} == {"cloud_batch"}
    assert await hass.config_entries.async_remove(entry.entry_id)


async def test_the_diagnostics_show_each_heads_record_only(hass: HomeAssistant, freezer: Any) -> None:
    rig = await _hot(hass, freezer)
    try:
        view = await debug_view(hass, rig.entry)

        shown = view["rooms"]["primary"]["holds"]["head_write_state"]
        assert shown == {"record": write_state_record(_record(rig))}
        assert shown["record"]["confirmed"]["hvac_mode"] == "cool"
    finally:
        await rig.close()


async def _four_setpoints_shown_late(hass: HomeAssistant, freezer: Any) -> Rig:
    """Four changes coalesce behind the first call."""
    rig = await _hot(hass, freezer)
    rig.heads[0].lags_commands = True
    for target in (71.0, 72.0, 73.0, 74.0):
        await _set_target(hass, rig.eid("_primary_target"), target)
        await rig.settle()
        await rig.later(HELD)
    assert len(rig.heads[0].unreported_commands) == 1
    assert await rig.report_next_command()
    await rig.later(HELD)
    return rig


async def test_the_record_recognizes_the_first_write_after_four_changes(
    hass: HomeAssistant, freezer: Any,
) -> None:
    rig = await _four_setpoints_shown_late(hass, freezer)
    head = rig.heads[0]
    try:
        assert [cmd["target_temp_high"] for cmd in head.unreported_commands] == [74]
        assert _target(rig) == 74.0
        assert not armed(rig.coord, "heal", (head.entity_id, "adopt"))
    finally:
        await rig.close()
