"""Unit tests for edge cases in tactical.py, ClaudeV1Player, and claude:v1 registry."""

from __future__ import annotations

import json
from typing import Any

import pytest
from anthropic.types import Message, TextBlock, ToolUseBlock, Usage

from src.env.observation import ObservedStar, PlayerObservation
from src.players import ClaudeV1Player, Intent, Plan, create_controller
from src.players.tactical import (
    RouteInfo,
    compute_tactical_summary,
    find_safest_route,
    is_hard_order_error,
    validate_candidate_orders,
)


class _RecordingClient:
    def __init__(self, *replies: Any) -> None:
        self.replies = list(replies)
        self.requests: list[dict[str, Any]] = []
        self.messages = self

    def create(self, **kwargs: Any) -> Any:
        # Ensure every request payload (including multi-round history) is pure JSON.
        json.dumps(kwargs)
        self.requests.append(kwargs)
        return self.replies.pop(0)


def _msg(*blocks: Any) -> Message:
    return Message(
        id="msg_v1_unit",
        type="message",
        role="assistant",
        model="claude-sonnet-4-5",
        content=list(blocks),
        stop_reason="tool_use",
        usage=Usage(input_tokens=12, output_tokens=6),
    )


def _obs(*stars: ObservedStar, turn: int = 2, home: str = "A") -> PlayerObservation:
    return PlayerObservation(
        turn=turn,
        player_id="p1",
        home_star=home,
        winner=None,
        stars=tuple(stars),
        fleets=(),
        combats_last_turn=[],
        rebellions_last_turn=[],
        hyperspace_losses_last_turn=[],
        order_errors=[],
    )


def _default_obs() -> PlayerObservation:
    return _obs(
        ObservedStar("A", "A", 0, 0, True, "me", 4, 10, True),
        ObservedStar("B", "B", 3, 0, True, "me", 2, 5, False),
        ObservedStar("C", "C", 6, 0, True, "npc", 3, None, False),
        ObservedStar("D", "D", 10, 8, False, None, None, None, False),
    )


@pytest.mark.parametrize("bad_spec", ["claude:v1:", "claude:v1:   "])
def test_registry_rejects_empty_claude_v1_model_suffix(bad_spec: str) -> None:
    with pytest.raises(ValueError, match="claude:v1"):
        create_controller(bad_spec)


@pytest.mark.parametrize("bad_rounds", [0, -1, 6, True, False, "3"])
def test_invalid_max_tool_rounds_raises_value_error(bad_rounds: Any) -> None:
    with pytest.raises(ValueError, match="max_tool_rounds"):
        ClaudeV1Player(client=_RecordingClient(), max_tool_rounds=bad_rounds)


def test_usage_stats_returns_defensive_copy() -> None:
    player = ClaudeV1Player(client=_RecordingClient())
    stats = player.usage_stats()
    stats["calls"] = 42
    assert player.usage_stats()["calls"] == 0


def test_find_safest_route_edge_cases_and_tie_breakers() -> None:
    obs = _obs(
        ObservedStar("A", "A", 0, 0, True, "me", 4, 10, True),
        ObservedStar("U", "U", 4, 0, False, None, None, None, False),
        ObservedStar("V", "V", 4, 1, True, "npc", 2, None, False),
        ObservedStar("B", "B", 8, 0, True, "me", 2, 4, False),
    )

    # Same origin and destination -> 0 turns, 1.0 survival, empty hops.
    assert find_safest_route(obs, "A", "A") == RouteInfo(hops=[], total_turns=0, survival_prob=1.0)

    # Visited star V is preferred over unvisited star U on equal survival probability.
    route = find_safest_route(obs, "A", "B")
    assert route.hops == ["V", "B"]

    with pytest.raises(ValueError, match="Unknown origin"):
        find_safest_route(obs, "NOPE", "B")
    with pytest.raises(ValueError, match="Unknown destination"):
        find_safest_route(obs, "A", "NOPE")
    with pytest.raises(ValueError, match="max_hops"):
        find_safest_route(obs, "A", "B", max_hops=-1)


