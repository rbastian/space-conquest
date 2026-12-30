"""scon-h19: the gemini:v1 player (google-genai SDK).

Interface assumed by these tests
--------------------------------
`src/players/gemini_common.py`:

- `resolve_model(model: str) -> str`: `hydrogen` -> `gemini-4-hydrogen`, `neon` ->
  `gemini-4-neon`, `carbon` -> `gemini-4-carbon`, `flash-lite` ->
  `gemini-3.5-flash-lite`, any other non-blank string unchanged; an empty, blank or
  non-string value raises `ValueError`.

`src/players/llm_v1_common.py`:

- `to_gemini_tool(spec: ToolSpec) -> google.genai.types.FunctionDeclaration` with
  `name`, `description` and `parameters_json_schema`.

`src/players/gemini_v1.py`:

- `GeminiV1Player(model="hydrogen", client=None, max_tool_rounds=3, lessons=None)`
  with the public attributes `model` (resolved ID), `plan`, `lessons` and
  `max_tool_rounds`, and the methods `get_orders(obs)`,
  `reset(player_id=None, seed=None)`, `close()`, `usage_stats()` and
  `last_turn_meta()`.
- With no injected client it builds `genai.Client(api_key=...)`, where `Client` is
  looked up on the `google.genai` module when the player is built.
- One tool round is one `client.models.generate_content(model=..., contents=...,
  config=...)` call with keyword arguments only; `config` is a
  `types.GenerateContentConfig`.
- `contents` is a list of `types.Content` (or equivalent dicts). The first item is
  the `user` turn holding `build_user_message(obs, plan)`. Each later round appends
  the model's `candidates[0].content` unchanged and then one `user` content with
  one `function_response` part per function call (or the `FINALIZE_NUDGE` text).
- `FunctionResponse.response` is a dict that is either the parsed JSON of
  `run_tool(...).content`, or holds that content (string or parsed) as one value.

No test calls the network. `ruff` and `ty` (criterion 11) are the gate; `ty check`
also runs inside pytest (tests/test_ty_check_scon_d8i.py).
"""

from __future__ import annotations

import ast
import copy
import json
import re
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Protocol

import pytest
from google import genai
from google.genai import errors, types

from src.env import Controller, arena
from src.learn.lessons import (
    LESSONS_PATH_ENV,
    format_lessons_section,
    lessons_hash,
    render_lessons,
)
from src.players import llm_v1_common as common
from src.players.gemini_common import resolve_model
from src.players.gemini_v1 import GeminiV1Player
from src.players.registry import create_controller as _create_controller
from tests.test_claude_v1_scon_jsn_6 import board, intent, move, plan_payload, sent

ROOT = Path(__file__).resolve().parents[1]
HYDROGEN = "gemini-4-hydrogen"
NEON = "gemini-4-neon"
CARBON = "gemini-4-carbon"
FLASH_LITE = "gemini-3.5-flash-lite"
KEY = "test-key-not-real"
BULLETS = ["Keep enough ships at home to beat the largest visible enemy stack.", "Scout first."]
TOKEN_KEYS = ("input_tokens", "output_tokens", "cached_input_tokens", "reasoning_tokens")


def create_controller(spec: str, seed: int = 0) -> Any:
    """Typed as Any: the tests read attributes that `Controller` does not declare."""
    return _create_controller(spec, seed=seed)


@pytest.fixture(autouse=True)
def no_real_credentials(monkeypatch):
    for name in (
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "GOOGLE_GENAI_USE_VERTEXAI",
        "GOOGLE_GEMINI_BASE_URL",
    ):
        monkeypatch.delenv(name, raising=False)


# --- Fake Gemini client -------------------------------------------------------


def usage(prompt=None, candidates=None, cached=None, thoughts=None):
    return types.GenerateContentResponseUsageMetadata(
        prompt_token_count=prompt,
        candidates_token_count=candidates,
        cached_content_token_count=cached,
        thoughts_token_count=thoughts,
    )


def reply(*parts: types.Part, tokens=None) -> types.GenerateContentResponse:
    return types.GenerateContentResponse(
        candidates=[types.Candidate(content=types.Content(role="model", parts=list(parts)))],
        usage_metadata=tokens,
    )


