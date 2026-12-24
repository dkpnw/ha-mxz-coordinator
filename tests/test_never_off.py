"""The never-off guard (never_off.py): MXZ turns off no running head in a room with Leave the
head on at target unless a person asked or a safety rule acts (#198, #199).

The first half tests :func:`never_off.verdict` and :class:`never_off.NeverOff` alone: every
allowed reason lets a park out, and with none of them a park is refused. The second half runs
the real integration (``tests/left_on.py``): a park the delivery queue issues for a reason that
no longer holds is not sent, is logged once and is kept in diagnostics; a park a person or a
safety rule asks for still goes out; and a fault in the guard refuses the park without stopping
the coordinator. Every room, head and value is invented.
"""

from __future__ import annotations

import ast
import asyncio
import dataclasses
import logging
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from homeassistant.components.climate import HVACMode
from homeassistant.core import Context, Event, HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.script import Script
from homeassistant.util import dt as dt_util

from custom_components.mxz_coordinator import never_off
from custom_components.mxz_coordinator.const import (
    ADOPT_DELAY,
    CONF_ACCEPT_HEAD_CHANGES,
    CONF_MODE_HYSTERESIS,
    LEAVE_ALONE_MODE_CHANGE_WINDOW,
    LEAVE_ALONE_OVERRUN_SECONDS,
    NEVER_OFF_KEPT,
    NEVER_OFF_LOG_SECONDS,
    OFF_WHILE_ENABLED_DELAY,
    SENSOR_DROPOUT_HOLD,
    STARTUP_RECOVER_DELAY,
    ZONE_DRIFT_WARMER_BY,
)
from custom_components.mxz_coordinator.coordinator import MXZCoordinator
from custom_components.mxz_coordinator.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.mxz_coordinator.never_off import NeverOff, ParkFacts, verdict
from custom_components.mxz_coordinator.resume import SECTION_ROOMS
from custom_components.mxz_coordinator.switch import MXZZoneEnableSwitch
from custom_components.mxz_coordinator.timing import (
    REQUEST_COOLDOWN as REFRESH_COOLDOWN,
)
from tests.cloud_heads import SENSORS
from tests.flow_pages import open_options_page, prefilled, submit
from tests.left_on import LEAVE, TARGET, LeftOnHead, house
from tests.never_off_house import (
    EXIT_KINDS,
    OUTLAST,
    PARKS_HEAT,
    SETTLE,
    UNSEEN,
    Park,
    World,
    close_house,
    disables_in_hold,
    drive,
    open_house,
    refusals,
    run_steps,
    spans,
)
from tests.restart import restart, stopped
from tests.restore_store import stored_state
from tests.room_state_store import forget_room_state, saved_section
from tests.test_leave_alone import DropsAnOff, _parked_in
from tests.test_parked_setpoint import pass_time
from tests.test_properties_never_off import COMMITTED, committed_draw

# The guard's own tests make it refuse parks on purpose; every other test fails on a refusal
# (tests/conftest.py NeverOffWatch). The sequences below assert none themselves.
pytestmark = pytest.mark.never_off_refusal

SOURCE = Path(__file__).resolve().parents[1] / "custom_components" / "mxz_coordinator"

# A room left on in heat at its target: nothing lets a park of its head out.
ON = ParkFacts(
    room="Room 1", acts=True, shows="heat", mode="heat", reason=None,
    coordinator_on=True, standby=False, enabled=True, disabled_at_head=False, reading=True,
    floor=False, eco=False, paused=False, dry=False, locked_out=False, calls_other=False,
    accept=True,
)

# Each reason a park may go out for, and the facts that give it.
EXITS: dict[str, dict[str, Any]] = {
    "coordinator_off": {"coordinator_on": False},
    "disabled": {"enabled": False},
    "floor": {"floor": True},
    "no_reading": {"reading": False},
    "overrun": {"reason": "overrun"},
    "standby": {"standby": True},
    "eco": {"eco": True},
    "paused": {"paused": True},
    "dry": {"dry": True},
    "other_mode": {"mode": "cool"},
    "lockout": {"locked_out": True},
    "calling": {"calls_other": True},
    "not_accepted": {"accept": False, "reason": "waiting_for_run"},
}


def facts(**change: Any) -> ParkFacts:
    return dataclasses.replace(ON, **change)


# -- the verdict alone -----------------------------------------------------------------------

@pytest.mark.parametrize("act", ["off", "fan_only"])
def test_a_park_of_a_head_left_on_is_refused(act: str) -> None:
    assert verdict(act, ON, False) == never_off.Verdict(False, "left_alone")


@pytest.mark.parametrize("reason", ["waiting_for_run", "no_reading", "disabled", "paused", "calling"])
def test_a_park_for_a_reason_that_no_longer_holds_is_refused(reason: str) -> None:
    assert verdict("off", facts(reason=reason), False) == never_off.Verdict(False, "reason_cleared")


@pytest.mark.parametrize(("why", "change"), list(EXITS.items()), ids=list(EXITS))
@pytest.mark.parametrize("act", ["off", "fan_only"])
def test_each_reason_that_holds_now_lets_the_park_out(act: str, why: str, change: dict[str, Any]) -> None:
    assert verdict(act, facts(**change), False) == never_off.Verdict(True, why)


@pytest.mark.parametrize("act", ["heat", "cool", "dry", None])
def test_a_call_that_is_no_park_is_never_judged(act: str | None) -> None:
    assert verdict(act, ON, False) == never_off.Verdict(True, "not_a_park")


@pytest.mark.parametrize("shows", ["off", "fan_only", "dry", "unavailable", "unknown", None])
def test_a_head_that_is_not_running_may_be_parked(shows: str | None) -> None:
    assert verdict("off", facts(shows=shows), False) == never_off.Verdict(True, "not_running")


def test_a_room_whose_option_does_not_act_is_not_this_rule() -> None:
    assert verdict("off", facts(acts=False), False) == never_off.Verdict(True, "no_option")
    assert verdict("off", None, False) == never_off.Verdict(True, "no_option")


def test_a_disable_mirroring_an_off_at_the_head_parks_no_head_that_is_on_again() -> None:
    """#198: the disable MXZ made for an off pressed at the head is no person's ask once the
    head is on again; a safety rule still parks it."""
    mirrored = facts(enabled=False, disabled_at_head=True, reason="disabled")
    assert verdict("off", mirrored, False) == never_off.Verdict(False, "disabled_at_head")
    assert verdict("off", dataclasses.replace(mirrored, floor=True), False) == never_off.Verdict(True, "floor")
    assert verdict("off", dataclasses.replace(mirrored, shows="off"), False) == never_off.Verdict(True, "not_running")


def test_a_repeat_park_in_the_same_stretch_goes_out_and_a_new_stretch_is_judged_afresh() -> None:
    waiting = facts(reason="waiting_for_run")
    assert verdict("off", waiting, True) == never_off.Verdict(True, "repeat")
    assert verdict("off", waiting, False) == never_off.Verdict(False, "reason_cleared")


def test_with_changes_at_the_head_not_accepted_only_a_room_the_plan_parks_may_be_parked() -> None:
    assert verdict("off", facts(accept=False), False) == never_off.Verdict(False, "left_alone")
    assert verdict("off", facts(accept=False, reason="waiting_for_run"), False).allowed


def test_every_allowed_reason_is_tested() -> None:
    """Not vacuous: the reasons above, with the four that are not a reason of the room's, are
    exactly the guard's."""
    assert set(EXITS) | {"not_a_park", "no_option", "not_running", "repeat"} == set(
        never_off.Allowed.__value__.__args__,
    )


# -- the recorder alone ----------------------------------------------------------------------

class _Rig:
    """A NeverOff on a hand-moved clock, with what it was asked and what it kept on."""

    def __init__(self, seen: ParkFacts | None = ON) -> None:
        self.now = 1000.0
        self.seen = seen
        self.kept: list[tuple[str, str]] = []
        self.guard = NeverOff(
            clock=lambda: self.now, wall=lambda: "2026-12-01T00:00:00+00:00",
            facts=self._facts, kept_on=lambda cid, mode: self.kept.append((cid, mode)),
        )
        self.asked = 0

    def _facts(self, _climate_id: str) -> ParkFacts | None:
        self.asked += 1
        return self.seen


def test_a_refusal_is_counted_kept_and_leaves_the_room_on(caplog: pytest.LogCaptureFixture) -> None:
    rig = _Rig()
    with caplog.at_level(logging.WARNING):
        assert not rig.guard.allows("climate.h", {"hvac_mode": "off"})
    assert rig.kept == [("climate.h", "heat")]
    assert rig.guard.diagnostics() == {
        "refused": 1,
        "recent": [{
            "at": "2026-12-01T00:00:00+00:00", "room": "Room 1", "head": "climate.h",
            "action": "off", "why": "left_alone", "plan_reason": None,
        }],
    }
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "not sending off to climate.h (room Room 1)" in warnings[0].getMessage()
    assert "the plan leaves the room on" in warnings[0].getMessage()


def test_a_refusal_reaches_the_suites_watch() -> None:
    """Not vacuous: the refusal WARNING is what tests/conftest.py's watch fails a test on."""
    from tests.conftest import NEVER_OFF_WATCH

    NEVER_OFF_WATCH.found.clear()
    _Rig().guard.allows("climate.h", {"hvac_mode": "off"})
    assert len(NEVER_OFF_WATCH.found) == 1
    assert "not sending off to climate.h (room Room 1)" in NEVER_OFF_WATCH.found[0]


def test_repeats_are_logged_once_an_hour_and_all_counted(caplog: pytest.LogCaptureFixture) -> None:
    rig = _Rig()
    with caplog.at_level(logging.WARNING):
        for _ in range(5):
            rig.guard.allows("climate.h", {"hvac_mode": "off"})
        rig.now += NEVER_OFF_LOG_SECONDS - 1
        rig.guard.allows("climate.h", {"hvac_mode": "off"})
        assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == 1
        rig.now += 1
        rig.guard.allows("climate.h", {"hvac_mode": "off"})
        # Another action is its own warning.
        rig.guard.allows("climate.h", {"hvac_mode": "fan_only"})
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 3
    assert "(5 more refused since the last warning)" in warnings[1]
    assert "fan_only" in warnings[2]
    assert rig.guard.refused == 8


def test_diagnostics_keep_only_the_newest_refusals() -> None:
    rig = _Rig()
    for i in range(NEVER_OFF_KEPT + 3):
        rig.guard.allows(f"climate.h{i}", {"hvac_mode": "off"})
    recent = rig.guard.diagnostics()["recent"]
    assert len(recent) == NEVER_OFF_KEPT
    assert recent[0]["head"] == "climate.h3"
    assert rig.guard.refused == NEVER_OFF_KEPT + 3


def test_a_fault_while_judging_refuses_the_park_and_never_raises(caplog: pytest.LogCaptureFixture) -> None:
    rig = _Rig()

    def broken(_climate_id: str) -> ParkFacts:
        raise RuntimeError("invented fault")

    rig.guard._facts = broken
    with caplog.at_level(logging.WARNING):
        assert not rig.guard.allows("climate.h", {"hvac_mode": "off"})
    assert rig.guard.diagnostics()["recent"][0]["why"] == "guard_error"
    assert rig.kept == []
    assert any(r.exc_info and "judging a off for climate.h failed" in r.getMessage() for r in caplog.records)
    # A call that is no park never reads the facts, so a fault cannot hold it up.
    assert rig.guard.allows("climate.h", {"fan_mode": "auto"})
    assert rig.guard.allows("climate.h", {"hvac_mode": "heat"})


def test_a_fault_while_keeping_the_room_on_never_raises(caplog: pytest.LogCaptureFixture) -> None:
    rig = _Rig()

    def broken(_cid: str, _mode: str) -> None:
        raise RuntimeError("invented fault")

    rig.guard._kept_on = broken
    assert not rig.guard.allows("climate.h", {"hvac_mode": "off"})
    assert rig.guard.refused == 1


def test_an_allowed_park_marks_the_stretch_so_its_repeat_goes_out() -> None:
    rig = _Rig(facts(eco=True))
    assert rig.guard.allows("climate.h", {"hvac_mode": "off"})
    rig.seen = facts(reason="waiting_for_run")  # eco is off again; the head has not reported
    assert rig.guard.allows("climate.h", {"hvac_mode": "off"})
    rig.guard.observe("climate.h", "heat", "heat")  # a report with no change of mode
    assert rig.guard.allows("climate.h", {"hvac_mode": "off"})
    rig.guard.observe("climate.h", "heat", "off")  # turned off and on again since
    rig.guard.observe("climate.h", "off", "heat")
    assert not rig.guard.allows("climate.h", {"hvac_mode": "off"})


def test_a_head_out_of_sight_keeps_its_stretch_until_it_shows_another_mode() -> None:
    """An outage is no change of mode: the guard judges a head out of sight by the mode it last
    showed (``verdict``), so the release given for that stretch holds through the outage, and
    ends when the head shows another mode, during the outage's end or after it."""
    rig = _Rig(facts(reason="waiting_for_run"))
    rig.guard.observe("climate.h", "off", "heat")
    rig.guard.release("climate.h", declined=True)
    rig.guard.observe("climate.h", "heat", "unavailable")
    assert rig.guard.declined("climate.h")
    assert rig.guard.allows("climate.h", {"hvac_mode": "off"})
    rig.guard.observe("climate.h", "unavailable", "unknown")
    rig.guard.observe("climate.h", "unknown", "heat")  # back as it was
    assert rig.guard.declined("climate.h")
    assert rig.guard.allows("climate.h", {"hvac_mode": "off"})
    rig.guard.observe("climate.h", "heat", "unavailable")
    rig.guard.observe("climate.h", "unavailable", "cool")  # back in another mode
    assert not rig.guard.declined("climate.h")
    rig.seen = facts(shows="cool", mode="cool", reason="waiting_for_run")
    assert not rig.guard.allows("climate.h", {"hvac_mode": "off"})


def test_a_head_first_seen_after_an_outage_starts_a_new_stretch() -> None:
    """The guard has not seen what the head showed before the outage, so it cannot say the head
    is as it was: the release ends."""
    rig = _Rig(facts(reason="waiting_for_run"))
    rig.guard.release("climate.h", declined=True)
    rig.guard.observe("climate.h", "unavailable", "heat")
    assert not rig.guard.declined("climate.h")
    assert not rig.guard.allows("climate.h", {"hvac_mode": "off"})


def test_a_release_lets_the_park_of_that_stretch_out() -> None:
    rig = _Rig(facts(reason="waiting_for_run"))
    assert not rig.guard.allows("climate.h", {"hvac_mode": "off"})
    rig.guard.release("climate.h")
    assert rig.guard.allows("climate.h", {"hvac_mode": "off"})
    rig.guard.observe("climate.h", "heat", "cool")
    assert not rig.guard.allows("climate.h", {"hvac_mode": "off"})


@pytest.mark.parametrize("act", ["heat", "cool", None])
def test_a_release_ends_at_the_first_plan_that_does_not_park_the_head(act: str | None) -> None:
    """Review 1, finding 3: a release lets out the park it was given for, and no later one once
    a compute's plan stops parking the head; the head's mode need not change."""
    rig = _Rig(facts(reason="waiting_for_run"))
    rig.guard.release("climate.h")
    rig.guard.planned({"climate.h": act})
    assert not rig.guard.allows("climate.h", {"hvac_mode": "off"})


@pytest.mark.parametrize("act", ["off", "fan_only"])
def test_a_release_lasts_while_the_plan_parks_the_head(act: str) -> None:
    rig = _Rig(facts(reason="waiting_for_run"))
    rig.guard.release("climate.h")
    rig.guard.planned({"climate.h": act, "climate.other": "heat"})
    assert rig.guard.allows("climate.h", {"hvac_mode": "off"})
    # The park went out and the head has not reported it: its resend is the same decision.
    rig.guard.planned({"climate.h": act})
    assert rig.guard.allows("climate.h", {"hvac_mode": "off"})
    rig.guard.planned({"climate.h": "heat"})
    assert not rig.guard.allows("climate.h", {"hvac_mode": "off"})


def test_a_repeat_ends_at_the_first_plan_that_does_not_park_the_head() -> None:
    rig = _Rig(facts(eco=True))
    assert rig.guard.allows("climate.h", {"hvac_mode": "off"})  # lost: the head shows heat still
    rig.guard.planned({"climate.h": "heat"})
    rig.seen = facts(reason="waiting_for_run")
    assert not rig.guard.allows("climate.h", {"hvac_mode": "off"})


def test_the_guard_says_which_heads_it_declined() -> None:
    """The plan reads which heads are on by a turn-on MXZ's rules never take
    (``RoomInput.declined``) from the release the guard lets their park out for, so the two
    cannot disagree about such a head (review 17). It holds from that release until the head
    reports another mode or a plan does not park it, as the release does."""
    rig = _Rig(facts(reason="waiting_for_run"))
    assert not rig.guard.declined("climate.h")
    rig.guard.release("climate.h", declined=True)
    assert rig.guard.declined("climate.h")
    assert not rig.guard.declined("climate.other")
    rig.guard.planned({"climate.h": "off"})
    assert rig.guard.declined("climate.h")
    rig.guard.release("climate.h")  # another release of the same stretch takes nothing back
    assert rig.guard.declined("climate.h")
    rig.guard.observe("climate.h", "heat", "heat")  # a report with no change of mode
    assert rig.guard.declined("climate.h")
    rig.guard.observe("climate.h", "heat", "cool")
    assert not rig.guard.declined("climate.h")
    assert not rig.guard.allows("climate.h", {"hvac_mode": "off"})
    rig.guard.release("climate.h", declined=True)
    assert rig.guard.allows("climate.h", {"hvac_mode": "off"})
    rig.guard.planned({"climate.h": "heat"})
    assert not rig.guard.declined("climate.h")
    assert not rig.guard.allows("climate.h", {"hvac_mode": "off"})


def test_a_release_for_another_reason_declines_nothing() -> None:
    """A turn-on to the house's other mode, or an eco park that went out, lets the park that
    follows out and says nothing against the turn-on: a switch to the head's mode may take it."""
    rig = _Rig(facts(reason="waiting_for_run"))
    rig.guard.release("climate.h")
    assert rig.guard.allows("climate.h", {"hvac_mode": "off"})
    assert not rig.guard.declined("climate.h")
    rig.guard.observe("climate.h", "heat", "cool")
    rig.seen = facts(eco=True)
    assert rig.guard.allows("climate.h", {"hvac_mode": "off"})
    rig.seen = facts(reason="waiting_for_run")
    assert rig.guard.allows("climate.h", {"hvac_mode": "off"})  # the eco park's own release
    assert not rig.guard.declined("climate.h")


def test_a_head_the_plan_does_not_mention_keeps_its_release() -> None:
    """A compute's plan names only its own rooms' heads; any other head is not this rule's."""
    rig = _Rig(facts(reason="waiting_for_run"))
    rig.guard.release("climate.h")
    rig.guard.planned({"climate.other": "heat"})
    assert rig.guard.allows("climate.h", {"hvac_mode": "off"})


def test_faults_while_judging_are_logged_under_the_same_limit(caplog: pytest.LogCaptureFixture) -> None:
    """Review 1, finding 4: a guard that faults on every compute logs one ERROR, with its
    traceback, per head and action an hour, as a refusal's WARNING is limited; every fault is
    still refused and counted."""
    rig = _Rig()

    def broken(_climate_id: str) -> ParkFacts:
        raise RuntimeError("invented fault")

    rig.guard._facts = broken
    with caplog.at_level(logging.WARNING):
        for _ in range(50):
            assert not rig.guard.allows("climate.h", {"hvac_mode": "off"})
        assert rig.guard.refused == 50
        errors = [r for r in caplog.records if r.levelno == logging.ERROR]
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert len(errors) == 1 and errors[0].exc_info is not None
        assert len(warnings) == 1
        rig.now += NEVER_OFF_LOG_SECONDS
        assert not rig.guard.allows("climate.h", {"hvac_mode": "off"})
        errors = [r for r in caplog.records if r.levelno == logging.ERROR]
        warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
        assert len(errors) == 2
        assert len(warnings) == 2 and "(49 more refused since the last warning)" in warnings[1]
        # Another head's fault is its own.
        assert not rig.guard.allows("climate.g", {"hvac_mode": "off"})
    assert len([r for r in caplog.records if r.levelno == logging.ERROR]) == 3


def test_faults_while_keeping_the_room_on_are_logged_under_the_same_limit(
    caplog: pytest.LogCaptureFixture,
) -> None:
    rig = _Rig()

    def broken(_cid: str, _mode: str) -> None:
        raise RuntimeError("invented fault")

    rig.guard._kept_on = broken
    with caplog.at_level(logging.WARNING):
        for _ in range(50):
            assert not rig.guard.allows("climate.h", {"hvac_mode": "off"})
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1 and errors[0].exc_info is not None
    assert "keeping climate.h on after a refused off failed" in errors[0].getMessage()
    assert rig.guard.refused == 50


def test_the_guard_sits_where_every_call_to_a_head_leaves_mxz() -> None:
    """The one place a climate service is called is the delivery queue's ``_async_call``, and
    the one caller of that is ``_async_issue``, which asks the guard first."""
    callers: list[str] = []
    for path in sorted(SOURCE.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text())):
            if (
                isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "async_call" and node.args
                and isinstance(node.args[0], ast.Constant) and node.args[0].value == "climate"
            ):
                callers.append(path.name)
    assert callers == ["delivery.py"]
    tree = ast.parse((SOURCE / "delivery.py").read_text())
    issue = next(
        n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == "_async_issue"
    )
    first = issue.body[1]  # after the docstring
    assert isinstance(first, ast.If)
    assert "never_off.allows" in ast.unparse(first.test)
    calls = [
        n for n in ast.walk(tree)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "_async_call"
    ]
    assert len(calls) == 1
    assert any(c is calls[0] for c in ast.walk(issue))


# -- on the real integration -----------------------------------------------------------------

# Long enough for a change at the head to be adopted, an off while enabled included.
_ADOPTED = max(ADOPT_DELAY, OFF_WHILE_ENABLED_DELAY, REFRESH_COOLDOWN) + 1


def _refused(home: Any) -> dict[str, Any]:
    return home.coord.never_off.diagnostics()


