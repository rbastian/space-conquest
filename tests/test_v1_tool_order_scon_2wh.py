"""scon-2wh: v1 players run every tool call in a reply before acting on finalize_turn.

Interface assumed by these tests
--------------------------------
- No new names. Behaviour only: when one model reply holds finalize_turn and other
  tool calls (send_message), all non-finalize calls run first, in reply order, then the
  finalized orders are returned. The message limits stay with `submit_messages`
  (engine); the player queues what the model sent, in reply order.
- Replies are built with the existing fake-client helpers of each provider's tests.
- Observations come from a 3-seat GameEnv (reset seed 3), seat p1.
- Tool-call counts in meta (`last_turn_meta()["tool_calls"]`) count every call,
  including calls that follow finalize_turn.
"""

from __future__ import annotations

from typing import Any

import pytest

from src.engine.diplomacy import BROADCAST, OutgoingMessage, submit_messages
from src.env.controller import collect_outgoing_messages
from src.env.game_env import GameEnv
from src.players.claude_v1 import ClaudeV1Player
from src.players.gemini_v1 import GeminiV1Player
from src.players.openai_v1 import OpenAIV1Player
from tests import test_claude_v1_scon_jsn_6 as c
from tests import test_gemini_v1_scon_h19 as g
from tests import test_openai_v1_scon_6j7 as o


@pytest.fixture(autouse=True)
def _no_creds(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "GOOGLE_GENAI_USE_VERTEXAI",
        "GOOGLE_GEMINI_BASE_URL",
    ):
        monkeypatch.delenv(name, raising=False)


def _game_and_obs():
    env = GameEnv(num_players=3)
    obs, _ = env.reset(seed=3)
    return env, obs["p1"]


KINDS = ("claude", "openai", "gemini")


def _run(kind: str, calls: list[tuple[str, dict[str, Any]]], obs) -> tuple[Any, list]:
    """One reply holding `calls` in the given order; returns (player, orders)."""
    if kind == "claude":
        blocks = [c.use(n, p, f"toolu_{i}") for i, (n, p) in enumerate(calls)]
        client = c.FakeClient(c.reply(*blocks))
        player: Any = ClaudeV1Player(client=client)
    elif kind == "openai":
        items = [o.call(n, p, f"call_{i}") for i, (n, p) in enumerate(calls)]
        client = o.FakeOpenAI(o.reply(*items))
        player = OpenAIV1Player(client=client)
    else:
        parts = [g.call(n, p, f"call_{i}") for i, (n, p) in enumerate(calls)]
        client = g.FakeGemini(g.reply(*parts))
        player = GeminiV1Player(client=client)
    return player, player.get_orders(obs)


def _fin(_obs=None) -> tuple[str, dict[str, Any]]:
    return "finalize_turn", {"orders": [], "plan": c.plan_payload("go")}


def _send(to: str, text: str) -> tuple[str, dict[str, Any]]:
    return "send_message", {"to": to, "text": text}


@pytest.mark.parametrize("kind", KINDS)
def test_criterion_1_send_message_after_finalize_turn_is_delivered(kind):
    _, obs = _game_and_obs()
    player, orders = _run(kind, [_fin(obs), _send("p2", "ally?")], obs)
    assert orders == []
    assert collect_outgoing_messages(player) == [OutgoingMessage("p2", "ally?")]
    assert collect_outgoing_messages(player) == []


@pytest.mark.parametrize("kind", KINDS)
def test_criterion_1_finalized_plan_is_kept_when_send_message_follows(kind):
    _, obs = _game_and_obs()
    player, _ = _run(kind, [_fin(obs), _send("p2", "hi")], obs)
    assert player.plan.strategy == "go"


@pytest.mark.parametrize("kind", KINDS)
def test_criterion_1_every_non_finalize_call_after_finalize_runs_in_reply_order(kind):
    _, obs = _game_and_obs()
    calls = [_fin(obs), _send("p2", "one"), _send("p3", "two")]
    player, _ = _run(kind, calls, obs)
    assert collect_outgoing_messages(player) == [
        OutgoingMessage("p2", "one"),
        OutgoingMessage("p3", "two"),
    ]


@pytest.mark.parametrize("kind", KINDS)
def test_criterion_2_send_message_before_finalize_turn_still_works(kind):
    _, obs = _game_and_obs()
    player, orders = _run(kind, [_send("p2", "ally?"), _fin(obs)], obs)
    assert orders == []
    assert collect_outgoing_messages(player) == [OutgoingMessage("p2", "ally?")]


@pytest.mark.parametrize("kind", KINDS)
def test_criterion_2_one_per_recipient_limit_holds_after_finalize_turn(kind):
    env, obs = _game_and_obs()
    player, _ = _run(kind, [_fin(obs), _send("p2", "first"), _send("p2", "second")], obs)
    msgs = collect_outgoing_messages(player)
    assert msgs[0] == OutgoingMessage("p2", "first")
    errors = submit_messages(env.game, "p1", msgs)
    accepted = [m for m in env.game.message_log if m.sender == "p1"]
    assert [m.text for m in accepted] == ["first"]
    assert len(errors) == len(msgs) - 1


@pytest.mark.parametrize("kind", KINDS)
def test_criterion_2_one_broadcast_limit_holds_after_finalize_turn(kind):
    env, obs = _game_and_obs()
    calls = [_fin(obs), _send(BROADCAST, "all one"), _send(BROADCAST, "all two")]
    player, _ = _run(kind, calls, obs)
    msgs = collect_outgoing_messages(player)
    assert msgs[0] == OutgoingMessage(BROADCAST, "all one")
    submit_messages(env.game, "p1", msgs)
    accepted = [m for m in env.game.message_log if m.sender == "p1"]
    assert [m.text for m in accepted] == ["all one"]


@pytest.mark.parametrize("kind", KINDS)
def test_criterion_2_invalid_send_after_finalize_is_still_rejected(kind):
    _, obs = _game_and_obs()
    player, orders = _run(kind, [_fin(obs), _send("p9", "hi")], obs)
    assert orders == []
    assert collect_outgoing_messages(player) == []


@pytest.mark.parametrize("kind", KINDS)
def test_criterion_3_tool_call_counts_include_calls_after_finalize_turn(kind):
    _, obs = _game_and_obs()
    player, _ = _run(kind, [_fin(obs), _send("p2", "ally?")], obs)
    assert player.last_turn_meta()["tool_calls"] == {"finalize_turn": 1, "send_message": 1}
