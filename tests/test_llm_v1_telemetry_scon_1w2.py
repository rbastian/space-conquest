"""scon-1w2: per-turn telemetry and the opt-in :thoughts suffix for the v1 players.

Interface assumed by these tests
--------------------------------
- Clock: players and `llm_v1_common` read time through the `time` module at call
  time (`time.monotonic()`), never `from time import monotonic`, so that tests can
  monkeypatch `time.monotonic`. The turn timer starts at the top of `get_orders`
  and stops when it returns; each model call is timed around the API call itself.
- `llm_v1_common.THOUGHTS_CAP == 8_000`.
- `ClaudeV1Player`, `OpenAIV1Player` and `GeminiV1Player` take a new keyword
  `thoughts: bool = False` and expose it as the public attribute `.thoughts`
  (like `.memory`). The registry passes `thoughts=True` for the `:thoughts` suffix.
- `last_turn_meta()` adds `turn_seconds`, `calls`, `tool_calls`, `call_usage`
  (and `thoughts` only with the flag) as the bead describes. A call that raised
  an API error still counts in `calls`; these tests do not pin whether it also
  gets a `call_usage` entry.
- Thoughts of several calls are joined with "\\n---\\n" and then the whole string
  is capped. Tests use one thought part (gemini) or one summary item (openai) per
  call, and every call has one.
- Tool names are tallied as the model gave them, even if unknown to the player.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import httpx
import openai
import pytest
from google.genai import types
from openai.types.responses import ResponseReasoningItem
from openai.types.responses.response_reasoning_item import Summary

from src.env.arena import run_arena
from src.env.trajectory import load_trajectory
from src.players import llm_v1_common as common
from src.players import register_controller, registry
from src.players.claude_v1 import ClaudeV1Player
from src.players.gemini_v1 import GeminiV1Player
from src.players.openai_v1 import OpenAIV1Player
from src.players.registry import create_controller as _create_controller
from tests import test_claude_v1_scon_jsn_6 as claude_t
from tests import test_gemini_v1_scon_h19 as gemini_t
from tests import test_openai_v1_scon_6j7 as openai_t

KINDS = ("claude", "openai", "gemini")
SEP = "\n---\n"
CAP = 8_000
MARK = "\n[truncated]"
ROUTE = {"from_star": "A", "to_star": "C"}
COMBAT = {"attacker_ships": 10, "defender_ships": 5}

TOKEN_KEYS = {
    "claude": (
        "input_tokens",
        "cache_creation_input_tokens",
        "cache_read_input_tokens",
        "output_tokens",
    ),
    "openai": ("input_tokens", "output_tokens", "cached_input_tokens", "reasoning_tokens"),
    "gemini": ("input_tokens", "output_tokens", "cached_input_tokens", "reasoning_tokens"),
}


def create_controller(spec: str) -> Any:
    return _create_controller(spec, seed=0)


@pytest.fixture(autouse=True)
def _isolation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(registry, "_REGISTRY", dict(registry._REGISTRY))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-real")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-real")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    for name in ("GOOGLE_API_KEY", "GOOGLE_GENAI_USE_VERTEXAI", "GOOGLE_GEMINI_BASE_URL"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch):
    """Make every `time.monotonic()` read advance by `clock.step` (default 0.25)."""

    class Clock:
        step = 0.25
        now = 100.0

        def __call__(self) -> float:
            self.now += self.step
            return self.now

    fake = Clock()
    monkeypatch.setattr(time, "monotonic", fake)
    return fake


# --- Per-provider scripted replies --------------------------------------------


def tok(kind: str, i: int) -> Any:
    """Distinct token usage for call number `i` (1-based)."""
    if kind == "claude":
        return claude_t.usage(
            input_tokens=100 + i, output_tokens=10 + i, cache_creation=3 * i, cache_read=7 + i
        )
    if kind == "openai":
        return openai_t.usage(
            input_tokens=100 + i, output_tokens=10 + i, cached=3 * i, reasoning=7 + i
        )
    return gemini_t.usage(prompt=100 + i, candidates=10 + i, cached=3 * i, thoughts=7 + i)


def step(kind: str, i: int, name: str, payload: dict[str, Any], thought: str | None = None):
    """One model reply that calls tool `name`; `thought` is the call's thought text."""
    tokens = tok(kind, i)
    if kind == "claude":
        return claude_t.reply(claude_t.use(name, payload, f"toolu_{i}"), tokens=tokens)
    if kind == "openai":
        items: list[Any] = []
        if thought is not None:
            summary = [Summary(text=thought, type="summary_text")]
            items.append(ResponseReasoningItem(type="reasoning", id=f"rs_{i}", summary=summary))
        items.append(openai_t.call(name, payload, f"call_{i}"))
        return openai_t.reply(*items, tokens=tokens, rid=f"resp_{i}")
    parts: list[types.Part] = []
    if thought is not None:
        parts.append(types.Part(text=thought, thought=True))
        parts.append(types.Part(text="visible answer text"))
    parts.append(gemini_t.call(name, payload, f"call_{i}", b"sig"))
    return gemini_t.reply(*parts, tokens=tokens)


