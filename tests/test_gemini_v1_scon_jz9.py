"""scon-jz9: gemini:v1 has a finite request timeout and retries transient errors.

Interface assumed by these tests
--------------------------------
`src/players/gemini_v1.py` exposes the module constants named in the Design:

- `DEFAULT_REQUEST_TIMEOUT_MS = 120_000`
- `DEFAULT_RETRY_ATTEMPTS = 3`
- `RETRYABLE_HTTP_STATUS_CODES = (408, 429, 500, 502, 503, 504)`

The settings travel in `config.http_options` of each `generate_content` call, so
they apply to injected clients too.

No test calls the network: a fake client, or a real `genai.Client` over a mock
transport. Retry backoff sleeps are patched out.
"""

import time
from unittest.mock import Mock

import pytest
from google import genai
from google.genai import _api_client, types

from src.players import gemini_v1
from src.players.gemini_v1 import GeminiV1Player
from src.players.llm_v1_common import FatalProviderError
from tests.test_claude_v1_scon_jsn_6 import board, move, sent
from tests.test_gemini_v1_scon_h19 import FakeGemini, finalize, route

# The HTTP library the installed google-genai actually sends requests with.
sdk_httpx = _api_client.httpx

BASE_URL = "https://generativelanguage.googleapis.com/"
RETRYABLE = (408, 429, 500, 502, 503, 504)


@pytest.fixture(autouse=True)
def no_backoff_sleep(monkeypatch):
    monkeypatch.setattr(time, "sleep", lambda seconds: None)


def sent_options(*replies):
    """Play one turn on a fake client; return the http_options of every call."""
    client = FakeGemini(*replies)
    GeminiV1Player(client=client).get_orders(board())
    return [request["config"].http_options for request in client.requests]


def wire(*outcomes):
    """A player on a real SDK client whose transport replays `outcomes` offline.

    An outcome is an HTTP error status, an exception class, or "ok" (a reply
    that finalizes the turn with one move). The last outcome repeats.
    """
    requests = []

    def handle(request):
        requests.append(request)
        outcome = outcomes[min(len(requests), len(outcomes)) - 1]
        if outcome == "ok":
            body = finalize(move("A", "C", 4)).model_dump(mode="json", exclude_none=True)
            return sdk_httpx.Response(200, json=body)
        if isinstance(outcome, int):
            error = {"code": outcome, "message": "unavailable", "status": "ERROR"}
            return sdk_httpx.Response(outcome, json={"error": error})
        raise outcome("timed out", request=request)

    client = genai.Client(
        api_key="test-key",
        vertexai=False,
        http_options=types.HttpOptions(client_args={"transport": sdk_httpx.MockTransport(handle)}),
    )
    return GeminiV1Player(client=client), requests


def assert_failed_turn(player, orders, caplog):
    assert orders == []
    assert player.usage_stats()["errors"] == 1
    assert any(
        record.levelname == "WARNING" and record.name == gemini_v1.__name__
        for record in caplog.records
    )


def test_ac1_named_constants():
    assert gemini_v1.DEFAULT_REQUEST_TIMEOUT_MS == 120_000
    assert gemini_v1.DEFAULT_RETRY_ATTEMPTS == 3
    assert gemini_v1.RETRYABLE_HTTP_STATUS_CODES == RETRYABLE


def test_ac1_every_call_carries_the_timeout_and_pinned_base_url():
    options = sent_options(route(), route(), finalize())

    assert len(options) == 3
    for http_options in options:
        assert isinstance(http_options, types.HttpOptions)
        assert http_options.timeout == 120_000
        assert http_options.base_url == BASE_URL


def test_ac1_wire_request_has_120_second_timeout_and_pinned_host(monkeypatch):
    monkeypatch.setenv("GOOGLE_GEMINI_BASE_URL", "https://other.invalid/")
    player, requests = wire("ok")

    assert sent(player.get_orders(board())) == [("A", "C", 4)]
    (request,) = requests
    assert request.url.host == "generativelanguage.googleapis.com"
    assert request.extensions["timeout"] == dict.fromkeys(
        ("connect", "read", "write", "pool"), 120.0
    )


def test_ac1_player_built_client_also_gets_timeout_and_retries(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    client = FakeGemini(finalize())
    monkeypatch.setattr(genai, "Client", Mock(return_value=client))

    GeminiV1Player().get_orders(board())

    http_options = client.requests[0]["config"].http_options
    assert http_options.timeout == 120_000
    assert http_options.retry_options is not None
    assert http_options.retry_options.attempts == 3


def test_ac2_every_call_carries_the_retry_policy():
    options = sent_options(route(), finalize())

    assert len(options) == 2
    for http_options in options:
        retry = http_options.retry_options
        assert isinstance(retry, types.HttpRetryOptions)
        assert retry.attempts == 3
        assert sorted(retry.http_status_codes) == list(RETRYABLE)


@pytest.mark.parametrize("status", RETRYABLE)
def test_ac2_transient_status_is_tried_three_times(status, caplog):
    player, requests = wire(status)

    orders = player.get_orders(board())

    assert len(requests) == 3
    assert_failed_turn(player, orders, caplog)


def test_ac2_turn_succeeds_on_the_third_attempt():
    player, requests = wire(503, 429, "ok")

    assert sent(player.get_orders(board())) == [("A", "C", 4)]
    assert len(requests) == 3
    assert player.usage_stats()["errors"] == 0


# 529 is retried by google-genai's default list but is not in the Design's list.
@pytest.mark.parametrize("status", [400, 529])
def test_ac2_other_status_is_not_retried(status, caplog):
    player, requests = wire(status, "ok")
    # Guard: the policy must be configured, not merely absent.
    assert player._config.http_options.retry_options is not None

    orders = player.get_orders(board())

    assert len(requests) == 1
    assert_failed_turn(player, orders, caplog)


def test_ac2_permission_denied_is_fatal_without_retry():
    player, requests = wire(403, "ok")
    assert player._config.http_options.retry_options is not None

    with pytest.raises(FatalProviderError, match="403"):
        player.get_orders(board())

    assert len(requests) == 1
    assert player.usage_stats()["errors"] == 1


def test_ac3_sdk_accepts_the_configured_options():
    (http_options,) = sent_options(finalize())

    assert _api_client.get_timeout_in_seconds(http_options.timeout) == 120.0
    assert http_options.retry_options is not None
    retry_args = _api_client.retry_args(http_options.retry_options)
    assert retry_args["stop"].max_attempt_number == 3
    genai.Client(api_key="test-key", vertexai=False, http_options=http_options).close()


@pytest.mark.parametrize("failure", [sdk_httpx.ReadTimeout, sdk_httpx.ConnectError])
def test_ac4_persistent_network_failure_ends_the_turn_quietly(failure, caplog):
    player, requests = wire(failure)

    orders = player.get_orders(board())

    assert requests
    assert_failed_turn(player, orders, caplog)
