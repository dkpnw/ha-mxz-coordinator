"""Doc contracts for README and CHANGELOG lines that drift from their sources.

- Configuration's settings table names each room page field and section by the label
  the page shows (strings.json is the oracle).
- A room page path in the guides written as bold steps (Configure → Rooms → (room) →
  **Section** → **Field**) is one the page has, so a field inside a section is reached
  through that section (strings.json is the oracle).
- The feature guide states the Mushroom climate card's +/- wait as Mushroom v5.2.3 ships it:
  ``DEFAULT_DEBOUCE_TIME = 2000`` (milliseconds) in ``src/shared/input-number.ts``,
  overridable by a theme through ``--mush-input-number-debounce``
  (``src/utils/theme.ts``). The tests can't fetch Mushroom, so the value is pinned
  here with its source.
- The upgrade notes for finish-first name every key the mode record keeps for its wait
  (``resume.wait_keys`` is the oracle).
- The README has one What's new section, for the newest release.
- Until its version is released, every README mention of a setting a beta added says so.
- CHANGELOG 3.10.0 says CONTRIBUTING.md replaced "3.9.0's stance"; the 3.9.0 notes
  must state that stance.
- Every issue form has what GitHub requires, and the generic head report asks for what
  a report needs. Tested by users lists only reports with a public GitHub link.
- RELEASING.md states the release cadence, and its step references point at the right steps.
  A release that passes the hardware check is tagged and published with no approval of its
  own, a failed check stops it, and no public doc asks for an approval per release.
- The Configure menu screenshot's alt text gives each page with its subtitle, and the room page
  screenshot's alt text gives what the page of a head that may be left on at target shows, top
  to bottom, starting its sections with When this room reaches target (strings.json and
  settings.py are the oracle). SETUP.md's note says that head is a simulated ESPHome head.
- Each screenshot the docs show is in the theme SETUP.md's note says (the pixels are the oracle).
- No screenshot's file name carries a version, so a page's link outlives the release it shows.
- Every filmed demo the docs show is a <picture> with a light and a dark copy that exist and
  are in the theme their names say, and its alt text says it comes from a test install with
  simulated heads and rooms, as the band on the image does. Every demo
  scene (verification/instance/scenes.py) is shown, and the README's first demo is the hook.
- The comfort-priority clip's caption says which winner comes within the Mode switch threshold
  before the clip ends, and what then keeps the mode (the invented house's run rate, the comfort
  journey's start, target and window, and the defaults in const.py are the oracle).
- The feature map's fan-hold entry explains why Fan auto turns off in the pick's second on one
  run and at the next compute on another, while the journey picks on a compute
  (``REQUEST_COOLDOWN``, the invented house's tick and the journey's ``LATER`` are the oracle).
- The feature map's mode-wait entry gives the stretches the card's count holds and the steps
  that differ from main's clip as the committed clip shows them (its pixels are the oracle).
- The Quick start installs from the Marketplace (Home Assistant 2026.11 or newer) and links to
  SETUP.md's HACS steps for older versions, which keep search, Download, restart and Add
  integration. The README's main badge opens the Marketplace.
- STATE-MACHINES.md's Reconfigure line names steps the flow has and the entry keys the save
  writes the rooms under, and says the save writes no registry record (the flow's own steps
  and const.py are the oracle for the names).
- The README stays inside its word budget (audit #38: 1,200 asked for, 1,549 reached),
  counted as the audit counted it: whitespace-separated words with the markup, which is what
  ``wc -w README.md`` prints.
- What that budget moved out of the README is still reached from it: every guide its
  Documentation list named is linked, its Remove section keeps the order and both warnings
  and links SETUP.md's steps, and its short credit list names the people CREDITS.md records
  and links that record and NOTICE.
- The Quick start says which Home Assistant version MXZ needs (hacs.json's floor is the
  oracle). The budget removed the badge that repeated it, so this is the README's one statement.
- The caption under the README's clip links More scenarios in HOW-IT-WORKS.md, which says how
  fast a running head moves its room in every clip (the invented house's run rate is the
  oracle) and that the MXZ rows run at the default settings. The budget took both sentences
  out of the caption.
- Every section link into the README from before that cut still lands in it, and the
  ``whats-new`` anchor sits on the What's new section. The integration's device page, its
  repair issues and the issue forms link to README sections by full URL, which the link
  check in test_doc_links.py does not follow.
- The README's short diagnostics section says room names and entity IDs stay in the file and
  links TROUBLESHOOTING.md, which has what the file holds, drops and keeps.
- The README's Tune it section scopes Configure to changing defaults rather than changing
  anything (heads, rooms, and sensors live in Reconfigure, docs/CONFIGURATION.md and
  docs/SETUP.md), and its What it does room-sensor bullet says MXZ makes/bases its decisions
  on the room sensor you pick rather than merely reading it (the head can still read its own
  thermistor, docs/HOW-IT-WORKS.md).
"""

import json
import re
import sys
from pathlib import Path

import pytest
import yaml
from PIL import Image, ImageChops, ImageStat

from custom_components.mxz_coordinator.config_flow import MXZConfigFlow
from custom_components.mxz_coordinator.const import (
    CONF_PRIORITY_ORDER,
    CONF_ROOMS,
    DEFAULT_DEMAND_THRESHOLD,
    DEFAULT_FINISH_WAIT,
    DEFAULT_MODE_HYSTERESIS,
    FINISH_DISTANCE_THRESHOLDS,
)
from custom_components.mxz_coordinator.settings import ROOM_SECTIONS, room_fields, shows
from custom_components.mxz_coordinator.timing import REQUEST_COOLDOWN

sys.path.append(str(Path(__file__).parents[1] / "verification" / "instance"))
import cards
from compose import BAND, EVERY, MARGIN
from journeys import comfort, fan_hold
from scenes import SCENES

from tests.test_doc_links import anchors
from tools.credits_check import credited_handles, credits_section

ROOM_STEP = json.loads(
    Path("custom_components/mxz_coordinator/strings.json").read_text()
)["options"]["step"]["room"]


def _rooms_rows(configuration: str) -> str:
    """The setting cells of the Rooms rows in Configuration's table: the **Rooms** row and those under it."""
    lines = configuration.splitlines()
    starts = [index for index, line in enumerate(lines) if line.startswith("| **Rooms**")]
    assert len(starts) == 1, starts
    cells = [lines[starts[0]].split("|")[2]]
    for line in lines[starts[0] + 1 :]:
        if not line.startswith("| |"):
            break
        cells.append(line.split("|")[2])
    return "\n".join(cells)


def _room_page_fields() -> list[str]:
    fields = list(ROOM_STEP["data"].values())
    for section in ROOM_STEP["sections"].values():
        fields.extend(section["data"].values())
    return fields


def _room_page_sections() -> list[str]:
    return [section["name"] for section in ROOM_STEP["sections"].values()]


def _missing_room_page_names(rows: str) -> list[str]:
    """Fields named in a cell, and sections as the cell's italic `*Section:*` prefix."""
    missing = [name for name in _room_page_fields() if name not in rows]
    return missing + [name for name in _room_page_sections() if f"*{name}:*" not in rows]


def test_room_page_names_come_from_the_page() -> None:
    """The oracle reads the real page: the hands-off switch and floor section are in it."""
    names = _room_page_fields() + _room_page_sections()
    assert "Let its own remote run it while disabled" in names
    assert "Freeze floor and overheat ceiling" in names
    assert len(names) == len(set(names)) >= 10


def test_configuration_rooms_rows_name_every_room_page_field_and_section() -> None:
    rows = _rooms_rows(Path("docs/CONFIGURATION.md").read_text())
    assert _missing_room_page_names(rows) == []


def test_rooms_rows_check_reports_a_dropped_name() -> None:
    """Negative: rows without the hands-off switch or the floor section are caught."""
    rows = _rooms_rows(Path("docs/CONFIGURATION.md").read_text())
    dropped = rows.replace("Let its own remote run it while disabled", "Hands-off")
    assert _missing_room_page_names(dropped) == ["Let its own remote run it while disabled"]
    dropped = rows.replace("*Freeze floor and overheat ceiling:*", "*Floors:*")
    assert _missing_room_page_names(dropped) == ["Freeze floor and overheat ceiling"]


def test_rooms_rows_stop_at_the_next_page() -> None:
    """Negative: a row of the next page doesn't count as a Rooms row."""
    table = "| **Rooms** | Head type | x |\n| | Allow Dry mode | x |\n| **Other** | Mine | x |\n"
    assert _rooms_rows(table).split("\n") == [" Head type ", " Allow Dry mode "]


# A room page path written as bold steps after the room, as the guides write them:
# "Configure → Rooms → (room) → **Section** → **Field**", or "the room" for "(room)".
ROOM_PATH = re.compile(r"Rooms\s+→\s+(?:\(room\)|the room)((?:\s+→\s+\*\*[^*]+\*\*)+)")


def _room_path_problems(text: str) -> list[str]:
    """Each bold room-page path that the page doesn't have: a first step that is neither a
    section nor a field outside the sections, or a second step that isn't in that section."""
    top = set(ROOM_STEP["data"].values())
    sections = {s["name"]: set(s["data"].values()) for s in ROOM_STEP["sections"].values()}
    problems = []
    for match in ROOM_PATH.finditer(text):
        steps = re.findall(r"\*\*([^*]+)\*\*", match.group(1))
        first, rest = steps[0], steps[1:]
        if first in top and not rest:
            continue
        if first in sections and (not rest or (len(rest) == 1 and rest[0] in sections[first])):
            continue
        problems.append(" → ".join(steps))
    return problems


# MIGRATION.md is left out: each of its notes describes the page as that release added it.
GUIDES = [Path("README.md"), *(p for p in sorted(Path("docs").glob("*.md")) if p.name != "MIGRATION.md")]


def test_room_page_paths_in_the_guides_are_on_the_page() -> None:
    """A field inside a section is reached through its section (strings.json is the oracle)."""
    found = {str(path): _room_path_problems(path.read_text()) for path in GUIDES}
    assert {path: problems for path, problems in found.items() if problems} == {}
    assert any(ROOM_PATH.search(path.read_text()) for path in GUIDES)


def test_room_path_check_reports_a_field_without_its_section_or_in_the_wrong_one() -> None:
    """Negative: a sectioned field named straight after the room, or under another section,
    or an unknown step, is caught; a section, or a section then its field, passes."""
    assert _room_path_problems("Configure → Rooms → (room) → **Head type**.") == ["Head type"]
    assert _room_path_problems("Rooms → the room → **Priority** → **Head type**") == [
        "Priority → Head type"
    ]
    assert _room_path_problems("Rooms →\n(room) → **Head wiring**") == ["Head wiring"]
    assert _room_path_problems(
        "Rooms → (room) → **Head and wiring** → **Head type**; Rooms → the room → "
        "**Door/window pause**; Rooms → (room) → **Allow Dry mode**"
    ) == []


COMFORT_STEP = json.loads(
    Path("custom_components/mxz_coordinator/strings.json").read_text()
)["options"]["step"]["comfort"]
COMFORT_SHOT = "mxz-configure-comfort-advanced.png"


def _comfort_shot_alt(configuration: str) -> str:
    alts = re.findall(rf'images/{re.escape(COMFORT_SHOT)}" alt="([^"]*)"', configuration)
    assert len(alts) == 1, alts
    return alts[0]


def _comfort_page_names() -> list[str]:
    """The Comfort page's fields, its Advanced section and that section's fields."""
    advanced = COMFORT_STEP["sections"]["advanced"]
    return [*COMFORT_STEP["data"].values(), advanced["name"], *advanced["data"].values()]


def _missing_comfort_names(alt: str) -> list[str]:
    return [name for name in _comfort_page_names() if name not in alt]


def test_comfort_shot_alt_names_every_field_the_page_shows() -> None:
    """The screenshot shows Comfort with Advanced open, so a field the page gains (finish-first
    added two) must be in the alt text, which is written from a retaken image."""
    alt = _comfort_shot_alt(Path("docs/CONFIGURATION.md").read_text())
    assert _missing_comfort_names(alt) == []


def test_comfort_shot_alt_check_reports_a_missing_field() -> None:
    """Negative: alt text that lacks a field of the page, or the section, is caught."""
    names = _comfort_page_names()
    assert "Longest wait for a running room" in names and "Cut in this far from target" in names
    alt = ", ".join(names)
    assert _missing_comfort_names(alt) == []
    assert _missing_comfort_names(alt.replace("Cut in this far from target", "")) == ["Cut in this far from target"]
    assert _missing_comfort_names(alt.replace("Advanced", "More")) == ["Advanced"]
    page = f'<img src="x/images/{COMFORT_SHOT}" alt="a"><img src="x/images/{COMFORT_SHOT}" alt="b">'
    with pytest.raises(AssertionError):
        _comfort_shot_alt(page)


MENU_STEP = json.loads(
    Path("custom_components/mxz_coordinator/strings.json").read_text()
)["options"]["step"]["init"]
MENU_SHOTS = ("mxz-configure-menu-light.png", "mxz-configure-menu-dark.png")
ROOM_SHOT = "mxz-configure-room.png"
# The room page in the screenshot: a simulated ESPHome head that lists dry and fan speeds and
# may be left on at target, so the page has no Head type; this section is opened.
ROOM_SHOT_HEAD = {"dry": True, "leave_alone": True, "fan": True, "head_type": False}
ROOM_SHOT_OPEN = "at_target"
# How many times each page shows the Configure menu. The README showed it once until its
# word budget (audit #38) left the menu to CONFIGURATION.md, which shows the copy that matches
# the reader's theme. The README stays in the check, so a menu shown there again is counted.
MENU_SHOT_COUNT = {Path("README.md"): 0, Path("docs/CONFIGURATION.md"): 1}


def _shot_alts(text: str, shots: tuple[str, ...]) -> list[str]:
    """The alt text of every <img> in ``text`` that shows one of ``shots``."""
    names = "|".join(re.escape(shot) for shot in shots)
    return re.findall(rf'<img src="[^"]*images/(?:{names})"[^>]*\balt="([^"]*)"', text)


def _not_in_order(text: str, names: list[str]) -> list[str]:
    """The ``names`` that ``text`` does not give in this order: each is looked for after the
    one before it."""
    missing, at = [], 0
    for name in names:
        found = text.find(name, at)
        if found < 0:
            missing.append(name)
        else:
            at = found + len(name)
    return missing


