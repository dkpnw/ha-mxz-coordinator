"""No exact float equality on timing values (docs/ARCHITECTURE-RULES.md). Standard library only.

MXZ's clocks and deadlines are floats: the monotonic clock (``coord.clock()``, ``loop.time()``,
``time.monotonic()``), a wall time as ``.timestamp()``, and every value kept from them (a
deadline, a hold's end, a send time). Two of them built by different arithmetic need not be
the same float: ``(sent_at + wait) - sent_at`` is not ``wait`` once ``sent_at`` is large, which
is how an assert that passed on every lane failed in the coverage job (PR #197's CI fix,
"exact float asserts compared as sums"). So ``==`` and ``!=`` never compare one, in the
integration or in the tests: compare with a stated tolerance (``pytest.approx(x, abs=...)``,
``math.isclose``), or compare whole ticks.

A comparison is refused when one side is a timing value and it is not plainly a comparison of
text or of nothing (a string, None, a bool, a container literal, or a field of a published row
read by its name, which MXZ shows as ISO 8601 text), and neither side is ``pytest.approx(...)``
or the suite's ``time_approx(...)`` (``tests/clocks.py``).
A timing value is:

* a clock read: a call of ``monotonic``, ``clock`` or ``_clock``, of ``time`` on ``time`` or on
  a loop (``loop.time()``, ``hass.loop.time()``), or of ``timestamp``;
* a name or attribute that holds one, by MXZ's naming: ending in ``_at``, ``_until``, ``_ts``,
  ``_mono``, ``_since``, ``_due`` or ``_elapsed`` (or being ``at``, ``until``, ``since``,
  ``due``, ``elapsed``, ``clock``, ``now_mono``), or containing ``deadline``, ``monotonic`` or
  ``expires``;
* an item of a container so named (``_fresh_deadline[slug]``);
* arithmetic with one of these in it, which is refused whatever the other side is.

Datetimes (``last_updated``, ``last_changed``) are exact and are not timing values here, nor
is a field of a row read by its key (``row["sent_at"]``, ISO text).

A comparison that must stay exact says why on its own line: ``# timing-eq-ok: <reason>``. A
marker with no reason, or on a line where nothing is refused, is itself a violation, so a
marker never outlives what it allowed.

`python3 tools/timing_equality.py` prints each violation; exit 0 clean, 1 otherwise.
tests/test_timing_equality.py runs the same check in every suite job.
"""

import ast
import io
import re
import sys
import tokenize
from collections.abc import Iterator, Mapping
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCOPES = ("custom_components/mxz_coordinator", "tests")
MARKER = "# timing-eq-ok:"

WHY = (
    "Do not compare timing values with == or !=. Monotonic and deadline values are floats, and "
    "two built by different arithmetic need not be equal: (sent_at + wait) - sent_at is not wait "
    "once sent_at is large (PR #197's CI fix, 'exact float asserts compared as sums'). Compare "
    "with a stated tolerance (pytest.approx(x, abs=...), math.isclose) or compare whole ticks; a "
    "comparison that must stay exact says why with '# timing-eq-ok: <reason>' on its line."
)

_NAME = re.compile(
    r"(?:_at|_until|_ts|_mono|_since|_due|_elapsed)$"
    r"|^(?:at|until|since|due|elapsed|clock|now_mono)$"
    r"|deadline|monotonic|expires"
)
_CLOCK_CALLS = {"monotonic", "clock", "_clock", "timestamp"}
_ARITHMETIC = (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Mod, ast.FloorDiv)


def _named(name: str) -> bool:
    return bool(_NAME.search(name))


def _clock_read(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Name):
        return func.id in _CLOCK_CALLS
    if not isinstance(func, ast.Attribute):
        return False
    if func.attr in _CLOCK_CALLS:
        return True
    receiver = func.value
    owner = receiver.id if isinstance(receiver, ast.Name) else receiver.attr if isinstance(receiver, ast.Attribute) else ""
    return func.attr == "time" and (owner == "time" or owner.endswith("loop"))


