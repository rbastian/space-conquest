"""scon-vbb.14: Claude 5.5 model aliases and `tool_choice`.

Interface assumed by these tests
--------------------------------
- `resolve_model`, `ClaudeV0Player` and `ClaudeV1Player` keep their signatures.
- Every `client.messages.create(...)` call either has no `tool_choice` keyword or
  has `tool_choice={"type": "auto", ...}`.
- A reply with no `tool_use` block is answered by one nudge request per turn: the
  earlier messages, then the assistant reply, then one `user` message that names
  the player's final tool (`submit_turn` for v0, `finalize_turn` for v1).
- v0 may always nudge once. In v1 the nudge request is one of the
  `max_tool_rounds` calls ("if rounds remain"), so it never adds to that budget.
- A turn recovered by the nudge counts two calls and no error.

Criterion 6 (ruff, ty, pytest) is the gate itself.
"""

from typing import Any
from unittest.mock import MagicMock

import anthropic
import pytest
from anthropic.types import Message, TextBlock

from src.players.claude_common import resolve_model
from src.players.claude_v0 import ClaudeV0Player
from src.players.claude_v1 import ClaudeV1Player
from tests.test_claude_v1_scon_jsn_6 import (
    FakeClient,
    board,
    finalize,
    move,
    plan_payload,
    reply,
    route_call,
    sent,
    usage,
    use,
)

PLAYERS = [ClaudeV0Player, ClaudeV1Player]
FINAL_TOOL: dict[type, str] = {ClaudeV0Player: "submit_turn", ClaudeV1Player: "finalize_turn"}
TALK = "I would attack C with six ships."


def text_only(tokens=None) -> Message:
    return reply(TextBlock(type="text", text=TALK), tokens=tokens, stop="end_turn")


def final_call(player_cls: type, note: str = "NOTE", tokens=None) -> Message:
    """A valid final tool call sending six ships from A to C."""
    order = move("A", "C", 6)
    if player_cls is ClaudeV0Player:
        payload = {"orders": [order], "scratchpad": note}
        return reply(use("submit_turn", payload, "toolu_final"), tokens=tokens)
    return finalize(order, plan=plan_payload(note), tokens=tokens)


def memory(player: Any) -> str:
    if isinstance(player, ClaudeV0Player):
        return player.scratchpad
    return player.plan.strategy


def text_in(content: Any) -> str:
    if isinstance(content, str):
        return content
    return "\n".join(
        block.get("text", "") if isinstance(block, dict) else getattr(block, "text", "")
        for block in content
    )


def assert_compatible_tool_choice(client: FakeClient) -> None:
    assert client.requests
    for number, request in enumerate(client.requests, start=1):
        if "tool_choice" in request:
            assert request["tool_choice"]["type"] == "auto", f"request {number}"


# --- Criterion 1: model aliases ------------------------------------------------


@pytest.mark.parametrize(
    ("name", "model_id"),
    [
        ("sonnet", "claude-sonnet-5-5"),
        ("opus", "claude-opus-5-5"),
        ("haiku", "claude-haiku-4-5"),
        ("claude-sonnet-4-5", "claude-sonnet-4-5"),
        ("claude-sonnet-4-6", "claude-sonnet-4-6"),
        ("claude-opus-4-6", "claude-opus-4-6"),
        ("claude-sonnet-5-5", "claude-sonnet-5-5"),
        ("claude-opus-5-5", "claude-opus-5-5"),
        ("claude-haiku-5-5", "claude-haiku-5-5"),
    ],
)
def test_criterion_1_resolve_model(name, model_id):
    assert resolve_model(name) == model_id


@pytest.mark.parametrize("player_cls", PLAYERS)
def test_criterion_1_default_model_is_sonnet_5_5(player_cls):
    client = FakeClient(final_call(player_cls))

    player_cls(client=client).get_orders(board())

    assert client.requests[0]["model"] == "claude-sonnet-5-5"


# --- Criterion 2: no forced tool_choice ----------------------------------------


@pytest.mark.parametrize("player_cls", PLAYERS)
def test_criterion_2_single_round_turn_does_not_force_a_tool(player_cls):
    client = FakeClient(final_call(player_cls))

    player_cls(client=client).get_orders(board())

    assert_compatible_tool_choice(client)


@pytest.mark.parametrize("player_cls", PLAYERS)
def test_criterion_2_nudge_request_does_not_force_a_tool(player_cls):
    client = FakeClient(text_only(), final_call(player_cls))

    player_cls(client=client).get_orders(board())

    assert len(client.requests) == 2
    assert_compatible_tool_choice(client)


@pytest.mark.parametrize("rounds", [1, 3, 5])
def test_criterion_2_v1_never_forces_a_tool_even_on_the_last_round(rounds):
    client = FakeClient(*[route_call()] * (rounds - 1), final_call(ClaudeV1Player))

    ClaudeV1Player(client=client, max_tool_rounds=rounds).get_orders(board())

    assert len(client.requests) == rounds
    assert_compatible_tool_choice(client)


# --- Criterion 3: text-only reply, then the tool call --------------------------


