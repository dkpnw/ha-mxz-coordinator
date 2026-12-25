# Upgrading and migrating MXZ Coordinator

## Rooms keep a permanent id (entry v3.1, unreleased)

**Take a Home Assistant backup before you upgrade.** There is nothing else to do. The first
start of this version moves the config entry from v2.3 to v3.1. No entity is added, removed
or renamed. Every entity ID, unique ID, name, area, label and icon stays as it is, and so do
the room targets, switches, fan holds and the plan sensor's attributes.

Until now a room was known by its place in the priority order. The first room was `primary`,
the second `secondary`, then `zone_3` and so on, and the unique ID of each of the room's
entities carried that word. From v3.1 each room has an id of its own, stored with the room:

- A room you already have keeps the word its place gave it. From here on the id stays with
  the room: a room whose entities carry `secondary` keeps `secondary` wherever you move it.
- A room added later, on a new install or in Reconfigure, gets an id of the form
  `r_<8 hex digits>`. Its unique IDs are `<entry id>_r_<8 hex digits>_<suffix>`, and its
  entity IDs still come from the room's name. Its enable switch has the general room icon.
  The bed and sofa icons stay with the rooms whose ids are `primary` and `secondary`.
- A removed room's id is never given to another room. A head you remove and later add again
  is a new room with a new id.

The entry stores the rooms under their ids (`rooms`) and the priority as a list of those ids
(`priority_order`), in place of the `zones` list. The room state store and its version are
unchanged.

**Reordering rooms writes no entity record.** Reconfigure used to rewrite the unique ID of
every entity of every moved room, so that each room's entities followed it to its new place.
It now saves the new priority order and nothing in the entity or device registry. Each room
keeps its entities, settings and history as before. The plan sensor's slot attributes still
follow priority: after a reorder `primary_demand` and `zones[0]` are the room you moved to
the top. After a reorder on this version, `primary` in a unique ID no longer says which
room is first. Find a room's entities by the room's name or entity ID.

**Rolling back needs the backup.** A release before this one does not load a v3.1 entry.
Home Assistant shows the entry with a migration error, no room is controlled and no head is
commanded. The older release changes nothing while it refuses the entry, so upgrading again
finds the entry, every entity and the saved room state as this version left them. To run the
older release, restore the backup you took before the upgrade along with that release's
files. Changes made after the upgrade are not in that backup. This replaces the rollback
notes of the other unreleased sections below: they say what 3.23.0 does with a stored key it
does not know, and 3.23.0 stops at the entry's version before it reads any of them.

The version step is a major one (2 to 3) because an older release accepts an entry one
minor version above its own. It would look for the `zones` list, find no room and remove
every room's entities.

**What was checked.** The migration ran on an install that 3.23.0 set up and used on Home
Assistant 2026.11.2 and that Home Assistant saved: four rooms, one reorder, a range room, a
door pause, a fan hold, and entities with a custom name, area, label, icon, a hidden one and
a disabled one. Every head, sensor and name in it is invented.
[`sanitize_registry_fixture.py`](../tools/sanitize_registry_fixture.py) made the saved
files anonymous, and its output is the test's input. Every entity and device record is the
same before and after the migration, on registries built through Home Assistant's API and
on registries Home Assistant read back from its own storage files. Each room comes back with
the target, enable, fan hold, drift and door pause saved for its head, after the migration,
a reload and a restart. A second reorder after the migration wrote no registry record.

The rollback was checked by running 3.23.0 and two later commits on main that still store
entry v2.3 (`a49082f`, the merge of the one-write-per-head series, and `5995d66`, the last
commit before entry v3.1), on Home Assistant 2024.12.5 and 2026.11.2
([`downgrade_check_on_prev_release.py`](../tests/fixtures/migration/downgrade_check_on_prev_release.py)).
Five migrated entries, among them the four-room install after a reorder and an added room,
each ended in a migration error with the entry, every registry record, the device, the
stores and the heads as they were. Two of them, given a minor version the older release
accepts, lost every room's entities, which is the damage the major version prevents. Four
entries as saved before the upgrade loaded on the older release and commanded a head.

The checks did not cover an install taken from a real house, Home Assistant's own backup
and restore, a release before 3.23.0, or more than one start of the older release on a
refused entry.

**A stored room that cannot be read stops the entry.** If a room's record in `rooms` is
damaged (a hand edit, a damaged store), the entry does not load and the error names the
room. No entity is removed, and the room is back once its record is. Reconfigure refuses
such an entry with the same reason and saves nothing. Before, the same damage in `zones`
stopped setup with a traceback.

**An entry that stayed disabled through the upgrade** is migrated by the first Configure or
Reconfigure save on it, or by its first start. Home Assistant before 2027.1 opens both
dialogs on a disabled entry. Opening one and closing it without saving writes nothing.

## One change at a time per local head (unreleased)

