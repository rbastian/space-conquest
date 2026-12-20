"""Additional offline checks for Gemini client settings and response handling."""

from types import SimpleNamespace
from unittest.mock import Mock

import httpx2
from google import genai

from src.players.gemini_v1 import GeminiV1Player
from tests.test_claude_v1_scon_jsn_6 import board, move, sent
from tests.test_gemini_v1_scon_h19 import FakeGemini, finalize, route


def test_httpx2_timeout_ends_only_the_current_turn(caplog):
    client = FakeGemini(route(), httpx2.ReadTimeout("timed out"), finalize(move("A", "C", 4)))
    player = GeminiV1Player(client=client)

    assert player.get_orders(board()) == []
    assert any(
        record.levelname == "WARNING" and "timed out" in record.message for record in caplog.records
    )
    assert sent(player.get_orders(board(turn=4))) == [("A", "C", 4)]
    assert player.usage_stats()["errors"] == 1


def test_sdk_environment_cannot_redirect_the_developer_api_key(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("GOOGLE_GENAI_USE_VERTEXAI", "true")
    monkeypatch.setenv("GOOGLE_GEMINI_BASE_URL", "https://other.invalid/")
    client = FakeGemini(finalize())
    build = Mock(return_value=client)
    monkeypatch.setattr(genai, "Client", build)

    GeminiV1Player().get_orders(board())

    assert build.call_args.kwargs["vertexai"] is False
    config = client.requests[0]["config"]
    assert config.http_options.base_url == "https://generativelanguage.googleapis.com/"


def test_absent_usage_attributes_do_not_discard_valid_orders():
    candidates = finalize(move("A", "C", 4)).candidates
    client = FakeGemini(
        SimpleNamespace(candidates=candidates),
        SimpleNamespace(
            candidates=candidates, usage_metadata=SimpleNamespace(prompt_token_count=7)
        ),
    )
    player = GeminiV1Player(client=client)

    for turn in (3, 4):
        assert sent(player.get_orders(board(turn=turn))) == [("A", "C", 4)]
    assert player.usage_stats()["input_tokens"] == 7
    assert player.usage_stats()["errors"] == 0
