"""CloudDriver.async_deliver's fan step, on a stand-in host with the real fan hold.

The real driver and the real ``FanHold`` run; the host around them is a stand-in that logs the
head's writes. A cloud head sent heat or cool that MXZ is not running (its room is satisfied)
has its fan handed back to auto, as a head idling in fan_only has it, and that write is no boost
step: it does not stamp the one-rung-per-step clock (``CloudHead.fan_at``). Its room's own run
is boosted one rung and stamps the clock. The same head is not pushed past its target by the
room's drive offset either: only a run is. Today's plan never sends heat or cool to a satisfied
room; the driver is handed it directly.

Each expectation is the rule stated above, not a reading of the code. Invented head only.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from homeassistant.components.climate import ClimateEntityFeature
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant

from custom_components.mxz_coordinator.cloud import CloudHead
from custom_components.mxz_coordinator.const import (
    ENGAGE_SATISFIED,
    FAN_AUTO,
    IDLE_ACTION_OFF,
    MODE_COOL,
    MODE_HEAT,
)
from custom_components.mxz_coordinator.fan_hold import FanHold
from custom_components.mxz_coordinator.grid import Grid
from custom_components.mxz_coordinator.heads import CloudDriver
from tests.clocks import time_approx

HEAD = "climate.invented_cloud_head"
CLOCK = 1000.0
# The target the room's command carries, as its low and high edge alike.
TARGET = 70.0
FAN_MODES = ["auto", "quiet", "low", "medium", "high"]


class Heads:
    """A head on a whole °F grid with a wide band: nothing is clamped."""

    def read(self, climate_id: str) -> Grid:
        return Grid(
            system_unit=UnitOfTemperature.FAHRENHEIT, target_step=1.0,
            clamp_min=50.0, clamp_max=90.0,
        )

    def already_at(self, climate_id: str, reported: float | None, desired: float) -> bool:
        return self.read(climate_id).already_at(reported, desired)


class Deliveries:
    def __init__(self, log: list[tuple[str, dict[str, Any]]]) -> None:
        self._log = log

    def owned(self, delivery: object) -> bool:
        return True

    async def async_send(self, climate_id: str, service: str, data: dict[str, Any]) -> None:
        self._log.append((service, data))


class Host:
    """The coordinator members ``CloudDriver.async_deliver`` and ``FanHold`` read or call.

    Fan boost on: a rung up at 1, 2, 3 and 4 °F off target, down below 0.5, 1.5, 2.5 and 3.5.
    """

    fan_boost_enable = True
    fan_boost_max = "high"
    fan_up_at = (1.0, 2.0, 3.0, 4.0)
    fan_down_at = (0.5, 1.5, 2.5, 3.5)
    eco_idle = False
    idle_action = IDLE_ACTION_OFF
    restored_coordinator_on = True
    inhibited = False
    temp_unit = UnitOfTemperature.FAHRENHEIT
    celsius = False

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.log: list[tuple[str, dict[str, Any]]] = []
        self.deliveries = Deliveries(self.log)
        self.config_entry = SimpleNamespace(created_at=None)
        self.room_state = SimpleNamespace(changed=lambda: None)
        self.floor = SimpleNamespace(accepted=lambda climate_id, delivery: None)
        self.fan = FanHold(self)  # type: ignore[arg-type]

    def clock(self) -> float:
        return CLOCK

    def eco_active(self) -> bool:
        return False

    def fan_boost_range(self, climate_id: str) -> tuple[str | None, str | None]:
        return None, None  # no room limits

    def note_head_act(self, *args: Any) -> None:
        pass

    def publish_delivery(self, climate_id: str | None = None) -> None:
        pass


async def _deliver(
    hass: HomeAssistant,
    act: str,
    engage: str,
    *,
    delta: float,
    drive_offset: float = 0.0,
    features: int = ClimateEntityFeature.FAN_MODE,
) -> tuple[list[tuple[str, dict[str, Any]]], CloudHead]:
    """One delivery to a cloud head that shows ``act`` at the room's target, on the fan speed
    "low" that MXZ boosted it to; its confirm wait is over. The room's drive offset is
    ``drive_offset``. The head advertises fan control (``features``), as one that lists fan
    speeds does in Home Assistant."""
    hass.states.async_set(HEAD, act, {
        "supported_features": int(features), "temperature": TARGET,
        "fan_mode": "low", "fan_modes": FAN_MODES,
    })
    host = Host(hass)
    host.fan.sent(HEAD, "low")
    record = CloudHead(write_interval=60.0, confirm_wait=60.0, window_until=0.0, startup=False)
    zone = SimpleNamespace(climate_id=HEAD, drive_offset=drive_offset)
    driver = CloudDriver(
        zone, host, Heads(), record, "invented_issue", 0.0, lambda: None,  # type: ignore[arg-type]
    )
    await driver.async_deliver(object(), act, TARGET, TARGET, delta, engage)  # type: ignore[arg-type]
    return host.log, record


@pytest.mark.parametrize("act", [MODE_COOL, MODE_HEAT])
async def test_a_satisfied_head_left_in_heat_or_cool_gets_auto_and_no_boost_step(
    hass: HomeAssistant, act: str,
) -> None:
    log, record = await _deliver(hass, act, ENGAGE_SATISFIED, delta=0.2)
    assert log == [("set_fan_mode", {"fan_mode": FAN_AUTO})]
    assert record.fan_at is None


@pytest.mark.parametrize("act", [MODE_COOL, MODE_HEAT])
async def test_its_rooms_own_run_is_stepped_one_rung_and_stamps_the_step(
    hass: HomeAssistant, act: str,
) -> None:
    """The control: at 0.2 °F off target the run's ladder wants the bottom rung, and one step
    from low goes to quiet."""
    log, record = await _deliver(hass, act, act, delta=0.2)
    assert log == [("set_fan_mode", {"fan_mode": "quiet"})]
    assert record.fan_at == time_approx(CLOCK)


@pytest.mark.parametrize("engage", [ENGAGE_SATISFIED, MODE_COOL])
async def test_a_head_that_doesnt_advertise_fan_control_is_sent_no_fan(
    hass: HomeAssistant, engage: str,
) -> None:
    """Negative for the two above: the same head listing speeds without the fan feature gets
    no fan command, neither the hand-back nor a step: Home Assistant (2024.12, read in its
    source) registers set_fan_mode only for an entity with the fan feature."""
    log, record = await _deliver(hass, MODE_COOL, engage, delta=0.2, features=0)
    assert [service for service, _ in log if service == "set_fan_mode"] == []
    assert record.fan_at is None


def _setpoints(log: list[tuple[str, dict[str, Any]]]) -> list[float]:
    return [data["temperature"] for service, data in log if service == "set_temperature"]


@pytest.mark.parametrize("act", [MODE_COOL, MODE_HEAT])
async def test_a_satisfied_head_left_in_heat_or_cool_is_not_driven_past_its_target(
    hass: HomeAssistant, act: str,
) -> None:
    """With a 2 °F drive offset, the head already at the room's target is sent no setpoint."""
    log, _ = await _deliver(hass, act, ENGAGE_SATISFIED, delta=0.2, drive_offset=2.0)
    assert _setpoints(log) == []


@pytest.mark.parametrize(("act", "driven"), [(MODE_COOL, 68.0), (MODE_HEAT, 72.0)])
async def test_its_rooms_own_run_is_driven_past_its_target(
    hass: HomeAssistant, act: str, driven: float,
) -> None:
    """The control: a run is pushed 2 °F past the target of 70, down in cool and up in heat."""
    log, _ = await _deliver(hass, act, act, delta=0.2, drive_offset=2.0)
    assert _setpoints(log) == [driven]
