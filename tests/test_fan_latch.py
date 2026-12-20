"""fan_latch.py's decisions, called directly: no Home Assistant, no pytest-homeassistant.

Each expectation is worked out from the rule it states (a speed MXZ never wrote is a person's
pick and holds; one it wrote is its own echo; only "auto" or Fan auto hands a hold back; a
start's truth is read against the first speed the head shows), not read back from the code.
The ladder is quiet, low, medium, middle, high; boost steps up a rung at 1, 2, 3 and 4 °F off
target and down below 0.5, 1.5, 2.5 and 3.5. A ladder cut at a ceiling (``cut``) keeps the speeds
up to it and the thresholds between them, written out here rather than built by
``fan_ladder.fan_ladder`` (tests/test_fan_ladder.py holds that one to its rule). Every value is
invented.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest

from custom_components.mxz_coordinator.const import (
    FAN_AUTO,
    IDLE_ACTION_FAN_ONLY,
    IDLE_ACTION_OFF,
    MODE_COOL,
    MODE_FAN_ONLY,
    MODE_HEAT,
    MODE_OFF,
)
from custom_components.mxz_coordinator.fan_ladder import (
    NO_LADDER,
    FanLadder,
    fan_ladder,
)
from custom_components.mxz_coordinator.fan_latch import (
    FanLatch,
    FanLimits,
    FanRecord,
    FanReports,
    adopt,
    cloud_fan_step,
    fan_auto,
    fan_read,
    fan_record,
    fan_step,
    hold_at,
    observe_fan,
    read_saved,
    reconcile_restored_hold,
    restored,
    seed_is_own_idle,
    seed_matches_boost,
)
from custom_components.mxz_coordinator.head_writes import FanEchoState

QUIET, LOW, MEDIUM, MIDDLE, HIGH = 0, 1, 2, 3, 4
LADDER = FanLadder(
    FAN_AUTO, ("quiet", "low", "medium", "middle", "high"), (1.0, 2.0, 3.0, 4.0), (0.5, 1.5, 2.5, 3.5),
)


def cut(top: int) -> FanLadder:
    """The full ladder up to and including rung ``top`` (an entry's maximum fan speed)."""
    return FanLadder(FAN_AUTO, LADDER.rungs[:top + 1], LADDER.up_at[:top], LADDER.down_at[:top])


LIMITS = FanLimits(
    boost=True,
    ladder=LADDER,
    eco_idle=False,
    idle_action=IDLE_ACTION_FAN_ONLY,
    resumed=True,
    age=timedelta(days=30),
)


def memory(latch: FanLatch) -> tuple[str | None, str | None, list[str]]:
    return latch.echo.last, latch.echo.prior, list(latch.reports.preceding)


def fresh() -> FanLatch:
    return FanLatch(echo=FanEchoState())


# -- a speed the head shows, with no record and no memory (a seed) ------------


def test_a_seed_at_auto_is_not_held_and_stamps_auto_as_the_baseline() -> None:
    latch = observe_fan(fresh(), FAN_AUTO, MODE_COOL, 5.0, LIMITS)
    assert latch.held is False
    assert memory(latch) == (FAN_AUTO, FAN_AUTO, [])


@pytest.mark.parametrize(("observed", "rung", "delta"), [
    ("middle", MIDDLE, 2.7),  # a room easing down: middle holds above 2.5
    ("medium", MEDIUM, 2.7),  # a cold read at 2.7 picks medium
    ("high", HIGH, 9.0),
])
def test_a_seed_at_a_rung_boost_would_stay_on_is_its_own_speed(observed, rung, delta) -> None:
    latch = observe_fan(fresh(), observed, MODE_COOL, delta, LIMITS)
    assert latch.held is False
    assert latch.rung == rung
    assert memory(latch) == (observed, observed, [])


@pytest.mark.parametrize(("observed", "act", "delta", "limits"), [
    ("high", MODE_COOL, 2.7, LIMITS),  # boost would step down off high
    ("quiet", MODE_HEAT, 2.7, LIMITS),  # boost would step up off quiet
    ("medium", MODE_COOL, 2.7, replace(LIMITS, eco_idle=True)),
    ("medium", MODE_COOL, 2.7, replace(LIMITS, ladder=cut(LOW))),  # above the ceiling
    ("medium", MODE_OFF, 2.7, LIMITS),
    ("turbo", MODE_COOL, 9.0, LIMITS),  # not a ladder speed
])
def test_any_other_seed_is_a_pick_from_before_and_holds(observed, act, delta, limits) -> None:
    latch = observe_fan(fresh(), observed, act, delta, limits)
    assert latch.held is True
    assert memory(latch) == (observed, observed, [])
    assert latch.rung is None


def test_a_fan_only_idle_on_an_established_entry_is_its_own() -> None:
    latch = observe_fan(fresh(), "low", MODE_FAN_ONLY, 0.0, LIMITS)
    assert latch.held is False
    assert memory(latch) == ("low", "low", [])
    assert seed_is_own_idle("low", MODE_FAN_ONLY, replace(LIMITS, age=timedelta(seconds=600)))


@pytest.mark.parametrize("limits", [
    replace(LIMITS, age=timedelta(seconds=599)),
    replace(LIMITS, age=None),
    replace(LIMITS, resumed=False),
    replace(LIMITS, idle_action=IDLE_ACTION_OFF),
    replace(LIMITS, ladder=cut(QUIET)),
], ids=["young", "no_age", "not_resumed", "other_idle", "above_ceiling"])
def test_a_fan_only_idle_seed_holds_unless_the_entry_is_established(limits) -> None:
    assert seed_is_own_idle("low", MODE_FAN_ONLY, limits) is False
    assert observe_fan(fresh(), "low", MODE_FAN_ONLY, 0.0, limits).held is True


def test_seed_matches_boost_names_the_rung_or_none() -> None:
    assert seed_matches_boost("middle", MODE_COOL, 2.7, LIMITS) == MIDDLE
    assert seed_matches_boost("middle", MODE_COOL, 2.4, LIMITS) is None
    assert seed_matches_boost("middle", MODE_FAN_ONLY, 2.7, LIMITS) is None


# -- a speed the head shows, with memory --------------------------------------


def driving(last: str = "medium", prior: str = "low", older: tuple[str, ...] = ()) -> FanLatch:
    return FanLatch(echo=FanEchoState(last, prior), reports=FanReports(preceding=older), held=False, rung=MEDIUM)


@pytest.mark.parametrize("observed", ["medium", "low"])
def test_one_of_the_last_two_writes_is_mxzs_echo_and_changes_nothing(observed) -> None:
    latch = driving()
    assert observe_fan(latch, observed, MODE_COOL, 2.2, LIMITS) is latch


def test_an_older_write_a_lagging_head_still_shows_is_mxzs_echo() -> None:
    latch = driving("low", "medium", ("high", "medium", "low"))
    assert observe_fan(latch, "high", MODE_COOL, 1.2, LIMITS) is latch


@pytest.mark.parametrize("observed", ["quiet", "middle", "high"])
def test_a_speed_mxz_never_wrote_is_a_pick_and_holds_at_it(observed) -> None:
    latch = observe_fan(driving(), observed, MODE_COOL, 2.2, LIMITS)
    assert latch.held is True
    assert memory(latch) == (observed, observed, [])
    assert latch.rung == MEDIUM


def test_a_standing_hold_stays_through_any_drift() -> None:
    held = hold_at(driving(), "quiet")
    for delta in (0.0, 2.2, 9.0):
        assert observe_fan(held, "quiet", MODE_COOL, delta, LIMITS) is held


def test_a_hold_moved_at_the_remote_holds_at_the_new_speed() -> None:
    latch = observe_fan(hold_at(driving(), "quiet"), "high", MODE_COOL, 9.0, LIMITS)
    assert latch.held is True
    assert memory(latch) == ("high", "high", [])


def test_auto_releases_a_hold_and_keeps_the_memory() -> None:
    held = hold_at(driving(), "quiet")
    latch = observe_fan(held, FAN_AUTO, MODE_COOL, 2.2, LIMITS)
    assert latch.held is False
    assert latch.echo is held.echo


def test_a_waiting_fan_auto_on_adopts_the_first_speed_even_above_the_ceiling() -> None:
    waiting = FanLatch(echo=FanEchoState("low", "quiet"), held=False, restored=True, on_pending=True)
    latch = observe_fan(waiting, "high", MODE_COOL, 0.0, replace(LIMITS, ladder=cut(MEDIUM)))
    assert latch.held is False
    assert latch.on_pending is False
    assert latch.restored is None
    assert memory(latch) == ("high", "low", [])
    assert latch.rung == MEDIUM


def test_a_decision_never_changes_the_latch_it_was_given() -> None:
    latch = driving("low", "medium", ("high", "medium", "low"))
    before = memory(latch)
    observe_fan(latch, "quiet", MODE_COOL, 2.2, LIMITS)
    observe_fan(latch, FAN_AUTO, MODE_COOL, 2.2, LIMITS)
    fan_auto(latch, "quiet", True, LADDER)
    assert memory(latch) == before
    assert latch.held is False


# -- a start's record, read against the first speed the head shows -----------


def pending(held: bool, echo: FanEchoState | None = None) -> FanLatch:
    return FanLatch(echo=echo or FanEchoState(), restored=held)


def test_a_restored_hold_is_held_at_whatever_speed_the_head_shows() -> None:
    for observed in ("quiet", "high", "turbo"):
        latch = observe_fan(pending(True), observed, MODE_COOL, 9.0, LIMITS)
        assert latch.held is True
        assert latch.restored is None
        assert memory(latch) == (observed, observed, [])


@pytest.mark.parametrize("held", [True, False])
def test_a_restored_truth_is_released_by_auto_and_keeps_its_memory(held) -> None:
    echo = FanEchoState("medium", "low")
    latch = observe_fan(pending(held, echo), FAN_AUTO, MODE_COOL, 2.2, LIMITS)
    assert latch.held is False
    assert latch.echo is echo
    latch = observe_fan(pending(held), FAN_AUTO, MODE_COOL, 2.2, LIMITS)
    assert memory(latch) == (FAN_AUTO, FAN_AUTO, [])


def test_not_held_a_speed_boost_could_never_write_holds_even_if_remembered() -> None:
    limits = replace(LIMITS, ladder=cut(MEDIUM))
    latch = observe_fan(pending(False, FanEchoState("high", "medium")), "high", MODE_COOL, 9.0, limits)
    assert latch.held is True


def test_not_held_with_no_memory_an_in_ceiling_rung_is_boosts_and_resumes_from_it() -> None:
    latch = observe_fan(pending(False), "middle", MODE_COOL, 0.6, LIMITS)
    assert latch.held is False
    assert latch.rung == MIDDLE
    assert memory(latch) == ("middle", "middle", [])


def test_not_held_a_remembered_rung_is_boosts_and_keeps_the_memory() -> None:
    echo = FanEchoState("medium", "low")
    latch = observe_fan(pending(False, echo), "low", MODE_HEAT, 1.2, LIMITS)
    assert latch.held is False
    assert latch.echo is echo
    assert latch.rung == LOW


def test_not_held_an_unremembered_rung_holds_unless_the_room_idles_in_fan_only() -> None:
    echo = FanEchoState("low", "quiet")
    assert observe_fan(pending(False, echo), "high", MODE_COOL, 9.0, LIMITS).held is True
    idle = observe_fan(pending(False, echo), "high", MODE_FAN_ONLY, 0.0, LIMITS)
    assert idle.held is False
    assert memory(idle) == ("high", "high", [])
    assert idle.rung is None
    other = replace(LIMITS, idle_action=IDLE_ACTION_OFF)
    assert observe_fan(pending(False, echo), "high", MODE_FAN_ONLY, 0.0, other).held is True


def test_reconcile_is_what_observe_fan_does_with_a_restored_truth() -> None:
    echo = FanEchoState("low", "quiet")
    direct = reconcile_restored_hold(FanLatch(echo=echo), "medium", False, MODE_COOL, LIMITS)
    via = observe_fan(pending(False, echo), "medium", MODE_COOL, 9.0, LIMITS)
    assert (direct.held, memory(direct), direct.rung) == (via.held, memory(via), via.rung)


def test_restored_keeps_only_speeds_boost_could_write_once_read_against_the_ladder() -> None:
    latch = restored(
        fresh(), False, last="high", prior="middle", preceding=("quiet", "turbo", "medium"),
        on_pending=False,
    )
    assert latch.restored is False
    # Shown as saved until the head's ladder reads it: a start can come before the head
    # has listed its speeds.
    assert memory(latch) == ("high", "middle", ["quiet", "turbo", "medium", "middle", "high"])
    assert latch.unread is True
    assert read_saved(latch, NO_LADDER) is latch  # a head that lists nothing yet reads nothing
    read = read_saved(latch, cut(MIDDLE))
    assert memory(read) == (FAN_AUTO, "middle", ["quiet", "medium", "middle", FAN_AUTO])
    assert read.unread is False
    assert read_saved(read, LADDER) is read  # read once


def test_a_saved_memory_is_read_on_the_ladder_the_head_lists_at_its_first_report() -> None:
    """A start restores before the head lists its speeds. A not-held record of MXZ's own
    medium is read when the head first reports it, on that head's ladder: medium is on it, so
    the report is MXZ's echo. Filtered against no ladder at the restore, it would have read as
    a speed boost never wrote, and held."""
    latch = restored(fresh(), False, last="medium", prior="low", preceding=(), on_pending=False)
    reduced = replace(LIMITS, ladder=FanLadder(FAN_AUTO, ("low", "medium", "high"), (2.0, 4.0), (1.5, 3.5)))
    latch = observe_fan(latch, "medium", MODE_COOL, 2.2, reduced)
    assert latch.held is False
    assert latch.rung == 1
    assert memory(latch) == ("medium", "low", [])


def test_a_saved_token_off_the_ladder_arms_no_echo_after_a_provisional_auto() -> None:
    """S11b on a head's own ladder: a remembered speed the head's ladder doesn't hold (a pick
    adopted by Fan auto) reads as auto, so its later report is a pick."""
    latch = restored(fresh(), False, last="powerful", prior="high", preceding=(), on_pending=False)
    limits = replace(LIMITS, ladder=FanLadder(FAN_AUTO, ("low", "medium", "high"), (2.0, 4.0), (1.5, 3.5)))
    latch = observe_fan(latch, FAN_AUTO, MODE_COOL, 9.0, limits)
    assert memory(latch) == (FAN_AUTO, "high", [])
    assert observe_fan(latch, "powerful", MODE_COOL, 9.0, limits).held is True


def test_a_report_that_passed_saved_writes_before_the_first_read_keeps_them_passed() -> None:
    """A lagging head stopped showing high with medium and low written after it. After the
    start it reports low before any compute: high is behind it for good. A person then picks
    high, and the first compute reads that. High is a pick and holds; reading the start's
    record again would bring high back as MXZ's echo and boost would write low over the pick."""
    latch = restored(fresh(), False, last="low", prior="medium", preceding=("high",), on_pending=False)
    assert latch.caught_up("low") is True
    assert latch.other_speeds() == []
    latch = observe_fan(latch, "high", MODE_COOL, 0.7, LIMITS)
    assert latch.held is True
    assert memory(latch) == ("high", "high", [])


def test_a_report_of_the_last_saved_write_before_the_first_read_keeps_the_prior_passed() -> None:
    """The same stop, and the head reports low after the start: high and medium are both
    behind it for good, and the memory is low alone. The first compute reads it on the ladder
    and boost writes high. Medium must not come back as an older write: a person who then
    picks it while high is still on its way has picked it, and it holds with nothing written."""
    latch = restored(fresh(), False, last="low", prior="medium", preceding=("high",), on_pending=False)
    assert latch.caught_up("low") is True
    assert memory(latch) == ("low", "medium", ["low"])
    latch, token = fan_step(latch, "low", MODE_COOL, 6.0, limits=LIMITS)
    assert token == "high"
    latch = latch.sent(token)
    assert memory(latch) == ("high", "low", ["low"])
    assert latch.other_speeds() == []
    assert latch.caught_up("medium") is False
    latch, token = fan_step(latch, "medium", MODE_COOL, 6.0, limits=LIMITS)
    assert latch.held is True
    assert token is None


def test_reading_a_saved_memory_keeps_the_shape_the_reports_left() -> None:
    """The read drops what the head's ladder can't hold and nothing else: a memory a report
    cut to its last write stays that one write, read on the ladder like the last two."""
    latch = restored(fresh(), False, last="high", prior="middle", preceding=("quiet",), on_pending=False)
    assert latch.caught_up("high") is True
    assert memory(latch) == ("high", "middle", ["high"])
    assert memory(read_saved(latch, LADDER)) == ("high", "middle", ["high"])
    assert memory(read_saved(latch, cut(MIDDLE))) == (FAN_AUTO, "middle", [FAN_AUTO])


def test_restored_with_no_prior_uses_the_last_for_both() -> None:
    latch = restored(fresh(), False, last="low", prior=None, preceding=(), on_pending=False)
    assert memory(read_saved(latch, LADDER)) == ("low", "low", [])


def test_a_restored_hold_carries_no_memory_and_no_waiting_fan_auto_on() -> None:
    before = FanLatch(echo=FanEchoState("low", "quiet"), held=True, rung=LOW)
    latch = restored(before, True, last="low", prior="quiet", preceding=(), on_pending=True)
    assert memory(latch) == (None, None, [])
    assert latch.unread is False
    assert (latch.restored, latch.on_pending) == (True, False)
    assert (latch.held, latch.rung) == (True, LOW)  # a restore leaves the live latch alone


def test_a_not_held_record_can_carry_a_waiting_fan_auto_on() -> None:
    latch = restored(fresh(), False, last=None, prior=None, preceding=(), on_pending=True)
    assert latch.on_pending is True
    assert memory(latch) == (None, None, [])


def test_a_pick_survives_two_restarts_through_the_same_functions() -> None:
    """What a start reads back is ``held``; the lab and FanHold feed it the same way."""
    latch = observe_fan(driving(), "quiet", MODE_COOL, 2.2, LIMITS)
    for _ in range(2):
        latch = restored(
            FanLatch(echo=FanEchoState()), latch.held is True, last=latch.echo.last,
            prior=latch.echo.prior, preceding=(), on_pending=False,
        )
        latch = observe_fan(latch, "quiet", MODE_COOL, 2.2, LIMITS)
        assert latch.held is True
    latch = observe_fan(latch, "quiet", MODE_COOL, 9.0, LIMITS)
    assert latch.held is True


# -- Fan auto -----------------------------------------------------------------


def test_fan_auto_on_adopts_the_speed_showing_and_resumes_from_the_ceiling() -> None:
    held = replace(hold_at(driving(), "quiet"), restored=True)
    latch, acted = fan_auto(held, "quiet", True, cut(MIDDLE))
    assert acted is True
    assert (latch.held, latch.restored, latch.rung) == (False, None, MIDDLE)
    assert memory(latch) == ("quiet", "quiet", [])
    assert observe_fan(latch, "quiet", MODE_COOL, 2.2, LIMITS).held is False


def test_fan_auto_on_with_no_speed_waits_for_one() -> None:
    latch, acted = fan_auto(hold_at(driving(), "quiet"), None, True, LADDER)
    assert acted is True
    assert (latch.held, latch.on_pending) == (False, True)


def test_fan_auto_off_at_a_speed_ends_a_waiting_on_and_a_restored_truth() -> None:
    """The hold a person asks for replaces both: neither is left to act on a later report."""
    waiting = replace(driving(), on_pending=True, restored=False)
    latch, acted = fan_auto(waiting, "quiet", False, LADDER)
    assert acted is True
    assert (latch.held, latch.on_pending, latch.restored) == (True, False, None)


def test_fan_auto_off_holds_the_speed_showing() -> None:
    latch, acted = fan_auto(driving(), "medium", False, LADDER)
    assert acted is True
    assert latch.held is True
    assert memory(latch) == ("medium", "medium", [])
    latch, _ = fan_auto(driving(), "middle", False, LADDER)
    assert memory(latch) == ("middle", "medium", [])
    assert observe_fan(latch, "middle", MODE_COOL, 9.0, LIMITS).held is True


def test_fan_auto_off_at_auto_is_ignored_and_drops_a_restored_truth() -> None:
    latch, acted = fan_auto(pending(True), FAN_AUTO, False, LADDER)
    assert acted is False
    assert latch.restored is None
    assert latch.held is None


def test_fan_auto_off_with_no_speed_cancels_a_waiting_on_or_does_nothing() -> None:
    waiting = replace(driving(), on_pending=True)
    latch, acted = fan_auto(waiting, None, False, LADDER)
    assert acted is True
    assert (latch.held, latch.restored, latch.on_pending) == (True, True, False)
    latch, acted = fan_auto(driving(), None, False, LADDER)
    assert acted is False
    assert memory(latch) == memory(driving())
    assert (latch.held, latch.restored, latch.on_pending) == (False, None, False)


def test_an_ignored_fan_auto_off_before_the_head_lists_its_speeds_keeps_the_start_record() -> None:
    """After a start the head shows no speed and lists none yet, and Fan auto off is tapped: it
    is ignored (nothing to hold). The head then lists the standard five and shows medium, the
    speed MXZ wrote before the stop. That is MXZ's echo, not a pick: the ignored tap must not
    have read the start's record against a head that listed nothing."""
    latch = restored(fresh(), False, last="medium", prior="low", preceding=(), on_pending=False)
    after, acted = fan_auto(latch, None, False, NO_LADDER)
    assert acted is False
    assert memory(after) == memory(latch)
    assert after.restored is False
    after, token = fan_step(after, "medium", MODE_COOL, 2.2, limits=LIMITS)
    assert after.held is False
    assert (token, after.rung) == (None, MEDIUM)


def test_a_fan_auto_gesture_before_the_head_lists_its_speeds_ends_the_start_record() -> None:
    """Fan auto on with a speed showing but no list yet adopts that speed, even one boost never
    writes; reading the start's record later must not turn it into a pick."""
    latch = restored(fresh(), False, last="medium", prior="low", preceding=(), on_pending=False)
    latch, acted = fan_auto(latch, "turbo", True, NO_LADDER)
    assert acted is True
    assert memory(latch) == ("turbo", "medium", [])
    assert observe_fan(latch, "turbo", MODE_COOL, 2.2, LIMITS).held is False


def test_adopt_rolls_the_last_write_into_prior() -> None:
    assert memory(adopt(driving(), "high", HIGH)) == ("high", "medium", [])
    assert memory(adopt(fresh(), "high", HIGH)) == ("high", "high", [])


# -- the echo memory a report and a write move --------------------------------


def test_a_report_drops_the_writes_before_it_and_a_rewrite_rolls_nothing() -> None:
    latch = driving("high", FAN_AUTO)
    latch = latch.sent("medium").sent("medium").sent("low")
    assert memory(latch) == ("low", "medium", [])
    assert latch.reports.queue() == (None, "medium", "medium", "low")
    latch.caught_up("medium")
    assert latch.reports.queue() == ("medium", "medium", "low")
    latch.caught_up("low")
    assert latch.reports.queue() == ()
    assert not latch.own("high")
    assert latch.own("medium")


def step(
    latch: FanLatch, observed: str | None, act: str, delta: float, limits: FanLimits = LIMITS,
) -> tuple[FanLatch, str | None]:
    return fan_step(latch, observed, act, delta, limits=limits)


@pytest.mark.parametrize(
    ("observed", "limits"),
    [
        ("quiet", replace(LIMITS, boost=False)),
        ("quiet", replace(LIMITS, ladder=NO_LADDER)),
        ("quiet", replace(LIMITS, ladder=replace(LADDER, auto=None))),
        (None, LIMITS),
    ],
    ids=["boost_off", "no_fan_list", "no_auto", "no_speed"],
)
def test_nothing_is_read_or_written_without_boost_a_fan_list_with_auto_or_a_speed(
    observed, limits,
) -> None:
    latch = driving()
    assert step(latch, observed, MODE_COOL, 6.0, limits) == (latch, None)


def test_a_held_head_gets_no_write_at_any_delta() -> None:
    latch, token = step(driving(), "quiet", MODE_COOL, 6.0)
    assert token is None
    assert latch.held is True
    assert memory(latch) == ("quiet", "quiet", [])
    assert latch.rung == MEDIUM  # a hold doesn't move the rung


@pytest.mark.parametrize("act", [MODE_COOL, MODE_HEAT])
def test_a_run_gets_the_rung_for_its_delta_from_the_rung_it_keeps(act) -> None:
    latch, token = step(driving(), "medium", act, 4.0)  # 4 °F: up from medium to high
    assert (token, latch.rung, latch.held) == ("high", HIGH, False)
    latch, token = step(replace(driving(), rung=MIDDLE), "medium", act, 2.7)
    assert (token, latch.rung) == ("middle", MIDDLE)  # 2.7 is above middle's 2.5 down edge
    latch, token = step(replace(driving(), rung=None), "medium", act, 1.2)
    assert (token, latch.rung) == ("low", LOW)  # none kept: up from the bottom rung


def test_the_echo_memory_is_not_rolled_by_the_step() -> None:
    latch, token = step(driving(), "medium", MODE_COOL, 6.0)
    assert token == "high"
    assert memory(latch) == ("medium", "low", [])


def test_a_rung_the_head_already_shows_is_not_written_and_is_kept() -> None:
    latch, token = step(driving(), "medium", MODE_COOL, 2.2)
    assert (token, latch.rung) == (None, MEDIUM)


# Replaces base's test_a_rung_the_head_doesnt_list_is_not_written_but_is_kept (#184): there a
# head without high, 6 °F off, kept rung 4 and was written nothing, so it stayed on its own auto
# or on whatever slower speed it had. Boost's rule is a speed for the room's distance; every
# rung of a head's ladder is a speed it lists, so it gets its fastest one.
QUIET_MEDIUM = FanLadder(FAN_AUTO, ("quiet", "medium"), (2.0,), (1.5,))


def test_a_head_without_high_gets_its_fastest_speed_far_off_target() -> None:
    limits = replace(LIMITS, ladder=QUIET_MEDIUM)
    latch, token = step(FanLatch(echo=FanEchoState(FAN_AUTO, FAN_AUTO), held=False), FAN_AUTO, MODE_COOL, 6.0, limits)
    assert (token, latch.rung) == ("medium", 1)
    latch, token = step(FanLatch(echo=FanEchoState("quiet", FAN_AUTO), held=False, rung=0), "quiet", MODE_COOL, 6.0, limits)
    assert (token, latch.rung) == ("medium", 1)


def test_a_rung_kept_past_a_shorter_ladder_steps_from_its_top() -> None:
    """A rung kept from a longer ladder (the head's list changed) is read as the top, never past it."""
    latch, token = step(driving(), "medium", MODE_COOL, 1.6, replace(LIMITS, ladder=QUIET_MEDIUM))
    assert (token, latch.rung) == (None, 1)  # 1.6 is above medium's 1.5 down edge
    latch, token = step(driving(), "medium", MODE_COOL, 1.2, replace(LIMITS, ladder=QUIET_MEDIUM))
    assert (token, latch.rung) == ("quiet", 0)


def test_a_head_with_auto_and_no_speed_keeps_its_fan_but_is_handed_back() -> None:
    limits = replace(LIMITS, ladder=FanLadder(FAN_AUTO, (), (), ()))
    latch = FanLatch(echo=FanEchoState(FAN_AUTO, FAN_AUTO), held=False)
    assert step(latch, FAN_AUTO, MODE_COOL, 6.0, limits) == (replace(latch, rung=None), None)
    assert step(latch, "turbo", MODE_COOL, 6.0, limits)[0].held is True  # a pick still holds
    assert step(replace(latch, echo=FanEchoState("x", "x")), "x", MODE_FAN_ONLY, 0.0, limits)[1] == FAN_AUTO


@pytest.mark.parametrize("count", [9, 10, 12])
def test_a_head_with_many_numbered_speeds_comes_back_down_to_its_slowest(count) -> None:
    """Boost stepped a many-speed head up to "2"; the room is then 0.1 °F off. That is under
    every band, so the head goes back to "1". The ladder is built by fan_ladder from the head's
    list, as FanHold builds it."""
    modes = ["auto", *(str(n) for n in range(1, count + 1))]
    limits = replace(LIMITS, ladder=fan_ladder(
        modes, up_at=LADDER.up_at, down_at=LADDER.down_at, ceiling="high",
    ))
    latch = FanLatch(echo=FanEchoState("2", "1"), held=False, rung=1)
    latch, token = step(latch, "2", MODE_COOL, 0.1, limits)
    assert (token, latch.rung) == ("1", 0)


@pytest.mark.parametrize(("delta", "rung"), [(6.0, MIDDLE), (0.2, LOW)])
def test_one_rung_moves_at_most_one_speed(delta, rung) -> None:
    """From medium, 6 °F off is high and 0.2 °F is quiet; one speed at a time stops a step short."""
    latch, token = fan_step(driving(), "medium", MODE_COOL, delta, limits=LIMITS, one_rung=True)
    assert (token, latch.rung) == (LADDER.rungs[rung], rung)


# -- a cloud batch's step ------------------------------------------------------


def test_a_cloud_step_due_carries_one_speed_and_keeps_the_rung_for_sent() -> None:
    latch, token, wait = cloud_fan_step(driving(), "medium", MODE_COOL, 6.0, limits=LIMITS, since=300.0)
    assert (token, wait) == ("middle", None)
    assert latch.rung == MEDIUM  # counted once the batch goes out


def test_a_cloud_step_not_yet_due_carries_nothing_and_says_when() -> None:
    latch, token, wait = cloud_fan_step(driving(), "medium", MODE_COOL, 6.0, limits=LIMITS, since=120.0)
    assert (token, wait) == (None, 180.0)
    assert latch.rung == MEDIUM


FOUR = FanLadder(FAN_AUTO, ("quiet", "low", "medium", "high"), (1.0, 2.0, 4.0), (0.5, 1.5, 3.5))


@pytest.mark.parametrize(("latch", "shown", "kept"), [
    # A start: MXZ had the head on medium, its own write. The rung is read from the head.
    (restored(FanLatch(echo=FanEchoState()), False, last="medium", prior="low", preceding=(), on_pending=False),
     "medium", 2),
    # A Fan auto on given with no speed showing adopts the first speed, from the top.
    (restored(FanLatch(echo=FanEchoState()), False, last=None, prior=None, preceding=(), on_pending=True),
     "low", 3),
], ids=["restart_on_medium", "fan_auto_on_waiting"])
def test_a_cloud_step_held_back_keeps_the_rung_its_first_read_found(latch, shown, kept) -> None:
    """6 °F off, a start counts as a step, so the first read is held back. The rung that read
    found stays, and the step five minutes later goes up from it: never down to low, and
    never stuck on the speed the head shows."""
    limits = replace(LIMITS, ladder=FOUR)
    latch, token, wait = cloud_fan_step(latch, shown, MODE_COOL, 6.0, limits=limits, since=90.0)
    assert (token, wait, latch.rung, latch.held) == (None, 210.0, kept, False)
    _, token, wait = cloud_fan_step(latch, shown, MODE_COOL, 6.0, limits=limits, since=300.0)
    assert (token, wait) == ("high", None)


def test_a_cloud_step_passes_no_speed_the_head_lacks() -> None:
    """From medium on a head without middle, the next speed is high, at once."""
    ladder = FanLadder(FAN_AUTO, ("quiet", "low", "medium", "high"), (1.0, 2.0, 4.0), (0.5, 1.5, 3.5))
    _, token, wait = cloud_fan_step(driving(), "medium", MODE_COOL, 6.0, limits=replace(LIMITS, ladder=ladder), since=300.0)
    assert (token, wait) == ("high", None)


@pytest.mark.parametrize(("observed", "act", "token"), [
    ("medium", MODE_FAN_ONLY, FAN_AUTO), (FAN_AUTO, MODE_FAN_ONLY, None), ("medium", MODE_OFF, None),
])
def test_a_cloud_hand_back_or_off_is_not_rate_limited(observed, act, token) -> None:
    latch, sent, wait = cloud_fan_step(driving(), observed, act, 0.0, limits=LIMITS, since=0.0)
    assert (sent, wait, latch.rung) == (token, None, None)


def test_a_cloud_head_held_carries_nothing() -> None:
    latch, token, wait = cloud_fan_step(driving(), "quiet", MODE_COOL, 6.0, limits=LIMITS, since=300.0)
    assert (token, wait, latch.held) == (None, None, True)


@pytest.mark.parametrize(
    ("act", "limits"),
    [(MODE_FAN_ONLY, LIMITS), (MODE_COOL, replace(LIMITS, eco_idle=True)),
     (MODE_OFF, replace(LIMITS, eco_idle=True))],
    ids=["fan_only", "eco_idle_cool", "eco_idle_off"],
)
def test_fan_only_or_eco_idle_hands_back_to_auto_and_drops_the_rung(act, limits) -> None:
    latch, token = step(driving(), "medium", act, 6.0, limits=limits)
    assert (token, latch.rung) == (FAN_AUTO, None)


def test_auto_already_showing_is_not_written_again() -> None:
    latch, token = step(driving(), FAN_AUTO, MODE_FAN_ONLY, 0.0)
    assert (token, latch.rung, latch.held) == (None, None, False)


def test_off_drops_the_rung_and_writes_nothing() -> None:
    latch, token = step(driving(), "medium", MODE_OFF, 6.0)
    assert (token, latch.rung) == (None, None)


def test_a_step_never_changes_the_latch_it_was_given() -> None:
    latch = driving()
    before = (memory(latch), latch.held, latch.rung)
    step(latch, "medium", MODE_COOL, 6.0)
    assert (memory(latch), latch.held, latch.rung) == before


# -- what a stop saves ---------------------------------------------------------


@pytest.mark.parametrize(
    ("held", "restored", "holds"),
    [(None, None, False), (False, None, False), (True, None, True),
     (False, True, True), (True, False, False), (None, True, True)],
)
def test_a_start_truth_not_yet_read_wins_over_the_latch(held, restored, holds) -> None:
    latch = FanLatch(echo=FanEchoState(), held=held, restored=restored)
    assert latch.holds is holds
    assert fan_record(latch, None, LADDER).held is holds


def test_the_record_carries_the_last_two_and_a_waiting_fan_auto_on() -> None:
    latch = replace(driving(), on_pending=True)
    record = fan_record(latch, "medium", LADDER)
    assert (record.held, record.last, record.prior, record.on_pending, record.preceding) == (
        False, "medium", "low", True, ()
    )


def test_the_older_writes_are_kept_in_order_without_the_last_two_or_a_leading_auto() -> None:
    latch = driving("low", "medium", (FAN_AUTO, "high", "medium", "low"))
    assert fan_record(latch, "high", LADDER).preceding == ("high",)
    assert fan_record(latch, None, LADDER).preceding == ("high",)


def test_a_later_auto_is_kept_only_the_leading_one_goes() -> None:
    latch = driving("low", "medium", (FAN_AUTO, "high", FAN_AUTO, "medium", "low"))
    assert fan_record(latch, "high", LADDER).preceding == ("high", FAN_AUTO)


def test_a_head_showing_the_last_write_with_nothing_older_saves_no_older_writes() -> None:
    latch = driving("medium", "low", ("low", "medium"))
    assert fan_record(latch, "medium", LADDER).preceding == ()
    # Showing something else, the same memory keeps its order (here nothing is left after
    # the last two are taken off).
    assert fan_record(latch, "low", LADDER).preceding == ()
    latch = driving("medium", "low", ("medium", "low", "medium"))
    assert fan_record(latch, "medium", LADDER).preceding == ()
    assert fan_record(latch, "low", LADDER).preceding == ("medium",)


def test_a_start_with_no_memory_saves_no_older_writes() -> None:
    assert fan_record(fresh(), None, LADDER).preceding == ()
    assert fan_record(fresh(), "high", LADDER).preceding == ()


# -- a start after the limits changed: the record says which speeds were MXZ's own --------------
#
# A Configure save reloads the entry, so a start can read a memory written on wider limits than
# the head's ladder has now. The record carries which remembered speeds MXZ could have written
# when they were remembered (``own_speeds``), and the start reads the memory on those.

FULL = fan_ladder(
    ["auto", "quiet", "low", "medium", "middle", "high"],
    up_at=LADDER.up_at, down_at=LADDER.down_at, ceiling="high",
)


def limited(floor: str | None = None, top: str | None = None) -> FanLimits:
    """The full head with a room's own limits."""
    return replace(LIMITS, ladder=fan_ladder(
        ["auto", "quiet", "low", "medium", "middle", "high"],
        up_at=LADDER.up_at, down_at=LADDER.down_at, ceiling="high", floor=floor, top=top,
    ))


@pytest.mark.parametrize(("observed", "limits", "rung", "sent"), [
    ("high", limited(top="medium"), MEDIUM, "medium"),  # the fastest dropped below it
    ("low", limited(floor="medium"), 0, "medium"),  # the slowest rose above it
])
def test_mxzs_own_speed_outside_new_limits_is_its_own_and_boost_moves_inside(
    observed: str, limits: FanLimits, rung: int, sent: str
) -> None:
    latch = restored(
        fresh(), False, last=observed, prior=FAN_AUTO, preceding=(), on_pending=False,
        own_speeds=(observed,),
    )
    latch, token = fan_step(latch, observed, MODE_COOL, 6.0 if observed == "high" else 1.2, limits=limits)
    assert latch.held is False
    assert latch.rung == rung
    assert token == sent


def test_the_same_record_without_own_speeds_is_read_on_todays_ladder_and_holds() -> None:
    """A record from before the field: the read is today's, so MXZ's high reads as a pick (the
    reason the field exists)."""
    latch = restored(fresh(), False, last="high", prior=FAN_AUTO, preceding=(), on_pending=False)
    latch, token = fan_step(latch, "high", MODE_COOL, 6.0, limits=limited(top="medium"))
    assert latch.held is True
    assert token is None


def test_a_speed_the_record_doesnt_list_as_own_holds_even_on_wider_limits_now() -> None:
    """S11b on the record's own speeds: a pick a Fan auto on adopted above the old fastest stays
    a pick after a start, even if the limits now include it."""
    latch = restored(
        fresh(), False, last="medium", prior="high", preceding=(), on_pending=False, own_speeds=("medium",),
    )
    latch = observe_fan(latch, "high", MODE_COOL, 9.0, LIMITS)
    assert latch.held is True
    assert memory(latch) == ("high", "high", [])


def test_a_speed_boost_never_writes_holds_whatever_the_record_says() -> None:
    latch = restored(
        fresh(), False, last="powerful", prior="high", preceding=(), on_pending=False, own_speeds=("high",),
    )
    latch = observe_fan(latch, FAN_AUTO, MODE_COOL, 9.0, LIMITS)
    assert memory(latch) == (FAN_AUTO, "high", [])
    assert observe_fan(latch, "powerful", MODE_COOL, 9.0, LIMITS).held is True


def test_reading_on_own_speeds_keeps_them_and_needs_no_ladder() -> None:
    latch = restored(
        fresh(), False, last="high", prior="middle", preceding=("quiet", "turbo"), on_pending=False,
        own_speeds=("quiet", "high"),
    )
    read = read_saved(latch, NO_LADDER)
    assert memory(read) == ("high", FAN_AUTO, ["quiet", FAN_AUTO, "high"])
    assert read.unread is False
    assert read.echo.own_speeds == ("quiet", "high")


def test_a_reconcile_without_a_read_still_judges_a_remembered_speed_on_the_records_speeds() -> None:
    echo = FanEchoState("high", "medium", own_speeds=("medium",))
    assert observe_fan(pending(False, echo), "high", MODE_COOL, 9.0, LIMITS).held is True
    echo = FanEchoState("high", "medium", own_speeds=("medium", "high"))
    assert observe_fan(pending(False, echo), "high", MODE_COOL, 9.0, limited(top="medium")).held is False


# -- what the record says of its own speeds -------------------------------------------------------


def test_the_record_lists_the_remembered_speeds_boost_may_write_now() -> None:
    latch = driving("medium", "low", ("high", "low", "medium"))
    assert fan_record(latch, "medium", FULL).own_speeds == ("high", "low", "medium")
    assert fan_record(latch, "medium", limited(top="medium").ladder).own_speeds == ("low", "medium")
    latch = driving("medium", FAN_AUTO)
    assert fan_record(latch, "medium", FULL).own_speeds == ("medium",)  # auto is never listed


def test_a_record_with_no_memory_to_carry_says_nothing() -> None:
    assert fan_record(fresh(), "high", FULL).own_speeds is None
    held = FanLatch(echo=FanEchoState("high", "high"), held=True)
    assert fan_record(held, "high", FULL).own_speeds is None
    assert fan_record(driving(), "medium", NO_LADDER).own_speeds is None  # a head listing no speed


def test_a_starts_record_carries_on_what_it_said_until_the_memory_leaves_it() -> None:
    """Read at a start on wider limits than now: high stays MXZ's own while the memory holds it,
    so a second start before the head moves reads it the same way."""
    latch = restored(
        fresh(), False, last="high", prior=FAN_AUTO, preceding=(), on_pending=False, own_speeds=("high",),
    )
    narrow = limited(top="medium")
    assert fan_record(latch, "high", narrow.ladder).own_speeds == ("high",)  # unread: as it said
    latch, token = fan_step(latch, "high", MODE_COOL, 6.0, limits=narrow)
    assert token == "medium"
    latch = latch.sent(token)
    assert fan_record(latch, "high", narrow.ladder).own_speeds == ("high", "medium")
    for token in ("low", "medium"):
        latch = latch.sent(token)
        latch.caught_up(token)
    assert fan_record(latch, "medium", narrow.ladder).own_speeds == ("low", "medium")  # high is gone


def test_an_earlier_releases_record_still_unread_says_nothing() -> None:
    latch = restored(fresh(), False, last="high", prior="medium", preceding=(), on_pending=False)
    assert fan_record(latch, "high", FULL).own_speeds is None


def test_a_new_baseline_drops_what_the_start_said() -> None:
    """A person's high, handed back with Fan auto on after the start, is judged on today's limits."""
    latch = restored(
        fresh(), False, last="high", prior=FAN_AUTO, preceding=(), on_pending=False, own_speeds=("high",),
    )
    narrow = limited(top="medium").ladder
    latch, acted = fan_auto(latch, "high", True, narrow)
    assert acted is True
    assert latch.echo.own_speeds is None
    assert fan_record(latch, "high", narrow).own_speeds == ()


def test_own_speeds_ride_the_stored_record() -> None:
    record = FanRecord(False, "high", "medium", own_speeds=("medium", "high"))
    assert record.as_dict()["own_fan_speeds"] == ["medium", "high"]
    assert FanRecord.from_dict(record.as_dict()) == record
    assert "own_fan_speeds" not in FanRecord(False, "high", "medium").as_dict()
    for stored in (None, "high", ["high", 3], {"high": True}):
        data = {**record.as_dict(), "own_fan_speeds": stored}
        assert FanRecord.from_dict(data).own_speeds is None  # nothing said, not a different answer


def test_a_cloud_head_above_the_new_fastest_steps_to_it_not_up_from_the_bottom() -> None:
    """One speed at a time: from MXZ's high, above a new fastest of medium, the next is medium."""
    latch = restored(
        fresh(), False, last="high", prior=FAN_AUTO, preceding=(), on_pending=False, own_speeds=("high",),
    )
    latch, token, wait = cloud_fan_step(
        latch, "high", MODE_COOL, 6.0, limits=limited(top="medium"), since=10_000.0,
    )
    assert (latch.held, latch.rung, token, wait) == (False, MEDIUM, "medium", None)


@pytest.mark.parametrize("start", [FanEchoState(), FanEchoState(FAN_AUTO, FAN_AUTO)], ids=["empty", "auto"])
def test_a_lagging_cloud_head_owns_older_writes_after_caught_up(start: FanEchoState) -> None:
    """Overlapping cloud fan sends stay owned after caught_up, across recomputes and restarts,
    until a later write passes them."""
    latch = FanLatch(echo=start, cloud=True, held=False, rung=LOW)
    for token in ("low", "medium", "high"):
        latch = latch.sent(token)
    assert latch.other_speeds() == ["low"]

    # First report of the oldest unconfirmed write ("low"): caught_up runs before observe_fan.
    latch.caught_up("low")
    assert latch.own("low")
    stepped, token, wait = cloud_fan_step(latch, "low", MODE_COOL, 5.0, limits=LIMITS, since=10_000.0)
    assert stepped.held is False
    assert token == "medium"
    assert wait is None
    assert fan_read(latch, "low", MODE_OFF, 0.0, limits=LIMITS).held is False

    # Recompute after confirm_wait closes while head still shows "low".
    latch.caught_up("low")
    stepped2, token2, wait2 = cloud_fan_step(latch, "low", MODE_COOL, 5.0, limits=LIMITS, since=10_000.0)
    assert stepped2.held is False
    assert token2 == "medium"
    assert wait2 is None

    # Restart while head still shows "low" (even if limits narrow before the reload).
    saved = fan_record(latch, "low", FULL)
    assert saved.preceding == ("low",)
    assert saved.own_speeds == ("low", "medium", "high")
    restarted = restored(
        FanLatch(cloud=True), saved.held,
        last=saved.last, prior=saved.prior, preceding=saved.preceding,
        on_pending=saved.on_pending, own_speeds=saved.own_speeds,
        picked=saved.picked, queue=saved.queue, upgrade=saved.upgrade,
    )
    restarted.caught_up("low")
    reconciled, token3, _wait3 = cloud_fan_step(
        restarted, "low", MODE_COOL, 5.0, limits=limited(floor="medium"), since=10_000.0,
    )
    assert reconciled.held is False
    assert reconciled.rung == 0
    assert token3 == "middle"

    # Once the head catches up to "high", "low" is passed for good and a pick of "low" holds.
    latch.caught_up("high")
    assert latch.other_speeds() == []
    assert not latch.own("low")
    latch.caught_up("low")
    assert observe_fan(latch, "low", MODE_COOL, 5.0, LIMITS).held is True


def test_a_cloud_rebase_drops_older_echo_tolerance() -> None:
    """A new baseline (hold or Fan auto ON) drops older cloud echo tolerance while keeping unshown."""
    latch = FanLatch(echo=FanEchoState(FAN_AUTO, FAN_AUTO), cloud=True, held=False, rung=LOW)
    for token in ("low", "medium", "high"):
        latch = latch.sent(token)
    held = hold_at(latch, "quiet")
    assert held.other_speeds() == []
    assert not held.own("low")
    assert tuple(held.reports.unshown) == ("low", "medium", "high")
    handed, acted = fan_auto(held, "quiet", True, LADDER)
    assert acted is True
    assert not handed.own("low")
    assert observe_fan(handed, "low", MODE_COOL, 5.0, LIMITS).held is True
