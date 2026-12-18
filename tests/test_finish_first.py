"""A running room finishes before an opposite call takes the mode, with a starvation cap.

planner.decide and logic.arbitrate called directly: no Home Assistant. Each expectation is
worked out from the rule it states, not read back from the code:

- A room whose run in the shared mode was under way going into a compute, and goes on, is
  running. While one is, an ordinary call for the other mode (any room order, any Comfort
  priority) does not take the shared mode until the run ends at its target.
- The waiting call cuts in once it has waited the wait cap (counted while finish-first is what
  keeps it out), once a waiting room is the distance cap from its own target (twice the Mode
  switch threshold when not set), or at once for a heat-anyway or cool-anyway call. Cutting in
  hands the decision back to the arbitration as it was, the mode-change hold included.
- A freeze floor, an overheat ceiling and a Safety priority room take the mode from a running
  room at once.

Rooms here call past 3 °F off target (the default Mode switch threshold), start a run past
1 °F (the default Allowed drift) and run to their target. Every room and value is invented.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from custom_components.mxz_coordinator.const import (
    DEMAND_NEUTRAL,
    ENGAGE_SATISFIED,
    MODE_COOL,
    MODE_HEAT,
    MODE_OFF,
)
from custom_components.mxz_coordinator.logic import (
    PRIORITY_DEMAND,
    PRIORITY_FLOOR_HEAT,
    PRIORITY_SAFETY,
    PRIORITY_VOTE,
    Demand,
    arbitrate,
)
from custom_components.mxz_coordinator.planner import (
    CallLimits,
    Decision,
    FinishWait,
    RoomInput,
    Shared,
    decide,
    finish_left,
    runs_on,
    track_wait,
)
from custom_components.mxz_coordinator.timing import dwell_delay
from tests.clocks import time_approx

LIMITS = CallLimits(
    eco=False, eco_cool_max=85.0, eco_heat_min=55.0,
    heat_lockout=False, heat_lockout_floor=60.0,
    cool_lockout=False, cool_lockout_ceiling=80.0,
)
# Shared mode cool since long ago (no change on record): nothing holds a change back.
SHARED = Shared(
    limits=LIMITS, demand_threshold=3.0, mode=MODE_COOL, elapsed=None, hold=600.0,
    resting=None, by_votes=False, resume=True, accept_head_changes=True,
)
WAIT = 30 * 60.0  # the default wait cap, seconds


def room(slug: str, temp: float = 70.0, **changes) -> RoomInput:
    """An enabled room at 70 °F, target 70, its head off."""
    base = RoomInput(
        slug=slug, enabled=True, temp=temp, sensor_ok=True, target=70.0,
        heat_target=70.0, cool_target=70.0, heat_drift=1.0, cool_drift=1.0,
        head=MODE_OFF, paused=False, dry=False, floor=None, safety=False,
        vote=None, holds=True, boost=0.0,
    )
    return replace(base, **changes)


class House:
    """Computes in a row, carrying the engage latch and the shared mode as the coordinator does."""

    def __init__(self, shared: Shared = SHARED, slugs: tuple[str, ...] = ("studio", "den")) -> None:
        self.shared = shared
        self.latch: dict[str, str] = dict.fromkeys(slugs, "")

    def decide(self, rooms: list[RoomInput], **shared) -> Decision:
        decision = decide(rooms, replace(self.shared, **shared), self.latch, {})
        self.latch = decision.latch
        self.shared = replace(self.shared, mode=decision.state)
        return decision


def _studio_runs(house: House, **studio) -> Decision:
    """Studio, first in the room order, calls cool and starts its run; Den is at target."""
    decision = house.decide([room("studio", 76.0, **studio), room("den", 70.0)])
    assert decision.state == MODE_COOL
    assert decision.rooms[0].engage == MODE_COOL
    return decision


# --- the report: Studio is left 2.9 °F short so Den can heat ------------------------------

def test_a_running_room_finishes_before_an_opposite_call_takes_the_mode() -> None:
    """Studio runs cool and is back inside the threshold (72.9 °F, not calling); Den calls heat.
    Studio keeps cool until it reaches 70, and only then does Den get heat."""
    house = House()
    _studio_runs(house)
    for studio in (72.9, 71.5, 70.1):
        decision = house.decide([room("studio", studio), room("den", 66.5)])
        assert decision.state == MODE_COOL, studio
        assert [r.demand for r in decision.rooms] == [DEMAND_NEUTRAL, MODE_HEAT]
        assert decision.rooms[0].engage == MODE_COOL
        assert decision.waiting and decision.waiting_rooms == frozenset({"den"})
        assert decision.waiting_for == ("studio",)
    done = house.decide([room("studio", 70.0), room("den", 66.5)])
    assert done.rooms[0].engage == ENGAGE_SATISFIED
    assert done.state == MODE_HEAT
    assert not done.waiting and done.waiting_rooms == frozenset() and done.waiting_for == ()


def test_room_order_does_not_cut_into_a_run_either() -> None:
    """Den is first in the room order this time. It calls heat while Studio's cool run is under
    way and Studio still calls: it waits for the run all the same."""
    house = House(slugs=("den", "studio"))
    first = house.decide([room("den", 70.0), room("studio", 77.0)])
    assert first.state == MODE_COOL
    decision = house.decide([room("den", 66.0), room("studio", 75.0)])
    assert decision.state == MODE_COOL
    assert decision.waiting and decision.waiting_for == ("studio",)


def test_a_fresh_standoff_still_goes_by_room_order() -> None:
    """No run under way: Den, first in the order, calls heat in the same compute Studio calls
    cool. Den wins, as before: a run that would only start now is not a run under way."""
    house = House(slugs=("den", "studio"))
    decision = house.decide([room("den", 66.0), room("studio", 76.0)])
    assert decision.state == MODE_HEAT
    assert not decision.waiting


def test_the_run_must_go_on_to_count() -> None:
    """A room whose cool run ends this compute (it reached 70) is not running: Den gets heat in
    that compute."""
    house = House()
    _studio_runs(house)
    decision = house.decide([room("studio", 69.9), room("den", 66.0)])
    assert decision.rooms[0].engage == ENGAGE_SATISFIED
    assert decision.state == MODE_HEAT


@pytest.mark.parametrize(
    ("prior", "engage", "current", "running"),
    [
        (MODE_COOL, MODE_COOL, MODE_COOL, True),
        ("", MODE_COOL, MODE_COOL, False),  # starts now: not under way
        (MODE_COOL, ENGAGE_SATISFIED, MODE_COOL, False),  # reached its target
        (MODE_HEAT, MODE_HEAT, MODE_COOL, False),  # engaged in the other mode: parked
        (MODE_COOL, MODE_OFF, MODE_COOL, False),  # turned off
    ],
)
def test_runs_on(prior: str, engage: str, current: str, running: bool) -> None:
    assert runs_on(prior, engage, current) is running


# --- no regression ------------------------------------------------------------------------

def test_a_run_with_no_opposite_caller_goes_to_target_exactly_as_before() -> None:
    """Studio alone: it calls, runs, stops calling inside the threshold, runs on to 70, then
    coasts. The mode stays cool throughout, and nothing waits."""
    house = House()
    seen = []
    for studio in (76.0, 72.9, 71.0, 70.2, 70.0, 70.5):
        decision = house.decide([room("studio", studio), room("den", 70.0)])
        seen.append((decision.state, decision.rooms[0].demand, decision.rooms[0].engage))
        assert not decision.waiting
    assert seen == [
        (MODE_COOL, MODE_COOL, MODE_COOL),
        (MODE_COOL, DEMAND_NEUTRAL, MODE_COOL),
        (MODE_COOL, DEMAND_NEUTRAL, MODE_COOL),
        (MODE_COOL, DEMAND_NEUTRAL, MODE_COOL),
        (MODE_COOL, DEMAND_NEUTRAL, ENGAGE_SATISFIED),
        (MODE_COOL, DEMAND_NEUTRAL, ENGAGE_SATISFIED),
    ]


def test_two_rooms_running_in_the_same_mode_both_finish_first() -> None:
    """Studio and Loft both cool. Den's heat waits until the last of the two runs ends."""
    house = House(slugs=("studio", "loft", "den"))
    house.decide([room("studio", 76.0), room("loft", 75.0), room("den", 70.0)])
    decision = house.decide([room("studio", 72.0), room("loft", 70.0), room("den", 66.0)])
    assert decision.rooms[1].engage == ENGAGE_SATISFIED
    assert decision.state == MODE_COOL and decision.waiting_for == ("studio",)
    house2 = House(slugs=("studio", "loft", "den"))
    house2.decide([room("studio", 76.0), room("loft", 75.0), room("den", 70.0)])
    both = house2.decide([room("studio", 72.0), room("loft", 71.0), room("den", 66.0)])
    assert both.state == MODE_COOL and both.waiting_for == ("studio", "loft")
    done = house2.decide([room("studio", 70.0), room("loft", 70.0), room("den", 66.0)])
    assert done.state == MODE_HEAT


