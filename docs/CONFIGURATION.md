# Configuration

Open **Settings → Devices & services → MXZ Coordinator → Configure**. Configure opens on
a menu of six pages. Some settings sit in a collapsed section on their page. Heads,
rooms, and sensors are changed in [Reconfigure](SETUP.md#reconfigure-heads-rooms-and-sensors)
instead.

- [Every setting and its default](#every-setting-and-its-default)
- [How saving works](#how-saving-works)
- [Saving rules, warnings, and clearing fields](#saving-rules-warnings-and-clearing-fields)
- [Choose a sensor freshness contract](#choose-a-sensor-freshness-contract)

## Every setting and its default

Defaults follow your Home Assistant temperature unit. Blank optional settings store
nothing and leave today's behavior unchanged.

| Page | Setting | Default (°F / °C) | What it does |
| --- | --- | --- | --- |
| **Comfort** | Allowed drift | 1 / 0.5 (range 0.5–5 / 0.25–2.5) | How far a satisfied room drifts before it runs again. A room's own drift number can override it. |
| | Mode switch threshold | 3 / 1.5 | How far off target a room must be to vote to flip the shared mode. |
| | Resting mode | Last used | Last used, Cool, or Heat: the shared mode when no room is calling. |
| | Accept changes made at the head | on | A setpoint or off set at a head, with its remote or its own app, is adopted by its room once it has held for about 5 seconds, and turning a head on to heat or cool turns its room on. MXZ still picks heat or cool. Turn it off here to make MXZ the only writer. An entry with no stored value has it on. See [Accept changes made at the head](FEATURES.md#accept-changes-made-at-the-head). |
| | *Advanced:* Minimum time between mode switches | 600 seconds | Minimum dwell between shared heat/cool changes. |
| | *Advanced:* Longest wait for a running room | blank = 30 minutes (range 0–240; 0 = no wait) | How long a call for the other mode waits for a room that is running to its target. See [Finish the run first](FEATURES.md#finish-the-run-first). |
| | *Advanced:* Cut in this far from target | blank = twice the Mode switch threshold (6 / 3) | A room at least this far from its own target doesn't wait for a running room. With a Mode switch threshold of 0, blank means 0 and no call waits. |
| | *Advanced:* Let it get cooler by / Let it get warmer by | blank (range 0.5–5 / 0.25–2.5) | [Uneven drift](FEATURES.md#uneven-drift): how far below target before heating, and above before cooling. |
| | *Advanced:* Keep a lost head's vote for | blank = 30 minutes (range 1–240) | [When a head goes unavailable](FEATURES.md#when-a-head-goes-unavailable). |
| | *Advanced:* Comfort priority stale limit | blank = 12 hours (range 0–168; 0 = no limit) | How long an on/off Comfort priority entity may stay `on` before it stops counting. Never applies to number entities. See [Comfort priority](FEATURES.md#comfort-priority). |
| **Fan and idle** | Fan boost | on | The automatic fan ladder: faster when far off target, slower near it. A manual hold takes precedence. See [Who drives the fan](FEATURES.md#who-drives-the-fan). |
| | Fan boost top speed | `high` | The fastest speed fan boost runs a head. On a head with numbered speeds it is the speed at the same place (on `1` to `5`, `medium` is `3`); on a head without it, the speed below it. A room's own **Fastest boost speed** replaces it for that room. See [Fan speeds each head gets](FEATURES.md#fan-speeds-each-head-gets). |
| | When a room reaches target | Dry the coil (fan only), then off (upgraded entries that never chose keep Fan only) | Fan only, Off, or Dry the coil (fan only), then off (called Off after drying before 3.15.0; not the heads' Dry mode). Choices depend on common head support. A room with Leave the head on at target keeps its head on instead, and still uses this choice when MXZ parks it. See [How a satisfied head idles](FEATURES.md#how-a-satisfied-head-idles). |
| | Coil drying time | 10 minutes | How long Dry the coil (fan only), then off runs the fan after cooling, or after a head leaves its own Dry mode in a room with Allow Dry mode on. |
| **Seasons** | Weather source | none | A weather entity's daily forecast, or an outdoor temperature sensor, that drives the seasonal lockouts. |
| | Lock out heat when the high is at least | 68 / 20 | |
| | Lock out cool when the high is at most | 50 / 10 | |
| | *Safety overrides:* Heat anyway below | 58 / 14 | A locked-out heat still runs for a room below this. |
| | *Safety overrides:* Cool anyway above | 80 / 27 | A locked-out cool still runs for a room above this. |
| **Away and setpoint limits** | Away low limit | 50 / 10 | With eco on, or under an `eco` standby hold, heating starts below this temperature. Keep the equipment's own safeguards. |
| | Away high limit | 78 / 26 | With eco on, or under an `eco` standby hold, cooling starts above this temperature. |
| | Away drift | blank (range 0.5–5 / 0.25–2.5) | How far back inside the limits the room gets before MXZ turns the head off, up to the midpoint. Leave blank for each room's usual drift, including separate values for each side. Set one value for all rooms and both directions. |
| | *Head setpoint range:* Lowest setpoint / Highest setpoint | 59 / 15 and 88 / 31 | The head's allowed range. Commands are also bounded by usable head limits. A value off a room's step limits its targets to the step just inside it: 59.5 / 78.5 give 60 / 78 on a whole-°F room, and 16.3 / 30.7 give 16.5 / 30.5 in °C. |
| **Standby hold** | Hold signal | none | An external signal that holds enabled coordination. Missing, `unknown`, or `unavailable` input releases the hold. |
| | Active state | `on` | The signal state that means "hold". Many grid sensors read `off` when the grid is down. |
| | During a hold | `eco` | `eco`, `off`, or `fan_only`. |
| **Rooms** (one page per room, in priority order, titled by the room's name) | Allow Dry mode | off | Shown only for a head that lists `dry`. On: while the room is enabled, a head someone puts in Dry stays there and votes cool. Stored as `allow_dry: true` only when on; a room page that doesn't show it leaves what is stored alone. See [Allow Dry mode](FEATURES.md#allow-dry-mode). |
| | *When this room reaches target:* Leave the head on at target (beta) | off | Shown only for an ESPHome head that takes one setpoint (not a low and high pair) and reports what it is doing (`hvac_action`). On: when the room reaches its target, MXZ leaves the head on in heat or cool at the target instead of parking it, and the head's own thermostat holds the room, so a wall controller stays lit. MXZ still parks the head in some cases, cooling is not measured yet, and two heads on one wall controller need it on for both or neither: see [Leave the head on at target (beta)](FEATURES.md#leave-the-head-on-at-target-beta). Stored as `leave_alone: true` only when on; a room page that doesn't show it leaves what is stored alone. |
| | *Head and wiring:* Head type | Local | Local, Cloud (beta) for a head behind a cloud integration, or Generic (beta) for any other unit that offers heat and cool. Only setup suggests Cloud (beta), for a `melcloud`, `kumo_cloud` or `kumo` head; nothing ever suggests Generic (beta). This page shows Local until you choose another type here. An ESPHome head is always local, so the room page does not show Head type for it. An entry with one head keeps it Generic (beta). See [Cloud heads (beta)](FEATURES.md#cloud-heads-beta) and [Generic heads (beta)](FEATURES.md#generic-heads-beta). |
| | *Head and wiring:* Airflow sensor, Vertical vane, Horizontal vane | detected at setup | Correct detection, select another entity, or clear a field to remove that optional wiring. |
| | *Priority:* Safety priority sensor | none | See [Safety priority](FEATURES.md#safety-priority). |
| | *Priority:* Comfort priority | none | An on/off entity (`binary_sensor`, `input_boolean`) or a number entity (`number`, `input_number`, numeric `sensor`). When rooms want opposite modes, a room whose entity is `on`, or has a higher number, goes ahead of rooms with less. Stored as `comfort_priority_entity` only when set; clearing it removes the key. See [Comfort priority](FEATURES.md#comfort-priority). |
| | *Own remote:* Let its own remote run it while disabled | off | See [Run one room from its own remote](FEATURES.md#run-one-room-from-its-own-remote). |
| | *Own remote:* While its own remote runs it, its vote counts | Whenever it is set to heat or cool | Or **Only while it is heating or cooling** (plus 10 minutes after it stops). Stored as `hands_off_vote_basis: action` only when chosen. See [Count its vote only while it runs](FEATURES.md#count-its-vote-only-while-it-runs). |
| | *Uneven drift:* Let it get cooler by / Let it get warmer by | blank | This room's own sides; see [Per-room uneven drift](FEATURES.md#per-room-uneven-drift). |
| | *Sensor freshness:* Report interval, Maximum age, Startup grace, Freshness evidence, Sample time attribute, Sample counter attribute | new room: Maximum age 360 min and Every update is a new reading, the rest empty; room from before 3.16.0: empty | See [Choose a sensor freshness contract](#choose-a-sensor-freshness-contract). |
| | *Freeze floor and overheat ceiling:* Freeze floor / Overheat ceiling | new room: floor 45 °F / 7 °C, ceiling empty; room from before 3.16.0: empty (range 35–65 / 2–18 and 75–100 / 24–38) | See [Freeze floor and overheat ceiling](FEATURES.md#freeze-floor-and-overheat-ceiling). |
| | *Dual setpoint:* Use separate heat and cool setpoints | off | See [Dual setpoint](FEATURES.md#give-a-room-separate-heat-and-cool-setpoints-dual-setpoint). |
| | *Fan boost limits:* Slowest boost speed / Fastest boost speed | blank | Shown only for a head that lists a speed fan boost can run; each is a dropdown of that head's own speeds. Fan boost runs this room's head only between them. Blank: the head's slowest speed, and **Fan boost top speed**. A slowest speed faster than the fastest is refused; one above **Fan boost top speed** wins. A speed someone picks is held as always, even outside them, and the room thermostat still lists every speed. Stored as `fan_boost_min` / `fan_boost_max` only when set; a room page that doesn't show them leaves what is stored alone. See [Fan speeds each head gets](FEATURES.md#fan-speeds-each-head-gets). |
| | *Cloud or generic head (beta):* Setpoint drive offset | 2 / 1 (range 0–6 / 0–3) | While the room runs, its cloud head gets the target plus this in heat, minus it in cool. 0 sends the bare target. Left at the default, it follows your unit. A value you set is stored with the unit it was set in (`drive_offset_unit`), and after switching Home Assistant between °F and °C it is converted: 4 °F drives by 2.22 °C, and switching back gives 4 °F again. A converted value is held to the new unit's range (6 °F becomes 3 °C). MXZ reloads itself after a switch, so this applies at once. A value saved before this was stored has no unit, so it is read as a number in the unit in use, as before; save the room's page once to record its unit. |
| | *Cloud or generic head (beta):* Write interval | 60 seconds, 30 for a generic head (range 30–300) | At most one write to the cloud or generic head per this long; a newer change replaces the waiting one. |
| | *Cloud or generic head (beta):* Confirm wait | 90 seconds, 30 for a generic head (range 30–600) | After a write, how long MXZ waits for the head to report it before sending again. |
| | *Door/window pause:* Door/window sensor | none | One `binary_sensor` or one group of them; `on` is open. Stored as `opening_entity` only when set. See [Door/window pause](FEATURES.md#doorwindow-pause). |
| | *Door/window pause:* Pause this room while it is open | off | Stored as `opening_pause_enable: true` only when on, and acts only with a sensor set. |
| | *Door/window pause:* Open delay / Close delay | 60 / 120 seconds (range 0–1800 / 0–3600) | How long the sensor must read open before the room pauses, and closed before it resumes. Stored as `opening_open_delay` / `opening_close_delay` only when not the default. |
| | *Door/window pause:* Notify on pause and resume, Notify service for this room | off, blank | Notices at most one pause/resume pair per 10 minutes, through this service, else the integration's. Stored as `opening_notify: true` and `opening_notify_service` only when set. |

The outdoor-unit name and **Notify on drift** service are set in setup and Reconfigure.

## How saving works

- Submitting a page saves that page and shows **Options successfully saved.**; **Finish**
  closes the dialog. Open Configure again for the next page.
- A save merges the page's values into the existing options and reloads once. It never
  touches a setting on another page. Each setting is stored once: Configure settings in
  options, the rooms and **Notify on drift** in entry data (see
  [MIGRATION.md](MIGRATION.md#each-setting-is-stored-in-one-place-entry-v23-3230)).
- A save that leaves entry data and options unchanged needs no reload.
- A room page saved with only **Dual setpoint** turned on or off is applied without a
  reload; see
  [Dual setpoint](FEATURES.md#give-a-room-separate-heat-and-cool-setpoints-dual-setpoint).
- Units are shown in each number box: temperatures use your HA unit, the mode switch time
  is in seconds, and coil drying and freshness durations are in minutes.
- After switching Home Assistant between °F and °C, MXZ reloads itself, so its entities
  show the new unit straight away. A manual fan speed, the shared mode and the mode-change
  wait carry over as they do through any reload. These follow the switch:
  - **Temperatures convert**, rounded to the new unit's target step and held to its range
    where the setting has one: each room's target, Heat to and Cool to, Freeze floor and
    Overheat ceiling, the Lowest and Highest setpoint, the Away limits, and on Seasons, Lock
    out heat when the high is at least, Lock out cool when the high is at most, Heat anyway
    below and Cool anyway above. 59 °F becomes 15 °C, and Lock out cool when the high is at
    most 50 °F becomes 10 °C. Switching back gives 59 °F again. A half degree °C with no
    whole °F, such as 22.5 °C (72.5 °F), comes back one step off, at 23 °C, and then stays
    there. Two lockout temperatures half a degree °C apart can land on the same whole °F
    (12.5 and 13 °C are both 55 °F); **Needs attention** on the menu then names them.
  - **Differences only scale:** Allowed drift, Away drift, Mode switch threshold, Cut in this far from
    target, Let it get cooler by and Let it get warmer by on Comfort and in each room's
    Uneven drift section, a room's own drift (2 °F becomes 1.125 °C) and a set Setpoint
    drive offset. MXZ rounds Away drift, Comfort and Uneven drift values to 0.25 °F or 0.125 °C (a
    threshold of 3 °F becomes 1.625 °C). All but the threshold and Cut in this far from
    target are held to their range: an Allowed drift of 5 °F becomes 2.5 °C, and switching
    back gives 4.5 °F.
  - **A converted value is the same temperature, not the new unit's default.** A saved Heat
    anyway below of 58 °F becomes 14.5 °C, where a new °C entry would start at 14. A setting
    that was never saved has no number to convert, and uses the new unit's default.
  - **A switch MXZ has no record of converts nothing, so check Configure after it.** MXZ
    finds an entry's first switch from the unit saved with a room's target. A switch made
    before this version, or while Home Assistant was down with no such save to read, leaves
    these numbers as they read.

  A head changing its own unit changes nothing here: MXZ's numbers are in Home Assistant's
  unit, and Home Assistant converts for the head.

<table>
<tr>
<td width="50%"><picture><source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/mxz-configure-menu-dark.png"><img src="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/mxz-configure-menu-light.png" alt="Configure's Settings menu listing six pages, each with a subtitle: Comfort (Drift, mode switching, and resting mode), Fan and idle (Fan boost, and what a head does at target), Seasons (Weather-based heat and cool lockouts), Away and setpoint limits (Limits while Eco idle is on, and the heads' setpoint range), Standby hold (Pause the heads on a grid or load-shed signal), and Rooms (Per-room settings, such as the freeze floor, door/window pause, and dual setpoint)."></picture></td>
<td width="50%"><img src="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/mxz-configure-comfort-advanced.png" alt="Comfort page: Allowed drift 1 °F, Mode switch threshold 3 °F, Resting mode Last used (default), and Accept changes made at the head on, then the Advanced section open: Minimum time between mode switches 600 s, Longest wait for a running room blank (minutes), Cut in this far from target blank (°F), Let it get cooler by and Let it get warmer by blank, Keep a lost head's vote for blank (minutes), and Comfort priority stale limit blank (hours), then Submit."></td>
</tr>
<tr>
<td>The menu: one page per group of settings.</td>
<td>Comfort, with its <b>Advanced</b> section opened. A blank field uses its default: 30 minutes for <b>Longest wait for a running room</b> and <b>Keep a lost head's vote for</b>, twice the Mode switch threshold for <b>Cut in this far from target</b>, Allowed drift for <b>Let it get cooler by</b> and <b>Let it get warmer by</b>, and 12 hours for <b>Comfort priority stale limit</b>.</td>
</tr>
<tr>
<td><img src="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/mxz-configure-needs-attention.png" alt="Settings menu headed by Needs attention: the saved lowest setpoint is above the highest setpoint. Open Away and setpoint limits to fix it. The six pages follow, each with a subtitle."></td>
<td><img src="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/mxz-configure-room.png" alt="Room page titled Studio: a note that vane and airflow entities were found automatically at setup, Allow Dry mode off with its description, then the When this room reaches target section open with Leave the head on at target (beta) off, its description and the link When MXZ still parks the head, and other details, and collapsed Head and wiring, Priority, Own remote, Uneven drift, Sensor freshness, Freeze floor and overheat ceiling, Dual setpoint, Fan boost limits, Cloud or generic head (beta), and Door/window pause sections, then Submit."></td>
</tr>
<tr>
<td><b>Needs attention</b> names an older saved value and the page that fixes it.</td>
<td>A room page, titled by the room's name, with <b>When this room reaches target</b> opened. That section is there only for a head that can be left on at target; Studio's head here is a simulated ESPHome head.</td>
</tr>
</table>

<details>
<summary>Screenshots of the other pages</summary>

<table>
<tr>
<td width="50%"><img src="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/mxz-configure-fan-idle.png" alt="Fan and idle page: Fan boost on, Fan boost top speed High, When a room reaches target Dry the coil (fan only), then off (default), and Coil drying time 10 min."></td>
<td width="50%"><img src="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/mxz-configure-seasons.png" alt="Seasons page: no weather source, Lock out heat when the high is at least 68 °F, Lock out cool when the high is at most 50 °F, and Safety overrides open with Heat anyway below 58 °F and Cool anyway above 80 °F."></td>
</tr>
<tr>
<td>Fan and idle, with the defaults.</td>
<td>Seasons, with <b>Safety overrides</b> opened.</td>
</tr>
<tr>
<td><img src="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/mxz-configure-limits.png" alt="Away and setpoint limits page: Away low limit 50 °F and Away high limit 78 °F, and Head setpoint range open with Lowest setpoint 59 °F and Highest setpoint 88 °F."></td>
<td><img src="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/mxz-configure-standby.png" alt="Standby hold page: no hold signal, Active state on, and During a hold Eco, protection only (recommended)."></td>
</tr>
<tr>
<td>Away and setpoint limits, with <b>Head setpoint range</b> opened.</td>
<td>Standby hold, with no hold signal.</td>
</tr>
<tr>
<td><img src="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/mxz-configure-rooms-menu.png" alt="Rooms menu: Studio (priority 1, climate.studio_head), Loft (priority 2, climate.loft_head), Den (priority 3, climate.den_head), then Back."></td>
<td></td>
</tr>
<tr>
<td>Rooms lists each room in priority order with its head.</td>
<td></td>
</tr>
</table>

</details>

## Saving rules, warnings, and clearing fields

**Numbers.** All numeric comfort temperatures, thresholds, and durations must be finite
numbers: `nan` and `±inf` are rejected.

- Mode switch threshold, Allowed drift, Minimum time between mode switches, Coil drying
  time, Longest wait for a running room, and Cut in this far from target cannot be
  negative.
- Zero is allowed for the threshold, the three durations and Cut in this far from target.
  Longest wait for a running room and Cut in this far from target may be left blank;
  emptying one removes its saved value.
- Allowed drift, Away drift, Let it get cooler by and Let it get warmer by accept
  0.5–5 °F / 0.25–2.5 °C. Emptying any of the last three clears its saved value.
- Negative Celsius temperatures are legitimate in temperature fields.

**Pairs.** Each pair sits on one page:

| Labels (in HA's temperature unit) | Page | Accepted order |
| --- | --- | --- |
| Away low limit / Away high limit | Away and setpoint limits | Low ≤ high; equality is allowed. |
| Lowest setpoint / Highest setpoint | Away and setpoint limits → Head setpoint range | Lowest ≤ highest; equality is allowed. |
| Heat anyway below / Cool anyway above | Seasons → Safety overrides | Heat ≤ cool; equality is allowed. |
| Lock out cool when the high is at most / Lock out heat when the high is at least | Seasons | Cool threshold < heat threshold; equality is rejected to retain a shoulder band. |

**When a page refuses a save**

- A page checks only the values it shows.
- A refused page saves none of its edits, keeps what you typed, and does not reload the
  entry.
- An error on a field inside a collapsed section is shown above that section, which
  opens: Home Assistant does not show field errors inside a section.
- An invalid freshness profile is one error for the room page.

<details>
<summary>Screenshots of Configure errors and a successful save</summary>

<table>
<tr>
<td width="33%"><img src="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/mxz-configure-error-setpoint-range.png" alt="Away and setpoint limits page with Lowest setpoint 80 °F and Highest setpoint 70 °F, and the error The lowest setpoint can't be above the highest setpoint. shown above the open Head setpoint range section."></td>
<td width="33%"><img src="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/mxz-configure-error-freshness.png" alt="Studio's room page with Sensor freshness open, Report interval 10 min and Maximum age 5 min, and an error at the top: these freshness settings don't fit together, and maximum age can't be shorter than the report interval."></td>
<td width="33%"><img src="https://raw.githubusercontent.com/dkpnw/ha-mxz-coordinator/main/images/mxz-configure-saved.png" alt="Success dialog reading Options successfully saved. with a Finish button."></td>
</tr>
<tr>
<td>A lowest setpoint above the highest: the error shows above the <b>Head setpoint range</b> section.</td>
<td>A maximum age shorter than the report interval rejects that room's page.</td>
<td>A valid page saves; <b>Finish</b> closes the dialog.</td>
</tr>
</table>

</details>

**Older saved values: Needs attention.** Values saved by 3.3.0 or earlier are not
silently rewritten on upgrade. A stored value that a page would now refuse does not block
the other pages. Instead, the menu shows a **Needs attention** line naming each such value
and the page that fixes it:

- an idle action the heads no longer support,
- an inverted pair, or
- a room's freshness profile that doesn't fit together.

The line is empty when nothing needs fixing. Open the named page, correct the value, and
save.

**When heads block every save.** Configure shows an error instead of its menu when:

- a head has no HA state or unknown `hvac_modes`,
- a head is missing either `heat` or `cool`, or
- the heads have no common idle mode.

A page opened just before the head changed shows the same error. Restore the head
integration's capability reports, or use Reconfigure to select compatible heads, then
reopen Configure. An `unavailable` head that still reports the required capabilities can
pass this check; availability alone does not determine it.

**Clearing optional fields**

- On a room page, a cleared vane or airflow field removes that wiring from that room only.
- On the Standby hold page, a cleared Hold signal explicitly removes the hold. On the
  Seasons page, a cleared Weather source stops the lockouts following the forecast. No
  other page can clear either.
- Do not infer that every optional field has the same clearing behavior.

**Recovered values.** If options are empty while entry data holds settings, MXZ reads them
from entry data and logs a warning. That does not prove how options became empty. Review and
save Configure if that warning appears; the save stores them in options.

## Choose a sensor freshness contract

Each room's profile is on its page (Configure → Rooms → the room → **Sensor freshness**).

**New rooms start with a 6-hour limit** (3.16.0): setup and Reconfigure store Maximum age
360 min and **Every update is a new reading** in each room they create; startup grace
then defaults to the same 6 h. A room from before 3.16.0 keeps its profile, or none. A
sensor that writes to Home Assistant only when its reading changes (a template sensor,
some MQTT setups, an ESPHome delta filter) can go stale in a room that holds steady for
6 h. Its room then stops calling and its freeze floor pauses, with a notice. If that
happens, clear **Maximum age** (or the whole profile, with evidence **Not set**), or use
a sensor that reports periodically. Zigbee, Z-Wave and ESPHome sensors with a periodic
report stay fresh, because each report counts even when the value is unchanged.

**No contract? Leave it empty.** Leave the profile empty if you cannot establish a
reporting contract. MXZ shows `cadence_unknown`, displays age, and applies no age cutoff.
Giving only an interval, or keeping `evidence_basis: unknown`, does not make a sensor
trustworthy.

**To enable age checking**, supply a positive **Report interval** or **Maximum age**, then
choose a **Freshness evidence** basis.

- With only an interval, the maximum is three intervals.
- An explicit maximum must be at least the interval.
- Startup grace defaults to that maximum.

| Evidence basis | Choose it when |
| --- | --- |
| Every update is a new reading (`ha_state_write`) | The source guarantees each HA write is a current reading, even when its numeric value is unchanged. Cached/restored replays can defeat this basis. |
| Sensor reports a sample time or counter (`sample_timestamp`) | The source supplies a trustworthy advancing sample marker. Enter exactly one timestamp or sequence attribute. Timestamps need a timezone and cannot be in the future; sequences must increase. |
| Not set (`unknown`) | No reliable reporting contract exists. Clear durations and marker fields to remove the profile. |

**When a reading goes bad**

- A reading that goes invalid (missing, unknown, unavailable or not a number) after a valid
  one is held for up to 90 seconds: the room keeps its last reading, on its plan row and its
  room thermostat, `sensor_health` reads `holding_last_reading`, and `control_reasons` says
  until when. This mid-run hold ends at the reading's maximum age if that comes first.
  A reading invalid after a stale one gets no mid-run hold. If the sensor is missing at
  reload or restart and the head is running, MXZ can use the saved reading for 90 seconds
  from that start or until startup grace ends, whichever comes first. The previous
  report's age does not shorten the startup hold. Another reload or restart with no
  valid reading in between does not start it again: the hold ends when the first start
  set it to. The freeze floor needs a live reading.
- MXZ uses a valid reading immediately. After 10 continuous seconds of valid readings,
  the next loss gets a new 90-second hold. A shorter recovery keeps the original deadline,
  even if the temperature changes or the sensor reports several times.
- A valid but stale room leaves automatic demand and parks by the configured idle action
  (`off` under eco), while its recognized manual fan hold stays intact.
- Its tile keeps the valid reading; age/health in the plan explain why it is no longer
  calling.
- A qualifying fresh report recovers the room. A cached marker does not extend a deadline
  or recover an unhealthy room.

**After a reload or restart**

- Reload/restart does not persist health.
- A valid recent sample timestamp can start healthy.
- Other valid profiled readings start `awaiting_report` for one grace period; a sequence
  found at load is only a baseline.
- An unusable reading cannot enter `awaiting_report`. A running head can still use
  the saved reading during the startup hold described above.

See [Migration](MIGRATION.md#stale-room-sensors-340) for deadline and recovery edges.
