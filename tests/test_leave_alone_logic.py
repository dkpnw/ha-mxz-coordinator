"""Leave the head on at target: who may be left alone, and the per-head guard (Discussion #166,
Ask 1, design section 7). No Home Assistant.

Three pure parts, each tested on its own rule:

* ``leave_alone.ineligible`` says why a head may not be left on at target: it is not a local
  ESPHome head (``not_esphome``), it does not take one setpoint without a range
  (``range_head``), or it has reported no ``hvac_action`` since MXZ started
  (``no_hvac_action``). The checks run in that order; a head that passes all three is eligible.
* ``LeaveAloneGuard.overrun`` parks a left-alone head that keeps running past its room's target
  on the far side, by the overrun line (2 °F or 1 °C), for 300 s, confirmed running that way
  (``HeadSight.running``: past its settle, not in the hold after it stopped). A head that
  trips three times in 24 hours, on MXZ's monotonic clock, is stopped until the next start.
* ``LeaveAloneGuard.report`` counts a left-alone head that leaves its mode with no command of
  MXZ's and is put back in it. Three in an hour stop the head until the next start. A change
  the plan answers by no longer leaving the head alone (MXZ's own command: a flip's park, an
  adopted OFF) counts for nothing, and neither does a dropout.

Each expectation is the rule stated here, worked out by hand, not read from the code. Every
head, room and value is invented.
"""

from __future__ import annotations

from typing import Any

import pytest

from custom_components.mxz_coordinator import const
from custom_components.mxz_coordinator.const import (
    MODE_COOL,
    MODE_DRY,
    MODE_FAN_ONLY,
    MODE_HEAT,
    MODE_OFF,
    unit_profile,
)
from custom_components.mxz_coordinator.grid import (
    single_setpoint,
    takes_parked_setpoint,
)
from custom_components.mxz_coordinator.leave_alone import (
    LeaveAloneGuard,
    LeaveAloneStatus,
    ineligible,
)
from custom_components.mxz_coordinator.logic import HeadSight
from tests.clocks import time_approx

HEAD = "climate.invented_head"
OTHER = "climate.invented_other"
TARGET = 70.0
LINE_F = 2.0
SECONDS = 300.0
DAY = 24 * 3600.0
HOUR = 3600.0

# ClimateEntityFeature: TARGET_TEMPERATURE 1, TARGET_TEMPERATURE_RANGE 2, FAN_MODE 8.
ONE = {"supported_features": 1 | 8, "temperature": 70.0}
RANGE = {"supported_features": 1 | 2 | 8, "temperature": 70.0}
RANGE_ONLY = {"supported_features": 2 | 8}
NO_SETPOINT = {"supported_features": 8}


# -- the fixed numbers (owner decision 1) -------------------------------------------------


def test_the_guard_numbers_are_the_owners_fixed_constants() -> None:
    assert const.LEAVE_ALONE_OVERRUN_SECONDS == 300
    assert const.LEAVE_ALONE_TRIPS == 3
    assert const.LEAVE_ALONE_TRIP_WINDOW == 24 * 3600
    assert const.LEAVE_ALONE_MODE_CHANGES == 3
    assert const.LEAVE_ALONE_MODE_CHANGE_WINDOW == 3600
    assert unit_profile(celsius=False)["leave_alone_overrun"] == 2.0
    assert unit_profile(celsius=True)["leave_alone_overrun"] == 1.0


# -- item 18: eligibility ----------------------------------------------------------------


def test_a_single_setpoint_esphome_head_that_reports_its_action_is_eligible() -> None:
    assert ineligible(esphome=True, attributes=ONE, reports_action=True) is None


@pytest.mark.parametrize("attributes", [ONE, RANGE, None])
@pytest.mark.parametrize("reports_action", [True, False])
def test_a_head_not_on_esphome_is_not_eligible_whatever_else_it_shows(
    attributes: dict[str, Any] | None, reports_action: bool,
) -> None:
    assert ineligible(esphome=False, attributes=attributes, reports_action=reports_action) == (
        "not_esphome"
    )