def test_a_room_run_from_its_own_remote_never_counts_as_running() -> None:
    """A disabled room run from its own remote, its head cooling (a cool vote), is not running:
    Den's heat call takes the mode from it at once, as before."""
    house = House(slugs=("studio", "den"))
    hands_off = room("studio", 74.0, enabled=False, vote=MODE_COOL, head=MODE_COOL)
    decision = house.decide([hands_off, room("den", 70.0)])
    assert decision.state == MODE_COOL
    decision = house.decide([hands_off, room("den", 66.0)])
    assert decision.state == MODE_HEAT and not decision.waiting


def test_a_room_left_on_at_target_never_counts_as_running() -> None:
    """A room left on at target, its head cooling by its own thermostat, has no run of MXZ's:
    Den's heat call takes the mode, as before."""
    house = House()
    left = room("studio", 70.4, leave_alone=True, head=MODE_COOL, action="cooling")
    decision = house.decide([left, room("den", 70.0)], drives=True)
    assert decision.rooms[0].engage == ENGAGE_SATISFIED
    decision = house.decide([left, room("den", 66.0)], drives=True)
    assert decision.state == MODE_HEAT and not decision.waiting


# --- the starvation cap -------------------------------------------------------------------

def _waiting_house() -> House:
    house = House()
    _studio_runs(house)
    assert house.decide([room("studio", 72.5), room("den", 66.0)]).waiting
    return house


