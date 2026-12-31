"""scon-6sd: :effort=none turns reasoning off (Claude per model, Gemini budget 0, OpenAI none).

Interface assumed by these tests
--------------------------------
- `:effort=none` is parsed by `create_controller` like other levels; `player.effort == "none"`.
- `src/players/claude_common.py` has `THINKING_OFF_MODE: dict[str, str]` mapping
  "claude-sonnet-5-5" -> "between_tools" and "claude-haiku-4-5" -> "disabled" (exactly these two).
- An unsupported Claude model raises ValueError at spec parse, message contains the resolved
  model id (e.g. "claude-opus-5-5") and the words "cannot turn thinking off".
- Gemini rejecting budget 0 (a 400 APIError from generate_content) makes `get_orders` raise an
  exception (not swallowed into empty orders) whose message contains the model id and
  "cannot turn thinking off"; exactly one request is made (no retry).
- The existing scon-kdn test that expected `openai:v1:effort=none` to be rejected was removed
  from tests/test_effort_scon_kdn.py (it contradicts this bead); the other tests there are unchanged.
"""

from __future__ import annotations

import itertools
from typing import Any

import pytest
from google.genai import errors, types

from src.players import claude_common
from src.players.claude_v1 import DEFAULT_MAX_TOKENS, ClaudeV1Player
from src.players.gemini_v1 import GeminiV1Player
from src.players.openai_v1 import OpenAIV1Player
from src.players.registry import create_controller
from tests import test_claude_v1_scon_jsn_6 as cl
from tests import test_gemini_v1_scon_h19 as ge
from tests import test_openai_v1_scon_6j7 as oa


@pytest.fixture(autouse=True)
def keys(monkeypatch):
    for name in ("ANTHROPIC_AUTH_TOKEN", "GOOGLE_API_KEY", "OPENAI_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-real")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-real")


# --- Criterion 1: parsing ---------------------------------------------------------

ACCEPTED = [
    "claude:v1:sonnet",
    "claude:v1:haiku",
    "claude:v1",
    "claude:v1:claude-sonnet-5-5",
    "gemini:v1",
    "gemini:v1:hydrogen",
    "openai:v1",
    "openai:v1:sol",
]


def test_table_has_exactly_the_two_claude_entries():
    assert claude_common.THINKING_OFF_MODE == {
        "claude-sonnet-5-5": "between_tools",
        "claude-haiku-4-5": "disabled",
    }


@pytest.mark.parametrize("base", ACCEPTED)
def test_criterion_1_none_parses_with_any_suffix_order(base):
    others = ["memory", "lessons", "thoughts"]
    for count in range(0, 4):
        for chosen in itertools.combinations(others, count):
            for order in itertools.permutations([*chosen, "effort=none"]):
                spec = ":".join([base, *order])
                player: Any = create_controller(spec)
                assert player.effort == "none", spec
                assert player.memory == ("memory" in chosen), spec
                assert player.thoughts == ("thoughts" in chosen), spec
                assert (player.lessons is not None) == ("lessons" in chosen), spec


@pytest.mark.parametrize("prefix", ["claude:v1:sonnet", "gemini:v1", "openai:v1"])
def test_criterion_1_none_once_per_spec(prefix):
    for spec in (f"{prefix}:effort=none:effort=none", f"{prefix}:effort=none:effort=low"):
        with pytest.raises(ValueError):
            create_controller(spec)


# --- Criterion 2: rejections ------------------------------------------------------


@pytest.mark.parametrize(
    ("spec", "model"),
    [
        ("claude:v1:opus:effort=none", "claude-opus-5-5"),
        ("claude:v1:claude-opus-5-5:effort=none:memory", "claude-opus-5-5"),
        ("claude:v1:claude-unknown-9:effort=none", "claude-unknown-9"),
    ],
)
def test_criterion_2_claude_model_missing_from_table_is_rejected(spec, model):
    with pytest.raises(ValueError) as caught:
        create_controller(spec)
    assert model in str(caught.value)
    assert "cannot turn thinking off" in str(caught.value)


def test_criterion_2_opus_still_accepts_other_levels():
    player = create_controller("claude:v1:opus:effort=high")
    assert isinstance(player, ClaudeV1Player)
    assert player.effort == "high"


@pytest.mark.parametrize(
    "spec",
    [
        "claude:v0:effort=none",
        "claude:v0:sonnet:effort=none",
        "bot:greedy:effort=none",
        "bot:passive:effort=none",
    ],
)
def test_criterion_2_none_on_claude_v0_or_bot_is_rejected(spec):
    with pytest.raises(ValueError):
        create_controller(spec)


# --- Criterion 3: requests --------------------------------------------------------


def claude_play(*replies, **kwargs):
    client = cl.FakeClient(*replies)
    player = ClaudeV1Player(client=client, **kwargs)
    player.get_orders(cl.board())
    return player, client


def test_criterion_3_sonnet_every_call_sends_between_tools():
    replies = [cl.route_call(), cl.route_call(), cl.finalize()]
    _, client = claude_play(*replies, model="sonnet", effort="none", max_tool_rounds=3)
    assert len(client.requests) == 3
    for request in client.requests:
        assert request["thinking"] == {"type": "between_tools"}
        assert request["output_config"] == {"effort": "low"}
        assert request["max_tokens"] == DEFAULT_MAX_TOKENS == 2048