async def test_a_park_queued_for_a_head_left_on_is_not_sent(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """The guard reads the room as the call goes out: a call to park a head the plan leaves on
    (an older compute's, say) is not sent; the room stays left on, and the refusal is logged
    once and kept in diagnostics."""
    home = await house(hass, freezer)
    await home.left_on("heat")
    home.forget()
    head = home.heads[0].entity_id
    with caplog.at_level(logging.WARNING):
        await home.coord.deliveries.async_send(head, "set_hvac_mode", {"hvac_mode": "off"})
        await home.coord.deliveries.async_send(head, "set_hvac_mode", {"hvac_mode": "off"})
    await hass.async_block_till_done()
    assert home.sent() == []
    assert home.shows()[0] == "heat"
    assert home.coord.deliveries.attributes(head)["command_status"] == "refused"
    refused = _refused(home)
    assert refused["refused"] == 2
    assert refused["recent"][0] == {
        "at": refused["recent"][0]["at"], "room": "Room 1", "head": head, "action": "off",
        "why": "left_alone", "plan_reason": None,
    }
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING and "not sending" in r.getMessage()]
    assert len(warnings) == 1
    await home.recompute()
    assert home.row()["left_alone"] == "heat"
    assert home.sent() == []
    document = await async_get_config_entry_diagnostics(hass, home.entry)
    assert document["coordinator"]["never_off"]["refused"] == 2


async def test_a_queued_park_whose_reading_has_come_back_is_not_sent(hass: HomeAssistant, freezer: Any) -> None:
    """#199: a park the plan asked for while the room had no reading, issued after the reading
    came back, is refused; the plan's own next compute leaves the head on."""
    home = await house(hass, freezer)
    await home.left_on("heat")
    home.coord._park_reasons["primary"] = "no_reading"  # as the compute that queued it read
    home.forget()
    head = home.heads[0].entity_id
    await home.coord.deliveries.async_send(head, "set_hvac_mode", {"hvac_mode": "off"})
    assert home.sent() == []
    assert _refused(home)["recent"][0]["why"] == "reason_cleared"
    assert _refused(home)["recent"][0]["plan_reason"] == "no_reading"


async def test_a_park_a_person_asks_for_goes_out(hass: HomeAssistant, freezer: Any) -> None:
    home = await house(hass, freezer)
    await home.left_on("heat")
    home.forget()
    await home.switch("_primary_enable", False)
    await home.recompute()
    assert home.shows()[0] == "off"
    assert _refused(home)["refused"] == 0


