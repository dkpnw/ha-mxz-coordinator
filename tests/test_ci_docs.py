"""The documentation shortcut must be safe for both event types and cover every reader."""

import ast
import json
import os
import subprocess
from pathlib import Path

import pytest

from tools import ci_docs

ROOT = Path(__file__).parents[1]


def git(*args):
    return subprocess.check_output(["git", *args], text=True).strip()


def commit(*paths):
    for name in paths:
        path = Path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("changed\n")
    git("add", "--all")
    git("commit", "-qm", "change")
    return git("rev-parse", "HEAD")


@pytest.fixture
def base(tmp_path, monkeypatch):
    # Keep test commits and configuration in the temporary repository, even
    # when a caller (such as a Git hook) exports its own index and work tree.
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    git("init", "-q", "-b", "main")
    git("config", "user.name", "Example")
    git("config", "user.email", "example@example.org")
    return commit("code.py")


def classify(event, payload, monkeypatch):
    event_file = Path(".git/event.json")
    event_file.write_text(json.dumps(payload))
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_file))
    monkeypatch.setenv("GITHUB_EVENT_NAME", event)
    return ci_docs.main()


def push(base, head, monkeypatch, *, created=False):
    return classify("push", {"before": base, "after": head, "created": created, "ref": "refs/heads/main"},
                    monkeypatch)


def test_only_a_known_nonempty_push_can_take_the_shortcut(base, monkeypatch):
    head = commit("docs/ARCHITECTURE-RULES.md", "docs/decision-review-trial.md")
    assert push(base, head, monkeypatch)
    assert not push(head, head, monkeypatch)
    assert not push("0" * 40, head, monkeypatch)
    assert not push("a" * 40, head, monkeypatch)
    assert not push(base, head, monkeypatch, created=True)
    assert not classify("workflow_dispatch", {}, monkeypatch)
    assert not classify("pull_request", {}, monkeypatch)
    monkeypatch.setenv("GITHUB_EVENT_PATH", "missing")
    assert not ci_docs.main()


@pytest.mark.parametrize("path", [
    "custom_components/mxz_coordinator/example.py", "tests/test_example.py", ".github/workflows/ci.yml",
    "requirements_test.txt", "requirements/constraints.txt", "tools/example.py", "docs/formal/tla/example.cfg",
    "docs/formal/README.md", "docs/simulator/world.py", "docs/simulator/README.md", "docs/index.html",
    ".claude/skills/example/SKILL.md", "verification/README.md", "docs/FEATURES.md", "docs/DEVELOPMENT.md",
    "docs/new.md", "code.py\nREADME.md",
])
def test_an_earlier_non_document_in_a_push_forces_both_passes(base, monkeypatch, path):
    previous = commit(path)
    assert not push(base, previous, monkeypatch)
    head = commit("README.md")
    assert push(previous, head, monkeypatch)
    assert not push(base, head, monkeypatch)


def test_a_rename_into_the_allowlist_still_removes_code(base, monkeypatch):
    git("mv", "code.py", "README.md")
    assert not push(base, commit(), monkeypatch)


def test_a_link_with_a_document_name_is_not_prose(base, monkeypatch):
    Path("README.md").symlink_to("code.py")
    assert not push(base, commit(), monkeypatch)


@pytest.mark.parametrize(("path", "expected"), [("README.md", True), ("tools/run.py", False)])
def test_pull_request_uses_its_fork_point_and_checks_the_merge(base, monkeypatch, path, expected):
    git("switch", "-qc", "topic")
    head = commit(path)
    git("switch", "-q", "main")
    current = commit("unrelated.py")
    pr = {"pull_request": {"base": {"sha": current}, "head": {"sha": head}}}
    assert not classify("pull_request", pr, monkeypatch)
    git("merge", "-q", "--no-edit", "topic")
    assert classify("pull_request", pr, monkeypatch) is expected
    # A merge-only edit would be invisible in the PR diff.
    Path("extra.py").write_text("extra\n")
    git("add", "extra.py")
    git("commit", "--amend", "--no-edit", "-q")
    assert not classify("pull_request", pr, monkeypatch)


def mentions_documentation(source):
    """Include literal paths, globs and tracked-file scans, even in mixed HA test modules."""
    if not any(word in source for word in (".md", "docs", "ls-files")):
        return False
    tree = ast.parse(source)
    prose = {node.value for node in ast.walk(tree) if isinstance(node, ast.Expr)}
    return any(
        isinstance(node, ast.Constant) and node not in prose and isinstance(node.value, str)
        and (".md" in node.value or node.value in {"docs", "ls-files"} or node.value.startswith("docs/"))
        for node in ast.walk(tree)
    )


def test_documentation_selection_covers_the_test_tree():
    # Pass only whole modules to pytest, so phase evidence still rejects deselection.
    files = (ROOT / "tests/docs.txt").read_text().splitlines()
    assert files == sorted(set(files))
    assert all(name.startswith("tests/test_") and name.endswith(".py") and (ROOT / name).is_file()
               for name in files)
    missing = []
    for path in (ROOT / "tests").rglob("*.py"):
        name = path.relative_to(ROOT).as_posix()
        if name not in files and mentions_documentation(path.read_text()):
            missing.append(name)
    assert not missing, f"Cover these documentation readers in tests/docs.txt: {missing}"


@pytest.mark.parametrize("source", [
    'Path("README.md").read_text()',
    'list(Path("docs").glob("*"))',
    'run(["git", "ls-files"])',
    'path = root / f"docs/{name}.md"',
])
def test_a_new_documentation_reference_requires_review(source):
    assert mentions_documentation(source)
    assert not mentions_documentation('"""See README.md."""\n# Path("docs")')
