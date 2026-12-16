"""No exact float equality on timing values (tools/timing_equality.py, docs/ARCHITECTURE-RULES.md).

The first test is the gate on the real tree. Each refusal below adds code to a real file's
source and expects exactly the violation it makes. The allowance (a ``# timing-eq-ok:``
marker with a reason) is checked both ways: it allows the line it is on, and it is refused
when it has no reason or allows nothing.
"""

import ast
import re

import pytest

from tools import timing_equality
from tools.timing_equality import MARKER, WHY, read_sources, violations

SOURCES = read_sources()
PRODUCT = "custom_components/mxz_coordinator/delivery.py"
TEST = "tests/test_clock.py"


def added(path, code):
    """The real source of ``path`` with ``code`` appended, and the appended code's first line
    number. Only that file is checked: the gate above covers the rest of the tree."""
    text = SOURCES[path]
    if not text.endswith("\n"):
        text += "\n"
    return {path: text + code}, text.count("\n") + 1


def test_no_timing_value_is_compared_exactly():
    assert violations(SOURCES) == []


def test_every_file_in_scope_is_checked():
    on_disk = {
        path.relative_to(timing_equality.ROOT).as_posix()
        for scope in timing_equality.SCOPES
        for path in (timing_equality.ROOT / scope).rglob("*.py")
        if "__pycache__" not in path.parts
    }
    assert set(SOURCES) == on_disk
    assert {PRODUCT, "custom_components/mxz_coordinator/clock.py", TEST, "tests/test_timing_equality.py"} <= on_disk


def test_the_message_says_why_and_what_to_do():
    assert WHY.startswith("Do not compare timing values with == or !=.")
    assert "PR #197" in WHY
    assert "pytest.approx" in WHY
    assert MARKER in WHY


@pytest.mark.parametrize(("path", "code", "lines"), [
    (PRODUCT, "def late(self):\n    return self.deadline == self.clock()\n", [1]),
    (PRODUCT, "def late(sent_at, now):\n    return sent_at != now\n", [1]),
    (PRODUCT, "def late(loop, due):\n    return loop.time() == due\n", [1]),
    (PRODUCT, "import time\n\n\ndef late(x):\n    return time.monotonic() == x\n", [4]),
    (PRODUCT, "def late(hold_until, wait):\n    return hold_until - wait == 0.0\n", [1]),
    (PRODUCT, "def late(fresh_deadline, slug):\n    return fresh_deadline[slug] == 3.0\n", [1]),
    (TEST, "def test_late(state):\n    assert state.window_until == 5.0\n", [1]),
    (TEST, "def test_late(row, stamp):\n    assert row.sent_at - stamp == 30.0\n", [1]),
    (TEST, "def test_late(sample):\n    assert sample.timestamp() + 60 == 1.0\n", [1]),
    (TEST, "def test_late(a, b):\n    assert a + b == a.expires\n", [1]),
    (TEST, "def test_late(a, at):\n    assert 1.0 < a == at\n", [1]),
    (TEST, "def test_late(x, y):\n    assert x.deadline == 1.0\n    assert y.deadline != 2.0\n", [1, 2]),
    # Review 3, finding 3: a call of a function or method named like a timing value returns one.
    (TEST, "def test_late(guard):\n    assert guard.next_due('climate.a') == 1000.0 + 60\n", [1]),
    (TEST, "def test_late(guard):\n    assert guard.next_due('climate.a') != 5.0\n", [1]),
    (TEST, "def test_late(started_at):\n    assert started_at() == 5.0\n", [1]),
    (PRODUCT, "def late(self):\n    return self.hold.expires_mono() == self.deadline_for(1)\n", [1]),
    (TEST, "assert coord._start_holds.get(slug) != 90.1", [0]),
    (TEST, "assert loss.cutoff == 100.0", [0]),
    (TEST, "assert pending.field_copies('fan') == (Copy(cleanup_at + ECHO_TIMEOUT, call),)", [0]),
    (TEST, "assert copy != Copy(until=60.3, call=2)", [0]),
    (TEST, "assert state.preempted == {'fan': [('high', 60.3, 1, 2)]}", [0]),
    (TEST, "assert state.refused['fan'] != [('high', 0.3 + ECHO_TIMEOUT)]", [0]),
    (TEST, "assert displaced(state)['fan'][0][1] == 60.3", [0]),
    (PRODUCT, "assert copies != (Copy(deadline, 0),)", [0]),
    (TEST, "assert [entry[:2] for entry in state.preempted['fan']] == [('high', 60.0)]", [0]),
    (TEST, "assert [entry[1] for entry in state.refused['fan']] == [60.0]", [0]),
    (TEST, "assert pending.field_copies('fan')[0][0] != 60.0", [0]),
    (TEST, "assert state.preempted['t'][0] == (70, 60, 1, 2)", [0]),
    (TEST, "assert pending.field_copies('t') == ((60, 1),)", [0]),
    (TEST, "reload_clock = time.monotonic()\nassert seeded[1] == reload_clock\n", [1]),
    (TEST, "def test_late(x):\n    assert (x.next_due(1), 'heat') == (5.0, 'heat')\n", [1]),
])
def test_an_exact_comparison_of_a_timing_value_is_refused(path, code, lines):
    sources, first = added(path, code)
    assert violations(sources) == [f"{path}:{first + line}: {WHY}" for line in lines]


