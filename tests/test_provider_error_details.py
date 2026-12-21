"""Provider error payloads and malformed replies beyond the common status cases."""

import httpx2
import openai
import pytest
from google.genai import errors

from src.players.claude_v1 import ClaudeV1Player
from src.players.gemini_v1 import GeminiV1Player
from src.players.openai_v1 import OpenAIV1Player
from tests import test_claude_v1_scon_jsn_6 as claude
from tests import test_gemini_v1_scon_h19 as gemini
from tests import test_openai_v1_scon_6j7 as gpt


@pytest.mark.parametrize("error", [ValueError("bad reply"), TypeError("bad tool reply")])
def test_claude_counts_malformed_reply(error):
    player = ClaudeV1Player(client=claude.FakeClient(error))
    assert player.get_orders(claude.board()) == []
    assert player.usage_stats()["errors"] == 1


def test_openai_nested_quota_code():
    from src.players.llm_v1_common import FatalProviderError

    error = openai.RateLimitError(
        "Quota exhausted",
        response=httpx2.Response(429, request=httpx2.Request("POST", "https://example.invalid")),
        body={"error": {"code": "insufficient_quota"}},
    )
    with pytest.raises(FatalProviderError):
        OpenAIV1Player(client=gpt.FakeOpenAI(error)).get_orders(gpt.board())


def test_gemini_invalid_argument_requires_a_fatal_reason():
    error = errors.ClientError(
        400, {"error": {"status": "INVALID_ARGUMENT", "message": "bad tool"}}
    )
    player = GeminiV1Player(client=gemini.FakeGemini(error))
    assert player.get_orders(gemini.board()) == []
    assert player.usage_stats()["errors"] == 1
