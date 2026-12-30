"""scon-6j7: the openai:v1 player (OpenAI Responses API).

Interface assumed by these tests
--------------------------------
`src/players/openai_common.py`:

- `resolve_model(model: str) -> str`: `sol` -> `gpt-6.2-sol`, `astra` ->
  `gpt-6.3-astra`, any other string unchanged; an empty or blank string raises
  `ValueError` (as `claude_common.resolve_model`).

`src/players/openai_v1.py`:

- `OpenAIV1Player(model="sol", client=None, max_tool_rounds=3)`, with the same
  round budget as `ClaudeV1Player` (default 3, allowed 1..5), the public
  attributes `model: str` (resolved ID) and `plan: Plan`, and the methods
  `get_orders(obs)`, `reset(player_id=None, seed=None)`, `usage_stats()` and
  `last_turn_meta()` (`{"plan": ..., <this turn's *_tokens totals>}`).
- With no injected client the player needs a non-blank `OPENAI_API_KEY`
  (else `ValueError` naming it) and builds `openai.OpenAI(...)`, looked up on the
  `openai` module when the player is built.
- One tool round is one `client.responses.create(...)` call with keyword
  arguments only (no streaming).
- The system prompt goes in `instructions=` or as a `system`/`developer` input
  item. The per-turn message is a `user` input item (or a plain string `input`).
- Conversation state may be kept either way: by `previous_response_id`, or by
  resending the whole `input` including every item of the earlier replies.
- `function_call.arguments` is a JSON string; each call is answered with
  `{"type": "function_call_output", "call_id", "output"}`.

No test calls the network. `ruff` and `ty` (criterion 9) are the gate; `ty check`
also runs inside pytest (tests/test_ty_check_scon_d8i.py).
"""

from __future__ import annotations

import ast
import copy
import json
import re
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import openai
import pytest
from openai.types.responses import (
    Response,
    ResponseFunctionToolCall,
    ResponseOutputMessage,
    ResponseOutputText,
    ResponseReasoningItem,
    ResponseUsage,
)

from src.env import Controller, arena
from src.players import llm_v1_common as common
from src.players.claude_v1 import ClaudeV1Player
from src.players.openai_common import resolve_model
from src.players.openai_v1 import OpenAIV1Player
from src.players.registry import create_controller
from tests.test_claude_v1_scon_jsn_6 import board, intent, move, plan_payload, sent

ROOT = Path(__file__).resolve().parents[1]
SOL = "gpt-6.2-sol"
ASTRA = "gpt-6.3-astra"
KEY = "test-key-not-real"


@pytest.fixture(autouse=True)
def no_real_credentials(monkeypatch):
    for name in ("OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_ORG_ID", "OPENAI_PROJECT_ID"):
        monkeypatch.delenv(name, raising=False)


# --- Fake OpenAI client -------------------------------------------------------


def usage(input_tokens=0, output_tokens=0, cached=0, reasoning=0) -> ResponseUsage:
    return ResponseUsage.model_construct(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=input_tokens + output_tokens,
        input_tokens_details=SimpleNamespace(cached_tokens=cached, cache_write_tokens=0),
        output_tokens_details=SimpleNamespace(reasoning_tokens=reasoning),
    )


def reply(*items: Any, tokens: ResponseUsage | None = None, rid: str = "resp_1") -> Response:
    return Response.model_construct(
        id=rid,
        object="response",
        model=SOL,
        status="completed",
        error=None,
        incomplete_details=None,
        output=list(items),
        usage=tokens or usage(),
    )


def call(name: str, payload: Any, call_id: str = "call_1") -> ResponseFunctionToolCall:
    """A function_call item; a `str` payload is sent as the raw arguments text."""
    return ResponseFunctionToolCall(
        type="function_call",
        id=f"fc_{call_id}",
        call_id=call_id,
        name=name,
        arguments=payload if isinstance(payload, str) else json.dumps(payload),
        status="completed",
    )


def text(words: str = "Thinking it over.") -> ResponseOutputMessage:
    return ResponseOutputMessage(
        type="message",
        id="msg_1",
        role="assistant",
        status="completed",
        content=[ResponseOutputText(type="output_text", text=words, annotations=[])],
    )


def reasoning(item_id: str = "rs_1") -> ResponseReasoningItem:
    return ResponseReasoningItem(type="reasoning", id=item_id, summary=[])


