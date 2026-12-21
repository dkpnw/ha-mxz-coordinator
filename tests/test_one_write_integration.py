"""Wire calls and replies on invented heads, including calls across coordinator lifetimes."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM
from hypothesis import example, given
from hypothesis import strategies as st

from custom_components.mxz_coordinator.const import (
    CONF_INHIBIT_ACTION,
    CONF_INHIBIT_ACTIVE_STATE,
    CONF_INHIBIT_ENTITY,
    HEAD_TYPE_CLOUD,
    INHIBIT_ACTION_OFF,
    ZONE_CONFIRM_WAIT,
    ZONE_DRIVE_OFFSET,
    ZONE_HEAD_TYPE,
)
from custom_components.mxz_coordinator.delivery import Delivery, DeliveryQueue
from custom_components.mxz_coordinator.head_writes import (
    EXTERNAL,
    MXZ_ECHO,
    STALE_BASELINE,
    CloudWindowState,
    FanEchoState,
    HeadWriteState,
    classify_report,
    expire_write,
    issue_or_extend_pending,
    mark_pressed,
    reconcile_startup,
    refuse_write,
    write_state_record,
    write_state_restored,
    write_states_of,
)
from custom_components.mxz_coordinator.heads import LocalDriver
from custom_components.mxz_coordinator.parked_setpoint import ParkedSetpointGuard
from tests.clocks import time_approx
from tests.cloud_heads import (
    COMFORT,
    ComfortHead,
    past_startup,
    past_window,
    recompute,
    register,
    setup_rooms,
)
from tests.ha_test import async_fire_time_changed
from tests.peek import armed
from tests.property_rig import SENSORS, TARGET, Rig, open_rig
from tests.restart import stopped
from tests.test_drive import _eid, _set_target, _set_temp
from tests.test_local_driver_steps import HEAD, Heads, Host
from tests.test_one_write_calls import PLAIN, WALL, issue, shows
from tests.test_parked_setpoint import ParkedHead, _house


def watch(monkeypatch: pytest.MonkeyPatch, rig: Rig) -> list[tuple[str, dict[str, Any]]]:
    """Count calls after _async_issue's never-off check, including cleanup and retries."""
    calls: list[tuple[str, dict[str, Any]]] = []
    send = DeliveryQueue._async_call

    async def record(queue, cid, service, payload, *args, **kwargs):
        if cid == rig.heads[0].entity_id:
            calls.append((service, dict(payload)))
        await send(queue, cid, service, payload, *args, **kwargs)

    monkeypatch.setattr(DeliveryQueue, "_async_call", record)
    return calls


async def target(rig: Rig, value: float) -> None:
    await _set_target(rig.hass, rig.eid("_primary_target"), value)
    await rig.settle()


@pytest.mark.parametrize("interruption", ["edits", "reload", "restart", "unavailable", "lost"])
async def test_the_wire_carries_only_one_target_at_a_time(
    hass: HomeAssistant, freezer: Any, monkeypatch: pytest.MonkeyPatch, interruption: str,
) -> None:
    rig = await open_rig(hass, freezer, temps=(85, TARGET))
    head = rig.heads[0]
    cid = head.entity_id
    calls = watch(monkeypatch, rig)
    head.lags_commands = True
    try:
        await target(rig, 71)
        assert len(calls) == 1
        assert calls[0][0] == "set_temperature"
        assert calls[0][1]["target_temp_high"] == 71
        if interruption == "edits":
            for value in (72, 73, 74):
                await target(rig, value)
                assert len(head.unreported_commands) == 1
        elif interruption in ("restart", "reload"):
            if interruption == "restart":
                await rig.restart()
            else:
                await rig.reload()
            await rig.later(41)
            assert write_states_of(rig.coord)[cid].pending.from_restart
        elif interruption == "unavailable":
            hass.states.async_set(cid, "unavailable")
            await rig.later(5)
            head.async_write_ha_state()
            await rig.later(7)
        else:
            head.unreported_commands.clear()
            await rig.later(59)
        assert len(calls) == 1
        assert rig.coord.clock.waiting("head_write_expiry", cid)
        if interruption == "lost":
            await rig.later(1)
            assert calls == [calls[0], calls[0]]
        assert await rig.report_next_command()
        assert not armed(rig.coord, "heal", (cid, "adopt"))
        await rig.later(6)
        if interruption == "edits":
            assert len(calls) == 2
            assert calls[1][1]["target_temp_high"] == 74
            assert await rig.report_next_command()
        expected = 74 if interruption == "edits" else 71
        assert head.target_temperature_high == expected
        assert float(hass.states.get(rig.eid("_primary_target")).state) == expected
        assert len(calls) == (2 if interruption in ("edits", "lost") else 1)
        assert not rig.coord.clock.waiting("head_write_expiry", cid)
    finally:
        await rig.close()