def call(name: str, args: Any, call_id: str | None = "call_1", signature=None) -> types.Part:
    return types.Part(
        function_call=types.FunctionCall(id=call_id, name=name, args=args),
        thought_signature=signature,
    )


def text(words: str = "Thinking it over.") -> types.Part:
    return types.Part(text=words)


ROUTE_ARGS = {"from_star": "A", "to_star": "C"}
COMBAT_ARGS = {"attacker_ships": 10, "defender_ships": 5}


def route(tokens=None, call_id: str | None = "call_route", signature=b"sig-route"):
    return reply(call("find_route", ROUTE_ARGS, call_id, signature), tokens=tokens)


def combat(tokens=None, call_id: str | None = "call_combat", signature=b"sig-combat"):
    return reply(call("simulate_combat", COMBAT_ARGS, call_id, signature), tokens=tokens)


def finalize(*orders, plan=None, tokens=None, call_id: str | None = "call_final"):
    args = {"orders": list(orders), "plan": plan or plan_payload()}
    return reply(call("finalize_turn", args, call_id), tokens=tokens)


class FakeGemini:
    """Stands in for genai.Client(): replays replies and records requests."""

    def __init__(self, *replies: Any) -> None:
        self.replies = list(replies)
        self.requests: list[dict[str, Any]] = []
        self.models = self
        self.closed = 0

    def generate_content(self, **kwargs: Any) -> Any:
        # Snapshot: the player may keep appending to the same contents list.
        self.requests.append(copy.deepcopy(kwargs))
        item = self.replies.pop(0) if self.replies else finalize()
        if isinstance(item, BaseException):
            raise item
        return item

    def close(self) -> None:
        self.closed += 1


def play(*replies: Any, obs=None, **kwargs) -> tuple[GeminiV1Player, FakeGemini, list]:
    client = FakeGemini(*replies)
    player = GeminiV1Player(client=client, **kwargs)
    return player, client, player.get_orders(obs or board())


def contents(request: dict[str, Any]) -> list[types.Content]:
    return [types.Content.model_validate(item) for item in request["contents"]]


def texts(content: types.Content) -> str:
    return "".join(part.text or "" for part in content.parts or [])


def responses(content: types.Content) -> list[types.FunctionResponse]:
    return [p.function_response for p in content.parts or [] if p.function_response]


def assert_carries(response: types.FunctionResponse, content: str) -> None:
    """The function response holds the shared tool runner's output."""
    parsed = json.loads(content)
    body = response.response
    assert body is not None
    assert body == parsed or any(value in (content, parsed) for value in body.values()), body


def tool_output(name: str, args: dict[str, Any]) -> str:
    result = common.run_tool(board(), name, args, is_last_round=False)
    assert isinstance(result, common.ToolResult)
    return result.content


def system_text(request: dict[str, Any]) -> str:
    config = types.GenerateContentConfig.model_validate(request["config"])
    instruction: Any = config.system_instruction
    if isinstance(instruction, str):
        return instruction
    return texts(types.Content.model_validate(instruction))


class DeclaredTool(Protocol):
    """The v1 player always fills these optional Gemini SDK fields."""

    name: str
    parameters_json_schema: dict[str, Any]


def declarations(request: dict[str, Any]) -> list[DeclaredTool]:
    config = types.GenerateContentConfig.model_validate(request["config"])
    tools: Any = config.tools or []
    result = [decl for tool in tools for decl in tool.function_declarations or []]
    for decl in result:
        assert isinstance(decl.name, str)
        assert isinstance(decl.parameters_json_schema, dict)
    return result


@pytest.fixture
def lessons_file(monkeypatch, tmp_path) -> Path:
    path = tmp_path / "lessons.md"
    path.write_text(render_lessons(BULLETS), encoding="utf-8")
    monkeypatch.setenv(LESSONS_PATH_ENV, str(path))
    return path


def lessons_prompt() -> str:
    return common.SYSTEM_PROMPT + "\n\n" + format_lessons_section(BULLETS)


# --- Criterion 1: registry ----------------------------------------------------