def finalize_payload() -> dict[str, Any]:
    return {"orders": [], "plan": claude_t.plan_payload()}


def script(kind: str, names: list[str], thoughts: list[str] | None = None) -> list[Any]:
    payloads = {
        "find_route": ROUTE,
        "simulate_combat": COMBAT,
        "finalize_turn": finalize_payload(),
    }
    return [
        step(kind, i, n, payloads.get(n, {}), thoughts[i - 1] if thoughts else None)
        for i, n in enumerate(names, start=1)
    ]


def make(kind: str, replies: list[Any], **kwargs: Any) -> tuple[Any, Any]:
    if kind == "claude":
        client: Any = claude_t.FakeClient(*replies)
        return ClaudeV1Player(client=client, **kwargs), client
    if kind == "openai":
        client = openai_t.FakeOpenAI(*replies)
        return OpenAIV1Player(client=client, **kwargs), client
    client = gemini_t.FakeGemini(*replies)
    return GeminiV1Player(client=client, **kwargs), client


def run_turn(kind: str, names: list[str], thought_texts=None, **kwargs: Any):
    kwargs.setdefault("max_tool_rounds", max(3, len(names)))
    player, client = make(kind, script(kind, names, thought_texts), **kwargs)
    orders = player.get_orders(claude_t.board())
    return player, client, orders, player.last_turn_meta()


def error_for(kind: str) -> BaseException:
    if kind == "claude":
        return claude_t.api_errors()[0]
    if kind == "openai":
        return openai.OpenAIError("boom")
    return httpx.ConnectError("boom")


def requests_of(client: Any) -> list[dict[str, Any]]:
    return client.requests


def gemini_config(request: dict[str, Any]) -> types.GenerateContentConfig:
    return types.GenerateContentConfig.model_validate(request["config"])


# --- Criterion 1: calls and call_usage ----------------------------------------


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("n", [1, 2, 3, common.MAX_TOOL_ROUNDS])
def test_criterion_1_calls_and_call_usage_length_equal_the_model_calls(kind, n):
    names = ["find_route"] * (n - 1) + ["finalize_turn"]
    _, _, _, meta = run_turn(kind, names)
    assert meta["calls"] == n
    assert len(meta["call_usage"]) == n


# --- Criterion 2: per-call tokens sum to the turn totals ----------------------


@pytest.mark.parametrize("kind", KINDS)
def test_criterion_2_call_usage_tokens_sum_to_turn_totals(kind):
    names = ["find_route", "simulate_combat", "finalize_turn"]
    _, _, _, meta = run_turn(kind, names)
    keys = TOKEN_KEYS[kind]
    for key in keys:
        assert meta[key] > 0
        assert sum(entry[key] for entry in meta["call_usage"]) == meta[key]
    for entry in meta["call_usage"]:
        assert set(entry) == {"seconds", *keys}


@pytest.mark.parametrize("kind", KINDS)
def test_criterion_2_call_usage_is_in_call_order(kind):
    _, _, _, meta = run_turn(kind, ["find_route", "simulate_combat", "finalize_turn"])
    first_key = TOKEN_KEYS[kind][0]
    assert [e[first_key] for e in meta["call_usage"]] == [101, 102, 103]


@pytest.mark.parametrize("kind", KINDS)
def test_criterion_2_second_turn_reports_only_that_turns_calls(kind):
    player, _, _, _ = run_turn(kind, ["find_route", "finalize_turn"])
    player.get_orders(claude_t.board())  # default reply: finalize, no usage
    meta = player.last_turn_meta()
    assert meta["calls"] == 1
    assert len(meta["call_usage"]) == 1


