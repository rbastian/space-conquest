"""scon-qjk: v0 nudges any reply without a tool_use block, thinking blocks included.

Interface assumed by these tests
--------------------------------
- `ClaudeV0Player(client=...)` and `get_orders(obs)` keep their signatures.
- The retry request's messages are the first user message, then the assistant
  reply with every block in its original order and unchanged (SDK block objects
  or equivalent dicts), then one user message naming `submit_turn`.
"""

from typing import Any

import pytest
from anthropic.types import Message, TextBlock, ThinkingBlock

from src.players.claude_v0 import ClaudeV0Player
from tests.test_claude_v1_scon_jsn_6 import FakeClient, board, move, reply, sent, use

THINKING = ThinkingBlock(type="thinking", thinking="C looks weak.", signature="sig")
TEXT = TextBlock(type="text", text="I would attack C with six ships.")

NO_TOOL_REPLIES = [
    pytest.param((THINKING, TEXT), id="thinking+text"),
    pytest.param((THINKING,), id="thinking-only"),
]


def talk(*blocks: Any) -> Message:
    return reply(*blocks, stop="end_turn")


def final() -> Message:
    payload = {"orders": [move("A", "C", 6)], "scratchpad": "RECOVERED"}
    return reply(use("submit_turn", payload, "t1"))


def as_sent(block: Any) -> dict[str, Any]:
    """The fields of a content block that the API needs back, from an object or a dict."""
    data = block if isinstance(block, dict) else block.model_dump()
    keys = {"thinking": ("type", "thinking", "signature"), "text": ("type", "text")}
    return {key: data.get(key) for key in keys[data["type"]]}


@pytest.mark.parametrize("blocks", NO_TOOL_REPLIES)
def test_criterion_1_no_tool_reply_with_thinking_is_nudged_and_recovers(blocks):
    client = FakeClient(talk(*blocks), final())
    player = ClaudeV0Player(client=client)

    orders = player.get_orders(board())

    assert len(client.requests) == 2
    assert sent(orders) == [("A", "C", 6)]
    assert player.scratchpad == "RECOVERED"
    stats = player.usage_stats()
    assert (stats["calls"], stats["errors"]) == (2, 0)


@pytest.mark.parametrize("blocks", NO_TOOL_REPLIES)
def test_criterion_1_retry_carries_the_assistant_content_including_thinking(blocks):
    client = FakeClient(talk(*blocks), final())

    ClaudeV0Player(client=client).get_orders(board())

    assert len(client.requests) == 2
    first, second = client.requests
    messages = second["messages"]
    assert [m["role"] for m in messages] == ["user", "assistant", "user"]
    assert messages[0] == first["messages"][0]
    assert [as_sent(b) for b in messages[1]["content"]] == [as_sent(b) for b in blocks]
    assert "submit_turn" in str(messages[2]["content"])


def test_criterion_1_thinking_reply_is_nudged_only_once():
    client = FakeClient(talk(THINKING, TEXT), talk(THINKING, TEXT), final())
    player = ClaudeV0Player(client=client)

    assert player.get_orders(board()) == []

    assert len(client.requests) == 2
    stats = player.usage_stats()
    assert (stats["calls"], stats["errors"]) == (2, 1)