@pytest.mark.parametrize("attributes", [RANGE, RANGE_ONLY, NO_SETPOINT, {}, None])
@pytest.mark.parametrize("reports_action", [True, False])
def test_an_esphome_head_without_one_setpoint_is_a_range_head(
    attributes: dict[str, Any] | None, reports_action: bool,
) -> None:
    """A range head, one with no setpoint at all, and one with no state to tell from are all
    out: only a head that shows one setpoint without a range is in scope (owner decision 5)."""
    assert ineligible(esphome=True, attributes=attributes, reports_action=reports_action) == (
        "range_head"
    )


def test_a_single_setpoint_esphome_head_with_no_action_since_the_start_is_not_eligible() -> None:
    assert ineligible(esphome=True, attributes=ONE, reports_action=False) == "no_hvac_action"


def test_a_head_that_reported_its_action_once_since_the_start_stays_eligible_without_it() -> None:
    """``HeadSight.reports_action`` is the input: once a head has reported an action it does
    not fall back for one report without it."""
    sight = HeadSight(0.0, 0.0)
    sight.observe(MODE_HEAT, None, 1.0)
    assert ineligible(esphome=True, attributes=ONE, reports_action=sight.reports_action) == (
        "no_hvac_action"
    )
    sight.observe(MODE_HEAT, "idle", 2.0)
    sight.observe(MODE_HEAT, None, 3.0)
    assert ineligible(esphome=True, attributes=ONE, reports_action=sight.reports_action) is None


@pytest.mark.parametrize(
    ("attributes", "one"),
    [(ONE, True), (RANGE, False), (RANGE_ONLY, False), (NO_SETPOINT, False), ({}, False),
     (None, False), ({"supported_features": None}, False)],
)
def test_one_setpoint_is_the_feature_test_the_parked_setpoint_uses(
    attributes: dict[str, Any] | None, one: bool,
) -> None:
    """Ask 2's parked setpoint and Ask 1's eligibility draw the same line (design section 6):
    a head parked off with a numeric setpoint takes a parked setpoint exactly when it takes one
    setpoint."""
    assert single_setpoint(attributes) is one
    if attributes is not None and "temperature" in attributes:
        assert takes_parked_setpoint(MODE_OFF, attributes) is one


# -- HeadSight.running: the "confirmed running" the overrun guard reads --------------------


def test_a_run_is_confirmed_only_past_its_settle() -> None:
    sight = HeadSight(0.0, 0.0, settle=15.0)
    sight.observe(MODE_OFF, None, 0.0)
    sight.observe(MODE_HEAT, "heating", 100.0)  # a mode change: the action may lag
    assert sight.running() is None
    sight.observe(MODE_HEAT, "heating", 114.0)
    assert sight.running() is None
    sight.observe(MODE_HEAT, "heating", 115.0)
    assert sight.running() == MODE_HEAT


def test_a_head_that_stopped_is_not_running_while_its_vote_is_held() -> None:
    sight = HeadSight(0.0, 0.0)
    sight.observe(MODE_COOL, "cooling", 1.0)
    assert sight.running() == MODE_COOL
    sight.observe(MODE_COOL, "idle", 2.0)
    assert sight.ran == MODE_COOL  # the hold keeps the vote ...
    assert sight.running() is None  # ... but the head is not running


def test_a_head_out_of_sight_is_not_confirmed_running() -> None:
    sight = HeadSight(0.0, 0.0)
    sight.observe(MODE_HEAT, "heating", 1.0)
    sight.lose(2.0, 2.0)
    assert sight.running() is None


@pytest.mark.parametrize(("mode", "action"), [
    (MODE_HEAT, "idle"), (MODE_HEAT, "cooling"), (MODE_COOL, "heating"), (MODE_OFF, "heating"),
    (MODE_FAN_ONLY, "fan"), (MODE_HEAT, None),
])
def test_only_heating_in_heat_or_cooling_in_cool_is_running(mode: str, action: str | None) -> None:
    sight = HeadSight(0.0, 0.0)
    sight.observe(mode, action, 1.0)
    assert sight.running() is None


# -- item 19: the overrun guard ----------------------------------------------------------


def _alone(mode: str = MODE_HEAT, *, line: float = LINE_F) -> LeaveAloneGuard:
    guard = LeaveAloneGuard(line)
    guard.left(HEAD, mode)
    return guard