@pytest.mark.parametrize("code", [
    "assert pending.field_copies('fan')[0][1] == 2",
    "assert [entry[0] for entry in state.preempted['temperature']] == [70.0]",
    "assert state.preempted['t'][1] == (70, time_approx(60), 1, 2)",
    "assert pending.copies['t'][0] == Copy(time_approx(60), 0)",
    "assert copy == Copy(time_approx(60.3), 2)",
    "assert state.preempted == {'fan': [('high', time_approx(60.3), 1, 2)]}",
    "assert state.refused['fan'][0][0] == 72.0",
    "assert state.preempted['fan'][0][3] == 2",
    "def test_ok(x):\n    assert x.deadline == pytest.approx(5.0, abs=1e-6)\n",
    "def test_ok(x):\n    assert x.deadline == time_approx(5.0)\n",
    "def test_ok(x):\n    assert x.deadline is None\n",
    "def test_ok(x):\n    assert x.deadline == None\n",
    "def test_ok(x):\n    assert x.sent_at == 'pending'\n",
    "def test_ok(row):\n    assert row['sent_at'] == '2026-01-01T00:00:00+00:00'\n",
    "def test_ok(x, stamp):\n    assert x.deadline == stamp.isoformat()\n",
    "def test_ok(x):\n    assert x.deadline < 5.0\n",
    "def test_ok(x):\n    assert x.mode == 'heat'\n",
    "def test_ok(x):\n    assert x.last_changed == x.last_updated\n",
    "def test_ok(guard):\n    assert guard.next_due('climate.a') == time_approx(1060.0)\n",
    "def test_ok(guard):\n    assert guard.next_due('climate.a') is None\n",
    "def test_ok(x):\n    assert x.mode_for('climate.a') == 5.0\n",
])
def test_what_is_not_an_exact_timing_comparison_passes(code):
    sources, _ = added(TEST, code)
    assert violations(sources) == []


