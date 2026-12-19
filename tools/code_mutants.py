"""Broken copies of MXZ's code, each with the test that must fail on it. Standard library only.

    tools/code_mutants.py               every mutant
    tools/code_mutants.py C3 H9         only these

Each mutant names a function, not a file: the text it breaks must occur exactly once in the
bodies of the functions of that name under custom_components/mxz_coordinator/, wherever they
live. A function can move to another module and its mutants follow it. A change to the text
itself needs the mutant re-anchored to the same logic; tests/test_formal_contract.py fails
until it is. A break that needs more than one change lists the others in ``also``, each an
``Edit`` held to the same rule.

C mutants are the code-side twins of the rules in docs/formal/tla/MXZCoordinator.tla
(docs/formal/README.md). H mutants are the twins of the mode-hold rules in
verification/modehold/MXZModeHold.tla, which `verification/run mutants` runs with the model's
own broken copies.

Each run breaks a scratch copy of the checkout, never the checkout, and runs the mutant's
test there with MXZ_PYTHON, a lane venv's python with hypothesis in it.

A mutant whose code runs only on some Home Assistant releases says so with ``needs``: a probe
run first in MXZ_PYTHON. On a lane where the probe says no, the mutant is not run: its line
starts "N/A", says what it needs and why this lane lacks it, and it counts as not applicable,
never as caught. A probe that errors, or says anything but "yes" or "no <why>", is an error.

The last two lines are the counts (caught, not applicable, missed, probe errors) and a marker:
MUTANTS_ALL_CAUGHT when no mutant was missed, no probe errored and at least one was caught;
MUTANTS_NONE_APPLICABLE when nothing was run because no mutant asked for applies to this lane;
MUTANTS_MISSED otherwise. The exit status is 0 only with MUTANTS_ALL_CAUGHT.
"""

import argparse
import ast
import functools
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = Path("custom_components/mxz_coordinator")


@dataclass(frozen=True)
class Needs:
    """What a lane must have for a mutant's broken code to run there."""

    what: str  # in words, as "needs <what>"
    probe: str  # Python run in MXZ_PYTHON; prints "yes", or "no <why this lane lacks it>"


@dataclass(frozen=True)
class Edit:
    """One change: ``old`` becomes ``new`` in the body of the function named ``symbol``."""

    symbol: str
    old: str
    new: str


@dataclass(frozen=True)
class Mutant:
    what: str  # what breaks, in words
    symbol: str  # the function whose body holds ``old``
    old: str
    new: str
    test: str  # a pytest node id that must fail on the broken copy
    needs: Needs | None = None  # None: the broken code runs on every lane
    also: tuple[Edit, ...] = ()  # the break's other changes, made after the first

    def edits(self) -> tuple[Edit, ...]:
        """Every change the mutant makes, in order."""
        return (Edit(self.symbol, self.old, self.new), *self.also)


# delivery._legacy_busy's own guard: the code it guards runs only where this says yes.
HA_BEFORE_2025_11 = Needs(
    "HA before 2025.11",
    "from homeassistant.helpers.debounce import Debouncer\n"
    "print('no (Debouncer.async_lock present)' if hasattr(Debouncer, 'async_lock') else 'yes')\n",
)


