# Feature guide

Everything MXZ does, in detail. The [README](../README.md) has the short version. Settings
named here live in Configure; see [Configuration](CONFIGURATION.md) for the menu.

- [Everyday control](#everyday-control)
- [Drift: when a room starts a run](#drift-when-a-room-starts-a-run):
  [uneven drift](#uneven-drift), [start points](#start-points), and
  [per-room uneven drift](#per-room-uneven-drift)
- [Give a room separate heat and cool setpoints (dual setpoint)](#give-a-room-separate-heat-and-cool-setpoints-dual-setpoint)
- [Accept changes made at the head](#accept-changes-made-at-the-head)
- [Where a room's target came from](#where-a-rooms-target-came-from)
- [The last change in a room](#the-last-change-in-a-room)
- [Run one room from its own remote](#run-one-room-from-its-own-remote):
  [count its vote only while it runs](#count-its-vote-only-while-it-runs)
- [Allow Dry mode](#allow-dry-mode)
- [Safety priority](#safety-priority)
- [Comfort priority](#comfort-priority)
- [When a head goes unavailable](#when-a-head-goes-unavailable)
- [Cloud heads (beta)](#cloud-heads-beta)
- [Generic heads (beta)](#generic-heads-beta)
- [Door/window pause](#doorwindow-pause)
- [Freeze floor and overheat ceiling](#freeze-floor-and-overheat-ceiling)
- [Who drives the fan](#who-drives-the-fan)
- [How a satisfied head idles](#how-a-satisfied-head-idles):
  [leave the head on at target (beta)](#leave-the-head-on-at-target-beta)
- [Dashboard cards](#dashboard-cards)

## Everyday control

Most days you touch nothing. On a cold morning MXZ heats the rooms that are under target,
with the fan highest in the room that is furthest off, and each head stops when its room
reaches your number. If the sun warms one room past its target in the afternoon, MXZ
switches the system to cool for that room and leaves the others alone.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/mxz-dashboard-dark.png">
  <img src="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/mxz-dashboard-light.png" alt="Home Assistant dashboard with one MXZ thermostat per room. Studio reads 74 °F against its 70 °F target and shows Cooling. Loft and Den read 70 °F, both Idle at 70 °F. A Coordinator card shows Shared mode cool, Plan cool, Coordinator enable on, and Eco idle, Heat lockout, and Cool lockout off.">
</picture>

One target per room, one shared mode: Studio cools while Loft and Den, already at target,
sit idle.

**Your room thermostat.** Use each room's thermostat for one target and
`heat_cool`/`off`. A room you switch to a dual setpoint shows a range instead; see
[Dual setpoint](#give-a-room-separate-heat-and-cool-setpoints-dual-setpoint).

- `heat_cool` means the coordinator chooses a shared direction. It does not send
  hardware AUTO or heat/cool simultaneously.
- Turning the tile off disables that room. Disabling a room relinquishes its
  coordination; it does not promise to power the raw head off.
- Off stops normal heating and cooling. Freeze protection stays on: a room with a
  [freeze floor](#freeze-floor-and-overheat-ceiling) is still heated when it drops below
  it (45 °F / 7 °C on a new room; a room from before 3.16.0 has none until you enter one).
  The floor doesn't run with Coordinator off or under an `off` or `fan_only` standby hold.
- MXZ keeps a disabled room's head off. If someone turns that head on to heat or cool
  from its own remote, app, or timer, the room is enabled again after about 5 seconds. A
  head turned on in any other mode is turned off again. That is
  [Accept changes made at the head](#accept-changes-made-at-the-head), which is on by
  default for every install, existing ones included. With it turned off in Configure →
  Comfort, MXZ turns the head off on every update, whatever it was turned on to. To run
  one room from its own remote instead, turn on **Let its own remote run it while
  disabled** for it; see [Run one room from its own remote](#run-one-room-from-its-own-remote).

Expose the per-room thermostats to HomeKit/Google, or use them in HA. Avoid exposing a
second raw-head control for the same room.

**What the coordinator does.** It commands mode and bounded setpoints for enabled rooms.
Rooms run to target, then coast until their drift band is crossed. A fresh target uses
the head's setpoint when readable; 70 °F / 21 °C is the fallback.

| Value | °F | °C |
| --- | --- | --- |
| Default demand (Mode switch threshold) | 3 °F | 1.5 °C |
| Default drift (Allowed drift) | 1 °F | 0.5 °C |
| Fallback for a fresh target (head's setpoint unreadable) | 70 °F | 21 °C |
| Range of each room's drift number | 0.5–5 °F | 0.25–2.5 °C |

**Per-room drift.** Writing a room's drift number creates an override, even if you enter
today's global value. Press **Follow global drift** to remove that override. The number
updates immediately; the ordinary debounced recompute can then change demand and head
output. The button is unavailable until its drift number is loaded and available. To let
rooms drift further one way than the other, see [Uneven drift](#uneven-drift).

**Shared mode** offers `cool` and `heat`.

- A changed choice stamps the ordinary mode-flip dwell. Automatic arbitration can change
  direction again after that dwell.
- Selecting the current direction adds no hold or new dwell.
- The selector does not enable the coordinator, enable rooms, or lift lockouts/standby
  holds.

**Resting mode** (Configure → Comfort) picks the shared mode when no room is calling:
Last used (the default), Cool, or Heat. It only sets the neutral resting mode; a real
call for the other mode still flips it, subject to the same dwell. A room still running
to its target in the shared mode is not left short: Resting mode waits until that room
reaches its target, even though it stopped calling once it came back inside the Mode
switch threshold. Another room's call for the other mode waits for it too (see
[Finish the run first](#finish-the-run-first)); your pick on the shared-mode select still
takes the mode from it.

**Mode-change wait.** After the shared mode changes between cool and heat, the next
change waits **Minimum time between mode switches** (default 600 seconds). The wait
counts from the last real change and continues through a reload or a Home Assistant
restart: MXZ stores that change's time (wall-clock UTC) when it happens and, on start,
waits only for what is left. A change made 7 minutes before a restart leaves 3 minutes
of a 10-minute wait; one made an hour before leaves none.

The same record keeps the shared mode itself, written at each change, and whether only a
[hands-off vote](#run-one-room-from-its-own-remote) chose it. So a start resumes in the
mode MXZ last chose, even after a crash or power cut soon after a change, when Home
Assistant's own restore data (written every 15 minutes and at a stop) still has the mode
before it. If that restore data is newer than the record, it wins. One case is left: if
the wall clock was set back after one change, a crash soon after the next can still resume
in the earlier mode, because its older restore data then looks newer.

- A fresh install has no change on record, so its first change doesn't wait. The first
  start after upgrading to this version is the same: earlier versions didn't store it.
- If the stored time is in the future (the clock was set back after the change), MXZ
  counts it as now: the wait is the full setting, never longer.
- A stored time that can't be read counts as a change made now, a full wait; the log
  says so once.
- Removing the integration entry deletes its stored time.
- Within one run the wait is timed on a monotonic clock, so a clock correction doesn't
  shorten or stretch it.

Each room thermostat shows the wait as `mode_change_hold_remaining` (whole seconds left,
`0` when a change is allowed now) and `mode_change_hold_until` (when it ends, in UTC, or
`null`). `mode_change_hold_remaining` is the value as of the thermostat's last state
update, not a live countdown; `mode_change_hold_until` is the exact end time. They read
the same check that decides the change, are the same on every room, and go to `0`/`null`
on time when the wait ends, even if nothing else updates the thermostat. The recorder
doesn't keep them. There is no button to skip the wait.

<a id="finish-the-run-first"></a>
**Finish the run first.** A room that is running to its target keeps the shared mode until
it gets there, even once it is back inside the Mode switch threshold. A call from another
room for the other mode waits for it, whatever the room order or Comfort priority. Before
this change, that call took the mode as soon as the mode-change wait allowed, which could
stop a cooling room 3 °F short of its target.

- A call waits at most **Longest wait for a running room** (Configure → Comfort →
  Advanced; 30 minutes by default). The time counts from when the run first kept the call
  out. It keeps counting while the call and the run both go on, including any time the
  running room's own call comes back and the room order keeps the other call out. It
  starts again only after the call goes away, the run ends or the mode changes. 0 lets a
  call in without waiting, as before.
- The time is kept across a reload or a Home Assistant restart, the same way as the time
  of the last mode change, with the rooms the call was waiting for. If one of those rooms'
  heads has not reported yet after a restart, MXZ keeps the mode for that room until the
  head reports, within the same limit. A room the call was not waiting for doesn't count
  as running while its head is missing. A room sensor that has not reported is different:
  a room with no usable reading at the start doesn't count as running, even one the call
  was waiting for. The wait is dropped, and the call takes the mode as soon as the
  mode-change wait allows.
- A room at least **Cut in this far from target** from its own target doesn't wait (blank:
  twice the Mode switch threshold, 6 °F / 3 °C by default). A
  [dual-setpoint](#give-a-room-separate-heat-and-cool-setpoints-dual-setpoint) room
  measures from Heat to for a heat call and from Cool to for a cool call. In Away, MXZ
  measures from the low limit for heating and the high limit for cooling.
- A heat-anyway or cool-anyway call (a season lockout on, and the room past its safety
  limit) doesn't wait.
- A call that stops waiting is then decided as before, the mode-change wait included.
- A room with [Safety priority](#safety-priority) on, a tripped
  [freeze floor or overheat ceiling](#freeze-floor-and-overheat-ceiling), and your pick on
  the shared-mode select never wait for a run.
- A room that isn't running doesn't keep the mode: a satisfied, coasting, paused or
  disabled room, a room with no usable reading from its room sensor (at any time, not only
  after a restart), a room run from its own remote, and a room whose head is left on at
  target.
- When two rooms call for opposite modes and neither is running yet, the room order and
  Comfort priority decide, as before.

While a call waits, the waiting room's row in the plan sensor and its room thermostat show
`waiting_for` (the names of the rooms it waits for) and `waiting_until` (in UTC, the latest
it waits). Neither key is there at other times. The wait wakes MXZ when it ends, so the
switch happens on time even if nothing else changes. While the room order keeps the call
out instead, nothing is set to wake MXZ at that time: the next reading that lets the call
in brings the switch.

**Seasons.** A weather source (Configure → Seasons: a forecast or an outdoor temperature)
drives the **Heat lockout** and **Cool lockout** switches. A daily high at or above **Lock
out heat when the high is at least** (default 68 °F / 20 °C) locks out heat; one at or
below **Lock out cool when the high is at most** (default 50 °F / 10 °C) locks out cool;
in between, neither. No weather reading means no lockout, except just after a start: until
the source is read once, or for at most an hour if it never is, the lockouts stay as they
were before the start, so a source that is still loading doesn't lift them. A locked-out
mode still runs for a room below **Heat anyway below** (default 58 °F / 14 °C) or above
**Cool anyway above** (default 80 °F / 27 °C). The two switches can also be set by hand or by an
automation; with a weather source set, it re-drives them when the source updates and at
least hourly.

**Away.** Turn on **Eco idle** or use a standby hold set to **Eco**. Heating starts below
**Away low limit** (default 50 °F / 10 °C). Cooling starts above **Away high limit**
(default 78 °F / 26 °C). MXZ ignores the room's usual targets, including Heat to and Cool to.

With a low limit of 15 °C and a drift of 0.5 °C, a room that drops to 14.9 °C keeps
heating through 15 °C. MXZ turns the head off at 15.5 °C. With the same drift and a
high limit of 26 °C, cooling stops at 25.5 °C. MXZ caps both stopping temperatures
at the midpoint between the limits. If the limits are equal, both runs stop at that temperature.

Leave **Away drift** blank in **Configure → Away and setpoint limits** to keep each room's
usual drift, including separate heating and cooling values. Set it to use the same drift
for every room in both directions. MXZ rounds the head's setpoint up for heating or down
for cooling so the head can reach the stopping temperature, within its setpoint limits.
Cloud and generic heads still use their drive offset.

**Stepping back: Coordinator enable and standby hold**

- Turn **Coordinator enable** off to stop new coordinated control and use the heads' own
  controls. Heads keep their last commanded state.
- A handler already accepted by another integration can return late; turning MXZ off
  cannot retract it.
- A standby hold instead parks coordinated heads for as long as its signal is active. Its
  default `eco` action allows conditioning at protection extremes; `off`/`fan_only` are
  fixed parks. Missing, `unknown`, or `unavailable` input releases the hold.
- These are software policies, not certified freeze protection or guarantees of zero
  draw.

**A head changed at the wall.** A setpoint or off set at a head is adopted by its room
([Accept changes made at the head](#accept-changes-made-at-the-head), on by default). A head
switched to `auto`, `heat_cool`, or `dry` is put back after about 20 seconds (`dry`
stays in a room with [Allow Dry mode](#allow-dry-mode) on). With that option off, MXZ is the
only writer, and a head turned off while the plan wants it running is also put back, after
about 30 seconds. A head the plan parked off is not treated as drift. If you set a
**Notify on drift** service, you get an alert when a head is put back, naming the room and
head, at most once per head per hour. Every one is logged (`MXZ heal:` in the Home Assistant
log), alerted or not.

**Presets and manual refresh.** Example presets:
[day/night/away](../examples/presets.yaml). The `mxz_coordinator.recompute` service
requests refreshes for loaded entries; the `mxz_recompute` event is also honored. Neither
bypasses safety gates or proves delivery.

<details>
<summary>After a restart: how a room resumes its run</summary>

After restart, MXZ can resume an observed `cool`/`heat` run when both Coordinator enable
and that room's enable restore ON. It waits for usable head evidence and a valid room
reading that is not stale under an enforced freshness profile. Construction and a live
enable do not adopt a previous run.

Changing a target while the coordinator is OFF or the room is disabled clears that run's
latch; when enabled again, the room starts coasting and uses the ordinary re-engage band.
This fixes the restart intent that 3.3.0's construction-time compute could spend too
early. After a room coasts, a follow-up refresh lets it progress without needing a head
echo.

</details>

### Step a room's target one setpoint

The `mxz_coordinator.step_target` action moves a room's target to the next setpoint its head
can hold, up or down. Aim it at the room's thermostat:

```yaml
action: mxz_coordinator.step_target
target:
  entity_id: climate.mxz_coordinator_living_room_thermostat  # the room's thermostat
data:
  direction: down  # or up
```

Use it from a dashboard button, a script or an automation. It adds no entities.

It is for rooms where one step of the room's own doesn't always move the head. In a °F
system a CN105 room takes 0.5 °F targets, and the head holds setpoints 0.5 °C (0.9 °F) apart,
so some neighbouring setpoints show a whole °F apart: 20.5 °C shows 69.0 and 21.0 °C shows
70.0. Home Assistant's own up and down arrows, on the thermostat card and on the room's
target number, work out a value and send it. From 70.0 the down arrow sends 69.5, the head
holds 21.0 °C for 69.5, and the target stays 70.0. Those arrows still work that way, because
MXZ receives the same call for a press, a typed value and a value from an automation, and a
value keeps its meaning: the setpoint the head holds nearest it. `step_target` asks for a
direction instead, so from 70.0 down is 69.0, and again is 68.0.

- Where the head holds a setpoint of its own for every step the room offers (a head on
  0.5 °C steps in a °C system, a head on °F steps in a °F system, a CN105 shown to whole
  °F), the action moves the target one step, as the arrows do.
- Some heads hold fewer setpoints than their room offers targets, such as one that holds
  whole °C. In a °C system its room's step is 0.5 °C, and the head holds 21 for both 20.5
  and 21.0. In a °F system its room is on whole °F, and the head holds 21 °C for both 69
  and 70. The arrows move the target one of the room's steps, so the head can stay where
  it was. The action moves the target to the next setpoint the head holds, on the target
  nearest that setpoint: from 20.0, up is 21.0 and again is 22.0; from 68, up is 70, then
  72, then 73 (21, 22 and 23 °C). A value still keeps its meaning there, so a target can
  sit between two setpoints: 20.5, held at 21. From 20.5 a step up is 21.0, where the
  head already is, and the next one moves it; a step down is 20.0.
- At the lowest or highest target the room allows, a step further changes nothing.
- In a [dual-setpoint](#give-a-room-separate-heat-and-cool-setpoints-dual-setpoint) room
  the whole range moves and keeps its width. Its middle goes to the next setpoint the head
  can hold in that direction, as if that value had been written to the room's target
  number. The range you see always moves. The head is sent one edge of it (Heat to in
  heat, Cool to in cool), and Heat to and Cool to stay on the room's step, as when they are
  set directly, so an edge that moves 0.5 °F can land on the setpoint the head already
  holds: from 62.0 to 64.0, one step up is 62.5 to 64.5, and a CN105 holds 18.0 °C for both
  64.0 and 64.5. Another step moves it.
- The step is recorded like any other request for a target: it shows in the thermostat's
  `last_request`, and it changes only the target, so a room that is off stays off.

### What the thermostat's action shows

A room thermostat's action (`hvac_action`, the Heating, Cooling or Idle beside the mode on
its card) is what the room's head is doing now, as the head itself reports it. The mode and
the target are what you asked for, and they always show.

| The room | Its thermostat's action |
| --- | --- |
| MXZ is running it, and its head reports `heating`, `cooling` or `idle` | That report. |
| MXZ is running it, and its head is off (the command was refused, was lost, or has not landed yet) or reports no action | None. |
| Enabled, and its head is unavailable | None. |
| At its target, or waiting while the outdoor unit runs the other mode | `idle` |
| Turned off, **Coordinator enable** off, or paused for an open door or window | `off` |
| A person runs its head: from its own remote while disabled, in Dry, or left on at target; or a disabled room's freeze floor or overheat ceiling is tripped | The head's report. A head that reports none shows `off`, `fan` or `drying` from its mode, and nothing in heat or cool. |

With no action, the thermostat has no `hvac_action` attribute, and a card shows the mode
with no Heating or Cooling beside it. The thermostat used to show Heating or Cooling
whenever MXZ had asked the head to run, also when the head had refused the command, was
unavailable, or was resting at its own setpoint. A head that never reports `hvac_action`
(some cloud and generic heads) now never shows Heating or Cooling on its room's thermostat.

Home Assistant's HomeKit Bridge changes the state it shows in Apple Home only when it is
given an action, so Apple Home keeps the last one while the action is blank. Its Google
Assistant integration leaves the active mode out. Both were read in Home Assistant
2026.11's code and not tested on a phone.

**If an automation used Heating or Cooling as "MXZ is running this room",** read the plan
sensor instead. A room's `engage` there is `heat` or `cool` while the room calls, and the
sensor's state is the mode the outdoor unit runs. MXZ is running the room while the two are
the same:

```yaml
# True while MXZ runs the first room for heat.
condition: and
conditions:
  - condition: state
    entity_id: sensor.mxz_coordinator_plan
    state: heat
  - condition: state
    entity_id: sensor.mxz_coordinator_plan
    attribute: primary_engage
    state: heat
```

`primary_engage` and `secondary_engage` are the first two rooms; every room has `engage` in
its row of `zones`. The row's `command_status` says what became of MXZ's command
(`rejected` when the head refused it), and `command_error` has the head's message. Both are
on the room's thermostat too.

## Drift: when a room starts a run

### Uneven drift

Allowed drift is the same distance either way. To let rooms wander further one way than
the other, set **Let it get cooler by** (how far below target before heating starts) and
**Let it get warmer by** (how far above target before cooling starts) in Configure →
Comfort → Advanced. Each takes 0.5–5 °F / 0.25–2.5 °C. Leave one blank to use Allowed
drift on that side; both blank is ordinary Allowed drift.

These only move where a run starts. A run always goes back to the target. With target 70
and warmer by 5, cooling starts above 75 and runs down to 70. To have it stop at 73, set
the target to 73.

A room's own drift number, once you or an automation set it, replaces both values for
that room, the same distance either way; **Follow global drift** hands the room back to
them. A room's drift number keeps showing Allowed drift even while the room is using
**Let it get cooler by** or **Let it get warmer by**, until you give that room its own
drift; the values in use are `drift_heat` and `drift_cool` on the plan sensor and on the
drift number itself. A room can also have its own values for either side; see
[Per-room uneven drift](#per-room-uneven-drift). A room still needs to be off target by
the mode switch threshold, or that side's drift if it is wider, before the whole system
switches between heating and cooling for it. The plan sensor's `zones` list shows the
values in use per room as `drift_heat` (cooler by) and `drift_cool` (warmer by), beside
`drift`. Nothing changes on the room's tile, which keeps one target.

### Start points

Each room's plan also shows where it will start heating and cooling, worked out from its
target, these settings, Allowed drift, its own drift number, and the mode switch
threshold.

- `heat_start` and `cool_start` are where the room's head starts heating or cooling while
  the outdoor unit is already in that mode.
- `heat_demand_below` and `cool_demand_above` are where the room asks the outdoor unit to
  switch to heating or cooling.
- They are the numbers MXZ is using right now, in your temperature unit: with eco on,
  they are **Away low limit** and **Away high limit**, and a heat or cool lockout moves
  its side out to **Heat anyway below** or **Cool anyway above**.
- `start_points_mode` reads `comfort` or `eco`, and `start_points_lockouts` lists any
  lockout in use (`heat`, `cool`, or both).
- `drift_heat_from` and `drift_cool_from` say where each side's drift comes from
  (`room_cooler_by`, `room_warmer_by`, `room`, `cooler_by`, `warmer_by`, or
  `allowed_drift`; see [Per-room uneven drift](#per-room-uneven-drift)), and
  `drift_source` is `room` when either side comes from the room, else `global`.
  While Away is on and **Away drift** is set, both sides read `eco_drift` in every room:
  Away drift replaces the room's own drift and the comfort drift settings until Away
  ends. `drift_source` is then `global`.
- A disabled room shows no start points.

The room's thermostat carries the same values as extra attributes. They are read-only
and change nothing the tile, Apple Home, Google Home, or Alexa see: a room with one
target still shows that one target, and a
[dual-setpoint](#give-a-room-separate-heat-and-cool-setpoints-dual-setpoint) room its
Heat to and Cool to.

### Per-room uneven drift

For power users: any room can have its own **Let it get cooler by** and **Let it get
warmer by**, in Configure → Rooms → (room), in the collapsed **Uneven drift** section.
Each takes 0.5–5 °F / 0.25–2.5 °C and is blank by default. A blank side stores nothing,
and emptying a box removes that side.

For each side, MXZ uses the first of these that is set:

1. The room's own value on this page.
2. The room's drift number, but only once you or an automation set it. A room that was
   never set, or that you handed back with **Follow global drift**, is not set, even
   though its drift number shows Allowed drift. Setting the number to exactly Allowed
   drift does count as set, because someone chose it; press **Follow global drift** to
   undo that.
3. **Let it get cooler by** or **Let it get warmer by** in Configure → Comfort →
   Advanced.
4. Allowed drift.

Each side falls through on its own. For example, with Comfort's cooler by 3 and warmer by
5, a room with its own warmer by 2 starts cooling 2 above target and heating 3 below.
Write 1.5 to that room's drift number, and it starts heating 1.5 below while still
cooling at 2 above. Leave both of a room's sides blank and nothing changes for it. As
with the global settings, a run still goes back to the target, and the room asks the
whole system to switch only past the mode switch threshold, or that side's drift if it
is wider.

The room's drift number still shows a single value, so presence automations that write to
it work as before. Its `drift_heat` and `drift_cool` attributes, like the plan sensor's,
show the drift in use on each side. `drift_heat_from` and `drift_cool_from` read
`room_cooler_by` or `room_warmer_by` for a side that comes from this page, and `room` for
one that comes from the room's drift number. `drift_source` is `room` when either side
comes from the room, else `global`.

## Give a room separate heat and cool setpoints (dual setpoint)

For power users. One target is the default, and most rooms never need more. If you'd
rather give a room a range, the way an ecobee or a Nest does, open Configure → Rooms →
(room), expand the collapsed **Dual setpoint** section, and turn on **Use separate heat
and cool setpoints**. It's off by default and set per room, so the other rooms keep one
target.

**What the room gets.** Two numbers, the room's **heat to** and **cool to** (for example
`number.mxz_coordinator_den_heat_to` and `number.mxz_coordinator_den_cool_to`), and its
thermostat shows a range: two handles on the Home Assistant tile, `target_temp_low` (heat
to) and `target_temp_high` (cool to), and no single `temperature`. The thermostat still
offers only `heat_cool` and `off`, and MXZ still picks heat or cool for the shared
outdoor unit; there's no heat or cool mode to choose, and nothing runs both at once. The
plan sensor's `zones` row for the room gains `target_low` and `target_high`.

<table>
<tr>
<td width="50%"><img src="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/mxz-configure-room-dual-setpoint.png" alt="Configure room page titled Den with the Dual setpoint section open, its description, and Use separate heat and cool setpoints switched on, with the Cloud or generic head (beta) and Door/window pause sections below, before Submit."></td>
<td width="50%"><img src="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/mxz-thermostat-dual-setpoint.png" alt="Den thermostat card showing a range of 68 °F and 74 °F, Idle, with the room at 69 °F and heat/cool selected; beside it a Den card with Den heat to 68 °F, Den cool to 74 °F, and Den target 71 °F."></td>
</tr>
<tr>
<td>Configure → Rooms → Den, with <b>Dual setpoint</b> opened and the switch on.</td>
<td>After saving, with heat to 68 °F and cool to 74 °F: the 69 °F room is inside the range, so it rests, and the target number shows the middle, 71 °F.</td>
</tr>
</table>

**How it runs.** The room heats when it falls below heat to by its drift, and runs back up
to heat to. It cools when it rises above cool to by its drift, and runs back down to cool
to. In between, it rests. With the default drift of 1 °F, a 68–74 °F room heats below 67
and stops at 68, and cools above 75 and stops at 74. That's the one difference from a
single target, where every run goes back to the target. Everything else works the same
way, per side:

- Drift, uneven drift, per-room uneven drift, and the room's drift number set how far
  past each edge the room can get before a run starts.
- The room asks the outdoor unit to switch between heating and cooling only past the mode
  switch threshold (or that side's drift, if it's wider), measured from heat to on the
  heat side and from cool to on the cool side.
- The heads get setpoints built from heat to while heating and from cool to while
  cooling.
- Fan boost speeds up by how far the room is outside the range (0 inside it).
- `heat_start`, `cool_start`, `heat_demand_below`, and `cool_demand_above` are worked out
  from heat to and cool to, and they're the numbers MXZ uses.
- Eco ignores heat to and cool to and uses **Away low limit** and **Away high limit**, as
  it always has. A heat lockout moves the heat side out to **Heat anyway below**, and a
  cool lockout moves the cool side out to **Cool anyway above**. The freeze floor, the
  overheat ceiling, priority, and hands-off are unchanged.

**The rules for heat to and cool to.** Both move in the room's step: 1 °F (0.5 °C), or
0.5 °F for a head that holds finer steps (see
[Room target steps follow the head](MIGRATION.md#room-target-steps-follow-the-head-unreleased)).
They stay inside the room's limits (its thermostat's `min_temp` and `max_temp`). They stay at least 2 °F
(1 °C) apart. Move one too close to the other, or past it, and the other one is pushed
along to keep the gap, the way an ecobee or a Nest does. If pushing it would take it past
a limit, the change is refused. Setting both at once closer than the gap, or crossed, is
refused too. A refused change shows an error and changes nothing; nothing is ever clamped
quietly.

**The room's target number stays.** It shows the middle of the range, which can be a half
degree (for example 71.5 °F). Writing it moves the whole range so it's centered on the new
value, keeping its width, and slides it back inside the limits if needed. So a presence
automation that sets the guest room to 66 when nobody's home keeps working after you
switch that room to a range.

**Turning it on and off.** Turning it on starts the range around the room's target at the
minimum gap: a 70 °F target becomes 69–71 °F, and 21 °C becomes 20.5–21.5 °C. Turning it
off while the integration is loaded sets the target to the middle of the range, rounded
to the step (exact halves round to the even step, as the tile does: 68–73 °F becomes 70),
and removes the heat to and cool to numbers. A restart keeps the range. If a restored
range no longer fits the head's limits with the gap, it's re-centered at the gap, and the
room's `control_reasons` say so until you next change it.

A save that only turns the option on or off is applied in place, with no reload: the
room's thermostat stays available, and its features, range, and target change in one
step. That's what lets Apple Home pick up the change (see below), and the rest of the
system isn't disturbed: the other rooms keep their runs, and the mode-change wait isn't
restarted. A save that also changes something else (for example, the room's uneven drift
on the same page) reloads the integration, as every other save does, with the same result
for the room. After such a save, reload the HomeKit bridge (Settings → Devices & services
→ HomeKit Bridge → Reload) or restart Home Assistant so Apple Home shows the change. To
avoid that, save the toggle on its own.

**Voice and other apps.** These follow Home Assistant's own bridges:

- **Apple Home** shows the room in Auto with a heating and a cooling threshold. Home
  Assistant's HomeKit bridge rebuilds a thermostat when its features change while it
  stays available, so a toggle saved on its own reaches Apple Home without reloading the
  bridge; one saved with other changes needs a bridge reload or a restart (see above).
  This is read from the bridge's code and tested against a copy of its rule. On a real
  install, the bridge's store was rewritten with the two thresholds after a toggle saved
  on its own, with no bridge reload; it hasn't been checked on an iPhone
  yet. Apple Home sends a threshold change as a pair with the other one unchanged, so
  the push rule applies. When you drag one threshold past the other, though, Home
  Assistant's HomeKit bridge pushes first: it sets the other one 5 °C (9 °F) away,
  within the room's limits, so you see that wider push rather than MXZ's 2 °F (1 °C).
- **Google Home** shows the low and high setpoints in heat-cool, and setting the range
  sets both. A single number for the room ("set the living room to 70") reaches it as one
  temperature, which Home Assistant refuses for a range, so nothing changes. Google hears
  about the refusal only when Report state is off; with it on, Home Assistant answers
  Google before the refusal.
- **Alexa** shows a lower and an upper setpoint in Auto, and "make it two degrees warmer"
  moves both. A single target from Alexa is refused by Home Assistant after Alexa has
  already answered, so Alexa may say OK while nothing changes.
- **Turning it on or off, for Google and Alexa.** Through Home Assistant Cloud, the
  thermostat's changed features make Google sync and Alexa rediscover it on their own,
  with or without a reload. A manually set up Google Assistant or Alexa skill isn't told,
  so ask it to sync or discover devices, as for any new device. Neither app was checked on
  a phone.
- **Assist** (Home Assistant's own voice) can't set a range: its set-temperature intent
  only matches thermostats with one target. `climate.set_temperature` with only
  `temperature` is refused for a range room too; send `target_temp_low` and
  `target_temp_high`. For one number in an automation or a script, write the room's
  target number, which moves the range.

## Accept changes made at the head

A setpoint or off set at a head, with its IR remote or its own app, is adopted instead of
written over, once it has held for about 5 seconds. It's on by default, including for rooms
set up before it existed. To make MXZ the only writer, turn off **Accept changes made at the
head** in Configure → Comfort. A change at a head is then written over, as it was before.

| At the head | What the room does |
| --- | --- |
| A new setpoint | The room's target follows it: the high edge in cool, the low edge in heat, or the one setpoint of a single-setpoint head. In a [dual setpoint](#give-a-room-separate-heat-and-cool-setpoints-dual-setpoint) room, Cool to in cool and Heat to in heat, pushing the other at the minimum gap. |
| Off | The room is disabled, and stays off. A room with [Let its own remote run it](#run-one-room-from-its-own-remote) on is then its remote's, as when it is disabled anywhere else. |
| On, to heat or cool | The room is enabled, with the new setpoint if it has one. MXZ acts on the room once both are in place, so it never turns the head off in between. |
| Heat instead of cool, or cool instead of heat | Never adopted. MXZ still picks the shared mode, so the head goes back on the plan's mode: at the next update, or with the new target once it is adopted if the change came with a setpoint. |
| `heat_cool`, `auto`, or `dry` | Never adopted. Put back after about 20 seconds, unless [Allow Dry mode](#allow-dry-mode) leaves `dry` alone. |
| `fan_only` | Never adopted. Put back at the next update. |

**Not adopted.** These are put back at the next update, as with the option off, or left alone
where MXZ writes nothing:

- During Eco idle or a standby hold, or with **Coordinator enable** off. A change made in one
  of those isn't adopted when it ends either, and neither is one made while Home Assistant was
  down or still starting.
- A head the plan parked, in `fan_only` or off. An off while the plan itself wants off can't be
  told apart from the plan's.
- A room paused for its door or window ([Running the room anyway](#running-the-room-anyway) is
  unchanged), or a disabled room with [Let its own remote run it](#run-one-room-from-its-own-remote)
  on: its head is its remote's, and turning it on doesn't enable the room.
- During a [freeze floor or overheat ceiling](#freeze-floor-and-overheat-ceiling) run.
- A setpoint on a [cloud](#cloud-heads-beta) or [generic](#generic-heads-beta) head with a drive
  offset. It runs past the room's target by that offset, so what it shows isn't the target. Its
  off and on are adopted; set the offset to 0 and its setpoint is too.

A room with [Leave the head on at target (beta)](#leave-the-head-on-at-target-beta) keeps its
head on at the target while the room is satisfied, so a setpoint set at the head is adopted
then too, as during a run. In such a room, a parked head turned on at the head in the mode the
house is in, while the room is at its target, is left on
([details](#leave-the-head-on-at-target-beta)); any other mode is put back as above.

**Safety still wins.** An adopted target is held to the room's bounds: the Lowest and Highest
setpoint, and what the head accepts. A Lowest or Highest setpoint off the room's step limits the
target to the step just inside it (59.5 °F gives 60 on a whole-°F room). A room turned off at its head still has its freeze floor
and overheat ceiling.

**MXZ's own writes.** MXZ remembers its recent mode and setpoint writes, per head, until the
head's reports pass them, the same way it does for [fan speeds](#who-drives-the-fan). So a slow
head showing a write of MXZ's late isn't read as a person. While a head is behind, a change at
it to one of those remembered values reads as MXZ's own and is written over; any other value is
adopted. A change undone within the 5 seconds does nothing, and a change to the
room in Home Assistant during those 5 seconds wins over the one at the head, as the later one.
A start inside those 5 seconds drops the change. See
[F1's limits](formal/PARKED-FINDINGS.md#f1-limits) for the fan's version of these costs.

Automated tests use invented heads. A real IR remote on Mitsubishi heads is on the check list
before this ships in a release.

The idea, its scope and its first version are
[@BHSPitMonkey](https://github.com/BHSPitMonkey)'s
([Discussion #103](https://github.com/dkpnw/ha-mxz-coordinator/discussions/103)).

## Where a room's target came from

Each room's row in `sensor.*_plan` shows where its target last came from and when:

- `target_source` is `head` when the target was adopted from a change made at the head
  ([Accept changes made at the head](#accept-changes-made-at-the-head)), and
  `home_assistant` when it was set through the room's thermostat or its target, Heat to or
  Cool to number. A dashboard, a voice assistant, Apple Home, a script and an automation
  are all `home_assistant` here; the thermostat's
  [`last_request`](#the-last-change-in-a-room) says a person or an automation when Home
  Assistant knows which. It is `null`
  until the target is first set after installing, and when the target came back from data
  that has no source (a store written by an earlier release, or a target an earlier release
  changed after a rollback).
- `target_set_at` is when that happened, in UTC to the second (for example
  `2026-11-28T15:04:05+00:00`), or `null` with no source.

A dual setpoint room has one source for its range. A restart or a reload keeps both values,
and nothing expires them: the next change replaces them. They are only a record. MXZ
doesn't read them to decide anything, and doesn't send any head something new because of them.

**A schedule that leaves a person's change alone.** An automation that sets targets on a
schedule can skip a room whose target was set at its head in the last few hours:

<!-- {% raw %} -->

```yaml
conditions:
  - condition: template
    value_template: >
      {% set room = state_attr('sensor.mxz_coordinator_plan', 'zones')
         | default([], true) | selectattr('name', 'eq', 'Den') | first | default(none) %}
      {{ room is none or room.target_source != 'head'
         or now() - as_datetime(room.target_set_at) > timedelta(hours=3) }}
```

<!-- {% endraw %} -->

**Comfort priority for a room someone just changed.** A template `binary_sensor` that is on
for two hours after a change at the head can be the room's
[Comfort priority](#comfort-priority) entity:

<!-- {% raw %} -->

```yaml
template:
  - binary_sensor:
      - name: "Den changed at its head"
        state: >
          {% set room = state_attr('sensor.mxz_coordinator_plan', 'zones')
             | default([], true) | selectattr('name', 'eq', 'Den') | first | default(none) %}
          {{ room is not none and room.target_source == 'head'
             and now() - as_datetime(room.target_set_at) < timedelta(hours=2) }}
```

<!-- {% endraw %} -->

Use your own plan sensor's entity ID and room name. The plan sensor is `unavailable` for a few
seconds after a start, and after a change it shows the new source with the next plan, a few
seconds later. Use an on/off entity like this one: Comfort priority recomputes each time its
entity changes, so a sensor that counts down every minute recomputes every minute.

The idea is [@danolson1](https://github.com/danolson1)'s
([Discussion #166](https://github.com/dkpnw/ha-mxz-coordinator/discussions/166)).

## The last change in a room

Each room's thermostat (`climate.*_thermostat`) shows two short records, so its history can
answer "why did this room stop?" the next day. The plan sensor's history leaves the room rows
out to stay under the Recorder's size limit, and the thermostat's history is kept.

- `last_request` is the last thing asked of the room. `change` is `turned_on`, `turned_off`
  or `target` (a new target, Heat to or Cool to), `by` is who asked, and `at` is when, in UTC
  to the second. A mode and a temperature asked in one call are one request, the turn-on. A
  request MXZ refuses, one that changes nothing, a fan speed and a Dry pick are not recorded.
- `last_run_change` is the last thing MXZ did with the room's head. `change` is `heat` or
  `cool` when MXZ started running the room in that mode and `stopped` when it stopped,
  `reason` is why, and `at` is when.

| `by` | Who asked |
| --- | --- |
| `person` | A signed-in Home Assistant user, on a dashboard or through a script they ran. |
| `automation` | An automation, or a script it called, that another change set off. |
| `head` | A change made at the head that MXZ adopted ([Accept changes made at the head](#accept-changes-made-at-the-head)). |
| `null` | Home Assistant doesn't say. A time-triggered automation, Apple Home and any call made without a user all read this way. MXZ doesn't guess. |

| `change` | `reason` | Meaning |
| --- | --- | --- |
| `heat`, `cool` | `call` | The room called for that mode and the outdoor unit is in it. |
| `heat`, `cool` | `floor` | The room's [freeze floor or overheat ceiling](#freeze-floor-and-overheat-ceiling) tripped. |
| `stopped` | `at_target` | The room has no call left. |
| `stopped` | `other_mode` | The room calls for the mode the outdoor unit isn't in. |
| `stopped` | `disabled` | The room is off. After a freeze floor run, the room is off and no longer below its floor. |
| `stopped` | `paused` | Its [door or window pause](#doorwindow-pause) holds it. |
| `stopped` | `no_reading` | Its temperature reading can't be used. |
| `stopped` | `dry` | A person runs its head in [Dry](#allow-dry-mode). |
| `stopped` | `eco` | Eco idle is on, and the room is inside its wider band. |
| `stopped` | `lockout` | The lockout of the mode it ran in is on. |
| `stopped` | `not_driving` | MXZ isn't driving the heads: the Coordinator switch is off, or a standby hold parks them. |

When more than one reason holds, the record gives the first in this order: `not_driving`,
`disabled`, `paused`, `no_reading`, `dry`, `other_mode`, `eco`, `lockout`, `at_target`.

The two are separate, so neither hides the other: a room a person turned off shows
`turned_off` by `person`, and `stopped` for `disabled`.

What the records don't say:

- Neither is saved. After a restart or a reload both are `null` until something changes, and
  the first plan after a start records nothing, so a run that was already going leaves
  `last_run_change` empty until it ends.
- `last_run_change` is about MXZ's run for the room, and the head can differ. A room with
  [Leave the head on at target](#leave-the-head-on-at-target-beta) shows `stopped` for
  `at_target` while its head stays on, and a head that refuses a command still shows the
  start. For what the head itself reports, read the thermostat's
  [action](#what-the-thermostats-action-shows) and the room's `command_status`.
- They are only a record. MXZ doesn't read them to decide anything. They are on the
  thermostat only: the plan sensor's rows and diagnostics don't carry them.

## Run one room from its own remote

**Let its own remote run it while disabled** is a per-room setting in Configure → Rooms →
(room) → **Own remote**. It is off for every room until you turn it on. With it off, MXZ
keeps a disabled room's head off, and a head turned on to heat or cool at the head enables
its room again. That is [Accept changes made at the head](#accept-changes-made-at-the-head), which is on by
default for every install. To have MXZ turn the head back off instead, turn that option off
in Configure → Comfort.

With it on, when you disable that room (its switch, or its tile set to `off`):

- MXZ sends `off` and keeps sending it until the head reports `off`. A command the head's
  integration rejects, or one that returns while the head still reports a running mode,
  does not count. If the head is already off, nothing is sent.
- From then on MXZ sends that head nothing. Use its own remote, timer, or app. This holds
  across a Home Assistant restart. Enabling the room hands the head back to the plan;
  disabling it again sends `off` again, until it lands.
- MXZ cannot tell an `off` that never arrived from one someone undid a moment later, so
  the first `off` the head reports, with no other command of MXZ's still in flight, ends
  the parking. That includes an `off` the head's integration reports for a moment while
  it reconnects, if it does that.
- The room tile stays `off`, because its mode is the room's coordinator switch: turning
  the tile on still enables the room. Its action shows what the head is doing: the head's
  own action if it reports one, else heating, cooling, fan, or drying from its mode. In
  Apple Home that is the current state; the target, and so most likely the tile's label,
  stays Off.
- If the head runs `heat` or `cool`, that counts in the shared direction, below every
  enabled room, unless the room is marked [Safety priority](#safety-priority) and that
  sensor is `on`. Otherwise it decides the direction only when no enabled room is calling
  or still running to its target, and a direction change it causes alone does not start
  the mode-change wait, so an enabled room that then calls the other way is not held back
  by it. Once an enabled room runs in the direction it chose, the wait starts, just as if
  that room had chosen it, also after a reload or a restart in between.
- `sensor.*_plan` shows the head's vote in that room's `hands_off_vote` (its `hands_off`
  reads `parking` or `released`), and `standoff` is true when it and another room want
  opposite modes. The plan's top-level `mode_by_hands_off` is true when the vote, not an
  enabled room, set the shared mode on that update: no enabled room is calling or still
  running to its target and the vote picks a mode the enabled rooms alone would not, or
  the mode goes back after the vote ends. Such a change starts no mode-change wait. With
  **Resting mode** set to Cool or Heat it stays true while the vote holds the mode away
  from rest; on Last used it is true only on the update that makes the change. With no
  room opted in it is always false.
- If the head goes unavailable, its last heat or cool keeps counting for **Keep a lost
  head's vote for** (30 minutes by default), then stops. See
  [When a head goes unavailable](#when-a-head-goes-unavailable).
- A standby hold still holds this head too: at the hold's park mode, or `off` under an
  `eco` hold, for as long as the hold lasts. Afterwards the head is left alone again. MXZ
  does not "heal" this head out of `dry` or `auto`.

Two heads on one outdoor unit asking for opposite modes is still a standoff that the
outdoor unit settles its own way (see
[the problem in detail](HOW-IT-WORKS.md#the-problem-in-detail)): the room you run by hand
can make an enabled room wait, or wait itself.

### Count its vote only while it runs

*New in 3.13.0.* **While its own remote runs it, its vote counts** is a second
per-room setting on the same page, right below **Let its own remote run it while
disabled**. It only matters with that one on.

- **Whenever it is set to heat or cool (default).** The head's vote counts for as long as
  it sits in `heat` or `cool`, as described above. Every room of an existing install
  stays on this after upgrading, and it stores nothing, so nothing changes until you pick
  the other option.
- **Only while it is heating or cooling.** The vote counts only while the head itself
  reports, in its own `hvac_action`, that it is running that way: `heating` in `heat`,
  `cooling` in `cool`. When it stops (for example `idle` at its own setpoint), the vote
  keeps counting for 10 minutes, then stops. This rides out the short idle gaps an
  inverter shows near its setpoint. If it runs again within those 10 minutes, it simply
  keeps counting.

Why: a head left in `heat` that reached its own setpoint hours ago still votes heat, and
when no enabled room is calling, that idle vote holds the outdoor unit in heat while
another room that needs cool waits. With this option, an idle head stops holding it. It
matters most with two or more rooms run from their own remotes, or one that sits in the
opposite mode for long stretches.

Details:

- **The mode still decides which way.** The vote is still the head's mode; the action
  only decides whether it counts. MXZ never invents a vote from the action: a head in
  `fan_only`, `dry`, `auto`, `heat_cool`, or `off` has no vote, running or not.
- **A mode and action that disagree are ignored.** A head's action can lag its mode for a
  poll after someone changes it: `off` while still reporting `heating`, or `fan_only`
  while still `cooling`. Such a report never starts, extends, or restarts a vote or its
  10 minutes. Switching the head to another mode ends its vote at once; switching back
  counts again only once it is seen running.
- **A run reported just after a mode change waits 15 seconds.** The action can also lag
  the other way: right after its mode changes, a head can report running in the new mode,
  left over from the run before. On a test system, a head MXZ had just run in heat and
  parked off read `cooling` 0.3 seconds after a remote set it to cool, kept that for 5
  seconds, and really started cooling 100 seconds later. So a `heating` or `cooling`
  report within 15 seconds of the head's mode changing (by anyone, MXZ's own off
  included) doesn't count yet, and if the head goes idle inside those 15 seconds no
  10-minute hold starts. If it is still running when they end, the vote counts then,
  without waiting for another report. Real starts on that system came 10.6 to 16.7
  seconds after a mode change, so they count at most a few seconds later. A head that
  starts running in a mode it has been in for longer, or runs again in the mode it was
  already counted in, counts at once, and stops still count at once.
- **A head that reports no `hvac_action`** votes as if this were set to the default. A
  head that has reported one since MXZ started stays judged by it, so a single report
  without it (as across a reconnect) is not running and can't bring back the idle vote.
  The room's row in `sensor.*_plan` shows which applies (`vote_basis`). Only the head's own
  attribute counts: the action MXZ's room thermostat shows for a head that reports none
  is worked out from its mode, and is never treated as what the head is doing.
- **Safety priority still wins.** While the room's [Safety priority](#safety-priority)
  sensor is `on`, the vote counts whenever the head is set to heat or cool, running or
  not, with no 15-second wait.
- **Nothing else moves.** It is still the same low vote: an enabled room that is calling
  or still running to its target outranks it, and the mode-change wait applies as before.
  The freeze floor and overheat ceiling work from the room's temperature, not this vote.
  MXZ sends the head nothing for this: no mode, no fan.
- **When the head goes unavailable**, the vote it had when it was last seen (running, or
  inside its 10 minutes) is kept, stale, for **Keep a lost head's vote for**, exactly as
  in [When a head goes unavailable](#when-a-head-goes-unavailable). The 10 minutes don't
  run out while MXZ can't see the head. A head that was idle with no vote left has
  nothing to keep.
- **After a restart or reload** nothing is restored: the head counts again only once it
  is seen running.
- `sensor.*_plan` shows `vote_basis` (`action`, or `mode` for a head that reports no
  action) and `vote_hold_until` (when the vote of a head that stopped running stops
  counting, or `null`) on the rows of rooms set to this option.

The idea of reading each room's vote from what Home Assistant observes, rather than from
the order events arrived, comes from @csingley's
[ha-climate-zone-sequencer](https://github.com/csingley/ha-climate-zone-sequencer)
(commit [f911e4a](https://github.com/csingley/ha-climate-zone-sequencer/commit/f911e4a1cb70ea247205491719bb2295e2a8ebbd),
"derive zone votes from observations, not event recency"; MIT License, see
[NOTICE](../NOTICE)). Counting a vote only while the head runs is MXZ's extension of it.

**Not tested on hardware yet.** The automated tests use invented heads. The cn105 heads
on a test system report `hvac_action` (`off`, `idle`, `heating`, `cooling`, `fan`) and
showed the lag described above, but the option itself has not run on them.

## Allow Dry mode

*New in 3.15.0, off by default.* Most heads have a Dry (dehumidify) mode of their own.
MXZ asks a head for it only when a person picks Dry on the room's MXZ thermostat (3.16.0,
below), and without this option it treats a head someone puts in `dry` like one put in
`auto`: it puts it back after about 20 seconds. Turn on **Allow Dry
mode** for a room (Configure → Rooms → (room)) to let a person run that room's head in
Dry. The option shows only for a head that lists `dry` among its modes. Thanks to
[@mikepell007](https://github.com/mikepell007), whose tip on the
[Home Assistant forum](https://community.home-assistant.io/t/1018382) prompted it.

Allow Dry mode is off by default. When it's on, Home Assistant's HomeKit bridge shows Dry
as Cool, so Apple Home may show a Cool choice for that room, which can be confusing.
Leave it off if you use Apple Home and don't need Dry.

While the room is enabled and someone has its head in Dry:

- **MXZ leaves the head alone.** No heal, and no mode, setpoint, fan, or vane writes.
  A fan speed someone picks in Dry is a manual pick like any other: the room's Fan auto
  switch turns off, and the speed is kept after Dry ends, until you hand it back.
- **The room's target waits.** The room asks for no heat or cool of its own; its plan
  row shows demand `neutral` and engage `satisfied`. Once the head leaves Dry, the room's
  target counts again.
- **The head is a vote for cool.** On a multi-split, Dry runs the refrigerant the cooling
  way, so Dry and Cool can share the outdoor unit and Dry and Heat can't. The vote ranks
  like a head run from its own remote: below any enabled room's heat or cool call, a
  Safety priority want, and a tripped freeze floor, and settled with other such votes by
  room order. The room's own Safety priority sensor doesn't raise it. With **Cool
  lockout** on there is no vote. When nobody else calls, the vote turns the shared mode
  to cool once the mode-change wait allows, and that change starts no new wait.
- **If another room needs heat, the Dry head is parked.** When the shared mode is heat
  and some room wants it (a room calling or running heat, a head run from its own remote
  in heat, or a tripped freeze floor), MXZ turns the Dry head to its idle setting
  (**When a room reaches target**) and sends one notice, for example "Bedroom Dry
  paused: the outdoor unit is heating for Rec room. MXZ won't turn Dry back on; choose it
  again when you want it." MXZ doesn't put Dry back later. Heat that is only the resting
  mode, with no room wanting it, parks nothing.
- **Leaving Dry dries the coil.** Dry wets the coil as cooling does, so with **Dry the
  coil (fan only), then off** the head runs `fan_only` for the coil drying time after it
  leaves Dry, then turns off. A room with **Leave the head on at target** does the same when
  you press heat or cool at its head to leave Dry: that press is not a parked head turned on.
  If you change the setpoint with the same press, the room takes the new target and reads its
  head again, which leaves a head at that target on.
- **After a restart** a head still in Dry is left alone, and its vote counts again.

What doesn't change:

- With the option off, nothing changes from 3.14.0.
- A disabled room is held off as always (or, with **Let its own remote run it while
  disabled**, left to its remote; there `dry` still has no vote).
- A standby hold parks a Dry head like any other. Eco idle (away) doesn't: the head is
  left in Dry and votes as above.
- **Cloud heads (beta)** follow the same rules. A report of Dry that may be older than
  MXZ's last write (inside the confirm wait) isn't taken as someone's Dry, so after MXZ
  parks a cloud head, a late poll that still shows Dry changes nothing.
- MXZ sends `dry` only when Dry is picked on the room's thermostat (below), so the
  commands an ESPHome (CN105) head receives are otherwise unchanged.

### Dry on the room thermostat

*New in 3.16.0.* With the option on, and while the room's head lists `dry`, the room's
MXZ thermostat (`climate.*_thermostat`) offers Dry beside Off and Heat/Cool. Thanks to
WhimsySpoon on the [Home Assistant forum](https://community.home-assistant.io/t/1018382/14)
for the request.

- **Picking Dry** enables the room and sends the head `dry` once. MXZ writes no fan, vane
  or setpoint, so a fan speed you picked is kept. From then on it is the Dry above: the
  room's target waits (it stays shown), the head votes cool, and heat for another room
  parks it with one notice. Until the head reports Dry (up to 60 s, or a cloud room's
  confirm wait if longer) MXZ treats it as in Dry and sends it nothing else; if it never
  does, the room's plan has the head again and a warning is logged.
- **The thermostat shows Dry** whenever MXZ keeps the head in Dry, also a Dry someone set
  on the head's own remote: `hvac_action` is the head's own (`drying`) while held, and
  `idle` while it is being parked for heat. Once a parked head has left Dry the
  thermostat shows Heat/Cool. A mode you pick on the thermostat (Dry, Heat/Cool or Off)
  shows at once, before the head reports it.
- **Heat/Cool** takes the head out of Dry and back to the room's plan; **Off** turns the
  room off, and its head off, as for any room turned off. Leaving Dry starts the coil-dry
  run as above; a room turned off holds its head off, so that run happens only if the
  room is turned back on within the coil drying time.
- **Dry ends with one notice** if the option is turned off, or the head stops listing
  `dry`, while in Dry, for example "Bedroom Dry ended: Allow Dry mode was turned off. MXZ
  is back on the room's temperature goal." The thermostat then offers Off and Heat/Cool,
  and the plan has the head again at once.
- **Dry can't be picked** while the Coordinator switch is off or a standby hold is on;
  Home Assistant shows why, and nothing is written. Cool lockout doesn't hide it: Dry then
  has no vote, as above. A stale room sensor doesn't end it either, since Dry doesn't use
  the room's reading.
- **After a restart** a head still in Dry is shown as Dry and left alone. Nothing new is
  stored: the head's own mode is what MXZ goes by.
- **Apple Home:** Home Assistant's HomeKit bridge reads a thermostat's modes when it
  builds the accessory, and shows Dry as Cool on a thermostat with no Cool mode of its
  own, as this one has none. So once the bridge has built this room with Dry listed, the
  Home app shows a Cool choice that picks Dry, and shows Dry as Cool. Checked by reading
  Home Assistant 2026.10's HomeKit code, not on a device.
- A room without the option, or whose head lists no `dry`, offers Off and Heat/Cool
  exactly as before.

On `sensor.*_plan`, the row of a room with the option on adds `allow_dry: true`, `dry`
(`held` while MXZ leaves the head in Dry, `parked` while another room's heat has MXZ park
it, otherwise null), and `dry_vote` (`cool`, or null). The room's thermostat shows
`drying` while its head is held in Dry. A room without the option has none of these
keys.

Not tested on hardware yet: Dry as a cool vote, and parking a Dry head when another room on
the same outdoor unit wins heat. Both are covered by tests with invented heads only.

## Safety priority

Any room, enabled or run from its own remote, can be marked **Safety priority** in
Configure → Rooms → (room) → **Priority**: an optional binary sensor reference. It is
unset for every room, so nothing changes until you wire one.

While that sensor reads `on`, the room's want for heat or cool outranks every other
room's, enabled or run from its own remote, regardless of room priority. That includes
an enabled room that is calling or still running to its target, which an ordinary vote
never overrides. If two rooms marked Safety priority are `on` and want opposite modes,
room priority decides between them. A tripped
[freeze floor](#freeze-floor-and-overheat-ceiling) still ranks above it, and a tripped
overheat ceiling shares its tier, settled by room order.

Taking the direction from an enabled room that is calling or still running to its target
parks that room's head, so it starts the mode-change wait like any other reversal: a
sensor that flaps on and off cannot reverse the compressor twice inside one wait.
Deciding the direction while no enabled room is calling or still running does not start
the wait, the same as an ordinary vote. A wait already running still applies to the
safety room's want too. `sensor.*_plan` shows each room's sensor in its
`safety_priority`, and the top-level `mode_by_safety` is true while a room marked Safety
priority is asserting and its want is the shared mode.

What the sensor should mean:

- **It raises a want the room already has, and creates none.** It only makes the room's
  own heat or cool want win: an enabled room's call, or the heat or cool a head run from
  its own remote is running. An enabled room that is not calling (including one coasting
  to its target inside its band), or a head that is off, fan-only, or drying, has no want
  to raise, and the sensor does nothing for it. It never starts heat or cool by itself,
  so it is not freeze protection.
- **A standby hold limits it.** An `off` or `fan_only` hold parks every head, the safety
  room's included. Under an `eco` hold (the default), an enabled room calls only past the
  Away limits, so the sensor can raise only such a call. Under any hold, a head run from
  its own remote is held and casts no vote.
- **Only the exact state `on` counts.** `off`, `unavailable`, `unknown`, or a missing
  entity is no priority.
- **A sensor stuck `on` keeps that room's want on top for as long as it is on**, and a
  room wanting the other mode waits the whole time. Drive it from an automation or
  template with a clear `off` condition, and consider what happens if it sticks.
- Reserve it for a real floor or ceiling condition in that room, not everyday comfort: an
  override that is on every day defeats the priority order.

For a disabled room that must not freeze or overheat, use
[Freeze floor and overheat ceiling](#freeze-floor-and-overheat-ceiling) instead: that does
start heat or cool.

## Comfort priority

When rooms on one outdoor unit want opposite modes, the room higher in the room order
wins. **Comfort priority** lets an occupied room go first instead. It is an optional
entity per room, in Configure → Rooms → (room) → **Priority**, directly under Safety
priority. It is unset for every room, so nothing changes until you wire one.

The entity can be an on/off entity (`binary_sensor` or `input_boolean`, such as an
occupancy sensor) or a number entity (`number`, `input_number`, or a `sensor` with a
numeric state):

- `on` counts as 1. Any other on/off state counts as 0.
- A number counts as its own value. A higher number wins: a number entity reading 2 goes
  ahead of an occupied on/off sensor (1).
- 0 means no comfort priority. Negative numbers, NaN, infinity and text count as 0, so the
  entity can move a room up but never down.
- `unavailable`, `unknown`, or a missing entity counts as 0 too. It never blocks a
  decision; the room just keeps its normal place.
- Rooms with the same comfort priority fall back to the room order.

It only reorders rooms within the same rank. Strongest first, nothing below can override
anything above:

1. A tripped [freeze floor](#freeze-floor-and-overheat-ceiling).
2. Rooms whose [Safety priority](#safety-priority) sensor is `on`, and tripped overheat
   ceilings. They are settled by room order, exactly as before; comfort priority has no
   effect on them.
3. The mode-switch wait (**Minimum time between mode switches**), including a wait
   carried over a restart. A room that wins by comfort priority still waits for it.
4. An enabled room's real demand, ordered by comfort priority, then room order. A call
   for the other mode still waits for a room that is running to its target, as any call
   does ([Finish the run first](#finish-the-run-first)).
5. A room [run from its own remote](#run-one-room-from-its-own-remote), and a head in
   [Dry](#allow-dry-mode), ordered the same way. These votes count only when no enabled
   room is calling or still running to its target, so a boosted vote never beats a real
   demand.

When the entity changes, MXZ recomputes at once. If that puts a room ahead that wants the
other mode while another room is running to its target, the room waits for the run like
any call ([Finish the run first](#finish-the-run-first)). Otherwise the mode may flip
once the normal mode-switch wait has run out; there is no extra delay.

**A stuck "on" stops counting.** An on/off entity that has been `on` for longer than
**Comfort priority stale limit** (Configure → Comfort → Advanced; 12 hours when blank)
stops counting, and the room's status reads `stale` until the entity changes again. The
age is Home Assistant's own `last_changed` for the entity, so MXZ stores nothing for it.
After a Home Assistant restart the entity's state is written again at startup, so its
age counts from then. Set the limit to 0 for no limit. It never applies to number
entities. MXZ wakes up at the moment an `on` goes stale, so the boost drops on time.

`sensor.*_plan` shows, in each room's row, `comfort_priority_entity`, the
`comfort_priority` used (0 when none) and `comfort_priority_status`, which says why:
`not_set`, `on`, `off`, `stale`, `number`, `unavailable`, `unknown`, `missing` or
`not_a_number`. The top-level `mode_by_comfort_priority` is true only when comfort
priority changed the answer: the same update with every comfort priority at 0 would have
chosen the other mode. It stays false when the boosted room would have won by room order
anyway, and while the mode-switch wait holds a mode that comfort priority just chose.

The idea is [@csingley](https://github.com/csingley)'s comfort priority rank in
[ha-climate-zone-sequencer](https://github.com/csingley/ha-climate-zone-sequencer)
(commit f911e4a). MXZ maps the entity differently: an unreadable entity there sorts its
room last, while here it is simply no boost.

Not tested on hardware yet: covered by the automated tests with invented rooms only.

## When a head goes unavailable

A head that drops off the network reads `unavailable` in Home Assistant, or disappears
from it. MXZ can neither see what that head is doing nor send it anything, but it may
still be running on the shared outdoor unit. So MXZ keeps counting what it last saw for a
while, then lets go:

- **For a time limit, its last vote still counts (`stale`).** A room run from its own
  remote keeps the heat or cool its head last showed. An enabled room keeps its demand and
  its run to target in the heat-versus-cool decision, as before. If a room run from its
  own remote has its Safety priority sensor `on`, its last heat or cool keeps its safety
  rank while stale, so for up to the limit it can take the mode from an enabled room that
  is calling. Holding the last vote keeps a short dropout from swinging the shared mode.
- **Then it expires (`expired`).** After **Keep a lost head's vote for** (Configure →
  Comfort → Advanced: 1 to 240 minutes, or blank for 30), the vote stops counting. A
  room run from its own remote no longer sets the direction, and an enabled room stops
  holding the shared mode, so MXZ can switch it for a room waiting for the other mode.
  MXZ keeps sending an enabled room's lost head its usual commands, but a head that
  loses its connection to Home Assistant doesn't take them: it keeps running its last
  command. Mitsubishi's outdoor unit stays in that head's mode, so a room that needs the
  other mode may wait in standby until the head reconnects or is turned off at the unit.
  On a real install, a lost head kept heating the whole time it was offline,
  about 7.5 minutes, and the other room sat in standby after the vote expired; when the
  head reconnected, MXZ turned it off and the other room started cooling, and no faults
  were seen.
- **A head that comes back counts again at once (`live`).** Any reversal that follows
  waits out the mode-change wait as usual.
- **Kept as before:** an enabled room whose Safety priority sensor is `on` keeps its want
  after the limit, and a tripped freeze floor or overheat ceiling is never dropped by it.
  A floor whose own head is unavailable already casts no want, as before.
- **Only a lost head counts.** `unknown` means the head is there without a mode: it is in
  sight, and it has no vote, as before. A head that only reports nothing new is in sight
  too.
- **Nothing about it survives a restart or reload.** Each head starts `unknown` until it
  is seen. A room run from its own remote then has no last vote, so it holds nothing. An
  enabled room's demand counts for the same time limit from the start (heads are briefly
  unavailable while Home Assistant starts), then expires.

`sensor.*_plan` shows each room's `vote_status` (`live`, `stale`, `expired`, or `unknown`)
and `lost_since`. Before 3.11.0, a room run from its own remote lost its vote the moment
its head went unavailable, and an enabled room held the shared mode for as long as its
head was gone.

<table>
<tr>
<td width="50%"><img src="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/mxz-plan-vote-stale.png" alt="The Plan sensor's Details: state heat, then Studio's zones row with engage heat, a control reason that climate.studio_head is unavailable, vote_status stale, and lost_since 2026-11-13T18:42:37."></td>
<td width="50%"><img src="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/mxz-plan-vote-expired.png" alt="The same Plan Details 46 seconds later: Studio's row still shows engage heat, now with vote_status expired and the same lost_since."></td>
</tr>
<tr>
<td>Studio's head has just gone unavailable (an invented test head, with <b>Keep a lost head's vote for</b> set to 1 minute): its vote is <code>stale</code>.</td>
<td>Past the limit it reads <code>expired</code>. <code>engage</code> still shows Studio's own call, but it no longer counts.</td>
</tr>
</table>

## Cloud heads (beta)

MXZ was built for heads on the
[echavet/MitsubishiCN105ESPHome](https://github.com/echavet/MitsubishiCN105ESPHome)
firmware. A head that reaches Home Assistant through a cloud integration instead, such as
MELCloud or Kumo Cloud, can be coordinated too, as a beta. It's opt-in for each room.

**Turn it on.** Setup asks about each head from Home Assistant's `melcloud`, the
`kumo_cloud` integration ([comfort_HA](https://github.com/jjustinwilson/comfort_HA)), or
the `kumo` integration ([hass-kumo](https://github.com/dlarrick/hass-kumo)), with
**Cloud (beta)** filled in for you to confirm. For any other head, or later, use
Configure → Rooms → (room) → **Head and wiring** → **Head type**. An ESPHome head is always
local, so its room page doesn't show Head type. Upgrading
changes nothing: every existing room stays local until you choose cloud on its page. A
room's page shows **Head type** as Local until you choose Cloud (beta) there, so saving
the page for anything else never makes a room cloud.
Reconfigure doesn't ask about a head it adds, so set that head's type on its room page.

**What MXZ does differently for a cloud head.** A cloud integration polls, so its head
reports a command seconds to minutes late, may drop writes it gets too fast, and can't
take your room sensor as its own. So for a cloud head MXZ:

- sends the mode on its own call, then one setpoint (never a low/high pair);
- sends a setpoint past your target while the room runs, by the room's **Setpoint drive
  offset** (2 °F / 1 °C by default, 0 for the bare target), so the head's own sensor
  doesn't stop it early. Your room sensor still decides when the room is done. The
  setpoint is rounded to the head's own step (1 °F or 0.5 °C if it reports none) and kept
  inside the head's limits;
- writes each head at most once per **Write interval** (60 s by default, 30-300 s). A
  newer change waits and replaces the older one;
- waits a **Confirm wait** (90 s by default, up to 600 s) after each write. In that time it
  sends nothing again and reads a report of an older state as late, not as someone's
  change. A head still not showing the write after it is sent the write again;
- steps fan boost one speed at a time, at most once every 5 minutes. Inside the confirm
  wait of a heat or cool write that sent no fan (a new setpoint, say), the fan is still
  decided: a step that comes due goes out on its own once the write interval allows, and
  a speed you pick on the head is held from then on. After a write that sent a fan, a
  speed you pick is noticed when that write's wait ends. The one accepted exception: **if
  you pick the same speed MXZ just wrote, or the one before it, MXZ can't tell, and fan
  boost's next step writes over it.** The head shows a speed MXZ expects either way. To keep
  that speed, turn the room's **Fan auto** off, which holds whatever speed is showing;
- holds a cloud head for one confirm wait after a restart or reload, so a write just
  before it isn't sent twice and a late report isn't taken for someone's change. For that
  wait an own-remote room whose cloud head is under its own remote has no vote;
- stops writing a head that has been unavailable for 15 minutes, or available but
  silent (no report at all) for 35 minutes, and stops counting its room's heat or cool
  call (a room with its Safety priority sensor on still calls from its room sensor). A
  repair issue says so until the head reports again. Silence gets longer because Home
  Assistant's own MELCloud integration reports a quiet head only every 15 minutes.

The three settings are in the room page's **Cloud or generic head (beta)** section.

**Half-degree targets on a cloud head.** In a °F system, a cloud head that reports a 0.5 °C
step and that Home Assistant shows to 0.5 °F gets 0.5 °F targets, as a CN105 does, and each
target lands on a setpoint the head holds: a target of 63 becomes 62.5. The setpoint it is
driven at while the room runs moves with it, one 0.5 °C step: 18.0 °C instead of 18.5 °C at
the default 2 °F offset, sent once. A cloud head shown to whole °F (Home Assistant's default
in a °F system) keeps whole-°F targets. See
[Room target steps follow the head](MIGRATION.md#room-target-steps-follow-the-head-unreleased).

| Feature | On a cloud head |
| --- | --- |
| Shared heat/cool mode, room order, 10-minute switch wait, idle parking (fan only, off, dry the coil (fan only), then off), away (eco), standby hold, safety priority, freeze floor and overheat ceiling (from the room sensor), weather lockouts, restart memory, room thermostats, plan sensor | Works |
| Fan boost | Slower: one speed every 5 minutes, through the speeds the head lists. Named (quiet, low, medium, middle, high, in any case) and numbered speeds are used; a head whose speeds have other names keeps its own fan. See [Fan speeds each head gets](#fan-speeds-each-head-gets). |
| Own-remote rooms | Vote by mode only. |
| Timing | Minutes, not seconds. |
| Comfort accuracy | The head's own sensor plus the drive offset. |
| A freeze floor over a person's own run (own-remote room) | MXZ runs it, then turns the head off; it doesn't give the person's run back. |
| Room sensor fed to the head (`remote_temperature`), vanes and the vane kick, dual setpoint, vote only while running, airflow (stage) sensor | Off in this beta. MXZ itself sends `remote_temperature` to no head: on CN105 heads it's set up in the firmware. |

On `sensor.*_plan`, a cloud room's row shows `head_type: cloud`, `cloud_status`
(`pending`, `confirmed`, `unconfirmed`, or `not_controllable`), `cloud_pending_until`,
`cloud_confirmed_at` (when MXZ last saw the head holding everything it sent), and the
room's three settings. A row with no `head_type` is a local head.

**Beta caveats.** Tested on invented heads that behave like comfort_HA and MELCloud, not
yet on real cloud heads. Don't run MXZ and an automation such as the cloud-head blueprint
on the same heads. If you try it, please
[report how it went](https://github.com/dkpnw/ha-mxz-coordinator/issues/new?template=cloud_beta_report.yml),
good or bad. The idea and the setpoint drive offset come from
[@mikepell007](https://github.com/mikepell007)'s
[mxz_coordinator_blueprint](https://github.com/mikepell007/mxz_coordinator_blueprint)
(MIT), and the first report from **mw1029** on the
[Home Assistant forum](https://community.home-assistant.io/t/1018382).

## Generic heads (beta)

A generic head is any Home Assistant `climate` entity that offers both `heat` and `cool`
and isn't a Mitsubishi head: another brand's mini-split, a unit bridged in over HomeKit,
a window AC that heats. MXZ drives only the heads you set it up with; it keeps no list of
devices it refuses by brand.

**Choosing it.** Off by default, and never suggested.

- In setup, turn on **Generic heads (beta)** on the first page. Every head picked there
  is generic, and setup skips the cloud head-type step. With it on, one head alone is an
  entry; without it, one head is refused, as before.
- On a room page, **Head type** offers **Generic (beta)** beside Local and Cloud (beta).
  In an entry with one head, the head must stay generic: Local or Cloud (beta) is refused
  there with a note to add heads with Reconfigure first.
- Setup's cloud step, for a `melcloud`, `kumo_cloud` or `kumo` head, offers Generic
  (beta) too, but fills in Cloud (beta).
- Reconfigure keeps each room's stored type. It keeps a one-head entry only when that head
  is already stored as generic; it doesn't ask about a head it adds.
- An ESPHome head can't be generic: setup refuses it, its room page doesn't show Head type
  and refuses a raw save that sets it, and a generic type stored for one is driven as local.

**One outdoor unit or many.** An MXZ entry is one outdoor unit: its heads share one mode,
chosen by room order and votes. A generic head usually has its own compressor, so the
default is one head per entry, and that room's mode then follows only its own demand.
Several generic heads that really share one outdoor unit can be one entry; they get the
same shared mode and votes as Mitsubishi heads.

**What a generic head must offer.** `heat` and `cool`, and `off` or `fan_only` for idle.
Setup refuses a head without heat and cool (`head_missing_heat_cool`) or without an idle
mode (`head_missing_idle_modes`). While a head lacks them, Configure opens on the same
refusal, and a room page saved then is refused with it. A cool-only window AC is refused. It also needs a target
temperature, and its room needs a room sensor.

**How MXZ drives it.** Exactly as a [cloud head](#cloud-heads-beta): the mode
on its own call, then one setpoint past the target by the **Setpoint drive offset**,
rounded to the head's step and kept inside its limits; at most one write per **Write
interval**; and a **Confirm wait** after each write, in which nothing is sent again and a
report of an older state is read as late, not as someone's change. A write the head's
integration refuses has nothing to wait for: it is sent again once the write interval allows,
even if nothing else happens, and the row reads `unconfirmed`, not `pending`. A generic head's write
interval and confirm wait default to 30 seconds (a cloud head's are 60 and 90), and both
can be set in the room page's **Cloud or generic head (beta)** section. A value left at
the default stores nothing, so it follows the head type. Switching a room to generic with
the timings the page showed left untouched (a cloud room's 60 and 90, say) stores nothing
either, so the room takes the generic 30 and 30.

**When it is out of MXZ's control.** Only when it has been unavailable for 15 minutes.
Then MXZ writes it nothing, its room's heat or cool call stops counting (unless its Safety
priority sensor is on), and a repair issue, **Generic head … is not responding**, stands
until it is available again. Silence alone never counts: a head that reports only when
something changes can stay quiet for hours while idle, and stays controlled. (A cloud head
is also out after 35 minutes with no report at all.) A head that is unavailable for less
time is sent nothing while it is, as a cloud head is.

**Without optional features.** MXZ does less and never fails:

- **No current temperature:** no change. MXZ never reads a head's own temperature; the
  room sensor decides.
- **No fan modes, or no `auto` among them:** no fan boost, and no fan write at all. Fan
  boost uses the named (quiet, low, medium, middle, high, in any case) and numbered speeds
  the head lists, one speed every 5 minutes; a head whose speeds have other names keeps its
  own fan. See [Fan speeds each head gets](#fan-speeds-each-head-gets).
- **No target temperature step:** the setpoint is rounded to 1 °F or 0.5 °C.
- **No `hvac_action`:** an own-remote room votes by mode. Vote only while running is off
  for generic heads, as for cloud heads.
- **No `dry`:** Allow Dry mode isn't offered.
- **Swing, vanes and the airflow sensor:** not used. A generic room gets no vanes, no
  vane kick, no airflow sensor and no dual setpoint; the room page refuses them
  (`generic_unsupported_options`).

**What carries over.** The freeze floor and overheat ceiling, from the room sensor, as on
any head; on an own-remote room the run ends with the head off, as on a cloud head. The
sensor freshness rules: a stale room sensor parks the head. A fan speed someone picks on
the head is held, and the hold survives a restart. After a restart or reload, MXZ holds
the head for one confirm wait, so a write just before it isn't sent twice.

**On the plan.** `sensor.*_plan` shows a generic room's row with `head_type: generic`,
`cloud_status`, `cloud_pending_until`, `cloud_confirmed_at`, and its three settings.

**Beta caveats.** Tested only on invented heads: a feature-poor one (heat, cool and off;
no fan, step, current temperature or `hvac_action`) and a feature-rich one. No real
non-Mitsubishi unit has been tried yet. A head put in `heat_cool`, `auto` or `dry`
(without Allow Dry mode) is put back on MXZ's mode, unless its room is run from its own
remote, as on every head.

### Tested by users

Generic heads stay in beta. This list holds only reports anyone can read in a public
GitHub issue or discussion, each with a link.

None verified yet.

Tried one, good or bad? Please
[send a generic head report](https://github.com/dkpnw/ha-mxz-coordinator/issues/new?template=generic-head-report.yml).

## Door/window pause

Optional, off by default, set separately for each room. The idea, and the 60-second open
and 120-second close delays, are [@mikepell007](https://github.com/mikepell007)'s, from
their MIT [mxz_coordinator_blueprint](https://github.com/mikepell007/mxz_coordinator_blueprint);
MXZ's pause is its own code.

Set it in Configure → Rooms → (room) → **Door/window pause**:

| Setting | Default | What it does |
| --- | --- | --- |
| Door/window sensor | none | One `binary_sensor`, or one group of them (a binary sensor group helper). `on` means open. Clear it to remove the feature from the room. |
| Pause this room while it is open | off | Off keeps the sensor configured and pauses nothing. |
| Open delay | 60 seconds (0–1800) | How long the sensor must read open before the room pauses. |
| Close delay | 120 seconds (0–3600) | How long it must read closed before the room resumes. |
| Notify on pause and resume | off | Phone notices, at most one pause/resume pair per room every 10 minutes. |
| Notify service for this room | blank | Blank uses the integration's notify service (the one set in setup). |

### What it does

- **Open for the open delay: the room pauses.** Its head goes straight to off. There is
  no coil-drying fan run first, even with **Dry the coil (fan only), then off**; the head
  handles its own shutdown after cooling. MXZ then sends that head nothing more while it
  is off: no mode, setpoint, fan or vane write.
- **A paused room has no vote.** It makes no demand and no run, so it can neither keep nor
  turn the shared heat/cool mode, and it doesn't hold Resting mode off. A room that opens
  briefly (shorter than the open delay) votes as usual the whole time. If every room is
  paused, Resting mode decides, as when nothing calls.
- **The mode-change wait is untouched.** A pause or a resume is not a mode change: it
  never starts, restarts or shortens **Minimum time between mode switches**. A paused
  room dropping out can let the shared mode change, and that change waits out the hold
  like any other.
- **Closed for the close delay: the room resumes.** It votes again from scratch. Its head
  goes back to what MXZ would run now, in the shared mode as it is now (heat, if heat took
  the mode while the room was paused), or to its idle setting if the room is satisfied.
  If the resume would flip the shared mode inside the hold, the room waits as any room
  does. Opening again while the close delay runs pauses it again, and the close delay
  starts over.
- **Fan and vanes are kept.** MXZ writes no fan while the room is paused, so a fan speed
  you held stays held, and a speed you pick on the off head is held from then on. A vane
  you pick on the room thermostat while paused is not sent (sending it would wake the head
  with the window open); it goes out when the room resumes. A vane the head moved on its
  own while paused is put back as it was. A head in Dry when the pause began (in a room
  with [Allow Dry mode](#allow-dry-mode) on) is put back in Dry.
- **The room's own mode never changes.** The room thermostat stays Heat/Cool (or Dry) and
  its enable switch stays on; only `hvac_action` reads `off`. If you turn the room off
  during a pause, it stays off after the window closes. Changing the room's mode is not
  an override.

### Running the room anyway

- **Window override switch.** Each room with the pause on gets
  `switch.*_<room>_window_override`. Turn it on while the window is open and the room
  resumes at once, by the ordinary resume. It turns itself off when the window reads
  closed, so the next opening pauses as usual. Turned on while the window already reads
  closed, it turns straight back off: there is nothing to override. Turn it off while the
  window is still open and the room pauses again.
- **A change on the head.** Turning the paused head on, or changing its mode, with its
  remote, its app or the head entity in Home Assistant, takes the room over the same way:
  the room is coordinated normally (MXZ doesn't turn the head back off) until the window
  closes, and the window override switch reads on meanwhile. A fan or vane change alone
  is not a takeover.

### What it shows

The room thermostat, the room's row in `sensor.*_plan` and the per-room diagnostic
`binary_sensor.*_<room>_paused_open` (on while paused) carry `opening_state` (`closed`,
`opening`, `paused`, `closing` or `overridden`: the door/window's own state),
`paused_reason` (`door/window open` while the pause holds the room, so not for a disabled
room; `window open, manual override` while overridden), `window_override`,
`paused_since`, and `resumes_at` (while the close delay runs; an open window has no resume
time yet). The plan lists paused rooms in `paused_rooms`. A room without the pause shows
none of these, and an entry with no room using it has no `paused_rooms`.

### Restarts and sensors

- The pause is stored at once on every change, so a reload or restart keeps a paused room
  paused (its head is not sent off again if it is already off) and keeps an override.
- A restart or reload only lengthens a delay, never shortens it: an open delay or a close
  delay that was running starts again from the restart.
- A sensor that is `unavailable`, `unknown` or missing never starts a pause. It doesn't end
  one either: a paused room stays paused until the sensor reads closed. If a dead sensor
  leaves a room paused, use the window override switch, or turn the pause off on the room
  page.

### What it does not do

- It pauses only an enabled room. A disabled room's head is already off, and its
  [freeze floor or overheat ceiling](#freeze-floor-and-overheat-ceiling) still acts with
  the window open: that is a safety run, never paused.
- The notice rate limit is kept in memory, so a restart starts it afresh.
- Cloud and generic heads (beta) are sent the same off through their own write path, so
  it can take a while to show; `command_status` says whether the head's integration
  returned. The automated tests cover local heads only.
- The fan is kept by not touching it. A head that resets its own fan when it powers back
  on is not corrected; this has not been tested on hardware.

## Freeze floor and overheat ceiling

Each room can have a **Freeze floor** and an **Overheat ceiling**: two optional numbers in
Configure → Rooms → (room) → **Freeze floor and overheat ceiling**, in your Home Assistant
temperature unit (floor 35–65 °F / 2–18 °C, ceiling 75–100 °F / 24–38 °C).

- **New rooms start with a 45 °F (7 °C) freeze floor** and no ceiling (3.16.0). It is
  written into the room when setup or Reconfigure creates it, in the unit Home Assistant
  uses then, and is an ordinary value: shown on the room page, editable, and cleared by
  emptying the field.
- **A room from before 3.16.0 is unchanged.** Its fields stay empty until you fill one
  in, and an empty field stores nothing. Saving a room page, or any other page, for
  anything else never sets one, and a floor you cleared stays cleared.

### What it does

- **It acts only while the room is disabled**, held off, or run from its own remote. An
  enabled room below its floor just calls heat as an ordinary room; the floor does not
  lift it.
- **Below the floor MXZ heats the room; above the ceiling it cools it.** This can turn on
  a head you hold off. It runs the head until the room sensor reaches the clear line,
  3 °F (1.5 °C) back inside (a 50 °F floor clears at 53 °F), then turns the head off. It
  trips again only past the floor or ceiling again.
- **The setpoint is the clear line**, clamped to your setpoint range and the head's own
  limits: with the default 59 °F lowest setpoint, a 50 °F floor commands 59 °F. Never the
  away band. Over a person's own heat it keeps their setpoint if it is warmer (below). MXZ
  ends the run on the room sensor; if the head reads warmer than the room, its own
  thermostat can stop before the room reaches the clear line, and the no-progress limit
  below then ends the run.
- **Where it ranks.** Freeze first. A tripped freeze floor's heat beats every other want
  in any room order, including a [Safety priority](#safety-priority) room that wants
  cool, earlier in the order or not. A tripped overheat ceiling's cool beats every
  ordinary want; against a Safety priority room that wants heat, the earlier room in
  priority order wins. Two trips of the same kind want the same mode, so both run. The
  mode-change wait still applies; while the room waits for its mode its head is held
  `off` (never `fan_only`), and a flip a floor causes starts the wait like any other.
- **It never writes the fan.** A floor run sends only the mode and the setpoint, so a fan
  speed someone picked on that head stays.
- **It hands back with the head off.** A held-off room goes back to being held off. A room
  run from its own remote is parked off and then left alone again, as when you first
  disable it; MXZ's own heat or cool never counts as that room's vote.
- **Standby hold and Coordinator.** It still runs under an `eco` standby hold, the default
  for a load-shed, so a held-off or own-remote head can start during one. It never runs
  under an `off` or `fan_only` hold. With Coordinator off it sends nothing; a head it was
  running keeps its last command.

### When someone was already running the head

- **Unless someone was already running it that way.** If a person was running a room run
  from its own remote in the floor's direction when it tripped (heat for a freeze floor,
  cool for an overheat ceiling), MXZ runs the head at the higher of each of their
  setpoints and the clear line's (for a ceiling, the lower), so a person heating at 70 °F
  keeps 70 °F and one heating at 55 °F gets the clear line's 59 °F. It gives the head back
  in their mode, at their latest setpoint (a setpoint they change during the run counts,
  below), when the run ends: the room clears, its sensor or head is lost, or the run
  stalls. The room is theirs again at once. Their latest setpoint survives a Home
  Assistant restart during the run. If they change the head's mode during the run, MXZ
  stands down (below) and forgets their earlier setting. A run MXZ started from `off` or
  from another mode runs at the clear line and still hands back with the head off.
- **If the head refuses the hand-back**, MXZ tries once more at the next update, but only
  while the room is still theirs and the head still shows MXZ's command; a change anyone
  made to the head since cancels it. That one retry is dropped, with no notice, if the
  next update cannot reach the room: Coordinator off, a standby hold, a vane kick on that
  head, the plan not ready, the head unavailable, or a command to that head still in
  flight. Refused again, MXZ leaves the head as it is and sends a notice saying it could
  not be handed back. That notice counts toward the limit of one notice per room per hour
  (below): if it is held back, it goes out after the hour only while the room is still
  released and the head still shows MXZ's command, and is dropped otherwise. A hand-back
  that could not be sent at all is not sent later: with Coordinator off the head keeps
  what it last had. A hand-back that lands during an `eco` standby hold is dropped, the
  head is turned off, and the person's heat does not come back when the hold ends. An
  `off` or `fan_only` hold parks the head as it parks every head. A known limitation: if
  the floor trips again before a refused hand-back lands, what MXZ remembers and hands
  back at the next clear is what the head shows then, MXZ's setpoint in the person's
  mode, not the setpoint they had.
- **A person at the head.** On a held-off room, MXZ puts its heat or cool back at the next
  room-sensor report or the 15-minute check. On a room run from its own remote, changing
  the head's mode during a run hands it to that person at once: MXZ stands down until the
  room reaches the clear line or 4 hours pass, then the floor is armed again, so someone
  who keeps turning the head off in a freezing room is overridden again every 4 hours.
  Changing only the setpoint is not handing it over. On a room whose person was already
  running it that way when it tripped (above), the new setpoint becomes their setting:
  MXZ runs the head at the higher of it and the clear line's, as at the trip, and gives it
  back when the run ends. A person heating at 70 °F who turns the head up to 74 °F during
  the run keeps 74 °F, and gets 74 °F back at the end; one who turns it down to 55 °F gets
  the clear line's 59 °F at the next update, and 55 °F back at the end. For a ceiling it
  is the mirror: a lower cool setpoint stays, a higher one is held at the clear line's and
  given back at the end. On a held-off room, or a run MXZ started from `off` or another
  mode, MXZ writes the run's setpoint (the clear line's) back at the next update, until
  the run ends.

**How MXZ tells a person's change from its own.** While a command of its own to the head
is in flight, nothing the head shows counts. After it, three readings do not count: the
head showing MXZ's last command, the head showing the run's clear line at any time in the
run (MXZ may have sent it at any point, so a late report of it is MXZ's own even after the
person changed the setpoint since), and a late report of what the head showed just before
MXZ's last command. The command and the clear line are read as the head holds them: on
its own setpoint steps, within its own setpoint range, and on a single-setpoint head as
its one setpoint. After a Home Assistant restart nothing the head shows counts until
MXZ's first update of the restored run. What that means for a person:

- A setpoint changed while MXZ's command to the head is in flight counts only if the head
  still shows it once that command is done. If MXZ's command lands after it, the change
  is lost and the person has to set it again.
- A setpoint changed at the head while Home Assistant is down is not followed: after the
  restart, MXZ writes the floor run's setting back over it at its first update. Setting
  that same value again by hand is not recognised either (MXZ writes its setting back
  again) for the rest of the run, until MXZ's command to the head changes. Another value
  they set is followed as usual and changes MXZ's command, so after that the first value
  counts again too.
- A person who sets exactly the run's clear line cannot be told from MXZ's own write of
  it, so it does not become their setting: their previous setting is what they get back
  at the end. If that one is warmer (for a ceiling, cooler), MXZ puts it back on the head
  at the next update.
- A setpoint set to exactly what the head showed just before MXZ last changed it is not
  taken either; in practice that is almost always the person's recorded setting already.
- A known limitation: when a person's setting is above the clear line at one edge and
  below it at the other, MXZ's command mixes the two (59/64 °F for their 58/64 °F). That
  command is neither the clear line nor, once they change the setpoint again, MXZ's last
  command, so a late report of it after their change is taken as their setting, and is
  what they get back at the end.

### Notices and restarts

- **Notices.** MXZ notifies when a floor trips, when it cannot protect the room (`blind`,
  below), when a head rejects a floor command, and when a head refuses to be handed back
  twice, through the service you set as **Notify on drift**. With no notification service
  set, or one Home Assistant does not have (a removed phone app, a typo), each notice
  appears in Home Assistant's own notifications instead, one per room and kind (trip,
  blind, stalled, rejected, handback), so a repeat replaces the last one rather than
  piling up. Nothing is sent when the room clears. Every notice is also written to the
  Home Assistant log as a warning.
- **At most one notice per room per hour**, whatever its kind, so a flapping sensor or
  head cannot flood you. A notice held back is still logged as a warning that says it was
  rate-limited. A held-back notice goes out at the first update after the hour if it is
  still true then: a blind, stalled, or rejected room still in that state, a trip whose
  run is still going (a run that clears, ends, or stalls first never sends it), a refused
  hand-back whose room is still released and whose head still shows MXZ's command. The
  plan always shows the current state.
- **Restarts.** A run in progress, with its progress record, survives a Home Assistant
  restart. Time Home Assistant is down does not count toward the 2-hour limit. Which
  notices were sent and the hourly limit are kept only in memory, so after a restart a
  room that is still stalled or blind notifies once more; that is intended. Held-back
  notices and a hand-back's one retry are also kept only in memory. Losing them at a
  restart is a known limitation, accepted in 3.7.0 and still present; a fix is planned.
  After a restart a held-back notice, a held-back trip notice included, or a pending
  hand-back retry is lost. A run restored after a restart is not a new trip, so a trip
  notice held back before the restart is never sent, although the plan sensor shows the
  run throughout.

### When it does not act (fail safe)

- **No usable reading, no action.** A room sensor that is unavailable, unknown, missing,
  not a number, or stale under its
  [freshness contract](CONFIGURATION.md#choose-a-sensor-freshness-contract) never trips
  the floor, and a run whose sensor is lost ends at once. The room shows `blind`. A sensor
  that flaps in and out ends and restarts the run each time. For a stale sensor the
  notice names the window that ran out (6 h on a new room) and the two fixes: clear the
  room's Maximum age, or use a sensor that reports periodically. A sensor that reports
  only when its reading changes goes quiet in a room that holds steady.
- **Head unavailable.** A tripped room whose head is unavailable casts no want, so it
  cannot hold the other rooms' direction for a head that cannot run. It shows `blind`.
- **No-progress limit.** A sensor can be stuck at a valid number, and a room whose sensor
  has no freshness contract is never stale. So a run that has actually driven the head for
  **2 hours without 1 °F (0.5 °C) of new best reading** ends as `blind` (stalled), with a
  notice. Waiting for the mode, losing to a higher-ranked want, a standby hold, and
  Coordinator off do not count. It is armed again only when the room reaches the clear
  line or a new low (a new high for a ceiling): one full step past its worst reading in
  the last hour of driving before the stall, so a room that heated from 40 °F to 44 °F
  and then stalled is armed again at 43 °F. A dip earlier than that hour does not count:
  a room that heated to 44 °F, dipped to 41 °F when a door opened, recovered to 43.5 °F
  and stalled there more than an hour of driving later is armed again at 42.5 °F; had the
  dip been within that hour, at 40 °F. That hour counts only the run's own driving time,
  the same time the 2-hour limit counts, not time on the clock: waits do not move it, so
  a dip read during a long wait still counts until an hour of driving has passed since. A
  sensor flickering between two adjacent values does neither while its lower value comes
  back within each hour of driving. A reading held steady for over an hour of driving and
  then one step lower does count as a new low: a stalled room that read 45 °F, and nothing
  lower, through its last hour of driving is armed again when it reads 44 °F. A real but
  slow room cycles: 2 hours on, stalled until it falls another degree, on again, with a
  notice each time. A stuck sensor stays `blind` after one notice (one more after each
  Home Assistant restart).

### What it does not do

- **It only ever touches the room's own Mitsubishi head**, the one configured for that
  room. It never controls any other climate entity, and it does not change the room's
  target, enable switch, or fan.
- It is not a substitute for freeze protection that works without Home Assistant. If Home
  Assistant, the room sensor, the head, or the outdoor unit is down, nothing here can act.
  Whether the outdoor unit can cool at a low outdoor temperature is not known here; if it
  cannot make progress, the 2-hour limit ends the run.
- There is no automation recipe for it, and nothing about it applies to enabled rooms.

### What the plan shows

On `sensor.*_plan` each room in `zones` shows `floor_low`, `floor_high`, `floor_want` (the
direction its floor asks of the outdoor unit, or null), `floor_state`, and
`floor_reason`:

| `floor_state` | Meaning |
| --- | --- |
| `none` | No floor or ceiling set. |
| `enabled` | One is set, but the room is enabled, so it does not act. |
| `armed` | Watching; not tripped. |
| `heat` / `cool` | Tripped, and MXZ is running the head that way now. |
| `held` | Tripped and asking for its mode, but not running: the mode-change wait, a higher-ranked want, a standby hold, Coordinator off, or the head rejecting MXZ's command. `floor_reason` says which. A rejected command still counts toward the 2-hour no-progress limit, so a head that never accepts one stalls the run and releases the other rooms' direction. |
| `blind` | Cannot protect the room: no usable reading, head unavailable, or stalled by the 2-hour limit. `floor_reason` says which. |
| `yielded` | A room run from its own remote that a person changed during a run; `floor_reason` says when the floor re-arms. |

The top-level `mode_by_floor` is true while a tripped floor's direction is the shared
mode, and `mode_by_safety` is true then too. `standoff` counts a floor's want. A room run
from its own remote reads `floor` in `hands_off` during a run. The room tile stays `off`
(the room is still disabled); while a floor is tripped its action follows the head, as it
does for a room run from its own remote.

## Who drives the fan

Fan boost starts enabled. The further a room is from target, the faster the fan runs, up
to **Fan boost top speed** (default `high`), and it steps back down as the room closes
in. It runs each head on that head's own speeds; see
[Fan speeds each head gets](#fan-speeds-each-head-gets). To take over:

| You do | What happens |
| --- | --- |
| Pick a speed on the room's thermostat, or call `climate.set_fan_mode` on it from an automation | It is held until Auto, including the speed the fan is already running and one it ran before. If the head refuses the speed, the call fails with the head's error and MXZ still writes the fan no other speed. |
| Pick a speed at the head's own remote | It becomes a hold when MXZ can tell it from its own writes: a speed MXZ did not just set. To hold the speed the head already shows, turn **Fan auto** OFF. |
| Turn **Fan auto** OFF | Requests a hold at the current speed. At `auto` that action is a no-op. |
| Turn **Fan auto** ON, pick Auto on the room's thermostat, or set the head's fan to `auto` | Releases the hold. |
| Change targets or room drift | Nothing: they do not release the hold. The hold has no timeout. |

A speed asked for on the thermostat is held before the head shows it, and setting the head's
fan to `auto` at its remote releases that hold too, also on a head that refused the speed or
never shows it. One case is left where it does not: MXZ set that head's fan to `auto` itself
before you asked, or the head was showing `auto` when you asked, and MXZ has not yet seen the
head move past that `auto` to the speed you asked for. That happens when the head refuses the
speed or never shows it, and it can happen when the head is slow to show what it was sent or
when speeds and Auto are asked for one after another faster than the head reports them. An
`auto` MXZ sent counts until MXZ sees the head change to it or to something MXZ sent after
it, whatever was set at the remote or on the **Fan auto** switch in between. One sent while
the head already showed `auto` counts until the head shows something MXZ sent later. MXZ
then cannot tell an `auto` set at the remote from the earlier one, and the hold stays. Turn
**Fan auto** on or pick Auto on the room's thermostat.

A restart of Home Assistant changes none of this. While a head has yet to show a fan speed
or an `auto` MXZ sent it, MXZ saves what it sent and the speed it last saw the head at, so a
speed you ask for after the restart is not released by the head's late report of that `auto`.
The first start after an upgrade from a version that did not save this has nothing to read.
MXZ then keeps a place for an unknown write from before the upgrade until the head shows a
fan write sent since that start, so a late `auto` from before the upgrade does not end a
speed you ask for on the thermostat. While that place is open, `auto` set at the head's
remote does not release a speed the head has yet to show: turn **Fan auto** on or pick Auto
on the room's thermostat.

A head can be more than one write behind, and the earlier version did not save how far. So
until MXZ has sent that head 22 fan writes since that first start (more than MXZ remembers
for any head; restarts in between do not start the count again), `auto` set at the head's
remote while a speed you asked for on the thermostat is still on its way is read as the
earlier version read it. The fan is handed back, and the head's next report of a speed MXZ
did not send after that `auto` is held, the speed you asked for included, even when you set
the `auto`. Turn **Fan auto** on to hand it back. Once the 22 writes are sent, `auto` at the
remote is read as on any other start. A head held at its remote gets no fan writes, so this
lasts until MXZ drives its fan again.

A head [left on at target](#leave-the-head-on-at-target-beta) gets its fan handed back to
`auto` when its run ends, unless you hold a speed; a speed you pick while it is left on is held
the same way.

### Fan speeds each head gets

Fan boost writes only speeds a head lists in Home Assistant, spelled as the head spells them
(`High` stays `High`). It knows the order of two kinds:

- the named Mitsubishi speeds, `quiet < low < medium < middle < high` (`middle` is faster
  than `medium`), in any case;
- numbered speeds, `1 < 2 < 3` and so on.

A head that lists both is run on its named speeds. Boost never writes a speed with any other
name (`powerful`, `turbo`). You can still pick one, and it is held like any pick. The head's
own auto is the speed named `auto`, in any case.

Each speed keeps the band it has on a full head. Boost steps up into `low`, `medium`,
`middle` and `high` at 1, 2, 3 and 4 °F off target (0.5, 1, 1.5 and 2 °C), and back down
below 0.5, 1.5, 2.5 and 3.5 °F (0.25, 0.75, 1.25 and 1.75 °C). A head that lacks a speed runs
the one below it through that band: a ceiling cassette that lists `low`, `medium` and `high`
runs `low` until the room is 2 °F off and `medium` until 4 °F. Numbered speeds spread evenly
over the same scale, so `1` to `5` get the five standard bands and `1` to `3` sit where
`quiet`, `medium` and `high` do. With more than five, a speed that sits between `1` and `low`'s
place gets a share of `low`'s band edges by how far along it is (on `1` to `9`, `2` steps up
at 0.5 °F and back down below 0.25 °F), so boost always comes back down to `1`. **Fan boost top speed** is a place on that scale: on `1` to
`5`, `medium` is `3`.

A head with an `auto` but no speed boost knows the order of gets no boost, and its room's
`control_reasons` says so.

**A room's own limits.** On a room's page (Configure → Rooms), **Fan boost limits** sets the
slowest and fastest of its head's speeds that boost runs, for example to keep a big room off
`quiet` and `low`. Blank keeps the head's whole range, up to **Fan boost top speed**. A room's
fastest speed replaces the top speed for that room, and a slowest speed above the top speed
wins. The limits apply to boost only: a speed you pick is held wherever it is, and the room
thermostat still lists every speed. If the head stops listing a stored limit, MXZ doesn't apply
it and names it in the room's `control_reasons`.

**A boost when a run starts.** MXZ has no timed startup boost. An automation can give one: it
sets the head's fan when the head starts heating or cooling, then turns the room's Fan auto
back on a few minutes later. Until then the speed it set is held like any pick. (If boost had
just written that same speed itself, MXZ reads it as its own and carries on boosting.)

```yaml
alias: Living room fan on high for the first 10 minutes of a run
triggers:
  - trigger: state
    entity_id: climate.living_room_head  # the room's head
    to:
      - heat
      - cool
actions:
  - action: climate.set_fan_mode
    target:
      entity_id: climate.living_room_head
    data:
      fan_mode: high  # one of the speeds the head lists
  - delay: "00:10:00"
  - action: switch.turn_on
    target:
      entity_id: switch.mxz_coordinator_living_room_fan_auto  # the room's Fan auto switch
```

**What the controls show**

- The room thermostat exposes the head's exact settable fan names. Without advertised fan
  control it offers no fan control.
- The separate Fan auto switch stays registered but is unavailable without exact `auto`
  support, or after a coordinator update failure.
- An optional airflow `stage` sensor maps the firmware's reported blower stage to a
  displayed speed while automatic. It is display information, not physical verification
  of a sent command. Without that sensor the tile uses the reported fan token.
- The thermostat's fan feature follows the head's reported capabilities. HomeKit/Google
  bridge behavior when those capabilities arrive after accessory creation is untested;
  entity tests do not prove the fan control appears in the bridge without a reload.

**Vanes.** If your heads expose vertical and horizontal vane `select` entities, they
appear as swing modes on the room thermostat. A vane change on a head that is off briefly
runs it in `fan_only` so the louvre can move (a "vane kick"), then parks it again.
If you turn the head on before the vane change goes through, MXZ adjusts the vane
without changing the running mode.

<details>
<summary>Fan edge cases: missing reports, queued picks, and restore</summary>

**Missing reports and queued picks**

- If support exists but current speed is missing, intent is retained and fan writes wait
  for a usable report. An explicit ON can remain pending; OFF cancels that handback.
- Manual fan picks on the room thermostat queue behind the current service call to that
  same head; a hung handler can delay the pick. Other heads can progress concurrently.

**Restore after a restart**

- A stored hold restores as held. Stored automatic ownership recognizes supported
  coordinator residue, including the issue 25 idle/delayed-report case.
- Clean switch states and unavailable-state extra restore data are distinct restore
  channels. Neither is a command journal or an arbitrary-crash guarantee.
- Missing, invalid, or stale restore records use conservative reported-speed fallback.
  With no reported speed, fallback still sends no fan write.
- A fresh install or newly added room has no saved fan record, so nothing was lost and no
  fan-hold reason is shown.
- A record that exists but cannot be used still explains itself in `control_reasons`: it
  belongs to an older entry, or it is missing or malformed. Use ON when you want automatic
  control back.
- A wall-remote speed change while HA was down may be treated as residue if the room was
  previously automatic.
- Reselecting a speed already reported can be invisible; use Fan auto OFF to express a
  hold.

</details>

## How a satisfied head idles

`fan_only` idle keeps the indoor fan moving. On a real install, idle air
smelled off and the smell stopped while the coil was actively cooling. That pattern does
not diagnose its cause; it is why **When a room reaches target** (Configure → Fan and
idle) offers three parks:

| Setting | Requested idle action |
| --- | --- |
| `Fan only` | circulates in `fan_only`. The default through 3.4.2. |
| `Off` | sends `off`, asking the head to stop. |
| `Dry the coil (fan only), then off` (default) | requests `fan_only` for a dwell after **cooling**, or after the head leaves its own Dry mode in a room with [Allow Dry mode](#allow-dry-mode) on (**Coil drying time**, default 10 min), then `off`. After heating it requests `off` immediately. Until 3.15.0 it read `Off after drying`; the stored value is still `off_after_dry`. This isn't the heads' Dry (dehumidify) mode. |

**Upgrading keeps what you had.** An entry that never chose an idle action was running
`Fan only`; the upgrade stores `Fan only` for it, so it keeps idling that way. A choice
you saved is kept. Only new setups start on `Dry the coil (fan only), then off`. See
[Idle action default](MIGRATION.md#idle-action-default-350).

Facts to know before you switch:

- **What `off` does not prove.** The idle choice commands airflow and power; it is not a
  refrigerant-seal setting. See the
  [service-manual note](HOW-IT-WORKS.md#service-manual-note-a-parked-room-warming-in-heating-season).
- **The room's thermostat tile still reads *Idle*, not *Off*.** The room is enabled and
  coordinated; only the head is parked. Crossing the re-engage band requests conditioning
  through the ordinary debounced delivery path.
- **Fan holds survive.** A head parked off keeps a manual fan hold and comes back holding
  it. On the way into an idle `off` park (outside eco/away and standby holds) the
  coordinator first returns a boost-driven fan to `auto`. A delayed or missing report still needs the restore reconciliation and
  conservative fallback described in [Who drives the fan](#who-drives-the-fan).
- **Vane changes still work.** Changing a louvre on a parked-off head briefly wakes it
  (the usual vane kick), then parks it again.
- **Standoff losers park the same way.** A room waiting for the other mode idles in the
  same configured action as a satisfied room.
- **Eco and standby holds come first.** While eco/away is on, a satisfied room parks off
  at once, with no drying run.
- **One room can keep its head on instead.** See
  [Leave the head on at target (beta)](#leave-the-head-on-at-target-beta).

### Leave the head on at target (beta)

A head that MXZ parks goes dark on its wall controller, which then shows no setpoint. With
**Leave the head on at target (beta)** on for a room, MXZ doesn't park that room's head when
the room reaches its target. The head stays in heat or cool at the room's target, and its own
thermostat starts and stops it from there, so a wall controller stays lit and shows the target.
The room can then sit a little further from its target than MXZ would hold it, because the head
goes by its own temperature reading.

**Where it is.** Configure → Rooms → the room → **When this room reaches target**. It is off
by default. **When a room reaches target** on the Fan and idle page still sets what every other
room's head does, and what this room's head does whenever MXZ parks it.

**Which heads.** The section appears only for an ESPHome head that takes one setpoint (not a
low and high pair) and reports what it is doing (`hvac_action`). Cloud and generic heads, heads
with a low and high setpoint, and local heads on other integrations don't show it and behave as
before. It is stored as `leave_alone: true` only when on; a room page that doesn't show it
leaves what is stored alone, and a raw save that turns it on for any other head is refused. If
the head temporarily disappears or omits its capabilities, MXZ remembers the last setpoint
support and `hvac_action` report it saw during this session. MXZ checks a queued park against
the last mode it saw and the room's current needs, even while the head is offline. Turning a
room back on cancels any pending park from the disable or its freeze or overheat run.

**Before you turn it on.** MXZ still parks the head in the cases listed under "What still parks
it" below, so a wall controller can go dark for a while. Cooling is not measured yet. Two heads
on one wall controller need the same sensor and target, and the option on for both or neither.
Each has its own paragraph below.

**While the head is left on**

- MXZ sends it no mode or setpoint, and hands its fan back to `auto` unless you hold a speed.
- The room counts as a satisfied room: no demand and no vote toward heat or cool.
- The room's thermostat shows the head's own action (heating, cooling or idle) instead of
  *Idle*.
- When the room drifts past its start point, MXZ runs it as usual, with fan boost. When that
  run ends at the target, the head is left on again.
- A new target is sent to the head as one setpoint in its mode.
- A setpoint set at the wall or the head's remote becomes the room's target, as during a run
  ([Accept changes made at the head](#accept-changes-made-at-the-head)). Off at the head
  disables the room. With Accept changes made at the head off, the head is put back on.
- `fan_only` set at the head is kept as your pick until the room next needs heating or
  cooling. MXZ then runs the room, and the head is left on again when the run ends. MXZ keeps
  the pick in memory only, so a restart or reload forgets it (see Restarts and reloads below).

**What still parks it.** MXZ parks the head with **When a room reaches target**, as it would
without the option, when:

- the house switches between heat and cool for another room, Resting mode or a vote,
  and the head still shows the old mode
- the room needs the other mode and waits for it;
- the room sensor goes stale or invalid;
- eco/away, a standby hold, a door/window pause, a freeze floor or overheat ceiling run, or a
  seasonal lockout of the head's mode;
- a head someone puts in Dry in an [Allow Dry mode](#allow-dry-mode) room;
- the room is disabled;
- **Coordinator enable** is turned off and on again. Off leaves the heads as they are; back on
  parks a satisfied room's head, as at a first start;
- the per-head checks below take the head back.

After any park the head stays parked until the room's next run ends. MXZ never turns a parked
head on just to leave it idling.

**A last check before a park goes out.** Every call that would turn a head off or park it in
`fan_only` is checked again as it is sent, against the room as MXZ reads it at that moment. If
the option acts for the head, the head is running heat or cool, and none of the cases above
holds then, MXZ leaves the head on. If the room needs heat again while an idle park
is waiting, MXZ cancels that park for a head already in heat. The same applies to cooling.
MXZ checks the room's own drift even if the house has no reason to switch modes.
An eco or seasonal lockout park also stops if the temperature crosses the limit
that calls for the running mode.
When the house switches modes and the head already runs the new mode that the room needs,
MXZ keeps it running through the switch. At target, a head already left on that shows the
new mode stays on too. With **Accept changes made at the head** on, you can turn a
parked head on in heat while the house is cooling. If the next decision switches the house
to heat and the head still shows heat, the room reads `left_alone` immediately. The same
applies when switching to cool. A head still off stays off. A head you turned on during
eco/away, a standby hold or a door/window pause, or while **Coordinator enable** was off, is
not kept this way: that turn-on isn't adopted when it ends either, so MXZ parks the head at
its next update, whether that comes during it or after it has ended. The same goes for a head
you turned on in a seasonal lockout of its mode, while its room waited for the other mode, or
by leaving Dry.
Picking the mode yourself on the **Shared mode** select counts as the same switch: a head that
already shows the mode you pick stays on, whether MXZ had left it on in the other mode or, with
**Accept changes made at the head** on, you turned it on from a park. A head still showing the
other mode is parked.
If the head reports the new mode just before going offline, MXZ waits for
its first report after reconnecting. It leaves the head on if it still
shows the new mode and the room is still at target.

Turning the head off at the remote disables
the room when **Accept changes made at the head** is on. With that setting on, turning
the head back on at the remote enables the room again. If you switch the setting off
while the room is disabled, the room stays disabled and MXZ parks the head again.
If the room's freeze floor or overheat ceiling then turns the head
on, the head is parked again when the room recovers, as in any disabled room. Each refused park is logged as a warning naming the room, the head,
the action and the reason (once an hour for the same refusal, with a count of the repeats), and
the coordinator's diagnostics keep the count and the last 20 under `never_off`. With everything
working, nothing is refused; a refusal means MXZ's plan was wrong, and is worth reporting.

**Turning a parked head on yourself.** If you turn a parked head on at the wall controller or
its remote, in the mode the house is in (heat or cool), while the room is at its target, MXZ
leaves it on, as if a run had just ended there. After about 5 seconds it takes the head as it
is and sends it no mode. It sends no setpoint either, unless the head's setpoint is not the
room's target: then it sends the target once. A head parked
in `fan_only` can show another setpoint, because MXZ sends no setpoint with that park. Its fan goes back to `auto`, as after a run, unless you pick
a speed as you turn it on: that speed is held. A setpoint you set as you turn it on becomes the
room's target. This needs **Accept changes made at the head** on. MXZ parks the head again
if it still shows the other mode when MXZ decides, or if it shows `fan_only`, `dry` or `auto`.
The usual parks also apply while the room waits for the other mode, during eco/away, a
standby hold or a door/window pause, with a stale or invalid room sensor or **Coordinator
enable** off, or in a seasonal lockout of that mode. MXZ reads all of this as you turn the head
on, and again as the 5 seconds end, not at its last update. So a head you turn on just after
eco/away, a standby hold or a lockout has ended, or after **Coordinator enable** is back on, is
left on, however long MXZ's next update takes, also if the Shared mode select is changed and
changed back before that update. A head you turn on in a seasonal lockout of its mode, or while the room waits for the
other mode, is parked at that update, also when the lockout or the wait has ended by then;
turned off and on again after it has ended, the head is left on. A head you turn on while the
room sensor is stale or invalid is parked by an update that still finds no reading, and left
on if the reading is back first. A head that isn't eligible or that
the per-head checks stopped also parks. In a disabled room the turn-on enables the room,
as it does without the option, and the enabled room then reads its head. If the head is in the shared mode and the room is at target,
MXZ leaves it on (#198). This also applies when you turn the head back on while the earlier
off command is still waiting to go out. Changing the room's target, or turning
its enable on, in Home Assistant within those 5 seconds doesn't undo the turn-on; turning the room
off does. If you turn the head off at the remote and then turn the room off in Home Assistant
within those 5 seconds, the room stays off as you set it; turning the head on at the remote later
still enables the room and leaves the head on. Turning the head on doesn't count as a mode change for the per-head checks, but
an overrun after it does.

**Coil drying.** MXZ runs no coil-drying step while a head idles in cool: the head is on with
its vanes open. Whenever MXZ parks a head that shows cool in a room where the option acts, it
owes the full **Coil drying time** from that park under `Dry the coil (fan only), then off`,
however long the head was left on. That covers a flip, a sensor fault, a seasonal lockout, a
per-head check and **Coordinator enable** turned off and on, also when the head gets the park
later than the change (held for a setpoint pressed at the head, or unavailable at the time).
Turning the option off gets the full time from the reload (Restarts and reloads below). A
disabled room, eco/away and a door/window pause turn the head off at once with no drying run,
and a standby hold parks it at its standby action, as for any room. A head the per-head checks
stopped dries the full time once, at the stop. After that, and on a head that isn't eligible,
the option does nothing: the head dries for what is left of the Coil drying time since MXZ last
sent it cool, as without the option.

**Cooling is not measured yet.** Nobody has reported how a head behaves while it idles in cool
at its own thermostat: whether its fan keeps running, what it reports as its action, and how
far past the target it lets the room go. Watch the room in its first cooling season. The
option stays beta at least until a cooling season is reported.

**Restarts and reloads.** A head found in the shared mode with its room at target is left on
and sent nothing. A head found heating or cooling resumes the room's run. A head found off
stays parked. A head found in `fan_only` is parked as any head MXZ finds in `fan_only` at a
start, also when the `fan_only` was your pick at a head left on: under `Dry the coil (fan
only), then off` it runs for the full Coil drying time from the start and then turns off. The
room stays on, and the head is left on again when the room's next run ends. Turning the option
off saves the room's page and reloads MXZ, and the head is parked then, with coil drying after
cool. In the first 40 seconds after Home Assistant starts MXZ takes no change made at a head; a
head you turn on then stays on, and the turn-on is taken once those 40 seconds are over, as one
made then. MXZ watches for the turn-on while its switches and other controls load.
A head you turn on just before a restart or reload, while MXZ is still waiting the
5 seconds it gives any change at a head, is taken the same way after the start. If MXZ saw
you turn the head on and the head goes offline during those 5 seconds, MXZ waits for it to
report again before judging the turn-on. Turning the room off cancels that wait.

If you disabled the room and turn the head on while it is offline, MXZ sees only that
the head came back in heat or cool. The head could have restarted in that mode on its
own. MXZ keeps the room disabled and turns the head off again. Once the head is online,
you can turn it on at the remote to enable the room.

If you turned the head off at the remote and MXZ copied that change to the room,
the room follows the head. When the head comes back in heat or cool, MXZ checks
the mode after the usual five seconds and enables the room again. This includes a
head already back when MXZ starts. During the first 40 seconds after Home Assistant
starts, MXZ waits to judge the turn-on. It remembers which kind of disable you used
across a reload or restart.

If the room calls for heat or cooling while the head is offline, MXZ waits
for the head to reconnect and checks what the room needs then. This keeps
a missed command from hiding a later turn-on at the remote. MXZ still tries
to park an offline head when you disable the room or the sensor hold expires.
If the head reconnects in heat or cool, MXZ can recognize your next remote
off even if that earlier park never reached the head.
With Accept changes made at the head on, an enabled room at target checks
the returning head before repeating an idle park, however short the outage
was. If the sensor recovers
while the head is offline, MXZ stops sending the sensor failure park.
A head back in the shared
mode stays on while the room can still use its last good reading.

**A room sensor that drops out.** During normal operation MXZ holds the last good
reading until 90 seconds after the loss or the reading's maximum age, whichever comes first.

If a reload or restart finds the head running and the sensor missing, MXZ holds the
saved reading for up to 90 seconds from that start. A shorter startup grace ends
the hold sooner. The previous report's age does not shorten this startup hold.
A head that starts off gets no startup hold if you turn it on later. If the head
is unavailable, MXZ checks its first mode when it reconnects. The 90 seconds
still run from startup. If the sensor returns before the head and drops out
again within ten seconds, the same startup cutoff applies as when the head
returns first. A reload during that brief recovery keeps the original cutoff
even if the head has yet to report a mode.
For example, with a two-minute maximum age and the default startup grace, a loss
at age 100 seconds leaves 20 seconds of control. A restart ten seconds later
with the sensor still missing gives the running head 90 seconds from restart.

The startup hold belongs to the dropout, so reloading or restarting again does not
extend it. If a second start comes 80 seconds after the first with no valid reading
in between, the hold still ends 90 seconds after the first start, and a start after
that gets no new hold for the same dropout. The same holds while MXZ waits for an
unavailable head: the 90 seconds run from the first start that waited. Once the
sensor has been valid for 10 continuous seconds, the next dropout is a new one, and
a start that finds it missing holds it for its own 90 seconds. MXZ saves the first
valid reading after a startup hold at once, so a crash soon after does not cost the
next start its hold.

MXZ uses a valid reading as soon as it returns. The sensor must stay valid for **10 continuous seconds**
before another dropout gets a fresh 90 seconds. A reload or restart while the reading
is valid keeps that same ten-second interval. If MXZ first sees the recovery at
startup, the ten seconds begin then. An earlier dropout still counts if the
reading fails again inside those ten seconds. This includes the shorter cutoff
set by startup grace, even if the reading comes back after that cutoff.
If the room uses sample times or counters, replaying the last sample after
the hold ends cannot start recovery. If a sample expires before the next one
arrives, the ten seconds start over with the next fresh sample. MXZ checks the gap
even if it never ran a refresh while the sample was stale.
MXZ tracks reports during setup, too. While waiting for the first new report after
a reload or restart, it can still hold the last reading it witnessed, up to
that reading's original maximum age. This applies even before the first dropout
and after ten seconds of recovery. A cached value alone earns no hold. For example, if the sensor returns
after 80 seconds and drops out again 5 seconds later, only 5 seconds remain. If the reading
is still missing when the hold ends, MXZ parks the head. The freeze floor and overheat
ceiling always need a live reading.

**Per-head checks.** MXZ takes the head back, and goes back to parking it, when:

- the room reads 2 °F (1 °C) past its target on the far side for 5 minutes while the head
  reports it is still heating or cooling that way. The head is parked then and left on again
  after its next run ends. MXZ checks that the head is still running past the limit
  before sending a delayed park. If the head goes offline, MXZ checks again when it
  reconnects. A head still running in the same direction past the limit parks
  without another five-minute wait. Three trips in 24 hours stop the option for that head;
- the head changes mode without MXZ and is put back, three times in an hour. That also stops
  the option for that head. A change counts only if the head leaves and returns to
  its mode while MXZ keeps leaving it on. Once MXZ adopts an off, turning the head
  back on starts a new run and does not count as a return.

A stopped head is parked like a room without the option until Home Assistant restarts or MXZ
Coordinator is reloaded. MXZ logs one warning and raises a repair issue that says why, and the
room's `control_reasons` says so too. A head that is never eligible (on another integration,
with a low and high setpoint, or that hasn't reported `hvac_action` since MXZ started) is
parked as usual, and `control_reasons` says why. A head that has been offline since MXZ
started has shown nothing to judge: the room keeps the option until the head's first report,
and that report decides.

**One wall controller for two heads.** Nothing tells MXZ that two heads share a wall
controller. If the controller copies one head's mode or setpoint to the other, two rooms with
different plans can turn each other off or on. Give such rooms the same sensor and target, and
turn the option on for both or neither. To check your own pair before you turn it on: turn
**Coordinator enable** off, put both heads in heat at one setpoint from Developer Tools, send
`off` to one and watch the other head and the wall for two minutes, send a new setpoint to one
and watch the other, press a setpoint at the wall and watch both, then turn Coordinator enable
back on. If the controller copies them, a head can be stopped by the mode-change check above.

**What the plan shows.** Only a room with the option on gets these fields in its row of the
plan sensor's `zones`; every other row is unchanged:

| Field | Value |
| --- | --- |
| `leave_alone` | `true` |
| `left_alone` | `heat` or `cool` while the head is left on, otherwise `null` |
| `kept_fan_only` | `true` while MXZ keeps a `fan_only` you set at the head |
| `leave_alone_status` | `left_alone`, `parked`, `not_eligible` or `stopped` |
| `leave_alone_reason` | for `not_eligible`: `not_esphome`, `range_head` or `no_hvac_action`; for `stopped`: `overrun` or `mode_changes`; for `parked`, why the head is not left on: `not_driving` (Coordinator enable off or a standby hold), `disabled`, `no_reading` (no usable room reading), `paused` (door/window), `dry`, `floor`, `eco`, `calling` (the room calls or runs), `fan_only` (a `fan_only` you set is kept), `lockout`, `other_mode` (the house is in the other mode), `overrun` (the head ran past the target) or `waiting_for_run` (parked until its next run ends, or until you turn it on at the wall); `null` while left alone |

The diagnostics download has a `leave_alone` block for each such head: its overrun trips,
the mode changes counted, and why it was stopped, if it was.

Automated tests use invented heads and rooms. The request is
[@danolson1](https://github.com/danolson1)'s
([Discussion #166](https://github.com/dkpnw/ha-mxz-coordinator/discussions/166)).

## Dashboard cards

Each room's thermostat works with the
[Mushroom climate card](https://github.com/piitaya/lovelace-mushroom). This one was
tested with Mushroom v5.2.3:

```yaml
type: custom:mushroom-climate-card
entity: climate.mxz_coordinator_den_thermostat
hvac_modes: [heat_cool, dry, "off"]
show_temperature_control: true
collapsible_controls: false
```

- A room with a dual setpoint shows two controls, Heat to (low) and Cool to (high), in
  place of the single target.
- The thermostat offers Dry only while its room offers it (Allow Dry mode). The card
  shows only the listed modes the thermostat offers, so a room without Allow Dry shows
  Off and Heat/Cool and no Dry button.
- The built-in tile card works with the `climate-hvac-modes` and `target-temperature`
  features.
- The thermostat has no preset modes, so a presets feature or control has nothing to
  show.
- A new mode (Dry included), target or Heat to and Cool to shows on the card at once.
  MXZ acts on it at the heads when the plan that follows runs, as before.
- The Mushroom climate card waits 2 seconds by default after a tap on its + or - button
  before it sends the new setpoint, and each tap starts the wait again, so a setpoint
  goes out 2 seconds after you stop tapping. That wait is the card's own, not MXZ's; a
  theme can change it with Mushroom's `mush-input-number-debounce` variable, in
  milliseconds.