@pytest.mark.parametrize("player_cls", PLAYERS)
def test_criterion_3_text_only_reply_is_nudged_and_the_orders_are_returned(player_cls):
    client = FakeClient(text_only(), final_call(player_cls, "RECOVERED"))
    player = player_cls(client=client)

    orders = player.get_orders(board())

    assert sent(orders) == [("A", "C", 6)]
    assert memory(player) == "RECOVERED"
    stats = player.usage_stats()
    assert (stats["calls"], stats["errors"]) == (2, 0)


@pytest.mark.parametrize("player_cls", PLAYERS)
def test_criterion_3_nudge_appends_the_assistant_reply_and_a_user_message(player_cls):
    client = FakeClient(text_only(), final_call(player_cls))

    player_cls(client=client).get_orders(board())

    first, second = client.requests
    messages = second["messages"]
    assert [m["role"] for m in messages] == ["user", "assistant", "user"]
    assert messages[0] == first["messages"][0]
    assert TALK in text_in(messages[1]["content"])
    nudge = text_in(messages[2]["content"])
    assert FINAL_TOOL[player_cls] in nudge
    # A brief reminder, not a second dump of the game state.
    assert len(nudge) < 300
    assert second["tools"] == first["tools"]
    assert second["system"] == first["system"]
    assert second["model"] == first["model"]


@pytest.mark.parametrize("player_cls", PLAYERS)
def test_criterion_3_only_one_nudge_then_no_orders_and_one_error(player_cls):
    client = FakeClient(text_only(), text_only(), final_call(player_cls))
    player = player_cls(client=client)

    assert player.get_orders(board()) == []

    assert len(client.requests) == 2
    stats = player.usage_stats()
    assert (stats["calls"], stats["errors"]) == (2, 1)
    assert memory(player) == ""


@pytest.mark.parametrize("player_cls", PLAYERS)
def test_criterion_3_the_next_turn_starts_fresh_and_may_nudge_again(player_cls):
    client = FakeClient(text_only(), final_call(player_cls), text_only(), final_call(player_cls))
    player = player_cls(client=client)

    results = [player.get_orders(board(turn)) for turn in (3, 4)]

    assert [sent(r) for r in results] == [[("A", "C", 6)]] * 2
    assert [len(r["messages"]) for r in client.requests] == [1, 3, 1, 3]
    assert player.usage_stats()["errors"] == 0


def test_criterion_3_v1_nudges_after_an_earlier_tool_round():
    client = FakeClient(route_call(), text_only(), final_call(ClaudeV1Player))
    player = ClaudeV1Player(client=client)

    assert sent(player.get_orders(board())) == [("A", "C", 6)]

    assert [m["role"] for m in client.requests[2]["messages"]] == [
        "user",
        "assistant",
        "user",
        "assistant",
        "user",
    ]
    assert player.usage_stats()["errors"] == 0


@pytest.mark.parametrize(
    ("rounds", "replies"),
    [(1, [text_only()]), (2, [route_call(), text_only()])],
    ids=["one round", "text on round 2 of 2"],
)
def test_criterion_3_v1_does_not_nudge_without_a_remaining_round(rounds, replies):
    client = FakeClient(*replies, final_call(ClaudeV1Player))
    player = ClaudeV1Player(client=client, max_tool_rounds=rounds)

    assert player.get_orders(board()) == []

    assert len(client.requests) == rounds
    assert player.usage_stats()["errors"] == 1


# --- Criterion 4: errors and telemetry stay intact -----------------------------


@pytest.mark.parametrize("player_cls", PLAYERS)
def test_criterion_4_api_error_on_the_nudge_returns_no_orders(player_cls):
    client = FakeClient(text_only(), anthropic.APIConnectionError(request=MagicMock()))
    player = player_cls(client=client)

    assert player.get_orders(board()) == []

    stats = player.usage_stats()
    assert (stats["calls"], stats["errors"]) == (2, 1)


@pytest.mark.parametrize("player_cls", PLAYERS)
def test_criterion_4_last_turn_meta_sums_both_calls_of_a_nudged_turn(player_cls):
    client = FakeClient(
        text_only(usage(100, 10, 5, 1)),
        final_call(player_cls, tokens=usage(200, 20, 6, 2)),
    )
    player = player_cls(client=client)

    player.get_orders(board())

    meta = player.last_turn_meta()
    assert meta["input_tokens"] == 300
    assert meta["output_tokens"] == 30
    assert meta["cache_creation_input_tokens"] == 11
    assert meta["cache_read_input_tokens"] == 3


# --- Criterion 5: supported models ---------------------------------------------


@pytest.mark.parametrize("player_cls", PLAYERS)
@pytest.mark.parametrize(
    "model_id",
    ["claude-sonnet-4-5", "claude-sonnet-4-6", "claude-sonnet-5-5", "claude-opus-5-5"],
)
def test_criterion_5_supported_models_are_sent_verbatim_without_forcing(player_cls, model_id):
    client = FakeClient(text_only(), final_call(player_cls))

    orders = player_cls(model=model_id, client=client).get_orders(board())

    assert sent(orders) == [("A", "C", 6)]
    assert [r["model"] for r in client.requests] == [model_id] * 2
    assert_compatible_tool_choice(client)