def test_summary_uses_nearest_controlled_star_and_handles_no_controlled_stars() -> None:
    obs = _obs(
        ObservedStar("A", "A", 0, 0, True, "me", 4, 10, True),
        ObservedStar("F", "F", 5, 5, True, "me", 2, 4, False),
        ObservedStar("N", "N", 6, 5, True, "npc", 3, None, False),
        ObservedStar("U", "U", 7, 5, False, None, None, None, False),
    )
    summary = compute_tactical_summary(obs)
    assert summary["npc_targets"][0]["distance"] == 1
    assert summary["npc_targets"][0]["nearest_controlled_star"] == "F"
    assert summary["expansion_candidates"][0]["distance"] == 2

    empty_ctrl = _obs(
        ObservedStar("A", "A", 0, 0, True, "opponent", 4, None, True),
        ObservedStar("U", "U", 3, 3, False, None, None, None, False),
    )
    empty_summary = compute_tactical_summary(empty_ctrl)
    assert empty_summary["controlled_stars"] == []
    assert len(empty_summary["expansion_candidates"]) == 1


def test_validation_distinguishes_hard_errors_from_warnings() -> None:
    obs = _default_obs()
    hard_cases: list[list[Any]] = [
        ["not-a-dict"],
        [{"from_star": "", "to_star": "B", "ships": 1}],
        [{"from_star": "A", "to_star": "", "ships": 1}],
        [{"from_star": "A", "to_star": "A", "ships": 2}],
        [{"from_star": "A", "to_star": "B", "ships": True}],
        [{"from_star": "A", "to_star": "B", "ships": 2.5}],
    ]
    for case in hard_cases:
        issues = validate_candidate_orders(obs, case)
        assert issues and all(is_hard_order_error(m) for m in issues), case

    # Risky jump A -> D (distance 10, risk > 35%) with safer waypoints B, C is a soft warning.
    warnings = validate_candidate_orders(obs, [{"from_star": "A", "to_star": "D", "ships": 3}])
    assert warnings and all(not is_hard_order_error(m) for m in warnings)


def test_tool_loop_recovers_from_invalid_tool_calls_and_merges_duplicate_orders() -> None:
    bad_tools = _msg(
        TextBlock(type="text", text="Checking invalid tools first."),
        ToolUseBlock(
            type="tool_use",
            id="t_route_err",
            name="find_route",
            input={"from_star": "A", "to_star": "MISSING"},
        ),
        ToolUseBlock(
            type="tool_use",
            id="t_sim_err",
            name="simulate_combat",
            input={"attacker_ships": True, "defender_ships": 3},
        ),
        ToolUseBlock(
            type="tool_use",
            id="t_unknown",
            name="nonexistent_tool",
            input={},
        ),
    )
    final_turn = _msg(
        ToolUseBlock(
            type="tool_use",
            id="t_final",
            name="finalize_turn",
            input={
                "orders": [
                    {"from_star": "A", "to_star": "B", "ships": 3},
                    {"from_star": "A", "to_star": "B", "ships": 4},
                ],
                "plan": {
                    "strategy": "consolidate",
                    "threats": ["npc at C"],
                    "intents": [{"action": "stage", "expires_turn": 5, "reason": "prepare push"}],
                },
            },
        )
    )
    client = _RecordingClient(bad_tools, final_turn)
    player = ClaudeV1Player(client=client)

    orders = player.get_orders(_default_obs())

    assert [(o.from_star, o.to_star, o.ships) for o in orders] == [("A", "B", 7)]
    assert player.plan == Plan(
        strategy="consolidate",
        threats=["npc at C"],
        intents=[Intent(action="stage", expires_turn=5, reason="prepare push")],
        updated_turn=2,
    )
    assert player.usage_stats()["errors"] == 0
