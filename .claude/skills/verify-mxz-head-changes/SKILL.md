---
name: verify-mxz-head-changes
description: "Formal checks of MXZ Coordinator's Accept changes made at the head (on by default): a person's change at a head's remote becomes the room's target, and MXZ's own setpoint writes, which a lagging head shows late, never do. A TLA+ model checked with TLC (ci-adopt, ci-adopt-restart, and ci-adopt-giveup for an ESPHome head's refused and lost setpoint writes and each value's echo wait), the tests in tests/test_accept_head_changes.py, tests/test_head_writes.py, tests/test_parked_setpoint_logic.py and tests/test_parked_setpoint.py, and broken copies of both that each check must catch. Use before and after any change to logic.HeadWriteMemory, head_writes.py, parked_setpoint.py ParkedSetpointGuard, heads.py _look and HeadDrivers (unsent, landing, start, note_write, observe_parked), coordinator.py remember_head_write, take_back_head_write, _head_writes_caught_up, _on_head_change, _perform_head_report, _head_adoption, _head_change_settling, _async_adopt_head_change, planner.py head_moved and adopt_head_change, startup quiet, or where the head write memory is kept, and when the model or a replay reports a break."
---

# Verify changes made at a head

With **Accept changes made at the head** on, a room's target has two writers: the person in
Home Assistant, and a person at the head's remote. MXZ also writes the head's setpoint itself,
and a head can show those writes seconds later, in order. The harm this guards: MXZ reads its
own late write as a person's press and moves the room's target with nobody touching anything,
or writes over a press a person just made.

Paths are from the repository root. `docs/STATE-MACHINES.md` section 3.11 is the machine in
words; `docs/formal/STATECHART.md` "Changes made at a head" (A1 to A5) is its chart, and
"User flows" has the chart the model itself draws.

## What is checked

Model rules (`docs/formal/tla/MXZCoordinator.tla` with `WithAdopt`, room 1's setpoint):

- **OwnWriteNeverAdopted.** The target never takes a value only MXZ put on the head while MXZ
  still remembers writing it. Harm: the target moves with nobody touching it.
- **HoldBlocksWrite.** While a change made at the head is holding, MXZ writes nothing to that
  head's setpoint. Harm: a person's press is written over before it can be adopted.
- **StartWriteNeverAdopted.** A write from before a reload or a restart is never adopted. It
  passes in `ci-adopt` and `ci-adopt-restart`: the room state store keeps the memory (SM-1,
  fixed).
- **QueuedWriteKept.** Until a person presses a value MXZ still has queued at the head, no
  queued write leaves the memory and is adopted; each copy of a rewrite is counted. Passes in
  `ci-adopt`, `ci-adopt-restart` and `ci-adopt-giveup`. In `ci-adopt-giveup` it also goes by
  SM-11 path (ii)'s name, **QueuedWriteKeptOnAPressOfAnUnqueuedWrite**: a press of a value whose
  write the head refused or lost passes no write still queued.
- **QueuedWriteNeverAdopted.** A write still queued at the head that the memory has dropped is
  never adopted, also after such a press. Not checked: SM-10 paths (b) and (c) break it, an
  accepted known cost. It stays in the spec as the form `QueuedWriteKept` is built from.
- In `ci-adopt-giveup` only (`WithGiveUp`: an ESPHome head, which MXZ parks with a setpoint):
  - **ForgottenWriteNeverAdopted.** A setpoint MXZ forgot is never adopted when a write of it
    lands: it is forgotten only once its echo wait has ended. Harm: MXZ's own late write moves
    the target.
  - **GivenUpPressIsAPerson.** Once a value's echo wait has ended, a press of it is a person's,
    across reloads and restarts. Harm: a person's press is swallowed long after MXZ wrote.
  - **RefusedLeavesNoCopy.** A call the head refused leaves no copy in the memory (main's store
    rule). Harm: the copy waits for a report that never comes and takes a later press.
  - **RefusedPressIsAPerson.** A press of a value whose only write was refused is a person's at
    once: Home Assistant's ESPHome integration raises only before it sends.
  - **LookForgetsEveryDueValue.** A look forgets every value whose echo wait has ended, all but
    the entry the head last showed. Harm: a leftover entry takes a press after a reload.
  - **UnshownWriteNotKeptAsShown.** A write MXZ made into an empty memory while the head showed
    no setpoint (`NoSp`) is never kept first with no copy, as if the head had shown it: refused,
    it is withdrawn, and once its echo wait has ended it is forgotten unless the head, as MXZ
    has read it (for a report, the state before it), shows it. Harm: a person's turn-on at that
    setpoint is swallowed for good.
  - **CopiedFirstIsUnshown.** The other way round: a first entry that counts a copy is a write
    the head never showed. The parked setpoint's memory keeps the value the head showed first
    with no copy and MXZ's writes of it after it (`HeadWriteMemory` `apart`). Harm: the forget
    steps read a shown value as an unshown write and take it.
  - **ShownValueNeverForgotten.** A refusal or an echo wait's end never forgets the value the
    head showed, also while the head shows no setpoint (`HeadBlanks`: parked off on a head that
    blanks it, or unknown), and also when MXZ's write landed while MXZ was not running (`Start`'s
    `landed`: the start looks at the head, `StartLook`). Harm: a plain turn-on at the head's old
    setpoint is adopted over a lowered target.
