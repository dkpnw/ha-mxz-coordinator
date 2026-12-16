"""Run TLC on docs/formal/tla/ and prove its rules aren't vacuous. Standard library only.

    tools/formal_tlc.py check      every config passes every rule it lists
    tools/formal_tlc.py cover      every reachability goal has a path (TLC must break it)
    tools/formal_tlc.py mutants    every broken copy of the spec breaks its named rule
    tools/formal_tlc.py all        check, cover and mutants

--config NAME, given once or more, runs only those configs and the goals and broken copies
that break in them. .github/workflows/tla.yml runs `all --config NAME` once per config, in
parallel jobs; together they are `all`.

Set TLA2TOOLS to a tla2tools.jar and, if `java` isn't on PATH, JAVA. A jar whose sha256
isn't TLA2TOOLS_SHA256 is refused. TLC_WORKERS sets TLC's -workers (default auto). The
exit status is 0 only if every case came out as stated. docs/formal/README.md explains
the rules. The broken copies of the code that are these rules' twins are in
tools/code_mutants.py.
"""

import argparse
import hashlib
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TLA = ROOT / "docs/formal/tla"
SPEC = "MXZCoordinator"
TLA2TOOLS_VERSION = "1.7.4"
TLA2TOOLS_SHA256 = "936a262061c914694dfd669a543be24573c45d5aa0ff20a8b96b23d01e050e88"

# The configs, each passing every rule in its INVARIANTS line.
CONFIGS = (
    "ci-fan", "ci-fan-crash", "ci-fan-lag", "ci-window", "ci-window-fan",
    "ci-arbitration", "ci-arbitration-rest-heat", "ci-arbitration-window",
    "ci-apply", "ci-adopt", "ci-adopt-restart", "ci-adopt-giveup", "ci-leave",
)

# Each goal must break in its config: a path to the behavior exists.
COVERS = {
    "NeverFlips": "ci-arbitration",
    "NeverHoldBlocksACall": "ci-arbitration",
    "NeverStrictHoldAcrossAStart": "ci-fan",
    "NeverKnownExceptionLosesAPick": "ci-fan",
    "NeverPaused": "ci-window",
    "NeverOverrideRunning": "ci-window",
    "NeverPauseRestored": "ci-window",
    "NeverLagEcho": "ci-fan-lag",
    "NeverTwoBehindEcho": "ci-fan-lag",
    "NeverRefused": "ci-apply",
    "NeverCutShort": "ci-apply",
    "NeverAdopts": "ci-adopt",
    "NeverLatePreStartWrite": "ci-adopt-restart",
    "NeverForgets": "ci-adopt-giveup",
    "NeverPressesUnqueued": "ci-adopt-giveup",
    "NeverPressesARefusedValue": "ci-adopt-giveup",
    "NeverWritesWithNoSetpointShown": "ci-adopt-giveup",
    "NeverKeepsAShownValueApart": "ci-adopt-giveup",
    "NeverLeftAlone": "ci-leave",
}

# An open finding's rule, which must keep breaking until the finding is fixed and the
# rule moves into its config's INVARIANTS (docs/formal/PARKED-FINDINGS.md). None is open.
# SM-10's QueuedWriteNeverAdopted was here until Nov 17, 2026. Its paths (b) and (c) are now
# an accepted known cost, so it is checked neither way; QueuedWriteKept is the checked rule.
# SM-11's path (ii), QueuedWriteKeptOnAPressOfAnUnqueuedWrite, was here from Nov 29, 2026 until
# fix round 9 of the parked-setpoint lane, which fixed it; it is checked in ci-adopt-giveup.
FINDINGS: dict[str, str] = {}

