"""A house, its people and an oracle for the never-off rule (#198, #199,
custom_components/mxz_coordinator/never_off.py): Leave the head on at target never parks a
running head unless a person asked or a safety rule acts.

``open_house`` builds a fresh entry for one example (``tests/left_on.py``: a °C home, room 1
with the option and room 2 plain, idle action off after dry, Accept changes made at the head
on) and leaves room 1's head on in heat at its target. ``drive`` runs one event of what happens
in a house. Each event is one thing, so any other can fall between the two halves of a pair (an
off at the head, a restart, then the head on again):

* ``("sensor", "lost")``: the room's sensor reads unavailable; ``("sensor", "back")``: its
  reading is back. With waits between them a dropout is well under, around or well past the
  90 s hold;
* ``("node", "down")``: the head's node reboots: the head is unavailable and the sensor, which
  reads the head, is unknown; ``("node", "up")``: the head is back (the sensor comes back with
  ``("sensor", "back")``, as #199's did 13 s after the node went down);
* ``("head", "off")`` or ``("head", "heat" | "cool")``: a person turns the head off or on at
  the wall (#198: on again 6 s, or about 300 s, after the off);
* ``("enable", on, context)``: a person turns the room's enable off or on, with a person's
  context or as a bare call (#198's calls had none);
* ``("start", "reload" | "restart")``: the entry reloads, or Home Assistant restarts (its
  startup quiet window is then open for ``STARTUP_RECOVER_DELAY``); a reading lost across it
  is held from the start if the first visible mode is running, once per loss: a later start
  with no ten seconds of readings in between keeps the first start's hold;
* ``("temp", t)``: the room reads ``t`` (calling, or at its target);
* ``("temp2", t)``: room 2 reads ``t`` and can turn the shared mode;
* ``("select", "heat" | "cool")``: a person picks the shared mode on its select in Home
  Assistant, which changes it before any compute runs;
* ``("eco", on)``: a person turns eco/away on or off;
* ``("standby", on)``: the house's standby hold (its action: heads off) begins or ends;
* ``("lockout", "heat" | "cool", on)``: a person turns that mode's seasonal lockout on or off;
* ``("wait", s)``: time passes, timer by timer.

An event changes the house and lets what it starts settle; only a wait moves the clock.
``run_steps`` ends every sequence with a wait long enough for any compute it asked for, and
every drawn sequence ends with one that outlasts startup quiet and the adopt hold after it
(``OUTLAST``), so a turn-on made while Home Assistant starts is judged inside the example.
``SEQUENCES`` draws them as moves: an event and a wait after it, or both halves of a pair with
their own waits, and sometimes another event, between them (review 2 of this lane: without
waits between paired events the property never ran #198's 300 s or a dropout around 90 s).

The oracle (``Park.allowed``) compares the head with the public shared-mode select at the call,
independently of the plan and guard. Room 2 can ask for a switch before the house actually
switches. The other mode can require a park, as can a heat call in a room showing cool.
The test also checks whether the person had the enable off (an online turn-on takes that
back), how long the reading had been lost and whether the head's reported returns to the
shared mode stopped the option for the head (``World.turned_on``).

A person's pick on the select changes it before MXZ updates, and the update can override it
(room 2 calls for the other mode). Until that update the heads are still planned in the mode
the pick replaced, so a head that leaves that mode and is put back in it has left and returned
whatever the select shows meanwhile (``World.plan_mode``, review 18). For that the oracle is
told when MXZ updates (``World.computed``, a listener on the coordinator), never what the
update decided.

Eco/away and a standby hold park every head, so a park while either is on is the person's own
(review 17). A head that comes to show heat or cool during one is not kept on when it ends
(docs/FEATURES.md, "Not adopted"), and neither is one whose adopt hold ended while one was on
(during startup quiet the hold ends every five seconds until quiet is over, and each end
judges the turn-on), nor a head that was on when a standby hold began: MXZ may park it at its
next update, during the exit or after it (``World.declined``). The test cannot see MXZ's
updates, so that holds until the head shows another mode.

A standby hold takes the heads out of the plan, and its end puts them back in it, in the mode
the select shows then. The compute that end asks for can wait out the refresh cooldown, and a
pick on the select can meet a turn-on at the head before it (review 19). ``_race`` draws that
directly ("exit_pick"), also after a report of room 2 (``UNSEEN``) that leaves the whole hold
inside one cooldown: the 400 committed sequences and four 1,200-sequence random runs had every
one of these events and never drew them in this order.

A seasonal lockout parks the heads in its mode, so a park of a head in that mode while its
lockout is on is the person's own too (review 18, finding 2). A head that comes to show the
mode during its lockout, or whose adopt hold ended during it, is not kept on when the lockout
ends either (docs/FEATURES.md, "Turning a parked head on yourself"). The house's freeze floor
and overheat ceiling are outside the readings drawn, so a lockout holds off every call here.

All rooms, heads, sensors and values are invented.
"""