def test_the_time_cap_lets_the_waiting_call_in() -> None:
    """Inside the wait cap Den waits; at the cap it cuts in and gets heat."""
    house = _waiting_house()
    rooms = [room("studio", 72.0), room("den", 66.0)]
    for waited in (0.0, WAIT / 2, WAIT - 1):
        decision = decide(rooms, replace(house.shared, waited=waited), house.latch, {})
        assert decision.state == MODE_COOL, waited
        assert decision.waiting and not decision.cut_in
    capped = decide(rooms, replace(house.shared, waited=WAIT), house.latch, {})
    assert capped.state == MODE_HEAT
    assert capped.cut_in and capped.waiting


def test_the_time_cap_follows_its_setting_and_zero_lets_the_call_in_at_once() -> None:
    house = _waiting_house()
    rooms = [room("studio", 72.0), room("den", 66.0)]
    shorter = replace(house.shared, finish_wait=300.0)
    assert decide(rooms, replace(shorter, waited=299.0), house.latch, {}).state == MODE_COOL
    assert decide(rooms, replace(shorter, waited=300.0), house.latch, {}).state == MODE_HEAT
    off = replace(house.shared, finish_wait=0.0)
    assert decide(rooms, off, house.latch, {}).state == MODE_HEAT


def test_a_capped_call_still_waits_out_the_mode_change_hold() -> None:
    """Past the cap, but the last mode change was 100 s ago: the minimum time between mode
    switches still holds, and the hold, not finish-first, is what keeps cool (no wait counts)."""
    house = _waiting_house()
    rooms = [room("studio", 72.0), room("den", 66.0)]
    held = decide(rooms, replace(house.shared, waited=WAIT * 2, elapsed=100.0), house.latch, {})
    assert held.state == MODE_COOL and not held.allowed
    assert not held.waiting
    over = decide(rooms, replace(house.shared, waited=WAIT * 2, elapsed=600.0), house.latch, {})
    assert over.state == MODE_HEAT


def test_the_distance_cap_is_twice_the_threshold_from_the_waiting_rooms_own_target() -> None:
    """Den waits 5.9 °F under its target and cuts in at 6 °F under (twice the 3 °F threshold)."""
    house = _waiting_house()
    assert decide([room("studio", 72.0), room("den", 64.1)], house.shared, house.latch, {}).state == MODE_COOL
    far = decide([room("studio", 72.0), room("den", 64.0)], house.shared, house.latch, {})
    assert far.state == MODE_HEAT and far.cut_in


def test_the_distance_cap_follows_its_setting_and_the_threshold() -> None:
    house = _waiting_house()
    set_4 = replace(house.shared, finish_distance=4.0)
    assert decide([room("studio", 72.0), room("den", 66.1)], set_4, house.latch, {}).state == MODE_COOL
    assert decide([room("studio", 72.0), room("den", 66.0)], set_4, house.latch, {}).state == MODE_HEAT
    # Not set: twice a 2 °F threshold is 4 °F.
    narrow = replace(house.shared, demand_threshold=2.0)
    assert decide([room("studio", 71.0), room("den", 66.1)], narrow, house.latch, {}).state == MODE_COOL
    assert decide([room("studio", 71.0), room("den", 66.0)], narrow, house.latch, {}).state == MODE_HEAT


def test_a_heat_anyway_call_cuts_in_at_once() -> None:
    """Heat is locked out for the season; Den drops under Heat anyway below (60 °F), so it calls
    heat. That call takes the mode from Studio's run at once, however far the distance cap."""
    house = House(replace(SHARED, limits=replace(LIMITS, heat_lockout=True)))
    _studio_runs(house)
    rooms = [room("studio", 72.0), room("den", 59.5)]
    decision = decide(rooms, replace(house.shared, finish_distance=50.0), house.latch, {})
    assert decision.state == MODE_HEAT and decision.cut_in


def test_a_cool_anyway_call_cuts_in_at_once() -> None:
    house = House(replace(SHARED, mode=MODE_HEAT, limits=replace(LIMITS, cool_lockout=True)))
    house.decide([room("studio", 64.0), room("den", 70.0)])
    rooms = [room("studio", 68.0), room("den", 80.5)]
    decision = decide(rooms, replace(house.shared, finish_distance=50.0), house.latch, {})
    assert decision.state == MODE_COOL and decision.cut_in


