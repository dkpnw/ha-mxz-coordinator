"""The simulator's "One room wants cool, one wants heat" preset, run on the page's own code.

Studio (79 °F, target 70, first in the room order) wants cool and Den (66 °F, target 70) wants
heat; the shared mode is cool. MXZ cools Studio all the way to 70 °F, then switches once to
heat for Den: one heat/cool switch and one coil-dry run in 40 simulated minutes. The page's
rooms move 1 °F a minute (``invented_house/model.py``); nothing here is a hardware result.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
BUNDLER = ROOT / "tools" / "simulator_bundle.py"

RUN = """
import json, sys
sys.path.insert(0, sys.argv[1])
import world
w = world.load("standoff")
out = []
for until in range(0, 2401, 5):
    w.advance(until)
    view = json.loads(w.view())
    rooms = {room["key"]: room for room in view["mxz"]["rooms"]}
    out.append({
        "t": view["now"], "mode": view["mxz"]["mode"],
        "studio": rooms["studio"]["temperature"], "studio_head": rooms["studio"]["mode"],
        "studio_call": (rooms["studio"]["demand"], rooms["studio"]["engage"]),
        "den": rooms["den"]["temperature"], "den_head": rooms["den"]["mode"],
        "den_flag": rooms["den"]["flag"],
    })
print(json.dumps(out))
"""


@pytest.fixture(scope="module")
def timeline(tmp_path_factory: pytest.TempPathFactory) -> list[dict[str, Any]]:
    tree = tmp_path_factory.mktemp("simulator")
    subprocess.run([sys.executable, str(BUNDLER), "--tree", str(tree)], check=True)
    done = subprocess.run([sys.executable, "-I", "-c", RUN, str(tree)],
                          capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def _runs(values: list[str]) -> list[str]:
    """Consecutive repeats folded: the order in which the values came."""
    out: list[str] = []
    for value in values:
        if not out or out[-1] != value:
            out.append(value)
    return out


def test_studio_finishes_to_70_before_den_is_served_with_one_switch(timeline: list[dict[str, Any]]) -> None:
    assert _runs([view["mode"] for view in timeline]) == ["cool", "heat"]
    switch = next(view["t"] for view in timeline if view["mode"] == "heat")
    reached = next(view["t"] for view in timeline if view["studio"] <= 70.0)
    assert reached <= switch
    # Studio's head cools until its run ends, dries its coil once, and is never sent cool again.
    assert _runs([view["studio_head"] for view in timeline]) == ["cool", "fan_only", "off"]
    assert all(view["studio_head"] == "cool" for view in timeline if view["t"] < reached)
    # Den's head is not sent heat until the switch, and then heats to its target.
    assert all(view["den_head"] != "heat" for view in timeline if view["t"] < switch)
    assert any(view["den_head"] == "heat" for view in timeline)
    assert any(view["den"] >= 70.0 for view in timeline if view["t"] > switch)
    # The cool run ended near 70, never at the 73 °F handoff.
    assert min(view["studio"] for view in timeline if view["t"] <= switch) <= 70.0


def test_den_is_shown_waiting_for_studio_while_it_finishes(timeline: list[dict[str, Any]]) -> None:
    """Before the switch, the plan has Studio calling cool, then running on with no call of its
    own (back inside the threshold), then done. While it calls, its call wins by room order and
    Den's flag says the mode is cool; while it runs on, Den's flag says it waits for Studio."""
    switch = next(view["t"] for view in timeline if view["mode"] == "heat")
    first_run = [view for view in timeline if view["t"] < switch]
    inside = [view for view in first_run if view["studio_call"] == ["neutral", "cool"]]
    calling = [view for view in first_run if view["studio_call"] == ["cool", "cool"]]
    assert inside and calling
    assert [view["studio_call"] for view in first_run] == (
        [["cool", "cool"]] * len(calling) + [["neutral", "cool"]] * len(inside)
        + [["neutral", "satisfied"]] * (len(first_run) - len(calling) - len(inside))
    )
    assert all(view["den_flag"] == "Waiting: Studio finishes first" for view in inside)
    assert all(view["den_flag"] == "Waiting: MXZ is in cool mode" for view in calling)
