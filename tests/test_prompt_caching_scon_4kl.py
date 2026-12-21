"""scon-4kl: prompt caching across claude:v1 and cache-friendly :memory prefix order.

Interface assumed by these tests
--------------------------------
``src.players.llm_v1_common``:
- ``LOG_TRIM_TARGET == 12_000`` next to ``LOG_CAP == 16_000`` and ``NOTES_CAP == 4_000``.
- ``build_user_message(obs, plan, None)`` is the stateless message, unchanged:
  ``Prior Plan:\\n{json}\\n\\nTactical Summary:\\n{json}\\n\\nObservation:\\n{json}``.
- ``build_user_message(obs, plan, memory)`` starts with ``"Memory:\\nEvent log:\\n" + log``
  (``log`` = the rendered event log, ``TurnMemory.meta()["memory_event_log"]`` after the
  call), then ``Notes:\\n{notes}``, then ends with exactly the stateless message. Order:
  Event log < Notes < Prior Plan < Tactical Summary < Observation.
- ``TurnMemory`` trimming: when the rendered log (marker included) exceeds ``LOG_CAP``,
  whole oldest entries are dropped until it is ``<= LOG_TRIM_TARGET`` or one entry is left
  (then still ``<= LOG_CAP``); marker ``[turns 1-N omitted]``. Between trims the log only
  grows by appending (the previous log is a prefix of the next one).
``ClaudeV1Player`` requests (``cache_control`` = ``{"type": "ephemeral"}``):
- system block: breakpoint. Last entry of ``tools``: breakpoint; no other tool has one.
- ``:memory`` with a non-empty event log: ``messages[0]["content"]`` is a list of exactly
  two text blocks. Block 1 (breakpoint) holds ``Memory:\\nEvent log:\\n{log}`` and nothing from
  Notes/Prior Plan/...; the blocks joined with "" equal ``build_user_message(...)``. Block 2
  has no breakpoint. With stateless or an empty (turn 1) log the first message carries no
  breakpoint.
- From the 2nd request of a turn on, the last block of the last (user) message is a
  breakpoint (also a nudge: it is then a list holding one text block ``FINALIZE_NUDGE``);
  no other message after ``messages[0]`` has one.
- Every request has at most 4 breakpoints over system + tools + messages.
No network.
"""

from __future__ import annotations

from typing import Any

import pytest

from src.players import llm_v1_common as common
from src.players.claude_v1 import ClaudeV1Player
from tests import test_claude_v1_scon_jsn_6 as cl
from tests import test_rolling_memory_scon_9lz as mem
from tests.test_rolling_memory_scon_9lz import fake_env  # noqa: F401  (autouse fixture)

EPH = {"type": "ephemeral"}


def count_cc(node: Any) -> int:
    if isinstance(node, dict):
        own = 1 if "cache_control" in node else 0
        return own + sum(count_cc(v) for v in node.values())
    if isinstance(node, list):
        return sum(count_cc(v) for v in node)
    return 0


def total_cc(request: dict[str, Any]) -> int:
    return count_cc(request["system"]) + count_cc(request["tools"]) + count_cc(request["messages"])


def blocks(content: Any) -> list[dict[str, Any]]:
    assert isinstance(content, list), content
    return content


def joined(content: Any) -> str:
    if isinstance(content, str):
        return content
    return "".join(b["text"] for b in content)


def build(**kwargs: Any) -> tuple[ClaudeV1Player, Any]:
    client = cl.FakeClient()
    return ClaudeV1Player(client=client, **kwargs), client


def finalize_msg(notes: str | None = None, turn: int = 1) -> Any:
    payload: dict[str, Any] = {"orders": [mem.order(turn)], "plan": cl.plan_payload()}
    if notes is not None:
        payload["notes"] = notes
    return cl.reply(cl.use("finalize_turn", payload, "toolu_final"))


def play_memory_turns(player: ClaudeV1Player, client: Any, n: int) -> None:
    for t in range(1, n + 1):
        client.replies.append(finalize_msg(notes=f"N{t}", turn=t))
        player.get_orders(mem.rich_obs(t))


def multi_round_turn(player: ClaudeV1Player, client: Any, obs: Any, rounds: int) -> None:
    for i in range(rounds - 1):
        client.replies.append(
            cl.reply(cl.use("find_route", {"from_star": "A", "to_star": "C"}, f"toolu_r{i}"))
        )
    client.replies.append(finalize_msg())
    player.get_orders(obs)


