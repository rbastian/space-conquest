"""scon-kdn: opt-in :effort=<level> for claude:v1, gemini:v1 and openai:v1.

Interface assumed by these tests
--------------------------------
- Spec suffix `:effort=<level>` is parsed by `create_controller` in
  `src/players/registry.py`, alongside `:memory`, `:lessons`, `:thoughts`.
- Each v1 player constructor takes `effort: str | None = None` and stores it as the
  public attribute `player.effort` (the lower-case level, or None).
- `src/players/claude_v1.py` has the constant `EFFORT_MAX_TOKENS == 16000`.
- Claude: with effort, every `messages.create` call (tool loop and choose_identity)
  gets `output_config={"effort": level}` and `max_tokens=16000`, no `thinking` kwarg.
- Gemini: with effort, `config.thinking_config.thinking_level` is the
  `types.ThinkingLevel` named like the level upper-cased (e.g. "high" -> HIGH), and
  `include_thoughts` is True only with `:thoughts`. `max_output_tokens` is untouched.
- OpenAI: with effort, `responses.create(reasoning={"effort": level})`, plus
  `"summary": "auto"` with `:thoughts`.
- `usage_stats()["truncated"]` is the cumulative count of responses cut off by the
  output limit; `last_turn_meta()["truncated"]` is the count in that turn's calls
  (always present, 0 when none). For every v1 player, with or without effort.
- `last_turn_meta()["effort"]` is the level with effort, and the key is absent without.
- A bad spec raises ValueError whose message contains the whole spec and every
  valid level of that provider.
- Display names/labels from `src/utils/naming.py` strip `:effort=<level>`.
"""

from __future__ import annotations

import itertools
from typing import Any

import pytest
from anthropic.types import ThinkingBlock
from google.genai import types
from openai.types.responses.response import IncompleteDetails

from src.players import claude_v1
from src.players.claude_v1 import ClaudeV1Player
from src.players.gemini_v1 import GeminiV1Player
from src.players.openai_v1 import OpenAIV1Player
from src.players.registry import create_controller
from src.utils import naming
from tests import test_claude_v1_scon_jsn_6 as cl
from tests import test_gemini_v1_scon_h19 as ge
from tests import test_openai_v1_scon_6j7 as oa

LEVELS = {
    "claude": ["low", "medium", "high", "xhigh", "max"],
    "gemini": ["minimal", "low", "medium", "high", "xhigh"],
    "openai": ["minimal", "low", "medium", "high", "xhigh", "max"],
}
PLAYERS = {"claude": ClaudeV1Player, "gemini": GeminiV1Player, "openai": OpenAIV1Player}
ALL_LEVELS = sorted({lv for levels in LEVELS.values() for lv in levels})
PROVIDERS = list(LEVELS)


@pytest.fixture(autouse=True)
def keys(monkeypatch):
    for name in ("ANTHROPIC_AUTH_TOKEN", "GOOGLE_API_KEY", "OPENAI_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-real")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-real")


def spec_for(provider: str, *suffixes: str) -> str:
    return ":".join([f"{provider}:v1", *suffixes])


# --- Criterion 1: accepted levels and combinations ------------------------------


@pytest.mark.parametrize(("provider", "level"), [(p, lv) for p in PROVIDERS for lv in LEVELS[p]])
def test_criterion_1_each_provider_accepts_each_of_its_levels(provider, level):
    player: Any = create_controller(spec_for(provider, f"effort={level}"))
    assert isinstance(player, PLAYERS[provider])
    assert player.effort == level


@pytest.mark.parametrize("provider", PROVIDERS)
def test_criterion_1_no_suffix_means_no_effort(provider):
    player: Any = create_controller(f"{provider}:v1")
    assert player.effort is None


