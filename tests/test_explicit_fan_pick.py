"""A fan speed asked for on the room's thermostat is held until Auto is asked for.

``climate.set_fan_mode`` on an MXZ room thermostat, from a person or an automation, names a
speed. MXZ used to send it on and then work out from the head's next report whether a person
had picked it, the way it has to for a press on the wall remote. A report of a speed MXZ wrote
itself is never read as a pick, so asking for the speed boost was already running, or for the
one it ran just before, held nothing: boost wrote over it at the next change of temperature.
Of five automatic speeds by five asked-for speeds, 16 of 25 held.

The request now carries the fact. The speed is held from the moment it is asked for: before
the head shows it, if the head refuses it, across a restart, and whatever older write of MXZ's
a slow head shows in between. Auto on the thermostat, or the room's Fan auto switch, hands the
fan back. Once the head has shown the speed, the hold is an ordinary one, and a change at the
wall remote is read as it always was.

All rooms, heads, sensors and values are invented; nothing here is a hardware result.
"""

from __future__ import annotations

from dataclasses import fields, replace
from datetime import timedelta
from typing import Any

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from hypothesis import given
from hypothesis import strategies as st

from custom_components.mxz_coordinator.const import (
    CONF_INHIBIT_ACTION,
    CONF_INHIBIT_ACTIVE_STATE,
    CONF_INHIBIT_ENTITY,
    FAN_AUTO,
    FAN_LADDER,
    IDLE_ACTION_FAN_ONLY,
    INHIBIT_ACTION_OFF,
    MODE_COOL,
)
from custom_components.mxz_coordinator.fan_ladder import FanLadder
from custom_components.mxz_coordinator.fan_latch import (
    FanLatch,
    FanLimits,
    FanRecord,
    FanReports,
    fan_auto,
    fan_pick,
    fan_record,
    fan_step,
    hold_at,
    observe_fan,
    restored,
)
from custom_components.mxz_coordinator.head_writes import FanEchoState
from tests.property_rig import PURE, TARGET, Rig, open_rig
from tests.restart import stopped
from tests.room_state_store import (
    EARLIER_FAN_RECORD_KEYS,
    fan_saved_as_the_earlier_release_left_it,
    forget_saved_fan,
)

# A room this far over its target in cool runs boost at this speed, reached from high.
AUTOMATIC = {
    "high": TARGET + 6,
    "middle": TARGET + 3.2,
    "medium": TARGET + 2.2,
    "low": TARGET + 1.2,
    "quiet": TARGET + 0.3,
}
# Where the audit looked: Fan auto fifteen seconds after the request.
LOOKED_AFTER = 15


async def _running_at(hass: HomeAssistant, freezer: Any, speed: str, **kwargs: Any) -> Rig:
    """The first room cooling with boost at ``speed``, come down to from high as its room
    closed in on the target; the head shows it."""
    rig = await open_rig(hass, freezer, temps=(AUTOMATIC["high"], TARGET), **kwargs)
    assert rig.heads[0].fan == "high"
    await rig.temp(0, AUTOMATIC[speed])
    assert (rig.heads[0].mode, rig.heads[0].fan) == ("cool", speed)
    assert rig.fan_auto_switch() == "on"
    return rig


async def _ask(rig: Rig, speed: str) -> None:
    """``climate.set_fan_mode`` on the first room's thermostat, as a person or an automation
    calls it."""
    await rig.hass.services.async_call(
        "climate", "set_fan_mode",
        {"entity_id": rig.eid("_primary_thermostat"), "fan_mode": speed}, blocking=True,
    )
    await rig.hass.async_block_till_done()


async def _boost_would_move(rig: Rig, held: str) -> None:
    """The room's temperature moves to where boost would write another speed than ``held``."""
    await rig.temp(0, AUTOMATIC["low" if held == "high" else "high"])


def _held(rig: Rig) -> bool:
    return rig.fan_auto_switch() == "off" and rig.fan_held()


# -- acceptance 4: the five by five ----------------------------------------------------------
@pytest.mark.parametrize("asked", FAN_LADDER)
@pytest.mark.parametrize("automatic", FAN_LADDER)
async def test_a_speed_asked_for_on_the_thermostat_holds_from_any_automatic_speed(
    hass: HomeAssistant, freezer: Any, automatic: str, asked: str,
) -> None:
    """Five automatic speeds by five asked-for speeds. Each is held fifteen seconds later and
    after the temperature moves: Fan auto is off, the head keeps the speed and MXZ writes it
    no other. Before the fix nine of the 25 were written over: the five that asked for the
    speed boost was running, and the four that asked for high, which boost ran just before."""
    rig = await _running_at(hass, freezer, automatic)
    head = rig.heads[0]
    await _ask(rig, asked)
    written = len(head.fan_writes)
    await rig.later(LOOKED_AFTER)
    assert _held(rig)
    await _boost_would_move(rig, asked)
    assert _held(rig)
    assert head.fan == asked
    assert head.fan_writes[written:] == []
    await rig.close()


# -- Auto hands the fan back -----------------------------------------------------------------
@pytest.mark.parametrize("asked", ["medium", "high"])
async def test_auto_on_the_thermostat_releases_the_hold(
    hass: HomeAssistant, freezer: Any, asked: str,
) -> None:
    rig = await _running_at(hass, freezer, "medium")
    await _ask(rig, asked)
    await rig.later(LOOKED_AFTER)
    assert _held(rig)
    await _ask(rig, "auto")
    await rig.settle()
    assert rig.fan_auto_switch() == "on"
    assert rig.fan_held() is False
    await rig.temp(0, AUTOMATIC["low"])
    assert rig.heads[0].fan == "low"  # boost drives the fan again
    await rig.close()


async def test_the_fan_auto_switch_releases_the_hold(hass: HomeAssistant, freezer: Any) -> None:
    rig = await _running_at(hass, freezer, "medium")
    await _ask(rig, "medium")
    await rig.later(LOOKED_AFTER)
    assert _held(rig)
    await rig.switch("_primary_fan_auto", True)
    assert rig.fan_held() is False
    await rig.temp(0, AUTOMATIC["high"])
    assert rig.heads[0].fan == "high"
    await rig.close()


# -- before the head shows it ----------------------------------------------------------------
async def _earlier_boost(rig: Rig, *tokens: str) -> None:
    """Reproduce commands already queued by an earlier release before the gate existed."""
    head = rig.heads[0]
    for token in tokens:
        rig.coord.fan._wrote(head.entity_id, token)
        await rig.coord.deliveries.async_send(head.entity_id, "set_fan_mode", {"fan_mode": token})