# --- Criterion 1: stateless message unchanged ---------------------------------


def test_criterion_1_stateless_message_is_byte_for_byte_the_old_layout():
    obs = mem.rich_obs(3)
    plan = common.Plan()
    import json
    from dataclasses import asdict

    from src.env.observation import observation_to_dict
    from src.players.tactical import compute_tactical_summary

    expected = (
        f"Prior Plan:\n{json.dumps(asdict(plan), separators=(',', ':'))}\n\n"
        f"Tactical Summary:\n{json.dumps(compute_tactical_summary(obs), separators=(',', ':'))}\n\n"
        f"Observation:\n{json.dumps(observation_to_dict(obs), separators=(',', ':'))}"
    )
    assert common.build_user_message(obs, plan, None) == expected
    assert common.build_user_message(obs, plan) == expected


# --- Criterion 2: memory prefix order, all providers --------------------------


def filled_memory() -> common.TurnMemory:
    memory = common.TurnMemory()
    for t in (1, 2):
        memory.record(mem.rich_obs(t), [])
    memory.notes = "MY-NOTES"
    return memory


def test_criterion_2_build_user_message_puts_event_log_first():
    obs = mem.rich_obs(3)
    plan = common.Plan()
    stateless = common.build_user_message(obs, plan, None)
    memory = filled_memory()
    message = common.build_user_message(obs, plan, memory)
    log = memory.meta()["memory_event_log"]
    assert log
    assert message.startswith(f"Memory:\nEvent log:\n{log}")
    assert message.endswith(stateless)
    positions = [
        message.index("Event log:"),
        message.index("Notes:\nMY-NOTES"),
        message.index("Prior Plan:"),
        message.index("Tactical Summary:"),
        message.index("Observation:"),
    ]
    assert positions == sorted(positions)
    assert message.count("Event log:") == 1 and message.count("Notes:") == 1


def test_criterion_2_empty_log_and_notes_still_have_both_sections_in_order():
    obs = mem.rich_obs(1)
    message = common.build_user_message(obs, common.Plan(), common.TurnMemory())
    assert message.startswith("Memory:\nEvent log:\n")
    assert message.index("Event log:") < message.index("Notes:") < message.index("Prior Plan:")


def test_criterion_2_every_provider_sends_the_cache_friendly_order():
    messages = []
    for name in ("claude", "openai", "gemini"):
        s = mem.Seat(name)
        s.build(memory=True)
        for t in range(1, 4):
            _, message = s.turn(mem.rich_obs(t), mem.finalize_payload(mem.order(t), notes=f"n{t}"))
        log = s.player.last_turn_meta()["memory_event_log"]
        assert message.startswith(f"Memory:\nEvent log:\n{log}")
        assert (
            message.index("Event log:")
            < message.index("Notes:\nn2")
            < message.index("Prior Plan:")
            < message.index("Tactical Summary:")
            < message.index("Observation:")
        )
        messages.append(message)
    assert messages[0] == messages[1] == messages[2]


# --- Criterion 3: chunked trimming --------------------------------------------


def test_criterion_3_constants():
    assert common.LOG_CAP == 16_000
    assert common.NOTES_CAP == 4_000
    assert common.LOG_TRIM_TARGET == 12_000


def run_memory(turns: int, filler: int) -> list[str]:
    memory = common.TurnMemory()
    logs = []
    for t in range(1, turns + 1):
        memory.section()  # what a request at turn t would render
        logs.append(memory.meta()["memory_event_log"])
        memory.record(mem.rich_obs(t, filler=filler), [])
    return logs


def test_criterion_3_trim_goes_down_to_target_and_never_exceeds_cap():
    logs = run_memory(150, filler=12)
    assert all(len(log) <= common.LOG_CAP for log in logs)
    trims = [i for i in range(1, len(logs)) if not logs[i].startswith(logs[i - 1])]
    assert trims, "the log never exceeded the cap in this scenario"
    for i in trims:
        assert len(logs[i]) <= common.LOG_TRIM_TARGET, (i, len(logs[i]))
        assert "[turns 1-" in logs[i].splitlines()[0]


