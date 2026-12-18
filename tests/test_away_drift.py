"""Away runs through the coordinator, with invented sensors and climate heads."""

import pytest
from homeassistant.core import HomeAssistant

from tests.test_drive import INHIBIT, SENSOR_A, _set_hold
from tests.test_floor import Floor, _setup


async def _away(home: Floor, source: str, on: bool) -> None:
    if source == "standby":
        await _set_hold(home.hass, "on" if on else "off")
        await home.compute()
    else:
        await home.switch("_eco_idle", on)
    assert home.coord.eco_active() is on


async def _house(hass: HomeAssistant, **options) -> Floor:
    await _set_hold(hass, "off")
    return await _setup(
        hass, metric=True, floors=((None, None), (None, None)),
        inhibit_entity=INHIBIT, inhibit_action="eco",
        eco_heat_min=15.0, eco_cool_max=26.0, **options,
    )


@pytest.mark.parametrize("source", ["switch", "standby"])
@pytest.mark.parametrize(
    ("mode", "readings"),
    [
        ("heat", [15, 14.9, 15, 14.9, 15.1, 15, 15.4, 15.5, 15]),
        ("cool", [26, 26.1, 26, 26.1, 25.9, 26, 25.6, 25.5, 26]),
    ],
)
async def test_small_excursions_start_one_run(
    hass: HomeAssistant, source: str, mode: str, readings: list[float],
) -> None:
    """A tenth of a degree across the limit starts one half-degree recovery."""
    home = await _house(hass)
    await _away(home, source, True)
    modes = []
    for reading in readings:
        await home.temp(SENSOR_A, reading)
        modes.append(hass.states.get(home.a).state)
    assert modes == ["off", mode, mode, mode, mode, mode, mode, "off", "off"]
