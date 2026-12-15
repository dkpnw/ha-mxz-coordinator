"""planner's rule for Accept changes made at the head, called directly: no Home Assistant.

Each expectation is worked out from the rule it states. A report from or to unavailable is the
head loading, never a person. A change MXZ's own writes explain is never adopted. An off pressed
at an enabled room's head disables the room unless the plan wants the head off; heat or cool
pressed at a disabled room's head enables it; a setpoint pressed in heat or cool is the room's
new target if it differs by half a step or more. Eco, a standby hold, Coordinator off, a start,
a hands-off room, a floor run, a pause and a cloud head's older report adopt nothing. Every
value is invented.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from custom_components.mxz_coordinator import planner
from custom_components.mxz_coordinator.const import (
    MODE_COOL,
    MODE_DRY,
    MODE_FAN_ONLY,
    MODE_HEAT,
    MODE_OFF,
)
from custom_components.mxz_coordinator.planner import (
    Adoption,
    HeadChange,
    adopt_head_change,
    adopted,
    head_moved,
    setpoint_field,
)


def _planned_cool() -> str:
    return MODE_COOL


# A person pressed the high edge from 70 to 66 at an enabled cooling room's dual head.
PRESS = HeadChange(
    moved={"setpoint"},
    accept=True,
    retired=False,
    coordinator=True,
    inhibited=False,
    eco=False,
    starting=False,
    hands_off=False,
    floor=False,
    paused=False,
    stale=False,
    mode=MODE_COOL,
    mode_own=True,
    enabled=True,
    planned=_planned_cool,
    field="target_temp_high",
    setpoint=66.0,
    setpoint_own=False,
    setpoint_stale=False,
    driven=False,
    target=66.0,
    current=70.0,
    step=1.0,
)


# -- what a report moved -------------------------------------------------------


def moved(**changes: object) -> set[str]:
    report: dict[str, object] = {
        "accept": True, "old_mode": MODE_COOL, "new_mode": MODE_COOL,
        "field": "target_temp_high", "old_setpoint": 70, "new_setpoint": 70,
    }
    return head_moved(**{**report, **changes})  # type: ignore[arg-type]


def test_a_mode_change_and_a_setpoint_change_each_move() -> None:
    assert moved(new_mode=MODE_HEAT) == {"mode"}
    assert moved(new_setpoint=66) == {"setpoint"}
    assert moved(new_mode=MODE_HEAT, new_setpoint=66) == {"mode", "setpoint"}


def test_a_report_that_changes_neither_moves_nothing() -> None:
    assert moved() == set()


def test_with_no_setpoint_field_a_setpoint_change_moves_nothing() -> None:
    assert moved(new_mode=MODE_FAN_ONLY, field=None, new_setpoint=66) == {"mode"}


@pytest.mark.parametrize(
    "changes",
    [
        {"accept": False, "new_mode": MODE_HEAT},
        {"old_mode": None, "new_mode": MODE_HEAT},
        {"new_mode": None},
        {"old_mode": "unavailable", "new_mode": MODE_HEAT},
        {"new_mode": "unavailable"},
        {"old_mode": "unknown", "new_setpoint": 66},
    ],
    ids=["option_off", "no_old_state", "no_new_state", "from_unavailable", "to_unavailable", "from_unknown"],
)
def test_the_option_off_or_a_head_loading_moves_nothing(changes: dict) -> None:
    assert moved(**changes) == set()


# -- which setpoint carries the target --------------------------------------------


def test_a_range_head_carries_the_target_on_the_edge_mxz_writes() -> None:
    assert setpoint_field(MODE_COOL, features=2 | 8, cloud=False) == "target_temp_high"
    assert setpoint_field(MODE_HEAT, features=2, cloud=False) == "target_temp_low"


@pytest.mark.parametrize(("features", "cloud"), [(1, False), (None, False), (0, False), (2, True)])
def test_a_single_setpoint_or_cloud_head_carries_it_on_its_one_setpoint(features, cloud) -> None:
    assert setpoint_field(MODE_COOL, features=features, cloud=cloud) == "temperature"


@pytest.mark.parametrize("mode", [MODE_OFF, MODE_FAN_ONLY, MODE_DRY, "heat_cool", "auto", "unavailable"])
def test_off_heat_and_cool_no_setpoint_carries_it(mode: str) -> None:
    assert setpoint_field(mode, features=2, cloud=False) is None


# -- the rule ---------------------------------------------------------------------


def test_a_setpoint_pressed_is_the_new_target() -> None:
    assert adopt_head_change(PRESS) == Adoption(target=66.0)
    assert adopt_head_change(PRESS).as_dict() == {"target": 66.0}


@pytest.mark.parametrize(
    "gate",
    [
        {"accept": False}, {"retired": True}, {"coordinator": False}, {"inhibited": True},
        {"eco": True}, {"starting": True}, {"hands_off": True}, {"floor": True},
        {"paused": True}, {"stale": True}, {"mode": None},
    ],
    ids=[
        "option_off", "retired", "coordinator_off", "standby", "eco", "starting", "hands_off",
        "floor_run", "paused", "stale_cloud_mode", "unavailable",
    ],
)
def test_every_gate_adopts_nothing(gate: dict) -> None:
    assert adopt_head_change(replace(PRESS, **gate)) is None


def test_a_setpoint_mxz_wrote_or_a_stale_poll_or_nothing_readable_is_no_press() -> None:
    assert adopt_head_change(replace(PRESS, setpoint_own=True)) is None
    assert adopt_head_change(replace(PRESS, setpoint_stale=True)) is None
    assert adopt_head_change(replace(PRESS, setpoint=None, target=None)) is None
    assert adopt_head_change(replace(PRESS, moved={"mode"}, mode_own=True)) is None


def test_a_target_less_than_half_a_step_away_is_a_press_with_nothing_to_adopt() -> None:
    assert adopt_head_change(replace(PRESS, target=70.0)) == Adoption()
    assert adopt_head_change(replace(PRESS, target=69.5)) == Adoption(target=69.5)
    assert adopt_head_change(replace(PRESS, target=69.6)) == Adoption()
    assert Adoption().as_dict() == {}


def test_a_driven_cloud_head_s_setpoint_is_not_the_target() -> None:
    assert adopt_head_change(replace(PRESS, driven=True)) == Adoption()


def test_a_heat_cool_flip_alone_is_a_press_with_nothing_to_adopt() -> None:
    flip = replace(PRESS, moved={"mode"}, mode=MODE_HEAT, mode_own=False, field="target_temp_low")
    assert adopt_head_change(flip) == Adoption()


def test_an_off_pressed_at_an_enabled_room_disables_it() -> None:
    off = replace(PRESS, moved={"mode"}, mode=MODE_OFF, mode_own=False, field=None, setpoint=None)
    assert adopt_head_change(off) == Adoption(enable=False)
    assert adopt_head_change(off).as_dict() == {"enable": False}


def test_an_off_the_plan_wants_mxz_wrote_or_at_a_disabled_room_is_no_request() -> None:
    off = replace(PRESS, moved={"mode"}, mode=MODE_OFF, mode_own=False, field=None, setpoint=None)
    assert adopt_head_change(replace(off, planned=lambda: MODE_OFF)) is None
    assert adopt_head_change(replace(off, mode_own=True)) is None
    assert adopt_head_change(replace(off, enabled=False)) is None
    assert adopt_head_change(replace(off, moved={"setpoint"})) is None


def test_the_plan_is_read_only_for_an_off_pressed_at_an_enabled_room() -> None:
    reads: list[str] = []

    def planned() -> str:
        reads.append("read")
        return MODE_COOL

    adopt_head_change(replace(PRESS, planned=planned))
    adopt_head_change(replace(PRESS, moved={"mode"}, mode=MODE_OFF, mode_own=False, enabled=False,
                              field=None, planned=planned))
    assert reads == []
    adopt_head_change(replace(PRESS, moved={"mode"}, mode=MODE_OFF, mode_own=False, field=None,
                              planned=planned))
    assert reads == ["read"]


def test_heat_or_cool_pressed_at_a_disabled_room_enables_it_with_its_setpoint() -> None:
    on = replace(PRESS, moved={"mode", "setpoint"}, mode_own=False, enabled=False)
    assert adopt_head_change(on) == Adoption(enable=True, target=66.0)
    assert list(adopt_head_change(on).as_dict()) == ["enable", "target"]
    assert adopt_head_change(replace(on, target=70.0)) == Adoption(enable=True)


def test_a_setpoint_alone_at_a_disabled_room_is_nothing() -> None:
    assert adopt_head_change(replace(PRESS, enabled=False)) is None


@pytest.mark.parametrize("mode", [MODE_FAN_ONLY, MODE_DRY, "heat_cool", "auto"])
def test_a_mode_with_no_setpoint_carrying_the_target_is_not_adopted(mode: str) -> None:
    change = replace(PRESS, moved={"mode"}, mode=mode, mode_own=False, field=None)
    assert adopt_head_change(change) is None


# -- a turn-on in a room left on while Home Assistant starts (owner decision A-judge) ----------

# A person turned a Leave the head on at target room's head on in heat at the remote, its setpoint
# MXZ's own.
def _turn_on(**change: object) -> HeadChange:
    turn_on: dict[str, object] = {
        "moved": {"mode"}, "mode": MODE_HEAT, "mode_own": False, "field": "temperature",
        "setpoint": 70.0, "setpoint_own": True, "target": 70.0, "current": 70.0, "leave_alone": True,
    }
    return replace(PRESS, **{**turn_on, **change})  # type: ignore[arg-type]


@pytest.mark.parametrize("enabled", [True, False])
def test_while_starting_a_turn_on_in_a_room_left_on_waits_to_be_judged(enabled: bool) -> None:
    """Nothing is adopted while starting, but the turn-on is held, not dropped: it counts as a
    person's change (the apply leaves the head alone) and asks nothing of the room yet."""
    waiting = adopt_head_change(_turn_on(starting=True, enabled=enabled))
    assert waiting == Adoption(waits=True)
    assert adopted(waiting)
    assert waiting.as_dict() == {}
    assert planner.kept_turn_on(_turn_on())