from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import pytest
from homeassistant.components.climate import HVACMode
from homeassistant.const import EVENT_CALL_SERVICE, EVENT_STATE_CHANGED
from homeassistant.core import Context, Event, HomeAssistant, callback
from homeassistant.util import dt as dt_util
from hypothesis import strategies as st

from custom_components.mxz_coordinator.const import (
    ADOPT_DELAY,
    CONF_INHIBIT_ACTION,
    CONF_INHIBIT_ACTIVE_STATE,
    CONF_INHIBIT_ENTITY,
    INHIBIT_ACTION_OFF,
    LEAVE_ALONE_MODE_CHANGE_WINDOW,
    LEAVE_ALONE_MODE_CHANGES,
    SENSOR_DROPOUT_HOLD,
    STARTUP_RECOVER_DELAY,
)
from custom_components.mxz_coordinator.timing import (
    REQUEST_COOLDOWN as REFRESH_COOLDOWN,
)
from tests.cloud_heads import SENSORS, set_room
from tests.left_on import COLD, HOT, TARGET, House, LeftOnHead, house
from tests.restart import restart
from tests.restore_store import set_stored_states
from tests.test_parked_setpoint import pass_time

PARKS = ("off", "fan_only")
RUNNING = ("heat", "cool")
# What the house's standby hold reads: "on" while it holds.
STANDBY = "binary_sensor.invented_standby"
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
    stopped: bool = False
    no_start_hold: bool = False
    last_visible: str | None = None
    shared: str | None = None
    needs_heat: bool = False
    exit: bool = False
    declined: bool = False
    locked: bool = False

    @property
    def allowed(self) -> bool:
        """A running head can park for the opposite shared mode or room call,
        a disable, loss past the hold or repeated mode changes, during eco/away, a standby
        hold or its mode's seasonal lockout, or as a head turned on during one. A start with
        no reading grants time only to a head found running. A live reading always ends the safety exit,
        but must last ten seconds to reset the limit for the next loss."""
        # A dropped service call still counts. While the head is offline
        # use its last actual report, independent of the coordinator's latch.
        mode = self.last_visible if self.shows in (None, "unavailable", "unknown", "none", "") else self.shows
        return (
            mode not in RUNNING
            or (self.shared in RUNNING and mode != self.shared)
            or (self.needs_heat and mode == "cool")
            or self.person_off
            or (self.lost_for is not None and (self.no_start_hold or self.lost_for >= SENSOR_DROPOUT_HOLD))
            or self.stopped
            or self.exit
            or self.locked
            or self.declined
        )