def route(tokens=None, rid="resp_route", call_id="call_route") -> Response:
    payload = {"from_star": "A", "to_star": "C"}
    return reply(call("find_route", payload, call_id), tokens=tokens, rid=rid)


def combat(tokens=None, rid="resp_combat", call_id="call_combat") -> Response:
    payload = {"attacker_ships": 10, "defender_ships": 5}
    return reply(call("simulate_combat", payload, call_id), tokens=tokens, rid=rid)


def finalize(*orders, plan=None, tokens=None, rid="resp_final", call_id="call_final") -> Response:
    payload = {"orders": list(orders), "plan": plan or plan_payload()}
    return reply(call("finalize_turn", payload, call_id), tokens=tokens, rid=rid)


class FakeOpenAI:
    """Stands in for openai.OpenAI(): replays replies and records requests."""

    def __init__(self, *replies: Any) -> None:
        self.replies = list(replies)
        self.requests: list[dict[str, Any]] = []
        self.responses = self

    def create(self, **kwargs: Any) -> Any:
        # Snapshot: the player may keep appending to the same input list.
        self.requests.append(copy.deepcopy(kwargs))
        item = self.replies.pop(0) if self.replies else finalize()
        if isinstance(item, BaseException):
            raise item
        return item


def play(*replies: Any, obs=None, **kwargs) -> tuple[OpenAIV1Player, FakeOpenAI, list]:
    client = FakeOpenAI(*replies)
    player = OpenAIV1Player(client=client, **kwargs)
    return player, client, player.get_orders(obs or board())


def as_dict(item: Any) -> dict[str, Any]:
    return item if isinstance(item, dict) else item.model_dump()


def items(request: dict[str, Any]) -> list[dict[str, Any]]:
    data = request["input"]
    if isinstance(data, str):
        return [{"role": "user", "content": data}]
    return [as_dict(item) for item in data]


def content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    return "\n".join(as_dict(block)["text"] for block in content)


def user_texts(request: dict[str, Any]) -> list[str]:
    return [content_text(i["content"]) for i in items(request) if i.get("role") == "user"]


def outputs(request: dict[str, Any]) -> dict[str, str]:
    """Map call_id to output text for the function_call_output items of `request`."""
    return {
        i["call_id"]: i["output"] for i in items(request) if i.get("type") == "function_call_output"
    }


def expected_result(name: str, payload: dict[str, Any]) -> str:
    result = common.run_tool(board(), name, payload, is_last_round=False)
    assert isinstance(result, common.ToolResult)
    return result.content


# --- Criterion 1: registry ----------------------------------------------------


@pytest.mark.parametrize(
    ("spec", "model"),
    [
        ("openai:v1", SOL),
        ("openai:v1:sol", SOL),
        ("openai:v1:astra", ASTRA),
        ("openai:v1:gpt-6.2-astra", "gpt-6.2-astra"),
    ],
)
def test_criterion_1_create_controller_returns_the_openai_player(monkeypatch, spec, model):
    monkeypatch.setenv("OPENAI_API_KEY", KEY)

    player = create_controller(spec, seed=7)

    assert isinstance(player, OpenAIV1Player)
    assert isinstance(player, Controller)
    assert player.model == model


@pytest.mark.parametrize(
    "spec",
    ["openai:v1:", "openai:v1:   ", "openai", "openai:v0", "openai:v2", "openai:v1x"],
)
def test_criterion_1_unknown_or_empty_spec_is_the_usual_error(monkeypatch, spec):
    monkeypatch.setenv("OPENAI_API_KEY", KEY)

    with pytest.raises(ValueError, match="Unknown controller spec") as excinfo:
        create_controller(spec)

    assert "openai:v1" in str(excinfo.value).split("Valid specs:")[1]


@pytest.mark.parametrize("key", [None, "", "  "], ids=["unset", "empty", "blank"])
def test_criterion_1_missing_api_key_is_a_value_error(monkeypatch, key):
    if key is not None:
        monkeypatch.setenv("OPENAI_API_KEY", key)

    with pytest.raises(ValueError, match="OPENAI_API_KEY"):
        create_controller("openai:v1")


