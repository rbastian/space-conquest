"""Contract tests for the scon-dfw players piece: LLM v1 diplomacy (send_message
tool, prompt text, memory log, pop_outgoing_messages) and bots on 3-4 seats.

Builds against the engine piece (GameEnv(num_players=...), Message,
OutgoingMessage, collect_outgoing_messages). See specs/multiplayer_contract.md.
"""

from __future__ import annotations

import dataclasses
import json

import pytest

from src.engine.diplomacy import BROADCAST, Message, OutgoingMessage
from src.env.controller import collect_outgoing_messages
from src.env.game_env import GameEnv
from src.players.claude_v1 import ClaudeV1Player
from src.players.llm_v1_common import TurnMemory, build_system_prompt, tool_specs
from src.players.registry import create_controller
from tests.test_claude_v1_scon_jsn_6 import FakeClient, finalize, reply, use, user_text

SEND = "send_message"


def obs_for(num_players: int, seat: str = "p1", seed: int = 3):
    env = GameEnv(num_players=num_players)
    obs, _ = env.reset(seed=seed)
    return obs[seat]


def say(to: str, text: str, tool_id: str = "toolu_msg"):
    return reply(use(SEND, {"to": to, "text": text}, tool_id))


def tool_names(request) -> set[str]:
    return {t["name"] for t in request["tools"]}


def system_text(request) -> str:
    system = request["system"]
    return system if isinstance(system, str) else "\n".join(b["text"] for b in system)


# --- shared v1 layer ---------------------------------------------------------------


def test_tool_specs_offer_send_message_only_with_diplomacy():
    assert SEND not in {s.name for s in tool_specs(False)}
    assert SEND not in {s.name for s in tool_specs(True)}
    for memory in (False, True):
        specs = {s.name: s for s in tool_specs(memory, diplomacy=True)}
        assert SEND in specs
        assert set(specs[SEND].schema["properties"]) >= {"to", "text"}


def test_system_prompt_explains_non_binding_diplomacy_for_three_or_more():
    two = build_system_prompt(None)
    assert two == build_system_prompt(None, num_players=2)
    for n in (3, 4):
        text = build_system_prompt(None, num_players=n).lower()
        assert "diplomacy" in text or "message" in text
        assert "not binding" in text
        assert f"{n - 1} opponents" in text


def test_memory_log_records_received_and_sent_messages():
    obs = dataclasses.replace(
        obs_for(3),
        messages_received=(Message("p2", ("p1",), False, "truce until turn 9?", 2),),
        messages_sent=(Message("p1", ("p2", "p3"), True, "I attack nobody", 2),),
    )
    memory = TurnMemory()
    memory.record(obs, [])
    log = memory.section()
    assert "msg from p2: truce until turn 9?" in log
    assert "msg to all: I attack nobody" in log


# --- Claude v1 end to end with a fake client -----------------------------------------


def test_claude_v1_sends_a_message_through_the_tool_in_a_three_player_game():
    client = FakeClient(say("p2", "Let us both hit p3."), finalize())
    player = ClaudeV1Player(client=client)
    player.reset("p1", 3)
    orders = player.get_orders(obs_for(3))
    assert orders == []
    first = client.requests[0]
    assert SEND in tool_names(first)
    assert "not binding" in system_text(first).lower()
    assert collect_outgoing_messages(player) == [OutgoingMessage("p2", "Let us both hit p3.")]
    assert collect_outgoing_messages(player) == []


def test_claude_v1_two_player_requests_are_unchanged():
    client = FakeClient(finalize())
    player = ClaudeV1Player(client=client)
    player.reset("p1", 3)
    player.get_orders(obs_for(2))
    request = client.requests[0]
    assert SEND not in tool_names(request)
    assert system_text(request).startswith(build_system_prompt(None))
    assert "not binding" not in system_text(request).lower()


def test_three_player_llm_game_with_messages_runs_with_fake_clients():
    turns = 5
    p1_client = FakeClient(
        *[item for t in range(turns) for item in (say(BROADCAST, f"t{t} peace"), finalize())]
    )
    p2_client = FakeClient(*[finalize() for _ in range(turns)])
    controllers = {
        "p1": ClaudeV1Player(client=p1_client, memory=True),
        "p2": ClaudeV1Player(client=p2_client, memory=True),
        "p3": create_controller("bot:greedy", seed=3),
    }
    for pid, c in controllers.items():
        reset = getattr(c, "reset", None)
        if callable(reset):
            reset(pid, 3)
    env = GameEnv(num_players=3, max_turns=turns)
    obs, _ = env.reset(seed=3)
    while env.agents:
        orders = {pid: controllers[pid].get_orders(obs[pid]) for pid in env.agents}
        messages = {pid: collect_outgoing_messages(controllers[pid]) for pid in env.agents}
        assert messages["p3"] == []
        obs, _, _, _, _ = env.step(orders, messages=messages)
    # p2 received p1's broadcasts and saw them in its next requests.
    later = [user_text(r) for r in p2_client.requests[1:]]
    assert any("t0 peace" in text for text in later)
    assert any("msg from p1: t0 peace" in json.dumps(r) for r in p2_client.requests[1:])


# --- bots ------------------------------------------------------------------------------


@pytest.mark.parametrize("n", [3, 4])
@pytest.mark.parametrize("spec", ["bot:passive", "bot:greedy"])
def test_bots_play_many_seats_and_send_nothing(n, spec):
    env = GameEnv(num_players=n, max_turns=20)
    obs, _ = env.reset(seed=11)
    bots = {pid: create_controller(spec, seed=11) for pid in env.possible_agents}
    for pid, bot in bots.items():
        reset = getattr(bot, "reset", None)
        if callable(reset):
            reset(pid, 11)
    while env.agents:
        orders = {pid: bots[pid].get_orders(obs[pid]) for pid in env.agents}
        assert all(collect_outgoing_messages(bots[pid]) == [] for pid in env.agents)
        obs, _, _, _, _ = env.step(orders)
