# Statechart of the coordinator

This is the machine [`tla/MXZCoordinator.tla`](tla/MXZCoordinator.tla) checks, as a chart. It
was read from `custom_components/mxz_coordinator/`. It runs as six parallel regions: the
shared mode, each room's run, a room's door/window, a head's fan, an apply's commands, and the
coordinator's lifecycle, with changes made at a head beside them. [README.md](README.md) says what is and isn't modeled, and which rules are
checked on it. A transition the spec does not take says "Not in the spec" in its key, and the
README lists it.

Everything in a key's Code column is a function under `custom_components/mxz_coordinator/`,
named as it is defined (`Class.method` where the name alone is not one function), and found
by name wherever it lives. `tests/test_formal_contract.py` fails if a name here stops existing.

One compute and apply is one step of the machine. `MXZCoordinator._compute` decides and
commands no head (it does save the door/window store and send notices).
`MXZCoordinator._apply` queues each head's command, records the mode change before any of
them runs, then waits for them. Every region below advances inside that step, except where
the key says a report or a gesture moves it at once, and the
[apply's commands](#an-applys-commands), which are steps of their own in `ci-apply`.

## Shared mode and the hold

One outdoor unit runs one direction. A hold follows every real change of it.

```mermaid
stateDiagram-v2
    direction LR
    [*] --> CoolOpen : fresh install (no record)
    CoolOpen --> HeatHeld : M1 the arbiter answers heat
    HeatOpen --> CoolHeld : M1 the arbiter answers cool
    CoolHeld --> CoolOpen : M2 the hold passes
    HeatHeld --> HeatOpen : M2 the hold passes
    CoolOpen --> HeatHeld : M3 a person picks heat
    CoolHeld --> HeatHeld : M3 a person picks heat
    HeatOpen --> CoolHeld : M3 a person picks cool
    HeatHeld --> CoolHeld : M3 a person picks cool
    CoolHeld --> CoolHeld : M4 a call for heat waits
    HeatHeld --> HeatHeld : M4 a call for cool waits
    CoolOpen --> HeatOpen : M5 only votes moved it
    HeatOpen --> CoolOpen : M5 only votes moved it
    CoolOpen --> CoolOpen : M7 a call for heat waits for a cool run
    HeatOpen --> HeatOpen : M7 a call for cool waits for a heat run
    CoolOpen --> CoolHeld : M6 a room runs in a mode votes chose
    HeatOpen --> HeatHeld : M6 a room runs in a mode votes chose
```

| Id | What happens | Code |
| --- | --- | --- |
| M1 | With the gate open, the first calling room in rank order decides, unless a run is under way in the shared mode (M7). With nothing calling, Resting mode decides, once no room still runs in the shared mode. The new mode is stamped and stored before any head is sent it. | `_compute`, `decide`, `arbitrate`, `shared_mode`, `_apply`, `apply_plan`, `_write_back_mode`, `_stamp_mode_change`, `stamp_mode_change`, `_record_mode` |
| M2 | The gate reads `elapsed >= hysteresis` on the monotonic clock. A timer re-renders the entities at the hold's end and decides nothing; another wakes the plan for a flip the hold deferred. | `_mode_change_elapsed`, `_arm_hold_end_timer`, `_arm_hold_end`, `stamp_mode_change`, `hold_end_arm`, `hold_end_delay`, `arms`, `dwell_delay`, `held_back` |
| M3 | A person's pick is never gated. A changed direction stamps the hold at once. An apply already running recorded its direction before it sent any head, so the pick is the newer record. | `async_select_option`, `async_select_shared_mode` |
| M4 | With the gate shut, the mode stays, whatever is asked, at any rank. A head wanting the other mode parks at its idle action. | `shared_mode`, `head_action`, `head_command` |
| M5 | A change only hands-off votes made starts no hold. Not in this spec: `verification/modehold/MXZModeHold.tla` covers it. | `arbitrate`, `_write_back_mode`, `mode_write_back` |
| M6 | Once a coordinated room runs in a mode votes chose, the mode is MXZ's and the hold starts. Also in `MXZModeHold.tla`. | `_write_back_mode`, `mode_write_back` |
| M7 | A room whose run held the shared mode going into a decision and still holds it keeps the mode against an ordinary call the other way until it reaches its target. The call cuts in once it has waited Longest wait for a running room, when its room is at least Cut in this far from target from its own target, or when it is a heat-anyway or cool-anyway call. A freeze floor, an overheat ceiling, Safety priority and a person's pick never wait. The spec cuts in at any decision; `MXZModeHold.tla` times the wait. | `decide`, `runs_on`, `vouched_run`, `cut_in`, `arbitrate`, `finish_holds`, `track_wait`, `restored_wait` |

## Changes made at a head

In the spec for room 1's setpoint (`WithAdopt`; the enable is not:
[README](README.md#what-is-modeled-and-what-isnt)). A second writer of a room's target and
enable, kept apart from MXZ's writes to the head. On by default; with **Accept changes
made at the head** off the machine stays in `Watching`, and a change at a head is written over.

```mermaid
stateDiagram-v2
    direction LR
    [*] --> Watching
    Watching --> Holding : A1 a report moves the mode or setpoint, and MXZ's writes can't explain it
    Holding --> Holding : A2 another such report starts the hold over
    Holding --> Watching : A3 it goes back, a gate closes, or the room is changed in Home Assistant
    Holding --> Adopted : A4 it held for ADOPT_DELAY
    Adopted --> Watching : A5 the plan puts the head on its mode, with the new target
```

| Id | What happens | Code |
| --- | --- | --- |
| A1 | MXZ registers a write before sending it. Each report confirms fields or identifies a change on the head. | `_on_head_change`, `report_steps`, `head_moved`, `DeliveryQueue._async_issue`, `MXZCoordinator.issue_head_call`, `issue_or_extend_pending`, `classify_report` |
| A2 | While the hold runs, `_apply` writes nothing to that head, and a command of MXZ's still waiting for the head is disowned. | `_head_change_settling`, `holds_change`, `_apply`, `apply_plan`, `report_steps`, `_perform_head_report`, `head_report`, `DeliveryQueue.disown` |
| A3 | Eco, a standby hold, Coordinator off, a start, a pause, a floor run, a hands-off room's disablement or a stale cloud report: the change counts for nothing. A head report that ends the hold this way, the head put back by hand say, asks for a compute, because the apply skipped that head and A2 disowned its waiting command. | `_head_adoption`, `_adoption`, `head_change`, `adopt_head_change`, `target_written`, `enable_written`, `_perform_room_steps`, `head_dropped`, `report_steps`, `head_report`, `_on_head_change` |
| A4 | The room's own number and switch take the change, held to the room's bounds. What the head shows then replaces what it last showed in the memory. | `_on_heal_timer`, `_async_adopt_head_change`, `hold_end`, `adopt_end`, `_perform_adopt_step`, `off_heal_recheck`, `_head_change_seen`, `mark_pressed` |
| A5 | The next compute and apply. The head's heat or cool never reaches the shared mode. | `_apply` |

## A room's run

```mermaid
stateDiagram-v2
    direction LR
    [*] --> Satisfied
    Satisfied --> Engaged : R1 past Allowed drift
    Engaged --> Satisfied : R2 reaches its target
    Engaged --> Satisfied : R3 paused, or in Dry
    Satisfied --> Engaged : R4 a start finds the head running
    Engaged --> LeftAlone : R5 reaches its target, head still in the shared mode
    Satisfied --> LeftAlone : R6 a start finds the head on in the shared mode
    Engaged --> LeftAlone : R6 a target write finds the head on in the shared mode, idling
    LeftAlone --> Engaged : R7 past Allowed drift again
    LeftAlone --> Satisfied : R8 parked, or a person's fan_only kept
    Satisfied --> LeftAlone : R9 a person turns the parked head on in the shared mode (not in the spec)
```

`LeftAlone` exists only for a room with Leave the head on at target (beta) on, whose head the
per-head guard allows (a local ESPHome head with one setpoint that reports `hvac_action`, not
stopped).

| Id | What happens | Code |
| --- | --- | --- |
| R1 | A room starts a run past its drift. Its call for the shared mode comes only past the larger Mode switch threshold. | `engage_with_latch`, `room_call` |
| R2 | The run lasts to the target, not to the drift. While engaged in the shared mode it keeps Resting mode waiting (`running`). | `engage_with_latch`, `arbitrate` |
| R3 | A paused room has no call, no run and an empty latch. Its run starts afresh on resume. | `_compute` |
| R4 | A restart seeds the latch from the head's mode at the first compute. For a room with Leave the head on at target, from the head's own action: a head idling in the mode is no run. | `_compute`, `_seed_latch`, `head_run` |
| R5 | A room with Leave the head on at target whose own run in the shared mode ends at its target, its head still showing that mode, is left alone: the head stays in the mode at a run's setpoints, its fan back to auto, and the head's own thermostat idles it. The room has no call and no run. Not if the same compute turns the shared mode or the room calls the other way, nor when that mode's lockout ended the run short of the target. | `decide`, `left_alone`, `_head_apply` |
| R6 | A resumed start that finds such a room's head in the shared mode, the room satisfied, leaves it alone and sends it nothing new. So does a target write that finds its head on in the shared mode with no run by the head's own action, the room inside its drift of the new target: the head stays in the mode at the new setpoint. The write forgets the latch, so this holds during the room's run and also for a room parked and waiting for its next run (owner decision, Dec 1). A parked head shows the shared mode only if a person turned it on at the wall or the park has not been reported yet. A first live enable does not. | `decide`, `_seed_latch`, `left_alone` |
| R7 | The room drifts past its drift again: an ordinary run, and its end leaves it alone again. | `decide`, `left_alone` |
| R8 | A flip, a call or run the other way, a stale or invalid sensor, a pause, Dry, a floor, disable, eco, that mode's heat or cool lockout, Coordinator off, a fixed standby park, or the option off: the head parks by the idle action, with the full coil-dry run when it leaves cool by the idle park. A flip that takes it out of its mode starts the hold, even one only votes asked for, and the coast follow-up re-sends the park. Both hold in the first compute after a start for a head the start found on in the shared mode with no run. It is left alone again only after its next run ends, on a target write that finds its head on in the shared mode (R6), or when a person turns its head on in the shared mode (R9). A person's fan_only at the head takes it out too, but the plan keeps that fan_only as the person's pick, neither the shared mode nor the park, until the room next runs; that run's end leaves it alone again. | `may_leave`, `left_alone`, `keeps_fan_only`, `owes_coil_dry`, `mode_write_back`, `planned_act` |
| R9 | A person turns such a room's parked head on at the wall or its remote, in the mode the plan decided, while the room is satisfied with no run and could be left alone (enabled, a usable reading, not paused, in Dry, under a floor or in eco, that mode not locked out, the plan driving the heads), and the room is not left alone already (owner decision Q2). With Accept changes made at the head on, the turn-on is adopted as "left alone in that mode" once it has held for the adopt delay, with a setpoint pressed with it adopted as the target. The head stays on and is sent no mode, and the room's target only if the head shows another setpoint. The room is read as the head reports and again as the adopt delay ends, not from the last plan. Any other turn-on, and any turn-on during eco, a standby hold, startup quiet, a pause, a floor run, a disabled hands-off room or Coordinator off, is read as without the option. Not in the spec: its `PersonMode` takes this press and the next `Decide` parks the head again ([README.md](README.md)). | `turned_on`, `_turned_on`, `adopt_head_change`, `adopt_end`, `_adoption`, `_perform_adopt_step`, `decide`, `left_alone` |

## A door or window (a room with the pause on)

```mermaid
stateDiagram-v2
    direction LR
    [*] --> closed
    closed --> opening : W1 reads open
    opening --> closed : W2 reads closed, or no reading
    opening --> paused : W3 open for the open delay
    closed --> paused : W3 open for the open delay
    paused --> closing : W4 reads closed
    closing --> paused : W5 reads open, or no reading
    closing --> closed : W6 closed for the close delay
    paused --> overridden : W7 a change on the head, or the switch
    closing --> closing : W8 a change on the head ends at the next compute
    opening --> overridden : W9 the switch, with the window open
    closed --> overridden : W9 the switch, with the window open
    overridden --> closed : W10 reads closed
    overridden --> paused : W11 the switch off, with the window open
```

| Id | What happens | Code |
| --- | --- | --- |
| W1, W2, W3 | The delay counts from the reading, or from this coordinator's start if that is later. A start can lengthen a delay, never shorten it. No reading never starts a pause. | `OpeningPause.step`, `opening_state`, `opening_reading` |
| W3 | Entering the pause: the head goes straight to off, with no coil-dry run and no fan, setpoint or vane write. A speed picked on the off head is read and held. The state is stored right after the compute that decides it. | `OpeningPause._transition`, `_apply`, `_head_apply`, `FanHold.read`, `fan_read`, `OpeningPause._store_write` |
| W4, W5, W6 | A closed reading counts down the close delay. Opening again starts it over. No reading doesn't end a pause. | `opening_state`, `opening_due` |
| W7 | A real mode change on a paused head, to anything but off, not MXZ's own, takes the room over at once. So does the Window Override switch. The room is coordinated normally: MXZ doesn't turn the head back off. | `_on_head_change`, `OpeningPause.take_over`, `OpeningPause.async_set_override` |
| W8 | With the window already closed and the close delay running, a change on the head is recorded, and the closed reading ends it at the next compute: the room goes on closing and the head is sent off again. This is the documented "until the window closes", at its edge. | `_on_head_change`, `OpeningPause.step` |
| W9 | The switch with the window open is an override with no pause to end. With no reading, it leaves the room closed and waits: the next open reading is overridden. | `OpeningPause.async_set_override`, `opening_state` |
| W10 | A closed reading ends an override at once, so the next opening pauses again. | `OpeningPause.step` |
| W11 | Turning the switch off with the window open counts the window again: paused once it has been open for the open delay, opening until then. | `OpeningPause.async_set_override` |

## A head's fan

A hold ends only on a gesture: the Fan auto switch, or an observed `auto`.

```mermaid
stateDiagram-v2
    direction LR
    [*] --> Unseeded : no command memory
    Unseeded --> Driving : F1 reads auto, or its own speed
    Unseeded --> Held : F2 reads any other speed
    Driving --> Driving : F3 a write, or its echo
    Driving --> Held : F4 reads a speed outside the last two
    Driving --> Driving : F5 known exception, a pick of one of the last two
    Held --> Held : F6 moved to another speed
    Held --> Driving : F7 reads auto, or Fan auto on
    Driving --> Held : F8 Fan auto off
    Driving --> Pending : F9 a start, not held
    Held --> Pending : F9 a start, held
    Pending --> Held : F10 held, or a speed that can't be ours
    Pending --> Driving : F11 auto, or a speed read as ours
```

| Id | What happens | Code |
| --- | --- | --- |
| F1, F2 | With no memory, `auto` sets the baseline. A speed the ladder would stay on is adopted (a hold placed there is lost: documented), a fan_only idle on an established entry reads as ours (#25), and anything else seeds a hold. | `fan_step`, `cloud_fan_step`, `observe_fan`, `seed_matches_boost`, `seed_is_own_idle` |
| F3 | Boost waits for the pending speed before it sends a different one. A retry of the same speed preserves the previous token. | `FanHold.async_apply`, `fan_boost`, `fan_step`, `fan_for_delta`, `FanHold._wrote`, `fan_command`, `HeadWriteState.blocks_fan` |
| F4 | A local speed outside the command pair reads as a manual choice. MXZ makes no fan write while held. | `fan_step`, `cloud_fan_step`, `observe_fan`, `FanLatch.own`, `hold_at` |
| F5 | A report of the last or prior command lets boost keep driving. A pending thermostat pick waits for reports of earlier sends. | `fan_step`, `cloud_fan_step`, `observe_fan`, `FanLatch.own`, `fan_command`, `FanLatch.caught_up` |
| F6 | A hold's memory is the held speed, so any other speed moves it. | `hold_at` |
| F7, F8 | Fan auto on adopts the showing speed and hands it back. Fan auto off holds it. At `auto`, off does nothing. | `FanHold.async_set_auto`, `fan_auto`, `adopt` |
| F9 | The switch restores the hold, command pair and any outstanding request. MXZ restores the pending delivery from the room state store. The first read checks the speeds against the limits that applied when MXZ sent them. | `MXZZoneFanAutoSwitch.async_added_to_hass`, `FanHold.restore`, `restored`, `read_saved`, `write_state_restored`, `reconcile_startup` |
| F10, F11 | The first speed read settles it. Held stays held at that speed. Not held: a speed boost could never write holds; one in memory, or any speed of the head's ladder with no memory or in a fan_only idle, is ours; otherwise it conservatively holds. | `reconcile_restored_hold` |

## An apply's commands

One per head, in `ci-apply` (`WithSplit`). The mode is already recorded when the first runs.

```mermaid
stateDiagram-v2
    direction LR
    [*] --> Queued : D1 the apply wants an action for this head
    Queued --> Queued : D2 another plan, a gesture or a change at the head supersedes it
    Queued --> Done : D3 the head takes it, or refuses it
    Queued --> Done : D4 the coordinator retires, or Coordinator turns off
    Done --> [*]
```

| Id | What happens | Code |
| --- | --- | --- |
| D1 | One task per head, which waits for the head's lock. The apply records the mode, then waits until every head is done or a new input comes in. | `DeliveryQueue.queue`, `_write_back_mode`, `DeliveryQueue.async_wait` |
| D2 | A superseded command issues nothing more. A change at the head that will be adopted disowns it. | `DeliveryQueue.owned`, `DeliveryQueue.disown` |
| D3 | Whatever a head's handler raises is that room's: its row reads rejected and the next update tries again. Only a fault in MXZ's own steps fails the plan. | `DeliveryQueue._deliver`, `DeliveryQueue._async_issue`, `DeliveryQueue._async_call`, `DeliveryQueue._finish` |
| D4 | A retired coordinator's command sends nothing more; what it sent stays sent. | `DeliveryQueue.retire` |

## Lifecycle

```mermaid
stateDiagram-v2
    direction LR
    [*] --> Running : first setup
    Running --> Running : L1 reload
    Running --> Down : L2 stop, restore data written
    Running --> Down : L3 crash, restore data as last dumped
    Down --> Running : L4 start
```

| Id | What happens | Code |
| --- | --- | --- |
| L1, L2 | The Fan auto switch's state goes to restore data at a reload or a stop, and every 15 minutes by Home Assistant. | `extra_restore_state_data`, `FanHold.record`, `fan_record` |
| L3 | The mode record and the door/window store were written at every change, so they survive. The Fan auto truth is as last dumped. | `_record_mode`, `OpeningPause._store_write` |
| L4 | The record gives the mode, whether votes set it, and what is left of the hold; the store gives each room's door/window state and override; each room resumes from its head. | `async_load_mode_record`, `mode_record`, `mode_change_stamp`, `restore_shared_mode`, `resumed_mode`, `resumed_enable`, `async_load_openings`, `OpeningRecord.restored` |

## User flows, drawn from the model

The charts above trace the code by hand. The five flows below group states from
TLC by what a person can see and what MXZ is waiting for. The shared mode and
window charts use the original graphs at `ca78324`. The fan and setpoint charts
use the one-write model. Their counts include every distinct TLC state before
grouping. An arrow can represent several actions with the same visible result.

The files are in [`charts/`](charts): a config per chart, a view per flow (its labels), and
`Charts.tla`, which extends the spec with the cuts a config can't write and adds no step and
no rule. To draw one again, copy `Charts.tla`, `tla/MXZCoordinator.tla`, the chart's `.cfg`
and its view into one scratch folder outside the repository, and run `/statechart` on
`Charts.tla` with that config and view (`adopt-restart.cfg` uses `adopt.ts`).
`tests/test_formal_contract.py` checks that each config sets every constant, names only
rules and cuts that exist, and has its view. For the complete graph, run TLC with
`-continue -dump dot,actionlabels graph.dot` and check the invariant messages too.
The adopt chart deliberately includes a stricter rule than CI checks.

A chart draws no arrow for a step that stays inside one of its states: time passing that
changes nothing a person sees, say, or a restart that brings back everything.

### The shared mode changes, then holds

[`charts/mode.cfg`](charts/mode.cfg), view `mode.ts`. One room that calls for cool or for
heat, a hold of 1 tick, time 0 to 1, a person's pick, and restarts: 261 states. Rules that
hold: `NoFlipInDwell`, `NoExtraWait`, `HoldClockKept`, `RestartRestores`, `HeadsFollowMode`.

```mermaid
---
title: "The shared mode changes, then holds"
---
stateDiagram-v2
  state "Legend" as legend {
    lg0: cool
    lg1: heat
  }
  class lg0 blue
  class lg1 orange
  s0: Mode cool, the room wants heat
  s1: Mode cool, the room wants cool
  s2: Mode heat on hold, the room wants heat
  s3: Mode heat on hold, the room wants cool
  s4: Mode cool on hold, the room wants heat
  s5: Mode heat, the room wants heat
  s6: Mode cool on hold, the room wants cool
  s7: Mode heat, the room wants cool
  [*] --> s0
  [*] --> s1
  s0 --> s1: the room starts calling for cool
  s0 --> s2: MXZ changes the mode to heat and records it or a person picks heat
  s1 --> s0: the room starts calling for heat
  s1 --> s3: a person picks heat
  s2 --> s4: a person picks cool
  s2 --> s3: the room starts calling for cool
  s2 --> s5: time passes
  s3 --> s2: the room starts calling for heat
  s3 --> s6: a person picks cool
  s3 --> s7: time passes
  s4 --> s6: the room starts calling for cool
  s4 --> s2: a person picks heat
  s4 --> s0: time passes
  s5 --> s7: the room starts calling for cool
  s5 --> s4: a person picks cool
  s6 --> s3: a person picks heat
  s6 --> s4: the room starts calling for heat
  s6 --> s1: time passes
  s7 --> s5: the room starts calling for heat
  s7 --> s6: MXZ changes the mode to cool and records it or a person picks cool
  class s0 blue
  class s1 blue
  class s2 orange
  class s3 orange
  class s4 blue
  class s5 orange
  class s6 blue
  class s7 orange
```

What it shows: a call for the other mode waits out the hold, and MXZ changes the mode once
it has passed; a person's pick changes it at once and starts the hold too. The chart has no
"Home Assistant restarts" arrow: every restart lands in the state it left, hold included.
What it leaves out: a second room, Resting mode, hands-off votes and wall-clock steps (the
mode-hold model's), and each head's command as its own step (`ci-apply`, checked by
`tools/formal_area.py check apply`).

### A door or window pauses its room

[`charts/window.cfg`](charts/window.cfg), view `window.ts`. One room that always calls for
cool, delays of 1 tick, time 0 to 2, a person's change at the head to cool or off
(`CoolOrOff`; fan only or heat is the same takeover), no reload or restart: 481 states. Rules
that hold: `PauseStopsHead`, `OverrideHolds`, `HeadsFollowMode`.

```mermaid
---
title: "A door or window pauses its room"
---
stateDiagram-v2
  state "Legend" as legend {
    lg0: running
    lg1: paused
    lg2: overridden
  }
  class lg0 blue
  class lg1 purple
  class lg2 orange
  s0: Window closed, room runs
  s1: Window open, room runs until the open delay passes
  s2: Overridden: room runs with the window open
  s3: Paused: head off
  s4: Paused: head off, taken over
  s5: Window closed, head off until the close delay passes
  s6: Window closed, head off until the close delay passes, taken over
  [*] --> s0
  s0 --> s1: MXZ's update sees the window open
  s0 --> s3: the open delay has passed: MXZ turns the head off
  s0 --> s2: MXZ's update hands the room over to the person
  s1 --> s0: MXZ's update sees it closed before the open delay
  s1 --> s3: the open delay has passed: MXZ turns the head off
  s1 --> s2: MXZ's update hands the room over to the person
  s3 --> s4: a person takes the room over
  s2 --> s1: Window Override is off: MXZ's update counts the window again
  s2 --> s0: the window reads closed: the override ends
  s4 --> s2: MXZ's update hands the room over to the person
  s4 --> s3: a person turns Window Override off
  s3 --> s5: MXZ's update sees the window closed
  s2 --> s3: Window Override is off: MXZ's update counts the window again
  s4 --> s5: MXZ's update sees the window closed
  s5 --> s6: a person takes the room over
  s3 --> s0: the close delay has passed: the room runs again
  s6 --> s5: MXZ's update ends the takeover: the window reads closed or a person turns Window Override off
  s4 --> s0: the close delay has passed: the room runs again
  s5 --> s0: the close delay has passed: the room runs again
  s5 --> s3: MXZ's update sees it open again
  s6 --> s0: the close delay has passed: the room runs again
  s6 --> s2: MXZ's update hands the room over to the person
  class s0 blue
  class s1 blue
  class s2 orange
  class s3 purple
  class s4 purple
  class s5 purple
  class s6 purple
```

What it shows: every transition W1 to W11 of the hand-drawn chart. A takeover on a paused
head shows as "taken over" until MXZ's next update hands the room to the person; on the
close delay, the closed reading ends it at that update instead (W8). Two arrows the hand
chart doesn't draw, both from a paused room straight back to "Window closed, room runs":
when the window has read closed for the whole close delay before MXZ's next update, that one
update goes from paused to running, with no update in between to show the close delay. What
it leaves out: starts, which put it past the chart budget (`ci-window` checks them), a second
room, the fan (`ci-window-fan`), notices, vanes and standby.

### A person's fan pick and Fan auto

[`charts/fan.cfg`](charts/fan.cfg) uses `fan.ts`. The room always reads hot, so MXZ
commands medium. A person can pick medium, high or auto and turn Fan auto on or off.
TLC visited 308 states. `ManualFanKept`, `ManualFanShown`, `NoFalseHold`,
`NoFalseHoldTwoBehind` and `AtMostOneFanInFlight` held.

```mermaid
stateDiagram-v2
  s0: No fan command yet
  s1: Fan auto on, head shows auto, awaiting medium
  s2: Fan auto on, head shows auto
  s3: Fan auto on, head shows medium
  s4: Fan auto on, head shows high
  s5: Fan auto off, head shows medium
  s6: Fan auto off, head shows high
  s7: Fan auto off, head shows auto
  s8: Fan auto on, head shows high, awaiting medium
  s9: Fan auto off, head shows high, awaiting medium
  [*] --> s0
  s0 --> s1: MXZ sends medium
  s0 --> s2: Fan auto on
  s1 --> s3: a person picks medium or the command lands
  s1 --> s4: a person picks high
  s0 --> s3: MXZ recognizes the speed or Fan auto on
  s0 --> s5: Fan auto off
  s0 --> s6: MXZ holds the pick or Fan auto off
  s0 --> s4: Fan auto on
  s2 --> s1: MXZ sends medium
  s2 --> s3: a person picks medium
  s2 --> s4: a person picks high
  s3 --> s4: a person picks high
  s3 --> s2: a person picks auto
  s3 --> s5: Fan auto off or MXZ holds the pick
  s4 --> s6: MXZ holds the pick or Fan auto off
  s4 --> s3: a person picks medium
  s4 --> s2: a person picks auto
  s5 --> s6: a person picks high
  s5 --> s7: a person picks auto
  s5 --> s3: Fan auto on
  s6 --> s5: a person picks medium
  s6 --> s7: a person picks auto
  s6 --> s4: Fan auto on
  s4 --> s8: MXZ sends medium
  s7 --> s1: MXZ sends medium
  s7 --> s5: a person picks medium
  s7 --> s6: a person picks high
  s7 --> s2: Fan auto on
  s8 --> s3: a person picks medium or the command lands
  s8 --> s2: a person picks auto
  s8 --> s9: Fan auto off or MXZ holds the pick
  s9 --> s5: a person picks medium or the command lands
  s9 --> s7: a person picks auto
  s9 --> s8: Fan auto on
```

MXZ can hold a pick before a command it already sent arrives. Turning Fan auto off
does not recall that command. In `ci-fan-lag` the temperature can also change
while the head waits. A decision that calls for a different speed defers it
(`NeverDefersFanMidFlight`). A restart keeps the pending speed.

### A change made at the head becomes the room's target

[`charts/adopt.cfg`](charts/adopt.cfg) uses `adopt.ts` and two setpoints.
TLC visited 172 states with no reload or restart. `AtMostOneWriteInFlight`,
`OwnWriteNeverAdopted`, `HoldBlocksWrite`, `StartWriteNeverAdopted` and
`QueuedWriteKept` held. Awaiting confirmation describes MXZ's pending field.
A press matching that field looks like confirmation, so the display can still
change later when the packet arrives.

```mermaid
stateDiagram-v2
  s0: Head shows the target
  s1: Waiting to adopt a change
  s2: Head shows another value
  s3: Head shows another value, awaiting confirmation
  s4: Head shows the target, awaiting confirmation
  [*] --> s0
  s0 --> s1: a person changes the setpoint or the write lands
  s0 --> s2: target edit or a person changes the setpoint or the write lands
  s1 --> s0: a person changes the setpoint or target edit or the room takes the new target or the write lands
  s2 --> s0: a person changes the setpoint or target edit or the write lands
  s2 --> s3: MXZ sends the target
  s3 --> s0: a press matches the write or the write lands
  s3 --> s4: target edit
  s4 --> s2: a press matches the write or the write lands
  s4 --> s3: target edit
```

The chart also checks `QueuedWriteNeverAdopted`. TLC found this counterexample
to that stricter rule (SM-10).

1. The head shows 1. A person sets the target to 2 and MXZ sends 2.
2. The person presses 2 at the head. MXZ counts that report as confirmation.
3. The person presses 1 and the room adopts 1 after the hold.
4. The original 2 arrives. It looks like a new press, so the room takes 2 again.

The same reports can come from a person moving the setpoint back and forth.
`QueuedWriteKept` allows the matching press. Adopting a different value while
a write is pending must preserve that write.

### A pre-restart write after startup quiet

[`charts/adopt-restart.cfg`](charts/adopt-restart.cfg) adds process starts and
startup quiet to the same two-value view. TLC visited 874 states and all five
CI rules above held. A restart cancels a hold and preserves an unconfirmed write.

```mermaid
stateDiagram-v2
  s0: Head shows the target
  s1: Waiting to adopt a change
  s2: Head shows the target, starting up
  s3: Head shows another value
  s4: Head shows another value, starting up
  s5: Head shows another value, awaiting confirmation
  s6: Head shows another value, awaiting confirmation, starting up
  s7: Head shows the target, awaiting confirmation
  s8: Head shows the target, awaiting confirmation, starting up
  [*] --> s0
  s0 --> s1: a person changes the setpoint or the write lands
  s0 --> s2: Home Assistant restarts
  s0 --> s3: target edit or a person changes the setpoint or the write lands
  s1 --> s0: a person changes the setpoint or target edit or the room takes the new target or the write lands
  s1 --> s4: Home Assistant restarts
  s2 --> s4: a person changes the setpoint or target edit or the write lands
  s2 --> s0: startup quiet ends
  s3 --> s0: a person changes the setpoint or target edit or the write lands
  s3 --> s5: MXZ sends the target
  s3 --> s4: Home Assistant restarts
  s4 --> s2: a person changes the setpoint or target edit or the write lands
  s4 --> s6: MXZ sends the target
  s4 --> s3: startup quiet ends
  s5 --> s0: a press matches the write or the write lands
  s5 --> s6: Home Assistant restarts
  s5 --> s7: target edit
  s6 --> s2: a press matches the write or the write lands
  s6 --> s8: target edit
  s6 --> s5: startup quiet ends
  s7 --> s3: a press matches the write or the write lands
  s7 --> s8: Home Assistant restarts
  s7 --> s5: target edit
  s8 --> s4: a press matches the write or the write lands
  s8 --> s6: target edit
  s8 --> s7: startup quiet ends
```

For example, MXZ sends 2 and restarts. A person edits the target back to 1.
Startup quiet ends while the head still shows 1. When 2 arrives, MXZ recognizes
the pending write and leaves the target at 1. This assumes the report arrives
before the local deadline. `ci-adopt-giveup` also checks expiry and a write
landing during downtime. If the head last showed 1 and went blank before
MXZ sent 1, seeing 1 at startup still leaves the write pending.
