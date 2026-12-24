<p align="center">
  <img src="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/docs/readme-banner.png" width="400" alt="MXZ Coordinator wordmark on a light card: a dial running cool blue on the left to warm orange on the right, two wall heads on the ring, outdoor unit at the hub.">
</p>

<p align="center"><b>Tesla-style Auto for your Mitsubishi multi-split.</b><br>
Set a temperature in each room and forget it. Like a Tesla's climate Auto, MXZ picks heat or cool and runs the fan for you.</p>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/demo-stock-vs-mxz-dark.gif">
  <img src="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/demo-stock-vs-mxz-light.gif" alt="Test install with simulated heads and rooms, sped up 10 times. Two rows show the same three rooms from the same start: Loft and Den at their 70 °F targets after a morning of heating, and Studio warmed to 76 °F. Top row, stock: Studio's head is set to cool at 70 °F and waits in standby while the other two heads sit in heat. A warning under the table says Studio waits in standby because the outdoor unit is running heat, and Studio still reads 76 °F at the end. Bottom row, MXZ Coordinator: the shared mode changes from heat to cool, Studio cools with its fan stepping from high through middle, medium and low to quiet, and Studio ends at 70 °F with its head on fan only, drying the coil, while Loft's and Den's heads stay off.">
</picture>

**[Try it yourself in the simulator](https://dkpnw.github.io/ha-mxz-coordinator/simulator/)** in your browser, or [run it from your own copy](docs/simulator/README.md#run-it-from-your-own-copy).

<sub>Test install with simulated heads and rooms, sped up 10×. A running head moves its room 1 °F a minute. The top row follows one rule from Mitsubishi's manual for heads that share an outdoor unit: "the unit selected last goes into standby mode." The bottom row is MXZ Coordinator at its default settings. Neither row measures real equipment. [What stock AUTO does, with sources](docs/HOW-IT-WORKS.md#the-problem-in-detail). [More scenarios](docs/HOW-IT-WORKS.md#more-scenarios).</sub>

<p align="center">
  <a href="https://my.home-assistant.io/redirect/marketplace_repository/?owner=dkpnw&repository=ha-mxz-coordinator&category=integration"><img src="https://my.home-assistant.io/badges/marketplace_repository.svg" alt="Open this repository in the Home Assistant Marketplace (2026.11 or newer)."></a>
  <a href="https://my.home-assistant.io/redirect/config_flow_start/?domain=mxz_coordinator"><img src="https://my.home-assistant.io/badges/config_flow_start.svg" alt="Start setting up MXZ Coordinator."></a>
</p>

<p align="center">
  <a href="https://github.com/dkpnw/ha-mxz-coordinator/releases/latest"><img src="https://img.shields.io/github/v/release/dkpnw/ha-mxz-coordinator" alt="Latest release"></a>
  <a href="https://www.home-assistant.io/integrations/marketplace/"><img src="https://img.shields.io/badge/Marketplace-listed-41BDF5" alt="Listed in the Home Assistant Marketplace catalog"></a>
  <a href="https://github.com/dkpnw/ha-mxz-coordinator#quick-start"><img src="https://img.shields.io/badge/Home%20Assistant-2024.12%2B-41BDF5" alt="Home Assistant 2024.12 or newer"></a>
  <a href="https://github.com/dkpnw/ha-mxz-coordinator/actions/workflows/ci.yml?query=branch%3Amain"><img src="https://img.shields.io/github/actions/workflow/status/dkpnw/ha-mxz-coordinator/ci.yml?branch=main&label=CI" alt="CI status on main"></a>
  <a href="https://github.com/dkpnw/ha-mxz-coordinator/blob/main/LICENSE"><img src="https://img.shields.io/github/license/dkpnw/ha-mxz-coordinator" alt="License: MIT"></a>
</p>

**Contents:** [What it does](#what-it-does) · [Supported units](#supported-units-and-adapters) ·
[Quick start](#quick-start) · [Everyday use](#everyday-use) ·
[Troubleshooting](#troubleshooting) · [What's new](#whats-new) · [Tune it](#tune-it) ·
[Documentation](#documentation) · [Remove](#remove-the-integration) ·
[Credits](#credits--prior-art)

<!-- Anchors below keep links to sections of the older, longer README working. -->
<a id="what-mxz-does-for-you"></a><a id="the-problem-stock-auto-starves-rooms"></a>

## What it does

In a Tesla you set a temperature and leave the climate in Auto. Auto picks heating or
cooling, and the fan runs hard while the cabin is far from your number and settles as
it gets close. MXZ Coordinator gives a Mitsubishi multi-split the same Auto.

- **You set temperatures. MXZ picks the mode.** Each room's thermostat takes one target.
  MXZ chooses heat or cool for the whole system and never asks a head for its own AUTO.
- **The fan follows the gap.** A room 4 °F (2 °C) or more off target runs its fan on
  high, or the top speed you allow. The fan steps down through middle, medium, and low to quiet as the room closes
  in. Pick a speed yourself and MXZ holds it until you hand it back.
- **A room that is done steps aside.** Its head stops, so the outdoor unit serves the
  room that still needs it.
- **Nudge it at the wall.** Change a room's setpoint with the head's own
  remote, as you would turn the car's temperature dial, and the room keeps your number.
- **It decides on the room sensor you choose,** not the thermistor in a head mounted up
  near the ceiling. The head's own loop still reads its thermistor unless you
  [feed the firmware the same sensor](docs/HOW-IT-WORKS.md#best-practice-give-the-firmware-your-room-sensor-too).
- **It knows the season and when you're away.** Optional weather lockouts, away limits,
  and a standby hold signal (say, from your utility).
- **One thermostat per room** for Home Assistant dashboards, Apple Home, or Google Home,
  all set up in the UI with no YAML.

One outdoor unit still runs one mode at a time. When rooms want opposite modes, they take
turns in the order you rank them.

Stock, a head set to the mode the outdoor unit isn't running waits in standby. On a
two-head system, a room 6 °F past its cooling target drew about 26 W for over an hour
while the other head sat satisfied
([a household observation, with sources](docs/HOW-IT-WORKS.md#the-problem-in-detail)).

| | Stock AUTO | MXZ Coordinator |
| --- | --- | --- |
| Heat or cool | Each head decides alone; the head selected last waits in standby. Some outdoor units have an installer switch that lets the lowest-address head decide for all ([sources](docs/HOW-IT-WORKS.md#the-problem-in-detail)) | One mode for the system, chosen by your room priority |
| A room that's done | Stays in its own mode, which can block the other | Steps aside: fan only, off, or dry the coil (fan only), then off |
| Fan | The head's own fan setting | Speeds up when far off, eases down near target |
| Temperature it decides on | Thermistor in the head | The room sensor you pick |
| Seasons and away | Manual | Weather lockouts, away limits, standby hold |

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/mxz-dashboard-dark.png">
  <img src="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/mxz-dashboard-light.png" alt="Home Assistant dashboard with one MXZ thermostat per room. Studio reads 74 °F against its 70 °F target and shows Cooling. Loft and Den read 70 °F, both Idle at 70 °F. A Coordinator card shows Shared mode cool, Plan cool, Coordinator enable on, and Eco idle, Heat lockout, and Cool lockout off.">
</picture>

One target per room, one shared mode: Studio cools while Loft and Den, already at target,
sit idle.

> Shared as-is; support is best-effort. Automated checks run against simulated heads and sensors.
> They establish software behavior, not physical performance on your equipment.

[How it works](docs/HOW-IT-WORKS.md) walks through each decision, cites the Mitsubishi
manuals on stock AUTO, and has the full list of what MXZ does and why.

## Supported units and adapters

| Unit or adapter | How it is known | Note |
| --- | --- | --- |
| Mitsubishi heads on [echavet/MitsubishiCN105ESPHome](https://github.com/echavet/MitsubishiCN105ESPHome), local | Built for it. Hardware-tested on a two-head system. | 2 to 8 heads on one outdoor unit. |
| 4-zone MXZ-4C36NA2 | Tested by a user. | |
| 3-zone and 6-zone systems | Reported by users. Models not stated. | |
| Home Assistant `melcloud`, `kumo_cloud` ([comfort_HA](https://github.com/jjustinwilson/comfort_HA)), `kumo` ([hass-kumo](https://github.com/dlarrick/hass-kumo)) | [Cloud (beta)](#cloud-heads-beta). Tested on simulated heads only. One forum report, for comfort_HA. | Fan boost moves one speed every 5 minutes. Timing is minutes, not seconds. |
| Any other `climate` entity with heat and cool | [Generic (beta)](#generic-heads-beta). None verified. | Same fan limit. |
| Simultaneous heat and cool, branch-box VRF | Out of scope. | |
| Cool-only units | Refused in setup. | |

<a id="cloud-heads-beta"></a>

### Cloud heads (beta)

A head that reaches Home Assistant through a cloud integration can be coordinated as a
beta, opt-in for each room: setup suggests **Cloud (beta)** for a `melcloud`,
`kumo_cloud` or `kumo` head, and a room page's **Head type** sets it later. MXZ then
writes each head at most once a minute by default, sends one setpoint past your target,
and steps the fan at most once every 5 minutes. [Cloud heads (beta)](docs/FEATURES.md#cloud-heads-beta)
has the details. If you try it, please
[report how it went](https://github.com/dkpnw/ha-mxz-coordinator/issues/new?template=cloud_beta_report.yml).

### Generic heads (beta)

Any Home Assistant `climate` entity that offers `heat` and `cool`, such as another brand's
mini-split, can be coordinated too: turn on **Generic heads (beta)** on setup's first
page. It is tested only on simulated heads, with no user reports yet
([tested by users](docs/FEATURES.md#tested-by-users)).
[Generic heads (beta)](docs/FEATURES.md#generic-heads-beta) has what it needs and what MXZ
does differently. If you try one,
[send a generic head report](https://github.com/dkpnw/ha-mxz-coordinator/issues/new?template=generic-head-report.yml),
good or bad.

<a id="before-you-install"></a><a id="install"></a><a id="set-up-your-outdoor-unit"></a><a id="if-setup-stops-or-warns"></a><a id="reconfigure-heads-rooms-and-sensors"></a>

## Quick start

HACS became the Marketplace in Home Assistant 2026.11. On an older version, install with
[the HACS steps](docs/SETUP.md#before-home-assistant-202611-hacs) instead of steps 1 to 3.

You need Home Assistant 2024.12.0 or newer, 2 to 8 heads on one outdoor unit (one entry
per outdoor unit), a `climate` entity for each head that offers heat, cool, and an idle
mode, and a temperature sensor in each room.

1. Go to **Settings → Marketplace** and search for **MXZ Coordinator**. The first time you
   open the Marketplace it shows a notice: read it and select **I understand the risks and
   agree**.
2. Open **MXZ Coordinator**, select **Install**, then select **Install** in the dialog.
3. MXZ's setup opens when the install finishes. If you close it, open **Settings → Devices &
   services → Add integration → MXZ Coordinator**. If Home Assistant needs a restart first,
   a repair says so and can restart it for you.
4. **Heads.** Select every head on this outdoor unit, in priority order. Position 1 wins
   when rooms want opposite modes.
5. **Rooms and sensors.** Check each room name, then pick one temperature sensor per
   room.
6. Read the summary, then select **Save and finish**.
7. On the device page, set each room's target, turn on the rooms, then turn on
   **Coordinator enable**. MXZ commands nothing until you do.

**Without the Marketplace or HACS:** copy the release's `custom_components/mxz_coordinator`
directory into Home Assistant's `custom_components` directory, restart, then add the
integration.
**Coming from the YAML package?** Follow
[Migration](docs/MIGRATION.md#moving-from-the-yaml-package) and stop its automations first.
[Setup in detail](docs/SETUP.md) has a screenshot of every step, what each error means,
and Reconfigure for adding, removing, or reordering heads later.

<a id="everyday-control"></a><a id="who-drives-the-fan"></a><a id="how-a-satisfied-head-idles"></a>

## Everyday use

Most days you touch nothing. On a cold morning MXZ heats the rooms that are under target,
with the fan highest in the room that is furthest off, and each head stops when its room
reaches your number. If the sun warms one room past its target in the afternoon, MXZ
switches the system to cool for that room and leaves the others alone.

- **Change a temperature** on the room's thermostat, in Home Assistant, Apple Home, or
  Google Home. Leave the mode on Heat/Cool. Expose the room's MXZ thermostat to Apple or
  Google, not the head itself.
- **Or use the head's own remote.** A setpoint set at the head becomes the
  room's target after about 5 seconds. Off at the head turns the room off. MXZ still picks
  heat or cool. A single-setpoint ESPHome head that MXZ has parked off is kept at the room's
  target, so it shows that target when someone turns it on at the wall. A room with
  **Leave the head on at target** (beta, on the room's page) keeps such a head on at its
  target when the room is satisfied, so its wall controller stays lit
  ([details](docs/FEATURES.md#leave-the-head-on-at-target-beta)). To make MXZ the only writer, turn off **Accept changes made at the head**
  in Configure → Comfort. The room's row in the plan sensor shows whether its target was
  last set at the head or in Home Assistant, and when
  ([target source](docs/FEATURES.md#where-a-rooms-target-came-from)).
- **Turn a room off** on its thermostat. Off stops normal heating and cooling: MXZ keeps
  that head off, and the room no longer counts toward heat or cool. Freeze protection stays
  on: a room with a [freeze floor](docs/FEATURES.md#freeze-floor-and-overheat-ceiling) is
  still heated when it drops below it. A new room starts with a 45 °F / 7 °C floor, a room
  set up before 3.16.0 has none until you enter one, and the floor doesn't run while
  **Coordinator enable** is off.
- **Pick a fan speed** on the room's thermostat and MXZ holds it. Pick Auto there, or turn
  the room's **Fan auto** switch on, to give the fan back.
- **Heating and Cooling on a thermostat come from the head.** They show while the head
  reports them. When the head is off, unavailable, or doesn't say what it is doing, the
  thermostat shows no action; the mode and target still show what you asked for. An
  automation that needs "MXZ is running this room" reads the room's `engage` on the plan
  sensor ([details](docs/FEATURES.md#what-the-thermostats-action-shows)).
- **Going away?** Turn on **Eco idle**. By default, heating starts below 50 °F (10 °C)
  and cooling starts above 78 °F (26 °C). The head turns off once the room is back
  inside the limits by its usual drift. Set **Away drift** to use one distance for all rooms.
- **Want the heads back?** Turn off **Coordinator enable**. Each head keeps its last state
  and answers to its own controls.

In spring and fall a room can wait. MXZ changes between heat and cool only for a room more
than 3 °F (1.5 °C) off its target, and no sooner than 10 minutes after the last change.
The plan sensor shows which room is waiting and why.

The [feature guide](docs/FEATURES.md#everyday-control) covers every control, including the
shared mode, each room's drift, the lockouts, [who drives the fan](docs/FEATURES.md#who-drives-the-fan),
and [how a satisfied head idles](docs/FEATURES.md#how-a-satisfied-head-idles).

<a id="if-something-looks-wrong"></a><a id="diagnose-a-room-that-is-waiting"></a><a id="faq-and-troubleshooting"></a><a id="faq-waiting"></a>

## Troubleshooting

- **Nothing happens after setup?** Turn on **Coordinator enable** and each room.
  [More](docs/TROUBLESHOOTING.md#faq-nothing-happens)
- **A head looks off but its room is enabled?** Usually that room reached its target and
  its head stepped aside. On `sensor.*_plan`, check the room's `sensor_health`, the standby
  hold (`inhibited`), whether it is waiting for the other mode, and its `command_status`.
  [More](docs/TROUBLESHOOTING.md#faq-parked)
- **A room needs heating or cooling but its head waits?** One outdoor unit runs one
  direction at a time. On `sensor.*_plan`, check `standoff`, the room's `demand` and
  `waiting_for`, and `mode_change_allowed`. [More](docs/TROUBLESHOOTING.md#faq-waiting)
- **I changed a head with its remote and it changed back?** A setpoint or off set at the
  head is kept, but heat instead of cool is not: MXZ picks the mode.
  `auto`, `heat_cool`, and `dry` are put back. [More](docs/TROUBLESHOOTING.md#faq-changed-back)
- **The fan is stuck on one speed?** A speed you pick is held until you turn **Fan auto**
  on. [More](docs/TROUBLESHOOTING.md#faq-fan-stuck)

[Troubleshooting and FAQ](docs/TROUBLESHOOTING.md) has these and more, with what every
plan attribute means. Questions, ideas or a setup to show off? Use
[GitHub Discussions](https://github.com/dkpnw/ha-mxz-coordinator/discussions). Bugs go in
[issues](https://github.com/dkpnw/ha-mxz-coordinator/issues). Everyone taking part follows
the [Code of Conduct](CODE_OF_CONDUCT.md).

### Repair issues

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

### Download diagnostics for a bug report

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

<!-- "whats-new" stays above the newest What's new section; the others are old links. -->
<a id="whats-new"></a><a id="whats-new-in-3220"></a><a id="whats-new-in-3210"></a><a id="whats-new-in-3200"></a><a id="whats-new-in-3190"></a><a id="whats-new-in-3180"></a><a id="whats-new-in-3170"></a><a id="whats-new-in-3160"></a><a id="whats-new-in-3150"></a><a id="whats-new-in-3130"></a><a id="whats-new-in-3120"></a><a id="whats-new-in-3111"></a>

## What's new in 3.23.0

**One sensor for several heads.** Two heads in one space can now both follow one thermostat's
sensor. Setup and Reconfigure accept a sensor that another room already uses, and each head
stays its own room with its own target and switches. Thanks to
[@danolson1](https://github.com/danolson1), who asked for it in
[Discussion #145](https://github.com/dkpnw/ha-mxz-coordinator/discussions/145). See
[One sensor for several heads](docs/SETUP.md#one-sensor-for-several-heads).

**A crash keeps your recent changes.** MXZ now keeps each room's state in its own store and
writes it at once, so a crash or power cut no longer takes back a target, fan speed or switch
changed shortly before it. Restarts and reloads keep your latest changes. A power cut in the
short moment before the save can still lose the newest one. A helper disabled in the entity
registry no longer resets its room at the next start.

**Fixes.** After a restart, a head that shows MXZ's own setpoint late is no longer read as a
press at the head, and the Heat and Cool lockouts stay as they were until the weather source
has been read. A setpoint MXZ sent twice no longer overrides a person's later press.

The first start moves the settings and room state over with every value kept, so there is
nothing to do. See [Migration](docs/MIGRATION.md#each-rooms-state-is-kept-in-one-store-3230).

Earlier releases are in the [changelog](CHANGELOG.md).
Upgrading from 3.3.0 or earlier? Read [Migration](docs/MIGRATION.md#upgrading-to-340) first.

<a id="optional-extras"></a><a id="uneven-drift"></a><a id="per-room-uneven-drift"></a><a id="give-a-room-separate-heat-and-cool-setpoints-dual-setpoint"></a><a id="run-one-room-from-its-own-remote"></a><a id="safety-priority"></a><a id="when-a-head-goes-unavailable"></a><a id="freeze-floor-and-overheat-ceiling"></a><a id="dashboard-cards"></a>
<a id="configure-comfort-and-sensor-settings"></a><a id="saving-rules-warnings-and-clearing-fields"></a><a id="choose-a-sensor-freshness-contract"></a>

## Tune it

The defaults are meant to need no tuning. Open **Settings → Devices & services → MXZ
Coordinator → Configure** for a menu of six pages. Each saves only what it shows.

| Page | What you set |
| --- | --- |
| **Comfort** | Allowed drift, Mode switch threshold, Resting mode, Accept changes made at the head, and (under Advanced) the mode-switch wait, uneven drift, how long a lost head's vote counts, and the Comfort priority stale limit. |
| **Fan and idle** | Fan boost and its top speed, and what a room does when it reaches target (a room can keep its head on instead with Leave the head on at target, beta, on its Rooms page). |
| **Seasons** | A weather source and the heat and cool lockout temperatures, with safety overrides. |
| **Away and setpoint limits** | Away limits, optional Away drift, and the lowest and highest setpoints a head may get. |
| **Standby hold** | An optional hold signal, its active state, and what heads do during a hold. |
| **Rooms** | One page per room: Allow Dry mode (where the head offers it), and sections for what the room does at target (Leave the head on at target, beta), head and wiring, priority sensors, own remote, uneven drift, sensor freshness, freeze floor and overheat ceiling, dual setpoint, fan boost limits, cloud or generic head timing, and door/window pause. |

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/mxz-configure-menu-dark.png">
  <img src="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/mxz-configure-menu-light.png" width="420" alt="Configure's Settings menu listing six pages, each with a subtitle: Comfort (Drift, mode switching, and resting mode), Fan and idle (Fan boost, and what a head does at target), Seasons (Weather-based heat and cool lockouts), Away and setpoint limits (Limits while Eco idle is on, and the heads' setpoint range), Standby hold (Pause the heads on a grid or load-shed signal), and Rooms (Per-room settings, such as the freeze floor, door/window pause, and dual setpoint).">
</picture>

Optional per-room extras, each off until you set it:
[uneven drift](docs/FEATURES.md#uneven-drift),
[dual setpoint](docs/FEATURES.md#give-a-room-separate-heat-and-cool-setpoints-dual-setpoint),
[freeze floor and overheat ceiling](docs/FEATURES.md#freeze-floor-and-overheat-ceiling)
(a new room starts with a 45 °F / 7 °C floor, which still heats the room while it is off),
[safety priority](docs/FEATURES.md#safety-priority),
[comfort priority](docs/FEATURES.md#comfort-priority),
[running a room from its own remote](docs/FEATURES.md#run-one-room-from-its-own-remote),
[Allow Dry mode](docs/FEATURES.md#allow-dry-mode),
[sensor freshness](docs/CONFIGURATION.md#choose-a-sensor-freshness-contract), and
[door/window pause](docs/FEATURES.md#doorwindow-pause).
[Configuration](docs/CONFIGURATION.md#every-setting-and-its-default) lists every setting
with its default in °F and °C, and [dashboard cards](docs/FEATURES.md#dashboard-cards) has
a tested Mushroom card.

<a id="best-practice-give-the-firmware-your-room-sensor-too"></a><a id="developer-setup-and-tested-support"></a>

## Documentation

| Page | What's in it |
| --- | --- |
| [Setup](docs/SETUP.md) | Requirements, install, every setup step with screenshots, Reconfigure, and removal. |
| [Configuration](docs/CONFIGURATION.md) | Every setting and default, saving rules, and sensor freshness. |
| [Features](docs/FEATURES.md) | Everyday control, drift, dual setpoint, own-remote rooms, safety and comfort priority, lost heads, cloud and generic heads, door/window pause, freeze floor, fan, idle, and dashboard cards. |
| [How it works](docs/HOW-IT-WORKS.md) | Stock AUTO in Mitsubishi's manuals, how MXZ decides, [feeding the firmware your room sensor](docs/HOW-IT-WORKS.md#best-practice-give-the-firmware-your-room-sensor-too), and limits of control. |
| [Troubleshooting and FAQ](docs/TROUBLESHOOTING.md) | Diagnosing a waiting room, and answers to common questions. |
| [Entity map](docs/ENTITY-MAP.md) | The integration's diagnostic attributes, and what to edit in the legacy YAML package. |
| [Migration](docs/MIGRATION.md) | Upgrade notes for each release, and moving from the YAML package. |
| [Changelog](CHANGELOG.md) | Release notes, newest first. |
| [Credits](docs/CREDITS.md) | Who found, asked for, or built each part, with links, and prior art. |
| [Contributing](CONTRIBUTING.md) and [Developer setup](docs/DEVELOPMENT.md) | Design principles, pull requests, [tested support](docs/DEVELOPMENT.md#tested-support), test lanes, and releasing. |

<a id="removing"></a>

## Remove the integration

1. Delete the entry through **Settings → Devices & services → MXZ Coordinator → ⋮ →
   Delete**.
2. Then uninstall it: in **Settings → Marketplace**, open **MXZ Coordinator**, select the
   ⋮ menu in the upper-right corner, then **Uninstall**. Before Home Assistant 2026.11,
   remove its download from HACS instead. Removing files first leaves a broken entry.

Heads keep their last commanded state; use their own controls if they stay parked.
[Removal details](docs/SETUP.md#remove-the-integration).

## Credits & prior art

MXZ Coordinator got this good because people ran it on their own systems, found the edges, and took the time to write them up. Some sent the fix too. Thank you all. [Credits](docs/CREDITS.md) has what each person did, with every issue and pull request.

- [@mark-berard](https://github.com/mark-berard): fan boost that follows each head's own fan speeds, and slowest and fastest boost speeds per room (3.24.0 beta).
- [@danolson1](https://github.com/danolson1) (Daniel Olson): one temperature sensor for several heads (3.23.0), the record of where each room's target came from, and Leave the head on at target.
- [@BHSPitMonkey](https://github.com/BHSPitMonkey) (Stephen Eisenhauer): Accept changes made at the head, built first on a fork (3.22.0).
- [@calvindomenico](https://github.com/calvindomenico): restart fixes, the °C setpoint rounding fix, a ducted unit's vane fix, and the standby hold.
- [@amosyuen](https://github.com/amosyuen): the room tile's mode fix, per-room drift, and the Integrations listing fix.
- [@andrewblane](https://github.com/andrewblane): 6-zone room names and the parked-room tile fix.
- [@helicopterrun](https://github.com/helicopterrun): 3-zone validation and v3 beta QA.
- [@oliverbrandmueller](https://github.com/oliverbrandmueller): metric units.
- **mw1029** on the [Home Assistant forum](https://community.home-assistant.io/t/1018382): the comfort_HA report that led to cloud heads (beta).
- [@mikepell007](https://github.com/mikepell007) (Michael Pellegrino): cloud heads (beta), the setpoint drive offset, Allow Dry mode, and the door/window pause, from their MIT [mxz_coordinator_blueprint](https://github.com/mikepell007/mxz_coordinator_blueprint). No blueprint code is used.
- [@csingley](https://github.com/csingley) (Chris Singley): own-remote rooms, safety priority, the monotonic mode-change wait, uneven drift, dual setpoint, lost-head votes, votes only while running, and comfort priority. Lost-head votes adapt his MIT-licensed [ha-climate-zone-sequencer](https://github.com/csingley/ha-climate-zone-sequencer); see [NOTICE](NOTICE).

## License

[MIT](LICENSE).

---

*Not affiliated with, endorsed by, or associated with Mitsubishi Electric Corporation or
Tesla, Inc. Their names and marks belong to their owners and are used here for
identification and comparison only.*