MUTANTS: dict[str, Mutant] = {
    'C1': Mutant(
        'the hold is ignored', 'decide',
        'allowed = shared.elapsed is None or shared.elapsed >= shared.hold\n    engaged',
        'allowed = True\n    engaged',
        'tests/test_properties_mode.py::test_no_flip_inside_the_hold_and_no_wait_after_it',
    ),
    'C2': Mutant(
        'the hold runs long', 'decide',
        'allowed = shared.elapsed is None or shared.elapsed >= shared.hold\n    engaged',
        'allowed = shared.elapsed is None or shared.elapsed >= shared.hold * 2\n    engaged',
        'tests/test_properties_mode.py::test_no_flip_inside_the_hold_and_no_wait_after_it',
    ),
    'C3': Mutant(
        "a flip isn't stamped", 'mode_write_back',
        'stamp=not by_hands_off or reversed_left_alone,',
        'stamp=False,',
        'tests/test_properties_mode.py::test_no_flip_inside_the_hold_and_no_wait_after_it',
    ),
    'C4': Mutant(
        'a start restarts the hold', 'mode_change_stamp',
        'ago = max(0.0, wall - stored)',
        'ago = 0.0',
        'tests/test_properties_restart.py::test_a_start_changes_nothing_anyone_can_see',
    ),
    'C5': Mutant(
        'arbitrate ignores the gate', 'shared_mode',
        'if proposed != current and allowed and (standoff or not still):',
        'if proposed != current and (standoff or not still):',
        'tests/test_properties_mode.py::test_arbitrate_never_changes_the_mode_while_the_hold_holds',
    ),
    'C6': Mutant(
        'a start ignores the record', 'resumed_mode',
        'mode, by_votes = record.mode, record.by_votes\n    else:',
        'mode, by_votes = restored or MODE_COOL, False\n    else:',
        'tests/test_properties_mode.py::test_a_start_resumes_the_recorded_mode',
    ),
    'C7': Mutant(
        "Resting mode doesn't wait", 'arbitrate',
        'if running:\n        resting = None',
        'if False:\n        resting = None',
        'tests/test_properties_mode.py::test_a_run_in_the_shared_mode_keeps_it_from_resting_mode',
    ),
    'C8': Mutant(
        "a departure isn't a hold", 'observe_fan',
        'if not (seeding or departed):',
        'if not seeding:',
        'tests/test_properties_fan.py::test_a_pick_is_never_written_over_until_it_is_handed_back',
    ),
    'C9': Mutant(
        "a hold doesn't stop the write", '_step',
        'if latch.held is True:\n        return latch, None',
        'if False:\n        return latch, None',
        'tests/test_properties_fan.py::test_a_pick_is_never_written_over_until_it_is_handed_back',
    ),
    'C10': Mutant(
        "a restored hold isn't kept", 'reconcile_restored_hold',
        'if held:\n        return hold_at(latch, observed)\n    remembered =',
        'if False:\n        return hold_at(latch, observed)\n    remembered =',
        'tests/test_properties_restart.py::test_a_start_changes_nothing_anyone_can_see',
    ),
    'C11': Mutant(
        'every fan rung counts as a command', '_latch',
        'ladder.reading(memory.last), ladder.reading(memory.prior),\n            history.older,',
        'ladder.reading(memory.last), ladder.reading(memory.prior), ladder.rungs,',
        'tests/test_properties_fan.py::test_the_exception_is_exactly_the_last_two',
    ),
    'C12': Mutant(
        'a pick of the prior speed ceases to be an echo', '_latch',
        'ladder.reading(memory.last), ladder.reading(memory.prior),\n            history.older,',
        'ladder.reading(memory.last), None, (),',
        'tests/test_properties_fan.py::test_the_exception_can_lose_the_pick',
    ),
    'C13': Mutant(
        "a cloud head's hold doesn't stop the write", 'cloud_fan_step',
        'stepped, token = _step(latch, observed, act, delta, limits, one_rung=True)',
        'stepped, token = _step(replace(latch, held=False), observed, act, delta, limits, one_rung=True)',
        'tests/test_properties_fan.py::test_a_cloud_heads_pick_is_never_written_over',
    ),
    'C14': Mutant(
        "a paused head isn't sent off", '_head_apply',
        'return HeadApply(cid, steps=(FanRead(MODE_OFF), Queue(_PAUSE_OFF)))',
        'return HeadApply(cid, steps=(FanRead(MODE_OFF),))',
        'tests/test_properties_window.py::test_a_pause_stops_the_head_and_a_takeover_holds_until_the_window_closes',
    ),
    'C15': Mutant(
        'a paused room still votes', 'decide',
        'if room.paused:\n            demand, engage = DEMAND_NEUTRAL, ENGAGE_SATISFIED',
        'if False:\n            demand, engage = DEMAND_NEUTRAL, ENGAGE_SATISFIED',
        'tests/test_properties_window.py::test_a_paused_room_never_keeps_or_turns_the_shared_mode',
    ),
    'C16': Mutant(
        "a person's change isn't a takeover", 'take_over',
        'self._records[zone.slug].override = "manual"',
        'pass',
        'tests/test_properties_window.py::test_a_pause_stops_the_head_and_a_takeover_holds_until_the_window_closes',
    ),
    'C17': Mutant(
        "a closed reading doesn't end an override", 'step',
        'if raw == CLOSED_READ and record.override is not None:',
        'if False:',
        'tests/test_properties_window.py::test_a_pause_stops_the_head_and_a_takeover_holds_until_the_window_closes',
    ),
    'C18': Mutant(
        "a pause isn't stored at once or in its own file", '_store_write',
        'return lambda: self._host.room_state.save_now(SECTION_OPENINGS)',
        'return lambda: None',
        'tests/test_door_window.py::test_a_pause_is_stored_as_the_record_a_start_reads',
    ),
    'C19': Mutant(
        'opening_state pauses on no reading', 'opening_state',
        'return OPENING_PAUSED if paused else OPENING_CLOSED',
        'return OPENING_PAUSED',
        'tests/test_properties_window.py::test_no_reading_never_starts_a_pause_and_never_ends_one',
    ),
    'C20': Mutant(
        "a target isn't converted on a unit switch", 'target_in_unit',
        'if set_in == UNIT_F and unit == UNIT_C:\n        return snap_to_step((value - 32) * 5 / 9, step)',
        'if False:\n        return snap_to_step((value - 32) * 5 / 9, step)',
        'tests/test_properties_restart.py::test_a_target_is_converted_on_a_unit_switch',
    ),
    'C22': Mutant(
        'the local hold loses the prior speed on a write', '_latch',
        'ladder.reading(memory.last), ladder.reading(memory.prior),\n            history.older,',
        'ladder.reading(memory.last), None, (),',
        'tests/test_properties_fan.py::test_a_slow_heads_own_echo_is_not_a_hold_one_write_behind',
    ),
    'C23': Mutant(
        'the cloud hold loses the prior speed', '_latch',
        'ladder.reading(memory.last), ladder.reading(memory.prior),\n            history.older,',
        'ladder.reading(memory.last), None, (),',
        'tests/test_properties_fan.py::test_the_exception_on_a_cloud_head',
    ),
    'C24': Mutant(
        'a start ignores the time since the change', 'mode_change_stamp',
        'ago = max(0.0, wall - stored)',
        'ago = 0.0',
        'tests/test_properties_mode.py::test_a_start_keeps_what_is_left_of_the_hold_and_never_more',
    ),
    'C25': Mutant(
        'no change on record still holds', 'mode_change_stamp',
        'if stored is None:\n        return None\n    ago',
        'if stored is None:\n        return now\n    ago',
        'tests/test_properties_mode.py::test_no_stored_change_holds_nothing',
    ),
    'C26': Mutant(
        'an infinite stored time reads as a time', 'finite_number',
        'return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)',
        'return isinstance(value, (int, float)) and not isinstance(value, bool)',
        'tests/test_properties_mode.py::test_any_stored_record_loads_as_a_readable_record',
    ),
    'C27': Mutant(
        'an override can be paused', 'opening_state',
        'if raw == OPEN_READ or paused or prior == OPENING_OVERRIDDEN:\n            return OPENING_OVERRIDDEN',
        'if raw == OPEN_READ or paused or prior == OPENING_OVERRIDDEN:\n            return OPENING_PAUSED',
        'tests/test_properties_window.py::test_an_override_is_never_paused_and_a_closed_reading_ends_it',
    ),
    'C28': Mutant(
        'the open delay is ignored', 'opening_state',
        'return OPENING_PAUSED if now - since >= open_delay else OPENING_OPENING',
        'return OPENING_PAUSED',
        'tests/test_properties_window.py::test_the_delays_decide_a_pause_and_a_resume',
    ),
    'C29': Mutant(
        'a close delay has no wakeup', 'opening_due',
        'if state == OPENING_CLOSING:\n        return since + close_delay\n    return None',
        'return None',
        'tests/test_properties_window.py::test_only_a_running_delay_has_a_wakeup',
    ),
    'C30': Mutant(
        'unavailable reads as closed', 'opening_reading',
        'if state == STATE_OFF:\n        return CLOSED_READ',
        'if state in (STATE_OFF, STATE_UNAVAILABLE):\n        return CLOSED_READ',
        'tests/test_properties_window.py::test_only_on_and_off_are_readings',
    ),
    'C21': Mutant(
        "a live unit switch doesn't reload", '_on_core_config_update',
        'self.hass.config_entries.async_schedule_reload(self.config_entry.entry_id)',
        'pass',
        'tests/test_properties_restart.py::test_a_live_unit_switch_reloads_with_a_held_fan_and_the_hold_kept',
    ),
    'C31': Mutant(
        'a slow head loses its baseline while waiting', '_fan_wrote',
        'token if fan.last is None else fan.last',
        'token',
        'tests/test_properties_fan.py::test_no_person_no_hold_however_far_a_head_lags',
        also=(Edit('own', 'return observed in self.older_commands()', 'return False'),),
    ),
    'C32': Mutant(
        'a speed passed by a prompt head is still owned', '_latch',
        'ladder.reading(memory.last), ladder.reading(memory.prior),\n            history.older,',
        'ladder.reading(memory.last), ladder.reading(memory.prior), (*history.older, "quiet"),',
        'tests/test_properties_fan.py::test_the_exception_is_exactly_the_last_two',
    ),
    'C33': Mutant(
        'a lagging head treats every speed as sent', '_latch',
        'ladder.reading(memory.last), ladder.reading(memory.prior),\n            history.older,',
        'ladder.reading(memory.last), ladder.reading(memory.prior), ladder.speeds,',
        'tests/test_properties_fan.py::test_a_lagging_heads_pick_of_a_speed_mxz_never_wrote_is_held',
    ),
    'C34': Mutant(
        'a report of the last speed is read against the prior alone', '_latch',
        'ladder.reading(memory.last), ladder.reading(memory.prior),\n            history.older,',
        'ladder.reading(memory.prior), ladder.reading(memory.prior), (),',
        'tests/test_properties_fan.py::test_no_person_no_hold_when_a_head_reports_every_write_in_order',
    ),
    'C40': Mutant(
        'a speed older than the previous one is tolerated during a write', '_latch',
        'ladder.reading(memory.last), ladder.reading(memory.prior),\n            history.older,',
        'ladder.reading(memory.last), ladder.reading(memory.prior), ladder.rungs,',
        'tests/test_properties_fan.py::test_the_exception_is_still_the_last_two_with_a_write_in_flight',
    ),
    'C41': Mutant(
        'a jump to the latest speed loses the previous speed', '_fan_wrote',
        'token if fan.last is None else fan.last',
        'token',
        'tests/test_properties_fan.py::test_no_person_no_hold_when_a_head_jumps_to_its_latest_write',
        also=(Edit('own', 'return observed in self.older_commands()', 'return False'),),
    ),
    # The mode's record and each head's command (RecordLeadsHeads, ci-apply).
    'C42': Mutant(
        'the heads are sent the mode before it is recorded', '_apply',
        'self._write_back_mode(part)\n',
        'await self.deliveries.async_wait(tasks)\n                self._write_back_mode(part)\n',
        'tests/test_head_fault.py::test_a_head_is_sent_a_new_mode_only_once_it_is_the_recorded_mode',
    ),
    'C43': Mutant(
        "a head's unexpected error fails the plan", '_async_call',
        'if isinstance(err, HomeAssistantError):\n                raise',
        'if True:\n                raise',
        'tests/test_head_fault.py::test_a_head_that_raises_during_a_mode_change_doesnt_undo_the_change[RuntimeError]',
    ),
    # Changes made at a head and MXZ's memory of its own writes (OwnWriteNeverAdopted,
    # HoldBlocksWrite, StartWriteNeverAdopted in ci-adopt and ci-adopt-restart).
    'C44': Mutant(
        'an outgoing write is never registered', 'issue_or_extend_pending',
        'changed[name] = value',
        'continue',
        'tests/test_accept_head_changes.py::test_a_head_two_writes_behind_is_not_adopted',
    ),
    'C45': Mutant(
        "a change at the head doesn't stop MXZ's write", 'holds_change',
        'return holding and adopted(adoption())',
        'return False and adopted(adoption())',
        'tests/test_accept_head_changes.py::test_a_change_must_hold_and_isnt_overwritten_while_it_does',
    ),
    'C46': Mutant(
        'a reload discards the restored pending write', 'resumed_write_state',
        'state.fan = memory',
        'state.pending = None\n        state.fan = memory',
        'tests/test_accept_head_changes.py::test_the_memory_rides_a_reload_with_the_head_still_behind',
    ),
    'C52': Mutant(
        'a process restart loses the pending write', '_resume_write_state',
        'record.cloud = window',
        'if not self.hass.is_running:\n            record.pending = None\n        record.cloud = window',
        'tests/test_accept_head_changes.py::test_a_pre_restart_write_shown_late_is_not_adopted[after_startup_quiet]',
    ),
    'C47': Mutant(
        "a report doesn't pass the writes before it", 'caught_up',
        'while not same(reported, self._entries[0][0]):\n            self._entries.popleft()\n            passed = True',
        'pass',
        'tests/test_accept_head_changes.py::test_a_report_of_the_last_write_ends_all_the_others',
    ),
    'C48': Mutant(
        "a person's value replaces the writes still coming", 'seen',
        'if self._entries and (not self._entries[0][1] or len(self._entries) == self._size):\n'
        '            self._entries.popleft()\n        self._entries.appendleft([shown, 0])',
        'self._entries.clear()\n        self._entries.append([shown, 0])',
        'tests/test_accept_head_changes.py::test_a_person_replaces_what_the_head_last_showed_not_what_is_still_coming',
    ),
    # A write still queued at a head stays remembered (QueuedWriteKept in ci-adopt and ci-adopt-restart).
    'C51': Mutant(
        'a report that moves nothing shows a copy', 'caught_up',
        'if (passed or moved) and self._entries[0][1]:',
        'if self._entries[0][1]:',
        'tests/test_accept_head_changes.py::test_a_report_that_moves_nothing_shows_no_copy',
    ),
    'C53': Mutant(
        'a write of what the head shows adds a copy', 'issue_or_extend_pending',
        'and name not in owed and name not in state.preempted',
        'and False',
        'tests/test_accept_head_changes.py::test_off_and_on_at_the_head_count_after_target_changes',
    ),
    'C54': Mutant(
        'a write of what the head shows adds nothing behind another write', 'wrote',
        'same(shown, value) and same(shown, self._entries[-1][0])\n'
        '            and not any(copies for _, copies in list(self._entries)[:-1])',
        'same(shown, value)',
        'tests/test_accept_head_changes.py::test_a_write_of_what_the_head_shows_adds_no_copy',
    ),
    # A call the head refused is never shown: the copy it counted is taken back (review 3 of
    # smfix1111). The model has no refused call, so this is a code-only check.
    'C55': Mutant(
        'a refused call keeps a live copy', 'refuse_write',
        '    pending = state.pending',
        '    return False\n    pending = state.pending',
        'tests/test_accept_head_changes.py::test_a_refused_write_leaves_no_copy_to_take_a_later_press',
    ),
    # A write of the value the head shows behind another write still to come counts a copy
    # (shape B, fix round 5 of smfix1111): the old no-copy test, the last value remembered.
    'C56': Mutant(
        'a rewrite of the shown value behind another write counts no copy', 'wrote',
        'same(shown, value) and same(shown, self._entries[-1][0])\n'
        '            and not any(copies for _, copies in list(self._entries)[:-1])',
        'same(shown, value) and same(shown, self._entries[-1][0])',
        'tests/test_accept_head_changes.py::test_a_rewrite_of_the_shown_value_behind_another_write_is_kept',
    ),
    # A write of the value the head shows counts no copy when it is the last value remembered
    # and no value before it counts one, even with an older shown value still remembered, as
    # after a restart (review 6 of smfix1111): fix round 5's no-copy test, all that is remembered.
    'C57': Mutant(
        'a rewrite of the shown mode adds a copy after restart', 'issue_or_extend_pending',
        'and name not in owed and name not in state.preempted',
        'and name != HEAD_WRITE_MODE and name not in owed and name not in state.preempted',
        'tests/test_accept_head_changes.py::test_after_a_restart_a_rewrite_of_the_shown_mode_takes_no_later_press',
    ),
    # A head's report during a plan waits out the request cooldown on Home Assistant before
    # 2025.11, as it does from 2025.11 (review 8 of smfix1111). Refreshed right after the plan,
    # it wrote the target a second time, whose copy took a later press back to it. The broken
    # branch runs only before 2025.11, so this one runs and is caught on the py312-ha2024.12.5
    # lane and shows N/A on later ones; CI's py3.12-ha2024.12.5 job runs its test. It is not in
    # formal_area's adopt area, which runs on any lane.
    'C58': Mutant(
        "a report during a plan is refreshed right after it, before HA 2025.11", 'request_for_report',
        'self._defer_request()',
        'self._host.hass.async_create_task(self._request())',
        'tests/test_accept_head_changes.py::test_a_report_during_a_plan_gets_its_refresh_once_the_cooldown_ends',
        HA_BEFORE_2025_11,
    ),
    # Leave the head on at target, wired into the coordinator (the plan's own rules are H25-H40).
    'C59': Mutant(
        'a fixed standby park that no compute sees keeps the left-alone memory, so the head stays on',
        '_evaluate_inhibit',
        '            self._forget_left_alone()\n',
        '            pass\n',
        'tests/test_leave_alone.py::test_a_fixed_standby_park_that_ends_before_any_compute_still_parks_it',
    ),
    'C60': Mutant(
        'the Coordinator switch off and on with no compute between keeps the head on',
        'set_switch',
        '            self._forget_left_alone()\n',
        '            pass\n',
        'tests/test_leave_alone.py::test_the_coordinator_switch_off_and_on_before_any_compute_still_parks_it',
    ),
    'C61': Mutant(
        'the option acts for a head the guard does not allow', '_leaves_alone',
        'return zone.leave_alone and self._leave_alone_off(zone, reported=reported) is None',
        'return zone.leave_alone',
        'tests/test_leave_alone.py::test_a_head_that_reports_no_action_is_not_eligible',
    ),
    'C62': Mutant(
        'an overrun trip leaves the head on', '_compute',
        '                leave = False\n',
        '                pass\n',
        'tests/test_leave_alone.py::test_a_head_that_keeps_running_past_target_is_parked_then_stopped',
    ),
    'C63': Mutant(
        "the plan forgets a person's fan_only it kept, so the next compute parks the head", '_compute',
        '            self._kept_fan_only,\n',
        '            frozenset(),\n',
        'tests/test_leave_alone.py::test_a_fan_only_press_while_left_on_is_kept_until_the_room_next_needs_conditioning',
    ),
    'C64': Mutant(
        "a head report reads the plan as wanting the park, not a person's kept fan_only, so an off "
        "pressed at the head does not disable the room", '_planned_act_for',
        'kept_fan_only=found is not None and found[1].kept_fan_only,',
        'kept_fan_only=False,',
        'tests/test_leave_alone.py::test_an_off_pressed_while_a_fan_only_is_kept_disables_the_room',
    ),
    'C65': Mutant(
        'a head report that stops the guard asks for no compute, so the head stays on until one runs',
        '_on_head_change',
        '            # The guard stopped the head for changing mode without MXZ: the plan parks it.\n'
        '            self.ask(Refresh.REQUEST)\n',
        '            pass\n',
        'tests/test_leave_alone.py::test_a_head_that_keeps_leaving_its_mode_is_stopped',
    ),
    'C66': Mutant(
        'a stored option on a head that was never left alone (one that may not be, or one the '
        'guard stopped) restamps its last run at every park after cooling', 'owes_coil_dry',
        'room.leave_alone and (room.leave_alone_status == "parked" or room.left_alone_ended)\n',
        'room.leave_alone\n',
        'tests/test_leave_alone.py::test_a_head_that_may_not_be_left_on_parks_after_cool_as_before[local_not_esphome-300]',
    ),
    # A parked head a person turns on at the wall in the shared mode stays on (Ask 1 PR 5).
    'C67': Mutant(
        "a person's turn-on in the shared mode is nothing to adopt, so the head is parked again",
        'adopt_head_change',
        'and change.enabled and change.mode == change.alone_in\n',
        'and False\n',
        'tests/test_leave_alone.py::test_a_parked_head_turned_on_at_the_wall_in_the_shared_mode_stays_on[heat]',
    ),
    'C68': Mutant(
        "a head report reads no room as one a turn-on leaves alone", '_head_change',
        'alone_in=state.state if state is not None and read == "alone" else None,',
        'alone_in=None,',
        'tests/test_leave_alone.py::test_a_parked_head_turned_on_at_the_wall_in_the_shared_mode_stays_on[cool]',
    ),
    'C69': Mutant(
        "the adopt hold's end does not put the room in the left-alone memory", '_perform_adopt_step',
        'self._left_alone = {**self._left_alone, zone.slug: left_mode}',
        'pass',
        'tests/test_leave_alone.py::test_a_reload_after_a_wall_turn_on_keeps_it_left_on',
    ),
    'C70': Mutant(
        "a turn-on in a mode its lockout holds off is held as one to leave alone", 'turned_on_alone',
        'if locked_out(state, limits):',
        'if False:',
        'tests/test_leave_alone_plan.py::test_no_other_room_takes_a_turn_on[lockout]',
    ),
    'C71': Mutant(
        "a room already left alone is read as one a turn-on leaves alone, so a heat/cool press there "
        "holds the head for the adopt delay", 'turned_on_alone',
        'return frozenset(slug for slug in leavable if slug not in kept)',
        'return frozenset(leavable)',
        'tests/test_leave_alone_plan.py::test_no_other_room_takes_a_turn_on[left_alone]',
    ),
    'C72': Mutant(
        "a turn-on into the mode MXZ last wrote reads as MXZ's own even with none of its writes "
        "to come, so the head is parked again after a kept fan_only", 'adopt_head_change',
        '"mode" in change.moved and (mode_press or not change.mode_owed)\n',
        '"mode" in change.moved and mode_press\n',
        'tests/test_leave_alone.py::test_heat_turned_on_at_a_kept_fan_only_after_a_run_stays_on',
    ),
    'C73': Mutant(
        "a head change reads no mode write of MXZ's as still on its way, so its late echo can "
        "leave a room alone", 'head_change',
        'mode_owed=mode_echo or (write_state is not None and write_state.mode_owed()),',
        'mode_owed=False,',
        'tests/test_leave_alone_plan.py::test_a_head_change_knows_whether_a_mode_write_of_mxz_is_still_on_its_way',
    ),
    'C74': Mutant(
        "a start reads its saved fan writes against the five standard speed names, not the head's "
        "own speeds (#184)", 'read_saved',
        'return token if token in speeds else FAN_AUTO',
        'return token if token in ("quiet", "low", "medium", "middle", "high") else FAN_AUTO',
        'tests/test_properties_fan.py::test_a_pick_on_a_head_with_its_own_speeds_is_never_written_over',
    ),
    # The never-off rule (never_off.py, NoOffWhileLeftOn): L4 in tools/formal_tlc.py.
    'C76': Mutant(
        'the never-off guard lets out a park of a head the plan leaves on (NoOffWhileLeftOn)',
        'verdict',
        'return Verdict(False, "left_alone" if facts.reason is None else "reason_cleared")',
        'return Verdict(True, "left_alone")',
        'tests/test_never_off.py::test_a_park_queued_for_a_head_left_on_is_not_sent',
    ),
    'C77': Mutant(
        "a disable MXZ made for an off pressed at the head counts as a person's, so a head turned "
        "on again is parked for it (#198)", 'set_room_enable',
        'if not on and zone.slug in self._adopting_enable:',
        'if False:',
        'tests/test_never_off.py::test_a_disable_mirroring_an_off_at_the_head_parks_the_head_only_while_it_is_off',
    ),
    'C78': Mutant(
        "the guard takes the room's reading from the compute that queued the park, not as it is "
        "now (#199)", '_park_facts',
        'reading=usable,',
        'reading=usable and self._park_reasons.get(zone.slug) != "no_reading",',
        'tests/test_never_off.py::test_a_queued_park_whose_reading_has_come_back_is_not_sent',
    ),
    'C79': Mutant(
        "a room's last good reading is not held through a dropout, so a few seconds without a "
        "reading park a head left on (#199)", 'hold_until',
        'hold=SENSOR_DROPOUT_HOLD,',
        'hold=0.0,',
        'tests/test_properties_never_off.py::test_a_room_left_on_is_parked_only_when_a_person_asks_or_a_safety_rule_acts',
    ),
    'C80': Mutant(
        "a release of the never-off guard outlives the park it was given for: a head the plan "
        "runs or leaves on keeps it, so a park of it weeks later still goes out (review 1)",
        'planned',
        'self._let_out -= {climate_id for climate_id, act in acts.items() if act not in PARKS}',
        'return',
        'tests/test_never_off.py::test_the_coordinator_turned_off_and_on_while_the_room_calls_opens_the_guard_no_longer',
    ),
    'C81': Mutant(
        "a fault while judging a park is logged on every compute, outside the WARNING's limit "
        "(review 1)", '_refuse',
        'if fault is not None and quiet is not None:',
        'if fault is not None:',
        'tests/test_never_off.py::test_faults_while_judging_are_logged_under_the_same_limit',
    ),
    'C82': Mutant(
        "a turn-on in a room left on, made while Home Assistant starts, is dropped unjudged and "
        "the plan parks the head (owner decision A-judge)", 'adopt_head_change',
        'return Adoption(waits=True) if kept_turn_on(change) else None',
        'return None',
        'tests/test_never_off.py::test_an_off_at_the_head_a_restart_and_on_again_while_starting_is_left_on[10s]',
    ),
    'C83': Mutant(
        "a room change in Home Assistant inside the adopt hold drops a turn-on it should still "
        "judge (owner decision A-judge)", 'head_dropped',
        'if kept:',
        'if False:',
        'tests/test_never_off.py::test_a_room_change_inside_the_adopt_hold_of_a_turn_on_leaves_the_head_on',
    ),
    'C84': Mutant(
        "a reading missing at a start gets no hold, and a running head is parked at once "
        "(owner decision B-hold)", 'hold_until',
        'self.startup_until if self.health == HEALTH_HOLDING else None',
        'None',
        'tests/test_never_off.py::test_a_dropout_across_a_start_keeps_the_hold[restart]',
    ),
    'C85': Mutant(
        "a start forgets that a room's disable was MXZ's mirror of an off at its head",
        'resumed_enable',
        'at_head=not on and saved.get("disabled_at_head") is True,',
        'at_head=False,',
        'tests/test_never_off.py::test_the_mirror_of_an_off_at_the_head_survives_a_start[restart]',
    ),
    'C86': Mutant(
        "#198 again, with no guard behind it: a room left on that is disabled and enabled again "
        "decides afresh from an empty latch (the code before #200), and the never-off guard lets "
        "every park out, so only the property's oracle can see the off (review 2)",
        'enable_written',
        'latch = Latch(None if on and leave_alone else "")',
        'latch = Latch("")',
        'tests/test_properties_never_off.py::test_a_room_left_on_is_parked_only_when_a_person_asks_or_a_safety_rule_acts',
        also=(Edit('_async_issue', 'if not self._host.never_off.allows(climate_id, payload, service):', 'if False:'),),
    ),
    'C87': Mutant(
        "a parked head back in the shared mode from an outage no compute saw is not read at its "
        "first report: the plan parks it again and only the never-off guard stops the off "
        "(review 14)", 'decide',
        'room.back and held != planned',
        'False and held != planned',
        'tests/test_never_off.py::test_a_head_back_in_heat_is_left_on_whether_or_not_a_compute_saw_it_offline[4-4-enabled_again]',
    ),
    'C88': Mutant(
        "a compute that finds a head away forgets that it showed no mode, so a head that comes "
        "back before the next compute, in a room that compute could not leave, is parked again "
        "(review 14)", '_compute',
        'if room.head is not None and room.head not in UNAVAILABLE_STATES\n        }',
        '}',
        'tests/test_never_off.py::test_a_head_back_in_heat_is_left_on_when_the_compute_that_saw_it_offline_could_not_leave_it[2-2]',
    ),
    'C89': Mutant(
        "the plan ignores the new shared mode and the guard lets the park out (review 15)",
        'left_alone',
        'elif state != planned and room.head == state and (',
        'elif False and (',
        'tests/test_properties_never_off.py::test_a_room_left_on_is_parked_only_when_a_person_asks_or_a_safety_rule_acts',
        also=(
            Edit('left_alone', 'mode = state if room.head == state else was', 'mode = was'),
            Edit('_async_issue', 'if not self._host.never_off.allows(climate_id, payload, service):', 'if False:'),
        ),
    ),
    'C90': Mutant(
        "a head left on in the old mode that shows the decided mode is parked for the other mode, "
        "which only the guard stops (reviews 15 and 16; L8 in tools/formal_tlc.py)", 'left_alone',
        'mode = state if room.head == state else was',
        'mode = was',
        'tests/test_never_off.py::test_a_pick_of_the_mode_already_on_at_the_head_leaves_it_on[left-on-in-heat-pressed-to-cool]',
    ),
    'C91': Mutant(
        "a decision judges the heads against the shared mode the select just picked, not the mode "
        "they were planned in, so the pick is no switch for them (review 16)", 'planned_mode',
        'return arbitration_mode(shared.mode) if shared.planned is None else shared.planned',
        'return arbitration_mode(shared.mode)',
        'tests/test_leave_alone_plan.py::test_a_pick_of_the_mode_already_on_at_the_head_keeps_it_in_the_same_plan',
    ),
    # Since fix round 19 the mode is also set when the heads come into the plan, so this mutant
    # leaves it at that first mode (cool in the test house) instead of unset. The case that caught
    # it, a pick of cool and then heat, reads the same against a mode stuck at cool; the test named
    # here picks once more, so the stuck mode is the wrong one.
    'C92': Mutant(
        "the coordinator does not keep the mode the last applied plan left, so a parked head "
        "turned on in the mode a person then picks is not taken by the pick (review 16)",
        '_write_back_mode',
        'self._planned_mode = step.mode',
        'pass',
        'tests/test_never_off.py::test_a_pick_is_read_against_the_mode_the_last_plan_left_after_two_picks',
    ),
    'C93': Mutant(
        "the planned mode outlives the Coordinator switch turned off and on, so a pick made while "
        "it was off is a switch for heads no plan held, and one put in the picked mode is left on "
        "where back on parks it (fix round 16)", '_forget_left_alone',
        'self._planned_mode = None',
        'pass',
        'tests/test_leave_alone.py::'
        'test_a_run_that_ends_unseen_while_the_coordinator_switch_is_off_is_no_run_end_at_a_pick',
    ),
    'C94': Mutant(
        "a turn-on made during eco/away or a standby hold tells the never-off guard nothing, so "
        "the park the plan makes when the exit ends before a compute is refused and the head "
        "stays on (review 17)", '_perform_head_report',
        'if report.declined:',
        'if False:',
        'tests/test_leave_alone.py::'
        'test_a_turn_on_during_eco_or_a_standby_hold_is_parked_when_it_ends_before_a_compute[eco-20]',
    ),
    'C95': Mutant(
        "a standby hold declines no turn-on, only eco/away does (review 17)", 'turn_on_declined',
        'return kept_turn_on(change) and (change.eco or change.inhibited or change.declines)',
        'return kept_turn_on(change) and (change.eco or change.declines)',
        'tests/test_leave_alone.py::'
        'test_a_turn_on_during_eco_or_a_standby_hold_is_parked_when_it_ends_before_a_compute[standby_off-3]',
    ),
    'C96': Mutant(
        "a turn-on whose adopt hold ends during eco/away is dropped without telling the never-off "
        "guard, so the park made when eco ends is refused (fix round 17)", '_async_adopt_head_change',
        'if self._turn_on_declined(climate_id, moved):',
        'if False:',
        'tests/test_leave_alone.py::test_a_turn_on_whose_adopt_hold_ends_during_eco_is_parked_when_eco_ends[3-6]',
    ),
    'C97': Mutant(
        "a switch takes a parked head in the decided mode as one a person turned on, although MXZ "
        "declined that turn-on (review 17)", 'left_alone',
        'or (room.was_parked and shared.accept_head_changes and not room.declined)',
        'or (room.was_parked and shared.accept_head_changes)',
        'tests/test_leave_alone_plan.py::test_a_switch_does_not_take_a_parked_head_whose_turn_on_was_declined[cool]',
    ),
    'C98': Mutant(
        "the plan is not told which heads MXZ declined, so the Coordinator switch back on leaves "
        "on a head put in the other mode while it was off, when another room turned the house "
        "meanwhile (review 17)", '_compute',
        'declined=self.never_off.declined(zone.climate_id),',
        'declined=False,',
        'tests/test_leave_alone.py::'
        'test_another_rooms_switch_while_the_coordinator_switch_is_off_keeps_no_head_on_when_it_is_back_on'
        '[3-cool-press]',
    ),
    'C99': Mutant(
        "every release of the never-off guard counts as a declined turn-on, so a head turned on "
        "in heat while the house cools, judged in that mode, is parked by the switch to heat "
        "that follows (fix round 17)", 'release',
        'if declined:',
        'if True:',
        'tests/test_never_off.py::test_a_turn_on_judged_in_the_other_mode_is_still_taken_by_the_switch_that_follows',
    ),
    'C100': Mutant(
        "a head the plan runs or leaves on stays declined after its release ended (fix round 17)",
        'planned',
        'self._declined &= self._let_out',
        'pass',
        'tests/test_never_off.py::test_the_guard_says_which_heads_it_declined',
    ),
    'C101': Mutant(
        "a head stays declined after it reports another mode (fix round 17)", 'observe',
        'self._declined.discard(climate_id)',
        'pass',
        'tests/test_never_off.py::test_the_guard_says_which_heads_it_declined',
    ),
    'C102': Mutant(
        "a turn-on through a door/window pause is let out but not declined, so a switch decided "
        "before the next compute leaves the head on (fix round 17)", '_on_head_change',
        'self.never_off.release(entity_id, declined=True)',
        'self.never_off.release(entity_id)',
        'tests/test_leave_alone.py::'
        'test_a_turn_on_through_a_door_window_pause_is_not_taken_by_a_switch_inside_one_cooldown[parked]',
    ),
    'C103': Mutant(
        "the heads that left the plan are let out but not declined, so the Coordinator switch "
        "back on leaves on a head put in the other mode while it was off, when another room "
        "turned the house meanwhile (review 17, finding 2)", '_forget_left_alone',
        'self.never_off.release(zone.climate_id, declined=True)',
        'self.never_off.release(zone.climate_id)',
        'tests/test_leave_alone.py::'
        'test_another_rooms_switch_while_the_coordinator_switch_is_off_keeps_no_head_on_when_it_is_back_on'
        '[3-cool-press]',
    ),
    'C104': Mutant(
        "a turn-on made during eco/away is let out but not declined, so a switch decided as eco "
        "ends leaves the head on (fix round 17)", '_perform_head_report',
        'self.never_off.release(climate_id, declined=True)',
        'self.never_off.release(climate_id)',
        'tests/test_leave_alone.py::test_a_turn_on_inside_an_exit_no_compute_saw_is_parked[eco-cool-and-room-2-hot]',
    ),
    'C105': Mutant(
        "a turn-on whose adopt hold ends during eco/away is let out but not declined, so a "
        "switch decided as eco ends leaves the head on (fix round 17)", '_async_adopt_head_change',
        'self.never_off.release(climate_id, declined=True)',
        'self.never_off.release(climate_id)',
        'tests/test_never_off.py::test_a_turn_on_judged_during_eco_is_not_taken_by_the_switch_that_follows[1-8-True]',
    ),
    # A turn-on is read from the room as it is when the head reports (review 18).
    'C106': Mutant(
        "heat or cool pressed at a head to leave Dry is read as a parked head turned on, so the "
        "guard refuses its coil-dry park (review 18, finding 3)", 'turned_on',
        'if declined or dry:',
        'if declined:',
        'tests/test_leave_alone.py::test_leaving_dry_for_cool_at_the_head_dries_the_coil[head-timers_only]',
    ),
    'C107': Mutant(
        "a turn-on in a seasonal lockout of its mode is not declined, so the guard refuses its "
        "park once the lockout has ended (review 18, finding 2)", 'turned_on',
        'if locked_out(mode, limits) or call not in (None, mode):',
        'if call not in (None, mode):',
        'tests/test_leave_alone.py::'
        'test_a_turn_on_during_a_seasonal_lockout_is_parked_when_it_ends_before_a_compute[heat-3]',
    ),
    'C108': Mutant(
        "a turn-on while the room waits for the other mode is not declined (review 18)", 'turned_on',
        'if locked_out(mode, limits) or call not in (None, mode):',
        'if locked_out(mode, limits):',
        'tests/test_leave_alone.py::test_a_turn_on_while_the_room_waits_for_the_other_mode_is_parked_when_the_wait_ends',
    ),
    'C109': Mutant(
        "the mode of a head the plan has on already is read as a person's turn-on", 'turned_on',
        'if shows not in (MODE_COOL, MODE_HEAT) or on:',
        'if shows not in (MODE_COOL, MODE_HEAT):',
        'tests/test_never_off.py::test_a_turn_on_the_room_runs_for_opens_the_guard_no_longer',
    ),
    'C110': Mutant(
        "a turn-on is read against the select, which can show a pick no compute decided on, not "
        "the mode the heads are planned in (fix round 18)", '_turned_on',
        'head.state, self._planned_mode or arbitration_mode(self.current_shared_mode),',
        'head.state, arbitration_mode(self.current_shared_mode),',
        'tests/test_never_off.py::test_a_turn_on_while_the_select_shows_a_pick_that_is_undone_is_left_on[shortest]',
    ),
    'C111': Mutant(
        "a head report never says the room's usual parks apply to a turn-on (review 18)", '_head_change',
        'declines=read == "parked",',
        'declines=False,',
        'tests/test_leave_alone.py::'
        'test_a_turn_on_during_a_seasonal_lockout_is_parked_when_it_ends_before_a_compute[cool-0]',
    ),
    'C112': Mutant(
        "Dry forgets a head that left it, so a cool press out of Dry is a turn-on (review 18, "
        "finding 3)", 'left',
        'return zone.slug in self._left',
        'return False',
        'tests/test_leave_alone.py::test_leaving_dry_for_cool_at_the_head_dries_the_coil[thermostat-a_compute_after]',
    ),
    'C113': Mutant(
        "a head that drops out starts a new stretch, so the park of a turn-on declined before "
        "the outage is refused (fix round 18)", 'observe',
        'if after is None or after in UNAVAILABLE_STATES:',
        'if False:',
        'tests/test_never_off.py::test_a_declined_turn_on_whose_head_then_drops_out_is_still_parked',
    ),
    'C114': Mutant(
        "a turn-on the room's usual parks apply to is not declined (review 18)", 'turn_on_declined',
        'return kept_turn_on(change) and (change.eco or change.inhibited or change.declines)',
        'return kept_turn_on(change) and (change.eco or change.inhibited)',
        'tests/test_leave_alone.py::'
        'test_a_turn_on_during_a_seasonal_lockout_is_parked_when_it_ends_before_a_compute[heat-120]',
    ),
    'C115': Mutant(
        "a turn-on in a room with no usable reading is adopted, so its adopt hold's update parks "
        "a head the plan would have left on once the reading was back (fix round 18)", 'turned_on',
        'return "alone" if reading else None',
        'return "alone"',
        'tests/test_never_off.py::'
        'test_a_turn_on_with_no_usable_reading_is_read_by_the_plan_once_the_reading_is_back[20]',
    ),
    # The heads come back to the plan in the select's mode when an exit ends (review 19).
    'C116': Mutant(
        "the Coordinator switch back on leaves the planned mode unset until the next plan, so a "
        "turn-on is read against a pick on the select that is then undone, and the guard has to "
        "stop its park (review 19)", '_back_in_plan',
        'self._planned_mode = arbitration_mode(self.current_shared_mode)',
        'pass',
        'tests/test_leave_alone.py::'
        'test_a_turn_on_just_after_the_coordinator_switch_is_back_on_is_read_against_the_mode_it_came_back_in'
        '[after-back-on-turned-off-while-off]',
    ),
    'C117': Mutant(
        "the end of a fixed standby park leaves the planned mode unset until the next plan, so a "
        "turn-on is read against a pick on the select that is then undone, and the guard has to "
        "stop its park (review 19)", '_evaluate_inhibit',
        'elif released:\n            # The end of a fixed park',
        'elif False:\n            # The end of a fixed park',
        'tests/test_never_off.py::'
        'test_a_turn_on_just_after_a_standby_hold_is_read_against_the_mode_the_hold_ended_in[shortest]',
    ),
    'C118': Mutant(
        "a room an exit takes out of the left-alone memory is not recorded as parked until a plan "
        "says so, so after an exit no compute saw a switch cannot take its head when a person "
        "turns it on (fix round 19)", '_forget_left_alone',
        'self._park_reasons.setdefault(slug, "not_driving")',
        'pass',
        'tests/test_never_off.py::'
        'test_a_turn_on_after_a_standby_hold_no_compute_saw_is_taken_by_a_switch_as_a_parked_head_is'
        '[the-other-mode-pressed-then-picked]',
    ),
    'C119': Mutant(
        'a person changes the record before the adoption delay', 'classify_report',
        'actor = EXTERNAL',
        'actor = EXTERNAL\n            confirmed = confirmed.with_value(name, value)',
        'tests/test_head_write_state.py::test_a_persons_change_waits_for_the_adopt_hold_to_count',
    ),
    'C120': Mutant(
        'a baseline outlives its own field', 'classify_report',
        'name in pending.unconfirmed and name not in pending.baseline_cleared',
        'name not in pending.baseline_cleared',
        'tests/test_head_write_state.py::test_the_value_before_a_write_is_its_baseline_only_while_that_field_is_in_flight',
    ),
    'C121': Mutant(
        'a refused local ESPHome setpoint is still expected', 'unsent',
        'return name == "temperature" and self._esphome(climate_id)',
        'return False',
        'tests/test_parked_setpoint.py::test_a_press_at_a_refused_value_inside_its_echo_wait_is_a_persons',
    ),
    'C122': Mutant(
        'a displaced repeat is counted only once', '_keep',
        'kept.append((value, copy.until, group, copy.call))',
        'if not any(item[0] == value for item in kept):\n        kept.append((value, copy.until, group, copy.call))',
        'tests/test_head_write_state.py::test_two_sent_copies_of_one_value_are_two_displaced_writes',
    ),
    'C123': Mutant(
        'confirming a write forgets displaced copies', 'classify_report',
        'state.last_confirmed_wall = now_wall',
        'state.preempted.clear()\n            state.last_confirmed_wall = now_wall',
        'tests/test_head_write_state.py::test_a_displaced_write_outlives_the_write_that_displaced_it',
    ),
    'C124': Mutant(
        'a stop waits for a running head to echo', 'async_deliver',
        'and act not in (MODE_OFF, MODE_FAN_ONLY) and record.blocks_delivery()',
        'and act in (MODE_OFF, MODE_FAN_ONLY) and record.blocks_delivery()',
        'tests/test_one_write_integration.py::test_a_stop_passes_a_lagging_boost_but_handback_waits',
    ),
    'C125': Mutant(
        'a slow local call has no expiry wakeup', 'arm_write_expiry',
        'deadline = next_deadline(record)',
        'deadline = None',
        'tests/test_one_write_integration.py::test_the_wire_carries_only_one_target_at_a_time',
    ),
    'C126': Mutant(
        'a remote departure leaves the fan in flight', 'observe_report',
        'if updated.held and record.release_fan():',
        'if False:',
        'tests/test_one_write_integration.py::test_a_remote_pick_during_boost_is_held_before_the_next_plan',
    ),
    'C127': Mutant(
        'an optimistic echo closes the cloud window', 'classify_report',
        'if window is not None and now < window.window_until:',
        'if window is not None and confirmed_now:\n        window.window_until = now\n    if window is not None and now < window.window_until:',
        'tests/test_head_write_state.py::test_an_optimistic_cloud_echo_leaves_the_window_open',
    ),
    'C128': Mutant(
        'a start forgets the gate on an unowned fan speed', 'reconcile_startup',
        'if reading.get(HEAD_WRITE_FAN) != fan:',
        'if False:',
        'tests/test_one_write_integration.py::test_a_start_dropping_a_speed_keeps_the_fan_gate',
    ),
    'C129': Mutant(
        'a waiting setpoint also waits for a dropped fan speed', '_settle',
        'if state.desired_deferred and not state.blocks_delivery():',
        'if state.desired_deferred and not state.blocks_delivery() and state.dropped_fan is None:',
        'tests/test_one_write_integration.py::test_a_dropped_fan_speed_does_not_hold_up_a_waiting_setpoint',
    ),
    'C130': Mutant(
        'a delivery arms an expiry wakeup while its replies come in', 'arm_write_expiry',
        'if current is not None and current.owner is self.deliveries:',
        'if False:',
        'tests/test_one_write_integration.py::test_a_wakeup_waits_for_this_coordinators_delivery_not_an_older_ones',
    ),
    'C131': Mutant(
        'a target put back while a write is in flight is forgotten', 'async_deliver',
        'record.desired_deferred = record.blocks_delivery()',
        'record.desired_deferred = record.blocks_delivery() and bool(self._calls(act, low, high))',
        'tests/test_one_write_integration.py::test_a_target_put_back_before_the_first_reply_still_wins',
    ),
    'C132': Mutant(
        'a setpoint shown exactly as sent is not its echo', 'same_as',
        'shown == sent or grid.already_at(shown, sent)',
        'grid.already_at(shown, sent)',
        'tests/test_one_write_integration.py::test_a_head_showing_exactly_what_was_sent_has_shown_it',
    ),
    'C133': Mutant(
        'a speed dropped at a start holds back no other speed', 'blocks_fan',
        'self.dropped_fan is not None and self.dropped_fan[0] != token',
        'False',
        'tests/test_one_write_integration.py::test_a_speed_dropped_at_a_start_holds_the_next_speed_until_its_deadline',
    ),
    'H1': Mutant(
        'the hold no longer gates a change', 'shared_mode',
        'if proposed != current and allowed and (standoff or not still):',
        'if proposed != current and (standoff or not still):',
        'tests/test_modehold_properties.py::test_arbitration_property[hold_blocks_every_change-ROOMS3]',
    ),
    'H2': Mutant(
        'votes count while a room is mid-run', 'arbitrate',
        'gate_open = commanding_silent and not engaged',
        'gate_open = commanding_silent',
        'tests/test_modehold_properties.py::test_arbitration_property[vote_never_beats_a_call_or_a_run-ROOMS3]',
    ),
    'H3': Mutant(
        'Comfort priority crosses tiers', '_rank',
        'return (demand.priority[0], -comfort_boost(demand), demand.priority[1])',
        'return (-comfort_boost(demand), demand.priority[0], demand.priority[1])',
        'tests/test_modehold_properties.py::test_arbitration_property[highest_rank_decides-ROOMS3]',
    ),
    'H4': Mutant(
        'a vote change is exempt with the gate shut', 'arbitrate',
        'read_only = full != plain and gate_open',
        'read_only = full != plain',
        'tests/test_modehold_properties.py::test_arbitration_property[exempt_only_with_the_gate_open-ROOMS3]',
    ),
    'H5': Mutant(
        'by_safety ignores the direction', 'arbitrate',
        'd.direction == full and d.priority[0] <= PRIORITY_SAFETY for d in active',
        'd.priority[0] <= PRIORITY_SAFETY for d in active',
        'tests/test_modehold_properties.py::test_arbitration_property[by_safety_means_a_safety_want_agrees-ROOMS3]',
    ),
    'H6': Mutant(
        'Resting mode ignored', 'shared_mode',
        'rest = resting if resting in (MODE_COOL, MODE_HEAT) else current',
        'rest = current',
        'tests/test_modehold_properties.py::test_arbitration_property[nothing_calling_rests-ROOMS3]',
    ),
    'H7': Mutant(
        'a stored time in the future holds longer', 'mode_change_stamp',
        'ago = max(0.0, wall - stored)',
        'ago = wall - stored',
        'tests/test_modehold_properties.py::test_a_start_keeps_what_is_left_of_the_hold_and_never_more',
    ),
    'H8': Mutant(
        'an unreadable record holds nothing', 'mode_record',
        '    return ModeRecord(changed_at=now, **shared), True',
        '    return ModeRecord(changed_at=None, **shared), True',
        'tests/test_modehold_properties.py::test_a_start_reads_the_record_or_holds_the_full_window',
    ),
    'H9': Mutant(
        "a room's run in the voted mode is not stamped", 'mode_write_back',
        'stamp=True,',
        'stamp=False,',
        'tests/test_modehold_findings.py::test_f2_a_reload_forgets_that_a_room_now_runs_in_the_voted_mode[control_no_reload]',
    ),
    'H10': Mutant(
        'Resting mode always heat', 'shared_mode',
        'rest = resting if resting in (MODE_COOL, MODE_HEAT) else current',
        'rest = MODE_HEAT',
        'tests/test_modehold_findings.py::test_f1_resting_mode_takes_the_mode_from_a_room_still_running[control_last_used]',
    ),
    'H11': Mutant(
        'the select does not restore the mode', 'async_added_to_hass',
        '                if last.state in _OPTIONS:\n                    restored = last.state',
        '                if last.state in _OPTIONS:\n                    pass',
        'tests/test_hold_promises.py::test_a_start_takes_the_newer_of_the_record_and_the_restore_data[record_without_a_mode]',
    ),
    'H12': Mutant(
        'Resting mode takes the mode from a run', 'arbitrate',
        '    if running:\n        resting = None',
        '    if False:\n        resting = None',
        'tests/test_modehold_findings.py::test_f1_resting_mode_takes_the_mode_from_a_room_still_running[finding]',
    ),
    'H13': Mutant(
        'the plan never says a room runs in the shared mode', 'decide',
        '    running = current in held_engages\n',
        '    running = False\n',
        'tests/test_hold_promises.py::test_resting_mode_waits_for_the_run_then_rests',
    ),
    'H14': Mutant(
        'a start forgets that votes chose the mode', 'resumed_mode',
        '        mode, by_votes = record.mode, record.by_votes\n',
        '        mode, by_votes = record.mode, False\n',
        'tests/test_hold_promises.py::test_a_restart_keeps_that_votes_chose_the_mode[2]',
    ),
    'H15': Mutant(
        'a change votes made is not written to the record', 'mode_write_back',
        'stamp=not by_hands_off or reversed_left_alone,\n            record=True,',
        'stamp=not by_hands_off or reversed_left_alone,\n            record=False,',
        'tests/test_modehold_findings.py::test_f2_a_reload_forgets_that_a_room_now_runs_in_the_voted_mode[finding]',
    ),
    'H16': Mutant(
        "the select's restore data always beats the record", 'resumed_mode',
        '        or record.mode_at >= restored_at\n',
        '        or False\n',
        'tests/test_modehold_findings.py::test_f3_a_crash_soon_after_a_change_restores_the_old_mode_inside_the_hold[finding]',
    ),
    'H17': Mutant(
        'the record always beats newer restore data', 'resumed_mode',
        '        or record.mode_at >= restored_at\n',
        '        or True\n',
        'tests/test_hold_promises.py::test_a_start_takes_the_newer_of_the_record_and_the_restore_data[restore_data_newer]',
    ),
    'H18': Mutant(
        'a paused room still votes', 'decide',
        '        if room.paused:\n            demand, engage = DEMAND_NEUTRAL, ENGAGE_SATISFIED\n',
        '        if False:\n            demand, engage = DEMAND_NEUTRAL, ENGAGE_SATISFIED\n',
        'tests/test_door_window.py::test_a_paused_room_never_votes',
    ),
    'H19': Mutant(
        'a pause restamps the hold', '_transition',
        '            record.paused_at = now\n',
        '            record.paused_at = now\n            self._host._stamp_mode_change()\n',
        'tests/test_door_window.py::test_a_pause_and_a_resume_never_touch_the_hold',
    ),
    'H20': Mutant(
        'no reading starts a pause', 'opening_state',
        '    return OPENING_PAUSED if paused else OPENING_CLOSED\n',
        '    return OPENING_PAUSED\n',
        'tests/test_door_window.py::test_no_reading_never_starts_a_pause_and_never_ends_one[unavailable]',
    ),
    'H21': Mutant(
        "a person's change on a paused head is not a takeover", 'take_over',
        '        self._records[zone.slug].override = "manual"\n',
        '        pass\n',
        'tests/test_door_window.py::test_a_manual_change_holds_until_the_window_closes',
    ),
    'H22': Mutant(
        'a pause turns the room Off', '_transition',
        '            record.paused_at = now\n',
        '            record.paused_at = now\n            zone.enable = False\n',
        'tests/test_door_window.py::test_the_rooms_mode_is_never_rewritten_and_off_stays_off',
    ),
    'H23': Mutant(
        'a restart forgets the pause', '__init__',
        '            zone.slug: OpeningRecord.restored((stored or {}).get(zone.climate_id))\n',
        '            zone.slug: OpeningRecord.restored(None)\n',
        'tests/test_door_window.py::test_a_pause_outlives_a_restart',
    ),
    'H24': Mutant(
        'the pause sends the coil-dry fan run first', '_head_apply',
        'return HeadApply(cid, steps=(FanRead(MODE_OFF), Queue(_PAUSE_OFF)))',
        'return HeadApply(cid, steps=(FanRead(MODE_OFF), Queue(replace(_PAUSE_OFF, mode=idle_for(cid, shared.idle_action, head.coil_dry().last_run, head.head, shared.coil_dry_seconds, shared.clock, dry_waiting=head.coil_dry().waiting).idle))))',
        'tests/test_door_window.py::test_open_for_the_open_delay_pauses_straight_to_off',
    ),
    # Leave the head on at target (the WithLeave rules of MXZModeHold.tla).
    'H25': Mutant(
        'a votes-only flip that takes a left-alone head out of its mode is not stamped (ReversalStamped)',
        'mode_write_back',
        'stamp=not by_hands_off or reversed_left_alone,',
        'stamp=not by_hands_off,',
        'tests/test_leave_alone_plan.py::test_a_votes_only_flip_that_parks_a_left_alone_head_starts_the_hold',
    ),
    'H26': Mutant(
        'a room stays left alone in the old mode after a flip (AloneInSharedMode)', 'decide',
        'if alone_in == state:\n                kept[slug] = state',
        'if True:\n                kept[slug] = alone_in',
        'tests/test_leave_alone_plan.py::test_after_a_park_the_room_stays_parked_until_its_next_run_ends',
    ),
    'H27': Mutant(
        'a left-alone room may call the other way (AloneHasNoCall)', 'kept_from_leaving',
        '(demand != DEMAND_NEUTRAL or engage != ENGAGE_SATISFIED, "calling")',
        '(engage != ENGAGE_SATISFIED, "calling")',
        'tests/test_leave_alone_plan.py::test_a_run_that_ends_with_a_call_the_other_way_is_not_left_alone',
    ),
    'H28': Mutant(
        'a parked head is turned on to idle in the shared mode (NoWakeToIdle)', 'left_alone',
        'elif room.head == planned and (ended == planned or seeded):',
        'elif True:',
        'tests/test_leave_alone_plan.py::test_after_a_park_the_room_stays_parked_until_its_next_run_ends',
    ),
    'H29': Mutant(
        'a room without the option is left alone', 'may_leave',
        'return room.leave_alone and kept_from_leaving(',
        'return kept_from_leaving(',
        'tests/test_properties_mode.py::test_with_no_room_flagged_decide_matches_the_recorded_parity_cases',
    ),
    'H30': Mutant(
        "every room's run is read from its head's action", '_seed_latch',
        'run = head_run(head, room.action, by_action=room.leave_alone)',
        'run = head_run(head, room.action, by_action=True)',
        'tests/test_properties_mode.py::test_with_no_room_flagged_the_leave_alone_inputs_decide_nothing',
    ),
    'H31': Mutant(
        'a votes-only flip on the first compute after a start, that parks a head the start found '
        'left on, is not stamped (ReversalStamped)', 'decide',
        'was = {**found, **{room.slug: left[room.slug] for room in rooms if room.slug in left}}',
        'was = {room.slug: left[room.slug] for room in rooms if room.slug in left}',
        'tests/test_leave_alone_plan.py::test_a_votes_only_flip_on_the_first_compute_after_a_start_starts_the_hold',
    ),
    'H32': Mutant(
        "a head is left alone in a mode its lockout holds off", 'left_alone',
        'return None if locked_out(mode, shared.limits) else mode',
        'return mode',
        'tests/test_leave_alone_plan.py::test_a_lockout_takes_a_left_alone_room_out',
    ),
    'H33': Mutant(
        "a target write's re-seed does not count as a seed from the head, so a head it finds on "
        "in the shared mode with no run is parked (review 2, finding 3)", '_seed_latch',
        '            else ""\n        )\n        return True',
        '            else ""\n        )\n        return False',
        'tests/test_leave_alone_plan.py::test_a_target_write_during_a_run_leaves_alone_a_head_found_idling_in_the_mode',
    ),
    'H34': Mutant(
        "a person's fan_only at a left-alone head is put back in the shared mode (review 2, finding 2)",
        'left_alone',
        "    if room.head == MODE_FAN_ONLY:\n        # A person's fan_only at the head takes it out (:func:`keeps_fan_only`).\n        return None\n",
        "",
        'tests/test_leave_alone_plan.py::test_a_fan_only_press_at_a_left_alone_head_takes_it_out_and_keeps_fan_only',
    ),
    'H35': Mutant(
        'a fan_only the plan keeps is parked by the idle action', '_head_apply',
        'kept = state if left else MODE_FAN_ONLY if room.kept_fan_only else None',
        'kept = state if left else None',
        'tests/test_leave_alone_plan.py::test_the_fan_only_is_kept_until_the_room_next_runs_and_that_run_end_leaves_it_alone',
    ),
    'H36': Mutant(
        'a kept fan_only is forgotten after one compute', 'keeps_fan_only',
        'return room.head == MODE_FAN_ONLY and (was is not None or kept)',
        'return room.head == MODE_FAN_ONLY and was is not None',
        'tests/test_leave_alone_plan.py::test_the_fan_only_is_kept_until_the_room_next_runs_and_that_run_end_leaves_it_alone',
    ),
    # Review 3, finding 2: rules no test failed without.
    'H37': Mutant(
        'a room in Dry stays left alone while the shared mode stays', 'kept_from_leaving',
        '(dry, "dry"),',
        '(False, "dry"),',
        'tests/test_leave_alone_plan.py::test_dry_takes_a_left_alone_room_out_when_the_mode_stays',
    ),
    'H38': Mutant(
        "a seed's head on in the shared mode counts as left on in a room without the option",
        'decide',
        'if seeded and not prior_engage and room.leave_alone and room.head == planned:',
        'if seeded and not prior_engage and room.head == planned:',
        'tests/test_leave_alone_plan.py::test_a_seed_in_a_room_without_the_option_reverses_nothing',
    ),
    'H39': Mutant(
        "a head a seed finds running counts as left on", 'decide',
        'if seeded and not prior_engage and room.leave_alone',
        'if seeded and room.leave_alone',
        'tests/test_leave_alone_plan.py::test_a_head_a_seed_finds_running_is_in_its_run_not_left_alone',
    ),
    'H40': Mutant(
        'any flip with a room left alone counts as a reversal, one back to its mode included',
        'decide',
        'left_alone_reversed=state != current and current in was.values(),',
        'left_alone_reversed=state != current and bool(was),',
        'tests/test_leave_alone_plan.py::test_a_flip_back_to_the_mode_a_room_is_left_alone_in_reverses_nothing',
    ),
    # Finish-first: twins of FinishKept and WaitCapped in verification/modehold/MXZModeHold.tla.
    'H41': Mutant(
        'an ordinary call takes the mode from a running room (finish-first off)', 'settle',
        'return finished, True, False',
        'return plain, True, False',
        'tests/test_finish_first.py::test_a_running_room_finishes_before_an_opposite_call_takes_the_mode',
    ),
    'H42': Mutant(
        'a safety want waits for a run like an ordinary call', 'finish_holds',
        'not d.read_only and d.priority[0] > PRIORITY_SAFETY and d.direction not in (None, current)',
        'not d.read_only and d.direction not in (None, current)',
        'tests/test_finish_first.py::test_a_safety_priority_room_takes_the_mode_from_a_running_room_at_once',
    ),
    'H43': Mutant(
        'the wait cap never lets a call in', 'cut_in',
        'if (shared.waited or 0.0) >= shared.finish_wait:',
        'if False:',
        'tests/test_finish_first.py::test_the_time_cap_lets_the_waiting_call_in',
    ),
    'H44': Mutant(
        'a start forgets the wait', 'restored_wait',
        'return None if since is None else FinishWait(mode=mode, since=since, wall=started, rooms=rooms)',
        'return None',
        'tests/test_finish_first_ha.py::test_a_restart_keeps_the_wait_clock',
    ),
    'H45': Mutant(
        'the wait is not stored', 'wait_keys',
        'return {FINISH_WAIT_SINCE_KEY: since, FINISH_WAIT_MODE_KEY: mode, FINISH_WAIT_FOR_KEY: list(rooms)}',
        'return {}',
        'tests/test_finish_first_ha.py::test_a_restart_keeps_the_wait_clock',
    ),
    'H46': Mutant(
        "a dual-setpoint caller's distance is measured from its midpoint", 'off_target',
        'return room.heat_target - room.temp',
        'return room.target - room.temp',
        'tests/test_finish_first.py::test_a_dual_setpoint_caller_measures_its_distance_from_heat_to',
    ),
    'H47': Mutant(
        'the wait clock starts afresh after room order keeps the call out for a compute', 'decide',
        'standing = bool(running_rooms) and any(finish_holds(d, current) for d in entries)',
        'standing = waiting',
        'tests/test_finish_first_ha.py::test_the_running_rooms_own_call_coming_back_does_not_restart_the_wait',
    ),
    'H48': Mutant(
        'a start with the running head late hands the mode over before the head reports', 'vouched_run',
        'room.slug in startup and startup[room.slug] is None and room.slug in shared.waited_for',
        'False',
        'tests/test_finish_first_ha.py::test_a_restart_with_the_running_head_late_keeps_the_mode_and_the_wait',
    ),
    'H49': Mutant(
        "a dual-setpoint cool caller's distance is measured from Heat to", 'off_target',
        'return room.temp - room.cool_target',
        'return room.temp - room.heat_target',
        'tests/test_finish_first.py::test_a_dual_setpoint_caller_measures_its_distance_from_cool_to',
    ),
    'H50': Mutant(
        'the cap wakeup stays armed where room order keeps the call out, also once the cap ran out',
        'finish_left',
        'waited = None if wait is None or not waiting else wait.waited(mode, clock)',
        'waited = None if wait is None else wait.waited(mode, clock)',
        'tests/test_finish_first_ha.py::test_once_the_cap_has_run_out_while_room_order_keeps_the_mode_nothing_wakes',
    ),
    'H51': Mutant(
        'a start vouches for every late head while a wait runs, not only the rooms it was for',
        'vouched_run',
        'room.slug in startup and startup[room.slug] is None and room.slug in shared.waited_for',
        'room.slug in startup and startup[room.slug] is None and bool(shared.waited_for)',
        'tests/test_finish_first_ha.py::test_a_late_head_whose_room_never_ran_is_not_waited_for',
    ),
    'H52': Mutant(
        'the wait keeps the rooms it began with as runs end or begin', 'track_wait',
        'return wait if wait.rooms == rooms else replace(wait, rooms=rooms)',
        'return wait',
        'tests/test_finish_first.py::test_the_wait_clock_keeps_the_rooms_it_waits_for',
    ),
    'H53': Mutant(
        'an Eco call with its season locked out cuts in as a heat-anyway or cool-anyway call',
        'cut_in',
        'if not shared.limits.eco and locked_out(demand, shared.limits):',
        'if locked_out(demand, shared.limits):',
        'tests/test_finish_first.py::test_an_eco_call_waits_like_any_call_whatever_the_lockouts',
    ),

}


