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
text or of nothing (a string, an ISO conversion, None or a bool), and neither side is ``pytest.approx(...)`` or the suite's
``time_approx(...)`` (``tests/clocks.py``). A container literal is looked into: two tuple or
two list literals of one length are compared item by item, two dict literals value by value
under the same keys, and any other comparison with a container literal is refused when the
literal holds a timing value, or when the other side is one and the literal holds anything but
text or nothing (``(a.deadline, b) == (560.0, c)``, ``x.deadlines == [1.0, 2.0]``).
A timing value is:

* a clock read: a call of ``monotonic``, ``clock`` or ``_clock``, of ``time`` on ``time`` or on
  a loop (``loop.time()``, ``asyncio.get_running_loop().time()``), or of ``timestamp``;
* a name or attribute that holds one, by MXZ's naming: ending in ``_at``, ``_until``, ``_ts``,
  ``_mono``, ``_since``, ``_due``, ``_clock``, ``_wall`` or ``_elapsed`` (or being ``at``, ``until``, ``since``,
  ``due``, ``elapsed``, ``clock``, ``wall``, ``now_mono``), or containing ``deadline``, ``monotonic`` or
  ``expires``;
* a call of a function or method so named, which returns one (``guard.next_due(head)``);
* an item of a container so named (``_fresh_deadline[slug]``) or a timing key such as
  ``saved["deadline"]``, including either lookup through ``.get()``. A string key alone says nothing about the type of the value;
* hold and deadline calculations listed in ``_TIMERS``, including slot waits and wakeup delays, and
  the ``.delay`` attribute of a wakeup;
* the second field of ``idle_park`` and ``rebuilt_last_run``, including a whole pair comparison,
  and the timing fields of ``Arm``, ``ModeStamp`` and ``LastRun``, including nested wakeups;
* a record literal with a time field: a class called by its capitalised name with a keyword
  argument named as a timing value above or as a numeric stored key (``FinishWait(since=100.0,
  wall=5000.0)``, ``SensorRecovery(lost_at=10.0, startup_until=100.0)``). A record compares
  field by field, so the field is compared exactly unless its value is a tolerance, text or
  None. A positional argument has no name at the call and is read only for the four records
  listed here (``Copy``, ``Arm``, ``ModeStamp``, ``LastRun``);
* startup holds and the sensor cutoff, ``Copy.until``, and the second item in preempted,
  displaced and refused write records (the expiry, distinct from the value and call IDs);
* arithmetic, min or max with one of these in it, including hold deadlines calculated from
  ``hold_left``, and simple local assignments of clock reads, timer results and
  lists of calculated deadlines. This tracks the source of ``now`` and ``ends``
  within each function because both names also occur on non-timing data.
  A list of clock samples retains its units through append (including in a
  nested callback), a local helper returning it, indexing and comprehensions
  over samples or pairwise samples, including filters and generator expressions.
  Counts and unrelated elements stay exact.

Datetimes (``last_updated``, ``last_changed``) are exact and are not timing values here.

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
from collections.abc import Mapping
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
    r"(?:_at|_until|_ts|_mono|_since|_due|_elapsed|_clock|_wall)$"
    r"|^(?:at|until|since|due|elapsed|clock|wall|now_mono|_start_holds|cutoff)$"
    r"|deadline|monotonic|expires"
)
# Published rows also use *_at, *_since and *_until for ISO text. Recognise
# unambiguous numeric keys, including the stored wait and evidence timestamps.
_TIME_KEY = re.compile(
    r"deadline|monotonic|expires|_mono$|_ts$"
    r"|^(?:finish_wait_since|evidence_at|lost_at|pending_start_at|valid_since|recovery_until|startup_until|hold_left)$"
)
_TIMERS = {
    "wait_for_slot", "mode_hold_remaining", "hold", "hold_ends_in", "settles_in", "waited", "finish_left", "nearest",
    "_waited", "loss_time", "hold_left",
    "fresh_delay", "hold_end_delay", "dwell_delay", "coil_dry_delay", "cloud_delay",
    "opening_delay", "_delay", "_dwell", "dropout_hold", "mode_change_stamp", "comfort_stale_in",
}
_MODE_TIME = {"idle_park", "rebuilt_last_run"}
_TIMED_RECORDS = {"stamp_mode_change", "hold_end_arm", "cloud_arm"}
_CLOCK_CALLS = {"monotonic", "clock", "_clock", "timestamp"}
_ARITHMETIC = (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Mod, ast.FloorDiv)