def _hot(guard: LeaveAloneGuard, clock: float, *, temp: float = TARGET + LINE_F,
         running: str | None = MODE_HEAT, target: float = TARGET) -> str | None:
    return guard.overrun(HEAD, temp=temp, target=target, running=running, clock=clock)


def test_a_head_running_past_the_line_trips_after_the_full_time_and_not_before() -> None:
    guard = _alone()
    assert _hot(guard, 1000.0) is None
    assert _hot(guard, 1000.0 + SECONDS - 1) is None
    assert _hot(guard, 1000.0 + SECONDS) == "tripped"


def test_the_one_wakeup_is_at_the_deadline() -> None:
    guard = _alone()
    assert guard.next_due(HEAD) is None
    _hot(guard, 1000.0)
    assert guard.next_due(HEAD) == time_approx(1000.0 + SECONDS)
    _hot(guard, 1100.0)
    assert guard.next_due(HEAD) == time_approx(1000.0 + SECONDS)  # timed from the first sighting
    _hot(guard, 1200.0, temp=TARGET + 1.0)
    assert guard.next_due(HEAD) is None


@pytest.mark.parametrize(("mode", "temp", "past"), [
    (MODE_HEAT, TARGET + LINE_F, True),
    (MODE_HEAT, TARGET + LINE_F + 3.0, True),
    (MODE_HEAT, TARGET + LINE_F - 0.1, False),
    (MODE_HEAT, TARGET - LINE_F - 5.0, False),  # the near side is not an overrun
    (MODE_COOL, TARGET - LINE_F, True),
    (MODE_COOL, TARGET - LINE_F - 3.0, True),
    (MODE_COOL, TARGET - LINE_F + 0.1, False),
    (MODE_COOL, TARGET + LINE_F + 5.0, False),
])
def test_the_line_is_on_the_far_side_of_the_target(mode: str, temp: float, past: bool) -> None:
    guard = _alone(mode)
    assert _hot(guard, 0.0, temp=temp, running=mode) is None
    assert (_hot(guard, SECONDS, temp=temp, running=mode) == "tripped") is past


def test_the_line_is_the_one_the_guard_is_built_with() -> None:
    """1 °C in a °C house: 22.0 past a 21.0 target trips, 21.9 does not."""
    guard = _alone(line=1.0)
    for clock in (0.0, SECONDS):
        assert guard.overrun(HEAD, temp=21.9, target=21.0, running=MODE_HEAT, clock=clock) is None
    assert guard.overrun(HEAD, temp=22.0, target=21.0, running=MODE_HEAT, clock=SECONDS + 1) is None
    assert guard.overrun(
        HEAD, temp=22.0, target=21.0, running=MODE_HEAT, clock=2 * SECONDS + 1,
    ) == "tripped"


@pytest.mark.parametrize("running", [None, MODE_COOL])
def test_a_head_not_confirmed_running_that_way_never_trips(running: str | None) -> None:
    guard = _alone(MODE_HEAT)
    for clock in range(0, 3 * int(SECONDS), 30):
        assert _hot(guard, float(clock), temp=TARGET + 6.0, running=running) is None
    assert guard.next_due(HEAD) is None


def test_a_lowered_target_with_the_head_idle_never_trips() -> None:
    """Someone lowers a heat room's target from 74 to 66 while the room reads 72 and the head
    sits idle at its new setpoint: far past the line, for an hour, and no trip."""
    guard = _alone(MODE_HEAT)
    assert _hot(guard, 0.0, temp=72.0, target=74.0, running=MODE_HEAT) is None
    for clock in range(60, int(HOUR), 60):
        assert _hot(guard, float(clock), temp=72.0, target=66.0, running=None) is None
    assert guard.stopped(HEAD) is None


def test_a_break_in_the_run_or_the_overrun_restarts_the_time() -> None:
    guard = _alone()
    _hot(guard, 0.0)
    _hot(guard, 200.0, running=None)  # the head stopped running
    _hot(guard, 250.0)
    assert _hot(guard, SECONDS + 100.0) is None
    _hot(guard, 400.0, temp=TARGET + 1.0)  # back inside the line
    _hot(guard, 450.0)
    assert _hot(guard, 450.0 + SECONDS - 1) is None
    assert _hot(guard, 450.0 + SECONDS) == "tripped"