def test_criterion_3_turns_after_a_trim_append_without_dropping_again():
    logs = run_memory(150, filler=12)
    trims = [i for i in range(1, len(logs)) if not logs[i].startswith(logs[i - 1])]
    assert len(trims) >= 2
    gaps = [b - a for a, b in zip(trims, trims[1:], strict=False)]
    assert min(gaps) >= 3, gaps  # old behaviour drops on every single turn
    for i in range(trims[0] + 1, len(logs)):
        if i not in trims:
            assert logs[i].startswith(logs[i - 1])
    # a trim only happens when appending would have exceeded the cap
    for i in trims:
        assert len(logs[i - 1]) <= common.LOG_CAP


def test_criterion_3_marker_names_the_newest_dropped_turn_and_whole_turns_only():
    n = 150
    logs = run_memory(n, filler=12)
    log = logs[-1]
    marker = mem.re.findall(r"\[turns 1-(\d+) omitted\]", log)
    assert len(marker) == 1
    dropped = int(marker[0])
    for t in range(1, n):
        present = [mem.has(log, x) for x in (20000 + t, 30000 + t, 40000 + t, 6000 + t)]
        assert (not any(present)) if t <= dropped else all(present), t


def test_criterion_3_single_entry_over_target_is_kept_up_to_the_cap():
    memory = common.TurnMemory()
    memory.record(mem.rich_obs(1, filler=200), [])
    memory.record(mem.rich_obs(2, filler=200), [])
    memory.section()
    one = memory.meta()["memory_event_log"]
    assert common.LOG_TRIM_TARGET < len(one) <= common.LOG_CAP  # scenario sanity
    assert mem.has(one, 20002) and not mem.has(one, 20001)
    assert "[turns 1-1 omitted]" in one


def test_criterion_3_under_cap_nothing_is_dropped():
    logs = run_memory(5, filler=0)
    assert "omitted" not in logs[-1]


# --- Criterion 4: claude:v1 breakpoints ---------------------------------------


def test_criterion_4a_system_block_has_breakpoint():
    for memory in (False, True):
        player, client = build(memory=memory)
        player.get_orders(mem.rich_obs(1))
        assert client.requests[0]["system"][0]["cache_control"] == EPH


def test_criterion_4b_only_the_last_tool_has_breakpoint():
    for memory in (False, True):
        player, client = build(memory=memory)
        for t in (1, 2, 3):
            player.get_orders(mem.rich_obs(t))
        for request in client.requests:
            tools = request["tools"]
            assert len(tools) == 3
            assert tools[-1]["name"] == "finalize_turn"
            assert tools[-1]["cache_control"] == EPH
            assert all("cache_control" not in tool for tool in tools[:-1])
        assert all("cache_control" not in tool for tool in player._tools[:-1])
        assert count_cc(player._tools) == 1


def test_criterion_4b_module_level_tool_definitions_are_not_mutated():
    from src.players import claude_v1

    player, _ = build()
    player.get_orders(mem.rich_obs(1))
    assert count_cc(claude_v1.TOOLS) == 0


def test_criterion_4c_event_log_block_is_cached_when_memory_log_is_non_empty():
    player, client = build(memory=True)
    play_memory_turns(player, client, 3)
    for request in client.requests[1:]:
        content = blocks(request["messages"][0]["content"])
        assert [b["type"] for b in content] == ["text", "text"]
        assert content[0]["cache_control"] == EPH
        assert "cache_control" not in content[1]
        assert content[0]["text"].startswith("Memory:\nEvent log:\n")
        for later in ("Notes:", "Prior Plan:", "Tactical Summary:", "Observation:"):
            assert later not in content[0]["text"]
            assert later in content[1]["text"]
        assert total_cc(request) == 3


def test_criterion_4c_cached_block_text_equals_log_and_blocks_rejoin_to_the_message():
    import json

    from src.env.observation import observation_to_dict

    player, client = build(memory=True)
    play_memory_turns(player, client, 3)
    content = blocks(client.requests[2]["messages"][0]["content"])
    log = content[0]["text"][len("Memory:\nEvent log:\n") :].rstrip("\n")
    assert mem.has(log, 5001) and mem.has(log, 5002) and not mem.has(log, 5003)
    message = joined(content)
    assert message.index("Notes:\nN2") < message.index("Prior Plan:")
    obs_json = json.dumps(observation_to_dict(mem.rich_obs(3)), separators=(",", ":"))
    assert message.endswith(f"Observation:\n{obs_json}")


