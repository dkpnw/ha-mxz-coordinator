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

Seeded from each test's name (``tests/property_rig.py``); ``SEQUENCES`` bounds the examples.
"""

from __future__ import annotations

from typing import Any

import pytest
from homeassistant.core import HomeAssistant
from hypothesis import given
from hypothesis import strategies as st

from tests.never_off_house import STEPS, close_house, run_steps
from tests.property_rig import SEQUENCES


@SEQUENCES
@given(steps=st.lists(STEPS, min_size=1, max_size=6))
async def test_a_room_left_on_is_parked_only_when_a_person_asks_or_a_safety_rule_acts(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, steps: list[tuple[Any, ...]],
) -> None:
    home, _world = await run_steps(hass, freezer, caplog, steps)
    await close_house(hass, home)
