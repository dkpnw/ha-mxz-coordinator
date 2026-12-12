"""Leave the head on at target never parks a running head unless a person asked or a safety
rule acts (#198, #199): Hypothesis event sequences on the real integration.

The house, its events and the oracle are ``tests/never_off_house.py``'s. Each event is one
thing (a sensor lost or back, a node down or up, a person's off or heat at the head, a person's
enable off or on with or without a context, a reload or a restart, the room's reading), and
waits from 1 s to 600 s fall between them, so a dropout spans the 90 s hold or not, an off at the
head and its turn-on are 6 s or 300 s apart, and a start can fall between the two. After every
event no park reached a running head of a room left on, none went out for a reason that had
already cleared, and the guard refused nothing. The sequences reported in #198 and #199 are
tests/test_never_off.py's.

Seeded from each test's name (``tests/property_rig.py``): 400 derandomized sequences of up to 8
events (``MXZ_PROPERTY_EXAMPLES`` overrides the count), each on a fresh entry: about 45 s on one
core (42 s on py312-ha2024.12.5, 47 s on py314-ha2026.11.2, Dec 11 2026).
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
