"""head_writes.py called directly: no pytest-homeassistant.

Field readings and grid comparisons use invented values.
"""

from __future__ import annotations

from custom_components.mxz_coordinator.grid import Grid
from custom_components.mxz_coordinator.head_writes import (
    HEAD_WRITE_MODE,
    field_shown,
    same_as,
)

F = "°F"
PLAIN = Grid(system_unit=F, target_step=1.0, clamp_min=59.0, clamp_max=88.0)
# A 0.5 °C head in a °F house: 64.4 °F is where 64 °F latches.
CN105 = Grid(system_unit=F, target_step=1.0, clamp_min=59.0, clamp_max=88.0, native_step=0.5, native_unit="°C")
SHOWS = {"target_temp_low": 68.0, "target_temp_high": "70.0", "temperature": None}


def test_what_a_head_shows_for_each_field() -> None:
    assert field_shown("cool", SHOWS, HEAD_WRITE_MODE) == "cool"
    assert field_shown("cool", SHOWS, "target_temp_low") == 68.0
    assert field_shown("cool", SHOWS, "target_temp_high") == 70.0
    assert field_shown("cool", SHOWS, "temperature") is None
    for mode in (None, "unavailable", "unknown"):
        assert field_shown(mode, SHOWS, HEAD_WRITE_MODE) is None


def test_the_mode_compares_as_it_is_and_a_setpoint_on_the_heads_grid() -> None:
    assert same_as(HEAD_WRITE_MODE, CN105)("cool", "cool")
    assert not same_as(HEAD_WRITE_MODE, CN105)("cool", "heat")
    assert same_as("target_temp_low", CN105)(64.4, 64.0)
    assert not same_as("target_temp_low", PLAIN)(64.6, 64.0)