@pytest.mark.parametrize("then", [None, MODE_COOL])
def test_a_head_no_longer_left_alone_stops_its_overrun_time(then: str | None) -> None:
    guard = _alone(MODE_HEAT)
    _hot(guard, 0.0)
    guard.left(HEAD, then)
    assert guard.next_due(HEAD) is None
    assert guard.overrun(
        HEAD, temp=TARGET + 6.0, target=TARGET, running=MODE_HEAT, clock=SECONDS,
    ) is None
    guard.left(HEAD, MODE_HEAT)
    assert _hot(guard, SECONDS + 1) is None  # a new left-alone stretch starts its own time


def test_a_head_never_left_alone_never_trips() -> None:
    guard = LeaveAloneGuard(LINE_F)
    for clock in (0.0, SECONDS, 2 * SECONDS):
        assert _hot(guard, clock) is None
    assert guard.status(HEAD) is None


def test_a_trip_ends_the_left_alone_stretch() -> None:
    """The room parks on a trip, and is left alone again only after its next run ends: the
    guard waits for the plan to say so (``left``) before it times anything again."""
    guard = _alone()
    _hot(guard, 0.0)
    assert _hot(guard, SECONDS) == "tripped"
    assert guard.next_due(HEAD) is None
    assert _hot(guard, SECONDS + 1) is None
    assert _hot(guard, 3 * SECONDS) is None


def _trip(guard: LeaveAloneGuard, at: float) -> str | None:
    guard.left(HEAD, MODE_HEAT)
    _hot(guard, at)
    return _hot(guard, at + SECONDS)


def test_three_trips_in_24_hours_stop_the_head_and_two_do_not() -> None:
    guard = LeaveAloneGuard(LINE_F)
    assert _trip(guard, 0.0) == "tripped"
    assert _trip(guard, 8 * HOUR) == "tripped"
    assert guard.stopped(HEAD) is None
    assert _trip(guard, DAY - SECONDS - 1) == "stopped"
    assert guard.stopped(HEAD) == "overrun"


def test_a_trip_older_than_24_hours_no_longer_counts() -> None:
    """Trips at 0, 12 h and 24 h (each 300 s after its start): the first is 24 h old at the
    third, so it no longer counts (half-open, as every MXZ window is)."""
    guard = LeaveAloneGuard(LINE_F)
    _trip(guard, 0.0)
    _trip(guard, 12 * HOUR)
    assert _trip(guard, DAY) == "tripped"
    assert guard.stopped(HEAD) is None
    assert _trip(guard, DAY + 1) == "stopped"


def test_the_count_is_on_the_clock_it_is_handed() -> None:
    """The guard reads no clock of its own: it counts on the times it is handed (MXZ's
    monotonic clock, which starts anywhere). Three trips inside 24 h of it stop the head, and
    three spread over more than 24 h of it do not."""
    spread = LeaveAloneGuard(LINE_F)
    for at in (0.0, 13 * HOUR, 26 * HOUR):
        assert _trip(spread, at) == "tripped"
    assert spread.stopped(HEAD) is None
    close = LeaveAloneGuard(LINE_F)
    for at in (5e6, 5e6 + SECONDS * 2):
        assert _trip(close, at) == "tripped"
    assert _trip(close, 5e6 + SECONDS * 4) == "stopped"


def test_a_stopped_head_is_stopped_for_the_guards_life() -> None:
    guard = LeaveAloneGuard(LINE_F)
    for at in (0.0, HOUR, 2 * HOUR):
        _trip(guard, at)
    assert guard.stopped(HEAD) == "overrun"
    guard.left(HEAD, MODE_HEAT)
    assert _hot(guard, 10 * DAY) is None
    assert _hot(guard, 10 * DAY + SECONDS) is None
    assert guard.next_due(HEAD) is None
    assert guard.stopped(HEAD) == "overrun"
    assert LeaveAloneGuard(LINE_F).stopped(HEAD) is None  # the next start's guard


def test_each_head_has_its_own_record() -> None:
    guard = LeaveAloneGuard(LINE_F)
    for at in (0.0, HOUR, 2 * HOUR):
        _trip(guard, at)
    assert guard.stopped(HEAD) == "overrun"
    assert guard.stopped(OTHER) is None
    guard.left(OTHER, MODE_HEAT)
    guard.overrun(OTHER, temp=TARGET + LINE_F, target=TARGET, running=MODE_HEAT, clock=0.0)
    assert guard.next_due(OTHER) == time_approx(SECONDS)


