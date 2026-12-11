"""A house, its people and an oracle for the never-off rule (#198, #199,
custom_components/mxz_coordinator/never_off.py): Leave the head on at target never parks a
running head unless a person asked or a safety rule acts.

``open_house`` builds a fresh entry for one example (``tests/left_on.py``: a °C home, room 1
with the option and room 2 plain, idle action off after dry, Accept changes made at the head
on) and leaves room 1's head on in heat at its target. ``drive`` runs one step of what happens
in a house:

* ``("drop", s)``: the room's sensor drops out for ``s`` seconds (well under, around and well
  past the 90 s hold);
* ``("reboot", s)``: the head's node reboots: the head is unavailable for up to 4 s and the
  sensor, which reads the head, is unknown for ``s`` seconds (#199's 13 s);
* ``("head_off", s)``: a person turns the head off at the wall and on again ``s`` seconds later
  (#198's 6 s, and around 300 s);
* ``("enable", context, s)``: a person turns the room's enable off and on ``s`` seconds later,
  with a person's context or as a bare call (#198's calls had none);
* ``("start", "reload" | "restart")``: the entry reloads, or Home Assistant restarts;
* ``("temp", t)``: the room reads ``t`` (calling, or at its target); ``("wait", s)``: time passes.

The oracle is the world this module keeps, not MXZ's own state. Every call that would park
room 1's head (``off`` or ``fan_only``) is seen as it goes out, with the head's state at that
moment (:class:`World`), and judged (:attr:`Park.allowed`): it may go out only while the head
is not running heat or cool, while the person has the room's enable off, or while the room's
sensor has been unreadable for the 90 s hold or more. ``run_steps`` checks after every step that
(1) no park reached a running head of a room left on, and (2) none went out for a reason that
had already cleared (a reading that came back, an enable turned on again); the never-off guard
refused nothing either (its WARNING is the evidence), so the plan itself is right and the guard
is only the backstop.

All rooms, heads, sensors and values are invented.
"""


from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import pytest
from homeassistant.components.climate import HVACMode
from homeassistant.const import EVENT_CALL_SERVICE
from homeassistant.core import Context, Event, HomeAssistant, callback
from homeassistant.util import dt as dt_util
from hypothesis import strategies as st

from custom_components.mxz_coordinator.const import ADOPT_DELAY, SENSOR_DROPOUT_HOLD
from custom_components.mxz_coordinator.timing import (
    REQUEST_COOLDOWN as REFRESH_COOLDOWN,
)
from tests.cloud_heads import SENSORS, set_room
from tests.left_on import COLD, TARGET, House, LeftOnHead, house
from tests.restart import restart
from tests.restore_store import set_stored_states
from tests.test_parked_setpoint import pass_time

PARKS = ("off", "fan_only")
RUNNING = ("heat", "cool")
_HEADS = "never_off_property_heads"
_PERSON = "never_off_property_person"


@dataclass
class Park:
    """One call that would park room 1's head, as it went out."""

    at: datetime
    service: str
    mode: str
    shows: str | None
    person_off: bool
    lost_for: float | None

    @property
    def allowed(self) -> bool:
        """The rule, read from the world: the head was not running, or the person had the
        room's enable off, or the sensor had been unreadable for the hold or longer."""
        return (
            self.shows not in RUNNING
            or self.person_off
            or (self.lost_for is not None and self.lost_for >= SENSOR_DROPOUT_HOLD)
        )


@dataclass
class World:
    """What the test knows of the house (module docstring), and every park it saw."""

    hass: HomeAssistant
    head: str
    person_off: bool = False
    lost_at: datetime | None = None
    parks: list[Park] = field(default_factory=list)

    @callback
    def seen(self, event: Event) -> None:
        """A service call, before it runs: keep it if it would park the head."""
        data = event.data
        target = data.get("service_data", {}).get("entity_id")
        targets = target if isinstance(target, list) else [target]
        if data.get("domain") != "climate" or self.head not in targets:
            return
        service = data["service"]
        mode = "off" if service == "turn_off" else data["service_data"].get("hvac_mode")
        if mode not in PARKS:
            return
        now = dt_util.utcnow()
        state = self.hass.states.get(self.head)
        shows = None if state is None else state.state
        lost_for = None if self.lost_at is None else (now - self.lost_at).total_seconds()
        self.parks.append(Park(now, service, mode, shows, self.person_off, lost_for))


async def open_house(hass: HomeAssistant, freezer: Any) -> tuple[House, World]:
    """A fresh entry for one example (module docstring), room 1 left on in heat."""
    # A restored state counts only if newer than the entry (#7).
    freezer.tick(timedelta(seconds=1))
    set_stored_states(hass, {})
    heads: list[LeftOnHead] | None = hass.data.get(_HEADS)
    if heads is None:
        heads = hass.data[_HEADS] = [LeftOnHead("a"), LeftOnHead("b")]
    else:
        # The last example's heads, registered already (registering again adds nothing): off
        # and reachable, as a new example's.
        for head in heads:
            head._attr_available = True
            head.running = False
            head._attr_hvac_mode = HVACMode.OFF
            head._attr_native_target_temperature = 23.5
            head.async_write_ha_state()
    home = await house(hass, freezer, heads=heads)
    await home.left_on("heat")
    world = World(hass, heads[0].entity_id)
    hass.data[f"{_HEADS}_unsub"] = hass.bus.async_listen(EVENT_CALL_SERVICE, world.seen)
    return home, world