@pytest.mark.parametrize("lockout", [False, True])
def test_an_eco_call_waits_like_any_call_whatever_the_lockouts(lockout: bool) -> None:
    """With Eco idle on, the Eco limits decide a call and the season lockouts don't, so an Eco
    heat call is not a heat-anyway call even with heat locked out. Studio runs cool over the
    Eco cool limit (85 °F). Den, first in the room order, drops under the Eco heat limit
    (55 °F), 4 °F under its own target of 58: inside the distance cap, so it waits for
    Studio's run, lockout or not."""
    limits = replace(LIMITS, eco=True, heat_lockout=lockout)
    house = House(replace(SHARED, limits=limits), slugs=("den", "studio"))
    den = {"target": 58.0, "heat_target": 58.0, "cool_target": 58.0}
    started = house.decide([room("den", 58.0, **den), room("studio", 86.0)])
    assert started.state == MODE_COOL and started.rooms[1].engage == MODE_COOL
    decision = house.decide([room("den", 54.0, **den), room("studio", 86.0)])
    assert decision.rooms[0].demand == MODE_HEAT
    assert decision.state == MODE_COOL and not decision.cut_in
    assert decision.waiting and decision.waiting_for == ("studio",)


# --- the wait clock -----------------------------------------------------------------------

def test_the_wait_clock_starts_runs_and_clears() -> None:
    started = track_wait(None, waiting=True, standing=True, rooms=("studio",), mode=MODE_COOL, clock=100.0, wall=5000.0)
    assert started == FinishWait(mode=MODE_COOL, since=time_approx(100.0), wall=time_approx(5000.0), rooms=("studio",))
    assert track_wait(
        started, waiting=True, standing=True, rooms=("studio",), mode=MODE_COOL, clock=900.0, wall=5800.0,
    ) is started
    assert track_wait(
        started, waiting=False, standing=False, rooms=(), mode=MODE_COOL, clock=900.0, wall=5800.0,
    ) is None
    assert started.waited(MODE_COOL, 700.0) == time_approx(600.0)


def test_the_wait_clock_goes_on_while_the_call_stands_against_the_run() -> None:
    """Once a run has kept the call out, the clock goes on while the call stands and a run is
    under way, also in a compute where room order alone keeps the call out (the running room's
    own call came back). It does not start on a call that only stands: it starts when the run
    first keeps the call out."""
    started = FinishWait(mode=MODE_COOL, since=100.0, wall=5000.0, rooms=("studio",))
    assert track_wait(
        started, waiting=False, standing=True, rooms=("studio",), mode=MODE_COOL, clock=1800.0, wall=6700.0,
    ) is started
    assert track_wait(
        None, waiting=False, standing=True, rooms=("studio",), mode=MODE_COOL, clock=1800.0, wall=6700.0,
    ) is None
    # A wait in another mode is over, standing or not.
    assert track_wait(
        started, waiting=False, standing=True, rooms=("studio",), mode=MODE_HEAT, clock=1800.0, wall=6700.0,
    ) is None


def test_a_call_stands_against_a_run_until_the_call_or_the_run_ends() -> None:
    """``standing``: an ordinary call for the other mode and a run under way, whatever keeps
    the call out. Studio runs cool and Den calls heat. Studio's own call comes back (73.1,
    first in the room order): room order keeps cool, nothing waits, but the call still stands.
    Den's call goes away (68, inside the threshold): nothing stands. Studio reaches 70: its run
    is over, and nothing stands either."""
    house = _waiting_house()
    decision = house.decide([room("studio", 72.9), room("den", 66.0)])
    assert decision.waiting and decision.standing
    by_order = house.decide([room("studio", 73.1), room("den", 66.0)])
    assert by_order.state == MODE_COOL and by_order.rooms[0].demand == MODE_COOL
    assert not by_order.waiting and by_order.standing
    gone = decide([room("studio", 72.9), room("den", 68.0)], house.shared, house.latch, {})
    assert gone.state == MODE_COOL and not gone.waiting and not gone.standing
    ended = house.decide([room("studio", 70.0), room("den", 68.0)])
    assert ended.rooms[0].engage == ENGAGE_SATISFIED and not ended.standing
    # No run under way and no opposite call: nothing stands.
    assert not House().decide([room("studio", 76.0), room("den", 70.0)]).standing


def test_a_safety_want_or_a_hands_off_vote_does_not_stand_as_a_waiting_call() -> None:
    """Only what finish-first would hold back stands: a Safety priority call takes the mode at
    once, and a hands-off head's vote is shut out by the engaged room anyway."""
    house = House()
    _studio_runs(house)
    vote = room("den", 70.0, enabled=False, vote=MODE_HEAT, head=MODE_HEAT)
    assert not decide([room("studio", 72.9), vote], house.shared, house.latch, {}).standing
    safety = decide([room("studio", 72.9), room("den", 66.0, safety=True)], house.shared, house.latch, {})
    assert safety.state == MODE_HEAT and not safety.standing