@pytest.mark.parametrize("provider", PROVIDERS)
def test_criterion_1_effort_combines_with_model_and_other_suffixes_in_any_order(provider):
    others = ["memory", "lessons", "thoughts"]
    for count in range(1, 4):
        for chosen in itertools.combinations(others, count):
            for order in itertools.permutations([*chosen, "effort=low"]):
                spec = spec_for(provider, *order)
                player: Any = create_controller(spec)
                assert player.effort == "low", spec
                assert player.memory == ("memory" in chosen), spec
                assert player.thoughts == ("thoughts" in chosen), spec
                assert (player.lessons is not None) == ("lessons" in chosen), spec


@pytest.mark.parametrize(
    ("spec", "model_attr"),
    [
        ("claude:v1:opus:effort=high", "claude-opus-5-5"),
        ("gemini:v1:hydrogen:effort=low:memory", "gemini-4-hydrogen"),
        ("openai:v1:sol:lessons:effort=xhigh", "gpt-6.2-sol"),
    ],
)
def test_criterion_1_the_specs_examples(spec, model_attr):
    player: Any = create_controller(spec)
    assert player.model == model_attr
    assert player.effort == spec.split("effort=")[1].split(":")[0]


def test_criterion_1_effort_alone_keeps_the_default_model():
    player: Any = create_controller("claude:v1:effort=max")
    assert player.effort == "max"
    assert player.model == ClaudeV1Player().model


# --- Criterion 2: errors --------------------------------------------------------


def assert_rejected(spec: str, provider: str | None = None) -> None:
    with pytest.raises(ValueError) as caught:
        create_controller(spec)
    message = str(caught.value)
    assert spec in message
    if provider:
        for level in LEVELS[provider]:
            assert level in message


@pytest.mark.parametrize(
    ("provider", "level"),
    [(p, lv) for p in PROVIDERS for lv in ALL_LEVELS if lv not in LEVELS[p]]
    + [("openai", "none")]
    + [(p, bad) for p in PROVIDERS for bad in ("Low", "HIGH", "ultra", "1")],
)
def test_criterion_2_unsupported_or_unknown_level_names_spec_and_valid_levels(provider, level):
    assert_rejected(spec_for(provider, f"effort={level}"), provider)


@pytest.mark.parametrize("provider", PROVIDERS)
def test_criterion_2_empty_level_is_rejected(provider):
    assert_rejected(spec_for(provider, "effort="), provider)
    assert_rejected(spec_for(provider, "effort=", "memory"), provider)


@pytest.mark.parametrize("provider", PROVIDERS)
def test_criterion_2_repeated_effort_is_rejected_even_with_the_same_level(provider):
    assert_rejected(spec_for(provider, "effort=low", "effort=high"), provider)
    assert_rejected(spec_for(provider, "effort=low", "memory", "effort=low"), provider)


@pytest.mark.parametrize(
    "spec",
    [
        "claude:v0:effort=high",
        "claude:v0:sonnet:effort=low",
        "bot:greedy:effort=high",
        "bot:passive:effort=low",
    ],
)
def test_criterion_2_effort_on_claude_v0_or_a_bot_is_rejected(spec):
    assert_rejected(spec)


# --- Criterion 3: requests with effort ------------------------------------------

LEVEL_ID = pytest.mark.parametrize("level", LEVELS["claude"])


def claude_play(*replies, **kwargs):
    client = cl.FakeClient(*replies)
    player = ClaudeV1Player(client=client, **kwargs)
    return player, client, player.get_orders(cl.board())


def test_criterion_3_constant_effort_max_tokens_is_16000():
    assert claude_v1.EFFORT_MAX_TOKENS == 16000


@LEVEL_ID
def test_criterion_3_claude_every_call_sends_output_config_and_16000(level):
    replies = [cl.route_call(), cl.route_call(), cl.finalize()]
    _, client, _ = claude_play(*replies, effort=level, max_tool_rounds=3)
    assert len(client.requests) == 3
    for request in client.requests:
        assert request["output_config"] == {"effort": level}
        assert request["max_tokens"] == 16000
        assert "thinking" not in request


def test_criterion_3_claude_thoughts_does_not_add_a_thinking_parameter():
    _, client, _ = claude_play(effort="high", thoughts=True)
    assert "thinking" not in client.requests[0]
    assert client.requests[0]["output_config"] == {"effort": "high"}


