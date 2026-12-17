# Formal checks of the coordinator

Three checks of one set of rules: the coordinator's mode arbitration, the hold between mode
changes (dwell, anti-flip), the door/window pause, the manual fan hold, restart continuity, the
apply as separate steps, and changes made at a head.

| File | What it is |
| --- | --- |
| [STATECHART.md](STATECHART.md) | The machine as a chart, each transition mapped to its code. |
| [tla/MXZCoordinator.tla](tla/MXZCoordinator.tla) | The same machine in TLA+. TLC checks every order of steps at small bounds. |
| `tests/test_properties_*.py` | Hypothesis properties on the real integration, in the normal suite on every lane. |
| [PARKED-FINDINGS.md](PARKED-FINDINGS.md) | What these checks found, and the accepted exception on cloud heads. |
| [charts/](charts) | The user flows as the pstack `/statechart` skill draws them from the spec, cut small enough to draw whole. [STATECHART.md](STATECHART.md#user-flows-drawn-from-the-model) shows them. |
| `tools/formal_area.py` | One subsystem's checks as one command: the fan hold, the door/window pause, changes made at a head, and the mode's record with each head's command. |
| `.claude/skills/verify-mxz-fan-hold/`, `verify-mxz-door-window/`, `verify-mxz-head-changes/`, `verify-mxz-mode-record/` | One skill per subsystem: when to run its check, what it covers at which commit, and how to tell a real bug from a modeling error. |
| [../STATE-MACHINES.md](../STATE-MACHINES.md) | Every state machine in the integration, explicit or implicit, with the invalid states found and where each is held. This folder is its formal part. |

The model finds orderings nobody thought to test, and the properties check that the code
itself does what the model says. A pass covers the model at these bounds and the examples
drawn. It doesn't cover the whole integration, and nothing here is a hardware result.

`verification/modehold/` and `.claude/skills/verify-mxz-formal/` go deeper on one part:
hands-off votes, wall-clock steps across restarts, the select's restore data, and the wait
clock of finish-first (a running room keeps the mode until it reaches its target, for at most
Longest wait for a running room: `FinishKept`, `WaitCapped`). They stay as they are, and this
model doesn't repeat them.

## The rules

| Rule | TLC invariant | Hypothesis properties on the real code |
| --- | --- | --- |
| A manual fan choice is never written over, apart from the exceptions below. | `ManualFanKept` | `test_a_pick_is_never_written_over_until_it_is_handed_back`, `test_a_cloud_heads_pick_is_never_written_over`, `test_a_lagging_heads_pick_of_a_speed_mxz_never_wrote_is_held`, `test_a_pick_on_a_head_with_its_own_speeds_is_never_written_over` |
| A manual fan choice shows as a hold, across every start. | `ManualFanShown` | `test_a_pick_is_never_written_over_until_it_is_handed_back`, `test_a_start_changes_nothing_anyone_can_see` |
| MXZ doesn't hold a speed nobody touched, with a head up to one write behind. | `NoFalseHold` | `test_a_slow_heads_own_echo_is_not_a_hold_one_write_behind`, `test_a_pick_on_a_head_with_its_own_speeds_is_never_written_over` (a head that lists fewer or numbered speeds, across starts) |
| Nor with a head further behind, including at a start's first read, whether it jumps to the latest write or shows each in order (F1). [The limits](PARKED-FINDINGS.md#f1-limits) are out of order, past the memory's bound, and one moment for a start. | `NoFalseHoldTwoBehind`, in `ci-fan-lag`, for a head that jumps only | `test_no_person_no_hold_however_far_a_head_lags`, `test_no_person_no_hold_when_a_head_jumps_to_its_latest_write`, `test_no_person_no_hold_when_a_head_reports_every_write_in_order` |
| No mode flip inside the hold, across any start. | `NoFlipInDwell` | `test_no_flip_inside_the_hold_and_no_wait_after_it`, `test_arbitrate_never_changes_the_mode_while_the_hold_holds` |
| With the hold over and only the other mode calling, the mode changes, unless a room's run in the mode is under way (finish-first). | `NoExtraWait` | `test_no_flip_inside_the_hold_and_no_wait_after_it` |
| A start neither restarts the hold nor forgets it. | `HoldClockKept` | `test_no_flip_inside_the_hold_and_no_wait_after_it`, `test_a_start_keeps_what_is_left_of_the_hold_and_never_more`, `test_no_stored_change_holds_nothing` |
| A start restores what was stored: the mode, the hold, the door/window state and an override. | `RestartRestores` | `test_a_start_changes_nothing_anyone_can_see`, `test_a_start_resumes_the_recorded_mode`, `test_any_stored_record_loads_as_a_readable_record` |
| After a decision no head runs against the shared mode. A run keeps Resting mode waiting. | `HeadsFollowMode` | `test_no_flip_inside_the_hold_and_no_wait_after_it`, `test_a_run_in_the_shared_mode_keeps_it_from_resting_mode` |
| Leave the head on at target (beta, opt-in per room): a room is left alone only in the mode the decision picks, with no call and no run, and only after its own run ends there or a start finds its head on in the shared mode, so MXZ never turns a parked head on to idle it. (In the code, a person turning a parked head on in the shared mode also leaves it alone; the spec does not take that step, below.) A flip that takes a left-alone head out of its mode starts the hold, even one only hands-off votes asked for, and so does one in the first decision after a start that parks a head the start found on in the old mode with no run. With no room flagged, the option's inputs decide nothing. | `AloneInSharedMode`, `AloneHasNoCall` and `NoWakeToIdle`, in `ci-leave`. `verification/modehold/` checks them too (`ci-leave`, `ci-leave-votes`, `ci-leave-openings`), with `ReversalStamped` for the votes-only flip, since this spec has no hands-off votes | `test_with_no_room_flagged_the_leave_alone_inputs_decide_nothing`, `test_with_no_room_flagged_decide_matches_the_recorded_parity_cases`; the rules on the real planner in `tests/test_leave_alone_plan.py` |
| Leave the head on at target never parks a running head of a room it leaves on (#198, #199): MXZ sends no off and no idle-action park to that head while the room calls in the head's mode or is left alone at its target, unless a person asked (the Coordinator or the room turned off) or a safety rule acts (a reading lost past the 90 s hold that resets after 10 continuous seconds of valid readings, a freeze floor or overheat ceiling, an overrun). In the code the delivery queue asks `never_off.NeverOff` about every call as it goes out and refuses such a park; the model's ghost reads the head and the decided mode, as the guard does: a head showing the decided mode must not be parked while its room calls or runs in that mode, or has no call and no run and was left alone (in that mode, or in the old one with its head pressed into the new one before a switch), ends its run in that decision or has its restart seed read, whatever the decision made of it. The model's decision follows the planner's rule at a switch for those three (a parked head a person turned on, which the code leaves on at a switch with Accept changes made at the head on, is not taken in the model). L4 drops an existing choice. L5 recognizes the restart seed but sends a park. L6 parks a head already running the new call because the previous run went the other way. L7 drops the restart seed itself. L8 parks a head left on in the old mode that already shows the new one at a switch. L9 parks a head whose run ends at a switch with the head already in the new mode. A pick on the shared-mode select with the option is not checked here (`ci-leave` has `WithSelect = FALSE`, and the spec does not track the mode the heads were planned in, `planner.planned_mode`); the tests named beside this row check it on the real integration. | `NoOffWhileLeftOn`, in `ci-leave` | `test_a_room_left_on_is_parked_only_when_a_person_asks_or_a_safety_rule_acts`; the guard's own tests and the #198 and #199 sequences in `tests/test_never_off.py` |
| A window pause stops the head, writes it no fan, and its call counts for nothing. | `PauseStopsHead` | `test_a_pause_stops_the_head_and_a_takeover_holds_until_the_window_closes`, `test_a_paused_room_never_keeps_or_turns_the_shared_mode`, `test_the_delays_decide_a_pause_and_a_resume`, `test_only_a_running_delay_has_a_wakeup`, `test_only_on_and_off_are_readings`, `test_no_reading_never_starts_a_pause_and_never_ends_one` |
| A person's override holds until the window reads closed. | `OverrideHolds` | `test_a_pause_stops_the_head_and_a_takeover_holds_until_the_window_closes`, `test_an_override_is_never_paused_and_a_closed_reading_ends_it` |
| A head is never sent a direction the record doesn't hold, so a head's error, a new input or a reload can't leave the record behind. | `RecordLeadsHeads`, in `ci-apply` | `test_a_head_is_sent_a_new_mode_only_once_it_is_the_recorded_mode`, `test_a_head_that_raises_during_a_mode_change_doesnt_undo_the_change` in `tests/test_head_fault.py` |
| A change made at a head is never MXZ's own write: the target never takes a value only MXZ put on the head, apart from the open findings below. | `OwnWriteNeverAdopted`, in `ci-adopt` and `ci-adopt-restart` | `test_no_person_no_adoption_however_a_head_lags`, `test_every_report_of_a_head_showing_writes_in_order_reads_as_own` in `tests/test_accept_head_changes.py` |
| A reload or a restart keeps MXZ's record of its writes (the room state store), so a write from before it is never adopted, inside startup quiet or after it (SM-1). | `StartWriteNeverAdopted`, in `ci-adopt` and `ci-adopt-restart` | `test_the_memory_rides_a_reload_with_the_head_still_behind`, `test_a_late_own_write_inside_startup_quiet_is_not_adopted`, `test_a_pre_restart_write_shown_late_is_not_adopted` |
| MXZ doesn't write a head's setpoint while a change made there holds. | `HoldBlocksWrite`, in `ci-adopt` | `test_a_change_must_hold_and_isnt_overwritten_while_it_does`, `test_a_press_while_mxzs_command_waits_for_the_head_is_adopted` |
| A write still queued at a head stays in the memory, each copy of a rewrite too, so it is never adopted when it lands, unless a person has pressed a value MXZ still had queued (SM-10, the part a report can tell apart). On main a call the head refused counts no copy. In `ci-adopt-giveup`, an ESPHome head, a write that went out keeps its copy until its value's echo wait ends, a parked write's the guard stopped waiting for included (SM-11 path (i)), and no report passes it before then, so a press of a value whose write was refused or lost passes no write still queued (SM-11 path (ii), [PARKED-FINDINGS.md](PARKED-FINDINGS.md#sm-11-a-write-mxz-took-back-or-a-press-of-a-value-it-no-longer-has-queued)). | `QueuedWriteKept`, in `ci-adopt`, `ci-adopt-restart` and `ci-adopt-giveup`; `QueuedWriteKeptOnAPressOfAnUnqueuedWrite`, the same rule under SM-11 path (ii)'s name, in `ci-adopt-giveup` | `test_a_rewrite_still_queued_is_not_adopted_over_a_later_press`, `test_no_write_still_queued_is_forgotten_but_by_a_press_of_its_value`; a refused call: `test_a_refused_write_leaves_no_copy_to_take_a_later_press`; on an ESPHome head: `test_a_parked_write_still_queued_when_mxz_runs_the_head_at_its_value_is_not_adopted_later`, `test_a_parked_write_given_up_at_a_dropout_keeps_its_copy_until_it_can_no_longer_land`, `test_a_press_of_a_refused_value_is_a_persons_and_passes_no_write_still_queued`, `test_a_press_of_a_lost_value_within_its_echo_wait_passes_no_write_still_queued` |
| A setpoint MXZ forgot is never adopted when a write of it lands. On a head MXZ parks with a setpoint, MXZ takes back a value's copies and forgets it only once its echo wait has ended, `ECHO_TIMEOUT` after MXZ last sent it (after the start, for one sent before it): by then a write the head will still show has shown, the guard's own assumption for an ignored write. | `ForgottenWriteNeverAdopted`, in `ci-adopt-giveup` | `test_a_value_written_again_inside_its_window_is_given_a_new_window` in `tests/test_parked_setpoint.py`; `test_a_value_is_due_echo_timeout_after_mxz_last_sent_it`, `test_a_value_written_again_is_timed_from_the_later_write` in `tests/test_parked_setpoint_logic.py` |
| Once a value's echo wait has ended, a person's press of it is a press, across reloads and restarts: MXZ's memory no longer reads it as MXZ's own, whatever later look comes first (the guard has a wakeup for it). The value the head last showed (the memory's first entry) is never forgotten, and a press back to it is no change, as on main; a write MXZ made into an empty memory while the head showed no setpoint is no such value, and is forgotten. A value kept from before a reload or restart is timed from the start; a press inside the echo wait still reads as MXZ's write, as a press of any write still on its way does (SM-10 (b)). | `GivenUpPressIsAPerson`, in `ci-adopt-giveup` | `test_a_press_at_the_value_a_head_never_showed_is_adopted`, `test_a_press_at_the_value_a_head_woke_before_showing_is_adopted`, `test_a_press_at_a_refused_value_after_a_reload_inside_its_late_window_is_adopted`, `test_a_refused_run_setpoint_on_a_head_mxz_parks_is_forgotten_too`, `test_a_setpoint_a_running_head_refused_is_forgotten_a_minute_after_it_was_sent`, `test_an_ignored_parked_write_is_given_up_when_the_target_comes_back_to_what_the_head_shows`, `test_a_refused_parked_value_from_before_a_reload_is_forgotten_with_no_park_since`, `test_a_lost_parked_value_kept_across_a_reload_leaves_the_store_a_minute_after_the_start` |
| A setpoint call an ESPHome head refused leaves no copy in MXZ's write memory, at no time and across every start: main's store rule. | `RefusedLeavesNoCopy`, in `ci-adopt-giveup` | `test_a_running_setpoint_refused_before_a_reload_leaves_no_copy_and_a_later_press_of_it_is_adopted`, `test_a_head_that_refuses_every_running_setpoint_counts_no_copy_of_it`, `test_a_refused_parked_value_is_not_in_the_store_after_a_reload_with_no_park` |
| A press of a value whose only write an ESPHome head refused is a person's at once: the call never went out, so the press is never read as that write landing. | `RefusedPressIsAPerson`, in `ci-adopt-giveup` | `test_a_press_of_a_refused_value_is_a_persons_and_passes_no_write_still_queued`, `test_a_press_at_a_refused_value_inside_its_echo_wait_is_a_persons`, `test_a_running_setpoint_refused_and_left_before_a_reload_is_forgotten_and_a_press_of_it_adopted` |
| A look forgets every value whose echo wait has ended, every entry of it but the one the head last showed, so none is left to take a press after a reload or to pile up. | `LookForgetsEveryDueValue`, in `ci-adopt-giveup` | `test_an_expired_write_of_the_shown_value_leaves_no_second_entry_to_take_a_press_after_a_reload`, `test_ignored_writes_followed_by_a_run_at_the_shown_value_leave_one_entry_however_often`; `test_a_forgotten_value_leaves_no_entry_but_the_first_even_when_the_head_shows_it` in `tests/test_head_writes.py` |
| A write MXZ made into an empty memory while the head showed no setpoint is never kept as what the head showed: refused, it leaves nothing, and once its echo wait has ended it is forgotten, unless the head, as MXZ had read it, shows it. | `UnshownWriteNotKeptAsShown`, in `ci-adopt-giveup` | `test_a_refused_first_write_while_the_head_shows_no_setpoint_leaves_no_entry`, `test_a_lost_first_write_while_the_head_shows_no_setpoint_is_forgotten_after_its_echo_wait`, `test_a_lost_first_write_kept_across_a_reload_is_forgotten_a_minute_after_the_start`, `test_a_press_read_before_the_wakeup_after_a_lost_first_write_is_adopted`; `test_a_withdrawn_first_write_the_head_never_showed_leaves_nothing`, `test_an_expired_first_write_the_head_never_showed_is_forgotten` in `tests/test_head_writes.py` |
| The value the head showed is first in the parked setpoint's memory with no copy, and MXZ's writes of it follow it, so a first entry that counts a copy is always a write the head never showed: a write of the shown value while the head shows none, and a report of a value with copies still to come, keep the two apart. | `CopiedFirstIsUnshown`, in `ci-adopt-giveup` | `test_a_report_on_the_head_grid_counts_off_a_write_of_the_shown_value_after_it`, `test_a_write_into_an_empty_memory_while_the_head_shows_nothing_is_recorded_behind_a_blank_entry`, `test_a_write_of_the_shown_value_while_the_head_shows_none_follows_the_shown_entry`, `test_a_report_of_the_shown_value_counts_off_one_copy_of_the_write_after_it`, `test_a_value_the_head_shows_goes_first_with_no_copy_and_its_writes_still_to_come_after_it`, `test_any_other_memory_merges_a_write_of_the_shown_value_as_on_main` in `tests/test_head_writes.py` |
| A refusal or an echo wait's end never forgets the value the head showed, also while the head shows no setpoint (a head parked off that blanks it, or one gone unknown) and across a reload: a plain turn-on at the head's old setpoint is no change, as on main. | `ShownValueNeverForgotten`, in `ci-adopt-giveup` | `test_a_write_that_landed_while_mxz_reloaded_is_kept_as_shown_after_its_echo_wait`, `test_a_record_main_saved_of_a_shown_setpoint_with_a_write_of_it_to_come_is_read_as_main_wrote_it`, `test_a_setpoint_the_head_showed_is_kept_when_a_heat_call_at_it_fails_while_it_shows_none`, `test_a_setpoint_the_head_showed_is_kept_across_a_reload_when_a_lost_heat_at_it_ends_after`, `test_a_setpoint_the_head_showed_after_a_lost_then_landed_heat_is_kept`, `test_a_heat_call_refused_while_the_head_is_unknown_keeps_the_setpoint_it_showed` |

## Documented exceptions

Each is explicit, not a gap. In the spec, a pick's `pickKind` names which of these covers
it, and only a `strict` pick is bound with no exception. In the tests, each exception is
pinned by a passing test that fails if the behavior changes. They aren't xfails because
`tools/pytest_phases.py`, which every CI suite pass runs under, fails a run on any xfail.
[The cloud1104 parked list](#where-the-known-items-came-from) is where the first was found.

| Exception | Spec | Pinned by |
| --- | --- | --- |
| **A pick at the head's remote of a remembered speed reads as MXZ's echo**, and boost writes over it. This is a change with no known sender: the head's report is all MXZ has, and a wall remote can produce the same report as a late write of MXZ's. A speed asked for on the room's thermostat (`climate.set_fan_mode`) is not covered by this exception: the request says who chose it, so it is held whatever MXZ remembers writing (`fan_latch.fan_pick`, `tests/test_explicit_fan_pick.py`). It's found on cloud heads and shared with local ones. The memory is the last two distinct speeds in `FanEcho.last` and `FanEcho.prior`, which also takes in a speed that was held or handed back: hold low, hand it back from the remote, pick low again with nothing written between, and it isn't held. The same goes for the older writes in `FanEcho.older` that a head's reports haven't passed yet (F1's cost): a pick of one of those reads as an echo too. That can outlast the lag by one such pick, when a head jumps to the last of two writes of a speed. The first write after a start can also read the speed before the last write that way. | `pickKind = "echo"`; reachable by `NeverKnownExceptionLosesAPick` | `test_the_exception_is_exactly_the_last_two`, `test_the_exception_can_lose_the_pick`, `test_the_exception_on_a_cloud_head`, `test_a_head_caught_up_reads_an_older_write_as_a_pick`, `test_a_prompt_heads_passed_speed_holds_during_the_next_writes_window`, `test_a_head_that_only_reports_the_repeat_costs_one_pick_at_most` and `test_known_cost_the_first_write_after_a_start_can_read_one_speed_more` in `tests/test_fan_lag_memory.py` |
| **On a cloud head, a re-pick at the head of the speed MXZ just wrote can't be told from its own write**, and boost's next step writes over it. A speed asked for on the room's thermostat is held (the row above). Accepted: see [PARKED-FINDINGS.md](PARKED-FINDINGS.md). | Not a step of the machine | `test_a_cloud_re_pick_of_the_speed_just_written_is_overwritten` in `tests/test_cloud_heads.py` |
| **Picking the speed already showing, at the head's remote, can't be read.** Nothing changes for MXZ to see. Asked for on the room's thermostat, it is held (`test_a_speed_asked_for_on_the_thermostat_holds_from_any_automatic_speed` in `tests/test_explicit_fan_pick.py`). | Not a step of the machine | `test_picking_the_speed_already_showing_is_invisible` in `tests/test_drive.py` |
| **A pick MXZ hasn't read before a stop, or made while it is down**, can read as its own speed where the token could be ours. `fan_latch.reconcile_restored_hold` documents it. | `pickKind = "outage"` | `test_s6_gesture_during_outage_not_held_before` in `tests/test_fan_hold_restore.py` |
| **A crash can lose a hold** only while its write is on its way to disk. The hold and its echo memory are in the room state store, written at once on every change (`room_state.py`; before it they rode restore data, written at a stop and every 15 minutes). The spec keeps the step that lets the saved record lag (`Dump`), so it checks the wider case. After such a crash, the switch's docstring's remembered-token edge applies. Most other speeds still hold, conservatively. | `pickKind = "crash"` | The spec's `ci-fan-crash`; a crash right after a pick or a Fan auto gesture keeps it: `test_a_crash_right_after_a_change_keeps_it[fan_hold]` and `test_a_crash_right_after_a_fan_auto_gesture_keeps_it` in `tests/test_room_state.py` |
| **A hold seeded with no memory can be adopted** if it is a rung the ladder would stay on. `fan_latch.seed_matches_boost` accepts this. | `pickKind = "seed"` | `test_restart_adopts_a_rung_held_by_hysteresis` in `tests/test_drive.py` |
| **A start can hold a speed nobody touched**: `fan_latch.reconcile_restored_hold`'s conservative false hold. A speed boost could never have written holds, even right after a hand-back. | `NoFalseHold` counts live reads only | `test_s11b_not_held_seed_above_boost_ceiling` in `tests/test_fan_hold_restore.py` |
| **A write already sent can land after a Fan auto gesture.** MXZ writes nothing after the gesture, but a head still applying the earlier write can report it next. | `pickKind = "inflight"`; `gesture` | The spec's `ci-fan-lag` |
| **A press back to a setpoint MXZ wrote again while its head lagged reads as MXZ's write once.** The memory keeps each copy of a rewrite until a report shows it, and a copy that lands while the head already shows the value shows nothing. After a person's press of another value is adopted, a press back to the rewritten one reads as that copy: the head goes back to the room's target, and once it shows that write, a press of the value is a press. A rewrite of the value the head shows counts a copy too when a value remembered before it still counts one, that is, another write of MXZ's still to come before it (the shape-B fix). If the head showed that value from the write before, a person's later press of it reads as MXZ's once (accepted under the overnight release mandate, Nov 17, 2026; shown on `HeadWriteMemory` alone). After a restart the copy before it can also be a write the head took while MXZ was down, since nothing reconciles the restored memory with what the head shows. A rewrite of the shown value counts no copy when that value is the last one remembered and nothing before it counts a copy, so an older shown value that a restart keeps in the memory adds none (review 6 of smfix1111). Two copies of the mode queued across a restart take a press back once the same way. | Each memory entry's copies, `n` | `test_a_press_back_to_a_rewritten_value_reads_as_mxzs_once`, `test_known_cost_a_rewrite_of_the_shown_value_behind_another_write_takes_a_press_back_once`, `test_known_cost_after_a_restart_a_rewrite_behind_a_write_shown_while_mxz_was_down_counts_a_copy` and `test_known_cost_two_copies_of_the_mode_across_a_restart_take_a_press_back_once` in `tests/test_accept_head_changes.py`; the restart case that counts none: `test_after_a_restart_a_rewrite_of_the_shown_mode_takes_no_later_press` |
| **A press, at the remote, of a value MXZ still has queued at a head that shows writes late** can drop that write from the memory, and when it lands after the person's next press it is adopted over it (SM-10 paths (b) and (c); an accepted known cost, the owner's decision of Nov 17, 2026). The reports are the same as in `test_up_and_back_are_both_adopted` and `test_a_press_of_a_write_the_head_has_passed_is_adopted`, where the press must be adopted, so no rule that reads only reports can give both answers. A write of the value the head already shows, still queued and landing after a press, is adopted the same way, and can pass the writes queued after it or use up a later queued write's copy (shape A, accepted under the overnight release mandate, Nov 17, 2026). Whether a real head queues commands like this is unknown; a hardware check on Mitsubishi heads is needed before a stable release. | `QueuedWriteNeverAdopted` breaks; it is not checked, and `QueuedWriteKept` is | `test_known_cost_a_press_of_the_queued_value_at_a_lagging_head_reads_as_mxzs`, `test_known_cost_a_press_of_an_older_queued_value_reads_as_mxzs`, `test_known_cost_a_write_of_the_shown_value_landing_after_a_press_is_adopted`, `test_known_cost_a_late_write_of_the_shown_value_passes_the_writes_queued_after_it` and `test_known_cost_a_late_write_of_the_shown_value_uses_up_the_later_writes_copy` in `tests/test_accept_head_changes.py` |
| **A change on the head during the close delay** lasts one compute: the window has already closed, so the room goes on closing. It's chart transition W8. | Reachable in `ci-window` | `OverrideHolds` binds only while the window isn't closed |
| **A head that refuses its command keeps its old mode** while the others run the new one, until it takes a retry at a later update (SM-5). Sending parks before runs would be a change to the delivery queue. | `refused`; `HeadsFollowMode` and `PauseStopsHead` leave a refused head out; reachable by `NeverRefused` in `ci-apply` | `test_a_head_that_raises_during_a_mode_change_doesnt_undo_the_change` |
| **A fixed standby park sends every head to the park mode**, a paused one included. `PauseStopsHead` holds because standby is outside the model. | Not a step of the machine | `docs/FEATURES.md`, standby hold |

### Where the known items came from

The first exception in the table was found by the cloud head review and parked outside this
repository for a product decision, with two more that have since been fixed: stored targets
across a unit switch, and a live unit switch. `test_a_target_is_converted_on_a_unit_switch`
and `test_a_live_unit_switch_reloads_with_a_held_fan_and_the_hold_kept` hold those now.

F1, a slow head read as a person's pick, is fixed for a head that shows its writes in order or
jumps to the latest, and is described in [PARKED-FINDINGS.md](PARKED-FINDINGS.md). SM-11, which
`ci-adopt-giveup` found once it had refused calls and given-up writes, replays through the
integration on invented heads. Path (i) is fixed since fix round 8, path (ii) since fix round 9,
and both are checked. Nothing else is open beyond the limits listed there.

## What is modeled, and what isn't

**A second writer, in `ci-adopt` and `ci-adopt-restart` for room 1's setpoint.** A person's
change at a head adopted by its room (`coordinator.py` `_head_adoption`, Accept changes made at
the head) writes the room's target. Its rule, that a report MXZ's own writes can explain is never
a person, is the fan memory's rule for a head's mode and setpoints (`logic.py`
`HeadWriteMemory`). The model has room 1's target, the setpoint its head shows, the writes a
lagging head hasn't shown yet in order, the memory as `HeadWriteMemory` keeps it, the hold, startup
quiet, a reload and a process start. Each queued write carries a ghost kind saying how it left the
memory, if it did, so the strict rule is checked and each way past it is a rule of its own:
SM-1 (a process start, fixed: the room state store keeps the memory) and SM-10 (a person's press of a value MXZ still has queued, after which
`HeadWriteMemory.caught_up` or `HeadWriteMemory.seen` can drop a queued write: an accepted known
cost, so its strict rule `QueuedWriteNeverAdopted` is not checked). The memory counts
each value's copies, so a rewrite is not a way past it (`QueuedWriteKept`). The enable (on and off at the head), the heat/cool choice and every gate
but startup quiet are not in it; the tests in `tests/test_accept_head_changes.py` hold those.
[STATECHART.md](STATECHART.md#changes-made-at-a-head) charts it.

**An ESPHome head, which MXZ parks with a setpoint, in `ci-adopt-giveup`.** The same machine with
process starts and reloads, plus `WithGiveUp` (a definition the config overrides, so `ci-adopt`
and `ci-adopt-restart` are the machine they were). A setpoint write is taken, refused or lost. A
refused call never went out (Home Assistant's ESPHome integration raises only before it writes
the command to the device), so its setpoint leaves nothing in the memory (`HeadDrivers.unsent`,
`HeadWriteMemory.withdrawn`). A lost write went out with no error and the head never shows it
(a write it ignores, or one cancelled before it was sent): its copy stays. A parked write the
guard stops waiting for changes nothing in the memory either, so it has no step of its own. Each
value has an echo wait, from MXZ's last write of it (from the start, for one kept from before
it) to `ECHO_TIMEOUT` later. Its end is a step (`LateEnds`) that TLC takes only once no write of
the value is still queued: that is the timing assumption, the same one the guard makes for an
ignored write. A look at the head then takes back each such value's copies and forgets it unless
the head shows it (`heads._look`, `ParkedSetpointGuard.lapsed`, `head_writes.writes_expired`). A
report is looked at before it is read and a write before it is remembered, and the guard has a
wakeup of its own at each echo wait's end (`ParkLook` in the model, `heads._on_parked_due` in the
code). A report never passes a write that still counts a copy and whose echo wait has not ended:
it may be a person's press of a value whose write was lost, with that write still on its way.
The reported value goes first, its copy uncounted, and the writes from that one on stay in their
order (`HeadWriteMemory.caught_up` with `ParkedSetpointGuard.landing`). A start clears every echo
wait the model has ended, and the guard looks at the head at once (`HeadDrivers.start`), so the
waits run from the start whatever the head shows or its room does. A refused call leaves its
value's echo wait as it was (`ParkedSetpointGuard.unsent`); how long a wait lasts is timing, so
that a refused retry never makes an earlier lost write of the value wait longer is checked by
`test_a_refused_retry_does_not_restart_the_echo_wait_of_a_lost_write_of_its_value` and the unit
tests beside it, not by TLC. The head may also show no setpoint until its first report
(`NoSp`: an ESPHome head before its first climate state, or one that blanks it while off). A
write into an empty memory then sits first, where it stands for no value the head showed:
refused, it is withdrawn, and once its echo wait has ended it is forgotten, unless the head, as
MXZ has read it, shows it. For the look a report makes, that is the state before the report,
which may itself be a person's press of the value. The head can also go blank after it has
shown a setpoint (`HeadBlanks`, with nothing of MXZ's still on its way). The parked setpoint's
memory keeps the value the head showed first with no copy and MXZ's writes of it after it
(`HeadWriteMemory` `apart`), so a refusal or an echo wait's end that takes such a write back
never takes what the head showed (`ShownValueNeverForgotten`, `CopiedFirstIsUnshown`). The
oldest write still queued may also land while MXZ is reloading or restarting, with no report
read (`Start`'s `landed`); the start then looks at the head (`StartLook`: a report that moved
nothing, with no echo wait ended, as the code's `MXZCoordinator._head_writes_started`), so a
write the head shows is what it showed, not a write it never showed (mutant A23, a start that
does not look, breaks `ShownValueNeverForgotten`). The model's setpoints are whole numbers on
one grid, so a write a head shows as another number on its own grid (70 °F as 69.8) is checked
by the tests, not by TLC, and so is how the code stores a first write the head never showed
(behind a blank entry) and reads a record main saved; the model starts from this version's
records. The
model keeps no ghost value that no rule can read: `shownKind` is "person" while no hold counts
(only a firing hold reads it, and only a report arms one), `adopted` drops "echo" and "seen"
once `pressedQueued` holds (only `QueuedWriteKept` reads them), and the two press goals'
ghosts are pulses, cleared by every other step. The model writes only while the memory
holds at most `QueueMax + 1` entries. Without `WithGiveUp` no write is ever enabled with more,
so the bound cuts nothing there, and the code's bound of 26 entries is never near. The checks
cover the memory rule, not which heads the code parks: in the code this runs on every local
ESPHome head, from MXZ's start (`ParkedSetpointGuard.watch`), and a refused setpoint leaves
nothing only on such a head (a refused mode or Heat to / Cool to pair keeps main's rule).

**The apply as steps, in `ci-apply`.** With `WithSplit`, a Decide is the compute and the mode's
record (`_write_back_mode` runs with the heads' commands queued and none run yet), and each head's
command is a later step that can be refused. Readings, picks, reloads and restarts land between
them. An apply counts as a decision only if nothing came in since.

**Leave the head on at target, in `ci-leave`.** With `WithLeave` every room has the option. A
room left alone keeps its head in the shared mode with no call and no run; a pause, a flip, a call,
a run or a person's fan_only takes it out, and after a park it waits for its next run to end. A
flip does not take out a room whose head already shows the new mode (a person pressed it there):
it is left alone in the new mode, and so is a room whose run ends, or whose restart seed is read,
in the decision that flips, with its head already in the new mode. A
start forgets the state, and its seed reads a left-on head as running or idling. `parked` is a
ghost of MXZ's last command to each head, set back by a person turning the head on. The idle
action here is fan_only, so a person's fan_only that the plan keeps is the park itself.

**In the spec.** Rooms in priority order, enabled, with the default drift and threshold.
Each room's reading as one of six positions, its engage latch, and its head's mode. The
shared mode, Resting mode, the hold and its record. Room 1's door/window state, delays,
override and store. Room 1's fan: reported speed, command memory with its older writes, ladder index, latch,
pending restore, restore data, and a head that reports late. A person's pick of the mode,
the fan and the head's mode. The Fan auto and Window Override switches. Reload, restart with
the fan touched during the outage, and crash. Finish-first: a room whose run held the shared
mode going into a decision and still holds it keeps the mode against a call the other way,
unless the decision's `cut` lets the call in.

**Not in the spec.**

- Hands-off votes and wall-clock steps: `verification/modehold/` has them. There's one clock here.
- What lets a waiting call in (`planner.cut_in`): the wait cap, the distance cap and a
  heat-anyway or cool-anyway call. `cut` is a free choice at every decision here.
  `verification/modehold/` times the wait across restarts, and `tests/test_finish_first.py`
  checks all three on the real planner.
- For Leave the head on at target: hands-off votes, and so the stamp of a votes-only flip that
  takes a left-alone head out of its mode (`ReversalStamped`), are in `verification/modehold/`
  only. A target write that forgets the latch (the spec's targets never do), a lockout ending a
  run and the other idle actions are in `tests/test_leave_alone_plan.py` only.
- A person turning a parked head on in the shared mode (statechart R9). The code leaves the head
  on and the room left alone. The spec's `PersonMode` takes the same press, and its next
  `Decide` parks the head again, because a room enters left alone there only from its own run's
  end or a start's seed. `tests/test_leave_alone_plan.py` and `tests/test_leave_alone.py` cover
  the turn-on, and the code mutants C67 to C73 break it.
- °F and °C: the machine has one unit. `tests/test_unit_switch.py` and the two properties
  named above cover a switch.
- Safety priority, floors and ceilings, Comfort priority, Dry, eco, lockouts, standby, lost
  heads, sensor freshness: `tests/test_modehold_properties.py` covers the arbitration ones for one decision.
- Cloud heads' batching, write interval and confirm wait. Their latch is the same
  `fan_latch.observe_fan`, so the rule is in the model, and the properties run on a cloud head.
- Idle actions other than fan_only, the coil-dry wait, vanes, setpoints, notices, `fan_on_pending`.
- A fan speed asked for on the room's thermostat. The model's person picks at the head's remote,
  where MXZ has only the head's report to go on. The thermostat's request names the speed, so the
  code holds it with nothing inferred (`fan_latch.fan_pick`) and saves it across a start. Until
  the head shows the speed, a report that can be from before the request changes nothing: a
  write of MXZ's still on its way, its own auto among them, or what the head showed when asked
  (`fan_latch._read_pick`). An auto that is none of those was set at the head and hands the fan
  back, as it does for any hold, also on a head that refused the speed, dropped it, or jumped
  past a write so that its report of the speed reads as an earlier one.
  Which writes are still on their way is kept apart from the echo memory, which a hold, an
  adopted speed, a Fan auto gesture, a stamp of auto and a standby release each start again:
  `FanEcho.shown` is the speed the head was last seen at and `FanEcho.unshown` every write MXZ
  sent it since that its reports have not passed, and both go through each of those unchanged
  (`FanEcho.rebased`, read by `fan_latch._still_to_show`). Every record a start reads keeps
  them while a write is unshown, with a request on the thermostat or with none, for a hold
  and for a fan boost drives (`FanRecord.queue`, `fan_queue` on the Fan auto switch): the
  request can come after the start. A report that passes one of those writes changes the
  record, so `FanHold.head_reported` publishes it also where the echo memory did not change.
  Once the head has shown everything the record is the one it was before these were kept
  (`test_with_no_request_on_the_thermostat_the_record_keeps_what_the_head_has_yet_to_show`).
  The recordings in `tests/fixtures/fanhold_parity/` gained the key and the publishes of it,
  and nothing else in them changed.
  `tests/test_explicit_fan_pick.py` covers it: five automatic speeds by five asked-for speeds, a
  slow head, a head that skips a write, a refused call, a dropped call, a restart and a crash,
  and on a head that is behind on an auto MXZ sent: Fan auto turned on, a restart, a speed set
  at the remote, a hold set at the remote across a restart, a restart with boost's auto unshown
  behind a speed set at the remote and no request yet (from the room state store and from the
  Fan auto switch), and a standby hold before or after the request.
  Two properties run on the latch over drawn histories of boost writes, requests for speeds
  and Auto, late and skipped reports, speeds set at the remote, both Fan auto gestures and
  starts (a third, for the first start after an upgrade, is below). The first: nothing the head was sent ends a hold asked for on the thermostat. Its
  starts come wherever the head has got to, with a request among what it has yet to show or
  with none. After every step it also checks what MXZ keeps as unshown against the head's own
  list: MXZ's ends with everything the head has yet to show. Its speeds at the remote
  leave out a speed MXZ sent that the head has yet to show: at the remote that cannot be told
  from the head showing the write. The second: where the head was sent no auto, auto at its
  remote always hands the fan back.
  Two costs are documented. While the memory still holds an auto from before the request (one
  the head has not passed, or has passed in a report MXZ's memory could not place: a report
  that reads as an earlier write of the same speed, `FanEcho.caught_up`), auto at that head's
  remote cannot be told from it and does not hand the fan back; Auto on the thermostat and
  the Fan auto switch do
  (`test_known_cost_auto_at_the_remote_is_not_read_while_an_earlier_auto_can_be_the_report`).
  And an Auto asked for while the head already shows auto is a write no report can show
  arriving, so it stays one of those autos until the head shows a later write of MXZ's
  (`test_known_cost_an_auto_asked_for_at_auto_stays_still_to_come_until_a_later_write_shows`).
  A start reads what the head has yet to show from the record, never from the echo memory,
  which keeps no write of MXZ's for a hold set at the remote, keeps a write sent twice once,
  and does not say which of two autos the head had got to
  (`test_a_start_keeps_every_unshown_write_that_no_request_is_behind`, those three cases, each
  beside the same history with no start). A stop that saved nothing (a crash, a power cut) is
  read from the last record saved, as for everything else MXZ keeps.
  The first start after an upgrade reads records written before `fan_queue` existed. A
  record with no list means "nothing unshown" only where the room state store says its
  release kept lists (`fan_queues` at the store's top, `SavedState.fan_queues`); a store
  without that word, or no store, is an earlier release's, and so is the Fan auto switch's
  restore data beside it. Such a record's hold and echo memory are read as the earlier
  release read them. For a speed asked for after that start the head is taken to be one
  write behind at the most, a write that is not known: the list starts with a place for it
  (`null`, `fan_latch.QUEUE_NOT_KEPT`), which is read as an auto that may still come, so
  the head's late report of an auto MXZ sent before the upgrade does not end the hold. The
  earlier release kept the speed in that history by holding it again when the head showed
  it. The place rides every record until the head shows a write sent since the start; that
  report may be of the write not known, so it passes that place and no other write
  (`FanEcho.unshown_at`).
  `test_a_speed_asked_for_after_the_upgrade_start_is_held_as_the_earlier_release_held_it`
  runs the review's history with no start, a start, and an upgrade start read from the store
  and the switch, the switch alone, and no store, with a speed set at the remote and without;
  `test_what_an_upgrade_start_does_not_know_is_kept_across_the_next_start` and
  `test_once_the_head_shows_a_write_sent_since_the_upgrade_start_auto_at_the_remote_is_read`
  bound it on both sides. A third property,
  `test_nothing_a_head_was_sent_ends_a_hold_after_an_upgrade_start`, draws what the earlier
  release did before the upgrade (boost, the remote, the Fan auto switch), a head none or one
  write behind at the stop, and anything after.
  A head can be further behind than that at the upgrade stop, and the earlier release's
  record does not say how far: its echo memory forgets writes at a hold or a Fan auto on,
  and any report can be an earlier write of the same speed, so no report proves that
  nothing from before the upgrade is still to come. What bounds it is the lag every other
  echo rule already assumes: a head is never more writes behind than MXZ remembers
  (`FAN_OLDER_WRITES + 2`, 22 writes, F1's bound), so once MXZ has sent the head those 22
  writes since the upgrade start, every write from before it is behind the head. Until then
  (`FanEcho.legacy`, a count of `UPGRADE_WRITES`, 22, less each write sent), an `auto` that
  releases a speed waiting on the thermostat starts the echo memory again at `auto`
  (`_read_pick`), so the head's later report of the asked speed is held as the earlier
  release held it. A person's `auto` there cannot be told from the earlier release's, and is
  read the same way: the earlier release ends that history held too
  (`test_auto_at_the_remote_and_the_late_report_of_the_asked_speed_after_a_start`,
  `test_once_the_head_shows_a_write_sent_since_the_upgrade_start_auto_at_the_remote_is_read`).
  The count rides every record (`FanRecord.upgrade`, `fan_upgrade_writes_left` on the Fan
  auto switch), so a later start reads the head as the run before it did
  (`test_a_second_start_before_the_earlier_auto_shows_keeps_the_thermostat_speed`,
  `test_a_start_after_the_head_passes_the_unknown_write_still_reads_as_the_earlier_release`),
  and it ends at the bound
  (`test_the_earlier_release_reading_lasts_until_mxz_has_sent_more_writes_than_a_head_lags`).
  `test_a_head_two_writes_behind_at_the_upgrade_stop_keeps_a_thermostat_speed`,
  `test_a_head_two_writes_behind_at_the_upgrade_stop_keeps_the_asked_speed_when_satisfied` and
  `test_a_head_two_writes_behind_at_the_upgrade_stop_still_holds_when_calling` cover a head two
  writes behind.
  Two costs are measured, not closed; both can happen only inside that upgrade window, which
  ends for good after 22 fan writes sent to that head since the upgrade start. Both were
  measured in random upgrade histories run through the earlier release's latch (`main` at
  `f0984f5`) and this one side by side. First, the reading starts the whole echo memory again,
  where the earlier release kept its own: a person's `auto` at the remote is followed by a
  hold on a speed the earlier release still read as its own in 148 of 200,000 histories with
  restarts after the upgrade and the head at most 4 writes behind at the upgrade stop (165 of
  200,000 at most 8 behind, 82 of 100,000 at most 22 behind, and 73 of 100,000 with no restart
  after the upgrade at most 4 behind). Second, a head three or more writes behind at the
  upgrade stop whose earlier writes include the asked speed and then an `auto` can settle the
  waiting speed on the earlier write; the `auto` then ends that hold and the asked speed
  arriving later is read as MXZ's own, where the earlier release held it. With restarts after
  the upgrade, that happened in 2 of 200,000 histories at most 4 writes behind (1 at the exact
  asked speed; without the earlier-release reading, 40 of 200,000, 14 exact), 4 of 200,000 at
  most 8 writes behind (1 exact), and 2 of 100,000 at most 22 writes behind (0 exact); with no
  restart after the upgrade, 0 of 100,000 (at most 4 writes behind). Once 22 fan writes have
  been sent since the upgrade start, that window is over for good and neither cost applies.
  Reading every such release the same way closes the second cost and multiplies the first
  about fivefold.
- A head working through a queue of older fan writes. The model's head reports only the latest,
  and its older writes are a set, so where the code keeps them after a report of a speed written
  twice, the model has forgotten them. And where the code's memory stays as the last write once
  a head has caught up, the model's next write puts back the speed before it, so the model's echo
  is wider there. `tests/test_fan_lag_memory.py`,
  `test_no_person_no_hold_when_a_head_reports_every_write_in_order`,
  `test_no_person_no_hold_when_a_head_jumps_to_its_latest_write` and
  `test_the_exception_is_still_the_last_two_with_a_write_in_flight` cover this.
- The delivery queue itself (`DeliveryQueue` in `delivery.py`): one apply at a time, every command of an apply
  goes before the next decision, and a later plan never supersedes a queued command. A head's
  lock, a vane cleanup, a manual gesture waiting its turn, and a head whose handler never returns
  are in `tests/test_command_delivery.py` and `tests/test_refresh_race.py`. A change made at a
  head while a command waits (SM-6) is in `tests/test_accept_head_changes.py`.
- Cloud heads' batching (SM-3 is held by `tests/test_cloud_heads.py`), the refresh debouncer
  and its follow-up, floors, Dry, seasons, standby and vanes: see
  [STATE-MACHINES.md](../STATE-MACHINES.md) section 6.3.
- The fan ladder is cut to three rungs with the ceiling at the second. The rungs stand for one head's
  own ladder (`fan_ladder.FanLadder`, #184): the speeds of that head boost may write, slowest first,
  within the room's and the entry's limits. A speed the head lists outside that run (below a room's
  lowest boost speed, above the ceiling, or one with no known place such as `powerful`) is what the
  rung above the ceiling stands for: a person can pick it and it holds, and boost never writes it.
  The latch rules don't depend on which speeds a head lists, so the model is unchanged.
  `tests/test_fan_ladder.py` holds the ladder itself, and
  `test_a_pick_on_a_head_with_its_own_speeds_is_never_written_over` runs the hold's rule on a head
  that lists fewer or numbered speeds, with and without a room's limits. Delays and the hold are
  whole ticks.
- Fan rules for a second room. Those dicts are per head, and `test_manual_fan_latch_isolated_per_zone` covers it.

**Not in the properties.** Crash: the spec covers it, and `tests/test_modehold_findings.py`
replays the mode part. Each sequence has at most 14 steps, and 25 examples per test in CI.

## Run TLC

You need Java 11 or later and `tla2tools.jar` 1.7.4 (sha256
`936a262061c914694dfd669a543be24573c45d5aa0ff20a8b96b23d01e050e88`, from
[the TLA+ release](https://github.com/tlaplus/tlaplus/releases/tag/v1.7.4)).
`.github/workflows/tla.yml` does the same on each change to the spec. It isn't a required check.

```sh
export TLA2TOOLS=/path/to/tla2tools.jar   # and JAVA, if java isn't on PATH; TLC_WORKERS (default auto)
python3 tools/formal_tlc.py check     # every config passes every rule it lists
python3 tools/formal_tlc.py cover     # every reachability goal has a path, any open finding still breaks
python3 tools/formal_tlc.py mutants   # every broken copy of the spec breaks its named rule
python3 tools/formal_tlc.py all       # those three, as the workflow runs them
```

One subsystem at a time, with its tests on the real code (`MXZ_PYTHON`, a lane venv's python,
as for the properties below):

```sh
python3 tools/formal_area.py list            # fan, window, adopt, apply, and what each runs
python3 tools/formal_area.py check adopt     # its configs pass, its goals and open findings break, its tests pass
python3 tools/formal_area.py mutants adopt   # each broken copy of the spec and of the code for it is caught
```

`ci-arbitration` and `ci-arbitration-rest-heat` belong to none of them: they are the mode
hold, which `verification/modehold/` covers in depth, and `formal_tlc.py all` runs them.

By hand, from `docs/formal/tla/`: `java -cp "$TLA2TOOLS" tlc2.TLC -workers auto -config ci-fan.cfg MXZCoordinator.tla`.

| Config | What varies |
| --- | --- |
| `ci-fan` | One room's fan, outage picks and restarts, no passing time |
| `ci-fan-crash` | The same, with crashes and the periodic restore-data dump |
| `ci-fan-lag` | The same, with a head that reports late, however many writes behind |
| `ci-window` | One room's door/window, with delays, reloads and restarts |
| `ci-window-fan` | The door/window and the fan together, reloads, delays at 0, one reading |
| `ci-arbitration` | Two rooms, picks, reloads, restarts, crashes, a hold of 2 ticks |
| `ci-arbitration-rest-heat` | The same with Resting mode set to heat |
| `ci-arbitration-window` | Two rooms, one with a door/window |
| `ci-apply` | Two rooms, the apply as steps with refused commands, picks, readings, reloads and restarts between them |
| `ci-adopt` | Room 1's setpoint: a head up to two writes behind, presses at the head, targets set in Home Assistant, reloads |
| `ci-adopt-restart` | The same with process starts and startup quiet instead of only reloads |
| `ci-leave` | `ci-arbitration-window` with Leave the head on at target in both rooms |
| `ci-adopt-giveup` | `ci-adopt-restart` with reloads too, for a head MXZ parks with a setpoint: setpoint calls taken, refused (never sent) or lost, each value's echo wait, the step that then takes back its copies and forgets it, the parked setpoint's memory keeping the value the head showed apart from MXZ's writes of it, and a head that shows no setpoint until its first report or goes blank after showing one, and a write that lands while MXZ reloads or restarts. 4,094,046 distinct states: 5 to 8 minutes with 4 TLC workers here, with the test suite running beside it (3,971,952 at fix round 11, before a write could land during a start; 47,935,944 at fix round 10, before the model stopped keeping ghost values no rule reads) |

## Run the property tests

They're in the normal suite, seeded from each test's name, so a CI run can't fail on a
draw an earlier run didn't make. A lane without Hypothesis fails visibly at collection.

```sh
python -m pytest tests/test_properties_mode.py tests/test_properties_fan.py \
  tests/test_properties_window.py tests/test_properties_restart.py -q -p no:cacheprovider
```

For a wider search with fresh random draws, and to prove each one can fail:

```sh
MXZ_PROPERTY_EXAMPLES=400 MXZ_PROPERTY_RANDOM=1 python -m pytest tests/test_properties_fan.py -q -p no:cacheprovider
MXZ_PYTHON="$(command -v python)" python3 tools/code_mutants.py      # every broken copy of the code fails its named property
python -m pytest verification/findings -q -p no:cacheprovider        # each finding's replay: F1's now passes
```

A code mutant whose broken code runs only on some Home Assistant releases declares `needs` in
`tools/code_mutants.py`, a probe the runner runs in the lane's own `MXZ_PYTHON` first. On a lane
that lacks it, the mutant is not run: its line starts `N/A` and says what it needs, and it counts
as not applicable, never as caught. A probe that errors fails the run. The run ends with the
counts (caught, not applicable, missed, probe errors) and `MUTANTS_ALL_CAUGHT` (exit 0) only if
nothing was missed, no probe errored and at least one mutant was caught; a run where no mutant
asked for applies ends `MUTANTS_NONE_APPLICABLE` (exit 1). `formal_area.py` and `verification/run`
take none of these mutants, so their runs mean the same on every lane.

C58 is the only such mutant. It breaks `DeliveryQueue.request_for_report`'s branch for Home
Assistant before 2025.11, so it runs and is caught on the py312-ha2024.12.5 lane and shows
`N/A` on 2025.11 and later. CI's py3.12-ha2024.12.5 job runs its test,
`test_one_target_change_takes_no_later_press_back_to_it`, in the full suite of every pull
request and every push to main.
