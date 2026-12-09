"""Write saved_with_head_write_state.json: saved_by_this_release.json with writes in flight at the
stop and the head_write_state section this release's helpers build from them.

Run from this repository, then check it on 3.23.0 (rollback_check_on_3_23_0.py):

    PYTHONPATH=. python tests/fixtures/room_state/gen_saved_with_head_write_state.py

The writes still in flight, in the legacy records the store already keeps: on the Study's head
MXZ's cool and its setpoint 74, with 73 before it, over a head last seen off at 72; on the Den's
head a heat the head refused, and the fan speed auto, which the head was still behind (older
speeds in its fan record). Every head, sensor and window is invented.
"""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

from tests.test_one_write_migration import A, B, migrated_store

HERE = Path(__file__).parent

LEGACY_HEAD_WRITES = {
    A: {"hvac_mode": [["off", 0], ["cool", 1]], "temperature": [[72.0, 0], [73.0, 1], [74.0, 1]]},
    B: {"hvac_mode": [["off", 0], ["heat", 0]]},
}


def main() -> None:
    fixture = json.loads((HERE / "saved_by_this_release.json").read_text())
    out = deepcopy(fixture)
    out["saved_by"] = f"{fixture['saved_by']} + one-write PR 2 helpers"
    key = f"mxz_coordinator.{fixture['entry']['entry_id']}.room_state"
    data = out["storage"][key]["data"]
    data["head_writes"] = LEGACY_HEAD_WRITES
    data["fan"][B]["older_fan_commands"] = ["high"]
    out["storage"][key]["data"] = dict(sorted(migrated_store(out).items()))
    (HERE / "saved_with_head_write_state.json").write_text(json.dumps(out, indent=1, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
