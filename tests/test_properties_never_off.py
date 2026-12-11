"""Leave the head on at target never parks a running head unless a person asked or a safety
rule acts (#198, #199): Hypothesis event sequences on the real integration.

The house, its steps and the oracle are ``tests/never_off_house.py``'s: sensor dropouts and node
reboots around the 90 s hold, a person's off and on at the head at delays up to and past 300 s,
a person's enable flips with and without a context, reloads and restarts, the room's reading and
time passing. After every step no park reached a running head of a room left on, none went out
for a reason that had already cleared, and the guard refused nothing. The sequences reported
in #198 and #199 are tests/test_never_off.py's.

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