def gemini_play(*replies, **kwargs):
    client = ge.FakeGemini(*replies)
    player = GeminiV1Player(client=client, **kwargs)
    return player, client, player.get_orders(ge.board())


@pytest.mark.parametrize("level", LEVELS["gemini"])
def test_criterion_3_gemini_every_call_sends_the_thinking_level(level):
    _, client, _ = gemini_play(ge.route(), ge.route(), ge.finalize(), effort=level)
    assert len(client.requests) == 3
    for request in client.requests:
        thinking = request["config"].thinking_config
        assert thinking.thinking_level == types.ThinkingLevel(level.upper())
        assert not thinking.include_thoughts
        assert request["config"].max_output_tokens is None


def test_criterion_3_gemini_combines_the_level_with_include_thoughts():
    _, client, _ = gemini_play(ge.route(), ge.finalize(), effort="low", thoughts=True)
    for request in client.requests:
        thinking = request["config"].thinking_config
        assert thinking.thinking_level == types.ThinkingLevel.LOW
        assert thinking.include_thoughts is True


@pytest.mark.parametrize("level", LEVELS["openai"])
def test_criterion_3_openai_every_call_sends_reasoning_effort(level):
    _, client, _ = oa_play(
        oa.route(), oa.route(rid="r2", call_id="c2"), oa.finalize(), effort=level
    )
    assert len(client.requests) == 3
    for request in client.requests:
        assert request["reasoning"] == {"effort": level}
        assert "max_output_tokens" not in request


def test_criterion_3_openai_merges_summary_when_thoughts():
    _, client, _ = oa_play(oa.route(), oa.finalize(), effort="high", thoughts=True)
    for request in client.requests:
        assert request["reasoning"] == {"effort": "high", "summary": "auto"}


def oa_play(*replies, **kwargs):
    client = oa.FakeOpenAI(*replies)
    player = OpenAIV1Player(client=client, **kwargs)
    return player, client, player.get_orders(oa.board())


# --- Criterion 4: the pre-game naming request ------------------------------------


@LEVEL_ID
def test_criterion_4_claude_naming_request_uses_the_level(level):
    client = cl.FakeClient()
    ClaudeV1Player(client=client, effort=level).choose_identity("p1", 2)
    (request,) = client.requests
    assert request["output_config"] == {"effort": level}
    assert request["max_tokens"] == 16000
    assert "thinking" not in request


@pytest.mark.parametrize("level", LEVELS["gemini"])
def test_criterion_4_gemini_naming_request_uses_the_level(level):
    client = ge.FakeGemini()
    GeminiV1Player(client=client, effort=level).choose_identity("p1", 2)
    (request,) = client.requests
    thinking = request["config"].thinking_config
    assert thinking.thinking_level == types.ThinkingLevel(level.upper())


@pytest.mark.parametrize("level", LEVELS["openai"])
def test_criterion_4_openai_naming_request_uses_the_level(level):
    client = oa.FakeOpenAI()
    OpenAIV1Player(client=client, effort=level).choose_identity("p1", 2)
    (request,) = client.requests
    assert request["reasoning"]["effort"] == level


# --- Criterion 5: no effort, requests as today ------------------------------------

CLAUDE_KEYS = {"model", "max_tokens", "system", "messages", "tools", "tool_choice"}


@pytest.mark.parametrize("thoughts", [False, True])
def test_criterion_5_claude_requests_are_unchanged_without_effort(thoughts):
    _, client, _ = claude_play(cl.route_call(), cl.finalize(), thoughts=thoughts)
    client2 = cl.FakeClient()
    ClaudeV1Player(client=client2, thoughts=thoughts).choose_identity("p1", 2)
    for request in [*client.requests, *client2.requests]:
        assert set(request) == CLAUDE_KEYS
        assert request["max_tokens"] == claude_v1.DEFAULT_MAX_TOKENS == 2048


