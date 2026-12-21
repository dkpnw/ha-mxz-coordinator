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
    "NeverDefersFanMidFlight": "ci-fan-lag",
    "NeverRefused": "ci-apply",
    "NeverCutShort": "ci-apply",
    "NeverAdopts": "ci-adopt",
    "NeverLatePreStartWrite": "ci-adopt-restart",
    "NeverForgets": "ci-adopt-giveup",
    "NeverPressesUnqueued": "ci-adopt-giveup",
    "NeverPressesARefusedValue": "ci-adopt-giveup",
    "NeverWritesWithNoSetpointShown": "ci-adopt-giveup",
    "NeverWritesConfirmedWhileBlank": "ci-adopt-giveup",
    "NeverLeftAlone": "ci-leave",
}

# An open finding's rule, which must keep breaking until the finding is fixed and the
# rule moves into its config's INVARIANTS (docs/formal/PARKED-FINDINGS.md). None is open.
# SM-10's QueuedWriteNeverAdopted was here until Nov 17, 2026. Its paths (b) and (c) are now
# an accepted known cost, so it is checked neither way; QueuedWriteKept is the checked rule.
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
    "F2": ("a departure isn't read", "ELSE IF o \\notin {f.cmd, f.prev}\n    THEN [f |-> HoldAt(f, o), held |-> TRUE]",
           "ELSE IF FALSE\n    THEN [f |-> HoldAt(f, o), held |-> TRUE]", "ci-fan", "ManualFanKept"),
    "F3": ("a hold doesn't survive a start", "ELSE IF restoredHeld THEN [f |-> HoldAt(f, o), held |-> TRUE]",
           "ELSE IF FALSE THEN [f |-> HoldAt(f, o), held |-> TRUE]", "ci-fan", "ManualFanKept"),
    "F4": ("a stop writes no restore data", "LET record == IF crash THEN saved ELSE Dumped",
           "LET record == NoDump", "ci-fan", "ManualFanShown"),
    "F5": ("only the last command is an echo", "ELSE IF o \\notin {f.cmd, f.prev}",
           "ELSE IF o # f.cmd", "ci-fan-lag", "NoFalseHold"),
    "F7": ("a changed speed can pass a pending command",
           "fanPending = None THEN fan.token ELSE None",
           "fanPending # fan.token THEN fan.token ELSE None", "ci-fan-lag", "NoFalseHoldTwoBehind"),
    "F9": ("a start forgets the pending speed", "IF moved THEN None ELSE record.pending",
           "None", "ci-fan-lag", "AtMostOneFanInFlight"),
    "F10": ("a second command goes out before confirmation",
            "fanPending = None THEN fan.token ELSE None",
            "TRUE THEN fan.token ELSE None", "ci-fan-lag", "AtMostOneFanInFlight"),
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
    "A1": ("a write is never registered", "IF never THEN NoSp ELSE target", "NoSp",
           "ci-adopt", "OwnWriteNeverAdopted"),
    "A2": ("a hold doesn't stop the write", "~holding /\\ spShown # target", "spShown # target",
           "ci-adopt", "HoldBlocksWrite"),
    "A3": ("a start loses the pending write", "spPending' = restored", "spPending' = NoSp",
           "ci-adopt", "StartWriteNeverAdopted"),
    "A5": ("adoption clears a write still on the way", "UNCHANGED spPending", "spPending' = NoSp",
           "ci-adopt", "QueuedWriteKept"),
    "A6": ("a process start loses the pending write", "spPending' = restored",
           "spPending' = IF process THEN NoSp ELSE restored", "ci-adopt-restart", "StartWriteNeverAdopted"),
    "A7": ("the deadline passes while the write can still land",
           "spWire.v # spPending", "TRUE", "ci-adopt-giveup", "ForgottenWriteNeverAdopted"),
    "A8": ("a lost write never expires", "Look == IF spExpired THEN NoSp ELSE spPending",
           "Look == spPending", "ci-adopt-giveup", "GivenUpPressIsAPerson"),
    "A9": ("reports match before expiry", "own == Own(Look, v)", "own == Own(spPending, v)",
           "ci-adopt-giveup", "GivenUpPressIsAPerson"),
    "A10": ("a retry inherits the old deadline", "spExpired' = FALSE /\\ writeInHold'",
            "spExpired' = spExpired /\\ writeInHold'", "ci-adopt-giveup", "ForgottenWriteNeverAdopted"),
    "A11": ("a refused target becomes confirmed", "spConfirmed' = baseline",
            "spConfirmed' = IF never THEN target ELSE baseline", "ci-adopt-giveup", "RefusedPressIsAPerson"),
    "A12": ("ending a park discards a live write", "spExpired /\\ spPending # NoSp\n    /\\ spPending' = Look",
            "spPending # NoSp\n    /\\ spPending' = NoSp", "ci-adopt-giveup", "QueuedWriteKept"),
    "A13": ("expiry keeps a pending copy of the confirmed value",
            "Look == IF spExpired THEN", "Look == IF spExpired /\\ spPending # spConfirmed THEN",
            "ci-adopt-giveup", "LookForgetsEveryDueValue"),
    "A14": ("a refused write stays pending", "IF never THEN NoSp ELSE target", "target",
            "ci-adopt-giveup", "RefusedLeavesNoCopy"),
    "A17": ("a refused call can still land", 'IF outcome = "taken" THEN', 'IF outcome # "lost" THEN',
            "ci-adopt-giveup", "OwnWriteNeverAdopted"),
    "A18": ("a refusal on a blank head seeds the confirmed value", "spConfirmed' = baseline",
            "spConfirmed' = IF never /\\ spShown = NoSp THEN target ELSE baseline",
            "ci-adopt-giveup", "UnshownWriteNotKeptAsShown"),
    "A19": ("a lost first write stays remembered while blank", "Look == IF spExpired THEN",
            "Look == IF spExpired /\\ spShown # NoSp THEN", "ci-adopt-giveup", "GivenUpPressIsAPerson"),
    "A20": ("the arriving report rescues its own expired write", "own == Own(Look, v)",
            "own == Own(IF v = spPending THEN spPending ELSE Look, v)",
            "ci-adopt-giveup", "GivenUpPressIsAPerson"),
    "A21": ("writing the confirmed value while blank erases it", "spConfirmed' = baseline",
            "spConfirmed' = IF spShown = NoSp /\\ target = baseline THEN NoSp ELSE baseline",
            "ci-adopt-giveup", "ShownValueNeverForgotten"),
    "A23": ("a start misses a write that landed during downtime", "spConfirmed' = IF matches THEN shown ELSE spConfirmed",
            "spConfirmed' = spConfirmed", "ci-adopt-giveup", "ShownValueNeverForgotten"),
    "A24": ("a second write can pass a pending one", "spShown # target /\\ Look = NoSp",
            "spShown # target", "ci-adopt", "AtMostOneWriteInFlight"),
    "A25": ("a send ignores a new value on the display",
            "baseline == IF spShown = NoSp THEN spConfirmed ELSE spShown",
            "baseline == IF spConfirmed = NoSp THEN spShown ELSE spConfirmed",
            "ci-adopt-giveup", "ShownValueNeverForgotten"),
    "A26": ("a start counts the old confirmation as a new echo",
            "shown = Look /\\ shown # spConfirmed", "shown = Look", "ci-adopt-giveup", "AtMostOneWriteInFlight"),
    "A27": ("the timeout clears the deadline but leaves the write pending",
            "spPending' = Look /\\ spExpired' = FALSE\n    /\\ spConfirmed'",
            "spPending' = spPending /\\ spExpired' = FALSE\n    /\\ spConfirmed'",
            "ci-adopt-giveup", "LookForgetsEveryDueValue"),
    "A28": ("a start confirms a pending write on a blank display",
            "spConfirmed' = IF matches THEN shown ELSE spConfirmed",
            ("spConfirmed' = IF shown = NoSp /\\ spConfirmed = NoSp THEN spPending "
             "ELSE IF matches THEN shown ELSE spConfirmed"),
            "ci-adopt-giveup", "UnshownWriteNotKeptAsShown"),
    "A29": ("a start forgets a lost write", "spPending' = restored",
            "spPending' = IF spWire = NoWire THEN NoSp ELSE restored", "ci-adopt-giveup", "AtMostOneWriteInFlight"),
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