NOT_A_TURN_ON = {
    "no_option": {"leave_alone": False},
    "mxz_own": {"mode_own": True},
    "setpoint_only": {"moved": {"setpoint"}},
    "off": {"mode": MODE_OFF},
    "fan_only": {"mode": MODE_FAN_ONLY},
    "dry": {"mode": MODE_DRY},
}
GATED = {"eco": {"eco": True}, "coordinator_off": {"coordinator": False}, "paused": {"paused": True}}


@pytest.mark.parametrize("change", [*NOT_A_TURN_ON.values(), *GATED.values()], ids=[*NOT_A_TURN_ON, *GATED])
def test_while_starting_anything_else_is_dropped_as_before(change: dict[str, object]) -> None:
    """The negative: a room without the option, MXZ's own late write, a setpoint, an off, a
    park or Dry, and a change another gate drops are all dropped while starting, as before."""
    assert adopt_head_change(_turn_on(starting=True, **change)) is None


def test_a_turn_on_to_the_mode_mxz_last_wrote_is_kept_once_no_write_is_on_its_way() -> None:
    """As for a turn-on the room is left alone after (:func:`adopt_head_change`): a turn-on to
    the mode MXZ last wrote is a person's when no mode write of MXZ's is still on its way (an
    off at the head came between, never adopted: a restart inside its adopt hold). One still on
    its way is MXZ's own late write, and is not kept."""
    assert planner.kept_turn_on(_turn_on(mode_own=True, mode_owed=False))
    assert adopt_head_change(_turn_on(mode_own=True, mode_owed=False, starting=True)) == Adoption(waits=True)
    assert not planner.kept_turn_on(_turn_on(mode_own=True, mode_owed=True))