def test_criterion_1_client_is_the_official_sdk_without_a_custom_base_url(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    built: list[dict[str, Any]] = []
    fake = FakeOpenAI(finalize(move("A", "C", 4)))

    def build(*args: Any, **kwargs: Any) -> FakeOpenAI:
        built.append(kwargs)
        return fake

    monkeypatch.setattr(openai, "OpenAI", build)

    orders = create_controller("openai:v1").get_orders(board())

    assert sent(orders) == [("A", "C", 4)]
    assert len(built) == 1
    assert built[0].get("base_url") in (None, "https://api.openai.com/v1")
    assert built[0].get("api_key") in (None, KEY)


# --- Criterion 2: models ------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "model"),
    [
        ("sol", SOL),
        ("astra", ASTRA),
        ("gpt-6.2-astra", "gpt-6.2-astra"),
        (SOL, SOL),
        ("some-future-model", "some-future-model"),
    ],
)
def test_criterion_2_aliases_resolve_and_other_strings_pass_through(name, model):
    assert resolve_model(name) == model

    _, client, _ = play(model=name)

    assert client.requests[0]["model"] == model


def test_criterion_2_the_default_model_is_sol():
    _, client, _ = play()

    assert client.requests[0]["model"] == SOL


@pytest.mark.parametrize("name", ["", "   "])
def test_criterion_2_an_empty_model_name_is_rejected(name):
    with pytest.raises(ValueError):
        resolve_model(name)


# --- Criterion 3: tool loop and plan ------------------------------------------


def test_criterion_3_route_combat_finalize_returns_sanitized_orders():
    player, client, orders = play(route(), combat(), finalize(move("A", "C", 4), move("A", "C", 3)))

    assert sent(orders) == [("A", "C", 7)]  # duplicate pair merged by sanitizing
    assert len(client.requests) == 3
    assert outputs(client.requests[1])["call_route"] == expected_result(
        "find_route", {"from_star": "A", "to_star": "C"}
    )
    assert outputs(client.requests[2])["call_combat"] == expected_result(
        "simulate_combat", {"attacker_ships": 10, "defender_ships": 5}
    )
    assert player.usage_stats()["calls"] == 3
    assert player.usage_stats()["errors"] == 0


def test_criterion_3_earlier_reply_items_stay_in_the_conversation():
    first = reply(
        reasoning(), call("find_route", {"from_star": "A", "to_star": "C"}, "c1"), rid="resp_a"
    )
    second = combat(rid="resp_b", call_id="c2")

    _, client, _ = play(first, second, finalize())

    for index, previous in ((1, "resp_a"), (2, "resp_b")):
        request = client.requests[index]
        if request.get("previous_response_id"):
            assert request["previous_response_id"] == previous
            continue
        history = items(request)
        ids = [i.get("id") for i in history]
        calls = [i.get("call_id") for i in history if i.get("type") == "function_call"]
        assert "rs_1" in ids, "a reasoning item must be sent back with its function call"
        assert calls == ["c1", "c2"][:index]
        assert user_texts(request)[0] == common.build_user_message(board(), common.Plan())


def test_criterion_3_every_call_in_one_reply_gets_an_output():
    both = reply(
        call("find_route", {"from_star": "A", "to_star": "C"}, "c_route"),
        call("simulate_combat", {"attacker_ships": 10, "defender_ships": 5}, "c_combat"),
    )

    _, client, _ = play(both, finalize())

    assert set(outputs(client.requests[1])) == {"c_route", "c_combat"}


def test_criterion_3_the_plan_carries_into_the_next_turn():
    plan = plan_payload(
        "take C",
        ["C is defended"],
        [intent("expired next turn", 3), intent("still live", 6)],
    )
    player, client, _ = play(finalize(plan=plan))
    assert player.plan.strategy == "take C"
    assert player.plan.updated_turn == 3
    saved = copy.deepcopy(player.plan)

    player.get_orders(board(turn=4))

    later = client.requests[-1]
    assert not later.get("previous_response_id")  # each turn is a new conversation
    pruned = common.prune_expired_intents(saved, 4)
    assert [i.reason for i in pruned.intents] == ["still live"]
    assert user_texts(later) == [common.build_user_message(board(turn=4), pruned)]


def test_criterion_3_reset_clears_the_plan():
    player, _, _ = play(finalize(plan=plan_payload("take C")))

    player.reset("p1", 1)

    assert player.plan == common.Plan()


