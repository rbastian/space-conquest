"""Gemini can reject the thinking budget before the first turn."""

import pytest
from google.genai import errors

from src.players.gemini_v1 import GeminiV1Player
from src.players.llm_v1_common import FatalProviderError
from src.utils.naming import resolve_identities
from tests.test_gemini_v1_scon_h19 import FakeGemini


def test_budget_rejection_during_naming_stops_before_turn_one():
    client = FakeGemini(errors.ClientError(400, {"error": {"message": "Invalid thinking budget"}}))
    player = GeminiV1Player(client=client, effort="none")
    with pytest.raises(FatalProviderError, match=f"{player.model} cannot turn thinking off"):
        resolve_identities({"p1": "gemini:v1:effort=none"}, 42, controllers={"p1": player})
    assert len(client.requests) == 1
    assert player.usage_stats()["errors"] == 1