# --- Criterion 3: turn_seconds ------------------------------------------------


@pytest.mark.parametrize("kind", KINDS)
def test_criterion_3_turn_seconds_covers_the_call_seconds(kind, clock):
    _, _, _, meta = run_turn(kind, ["find_route", "simulate_combat", "finalize_turn"])
    seconds = meta["turn_seconds"]
    assert isinstance(seconds, float)
    assert seconds >= 0
    per_call = [e["seconds"] for e in meta["call_usage"]]
    assert all(isinstance(s, float) and s > 0 for s in per_call)
    assert seconds >= sum(per_call)


@pytest.mark.parametrize("kind", KINDS)
def test_criterion_3_timings_are_rounded_to_three_decimals(kind, clock):
    clock.step = 0.0123456
    _, _, _, meta = run_turn(kind, ["find_route", "finalize_turn"])
    assert meta["turn_seconds"] == round(meta["turn_seconds"], 3) > 0
    for entry in meta["call_usage"]:
        assert entry["seconds"] == round(entry["seconds"], 3)


@pytest.mark.parametrize("kind", KINDS)
def test_criterion_3_turn_seconds_is_present_after_a_non_fatal_provider_error(kind, clock):
    player, _ = make(kind, [error_for(kind)])
    orders = player.get_orders(claude_t.board())
    meta = player.last_turn_meta()
    assert orders == []
    assert isinstance(meta["turn_seconds"], float)
    assert meta["turn_seconds"] >= sum(e["seconds"] for e in meta["call_usage"])
    assert meta["calls"] == 1
    assert meta["tool_calls"] == {}


@pytest.mark.parametrize("kind", KINDS)
def test_criterion_3_turn_seconds_is_the_monotonic_wall_time(kind, clock):
    clock.step = 1.0
    _, _, _, meta = run_turn(kind, ["finalize_turn"])
    # One call: the clock moved at least once inside it and the turn is longer still.
    assert meta["call_usage"][0]["seconds"] >= 1.0
    assert meta["turn_seconds"] >= meta["call_usage"][0]["seconds"] + 1.0


# --- Criterion 4: tool_calls --------------------------------------------------


@pytest.mark.parametrize("kind", KINDS)
def test_criterion_4_tool_calls_counts_every_tool_including_finalize(kind):
    names = ["find_route", "find_route", "simulate_combat", "finalize_turn"]
    _, _, _, meta = run_turn(kind, names, max_tool_rounds=4)
    assert meta["tool_calls"] == {"find_route": 2, "simulate_combat": 1, "finalize_turn": 1}


@pytest.mark.parametrize("kind", KINDS)
def test_criterion_4_tool_calls_is_empty_without_tool_calls(kind):
    player, _ = make(kind, [error_for(kind)])
    player.get_orders(claude_t.board())
    assert player.last_turn_meta()["tool_calls"] == {}


@pytest.mark.parametrize("kind", KINDS)
def test_criterion_4_tool_calls_resets_each_turn(kind):
    player, _, _, _ = run_turn(kind, ["find_route", "finalize_turn"])
    player.get_orders(claude_t.board())  # default reply: one finalize_turn
    assert player.last_turn_meta()["tool_calls"] == {"finalize_turn": 1}


@pytest.mark.parametrize("kind", KINDS)
def test_criterion_4_tool_calls_uses_the_name_the_model_gave(kind):
    _, _, _, meta = run_turn(kind, ["no_such_tool", "finalize_turn"])
    assert meta["tool_calls"] == {"no_such_tool": 1, "finalize_turn": 1}


# --- Criterion 5: spec parsing ------------------------------------------------


def test_criterion_5_v1_suffixes_include_thoughts():
    assert ":thoughts" in registry.V1_SUFFIXES
    assert {":lessons", ":memory"} <= set(registry.V1_SUFFIXES)


def test_criterion_5_gemini_neon_thoughts_parses():
    player = create_controller("gemini:v1:neon:thoughts")
    assert isinstance(player, GeminiV1Player)
    assert player.model == "gemini-4-neon"
    assert player.thoughts is True
    assert player.memory is False


def test_criterion_5_openai_memory_thoughts_parses():
    player = create_controller("openai:v1:memory:thoughts")
    assert isinstance(player, OpenAIV1Player)
    assert player.thoughts is True
    assert player.memory is True


