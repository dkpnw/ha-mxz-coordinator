"""Leave the head on at target: ``HeadDrivers`` owns the per-head guard (Discussion #166, Ask 1,
design sections 7 and 11 row 3), as it owns Ask 2's parked setpoint guard.

Nothing in the integration calls the guard yet (PR 4 wires the option), so these tests drive
``HeadDrivers`` directly on a real coordinator:

* eligibility reads the head's integration from the entity registry with the test Ask 2 uses
  (a local head on ESPHome), so a single-setpoint ESPHome head is eligible, a range ESPHome
  head is not, and neither is a local head on another integration or a cloud head;
* the guard lives as long as one start: a stop lasts until the next start, and a reload starts
  with every head eligible again;
* a stop logs one warning and raises one repair issue (a warning, not fixable) per head, in
  words that exist in both string files with every placeholder they use, and the issue is
  cleared when the coordinator retires, as the cloud head issue is;
* diagnostics show the guard's counts for a head it has a record of, and nothing new for any
  other head;
* the overrun has one named wakeup per head (``leave_alone``), armed at its deadline on the
  clock the check is handed, which asks for a compute when it runs, and cancelled whenever
  nothing is timed any more: the run or the overrun breaks, the plan stops leaving the head
  on, the head trips, or it is stopped for mode changes.

Every room, head and value is invented.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

import pytest
from homeassistant.components.climate import HVACMode
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from custom_components.mxz_coordinator.const import (
    DOMAIN,
    HEAD_TYPE_CLOUD,
    LEAVE_ALONE_OVERRUN_SECONDS,
    MODE_COOL,
    MODE_HEAT,
    MODE_OFF,
    ZONE_HEAD_TYPE,
)
from tests.clocks import time_approx
from tests.cloud_heads import (
    ESPHOME,
    MELCLOUD,
    ComfortHead,
    MelcloudHead,
    register,
    setup_rooms,
)
from tests.peek import debug_view

_COMPONENT = Path("custom_components/mxz_coordinator")
TARGET = 21.0  # the test lanes' system unit is °C: the overrun line is 1 °C


def _issues(hass: HomeAssistant) -> list[ir.IssueEntry]:
    return [
        issue for (domain, _id), issue in ir.async_get(hass).issues.items()
        if domain == DOMAIN and issue.translation_key.startswith("leave_alone")
    ]


async def _three_rooms(hass: HomeAssistant) -> tuple[Any, Any, Any, Any]:
    """A single-setpoint ESPHome head, a range ESPHome head and a single-setpoint head on
    another integration, each a local room."""
    one = MelcloudHead("one", mode=HVACMode.HEAT)
    ranged = ComfortHead("ranged", mode=HVACMode.HEAT)
    other = MelcloudHead("other", mode=HVACMode.HEAT)
    await register(hass, {ESPHOME: [one, ranged], MELCLOUD: [other]})
    entry = await setup_rooms(hass, [(one, {}), (ranged, {}), (other, {})])
    return entry, one, ranged, other


def _trip(heads: Any, head: str, at: float) -> str | None:
    heads.leave_alone_left(head, MODE_HEAT)
    over = {"temp": TARGET + 1.0, "target": TARGET, "running": MODE_HEAT}
    heads.leave_alone_overrun(head, **over, clock=at)
    return heads.leave_alone_overrun(head, **over, clock=at + LEAVE_ALONE_OVERRUN_SECONDS)


async def test_eligibility_is_read_from_the_registry_as_the_parked_setpoint_reads_it(
    hass: HomeAssistant,
) -> None:
    entry, one, ranged, other = await _three_rooms(hass)
    heads = entry.runtime_data.heads

    assert heads.leave_alone_ineligible(one.entity_id, reports_action=True) is None
    assert heads.leave_alone_ineligible(one.entity_id, reports_action=False) == "no_hvac_action"
    assert heads.leave_alone_ineligible(ranged.entity_id, reports_action=True) == "range_head"
    assert heads.leave_alone_ineligible(other.entity_id, reports_action=True) == "not_esphome"
    assert heads.leave_alone_ineligible("climate.invented_missing", reports_action=True) == (
        "not_esphome"
    )


async def test_a_cloud_head_is_not_eligible(hass: HomeAssistant) -> None:
    cloud = MelcloudHead("cloud", mode=HVACMode.HEAT)
    await register(hass, {MELCLOUD: [cloud]})
    entry = await setup_rooms(hass, [(cloud, {ZONE_HEAD_TYPE: HEAD_TYPE_CLOUD})])

    assert entry.runtime_data.heads.leave_alone_ineligible(
        cloud.entity_id, reports_action=True,
    ) == "not_esphome"


async def test_an_overrun_stop_warns_once_raises_one_issue_and_lasts_until_the_next_start(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture,
) -> None:
    entry, one, ranged, _other = await _three_rooms(hass)
    heads = entry.runtime_data.heads
    caplog.set_level(logging.WARNING)

    assert _trip(heads, one.entity_id, 0.0) == "tripped"
    assert _trip(heads, one.entity_id, 3600.0) == "tripped"
    assert heads.leave_alone_due(one.entity_id) is None
    assert heads.leave_alone_stopped(one.entity_id) is None
    assert _issues(hass) == []
    assert _trip(heads, one.entity_id, 7200.0) == "stopped"
    assert _trip(heads, one.entity_id, 10800.0) is None

    assert heads.leave_alone_stopped(one.entity_id) == "overrun"
    assert heads.leave_alone_stopped(ranged.entity_id) is None
    warnings = [r for r in caplog.records if one.entity_id in r.getMessage() and "left on" in r.getMessage()]
    assert len(warnings) == 1
    assert warnings[0].levelno == logging.WARNING
    (issue,) = _issues(hass)
    assert issue.translation_key == "leave_alone_overrun"
    assert issue.severity == ir.IssueSeverity.WARNING
    assert issue.is_fixable is False
    assert issue.translation_placeholders["room"] == "Room 1"
    assert issue.translation_placeholders["head"] == one.entity_id

    rooms = (await debug_view(hass, entry))["rooms"]
    assert rooms["primary"]["leave_alone"] == {
        "trips": 3, "mode_changes": 0, "stopped_reason": "overrun",
    }
    assert "leave_alone" not in rooms["secondary"]
    assert "leave_alone" not in rooms["zone_3"]

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert _issues(hass) == []
    heads = entry.runtime_data.heads
    assert heads.leave_alone_stopped(one.entity_id) is None
    assert heads.leave_alone_ineligible(one.entity_id, reports_action=True) is None
    assert "leave_alone" not in (await debug_view(hass, entry))["rooms"]["primary"]


async def test_a_mode_change_stop_raises_its_own_issue_and_unload_clears_it(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture,
) -> None:
    entry, one, _ranged, _other = await _three_rooms(hass)
    heads = entry.runtime_data.heads
    caplog.set_level(logging.WARNING)

    heads.leave_alone_left(one.entity_id, MODE_HEAT)
    heads.leave_alone_report(one.entity_id, MODE_HEAT, 0.0)
    for at in (100.0, 200.0, 300.0):
        heads.leave_alone_report(one.entity_id, MODE_OFF, at)
        heads.leave_alone_report(one.entity_id, MODE_HEAT, at + 30.0)

    assert heads.leave_alone_stopped(one.entity_id) == "mode_changes"
    (issue,) = _issues(hass)
    assert issue.translation_key == "leave_alone_mode_changes"
    assert len([r for r in caplog.records if "left on" in r.getMessage()]) == 1

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert _issues(hass) == []


_WAIT = "leave_alone"
_OVER = {"temp": TARGET + 1.0, "target": TARGET, "running": MODE_HEAT}


async def _held_rooms(hass: HomeAssistant) -> tuple[Any, Any, Any]:
    """``_three_rooms`` with the overrun wakeup held off the loop: it runs only when fired."""
    entry, one, ranged, _other = await _three_rooms(hass)
    coord = entry.runtime_data
    coord.clock.held.add(_WAIT)
    return coord, one, ranged


async def test_the_overrun_wakeup_is_armed_at_the_deadline_and_asks_for_a_compute(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch,
) -> None:
    coord, one, ranged = await _held_rooms(hass)
    heads = coord.heads
    asked: list[str] = []

    async def request() -> None:
        asked.append("request")

    monkeypatch.setattr(coord, "async_request_refresh", request)

    heads.leave_alone_left(one.entity_id, MODE_HEAT)
    assert heads.leave_alone_overrun(one.entity_id, **_OVER, clock=1000.0) is None
    assert coord.clock.keys(_WAIT) == {one.entity_id}
    assert coord.clock.armed(_WAIT)[-1].delay == time_approx(LEAVE_ALONE_OVERRUN_SECONDS)
    # A later check that still sees it re-arms the same deadline, on the clock it is handed.
    heads.leave_alone_overrun(one.entity_id, **_OVER, clock=1100.0)
    assert coord.clock.keys(_WAIT) == {one.entity_id}
    assert coord.clock.armed(_WAIT)[-1].delay == time_approx(LEAVE_ALONE_OVERRUN_SECONDS - 100.0)
    assert heads.leave_alone_due(one.entity_id) == time_approx(1000.0 + LEAVE_ALONE_OVERRUN_SECONDS)

    coord.clock.armed(_WAIT)[-1].fire()
    await hass.async_block_till_done()
    assert asked == ["request"]
    assert coord.clock.keys(_WAIT) == set()
    # One wait per head: the other head's timing is its own.
    heads.leave_alone_left(ranged.entity_id, MODE_HEAT)
    heads.leave_alone_overrun(ranged.entity_id, **_OVER, clock=0.0)
    assert coord.clock.keys(_WAIT) == {ranged.entity_id}


@pytest.mark.parametrize(
    "ends",
    ["the run breaks", "the overrun breaks", "the plan stops leaving it on",
     "the plan leaves it on in another mode", "it trips"],
)
async def test_the_overrun_wakeup_is_cancelled_once_nothing_is_timed(
    hass: HomeAssistant, ends: str,
) -> None:
    coord, one, ranged = await _held_rooms(hass)
    heads = coord.heads
    for head in (one.entity_id, ranged.entity_id):
        heads.leave_alone_left(head, MODE_HEAT)
        heads.leave_alone_overrun(head, **_OVER, clock=0.0)
    assert coord.clock.keys(_WAIT) == {one.entity_id, ranged.entity_id}
    armed = coord.clock.armed(_WAIT)[0]
    assert armed.key == one.entity_id

    if ends == "the run breaks":
        heads.leave_alone_overrun(one.entity_id, **{**_OVER, "running": None}, clock=10.0)
    elif ends == "the overrun breaks":
        heads.leave_alone_overrun(one.entity_id, **{**_OVER, "temp": TARGET}, clock=10.0)
    elif ends == "the plan stops leaving it on":
        heads.leave_alone_left(one.entity_id, None)
    elif ends == "the plan leaves it on in another mode":
        heads.leave_alone_left(one.entity_id, MODE_COOL)
    else:
        assert heads.leave_alone_overrun(
            one.entity_id, **_OVER, clock=LEAVE_ALONE_OVERRUN_SECONDS,
        ) == "tripped"

    assert heads.leave_alone_due(one.entity_id) is None
    assert coord.clock.keys(_WAIT) == {ranged.entity_id}
    assert armed.cancelled is True


async def test_a_mode_change_stop_cancels_the_overrun_wakeup(hass: HomeAssistant) -> None:
    coord, one, _ranged = await _held_rooms(hass)
    heads = coord.heads
    heads.leave_alone_left(one.entity_id, MODE_HEAT)
    heads.leave_alone_report(one.entity_id, MODE_HEAT, 0.0)
    heads.leave_alone_overrun(one.entity_id, **_OVER, clock=0.0)
    for at in (10.0, 100.0):
        heads.leave_alone_report(one.entity_id, MODE_OFF, at)
        heads.leave_alone_report(one.entity_id, MODE_HEAT, at + 30.0)
    # Two changes: still timed, still armed.
    assert coord.clock.keys(_WAIT) == {one.entity_id}

    heads.leave_alone_report(one.entity_id, MODE_OFF, 200.0)
    heads.leave_alone_report(one.entity_id, MODE_HEAT, 230.0)

    assert heads.leave_alone_stopped(one.entity_id) == "mode_changes"
    assert coord.clock.keys(_WAIT) == set()


async def test_a_head_that_is_not_timed_arms_no_wakeup(hass: HomeAssistant) -> None:
    coord, one, ranged = await _held_rooms(hass)
    heads = coord.heads
    heads.leave_alone_overrun(one.entity_id, **_OVER, clock=0.0)  # never left on
    heads.leave_alone_left(ranged.entity_id, MODE_HEAT)
    heads.leave_alone_overrun(ranged.entity_id, **{**_OVER, "running": None}, clock=0.0)
    heads.leave_alone_report(ranged.entity_id, MODE_OFF, 5.0)

    assert coord.clock.keys(_WAIT) == set()
    assert coord.clock.armed(_WAIT) == []


@pytest.mark.parametrize("name", ["strings.json", "translations/en.json"])
@pytest.mark.parametrize("key", ["leave_alone_overrun", "leave_alone_mode_changes"])
def test_each_stop_has_its_words(name: str, key: str) -> None:
    text = json.loads((_COMPONENT / name).read_text(encoding="utf-8"))["issues"][key]

    assert set(text) == {"title", "description"}
    used = set(re.findall(r"{(\w+)}", text["title"] + text["description"]))
    assert used <= {"room", "head", "overrun"}
    assert "{room}" in text["title"]
    assert "{head}" in text["description"]


async def test_each_raised_stop_supplies_every_placeholder_its_words_use(
    hass: HomeAssistant,
) -> None:
    strings = json.loads((_COMPONENT / "strings.json").read_text(encoding="utf-8"))["issues"]
    entry, one, ranged, _other = await _three_rooms(hass)
    heads = entry.runtime_data.heads
    for at in (0.0, 1000.0, 2000.0):
        _trip(heads, one.entity_id, at)
    heads.leave_alone_left(ranged.entity_id, MODE_HEAT)
    heads.leave_alone_report(ranged.entity_id, MODE_HEAT, 0.0)
    for at in (100.0, 200.0, 300.0):
        heads.leave_alone_report(ranged.entity_id, MODE_OFF, at)
        heads.leave_alone_report(ranged.entity_id, MODE_HEAT, at + 30.0)

    raised = _issues(hass)
    assert {issue.translation_key for issue in raised} == {
        "leave_alone_overrun", "leave_alone_mode_changes",
    }
    for issue in raised:
        text = strings[issue.translation_key]
        used = set(re.findall(r"{(\w+)}", text["title"] + text["description"]))
        assert used <= set(issue.translation_placeholders)
    overrun = next(i for i in raised if i.translation_key == "leave_alone_overrun")
    assert overrun.translation_placeholders["overrun"] == "1 °C"
