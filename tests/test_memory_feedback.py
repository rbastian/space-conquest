"""Additional coverage for rejected submissions and failed turns."""

import json

from src.players.llm_v1_common import ToolResult, TurnMemory, run_tool
from tests.test_rolling_memory_scon_9lz import Seat, finalize_payload, rich_obs


def test_rejected_submission_warns_about_invalid_notes():
    memory = TurnMemory()
    result = run_tool(
        rich_obs(1), "finalize_turn", {"notes": 123}, is_last_round=False, memory=memory
    )
    assert isinstance(result, ToolResult)
    assert any("notes" in warning for warning in json.loads(result.content)["warnings"])


def test_failed_turn_still_records_observations_and_preserves_notes():
    for provider in ("claude", "openai", "gemini"):
        seat = Seat(provider)
        player = seat.build(memory=True, max_tool_rounds=1)
        seat.turn(rich_obs(1), finalize_payload(notes="remember"))
        orders, _ = seat.turn(rich_obs(2), {"orders": None, "notes": "invalid turn"})
        assert orders == []
        seat.turn(rich_obs(3))
        meta = player.last_turn_meta()
        assert "6002" in meta["memory_event_log"]
        assert meta["memory_notes"] == "remember"