def _menu_names() -> list[str]:
    """Each page of the Configure menu and then its subtitle, top to bottom."""
    subtitles = MENU_STEP["menu_option_descriptions"]
    return [text for key, label in MENU_STEP["menu_options"].items() for text in (label, subtitles[key])]


def _room_shot_names() -> list[str]:
    """What the screenshot's room page shows, top to bottom: the fields above the sections,
    then each section the head has a field for, and the fields of the opened one."""
    names = [
        ROOM_STEP["data"][field.key] for field in room_fields(None) if shows(field, **ROOM_SHOT_HEAD)
    ]
    for key in ROOM_SECTIONS:
        shown = [field for field in room_fields(key) if shows(field, **ROOM_SHOT_HEAD)]
        if not shown:
            continue
        section = ROOM_STEP["sections"][key]
        names.append(section["name"])
        if key == ROOM_SHOT_OPEN:
            names += [section["data"][field.key] for field in shown]
    return names


def test_shot_names_come_from_the_pages() -> None:
    """The oracles read the real pages. Written here independently of strings.json."""
    menu = _menu_names()
    assert menu[:2] == ["Comfort", "Drift, mode switching, and resting mode"]
    assert menu[-2] == "Rooms" and len(menu) == 12
    room = _room_shot_names()
    assert room[:4] == [
        "Allow Dry mode", "When this room reaches target", "Leave the head on at target (beta)",
        "Head and wiring",
    ]
    assert room[-3:] == ["Fan boost limits", "Cloud or generic head (beta)", "Door/window pause"]
    assert "Head type" not in room and len(room) == 13


def test_menu_shot_alt_gives_each_page_with_its_subtitle() -> None:
    """The screenshot shows each page's subtitle, so the alt text gives it: a subtitle that
    changes (audit #23 found the image showing an older one) then fails here until the image
    is retaken and the alt text rewritten from it."""
    found = {page: _shot_alts(page.read_text(), MENU_SHOTS) for page in MENU_SHOT_COUNT}
    assert {page: len(alts) for page, alts in found.items()} == MENU_SHOT_COUNT, found
    assert [_not_in_order(alt, _menu_names()) for alts in found.values() for alt in alts] == [[]]
    assert set(MENU_SHOTS) <= _shown_images()


def test_room_shot_alt_gives_the_page_of_a_head_that_may_be_left_on() -> None:
    """Audit #23: the room page screenshot is of a head that is offered Leave the head on at
    target, with When this room reaches target first among the sections and opened."""
    alts = _shot_alts(Path("docs/CONFIGURATION.md").read_text(), (ROOM_SHOT,))
    assert len(alts) == 1, alts
    assert _not_in_order(alts[0], _room_shot_names()) == []
    assert "Head type" not in alts[0]


def _setup_shot_note() -> str:
    paragraphs = [p for p in Path("docs/SETUP.md").read_text().split("\n\n") if p.startswith("**About the screenshots.**")]
    assert len(paragraphs) == 1, paragraphs
    return " ".join(paragraphs[0].split())


def _room_shot_source_problems(note: str) -> list[str]:
    """Only an ESPHome head is offered Leave the head on at target, so the note must say the
    room page's head is a simulated one, as it says the other heads are invented."""
    sentences = [s for s in re.split(r"(?<=\.) ", note) if "ESPHome" in s]
    if not sentences:
        return ["the note does not mention the ESPHome head the room page shows"]
    return [f"not called simulated: {s}" for s in sentences if "simulated ESPHome head" not in s]


def test_setup_note_says_the_room_page_shows_a_simulated_esphome_head() -> None:
    assert _room_shot_source_problems(_setup_shot_note()) == []


def test_shot_alt_checks_report_an_older_page() -> None:
    """Negative: the alt texts of the Nov 11 screenshots, a section out of order, a second
    image under one name, and a note that leaves the ESPHome head out or unqualified."""
    old_menu = (
        "Configure's Settings menu listing six pages, each with a subtitle: Comfort, Fan and idle,"
        " Seasons, Away and setpoint limits, Standby hold, and Rooms."
    )
    assert _not_in_order(old_menu, _menu_names()) == list(MENU_STEP["menu_option_descriptions"].values())
    good_menu = ", ".join(_menu_names())
    assert _not_in_order(good_menu, _menu_names()) == []
    older = good_menu.replace("Limits while Eco idle is on, and", "Eco protection and")
    assert _not_in_order(older, _menu_names()) == ["Limits while Eco idle is on, and the heads' setpoint range"]

    old_room = (
        "Room page titled Studio: Head type Local with its description, empty Airflow sensor,"
        " Vertical vane, Horizontal vane, Safety priority sensor and Comfort priority pickers, Let"
        " its own remote run it while disabled off, While its own remote runs it, its vote counts"
        " set to Whenever it is set to heat or cool (default), and collapsed Uneven drift, Sensor"
        " freshness, Freeze floor and overheat ceiling, Dual setpoint, Cloud or generic head"
        " (beta), and Door/window pause sections, then Submit."
    )
    missing = _not_in_order(old_room, _room_shot_names())
    assert missing[:3] == ["Allow Dry mode", "When this room reaches target", "Leave the head on at target (beta)"]
    good_room = ", ".join(_room_shot_names())
    assert _not_in_order(good_room, _room_shot_names()) == []
    swapped = good_room.replace("When this room reaches target, Leave the head on at target (beta), ", "")
    swapped = swapped.replace("Head and wiring", "Head and wiring, When this room reaches target")
    assert _not_in_order(swapped, _room_shot_names()) == [
        "Leave the head on at target (beta)", "Head and wiring",
    ]

    one = f'<img src="x/images/{ROOM_SHOT}" width="4" alt="a">'
    assert _shot_alts(one + one.replace('"a"', '"b"'), (ROOM_SHOT,)) == ["a", "b"]
    assert _shot_alts(f'<source srcset="x/images/{ROOM_SHOT}"><img src="x/images/other.png" alt="c">', (ROOM_SHOT,)) == []

    assert _room_shot_source_problems("They show invented heads on a test instance.") == [
        "the note does not mention the ESPHome head the room page shows"
    ]
    real = "They show invented heads. The room page is of an ESPHome head."
    assert _room_shot_source_problems(real) == ["not called simulated: The room page is of an ESPHome head."]
    assert _room_shot_source_problems("The room page is of a simulated ESPHome head.") == []


# lovelace-mushroom v5.2.3: src/shared/input-number.ts:20 and src/utils/theme.ts:78.
MUSHROOM_DEFAULT_WAIT_MS = 2000
MUSHROOM_THEME_VARIABLE = "mush-input-number-debounce"


def _mushroom_wait_bullet(readme: str) -> str:
    section = readme.split("## Dashboard cards", 1)[1].split("\n## ", 1)[0]
    bullets = [b for b in section.split("\n- ") if "+ or -" in b]
    assert len(bullets) == 1, bullets
    return " ".join(bullets[0].split())


def test_mushroom_wait_matches_mushroom_source() -> None:
    bullet = _mushroom_wait_bullet(Path("docs/FEATURES.md").read_text())
    seconds = MUSHROOM_DEFAULT_WAIT_MS // 1000
    assert f"{seconds} seconds by default" in bullet
    assert f"`{MUSHROOM_THEME_VARIABLE}`" in bullet
    assert "each tap starts the wait again" in bullet
    assert "about" not in bullet
    assert "not MXZ's" in bullet


def _finish_wait_keys_missing(migration: str) -> list[str]:
    """Keys the mode record keeps for finish-first's wait (``resume.wait_keys`` is the oracle)
    that MIGRATION's finish-first section doesn't name in backticks."""
    from custom_components.mxz_coordinator.resume import wait_keys

    section = migration.split("## A running room finishes first", 1)[1].split("\n## ", 1)[0]
    return [key for key in wait_keys(0.0, "cool", ("room",)) if f"`{key}`" not in section]


def test_migration_names_every_key_the_finish_first_wait_stores() -> None:
    assert _finish_wait_keys_missing(Path("docs/MIGRATION.md").read_text()) == []


def test_finish_wait_key_check_reports_a_dropped_key() -> None:
    """Negative: a section without `finish_wait_for` is caught, and the oracle has all three."""
    migration = Path("docs/MIGRATION.md").read_text()
    assert _finish_wait_keys_missing(migration.replace("`finish_wait_for`", "the rooms")) == [
        "finish_wait_for"
    ]
    assert len(_finish_wait_keys_missing("## A running room finishes first\n")) == 3


def _changelog_section(changelog: str, version: str) -> str:
    match = re.search(
        rf"^## {re.escape(version)}\b.*?(?=^## )", changelog, re.MULTILINE | re.DOTALL
    )
    assert match, version
    return match.group(0)


def test_changelog_390_states_the_stance_310_replaced() -> None:
    changelog = Path("CHANGELOG.md").read_text()
    assert "3.9.0's stance" in _changelog_section(changelog, "3.10.0")
    notes = " ".join(_changelog_section(changelog, "3.9.0").split())
    assert (
        "[CONTRIBUTING.md](CONTRIBUTING.md) said MXZ wouldn't add a dual setpoint"
        in notes
    )
    assert "3.10.0 replaced that with a per-room opt-in" in notes


def test_changelog_section_finder_rejects_a_missing_version() -> None:
    """Negative: the section finder fails on a version the changelog doesn't have."""
    with pytest.raises(AssertionError):
        _changelog_section("## 1.0.0\n\n- x\n\n## 0.9.0\n", "3.9.0")


def _whats_new_problems(readme: str, changelog: str) -> list[str]:
    """What is wrong with the README's What's new: it has one section, for the newest release.

    The section is a released version (a beta waits, docs/RELEASING.md), and no
    released x.y.0 is newer. A patch release may keep its x.y.0's section.
    """
    sections = re.findall(r"^## What's new in (.+?)\s*$", readme, re.MULTILINE)
    released = re.findall(r"^## (\d+\.\d+\.\d+) \(", changelog, re.MULTILINE)
    if len(sections) != 1:
        return [f"{len(sections)} What's new sections, not one"]
    if sections[0] not in released:
        return [f"What's new in {sections[0]}: not a released version"]
    newer = released[: released.index(sections[0])]
    return [f"{version} is newer" for version in newer if version.endswith(".0")]


def test_readme_has_one_whats_new_for_the_newest_release() -> None:
    assert _whats_new_problems(Path("README.md").read_text(), Path("CHANGELOG.md").read_text()) == []


@pytest.mark.parametrize(
    ("sections", "problems"),
    [
        (["2.1.0"], []),
        (["2.0.0"], ["2.1.0 is newer"]),
        (["2.1.0", "2.0.0"], ["2 What's new sections, not one"]),
        ([], ["0 What's new sections, not one"]),
        (["2.2.0"], ["What's new in 2.2.0: not a released version"]),
        (["2.2.0b1"], ["What's new in 2.2.0b1: not a released version"]),
    ],
)
def test_whats_new_check_reports_a_wrong_section(sections: list[str], problems: list[str]) -> None:
    """Negative included: an old section, two sections, none, or an unreleased one."""
    changelog = "## Unreleased\n\n## 2.1.0 (x)\n\n## 2.0.1 (x)\n\n## 2.0.0 (x)\n"
    readme = "\n".join(f"## What's new in {section}\n" for section in sections)
    assert _whats_new_problems(readme, changelog) == problems


def test_a_patch_release_may_keep_its_minor_s_section() -> None:
    changelog = "## 2.1.1 (x)\n\n## 2.1.0 (x)\n"
    assert _whats_new_problems("## What's new in 2.1.0\n", changelog) == []


# Settings a beta added: the version that ships them. The label is the Comfort page's own.
BETA_SETTINGS = {"accept_head_changes": "3.22.0"}
COMFORT_DATA = json.loads(
    Path("custom_components/mxz_coordinator/strings.json").read_text()
)["options"]["step"]["comfort"]["data"]


def _markdown_blocks(text: str) -> list[str]:
    """Paragraphs, list items and table rows, each joined onto one line."""
    blocks: list[list[str]] = []
    for line in text.splitlines():
        if not line.strip():
            blocks.append([])
        elif line.startswith(("- ", "* ", "| ")) or not blocks:
            blocks.append([line])
        else:
            blocks[-1].append(line)
    return [" ".join(" ".join(block).split()) for block in blocks if block]


def _unlabelled_beta_settings(readme: str, changelog: str) -> list[str]:
    """README blocks that name a setting from an unreleased version without saying it's beta."""
    released = re.findall(r"^## (\d+\.\d+\.\d+) \(", changelog, re.MULTILINE)
    problems = []
    for key, version in BETA_SETTINGS.items():
        if version in released:
            continue
        label = COMFORT_DATA[key]
        problems += [
            block for block in _markdown_blocks(readme)
            if label in block and f"{version} beta" not in block and f"{version} is in beta" not in block
        ]
    return problems


def test_readme_labels_every_mention_of_a_beta_setting() -> None:
    """Accept changes made at the head is not in 3.21.0 (STORY 1.4): each mention says 3.22.0 beta."""
    readme = Path("README.md").read_text()
    assert COMFORT_DATA["accept_head_changes"] in readme
    assert _unlabelled_beta_settings(readme, Path("CHANGELOG.md").read_text()) == []


def test_beta_label_check_reports_an_unlabelled_row_and_relaxes_on_release() -> None:
    """Negative: a table row naming the setting bare is reported; a labelled one, a bullet
    whose label is on its first line, or the same row once 3.22.0 is released, is not."""
    label = COMFORT_DATA["accept_head_changes"]
    bare = f"| **Comfort** | Resting mode, {label}, and more. |\n"
    labelled = f"| **Comfort** | Resting mode, {label} (3.22.0 beta), and more. |\n"
    bullet = f"- **Or use the head's own remote** (3.22.0 beta). To stop it,\n  turn off **{label}**.\n"
    unreleased = "## Unreleased\n\n## 3.21.0 (x)\n"
    assert _unlabelled_beta_settings(bare + "\n" + labelled, unreleased) == [" ".join(bare.split())]
    assert _unlabelled_beta_settings(bullet + labelled, unreleased) == []
    assert _unlabelled_beta_settings(bare, "## 3.22.0 (x)\n\n" + unreleased) == []