@dataclass
class World:
    """What the test knows of the house (module docstring), and every park it saw."""

    hass: HomeAssistant
    head: str
    shared_select: str | None = None
    person_off: bool = False
    lost_at: datetime | None = None
    waiting_for_mode: datetime | None = None
    no_start_hold: bool = False
    # A start already held this loss, so a later start does not date it again.
    start_held: bool = False
    # While live, remember the preceding loss in case this recovery lasts under 10 s.
    back_at: datetime | None = None
    prior_loss: datetime | None = None
    # The room's reading, for ``("sensor", "back")``: its state and attributes.
    reading: tuple[str, Any] = ("", {})
    # Only an uninterrupted departure from the shared mode and return before the off is
    # adopted counts. The test knows when the press occurred, independent of MXZ.
    calling: bool = False
    # open_house has witnessed heat. Each new start needs its own report.
    reported_mode: str | None = "heat"
    last_visible: str = "heat"
    departed_at: datetime | None = None
    # A call on the room's enable inside the off's adopt hold ended the hold: this off is never
    # adopted, however long the head stays off, and its return is one whoever puts it back.
    off_kept: bool = False
    # A direct heat/cool change does not start the five-second off hold.
    return_to: str | None = None
    # An adopted off survives a restart. A press takes back the off at once,
    # but the room cannot be left on again until the adoption can finish.
    mirrored_off: bool = False
    quiet_until: datetime | None = None
    enabling_until: datetime | None = None
    turned_on_at: list[datetime] = field(default_factory=list)
    stopped: bool = False
    # Eco/away as the person set it, and the standby hold as the house reads it.
    eco: bool = False
    standby: bool = False
    # The seasonal lockouts that are on, by mode, each with since when.
    lockouts: dict[str, datetime] = field(default_factory=dict)
    # The head as it is on now is not kept on (module docstring). The ends still to come of
    # the adopt hold of its last change to heat or cool outside eco/away, a standby hold and
    # that mode's lockout, and since when eco/away or a standby hold has been on.
    declined: bool = False
    hold_ends: list[datetime] = field(default_factory=list)
    exit_since: datetime | None = None
    # The shared mode a person's pick on the select replaced, until MXZ next updates; and
    # whether an update has come since the oracle last looked.
    picked_from: str | None = None
    updated: bool = False
    parks: list[Park] = field(default_factory=list)

    @property
    def exit(self) -> bool:
        return self.eco or self.standby

    def head_shows(self, mode: str) -> None:
        """The head shows ``mode``, which is not what it last showed."""
        parks = self.exit or mode in self.lockouts
        self.declined = mode in RUNNING and parks
        self.hold_ends = self.holds(dt_util.utcnow()) if mode in RUNNING and not parks else []

    def holds(self, now: datetime) -> list[datetime]:
        """A hold from ``now`` ends every five seconds until its first end outside startup
        quiet, which can adopt a turn-on."""
        hold = timedelta(seconds=ADOPT_DELAY)
        ends = [now + hold]
        while self.quiet_until is not None and ends[-1] < self.quiet_until:
            ends.append(ends[-1] + hold)
        return ends

    def holds_judged(self, now: datetime) -> None:
        """The adopt hold's ends up to ``now``. A change whose hold ended while eco/away, a
        standby hold or the head's mode's lockout was on was declined then. Called before each
        of them begins or ends, so what is on now has been on since the last call. A timer due
        at the moment of an event fires before it."""
        since = [
            at for at in (self.exit_since if self.exit else None, self.lockouts.get(self.last_visible or ""))
            if at is not None
        ]
        if since and any(min(since) < end <= now for end in self.hold_ends):
            self.declined = True
        self.hold_ends = [end for end in self.hold_ends if end > now]

    def exit_set(self, name: str, on: bool) -> None:
        """Eco/away or the standby hold begins or ends."""
        now = dt_util.utcnow()
        self.holds_judged(now)
        was = self.exit
        setattr(self, name, on)
        if self.exit and not was:
            self.exit_since = now
        if name == "standby" and on and self.last_visible in RUNNING:
            self.declined = True

    def lockout_set(self, mode: str, on: bool) -> None:
        """The seasonal lockout of ``mode`` begins or ends."""
        now = dt_util.utcnow()
        self.holds_judged(now)
        if on:
            self.lockouts.setdefault(mode, now)
        else:
            self.lockouts.pop(mode, None)

    def shared_mode(self) -> str | None:
        """Observe the house at issue time, even during a reload or a delayed refresh."""
        state = self.hass.states.get(self.shared_select) if self.shared_select else None
        return state.state if state else None

    def picked(self) -> None:
        """A person is about to pick on the select: until MXZ updates, the heads stay planned
        in the mode it shows now."""
        if self.picked_from is None:
            self.picked_from = self.shared_mode()

    @callback
    def computed(self) -> None:
        """MXZ updated: the select as it stands after this is the mode the heads are planned
        in. What that ends is read when the oracle next looks (``settle``), once the select has
        been written."""
        self.picked_from = None
        self.updated = True

    def settle(self) -> None:
        """A pick that stood through an update switched the house: a head that had left the old
        mode is no longer expected back in it."""
        if self.updated:
            self.updated = False
            if self.shared_mode() != self.return_to:
                self.return_to = None

    def plan_mode(self) -> str | None:
        """The mode the heads are planned in: the select, or the mode a pick replaced while no
        update has decided on that pick (module docstring)."""
        self.settle()
        return self.picked_from if self.picked_from is not None else self.shared_mode()

    def departed(self, *, off: bool) -> None:
        """Only a head already left on can leave that mode.

        A direct change to the other mode took it out already (``return_to``). An off pressed
        then continues that departure and starts the off hold: back in its mode inside the hold,
        the head has left and returned once."""
        now = dt_util.utcnow()
        if self.person_off or self.calling:
            return
        planned = self.plan_mode()
        away = off and self.return_to is not None and self.return_to == planned
        if not away and (self.reported_mode not in RUNNING or self.reported_mode != planned):
            return
        if self.enabling_until is not None and now < self.enabling_until:
            return
        if off:
            self.departed_at = now
            self.off_kept = False
        else:
            self.return_to = self.reported_mode

    def pressed_on(self) -> None:
        """A witnessed turn-on takes back a disable, even if the head then goes offline.

        A press entirely offline never reaches this method. Its reconnect alone
        cannot undo a deliberate disable (decision D).
        """
        now = dt_util.utcnow()
        # Only a person's later turn-on needs adoption. If the head comes
        # back without a press, the room stayed enabled and restored its mode.
        if self.off_adopted(now):
            self.departed_at = None
            self.mirrored_off = True
        if self.person_off or self.mirrored_off or (self.enabling_until is not None and now < self.enabling_until):
            self.wait_for_enable(now)
        self.mirrored_off = self.person_off = False

    def off_adopted(self, now: datetime) -> bool:
        """Whether the off that began the open departure has been adopted by ``now``: its 5 s
        hold ran out, and no call on the room's enable ended the hold first (``enable_called``)."""
        return (
            self.departed_at is not None and not self.off_kept
            and now - self.departed_at >= timedelta(seconds=ADOPT_DELAY)
        )

    def enable_called(self, on: bool) -> None:
        """A person calls the room's enable in Home Assistant. A room change inside an adopt hold
        ends the hold with nothing adopted (docs/STATE-MACHINES.md section 3.11, "What ends a hold
        with nothing adopted"; ``planner.head_dropped``): a disable ends the departure with it,
        and a call to stay enabled leaves the head away with an off that is never adopted. A hold
        that ended at this moment ended before the call."""
        now = dt_util.utcnow()
        if not on:
            self.departed_at = None
            self.return_to = None
        elif self.departed_at is not None and not self.off_adopted(now):
            self.off_kept = True

    def wait_for_enable(self, now: datetime) -> None:
        """The first five-second hold end outside startup quiet can adopt a turn-on."""
        self.enabling_until = self.holds(now)[-1]

    @callback
    def reported(self, event: Event) -> None:
        """Count the head's return whether the remote or a service put it back."""
        if event.data["entity_id"] == self.shared_select:
            # A person's pick is no switch of the house until an update decides on it.
            if self.plan_mode() != self.return_to:
                self.return_to = None
            return
        if event.data["entity_id"] != self.head:
            return
        self.settle()
        before, after = event.data["old_state"], event.data["new_state"]
        if self.waiting_for_mode is not None and after is not None:
            self.start_mode(after.state, self.waiting_for_mode)
        if after is not None and after.state not in ("unavailable", "unknown", "none", ""):
            if after.state != self.last_visible:
                self.head_shows(after.state)
            self.last_visible = after.state
        self.reported_mode = after.state if after is not None else None
        if self.reported_mode not in RUNNING:
            self.return_to = None
        elif self.return_to == self.reported_mode:
            self.return_to = None
            self.turned_on()
        if self.departed_at is None:
            return
        if before is None or after is None or before.state != "off" or after.state not in RUNNING:
            return
        if after.state != self.plan_mode():
            self.departed_at = None
            return
        self.turned_on()
        self.departed_at = None

    def turned_on(self) -> None:
        """Count one qualifying return in the rolling window since the last start."""
        now = dt_util.utcnow()
        self.person_off = False
        self.turned_on_at = [
            at for at in self.turned_on_at if (now - at).total_seconds() < LEAVE_ALONE_MODE_CHANGE_WINDOW
        ] + [now]
        self.stopped = self.stopped or len(self.turned_on_at) >= LEAVE_ALONE_MODE_CHANGES

    def start_mode(self, mode: str | None, start: datetime) -> None:
        """A missing head can report later. Only its first mode counts. A loss is dated from
        the first start that finds the head running, and from no later one."""
        if mode in (None, "unavailable", "unknown", "none", ""):
            self.waiting_for_mode = start
            return
        self.waiting_for_mode = None
        self.no_start_hold = mode not in RUNNING
        if self.no_start_hold or self.start_held:
            return
        self.start_held = True
        if self.lost_at is None:
            # The sensor is live. Only a relapse before ten seconds
            # will use the startup time.
            self.prior_loss = start
        else:
            self.lost_at = start

    def started(self, *, restart: bool = False) -> None:
        """Judge an ongoing loss from the head at startup and reset the mode count."""
        now = dt_util.utcnow()
        if self.lost_at is not None:
            head = self.hass.states.get(self.head)
            # A start still waiting for the head's first mode keeps its own time.
            waiting = self.waiting_for_mode
            self.start_mode(head.state if head else None, now if waiting is None else waiting)
            self.prior_loss = self.back_at = None
        if self.off_adopted(now):
            self.mirrored_off = True
        self.quiet_until = now + timedelta(seconds=STARTUP_RECOVER_DELAY) if restart else None
        if self.enabling_until is not None and now < self.enabling_until:
            self.wait_for_enable(now)
        if self.hold_ends and now < self.hold_ends[-1]:
            self.hold_ends = self.holds(now)
        self.departed_at = None
        self.reported_mode = None
        self.return_to = None
        self.picked_from = None
        self.updated = False
        self.turned_on_at = []
        self.stopped = False

    def lose(self, state: str) -> None:
        """The room's sensor reads ``state`` (no reading) from now, unless it was lost already."""
        if self.lost_at is None:
            now = dt_util.utcnow()
            self.lost_at = now
            if self.prior_loss is not None and self.back_at is not None and now - self.back_at < timedelta(seconds=10):
                self.lost_at = self.prior_loss
            else:
                self.waiting_for_mode = None
                self.no_start_hold = False
                self.start_held = False
        self.hass.states.async_set(SENSORS[0], state)

    def read(self, state: str | None = None) -> None:
        """The room's sensor reads ``state`` (None: the reading it last had) from now."""
        if state is not None:
            self.reading = (state, self.reading[1])
            # Only COLD starts heat in this house's draw. A run continues to
            # target, including a reading half a degree short on the way up.
            temp = float(state)
            self.calling = temp <= COLD or (self.calling and temp < TARGET)
            if self.calling:
                self.departed_at = None
                self.return_to = None
        if self.lost_at is not None:
            self.prior_loss, self.back_at = self.lost_at, dt_util.utcnow()
            self.lost_at = None
        self.hass.states.async_set(SENSORS[0], *self.reading)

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
        self.parks.append(Park(
            now, service, mode, shows, self.person_off, lost_for, self.stopped, self.no_start_hold, self.last_visible,
            shared=self.shared_mode(), needs_heat=self.calling, exit=self.exit, declined=self.declined,
            locked=(self.last_visible if shows in (None, "unavailable", "unknown", "none", "") else shows) in self.lockouts,
        ))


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
    hass.states.async_set(STANDBY, "off")
    home = await house(hass, freezer, heads=heads, options={
        CONF_INHIBIT_ENTITY: STANDBY, CONF_INHIBIT_ACTIVE_STATE: "on", CONF_INHIBIT_ACTION: INHIBIT_ACTION_OFF,
    })
    await home.left_on("heat")
    reading = hass.states.get(SENSORS[0])
    world = World(
        hass, heads[0].entity_id, shared_select=home.eid("_shared_mode"),
        reading=(reading.state, dict(reading.attributes)),
    )
    hass.data[f"{_HEADS}_unsub"] = (
        hass.bus.async_listen(EVENT_CALL_SERVICE, world.seen),
        # Observe the report during its state write. A queued callback can
        # come after the park triggered by the third return.
        hass.bus.async_listen(EVENT_STATE_CHANGED, world.reported),
    )
    watch_updates(home, world)
    return home, world