- Reachability goals, which must break so the rules above aren't vacuous: `NeverAdopts` (a
  press is adopted at all) and `NeverLatePreStartWrite` (a write queued before a start is still
  queued after startup quiet ends); in `ci-adopt-giveup`, `NeverForgets` (a value's echo wait
  ends and it is forgotten), `NeverPressesUnqueued` (a person presses a value the memory holds
  as a write still to come that the head does not have queued), `NeverPressesARefusedValue`
  (a person presses a value whose write was refused), `NeverWritesWithNoSetpointShown` (MXZ
  writes while the head shows no setpoint) and `NeverKeepsAShownValueApart` (MXZ writes the
  value the head showed while it shows none, so the memory holds the two apart). The two press
  goals read pulses: ghosts that say what the step just taken was, reset by every other step, so
  they split no state but the one after the press.

Code checks (`tests/test_accept_head_changes.py`, `tests/test_head_writes.py`,
`tests/test_parked_setpoint_logic.py` and `tests/test_parked_setpoint.py`, in CI on every lane):
the integration on invented heads, including the Hypothesis tests
`test_no_person_no_adoption_however_a_head_lags` and
`test_every_report_of_a_head_showing_writes_in_order_reads_as_own`, the hold
(`test_a_change_must_hold_and_isnt_overwritten_while_it_does`), a reload and a restart
(`test_the_memory_rides_a_reload_with_the_head_still_behind`,
`test_a_late_own_write_inside_startup_quiet_is_not_adopted`,
`test_a_pre_restart_write_shown_late_is_not_adopted`), the copies of a rewrite
(`test_a_rewrite_still_queued_is_not_adopted_over_a_later_press`,
`test_no_write_still_queued_is_forgotten_but_by_a_press_of_its_value`, and the cost,
`test_a_press_back_to_a_rewritten_value_reads_as_mxzs_once`), and the gates the model leaves out;
and for an ESPHome head, the memory's refused, lost and expired writes, the guard's echo waits and
wakeup, and their replays across reloads and restarts (`tests/test_parked_setpoint.py`, from
`test_a_running_setpoint_refused_before_a_reload_leaves_no_copy_and_a_later_press_of_it_is_adopted`
on).

## Coverage record

Sync commit: `ca78324aca3d5402252a585693ae98193cee24ca` (main, release 3.22.0). The model and
tests were confirmed against the code at that commit. Move the sync commit forward only after
you have re-read the functions below at the new commit, confirmed the model still describes
them, and run both commands under Run.