SHOWN_IMAGE = re.compile(r"images/(mxz-[\w.-]+\.png)")


def _shown_images() -> set[str]:
    """Every mxz-* screenshot the README and docs show."""
    pages = [Path("README.md"), *sorted(Path("docs").glob("*.md"))]
    return {name for page in pages for name in SHOWN_IMAGE.findall(page.read_text())}


def _stated_theme(name: str) -> str:
    """Setup's "About the screenshots": -dark/-light copies as named; the rest light."""
    if name.endswith(("-dark.png", "-light.png")):
        return name.rsplit("-", 1)[1].removesuffix(".png")
    return "light"


def _wrong_themes(paths: list[Path]) -> list[str]:
    """Images whose pixels disagree with the theme their name states."""
    wrong = []
    for path in paths:
        with Image.open(path) as image:
            brightness = ImageStat.Stat(image.convert("L")).mean[0]
        if ("light" if brightness > 128 else "dark") != _stated_theme(path.name):
            wrong.append(path.name)
    return wrong


def test_setup_note_states_each_screenshot_s_theme() -> None:
    """The pixels are the oracle for SETUP.md's note on which screenshots are dark."""
    shown = _shown_images()
    assert {_stated_theme(name) for name in shown} == {"light", "dark"}
    assert _wrong_themes([Path("images") / name for name in sorted(shown)]) == []


def test_theme_check_reports_a_screenshot_in_the_wrong_theme(tmp_path: Path) -> None:
    """Negative: a dark shot without a -dark name and a light -dark copy are reported."""
    white, black = (255, 255, 255), (0, 0, 0)
    shots = {
        "mxz-setup-heads.png": black, "mxz-dashboard-dark.png": white,
        "mxz-reconfigure-heads.png": black, "mxz-configure-room.png": white,
        "mxz-dashboard-light.png": white, "mxz-configure-menu-dark.png": black,
    }
    for name, colour in shots.items():
        Image.new("RGB", (8, 8), colour).save(tmp_path / name)
    assert _wrong_themes([tmp_path / name for name in shots]) == [
        "mxz-setup-heads.png", "mxz-dashboard-dark.png", "mxz-reconfigure-heads.png",
    ]


VERSION_IN_NAME = re.compile(r"\d+\.\d+")


def _versioned_names(names: set[str]) -> list[str]:
    """Image file names that carry a version number."""
    return sorted(name for name in names if VERSION_IN_NAME.search(name))


def test_screenshot_names_carry_no_version() -> None:
    """Every image in images/ and every screenshot the docs show."""
    names = {path.name for path in Path("images").iterdir()} | _shown_images()
    assert _versioned_names(names) == []


def test_version_check_reports_a_versioned_name() -> None:
    """Negative: the 3.12-era names are reported; version-free ones are not."""
    names = {"mxz-3.12-setup-heads.png", "mxz-setup-heads.png", "mxz-v3.22.0-plan.png", "demo-stock-vs-mxz-light.gif"}
    assert _versioned_names(names) == ["mxz-3.12-setup-heads.png", "mxz-v3.22.0-plan.png"]


def _diagnostics_section(page: str) -> str:
    """The page's Download diagnostics section, whatever its heading level."""
    section = re.split(r"^##+ Download diagnostics for a bug report$", page, maxsplit=1, flags=re.MULTILINE)[1]
    return " ".join(re.split(r"^##+ ", section, maxsplit=1, flags=re.MULTILINE)[0].split())


def test_troubleshooting_says_how_to_download_diagnostics_and_what_is_removed() -> None:
    """The lists of what the file drops and keeps moved from the README to TROUBLESHOOTING.md
    with the README's word budget (audit #38); they are checked where they are now."""
    section = _diagnostics_section(Path("docs/TROUBLESHOOTING.md").read_text())
    assert "Settings → Devices & services → MXZ Coordinator" in section
    assert "**Download diagnostics**" in section
    removed, kept = section.split("**Kept:**")
    for name in (
        "tokens", "passwords", "user names", "e-mail addresses", "MAC addresses",
        "serial numbers", "IP addresses", "latitude and longitude",
        "cloud account identifiers",
    ):
        assert name in removed, name
    # It must not promise more than the redaction does.
    assert "room names" in kept
    assert "entity IDs" in kept


def _readme_diagnostics_problems(section: str) -> list[str]:
    """The issue forms send a reporter to the README's section ("what is removed"), so it says
    where the download is, that room names and entity IDs stay in the file, and links the lists."""
    wanted = (
        "Settings → Devices & services → MXZ Coordinator",
        "**Download diagnostics**",
        "room names and entity IDs are kept",
        "](docs/TROUBLESHOOTING.md#download-diagnostics-for-a-bug-report)",
    )
    return [text for text in wanted if text not in section]


def test_readme_says_how_to_download_diagnostics_and_links_what_is_removed() -> None:
    assert _readme_diagnostics_problems(_diagnostics_section(Path("README.md").read_text())) == []


def test_readme_diagnostics_check_reports_a_dropped_link_or_warning() -> None:
    """Negative: a link that opens the page and not the lists, and a section that says room
    names and entity IDs are removed."""
    section = _diagnostics_section(Path("README.md").read_text())
    link = "](docs/TROUBLESHOOTING.md#download-diagnostics-for-a-bug-report)"
    assert _readme_diagnostics_problems(section.replace(link, "](docs/TROUBLESHOOTING.md)")) == [link]
    assert _readme_diagnostics_problems(section.replace("are kept", "are removed")) == [
        "room names and entity IDs are kept",
    ]


def test_diagnostics_section_finder_stops_at_the_next_heading() -> None:
    """Negative: another section's words don't count as this section's, at either heading
    level, and a link to the section is not its heading."""
    readme = "### Download diagnostics for a bug report\n\nmine\n\n## Next\n\ntheirs\n"
    assert _diagnostics_section(readme) == "mine"
    page = (
        "- [Download diagnostics for a bug report](#download-diagnostics-for-a-bug-report)\n\n"
        "## Download diagnostics for a bug report\n\nmine\n\n## FAQ\n\ntheirs\n"
    )
    assert _diagnostics_section(page) == "mine"


def test_bug_report_asks_for_the_diagnostics_file() -> None:
    template = Path(".github/ISSUE_TEMPLATE/bug_report.yml").read_text()
    field = template.split("id: diagnostics_file", 1)[1].split("- type:", 1)[0]
    assert "label: Diagnostics file" in field
    assert "Download diagnostics" in field
    assert "Settings → Devices & services → MXZ Coordinator" in field
    assert "#download-diagnostics-for-a-bug-report" in field


def test_changelog_notes_this_in_the_release_that_shipped_it() -> None:
    section = _changelog_section(Path("CHANGELOG.md").read_text(), "3.21.0")
    assert "Download diagnostics" in section
    assert "repair" in section


ISSUE_FORMS = sorted(
    path for path in Path(".github/ISSUE_TEMPLATE").glob("*.yml") if path.name != "config.yml"
)
GENERIC_REPORT = Path(".github/ISSUE_TEMPLATE/generic-head-report.yml")
GENERIC_REPORT_REQUIRED = {
    "brand", "model", "integration", "ha_version", "mxz_version", "worked", "did_not_work",
}


def _form_problems(form: dict) -> list[str]:
    """What GitHub's issue form schema would refuse in one form."""
    problems = [key for key in ("name", "description", "body") if not form.get(key)]
    fields = [item for item in form.get("body") or [] if item.get("type") != "markdown"]
    ids = [item.get("id") for item in fields]
    if not fields:
        problems.append("no input field")
    if len(ids) != len(set(ids)):
        problems.append("duplicate id")
    problems += [
        f"no label: {item.get('id')}" for item in fields
        if not item.get("attributes", {}).get("label")
    ]
    return problems


def _generic_report_gaps(form: dict) -> list[str]:
    """The fields a generic head report must require and doesn't."""
    required = {
        item.get("id") for item in form["body"]
        if item.get("validations", {}).get("required") is True
    }
    return sorted(GENERIC_REPORT_REQUIRED - required)


def test_there_are_issue_forms_to_check() -> None:
    assert {path.name for path in ISSUE_FORMS} >= {
        "bug_report.yml", "cloud_beta_report.yml", GENERIC_REPORT.name,
    }


@pytest.mark.parametrize("path", ISSUE_FORMS, ids=lambda path: path.name)
def test_issue_form_has_what_github_requires(path: Path) -> None:
    assert _form_problems(yaml.safe_load(path.read_text())) == []


def test_form_check_reports_a_broken_form() -> None:
    """Negative: the check above can fail."""
    field = {"type": "input", "id": "a", "attributes": {"label": "A"}}
    good = {"name": "n", "description": "d", "body": [field]}
    assert _form_problems(good) == []
    assert _form_problems({**good, "description": ""}) == ["description"]
    assert _form_problems({**good, "body": [field, field]}) == ["duplicate id"]
    assert _form_problems({**good, "body": [{"type": "input", "id": "a"}]}) == ["no label: a"]
    assert "no input field" in _form_problems({**good, "body": [{"type": "markdown"}]})


def test_generic_head_report_asks_for_what_a_report_needs() -> None:
    form = yaml.safe_load(GENERIC_REPORT.read_text())
    assert _generic_report_gaps(form) == []
    field = next(item for item in form["body"] if item.get("id") == "diagnostics_file")
    description = field["attributes"]["description"]
    assert "Download diagnostics" in description
    assert "Review it before you post it" in description
    assert "#download-diagnostics-for-a-bug-report" in description


def test_generic_report_check_reports_a_dropped_field() -> None:
    """Negative: a field gone, or no longer required, is reported."""
    form = yaml.safe_load(GENERIC_REPORT.read_text())
    dropped = {"body": [item for item in form["body"] if item.get("id") != "brand"]}
    assert _generic_report_gaps(dropped) == ["brand"]
    optional = yaml.safe_load(GENERIC_REPORT.read_text())
    for item in optional["body"]:
        if item.get("id") == "model":
            item["validations"]["required"] = False
    assert _generic_report_gaps(optional) == ["model"]


def _tested_by_users(features: str) -> str:
    return features.split("### Tested by users", 1)[1].split("\n## ", 1)[0]


def _reports_without_a_public_link(section: str) -> list[str]:
    """List rows that don't link to a public issue or discussion of this repository."""
    public = r"https://github\.com/dkpnw/ha-mxz-coordinator/(issues|discussions)/\d+"
    return [
        line for line in section.splitlines()
        if line.startswith(("- ", "* ", "| ")) and not re.search(public, line)
    ]


def test_tested_by_users_is_honest_and_generic_heads_stay_beta() -> None:
    features = Path("docs/FEATURES.md").read_text()
    section = _tested_by_users(features)
    listed = [line for line in section.splitlines() if line.startswith(("- ", "* ", "| "))]
    # Empty says so; one verified report would replace the line.
    assert ("None verified yet." in section) == (not listed)
    assert _reports_without_a_public_link(section) == []
    assert f"template={GENERIC_REPORT.name}" in section
    assert "## Generic heads (beta)" in features
    readme = Path("README.md").read_text()
    assert "\n### Generic heads (beta)\n" in readme
    assert f"template={GENERIC_REPORT.name}" in readme
    assert "docs/FEATURES.md#tested-by-users" in readme


def test_tested_by_users_check_reports_an_unverifiable_row() -> None:
    """Negative: a row with no public link, or a link elsewhere, is reported."""
    good = "- Acme X1 ([#7](https://github.com/dkpnw/ha-mxz-coordinator/issues/7))"
    assert _reports_without_a_public_link(f"Intro.\n\n{good}\n") == []
    for row in ("- Acme X1, works great", "- Acme X1 ([post](https://example.com/issues/7))"):
        assert _reports_without_a_public_link(f"{good}\n{row}\n") == [row]


def _release_step(releasing: str, number: int) -> str:
    """The text of one numbered step in RELEASING.md's release order."""
    match = re.search(
        rf"^{number}\. (.*?)(?=^\d+\. |^## )", releasing, flags=re.MULTILINE | re.DOTALL
    )
    assert match, f"no step {number}"
    return match.group(1)


# A particular home, named or owned: "the house's heads", "the house this was built on", "the
# maintainer's system", "the system MXZ was developed on". The house as the reader's own system
# ("while the house heats") is fine.
PARTICULAR_HOME = re.compile(
    r"\b(?:the house's|the house this|house hardware|house check|my (?:house|home)|our (?:house|home|units?|heads?|system)|maintainer's (?:[\w-]+ )?system"
    r"|(?:system|install|setup|heads?|units?) (?:MXZ|this|it) was (?:developed|built) on)",
    re.IGNORECASE,
)


def particular_homes(texts: dict[str, str]) -> list[str]:
    """Each phrase in the public docs that points at one particular home, wherever a line wraps."""
    return [f"{name}: {match.group(0)}" for name, text in texts.items()
            for match in PARTICULAR_HOME.finditer(" ".join(text.split()))]


def _public_docs() -> dict[str, str]:
    """The README, every page under docs (the simulator's and the formal checks' with them) and the
    instance's feature map, by path."""
    public = [Path("README.md"), *sorted(Path("docs").rglob("*.md")), Path("verification/instance/FEATURE-MAP.md")]
    return {str(path): path.read_text() for path in public}


def test_the_public_docs_point_at_no_particular_home() -> None:
    assert particular_homes(_public_docs()) == []


def test_the_home_check_reports_each_phrase_and_leaves_the_reader_s_house_alone() -> None:
    """Negative: the phrases RELEASING, FEATURES, README, HOW-IT-WORKS and ENTITY-MAP had, and
    the ones that mean the reader's own system: the house, and "my head" in a reader's question."""
    texts = {"a.md": "a house hardware check on the house's\nMitsubishi heads",
             "b.md": "the house this was built on; On the\nmaintainer's two-head system; on the maintainer's system",
             "c.md": "while the house heats, in the mode the house is in; My head looks off",
             "d.md": "is unknown, and a house\ncheck is needed before a stable release. A House check is needed",
             "e.md": "made it throw **HTTP 500** on our\nunits; Our head showed it; on our system",
             "f.md": "On the system MXZ was developed on, it read warmer; On the system MXZ was\ndeveloped on,"
                     " compressor pauses; On the heads MXZ was developed on, idle air; the unit this was built on",
             "g.md": "On a real install, it read warmer; changes made at the head; built first on a fork;"
                     " On the system MXZ coordinates, the heads"}
    assert particular_homes(texts) == [
        "a.md: house hardware", "a.md: the house's",
        "b.md: the house this", "b.md: maintainer's two-head system", "b.md: maintainer's system",
        "d.md: house check", "d.md: House check",
        "e.md: our units", "e.md: Our head", "e.md: our system",
        "f.md: system MXZ was developed on", "f.md: system MXZ was developed on",
        "f.md: heads MXZ was developed on", "f.md: unit this was built on",
    ]