async def test_the_hold_stands_while_a_slow_head_still_shows_older_speeds(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """The head is slow: it has shown high, and medium, low and auto are still on their way to
    it when low is asked for. It then shows each write in turn. None of them ends the hold,
    the auto MXZ wrote itself included, and MXZ writes nothing over the speed asked for."""
    rig = await open_rig(hass, freezer, temps=(AUTOMATIC["high"], TARGET), lags=True)
    head = rig.heads[0]
    assert await rig.report_next_fan()
    assert head.fan == "high"
    await rig.temp(0, AUTOMATIC["medium"])
    await rig.temp(0, AUTOMATIC["low"])
    await rig.temp(0, TARGET - 1)  # satisfied: the fan is handed back to auto
    assert head.fan == "high"
    assert head.fan_writes == ["high", "medium"]
    await _earlier_boost(rig, "low", "auto")
    assert list(dict.fromkeys(head.fan_writes)) == ["high", "medium", "low", "auto"]
    await _ask(rig, "low")
    written = len(head.fan_writes)
    assert head.fan_writes[-1] == "low"
    assert _held(rig)
    shown = []
    while await rig.report_next_fan():
        shown.append(head.fan)
        assert _held(rig), shown
    assert shown[-1] == "low"
    assert "auto" in shown  # MXZ's own earlier hand-back came through on the way
    await rig.temp(0, AUTOMATIC["high"])
    assert _held(rig)
    assert head.fan_writes[written:] == []
    await rig.close()


async def test_once_the_head_shows_the_speed_auto_at_the_remote_releases_it_as_before(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """The inference for the wall remote is unchanged: after the head has shown the speed
    asked for, a person's auto there hands the fan back and another speed there moves the hold."""
    rig = await _running_at(hass, freezer, "medium")
    await _ask(rig, "medium")
    await rig.later(LOOKED_AFTER)
    assert _held(rig)
    await rig.person_fan("quiet")
    assert _held(rig)
    await _boost_would_move(rig, "quiet")
    assert rig.heads[0].fan == "quiet"
    await rig.person_fan("auto")
    assert rig.fan_auto_switch() == "on"
    assert rig.fan_held() is False
    await rig.close()


async def test_a_speed_boost_wrote_shown_at_the_remote_is_still_not_read_as_a_pick(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """The caution kept for a change with no known sender: the head showing the speed boost
    ran just before can be a late report of MXZ's own write, so it holds nothing."""
    rig = await _running_at(hass, freezer, "medium")
    await rig.person_fan("high")
    assert rig.fan_auto_switch() == "on"
    assert rig.fan_held() is False
    await rig.close()


# -- auto at the head's remote hands the fan back, shown or not -------------------------------
async def test_auto_at_the_remote_hands_back_a_speed_shown_by_a_head_that_skipped_a_write(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """The head shows only its latest write. It shows boost's high, boost writes medium, and
    high is asked for before the head has shown the medium: the head then shows high and never
    the medium. MXZ cannot tell that high from the one it showed before, so the speed stays
    waiting, and it is held. Auto at the head's remote, an hour on, is no write of MXZ's: it
    hands the fan back, and boost drives the fan again."""
    rig = await open_rig(hass, freezer, temps=(AUTOMATIC["high"], TARGET), lags=True)
    head = rig.heads[0]
    assert await rig.report_next_fan()
    assert head.fan == "high"
    await rig.temp(0, AUTOMATIC["medium"])
    assert (head.fan, head.fan_writes[-1]) == ("high", "medium")
    await _ask(rig, "high")
    await rig.report_fan()
    assert head.fan == "high"
    await rig.later(3600)
    assert _held(rig)
    written = len(head.fan_writes)
    await _boost_would_move(rig, "high")
    assert _held(rig)
    assert head.fan_writes[written:] == []
    await rig.person_fan("auto")
    assert rig.fan_auto_switch() == "on"
    assert rig.fan_held() is False
    await rig.temp(0, AUTOMATIC["high"])
    assert head.fan_writes[written:] != []  # boost drives the fan again
    await rig.close()


async def test_auto_at_the_remote_hands_back_a_speed_the_head_never_showed(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """The head takes the call and never shows the speed. It is held all the same, until a
    person sets auto at the head's remote."""
    rig = await open_rig(hass, freezer, temps=(AUTOMATIC["high"], TARGET), lags=True)
    head = rig.heads[0]
    assert await rig.report_next_fan()
    await _ask(rig, "quiet")
    await rig.later(3600)
    assert head.fan == "high"
    assert _held(rig)
    written = len(head.fan_writes)
    await rig.person_fan("auto")
    assert rig.fan_auto_switch() == "on"
    assert rig.fan_held() is False
    await rig.temp(0, AUTOMATIC["medium"])
    assert head.fan_writes[written:] != []
    await rig.close()


@pytest.mark.parametrize("restarts", [False, True], ids=["running", "over_a_restart"])
async def test_the_auto_a_head_showed_when_the_speed_was_asked_for_does_not_hand_it_back(
    hass: HomeAssistant, freezer: Any, restarts: bool,
) -> None:
    """The room is satisfied and its head shows the auto MXZ handed it back to. High is asked
    for, and the head is slow to show it: the auto it goes on showing is the one from before the
    request, not a person's, so the hold stands, across a stop and a start too. Once the head
    shows high the hold is an ordinary one, and auto at the remote hands the fan back."""
    rig = await _running_at(hass, freezer, "medium")
    head = rig.heads[0]
    await rig.temp(0, TARGET - 1)
    assert head.fan == "auto"
    head.lags = True
    await _ask(rig, "high")
    assert (head.fan, head.fan_writes[-1]) == ("auto", "high")
    await rig.later(LOOKED_AFTER)
    assert _held(rig)
    if restarts:
        await rig.restart()
        assert head.fan == "auto"
        assert _held(rig)
    written = len(head.fan_writes)
    await rig.temp(0, AUTOMATIC["medium"])
    assert _held(rig)
    assert head.fan_writes[written:] == []
    await rig.report_fan()
    assert head.fan == "high"
    assert _held(rig)
    await rig.person_fan("auto")
    assert rig.fan_held() is False
    await rig.close()


# -- a head behind on an auto MXZ sent, when the memory of it is replaced ----------------------
async def _the_head_shows_the_rest_and_the_hold_stands(rig: Rig, asked: str) -> None:
    """The head shows every write MXZ sent it, oldest first, then the room's temperature moves
    and it shows what was written since. The speed asked for is still held and is the last
    thing the head was sent."""
    head = rig.heads[0]
    while await rig.report_next_fan():
        pass
    await rig.later(60)
    await rig.temp(0, AUTOMATIC["low"])
    while await rig.report_next_fan():
        pass
    await rig.later(60)
    assert _held(rig), head.fan_writes
    assert head.fan_writes[-1] == asked, head.fan_writes
    assert head.fan == asked


async def test_fan_auto_on_while_an_auto_of_mxzs_is_unshown_keeps_it_as_still_to_come(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """Boost ran high, handed the fan back to auto, and runs high again; the head shows the
    high and has yet to show the auto. Fan auto is turned on (it already reads on), and then
    medium is asked for. The head then shows the auto MXZ sent it. Nobody touched the remote,
    so the medium is still held."""
    rig = await open_rig(hass, freezer, temps=(AUTOMATIC["high"], TARGET), lags=True)
    assert await rig.report_next_fan()  # the head shows boost's high
    await rig.temp(0, TARGET)  # satisfied: MXZ writes auto, not shown yet
    await rig.temp(0, AUTOMATIC["high"])  # calling again: boost wants high, which shows
    assert (rig.heads[0].fan, rig.heads[0].fan_writes[-1]) == ("high", "auto")
    await rig.switch("_primary_fan_auto", True)
    await _ask(rig, "medium")
    await _the_head_shows_the_rest_and_the_hold_stands(rig, "medium")
    await rig.close()


async def test_a_restart_between_auto_and_a_speed_keeps_the_auto_as_still_to_come(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """Medium and then Auto are asked for, and the head has shown neither when Home Assistant
    stops. After the start boost writes medium, and low is asked for. The head then shows
    the Auto it was sent before the stop. Nobody touched the remote, so the low is still held."""
    rig = await open_rig(hass, freezer, temps=(TARGET, TARGET), lags=True)
    await _ask(rig, "medium")
    await _ask(rig, "auto")
    await rig.settle()
    await rig.restart()
    rig.heads[0].lags = True
    await rig.temp(0, AUTOMATIC["medium"])  # boost writes medium
    head = rig.heads[0]
    assert head.fan_writes[:3] == ["medium", "auto", "medium"]
    assert set(head.fan_writes[3:]) <= {"medium"}  # a rewrite of the same speed, at most
    assert head.fan == "auto"  # the one it has shown since the example began
    await _ask(rig, "low")
    await _the_head_shows_the_rest_and_the_hold_stands(rig, "low")
    await rig.close()


async def test_a_speed_set_at_the_remote_keeps_an_unshown_auto_of_mxzs_as_still_to_come(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """Auto is asked for and the head has yet to show it when a person sets low at its remote,
    which it shows at once. Then high is asked for. The head goes on to show the Auto it was
    sent, and the high. That auto is MXZ's own, so the high is still held."""
    rig = await open_rig(hass, freezer, temps=(TARGET, TARGET), lags=True)
    await _ask(rig, "auto")  # sent, not shown yet
    await rig.person_fan("low")
    assert _held(rig)
    await _ask(rig, "high")
    await _the_head_shows_the_rest_and_the_hold_stands(rig, "high")
    await rig.close()


@pytest.mark.parametrize("saved_in", ["the_room_state_store", "the_fan_auto_switch"])
async def test_a_hold_set_at_the_remote_keeps_an_unshown_auto_of_mxzs_across_a_restart(
    hass: HomeAssistant, freezer: Any, saved_in: str,
) -> None:
    """Auto is asked for, and a person sets low at the remote before the head shows it: the
    low is held, and Home Assistant stops and starts. A hold's record keeps nothing of the echo
    memory, but the Auto is still on its way to the head and the record says so, in the room
    state store and beside the Fan auto switch alike. High is asked for after the start, and
    the head then shows the Auto: the high is still held."""
    rig = await open_rig(hass, freezer, temps=(TARGET, TARGET), lags=True)
    head = rig.heads[0]
    await _ask(rig, "auto")
    await rig.person_fan("low")
    assert _held(rig)
    switch = rig.hass.states.get(rig.eid("_primary_fan_auto"))
    assert switch.attributes["fan_queue"] == ["low", "auto"]
    async with stopped(rig.hass, rig.entry):
        if saved_in == "the_fan_auto_switch":
            await forget_saved_fan(rig.hass, rig.entry)
    await rig.settle()
    head.lags = True
    assert _held(rig)
    await _ask(rig, "high")
    await _the_head_shows_the_rest_and_the_hold_stands(rig, "high")
    await rig.close()


@pytest.mark.parametrize(
    "start", [None, "the_room_state_store", "the_fan_auto_switch", "a_crash"],
    ids=[
        "no_start", "a_start_from_the_room_state_store", "a_start_from_the_fan_auto_switch",
        "a_start_after_a_crash",
    ],
)
async def test_a_start_keeps_boosts_unshown_auto_with_no_request_behind_it(
    hass: HomeAssistant, freezer: Any, start: str | None,
) -> None:
    """Boost ran high and the head showed it. The room is satisfied, MXZ sends auto, and the
    head has yet to show it when a person sets low at the remote: the low is held, and nothing
    was asked for on the thermostat. Home Assistant stops and starts, and medium is asked for.
    The head then shows the auto MXZ sent it before the stop. Nobody set that auto, so the
    medium is still held, as it is with no start, and as it was before a thermostat request
    carried its own hold. A crash writes nothing as Home Assistant goes down: the room state
    store has the auto from the moment it went out, and the low from when the head showed it."""
    rig = await open_rig(hass, freezer, temps=(AUTOMATIC["high"], TARGET), lags=True)
    head = rig.heads[0]
    assert await rig.report_next_fan()  # the head shows boost's high
    await rig.temp(0, TARGET)  # satisfied: MXZ sends auto, not shown yet
    assert (head.fan, head.fan_writes[-1]) == ("high", "auto")
    await rig.person_fan("low")
    assert _held(rig)
    if start is not None:
        await rig.later(0)  # a store write scheduled for now lands
        async with stopped(rig.hass, rig.entry, crash=start == "a_crash"):
            if start == "the_fan_auto_switch":
                await forget_saved_fan(rig.hass, rig.entry)
        await rig.settle()
        head.lags = True
        assert _held(rig)
    await _ask(rig, "medium")
    assert _held(rig)
    await _the_head_shows_the_rest_and_the_hold_stands(rig, "medium")
    await rig.close()


# -- the first start after an upgrade: the earlier release's records ----------------------------
UPGRADE_STARTS = {
    "start_old_record": {},
    "start_old_fan_auto_record_only": {"store_fan": False},
    "start_old_no_store": {"store": False},
}


async def _stops_and_starts_as_an_upgrade(rig: Rig, *, store: bool = True, store_fan: bool = True) -> None:
    """Home Assistant stops on the release before a fan record kept the writes its head has yet
    to show, and starts on this one: what is saved is what that release wrote. ``store_fan``
    False leaves the Fan auto switch's record alone to say it, and ``store`` False leaves no
    room state store."""
    await rig.later(0)  # a store write scheduled for now lands
    async with stopped(rig.hass, rig.entry):
        taken = await fan_saved_as_the_earlier_release_left_it(
            rig.hass, rig.entry, [rig.eid("_primary_fan_auto"), rig.eid("_secondary_fan_auto")],
            store=store,
        )
        # The premise: this release had saved the auto the head has yet to show, and the
        # earlier one's records do not have it.
        assert f"{rig.eid('_primary_fan_auto')} state: fan_queue" in taken, taken
        if store:
            assert f"store {rig.heads[0].entity_id}: fan_queue" in taken, taken
            if not store_fan:
                await forget_saved_fan(rig.hass, rig.entry)
    await rig.settle()


@pytest.mark.parametrize("remote", [True, False], ids=["remote_low", "boost_only"])
@pytest.mark.parametrize("case", ["no_start", "start", *UPGRADE_STARTS])
async def test_a_speed_asked_for_after_the_upgrade_start_is_held_as_the_earlier_release_held_it(
    hass: HomeAssistant, freezer: Any, case: str, remote: bool,
) -> None:
    """Boost ran high and the head showed it. The room is satisfied, MXZ sends auto, and the
    head has yet to show it. In one history a person then sets low at the remote, which is
    held; in the other boost keeps driving. Home Assistant stops and starts, and medium is
    asked for on the thermostat. The head then shows what it was sent, oldest first, and the
    room calls again.

    The medium is held at the end and is the last thing the head was sent: with no start, with
    a start from this release's records, and with the first start after an upgrade, where the
    records are the earlier release's and say nothing of the auto still on its way. That
    release kept the medium in this history (the head's report of it was read as a pick), so
    this one must. The earlier release's record is read from the room state store and the Fan
    auto switch, from the switch alone, and with no room state store at all."""
    rig = await open_rig(hass, freezer, temps=(AUTOMATIC["high"], TARGET), lags=True)
    head = rig.heads[0]
    assert await rig.report_next_fan()  # the head shows boost's high
    await rig.temp(0, TARGET)  # satisfied: MXZ sends auto, not shown yet
    assert (head.fan, head.fan_writes[-1]) == ("high", "auto")
    if remote:
        await rig.person_fan("low")
        assert _held(rig)
    if case != "no_start":
        if case == "start":
            await rig.later(0)
            await rig.restart()
        else:
            await _stops_and_starts_as_an_upgrade(rig, **UPGRADE_STARTS[case])
        head.lags = True
        assert rig.fan_auto_switch() == ("off" if remote else "on")
    await _ask(rig, "medium")
    assert _held(rig)
    await _the_head_shows_the_rest_and_the_hold_stands(rig, "medium")
    await rig.close()


async def test_what_an_upgrade_start_does_not_know_is_kept_across_the_next_start(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """The first start after an upgrade reads the earlier release's record of a low held at the
    remote, with an auto of MXZ's still on its way to the head. Nothing is asked for, and Home
    Assistant stops and starts again, now from this release's own records. They say that what
    the head has yet to show is not known, so medium asked for after the second start is not
    ended by that auto either."""
    rig = await open_rig(hass, freezer, temps=(AUTOMATIC["high"], TARGET), lags=True)
    head = rig.heads[0]
    assert await rig.report_next_fan()
    await rig.temp(0, TARGET)
    await rig.person_fan("low")
    await _stops_and_starts_as_an_upgrade(rig)
    switch = rig.hass.states.get(rig.eid("_primary_fan_auto"))
    assert switch.attributes["fan_queue"] == ["low", None]
    await rig.later(0)
    await rig.restart()
    head.lags = True
    assert _held(rig)
    await _ask(rig, "medium")
    await _the_head_shows_the_rest_and_the_hold_stands(rig, "medium")
    # The head has shown a write sent since: nothing from before it is still to come.
    assert None not in rig.hass.states.get(rig.eid("_primary_fan_auto")).attributes["fan_queue"]
    await rig.close()


async def test_once_the_head_shows_a_write_sent_since_the_upgrade_start_auto_at_the_remote_is_read(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """What an upgrade start does not know ends: the caution is for the head's first report of
    a write sent since. Boost drives after the upgrade start, the room calls, MXZ sends low and
    the head shows it. Medium is then asked for, and before the head shows it a person sets
    auto at the remote. MXZ sent this head no auto that it has yet to show, so the auto hands
    the fan back.

    The head then shows the medium it was sent. A write from before the upgrade can still be on
    its way here (the next test), so until MXZ has sent this head more writes since the start
    than any head lags, that report is read as the earlier release read it: a speed MXZ did not
    write after the auto, held. The earlier release ends this history held too."""
    rig = await open_rig(hass, freezer, temps=(AUTOMATIC["high"], TARGET), lags=True)
    head = rig.heads[0]
    assert await rig.report_next_fan()
    await rig.temp(0, TARGET)
    # The earlier release retried auto before the first reply. The head
    # cannot show a second transition to auto, so one copy stays unshown.
    assert head.fan_writes == ["high", "auto"]
    await _earlier_boost(rig, "auto")
    while await rig.report_next_fan():  # the head shows the auto
        pass
    assert head.fan == "auto"
    await _stops_and_starts_as_an_upgrade(rig)
    head.lags = True
    switch = rig.hass.states.get(rig.eid("_primary_fan_auto"))
    assert switch.attributes["fan_queue"] == ["auto", None]
    await rig.temp(0, AUTOMATIC["low"])  # the room calls: MXZ sends low
    assert head.fan_writes[-1] == "low"
    assert await rig.report_next_fan()
    assert head.fan == "low"
    # The low it shows may be one from before the start, so what was sent since stays listed.
    # The place for the write not known is gone.
    switch = rig.hass.states.get(rig.eid("_primary_fan_auto"))
    assert set(switch.attributes["fan_queue"]) == {"low"}
    await _ask(rig, "medium")
    assert _held(rig)
    await rig.person_fan("auto")
    assert rig.fan_held() is False
    assert rig.fan_auto_switch() == "on"
    await _the_head_shows_what_it_was_sent(rig)
    assert "medium" in head.fan_writes
    assert rig.fan_auto_switch() == "off", head.fan_writes
    assert _held(rig), head.fan_writes
    await rig.close()


async def _the_head_shows_what_it_was_sent(rig: Rig) -> None:
    """The head shows everything it was sent, oldest first, with time passing between."""
    for _ in range(2):
        while await rig.report_next_fan():
            pass
        await rig.later(60)


@pytest.mark.parametrize("upgrade", [False, True], ids=["start", "upgrade_start"])
async def test_auto_at_the_remote_and_the_late_report_of_the_asked_speed_after_a_start(
    hass: HomeAssistant, freezer: Any, upgrade: bool,
) -> None:
    """Boost ran high, the room is satisfied and the head shows auto, so nothing is on its way
    to it. Home Assistant stops and starts. The room calls, MXZ sends low and the head shows it.
    Medium is asked for on the thermostat, and before the head shows it a person sets auto at
    the remote, which hands the fan back. The head then shows the medium and what follows.

    After a start from this release's records the medium is MXZ's own write and boost drives on.
    After the first start on this release from the earlier one's records, MXZ cannot rule out a
    write from before the upgrade still on its way, and reads it as that release did: the medium
    is held, and the head ends where that release left it, held."""
    rig = await open_rig(hass, freezer, temps=(AUTOMATIC["high"], TARGET), lags=True)
    head = rig.heads[0]
    assert await rig.report_next_fan()
    await rig.temp(0, TARGET)
    # The earlier release retried auto before the first reply. The head
    # cannot show a second transition to auto, so one copy stays unshown.
    assert head.fan_writes == ["high", "auto"]
    await _earlier_boost(rig, "auto")
    while await rig.report_next_fan():
        pass
    assert head.fan == "auto"
    if upgrade:
        await _stops_and_starts_as_an_upgrade(rig)
    else:
        await rig.later(0)
        await rig.restart()
    head.lags = True
    await rig.temp(0, AUTOMATIC["low"])
    assert await rig.report_next_fan()
    assert head.fan == "low"
    await _ask(rig, "medium")
    await rig.person_fan("auto")
    assert rig.fan_auto_switch() == "on"
    await _the_head_shows_what_it_was_sent(rig)
    assert rig.fan_auto_switch() == ("off" if upgrade else "on"), head.fan_writes
    assert rig.fan_held() is upgrade, head.fan_writes
    assert ("fan_upgrade_writes_left" in rig.hass.states.get(rig.eid("_primary_fan_auto")).attributes) is upgrade
    await rig.close()


async def test_a_head_two_writes_behind_at_the_upgrade_stop_keeps_a_thermostat_speed(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """Boost sent low and then auto, and the head had shown neither when a person set quiet at
    the remote and Home Assistant upgraded. After the start Fan auto is turned on while the
    room calls (MXZ sends low) and the head shows the first low, which passes the one unknown
    write kept at the start. Middle is set at the remote, the room is satisfied, and medium
    is asked for on the thermostat. The head then shows the earlier auto and the writes behind
    it, and the room calls strongly. The earlier release kept medium held here (its inference
    latched medium when the head showed it), so this one must too."""
    rig = await open_rig(hass, freezer, temps=(AUTOMATIC["high"], TARGET), lags=True)
    head = rig.heads[0]
    assert await rig.report_next_fan()  # high
    await rig.temp(0, AUTOMATIC["low"])  # MXZ sends low, not shown
    await rig.temp(0, TARGET)  # satisfied, still waiting for low
    assert head.fan_writes == ["high", "low"]
    await _earlier_boost(rig, "auto")
    await rig.person_fan("quiet")
    assert _held(rig)
    await _stops_and_starts_as_an_upgrade(rig)
    head.lags = True
    assert _held(rig)
    await rig.temp(0, AUTOMATIC["low"])
    await rig.switch("_primary_fan_auto", True)
    assert head.fan_writes[-1] == "low"
    assert await rig.report_next_fan()  # head shows the earlier low, passing the unknown place
    assert head.fan == "low"
    assert None not in rig.hass.states.get(rig.eid("_primary_fan_auto")).attributes.get("fan_queue", [])
    await rig.person_fan("middle")
    assert _held(rig)
    await rig.temp(0, TARGET)
    await _ask(rig, "medium")
    assert _held(rig)
    while await rig.report_next_fan():
        pass
    await rig.later(60)
    await rig.temp(0, AUTOMATIC["high"])
    while await rig.report_next_fan():
        pass
    await rig.later(60)
    assert rig.fan_auto_switch() == "off", head.fan_writes
    assert head.fan == "medium", head.fan_writes
    assert head.fan_writes[-1] == "medium", head.fan_writes
    await rig.close()


@pytest.mark.parametrize("crash", [False, True], ids=["restart", "crash"])
async def test_a_second_start_before_the_earlier_auto_shows_keeps_the_thermostat_speed(
    hass: HomeAssistant, freezer: Any, crash: bool,
) -> None:
    """The history of the test above, with Home Assistant stopping and starting again (or
    crashing) once the head has shown the earlier low, which passed the place the upgrade start
    kept. The earlier release's auto is still on its way to the head. The second start reads
    this release's own records, and they must still say that a write from before the upgrade
    can come: medium asked for after it is held when the head shows it, as with no second
    start and as the earlier release held it. A crash leaves the Fan auto switch's restore data
    as the upgrade stop left it, so the store's newer record is read."""
    rig = await open_rig(hass, freezer, temps=(AUTOMATIC["high"], TARGET), lags=True)
    head = rig.heads[0]
    assert await rig.report_next_fan()  # high
    await rig.temp(0, AUTOMATIC["low"])  # MXZ sends low, not shown
    await rig.temp(0, TARGET)  # satisfied, still waiting for low
    assert head.fan_writes == ["high", "low"]
    await _earlier_boost(rig, "auto")
    await rig.person_fan("quiet")
    # A minute on before the upgrade, so the store written after the upgrade start is newer
    # than the Fan auto switch's state at the stop, which is all a crash leaves of it.
    await rig.later(60)
    await _stops_and_starts_as_an_upgrade(rig)
    head.lags = True
    await rig.temp(0, AUTOMATIC["low"])
    await rig.switch("_primary_fan_auto", True)
    assert await rig.report_next_fan()  # the earlier low, passing the unknown place
    assert head.fan == "low"
    assert None not in rig.hass.states.get(rig.eid("_primary_fan_auto")).attributes.get("fan_queue", [])
    await rig.later(0)
    await rig.restart(crash=crash)
    head.lags = True
    assert "fan_upgrade_writes_left" in rig.hass.states.get(rig.eid("_primary_fan_auto")).attributes
    await rig.person_fan("middle")
    assert _held(rig)
    await rig.temp(0, TARGET)
    await _ask(rig, "medium")
    assert _held(rig)
    while await rig.report_next_fan():
        pass
    await rig.later(60)
    await rig.temp(0, AUTOMATIC["high"])
    while await rig.report_next_fan():
        pass
    await rig.later(60)
    assert rig.fan_auto_switch() == "off", head.fan_writes
    assert head.fan == "medium", head.fan_writes
    assert head.fan_writes[-1] == "medium", head.fan_writes
    await rig.close()


async def test_a_report_that_passes_a_write_is_saved_though_the_echo_memory_is_unchanged(
    hass: HomeAssistant, freezer: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Boost wrote high, medium and low, and the head has shown the high. Its report of the
    medium drops nothing from the echo memory, where it is the write before the last. It does
    put the medium behind the head, so the record changes, and the change is published: the
    room state store saves what the head has yet to show as it stands, not as it stood."""
    rig = await open_rig(hass, freezer, temps=(AUTOMATIC["high"], TARGET), lags=True)
    head = rig.heads[0]
    fan, cid = rig.coord.fan, head.entity_id
    assert await rig.report_next_fan()
    await rig.temp(0, AUTOMATIC["medium"])
    await rig.temp(0, AUTOMATIC["low"])
    # The head's own log of what it received is what it has yet to show, rewrites too.
    assert head.fan_writes == ["high", "medium"]
    await _earlier_boost(rig, "low")
    unshown = head.fan_writes[1:]
    assert unshown[0] == "medium" and unshown[-1] == "low"
    assert fan.record(cid).queue == ("high", *unshown)
    memory = fan.command_memory(cid)
    assert memory == ("low", "medium")
    saved: list[tuple[str | None, ...]] = []
    monkeypatch.setattr(rig.coord.room_state, "changed", lambda: saved.append(fan.record(cid).queue))
    fan.head_reported(cid, "medium")
    assert fan.command_memory(cid) == memory
    assert saved == [("medium", *unshown[1:])]
    fan.head_reported(cid, "medium")  # the same report again changes nothing
    assert len(saved) == 1
    await rig.close()


GRID = "binary_sensor.property_grid_down"


@pytest.mark.parametrize("asked", ["before_the_standby_hold", "after_it"])
async def test_a_standby_hold_and_its_release_forget_no_auto_mxz_sent(
    hass: HomeAssistant, freezer: Any, asked: str,
) -> None:
    """Boost handed the fan back to auto and runs high again, and the head has yet to show
    the auto. A standby hold parks the heads and ends; its release starts the echo memory
    again for a fan boost was driving. Medium is asked for, before the hold or after it. Asked
    for before, it is still waiting and is no such fan: it is held as it was. Asked for
    after, the auto is still one of the things the head may show first. Either way the head
    then shows the auto MXZ sent it, and the medium: still held."""
    hass.states.async_set(GRID, "off")
    rig = await open_rig(
        hass, freezer, temps=(AUTOMATIC["high"], TARGET), lags=True,
        data={
            CONF_INHIBIT_ENTITY: GRID, CONF_INHIBIT_ACTION: INHIBIT_ACTION_OFF,
            CONF_INHIBIT_ACTIVE_STATE: "on",
        },
    )
    assert await rig.report_next_fan()
    await rig.temp(0, TARGET)  # satisfied: MXZ writes auto, not shown yet
    await rig.temp(0, AUTOMATIC["high"])
    assert (rig.heads[0].fan, rig.heads[0].fan_writes[-1]) == ("high", "auto")
    if asked == "before_the_standby_hold":
        await _ask(rig, "medium")
        assert _held(rig)
    for state in ("on", "off"):
        hass.states.async_set(GRID, state)
        await hass.async_block_till_done()
        await rig.settle()
    if asked == "after_it":
        await _ask(rig, "medium")
    assert _held(rig)
    await _the_head_shows_the_rest_and_the_hold_stands(rig, "medium")
    await rig.close()


# -- a head that refuses it ------------------------------------------------------------------
async def test_a_refused_speed_is_still_held_and_the_refusal_is_shown(
    hass: HomeAssistant, freezer: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The head refuses the call. The caller gets the error, the room shows the command as
    rejected, and the fan is still the person's: MXZ writes it no speed until Auto."""
    rig = await _running_at(hass, freezer, "medium")
    head = rig.heads[0]

    async def refuse(fan_mode: str) -> None:
        raise HomeAssistantError("the head refused the fan speed")

    monkeypatch.setattr(head, "async_set_fan_mode", refuse)
    with pytest.raises(HomeAssistantError, match="refused the fan speed"):
        await _ask(rig, "medium")
    monkeypatch.undo()
    await rig.settle()
    assert _held(rig)
    assert rig.row()["command_status"] == "rejected"
    written = len(head.fan_writes)
    await _boost_would_move(rig, "medium")
    assert _held(rig)
    assert head.fan_writes[written:] == []
    await _ask(rig, "auto")
    await rig.settle()
    assert rig.fan_held() is False
    await rig.close()


async def test_auto_at_the_remote_hands_back_a_speed_the_head_refused(
    hass: HomeAssistant, freezer: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The head refuses high and goes on showing medium. The speed is held, and auto at the
    head's remote hands the fan back as it does for any hold."""
    rig = await _running_at(hass, freezer, "medium")
    head = rig.heads[0]

    async def refuse(fan_mode: str) -> None:
        raise HomeAssistantError("the head refused the fan speed")

    monkeypatch.setattr(head, "async_set_fan_mode", refuse)
    with pytest.raises(HomeAssistantError, match="refused the fan speed"):
        await _ask(rig, "high")
    monkeypatch.undo()
    await rig.later(3600)
    assert head.fan == "medium"
    assert _held(rig)
    await rig.person_fan("auto")
    assert rig.fan_auto_switch() == "on"
    assert rig.fan_held() is False
    await rig.temp(0, AUTOMATIC["low"])
    assert head.fan == "low"  # boost drives the fan again
    await rig.close()


# -- across a restart ------------------------------------------------------------------------
@pytest.mark.parametrize("crash", [False, True], ids=["restart", "crash"])
async def test_the_hold_survives_a_restart(hass: HomeAssistant, freezer: Any, crash: bool) -> None:
    """The speed boost was running, asked for and so held, is held after a stop and a start,
    and after a crash that wrote nothing at its end."""
    rig = await _running_at(hass, freezer, "medium")
    await _ask(rig, "medium")
    await rig.later(LOOKED_AFTER)
    assert _held(rig)
    await rig.restart(crash=crash)
    assert _held(rig)
    head = rig.heads[0]
    written = len(head.fan_writes)
    await _boost_would_move(rig, "medium")
    assert _held(rig)
    assert (head.fan, head.fan_writes[written:]) == ("medium", [])
    await rig.close()


async def test_a_speed_the_head_has_not_shown_yet_is_held_across_a_restart(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """Asked for on a slow head and not shown yet when Home Assistant stops: after the start
    the head still shows the older speed, then MXZ's own auto, then the speed asked for. It is
    held through all of them."""
    rig = await open_rig(hass, freezer, temps=(AUTOMATIC["high"], TARGET), lags=True)
    head = rig.heads[0]
    assert await rig.report_next_fan()
    await rig.temp(0, TARGET - 1)  # auto is written, and not shown yet
    await rig.temp(0, AUTOMATIC["high"])
    assert head.fan == "high"
    await _ask(rig, "low")
    assert _held(rig)
    await rig.restart()
    assert _held(rig)
    shown = []
    while await rig.report_next_fan():
        shown.append(head.fan)
        assert _held(rig), shown
    assert shown[-1] == "low"
    written = len(head.fan_writes)
    await rig.temp(0, AUTOMATIC["middle"])
    assert _held(rig)
    assert head.fan_writes[written:] == []
    await rig.close()


# -- a head with no auto has no hold to hand back --------------------------------------------
async def test_on_a_head_with_no_auto_the_speed_is_passed_on_and_nothing_is_held(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """MXZ leaves such a head's fan alone and its Fan auto switch is unavailable, so a hold
    there could never be handed back: the call goes to the head and that is all."""
    rig = await open_rig(
        hass, freezer, temps=(AUTOMATIC["high"], TARGET), fan_modes=["low", "medium", "high"],
    )
    head = rig.heads[0]
    await _ask(rig, "medium")
    await rig.later(LOOKED_AFTER)
    assert (head.fan, head.fan_writes) == ("medium", ["medium"])
    assert rig.fan_held() is False
    assert rig.fan_auto_switch() == "unavailable"
    await rig.close()


# -- the rule itself, with no Home Assistant (fan_latch.fan_pick) ------------------------------
LADDER = FanLadder(
    FAN_AUTO, ("quiet", "low", "medium", "middle", "high"), (1.0, 2.0, 3.0, 4.0), (0.5, 1.5, 2.5, 3.5),
)
LIMITS = FanLimits(
    boost=True, ladder=LADDER, eco_idle=False, idle_action=IDLE_ACTION_FAN_ONLY, resumed=True,
    age=timedelta(days=30),
)


def _reports(latch: FanLatch, *shown: str) -> FanLatch:
    """The head shows each speed in turn, read as a running head's reports are."""
    for observed in shown:
        latch.caught_up(observed)
        latch = observe_fan(latch, observed, MODE_COOL, 3.0, LIMITS)
    return latch


def _running(last: str, prior: str, *older: str) -> FanLatch:
    """Boost driving the fan: its last two writes, and any older ones the head has yet to pass.
    Those are also what MXZ sent the head that it has yet to show: the older writes, else the
    last two, with where the head has got to in them not yet seen."""
    unshown = older or tuple(dict.fromkeys((prior, last)))
    return FanLatch(echo=FanEchoState(last, prior), reports=FanReports(unshown=unshown), held=False, rung=2)


@pytest.mark.parametrize(
    ("asked", "showing"), [("medium", "medium"), ("high", "medium"), ("quiet", "medium")],
    ids=["the_speed_it_runs", "the_speed_it_ran_before", "another_speed"],
)
def test_a_speed_asked_for_is_held_at_once_and_stands_until_the_head_shows_it(
    asked: str, showing: str,
) -> None:
    latch = fan_pick(_running("medium", "high"), asked, showing, LADDER)
    assert (latch.holds, latch.picked) == (True, asked)
    assert fan_step(latch, showing, MODE_COOL, 6.0, limits=LIMITS)[1] is None  # no write over it
    shown = _reports(latch, asked)
    assert (shown.held, shown.picked) == (True, None)
    assert (shown.echo.last, shown.echo.prior, list(shown.reports.preceding)) == (asked, asked, [])


def test_auto_and_other_speeds_shown_before_the_speed_asked_for_do_not_end_the_hold() -> None:
    """MXZ wrote medium and then auto, and the head still shows the medium, when high is asked
    for. It goes on showing medium, then MXZ's auto, then quiet (set at its remote): none is the
    speed asked for and the auto is MXZ's own, so the hold stands and stays waiting."""
    latch = fan_pick(_running(FAN_AUTO, "medium"), "high", "medium", LADDER)
    assert list(latch.reports.preceding) == ["medium", FAN_AUTO, "high"]
    for seen in ("medium", FAN_AUTO, "quiet"):
        latch = _reports(latch, seen)
        assert (latch.holds, latch.picked) == (True, "high"), seen


def test_an_earlier_write_of_the_same_speed_is_not_taken_for_the_one_asked_for() -> None:
    """MXZ wrote low and then auto, and the head has shown neither, when low is asked for. The
    head's first low is MXZ's, its auto is MXZ's, and only the low after them is the answer.
    Had the first low settled the hold, MXZ's own auto would have released it."""
    behind = _running(FAN_AUTO, "low", "high", "low", FAN_AUTO)
    latch = fan_pick(behind, "low", "high", LADDER)
    assert list(latch.reports.preceding) == ["high", "low", FAN_AUTO, "low"]
    for seen in ("low", FAN_AUTO):
        latch = _reports(latch, seen)
        assert (latch.holds, latch.picked) == (True, "low"), seen
    latch = _reports(latch, "low")
    assert (latch.held, latch.picked) == (True, None)


def test_a_head_that_never_shows_the_speed_stays_held_until_auto_is_asked_for() -> None:
    """The head refused the call: it goes on showing medium, and then quiet, set at its remote.
    The speed asked for was never shown and the hold stands. Auto hands the fan back, on the
    thermostat or at the head's remote: MXZ wrote the head no auto it could be showing late."""
    latch = fan_pick(_running("medium", "high"), "high", "medium", LADDER)
    latch = _reports(latch, "medium", "quiet", "medium")
    assert (latch.holds, latch.picked) == (True, "high")
    asked = fan_pick(latch, FAN_AUTO, "medium", LADDER)
    assert (asked.holds, asked.picked, asked.rung) == (False, None, LADDER.top)
    at_the_remote = _reports(latch, FAN_AUTO)
    assert (at_the_remote.holds, at_the_remote.held, at_the_remote.picked) == (False, False, None)


def test_auto_at_the_remote_hands_back_a_speed_still_waiting_behind_a_write_the_head_skipped() -> None:
    """Boost wrote high and then medium, and the head still shows the high, when high is asked
    for. The head jumps to that high and never shows the medium, so the speed stays waiting:
    its report reads as the earlier high. Auto is none of the writes still to show, so it is
    a person's at the remote. It hands the fan back, and boost writes the fan again."""
    latch = fan_pick(_running("medium", "high", "high", "medium"), "high", "high", LADDER)
    assert list(latch.reports.preceding) == ["high", "medium", "high"]
    latch = _reports(latch, "high", "high")
    assert (latch.holds, latch.picked) == (True, "high")
    latch.caught_up(FAN_AUTO)
    latch, write = fan_step(latch, FAN_AUTO, MODE_COOL, 3.0, limits=LIMITS)
    assert (latch.holds, latch.held, latch.picked) == (False, False, None)
    assert write in LADDER.rungs


def test_once_handed_back_at_the_remote_a_late_report_of_the_speed_asked_for_is_no_pick() -> None:
    """Auto at the remote while the speed asked for had yet to show. What the head shows after
    it of the writes it had still to show, that speed among them, is known and holds nothing."""
    latch = fan_pick(_running("medium", "high"), "quiet", "medium", LADDER)
    latch = _reports(latch, FAN_AUTO)
    assert latch.holds is False
    for seen in ("medium", "quiet"):
        latch = _reports(latch, seen)
        assert latch.held is False, seen


def test_an_auto_between_two_writes_of_the_speed_the_head_shows_is_still_to_show() -> None:
    """High is held on the thermostat, Auto is asked for and high again, all while the head
    shows high: the first high, with the auto and two more highs on their way. The auto it
    shows next is MXZ's own, so the hold stands; the high after it settles the hold."""
    handed_back = fan_pick(_running("high", "high"), FAN_AUTO, "high", LADDER)
    first = fan_pick(handed_back, "high", "high", LADDER)
    assert list(first.reports.preceding) == ["high", FAN_AUTO, "high"]
    latch = fan_pick(first, "high", "high", LADDER)
    assert list(latch.reports.preceding) == ["high", FAN_AUTO, "high", "high"]
    for seen in ("high", FAN_AUTO):
        latch = _reports(latch, seen)
        assert (latch.holds, latch.picked) == (True, "high"), seen
    latch = _reports(latch, "high")
    assert (latch.held, latch.picked) == (True, None)


def test_known_cost_auto_at_the_remote_is_not_read_while_an_earlier_auto_can_be_the_report() -> None:
    """The documented cost. MXZ wrote high and then auto, and the head still shows the high,
    when high is asked for. The head jumps to that high and never shows MXZ's auto. A person
    then sets auto at the remote: it reads as the auto MXZ wrote, which a slow head would show
    at this point too, so the hold stands. Auto on the thermostat hands the fan back."""
    latch = fan_pick(_running(FAN_AUTO, "high"), "high", "high", LADDER)
    assert list(latch.reports.preceding) == ["high", FAN_AUTO, "high"]
    latch = _reports(latch, "high", FAN_AUTO, FAN_AUTO)
    assert (latch.holds, latch.picked) == (True, "high")
    latch = fan_pick(latch, FAN_AUTO, FAN_AUTO, LADDER)
    assert (latch.holds, latch.picked) == (False, None)


def test_a_head_showing_no_speed_when_asked_may_show_its_auto_first() -> None:
    """The head shows no fan speed when low is asked for. What it showed before is not known,
    so the auto it reports first is not read as a person's: the hold stands, and low settles it."""
    latch = fan_pick(_running("medium", "high"), "low", None, LADDER)
    latch = _reports(latch, FAN_AUTO)
    assert (latch.holds, latch.picked) == (True, "low")
    latch = _reports(latch, "low")
    assert (latch.held, latch.picked) == (True, None)


def test_once_shown_the_hold_is_an_ordinary_one() -> None:
    latch = _reports(fan_pick(_running("medium", "high"), "medium", "medium", LADDER), "medium")
    assert _reports(latch, "quiet").echo.last == "quiet"  # moved at the remote: held there
    assert _reports(latch, "quiet").held is True
    assert _reports(latch, FAN_AUTO).held is False  # auto at the remote hands it back


def test_auto_asked_for_is_remembered_as_mxzs_own_write() -> None:
    """A hold at high is handed back with Auto. The head still shows high, then the auto it
    was sent: neither is a pick, and boost drives from the top of the ladder."""
    held = hold_at(FanLatch(echo=FanEchoState()), "high")
    latch = fan_pick(held, FAN_AUTO, "high", LADDER)
    assert (latch.holds, latch.rung) == (False, LADDER.top)
    assert (latch.echo.last, latch.echo.prior) == (FAN_AUTO, "high")
    for seen in ("high", FAN_AUTO):
        latch = _reports(latch, seen)
        assert latch.held is False, seen


def test_auto_asked_for_while_boost_drives_holds_nothing_and_keeps_the_rung() -> None:
    latch = fan_pick(_running("medium", "high"), FAN_AUTO, "medium", LADDER)
    assert (latch.holds, latch.rung, latch.echo.last, latch.echo.prior) == (False, 2, FAN_AUTO, "medium")


def test_fan_auto_on_while_the_speed_waits_reads_nothing_on_its_way_as_a_pick() -> None:
    """Fan auto is turned on before the head shows the speed asked for. What the head shows
    from then on is its old speed and that speed, both known, so neither holds."""
    latch = fan_pick(_running("medium", "high"), "quiet", "medium", LADDER)
    released, acted = fan_auto(latch, "medium", True, LADDER)
    assert (acted, released.holds, released.picked, released.rung) == (True, False, None, LADDER.top)
    for seen in ("medium", "quiet"):
        released = _reports(released, seen)
        assert released.held is False, seen


def test_fan_auto_off_while_the_speed_waits_holds_what_the_head_shows() -> None:
    latch = fan_pick(_running("medium", "high"), "quiet", "medium", LADDER)
    held, acted = fan_auto(latch, "medium", False, LADDER)
    assert (acted, held.held, held.picked, held.echo.last) == (True, True, None, "medium")


def test_a_speed_asked_for_replaces_a_starts_truth_still_waiting_for_a_report() -> None:
    waiting = restored(FanLatch(echo=FanEchoState()), False, last="medium", prior="high", preceding=(), on_pending=True)
    latch = fan_pick(waiting, "low", None, LADDER)
    assert (latch.holds, latch.restored, latch.on_pending, latch.unread, latch.picked) == (
        True, None, False, False, "low",
    )


def test_the_record_keeps_a_waiting_speed_and_a_start_takes_it_back() -> None:
    """Saved while the head had yet to show it, with the writes it may show first. A start
    holds it as it was: MXZ's own auto on the way does not release it, the speed does settle it."""
    behind = _running(FAN_AUTO, "low", "high", "low", FAN_AUTO)
    record = fan_record(fan_pick(behind, "low", "high", LADDER), "high", LADDER)
    assert (record.held, record.picked, record.preceding) == (True, "low", ("high", "low", FAN_AUTO))
    saved = record.as_dict()
    assert saved["fan_picked"] == "low"
    assert saved["older_fan_commands"] == ["high", "low", FAN_AUTO]
    assert "fan_before_pick" not in saved
    back = FanRecord.from_dict(saved)
    assert back == record
    latch = restored(
        FanLatch(echo=FanEchoState()), back.held, last=back.last, prior=back.prior, preceding=back.preceding,
        on_pending=back.on_pending, own_speeds=back.own_speeds, picked=back.picked,
        queue=back.queue,
    )
    assert (latch.holds, latch.held, latch.restored, latch.picked) == (True, True, None, "low")
    for seen in ("high", "low", FAN_AUTO):
        latch = _reports(latch, seen)
        assert (latch.holds, latch.picked) == (True, "low"), seen
    assert _reports(latch, "low").picked is None


@pytest.mark.parametrize(
    ("behind", "showing", "kept"),
    [
        (("auto", "medium"), "auto", ("auto",)),
        (("auto", "high"), "high", ("high", "auto")),
    ],
    ids=["the_auto_it_showed_when_asked", "an_auto_between_two_writes_of_the_speed"],
)
def test_the_record_keeps_every_auto_the_head_may_show_before_the_waiting_speed(
    behind: tuple[str, str], showing: str, kept: tuple[str, ...],
) -> None:
    """High is asked for while an auto can still be the head's report: the one it shows, or one
    MXZ wrote after the high it shows. The record keeps that auto in its place, so after a
    start the head's report of it is still no person's, and the hold stands until high shows."""
    latch = fan_pick(_running(*behind), "high", showing, LADDER)
    record = fan_record(latch, showing, LADDER)
    assert (record.held, record.picked, record.preceding) == (True, "high", kept)
    back = FanRecord.from_dict(record.as_dict())
    assert back == record
    latch = restored(
        FanLatch(echo=FanEchoState()), back.held, last=back.last, prior=back.prior, preceding=back.preceding,
        on_pending=back.on_pending, own_speeds=back.own_speeds, picked=back.picked,
        queue=back.queue,
    )
    assert list(latch.reports.preceding) == [*kept, "high"]
    latch = _reports(latch, FAN_AUTO)
    assert (latch.holds, latch.picked) == (True, "high")
    assert _reports(latch, "high").picked is None


def test_a_record_with_no_waiting_speed_keeps_its_old_shape() -> None:
    held = fan_record(hold_at(FanLatch(echo=FanEchoState()), "high"), "high", LADDER)
    assert "fan_picked" not in held.as_dict()
    assert "fan_picked" not in fan_record(_running("medium", "high"), "medium", LADDER).as_dict()


def test_a_waiting_speed_on_a_record_that_is_not_held_is_not_read() -> None:
    """Only a hold can be waiting for its speed: a record that says otherwise is not believed."""
    assert FanRecord.from_dict({"held": False, "fan_picked": "low"}).picked is None
    assert FanRecord(held=False, picked="low").as_dict().get("fan_picked") is None
    assert FanRecord.from_dict({"held": True, "fan_picked": 3}).picked is None


# -- one head's whole history, as the latch reads it ---------------------------------------------
SPEEDS = LADDER.rungs


class _History:
    """Every fan state one head has had or was sent, in order, the one it shows, and MXZ's
    latch reading it.

    MXZ's writes and what is asked for on the thermostat join the end as they are sent. The
    head shows them in that order and may skip any. A speed set at its remote shows at once,
    and what the head was sent before is still on its way to it. ``asked`` is the speed the
    thermostat holds, None once the fan is handed back or the Fan auto switch takes the hold.
    ``requested`` marks the states asked for on the thermostat. The room is in cool, and stays
    as far off its target, in eco idle or not, as the last ``reads`` said.
    """

    def __init__(self, first: str) -> None:
        self.states = [first]
        self.requested = [False]
        self.at = 0
        self.latch = FanLatch(echo=FanEchoState(first, first), held=False)
        self.asked: str | None = None
        self.room = (3.0, False)

    @property
    def shown(self) -> str:
        return self.states[self.at]

    def reads(self, delta: float | None = None, eco_idle: bool | None = None) -> None:
        """A delivery's read of the head, with the write boost makes of it. With a ``delta``
        the room has moved first."""
        if delta is not None and eco_idle is not None:
            self.room = (delta, eco_idle)
        delta, eco_idle = self.room
        self.latch.caught_up(self.shown)
        self.latch, token = fan_step(
            self.latch, self.shown, MODE_COOL, delta, limits=replace(LIMITS, eco_idle=eco_idle),
        )
        if token is not None:
            self.latch = self.latch.sent(token)
            # This history can queue writes that the local gate now defers.
            # Supply the sequence a pre-gate head could still be showing.
            reports = self.latch.reports
            if not any(self.requested) and len(reports.unshown) > 1 and None not in reports.unshown:
                reports.preceding = (self.shown, *reports.unshown)
            self.states.append(token)
            self.requested.append(False)

    def shows(self, ahead: int) -> None:
        """The head moves on by this many of the states it has yet to show: one, or a skip."""
        self.at = min(self.at + ahead, len(self.states) - 1)
        self.reads()

    def asks(self, token: str) -> None:
        """A speed or Auto asked for on the room's thermostat, and sent to the head."""
        self.latch = fan_pick(self.latch, token, self.shown, LADDER)
        self.states.append(token)
        self.requested.append(True)
        self.asked = None if token == FAN_AUTO else token

    def remote(self, token: str) -> None:
        """Set at the head's remote and shown at once. A speed MXZ sent the head and it has
        yet to show is left out: at the remote it cannot be told from the head showing that
        write, the caution kept for a change with no known sender."""
        if token in self.states[self.at + 1:]:
            return
        self.at += 1
        self.states.insert(self.at, token)
        self.requested.insert(self.at, False)
        self.reads()

    def gesture(self, on: bool) -> None:
        """The room's Fan auto switch. On hands the fan back. Off holds the speed the head
        shows in place of what was asked for, and does nothing at auto."""
        self.latch, _acted = fan_auto(self.latch, self.shown, on, LADDER)
        if on or self.shown != FAN_AUTO:
            self.asked = None

    def stops_and_starts(self) -> None:
        """Home Assistant stops and starts: the head's record, and the latch a start makes of it."""
        record = FanRecord.from_dict(fan_record(self.latch, self.shown, LADDER).as_dict())
        assert record is not None
        kept = {field.name: getattr(record, field.name) for field in fields(record)}
        self.latch = restored(FanLatch(echo=FanEchoState()), kept.pop("held"), **kept)

    def starts(self) -> None:
        """A stop and a start, wherever the head has got to in showing what it was sent."""
        self.stops_and_starts()

    def upgrades(self, behind: int) -> None:
        """The first start after an upgrade, with the head ``behind`` writes behind at the stop
        (it shows the rest first): the record is what the earlier release wrote, its own keys
        only, read on a store that does not say its records keep a queue. Nothing was asked
        for on the thermostat before it: that release held no speed for being asked for."""
        assert self.asked is None and True not in self.requested
        # Showing a write can have boost send another, which is then the one it is behind on.
        while len(self.to_come()) > behind:
            before = self.at
            self.shows(1)
            assert self.at > before
        saved = fan_record(self.latch, self.shown, LADDER).as_dict()
        record = FanRecord.from_dict({key: saved[key] for key in saved if key in EARLIER_FAN_RECORD_KEYS})
        assert record is not None and record.queue == ()
        kept = {field.name: getattr(record, field.name) for field in fields(record)}
        self.latch = restored(FanLatch(echo=FanEchoState()), kept.pop("held"), **kept, queue_kept=False)

    def to_come(self) -> tuple[str, ...]:
        """What the head was sent and has yet to show, as the head itself has it."""
        return tuple(self.states[self.at + 1:])

    def run(self, steps: list[tuple[Any, ...]]) -> None:
        """Each step in turn. After each, a hold asked for on the thermostat stands, and what
        MXZ keeps as unshown ends with everything the head truly has yet to show, as far back
        as its memory goes: it may keep more (a write the head skipped), never less. The place
        an upgrade start keeps for a write it does not know (None) stands for any one write."""
        for name, *args in steps:
            getattr(self, name)(*args)
            assert self.asked is None or self.latch.holds, (steps, self.states, self.at)
            kept, truly = tuple(self.latch.reports.unshown), self.to_come()
            both = min(len(kept), len(truly))
            assert all(
                mine in (None, sent)
                for mine, sent in zip(kept[len(kept) - both:], truly[len(truly) - both:], strict=True)
            ), (steps, self.states, kept)
            assert both == len(truly) or len(kept) == self.latch.reports.unshown.maxlen, (steps, kept)


def _satisfied_with_its_auto_unshown() -> _History:
    """Boost ran high and the head shows it; the room is satisfied under eco idle, MXZ has
    written auto, and the head has yet to show that."""
    history = _History("high")
    history.reads(0.0, True)
    assert (history.states, history.shown) == (["high", FAN_AUTO], "high")
    return history


# -- what MXZ sent a head stays still to come, whatever replaced the echo memory since ---------
@pytest.mark.parametrize(
    ("between", "showing"),
    [(("remote", "low"), "low"), (("gesture", True), "high"), (("gesture", False), "high")],
    ids=["a_speed_set_at_the_remote", "fan_auto_on", "fan_auto_off"],
)
def test_an_auto_mxz_sent_is_still_to_come_after_the_echo_memory_starts_again(
    between: tuple[Any, ...], showing: str,
) -> None:
    """MXZ's auto is on its way to the head when a hold at the remote, a Fan auto on or a Fan
    auto off starts the echo memory again. Medium is then asked for. The auto is still one of
    the things the head may show first, so its report of it does not end the hold; the medium
    after it settles the hold."""
    history = _satisfied_with_its_auto_unshown()
    history.run([between, ("asks", "medium")])
    assert list(history.latch.reports.preceding) == [showing, FAN_AUTO, "medium"]
    history.run([("shows", 1)])
    assert (history.shown, history.latch.picked) == (FAN_AUTO, "medium")
    history.run([("shows", 1)])
    assert (history.shown, history.latch.held, history.latch.picked) == ("medium", True, None)


def test_an_auto_the_head_showed_and_then_left_is_not_still_to_come() -> None:
    """The guard on the other side. The head showed MXZ's auto, and then low, set at its
    remote. Low is asked for on the thermostat: nothing MXZ sent is on its way, so the low it
    shows settles the hold at once, and auto at the remote hands the fan back."""
    history = _satisfied_with_its_auto_unshown()
    history.run([("shows", 1), ("remote", "low"), ("asks", "low")])
    assert list(history.latch.reports.preceding) == ["low", "low"]
    history.run([("shows", 1)])
    assert (history.latch.held, history.latch.picked) == (True, None)
    history.remote(FAN_AUTO)
    assert history.latch.holds is False


def test_a_request_for_what_the_head_shows_is_a_write_it_has_yet_to_show() -> None:
    """Auto is asked for while the head shows auto. The call goes to the head all the same,
    and no report can show it arriving. Low is then set at the remote and high asked for: the
    Auto is still one of the things the head may show first."""
    history = _History(FAN_AUTO)
    history.run([("reads", 0.0, True), ("asks", FAN_AUTO), ("remote", "low"), ("asks", "high")])
    assert history.states == [FAN_AUTO, "low", FAN_AUTO, "high"]
    assert list(history.latch.reports.preceding) == ["low", FAN_AUTO, "high"]
    history.run([("shows", 1), ("shows", 1)])
    assert (history.latch.held, history.latch.picked) == (True, None)


def test_a_rewrite_of_an_auto_is_still_to_come_after_the_head_shows_the_first() -> None:
    """MXZ handed the fan back to auto, and wrote the auto again before the head showed it.
    The head shows the first auto and then low, set at its remote, and quiet is asked for. The
    rewrite is still on its way, so the head's report of it does not end the hold."""
    history = _History("high")
    history.run([("reads", 0.0, True), ("reads", 0.0, True)])
    assert history.states == ["high", FAN_AUTO, FAN_AUTO]
    history.run([("shows", 1), ("remote", "low"), ("asks", "quiet")])
    assert history.states == ["high", FAN_AUTO, "low", FAN_AUTO, "quiet"]
    assert list(history.latch.reports.preceding) == ["low", FAN_AUTO, "quiet"]
    history.run([("shows", 1), ("shows", 1)])
    assert (history.shown, history.latch.held, history.latch.picked) == ("quiet", True, None)


def test_known_cost_an_auto_asked_for_at_auto_stays_still_to_come_until_a_later_write_shows() -> None:
    """The cost of the test above. The head took the Auto long ago, and nothing can show that
    it did. Low is set at the remote and asked for on the thermostat: the low the head shows
    reads as the one from before the Auto, so the speed stays waiting, held. Auto at the remote
    then reads as the Auto asked for and does not hand the fan back; Auto on the thermostat
    does. Once the head has shown a later write of MXZ's, the Auto is behind it for good."""
    satisfied = ("reads", 0.0, True)
    history = _History(FAN_AUTO)
    history.run([satisfied, ("asks", FAN_AUTO), ("shows", 1)])
    assert history.states == [FAN_AUTO, FAN_AUTO]
    history.run([("remote", "low"), ("asks", "low"), ("shows", 1)])
    assert (history.latch.holds, history.latch.picked) == (True, "low")
    history.remote(FAN_AUTO)
    assert (history.latch.holds, history.latch.picked) == (True, "low")
    history.run([("asks", FAN_AUTO)])
    assert history.latch.holds is False

    later = _History(FAN_AUTO)
    later.run([satisfied, ("asks", FAN_AUTO), ("reads", 5.0, False)])
    later.run([("shows", len(later.states))])
    assert later.shown in SPEEDS  # boost's speed, written after the Auto, is shown
    later.run([("remote", "low"), ("asks", "low"), ("shows", 1)])
    assert (later.latch.held, later.latch.picked) == (True, None)
    later.remote(FAN_AUTO)
    assert later.latch.holds is False


# -- what a start gets back of it ---------------------------------------------------------------
def test_the_record_keeps_what_mxz_sent_from_a_request_until_the_head_has_shown_it() -> None:
    """Auto is asked for and not shown: the record says what the head was last seen at and
    what it has yet to show, and a start takes that back. A hold set at the remote has it in
    its record too. High asked for after two starts is not ended by that Auto, and once the
    head has shown everything the record is the one it always was."""
    history = _History(FAN_AUTO)
    history.run([("reads", 0.0, True), ("asks", FAN_AUTO)])
    record = fan_record(history.latch, FAN_AUTO, LADDER)
    assert (record.held, record.queue) == (False, (FAN_AUTO, FAN_AUTO))
    assert record.as_dict()["fan_queue"] == [FAN_AUTO, FAN_AUTO]
    assert FanRecord.from_dict(record.as_dict()) == record
    history.run([("starts",), ("remote", "low")])
    held = fan_record(history.latch, "low", LADDER)
    assert (held.held, held.last, held.preceding, held.queue) == (True, "low", (), ("low", FAN_AUTO))
    history.run([("starts",), ("asks", "high")])
    assert list(history.latch.reports.preceding) == ["low", FAN_AUTO, "high"]
    history.run([("shows", 1), ("shows", 1)])
    assert (history.shown, history.latch.held, history.latch.picked) == ("high", True, None)
    assert fan_record(history.latch, "high", LADDER).as_dict() == {
        "held": True, "last_fan_command": "high", "prior_fan_command": "high",
    }


@pytest.mark.parametrize("start_first", [False, True], ids=["one_start", "a_start_before_it_too"])
def test_a_speed_asked_for_and_then_given_up_at_the_switch_is_still_to_come_after_a_start(
    start_first: bool,
) -> None:
    """Boost's auto is on its way to the head when medium is asked for. Fan auto off then holds
    the high the head shows in its place, and Home Assistant stops and starts, once or also
    before the switch was turned. The auto and the medium were both sent and the head has
    shown neither, so the record keeps them, and low asked for after the start is not ended by
    that auto."""
    history = _satisfied_with_its_auto_unshown()
    before = [("starts",)] if start_first else []
    history.run([("asks", "medium"), *before, ("gesture", False), ("starts",), ("asks", "low")])
    assert list(history.latch.reports.preceding) == ["high", FAN_AUTO, "medium", "low"]
    history.run([("shows", 1)] * 3)
    assert (history.shown, history.latch.held, history.latch.picked) == ("low", True, None)


def test_with_no_request_on_the_thermostat_the_record_keeps_what_the_head_has_yet_to_show() -> None:
    """Boost's writes and a hold at the remote, with a write of MXZ's still unshown and nothing
    asked for on the thermostat. Each record says what the head was last seen at and what it
    has yet to show, beside everything it always said, because a speed can be asked for after
    a start. Once the head has shown that write the record is the one it always was."""
    history = _satisfied_with_its_auto_unshown()
    assert fan_record(history.latch, "high", LADDER).as_dict() == {
        "held": False, "last_fan_command": FAN_AUTO, "prior_fan_command": "high",
        "own_fan_speeds": ["high"], "fan_queue": ["high", FAN_AUTO],
    }
    history.remote("low")
    assert fan_record(history.latch, "low", LADDER).as_dict() == {
        "held": True, "last_fan_command": "low", "prior_fan_command": "low",
        "fan_queue": ["low", FAN_AUTO],
    }
    history.latch.caught_up("quiet")  # set at the remote: it passes nothing MXZ sent
    assert fan_record(history.latch, "quiet", LADDER).queue == ("quiet", FAN_AUTO)
    history.latch.caught_up(FAN_AUTO)
    assert fan_record(history.latch, FAN_AUTO, LADDER).as_dict() == {
        "held": True, "last_fan_command": "low", "prior_fan_command": "low",
    }


def test_a_speed_given_up_at_fan_auto_on_before_the_first_read_after_a_start_is_still_to_come() -> None:
    """Medium is asked for while boost's auto is on its way, and Home Assistant stops and
    starts. Fan auto on gives the medium up before MXZ has read the head once since the start,
    and Home Assistant stops again. The record still says what the head was sent, and a start
    takes it back: low asked for then is not ended by the auto from before the first stop."""
    history = _satisfied_with_its_auto_unshown()
    history.run([("asks", "medium"), ("starts",), ("gesture", True)])
    record = fan_record(history.latch, "high", LADDER)
    assert record.queue == ("high", FAN_AUTO, "medium")
    assert FanRecord.from_dict(record.as_dict()) == record
    history.run([("starts",), ("asks", "low")])
    history.run([("shows", 1)] * 3)
    assert (history.shown, history.latch.held, history.latch.picked) == ("low", True, None)


def test_a_head_never_seen_at_any_speed_keeps_what_it_was_sent_across_a_start() -> None:
    """Auto is asked for on a head that shows no fan speed, and MXZ has not seen it at one
    since it started. The record keeps the Auto behind a speed that is not known, and a start
    takes it back. The head then shows low, and medium is asked for. The Auto from before the
    start is MXZ's own, so the head's report of it does not end the hold, and the medium
    settles it."""
    latch = fan_pick(FanLatch(echo=FanEchoState()), FAN_AUTO, None, LADDER)
    assert (latch.reports.shown, list(latch.reports.unshown)) == (None, [FAN_AUTO])
    record = fan_record(latch, None, LADDER)
    assert record.queue == (None, FAN_AUTO)
    back = FanRecord.from_dict(record.as_dict())
    assert back == record
    kept = {field.name: getattr(back, field.name) for field in fields(back)}
    latch = restored(FanLatch(echo=FanEchoState()), kept.pop("held"), **kept)
    assert (latch.reports.shown, list(latch.reports.unshown)) == (None, [FAN_AUTO])
    latch = _reports(latch, "low")
    latch = fan_pick(latch, "medium", "low", LADDER)
    assert list(latch.reports.preceding) == ["low", FAN_AUTO, "medium"]
    latch = _reports(latch, FAN_AUTO)
    assert (latch.holds, latch.picked) == (True, "medium")
    latch = _reports(latch, "medium")
    assert (latch.held, latch.picked) == (True, None)


def test_a_queue_that_is_not_a_list_of_speeds_is_not_read() -> None:
    for saved in (
        "auto", ["low", 3], None, ["low", "auto", None], ["low", None, None], [None], [],
        [3, "low"],
    ):
        record = FanRecord.from_dict({"held": True, "fan_queue": saved})
        assert record is not None
        assert record.queue == (), saved


def test_a_queue_behind_a_speed_that_is_not_known_is_read() -> None:
    """The first place is the speed the head was last seen at, which a start may not know."""
    record = FanRecord.from_dict({"held": False, "fan_queue": [None, FAN_AUTO, "low"]})
    assert record is not None
    assert record.queue == (None, FAN_AUTO, "low")
    assert record.as_dict()["fan_queue"] == [None, FAN_AUTO, "low"]
    latch = restored(
        FanLatch(echo=FanEchoState()), False, last=None, prior=None, preceding=(), on_pending=False,
        queue=record.queue,
    )
    assert (latch.reports.shown, list(latch.reports.unshown)) == (None, [FAN_AUTO, "low"])


def test_a_queue_whose_first_write_is_not_known_is_read() -> None:
    """The writes from before a start whose record did not keep them are one place in the
    list, ahead of every write sent since, and the record keeps that place."""
    for saved in (["low", None], [None, None], ["low", None, FAN_AUTO, "high"]):
        record = FanRecord.from_dict({"held": True, "fan_queue": saved})
        assert record is not None
        assert record.queue == tuple(saved)
        assert record.as_dict()["fan_queue"] == saved
        latch = restored(
            FanLatch(echo=FanEchoState()), True, last=None, prior=None, preceding=(), on_pending=False,
            queue=record.queue,
        )
        assert (latch.reports.shown, list(latch.reports.unshown)) == (saved[0], saved[1:])


# -- a record from before records kept what a head has yet to show ------------------------------
def _from_an_earlier_record(held: bool, **memory: Any) -> FanLatch:
    """The latch a start makes of a record the earlier release wrote: no ``queue``, read on a
    store that does not say its records keep one."""
    kept: dict[str, Any] = {"last": None, "prior": None, "preceding": (), "on_pending": False, **memory}
    return restored(FanLatch(echo=FanEchoState()), held, **kept, queue_kept=False)


def test_a_record_from_before_queues_were_kept_may_have_an_auto_of_mxzs_still_to_come() -> None:
    """The review's history at the first start after an upgrade. The earlier release's record
    of a low held at the remote says nothing of the auto MXZ sent before it. Medium is asked
    for: the auto, when the head shows it, does not end the hold, and the medium settles it."""
    latch = _from_an_earlier_record(True)
    assert (latch.reports.shown, list(latch.reports.unshown)) == (None, [None])
    latch = _reports(latch, "low")
    assert (latch.held, latch.reports.shown, list(latch.reports.unshown)) == (True, "low", [None])
    latch = fan_pick(latch, "medium", "low", LADDER)
    assert list(latch.reports.preceding) == ["low", "?", "medium"]
    latch = _reports(latch, FAN_AUTO)
    assert (latch.holds, latch.picked) == (True, "medium")
    assert list(latch.reports.preceding) == [FAN_AUTO, "medium"]
    latch = _reports(latch, "medium")
    assert (latch.held, latch.picked) == (True, None)
    assert None not in latch.reports.unshown


def test_a_record_keeps_how_many_writes_are_left_before_the_upgrade_is_behind_the_head() -> None:
    """The first start after an upgrade reads its head as the earlier release did until MXZ
    has sent it ``22`` writes; every record made before then says how many
    are left, a hold's too, and a start takes it back. A record with none left, or with
    anything but a count above none, keeps its old shape and says none are left."""
    latch = _from_an_earlier_record(True)
    assert latch.reports.legacy == 22
    latch = _reports(latch, "low")
    latch = latch.sent("high")
    record = fan_record(latch, "low", LADDER)
    assert record.upgrade == 21
    assert record.as_dict()["fan_upgrade_writes_left"] == 21
    back = FanRecord.from_dict(record.as_dict())
    assert back == record
    kept = {field.name: getattr(back, field.name) for field in fields(back)}
    latch = restored(FanLatch(echo=FanEchoState()), kept.pop("held"), **kept)
    assert latch.reports.legacy == 21
    for saved in (0, -3, True, "5", 2.0, None):
        record = FanRecord.from_dict({"held": True, "fan_upgrade_writes_left": saved})
        assert record is not None
        assert record.upgrade == 0, saved
        assert "fan_upgrade_writes_left" not in record.as_dict()
    plain = restored(FanLatch(echo=FanEchoState()), True, last=None, prior=None, preceding=(), on_pending=False)
    assert plain.reports.legacy == 0


def test_a_record_of_this_release_with_nothing_unshown_has_no_auto_still_to_come() -> None:
    """The same start from a record this release wrote, which says all the head has yet to
    show: nothing. Auto shown while the medium waits is a person's, and hands the fan back."""
    latch = restored(
        FanLatch(echo=FanEchoState()), True, last=None, prior=None, preceding=(), on_pending=False,
    )
    assert (latch.reports.shown, list(latch.reports.unshown)) == (None, [])
    latch = _reports(latch, "low")
    latch = fan_pick(latch, "medium", "low", LADDER)
    assert list(latch.reports.preceding) == ["low", "medium"]
    latch = _reports(latch, FAN_AUTO)
    assert (latch.holds, latch.picked) == (False, None)


def test_a_queue_this_release_wrote_is_read_as_it_is_whatever_the_store_says() -> None:
    """A record with a queue is from a release that keeps them, so the queue is all the head
    has yet to show, beside a store that does not say so too (one that can't be read)."""
    latch = restored(
        FanLatch(echo=FanEchoState()), False, last=None, prior=None, preceding=(), on_pending=False,
        queue=("low", FAN_AUTO), queue_kept=False,
    )
    assert (latch.reports.shown, list(latch.reports.unshown)) == ("low", [FAN_AUTO])


def test_what_an_earlier_record_did_not_keep_stays_in_the_record_until_the_head_shows_a_later_write() -> None:
    """The place for the writes not known rides every record made of the latch, a hold's too,
    so a second start still has it. It goes at the head's first report of a write sent since
    the start. That report may be of a write from before it, at the same speed, so the write
    sent since stays listed."""
    latch = _from_an_earlier_record(False, last=FAN_AUTO, prior="high")
    assert fan_record(latch, None, LADDER).queue == (None, None)
    latch = _reports(latch, "high")
    record = fan_record(latch, "high", LADDER)
    assert record.queue == ("high", None)
    back = FanRecord.from_dict(record.as_dict())
    assert back == record
    kept = {field.name: getattr(back, field.name) for field in fields(back)}
    latch = restored(FanLatch(echo=FanEchoState()), kept.pop("held"), **kept)
    assert (latch.reports.shown, list(latch.reports.unshown)) == ("high", [None])
    latch = _reports(latch, "high")
    latch = latch.sent("low")
    assert fan_record(latch, "high", LADDER).queue == ("high", None, "low")
    latch = _reports(latch, "quiet")  # set at the remote: no write of MXZ's
    assert fan_record(latch, "quiet", LADDER).queue == ("quiet", None, "low")
    latch.caught_up("low")
    assert (latch.reports.shown, list(latch.reports.unshown)) == ("low", ["low"])


def test_a_write_from_before_an_upgrade_start_at_the_speed_sent_since_does_not_pass_an_auto() -> None:
    """Boost had sent low and the head had yet to show it at the upgrade stop. After the start
    the room is satisfied and then calls again: MXZ sends auto, then low. The head shows low:
    it can be the one from before the start, with the auto and the second low still on their
    way. Medium is asked for, and the auto then shown is MXZ's own."""
    latch = _from_an_earlier_record(False, last="low", prior="high")
    latch = _reports(latch, "high")
    latch = latch.sent(FAN_AUTO)
    latch = latch.sent("low")
    latch.caught_up("low")
    assert list(latch.reports.unshown) == [FAN_AUTO, "low"]
    latch = fan_pick(replace(latch, held=False, restored=None), "medium", "low", LADDER)
    latch = _reports(latch, FAN_AUTO)
    assert (latch.holds, latch.picked) == (True, "medium")


@pytest.mark.parametrize(
    ("first", "before", "after"),
    [
        (
            "high",
            (("reads", 0.0, True), ("remote", "low")),
            (("asks", "medium"), ("shows", 1)),
        ),
        (
            "quiet",
            (("reads", 0.0, True), ("reads", 0.0, True)),
            (("shows", 1), ("remote", "middle"), ("asks", "medium"), ("shows", 1)),
        ),
        (
            "low",
            (("reads", 0.0, True), ("reads", 0.4, False), ("reads", 0.0, True), ("shows", 1)),
            (("asks", "quiet"), ("shows", 1), ("shows", 1)),
        ),
    ],
    ids=["behind_a_speed_set_at_the_remote", "sent_twice", "how_far_the_head_had_got"],
)
def test_a_start_keeps_every_unshown_write_that_no_request_is_behind(
    first: str, before: tuple[tuple[Any, ...], ...], after: tuple[tuple[Any, ...], ...],
) -> None:
    """An auto of boost's is on its way to the head when Home Assistant stops and starts, with
    nothing asked for on the thermostat. Three cases the echo memory's own record cannot tell
    apart: a speed set at the remote is held, and a hold keeps no echo memory; the auto was sent
    twice, and the echo memory has it once; the head showed an auto with a speed and another
    auto behind it, and the echo memory does not say which auto the head had got to. The record
    says what the head has yet to show in each, so a speed asked for on the thermostat after
    the start is not ended by that auto when the head shows it, as in the same history with no
    start."""
    with_no_start = _History(first)
    with_no_start.run([*before, *after])
    assert (with_no_start.shown, with_no_start.latch.holds) == (FAN_AUTO, True)

    history = _History(first)
    history.run(list(before))
    assert FAN_AUTO in history.states[history.at + 1:]
    history.stops_and_starts()
    history.run(list(after))
    assert (history.shown, history.latch.holds) == (FAN_AUTO, True)
    assert history.states == with_no_start.states


def test_after_a_standby_hold_the_writes_a_head_has_yet_to_show_are_still_to_come() -> None:
    """A standby hold's release starts the echo memory with nothing in it. What MXZ sent the
    head before the hold is still on its way to it."""
    history = _satisfied_with_its_auto_unshown()
    released = history.latch.rebased()
    assert (released.echo.last, released.echo.prior, list(released.reports.preceding)) == (None, None, [])
    history.latch = replace(released, restored=False, held=None, rung=None)
    history.run([("asks", "medium")])
    assert list(history.latch.reports.preceding) == ["high", FAN_AUTO, "medium"]
    history.run([("shows", 1), ("shows", 1)])
    assert (history.latch.held, history.latch.picked) == (True, None)


# -- any history (Hypothesis, on the latch) -----------------------------------------------------
# MXZ reads the head and writes what boost decides: how far off target, and eco idle or not.
READS = st.tuples(st.just("reads"), st.floats(min_value=0.0, max_value=5.0), st.booleans())
# The head moves on by this many of the states it has yet to show: one, or a skip.
SHOWS = st.tuples(st.just("shows"), st.integers(min_value=1, max_value=4))
STARTS = st.tuples(st.just("starts"))
# The room's Fan auto switch, on or off.
GESTURES = st.tuples(st.just("gesture"), st.booleans())
# A speed set at the head's remote, shown at once, with older writes still on their way.
REMOTES = st.tuples(st.just("remote"), st.sampled_from(SPEEDS))


def _asks(tokens: tuple[str, ...]) -> st.SearchStrategy[tuple[str, str]]:
    return st.tuples(st.just("asks"), st.sampled_from(tokens))


@PURE
@given(
    st.sampled_from((*SPEEDS, FAN_AUTO)),
    st.lists(
        st.one_of(READS, SHOWS, STARTS, GESTURES, REMOTES, _asks((*SPEEDS, FAN_AUTO))),
        max_size=30,
    ),
)
def test_nothing_a_head_was_sent_ends_a_hold_asked_for_on_the_thermostat(
    first: str, steps: list[tuple[Any, ...]],
) -> None:
    """Everything the head shows is a state it already had, a write MXZ sent it (boost's
    speeds, the auto MXZ hands it back to, speeds and Auto asked for on the thermostat), or a
    speed set at its remote that is none of the writes on their way. However late the head
    shows MXZ's writes and whichever it skips, with the Fan auto switch turned on or off and a
    speed set at the remote in between, and across a start, none of it ends a hold asked for
    on the thermostat: only Auto asked for there or the Fan auto switch does. Then the head
    works through what is left, and the hold still stands."""
    history = _History(first)
    history.run(steps)
    history.run([("shows", 1)] * (len(history.states) - 1 - history.at))


@PURE
@given(
    st.sampled_from((*SPEEDS, FAN_AUTO)),
    st.lists(st.one_of(READS, SHOWS, STARTS, GESTURES, REMOTES), max_size=15),
    st.integers(min_value=0, max_value=1),
    st.lists(
        st.one_of(READS, SHOWS, STARTS, GESTURES, REMOTES, _asks((*SPEEDS, FAN_AUTO))),
        max_size=25,
    ),
)
def test_nothing_a_head_was_sent_ends_a_hold_after_an_upgrade_start(
    first: str, before: list[tuple[Any, ...]], behind: int, after: list[tuple[Any, ...]],
) -> None:
    """The same, after the first start on this release. Before it the earlier release ran:
    boost, the remote and the Fan auto switch, with nothing held for being asked for. Its
    record does not say what the head had yet to show. With the head at most one write
    behind at that stop, whatever that write was and whatever is sent, asked for and shown
    after, a hold asked for on the thermostat is ended by nothing MXZ sent the head."""
    history = _History(first)
    history.run(before)
    history.run([("upgrades", behind)])
    history.run(after)
    history.run([("shows", 1)] * (len(history.states) - 1 - history.at))


def test_a_head_two_writes_behind_at_the_upgrade_stop_keeps_the_asked_speed_when_satisfied() -> None:
    """Boost sent low and then auto, and the head had shown neither at the upgrade stop. After
    the start the room calls and MXZ sends low; the head shows the earlier low, passing the
    one unknown write. Quiet is set at the remote, the room is satisfied, and medium is asked
    for on the thermostat. When the earlier auto arrives, MXZ does not keep medium as its own
    echo during that upgrade run, so the head's report of medium latches as on the earlier
    release, and boost does not write over it when the room calls again."""
    history = _History("high")
    history.run([("reads", 1.2, False), ("reads", 0.0, True)])
    assert (history.states, history.shown) == (["high", "low", FAN_AUTO], "high")
    history.upgrades(2)
    history.reads(1.2, False)
    history.shows(1)  # earlier low passes None
    assert list(history.latch.reports.unshown) == ["low"]
    history.remote("quiet")
    history.reads(0.0, True)
    history.asks("medium")
    while history.at < len(history.states) - 1:
        history.shows(1)
    history.reads(4.0, False)
    while history.at < len(history.states) - 1:
        history.shows(1)
    assert history.latch.holds is True, history.states
    assert history.shown == "medium", history.states
    assert history.states[-1] == "medium", history.states


def test_a_head_two_writes_behind_at_the_upgrade_stop_still_holds_when_calling() -> None:
    """Same two-writes-behind upgrade stop while the room stays calling at low. When the
    earlier auto arrives it hands back temporarily as on the earlier release, and medium
    arriving afterwards still latches instead of letting boost drive the head to high."""
    history = _History("high")
    history.run([("reads", 1.2, False), ("reads", 0.0, True)])
    assert (history.states, history.shown) == (["high", "low", FAN_AUTO], "high")
    history.upgrades(2)
    history.reads(1.2, False)
    history.shows(1)  # earlier low passes None
    assert list(history.latch.reports.unshown) == ["low"]
    history.asks("medium")
    while history.at < len(history.states) - 1:
        history.shows(1)
    history.reads(4.0, False)
    while history.at < len(history.states) - 1:
        history.shows(1)
    assert history.latch.holds is True, history.states
    assert history.shown != "high", history.states


def _upgrades_two_writes_behind() -> _History:
    """Boost sent low and then auto, and the head had shown neither at the upgrade stop. After
    the start the room calls, MXZ sends low, and the head shows the earlier low, passing the one
    unknown write the start kept."""
    history = _History("high")
    history.run([("reads", 1.2, False), ("reads", 0.0, True)])
    assert (history.states, history.shown) == (["high", "low", FAN_AUTO], "high")
    history.upgrades(2)
    history.reads(1.2, False)
    history.shows(1)
    assert history.shown == "low"
    assert list(history.latch.reports.unshown) == ["low"]
    return history


def test_a_start_after_the_head_passes_the_unknown_write_still_reads_as_the_earlier_release() -> None:
    """The history of the test above, with Home Assistant stopping and starting again once the
    head has passed the place the upgrade start kept. The earlier release's auto is still on its
    way, and a second start must not change how it is read: the medium asked for after it is
    held when the head shows it, as the earlier release held it and as with no second start."""
    history = _upgrades_two_writes_behind()
    history.starts()
    history.remote("quiet")
    history.reads(0.0, True)
    history.asks("medium")
    while history.at < len(history.states) - 1:
        history.shows(1)
    history.reads(4.0, False)
    while history.at < len(history.states) - 1:
        history.shows(1)
    assert history.latch.holds is True, history.states
    assert history.shown == "medium", history.states
    assert history.states[-1] == "medium", history.states


def _remote_auto_while_medium_waits(history: _History) -> _History:
    """Boost drives low and the head shows it. Medium is asked for, and before the head shows
    it auto is set at the remote. The head then shows the medium and what boost sends after."""
    history.reads(1.2, False)
    while history.at < len(history.states) - 1:
        history.shows(1)
    assert history.shown == "low"
    history.asks("medium")
    history.remote(FAN_AUTO)
    assert (history.latch.holds, history.latch.picked) == (False, None)
    while history.at < len(history.states) - 1:
        history.shows(1)
    return history


def test_the_earlier_release_reading_lasts_until_mxz_has_sent_more_writes_than_a_head_lags() -> None:
    """After an upgrade start a head may still show writes the earlier release sent, which no
    record says. MXZ remembers at most ``22`` writes a head has yet to show,
    because no head lags further, so once it has sent that many since the start every write from
    before it is behind the head. Until then, auto at the remote while a speed asked for on the
    thermostat waits is read as the earlier release read it, and its late report of the asked
    speed is held. From then on it is read as on any start from this release's records: the
    auto hands the fan back and the late medium is MXZ's own. The count rides a start."""
    bound = 22
    history = _History("high")
    history.run([("reads", 0.0, True), ("shows", 1)])
    history.upgrades(0)
    assert history.latch.reports.legacy == bound
    # Boost steps between two speeds and the head shows each write, one short of the bound.
    for step in range(bound - 2):
        history.reads(1.2 if step % 2 else 2.2, False)
        history.shows(1)
        if step == 5:
            history.starts()
    assert history.latch.reports.legacy == 2
    record = fan_record(history.latch, history.shown, LADDER)
    assert record.as_dict()["fan_upgrade_writes_left"] == 2
    earlier = _remote_auto_while_medium_waits(history)
    assert earlier.latch.holds is True, earlier.states  # as the earlier release reads it
    assert earlier.latch.reports.legacy == 0
    assert "fan_upgrade_writes_left" not in fan_record(earlier.latch, earlier.shown, LADDER).as_dict()

    history = _History("high")
    history.run([("reads", 0.0, True), ("shows", 1)])
    history.upgrades(0)
    for step in range(bound):
        history.reads(1.2 if step % 2 else 2.2, False)
        history.shows(1)
    assert history.latch.reports.legacy == 0
    history.starts()
    assert history.latch.reports.legacy == 0
    later = _remote_auto_while_medium_waits(history)
    assert later.latch.holds is False, later.states  # as on any start from this release
    assert later.states[-1] in SPEEDS


@PURE
@given(
    st.sampled_from(SPEEDS),
    st.lists(
        st.one_of(READS.map(lambda step: (*step[:2], False)), SHOWS, REMOTES, _asks(SPEEDS)),
        max_size=20,
    ),
    st.sampled_from(SPEEDS),
    st.lists(st.one_of(SHOWS, STARTS, REMOTES), max_size=6),
)
def test_auto_at_the_remote_always_hands_back_when_the_head_was_sent_no_auto(
    first: str, before: list[tuple[Any, ...]], asked: str, after: list[tuple[Any, ...]],
) -> None:
    """The head never showed auto and MXZ never sent it one: boost ran, speeds were asked
    for on the thermostat and set at the remote. Wherever the head has got to in showing
    them, with the speed asked for last shown or not, an auto at its remote is a person's. It
    hands the fan back, and MXZ writes the fan a boost speed again."""
    history = _History(first)
    history.run([*before, ("asks", asked), *after])
    assert FAN_AUTO not in history.states
    sent = len(history.states)
    history.remote(FAN_AUTO)
    assert (history.latch.holds, history.latch.picked) == (False, None)
    assert len(history.states) > sent + 1 and history.states[-1] in SPEEDS


async def test_remote_reselects_the_held_speed_after_cancelling_a_pick(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """Both remote reports arrive before boost can run again."""
    rig = await open_rig(hass, freezer, temps=(AUTOMATIC["high"], TARGET))
    head = rig.heads[0]
    try:
        await rig.person_fan("low")
        assert _held(rig)
        head.lags = True
        await _ask(rig, "medium")
        assert _held(rig) and head.fan == "low"
        before = list(head.fan_writes)
        assert before[-1] == "medium"
        head.lags = False
        head.person_fan("auto")
        head.person_fan("low")
        await hass.async_block_till_done()
        await rig.settle()
        assert head.fan_writes == before
        assert _held(rig) and head.fan == "low"
    finally:
        await rig.close()


async def test_waiting_pick_uses_the_existing_restore_keys(hass: HomeAssistant, freezer: Any) -> None:
    rig = await _running_at(hass, freezer, "high")
    head = rig.heads[0]
    try:
        head.lags = True
        await _ask(rig, "medium")
        saved = rig.coord.room_state.record()["fan"][head.entity_id]
        assert saved["fan_picked"] == "medium"
        assert saved["fan_queue"] == ["high", "medium"]
        assert saved.keys() <= EARLIER_FAN_RECORD_KEYS | {"fan_picked", "fan_queue", "fan_upgrade_writes_left"}
        attrs = hass.states.get(rig.eid("_primary_fan_auto")).attributes
        assert "fan_before_pick" not in attrs
        assert rig.coord.fan.record(head.entity_id).as_dict() == saved
    finally:
        await rig.close()


def test_local_thermostat_auto_does_not_claim_the_previous_manual_speed() -> None:
    held = hold_at(FanLatch(), "low")
    waiting = fan_pick(held, "medium", "low", LADDER)
    released = fan_pick(waiting, FAN_AUTO, "low", LADDER)
    released = _reports(released, FAN_AUTO)
    assert not released.holds
    assert _reports(released, "low").holds