@pytest.mark.parametrize("thoughts", [False, True])
def test_criterion_5_gemini_config_is_unchanged_without_effort(thoughts):
    _, client, _ = gemini_play(ge.finalize(), thoughts=thoughts)
    client2 = ge.FakeGemini()
    GeminiV1Player(client=client2, thoughts=thoughts).choose_identity("p1", 2)
    for request in [*client.requests, *client2.requests]:
        thinking = request["config"].thinking_config
        if thoughts and request is client.requests[0]:
            assert thinking.include_thoughts is True
        if thinking is not None:
            assert thinking.thinking_level is None


def test_criterion_5_gemini_without_thoughts_has_no_thinking_config_on_turns():
    _, client, _ = gemini_play(ge.finalize())
    assert client.requests[0]["config"].thinking_config is None


@pytest.mark.parametrize("thoughts", [False, True])
def test_criterion_5_openai_requests_are_unchanged_without_effort(thoughts):
    _, client, _ = oa_play(oa.route(), oa.finalize(), thoughts=thoughts)
    client2 = oa.FakeOpenAI()
    OpenAIV1Player(client=client2, thoughts=thoughts).choose_identity("p1", 2)
    for request in client.requests:
        assert set(request) == {
            "model",
            "instructions",
            "tools",
            "input",
            "previous_response_id",
            *(["reasoning"] if thoughts else []),
        }
        if thoughts:
            assert request["reasoning"] == {"summary": "auto"}
    assert "reasoning" not in client2.requests[0]
    assert set(client2.requests[0]) == {"model", "instructions", "tools", "tool_choice", "input"}


def test_criterion_5_max_tool_rounds_is_unchanged_by_effort():
    for provider, cls in PLAYERS.items():
        assert (
            cls(client=object(), effort="low").max_tool_rounds
            == cls(client=object()).max_tool_rounds
        )
        assert cls(client=object(), effort="low").max_tool_rounds == 3, provider


# --- Criterion 6: thinking blocks round-trip --------------------------------------


def test_criterion_6_a_thinking_block_is_sent_back_unchanged():
    thinking = ThinkingBlock(type="thinking", thinking="C looks weak.", signature="sig-abc")
    first = cl.reply(thinking, cl.use("find_route", {"from_star": "A", "to_star": "C"}, "t1"))
    _, client, orders = claude_play(first, cl.finalize(), effort="high")
    assert len(client.requests) == 2
    assistant = client.requests[1]["messages"][1]
    assert assistant["role"] == "assistant"
    assert assistant["content"][0] == {
        "type": "thinking",
        "thinking": "C looks weak.",
        "signature": "sig-abc",
    }
    assert assistant["content"][1]["type"] == "tool_use"
    assert client.requests[1]["output_config"] == {"effort": "high"}


# --- Criterion 7: truncated -------------------------------------------------------


def test_criterion_7_claude_counts_max_tokens_stops():
    cut = cl.reply(
        cl.use("find_route", {"from_star": "A", "to_star": "C"}, "t1"), stop="max_tokens"
    )
    for effort in (None, "low"):
        player, _, _ = claude_play(cut, cl.finalize(), effort=effort)
        assert player.usage_stats()["truncated"] == 1
        assert player.last_turn_meta()["truncated"] == 1


def test_criterion_7_claude_without_cut_off_reports_zero():
    player, _, _ = claude_play(cl.route_call(), cl.finalize())
    assert player.usage_stats()["truncated"] == 0
    assert player.last_turn_meta()["truncated"] == 0


def test_criterion_7_claude_usage_stats_accumulates_across_turns():
    cut = cl.reply(
        cl.use("find_route", {"from_star": "A", "to_star": "C"}, "t1"), stop="max_tokens"
    )
    client = cl.FakeClient(cut, cl.finalize(), cut, cl.finalize())
    player = ClaudeV1Player(client=client)
    player.get_orders(cl.board())
    player.get_orders(cl.board())
    assert player.usage_stats()["truncated"] == 2
    assert player.last_turn_meta()["truncated"] == 1