def watch_updates(home: House, world: World) -> None:
    """Tell the oracle when MXZ updates (``World.computed``). The listener lasts as long as
    the coordinator, so each start needs its own."""
    home.coord.async_add_listener(world.computed)


async def close_house(hass: HomeAssistant, home: House) -> None:
    for unsubscribe in hass.data.pop(f"{_HEADS}_unsub"):
        unsubscribe()
    assert await hass.config_entries.async_remove(home.entry.entry_id)
    await hass.async_block_till_done()


async def _person(hass: HomeAssistant) -> Context:
    """A person's context, with a user Home Assistant knows."""
    user = hass.data.get(_PERSON)
    if user is None:
        user = hass.data[_PERSON] = await hass.auth.async_create_user("Invented person", group_ids=["system-admin"])
    return Context(user_id=user.id)


# Long enough for anything an event asks for: an adopt hold and a refresh after it.
SETTLE = max(ADOPT_DELAY, REFRESH_COOLDOWN) + 1
# What a drawn sequence waits after its last event, before ``run_steps``'s own ``SETTLE``: the
# whole of startup quiet and the adopt hold that ends after it. A turn-on at the head while Home
# Assistant starts is judged only then, and the park it must not get went out about 40 s after
# the restart, past the 6 s a sequence used to end with (review 13, finding 1).
OUTLAST = STARTUP_RECOVER_DELAY + ADOPT_DELAY