def test_criterion_5_claude_thoughts_lessons_parses():
    player = create_controller("claude:v1:thoughts:lessons")
    assert isinstance(player, ClaudeV1Player)
    assert player.thoughts is True
    assert player.lessons is not None


@pytest.mark.parametrize(
    "spec", ["claude:v1:memory:thoughts:lessons", "gemini:v1:lessons:thoughts:memory"]
)
def test_criterion_5_all_three_suffixes_combine_in_any_order(spec):
    player = create_controller(spec)
    assert player.thoughts is True and player.memory is True and player.lessons is not None


@pytest.mark.parametrize("spec", ["claude:v1", "openai:v1:memory", "gemini:v1:neon:lessons"])
def test_criterion_5_thoughts_is_off_by_default(spec):
    assert create_controller(spec).thoughts is False


@pytest.mark.parametrize(
    "spec",
    [
        "claude:v1:thoughts:thoughts",
        "gemini:v1:neon:thoughts:memory:thoughts",
        "openai:v1:thoughts:lessons:thoughts",
    ],
)
def test_criterion_5_a_repeated_thoughts_is_rejected(spec):
    with pytest.raises(ValueError, match="thoughts"):
        create_controller(spec)


def test_criterion_5_claude_v0_rejects_thoughts_naming_all_three_suffixes():
    with pytest.raises(ValueError) as info:
        create_controller("claude:v0:thoughts")
    message = str(info.value)
    assert ":lessons" in message and ":memory" in message and ":thoughts" in message


# --- Criterion 6: thoughts ----------------------------------------------------


def test_criterion_6_gemini_sends_thinking_config_and_logs_thought_parts():
    names = ["find_route", "simulate_combat", "finalize_turn"]
    _, client, _, meta = run_turn("gemini", names, ["first", "second", "third"], thoughts=True)
    for request in requests_of(client):
        thinking = gemini_config(request).thinking_config
        assert thinking is not None and thinking.include_thoughts is True
    assert meta["thoughts"] == SEP.join(["first", "second", "third"])
    assert "visible answer text" not in meta["thoughts"]


def test_criterion_6_openai_requests_reasoning_summary_and_logs_it():
    names = ["find_route", "finalize_turn"]
    _, client, _, meta = run_turn("openai", names, ["plan the route", "ship it"], thoughts=True)
    for request in requests_of(client):
        assert request["reasoning"] == {"summary": "auto"}
    assert meta["thoughts"] == SEP.join(["plan the route", "ship it"])


def test_criterion_6_claude_accepts_the_flag_and_logs_empty_thoughts():
    _, _, _, meta = run_turn("claude", ["find_route", "finalize_turn"], thoughts=True)
    assert meta["thoughts"] == ""


@pytest.mark.parametrize("kind", ["gemini", "openai"])
def test_criterion_6_thoughts_is_empty_when_the_provider_returned_none(kind):
    _, _, _, meta = run_turn(kind, ["find_route", "finalize_turn"], thoughts=True)
    assert meta["thoughts"] == ""


@pytest.mark.parametrize("kind", ["gemini", "openai"])
def test_criterion_6_thoughts_of_a_failed_turn_are_still_logged(kind):
    replies = script(kind, ["find_route"], ["only thought"]) + [error_for(kind)]
    player, _ = make(kind, replies, thoughts=True)
    assert player.get_orders(claude_t.board()) == []
    assert player.last_turn_meta()["thoughts"] == "only thought"


# --- Criterion 7: cap ---------------------------------------------------------


def test_criterion_7_the_cap_constant_is_8000():
    assert common.THOUGHTS_CAP == CAP


@pytest.mark.parametrize("kind", ["gemini", "openai"])
def test_criterion_7_long_thoughts_are_cut_and_marked(kind):
    long = "x" * 9_000
    _, _, _, meta = run_turn(kind, ["finalize_turn"], [long], thoughts=True)
    assert meta["thoughts"] == "x" * CAP + MARK


@pytest.mark.parametrize("kind", ["gemini", "openai"])
def test_criterion_7_thoughts_of_exactly_the_cap_are_kept_whole(kind):
    exact = "y" * CAP
    _, _, _, meta = run_turn(kind, ["finalize_turn"], [exact], thoughts=True)
    assert meta["thoughts"] == exact