@functools.cache
def _functions(text: str) -> dict[str, list[tuple[int, int]]]:
    """Where each function or method is, by name, as offsets into ``text``."""
    starts = [0]
    for line in text.splitlines(keepends=True):
        starts.append(starts[-1] + len(line))
    spans: dict[str, list[tuple[int, int]]] = {}
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            spans.setdefault(node.name, []).append((starts[node.lineno - 1], starts[node.end_lineno]))
    return spans


def locate(root: Path, edit: Mutant | Edit) -> list[tuple[Path, int]]:
    """Every place ``edit.old`` occurs inside a function named ``edit.symbol`` (for a mutant,
    its first change).

    A change applies only where this finds exactly one place.
    """
    found = []
    for path in sorted((root / PACKAGE).rglob("*.py")):
        text = path.read_text()
        for start, end in _functions(text).get(edit.symbol, []):
            at = text.find(edit.old, start, end)
            while at != -1 and at + len(edit.old) <= end:
                found.append((path, at))
                at = text.find(edit.old, at + 1, end)
    return found


def apply(root: Path, mutant: Mutant) -> Path:
    """Break the copy at ``root`` with each of the mutant's changes in turn; return the file the
    first one broke. ValueError unless each change is in exactly one place when it is made."""
    broken = []
    for edit in mutant.edits():
        places = locate(root, edit)
        if len(places) != 1:
            raise ValueError(f"its text is in {len(places)} places in functions named {edit.symbol}, not 1")
        path, at = places[0]
        text = path.read_text()
        path.write_text(text[:at] + edit.new + text[at + len(edit.old):])
        broken.append(path)
    return broken[0]


