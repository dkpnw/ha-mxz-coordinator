# Architecture rules

Three rules for changes to `custom_components/mxz_coordinator`. A reviewer holds each PR
to them; the import check below holds the module boundaries in CI, and the timer check holds
every wait on the clock.

During the [decision-review trial](decision-review-trial.md), the reviewer also
reviews each decision the PR introduces or changes.

1. **Each durable value has one obvious writer.** A stored record, restore data, or an
   option has one module and one function that writes it; everything else reads it or
   asks that owner. For example, only `OpeningPause` in `openings.py` writes and removes
   the door/window store.
2. **New work adds isolated files rather than branches in shared roots.** A new concern
   goes in its own module, which owns its state, its wakeups and its stored record, and
   reaches the coordinator through a `Protocol` it declares (as `openings.py` does with
   `OpeningHost`). Its wakeups are named waits on the clock (`host.clock.call_later`). It does not grow `coordinator.py`, `config_flow.py` or `logic.py` with
   another set of branches. See [How the coordinator is split](DEVELOPMENT.md#how-the-coordinator-is-split).
3. **Exceptions are narrow, explicit, and reviewed as architecture changes.** An exception
   names one importer and one imported module, says whether it is for type hints only,
   and gives its reason. A PR that adds, widens or removes one says so in its description,
   and is reviewed as a change to the architecture, not as a detail of the feature.

## Head commands and reports

Keep one `HeadWriteState` per head in `head_writes.py`. Register each service call
through `DeliveryQueue._async_issue` before the head can answer. Calls in the same
delivery can share one pending write. A handler return only updates command status.
Use `classify_report` once per report, before fan and adoption decisions, so the
same change cannot confirm two writes.

- `LocalDriver` checks `blocks_delivery()` before ordinary heating or cooling.
  Recompute from current inputs when the wait ends. Keep stop and safety commands
  independent of that wait, including retries and the return to the previous setting.
- `FanHold` owns the manual hold. Its fan record and the Fan auto switch's restore
  data decide who controls the fan. A pending fan field records what can still arrive.
- Schedule local echo expiry on the coordinator clock as `head_write_expiry`,
  keyed by head. Keep the parked-setpoint guard's own wait separate. Cloud and
  generic heads use their batch timer and their full confirmation window.

See [the write and adoption rules](STATE-MACHINES.md#311-changes-made-at-a-head-and-the-head-write-ledger)
and `tests/test_one_write_integration.py` for the cases where a call can go ahead.

## The import check

`tools/import_bounds.py` is the one place the layers and exceptions are written. Each
module of the integration sits in one layer and imports only from layers below its own.
`const.py`, `units.py`, `logic.py`, `cloud.py`, `grid.py`, `parked_setpoint.py`, `leave_alone.py`, `head_writes.py`, `plan.py`, `planner.py`, `fan_latch.py`, `resume.py`, `timing.py`, `never_off.py`, `room_request.py` and `last_change.py` also import only the standard library,
so their math runs without Home Assistant. `sim_timing.py` is standard library too, and is for a simulator
only (`SIMULATOR_ONLY`): no module of the integration may import it.

The check fails when:

- a module imports from its own layer or a layer above it, by any form of import:
  relative or absolute, inside a function, or under `TYPE_CHECKING`;
- a module has no layer, or a layer names a module that has no file;
- a module imports a `SIMULATOR_ONLY` module;
- an exception no longer matches an import of its kind, so it is removed or narrowed
  when its reason goes away.

It does not see an import built at run time (`importlib`, `__import__`), and it does not
bound `tests/` or `tools/`.

`tests/test_import_bounds.py` runs it in every full pass of `tests/`: the CI pytest jobs
(ordinary and fresh-boot, on every lane) and the Quality coverage job. A forbidden import
turns those jobs red. To run it alone, with no
Home Assistant installed: `python3 tools/import_bounds.py`.

## The timer check

`tools/raw_timers.py` fails when any module of the integration other than `clock.py` names
Home Assistant's `async_call_later`: an import, an alias, an attribute or a call, at module
level or inside a function. Its message says to schedule the wait on `coord.clock.call_later`
instead. A wait there has a name and is cancelled when the coordinator retires; tests read it
and run it on the coordinator's clock without patching Home Assistant; and a wait that must
outlast a reload is timed from a stored record and armed again at the start, as the mode-change
hold is (PR #64). It does not see a name built at run time (`getattr` with a string), and it
does not bound `tests/` or `tools/`.

`tests/test_raw_timers.py` runs it in the same jobs as the import check. To run it alone:
`python3 tools/raw_timers.py`.

## The timing equality check

`tools/timing_equality.py` fails when `==` or `!=` compares a timing value in the integration
or in `tests/`. A timing value is a clock read (`coord.clock()`, `loop.time()`, `asyncio.get_running_loop().time()`,
`time.monotonic()`, `.timestamp()`), a name or attribute that holds one by MXZ's naming
(`deadline`, `sent_at`, `hold_until` and the other suffixes listed in the tool), a call of a
function or method so named (`guard.next_due(head)`, `next_deadline(state)`), an item of a
container so named, or arithmetic with one of these in it. The check includes calculated
delays (`mode_hold_remaining`, `hold_ends_in`, `hold_end_delay`, `fresh_delay`, `wait_for_slot`),
wakeup `.delay` values and numeric deadline and recovery keys (`lost_at`, `valid_since`,
`recovery_until`, `startup_until`, `pending_start_at`). Both indexing and `.get()` count as lookups.
The check follows simple assignments within a function, including `now = coord.clock()`,
`coord._waited()`, `loss.loss_time(...)` and `row.hold_left()`. It also checks lists
of deadlines calculated from the simulator’s `hold_left` field. Clock samples keep
their units when a callback appends them to a list and a helper returns it. Compare
elapsed times from indexing or `pairwise` with a tolerance and check counts exactly.
The same rule covers the result of `min` or `max` on timing values and comparisons
inside comprehensions, including filters and generator expressions.
For `idle_park` and
`rebuilt_last_run`, compare the mode exactly and the time with `time_approx`. The same
rule applies to the time fields in `LastRun`, `ModeStamp` and `Arm`, even inside a tuple.
A record built in a comparison is checked by its keywords: `FinishWait(mode="cool", since=100.0,
wall=5000.0, rooms=(...))` and `SensorRecovery(lost_at=10.0, startup_until=100.0, ...)` are
refused, and each time field takes `time_approx` (`since=time_approx(100.0)`). The check reads
any class called by its capitalised name and any keyword named as a timing value. It cannot
name a positional argument, so outside `Copy`, `Arm`, `ModeStamp` and `LastRun` write the
time fields of a record you compare as keywords.
This includes `stamp.wall`, names ending in `_wall` or `_clock`, and the time in
`step.run`, `coord._last_active[head]` and `last_run`.
Compare startup hold deadlines, sensor cutoffs, `Copy.until` and the second field
of preempted, displaced and refused write records with `time_approx`. Keep the
written value, group and call number exact.
A string key alone tells us nothing about the value's type. Use an `_iso`
suffix for variables that hold published timestamp strings. Two float times built by
different arithmetic need not be equal: `(sent_at + wait) - sent_at` is not `wait` once
`sent_at` is large, which is how an assert that passed on every lane failed in the coverage job
(PR #197). Compare with a stated tolerance instead: `pytest.approx(x, abs=...)`, the suite's
`time_approx(x)` from `tests/clocks.py`, or `math.isclose`. A comparison with text, None or a
bool is not refused, and datetimes are exact and are not timing values here. Tuple, list and
dict literals are looked into: `(a.deadline, b) == (560.0, c)` is refused as
`a.deadline == 560.0` is, and is fixed the same way, `(a.deadline, b) == (time_approx(560.0), c)`.

A comparison that must stay exact says why in a comment on its line:
`# timing-eq-ok: <reason>`. A marker with no reason, or on a line where nothing is refused,
is itself a violation, so a marker is removed when what it allowed goes away.

`tests/test_timing_equality.py` runs it in the same jobs as the import check. To run it alone:
`python3 tools/timing_equality.py`.

Rules 1 and 2 are not checked by a machine; review holds them.
