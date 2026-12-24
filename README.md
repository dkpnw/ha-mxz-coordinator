<p align="center">
  <img src="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/docs/readme-banner.png" width="400" alt="MXZ Coordinator wordmark on a light card: a dial running cool blue on the left to warm orange on the right, two wall heads on the ring, outdoor unit at the hub.">
</p>

<p align="center"><b>Tesla-style Auto for your Mitsubishi multi-split.</b><br>
Set a temperature in each room and forget it. Like a Tesla's climate Auto, MXZ picks heat or cool and runs the fan for you.</p>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/demo-stock-vs-mxz-dark.gif">
  <img src="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/demo-stock-vs-mxz-light.gif" alt="Test install with simulated heads and rooms, sped up 10 times. Two rows start the same: Loft and Den at their 70 °F targets, and Studio at 76 °F. Stock: Studio's head, set to cool, waits in standby while the other two heads sit in heat, and Studio still reads 76 °F at the end. MXZ Coordinator: the shared mode changes from heat to cool, Studio's fan steps down from high to quiet as the room cools to 70 °F, and its head ends on fan only, drying the coil, while the other two heads stay off.">
</picture>

**[Try it yourself in the simulator](https://dkpnw.github.io/ha-mxz-coordinator/simulator/)** in your browser, or [run it from your own copy](docs/simulator/README.md#run-it-from-your-own-copy).

<sub>Test install with simulated heads and rooms, sped up 10×. A running head moves its room 1 °F a minute. The top row follows one rule from Mitsubishi's manual for heads that share an outdoor unit: "the unit selected last goes into standby mode." The bottom row is MXZ Coordinator at its default settings. Neither row measures real equipment. [What stock AUTO does, with sources](docs/HOW-IT-WORKS.md#the-problem-in-detail). [More scenarios](docs/HOW-IT-WORKS.md#more-scenarios).</sub>

<p align="center">
  <a href="https://my.home-assistant.io/redirect/marketplace_repository/?owner=dkpnw&repository=ha-mxz-coordinator&category=integration"><img src="https://my.home-assistant.io/badges/marketplace_repository.svg" alt="Open this repository in the Home Assistant Marketplace (2026.11 or newer)."></a>
  <a href="https://my.home-assistant.io/redirect/config_flow_start/?domain=mxz_coordinator"><img src="https://my.home-assistant.io/badges/config_flow_start.svg" alt="Start setting up MXZ Coordinator."></a>
</p>

<p align="center">
  <a href="https://github.com/dkpnw/ha-mxz-coordinator/releases/latest"><img src="https://img.shields.io/github/v/release/dkpnw/ha-mxz-coordinator" alt="Latest release"></a>
  <a href="https://github.com/dkpnw/ha-mxz-coordinator#quick-start"><img src="https://img.shields.io/badge/Home%20Assistant-2024.12%2B-41BDF5" alt="Home Assistant 2024.12 or newer"></a>
  <a href="https://github.com/dkpnw/ha-mxz-coordinator/actions/workflows/ci.yml?query=branch%3Amain"><img src="https://img.shields.io/github/actions/workflow/status/dkpnw/ha-mxz-coordinator/ci.yml?branch=main&label=CI" alt="CI status on main"></a>
</p>

<a id="what-mxz-does-for-you"></a><a id="the-problem-stock-auto-starves-rooms"></a>

## What it does

- **MXZ picks heat or cool** for the whole system and never asks a head for its own AUTO.
- **A room that is done steps aside,** so the outdoor unit serves the room that still
  needs it.
- **It decides on the room sensor you choose,** not the thermistor in the head.
- **Each room gets one thermostat** for Home Assistant, Apple Home, or Google Home.

One outdoor unit still runs one mode at a time: rooms that want opposite modes take turns
in the order you rank them. [How it works](docs/HOW-IT-WORKS.md) walks through each
decision and compares MXZ with stock AUTO.

> Shared as-is; support is best-effort. Automated checks run against simulated heads and sensors.
> They establish software behavior, not physical performance on your equipment.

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

### Cloud heads (beta)

Opt-in for each room: setup suggests **Cloud (beta)** for a `melcloud`, `kumo_cloud` or
`kumo` head. Read [Cloud heads (beta)](docs/FEATURES.md#cloud-heads-beta) first, and please
[report how it went](https://github.com/dkpnw/ha-mxz-coordinator/issues/new?template=cloud_beta_report.yml).

### Generic heads (beta)

For any other `climate` entity that offers `heat` and `cool`, turn on
**Generic heads (beta)** on setup's first page. No user has reported one yet
([tested by users](docs/FEATURES.md#tested-by-users)). Read
[Generic heads (beta)](docs/FEATURES.md#generic-heads-beta) first, and please
[send a generic head report](https://github.com/dkpnw/ha-mxz-coordinator/issues/new?template=generic-head-report.yml),
good or bad.

<a id="before-you-install"></a><a id="install"></a><a id="set-up-your-outdoor-unit"></a><a id="if-setup-stops-or-warns"></a><a id="reconfigure-heads-rooms-and-sensors"></a>

## Quick start

HACS became the Marketplace in Home Assistant 2026.11. On an older version, install with
[the HACS steps](docs/SETUP.md#before-home-assistant-202611-hacs) instead of steps 1 to 3.

You need Home Assistant 2024.12.0 or newer, 2 to 8 heads on one outdoor unit (one entry
per outdoor unit), a `climate` entity for each head that offers heat, cool, and an idle
mode, and a temperature sensor in each room.

1. Go to **Settings → Marketplace** and search for **MXZ Coordinator**. The first time, the
   Marketplace shows a notice: read it and select **I understand the risks and agree**.
2. Open **MXZ Coordinator**, select **Install**, then select **Install** in the dialog.
3. MXZ's setup opens when the install finishes. If you close it, open **Settings → Devices &
   services → Add integration → MXZ Coordinator**.
4. **Heads.** Select every head on this outdoor unit, in priority order. Position 1 wins
   when rooms want opposite modes.
5. **Rooms and sensors.** Check each room name, then pick one temperature sensor per
   room.
6. Read the summary, then select **Save and finish**.
7. On the device page, set each room's target, turn on the rooms, then turn on
   **Coordinator enable**. MXZ commands nothing until you do.

[Setup in detail](docs/SETUP.md) has a screenshot of every step, what each error means,
installing by hand, and Reconfigure. Coming from the YAML package? Stop its automations
first, then follow [Migration](docs/MIGRATION.md#moving-from-the-yaml-package).

<a id="everyday-control"></a><a id="who-drives-the-fan"></a><a id="how-a-satisfied-head-idles"></a>

## Everyday use

- **Change a temperature** on the room's thermostat or with the head's own remote. Leave
  the mode on Heat/Cool. Expose the room's MXZ thermostat to Apple or Google, not the head
  itself.
- **Turn a room off** on its thermostat. Off stops normal heating and cooling. Freeze
  protection stays on: a room below its
  [freeze floor](docs/FEATURES.md#freeze-floor-and-overheat-ceiling) is still heated. A
  new room starts with a 45 °F / 7 °C floor, and a room set up before 3.16.0 has none until
  you enter one. The floor doesn't run while **Coordinator enable** is off, and it needs a
  usable reading from the room's sensor
  ([when it does not act](docs/FEATURES.md#when-it-does-not-act-fail-safe)).
- **Pick a fan speed** and MXZ holds it until you turn the room's **Fan auto** switch on.
- **Going away?** Turn on **Eco idle**. By default, heating starts below 50 °F (10 °C)
  and cooling starts above 78 °F (26 °C).
- **Want the heads back?** Turn off **Coordinator enable**. Each head keeps its last state
  and answers to its own controls.

The [feature guide](docs/FEATURES.md#everyday-control) covers every control.

<a id="if-something-looks-wrong"></a><a id="diagnose-a-room-that-is-waiting"></a><a id="faq-and-troubleshooting"></a><a id="faq-waiting"></a>

## Troubleshooting

[Troubleshooting and FAQ](docs/TROUBLESHOOTING.md) answers the common questions and says
what every plan attribute means. Ask in
[GitHub Discussions](https://github.com/dkpnw/ha-mxz-coordinator/discussions) and report
bugs in [issues](https://github.com/dkpnw/ha-mxz-coordinator/issues). Everyone taking part
follows the [Code of Conduct](CODE_OF_CONDUCT.md).

### Repair issues

MXZ raises a repair issue in **Settings → System → Repairs** when a head, a room sensor, or
another entity it was set up with has been gone for 15 minutes. An issue only informs you,
and clears when the fault does.
[What each issue means](docs/TROUBLESHOOTING.md#repair-issues).

### Download diagnostics for a bug report

While the problem is happening, go to **Settings → Devices & services → MXZ Coordinator**,
open the entry's ⋮ menu, and choose **Download diagnostics**. Secrets are removed, but room
names and entity IDs are kept, so read the file before you post it
([what it holds](docs/TROUBLESHOOTING.md#download-diagnostics-for-a-bug-report)).

<a id="whats-new"></a><a id="whats-new-in-3220"></a><a id="whats-new-in-3210"></a><a id="whats-new-in-3200"></a><a id="whats-new-in-3190"></a><a id="whats-new-in-3180"></a><a id="whats-new-in-3170"></a><a id="whats-new-in-3160"></a><a id="whats-new-in-3150"></a><a id="whats-new-in-3130"></a><a id="whats-new-in-3120"></a><a id="whats-new-in-3111"></a>

## What's new in 3.23.0

**One sensor for several heads.** Two heads in one space can follow one thermostat's
sensor, and each stays its own room
([One sensor for several heads](docs/SETUP.md#one-sensor-for-several-heads)).

**A crash keeps your recent changes.** MXZ saves each room's state at once, so a crash or
power cut no longer takes back a target, fan speed or switch changed shortly before it.
A power cut in the short moment before the save can still lose the newest one. Upgrading
needs nothing from you
([Migration](docs/MIGRATION.md#each-rooms-state-is-kept-in-one-store-3230)).

The [changelog](CHANGELOG.md) has the fixes and earlier releases. Upgrading from 3.3.0 or
earlier? Read [Migration](docs/MIGRATION.md#upgrading-to-340) first.

<a id="optional-extras"></a><a id="uneven-drift"></a><a id="per-room-uneven-drift"></a><a id="give-a-room-separate-heat-and-cool-setpoints-dual-setpoint"></a><a id="run-one-room-from-its-own-remote"></a><a id="safety-priority"></a><a id="when-a-head-goes-unavailable"></a><a id="freeze-floor-and-overheat-ceiling"></a><a id="dashboard-cards"></a><a id="configure-comfort-and-sensor-settings"></a><a id="saving-rules-warnings-and-clearing-fields"></a><a id="choose-a-sensor-freshness-contract"></a><a id="best-practice-give-the-firmware-your-room-sensor-too"></a><a id="developer-setup-and-tested-support"></a>

## Tune it

The defaults are meant to need no tuning. To change one, open **Settings → Devices &
services → MXZ Coordinator → Configure**.
[Configuration](docs/CONFIGURATION.md#every-setting-and-its-default) lists every setting
with its default in °F and °C.

## Documentation

[Setup](docs/SETUP.md) ·
[Configuration](docs/CONFIGURATION.md) ·
[Features](docs/FEATURES.md) ·
[How it works](docs/HOW-IT-WORKS.md) ·
[Troubleshooting and FAQ](docs/TROUBLESHOOTING.md) ·
[Entity map](docs/ENTITY-MAP.md) ·
[Migration](docs/MIGRATION.md) ·
[Changelog](CHANGELOG.md) ·
[Credits](docs/CREDITS.md) ·
[Contributing](CONTRIBUTING.md) ·
[Developer setup](docs/DEVELOPMENT.md)

<a id="removing"></a>

## Remove the integration

1. Delete the entry: **Settings → Devices & services → MXZ Coordinator → ⋮ → Delete**.
2. Then uninstall it: in **Settings → Marketplace**, open **MXZ Coordinator**, select the
   ⋮ menu, then **Uninstall**. Before Home Assistant 2026.11, remove its download from HACS
   instead. Removing files first leaves a broken entry.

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