CAUGHT, NOT_APPLICABLE, MISSED, PROBE_ERROR = "caught", "not applicable", "missed", "probe errors"


@functools.cache
def probe(python: str, needs: Needs) -> str | None:
    """None if the lane of ``python`` has what ``needs`` asks for, else why not.

    RuntimeError if the probe fails or answers anything but "yes" or "no <why>".
    """
    try:
        done = subprocess.run(
            [python, "-I", "-c", needs.probe], capture_output=True, text=True, check=False, timeout=120,
        )
    except (OSError, subprocess.TimeoutExpired) as err:
        raise RuntimeError(f"the probe for {needs.what} did not run: {err}") from err
    answer = done.stdout.strip()
    if done.returncode == 0 and answer == "yes":
        return None
    if done.returncode == 0 and answer.startswith("no ") and answer[3:].strip():
        return answer[3:].strip()
    said = (done.stderr.strip().splitlines() or [answer or "nothing"])[-1]
    raise RuntimeError(f"the probe for {needs.what} exited {done.returncode}: {said}")


def outcome(name: str, python: str, out: Path) -> str:
    """CAUGHT, NOT_APPLICABLE, MISSED or PROBE_ERROR for mutant ``name`` on the lane of ``python``."""
    needs = MUTANTS[name].needs
    if needs is not None:
        try:
            why = probe(python, needs)
        except RuntimeError as err:
            print(f"FAIL code {name}: {err}", flush=True)
            return PROBE_ERROR
        if why is not None:
            print(f"N/A  code {name} not run on this lane: needs {needs.what} {why}", flush=True)
            return NOT_APPLICABLE
    return CAUGHT if run(name, python, out) else MISSED