| Check | Covers (custom_components/mxz_coordinator/) |
| --- | --- |
| Model `WriteSp` | `coordinator.py` `_apply` (skips a head while `_head_change_settling`, `planner.py` `holds_change`), `remember_head_write` (`head_writes.py` `issue_steps`, `remember_writes`); `delivery.py` `DeliveryQueue._async_issue`; `heads.py` `LocalDriver._async_apply`, `grid.py` `local_calls` and `Grid.already_at` (the head's grid, which the memory compares on); `logic.py` `HeadWriteMemory.wrote` |
| Model `HeadShows`, `PersonPress` (`Report`) | `coordinator.py` `_on_head_change`, `_head_writes_caught_up`, `_perform_head_report`, `_head_adoption`, `_heal`; `planner.py` `report_steps`, `head_moved`, `setpoint_field`, `head_change`, `adopt_head_change`, `head_report`, `startup_report`; `grid.py` `Grid.target_for_setpoint`, `Grid.target_bounds`; `delivery.py` `DeliveryQueue.disown`; `logic.py` `HeadWriteMemory.own`, `HeadWriteMemory.caught_up` |
| Model `AdoptFires` | `coordinator.py` `_on_heal_timer`, `_async_adopt_head_change`, `_perform_adopt_step`, `_head_change_seen`; `planner.py` `hold_end`, `adopt_end`, `off_heal_recheck`; `head_writes.py` `writes_pressed`; `logic.py` `HeadWriteMemory.pressed`, `HeadWriteMemory.seen` |
| Model `SetTarget` | `number.py` `MXZTargetNumber.async_set_native_value`; `coordinator.py` `reset_engage_latch`, `_perform_room_steps`; `planner.py` `target_written`, `head_dropped` |
| Model `Reload`, `Restart`, `QuietEnds` | `coordinator.py` `MXZCoordinator.__init__` (`_startup_quiet`), `_resume` and `_head_writes_record` (the ledger in the room state store, `resume.py` `SECTION_HEAD_WRITES`, read back by `resume.py` `resume`), `_on_startup_timer` (`timing.py` `startup_quiet`); `logic.py` `HeadWriteMemory.record`, `HeadWriteMemory.restored` |
| Model `WriteSp`'s `refused` and `lost` outcomes, `Report`'s `CaughtUp`, `ParkLook`, `LateEnds` (`ci-adopt-giveup`, from the parked-setpoint lane; not yet at a sync commit) | `heads.py` `_on_esphome`, `_look`, `_arm`, `_on_parked_due`, `HeadDrivers.start`, `HeadDrivers.unsent`, `HeadDrivers.landing`, `HeadDrivers.note_write`, `HeadDrivers.observe_parked`; `parked_setpoint.py` `ParkedSetpointGuard.watch`, `wrote`, `landing`, `due`, `expire`, `next_due`; `coordinator.py` `take_back_head_write`, `_head_writes_caught_up`, `_head_write_landing`, `head_setpoints`, `expire_head_write`; `head_writes.py` `writes_withdrawn`, `writes_caught_up`, `writes_outstanding`, `writes_expired`, `writes_abandoned`; `logic.py` `HeadWriteMemory.withdrawn`, `HeadWriteMemory.caught_up` (its `landing`), `HeadWriteMemory.abandoned` |
| Code mutants C44 to C57 | `remember_writes` (C44), `holds_change` (C45), `resume` (C46), `_resume` (C52), `HeadWriteMemory.caught_up`, `HeadWriteMemory.seen`, `HeadWriteMemory.wrote`, `DeliveryQueue._async_call` (C55, with `head_writes.py` `writes_refused`) |

Does a change touch it?

```sh
git diff --stat ca78324aca3d5402252a585693ae98193cee24ca -- \
  custom_components/mxz_coordinator/coordinator.py custom_components/mxz_coordinator/delivery.py \
  custom_components/mxz_coordinator/heads.py custom_components/mxz_coordinator/head_writes.py \
  custom_components/mxz_coordinator/logic.py custom_components/mxz_coordinator/number.py \
  custom_components/mxz_coordinator/parked_setpoint.py \
  custom_components/mxz_coordinator/planner.py \
  custom_components/mxz_coordinator/resume.py custom_components/mxz_coordinator/room_state.py \
  docs/formal/tla/MXZCoordinator.tla
```

If it lists a file, read the diff against the table. A change inside a listed function needs
the check run, and possibly the model updated.

## Tools

The question is the order of events: a write, a late report, a press, a reload, a restart, the
hold's end. That suits a model checker, and TLA+ is the default for it. The tests run the real
integration, since the memory's rule is spread over the coordinator, the memory class and the
number entity. TLC is `tla2tools.jar` 1.7.4 (sha256
`936a262061c914694dfd669a543be24573c45d5aa0ff20a8b96b23d01e050e88`; the runner refuses any
other jar), on Java 11 or later. The tests run on a lane venv per `docs/DEVELOPMENT.md`.

## Run

```sh
export TLA2TOOLS=/path/to/tla2tools.jar      # and JAVA if java isn't on PATH
export MXZ_PYTHON=/path/to/lane/bin/python   # a lane venv with hypothesis in it
python3 tools/formal_area.py check adopt     # ci-adopt-giveup's full search takes the longest; ends AREA_OK or AREA_FAILED
python3 tools/formal_area.py mutants adopt   # each broken copy stops at its first break
```

`check` runs TLC on `ci-adopt`, `ci-adopt-restart` and `ci-adopt-giveup` (each must pass every
rule its config lists), requires each reachability goal and each open finding's rule to break
in its config, then runs the four test files above. `mutants` breaks a scratch copy, never the
checkout: A1 to A23 break the spec, C44 to C57 the code, and each must be caught by its named
rule or test. `python3 tools/formal_area.py list` prints what each part runs. Output is kept
in the folder printed on the first line (`--out` chooses it).

## Read the results

Read every TLC result, a pass or a break, with the pstack `/statechart` skill, on copies of
`docs/formal/tla/MXZCoordinator.tla` and the config in a scratch folder outside the
repository, with `docs/formal/charts/adopt.ts` as the view. It tells a break as its shortest
path in a person's words ("a person presses a value at the head", "the head shows MXZ's
write"). The `ci-*` configs are past its chart budget, so it gives the bug paths only; for the
whole chart, use `docs/formal/charts/adopt.cfg` as `docs/formal/STATECHART.md` "User flows"
says.

A break is a real bug or a modeling error. Tell them apart before reporting:

1. Replay the path on the real code, one step per model action, on invented heads with
   `tests/property_rig.py` (`head.lags_commands = True`, `rig.report_next_command()`,
   `rig.restart()`, `rig.later(...)`), as `tests/test_accept_head_changes.py` does. Assert
   the rule, so the replay fails while the bug is there.
2. Give it a control: the same steps without the trigger. The control must pass, or the
   replay itself is wrong.
3. If the replay does not fail, assume the model is wrong until you show it is not. One case
   is known: the model lets a person set the target in Home Assistant between a process start
   and MXZ's first write after it, and the integration writes first. `adopt-restart.cfg`'s
   shortest SM-1 path (drawn before SM-1's fix) goes that way and did not replay.

Never weaken a rule, a bound or a test to make a check pass. When the promise changes on
purpose, change the rule, the docs and the tests together, and say so in the PR.

## Findings

No open finding: `FINDINGS` in `tools/formal_tlc.py` is empty. `docs/STATE-MACHINES.md`
sections 4 and 7 have the evidence and the decisions, and `docs/formal/PARKED-FINDINGS.md` the
short form.

- **SM-11, fixed** (the parked-setpoint lane, Discussion #166 Ask 2). Path (i), a copy MXZ took
  back while its write could still land, since its fix round 8: `QueuedWriteKept` in
  `ci-adopt-giveup`, mutant A12. Path (ii), a press of a value whose write the head refused or
  lost passing MXZ's earlier writes still queued, since its fix round 9: a refused call to an
  ESPHome head never went out and leaves nothing (`RefusedLeavesNoCopy`,
  `RefusedPressIsAPerson`, mutants A11 and A14), and a report never passes a write that can
  still land (`QueuedWriteKeptOnAPressOfAnUnqueuedWrite`, mutant A15). Mutant A16, which reads
  such a report as a person's press instead, breaks `OwnWriteNeverAdopted`; A17, a refused call
  that still lands, breaks it too, which is why the refused rule is ESPHome's only. Inside a
  lost write's echo wait a press of exactly its value still reads as the write: that is SM-10
  (b) below. Since that lane's fix round 10, a write into an empty memory while the head showed
  no setpoint is withdrawn or forgotten too (`UnshownWriteNotKeptAsShown`, mutant A18;
  `GivenUpPressIsAPerson`, mutants A19 and A20), and a refused call leaves its value's echo wait
  as it was (timing, so checked by the tests, not by TLC). Since its fix round 11, the value the
  head showed is never taken with such a write: the parked setpoint's memory keeps them apart
  (`ShownValueNeverForgotten`, mutant A21; `CopiedFirstIsUnshown`, mutant A22), and a refused
  call that would run the head leaves the parked guard's record as it was
  (`ParkedSetpointGuard.refused_run`; guard state, so checked by the tests). Since its fix round
  12, the start looks at each head, so a write that landed while MXZ was not running is shown
  (`ShownValueNeverForgotten`, mutant A23); what happened while a refused run was out stands;
  and two things the model cannot hold are checked by the tests: a write shown on the head's own
  grid (70 °F as 69.8) is counted off, and a record main saved is read as main wrote it (the
  parked setpoint's memory stores a first write the head never showed behind a blank entry).

- **SM-10, after a person's press of a value MXZ still has queued: an accepted known cost**
  (the owner's decision, Nov 17, 2026). The press reads as MXZ's write landing, so
  `HeadWriteMemory.caught_up` passes older writes or uses the write's copy, and
  `HeadWriteMemory.seen` can then drop it. When that write lands after a later press, it is
  adopted over the press. Its events are the same as those of
  `test_up_and_back_are_both_adopted` and `test_a_press_of_a_write_the_head_has_passed_is_adopted`,
  which require the opposite answer. The `test_known_cost_` tests in
  `tests/test_accept_head_changes.py` pin it. A rewrite kept once, the other way, is fixed
  (`QueuedWriteKept`), and so is a rewrite of the shown value behind another write (shape B,
  code mutant C56). A rewrite of the shown last write after a restart counts no copy (review 6
  of smfix1111, code mutant C57). Shape A and the F1 rewrite cost of the shape-B fix are
  accepted known costs under the overnight release mandate (Nov 17, 2026).

SM-1 (a process start lost the memory) is fixed: the room state store keeps it.

When one is decided and fixed, its rule moves into its config's `INVARIANTS` and out of
`FINDINGS` in `tools/formal_tlc.py`, and the docs say what MXZ now promises.

## Scope and bounds

- One room, always calling for cool (`FarCooling`), its head running, so only the setpoint
  moves. Targets 1 and 2 are set in Home Assistant; 3 is pressed only at the head. A head up to
  two writes behind (`QueueMax = 2`). No passing time (`MaxReal = 0`). `ci-adopt`: reloads,
  10,429 distinct states. `ci-adopt-restart`: reloads and process starts with startup quiet,
  28,558 distinct states. `ci-adopt-giveup`: `ci-adopt-restart` with `WithGiveUp` (refused and
  lost setpoint writes, each value's echo wait and its end, the guard's look, the parked
  setpoint's memory keeping the shown value apart, and a head that shows no setpoint until its
  first report or goes blank after showing one, and a write that lands during a start),
  4,094,046 distinct states, about 8 minutes on 4 TLC workers with the test suite running beside
  it (TLC 1.7.4, at the parked-setpoint lane's fix round 12; 3,971,952 at its fix round 11). Since that round the
  model keeps no ghost value no rule can read: `shownKind` is "person" while no hold counts,
  `adopted` drops "echo" and "seen" once `pressedQueued` holds, and the two press goals are
  pulses. At fix round 10, with those kept, the three counts were 43,941, 124,446 and
  47,935,944.
- Not in the model: the head parked off (the model's head runs; `tests/test_parked_setpoint.py`
  holds the parked path), time inside an echo wait (its end is one step, taken once none of the
  value is still queued: the guard's own assumption), the enable (on and off at the head), the heat/cool choice, and every gate
  but startup quiet (eco, standby, Coordinator off, a pause, a floor, a hands-off room, a stale
  cloud report). `tests/test_accept_head_changes.py` holds those.
- A pass covers the model at these bounds and the tests as drawn, not the whole integration.
  Nothing here ran on a real head.

Keep this in step with the code with `/maintain-formal-verification-skill`.
