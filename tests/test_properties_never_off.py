"""Leave the head on at target never parks a running head unless a person asked or a safety
rule acts (#198, #199): Hypothesis event sequences on the real integration.

The house, its events and the oracle are ``tests/never_off_house.py``'s. Each event is one
thing (a sensor lost or back, a node down or up, a person's off, heat or cool at the head, a person's
enable off or on with or without a context, a reload or a restart, either room's reading, a
person's pick of heat or cool on the shared-mode select, eco/away on or off, a standby hold
beginning or ending), and each
is followed by a drawn wait of 0 s to 600 s. The halves of a pair (an off at the head and a
turn-on, a dropout and the reading back, a node down and up, a disable and an enable, a
change of shared mode, by room 2's reading or by a pick on the select, with a press at the head,
or eco/away or a standby hold beginning and ending with a press at the head inside it,
or a standby hold ending with a pick on the select and a press at the head right after it)
are drawn together, with their own waits and sometimes another event, such as a start, between them. So
an off at the head and its turn-on are 6 s or 300 s apart, and a dropout ends well under, around
or well past the 90 s hold. Every sequence then ends with one wait of 45 s (``OUTLAST``:
startup quiet plus the adopt hold), so a park owed when startup quiet or an adopt hold ends
after the last event is seen. After every event no park reached a running head of a room left on,
none went out for a reason that had already cleared, and the guard refused nothing. The
sequences reported in #198 and #199 are tests/test_never_off.py's.

Seeded from the property's own source (``tests/property_rig.py``): 400 derandomized sequences of
two to four such moves, each on a fresh entry. tests/test_never_off.py
``test_the_committed_draw_holds_the_shapes_of_198_and_199`` replays that draw without the house
(:func:`committed_draw`) and checks that it holds those shapes, so a change to the generator
cannot quietly lose them. About a minute on one core when run alone (52 s on py312-ha2024.12.5,
58 s on py314-ha2026.11.2, with eco/away and the standby hold in the draw and nothing else
running, Dec 15 2026), and longer inside the full suite.
"""

from __future__ import annotations

import functools
import inspect
from typing import Any

import pytest
from homeassistant.core import HomeAssistant
from hypothesis import given, settings

from tests.never_off_house import SEQUENCES, close_house, run_steps
from tests.property_rig import _COMMON, EXAMPLES

# The size of the committed draw (``MXZ_PROPERTY_EXAMPLES`` overrides it for a run).
COMMITTED = 400


@settings(max_examples=EXAMPLES or COMMITTED, **_COMMON)
@given(steps=SEQUENCES)
async def test_a_room_left_on_is_parked_only_when_a_person_asks_or_a_safety_rule_acts(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, steps: list[tuple[Any, ...]],
) -> None:
    home, _world = await run_steps(hass, freezer, caplog, steps)
    await close_house(hass, home)


def committed_draw() -> list[list[tuple[Any, ...]]]:
    """The sequences the property draws with its committed settings, without running them.

    A derandomized draw is seeded from the test function's source and signature. The recorder
    wraps the property's own function (as pytest-asyncio does to run it), so it carries that
    source and draws the same sequences, in the same order, as long as every example passes."""
    inner = inspect.unwrap(
        test_a_room_left_on_is_parked_only_when_a_person_asks_or_a_safety_rule_acts.hypothesis.inner_test,
    )
    drawn: list[list[tuple[Any, ...]]] = []

    @functools.wraps(inner)
    def record(**kwargs: Any) -> None:
        drawn.append(kwargs["steps"])

    replay = settings(max_examples=COMMITTED, **{**_COMMON, "derandomize": True})(given(steps=SEQUENCES)(record))
    replay(hass=None, freezer=None, caplog=None)
    return drawn