@pytest.mark.parametrize("code", [
    "def test_late(a, b, c):\n    assert (a.deadline, b) == (560.0, c)\n",
    "def test_late(a, b):\n    assert [a.sent_at, b] == [1.0, 2.0]\n",
    "def test_late(a):\n    assert ('heat', a.lost_at) != ('heat', 3.0)\n",
    "def test_late(a, b):\n    assert b == (a.deadline, 'x')\n",
    "def test_late(a, deadline):\n    assert a.refused == {'hvac_mode': [('heat', deadline)]}\n",
    "def test_late(a):\n    assert a.deadlines == [1.0, 2.0]\n",
    "def test_late(a, started):\n    assert a.grace_until == {'x': started + 60.0}\n",
    "def test_late(a, b):\n    assert {'x': a.deadline} == {'x': b}\n",
    "def test_late(a, b):\n    assert ((a.deadline, 1), 'x') == ((b, 1), 'x')\n",
    "def test_late(a, b):\n    assert (*a.deadlines, 1) == (b, 1)\n",
], ids=["tuple", "list", "not_equal", "one_literal", "nested_in_dict", "timing_vs_floats", "dict_of_sums",
        "dicts", "nested_tuples", "starred"])
def test_an_exact_comparison_inside_a_container_literal_is_refused(code):
    """Review 2, finding 4: a tuple, list or dict literal is looked into, not passed as text."""
    sources, first = added(TEST, code)
    assert violations(sources) == [f"{TEST}:{first + 1}: {WHY}"]


@pytest.mark.parametrize("code", [
    "def test_ok(a, b):\n    assert (a.deadline, b) == (time_approx(560.0), b)\n",
    "def test_ok(a):\n    assert (a.mode, a.deadline) == ('heat', None)\n",
    "def test_ok(a):\n    assert a.grace_until == {'x': time_approx(60.0)}\n",
    "def test_ok(a):\n    assert a.refused == {'hvac_mode': [('heat', pytest.approx(3.0, abs=1e-6))]}\n",
    "def test_ok(a):\n    assert a.sent_at == ('pending', None)\n",
    "def test_ok(a, b):\n    assert (a.mode, b) == ('heat', 2.0)\n",
    "def test_ok(a):\n    assert a.items == []\n",
], ids=["approx_item", "none_item", "approx_value", "approx_nested", "text_items", "no_timing", "empty"])
def test_a_container_literal_without_an_exact_timing_comparison_passes(code):
    sources, _ = added(TEST, code)
    assert violations(sources) == []


def test_a_marker_with_a_reason_allows_its_line_only():
    code = (
        "def test_exact(x):\n"
        f"    assert x.deadline == 5.0  {MARKER} the stub returns the constant it was given\n"
        "    assert x.deadline == 6.0\n"
    )
    sources, first = added(TEST, code)
    assert violations(sources) == [f"{TEST}:{first + 2}: {WHY}"]


def test_a_marker_without_a_reason_is_refused():
    sources, first = added(TEST, f"def test_exact(x):\n    assert x.deadline == 5.0  {MARKER}\n")
    assert violations(sources) == [f"{TEST}:{first + 1}: a '{MARKER}' marker needs a reason"]


def test_a_stale_marker_is_refused():
    sources, first = added(TEST, f"def test_exact(x):\n    assert x.deadline < 5.0  {MARKER} kept from an old assert\n")
    assert violations(sources) == [f"{TEST}:{first + 1}: a '{MARKER}' marker allows nothing on its line; remove it"]


def test_the_command_line_exits_1_on_a_violation(tmp_path, capsys):
    for scope in timing_equality.SCOPES:
        (tmp_path / scope).mkdir(parents=True)
    late = tmp_path / "tests" / "test_late.py"
    late.write_text("def test_late(x):\n    assert x.deadline == 1.0\n")
    assert timing_equality.main(tmp_path) == 1
    assert capsys.readouterr().out == f"tests/test_late.py:2: {WHY}\n"
    late.write_text("def test_late(x):\n    assert x.deadline < 1.0\n")
    assert timing_equality.main(tmp_path) == 0


def test_the_marker_named_in_a_string_is_no_marker():
    sources, _ = added(TEST, f"WHY = 'say why with {MARKER} on the line'\n")
    assert violations(sources) == []