@pytest.mark.parametrize("change", NOT_A_TURN_ON.values(), ids=NOT_A_TURN_ON)
def test_only_a_persons_turn_on_in_a_room_left_on_is_kept(change: dict[str, object]) -> None:
    assert not planner.kept_turn_on(_turn_on(**change))


# -- a turn-on made during eco/away or a standby hold (review 17, finding 1) --------------------

DECLINING = {"eco": {"eco": True}, "standby": {"inhibited": True}}


@pytest.mark.parametrize("gate", DECLINING.values(), ids=DECLINING)
@pytest.mark.parametrize("enabled", [True, False])
def test_a_turn_on_during_eco_or_a_standby_hold_is_declined(gate: dict[str, object], enabled: bool) -> None:
    """Nothing made at the head during eco/away or a standby hold is adopted, also when it ends
    (docs/FEATURES.md, "Not adopted"). A person's turn-on of a head the option acts for is still
    a decision made about that head: it is declined, so the plan's park of it is the documented
    answer whenever it goes out."""
    change = _turn_on(enabled=enabled, **gate)
    assert adopt_head_change(change) is None
    assert planner.turn_on_declined(change)
    # Also the mode MXZ last wrote, once no write of its own is on its way.
    assert planner.turn_on_declined(_turn_on(mode_own=True, mode_owed=False, **gate))


