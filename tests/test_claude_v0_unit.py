"""Unit tests for edge cases in ClaudeV0Player, resolve_model, and claude:v0 registry."""

from __future__ import annotations

import logging
from typing import Any

import pytest
from anthropic.types import Message, TextBlock, ToolUseBlock, Usage

from src.env.observation import ObservedStar, PlayerObservation
from src.players import ClaudeV0Player, create_controller, resolve_model


class _StubClient:
    def __init__(self, *replies: Any) -> None:
        self.replies = list(replies)
        self.messages = self

    def create(self, **_kwargs: Any) -> Any:
        return self.replies.pop(0)


def _msg(*blocks: Any) -> Message:
    return Message(
        id="msg_unit",
        type="message",
        role="assistant",
        model="claude-sonnet-4-5",
        content=list(blocks),
        stop_reason="tool_use",
        usage=Usage(input_tokens=10, output_tokens=5),
    )


def _obs() -> PlayerObservation:
    return PlayerObservation(
        turn=1,
        player_id="p1",
        home_star="A",
        winner=None,
        stars=(
            ObservedStar("A", "A", 0, 0, True, "me", 4, 8, True),
            ObservedStar("B", "B", 2, 2, False, None, None, None, False),
        ),
        fleets=(),
        combats_last_turn=[],
        rebellions_last_turn=[],
        hyperspace_losses_last_turn=[],
        order_errors=[],
    )


@pytest.mark.parametrize("bad_model", ["", "   "])
def test_resolve_model_rejects_empty_or_whitespace(bad_model: str) -> None:
    with pytest.raises(ValueError):
        resolve_model(bad_model)


@pytest.mark.parametrize("bad_spec", ["claude:v0:", "claude:v0:   "])
def test_registry_rejects_empty_claude_v0_model_suffix(bad_spec: str, monkeypatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    with pytest.raises(ValueError, match="claude:v0"):
        create_controller(bad_spec)


def test_whitespace_only_api_key_raises_value_error(monkeypatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "   ")
    with pytest.raises(ValueError, match="ANTHROPIC_API_KEY"):
        ClaudeV0Player()


def test_boolean_and_float_ship_counts_are_dropped() -> None:
    block = ToolUseBlock(
        type="tool_use",
        id="toolu_1",
        name="submit_turn",
        input={
            "orders": [
                {"from_star": "A", "to_star": "B", "ships": True},
                {"from_star": "A", "to_star": "B", "ships": False},
                {"from_star": "A", "to_star": "B", "ships": 2.5},
                {"from_star": "A", "to_star": "B", "ships": 3},
            ],
            "scratchpad": "ok",
        },
    )
    player = ClaudeV0Player(client=_StubClient(_msg(block)))

    orders = player.get_orders(_obs())

    assert [(o.from_star, o.to_star, o.ships) for o in orders] == [("A", "B", 3)]


def test_text_block_followed_by_submit_turn_tool_block_succeeds() -> None:
    reply = _msg(
        TextBlock(type="text", text="Thinking briefly..."),
        ToolUseBlock(
            type="tool_use",
            id="toolu_2",
            name="submit_turn",
            input={
                "orders": [{"from_star": "A", "to_star": "B", "ships": 4}],
                "scratchpad": "expand to B",
            },
        ),
    )
    player = ClaudeV0Player(client=_StubClient(reply))

    orders = player.get_orders(_obs())

    assert [(o.from_star, o.to_star, o.ships) for o in orders] == [("A", "B", 4)]
    assert player.scratchpad == "expand to B"
    assert player.usage_stats()["errors"] == 0


def test_wrong_tool_name_or_non_string_scratchpad_preserves_prior_scratchpad(caplog) -> None:
    good = _msg(
        ToolUseBlock(
            type="tool_use",
            id="toolu_good",
            name="submit_turn",
            input={"orders": [], "scratchpad": "keep-this-note"},
        )
    )
    wrong_tool = _msg(
        ToolUseBlock(
            type="tool_use",
            id="toolu_wrong",
            name="wrong_tool",
            input={"orders": [], "scratchpad": "bad"},
        )
    )
    bad_scratchpad = _msg(
        ToolUseBlock(
            type="tool_use",
            id="toolu_bad_sp",
            name="submit_turn",
            input={"orders": [{"from_star": "A", "to_star": "B", "ships": 2}], "scratchpad": 123},
        )
    )
    player = ClaudeV0Player(client=_StubClient(good, wrong_tool, bad_scratchpad))

    assert player.get_orders(_obs()) == []
    assert player.scratchpad == "keep-this-note"

    with caplog.at_level(logging.WARNING):
        assert player.get_orders(_obs()) == []
        assert player.get_orders(_obs()) == []

    assert player.scratchpad == "keep-this-note"
    assert player.usage_stats()["calls"] == 3
    assert player.usage_stats()["errors"] == 2


def test_usage_stats_returns_a_defensive_copy() -> None:
    player = ClaudeV0Player(client=_StubClient())
    stats = player.usage_stats()
    stats["calls"] = 999

    assert player.usage_stats()["calls"] == 0