@pytest.mark.parametrize(
    ("spec", "model", "lessons"),
    [
        ("gemini:v1", HYDROGEN, None),
        ("gemini:v1:neon", NEON, None),
        ("gemini:v1:gemini-9-custom", "gemini-9-custom", None),
        ("gemini:v1:lessons", HYDROGEN, BULLETS),
        ("gemini:v1:carbon:lessons", CARBON, BULLETS),
        ("gemini:v1:gemini-9-custom:lessons", "gemini-9-custom", BULLETS),
    ],
)
def test_criterion_1_create_controller_returns_the_gemini_player(
    monkeypatch, lessons_file, spec, model, lessons
):
    monkeypatch.setenv("GEMINI_API_KEY", KEY)

    player = create_controller(spec, seed=7)

    assert isinstance(player, GeminiV1Player)
    assert isinstance(player, Controller)
    assert player.model == model
    assert player.lessons == lessons


@pytest.mark.parametrize(
    "spec",
    [
        "gemini:v1:",
        "gemini:v1:   ",
        "gemini:v1::lessons",
        "gemini",
        "gemini:v0",
        "gemini:v2",
        "gemini:v1x",
    ],
)
def test_criterion_1_unknown_or_empty_spec_is_the_usual_error(monkeypatch, lessons_file, spec):
    monkeypatch.setenv("GEMINI_API_KEY", KEY)

    with pytest.raises(ValueError, match="Unknown controller spec") as excinfo:
        create_controller(spec)

    assert "gemini:v1" in str(excinfo.value).split("Valid specs:")[1]


def test_criterion_1_the_player_is_exported_from_src_players():
    import src.players

    assert src.players.__getattr__("GeminiV1Player") is GeminiV1Player
    assert "GeminiV1Player" in src.players.__all__


def test_criterion_1_the_export_is_lazy():
    code = (
        "import sys, src.players\n"
        "assert 'src.players.gemini_v1' not in sys.modules\n"
        "assert 'google.genai' not in sys.modules\n"
        "src.players.GeminiV1Player\n"
        "assert 'src.players.gemini_v1' in sys.modules\n"
    )

    done = subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=60
    )

    assert done.returncode == 0, done.stderr


# --- Criterion 2: models ------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "model"),
    [
        ("hydrogen", HYDROGEN),
        ("neon", NEON),
        ("carbon", CARBON),
        ("flash-lite", FLASH_LITE),
        (HYDROGEN, HYDROGEN),
        ("some-future-model", "some-future-model"),
    ],
)
def test_criterion_2_aliases_resolve_and_other_strings_pass_through(name, model):
    assert resolve_model(name) == model

    player, client, _ = play(model=name)

    assert player.model == model
    assert client.requests[0]["model"] == model


def test_criterion_2_the_default_model_is_hydrogen():
    _, client, _ = play()

    assert client.requests[0]["model"] == HYDROGEN


@pytest.mark.parametrize("name", ["", "   ", None, 4])
def test_criterion_2_blank_or_non_string_model_is_rejected(name):
    with pytest.raises(ValueError):
        resolve_model(name)


# --- Criterion 3: credentials -------------------------------------------------


@pytest.mark.parametrize("key", [None, "", "  "], ids=["unset", "empty", "blank"])
@pytest.mark.parametrize("google_key", [None, KEY], ids=["no-google-key", "google-key-set"])
def test_criterion_3_missing_gemini_api_key_is_a_value_error(monkeypatch, key, google_key):
    if key is not None:
        monkeypatch.setenv("GEMINI_API_KEY", key)
    if google_key is not None:
        monkeypatch.setenv("GOOGLE_API_KEY", google_key)
    built: list[Any] = []
    monkeypatch.setattr(genai, "Client", lambda *a, **k: built.append(k))

    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        create_controller("gemini:v1")

    assert built == []


