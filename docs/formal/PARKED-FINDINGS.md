# Findings from the formal checks

## Current checks for one ordinary local write

The formal model now follows `HeadWriteState`. The [rules and bounds](README.md)
apply to ordinary fan and setpoint writes in separate runs. The earlier investigations
below document the code, tests, mutant IDs and state counts at the time of each
finding. Some involved several outstanding writes and cannot occur in these runs.

- **F1.** MXZ waits before sending a different fan speed. `AtMostOneFanInFlight`
  catches a missing gate (F10) or a restart that loses the wait (F9). Allowing
  different speeds through (F7) reproduces the false hold. F5 checks recognition
  of the prior speed. `NeverDefersFanMidFlight` exercises a decision that waits.
- **SM-1.** The store preserves the pending setpoint across a start. An echo can
  arrive after startup quiet and still count as MXZ's. After the 60-second local
  deadline the same report can count as a person's change. The integration test
  `test_a_pre_restart_write_shown_late_is_not_adopted` checks both outcomes.
- **SM-10.** `AtMostOneWriteInFlight` catches a second send (A24). A5 checks
  that adoption preserves a pending write. A matching remote press can still
  look like the echo. The [adopt chart](STATECHART.md#a-change-made-at-the-head-becomes-the-rooms-target)
  includes the counterexample to the stricter rule.
- **SM-11.** A lost write can still match a press before expiry
  (`NeverPressesUnqueued`), but there is no earlier pending write for the
  report to pass. Confirmed and pending values occupy separate fields.
  `NeverWritesConfirmedWhileBlank` reaches a write of the confirmed value on
  a blank display. A13 keeps that pending value past expiry and violates
  `LookForgetsEveryDueValue`. A23 misses a landing during downtime.

### Retired cases

| Earlier check | Reason for retirement |
| --- | --- |
| `NeverTwoBehindEcho`, F6 and F8 | A second ordinary fan write cannot overtake the first. The model keeps two tokens and has no older-speed collection. |
| A4 | A second apply while waiting cannot queue a duplicate setpoint. |
| `CopiedFirstIsUnshown`, `NeverKeepsAShownValueApart` and A22 | The model no longer encodes confirmation as a position in a sequence of copies. |
| `QueuedWriteKeptOnAPressOfAnUnqueuedWrite`, A15 and A16 | SM-11 path (ii) required two writes in the same history at once. |

## Changes made at a head that adopted MXZ's own write

This section records the earlier queue model. With Accept changes made at the head
on, MXZ could mistake its own report for a person's change. TLC and tests with
invented heads reproduced these cases.
[STATE-MACHINES.md](../STATE-MACHINES.md#4-invalid-states-and-transitions-the-code-can-reach) has
the evidence.

- **SM-1, `StartWriteNeverAdopted` in `ci-adopt-restart` (fixed).** MXZ's memory of its own head
  writes was in `hass.data`, so a reload kept it and a process start didn't. A write from before
  the start that a lagging head showed more than 40 seconds after Home Assistant started (after
  startup quiet) read as a press and moved the room's target. The memory is now a section of the
  room state store, so every start keeps it, and the rule holds in `ci-adopt-restart`.
  `test_a_pre_restart_write_shown_late_is_not_adopted` (41 seconds and an hour after the start)
  fails on the code before the fix. Whether a real head can report that late is still not known.
- **SM-10 (fixed for a rewrite; the rest an accepted known cost).** A write a lagging head
  hasn't shown yet could drop out of the memory and be adopted over a person's later press when
  it landed. Path (a), a rewrite kept once, is fixed: each copy is counted, and `QueuedWriteKept`
  held in both adopt configs. A4 and A5 broke that version of the rule.
  Paths (b) and (c) are an accepted known cost (the owner's decision, Nov 17, 2026), like the
  fan's F1 costs. Each needs a person to press, at the remote, exactly the value MXZ has queued at
  a head that shows writes late: the press reads as MXZ's write landing, so the memory catches up
  past older writes or uses the write's copy, and `HeadWriteMemory.seen` then replaces it. When
  that write lands after the person's next press, it is adopted over it. The reports are the
  same as in `test_up_and_back_are_both_adopted` (b) and
  `test_a_press_of_a_write_the_head_has_passed_is_adopted` (c), which require the press to be
  adopted, so no rule that reads only reports can give both answers.
  `test_known_cost_a_press_of_the_queued_value_at_a_lagging_head_reads_as_mxzs` and
  `test_known_cost_a_press_of_an_older_queued_value_reads_as_mxzs` pin them.
  The strict rule, `QueuedWriteNeverAdopted`, remains in the adopt chart.
  CI checks `QueuedWriteKept`.
  A write of the value the head already shows adds no copy when that value is the last one
  the memory remembers and no value before it counts a copy, since no report can count it off.
  One still queued that lands after a person's press of another value is adopted, as before this
  change, and is part of the same known cost:
  `test_known_cost_a_write_of_the_shown_value_landing_after_a_press_is_adopted` pins it. The
  model writes only values the head doesn't show, so this part is in the tests only.
  That write, landing late, can also match a later queued write of its value, so the memory
  passes the writes queued between them and one is adopted when it lands. This is an accepted
  known cost too (the owner's decision, Nov 17, 2026), part of path (c):
  `test_known_cost_a_late_write_of_the_shown_value_passes_the_writes_queued_after_it` pins it on
  `HeadWriteMemory` alone, and the queue oracle
  `test_no_write_still_queued_is_forgotten_but_by_a_press_of_its_value` always runs the
  example. Whether MXZ's real write pattern produces the shown value, another value and the
  shown value again, all queued, is unknown; a dual-setpoint head where one edge changes is a
  candidate.
  Under random seeds the queue oracle found two more shapes, which fail on the base too. Under
  the overnight release mandate (Nov 17, 2026), shape B is fixed and shape A and the F1 rewrite
  cost are accepted as known costs (STATE-MACHINES.md SM-10 and section 7). Shape B: the head
  shows 1 and MXZ writes 0, 1, 1; `wrote` counted no copy for the last 1 and a person's press
  forgot it while it was still queued. `wrote` now counts no copy only when the shown value is
  the last one remembered and no value before it counts a copy
  (`test_a_rewrite_of_the_shown_value_behind_another_write_is_kept`, code mutant C56; the
  area's code mutants are C44 to C57). Fix round 5 first fixed it by counting no copy only when
  the shown value was all that was remembered. After a restart that kept the head's older shown
  value, that counted a copy for a rewrite of MXZ's last write, which the head had shown while
  MXZ was down, and a person's later "on" at the head read as MXZ's (review 6 of smfix1111;
  `test_after_a_restart_a_rewrite_of_the_shown_mode_takes_no_later_press` and
  `test_a_rewrite_of_the_shown_last_write_after_a_restart_adds_no_copy`, code mutant C57). Shape A: the late write of the shown
  value is taken as a later queued write of its value and uses up its copy, so a person's next
  press forgets that write while it is still queued
  (`test_known_cost_a_late_write_of_the_shown_value_uses_up_the_later_writes_copy`). From such
  a landing until its queue is empty the queue oracle checks no write. The F1 rewrite cost: a
  rewrite of the shown value counts a copy when a value remembered before it still counts one,
  that is, another write of MXZ's still to come before it. When the head showed that value from
  the write before, no report counts the copy off, so a person's later press of that value
  reads as MXZ's once
  (`test_known_cost_a_rewrite_of_the_shown_value_behind_another_write_takes_a_press_back_once`).
  After a restart, the copy before it can also be a write the head took while MXZ was down,
  since nothing reconciles the restored memory with what the head shows
  (`test_known_cost_after_a_restart_a_rewrite_behind_a_write_shown_while_mxz_was_down_counts_a_copy`).
  Shape A and the F1 rewrite cost are shown on `HeadWriteMemory` alone. Whether MXZ's real
  write pattern reaches them is unknown; a dual-setpoint head where one edge changes is a
  candidate. In one attempt on invented heads, MXZ sent nothing more to a head while its off
  was still queued there, so it made no rewrite behind it.
  Two copies of "cool" queued across a restart, the second shown after the start with nothing
  new to show, take a person's "on" back once, as any value MXZ wrote twice does. This
  predates fix round 6 and does not depend on the rule above
  (`test_known_cost_two_copies_of_the_mode_across_a_restart_take_a_press_back_once`).
  A call the head refuses takes back the copy it counted
  (`test_a_refused_write_leaves_no_copy_to_take_a_later_press`, code mutant C55).
  Whether a real CN105 or cloud head queues commands that way is unknown. A hardware check on
  Mitsubishi heads is needed before a stable release.

Both were replayed again on the real code at `ca78324`, on invented heads, each with a control
that passes (SM-1 before its fix): SM-10 on the path the `/statechart` chart draws, where the target ends at 72 over
the person's 70, and SM-1 on its probe in [STATE-MACHINES.md](../STATE-MACHINES.md#sm-1-a-late-report-of-mxzs-own-pre-restart-write-is-adopted-as-a-persons-press) (target 72 then 74 at a
lagging head, a restart, the reports after startup quiet), where it ends at 72 where the person
left 74.
In the model's original shortest path, a person edited the target between a
start and the first write. The [restart chart](STATECHART.md#a-pre-restart-write-after-startup-quiet)
now tracks the pending write across that edit.

## SM-11: a write MXZ took back, or a press of a value it no longer has queued

On Nov 29, 2026 the earlier `ci-adopt-giveup` model added refusals and writes
the parked setpoint guard gave up (Discussion #166, Ask 2). In both failures
MXZ forgot a queued write and adopted it when it landed. Reviews 8 and 9
replayed both paths on invented heads. The account below uses the names and
rules from those revisions.

- **Path (i), fixed in fix round 8.** MXZ took back the copy of a write the head may still show,
  for a parked write the guard gave up before it could no longer land (the head woke, left off or
  was run first). If the write landed anyway, it used up the copy of a later write of the same
  value; a person's adopted press of another value then dropped that later write from the memory,
  and it was adopted when it landed. On an ESPHome head MXZ now takes back no copy of a write that
  went out before ECHO_TIMEOUT after it last sent that value, and then takes back every copy left
  and forgets the value unless the head shows it (`ParkedSetpointGuard.lapsed`,
  `head_writes.writes_expired`, on a wakeup of the guard's own). Mutant A12 (a given-up parked
  write's copy handed back at once, as in fix round 7) breaks `QueuedWriteKept`.
  `test_a_parked_write_still_queued_when_mxz_runs_the_head_at_its_value_is_not_adopted_later`
  (review 8's replay) and
  `test_a_parked_write_given_up_at_a_dropout_keeps_its_copy_until_it_can_no_longer_land` fail on
  the code before the fix. Fix round 8 also kept a refused call's copy for its echo wait, on the
  view that a refused call can still have gone through. That broke main's rule that a refused
  write leaves no copy in the store (review 9 finding 1), and an ESPHome head cannot do it (path
  (ii) below), so fix round 9 takes it out. Mutant A17 lets a refused call land, as another
  integration might; `OwnWriteNeverAdopted` breaks, which is why the rule below is ESPHome's only.
- **Path (ii), `QueuedWriteKeptOnAPressOfAnUnqueuedWrite`, fixed in fix round 9.** A press of a
  value the memory held as a write still to come, which the head no longer had queued, read as
  that write landing and passed MXZ's earlier writes still queued; one was adopted when it
  landed. Reports alone cannot tell the press from the write landing (SM-10 (b)). Fix round 9
  uses two more things MXZ knows:
  - *Whether the call raised.* Home Assistant's ESPHome integration raises on a call only before
    it writes the command to the device: the connection is not up, or the call fails validation
    (`homeassistant/components/esphome/climate.py` and `entity.py` in Home Assistant 2026.11.2;
    `aioesphomeapi` 46.25.0 `APIConnection.send_messages`; CPython's asyncio transport raises
    from `writelines` only before it writes). So a refused call never went out, and MXZ's write
    memory keeps nothing of its setpoint (`HeadWriteMemory.withdrawn`, `HeadDrivers.unsent`): a
    press of the value is a person's at once and passes nothing. `RefusedLeavesNoCopy` (main's store
    rule) and `RefusedPressIsAPerson` hold in `ci-adopt-giveup`; mutant A14 (the refused copy
    kept, as in fix round 8) and A11 (the refused value kept with no copy, as on main) break
    them.
  - *Whether the earlier write can still land.* For a write that went out with no error and was
    lost (the head ignored it, or the call was cancelled before it was sent), the press and the
    write landing are the same reports, so the press reads as MXZ's write, as SM-10 (b) has it.
    What changes is that the press no longer passes an earlier write that still counts a copy and
    whose echo wait has not ended: the reported value goes first, its copy uncounted, and the
    writes from that one on stay in their order until they show or their wait ends
    (`HeadWriteMemory.caught_up` with `ParkedSetpointGuard.landing`). Whichever happened, the
    earlier write is MXZ's own when it lands, and after the waits the memory holds only what the
    head shows. The earlier `ci-adopt-giveup` checked this with
    `QueuedWriteKeptOnAPressOfAnUnqueuedWrite`. A15 allowed the report to pass a
    live write and broke that rule. A16 treated the report as a person's press and
    broke `OwnWriteNeverAdopted` (MXZ's lost-looking write lands, the target has moved,
    and the write is adopted), so a report-only rule cannot give the person that press without
    adopting MXZ's own write in the twin case. Inside that write's echo wait a press of exactly
    its value is read as the write, which is SM-10 (b) as the owner accepted it on Nov 17, 2026:
    to MXZ a write that returned with no error is on its way. After the wait it is a person's
    (`GivenUpPressIsAPerson`).

  `test_a_press_of_a_refused_value_is_a_persons_and_passes_no_write_still_queued` (formerly the
  known-cost pin `test_known_cost_a_press_of_a_refused_value_within_its_echo_wait_reads_as_mxzs`)
  and `test_a_press_of_a_lost_value_within_its_echo_wait_passes_no_write_still_queued` fail on
  the code before the fix; `test_a_press_of_another_value_after_a_refusal_keeps_the_write_still_queued`
  is their control. Main's rule is kept for a setpoint refused by a head that is not on ESPHome,
  since another integration may have sent the call before it raised, and for a refused mode or
  Heat to / Cool to pair on any head, which is outside the parked setpoint (the head-change
  parity recordings, `refused`, pin it): the copy is taken back and the value stays MXZ's.

- **Review 10 of that lane, fixed in fix round 10.** Three gaps in the round-9 fix, each replayed
  through the integration on invented heads (no hardware check):
  - *A refused retry restarted the echo wait of an earlier lost write of its value.* The guard
    timed the value from the refused call, which never went out, so a lost write stayed MXZ's
    a minute past the last refusal and swallowed a person's press. A refused call now leaves the
    wait as it was (`ParkedSetpointGuard.unsent`, `HeadDrivers.note_refused`). The model has no
    clock, so the length of a wait is checked by
    `test_a_refused_retry_does_not_restart_the_echo_wait_of_a_lost_write_of_its_value` and the
    tests beside it, and `WriteSp` leaves the wait alone for a refused call.
  - *A write into an empty memory while the head showed no setpoint sat first, where neither the
    withdraw nor the forget step looked.* Refused or lost, it stayed for good as if the head had
    shown it, and a person's turn-on at it was not adopted (main kept it too). Such a write is
    now withdrawn, or forgotten once its echo wait has ended, unless the head, as MXZ has read it,
    shows it; the look a report makes judges by the state before that report
    (`HeadWriteMemory.withdrawn`, `HeadWriteMemory.expired`, `HeadDrivers.observe_parked`). The
    model's head may now show no setpoint until its first report (`NoSp`), and
    `UnshownWriteNotKeptAsShown` holds in `ci-adopt-giveup`; mutant A18 (the round-9 withdraw)
    breaks it, A19 (the round-9 forget step) and A20 (the look judging by the report itself)
    break `GivenUpPressIsAPerson`, and the cover `NeverWritesWithNoSetpointShown` breaks, so such
    writes are in the model.
  - *A refused off call left the guard thinking the room wanted a setpoint.* That is outside the
    memory rule: each delivery now tells the guard what the room wants before it sends anything
    (`LocalDriver.async_deliver`), checked by
    `test_a_refused_off_call_still_tells_the_guard_the_room_wants_no_setpoint`.

- **Review 11 of that lane, fixed in fix round 11.** Two gaps, each replayed through the
  integration on invented heads (no hardware check):
  - *The round-10 forget step took a setpoint the head had shown.* A write of the value the
    head last showed, made while it showed no setpoint (parked off on a head that blanks it, or
    unknown), merged into the shown entry, so the round-10 rule read it as a write the head
    never showed and forgot both when the write was refused or lost; a plain turn-on at the
    head's old setpoint was then adopted over a lowered target. A report that left copies on
    the value it showed did the same. The parked setpoint's memory now keeps what the head showed
    apart from MXZ's writes of it (`HeadWriteMemory` `apart`, set for the fields
    `HeadDrivers.unsent` names): a write of the shown value follows it as an entry of its own,
    and a report puts the value it shows first with no copy. Only a write into an empty memory
    while the head showed nothing sits first counting a copy, so that is the one first entry the
    forget steps take. The store keeps the two entries, so it holds across a reload. Every other
    memory merges, as on main, so the head-change parity recordings are unchanged. In the
    model, `WithGiveUp` makes the memory the parked setpoint's, the head can go blank after
    showing a setpoint (`HeadBlanks`). Two rules held in that version of `ci-adopt-giveup`.
    `ShownValueNeverForgotten` (mutant A21, the merging write, breaks it) and
    `CopiedFirstIsUnshown` (mutant A22, the report leaving copies on the shown value, breaks
    it); the cover `NeverKeepsAShownValueApart` breaks, so the path is in the model.
  - *A refused call that would run the head cleared the guard's record of it.* The guard is told
    before the call goes out (`ParkedSetpointGuard.active`), so that a report during the call
    is not read as a wake; a refusal put nothing back. On an ESPHome head the call never went
    out, so the record is now put back as it was (`ParkedSetpointGuard.refused_run`, from
    `HeadDrivers.note_refused`), the same shape as the round-10 fix for the echo wait. That is
    timing and guard state, outside the model; the tests are
    `test_a_wake_inside_the_window_after_a_refused_heat_call_still_stops_the_head` and the four
    beside it, and the unit tests of `refused_run`.
  - *`ci-adopt-giveup` had grown past CI's 30-minute TLA+ job* (47,935,944 distinct states, 45
    minutes on 3 workers). Most of it was ghost values no rule can read: `shownKind` kept after a
    hold ended (only a firing hold reads it, and only a report arms one), "echo" and "seen" kept
    in `adopted` after `pressedQueued` made `QueuedWriteKept` true for good, and the two press
    goals' flags kept once set. That version reset each where it was dead, which merges states
    that differ only there and checks every rule as before: every cover still breaks and every
    mutant is still caught. With round 11's additions `ci-adopt-giveup` had 3,971,952 distinct
    states (under 4 minutes on 4 workers), `ci-adopt` 10,429 and `ci-adopt-restart` 28,558.

- **Review 12 of that lane, fixed in fix round 12.** Four gaps, each replayed through the
  integration on invented heads (no hardware check):
  - *A write the head showed on its own grid was not counted off.* A 0.5 °C head in a °F house
    shows MXZ's 70 °F as 21.0 °C, 69.8 °F. The parked setpoint's memory folded a write of the
    shown value into the shown entry only when the two numbers were equal, so the write of 70
    stayed waited on behind the shown 69.8; a raise to 72 inside its minute kept it, and a
    person's press back to 21.0 °C read as that write (no call refused, lost or late). It
    started at fix round 9, when a report stopped passing a write that can still land. The
    fold now compares on the head's grid, in the parked setpoint's memory only, and a write
    still to come keeps the value it was written as, the one its echo wait is timed by. The
    model's setpoints are whole numbers on one grid, so the tests check this:
    `test_a_press_back_to_the_value_a_write_showed_as_on_the_head_grid_is_adopted` and the unit
    tests beside `test_a_report_on_the_head_grid_counts_off_a_write_of_the_shown_value_after_it`.
  - *A refused call that would run the head put back its whole record.* What changed while the
    call was out went with it: the room no longer wanting a setpoint of the head (Coordinator
    enable turned off) and a woken run that ended when the head went off. The record kept for
    the refusal now hears every report of off or of no state while the call is out, and the
    put-back keeps what the room wants now (`ParkedSetpointGuard.observe`, `refused_run`). That
    needs a refusal that waits before it raises, which Home Assistant's ESPHome climate does not
    do on 2026.11.2; it is guard state, so the tests check it:
    `test_the_coordinator_switched_off_while_a_refused_heat_call_is_out_stays_off_for_the_guard`,
    `test_a_woken_run_turned_off_while_a_refused_heat_call_is_out_is_over` and the unit tests of
    `refused_run`.
  - *A write that landed while MXZ reloaded was forgotten.* MXZ's start read no report of it, so
    a first write into an empty memory, shown before the start, still read as never shown, and
    once the head parked blank its echo wait's end forgot it. MXZ now looks at each head when it
    starts: each memory that keeps what its head showed apart catches up with what the head
    shows, as a report that moved nothing would (`MXZCoordinator._head_writes_started`). In the
    model the oldest queued write may land during a start (`Start`'s `landed`) and the start
    looks (`StartLook`); mutant A23, a start that does not look, breaks
    `ShownValueNeverForgotten`.
  - *A record main saved was read as a write the head never showed* (listed by fix round 11 as
    a known gap). Main merges a write of the shown value into the shown entry, so its `[[70, 1]]`
    is the shown 70 with a write of it still to come; the round-10 forget step read that shape
    as a write into an empty memory and forgot it. The parked setpoint's memory now records such
    a write behind a blank entry (`[None, 0]`: the head showed nothing) and restores that record
    as its own, so a record whose first entry counts a copy is always one a merging memory
    wrote, and `HeadWriteMemory.keep_apart` reads it as main does: the shown value first, the
    writes of it after it. No store field or version changes. Main, after a rollback, drops a
    record with a blank entry (it is not one main can read) and keeps the head's other fields.
    The model starts from this version's records; the tests check the reading:
    `test_a_record_main_saved_of_a_shown_setpoint_with_a_write_of_it_to_come_is_read_as_main_wrote_it`
    and the unit tests beside it. With round 12's start, `ci-adopt-giveup` had 4,094,046 distinct
    states. The other two counts stayed the same.

## Accepted: a re-pick of the same speed on a cloud head

On a cloud head, if a person picks the same fan speed MXZ just wrote, MXZ can't tell. It
reads the speed as its own write, doesn't hold it, and fan boost's next step writes over it.

A cloud head's report only says which speed it has, not who set it, and here the speed is
the one MXZ expects. No change of behavior could separate the two, so this is accepted and
documented, not a bug. To keep that speed, turn the room's **Fan auto** off, which holds
whatever is showing. `test_a_cloud_re_pick_of_the_speed_just_written_is_overwritten` in
`tests/test_cloud_heads.py` pins it.

The speed before the one MXZ just wrote goes the same way, for the same reason, since a head
that dropped a write keeps showing it: `test_the_exception_on_a_cloud_head` pins that. Both are
in the [exceptions table](README.md#documented-exceptions), with the other documented cases.
A speed MXZ didn't just write is held.

## F1-fan-two-writes-behind: a slow head could read as a person's pick (fixed)

The evidence below concerns the former fan queue. The [current checks](#current-checks-for-one-ordinary-local-write) cover the gate that replaced it.

**What happened.** No person touched anything, yet a room's fan went on hold. Boost stopped
driving it, and Fan auto read off until someone handed it back, across restarts too.

**When.** A local head reported its fan late, and MXZ sent it a second, different speed
before it had reported the first. The latch allowed only for the
two speeds in `_fan_cmd` and `_fan_prev`, so a head still showing the speed before those read as a
departure.

**How likely.** Not measured: nothing here ran on hardware. It took two different ladder
rungs in two computes, inside one head's report lag.

A report two or more writes behind could also equal the last write. MXZ writes high, medium,
low and high inside one lag, and a head applying them one at a time shows the first high while
the rest are still coming. The first version of this fix read that as caught up, forgot
medium, and held medium when it was reported. An independent review reproduced that.

**The original fix.** The coordinator kept its writes per head (`_fan_older`, later `FanEcho.older`), in the order written, a
speed written twice appearing twice. A report that matches one is MXZ's own write, not a pick.
A report drops the writes before it, since a head can't show those again, and a repeated speed
counts as its earliest write left. When the last write is all that's left, the head has caught
up, and that write stays as the memory (`_fan_caught_up`, later `FanEcho.caught_up`), so the next write can't bring back a
speed the head has passed. A hold or a hand-back empties the memory. A report of `_fan_prev` drops
nothing, which is wider than it has to be, and lasts only while the head is one write behind. The
memory rides a reload or restart in the room state store (and the Fan auto switch's restore
data), limited to speeds boost could write.

An independent review found the first version of this rule emptied the memory on that report, and
the next write put back the speed before the last. A head that reported every write then read that
speed as an echo for as long as the next write was in flight. A pick of it was written over, where
the code before F1 held it.

**What it costs.** While a head is behind, a person's pick of one of those older writes reads
as an echo, and boost writes over it. A pick of any other speed holds at once, including
across a start. This widens the first row of the
[exceptions table](README.md#documented-exceptions). A head that has reported MXZ's last write
reads only the last two speeds as echoes, with the next write in flight too, as it did before F1.
`test_a_prompt_heads_passed_speed_holds_during_the_next_writes_window` and
`test_the_exception_is_still_the_last_two_with_a_write_in_flight` hold that.

The first write after a start is the exception. A start can't tell a head that has passed the speed
before the last write from one still showing it, so that write reads the speed as an echo until the
head reports it. A pick of the speed in that window is written over, and the next one holds.
`test_known_cost_the_first_write_after_a_start_can_read_one_speed_more` pins this. A head that
reports the last write after the start, before MXZ writes again, has shown it has passed the speed
before, and that speed stays passed: a pick of it holds. An independent review found the first
version of the per-head ladder (#184) lost this, because the start's memory was read on the head's
ladder by rebuilding it from the stop's record, which has no place for the last write alone.
`test_a_head_caught_up_over_a_start_doesnt_bring_back_the_speed_it_passed` pins it.

It can outlast the lag once. If a head jumps straight to the last write, and MXZ wrote that speed
earlier in the same lag too, MXZ can't tell that from the head showing the earlier write. The
speeds between stay echoes with nothing left to report. A pick of one is written over, and the
head's report of that ends the memory, so the next pick holds. A write of a speed
not in the memory ends it too, once reported.
`test_a_head_that_only_reports_the_repeat_costs_one_pick_at_most` pins this.

<a id="f1-limits"></a>**Its limits.** Each of these still reads as a pick and holds, with nobody
touching the fan:

- A head that shows a write after one that came later, once MXZ has dropped it. Nothing here
  says whether a real head ever does this: nothing ran on hardware.
- A lag of more than `FAN_OLDER_WRITES` writes, then 20. The oldest goes first.
- A reload or restart at one moment in a queue. The head shows the first of two writes of a
  speed, say the first low of low, medium, low. That looks just like a prompt head that went
  back to low, whose stored record can't change, so the first low's place is lost. If two more
  writes follow before the queue is done, a later report holds. To release it, turn the room's
  **Fan auto** back on. `test_known_limit_a_start_on_the_first_of_two_writes_can_still_hold`
  pins this, and the in-order property leaves this one start out.

**Evidence.**

| Step | Head shows | MXZ wrote | `_fan_cmd`, `_fan_prev`, older writes | Held |
| --- | --- | --- | --- | --- |
| Room at 76, the head reports | high | high | high, auto, none | no |
| Room at 72.2 | high | medium | medium, high, none | no |
| Room at 70.7 | high | low | low, medium, high | no (it was yes) |
| The head reports | low | | low, medium, none | no |
| Room back at 76 | low | high | high, low, none | no |

And with every write shown in order, from a head showing auto:

| Step | Head shows | `_fan_cmd`, `_fan_prev`, older writes | Held |
| --- | --- | --- | --- |
| MXZ has written high, medium, low, high | auto | high, low, medium | no |
| The head reports | high | high, low, medium | no (it forgot medium here) |
| The head reports | medium | high, low, medium | no (it was yes) |
| The head reports | low | high, low, medium | no |
| The head reports | high | high, low, none | no |

`test_no_person_no_hold_however_far_a_head_lags`,
`test_no_person_no_hold_when_a_head_jumps_to_its_latest_write`,
`test_no_person_no_hold_when_a_head_reports_every_write_in_order` and
`tests/test_fan_lag_memory.py` hold it on the real code in the suite, on every lane.
`verification/findings/test_f1_fan_two_writes_behind.py` is the original replay, with its
strict xfail lifted. The original checks used F7, F8 and F9 to exercise the older
speed collection. The current model checks the send gate and restart behavior instead.