def verdict(outcomes: dict[str, str]) -> tuple[str, int]:
    """The counts line and the exit status for a run's outcomes, by mutant id."""
    count = {kind: [name for name, got in outcomes.items() if got == kind]
             for kind in (CAUGHT, NOT_APPLICABLE, MISSED, PROBE_ERROR)}
    line = ", ".join(f"{kind} {len(names)}" + (f" ({' '.join(names)})" if names and kind != CAUGHT else "")
                     for kind, names in count.items())
    if count[MISSED] or count[PROBE_ERROR]:
        return f"{line}\nMUTANTS_MISSED", 1
    if not count[CAUGHT]:
        return f"{line}\nMUTANTS_NONE_APPLICABLE", 1
    return f"{line}\nMUTANTS_ALL_CAUGHT", 0


def run(name: str, python: str, out: Path) -> bool:
    """Break a scratch copy with mutant ``name`` and run its test there; True if the test failed.

    It does not probe ``needs``. tools/formal_area.py and verification/verify.py call it for
    mutants that must be caught on every lane, and tests/test_formal_contract.py keeps mutants
    with ``needs`` out of those.
    """
    mutant = MUTANTS[name]
    with tempfile.TemporaryDirectory() as folder:
        copy = Path(folder) / "repo"
        shutil.copytree(ROOT, copy, ignore=shutil.ignore_patterns(".git", "__pycache__", ".hypothesis"))
        try:
            broken = apply(copy, mutant)
        except ValueError as err:
            print(f"FAIL code {name}: {err}: re-anchor it", flush=True)
            return False
        done = subprocess.run(
            [python, "-m", "pytest", "-p", "no:cacheprovider", "-q", "--show-capture=no", "--tb=line", mutant.test],
            cwd=copy, capture_output=True, text=True, check=False,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
    (out / f"code-{name}.out").write_text(done.stdout + done.stderr)
    tail = done.stdout.strip().splitlines()[-1] if done.stdout.strip() else ""
    caught = done.returncode == 1 and "failed" in tail
    where = broken.relative_to(copy).as_posix()
    print(f"{'OK  ' if caught else 'FAIL'} code {name} ({mutant.what}; {where} {mutant.symbol}): "
          f"exit {done.returncode}, {tail}", flush=True)
    return caught


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("only", nargs="*", help="mutant ids (default: all)")
    parser.add_argument("--out", type=Path, help="where each run's pytest output is kept (default: a temp folder)")
    args = parser.parse_args()
    unknown = sorted(set(args.only) - set(MUTANTS))
    if unknown:
        sys.exit(f"no such mutant: {' '.join(unknown)}")
    python = os.environ.get("MXZ_PYTHON")
    if not python:
        sys.exit("set MXZ_PYTHON to a lane venv's python with hypothesis in it")
    out = args.out or Path(tempfile.mkdtemp(prefix="mxz-code-mutants-"))
    out.mkdir(parents=True, exist_ok=True)
    print(f"output in {out}", flush=True)
    outcomes = {name: outcome(name, python, out) for name in args.only or MUTANTS}
    summary, status = verdict(outcomes)
    print(summary, flush=True)
    return status


if __name__ == "__main__":
    raise SystemExit(main())
