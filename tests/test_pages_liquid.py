"""No page under docs/ has Liquid that Jekyll would run.

GitHub Pages builds the site from docs/ with Jekyll, which runs Liquid on every Markdown page and
on any HTML page with front matter. A Home Assistant template (`{% set %}`, `{{ }}`) in a page is
Liquid to Jekyll, so it must sit inside `{% raw %}...{% endraw %}`. The Pages build for 93cea59
failed with "Unknown tag 'set'" on the two templates in docs/FEATURES.md. This check covers every
.md and .html file under docs/, so an HTML page that gains front matter is covered too.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

DOCS = Path(__file__).parents[1] / "docs"
PAGES = sorted(path for path in DOCS.rglob("*") if path.suffix in {".md", ".html"})
RAW = re.compile(r"\{%-?\s*raw\s*-?%\}.*?\{%-?\s*endraw\s*-?%\}", re.DOTALL)
LIQUID = re.compile(r"\{\{|\{%")


def liquid_left(text: str) -> list[int]:
    """Line numbers where Jekyll would read Liquid outside a raw block."""
    outside = RAW.sub(lambda raw: "\n" * raw.group().count("\n"), text)
    return sorted({outside.count("\n", 0, mark.start()) + 1 for mark in LIQUID.finditer(outside)})


def test_the_walk_finds_the_pages() -> None:
    names = {path.relative_to(DOCS).as_posix() for path in PAGES}
    assert {"FEATURES.md", "index.html", "simulator/index.html", "formal/README.md"} <= names


@pytest.mark.parametrize("page", PAGES, ids=lambda path: path.relative_to(DOCS).as_posix())
def test_no_liquid_outside_raw(page: Path) -> None:
    assert liquid_left(page.read_text(encoding="utf-8")) == []


def test_features_without_its_raw_tags_fails() -> None:
    """Taking the raw tags out of FEATURES.md gives back the text that broke the 93cea59 build."""
    text = (DOCS / "FEATURES.md").read_text(encoding="utf-8")
    bare, tags = re.subn(r"\n<!-- \{% (?:end)?raw %\} -->\n", "", text)
    assert tags == 4
    lines = bare.splitlines()
    starts = [lines[number - 1].strip()[:2] for number in liquid_left(bare)]
    assert starts == ["{%", "{{", "{%", "{{"]


@pytest.mark.parametrize(
    ("text", "lines"),
    [
        ("{{ x }}", [1]),
        ("a\n{% set x = 1 %}", [2]),
        ("{% raw %}{{ x }}{% endraw %}\n{{ y }}", [2]),
        ("{% raw %}\n{{ x }}\n", [1, 2]),
        ("{{ x }}\n{% endraw %}", [1, 2]),
        ("{%- raw -%}{{ x }}{%- endraw -%}", []),
        ("<!-- {% raw %} -->\n\n{% set a = 1 %}\n\n<!-- {% endraw %} -->\n", []),
        ("a { b } and `{ c }` and {%%}", [1]),
        ("a { b } and `{ c }`", []),
    ],
)
def test_liquid_left(text: str, lines: list[int]) -> None:
    assert liquid_left(text) == lines
