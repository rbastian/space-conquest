"""OpenAI client lifecycle and malformed Responses API replies."""

from unittest.mock import Mock

import openai
import pytest

from src.players.openai_v1 import OpenAIV1Player
from tests.test_openai_v1_scon_6j7 import call, finalize, move, play, reply


def test_owned_client_uses_openai_even_with_base_url_override(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://example.invalid/v1")
    factory = Mock()
    monkeypatch.setattr(openai, "OpenAI", factory)
    player = OpenAIV1Player()
    assert factory.call_args.kwargs["base_url"] == "https://api.openai.com/v1"
    player.close()
    factory.return_value.close.assert_called_once_with()


def test_injected_client_remains_owned_by_the_caller():
    client = Mock()
    OpenAIV1Player(client=client).close()
    client.close.assert_not_called()


@pytest.mark.parametrize("status", ["incomplete", "failed"])
def test_unsuccessful_response_cannot_submit_orders(status, caplog):
    response = finalize(move("A", "C", 4))
    response.status = status
    player, client, orders = play(response)
    assert orders == []
    assert len(client.requests) == 1
    assert player.usage_stats()["errors"] == 1
    assert "WARNING" in [record.levelname for record in caplog.records]


@pytest.mark.parametrize(
    "response",
    [reply(), reply(call("find_route", "{")), reply(call("find_route", {}, call_id=""))],
)
def test_malformed_reply_is_not_retried_as_a_nudge(response):
    player, client, orders = play(response, finalize(move("A", "C", 4)))
    assert orders == []
    assert len(client.requests) == 1
    assert player.usage_stats()["errors"] == 1