@pytest.mark.parametrize("expression", [
    'time.monotonic() == saved["deadline"]',
    'loop.time() != timers["primary"]',
    'saved["deadline"] == 1.0',
    "sight.hold_ends_in(400.0, HOLD) == 300.0",
    "hold_end_delay(600.0) == 601.0",
    "fresh_delay([1300.0], 1000.0) == 300.0",
    "dwell_delay(remaining, active=True, allowed=True, held_back=ready) == 301.0",
    "coil_dry_delay(110.0) != 111.0",
    "mode_change_stamp(wall, now, wall) == now",
    "comfort_stale_in(domain, state, age=age, stale_after=limit) == want",
    "dropout_hold(**args) == 90.0",
    "head.wait_for_slot(2045.1) == 14.9",
    "head.wait_for_slot(2045.1) != 14.9",
    "asyncio.get_running_loop().time() == 1.0",
    "room._held_until.get(slug) == 90.0",
    "timers.get('deadline') != 3.5",
    "coord.mode_hold_remaining() == 599.9",
    "coord.mode_hold_remaining() != 599.9",
    "saved['valid_since'] == 90.0",
    "saved.get('lost_at') == 1.0",
    "saved['recovery_until'] != 90.0",
])
def test_exact_clock_and_calculated_delay_comparisons_are_refused(expression):
    sources, first = added(TEST, f"assert {expression}\n")
    assert violations(sources) == [f"{TEST}:{first}: {WHY}"]


@pytest.mark.parametrize("expression", [
    "coord._last_active[head][1] != 600.1",
    "coord._last_active.get(head)[1] == 600.1",
    "stamp.wall == 1700000000.1",
    "pending.sent_wall == 1700000000.1",
    "step.run == (MODE_HEAT, 2000.1)",
    "coord._last_active[head] == (MODE_COOL, 600.1)",
    "step.run[1] == 2000.1",
    "last_run[1] != 2000.1",
    "idle_park(action, last_run, 600, now) == (MODE_FAN_ONLY, 499.9)",
    "planner.idle_park(action, last_run, 600, now)[1] != 499.9",
    "stamp == ModeStamp(at=2000, wall=1.7e9, hold_end=Arm('hold_end', None, 600.9))",
    "stamp == ModeStamp(time_approx(2000), time_approx(1.7e9), Arm('hold_end', None, 600.9))",
    "stamp == ModeStamp(at=time_approx(2000), wall=1.7e9, hold_end=None)",
    "step == LastRun((MODE_COOL, 2000.1))",
    "rebuilt_last_run(mode, now) != (MODE_COOL, 2000.1)",
    "hold_end_arm(600, retired=False) == expected",
    "stamp.hold_end != Arm('hold_end', None, delay=600.9)",
    "parked.steps == (Arm('dry', head, COIL - 100 + 1), Queue(command))",
    "stamp_mode_change(clock, wall, retired=False, hold=600) == expected",
])
def test_exact_park_and_wakeup_times_are_refused(expression):
    assert violations({TEST: f"assert {expression}"}) == [f"{TEST}:1: {WHY}"]


@pytest.mark.parametrize("expression", [
    "step.run[0] == MODE_COOL",
    "step.run == (MODE_HEAT, time_approx(2000.1))",
    "coord._last_active[head][0] == MODE_COOL",
    "stamp.wall == time_approx(1700000000.1)",
    "idle_park(action, last_run, 600, now) == (MODE_FAN_ONLY, time_approx(499.9))",
    "idle_park(action, last_run, 600, now)[0] == MODE_FAN_ONLY",
    ("stamp == ModeStamp(at=time_approx(2000), wall=time_approx(1.7e9), "
    "hold_end=Arm('hold_end', None, time_approx(600.9)))"),
    "stamp.hold_end == Arm('hold_end', None, None)",
])
def test_exact_modes_and_approximate_wakeup_times_pass(expression):
    assert violations({TEST: f"assert {expression}"}) == []