@pytest.mark.parametrize("gate", DECLINING.values(), ids=DECLINING)
@pytest.mark.parametrize("change", NOT_A_TURN_ON.values(), ids=NOT_A_TURN_ON)
def test_only_a_persons_turn_on_in_a_room_left_on_is_declined(
    gate: dict[str, object], change: dict[str, object],
) -> None:
    """The negative: a room without the option, MXZ's own late write, a setpoint, an off, a park
    and Dry are no turn-on to decline."""
    assert not planner.turn_on_declined(_turn_on(**gate, **change))


OPEN = {
    "none": {}, "starting": {"starting": True}, "coordinator_off": {"coordinator": False},
    "paused": {"paused": True},
}


@pytest.mark.parametrize("change", OPEN.values(), ids=OPEN)
def test_a_turn_on_outside_eco_and_a_standby_hold_is_not_declined(change: dict[str, object]) -> None:
    """The negative: outside eco/away and a standby hold a turn-on is judged by its own rule (it
    is adopted, waits out a start, takes a paused room over, or meets the Coordinator switch
    coming back on, which parks every satisfied head)."""
    assert not planner.turn_on_declined(_turn_on(**change))


# -- a turn-on is read from the room as it is at that moment (review 18) ------------------------
# The last plan can be older than the room's switches: its row said "not left alone if turned
# on" for a head turned on just after eco/away ended, and nothing at all about a lockout that
# ended before the next compute, or about the Dry a press at the head had just left.

LIMITS = planner.CallLimits(
    eco=False, eco_cool_max=85.0, eco_heat_min=55.0,
    heat_lockout=False, heat_lockout_floor=60.0,
    cool_lockout=False, cool_lockout_ceiling=80.0,
)
OTHER = {MODE_HEAT: MODE_COOL, MODE_COOL: MODE_HEAT}


def _now(shows: str | None, mode: str, **room: object) -> str | None:
    now: dict[str, object] = {
        "on": False, "declined": False, "dry": False, "reading": True, "call": None, "limits": LIMITS,
    }
    return planner.turned_on(shows, mode, **{**now, **room})  # type: ignore[arg-type]


@pytest.mark.parametrize("mode", [MODE_HEAT, MODE_COOL])
def test_a_turn_on_in_the_houses_mode_in_a_room_at_its_target_is_left_on(mode: str) -> None:
    assert _now(mode, mode) == "alone"
    # The room began to call for the mode the head was turned on in: the next plan runs it, and
    # when that call ends before it the head is on as one left on is.
    assert _now(mode, mode, call=mode) == "alone"
    # Only this mode's lockout counts.
    other = replace(LIMITS, heat_lockout=mode == MODE_COOL, cool_lockout=mode == MODE_HEAT)
    assert _now(mode, mode, limits=other) == "alone"