async def test_the_coordinator_turned_on_again_parks_a_satisfied_head_as_documented(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """docs/FEATURES.md: Coordinator enable off leaves the heads as they are; back on parks a
    satisfied room's head. A person asked: the guard lets it out."""
    home = await house(hass, freezer)
    await home.left_on("heat")
    await home.switch("_coordinator_enable", False)
    await home.recompute()
    assert home.shows()[0] == "heat"
    await home.switch("_coordinator_enable", True)
    await home.recompute()
    assert home.shows()[0] == "off"
    assert _refused(home)["refused"] == 0


async def _left_on_after(home: Any, then: float) -> None:
    """The room runs heat from cold and reaches its target, its head left on; ``then`` seconds
    pass."""
    await home.room(0, TARGET - 3)
    assert home.row()["engage"] == "heat"
    await home.room(0, TARGET)
    assert home.row()["left_alone"] == "heat"
    await home.later(then)
    await home.recompute()


async def test_the_coordinator_turned_off_and_on_while_the_room_calls_opens_the_guard_no_longer(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """Review 1, finding 3, route A: the switch turned on again releases every head for the park
    that follows; a room that calls is run, not parked, so its release ends there. After its
    run ends and it is left on, a park of its head an hour later is refused."""
    home = await house(hass, freezer)
    await home.room(0, TARGET - 3)
    assert home.shows()[0] == "heat"
    await home.switch("_coordinator_enable", False)
    await home.switch("_coordinator_enable", True)
    await home.recompute()
    assert home.row()["engage"] == "heat"
    await _left_on_after(home, 3600)
    home.forget()
    await home.coord.deliveries.async_send(home.heads[0].entity_id, "set_hvac_mode", {"hvac_mode": "off"})
    assert home.sent() == []
    assert _refused(home)["recent"][-1]["why"] == "left_alone"


async def test_a_turn_on_the_room_runs_for_opens_the_guard_no_longer(
    hass: HomeAssistant, freezer: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review 1, finding 3, route B: a person turns a parked head on at the remote, and the room
    starts calling before the adopt hold ends. The plan would no longer leave that room alone,
    so the turn-on is not taken (the release for the park that would follow), and the room is
    run instead. After that run ends and the room is left on, a park an hour later is
    refused."""
    home = await house(hass, freezer)
    await home.left_on("heat")
    await home.switch("_coordinator_enable", False)
    await home.switch("_coordinator_enable", True)
    await home.recompute()
    assert home.shows()[0] == "off"
    released: list[str] = []
    release = home.coord.never_off.release
    monkeypatch.setattr(home.coord.never_off, "release", lambda cid: (released.append(cid), release(cid)))
    home.heads[0].person(mode="heat")
    await hass.async_block_till_done()
    await home.room(0, TARGET - 3)
    await home.later(_ADOPTED)
    await home.recompute()
    assert released == [home.heads[0].entity_id]
    assert home.shows()[0] == "heat"
    assert home.row()["engage"] == "heat"  # run, not parked
    await home.room(0, TARGET)
    assert home.row()["left_alone"] == "heat"
    await home.later(3600)
    await home.recompute()
    home.forget()
    await home.coord.deliveries.async_send(home.heads[0].entity_id, "set_hvac_mode", {"hvac_mode": "off"})
    assert home.sent() == []
    assert _refused(home)["recent"][-1]["why"] == "left_alone"


async def test_a_disable_mirroring_an_off_at_the_head_parks_the_head_only_while_it_is_off(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """#198: an off pressed at the head is adopted as the room disabled. While the head is off a
    park of it is allowed; once a person turns it on again, a park for that disable is not."""
    home = await house(hass, freezer)
    await home.left_on("heat")
    head = home.heads[0].entity_id
    home.heads[0].person(mode="off")
    await hass.async_block_till_done()
    await home.later(_ADOPTED)
    await home.recompute()
    assert home.row()["enabled"] is False
    assert home.coord._disabled_at_head == {"primary"}
    home.forget()
    await home.coord.deliveries.async_send(head, "set_hvac_mode", {"hvac_mode": "off"})
    assert [c for _, c in home.sent()] == [{"hvac_mode": "off"}]
    assert _refused(home)["refused"] == 0
    home.heads[0].person(mode="heat")
    await hass.async_block_till_done()
    home.forget()
    # Inside the adopt hold the room is still disabled by MXZ's mirror.
    await home.coord.deliveries.async_send(head, "set_hvac_mode", {"hvac_mode": "off"})
    assert home.sent() == []
    assert _refused(home)["recent"][-1]["why"] == "disabled_at_head"
    await home.later(_ADOPTED)
    await home.recompute()
    assert home.row()["enabled"] is True
    assert home.shows()[0] == "heat"
    assert home.coord._disabled_at_head == set()


@pytest.mark.parametrize(("mode", "limit", "trip"), [
    ("heat", {"floor_low": 10.0}, 9.0), ("cool", {"floor_high": 30.0}, 31.0),
], ids=["floor", "ceiling"])
async def test_a_floor_run_in_a_room_disabled_at_the_head_ends_with_its_park(
    hass: HomeAssistant, freezer: Any, mode: str, limit: dict[str, float], trip: float,
) -> None:
    """Review 3, finding 1: an off pressed at the head disables the room (MXZ's mirror). The room
    then passes its freeze floor or overheat ceiling, and the floor run turns the head on. That
    turn-on is MXZ's, not a person's: the mirror mark ends with it, so the park that ends the run
    once the room recovers goes out, as it does for a person's own disable. Nothing is refused,
    and the store no longer carries the mark."""
    home = await house(hass, freezer, rooms=({**LEAVE, **limit}, {}))
    await home.left_on(mode)
    head = home.heads[0].entity_id
    home.heads[0].person(mode="off")
    await hass.async_block_till_done()
    await home.later(_ADOPTED)
    await home.recompute()
    assert home.row()["enabled"] is False
    assert home.coord._disabled_at_head == {"primary"}
    await home.room(0, trip)
    await home.recompute()
    assert home.shows()[0] == mode
    home.forget()
    await home.room(0, TARGET)
    await home.later(_ADOPTED)
    await home.recompute()
    assert home.shows()[0] == "off"
    assert ("set_hvac_mode", {"hvac_mode": "off"}) in home.sent()
    assert home.coord.deliveries.attributes(head)["command_status"] != "refused"
    assert _refused(home)["refused"] == 0
    assert home.coord._disabled_at_head == set()
    assert "disabled_at_head" not in (await saved_section(hass, home.entry, SECTION_ROOMS))[head]


async def test_a_persons_disable_is_not_a_mirror(hass: HomeAssistant, freezer: Any) -> None:
    home = await house(hass, freezer)
    await home.switch("_primary_enable", False)
    assert home.coord._disabled_at_head == set()


async def test_a_fault_in_the_guard_refuses_the_park_and_the_coordinator_runs_on(
    hass: HomeAssistant, freezer: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = await house(hass, freezer)
    await home.left_on("heat")
    head = home.heads[0].entity_id

    def broken(_climate_id: str) -> Any:
        raise RuntimeError("invented fault")

    monkeypatch.setattr(home.coord.never_off, "_facts", broken)
    home.forget()
    await home.coord.deliveries.async_send(head, "set_hvac_mode", {"hvac_mode": "off"})
    await home.coord.deliveries.async_send(head, "set_hvac_mode", {"hvac_mode": "heat"})
    assert home.sent() == [("set_hvac_mode", {"hvac_mode": "heat"})]
    assert _refused(home)["recent"][0]["why"] == "guard_error"
    await home.room(0, TARGET + 0.5)
    assert home.coord.last_update_success


async def test_a_refused_park_drops_the_rest_of_its_delivery(hass: HomeAssistant, freezer: Any) -> None:
    """A delivery whose park is refused sends none of its later steps (its fan hand-back or a
    parked setpoint), and its head's command status says it was refused."""
    home = await house(hass, freezer)
    await home.left_on("heat")
    head = home.heads[0].entity_id
    home.forget()
    task = home.coord.deliveries.queue(head, "off", TARGET, TARGET, engage="satisfied", parked_target=TARGET)
    assert task is not None
    await task
    await hass.async_block_till_done()
    assert home.sent() == []
    assert home.coord.deliveries.attributes(head)["command_status"] == "refused"
    assert _refused(home)["refused"] == 1


# -- the sequences reported in #198 and #199, through tests/never_off_house.py's oracle ----------

async def test_198_an_off_at_the_head_and_on_again_six_seconds_later_is_left_on(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """#198: off at the head; MXZ mirrors it by disabling the room after the adopt delay; the
    head is on again in heat 6 s after the off, which enables the room. No off follows."""
    home, _ = await run_steps(
        hass, freezer, caplog, [("head", "off"), ("wait", 6), ("head", "heat"), ("wait", 600)],
    )
    assert home.shows()[0] == "heat"
    assert home.row()["left_alone"] == "heat"
    assert hass.states.get(home.eid("_primary_enable")).state == "on"
    await close_house(hass, home)


async def test_198_an_off_at_the_head_and_on_again_300_seconds_later_is_left_on(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    home, _ = await run_steps(
        hass, freezer, caplog, [("head", "off"), ("wait", 300), ("head", "heat"), ("wait", 600)],
    )
    assert home.shows()[0] == "heat"
    assert home.row()["left_alone"] == "heat"
    await close_house(hass, home)


@pytest.mark.parametrize("then", [0, 4, 13, 300, 3600], ids=lambda s: f"{s}s")
@pytest.mark.parametrize("with_context", [True, False], ids=["person", "bare"])
async def test_a_turn_on_after_a_disable_inside_the_hold_of_an_off_at_the_head_enables_the_room(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, then: int, with_context: bool,
) -> None:
    """Review 3, finding 2: a person presses off at the head and, 4 s later, inside that off's
    adopt hold, turns the room off in Home Assistant. The disable ends the hold with nothing
    adopted, but the head is off by the person's press, not by a write of MXZ's. Turning the
    head on in heat ``then`` seconds later is the person's turn-on: it enables the room and the
    head is left on (docs/FEATURES.md), as when the disable comes after the hold."""
    home, _ = await run_steps(hass, freezer, caplog, [
        ("head", "off"), ("wait", 4), ("enable", False, with_context), ("wait", then),
        ("head", "heat"), ("wait", 60),
    ])
    try:
        assert home.shows()[0] == "heat"
        assert hass.states.get(home.eid("_primary_enable")).state == "on"
        assert home.row()["left_alone"] == "heat"
    finally:
        await close_house(hass, home)


@pytest.mark.parametrize("temp", [TARGET, TARGET - 0.5], ids=["satisfied", "calling"])
async def test_199_a_13_second_node_reboot_leaves_the_head_on(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, temp: float,
) -> None:
    """#199: the node reboots, its sensor is unknown for 13 s; the room, at its target or below
    it and calling, keeps its head on."""
    home, _ = await run_steps(hass, freezer, caplog, [
        ("temp", temp), ("wait", SETTLE),
        ("node", "down"), ("wait", 4), ("node", "up"), ("wait", 9), ("sensor", "back"), ("wait", 600),
    ])
    assert home.shows()[0] == "heat"
    assert home.row()["leave_alone_reason"] is None
    await close_house(hass, home)


@pytest.mark.parametrize("after", [1, 10, 38], ids=lambda s: f"{s}s")
async def test_an_off_at_the_head_a_restart_and_on_again_while_starting_is_left_on(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, after: int,
) -> None:
    """Review 1, finding 1: off at the head, which MXZ mirrors by disabling the room; Home
    Assistant restarts; the person turns the head on in heat ``after`` seconds later, inside
    the startup quiet window. MXZ sends no off, and once the window is over the turn-on enables
    the room, as one after the window does."""
    home, _ = await run_steps(hass, freezer, caplog, [
        ("head", "off"), ("wait", _ADOPTED),
        ("start", "restart"), ("wait", after), ("head", "heat"), ("wait", 600),
    ])
    assert home.shows()[0] == "heat"
    assert hass.states.get(home.eid("_primary_enable")).state == "on"
    assert home.row()["left_alone"] == "heat"
    await close_house(hass, home)


async def test_a_turn_on_while_starting_is_judged_only_once_the_start_is_over(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """Owner decision A-judge: nothing is adopted during startup quiet. The turn-on 10 s after
    the restart leaves the room disabled and the head on until the quiet ends; then it is judged
    as a turn-on made then, and enables the room."""
    home, world = await open_house(hass, freezer)
    try:
        for step in [("head", "off"), ("wait", _ADOPTED), ("start", "restart"), ("wait", 10), ("head", "heat"),
                     ("wait", STARTUP_RECOVER_DELAY - 20)]:
            await drive(home, world, step)
        assert hass.states.get(home.eid("_primary_enable")).state == "off"
        assert home.shows()[0] == "heat"
        await drive(home, world, ("wait", 20 + ADOPT_DELAY + 1))
        assert hass.states.get(home.eid("_primary_enable")).state == "on"
        assert home.shows()[0] == "heat"
        assert world.parks == []
    finally:
        await close_house(hass, home)


@pytest.mark.parametrize("start", ["reload", "restart"])
async def test_the_mirror_of_an_off_at_the_head_survives_a_start(
    hass: HomeAssistant, freezer: Any, start: str,
) -> None:
    """Review 1, finding 1: a disable MXZ made mirroring an off at the head is still MXZ's
    after a reload or a restart, so a park for it is refused once the head is on again, as it
    is without the start; a person's own disable stays a person's."""
    home, world = await open_house(hass, freezer)
    try:
        for step in [("head", "off"), ("wait", _ADOPTED), ("start", start)]:
            await drive(home, world, step)
        assert home.coord._disabled_at_head == {"primary"}
        home.heads[0].person(mode="heat")
        await hass.async_block_till_done()
        await home.coord.deliveries.async_send(world.head, "set_hvac_mode", {"hvac_mode": "off"})
        await hass.async_block_till_done()
        assert world.parks == []
        assert _refused(home)["recent"][-1]["why"] == "disabled_at_head"
        await home.switch("_primary_enable", False)
        await drive(home, world, ("start", start))
        assert home.coord._disabled_at_head == set()
    finally:
        await close_house(hass, home)


async def test_the_mirror_mark_rides_in_the_enable_switchs_restore_data(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """With no room state store (an older install's restart), the enable switch's restore data
    still carries the mark; a room whose disable was a person's carries none, as before."""
    home, world = await open_house(hass, freezer)
    try:
        for step in [("head", "off"), ("wait", _ADOPTED)]:
            await drive(home, world, step)
        sid = home.eid("_primary_enable")
        async with stopped(hass, home.entry):
            assert stored_state(hass, sid).extra_data.as_dict() == {
                "hands_off_released": False, "disabled_at_head": True,
            }
            await forget_room_state(hass, home.entry)
        assert home.coord._disabled_at_head == {"primary"}
        await home.switch("_primary_enable", False)
        async with stopped(hass, home.entry):
            assert stored_state(hass, sid).extra_data.as_dict() == {"hands_off_released": False}
            await forget_room_state(hass, home.entry)
        assert home.coord._disabled_at_head == set()
    finally:
        await close_house(hass, home)


async def test_an_off_at_the_head_then_a_restart_before_it_is_taken_and_on_again_is_left_on(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """Blocked class A: Home Assistant restarts inside the adopt hold of an off at the head (the
    room stays enabled), and the person turns the head on in heat inside startup quiet. Today
    the plan parks it and the guard refuses the park."""
    home, _ = await run_steps(hass, freezer, caplog, [
        ("head", "off"), ("start", "restart"), ("wait", 10), ("head", "heat"), ("wait", 300),
    ])
    assert home.shows()[0] == "heat"
    await close_house(hass, home)


async def test_a_room_change_inside_the_adopt_hold_of_a_turn_on_leaves_the_head_on(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """Blocked class A: a parked head turned on at the remote, and inside its adopt hold the
    room's enable is written in Home Assistant (on, as it already was). The hold ends with
    nothing adopted; today the plan parks the head and the guard refuses the park."""
    home, _ = await run_steps(hass, freezer, caplog, [
        ("head", "off"), ("wait", 61), ("enable", True, True), ("head", "heat"), ("enable", True, False),
    ])
    assert home.shows()[0] == "heat"
    await close_house(hass, home)


_DISABLED_BY = {
    "mirror": [("head", "off"), ("wait", _ADOPTED)],
    "person": [("enable", False, True), ("wait", 30)],
}


@pytest.mark.parametrize("before", [0, 3], ids=lambda s: f"{s}s")
@pytest.mark.parametrize("start", ["reload", "restart"])
@pytest.mark.parametrize("disabled_by", list(_DISABLED_BY))
async def test_a_turn_on_a_start_falls_inside_the_adopt_hold_of_is_still_judged(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, disabled_by: str, start: str, before: int,
) -> None:
    """Review 2, found by the property once its waits fall between paired events: a disabled room
    (MXZ's mirror of an off at the head, or a person's disable) whose head the person turns on in
    heat, and a reload or restart ``before`` seconds later, inside the turn-on's 5 s adopt hold.
    Without the start the turn-on enables the room and it is left on. The start lost the hold:
    the room stayed disabled, and its plan parked the head (the guard refused that for the mirror,
    and let it out for the person's disable). Decision A-judge: the turn-on is judged, never
    dropped, so the hold outlasts the start and the turn-on is judged at its end."""
    home, _ = await run_steps(hass, freezer, caplog, [
        *_DISABLED_BY[disabled_by], ("head", "heat"), ("wait", before), ("start", start), ("wait", 600),
    ])
    assert home.shows()[0] == "heat"
    assert hass.states.get(home.eid("_primary_enable")).state == "on"
    assert home.row()["left_alone"] == "heat"
    assert home.coord.never_off.refused == 0
    await close_house(hass, home)


async def test_the_store_marks_a_turn_on_only_while_it_waits_in_its_hold(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """The room record carries ``turn_on_waits`` from the turn-on, written at once, until its
    hold ends; an off at the head, which is no turn-on, never sets it."""
    home, world = await open_house(hass, freezer)
    try:
        head = world.head
        for step in [("head", "off"), ("wait", 1)]:
            await drive(home, world, step)
        assert "turn_on_waits" not in (await saved_section(hass, home.entry, SECTION_ROOMS))[head]
        for step in [("wait", _ADOPTED), ("head", "heat")]:
            await drive(home, world, step)
        assert (await saved_section(hass, home.entry, SECTION_ROOMS))[head]["turn_on_waits"] is True
        await drive(home, world, ("wait", _ADOPTED))
        assert hass.states.get(home.eid("_primary_enable")).state == "on"
        assert "turn_on_waits" not in (await saved_section(hass, home.entry, SECTION_ROOMS))[head]
    finally:
        await close_house(hass, home)


async def test_a_person_turning_the_head_on_after_their_disable_takes_back_the_disable(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review 2, finding 2: the oracle reads a person's turn-on at the head after their disable as
    their latest word. The disable parks the head (allowed); the turn-on 12 s later is adopted, the
    room is enabled and left on in heat; a park then forced past the guard to the head showing heat
    is not allowed."""
    home, world = await run_steps(hass, freezer, caplog, [
        ("enable", False, True), ("wait", 12), ("head", "heat"), ("wait", 12),
    ])
    try:
        assert hass.states.get(home.eid("_primary_enable")).state == "on"
        assert home.row()["left_alone"] == "heat"
        monkeypatch.setattr(home.coord.never_off, "allows", lambda *_: True)
        await home.coord.deliveries.async_send(world.head, "set_hvac_mode", {"hvac_mode": "off"})
        await hass.async_block_till_done()
        # The park for the person's disable, then the forced one.
        assert [(p.mode, p.shows, p.person_off, p.allowed) for p in world.parks] == [
            ("off", "heat", True, True), ("off", "heat", False, False),
        ]
    finally:
        await close_house(hass, home)


async def test_a_vane_kick_does_not_turn_off_a_head_a_person_turned_on_during_it(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """Review 2, finding 3: a room left on, parked after a dropout past the hold (enabled, at its
    target, the house in heat), its head off. A vane pick wakes the head in fan_only, and while
    the kick moves the vane the person turns the head on in heat at the wall. The kick's final off
    is for the head it woke, not for one a person took over: it is not sent, so the guard has
    nothing to refuse, and the person's turn-on is judged as any other is. (The kick runs with no
    spin-up or travel time, so the person acts inside its vane call.)"""
    home, world = await run_steps(hass, freezer, caplog, [
        ("sensor", "lost"), ("wait", 120), ("sensor", "back"), ("wait", 30),
    ])
    try:
        assert home.shows()[0] == "off"
        assert hass.states.get(home.eid("_primary_enable")).state == "on"
        before = len(world.parks)
        shown: list[str] = []

        async def _vane(_call: Any) -> None:
            shown.append(home.shows()[0])
            await drive(home, world, ("head", "heat"))

        hass.services.async_register("select", "select_option", _vane)
        home.coord._vane_kick_spinup = 0
        home.coord._vane_kick_apply = 0
        await home.coord.async_apply_vane(world.head, "select.invented_vane", "SWING")
        await hass.async_block_till_done()
        assert shown == ["fan_only"]
        await drive(home, world, ("wait", 600))
        # The kick's wake of the off head, and nothing after it.
        assert [(p.mode, p.shows) for p in world.parks[before:]] == [("fan_only", "off")]
        assert home.coord.never_off.refused == 0
        assert home.shows()[0] == "heat"
        assert home.row()["left_alone"] == "heat"
    finally:
        await close_house(hass, home)


@pytest.mark.parametrize("index", [0, 1], ids=["option", "no_option"])
@pytest.mark.parametrize(("shows", "issued"), [("fan_only", True), ("heat", False), ("cool", False), ("off", False)])
async def test_a_vane_kicks_off_is_issued_only_while_the_head_shows_its_fan_only(
    hass: HomeAssistant, freezer: Any, index: int, shows: str, issued: bool,
) -> None:
    """The kick's last call is issued only to a head still in the kick's fan_only, with or without
    the option, as the retiring path's cleanup (``_restore_woken_heads``) already was: a head
    showing anything else was taken over, and that stands. Only an off head can be woken."""
    home = await house(hass, freezer)
    try:
        head = home.heads[index]
        head.person(mode=shows)
        await hass.async_block_till_done()
        climate_id = head.entity_id
        home.coord._vane_kicks[climate_id] = asyncio.current_task()
        try:
            assert home.coord._vane_kick_issues(climate_id, waking=False) is issued
            assert home.coord._vane_kick_issues(climate_id, waking=True) is (shows == "off")
            assert (climate_id in home.coord._vane_kick_woken) is (shows == "off")
        finally:
            home.coord._vane_kicks.pop(climate_id)
            home.coord._vane_kick_woken.discard(climate_id)
    finally:
        assert await hass.config_entries.async_remove(home.entry.entry_id)
        await hass.async_block_till_done()


async def test_a_head_turned_back_on_three_times_in_an_hour_stops_the_option_and_the_oracle_lets_its_park(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """Not vacuous, and the oracle knows the per-head check (docs/FEATURES.md): the person turns
    the head off and on again at the wall three times inside an hour. The option stops for the
    head, MXZ parks it like a room without the option, and the oracle allows that park; after two
    times nothing is parked."""
    flip = [("head", "off"), ("wait", 4), ("head", "heat"), ("wait", 13)]
    home, world = await run_steps(hass, freezer, caplog, flip * 2)
    try:
        assert world.parks == []
        assert home.shows()[0] == "heat"
        for step in flip:
            await drive(home, world, step)
        assert world.stopped
        assert home.row()["leave_alone_reason"] == "mode_changes"
        assert [(p.mode, p.shows, p.stopped, p.allowed) for p in world.parks] == [("off", "heat", True, True)]
    finally:
        await close_house(hass, home)


@pytest.mark.parametrize("start", ["reload", "restart"])
async def test_a_dropout_across_a_start_keeps_the_hold(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, start: str,
) -> None:
    """Blocked class B: the room's sensor drops out and the entry reloads, or Home Assistant
    restarts, 0 s into the dropout. Today the head is parked at once."""
    home, _ = await run_steps(hass, freezer, caplog, [
        ("sensor", "lost"), ("start", start), ("wait", 30), ("sensor", "back"), ("wait", 600),
    ])
    assert home.shows()[0] == "heat"
    await close_house(hass, home)


@pytest.mark.parametrize("start", ["reload", "restart"])
@pytest.mark.parametrize("away", [False, True], ids=["head_in_sight", "node_down"])
async def test_a_second_start_in_the_startup_hold_parks_when_the_first_start_said(
    hass: HomeAssistant, freezer: Any, start: str, away: bool,
) -> None:
    """The sensor is lost, MXZ starts, and starts again 80 s later with no reading in between. The hold belongs to the loss, so the park goes out 90 s after the first
    start, and the oracle dates the loss from that start too: it lets this park out and would
    refuse an earlier one. With the node down the head is out of sight at both starts and is
    judged by the first mode it shows, still from the first start."""
    home, world = await open_house(hass, freezer)
    try:
        await drive(home, world, ("node", "down") if away else ("sensor", "lost"))
        await drive(home, world, ("start", start))
        await drive(home, world, ("wait", 80))
        await drive(home, world, ("start", start))
        await drive(home, world, ("wait", 5))
        if away:
            await drive(home, world, ("node", "up"))
        assert home.shows()[0] == "heat"
        assert home.row()["sensor_health"] == "holding_last_reading"
        # 85 s since the first start, 5 s since the second.
        assert world.lost_at is not None
        assert (dt_util.utcnow() - world.lost_at).total_seconds() == pytest.approx(85, abs=1e-6)
        await drive(home, world, ("wait", 4))
        assert world.parks == []
        await drive(home, world, ("wait", 2))
        await home.recompute()
        assert home.shows()[0] == "off"
        assert [(p.mode, p.shows, p.allowed) for p in world.parks] == [("off", "heat", True)]
        assert world.parks[0].lost_for == pytest.approx(SENSOR_DROPOUT_HOLD, abs=2)
    finally:
        await close_house(hass, home)


@pytest.mark.parametrize("start", ["reload", "restart"])
@pytest.mark.parametrize("seconds", [9, 10])
async def test_ten_seconds_of_readings_between_two_starts_earn_the_second_its_own_hold(
    hass: HomeAssistant, freezer: Any, start: str, seconds: int,
) -> None:
    """The other side: a reading back for ten seconds between the two starts begins a new loss
    when it goes, and the second start holds that loss for its own 90 s. A shorter return
    leaves the first start's end. The oracle follows both."""
    home, world = await open_house(hass, freezer)
    try:
        await drive(home, world, ("sensor", "lost"))
        await drive(home, world, ("start", start))
        for step in [("wait", 30), ("sensor", "back"), ("wait", seconds), ("sensor", "lost"), ("wait", 20 - seconds)]:
            await drive(home, world, step)
        await drive(home, world, ("start", start))
        # 50 s after the first start: 40 s are left of its hold, 90 s of a new one.
        left = SENSOR_DROPOUT_HOLD if seconds >= 10 else 40
        assert world.lost_at is not None
        assert (dt_util.utcnow() - world.lost_at).total_seconds() == pytest.approx(SENSOR_DROPOUT_HOLD - left, abs=1e-6)
        await drive(home, world, ("wait", left - 1))
        assert home.shows()[0] == "heat"
        assert home.row()["sensor_health"] == "holding_last_reading"
        assert world.parks == []
        await drive(home, world, ("wait", 2))
        await home.recompute()
        assert home.shows()[0] == "off"
        assert [(p.mode, p.shows, p.allowed) for p in world.parks] == [("off", "heat", True)]
        assert world.parks[0].lost_for == pytest.approx(SENSOR_DROPOUT_HOLD, abs=2)
    finally:
        await close_house(hass, home)


@pytest.mark.parametrize("loads_after", [2, 20, 60])
async def test_a_sensor_that_loads_after_mxz_at_a_restart_leaves_the_head_on(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, loads_after: int,
) -> None:
    """Blocked class B: at a restart the room's sensor is missing until its integration loads,
    ``loads_after`` seconds later. Today the head is parked at once."""
    home, world = await open_house(hass, freezer)
    try:
        reading = hass.states.get(SENSORS[0])
        async with stopped(hass, home.entry):
            hass.states.async_remove(SENSORS[0])
        await pass_time(hass, freezer, loads_after)
        hass.states.async_set(SENSORS[0], reading.state, reading.attributes)
        await pass_time(hass, freezer, 600)
        assert [p for p in world.parks if not p.allowed] == []
        assert home.shows()[0] == "heat"
    finally:
        await close_house(hass, home)


async def test_a_dropout_past_the_hold_parks_and_the_oracle_lets_it(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """Not vacuous: a dropout past the hold does park the head (the safety rule acts), and the
    oracle saw that park and allowed it."""
    home, world = await run_steps(hass, freezer, caplog, [("sensor", "lost"), ("wait", 120), ("sensor", "back")])
    assert home.shows()[0] == "off"
    assert [(p.mode, p.shows, p.allowed) for p in world.parks] == [("off", "heat", True)]
    assert world.parks[0].lost_for == pytest.approx(SENSOR_DROPOUT_HOLD, abs=REFRESH_COOLDOWN + 1)
    await close_house(hass, home)


@pytest.mark.parametrize("start", ["reload", "restart"])
async def test_a_reading_still_missing_90_s_after_a_start_parks_and_not_before(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, start: str,
) -> None:
    """Owner decision B-hold, its other half: a reading lost 30 s before a reload or restart is
    held 90 s from the start, not from the loss, and a reading still missing then parks the
    head. The oracle counts from the start too, so a park 60 s after it would fail the run."""
    home, world = await run_steps(hass, freezer, caplog, [
        ("sensor", "lost"), ("wait", 30), ("start", start), ("wait", 90 - SETTLE - 4),
    ])
    assert home.shows()[0] == "heat"
    assert world.parks == []
    for step in [("wait", 35), ("sensor", "back")]:
        await drive(home, world, step)
    assert home.shows()[0] == "off"
    assert [(p.mode, p.shows, p.allowed) for p in world.parks] == [("off", "heat", True)]
    assert world.parks[0].lost_for == pytest.approx(SENSOR_DROPOUT_HOLD, abs=REFRESH_COOLDOWN + 1)
    await close_house(hass, home)


async def test_the_oracle_catches_a_park_of_a_head_left_on(
    hass: HomeAssistant, freezer: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Not vacuous: with the guard let through, a park queued for the head left on reaches it,
    and the oracle names it."""
    home, world = await open_house(hass, freezer)
    monkeypatch.setattr(home.coord.never_off, "allows", lambda *_: True)
    await home.coord.deliveries.async_send(world.head, "set_hvac_mode", {"hvac_mode": "off"})
    await hass.async_block_till_done()
    assert [(p.mode, p.shows, p.allowed) for p in world.parks] == [("off", "heat", False)]
    await close_house(hass, home)


@pytest.mark.parametrize(("shows", "person_off", "lost_for", "stopped", "allowed"), [
    ("heat", False, None, False, False),
    ("cool", False, None, False, False),
    ("off", False, None, False, True),
    ("unavailable", False, None, False, True),
    ("heat", True, None, False, True),
    ("heat", False, SENSOR_DROPOUT_HOLD - 0.001, False, False),
    ("heat", False, SENSOR_DROPOUT_HOLD, False, True),
    ("heat", False, None, True, True),
])
def test_the_oracle_rule(shows: str, person_off: bool, lost_for: float | None, stopped: bool, allowed: bool) -> None:
    park = Park(dt_util.utcnow(), "set_hvac_mode", "off", shows, person_off, lost_for, stopped)
    assert park.allowed is allowed


def test_the_oracle_counts_turn_ons_inside_the_hour_and_forgets_them_at_a_start(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """``World.turned_on``: a turn-on takes back the person's disable; the third inside
    ``LEAVE_ALONE_MODE_CHANGE_WINDOW`` stops the option, one older than that does not count, and
    a start counts afresh."""
    world = World(hass, "climate.invented")
    world.person_off = True
    world.turned_on()
    assert not world.person_off
    freezer.tick(LEAVE_ALONE_MODE_CHANGE_WINDOW)
    world.turned_on()
    world.turned_on()
    assert not world.stopped
    world.turned_on()
    assert world.stopped
    world.started()
    assert not world.stopped
    assert world.turned_on_at == []


# -- the property's committed draw (tests/test_properties_never_off.py) ------------------------

def test_spans_reads_a_pair_and_what_fell_between() -> None:
    off, heat = ("head", "off"), ("head", "heat")
    steps = [off, ("wait", 6), heat, off, ("wait", 100), ("start", "reload"), ("wait", 200), heat, off, off]
    assert spans(steps, off, heat, "head", ends=()) == [(6, False), (300, True)]
    lost, back = ("sensor", "lost"), ("sensor", "back")
    assert spans([lost, ("temp", 21.0), ("wait", 5), back], lost, back, "sensor", ends=("temp",)) == []


def test_disables_in_hold_reads_a_disable_inside_the_hold_of_an_off_and_a_turn_on_after() -> None:
    off, heat = ("head", "off"), ("head", "heat")
    disable = ("enable", False, True)
    assert disables_in_hold([off, ("wait", 4), disable, ("wait", 300), heat])
    assert disables_in_hold([off, disable, ("enable", False, False), heat])
    assert not disables_in_hold([off, ("wait", ADOPT_DELAY), disable, heat])
    assert not disables_in_hold([off, ("wait", 1), ("wait", 4), disable, heat])
    assert not disables_in_hold([off, disable, ("enable", True, True), heat])
    assert not disables_in_hold([off, disable, off, heat])
    assert not disables_in_hold([off, ("wait", 4), heat])
    assert not disables_in_hold([disable, off, heat])


def _pressed_after(steps: list[tuple[Any, ...]], name: tuple[str, ...]) -> list[int]:
    """For each time ``name`` (eco/away, a standby hold or a lockout) begins, ends and the head
    is then turned on in heat, with waits only between the three: the seconds between its end
    and the turn-on."""
    found = []
    events = [(at, step) for at, step in enumerate(steps) if step[0] != "wait"]
    for (_, first), (ended, second), (pressed, third) in zip(events, events[1:], events[2:]):
        if (first, second, third) == ((*name, True), (*name, False), ("head", "heat")):
            found.append(sum(step[1] for step in steps[ended + 1:pressed]))
    return found


def test_pressed_after_reads_an_exit_that_ends_before_the_turn_on() -> None:
    eco, heat = ("eco",), ("head", "heat")
    steps = [("eco", True), ("wait", 3), ("eco", False), ("wait", 1), ("wait", 4), heat, ("eco", True), ("eco", False), heat]
    assert _pressed_after(steps, eco) == [5, 0]
    assert _pressed_after([("eco", True), ("eco", False), ("temp", 21.0), heat], eco) == []
    assert _pressed_after([("eco", True), heat, ("eco", False)], eco) == []
    assert _pressed_after([("lockout", "heat", True), ("lockout", "heat", False), ("wait", 13), heat], ("lockout", "heat")) == [13]
    assert _pressed_after([("lockout", "cool", True), ("lockout", "cool", False), heat], ("lockout", "heat")) == []


def test_the_committed_draw_holds_the_shapes_of_198_and_199() -> None:
    """The property's draw holds what TASK b and review 2 ask of it: an off at the head and a
    turn-on 6 s, and about 300 s, apart (#198 and its review), with a start between them (review
    1); a dropout ended well under, around and well past the 90 s hold (#199), and across a
    start (decision B-hold); a node down and up again a few seconds later (#199)."""
    drawn = committed_draw()
    assert len(drawn) == COMMITTED
    # Review 13, finding 1: every sequence ends with a wait past startup quiet and the adopt hold
    # after it, so what a turn-on during a start leads to happens inside the example.
    assert OUTLAST >= STARTUP_RECOVER_DELAY + ADOPT_DELAY
    assert all(steps[-1] == ("wait", OUTLAST) for steps in drawn)
    off_on = [span for steps in drawn for span in spans(steps, ("head", "off"), ("head", "heat"), "head", ends=())]
    dropouts = [span for steps in drawn
                for span in spans(steps, ("sensor", "lost"), ("sensor", "back"), "sensor", ends=("temp", "node"))]
    reboots = [span for steps in drawn for span in spans(steps, ("node", "down"), ("node", "up"), "node", ends=())]
    off_on_after = {waited for waited, _ in off_on}
    assert 6 in off_on_after
    assert 300 in off_on_after
    assert any(started for _, started in off_on)
    # Review 1 of #198: the start also falls inside the long off/on, not only the 6 s one.
    assert any(started and waited >= 290 for waited, started in off_on)
    lost_for = [waited for waited, _ in dropouts]
    assert any(0 < waited <= 13 for waited in lost_for)
    assert any(85 <= waited <= 95 for waited in lost_for)
    assert any(waited >= 120 for waited in lost_for)
    assert any(started and waited < 90 for waited, started in dropouts)
    # Decision B-hold: a start inside a dropout that outlasts the hold, too.
    assert any(started and waited >= SENSOR_DROPOUT_HOLD for waited, started in dropouts)
    assert any(0 < waited <= 13 for waited, _ in reboots)
    # Review 3, finding 2: an off at the head, the person's disable inside its adopt hold, then a
    # turn-on at the head.
    assert any(disables_in_hold(steps) for steps in drawn)
    # From the initial left-on room, park for cooling, then switch to the heat
    # already on at the head without another event asking for a compute.
    assert any(
        steps[0] == ("temp2", 24.0) and steps[1][0] == "wait" and steps[1][1] >= 13
        and steps[2] == ("head", "heat") and steps[3][0] == "wait" and steps[4] == ("temp2", 18.0)
        for steps in drawn if len(steps) >= 5
    )
    assert any(("head", "cool") in steps and ("temp2", 24.0) in steps for steps in drawn)
    # Review 16: a pick on the shared-mode select meets a press at the head. A head left on in
    # heat is pressed to cool and cool is picked; a head parked by a pick of cool is turned on in
    # heat and heat is picked, with no other event between.
    events = [[step for step in steps if step[0] != "wait"] for steps in drawn]
    for run in (
        [("head", "cool"), ("select", "cool")],
        [("select", "cool"), ("head", "heat"), ("select", "heat")],
    ):
        assert any(seq[at:at + len(run)] == run for seq in events for at in range(len(seq))), run
    # Review 17: eco/away, and a standby hold, park the head left on; a person turns it on in
    # heat during it, a few seconds and minutes before it ends, with no other event between.
    # Review 18, finding 2: the same with the Heat lockout.
    assert set(EXIT_KINDS) < {name[0] for name in PARKS_HEAT}
    for name in PARKS_HEAT:
        run = [(*name, True), ("head", "heat"), (*name, False)]
        pressed_for = {
            steps[3][1] if steps[3][0] == "wait" else 0
            for steps in drawn
            if [step for step in steps if step[0] != "wait"][:3] == run and steps[1][0] == "wait" and steps[1][1] >= 13
        }
        assert any(waited < REFRESH_COOLDOWN for waited in pressed_for), name
        assert any(waited >= 60 for waited in pressed_for), name
        # Review 18, finding 1: each of them ends, and a person turns the head on in heat inside
        # the refresh cooldown that holds back the compute its end asked for, and after it.
        # Anywhere in a sequence, with no other event between the three.
        pressed_after = {waited for steps in drawn for waited in _pressed_after(steps, name)}
        assert any(waited < REFRESH_COOLDOWN for waited in pressed_after), name
        assert any(waited >= REFRESH_COOLDOWN for waited in pressed_after), name
    # A lockout of each mode begins and ends among the independent events too.
    for mode in ("heat", "cool"):
        for on in (True, False):
            assert any(("lockout", mode, on) in steps for steps in drawn), (mode, on)
    # Review 19: a standby hold ends and, with no wait and no other event after it, cool is
    # picked, the head is turned on in heat and heat is picked again, at once and 6 s later; the
    # same with cool picked during the hold; and the head turned on in cool, then cool picked.
    # Each after a hold a compute saw, and after room 2's report, so that none did.
    on, off, held = ("standby", True), ("standby", False), ("wait", None)
    pick, press, undo = ("select", "cool"), ("head", "heat"), ("select", "heat")
    for run in (
        [on, held, off, pick, press, undo],
        [on, held, off, pick, press, ("wait", 6), undo],
        [on, held, pick, ("wait", 1), off, press, undo],
        [on, held, off, ("head", "cool"), pick],
    ):
        assert any(_runs(steps, run, unseen=False) for steps in drawn), run
        assert any(_runs(steps, run, unseen=True) for steps in drawn), run


def _runs(steps: list[tuple[Any, ...]], run: list[tuple[Any, ...]], *, unseen: bool) -> bool:
    """Whether ``steps`` holds ``run`` with nothing between its steps (``("wait", None)`` is a
    wait of any length), right after room 2's report that starts the refresh cooldown
    (``unseen``), or at the start of the sequence or after a wait that outlasts a cooldown."""
    for first in range(len(steps) - len(run) + 1):
        found = steps[first:first + len(run)]
        if not all(got == want or (want == ("wait", None) and got[0] == "wait") for got, want in zip(found, run)):
            continue
        before = steps[first - 1] if first else ("wait", REFRESH_COOLDOWN)
        if before == UNSEEN if unseen else (before[0] == "wait" and before[1] >= REFRESH_COOLDOWN):
            return True
    return False


def test_a_run_of_steps_is_found_only_whole_and_only_after_what_it_must_follow() -> None:
    """``_runs`` reads the draw for the shape test above: it must not pass on a part of a run,
    on one with a step between, or on one that follows the wrong thing."""
    run = [("standby", True), ("wait", None), ("standby", False), ("select", "cool")]
    whole = [("standby", True), ("wait", 3), ("standby", False), ("select", "cool")]
    assert _runs(whole, run, unseen=False)
    assert _runs([("head", "off"), ("wait", 13), *whole, ("wait", 45)], run, unseen=False)
    assert _runs([UNSEEN, *whole], run, unseen=True)
    assert not _runs(whole, run, unseen=True)
    assert not _runs([UNSEEN, *whole], run, unseen=False)
    assert not _runs([("head", "off"), ("wait", 4), *whole], run, unseen=False)
    assert not _runs(whole[:-1], run, unseen=False)
    assert not _runs([*whole[:3], ("wait", 1), whole[3]], run, unseen=False)
    assert not _runs([whole[0], *whole[2:]], run, unseen=False)


@pytest.mark.parametrize("recovery", [0, 9, 10, 11])
@pytest.mark.parametrize("write", [False, True])
async def test_a_reboot_after_a_long_loss_needs_ten_seconds_of_recovery(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, recovery: int, write: bool,
) -> None:
    """The enable write puts the first report inside the refresh cooldown. With zero
    recovery time this is the sequence that stopped the third review round."""
    steps: list[tuple[Any, ...]] = [("node", "down"), ("wait", 290)]
    if write:
        steps.append(("enable", True, False))
    steps.extend([("wait", 6), ("temp", 18.0)])
    if recovery:
        steps.append(("wait", recovery))
    steps.extend([("node", "down"), ("wait", 13), ("node", "up")])
    home, world = await run_steps(hass, freezer, caplog, steps)
    try:
        parks = [park for park in world.parks if park.shows == "heat"]
        if recovery < 10:
            assert home.shows()[0] == "off"
            assert home.row()["sensor_health"] == "invalid"
            assert len(parks) == 1
            assert parks[0].lost_for is not None and parks[0].lost_for >= 309
        else:
            assert parks == []
            assert home.shows()[0] == "heat"
            assert home.row()["sensor_health"] == "holding_last_reading"
            assert home.row()["temp"] == 18.0
    finally:
        await close_house(hass, home)


@pytest.mark.parametrize("recovery", [9, 10])
async def test_the_oracle_only_allows_a_park_while_the_reading_is_missing(
    hass: HomeAssistant, freezer: Any, recovery: int,
) -> None:
    """Feed the oracle a park while live and one after a second loss, without a refresh."""
    home, world = await open_house(hass, freezer)
    try:
        world.lose("unknown")
        freezer.tick(120)
        world.read()
        freezer.tick(5)
        world.read("18")
        freezer.tick(recovery - 5)
        for missing in (False, True):
            if missing:
                world.lose("unavailable")
            hass.bus.async_fire("call_service", {
                "domain": "climate", "service": "turn_off", "service_data": {"entity_id": world.head},
            })
        assert [park.allowed for park in world.parks] == [False, recovery < 10]
    finally:
        await close_house(hass, home)


@pytest.mark.parametrize("start", [None, "reload", "restart"])
async def test_a_node_reboot_inside_the_hold_of_a_turn_on_keeps_the_press(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, start: str | None,
) -> None:
    """The head reports the turn-on before going offline. It is still offline at
    the end of the adopt hold. Judge the press when the head reports again."""
    steps: list[tuple[Any, ...]] = [
        ("head", "off"), ("wait", 120), ("head", "heat"), ("wait", 1), ("node", "down"),
    ]
    if start:
        steps.append(("start", start))
    home, world = await run_steps(hass, freezer, caplog, [
        *steps, ("wait", 13), ("node", "up"), ("sensor", "back"), ("wait", 60),
    ])
    try:
        assert home.row()["enabled"]
        assert home.row()["left_alone"] == "heat"
        assert home.shows()[0] == "heat"
        assert not [park for park in world.parks if park.shows == "heat"]
    finally:
        await close_house(hass, home)


async def test_a_disable_during_the_reboot_cancels_the_waiting_turn_on(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    home, world = await run_steps(hass, freezer, caplog, [
        ("head", "off"), ("wait", 120), ("head", "heat"), ("wait", 1), ("node", "down"),
        ("wait", 13), ("enable", False, True), ("node", "up"), ("sensor", "back"), ("wait", 60),
    ])
    try:
        assert not home.row()["enabled"]
        assert home.shows()[0] == "off"
        assert any(park.shows == "heat" and park.person_off for park in world.parks)
    finally:
        await close_house(hass, home)


async def test_a_turn_on_entirely_offline_keeps_the_room_disabled_on_reconnect(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """A reconnect in heat looks the same as the head restarting in heat by itself."""
    home, world = await run_steps(hass, freezer, caplog, [
        ("enable", False, False), ("wait", 95), ("node", "down"), ("wait", 13),
        ("head", "heat"), ("wait", 30), ("node", "up"), ("wait", 30),
    ])
    try:
        assert not home.row()["enabled"]
        assert home.shows()[0] == "off"
        assert [(park.shows, park.mode, park.person_off) for park in world.parks] == [
            ("heat", "off", True),
            ("unavailable", "off", True), ("unavailable", "off", True),
            ("heat", "off", True),
        ]
        assert not world.turned_on_at
    finally:
        await close_house(hass, home)


@pytest.mark.parametrize("outage", [300, 600])
async def test_a_reconnect_off_after_the_park_expired_precedes_a_real_turn_on(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, outage: int,
) -> None:
    """The expired off cannot hide the next heat press."""
    home, world = await run_steps(hass, freezer, caplog, [
        ("node", "down"), ("head", "off"), ("wait", outage), ("node", "up"),
        ("sensor", "back"), ("wait", 30), ("head", "heat"), ("wait", 30),
    ])
    try:
        assert home.row()["enabled"]
        assert home.row()["left_alone"] == "heat"
        assert home.shows()[0] == "heat"
        assert home.coord.head_write_diagnostics(world.head)["record"]["confirmed"]["hvac_mode"] == "heat"
    finally:
        await close_house(hass, home)


@pytest.mark.parametrize("delay,reload", [(10, False), (120, False), (120, True)])
@pytest.mark.parametrize("gap", [1, 30])
async def test_an_offline_park_cannot_explain_a_press_after_reconnecting_in_heat(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
    delay: int, reload: bool, gap: int,
) -> None:
    home, world = await run_steps(hass, freezer, caplog, [
        ("node", "down"), ("wait", 95), ("temp", 18),
        *([("start", "reload")] if reload else []),
        ("wait", delay), ("node", "up"), ("wait", 30),
        ("head", "off"), ("wait", gap),
    ])
    try:
        assert any(park.shows == "unavailable" and park.mode == "off" for park in world.parks)
        assert home.shows()[0] == "off"
        if gap > ADOPT_DELAY:
            assert not home.row()["enabled"]
            assert home.coord.disabled_at_head(home.coord.zones[0].slug)
        await drive(home, world, ("head", "heat"))
        await drive(home, world, ("wait", 30))
        assert home.row()["enabled"]
        assert home.shows()[0] == "heat"
        assert home.coord.head_write_diagnostics(world.head)["record"]["confirmed"]["hvac_mode"] == "heat"
    finally:
        await close_house(hass, home)


@pytest.mark.parametrize("start", ["reload", "restart"])
async def test_an_offline_park_before_the_first_action_report_cannot_hide_a_remote_off(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, start: str,
) -> None:
    home, world = await run_steps(hass, freezer, caplog, [
        ("node", "down"), ("start", start), ("wait", 45), ("enable", False, True),
        ("wait", 30), ("temp", 18), ("enable", True, True),
        ("wait", 120), ("node", "up"), ("wait", 30), ("head", "off"),
        ("wait", 1), ("head", "heat"), ("wait", 30), ("head", "off"), ("wait", 30),
    ])
    try:
        assert any(park.shows == "unavailable" and park.mode == "off" for park in world.parks)
        assert not home.row()["enabled"]
        assert home.shows()[0] == "off"
        assert home.coord.head_write_diagnostics(world.head)["record"]["confirmed"]["hvac_mode"] == "off"
    finally:
        await close_house(hass, home)


@pytest.mark.parametrize("offline", [1, 85])
async def test_a_reconnect_during_a_new_hold_cannot_retry_the_previous_safety_park(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
    offline: int,
) -> None:
    home, world = await run_steps(hass, freezer, caplog, [
        ("node", "down"), ("wait", 1), ("node", "up"), ("wait", 95),
        ("sensor", "back"), ("wait", 4), ("sensor", "back"), ("wait", 600),
    ])
    try:
        assert home.shows()[0] == "off"
        for step in [("node", "down"), ("wait", offline), ("head", "heat"), ("wait", 1), ("node", "up")]:
            await drive(home, world, step)
        assert home.shows()[0] == "heat"
        assert not _refused(home)["recent"]
        await drive(home, world, ("wait", 105 - offline))
        assert home.shows()[0] == "off"
        assert all(
            park.lost_for is not None and park.lost_for >= SENSOR_DROPOUT_HOLD
            for park in world.parks if park.shows == "heat"
        )
    finally:
        await close_house(hass, home)


async def test_a_park_sent_before_the_outage_can_still_land_after_reconnect(
    hass: HomeAssistant, freezer: Any,
) -> None:
    head = DropsAnOff("a")
    home = await house(hass, freezer, heads=[head, LeftOnHead("b")])
    await home.left_on("heat")
    head.drops = 10
    hass.states.async_set(SENSORS[0], "unavailable")
    await hass.async_block_till_done()
    await home.later(SENSOR_DROPOUT_HOLD + 1)
    assert head.drops < 10
    head._attr_available = False
    head.async_write_ha_state()
    await home.later(11)
    hass.states.async_set(SENSORS[0], "18", {"unit_of_measurement": "°C"})
    await home.later(11)
    head._attr_available = True
    head.async_write_ha_state()
    await hass.async_block_till_done()
    assert home.shows()[0] == "heat"
    head.person(mode=HVACMode.OFF)
    await home.later(30)
    assert home.row()["enabled"]
    assert home.shows()[0] == "heat"


@pytest.mark.parametrize("disable_offline", [True, False])
async def test_a_turn_on_after_reconnecting_off_overrides_a_disable_before_refresh(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, disable_offline: bool,
) -> None:
    """The first enable starts the refresh cooldown. MXZ sees off on return
    without having sent a park. A subsequent press is the person's heat."""
    disable, reconnect = ("enable", False, True), ("node", "up")
    home, world = await run_steps(hass, freezer, caplog, [
        ("enable", True, True), ("node", "down"), ("head", "off"),
        *((disable, reconnect) if disable_offline else (reconnect, disable)),
        ("head", "heat"), ("wait", 30),
    ])
    try:
        assert home.row()["enabled"]
        assert home.row()["left_alone"] == "heat"
        assert home.shows()[0] == "heat"
        assert not world.parks
    finally:
        await close_house(hass, home)


async def test_a_dropped_sensor_park_cannot_authorize_a_retry_after_recovery(
    hass: HomeAssistant, freezer: Any,
) -> None:
    head = DropsAnOff("a")
    home = await house(hass, freezer, heads=[head, LeftOnHead("b")])
    await home.left_on("heat")
    head.drops = 10
    home.forget()
    hass.states.async_set(SENSORS[0], "unavailable")
    await hass.async_block_till_done()
    await home.later(SENSOR_DROPOUT_HOLD + 1)
    assert any(data.get("hvac_mode") == "off" for _, data in home.sent())
    assert home.shows()[0] == "heat"
    head.drops = 0
    home.forget()
    async with home.coord.deliveries._locks[head.entity_id]:
        await home.coord.async_refresh()
        assert home.coord.deliveries.current(head.entity_id).act == "off"
    hass.states.async_set(SENSORS[0], "18", {"unit_of_measurement": "°C"})
    await hass.async_block_till_done()
    assert all(data.get("hvac_mode") != "off" for _, data in home.sent())
    assert home.shows()[0] == "heat"
    assert home.row()["engage"] == "heat"
    assert _refused(home)["recent"][0]["why"] == "reason_cleared"


@pytest.mark.parametrize("start", ["reload", "restart"])
@pytest.mark.parametrize("recovery", [5, 9, 10, 11])
async def test_start_during_recovery_keeps_the_original_loss_until_ten_seconds(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, start: str, recovery: int,
) -> None:
    home, world = await run_steps(hass, freezer, caplog, [
        ("sensor", "lost"), ("wait", 80), ("sensor", "back"), ("wait", 2),
        ("start", start), ("wait", recovery - 2), ("sensor", "lost"), ("wait", 25),
    ])
    try:
        if recovery < 10:
            assert home.shows()[0] == "off"
            assert home.row()["sensor_health"] == "invalid"
            assert any(park.shows == "heat" and park.allowed for park in world.parks)
        else:
            assert home.shows()[0] == "heat"
            assert home.row()["sensor_health"] == "holding_last_reading"
            assert not world.parks
            await drive(home, world, ("wait", 55))
            assert home.shows()[0] == "off"
            assert any(park.shows == "heat" and park.allowed for park in world.parks)
    finally:
        await close_house(hass, home)


@pytest.mark.parametrize("start", [None, "reload", "restart"])
async def test_a_mirrored_disable_follows_a_running_head_on_reconnect(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, start: str | None,
) -> None:
    steps: list[tuple[Any, ...]] = [("head", "off"), ("wait", 30), ("node", "down"), ("wait", 13)]
    if start:
        steps.append(("start", start))
    home, world = await run_steps(hass, freezer, caplog, [
        *steps, ("head", "heat"), ("wait", 30), ("node", "up"), ("wait", 30),
        ("sensor", "back"), ("wait", 180),
    ])
    try:
        assert home.shows()[0] == "heat"
        assert hass.states.get(home.eid("_primary_enable")).state == "on"
        assert home.row()["enabled"]
        assert home.row()["left_alone"] == "heat"
        assert home.row()["leave_alone_status"] == "left_alone"
        assert home.row()["leave_alone_reason"] is None
        assert not any(park.shows == "heat" for park in world.parks)
    finally:
        await close_house(hass, home)


async def test_three_adopted_offs_do_not_stop_the_option_or_excuse_a_park(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    cycle = [("head", "off"), ("wait", 30), ("head", "heat"), ("wait", 30)]
    home, world = await run_steps(hass, freezer, caplog, cycle * 3)
    try:
        assert home.row()["left_alone"] == home.shows()[0] == "heat"
        hass.bus.async_fire("call_service", {
            "domain": "climate", "service": "turn_off", "service_data": {"entity_id": world.head},
        })
        assert not world.parks[-1].allowed
        assert not world.stopped
        assert not world.turned_on_at
    finally:
        await close_house(hass, home)


def _off_kept_from_adoption(reading: float) -> list[tuple[Any, ...]]:
    """Room 2 reports, which starts the refresh cooldown; a person turns the head off and, at
    once, turns the room's enable on in Home Assistant (it is on already); 6 s later they turn
    the head on again."""
    return [("temp2", reading), ("head", "off"), ("enable", True, True), ("wait", 6), ("head", "heat"), ("wait", 13)]


@pytest.mark.parametrize("steps", [
    pytest.param([
        ("head", "off"), ("enable", True, True), ("wait", 6), ("head", "heat"), ("wait", 120), ("select", "cool"),
        ("wait", 13), ("head", "heat"), ("wait", 290), ("select", "heat"), ("head", "off"), ("enable", True, True),
        ("wait", 6), ("head", "heat"), ("wait", 6), ("head", "off"), ("head", "heat"), ("wait", 45),
    ], id="drawn"),
    pytest.param([step for reading in (21.1, 21.2, 21.3) for step in _off_kept_from_adoption(reading)],
                 id="three-times-inside-a-cooldown"),
])
async def test_an_off_a_call_on_the_rooms_enable_kept_from_being_adopted_is_a_mode_change_once_the_head_is_back(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, steps: list[tuple[Any, ...]],
) -> None:
    """The oracle's count of returns (the first case is a sequence the 1,200-example random run
    drew in fix round 19; the product code review 19 read parks the same way). A call on the
    room's enable inside an off's 5 s hold ends the hold, so the off is never adopted and the
    room stays on and left alone. With the compute that call asked for held back by the refresh
    cooldown, the head is still off 6 s later, and a person who turns it on then has put a
    left-on head back in its mode: one mode change without MXZ, as when MXZ puts it back itself.
    Three in an hour stop the option, and that park is the per-head check's. The oracle took
    any off 5 s old for an adopted one, counted no return and blamed the park."""
    home, world = await run_steps(hass, freezer, caplog, steps)
    try:
        assert home.coord.never_off.refused == 0
        assert world.stopped
        assert home.row()["leave_alone_reason"] == "mode_changes"
        assert [(p.mode, p.shows, p.stopped, p.allowed) for p in world.parks][-1] == ("off", "heat", True, True)
        assert home.shows()[0] == "off"
    finally:
        await close_house(hass, home)


async def test_an_off_kept_from_being_adopted_twice_stops_nothing(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """The negative: two such returns are under the limit, so the oracle allows no park of the
    head, and none is made."""
    steps = [step for reading in (21.1, 21.2) for step in _off_kept_from_adoption(reading)]
    home, world = await run_steps(hass, freezer, caplog, steps)
    try:
        assert len(world.turned_on_at) == 2
        assert not world.stopped
        assert world.parks == []
        assert home.row()["left_alone"] == home.shows()[0] == "heat"
        hass.bus.async_fire("call_service", {
            "domain": "climate", "service": "turn_off", "service_data": {"entity_id": world.head},
        })
        assert not world.parks[-1].allowed
    finally:
        await close_house(hass, home)


async def test_a_queued_overrun_no_longer_applies_when_the_room_calls_again(
    hass: HomeAssistant, freezer: Any,
) -> None:
    home = await house(hass, freezer, rooms=({**LEAVE, ZONE_DRIFT_WARMER_BY: 2.0}, {}))
    await home.left_on("heat")
    home.heads[0].run(True)
    await home.later(16)
    await home.room(0, TARGET + 1.0)
    home.forget()
    cid = home.heads[0].entity_id
    async with home.coord.deliveries._locks[cid]:
        freezer.tick(LEAVE_ALONE_OVERRUN_SECONDS + 1)
        await home.coord.async_refresh()
        assert home.row()["leave_alone_reason"] == "overrun"
        assert home.coord.deliveries.current(cid).act == "off"
        hass.states.async_set(SENSORS[0], "18", {"unit_of_measurement": "°C"})
        assert not home.coord.never_off.allows(cid, {"hvac_mode": "off"})
    await hass.async_block_till_done()
    assert all(data.get("hvac_mode") != "off" for _, data in home.sent())
    assert home.shows()[0] == "heat"
    assert _refused(home)["recent"][0]["why"] == "reason_cleared"


async def test_rapid_returns_while_calling_do_not_let_the_oracle_excuse_a_park(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    cycle = [("head", "off"), ("wait", 4), ("head", "heat"), ("wait", 13)]
    home, world = await run_steps(hass, freezer, caplog, [("temp", 18), ("wait", 30), *cycle * 3])
    try:
        assert home.row()["engage"] == "heat"
        assert home.shows()[0] == "heat"
        assert not world.stopped
        assert not world.turned_on_at
    finally:
        await close_house(hass, home)


async def test_a_turn_on_after_mirroring_off_during_a_call_survives_the_next_refresh(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    home, world = await run_steps(hass, freezer, caplog, [
        ("head", "off"), ("wait", 290), ("head", "heat"), ("wait", 290),
        ("node", "down"), ("wait", 4), ("temp", 18.0), ("wait", 95),
        ("node", "up"), ("wait", 6), ("head", "off"), ("wait", 85),
        ("head", "heat"), ("wait", 290),
    ])
    try:
        assert home.row()["enabled"]
        assert home.row()["engage"] == home.shows()[0] == "heat"
        assert not any(park.shows == "heat" for park in world.parks)
    finally:
        await close_house(hass, home)


async def test_a_call_while_the_head_is_unavailable_owes_no_mode_echo(
    hass: HomeAssistant, freezer: Any,
) -> None:
    home, world = await open_house(hass, freezer)
    try:
        home.forget()
        for step in [("node", "down"), ("wait", 4), ("temp", 18.0), ("wait", 95)]:
            await drive(home, world, step)
        assert home.row()["engage"] == "heat"
        assert not home.sent()
        await drive(home, world, ("node", "up"))
        await drive(home, world, ("wait", 30))
        assert home.row()["engage"] == home.shows()[0] == "heat"
        assert not home.coord._head_change(world.head, {"mode"}).mode_owed
    finally:
        await close_house(hass, home)


async def test_a_call_satisfied_while_offline_leaves_the_returning_head_on(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    home, world = await run_steps(hass, freezer, caplog, [
        ("node", "down"), ("wait", 300), ("temp", 21.5), ("node", "up"),
        ("temp", 18.0), ("wait", 300), ("head", "heat"), ("wait", 120),
        ("node", "down"), ("temp", 21.5), ("wait", 13), ("node", "up"),
    ])
    try:
        assert home.row()["left_alone"] == home.shows()[0] == "heat"
        assert not any(park.shows == "heat" and not park.allowed for park in world.parks)
    finally:
        await close_house(hass, home)


@pytest.mark.parametrize("returns", ["heat", "off"])
async def test_the_first_report_after_an_offline_run_end_decides_whether_to_leave_the_head_on(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, returns: str,
) -> None:
    home, world = await run_steps(hass, freezer, caplog, [
        ("temp", 18.0), ("wait", 30), ("node", "down"),
        ("temp", 21.5), ("wait", 13), ("head", returns), ("node", "up"), ("wait", 30),
    ])
    try:
        assert home.shows()[0] == returns
        assert home.row()["left_alone"] == ("heat" if returns == "heat" else None)
        assert not any(park.shows == "heat" for park in world.parks)
    finally:
        await close_house(hass, home)


async def test_a_remote_off_before_the_disable_lands_does_not_hide_the_next_turn_on(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    home, world = await run_steps(hass, freezer, caplog, [
        ("head", "off"), ("wait", 4), ("head", "heat"), ("wait", 6),
        ("enable", False, False), ("wait", 1), ("head", "off"), ("wait", 85),
        ("sensor", "lost"), ("wait", 120), ("head", "heat"), ("wait", 4),
        ("temp", 18.0), ("wait", 13),
    ])
    try:
        assert home.row()["enabled"]
        assert home.row()["engage"] == home.shows()[0] == "heat"
        assert not any(park.shows == "heat" and not park.allowed for park in world.parks)
    finally:
        await close_house(hass, home)


async def test_an_off_report_while_disabled_sets_the_starting_mode_for_a_remote_turn_on(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    home, world = await run_steps(hass, freezer, caplog, [
        ("head", "off"), ("wait", 4), ("head", "heat"), ("wait", 6),
        # Start the refresh cooldown explicitly. On some lanes the rapid
        # reversal alone leaves the next refresh free to park immediately.
        ("temp", 21.5),
        ("enable", False, False), ("wait", 1), ("head", "off"), ("wait", 30),
    ])
    try:
        assert not home.row()["enabled"]
        assert home.shows()[0] == "off"
        assert not world.parks
        await drive(home, world, ("head", "heat"))
        await drive(home, world, ("wait", 30))
        assert home.row()["enabled"]
        assert home.row()["left_alone"] == home.shows()[0] == "heat"
        assert not any(park.shows == "heat" for park in world.parks)
    finally:
        await close_house(hass, home)


async def test_an_adopted_off_ends_a_departure_before_the_next_compute(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    home, world = await run_steps(hass, freezer, caplog, [
        ("temp", 20.5), ("head", "off"), ("sensor", "lost"), ("wait", 1),
        ("head", "heat"), ("wait", 6), ("head", "off"), ("wait", 6),
        ("head", "heat"), ("wait", 1), ("head", "off"), ("wait", 1),
        ("sensor", "lost"), ("wait", 1), ("head", "heat"), ("wait", 6),
    ])
    try:
        assert home.row()["left_alone"] == home.shows()[0] == "heat"
        assert not world.stopped
        assert len(world.turned_on_at) == 1
        assert home.coord.heads.leave_alone_attributes(world.head)["leave_alone"]["mode_changes"] == 1
    finally:
        await close_house(hass, home)


async def test_a_reversal_during_reenable_is_not_a_return_while_left_alone(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    home, world = await run_steps(hass, freezer, caplog, [
        ("head", "off"), ("wait", 30), ("head", "heat"), ("wait", 1),
        ("head", "off"), ("wait", 1), ("head", "heat"), ("wait", 30),
    ])
    try:
        guard = home.coord.heads.leave_alone_attributes(world.head)["leave_alone"]
        assert guard["mode_changes"] == 0
        assert not world.turned_on_at
        assert home.row()["left_alone"] == home.shows()[0] == "heat"
    finally:
        await close_house(hass, home)


async def test_enabling_an_already_enabled_room_does_not_interrupt_a_rapid_return(
    hass: HomeAssistant, freezer: Any,
) -> None:
    home, world = await open_house(hass, freezer)
    try:
        for count, steps in enumerate((
            [("head", "off"), ("enable", True, False), ("head", "heat")],
            [("head", "off"), ("wait", 4), ("head", "heat")],
            [("wait", 120), ("head", "off"), ("wait", 1), ("head", "heat")],
        ), 1):
            for step in steps:
                await drive(home, world, step)
            assert home.coord.heads.leave_alone_attributes(world.head)["leave_alone"]["mode_changes"] == count
            assert len(world.turned_on_at) == count
            assert world.stopped == (count == 3)
            if count < 3:
                assert not world.parks
        await drive(home, world, ("wait", 30))
        assert home.row()["leave_alone_reason"] == "mode_changes"
        assert [(park.mode, park.stopped, park.allowed) for park in world.parks] == [("off", True, True)]
    finally:
        await close_house(hass, home)


async def test_the_oracle_observes_a_return_even_before_another_remote_press(
    hass: HomeAssistant, freezer: Any,
) -> None:
    home, world = await open_house(hass, freezer)
    try:
        await drive(home, world, ("head", "off"))
        assert home.shows()[0] == "off"
        await drive(home, world, ("enable", True, False))
        await drive(home, world, ("wait", 13))
        assert home.shows()[0] == "heat"
        assert home.coord.heads.leave_alone_attributes(world.head)["leave_alone"]["mode_changes"] == 1
        assert len(world.turned_on_at) == 1
        assert not world.stopped
        assert not world.parks
    finally:
        await close_house(hass, home)


@pytest.mark.parametrize(("retry", "mode", "temp", "park"), [
    pytest.param(False, "heat", 18, "off", id="waiting_for_run"),
    pytest.param(True, "heat", 18, "off", id="released"),
    (False, "heat", 20, "off"),
    (True, "heat", 20, "off"),
    (False, "cool", 22, "fan_only"),
    (False, "cool", 24, "fan_only"),
])
async def test_a_new_call_cancels_a_queued_idle_park(
    hass: HomeAssistant, freezer: Any, retry: bool, mode: str, temp: int, park: str,
) -> None:
    if retry:
        head = DropsAnOff("a")
        home = await house(hass, freezer, heads=[head, LeftOnHead("b")])
        await home.left_on("heat")
        head.drops = 10
        await home.switch("_coordinator_enable", False)
        await home.recompute()
        await home.switch("_coordinator_enable", True)
        await home.recompute()
        assert home.shows()[0] == "heat"
        assert any(data.get("hvac_mode") == "off" for _, data in home.sent())
        head.drops = 0
    else:
        home = await _parked_in(hass, freezer, mode, options={CONF_ACCEPT_HEAD_CHANGES: False})
    home.forget()
    cid = home.heads[0].entity_id
    async with home.coord.deliveries._locks[cid]:
        if not retry:
            home.heads[0].person(mode=HVACMode(mode))
            await asyncio.sleep(0)
        await home.coord.async_refresh()
        assert home.coord.deliveries.current(cid).act == park
    hass.states.async_set(SENSORS[0], str(temp), {"unit_of_measurement": "°C"})
    await hass.async_block_till_done()
    assert all(data.get("hvac_mode") not in ("off", "fan_only") for _, data in home.sent())
    assert home.shows()[0] == home.row()["engage"] == mode
    assert _refused(home)["recent"][0]["why"] == "reason_cleared"


async def test_a_remote_turn_on_precedes_a_queued_vane_wake(hass: HomeAssistant, freezer: Any) -> None:
    home, world = await open_house(hass, freezer)
    try:
        await drive(home, world, ("enable", False, True))
        await drive(home, world, ("wait", 30))
        assert home.shows()[0] == "off"
        home.coord._vane_kick_spinup = home.coord._vane_kick_apply = 0
        selected = []

        async def select(call: Any) -> None:
            selected.append((call.data["option"], home.shows()[0]))

        hass.services.async_register("select", "select_option", select)
        before = len(world.parks)
        async with home.coord.deliveries._locks[world.head]:
            await home.coord.async_apply_vane(world.head, "select.invented_vane", "SWING")
            await asyncio.sleep(0)
            world.pressed_on()
            home.heads[0].person(mode=HVACMode.HEAT)
            await asyncio.sleep(0)
            assert world.head in home.coord._turn_on_waits
        await hass.async_block_till_done()
        await drive(home, world, ("wait", 30))
        assert world.parks[before:] == []
        assert selected == [("SWING", "heat")]
        assert home.shows()[0] == "heat"
        assert home.row()["enabled"]
        assert home.coord.never_off.refused == 0
    finally:
        await close_house(hass, home)


@pytest.mark.parametrize("mirror", [True, False])
async def test_a_running_head_reconnected_before_start(hass: HomeAssistant, freezer: Any, mirror: bool) -> None:
    home, world = await open_house(hass, freezer)
    try:
        await drive(home, world, ("head", "off") if mirror else ("enable", False, True))
        await drive(home, world, ("wait", 30))
        assert home.coord.disabled_at_head("primary") is mirror
        assert home.shows()[0] == "off"
        await drive(home, world, ("node", "down"))
        async with stopped(hass, home.entry):
            home.heads[0]._attr_available = True
            home.heads[0].person(mode=HVACMode.HEAT)
            world.read()
        await drive(home, world, ("wait", 30))
        assert not home.row()["enabled"]
        if mirror:
            assert home.shows()[0] == "heat"
        await drive(home, world, ("wait", 90))
        assert home.row()["enabled"] is mirror
        assert hass.states.get(home.eid("_primary_enable")).state == ("on" if mirror else "off")
        assert home.shows()[0] == ("heat" if mirror else "off")
        assert home.coord.never_off.refused == 0
    finally:
        await close_house(hass, home)


async def test_the_first_return_during_startup_does_not_excuse_a_park(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    cycle = [("head", "off"), ("wait", 4), ("head", "heat"), ("wait", 1)]
    home, world = await run_steps(hass, freezer, caplog, [("start", "restart"), *cycle * 3, ("wait", 60)])
    try:
        assert home.row()["left_alone"] == home.shows()[0] == "heat"
        assert home.coord.heads.leave_alone_attributes(world.head)["leave_alone"]["mode_changes"] == 2
        hass.bus.async_fire("call_service", {
            "domain": "climate", "service": "turn_off", "service_data": {"entity_id": world.head},
        })
        assert not world.parks[-1].allowed
        assert not world.stopped
        assert len(world.turned_on_at) == 2
    finally:
        await close_house(hass, home)


@pytest.mark.parametrize("source", ["direct", "user", "script", "parent"])
async def test_enable_off_context_at_the_switch(
    hass: HomeAssistant, freezer: Any, monkeypatch: pytest.MonkeyPatch, source: str,
) -> None:
    """Check the provenance HA actually supplies, including a script started without context."""
    home, world = await open_house(hass, freezer)
    received: list[Context | None] = []
    turn_off = MXZZoneEnableSwitch.async_turn_off

    async def observe(switch: MXZZoneEnableSwitch, **kwargs: Any) -> None:
        received.append(switch._context)
        await turn_off(switch, **kwargs)

    monkeypatch.setattr(MXZZoneEnableSwitch, "async_turn_off", observe)
    try:
        if source in ("script", "parent"):
            sequence = cv.SCRIPT_SCHEMA([{
                "service": "switch.turn_off", "data": {"entity_id": home.eid("_primary_enable")},
            }])
            context = Context(parent_id=Context().id) if source == "parent" else None

            @callback
            def scripted_disable(event: Event) -> None:
                if event.data["domain"] == "switch" and event.data["service"] == "turn_off":
                    world.person_off = event.context is not None and bool(event.context.id)

            unsubscribe = hass.bus.async_listen("call_service", scripted_disable)
            try:
                await Script(hass, sequence, "Room off", "script").async_run(context=context)
            finally:
                unsubscribe()
        else:
            await drive(home, world, ("enable", False, source == "user"))
        await drive(home, world, ("wait", 30))
        assert len(received) == 1
        actual = received[0]
        assert actual is not None and actual.id
        assert (actual.user_id is not None) == (source == "user")
        assert (actual.parent_id is not None) == (source == "parent")
        assert home.shows()[0] == "off"
        assert [park.mode for park in world.parks] == ["off"]
        assert world.parks[0].person_off and world.parks[0].allowed
    finally:
        await close_house(hass, home)


@pytest.mark.parametrize("before_release", [False, True])
@pytest.mark.parametrize("delay", [0, 2, 6])
async def test_a_press_overtakes_a_queued_disable(
    hass: HomeAssistant, freezer: Any, delay: int, before_release: bool,
) -> None:
    home = await house(hass, freezer)
    await home.left_on("heat")
    home.forget()
    head = home.heads[0]
    async with home.coord.deliveries._locks[head.entity_id]:
        await hass.services.async_call(
            "switch", "turn_off", {"entity_id": home.eid("_primary_enable")}, blocking=True,
        )
        await home.coord.async_refresh()
        assert home.coord.deliveries.current(head.entity_id).act == "off"
        head.person(mode=HVACMode.OFF)
        await asyncio.sleep(0)
        freezer.tick(delay)
        if before_release:
            head.person(mode=HVACMode.HEAT)
    if not before_release:
        head.person(mode=HVACMode.HEAT)
    await hass.async_block_till_done()
    await pass_time(hass, freezer, 60)
    assert all(data.get("hvac_mode") not in ("off", "fan_only") for _, data in home.sent())
    assert home.shows()[0] == "heat"
    assert home.row()["enabled"]


@pytest.mark.parametrize("press", ["during", "after", "before_outage", "offline"])
async def test_a_press_during_platform_restore_survives_startup(
    hass: HomeAssistant, freezer: Any, monkeypatch: pytest.MonkeyPatch, press: str,
) -> None:
    home = await house(hass, freezer)
    await home.left_on("heat")
    await home.switch("_primary_enable", False)
    await home.recompute()
    assert home.shows()[0] == "off"
    home.forget()
    setup = MXZCoordinator.async_setup

    async def setup_with_press(coord: MXZCoordinator) -> None:
        head = home.heads[0]
        if press == "offline":
            head._attr_available = False
            head.async_write_ha_state()
        if press != "after":
            head.person(mode=HVACMode.HEAT)
        if press == "before_outage":
            head._attr_available = False
            head.async_write_ha_state()
        await asyncio.sleep(0)
        await setup(coord)
        if press == "after":
            head.person(mode=HVACMode.HEAT)

    monkeypatch.setattr(MXZCoordinator, "async_setup", setup_with_press)
    await restart(hass, home.entry)
    if press in ("before_outage", "offline"):
        # A park attempted while unreachable cannot reach the head. Check every call from reconnect.
        home.forget()
        home.heads[0]._attr_available = True
        home.heads[0].async_write_ha_state()
        await hass.async_block_till_done()
    await pass_time(hass, freezer, 30)
    assert not home.row()["enabled"]
    if press == "offline":
        await pass_time(hass, freezer, 30)
        assert not home.row()["enabled"]
        assert home.shows()[0] == "off"
        return
    assert home.shows()[0] == "heat"
    await pass_time(hass, freezer, 30)
    assert home.row()["enabled"]
    assert home.shows()[0] == "heat"
    assert all(data.get("hvac_mode") not in ("off", "fan_only") for _, data in home.sent())
    assert home.coord.never_off.refused == 0


@pytest.mark.parametrize("accept", [True, False])
@pytest.mark.parametrize(("prior", "mode", "temp"), [(24, "heat", 18), (18, "cool", 24)])
async def test_a_reversal_runs_the_call_already_on_the_head(
    hass: HomeAssistant, freezer: Any, accept: bool, prior: int, mode: str, temp: int,
) -> None:
    home = await house(hass, freezer, options={CONF_ACCEPT_HEAD_CHANGES: accept})
    await home.room(0, prior)
    assert home.row()["engage"] == ("cool" if mode == "heat" else "heat")
    home.forget()
    home.heads[0].person(mode=HVACMode(mode))
    hass.states.async_set(SENSORS[0], str(temp), {"unit_of_measurement": "°C"})
    await home.recompute()
    assert home.coord.data.state == home.row()["demand"] == mode
    assert home.coord.never_off.refused == 0
    assert home.row()["engage"] == home.shows()[0] == mode
    assert all(data.get("hvac_mode") not in ("off", "fan_only") for _, data in home.sent())


@pytest.mark.parametrize("wait", [6, 60])
async def test_oracle_counts_returns_only_after_a_mirrored_room_resumes(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, wait: int,
) -> None:
    cycle = [("head", "off"), ("wait", 1), ("head", "heat"), ("wait", 1)]
    home, world = await run_steps(hass, freezer, caplog, [
        ("head", "off"), ("wait", 6), ("start", "restart"), ("head", "heat"),
        ("wait", wait), *cycle * 3, ("wait", 60),
    ])
    try:
        changes = home.coord.heads.leave_alone_attributes(world.head)["leave_alone"]["mode_changes"]
        if wait == 6:
            assert changes == 0
            assert home.shows()[0] == "heat"
            assert not world.parks
            hass.bus.async_fire("call_service", {
                "domain": "climate", "service": "turn_off", "service_data": {"entity_id": world.head},
            })
            assert not world.parks[-1].allowed
            assert not world.stopped
        else:
            assert changes == 3
            assert home.row()["leave_alone_reason"] == "mode_changes"
            assert world.stopped
            assert [(p.mode, p.allowed) for p in world.parks] == [("off", True)]
        assert len(world.turned_on_at) == changes
    finally:
        await close_house(hass, home)


async def test_a_press_between_two_outages_during_restore_is_witnessed(
    hass: HomeAssistant, freezer: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = await house(hass, freezer)
    await home.left_on("heat")
    await home.switch("_primary_enable", False)
    await home.recompute()
    assert home.shows()[0] == "off"
    head = home.heads[0]

    def available(value: bool) -> None:
        head._attr_available = value
        head.async_write_ha_state()

    available(False)
    await hass.async_block_till_done()
    setup = MXZCoordinator.async_setup

    async def setup_with_press(coord: MXZCoordinator) -> None:
        available(True)
        assert home.shows()[0] == "off"
        head.person(mode=HVACMode.HEAT)
        assert hass.states.get(head.entity_id).attributes["hvac_action"] == "idle"
        available(False)
        await setup(coord)

    monkeypatch.setattr(MXZCoordinator, "async_setup", setup_with_press)
    await restart(hass, home.entry)
    home.forget()
    available(True)
    await hass.async_block_till_done()
    await pass_time(hass, freezer, 70)
    assert home.shows()[0] == "heat"
    assert home.row()["enabled"]
    assert all(data.get("hvac_mode") not in ("off", "fan_only") for _, data in home.sent())
    assert _refused(home)["refused"] == 0


async def test_turning_off_accept_changes_ends_a_mirrored_disable(
    hass: HomeAssistant, freezer: Any,
) -> None:
    home = await house(hass, freezer)
    await home.left_on("heat")
    home.heads[0].person(mode=HVACMode.OFF)
    await hass.async_block_till_done()
    await home.later(_ADOPTED)
    await home.recompute()
    assert not home.row()["enabled"]
    assert home.coord.disabled_at_head("primary")
    form = await open_options_page(hass, home.entry, "comfort")
    await submit(hass.config_entries.options, form, {**prefilled(form), CONF_ACCEPT_HEAD_CHANGES: False})
    await hass.async_block_till_done()
    assert not home.coord.accept_head_changes
    home.heads[0].person(mode=HVACMode.HEAT)
    await hass.async_block_till_done()
    await pass_time(hass, freezer, 60)
    assert not home.row()["enabled"]
    assert home.shows()[0] == "off"
    assert not home.coord.disabled_at_head("primary")
    assert _refused(home)["refused"] == 0


@pytest.mark.parametrize("park", ["off", "fan_only"])
async def test_a_witnessed_press_supersedes_the_disable_at_issue(
    hass: HomeAssistant, freezer: Any, park: str,
) -> None:
    home = await house(hass, freezer)
    await home.left_on("heat")
    await home.switch("_primary_enable", False)
    await pass_time(hass, freezer, 30)
    assert home.shows()[0] == "off"
    head = home.heads[0]
    head.person(mode=HVACMode.HEAT)
    await hass.async_block_till_done()
    assert head.entity_id in home.coord._turn_on_waits
    assert not home.row()["enabled"]
    home.forget()
    await home.coord.deliveries.async_send(head.entity_id, "set_hvac_mode", {"hvac_mode": park})
    assert home.sent() == []
    assert _refused(home)["refused"] == 1
    await pass_time(hass, freezer, 30)
    assert home.row()["enabled"]
    assert home.shows()[0] == "heat"


async def test_turn_off_service_is_a_park_at_issue(hass: HomeAssistant, freezer: Any) -> None:
    home = await house(hass, freezer)
    await home.left_on("heat")
    home.forget()
    head = home.heads[0].entity_id
    await home.coord.deliveries.async_send(head, "turn_off", {})
    assert home.shows()[0] == "heat"
    assert home.sent() == []
    assert _refused(home)["refused"] == 1
    assert _refused(home)["recent"][0]["action"] == "off"


def test_malformed_mode_is_refused_without_raising(caplog: pytest.LogCaptureFixture) -> None:
    rig = _Rig()
    with caplog.at_level(logging.WARNING):
        assert not rig.guard.allows("climate.h", {"hvac_mode": ["off"]})
    assert rig.guard.refused == 1
    assert rig.guard.recent[0].why == "guard_error"
    assert len([record for record in caplog.records if record.levelno == logging.WARNING]) == 1


@pytest.mark.parametrize("why", ["floor", "no_reading", "overrun", "coordinator_off"])
def test_a_pending_turn_on_does_not_block_a_current_exit(why: str) -> None:
    waiting = facts(enabled=False, turn_on_waits=True, **EXITS[why])
    assert verdict("off", waiting, False) == never_off.Verdict(True, why)


@pytest.mark.parametrize(("mode", "temp"), [("heat", 9), ("cool", 28)])
@pytest.mark.parametrize("limit", ["eco", "lockout"])
async def test_a_protective_call_cancels_a_queued_park(
    hass: HomeAssistant, freezer: Any, mode: str, temp: int, limit: str,
) -> None:
    home = await house(hass, freezer)
    await home.left_on(mode)
    home.forget()
    cid = home.heads[0].entity_id
    async with home.coord.deliveries._locks[cid]:
        if limit == "eco":
            home.coord.eco_idle = True
        else:
            setattr(home.coord, f"{mode}_lockout", True)
        await home.coord.async_refresh()
        assert home.coord.deliveries.current(cid).act == ("fan_only" if mode == "cool" and limit == "lockout" else "off")
    hass.states.async_set(SENSORS[0], str(temp), {"unit_of_measurement": "°C"})
    assert home.coord._park_facts(cid).calls_same
    await hass.async_block_till_done()
    assert all(data.get("hvac_mode") not in ("off", "fan_only") for _, data in home.sent())
    assert home.shows()[0] == home.row()["engage"] == mode
    assert _refused(home)["recent"][0]["why"] == "reason_cleared"


@pytest.mark.parametrize("broken", [("_clock",), ("_wall",), ("_clock", "_wall")])
def test_refusal_evidence_survives_clock_faults(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, broken: tuple[str, ...],
) -> None:
    rig = _Rig()

    def fail() -> None:
        raise RuntimeError("clock unavailable")

    with monkeypatch.context() as patch, caplog.at_level(logging.WARNING):
        for attr in broken:
            patch.setattr(rig.guard, attr, fail)
        for _ in range(3):
            assert not rig.guard.allows("climate.h", {"hvac_mode": "off"})
    assert rig.guard.refused == 3
    assert len(rig.guard.recent) == 3
    assert all(r.head == "climate.h" and r.why == "left_alone" and r.at for r in rig.guard.recent)
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1 and "not sending off to climate.h (room Room 1)" in warnings[0]
    assert len([r for r in caplog.records if r.levelno >= logging.ERROR]) <= 1
    assert rig.kept == [("climate.h", "heat")] * 3
    # Restoring the clocks must neither repeat the warning immediately nor
    # silence it permanently. Another head has its own warning interval.
    with caplog.at_level(logging.WARNING):
        assert not rig.guard.allows("climate.h", {"hvac_mode": "off"})
        assert not rig.guard.allows("climate.g", {"hvac_mode": "off"})
        rig.now += NEVER_OFF_LOG_SECONDS
        assert not rig.guard.allows("climate.h", {"hvac_mode": "off"})
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 3
    assert "climate.g" in warnings[1]
    assert "climate.h" in warnings[2] and "3 more refused" in warnings[2]


def test_a_broken_refusal_history_does_not_bypass_the_log_limit(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch,
) -> None:
    class BrokenHistory:
        def append(self, record: never_off.Refusal) -> None:
            raise RuntimeError("record unavailable")

    rig = _Rig()
    monkeypatch.setattr(rig.guard, "recent", BrokenHistory())
    with caplog.at_level(logging.WARNING):
        for _ in range(3):
            assert not rig.guard.allows("climate.h", {"hvac_mode": "off"})
    assert rig.guard.refused == 3
    assert rig.kept == [("climate.h", "heat")] * 3
    assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == 1
    assert len([r for r in caplog.records if r.levelno == logging.ERROR and r.exc_info]) == 1


@pytest.mark.parametrize(("prior", "temp", "calling"), [
    ("", 22, False), ("", 22.25, True), ("cool", 21.25, True), ("cool", 21, False),
])
async def test_a_new_call_cancels_a_park_only_past_room_drift_or_during_a_run(
    hass: HomeAssistant, freezer: Any, prior: str, temp: float, calling: bool,
) -> None:
    room = {**LEAVE, ZONE_DRIFT_WARMER_BY: 1}
    home = await house(hass, freezer, rooms=(room, {}))
    await home.room(0, 24)
    if not prior:
        await home.room(0, TARGET)
    assert home.coord._engage_latch["primary"] == prior
    hass.states.async_set(SENSORS[0], str(temp), {"unit_of_measurement": "°C"})
    assert home.coord._park_facts(home.heads[0].entity_id).calls_same is calling
    assert home.coord._engage_latch["primary"] == prior
    await home.recompute()
    assert home.row()["engage"] == ("cool" if calling else "satisfied")


@pytest.mark.parametrize("start", ["reload", "restart"])
async def test_a_head_off_at_start_cannot_claim_a_hold_on_a_later_press(
    hass: HomeAssistant, freezer: Any, start: str,
) -> None:
    home, world = await open_house(hass, freezer)
    try:
        await drive(home, world, ("sensor", "lost"))
        await drive(home, world, ("wait", 120))
        assert home.shows()[0] == "off"
        loss = world.lost_at
        await drive(home, world, ("start", start))
        assert home.row()["sensor_health"] == "invalid"
        await drive(home, world, ("wait", 45))
        await drive(home, world, ("head", "heat"))
        await drive(home, world, ("wait", 15))
        await home.recompute()
        assert home.row()["sensor_health"] == "invalid"
        assert home.shows()[0] == "off"
        assert loss is not None and world.lost_at is not None
        assert world.lost_at.isoformat() == loss.isoformat()
        assert [park.allowed for park in world.parks] == [True, True]
    finally:
        await close_house(hass, home)


@pytest.mark.parametrize("first", ["off", "heat"])
async def test_first_known_head_mode_decides_the_startup_hold(
    hass: HomeAssistant, freezer: Any, first: str,
) -> None:
    home, world = await open_house(hass, freezer)
    try:
        await drive(home, world, ("node", "down"))
        await drive(home, world, ("wait", 120))
        await drive(home, world, ("start", "restart"))
        await drive(home, world, ("wait", 45))
        await drive(home, world, ("head", first))
        await drive(home, world, ("node", "up"))
        await drive(home, world, ("wait", 10))
        if first == "off":
            await drive(home, world, ("head", "heat"))
        await drive(home, world, ("wait", 15))
        await home.recompute()
        assert home.row()["sensor_health"] == ("holding_last_reading" if first == "heat" else "invalid")
        assert home.shows()[0] == first
        assert all(p.allowed for p in world.parks)
        await drive(home, world, ("wait", 21))
        await home.recompute()
        assert home.row()["sensor_health"] == "invalid"
        assert home.shows()[0] == "off"
    finally:
        await close_house(hass, home)


@pytest.mark.parametrize(("outage", "temp"), [(13, 21), (95, 18), (95, 21)])
async def test_offline_safety_park_ends_at_sensor_recovery(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, outage: int, temp: int,
) -> None:
    home, world = await run_steps(hass, freezer, caplog, [
        ("node", "down"), ("wait", outage), ("temp", temp), ("wait", 30),
        ("node", "up"), ("wait", 30),
    ])
    try:
        assert [park.mode for park in world.parks] == (["off"] if outage == 95 else [])
        assert all(park.shows == "unavailable" and park.lost_for is not None for park in world.parks)
        assert home.shows()[0] == "heat"
        if temp == 21:
            assert home.row()["left_alone"] == "heat"
    finally:
        await close_house(hass, home)


async def test_oracle_rejects_offline_park_with_a_live_reading(hass: HomeAssistant, freezer: Any) -> None:
    home, world = await open_house(hass, freezer)
    try:
        await drive(home, world, ("node", "down"))
        await drive(home, world, ("temp", 21))
        await hass.services.async_call(
            "climate", "set_hvac_mode", {"entity_id": world.head, "hvac_mode": "off"}, blocking=True,
        )
        await hass.async_block_till_done()
        assert [(park.shows, park.allowed) for park in world.parks] == [("unavailable", False)]
    finally:
        await close_house(hass, home)


@pytest.mark.parametrize("reason", ["waiting_for_run", "no_reading"])
def test_offline_guard_rechecks_the_reason_for_a_queued_park(reason: str) -> None:
    offline = facts(shows="unavailable", reason=reason)
    assert not verdict("off", offline, False).allowed
    assert verdict("off", dataclasses.replace(offline, reading=False), False).allowed
    assert verdict("off", dataclasses.replace(offline, enabled=False), False).allowed


@pytest.mark.parametrize("start", ["reload", "restart"])
@pytest.mark.parametrize(("seconds", "first"), [(1, "sensor"), (1, "head"), (9, "lost"), (10, "lost")])
async def test_start_hold_survives_a_brief_reading_before_reconnect(
    hass: HomeAssistant, freezer: Any, start: str, seconds: int, first: str,
) -> None:
    home, world = await open_house(hass, freezer)
    try:
        for step in [("node", "down"), ("wait", 95), ("start", start)]:
            await drive(home, world, step)
        before = len(world.parks)
        if first == "head":
            await drive(home, world, ("node", "up"))
        await drive(home, world, ("temp", 21))
        if first == "sensor":
            await drive(home, world, ("node", "up"))
        await drive(home, world, ("wait", seconds))
        await drive(home, world, ("sensor", "lost"))
        if first == "lost":
            await drive(home, world, ("node", "up"))
        await drive(home, world, ("wait", 15))
        assert home.shows()[0] == "heat"
        assert home.row()["sensor_health"] == "holding_last_reading"
        assert world.lost_at is not None
        expected_age = 15 if seconds >= 10 else 15 + seconds
        assert (dt_util.utcnow() - world.lost_at).total_seconds() == pytest.approx(expected_age, abs=1e-6)
        await drive(home, world, ("wait", 89 - expected_age))
        assert not world.parks[before:]
        await drive(home, world, ("wait", 2))
        await home.recompute()
        assert home.shows()[0] == "off"
        assert [p.allowed for p in world.parks[before:]] == [True]
    finally:
        await close_house(hass, home)


@pytest.mark.parametrize("cause", ["ceiling", "disabled", "sensor"])
@pytest.mark.parametrize("check", ["guard", "delivery"])
async def test_a_queued_park_loses_its_reason_before_issue(
    hass: HomeAssistant, freezer: Any, cause: str, check: str,
) -> None:
    room = {**LEAVE, "floor_high": 30.0} if cause == "ceiling" else LEAVE
    home = await house(hass, freezer, rooms=(room, {}), options={CONF_MODE_HYSTERESIS: 600})
    await home.left_on("heat")
    home.forget()
    head = home.heads[0]
    cid = head.entity_id
    enable = {"entity_id": home.eid("_primary_enable")}
    unit = {"unit_of_measurement": "°C"}
    if cause == "sensor":
        hass.states.async_set(SENSORS[0], "unavailable")
        await hass.async_block_till_done()
        freezer.tick(95)
    async with home.coord.deliveries._locks[cid]:
        if cause != "sensor":
            if cause == "ceiling":
                hass.states.async_set(SENSORS[0], "31", unit)
            await hass.services.async_call("switch", "turn_off", enable, blocking=True)
        await home.coord.async_refresh()
        queued = home.coord.deliveries.current(cid)
        assert queued.act == "off"
        assert home.coord.floor.tripped("primary") == (cause == "ceiling")
        assert verdict("off", home.coord._park_facts(cid), False).allowed
        if cause != "ceiling":
            head._attr_available = False
            head.async_write_ha_state()
            await asyncio.sleep(0)
        if cause != "sensor":
            await hass.services.async_call("switch", "turn_on", enable, blocking=True)
        hass.states.async_set(SENSORS[0], "18", unit)
        if check == "guard":
            assert not verdict("off", home.coord._park_facts(cid), False).allowed
        else:
            assert queued.superseded
    await hass.async_block_till_done()
    assert not [data for _, data in home.sent() if data.get("hvac_mode") in ("off", "fan_only")]
    assert _refused(home)["refused"] == 0


@pytest.mark.parametrize("accept", [True, False])
@pytest.mark.parametrize("missing", ["removed", "unavailable", "heat"])
async def test_missing_head_capabilities_do_not_end_leave_alone(
    hass: HomeAssistant, freezer: Any, accept: bool, missing: str,
) -> None:
    home = await house(hass, freezer, options={CONF_ACCEPT_HEAD_CHANGES: accept})
    await home.left_on("heat")
    home.forget()
    head = home.heads[0]
    if missing == "removed":
        hass.states.async_remove(head.entity_id)
    else:
        hass.states.async_set(head.entity_id, missing, {})
    hass.states.async_set(SENSORS[0], "unknown")
    await pass_time(hass, freezer, 13)
    await home.recompute()
    assert home.row()["sensor_health"] == "holding_last_reading"
    assert home.row()["left_alone"] == "heat"
    hass.states.async_set(SENSORS[0], "21", {"unit_of_measurement": "°C"})
    head.async_write_ha_state()
    await pass_time(hass, freezer, 30)
    await home.recompute()
    assert home.shows()[0] == "heat"
    assert home.row()["left_alone"] == "heat"
    assert not [data for _, data in home.sent() if data.get("hvac_mode") in ("off", "fan_only")]
    assert _refused(home)["refused"] == 0


async def test_oracle_keeps_the_start_time_when_heat_returns_during_recovery(
    hass: HomeAssistant, freezer: Any,
) -> None:
    home, world = await open_house(hass, freezer)
    try:
        for step in [("node", "down"), ("wait", 95), ("start", "reload"), ("temp", 21), ("node", "up")]:
            await drive(home, world, step)
        assert world.lost_at is None
        freezer.tick(1)
        world.lose("unknown")
        assert world.lost_at is not None
        assert (dt_util.utcnow() - world.lost_at).total_seconds() == pytest.approx(1, abs=1e-6)
    finally:
        await close_house(hass, home)


@pytest.mark.parametrize("start", ["reload", "restart"])
@pytest.mark.parametrize("recovery", [1, 9, 10])
async def test_reload_while_waiting_for_heat_keeps_the_first_start_deadline(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, start: str, recovery: int,
) -> None:
    steps = [
        ("node", "down"), ("wait", 95), ("start", start), ("temp", 21), ("wait", 1),
        ("start", "reload"), ("node", "up"), ("wait", recovery - 1), ("sensor", "lost"), ("wait", 13),
    ]
    home, world = await run_steps(hass, freezer, caplog, steps)
    try:
        assert home.shows()[0] == "heat"
        assert home.row()["sensor_health"] == "holding_last_reading"
        assert world.lost_at is not None
        age = (dt_util.utcnow() - world.lost_at).total_seconds()
        assert age == pytest.approx(13 + SETTLE + (recovery if recovery < 10 else 0), abs=1e-6)
        before = len(world.parks)
        await home.later(89 - age)
        await home.recompute()
        assert home.shows()[0] == "heat"
        await home.later(1)
        await home.recompute()
        assert home.shows()[0] == "off"
        assert [p.allowed for p in world.parks[before:]] == [True]
    finally:
        await close_house(hass, home)


@pytest.mark.parametrize(("outage", "refresh", "running"), [
    (None, False, True), ("unavailable", False, True), ("unknown", True, True),
    ("unavailable", False, False), ("unknown", True, False),
])
async def test_queued_overrun_rechecks_the_run_after_reconnect(
    hass: HomeAssistant, freezer: Any, outage: str | None, refresh: bool, running: bool,
) -> None:
    home = await house(hass, freezer, rooms=({**LEAVE, ZONE_DRIFT_WARMER_BY: 2.0}, {}))
    await home.left_on("heat")
    head = home.heads[0]
    head.run(True)
    await home.later(16)
    await home.room(0, TARGET + 1.0)
    home.forget()
    cid = head.entity_id
    async with home.coord.deliveries._locks[cid]:
        freezer.tick(LEAVE_ALONE_OVERRUN_SECONDS + 1)
        await home.coord.async_refresh()
        assert home.row()["leave_alone_reason"] == "overrun"
        assert home.coord.deliveries.current(cid).act == "off"
        if outage:
            hass.states.async_set(cid, outage)
            await asyncio.sleep(0)
            if refresh:
                await home.coord.async_refresh()
            head.run(running)
            await asyncio.sleep(0)
    await hass.async_block_till_done()
    await home.later(30)
    await home.recompute()
    assert [data["hvac_mode"] for _, data in home.sent() if "hvac_mode" in data] == (["off"] if running else [])
    assert home.shows()[0] == ("off" if running else "heat")
    if running:
        assert _refused(home)["refused"] == 0
    else:
        assert home.row()["left_alone"] == "heat"


# A turn-on made while Home Assistant starts is judged at the first end of its adopt hold after
# startup quiet, and the room it enables is left on by the compute that asks for.
_JUDGED = OUTLAST + SETTLE


@pytest.mark.parametrize("start", ["restart", "reload"])
@pytest.mark.parametrize(("gap", "with_context"), [(0, False), (6, True), (0, True), (6, False)])
@pytest.mark.parametrize(("before", "then"), [(4, 0), (0, 0), (30, 0), (4, 50)])
async def test_an_off_a_disable_and_a_turn_on_during_startup_quiet_leave_the_head_on(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
    start: str, gap: int, with_context: bool, before: int, then: int,
) -> None:
    """Review 13, finding 1 (decision A-judge): inside startup quiet a person turns the head off
    at the remote, turns the room off in Home Assistant and turns the head on again (``then``
    seconds later: inside the quiet, or after it). Nothing is adopted during the quiet, so the
    off at the remote is never taken; the turn-on is still the person's. It enables the room
    once the quiet is over, and the head stays on. A reload has no quiet: the control."""
    steps = [("start", start), ("wait", before), ("head", "off"), ("wait", gap), ("enable", False, with_context),
             ("wait", then), ("head", "heat"), ("wait", _JUDGED)]
    home, world = await run_steps(hass, freezer, caplog, [step for step in steps if step != ("wait", 0)])
    try:
        assert world.parks == []
        assert home.shows()[0] == "heat"
        assert hass.states.get(home.eid("_primary_enable")).state == "on"
        assert home.row()["left_alone"] == "heat"
    finally:
        await close_house(hass, home)


@pytest.mark.parametrize("start", ["restart", "reload"])
@pytest.mark.parametrize("with_context", [True, False], ids=["person", "bare"])
@pytest.mark.parametrize(("after", "then"), [(0, 0), (4, 4), (2, 20), (30, 20)])
async def test_an_off_a_start_cuts_short_then_a_disable_and_a_turn_on_leave_the_head_on(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
    start: str, with_context: bool, after: int, then: int,
) -> None:
    """The same gap by another road: a person presses off at the head and the entry starts again
    1 s later, inside that off's adopt hold, so the off is never taken. The person turns the
    room off (the head is off already, so MXZ sends it nothing) and then turns the head on:
    their turn-on enables the room and the head stays on."""
    steps = [("head", "off"), ("wait", 1), ("start", start), ("wait", after), ("enable", False, with_context),
             ("wait", then), ("head", "heat"), ("wait", _JUDGED)]
    home, world = await run_steps(hass, freezer, caplog, [step for step in steps if step != ("wait", 0)])
    try:
        assert world.parks == []
        assert home.shows()[0] == "heat"
        assert hass.states.get(home.eid("_primary_enable")).state == "on"
        assert home.row()["left_alone"] == "heat"
    finally:
        await close_house(hass, home)


@pytest.mark.parametrize("start", ["reload", "restart"])
@pytest.mark.parametrize("sensor", ["node", "reading"])
@pytest.mark.parametrize("up_after", [30, 0])
@pytest.mark.parametrize("order", ["disable_first", "start_first"])
async def test_enabling_a_room_whose_head_is_offline_after_a_start_sends_no_off(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
    start: str, sensor: str, up_after: int, order: str,
) -> None:
    """Review 13, finding 2: the head goes offline, a person turns the room off, the entry
    starts again and the person turns the room back on while the head is still offline. The
    head was last seen running and nothing parked it, so enabling the room sends it no off,
    while it is offline or when it reconnects in heat, and the guard has nothing to refuse."""
    middle = [("enable", False, True), ("wait", 4), ("start", start)]
    steps = [("node", "down"), ("wait", 4), *(middle if order == "disable_first" else middle[::-1]), ("wait", 13)]
    if sensor == "reading":
        steps.insert(1, ("sensor", "back"))
    steps += [("enable", True, True)] + ([("wait", up_after)] if up_after else []) + [("node", "up"), ("wait", 30)]
    home, world = await run_steps(hass, freezer, caplog, steps)
    try:
        # The person's disable may park the head; nothing parks it once the room is on again.
        assert [park for park in world.parks if not park.person_off] == []
        assert home.coord.never_off.refused == 0
        assert home.shows()[0] == "heat"
        assert home.row()["enabled"]
        assert home.row()["left_alone"] == "heat"
    finally:
        await close_house(hass, home)


# Review 14: a reading change starts the refresh cooldown, and the head's node goes down and
# comes back inside it, so no compute runs while the head is offline. ``_SEEN`` outages last
# past the cooldown: the controls, where a compute does see the head offline.
_UNSEEN = [(4, 4), (1, 1), (0, 2), (4, 5)]
_SEEN = [(4, 8), (4, 26)]
assert all(sum(waits) < REFRESH_COOLDOWN for waits in _UNSEEN)
assert all(sum(waits) > REFRESH_COOLDOWN for waits in _SEEN)


def _short_outage(before: int, after: int, *, press: str | None = "heat") -> list[tuple[Any, ...]]:
    """A reading change, then the node down for ``before`` + ``after`` seconds with the room's
    reading back at once (only the head stays offline) and a press at the offline head
    between the two waits."""
    pressed = [] if press is None else [("head", press)]
    steps = [("temp", TARGET - 0.5), ("node", "down"), ("sensor", "back"), ("wait", before), *pressed,
             ("wait", after), ("node", "up"), ("wait", OUTLAST)]
    return [step for step in steps if step != ("wait", 0)]


# How the room comes to be on, at its target, with its head parked and waiting for its next run:
# a person turned it off and on again, or its reading was lost past the hold and came back.
_PARKED_AT_TARGET = {
    "enabled_again": [("enable", False, True), ("wait", 30), ("enable", True, True), ("wait", 30)],
    "reading_back": [("sensor", "lost"), ("wait", 120), ("sensor", "back")],
}


@pytest.mark.parametrize("parked", list(_PARKED_AT_TARGET))
@pytest.mark.parametrize(("before", "after"), [*_UNSEEN, *_SEEN])
async def test_a_head_back_in_heat_is_left_on_whether_or_not_a_compute_saw_it_offline(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, parked: str, before: int, after: int,
) -> None:
    """Review 14, finding 1: the room is on and at its target with its head parked, the head
    goes offline, someone turns it on there and it comes back in heat. MXZ reads the returning
    head before it repeats an idle park, so the head stays on and the guard has nothing to
    refuse, however short the outage was."""
    home, world = await run_steps(hass, freezer, caplog, [*_PARKED_AT_TARGET[parked], *_short_outage(before, after)])
    try:
        # The person's disable and the reading lost past the hold may park the head; nothing
        # parks it once it is back in heat.
        back = dt_util.utcnow() - timedelta(seconds=OUTLAST + SETTLE)
        assert [park for park in world.parks if park.at >= back] == []
        assert home.coord.never_off.refused == 0
        assert home.shows()[0] == "heat"
        row = home.row()
        assert row["enabled"]
        assert (row["left_alone"], row["leave_alone_status"]) == ("heat", "left_alone")
        assert home.coord.deliveries.attributes(home.heads[0].entity_id)["command_status"] != "refused"
    finally:
        await close_house(hass, home)


@pytest.mark.parametrize(("before", "after"), [*_UNSEEN, *_SEEN])
@pytest.mark.parametrize("press", [None, "off"])
async def test_a_head_back_off_stays_parked_whether_or_not_a_compute_saw_it_offline(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, before: int, after: int, press: str | None,
) -> None:
    """The other answer of the same first report: the parked head comes back off, so the room
    goes on waiting for its next run and nothing is refused."""
    steps = [*_PARKED_AT_TARGET["enabled_again"], *_short_outage(before, after, press=press)]
    home, _ = await run_steps(hass, freezer, caplog, steps)
    try:
        assert home.coord.never_off.refused == 0
        assert home.shows()[0] == "off"
        row = home.row()
        assert row["enabled"]
        assert (row["left_alone"], row["leave_alone_status"], row["leave_alone_reason"]) == (
            None, "parked", "waiting_for_run",
        )
    finally:
        await close_house(hass, home)


@pytest.mark.parametrize(("before", "after"), [*_UNSEEN, *_SEEN])
async def test_a_disabled_rooms_head_back_in_heat_is_parked_again_however_short_the_outage(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, before: int, after: int,
) -> None:
    """Decision D on the same outages: a person turned the room off, and a head that comes back
    in heat with no turn-on MXZ saw is parked again. Reading the returning head afresh takes
    back no deliberate off."""
    steps = [("enable", False, True), ("wait", 30), *_short_outage(before, after)]
    home, world = await run_steps(hass, freezer, caplog, steps)
    try:
        back = dt_util.utcnow() - timedelta(seconds=OUTLAST + SETTLE)
        again = [park for park in world.parks if park.at >= back]
        assert again and all(park.person_off and park.mode == "off" for park in again)
        assert home.coord.never_off.refused == 0
        assert home.shows()[0] == "off"
        assert not home.row()["enabled"]
    finally:
        await close_house(hass, home)


@pytest.mark.parametrize(("before", "after"), [(2, 2), (2, 5), (2, 10), (2, 28)])
async def test_a_head_back_in_heat_is_left_on_when_the_compute_that_saw_it_offline_could_not_leave_it(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, before: int, after: int,
) -> None:
    """The same rule where a compute did run during the outage, but under eco, which parks
    every head and leaves the first report nothing to decide. Eco is turned off and the head
    comes back in heat ``after`` seconds later: inside one refresh cooldown, so the next
    compute is the first to find the room one it may leave, or past it. Either way that
    compute reads the returning head before it parks anything."""
    home, world = await open_house(hass, freezer)
    try:
        with caplog.at_level(logging.WARNING):
            for step in _PARKED_AT_TARGET["enabled_again"]:
                await drive(home, world, step)
            await home.switch("_eco_idle", True)
            for step in [("wait", 30), ("node", "down"), ("sensor", "back"), ("wait", before)]:
                await drive(home, world, step)
            assert home.row()["leave_alone_reason"] == "eco"
            await home.switch("_eco_idle", False)
            seen = len(world.parks)
            for step in [("head", "heat"), ("wait", after), ("node", "up"), ("wait", OUTLAST + SETTLE)]:
                await drive(home, world, step)
        assert world.parks[seen:] == []
        assert refusals(caplog) == []
        assert home.coord.never_off.refused == 0
        assert home.shows()[0] == "heat"
        row = home.row()
        assert (row["left_alone"], row["leave_alone_status"]) == ("heat", "left_alone")
    finally:
        await close_house(hass, home)


# A change in room 2 can turn the shared mode while room 1 is at target.
_TO_COOL = [("temp2", 24.0), ("wait", 300)]
_TO_HEAT = [("temp2", 18.0), ("wait", 13)]
_PARKED_IN_HEAT = [("enable", False, True), ("wait", 30), ("enable", True, True), ("wait", 30)]


@pytest.mark.parametrize(("mode", "steps"), [
    *[("heat", [*_TO_COOL, ("head", "heat"), ("wait", delay), *_TO_HEAT]) for delay in (300, 30, 3)],
    ("cool", [*_PARKED_IN_HEAT, ("head", "cool"), ("wait", 60), ("temp2", 24.0), ("wait", 13)]),
])
async def test_a_switch_to_the_mode_already_on_at_the_head_leaves_it_on(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, mode: str, steps: list[tuple[Any, ...]],
) -> None:
    """The first compute after the press chooses the head's mode. Only the initial park is due."""
    home, world = await run_steps(hass, freezer, caplog, steps)
    try:
        assert [(p.mode, p.shows) for p in world.parks] == [("off", "heat")]
        assert home.coord.never_off.refused == 0
        assert home.shows()[0] == world.shared_mode() == mode
        row = home.row()
        assert (row["left_alone"], row["leave_alone_status"], row["leave_alone_reason"]) == (mode, "left_alone", None)
        assert home.coord.deliveries.attributes(world.head)["command_status"] != "refused"
    finally:
        await close_house(hass, home)


async def test_a_turn_on_judged_in_the_other_mode_is_still_taken_by_the_switch_that_follows(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """A heat press while the house cools, made during startup quiet, is judged when quiet is
    over: the house still cools, so the turn-on is not adopted and the guard would let a park
    of the head out. The next compute, held back by the refresh cooldown, switches the house to
    heat. That switch takes the head as any parked head a person turned on (round 15): only a
    turn-on made during eco/away, a standby hold or a pause, or before the heads left the plan,
    is one a switch does not take (review 17)."""
    home, world = await run_steps(hass, freezer, caplog, [
        *_TO_COOL, ("start", "restart"), ("wait", 26), ("head", "heat"), ("wait", 7), ("temp", 21.5),
        ("wait", 6), *_TO_HEAT,
    ])
    try:
        assert [(p.mode, p.shows) for p in world.parks] == [("off", "heat")]
        assert home.coord.never_off.refused == 0
        assert home.shows()[0] == world.shared_mode() == "heat"
        row = home.row()
        assert (row["left_alone"], row["leave_alone_status"], row["leave_alone_reason"]) == ("heat", "left_alone", None)
    finally:
        await close_house(hass, home)


@pytest.mark.parametrize(("eco_after", "eco_for", "parked"), [(1, 8, True), (1, 3, True), (4, 3, False)])
async def test_a_turn_on_judged_during_eco_is_not_taken_by_the_switch_that_follows(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, eco_after: int, eco_for: int, parked: bool,
) -> None:
    """The same wait, for a cool press in a heating house 26 s after a restart. Its hold ends 31,
    36 and 41 s after the restart, and eco/away on at one of those ends declines the turn-on.
    Room 2 asks for cool and eco ends before the next compute, which decides the switch and
    parks the head. With eco on between two ends only, the switch takes the head."""
    home, world = await run_steps(hass, freezer, caplog, [
        ("enable", False, True), ("wait", 30), ("enable", True, True), ("wait", 30),
        ("start", "restart"), ("wait", 26), ("head", "cool"), ("wait", 7), ("temp", 21.5), ("wait", eco_after),
        ("eco", True), ("wait", eco_for), ("temp2", 24.0), ("eco", False), ("wait", 13),
    ])
    try:
        assert world.shared_mode() == "cool"
        assert home.coord.never_off.refused == 0
        assert [(p.mode, p.shows) for p in world.parks] == [
            ("off", "heat"), *([("fan_only", "cool")] if parked else []),
        ]
        assert home.shows()[0] == ("fan_only" if parked else "cool")
        row = home.row()
        assert (row["left_alone"], row["leave_alone_status"]) == ((None, "parked") if parked else ("cool", "left_alone"))
    finally:
        await close_house(hass, home)


async def test_a_drawn_turn_on_in_startup_quiet_keeps_its_dropout_hold_after_the_switch(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """The sequence the property drew once eco/away and a standby hold were in its events (it
    holds neither): the same turn-on, then the room's reading is lost as the house switches.
    The head the switch left on keeps its reading for the 90 s hold, as the first loss did."""
    home, world = await run_steps(hass, freezer, caplog, [
        ("temp2", 18.0), ("sensor", "lost"), ("wait", 90), ("start", "restart"), ("wait", 13),
        ("sensor", "back"), ("temp2", 24.0), ("wait", 13), ("head", "heat"), ("wait", 13), ("temp2", 18.0),
        ("sensor", "lost"), ("wait", 90), ("start", "restart"), ("wait", 13), ("sensor", "back"), ("wait", 45),
    ])
    try:
        assert [(p.mode, p.shows, p.lost_for) for p in world.parks] == [("off", "heat", 90.0)] * 2
        assert home.coord.never_off.refused == 0
    finally:
        await close_house(hass, home)


@pytest.mark.parametrize("steps", [
    pytest.param([("eco", True), ("wait", 13), ("head", "heat"), ("wait", 30), ("eco", False), ("head", "off"),
                  ("wait", 6), ("head", "heat"), ("wait", 45)], id="drawn"),
    pytest.param([("eco", True), ("wait", 3), ("eco", False), ("wait", 1), ("head", "heat"), ("wait", 45)],
                 id="shortest"),
    pytest.param([("standby", True), ("wait", 3), ("standby", False), ("wait", 1), ("head", "heat"), ("wait", 45)],
                 id="standby"),
    pytest.param([("eco", True), ("wait", 300), ("temp2", 21.1), ("wait", 4), ("eco", False), ("wait", 4),
                  ("head", "heat"), ("wait", 45)], id="in-a-cooldown-after-a-long-eco"),
])
async def test_a_turn_on_just_after_eco_or_a_standby_hold_ends_is_left_on(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, steps: list[tuple[Any, ...]],
) -> None:
    """Review 18, finding 1 (the first case is the sequence its 1,200-example random run drew).
    The exit is over when the person turns the head on, but the newest plan was made with it on:
    the compute its end asked for waits out the refresh cooldown. The turn-on is judged from the
    room as it is then, so the head is left on. Judged against that plan's row it was neither
    adopted nor declined, the next plan parked the head, and only the guard stopped the park."""
    home, world = await run_steps(hass, freezer, caplog, steps)
    try:
        assert home.coord.never_off.refused == 0
        assert all(park.exit or park.declined for park in world.parks)
        assert home.shows()[0] == "heat"
        row = home.row()
        assert (row["left_alone"], row["leave_alone_status"], row["leave_alone_reason"]) == ("heat", "left_alone", None)
    finally:
        await close_house(hass, home)


_PARKED_IN_HEAT = [("select", "cool"), ("wait", 13), ("select", "heat"), ("wait", 13)]


@pytest.mark.parametrize("gap", [0, 3, 20])
async def test_a_turn_on_with_no_usable_reading_is_read_by_the_plan_once_the_reading_is_back(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, gap: int,
) -> None:
    """The room's reading has been lost past its 90 s hold when a person turns the parked head
    on, and it is back before any update. The first update with a reading reads the head and
    leaves it on, as on the head review 18 read. Adopted at the report (bb7c366), the turn-on's
    adopt hold ended inside the 20 s gap and asked for an update, which parked the head for no
    reading."""
    home, world = await run_steps(hass, freezer, caplog, [
        *_PARKED_IN_HEAT, ("sensor", "lost"), ("wait", 120), ("head", "heat"), ("wait", gap), ("sensor", "back"),
        ("wait", 45),
    ])
    try:
        assert home.coord.never_off.refused == 0
        assert len(world.parks) == 1, "a park after the turn-on"
        assert home.shows()[0] == "heat"
        row = home.row()
        assert (row["left_alone"], row["leave_alone_status"], row["leave_alone_reason"]) == ("heat", "left_alone", None)
    finally:
        await close_house(hass, home)


async def test_a_turn_on_with_no_usable_reading_is_parked_by_an_update_that_finds_none(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """The control: room 2 reports while room 1 still has no reading, and that update parks the
    head for it (docs/FEATURES.md, "The usual parks also apply ... with a stale or invalid room
    sensor"). The park goes out."""
    home, world = await run_steps(hass, freezer, caplog, [
        *_PARKED_IN_HEAT, ("sensor", "lost"), ("wait", 120), ("head", "heat"), ("wait", 3), ("temp2", 21.1),
        ("wait", 45),
    ])
    try:
        assert home.coord.never_off.refused == 0
        assert [(park.mode, park.shows, park.lost_for is not None and park.lost_for >= 90) for park in world.parks[1:]] == [
            ("off", "heat", True),
        ]
        assert home.shows()[0] == "off"
        assert home.row()["leave_alone_reason"] == "no_reading"
    finally:
        await close_house(hass, home)


async def test_a_declined_turn_on_whose_head_then_drops_out_is_still_parked(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """A sequence the 1,200-example random run drew in fix round 18 (the head review 18 read
    refuses the same park). A person turns the head of a room their own off disabled back on
    during eco/away, which declines it, and the head's node drops out before the next update.
    The head has shown no other mode, so its park is the declined turn-on's and goes out."""
    home, world = await run_steps(hass, freezer, caplog, [
        ("head", "off"), ("wait", 6), ("start", "restart"), ("wait", 120), ("head", "heat"), ("eco", True),
        ("wait", 13), ("head", "heat"), ("wait", 0), ("eco", False), ("temp2", 21.0), ("node", "down"),
        ("wait", 300),
    ])
    try:
        assert home.coord.never_off.refused == 0
        first, *retried = [(p.mode, p.shows, p.last_visible, p.exit, p.declined) for p in world.parks]
        assert first == ("off", "heat", "heat", True, False)
        # The node is down, so the park is sent again while it is.
        assert retried
        assert set(retried) == {("off", "unavailable", "heat", False, True)}
    finally:
        await close_house(hass, home)


@pytest.mark.parametrize(("steps", "parks"), [
    # The house's first switch parks the head, and so does the turn-on the standby hold declines.
    pytest.param([("temp", 20.5), ("wait", 600), ("select", "cool"), ("wait", 1), ("select", "heat"), ("wait", 1),
                  ("standby", True), ("wait", 30), ("head", "heat"), ("wait", 95), ("standby", False),
                  ("select", "cool"), ("head", "heat"), ("select", "heat"), ("wait", 45)], 2, id="drawn"),
    pytest.param([("select", "cool"), ("wait", 13), ("select", "heat"), ("wait", 13), ("select", "cool"),
                  ("head", "heat"), ("select", "heat"), ("wait", 45)], 1, id="shortest"),
])
async def test_a_turn_on_while_the_select_shows_a_pick_that_is_undone_is_left_on(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, steps: list[tuple[Any, ...]],
    parks: int,
) -> None:
    """A person picks cool on the select and, before MXZ updates, turns the parked head on in
    heat and picks heat again (the first case is a sequence the 1,200-example random run drew in
    fix round 18). The heads were planned in heat throughout, so the turn-on is one in the
    house's mode and the head is left on. Compared with the select as it showed at the press,
    it was a head in the other mode that no switch then took: nothing judged it, the next plan
    parked it and only the guard stopped the park."""
    home, world = await run_steps(hass, freezer, caplog, steps)
    try:
        assert home.coord.never_off.refused == 0
        assert all(park.shows == "heat" and park.mode == "off" for park in world.parks)
        assert len(world.parks) == parks, "a park after the last turn-on"
        assert home.shows()[0] == "heat"
        row = home.row()
        assert (row["left_alone"], row["leave_alone_status"], row["leave_alone_reason"]) == ("heat", "left_alone", None)
    finally:
        await close_house(hass, home)


@pytest.mark.parametrize(("steps", "final"), [
    pytest.param([("select", "cool"), ("wait", 13), ("select", "heat"), ("wait", 13), ("select", "cool"),
                  ("head", "heat"), ("wait", 45)], "off", id="the-pick-stands"),
    pytest.param([("select", "cool"), ("wait", 13), ("select", "heat"), ("wait", 13), ("select", "cool"),
                  ("head", "heat"), ("wait", 6), ("select", "heat"), ("wait", 45)], "off",
                 id="the-pick-undone-after-the-house-switched"),
    pytest.param([("select", "cool"), ("wait", 13), ("select", "heat"), ("wait", 13), ("select", "cool"),
                  ("head", "cool"), ("select", "heat"), ("wait", 45)], "fan_only",
                 id="the-picked-mode-then-the-pick-undone"),
])
async def test_a_turn_on_while_the_select_shows_a_pick_parks_for_the_other_mode_as_before(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, steps: list[tuple[Any, ...]],
    final: str,
) -> None:
    """The controls of the test above, each as on the head review 18 read: a head on in the
    mode the house then leaves, or in a picked mode the house never switches to, is parked for
    the other mode (a head in cool at its coil-dry fan_only), and the guard lets that park out."""
    home, world = await run_steps(hass, freezer, caplog, steps)
    try:
        assert home.coord.never_off.refused == 0
        assert [(park.shows, park.allowed) for park in world.parks[1:]] == [(steps[5][1], True)]
        assert home.shows()[0] == final
        assert home.row()["left_alone"] is None
    finally:
        await close_house(hass, home)


# Review 19: a pick on the select between the end of a standby hold and the first plan after it.
# The hold's own plan parks the head, and the plan its end asks for waits out the refresh cooldown.
_HELD = [("standby", True), ("wait", 1), ("standby", False)]
# ``UNSEEN`` is a reading of room 2, still at its target, that starts the refresh cooldown: a
# hold that begins and ends inside it is seen by no compute.
# Room 2 turns the house to cool, a person turns room 1's head on in cool, and room 2 rests.
_LEFT_ON_IN_COOL = [("temp2", 24.0), ("wait", 13), ("head", "cool"), ("wait", 13), ("temp2", 21.0), ("wait", 13)]


@pytest.mark.parametrize(("steps", "mode"), [
    pytest.param([*_HELD, ("select", "cool"), ("head", "heat"), ("select", "heat"), ("wait", 45)], "heat",
                 id="shortest"),
    pytest.param([*_HELD, ("select", "cool"), ("head", "heat"), ("wait", 6), ("select", "heat"), ("wait", 45)],
                 "heat", id="the-pick-undone-6-s-after-the-press"),
    pytest.param([("standby", True), ("wait", 300), ("select", "cool"), ("wait", 1), ("standby", False),
                  ("head", "heat"), ("select", "heat"), ("wait", 45)], "heat", id="the-pick-made-in-a-300-s-hold"),
    pytest.param([("standby", True), ("wait", 300), ("temp2", 21.1), ("wait", 1), ("standby", False),
                  ("select", "cool"), ("head", "heat"), ("select", "heat"), ("wait", 45)], "heat",
                 id="a-room-2-reading-before-the-hold-ends"),
    pytest.param([("eco", True), ("wait", 13), ("eco", False), ("wait", 30), ("standby", True), ("wait", 1),
                  ("select", "cool"), ("wait", 1), ("standby", False), ("head", "heat"), ("select", "heat"),
                  ("wait", 45)], "heat", id="after-eco-the-pick-made-in-the-hold"),
    pytest.param([("eco", True), ("wait", 13), ("standby", True), ("wait", 1), ("eco", False), ("wait", 1),
                  ("standby", False), ("select", "cool"), ("head", "heat"), ("select", "heat"), ("wait", 45)],
                 "heat", id="eco-ends-inside-the-hold"),
    pytest.param([*_LEFT_ON_IN_COOL, *_HELD, ("select", "heat"), ("head", "cool"), ("select", "cool"), ("wait", 45)],
                 "cool", id="the-cool-house"),
    pytest.param([*_HELD, ("head", "cool"), ("select", "cool"), ("wait", 45)], "cool",
                 id="the-other-mode-pressed-then-picked"),
    # Not refused before: the hold's own plan waited out a cooldown, ran with cool still picked
    # and parked the head for the other mode, where the same press and picks with no hold
    # leave it on (the turn-on is held for its 5 s, and the pick is undone by the next plan).
    pytest.param([*_PARKED_IN_HEAT, *_HELD, ("select", "cool"), ("head", "heat"), ("wait", 6), ("select", "heat"),
                  ("wait", 45)], "heat", id="a-head-parked-before-the-hold-the-pick-undone-6-s-after-the-press"),
    pytest.param([*_PARKED_IN_HEAT, UNSEEN, ("wait", 1), ("select", "cool"), ("head", "heat"), ("wait", 6),
                  ("select", "heat"), ("wait", 45)], "heat", id="the-same-press-and-picks-with-no-hold"),
])
async def test_a_turn_on_just_after_a_standby_hold_is_read_against_the_mode_the_hold_ended_in(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, steps: list[tuple[Any, ...]], mode: str,
) -> None:
    """Review 19, finding 1 (its sequences, the cool house, and a pick that stands). A standby
    hold has just ended and the plan its end asked for waits out the refresh cooldown. In that
    stretch a person picks the other mode on the select, turns the parked head on and picks the
    first mode again; or turns the head on in the other mode and then picks that mode. The heads
    are back in the plan from the hold's end, in the mode the select showed then, so each pick
    after it is a pick like any other: undone before a compute it changes nothing, and one that
    stands is a switch that takes a head already in its mode. The head is left on.

    While no plan had been applied since the hold began, the turn-on was compared with the
    select as it showed at the press and the plan with the select as it showed at the compute:
    the first read a head in the other mode, the second saw no switch, nothing judged the
    turn-on, and only the guard stopped the park."""
    home, world = await run_steps(hass, freezer, caplog, steps)
    try:
        assert home.coord.never_off.refused == 0
        assert all(park.exit or park.shared != park.shows for park in world.parks)
        assert home.shows()[0] == world.shared_mode() == mode
        row = home.row()
        assert (row["left_alone"], row["leave_alone_status"], row["leave_alone_reason"]) == (mode, "left_alone", None)
    finally:
        await close_house(hass, home)


@pytest.mark.parametrize(("steps", "mode"), [
    pytest.param([UNSEEN, *_HELD, ("head", "cool"), ("select", "cool"), ("wait", 45)], "cool",
                 id="the-other-mode-pressed-then-picked"),
    pytest.param([UNSEEN, *_HELD, ("select", "cool"), ("head", "cool"), ("wait", 45)], "cool",
                 id="the-other-mode-picked-then-pressed"),
    pytest.param([UNSEEN, ("standby", True), ("select", "cool"), ("head", "off"), ("wait", 1), ("standby", False),
                  ("head", "heat"), ("select", "heat"), ("wait", 45)], "heat",
                 id="picked-and-turned-off-in-the-hold"),
    pytest.param([UNSEEN, ("standby", True), ("select", "cool"), ("wait", 1), ("standby", False), ("head", "off"),
                  ("head", "heat"), ("select", "heat"), ("wait", 45)], "heat",
                 id="picked-in-the-hold-turned-off-and-on-after-it"),
    pytest.param([UNSEEN, ("wait", 4), ("standby", True), ("select", "cool"), ("head", "off"), ("wait", 1),
                  ("standby", False), ("select", "cool"), ("head", "heat"), ("select", "heat"), ("wait", 45)], "heat",
                 id="4-s-into-the-cooldown"),
])
async def test_a_turn_on_after_a_standby_hold_no_compute_saw_is_taken_by_a_switch_as_a_parked_head_is(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, steps: list[tuple[Any, ...]], mode: str,
) -> None:
    """The hold begins and ends inside one refresh cooldown, so no plan was made during it and
    none parked the room. The hold took the room out of the left-alone memory all the same, so
    its head is a parked one from then: a person who turns it on in the mode a pick then
    switches to, or switches back to, is left on, as after a hold a compute saw (the test
    above). Read only from the last plan's reasons, the room was neither left alone nor parked,
    no switch could take its head, the plan parked it and only the guard stopped the park."""
    home, world = await run_steps(hass, freezer, caplog, steps)
    try:
        assert home.coord.never_off.refused == 0
        assert world.parks == []
        assert home.shows()[0] == world.shared_mode() == mode
        row = home.row()
        assert (row["left_alone"], row["leave_alone_status"], row["leave_alone_reason"]) == (mode, "left_alone", None)
    finally:
        await close_house(hass, home)


@pytest.mark.parametrize(("steps", "parks"), [
    pytest.param([UNSEEN, *_HELD, ("wait", 45)], [("off", "heat")], id="no-press"),
    pytest.param([UNSEEN, *_HELD, ("select", "cool"), ("wait", 45)], [("off", "heat")], id="a-pick-and-no-press"),
    pytest.param([UNSEEN, *_HELD, ("select", "cool"), ("select", "heat"), ("wait", 45)], [("off", "heat")],
                 id="a-pick-undone-and-no-press"),
])
async def test_a_head_on_through_a_standby_hold_no_compute_saw_is_still_parked(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, steps: list[tuple[Any, ...]],
    parks: list[tuple[str, str]],
) -> None:
    """The controls: the head was on when the hold began and nobody touched it, so the hold's
    park is still owed and goes out, with or without a pick (docs/FEATURES.md, "What still
    parks it")."""
    home, world = await run_steps(hass, freezer, caplog, steps)
    try:
        assert home.coord.never_off.refused == 0
        assert [(park.mode, park.shows) for park in world.parks] == parks
        assert home.shows()[0] == "off"
        assert home.row()["leave_alone_status"] == "parked"
    finally:
        await close_house(hass, home)


@pytest.mark.parametrize(("steps", "final", "left"), [
    pytest.param([*_HELD, ("head", "heat"), ("wait", 45)], "heat", "heat", id="no-pick"),
    pytest.param([*_HELD, ("select", "cool"), ("select", "heat"), ("head", "heat"), ("wait", 45)], "heat", "heat",
                 id="the-pick-undone-before-the-press"),
    pytest.param([*_HELD, ("select", "cool"), ("head", "heat"), ("wait", 45)], "off", None,
                 id="the-pick-stands-and-parks-a-heat-head"),
    pytest.param([*_HELD, ("select", "cool"), ("head", "cool"), ("wait", 45)], "cool", "cool",
                 id="the-pick-stands-and-takes-a-cool-head"),
    pytest.param([*_HELD, ("select", "cool"), ("head", "cool"), ("select", "heat"), ("wait", 45)], "fan_only", None,
                 id="the-picked-mode-pressed-then-the-pick-undone"),
    pytest.param([("standby", True), ("wait", 300), ("select", "cool"), ("wait", 1), ("standby", False),
                  ("head", "heat"), ("wait", 45)], "off", None, id="a-pick-in-the-hold-stands-and-parks-a-heat-head"),
    pytest.param([("standby", True), ("wait", 300), ("select", "cool"), ("wait", 1), ("standby", False),
                  ("head", "cool"), ("wait", 45)], "cool", "cool", id="a-pick-in-the-hold-stands-and-keeps-a-cool-head"),
    pytest.param([("standby", True), ("wait", 300), ("standby", False), ("select", "cool"), ("head", "heat"),
                  ("select", "heat"), ("wait", 45)], "heat", "heat", id="the-hold-ends-outside-a-cooldown"),
])
async def test_a_turn_on_just_after_a_standby_hold_follows_a_pick_as_with_no_hold(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, steps: list[tuple[Any, ...]], final: str,
    left: str | None,
) -> None:
    """The controls of the test above, each as on the head review 19 read: with no pick, or one
    undone before the press, the head is left on; a head on in the mode the house then leaves,
    or in a picked mode the house never switches to, is parked for the other mode (a head in
    cool at its coil-dry fan_only); a head on in the mode a standing pick switches to stays on.
    Nothing is refused."""
    home, world = await run_steps(hass, freezer, caplog, steps)
    try:
        assert home.coord.never_off.refused == 0
        assert home.shows()[0] == final
        assert (final == world.shared_mode()) == (left is not None)
        row = home.row()
        assert row["left_alone"] == left
        assert row["leave_alone_status"] == ("parked" if left is None else "left_alone")
    finally:
        await close_house(hass, home)


@pytest.mark.parametrize(("steps", "parks", "final"), [
    pytest.param([*_TO_COOL, ("head", "heat"), ("wait", 30), ("temp", 21.5), ("wait", 30), *_TO_HEAT],
                 2, "off", id="reading-before-switch"),
    pytest.param([*_TO_COOL, *_TO_HEAT, ("wait", 30), ("head", "heat"), ("wait", 13)],
                 1, "heat", id="press-after-switch"),
    pytest.param([*_TO_COOL, *_TO_HEAT], 1, "off", id="no-press"),
    pytest.param([("temp2", 24.0), ("wait", 13), *_TO_HEAT], 1, "off", id="left-on-through-both-switches"),
])
async def test_only_a_head_still_in_the_other_mode_parks_at_a_switch(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
    steps: list[tuple[Any, ...]], parks: int, final: str,
) -> None:
    home, world = await run_steps(hass, freezer, caplog, steps)
    try:
        assert [(p.mode, p.shows, p.shared) for p in world.parks] == [("off", "heat", "cool")] * parks
        assert home.coord.never_off.refused == 0
        assert world.shared_mode() == "heat"
        assert home.shows()[0] == final
        assert home.row()["leave_alone_status"] == ("parked" if final == "off" else "left_alone")
    finally:
        await close_house(hass, home)


@pytest.mark.parametrize("mode", ["heat", "cool"])
@pytest.mark.parametrize("park", ["off", "fan_only"])
def test_the_oracle_checks_the_shared_mode_when_the_park_goes_out(mode: str, park: str) -> None:
    attempt = Park(dt_util.utcnow(), "set_hvac_mode", park, mode, False, None, shared=mode)
    assert not attempt.allowed
    assert not dataclasses.replace(attempt, shows="unavailable", last_visible=mode).allowed
    assert dataclasses.replace(attempt, shared="heat" if mode == "cool" else "cool").allowed


async def test_a_missed_other_mode_park_is_no_longer_due_when_the_house_switches_back(
    hass: HomeAssistant, freezer: Any,
) -> None:
    head = DropsAnOff("a")
    home = await house(hass, freezer, heads=[head, LeftOnHead("b")])
    await home.left_on("heat")
    head.drops = 10
    await home.room(1, 24.0)
    assert head.drops < 10
    assert home.shows()[0] == "heat"
    assert home.coord.data.state == "cool"
    head.drops = 0
    home.forget()
    await home.room(1, 18.0)
    assert home.coord.data.state == "heat"
    assert home.coord.never_off.refused == 0
    assert home.shows()[0] == home.row()["left_alone"] == "heat"
    assert all(data.get("hvac_mode") not in ("off", "fan_only") for _, data in home.sent())


@pytest.mark.parametrize(("delay", "final"), [(3, "cool"), (60, "off")])
async def test_a_cool_press_on_a_head_left_in_heat_must_still_be_showing_at_the_switch(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, delay: int, final: str,
) -> None:
    home, world = await run_steps(hass, freezer, caplog, [
        ("head", "cool"), ("wait", delay), ("temp2", 24.0), ("wait", 13),
    ])
    try:
        assert world.shared_mode() == "cool"
        assert home.coord.never_off.refused == 0
        assert home.shows()[0] == final
        assert home.row()["left_alone"] == ("cool" if final == "cool" else None)
        assert world.return_to is None
        assert len(world.turned_on_at) == (0 if final == "cool" else 1)
        assert [(p.mode, p.shows) for p in world.parks] == ([] if final == "cool" else [("off", "heat")])
    finally:
        await close_house(hass, home)


async def test_a_head_already_left_on_can_follow_the_switch_without_adopting_a_turn_on(
    hass: HomeAssistant, freezer: Any,
) -> None:
    home = await house(hass, freezer, options={CONF_ACCEPT_HEAD_CHANGES: False})
    await home.left_on("heat")
    home.forget()
    home.heads[0].person(mode=HVACMode.COOL)
    await home.room(1, 24.0)
    assert home.coord.data.state == "cool"
    assert home.coord.never_off.refused == 0
    assert home.row()["left_alone"] == home.shows()[0] == "cool"
    assert all(data.get("hvac_mode") not in ("off", "fan_only") for _, data in home.sent())


async def test_the_oracle_counts_returns_from_cool_while_the_house_stays_in_heat(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    # Unlike off, a change to cool does not disable the room after five seconds.
    home, world = await run_steps(hass, freezer, caplog, [
        ("head", "cool"), ("wait", 60), ("head", "heat"), ("wait", 30),
    ] * 3)
    try:
        assert home.coord.heads.leave_alone_attributes(world.head)["leave_alone"]["mode_changes"] == 3
        assert len(world.turned_on_at) == 3
        assert home.row()["leave_alone_reason"] == "mode_changes"
        assert [(p.mode, p.stopped, p.allowed) for p in world.parks] == [("off", True, True)]
    finally:
        await close_house(hass, home)


_THROUGH_COOL_AND_OFF = [("head", "cool"), ("head", "off"), ("head", "heat")]


async def test_the_oracle_counts_a_return_through_cool_and_off_inside_the_off_hold(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """Found by a 1,200-example random run in fix round 16. The head leaves heat for cool, is
    turned off and is back in heat inside the five-second off hold: it left its mode and returned
    to it while MXZ kept leaving it on, which the per-head check counts (docs/FEATURES.md). With
    an off and on before it and one after, that is the third return in an hour, so the option
    stops for the head and its park is the documented one. The oracle dropped the departure at
    the off, counted two, and called that park a violation."""
    home, world = await run_steps(hass, freezer, caplog, [
        ("head", "off"), ("head", "heat"), *_THROUGH_COOL_AND_OFF, ("wait", 1),
        ("head", "off"), ("head", "heat"), ("wait", 4), ("wait", 45),
    ])
    try:
        assert home.coord.heads.leave_alone_attributes(world.head)["leave_alone"]["mode_changes"] == 3
        assert len(world.turned_on_at) == 3
        assert home.row()["leave_alone_reason"] == "mode_changes"
        assert [(p.mode, p.shows, p.stopped, p.allowed) for p in world.parks] == [("off", "heat", True, True)]
    finally:
        await close_house(hass, home)


@pytest.mark.parametrize(("steps", "returns"), [
    pytest.param([("head", "off"), ("head", "heat"), *_THROUGH_COOL_AND_OFF, ("wait", 5)], 2, id="one-short-of-the-stop"),
    pytest.param(_THROUGH_COOL_AND_OFF * 2, 2, id="twice-through-cool-and-off"),
    pytest.param([("head", "cool"), ("head", "off"), ("wait", 6), ("head", "heat"), ("wait", 13)] * 3, 0,
                 id="the-off-adopted-first"),
])
async def test_a_return_through_cool_and_off_is_counted_once_and_not_after_an_adopted_off(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, steps: list[tuple[Any, ...]], returns: int,
) -> None:
    """The controls: under three returns nothing is parked, and an off that outlasts the
    five-second hold is adopted, so the turn-on after it starts a new run and is no return. The
    oracle's count is the integration's own in each case."""
    home, world = await run_steps(hass, freezer, caplog, [*steps, ("wait", 45)])
    try:
        assert home.coord.heads.leave_alone_attributes(world.head)["leave_alone"]["mode_changes"] == returns
        assert len(world.turned_on_at) == returns
        assert not world.stopped
        assert world.parks == []
        assert home.row()["left_alone"] == home.shows()[0] == "heat"
    finally:
        await close_house(hass, home)


_PICK_THEN_PRESS = [("temp2", 18.0), ("select", "cool"), ("head", "cool"), ("wait", 600)]


@pytest.mark.parametrize("steps", [
    pytest.param([("head", "cool"), *_PICK_THEN_PRESS, *_PICK_THEN_PRESS, ("temp2", 18.0), ("select", "cool")], id="drawn"),
    pytest.param([*_PICK_THEN_PRESS, *_PICK_THEN_PRESS, *_PICK_THEN_PRESS], id="three-picks-each-with-a-press"),
    pytest.param([("temp2", 18.0), *[("head", "cool"), ("select", "cool"), ("wait", 600)] * 3], id="press-then-pick"),
])
async def test_the_oracle_counts_a_return_across_a_pick_the_next_compute_overrides(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, steps: list[tuple[Any, ...]],
) -> None:
    """Found by a 1,200-example random run in review 18 (the first case is the drawn sequence).
    Room 2 calls for heat, so a pick of cool on the Shared mode select lasts only until the next
    compute, which decides heat again. The plan left the head on in heat throughout: a cool
    press at the head around such a pick is the head leaving its mode, and MXZ puts it back in
    heat, which the per-head check counts (docs/FEATURES.md). Three in an hour stop the option
    for the head, and its park is the documented one. The oracle read the select as it stood at
    the press, took the pick for a switch of the house, counted two returns, and called that
    park a violation."""
    home, world = await run_steps(hass, freezer, caplog, [*steps, ("wait", 45)])
    try:
        assert world.shared_mode() == "heat"
        assert home.coord.heads.leave_alone_attributes(world.head)["leave_alone"]["mode_changes"] == 3
        assert len(world.turned_on_at) == 3
        assert home.row()["leave_alone_reason"] == "mode_changes"
        assert [(p.mode, p.shows, p.stopped, p.allowed) for p in world.parks] == [("off", "heat", True, True)]
    finally:
        await close_house(hass, home)


@pytest.mark.parametrize(("steps", "returns", "final"), [
    pytest.param([("head", "cool"), ("select", "cool"), ("wait", 13)], 0, "cool",
                 id="a-pick-that-stands-ends-the-departure"),
    pytest.param([("head", "cool"), ("select", "cool"), ("wait", 13), ("head", "heat"), ("temp2", 21.1), ("wait", 13)],
                 1, "cool", id="leaving-the-picked-mode-is-a-new-departure"),
    pytest.param([("select", "cool"), ("head", "cool"), ("wait", 13), ("select", "heat"), ("wait", 13)], 0, "fan_only",
                 id="a-press-the-pick-takes-is-no-departure"),
    pytest.param([("temp2", 18.0), ("select", "cool"), ("head", "cool"), ("wait", 13)], 1, "heat",
                 id="one-return-across-an-overridden-pick"),
])
async def test_a_pick_that_stands_ends_a_departure_and_one_the_next_compute_overrides_does_not(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
    steps: list[tuple[Any, ...]], returns: int, final: str,
) -> None:
    """The controls: the oracle's count is the integration's own whether the pick stands (the
    house switches, and a head already in the picked mode goes with it, uncounted; put back in
    the picked mode later, it is counted once) or the next compute overrides it (the head is
    put back, counted once)."""
    home, world = await run_steps(hass, freezer, caplog, steps)
    try:
        assert home.coord.heads.leave_alone_attributes(world.head)["leave_alone"]["mode_changes"] == returns
        assert len(world.turned_on_at) == returns
        assert not world.stopped
        assert home.shows()[0] == final
        assert home.coord.never_off.refused == 0
    finally:
        await close_house(hass, home)


async def test_the_oracle_counts_a_return_command_after_the_off_hold_at_a_switch(
    hass: HomeAssistant, freezer: Any,
) -> None:
    home, world = await open_house(hass, freezer)
    try:
        for step in [*_TO_COOL, ("head", "heat"), ("wait", 120), ("temp2", 18.0),
                     ("head", "off"), ("wait", 120)]:
            await drive(home, world, step)
        # No one turned the head back on. MXZ restored heat with the room
        # continuously enabled, so the return counts even after five seconds.
        assert home.row()["enabled"]
        assert home.row()["left_alone"] == home.shows()[0] == "heat"
        assert home.coord.heads.leave_alone_attributes(world.head)["leave_alone"]["mode_changes"] == 1
        assert len(world.turned_on_at) == 1
    finally:
        await close_house(hass, home)


@pytest.mark.parametrize("last", ["cool", "heat"])
async def test_a_switch_while_offline_uses_the_last_report_to_judge_the_old_mode_park(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, last: str,
) -> None:
    """A press right before the outage can put the head in the mode room 2 is about to win."""
    steps = [("head", "cool")] if last == "cool" else []
    home, world = await run_steps(hass, freezer, caplog, [
        *steps, ("node", "down"), ("temp2", 24.0), ("wait", 13), ("node", "up"), ("wait", 13),
    ])
    try:
        assert world.shared_mode() == "cool"
        assert home.coord.never_off.refused == 0
        if last == "cool":
            assert world.parks == []
            assert home.shows()[0] == home.row()["left_alone"] == "cool"
        else:
            assert world.parks[0].shows == "unavailable"
            assert world.parks[0].last_visible == "heat"
            assert home.shows()[0] == "off"
            assert home.row()["leave_alone_status"] == "parked"
    finally:
        await close_house(hass, home)


# A person's pick on the shared-mode select changes the mode before any compute runs (review 16).
_RESTS_IN_COOL = [*_TO_COOL, ("temp2", 21.0), ("wait", 30)]
_PICKED_COOL = [("select", "cool"), ("wait", 300)]


@pytest.mark.parametrize(("mode", "parks", "steps"), [
    pytest.param("cool", 0, [("head", "cool"), ("wait", 3), ("select", "cool")], id="left-on-in-heat-pressed-to-cool"),
    *[
        pytest.param("heat", 1, [*before, ("head", "heat"), ("wait", delay), ("select", "heat")], id=f"{name}-{delay}")
        for name, before in (("parked-by-a-reading", _RESTS_IN_COOL), ("parked-by-a-pick", _PICKED_COOL))
        for delay in (300, 30, 3)
    ],
])
async def test_a_pick_of_the_mode_already_on_at_the_head_leaves_it_on(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
    mode: str, parks: int, steps: list[tuple[Any, ...]],
) -> None:
    """The pick is a switch as one room 2 asks for is: a head that already shows the picked mode,
    left on in the old mode or turned on from a park, stays on, and the plan says so at once."""
    home, world = await open_house(hass, freezer)
    try:
        with caplog.at_level(logging.WARNING):
            for step in steps:
                await drive(home, world, step)
            # The compute the pick asked for has run: the row is read before any other.
            row = home.row()
            assert home.coord.never_off.refused == 0
            assert (row["left_alone"], row["leave_alone_status"], row["leave_alone_reason"]) == (mode, "left_alone", None)
            await drive(home, world, ("wait", OUTLAST + SETTLE))
        assert [(p.mode, p.shows, p.shared) for p in world.parks] == [("off", "heat", "cool")] * parks
        assert refusals(caplog) == []
        assert home.coord.never_off.refused == 0
        assert home.shows()[0] == world.shared_mode() == mode
        row = home.row()
        assert (row["left_alone"], row["leave_alone_status"], row["leave_alone_reason"]) == (mode, "left_alone", None)
        assert home.coord.deliveries.attributes(world.head)["command_status"] != "refused"
    finally:
        await close_house(hass, home)


async def test_a_pick_is_read_against_the_mode_the_last_plan_left_after_two_picks(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    """The case above the other way round. A pick of cool parks the head, a pick of heat leaves
    it off, a person turns it on in cool and cool is picked again: that pick is a switch from
    the heat the last plan left, so the head, already in cool, stays on.

    The select showed cool when this house's heads first came into the plan (the Coordinator
    switch turned on), and since fix round 19 that moment sets the mode they are planned in. A
    coordinator that then kept no applied plan's mode would read every pick against cool: the
    case above cannot tell that from the truth, and here the turn-on in cool would be taken as
    one in the planned mode and parked again while the house heats."""
    home, world = await open_house(hass, freezer)
    try:
        with caplog.at_level(logging.WARNING):
            for step in [*_PICKED_COOL, ("select", "heat"), ("wait", 300), ("head", "cool"), ("wait", 30)]:
                await drive(home, world, step)
            # Cool at the head is the other mode until the pick: nothing has judged the turn-on.
            assert world.shared_mode() == "heat"
            assert home.row()["leave_alone_status"] == "parked"
            await drive(home, world, ("select", "cool"))
            row = home.row()
            assert home.coord.never_off.refused == 0
            assert (row["left_alone"], row["leave_alone_status"], row["leave_alone_reason"]) == ("cool", "left_alone", None)
            await drive(home, world, ("wait", OUTLAST + SETTLE))
        assert [(p.mode, p.shows, p.shared) for p in world.parks] == [_OFF_IN_COOL]
        assert refusals(caplog) == []
        assert home.coord.never_off.refused == 0
        assert home.shows()[0] == world.shared_mode() == "cool"
    finally:
        await close_house(hass, home)


_OFF_IN_COOL = ("off", "heat", "cool")


@pytest.mark.parametrize(("steps", "parks", "final", "status"), [
    pytest.param([*_PICKED_COOL, ("select", "heat")], [_OFF_IN_COOL], "off", "parked", id="no-press"),
    pytest.param([*_PICKED_COOL, ("select", "heat"), ("wait", 13), ("head", "heat")],
                 [_OFF_IN_COOL], "heat", "left_alone", id="press-after-the-pick"),
    pytest.param([("select", "cool")], [_OFF_IN_COOL], "off", "parked", id="pick-away-from-the-head"),
    pytest.param([("head", "cool"), ("wait", 3), ("select", "cool"), ("wait", 300), ("select", "heat")],
                 [("fan_only", "cool", "heat")], "fan_only", "parked", id="pick-away-from-a-head-that-followed-one"),
])
async def test_a_pick_parks_only_a_head_in_the_other_mode(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
    steps: list[tuple[Any, ...]], parks: list[tuple[str, str, str]], final: str, status: str,
) -> None:
    """The controls: a head still off stays off, a press after the pick is adopted as any turn-on
    in the shared mode is, and a pick away from the mode a head shows parks it."""
    home, world = await run_steps(hass, freezer, caplog, [*steps, ("wait", OUTLAST)])
    try:
        assert [(p.mode, p.shows, p.shared) for p in world.parks] == parks
        assert home.coord.never_off.refused == 0
        assert home.shows()[0] == final
        row = home.row()
        assert (row["leave_alone_status"], row["leave_alone_reason"]) == (
            status, "waiting_for_run" if status == "parked" else None,
        )
    finally:
        await close_house(hass, home)


async def test_a_pick_away_from_the_head_reports_the_other_mode_as_it_parks(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture,
) -> None:
    home, world = await run_steps(hass, freezer, caplog, [])
    try:
        await drive(home, world, ("select", "cool"))
        row = home.row()
        assert (row["leave_alone_status"], row["leave_alone_reason"]) == ("parked", "other_mode")
        assert [(p.mode, p.shows, p.shared, p.allowed) for p in world.parks] == [("off", "heat", "cool", True)]
        assert home.coord.never_off.refused == 0
    finally:
        await close_house(hass, home)


@pytest.mark.parametrize("last", ["cool", "heat"])
async def test_a_pick_while_offline_uses_the_last_report_to_judge_the_old_mode_park(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, last: str,
) -> None:
    """As at a switch room 2 asks for: a head last seen in the picked mode is not parked for the
    old one, and its first report back decides."""
    steps = [("head", "cool")] if last == "cool" else []
    home, world = await run_steps(hass, freezer, caplog, [
        *steps, ("node", "down"), ("select", "cool"), ("wait", 13), ("node", "up"), ("sensor", "back"), ("wait", 13),
    ])
    try:
        assert world.shared_mode() == "cool"
        assert home.coord.never_off.refused == 0
        if last == "cool":
            assert world.parks == []
            assert home.shows()[0] == home.row()["left_alone"] == "cool"
        else:
            assert world.parks[0].shows == "unavailable"
            assert world.parks[0].last_visible == "heat"
            assert home.shows()[0] == "off"
            assert home.row()["leave_alone_status"] == "parked"
    finally:
        await close_house(hass, home)


async def test_a_pick_with_accept_changes_off_follows_a_head_left_on_and_parks_one_turned_on(
    hass: HomeAssistant, freezer: Any,
) -> None:
    """A head MXZ left on needs no turn-on to follow the pick. A parked head a person turned on is
    parked again with the setting off, as documented, and the guard lets that park out."""
    home = await house(hass, freezer, options={CONF_ACCEPT_HEAD_CHANGES: False})
    select = {"entity_id": home.eid("_shared_mode")}
    await home.left_on("heat")
    home.forget()
    home.heads[0].person(mode=HVACMode.COOL)
    await hass.services.async_call("select", "select_option", {**select, "option": "cool"}, blocking=True)
    await home.recompute()
    assert home.coord.data.state == "cool"
    assert home.coord.never_off.refused == 0
    assert home.row()["left_alone"] == home.shows()[0] == "cool"
    assert all(data.get("hvac_mode") not in ("off", "fan_only") for _, data in home.sent())
    # Back to heat parks the head left in cool. A person turns it on in cool, and cool is picked.
    await hass.services.async_call("select", "select_option", {**select, "option": "heat"}, blocking=True)
    await home.recompute()
    await home.later(REFRESH_COOLDOWN + 1)
    assert home.row()["leave_alone_status"] == "parked"
    home.heads[0].person(mode=HVACMode.COOL)
    home.forget()
    await hass.services.async_call("select", "select_option", {**select, "option": "cool"}, blocking=True)
    await home.recompute()
    await home.later(REFRESH_COOLDOWN + 1)
    assert home.coord.data.state == "cool"
    assert home.coord.never_off.refused == 0
    row = home.row()
    assert (row["leave_alone_status"], row["leave_alone_reason"]) == ("parked", "waiting_for_run")
    assert home.shows()[0] in ("off", "fan_only")
    assert any(data.get("hvac_mode") in ("off", "fan_only") for _, data in home.sent())
