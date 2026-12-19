"""scon-e9i: the ``:lessons`` spec suffix puts the shared lessons into v1 system prompts.

Interface assumed by these tests
--------------------------------
- Specs ``claude:v1:lessons``, ``claude:v1:<model>:lessons``, ``openai:v1:lessons`` and
  ``openai:v1:<model>:lessons`` build the same player class and model as the spec
  without the suffix. The registry calls ``src.learn.lessons.load_lessons()`` (default
  path, or ``$SPACE_CONQUEST_LESSONS``) once, at build time, and passes the list on.
- ``ClaudeV1Player(..., lessons=None)`` and ``OpenAIV1Player(..., lessons=None)`` take a
  new keyword ``lessons: Sequence[str] | None``. ``None`` is a plain v1 player (prompt
  unchanged, no ``lessons_hash`` in turn meta). A sequence, even empty, is a lessons
  seat. The player keeps it as the public attribute ``lessons`` (``list[str] | None``);
  ``reset()`` does not clear it.
- System prompt of a lessons seat with at least one lesson:
  ``SYSTEM_PROMPT + "\\n\\n" + format_lessons_section(lessons)``; with no lessons it is
  exactly ``SYSTEM_PROMPT``. Claude sends it as the single cached text block
  (``cache_control: {"type": "ephemeral"}``); OpenAI as ``instructions=``.
- ``last_turn_meta()`` of a lessons seat adds ``"lessons_hash": lessons_hash(lessons)``.
- The arena, ``game.py`` and the web opponent list advertise the suffix.

No test calls the network.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import anthropic
import openai
import pytest

from src.env.arena import _build_parser, run_arena
from src.env.trajectory import load_trajectory
from src.learn.lessons import (
    LESSONS_PATH_ENV,
    MAX_LOAD_CHARS,
    format_lessons_section,
    lessons_hash,
    render_lessons,
)
from src.players import llm_v1_common as common
from src.players.claude_v1 import SYSTEM_BLOCKS, ClaudeV1Player
from src.players.openai_v1 import OpenAIV1Player
from src.players.registry import create_controller as _create_controller
from tests.test_claude_v1_scon_jsn_6 import FakeClient, board
from tests.test_openai_v1_scon_6j7 import FakeOpenAI

ROOT = Path(__file__).resolve().parents[1]
BULLETS = ["Keep enough ships at home to beat the largest visible enemy stack.", "Scout first."]


def create_controller(spec: str) -> Any:
    """Typed as Any: the tests read v1-only attributes (model, lessons, last_turn_meta)."""
    return _create_controller(spec)


# Typed as Any so ty accepts the new ``lessons=`` keyword before it exists.
Claude: Any = ClaudeV1Player
OpenAI: Any = OpenAIV1Player


def lessons_prompt() -> str:
    return common.SYSTEM_PROMPT + "\n\n" + format_lessons_section(BULLETS)


@pytest.fixture
def lessons_file(monkeypatch, tmp_path) -> Path:
    path = tmp_path / "lessons.md"
    path.write_text(render_lessons(BULLETS), encoding="utf-8")
    monkeypatch.setenv(LESSONS_PATH_ENV, str(path))
    return path


@pytest.fixture
def fake_sdks(monkeypatch) -> dict[str, list]:
    """Every SDK client the registry builds is a fresh fake; record them."""
    built: dict[str, list] = {"anthropic": [], "openai": []}

    def make_anthropic(*_args, **_kwargs):
        client = FakeClient()
        built["anthropic"].append(client)
        return client

    def make_openai(*_args, **_kwargs):
        client = FakeOpenAI()
        built["openai"].append(client)
        return client

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-real")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-real")
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.setattr(anthropic, "Anthropic", make_anthropic)
    monkeypatch.setattr(openai, "OpenAI", make_openai)
    return built


def claude_system_text(request: dict) -> str:
    blocks = request["system"]
    assert isinstance(blocks, list) and len(blocks) == 1
    assert blocks[0]["type"] == "text"
    assert blocks[0]["cache_control"] == {"type": "ephemeral"}
    return blocks[0]["text"]


def system_text(player, client) -> str:
    request = client.requests[-1]
    if isinstance(player, ClaudeV1Player):
        return claude_system_text(request)
    return request["instructions"]


def play_turn(player, turn: int = 3) -> None:
    player.get_orders(board(turn=turn))


def client_of(player):
    return player._client


# --- Criterion 1: specs resolve like their plain counterparts ----------------------


@pytest.mark.parametrize(
    "spec, plain",
    [
        ("claude:v1:lessons", "claude:v1"),
        ("claude:v1:opus:lessons", "claude:v1:opus"),
        ("claude:v1:haiku:lessons", "claude:v1:haiku"),
        ("openai:v1:lessons", "openai:v1"),
        ("openai:v1:sol:lessons", "openai:v1:sol"),
        ("openai:v1:astra:lessons", "openai:v1:astra"),
    ],
)
def test_criterion_1_lessons_specs_build_the_same_player_and_model(
    fake_sdks, lessons_file, spec, plain
):
    with_lessons = create_controller(spec)
    without = create_controller(plain)
    assert type(with_lessons) is type(without)
    assert with_lessons.model == without.model
    assert with_lessons.lessons == BULLETS
    assert without.lessons is None


# --- Criterion 2: clear errors ---------------------------------------------------


@pytest.mark.parametrize("spec", ["claude:v0:lessons", "claude:v0:opus:lessons"])
def test_criterion_2_claude_v0_rejects_the_suffix_and_says_why(fake_sdks, lessons_file, spec):
    with pytest.raises(ValueError, match="lessons"):
        create_controller(spec)


@pytest.mark.parametrize(
    "spec",
    [":lessons", "lessons", "bot:greedy:lessons", "bot:passive:lessons", "claude:v1::lessons"],
)
def test_criterion_2_other_lessons_specs_are_value_errors(fake_sdks, lessons_file, spec):
    with pytest.raises(ValueError):
        create_controller(spec)


# --- Criterion 3: the prompt -------------------------------------------------------


@pytest.mark.parametrize("spec", ["claude:v1:lessons", "openai:v1:lessons"])
def test_criterion_3_lessons_seat_prompt_has_the_section_with_every_bullet(
    fake_sdks, lessons_file, spec
):
    player = create_controller(spec)
    play_turn(player)
    text = system_text(player, client_of(player))
    assert text == lessons_prompt()
    for bullet in BULLETS:
        assert f"- {bullet}" in text


def test_criterion_3_plain_claude_prompt_is_unchanged(fake_sdks, lessons_file):
    player = create_controller("claude:v1")
    play_turn(player)
    assert client_of(player).requests[-1]["system"] == SYSTEM_BLOCKS
    assert claude_system_text(client_of(player).requests[-1]) == common.SYSTEM_PROMPT


def test_criterion_3_plain_openai_prompt_is_unchanged(fake_sdks, lessons_file):
    player = create_controller("openai:v1")
    play_turn(player)
    assert client_of(player).requests[-1]["instructions"] == common.SYSTEM_PROMPT


def test_criterion_3_constructor_keyword_works_without_the_registry():
    claude_client, openai_client = FakeClient(), FakeOpenAI()
    claude = Claude(client=claude_client, lessons=BULLETS)
    gpt = OpenAI(client=openai_client, lessons=BULLETS)
    play_turn(claude)
    play_turn(gpt)
    assert claude_system_text(claude_client.requests[-1]) == lessons_prompt()
    assert openai_client.requests[-1]["instructions"] == lessons_prompt()


def test_criterion_3_the_module_level_system_blocks_are_not_mutated():
    Claude(client=FakeClient(), lessons=BULLETS).get_orders(board())
    assert len(SYSTEM_BLOCKS) == 1 and SYSTEM_BLOCKS[0]["text"] == common.SYSTEM_PROMPT


# --- Criterion 4: read once at build time ------------------------------------------


@pytest.mark.parametrize("spec", ["claude:v1:sonnet:lessons", "openai:v1:lessons"])
def test_criterion_4_editing_the_file_mid_match_changes_nothing(fake_sdks, lessons_file, spec):
    player = create_controller(spec)
    play_turn(player, turn=3)
    lessons_file.write_text(render_lessons(["A brand new lesson."]), encoding="utf-8")
    play_turn(player, turn=4)
    player.reset("p1", 7)
    play_turn(player, turn=1)
    client = client_of(player)
    texts = [
        claude_system_text(r) if isinstance(player, ClaudeV1Player) else r["instructions"]
        for r in client.requests
    ]
    assert len(texts) >= 3
    assert all(text == lessons_prompt() for text in texts)


# --- Criterion 5: missing or bullet-less file ---------------------------------------


@pytest.mark.parametrize("content", [None, "", "# Space Conquest lessons\n\nno bullets\n"])
@pytest.mark.parametrize("spec", ["claude:v1:lessons", "openai:v1:lessons"])
def test_criterion_5_no_lessons_means_no_section_and_no_error(
    fake_sdks, monkeypatch, tmp_path, content, spec
):
    path = tmp_path / "lessons.md"
    if content is not None:
        path.write_text(content, encoding="utf-8")
    monkeypatch.setenv(LESSONS_PATH_ENV, str(path))
    player = create_controller(spec)
    play_turn(player)
    assert player.lessons == []
    assert system_text(player, client_of(player)) == common.SYSTEM_PROMPT
    assert player.last_turn_meta()["lessons_hash"] == lessons_hash([])


# --- Criterion 6: oversized file -----------------------------------------------------


@pytest.mark.parametrize("spec", ["claude:v1:lessons", "openai:v1:sol:lessons"])
def test_criterion_6_a_file_over_4000_characters_fails_at_build(
    fake_sdks, monkeypatch, tmp_path, spec
):
    path = tmp_path / "big.md"
    path.write_text("- " + "x" * MAX_LOAD_CHARS, encoding="utf-8")
    monkeypatch.setenv(LESSONS_PATH_ENV, str(path))
    with pytest.raises(ValueError):
        create_controller(spec)


def test_criterion_6_plain_specs_never_read_the_file(fake_sdks, monkeypatch, tmp_path):
    path = tmp_path / "big.md"
    path.write_text("- " + "x" * MAX_LOAD_CHARS, encoding="utf-8")
    monkeypatch.setenv(LESSONS_PATH_ENV, str(path))
    assert create_controller("claude:v1").lessons is None
    assert create_controller("openai:v1").lessons is None


# --- Criterion 7: the trajectory records the lessons version ------------------------


@pytest.mark.parametrize("spec", ["claude:v1:lessons", "openai:v1:lessons"])
def test_criterion_7_turn_meta_carries_the_hash_only_for_lessons_seats(
    fake_sdks, lessons_file, spec
):
    with_lessons = create_controller(spec)
    without = create_controller(spec.removesuffix(":lessons"))
    play_turn(with_lessons)
    play_turn(without)
    assert with_lessons.last_turn_meta()["lessons_hash"] == lessons_hash(BULLETS)
    assert "plan" in with_lessons.last_turn_meta()
    assert "lessons_hash" not in without.last_turn_meta()


def test_criterion_7_arena_trajectory_records_the_hash_per_seat(fake_sdks, lessons_file, tmp_path):
    out = tmp_path / "traj"
    run_arena(
        "claude:v1:lessons", "claude:v1", seeds=[3], paired=False, max_turns=2, trajectory_dir=out
    )
    (path,) = out.iterdir()
    records = load_trajectory(path)
    start = next(r for r in records if r["type"] == "match_start")
    assert start["controllers"] == {"p1": "claude:v1:lessons", "p2": "claude:v1"}
    steps = [r for r in records if r["type"] == "step"]
    assert steps
    for step in steps:
        meta = step["meta"] or {}
        if step["player_id"] == "p1":
            assert meta["lessons_hash"] == lessons_hash(BULLETS)
        else:
            assert "lessons_hash" not in meta
    json.dumps(records)


# --- Criterion 8: front ends advertise the suffix ------------------------------------


def test_criterion_8_arena_help_mentions_the_suffix():
    assert ":lessons" in _build_parser().format_help()


def test_criterion_8_game_cli_help_mentions_the_suffix():
    result = subprocess.run(
        [sys.executable, "game.py", "--help"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    assert ":lessons" in result.stdout


def test_criterion_8_web_opponent_list_offers_claude_v1_lessons(monkeypatch):
    from src.server.main import list_opponents

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-real")
    offered = {item.id: item.available for item in asyncio.run(list_opponents())}
    assert offered.get("claude:v1:lessons") is True
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    offered = {item.id: item.available for item in asyncio.run(list_opponents())}
    assert offered.get("claude:v1:lessons") is False
