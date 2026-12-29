"""scon-dfw.3: send_message through the OpenAI and Gemini v1 players, claude:v0 on 4 seats."""

from __future__ import annotations

from src.engine.diplomacy import BROADCAST, OutgoingMessage
from src.env.controller import collect_outgoing_messages
from src.env.game_env import GameEnv
from src.players.claude_v0 import ClaudeV0Player
from src.players.claude_v1 import ClaudeV1Player
from tests import test_gemini_v1_scon_h19 as g
from tests import test_openai_v1_scon_6j7 as o
from tests.test_claude_v1_scon_jsn_6 import FakeClient, finalize, reply, use


def obs_for(num_players: int, seat: str = "p1"):
    env = GameEnv(num_players=num_players)
    obs, _ = env.reset(seed=3)
    return obs[seat]


def test_openai_v1_send_message_reaches_pop_outgoing_messages():
    client = o.FakeOpenAI(
        o.reply(o.call("send_message", {"to": "p2", "text": "ally?"}, "c1"), rid="r1"),
        o.finalize(),
    )
    player = o.OpenAIV1Player(client=client)
    player.get_orders(obs_for(3))
    first = client.requests[0]
    assert "send_message" in {t["name"] for t in first["tools"]}
    assert "not binding" in first["instructions"]
    assert collect_outgoing_messages(player) == [OutgoingMessage("p2", "ally?")]
    assert collect_outgoing_messages(player) == []


def test_openai_v1_two_player_offers_no_send_message():
    client = o.FakeOpenAI(o.finalize())
    o.OpenAIV1Player(client=client).get_orders(obs_for(2))
    assert "send_message" not in {t["name"] for t in client.requests[0]["tools"]}


def test_gemini_v1_send_message_reaches_pop_outgoing_messages():
    client = g.FakeGemini(
        g.reply(g.call("send_message", {"to": BROADCAST, "text": "peace"}, "c1")),
        g.finalize(),
    )
    player = g.GeminiV1Player(client=client)
    player.get_orders(obs_for(4))
    config = client.requests[0]["config"]
    names = {d.name for t in config.tools for d in t.function_declarations}
    assert "send_message" in names
    assert "not binding" in config.system_instruction
    assert collect_outgoing_messages(player) == [OutgoingMessage(BROADCAST, "peace")]
    assert collect_outgoing_messages(player) == []


def test_gemini_v1_two_player_offers_no_send_message():
    client = g.FakeGemini(g.finalize())
    g.GeminiV1Player(client=client).get_orders(obs_for(2))
    config = client.requests[0]["config"]
    assert "send_message" not in {d.name for t in config.tools for d in t.function_declarations}


def test_send_message_rejects_unknown_recipient_and_stays_silent():
    client = FakeClient(reply(use("send_message", {"to": "p9", "text": "hi"})), finalize())
    player = ClaudeV1Player(client=client)
    player.get_orders(obs_for(3))
    assert player.pop_outgoing_messages() == []


def test_claude_v0_plays_four_seats_and_sends_nothing():
    env = GameEnv(num_players=4, max_turns=4)
    obs, _ = env.reset(seed=5)
    players = {pid: ClaudeV0Player(client=FakeClient(*[finalize()] * 6)) for pid in env.agents}
    while env.agents:
        orders = {pid: players[pid].get_orders(obs[pid]) for pid in env.agents}
        assert all(collect_outgoing_messages(players[pid]) == [] for pid in env.agents)
        obs, _, _, _, _ = env.step(orders)
