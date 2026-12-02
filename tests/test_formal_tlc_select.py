"""tools/formal_tlc.py run one config at a time, as each job of the TLA+ workflow's matrix does.

The workflow splits ``formal_tlc.py all`` across one job per config. These tests hold that the
jobs together still run every case ``all`` runs, each exactly once, and that a selection that
would run nothing is refused rather than passed.
"""

import re
import sys
from pathlib import Path

import pytest
import yaml

from tools import formal_tlc

ROOT = Path(__file__).parents[1]
RUN = 'tools/formal_tlc.py all --config "$CONFIG"'


def fake_tlc(ran: list[str]):
    """TLC as it answers when every case comes out as stated, recording each case by its output file."""

    def tlc(folder: Path, config: str, out: Path) -> tuple[str, str]:
        ran.append(out.name)
        if folder == formal_tlc.TLA:
            return "pass", "1"
        rule = re.search(r"^INVARIANTS (\w+)$", (folder / f"{config}.cfg").read_text(), re.MULTILINE).group(1)
        return "broke", rule

    return tlc


def run_main(monkeypatch, tmp_path: Path, *argv: str) -> tuple[int, list[str]]:
    ran: list[str] = []
    monkeypatch.setattr(formal_tlc, "tlc", fake_tlc(ran))
    monkeypatch.setattr(sys, "argv", ["formal_tlc.py", *argv, "--out", str(tmp_path)])
    return formal_tlc.main(), ran


def test_all_runs_every_case_once(monkeypatch, tmp_path) -> None:
    """The oracle the split is held to: counted from the tables, not from what main does."""
    status, ran = run_main(monkeypatch, tmp_path, "all")
    expected = (len(formal_tlc.CONFIGS) + len(formal_tlc.COVERS) + len(formal_tlc.FINDINGS)
                + len(formal_tlc.MUTANTS))
    assert status == 0
    assert len(ran) == len(set(ran)) == expected


def test_one_config_at_a_time_runs_every_case_all_runs_exactly_once(monkeypatch, tmp_path) -> None:
    _status, everything = run_main(monkeypatch, tmp_path, "all")
    split: list[str] = []
    for config in formal_tlc.CONFIGS:
        status, ran = run_main(monkeypatch, tmp_path, "all", "--config", config)
        assert status == 0, config
        assert f"tlc-{config}.out" in ran, config
        split += ran
    assert sorted(split) == sorted(everything)


def test_a_config_brings_only_its_own_goals_and_broken_copies(monkeypatch, tmp_path) -> None:
    _status, ran = run_main(monkeypatch, tmp_path, "all", "--config", "ci-apply")
    goals = [goal for goal, config in formal_tlc.COVERS.items() if config == "ci-apply"]
    mutants = [name for name, case in formal_tlc.MUTANTS.items() if case[3] == "ci-apply"]
    assert goals and mutants
    assert sorted(ran) == sorted(["tlc-ci-apply.out", *(f"cover-{g}.out" for g in goals),
                                  *(f"mutant-{m}.out" for m in mutants)])


def test_two_configs_can_be_named(monkeypatch, tmp_path) -> None:
    _status, ran = run_main(monkeypatch, tmp_path, "check", "--config", "ci-fan", "--config", "ci-leave")
    assert ran == ["tlc-ci-fan.out", "tlc-ci-leave.out"]


def test_a_config_that_does_not_exist_is_refused(monkeypatch, tmp_path, capsys) -> None:
    with pytest.raises(SystemExit) as stop:
        run_main(monkeypatch, tmp_path, "all", "--config", "ci-invented")
    assert stop.value.code == 2
    assert "argument --config: invalid choice: 'ci-invented'" in capsys.readouterr().err


@pytest.mark.parametrize(("argv", "skipped"), [
    (("mutants", "A1", "--config", "ci-fan"), "A1"),  # A1 breaks ci-adopt, which isn't selected
    (("mutants", "F1", "Z99"), "Z99"),  # no such broken copy
], ids=["outside_the_selection", "unknown"])
def test_a_mutant_id_the_run_would_skip_is_refused(monkeypatch, tmp_path, capsys, argv, skipped) -> None:
    """Otherwise the run checks nothing and still says FORMAL_OK."""
    with pytest.raises(SystemExit) as stop:
        run_main(monkeypatch, tmp_path, *argv)
    assert stop.value.code == 2
    assert f"no broken copy of the spec named {skipped} is in the configs run" in capsys.readouterr().err


def test_a_mutant_id_inside_the_selection_runs(monkeypatch, tmp_path) -> None:
    status, ran = run_main(monkeypatch, tmp_path, "mutants", "A1", "--config", "ci-adopt")
    assert (status, ran) == (0, ["mutant-A1.out"])


def matrix_violations(flow: dict) -> list[str]:
    """What keeps the workflow's jobs, together, from running every case ``all`` runs."""
    job = flow.get("jobs", {}).get("tlc", {})
    strategy = job.get("strategy", {})
    configs = strategy.get("matrix", {}).get("config", [])
    errors = []
    if sorted(configs) != sorted(formal_tlc.CONFIGS):
        errors.append("matrix configs")
    if len(configs) != len(set(configs)):
        errors.append("a config twice")
    if strategy.get("fail-fast") != "false":
        errors.append("fail-fast")
    if set(strategy.get("matrix", {})) != {"config"}:
        errors.append("extra matrix axis")
    runners = [step for step in job.get("steps", []) if RUN in step.get("run", "")]
    if len(runners) != 1 or runners[0].get("env", {}).get("CONFIG") != "${{ matrix.config }}":
        errors.append("runner")
    return errors


@pytest.fixture
def flow() -> dict:
    return yaml.load((ROOT / ".github/workflows/tla.yml").read_text(), Loader=yaml.BaseLoader)


def test_the_workflow_runs_each_config_in_its_own_job(flow) -> None:
    assert matrix_violations(flow) == []


@pytest.mark.parametrize(("change", "expected"), [
    (lambda f: f["jobs"]["tlc"]["strategy"]["matrix"]["config"].pop(), "matrix configs"),
    (lambda f: f["jobs"]["tlc"]["strategy"]["matrix"]["config"].append("ci-fan"), "a config twice"),
    (lambda f: f["jobs"]["tlc"]["strategy"]["matrix"]["config"].append("ci-invented"), "matrix configs"),
    (lambda f: f["jobs"]["tlc"]["strategy"].update({"fail-fast": "true"}), "fail-fast"),
    (lambda f: f["jobs"]["tlc"]["strategy"]["matrix"].update(include=[{"config": "ci-fan"}]), "extra matrix axis"),
    (lambda f: f["jobs"]["tlc"]["steps"][-1].update(run="python3 tools/formal_tlc.py all"), "runner"),
    (lambda f: f["jobs"]["tlc"]["steps"][-1]["env"].update(CONFIG="ci-fan"), "runner"),
], ids=["dropped", "twice", "invented", "fail_fast", "include", "no_selector", "one_config_everywhere"])
def test_a_matrix_that_drops_or_bends_a_case_is_refused(flow, change, expected) -> None:
    change(flow)
    assert expected in matrix_violations(flow)
