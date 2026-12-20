"""gemini:v1 must survive a network failure, as claude:v1 and openai:v1 do."""

import httpx
import pytest
from google import genai
from google.genai import types

from src.players.gemini_v1 import GeminiV1Player
from tests.test_claude_v1_scon_jsn_6 import board


@pytest.mark.parametrize("failure", [httpx.ConnectError, httpx.ReadTimeout])
def test_network_failure_returns_no_orders_and_counts_an_error(failure):
    def fail(request):
        raise failure("network is down", request=request)

    # A real SDK client over an offline transport: the SDK lets httpx errors through.
    client = genai.Client(
        api_key="test-key",
        vertexai=False,
        http_options=types.HttpOptions(client_args={"transport": httpx.MockTransport(fail)}),
    )
    player = GeminiV1Player(client=client)

    assert player.get_orders(board()) == []
    assert player.usage_stats()["errors"] == 1
