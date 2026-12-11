"""No exact float equality on timing values (tools/timing_equality.py, docs/ARCHITECTURE-RULES.md).

The first test is the gate on the real tree. Each refusal below adds code to a real file's
source and expects exactly the violation it makes. The allowance (a ``# timing-eq-ok:``
marker with a reason) is checked both ways: it allows the line it is on, and it is refused
when it has no reason or allows nothing.
"""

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
])
def test_an_exact_comparison_of_a_timing_value_is_refused(path, code, lines):
    sources, first = added(path, code)
    assert violations(sources) == [f"{path}:{first + line}: {WHY}" for line in lines]


@pytest.mark.parametrize("code", [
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
])
def test_what_is_not_an_exact_timing_comparison_passes(code):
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