@pytest.mark.parametrize("kind", ["gemini", "openai"])
def test_criterion_7_the_cap_applies_to_the_joined_text_of_all_calls(kind):
    first, second = "a" * 5_000, "b" * 5_000
    _, _, _, meta = run_turn(kind, ["find_route", "finalize_turn"], [first, second], thoughts=True)
    assert meta["thoughts"] == (first + SEP + second)[:CAP] + MARK


# --- Criterion 8: nothing changes without :thoughts ---------------------------


@pytest.mark.parametrize("kind", KINDS)
def test_criterion_8_no_thoughts_key_without_the_flag(kind):
    _, _, _, meta = run_turn(kind, ["finalize_turn"])
    assert "thoughts" not in meta


@pytest.mark.parametrize("kind", KINDS)
def test_criterion_8_existing_meta_keys_are_kept(kind):
    _, _, _, meta = run_turn(kind, ["finalize_turn"])
    assert "plan" in meta
    for key in TOKEN_KEYS[kind]:
        assert key in meta


def test_criterion_8_gemini_config_is_unchanged_without_the_flag():
    _, client, _, _ = run_turn("gemini", ["finalize_turn"])
    config = gemini_config(requests_of(client)[0])
    assert config.thinking_config is None
    assert set(config.model_dump(exclude_none=True)) == {
        "http_options",
        "system_instruction",
        "tools",
        "automatic_function_calling",
    }


def test_criterion_8_gemini_flag_only_adds_thinking_config():
    _, plain, _, _ = run_turn("gemini", ["finalize_turn"])
    _, flagged, _, _ = run_turn("gemini", ["finalize_turn"], thoughts=True)
    base = gemini_config(requests_of(plain)[0]).model_dump(exclude_none=True)
    with_flag = gemini_config(requests_of(flagged)[0]).model_dump(exclude_none=True)
    assert with_flag.pop("thinking_config") == {"include_thoughts": True}
    assert with_flag == base


def test_criterion_8_openai_request_kwargs_are_unchanged_without_the_flag():
    _, client, _, _ = run_turn("openai", ["find_route", "finalize_turn"])
    for request in requests_of(client):
        assert set(request) == {"model", "instructions", "tools", "input", "previous_response_id"}


def test_criterion_8_openai_flag_only_adds_reasoning():
    _, plain, _, _ = run_turn("openai", ["finalize_turn"])
    _, flagged, _, _ = run_turn("openai", ["finalize_turn"], thoughts=True)
    with_flag = dict(requests_of(flagged)[0])
    assert with_flag.pop("reasoning") == {"summary": "auto"}
    assert with_flag == requests_of(plain)[0]


def test_criterion_8_claude_request_kwargs_are_unchanged_with_or_without_the_flag():
    _, plain, _, _ = run_turn("claude", ["finalize_turn"])
    _, flagged, _, _ = run_turn("claude", ["finalize_turn"], thoughts=True)
    assert set(requests_of(plain)[0]) == {
        "model",
        "max_tokens",
        "system",
        "messages",
        "tools",
        "tool_choice",
    }
    assert requests_of(flagged)[0] == requests_of(plain)[0]


# --- Criterion 9: trajectory round trip ---------------------------------------


@pytest.mark.parametrize("kind", KINDS)
def test_criterion_9_new_meta_round_trips_through_the_trajectory_log(kind, tmp_path: Path):
    metas: list[dict[str, Any]] = []

    class Recording:
        def __init__(self) -> None:
            self.player, _ = make(kind, [], thoughts=True)

        def get_orders(self, obs: Any) -> Any:
            orders = self.player.get_orders(obs)
            metas.append(self.player.last_turn_meta())
            return orders

        def last_turn_meta(self) -> dict[str, Any]:
            return self.player.last_turn_meta()

    register_controller("test:telemetry", lambda _spec, _seed: Recording())
    run_arena(
        "test:telemetry",
        "bot:passive",
        seeds=[1],
        paired=False,
        max_turns=2,
        trajectory_dir=tmp_path,
    )
    (path,) = tmp_path.glob("*.jsonl")
    steps = [r for r in load_trajectory(path) if r["type"] == "step" and r["player_id"] == "p1"]
    assert len(steps) == len(metas) >= 1
    for logged, expected in zip(steps, metas, strict=True):
        assert logged["meta"] == expected
        assert logged["meta"]["calls"] == 1
        assert logged["meta"]["thoughts"] == ""
        assert isinstance(logged["meta"]["call_usage"], list)