# The README's clip is called that wherever a page names it, as its alt text does. "Simulation"
# alone does not say where the clip came from: a test install with simulated heads and rooms.
README_MEDIA_NAME = re.compile(r"\bREADME's (?:simulation|animation|GIF|video|demo)\b", re.IGNORECASE)


def readme_media_names(texts: dict[str, str]) -> list[str]:
    """Each name for the README's clip other than "clip", wherever a line wraps."""
    return [f"{name}: {match.group(0)}" for name, text in texts.items()
            for match in README_MEDIA_NAME.finditer(" ".join(text.split()))]


def test_the_public_docs_call_the_readme_s_clip_a_clip() -> None:
    assert readme_media_names(_public_docs()) == []


def test_the_clip_name_check_reports_each_other_name() -> None:
    """Negative: the sentence HOW-IT-WORKS had, the other names, and the README's other things."""
    texts = {"a.md": "The README's\nsimulation applies only that rule",
             "b.md": "the README's animation, the README's GIF, the README's video, the README's demo",
             "c.md": "The README's clip, the README's short list, the README's exceptions, demo the README's"}
    assert readme_media_names(texts) == [
        "a.md: README's simulation",
        "b.md: README's animation", "b.md: README's GIF", "b.md: README's video", "b.md: README's demo",
    ]


# The Allow Dry cases the 3.15.0 notes list as not tested on hardware. No later release's
# notes report either one tested (3.16.0's hardware test covers other cases).
DRY_UNTESTED = ("Dry as a cool vote", "parking a Dry head")


def _missing_dry_cases(text: str) -> list[str]:
    """Each untested Allow Dry case the text does not name, wherever a line wraps."""
    flat = " ".join(text.split())
    return [case for case in DRY_UNTESTED if case not in flat]


def _release_notes(changelog: str, version: str) -> str:
    return re.split(rf"\n## {re.escape(version)}\b", changelog, maxsplit=1)[1].split("\n## ", 1)[0]


def test_the_allow_dry_note_names_every_case_left_untested_on_hardware() -> None:
    changelog = Path("CHANGELOG.md").read_text()
    record = " ".join(_release_notes(changelog, "3.15.0").split())
    assert _missing_dry_cases(record.split("**Not tested** on hardware:", 1)[1].split(";", 1)[0]) == []
    section = Path("docs/FEATURES.md").read_text().split("\n## Allow Dry mode\n", 1)[1].split("\n## ", 1)[0]
    note = section.split("Not tested on hardware", 1)[1].split("\n\n", 1)[0]
    assert _missing_dry_cases(note) == []
    lines = [line for line in _release_notes(changelog, "Unreleased").splitlines() if "Allow Dry note" in line]
    assert len(lines) == 1
    assert _missing_dry_cases(lines[0]) == []


def test_the_dry_case_check_reports_a_note_that_names_one_case() -> None:
    """Negative: the note as this branch first had it names only the parking case; a case
    split across a line wrap still counts."""
    parking_only = ("Not tested on hardware yet: parking a Dry head when another room on the same outdoor unit\n"
                    "wins heat is covered by tests with invented heads only.")
    assert _missing_dry_cases(parking_only) == ["Dry as a cool vote"]
    assert _missing_dry_cases("Dry as a\ncool vote, and parking a Dry\nhead") == []
    assert _missing_dry_cases("") == list(DRY_UNTESTED)


# The rule RELEASING.md had before the owner's standing consent: a fresh OK from the owner for
# each release, as a second gate after the hardware check. A release that passes the hardware
# check is now tagged and published without one.
PER_RELEASE_APPROVAL = re.compile(r"one-tap|owner's OK|\b(?:two|both) gates\b", re.IGNORECASE)


def per_release_approvals(texts: dict[str, str]) -> list[str]:
    """Each phrase in the public docs that asks for an approval per release, wherever a line wraps."""
    return [f"{name}: {match.group(0)}" for name, text in texts.items()
            for match in PER_RELEASE_APPROVAL.finditer(" ".join(text.split()))]


def test_release_cadence_policy_is_stated_and_its_steps_line_up() -> None:
    releasing = Path("docs/RELEASING.md").read_text()
    cadence = " ".join(releasing.split("## Release cadence", 1)[1].split("\n## ", 1)[0].split())
    assert "Batch releases" in cadence
    assert "not one release per merge" in cadence
    assert "GitHub pre-releases" in cadence
    assert "--prerelease` (step 8)" in cadence
    # One gate: the hardware check, on the release commit, for a beta too. Passing it is what
    # releases; failing it stops the release.
    assert "beta or not" in cadence
    assert "a hardware check on Mitsubishi heads on the release commit (step 6)" in cadence
    assert "When it passes, the release is tagged and published" in cadence
    assert "standing consent" in cadence
    assert "When it fails, the release stops" in cadence
    assert "Passing CI doesn't replace the check" in cadence
    check = " ".join(_release_step(releasing, 6).split())
    assert check.startswith("**Hardware check.** Run the release commit on Mitsubishi heads")
    assert "If the check fails, stop" in check
    # One record of the check: the commit it ran on, what was excepted, and the heads put back.
    assert "the tested commit" in check
    assert "any approved exception" in check
    assert "the result of restoring the heads" in check
    assert "**Tag.**" in _release_step(releasing, 7)
    publish = _release_step(releasing, 8)
    assert "**Publish.**" in publish
    assert "--prerelease" in publish
    beta = releasing.split("\n## Cutting a beta\n", 1)[1].split("\n| ", 1)[0]
    assert "including the hardware check" in " ".join(beta.split())


def test_no_public_doc_asks_for_an_approval_per_release() -> None:
    assert per_release_approvals(_public_docs()) == []


def test_the_per_release_approval_check_reports_the_old_wording() -> None:
    """Negative: the three places RELEASING had the rule, and what the pages say of other things."""
    texts = {"a.md": "**Every release has two gates, beta or not:** a hardware check, then\nthe owner's one-tap OK (step 6).",
             "b.md": "6. **Hardware check and owner's OK.** Then get the owner's one-tap\nOK for this release.",
             "c.md": "A beta follows the steps above, including both gates, with these differences:",
             "d.md": "the owner has given standing consent; the owner's decision, Nov 17, 2026;"
                     " Your gates bound all of it; any gate closing; needs the owner's approval for a"}
    assert per_release_approvals(texts) == [
        "a.md: two gates", "a.md: one-tap",
        "b.md: owner's OK", "b.md: one-tap",
        "c.md: both gates",
    ]


def test_release_step_finder_rejects_a_missing_step() -> None:
    """Negative: a step that isn't there fails, and steps don't run together."""
    with pytest.raises(AssertionError):
        _release_step("1. One\n", 2)
    assert _release_step("1. One\n2. Two\n\n## Next\n", 1) == "One\n"


# Home Assistant 2026.11 replaced HACS with the built-in Marketplace (release notes,
# Nov 4, 2026). The Quick start defaults to the Marketplace and links to the HACS steps,
# which SETUP.md keeps for older versions.
HACS_SECTION_HEADING = "### Before Home Assistant 2026.11 (HACS)"
HACS_SECTION_LINK = "docs/SETUP.md#before-home-assistant-202611-hacs"
MY_LINK = "https://my.home-assistant.io/redirect/{}/?owner=dkpnw&repository=ha-mxz-coordinator&category=integration"
MARKETPLACE_LINK = MY_LINK.format("marketplace_repository")
HACS_LINK = MY_LINK.format("hacs_repository")


def _quick_start(readme: str) -> str:
    return readme.split("\n## Quick start\n", 1)[1].split("\n## ", 1)[0]


def _hacs_section(setup: str) -> str:
    return re.split(r"^#{1,3} ", setup.split(f"\n{HACS_SECTION_HEADING}\n", 1)[1], maxsplit=1, flags=re.MULTILINE)[0]


def _numbered_steps(section: str) -> list[str]:
    steps = re.findall(r"^\d+\. (.*?)(?=^\d+\. |^\S|\Z)", section, flags=re.MULTILINE | re.DOTALL)
    return [" ".join(step.split()) for step in steps]


def _quick_start_problems(quick_start: str) -> list[str]:
    """What is wrong with the Quick start: it opens with the Marketplace line and the HACS link,
    installs from the Marketplace, and keeps MXZ's own setup steps."""
    opening = " ".join(quick_start.strip().split("\n\n", 1)[0].split())
    steps = _numbered_steps(quick_start)
    problems = []
    if "HACS became the Marketplace in Home Assistant 2026.11" not in opening:
        problems.append("no Marketplace line first")
    if f"]({HACS_SECTION_LINK})" not in opening:
        problems.append("no link to the HACS steps")
    if not steps or "**Settings → Marketplace**" not in steps[0]:
        problems.append("step 1 is not the Marketplace")
    problems += [f"step {n} names HACS" for n, step in enumerate(steps, 1) if "HACS" in step]
    problems += [
        f"no {name} step" for name in ("**Heads.**", "**Rooms and sensors.**", "**Save and finish**", "**Coordinator enable**")
        if not any(name in step for step in steps)
    ]
    return problems


def _hacs_section_problems(section: str) -> list[str]:
    """The HACS steps a Home Assistant older than 2026.11 still needs, missing from the section."""
    steps = " ".join(_numbered_steps(section))
    wanted = (
        "Open **HACS**, search for **MXZ Coordinator**, and select **Download**",
        f"]({HACS_LINK})",
        "Restart Home Assistant to load the integration",
        "**Settings → Devices & services → Add integration → MXZ Coordinator**",
        "Complete the setup below",
    )
    return [text for text in wanted if text not in steps]


def test_quick_start_installs_from_the_marketplace_and_links_the_hacs_steps() -> None:
    assert _quick_start_problems(_quick_start(Path("README.md").read_text())) == []


def test_setup_keeps_the_hacs_steps_for_older_home_assistant() -> None:
    setup = Path("docs/SETUP.md").read_text()
    assert _hacs_section_problems(_hacs_section(setup)) == []
    assert setup.index("\n## Install\n") < setup.index(HACS_SECTION_HEADING)


def test_quick_start_check_reports_a_hacs_default_or_a_dropped_link() -> None:
    """Negative: the base Quick start (HACS first), a dropped link and a dropped step are reported."""
    hacs_default = (
        "\nYou need Home Assistant.\n\n1. In HACS, search for **MXZ Coordinator** and select **Download**.\n"
        "2. **Heads.** a\n3. **Rooms and sensors.** b\n4. **Save and finish**\n5. **Coordinator enable**\n"
    )
    assert _quick_start_problems(hacs_default) == [
        "no Marketplace line first", "no link to the HACS steps", "step 1 is not the Marketplace", "step 1 names HACS",
    ]
    good = _quick_start(Path("README.md").read_text())
    assert _quick_start_problems(good.replace(HACS_SECTION_LINK, "docs/SETUP.md#install")) == ["no link to the HACS steps"]
    assert _quick_start_problems(good.replace("**Heads.**", "Heads.")) == ["no **Heads.** step"]


def test_hacs_section_check_reports_a_dropped_step() -> None:
    """Negative: losing Download, the restart or the hacs_repository link is reported, and the
    section stops at the next heading."""
    section = _hacs_section(Path("docs/SETUP.md").read_text())
    assert _hacs_section_problems(section.replace("**Download**", "**Install**")) == [
        "Open **HACS**, search for **MXZ Coordinator**, and select **Download**",
    ]
    assert _hacs_section_problems(section.replace(HACS_LINK, MARKETPLACE_LINK)) == [f"]({HACS_LINK})"]
    assert _hacs_section_problems(section.replace("2. Restart", "2. Reload")) == [
        "Restart Home Assistant to load the integration",
    ]
    setup = f"## Install\n\n{HACS_SECTION_HEADING}\n\n1. Open **HACS**\n\n## Set up\n\n1. Restart Home Assistant to load the integration\n"
    assert "Restart Home Assistant to load the integration" in _hacs_section_problems(_hacs_section(setup))


def _main_badge(readme: str) -> str:
    """The first My Home Assistant link in the README: the one-click badge."""
    return re.search(r'<a href="(https://my\.home-assistant\.io/redirect/[^"]+)"', readme)[1]


def test_main_badge_opens_the_marketplace() -> None:
    readme = Path("README.md").read_text()
    assert _main_badge(readme) == MARKETPLACE_LINK
    assert '<img src="https://my.home-assistant.io/badges/marketplace_repository.svg"' in readme


def test_main_badge_check_reports_the_hacs_badge() -> None:
    """Negative: the base README's HACS badge is not the Marketplace one."""
    assert _main_badge(f'<p><a href="{HACS_LINK}"><img></a> <a href="{MARKETPLACE_LINK}"></a></p>') == HACS_LINK


DEMO_PICTURE = re.compile(
    r'<picture>\s*<source media="\(prefers-color-scheme: dark\)" srcset="[^"]*/images/(demo-[\w.-]+)">\s*'
    r'<img src="[^"]*/images/(demo-[\w.-]+)"[^>]*?alt="([^"]*)">\s*</picture>'
)
DEMO_NAME = re.compile(r"images/(demo-[\w-]+\.(?:gif|png))")
# What every demo is, in the words of the band compose.py draws on it.
DEMO_SOURCE = "test install with simulated heads and rooms"


def _demo_pictures(text: str) -> list[tuple[str, str, str]]:
    """(dark copy, light copy, alt text) of each filmed demo a page shows, in page order."""
    return DEMO_PICTURE.findall(text)