async def drive(home: House, world: World, step: tuple[Any, ...]) -> None:
    """One event of the house (module docstring)."""
    hass, freezer = home.hass, home.freezer
    head = home.heads[0]
    match step:
        case ("wait", seconds):
            await pass_time(hass, freezer, seconds)
        case ("temp2", value):
            await set_room(hass, SENSORS[1], value)
        case ("select", ("heat" | "cool") as mode):
            world.picked()
            await hass.services.async_call(
                "select", "select_option", {"entity_id": home.eid("_shared_mode"), "option": mode}, blocking=True,
            )
        case ("temp", value):
            world.read(str(value))
        case ("sensor", "lost"):
            world.lose("unavailable")
        case ("sensor", "back"):
            world.read()
        case ("node", "down"):
            world.departed_at = None
            head._attr_available = False
            head.async_write_ha_state()
            world.lose("unknown")
        case ("node", "up"):
            head._attr_available = True
            head.async_write_ha_state()
        case ("head", "off"):
            if head.available and head.hvac_mode in RUNNING:
                world.departed(off=True)
            head.person(mode=HVACMode.OFF)
        case ("head", ("heat" | "cool") as mode):
            if head.available and head.hvac_mode != mode:
                world.departed(off=False)
                # During eco/away or a standby hold nothing at the head is adopted, so a
                # turn-on takes no disable back.
                if not world.exit:
                    world.pressed_on()
            head.person(mode=HVACMode(mode))
        case ("eco", on):
            world.exit_set("eco", on)
            await home.switch("_eco_idle", on)
        case ("lockout", ("heat" | "cool") as mode, on):
            world.lockout_set(mode, on)
            await home.switch(f"_{mode}_lockout", on)
        case ("standby", on):
            world.exit_set("standby", on)
            hass.states.async_set(STANDBY, "on" if on else "off")
        case ("enable", on, with_context):
            # Both draws are direct requests by a person. HA creates a service
            # context for the bare call. Neither draw represents a script.
            context = await _person(hass) if with_context else None
            world.person_off = not on
            # Asking an enabled room to stay enabled does not interrupt a
            # departure. A disable always does, even during the off hold.
            world.enable_called(on)
            world.mirrored_off = False
            world.enabling_until = None
            await hass.services.async_call(
                "switch", "turn_on" if on else "turn_off", {"entity_id": home.eid("_primary_enable")},
                blocking=True, context=context,
            )
        case ("start", "reload"):
            world.started()
            assert await hass.config_entries.async_reload(home.entry.entry_id)
            watch_updates(home, world)
        case ("start", "restart"):
            world.started(restart=True)
            await restart(hass, home.entry)
            watch_updates(home, world)
        case _:
            raise AssertionError(f"no such step: {step!r}")
    await hass.async_block_till_done()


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
            for number, step in enumerate([*steps, ("wait", SETTLE)]):
                seen = len(world.parks)
                await drive(home, world, step)
                broken = [park for park in world.parks[seen:] if not park.allowed]
                assert broken == [], f"step {number} {step!r} parked a head left on: {broken}"
                assert refusals(caplog) == [], f"step {number} {step!r}: the guard refused a park"
    except BaseException:
        await close_house(hass, home)
        raise
    return home, world