async def close_house(hass: HomeAssistant, home: House) -> None:
    hass.data.pop(f"{_HEADS}_unsub")()
    assert await hass.config_entries.async_remove(home.entry.entry_id)
    await hass.async_block_till_done()


async def _person(hass: HomeAssistant) -> Context:
    """A person's context, with a user Home Assistant knows."""
    user = hass.data.get(_PERSON)
    if user is None:
        user = hass.data[_PERSON] = await hass.auth.async_create_user("Invented person", group_ids=["system-admin"])
    return Context(user_id=user.id)


async def settle(home: House) -> None:
    await pass_time(home.hass, home.freezer, max(ADOPT_DELAY, REFRESH_COOLDOWN) + 1)


async def drive(home: House, world: World, step: tuple[Any, ...]) -> None:
    """One step of the house (module docstring)."""
    hass, freezer = home.hass, home.freezer
    head = home.heads[0]
    match step:
        case ("wait", seconds):
            await pass_time(hass, freezer, seconds)
        case ("temp", value):
            await set_room(hass, SENSORS[0], value)
            await settle(home)
        case ("drop", seconds):
            reading = hass.states.get(SENSORS[0])
            world.lost_at = dt_util.utcnow()
            hass.states.async_set(SENSORS[0], "unavailable")
            await pass_time(hass, freezer, seconds)
            hass.states.async_set(SENSORS[0], reading.state, reading.attributes)
            world.lost_at = None
            await settle(home)
        case ("reboot", seconds):
            reading = hass.states.get(SENSORS[0])
            world.lost_at = dt_util.utcnow()
            head._attr_available = False
            head.async_write_ha_state()
            hass.states.async_set(SENSORS[0], "unknown")
            down = min(4, seconds)
            await pass_time(hass, freezer, down)
            head._attr_available = True
            head.async_write_ha_state()
            await pass_time(hass, freezer, seconds - down)
            hass.states.async_set(SENSORS[0], reading.state, reading.attributes)
            world.lost_at = None
            await settle(home)
        case ("head_off", delay):
            head.person(mode=HVACMode.OFF)
            await hass.async_block_till_done()
            await pass_time(hass, freezer, delay)
            head.person(mode=HVACMode.HEAT)
            await hass.async_block_till_done()
            await settle(home)
        case ("enable", with_context, gap):
            context = await _person(hass) if with_context else None
            world.person_off = True
            await hass.services.async_call(
                "switch", "turn_off", {"entity_id": home.eid("_primary_enable")}, blocking=True, context=context,
            )
            await pass_time(hass, freezer, gap)
            world.person_off = False
            await hass.services.async_call(
                "switch", "turn_on", {"entity_id": home.eid("_primary_enable")}, blocking=True, context=context,
            )
            await settle(home)
        case ("start", "reload"):
            assert await hass.config_entries.async_reload(home.entry.entry_id)
            await hass.async_block_till_done()
            await settle(home)
        case ("start", "restart"):
            await restart(hass, home.entry)
            await settle(home)
        case _:
            raise AssertionError(f"no such step: {step!r}")


def refusals(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith("MXZ: not sending")]


async def run_steps(
    hass: HomeAssistant, freezer: Any, caplog: pytest.LogCaptureFixture, steps: list[tuple[Any, ...]],
) -> tuple[House, World]:
    """Drive ``steps`` from a room left on, checking the rule after every step. Returns the house,
    still open, and what the oracle saw, for a regression's own checks; the caller closes it."""
    caplog.clear()
    home, world = await open_house(hass, freezer)
    try:
        with caplog.at_level(logging.WARNING):
            for number, step in enumerate(steps):
                seen = len(world.parks)
                await drive(home, world, step)
                broken = [park for park in world.parks[seen:] if not park.allowed]
                assert broken == [], f"step {number} {step!r} parked a head left on: {broken}"
                assert refusals(caplog) == [], f"step {number} {step!r}: the guard refused a park"
    except BaseException:
        await close_house(hass, home)
        raise
    return home, world


STEPS = st.one_of(
    st.tuples(st.just("wait"), st.sampled_from((1, 30, 120, 600))),
    st.tuples(st.just("temp"), st.sampled_from((COLD, TARGET - 0.5, TARGET, TARGET + 0.5))),
    st.tuples(st.just("drop"), st.sampled_from((5, 13, 60, 85, 89, 90, 91, 95, 120, 400))),
    st.tuples(st.just("reboot"), st.sampled_from((4, 13, 60, 120))),
    st.tuples(st.just("head_off"), st.sampled_from((2, 6, 30, 120, 290, 300, 310, 900))),
    st.tuples(st.just("enable"), st.booleans(), st.sampled_from((1, 10, 120))),
    st.tuples(st.just("start"), st.sampled_from(("reload", "restart"))),
)