No setup changes are needed. Your room targets, switches and manual fan holds carry
over. If you change a target several times while a local head is still answering,
MXZ sends only the latest target the room needs once the head answers. A lost packet
can delay the next change by up to 60 seconds. This limit now applies to **every**
local head. After that, a change to the missing value can count as a remote press.
See [When a local head takes time to answer](HOW-IT-WORKS.md#when-a-local-head-takes-time-to-answer).

MXZ still uses version 1 of the room state store. It reads the old `head_writes`
and fan records on upgrade and saves each head's confirmed and outstanding settings
in `head_write_state` (record version 1). At a reload or restart, MXZ checks what
the head already shows and gives outstanding local writes a fresh minute to arrive.
Changing between °F and °C discards the old mode and setpoint history. Fan holds
still come from the fan record or newer **Fan auto** restore data.

If you use `older_fan_commands` in an automation, expect it to be absent during
ordinary local fan changes. [Fan auto attributes](ENTITY-MAP.md#integration-diagnostic-surfaces-340)
describe when it can still appear.

**Rolling back to 3.23.0** needs the backup taken before the upgrade, because 3.23.0 does
not load the entry this version migrates
([Rooms keep a permanent id](#rooms-keep-a-permanent-id-entry-v31-unreleased)). The room
state store on its own stays readable to 3.23.0, with the saved room settings and fan holds.
That version ignores the new section and drops it on its next save, so it can't recognize a
late command from that section. If you upgrade again, MXZ reads the records 3.23.0 saved.

## The thermostat's action is the head's own report (unreleased)

A room thermostat's `hvac_action` used to read `heating` or `cooling` whenever MXZ had asked
the room's head to run. It now reads what the head reports. While MXZ runs a room whose
head is off (it refused the command, or the command has not landed), whose head reports no
action, or whose head is unavailable, the thermostat has no `hvac_action` attribute. A head
that never reports `hvac_action` never shows Heating or Cooling. `idle` for a room at its
target and `off` for a room that is off are unchanged, and so are the mode and the target.

Nothing is stored and there is no step to take, unless an automation, template or card
reads the thermostat's `hvac_action` to learn that MXZ is running a room. Change it to read
the plan sensor: the room is being run while its `engage` equals the sensor's state (`heat`
or `cool`). [What the thermostat's action shows](FEATURES.md#what-the-thermostats-action-shows)
has a condition to copy and the table of what shows when.

## Short sensor dropouts are held, and a re-enabled room reads its head (unreleased)

**Nothing to do.** Your settings and config-entry version stay the same. MXZ changes how
it handles five cases (#198, #199).

- **A room sensor that goes bad for a moment.** A reading that turns missing, unknown,
  unavailable or non-numeric right after a valid one is held for up to 90 seconds. The room
  keeps its last reading for its calls, its shown `temp` and its room thermostat's current
  temperature, `sensor_health` reads
  `holding_last_reading`, and `control_reasons` says until when. MXZ uses a valid reading
  immediately. Only 10 continuous seconds of valid readings earn another 90 seconds.
  If the reading is missing at the deadline, the room is `invalid` and parks by the idle action. A
  mid-run hold ends sooner if the reading reaches its maximum age. A freeze floor run
  still ends as soon as the sensor fails. If the sensor is missing at reload or restart
  and the head is running, MXZ holds the saved reading for up to 90 seconds from that
  start. A shorter startup grace limits this hold. The previous report's age does not.
  A second reload or restart with no valid reading in between keeps the first start's
  deadline. It does not start another 90 seconds.
  MXZ batches reading changes in the room state store for up to five minutes. A clean
  stop saves the latest reading, but a crash can lose up to five minutes of changes. The
  first start after the upgrade has none kept, so it parks such a head at once, as before. An
  automation that watched for `invalid` sees it up to 90 seconds later.
- **A turn-on at the head of a room with Leave the head on at target, in the first 40 seconds
  after Home Assistant starts.** MXZ still takes no change made at a head then. Such a turn-on
  now leaves the head on, and is taken once those 40 seconds are over, as one made then. Before,
  it was dropped and the head was parked or turned off. Changing the room's target, or turning
  its enable on, in Home Assistant within 5 seconds of such a turn-on no longer drops it either.
- **A room with Leave the head on at target, switched on again, reads its head.** When such
  a room's enable goes from off to on, by its switch or by a turn-on at the head that MXZ
  adopts, MXZ reads what the head shows, as it already did after a target change. A head that
  is on in the mode the house is in, at the room's target, is now left on. Before, it was
  parked again. A room you switch off still parks its head at once, and switching it back on
  leaves that head parked until its next run. Rooms without the option are unchanged.
- **A turn-on at a disabled room's head with a new setpoint.** With Accept changes made at the
  head on, MXZ now acts on the room once, after both the new target and the enable are in
  place, in every room. Before, it could act on the new target while the room was still
  disabled: it turned the head off, then back on once the enable landed, or, with Leave the
  head on at target, left it off.
- **Public state.** With Leave the head on at target, `leave_alone_reason` names why a room is
  `parked` (it was always `null` there; values in
  [What the plan shows](FEATURES.md#leave-the-head-on-at-target-beta)). A room's
  `parked_setpoint` block goes away once its head is on again, until the next park.

## Plan sensor history leaves out the room rows (unreleased)

**Nothing to do, unless you read the plan's room rows from history.** No config-entry
version change, and no migration writes anything. MXZ decides and commands the heads
exactly as before.

Home Assistant's Recorder stores a state's attributes as one row and refuses a row over
16,384 bytes: it logs `State attributes for sensor.…_plan exceed maximum size of 16384
bytes` and keeps none of that state's attributes. The plan sensor's `zones` list has a
row of about 2 KB for each room, so an outdoor unit with eight rooms can pass the limit.
In a test with eight simulated cloud heads, all unavailable during a cloud outage, the
plan's attributes were 17,177 bytes and its history kept none of them.

From this release the Recorder leaves out the plan sensor's `zones` and
`seconds_since_mode_change` (a counter that changes on every update). The plan's
decision is still recorded: `standoff`, `mode_by_hands_off`, `mode_by_safety`,
`mode_by_comfort_priority`, `mode_by_floor`, `sensors_ok`, `mode_change_allowed`,
`inhibited`, `idle_action`, `paused_rooms`, and `primary_demand`, `secondary_demand`,
`primary_engage` and `secondary_engage`; 393 bytes in the test above. The live sensor is
unchanged: templates, automations, dashboards and Developer tools see every attribute,
`zones` included. What changes is history: a history graph, a `history_stats` sensor or a
database query that read a room's row from the plan's history finds no `zones` from this
release on. Each room thermostat's history still has that room's `command_*` fields,
`control_reasons`, start points and door/window state. History recorded before the upgrade
is not rewritten.

Delivery progress is now written once at the end of each event-loop turn, to the plan
sensor and to that room's thermostat and Window override switch only. Before, each step
wrote the plan and every room's surfaces at once: in a test, one mode change on eight
simulated cloud heads changed the plan 41 times, 40 of them within one turn; it now
changes it twice. A command still waiting at its head shows `pending` while it waits, and
a refused one shows `rejected` with its error, as before. A room thermostat's
`mode_change_hold_remaining`, which is as of the thermostat's last update, is no longer
refreshed by another room's delivery steps.

## Fan boost runs each head's own speeds (unreleased)

**Nothing to do, but fan boost now drives heads it used to leave alone.** No config-entry
version change, and no migration writes anything. A head that lists `quiet`, `low`, `medium`,
`middle` and `high` in lowercase is boosted exactly as before. A head that lists fewer of
them now gets one of its own speeds at every distance from target, where MXZ used to send
nothing and leave the head on the speed it had. A head whose speeds are capitalized or
numbered is now boosted, and its Fan auto switch works. A head that lists speeds but doesn't
advertise fan control in Home Assistant is sent no fan command at all. To keep a head on its
own fan, turn **Fan boost** off (Configure → Fan and idle). The new **Fan boost limits** on
each room's page are blank for every room; set, they are stored as `fan_boost_min` and
`fan_boost_max` in that room's record, and a rollback to an earlier release ignores them. See
[Fan speeds each head gets](FEATURES.md#fan-speeds-each-head-gets).

Each head's fan record (in the room-state store and the Fan auto switch's restore data and
attributes) gains `own_fan_speeds`: which remembered speeds a start may read as MXZ's own. A
record from an earlier release has none and is read on the head's speeds as before. A rollback
ignores the key.

## A running room finishes first (unreleased)

**Nothing to do, but the default behavior changes.** No config-entry version change, and no
migration writes anything. A room that is running to its target now keeps the shared mode
until it gets there, and another room's call for the other mode waits for it, for at most
30 minutes (**Longest wait for a running room**, Configure → Comfort → Advanced). A room at
least twice the Mode switch threshold from its own target doesn't wait (**Cut in this far
from target**). Safety priority, freeze floors, overheat ceilings and your pick on the
shared-mode select are unchanged. To switch as before, set **Longest wait for a running
room** to 0. While a call waits, the mode record in the room-state store also keeps when the
wait began, the mode it waits in and the rooms it waits for (`finish_wait_since`,
`finish_wait_mode`, `finish_wait_for`); a rollback to an earlier release ignores all three
keys. See [Finish the run first](FEATURES.md#finish-the-run-first).

## Leave the head on at target (beta, unreleased)

**Nothing to do, and nothing changes until you turn it on.** No config-entry version change,
and no migration writes anything. **Leave the head on at target** is a new flag on each room's
page (Configure → Rooms), off for every room. The page shows it only for a local ESPHome head
with one setpoint that reports `hvac_action`. Turned on, it is stored as `leave_alone: true`;
turned off, the key is removed, MXZ reloads, and the room's head is parked as before. A room
without it decides exactly as before, and its row in the plan sensor gets no new field. A
rollback to an earlier release ignores the stored key, and the head is parked as it was then.
See [Leave the head on at target (beta)](FEATURES.md#leave-the-head-on-at-target-beta).

## Room target steps follow the head (unreleased)

**Nothing to do.** No config-entry version change. In a °F system, a room whose head holds
setpoints closer together than 1 °F, and whose setpoint Home Assistant shows to 0.5 °F or
finer, now takes 0.5 °F targets: a CN105 through ESPHome, which holds 0.5 °C steps, or a head
with a 0.5 °F step. A cloud head that reports a 0.5 °C step and is shown to 0.5 °F does too: a
target of 63 becomes 62.5, and the setpoint MXZ drives it at while it runs moves one 0.5 °C
step with it (18.0 °C instead of 18.5 °C at the default 2 °F offset), sent once. Every other
room keeps 1 °F steps, and every room in a °C system keeps
0.5 °C steps. A target already on its room's step stays as it was.

On those heads MXZ also puts each target on the setpoint the head shows for it, using the
head's own rounding onto its native steps (half up). A CN105 holds a sent 65 °F at 18.5 °C
and shows it as 65.5, so a room target of 65 becomes 65.5. A tester's sweep on a CN105 found
66 → 66.0, 65 → 65.5, 64 → 64.5, 63 → 62.5, 62 → 61.5 and 61 → 61.0, and those are the
targets MXZ now keeps. The snap happens when a target is set (the room's thermostat or number,
an automation or a schedule), adopted from a press at the head, or restored at a start. A
stored target the head can't hold moves at the next start; nothing else rewrites it. The
setpoint sent to the head, also while it is parked `off`, is the snapped target, so the wall
controller shows what MXZ shows. The room's thermostat shows its target and the room's
temperature to 0.5 °F, so a target of 65.5 reads 65.5 there too. If a head that held 0.5 °F
steps reports whole °F at a later start, a stored half degree snaps half up: 72.5 becomes 73.

Two targets half a °F apart can land on the same 0.5 °C step, so one step up or down at the
room's thermostat sometimes leaves the target where it was. From 70.0, a press to 69.5 is
held at 21.0 °C, which the head shows as 70.0, so the target stays 70.0; a press to 69.0
moves it to 69.0. From 66.0 one step up stays 66.0, and from 65.5 one step down stays 65.5.

Home Assistant's up and down arrows, on the thermostat card and on the target number, send
the value they work out, in the same call as a typed value or one from an automation. MXZ
can't tell a press from a value, so those arrows still behave as above, and a value asked
for keeps its meaning. To step, use the `mxz_coordinator.step_target` action on the room's
thermostat with `direction: up` or `direction: down`. It moves the target to the next
setpoint the head can hold in that direction: from 70.0 down is 69.0, from 66.0 up is 67.0,
and from 65.5 down is 64.5. See
[Step a room's target one setpoint](FEATURES.md#step-a-rooms-target-one-setpoint).

A stored target is snapped once MXZ can read the head's setpoint steps. If the head's
integration loads after MXZ, the target stays as stored until the head loads, and is then
snapped as a set would snap it, without moving the head: a stored 65 held at 18.5 °C becomes
65.5, and a stored 65.5 stays 65.5. The room's target number shows the room's step from then
on. A head that never reports a step keeps a stored target as it is.

Once the head loads, a stored target past the end of its range goes to that end, as at a
normal start, in every room, including whole-°F rooms. A whole-°F room with a stored 86 whose
head now goes up to 80 gets a target of 80; if the room is warmer than 80, it now calls for
cool, and its head can turn from heat or off to cool.

The highest and lowest targets on such a head are the setpoints it holds at each end of its
range. On a CN105 whose setpoints run from 17.0 °C to 26.0 °C, the lowest target is 62.5,
how the head shows 17.0 °C, and the highest is 79.0, how it shows 26.0 °C. 62.5 °F is 16.9 °C
and 79.0 °F is 26.1 °C, both outside the head's range, so MXZ sends 63.0 and 78.5 instead,
which the head holds at 17.0 °C and 26.0 °C. A press at the head to either end is kept. A
setpoint the head shows past Configure's Lowest/Highest setpoint has no target: with a highest
setpoint of 78.5, the highest target on that head is 78.0 (25.5 °C).

A Lowest or Highest setpoint off the room's step now limits every room's targets to the step
just inside it. On a whole-°F room, 59.5 and 78.5 °F give a lowest target of 60 and a highest
of 78, where they were 59.5 and 78.5. In a °C system, 16.3 and 30.7 give 16.5 and 30.5. A
Lowest or Highest setpoint on the step is unchanged.

On a whole-°F room, a target off the room's step (an automation writing 70.5) now goes onto
the step, half up (71), when it is set, or restored on a head whose step MXZ can read. The same
applies in a °C system: a target of 21.3 or 21.25 °C becomes 21.5, and the head is sent 21.5.
A target already on the room's step is unchanged.

In a dual-setpoint room on such a head, Heat to and Cool to move in 0.5 °F steps, but MXZ
doesn't yet move one that is set onto a setpoint the head holds. A press at the head is adopted
as a setpoint the head holds, as for a single target.

The step from 3.4.1 below still applies: MXZ compares setpoints on the head's own steps.

## Each room's state is kept in one store (3.23.0)

**Nothing to do.** MXZ now keeps each room's state in its own store,
`.storage/mxz_coordinator.<entry_id>.room_state`, and writes it at once whenever it changes (a
room's last good reading alone is written at most once every 5 minutes):

- each room's target, Heat to and Cool to, drift override, enable and hands-off release;
- the Coordinator, eco and lockout switches;
- each room's manual fan hold and the memory of the speeds MXZ wrote;
- a disabled room's freeze floor run;
- the shared mode and its last change, and each door/window pause;
- with Accept changes made at the head on, the memory of the modes and setpoints MXZ sent each
  head, so a head that shows one late after a restart isn't read as a person's press.

Until now the first four were kept in Home Assistant's restore data, which reaches disk only
at a clean stop and every 15 minutes, and the memory of MXZ's head writes didn't survive a
restart. Two things change because of the restore data:

- **A crash keeps a recent change.** A target, a fan pick or a switch changed shortly before a
  crash or power cut used to come back as it was up to 15 minutes earlier. It now comes back as
  it was. Only a write still on its way to disk at the moment of the crash can be lost.
- **A helper disabled in the registry no longer resets its room.** A disabled entity restores
  nothing, so a disabled target number, enable switch or Fan auto switch used to send its room
  back to the default at the next start: the target to the default or the head's setpoint, the
  room disabled, the fan read afresh. The room now keeps its values. The same holds for the
  Coordinator switch: if it was on, disabling the entity no longer turns the Coordinator off at
  the next start. Turn the switch off before disabling it if that is what you want.

Dry is not kept, as before: a reload or restart ends it.

**The first start** reads the old data into the store: each entity's restore data, and the
`mode_change` and `openings` files. A source that is missing or can't be read is read as before
(a target with none is seeded from the head's setpoint, a mode record that can't be read holds
the full mode-change window, a Fan auto record that can't be used is shown in the room's plan),
and the rest still comes across. A room state store that can't be read is set aside for the old
sources, and one written by a later release is neither read nor written over.

**For this release the old data stays current.** The entities keep writing their restore data,
and the `mode_change` and `openings` files are written at the same moments as before. At each
start the store wins, except where an entity's restore data is at least as new as the store's last
write, which only happens when an earlier release ran after this one.

**Rolling back to 3.22.0** finds its own data, current. This was checked by running 3.22.0 on
what this release left after changing a target, the shared mode, a dual-setpoint range, a lockout
and a door/window pause, with a held fan and a freeze floor running
([`rollback_check_on_3_22_0.py`](../tests/fixtures/migration/rollback_check_on_3_22_0.py)).
3.22.0 ignores the new file. **Upgrading again** takes what 3.22.0 changed in between: its restore
data is newer than the store. A rollback to a release before 3.22.0 was not checked.

A later release will stop writing the old restore data and the two files, and delete the files.

## Each setting is stored in one place (entry v2.3, 3.23.0)

**Nothing to do.** The first start of this version moves the config entry from v2.2 to v2.3.
No setting changes value, no entity changes, and nothing behaves differently apart from the
two fixes below.

Home Assistant keeps two stores for an entry, `data` and `options`. Until now every Configure
save wrote each setting to both, and MXZ read the two as one, with `options` winning. From v2.3
each key is stored in one of them:

- `data`: the rooms (`zones`), **Notify on drift** (`notify_service`) and `saved_temp_unit`.
- `options`: every Configure setting.

The migration gives each key the value MXZ was running with. Rooms that an older store kept
in `options` move to `data`. A flat vane key from 2.x Configure (`primary_vane_vertical` and the
like) that still wired room 1 or 2 is folded into that room. The flat keys of entries from
before 3.0.0 are dropped once read. A key MXZ does not know stays where it was.

Two saves did not do what they said while a key could be in both stores. Both work now:

- **Reconfigure** on an entry whose rooms were in `options` saved, and the old rooms stayed in
  use. No release is known to have written the rooms to `options`, so this affects only an
  entry an older or hand-edited store left that way.
- **Saving any Configure page** on an entry that still had a flat vane key dropped that room's
  vane wiring.

**Rolling back to 3.22.0** reads a v2.3 entry the same. 3.22.0 accepts it unchanged, because
its migration only converts v1 entries and v2.1 entries, and it reads both stores as one,
which gives the same values. This was checked by running 3.22.0 on three entries: two saved by
3.22.0 (one after a °F to °C switch) and one saved by 2.20.0, each loaded as saved and as this
version migrates it. 3.22.0 kept the entry at v2.3 and gave the same settings, rooms, plan
and head commands for both
([`downgrade_check_on_3_22_0.py`](../tests/fixtures/migration/downgrade_check_on_3_22_0.py)).
A Configure save on 3.22.0 writes both stores again. This version reads that the same way and
keeps one store per key from its next save. A rollback to a release before 3.22.0 was not
checked.

A config entry with a higher major version than this release knows (v3) is refused with a
migration error and left as it is.

**Notify on drift is checked.** Setup and Reconfigure now refuse a drift-alert service Home
Assistant does not have, as the room page already refuses one for door/window notices. An
entry that stores one keeps it, and its notices still go to Home Assistant's notifications
while the service is missing. Reconfigure asks for a service Home Assistant has, or an empty
box, the next time that entry is saved.

## Changes made at a head are accepted (3.22.0)

**Nothing to do, but a behavior changes for every install.** No config-entry version change, and
no migration writes anything. **Accept changes made at the head** is a new option on Configure →
Comfort, and an entry with no stored value has it on. These cases behave differently with it on:

- **A setpoint set at a head** becomes the room's target once it has held for about 5 seconds.
  It used to be written over.
- **A head turned off at the head** disables its room once that has held. It used to be put back
  after about 30 seconds. A running room turned off this way goes straight to off, with no
  coil-drying run, as when it is disabled anywhere else.
- **A disabled room's head turned on to heat or cool** enables the room. It used to be put back
  off. A disabled room with Let its own remote run it on is unchanged.
- **The head isn't overwritten during those 5 seconds.** MXZ writes nothing to it, fan included,
  until the change has been adopted or has gone away. A change with nothing to adopt, such as
  heat instead of cool with no new setpoint, isn't held: the head goes back at the next
  update, as with the option off.
- **The drift alert names the room and head,** and goes out at most once per head per hour,
  with the option on or off. For example: `Study: climate.study_head was in auto, off its
  coordinated mode - re-applying via the coordinator.` An automation that matched the old text
  needs the new one. Every heal is logged as `MXZ heal:` in the Home Assistant log, alerted or
  not.

To go back to MXZ as the only writer, turn the option off in Configure → Comfort. A rollback to
3.21.0 ignores the stored key. Adopted targets and enable states stay as they were adopted.
See [Accept changes made at the head](FEATURES.md#accept-changes-made-at-the-head).

## °F/°C switches convert what's saved (3.21.0)

**Nothing to do.** No config-entry version change (it stays 2.2) and no migration at upgrade.
No existing setting's default or range changed, and an entry that never switches units isn't
written. These cases behave differently:

- **A live °F/°C switch reloads MXZ by itself,** once, so its entities show the new unit at
  once. A manual fan speed, the shared mode and the mode-change wait carry over. Any other
  change to Home Assistant's core config is ignored.
- **Temperatures convert,** rounded to the new unit's target step and held to its range where
  the setting has one: each room's target, Heat to and Cool to, Freeze floor and Overheat
  ceiling; on Away and setpoint limits, the Away limits and the Lowest and Highest setpoint;
  and on Seasons, the two lockouts, Heat anyway below and Cool anyway above.
- **Differences only scale,** with no 32° offset: Allowed drift, Mode switch threshold, and
  Let it get cooler by and warmer by on Comfort; a room's own drift number; and Let it get
  cooler by and warmer by in each room's Uneven drift section (2 °F becomes 1.125 °C).
- **`saved_temp_unit` is new.** An entry's first live switch writes it to the entry's data, and
  to its options if it has any, in the same write as the converted values, so a crash can't
  convert them twice. Each later load whose system unit differs from it converts again. An
  entry with nothing saved to convert has nothing to record, and gets no key.
- **An entry from before this version has no `saved_temp_unit`.** Its first switch is found
  when a room's target restores in the other unit (`note_saved_unit`), and converts then. A
  switch made before this version, or while Home Assistant was down with no such save to read,
  converts nothing, so check Configure after it. See [Configuration](CONFIGURATION.md).
- **Slow local heads.** While a head is behind at a stop, the Fan auto switch's restore data
  also holds `older_fan_commands`, MXZ's older fan writes to it. While a head is behind, a pick
  of one of those speeds reads as MXZ's own. See
  [F1's limits](formal/PARKED-FINDINGS.md#f1-limits).
- **Repair issues.** A head, room sensor or configured entity that stays a problem for 15
  minutes raises a repair issue, which clears with the fault. See
  [Repair issues](TROUBLESHOOTING.md#repair-issues).

On a rollback, 3.20.0 doesn't read `saved_temp_unit` or `older_fan_commands` (checked by
reading the 3.20.0 code, not run). Saved values stay as they are, in the unit they were last
converted to, so they still read correctly if the unit hasn't changed since. 3.20.0 has no
conversion and no reload on a switch, so a °F/°C switch needs a manual reload there and leaves
Configure's numbers and room targets as they read. It has no **Download diagnostics** and raises
no repair issues. Its Configure pages keep `saved_temp_unit` on a save. So after a switch made
on 3.20.0, upgrading again converts Configure's saved values from the unit on record: check
Configure if you retyped them while on 3.20.0.

## Door/window pause and mode-hold fixes (3.20.0)

**Nothing to do.** No config-entry version change (it stays 2.2) and no migration. No
existing setting's default or range changed. A room without the door/window pause gets no
new entities. These cases behave differently:

- **Door/window pause (off by default).** It stores `opening_*` keys in the room's record
  only when you set them. A room with the pause on gets
  `switch.*_<room>_window_override` and `binary_sensor.*_<room>_paused_open`. The pause is
  kept in `.storage/mxz_coordinator.<entry id>.openings`, which is deleted with the entry.
  See [Door/window pause](FEATURES.md#doorwindow-pause).
- **Resting mode.** With it set to Cool or Heat, a room still running to its target in the
  other mode now keeps the shared mode until it gets there.
- **After a reload or restart.** When an enabled room runs in a mode a hands-off vote
  chose, the mode-change wait now starts, as it already did without a reload in between.
- **The mode-change record** (`.storage/mxz_coordinator.<entry id>.mode_change`) now also
  keeps `mode`, `mode_at` and `mode_by_votes`, and a start prefers them over Home
  Assistant's restore data unless that is newer. A record from an earlier version has none
  of these and reads as before.
- **A saved Allowed drift that isn't a finite number** reads as the default instead of
  stopping MXZ from loading. A stored `inf`, which the Comfort page never accepted, used
  to read as the maximum.
- **Cloud heads (beta).** A fan step that comes due inside the confirm wait of a heat or
  cool write that sent no fan now goes out once the write interval allows.
- **Cloud and generic heads (beta).** A set Setpoint drive offset now stores
  `drive_offset_unit` beside it and is converted on a °F/°C switch. An offset saved before
  this has no unit and reads as before until its room page is saved again.

On a rollback, 3.19.0 doesn't read the `opening_*` keys, the `.openings` file, or the new
keys in the mode-change record (checked by reading the 3.19.0 code, not run). It has no
pause, so a paused room is coordinated as usual, and the window override switch and paused
indicator are no longer provided.

## Mode-change wait kept across reloads and restarts (3.18.0)

Until now the wait between two cool/heat changes started over on every reload and
restart (see the 3.7.1 section below), so a house that needed to switch could wait a
full **Minimum time between mode switches** after each one. MXZ now stores the time of
the last real change, in wall-clock UTC, in one small file per entry in Home
Assistant's storage (`.storage/mxz_coordinator.<entry id>.mode_change`). It is written
when the change happens, read once at setup, and deleted with the entry. A reload or
restart waits only for what is left of the wait.

**Nothing to change.** The setting, its default and the wait's length are the same, and
within a run the wait is still timed on the monotonic clock. Three cases behave
differently:

- **No stored time** (a fresh install, and the first start after this upgrade): the
  first change doesn't wait. 3.7.1 to 3.17.0 waited a full window after every start.
  The plan's `seconds_since_mode_change` is `null` until there is a change to count from.
- **A stored time in the future** (clock set back): it counts as now, so the wait is the
  full setting at most.
- **An unreadable stored file**: a full wait, with one log warning.

Each room thermostat gains two attributes, `mode_change_hold_remaining` and
`mode_change_hold_until` (see [Features](FEATURES.md#everyday-control)); the recorder
doesn't keep them. On a rollback the older version ignores the file and waits a full
window after each start, as it always did.

## Generic heads (beta) (3.17.0)

A new head type, **Generic (beta)**, for a `climate` entity that isn't a Mitsubishi head.
It's stored in that room's record as `head_type: generic`, only when you choose it in
setup or on the room page. Its settings use the cloud keys (`drive_offset`,
`write_interval`, `confirm_wait`), stored only when set to something other than the
generic default. A one-head entry can exist only with a generic head.

**Nothing to do.** No config-entry version change and no migration. A room without
`head_type: generic` is driven exactly as before, local and cloud rooms included; the
setup page's new option is off by default and is never stored. On a rollback to 3.16.x a
generic room reads as local, since older code treats any type but `cloud` as local; that
was checked by reading the 3.16.0 code (`_parse_zones`), not run. A one-head entry still
loads after a rollback, since only the setup and Reconfigure flows check the head count
(read in the code, not run), but its head is then driven as local; remove the entry
before rolling back if that matters.

## Defaults for new rooms (3.16.0)

A room that setup or Reconfigure creates now stores three values in its own record:
`floor_low: 45` (`7` on a Celsius system), `max_age: 360` and
`evidence_basis: ha_state_write`. They are ordinary values, the same keys a person could
already set on the room page, and that page shows, edits and clears them. The overheat
ceiling stays empty.

**Nothing to do.** No config-entry version change (it stays 2.2) and no migration. The
values are written only when a room is created; nothing supplies them at runtime. A room
saved before 3.16.0 keeps exactly the keys it had, so a room with no floor and no
freshness profile still has neither, and saving any Configure page, the room's page
included, adds none. To give an existing room the new defaults, set them on its page:
Freeze floor 45 °F (7 °C), and under Sensor freshness, Maximum age 360 and Freshness
evidence **Every update is a new reading**. A floor or profile you clear stays cleared.
On a rollback to 3.15.x a new room keeps its 45 °F floor and 6 h limit, because 3.15.0
already reads all three keys; that was checked by reading the 3.15.0 code, not run.

## Dry on the room thermostat (3.16.0)

A room with **Allow Dry mode** on, for a head that lists `dry`, now offers Dry on its MXZ
thermostat, and that thermostat's state reads `dry` while MXZ keeps the head in Dry.
**Nothing to do**, and nothing new is stored. A room without the option keeps exactly
the modes and attributes it had. An automation or dashboard that expects a room's
thermostat to be only `off` or `heat_cool` sees `dry` in a room with the option on. If
the room is bridged to Apple Home, its thermostat there can gain a Cool choice that picks
Dry (see [Dry on the room thermostat](FEATURES.md#dry-on-the-room-thermostat)).

## Allow Dry mode, and the coil-dry label (3.15.0)

A new per-room setting, **Allow Dry mode**, in Configure → Rooms → (room), shown only for
a head that lists `dry`. It's stored in that room's record as `allow_dry: true` only while
on; turning it off removes the key, and a room page that doesn't show it (its head lists
no `dry` now, or is unavailable) leaves what is stored alone.

**Nothing to do.** No config-entry version change and no migration. A room without
`allow_dry: true`, which is every room saved before this option existed, is driven
exactly as before: a head put in `dry` is put back after about 20 seconds. The plan's
rows change only for rooms with the option on (`allow_dry`, `dry`, `dry_vote`). On a
rollback to 3.14.x the key is ignored and a head in `dry` is put back again; that was
checked by searching the 3.14.0 code for the key (it reads none), not run. See
[Allow Dry mode](FEATURES.md#allow-dry-mode).

The idle choice **Off after drying** is now called **Dry the coil (fan only), then off**,
in the UI and the docs. Only the label changed: it is still stored as `off_after_dry`,
so nothing migrates. Older notes below keep the name each release used.

## Cloud heads (beta) (3.14.0)

A new per-room **Head type**, in Configure → Rooms → (room), with a collapsed **Cloud
head (beta)** section for its three settings. It's stored in that room's record as
`head_type: cloud` when Cloud (beta) is chosen, or as `head_type: local` where the head
comes from `melcloud`, `kumo_cloud` or `kumo` and you kept it local. The settings are
stored as `drive_offset`, `write_interval` and `confirm_wait`, only while the room is
cloud and only when set to something other than the default.

**Nothing to do.** No config-entry version change and no migration. A room without
`head_type: cloud`, which is every room saved before this option existed, is driven
exactly as before, and an ESPHome head is always local. A room's page shows Local until
you choose Cloud (beta) there, so saving it for anything else changes nothing. On a
rollback to 3.13.x the keys are ignored and a cloud room is driven as a local head
again; that was checked by searching the older code for the keys (it reads none of
them), not run. See [Cloud heads (beta)](FEATURES.md#cloud-heads-beta).

## Count a room's vote only while its head runs (3.13.0)

A new per-room setting, **While its own remote runs it, its vote counts**, in Configure →
Rooms → (room). It's stored in that room's record as `hands_off_vote_basis: action` only
when **Only while it is heating or cooling** is chosen; the default stores no key, and
choosing it again removes the key.

**Nothing to do.** No config-entry version change and no migration. Every room behaves
exactly as before until you choose the new option, and the plan's rows change only for
rooms set to it (`vote_basis`, `vote_hold_until`). On a rollback to 3.12.x the key is
ignored and the room votes by mode again; that was checked by reading the older code
(it reads only the keys it knows), not run. See
[Count its vote only while it runs](FEATURES.md#count-its-vote-only-while-it-runs).

## When a head goes unavailable (3.11.0)

A new advanced setting, **Keep a lost head's vote for**, in Configure → Comfort →
Advanced. It's stored as `lost_vote_ttl`, in minutes, only when set; blank is 30
minutes, and it accepts 1 to 240.

**Nothing to do.** No config-entry version change and no migration. A room whose head
never goes unavailable behaves exactly as in 3.10.0.

Up to 3.10.0, a room run from its own remote lost its vote the moment its head went
`unavailable`, and an enabled room kept its demand in the heat-versus-cool decision for
as long as its head was gone. Now a lost head (`unavailable`, or missing from Home
Assistant) keeps the vote it last showed, stale, for **Keep a lost head's vote for**,
and then the vote expires: an opted-in room's heat or cool stops counting, and an
enabled room stops holding the shared mode. A head seen again counts at once. An
enabled room whose Safety priority sensor is `on` keeps its want, and floors and
ceilings are unchanged.

The trade-off: a head that loses its connection to Home Assistant keeps running its
last command, and Mitsubishi's outdoor unit stays in that head's mode. So after the
vote expires, a room that needs the other mode may wait in standby until the head
reconnects or is turned off at the unit.

Each room in the plan's `zones` list gains `vote_status` (`live`, `stale`, `expired`, or
`unknown`) and `lost_since`. None of it is saved: after a restart or reload each head is
`unknown` until it is seen, and an enabled room's demand then counts for the time limit
from that start. On a rollback to 3.10.0 the `lost_vote_ttl` key is ignored; that was
checked by reading the older code, not run. See
[When a head goes unavailable](FEATURES.md#when-a-head-goes-unavailable).

## Dual setpoint (3.10.0)

Each room's page in Configure → Rooms gains an optional, collapsed **Dual setpoint**
section with one toggle, **Use separate heat and cool setpoints**. It's stored in that
room's record as `dual_setpoint: true` only while it's on.

**Nothing to do on upgrade.** No config-entry version change and no migration. A room
without the key, which is every room saved before this setting existed, behaves exactly
as before: the same entities, attributes, plan rows, stored settings, and head
commands.

**Turning it on.** Save the room's page with the toggle on. The room gets its **heat
to** and **cool to** numbers, and the range starts around the room's
current target at the minimum gap of 2 °F (1 °C): a 70 °F target becomes 69–71 °F, and
21 °C becomes 20.5–21.5 °C. It always starts from the current target, never from a
range an earlier opt-in left behind. The room's thermostat shows the range in place of
the single target, and its target number shows the range's middle.

**Turning it off.** Save the room's page with the toggle off. The key is removed (it's
never stored as false), so the room's record is exactly what it was before it opted in.
With the integration loaded, the target becomes the middle of the range, rounded to the
step (exact halves round to the even step, as the tile does: 68–73 °F becomes 70). If it
isn't loaded when you save (for example, it failed to start), the target keeps the
middle it last showed, which can be a half degree such as 68.5 °F. The heat to and cool
to numbers are removed from the entity registry, and the thermostat shows one target
again.

**No reload when that's all you changed.** A save that only turns the toggle on or off
is applied in place: the room's thermostat and target number stay the same entities and
stay available, and the thermostat's features (`supported_features`), range, and target
change in one state write. Home Assistant's HomeKit bridge rebuilds an accessory on a
feature change only when the entity stays available, so Apple Home shows the range (or
the single target again) without a bridge reload. A save that also changes something
else, such as the room's uneven drift on the same page, reloads the integration as
before, with the same result for the room; the thermostat is briefly unavailable, so
reload the HomeKit bridge (Settings → Devices & services → HomeKit Bridge → Reload) or
restart Home Assistant afterwards. On a real install, the HomeKit bridge's
store was rewritten with the heating and cooling thresholds after a toggle saved on its
own; it hasn't been checked in the Apple Home app yet.

Either way, the room's run starts fresh, as it does after a target change. Drift,
uneven drift, fan, and vane settings are untouched. Automations that write the room's
target number keep working while it's on: the write moves the whole range. Assist
can't set a range; see
[Give a room separate heat and cool setpoints](FEATURES.md#give-a-room-separate-heat-and-cool-setpoints-dual-setpoint).

## Per-room uneven drift (3.9.0)

Each room's page in Configure → Rooms gains an optional, collapsed **Uneven drift**
section with its own **Let it get cooler by** and **Let it get warmer by**, stored in
that room's record as `drift_cooler_by` and `drift_warmer_by` only when set; emptying
one removes its key.

**Nothing to do.** No config-entry version change and no migration. A room without the
keys, which is every room saved before this setting existed, behaves exactly as before.

Per side, the room's own value wins, then the room's drift number once someone set it,
then Comfort's **Let it get cooler by** or **Let it get warmer by**, then Allowed drift.
A room that follows global drift, or that **Follow global drift** handed back, has not
set its drift number, even though the number shows Allowed drift.

`drift_heat_from` and `drift_cool_from`, new in this release too (see
[Start points (3.9.0)](#start-points-390)), read `room_cooler_by` or `room_warmer_by`
for a side that comes from this section and `room` for one that comes from the drift
number, and `drift_source` is `room` when either side comes from the room. Each room's drift number still shows one value, and
gains read-only `drift_heat` and `drift_cool` attributes: the drift in use on each side.

See [Per-room uneven drift](FEATURES.md#per-room-uneven-drift).

## Start points (3.9.0)

Each room's plan and thermostat show its start points: `heat_start`, `cool_start`,
`heat_demand_below`, and `cool_demand_above`, with where their drift comes from in
`drift_source`, `drift_heat_from`, and `drift_cool_from`, plus `start_points_mode`
(`comfort` or `eco`) and `start_points_lockouts` (the lockouts in use: `heat`, `cool`,
both, or none). They
are in each room's entry in the plan sensor's `zones` list and on the room's
thermostat.

**Nothing to do.** Nothing is stored and nothing is migrated. They are read-only: the
tile, Apple Home, Google Home, and Alexa still see one target.

`heat_start` and `cool_start` are where the room starts heating or cooling while the
outdoor unit is already in that mode. `heat_demand_below` and `cool_demand_above` are
where the room asks the whole system to switch. They show the numbers MXZ is using
now. In eco, they show the eco band, **Away low limit** and **Away high limit** (for
example 50 and 78), not the comfort band around the target; turn eco off to see that.
A heat or cool lockout moves its side out to **Heat anyway below** or **Cool anyway
above**. A disabled room shows no start points: the four edges and `start_points_mode`
are `null`, and `start_points_lockouts` is empty.

See [Uneven drift](FEATURES.md#uneven-drift).

## Uneven drift (3.8.0)

Two optional settings in Configure → Comfort → Advanced: **Let it get cooler by** and
**Let it get warmer by**, stored as `drift_cooler_by` and `drift_warmer_by` only when
set; emptying one removes its key.

**Nothing to do.** No config-entry version change and no migration. An entry without
the keys, which is every entry saved before this setting existed, uses Allowed drift on
both sides, exactly as before. Each room's drift number and **Follow global drift** keep
their meaning; a room's own drift still applies the same distance either way.
3.9.0 adds a per-room value for each side; see
[Per-room uneven drift (3.9.0)](#per-room-uneven-drift-390).

The plan sensor's `zones` list gains `drift_heat` and `drift_cool` per room: the drift
in use below and above target. Without the new settings both equal `drift`.

See [Uneven drift](FEATURES.md#uneven-drift).

## Mode-change wait on a monotonic clock (3.7.1)

The mode-change wait (**Minimum time between mode switches**) is timed on Python's
`time.monotonic()` clock instead of the wall clock. A monotonic clock only counts
forward, so a step in the host's time of day, from an NTP correction or a clock set by
hand, no longer ends the wait early or holds it past its length. On Linux this clock
stops while the host is suspended: a wait under way at suspend finishes after resume,
where the wall clock would have counted the suspended time.

**Nothing to change.** The setting, its default, and the wait's length are the same, and
nothing is stored: the wait's start lives in memory only, as before, and every start or
reload begins a full wait. The plan sensor's `seconds_since_mode_change` and
`mode_change_allowed` attributes keep their meaning; `seconds_since_mode_change` counts
on the same clock, so a time-of-day jump no longer moves it either.

By [@csingley](https://github.com/csingley) in
[#32](https://github.com/dkpnw/ha-mxz-coordinator/pull/32).

## Coil-drying wait and floor timers on a monotonic clock (3.7.1)

Three more waits that live in memory moved to `time.monotonic()` in the same way:

- the coil-drying wait of **Off after drying** (fan only after cooling, then off);
- a freeze floor or overheat ceiling's driven time, which stalls a run after two hours
  of driving without a step of progress;
- the limit of one floor notice per room per hour.

A step in the host's time of day no longer ends any of them early or holds it late. On
Linux the time the host spends suspended doesn't count toward them: a coil-drying wait
under way at suspend keeps the fan running for the rest of its time after resume, and
suspended time is neither charged as driving nor counted toward the notice hour.

Two consequences, accepted for 3.7.1:

- A host whose clock jumps forward at boot or mid-run, such as one without a battery
  clock that sets its time from NTP, no longer makes a running freeze floor or overheat
  ceiling look stalled, and no longer cuts a coil-drying wait short.
- After a suspend, a floor run's stall and a held-back floor notice come later in
  wall-clock time than before, by the time the host was suspended.

**Nothing to change.** No setting changes and nothing new is stored. After a restart a
head found cooling or in fan only gets a full coil-drying wait from then, as before. A
floor run's saved record keeps its driven time in seconds, as before, and downtime is
still not charged. The notice limit starts afresh, as before.

**Kept on the time of day:** a floor that yielded to a person re-arms at its clear line
or four hours later. That time is saved in the room's enable switch and shown in the
plan, so it stays on the wall clock, and a clock jump still moves it. Sensor freshness
is measured from Home Assistant's own report times, so it stays on the wall clock too.

These follow-on changes were made for this release on the pattern of #32; they are not
part of #32.

## Safety priority (3.7.0)

A per-room setting, **Safety priority**, in Configure → Rooms → (room): an optional
`binary_sensor` reference. Stored as `safety_priority_entity` in that room's record in
the entry's `zones` list, only when set; clearing it removes the key.

**Existing entries are unchanged.** No config-entry version change, no migration: a
room with no `safety_priority_entity` key never carries priority override, which is
every room of every entry saved before this setting existed.

While the referenced sensor reads exactly `on`, that room's want for heat or cool
outranks every other room's, enabled or run from its own remote, including an enabled
room that is calling or still running to its target, which an ordinary vote from a
room run on its own remote never overrides. Taking the direction from such a room
parks its head, so it starts the compressor's mode-change wait exactly like any other
reversal; deciding while no enabled room is calling or still running does not, the
same as an ordinary vote. A tripped freeze floor still ranks above it, and a tripped
overheat ceiling is settled against it by room order (see below). The sensor only
raises a want the room already has; it never starts heat or cool by itself. `off`,
`unavailable`, `unknown`, or a missing entity is no priority.

The plan sensor gains a top-level `mode_by_safety` attribute, and each room in its
`zones` list gains `safety_priority` (`true`/`false`). `mode_by_safety` is true while a
room marked Safety priority is asserting and its want is the shared mode, or, since
3.7.0, while a tripped freeze floor's or overheat ceiling's direction is. On an install
with no room's safety priority wired and no floor or ceiling tripped it is always false.

See [Safety priority](FEATURES.md#safety-priority).

## Freeze floor and overheat ceiling (3.7.0)

Two per-room settings, **Freeze floor** and **Overheat ceiling**, in Configure → Rooms
→ (room) → **Freeze floor and overheat ceiling**: optional numbers in the Home
Assistant temperature unit. Stored as `floor_low` and `floor_high` (numbers) in that
room's record in the entry's `zones` list, only when set; an empty field stores no
key, and clearing one removes it. Saving a room page without touching them stores
nothing.

**Existing entries are unchanged.** No config-entry version change, no migration: a
room with neither key has no floor, which is every room of every entry saved before
these settings existed, and it behaves exactly as before. A stored value that is not
a finite number is treated as no floor. 3.16.0 doesn't convert the values if you later
change Home Assistant's unit system, so re-enter them in the new unit. Later versions
convert them: see [How saving works](CONFIGURATION.md#how-saving-works).

While a room is disabled, a tripped floor heats it and a tripped ceiling cools it, to
3 °F (1.5 °C) back inside, then the head goes off. A tripped freeze floor's heat beats
every other want in any room order, a Safety priority room's cool included. A tripped
ceiling's cool against a Safety priority room's heat goes by room order.

The plan sensor gains a top-level `mode_by_floor` attribute, and each room in its
`zones` list gains `floor_low`, `floor_high`, `floor_want`, `floor_state`, and
`floor_reason`; a room run from its own remote can read `floor` in `hands_off`.
`mode_by_safety` is also true while a tripped floor's or ceiling's direction is the
shared mode. On an install with no floor set, `mode_by_floor` is always false and every room's
`floor_state` is `none`.

A room's enable switch keeps a floor run (and a hands-off room's stand-down after a
person's change, and the mode and setpoints of a person's own run that the floor took
over, `floor_prior`) in its restore data, beside `hands_off_released`, only while one
exists. `floor_prior` holds the person's latest setpoints: one they change during the
run replaces the ones read at the trip. Its shape is unchanged, so a record written by
an earlier 3.7.0 build restores as before. The run's record (`floor_run`) includes `window`: the readings from the last
hour of driving (the run's own driving time, not time on the clock) that a stalled
run's re-arm line is measured from, as
`[driven seconds, reading]` pairs. A record written by an earlier 3.7.0 build, with no
`window` (or one that cannot be read), is still restored; its window starts again
from the next reading. A room with no floor stores exactly what it stored before
these settings existed.

Floor notices go to **Notify on drift**. With no notification service set, or one
Home Assistant does not have (the call raises `ServiceNotFound`), they are Home
Assistant notifications (`persistent_notification.create`) with the id
`mxz_coordinator_<entry id>_floor_<room key>_<kind>`, where the room key is, for
example, `secondary` and `<kind>` is `trip`, `blind`, `stalled`, `rejected`, or
`handback` (a head that refused to be handed back to its person twice), so a repeat
replaces the last. The drift notice itself still goes only to the configured service.
At most one floor notice goes out per room per hour; one held back is logged as a
warning and sent after the hour if it is still true then. Nothing about notices, and
no pending hand-back retry, is stored, so a restart starts the hour afresh, and a
room still stalled or blind notifies once more; that is intended. Losing a held-back
notice (a held-back trip notice included) or a pending hand-back retry at a restart is
a known limitation of 3.7.0, which I accepted for this release; a fix is planned
after 3.7.0. A run restored after a restart is not a new trip, so a trip notice held
back before the restart is never sent, although the plan sensor shows the run
throughout.

See [Freeze floor and overheat ceiling](FEATURES.md#freeze-floor-and-overheat-ceiling).

## Run one room from its own remote (3.6.0)

A per-room setting, **Let its own remote run it while disabled**, in Configure →
Rooms → (room). It is stored as `hands_off: true` in that room's record in the entry's
`zones` list, and only when on; turning it off removes the key.

**Existing entries are unchanged.** There is no config-entry version change and no
migration: a room with no `hands_off` key is opted out, which is every room of every
entry saved before this setting existed. An opted-out disabled room's head is held off
on every update, exactly as before. Only `true` opts a room in; any other stored value
is opted out.

An opted-in room that is disabled and whose `off` has landed is remembered across a
restart in the extra restore data of its enable switch (`hands_off_released`). A
restore without that record (an older store, a lost store, a restore from before the
entry was created) parks the head again, as a newly disabled room does. On a rollback
to a release without this setting, the `hands_off` key is ignored and every disabled
room is held off again; that was checked by reading the older code, not run.

The plan sensor gains a top-level `mode_by_hands_off` attribute, and each room in its
`zones` list gains `hands_off` (`parking`, `released`, or `null`) and `hands_off_vote`
(`heat`, `cool`, or `null`). `mode_by_hands_off` is true when an opted-in room's vote,
not an enabled room, set the shared mode on that update (or the mode went back after
the vote ended), with no enabled room calling; such a change starts no mode-change
wait. On an install with no room opted in it is always false.

**A head that goes unavailable.** From 3.11.0 an opted-in room's last heat or cool
keeps counting for a time limit after its head goes `unavailable`, then expires. See
[When a head goes unavailable (3.11.0)](#when-a-head-goes-unavailable-3110).

See [Run one room from its own remote](FEATURES.md#run-one-room-from-its-own-remote).

## Idle action default (3.5.0)

New setups default **When a room reaches target** (`idle_action`) to `off_after_dry`
instead of `fan_only`: after cooling, a satisfied head runs its fan for the coil-dry
time, then is asked to turn off; after heating it is asked to turn off at once.

**Existing entries keep their behavior.** The config-entry version moves from 2.1 to
2.2. Entries created on 3.3.0 or later already store an idle action, and any stored
choice is left unchanged. An entry created before 3.3.0 stores one only if Configure
was saved later: the single Configure form in 3.3.0 and 3.4.0 stored it on any save
(in 3.4.0, when the heads offered an idle mode), and from 3.4.1 only the Fan and idle
page does. An entry with none was running `fan_only`; the migration stores `fan_only`
for it. The value goes into the entry's data mirror, and into options only when options
already holds the settings, so an entry running from the data mirror still says so. A
v2.2 entry with no stored idle action is not rewritten and uses the new default.

To adopt the new default on an existing entry, choose **Dry the coil (fan only), then off** (then called Off after drying) in
Configure → Fan and idle. On a rollback to 3.4.2 or earlier, that release's migration
accepts a v2.2 entry unchanged (it only converts v1 entries) and reads the stored
`fan_only` like any saved choice. That rollback was checked by reading the code; it was
not run.

## Upgrading to 3.4.0

3.4.0 is a minor release after 3.3.0. It changes setup/reconfigure validation, room
rename/reorder, and registry continuity, and adds optional sensor freshness, Follow
global drift, and shared-mode choices, with command-delivery, manual-intent, and restore
corrections. The config-entry schema version remains 2. The declared HA floor remains
2024.12.0. The setup, Reconfigure, and Configure screenshots were rendered on
HA 2026.10.0 only. The rollback checks below ran on earlier 3.4.0 builds with invented
entries, within the limits stated there; they were not repeated on the released files.

For an existing integration entry:

1. Preserve a pre-upgrade HA backup that includes configuration, config entries,
   entity registry, and restore state. Record the current integration version, HA
   version, exact installed release artifact, and its hash. Keep that older artifact.
2. Record room/head/sensor mappings, priority, targets, enables, drift overrides,
   fan holds, shared mode, lockouts, idle action, and standby settings. Include
   automation references to priority slots as well as entity IDs.
3. Update MXZ Coordinator under **Settings → Updates** (before Home Assistant 2026.11,
   update the download in HACS), or replace only `custom_components/mxz_coordinator`
   from the 3.4.0 release, then restart HA. Confirm
   the installed manifest reads 3.4.0. Do not delete and recreate the entry to upgrade.
4. Check the entry, registry identities, and restored room settings. Inspect the plan
   sensor and underlying heads before relying on control. An existing enabled entry
   may resume control after restart; a fresh entry starts with control disabled.
5. Review Configure. Freshness remains opt-in. Use Reconfigure only when changing the
   room list, names, sensor mapping, or priority. Review slot-based automations after
   a reorder. See the behavior changes below before turning control back on.

A v1 flat primary/secondary entry migrates to an ordered v2 `zones` list, retaining
its first two slot identities. A v2 entry needs no schema-version bump for 3.4.0.
Future entry versions above 2 are refused, not silently downgraded. Existing IDs
are retained for kept registry records; removed rooms are pruned and new records
receive new identities. This does not promise behavior is unchanged on upgrade.

### Roll back to an older integration release

A configuration snapshot restored on a 3.4.0 build has been exercised with
invented entries, migration, unload/re-setup, and registry identity checks. That is
**not** evidence that an older released integration or HA artifact can read the new
state. No older-artifact rollback is qualified by that result.

Separate checks executed the actual v3.3.0 tag source artifact and a local 3.4.0
build archive in fresh HA processes, using real invented `.storage` files.
On Python 3.13.16 / HA 2026.2.3, ordinary upgrade, restart/reload, and direct old-code
rollback retained the tested targets, enables, lockouts, active drift override, and
clean on/off fan hold. That does **not** mean v3.3.0 accepts every newer entry unchanged:

- A Fan auto hold saved as `unavailable` with newer extra restore data stayed held
  under the same 3.4.0 build, but became automatic under v3.3.0 on the identical
  snapshot. Code replacement alone lost that hold.
- Loading the old artifact with the compatible complete **pre-upgrade** snapshot
  recovered the earlier hold in that case. Newer changes were absent, as expected.
- The older artifact removes the new Follow global drift buttons. It can retain
  unknown freshness keys in entry data without enforcing the new freshness behavior.
- On Python 3.12.14 / HA 2024.12.0, old code pruned/recreated drift and Fan auto
  records, losing tested names/areas and a drift record's user-disabled flag. It did
  this on its own old-version reload too. The three old-FLOOR checks also failed
  teardown on a lingering debounce timer; their product observations are not blanket
  passing rollback receipts. A snapshot cannot prevent the old implementation from
  repeating its registry loss.
- Returning to 3.3.0 also returns to its older issue 25 behavior; restoring settings
  cannot preserve the newer control correction in old code.

These bounded checks ran on earlier 3.4.0 builds. They did not test HA's backup UI,
old HA-core artifact rollback, reordered-room rollback, or arbitrary crashes. A check
that confirms a known loss is not evidence that anything else is preserved.

The rollback target needs an exact previously installed integration release/artifact,
its manifest version/hash, and a compatible HA version, together with the matching
pre-upgrade configuration/registry/restore snapshot. Restoring only entry data is
insufficient after room reorder, registry changes, removed entities, or restore writes.
Replacing only the code may leave newer fields and state that older code does not
interpret safely. Keeping schema version 2 does not establish downgrade compatibility.

For an authorized rollback, stop MXZ control and allow pending calls to settle; then
restore the older integration artifact and its matching pre-upgrade HA backup through
HA's supported backup/recovery process. Restart with the compatible HA version and
check identities, mappings, priority, targets, enables, holds, and raw-head state before
resuming. Reapply later intentional changes only after checking their compatibility.
A restored backup loses changes made since it was taken and may affect other HA
configuration. Heads are external equipment: backup recovery does not roll back
commands they already received.

## Moving from the YAML package

The integration replaces the package's fixed two-zone helper/automation arrangement
with integration-owned entities and 2–8 rooms. It retains the shared decide/act/self-heal
approach, but newer fan, sensor, delivery, and UI behavior differs. Automations and
dashboards that reference the old `input_*` IDs need updates. Run only one controller
for a set of heads.

## Per-room sensor freshness profiles

Initial setup does not ask for a reporting cadence. After setup, open
**Configure** and enter a room's documented report interval, maximum age, and
optional startup grace in the advanced per-room fields. Maximum age must be at
least the interval. If maximum age is empty, MXZ uses three expected report
intervals; an explicit maximum overrides that default. Startup grace defaults
to the resulting maximum age. Choose `ha_state_write` only when every write is
a current acquisition; choose `sample_timestamp` only with exactly one trusted
sample timestamp or sequence attribute. When the source has no trustworthy
heartbeat, clear all three duration fields and both marker fields before
selecting `unknown`: MXZ then shows the room as cadence unknown and applies no
timeout. Saving reloads the integration, so a valid profile takes effect on
that reload. An invalid submission changes neither that profile nor any other
setting in the form.

## Entity ID mapping

| YAML package (`input_*` helper)        | Integration entity                  |
| -------------------------------------- | ----------------------------------- |
| `input_number.hvac_primary_target`     | `number.*_<zone>_target`            |
| `input_number.hvac_secondary_target`   | `number.*_<zone>_target`            |
| `input_boolean.hvac_primary_enable`    | `switch.*_<zone>_enable`            |
| `input_boolean.hvac_secondary_enable`  | `switch.*_<zone>_enable`            |
| `input_boolean.hvac_coordinator_enable`| `switch.*_coordinator_enable`       |
| `input_boolean.hvac_eco_idle`          | `switch.*_eco_idle`                 |
| `input_select.hvac_shared_mode`        | `select.*_shared_mode`              |
| `input_datetime.hvac_last_mode_change` | *(internal — no entity)*            |
| `sensor.mxz_plan`                       | `sensor.*_plan`                     |

The `*` prefix is generated by Home Assistant from the integration's device name, and
`<zone>` from the zone's own name — setup pre-fills each zone's name from the head you
picked and lets you change it before saving, so a head called "Bedroom" gives
`number.mxz_coordinator_bedroom_target` unless you name that room something else. (Entries carried
over from an integration install predating v3.0.0 keep their original
`..._primary_target` / `..._secondary_target` IDs for the first two zones — see
"v2.x → v3.0.0" below.) A zone's name is set on setup's room-names step and is edited
on Reconfigure (see "Renaming and reordering rooms" below); renaming the head itself
does not relabel these entities — and entity IDs are fixed at creation either way, so
nothing you rename later moves them. The plan sensor exposes the same
top-level attributes as before (`primary_demand`, `secondary_engage`, `standoff`, …),
plus a `zones` list — one dict per zone with `name`, `demand`, `engage`, `temp`,
`target`, `enabled`, and `fan_hold` (true while that zone's fan is manually held).
`fan_hold` is what a "who's driving the fan" dashboard reads.

Since **v2.1.0** the integration also creates a native single-target thermostat per
zone (`climate.*_<zone>_thermostat`) — see "Single-target HomeKit/Google tile" below.

### YAML transition steps

1. **Note your current setup** — screenshot your target values, which rooms are
   enabled, and any automations that read/write the old helpers.
2. **Stop the package's head-writing automations** before setup. Install the
   integration (see the README's [Quick start](../README.md#quick-start)) and select
   2–8 heads and a sensor per room.
   Leave the new coordinator and rooms disabled while checking the mapping.
3. **Remove the YAML package** (or comment out its `!include`) and reload/restart as
   its helpers and automations require. Confirm its head-writing automations are gone
   before enabling the integration.
4. **Re-point automations/dashboards** at the new entity IDs (table above).
5. **Set targets and room enables**, then turn on `switch.*_coordinator_enable`.
   Tunable constants (S, D, hysteresis, eco extremes, clamp, resting-mode bias) live in
   the integration's **Configure** dialog.

### Return to the legacy YAML package

Keep a copy of the package and its previous helpers/automation settings before the
transition. Disable and remove the integration entry, then restore the package include
and its saved configuration. Reload/restart HA as the YAML components require. Check
its helper values and raw heads before enabling its automations. This does not transfer
integration targets, registry identities, freshness profiles, or fan restore data into
legacy helpers. It is distinct from an older integration-artifact rollback.

## Single-target HomeKit/Google tile (v2.1.0+)

The integration now ships a **native single-target thermostat per room** —
one `climate.*_<zone>_thermostat` per zone.

Each is a clean one-number "Auto" tile (`off` / `heat_cool`, a single setpoint — never a
dual heat/cool threshold) that binds directly to HomeKit/Google. (A room you switch to
the opt-in [dual setpoint](#dual-setpoint-3100) shows a range instead.) It shows and changes the
same room as the room's `number.*_target` and `switch.*_enable` entities: setting the temperature
sets the target, turning it off disables the room, and the coordinator stays the sole writer to
your real heads. A call that carries a mode and a temperature together is applied as one change. **Expose only these `climate.*` thermostats** to HomeKit/Google — not
the raw head `climate` entities (two tiles per room would fight over the same heads).

Optional **vane control**: if your heads expose vertical/horizontal vane `select` entities,
pick them in the config flow and they appear as swing modes on the thermostat tile.

## Resting-mode bias (v2.2.0+)

When **no room is calling**, the coordinator has to pick a shared mode to idle in. By default
it holds whatever was **last called** — but that can leave the system sitting in the wrong mode
for the season (e.g. resting in `heat` on a summer day until a real cool demand finally arrives).

The **Resting mode** option (Configure → options) lets you bias the idle mode:

| Setting | Idle behavior |
| --- | --- |
| `last` (default) | Hold the last called mode. Unchanged from earlier versions. |
| `cool` | Always settle on `cool` when no room is calling. |
| `heat` | Always settle on `heat` when no room is calling. |

The bias changes **only the neutral resting mode** — a genuine opposite demand (a room past its
demand threshold) still flips the shared mode, and the flip obeys the same mode hysteresis as any
other change. The default `last` preserves existing behavior, so upgrading needs no action.

**YAML package:** the same control is `input_select.hvac_resting_bias` (options `last` / `cool` /
`heat`). It has no `initial:`, so your choice persists across restarts; an unset value reads as `last`.

### No longer need the echavet proxy for the tile

Earlier versions relied on the echavet `mitsubishi_climate_proxy`
`coordinator_single_target` mode for the single-target surface. That mode is hardcoded to
write the legacy package's `input_*` helpers, so it pairs with the YAML package, **not** this
integration's entities. With the native thermostats you don't need the proxy at all. (The
`mxz_recompute` event is still honored, so any existing proxy/automation nudge keeps working.)

## v2.x → v3.0.0 (N-zone)

**Fan boost defaults ON from v2.10.0/v3.0.0.** If you never saved the option, the
delta-proportional fan is now active; opt out anytime under **Configure → Fan boost**.
An explicitly-saved off stays off.

**Manual fan holds no longer release themselves (v3.0.0-beta.18; already in the v2
stable line since v2.18.0–v2.20.0).** Coming from v2.20.0? You have this and the restart
fix below already — nothing changes for you. Two rules used to end a
hold without you asking: one folded a slider hold at the head's top speed back into `auto`
whenever the fan boost would have commanded that speed anyway, and one read *sliding to* max
as handing control back. Both are gone — every hold, at every speed, stays until you release
it with the **Fan auto** switch or by setting the fan to `auto`. If you relied on either, use
the switch instead. (beta.17 removed the first only partially: a slider hold could still
release itself on drift. beta.18 is the complete change.)

**Fan-hold restore introduced in v3.0.1.** The **Fan auto**
switch stores held/not-held intent for reconciliation with the head's report at
startup. That distinguishes a saved hold from automatic residue, but earlier releases
still failed the idle/delayed-report shape corrected in 3.4.0 below. A fan speed set from
a wall remote while HA itself was down, on a room that was not held, reads as leftover
and is cleared; and the first restart after upgrading (before the switch has stored
anything) can fall back to interpreting the reported speed. See the 3.4.0 correction
below for the bounded idle/delayed-report case and missing-record limits.

**A restart no longer parks a boost-driven head as "held" (beta.18, completed in
beta.19; ported to the stable line as v2.19.0/v2.20.0).**
The fan latch seeds from whatever speed each head reports at startup, and a head the boost
had been driving reports *our* speed — which used to seed as a manual hold, turning
**Fan auto** off and stopping the boost for that room until someone flipped it back on.
beta.18 fixed this only for a head sitting at the lowest speed the ladder would pick;
mid-ramp-down — where hysteresis deliberately holds the fan a rung higher — it still parked
the head as held. beta.19 accepts any speed the ladder would hold at the current delta. A
genuine manual hold (a speed the boost wouldn't be using) still survives the restart.

Automatic — nothing to do. On first startup the config entry migrates from the flat
primary/secondary shape to an ordered `zones` list. Zones 0/1 keep the `primary`/`secondary`
entity unique_ids. Existing registry records keep their entity IDs, preserving those
references in history and dashboards. Other runtime changes can still affect what a
dashboard reports. To add more
zones to an existing entry, use **⋮ → Reconfigure** on the config entry (see
[Reconfigure](SETUP.md#reconfigure-heads-rooms-and-sensors)) — no need to remove and re-add.

**Display names follow the zone.** Every zone's entities are labelled with that zone's
name ("Bedroom target", "Bedroom enable"), including the first two — they used to read
"Primary"/"Secondary" no matter what you called the head. Display only: entity IDs,
history, and dashboards are untouched. An entry migrated from the flat v1 shape names
its first two zones "Primary"/"Secondary", so those labels don't move at all — override
them per entity in HA if you want something friendlier. A fresh install lands on the
zone-named IDs from the start.

**Per-zone Fan auto switch.** Every zone also gains a registered
`switch.*_<zone>_fan_auto` entity — a live mirror of that zone's manual-fan hold (ON = boost
drives, OFF = a manual speed is held) and the discoverable way to hand fan control back; see
[Who drives the fan](FEATURES.md#who-drives-the-fan). The entity is available only while the head advertises fan
control with the exact `auto` token. It keeps the same registry identity through a temporary
capability loss or late head startup. The switch restores one held/not-held value across a
restart so the coordinator can distinguish your hold from its own leftover boost speed.
Purely additive: no existing entity IDs change.

**Per-room drift (v3.2.0).** Each room gains a `number.*_<zone>_drift` — its own
re-engage band, for presence automations (tight when occupied, wide when empty). Purely
additive: it defaults to the global drift and nothing changes until you write it. The
entity is config-category, so it sits on the device page and stays out of auto-populated
dashboards.

**Live airflow display.** If a head publishes its actual blower speed (CN105/ESPHome
heads expose a `stage` text_sensor), I auto-detect it at setup and mirror it onto that
zone's thermostat tile, so the fan dial tracks real airflow while the firmware runs its
own `auto` ramp instead of freezing on the last commanded token. Display only — it never
changes what I command. Auto-detected, with a per-zone override under **Configure**
("… airflow sensor"). Purely additive: no entity IDs change, and heads that don't publish
a `stage` sensor just keep showing the commanded token.

**New plan-sensor attributes.** The `zones` list above is the additive surface: each
zone dict now carries `fan_hold` (true while that zone's fan is manually held) — the same
value the Fan auto switch mirrors. Existing top-level attributes are unchanged.

## External inhibit / low-power standby hold

**Purely additive, opt-in — nothing to do on upgrade.** A new optional **standby hold**
lets an external signal drop the whole coordinator into a low-power state and bring it
back on its own. Under **Configure → options**, set:

- **Standby hold entity** (`inhibit_entity`) — a `binary_sensor` / `switch` /
  `input_boolean` to watch: a grid-status sensor, a load-shed switch, a "vacation" boolean.
- **Hold when the standby entity reads this state** (`inhibit_active_state`) — default
  `on`. Many grid sensors are inverted (they read `off` when the grid is down); set this
  to `off` for those.
- **What held heads do** (`inhibit_action`) — `eco` (default: software protection band),
  `off` (commands power-off; no temperature protection), or `fan_only`.
  Neither protection nor zero electrical draw is certified by those commands.

While the watched entity is in its active state, normal coordination is suspended and
every coordinated head is parked at the chosen action; when it clears, normal coordination
resumes on its own. The hold is a **separate gate from the kill-switch**
(`switch.*_coordinator_enable`) — it never changes your enable setting, so there is no
prior state to snapshot or restore. This replaces the common grid-down automation pattern
of snapshotting the master switch, disabling it for the outage, and restoring it after.

**Fail-safe direction, on purpose:** if the watched entity is missing or reads
`unavailable` / `unknown`, the coordinator treats it as **not held** and keeps
coordinating normally. A stuck or dropped sensor must never park the house indefinitely —
even at the cost that a grid sensor which *itself* loses power during an outage will let
coordination resume. Point `inhibit_entity` at a signal that stays reported through the
event (e.g. a UPS-backed grid sensor).

**Interactions.** During a hold the fan machinery is frozen (a manual fan hold is
preserved and reconciled on release, the same way a restart reconciles it); vane kicks are
suppressed (a kick would wake a parked head); and the off-while-enabled self-heal stands
down (a head the hold parked is not "drift"). The plan sensor gains a top-level
`inhibited` attribute (true while held).

## Idle action (v3.3.0)

**Purely additive, opt-in — nothing to do on upgrade.** A new **Idle action** option
(Configure → options, `idle_action`) picks how a satisfied head (or a standoff loser)
parks: `fan_only` (default until [the change above](#idle-action-default-350)), `off` (requests power-off), or `off_after_dry` (fan_only for a coil-dry period after active cooling —
`coil_dry_minutes`, default 10 — then off; heating parks off at once). The `off` choices
request that the indoor fan stop. They do not establish the cause of a smell or the
position of a refrigerant valve. Parked-head refrigerant behavior depends on model and
hardware settings. See [How a satisfied head idles](FEATURES.md#how-a-satisfied-head-idles).

**Interactions.**

- The off-drift self-heal is now **plan-aware**: a head the plan parked off never arms
  it, while a head someone turned off during an active call (or mid coil-dry dwell)
  still heals. With `fan_only` (the default at the time), a head intentionally parked in
  that mode is not treated as off drift.
- On the way into an `off` park the coordinator first returns a boost-driven fan to
  `auto`, while the head is still awake. Missing/delayed reports still need restore
  reconciliation; the request alone proves no delivery. A genuine hold is not given
  that automatic fan write and survives the
  park and the restart, restored by the **Fan auto** switch as before.
- A vane change on a parked-off head wakes it briefly (the vane kick) and parks it
  again, the same way an eco-off head always has.
- The coil-dry dwell is a timestamp comparison re-derived on every recompute, so a
  restart mid-dwell can start a fresh dwell. Its expiry schedules another decision;
  a pending or failed external handler can still delay physical parking. A head
  observed `off` at startup owes no dwell.
- Eco/away and the standby hold are unchanged and take precedence as before — an
  eco-satisfied head parks off at once, with no coil-dry dwell.
- The plan sensor gains a top-level `idle_action` attribute.

## Fan ownership and command delivery (3.4.0)

The issue 25 correction distinguishes automatic fan residue from a manual hold in the
invented idle/delayed-auto-report restore shape. The frozen comparison retains the
released failure and candidate success, with a manual OFF twin that must stay held.
It does not identify a reporter's household cause or prove every crash/reboot shape.
An injected handler failure also exercises unavailable-switch persistence while heads
remain registered; it is not a head-disappearance test.

An in-flight `cool`/`heat` run resumes only when the coordinator and that room both
restore enabled, the head supplies usable observed mode evidence, and the room sensor
is valid and not stale under an enforced freshness profile. If the head loads late,
startup intent can wait for that evidence. Construction and live enables adopt no prior
run. 3.3.0's construction-time compute could consume
the seed while rooms were still disabled; the newer restored-intent path fixes that.
Turning a room ON or OFF clears its latch. A target change while the coordinator is
OFF, the room disabled, or startup unresolved also clears the pending run, so the next
enabled decision starts coasting and uses the ordinary re-engage band. Live retargeting
of an enabled resolved room retains its head-mode reseeding behavior.

Clean restored switch states use ordinary RestoreEntity state; unavailable states use
extra restore data for held/not-held intent and echo baselines. A recognized hold
survives. For a room that was not held, a speed the boost could never have set (outside
its ladder or above the boost ceiling) is held. A room idling under idle action
`fan_only` that reports any speed the boost could have set is read as the coordinator's
own idle, whether or not a record exists: such a head can report a speed of its own
while idling, and a hold there would never clear (issue 25). Without a usable record
this also needs an entry at least ten minutes old whose coordinator switch restored ON,
so a fresh install, re-added entry, or first enable still honors the reported speed. Any
other room with a record reads a speed matching its remembered commands as residue and
holds any other; missing, invalid, or stale records fall back conservatively to the
reported speed. The cost: a speed changed by hand on an automatic room while HA was
down may be read as residue and handed back, and on a `fan_only`-idle room any speed
the boost could have set is. Explicit Fan auto ON can wait for a usable report, and a
later OFF cancels that handback. Restore data is not a durable command-delivery journal.

No saved record is normal on a fresh install or for a newly added room; it adds no
fan-hold reason. A stale record says it belongs to an older entry; a present but
unusable record says it is missing or malformed. Valid hold restoration or explicit
Fan auto ON clears the restore reason. These are diagnostic wording and disclosure
changes, not new ownership or restoration rules. A head advertising fan
control but reporting no current `fan_mode` receives no fan write. ON may be saved as
`fan_on_pending` until a usable speed report; OFF cancels it.

Head calls are serialized per head. A slow handler leaves newer intent deferred for
that head while independent room delivery can proceed. After a return, current inputs
are recomputed rather than blindly replaying an old plan. Manual intent and unload
retire follow-on automatic work; an external call already accepted can still finish.
The plan's per-room command status, timestamps, and control reasons expose software
observations, not physical receipt. A global update failure can still make coordinator
entities unavailable. Normal RestoreEntity and Voluptuous remain in use; HA 2026.11
restore API changes are outside this release's tested scope.

Manual fan picks from the room thermostat use that same head lock and wait behind
the current call, including a hung call. Peer heads can progress concurrently. A coast
follow-up refresh lets an echo-less head advance after a park. Sensor-event refreshes
are coalesced when a newer decision already covered the input; pending delivery can
request a follow-up outside the ordinary debounce. Multiple requests can coalesce;
this is not a promise of one compute per sensor write.

### Added diagnostics and state events

Room thermostats and plan `zones[]` add `command_attempted_at`, `command_returned_at`,
`command_failed_at`, `command_retired_at`, `command_status`, `command_error`,
`command_ownership_retired`, `command_deferred`, `command_timestamp_basis`,
`plan_target_basis`, `vane_retirement_cleanup`, and `control_reasons`. Plan `zones[]`
alone adds `head_state_updated_at`. Fan auto adds `last_fan_command`, `prior_fan_command`,
`fan_control_reason`, and `fan_on_pending`. See the
[diagnostic surface map](ENTITY-MAP.md#integration-diagnostic-surfaces-340).
Last/prior tokens are echo/adopted-observation baselines, not a command receipt log.
Missing observations say `not yet recorded`; a service return proves only an HA
handler return. Delivery listeners publish immediately outside decision completion.

These attributes are volatile. Fan-state, reason, and command-progress changes can
emit a thermostat `state_changed` event with unchanged visible mode/temperature.
Recorded entities may therefore add history/storage, and bare state-trigger
automations may run more often. Select explicit transitions or relevant attributes
for your automation. `head_state_updated_at` is kept off the room thermostat so a head
attribute-only update it does not display adds no thermostat event or recorder row;
the plan carries it as of its last update and the head entity shows its own live time.
Recorder database rows, bytes, and one-hour growth remain unmeasured. No recording
policy changed for this release.

## Startup warning for a sensor that is still loading (3.4.2)

While Home Assistant starts, a room sensor whose integration has not loaded yet is
missing, `unavailable`, or `unknown` for a while. Up to 3.4.1 MXZ logged a "has no usable
reading" WARNING for it on every restart. From 3.4.2, when the entry is set up before
Home Assistant is running, that WARNING waits for the recompute MXZ already schedules
40 seconds after Home Assistant's start event (`STARTUP_RECOVER_DELAY`). Until then each
such room logs one DEBUG line. If the sensor still has no usable reading at that
recompute, the WARNING is logged once, and the usual "reporting again" line follows when
it recovers. A sensor that loads in time logs neither.

- Only the log changes. From the first compute the room makes no automatic demand, its
  head parks by the idle action, and `sensors_ok` is false, as in 3.4.1.
- Only startup waits. Reloading the entry or adding one while Home Assistant is running
  warns at once, and a stale sensor (freshness check) is never deferred.

## Configure is a menu of pages (3.4.1)

Configure no longer opens one long form. It opens a menu: Comfort, Fan and idle,
Seasons, Away and setpoint limits, Standby hold, and Rooms (one page per room, titled
by the room's name). Rarely changed fields sit in collapsed sections. Setup's **Change
advanced settings** opens the same pages. No stored key, entry version, validation rule,
or error key changed, and nothing is migrated.

- Submitting a page saves that page only, with one reload. A page never changes a
  setting it doesn't show: saving Comfort keeps the standby hold entity, and saving one
  room keeps every other room's vanes, airflow sensor, and freshness profile.
- Clearing **Weather source** on Seasons now removes it, as clearing **Hold signal** on
  Standby hold removes the hold. In 3.4.0 a cleared weather source was kept.
- Validation is per page. A value saved by an older version that its page would now
  refuse no longer blocks unrelated edits. The menu's **Needs attention** line names it
  and the page that fixes it.
- An error on a field inside a collapsed section is shown above that section, which
  opens.
- Field labels changed. The 3.4.0 sections below use the old labels; [Configuration](CONFIGURATION.md#every-setting-and-its-default) has the new
  ones and the page for each pair.

## Setpoints on °C-native heads in a °F system (3.4.1)

A head that only holds 0.5 °C steps (ESPHome CN105) reports some whole-°F setpoints
0.5 °F off, such as 64.5 for 64. Up to 3.4.0 MXZ re-sent `set_temperature` about every
10 seconds while such a room ran. From 3.4.1 MXZ compares setpoints in the head's own
unit and step, so it sends once and still corrects a setpoint someone else changed. Since
then such a room's target can also be a half °F, and lands on a setpoint the head holds; see
[Room target steps follow the head](#room-target-steps-follow-the-head-unreleased).

## Configure value validation and older saved values (3.4.0)

Configure and setup's advanced tuning reject non-finite numeric comfort values
(`nan`, `inf`, `-inf`). This includes Demand threshold S, Re-engage drift, Mode
hysteresis, Coil-dry minutes, both Eco extremes, both Firmware setpoint limits,
both Lockout safety limits, and both forecast Changeover thresholds. The first four
are magnitudes/durations and cannot be negative. Demand threshold, Mode hysteresis,
and Coil-dry minutes may be zero. Re-engage drift additionally keeps its selector
bounds, 0.5–5 °F / 0.25–2.5 °C. Temperature thresholds may be negative, including
ordinary negative Celsius temperatures; the validation does not ban them.

| Actual Configure labels (temperature fields use HA's unit) | Rule / error key |
| --- | --- |
| Eco heat extreme / Eco cool extreme | Heat ≤ cool; `eco_band_inverted` if reversed. |
| Firmware minimum setpoint / Firmware maximum setpoint | Minimum ≤ maximum; `clamp_inverted` if reversed. |
| Heat-lockout safety floor / Cool-lockout safety ceiling | Floor ≤ ceiling; `lockout_inverted` if reversed. |
| Cool-lockout when forecast daily high ≤ / Heat-lockout when forecast daily high ≥ | Cool < heat; `changeover_inverted` for equality or reversal. |

Equality is allowed for eco, clamp, and lockout bands. Only changeover requires a
nonzero shoulder band. Ordering errors mark both fields. Non-finite values show
“Enter a finite number” (`not_a_number`); negative magnitudes/durations show
“This value cannot be negative” (`must_not_be_negative`). Selector bounds also apply.

3.3.0 could save combinations now rejected. Upgrade/migration does not silently
rewrite or newly validate those stored values. The entry continues to use them;
retention is not evidence they are safe or useful. In 3.4.0 the next Configure
submission validated the submitted form, including saved values supplied as defaults,
so even an unrelated edit could be refused. From 3.4.1 only the page that shows the
value refuses it, and the menu's Needs attention line names it (see
[Configure is a menu of pages](#configure-is-a-menu-of-pages-341)). Repair the indicated
numeric values and both members of any inverted/equal-changeover pair on that page.
A refused submission saves none of its other settings and does not reload the entry.
Freshness has separate finite **positive-minute** and whole-profile requirements in
[Stale room sensors](#stale-room-sensors-340); comfort's zero allowances do not apply there.

## Head capability validation (3.4.0)

New setup requires each selected climate entity to advertise both `heat` and `cool`. Its
advanced tuning step lists only parking choices supported by every selected head:
`fan_only` requires `fan_only`, `off` requires `off`, and `off_after_dry` requires both.
When the default (then `fan_only`; now `off_after_dry`) is unavailable, setup requires an explicit
supported choice instead of silently storing a different default.

Reconfigure validates new head selections against the entry's saved idle action. An
incompatible submission leaves the entry, options, identity, and head ownership unchanged
and names the supported alternatives. The options flow applies the same rule when you change
**Idle action**. 3.4.0 did not migrate or rewrite existing entries; if an older entry stores an
action its current heads do not advertise, Configure lists the compatible alternatives and
requires you to choose one explicitly.

If a stored head has no state or unknown/malformed `hvac_modes`
(`head_capabilities_unavailable`), advertises modes missing either `heat` or `cool`
(`head_missing_heat_cool`), or the heads have no common parking mode
(`head_missing_idle_modes`),
Configure shows a recovery error before it builds the idle selector. It keeps the entry and
its saved defaults unchanged. Restore the missing capabilities or reconfigure compatible
heads, then retry. You cannot save other tunables in Configure until the configured heads
resolve.

This blocks every Configure save, including unrelated comfort or freshness edits.
From 3.4.1 Configure shows this error instead of its menu.
An `unavailable` state that retains the required capability attributes can pass;
the gate reads capabilities rather than requiring a particular availability state.
Recover the head integration's metadata or select compatible heads in Reconfigure,
then reopen Configure.

The room thermostat now advertises fan control only when the underlying climate entity has
Home Assistant's fan-mode feature and a non-empty option list. It passes those option strings
through exactly. The separate **Fan auto** handback entity stays registered, but it is
available only when that exact list contains `auto`. If the head loads late, the entity returns
under the same identity and reconciles its restored held/not-held value. Heads that spell or
model automatic fan differently retain their own manual fan options but are not presented as
supporting the coordinator's `auto` handback.

HomeKit/Google bridge timing when a head's fan capabilities arrive after accessory
creation is untested. Conditional entity-feature tests do not establish that a bridge
adds its fan control without reloading. No live household or sign-in test is implied.

## Room records and holds across reload and restart (3.4.0)

Each room's `number.*_<zone>_drift` record is no longer removed and recreated on every
setup. Home Assistant 2026.x carried a deleted record's name, area, and disabled flag
back, so the loss showed only on older cores: on Home Assistant 2024.12 a drift number
you renamed, filed into an area, or switched off came back plain and enabled after each
reload and each restart. Rooms you drop are still pruned, and a pruned room does not
come back.

A fan hold now also survives a restart that caught the head's integration unloaded. The
**Fan auto** switch is unavailable while its head is missing from the state machine, so
Home Assistant stored `unavailable` rather than the hold, and the hold was lost. The
switch now carries the held-or-not value beside its state, so your hold returns when the
head does. A hold you released before the restart stays released, and a head that is
still missing after the restart still reads unavailable.

## Invalid room sensors (3.4.0)

**No configuration change — one behavior change to know about.** A room sensor reading
the coordinator cannot trust now steps aside *before* both the normal and the eco demand
test. That room supplies no automatic temperature demand until its reading is valid. Invalid
means: the sensor is missing, `unknown`, or `unavailable`, its state does not parse as a
number, it parses as `nan` or `±inf`, or it declares a unit that is not `°C`, `°F`, or `K`.

**Interactions.**

- A sensor whose unit attribute is **absent or `null`** is still read in your HA
  system unit. An empty-string unit (`""`) is an explicit unsupported string, not
  absence, and is rejected just like `%` or `W`. Other unsupported strings and
  non-string unit values are also invalid. Setup/reconfigure cannot save these
  unsupported units; at runtime the room contributes no automatic demand.
- A sensor whose state carries a different supported unit than the system is converted
  once. Home Assistant already normalizes most temperature sensors to the display unit
  before storing them, so this only bites a per-entity unit override.
- No plausibility range was added: a finite supported-unit temperature passes the
  reading check. Age is a separate, opt-in freshness check described below. Without
  that contract, a stale-but-valid number is still eligible.
- An invalid room parks by the configured idle action (`fan_only` was the default then;
  see [Idle action default](#idle-action-default-350)), or `off`
  when eco/away is holding it. Other rooms are untouched: the shared mode is decided by
  the healthy rooms alone, and the plan's `sensors_ok` attribute goes false.
- The room's `temp` in the plan sensor's `zones` list is now `null` while the reading is
  invalid, where v3.3.0 showed the target default (70 °F / 21 °C) as if it had been
  measured. **A dashboard or template reading `zones[i].temp` must tolerate `null`.** The
  room's own thermostat tile likewise reports no current temperature rather than a
  fabricated one.

## Stale room sensors (3.4.0)

**Opt in per room; nothing changes until you do.** An entry saved by an older version
configures no reporting cadence, so every room keeps an unknown cadence and no reading is
rejected for its age — exactly v3.3.0's behavior. There is no default cutoff, and none is
derived from another room, from history, or from Home Assistant metadata.

A room is checked for age only when it says **both** how often its sensor reports **and**
what makes one of that sensor's writes a reading. Either half alone leaves the room's
cadence unknown. The keys live in each room's entry (`zones[i]`); the three durations are
in **minutes**:

| Key | Meaning |
| --- | --- |
| `report_interval` | how often this sensor reports. The maximum age becomes three of these: the room goes stale when the third due report has not arrived. |
| `max_age` | an explicit maximum age, used instead of three intervals. Enough on its own. It must be at least `report_interval`: a shorter one is not raised to fit, it makes the profile invalid (below). |
| `startup_grace` | how long a room with a valid reading is provisionally eligible after a restart or reload. Defaults to the maximum age. A room that starts healthy on a sample time already present does not use it, and a room whose reading is unusable at load gets none: it is rejected at once. |
| `evidence_basis` | what this source can prove. `unknown` (the default) is never checked for age. `ha_state_write` says the source's own contract guarantees every write it makes — including the first one after a restart or reload — is a current reading. `sample_timestamp` says the source publishes a trustworthy marker. |
| `sample_timestamp_attribute` | with `evidence_basis: sample_timestamp`, the entity attribute carrying the time the sample was taken. It must be a time with a zone, no later than now, and later than the last one accepted. |
| `sample_sequence_attribute` | the alternative marker: an attribute carrying a number that increases with each new reading. A sequence has no clock, so the room's window runs from when Home Assistant received the increase. Name this **or** `sample_timestamp_attribute`, not both. |

A profile with a duration that is not a finite positive number, or with a maximum age
shorter than its interval, is invalid as a whole. **Configure** rejects the whole
submission with one explanation and keeps the last valid profile and every other setting;
nothing in the invalid submission reaches the entry. Nothing is read as unset, raised, or
rounded into a cutoff. A hand-edited invalid profile already in the entry is still logged
once at load and enforces nothing, exactly like no profile. A maximum age with no trusted
basis is logged too, once, and enforces nothing — a duration says how often a source
promises to write, not whether its writes are readings.

Only an **advancing** marker is a report. Two cache flushes carrying the same sample time
leave the deadline where it was, and a marker from the future, or older than the last one
accepted, is shown but never used. So a cloud integration that writes to Home Assistant
on its own schedule goes stale on its device's clock, not on its own.

A marker write is looked at once, when it arrives, and what it proved is kept on record
for the room; later recomputes read that record rather than the entity again. So a
sequence's window runs from the instant Home Assistant received the increase, and a
later write carrying the same number does not move it. A marker rejected on arrival — from
the future, or out of order — stays rejected: a recompute an hour later, when the clock
has caught up with a future sample time, does not turn the same write into a report. Only
a new write can. Every write is looked at, changed or not, against the last marker
accepted: a source that sends the same sample again once its time has passed, and it is
still inside the maximum age, is reporting, and the room recovers on that write.

A source can still misstate its contract. Declaring `ha_state_write` for a source that
replays a restored or cached value makes that replay look current for one maximum age,
and repeated cache writes can keep extending the deadline. Home Assistant's timestamps
cannot detect that mistake; only the sample-marker basis can.

After initial setup, configure these keys through **Configure**. The coordinator reads them
from the entry's data or options.

**Interactions.**

- Invalid readings are unchanged and still come first: a missing, `unavailable`,
  non-numeric, non-finite, or wrong-unit value is rejected immediately, whatever its age.
  Age is only ever asked about a reading that is otherwise valid.
- A stale room leaves automatic demand, drops its engagement latch, and its head parks
  through the same idle path a satisfied room uses — `fan_only` (the default then), `off`
  (after the usual fan handback), or `off_after_dry`, and `off` while eco or
  away is holding the room. A standby hold still parks every head its own way. Healthy
  rooms are unaffected: the shared mode is decided by the rooms that still vote.
- A recognized manual fan hold is not touched by any of this. The room's automatic demand
  is suspended; the speed you are holding is not written over.
- The room keeps publishing its last real reading, with `sensor_health` and `sensor_age`
  (seconds since the last write) beside it in the plan sensor's `zones` list. No value is
  substituted and no other sensor is read in its place. The plan's `sensors_ok` attribute
  now also goes false for a stale room, as it already did for an invalid one.
- Under `ha_state_write`, an unchanged write counts as a report: a sensor that keeps
  publishing the same temperature stays healthy, and only silence expires. Under
  `sample_timestamp`, a write counts only when its marker advances: a cached value
  written again with the same marker is not a report, and the room expires on its sample
  clock however often Home Assistant is written.
- Recovery needs one report that is both valid and still inside its own maximum age. A
  replayed or backlogged value older than the window does not recover the room. On a
  marker basis the report must also be NEW since the room became unhealthy: a sensor that
  goes `unavailable` and comes back with the same marker has re-sent the reading it had,
  and the room stays parked until the marker advances. Under `ha_state_write` the return
  write is itself a new reading, by the source's contract, and recovers the room.
- The room is reconsidered at the deadline itself, with no added allowance. A report that
  arrives at that instant moves the deadline and the room stays healthy; a report that
  arrives after it recovers the room, but does not erase the episode it already missed.
  The head write that follows a park or a recovery goes through the ordinary refresh
  path, so it lands within its debounce rather than in the same instant.
- One `warning` opens an unhealthy episode and one `info` closes it. A stale room that
  then goes `unavailable` does not log a second failure.
- **Reload and restart lose sensor health.** Reloading the entry builds a new coordinator,
  and nothing about health is stored, so a value already sitting in Home Assistant cannot
  be told apart from a restored one. What each room starts as depends on its reading
  first, then on its evidence basis. A room whose reading is missing or unusable at load
  is rejected at once, with no grace, exactly as the first bullet says. A
  `sample_timestamp` room whose sensor already carries a valid reading and a sample time
  inside its maximum age starts `healthy`: the sample dates itself, its window runs from
  that time, and no grace applies to it. A sample sequence found at load is a baseline
  only, and an `ha_state_write` room needs a write made after the load, so those rooms,
  given a valid reading, reopen as `awaiting_report` — eligible, and flagged — until the
  first witnessed report or the end of one `startup_grace`, whichever comes first. A room
  that was unhealthy before the reload gets that same grace when its reading is valid at
  load: nothing is retained to say otherwise. A room still without a usable reading stays
  rejected. The coordinator logs once per load how many rooms are provisional, how many
  started on their own sample time, and how many were rejected for their reading. What is
  re-derived from Home Assistant is the reading's validity, the age of its last write, and
  the sample marker it carries; what is retained is nothing.
- A source that replays a cached or restored value as a fresh write cannot be told from a
  real one by Home Assistant's timestamps. Declare `ha_state_write` only for a sensor
  whose writes really are new readings; where the source publishes a sample marker,
  `sample_timestamp` is the stronger evidence.
- Every unhealthy entry opens the episode with the reason it entered on — past its
  maximum age, or no usable reading — and the room's return to eligibility closes it. A
  room with an unknown cadence comes back to `cadence_unknown`, not `healthy`: nothing
  about it was proved, and nothing about it is enforced.
- The line that opens a stale episode says what expired: the age of the last qualifying
  report against the maximum age, or the startup grace with no report witnessed inside
  it. The age of Home Assistant's last write is given beside it, in parentheses, as a
  diagnostic only — for a cached source the two differ, and a write from this second can
  sit beside a report that is fifteen minutes old.

## Renaming and reordering rooms (3.4.0)

**No configuration change — two behavior changes to know about.**

Reconfigure's second step now carries a **Room name for head N** field per room,
pre-filled with the room's current name. The name it saves lands in the room's existing
`name` key, and it relabels that room's target, drift, **Follow global drift** button,
enable switch, **Fan auto**, and room thermostat. Clear the field to fall back to the head's own name. A name you typed
into an entity's own settings still wins: Home Assistant shows your name, not the room's.
Entity IDs, unique IDs, and the registry records themselves are untouched by a rename, so
history, dashboards, and automations keep working.

Reordering the head list used to move each room's **settings** as well as its priority.
The room entities are keyed by priority slot (position 1 is `primary`, position 2
`secondary`, then `zone_3`…), so swapping two rooms handed each of them the other's
target, enable, drift override, and fan hold. Nothing warned, because every value on its
own looked plausible. A reorder now moves each room's registry records with the room, so
its settings — and the record's own name, area, and disabled flag — arrive wherever you
put it. Entity IDs remain attached to the room; slot-derived unique IDs and the entry's
ordered-head unique ID change. Plan slot attributes follow the new priority.

**Interactions.**

- The plan sensor's slot-keyed attributes still describe **priority**: after a reorder
  `primary_demand` and `zones[0]` are the room you moved to the top, as before.
- Removing a room is unchanged: its entities are pruned on the setup that follows, and a
  room promoted into the freed slot keeps its own settings rather than inheriting the
  removed room's.
- Adding a room is unchanged: it starts disabled, with a fresh target seeded from its
  head and no drift override or fan hold.
- Reordering is a reconfigure action, not a schema migration on ordinary load. It
  re-keys existing room registry records; removed or never-registered records cannot
  be carried. Other 3.4.0 runtime changes still apply on an ordinary upgrade.

From entry v3.1 a reorder no longer re-keys anything: each room has a permanent id, and
Reconfigure saves only the priority order. See
[Rooms keep a permanent id](#rooms-keep-a-permanent-id-entry-v31-unreleased).

## Shared mode offers `cool` and `heat` only (3.4.0)

`select.*_shared_mode` used to list four choices: `cool`, `heat`, `fan_only`, and `off`.
Only two of them are directions the plan can run. Arbitration resolves any value that is
not `cool` or `heat` to `cool` (the same resting fallback a cold start uses), so choosing
`fan_only` or `off` did not stop or park anything on purpose — the coordinator kept
conditioning, in `cool`. When the coordinator was enabled and not held in a fixed-mode
standby park, the apply that followed also wrote `cool` back into the selector, so the
choice usually vanished within a refresh.

They were unreliable stop/park controls, and what they actually did depended on the rest
of the system:

- With the coordinator running, the fallback to `cool` **could park a head that had been
  heating**: that room stops being heated and is left in `fan_only` when it does not want
  cooling. That is a real effect on the heads — just not the one the label promised.
- With **Coordinator enable** off, or while a fixed-mode standby park was holding the
  heads, no apply reached the writeback, so a stored `fan_only` or `off` was simply
  retained on the selector until something else changed it.

Those two choices are gone. Picking one is now rejected by Home Assistant, exactly as any
other unsupported option is.

**Your stored value migrates to `cool`.** An entry that restarts holding `fan_only` or
`off` comes back reading `cool` — the direction arbitration resolves those values to — and
a one-time repair message says so. The stored value does not record which direction the
system had last been running, so the migration does not try to restore one: it lands on
that same `cool` fallback. No hold, override, or persistent state is created by the
migration, and nothing else about the entry changes. A stored `cool` or `heat` restores
unchanged.

Picking `cool` or `heat` by hand is a request for that direction, handled by the same
arbitration as before. A changed direction stamps the mode-flip dwell exactly as an
automatic flip does, and automatic arbitration is free again once that dwell elapses.
Picking the direction already showing changes nothing: the dwell clock stays where it
was, so a repeat choice buys no fresh dwell and creates no hold. This release adds no
expiry, renewal, time-based release, or durable hold of its own. The choice picks a
direction and nothing else:
it does not start the coordinator, wake a disabled room, or lift a lockout, the eco band,
a standby hold, or a setpoint clamp.

### What actually stops or holds the system

| To do this | Use this |
| --- | --- |
| Stop new coordinated control, retaining the last commanded state | `switch.*_coordinator_enable` off (the kill-switch); an accepted external call may still return |
| Hold the heads at the protection band, still conditioning a room at the extremes | the [standby hold entity](#external-inhibit--low-power-standby-hold) (`inhibit_entity`) with its default `eco` action |
| Request a fixed park during an active hold | the same standby hold with **During a hold** (Configure → Standby hold) set to Off or Fan only, while coordination is enabled |
| Take one room out of coordination | that room's `switch.*_<zone>_enable` off |
| Stop a satisfied head's fan instead of circulating | **When a room reaches target** (Configure → Fan and idle) → Off (or Dry the coil (fan only), then off) |
| Turn one head off right now | the head's own controls, with the kill-switch off |

**YAML package:** `input_select.hvac_shared_mode` still lists all four options and keeps its
own behavior. It is the legacy package and is not changed by this release.

## Setup and reconfigure screens (3.4.0)

The config-entry schema stays at version 2 and safety defaults are retained. Setup
stores an ordered `zones` list, room names, and comfort values; sensor freshness is
configured later. Reconfigure can change the head-order-derived entry unique ID and
move existing room registry unique IDs to new priority slots while keeping entity IDs.
New validation can reject submissions older screens accepted. A saved room name can
change display labels. These are real behavior and identity-management changes, even
though the stored keys and schema version are retained.

Setup was three screens, and the third was every comfort tunable. It is now four:

1. **Heads** — the same picker, in the same priority order, plus an optional name for the
   outdoor unit. That name is the entry's title. It is not an entity id and not an option
   key, so naming or renaming it moves nothing.
2. **Rooms** — new. Each box is pre-filled with the head's name; distinct non-empty
   names are required. The result goes in the zone's existing `name` key. The form field
   names are not stored. Reconfigure uses the saved names and allows clearing back to
   the head's current name.
3. **Sensors** — the same pickers, now labelled and listed by room, showing what each
   chosen sensor is reporting and how long ago.
4. **Summary** — new, and the only point at which anything is written. It lists every
   room and offers **Save and finish**, **Change advanced settings**, and **Go back to
   heads and rooms**.

Comfort tunables moved behind **Change advanced settings**. Skipping it validates
an empty submission against the same unit-specific default schema. The optional
changeover and standby entities have no default to store. If the heads cannot support
the default idle action, an explicit supported choice is required before saving.

Setup now refuses one temperature sensor shared by two rooms, a sensor Home Assistant has
no state for, and a sensor reporting a unit it cannot convert. It does **not** refuse a
sensor that is merely unavailable or momentarily non-numeric: the summary names that room
and says it makes no automatic demand until a valid number arrives, which is what the
coordinator already does at runtime. A sensor with an absent or `null` unit is still
read as your system unit; empty-string and other unsupported units are rejected.
Kelvin is still accepted.

The flow shows each sensor's reporting age as information. It stores no maximum age, no
expected interval, and no startup grace, and it times no sensor out.

Reconfigure gained the same shape — heads, room names, sensors, summary — and its room
names moved onto their own step. Clearing a name there still falls back to the head's own
name. Its summary reports each effective stored freshness profile and leaves only
unconfigured rooms at cadence unknown. Comfort and freshness settings stay in
**Configure**: in 3.4.0 one form, the existing per-room override fields plus the six
freshness fields per room, and the same merge-and-mirror save. From 3.4.1 Configure is
a menu of pages, with one page per room (see
[Configure is a menu of pages](#configure-is-a-menu-of-pages-341)).

## A room can return to the global drift (3.4.0)

**No configuration change. One new entity per room, and no migration.**

Each room gains a `button.*_<zone>_follow_global_drift` — **Follow global drift**. It
does one thing: it drops that room's drift override, so the room follows the global
`engage_deadband` again, live, the way it did before anyone wrote its drift number.

This is the way back that per-room drift never had. Every write to
`number.*_<zone>_drift` makes an override, and no value released it — including today's
global value. **An override that equals the global is still an override**, and it keeps
its number when you change the global under it. Following is stored as the absence of an
override, not as a copy, which is why re-typing the global is not the same as pressing
the button.

The press clears the room's stored override. Its drift number republishes at once with the
global value and `override: false`, then the press requests the ordinary debounced
recompute. Applying the global band can change that room's demand, the shared mode, and the
head, exactly as typing the global value would; the recompute is not promised complete at
the moment the number republishes.

**Restore.** No new stored key, and nothing to migrate. The room's drift number already
persists `override` beside its value, and that flag is still the only thing restore
reads: a room you returned to following comes back following (and shows whatever the
global is *then*), an override comes back as that override, clamped into the profile
band. A usable older state with no `override` attribute restores as a follower;
missing or stale records still follow the number's ordinary restore rules. The drift number
owns restoration of following versus override. The button carries no drift setting,
though Home Assistant restores its last-pressed time like any button.

Because the drift number owns that saved state, disabling or removing a room's drift number
also makes its **Follow global drift** button unavailable. After re-enabling the number,
the button stays unavailable until that number has loaded and published its state.

**Scope.** Per room, and drift only. The press clears no target, **enable**, fan hold,
lockout, or engage latch, and it touches no other room. The ordinary recompute may change
control demand, shared mode, and head output after the global band takes effect. There is no
all-room or "reset everything" control, and no default changed. Purely additive: no
existing entity ID moves.

A reorder carries the new record with its room, like the room's other entities, so its
own name, area, and disabled flag arrive wherever you put the room.