# The time a move leaves after each of its events: none, a few seconds (#198's 6 s, #199's 13 s),
# either side of the 90 s hold, and about 300 s (review 1 of #198).
WAIT_SECONDS = (0, 1, 4, 6, 13, 30, 60, 85, 90, 95, 120, 290, 300, 600)
WAITS = st.sampled_from(WAIT_SECONDS)
# A person's own acts at the head, and on the room's enable.
AT_HEAD = st.tuples(st.just("head"), st.sampled_from(("off", "heat", "cool")))
ENABLES = st.tuples(st.just("enable"), st.booleans(), st.booleans())
STARTS = st.tuples(st.just("start"), st.sampled_from(("reload", "restart")))
PICKS = st.tuples(st.just("select"), st.sampled_from(("heat", "cool")))
# Eco/away, or the house's standby hold, begins or ends.
EXIT_KINDS = ("eco", "standby")
EXIT_EVENTS = st.tuples(st.sampled_from(EXIT_KINDS), st.booleans())
# A seasonal lockout begins or ends.
LOCKOUT_EVENTS = st.tuples(st.just("lockout"), st.sampled_from(("heat", "cool")), st.booleans())
# What parks a head left on in heat and declines a turn-on in heat made during it: eco/away, a
# standby hold or the Heat lockout, each as the start of the event that turns it on or off.
PARKS_HEAT = (("eco",), ("standby",), ("lockout", "heat"))
# Room 2 reports a new value, still at its target: it asks for a compute, which starts the
# refresh cooldown, and changes nothing else. What begins and ends inside that cooldown is seen
# by no compute.
UNSEEN = ("temp2", TARGET + 0.1)
# A standby hold and what meets just after it, before the wait the hold lasts is put in
# (``_race``, "exit_pick"): each run as it falls among the other moves, after a wait that outlasts
# the refresh cooldown (so a compute sees the hold wherever the run falls), and after room 2's
# report (so none does).
_HOLD = (("standby", True), ("standby", False))
_PICK_UNDONE = (("select", "cool"), ("head", "heat"), ("select", "heat"))
EXIT_PICK_RUNS = tuple(
    (*before, *run)
    for run in (
        (*_HOLD, *_PICK_UNDONE),
        (*_HOLD, *_PICK_UNDONE[:2], ("wait", 6), _PICK_UNDONE[2]),
        (_HOLD[0], _PICK_UNDONE[0], ("wait", 1), _HOLD[1], *_PICK_UNDONE[1:]),
        (*_HOLD, ("head", "cool"), ("select", "cool")),
    )
    for before in ((), (("wait", REFRESH_COOLDOWN),), (UNSEEN,))
)
EVENTS = st.one_of(
    st.tuples(st.just("temp2"), st.sampled_from((COLD, TARGET, HOT))),
    st.tuples(st.just("temp"), st.sampled_from((COLD, TARGET - 0.5, TARGET, TARGET + 0.5))),
    st.tuples(st.just("sensor"), st.sampled_from(("lost", "back"))),
    st.tuples(st.just("node"), st.sampled_from(("down", "up"))),
    AT_HEAD,
    ENABLES,
    PICKS,
    STARTS,
    EXIT_EVENTS,
    LOCKOUT_EVENTS,
)
# The two halves of what comes in pairs in a house: an off at the head and a turn-on, a dropout
# and the reading back, a node down and up, a person's disable and enable, a press at the head
# and the change of shared mode it meets (room 2's reading, or a pick on the select), eco/away,
# a standby hold or a seasonal lockout beginning and ending with a press at the head inside it.
# Each with what may fall between them: any event, or more often the one that races it. The person
# acts in the other place they can (the room's enable between an off and a turn-on at the head,
# the head between a disable and an enable), where an adopt hold meets a room change in Home
# Assistant (review 3, finding 2); a start falls inside a dropout or a reboot (decision B-hold).
PAIRS = st.one_of(
    st.just((("temp2", HOT), ("temp2", COLD), st.just(("head", "heat")))),
    st.just((("head", "cool"), ("temp2", HOT), ENABLES)),
    st.just((("head", "off"), ("head", "heat"), ENABLES)),
    st.just((("sensor", "lost"), ("sensor", "back"), STARTS)),
    st.just((("node", "down"), ("node", "up"), STARTS)),
    st.just((("head", "cool"), ("select", "cool"), ENABLES)),
    st.just((("select", "cool"), ("select", "heat"), st.just(("head", "heat")))),
    st.tuples(st.booleans(), st.booleans()).map(
        lambda bare: (("enable", False, bare[0]), ("enable", True, bare[1]), AT_HEAD),
    ),
    st.just((("lockout", "cool", True), ("lockout", "cool", False), AT_HEAD)),
    st.sampled_from(PARKS_HEAT).map(lambda name: ((*name, True), (*name, False), AT_HEAD)),
)