def test_criterion_3_last_turn_meta_has_the_plan_and_this_turns_tokens():
    player, client, _ = play(finalize(tokens=usage(100, 10, cached=40, reasoning=5)))
    client.replies.append(
        finalize(plan=plan_payload("hold"), tokens=usage(7, 3, cached=2, reasoning=1))
    )
    player.get_orders(board(turn=4))

    meta = player.last_turn_meta()

    assert meta["plan"] == asdict(player.plan)
    assert meta["plan"]["strategy"] == "hold"
    assert meta["input_tokens"] == 7
    assert meta["output_tokens"] == 3
    assert meta["cached_input_tokens"] == 2
    assert meta["reasoning_tokens"] == 1


# --- Criterion 4: hard legality errors ----------------------------------------


def test_criterion_4_hard_errors_are_returned_and_the_model_retries():
    bad = finalize(move("A", "C", 99), plan=plan_payload("greedy"), call_id="call_bad")

    player, client, orders = play(bad, finalize(move("A", "C", 10)))

    rejected = json.loads(outputs(client.requests[1])["call_bad"])
    assert rejected["status"] == "rejected"
    assert rejected["errors"]
    assert sent(orders) == [("A", "C", 10)]
    assert player.plan.strategy == ""  # the rejected plan is not kept
    assert player.usage_stats()["errors"] == 0


def test_criterion_4_on_the_last_round_legal_orders_are_salvaged():
    _, client, orders = play(finalize(move("A", "C", 99)), max_tool_rounds=1)

    assert sent(orders) == [("A", "C", 10)]
    assert len(client.requests) == 1


# --- Criterion 5: nudge and round budget --------------------------------------


def test_criterion_5_a_reply_without_a_tool_call_is_nudged():
    player, client, orders = play(reply(text()), finalize(move("A", "C", 4)))

    assert sent(orders) == [("A", "C", 4)]
    assert "finalize_turn" in user_texts(client.requests[1])[-1]
    assert player.usage_stats()["calls"] == 2
    assert player.usage_stats()["errors"] == 0


def test_criterion_5_only_one_nudge_per_turn(caplog):
    player, client, orders = play(reply(text()), reply(text()), max_tool_rounds=5)

    assert orders == []
    assert len(client.requests) == 2
    assert player.usage_stats()["errors"] == 1
    assert "WARNING" in [record.levelname for record in caplog.records]


def test_criterion_5_no_nudge_when_no_round_is_left():
    player, client, orders = play(reply(text()), max_tool_rounds=1)

    assert orders == []
    assert len(client.requests) == 1
    assert player.usage_stats()["errors"] == 1


@pytest.mark.parametrize("rounds", [1, 3, 5])
def test_criterion_5_running_out_of_rounds_returns_no_orders(rounds):
    player, client, orders = play(*[route() for _ in range(8)], max_tool_rounds=rounds)

    assert orders == []
    assert len(client.requests) == rounds
    assert player.usage_stats()["errors"] == 1


def test_criterion_5_the_default_budget_is_that_of_claude_v1():
    player, client, _ = play(*[route() for _ in range(8)])

    claude = ClaudeV1Player(client=object())
    assert player.max_tool_rounds == claude.max_tool_rounds
    assert len(client.requests) == claude.max_tool_rounds


@pytest.mark.parametrize("rounds", [0, 6])
def test_criterion_5_the_budget_is_limited_to_1_to_5_rounds(rounds):
    with pytest.raises(ValueError):
        OpenAIV1Player(client=FakeOpenAI(), max_tool_rounds=rounds)


# --- Criterion 6: failures never crash the game -------------------------------


def api_errors() -> list[openai.APIError]:
    return [
        openai.APIError("boom", request=MagicMock(), body=None),
        openai.APIConnectionError(request=MagicMock()),
        openai.RateLimitError("slow down", response=MagicMock(status_code=429), body=None),
    ]


@pytest.mark.parametrize("error", api_errors(), ids=lambda e: type(e).__name__)
@pytest.mark.parametrize("earlier", [0, 1], ids=["first-call", "mid-turn"])
def test_criterion_6_an_api_error_returns_no_orders(caplog, error, earlier):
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
        SimpleNamespace(id="resp_x", output=None, usage=None, status="completed", error=None),
        reply(),
        reply(call("finalize_turn", "{not json")),
        reply(call("find_route", "{not json")),
    ],
    ids=["no-output-list", "empty-output", "bad-finalize-json", "bad-route-json"],
)
def test_criterion_6_a_malformed_response_returns_no_orders(caplog, bad):
    player, _, orders = play(bad, max_tool_rounds=1)

    assert orders == []
    assert player.usage_stats()["errors"] == 1
    assert "WARNING" in [record.levelname for record in caplog.records]


