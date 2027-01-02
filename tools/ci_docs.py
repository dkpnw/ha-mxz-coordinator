"""Exit successfully only for a proven documentation-only GitHub event."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

# Review new pages before admitting them. FEATURES contains templates executed
# by tests and DEVELOPMENT supplies a lock path. Keep both on the full suite.
DOCUMENTS = {
    "CHANGELOG.md", "CODE_OF_CONDUCT.md", "CONTRIBUTING.md", "README.md", "SECURITY.md",
    "docs/ARCHITECTURE-RULES.md", "docs/CONFIGURATION.md", "docs/CREDITS.md",
    "docs/ENTITY-MAP.md", "docs/HOW-IT-WORKS.md", "docs/MIGRATION.md",
    "docs/RELEASING.md", "docs/SETUP.md", "docs/STATE-MACHINES.md",
    "docs/TROUBLESHOOTING.md", "docs/decision-review-trial.md",
}


def git(*args):
    return subprocess.check_output(["git", *args]).decode("utf-8")


def docs_diff(base, head):
    # Without rename detection a move is a deletion AND an addition. Raw -z
    # keeps paths intact and exposes mode changes, symlinks and submodules.
    raw = git("diff", "--raw", "--no-renames", "-z", base, head, "--")
    if not raw or not raw.endswith("\0"):
        return False
    fields = raw[:-1].split("\0")
    for metadata, path in zip(fields[::2], fields[1::2], strict=True):
        old, new, _, _, status = metadata.split()
        if path not in DOCUMENTS or status not in {"A", "M", "D"}:
            return False
        if old not in {":100644", ":000000"} or new not in {"100644", "000000"}:
            return False
    return True


def docs_only(event, payload):
    if event == "pull_request":
        pr = payload["pull_request"]
        base, head = pr["base"]["sha"], pr["head"]["sha"]
    elif event == "push" and payload["ref"] == "refs/heads/main" and not payload["created"]:
        base, head = payload["before"], payload["after"]
    else:
        return False
    if not all(re.fullmatch("[0-9a-f]{40}", sha) and sha != "0" * 40 for sha in (base, head)):
        return False

    if event == "push":
        return git("rev-parse", "HEAD").strip() == head and docs_diff(base, head)

    # Compare the PR itself from its fork point, then check what CI actually
    # tests on the synthetic merge. A stale or unexpected checkout runs in full.
    if git("rev-parse", "HEAD^1", "HEAD^2").splitlines() != [base, head]:
        return False
    fork, = git("merge-base", "--all", base, head).splitlines()
    return docs_diff(fork, head) and docs_diff(base, "HEAD")


def main():
    try:
        payload = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
        return docs_only(os.environ["GITHUB_EVENT_NAME"], payload)
    except (KeyError, TypeError, ValueError, OSError, subprocess.CalledProcessError) as error:
        print(f"Cannot verify documentation-only changes, running full suite ({type(error).__name__})")
        return False


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