def _named(name: str) -> bool:
    return bool(_NAME.search(name))


def _call_name(node: ast.AST) -> str | None:
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    return func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else None


def _pair_time(node: ast.AST) -> ast.AST:
    """Only the second item of a (mode, time) pair is a clock value."""
    if isinstance(node, (ast.Tuple, ast.List)) and len(node.elts) == 2:
        return node.elts[1]
    return node


def _mode_time_pair(node: ast.AST) -> bool:
    """Track the (mode, time) pair from LastRun.run through _last_active to last_run."""
    if _call_name(node) in _MODE_TIME:
        return True
    if isinstance(node, ast.Name):
        return node.id == "last_run"
    if isinstance(node, ast.Attribute):
        return node.attr in {"run", "last_run"}
    owner = _lookup_owner(node)
    return isinstance(owner, ast.Attribute) and owner.attr == "_last_active"


def timing_field(name: str) -> bool:
    """Whether a record's field of this name holds a timing value, by MXZ's naming: the names a
    variable or attribute is read by, and the numeric keys of a stored record."""
    return _named(name) or bool(_TIME_KEY.search(name))


def _time_fields(node: ast.AST) -> list[ast.AST] | None:
    """Timing arguments of literal records: the four whose fields are known by position, and
    any other record by its keywords. None for a call that is no record with a time field."""
    if not isinstance(node, ast.Call):
        return None
    keywords = {kw.arg: kw.value for kw in node.keywords}
    called = _call_name(node)
    match called:
        case "Copy":
            return [keywords["until"]] if "until" in keywords else node.args[:1]
        case "Arm":
            return [keywords["delay"]] if "delay" in keywords else node.args[2:]
        case "ModeStamp":
            return [*node.args, *keywords.values()]
        case "LastRun":
            return [_pair_time(arg) for arg in (*node.args, *keywords.values())]
    if called is None or not called.lstrip("_")[:1].isupper():
        # A function told a time returns what it returns. Only a class, called by its
        # capitalised name, builds a record that carries the field into the comparison.
        return None
    return [value for name, value in keywords.items() if name is not None and timing_field(name)] or None


def _lookup_owner(node: ast.AST) -> ast.AST | None:
    if isinstance(node, ast.Subscript):
        return node.value
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get":
        return node.func.value
    return None


def _expiry_index(mapping: ast.AST | None) -> int | None:
    """The deadline's position in each row of a write record, by field map."""
    if isinstance(mapping, ast.Attribute):
        if mapping.attr == "copies":
            return 0
        if mapping.attr in {"preempted", "refused"}:
            return 1
    return 1 if isinstance(mapping, ast.Call) and _call_name(mapping) == "displaced" else None


def _row_expiry(rows: ast.AST) -> int | None:
    """A single field's rows, retrieved through a method or the field map."""
    return 0 if _call_name(rows) == "field_copies" else _expiry_index(_lookup_owner(rows))


def _history_comparison(result: ast.AST, expected: ast.AST) -> bool:
    """Check literal write records, including projections that keep the expiry."""
    if isinstance(result, ast.ListComp) and len(result.generators) == 1:
        source = result.generators[0]
        index = _row_expiry(source.iter)
        item = result.elt
        if not (
            index is not None and isinstance(item, ast.Subscript)
            and isinstance(source.target, ast.Name) and isinstance(item.value, ast.Name)
            and item.value.id == source.target.id
        ):
            return False
        if isinstance(item.slice, ast.Constant):
            return item.slice.value == index and not _inexact_free(expected)
        # entry[:2] retains the value and deadline but drops the group and call.
        if not (
            isinstance(item.slice, ast.Slice) and item.slice.lower is None
            and isinstance(item.slice.upper, ast.Constant) and item.slice.upper.value == 2
        ):
            return False
    else:
        index = _expiry_index(result)
        if index is None:
            index = _row_expiry(result)
        if index is None and isinstance(result, ast.Subscript):
            index = _row_expiry(result.value)
    if index is None:
        return False
    # A tuple of copies can itself contain tuples. Only inspect scalar fields
    # of a row. Copy(...) handles its own arguments in _time_fields.
    return any(
        isinstance(row, ast.Tuple) and len(row.elts) >= 2
        and not isinstance(row.elts[0], ast.Tuple) and _call_name(row.elts[0]) != "Copy"
        and not _inexact_free(row.elts[index])
        for row in ast.walk(expected)
    )


