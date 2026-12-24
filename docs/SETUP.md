# Setup, Reconfigure, and removal

The [README](../README.md#quick-start) has the quick start. This page has every step,
screenshot, and error.

- [Requirements](#requirements)
- [Install](#install)
- [Set up your outdoor unit](#set-up-your-outdoor-unit) ·
  [If setup stops or warns](#if-setup-stops-or-warns)
- [Reconfigure heads, rooms, and sensors](#reconfigure-heads-rooms-and-sensors)
- [Remove the integration](#remove-the-integration)

**About the screenshots.** They show invented heads (Studio, Loft, Den) and invented
sensors on a test instance, with Home Assistant 2026.9.4 in its light theme. Some were
taken with MXZ 3.22.0b1 and the rest after 3.22.0. Configure's Comfort and Fan and idle
pages changed after 3.24.0b1 and were retaken then. Configure's menu and room page changed
after that and were retaken after 3.24.0b9. In the room page screenshot, Studio's head is a
simulated ESPHome head made for the purpose, because Leave the head on at target is offered
only for an ESPHome head. Some of the other screenshots are older than their pages: Fan and
idle has gained help text since its screenshot, and Away and setpoint limits has gained the
Away drift field. The errors and warnings below also use Home Assistant helpers made for
the purpose: a Generic thermostat that only heats (Guest heater), a template sensor that
reports its unit as `C` (Garage probe), and one that is unavailable (Porch temperature).
The dashboard and the Configure menu were also taken in the dark theme: the README shows
the one that matches your GitHub theme, and the [Configure](CONFIGURATION.md) page shows
the dark menu.

## Requirements

| You need | Details |
| --- | --- |
| Home Assistant | **2024.12.0 or newer**. |
| Heads | **2–8 heads on one outdoor unit.** Add a separate coordinator entry for each outdoor unit. With **Generic heads (beta)** on, one head is allowed (see [Generic heads (beta)](FEATURES.md#generic-heads-beta)). |
| Head modes | Each selected `climate` entity must advertise `heat`, `cool`, and a common idle action. |
| Idle action support | `fan_only` needs `fan_only`; `off` needs `off`; `off_after_dry` needs both. |
| Fan control | The advertised fan-mode feature. **Fan auto** requires the exact `auto` token. |
| Room sensors | A separate temperature `sensor` entity for each room. The picker uses device class **temperature**. |

A head's own temperature sensor can be selected. On a real install, it read warmer than
the occupied room while idle; placement and firmware can differ.

**What it's built for and tried on.** MXZ is built against
[echavet/MitsubishiCN105ESPHome](https://github.com/echavet/MitsubishiCN105ESPHome).
Earlier releases have field experience on two- and three-zone hardware, with six-zone and
multiple-outdoor-unit reports. Other climate integrations, including Kumo Cloud and
MELCloud, remain unvalidated here. Compatible advertised features alone do not prove
equivalent timing or hardware behavior.

**Out of scope:** simultaneous heat/cool and branch-box VRF.

## Install

HACS became part of Home Assistant 2026.11 as the Marketplace. These steps are for 2026.11
or newer. On an older version, follow
[Before Home Assistant 2026.11 (HACS)](#before-home-assistant-202611-hacs).

1. Go to **Settings → Marketplace** and search for **MXZ Coordinator**. You can also
   [open it in the Marketplace directly](https://my.home-assistant.io/redirect/marketplace_repository/?owner=dkpnw&repository=ha-mxz-coordinator&category=integration).
   The first time you open the Marketplace it shows a notice. Read it and select
   **I understand the risks and agree**; until you do, the Marketplace can't install anything.
2. Open **MXZ Coordinator** and select **Install**. Check the version shown in the dialog,
   then select **Install**.
3. MXZ's setup opens when the install finishes. If you close it, open **Settings → Devices &
   services → Add integration → MXZ Coordinator**. If Home Assistant needs a restart first,
   a repair in **Settings → System → Repairs** says so and can restart it for you.
4. Complete the setup below. Installation alone does not enable control.

**Without the Marketplace or HACS:** copy the release's `custom_components/mxz_coordinator`
directory into Home Assistant's `custom_components` directory, restart, then add the
integration.

**Coming from the YAML package?** The shipped
[YAML package](../packages/mxz_coordinator.yaml) is a separate legacy option. To move from
it, follow [Migration](MIGRATION.md#moving-from-the-yaml-package). Stop its automations
before letting the integration control the same heads.

### Before Home Assistant 2026.11 (HACS)

1. Open **HACS**, search for **MXZ Coordinator**, and select **Download**. You can also
   [open it in HACS directly](https://my.home-assistant.io/redirect/hacs_repository/?owner=dkpnw&repository=ha-mxz-coordinator&category=integration).
2. Restart Home Assistant to load the integration.
3. Open **Settings → Devices & services → Add integration → MXZ Coordinator**.
4. Complete the setup below. Installation alone does not enable control.

## Set up your outdoor unit

Setup has four steps. Only **Save and finish** creates the entry.

1. **Heads.** Select every head on this outdoor unit once, in priority order. Position 1
   wins a heat-versus-cool standoff. Give the outdoor unit an optional name and choose an
   optional drift-alert notification service (**Notify on drift**). The outdoor-unit name
   labels the entry; it does not form entity IDs. Leave **Generic heads (beta)** off for
   Mitsubishi heads; it is for other brands' units
   ([Generic heads (beta)](FEATURES.md#generic-heads-beta)).
2. **Rooms.** Check each pre-filled **Room N name**. Use distinct, non-empty names;
   comparison ignores case. These names label the room entities.
3. **Room temperature sensors.** Pick a sensor for each room. Two rooms can use the same
   one ([One sensor for several heads](#one-sensor-for-several-heads)). Check the
   room/head mapping and the displayed reading. Vane and airflow entities are detected from the head's
   device when matching registry records exist. Missing records or no matching device
   leave those optional controls unset; edit them later in Configure.
4. **Check this before you save.** Read each priority, head, and sensor line, then
   choose:
   - **Save and finish** when it is right.
   - **Change advanced settings** to tune comfort on the same pages Configure uses, then
     **Back to summary**.
   - **Go back to heads and rooms** to correct the mapping.

A sensor's reading and its age on the summary are information only. Heads,
ownership, sensors, and the chosen idle action are checked again at the final save, so a
change while the summary is open can send you back to correct it.

<table>
<tr>
<td width="50%"><img src="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/mxz-setup-heads.png" alt="Setup heads step with Studio, Loft, and Den heads in priority order, the outdoor unit named Upstairs outdoor unit, an empty Notify on drift picker, and Generic heads (beta) off."></td>
<td width="50%"><img src="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/mxz-setup-rooms.png" alt="Rooms step listing the three heads by priority, with Room 1 to 3 named Studio, Loft, and Den."></td>
</tr>
<tr>
<td>1. Heads: three heads in priority order and an outdoor-unit name.</td>
<td>2. Rooms: each name is pre-filled from its head's name; here they are edited to Studio, Loft, and Den.</td>
</tr>
<tr>
<td><img src="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/mxz-setup-sensors.png" alt="Room temperature sensors step listing Studio, Loft, and Den with their heads, and Studio, Loft, and Den temperature picked."></td>
<td><img src="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/mxz-setup-summary.png" alt="Check this before you save: the outdoor unit and drift alerts, then each room's priority, head, sensor with its reading and age, a cadence of maximum age 360 min, and a 45 °F freeze floor; default comfort settings for °F with Idle off_after_dry; what turning it on does; then Save and finish, Change advanced settings, and Go back to heads and rooms."></td>
</tr>
<tr>
<td>3. Sensors: each room with its head, and one temperature sensor picked per room, before submit.</td>
<td>4. Summary: each room's priority, head, sensor, reading, and cadence, then the three choices.</td>
</tr>
</table>

The summary shows each new room's 6-hour freshness limit and 45 °F (7 °C) freeze floor.
Both can be changed or cleared later on the room's page in [Configure](CONFIGURATION.md).

**Advanced settings are optional.**

- Skip them and MXZ uses defaults for your HA temperature unit.
- **Change advanced settings** opens a menu of the Comfort, Fan and idle, Seasons, Away
  and setpoint limits, and Standby hold pages, pre-filled with those defaults.
- Submitting a page keeps its answers and returns to that menu. Nothing is saved until
  **Save and finish**.
- If the selected heads cannot all use the default Dry the coil (fan only), then off idle action (it needs
  both `fan_only` and `off`), **Save and finish** opens Fan and idle so you can choose a
  supported alternative. It does not silently replace that default.

<img src="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/mxz-setup-advanced-menu.png" width="420" alt="Advanced settings menu headed All optional. You can change these later with Configure: Comfort, Fan and idle, Seasons, Away and setpoint limits, and Standby hold, each with a subtitle, then Back to summary.">

The advanced settings menu: [Configure](CONFIGURATION.md)'s pages without Rooms, and
**Back to summary** instead.

After **Save and finish**, Home Assistant shows its own device **Name and assign** step.

<img src="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/mxz-setup-complete.png" width="420" alt="Home Assistant's Name and assign step for the new device, Multi-zone mini-split coordinator with the MXZ dial icon: Device name MXZ Coordinator, an empty Area, and Skip and finish.">

**Then turn it on.** New room enables and Coordinator enable start off.

1. Open the integration's device page.
2. Set the room targets.
3. Enable the rooms you want to coordinate.
4. Turn on **Coordinator enable**.

Expose the per-room thermostats to HomeKit/Google, or use them in HA. Avoid exposing a
second raw-head control for the same room.

### One sensor for several heads

Two heads in one space, such as two wall units run from one thermostat, can both use
that thermostat's sensor. Add each head as its own room and pick the same sensor for
both. The summary names each shared sensor and the rooms that use it.

Each head keeps its own room, with its own target, enable switch, Fan auto switch,
freshness limit, freeze floor, and door/window pause. To run both heads to one
temperature, give both rooms the same target. Rooms on one sensor read the same
temperature, so targets that need opposite modes put them in a standoff, settled like
any other ([How MXZ decides](HOW-IT-WORKS.md#how-mxz-decides)): by default the room
higher in the priority order picks the mode and the other waits. Each room judges the
sensor by its own freshness limit, so two rooms with different limits can show different
sensor health.

### If setup stops or warns

| What you see | What to do; what MXZ saves |
| --- | --- |
| A missing head or unknown capabilities | Let the head integration load and publish its modes. Unknown support blocks saving. |
| A head lacks heat/cool, or there is no common idle action | Choose compatible heads. Setup does not invent a mode. |
| A head belongs to another entry | Reconfigure that entry first. Setup names the conflict and saves nothing. |
| A head is reserved by an open flow | Finish or cancel that setup/Reconfigure flow. Reservations have no timeout; HA restart clears an abandoned in-memory flow. |
| Duplicate heads or room names, or an empty room name | Correct the selection/name. Setup keeps you on that step. |
| A sensor has no HA state, or its unit cannot convert | Pick an existing temperature sensor with a supported unit. Saving is blocked. |
| A sensor is `unknown`, `unavailable`, non-numeric, or non-finite | You may finish setup. The summary warns; that room makes no automatic demand until its reading is valid. |
| A sensor's unit attribute is absent or `null` | MXZ reads it in HA's system unit. Verify that interpretation. Celsius, Fahrenheit, and kelvin convert to the system unit. An empty string (`""`), another unsupported string, or a non-string unit is invalid and blocks saving. |

<details>
<summary>Screenshots of setup errors and warnings</summary>

<table>
<tr>
<td width="50%"><img src="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/mxz-setup-error-capability.png" alt="Heads step with Studio head and Guest heater picked, and the error: these heads do not advertise both heat and cool in Home Assistant: climate.guest_heater."></td>
<td width="50%"><img src="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/mxz-setup-error-already-configured.png" alt="Heads step with Studio head and Loft head picked for Downstairs outdoor unit, and the error: climate.studio_head and climate.loft_head are already assigned to another MXZ Coordinator entry."></td>
</tr>
<tr>
<td>A heater that offers only heat and off is rejected because it lacks cool.</td>
<td>The heads belong to another entry. The error names them, and the heads step stays open.</td>
</tr>
<tr>
<td><img src="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/mxz-setup-error-reserved.png" alt="Heads step with Den head and Studio head picked, and the error: climate.den_head and climate.studio_head are selected in another open MXZ Coordinator dialog; finish or cancel that dialog, or restart Home Assistant, then try again."></td>
<td><img src="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/mxz-setup-error-duplicate-room.png" alt="Rooms step listing the three heads in priority order, Room 1 and Room 2 both named Studio and Room 3 Den, and the error: two rooms have the same name, Studio."></td>
</tr>
<tr>
<td>A head is reserved by another open setup dialog.</td>
<td>Two rooms have the same name.</td>
</tr>
<tr>
<td><img src="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/mxz-setup-error-sensor-unit.png" alt="Sensors step with Garage probe picked for Den. The room list says sensor.garage_probe is not reporting a number, and the error says MXZ Coordinator cannot read the temperature unit sensor.garage_probe reports."></td>
<td><img src="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/mxz-setup-summary-warning-unavailable.png" alt="Summary for Studio, Loft and Den: Den's sensor sensor.porch_temperature is unavailable, with the warning that the room makes no automatic demand until it reports a valid number. Each room shows a 360-minute cadence and a 45 °F freeze floor."></td>
</tr>
<tr>
<td>A sensor whose unit cannot be converted is blocked. This probe reports its unit as <code>C</code>, not <code>°C</code>.</td>
<td>An unavailable sensor is accepted. The summary warns that the room makes no automatic demand until it reads a valid number.</td>
</tr>
</table>

</details>

## Reconfigure heads, rooms, and sensors

Open **Settings → Devices & services → MXZ Coordinator → ⋮ → Reconfigure**. Use it to:

- add or remove heads, or change their priority;
- rename rooms or change their sensors;
- change the outdoor-unit title and the drift-alert service.

It follows heads → rooms → sensors → summary, pre-filled from the entry. Select **Save
and finish** to apply it. Comfort and sensor-freshness settings stay in
[Configure](CONFIGURATION.md).

<table>
<tr>
<td width="50%"><img src="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/mxz-reconfigure-heads.png" alt="Reconfigure heads step with Den head and Studio head in priority order and the outdoor unit still named Upstairs outdoor unit."></td>
<td width="50%"><img src="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/mxz-reconfigure-rooms.png" alt="Room names step listing climate.den_head and climate.studio_head in the new priority order, pre-filled with Den head for the new room and Studio for the kept one."></td>
</tr>
<tr>
<td>Heads: Den added at priority 1, Studio moved from 1 to 2, Loft dropped.</td>
<td>Room names in the new priority order. A new room starts with its head's name; here it was renamed Den before Submit. An empty box uses the head's own name.</td>
</tr>
<tr>
<td><img src="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/mxz-reconfigure-sensors.png" alt="Reconfigure sensors step: Studio keeps sensor.studio_temperature, listed with its reading; Den temperature picked for the new room."></td>
<td><img src="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/mxz-reconfigure-summary.png" alt="Reconfigure summary: Den at priority 1 with sensor.den_temperature; Studio at priority 2, moved from priority 1 with its name, sensor, vane wiring, target, drift, enable and fan hold; climate.loft_head removed with its room's entities; and that comfort settings live in Configure."></td>
</tr>
<tr>
<td>Sensors: kept rooms show their current sensors; Den temperature is picked for the new room.</td>
<td>Summary: Studio's move with its settings, Loft's removal, and a pointer to Configure for comfort settings. Only <b>Save and finish</b> and <b>Go back to heads and rooms</b> are offered.</td>
</tr>
</table>

**What carries over**

- For a kept head, submitted room names and sensors replace the old ones. Vane wiring and
  other stored room fields are retained.
- Reordering saves the new priority order and changes no entity. Each room has a permanent
  id, so its entity IDs, unique IDs, target/enable/drift/fan-hold settings and registry
  customizations stay with it.
- Plan attributes such as `primary_demand` and `zones[0]` follow priority, so check any
  slot-based automation after a reorder.
- A removed room's records are pruned on setup, and its id is not given to another room. A
  newly added room starts disabled, with new entities under a new id.

**Room names**

- Clear a room name to use the head's current name. Duplicate names are still rejected.
- An entity name you set in HA takes precedence over the room label.
- Renaming a head alone does not update a saved room name.
- A room rename does not change its entity ID.

**If the idle action no longer fits.** Reconfigure checks the entry's saved idle action
against the submitted heads. If it is incompatible, change **When a room reaches target**
(Configure → Fan and idle) while the current heads still support that choice, or select
compatible heads and retry.

**Overlapping entries.** Existing overlapping entries may keep or remove heads they
already stored; they cannot expand that overlap. Another open flow can still reserve
those heads. MXZ does not repair or disable the other entry for you.

**Reloads.** A save that changes entry data, title, or identity triggers one reload. A
save that leaves them unchanged triggers none. Reload rebuilds the coordinator and
restarts sensor-health observation. Reconfigure finishes by closing the flow after a
successful save with MXZ's own completion text.

<img src="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/mxz-reconfigure-complete.png" width="420" alt="MXZ Coordinator dialog reading Reconfiguration was successful. with a Close button.">

## Remove the integration

1. Delete the entry through **Settings → Devices & services → MXZ Coordinator → ⋮ →
   Delete**.
2. Then uninstall it: in **Settings → Marketplace**, open **MXZ Coordinator**, select the
   ⋮ menu in the upper-right corner, then **Uninstall**. Before Home Assistant 2026.11,
   remove its download from HACS instead. Removing files first leaves a broken entry.

The shared `recompute` and `step_target` actions are removed after the last loaded entry is
gone. Heads retain
their last commanded state; use their controls if they remain parked.

**Correcting a room?** Prefer Reconfigure to delete/re-add: old HA restore-cache values
can linger, and MXZ filters records from before the new entry's creation.
