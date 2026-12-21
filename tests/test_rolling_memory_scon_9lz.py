"""scon-9lz: opt-in rolling memory (``:memory``) for claude:v1, openai:v1 and gemini:v1.

Interface assumed by these tests
--------------------------------
Registry (``src.players.registry.create_controller``):
- Specs take the optional trailing suffixes ``:memory`` and ``:lessons`` in either
  order, each at most once, with or without a model (``claude:v1:opus:memory:lessons``,
  ``openai:v1:memory`` ...). The player class and model equal those of the spec without
  the suffixes. A duplicated suffix, or any ``:memory`` on ``claude:v0``, raises
  ``ValueError`` whose message contains the full spec string.
Players (``ClaudeV1Player``, ``OpenAIV1Player``, ``GeminiV1Player``):
- Constructor keyword ``memory: bool = False`` and public attribute ``memory: bool``.
- With memory on, the user message of every turn is exactly the stateless message
  (``llm_v1_common.build_user_message(obs, plan)`` with the pruned prior Plan) followed
  preceded (scon-4kl reorder) by a ``Memory:`` section holding the rendered event log,
  then the notes. The section is present from turn 1 (empty log, empty notes).
- ``last_turn_meta()`` adds ``memory_event_log`` (a ``str``: exactly the event-log text
  sent in that turn's message, ``""`` allowed when there is nothing yet) and
  ``memory_notes`` (a ``str``: the notes stored after that turn's ``finalize_turn``,
  i.e. what the next turn will show; ``""`` when none). With memory off neither key exists.
- The event log holds one entry per past turn, oldest first. The entry of turn t is built
  from the observation of turn t and the orders sent in turn t. It shows:
  * every combat in ``obs.combats_last_turn``: star id, ``attacker_ships``,
    ``defender_ships``, ``attacker_survivors``, ``defender_survivors`` (as plain
    integers), the ``winner`` string, and the phrase ``control changed`` when
    ``control_before != control_after``, else ``control unchanged`` (case-insensitive);
  * every opponent-owned star in ``obs.stars`` with its star id, and its ship count
    when ``ships`` is not None;
  * every entry of ``obs.hyperspace_losses_last_turn`` (its ``ships`` as an integer);
  * every entry of ``obs.rebellions_last_turn`` (its ``garrison_before`` and
    ``rebel_ships`` as integers);
  * the sanitized orders actually returned by ``get_orders`` (their ``ships`` as integers).
  Nothing else about stars/fleets (no hidden stars).
- When over 16,000 characters, whole oldest entries are dropped and a single line
  ``[turns 1-N omitted]`` (N = number of the newest dropped turn) is shown; the rendered
  log (marker included) is at most 16,000 characters.
- ``finalize_turn`` gets an optional ``notes`` property ``{"type": "string", ...}``
  (not in ``required``) only when memory is on. Stored notes are the first 4,000
  characters of the string. Missing or non-string notes keep the previous notes. (The
  warning text for non-string notes is not tested: ``finalize_turn`` returns no tool
  result on a successful turn.)
- System prompt with memory on: the stateless prompt (incl. lessons section) plus a short
  addition (at most 600 characters) that mentions "memory" and "notes".
- ``reset()`` clears event log and notes.
- The hidden-fleet part of AC3/AC4 cannot be tested: ``ObservedFleet`` carries no owner and
  ``PlayerObservation.fleets`` only ever holds the player's own fleets.

No test calls the network.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import re
from pathlib import Path
from typing import Any

import anthropic
import openai
import pytest

from src.env.observation import ObservedStar, PlayerObservation
from src.learn.lessons import LESSONS_PATH_ENV, format_lessons_section, render_lessons
from src.players import llm_v1_common as common
from src.players.claude_v1 import ClaudeV1Player
from src.players.gemini_v1 import GeminiV1Player
from src.players.openai_v1 import OpenAIV1Player
from src.players.registry import create_controller as _create_controller
from tests import test_claude_v1_scon_jsn_6 as cl
from tests import test_gemini_v1_scon_h19 as ge
from tests import test_openai_v1_scon_6j7 as oa

BULLETS = ["Keep enough ships at home to beat the largest visible enemy stack.", "Scout first."]
SYSTEM_PROMPT_SHA = "3ad072ba67dc303074ad03e12049380624e1ac83999a04eaca0a136361cc854a"
TOOL_SPECS_SHA = "79f61b04b550f8818c4803708a210e6df06b5154ab8bc95346c95d5637754f7e"
LOG_CAP = 16_000
NOTES_CAP = 4_000


def create_controller(spec: str) -> Any:
    return _create_controller(spec)


@pytest.fixture(autouse=True)
def fake_env(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-real")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-real")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.setattr(anthropic, "Anthropic", lambda *a, **k: cl.FakeClient())
    monkeypatch.setattr(openai, "OpenAI", lambda *a, **k: oa.FakeOpenAI())
    monkeypatch.setattr(ge.genai, "Client", lambda *a, **k: ge.FakeGemini())


@pytest.fixture
def lessons_file(monkeypatch, tmp_path) -> Path:
    path = tmp_path / "lessons.md"
    path.write_text(render_lessons(BULLETS), encoding="utf-8")
    monkeypatch.setenv(LESSONS_PATH_ENV, str(path))
    return path


# --- Provider adapters --------------------------------------------------------


class Seat:
    """One provider with a fake client, driven through the same few operations."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.cls: Any = {
            "claude": ClaudeV1Player,
            "openai": OpenAIV1Player,
            "gemini": GeminiV1Player,
        }[name]
        self.fake: Any = {
            "claude": cl.FakeClient,
            "openai": oa.FakeOpenAI,
            "gemini": ge.FakeGemini,
        }[name]()
        self.player: Any = None

    def build(self, **kwargs: Any) -> Any:
        self.player = self.cls(client=self.fake, **kwargs)
        return self.player

    def finalize_reply(self, payload: dict[str, Any]) -> Any:
        if self.name == "claude":
            return cl.reply(cl.use("finalize_turn", payload, "toolu_final"))
        if self.name == "openai":
            return oa.reply(oa.call("finalize_turn", payload, "call_final"))
        return ge.reply(ge.call("finalize_turn", payload, "call_final"))

    def user_message(self, request: dict[str, Any]) -> str:
        if self.name == "claude":
            content = request["messages"][0]["content"]
            if isinstance(content, str):
                return content
            return "".join(block["text"] for block in content)
        if self.name == "openai":
            return oa.user_texts(request)[0]
        return ge.texts(ge.contents(request)[0])

    def system(self, request: dict[str, Any]) -> str:
        if self.name == "claude":
            blocks = request["system"]
            assert len(blocks) == 1
            return blocks[0]["text"]
        if self.name == "openai":
            return request["instructions"]
        return ge.system_text(request)

    def tools(self, request: dict[str, Any]) -> dict[str, dict[str, Any]]:
        """Map tool name to its JSON schema."""
        if self.name == "claude":
            return {t["name"]: t["input_schema"] for t in request["tools"]}
        if self.name == "openai":
            return {t["name"]: t["parameters"] for t in request["tools"]}
        return {d.name: d.parameters_json_schema for d in ge.declarations(request)}

    def turn(
        self, obs: PlayerObservation, payload: dict[str, Any] | None = None
    ) -> tuple[list, str]:
        """Play one turn finalizing with `payload`; return (orders, user message sent)."""
        self.fake.replies.append(self.finalize_reply(payload or finalize_payload()))
        before = len(self.fake.requests)
        orders = self.player.get_orders(obs)
        assert len(self.fake.requests) > before
        return orders, self.user_message(self.fake.requests[before])


