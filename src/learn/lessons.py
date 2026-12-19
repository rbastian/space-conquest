"""Shared lessons file format (scon-e9i contract).

The lessons file is the only thing that joins the two halves of the lessons loop:

- ``src.learn.reflect`` WRITES it with ``render_lessons`` (after checking its own,
  stricter limits: at most ``MAX_BULLETS`` bullets and ``MAX_WRITE_CHARS`` characters).
- ``:lessons`` v1 players READ it once, when the controller is built, with
  ``load_lessons`` and put ``format_lessons_section`` into their system prompt.

File layout (UTF-8, ``\\n`` line endings)::

    # Space Conquest lessons
    <blank line>
    - first lesson, one line
    - second lesson, one line

Only lines that start with ``"- "`` in column 0 are lessons; the title, blank lines
and any other line are ignored by the reader. A lesson never contains a newline.

Sizes are counted in Python ``str`` characters (code points) of the whole file text.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Sequence
from pathlib import Path

# Repository root is two levels above this file (src/learn/lessons.py).
DEFAULT_LESSONS_PATH: Path = Path(__file__).resolve().parents[2] / "lessons" / "space_conquest.md"

# Optional override of the lessons file path (tests, experiments). Empty or unset: default.
LESSONS_PATH_ENV = "SPACE_CONQUEST_LESSONS"

# First line written by render_lessons.
TITLE = "# Space Conquest lessons"

# The reader rejects a file whose text is longer than this (LessonsError at build time).
MAX_LOAD_CHARS = 4000

# The writer's limits (reflect validates against these before rendering).
MAX_BULLETS = 15
MAX_WRITE_CHARS = 2000

# Heading line of the system prompt section; bullets follow it, one "- " line each.
SECTION_HEADER = (
    "Lessons from past games (general strategy; may be wrong, weigh against the current situation):"
)


class LessonsError(ValueError):
    """The lessons file or a lessons list breaks the format or a size limit."""


def parse_lessons(text: str) -> list[str]:
    """Return the lessons in ``text`` in file order.

    A lesson is a line starting with ``"- "`` in column 0; the result is the rest of the
    line with surrounding whitespace stripped. Lines whose lesson is empty after
    stripping are skipped. No size check here. ``parse_lessons(render_lessons(b)) == b``
    for every valid ``b``.
    """
    # Split on "\n" only: str.splitlines would also break a lesson at e.g. U+2028.
    stripped = (line[2:].strip() for line in text.split("\n") if line.startswith("- "))
    return [lesson for lesson in stripped if lesson]


def render_lessons(bullets: Sequence[str]) -> str:
    """Return the full file text: ``TITLE``, a blank line, then one ``"- <lesson>"`` line each.

    The text ends with a single ``"\\n"``. An empty ``bullets`` gives ``TITLE + "\\n"``.
    Raises ``LessonsError`` if a lesson is empty or blank, contains a newline, or has
    leading/trailing whitespace (so the round trip through ``parse_lessons`` is exact).
    Does not check ``MAX_BULLETS`` or ``MAX_WRITE_CHARS``; reflect does that.
    """
    for lesson in bullets:
        # "\r" counts as a newline: reading the file back would split the lesson there.
        if not lesson or lesson != lesson.strip() or "\n" in lesson or "\r" in lesson:
            raise LessonsError(f"invalid lesson: {lesson!r}")
    if not bullets:
        return TITLE + "\n"
    return "".join([TITLE, "\n\n", *(f"- {lesson}\n" for lesson in bullets)])


def resolve_lessons_path(path: Path | None = None) -> Path:
    """Return ``path`` if given, else ``$SPACE_CONQUEST_LESSONS`` if set and non-blank,
    else ``DEFAULT_LESSONS_PATH``. The environment is read on every call."""
    if path is not None:
        return path
    override = os.environ.get(LESSONS_PATH_ENV, "")
    return Path(override) if override.strip() else DEFAULT_LESSONS_PATH


def load_lessons(path: Path | None = None) -> list[str]:
    """Read the lessons file at ``resolve_lessons_path(path)``.

    A missing file gives ``[]`` (not an error). A file longer than ``MAX_LOAD_CHARS``
    characters raises ``LessonsError`` whose message names the path and the limit.
    Otherwise returns ``parse_lessons(text)`` (possibly ``[]``). The bullet count is
    not checked here.
    """
    resolved = resolve_lessons_path(path)
    try:
        text = resolved.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    if len(text) > MAX_LOAD_CHARS:
        raise LessonsError(f"lessons file {resolved} is longer than {MAX_LOAD_CHARS} characters")
    return parse_lessons(text)


def lessons_hash(bullets: Sequence[str]) -> str:
    """Short version id of a lessons list, for grouping trajectory logs.

    The first 12 lowercase hex characters of SHA-256 of ``"\\n".join(bullets)`` encoded
    as UTF-8. ``lessons_hash([])`` is defined (hash of the empty string).
    """
    return hashlib.sha256("\n".join(bullets).encode("utf-8")).hexdigest()[:12]


def format_lessons_section(bullets: Sequence[str]) -> str:
    """Return the system prompt section, or ``""`` when ``bullets`` is empty.

    Non-empty: ``SECTION_HEADER``, then ``"\\n- <lesson>"`` for each lesson, with no
    trailing newline. Players append it to the rules as ``SYSTEM_PROMPT + "\\n\\n" + section``.
    """
    if not bullets:
        return ""
    return "\n".join([SECTION_HEADER, *(f"- {lesson}" for lesson in bullets)])