def _demo_problems(text: str, images: Path) -> list[str]:
    """A demo shown outside a light/dark <picture>, a missing or mis-themed copy, or alt text
    that does not say it comes from a test install with simulated heads and rooms."""
    problems = []
    pictures = _demo_pictures(text)
    pictured = {name for dark, light, _ in pictures for name in (dark, light)}
    problems += [f"{name} is not in a light/dark picture" for name in DEMO_NAME.findall(text) if name not in pictured]
    for dark, light, alt in pictures:
        if dark.replace("-dark.", "-light.") != light or "-dark." not in dark:
            problems.append(f"{dark} and {light} are not one image's dark and light copies")
        if DEMO_SOURCE not in alt.lower():
            problems.append(f"{light}: the alt text does not say {DEMO_SOURCE}")
        for name, theme in ((dark, "dark"), (light, "light")):
            if not (images / name).exists():
                problems.append(f"{name} does not exist")
                continue
            with Image.open(images / name) as image:
                shown = "light" if ImageStat.Stat(image.convert("L")).mean[0] > 128 else "dark"
            if shown != theme:
                problems.append(f"{name} is {shown}")
    return problems


def _demo_pages() -> str:
    return "\n".join(page.read_text() for page in [Path("README.md"), *sorted(Path("docs").glob("*.md"))])


def _mode_wait_alt_problems(alt: str) -> list[str]:
    """The mode-wait card shows `mode_change_hold_remaining`, the time left as of the
    thermostat's last state update (FEATURES), so on screen it holds a value for minutes
    and then jumps. The turn to cool comes before the card shows zero, with the count
    already back at 10 minutes (FEATURE-MAP 6.4). The alt text must say the time left
    updates in steps and must not describe a count reaching zero."""
    problems = []
    if "in steps" not in alt:
        problems.append("the alt text does not say the time left updates in steps")
    if re.search(r"\breach(?:es)? (?:zero|0:00)", alt):
        problems.append("the alt text describes a count that reaches zero")
    return problems


def test_the_mode_wait_alt_text_describes_the_count_the_card_shows() -> None:
    assert "'mode_change_hold_remaining'" in cards.mode_wait({"primary_thermostat": "climate.studio"})
    alts = [alt for _, light, alt in _demo_pictures(_demo_pages()) if light == "demo-mode-wait-light.gif"]
    assert len(alts) == 1
    assert _mode_wait_alt_problems(alts[0]) == []


def test_the_mode_wait_alt_check_reports_a_count_to_zero() -> None:
    """Negative: the alt text this branch first had, and one that says 0:00."""
    assert _mode_wait_alt_problems(
        "The card counts down the time until MXZ can switch modes. When the count reaches zero, "
        "the shared mode changes to cool.") == [
        "the alt text does not say the time left updates in steps",
        "the alt text describes a count that reaches zero",
    ]
    assert _mode_wait_alt_problems("The time left updates in steps until it reaches 0:00.") == [
        "the alt text describes a count that reaches zero",
    ]


# The mode-wait card's heading and the count on the line under it, above its table: the top of
# the one row compose.py pastes under the band. The count is the only part of it that changes
# before the turn.
MODE_WAIT_HEADING = (BAND, BAND + 170)
MODE_WAIT_RUN = "Run on postb2media1204"


def _heading_steps(frames: list[Image.Image], every: float = EVERY) -> list[int]:
    """Seconds into the run of each frame whose card heading differs from the frame before."""
    top, bottom = MODE_WAIT_HEADING
    headings = [frame.convert("RGB").crop((0, top, frame.width, bottom)) for frame in frames]
    return [int(index * every) for index in range(1, len(headings))
            if ImageChops.difference(headings[index], headings[index - 1]).getbbox()]


def _gif_frames(gif: Path) -> list[Image.Image]:
    with Image.open(gif) as image:
        frames = []
        for index in range(image.n_frames):
            image.seek(index)
            frames.append(image.convert("RGB"))
    return frames


def _seconds(moment: str) -> int:
    minutes, seconds = moment.split(":")
    return int(minutes) * 60 + int(seconds)


def _mode_wait_step_problems(text: str, steps: list[int], end: int, every: float = EVERY) -> list[str]:
    """Each "from A to B" the text gives for the count is a whole stretch between two steps
    the clip shows, and each "(A against B)" names a step this clip shows at A where the
    other clip showed it at B."""
    problems = []
    spans = re.findall(r"from (\d+:\d\d) to (\d+:\d\d)", text)
    if not spans:
        problems.append("gives no stretch the count holds")
    for start, stop in spans:
        if _seconds(start) > 0 and _seconds(start) not in steps:
            problems.append(f"the count does not change at {start}")
        if _seconds(stop) < end and _seconds(stop) + every not in steps:
            problems.append(f"the count does not change after {stop}")
        problems += [f"the count changes at {step // 60}:{step % 60:02d}, inside {start} to {stop}"
                     for step in steps if _seconds(start) < step <= _seconds(stop)]
    for here, there in re.findall(r"(\d+:\d\d) against (\d+:\d\d)", text):
        if _seconds(here) not in steps:
            problems.append(f"the count does not change at {here}")
        if _seconds(there) in steps:
            problems.append(f"the count changes at {there} in this clip too")
    return problems


def test_the_mode_wait_entry_gives_the_steps_the_clip_shows() -> None:
    """FEATURE-MAP 6.4 says when the committed clip's count changes and how its steps line up
    with main's; the pixels of both theme copies are the oracle for this clip's steps."""
    light, dark = (_gif_frames(Path(f"images/demo-mode-wait-{theme}.gif")) for theme in ("light", "dark"))
    steps = _heading_steps(light)
    assert steps == _heading_steps(dark)
    assert steps[:6] == [30, 70, 195, 320, 360, 370]
    entry = _feature_map_entry(Path("verification/instance/FEATURE-MAP.md").read_text(), "6.4")
    run = entry[entry.index(MODE_WAIT_RUN):]
    assert _mode_wait_step_problems(run, steps, end=int((len(light) - 1) * EVERY)) == []


def test_the_mode_wait_step_check_reports_steps_the_clip_does_not_show() -> None:
    """Negative: the sentence this branch had, a stretch that runs over a step, and a text
    with no stretch are caught; the band alone changing is not a step."""
    steps = [10, 30, 70, 195, 325, 360]
    old = ("it reads 4:48 from 1:15 to 3:00 into the run, as the committed GIF reads 4:47. Below "
           "the band the two differ only in those values, in one step that the committed GIF shows "
           "a frame later (3:30 against 3:15).")
    assert _mode_wait_step_problems(old, steps, end=600) == [
        "the count does not change at 1:15",
        "the count does not change after 3:00",
        "the count does not change at 3:30",
        "the count changes at 3:15 in this clip too",
    ]
    assert _mode_wait_step_problems("It reads 4:48 from 1:10 to 3:20.", steps, end=600) == [
        "the count does not change after 3:20",
        "the count changes at 3:15, inside 1:10 to 3:20",
    ]
    assert _mode_wait_step_problems("It steps.", steps, end=600) == ["gives no stretch the count holds"]
    good = "It reads 4:48 from 1:10 to 3:10 and 2:43 from 3:15 to 5:20 (1:10 against 1:15)."
    assert _mode_wait_step_problems(good, steps, end=600) == []
    top, bottom = MODE_WAIT_HEADING
    still = Image.new("RGB", (40, bottom + 20), "white")
    band_only, heading = still.copy(), still.copy()
    band_only.putpixel((5, top - 1), (0, 0, 0))
    heading.putpixel((5, top + 1), (0, 0, 0))
    assert _heading_steps([still, band_only, band_only, heading]) == [15]


HEIGHT = re.compile(r"the (clip|card) (is|was) (\d+) px high")


def _height_problems(entry: str, clip_height: int, cards: int) -> list[str]:
    """Each "the clip/card is N px high" in a FEATURE-MAP entry is the committed clip's height
    or, on a clip of one card, that card's: the clip less compose.py's band and one margin.
    Every height an entry compares ("was", "against") measures the same thing as that one."""
    found = HEIGHT.findall(entry)
    problems = []
    if len({noun for noun, _, _ in found}) > 1:
        problems.append("gives a card's height beside a clip's")
    for noun, tense, said in found:
        if tense == "was":
            continue
        if noun == "clip":
            truth = clip_height
        elif cards == 1:
            truth = clip_height - BAND - MARGIN
        else:
            problems.append(f"says the card is {said} px high on a clip of {cards} cards")
            continue
        if int(said) != truth:
            problems.append(f"says the {noun} is {said} px high; it is {truth}")
    return problems


@pytest.mark.parametrize("number", ["6.3", "6.4", "6.5"])
def test_the_feature_map_gives_each_clip_s_height(number: str) -> None:
    """FEATURE-MAP 6.3 to 6.5 give how high each re-filmed clip came out; the committed GIF
    is the oracle, and a card's height is what is left once compose.py's band and margin go."""
    entry = _feature_map_entry(Path("verification/instance/FEATURE-MAP.md").read_text(), number)
    scene = SCENES[re.search(r"\(`([a-z-]+)`\)", entry)[1]]
    with Image.open(f"images/demo-{scene.name}-light.gif") as image:
        height = image.height
    assert HEIGHT.search(entry)
    assert _height_problems(entry, height, len(scene.rows)) == []


def test_the_height_check_reports_a_clip_s_height_given_as_the_card_s() -> None:
    """Negative: the clip's height given as the card's, a card's and a clip's height side by
    side, and a card height on a clip of two cards are caught; the right figures pass."""
    card = 530 - BAND - MARGIN
    old = "the card was 636 px high. Here the card is 530 px high against 494."
    assert _height_problems(old, 530, 1) == [f"says the card is 530 px high; it is {card}"]
    assert _height_problems(f"the card is {card} px high", 530, 1) == []
    assert _height_problems("the clip is 530 px high against 494", 530, 1) == []
    assert _height_problems("the card was 636 px high. Now the clip is 530 px high.", 530, 1) == [
        "gives a card's height beside a clip's",
    ]
    assert _height_problems("the card is 932 px high", 1004, 2) == [
        "says the card is 932 px high on a clip of 2 cards",
    ]
    assert _height_problems("the clip is 1004 px high against 932", 1004, 2) == []
    assert _height_problems("the clip is 1000 px high", 1004, 2) == [
        "says the clip is 1000 px high; it is 1004",
    ]


def test_every_demo_shown_is_a_simulation_in_both_themes() -> None:
    assert _demo_pictures(_demo_pages())
    assert _demo_problems(_demo_pages(), Path("images")) == []


def test_demo_check_reports_each_kind_of_problem(tmp_path: Path) -> None:
    """Negative: a bare image, a mismatched pair, alt text without the words (also the old
    "Simulation."), a missing copy, a wrong theme."""
    Image.new("RGB", (8, 8), (255, 255, 255)).save(tmp_path / "demo-a-light.gif")
    Image.new("RGB", (8, 8), (255, 255, 255)).save(tmp_path / "demo-a-dark.gif")
    Image.new("RGB", (8, 8), (0, 0, 0)).save(tmp_path / "demo-b-dark.gif")

    def picture(dark: str, light: str, alt: str) -> str:
        return (f'<picture>\n  <source media="(prefers-color-scheme: dark)" srcset="x/images/{dark}">\n'
                f'  <img src="x/images/{light}" alt="{alt}">\n</picture>\n')

    said = "Test install with simulated heads and rooms."
    text = (picture("demo-a-dark.gif", "demo-a-light.gif", "Rooms cooling.")
            + picture("demo-a-dark.gif", "demo-a-light.gif", "Simulation.")
            + picture("demo-b-dark.gif", "demo-a-light.gif", said)
            + picture("demo-z-dark.gif", "demo-z-light.gif", said)
            + "![x](images/demo-c-light.gif)\n")
    assert _demo_problems(text, tmp_path) == [
        "demo-c-light.gif is not in a light/dark picture",
        f"demo-a-light.gif: the alt text does not say {DEMO_SOURCE}",
        "demo-a-dark.gif is light",
        f"demo-a-light.gif: the alt text does not say {DEMO_SOURCE}",
        "demo-a-dark.gif is light",
        "demo-b-dark.gif and demo-a-light.gif are not one image's dark and light copies",
        "demo-z-dark.gif does not exist",
        "demo-z-light.gif does not exist",
    ]


def _unshown_scenes(text: str, names: list[str]) -> list[str]:
    shown = {light for _, light, _ in _demo_pictures(text)}
    return [name for name in names if f"demo-{name}-light.gif" not in shown]


def test_every_filmed_scene_is_shown() -> None:
    assert _unshown_scenes(_demo_pages(), list(SCENES)) == []


def test_scene_check_reports_a_scene_the_docs_do_not_show() -> None:
    """Negative: only the hook's end still is shown, so neither scene's GIF is."""
    text = Path("docs/HOW-IT-WORKS.md").read_text().split("## More scenarios")[0]
    assert _unshown_scenes(text, ["stock-vs-mxz", "fan-hold"]) == ["stock-vs-mxz", "fan-hold"]


HOUSE_CLIMATE = json.loads(Path("verification/instance/invented_house/house.json").read_text())["climate"]
COMFORT_CLIP = "demo-comfort-priority-light.gif"
# Each row's winner (journeys/comfort.py): Studio by room order with Den empty, Den by its
# Comfort priority with Den occupied.
COMFORT_WINNERS = {"Studio": "studio", "Den": "den"}
THRESHOLD = f"{DEFAULT_DEMAND_THRESHOLD:g} °F"


def _clip_caption(page: str, clip: str) -> str:
    """The text under a demo's <picture>, up to the next heading, on one line."""
    start = page.index("</picture>", page.index(f"images/{clip}")) + len("</picture>")
    end = page.find("\n#", start)
    return " ".join(page[start : end if end >= 0 else None].split())


def _comes_within(start: float) -> bool:
    """Whether a room the comfort scene runs from ``start`` comes within the Mode switch
    threshold of its target before the window ends, at the invented house's run rate.

    The run begins at the first compute after the start step, a few seconds in, which only
    makes the moment later; at the scene's numbers Den gets there a minute in and Studio three
    minutes in, both far from the 150-second end."""
    minutes = (abs(start - comfort.TARGET) - DEFAULT_DEMAND_THRESHOLD) / HOUSE_CLIMATE["run_rate"]
    return minutes * 60 < comfort.WINDOW


