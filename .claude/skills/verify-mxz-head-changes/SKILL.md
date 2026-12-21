---
name: verify-mxz-head-changes
description: "Verify Accept changes made at the head, including delayed local echoes, adoption holds, refusals, expiry and restart. Use before and after changes to HeadWriteState, delivery, local or parked setpoints, report handling, adoption, startup quiet or saved writes, and when a model check or replay fails."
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
- **StartWriteNeverAdopted** checks that a restart preserves a write that
  can still arrive. The model assumes packets cannot arrive after expiry.
- **AtMostOneWriteInFlight** checks all three configs. A target can change
  repeatedly while the previous send is pending. `WriteSp` waits, then uses
  the current target. Compare the send with `spWire` and `spOwed` so replacing
  the pending field cannot conceal an overlap or a lost write.
- **QueuedWriteKept** checks that adopting a different value preserves the
  pending write. A press of the exact pending value can look like its echo.
  The stricter `QueuedWriteNeverAdopted` rule in the chart exposes that case.
- In `ci-adopt-giveup`, check these additional rules for a local ESPHome setpoint.
  - **ForgottenWriteNeverAdopted** checks that MXZ remembers a write for as
    long as the packet can arrive. **GivenUpPressIsAPerson** checks that a
    later press can count once the wait ends.
  - **RefusedLeavesNoCopy** and **RefusedPressIsAPerson** check that an unsent
    refusal leaves no pending copy and cannot consume a later press.
  - **LookForgetsEveryDueValue** checks that expiry clears the pending value
    even if it matches the last confirmation.
  - **UnshownWriteNotKeptAsShown** checks that a first write to a blank
    display cannot become the confirmed value by refusal or timeout.
  - **ShownValueNeverForgotten** protects the last confirmation through
    blanks, refusals, expiry and a start. At startup a matching display
    confirms a write only if the previous confirmation cannot explain it.

Require counterexamples for `NeverAdopts` and `NeverLatePreStartWrite` to
exercise adoption and a late packet after startup quiet. In `ci-adopt-giveup`
also require `NeverForgets`, `NeverPressesUnqueued`, `NeverPressesARefusedValue`,
`NeverWritesWithNoSetpointShown` and `NeverWritesConfirmedWhileBlank`. The last
two distinguish a first write into a blank display from a repeat of the last
confirmed value while blank.

The check runs six files under `tests/`. `test_accept_head_changes.py` checks
adoption and the five-second hold. `test_head_writes.py` and
`test_head_write_state.py` check field comparisons and the pending record.
`test_parked_setpoint_logic.py` and `test_parked_setpoint.py` cover the parked
path. In `test_one_write_integration.py`, check
`test_the_wire_carries_only_one_target_at_a_time` and
`test_expiry_retries_a_lost_target_once_without_a_deferred_request`.

## Coverage record

The table maps the one-write model at `2b92cf6` to the implementation. The last
recorded full sync was `ca78324aca3d5402252a585693ae98193cee24ca`. Advance that
comparison point only after reading the functions, checking the model against
them and running both commands under Run.

| Check | Covers (custom_components/mxz_coordinator/) | Code mutants |
| --- | --- | --- |
| `WriteSp` | `heads.py` `LocalDriver.async_deliver`, `delivery.py` `DeliveryQueue._async_issue`, `coordinator.py` `issue_head_call`, `head_writes.py` `blocks_delivery`, `issue_or_extend_pending` | C44, C53, C57, C131 |
| `HeadShows`, `PersonPress`, `Report` | `coordinator.py` `_read_report`, `_on_head_change`, `head_writes.py` `classify_report`, `same_as`, `_keep`, `planner.py` `report_steps`, `head_change`, `adopt_head_change` | C119, C120, C122, C123, C127, C132 |
| `AdoptFires`, `SetTarget` | `planner.py` `holds_change`, `adopt_end`, `target_written`, `coordinator.py` `_async_adopt_head_change`, `_head_change_seen`, `head_writes.py` `mark_pressed`, `number.py` `MXZTargetNumber.async_set_native_value` | C45 |
| `Reload`, `Restart`, `QuietEnds` | `resume.py` `resumed_write_state`, `coordinator.py` `_resume_write_state`, `_head_writes_started`, `_on_startup_timer`, `head_writes.py` `write_state_record`, `write_state_restored`, `reconcile_startup` | C46, C52 |
| Refusal, `ParkLook`, `LateEnds` | `heads.py` `HeadDrivers.unsent`, `coordinator.py` `refuse_head_call`, `arm_write_expiry`, `_on_write_expired`, `head_writes.py` `refuse_write`, `expire_write`, `_settle` | C55, C121, C125, C129, C130 |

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
python3 tools/formal_area.py check adopt
python3 tools/formal_area.py mutants adopt
```

`check` runs `ci-adopt`, `ci-adopt-restart` and `ci-adopt-giveup`, checks the
reachability goals and runs the six files above. `mutants` must catch A1–A3,
A5–A14, A17–A21 and A23–A29 and every code mutant in the table.
Require `AREA_OK` from both commands.
`python3 tools/formal_area.py list` prints what each part runs. Output is kept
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

- **SM-1.** A restart restores the pending write. A matching report after
  startup quiet but before the new local deadline still counts as MXZ's.
  A29 drops a lost write at startup.
- **SM-10.** A5 clears a pending write on adoption. A24 sends a second write
  while the first is pending. Both must fail. A matching press remains
  ambiguous. Replay
  `test_known_cost_a_press_of_the_queued_value_at_a_lagging_head_reads_as_mxzs`
  alongside `test_the_lagging_write_after_an_adopted_press_is_still_mxz_s`.
- **SM-11.** A refused local ESPHome single setpoint leaves no copy. A lost
  write keeps its deadline. A13 returns an expired copy of the confirmed
  value and A27 leaves an expired write pending. For an ambiguous startup
  display, check A23, A26 and A28 against `reconcile_startup`.

## Scope and bounds

The model uses one cooling room, two Home Assistant targets, a third value
available at the head, `QueueMax = 1` and `MaxReal = 0`. The recorded TLC counts
in `docs/formal/README.md` are 2,275 distinct states for `ci-adopt`, 4,600 for
`ci-adopt-restart` and 45,244 for `ci-adopt-giveup`. `LateEnds` represents
expiry in one step. TLC assumes any packet that will arrive has arrived by
then. The code gives every local write 60 seconds. A later change to that
value can count as a person's press.

Use integration tests for timing, parked heads, room enable, mode choice,
cloud reports, protection and the other adoption gates. For store changes
also run `tests/test_one_write_migration.py`. These checks use simulated heads.

Keep this in step with the code with `/maintain-formal-verification-skill`.
