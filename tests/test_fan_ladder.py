"""fan_ladder.py, called directly: which of a head's own fan speeds boost may write (#184).

Each expectation is worked out by hand from the rule (fan_ladder.py's docstring), not read back
from the code. On a full head boost steps up into low, medium, middle and high at 1, 2, 3 and
4 °F off target and back down below 0.5, 1.5, 2.5 and 3.5 (in °C: 0.5, 1, 1.5, 2 and 0.25,
0.75, 1.25, 1.75). A named speed keeps its own band; the speed below a missing one covers its
band. Numbered speeds spread evenly over the same scale. Every value is invented.
"""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from custom_components.mxz_coordinator.const import FAN_AUTO
from custom_components.mxz_coordinator.fan_ladder import (
    NO_LADDER,
    FanLadder,
    auto_token,
    boost_speeds,
    fan_ladder,
    unlisted,
)
from tests.property_rig import PURE

UP_F = (1.0, 2.0, 3.0, 4.0)
DOWN_F = (0.5, 1.5, 2.5, 3.5)
UP_C = (0.5, 1.0, 1.5, 2.0)
DOWN_C = (0.25, 0.75, 1.25, 1.75)
NAMED = ("quiet", "low", "medium", "middle", "high")


def ladder(modes, ceiling="high", floor=None, top=None, up=UP_F, down=DOWN_F) -> FanLadder:
    return fan_ladder(modes, up_at=up, down_at=down, ceiling=ceiling, floor=floor, top=top)


def test_a_full_head_in_any_order_is_the_standard_five() -> None:
    assert ladder(["high", "auto", "medium", "quiet", "middle", "low"]) == FanLadder(
        "auto", NAMED, UP_F, DOWN_F,
    )


def test_celsius_thresholds_follow_the_profile() -> None:
    assert ladder(["auto", *NAMED], up=UP_C, down=DOWN_C) == FanLadder("auto", NAMED, UP_C, DOWN_C)


@pytest.mark.parametrize(("modes", "rungs", "up", "down"), [
    # The reporter's cassette: no quiet, no middle. Low covers everything under medium (2),
    # medium covers middle's band up to high (4).
    (["auto", "low", "medium", "high"], ("low", "medium", "high"), (2.0, 4.0), (1.5, 3.5)),
    # No high: middle is the top.
    (["auto", "quiet", "low", "medium", "middle"], NAMED[:4], (1.0, 2.0, 3.0), (0.5, 1.5, 2.5)),
    # No middle (comfort_HA's Kumo head; "powerful" has no known place and is left out).
    (["auto", "quiet", "low", "medium", "high", "powerful"], ("quiet", "low", "medium", "high"),
     (1.0, 2.0, 4.0), (0.5, 1.5, 3.5)),
    # One speed: nothing to step between.
    (["auto", "medium"], ("medium",), (), ()),
], ids=["cassette", "no_high", "no_middle", "one_speed"])
def test_a_head_missing_named_speeds_keeps_the_bands_of_the_ones_it_has(modes, rungs, up, down) -> None:
    assert ladder(modes) == FanLadder("auto", rungs, up, down)


def test_capitalized_speeds_and_auto_are_kept_as_the_head_writes_them() -> None:
    got = ladder(["Auto", "High", "Low"])
    assert got == FanLadder("Auto", ("Low", "High"), (4.0,), (3.5,))
    assert got.reading("Auto") == FAN_AUTO
    assert got.reading("Low") == "Low"
    assert got.reading(None) is None
    assert got.reading(3) is None
    assert got.command(FAN_AUTO) == "Auto"
    assert got.command("High") == "High"


def test_a_head_with_lowercase_auto_reads_and_writes_it_unchanged() -> None:
    got = ladder(["auto", "low"])
    assert (got.reading("auto"), got.command(FAN_AUTO)) == (FAN_AUTO, "auto")