def test_the_wait_clock_resets_for_the_room_newly_served() -> None:
    """The cap handed heat to Den; now Studio calls cool against Den's heat run. Studio's wait
    starts from zero, not from Den's old wait."""
    old = FinishWait(mode=MODE_COOL, since=0.0, wall=5000.0, rooms=("studio",))
    assert old.waited(MODE_HEAT, WAIT + 10) is None
    new = track_wait(
        old, waiting=True, standing=True, rooms=("studio",), mode=MODE_HEAT, clock=WAIT + 10, wall=5000.0 + WAIT + 10,
    )
    assert new == FinishWait(
        mode=MODE_HEAT, since=time_approx(WAIT + 10), wall=time_approx(5000.0 + WAIT + 10), rooms=("studio",),
    )
    assert new.waited(MODE_HEAT, WAIT + 10) == time_approx(0.0)


def test_the_wait_clock_keeps_the_rooms_it_waits_for() -> None:
    """The wait holds the rooms whose runs it waits for, as the latest decision had them
    (``Decision.running_rooms``, also where room order alone keeps the call out): set when it
    starts and moved as runs end or begin, without moving its start."""
    started = track_wait(
        None, waiting=True, standing=True, rooms=("studio",), mode=MODE_COOL, clock=100.0, wall=5000.0,
    )
    assert started == FinishWait(mode=MODE_COOL, since=time_approx(100.0), wall=time_approx(5000.0), rooms=("studio",))
    both = track_wait(
        started, waiting=True, standing=True, rooms=("studio", "loft"), mode=MODE_COOL,
        clock=200.0, wall=5100.0,
    )
    assert both == FinishWait(
        mode=MODE_COOL, since=time_approx(100.0), wall=time_approx(5000.0), rooms=("studio", "loft"),
    )
    assert track_wait(
        both, waiting=False, standing=True, rooms=("loft",), mode=MODE_COOL, clock=300.0, wall=5200.0,
    ) == FinishWait(mode=MODE_COOL, since=time_approx(100.0), wall=time_approx(5000.0), rooms=("loft",))
    house = _waiting_house()
    waiting = house.decide([room("studio", 72.9), room("den", 66.0)])
    assert waiting.running_rooms == waiting.waiting_for == ("studio",)
    by_order = house.decide([room("studio", 73.1), room("den", 66.0)])
    assert not by_order.waiting and by_order.running_rooms == ("studio",) and by_order.waiting_for == ()


def test_after_the_cap_hands_over_the_other_room_waits_a_full_cap() -> None:
    """Den got heat by the cap and runs. Studio calls cool again: it waits for Den's run, with
    a fresh clock, and only cuts in after a full wait of its own."""
    house = _waiting_house()
    rooms = [room("studio", 72.0), room("den", 66.0)]
    house.shared = replace(house.shared, waited=WAIT)
    assert house.decide(rooms).state == MODE_HEAT
    house.shared = replace(house.shared, waited=None, elapsed=600.0)
    again = house.decide([room("studio", 74.0), room("den", 67.0)])
    assert again.state == MODE_HEAT and again.waiting and again.waiting_for == ("den",)
    assert house.decide([room("studio", 74.0), room("den", 67.5)], waited=WAIT - 1).state == MODE_HEAT
    assert house.decide([room("studio", 74.0), room("den", 67.5)], waited=WAIT).state == MODE_COOL


# --- what still takes the mode at once ----------------------------------------------------

def test_a_safety_priority_room_takes_the_mode_from_a_running_room_at_once() -> None:
    house = House()
    _studio_runs(house)
    decision = house.decide([room("studio", 72.0), room("den", 66.0, safety=True)])
    assert decision.state == MODE_HEAT and decision.by_safety


def test_a_freeze_floor_takes_the_mode_from_a_running_room_at_once() -> None:
    house = House(slugs=("studio", "den", "attic"))
    house.decide([room("studio", 76.0), room("den", 70.0), room("attic", 50.0, enabled=False)])
    decision = house.decide([
        room("studio", 74.0), room("den", 70.0), room("attic", 45.0, enabled=False, floor=MODE_HEAT),
    ])
    assert decision.state == MODE_HEAT and decision.by_floor


def test_an_overheat_ceiling_takes_the_mode_from_a_running_room_at_once() -> None:
    house = House(replace(SHARED, mode=MODE_HEAT), slugs=("studio", "den", "attic"))
    house.decide([room("studio", 64.0), room("den", 70.0), room("attic", 80.0, enabled=False)])
    decision = house.decide([
        room("studio", 66.0), room("den", 70.0), room("attic", 92.0, enabled=False, floor=MODE_COOL),
    ])
    assert decision.state == MODE_COOL and decision.by_floor