async def test_the_first_refusal_leaves_no_copy_and_one_retry(
    hass: HomeAssistant, freezer: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    rig = await open_rig(hass, freezer, temps=(85, TARGET))
    head = rig.heads[0]
    calls = watch(monkeypatch, rig)
    accept = head.async_set_temperature

    async def refuse_once(**kwargs):
        if len(calls) == 1:
            raise HomeAssistantError("invented refusal")
        await accept(**kwargs)

    monkeypatch.setattr(head, "async_set_temperature", refuse_once)
    head.lags_commands = True
    try:
        await target(rig, 71)
        await rig.later(6)
        assert len(calls) == 2
        assert calls[0] == calls[1]
        assert len(head.unreported_commands) == 1
        assert await rig.report_next_command()
        assert write_states_of(rig.coord)[head.entity_id].pending is None
        assert head.target_temperature_high == 71
        assert len(calls) == 2
    finally:
        await rig.close()


@pytest.mark.parametrize("bypass", ["parked_setpoint", "refused_stop"])
def test_a_displaced_run_blocks_the_next_run_until_its_original_deadline(bypass: str) -> None:
    state = HeadWriteState()
    old = shows("off", 70)
    issue(state, {"hvac_mode": "cool", "temperature": 72}, old)
    if bypass == "parked_setpoint":
        issue(state, {"temperature": 73}, old, at=10, kind=bypass)
    else:
        stop = issue_or_extend_pending(
            state, {"hvac_mode": "off"}, shown=old, grid=PLAIN, kind="delivery", now=10, now_wall=WALL,
        )
        refuse_write(state, stop, PLAIN, now=11)
        assert state.pending is None
    assert state.blocks_delivery()
    state.desired_deferred = True
    assert not expire_write(state, now=59).refresh
    assert expire_write(state, now=60).refresh
    assert not state.blocks_delivery()


@example(["run", *["park"] * 5, "run"])
@example(["run", "park", "restart", "park", "run"])
@example(["run", "park", "restart", "refuse_stop", "run"])
@given(st.lists(st.sampled_from(["run", "park", "refuse_stop", "wait", "restart"]), min_size=1, max_size=20))
def test_active_calls_still_on_the_wire(actions: list[str]) -> None:
    state = HeadWriteState()
    deadlines: list[int] = []
    old = shows("heat", 70)
    now = 0
    for action in actions:
        if action == "wait":
            now += 15
        expire_write(state, now=now)
        if action == "run" and not state.blocks_delivery():
            issue(state, {"temperature": 72}, old, at=now)
            deadlines.append(now + 60)
        elif action == "park":
            issue(state, {"temperature": 68}, old, at=now, kind="parked_setpoint")
        elif action == "refuse_stop":
            stop = issue_or_extend_pending(
                state, {"hvac_mode": "off"}, shown=old, grid=PLAIN, kind="delivery", now=now, now_wall=WALL,
            )
            refuse_write(state, stop, PLAIN, now=now)
        elif action == "restart":
            restored = write_state_restored(write_state_record(state), now=now, deadline=now + 60)
            assert restored is not None
            state = restored
        assert sum(now < end for end in deadlines) <= 1


@pytest.mark.parametrize("displacer", ["parked_setpoint", "refused_stop", "vane_kick"])
def test_displacing_a_restored_parked_setpoint_keeps_an_active_preempted_run_blocked(displacer: str) -> None:
    """Displacing a restored parked_setpoint (call == 0) must not mark call 0 as parked and
    unblock a restored active preempted setpoint (also call == 0)."""
    state = HeadWriteState()
    old = shows("heat", 70)
    issue(state, {"temperature": 72.0}, old, at=0, kind="delivery")
    issue(state, {"temperature": 68.0}, old, at=5, kind="parked_setpoint")
    restored = write_state_restored(write_state_record(state), now=10, deadline=70)
    assert restored is not None
    assert restored.blocks_delivery()
    if displacer == "parked_setpoint":
        issue(restored, {"temperature": 66.0}, old, at=15, kind="parked_setpoint")
    elif displacer == "refused_stop":
        stop = issue_or_extend_pending(
            restored, {"hvac_mode": "off"}, shown=old, grid=PLAIN, kind="delivery", now=15, now_wall=WALL,
        )
        refuse_write(restored, stop, PLAIN, now=16)
        assert restored.pending is None
    else:
        issue(restored, {"hvac_mode": "fan_only"}, old, at=15, kind="vane_kick")
        assert classify_report(
            restored, shows("fan_only", 70), previous=old, grid=PLAIN, now=16, now_wall=WALL,
        ).confirmed_now
        assert restored.pending is None
    assert 0 not in restored.parked_calls
    assert restored.blocks_delivery()
    saved = write_state_record(restored)
    assert saved["preempted"]["temperature"] == [72.0, 68.0]
    assert saved["parked"] == [1]
    re_restored = write_state_restored(saved, now=20, deadline=80)
    assert re_restored is not None
    assert re_restored.blocks_delivery()
    assert not expire_write(restored, now=69).changed
    assert restored.blocks_delivery()
    expire_write(restored, now=70)
    assert not restored.blocks_delivery()


@pytest.mark.parametrize("via", ["report", "reconcile"])
def test_a_restored_parked_setpoint_second_copy_stays_parked_without_colliding_with_call_zero(via: str) -> None:
    """Confirming the first copy of a restored multi-copy parked_setpoint moves the extra copy
    into preempted as parked with a non-zero call id, never marking call 0 as parked."""
    record = {
        "v": 1,
        "confirmed": {"hvac_mode": "off", "temperature": 70.0},
        "pending": {
            "written": {"temperature": 68.0},
            "baseline": {"hvac_mode": "off", "temperature": 70.0},
            "unconfirmed": ["temperature"],
            "sent_wall": WALL,
            "kind": "parked_setpoint",
            "copies": {"temperature": 2},
        },
        "preempted": {"temperature": [72.0]},
    }
    restored = write_state_restored(record, now=10, deadline=70)
    assert restored is not None
    if via == "report":
        assert classify_report(
            restored, shows("off", 68.0), previous=shows("off", 70.0), grid=PLAIN, now=15, now_wall=WALL,
        ).confirmed_now
    else:
        assert reconcile_startup(restored, shows("off", 68.0), PLAIN, held=False)
    assert restored.pending is None
    assert 0 not in restored.parked_calls
    assert restored.blocks_delivery()
    saved = write_state_record(restored)
    assert saved["preempted"]["temperature"] == [72.0, 68.0]
    assert saved["parked"] == [1]
    # Once the active 72.0 lands, only the parked 68.0 remains and no longer blocks delivery.
    classify_report(
        restored, shows("off", 72.0), previous=shows("off", 68.0), grid=PLAIN, now=20, now_wall=WALL,
    )
    assert not restored.blocks_delivery()


def test_repeated_park_copies_do_not_evict_the_sole_copy_of_another_displaced_mode() -> None:
    """Repeated bypass stop/park writes (e.g. off then fan_only) must drop duplicate copies
    before evicting the sole remaining copy of another displaced mode still on the wire."""
    state = HeadWriteState()
    old = shows("cool", 70)
    for at in range(4):
        issue(state, {"hvac_mode": "fan_only"}, old, at=at)
    for at in range(4, 10):
        issue(state, {"hvac_mode": "off"}, old, at=at)
    for at in range(10, 15):
        issue(state, {"hvac_mode": "fan_only"}, old, at=at)
    # First fan_only lands, then off lands, then the later fan_only lands: all are MXZ's.
    first = classify_report(state, shows("fan_only", 70), previous=old, grid=PLAIN, now=20, now_wall=WALL)
    assert first.field_actors["hvac_mode"] == MXZ_ECHO
    second = classify_report(
        state, shows("off", 70), previous=shows("fan_only", 70), grid=PLAIN, now=21, now_wall=WALL,
    )
    assert second.field_actors["hvac_mode"] == MXZ_ECHO
    third = classify_report(
        state, shows("fan_only", 70), previous=shows("off", 70), grid=PLAIN, now=22, now_wall=WALL,
    )
    assert third.field_actors["hvac_mode"] == MXZ_ECHO


@pytest.mark.parametrize("lands", [True, False])
def test_a_start_dropping_a_speed_keeps_the_fan_gate(lands: bool) -> None:
    state = HeadWriteState()
    old = shows("cool", fan="low")
    issue(state, {"fan_mode": "high"}, old)
    restored = write_state_restored(write_state_record(state), now=10, deadline=70)
    assert restored is not None
    restored.fan = FanEchoState("medium", "medium")
    assert reconcile_startup(restored, old, PLAIN, held=True)
    assert restored.pending is None
    assert restored.blocks_fan("auto")
    if lands:
        reply = classify_report(
            restored, shows("cool", fan="high"),
            previous=old, grid=PLAIN, now=20, now_wall=WALL,
        )
        assert reply.field_actors["fan"] == EXTERNAL
        assert restored.dropped_fan is None
    else:
        expire_write(restored, now=69)
        assert restored.blocks_fan("auto")
        expire_write(restored, now=70)
    assert not restored.blocks_fan("auto")
    assert restored.fan == FanEchoState("medium", "medium")


@pytest.mark.parametrize(
    ("fan_memory", "expected_actor", "person"),
    [
        (FanEchoState("low", "auto"), EXTERNAL, True),
        (FanEchoState("low", "high"), STALE_BASELINE, False),
    ],
)
def test_a_dropped_fan_speed_defers_ownership_to_fan_memory(
    fan_memory: FanEchoState, expected_actor: str, person: bool,
) -> None:
    state = HeadWriteState()
    old = shows("cool", fan="low")
    issue(state, {"fan_mode": "high"}, old)
    restored = write_state_restored(write_state_record(state), now=10, deadline=70)
    assert restored is not None
    restored.fan = fan_memory
    assert reconcile_startup(restored, old, PLAIN, held=False)
    assert restored.dropped_fan == ("high", 70)
    reply = classify_report(
        restored, shows("cool", fan="high"),
        previous=old, grid=PLAIN, now=20, now_wall=WALL,
    )
    assert reply.field_actors["fan"] == expected_actor
    assert (reply.field_actors["fan"] == EXTERNAL) is person
    assert restored.dropped_fan is None
    assert not restored.blocks_fan("auto")


@pytest.mark.parametrize("wait", [30, 90, 600])
def test_cloud_ownership_survives_a_closed_window_until_the_report_passes_it(wait: int) -> None:
    state = HeadWriteState(cloud=CloudWindowState(window_until=wait, confirm_wait=wait, startup=False))
    issue(state, {"temperature": 72}, shows("cool", 70), kind="cloud_batch")
    expire_write(state, now=601)
    assert state.pending is None
    for at, value, actor in [(602, 72, MXZ_ECHO), (603, 74, EXTERNAL)]:
        reply = classify_report(state, shows("cool", value), grid=PLAIN, now=at, now_wall=WALL)
        assert reply.field_actors["temperature"] == actor
    assert mark_pressed(state, ("temperature",), shows("cool", 74), PLAIN)
    back = classify_report(state, shows("cool", 72), grid=PLAIN, now=604, now_wall=WALL)
    assert back.field_actors["temperature"] == EXTERNAL


async def test_a_remote_pick_during_boost_is_held_before_the_next_plan(hass: HomeAssistant, freezer: Any) -> None:
    rig = await open_rig(hass, freezer, temps=(85, TARGET))
    head = rig.heads[0]
    cid = head.entity_id
    try:
        head.lags = True
        await rig.temp(0, 71)
        record = write_states_of(rig.coord)[cid]
        assert record.pending is not None and "fan" in record.pending.unconfirmed
        assert rig.coord.clock.waiting("head_write_expiry", cid)
        for token in ("quiet", "low"):
            freezer.tick(0.3)
            head.person_fan(token)
            await hass.async_block_till_done()
            assert not rig.coord.fan.auto_is_on(cid)
            assert record.fan.last == token
            assert record.pending is None
            assert not rig.coord.clock.waiting("head_write_expiry", cid)
    finally:
        await rig.close()


async def test_remote_fan_pick_cancels_expiry_for_fan_only_pending(
    hass: HomeAssistant, freezer: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    rig = await open_rig(hass, freezer, temps=(85, TARGET))
    head = rig.heads[0]
    cid = head.entity_id
    try:
        head.lags = True
        await rig.temp(0, 71)
        record = write_states_of(rig.coord)[cid]
        assert record.pending is not None and record.pending.unconfirmed == {"fan"}
        assert rig.coord.clock.waiting("head_write_expiry", cid)
        # Keep the report-triggered refresh from running a follow-up delivery so observe_report
        # itself must cancel the now-unused expiry timer on every HA release.
        monkeypatch.setattr(rig.coord.deliveries, "request_for_report", lambda: None)
        freezer.tick(0.3)
        head.person_fan("quiet")
        await hass.async_block_till_done()
        assert not rig.coord.fan.auto_is_on(cid)
        assert record.pending is None
        assert not rig.coord.clock.waiting("head_write_expiry", cid)
    finally:
        await rig.close()


async def test_fan_auto_off_cancels_expiry_for_fan_only_pending(
    hass: HomeAssistant, freezer: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    rig = await open_rig(hass, freezer, temps=(85, TARGET))
    head = rig.heads[0]
    cid = head.entity_id
    try:
        head.lags = True
        await rig.temp(0, 71)
        record = write_states_of(rig.coord)[cid]
        assert record.pending is not None and record.pending.unconfirmed == {"fan"}
        assert rig.coord.clock.waiting("head_write_expiry", cid)
        # Keep the debounced refresh from running a follow-up delivery so the switch gesture
        # itself must cancel the now-unused expiry timer.
        async def deferred_refresh() -> None:
            return None

        monkeypatch.setattr(rig.coord, "async_request_refresh", deferred_refresh)
        await hass.services.async_call(
            "switch", "turn_off", {"entity_id": rig.eid("_primary_fan_auto")}, blocking=True,
        )
        assert not rig.coord.fan.auto_is_on(cid)
        assert record.pending is None
        assert not rig.coord.clock.waiting("head_write_expiry", cid)
    finally:
        await rig.close()


async def test_a_pending_call_is_saved_only_in_the_write_state(hass: HomeAssistant, freezer: Any) -> None:
    rig = await open_rig(hass, freezer)
    head = rig.heads[0]
    try:
        head.lags_commands = True
        await rig.temp(0, TARGET + 5)
        saved = rig.coord.room_state.record()
        pending = saved["head_write_state"][head.entity_id]["pending"]
        assert pending["written"]["hvac_mode"] == "cool"
        assert "head_writes" not in saved
        assert "shadow_mismatches" not in rig.coord.head_write_diagnostics(head.entity_id)
    finally:
        await rig.close()


async def test_fan_diagnostics_reads_head_write_state_fan(hass: HomeAssistant, freezer: Any) -> None:
    rig = await open_rig(hass, freezer, temps=(85, TARGET))
    cid = rig.heads[0].entity_id
    try:
        write_states_of(rig.coord)[cid].fan = FanEchoState("high", "low")
        diag = rig.coord.fan.diagnostics(cid)
        assert diag["commanded"] == "high"
        assert diag["previous"] == "low"
    finally:
        await rig.close()


@pytest.mark.parametrize("stop", ["off", "fan_only"])
async def test_a_stop_passes_a_lagging_boost_but_handback_waits(
    hass: HomeAssistant, freezer: Any, monkeypatch: pytest.MonkeyPatch, stop: str,
) -> None:
    rig = await open_rig(hass, freezer, temps=(85, TARGET))
    head = rig.heads[0]
    cid = head.entity_id
    queue = rig.coord.deliveries
    try:
        head.lags = head.lags_commands = True
        await rig.temp(0, 72.2)
        pending = write_states_of(rig.coord)[cid].pending
        assert pending and pending.unconfirmed == {"fan"}
        calls = watch(monkeypatch, rig)
        task = queue.queue(cid, stop, 68, 70, engage="cool")
        assert task is not None
        await task
        await hass.async_block_till_done()
        assert [payload["hvac_mode"] for _, payload in calls] == [stop]
        record = write_states_of(rig.coord)[cid]
        assert record.pending.unconfirmed == {"fan", "hvac_mode"}
        assert record.pending.written["fan"] == pending.written["fan"]
        await target(rig, 69)
        assert len(calls) == 1
        assert record.desired_deferred
    finally:
        await rig.close()


async def test_the_thermostat_pick_clears_a_fan_only_gate_and_holds_through_another_report(
    hass: HomeAssistant, freezer: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    rig = await open_rig(hass, freezer, temps=(85, TARGET))
    head = rig.heads[0]
    cid = head.entity_id
    try:
        head.lags = True
        await rig.temp(0, 72.2)
        record = write_states_of(rig.coord)[cid]
        assert record.pending.unconfirmed == {"fan"}
        head.lags = False
        calls = watch(monkeypatch, rig)
        await hass.services.async_call("climate", "set_fan_mode", {
            "entity_id": rig.eid("_primary_thermostat"), "fan_mode": "quiet",
        }, blocking=True)
        await hass.async_block_till_done()
        assert record.pending is None
        assert head.fan == "quiet"
        head.person_fan("low")
        await hass.async_block_till_done()
        assert rig.fan_held()
        assert head.fan == "low"
        assert [payload["fan_mode"] for _, payload in calls] == ["quiet"]
    finally:
        await rig.close()


@pytest.mark.parametrize("phase", ["running", "disabled", "unavailable", "coordinator_off"])
async def test_expiry_saves_a_restored_park_without_a_compute(
    hass: HomeAssistant, freezer: Any, monkeypatch: pytest.MonkeyPatch, phase: str,
) -> None:
    from tests.test_parked_setpoint import _wall

    head = ParkedHead("a")
    head.parked = "ignore"
    house = await _house(hass, freezer, head=head)
    await house.later(20)
    if phase == "running":
        await _wall(house, 22.0)
    elif phase == "unavailable":
        head._attr_available = False
        head.async_write_ha_state()
    else:
        await house.switch("_primary_enable" if phase == "disabled" else "_coordinator_enable", False)
    await hass.async_block_till_done()
    await house.reload()
    cid = head.entity_id
    record = write_states_of(house.coord)[cid]
    assert house.coord.clock.waiting("head_write_expiry", cid)
    saved = []
    store = house.coord.room_state
    changed = type(store).changed

    def save(instance):
        if instance is store:
            saved.append(write_state_record(record))
        changed(instance)

    monkeypatch.setattr(type(store), "changed", save)
    await house.later(59)
    assert house.coord.clock.waiting("head_write_expiry", cid)
    saved.clear()
    await house.later(1)
    assert not house.coord.clock.waiting("head_write_expiry", cid)
    assert saved and "pending" not in saved[-1] and "preempted" not in saved[-1]


@pytest.mark.parametrize("kind", ["manual_dry", "vane_kick", "floor_safety", "floor_handback"])
@pytest.mark.parametrize("prior", ["parked_setpoint", "delivery", "manual_dry"])
def test_preemption_preserves_the_old_deadline_and_the_original_fan(kind: str, prior: str) -> None:
    state = HeadWriteState()
    old = shows("heat", 70, fan="low")
    issue(state, {"fan_mode": "high"}, old)
    first = {
        "parked_setpoint": {"temperature": 72},
        "delivery": {"hvac_mode": "off"},
        "manual_dry": {"hvac_mode": "dry"},
    }[prior]
    issue(state, first, old, at=1, kind=prior)
    mode = {"manual_dry": "dry", "vane_kick": "fan_only"}.get(kind, "cool")
    issue(state, {"hvac_mode": mode, "temperature": 74}, old, at=2, kind=kind)
    assert state.pending is not None and state.pending.kind == kind
    assert state.pending.written["fan"] == "high"
    assert state.pending.field_copies("fan")[0].until == time_approx(60)
    for field, value in first.items():
        assert state.preempted[field][0][:2] == (value, time_approx(61))
    assert state.blocks_delivery()
    assert state.blocks_fan("auto")


@pytest.mark.parametrize("kind", ["floor_safety", "floor_handback"])
async def test_floor_calls_pass_a_lost_run_and_a_changed_safety_target(
    hass: HomeAssistant, freezer: Any, monkeypatch: pytest.MonkeyPatch, kind: str,
) -> None:
    rig = await open_rig(hass, freezer, temps=(85, TARGET))
    head = rig.heads[0]
    cid = head.entity_id
    try:
        head.lags_commands = True
        calls = watch(monkeypatch, rig)
        await target(rig, 71)
        for value, role in [(76, "floor_safety"), (74, kind)]:
            task = rig.coord.deliveries.queue(cid, "cool", value - 2, value, kind=role)
            assert task is not None
            await task
            await hass.async_block_till_done()
            assert write_states_of(rig.coord)[cid].pending.kind == role
        assert [payload["target_temp_high"] for _, payload in calls] == [71, 76, 74]
        assert [entry[0] for entry in write_states_of(rig.coord)[cid].preempted["target_temp_high"]] == [71, 76]
    finally:
        await rig.close()


@pytest.mark.parametrize("shown", [None, "low"])
def test_a_restored_fan_can_retry_its_own_speed_only_once_across_a_stop(shown: str | None) -> None:
    old = shows("cool", fan="low")
    state = HeadWriteState()
    issue(state, {"fan_mode": "high"}, old)
    record = write_state_restored(write_state_record(state), now=5, deadline=65)
    assert record is not None
    record.fan = FanEchoState("high", "low")
    reading = shows("cool", fan=shown)
    assert not reconcile_startup(record, reading, PLAIN, held=False)
    issue(record, {"hvac_mode": "fan_only"}, reading, at=6)
    assert record.pending and record.pending.from_restart
    assert record.blocks_fan("medium")
    assert not record.blocks_fan("high")
    issue(record, {"fan_mode": "high"}, old, at=8)
    assert record.blocks_fan("high")
    assert record.fan == FanEchoState("high", "low")


def test_park_retries_cannot_push_a_lost_mode_out_of_the_gate() -> None:
    state = HeadWriteState()
    old = shows("dry", 70)
    issue(state, {"hvac_mode": "cool"}, old)
    for at, mode in enumerate(["off", "fan_only"] * 3, start=1):
        issue(state, {"hvac_mode": mode}, old, at=at)
    issue(state, {"temperature": 72}, old, at=10, kind="parked_setpoint")
    assert state.blocks_delivery()
    assert state.preempted["hvac_mode"][0][:2] == ("cool", time_approx(60))
    expire_write(state, now=60)
    assert not state.blocks_delivery()


def test_a_dropped_fan_speed_does_not_hold_up_a_waiting_setpoint() -> None:
    """Each kind of waiting ends with what it waits on: the plan's next setpoint with the active
    write in flight, its next fan speed with the speed a start dropped."""
    old = shows("cool", 70, fan="low")
    state = HeadWriteState()
    for payload in ({"temperature": 72}, {"fan_mode": "high"}):
        issue_or_extend_pending(
            state, payload, shown=old, grid=PLAIN, kind="delivery", now=0, now_wall=WALL, delivery_id=1,
        )
    record = write_state_restored(write_state_record(state), now=10, deadline=70)
    assert record is not None
    record.fan = FanEchoState("medium", "medium")
    assert reconcile_startup(record, old, PLAIN, held=False)
    record.desired_deferred = True

    landed = classify_report(record, shows("cool", 72, fan="low"), previous=old, grid=PLAIN, now=12, now_wall=WALL)

    assert landed.refresh
    assert record.blocks_fan("auto")
    record.fan_deferred = True
    waiting = classify_report(
        record, shows("cool", 72, fan="low"), previous=shows("cool", 72, fan="low"), grid=PLAIN, now=13, now_wall=WALL,
    )
    assert not waiting.refresh
    assert expire_write(record, now=70).refresh
    assert not expire_write(record, now=71).refresh


async def test_a_target_put_back_before_the_first_reply_still_wins(
    hass: HomeAssistant, freezer: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The head still shows 70 when a person puts the target back to 70, so there is nothing to
    send yet. The 71 already on its way lands after that, and the head must not stay there."""
    rig = await open_rig(hass, freezer, temps=(85, TARGET))
    head = rig.heads[0]
    calls = watch(monkeypatch, rig)
    head.lags_commands = True
    try:
        await target(rig, 71)
        await target(rig, TARGET)
        assert [payload["target_temp_high"] for _, payload in calls] == [71]
        await reply(rig)
        await replan(rig)
        assert [payload["target_temp_high"] for _, payload in calls] == [71, TARGET]
        assert await rig.report_next_command()
        assert head.target_temperature_high == TARGET
        assert float(hass.states.get(rig.eid("_primary_target")).state) == TARGET
    finally:
        await rig.close()


async def test_a_restored_speed_is_not_sent_again_during_a_standby_hold(hass: HomeAssistant) -> None:
    """A standby hold leaves the fan alone, and the one retry a start allows is no exception."""
    for inhibited, expected in [(True, []), (False, [("fan", "cool")])]:
        host = Host(hass, idle_action="off", inhibited=inhibited, hold_after_write=None)
        hass.states.async_set(HEAD, "cool", {"supported_features": 0, "temperature": 72.0, "fan_mode": "low"})
        state = write_states_of(host)[HEAD]
        issue(state, {"fan_mode": "high"}, shows("cool", 72, fan="low"), at=990)
        state.pending = replace(state.pending, from_restart=True)
        driver = LocalDriver(HEAD, host, Heads(), ParkedSetpointGuard())

        await driver.async_deliver(object(), "cool", 68.0, 72.0, 3.0, "cool")

        assert host.log == expected


def test_a_head_showing_exactly_what_was_sent_has_shown_it() -> None:
    """A head with 1 °F steps can still hold the 72.5 °F it was sent for 22.5 °C. Rounding what
    was sent to its steps gives 73 °F, half a step off, and must not keep the next run waiting."""
    grid = replace(PLAIN, system_unit="°C", target_step=0.5, native_step=1.0, native_unit="°F")
    assert not grid.already_at(22.5, 22.5)
    state = HeadWriteState()
    old = shows("cool", 20)
    issue_or_extend_pending(
        state, {"temperature": 22.5}, shown=old, grid=grid, kind="delivery", now=0, now_wall=WALL,
    )

    reply = classify_report(state, shows("cool", 22.5), previous=old, grid=grid, now=1, now_wall=WALL)

    assert reply.field_actors["temperature"] == MXZ_ECHO
    assert not state.blocks_delivery()


def test_a_value_sent_between_the_heads_steps_is_mxzs_even_if_the_head_showed_its_step() -> None:
    """A head with 1 °C steps shows 20 for the 19.5 it was sent. Sent again with another field,
    19.5 moves nothing, so nothing waits for it. The head can still show 19.5 for a moment
    before it shows 20 again, and neither report is a person's."""
    grid = replace(PLAIN, system_unit="°C", target_step=0.5, native_step=1.0, native_unit="°C")
    state = HeadWriteState()
    old = shows("cool", low=20, high=22)
    issue_or_extend_pending(
        state, {"target_temp_low": 19.5, "target_temp_high": 20.5}, shown=old, grid=grid,
        kind="delivery", now=0, now_wall=WALL,
    )
    assert state.pending is not None and state.pending.unconfirmed == {"target_temp_high"}

    for low, high in [(19.5, 20.5), (20, 21)]:
        new = shows("cool", low=low, high=high)
        reply = classify_report(state, new, previous=old, grid=grid, now=1, now_wall=WALL)
        assert EXTERNAL not in {reply.field_actors[name] for name in ("target_temp_low", "target_temp_high")}
        old = new

    assert not state.blocks_delivery()


async def test_a_delivery_at_the_deadline_saves_the_write_it_lets_go(hass: HomeAssistant) -> None:
    """A delivery can reach the deadline before the wakeup does, and send nothing. A crash right
    after must not bring the lost write back for another minute."""
    host = Host(hass, idle_action="off", inhibited=True, hold_after_write=None)
    hass.states.async_set(HEAD, "cool", {"supported_features": 0, "temperature": 72.0, "fan_mode": "low"})
    state = write_states_of(host)[HEAD]
    issue(state, {"temperature": 71.0}, shows("cool", 72, fan="low"), at=host.clock() - 60)
    saved = []
    host.room_state = SimpleNamespace(changed=lambda: saved.append(write_state_record(state)))

    await LocalDriver(HEAD, host, Heads(), ParkedSetpointGuard()).async_deliver(
        object(), "cool", 68.0, 72.0, 3.0, "cool",
    )

    assert host.log == []
    assert len(saved) == 1 and "pending" not in saved[0]


async def replan(rig: Any) -> None:
    """The refresh MXZ asked for itself, once its request cooldown ends, and no other compute."""
    rig.freezer.tick(11)
    async_fire_time_changed(rig.hass, dt_util.utcnow())
    await rig.hass.async_block_till_done()


async def reply(rig: Any) -> None:
    """The head shows its oldest unshown call. The test asks for no compute."""
    assert rig.heads[0].report_next_command()
    await rig.hass.async_block_till_done()


async def deliver(rig: Any, cid: str, act: str, low: float, high: float, **kwargs: Any) -> None:
    """One delivery of the real queue, as the coordinator hands it over."""
    task = rig.coord.deliveries.queue(cid, act, low, high, **kwargs)
    assert task is not None
    await task
    await rig.hass.async_block_till_done()


class SilentHead(ParkedHead):
    """Takes every call and shows none of it."""

    silent = False

    def async_write_ha_state(self) -> None:
        if not self.silent:
            super().async_write_ha_state()


async def test_a_parked_setpoint_over_a_run_does_not_let_a_second_run_out(
    hass: HomeAssistant, freezer: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Decision D1 at the wire: a run, a parked setpoint over it, then another run. The second
    run waits for the first one's own minute, not for the parked setpoint's."""
    head = SilentHead("a")
    house = await _house(hass, freezer, head=head)
    await house.switch("_coordinator_enable", False)
    await house.switch("_coordinator_enable", True)
    await house.later(61)
    cid = head.entity_id
    record = write_states_of(house.coord)[cid]
    assert record.pending is None and not record.preempted
    head.silent = True
    monkeypatch.setattr(head, "async_set_temperature", _swallow(head))
    head.received.clear()
    await deliver(house, cid, "cool", 60, 64, engage="cool")
    assert [call[1]["temperature"] for call in head.received if "temperature" in call[1]] != []
    runs = len(head.received)
    freezer.tick(10)
    await deliver(house, cid, "off", 60, 64, parked_target=72)
    assert len(head.received) == runs + 1
    assert "hvac_mode" not in head.received[-1][1]
    assert record.pending is not None and record.pending.kind == "parked_setpoint"
    freezer.tick(10)
    await deliver(house, cid, "cool", 62, 66, engage="cool")
    assert len(head.received) == runs + 1
    freezer.tick(39)
    await deliver(house, cid, "cool", 62, 66, engage="cool")
    assert len(head.received) == runs + 1
    freezer.tick(1)
    await deliver(house, cid, "cool", 62, 66, engage="cool")
    assert len(head.received) > runs + 1
    assert head.received[runs + 1][1]["hvac_mode"] == "cool"


def _swallow(head: Any) -> Any:
    async def take(**kwargs: Any) -> None:
        head.received.append(("set_temperature", dict(kwargs)))

    return take


@pytest.mark.parametrize("lands", [True, False])
async def test_a_refused_stop_does_not_let_a_second_run_out(
    hass: HomeAssistant, freezer: Any, monkeypatch: pytest.MonkeyPatch, lands: bool,
) -> None:
    """Decision D2 at the wire: the stop counts no copy, and the run it displaced still holds."""
    rig = await open_rig(hass, freezer, temps=(85, TARGET))
    head = rig.heads[0]
    cid = head.entity_id
    calls = watch(monkeypatch, rig)
    head.lags_commands = True

    async def refuse(hvac_mode: str) -> None:
        raise HomeAssistantError("invented refusal")

    try:
        await target(rig, 71)
        monkeypatch.setattr(head, "async_set_hvac_mode", refuse)
        await deliver(rig, cid, "off", 69, 71)
        record = write_states_of(rig.coord)[cid]
        assert record.pending is None
        assert [service for service, _ in calls] == ["set_temperature", "set_hvac_mode"]
        await target(rig, 74)
        assert len(calls) == 2
        if lands:
            await reply(rig)
            await replan(rig)
        else:
            head.unreported_commands.clear()
            await rig.later(59)
            assert len(calls) == 2
            await rig.later(1)
        assert [payload.get("target_temp_high") for _, payload in calls] == [71, None, 74]
        assert await rig.report_next_command()
        assert head.target_temperature_high == 74
    finally:
        await rig.close()


@pytest.mark.parametrize("lands", [False, True])
async def test_a_speed_dropped_at_a_start_holds_the_next_speed_until_its_deadline(
    hass: HomeAssistant, freezer: Any, monkeypatch: pytest.MonkeyPatch, lands: bool,
) -> None:
    """Decision D3 at the wire: the fan record a start reads no longer vouches for the speed in
    flight, which can still land. No other speed goes out behind it until it cannot."""
    rig = await open_rig(hass, freezer, temps=(85, TARGET))
    head = rig.heads[0]
    cid = head.entity_id
    try:
        head.lags = True
        await rig.temp(0, 71)
        before = write_states_of(rig.coord)[cid]
        assert before.pending is not None and before.pending.unconfirmed == {"fan"}
        sent = before.pending.written["fan"]
        rig.coord.fan.restore(cid, False, last=head.fan, prior="auto")
        rig.coord.room_state.changed()
        reconcile_startup(
            before, {"hvac_mode": "cool", "fan": head.fan}, rig.coord.heads.grid.read(cid), held=False,
        )
        rig.coord.arm_write_expiry(cid)
        assert before.dropped_fan is not None and before.dropped_fan[0] == sent
        calls = watch(monkeypatch, rig)
        await rig.temp(0, 73)  # wants a speed that is neither the one shown nor the one in flight
        await rig.later(30)
        assert calls == []
        if lands:
            await rig.report_fan()
            assert before.dropped_fan is None
            assert not before.blocks_fan("middle")
            assert not rig.coord.clock.waiting("head_write_expiry", cid)
            assert not rig.coord.fan.auto_is_on(cid)
            assert calls == []
        else:
            head.unreported_fan = None  # lost
            await rig.later(31)
            assert before.dropped_fan is None
            await replan(rig)
            assert [(service, payload["fan_mode"]) for service, payload in calls] == [("set_fan_mode", "middle")]
    finally:
        await rig.close()


async def test_a_wakeup_waits_for_this_coordinators_delivery_not_an_older_ones(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """Replies to a delivery are still coming in while it runs, and its end arms the wakeup. A
    call an older coordinator still has running ends in that one's queue, so it holds back none."""
    rig = await open_rig(hass, freezer, temps=(85, TARGET))
    cid = rig.heads[0].entity_id
    queue = rig.coord.deliveries
    record = write_states_of(rig.coord)[cid]
    try:
        issue(record, {"temperature": 71.0}, shows("cool", 72), at=rig.coord.clock())
        for owner, waits in [(queue, False), (SimpleNamespace(retired=True), True)]:
            queue._active[cid] = Delivery(owner=owner, act="cool", intent=())
            rig.coord.arm_write_expiry(cid)
            assert rig.coord.clock.waiting("head_write_expiry", cid) is waits
            del queue._active[cid]
    finally:
        queue._active.pop(cid, None)
        await rig.close()


async def test_a_cleanup_stop_across_a_reload_is_counted_and_holds_no_stop_back(
    hass: HomeAssistant, freezer: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A run in flight, the cleanup off of a retiring coordinator, then the reload: two calls
    reach the head. The reloaded coordinator's next run waits for both replies."""
    rig = await open_rig(hass, freezer, temps=(85, TARGET))
    head = rig.heads[0]
    cid = head.entity_id
    calls = watch(monkeypatch, rig)
    head.lags_commands = True
    try:
        await target(rig, 71)
        await rig.coord.deliveries.async_send_cleanup(cid, "set_hvac_mode", {"hvac_mode": "off"}, kind="vane_kick")
        assert [service for service, _ in calls] == ["set_temperature", "set_hvac_mode"]
        await rig.reload()
        await rig.later(41)
        record = write_states_of(rig.coord)[cid]
        assert record.pending is not None and record.preempted["target_temp_high"][0][0] == 71
        await target(rig, 74)
        assert len(calls) == 2
        await reply(rig)
        await reply(rig)
        assert not armed(rig.coord, "heal", (cid, "adopt"))
        await replan(rig)
        assert [payload.get("target_temp_high") for _, payload in calls] == [71, None, 74]
    finally:
        await rig.close()


async def delayed_cloud(hass: HomeAssistant) -> tuple[ComfortHead, Any]:
    hass.config.units = US_CUSTOMARY_SYSTEM
    head = ComfortHead("a", mode="cool", temperature=70)
    head.delayed = True
    await register(hass, {COMFORT: [head]})
    options = {ZONE_HEAD_TYPE: HEAD_TYPE_CLOUD, ZONE_DRIVE_OFFSET: 0, ZONE_CONFIRM_WAIT: 90}
    return head, await setup_rooms(hass, [(head, options)], temps=(85.0,))


async def test_superseded_cloud_target_arrives_after_both_windows(hass: HomeAssistant, freezer: Any) -> None:
    head, entry = await delayed_cloud(hass)
    cid = head.entity_id
    coord = entry.runtime_data
    eid = _eid(hass, entry, "_primary_target")
    try:
        await past_startup(hass, entry)
        for value in (72, 74):
            past_window(entry, cid, 61)
            await _set_target(hass, eid, value)
            await recompute(hass, entry)
        assert [p["temperature"] for service, p in head.received if service == "set_temperature"] == [72, 74]
        past_window(entry, cid, 91)
        for value in (72, 74):
            head.report(temperature=value)
            await hass.async_block_till_done()
            freezer.tick(6)
            async_fire_time_changed(hass, dt_util.utcnow())
            await hass.async_block_till_done()
            assert float(hass.states.get(eid).state) == 74
        head.report(temperature=72)
        await hass.async_block_till_done()
        assert armed(coord, "heal", (cid, "adopt"))
    finally:
        await hass.config_entries.async_remove(entry.entry_id)


async def test_classification_uses_the_startup_window(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch,
) -> None:
    head, entry = await delayed_cloud(hass)
    coord = entry.runtime_data
    cid = head.entity_id
    try:
        assert coord.heads.stale_report(cid, setpoint=74)
        with monkeypatch.context() as patch:
            patch.setattr(CloudWindowState, "stale", lambda *args, **kwargs: False)
            result = coord._read_report(
                cid, State(cid, "cool", {"temperature": 70}), State(cid, "cool", {"temperature": 74}),
            )
        assert result.field_actors["temperature"] == EXTERNAL
    finally:
        await hass.config_entries.async_remove(entry.entry_id)


@pytest.mark.parametrize("first", ["report", "timer"])
async def test_expiry_retries_a_lost_target_once_without_a_deferred_request(
    hass: HomeAssistant, freezer: Any, monkeypatch: pytest.MonkeyPatch, first: str,
) -> None:
    rig = await open_rig(hass, freezer, temps=(85, TARGET))
    head = rig.heads[0]
    cid = head.entity_id

    async def advance(seconds: float) -> None:
        # Let only the coordinator's own wakeups run. Rig.later also forces a plan.
        freezer.tick(seconds)
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done()

    try:
        for _ in range(5):
            await advance(12)
        head.lags_commands = True
        calls = watch(monkeypatch, rig)
        await _set_target(hass, rig.eid("_primary_target"), 71)
        assert len(head.unreported_commands) == 1
        head.unreported_commands.clear()
        for _ in range(5):
            await advance(11)
        state = write_states_of(rig.coord)[cid]
        assert state.pending and not state.desired_deferred
        assert rig.coord.clock.waiting("head_write_expiry", cid)
        if first == "report":
            freezer.tick(5.01)
            old = hass.states.get(cid)
            hass.states.async_set(cid, old.state, {**old.attributes, "current_temperature": 83.0})
            await hass.async_block_till_done()
        else:
            await advance(5.01)
        for _ in range(5):
            await advance(10)
        assert [payload["target_temp_high"] for service, payload in calls if service == "set_temperature"] == [71, 71]
        assert len(head.unreported_commands) == 1
        assert rig.coord.clock.waiting("head_write_expiry", cid)
    finally:
        await rig.close()


async def test_remote_pick_of_an_expired_fan_speed_is_held(hass: HomeAssistant, freezer: Any) -> None:
    rig = await open_rig(hass, freezer, temps=(76, TARGET))
    head = rig.heads[0]
    cid = head.entity_id
    try:
        head.lags = True
        await rig.temp(0, 72.2)
        for temp in (70.7, 70.2):
            head.unreported_fan = None
            await rig.temp(0, temp)
            await rig.later(61)
        assert head.fan_writes == ["high", "medium", "low", "quiet"]
        assert head.fan == "high"
        head.person_fan("medium")
        await hass.async_block_till_done()
        assert not rig.coord.fan.auto_is_on(cid)
        assert rig.fan_auto_switch() == "off"
        assert write_states_of(rig.coord)[cid].pending is None
        await rig.temp(0, 85)
        assert head.fan_writes == ["high", "medium", "low", "quiet"]
    finally:
        await rig.close()


@pytest.mark.parametrize("gate", ["dropped", "different_request"])
async def test_restart_cannot_retry_a_dropped_or_superseded_speed(
    hass: HomeAssistant, freezer: Any, gate: str,
) -> None:
    rig = await open_rig(hass, freezer, temps=(85, TARGET))
    head = rig.heads[0]
    cid = head.entity_id
    try:
        head.lags = True
        await rig.temp(0, 71)
        assert head.fan_writes == ["high", "low"]
        if gate == "dropped":
            state = write_states_of(rig.coord)[cid]
            rig.coord.fan.restore(cid, False, last=head.fan, prior="auto")
            reconcile_startup(
                state, {"hvac_mode": "cool", "fan": head.fan}, rig.coord.heads.grid.read(cid), held=False,
            )
            rig.coord.arm_write_expiry(cid)
            assert state.dropped_fan and state.dropped_fan[0] == "low"
        else:
            async with stopped(hass, rig.entry):
                await _set_temp(hass, SENSORS[0], 73)
            await rig.later(41)
            state = write_states_of(rig.coord)[cid]
            assert state.fan_deferred
        await rig.temp(0, 71)
        assert head.fan_writes == ["high", "low"]
        assert state.blocks_fan("low")
        assert rig.coord.clock.waiting("head_write_expiry", cid)
    finally:
        await rig.close()


async def test_standby_release_resumes_cooling_over_an_obsolete_fan_write(hass: HomeAssistant, freezer: Any) -> None:
    switch = "binary_sensor.standby"
    hass.states.async_set(switch, "off")
    rig = await open_rig(hass, freezer, temps=(85, TARGET), data={
        CONF_INHIBIT_ENTITY: switch, CONF_INHIBIT_ACTION: INHIBIT_ACTION_OFF, CONF_INHIBIT_ACTIVE_STATE: "on",
    })
    head = rig.heads[0]
    try:
        head.lags = True
        await rig.temp(0, 71)
        assert head.fan_writes == ["high", "low"]
        for setting, expected in (("on", "off"), ("off", "cool")):
            hass.states.async_set(switch, setting)
            await hass.async_block_till_done()
            await rig.settle()
            assert head.mode == expected
    finally:
        await rig.close()


@pytest.mark.parametrize("first", [69, 72])
def test_late_cloud_echo_passes_only_older_targets_across_restart(first: int) -> None:
    state = HeadWriteState(cloud=CloudWindowState(window_until=0, confirm_wait=90, startup=False))
    for index, target_value in enumerate(range(69, 75)):
        issue(state, {"temperature": target_value}, shows("cool", 68), at=index * 61, kind="cloud_batch")
    expire_write(state, now=400)
    assert state.pending is None
    restored = write_state_restored(write_state_record(state), now=401, deadline=491)
    assert restored
    for at, value in enumerate(range(first, 75), start=402):
        result = classify_report(restored, shows("cool", value), grid=PLAIN, now=at, now_wall=WALL)
        assert result.field_actors["temperature"] == MXZ_ECHO
        assert not restored.owns("temperature", value - 1, PLAIN)
    back = classify_report(restored, shows("cool", first), grid=PLAIN, now=410, now_wall=WALL)
    assert back.field_actors["temperature"] == EXTERNAL


async def test_a_restart_evaluation_that_needs_no_fan_call_also_spends_the_retry(
    hass: HomeAssistant, freezer: Any,
) -> None:
    rig = await open_rig(hass, freezer, temps=(85, TARGET))
    head = rig.heads[0]
    try:
        head.lags = True
        await rig.temp(0, 71)
        async with stopped(hass, rig.entry):
            await _set_temp(hass, SENSORS[0], 85)
        await rig.later(41)
        assert head.fan == "high"
        assert head.fan_writes == ["high", "low"]
        await rig.temp(0, 71)
        assert head.fan_writes == ["high", "low"]
    finally:
        await rig.close()


async def test_a_fan_baseline_after_lost_calls_lasts_only_while_unchanged(hass: HomeAssistant, freezer: Any) -> None:
    rig = await open_rig(hass, freezer, temps=(76, TARGET))
    head = rig.heads[0]
    try:
        head.lags = True
        await rig.temp(0, 72.2)
        for temp in (70.7, 70.2):
            head.unreported_fan = None
            await rig.temp(0, temp)
            await rig.later(61)
        assert head.fan == "high"
        assert head.fan_writes == ["high", "medium", "low", "quiet"]
        await rig.report_fan()  # quiet lands; high is still prior for bounce protection
        assert head.fan == "quiet"
        assert rig.fan_auto_switch() == "on"
        await rig.temp(0, 72.2)  # sends medium over quiet; high is no longer prior
        assert head.fan_writes == ["high", "medium", "low", "quiet", "medium"]
        await rig.person_fan("high")
        assert rig.fan_auto_switch() == "off"
    finally:
        await rig.close()


def test_cloud_late_ownership_survives_adoption_and_re_sending_shown_target() -> None:
    """An unshown cloud write can still land after a person's press or before a write back."""
    state = HeadWriteState(cloud=CloudWindowState(window_until=0, confirm_wait=90, startup=False))
    issue(state, {"temperature": 72}, shows("cool", 70), at=0, kind="cloud_batch")
    expire_write(state, now=91)
    assert state.pending is None and state.late["temperature"] == [72]
    assert mark_pressed(state, ("temperature",), shows("cool", 76), PLAIN)
    assert state.confirmed.temperature == 76
    assert classify_report(state, shows("cool", 72), previous=shows("cool", 76), grid=PLAIN, now=95, now_wall=WALL).field_actors["temperature"] == MXZ_ECHO

    state2 = HeadWriteState(cloud=CloudWindowState(window_until=0, confirm_wait=90, startup=False))
    issue(state2, {"temperature": 72}, shows("cool", 70), at=0, kind="cloud_batch")
    expire_write(state2, now=91)
    issue(state2, {"temperature": 70}, shows("cool", 70), at=95, kind="cloud_batch")
    assert classify_report(state2, shows("cool", 72), previous=shows("cool", 70), grid=PLAIN, now=100, now_wall=WALL).field_actors["temperature"] == MXZ_ECHO
    assert classify_report(state2, shows("cool", 70), previous=shows("cool", 72), grid=PLAIN, now=105, now_wall=WALL).field_actors["temperature"] == MXZ_ECHO


async def test_cloud_stale_report_stays_authoritative(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch,
) -> None:
    head, entry = await delayed_cloud(hass)
    coord = entry.runtime_data
    cid = head.entity_id
    try:
        with monkeypatch.context() as patch:
            patch.setattr(CloudWindowState, "stale", lambda *args, **kwargs: False)
            assert coord.heads.stale_report(cid, setpoint=74) is False
    finally:
        await hass.config_entries.async_remove(entry.entry_id)


async def test_expired_local_fan_commands_keep_shown_baseline_and_hold_expired_picks(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """Lost local fan commands leave the shown speed as prior, outside the expired command."""
    rig = await open_rig(hass, freezer, temps=(76, TARGET))
    head = rig.heads[0]
    try:
        head.lags = True
        await rig.temp(0, 72.2)
        for temp in (70.7, 70.2):
            head.unreported_fan = None
            await rig.temp(0, temp)
            await rig.later(61)
        assert head.fan == "high"
        assert head.fan_writes == ["high", "medium", "low", "quiet"]
        # Reconnect at the unchanged shown speed must not read as external.
        head._attr_available = False
        head.async_write_ha_state()
        await hass.async_block_till_done()
        head._attr_available = True
        head.async_write_ha_state()
        await hass.async_block_till_done()
        assert rig.fan_auto_switch() == "on"
        # Picking the expired prior command (low) must still hold as a manual choice.
        head.person_fan("low")
        await hass.async_block_till_done()
        assert rig.fan_auto_switch() == "off"
    finally:
        await rig.close()


@pytest.mark.parametrize(("report", "expected_auto"), [("high", "on"), ("medium", "off")])
async def test_expired_then_landed_local_fan_reports_hold_the_expired_speed(
    hass: HomeAssistant, freezer: Any, report: str, expected_auto: str,
) -> None:
    """After a lost local fan speed expires and a newer speed lands, bouncing to the shown
    baseline stays owned and picking the expired speed holds."""
    rig = await open_rig(hass, freezer, temps=(76, TARGET))
    head = rig.heads[0]
    try:
        head.lags = True
        await rig.temp(0, 72.2)  # sends medium over high
        head.unreported_fan = None
        await rig.temp(0, 70.7)  # deferred behind medium
        await rig.later(61)  # medium expires; sends low while head still shows high
        assert head.fan == "high"
        assert head.fan_writes == ["high", "medium", "low"]
        await rig.report_fan()  # low lands
        assert head.fan == "low"
        assert rig.fan_auto_switch() == "on"

        head.person_fan(report)
        await hass.async_block_till_done()
        assert rig.fan_auto_switch() == expected_auto
    finally:
        await rig.close()


async def test_bounced_confirmed_fan_speed_stays_owned(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """A confirmed fan speed that bounces back to prior before the next send has no expiry
    and stays owned until the next distinct command."""
    rig = await open_rig(hass, freezer, temps=(76, TARGET))
    head = rig.heads[0]
    try:
        head.lags = True
        await rig.temp(0, 72.2)  # sends medium over high
        await rig.report_fan()  # medium lands
        assert head.fan == "medium"
        hass.states.async_set(SENSORS[0], "70.7", {"unit_of_measurement": "°F"})
        head.person_fan("high")  # bounce back to prior (not a hold)
        await hass.async_block_till_done()
        assert rig.fan_auto_switch() == "on"
        assert head.fan_writes == ["high", "medium", "low"]
        await rig.report_fan()  # low lands
        assert head.fan == "low"
        head.person_fan("high")
        await hass.async_block_till_done()
        assert rig.fan_auto_switch() == "off"
    finally:
        await rig.close()


@pytest.mark.parametrize("via_read", [False, True], ids=["async_apply", "read"])
async def test_post_restart_manual_fan_pick_releases_pending_fan_and_unblocks_delivery(
    hass: HomeAssistant, freezer: Any, via_read: bool,
) -> None:
    """A manual fan pick made while HA was down and reconciled via async_apply or read must
    clear HEAD_WRITE_FAN from pending, cancel head_write_expiry, and never block setpoints."""
    rig = await open_rig(hass, freezer, temps=(85, TARGET))
    head = rig.heads[0]
    cid = head.entity_id
    try:
        head.lags = True
        await rig.temp(0, 71)  # cooling at target=70, temp=71; sends fan="low"
        assert head.fan_writes == ["high", "low"]
        assert write_states_of(rig.coord)[cid].pending is not None
        async with stopped(hass, rig.entry):
            head._attr_fan_mode = "quiet"
            head.async_write_ha_state()
        if via_read:
            # Lower target during startup quiet so calls is non-empty when quiet ends -> read() path.
            await _set_target(hass, rig.eid("_primary_target"), 68.0)
        await rig.later(41)  # startup quiet ends; reconciles quiet -> Fan auto OFF
        record = write_states_of(rig.coord)[cid]
        assert rig.fan_auto_switch() == "off"
        assert record.pending is None
        assert not rig.coord.clock.waiting("head_write_expiry", cid)
        if not via_read:
            await _set_target(hass, rig.eid("_primary_target"), 68.0)
            await rig.settle()
        assert head.target_temperature_high == 68.0
    finally:
        await rig.close()


@pytest.mark.parametrize("phase", ["after_wait", "during_wait", "restart"])
async def test_lagging_cloud_fan_echo_more_than_two_writes_behind_does_not_hold(
    hass: HomeAssistant, phase: str,
) -> None:
    """A cloud head lagging >2 MXZ fan writes must not falsely latch Fan auto off when its
    earliest write arrives (on report, after confirm_wait closes, or across a reload)."""
    head, entry = await delayed_cloud(hass)
    cid = head.entity_id
    try:
        await past_startup(hass, entry)
        # Step through three distinct fan speeds while the delayed cloud head still shows "auto".
        for _ in range(3):
            past_window(entry, cid, 301)
            await recompute(hass, entry)
        sent = [p["fan_mode"] for service, p in head.received if service == "set_fan_mode"]
        assert sent == ["low", "medium", "high"]
        coord = entry.runtime_data
        assert coord.fan.auto_is_on(cid)

        if phase == "after_wait":
            past_window(entry, cid, 91)
            head.report(fan="low")
            await hass.async_block_till_done()
            assert coord.fan.auto_is_on(cid)
            await recompute(hass, entry)
            assert coord.fan.auto_is_on(cid)
        elif phase == "during_wait":
            # Arrives inside confirm_wait (stale), then confirm_wait closes while head still shows "low".
            head.report(fan="low")
            await hass.async_block_till_done()
            assert coord.fan.auto_is_on(cid)
            past_window(entry, cid, 91)
            await recompute(hass, entry)
            assert coord.fan.auto_is_on(cid)
        else:
            head.report(fan="low")
            await hass.async_block_till_done()
            await hass.config_entries.async_reload(entry.entry_id)
            await hass.async_block_till_done()
            coord = entry.runtime_data
            await past_startup(hass, entry)
            assert coord.fan.auto_is_on(cid)

        # Once the head catches up to "high", a later report of "low" is a real manual pick.
        past_window(entry, cid, 91)
        head.report(fan="high")
        await hass.async_block_till_done()
        assert coord.fan.auto_is_on(cid)
        head.report(fan="low")
        await hass.async_block_till_done()
        assert not coord.fan.auto_is_on(cid)
    finally:
        await hass.config_entries.async_remove(entry.entry_id)


async def _three_delayed_fan_writes(hass: HomeAssistant, entry: Any, head: ComfortHead) -> None:
    await past_startup(hass, entry)
    for _ in range(3):
        past_window(entry, head.entity_id, 301)
        await recompute(hass, entry)
    assert [p["fan_mode"] for service, p in head.received if service == "set_fan_mode"] == [
        "low", "medium", "high",
    ]


async def test_thermostat_auto_keeps_delayed_cloud_fan_writes(hass: HomeAssistant) -> None:
    head, entry = await delayed_cloud(hass)
    cid = head.entity_id
    try:
        await _three_delayed_fan_writes(hass, entry, head)
        await hass.services.async_call("climate", "set_fan_mode", {
            "entity_id": _eid(hass, entry, "_primary_thermostat"), "fan_mode": "auto",
        }, blocking=True)
        await hass.async_block_till_done()
        assert [p["fan_mode"] for service, p in head.received if service == "set_fan_mode"] == [
            "low", "medium", "high", "auto",
        ]
        assert entry.runtime_data.fan.auto_is_on(cid)
        past_window(entry, cid, 91)
        head.report(fan="low")
        await hass.async_block_till_done()
        await recompute(hass, entry)
        assert entry.runtime_data.fan.auto_is_on(cid)
    finally:
        await hass.config_entries.async_remove(entry.entry_id)


async def test_rollback_reader_can_recognize_each_delayed_cloud_speed(hass: HomeAssistant) -> None:
    """3.23.0 reads only the pair and older_fan_commands to recognize its writes."""
    head, entry = await delayed_cloud(hass)
    cid = head.entity_id
    try:
        await _three_delayed_fan_writes(hass, entry, head)
        coord = entry.runtime_data
        saved = coord.room_state.record()["fan"][cid]
        assert saved == coord.fan.record(cid).as_dict()
        assert saved["held"] is False
        attrs = hass.states.get(_eid(hass, entry, "_primary_fan_auto")).attributes
        for data in (saved, attrs):
            assert data["last_fan_command"] == "high"
            assert data["prior_fan_command"] == "medium"
            assert data.get("older_fan_commands") == ["low"]
            assert "fan_upgrade_pending" not in data
        head.report(fan="high")
        await hass.async_block_till_done()
        assert "older_fan_commands" not in coord.room_state.record()["fan"][cid]
    finally:
        await hass.config_entries.async_remove(entry.entry_id)