@pytest.fixture(params=["claude", "openai", "gemini"])
def seat(request) -> Seat:
    return Seat(request.param)


def finalize_payload(*orders: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {"orders": list(orders), "plan": cl.plan_payload(), **extra}


# --- Observations -------------------------------------------------------------


def combat_event(t: int, *, control_after: str = "p2", filler: int = 0) -> list[dict[str, Any]]:
    events = [
        {
            "star_id": "C",
            "star_name": "C",
            "combat_type": "fleet",
            "attacker": "p1",
            "defender": "p2",
            "attacker_ships": 20000 + t,
            "defender_ships": 30000 + t,
            "winner": "p2",
            "attacker_survivors": 0,
            "defender_survivors": 40000 + t,
            "attacker_losses": 20000 + t,
            "defender_losses": 10,
            "control_before": "p2",
            "control_after": control_after,
            "simultaneous": False,
            "arriving_fleets": [],
        }
    ]
    for i in range(filler):
        events.append(
            {
                **events[0],
                "star_id": "E",
                "attacker_ships": 100 + i,
                "defender_ships": 200 + i,
                "defender_survivors": 150 + i,
                "attacker_losses": 100 + i,
            }
        )
    return events


def rich_obs(
    t: int, *, a_ships: int = 9000, filler: int = 0, control_after: str = "p2"
) -> PlayerObservation:
    """Turn t: a combat, enemy sighting, hyperspace loss and rebellion, all with unique numbers."""
    stars = (
        cl.mine("A", 0, 0, a_ships, 4, is_home=True),
        cl.mine("B", 1, 1, 5, 2),
        ObservedStar("C", "C", 5, 5, True, "opponent", 3, 6000 + t, False),
        cl.unseen("D", 9, 8),
    )
    return dataclasses.replace(
        cl.observe(*stars, turn=t),
        combats_last_turn=combat_event(t, filler=filler, control_after=control_after),
        hyperspace_losses_last_turn=[
            {"fleet_id": "f1", "owner": "p1", "ships": 7000 + t, "origin": "A", "dest": "D"}
        ],
        rebellions_last_turn=[
            {
                "star": "B",
                "star_name": "B",
                "owner": "p1",
                "ru": 2,
                "garrison_before": 8500 + t,
                "rebel_ships": 8000 + t,
                "outcome": "rebels_win",
                "garrison_after": 0,
                "rebel_survivors": 1,
            }
        ],
    )


def order(t: int) -> dict[str, Any]:
    return cl.move("A", "B", 5000 + t)


def has(text: str, number: int) -> bool:
    return re.search(rf"(?<!\d){number}(?!\d)", text) is not None


def at(text: str, number: int) -> int:
    match = re.search(rf"(?<!\d){number}(?!\d)", text)
    assert match, f"{number} not in log"
    return match.start()


def memory_part(message: str) -> str:
    head = message.split("Prior Plan:", 1)[0]  # scon-4kl: memory now comes first
    assert head.startswith("Memory:")
    return head.split("Memory:", 1)[1]


def play_rich(seat: Seat, turns: int, **kwargs: Any) -> str:
    """Play rich turns 1..turns-1 then turn `turns`; return the last user message."""
    seat.build(memory=True)
    message = ""
    for t in range(1, turns + 1):
        _, message = seat.turn(rich_obs(t, **kwargs), finalize_payload(order(t)))
    return message


# --- Criterion 1: spec parsing ------------------------------------------------

PLAIN = {"claude": "claude:v1", "openai": "openai:v1", "gemini": "gemini:v1"}
CLASSES = {"claude": ClaudeV1Player, "openai": OpenAIV1Player, "gemini": GeminiV1Player}
MODEL_ALIAS = {"claude": "opus", "openai": "sol", "gemini": "hydrogen"}


@pytest.mark.parametrize("provider", ["claude", "openai", "gemini"])
@pytest.mark.parametrize(
    "suffix, memory, lessons",
    [
        (":memory", True, False),
        (":memory:lessons", True, True),
        (":lessons:memory", True, True),
        (":lessons", False, True),
        ("", False, False),
    ],
)
@pytest.mark.parametrize("with_model", [False, True])
def test_criterion_1_memory_specs_accepted_in_any_order(
    lessons_file, provider, suffix, memory, lessons, with_model
):
    plain = PLAIN[provider] + (f":{MODEL_ALIAS[provider]}" if with_model else "")
    player = create_controller(plain + suffix)
    base = create_controller(plain)
    assert type(player) is CLASSES[provider]
    assert player.model == base.model
    assert player.memory is memory
    assert base.memory is False
    assert (player.lessons == BULLETS) is lessons
    assert (player.lessons is None) is (not lessons)


@pytest.mark.parametrize(
    "spec",
    [
        "claude:v1:memory:memory",
        "claude:v1:opus:memory:memory",
        "claude:v1:opus:lessons:lessons",
        "claude:v1:opus:memory:lessons:memory",
        "claude:v1:opus:lessons:memory:lessons",
        "openai:v1:memory:memory",
        "openai:v1:sol:lessons:memory:memory",
        "openai:v1:lessons:lessons",
        "gemini:v1:memory:memory",
        "gemini:v1:hydrogen:memory:lessons:memory",
        "gemini:v1:lessons:lessons",
    ],
)
def test_criterion_1_duplicated_suffix_raises_naming_the_spec(lessons_file, spec):
    with pytest.raises(ValueError, match=re.escape(spec)):
        create_controller(spec)


@pytest.mark.parametrize(
    "spec",
    [
        "claude:v0:memory",
        "claude:v0:opus:memory",
        "claude:v0:memory:lessons",
        "claude:v0:opus:lessons:memory",
    ],
)
def test_criterion_1_memory_on_claude_v0_raises_naming_the_spec(lessons_file, spec):
    with pytest.raises(ValueError, match=re.escape(spec)):
        create_controller(spec)


def test_criterion_1_constructors_default_to_memory_off():
    for seat_name in ("claude", "openai", "gemini"):
        assert Seat(seat_name).build().memory is False


# --- Criterion 2: stateless v1 is unchanged -----------------------------------


def test_criterion_2_module_prompt_and_tool_specs_are_byte_identical():
    assert hashlib.sha256(common.SYSTEM_PROMPT.encode()).hexdigest() == SYSTEM_PROMPT_SHA
    dump = json.dumps(
        [[s.name, s.description, s.schema] for s in common.TOOL_SPECS], sort_keys=True
    )
    assert hashlib.sha256(dump.encode()).hexdigest() == TOOL_SPECS_SHA


@pytest.mark.parametrize("explicit", [False, True])
def test_criterion_2_stateless_prompt_tools_message_and_meta_are_unchanged(seat, explicit):
    player = seat.build(memory=False) if explicit else seat.build()
    obs = rich_obs(3)
    expected_message = common.build_user_message(obs, common.prune_expired_intents(player.plan, 3))
    _, message = seat.turn(obs)
    request = seat.fake.requests[-1]
    assert message == expected_message
    assert "Memory:" not in message
    assert seat.system(request) == common.SYSTEM_PROMPT
    tools = seat.tools(request)
    assert set(tools) == {"find_route", "simulate_combat", "finalize_turn"}
    by_name = {s.name: s.schema for s in common.TOOL_SPECS}
    assert tools["finalize_turn"]["properties"].keys() == {"orders", "plan"}
    assert tools["finalize_turn"]["required"] == ["orders", "plan"]
    assert tools["find_route"] == by_name["find_route"]
    assert tools["simulate_combat"] == by_name["simulate_combat"]
    meta = player.last_turn_meta()
    assert "memory_event_log" not in meta and "memory_notes" not in meta


def test_criterion_2_stateless_lessons_prompt_is_unchanged(seat, lessons_file):
    seat.build(lessons=BULLETS)
    seat.turn(rich_obs(2))
    expected = common.SYSTEM_PROMPT + "\n\n" + format_lessons_section(BULLETS)
    assert seat.system(seat.fake.requests[-1]) == expected


# --- Memory-on prompt, schema, message layout ---------------------------------


def test_memory_on_system_prompt_adds_one_short_sentence(seat):
    seat.build(memory=True)
    seat.turn(rich_obs(2))
    system = seat.system(seat.fake.requests[-1])
    assert system != common.SYSTEM_PROMPT
    assert common.SYSTEM_PROMPT in system
    extra = system.replace(common.SYSTEM_PROMPT, "", 1)
    assert 0 < len(extra.strip()) <= 600
    assert "memory" in extra.lower() and "notes" in extra.lower()


def test_memory_on_keeps_lessons_section_in_system_prompt(seat, lessons_file):
    seat.build(memory=True, lessons=BULLETS)
    seat.turn(rich_obs(2))
    system = seat.system(seat.fake.requests[-1])
    assert format_lessons_section(BULLETS) in system
    assert common.SYSTEM_PROMPT in system


def test_memory_on_finalize_schema_gets_optional_string_notes_only(seat):
    seat.build(memory=True)
    seat.turn(rich_obs(2))
    tools = seat.tools(seat.fake.requests[-1])
    stateless = {s.name: s.schema for s in common.TOOL_SPECS}
    final = tools["finalize_turn"]
    assert final["properties"]["notes"]["type"] == "string"
    assert final["properties"]["notes"].get("description")
    assert final["required"] == ["orders", "plan"]
    for key in ("orders", "plan"):
        assert final["properties"][key] == stateless["finalize_turn"]["properties"][key]
    assert tools["find_route"] == stateless["find_route"]
    assert tools["simulate_combat"] == stateless["simulate_combat"]


def test_memory_on_message_is_stateless_message_plus_memory_section(seat):
    player = seat.build(memory=True)
    obs = rich_obs(1)
    stateless = common.build_user_message(obs, common.prune_expired_intents(player.plan, 1))
    _, message = seat.turn(obs, finalize_payload(order(1), notes="NOTES-ONE"))
    assert message.endswith(stateless)
    assert message.startswith("Memory:")
    assert "NOTES-ONE" not in message  # nothing was written yet on turn 1
    obs2 = rich_obs(2)
    stateless2 = common.build_user_message(obs2, common.prune_expired_intents(player.plan, 2))
    _, message2 = seat.turn(obs2)
    assert message2.endswith(stateless2)
    section = memory_part(message2)
    log = player.last_turn_meta()["memory_event_log"]
    assert log and section.index(log) < section.index("NOTES-ONE")


# --- Criterion 3: one entry per past turn -------------------------------------


def test_criterion_3_turn_n_message_has_one_entry_per_turns_1_to_n_minus_1(seat):
    n = 6
    message = play_rich(seat, n)
    log = seat.player.last_turn_meta()["memory_event_log"]
    assert log in memory_part(message)
    positions = []
    for t in range(1, n):
        # combat before/after counts, enemy star count, losses, rebellion, sent order
        for number in (
            20000 + t,
            30000 + t,
            40000 + t,
            6000 + t,
            7000 + t,
            8000 + t,
            8500 + t,
            5000 + t,
        ):
            assert has(log, number), (t, number)
        positions.append(max(at(log, x) for x in (20000 + t, 5000 + t)))
    assert positions == sorted(positions)  # oldest first
    # entry t is not mixed with entry t+1
    for t in range(1, n - 1):
        assert max(
            at(log, x)
            for x in (20000 + t, 30000 + t, 40000 + t, 6000 + t, 7000 + t, 8000 + t, 5000 + t)
        ) < min(
            at(log, x)
            for x in (
                20000 + t + 1,
                30000 + t + 1,
                6000 + t + 1,
                7000 + t + 1,
                8000 + t + 1,
                5000 + t + 1,
            )
        )
    # the current turn's own observation is not logged yet
    for number in (20000 + n, 6000 + n, 7000 + n, 5000 + n):
        assert not has(log, number)
    assert re.search(r"\bC\b", log)  # the combat / enemy star id
    assert "p2" in log  # winner


def test_criterion_3_first_turn_has_an_empty_event_log(seat):
    seat.build(memory=True)
    seat.turn(rich_obs(1))
    log = seat.player.last_turn_meta()["memory_event_log"]
    assert isinstance(log, str)
    for number in (20001, 6001, 7001, 8001, 5001):
        assert not has(log, number)


def test_criterion_3_control_change_is_marked(seat):
    seat.build(memory=True)
    seat.turn(rich_obs(1, control_after="p1"))
    seat.turn(rich_obs(2, control_after="p2"))
    seat.turn(rich_obs(3))
    log = seat.player.last_turn_meta()["memory_event_log"].lower()
    assert "control changed" in log
    assert "control unchanged" in log
    assert log.index("control changed") < log.index("control unchanged")


def test_criterion_3_entry_holds_only_the_orders_actually_sent(seat):
    obs = rich_obs(1, a_ships=500)
    seat.build(memory=True, max_tool_rounds=1)
    # Over-commitment and an unknown star: sanitized on the last round.
    bad = finalize_payload(cl.move("A", "B", 99999), cl.move("A", "Z", 77777))
    orders, _ = seat.turn(obs, bad)
    assert [(o.from_star, o.to_star, o.ships) for o in orders] == [("A", "B", 500)]
    seat.turn(rich_obs(2, a_ships=500))
    log = seat.player.last_turn_meta()["memory_event_log"]
    assert has(log, 500)
    assert not has(log, 99999) and not has(log, 77777)


# --- Criterion 4: fog of war --------------------------------------------------


def test_criterion_4_hidden_stars_never_appear_in_the_event_log(seat):
    seat.build(memory=True)
    for t in range(1, 5):
        obs = rich_obs(t)
        hidden = (cl.unseen("R", 11, 9), cl.unseen("Q", 10, 9))
        # a visited neutral star and an unvisited star that is really enemy-owned in the
        # ground truth: the observation shows neither as an opponent.
        seen_npc = ObservedStar("E", "E", 3, 3, True, "npc", 2, None, False)
        obs = dataclasses.replace(obs, stars=obs.stars + hidden + (seen_npc,))
        seat.turn(obs, finalize_payload(order(t)))
    seat.turn(dataclasses.replace(rich_obs(5), stars=rich_obs(5).stars + (cl.unseen("R", 11, 9),)))
    log = seat.player.last_turn_meta()["memory_event_log"]
    assert re.search(r"\bC\b", log)
    assert not re.search(r"\b[RQ]\b", log)
    assert not re.search(r"\bD\b", log)  # unvisited, never in a combat or order


def test_criterion_4_enemy_star_count_is_shown_only_when_visible_and_star_dropped_when_not_seen(
    seat,
):
    seat.build(memory=True)
    seat.turn(rich_obs(1), finalize_payload())
    # turn 2: C is no longer visible as an opponent star (unvisited), no combats
    hidden_c = dataclasses.replace(
        cl.observe(cl.mine("A", 0, 0, 9000, 4, is_home=True), cl.unseen("C", 5, 5), turn=2),
    )
    seat.turn(hidden_c, finalize_payload())
    seat.turn(rich_obs(3))
    log = seat.player.last_turn_meta()["memory_event_log"]
    assert has(log, 6001)
    assert not has(log, 6002)


# --- Criterion 5: cap ---------------------------------------------------------


def test_criterion_5_log_over_cap_drops_whole_oldest_turns_with_marker(seat):
    n = 150
    message = play_rich(seat, n, filler=12)
    log = seat.player.last_turn_meta()["memory_event_log"]
    assert log in memory_part(message)
    assert len(log) <= LOG_CAP
    assert len(log) > LOG_CAP // 2  # oldest turns dropped only as far as needed
    marker = re.findall(r"\[turns 1-(\d+) omitted\]", log)
    assert len(marker) == 1
    dropped = int(marker[0])
    assert 1 <= dropped < n - 1
    assert (
        log.startswith("[turns 1-")
        or log.lstrip().startswith("[turns 1-")
        or "[turns 1-" in log.splitlines()[0]
    )
    for t in range(1, n):
        markers = [
            has(log, x) for x in (20000 + t, 30000 + t, 40000 + t, 6000 + t, 7000 + t, 5000 + t)
        ]
        if t <= dropped:
            assert not any(markers), f"turn {t} partly kept"
        else:
            assert all(markers), f"turn {t} partly dropped"


def test_criterion_5_log_under_cap_has_no_marker(seat):
    play_rich(seat, 4)
    log = seat.player.last_turn_meta()["memory_event_log"]
    assert "omitted" not in log
    assert len(log) <= LOG_CAP


# --- Criterion 6: notes -------------------------------------------------------


def test_criterion_6_notes_appear_in_the_next_message_and_meta(seat):
    seat.build(memory=True)
    seat.turn(rich_obs(1), finalize_payload(notes="C holds 14 ships; do not attack"))
    assert seat.player.last_turn_meta()["memory_notes"] == "C holds 14 ships; do not attack"
    _, message = seat.turn(rich_obs(2), finalize_payload(notes="second thoughts"))
    assert "C holds 14 ships; do not attack" in memory_part(message)
    assert "second thoughts" not in message
    _, message3 = seat.turn(rich_obs(3))
    assert "second thoughts" in memory_part(message3)
    assert "C holds 14 ships; do not attack" not in message3  # rewritten, not appended


def test_criterion_6_notes_are_truncated_to_4000_characters_never_rejected(seat):
    seat.build(memory=True)
    long_notes = "A" * 3000 + "B" * 3000
    orders, _ = seat.turn(rich_obs(1), finalize_payload(order(1), notes=long_notes))
    assert [o.ships for o in orders] == [5001]
    expected = "A" * 3000 + "B" * 1000
    assert seat.player.last_turn_meta()["memory_notes"] == expected
    _, message = seat.turn(rich_obs(2))
    assert expected in message
    assert "B" * 1001 not in message


def test_criterion_6_notes_of_exactly_4000_characters_are_kept_whole(seat):
    seat.build(memory=True)
    seat.turn(rich_obs(1), finalize_payload(notes="Z" * NOTES_CAP))
    assert seat.player.last_turn_meta()["memory_notes"] == "Z" * NOTES_CAP
    _, message = seat.turn(rich_obs(2))
    assert "Z" * NOTES_CAP in message


@pytest.mark.parametrize("bad", [123, ["a"], {"x": 1}, None, True])
def test_criterion_6_invalid_notes_keep_the_previous_notes(seat, bad):
    seat.build(memory=True)
    seat.turn(rich_obs(1), finalize_payload(notes="KEEP-ME"))
    orders, _ = seat.turn(rich_obs(2), finalize_payload(order(2), notes=bad))
    assert [o.ships for o in orders] == [5002]  # the turn itself still succeeds
    assert seat.player.last_turn_meta()["memory_notes"] == "KEEP-ME"
    _, message = seat.turn(rich_obs(3))
    assert "KEEP-ME" in memory_part(message)


def test_criterion_6_omitted_notes_keep_the_previous_notes(seat):
    seat.build(memory=True)
    seat.turn(rich_obs(1), finalize_payload(notes="KEEP-ME"))
    seat.turn(rich_obs(2))
    _, message = seat.turn(rich_obs(3))
    assert "KEEP-ME" in memory_part(message)
    assert seat.player.last_turn_meta()["memory_notes"] == "KEEP-ME"


def test_criterion_6_an_empty_string_clears_the_notes(seat):
    seat.build(memory=True)
    seat.turn(rich_obs(1), finalize_payload(notes="OLD-NOTES"))
    seat.turn(rich_obs(2), finalize_payload(notes=""))
    _, message = seat.turn(rich_obs(3))
    assert "OLD-NOTES" not in message
    assert seat.player.last_turn_meta()["memory_notes"] == ""


# --- Criterion 7: reset -------------------------------------------------------


def test_criterion_7_reset_clears_event_log_and_notes(seat):
    seat.build(memory=True)
    for t in range(1, 5):
        seat.turn(rich_obs(t), finalize_payload(order(t), notes="OLD-NOTES"))
    seat.player.reset("p1", 0)
    obs = rich_obs(1)
    stateless = common.build_user_message(obs, common.prune_expired_intents(seat.player.plan, 1))
    _, message = seat.turn(obs)
    assert message.endswith(stateless)
    section = memory_part(message)
    assert "OLD-NOTES" not in section
    for t in (1, 2, 3, 4):
        assert not has(section, 20000 + t) and not has(section, 5000 + t)
    meta = seat.player.last_turn_meta()
    assert meta["memory_notes"] == ""
    assert not has(meta["memory_event_log"], 5001)


# --- Criterion 8: trajectory meta ---------------------------------------------


def test_criterion_8_meta_has_event_log_and_notes_when_memory_is_on(seat):
    message = play_rich(seat, 3)
    seat.turn(rich_obs(4), finalize_payload(notes="N-4"))
    meta = seat.player.last_turn_meta()
    assert isinstance(meta["memory_event_log"], str) and meta["memory_event_log"]
    assert meta["memory_notes"] == "N-4"
    assert has(meta["memory_event_log"], 5003)
    assert {"plan"} <= set(meta)
    json.dumps(meta)  # reaches the trajectory JSONL
    assert message  # smoke


def test_criterion_8_meta_log_is_the_text_sent_that_turn(seat):
    seat.build(memory=True)
    for t in (1, 2):
        seat.turn(rich_obs(t), finalize_payload(order(t)))
    _, message = seat.turn(rich_obs(3))
    log = seat.player.last_turn_meta()["memory_event_log"]
    assert log in message
    assert has(log, 5001) and has(log, 5002) and not has(log, 5003)


def test_criterion_8_meta_keys_with_lessons_and_memory(seat, lessons_file):
    seat.build(memory=True, lessons=BULLETS)
    seat.turn(rich_obs(2))
    meta = seat.player.last_turn_meta()
    assert {"memory_event_log", "memory_notes", "lessons_hash"} <= set(meta)


# --- Criterion 9: same behaviour across providers -----------------------------


def test_criterion_9_all_providers_render_identical_memory_sections():
    sections = []
    for name in ("claude", "openai", "gemini"):
        seat = Seat(name)
        seat.build(memory=True)
        for t in range(1, 5):
            seat.turn(rich_obs(t), finalize_payload(order(t), notes=f"notes {t}"))
        _, message = seat.turn(rich_obs(5))
        sections.append(memory_part(message))
    assert sections[0] == sections[1] == sections[2]


def test_criterion_9_registry_built_players_play_with_memory(lessons_file):
    for spec, name in (
        ("claude:v1:opus:memory:lessons", "claude"),
        ("openai:v1:sol:lessons:memory", "openai"),
        ("gemini:v1:memory", "gemini"),
    ):
        seat = Seat(name)
        player = create_controller(spec)
        player._client = seat.fake
        seat.player = player
        seat.turn(rich_obs(1), finalize_payload(order(1), notes="from registry"))
        _, message = seat.turn(rich_obs(2))
        assert has(message, 5001) and "from registry" in message