# --- Criterion 7: usage -------------------------------------------------------


def test_criterion_7_usage_stats_sums_tokens_across_calls():
    player, client, _ = play(
        route(tokens=usage(100, 10, cached=50, reasoning=4)),
        finalize(tokens=usage(200, 20, cached=150, reasoning=6)),
    )
    client.replies.append(finalize(tokens=usage(1, 2, cached=1, reasoning=1)))
    player.get_orders(board(turn=4))

    stats = player.usage_stats()

    assert stats == {
        "truncated": 0,
        "calls": 3,
        "errors": 0,
        "input_tokens": 301,
        "output_tokens": 32,
        "cached_input_tokens": 201,
        "reasoning_tokens": 11,
    }


def test_criterion_7_a_reply_without_usage_or_details_is_accepted():
    no_usage = finalize(move("A", "C", 4))
    no_usage.usage = None
    player, client, orders = play(no_usage)
    assert sent(orders) == [("A", "C", 4)]

    bare = finalize()
    bare.usage = ResponseUsage.model_construct(
        input_tokens=9, output_tokens=2, input_tokens_details=None, output_tokens_details=None
    )
    client.replies.append(bare)
    player.get_orders(board(turn=4))

    stats = player.usage_stats()
    assert (stats["input_tokens"], stats["output_tokens"], stats["errors"]) == (9, 2, 0)
    assert stats.get("cached_input_tokens", 0) == 0
    assert stats.get("reasoning_tokens", 0) == 0


def test_criterion_7_the_arena_prints_the_usage_line(monkeypatch, capsys):
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    clients: list[FakeOpenAI] = []

    class Endless(FakeOpenAI):
        def create(self, **kwargs: Any) -> Any:
            first = not self.requests  # the pre-game choose_identity request (scon-hb2)
            self.requests.append(kwargs)
            tokens = usage(100, 10, cached=40, reasoning=5)
            if first:
                return reply(
                    call("choose_identity", {"title": "Emperor", "name": "Vale"}), tokens=tokens
                )
            return finalize(tokens=tokens)

    def build(*_args: Any, **_kwargs: Any) -> FakeOpenAI:
        clients.append(Endless())
        return clients[-1]

    monkeypatch.setattr(openai, "OpenAI", build)

    code = arena.main(
        ["--a", "openai:v1", "--b", "bot:passive", "--num-seeds", "1", "--max-turns", "3"]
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
        "input_tokens": 100 * calls,
        "output_tokens": 10 * calls,
        "cached_input_tokens": 40 * calls,
        "reasoning_tokens": 5 * calls,
    }


# --- Criterion 8: shared prompt and tools -------------------------------------


def test_criterion_8_the_shared_prompt_and_tool_schemas_are_sent():
    _, client, _ = play(route(), finalize())

    for request in client.requests:
        system = [request["instructions"]] if request.get("instructions") else []
        system += [
            content_text(i["content"])
            for i in items(request)
            if i.get("role") in ("system", "developer")
        ]
        # With previous_response_id, a system input item carries over; `instructions` does not.
        if not request.get("previous_response_id") or request.get("instructions"):
            assert system == [common.SYSTEM_PROMPT]
        tools = [{k: v for k, v in tool.items() if k != "strict"} for tool in request["tools"]]
        assert tools == [common.to_openai_tool(spec) for spec in common.TOOL_SPECS]
        assert request.get("tool_choice", "auto") == "auto"
        assert not request.get("stream")
    assert user_texts(client.requests[0]) == [common.build_user_message(board(), common.Plan())]


def test_criterion_8_instructions_are_sent_on_every_request():
    _, client, _ = play(route(), finalize())

    first = client.requests[0]
    if first.get("instructions"):
        assert client.requests[1].get("instructions") == first["instructions"]


def test_criterion_8_the_player_holds_no_copy_of_prompt_or_schemas():
    source = (ROOT / "src" / "players" / "openai_v1.py").read_text(encoding="utf-8")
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


# --- Criterion 9: dependency --------------------------------------------------


def test_criterion_9_openai_is_a_project_dependency():
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r"^dependencies = \[(.*?)^\]", pyproject, re.M | re.S)
    assert match
    assert re.search(r'"openai\b', match.group(1))

    assert re.search(r'^name = "openai"$', (ROOT / "uv.lock").read_text("utf-8"), re.M)