@pytest.mark.parametrize("mode", [MODE_HEAT, MODE_COOL])
def test_a_turn_on_the_rooms_usual_parks_apply_to_is_parked(mode: str) -> None:
    """docs/FEATURES.md, "Turning a parked head on yourself": the usual parks apply in a
    seasonal lockout of that mode and while the room waits for the other mode. A head that
    leaves Dry dries its coil, and a turn-on MXZ declined is not taken later in the same
    stretch of the head being on."""
    locked = replace(LIMITS, heat_lockout=mode == MODE_HEAT, cool_lockout=mode == MODE_COOL)
    assert _now(mode, mode, limits=locked) == "parked"
    assert _now(mode, mode, call=OTHER[mode]) == "parked"
    assert _now(mode, mode, dry=True) == "parked"
    assert _now(mode, mode, declined=True) == "parked"
    # Leaving Dry and a declined turn-on are parked in the other mode of the house too: no
    # switch to the head's mode takes them.
    assert _now(OTHER[mode], mode, dry=True) == "parked"
    assert _now(OTHER[mode], mode, declined=True) == "parked"


@pytest.mark.parametrize("mode", [MODE_HEAT, MODE_COOL])
def test_a_turn_on_the_plan_judges_itself_is_not_judged_here(mode: str) -> None:
    """The negative. A head in the other mode of the house is parked for it, and a switch to its
    mode may still take it (round 15). A head the plan has on already, in a room it leaves alone
    or runs in that mode, is the plan's, whatever else holds: its own memory keeps or parks it,
    and the mode a head it runs shows is MXZ's own write. Anything but heat or cool is no
    turn-on."""
    assert _now(OTHER[mode], mode) is None
    locked = replace(LIMITS, heat_lockout=True, cool_lockout=True)
    for room in ({}, {"limits": locked}, {"call": mode}, {"call": OTHER[mode]}, {"dry": True}, {"declined": True}):
        assert _now(mode, mode, on=True, **room) is None
    for shows in (None, MODE_OFF, MODE_FAN_ONLY, MODE_DRY, "unavailable"):
        assert _now(shows, mode) is None
        assert _now(shows, mode, dry=True, declined=True) is None


@pytest.mark.parametrize("mode", [MODE_HEAT, MODE_COOL])
def test_a_turn_on_in_a_room_with_no_usable_reading_is_left_to_the_plan(mode: str) -> None:
    """The plan parks a room for as long as it has no usable reading and reads its head again at
    the first compute with one, so the turn-on is not adopted as one to leave alone. The parks
    that outlast the missing reading still decline it."""
    assert _now(mode, mode, reading=False) is None
    assert _now(mode, mode, reading=False, limits=replace(LIMITS, heat_lockout=True, cool_lockout=True)) == "parked"
    assert _now(mode, mode, reading=False, dry=True) == "parked"
    assert _now(mode, mode, reading=False, declined=True) == "parked"


@pytest.mark.parametrize("enabled", [True, False])
def test_a_turn_on_the_rooms_usual_parks_apply_to_is_declined(enabled: bool) -> None:
    """Such a turn-on is declined where it is judged, as one made during eco/away or a standby
    hold is: the park that follows is the documented answer whenever it goes out."""
    change = _turn_on(enabled=enabled, declines=True)
    assert planner.turn_on_declined(change)
    assert planner.turn_on_declined(_turn_on(mode_own=True, mode_owed=False, declines=True))
    # Nothing is left alone by it, whatever the mode.
    adoption = adopt_head_change(change)
    assert adoption is not None and adoption.left_alone is None


@pytest.mark.parametrize("change", NOT_A_TURN_ON.values(), ids=NOT_A_TURN_ON)
def test_only_a_persons_turn_on_is_declined_by_the_rooms_usual_parks(change: dict[str, object]) -> None:
    assert not planner.turn_on_declined(_turn_on(declines=True, **change))