# --- Comfort priority ---------------------------------------------------------------------

def test_comfort_priority_waits_for_a_run_like_any_call() -> None:
    """Den's Comfort priority is on. It still waits for Studio's run, and the cap still bounds
    the wait."""
    house = House()
    _studio_runs(house)
    rooms = [room("studio", 74.0), room("den", 66.0, boost=1.0)]
    decision = house.decide(rooms)
    assert decision.state == MODE_COOL and decision.waiting
    assert decide(rooms, replace(house.shared, waited=WAIT), house.latch, {}).state == MODE_HEAT


def test_comfort_priority_still_wins_a_fresh_standoff() -> None:
    """No run under way: Den's Comfort priority puts it ahead of Studio, as before."""
    house = House()
    decision = house.decide([room("studio", 76.0), room("den", 66.0, boost=1.0)])
    assert decision.state == MODE_HEAT and decision.by_comfort


# --- dual setpoint ------------------------------------------------------------------------

def test_a_dual_setpoint_room_finishes_at_its_cool_to() -> None:
    """Studio has Heat to 68 and Cool to 72. Its cool run goes on to 72 (not the 70 midpoint)
    and Den waits that long; at 72 the run ends and Den gets heat."""
    house = House()
    dual = {"target": 70.0, "heat_target": 68.0, "cool_target": 72.0}
    first = house.decide([room("studio", 76.0, **dual), room("den", 70.0)])
    assert first.state == MODE_COOL and first.rooms[0].engage == MODE_COOL
    for studio in (74.9, 72.1):
        decision = house.decide([room("studio", studio, **dual), room("den", 66.0)])
        assert decision.state == MODE_COOL and decision.waiting, studio
    ended = house.decide([room("studio", 72.0, **dual), room("den", 66.0)])
    assert ended.rooms[0].engage == ENGAGE_SATISFIED and ended.state == MODE_HEAT


def test_a_dual_setpoint_caller_measures_its_distance_from_heat_to() -> None:
    """Den has Heat to 68 and Cool to 72 (midpoint 70). At 63.5 it is 4.5 °F under Heat to,
    inside the 6 °F cap, and waits; measured from the midpoint it would be 6.5 and cut in. At
    62 it is 6 under Heat to and cuts in."""
    house = House()
    _studio_runs(house)
    dual = {"target": 70.0, "heat_target": 68.0, "cool_target": 72.0}
    waits = decide([room("studio", 72.0), room("den", 63.5, **dual)], house.shared, house.latch, {})
    assert waits.state == MODE_COOL and waits.waiting
    cuts = decide([room("studio", 72.0), room("den", 62.0, **dual)], house.shared, house.latch, {})
    assert cuts.state == MODE_HEAT and cuts.cut_in


def test_a_dual_setpoint_caller_measures_its_distance_from_cool_to() -> None:
    """The cool side of the same rule. Den runs heat; Studio has Heat to 68 and Cool to 72
    (midpoint 70). At 76.5 it is 4.5 °F over Cool to, inside the 6 °F cap, and waits; measured
    from the midpoint it would be 6.5 and cut in, and from Heat to 8.5. At 78 it is 6 over Cool
    to and cuts in."""
    house = House(replace(SHARED, mode=MODE_HEAT), slugs=("den", "studio"))
    house.decide([room("den", 64.0), room("studio", 70.0)])
    dual = {"target": 70.0, "heat_target": 68.0, "cool_target": 72.0}
    waits = decide([room("den", 68.0), room("studio", 76.5, **dual)], house.shared, house.latch, {})
    assert waits.state == MODE_HEAT and waits.waiting and not waits.cut_in
    assert waits.waiting_rooms == frozenset({"studio"}) and waits.waiting_for == ("den",)
    cuts = decide([room("den", 68.0), room("studio", 78.0, **dual)], house.shared, house.latch, {})
    assert cuts.state == MODE_COOL and cuts.cut_in


# --- a start whose running head has not reported yet --------------------------------------

def _started(studio: RoomInput, den_temp: float, waited: float | None) -> Decision:
    """The first compute after a start: no latch yet, each room's seed waits for its head.
    Den's head reports (off); Studio's has not, unless ``studio`` says otherwise. ``waited``
    is the wait the start read back from the mode record, for Studio's run (None: the record
    held none)."""
    rooms = frozenset() if waited is None else frozenset({"studio"})
    return decide(
        [studio, room("den", den_temp)],
        replace(SHARED, waited=waited, waited_for=rooms),
        {},
        {"studio": None, "den": None},
    )