def _approx(node: ast.AST) -> bool:
    return _call_name(node) in {"approx", "time_approx"}


def _text_or_nothing(node: ast.AST) -> bool:
    """A side that is plainly no float: text, None, a bool or an ISO string made here."""
    if isinstance(node, ast.Constant):
        return node.value is None or isinstance(node.value, (str, bytes, bool))
    if isinstance(node, ast.JoinedStr):
        return True
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "isoformat"


def _items(node: ast.AST) -> list[ast.AST] | None:
    """The items of a tuple, list or set literal (a starred item as what it unpacks), or the
    values of a dict literal; None for anything else."""
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return [item.value if isinstance(item, ast.Starred) else item for item in node.elts]
    if isinstance(node, ast.Dict):
        return list(node.values)
    return None


def _paired(left: ast.AST, right: ast.AST) -> list[tuple[ast.AST, ast.AST]] | None:
    """The items two container literals compare pair by pair: two tuples or two lists of one
    length with nothing starred, or two dicts with the same constant keys; None otherwise."""
    if isinstance(left, (ast.Tuple, ast.List)) and type(left) is type(right):
        items = [*left.elts, *right.elts]  # type: ignore[attr-defined]
        if len(left.elts) == len(right.elts) and not any(isinstance(item, ast.Starred) for item in items):  # type: ignore[attr-defined]
            return list(zip(left.elts, right.elts, strict=True))  # type: ignore[attr-defined]
        return None
    if isinstance(left, ast.Dict) and isinstance(right, ast.Dict):
        keys = [_constant_key(key) for key in left.keys], [_constant_key(key) for key in right.keys]
        if None in keys[0] or None in keys[1] or sorted(map(repr, keys[0])) != sorted(map(repr, keys[1])):
            return None
        theirs = dict(zip(map(repr, keys[1]), right.values, strict=True))
        return [(value, theirs[repr(key)]) for key, value in zip(keys[0], left.values, strict=True)]
    return None


def _constant_key(key: ast.AST | None) -> tuple[object] | None:
    """A dict literal's key as a one-item tuple when it is a constant; None otherwise."""
    return (key.value,) if isinstance(key, ast.Constant) else None


def _inexact_free(node: ast.AST) -> bool:
    """Whether a container item compares to a timing value without exact float equality: text or
    nothing, a tolerance (``approx``), or a container literal of those."""
    items = _items(node)
    if items is not None:
        return all(_inexact_free(item) for item in items)
    if (fields := _time_fields(node)) is not None:
        return all(_inexact_free(field) for field in fields)
    return _text_or_nothing(node) or _approx(node)