# id: (what breaks, exact text once in the spec, its replacement, config, rule that must break).
MUTANTS = {
    "S1": ("the hold is ignored", "allowed == stamp = NoTime \\/ real - stamp >= H",
           "allowed == TRUE", "ci-arbitration", "NoFlipInDwell"),
    "S2": ("the hold runs a tick long", "allowed == stamp = NoTime \\/ real - stamp >= H",
           "allowed == stamp = NoTime \\/ real - stamp >= H + 1", "ci-arbitration", "NoExtraWait"),
    "S3": ("a change isn't stored", "/\\ storedStamp' = IF changed THEN real ELSE storedStamp",
           "/\\ storedStamp' = storedStamp", "ci-arbitration", "RestartRestores"),
    "S4": ("a start loses the mode", "newMode == IF storedMode = None THEN \"cool\" ELSE storedMode",
           "newMode == \"cool\"", "ci-arbitration", "RestartRestores"),
    "S5": ("a start restarts the hold", "/\\ stamp' = storedStamp", "/\\ stamp' = real",
           "ci-arbitration", "HoldClockKept"),
    "S6": ("a head isn't parked for the mode",
           "ELSE IF nl[r] = state THEN state ELSE \"fan_only\"]",
           "ELSE IF nl[r] \\in Modes THEN nl[r] ELSE \"fan_only\"]", "ci-arbitration", "HeadsFollowMode"),
    "F1": ("the hold doesn't stop the write", "IN  IF ob.held THEN [f |-> g, token |-> None]",
           "IN  IF FALSE THEN [f |-> g, token |-> None]", "ci-fan", "ManualFanKept"),
    "F2": ("a departure isn't read", "ELSE IF o \\notin {f.cmd, f.prev} \\cup f.older\n    THEN [f |-> HoldAt(f, o), held |-> TRUE]",
           "ELSE IF FALSE\n    THEN [f |-> HoldAt(f, o), held |-> TRUE]", "ci-fan", "ManualFanKept"),
    "F3": ("a hold doesn't survive a start", "ELSE IF restoredHeld THEN [f |-> HoldAt(f, o), held |-> TRUE]",
           "ELSE IF FALSE THEN [f |-> HoldAt(f, o), held |-> TRUE]", "ci-fan", "ManualFanKept"),
    "F4": ("a stop writes no restore data", "LET record == IF crash THEN saved ELSE Dumped",
           "LET record == NoDump", "ci-fan", "ManualFanShown"),
    "F5": ("only the last command is an echo", "ELSE IF o \\notin {f.cmd, f.prev} \\cup f.older",
           "ELSE IF o # f.cmd", "ci-fan-lag", "NoFalseHold"),
    "F6": ("a rewrite rolls the memory, with no older writes to fall back on",
           ("IF t = None \\/ t = f.cmd THEN f\n    ELSE [f EXCEPT !.prev = IF f.cmd = None THEN t ELSE f.cmd, !.cmd = t,\n"
            "                   !.older = (f.older \\cup ({f.prev} \\cap RungSet)) \\ {t, f.cmd}]"),
           "IF t = None THEN f\n    ELSE [f EXCEPT !.prev = IF f.cmd = None THEN t ELSE f.cmd, !.cmd = t, !.older = {}]",
           "ci-fan-lag", "NoFalseHold"),
    "F7": ("older writes aren't remembered", "ELSE IF o \\notin {f.cmd, f.prev} \\cup f.older",
           "ELSE IF o \\notin {f.cmd, f.prev}", "ci-fan-lag", "NoFalseHoldTwoBehind"),
    "F8": ("older writes still count once the head has caught up", "/\\ fanOlder' = IF lands THEN {} ELSE rolled.older",
           "/\\ fanOlder' = rolled.older", "ci-fan", "ManualFanKept"),
    "F9": ("a start forgets the older writes", "/\\ fanOlder' = IF carries THEN {t \\in record.older : InCeiling(t)} \\ {fanCmd', fanPrev'} ELSE {}",
           "/\\ fanOlder' = {}", "ci-fan-lag", "NoFalseHoldTwoBehind"),
    "W1": ("a pause leaves the head running", "IF r = 1 /\\ isPaused THEN \"off\"\n                  ELSE IF nl[r]",
           "IF FALSE THEN \"off\"\n                  ELSE IF nl[r]", "ci-window", "PauseStopsHead"),
    "W2": ("a pause writes the fan", "IN [f |-> ob.f, token |-> None]",
           "IN [f |-> ob.f, token |-> IF fanShown = \"auto\" THEN None ELSE \"auto\"]", "ci-window-fan", "PauseStopsHead"),
    "W3": ("a paused room still calls", "dem == [r \\in RoomIds |-> IF r = 1 /\\ isPaused THEN None ELSE Demand(pos[r])]",
           "dem == [r \\in RoomIds |-> Demand(pos[r])]", "ci-window", "PauseStopsHead"),
    "W4": ("a pause isn't stored", "/\\ storedWin' = newWin /\\ storedOverride' = override0",
           "/\\ storedOverride' = override0 /\\ UNCHANGED storedWin", "ci-window", "RestartRestores"),
    "W5": ("an override is forgotten by a start", "/\\ winState' = storedWin /\\ winOverride' = storedOverride",
           "/\\ winState' = storedWin /\\ winOverride' = None", "ci-window", "RestartRestores"),
    "W6": ("a takeover doesn't hold", "THEN IF raw = \"open\" \\/ wasPaused \\/ prior = Overridden THEN Overridden ELSE Closed",
           "THEN Paused", "ci-window", "OverrideHolds"),
    "W7": ("a takeover ends with the window still open", "override0 == IF winRead = \"closed\" THEN None ELSE winOverride",
           "override0 == IF winRead # \"open\" THEN None ELSE winOverride", "ci-window", "OverrideHolds"),
    "P1": ("the mode isn't recorded before the heads are sent it",
           "/\\ storedMode' = IF changed THEN state ELSE storedMode",
           "/\\ storedMode' = IF changed /\\ ~WithSplit THEN state ELSE storedMode", "ci-apply", "RecordLeadsHeads"),
    "P2": ("an apply an input overtook counts as a decision", "/\\ decided' = (left' = {} /\\ fresh)",
           "/\\ decided' = (left' = {})", "ci-apply", "HeadsFollowMode"),
    "A1": ("a setpoint write isn't remembered", "m1 == Wrote(m0, target, spShown)", "m1 == m0",
           "ci-adopt", "OwnWriteNeverAdopted"),
    "A2": ("a hold doesn't stop the write", "/\\ ~holding /\\ spShown # target /\\ Len(spQueue) < QueueMax",
           "/\\ spShown # target /\\ Len(spQueue) < QueueMax", "ci-adopt", "HoldBlocksWrite"),
    "A3": ("a start loses the memory", "/\\ spMem' = mem\n", "/\\ spMem' = <<>>\n",
           "ci-adopt", "StartWriteNeverAdopted"),
    "A6": ("a process start loses the memory, as before the store kept it", "/\\ spMem' = mem\n",
           "/\\ spMem' = IF process THEN <<>> ELSE mem\n", "ci-adopt-restart", "StartWriteNeverAdopted"),
    "A4": ("a rewrite of the last value is kept once",
           "THEN [m EXCEPT ![Len(m)].n = IF @ < QueueMax THEN @ + 1 ELSE @]", "THEN m",
           "ci-adopt", "QueuedWriteKept"),
    "A5": ("a person's value replaces a value with copies still to come",
           "ELSE IF mem[1].n > 0 THEN <<[v |-> v, n |-> 0]>> \\o mem",
           "ELSE IF FALSE THEN <<[v |-> v, n |-> 0]>> \\o mem", "ci-adopt", "QueuedWriteKept"),
    "A7": ("a value is forgotten before its echo wait ends, while a write of it is still queued",
           "    /\\ ~InQueue(spQueue, v)\n    /\\ spDue' = spDue \\cup {v}",
           "    /\\ TRUE\n    /\\ spDue' = spDue \\cup {v}", "ci-adopt-giveup", "ForgottenWriteNeverAdopted"),
    "A8": ("a given-up value is never forgotten, as on main", "Gone(mem) == spDue \\cap Outstanding(mem)",
           "Gone(mem) == {}", "ci-adopt-giveup", "GivenUpPressIsAPerson"),
    "A9": ("a report is read before the guard looks", "    LET mem == Look(spMem)\n        own == Own(mem, v)",
           "    LET mem == spMem\n        own == Own(mem, v)", "ci-adopt-giveup", "GivenUpPressIsAPerson"),
    "A10": ("a value written again keeps its old echo wait",
            "/\\ spDue' = (spDue \\ (IF never THEN {} ELSE {target})) \\cap Outstanding(m2)",
            "/\\ spDue' = spDue \\cap Outstanding(m2)", "ci-adopt-giveup", "ForgottenWriteNeverAdopted"),
    "A11": ("a refused call's value stays remembered with no copy, as on main",
            "THEN Withdraw(m1, target) ELSE m1",
            "THEN Refused(m1, target) ELSE m1",
            "ci-adopt-giveup", "RefusedPressIsAPerson"),
    "A12": ("a parked write the guard stops waiting for is handed back at once, as in fix round 7",
            "    /\\ WithGiveUp /\\ WithAdopt /\\ Gone(spMem) # {}\n    /\\ spMem' = Look(spMem) /\\ spQueue'",
            "    /\\ WithGiveUp /\\ WithAdopt\n    /\\ \\E v \\in Setpoints \\cup {0} : spMem' = IF v = 0 THEN Look(spMem) ELSE Refused(Look(spMem), v)\n    /\\ spQueue'",
            "ci-adopt-giveup", "QueuedWriteKept"),
    "A13": ("a forgotten value keeps its later entries while the head shows it, as at 49bd1a8",
            "Abandon(mem, vs) == IF Len(mem) = 0 THEN mem ELSE <<mem[1]>> \\o SelectSeq(Tail(mem), LAMBDA e : e.v \\notin vs)",
            "Abandon(mem, vs) == IF Len(mem) = 0 THEN mem ELSE <<mem[1]>> \\o SelectSeq(Tail(mem), LAMBDA e : e.v \\notin vs \\/ e.v = mem[1].v)",
            "ci-adopt-giveup", "LookForgetsEveryDueValue"),
    "A14": ("a refused call's copy stays until its echo wait ends, as in fix round 8",
            "THEN Withdraw(m1, target) ELSE m1",
            "THEN m1 ELSE m1",
            "ci-adopt-giveup", "RefusedLeavesNoCopy"),
    "A15": ("a report passes a write that can still land (SM-11 path (ii))",
            "kept == IF WithGiveUp THEN SelectSeq(SubSeq(mem, 1, i - 1), LAMBDA e : e.n > 0 /\\ e.v \\notin due)",
            "kept == IF FALSE THEN SelectSeq(SubSeq(mem, 1, i - 1), LAMBDA e : e.n > 0 /\\ e.v \\notin due)",
            "ci-adopt-giveup", "QueuedWriteKeptOnAPressOfAnUnqueuedWrite"),
    "A16": ("a report that would pass a write that can still land reads as a person's press",
            "    LET mem == Look(spMem)\n        own == Own(mem, v)",
            "    LET mem == Look(spMem)\n        own == Own(mem, v) /\\ Len(CaughtUp(mem, v)) = Len(mem) - (CHOOSE i \\in 1..Len(mem) : mem[i].v = v /\\ \\A j \\in 1..i - 1 : mem[j].v # v) + 1",
            "ci-adopt-giveup", "OwnWriteNeverAdopted"),
    "A17": ("a refused call still lands (a head that can send a call it raised on, not ESPHome)",
            "/\\ spQueue' = IF outcome = \"taken\" THEN Append(",
            "/\\ spQueue' = IF outcome # \"lost\" THEN Append(",
            "ci-adopt-giveup", "OwnWriteNeverAdopted"),
    "A18": ("a refused write into an empty memory, the head showing no setpoint, stays first, as at cb0caa6",
            "ELSE IF (i > 1 \\/ mem[i].v # spShown) /\\ mem[i].n = 1 THEN",
            "ELSE IF i > 1 /\\ mem[i].n = 1 THEN",
            "ci-adopt-giveup", "UnshownWriteNotKeptAsShown"),
    "A19": ("a lost write into an empty memory, the head showing no setpoint, stays first once its echo wait ends, as at cb0caa6",
            "/\\ mem[1].n > 0 /\\ mem[1].v # shown THEN Tail(e) ELSE e",
            "/\\ mem[1].n > 0 /\\ FALSE THEN Tail(e) ELSE e",
            "ci-adopt-giveup", "GivenUpPressIsAPerson"),
    "A20": ("the look a report makes judges the first entry by that report, not by the state before it",
            "    LET mem == Look(spMem)\n        own == Own(mem, v)",
            "    LET mem == LookAs(spMem, v)\n        own == Own(mem, v)",
            "ci-adopt-giveup", "GivenUpPressIsAPerson"),
    "A21": ("a write of the shown value while the head shows no setpoint merges into it, as at f944ab1",
            "/\\ m[Len(m)].v = v /\\ (~WithGiveUp \\/ Len(m) > 1 \\/ m[1].n > 0)",
            "/\\ m[Len(m)].v = v",
            "ci-adopt-giveup", "ShownValueNeverForgotten"),
    "A22": ("a report leaves the copies still to come on the value the head shows, as at f944ab1",
            "THEN IF WithGiveUp /\\ c > 0 THEN",
            "THEN IF FALSE THEN",
            "ci-adopt-giveup", "CopiedFirstIsUnshown"),
    "A23": ("the start does not look at the head, so a write that landed while MXZ was not running is not shown, as at 4de28a3",
            "mem == StartLook(spMem, shown)",
            "mem == spMem",
            "ci-adopt-giveup", "ShownValueNeverForgotten"),
    # Leave the head on at target (WithLeave): the code's twins are H26 to H28 in tools/code_mutants.py.
    "L1": ("a room stays left alone in the old mode after a flip",
           "newAl == [r \\in RoomIds |-> IF candAl[r] = state THEN state ELSE None]",
           "newAl == candAl", "ci-leave", "AloneInSharedMode"),
    "L2": ("a room whose run ends with a call the other way is left alone",
           "IF WithLeave /\\ ~(r = 1 /\\ isPaused) /\\ nl[r] = \"\" /\\ dem[r] = None",
           "IF WithLeave /\\ ~(r = 1 /\\ isPaused) /\\ nl[r] = \"\"", "ci-leave", "AloneHasNoCall"),
    "L3": ("a parked head is turned on to idle in the shared mode",
           "ELSE IF head[r] = mode /\\ ended[r] THEN mode",
           "ELSE IF ended[r] THEN mode", "ci-leave", "NoWakeToIdle"),
    # The never-off rule (never_off.py): the code's twins are C76 to C79 in tools/code_mutants.py.
    "L4": ("a room left alone is parked at the next decision, as the forgotten memory of #198 did",
           "THEN IF alone[r] \\in Modes THEN IF head[r] = state",
           "THEN IF FALSE THEN IF head[r] = state", "ci-leave", "NoOffWhileLeftOn"),
    "L5": ("the first decision after restart parks a head newly left alone",
           "IF newAl[r] = state THEN state ELSE runs[r]",
           "IF newAl[r] = state /\\ ~resumed[r] THEN state ELSE runs[r]", "ci-leave", "NoOffWhileLeftOn"),
    "L6": ("an old run forces a park even though the head already runs the new call",
           "IF WithLeave /\\ Demand(pos[r]) \\in Modes /\\ head[r] = Demand(pos[r])",
           "IF FALSE", "ci-leave", "NoOffWhileLeftOn"),
    "L7": ("the first decision forgets the restart seed of a satisfied running head",
           "ended == [r \\in RoomIds |-> latch[r] = mode \\/ resumed[r]]",
           "ended == [r \\in RoomIds |-> latch[r] = mode]", "ci-leave", "NoOffWhileLeftOn"),
    # A switch with the head already in the new mode (reviews 15 and 16): the code's twins are
    # C89 and C90 in tools/code_mutants.py.
    "L8": ("a head left on in the old mode that a person pressed into the new one is parked at the switch",
           "IF head[r] = state THEN state ELSE alone[r]",
           "alone[r]", "ci-leave", "NoOffWhileLeftOn"),
    "L9": ("a run that ends at a switch, its head already in the new mode, is parked",
           "ELSE IF changed /\\ head[r] = state /\\ ended[r] THEN state",
           "ELSE IF FALSE THEN state", "ci-leave", "NoOffWhileLeftOn"),
}