def _then_wait(event: tuple[Any, ...], seconds: int) -> list[tuple[Any, ...]]:
    return [event, ("wait", seconds)] if seconds else [event]


@st.composite
def _move(draw: st.DrawFn) -> list[tuple[Any, ...]]:
    """One event and the wait after it, or a pair: its first half, a wait, maybe one more event
    (a start, say) and a wait, then its second half and a wait. Each wait is drawn on its own."""
    if not draw(st.booleans()):
        return _then_wait(draw(EVENTS), draw(WAITS))
    first, second, other = draw(PAIRS)
    steps = _then_wait(first, draw(WAITS))
    for event in draw(st.lists(st.one_of(other, EVENTS), max_size=1)):
        steps += _then_wait(event, draw(WAITS))
    return steps + _then_wait(second, draw(WAITS))


# Exercise each required race sub-shape directly in one flat table, so multi-case races (exits,
# after-exit cooldowns, standby exit picks) and single-case races (reboots, disables) each keep
# balanced coverage across Hypothesis versions rather than starving under span mutation. Each
# race's cases split what it may draw without leaving any of it out: every wait it may draw, with
# and without a start between.
_PRESSED_SHORT = tuple(seconds for seconds in WAIT_SECONDS if seconds < REFRESH_COOLDOWN)
_PRESSED_LONG = tuple(seconds for seconds in WAIT_SECONDS if seconds >= REFRESH_COOLDOWN)
RACE_CASES: tuple[tuple[str, Any], ...] = (
    ("disable", None),
    ("switch", False),
    ("switch", False),
    ("switch", True),
    *(("exit", (name, short)) for name in PARKS_HEAT for short in (True, False)),
    *(("exit", (name, short)) for name in PARKS_HEAT for short in (True, False)),
    *(("after_exit", (name, inside)) for name in PARKS_HEAT for inside in (True, False)),
    *(("off_on", (waited, with_start)) for waited in (6, 300) for with_start in (False, True)),
    *(
        ("dropout", (waits, with_start))
        for waits in ((6, 13), (85, 90, 95), (120, 300))
        for with_start in (False, True)
    ),
    ("reboot", None),
    *(("exit_pick", run) for run in EXIT_PICK_RUNS),
)