def _comfort_caption_problems(caption: str, within: dict[str, bool]) -> list[str]:
    """Each winner is said to come within the threshold, or to be still outside it, as the
    model has it; no sentence puts a room within it that never gets there, or names no room;
    and once a winner stops calling, the caption names the wait that keeps the mode."""
    problems = []
    for sentence in re.split(r"(?<=\.) ", caption):
        if f"within {THRESHOLD}" not in sentence:
            continue
        named = [name for name in within if name in sentence]
        if not named:
            problems.append(f"names no room within {THRESHOLD}: {sentence!r}")
        problems += [f"{name} is never within {THRESHOLD} in the clip: {sentence!r}"
                     for name in named if not within[name]]
    for name, inside in within.items():
        said = (f"{name} comes within {THRESHOLD} of its target" if inside
                else f"{name} is still more than {THRESHOLD} from its target")
        if said not in caption:
            problems.append(f"does not say {said!r}")
    wait = f"**Minimum time between mode switches** holds it for {DEFAULT_MODE_HYSTERESIS // 60} minutes"
    if any(within.values()) and wait not in caption:
        problems.append(f"does not say {wait!r}")
    return problems


def test_comfort_clip_caption_says_which_winner_comes_within_the_threshold() -> None:
    """The caption once said the clip ends before either room is within 3 °F, but Den, 4 °F
    under, gets there a minute in and stops calling; the wait after the turn to heat, longer
    than the clip, is what keeps the mode on heat for the rest of it."""
    assert DEFAULT_MODE_HYSTERESIS > comfort.WINDOW
    within = {name: _comes_within(comfort.START[key]) for name, key in COMFORT_WINNERS.items()}
    caption = _clip_caption(Path("docs/HOW-IT-WORKS.md").read_text(), COMFORT_CLIP)
    assert _comfort_caption_problems(caption, within) == []


def test_comfort_caption_check_reports_each_wrong_claim() -> None:
    """Negative: the old sentence, a room put within the threshold that never gets there, a
    room left unmentioned, and a missing wait are each caught; the model's arithmetic splits
    a room near its target from one far from it."""
    assert _comes_within(66) and not _comes_within(76) and not _comes_within(80)
    within = {"Studio": False, "Den": True}
    good = ("In the top row Studio is still more than 3 °F from its target. In the bottom row Den comes "
            "within 3 °F of its target and stops calling. The mode stays heat because **Minimum time "
            "between mode switches** holds it for 10 minutes after the turn to heat.")
    assert _comfort_caption_problems(good, within) == []
    old = "The clip ends before either room is within 3 °F of its target."
    assert _comfort_caption_problems(old, within) == [
        f"names no room within 3 °F: {old!r}",
        "does not say 'Studio is still more than 3 °F from its target'",
        "does not say 'Den comes within 3 °F of its target'",
        "does not say '**Minimum time between mode switches** holds it for 10 minutes'",
    ]
    wrong = good.replace("Studio is still more than 3 °F from", "Studio comes within 3 °F of")
    assert _comfort_caption_problems(wrong, within) == [
        "Studio is never within 3 °F in the clip: 'In the top row Studio comes within 3 °F of its target.'",
        "does not say 'Studio is still more than 3 °F from its target'",
    ]
    page = f'<picture><img src="x/images/{COMFORT_CLIP}"></picture>\nUnder it.\n\n## Next\nNot it.'
    assert _clip_caption(page, COMFORT_CLIP) == "Under it."


def _feature_map_entry(text: str, number: str) -> str:
    """One numbered section of verification/instance/FEATURE-MAP.md, on one line."""
    start = text.index(f"\n### {number} ")
    end = text.find("\n### ", start + 1)
    return " ".join(text[start : end if end >= 0 else None].split())


def _fan_hold_race_problems(entry: str, *, cooldown: int, tick: float, later: int) -> list[str]:
    """When the rooms report more often than the request cooldown, MXZ computes once a
    cooldown and a head's report waits for the next compute. The journey picks ``later``
    seconds after a compute; a whole number of cooldowns puts the pick on a compute, so
    whether the head shows it before that compute is a race, and the entry must say so with
    those numbers. With other numbers it must not claim the race."""
    text = entry.lower()
    if not (tick < cooldown and later % cooldown == 0):
        return ["claims a race the numbers don't give"] if "a race" in text else []
    said = (f"the rooms report every {tick:g} s", f"once per {cooldown}-second request cooldown",
            f"picks {later} s after a compute", "a race")
    return [f"does not say {part!r}" for part in said if part not in text]


def test_fan_hold_entry_explains_when_fan_auto_turns_off() -> None:
    """Fan auto turned off in the pick's second on the run behind the GIF and 10 s later on
    the replay after finish-first; the entry gives the cause from the numbers that make it."""
    entry = _feature_map_entry(Path("verification/instance/FEATURE-MAP.md").read_text(), "6.3")
    assert _fan_hold_race_problems(entry, cooldown=REQUEST_COOLDOWN, tick=HOUSE_CLIMATE["tick"],
                                   later=fan_hold.LATER) == []


def test_fan_hold_race_check_reports_a_missing_or_wrong_cause() -> None:
    """Negative: an entry without the cause, or with another cooldown, is caught; the race
    claimed when the pick falls between computes is caught too."""
    entry = ("the rooms report every 5 s, so MXZ computes once per 10-second request cooldown. "
             "The journey picks 30 s after a compute. It is a race.")
    assert _fan_hold_race_problems(entry, cooldown=10, tick=5, later=30) == []
    assert _fan_hold_race_problems("The same beats.", cooldown=10, tick=5, later=30) == [
        "does not say 'the rooms report every 5 s'",
        "does not say 'once per 10-second request cooldown'",
        "does not say 'picks 30 s after a compute'",
        "does not say 'a race'",
    ]
    assert _fan_hold_race_problems(entry, cooldown=20, tick=5, later=30) == [
        "claims a race the numbers don't give",
    ]
    assert _fan_hold_race_problems(entry, cooldown=10, tick=10, later=30) == [
        "claims a race the numbers don't give",
    ]
    assert _fan_hold_race_problems(entry, cooldown=10, tick=5, later=35) == [
        "claims a race the numbers don't give",
    ]
    text = "intro\n### 6.3 Fan\nthis\n### 6.4 Next\nnot this"
    assert _feature_map_entry(text, "6.3") == "### 6.3 Fan this"


# Runs whose event logs were not kept: only their GIFs and their FEATURE-MAP entries remain, so
# when a head showed a pick against a compute on them can only be inferred.
UNKEPT_RUNS = ("scenarios1111",)


def _unkept_order_problems(entry: str) -> list[str]:
    """A sentence that puts a head's report before or after a compute on a run whose events
    were not kept must say the events were not kept and that the order is implied."""
    problems = []
    for sentence in re.split(r"(?<=\.) ", entry):
        if not any(run in sentence for run in UNKEPT_RUNS) or "showed `quiet`" not in sentence:
            continue
        problems += [f"does not say {part!r}: {sentence!r}"
                     for part in ("were not kept", "implies") if part not in sentence]
    return problems


def test_fan_hold_entry_marks_the_unkept_order_as_inferred() -> None:
    """scenarios1111's events are gone; the entry may give its order only as what Fan auto off
    in the pick's second implies on the unchanged code path."""
    entry = _feature_map_entry(Path("verification/instance/FEATURE-MAP.md").read_text(), "6.3")
    assert _unkept_order_problems(entry) == []


def test_unkept_order_check_reports_an_order_stated_as_seen() -> None:
    """Negative: the order stated as seen on scenarios1111 is caught, the inferred wording
    passes, and a run whose events were kept may state its order."""
    seen = ("On scenarios1111 the head showed `quiet` before that compute, which held the pick "
            "in the same second.")
    assert _unkept_order_problems(seen) == [
        f"does not say 'were not kept': {seen!r}",
        f"does not say 'implies': {seen!r}",
    ]
    inferred = ("On scenarios1111, whose events were not kept, Fan auto turned off in the pick's "
                "second; on this code path that implies the head showed `quiet` before that compute.")
    assert _unkept_order_problems(inferred) == []
    kept = "On shots1204 the head showed `quiet` at 40.064 s, after that compute."
    assert _unkept_order_problems(kept) == []


DEN_WAITS = f"waits for Studio's run to reach {comfort.TARGET}"


def _den_waits_for_studio(*, den: float, studio: float) -> bool:
    """Finish-first in the comfort scene's unoccupied arm, once Studio's cool run is under way
    and Studio is back within the Mode switch threshold: Den's heat call waits for the run to
    reach target, unless Den is Cut in this far from target (blank: FINISH_DISTANCE_THRESHOLDS
    times the threshold) or more under, or the run outlasts Longest wait for a running room
    (blank: DEFAULT_FINISH_WAIT minutes). Studio's whole run, at the invented house's rate, is an
    upper bound on the wait."""
    distance = FINISH_DISTANCE_THRESHOLDS * DEFAULT_DEMAND_THRESHOLD
    run_minutes = (studio - comfort.TARGET) / HOUSE_CLIMATE["run_rate"]
    return comfort.TARGET - den < distance and run_minutes < DEFAULT_FINISH_WAIT


def _unoccupied_arm_problems(text: str, *, waits: bool) -> list[str]:
    """When Den waits, the text says so and gives the turn to heat for Den as Studio stops
    calling only as the run before finish-first; when Den cuts in, it does not say Den waits."""
    if not waits:
        return [f"says {DEN_WAITS!r}, but Den cuts in"] if DEN_WAITS in text else []
    problems = [] if DEN_WAITS in text else [f"does not say {DEN_WAITS!r}"]
    if "turns to heat for Den" in text:
        problems.append("says MXZ turns to heat for Den once Studio stops calling")
    if "turned to heat for Den" in text and "finish-first" not in text:
        problems.append("does not say the turn to heat for Den came before finish-first")
    return problems


def test_comfort_texts_say_den_waits_for_studio_to_finish() -> None:
    """The journey's docstring once said MXZ turns to heat for Den as soon as Studio is within
    the threshold, as the run before finish-first did at 190 s; Den, 4 °F under, now waits."""
    waits = _den_waits_for_studio(den=comfort.START["den"], studio=comfort.START["studio"])
    doc = " ".join((comfort.__doc__ or "").split())
    entry = _feature_map_entry(Path("verification/instance/FEATURE-MAP.md").read_text(), "6.5")
    assert _unoccupied_arm_problems(doc, waits=waits) == []
    assert _unoccupied_arm_problems(entry, waits=waits) == []


def test_comfort_wait_check_reports_the_turn_stated_as_current() -> None:
    """Negative: the old docstring is caught; a Den far enough under to cut in, or a run longer
    than the cap, is not said to wait; the turn given as the run before finish-first passes."""
    assert _den_waits_for_studio(den=66, studio=76)
    assert not _den_waits_for_studio(den=64, studio=76)
    assert not _den_waits_for_studio(den=66, studio=70 + DEFAULT_FINISH_WAIT + 1)
    old = ("with no mode switch on record since the install, no wait holds the mode, and MXZ turns "
           "to heat for Den (the comfort-off run on scenarios1111 did, at 190 s).")
    assert _unoccupied_arm_problems(old, waits=True) == [
        f"does not say {DEN_WAITS!r}",
        "says MXZ turns to heat for Den once Studio stops calling",
    ]
    bare = "MXZ turned to heat for Den at 190 s. Den waits for Studio's run to reach 70."
    assert _unoccupied_arm_problems(bare, waits=True) == [
        "does not say the turn to heat for Den came before finish-first",
    ]
    good = ("Before finish-first MXZ turned to heat for Den at 190 s. Now Den waits for Studio's "
            "run to reach 70.")
    assert _unoccupied_arm_problems(good, waits=True) == []
    assert _unoccupied_arm_problems(good, waits=False) == [f"says {DEN_WAITS!r}, but Den cuts in"]


HOOK = "demo-stock-vs-mxz-light.gif"


def _frame_durations(gif: Path) -> list[int]:
    with Image.open(gif) as image:
        durations = []
        for index in range(image.n_frames):
            image.seek(index)
            durations.append(image.info["duration"])
    return durations


def _hook_speed_problems(readme: str, images: Path, speed: int) -> list[str]:
    """Both theme copies of the hook GIF the README names play at ``speed``, and its alt text
    and caption say that speed."""
    problems = []
    dark, light, alt = next((picture for picture in _demo_pictures(readme) if picture[1] == HOOK), ("", "", ""))
    if not light:
        return [f"the README shows no {HOOK} picture"]
    for name in (light, dark):
        played = sorted(set(_frame_durations(images / name)[:-1]))
        if played != [round(1000 * EVERY / speed)]:
            problems.append(f"{name} does not play at {speed}×: {played} ms a frame")
    if f"sped up {speed} times" not in alt:
        problems.append(f"the alt text does not say sped up {speed} times")
    if f"<sub>Test install with simulated heads and rooms, sped up {speed}×." not in readme:
        problems.append(f"the caption does not say sped up {speed}×")
    return problems


def test_the_hook_says_the_speed_its_gif_plays_at() -> None:
    speed = SCENES["stock-vs-mxz"].speed
    assert _hook_speed_problems(Path("README.md").read_text(), Path("images"), speed) == []


def _hook_readme(speed: int) -> str:
    return ('<picture>\n  <source media="(prefers-color-scheme: dark)" srcset="x/images/demo-stock-vs-mxz-dark.gif">\n'
            f'  <img src="x/images/{HOOK}" alt="Test install with simulated heads and rooms, sped up {speed} times.">\n'
            f"</picture>\n<sub>Test install with simulated heads and rooms, sped up {speed}×.</sub>")


def _hook_gif(path: Path, every: int) -> None:
    frames = [Image.new("RGB", (8, 8), (shade, shade, shade)) for shade in (200, 210, 220)]
    frames[0].save(path, save_all=True, append_images=frames[1:], duration=[every, every, 3000], loop=0)


def test_hook_speed_check_reports_a_gif_and_words_at_another_speed(tmp_path: Path) -> None:
    """Negative: both GIFs made at 25 times, with words that say 25, checked against 10."""
    _hook_gif(tmp_path / HOOK, 200)
    _hook_gif(tmp_path / "demo-stock-vs-mxz-dark.gif", 200)
    readme = _hook_readme(25)
    assert _hook_speed_problems(readme, tmp_path, 10) == [
        f"{HOOK} does not play at 10×: [200] ms a frame",
        "demo-stock-vs-mxz-dark.gif does not play at 10×: [200] ms a frame",
        "the alt text does not say sped up 10 times",
        "the caption does not say sped up 10×",
    ]
    assert _hook_speed_problems(readme, tmp_path, 25) == []


