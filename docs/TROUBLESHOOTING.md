# Troubleshooting and FAQ

- [Diagnose a room that is waiting](#diagnose-a-room-that-is-waiting)
- [Repair issues](#repair-issues)
- [Download diagnostics for a bug report](#download-diagnostics-for-a-bug-report)
- [FAQ](#faq)

## Diagnose a room that is waiting

Open `sensor.*_plan` on the device page. Start with the room's entry in `zones`, then
compare it with the raw head and room sensor. Top-level primary/secondary attributes refer
to priority slots, not permanent room identities.

On Home Assistant 2026.9 and 2026.10, the plan's attributes are under the sensor's ⋮ menu →
**Details**.

<details>
<summary>Screenshot: the plan's Details</summary>

<img src="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/mxz-plan-vote-stale.png" width="420" alt="The Plan sensor's Details: state heat, the Friendly name and Icon lines, the top-level attributes from Idle action to Standoff (Mode by comfort priority among them), then Studio's zones row with its demand, engage, temperature, target, drift, start points, sensor health, a control reason that climate.studio_head is unavailable, vote_status stale, and lost_since.">

Studio's row while its head is unavailable; see
[When a head goes unavailable](FEATURES.md#when-a-head-goes-unavailable).

</details>

| Observation | Meaning and next step |
| --- | --- |
| `standoff`, demand/engage, mode dwell | Another room's priority or dwell may be holding the direction. Check targets and priority before changing a raw head. |
| room `waiting_for`, `waiting_until` | The room's call for the other mode waits for the named rooms to finish their run to target, until `waiting_until` (UTC) at the latest. Also on the room's thermostat. See [Finish the run first](FEATURES.md#finish-the-run-first). |
| room thermostat `mode_change_hold_remaining`, `mode_change_hold_until` | The mode-change wait had this many seconds left at the thermostat's last state update (not a live countdown) and ends at that exact UTC time. It counts from the last real cool/heat change, including one made before a restart. `0` and `null` mean a change is allowed now. See [Mode-change wait](FEATURES.md#everyday-control). |
| room `drift_heat`, `drift_cool` | How far below (heat) and above (cool) target the room may get before a run starts: per side, the room's own Let it get cooler by or Let it get warmer by, else the room's drift number once set, else the global Let it get cooler by or Let it get warmer by, else Allowed drift. The room's drift number still shows one value, with these two as its attributes. See [Uneven drift](FEATURES.md#uneven-drift). |
| room `heat_start`, `cool_start`, `heat_demand_below`, `cool_demand_above` | Where the room starts a run (heats below `heat_start`, cools above `cool_start`) and where it asks the whole system to switch (below `heat_demand_below`, above `cool_demand_above`), as MXZ uses them now. `start_points_mode` is `comfort` or `eco`, `start_points_lockouts` lists a heat or cool lockout in use, and `drift_source`, `drift_heat_from`, and `drift_cool_from` say where the drift came from. For a disabled room, the four edges and `start_points_mode` are `null`, and `start_points_lockouts` is `[]`. The edges are shown rounded to six decimal places; MXZ compares the unrounded values. Also on the room's thermostat. See [Start points](FEATURES.md#start-points). |
| `mode_by_hands_off`, room `hands_off_vote` | True when a disabled room run from its own remote set the shared mode, with no enabled room calling or still running to its target, or the mode went back after its vote ended; that change starts no mode-change wait. Always false with no room opted in. See [Run one room from its own remote](FEATURES.md#run-one-room-from-its-own-remote). |
| room `vote_status`, `lost_since` | `stale` or `expired` means MXZ has lost sight of the room's head (`unavailable` or missing) since `lost_since`. While `stale` its last vote still counts; once `expired` it no longer holds the shared mode. `unknown` means not seen since MXZ started. Check the head's integration and network. See [When a head goes unavailable](FEATURES.md#when-a-head-goes-unavailable). |
| `mode_by_safety`, room `safety_priority` | True while a room marked Safety priority is asserting and its want is the shared mode, or a tripped freeze floor or overheat ceiling's is. Taking the mode from an enabled room that is calling or still running to its target starts the mode-change wait like any real reversal; deciding while no enabled room is calling or running does not. Always false with no sensor wired and no floor tripped. See [Safety priority](FEATURES.md#safety-priority). |
| `mode_by_floor`, room `floor_state`, `floor_reason`, `floor_want`, `floor_low`, `floor_high` | `mode_by_floor` is true while a tripped freeze floor or overheat ceiling's direction is the shared mode. Each room's `floor_state` is `none`, `enabled`, `armed`, `heat`/`cool` (running), `held` (waiting, or the head rejecting the command), `blind` (cannot protect: no reading, head unavailable, stalled), or `yielded`, and `floor_reason` says why. Always false and `none` with no floor set. See [Freeze floor and overheat ceiling](FEATURES.md#freeze-floor-and-overheat-ceiling). |
| `inhibited`, room enable, lockouts, eco | A configured gate may be parking the room. Check the controlling switch/input. |
| room `opening_state`, `paused_reason`, `resumes_at`; `paused_rooms` | A room that won't heat or cool may be [paused for its door or window](FEATURES.md#doorwindow-pause): `paused` while the sensor reads open (or unavailable after it opened), `closing` until `resumes_at`. Check the sensor itself; to run the room anyway, turn on its window override switch. |
| `sensor_health`, `sensor_age`, `sensors_ok` | Check validity and the freshness contract. Age of an HA write can differ from age of a sample. |
| `fan_hold`, `control_reasons` | Check ownership, capability, restore, and settings warnings with their suggested next step. |
| `command_status: pending`, `command_deferred` | A service handler has not returned. New intent waits for that head; independent rooms can continue. |
| `command_status: rejected` | Read `command_error` and repair the head integration; `command_failed_at` is when the call failed. A later ordinary update may retry. |
| `command_status: returned` | The HA handler returned. This does not prove the hardware applied the command. `command_error` is `null` once a command returns; `command_failed_at` still shows the last failure. |
| `cancelled; outcome unknown`, retired ownership | External work may still finish. Check the head's report before relying on its outcome. |

**What these readings can't tell you**

- Command timestamps and `head_state_updated_at` are HA software observations. They do
  not show physical receipt, compressor operation, or energy use. A missing date reads
  `not yet recorded`.
- `head_state_updated_at` is only on the plan's `zones`, as of the plan's last update; the
  head entity shows its own live time.
- A per-head power sensor alone may not report outdoor-unit draw. Check your equipment
  before interpreting an idle report as a fault or an energy measurement.

**Fan settings warnings.** Absent fan settings use defaults; the plan names that absence
without guessing why. Invalid stored fan values also receive a diagnostic. Review
Configure to set supported values.

The [Entity map](ENTITY-MAP.md#integration-diagnostic-surfaces-340) lists every added
diagnostic field. [Limits of control](HOW-IT-WORKS.md#limits-of-control) covers failures,
Home Assistant going down, and recorder load.

## Repair issues

MXZ raises a repair issue in **Settings → System → Repairs** when something it was set up
with has gone and stayed gone. Each one must last 15 minutes without a break, so a blip or
a head that keeps dropping out and coming back raises nothing, and each clears by itself
when the fault does. Issues only inform you: they change nothing about how MXZ runs.

| Issue | What it means | What to do |
| --- | --- | --- |
| **Head is missing or unavailable** | The head has no state, or reads unavailable. | Check the head's integration and connection. If you renamed, disabled, or replaced it, pick the current one in Reconfigure. |
| **Room sensor is missing** | A room's temperature sensor, or the door or window sensor of a room with the pause on, has no state. A sensor that is only unavailable or unknown is not missing: see the room's `sensor_health`. | Check that its integration is loaded and the entity is enabled. If you renamed or replaced it, pick the current one (temperature sensor: Reconfigure; door or window sensor: Configure → Rooms → the room → **Door/window pause**). |
| **Entity no longer exists** | Any entity MXZ is set up to use, such as a vane or a Safety priority sensor, was deleted or renamed. | Pick the current entity or clear the setting (heads and temperature sensors: Reconfigure; everything else: Configure). |

Cloud and generic heads keep their own "not responding" issue instead of the first row.
Restarting Home Assistant or reloading MXZ clears these issues and starts the 15 minutes
again, so one that still applies comes back after that wait.

## Download diagnostics for a bug report

Attach a diagnostics file to a [bug report](https://github.com/dkpnw/ha-mxz-coordinator/issues/new?template=bug_report.yml).
Download it while the problem is happening, or as soon after as you can, because most of
what it holds is MXZ's state at that moment.

Go to **Settings → Devices & services → MXZ Coordinator**, open the ⋮ menu on the entry,
and choose **Download diagnostics**. The device page's ⋮ menu has the same download. This
needs 3.21.0 or newer.

The file has your MXZ settings and, for each room, the head's mode and capabilities, votes,
holds, manual fan picks, door or window pause, mode-change wait, sensor health, and the last
decision with its reasons and times. If one part can't be read, it says why and the rest
still downloads.

- **Removed:** tokens, passwords, API keys, user names, e-mail addresses, MAC addresses,
  serial numbers, IP addresses, host names and URLs, latitude and longitude, cloud account
  identifiers, and notify service names (these are often named after a person's phone).
- **Kept:** room names, the outdoor unit's name, and entity IDs, because a report is hard to
  read without them. Open the file and replace any you'd rather not share. It's plain JSON.

## FAQ

Short answers to things people have asked about or tripped over. Each one links to the
section with the detail.

- [I set it up and nothing happens](#faq-nothing-happens)
- [My head looks off and its vanes are closed, but the coordinator says it is on / the room is enabled](#faq-parked)
- [The fan is running but the room is not heating or cooling](#faq-fan-not-conditioning)
- [A room needs heating or cooling but its head waits](#faq-waiting)
- [The room reached its target, drifted away, and the head did not start again](#faq-no-restart)
- [The setpoint on the head is not the room's target](#faq-setpoint)
- [The wall controller went dark again with Leave the head on at target on](#faq-left-on-dark)
- [The fan is stuck on one speed](#faq-fan-stuck)
- [The thermostat shows no Heating or Cooling while the room is being run](#faq-no-action)
- [A room stopped and I want to know why](#faq-why-stopped)
- [I changed a head with its remote or app and it changed back](#faq-changed-back)
- [I want to run one room from its own remote](#faq-own-remote)
- [One room needs to win every time, not just by priority order](#faq-win-every-time)
- [Keep a disabled room from freezing (or overheating)](#faq-freeze)
- [A head dropped off the network and the other room is stuck waiting](#faq-head-dropped)

<a id="faq-nothing-happens"></a>

<details>
<summary><b>I set it up and nothing happens</b></summary>

A new entry starts with **Coordinator enable** and every room's enable switch off, so it
commands nothing. Turn on Coordinator enable, then each room (its enable switch, or set
its thermostat to `heat_cool`).

</details>

<a id="faq-parked"></a>

<details>
<summary><b>My head looks off and its vanes are closed, but the coordinator says it is on / the room is enabled</b></summary>

An enabled room's head is parked for other reasons too, so rule those out first on
`sensor.*_plan`:

- **Sensor health.** A room whose `sensor_health` is `stale` or `invalid` stops asking for
  heat or cool, and its head parks by the idle action. During `holding_last_reading`, MXZ
  uses the last good reading for up to 90 seconds from the loss or from a start with a
  running head and a saved reading. A valid reading restores control immediately. If it
  disappears again in under 10 seconds, the original deadline still applies. This can
  explain a park soon after a sensor comes back. A second reload or restart with the
  sensor still missing keeps the first start's deadline, so a head can park less than
  90 seconds after the latest start. A room created from 3.16.0 on goes
  `stale` after 6 hours with no report. A sensor that reports only when its reading
  changes can do that in a room that holds steady: clear **Maximum age** on the room's
  page (Configure → Rooms → (room) → Sensor freshness), or use a sensor that reports
  periodically.
- **Standby hold.** While `inhibited` is true, an `off` standby hold parks every head off,
  and a `fan_only` hold parks every head in fan only. The default `eco` hold parks nothing
  by itself: rooms keep running to the eco limits, and a room inside them is satisfied, so
  its head turns off whatever the idle action.
- **Waiting.** A room that needs the other mode parks while it waits; see
  [A room needs heating or cooling but its head waits](#faq-waiting).
- **Command status.** A room `command_status` of `pending` or `rejected` means MXZ's last
  command to that head has not returned, or failed; read `command_error`. A later command
  that returns clears `command_error`, and `command_failed_at` keeps the time of the last
  failure.

If none of these applies, it is a satisfied room parked by its idle action. That is not a
fault, and the room has not been dropped.

- With **Dry the coil (fan only), then off** (the default for new setups) or **Off**, a room that reaches
  its target asks its head to turn off, so the fan stops and the head closes its vanes.
  After cooling, **Dry the coil (fan only), then off** first runs the fan for the coil drying time
  (default 10 min). After heating it asks for `off` straight away.
- The coordinator stays in control. The room thermostat stays `heat_cool` and its action
  reads *Idle*. On `sensor.*_plan` the room's `engage` reads `satisfied`, and the
  top-level `idle_action` shows the setting.
- When the room drifts past its re-engage band (default 1 °F / 0.5 °C), the coordinator
  wakes the head in the shared mode. A room that needs the other mode has to win it
  first; see [A room needs heating or cooling but its head waits](#faq-waiting) below.
- A head the plan parked off is not treated as drift, so the coordinator leaves it alone.
  A head someone turns off while the plan wants it running disables its room after about
  5 seconds, and the room stays off until someone enables it again. That is **Accept
  changes made at the head**, which is on by default for every install, existing ones
  included. With it turned off in Configure → Comfort, MXZ turns that head back on after
  about 30 seconds instead.
- A room waiting for the other mode parks the same way. While eco/away is on, a satisfied
  room parks off at once, with no drying run.

Want air moving instead? Choose **Fan only** in Configure → Fan and idle. See
[How a satisfied head idles](FEATURES.md#how-a-satisfied-head-idles).

</details>

<a id="faq-fan-not-conditioning"></a>

<details>
<summary><b>The fan is running but the room is not heating or cooling</b></summary>

Check the head's own mode first.

- **The head reads `fan_only`.** MXZ is idling it:
  - **Dry the coil (fan only), then off**: after cooling, the fan runs for the coil drying time (default
    10 min) to dry the coil, then the head is asked to turn off.
  - **Fan only**: a satisfied or waiting room keeps its fan moving until it needs
    conditioning again. Installs that never chose an idle action before Dry the coil
    (fan only), then off became the default keep Fan only.
  - **Standby hold** with *During a hold* set to Fan only parks every head this way while
    the hold signal is active.
  - **A vane change** on a head parked off runs it briefly in `fan_only` so the louvre
    moves, then parks it again.
- **The head reads `cool` or `heat`.** MXZ has asked for conditioning; the outdoor unit
  decides when the compressor runs, and short pauses are normal (a ~2.5 min
  anti-short-cycle pause in [the logged example](HOW-IT-WORKS.md#the-problem-in-detail)).
  If the head never took the requested mode, read `command_status` in
  [Diagnose](#diagnose-a-room-that-is-waiting).

</details>

<a id="faq-waiting"></a>

<details>
<summary><b>A room needs heating or cooling but its head waits</b></summary>

One outdoor unit runs one direction at a time, so a room that needs the other direction
waits. Its thermostat reads *Idle* and its head parks by the idle action. What decides
when it gets its turn:

| Plan sensor shows | Why the room waits |
| --- | --- |
| `standoff: true` | Rooms want opposite modes; the higher-priority room wins. Change the order in [Reconfigure](SETUP.md#reconfigure-heads-rooms-and-sensors). |
| room `waiting_for` | Another room is running to its target in the current mode; this room waits for it, until `waiting_until` at the latest. See [Finish the run first](FEATURES.md#finish-the-run-first). |
| room `demand: neutral` | A room votes to flip the shared mode only once it is past the mode switch threshold (default 3 °F / 1.5 °C), or its own drift if that is wider. Closer than that, it waits. |
| `mode_change_allowed: false` | The last flip was less than the minimum time between mode switches ago (default 600 s); see `seconds_since_mode_change`. |
| `inhibited`, lockouts, eco, `sensor_health` | A standby hold, a seasonal lockout, away limits, or an invalid or stale room sensor is keeping the room out. |

[Diagnose a room that is waiting](#diagnose-a-room-that-is-waiting) has the full list.
Mitsubishi's own standby lamp means something else: a head set, by its remote or stock
AUTO, to the mode the system is not running. Under MXZ a waiting head is parked by
command instead.

</details>

<a id="faq-no-restart"></a>

<details>
<summary><b>The room reached its target, drifted away, and the head did not start again</b></summary>

Rooms run to target, then coast until they drift past the re-engage band (default 1 °F /
0.5 °C). Each room's drift number widens or tightens that band; **Follow global drift**
hands it back to the global value. See [Everyday control](FEATURES.md#everyday-control).

</details>

<a id="faq-setpoint"></a>

<details>
<summary><b>The setpoint on the head is not the room's target</b></summary>

Usually expected:

- In a room with one target, **range heads** (`target_temp_low`/`high`) get a band:
  target − 2 °F to the target when cooling, the target to target + 2 °F when heating (a
  1 °C band on a °C system). **Single-setpoint heads**, common on MXZ indoor units, get the
  target itself.
- A [dual-setpoint](FEATURES.md#give-a-room-separate-heat-and-cool-setpoints-dual-setpoint)
  room uses its Heat to edge in place of the target while heating, and its Cool to edge
  while cooling. A range head gets the same band built from that edge, and a
  single-setpoint head gets the edge itself.
- A room's target moves in the steps its head can hold. In a °F system a head that holds
  setpoints closer together than 1 °F, and whose setpoint Home Assistant shows to 0.5 °F or
  finer, gets 0.5 °F steps: a CN105 through ESPHome (0.5 °C steps, 0.9 °F apart) or a head
  with a 0.5 °F step. Every other head gets 1 °F steps, including a head that reports no step
  and one that Home Assistant shows to whole °F, its default in a °F system. In a °C system
  every room moves in 0.5 °C steps. Setpoints are kept within Configure's Lowest/Highest
  setpoint and the head's own limits.
- MXZ puts each room's target on the nearest setpoint its head can hold, so the room's
  target, the head and its wall controller show the same number. A CN105 rounds a setpoint
  onto its 0.5 °C steps, half up: a target of 65 °F lands on 18.5 °C, which the head shows
  as 65.5, so the room's target becomes 65.5, and 63 lands on 17.0 °C and becomes 62.5. A
  setpoint pressed at the head is adopted as the head shows it, so 72.5 (22.5 °C) stays 72.5
  and MXZ sends nothing back. MXZ compares setpoints on the head's own steps, so it never
  re-sends one the head already holds. Two targets half a °F apart can land on the same
  0.5 °C step, so one step up or down at the room's thermostat sometimes leaves the target
  where it was: from 70.0, a press to 69.5 is held at 21.0 °C, which the head shows as 70.0.
  A press to 69.0 moves it. The thermostat's and the target number's own arrows send a
  value, so they still behave this way. The `mxz_coordinator.step_target` action moves the
  target to the next setpoint the head can hold, up or down: from 70.0, down is 69.0
  ([Step a room's target one setpoint](FEATURES.md#step-a-rooms-target-one-setpoint)). See
  [Room target steps follow the head](MIGRATION.md#room-target-steps-follow-the-head-unreleased).
- While eco/away is on, heads get fixed eco setpoints instead of the room target.
- A parked head is sent its mode. A single-setpoint head on ESPHome (such as a CN105) that
  MXZ parks `off` is also sent its room's target, as a setpoint with no mode, on the next
  compute after it shows `off`, and again whenever the target changes while it stays parked.
  Someone who turns it on at its wall controller then sees the current target, not the one
  from its last run. In a dual-setpoint room it gets Heat to while the house heats and Cool
  to while it cools. Every other head keeps its last setpoint while parked: range heads,
  cloud and generic heads, local heads on other integrations, heads parked in `fan_only`,
  and heads that are off for eco, a standby hold, a door/window pause, a freeze floor, Allow
  Dry, a disabled room or Coordinator enable turned off. A room whose sensor is stale or has
  no usable reading counts as satisfied, so its parked head is still sent the target.
  MXZ does not adopt a setpoint someone presses at the wall during eco, a standby hold, Dry
  held at the head in an Allow Dry room, Coordinator enable off or a disabled hands-off room,
  nor in any disabled room with Accept changes made at the head off. Once that state ends and
  MXZ parks the head `off`, the head is sent the target on the next compute. A press during
  a door/window pause takes the room over from the pause, and the head is sent the target on
  the next compute after MXZ parks it.
  Other presses MXZ does not adopt are replaced too, once MXZ parks the head `off` again:
  with Accept changes made at the head off, any setpoint someone ran the head at; with it
  on, a press turned back off within 5 seconds, or one made in `fan_only` or `auto`, or in
  `dry` in a room without Allow Dry. So is a setpoint the head comes back with after it was
  unavailable. Each time, the head is sent the target once.
  MXZ logs one warning and sends a head no more parked setpoints until the integration next
  starts (a reload or a Home Assistant restart) if the head refuses a parked setpoint, still
  doesn't show it a minute later (also when the target has moved back to what the head shows,
  the room has since been disabled, or the head shows no setpoint at all), or turns on within
  15 seconds of one it has not shown yet,
  at that setpoint or at the one it had before (or with no setpoint shown). Two other things
  may be the head reacting to a parked setpoint or may be a person, and MXZ cannot tell
  which: the head turning on within 15 seconds of a parked setpoint it has shown, at that
  setpoint or at the one it had before; and the head off at the setpoint it had before MXZ's
  last parked write, after someone ran it, after it was unavailable, or after it went back to
  it while still off. The first time either happens in
  a run, MXZ takes it as a person's: the turn-on is handled as any press (with Accept changes
  made at the head on, a new setpoint in it is adopted), and a head back at its old setpoint
  is sent the target once more. A turn-on taken that way that leaves the head parked at its
  old setpoint counts once, not twice; one that ends with the head off at any other setpoint
  excuses nothing later. The second time, MXZ logs one warning and sends that head no
  more parked setpoints until the next start; a turn-on that second time is put back off, a
  Dry in a room with Allow Dry too (that Dry is MXZ's doing, not a person's, so the room does
  not hold it), and nothing the head reports in that run is adopted. A turn-on within those 15 seconds at any
  other setpoint is a person's and never counts. Nor does a run or a dropout while the room
  wants no setpoint of the head (eco, a standby hold, a door/window pause, also one that
  starts while the head is unavailable, a disabled room, Coordinator enable off, a disabled
  hands-off room, or Dry held at the head), even within those 15 seconds, so a turn-on at the
  head still enables a disabled room. MXZ reads Coordinator enable, eco, a standby hold, a
  door/window pause and the room's enable switch (which turning the room thermostat off also
  turns off) as they stand when the head reports, so this holds from the moment one of them
  changes, before MXZ's next update, which Home Assistant can hold back for up to 10 seconds
  after the update before it. The other way, a run in the seconds after such a state ends and
  before that update still counts for nothing. That holds also when the head refuses the off MXZ sends
  it for that state (for example while it reports unknown): what the room wants comes from the
  state, not from whether the call went through. A call that would run the head and that an
  ESPHome head refuses never went out either, so it changes none of this: a parked setpoint
  is still waited for and its 15 seconds still run, a run that a parked setpoint woke is still
  that run (nothing in it is adopted, and its Dry is put back off), and a head back at its old
  setpoint a second time is still stopped. What happens while that call is out still counts:
  if the room stops wanting a setpoint of the head (Coordinator enable turned off, say), or the
  head is turned off or drops out, that stands once the call is refused. A head that comes back from unavailable running during
  a pause is put back off by the pause, with no warning, and still takes parked setpoints
  afterwards. A Dry picked at
  the wall in a room with Allow Dry counts for nothing from its start, unless it comes within
  15 seconds of a parked setpoint: a head that a parked setpoint wakes can wake in Dry, so
  that Dry counts as any other turn-on, and a Dry that is a wake is put back off.
  Every setpoint MXZ sends an ESPHome head and that the head takes with no error can still land
  and show until a minute after MXZ last sent that value in a call the head took, so until then
  MXZ counts it as its own write still to come. A refused retry of the value does not restart
  that minute, however often it comes. That includes a setpoint the head never showed or turned on before
  showing, and one MXZ sent while running the head. A turn-on at that setpoint in that minute
  is read as MXZ's write and is not adopted, as a press of any write MXZ still has on its way
  is not: MXZ cannot tell it from the write landing. Such a press never makes MXZ lose an
  earlier write still on its way to the head: that write stays MXZ's own, so it is not adopted
  when it lands, and a later press of another value stays the room's target. When the minute
  ends, MXZ looks at the head on a wakeup of its own (no report, compute or later write is
  needed), takes back what it counted and forgets the setpoint unless the head shows it, so a
  person who turns the head on at it later is adopted as any other press. That includes MXZ's
  first write to a head that showed no setpoint (one that blanks it while off, or before its
  first report): MXZ never takes such a write as the setpoint the head showed. The setpoint the
  head did show is never forgotten that way: when MXZ writes that same setpoint while the head
  shows none (parked off on a head that blanks it, or reporting unknown) and the write is
  refused, or lost and its minute ends, MXZ still holds it as what the head showed, also across
  a reload or restart, so a plain turn-on at the head's old setpoint is no change. A write the head
  shows on its own grid has shown: a 0.5 °C head shows MXZ's 70 °F as 21.0 °C (69.8 °F), and a
  person's press back to 21.0 °C a few seconds after MXZ has moved on to 72 °F is adopted. A write
  that lands while MXZ is reloading or restarting has shown too: MXZ looks at each head when it
  starts. A memory saved by an earlier version is read as that version kept it, so a setpoint
  the head showed there, with a write of it still unconfirmed, stays what the head showed. When the report
  that finds the minute over is itself the turn-on at that setpoint, MXZ judges by what the head
  showed before it, so the turn-on is still adopted. A setpoint kept from
  before a reload or restart is timed from the start, whatever the head shows then or its room
  is doing: running, unavailable, disabled or with Coordinator enable off. A setpoint an
  ESPHome head refused is not waited for at all. Home Assistant's ESPHome integration refuses
  a call only before it sends it (the device is not connected, or the call is invalid), so
  MXZ forgets the refused setpoint at once, also when it was MXZ's first write to a head that
  showed no setpoint, and a turn-on at it, even a second later, is a person's. A setpoint refused by a head that is not on ESPHome, and a refused mode or Heat to /
  Cool to pair on any head, keep the old rule: the value stays MXZ's own until a later write of
  MXZ's shows, since another integration may have sent the call before it raised.
  To see what MXZ did with a head's parked setpoints since the last start, read the room's
  `parked_setpoint` block in the plan sensor's `zones` (also on the room thermostat and in
  diagnostics): its `status` is `sent`, `shown`, `held`, `not_needed` or `stopped`, with the
  setpoint, when it was sent and shown, and, once stopped, why. `shown` and `not_needed` go
  away once the head is on again
  ([fields](ENTITY-MAP.md#integration-diagnostic-surfaces-340)).

The head also reads its own thermistor, which can differ from your room sensor; see
[Best practice: give the firmware your room sensor too](HOW-IT-WORKS.md#best-practice-give-the-firmware-your-room-sensor-too).

</details>

<a id="faq-left-on-dark"></a>

<details>
<summary><b>The wall controller went dark again with Leave the head on at target on</b></summary>

MXZ parked the head. Look at the room's row on `sensor.*_plan`:

- **`leave_alone_status: parked`.** Something that parks any head happened: the house changed
  between heat and cool, the room needs the other mode, its sensor is stale or invalid,
  eco/away, a standby hold, a door/window pause, a freeze floor or overheat ceiling run, a
  seasonal lockout of the head's mode, Dry held at the head, the room was disabled, or
  **Coordinator enable** was turned off and on. The head stays parked until the room's next run
  ends at its target; MXZ doesn't turn it on just to idle it. A head that ran 2 °F (1 °C) past
  the target for 5 minutes is parked this way too. To light it again before then, turn it on at
  the wall in the mode the house is in while the room is at its target: MXZ leaves it on.
- **You turned it on at the wall and it went off again.** MXZ leaves a head you turn on only if
  it is in the mode the house is in, the room is at its target, nothing above is parking it, and
  **Accept changes made at the head** is on. Check the plan's `state` against the mode you
  picked.
- **`leave_alone_status: stopped`.** The head ran past the target three times in 24 hours
  (`leave_alone_reason: overrun`) or changed mode without MXZ three times in an hour
  (`mode_changes`). A repair issue says which. MXZ parks it until Home Assistant restarts or
  MXZ Coordinator is reloaded. For an overrun, feed the head your room sensor
  ([best practice](HOW-IT-WORKS.md#best-practice-give-the-firmware-your-room-sensor-too)).
- **`leave_alone_status: not_eligible`.** The head isn't on ESPHome (`not_esphome`), shows a
  low and a high setpoint (`range_head`), or hasn't reported `hvac_action` since MXZ started
  (`no_hvac_action`). It is parked as usual. A head that has been offline since MXZ started
  is judged at its first report, not before.

**Two heads on one wall controller.** If the controller copies one head's changes to the other,
two rooms with different plans can turn each other off or on, and MXZ stops leaving a head on
after three mode changes in an hour. Give both rooms the same sensor and target, and turn the
option on for both or neither. [Leave the head on at target](FEATURES.md#leave-the-head-on-at-target-beta)
has a check you can run on the pair first.

</details>

<a id="faq-fan-stuck"></a>

<details>
<summary><b>The fan is stuck on one speed</b></summary>

Picking a speed makes it a hold, and a hold has no timeout. Changing targets or drift does
not release it. Turn **Fan auto** on, pick Auto on the room's thermostat, or set the head's
fan to `auto`. Setting `auto` at the head is not read in one case: a speed was asked for on
the thermostat, and MXZ has not yet seen the head move past an `auto` from before that request
(one MXZ set itself, or one the head was showing). Use Fan auto or the thermostat there. The
room's
`fan_hold` on the plan sensor shows whether a hold is set. If Fan auto is unavailable, the
head may not advertise an exact `auto` fan mode. See
[Who drives the fan](FEATURES.md#who-drives-the-fan).

</details>

<a id="faq-no-action"></a>

<details>
<summary><b>The thermostat shows no Heating or Cooling while the room is being run</b></summary>

The action on a room's thermostat is the head's own report. It is blank when the head is
off, is unavailable, or doesn't report what it is doing. Look at the room's row on the plan
sensor: `engage` is what the room calls for, and `command_status` is what became of MXZ's
command. `rejected` means the head refused it, and `command_error` has its message. A head
that never reports `hvac_action` never shows Heating or Cooling. See
[What the thermostat's action shows](FEATURES.md#what-the-thermostats-action-shows).

</details>

<a id="faq-why-stopped"></a>

<details>
<summary><b>A room stopped and I want to know why</b></summary>

Open the room's thermostat and look at `last_run_change` in its attributes: `change` is
`stopped`, and `reason` says why (`at_target`, `disabled`, `paused`, `other_mode` and so on).
`last_request` beside it is the last thing asked of the room and who asked, when Home
Assistant knows. Both are in the thermostat's history, so yesterday's stop is there too.
Neither is saved across a restart. See
[The last change in a room](FEATURES.md#the-last-change-in-a-room).

</details>

<a id="faq-changed-back"></a>

<details>
<summary><b>I changed a head with its remote or app and it changed back</b></summary>

A setpoint or off set at a head is adopted by its room once it has held for about 5 seconds
([Accept changes made at the head](FEATURES.md#accept-changes-made-at-the-head), on by
default). It's written over during Eco idle or a standby hold, a door or window pause, a freeze
floor or overheat ceiling run, and on a cloud or generic head with a drive offset (its setpoint
only). So is heat instead of cool, or cool instead of heat: MXZ picks the shared mode.

A head switched to `auto`, `heat_cool`, or `dry` is put back after about 20 seconds. If you set
up drift alerts, you get one naming the room and head, at most one per head per hour; every
heal is logged as `MXZ heal:` in the Home Assistant log. With **Accept changes made at the head** off in Configure →
Comfort, MXZ is the only writer: a head turned off while the plan wants it running is also put
back, after about 30 seconds, and a setpoint is corrected on a later update.

A fan speed you pick is kept as a hold. To run the heads by hand, turn **Coordinator enable**
off; MXZ then leaves them alone. To hand just one room to its remote, see the next answer. To
let a room's head run its own Dry (dehumidify) mode, turn on
[Allow Dry mode](FEATURES.md#allow-dry-mode) for that room.

</details>

<a id="faq-room-turned-off-by-remote"></a>

<details>
<summary><b>A room turned itself off, or its target moved, and nobody touched Home Assistant</b></summary>

A change at the head did that: its remote, its own app, or an automation calling the head
directly ([Accept changes made at the head](FEATURES.md#accept-changes-made-at-the-head)). MXZ
logs each one at info level as `adopting a change made at`. Turn the room back on, or set its
target, in Home Assistant or at the head. To stop this, turn the option off in Configure →
Comfort.

</details>

<a id="faq-own-remote"></a>

<details>
<summary><b>I want to run one room from its own remote</b></summary>

Turn on **Let its own remote run it while disabled** for that room in Configure → Rooms,
then disable the room (its switch, or set its tile to `off`). MXZ turns the head off once,
retrying until the head reports `off`. Then MXZ leaves it alone until you enable the room
again, across restarts too. With the setting off (the default), MXZ keeps a disabled room's
head off. Turning that head on to heat or cool at the head enables the room, so MXZ
coordinates it again instead of leaving it to its remote. That is **Accept changes made at
the head**, which is on by default for every install, existing ones included. With it turned
off in Configure → Comfort, MXZ turns the head back off whenever someone turns it on. See
[Run one room from its own remote](FEATURES.md#run-one-room-from-its-own-remote).

</details>

<a id="faq-win-every-time"></a>

<details>
<summary><b>One room needs to win every time, not just by priority order</b></summary>

Wire a `binary_sensor` to that room's **Safety priority** field in Configure → Rooms.
While it reads exactly `on`, that room's want for heat or cool outranks every other
room's, including an enabled room that is calling or still running to its target, which
an ordinary vote from a room run on its own remote never overrides. Only a tripped
freeze floor ranks higher, and a tripped overheat ceiling is settled against it by room
order. It only raises a want the room already has; it never starts heat or cool by
itself, so it is not freeze protection. Reserve it for a real floor or ceiling
condition, not everyday comfort: it is an override, not a priority bump. See [Safety
priority](FEATURES.md#safety-priority).

</details>

<a id="faq-freeze"></a>

<details>
<summary><b>Keep a disabled room from freezing (or overheating)</b></summary>

Fill in that room's **Freeze floor** (and, if you want, **Overheat ceiling**) in
Configure → Rooms → (room). A room setup or Reconfigure creates from 3.16.0 on starts with a
45 °F (7 °C) floor and no ceiling; an older room has neither until you set it. While the room
is disabled, MXZ
heats it when its sensor falls below the floor (cools it above the ceiling), runs it
3 °F (1.5 °C) back inside, then turns the head off again. A freeze floor wins over every
other room's want in any room order, a Safety priority room's cool included; an overheat
ceiling against a Safety priority room goes by room order. It does nothing on a lost or
stale sensor, gives up after 2 hours of running without progress, and never touches
anything but that room's own head. Each of those sends a notice through **Notify on
drift**, or, with none set, a Home Assistant notification; at most one an hour per room.
During a run, changing only the head's setpoint does not stop it: MXZ puts its run's
setpoint back at the next update. If someone was already heating a room run from its own
remote, MXZ keeps their setpoint when it is warmer than the clear line's, follows a
setpoint they change during the run (a raise to 74 °F stays at 74 °F), and gives them
their own heat back at their latest setpoint at the end; a hand-back that lands during an
`eco` standby hold is dropped, the head is turned off, and their heat does not come back
when the hold ends. See
[Freeze floor and overheat ceiling](FEATURES.md#freeze-floor-and-overheat-ceiling).

</details>

<a id="faq-head-dropped"></a>

<details>
<summary><b>A head dropped off the network and the other room is stuck waiting</b></summary>

A lost head's last vote keeps counting for **Keep a lost head's vote for** (30 minutes by
default), then expires so MXZ can switch the shared mode. A head that has lost its
connection keeps running its last command, though, and the outdoor unit stays in its
mode, so the waiting room may sit in standby until the head reconnects or is turned off
at the unit. See [When a head goes unavailable](FEATURES.md#when-a-head-goes-unavailable).

</details>