def test_the_status_counts_what_the_guard_did() -> None:
    guard = LeaveAloneGuard(LINE_F)
    assert guard.status(HEAD) is None
    _trip(guard, 0.0)
    assert guard.status(HEAD) == LeaveAloneStatus(trips=1, mode_changes=0, stopped_reason=None)
    _trip(guard, HOUR)
    _trip(guard, 2 * HOUR)
    assert guard.status(HEAD) == LeaveAloneStatus(trips=3, mode_changes=0, stopped_reason="overrun")


# -- item 20: mode changes MXZ did not make ----------------------------------------------


def _away_and_back(guard: LeaveAloneGuard, at: float, away: str = MODE_OFF, mode: str = MODE_HEAT) -> bool:
    """The head leaves ``mode`` for ``away`` at ``at`` and is put back 30 s later (the off heal,
    the band heal or the plan's re-apply)."""
    first = guard.report(HEAD, away, at)
    assert first is False
    return guard.report(HEAD, mode, at + 30.0)


@pytest.mark.parametrize("away", [MODE_OFF, MODE_COOL, MODE_FAN_ONLY, MODE_DRY, "auto", "heat_cool"])
def test_three_put_backs_in_an_hour_stop_the_head_and_two_do_not(away: str) -> None:
    guard = _alone(MODE_HEAT)
    guard.report(HEAD, MODE_HEAT, 0.0)
    assert _away_and_back(guard, 100.0, away) is False
    assert _away_and_back(guard, 1000.0, away) is False
    assert guard.stopped(HEAD) is None
    assert _away_and_back(guard, 2000.0, away) is True
    assert guard.stopped(HEAD) == "mode_changes"
    assert guard.status(HEAD) == LeaveAloneStatus(
        trips=0, mode_changes=3, stopped_reason="mode_changes",
    )
    # Stopped for the guard's life: a plan that leaves it on again, and a fourth change after
    # that, count nothing and say nothing (one warning, one issue).
    guard.left(HEAD, MODE_HEAT)
    assert _away_and_back(guard, 2100.0, away) is False
    assert guard.stopped(HEAD) == "mode_changes"
    assert guard.status(HEAD) == LeaveAloneStatus(
        trips=0, mode_changes=3, stopped_reason="mode_changes",
    )


def test_the_first_change_after_the_plan_leaves_a_head_on_counts() -> None:
    """The head showed heat during its run, before the plan left it on: the guard already
    knows it shows heat, so an off straight after is a change, and the put-back counts."""
    guard = LeaveAloneGuard(LINE_F)
    guard.report(HEAD, MODE_HEAT, 0.0)
    guard.left(HEAD, MODE_HEAT)
    assert _away_and_back(guard, 10.0) is False
    assert guard.status(HEAD) == LeaveAloneStatus(trips=0, mode_changes=1, stopped_reason=None)


def test_a_change_counts_once_however_many_modes_it_passes_through() -> None:
    guard = _alone(MODE_HEAT)
    guard.report(HEAD, MODE_HEAT, 0.0)
    for at, mode in ((10.0, MODE_OFF), (20.0, MODE_COOL), (30.0, "auto"), (40.0, MODE_OFF)):
        assert guard.report(HEAD, mode, at) is False
    assert guard.report(HEAD, MODE_HEAT, 50.0) is False
    assert guard.status(HEAD) == LeaveAloneStatus(trips=0, mode_changes=1, stopped_reason=None)


def test_a_change_older_than_an_hour_no_longer_counts() -> None:
    guard = _alone(MODE_HEAT)
    guard.report(HEAD, MODE_HEAT, 0.0)
    _away_and_back(guard, 0.0)  # counted at 30
    _away_and_back(guard, 1000.0)  # counted at 1030
    assert _away_and_back(guard, HOUR) is False  # counted at 3630: the first is an hour old
    assert guard.stopped(HEAD) is None
    assert _away_and_back(guard, HOUR + 100.0) is True