def test_hook_speed_check_reports_a_dark_gif_at_another_speed(tmp_path: Path) -> None:
    """Negative: the light GIF and the words say 10, but the dark GIF is still the 25 times one."""
    _hook_gif(tmp_path / HOOK, 500)
    _hook_gif(tmp_path / "demo-stock-vs-mxz-dark.gif", 200)
    assert _hook_speed_problems(_hook_readme(10), tmp_path, 10) == [
        "demo-stock-vs-mxz-dark.gif does not play at 10×: [200] ms a frame",
    ]


def test_hook_speed_check_reports_a_readme_without_the_hook(tmp_path: Path) -> None:
    """Negative: a README whose first picture is another scene names no hook GIF to check."""
    readme = _hook_readme(10).replace("demo-stock-vs-mxz", "demo-fan-hold")
    assert _hook_speed_problems(readme, tmp_path, 10) == [f"the README shows no {HOOK} picture"]


def _first_demo(readme: str) -> str:
    return _demo_pictures(readme)[0][1]


def test_the_readme_s_first_demo_is_the_hook() -> None:
    assert _first_demo(Path("README.md").read_text()) == "demo-stock-vs-mxz-light.gif"


def test_first_demo_check_reports_another_scene_first() -> None:
    """Negative: a scene placed above the hook."""
    readme = Path("README.md").read_text()
    other = ('<picture>\n  <source media="(prefers-color-scheme: dark)" srcset="x/images/demo-fan-hold-dark.gif">\n'
             '  <img src="x/images/demo-fan-hold-light.gif" alt="Simulation.">\n</picture>\n')
    assert _first_demo(other + readme) == "demo-fan-hold-light.gif"


@pytest.mark.parametrize(("page", "heading"), [
    ("FEATURES", "**A room sensor that drops out."),
    ("MIGRATION", "- **A room sensor that goes bad for a moment."),
    ("CONFIGURATION", "**When a reading goes bad**"),
])
def test_dropout_guidance_names_both_limits(page: str, heading: str) -> None:
    text = Path(f"docs/{page}.md").read_text().split(heading, 1)[1]
    section = text.lstrip().removeprefix("- ").split("\n- ", 1)[0]
    guidance = " ".join(section.lower().split())
    assert "maximum age" in guidance
    assert "startup grace" in guidance


@pytest.mark.parametrize("guide", ["FEATURES.md", "ENTITY-MAP.md"])
def test_public_drift_sources_include_the_away_override(guide: str) -> None:
    text = (Path("docs") / guide).read_text()
    sources = text.split("`drift_heat_from`", 1)[1].split("\n\n", 1)[0]
    assert "`drift_cool_from`" in sources
    assert "`eco_drift`" in sources
    assert "Away drift" in sources


def _reconfigure_line(state_machines: str) -> str:
    """Section 3.22's Reconfigure line in docs/STATE-MACHINES.md."""
    section = state_machines.split("\n### 3.22 ", 1)[1].split("\n### ", 1)[0]
    lines = [line for line in section.splitlines() if line.startswith("- **Reconfigure.**")]
    assert len(lines) == 1, lines
    return lines[0]


def _reconfigure_save_problems(line: str) -> list[str]:
    """What the Reconfigure line gets wrong about the flow's steps and its save.

    The flow's own ``async_step_*`` methods and the entry keys in const.py are the oracle for
    the names. That the save writes no registry record is measured on the real flow by
    tests/test_room_id_migration.py::test_a_reorder_writes_the_priority_order_and_no_registry_record;
    here the line has to say it, and must not say records move.
    """
    cited = re.findall(r"`([^`]+)`", line)
    problems = [
        f"no step {name}" for name in cited
        if name.startswith("reconfigure") and not hasattr(MXZConfigFlow, f"async_step_{name}")
    ]
    problems += [
        f"no method {name}" for name in cited
        if name.startswith("async_step_") and not hasattr(MXZConfigFlow, name)
    ]
    if "async_step_reconfigure_finish" not in cited:
        problems.append("the finish step is not cited by name")
    # The header of STATE-MACHINES.md: a line number is at the base commit, and code changed
    # since is cited by name. The finish step at those lines is the one that moved records.
    if re.search(r"config_flow\.py:\d", line):
        problems.append("cites the changed finish step by a line of the base commit")
    problems += [f"`{key}` is not named" for key in (CONF_ROOMS, CONF_PRIORITY_ORDER) if key not in cited]
    if "writes no registry record" not in line:
        problems.append("does not say the save writes no registry record")
    if re.search(r"\bmoves?\b[^.]*\brecords?\b", line):
        problems.append("says the save moves records")
    return problems


def test_state_machines_says_what_the_reconfigure_save_writes() -> None:
    line = _reconfigure_line(Path("docs/STATE-MACHINES.md").read_text())
    assert _reconfigure_save_problems(line) == []


def test_reconfigure_save_check_reports_the_entity_shuffle_and_a_step_the_flow_lacks() -> None:
    """Negative: the line as it read while a reorder still moved entity records, a step and a
    method the flow does not have, and a line with nothing in it."""
    shuffle = (
        "- **Reconfigure.** `reconfigure` → `reconfigure_rooms` → `reconfigure_sensors` → "
        "`reconfigure_review` (menu: `reconfigure_finish`, `reconfigure`). The finish step "
        "rechecks, moves reordered rooms' entity records to their new slots, then updates the "
        "entry once; the update listener does the one reload (`config_flow.py:2731-2817`)."
    )
    assert _reconfigure_save_problems(shuffle) == [
        "the finish step is not cited by name",
        "cites the changed finish step by a line of the base commit",
        "`rooms` is not named",
        "`priority_order` is not named",
        "does not say the save writes no registry record",
        "says the save moves records",
    ]
    current = _reconfigure_line(Path("docs/STATE-MACHINES.md").read_text())
    assert _reconfigure_save_problems(current.replace("`reconfigure_review`", "`reconfigure_summary`")) == [
        "no step reconfigure_summary"
    ]
    assert _reconfigure_save_problems(
        current.replace("`async_step_reconfigure_finish`", "`async_step_reconfigure_save`")
    ) == ["no method async_step_reconfigure_save", "the finish step is not cited by name"]
    assert _reconfigure_save_problems(current.replace("`priority_order`", "the order")) == [
        "`priority_order` is not named"
    ]
    assert len(_reconfigure_save_problems("- **Reconfigure.**")) == 4


def test_reconfigure_line_finder_wants_exactly_one_line() -> None:
    with pytest.raises(AssertionError):
        _reconfigure_line("\n### 3.22 Setup, reconfigure and options flows\n\n- **Setup.** `user`.\n\n### 3.23\n")


# Audit #38 asked for a README of 1,200 words, counted as `wc -w README.md` counts them:
# whitespace-separated, with links, HTML and alt text included. Four cuts took it from 4,069
# words to 1,549. At that count the top block (banner, clip, caption, the two My Home Assistant
# badges), the supported units, the Quick start, Everyday use with its safety notes, the credits
# and the license note are 1,053 words, and the other six sections are 496. The budget is the
# count that was reached, so the README can't grow again: put new detail on a docs page, and
# lower this number when the README shrinks.
README_WORD_TARGET = 1200
README_WORD_BUDGET = 1549


def _readme_words(text: str) -> int:
    """Whitespace-separated words, markup included."""
    return len(text.split())


def _budget_problems(readme: str, budget: int = README_WORD_BUDGET) -> list[str]:
    words = _readme_words(readme)
    return [f"README.md has {words} words; the budget is {budget}"] if words > budget else []


def test_the_readme_stays_inside_its_word_budget() -> None:
    assert _budget_problems(Path("README.md").read_text()) == []


def test_the_word_count_includes_markup_and_reports_one_word_too_many() -> None:
    """Negative: markup counts (the sample is counted by hand: a link is one word, an image
    tag with a two-word alt text is four, a table row's bars are words), and one word past
    the budget is reported, in the sample and in the README padded to its budget."""
    sample = (
        "## Quick start\n\n"  # 3
        "See [Setup in detail](docs/SETUP.md) first.\n"  # 5: See, [Setup, in, detail](docs/SETUP.md), first.
        '<img src="x.png" alt="Two rooms">\n'  # 4: <img, src="x.png", alt="Two, rooms">
        "| **Comfort** | Drift |\n"  # 5: |, **Comfort**, |, Drift, |
    )
    assert _readme_words(sample) == 17
    assert _readme_words("") == 0
    assert _budget_problems(sample, 17) == []
    assert _budget_problems(sample + "more\n", 17) == ["README.md has 18 words; the budget is 17"]
    readme = Path("README.md").read_text()
    full = readme + " word" * (README_WORD_BUDGET - _readme_words(readme))
    assert _budget_problems(full) == []
    assert _budget_problems(full + " word") == [
        f"README.md has {README_WORD_BUDGET + 1} words; the budget is {README_WORD_BUDGET}"
    ]
    # The audit counted 3,817 words and asked for 1,200.
    assert README_WORD_TARGET <= README_WORD_BUDGET < 3817


def _floor_problems(readme: str, hacs: str) -> list[str]:
    """A Quick start that does not say which Home Assistant version MXZ needs. The word budget
    removed the badge row that repeated the version, so the Quick start is the README's one
    statement of it, and hacs.json's floor is the oracle."""
    wanted = f"You need Home Assistant {json.loads(hacs)['homeassistant']} or newer"
    return [] if wanted in " ".join(_quick_start(readme).split()) else [f"the Quick start does not say {wanted!r}"]


def test_the_quick_start_says_which_home_assistant_version_mxz_needs() -> None:
    assert _floor_problems(Path("README.md").read_text(), Path("hacs.json").read_text()) == []


def test_floor_check_reports_another_version_a_raised_floor_and_a_moved_sentence() -> None:
    """Negative: the README naming a newer version than hacs.json, hacs.json's floor raised
    past the README, and the sentence moved out of the Quick start."""
    readme, hacs = Path("README.md").read_text(), Path("hacs.json").read_text()
    floor = json.loads(hacs)["homeassistant"]
    sentence = f"You need Home Assistant {floor} or newer"
    assert readme.count(sentence) == 1
    problem = [f"the Quick start does not say {sentence!r}"]
    assert _floor_problems(readme.replace(sentence, "You need Home Assistant 2030.1.0 or newer"), hacs) == problem
    assert _floor_problems(readme, json.dumps({"homeassistant": "2030.1.0"})) == [
        "the Quick start does not say 'You need Home Assistant 2030.1.0 or newer'"
    ]
    moved = readme.replace(sentence, "You need a recent Home Assistant").replace(
        "\n## Everyday use\n", f"\n## Everyday use\n\n{sentence}.\n"
    )
    assert sentence in moved
    assert _floor_problems(moved, hacs) == problem


def _model_note_problems(readme: str, how: str) -> list[str]:
    """A README clip whose caption no longer leads to how the clips are modelled. The word
    budget took the model's rate and the MXZ row's settings out of the caption; More scenarios
    states both, and the invented house's run rate is the oracle for the rate."""
    problems = []
    caption = re.search(r"<sub>Test install.*?</sub>", readme, re.DOTALL)
    if not caption or "(docs/HOW-IT-WORKS.md#more-scenarios)" not in caption.group(0):
        problems.append("the clip's caption does not link More scenarios")
    _, found, rest = how.partition("\n## More scenarios\n")
    section = " ".join(rest.split("\n## ", 1)[0].split()) if found else ""
    rate = f"A running head moves its room {HOUSE_CLIMATE['run_rate']:g} °F a minute."
    if rate not in section:
        problems.append(f"More scenarios does not say {rate!r}")
    if "at its default settings" not in section:
        problems.append("More scenarios does not say the rows run at the default settings")
    return problems


def test_the_clip_s_caption_links_how_the_clips_are_modelled() -> None:
    assert _model_note_problems(Path("README.md").read_text(), Path("docs/HOW-IT-WORKS.md").read_text()) == []


def test_model_note_check_reports_a_dropped_link_another_rate_and_a_moved_note() -> None:
    """Negative: the link out of the caption (and still elsewhere in the README), a rate the
    invented house does not run at, the settings note gone, and both notes moved to another
    section."""
    readme, how = Path("README.md").read_text(), Path("docs/HOW-IT-WORKS.md").read_text()
    link = " [More scenarios](docs/HOW-IT-WORKS.md#more-scenarios)."
    assert readme.count(link + "</sub>") == 1
    unlinked = readme.replace(link + "</sub>", "</sub>") + f"\n{link}\n"
    assert _model_note_problems(unlinked, how) == ["the clip's caption does not link More scenarios"]
    assert _model_note_problems(readme.replace("<sub>Test install", "<sub>A test install"), how) == [
        "the clip's caption does not link More scenarios"
    ]
    rate = f"moves its room {HOUSE_CLIMATE['run_rate']:g} °F a minute."
    no_rate = f"More scenarios does not say 'A running head {rate}'"
    assert how.count(rate) == 1
    assert _model_note_problems(readme, how.replace(rate, "moves its room 2 °F a minute.")) == [no_rate]
    no_settings = "More scenarios does not say the rows run at the default settings"
    assert _model_note_problems(readme, how.replace("at its default settings", "as installed")) == [no_settings]
    moved = how.replace("\n## More scenarios\n", "\n## More scenarios\n\nSee below.\n\n## How the clips are made\n")
    assert _model_note_problems(readme, moved) == [no_rate, no_settings]
    assert _model_note_problems(readme, how.replace("## More scenarios", "## Other scenarios")) == [no_rate, no_settings]


