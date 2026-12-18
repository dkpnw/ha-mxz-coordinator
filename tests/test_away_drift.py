"""Away runs through the coordinator, with invented sensors and climate heads."""

import pytest
from homeassistant.core import HomeAssistant

from tests.test_drive import INHIBIT, SENSOR_A, SENSOR_B, MockHeadC, _set_hold
from tests.test_floor import Floor, _setup
from tests.test_issue18_drift import _set_drift
from tests.test_startup_continuity import _shutdown, _startup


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
        **{"eco_heat_min": 15.0, "eco_cool_max": 26.0, **options},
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


@pytest.mark.parametrize("source", ["switch", "standby"])
async def test_change_of_limits_starts_fresh(hass: HomeAssistant, source: str) -> None:
    # Both bands can continue heating at 20.75, but neither would start there.
    home = await _house(hass, eco_heat_min=20.5)
    await home.temp(SENSOR_A, 19)
    await home.temp(SENSOR_A, 20.75)
    assert hass.states.get(home.a).state == "heat"
    await _away(home, source, True)
    assert hass.states.get(home.a).state == "off"
    await home.temp(SENSOR_A, 19)
    await home.temp(SENSOR_A, 20.75)
    assert hass.states.get(home.a).state == "heat"
    await _away(home, source, False)
    assert home.zone(0)["engage"] == "satisfied"
    assert hass.states.get(home.a).state == "fan_only"


async def test_overlapping_switch_and_standby_keep_one_run(hass: HomeAssistant) -> None:
    home = await _house(hass)
    await _away(home, "switch", True)
    await home.temp(SENSOR_A, 14)
    await home.temp(SENSOR_A, 15.2)
    await _away(home, "standby", True)
    assert hass.states.get(home.a).state == "heat"
    await home.switch("_eco_idle", False)
    assert hass.states.get(home.a).state == "heat"


@pytest.mark.parametrize("source", ["switch", "standby"])
@pytest.mark.parametrize(("mode", "start", "inside", "stop"), [
    ("heat", 14.9, 15.2, 15.5), ("cool", 26.1, 25.8, 25.5),
])
async def test_restart_resumes_only_the_running_head(
    hass: HomeAssistant, source: str, mode: str, start: float, inside: float, stop: float,
) -> None:
    home = await _house(hass, enable=("_primary_enable", "_secondary_enable", "_coordinator_enable"))
    await _away(home, source, True)
    await home.temp(SENSOR_A, start)
    await home.temp(SENSOR_A, inside)
    await home.temp(SENSOR_B, inside)
    assert [hass.states.get(cid).state for cid in (home.a, home.b)] == [mode, "off"]
    await _shutdown(hass, home.entry)
    await _startup(hass, home.entry)
    await home.compute()
    assert home.coord.eco_active()
    assert [hass.states.get(cid).state for cid in (home.a, home.b)] == [mode, "off"]
    await home.temp(SENSOR_A, stop)
    assert hass.states.get(home.a).state == "off"
    await home.temp(SENSOR_B, start)
    assert hass.states.get(home.b).state == mode


@pytest.mark.parametrize(("mode", "start", "inside", "stop"), [
    ("heat", 19.9, 20.24, 20.25), ("cool", 20.6, 20.26, 20.25),
    ("heat", 19.9, 19.99, 20.0), ("cool", 20.1, 20.01, 20.0),
])
async def test_close_and_equal_limits_stop_at_the_midpoint(
    hass: HomeAssistant, mode: str, start: float, inside: float, stop: float,
) -> None:
    home = await _house(hass, temps=(stop, 21), eco_heat_min=20, eco_cool_max=20.5 if stop == 20.25 else 20)
    await _away(home, "switch", True)
    await home.temp(SENSOR_A, start)
    await home.temp(SENSOR_A, inside)
    assert hass.states.get(home.a).state == mode
    await home.temp(SENSOR_A, stop)
    assert hass.states.get(home.a).state == "off"


class WholeDegrees(MockHeadC):
    _attr_target_temperature_step = 1.0
    _attr_min_temp = 16
    _attr_max_temp = 27