@st.composite
def _race(draw: st.DrawFn) -> list[tuple[Any, ...]]:
    kind, arg = draw(st.sampled_from(RACE_CASES))
    if kind == "dropout":
        # #199: the room's reading is lost for a few seconds, or for about the 90 s hold or
        # well past it. Sometimes Home Assistant starts in between (decision B-hold).
        waits, with_start = arg
        steps = [("sensor", "lost"), ("wait", draw(st.sampled_from(waits)))]
        if with_start:
            steps += _then_wait(draw(STARTS), draw(WAITS))
        return [*steps, ("sensor", "back")]
    if kind == "reboot":
        # #199: the head's node reboots and comes back a few seconds later (or longer, or across
        # a start).
        steps = [("node", "down"), ("wait", draw(st.sampled_from((4, 6, 13, 30, 120))))]
        if draw(st.booleans()):
            steps += _then_wait(draw(STARTS), draw(WAITS))
        return [*steps, ("node", "up")]
    if kind == "off_on":
        # #198: a person turns the head off and, 6 s or about 300 s later, on again. Sometimes
        # Home Assistant starts in between (review 1 of #198).
        waited, with_start = arg
        steps = [("head", "off"), ("wait", waited)]
        if with_start:
            steps += _then_wait(draw(STARTS), draw(WAITS))
        return [*steps, ("head", "heat")]
    if kind == "disable":
        return [
            ("head", "off"), ("wait", draw(st.integers(0, ADOPT_DELAY - 1))),
            ("enable", False, draw(st.booleans())), ("wait", draw(WAITS)), ("head", "heat"),
        ]
    if kind == "exit":
        # Eco/away, a standby hold or the Heat lockout parks the head; a person turns it on in
        # heat; the exit ends with nothing else asking for a compute in between (review 17;
        # review 18, finding 2).
        name, short = arg
        pressed_for = draw(st.sampled_from(_PRESSED_SHORT if short else _PRESSED_LONG))
        return [
            (*name, True), ("wait", draw(st.sampled_from((13, 30, 300)))), ("head", "heat"),
            ("wait", pressed_for), (*name, False),
        ]
    if kind == "after_exit":
        # The exit ends, and a person turns the head on in heat before or just after the
        # compute its end asked for, which the refresh cooldown can hold back (review 18,
        # finding 1).
        name, inside = arg
        after = draw(st.sampled_from((0, 1, 4) if inside else (13, 30)))
        return [
            (*name, True), ("wait", draw(st.sampled_from((3, 13, 300)))), (*name, False),
            ("wait", after), ("head", "heat"),
        ]
    if kind == "exit_pick":
        # A standby hold ends, and before the compute its end asked for a pick on the select
        # meets a turn-on at the head (review 19): cool is picked after the hold, or during it,
        # the head is turned on in heat and heat is picked again, at once or 6 s later; or the
        # head is turned on in cool and cool is then picked. Sometimes room 2 has just
        # reported, so the hold begins inside a refresh cooldown and no compute sees it. Of the
        # exits only the hold takes the heads out of the plan (the Coordinator switch, which
        # does too, is not among this house's events).
        held = ("wait", draw(st.sampled_from((1, 3, 13, 300))))
        steps = [*arg]
        steps[steps.index(("standby", True)) + 1:steps.index(("standby", True)) + 1] = [held]
        return steps
    # The house goes to cool and parks the head; a person turns it on in heat; the house goes
    # back to heat, by room 2's reading or by a pick on the select (review 16).
    parked_for, pressed_for = draw(st.sampled_from((13, 30, 300))), draw(WAITS)
    cool, heat = (("select", "cool"), ("select", "heat")) if arg else (("temp2", HOT), ("temp2", COLD))
    return [cool, ("wait", parked_for), ("head", "heat"), ("wait", pressed_for), heat]


# A sequence of events for ``run_steps``: one to four moves, then the wait that outlasts a start.
SEQUENCES = st.lists(st.one_of(_move(), _race(), _race()), min_size=1, max_size=4).map(
    lambda moves: [*(step for move in moves for step in move), ("wait", OUTLAST)],
)


def spans(
    steps: list[tuple[Any, ...]], first: tuple[Any, ...], second: tuple[Any, ...], kind: str, *, ends: tuple[str, ...],
) -> list[tuple[int, bool]]:
    """Each ``first`` later followed by ``second``, with no other event of a kind in ``ends``
    between them: the seconds waited between the two, and whether a start fell between."""
    found = []
    for at, step in enumerate(steps):
        if step != first:
            continue
        waited, started = 0, False
        for later in steps[at + 1:]:
            if later[0] == "wait":
                waited += later[1]
            elif later[0] == "start":
                started = True
            elif later == second:
                found.append((waited, started))
                break
            elif later[0] in ends or later[0] == kind:
                break
    return found


def disables_in_hold(steps: list[tuple[Any, ...]]) -> bool:
    """Whether an off at the head is followed, inside its adopt hold (less than ``ADOPT_DELAY``
    waited), by the person's disable, and then by a turn-on at the head with no other event at
    the head or the room's enable between (review 3, finding 2)."""
    for at, step in enumerate(steps):
        if step != ("head", "off"):
            continue
        waited, disabled = 0, False
        for later in steps[at + 1:]:
            if later[0] == "wait":
                waited += later[1]
            elif later[:2] == ("enable", False) and (disabled or waited < ADOPT_DELAY):
                disabled = True
            elif later == ("head", "heat") and disabled:
                return True
            elif later[0] in ("head", "enable"):
                break
    return False