def test_criterion_3_sonnet_thoughts_adds_no_display_field():
    _, client = claude_play(model="sonnet", effort="none", thoughts=True)
    assert client.requests[0]["thinking"] == {"type": "between_tools"}


def test_criterion_3_haiku_every_call_sends_disabled():
    replies = [cl.route_call(), cl.route_call(), cl.finalize()]
    _, client = claude_play(*replies, model="haiku", effort="none", max_tool_rounds=3)
    assert len(client.requests) == 3
    for request in client.requests:
        assert request["thinking"] == {"type": "disabled"}
        assert "output_config" not in request
        assert request["max_tokens"] == 2048


def gemini_play(*replies, **kwargs):
    client = ge.FakeGemini(*replies)
    player = GeminiV1Player(client=client, **kwargs)
    player.get_orders(ge.board())
    return player, client


@pytest.mark.parametrize("thoughts", [False, True])
def test_criterion_3_gemini_every_call_sends_budget_zero(thoughts):
    _, client = gemini_play(ge.route(), ge.route(), ge.finalize(), effort="none", thoughts=thoughts)
    assert len(client.requests) == 3
    for request in client.requests:
        thinking = request["config"].thinking_config
        assert thinking.thinking_budget == 0
        assert thinking.thinking_level is None
        assert not thinking.include_thoughts


@pytest.mark.parametrize("thoughts", [False, True])
def test_criterion_3_openai_every_call_sends_reasoning_none(thoughts):
    client = oa.FakeOpenAI(oa.route(), oa.route(rid="r2", call_id="c2"), oa.finalize())
    OpenAIV1Player(client=client, effort="none", thoughts=thoughts).get_orders(oa.board())
    assert len(client.requests) == 3
    for request in client.requests:
        assert request["reasoning"] == {"effort": "none"}


# --- Criterion 4: naming request --------------------------------------------------


def test_criterion_4_claude_sonnet_naming_request():
    client = cl.FakeClient()
    ClaudeV1Player(client=client, model="sonnet", effort="none").choose_identity("p1", 2)
    (request,) = client.requests
    assert request["thinking"] == {"type": "between_tools"}
    assert request["output_config"] == {"effort": "low"}
    assert request["max_tokens"] == 2048


def test_criterion_4_claude_haiku_naming_request():
    client = cl.FakeClient()
    ClaudeV1Player(client=client, model="haiku", effort="none").choose_identity("p1", 2)
    (request,) = client.requests
    assert request["thinking"] == {"type": "disabled"}
    assert "output_config" not in request
    assert request["max_tokens"] == 2048


def test_criterion_4_gemini_naming_request():
    client = ge.FakeGemini()
    GeminiV1Player(client=client, effort="none").choose_identity("p1", 2)
    (request,) = client.requests
    assert request["config"].thinking_config.thinking_budget == 0
    assert request["config"].thinking_config.thinking_level is None


def test_criterion_4_openai_naming_request():
    client = oa.FakeOpenAI()
    OpenAIV1Player(client=client, effort="none").choose_identity("p1", 2)
    (request,) = client.requests
    assert request["reasoning"] == {"effort": "none"}


# --- Criterion 5: Gemini rejects budget 0 -----------------------------------------


@pytest.mark.parametrize("kind", [errors.ClientError, errors.APIError])
def test_criterion_5_gemini_rejection_names_the_model_and_does_not_retry(kind):
    rejection = kind(
        400, {"error": {"code": 400, "message": "budget 0 invalid", "status": "INVALID_ARGUMENT"}}
    )
    client = ge.FakeGemini(rejection, ge.finalize())
    player = GeminiV1Player(client=client, effort="none")
    with pytest.raises(Exception) as caught:  # noqa: PT011
        player.get_orders(ge.board())
    assert player.model in str(caught.value)
    assert "cannot turn thinking off" in str(caught.value)
    assert len(client.requests) == 1


# --- Criterion 6: meta and unchanged requests -------------------------------------


def test_criterion_6_meta_records_none():
    claude, _ = claude_play(model="sonnet", effort="none")
    haiku, _ = claude_play(model="haiku", effort="none")
    gem, _ = gemini_play(effort="none")
    client = oa.FakeOpenAI(oa.finalize())
    openai = OpenAIV1Player(client=client, effort="none")
    openai.get_orders(oa.board())
    for player in (claude, haiku, gem, openai):
        assert player.last_turn_meta()["effort"] == "none"


def test_criterion_6_naming_meta_records_none():
    player = ClaudeV1Player(client=cl.FakeClient(), model="haiku", effort="none")
    player.choose_identity("p1", 2)
    assert player.last_turn_meta()["effort"] == "none"


def test_criterion_6_other_levels_and_no_effort_unchanged():
    _, client = claude_play(model="haiku", effort="low")
    assert client.requests[0]["output_config"] == {"effort": "low"}
    assert client.requests[0]["max_tokens"] == 16000
    assert "thinking" not in client.requests[0]
    _, client = claude_play(model="haiku")
    assert "thinking" not in client.requests[0]
    assert "output_config" not in client.requests[0]
    _, client = gemini_play(effort="low")
    assert client.requests[0]["config"].thinking_config.thinking_budget is None
    assert client.requests[0]["config"].thinking_config.thinking_level == types.ThinkingLevel.LOW
