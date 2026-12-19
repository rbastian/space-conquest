"""scon-e9i: the shared lessons file format (src/learn/lessons.py).

The players read this file with ``load_lessons``; the reflect command writes it with
``render_lessons``. These tests pin the format from both sides so the two halves agree.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from src.learn import lessons
from src.learn.lessons import (
    DEFAULT_LESSONS_PATH,
    LESSONS_PATH_ENV,
    MAX_LOAD_CHARS,
    SECTION_HEADER,
    TITLE,
    LessonsError,
    format_lessons_section,
    lessons_hash,
    load_lessons,
    parse_lessons,
    render_lessons,
    resolve_lessons_path,
)

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def no_env_override(monkeypatch):
    monkeypatch.delenv(LESSONS_PATH_ENV, raising=False)


# --- Constants decided by rbastian ---------------------------------------------


def test_constants_match_the_design():
    assert TITLE == "# Space Conquest lessons"
    assert MAX_LOAD_CHARS == 4000
    assert lessons.MAX_BULLETS == 15
    assert lessons.MAX_WRITE_CHARS == 2000
    assert SECTION_HEADER == (
        "Lessons from past games (general strategy; may be wrong, "
        "weigh against the current situation):"
    )
    assert LESSONS_PATH_ENV == "SPACE_CONQUEST_LESSONS"


def test_default_path_is_lessons_space_conquest_md_at_the_repository_root():
    assert DEFAULT_LESSONS_PATH == ROOT / "lessons" / "space_conquest.md"


# --- parse_lessons ----------------------------------------------------------------


def test_parse_reads_only_dash_space_lines_in_column_zero():
    text = (
        "# Space Conquest lessons\n"
        "\n"
        "Some prose that is not a lesson.\n"
        "- Keep a garrison at home.  \n"
        "  - indented, ignored\n"
        "-no space, ignored\n"
        "* other bullet, ignored\n"
        "- \n"
        "-    Scout before attacking.\n"
    )
    assert parse_lessons(text) == ["Keep a garrison at home.", "Scout before attacking."]


def test_parse_of_text_without_bullets_is_empty():
    assert parse_lessons("") == []
    assert parse_lessons("# Space Conquest lessons\n\n") == []


# --- render_lessons ---------------------------------------------------------------


def test_render_writes_title_blank_line_and_bullets():
    assert render_lessons(["a", "b c"]) == "# Space Conquest lessons\n\n- a\n- b c\n"


def test_render_of_no_bullets_is_the_title_line():
    assert render_lessons([]) == TITLE + "\n"


@pytest.mark.parametrize(
    "bullets",
    [
        ["Keep at least a few ships at home."],
        ["Écoute: unicode survives — ✓", "Two", "Three: with - dashes - inside"],
        [f"lesson {i}" for i in range(15)],
    ],
)
def test_render_then_parse_round_trips(bullets):
    assert parse_lessons(render_lessons(bullets)) == bullets


@pytest.mark.parametrize("bad", ["", "   ", "two\nlines", " leading", "trailing "])
def test_render_rejects_bullets_that_would_not_round_trip(bad):
    with pytest.raises(LessonsError):
        render_lessons(["fine", bad])


def test_lessons_error_is_a_value_error():
    assert issubclass(LessonsError, ValueError)


# --- resolve_lessons_path / load_lessons ------------------------------------------


def test_resolve_prefers_argument_then_env_then_default(monkeypatch, tmp_path):
    explicit = tmp_path / "explicit.md"
    from_env = tmp_path / "env.md"
    assert resolve_lessons_path() == DEFAULT_LESSONS_PATH
    monkeypatch.setenv(LESSONS_PATH_ENV, "   ")
    assert resolve_lessons_path() == DEFAULT_LESSONS_PATH
    monkeypatch.setenv(LESSONS_PATH_ENV, str(from_env))
    assert resolve_lessons_path() == from_env
    assert resolve_lessons_path(explicit) == explicit


def test_load_of_a_missing_file_is_empty(tmp_path):
    assert load_lessons(tmp_path / "nope.md") == []


def test_load_of_a_file_without_bullets_is_empty(tmp_path):
    path = tmp_path / "l.md"
    path.write_text("# Space Conquest lessons\n\nnothing yet\n", encoding="utf-8")
    assert load_lessons(path) == []


def test_load_reads_what_render_wrote(tmp_path):
    path = tmp_path / "l.md"
    bullets = ["Hold home.", "Scout early.", "Ünïcode ok."]
    path.write_text(render_lessons(bullets), encoding="utf-8")
    assert load_lessons(path) == bullets


def test_load_follows_the_env_override(monkeypatch, tmp_path):
    path = tmp_path / "env.md"
    path.write_text(render_lessons(["From env."]), encoding="utf-8")
    monkeypatch.setenv(LESSONS_PATH_ENV, str(path))
    assert load_lessons() == ["From env."]


def test_load_accepts_exactly_the_limit_counted_in_characters(tmp_path):
    path = tmp_path / "l.md"
    head = "- "
    # Multi-byte characters: the limit is in characters, not bytes.
    text = head + "é" * (MAX_LOAD_CHARS - len(head))
    assert len(text) == MAX_LOAD_CHARS
    path.write_text(text, encoding="utf-8")
    assert load_lessons(path) == ["é" * (MAX_LOAD_CHARS - len(head))]


def test_load_rejects_a_file_over_the_limit_naming_path_and_limit(tmp_path):
    path = tmp_path / "big.md"
    path.write_text("- " + "x" * (MAX_LOAD_CHARS - 1), encoding="utf-8")
    with pytest.raises(LessonsError) as exc:
        load_lessons(path)
    assert str(path) in str(exc.value)
    assert "4000" in str(exc.value).replace(",", "")


# --- lessons_hash / format_lessons_section ----------------------------------------


def test_hash_is_12_hex_chars_of_sha256_of_joined_bullets():
    bullets = ["a", "b"]
    expected = hashlib.sha256(b"a\nb").hexdigest()[:12]
    assert lessons_hash(bullets) == expected
    assert lessons_hash([]) == hashlib.sha256(b"").hexdigest()[:12]
    assert lessons_hash(["a", "b"]) != lessons_hash(["b", "a"])


def test_section_is_empty_without_bullets():
    assert format_lessons_section([]) == ""


def test_section_is_header_then_one_dash_line_per_bullet():
    assert format_lessons_section(["a", "b"]) == SECTION_HEADER + "\n- a\n- b"