@pytest.mark.parametrize(("mode", "reading", "low", "high", "expected"), [
    ("heat", 16.9, 17, 26, 18), ("cool", 26.1, 15, 26, 25),
    ("heat", 9.9, 10, 26, 16), ("cool", 29.1, 15, 29, 27),
])
async def test_head_step_and_native_limits(
    hass: HomeAssistant, mode: str, reading: float, low: float, high: float, expected: float,
) -> None:
    home = await _house(
        hass, head_cls=WholeDegrees, engage_deadband=0.25, eco_heat_min=low, eco_cool_max=high,
    )
    await _away(home, "switch", True)
    await home.temp(SENSOR_A, reading)
    head = hass.states.get(home.a)
    assert head.state == mode
    key = "target_temp_low" if mode == "heat" else "target_temp_high"
    assert head.attributes[key] == expected


@pytest.mark.parametrize("override", [False, True])
async def test_away_drift_applies_to_both_sides_of_every_room(
    hass: HomeAssistant, override: bool,
) -> None:
    home = await _house(
        hass, enable=("_primary_enable", "_secondary_enable", "_coordinator_enable"),
        zone_extra=({"drift_cooler_by": 1.5, "dual_setpoint": True}, {}),
        drift_warmer_by=2, **({"eco_drift": 0.25} if override else {}),
    )
    await _set_drift(hass, home.entry, 1)
    await _away(home, "standby", True)
    usual = [(1.5, 1), (0.5, 2)]
    for i, sensor in enumerate((SENSOR_A, SENSOR_B)):
        row = home.zone(i)
        heat, cool = (0.25, 0.25) if override else usual[i]
        assert (row["drift_heat"], row["drift_cool"]) == (heat, cool)
        if override:
            assert row["drift_heat_from"] == row["drift_cool_from"] == "eco_drift"
        # The first room's own drift gives way to Away drift (docs/FEATURES.md).
        assert row["drift_source"] == ("global" if override or i else "room")
        cid = (home.a, home.b)[i]
        for mode, start, stop, key, expected in (
            ("heat", 14.9, 15 + heat, "target_temp_low", 15.5 if override else 15 + heat),
            ("cool", 26.1, 26 - cool, "target_temp_high", 25.5 if override else 26 - cool),
        ):
            await home.temp(sensor, start)
            assert hass.states.get(cid).attributes[key] == expected
            await home.temp(sensor, stop + (-0.1 if mode == "heat" else 0.1))
            assert hass.states.get(cid).state == mode
            await home.temp(sensor, stop)
            assert hass.states.get(cid).state == "off"
    await _away(home, "standby", False)
    assert [(home.zone(i)["drift_heat"], home.zone(i)["drift_cool"]) for i in range(2)] == usual


async def test_standby_eco_disables_fan_boost_until_release(hass: HomeAssistant) -> None:
    home = await _house(hass, fan_boost_enable=True)
    fan = home.coord.fan
    ladder = fan.ladder(home.a)
    assert not fan._limits(ladder).eco_idle
    await _away(home, "standby", True)
    assert not home.coord.eco_idle
    assert fan._limits(ladder).eco_idle
    await _away(home, "standby", False)
    assert not fan._limits(ladder).eco_idle


@pytest.mark.parametrize("source", ["switch", "standby"])
async def test_finish_first_keeps_a_run_that_qualifies_again_on_exit(
    hass: HomeAssistant, source: str,
) -> None:
    home = await _house(hass, enable=("_primary_enable", "_secondary_enable", "_coordinator_enable"))
    await _away(home, source, True)
    await home.temp(SENSOR_A, 19)
    await home.temp(SENSOR_B, 27)
    assert hass.states.get(home.b).state == "cool"
    # At 19 and 27 both rooms make fresh comfort calls. The second room is
    # already cooling and the first is under the 3 °C cut-in distance.
    await _away(home, source, False)
    assert hass.states.get(home.b).state == "cool"
    assert hass.states.get(home.a).state != "heat"
    await home.temp(SENSOR_B, 21)
    assert hass.states.get(home.a).state == "heat"