@pytest.mark.parametrize("source", [
    "assert coord._waited() == 0.1",
    "assert loss.loss_time(90.1) != 0.1",
    "assert row.hold_left() == 599.9",
    "now = coord.clock()\nassert now == 1000.1",
    ("ends = [view['now'] + view['mxz']['hold_left'] for view in (before, after)]\n"
     "assert ends[0] == ends[1] > after['now']"),
])
def test_recovery_and_hold_deadlines_cannot_be_compared_exactly(source):
    assert violations({TEST: source}) == [f"{TEST}:{len(source.splitlines())}: {WHY}"]


def test_timing_assignments_stay_local_and_end_at_reassignment():
    code = """def timed(coord):
    now: float = coord.clock()
    cutoff_values = [now + row["hold_left"] for row in rows]
    assert cutoff_values[0] != 599.9
    assert now == time_approx(0.1)
    now = {"head": 1}
    assert now["head"] == 1

def other():
    assert cutoff_values[0] == 2
"""
    assert violations({TEST: code}) == [f"{TEST}:4: {WHY}"]


@pytest.mark.parametrize("source", [
    "times = []\ntimes.append(time.monotonic())\nassert times[0] != 60.0",
    "times = [time.monotonic()]\nassert [t - times[0] for t in times] == [0, 60]",
    "samples = []\nsamples.append(loop.time())\ngaps = [b - a for a, b in pairwise(samples)]\nassert gaps == [60]",
    """def attempts():
    times: list[float] = []
    async def timed():
        times.append(time.monotonic())
    return times

async def test_retry():
    calls = attempts()
    gaps = [later - earlier for earlier, later in itertools.pairwise(calls)]
    assert gaps == [60, 60, 60]""",
])
def test_collected_clock_samples_keep_their_units(source):
    assert violations({TEST: source}) == [f"{TEST}:{len(source.splitlines())}: {WHY}"]


def test_collected_clock_samples_allow_counts_and_tolerances():
    source = """times = []
times.append(time.monotonic())
assert len(times) == 2
assert [later - times[0] for later in times] == pytest.approx([0, 60], abs=1e-6)
assert [1 for t in times] == [1, 1]
assert t == 1
times = [3]
assert times[0] == 3"""
    assert violations({TEST: source}) == []


def test_clock_samples_are_timed_only_inside_their_scope():
    source = """def outer():
    def samples():
        stamps = []
        stamps.append(time.monotonic())
        return stamps
    for before, after in itertools.pairwise(samples()):
        assert after - before == 60.0

def other(samples):
    assert samples()[0] == 7"""
    assert violations({TEST: source}) == [f"{TEST}:7: {WHY}"]


@pytest.mark.parametrize("source", [
    "assert min(deadlines, default=None) == 60.3",
    "if min(end, self.startup_until) != 60.3: pass",
    "assert max(0.0, hold - (clock() - at)) == 599.9",
    "stamps = [coord.clock()]\nassert all(b - a == 60 for a, b in pairwise(stamps))",
    "stamps = [coord.clock()]\nassert [b for a, b in pairwise(stamps) if b - a != 60]",
    "stamps = [coord.clock()]\nassert min(b - a for a, b in pairwise(stamps)) == 60",
])
def test_exact_deadline_extrema_and_pairwise_comparisons_are_refused(source):
    assert violations({TEST: source}) == [f"{TEST}:{len(source.splitlines())}: {WHY}"]


def test_sample_aliases_stay_inside_the_comprehension():
    source = """stamps = [coord.clock()]
assert all(b - a == time_approx(60) for a, b in pairwise(stamps))
assert b - a == 60
assert max(len(stamps), 1) == 1
assert min(scores, key=lambda score: score.deadline) == winner"""
    assert violations({TEST: source}) == []


# The rule's naming, stated here on its own (docs/ARCHITECTURE-RULES.md): a field so named holds
# a clock reading or a deadline.
_TIME_FIELD = re.compile(
    r"(?:_at|_until|_ts|_mono|_since|_due|_elapsed|_clock|_wall)$"
    r"|^(?:at|until|since|due|elapsed|clock|wall|hold_left)$|deadline|monotonic|expires"
)