class _Comparisons(ast.NodeVisitor):
    """Check comparisons in source order, following local names for timing calculations."""

    def __init__(self) -> None:
        self.aliases: set[str] = set()
        self.hits: set[int] = set()
        self.timed_comprehensions: set[ast.AST] = set()
        # A callback can append to a list owned by an enclosing function.
        self.lists: dict[str, set[str]] = {}
        self.helpers: set[str] = set()
        self.returns_samples = False

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) -> None:
        outer = self.aliases, self.lists, self.helpers, self.returns_samples
        self.aliases, self.lists = set(), self.lists.copy()
        self.helpers, self.returns_samples = self.helpers.copy(), False
        if not isinstance(node, ast.ClassDef):
            for arg in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs):
                self.lists.pop(arg.arg, None)
                self.helpers.discard(arg.arg)
        self.generic_visit(node)
        returns_samples = self.returns_samples
        self.aliases, self.lists, self.helpers, self.returns_samples = outer
        if returns_samples:
            self.helpers.add(node.name)
        else:
            self.helpers.discard(node.name)

    visit_AsyncFunctionDef = visit_FunctionDef
    visit_ClassDef = visit_FunctionDef

    def visit_Assign(self, node: ast.Assign | ast.AnnAssign) -> None:
        self.generic_visit(node)
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        if node.value is None:
            return
        timed = self.timing(node.value)
        for target in targets:
            if isinstance(target, ast.Name):
                self.helpers.discard(target.id)
                if isinstance(node.value, (ast.List, ast.ListComp)):
                    self.lists[target.id] = self.aliases
                else:
                    self.lists.pop(target.id, None)
                if timed:
                    self.aliases.add(target.id)
                else:
                    self.aliases.discard(target.id)

    visit_AnnAssign = visit_Assign

    def visit_Call(self, node: ast.Call) -> None:
        self.generic_visit(node)
        func = node.func
        if (
            isinstance(func, ast.Attribute) and func.attr == "append" and isinstance(func.value, ast.Name)
            and node.args and self.timing(node.args[0])
        ):
            name = func.value.id
            self.lists.get(name, self.aliases).add(name)

    def visit_Return(self, node: ast.Return) -> None:
        self.generic_visit(node)
        if isinstance(node.value, ast.Name):
            name = node.value.id
            if name in self.lists and name in self.aliases:
                self.returns_samples = True
        elif isinstance(node.value, (ast.List, ast.ListComp)) and self.timing(node.value):
            self.returns_samples = True

    def _iteration(self, target: ast.AST, source: ast.AST) -> None:
        """Both elements of a pairwise sample have the units of the input."""
        if isinstance(source, ast.Call) and _call_name(source) == "pairwise" and source.args:
            source = source.args[0]
        timed = self.timing(source)
        for name in ast.walk(target):
            if isinstance(name, ast.Name) and isinstance(name.ctx, ast.Store):
                if timed:
                    self.aliases.add(name.id)
                else:
                    self.aliases.discard(name.id)

    def visit_For(self, node: ast.For) -> None:
        self.visit(node.iter)
        self._iteration(node.target, node.iter)
        self.visit(node.target)
        for statement in (*node.body, *node.orelse):
            self.visit(statement)

    def visit_ListComp(self, node: ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp) -> None:
        """Bind each target before its filters and the result, in comprehension scope."""
        outer, self.aliases = self.aliases, self.aliases.copy()
        for generator in node.generators:
            self.visit(generator.iter)
            self._iteration(generator.target, generator.iter)
            for condition in generator.ifs:
                self.visit(condition)
        if isinstance(node, ast.DictComp):
            self.visit(node.key)
            self.visit(node.value)
        else:
            self.visit(node.elt)
            if self.timing(node.elt):
                self.timed_comprehensions.add(node)
        self.aliases = outer

    visit_SetComp = visit_DictComp = visit_GeneratorExp = visit_ListComp

    def visit_Compare(self, node: ast.Compare) -> None:
        self.generic_visit(node)
        sides = [node.left, *node.comparators]
        for i, op in enumerate(node.ops):
            if isinstance(op, (ast.Eq, ast.NotEq)) and self.refused(sides[i], sides[i + 1]):
                self.hits.add(sides[i].lineno)

    def _clock_read(self, node: ast.AST) -> bool:
        """A clock read, or a call of a function or method named like a timing value (module
        docstring)."""
        if not isinstance(node, ast.Call):
            return False
        func = node.func
        called = _call_name(node)
        if called in _MODE_TIME or called in _TIMED_RECORDS:
            return True
        if called is not None and (_named(called) or called in _TIMERS):
            return True
        if (fields := _time_fields(node)) is not None:
            return any(not _inexact_free(field) for field in fields)
        if isinstance(func, ast.Name):
            return func.id in _CLOCK_CALLS or func.id in self.helpers
        if not isinstance(func, ast.Attribute):
            return False
        if func.attr in _CLOCK_CALLS:
            return True
        receiver = func.value
        if func.attr == "get" and node.args:
            return self._timed_item(receiver, node.args[0])
        if isinstance(receiver, ast.Call):
            receiver = receiver.func
        owner = receiver.id if isinstance(receiver, ast.Name) else receiver.attr if isinstance(receiver, ast.Attribute) else ""
        return func.attr == "time" and (owner == "time" or owner.endswith("loop"))

    def _timed_item(self, container: ast.AST, key: ast.AST) -> bool:
        """Subscriptions and get() read the same values."""
        if (
            isinstance(container, ast.Subscript) and isinstance(key, ast.Constant)
            and (index := _row_expiry(container.value)) is not None
        ):
            return key.value == index
        if _mode_time_pair(container) and isinstance(key, ast.Constant):
            return key.value == 1
        return self.timing(container) or (
            isinstance(key, ast.Constant) and isinstance(key.value, str) and bool(_TIME_KEY.search(key.value))
        )

    def timing(self, node: ast.AST) -> bool:
        """Whether ``node`` reads a timing value (module docstring), arithmetic included."""
        if isinstance(node, ast.List):
            return any(self.timing(item) for item in node.elts)
        if node in self.timed_comprehensions:
            return True
        if isinstance(node, ast.Call) and _call_name(node) in ("min", "max"):
            # The key chooses an item. Only the items and default can be returned.
            return any(self._holds_timing(arg) for arg in node.args) or any(
                self.timing(kw.value) for kw in node.keywords if kw.arg == "default"
            )
        if isinstance(node, ast.BinOp):
            return isinstance(node.op, _ARITHMETIC) and (self.timing(node.left) or self.timing(node.right))
        if isinstance(node, ast.UnaryOp):
            return self.timing(node.operand)
        if isinstance(node, ast.Name):
            return node.id in self.aliases or _named(node.id)
        if isinstance(node, ast.Attribute):
            return node.attr == "delay" or _named(node.attr)
        if isinstance(node, ast.Subscript):
            return self._timed_item(node.value, node.slice)
        return self._clock_read(node)

    def _arithmetic(self, node: ast.AST) -> bool:
        return isinstance(node, (ast.BinOp, ast.UnaryOp)) and self.timing(node)

    def _holds_timing(self, node: ast.AST) -> bool:
        """Whether ``node`` is, or is a container literal holding, a timing value."""
        items = _items(node)
        return self.timing(node) if items is None else any(self._holds_timing(item) for item in items)

    def _container_refused(self, left: ast.AST, right: ast.AST) -> bool:
        """Whether a comparison with a container literal on at least one side compares a timing
        value exactly (module docstring)."""
        if (pairs := _paired(left, right)) is not None:
            return any(self.refused(mine, theirs) for mine, theirs in pairs)
        for literal, other in ((left, right), (right, left)):
            items = _items(literal)
            if items is None:
                continue
            if self._holds_timing(literal):
                return True
            if self._holds_timing(other) and not all(_inexact_free(item) for item in items):
                return True
        return False

    def refused(self, left: ast.AST, right: ast.AST) -> bool:
        """Whether ``left == right`` (or ``!=``) compares a timing value exactly."""
        if _approx(left) or _approx(right):
            return False
        for result, expected in ((left, right), (right, left)):
            if _history_comparison(result, expected):
                return True
            if _mode_time_pair(result):
                return not _inexact_free(_pair_time(expected))
            if _call_name(result) in _TIMED_RECORDS:
                return not _inexact_free(expected)
        if _items(left) is not None or _items(right) is not None:
            return self._container_refused(left, right)
        if any(isinstance(side, ast.Constant) and not isinstance(side.value, (int, float)) for side in (left, right)):
            return False
        if self._arithmetic(left) or self._arithmetic(right):
            return True
        if not (self.timing(left) or self.timing(right)):
            return False
        return not (_inexact_free(left) or _inexact_free(right))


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
        check = _Comparisons()
        check.visit(ast.parse(text, filename=path))
        hits = check.hits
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