@pytest.mark.parametrize(("modes", "rungs", "up", "down"), [
    # Five numbered speeds are the standard five.
    (["auto", "5", "1", "3", "2", "4"], ("1", "2", "3", "4", "5"), UP_F, DOWN_F),
    # Three sit where quiet, medium and high are.
    (["auto", "1", "2", "3"], ("1", "2", "3"), (2.0, 4.0), (1.5, 3.5)),
    # Two: the slowest and the fastest.
    (["auto", "1", "2"], ("1", "2"), (4.0,), (3.5,)),
    # Four at 0, 4/3, 8/3 and 4: between the standard thresholds, linearly.
    (["auto", "1", "2", "3", "4"], ("1", "2", "3", "4"), (4 / 3, 8 / 3, 4.0), (5 / 6, 13 / 6, 3.5)),
    # Seven: the second sits below low's position, between the slowest speed's 0 (at 0 off
    # target) and low's 1 and 0.5: 2/3 of each, so 2/3 and 1/3.
    (["auto", *map(str, range(1, 8))], tuple(map(str, range(1, 8))),
     (2 / 3, 4 / 3, 2.0, 8 / 3, 10 / 3, 4.0), (1 / 3, 5 / 6, 1.5, 13 / 6, 17 / 6, 3.5)),
    # Nine: every half step. The second, at 0.5, is half of low's 1 and 0.5.
    (["auto", *map(str, range(1, 10))], tuple(map(str, range(1, 10))),
     (0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 3.5, 4.0), (0.25, 0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 3.5)),
    # Ten: the second at 4/9 is 4/9 of low's 1 and 0.5; the third at 8/9 likewise.
    (["auto", *map(str, range(1, 11))], tuple(map(str, range(1, 11))),
     (4 / 9, 8 / 9, 4 / 3, 16 / 9, 20 / 9, 8 / 3, 28 / 9, 32 / 9, 4.0),
     (2 / 9, 4 / 9, 5 / 6, 23 / 18, 31 / 18, 13 / 6, 47 / 18, 55 / 18, 3.5)),
], ids=["five", "three", "two", "four", "seven", "nine", "ten"])
def test_numbered_speeds_spread_evenly_over_the_standard_scale(modes, rungs, up, down) -> None:
    got = ladder(modes)
    assert (got.auto, got.rungs) == ("auto", rungs)
    assert got.up_at == pytest.approx(up)
    assert got.down_at == pytest.approx(down)


def test_numbered_speeds_sort_by_number_not_by_text() -> None:
    assert ladder(["auto", "10", "9", "1"]).rungs == ("1", "9", "10")


def test_named_speeds_win_over_numbered_and_unknown_ones_are_never_boosted() -> None:
    assert ladder(["auto", "1", "2", "low", "high", "turbo", "diffuse"]).rungs == ("low", "high")
    assert ladder(["auto", "turbo", "silent", "powerful"]).rungs == ()
    assert boost_speeds(["auto", "silent", "turbo"]) == ()


def test_a_speed_listed_twice_in_different_case_counts_once_as_first_listed() -> None:
    assert ladder(["auto", "Low", "low", "HIGH"]).rungs == ("Low", "HIGH")


@pytest.mark.parametrize(("modes", "auto"), [
    (["auto", "low"], "auto"), (["AUTO", "low"], "AUTO"), ([" Auto ", "low"], " Auto "),
    (["low", "high"], None), (None, None), ([], None), (["automatic", "low"], None),
])
def test_the_heads_own_auto_is_the_one_named_auto_in_any_case(modes, auto) -> None:
    assert auto_token(modes) == auto
    assert ladder(modes).auto == auto


@pytest.mark.parametrize("modes", [None, []])
def test_no_fan_list_is_no_ladder(modes) -> None:
    assert ladder(modes) == NO_LADDER
    assert NO_LADDER.top is None


# -- limits ----------------------------------------------------------------------------------


@pytest.mark.parametrize(("ceiling", "rungs", "up"), [
    ("high", NAMED, UP_F),
    ("middle", NAMED[:4], UP_F[:3]),
    ("medium", NAMED[:3], UP_F[:2]),
    ("quiet", NAMED[:1], ()),
    ("turbo", NAMED, UP_F),  # not a speed name: no ceiling (as a stored bad value always was)
])
def test_the_entrys_maximum_cuts_the_top_and_moves_no_band(ceiling, rungs, up) -> None:
    assert ladder(["auto", *NAMED], ceiling=ceiling) == FanLadder("auto", rungs, up, DOWN_F[:len(up)])


def test_the_entrys_maximum_on_a_head_that_lacks_it_stops_at_the_speed_below() -> None:
    cassette = ["auto", "low", "medium", "high"]
    assert ladder(cassette, ceiling="middle").rungs == ("low", "medium")
    assert ladder(cassette, ceiling="quiet").rungs == ("low",)  # never no speed at all
    assert ladder(["auto", "1", "2", "3", "4", "5"], ceiling="medium").rungs == ("1", "2", "3")
    assert ladder(["auto", "1", "2", "3", "4"], ceiling="medium").rungs == ("1", "2")


