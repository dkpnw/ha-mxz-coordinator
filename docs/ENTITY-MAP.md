# Entity map — what to edit (legacy YAML package)

> **This page is for the legacy manual install** (the `packages/` YAML file). The
> recommended install is now the **MXZ Coordinator integration**, which configures these entities
> through a UI form — no find/replace. See the README's [Quick start](../README.md#quick-start) section, and
> [`MIGRATION.md`](MIGRATION.md) for the integration's entity IDs. Keep reading only if
> you are using the YAML package directly.

The coordinator logic lives in HA `template:`, `script:`, and `automation:` blocks,
which **can't take runtime config** — so configuring it is a one-time find/replace of
a handful of entity IDs in [`packages/mxz_coordinator.yaml`](../packages/mxz_coordinator.yaml).
Replace each placeholder on the left with your real entity on the right.

## Integration diagnostic surfaces (3.4.0)

This section describes the integration's added diagnostics; it is separate from
the legacy YAML mappings below. These existing entities carry the observations:

| Entity surface | Added fields | Meaning |
| --- | --- | --- |
| Room `climate.*_thermostat` and `sensor.*_plan` → `zones[]` | `command_attempted_at`, `command_returned_at`, `command_failed_at`, `command_retired_at` | HA software observation times; missing times are `not yet recorded`. `command_failed_at` is the time of the last failed call and stays after a later command returns. |
| Same room surfaces | `command_status`, `command_error`, `command_deferred`, `command_ownership_retired` | Delivery progress, error, and ownership; a handler return does not prove physical application. `command_error` is the failed call's message, set when a call is `rejected` and `null` again once a later command returns. |
| `sensor.*_plan` → `zones[]` only | `head_state_updated_at` | The head's HA `last_updated` as of the plan's last update; `not yet recorded` if the head is missing. Not on the room thermostat, so head attribute-only updates add no thermostat events. |
| Same room surfaces | `command_timestamp_basis`, `plan_target_basis` | Explicit software-time and computed-intent boundaries. |
| Room `climate.*_thermostat` | `hvac_action` | What the head reports it is doing. Absent while MXZ runs the room and its head is off or reports no action, and while an enabled room's head is unavailable; `idle` for a room at its target or waiting for the other mode; `off` for a room that is off. It is never taken from the plan: read the room's `engage` and the plan sensor's state for what MXZ asked. See [What the thermostat's action shows](FEATURES.md#what-the-thermostats-action-shows). |
| Room `climate.*_thermostat` | `last_request`, `last_run_change` | The last thing asked of the room (`change`: `turned_on`, `turned_off` or `target`; `by`: `person`, `automation`, `head` or `null` when Home Assistant doesn't say; `at`), and the last thing MXZ did with its head (`change`: `heat`, `cool` or `stopped`; `reason`; `at`). Each is `null` until it first changes after a start; neither is saved. Not on the plan sensor's rows. See [The last change in a room](FEATURES.md#the-last-change-in-a-room). |
| Same room surfaces | `vane_retirement_cleanup`, `control_reasons` | Retired vane cleanup observations and current reasons with next steps. |
| Same room surfaces | `parked_setpoint` | What MXZ did with the setpoints it sends a head parked `off` (a single-setpoint ESPHome head) since the last start. The key appears only once MXZ has sent such a head one, held one back, found it already at the target, or stopped it. `status` is `sent` (sent, and not yet shown by the head while off), `shown` (the head showed it while off; the key goes away once the head is on again, until the next park), `held` (a later park found it still not shown and didn't send it again), `not_needed` (the head already showed the target and MXZ was waiting for no setpoint it sent; also gone once the head is on again) or `stopped` (no more parked setpoints until the next start). `value` is that setpoint; once stopped, it is the setpoint the stop was for, with that setpoint's times. `sent_at` is when MXZ made the call, also for one the head refused, and `shown_at` is when the head showed it; both are HA software times, `null` until they happen. MXZ waits for a parked setpoint to show only while the head stays `off`: a head that turns on or drops out first is never stopped as `ignored`, and reads `sent` (or `held`, if a park held it) until it shows the setpoint while off or the next park. `stopped_reason` is `refused`, `ignored` (not shown within a minute), `woke` (the head turned on right after one) or `dropped` (the head went back to its old setpoint a second time), and `null` otherwise; a stopped head also adds a `control_reasons` entry. A parked setpoint never changes the `command_*` fields. |
| Room `switch.*_fan_auto` | `last_fan_command`, `prior_fan_command` | MXZ uses these speeds as baselines to recognize echoes. `last_fan_command` is the latest speed MXZ commanded or adopted. If a local command expires unseen and the head still shows the earlier speed, MXZ keeps that speed in `prior_fan_command` when it sends a new speed. A missing speed reads `null`. |
| Same Fan auto switch | `older_fan_commands` | Speeds the head might still report before a thermostat pick, from overlapping cloud batches or from before an upgrade. Ordinary local fan changes no longer add to this list. The attribute is absent when the list is empty. |
| Same Fan auto switch | `own_fan_speeds` | Which of those remembered speeds a reload or restart may read as MXZ's own writes: the speeds fan boost could write when they were remembered, so a change of Fan boost limits doesn't make one look like a pick. Absent when there is nothing to say: a hold or no remembered speed, a head listing no speed, or an earlier release's record not yet read. Not a delivery journal. |
| Same Fan auto switch | `fan_picked`, `fan_queue` | For a fan speed asked for on the room's thermostat. `fan_picked` is that speed while it is held and the head has yet to show it. `fan_queue` is the speed the head was last seen at (`null` if MXZ has not seen it at one) and then every fan write MXZ sent it since that it has yet to show, oldest first. After the first start on a version that keeps this list, the first of those writes is `null` until the head shows a write sent since: one write from before that start, which the earlier version did not record, may still be on its way. It appears whenever a write is unshown, whoever drives the fan, and goes once the head has shown them all; a write the head never shows stays until it shows a later one. Both are absent otherwise, and both are read back at a reload or restart so the head's late reports of those writes are not taken for someone's `auto`. Not a delivery journal. |
| Same Fan auto switch | `fan_upgrade_writes_left` | How many more fan writes MXZ sends the head before every write an earlier version sent it is behind it: 22 at the first start on a version that keeps `fan_queue`, from that version's records, one fewer for each fan write since, read back at a reload or restart. While it is there, `auto` set at the head's remote while a speed asked for on the thermostat is on its way is read as the earlier version read it ([Who drives the fan](FEATURES.md#who-drives-the-fan)). Absent otherwise. Not a delivery journal. |
| Same Fan auto switch | `fan_control_reason`, `fan_on_pending` | Missing-current-speed explanation (`null` otherwise); `fan_on_pending: true` appears only while an explicit ON awaits a usable speed report. Capability/restore reasons are on the room surfaces above. |

The plan's `zones[]` also exposes `sensor_health` and `sensor_age`; invalid `temp`
is `null`. A fresh install or newly added room has no saved fan record and shows no
fan-hold reason. A record that exists but is stale or malformed adds a distinct restore
reason. No fan write is sent before
the head reports a usable current speed.

A local head can still be catching up when `command_status` says `returned`.
That means the Home Assistant service call returned. `command_deferred` describes
work waiting in the delivery queue. Neither field tells you whether the head has
[reported the requested settings](HOW-IT-WORKS.md#when-a-local-head-takes-time-to-answer).
The room thermostat can already show your latest target while the head still shows
the previous one.

In a diagnostics download, look under the room's `holds` → `head_write_state` →
`record`. When present, `confirmed` contains mode and setpoint values the head has
shown. If a write is pending, `pending.unconfirmed` lists the fields MXZ is still
waiting for. The room's `manual_fan` section describes the fan hold separately.

Delivery observations publish without waiting for a refresh to complete: at the end
of the event-loop turn they happen in, once per turn, on the plan sensor and on that
room's thermostat and Window override switch. Other rooms' surfaces are not rewritten
for them.
Delivery progress, fan state, and reason changes can produce `state_changed` events
even when a thermostat's visible mode/temperature is unchanged. A head attribute-only
update the thermostat does not display adds none.
When recorded, these entities can add history/storage and trigger bare state
automations more often. The Recorder doesn't keep the plan sensor's `zones` or
`seconds_since_mode_change`: it stores a state's attributes whole or not at all, and
not over 16,384 bytes, which the rows of eight rooms can pass (17,177 bytes in a test
with eight simulated cloud heads all unavailable). The rest of the plan is recorded,
393 bytes in that test. Rows and hourly growth on a live database have not been
measured. See [Migration](MIGRATION.md#added-diagnostics-and-state-events) for the
tradeoff and [Diagnose a room that is waiting](TROUBLESHOOTING.md#diagnose-a-room-that-is-waiting) for use.

## Integration start points

Each room's start points, read-only, in the system temperature unit. Both surfaces read
the same computed plan.

| Entity surface | Fields | Meaning |
| --- | --- | --- |
| Room `climate.*_thermostat` and `sensor.*_plan` → `zones[]` | `heat_start`, `cool_start` | The room's head starts heating below `heat_start`, or cooling above `cool_start`, while the outdoor unit is in that mode. `null` for a disabled room. |
| Same room surfaces | `heat_demand_below`, `cool_demand_above` | Below or above these, the room asks the outdoor unit to switch to heating or cooling. `null` for a disabled room. |
| Same room surfaces | `start_points_mode`, `start_points_lockouts` | `comfort` or `eco` (eco uses Away low limit and Away high limit), and the heat or cool lockouts that move a side out to Heat anyway below or Cool anyway above. `null` and empty for a disabled room. |
| Same room surfaces | `drift_source`, `drift_heat_from`, `drift_cool_from` | `room` (either side comes from the room) or `global`, and per side `room_cooler_by` or `room_warmer_by` (the room's own side), `room` (the room's drift number), `cooler_by` or `warmer_by` (the global side), or `allowed_drift`. While Away is on and Away drift is set, both sides read `eco_drift` in every room and `drift_source` is `global`: Away drift replaces the room's own drift and the comfort drift settings until Away ends. |
| Room `number.*_drift` | `drift_heat`, `drift_cool` | The drift in use below and above target, the same as the plan row's. Read-only; the number's value and its `override` flag are unchanged. |

These are extra attributes only. A single-target room's thermostat has no
`target_temp_low` or `target_temp_high` and keeps its single target.

## Integration mode-change wait

| Entity surface | Fields | Meaning |
| --- | --- | --- |
| Every room `climate.*_thermostat` | `mode_change_hold_remaining`, `mode_change_hold_until` | Whole seconds before the shared mode may change between cool and heat (`0` when it may now), and when that wait ends in UTC (`null` when none). The seconds are as of the thermostat's last state update, not a live countdown; the end time is exact, and both clear on time when the wait ends. The same on every room; not recorded. See [Mode-change wait](FEATURES.md#everyday-control). |
| `sensor.*_plan` | `seconds_since_mode_change`, `mode_change_allowed` | Seconds since the last real change (`null` when none is on record, as on a fresh install), and whether a change is allowed. The seconds are not recorded; `mode_change_allowed` is. |

## Integration dual setpoint (opt-in per room)

Only a room switched on in Configure → Rooms → (room) → **Dual setpoint** has these.
Every other room keeps exactly the entities and attributes above.

| Entity surface | Fields | Meaning |
| --- | --- | --- |
| Room `number.*_heat_to` (unique ID ends `_target_low`) | value | Heat to: heat runs start below it by the heat drift and end at it. Same limits and step as the target number. Restores across a restart. Added and removed without a reload when only the option changes; removed from the entity registry when the room is switched back to one target. |
| Room `number.*_cool_to` (unique ID ends `_target_high`) | value | Cool to: cool runs start above it by the cool drift and end at it. At least 2 °F (1 °C) above heat to. |
| Room `number.*_target` | value | The middle of the range (can be a half step). Writing it moves the whole range, keeping its width. |
| Room `climate.*_thermostat` | `target_temp_low`, `target_temp_high`, `supported_features` | Heat to and cool to, with the range feature in place of the single target (no `temperature`). Modes stay `off` and `heat_cool`. A save that only turns the option on or off switches the same entity in place: it stays available, and `supported_features` changes in one state write (for example 393 to 394, and back), which HomeKit's bridge rebuilds its accessory on. |
| `sensor.*_plan` → `zones[]` | `target_low`, `target_high` | Heat to and cool to; `target` is their midpoint. A single-target row has neither key. |
| Same room surfaces | `heat_start`, `cool_start`, `heat_demand_below`, `cool_demand_above` | Worked out from heat to (heat side) and cool to (cool side). |

## Integration lost-head vote

Every room's row in the plan, whatever its settings. A head is out of sight while it
reads `unavailable` or is missing from Home Assistant. Any other state, `unknown`
included, is in sight, and a head that only reports nothing new stays in sight.

| Entity surface | Fields | Meaning |
| --- | --- | --- |
| `sensor.*_plan` → `zones[]` | `vote_status` | `live`: the head is in sight. `stale`: out of sight, and the heat or cool it last showed still counts (a room run from its own remote), as does an enabled room's demand and run. `expired`: out of sight for **Keep a lost head's vote for** (30 minutes by default) or more, so neither counts any more. The one exception is an enabled room whose Safety priority sensor is `on`: its demand and run keep counting. A room run from its own remote lets go even with its sensor `on`, and a freeze floor or overheat ceiling is never dropped by this. `unknown`: not seen since MXZ started (or reloaded), so there is no last vote to keep; an enabled room's demand counts for the same time limit from that start, then the row reads `expired`. |
| Same row | `lost_since` | When MXZ lost sight of the head (for an `unknown` head, when MXZ started), as an ISO time. `null` while the head is in sight. Display only: the time limit runs on a clock a wall-clock change can't move. |

An enabled room's `demand` and `engage` keep showing its own call; `vote_status` says
whether that still counts. A room run from its own remote shows the vote that counts in
`hands_off_vote`: its last heat or cool while `stale`, and `null` once `expired`. These
two fields are not on the room thermostat. Nothing about them is saved: after a restart
or reload every head starts `unknown` until it is seen.

## Integration comfort priority

Every room's row in the plan, whatever its settings. With no Comfort priority entity
set, every row reads `null`, `0` and `not_set`, and the flag is always false. See
[Comfort priority](FEATURES.md#comfort-priority).

| Entity surface | Fields | Meaning |
| --- | --- | --- |
| `sensor.*_plan` → `zones[]` | `comfort_priority_entity` | The room's Comfort priority entity, or `null`. |
| Same row | `comfort_priority` | The comfort priority this update read from it: 1 for `on`, a number's own value, 0 for none. Never below 0. Ignored while the room's Safety priority sensor is `on`. |
| Same row | `comfort_priority_status` | Why the value is what it is: `not_set`, `on`, `off`, `stale` (an `on` older than **Comfort priority stale limit**), `number`, `unavailable`, `unknown`, `missing` or `not_a_number`. |
| `sensor.*_plan` | `mode_by_comfort_priority` | True only when comfort priority changed the shared mode this update: with every room's comfort priority at 0 it would have been the other mode. Right after a flip it causes, while the mode-switch wait holds the new mode, it reads false: the wait would keep that mode either way. |

Nothing about these is saved. They are not on the room thermostat.

## Integration vote by action (opt-in per room)

Only a room run from its own remote with **While its own remote runs it, its vote
counts** set to **Only while it is heating or cooling** has these. Every other row keeps
exactly the keys above.

| Entity surface | Fields | Meaning |
| --- | --- | --- |
| `sensor.*_plan` → `zones[]` | `vote_basis` | What the room's `hands_off_vote` follows now: `action` (counted only while the head's own `hvac_action` is `heating` in `heat` or `cooling` in `cool`, and for 10 minutes after it stops), or `mode` when the head has reported no `hvac_action` of its own since MXZ started. |
| Same row | `vote_hold_until` | While a head that stopped running still has its vote counted, when that ends, as an ISO time. `null` otherwise, and while the head is out of sight (its vote is then kept as in the lost-head vote above). Display only; nothing about it is saved. |

## Allow Dry mode (opt-in per room)

Only a room with **Allow Dry mode** on has these. Every other row keeps exactly the keys
above. See [Allow Dry mode](FEATURES.md#allow-dry-mode).

| Entity surface | Fields | Meaning |
| --- | --- | --- |
| `sensor.*_plan` → `zones[]` | `allow_dry` | `true`. |
| Same row | `dry` | `held` while the room is enabled and MXZ leaves its head in Dry (the room's `demand` reads `neutral` and its `engage` `satisfied`), `parked` while another room's heat has MXZ turn the head to its idle setting, otherwise `null`. |
| Same row | `dry_vote` | `cool` while the Dry head's vote counts, `null` otherwise (not in Dry, or Cool lockout on). |
| `climate.*_thermostat` | `hvac_action` | The head's own action (`drying`) while its room's `dry` is `held`. |
| Same entity | `hvac_modes` | `off`, `heat_cool`, and `dry` while the head lists `dry` (3.16.0). A room without the option lists `off` and `heat_cool` only. |
| Same entity | state (`hvac_mode`) | `dry` while its room's `dry` is `held` or `parked` (3.16.0); otherwise `heat_cool` or `off`, as for every room. |

## Door/window pause (opt-in per room)

Only a room with a door/window sensor and **Pause this room while it is open** on has
these. Every other room keeps exactly the entities and keys above, and an entry with no
such room has no `paused_rooms`. See [Door/window pause](FEATURES.md#doorwindow-pause).

| Entity surface | Fields | Meaning |
| --- | --- | --- |
| `switch.*_<room>_window_override` | state | On while the room runs with its window open: turned on here, or by a change on the paused head. Turns itself off when the window reads closed. |
| `binary_sensor.*_<room>_paused_open` (diagnostic) | state | On while the room is paused (`opening_state` `paused` or `closing`). |
| `climate.*_thermostat`, the binary sensor, and `sensor.*_plan` → `zones[]` | `opening_entity`, `opening_state`, `paused_reason`, `window_override`, `paused_since`, `resumes_at` | The sensor; `closed`, `opening`, `paused`, `closing` or `overridden`; `door/window open` or `window open, manual override`; the override; when the pause began; when the room resumes (while closing). |
| `climate.*_thermostat` | `hvac_action` | `off` while paused. The state (`hvac_mode`) stays the room's own. |
| `sensor.*_plan` | `paused_rooms` | The names of the paused rooms. |

## Required — replace these

| Placeholder in the package | What it is | Example of yours |
|---|---|---|
| `climate.head_primary` | Your **primary** indoor head (wins a mode standoff) | `climate.bedroom_minisplit` |
| `climate.head_secondary` | Your **secondary** indoor head | `climate.living_room_minisplit` |
| `sensor.room_primary_temperature` | Ambient temp sensor for the primary room | `sensor.bedroom_temperature` |
| `sensor.room_secondary_temperature` | Ambient temp sensor for the secondary room | `sensor.living_room_temperature` |

> Tip: `climate.head_primary` / `climate.head_secondary` appear in the actuator
> script **and** the band-recovery automation. A single editor-wide find/replace per
> ID gets them all. There are exactly two heads and two temp sensors to change.

## Optional

| Placeholder | What it is | If you don't want it |
|---|---|---|
| `notify.your_phone` | Notify service for drift/recovery alerts (one reference, in `mxz_band_recovery`) | Delete that `- action: notify.your_phone` step |

## Kept as-is (the package's own namespace — no need to edit)

These are internal helpers created by the package. You only touch them if you want
to rename the namespace (then also update the proxy's `helper_prefix` / `room_key`):

- `input_number.hvac_primary_target`, `input_number.hvac_secondary_target`
- `input_boolean.hvac_primary_enable`, `input_boolean.hvac_secondary_enable`
- `input_boolean.hvac_coordinator_enable` (kill-switch), `input_boolean.hvac_eco_idle`
- `input_select.hvac_shared_mode`
- `input_datetime.hvac_last_mode_change`
- `sensor.mxz_plan` (decision sensor), `script.mxz_coordinate` (actuator)
- event `mxz_recompute`

## Tunable constants (optional)

All have sane defaults and are commented inline in the package header and next to
where they appear:

| Constant | Default | Meaning |
|---|---|---|
| demand threshold `S` | `3.0 °F` | how far off-target before the **shared mode** may flip |
| engage deadband `D` | `1.0 °F` | how far off-target before a head **actively runs** (else it parks by the idle action) |
| mode hysteresis | `600 s` | minimum dwell before a heat↔cool flip |
| eco extremes | `cool > 78 / heat < 50 °F` | away/eco protection band |
| firmware clamp | `[59, 88] °F` | your heads' min/max setpoint (a low `< 59` made `climate.set_temperature` throw **HTTP 500** on the heads tested) |

If your heads' setpoint range differs, change the `59` / `88` and the `78/76` /
`61/59` eco bands in `script.mxz_coordinate` to match.