def _timed_records():
    """Every record class the integration defines with a field named as a timing value, and
    those fields: read from the class bodies, so a record added later is checked too."""
    found = {}
    for path, text in SOURCES.items():
        if not path.startswith("custom_components/"):
            continue
        for node in ast.walk(ast.parse(text)):
            if not isinstance(node, ast.ClassDef):
                continue
            fields = [
                item.target.id for item in node.body
                if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name)
            ]
            timed = [name for name in fields if _TIME_FIELD.search(name)]
            if timed and node.name.lstrip("_")[:1].isupper():
                found.setdefault(node.name, set()).update(timed)
    return sorted((name, field) for name, fields in found.items() for field in sorted(fields))


TIMED_RECORDS = _timed_records()


def test_the_records_with_time_fields_are_found():
    """Review 13, finding 3: the two records it named are among them, with their time fields."""
    assert {("FinishWait", "since"), ("FinishWait", "wall")} <= set(TIMED_RECORDS)
    assert {
        ("SensorRecovery", field)
        for field in ("lost_at", "pending_start_at", "startup_until", "valid_since", "recovery_until")
    } <= set(TIMED_RECORDS)
    assert len({name for name, _ in TIMED_RECORDS}) >= 20


@pytest.mark.parametrize(("record", "field"), TIMED_RECORDS)
@pytest.mark.parametrize("value", ["100.1", "WAIT + 10", "started", "5000.0 + WAIT + 10"])
def test_a_record_literal_with_an_exact_time_field_is_refused(record, field, value):
    for source in (
        f"assert found == {record}({field}={value})",
        f"assert {record}(mode='cool', {field}={value}, rooms=('studio',)) != found",
        f"assert results == [{record}({field}={value})]",
    ):
        assert violations({TEST: source}) == [f"{TEST}:1: {WHY}"], source


@pytest.mark.parametrize(("record", "field"), TIMED_RECORDS)
def test_a_record_literal_with_a_tolerant_or_empty_time_field_passes(record, field):
    for source in (
        f"assert found == {record}({field}=time_approx(100.1))",
        f"assert found == {record}({field}=pytest.approx(100.1, abs=1e-6))",
        f"assert found == {record}({field}=None)",
        f"assert found == {record}(mode='cool', rooms=('studio',))",
        f"assert found.mode == {record}({field}=100.1).mode",
    ):
        assert violations({TEST: source}) == [], source


@pytest.mark.parametrize("source", [
    "assert started == FinishWait(mode='cool', since=100.1, wall=5000.0, rooms=('studio',))",
    "assert new == FinishWait(mode=MODE_HEAT, since=WAIT + 10, wall=5000.0 + WAIT + 10, rooms=('studio',))",
    ("assert r == SensorRecovery(lost_at=10.0, pending_start_at=None, startup_until=100.0, "
     "valid_since=None, recovery_until=None)"),
    "assert track_wait(both, clock=300.0) == FinishWait(mode='cool', since=100.0, wall=5000.0, rooms=())",
    "assert found == FinishWait(mode='cool', since=time_approx(100.0), wall=5000.0, rooms=())",
])
def test_the_reviewed_record_comparisons_are_refused(source):
    assert violations({TEST: source}) == [f"{TEST}:1: {WHY}"]


@pytest.mark.parametrize("source", [
    "assert track(clock=100.0, wall=5000.0) == 'started'",
    "assert guard.status(head, since=100.0) == 3",
    "assert Context(user_id=user) == context",
    "assert Plan(state='cool', rooms=rooms) == plan",
    "assert found == FinishWait(mode='cool', since=time_approx(100.0), wall=time_approx(5000.0), rooms=())",
])
def test_a_call_given_a_time_or_a_record_without_one_passes(source):
    """A function told a time returns what it returns; only a record literal carries the field
    into the comparison."""
    assert violations({TEST: source}) == []