def test_criterion_4c_cached_prefix_is_stable_between_turns():
    player, client = build(memory=True)
    play_memory_turns(player, client, 4)
    first = [blocks(r["messages"][0]["content"])[0]["text"] for r in client.requests[1:]]
    for older, newer in zip(first, first[1:], strict=False):
        assert newer.startswith(older)


def test_criterion_4c_no_message_breakpoint_when_stateless_or_log_empty():
    player, client = build()
    player.get_orders(mem.rich_obs(1))
    assert count_cc(client.requests[0]["messages"]) == 0
    assert total_cc(client.requests[0]) == 2
    player, client = build(memory=True)
    player.get_orders(mem.rich_obs(1))  # turn 1: empty event log
    request = client.requests[0]
    assert count_cc(request["messages"]) == 0
    assert total_cc(request) == 2
    assert joined(request["messages"][0]["content"]).startswith("Memory:\nEvent log:\n")


@pytest.mark.parametrize("memory", [False, True])
def test_criterion_4d_latest_tool_result_block_has_breakpoint(memory):
    player, client = build(memory=memory)
    if memory:
        play_memory_turns(player, client, 1)
    n_before = len(client.requests)
    multi_round_turn(player, client, mem.rich_obs(2), rounds=3)
    requests = client.requests[n_before:]
    assert len(requests) == 3
    assert count_cc(requests[0]["messages"]) == (1 if memory else 0)
    for request in requests[1:]:
        last = request["messages"][-1]
        assert last["role"] == "user"
        assert blocks(last["content"])[-1]["type"] == "tool_result"
        assert blocks(last["content"])[-1]["cache_control"] == EPH
        assert count_cc(request["messages"][1:]) == 1  # only the latest tool-round one


def test_criterion_4d_earlier_tool_round_breakpoint_is_removed():
    player, client = build(memory=True)
    play_memory_turns(player, client, 1)
    n_before = len(client.requests)
    multi_round_turn(player, client, mem.rich_obs(2), rounds=4)
    third = client.requests[n_before + 2]
    assert len(third["messages"]) == 5
    assert count_cc(third["messages"][1:4]) == 0
    assert count_cc(third["messages"][4]) == 1


def test_criterion_4d_nudge_message_carries_the_breakpoint():
    player, client = build()
    client.replies.append(cl.reply(_text("thinking"), stop="end_turn"))
    client.replies.append(finalize_msg())
    player.get_orders(mem.rich_obs(1))
    request = client.requests[1]
    last = request["messages"][-1]
    assert last["role"] == "user"
    content = blocks(last["content"])
    assert content[-1]["type"] == "text" and content[-1]["text"] == common.FINALIZE_NUDGE
    assert content[-1]["cache_control"] == EPH
    assert total_cc(request) == 3


def _text(text: str) -> Any:
    from anthropic.types import TextBlock

    return TextBlock(type="text", text=text)


# --- Criterion 5: never more than 4 breakpoints -------------------------------


@pytest.mark.parametrize("memory", [False, True])
@pytest.mark.parametrize("rounds", [1, 2, 3, 4, 5])
def test_criterion_5_at_most_four_breakpoints_per_request(memory, rounds):
    player, client = build(memory=memory, max_tool_rounds=rounds)
    for t in (1, 2, 3):
        multi_round_turn(player, client, mem.rich_obs(t), rounds=rounds)
    assert len(client.requests) == 3 * rounds
    for request in client.requests:
        assert 2 <= total_cc(request) <= 4
    if rounds >= 3 and memory:
        assert total_cc(client.requests[-1]) == 4
    if rounds >= 3 and not memory:
        assert total_cc(client.requests[-1]) == 3


def test_criterion_5_nudge_after_tool_rounds_stays_within_four():
    player, client = build(memory=True, max_tool_rounds=5)
    play_memory_turns(player, client, 2)
    client.replies.append(cl.reply(cl.use("find_route", {"from_star": "A", "to_star": "C"}, "t1")))
    client.replies.append(cl.reply(_text("hmm"), stop="end_turn"))
    client.replies.append(cl.reply(cl.use("find_route", {"from_star": "A", "to_star": "C"}, "t2")))
    client.replies.append(finalize_msg())
    player.get_orders(mem.rich_obs(3))
    for request in client.requests[2:]:
        assert total_cc(request) <= 4