@pytest.mark.parametrize("head", ["unavailable", None])
def test_a_running_head_not_yet_seen_after_a_start_keeps_the_mode_for_a_stored_wait(
    head: str | None,
) -> None:
    """The record held a wait in cool, so a run in cool was under way when it was written.
    Studio's head has not reported since the start (unavailable, or not there at all), so its
    seed waits and MXZ cannot tell whether that run goes on. Studio is still short of its
    target: it counts as running, Den's call waits, bounded by the clock the record kept."""
    studio = room("studio", 72.9, head=head)
    kept = _started(studio, 66.0, waited=300.0)
    assert kept.startup == {"studio": None}
    assert kept.state == MODE_COOL and kept.waiting and not kept.cut_in
    assert kept.waiting_rooms == frozenset({"den"}) and kept.waiting_for == ("studio",)
    capped = _started(studio, 66.0, waited=WAIT)
    assert capped.state == MODE_HEAT and capped.cut_in
    # The distance cap still lets a room that far off in.
    assert _started(studio, 64.0, waited=300.0).state == MODE_HEAT


def test_a_start_with_no_stored_wait_decides_afresh_while_a_head_is_late() -> None:
    """No wait in the record: nothing vouches for a run, and the start decides as before. Studio
    is not calling (72.9 is inside the threshold), so Den's heat call takes the mode."""
    decision = _started(room("studio", 72.9, head="unavailable"), 66.0, waited=None)
    assert decision.state == MODE_HEAT and not decision.waiting and not decision.standing


def test_a_late_head_counts_only_while_its_room_is_short_of_its_target() -> None:
    """The record vouches for a run, but Studio's reading is at its target: that run is over
    whatever the head shows, and Den gets heat."""
    decision = _started(room("studio", 70.0, head="unavailable"), 66.0, waited=300.0)
    assert decision.state == MODE_HEAT and not decision.waiting


def test_a_seen_head_ends_the_vouched_run() -> None:
    """Studio's head reports at the start. It shows no run (fan_only, its coil dry, or off): the
    seed is known, the run is over, and Den gets heat. It shows cool: the seed resumes the run,
    which is running as any run is."""
    for shown in ("fan_only", MODE_OFF):
        idle = _started(room("studio", 72.9, head=shown), 66.0, waited=300.0)
        assert idle.startup == {} and idle.state == MODE_HEAT, shown
    resumed = _started(room("studio", 72.9, head=MODE_COOL), 66.0, waited=300.0)
    assert resumed.latch["studio"] == MODE_COOL
    assert resumed.state == MODE_COOL and resumed.waiting_for == ("studio",)


def test_a_known_idle_seed_is_not_vouched_for() -> None:
    """A seed already known to resume no run ("", as a room turned on from off gets) is not
    missing evidence: it does not count as running while its head is late."""
    decision = decide(
        [room("studio", 72.9, head="unavailable"), room("den", 66.0)],
        replace(SHARED, waited=300.0, waited_for=frozenset({"studio"})), {}, {"studio": "", "den": None},
    )
    assert decision.state == MODE_HEAT and not decision.waiting


def test_a_stored_wait_vouches_only_for_the_rooms_it_was_for() -> None:
    """The record held a wait in cool for Studio's run. Loft's head is late too, and Loft reads
    70.5 against 70, short of its target the cool way, but the wait was not for Loft: it never
    ran, nothing vouches for it, and Den waits for Studio alone. Once Studio is at its target,
    Den gets heat. A wait that names no room (or only rooms that are seen) vouches for none."""
    def first(studio: float, rooms: frozenset[str]) -> Decision:
        return decide(
            [room("studio", studio, head="unavailable"), room("den", 66.0),
             room("loft", 70.5, head="unavailable")],
            replace(SHARED, waited=300.0, waited_for=rooms),
            {},
            {"studio": None, "den": None, "loft": None},
        )

    kept = first(72.9, frozenset({"studio"}))
    assert kept.state == MODE_COOL and kept.waiting_for == ("studio",)
    done = first(70.0, frozenset({"studio"}))
    assert done.state == MODE_HEAT and not done.waiting and not done.standing
    assert first(72.9, frozenset({"studio", "loft"})).waiting_for == ("studio", "loft")
    for none in (frozenset(), frozenset({"den"})):
        decision = first(72.9, none)
        assert decision.state == MODE_HEAT and not decision.waiting, none


def test_a_wait_begun_after_the_start_vouches_for_no_late_head() -> None:
    """Studio's head reported at the start and its run resumed (latch cool). Loft's head is
    still late and Loft reads 70.5. Den's wait began after the start, for Studio's run: Loft is
    not counted, and when Studio's run ends Den gets heat."""
    shared = replace(SHARED, waited=120.0, waited_for=frozenset({"studio"}))
    startup = {"loft": None}
    kept = decide(
        [room("studio", 72.9, head=MODE_COOL), room("den", 66.0), room("loft", 70.5, head="unavailable")],
        shared, {"studio": MODE_COOL, "den": "", "loft": ""}, startup,
    )
    assert kept.state == MODE_COOL and kept.waiting_for == ("studio",)
    done = decide(
        [room("studio", 70.0, head=MODE_COOL), room("den", 66.0), room("loft", 70.5, head="unavailable")],
        shared, {"studio": MODE_COOL, "den": "", "loft": ""}, startup,
    )
    assert done.state == MODE_HEAT and not done.waiting


