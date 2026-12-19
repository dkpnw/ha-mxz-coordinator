"""Wire calls and replies on invented heads, including calls across coordinator lifetimes."""

from __future__ import annotations

from typing import Any

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from hypothesis import given, strategies as st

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
            head.person_fan(token)
            await hass.async_block_till_done()
            assert not rig.coord.fan.auto_is_on(cid)
            assert record.fan.last == token
            assert record.pending is None
            assert not shadow_tally_of(rig.coord)
    finally:
        await rig.close()