def test_a_rooms_lowest_speed_cuts_the_bottom_and_moves_no_band() -> None:
    got = ladder(["auto", *NAMED], floor="medium")
    assert got == FanLadder("auto", ("medium", "middle", "high"), (3.0, 4.0), (2.5, 3.5))


def test_a_rooms_highest_speed_replaces_the_entrys_maximum_both_ways() -> None:
    modes = ["auto", *NAMED]
    assert ladder(modes, ceiling="high", top="low").rungs == ("quiet", "low")
    assert ladder(modes, ceiling="low", top="high").rungs == NAMED


def test_a_rooms_lowest_speed_above_an_inherited_maximum_wins() -> None:
    assert ladder(["auto", *NAMED], ceiling="low", floor="middle").rungs == ("middle",)


def test_a_room_limit_the_head_doesnt_list_is_not_applied() -> None:
    modes = ["auto", "low", "medium", "high"]
    assert ladder(modes, floor="quiet", top="middle") == ladder(modes)
    assert unlisted(modes, "quiet", "middle") == ("quiet", "middle")
    assert unlisted(modes, "low", None) == ()
    assert unlisted(None, "low") == ("low",)


def test_room_limits_on_numbered_speeds_are_the_heads_own_tokens() -> None:
    got = ladder(["auto", "1", "2", "3", "4", "5"], floor="2", top="4")
    assert got == FanLadder("auto", ("2", "3", "4"), (2.0, 3.0), (1.5, 2.5))


# -- a property over any fan list --------------------------------------------------------------


@PURE
@given(
    modes=st.lists(
        st.sampled_from((*NAMED, *(n.upper() for n in NAMED), "auto", "Auto", "1", "2", "3", "turbo")),
        unique=True,
    ),
    # Any count of numbered speeds, up to well past the standard five (a head with nine or
    # more once got a slowest band boost could never come back down into).
    numbered=st.integers(min_value=0, max_value=16),
    ceiling=st.sampled_from(NAMED),
    profile=st.sampled_from(((UP_F, DOWN_F), (UP_C, DOWN_C))),
)
def test_every_ladder_is_the_heads_own_speeds_in_true_order_with_rising_bands(
    modes, numbered, ceiling, profile,
) -> None:
    modes = [*modes, *(str(n) for n in range(1, numbered + 1) if str(n) not in modes)]
    up, down = profile
    got = ladder(modes, ceiling=ceiling, up=up, down=down)
    assert set(got.rungs) <= set(modes)
    assert len(got.up_at) == len(got.down_at) == max(len(got.rungs) - 1, 0)
    named = [rung.casefold() for rung in got.rungs if rung.casefold() in NAMED]
    if named:
        assert named == sorted(named, key=NAMED.index)  # never the list's order
        assert len(named) == len(got.rungs)
    assert list(got.up_at) == sorted(got.up_at)
    assert all(down < up for down, up in zip(got.down_at, got.up_at, strict=True))
    # Every speed above the slowest is left again on the way down: a room is never closer
    # than 0 off target, so a band edge at or below 0 is a speed boost never leaves.
    assert all(edge > 0 for edge in got.down_at)
    assert all(a < b for a, b in zip(got.down_at, got.down_at[1:], strict=False))
    assert bool(got.rungs) is bool(boost_speeds(modes))  # a limit never leaves a head no speed


# -- where a speed outside the limits sits (a start after the limits changed) -------------------


def test_the_ladder_keeps_every_speed_of_the_head_in_order_and_compares_without_them() -> None:
    cut = ladder(["auto", "high", "Low", "quiet", "medium", "turbo"], floor="Low", top="medium")
    assert cut.rungs == ("Low", "medium")
    assert cut.speeds == ("quiet", "Low", "medium", "high")  # turbo has no place; auto isn't a speed
    assert cut == FanLadder("auto", ("Low", "medium"), (2.0,), (1.5,))


@pytest.mark.parametrize(("token", "rung"), [
    ("quiet", 0),  # below the slowest: the slowest
    ("low", 0),
    ("medium", 1),
    ("middle", 1),  # above the fastest: the fastest
    ("high", 1),
    ("turbo", None),  # a speed boost doesn't know the order of
    (FAN_AUTO, None),
])
def test_a_speed_outside_the_limits_goes_on_from_the_nearer_end(token: str, rung: int | None) -> None:
    assert ladder(["auto", *NAMED, "turbo"], floor="low", top="medium").rung_for(token) == rung


def test_no_rungs_no_rung() -> None:
    assert NO_LADDER.rung_for("low") is None
    assert FanLadder("auto", (), (), (), ("low",)).rung_for("low") is None
