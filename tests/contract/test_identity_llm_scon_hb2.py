"""Contract tests for the scon-hb2 llm piece: the pre-game choose_identity request of
claude:v1, gemini:v1 and openai:v1 through each player's client seam (fake clients).

Returns raw (title, name) or None; cleaning and fallback belong to naming.llm_identity.
See specs/identity_contract.md section 3.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import MagicMock

import anthropic
import openai
import pytest
from anthropic.types import TextBlock
from google.genai import errors

from src.players.claude_v1 import ClaudeV1Player
from src.players.gemini_v1 import GeminiV1Player
from src.players.llm_v1_common import (
    CHOOSE_IDENTITY_SPEC,
    build_identity_prompt,
    parse_identity_payload,
)
from src.players.openai_v1 import OpenAIV1Player
from src.utils.naming import TITLE_SUGGESTIONS
from tests import test_claude_v1_scon_jsn_6 as cl
from tests import test_gemini_v1_scon_h19 as ge
from tests import test_openai_v1_scon_6j7 as oa

NAME = CHOOSE_IDENTITY_SPEC.name
PICK = {"title": "Emperor", "name": "Vale"}


# --- shared layer -----------------------------------------------------------------------


def test_tool_spec_has_title_and_name_strings():
    assert NAME == "choose_identity"
    props = CHOOSE_IDENTITY_SPEC.schema["properties"]
    assert props["title"]["type"] == "string"
    assert props["name"]["type"] == "string"


@pytest.mark.parametrize("num_players", [2, 3, 4])
def test_identity_prompt_lists_suggestions_and_cap(num_players):
    text = build_identity_prompt("p2", num_players)
    for title in TITLE_SUGGESTIONS:
        assert title in text
    assert "24" in text
    assert NAME in text


@pytest.mark.parametrize(
    ("payload", "pick"),
    [
        ({"title": "Emperor", "name": "Vale"}, ("Emperor", "Vale")),
        ({"title": "  Emperor\n", "name": ""}, ("  Emperor\n", "")),
        ({"name": "Vale"}, ("", "Vale")),
        ({"title": "Warlord"}, ("Warlord", "")),
        ({"title": 5, "name": "Vale"}, None),
        ({"title": "Emperor", "name": None}, None),
        ("Emperor Vale", None),
        (None, None),
        (["Emperor", "Vale"], None),
    ],
)
def test_parse_identity_payload(payload, pick):
    assert parse_identity_payload(payload) == pick


# --- per provider --------------------------------------------------------------------------


def claude_ok(payload: Any = PICK):
    return cl.reply(cl.use(NAME, payload, "toolu_name"), tokens=cl.usage(100, 20))


def gemini_ok(payload: Any = PICK):
    return ge.reply(ge.call(NAME, payload, "call_name"), tokens=ge.usage(100, 20))


def openai_ok(payload: Any = PICK):
    return oa.reply(oa.call(NAME, payload, "call_name"), tokens=oa.usage(100, 20))


PROVIDERS = {
    "claude": dict(
        make=lambda *r: (lambda c: (ClaudeV1Player(client=c), c))(cl.FakeClient(*r)),
        ok=claude_ok,
        text=lambda: cl.reply(TextBlock(type="text", text="I am Emperor Vale."), stop="end_turn"),
        finalize=cl.finalize,
        api_error=lambda: anthropic.APITimeoutError(request=MagicMock()),
        tools=lambda req: [t["name"] for t in req["tools"]],
        prompt=lambda req: json.dumps(req, default=str),
    ),
    "gemini": dict(
        make=lambda *r: (lambda c: (GeminiV1Player(client=c), c))(ge.FakeGemini(*r)),
        ok=gemini_ok,
        text=lambda: ge.reply(ge.text("I am Emperor Vale.")),
        finalize=ge.finalize,
        api_error=lambda: errors.ServerError(503, {"error": {"code": 503, "message": "down"}}),
        tools=lambda req: [d.name for d in ge.declarations(req)],
        prompt=lambda req: "\n".join(
            [ge.system_text(req), *(ge.texts(c) for c in ge.contents(req))]
        ),
    ),
    "openai": dict(
        make=lambda *r: (lambda c: (OpenAIV1Player(client=c), c))(oa.FakeOpenAI(*r)),
        ok=openai_ok,
        text=lambda: oa.reply(oa.text("I am Emperor Vale.")),
        finalize=oa.finalize,
        api_error=lambda: openai.APITimeoutError(request=MagicMock()),
        tools=lambda req: [t["name"] for t in req["tools"]],
        prompt=lambda req: json.dumps(req, default=str),
    ),
}


@pytest.fixture(params=sorted(PROVIDERS))
def provider(request, monkeypatch):
    for key in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    return PROVIDERS[request.param]


def test_one_request_and_the_raw_answer_is_returned(provider):
    player, client = provider["make"](provider["ok"]({"title": " Emperor ", "name": "Vale\n"}))
    player.reset("p2", 7)
    assert player.choose_identity("p2", 3) == (" Emperor ", "Vale\n")
    assert len(client.requests) == 1
    request = client.requests[0]
    assert NAME in provider["tools"](request)
    assert "Grand Admiral" in provider["prompt"](request)


def test_usage_and_meta_describe_the_naming_call(provider):
    player, _ = provider["make"](provider["ok"]())
    player.reset("p2", 7)
    player.choose_identity("p2", 2)
    usage = player.usage_stats()
    assert usage["calls"] == 1
    assert usage["errors"] == 0
    assert usage["input_tokens"] == 100 and usage["output_tokens"] == 20
    meta = player.last_turn_meta()
    assert meta["calls"] == 1
    assert meta["tool_calls"] == {NAME: 1}
    assert meta["input_tokens"] == 100 and meta["output_tokens"] == 20


@pytest.mark.parametrize("failure", ["api_error", "text", "finalize", "bad_payload", "runtime"])
def test_failures_return_none_and_count_an_error(provider, failure):
    item = {
        "api_error": lambda: provider["api_error"](),
        "text": lambda: provider["text"](),
        "finalize": lambda: provider["finalize"](),
        "bad_payload": lambda: provider["ok"]({"title": 3, "name": []}),
        "runtime": lambda: RuntimeError("boom"),
    }[failure]()
    player, client = provider["make"](item)
    player.reset("p2", 7)
    assert player.choose_identity("p2", 3) is None
    assert len(client.requests) == 1
    assert player.usage_stats()["errors"] >= 1


def test_naming_leaves_the_turn_loop_unchanged(provider):
    """The first turn request after naming looks like one without naming."""
    plain, plain_client = provider["make"](provider["finalize"]())
    plain.reset("p1", 7)
    plain.get_orders(cl.board())

    named, named_client = provider["make"](provider["ok"](), provider["finalize"]())
    named.reset("p1", 7)
    named.choose_identity("p1", 2)
    named.get_orders(cl.board())

    assert len(named_client.requests) == 2
    assert named_client.requests[1] == plain_client.requests[0]
    assert named.plan == plain.plan
    assert NAME not in provider["tools"](named_client.requests[1])
