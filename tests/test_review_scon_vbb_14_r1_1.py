"""Review scon-vbb.14 r1 #1: v0 skips the nudge when a text reply also holds a thinking block."""

from anthropic.types import TextBlock, ThinkingBlock

from src.players.claude_v0 import ClaudeV0Player
from tests.test_claude_v1_scon_jsn_6 import FakeClient, board, move, reply, sent, use


def test_v0_nudges_a_thinking_plus_text_reply_without_tool_use():
    talk = reply(
        ThinkingBlock(type="thinking", thinking="", signature="sig"),
        TextBlock(type="text", text="I would attack C with six ships."),
        stop="end_turn",
    )
    final = reply(use("submit_turn", {"orders": [move("A", "C", 6)], "scratchpad": "n"}, "t1"))
    client = FakeClient(talk, final)
    player = ClaudeV0Player(client=client)

    orders = player.get_orders(board())

    assert len(client.requests) == 2
    assert sent(orders) == [("A", "C", 6)]
    assert player.usage_stats()["errors"] == 0
