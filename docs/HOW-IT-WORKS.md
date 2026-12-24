# How it works

Why MXZ exists, how it decides, and where its control stops. The
[README](../README.md) has the short version.

- [The problem in detail](#the-problem-in-detail)
- [How MXZ decides](#how-mxz-decides)
- [More scenarios](#more-scenarios)
- [Best practice: give the firmware your room sensor too](#best-practice-give-the-firmware-your-room-sensor-too)
- [Service-manual note: a parked room warming in heating season](#service-manual-note-a-parked-room-warming-in-heating-season)
- [Limits of control](#limits-of-control)

## The problem in detail

**What the manual says.** For the cited
[MSZ-FH25VE/FH35VE/FH50VE indoor units, PDF page 7](https://library.mitsubishielectric.co.uk/pdf/download_full/56),
COOL/DRY/FAN and HEAT cannot run at the same time when several indoor units share one
outdoor unit: "the unit selected last goes into standby mode." AUTO selects from that
indoor unit's room temperature and setpoint, and changes mode only after a sustained
difference. The manual does not recommend AUTO on an MXZ outdoor unit and warns that a
unit may be unable to switch between COOL and HEAT and enter standby.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/demo-stock-vs-mxz-end-dark.png">
  <img src="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/demo-stock-vs-mxz-end-light.png" width="440" alt="Last frame of the README's clip, from a test install with simulated heads and rooms, 7 minutes 30 seconds into the run. Stock: the outdoor unit runs heat, Studio reads 76 °F with its head set to cool at 70 °F and waiting in standby, a warning under the table says so, and Loft and Den read 70.3 °F with their heads idle in heat. MXZ Coordinator: shared mode cool, Studio reads 70.1 °F with its head on fan only drying the coil, and Loft and Den read 70.4 °F with their heads off.">
</picture>

The README's clip applies only that rule: the room selected last, Studio, is still
waiting at the end of the stock row. It says nothing about how long a real head waits.

By default that is first come, first served, not one room governing the system. Some
outdoor units can be set up otherwise. For the MXZ-4C36NAHZ to 8C60NA families in
[OCH573E, PDF page 127](https://www.mitsubishitechinfo.ca/sites/default/files/SH_MXZ-%284%29%285%29%288%29C%2836%29%2842%29%2848%29%2860%29NA%28HZ%29_PAC-MKA%2830%29%2831%29%2850%29%2851%29BC_OCH573E_1.pdf),
outdoor switch SW9-1 (off by default, set before power-on) "enables the indoor unit with
the minimum address to select AUTO mode, and switches the operation mode of the other
indoor units to the same mode." The same manual's
[page 108](https://www.mitsubishitechinfo.ca/sites/default/files/SH_MXZ-%284%29%285%29%288%29C%2836%29%2842%29%2848%29%2860%29NA%28HZ%29_PAC-MKA%2830%29%2831%29%2850%29%2851%29BC_OCH573E_1.pdf)
shows a CN3N external input that sets heating or cooling through an adapter
(PAC-SC36NA-E). Whether either is set on your system is an installer question; the
manuals do not say how other models behave.

**What it looks like in practice.** On a two-head system, a room 6 °F
past its cooling target drew **~26 W for over an hour** while the other head was
satisfied. After that head was turned off, the room ramped to ~460 W and cooled. This is
a household observation, not a controlled comparison or a measured energy, comfort,
noise, or equipment-life result.

**The same scenario, coordinated:** both rooms served within minutes instead of an hour of
starvation.

```
elapsed    draw       what's happening
0:20       675 W      hot room cooling hard; satisfied room idle in fan_only
1:20–3:40   45 W      compressor anti-short-cycle pause (~2.5 min — normal)
4:00–6:20  101→609 W  both rooms served, sustained
```

**Mitsubishi's own alternative: kumo cloud changeover groups.** Basic AUTO is not the
only manufacturer option. The
[kumo cloud® 2.22 technician manual, pages 15–17](https://www.mitsubishitechinfo.ca/sites/default/files/TM_Kumo_Cloud_2.22_ver.13_FINAL-2-20250917.pdf)
documents optional changeover groups for some MXZ systems, including zone priorities,
maximum standby, and minimum run time. That is a relevant alternative where its
supported hardware and setup apply. It is not tested for parity with this integration.

**Mitsubishi's standby lamp** means a head set, by its remote or stock AUTO, to the mode
the system is not running. Under MXZ a waiting head is parked by command instead.

## How MXZ decides

A Tesla's climate Auto takes one temperature and picks heating or cooling for
you. MXZ gives a Mitsubishi multi-split the same Auto, one outdoor unit at a time; the
[README](../README.md#what-it-does) has the short version.

Stock AUTO and MXZ side by side:

| | Stock AUTO | MXZ Coordinator |
| --- | --- | --- |
| Heat or cool | Each head decides alone; the head selected last waits in standby. Some outdoor units have an installer switch that lets the lowest-address head decide for all ([sources](#the-problem-in-detail)) | One mode for the system, chosen by your room priority |
| A room that's done | Stays in its own mode, which can block the other | Steps aside: fan only, off, or dry the coil (fan only), then off |
| Fan | The head's own fan setting | Speeds up when far off, eases down near target |
| Temperature it decides on | Thermistor in the head | The room sensor you pick |
| Seasons and away | Manual | Weather lockouts, away limits, standby hold |

Every core feature exists for a reason someone ran into:

| MXZ does this | So that |
| --- | --- |
| **Picks one heat or cool mode for the whole system**, from every room's temperature and target. It never asks a head for hardware AUTO. | Coordinated rooms stop fighting over heat versus cool, and the shared direction follows the rooms that need it, not whichever head was set first. |
| **Settles a standoff by your room order**, lets a room that is already running reach its target before the mode switches (for up to 30 minutes by default), and by default waits 10 minutes between heat/cool switches (Minimum time between mode switches). | The room you rank first wins, a run isn't stopped short of its target, and the mode won't flip back and forth. |
| **Has a room that's done step aside.** On a new setup its head runs the fan to dry the coil after cooling, then turns off (**Dry the coil (fan only), then off**); Fan only and Off are also available. This isn't the heads' Dry (dehumidify) mode; see [Allow Dry mode](FEATURES.md#allow-dry-mode). | The rooms that still need conditioning get served, and the coil dries before the head closes up. |
| **Lets a room coast** inside its drift (1 °F / 0.5 °C by default) before it runs again, then runs it all the way back to target. | A room that's close enough rests, and every run finishes where you asked. |
| **Decides on the temperature sensor you pick** for each room. | Heat, cool, and when a room is done follow the room you sit in, not a thermistor up near the ceiling. The head's own loop still reads its thermistor unless you [give the firmware your room sensor too](#best-practice-give-the-firmware-your-room-sensor-too). |
| **Boosts the fan** the further a room is from target, up to a top speed you choose, and eases it down as the room closes in. A speed you pick by hand is kept until you hand it back. | The fan works hard only while a room is far off. |
| **Gives each room one thermostat** for Home Assistant dashboards, Apple Home, or Google Home, all set up in the UI with no YAML. | One clean control per room, instead of raw head controls that can fight the plan. |
| **Puts a head back** if someone switches it to auto, `heat_cool`, or `dry` (unless the room allows Dry mode), and can notify you when that happens. From 3.22.0, a setpoint or off set at the head isn't put back: the room takes it. That is on by default for every install, existing ones included. To have MXZ put those back too, turn off **Accept changes made at the head** in Configure → Comfort. | A stray remote press doesn't quietly break coordination. |
| **Follows the season** from a weather forecast or outdoor sensor, with heat-anyway and cool-anyway safety limits. | No heating on a day forecast to be warm, or cooling on a cold one. |
| **Holds an empty house between away limits** (the Eco idle switch), and can **pause on a standby signal** such as a utility load-shed. | Less running when nobody's home, and a clean response to a grid or utility hold. |
| **Keeps a lost head's last vote for a while** (30 minutes by default), then lets it go. | A short Wi-Fi dropout doesn't swing the shared mode, and a long one doesn't hold it forever. |
| **Shows its reasoning** on one plan sensor: each room's demand, start points, sensor health, and command status. | When a room waits, you can see why. |

On every update (a room sensor or head report, a setting change, and a 15-minute check)
MXZ works out one plan for the outdoor unit:

1. **Each enabled room reads its sensor**, which other rooms may share
   ([One sensor for several heads](SETUP.md#one-sensor-for-several-heads)). A room with an
   invalid reading, or a stale one under its
   [freshness contract](CONFIGURATION.md#choose-a-sensor-freshness-contract),
   makes no automatic demand. Neither does a room [paused for an open door or
   window](FEATURES.md#doorwindow-pause): it has no demand and no run, and its head is
   off. A pause or resume never moves the mode-change wait; a resume that would flip the
   mode waits it out like any room.
2. **Each room asks for a mode only when it is well off target.** Past the **Mode switch
   threshold** (default 3 °F / 1.5 °C), or that side's drift if wider, a room votes for
   heat or cool. Closer than that, it reads `neutral` and waits.
3. **One shared mode is chosen.** Wants are ranked: a tripped
   [freeze floor](FEATURES.md#freeze-floor-and-overheat-ceiling) first; then, by room
   priority, rooms whose [Safety priority](FEATURES.md#safety-priority) sensor is `on`
   and tripped overheat ceilings; then enabled rooms in priority order (position 1 wins a
   standoff, unless a room's [Comfort priority](FEATURES.md#comfort-priority) entity puts
   it ahead of rooms with less). A room [run from its own remote](FEATURES.md#run-one-room-from-its-own-remote)
   counts only when no enabled room is calling or still running to its target, unless its
   Safety priority sensor is `on`. A reversal
   waits out **Minimum time between mode switches** (default 600 seconds). With no room
   calling and none still running to its target in the shared mode, **Resting mode** picks
   the mode.
4. **Rooms in that mode run; the rest step aside.** A room runs once it drifts past its
   band (**Allowed drift**, default 1 °F / 0.5 °C, or its own
   [drift](FEATURES.md#drift-when-a-room-starts-a-run)) and keeps running until it reaches
   its target, even once it is back inside the Mode switch threshold: Resting mode waits
   for it. Another room's call for the other mode waits for that run to finish too, whatever
   the room order or [Comfort priority](FEATURES.md#comfort-priority), for at most **Longest
   wait for a running room** (default 30 minutes). A room at least **Cut in this far from
   target** from its own target (blank: twice the Mode switch threshold, so 6 °F / 3 °C by
   default) doesn't wait, and neither does a heat-anyway or cool-anyway call. Once a call
   stops waiting, step 3 decides as above, the minimum time between mode switches included.
   A Safety priority room's want, a tripped freeze floor or overheat ceiling, and your pick
   on the shared-mode select never wait for a run. While a call waits, its room's plan row
   and thermostat show `waiting_for` (the rooms it waits for) and `waiting_until` (the
   latest it waits). A satisfied room, and a room waiting for the other mode, parks by
   [the idle action](FEATURES.md#how-a-satisfied-head-idles).
5. **Your gates bound all of it.** Coordinator enable, room enables, seasonal lockouts,
   eco/away limits, and a standby hold limit what is commanded.
6. **Commands go out.** Mode, a bounded setpoint, and, under fan boost, a fan speed for
   each head. MXZ never requests hardware AUTO, `heat_cool`, or `dry` on a head, and puts
   an enabled room's head back if someone sets one (a `dry` stays in a room with
   [Allow Dry mode](FEATURES.md#allow-dry-mode) on; that head then votes cool).

The plan, with each room's reasons, is on `sensor.*_plan`; see
[Diagnose a room that is waiting](TROUBLESHOOTING.md#diagnose-a-room-that-is-waiting).
Each room's row also shows where its target last came from, `head` or `home_assistant`
(`target_source`), and when (`target_set_at`). MXZ keeps both across a restart and reads
neither to decide anything. Automations can use them; see
[Where a room's target came from](FEATURES.md#where-a-rooms-target-came-from).

**Setpoints sent to the heads.**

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
- A head [left on at target](FEATURES.md#leave-the-head-on-at-target-beta) (beta, an opt-in
  per room) keeps the mode and setpoint its run ended with, so MXZ sends it nothing more
  until the target changes; then it gets the new target as one setpoint in its mode.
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

### When a local head takes time to answer

MXZ sends each local head one heating or cooling change at a time. It waits for the
head to report the settings it sent. That report is the **echo**. If the head answers
right away, you won't notice a difference. Other rooms can carry on while one head waits.

Suppose MXZ sends 72 °F and you change the target to 73 °F and then 74 °F before the
head answers. The room thermostat shows 74 °F. When the head reports 72 °F, MXZ
recognizes its own change and sends 74 °F if the room still needs it. It skips 73 °F.
Fan boost also waits for the previous change. If a packet gets lost, MXZ waits up to
60 seconds from the send, then checks what the room needs again.

MXZ can still turn the head off or switch it to fan only, run freeze or overheat
protection and return control afterwards. A fan speed or Dry mode you choose on the
room thermostat also goes through without waiting for the echo. A setpoint sent while
the head is parked off never delays heating or cooling. Cloud and generic heads keep
their own write intervals and confirmation waits.

### How MXZ recognizes a change at the head

With **Accept changes made at the head** on, MXZ can adopt a new setpoint that stays
on the head for five seconds. If you press the exact value MXZ is still waiting for,
it can't tell your press from its own command arriving. After the minute ends, a
change to that value can count as your press again. A command that arrives that late
can look like a press too. After a reload or restart, the minute starts again for
each local write MXZ is still waiting for.

MXZ compares temperatures on the head's own steps. A head with 0.5 °C steps can
report 70 °F as 21.0 °C (69.8 °F). That counts as an answer. If the head goes blank
while off, MXZ remembers the last setpoint it actually showed. A lost command can't
replace it. Simply turning the head back on at that old setting leaves the target alone.

A failed call adds no echo wait of its own. Another setting on the same head can
still delay a retry. For example, if the mode call succeeds but the setpoint call
fails, MXZ waits for the head to report the new mode or for the 60 seconds to
expire before retrying the setpoint.

If ESPHome refuses a single setpoint before sending it, MXZ forgets the attempt
immediately. For a mode, a Heat to / Cool to pair or a setpoint sent through another
local integration, the call may have gone through before the error. MXZ can still
recognize a late report of that value for up to 60 seconds from the send.

## More scenarios

These clips are made the same way as the one at the top of the README, on a throwaway
Home Assistant with each row filmed on its own instance. The clips below are sped up 25
times, except the Comfort priority clip, which is shorter and plays at 10 times. The
README clip also plays at 10 times. Its stock row follows only the manual's standby rule
quoted in [The problem in detail](#the-problem-in-detail). Every other row is the real
integration at its default settings, except where the caption names a setting. A running
head moves its room 1 °F a minute. No clip measures real equipment, energy, comfort or
noise. How each one is filmed and checked is in
[the verification instance's README](../verification/instance/README.md#the-demo-scenes).

[The simulator](simulator/) runs MXZ's own code in your browser beside the same stock rule,
with one set of controls for both rows.

The README's clip also shows coil drying: when Studio reaches its target after cooling,
MXZ runs its head on fan only to dry the coil, and turns it off 10 minutes later.

### A fan speed you pick is kept

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/demo-fan-hold-dark.gif">
  <img src="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/demo-fan-hold-light.gif" width="440" alt="Test install with simulated heads and rooms, sped up 25 times. One row, MXZ Coordinator, shared mode cool. Studio starts at 76 °F with a 70 °F target and its head cools with the fan on high, while Loft and Den sit at 70 °F with their heads off. A person picks quiet on Studio's remote: Studio's Fan auto switch turns off and the fan stays on quiet as Studio cools to 70 °F and its head dries the coil on fan only.">
</picture>

Studio starts at 76 °F and MXZ cools it with the fan on high. A person then picks quiet on
Studio's own remote. MXZ turns Studio's **Fan auto** off and sends Studio's head no fan
speed for the rest of the run, through the coil drying. In the README's clip, with no
pick, the fan steps down from high to quiet as Studio closes in. Turning Fan auto back on
hands the fan back to MXZ ([Who drives the fan](FEATURES.md#who-drives-the-fan)). Tests:
`tests/test_fan_hold_restore.py`, `tests/test_properties_fan.py`; formal: the
`ci-fan`, `ci-fan-lag` and `ci-fan-crash` TLA+ configurations.

### The wait between heat and cool

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/demo-mode-wait-dark.gif">
  <img src="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/demo-mode-wait-light.gif" width="440" alt="Test install with simulated heads and rooms, sped up 25 times. One row, MXZ Coordinator. Loft and Den were just heated to 70 °F and their heads are off; the shared mode is heat. Studio reads 76 °F with a 70 °F target. The card shows the time left until MXZ can switch modes, updated in steps, while the shared mode stays heat and Studio's head stays off. When the wait ends, the shared mode changes to cool, Studio's head cools with the fan on high, and the time left starts again from 10 minutes.">
</picture>

MXZ has just heated Loft and Den, so the shared mode is heat. Then Studio reads 76 °F
and wants cool. **Minimum time between mode switches** (10 minutes by default) keeps the
mode on heat until 10 minutes after the turn to heat; the card shows the time left from
Studio's thermostat as of its last update, so it moves in steps. Then the mode changes to
cool, Studio cools, and the count starts again: the next change, back to heat, waits 10
minutes from this one. The wait is the product's real 10 minutes; only the film is sped
up. Tests: `tests/test_dwell_wakeup.py`,
`tests/test_antiflip_persist.py`, `tests/test_properties_mode.py`; formal:
`verification/modehold/MXZModeHold.tla`.

### Comfort priority in a standoff

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/demo-comfort-priority-dark.gif">
  <img src="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/demo-comfort-priority-light.gif" width="440" alt="Test install with simulated heads and rooms, sped up 10 times. Two rows, both MXZ Coordinator, start the same way: Studio reads 76 °F and wants cool, Loft reads 70 °F, and Den reads 66 °F and wants heat, all with 70 °F targets. Den's Comfort priority is its occupancy sensor. Top row, Den unoccupied: the shared mode is cool and Studio cools while Den's head stays off. Bottom row, Den occupied: the shared mode is heat and Den heats while Studio's head stays off.">
</picture>

Studio wants cool and Den wants heat at the same time, and one outdoor unit can do only
one. Den's **Comfort priority** is wired to an occupancy sensor. In the top row
Den is empty, so Studio goes first because it is first in the room order. In the bottom
row Den is occupied, so Den goes first. The other room is never sent its mode in the
clip. A room calls for a mode only while it is more than 3 °F from its target. In the top
row the clip ends while Studio is still more than 3 °F from its target. In the bottom row
Den comes within 3 °F of its target about 70 seconds in and stops calling, but its head keeps
heating toward 70 °F. Studio still calls for cool, and the mode stays heat because
**Minimum time between mode switches** holds it for 10 minutes after the turn to heat. In
both rows the room that went first keeps running to its target while the other room waits,
as described in [How MXZ decides](#how-mxz-decides). Comfort priority decides who goes
first; it doesn't stop a run that is already under way.
Tests: `tests/test_comfort_priority_logic.py`, `tests/test_comfort_priority.py`. The TLA+
model leaves Comfort priority out.

## Best practice: give the firmware your room sensor too

The coordinator reads your room sensors, but each head's own control loop still runs on
its internal thermistor. On a real install, that reading was several degrees warmer than
the occupied room while idle; other models and placements can differ.

Feed the SAME room sensor to the firmware so both layers use one reading. On CN105/ESPHome
that is a `homeassistant` sensor bound via `remote_temperature_source`:

```yaml
sensor:
  - platform: homeassistant
    id: remote_temp_ha
    entity_id: sensor.your_room_temperature   # the same sensor you give the coordinator
    filters:
      - lambda: return (x - 32) * (5.0/9.0);  # only if your HA runs °F
      - clamp:                                # the firmware accepts 1–40 °C
          min_value: 1
          max_value: 40
          ignore_out_of_range: true

climate:
  - platform: cn105
    # ...
    remote_temperature_source:
      sensor_id: remote_temp_ha
    remote_temperature_timeout: 30min
    remote_temperature_keepalive_interval: 20s
```

The timeout is the safety: if the sensor drops out, the head falls back to its internal
reading instead of holding a stale number.

This matters most in a room with
[Leave the head on at target (beta)](FEATURES.md#leave-the-head-on-at-target-beta): its head
holds the room at target by its own reading. A head that keeps heating or cooling while
the room sensor reads 2 °F (1 °C) past the target for 5 minutes is parked, and after three
of those in 24 hours MXZ stops leaving it on until the next start.

## Service-manual note: a parked room warming in heating season

For the MXZ-4C36NAHZ, 5C42NAHZ, 8C48NAHZ, 8C48NA, and 8C60NA families covered by
[OCH573E, PDF page 126](https://www.mitsubishitechinfo.ca/sites/default/files/SH_MXZ-%284%29%285%29%288%29C%2836%29%2842%29%2848%29%2860%29NA%28HZ%29_PAC-MKA%2830%29%2831%29%2850%29%2851%29BC_OCH573E_1.pdf),
Mitsubishi documents SW5-8 as a countermeasure against room-temperature rise in parked
indoor units. Enabling it before power-on fully closes the indoor electronic expansion
valve in FAN, COOL, STOP, or thermo-OFF. The same row warns that refrigerant can collect
in thermo-OFF units, reducing capacity and raising discharge temperature.

This supports a model-specific explanation for why a parked room can warm in heating
season. It does not show whether SW5-8 is enabled, prove the actual valve position, or
measure the temperature effect in your installation. The idle action commands airflow and
power; `off` is not a refrigerant-seal setting.

## Limits of control

**If Home Assistant goes down**, heads use their own loops. A head last commanded cooling
can continue cooling; one last parked stays parked. A head left on at target keeps holding its last setpoint on its own reading. Their thermistors and firmware
safeguards still matter. On a real install, compressor pauses and reversal lag outlast
the HA mode report.

**Failures and what they reach**

- A global update failure can make the plan and coordinator-listening entities
  unavailable, even while heads remain registered.
- Room isolation covers independent head delivery failures; it is not a guarantee against
  every coordinator, core, or transport failure.
- Reload/unload suppresses retired follow-on work, but cannot undo an accepted external
  call.
- A vane kick on a parked head briefly wakes it, sends the requested vane change, and
  requests parking; software cleanup still needs hardware confirmation.

**Diagnostics and your automations.** The thermostat, Fan auto switch, and plan's `zones`
include added diagnostics listed in
[Entity map](ENTITY-MAP.md#integration-diagnostic-surfaces-340).

- Delivery changes publish without waiting for a refresh: once at the end of the event-loop
  turn they happen in, on the plan sensor and on that room's own surfaces.
- A head update the room thermostat does not display, such as the head's own temperature
  reading, adds no thermostat `state_changed` event.
- Delivery progress, fan state, and reason changes still update these attributes, which
  can add recorder history/storage and fire automations with a bare state trigger. Use an
  explicit state transition or selected attribute when that is your automation's intent.
- The Recorder doesn't keep the plan sensor's `zones` rows or `seconds_since_mode_change`,
  which keeps the plan under its 16,384-byte limit on eight rooms. Database rows and hourly
  growth on a live install have not been measured.

**How refreshes are coalesced.** Sensor refreshes already covered by a newer decision are
coalesced by generation. Pending delivery can prompt a follow-up outside the ordinary
debounce; several requests can collapse into that follow-up. There is no
one-compute-per-sensor-write guarantee.