def test_a_command_of_mxzs_in_between_does_not_count() -> None:
    """Two changes MXZ did not make, then MXZ's own: a flip parks the head (the plan no longer
    leaves it alone, then the head shows the park), and its next run ends with it left alone in
    the other mode. Neither the park nor the new mode counts, so the head is not stopped; the
    next change MXZ did not make is the third."""
    guard = _alone(MODE_HEAT)
    guard.report(HEAD, MODE_HEAT, 0.0)
    _away_and_back(guard, 100.0)
    _away_and_back(guard, 200.0)
    guard.left(HEAD, None)
    assert guard.report(HEAD, MODE_FAN_ONLY, 300.0) is False
    assert guard.report(HEAD, MODE_OFF, 400.0) is False
    assert guard.report(HEAD, MODE_COOL, 500.0) is False  # MXZ runs it in cool
    guard.left(HEAD, MODE_COOL)  # the run ends at target
    assert guard.stopped(HEAD) is None
    assert guard.status(HEAD) == LeaveAloneStatus(trips=0, mode_changes=2, stopped_reason=None)
    assert _away_and_back(guard, 600.0, MODE_OFF, MODE_COOL) is True


def test_a_change_the_plan_answers_by_no_longer_leaving_the_head_alone_counts_for_nothing() -> None:
    """An OFF pressed at the head that is adopted (the room is disabled) is not put back: the
    plan no longer leaves the head alone, so the change is the person's and is dropped, also
    when the room is later left alone in the same mode again."""
    guard = _alone(MODE_HEAT)
    guard.report(HEAD, MODE_HEAT, 0.0)
    for at in (100.0, 200.0, 300.0):
        assert guard.report(HEAD, MODE_OFF, at) is False
        guard.left(HEAD, None)  # adopted: the room is disabled
        guard.left(HEAD, MODE_HEAT)  # re-enabled, ran, and left alone again
        assert guard.report(HEAD, MODE_HEAT, at + 50.0) is False
    assert guard.stopped(HEAD) is None
    assert guard.status(HEAD) == LeaveAloneStatus(trips=0, mode_changes=0, stopped_reason=None)


@pytest.mark.parametrize("gone", ["unavailable", "unknown", None])
def test_a_dropout_is_the_existing_path_and_counts_for_nothing(gone: str | None) -> None:
    """A head that drops out and comes back ``off`` is healed back on as today (design 2.8);
    the guard counts none of it, also when it went away from its mode just before."""
    guard = _alone(MODE_HEAT)
    guard.report(HEAD, MODE_HEAT, 0.0)
    for at in (100.0, 200.0, 300.0, 400.0):
        guard.report(HEAD, gone, at)
        guard.report(HEAD, MODE_OFF, at + 10.0)
        assert guard.report(HEAD, MODE_HEAT, at + 40.0) is False
    guard.report(HEAD, MODE_OFF, 500.0)
    guard.report(HEAD, gone, 510.0)
    assert guard.report(HEAD, MODE_HEAT, 520.0) is False
    assert guard.stopped(HEAD) is None
    assert guard.status(HEAD) == LeaveAloneStatus(trips=0, mode_changes=0, stopped_reason=None)


def test_reports_while_not_left_alone_count_for_nothing() -> None:
    guard = LeaveAloneGuard(LINE_F)
    for at in range(10):
        assert guard.report(HEAD, MODE_OFF if at % 2 else MODE_HEAT, float(at)) is False
    assert guard.stopped(HEAD) is None


def test_a_stop_for_mode_changes_also_ends_the_overrun_time_and_both_reasons_are_kept_apart() -> None:
    guard = _alone(MODE_HEAT)
    guard.report(HEAD, MODE_HEAT, 0.0)
    _hot(guard, 0.0)
    for at in (10.0, 100.0, 200.0):
        _away_and_back(guard, at)
    assert guard.stopped(HEAD) == "mode_changes"
    assert guard.next_due(HEAD) is None
    assert _hot(guard, SECONDS) is None
    assert guard.report(HEAD, MODE_OFF, 300.0) is False
    assert guard.report(HEAD, MODE_HEAT, 330.0) is False
    assert guard.status(HEAD) == LeaveAloneStatus(
        trips=0, mode_changes=3, stopped_reason="mode_changes",
    )
