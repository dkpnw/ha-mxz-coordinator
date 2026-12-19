"""Wire calls and replies on invented heads, including calls across coordinator lifetimes."""

from __future__ import annotations

from typing import Any

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from hypothesis import example, given
from hypothesis import strategies as st

from custom_components.mxz_coordinator.delivery import DeliveryQueue
from custom_components.mxz_coordinator.head_writes import (
    EXTERNAL,
    MXZ_ECHO,
    CloudWindowState,
    FanEchoState,
    HeadWriteState,
    classify_report,
    expire_write,
    issue_or_extend_pending,
    mark_pressed,
    reconcile_startup,
    refuse_write,
    shadow_tally_of,
    write_state_record,
    write_state_restored,
    write_states_of,
)
from tests.peek import armed
from tests.property_rig import TARGET, Rig, open_rig
from tests.test_drive import _set_target
from tests.test_one_write_shadow import PLAIN, WALL, issue, shows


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
        assert not shadow_tally_of(rig.coord)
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
@given(st.lists(st.sampled_from(["run", "park", "refuse_stop", "wait"]), min_size=1, max_size=20))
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
        assert sum(now < end for end in deadlines) <= 1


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
        reply = classify_report(restored, shows("cool", fan="high"), previous=old, grid=PLAIN, now=20, now_wall=WALL)
        assert reply.field_actors["fan"] == MXZ_ECHO
    else:
        expire_write(restored, now=69)
        assert restored.blocks_fan("auto")
        expire_write(restored, now=70)
    assert not restored.blocks_fan("auto")
    assert restored.fan == FanEchoState("medium", "medium")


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
        for token in ("quiet", "low"):
            freezer.tick(0.3)
            head.person_fan(token)
            await hass.async_block_till_done()
            assert not rig.coord.fan.auto_is_on(cid)
            assert record.fan.last == token
            assert record.pending is None
            assert not shadow_tally_of(rig.coord)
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
        assert not shadow_tally_of(rig.coord)
    finally:
        await rig.close()


@pytest.mark.parametrize("phase", ["running", "disabled", "unavailable", "coordinator_off"])
async def test_expiry_saves_a_restored_park_without_a_compute(
    hass: HomeAssistant, freezer: Any, monkeypatch: pytest.MonkeyPatch, phase: str,
) -> None:
    from tests.test_parked_setpoint import ParkedHead, _house, _wall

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
    assert state.pending.field_copies("fan")[0].until == 60
    for field, value in first.items():
        assert state.preempted[field][0][:2] == (value, 61)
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
    assert state.preempted["hvac_mode"][0][:2] == ("cool", 60)
    expire_write(state, now=60)
    assert not state.blocks_delivery()
