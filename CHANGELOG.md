# Changelog

Release notes for MXZ Coordinator, newest first. Upgrade steps and behavior changes for
each release are in [docs/MIGRATION.md](docs/MIGRATION.md). The GitHub
[releases page](https://github.com/dkpnw/ha-mxz-coordinator/releases) has every tag.

Hardware tests below were run on two-head and four-zone MXZ systems. Automated tests use
simulated heads and sensors: they establish software behavior, not physical performance
on your equipment.

## Unreleased

- Docs only: copyedit of the README for clearer, more natural phrasing and consistent Oxford commas; no behavior, compatibility, or safety changes.
- New action `mxz_coordinator.step_target`: aimed at a room's thermostat with `direction: up` or `direction: down`, it moves the room's target to the next setpoint its head can hold in that direction. On a CN105 shown to 0.5 °F, the thermostat's and the target number's own up and down arrows send the target plus or minus 0.5 °F as a value, and for 24 of the 60 such values the head holds the setpoint it is already on, so the target stays where it was: from 70.0, 69.5 comes back 70.0. Those arrows still behave that way, because Home Assistant sends a press and a typed value in the same call, and a value asked for keeps its meaning for automations and scripts. With the new action, down from 70.0 is 69.0 and again is 68.0. Where the head holds a setpoint of its own for every step its room offers (a head on 0.5 °C steps in a °C system, a head on °F steps in a °F system, a CN105 shown to whole °F) it moves the target one step. On a head that holds whole °C, which holds 21 for both 20.5 and 21.0, it moves the target one whole °C: from 20.0, up is 21.0; in a °F system, up from 68 is 70, then 72, then 73. In a dual-setpoint room the whole range moves and keeps its width; the head is sent one edge of the range, and an edge that moves 0.5 °F can still land on the setpoint the head already holds. At the end of the room's range it changes nothing. It adds no entities; use it from a dashboard button, a script or an automation ([details](docs/FEATURES.md#step-a-rooms-target-one-setpoint)).
- With more than one MXZ entry, the `recompute` action is removed once no entry is loaded, as the new `step_target` is. It used to stay, with nothing to act on, when the other entries were disabled or had failed to set up rather than been deleted. With one entry nothing changes.
- Fixed: reloading or restarting twice while a room's sensor was missing gave the room another 90 seconds on its saved reading each time, so repeated starts could keep an old reading in use. With two starts 80 seconds apart the room stayed `holding_last_reading`, and its head stayed on, until 170 seconds after the first. The 90 seconds (or the room's startup grace, if shorter) now run from the first start, and a later start with no valid reading in between keeps that deadline. A single reload or restart behaves as before, and so does a sensor that came back for 10 continuous seconds before it went missing again.
- **Take a Home Assistant backup before upgrading: rolling back needs it.** Each room now has a permanent id, and the config entry moves to v3.1 on the first start. Nothing changes for an existing install: every entity keeps its entity ID, unique ID, name, area, icon and history, and every room keeps its settings. An older release does not load the migrated entry: Home Assistant shows a migration error for it, and the older release changes nothing. Going back means restoring the backup taken before the upgrade. See [upgrade and rollback notes](docs/MIGRATION.md#rooms-keep-a-permanent-id-entry-v31-unreleased).
- Reordering rooms in Reconfigure saves the new priority and no longer rewrites the unique ID of every moved room's entities. A room added from now on has unique IDs of the form `<entry id>_r_<8 hex digits>_<suffix>` and the general room icon on its enable switch; a removed room's id is not used again.
- An entry that stores a room MXZ cannot read (a hand edit, a damaged store) does not load and says which room, and Reconfigure refuses to save over it. No entity is removed, and the room is back once its record is.
- MXZ waits for each local head to report a heating, cooling or fan boost change before sending the next one. If you adjust the target several times while it waits, only the latest target goes to the head. A prompt reply feels the same as before. A lost packet can delay the next change by up to 60 seconds on any local head. Stops, fan-only parks, manual fan and Dry requests, freeze protection and overheat protection skip that wait.
- After 60 seconds, a change at the head to a setpoint that never arrived can count as a remote press. MXZ keeps outstanding writes across restarts. Ordinary local fan changes no longer add to `older_fan_commands`. See [upgrade and rollback notes](docs/MIGRATION.md#one-change-at-a-time-per-local-head-unreleased).
- Away now runs past the low or high limit to prevent short cycling. Set **Away drift** to use one drift for all rooms.
- Ready for Home Assistant 2027.1: MXZ no longer uses climate constants that Home Assistant is deprecating.
- **Leave the head on at target (beta)** now has its own section first on the room's page, **When this room reaches target**, with a shorter description, and stays visible when a qualifying head is temporarily offline; Fan and idle says where to find it and which heads qualify. A room's page now groups its head and wiring, priority, and own-remote fields into sections and hides Head type on ESPHome heads, and the setup and reconfigure summaries use shorter sensor-freshness wording. Nothing stored changes.
- **Behavior change: a request on a room's thermostat is applied whole.** Turning a room on and giving it a new temperature in one call (`climate.set_temperature` with `hvac_mode` and `temperature`) now behaves like setting the target first and then turning the room on. Before, the room was turned on at its old target for a moment, so a head could be started in heat for the old target and then switched to cool for the new one after the mode-change wait: seven head commands in the tested case, where two are sent now (#17). A request MXZ refuses changes nothing, the room's mode included.
- The room's thermostat and its target number round a temperature the same way: to the room's own step, with a value halfway between two steps going up. They used to disagree on some halfway values (#17).
- The room's thermostat works with the room's target number or enable switch disabled in the entity registry. It used to change the room by calling those two entities, so a request did nothing when one was disabled (#17).
- **Behavior change: a fan speed asked for on a room's thermostat is always held until Auto.** `climate.set_fan_mode` with a speed, from a person or an automation, holds that speed from the moment it is asked: also when it is the speed fan boost was already running, when the head is slow to show it, and across a restart. Before, 9 of the 25 combinations of boost's speed and the asked speed held nothing, and boost wrote over the speed at the next temperature change. Auto on the thermostat, the room's Fan auto switch, or `auto` set at the head's own remote gives the fan back ([the one case where the remote's `auto` is not read](docs/FEATURES.md#who-drives-the-fan)). A speed picked at the head's own remote is read as before (#17).
- The room's Fan auto switch has two new attributes that carry the fan hold across a reload or restart: `fan_picked`, a speed asked for on the thermostat that the head has yet to show, and `fan_queue`, the speed MXZ last saw the head at and the fan writes it sent since that the head has yet to show. `fan_queue` is there whenever a write is unshown, so a speed asked for after a restart is not released by the head's late report of an `auto` MXZ sent before it. At the first start after the upgrade nothing was saved to read, so until a head shows a fan write sent since that start `fan_queue` has a `null` for one write MXZ does not know, and an `auto` the head shows does not release a speed asked for on the thermostat. A third attribute, `fan_upgrade_writes_left`, counts down the 22 fan writes MXZ sends a head after that start. Until it reaches none, `auto` set at the head's remote while a speed asked for on the thermostat is on its way is read as the earlier version read it: the fan is handed back, and the head's next report of a speed MXZ did not send after that `auto` is held ([fields](docs/ENTITY-MAP.md#integration-diagnostic-surfaces-340), [details](docs/FEATURES.md#who-drives-the-fan)).
- **Behavior change: a room thermostat shows Heating or Cooling only while its head reports it.** `hvac_action` is the head's own report. It is absent while MXZ runs the room and the head is off, has refused the command, is unavailable, or reports no action, where it used to read `heating` or `cooling` from MXZ's plan. A head that never reports `hvac_action` never shows Heating or Cooling; `idle` and `off` are as before. For "MXZ is running this room", read the room's `engage` and the plan sensor's state, and `command_status` for what became of the command. Apple Home and Google Home show no current action while it is absent. See [What the thermostat's action shows](docs/FEATURES.md#what-the-thermostats-action-shows) and [Migration](docs/MIGRATION.md) (#17).
- Each room's thermostat shows the last change in MXZ's control of the room, so its history can answer why a room stopped: `last_request` (turned on, turned off or a new target; who asked, as `person`, `automation` or `head`, or `null` when Home Assistant doesn't say; when) and `last_run_change` (`heat`, `cool` or `stopped`; the reason, such as `at_target`, `disabled`, `paused` or `other_mode`; when). Neither is saved: both are `null` after a restart until something changes. See [The last change in a room](docs/FEATURES.md#the-last-change-in-a-room) (#17).
- A room's row on the plan sensor, on its thermostat and in diagnostics reads each reported fact (the fan hold, the delivery progress, the head's state, the freeze floor's and the control reasons) from the part of MXZ that owns it at the moment the row is shown. The row could briefly show an older value of one of them than the room's own switch did (#17).
- Docs only: the README says what Off does (it stops normal heating and cooling, and a room's freeze floor still heats it), and that a power cut in the short moment before a save can lose the newest change.
- Docs only: the README is shorter. The table of repair issues and the list of what a diagnostics file holds are now in [Troubleshooting](docs/TROUBLESHOOTING.md#repair-issues), the comparison with stock AUTO is in [How it works](docs/HOW-IT-WORKS.md#how-mxz-decides), and the dashboard screenshot is in the [feature guide](docs/FEATURES.md#everyday-control). Links to the README's older sections still work.

- Fixed: turning a head off and back on at its remote could park a satisfied room with Leave the head on at target off, and keep it off until someone turned it on again (#198). With Accept changes made at the head on, the off is adopted as the room's enable going off and the on as the enable going on; the re-enable now reads the head again, so a head that is back on in the shared mode at the room's target is left on, however long it was off. A room you switch off is still parked off at once, and switching it back on leaves it parked until its next run, as before. Turning on a disabled room's head at the wall in the shared mode, which enables the room, now leaves the head on too, where it used to be parked again.
- Fixed: with Accept changes made at the head on, turning on a disabled room's head with a new setpoint could make MXZ turn that head off and then back on. MXZ acted on the new target before the room was enabled again. It now acts once, after both are in place, in every room (#198).
- Fixed: a room sensor that went unknown or unavailable for a few seconds (a node rebooting for an update, say) parked a room's head at once, and with Leave the head on at target turned it off and left it off (#199). A reading that goes bad mid-run is now held for up to 90 seconds: the room keeps its last reading, also on its room thermostat, its `sensor_health` reads `holding_last_reading` and `control_reasons` says until when. MXZ uses a valid reading immediately. The sensor must stay valid for 10 continuous seconds before another dropout gets a fresh 90 seconds. If the reading is missing at the deadline, MXZ parks the head. The freeze floor does not use the hold: a floor run still ends the moment its reading goes bad. A room whose reading comes back after a longer loss reads its head again once the head reports, so a head that stayed on in the shared mode is left on.
- A room with Leave the head on at target now says why it is parked: `leave_alone_reason` reads `disabled`, `no_reading`, `paused`, `dry`, `floor`, `eco`, `not_driving`, `calling`, `fan_only`, `lockout`, `other_mode`, `overrun` or `waiting_for_run` while `leave_alone_status` is `parked`. It was always `null` there (#198).
- A head left alone is sent nothing while it is unavailable; MXZ used to send it the shared mode and setpoint again, which Home Assistant drops for an unavailable entity. A room's `parked_setpoint` no longer reads `shown` or `not_needed` once its head is on again (#198).
- With Leave the head on at target, MXZ checks each park and retry before sending it. It logs refused parks and counts them in diagnostics (#198, #199).
- MXZ remembers remote turn-ons across restarts. A room you disabled stays off on reconnect. A room that followed a remote off follows the head back on (#198).
- With Leave the head on at target, a head at its room's target that already shows the mode the house switches to stays on through the switch, whether MXZ decided the switch or you picked the mode on the Shared mode select. A head you turned on from a park needs Accept changes made at the head for this. One you turned on during eco/away, a standby hold or a door/window pause, or with Coordinator enable off, is parked as before, and so is one you turned on in a seasonal lockout of its mode, while its room waited for the other mode, or by leaving Dry. A head you turn on just after one of these has ended is left on, however long MXZ's next update takes, also if the Shared mode select is changed and changed back before that update. MXZ used to park the head at every switch ([details](docs/FEATURES.md#leave-the-head-on-at-target-beta)).

- **The plan sensor's history keeps the plan's decision on eight rooms.** Home Assistant's Recorder keeps none of a state's attributes once they pass 16,384 bytes, and the plan sensor's `zones` list has a row of about 2 KB per room. In a test with eight simulated cloud heads, a cloud outage that made every head unavailable put the plan at 17,177 bytes, and its history had no attributes at all. The Recorder now leaves out `zones` and `seconds_since_mode_change`; the rest of the plan (`standoff`, the `mode_by_*` flags, `sensors_ok`, `mode_change_allowed`, `inhibited`, `idle_action`, `paused_rooms` and the first two rooms' demand and engage) is recorded, 393 bytes in that test. The live sensor still shows every attribute, so templates, automations and dashboards are unchanged; history no longer has the room rows, which each room thermostat's history partly keeps ([upgrading](docs/MIGRATION.md#plan-sensor-history-leaves-out-the-room-rows-unreleased)).
- Delivery progress (a command queued, pending, returned, refused or retired, a cloud head's batch and confirm) is written once at the end of each event-loop turn, to the plan sensor and to that room's thermostat and Window override switch, not to every room at every step. In a test, one mode change on eight simulated cloud heads changed the plan 41 times, 40 of them within one turn, each event about 17 KB for the Recorder and every open dashboard; it now changes it twice. A command still waiting at its head shows `pending` while it waits, and what MXZ sends the heads is unchanged.
- **Fan boost runs each head on its own fan speeds.** A head that doesn't list all five of MXZ's speeds (quiet, low, medium, middle, high) now gets one of its own at every distance from target. Before, MXZ sent nothing when its pick was a speed the head lacks: a ceiling cassette without `high` was left on whatever speed it had far from target, one without `middle` stayed on `high` as the room came close, and one without `quiet` was never sent a speed on a small run. A head without a speed runs the one below it through that speed's band; the others keep the bands they have on a full head. Speeds written in capitals (`High`, `Auto`) and numbered speeds (`1` to `5`, or any other count) are now boosted, and spelled as the head spells them. A capitalized `Auto` counts as the head's auto, so its room's Fan auto switch works. A speed with any other name, such as `powerful`, is never boosted, and a head with an auto but no speed MXZ can order says so in its room's `control_reasons`. A cloud head climbs to its next speed every 5 minutes without spending a step on a speed it lacks. A start that has lost the fan record no longer holds a speed boost had set on such a head as if someone had picked it. A head that lists speeds but doesn't advertise fan control in Home Assistant is sent no fan command ([details](docs/FEATURES.md#fan-speeds-each-head-gets), [upgrading](docs/MIGRATION.md#fan-boost-runs-each-heads-own-speeds-unreleased)). Reported in [#184](https://github.com/dkpnw/ha-mxz-coordinator/issues/184). Tested on simulated heads, not on a cassette.
- **Fan boost limits for each room.** A room's page (Configure → Rooms) has a new **Fan boost limits** section with the slowest and fastest of its head's own speeds that boost runs, for example to keep a big room off `quiet` and `low`. Both are blank by default, which keeps the head's whole range up to **Fan boost top speed**. A room's fastest speed replaces the top speed for that room, a slowest speed faster than the fastest is refused, and a speed you pick at the head or on the room thermostat is held as always, even outside the limits. The section shows only while the head lists a speed boost can run ([details](docs/FEATURES.md#fan-speeds-each-head-gets)). Requested in [#184](https://github.com/dkpnw/ha-mxz-coordinator/issues/184).
- Saving a room's **Fan boost limits**, or a lower **Fan boost top speed**, while boost is running at a speed the new limits leave out no longer turns that speed into a hold. The reload after the save read MXZ's own speed as someone's pick, so the room's Fan auto switch turned off and the head stayed on that speed until Fan auto was turned back on. Boost now moves the head to a speed inside the new limits. A speed someone picks outside the limits is still held, before or after the save. The Fan auto switch has a new `own_fan_speeds` attribute, which carries this across a reload or restart ([fields](docs/ENTITY-MAP.md#integration-diagnostic-surfaces-340)). Found in a hardware test of the #184 beta.
- Tests only: the coast follow-up test where a sensor event resolves the room first now lets the request cooldown end before the follow-up is due, as on a real event loop. It jumped past both in one step, and Home Assistant's test helper then sometimes ran the follow-up first, so the test failed about one run in three on Home Assistant 2025.11 and later. It now also checks that the event's refresh ran and cancelled the follow-up before its deadline.
- Docs only: [Fan speeds each head gets](docs/FEATURES.md#fan-speeds-each-head-gets) has an example automation that runs a room's fan on high for the first minutes of a run, then turns its Fan auto back on. MXZ has no timed startup boost of its own.

- **A running room reaches its target before the other mode takes over (default behavior change).** A room that is heating or cooling to its target now keeps the shared mode until it gets there, even once it is back inside the Mode switch threshold, and another room's call for the other mode waits for it. Before, that call took the mode as soon as the minimum time between mode switches allowed. In the simulator's "One room wants cool, one wants heat" scenario, MXZ stopped cooling Studio at 72.9 °F to heat Den and came back to Studio later, two switches in all; it now cools Studio to 70 °F and then heats Den, with one switch. A waiting call gets in after at most **Longest wait for a running room** (Configure → Comfort → Advanced; 30 minutes by default, 0 for no wait), and at once if its room is at least **Cut in this far from target** from its own target (blank: twice the Mode switch threshold, 6 °F / 3 °C by default) or if it is a heat-anyway or cool-anyway call. A dual-setpoint room measures from Heat to or Cool to, whichever its call is for. The wait is kept across a reload or restart. Safety priority, freeze floors, overheat ceilings and a pick on the shared-mode select never wait. Comfort priority still decides which room goes first when neither is running yet, but a room it puts ahead waits for a run already under way, like any call. While a call waits, its room's plan row and thermostat show `waiting_for` and `waiting_until`; nothing else in the plan changes ([details](docs/FEATURES.md#finish-the-run-first), [upgrading](docs/MIGRATION.md#a-running-room-finishes-first-unreleased)).
- **A room's target follows the setpoints its head can hold.** In a °F system, a room whose head holds setpoints closer together than 1 °F, and whose setpoint Home Assistant shows to 0.5 °F or finer, takes 0.5 °F targets: a CN105 through ESPHome (0.5 °C steps) or a head with a 0.5 °F step. A cloud head that reports a 0.5 °C step and is shown to 0.5 °F counts too: a target of 63 becomes 62.5, and the setpoint MXZ drives the head at while it runs (the target plus the drive offset) moves one 0.5 °C step with it, to 18.0 °C instead of 18.5 °C at the default 2 °F offset, sent once. MXZ also puts each of those rooms' targets on the setpoint the head shows for it, using the head's own rounding onto its native steps, so the room's target, the head and its wall controller show the same number. A target of 65 used to be sent as 65 and held by the head at 18.5 °C, which it shows as 65.5; the target is now 65.5. A target of 63 was held at 17.0 °C, shown 62.5, half a degree below the target; the target is now 62.5. A press of 22.5 °C (72.5 °F) at the wall had no whole-°F target that held it, so MXZ adopted 73 and moved the head to 23.0 °C; it is now adopted as 72.5 and nothing is sent back. The room's target number, its Heat to and Cool to numbers and its thermostat offer the room's step, and the thermostat shows the target and the room's temperature to 0.5 °F. Two targets half a °F apart can land on the same 0.5 °C step, so one step at the thermostat sometimes leaves the target where it was: from 70.0, 69.5 is held at 21.0 °C, shown 70.0. A stored target the head can't hold moves to the nearest setpoint it holds at the next start. If MXZ can't read the head's steps yet (its integration loads after MXZ), the target stays as stored until it can, then moves, and the target number then shows the room's step. That includes a stored target past the end of the head's range, in any room, as at a normal start: a stored 86 on a whole-°F room whose head now goes up to 80 becomes 80, and if the room is warmer than 80 its head can turn from heat or off to cool. The lowest and highest targets are the setpoints the head holds at each end of its range: on a CN105 whose setpoints run from 17.0 °C to 26.0 °C they are 62.5 and 79.0, sent as 63.0 and 78.5, which the head holds at 17.0 °C and 26.0 °C. A Lowest or Highest setpoint in Configure that is off the room's step limits the room's targets to the step just inside it, in every room: 59.5 and 78.5 °F give 60 and 78 on a whole-°F room, and 16.3 and 30.7 °C give 16.5 and 30.5 in a °C system. Rooms whose head holds whole °F or 1 °C steps, reports no step, or is shown to whole °F (Home Assistant's default in a °F system), and every room in a °C system, keep their steps, and a target on the step is unchanged. A target written off the step, such as 70.5 °F or 21.3 °C from an automation, now goes onto it, half up. In a dual-setpoint room on such a head, Heat to and Cool to take 0.5 °F steps, but one that is set isn't yet moved onto a setpoint the head holds; a press at the head is adopted as a setpoint it holds, as for a single target ([details](docs/MIGRATION.md#room-target-steps-follow-the-head-unreleased)). This follows [@danolson1](https://github.com/danolson1)'s report and setpoint sweep on a CN105 ([Discussion #166](https://github.com/dkpnw/ha-mxz-coordinator/discussions/166#discussioncomment-20072597)).
- **Leave the head on at target (beta).** A new flag on a room's page (Configure → Rooms), off by default and shown only for a local ESPHome head with one setpoint that reports `hvac_action`. With it on, when the room's run ends at its target MXZ leaves the head in heat or cool at the target instead of parking it, hands its fan back to `auto`, and sends it nothing more; the head's own thermostat holds the room, so a wall controller stays lit and shows the target. The room counts as satisfied (no demand, no vote), and its thermostat shows the head's own action. A setpoint set at the head while the room is satisfied is adopted as its target. Anything that parks a head today still parks it: a change between heat and cool, the room needing the other mode, a stale or invalid sensor, eco, a standby hold, a door/window pause, a freeze floor run, a seasonal lockout, Dry held at the head, a disabled room, and Coordinator enable turned off and on. A park after cool runs the full coil-drying time where the idle action has one, except that eco, a disabled room and a door/window pause turn the head off at once and a standby hold sets its standby action, as for any room. After a park the head stays parked until the room's next run ends, unless someone turns it on at the wall or its remote in the mode the house is in while the room is at its target: MXZ then leaves it on and sends it no mode (it sends the room's target once if the head shows another setpoint, as a head parked in `fan_only` can), and a fan speed or setpoint set with it is kept (with Accept changes made at the head on; any other mode, or a turn-on during eco, a standby hold, a pause, a stale sensor or Coordinator enable off, is parked again as before, and one in a disabled room enables it as before). A `fan_only` set at the head is kept until the room next needs heating or cooling, or until MXZ restarts or reloads, which parks it as MXZ's own coil-drying `fan_only`. A head that keeps heating or cooling 2 °F (1 °C) past the target for 5 minutes is parked; three of those in 24 hours, or three mode changes without MXZ in an hour, stop the option for that head until the next start, with a warning in the log, a repair issue and a line in `control_reasons`. The room's plan row shows `leave_alone`, `left_alone`, `kept_fan_only`, `leave_alone_status` and `leave_alone_reason`; rooms without the option show no new field. Cooling has not been measured on a real head, so the option is beta until a cooling season is reported. Rooms whose heads share one wall controller should share one sensor and one target, with the option on for both or neither. Cloud, generic, range and non-ESPHome heads are unchanged ([details](docs/FEATURES.md#leave-the-head-on-at-target-beta), [upgrading](docs/MIGRATION.md#leave-the-head-on-at-target-beta-unreleased)). The request is [@danolson1](https://github.com/danolson1)'s ([Discussion #166](https://github.com/dkpnw/ha-mxz-coordinator/discussions/166)).
- Each room whose head MXZ parks `off` with a setpoint (a single-setpoint head on ESPHome) shows what MXZ did with those setpoints since the last start, as a `parked_setpoint` block in the plan sensor's `zones`, on the room thermostat and in diagnostics. Its `status` is `sent`, `shown`, `held`, `not_needed` or `stopped`, with the setpoint, `sent_at` and `shown_at`, and a `stopped_reason` (`refused`, `ignored`, `woke` or `dropped`) once MXZ has stopped sending that head parked setpoints. A stopped head also adds a line to the room's `control_reasons` until the next start. The `command_*` fields don't change: a parked setpoint still never shows up there. Rooms with any other head show no new key, and MXZ sends the heads nothing new ([fields](docs/ENTITY-MAP.md#integration-diagnostic-surfaces-340)). [@danolson1](https://github.com/danolson1) asked for a way to see parked writes while testing ([Discussion #166](https://github.com/dkpnw/ha-mxz-coordinator/discussions/166)).
- A single-setpoint head on ESPHome that MXZ parks `off` now shows its room's current target. On the next compute after the head shows `off`, MXZ sends it the target as a setpoint with no mode, and sends it again whenever the target changes while the head stays parked (Heat to or Cool to in a dual-setpoint room, following the shared mode). Someone who turns the head on at its wall controller sees the target MXZ holds now, not the one from the head's last run. It is on for these heads with no new setting. Range heads, cloud and generic heads, local heads on other integrations, heads parked in `fan_only`, and heads that are off for eco, a standby hold, a door/window pause, a freeze floor, Allow Dry, a disabled room or Coordinator enable turned off get nothing new. A room whose sensor is stale or has no usable reading counts as satisfied, so its parked head is still sent the target. A setpoint pressed at the wall during eco, a standby hold, Dry held at the head, Coordinator enable off or a disabled hands-off room (or any disabled room with Accept changes made at the head off), which MXZ does not adopt, is replaced with the target once that state ends and the head is parked `off`. So is any other press MXZ does not adopt (with Accept changes made at the head off, any setpoint someone ran the head at; with it on, a press turned back off within 5 seconds or made in `fan_only`, `auto`, or `dry` without Allow Dry) and a setpoint the head comes back with after it was unavailable, once the head is parked `off` again. A head that refuses the setpoint, doesn't show it within a minute (MXZ checks at the minute's end on a wakeup of its own), or turns on within 15 seconds of one it has not shown, at it or at its old setpoint, gets one warning in the log and no more parked setpoints until the integration next starts. A head that turns on within 15 seconds of a setpoint it has shown, at that setpoint or its old one, or is off again at the setpoint it had before MXZ's last parked write (after a run, a dropout, or going back while off) may be a person or the head: the first time in a run it is taken as a person's (the turn-on handled as any press, the old setpoint replaced once more), and the second time the head gets one warning and no more parked setpoints until the next start, and that turn-on is put back off (a Dry too, in a room with Allow Dry) and nothing the head reports in that run is adopted. A run or dropout while the room wants no setpoint of the head never counts, even within those 15 seconds (a door/window pause that starts while the head is unavailable included, and a state whose off call the head refuses), and from the moment Coordinator enable, eco, a standby hold, a pause or the room's enable switch changes, before MXZ's next update (which Home Assistant can hold back for up to 10 seconds); a run in the seconds after such a state ends and before that update still counts for nothing; and neither does a Dry picked at the wall that a room with Allow Dry holds, unless it comes within 15 seconds of a parked setpoint. Every setpoint MXZ sends an ESPHome head that the head takes with no error (never shown, turned on before showing, or sent while running it) stays MXZ's own write until a minute after MXZ last sent that value in a call the head took (a refused retry does not restart the minute), and a person's press of exactly that value in that minute never makes MXZ lose an earlier write still on its way; then it is forgotten on a wakeup of MXZ's own, so a person's later turn-on at it is adopted, also when it was MXZ's first write to a head that showed no setpoint. The setpoint the head did show is never forgotten that way: a refused or lost write of it while the head shows none (parked off on a head that blanks it, or unknown) leaves it as what the head showed, across a reload or restart too, so a plain turn-on at the head's old setpoint is no change. A write the head shows on its own grid has shown (a 0.5 °C head shows 70 °F as 21.0 °C, 69.8 °F), a write that lands while MXZ reloads or restarts has shown (MXZ looks at each head when it starts), and a memory saved by an earlier version is read as that version kept it. A call that would run the head and that the head refuses changes nothing of the parked-setpoint checks: a parked setpoint is still waited for and its 15 seconds still run, a run it woke is still not adopted (its Dry put back off), and a head back at its old setpoint a second time is still stopped; what happened while the call was out (Coordinator enable turned off, the head turned off or dropping out) still stands. A value kept from before a reload or restart is timed from the start, whether the head is running, unavailable, its room disabled or Coordinator enable off. Behaviour change for single-setpoint ESPHome heads: a setpoint such a head refused leaves nothing in MXZ's write memory (also MXZ's first write to a head that showed no setpoint), since Home Assistant's ESPHome integration refuses a call only before it sends it, so a person's press of a refused setpoint is adopted at once (it used to read as MXZ's own until a later write showed, and on a head MXZ parks, for a minute). The test that pinned the old behaviour as a known cost now tests the new one. A refused setpoint on a head that is not on ESPHome, and a refused mode or Heat to / Cool to pair, keep the old rule ([Setpoints sent to the heads](docs/HOW-IT-WORKS.md#how-mxz-decides)). The request and the hardware test on a CN105 with a wall controller are [@danolson1](https://github.com/danolson1)'s ([Discussion #166](https://github.com/dkpnw/ha-mxz-coordinator/discussions/166)).
- Each room's row in the plan sensor shows where its target last came from and when: `target_source` is `head` for a change made at the head and adopted, `home_assistant` for one made through the room's thermostat or numbers, and `null` before the first change; `target_set_at` is the time in UTC. Both are kept across a restart and a reload, and nothing expires them. MXZ sends the heads nothing new. An automation can use them to leave a person's change alone, or to give a room Comfort priority for a while after someone changes it at the head ([Where a room's target came from](docs/FEATURES.md#where-a-rooms-target-came-from)). The idea is [@danolson1](https://github.com/danolson1)'s ([Discussion #166](https://github.com/dkpnw/ha-mxz-coordinator/discussions/166)).
- Docs only: the Comfort and Fan and idle screenshots in [Configuration](docs/CONFIGURATION.md) are retaken from a test install with simulated heads. Comfort's Advanced section now shows Longest wait for a running room and Cut in this far from target, and Fan and idle shows the current description of When a room reaches target.
- Docs and demo scenes only: the README, How it works and the introduction above use shorter wording for the simulated heads and rooms, and the clip of every room reaching its target is gone from How it works and from the filmed scenes.
- Docs only: the simulator lists only the two scenarios where stock leaves a room waiting, its page is shorter, and its controls are under "Try it yourself".
- Docs only: the simulator's speed buttons are 1×, 10× and 25×. The 100× button is gone.
- Docs only: every demo clip in the README and How it works is filmed again from a test install with simulated heads and rooms, and the band above each clip says so in the same words: "Test install · simulated heads and rooms", with its speed. Four clips still had older wording.
- Docs only: the fan-hold, mode-wait and comfort-priority clips in How it works show the card's extra fact (which room has Fan auto off, the time left before MXZ can switch modes, Den's Comfort priority) on its own line under the card's title, so the title and each room's row stay on one line. The fan-hold card no longer has a Fan auto column, which wrapped its rows.
- Docs only: the description of the mode-wait clip in How it works says the card's time left updates in steps, as the clip shows it, and that the mode changes when the wait ends.
- Docs only: Releasing, State machines and the formal checks' notes (docs/formal) describe the release gate as a hardware check on Mitsubishi heads, and the README, Setup, How it works, Features, Migration and the entity map describe their hardware observations without saying whose system they came from. The Allow Dry note in Features names the two cases the 3.15.0 notes left untested on hardware: Dry as a cool vote, and parking a Dry head when another room on the same outdoor unit wins heat.
- Docs and tests only: the GitHub Pages site builds again. The two Home Assistant template examples in [Where a room's target came from](docs/FEATURES.md#where-a-rooms-target-came-from) are wrapped so Jekyll doesn't read them as its own templates, and a new test fails if a page under `docs/` has a template Jekyll would read.
- CI only: the TLA+ model check runs each of its 13 configs in its own parallel job, with that config's reachability goals and broken copies of the spec, instead of all of them one after another in one job that had started to pass its 30-minute limit. Together the jobs run every case `tools/formal_tlc.py all` runs, which a new test holds; `formal_tlc.py all --config NAME` runs one config's cases. The model, its bounds and its rules are unchanged.
- CI and tests only: ruff moves to 0.17.6 in the CI tools and the pre-commit hook, hypothesis moves to 6.170.16 in the test requirements and each HA test-lane lock, each lock regenerated from a fresh venv, and the hassfest and OpenSSF Scorecard actions move to newer pinned commits. This takes Dependabot PRs #159 and #160.
- Docs only: the Configure menu (light and dark) and room page screenshots are retaken from a test install with simulated heads. The menu shows the current subtitle of Away and setpoint limits, and the room page shows **When this room reaches target** first, opened, with **Leave the head on at target (beta)**; its head is a simulated ESPHome head, the kind that is offered the setting.
- Docs only: [Releasing](docs/RELEASING.md) no longer asks for a separate approval for each release. Every release, beta or not, still needs a hardware check on Mitsubishi heads on the release commit. A release that passes is tagged and published, a failed check stops the release, and the release notes name the tested commit, any approved exception and the result of restoring the heads.
- Docs and tests only: the lock refresh example in [Development](docs/DEVELOPMENT.md#make-or-refresh-a-lane-lock) installs `hypothesis==6.171.0`, the version every lane lock pins. It still said 6.170.29. A test now fails when a version in the example differs from the lock the example writes.

## 3.23.0 (November 18, 2026)

One temperature sensor can now serve several heads, so two heads in one space can both follow
one thermostat's sensor
([Discussion #145](https://github.com/dkpnw/ha-mxz-coordinator/discussions/145)). Each room's
state is kept in one store that MXZ writes at once, so a crash or power cut no longer loses a
recent change. The config entry moves to v2.3, which stores each setting once and changes no
value. Three fixes from [#147](https://github.com/dkpnw/ha-mxz-coordinator/pull/147) cover a
head that shows MXZ's setpoint late after a restart, a setpoint MXZ sent twice, and the
lockouts while the weather source loads at the start. The first start migrates the entry to
v2.3 and the old restore data into the room-state store; there is nothing to do. A rollback to
3.22.0 was checked by running 3.22.0 on what this release leaves. See
[MIGRATION.md](docs/MIGRATION.md#each-rooms-state-is-kept-in-one-store-3230).

- **One temperature sensor can serve several rooms
  ([Discussion #145](https://github.com/dkpnw/ha-mxz-coordinator/discussions/145)).** Setup and
  Reconfigure accept a sensor that another room already uses, so two heads in one space can both
  follow one thermostat's sensor. Each head is still its own room with its own target, switches,
  freshness limit, freeze floor and fan hold. The summary names each shared sensor and its rooms.
  See [One sensor for several heads](docs/SETUP.md#one-sensor-for-several-heads). Thanks to
  [@danolson1](https://github.com/danolson1) (Daniel Olson), who asked for it.
- Fix: with Accept changes made at the head on, MXZ remembers its own writes to each head across
  a restart. Before, a setpoint MXZ sent before a restart that a slow head showed more than 40
  seconds after Home Assistant started was read as a person's press and became the room's
  target. The memory is kept with each room's state; a person's press after a start is still
  taken as before.
- Fix: with Accept changes made at the head on, a setpoint MXZ sent twice to a head that was
  slow to show it no longer overrides a person's later press when its second copy arrives. MXZ
  now remembers each copy. In exchange, after such a double send, once a person's press of
  another value has been taken, a press back to the double-sent value is read as MXZ's own
  once and the head goes back to the room's target; the next press of it is taken.
- Fix: after a restart, the Heat lockout and Cool lockout stay as they were until the weather
  source has been read. Before, a source still loading at the start read as "no reading" and
  turned both lockouts off until it loaded. A source that never loads holds them for at most an
  hour, until the first hourly re-read.
- The freeze floor and overheat ceiling range error drops its closing sentence about nothing
  being saved, as the other errors already had. The ranges it gives are unchanged.
- Fix: a room's `command_error` is cleared when a later command to its head returns, so an old
  error no longer sits beside `command_status: returned`. `command_failed_at` still shows the
  time of the last failure.
- **Each room's state is kept in one store, written at once.** Targets, Heat to and Cool to, the
  drift override, room enables, the hands-off release, the Coordinator, eco and lockout switches,
  manual fan holds with their memory, and a disabled room's freeze floor run are now kept by MXZ
  itself, beside the shared mode record and the door/window pauses. Fix: a crash or power cut no
  longer loses a change made up to 15 minutes before it (they were in Home Assistant's restore
  data, written at a stop and every 15 minutes). Fix: a target number, enable switch, Fan auto
  switch, range number or Coordinator, eco or lockout switch disabled in the entity registry no
  longer resets its value at the next start; a disabled Coordinator switch that was on stays on.
  The first start migrates the old data, and for this release the old data is kept current so a
  rollback to 3.22.0 finds it, which was checked by running 3.22.0. Dry is not kept, as before.
  See [MIGRATION.md](docs/MIGRATION.md#each-rooms-state-is-kept-in-one-store-3230).
- **Each setting is stored once (config entry v2.3).** Configure settings live in the entry's
  options and the rooms, **Notify on drift** and the saved-temperature unit in its data, where
  every Configure save used to write each setting to both. The first start migrates an entry
  with every value unchanged. A rollback to 3.22.0 reads it the same, which was checked by
  running 3.22.0. See
  [MIGRATION.md](docs/MIGRATION.md#each-setting-is-stored-in-one-place-entry-v23-3230).
- Fix: Reconfigure on an entry whose rooms were stored in options now takes effect. Before, it
  saved and the rooms in options stayed in use.
- Fix: saving a Configure page on an entry that still had a 2.x flat vane key (such as
  `primary_vane_vertical`) no longer drops that room's vane wiring.
- Fix: setup and Reconfigure check **Notify on drift** as a room's door/window notify service
  is checked. It must be a notify service Home Assistant has, or empty. An entry that already
  stores one keeps it, and notices still fall back to Home Assistant's notifications when the
  service is gone.
- Tooling only: `python3 tools/revert_rate.py` reports the share of landings on main that
  were reverts, month by month in Pacific time, and lists each revert with the commit it
  names. It only reads git. Nothing changes in the integration, `hacs.json` or CI.
- CI and tests only: a new CI lane runs the full suite on Home Assistant 2026.11.2 (Python 3.14),
  with Home Assistant's own test plugin, `pytest-homeassistant`. Tests now take the plugin's
  helpers from one module, `tests/ha_test.py`, so they run under either plugin, and a lane
  with neither fails at import. The 59 test files that skipped themselves when the plugin
  was missing no longer do.
- CI only: one plain `CI` workflow. It runs on pushes to `main`, on every pull request and by
  hand. A newer push to a pull request cancels its older run, and re-runs work. The HA 2026.10
  lane is now an ordinary lock (2026.10.4), replacing the generated bundle and its own
  workflow, and each lane runs the suite and the fresh-boot suite in one job, on every CPU.
  The issue #25 comparison harness, the first-time-contributor admission job and the
  5 MiB log budget are gone. Nothing changes in the integration or `hacs.json`.
- Docs only: Home Assistant 2026.11 replaced HACS with the built-in Marketplace, so the README
  Quick start and [SETUP.md](docs/SETUP.md#install) now install from **Settings → Marketplace**,
  and the README's one-click badge opens the Marketplace. The HACS steps stay in
  [SETUP.md](docs/SETUP.md#before-home-assistant-202611-hacs) for older versions, and the
  Quick start links to them. Removal, the 3.4.0 update step and how beta testers opt in
  ([RELEASING.md](docs/RELEASING.md#how-testers-opt-in)) name the Marketplace first and keep
  the HACS way for older versions. Nothing changes in the integration, `hacs.json` or CI.
- Docs only: the last 19 screenshots from 3.12 are retaken on the throwaway instance after the
  settings change above, in the light theme, with names that carry no version: the setup
  errors and warning, the four Reconfigure steps and its completion, six Configure pages, the
  plan's lost-head vote, and the dual-setpoint thermostat. Alt text and captions describe the
  new pictures. Four unused 3.12 copies are deleted. A test now refuses an image name with a
  version in it.

## 3.22.0 (November 11, 2026)

A setpoint or off set at a head, with its remote or its own app, now becomes the room's setting
instead of being written over. **Accept changes made at the head is new and on for every
install, existing ones included.** To turn it off, go to Configure → Comfort and turn off
**Accept changes made at the head**; MXZ is then the only writer, as before. Drift alerts are
fewer and name the room and head, and their text changed. No migration is needed;
[MIGRATION.md](docs/MIGRATION.md) lists what behaves differently.

- **Accept changes made at the head
  ([Discussion #103](https://github.com/dkpnw/ha-mxz-coordinator/discussions/103)).** A setpoint
  or off set at a head, with its IR remote or its own app, is adopted once it has held for about
  5 seconds, instead of being written over. The room's target follows the setpoint (high edge in
  cool, low edge in heat, or the one setpoint), off at the head disables the room, and on to heat
  or cool enables it. The head's heat or cool choice is never adopted: MXZ still picks the shared
  mode and puts the head back on the plan's mode, with the new target. `heat_cool`, `auto` and
  `dry` are still put back. Nothing is adopted during Eco idle, a standby hold, with
  **Coordinator enable** off, during a door or window pause or a floor or ceiling run, in a
  disabled own-remote room, or from a head the plan merely parked. A cloud or generic head with a
  drive offset adopts its off and on but not its setpoint. The Lowest and Highest setpoint and
  the head's own limits still hold an adopted target, and a room turned off at its head keeps its
  freeze floor and overheat ceiling. Thanks to [@BHSPitMonkey](https://github.com/BHSPitMonkey)
  (Stephen Eisenhauer), who asked for it and built the first version on a fork. Rebuilt here on
  the fan memory from 3.21.0: MXZ remembers its own mode and setpoint writes per head until the
  head's reports pass them, so a slow head showing an old write isn't read as a remote press. A
  press of a value MXZ didn't recently write is adopted even while the head lags. The 3.22.0b1
  beta was published without a test on real Mitsubishi heads, under a waiver for that beta only.
  3.22.0 passed the house hardware check on Mitsubishi heads before release; presses with a real
  IR remote were not part of that check.
  [MIGRATION.md](docs/MIGRATION.md) lists what behaves differently.

- **Fewer, clearer drift alerts with Accept changes made at the head on
  ([Discussion #103](https://github.com/dkpnw/ha-mxz-coordinator/discussions/103)).**
  [@BHSPitMonkey](https://github.com/BHSPitMonkey) saw many more "head was off its coordinated
  mode" alerts after 3.22.0b1. A heat-instead-of-cool (or cool-instead-of-heat) change at a head
  with nothing to adopt no longer holds the head for 5 seconds: it goes back on the plan at the
  next update, as with the option off.
  An off adopted as "disable the room" no longer leaves the 30-second off check running, so
  re-enabling the room before its head shows on sends no alert. A cloud or generic head's late
  report of an older setpoint inside its confirm wait is no longer read as a change at the head;
  it could hold the head, or set the room's target back to the old value. Each heal is now logged
  as `MXZ heal:` with the room, head, kind of drift and reported mode, and the alert names the
  room and head and goes out at most once per head per hour (with the option on or off). A head
  in `auto`, `heat_cool` or `dry` is still put back after about 20 seconds, and with the option
  off a head turned off is still put back after about 30. The alert's text changed; an
  automation that matched the old text needs the new one.

- **The docs and help text now match Accept changes made at the head.** The README,
  [FEATURES.md](docs/FEATURES.md), [TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md), the setup
  review and the help for **Let its own remote run it while disabled** still said a head turned
  off, or turned on in a disabled room, is put back. With the option on, the default for every
  install, the room takes that change instead. Each now says so and says where to turn the
  option off (Configure → Comfort). Help text in setup, Configure and repairs is shorter:
  sentences that repeated a field's label or described older behavior are gone. The drift alert
  now ends "re-applying via the coordinator." instead of "re-applied", because it can go out
  before the head is written. An automation that matched the old text needs the new one.

- **A head that fails in an unexpected way no longer takes MXZ down with it.** A head whose
  integration raised an error other than Home Assistant's own (a bug in that integration, or a
  library's timeout passed through) made the room thermostats and the plan sensor unavailable,
  and the mode change it was part of was not recorded: the Shared mode select kept showing the
  old mode, no mode-change wait started, and the outdoor unit could reverse a second later. Now
  that head's room shows the command as rejected and is tried again at the next update, as for
  any refused command, and the change is recorded and held. The mode is now recorded before any
  head is sent it, so no head's answer, new input or reload can leave the record behind.

- **A cloud or generic head's refused write is tried again sooner.** When the head's
  integration refused a write batch, MXZ still waited out the whole confirm wait (90 seconds by
  default, up to 600) before sending it again, and the room's row read `pending`. It is now sent
  again once the write interval allows (60 seconds by default), with or without anything else
  happening in the house, and the row reads `unconfirmed`. A freeze floor or overheat ceiling whose command such a head refuses now reads
  held, as on a local head, instead of heat or cool.

- **A change at the head is no longer written over by a command MXZ planned before it.** With
  Accept changes made at the head on, a setpoint or off pressed at a head while MXZ's own command
  to that head was still waiting its turn (behind a slow head, a fan pick on the room's thermostat
  or a vane kick's cleanup) was overwritten when that command went out, so the press was lost. That
  waiting command is now dropped, and the press is adopted as usual. A press taken back within the
  5 seconds leaves nothing to adopt, and the room's own setting then still reaches the head.

- Docs and tests only: [docs/STATE-MACHINES.md](docs/STATE-MACHINES.md) lists every state machine in the integration, the invalid states found, and what became of each. The TLA+ model now checks an apply's commands as separate steps and changes made at a head, with two open findings on the latter waiting on a decision. The property rig's restart now drops everything MXZ keeps in memory and starts Home Assistant as a real restart does.
- Development only: `verification/instance/mxz-instance` runs this checkout's integration on a throwaway Home Assistant with invented heads, in a network namespace that has only loopback. It sets MXZ up through the real setup flow over Home Assistant's API, drives a room's run to its target, and keeps the event stream, the log, the recorder history and diagnostics. [verification/instance/README.md](verification/instance/README.md) says how to run it, and its feature map lists which journeys are proven so far.
- Docs only: the README is now a short store page. It opens with the Tesla comparison and a labelled simulation of the same three rooms, stock and with MXZ, then has a supported units table, one quick start, everyday use, five troubleshooting answers, and the newest release's What's new. What it moved went to [docs/FEATURES.md](docs/FEATURES.md) (cloud heads, dashboard cards), [docs/HOW-IT-WORKS.md](docs/HOW-IT-WORKS.md) (what MXZ does and why) and the new [docs/CREDITS.md](docs/CREDITS.md). Old links to the README's sections still land. The stale setup, Configure and dashboard screenshots are retaken on the throwaway instance with version-free names. The other 3.12 screenshots stay, including five that would need equipment the instance doesn't have (a head without heat and cool, an unavailable sensor, a fourth head, a lost head).
- Development only: the throwaway instance's equipment has an outdoor unit and room model for that simulation, off unless a demo journey turns it on, and the instance's environment now installs what its frontend needs to render a page.
- CI only: the HA 2026.10 qualification now exports a suite or fresh-boot log over 5 MiB whole, gzipped into the job log, instead of failing.
- CI and tests only: ruff moves to 0.17.4 in the CI tools and in each HA test-lane lock, ruff's target is now set to py312, and a new contract test checks that every test-requirement floor installs under each lane's lock. The pytest floors stay where the HA 2024.12.5 lock holds them.
- CI and config only: Dependabot no longer proposes pytest, pytest-asyncio or pytest-homeassistant-custom-component bumps, which the HA 2024.12.5 test plugin's exact pins cannot install, and the pre-commit ruff hook moves from 0.16.0 to 0.17.4 to match CI. Contract tests hold both.
- CI and tests only: hypothesis moves to 6.170.15 in the test requirements, each HA test-lane lock and the exact HA 2026.10 bundle. This supersedes Dependabot PR #111, which raised only the floor, so no lane lock could install it.
- Tests only: the CI suite and fresh-boot logs no longer print asyncio's debug-loop "Executing … took N seconds" warning or Home Assistant's "custom integration … not tested" warning, which repeat on every test. Tests and a failure's captured log still get both, and a contract test fails if either half goes. This brings both logs back under the 5 MiB CI log budget, which is unchanged.

## 3.21.0 (November 6, 2026)

A °F/°C switch now keeps what you saved and reloads MXZ by itself, and a slow local head no
longer reads as a manual fan pick. MXZ also offers **Download diagnostics** and raises repair
issues. Existing settings and defaults are unchanged, and no migration is needed;
[MIGRATION.md](docs/MIGRATION.md) lists what behaves differently.

- **A slow local head no longer reads as a manual fan pick
  ([F1](docs/formal/PARKED-FINDINGS.md)).** MXZ now remembers its older fan writes, per head,
  until the head's reports pass them. A report two or more writes behind isn't a hold, from a
  head that shows its writes in order or jumps to the latest. One that shows them out of order
  can still read as a pick, and so can an in-order head at one moment of a restart, both
  [listed](docs/formal/PARKED-FINDINGS.md#f1-limits). A speed MXZ didn't recently write is
  still held at once and across a restart. While a head is behind, a pick of one of those older writes reads as MXZ's own,
  and in one case that can outlast the lag by one pick. A head that has reported MXZ's last write
  still reads only the last two speeds as MXZ's own, with the next write in flight too, except for
  the first write after a restart, which can read one speed more. `NoFalseHoldTwoBehind` now holds in the
  TLA+ model, whose head only ever jumps to the latest; tests cover the in-order case.
- **A °F/°C switch converts what's saved.** A room's target, Heat to and Cool to, Freeze floor
  and Overheat ceiling, the Lowest and Highest setpoint, the Away limits, and the lockout and
  safety temperatures on Seasons keep their temperature: 59 °F is 15 °C, not 31 °C, and Lock out
  cool when the high is at most 50 °F is 10 °C, not 50 °C. A room's own drift number, Allowed
  drift, Mode switch threshold, and Let it get cooler by and warmer by, on Comfort and in each
  room's Uneven drift section, only scale. Each is converted once per switch, across repeats and
  restarts. From its first switch on, an entry stores a new `saved_temp_unit` key beside them; an
  entry that never switches isn't written. See [CONFIGURATION.md](docs/CONFIGURATION.md).
- **A live °F/°C switch reloads MXZ by itself,** so its entities show the new unit at once. A
  manual fan speed, the shared mode and the mode-change wait carry over. It no longer needs a
  manual reload or restart.
- **Docs.** On a cloud head, a manual re-pick of the same fan speed MXZ just wrote can't be told
  from MXZ's own write and is overwritten: this is the accepted exception, now in the README
  and [PARKED-FINDINGS.md](docs/formal/PARKED-FINDINGS.md).
- **Beta releases (docs and tooling only).** [RELEASING.md](docs/RELEASING.md) now covers the
  beta format (`3.21.0b1`, tag `v3.21.0b1`, a GitHub pre-release, the CHANGELOG staying under
  Unreleased) and how testers opt in through HACS. The `release-provenance` workflow fails unless
  the tag is `v` plus the manifest's version, and the release is a pre-release exactly when the
  version has `bN`.
- **Formal checks of the coordinator (tests and docs only, no behavior change).**
  [docs/formal](docs/formal/README.md) has a statechart and a TLA+ model of the mode
  arbitration, the mode-change hold, the door/window pause, the manual fan hold and restart
  continuity, with a new TLC workflow that isn't a required check. New Hypothesis property
  tests hold the same rules on the real integration on every lane, so the test locks now
  pin `hypothesis` and `sortedcontainers`. They turned up one finding: a local head that
  reports two different fan writes late could read as a manual hold
  ([F1](docs/formal/PARKED-FINDINGS.md), fixed above).
- **Tests.** The phase evidence test passes on pytest 9.2 (Home Assistant's dev test
  requirements), whose automatic ids drop long parameter values. It now sets its ids
  explicitly, so its collection line still outgrows the stdout buffer. No change to MXZ itself.
- **Cloud and generic heads (beta): a fan step no longer stalls behind a new setpoint when
  the last fan write wasn't confirmed yet.** The 3.20.0 fix covered a fan write already
  confirmed. If the new setpoint went out inside that fan write's own confirm wait, the
  speed the head was showing still read as an older state, so no fan decision ran until the
  setpoint's wait ended. Now the last fan sent stays current until a later write sends
  another. A late report of the fan it replaced is still ignored inside the wait, and a
  speed someone picks is still held and not written over.
- **Docs.** Generic heads have a [tested by users](docs/FEATURES.md#tested-by-users) list
  (none verified yet), and there is a new generic head report form.
  [RELEASING](docs/RELEASING.md) has a release cadence section: batched releases, betas as
  GitHub pre-releases, and a house hardware check plus the owner's OK for every release.
- **Diagnostics and repair issues (visibility only; control and defaults are unchanged).**
  MXZ now offers **Download diagnostics** for bug reports, with secrets removed
  ([what's in it](docs/TROUBLESHOOTING.md#download-diagnostics-for-a-bug-report)). It also raises a repair
  issue when a head is missing or unavailable, a room sensor is missing, or a configured
  entity was deleted, once that has lasted 15 minutes without a break, and clears it when
  the fault clears ([what each means](docs/TROUBLESHOOTING.md#repair-issues)).
- **Tests only:** the Home Assistant test lanes now run the newest patch of each line
  (2024.12.5, 2026.2.3, and 2026.9.4), with their locks regenerated. The minimum is still
  Home Assistant 2024.12.0; the integration itself is unchanged.
- **Tests only:** Dependabot is now set to ignore every dependency in the test-lane locks
  in `requirements/`, which GitHub documents as also covering security updates. Other
  dependencies keep their updates.
- **Tests only:** the restore-contract check of which test files are installed now finds
  Home Assistant's own pytest plugin under its new name, `pytest-homeassistant` (2026.11.0b4
  and later), as well as its older name and `pytest-homeassistant-custom-component`. With
  none of them installed it still fails. The integration itself is unchanged.
- **CI only:** a shared ruff configuration in `pyproject.toml` keeps today's rules, and CI
  now installs its lint tools from a hash-locked file, measures test coverage against a
  floor, and runs strict type checks. The integration's code gained only type annotations,
  so it behaves the same.

## 3.20.0 (November 3, 2026)

A room can pause while its door or window is open (optional, off by default). Resting
mode no longer cuts a room's run short, and the shared mode and its wait are kept better
across reloads, restarts and crashes. Existing settings and defaults are unchanged, and
no migration is needed; [MIGRATION.md](docs/MIGRATION.md) lists what behaves differently.

- **Door/window pause, per room (opt-in, off by default).** Name one door or window
  sensor for a room (a binary sensor, or one group of them) and turn on **Pause this room
  while it is open** (Configure → Rooms → the room → **Door/window pause**). Open for the
  open delay (60 s by default), the room's head goes straight to off, with no coil-drying
  fan run, and the room stops voting for heat or cool. Closed for the close delay (120 s
  by default), it resumes in the shared mode as it is then, with its fan and vanes as they
  were. A pause or resume never moves the mode-change wait. The room's own mode is never
  changed; its thermostat shows `paused_reason: door/window open` and `resumes_at`. A
  change on the paused head, or the room's new **window override** switch, runs the room
  anyway until the window closes. The pause is kept across reloads and restarts, an
  unavailable or unknown sensor never starts one, and optional notices are limited to one
  pause/resume pair per room every 10 minutes. A room gets the switch and a
  `binary_sensor.*_paused_open` only with the pause on; nothing changes for a room
  without it. The idea and its delays are from
  [@mikepell007](https://github.com/mikepell007)'s MIT
  [mxz_coordinator_blueprint](https://github.com/mikepell007/mxz_coordinator_blueprint).
- **Formal checks of the mode-change wait.** This is developer tooling, so nothing MXZ
  does changes. `verification/modehold` is a TLA+ model of the wait and the cool/heat
  arbitration across reloads, restarts, crashes and wall-clock steps, checked with TLC.
  `verification/run` runs it in one command (it needs Java, and it isn't in CI), and
  `verification/run mutants` breaks a copy of the code or the model and requires each
  check to catch it. `tests/test_modehold_properties.py` checks the arbitration rules on
  the real `logic.arbitrate` over every case in two tables. The `verify-mxz` skill drives
  the real integration with invented heads and keeps a JSON transcript of each step. The
  model found the three mode-hold problems fixed below, and their replays now run in
  `tests/test_modehold_findings.py`.
- **Verification.** The mode-hold model (`verification/modehold`) now has the door/window
  pause, with two new configs (`ci-openings`, `ci-openings-restarts`) and four rules: a
  paused room never votes, a pause never moves the hold, an overridden room is never
  paused before a close, and a pause never turns a room off. `verification/run` also runs
  the pause's tests, and its mutants include seven for the pause code and four for the
  model.
- **Resting mode no longer cuts a room's run short.** With Resting mode set to Cool or
  Heat, a room still running to its target in the other mode kept that mode only until it
  came back inside the Mode switch threshold; once the mode-change wait had passed,
  Resting mode took it and parked the head short of its target. Resting mode now waits
  until the room reaches its target. Another room's call for the other mode, or a pick on
  the shared-mode select, still takes the mode as before.
- **A mode a hands-off vote chose is remembered across a reload or restart.** When an
  enabled room then runs in it, the mode-change wait starts, as it already did without a
  reload or restart in between. Before, a reload or restart forgot that the vote chose
  the mode, and the room's next call the other way reversed the outdoor unit at once.
- **The shared mode is stored at once with the time of the last change.** The record that
  keeps the mode-change wait across restarts (3.18.0) now also keeps the shared mode,
  written at each change, and a start prefers it over Home Assistant's restore data
  unless that is newer. Before, a crash or power cut soon after a change could restart MXZ
  in the earlier mode, held there for the rest of the wait the change had started. A
  record written by an earlier version has no mode in it and is read as before.
- **Cloud heads (beta): fan boost no longer stalls behind a new setpoint.** After a heat
  or cool write that sent no fan, MXZ made no fan decision for that write's whole confirm
  wait (up to 10 minutes), so a boost step that came due waited, and a speed picked on
  the head was noticed only when the wait ended. Now a step that comes due inside that
  wait goes out on its own once the write interval allows, and a picked speed is held
  from the next plan. The 5-minute step limit and the write interval still apply, a
  write that sent a fan still waits out its wait, and an off or fan-only write never has
  a fan sent after it.
- **Cloud and generic heads (beta): a Setpoint drive offset you set follows a °F/°C
  switch.** It was kept as the same number, so 4 °F became 4 °C (held to 3). The room
  page now stores the unit beside the value (`drive_offset_unit`), and after a switch
  the offset is converted (4 °F drives by 2.22 °C, and the room page shows 2.22), held
  to the new unit's range. An offset left at its default still stores nothing and
  follows the unit. An offset saved before this has no unit stored and reads as before
  until its room page is saved again. On a rollback the unit key is ignored.
- **A saved Allowed drift that isn't a number no longer stops MXZ from loading.** It now
  reads as the default Allowed drift (1 °F, 0.5 °C) until you fix it. A saved Let it get
  cooler by or Let it get warmer by, global or for one room, that isn't a number already
  read as blank. All three are now named once in the log when MXZ loads, and the
  Configure menu still points to the page where you fix them. Defaults are unchanged.
- **`room_call` answers a held cool call over overlapping edges.** With a cool lockout on
  and the cool comfort edge below the heat comfort edge (negative bands, or a Heat to
  above Cool to), `logic.room_call` raised `ValueError`. Now cool stays held and heat
  starts only at or below the cool comfort edge. MXZ itself never passes those values, so
  nothing changes on a running system.
- **Docs.** The README's Configure table names every setting and section on a room's
  page, including **Let its own remote run it while disabled** and **Freeze floor and
  overheat ceiling**. The Mushroom card note now says its 2-second wait is a default a
  theme can change. The 3.9.0 notes list its CONTRIBUTING.md change again.
- **CI:** `actions/checkout` moved to v7.0.1 and `actions/setup-python` to v7.1.0, both
  still pinned to commit SHAs.

## 3.19.0 (November 3, 2026)

A room thermostat shows a change at once, and changing an MXZ entity's ID no longer acts
like a restart. Settings, defaults, and what MXZ sends the heads are unchanged, and no
migration is needed.

- **Release downloads you can check.** Each published release gets
  `mxz_coordinator.zip`, the `custom_components/mxz_coordinator` folder at that tag, with
  a GitHub build-provenance attestation. Check a download with
  `gh attestation verify mxz_coordinator.zip -R dkpnw/ha-mxz-coordinator`; see
  [Verifying a release download](docs/RELEASING.md#verifying-a-release-download). HACS
  still installs from the repository as before.
- **CI:** every action is pinned to a commit SHA, and the CI contract tests check those
  pins. Dependabot proposes weekly updates for the actions and the pip test
  requirements. The per-lane Home Assistant locks under `requirements/` are left out:
  they are only changed on purpose.
- **Repository:** a security policy ([SECURITY.md](SECURITY.md): report a vulnerability
  privately from the Security tab), CODEOWNERS, a pull request template, and a bug
  report template.
- **Tests:** entity ID renames. New tests rename every MXZ entity, both the way Home
  Assistant does today (remove and add again) and the way 2027.11 will (in place,
  without running MXZ's add and remove steps). They check that every control still
  acts on its own room under the new ID, and that a rename changes nothing else: every
  value, everything MXZ remembers, and a paused run. Both ways pass (see Fixed).

### Fixed

- **Changing an MXZ entity's ID no longer acts like a restart.** Home Assistant renames
  MXZ's entities by removing them and adding them again, and MXZ treated that as a
  fresh start. On Home Assistant before 2026.11, renaming a room's target number could
  change the target to the head's current setpoint. On every version, renaming the
  switches could make MXZ forget a run paused by a mode conflict, and on 2026.11 and
  later, renaming a Fan auto switch made MXZ check a held fan speed again as it does
  after a restart. Before 2026.11, changing an ID back to an earlier one could also
  bring back the values from before the first change. Now a rename only changes the
  ID. A restart or a reload still restores everything as before.
- **A room thermostat shows a change at once.** A dashboard card (Mushroom, tile) used
  to show a room's old mode or setpoint until the plan that follows a change finished,
  up to 10 seconds later on a test install, so a second tap could undo the first. Now
  the new mode (Off, Heat/Cool or Dry), target, or Heat to and Cool to shows at once,
  whether it was set on the thermostat or on the room's enable switch or number. Dry
  shows from the moment it is picked, and Heat/Cool or Off from Dry shows at once too.
  What MXZ sends the heads, and when, is unchanged.
- **A Dry pick that doesn't take leaves Dry at once.** If the head refused Dry, or didn't
  report it within the pick's wait (60 seconds, or a cloud room's confirm wait if
  longer), the thermostat kept showing Dry until the plan that follows ran, up to 10
  seconds later. It now shows Heat/Cool at once. What MXZ sends the heads, and when, is
  unchanged.
- **The thermostat's action follows Dry at once.** Right after Dry was picked, the
  thermostat could show Dry with `idle` while the head was already drying, and after
  Heat/Cool from Dry it could show `drying`, until the plan that follows ran. The action
  now follows the same Dry as the mode: the head's own action (`drying` once it is in
  Dry) from the pick, and the plan's action from Heat/Cool or Off. A head being parked
  for heat still shows `idle`. Display only.
- **README:** a Dashboard cards section with a Mushroom climate card setup tested with
  Mushroom v5.2.3. It notes that the card's + and - buttons wait about 2 seconds after
  the last tap before sending the setpoint; that wait is the card's, not MXZ's.
- **Tests:** a restart part way through the mode-change wait, at the default 600
  seconds, in both directions. A change, 400 seconds, the room now wants the other
  direction, a restart: the mode holds, and still holds 10 seconds before the end. Once
  the wait is over, the change goes through and its new time is stored.
- **Tests:** a Dry pick the head refuses, or never reports, shows Heat/Cool before the
  plan that follows runs. The thermostat's action shows `drying` at once on a pick, and
  stops at once on Heat/Cool from Dry. Each test failed before its fix.

## 3.18.0 (November 2, 2026)

Comfort priority (off by default) and a mode-change wait that survives restarts.
Existing installs keep their settings; with no Comfort priority entity set, MXZ decides
exactly as before. See [docs/MIGRATION.md](docs/MIGRATION.md).

- **The mode-change wait survives a reload or restart.** The wait between two cool/heat
  changes (Minimum time between mode switches, 600 seconds by default) used to start
  over every time the integration reloaded or Home Assistant restarted, so a house that
  needed to switch could wait the full 10 minutes again. MXZ now stores when the last
  real change happened and, after a reload or restart, waits only for what is left.
  A fresh install, and the first start after this upgrade, have no stored change and
  don't wait. A stored time in the future (the clock was set back) counts as now, so
  the wait is never longer than the setting. The setting and its default are unchanged.
- **The wait shows on each room thermostat.** `mode_change_hold_remaining` is the whole
  seconds left as of the thermostat's last state update, not a live countdown (`0` when
  the mode may change now), and `mode_change_hold_until` is the exact time the wait
  ends, in UTC (`null` when there is none). Both clear on time when the wait ends. There
  is no button to skip it.
- **CI:** the normal test-suite step may run for 600 seconds instead of 300, as the
  fakeboot step already does. A test job that runs both may take 35 minutes instead of
  25.

### Added

- **Comfort priority (off by default).** Each room can have an optional **Comfort
  priority** entity, in Configure → Rooms → (room), under Safety priority. When rooms want
  opposite modes, a room whose entity is `on`, or reads a higher number, goes ahead of
  rooms with less; rooms with the same value keep the room order. It can be an on/off
  entity (`binary_sensor`, `input_boolean`) or a number entity (`number`,
  `input_number`, numeric `sensor`). A reading that is unavailable, unknown, missing,
  negative or not a number counts as no priority, so it can move a room up but never
  down. Freeze floors, Safety priority rooms, overheat ceilings and the mode-switch wait
  still come first, and a room run from its own remote still never beats an enabled
  room's real call. An on/off entity that has been `on` for longer than the new
  **Comfort priority stale limit** (Configure → Comfort → Advanced; 12 hours when blank,
  0 for no limit) stops counting. The plan's room rows show `comfort_priority_entity`,
  `comfort_priority` and `comfort_priority_status`, and `mode_by_comfort_priority` is
  true only when comfort priority changed the mode. With no entity set, MXZ decides and
  stores exactly what it did before. The idea is
  [@csingley](https://github.com/csingley)'s comfort priority rank in
  [ha-climate-zone-sequencer](https://github.com/csingley/ha-climate-zone-sequencer)
  (commit f911e4a); no code was copied. Not tested on hardware yet. See
  [Comfort priority](docs/FEATURES.md#comfort-priority).

## 3.17.0 (November 2, 2026)

Generic heads (beta), off unless you choose them, and cleanup after 3.16.0. Existing
installs run exactly as before, with the same defaults, and need no migration.

**Generic heads are a beta and untested on our side.** We have no non-Mitsubishi unit, so
only the automated test suite, on invented heads, covers them. If you try one, please
[open an issue](https://github.com/dkpnw/ha-mxz-coordinator/issues) or post on the
[forum thread](https://community.home-assistant.io/t/one-temperature-per-room-on-a-mitsubishi-mxz-multi-split-mxz-coordinator-hacs/1018382), whether it worked or not.

- **Generic heads (beta).** A third head type, next to Local and Cloud (beta), for any
  Home Assistant `climate` entity that offers heat and cool and isn't a Mitsubishi head.
  Choose it with **Generic heads (beta)** on setup's first page, or **Head type** on a
  room page; nothing suggests it. MXZ drives it as a cloud head (mode on its own call,
  one setpoint past the target by the drive offset), with a 30-second write interval and
  confirm wait by default. Only being unavailable for 15 minutes takes it out of MXZ's
  control; a head that sends nothing for hours while idle is still controlled. A generic
  head can have an entry of its own (one head); one local or cloud head is still refused.
  A head without heat and cool, or without off or fan only, is refused in setup and on
  its room page, and an ESPHome head can't be generic. Missing fan modes, step, current
  temperature, `hvac_action`, dry or swing make MXZ do less, never fail. Tested on
  invented heads only. See [Generic heads (beta)](README.md#generic-heads-beta).
- **Apple Home note.** The Allow Dry mode note now says only that Apple Home may show a
  Cool choice for that room. Auto was always there. Changed in the README, FEATURES, and
  the room page's help text.
- **Docs.** FEATURES says a dual-setpoint room's thermostat shows its Heat to and Cool
  to, not one target. CONFIGURATION says a cloud head's drive offset that you set isn't
  converted if Home Assistant switches between °F and °C. The README says that inside a
  cloud head's confirm wait, a fan boost step and a fan speed you pick wait for the wait
  to end.
- **Tests.** New tests cover the action vote's settle wakeup (a parking room arms none,
  one still due at unload computes nothing, and one that fires early re-arms for the
  rest), a head report that changes only the temperature asking for no refresh, and a
  cloud fan step waiting out the confirm wait of a write that sent no fan. The invented
  heads of the issue-25 harness use Home Assistant's new `native_` temperature names.
- **Code tidy.** Allow Dry's step that decides held or parked no longer reads a floor
  list the rooms' calls already include. The plan is the same.
- **CI.** A failed pass's log tail is capped at 64 KiB as well as 200 lines, and the
  fresh-boot clock reads its two-minute uptime again as each test starts.

## 3.16.0 (November 1, 2026)

New rooms now start with a 45 °F (7 °C) freeze floor and a 6-hour sensor freshness limit.
Existing rooms are unchanged; you can set both on the room page.

- **Defaults for new rooms.** A room that setup or Reconfigure creates stores a freeze
  floor of 45 °F, or 7 °C on a Celsius system, with no overheat ceiling, and a sensor
  freshness profile of Maximum age 360 min on the **Every update is a new reading**
  basis (startup grace defaults to the same 6 h). They are ordinary values, shown on the
  room page (Configure → Rooms → (room)), editable and clearable; a cleared one stays
  cleared. The setup and Reconfigure summaries list them for each new room.
- **Existing rooms are unchanged.** Nothing supplies these values at runtime and the
  config entry stays at version 2.2: a room saved before 3.16.0 keeps exactly what it
  stored, and saving any Configure page, the room's own page included, adds nothing.
- **A stale sensor's floor notice says what to do.** When a room's sensor goes stale,
  the floor's blind notice names the window that ran out (6 h on a new room) and the two
  fixes: clear the room's Maximum age, or use a sensor that reports periodically. A
  sensor that reports only when its reading changes can go stale in a room that holds
  steady. The room page's help text for both settings says the same.
- **Dry on the room thermostat.** With **Allow Dry mode** on, for a head that lists
  `dry`, the room's MXZ thermostat offers Dry beside Off and Heat/Cool. Picking it
  enables the room and sends the head `dry` once, with no fan, vane or setpoint write (a
  fan speed you picked is kept); from then on it is the 3.15.0 Dry: the room's target
  waits, the head votes cool, and heat for another room parks it with one notice. The
  thermostat shows Dry whenever MXZ keeps the head in Dry, a Dry set on the head's own
  remote included. Heat/Cool takes the head back to the room's plan; Off turns the room
  off. Dry is still offered with Cool lockout on, and a stale room sensor doesn't end it.
  Turning the option off, or a head that stops listing `dry`, ends Dry with one notice.
  A room without the option, every room saved before 3.15.0 included, offers Off and
  Heat/Cool exactly as before. Requested by @WhimsySpoon on the
  [Home Assistant forum](https://community.home-assistant.io/t/1018382/14).
- **Apple Home note.** The docs and the Allow Dry mode help text now say that Home
  Assistant's HomeKit bridge shows Dry as Cool, so Apple Home may show a Cool choice (and
  Auto) for a room with the option on; leave it off if you use Apple Home and don't need Dry.
- **Tested** with the full test suite (2750 tests, full and fakeboot) on every supported
  Home Assistant lane, and on hardware: on the Bedroom CN105 head on a house system on
  2368dfa, upgrading an existing room added no settings, picking Dry sent one `dry` with
  no fan, vane or setpoint write, a fan pick in Dry was kept, Dry and a manual fan pick
  survived a Home Assistant restart with no writes to the head, Heat/Cool and Off worked,
  and turning Allow Dry off put the head back on plan with one notice. **Not tested** on
  hardware: the defaults on a newly added room, and how Apple Home shows Dry.

## 3.15.0 (October 30, 2026)

Allow Dry mode, opt-in per room. Nothing changes for a room until you turn it on.

- **Allow Dry mode.** A new per-room option (Configure → Rooms → (room)), off by default
  and shown only for a head that lists `dry`. Off, a head put in `dry` is put back after
  about 20 seconds, as before. On, while the room is enabled, a head someone puts in Dry
  stays there: MXZ sends it no mode, setpoint, fan or vane write, the room's target waits
  (its demand reads `neutral`), and the head is a cool vote at the rank of a head run from
  its own remote, below any enabled room's heat or cool call, a Safety priority want and
  a tripped freeze floor; the room's own Safety priority sensor doesn't raise it, and Cool
  lockout blocks it. When another room wins heat, MXZ parks the Dry head at its idle
  setting and sends one notice, and never turns Dry back on (MXZ never sends `dry`, so an
  ESPHome head's commands are unchanged). Leaving Dry starts the coil-dry run, as leaving
  cool does. A fan speed picked in Dry is held like any manual pick. After a restart a
  head still in Dry is left alone and votes again. Cloud heads follow the same rules, and
  a report of Dry inside a confirm wait isn't taken as someone's Dry. The plan's row for
  such a room adds `allow_dry`, `dry` (`held` or `parked`) and `dry_vote`, and its
  thermostat shows `drying`. Prompted by a tip from @mikepell007 on the
  [Home Assistant forum](https://community.home-assistant.io/t/1018382).
- **Clearer coil-dry label.** The idle choice **Off after drying** is now **Dry the coil
  (fan only), then off**, in the UI, its translation and the docs, so it isn't mistaken
  for the heads' Dry mode. Still stored as `off_after_dry`; nothing migrates.
- **Tested** with the full test suite (2701 tests, full and fakeboot) on every supported
  Home Assistant lane, and on hardware: on the Bedroom CN105 head on a house system on
  39b008c, with Allow Dry off a head put in Dry was put back (in about 34 seconds), with it
  on MXZ left Dry alone with no writes, leaving Dry ran the 10-minute coil dry, and a manual
  fan pick survived a Home Assistant restart. **Not tested** on hardware: Dry as a cool
  vote (the house's seasonal Cool lockout was on) and parking a Dry head when another room
  wins heat; both are covered by the test suite only. MXZ-run dehumidifying to a humidity
  target is not part of this release.

## 3.14.0 (October 29, 2026)

Cloud heads (beta). They add a head type and three cloud settings to a room's page.
Nothing changes for an existing room until you set it to cloud, and ESPHome (CN105) heads
are always driven as before.

- **Cloud heads (beta).** A head that reaches Home Assistant through a cloud integration
  (MELCloud, or Kumo Cloud through comfort_HA or hass-kumo) can now be coordinated as a
  cloud head, opt-in per room. Setup asks about each head from the `melcloud`,
  `kumo_cloud` or `kumo` integration with **Cloud (beta)** filled in for you to confirm;
  any room can be set on its page (Configure → Rooms → (room) → **Head type**). An ESPHome
  head is always local, and an existing room stays local until you choose otherwise: a
  room's page shows Local until you choose Cloud (beta) there, so saving it for anything
  else never makes a room cloud. For
  a cloud head MXZ sends the mode on its own call, then one setpoint (never a low/high
  pair) pushed past the target by the room's **Setpoint drive offset** while the room runs
  (2 °F / 1 °C by default, 0 for the bare target), rounded to the head's own step and
  kept inside its limits; the room sensor still decides when the room is done. It writes
  a head at most once per **Write interval** (60 s, 30-300 s), sending the newest change
  when the interval ends, and waits a **Confirm wait** after each write (90 s, up to 600 s)
  in which it sends nothing again and reads a report of an older state as late, not as
  someone's change, so a late poll can't start a fan hold or an off-while-running alert.
  Fan boost steps one speed at most every 5 minutes. After a restart or reload MXZ holds
  each cloud head for one confirm wait, in which an own-remote room whose cloud head is
  under its own remote has no vote. A head unavailable for 15 minutes, or silent for 35 (Home
  Assistant's own MELCloud integration reports a quiet head every 15 minutes), is not
  controllable: MXZ stops writing it, its room's call stops counting toward the
  shared mode (unless the room's Safety priority sensor is on), and a repair issue says so
  until it reports again. Off for cloud heads in this beta: vanes and the vane kick, the
  airflow (stage) sensor, dual setpoint, and a vote only while running (own-remote rooms
  vote by mode); a freeze floor over a person's own run ends with the head off rather than
  handed back. The room's row on the plan sensor shows `head_type: cloud`,
  `cloud_status` (`pending`, `confirmed`, `unconfirmed` or `not_controllable`),
  `cloud_pending_until`, `cloud_confirmed_at` and the three settings; a local room's row is
  unchanged. Tested on invented heads that behave like comfort_HA (drops the mode inside
  `set_temperature`, 1 °F step, no `hvac_action`, late reports) and MELCloud (0.5 °C step,
  reports when polled, drops writes when rate limited, goes unavailable), not yet on a
  real cloud head; a new issue form, **Cloud head beta report**, asks for what we need
  to know. The idea and the setpoint drive offset, with its 2 °F and 90-second defaults,
  come from @mikepell007's MIT-licensed
  [mxz_coordinator_blueprint](https://github.com/mikepell007/mxz_coordinator_blueprint),
  reimplemented here with no blueprint code. Prompted by @mw1029's report on the
  [Home Assistant forum](https://community.home-assistant.io/t/1018382).
- **Tested** with the full test suite (2660 tests, full and fakeboot) on every supported
  Home Assistant lane, and on hardware: the Bedroom CN105 head on a house system on
  57cd00b stayed local, with the same single call, voting, hold and drop as before. **Not
  tested** on a real cloud head: that hardware check was waived because the test house
  has no cloud heads.

## 3.13.2 (October 29, 2026)

A wake-up fix for heads from cloud integrations, and test-only preparation for Home
Assistant 2026.12. No setting or default changes.

- **A head from a cloud integration wakes from `fan_only` or `off`.** MXZ woke a parked
  head with one `climate.set_temperature` call carrying both the mode and the setpoint.
  ESPHome, which runs the CN105 heads, applies the mode from that call. Kumo Cloud heads
  through comfort_HA drop it, so MXZ could park them but never wake them. For a head
  whose climate entity is not on the ESPHome platform, MXZ now sends
  `climate.set_hvac_mode` first, then `climate.set_temperature` with only the setpoint.
  If the mode call fails, MXZ sends no setpoint, logs the error and tries again at the
  next update. ESPHome heads, and heads with no entity registry entry, get the same single
  call as before. The suite's CN105 test heads now register on the ESPHome platform, so the
  existing tests keep checking those calls. This fixes the wake-up only; fuller cloud-head
  support is still in progress. Tested on invented heads, not yet on a cloud head.
  Reported by @mw1029 on the
  [Home Assistant forum](https://community.home-assistant.io/t/1018382).

- **The invented test heads use Home Assistant's new climate temperature names.** Home
  Assistant 2026.11 renamed a climate entity's temperature members `native_*` (such as
  `native_target_temperature_low`) and logs a deprecation for code that still writes or
  defines the old ones, which stop working in 2027.11. MXZ's own thermostats moved in
  3.12.0. On the 2026.12 development core, the test heads' old names logged thousands of
  such warnings, many naming MXZ because the heads write them inside commands MXZ sends.
  The heads now stand on a shared test base and use only the new names. On Home
  Assistant 2024.12 to 2026.10, which know only the old names, the base stores each new
  name under the old one.
- **Tested** with the full test suite on Home Assistant 2024.12.0, 2026.2.3, 2026.9.0,
  2026.10.4, a 2026.11 development build, and a 2026.12 development build. **Not tested**
  on hardware: the ESPHome (CN105) path is unchanged.

## 3.13.1 (October 28, 2026)

Fixes and cleanups after 3.13.0. No setting or default changes.

- **A head starting or stopping a run counts at once.** In a room run from its own remote
  whose vote counts only while its head runs, the vote now counts on the head's first
  heating or cooling report (unless that report comes just after a mode change; see the
  next item). It also ends on the first report that leaves the run (such
  as `fan_only`, another mode, or `off`), and its 10-minute hold starts on the first
  `idle` report. Before, such a report could wait out Home Assistant's 10-second refresh
  cooldown when something else had just asked for a recompute: the mode change that set
  the head going, or a room's sensor report. On hardware that was about 4 seconds for a
  start and about 5 seconds for `fan_only` or `idle`. MXZ still sends the head nothing.
- **A run reported just after the head's mode changes counts only if it lasts.** On
  hardware, MXZ ran a room's head in heat, parked it off when the room was disabled, and 3
  seconds later a remote set it to cool. The head reported `cooling` 0.3 seconds after
  that, left over from the heat run, and `idle` 5 seconds later. It really started
  cooling 100 seconds on. MXZ counted a cool vote and then held it for 10 minutes. Now a
  `heating` or `cooling` report within 15 seconds of the head's mode changing (any change,
  MXZ's own off included) counts only if the head is still running when those 15 seconds
  end, and MXZ recomputes at that moment without waiting for another report. Stopping
  inside them starts no hold. Every real start seen on that hardware came 10.6 to 16.7
  seconds after a mode change, so a real start counts at most about 4 seconds later.
  Unchanged: a start in a mode the head has been in for longer, stops, `fan_only`, `off`,
  the 10-minute hold, Safety priority votes, and the default vote by mode.
- **Such a room's head asks for a recompute only once it is released.** Before MXZ's off
  lands, the head has no vote, so its `hvac_action` changing no longer recomputes. That
  off landing now also ends any run MXZ drove on the head. Before, a person turning the
  head back to heat or cool before the next recompute (up to 10 seconds in 3.13.0) could
  read as that run stopping and hold a vote for 10 minutes.
- **The plan sensor no longer reads `cool` for a moment on a reload.** On every reload,
  such as an options save, it published the placeholder plan made before any setting had
  restored, whose shared mode is always `cool`, then the real plan a few milliseconds
  later. It now stays unavailable until the first plan computed from the restored
  settings. No head was ever commanded from that placeholder.
- A head's record no longer keeps a stale run or hold from a sighting without a time.
  MXZ itself always passes one.
- **Docs.** The FAQ for a head that looks off in an enabled room now sends you to sensor
  health, the standby hold, waiting, and command status first. The setpoint explanations
  are scoped to rooms with one target and say that a dual-setpoint room uses Heat to while
  heating and Cool to while cooling. MIGRATION's `mode_by_safety` note includes tripped
  freeze floors and overheat ceilings, and the plan screenshot's alt text includes its
  Friendly name and Icon lines.
- **Tested** with the full test suite on Home Assistant 2024.12.0, 2026.2.3, 2026.9.0,
  2026.10.4, and a 2026.11 development build, and on a two-head system in cool: a start
  after a mode change counted about 15 seconds later, a start in the same mode at once,
  and three left-over run reports just after a release (one heat, two cool, each about
  5.4 seconds long) counted no vote and started no hold.

## 3.13.0 (October 28, 2026)

A room run from its own remote can now count its vote only while its head is actually
running. It's off by default, so nothing changes until you choose it.

- **A room run from its own remote can count its vote only while its head runs.** A new
  per-room setting in Configure → Rooms → (room), **While its own remote runs it, its
  vote counts**: **Whenever it is set to heat or cool** (the default, today's behavior,
  stores nothing) or **Only while it is heating or cooling**. With the second, the head's
  heat or cool vote counts only while its own `hvac_action` reports it running that way,
  and for 10 minutes after it stops, so a head idle at its own setpoint stops holding the
  outdoor unit against a room that needs the other mode. A mode and action that disagree
  (the action lagging a mode change for a poll, such as `off` while still `heating`) never
  start, extend, or restart a vote or its hold; a running head that reports the opposite
  action in the same mode is treated as stopped. A head that reports no `hvac_action` counts by its mode. Safety priority, the
  enabled-room tiers, the lost-head vote, and the freeze floor and overheat ceiling are
  unchanged, and MXZ sends the head nothing for this. The plan's room rows gain
  `vote_basis` and `vote_hold_until` for rooms set to it. See
  [Count its vote only while it runs](docs/FEATURES.md#count-its-vote-only-while-it-runs).
  Reading votes from observations is
  [@csingley](https://github.com/csingley)'s idea (ha-climate-zone-sequencer
  [f911e4a](https://github.com/csingley/ha-climate-zone-sequencer/commit/f911e4a1cb70ea247205491719bb2295e2a8ebbd),
  "derive zone votes from observations, not event recency"); the action filter is
  MXZ's extension.
- **Tested** with the full test suite on Home Assistant 2024.12.0, 2026.2.3, 2026.9.0,
  2026.10.4, and a 2026.11 development build, and on hardware on a two-head system in heat
  (October 28, 2026): the vote counted while the head heated, held 10 minutes after it
  went idle, cleared the hold when it heated again, and dropped at once when the head was
  turned off or to fan only. MXZ sent the head nothing. **Not tested** on hardware: the
  cool side and the safety-priority room while idle (covered by automated tests).

## 3.12.0 (October 27, 2026)

Ready for Home Assistant 2026.11, with no change to settings or to
how MXZ controls your heads. The minimum is still Home Assistant 2024.12.0.

- **No deprecation warnings on Home Assistant 2026.11.** Home Assistant 2026.11 renames
  the temperature properties a thermostat reports, and logs a warning for every
  integration still using the old names, which stop working in 2027.11. The room
  thermostats use the new names on 2026.11 and later, and the old ones before it, and
  MXZ reads each head's temperature unit the same way, so MXZ logs no such warning.
  A head integration that hasn't moved to the new names yet can still log its own.
- **A `temperature_unit` attribute on every thermostat (Home Assistant 2026.11).**
  Home Assistant itself adds it to every climate entity, MXZ's room thermostats and
  your heads alike: the unit your system uses (°F or °C). MXZ adds nothing of its own.
- **Names you type into an entity's settings (Home Assistant 2026.11).** Home Assistant
  now puts the device name in front of them, so a room target you rename to
  "Kids' comfort" shows as "MXZ Coordinator Kids' comfort". A name you typed before
  upgrading keeps showing as you typed it, also after you rename or reorder rooms.
- **Tested** with the full test suite on Home Assistant 2024.12.0, 2026.2.3, 2026.9.0,
  2026.10.4, and a 2026.11 development build (commit 3c9da83). **Not tested** on
  hardware or on a released 2026.11.

## 3.11.1 (October 24, 2026)

A docs-only release: no code, settings, or behavior change.

- **The README displays properly in HACS.** HACS couldn't show the logo or the setup
  and Configure screenshots from the README, so they showed as stray text or blank
  boxes. The logo is now one banner that reads on both light and dark themes, and every
  HTML image and the License badge use full web addresses.
- **Install from the HACS default store.** MXZ Coordinator is in HACS's default list
  now, so [Install](README.md#install) says to search HACS for **MXZ Coordinator** and
  select Download, with no custom repository to add, and the HACS badge reads Default
  ([#47](https://github.com/dkpnw/ha-mxz-coordinator/pull/47)).

## 3.11.0 (October 23, 2026)

- **A lost head's vote goes stale, then expires.** When a head drops off the network
  (`unavailable` in Home Assistant, or gone from it), its room's last vote keeps
  counting, marked stale, for a time limit, and then expires. While it's stale, a room
  run from its own remote keeps the heat or cool its head last showed, and an enabled
  room keeps its demand in the heat-versus-cool decision, so a short dropout doesn't
  swing the shared mode. Once it expires, the room stops holding the shared mode, so MXZ
  can switch it for a room that needs the other mode. A head that comes back counts
  again at once. Before this, a room run from its own remote lost its vote the moment
  its head went unavailable, and an enabled room held the shared mode for as long as its
  head was gone. An enabled room whose Safety priority sensor is `on` keeps its want
  after the limit, and a tripped freeze floor or overheat ceiling is never dropped by
  it. None of it is saved: after a restart or reload, each head starts `unknown` until
  it is seen. The approach, and its live, stale, expired, and unknown votes, are adapted
  from [@csingley](https://github.com/csingley)'s MIT-licensed
  [ha-climate-zone-sequencer](https://github.com/csingley/ha-climate-zone-sequencer)
  (commit
  [f911e4a](https://github.com/csingley/ha-climate-zone-sequencer/commit/f911e4a1cb70ea247205491719bb2295e2a8ebbd));
  [NOTICE](NOTICE) carries its MIT notice. See
  [When a head goes unavailable](docs/FEATURES.md#when-a-head-goes-unavailable) and
  [When a head goes unavailable (3.11.0)](docs/MIGRATION.md#when-a-head-goes-unavailable-3110).
- **Keep a lost head's vote for**, a new setting in Configure → Comfort → Advanced: how
  long a lost head's vote counts, 1 to 240 minutes. Blank uses 30 minutes, the same
  default as ha-climate-zone-sequencer's, and leaving it untouched stores nothing.
- **Each room shows its vote status.** Each room in the plan sensor's `zones` list shows
  `vote_status` (`live`, `stale`, `expired`, or `unknown`) and `lost_since`, the time
  MXZ lost sight of its head. See
  [Diagnose a room that is waiting](docs/TROUBLESHOOTING.md#diagnose-a-room-that-is-waiting).
- **A lost head keeps running its last command.** A head that loses its connection to
  Home Assistant doesn't take MXZ's commands, and Mitsubishi's outdoor unit stays in
  that head's mode. So after the vote expires, a room that needs the other mode may wait
  in standby until the head reconnects or is turned off at the unit.
- **Hardware test.** On the maintainer's two-head system, running this release's code
  before the version bump, with Keep a lost head's vote for set to 3 minutes: one room,
  heating, held the shared mode while the other waited to cool. The heating room's head
  was taken offline by disabling its ESPHome entry. Its vote went stale and kept holding
  heat, then expired after the limit, and MXZ switched the shared mode to cool and sent
  the waiting room cool. That room still sat in standby for nearly 5 minutes, because
  the offline head kept heating the whole time it was gone, about 7.5 minutes, so the
  outdoor unit stayed in heat. When the head reconnected, MXZ turned it off and the
  waiting room started cooling. No faults were seen. With the head offline across a
  reload of MXZ, its vote read `unknown`, then expired after the limit, and it was
  `live` again once the head returned. A 60-minute run with both heads connected kept
  every vote `live`, and every plan update in it came from a room sensor, with no timed
  recomputes added. Saving the setting's page untouched changed nothing, and 0 and 241
  were refused. After the test, the previous install was put back, and its MXZ settings
  matched the backup apart from their saved time. **Not tested on hardware:** a room run
  from its own remote (none was set up on the maintainer's system), a head reading
  `unknown` (tests cover it), and a full Home Assistant restart with a head offline.

## 3.10.0

- **Opt-in dual setpoint, per room.** For power users who'd rather give a room a range,
  the way an ecobee or a Nest does: each room's page in Configure → Rooms → (room) has a
  new, collapsed **Dual setpoint** section with **Use separate heat and cool
  setpoints**. It's off by default, so nothing changes unless you turn it on, and a room
  that never turns it on is exactly as before. Turned on, the room gets **Heat to** and
  **Cool to** numbers, and its thermostat shows a range instead of one target (still
  `heat_cool`, with MXZ choosing heat or cool for the shared outdoor unit). It heats
  when it falls below Heat to by its drift and runs back up to Heat to, and it cools
  when it rises above Cool to by its drift and runs back down to Cool to. The two stay
  at least 2 °F (1 °C) apart, and moving one too close pushes the other. The room's
  target number stays: it shows the middle of the range, and writing it slides the whole
  range, keeping its width, so presence automations keep working. Assist can't set a
  range; write the room's target number instead. The idea comes from
  [@csingley](https://github.com/csingley)'s dual-setpoint proposal
  ([#35](https://github.com/dkpnw/ha-mxz-coordinator/pull/35)). See
  [Dual setpoint](docs/FEATURES.md#give-a-room-separate-heat-and-cool-setpoints-dual-setpoint)
  and [Dual setpoint (3.10.0)](docs/MIGRATION.md#dual-setpoint-3100).
- **Switching it on or off applies in place.** A room page saved with only the toggle
  changed is applied without a reload: the room's thermostat stays available, the other
  rooms keep their runs, and Apple Home picks up the range (or the single target again)
  without a reload of the HomeKit bridge. A save that mixes it with other changes, such
  as the room's uneven drift on the same page, reloads the integration as every other
  save does. After such a save, reload the HomeKit bridge (Settings → Devices & services
  → HomeKit Bridge → Reload) or restart Home Assistant so Apple Home shows the change.
- **One target stays the default.** [CONTRIBUTING.md](CONTRIBUTING.md) now says a dual
  setpoint is supported as a per-room opt-in, in place of 3.9.0's stance that MXZ
  wouldn't add one. MXZ won't make it the default, and won't add simultaneous heat and
  cool or the heads' hardware Auto.
- **Hardware test: the heat side.** On the maintainer's two-head MXZ (Home Assistant
  2026.10.2), running an earlier build of this release with one room switched on:
  turning it on started the room's 65 °F target as 64–66 °F, with its Heat to and Cool
  to numbers, and left the other room as it was. With eco off, the room at 62.2–62.4 °F,
  and the outdoor unit already heating, a 62–64 °F range stayed idle (heat starts below
  61.5), and a 63–65 °F range started heating it at once, with the head set to 63–65 °F.
  At 64–66 °F the room also asked the outdoor unit for heat, and the head got 64–66 °F.
  The minimum gap, the push, and the refusals worked as described; writing the target
  number slid the range and kept its width; eco ignored the range and showed the eco
  band, 50 and 78; and turning it off set the target to 65 and removed the two numbers.
  That run also found that the HomeKit bridge didn't rebuild its accessory with the
  range: the reload after the save left the thermostat briefly unavailable, and the
  bridge's store wasn't rewritten. That's why a switch saved on its own now applies in
  place. A recheck of the release code kept the thermostat available through the switch
  on and off, and the HomeKit bridge's store was rewritten with the heating and cooling
  thresholds, with no bridge reload and no restart. **The cool side isn't
  hardware-tested yet**: the room was at 62 °F in October, so no cooling run and no
  switch between heating and cooling were tried (tests cover those). Apple Home was
  checked from the HomeKit bridge's store, not on an iPhone, and Google Home and Alexa
  weren't checked in their apps. °C and two dual-setpoint rooms at once weren't tested
  on hardware.

## 3.9.0

- **Per-room uneven drift.** Each room's page in Configure → Rooms → (room) has a
  collapsed **Uneven drift** section with that room's own **Let it get cooler by** and
  **Let it get warmer by**, blank by default. At release, only a room's own Let it get
  cooler by had been tested on hardware. See
  [Per-room uneven drift](docs/FEATURES.md#per-room-uneven-drift) and
  [Per-room uneven drift (3.9.0)](docs/MIGRATION.md#per-room-uneven-drift-390).
- **Each room shows its start points** (`heat_start`, `cool_start`,
  `heat_demand_below`, and `cool_demand_above`, with where its drift comes from) on its
  thermostat and in the plan sensor's `zones` list. See
  [Start points](docs/FEATURES.md#start-points) and
  [Start points (3.9.0)](docs/MIGRATION.md#start-points-390).
- **One target per room, stated plainly.** [CONTRIBUTING.md](CONTRIBUTING.md) said MXZ
  wouldn't add a dual setpoint or a heat/cool range, even as an option (3.10.0 replaced
  that with a per-room opt-in, and one target stays the default). It also asked that a
  new tuning option be blank by default and change nothing when left unset.
- **Oxford commas** in the remaining docs and the setup and Configure screen text.

## 3.8.0

- **Let it get cooler by and Let it get warmer by** in Configure → Comfort → Advanced:
  how far below target before heating starts, and how far above target before cooling
  starts, blank by default (from 3.9.0, a room can also set either side itself). The
  idea grew out of [@csingley](https://github.com/csingley)'s dual-setpoint proposal
  ([#35](https://github.com/dkpnw/ha-mxz-coordinator/pull/35)). At release, only the
  heat side's start decision had been tested on hardware. See
  [Uneven drift](docs/FEATURES.md#uneven-drift) and
  [Uneven drift (3.8.0)](docs/MIGRATION.md#uneven-drift-380).
- **CONTRIBUTING.md** explains MXZ's design principles and what to do before opening a
  pull request.

## 3.7.1

- **The mode-change wait, the coil-drying wait, and the floor's own timers run on a
  monotonic clock**, so a jump in the host's clock can no longer end them early or hold
  them late. The mode-change wait change is by
  [@csingley](https://github.com/csingley) in
  [#32](https://github.com/dkpnw/ha-mxz-coordinator/pull/32). See
  [Mode-change wait on a monotonic clock (3.7.1)](docs/MIGRATION.md#mode-change-wait-on-a-monotonic-clock-371)
  and
  [Coil-drying wait and floor timers on a monotonic clock (3.7.1)](docs/MIGRATION.md#coil-drying-wait-and-floor-timers-on-a-monotonic-clock-371).

## 3.7.0

- **Safety priority**, designed and written by
  [@csingley](https://github.com/csingley) in
  [#31](https://github.com/dkpnw/ha-mxz-coordinator/pull/31), and the **freeze floor and
  overheat ceiling**: optional per-room settings in Configure → Rooms → (room), unset for
  every room until you set them. At release, only the freeze floor had been tested on
  hardware. See [Safety priority](docs/FEATURES.md#safety-priority),
  [Freeze floor and overheat ceiling](docs/FEATURES.md#freeze-floor-and-overheat-ceiling),
  [Safety priority (3.7.0)](docs/MIGRATION.md#safety-priority-370), and
  [Freeze floor and overheat ceiling (3.7.0)](docs/MIGRATION.md#freeze-floor-and-overheat-ceiling-370).

## 3.6.0

- **Run one room from its own remote**, built from
  [@csingley](https://github.com/csingley)'s
  [#27](https://github.com/dkpnw/ha-mxz-coordinator/pull/27) and
  [#28](https://github.com/dkpnw/ha-mxz-coordinator/pull/28): with **Let its own remote
  run it while disabled** on, disabling a room turns its head off, then leaves it to its
  own remote; its heat or cool counts below every enabled room unless the room is marked
  Safety priority. Off for every room until you turn it on, and hardware-tested by
  @csingley on a 4-zone MXZ-4C36NA2. See
  [Run one room from its own remote](docs/FEATURES.md#run-one-room-from-its-own-remote)
  and
  [Run one room from its own remote (3.6.0)](docs/MIGRATION.md#run-one-room-from-its-own-remote-360).

## 3.5.0

- **New setups dry the coil, then turn off** (`off_after_dry`); an upgraded entry keeps
  `fan_only`. See [Idle action default](docs/MIGRATION.md#idle-action-default-350).
- **FAQ and troubleshooting**, and **stock AUTO as the Mitsubishi manuals describe it**.
  See [Troubleshooting and FAQ](docs/TROUBLESHOOTING.md) and
  [The problem in detail](docs/HOW-IT-WORKS.md#the-problem-in-detail).

## 3.4.1 and 3.4.2

- **No startup warning for a sensor that is still loading**; MXZ warns once if it is
  still unusable 40 seconds after start. See
  [Startup warning for a sensor that is still loading](docs/MIGRATION.md#startup-warning-for-a-sensor-that-is-still-loading-342).
- **Configure is a menu.** Six pages, each saving only what it shows. A **Needs
  attention** line names any older saved value a page would now refuse. See
  [Configure is a menu of pages](docs/MIGRATION.md#configure-is-a-menu-of-pages-341).
- **No more setpoint re-sends** to heads that only hold 0.5 °C steps (ESPHome CN105).
  See [Setpoints on °C-native heads](docs/MIGRATION.md#setpoints-on-c-native-heads-in-a-f-system-341).
- **A new logo and icon**: the dial in the README banner, shipped in the integration's
  `brand/` folder.

## 3.4.0 and earlier

**Upgrading from 3.3.0 or earlier?** 3.4.0 changed setup, sensor handling, the room
lifecycle, and command delivery. Read [Migration](docs/MIGRATION.md#upgrading-to-340)
before you upgrade. [docs/MIGRATION.md](docs/MIGRATION.md) also covers every earlier
change back to the YAML package.