def cut_gemini():
    response = ge.route()
    response.candidates[0].finish_reason = types.FinishReason.MAX_TOKENS
    return response


@pytest.mark.parametrize("effort", [None, "low"])
def test_criterion_7_gemini_counts_max_tokens_finish(effort):
    player, _, _ = gemini_play(cut_gemini(), ge.finalize(), effort=effort)
    assert player.usage_stats()["truncated"] == 1
    assert player.last_turn_meta()["truncated"] == 1


def test_criterion_7_gemini_without_cut_off_reports_zero():
    player, _, _ = gemini_play(ge.route(), ge.finalize())
    assert player.usage_stats()["truncated"] == 0
    assert player.last_turn_meta()["truncated"] == 0


def cut_openai(reason="max_output_tokens"):
    response = oa.route()
    response.status = "incomplete"
    response.incomplete_details = IncompleteDetails(reason=reason)
    return response


@pytest.mark.parametrize("effort", [None, "low"])
def test_criterion_7_openai_counts_incomplete_max_output_tokens(effort):
    player, _, _ = oa_play(cut_openai(), oa.finalize(), effort=effort)
    assert player.usage_stats()["truncated"] == 1
    assert player.last_turn_meta()["truncated"] == 1


def test_criterion_7_openai_incomplete_for_another_reason_is_not_truncated():
    player, _, _ = oa_play(cut_openai("content_filter"), oa.finalize())
    assert player.usage_stats()["truncated"] == 0
    assert player.last_turn_meta()["truncated"] == 0


def test_criterion_7_openai_without_cut_off_reports_zero():
    player, _, _ = oa_play(oa.route(), oa.finalize())
    assert player.usage_stats()["truncated"] == 0
    assert player.last_turn_meta()["truncated"] == 0


# --- Criterion 8: effort in last_turn_meta ----------------------------------------


@LEVEL_ID
def test_criterion_8_claude_meta_records_the_level(level):
    player, _, _ = claude_play(effort=level)
    assert player.last_turn_meta()["effort"] == level


@pytest.mark.parametrize("level", LEVELS["gemini"])
def test_criterion_8_gemini_meta_records_the_level(level):
    player, _, _ = gemini_play(effort=level)
    assert player.last_turn_meta()["effort"] == level


@pytest.mark.parametrize("level", LEVELS["openai"])
def test_criterion_8_openai_meta_records_the_level(level):
    player, _, _ = oa_play(oa.finalize(), effort=level)
    assert player.last_turn_meta()["effort"] == level


def test_criterion_8_no_effort_key_without_the_suffix():
    for player in (claude_play()[0], gemini_play()[0], oa_play()[0]):
        assert "effort" not in player.last_turn_meta()


def test_criterion_8_the_naming_call_meta_records_the_level_too():
    player = ClaudeV1Player(client=cl.FakeClient(), effort="max")
    player.choose_identity("p1", 2)
    assert player.last_turn_meta()["effort"] == "max"


# --- Criterion 9: labels ----------------------------------------------------------


@pytest.mark.parametrize(
    ("spec", "word"),
    [
        ("claude:v1:sonnet:effort=high", "Sonnet"),
        ("claude:v1:effort=max", "Sonnet"),
        ("claude:v1:opus:effort=low:memory", "Opus"),
        ("claude:v1:opus:memory:effort=low:thoughts", "Opus"),
        ("gemini:v1:hydrogen:effort=low:memory", "Hydrogen"),
        ("openai:v1:sol:lessons:effort=xhigh", "Sol"),
        ("openai:v1:effort=minimal", "Sol"),
    ],
)
def test_criterion_9_display_labels_still_show_the_model_word(spec, word):
    identity = naming.Identity("Emperor", "Vale")
    assert naming.identity_label("p2", spec, identity) == f"Emperor Vale [{word}] (P2)"
    assert get_name(spec) == f"Admiral {word} {naming._surname('p1', 42)}"


def get_name(spec: str) -> str:
    return naming.get_player_display_name("p1", spec, 42)