def java() -> list[str]:
    return [os.environ.get("JAVA", "java"), "-XX:+UseParallelGC", "-Xmx4g"]


def jar() -> str:
    path = os.environ.get("TLA2TOOLS")
    if not path:
        sys.exit("set TLA2TOOLS to a tla2tools.jar")
    with open(path, "rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if digest != TLA2TOOLS_SHA256:
        sys.exit(f"{path}: sha256 {digest}, expected {TLA2TOOLS_SHA256}")
    return path


def tlc(folder: Path, config: str, out: Path) -> tuple[str, str]:
    """Run one config in ``folder``: ("pass", states), or ("broke", rule), or ("error", text)."""
    with tempfile.TemporaryDirectory() as meta, out.open("w") as log:
        done = subprocess.run(
            [*java(), "-cp", jar(), "tlc2.TLC", "-workers", os.environ.get("TLC_WORKERS") or "auto",
             "-cleanup", "-metadir", meta, "-config", f"{config}.cfg", f"{SPEC}.tla"],
            cwd=folder, stdout=log, stderr=subprocess.STDOUT, check=False,
        )
    text = out.read_text()
    broke = re.search(r"Error: Invariant (\w+) is violated", text)
    if broke:
        return "broke", broke.group(1)
    states = re.search(r"([\d,]+) states generated, ([\d,]+) distinct states found, 0 states left", text)
    if done.returncode == 0 and states and "Model checking completed. No error" in text:
        return "pass", states.group(2)
    return "error", f"exit {done.returncode}; see {out}"


def scratch_spec(root: Path, text: str, configs: list[tuple[str, str]]) -> None:
    (root / f"{SPEC}.tla").write_text(text)
    for name, config in configs:
        (root / f"{name}.cfg").write_text(config)


def only_rule(config: str, rule: str) -> str:
    """The config with its INVARIANTS line replaced by one rule."""
    return re.sub(r"^INVARIANTS .*$", f"INVARIANTS {rule}", config, count=1, flags=re.MULTILINE)


def run_check(out: Path, configs: tuple[str, ...] = CONFIGS) -> bool:
    good = True
    for config in configs:
        started = time.monotonic()
        result, detail = tlc(TLA, config, out / f"tlc-{config}.out")
        good = good and result == "pass"
        print(f"{'OK  ' if result == 'pass' else 'FAIL'} check {config}: {result} {detail} "
              f"({time.monotonic() - started:.0f} s)", flush=True)
    return good


def run_cover(out: Path, configs: tuple[str, ...] = CONFIGS) -> bool:
    """Each goal, and each open finding's rule, must break in its config."""
    good = True
    spec = (TLA / f"{SPEC}.tla").read_text()
    for goal, config in {**COVERS, **FINDINGS}.items():
        if config not in configs:
            continue
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            scratch_spec(root, spec, [("c", only_rule((TLA / f"{config}.cfg").read_text(), goal))])
            result, detail = tlc(root, "c", out / f"cover-{goal}.out")
        passed = result == "broke" and detail == goal
        good = good and passed
        print(f"{'OK  ' if passed else 'FAIL'} cover {goal} in {config}: {result} {detail}", flush=True)
    return good


def run_mutants(out: Path, only: list[str], configs: tuple[str, ...] = CONFIGS) -> bool:
    good = True
    spec = (TLA / f"{SPEC}.tla").read_text()
    for name, (what, old, new, config, rule) in MUTANTS.items():
        if (only and name not in only) or config not in configs:
            continue
        if spec.count(old) != 1:
            print(f"FAIL mutant {name}: its text is not in the spec exactly once")
            good = False
            continue
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            scratch_spec(root, spec.replace(old, new), [("m", only_rule((TLA / f"{config}.cfg").read_text(), rule))])
            result, detail = tlc(root, "m", out / f"mutant-{name}.out")
        passed = result == "broke" and detail == rule
        good = good and passed
        print(f"{'OK  ' if passed else 'FAIL'} mutant {name} ({what}): {result} {detail}, wanted {rule}", flush=True)
    return good


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("what", choices=("check", "cover", "mutants", "all"))
    parser.add_argument("only", nargs="*", help="mutant ids, for mutants")
    parser.add_argument("--config", action="append", choices=CONFIGS,
                        help="run only this config and its goals and broken copies (may be given again)")
    parser.add_argument("--out", type=Path, help="where each run's TLC output is kept (default: a temp folder)")
    args = parser.parse_args()
    configs = tuple(args.config) if args.config else CONFIGS
    for name in args.only:
        if name not in MUTANTS or MUTANTS[name][3] not in configs:
            parser.error(f"no broken copy of the spec named {name} is in the configs run")
    out = args.out or Path(tempfile.mkdtemp(prefix="mxz-formal-"))
    out.mkdir(parents=True, exist_ok=True)
    print(f"output in {out}", flush=True)
    good = True
    if args.what in ("check", "all"):
        good = run_check(out, configs) and good
    if args.what in ("cover", "all"):
        good = run_cover(out, configs) and good
    if args.what in ("mutants", "all"):
        good = run_mutants(out, args.only, configs) and good
    print("FORMAL_OK" if good else "FORMAL_FAILED", flush=True)
    return 0 if good else 1


if __name__ == "__main__":
    raise SystemExit(main())
