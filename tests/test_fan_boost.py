"""fan_latch.fan_boost, a local delivery's fan step in order, called directly: no pytest-homeassistant.

Each expectation is the rule as the fan hold states it: with boost off, no auto on the head
(``FanLadder.auto``, None for a head with no fan list or no auto in it) or no speed showing, nothing is read or done; otherwise the head's report goes to the
echo memory first, then ``fan_step`` decides with the settings read after that, its hold is
kept, and a token to send is remembered before it is sent. The ladder and settings are those of
tests/test_fan_latch.py. Every value is invented.
"""

from __future__ import annotations

from typing import Any

import pytest

from custom_components.mxz_coordinator.const import FAN_AUTO, MODE_COOL, MODE_FAN_ONLY
from custom_components.mxz_coordinator.fan_latch import (
    EchoCaughtUp,
    FanLatch,
    FanLimits,
    FanReports,
    KeepLatch,
    SendFan,
    WroteFan,
    fan_boost,
    fan_step,
)
from custom_components.mxz_coordinator.head_writes import FanEchoState
from tests.test_fan_latch import LIMITS, MEDIUM


def _never(*_args: object) -> Any:
    raise AssertionError("read where it decides nothing")


def _driving() -> FanLatch:
    return FanLatch(echo=FanEchoState("medium", "low"), held=False, rung=MEDIUM)


@pytest.mark.parametrize(
    ("boost", "auto", "observed"),
    [(False, FAN_AUTO, "medium"), (True, None, "low"), (True, FAN_AUTO, None)],
    ids=["boost_off", "no_auto", "no_speed"],
)
def test_nothing_is_read_or_done_without_a_fan_to_drive(boost, auto, observed) -> None:
    steps = fan_boost(_never, observed, MODE_COOL, 4.0, boost=boost, auto=auto, limits=_never)
    assert steps == ()


def test_a_room_far_off_target_climbs_a_rung_kept_then_remembered_then_sent() -> None:
    latch = _driving()
    expected, token = fan_step(_driving(), "medium", MODE_COOL, 3.2, limits=LIMITS)
    assert token == "middle"
    steps = fan_boost(lambda: latch, "medium", MODE_COOL, 3.2, boost=True, auto=FAN_AUTO, limits=lambda: LIMITS)
    kept, wrote, sent = steps[-3:]
    assert (wrote, sent) == (WroteFan("middle"), SendFan("middle"))
    assert isinstance(kept, KeepLatch)
    assert (kept.latch.held, kept.latch.rung) == (expected.held, expected.rung)
    assert (kept.latch.echo.last, kept.latch.echo.prior) == ("medium", "low")  # wrote comes after


def test_a_held_head_keeps_its_hold_and_is_sent_nothing() -> None:
    held = FanLatch(echo=FanEchoState("medium", "low"), held=True)
    steps = fan_boost(lambda: held, "quiet", MODE_COOL, 4.0, boost=True, auto=FAN_AUTO, limits=lambda: LIMITS)
    assert [type(step) for step in steps if not isinstance(step, EchoCaughtUp)] == [KeepLatch]
    (kept,) = [step for step in steps if isinstance(step, KeepLatch)]
    assert kept.latch.held is True


def test_a_speed_the_head_already_shows_is_not_sent_again() -> None:
    latch = FanLatch(echo=FanEchoState(FAN_AUTO, FAN_AUTO), held=False)
    steps = fan_boost(lambda: latch, FAN_AUTO, MODE_FAN_ONLY, 0.0, boost=True, auto=FAN_AUTO, limits=lambda: LIMITS)
    assert not any(isinstance(step, (WroteFan, SendFan)) for step in steps)


def test_the_report_reaches_the_echo_before_the_settings_are_read() -> None:
    echo = FanEchoState("high", "medium")
    latch = FanLatch(echo=echo, reports=FanReports(preceding=("low", "medium", "high")), held=False, rung=MEDIUM)
    order: list[str] = []

    def limits() -> FanLimits:
        order.append(f"limits after echo at {echo.last}/{echo.prior}/{list(latch.reports.preceding)}")
        return LIMITS

    # The head shows "high", MXZ's last write: the writes before it are behind it for good.
    steps = fan_boost(lambda: latch, "high", MODE_COOL, 2.2, boost=True, auto=FAN_AUTO, limits=limits)
    assert order == ["limits after echo at high/medium/['high']"]
    assert steps[0] == EchoCaughtUp()


def test_no_echo_change_publishes_nothing_first() -> None:
    latch = _driving()
    steps = fan_boost(lambda: latch, "medium", MODE_COOL, 2.2, boost=True, auto=FAN_AUTO, limits=lambda: LIMITS)
    assert EchoCaughtUp() not in steps
    assert isinstance(steps[0], KeepLatch)