# Every anchor the README had before audit #38's cut: its headings' and its <a id> ones. Links
# to them are in forum posts, old release notes, the issue forms and the integration itself
# (the device page's link is #removing, a repair issue's is #repair-issues). A What's new
# section retitled for a newer release adds its old anchor here.
OLD_README_ANCHORS = (
    "what-it-does", "what-mxz-does-for-you", "the-problem-stock-auto-starves-rooms",
    "supported-units-and-adapters", "cloud-heads-beta", "generic-heads-beta",
    "quick-start", "before-you-install", "install", "set-up-your-outdoor-unit",
    "if-setup-stops-or-warns", "reconfigure-heads-rooms-and-sensors",
    "everyday-use", "everyday-control", "who-drives-the-fan", "how-a-satisfied-head-idles",
    "troubleshooting", "if-something-looks-wrong", "diagnose-a-room-that-is-waiting",
    "faq-and-troubleshooting", "faq-waiting", "repair-issues", "download-diagnostics-for-a-bug-report",
    "whats-new", "whats-new-in-3230", "whats-new-in-3220", "whats-new-in-3210", "whats-new-in-3200",
    "whats-new-in-3190", "whats-new-in-3180", "whats-new-in-3170", "whats-new-in-3160",
    "whats-new-in-3150", "whats-new-in-3130", "whats-new-in-3120", "whats-new-in-3111",
    "tune-it", "optional-extras", "uneven-drift", "per-room-uneven-drift",
    "give-a-room-separate-heat-and-cool-setpoints-dual-setpoint", "run-one-room-from-its-own-remote",
    "safety-priority", "when-a-head-goes-unavailable", "freeze-floor-and-overheat-ceiling",
    "dashboard-cards", "configure-comfort-and-sensor-settings",
    "saving-rules-warnings-and-clearing-fields", "choose-a-sensor-freshness-contract",
    "documentation", "best-practice-give-the-firmware-your-room-sensor-too",
    "developer-setup-and-tested-support", "remove-the-integration", "removing",
    "credits--prior-art", "license",
)
# Section links to the README that the integration and the issue forms carry as full URLs.
LINKED_BY_URL = {
    "custom_components/mxz_coordinator/entity.py": "ha-mxz-coordinator#removing",
    "custom_components/mxz_coordinator/issues.py": "ha-mxz-coordinator#repair-issues",
    ".github/ISSUE_TEMPLATE/bug_report.yml": "ha-mxz-coordinator#download-diagnostics-for-a-bug-report",
    ".github/ISSUE_TEMPLATE/generic-head-report.yml": "ha-mxz-coordinator#download-diagnostics-for-a-bug-report",
}


def _old_anchor_problems(readme: str) -> list[str]:
    """Old anchors the README no longer has, and a ``whats-new`` anchor that is not in the
    block just above the What's new heading."""
    have = anchors(readme)
    problems = [f"#{anchor} is gone" for anchor in OLD_README_ANCHORS if anchor not in have]
    above = re.search(r"([^\n]*)\n\n## What's new in ", readme)
    if not above or '<a id="whats-new"></a>' not in above[1]:
        problems.append("#whats-new is not just above the What's new section")
    return problems


def test_every_old_section_link_still_lands_in_the_readme() -> None:
    assert len(set(OLD_README_ANCHORS)) == len(OLD_README_ANCHORS) == 56
    assert _old_anchor_problems(Path("README.md").read_text()) == []
    for path, link in LINKED_BY_URL.items():
        assert link in Path(path).read_text(), path
        assert link.split("#")[1] in OLD_README_ANCHORS


def test_old_anchor_check_reports_a_dropped_or_moved_anchor() -> None:
    """Negative: the device page's anchor dropped, a heading renamed, and the What's new anchors
    moved up to the Troubleshooting section."""
    readme = Path("README.md").read_text()
    assert _old_anchor_problems(readme.replace('<a id="removing"></a>', "")) == ["#removing is gone"]
    assert _old_anchor_problems(readme.replace("### Repair issues", "### Repairs")) == ["#repair-issues is gone"]
    block = re.search(r'^<a id="whats-new"></a>.*\n\n', readme, re.MULTILINE)[0]
    moved = readme.replace(block, "").replace("## Troubleshooting", block + "## Troubleshooting")
    assert _old_anchor_problems(moved) == ["#whats-new is not just above the What's new section"]


# The pages the README's Documentation list named before the word budget cut it to the ones no
# section links. Each is still linked from the README, wherever the link sits.
README_GUIDES = (
    "docs/SETUP.md", "docs/CONFIGURATION.md", "docs/FEATURES.md", "docs/HOW-IT-WORKS.md",
    "docs/TROUBLESHOOTING.md", "docs/ENTITY-MAP.md", "docs/MIGRATION.md", "CHANGELOG.md",
    "docs/CREDITS.md", "CONTRIBUTING.md", "docs/DEVELOPMENT.md",
)


def _unlinked_guides(readme: str) -> list[str]:
    """Guides no markdown link in the README points at. A link to one of a guide's sections counts."""
    linked = set(re.findall(r"\]\(([^)#\s]+)(?:#[^)\s]*)?\)", readme))
    return [guide for guide in README_GUIDES if guide not in linked]


def test_the_readme_links_every_guide() -> None:
    assert _unlinked_guides(Path("README.md").read_text()) == []


def test_guide_link_check_reports_a_guide_that_is_only_named() -> None:
    """Negative: the README with its one Entity map link pointed elsewhere, and a page that
    names a guide without linking it."""
    readme = Path("README.md").read_text()
    assert _unlinked_guides(readme.replace("](docs/ENTITY-MAP.md)", "](docs/FEATURES.md)")) == ["docs/ENTITY-MAP.md"]
    named = "Read docs/SETUP.md, then [the changelog](CHANGELOG.md#unreleased)."
    assert _unlinked_guides(named) == [guide for guide in README_GUIDES if guide != "CHANGELOG.md"]


def _h2_section(page: str, heading: str) -> str:
    """The text under a level-2 heading, up to the next one, joined onto one line."""
    body = re.split(rf"^## {re.escape(heading)}$", page, maxsplit=1, flags=re.MULTILINE)[1]
    return " ".join(re.split(r"^## ", body, maxsplit=1, flags=re.MULTILINE)[0].split())


# The README's Remove section is one paragraph: the order, why, and what the heads do. The
# device page links to it (#removing). SETUP.md has the steps.
REMOVE_IN_README = (
    "Delete the entry first",
    "→ ⋮ → Delete**",
    "Removing files first leaves a broken entry",
    "Heads keep their last commanded state; use their own controls",
    "(docs/SETUP.md#remove-the-integration)",
)
REMOVE_IN_SETUP = ("→ ⋮ → Delete**", "**Settings → Marketplace**", "**Uninstall**", "remove its download from HACS")


def _remove_problems(readme: str, setup: str) -> list[str]:
    """What the README's Remove section no longer says, and steps SETUP.md's no longer has."""
    short = _h2_section(readme, "Remove the integration")
    steps = _h2_section(setup, "Remove the integration")
    return ([f"README: no {text!r}" for text in REMOVE_IN_README if text not in short]
            + [f"SETUP.md: no {text!r}" for text in REMOVE_IN_SETUP if text not in steps])


def test_the_readme_says_how_to_remove_and_links_the_steps() -> None:
    assert _remove_problems(Path("README.md").read_text(), Path("docs/SETUP.md").read_text()) == []


def test_remove_check_reports_a_dropped_warning_link_or_step() -> None:
    """Negative: the warning about the heads moved out of the section, the link pointed at the
    top of SETUP.md, and SETUP.md without its HACS step."""
    readme, setup = Path("README.md").read_text(), Path("docs/SETUP.md").read_text()
    warning = "Heads keep their last commanded state; use their own controls"
    assert warning in _h2_section(readme, "Remove the integration")
    wrapped = re.compile(r"\s+".join(re.escape(word) for word in warning.split()))
    moved = wrapped.sub("They stay as they are", readme).replace("## Documentation", f"{warning}.\n\n## Documentation")
    assert warning in moved
    assert _remove_problems(moved, setup) == [f"README: no {warning!r}"]
    assert _remove_problems(readme.replace("(docs/SETUP.md#remove-the-integration)", "(docs/SETUP.md)"), setup) == [
        "README: no '(docs/SETUP.md#remove-the-integration)'"
    ]
    assert _remove_problems(readme, setup.replace("remove its download from HACS", "remove it")) == [
        "SETUP.md: no 'remove its download from HACS'"
    ]


def _credited(text: str) -> set[str]:
    """Who a credits list names: GitHub handles, and a bullet's bold name for someone without one."""
    return credited_handles(text) | {name.lower() for name in re.findall(r"^- \*\*([^*]+)\*\*", text, re.MULTILINE)}


def _credit_list_problems(readme: str, credits: str) -> list[str]:
    """Where the README's short credit list and CREDITS.md's record name different people, and
    a short list that does not link the record or NOTICE."""
    short = credits_section(readme)
    return (
        [f"{who} is in the README but not in CREDITS.md" for who in sorted(_credited(short) - _credited(credits))]
        + [f"{who} is in CREDITS.md but not in the README" for who in sorted(_credited(credits) - _credited(short))]
        + [f"the README's list does not link {page}" for page in ("docs/CREDITS.md", "NOTICE") if f"]({page})" not in short]
    )


def test_the_readme_s_short_credit_list_names_everyone_credits_md_records() -> None:
    """The README gives each person a short phrase (audit #38) and CREDITS.md what they did,
    so the two must name the same people."""
    readme, credits = Path("README.md").read_text(), Path("docs/CREDITS.md").read_text()
    assert len(_credited(credits_section(readme))) >= 11
    assert _credit_list_problems(readme, credits) == []


def test_credit_list_check_reports_a_person_on_one_page_and_a_dropped_link() -> None:
    """Negative, with invented people: one added to the README only, one to CREDITS.md only,
    and the README's list without its NOTICE link."""
    readme, credits = Path("README.md").read_text(), Path("docs/CREDITS.md").read_text()
    added = readme.replace("\n## License\n", "- [@bo-gh](https://github.com/bo-gh): a fix.\n\n## License\n")
    assert _credit_list_problems(added, credits) == ["bo-gh is in the README but not in CREDITS.md"]
    assert _credit_list_problems(readme, credits + "\n- **Dee** on a forum reported it.\n") == [
        "dee is in CREDITS.md but not in the README"
    ]
    assert _credit_list_problems(readme.replace("; see [NOTICE](NOTICE)", ""), credits) == [
        "the README's list does not link NOTICE"
    ]


def _tune_it_problems(readme: str) -> list[str]:
    """Tune it points readers to Configure for changing defaults, not for changing everything:
    heads, rooms, and sensors live in Reconfigure (docs/CONFIGURATION.md and docs/SETUP.md)."""
    section = _h2_section(readme, "Tune it")
    problems = []
    if re.search(r"\bto change (?:anything|everything)\b", section, re.IGNORECASE):
        problems.append("Tune it directs readers to Configure to change anything/everything")
    if not re.search(r"\bto change (?:one|a default|defaults|a setting)\b", section, re.IGNORECASE):
        problems.append("Tune it does not scope Configure to changing a default")
    if "→ Configure**" not in section:
        problems.append("Tune it does not name Configure")
    return problems


def test_readme_tune_it_scopes_configure_to_defaults() -> None:
    assert _tune_it_problems(Path("README.md").read_text()) == []


def test_tune_it_check_reports_unbounded_configure_claim() -> None:
    """Negative: 'To change anything' or 'To change everything' pointing at Configure is caught,
    while 'To change one' and 'To change a default' pass."""
    base = (
        "## Tune it\n\n"
        "You shouldn't need to tune the defaults. To change one, open **Settings → Devices &\n"
        "services → MXZ Coordinator → Configure**.\n\n"
        "## Documentation\n"
    )
    assert _tune_it_problems(base) == []
    assert _tune_it_problems(base.replace("To change one", "To change a default")) == []
    assert _tune_it_problems(base.replace("To change one", "To change anything")) == [
        "Tune it directs readers to Configure to change anything/everything",
        "Tune it does not scope Configure to changing a default",
    ]
    assert _tune_it_problems(base.replace("To change one", "To change everything")) == [
        "Tune it directs readers to Configure to change anything/everything",
        "Tune it does not scope Configure to changing a default",
    ]
    assert _tune_it_problems(base.replace("→ Configure**", "→ Reconfigure**")) == [
        "Tune it does not name Configure"
    ]


def _sensor_decision_problems(readme: str) -> list[str]:
    """The room-sensor bullet in What it does says MXZ makes or bases its decisions on the room
    sensor you pick, not merely that it reads it (the head's own loop can still read its
    thermistor, docs/HOW-IT-WORKS.md)."""
    section = re.split(r"^## What it does$", readme, maxsplit=1, flags=re.MULTILINE)[1]
    section = re.split(r"^## ", section, maxsplit=1, flags=re.MULTILINE)[0]
    bullets = [
        " ".join(bullet.split())
        for bullet in re.findall(r"^- .*?(?=\n- |\n\n|\Z)", section, re.MULTILINE | re.DOTALL)
        if "thermistor in the head" in bullet
    ]
    if len(bullets) != 1:
        return [f"{len(bullets)} thermistor bullets in What it does, not one"]
    bullet = bullets[0]
    problems = []
    if not re.search(r"\b(?:decides|decisions)\b", bullet, re.IGNORECASE):
        problems.append("the room-sensor bullet does not say MXZ bases its decisions on the room sensor")
    if "room sensor" not in bullet.lower():
        problems.append("the room-sensor bullet does not name the room sensor")
    return problems


def test_readme_what_it_does_says_mxz_bases_decisions_on_room_sensor() -> None:
    assert _sensor_decision_problems(Path("README.md").read_text()) == []


def test_sensor_decision_check_reports_reading_without_control_decision() -> None:
    """Negative: a bullet that only says MXZ reads the room sensor is caught even when the
    paragraph below mentions 'decision', while 'bases its decisions on' and 'decides on' pass."""
    good = (
        "## What it does\n\n"
        "- **MXZ bases its decisions on the room sensor you pick**, not the thermistor in the head.\n\n"
        "How it works walks through each decision.\n\n"
        "## Supported units and adapters\n"
    )
    assert _sensor_decision_problems(good) == []
    assert _sensor_decision_problems(
        good.replace("MXZ bases its decisions on", "It decides on")
    ) == []
    assert _sensor_decision_problems(
        good.replace("MXZ bases its decisions on", "It reads")
    ) == ["the room-sensor bullet does not say MXZ bases its decisions on the room sensor"]
    assert _sensor_decision_problems(
        good.replace("the room sensor you pick", "the sensor you pick")
    ) == ["the room-sensor bullet does not name the room sensor"]
    assert _sensor_decision_problems("## What it does\n\n- **Other bullet.**\n\n## Next\n") == [
        "0 thermistor bullets in What it does, not one"
    ]