def timing(node: ast.AST) -> bool:
    """Whether ``node`` reads a timing value (module docstring), arithmetic included."""
    if isinstance(node, ast.BinOp):
        return isinstance(node.op, _ARITHMETIC) and (timing(node.left) or timing(node.right))
    if isinstance(node, ast.UnaryOp):
        return timing(node.operand)
    if isinstance(node, ast.Name):
        return _named(node.id)
    if isinstance(node, ast.Attribute):
        return _named(node.attr)
    if isinstance(node, ast.Subscript):
        return timing(node.value)
    return _clock_read(node)


def _arithmetic(node: ast.AST) -> bool:
    return isinstance(node, (ast.BinOp, ast.UnaryOp)) and timing(node)


def _approx(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
    return name in {"approx", "time_approx"}


def _text_or_nothing(node: ast.AST) -> bool:
    """A side that is plainly no float: text, None, a bool, a container literal, an ISO string
    made here, or a field of a row read by its name."""
    if isinstance(node, ast.Constant):
        return node.value is None or isinstance(node.value, (str, bytes, bool))
    if isinstance(node, (ast.Dict, ast.List, ast.Tuple, ast.Set, ast.JoinedStr)):
        return True
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "isoformat":
        return True
    return (
        isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant)
        and isinstance(node.slice.value, str) and not timing(node.value)
    )


def refused(left: ast.AST, right: ast.AST) -> bool:
    """Whether ``left == right`` (or ``!=``) compares a timing value exactly."""
    if _approx(left) or _approx(right):
        return False
    if any(isinstance(side, ast.Constant) and not isinstance(side.value, (int, float)) for side in (left, right)):
        return False
    if _arithmetic(left) or _arithmetic(right):
        return True
    if not (timing(left) or timing(right)):
        return False
    return not (_text_or_nothing(left) or _text_or_nothing(right))


def _comparisons(tree: ast.AST) -> Iterator[int]:
    """The line of each refused ``==`` or ``!=`` in ``tree``."""
    for node in ast.walk(tree):
        if not isinstance(node, ast.Compare):
            continue
        sides = [node.left, *node.comparators]
        for i, op in enumerate(node.ops):
            if isinstance(op, (ast.Eq, ast.NotEq)) and refused(sides[i], sides[i + 1]):
                yield sides[i].lineno


def _markers(text: str) -> dict[int, str]:
    """The reason of each ``# timing-eq-ok:`` comment, by its line (a comment, never a string)."""
    return {
        token.start[0]: token.string.split(MARKER, 1)[1].strip()
        for token in tokenize.generate_tokens(io.StringIO(text).readline)
        if token.type == tokenize.COMMENT and token.string.startswith(MARKER)
    }


def violations(sources: Mapping[str, str]) -> list[str]:
    """Every refused comparison and every bad marker, given each file's source by its path."""
    found: list[str] = []
    for path in sorted(sources):
        text = sources[path]
        hits = set(_comparisons(ast.parse(text, filename=path)))
        marked = _markers(text)
        for number in sorted(hits):
            if number in marked:
                continue
            found.append(f"{path}:{number}: {WHY}")
        for number, reason in sorted(marked.items()):
            if not reason:
                found.append(f"{path}:{number}: a '{MARKER}' marker needs a reason")
            elif number not in hits:
                found.append(f"{path}:{number}: a '{MARKER}' marker allows nothing on its line; remove it")
    return found


def read_sources(root: Path = ROOT) -> dict[str, str]:
    """Every Python file in scope, by its path from the repository root."""
    return {
        path.relative_to(root).as_posix(): path.read_text()
        for scope in SCOPES
        for path in sorted((root / scope).rglob("*.py"))
        if "__pycache__" not in path.parts
    }


def main(root: Path = ROOT) -> int:
    found = violations(read_sources(root))
    for line in found:
        print(line)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