def test_criterion_3_the_client_is_built_from_gemini_api_key_only(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    monkeypatch.setenv("GOOGLE_API_KEY", "other-key-not-real")
    built: list[tuple[tuple, dict]] = []
    fake = FakeGemini(finalize(move("A", "C", 4)))

    def build(*args: Any, **kwargs: Any) -> FakeGemini:
        built.append((args, kwargs))
        return fake

    monkeypatch.setattr(genai, "Client", build)

    player = create_controller("gemini:v1")
    orders = player.get_orders(board())

    assert sent(orders) == [("A", "C", 4)]
    ((args, kwargs),) = built
    assert args == ()
    assert kwargs.pop("vertexai", False) is False
    assert kwargs == {"api_key": KEY}

    player.close()
    assert fake.closed == 1


def test_criterion_3_an_injected_client_needs_no_key_and_is_not_closed():
    player, client, _ = play()

    player.close()

    assert client.closed == 0


# --- Criterion 4: tool loop, history and plan ---------------------------------


def test_criterion_4_route_combat_finalize_returns_sanitized_orders():
    player, client, orders = play(route(), combat(), finalize(move("A", "C", 4), move("A", "C", 3)))

    assert sent(orders) == [("A", "C", 7)]  # duplicate pair merged by sanitizing
    assert len(client.requests) == 3
    assert player.usage_stats()["calls"] == 3
    assert player.usage_stats()["errors"] == 0

    first = contents(client.requests[0])
    assert [c.role for c in first] == ["user"]
    assert texts(first[0]) == common.build_user_message(board(), common.Plan())

    last = contents(client.requests[2])
    assert [c.role for c in last] == ["user", "model", "user", "model", "user"]
    (routed,) = responses(last[2])
    assert (routed.name, routed.id) == ("find_route", "call_route")
    assert_carries(routed, tool_output("find_route", ROUTE_ARGS))
    (fought,) = responses(last[4])
    assert (fought.name, fought.id) == ("simulate_combat", "call_combat")
    assert_carries(fought, tool_output("simulate_combat", COMBAT_ARGS))


def test_criterion_4_model_content_is_kept_verbatim_with_thought_signatures():
    first = reply(
        types.Part(text="Let me look.", thought=True, thought_signature=b"sig-thought"),
        call("find_route", ROUTE_ARGS, "c1", b"sig-1"),
    )
    second = combat(call_id="c2", signature=b"sig-2")
    originals = [
        copy.deepcopy(r.candidates[0].content)  # ty: ignore[not-subscriptable]
        for r in (first, second)
    ]

    _, client, _ = play(first, second, finalize())

    one = contents(client.requests[1])
    two = contents(client.requests[2])
    assert one[1] == originals[0]
    assert two[1] == originals[0]
    assert two[3] == originals[1]


def test_criterion_4_every_call_in_one_reply_gets_a_response_with_its_id():
    both = reply(
        call("find_route", ROUTE_ARGS, "c_route", b"sig"),
        call("simulate_combat", COMBAT_ARGS, "c_combat"),
    )

    _, client, _ = play(both, finalize())

    history = contents(client.requests[1])
    assert [c.role for c in history] == ["user", "model", "user"]
    assert [(r.name, r.id) for r in responses(history[2])] == [
        ("find_route", "c_route"),
        ("simulate_combat", "c_combat"),
    ]


def test_criterion_4_a_call_without_an_id_is_answered_without_one():
    player, client, orders = play(route(call_id=None), finalize(move("A", "C", 4)))

    (answer,) = responses(contents(client.requests[1])[-1])
    assert answer.id is None
    assert answer.name == "find_route"
    assert sent(orders) == [("A", "C", 4)]


def test_criterion_4_the_plan_carries_into_the_next_turn():
    plan = plan_payload(
        "take C",
        ["C is defended"],
        [intent("expired next turn", 3), intent("still live", 6)],
    )
    player, client, _ = play(route(), finalize(plan=plan))
    assert player.plan.strategy == "take C"
    assert player.plan.updated_turn == 3
    saved = copy.deepcopy(player.plan)

    player.get_orders(board(turn=4))

    pruned = common.prune_expired_intents(saved, 4)
    assert [i.reason for i in pruned.intents] == ["still live"]
    later = contents(client.requests[-1])  # each turn is a new conversation
    assert [c.role for c in later] == ["user"]
    assert texts(later[0]) == common.build_user_message(board(turn=4), pruned)


def test_criterion_4_reset_clears_the_plan():
    player, _, _ = play(finalize(plan=plan_payload("take C")))

    player.reset("p1", 1)

    assert player.plan == common.Plan()


# --- Criterion 5: hard legality errors and the round budget -------------------


def test_criterion_5_hard_errors_are_returned_and_the_model_retries():
    bad_args = {"orders": [move("A", "C", 99)], "plan": plan_payload("greedy")}
    bad = reply(call("finalize_turn", bad_args, "call_bad", b"sig"))

    player, client, orders = play(bad, finalize(move("A", "C", 10)))

    (answer,) = responses(contents(client.requests[1])[-1])
    assert (answer.name, answer.id) == ("finalize_turn", "call_bad")
    rejected = tool_output("finalize_turn", bad_args)
    assert json.loads(rejected)["status"] == "rejected"
    assert_carries(answer, rejected)
    assert sent(orders) == [("A", "C", 10)]
    assert player.plan.strategy == ""  # the rejected plan is not kept
    assert player.usage_stats()["errors"] == 0


@pytest.mark.parametrize("rounds", [1, 3, 5])
def test_criterion_5_on_the_last_round_legal_orders_are_salvaged(rounds):
    bad = [finalize(move("A", "C", 99)) for _ in range(rounds)]

    _, client, orders = play(*bad, max_tool_rounds=rounds)

    assert sent(orders) == [("A", "C", 10)]
    assert len(client.requests) == rounds


def test_criterion_5_the_default_budget_is_3_rounds():
    player, client, orders = play(*[route() for _ in range(8)])

    assert player.max_tool_rounds == 3
    assert len(client.requests) == 3
    assert orders == []


@pytest.mark.parametrize("rounds", [0, 6])
def test_criterion_5_the_budget_is_limited_to_1_to_5_rounds(rounds):
    with pytest.raises(ValueError):
        GeminiV1Player(client=FakeGemini(), max_tool_rounds=rounds)


# --- Criterion 6: nudge and running out of rounds -----------------------------


def test_criterion_6_a_reply_without_a_function_call_is_nudged():
    wordy = reply(text())

    player, client, orders = play(wordy, finalize(move("A", "C", 4)))

    assert sent(orders) == [("A", "C", 4)]
    history = contents(client.requests[1])
    assert [c.role for c in history] == ["user", "model", "user"]
    assert texts(history[1]) == "Thinking it over."
    assert texts(history[2]) == common.FINALIZE_NUDGE
    assert player.usage_stats()["calls"] == 2
    assert player.usage_stats()["errors"] == 0


def test_criterion_6_only_one_nudge_per_turn(caplog):
    player, client, orders = play(reply(text()), reply(text()), max_tool_rounds=5)

    assert orders == []
    assert len(client.requests) == 2
    assert player.usage_stats()["errors"] == 1
    assert "WARNING" in [record.levelname for record in caplog.records]


def test_criterion_6_no_nudge_when_no_round_is_left():
    player, client, orders = play(reply(text()), max_tool_rounds=1)

    assert orders == []
    assert len(client.requests) == 1
    assert player.usage_stats()["errors"] == 1


@pytest.mark.parametrize("rounds", [1, 3, 5])
def test_criterion_6_running_out_of_rounds_returns_no_orders(rounds):
    player, client, orders = play(*[route() for _ in range(8)], max_tool_rounds=rounds)

    assert orders == []
    assert len(client.requests) == rounds
    assert player.usage_stats()["errors"] == 1


# --- Criterion 7: failures never crash the game -------------------------------


def api_error(kind: type[errors.APIError], code: int) -> errors.APIError:
    return kind(code, {"error": {"code": code, "message": "boom", "status": "FAILED"}})


@pytest.mark.parametrize(
    "error",
    [
        api_error(errors.APIError, 500),
        api_error(errors.ClientError, 429),
        api_error(errors.ServerError, 503),
    ],
    ids=lambda e: type(e).__name__,
)
@pytest.mark.parametrize("earlier", [0, 1], ids=["first-call", "mid-turn"])
def test_criterion_7_an_api_error_returns_no_orders(caplog, error, earlier):
    replies = [route() for _ in range(earlier)]

    player, client, orders = play(*replies, error)

    assert orders == []
    assert len(client.requests) == earlier + 1
    assert player.usage_stats()["errors"] == 1
    assert player.usage_stats()["calls"] == earlier + 1
    assert "WARNING" in [record.levelname for record in caplog.records]
    assert player.plan == common.Plan()

    client.replies.append(finalize(move("A", "C", 4)))
    assert sent(player.get_orders(board(turn=4))) == [("A", "C", 4)]
    assert player.usage_stats()["errors"] == 1


@pytest.mark.parametrize(
    "bad",
    [
        types.GenerateContentResponse(),
        types.GenerateContentResponse(candidates=[]),
        types.GenerateContentResponse(candidates=[types.Candidate()]),
        types.GenerateContentResponse(
            candidates=[types.Candidate(content=types.Content(role="model"))]
        ),
        reply(),
        SimpleNamespace(candidates=None, usage_metadata=None, function_calls=None, text=None),
        reply(call("finalize_turn", None)),
        reply(call("finalize_turn", {"orders": "A to C", "plan": plan_payload()})),
        reply(call("find_route", None)),
        reply(call(None, {})),  # ty: ignore[invalid-argument-type]
    ],
    ids=[
        "no-candidates",
        "empty-candidates",
        "no-content",
        "no-parts",
        "empty-parts",
        "not-a-response",
        "finalize-no-args",
        "finalize-orders-not-a-list",
        "route-no-args",
        "call-without-name",
    ],
)
def test_criterion_7_a_malformed_response_returns_no_orders(caplog, bad):
    player, _, orders = play(bad, max_tool_rounds=1)

    assert orders == []
    assert player.usage_stats()["errors"] == 1
    assert "WARNING" in [record.levelname for record in caplog.records]


# --- Criterion 8: usage -------------------------------------------------------


def test_criterion_8_usage_stats_sums_tokens_across_calls():
    player, client, _ = play(
        route(tokens=usage(100, 10, cached=50, thoughts=4)),
        finalize(tokens=usage(200, 20, cached=150, thoughts=6)),
    )
    client.replies.append(finalize(tokens=usage(1, 2, cached=1, thoughts=1)))
    player.get_orders(board(turn=4))

    assert player.usage_stats() == {
        "truncated": 0,
        "calls": 3,
        "errors": 0,
        "input_tokens": 301,
        "output_tokens": 32,
        "cached_input_tokens": 201,
        "reasoning_tokens": 11,
    }


def test_criterion_8_missing_usage_fields_count_as_zero():
    player, client, orders = play(finalize(move("A", "C", 4), tokens=None))
    assert sent(orders) == [("A", "C", 4)]

    client.replies.append(finalize(tokens=usage(prompt=9)))
    player.get_orders(board(turn=4))
    client.replies.append(finalize(tokens=usage()))
    player.get_orders(board(turn=5))

    assert player.usage_stats() == {
        "truncated": 0,
        "calls": 3,
        "errors": 0,
        "input_tokens": 9,
        "output_tokens": 0,
        "cached_input_tokens": 0,
        "reasoning_tokens": 0,
    }


def test_criterion_8_last_turn_meta_has_the_plan_and_this_turns_tokens(monkeypatch):
    player, client, _ = play(finalize(tokens=usage(100, 10, cached=40, thoughts=5)))
    client.replies += [
        route(tokens=usage(7, 3, cached=2, thoughts=1)),
        finalize(plan=plan_payload("hold"), tokens=usage(5, 2, cached=1, thoughts=1)),
    ]
    ticks = iter([0.0, 0.1, 0.3, 0.4, 0.7, 0.8])
    monkeypatch.setattr(common, "time", SimpleNamespace(monotonic=ticks.__next__))
    player.get_orders(board(turn=4))

    meta = player.last_turn_meta()

    assert meta == {
        "truncated": 0,
        "plan": asdict(player.plan),
        "input_tokens": 12,
        "output_tokens": 5,
        "cached_input_tokens": 3,
        "reasoning_tokens": 2,
        "turn_seconds": 0.8,
        "calls": 2,
        "tool_calls": {"find_route": 1, "finalize_turn": 1},
        "call_usage": [
            {
                "seconds": 0.2,
                "input_tokens": 7,
                "output_tokens": 3,
                "cached_input_tokens": 2,
                "reasoning_tokens": 1,
            },
            {
                "seconds": 0.3,
                "input_tokens": 5,
                "output_tokens": 2,
                "cached_input_tokens": 1,
                "reasoning_tokens": 1,
            },
        ],
    }
    assert meta["plan"]["strategy"] == "hold"


def test_criterion_8_the_arena_prints_the_usage_line(monkeypatch, capsys):
    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    clients: list[FakeGemini] = []

    class Endless(FakeGemini):
        def generate_content(self, **kwargs: Any) -> Any:
            first = not self.requests  # the pre-game choose_identity request (scon-hb2)
            self.requests.append(kwargs)
            tokens = usage(100, 10, cached=40, thoughts=5)
            if first:
                return reply(
                    call("choose_identity", {"title": "Emperor", "name": "Vale"}), tokens=tokens
                )
            return finalize(tokens=tokens)

    def build(*_args: Any, **_kwargs: Any) -> FakeGemini:
        clients.append(Endless())
        return clients[-1]

    monkeypatch.setattr(genai, "Client", build)

    code = arena.main(
        ["--a", "gemini:v1", "--b", "bot:passive", "--num-seeds", "1", "--max-turns", "3"]
    )

    assert code == 0
    calls = sum(len(c.requests) for c in clients)
    assert calls > 0
    (line,) = [row for row in capsys.readouterr().out.splitlines() if row.startswith("Usage A:")]
    found = dict(re.findall(r"(\w+)=(\d+)", line))
    assert {key: int(value) for key, value in found.items()} == {
        "truncated": 0,
        "calls": calls,
        "errors": 0,
        **dict(zip(TOKEN_KEYS, (100 * calls, 10 * calls, 40 * calls, 5 * calls))),
    }


# --- Criterion 9: lessons -----------------------------------------------------


def test_criterion_9_a_lessons_seat_sends_and_reports_the_lessons(monkeypatch, lessons_file):
    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    client = FakeGemini(route(), finalize(plan=plan_payload("hold")))
    monkeypatch.setattr(genai, "Client", lambda *a, **k: client)
    player = create_controller("gemini:v1:lessons")

    player.get_orders(board())

    assert [system_text(r) for r in client.requests] == [lessons_prompt()] * 2
    assert player.last_turn_meta()["lessons_hash"] == lessons_hash(BULLETS)

    player.reset("p1", 1)
    assert player.plan == common.Plan()
    assert player.lessons == BULLETS
    player.get_orders(board())
    assert system_text(client.requests[-1]) == lessons_prompt()
    assert player.last_turn_meta()["lessons_hash"] == lessons_hash(BULLETS)


def test_criterion_9_a_plain_seat_has_no_lessons(monkeypatch, lessons_file):
    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    client = FakeGemini()
    monkeypatch.setattr(genai, "Client", lambda *a, **k: client)
    player = create_controller("gemini:v1")

    player.get_orders(board())

    assert system_text(client.requests[0]) == common.SYSTEM_PROMPT
    assert "lessons_hash" not in player.last_turn_meta()


def test_criterion_9_an_empty_lessons_list_is_still_a_lessons_seat():
    player, client, _ = play(lessons=[])

    assert system_text(client.requests[0]) == common.SYSTEM_PROMPT
    assert player.last_turn_meta()["lessons_hash"] == lessons_hash([])


# --- Criterion 10: shared prompt and tools ------------------------------------


@pytest.mark.parametrize("spec", common.TOOL_SPECS, ids=lambda s: s.name)
def test_criterion_10_to_gemini_tool_builds_a_function_declaration(spec):
    convert: Any = getattr(common, "to_gemini_tool")

    assert convert(spec) == types.FunctionDeclaration(
        name=spec.name, description=spec.description, parameters_json_schema=spec.schema
    )


def test_criterion_10_the_shared_prompt_and_tool_schemas_are_sent():
    _, client, _ = play(route(), finalize())

    for request in client.requests:
        assert system_text(request) == common.SYSTEM_PROMPT
        assert declarations(request) == [
            types.FunctionDeclaration(
                name=spec.name,
                description=spec.description,
                parameters_json_schema=spec.schema,
            )
            for spec in common.TOOL_SPECS
        ]


def test_criterion_10_the_player_holds_no_copy_of_prompt_or_schemas():
    source = (ROOT / "src" / "players" / "gemini_v1.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    strings = [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]
    imported = [node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)]

    assert "llm_v1_common" in [(module or "").split(".")[-1] for module in imported]
    assert not [s for s in strings if "You are playing Space Conquest" in s]
    assert "properties" not in strings
    descriptions = {spec.description for spec in common.TOOL_SPECS}
    assert not descriptions & set(strings)


# --- Criterion 11: dependency -------------------------------------------------


def test_criterion_11_google_genai_is_a_project_dependency():
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r"^dependencies = \[(.*?)^\]", pyproject, re.M | re.S)
    assert match
    assert re.search(r'"google-genai\b', match.group(1))

    assert re.search(r'^name = "google-genai"$', (ROOT / "uv.lock").read_text("utf-8"), re.M)