# --- the rule in arbitration --------------------------------------------------------------

def test_arbitrate_finish_leaves_out_only_ordinary_calls_for_the_other_mode() -> None:
    """With ``finish``, an ordinary call for the other mode is left out at any room order or
    Comfort priority; a Safety priority call, a freeze floor and the current mode's own calls
    are not."""
    ordinary = Demand(MODE_HEAT, (PRIORITY_DEMAND, 0), boost=5.0)
    assert arbitrate([ordinary], engaged=True, current=MODE_COOL, allowed=True).direction == MODE_HEAT
    kept = arbitrate([ordinary], engaged=True, current=MODE_COOL, allowed=True, finish=True)
    assert kept.direction == MODE_COOL
    for urgent in (
        Demand(MODE_HEAT, (PRIORITY_SAFETY, 1)),
        Demand(MODE_HEAT, (PRIORITY_FLOOR_HEAT, 2)),
    ):
        grant = arbitrate([ordinary, urgent], engaged=True, current=MODE_COOL, allowed=True, finish=True)
        assert grant.direction == MODE_HEAT and grant.by_safety
    # A run under way is always an engaged room, which already shuts an ordinary vote out.
    vote = Demand(MODE_HEAT, (PRIORITY_VOTE, 3), read_only=True)
    assert arbitrate([vote], engaged=True, current=MODE_COOL, allowed=True, finish=True).direction == MODE_COOL
    held = arbitrate([ordinary], engaged=True, current=MODE_COOL, allowed=False, finish=False)
    assert held.direction == MODE_COOL


def test_the_dwell_wakeup_also_wakes_when_the_wait_cap_ends() -> None:
    """The dwell wakeup wakes at the hold's end as before. With the hold over and a wait
    running, it wakes just after the wait cap ends (the same one second past the boundary as
    the hold's end), whatever ``held_back`` says: the arbitration without finish-first would
    flip, so the compute it asks for is the one that lets the call in. With no wait running it
    arms nothing, as before."""
    never = lambda: pytest.fail("not read")
    assert dwell_delay(-5.0, active=True, allowed=True, held_back=never) is None
    assert dwell_delay(-5.0, active=True, allowed=True, held_back=never, finish_left=None) is None
    assert dwell_delay(-5.0, active=True, allowed=True, held_back=never, finish_left=120.0) == time_approx(121.0)
    assert dwell_delay(-5.0, active=False, allowed=True, held_back=never, finish_left=120.0) is None
    assert dwell_delay(30.0, active=True, allowed=False, held_back=lambda: True, finish_left=None) == time_approx(31.0)
    assert dwell_delay(30.0, active=True, allowed=False, held_back=lambda: False, finish_left=None) is None


def test_the_cap_wakeup_is_armed_only_while_a_call_waits_on_the_run() -> None:
    """``finish_left`` (the dwell wakeup's and the tile's ``waiting_until``): while the run
    keeps the call out (``waiting``), the time left on the cap, or 0 once the cap ran out after
    that decision, so the wakeup asks at once. Where nothing waits on the run (room order keeps
    the call out, or no call waits), None, whatever the clock: the cap has nothing to let in,
    and a cap that has run out arms nothing."""
    wait = FinishWait(mode=MODE_COOL, since=100.0, wall=5000.0, rooms=("studio",))
    assert finish_left(wait, MODE_COOL, 400.0, WAIT, waiting=True) == time_approx(WAIT - 300.0)
    assert finish_left(wait, MODE_COOL, 100.0 + WAIT + 5, WAIT, waiting=True) == time_approx(0.0)
    assert finish_left(wait, MODE_COOL, 400.0, WAIT, waiting=False) is None
    assert finish_left(wait, MODE_COOL, 100.0 + WAIT + 60, WAIT, waiting=False) is None
    assert finish_left(wait, MODE_HEAT, 400.0, WAIT, waiting=True) is None
    assert finish_left(None, MODE_COOL, 400.0, WAIT, waiting=True) is None


@pytest.mark.parametrize(("mode", "start", "inside", "near", "far", "other"), [
    (MODE_COOL, 86, 84.5, 54, 49, MODE_HEAT),
    (MODE_HEAT, 54, 55.5, 86, 91, MODE_COOL),
])
def test_away_cut_in_measures_six_degrees_from_the_limit(
    mode: str, start: float, inside: float, near: float, far: float, other: str,
) -> None:
    house = House(replace(SHARED, limits=replace(LIMITS, eco=True), mode=mode))
    house.decide([room("studio", start), room("den")])
    waits = house.decide([room("studio", inside), room("den", near)])
    assert waits.state == mode and waits.waiting and not waits.cut_in
    cuts = house.decide([room("studio", inside), room("den", far)])
    assert cuts.state == other and cuts.cut_in
