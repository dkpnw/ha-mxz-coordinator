---
name: verify-mxz-fan-hold
description: "Verify the manual fan hold and Fan auto across late reports, reloads and restarts. Use before and after changes to FanHold, fan_latch.py, HeadWriteState, local fan delivery, the Fan auto switch or restore data, and when a model check or replay fails."
---

# Verify the manual fan hold

MXZ's fan boost picks a fan speed for each head, and a person can pick one at the head's
remote. MXZ can only tell the two apart by remembering what it wrote. The harm this guards:
boost writes over a speed a person chose, or MXZ holds a speed nobody touched (Fan auto turns
off by itself) because a slow head showed an older write of MXZ's, during a run or across a
restart.

Paths are from the repository root. `docs/STATE-MACHINES.md` section 3.12 is the machine in
words; `docs/formal/STATECHART.md` "A head's fan" (F1 to F11) is its chart, and "User flows"
has the chart the model itself draws. `docs/formal/README.md` "Documented exceptions" lists
every case where a pick is written over on purpose, and `docs/formal/PARKED-FINDINGS.md` has
F1 (fixed) and its limits.

## What is checked

Model rules (`docs/formal/tla/MXZCoordinator.tla` with `WithFan`, room 1's fan):

- **ManualFanKept.** A person's pick is never written over, apart from the documented
  exceptions; in the spec, only a pick of kind `strict` is bound with none. Harm: the speed a
  person chose is lost at the next update.
- **ManualFanShown.** A held pick shows as a hold (Fan auto off), across every start. Harm:
  Fan auto reads on while MXZ holds, or the hold is lost at a restart.
- **NoFalseHold** checks live reads. In `ci-fan-lag`, **AtMostOneFanInFlight**
  checks actual sends. While the head owes a reply, MXZ can decide on another
  speed but must withhold it. **NoFalseHoldTwoBehind** also checks for a false
  hold if a broken implementation does let a second speed through.
- Require counterexamples to the four reachability goals.
  `NeverStrictHoldAcrossAStart` and `NeverKnownExceptionLosesAPick` exercise a
  saved hold and a documented exception. In the `NeverLagEcho` trace, the head
  still shows the previous speed while the new command is outstanding.
  In `NeverDefersFanMidFlight`, MXZ decides on a different speed and waits
  to send it.

The fan check runs five files under `tests/`. `test_properties_fan.py` and
`test_properties_restart.py` exercise choices and restarts. `test_fan_lag_memory.py`
and `test_fan_hold_restore.py` check the command pair and the restored hold.
`test_one_write_integration.py` checks that a stop goes through while the fan
hand-back waits and that a remote pick can clear the pending fan field.

## Coverage record

The table maps the one-write model at `2b92cf6` to the implementation. The last
recorded full sync was `ca78324aca3d5402252a585693ae98193cee24ca`. Advance that
comparison point only after reading the functions, checking the model against
them and running both commands under Run.

| Check | Covers (custom_components/mxz_coordinator/) |
| --- | --- |
| Model `Decide` (`Observe`, `ApplyFan`, `Rolled`) | `heads.py` `LocalDriver.async_deliver`, `fan_hold.py` `FanHold.async_apply`, `_wrote`, `_latch`, `fan_latch.py` `observe_fan`, `fan_boost`, `fan_step`, `FanLatch.own`, `head_writes.py` `fan_command`, `HeadWriteState.blocks_fan` |
| Model `PersonFan`, `HeadReports` | `coordinator.py` `_on_head_change`, `head_writes.py` `classify_report`, `fan_hold.py` `head_reported`, `observe_report`, `_keep`, `fan_latch.py` `FanReports.observe`, `FanLatch.caught_up` |
| Model `FanAutoOnGesture`, `FanAutoOffGesture` | `fan_hold.py` `FanHold.async_set_auto`; `fan_latch.py` `fan_auto`, `adopt` |
| Model `Restart`, `Crash`, `Dump` (`Reconcile`) | `switch.py` `MXZZoneFanAutoSwitch`, `FanHold.record`, `restore_record`, `restore`, `fan_latch.py` `fan_record`, `restored`, `read_saved`, `reconcile_restored_hold`, `resume.py` `resumed_write_state`, `head_writes.py` `reconcile_startup` |
| Hold and command pair | C8–C13, C22, C23, C31–C34, C40, C41 |
| Stop, manual pick and pending fan after restart | C124, C126, C128, C133 |

Does a change touch it?

```sh
git diff --stat ca78324aca3d5402252a585693ae98193cee24ca -- \
  custom_components/mxz_coordinator/coordinator.py custom_components/mxz_coordinator/fan_hold.py \
  custom_components/mxz_coordinator/fan_latch.py custom_components/mxz_coordinator/switch.py \
  custom_components/mxz_coordinator/heads.py custom_components/mxz_coordinator/head_writes.py \
  custom_components/mxz_coordinator/resume.py \
  docs/formal/tla/MXZCoordinator.tla
```

If it lists a file, read the diff against the table. A change inside a listed function needs
the check run, and possibly the model updated.

## Tools

TLC explores the order of fan commands, reports, gestures and starts.
The model keeps a single fan command on the wire. The integration tests
also cover the order of reports from manual choices and cloud batches. TLC is `tla2tools.jar` 1.7.4 (sha256
`936a262061c914694dfd669a543be24573c45d5aa0ff20a8b96b23d01e050e88`; the runner refuses any
other jar), on Java 11 or later. The tests run on a lane venv per `docs/DEVELOPMENT.md`.

## Run

```sh
export TLA2TOOLS=/path/to/tla2tools.jar      # and JAVA if java isn't on PATH
export MXZ_PYTHON=/path/to/lane/bin/python   # a lane venv with hypothesis in it
python3 tools/formal_area.py check fan
python3 tools/formal_area.py mutants fan
```

`check` runs `ci-fan`, `ci-fan-crash` and `ci-fan-lag`, checks the reachability
goals and runs the five files above. `mutants` must catch F1–F5, F7, F9 and F10
and every code mutant in the table. F5 loses the previous speed, F7 lets a
changed speed through, F9 forgets the pending speed on restart and F10 bypasses
the send check. Require `AREA_OK` from both commands.
`python3 tools/formal_area.py list` prints what each part runs. Output is kept in the folder
printed on the first line (`--out` chooses it).

## Read the results

Read every TLC result, a pass or a break, with the pstack `/statechart` skill, on copies of
`docs/formal/tla/MXZCoordinator.tla` and the config in a scratch folder outside the
repository, with `docs/formal/charts/fan.ts` as the view. It tells a break as its shortest
path in a person's words ("a person picks high at the remote", "MXZ writes medium"). The
`ci-*` configs are past its chart budget, so it gives the bug paths only; for the whole chart,
use `docs/formal/charts/fan.cfg` as `docs/formal/STATECHART.md` "User flows" says.

A break is a real bug or a modeling error. Tell them apart before reporting:

1. Replay the path on the real code, one step per model action, as
   `tests/test_fan_lag_memory.py` does: an invented head that reports late, a person's pick at
   it, Fan auto on or off, `rig.restart()` or a crash. Assert the rule, so the replay fails
   while the bug is there. A finding's replay goes in `verification/findings/`, outside CI's
   suite, as F1's did.
2. Give it a control: the same steps without the trigger. The control must pass.
3. If the replay does not fail, check the model's assumptions. A remote
   change replaces the model's outstanding command. A gesture can precede
   the next decision in TLC, while the rig may refresh immediately. Record
   which events the replay actually reached.

Check every break against the documented exceptions first: a pick of kind `echo`, `outage`,
`crash`, `seed` or `inflight` can be written over on purpose, and each has a pinned test.
Never weaken a rule, a bound or a test to make a check pass. When the promise changes on
purpose, change the rule, the docs and the tests together, and say so in the PR.

## Findings

F1 reproduced a false hold when a slow head reported an earlier command.
Ordinary local boost now waits for the pending speed. MXZ keeps both
echo baselines even after confirmation, so a remote pick matching
either can look like an echo. Check the exceptions in `docs/formal/README.md`.

## Scope and bounds

The model uses one room, cooling readings, three rungs, a ceiling at the second
rung and no passing time. The recorded TLC counts in `docs/formal/README.md`
are 145,949 distinct states for `ci-fan`, 287,947 for `ci-fan-crash` and
395,664 for `ci-fan-lag`. Use the integration tests for cloud pacing and
the real timeout. For explicit thermostat requests also run
`tests/test_explicit_fan_pick.py`. On a head with Auto, check that MXZ sets
the hold before it sends a fixed speed and releases it when you choose Auto.
`FanReports` keeps the speeds that may arrive first. On a head without Auto,
check that MXZ sends the speed without setting a hold and that the Fan auto
switch stays unavailable. These checks use simulated heads.

Keep this in step with the code with `/maintain-formal-verification-skill`.
