"""scon-jsn.6: the claude:v1 tactical opponent.

Interface assumed by these tests
--------------------------------
`src/players/tactical.py` (no Game, engine or env-runner imports):

- `star_distance(a: ObservedStar, b: ObservedStar) -> int` (Chebyshev).
- `leg_survival_prob(dist: int) -> float`.
- `find_safest_route(obs, origin_id, dest_id, max_hops=3) -> RouteInfo`, where
  `max_hops` is the largest number of intermediate waypoints, and `RouteInfo` is a
  dataclass with exactly these fields:
    - `hops: list[str]`: star IDs jumped to, in order, without the origin and
      ending with the destination (a direct jump is `[dest_id]`);
    - `total_turns: int`;
    - `survival_prob: float`.
- `simulate_combat(attacker_ships, defender_ships, defender_is_npc=False)
  -> CombatSimResult`, a dataclass with the engine's `CombatResult` field names:
  `winner` ("attacker", "defender" or None), `attacker_losses`, `defender_losses`,
  `attacker_survivors`, `defender_survivors`.
- `compute_tactical_summary(obs) -> dict`, JSON-serializable, with these keys:
    - "controlled_stars": list of {"star_id", "ships", "base_ru",
      "rebellion_min_garrison", "safe_exportable_surplus" (never negative),
      "incoming_own_fleets": [{"ships", "eta_turn", "turns_away"}]};
    - "enemy_home": star ID of the discovered enemy Home Star, else None;
    - "enemy_stars": list of {"star_id", ...} for visited opponent stars;
    - "npc_targets": list of {"star_id", ...} for visited NPC stars, highest
      `base_ru / dist` first;
    - "expansion_candidates": list of {"star_id", ...} for unvisited stars,
      nearest first;
    - "enemy_home_candidates": list of {"star_id", ...} for unvisited stars,
      closest to the corner opposite own home first.
- `validate_candidate_orders(obs, orders) -> list[str]`; each order is a dict
  `{"from_star", "to_star", "ships"}`. An order list with no problem gives `[]`.
  A message about a star names its ID.

`src/players/claude_v1.py`:

- `Intent(action, expires_turn, reason)` and
  `Plan(strategy, threats, intents, updated_turn)`, built with keyword arguments.
- `ClaudeV1Player(model="sonnet", client=None, max_tool_rounds=3)` with
  `get_orders(obs)`, `usage_stats()` (same keys as claude:v0), the public
  attribute `plan: Plan` (empty strategy, threats and intents when fresh or reset)
  and `reset(player_id: str | None = None, seed: int | None = None)`.
- One tool round is one call to `client.messages.create(...)` with keyword
  arguments only (no streaming, no beta endpoint), so `max_tool_rounds` bounds the
  calls per turn and `usage_stats()["calls"]` counts them.
- The first message is one `user` message holding the pruned Plan, the tactical
  summary as JSON and `observation_to_dict(obs)` as JSON. Later rounds append the
  assistant reply and one `user` message with a `tool_result` for every `tool_use`.
- The content of a `find_route` or `simulate_combat` result is the JSON of the
  `RouteInfo` or `CombatSimResult` fields.
- `finalize_turn` input: `{"orders": [...], "plan": {"strategy", "threats",
  "intents": [{"action", "expires_turn", "reason"}]}}`. The player sets
  `updated_turn` to `obs.turn`.
- Hard legality errors (sent back for revision) are: unknown star ID, unowned
  origin, `ships <= 0` and over-commitment. The rebellion threshold and the
  hyperspace risk are warnings: such orders are accepted as they are.
- With no injected client the player builds `anthropic.Anthropic()`, looked up on
  the `anthropic` module when it is built.

No test calls the live API. Criterion 6 (ruff, ty, pytest) is the gate itself; the
`ty check` part already runs inside pytest (tests/test_ty_check_scon_d8i.py).
"""

import ast
import copy
import dataclasses
import json
import re
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import anthropic
import pytest
from anthropic.types import Message, TextBlock, ToolUseBlock, Usage

from src.engine.combat import resolve_combat
from src.env import Controller, GameEnv
from src.env.observation import (
    ObservedFleet,
    ObservedStar,
    PlayerObservation,
    observation_to_dict,
)
from src.models.order import Order
from src.players.claude_v1 import ClaudeV1Player, Intent, Plan
from src.players.registry import create_controller
from src.players.tactical import (
    compute_tactical_summary,
    find_safest_route,
    leg_survival_prob,
    simulate_combat,
    star_distance,
    validate_candidate_orders,
)

ROOT = Path(__file__).resolve().parents[1]

HAIKU = "claude-haiku-4-5"
SONNET = "claude-sonnet-5-5"
OPUS = "claude-opus-5-5"
CUSTOM = "claude-sonnet-4-5-20250929"


@pytest.fixture(autouse=True)
def no_real_credentials(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)


# --- Observations -------------------------------------------------------------


def mine(star_id, x, y, ships, base_ru=2, is_home=False) -> ObservedStar:
    return ObservedStar(star_id, star_id, x, y, True, "me", base_ru, ships, is_home)


def seen(star_id, x, y, owner, base_ru=2, is_home=False) -> ObservedStar:
    return ObservedStar(star_id, star_id, x, y, True, owner, base_ru, None, is_home)


def unseen(star_id, x, y) -> ObservedStar:
    return ObservedStar(star_id, star_id, x, y, False, None, None, None, False)


def observe(*stars: ObservedStar, turn: int = 3, fleets=(), home: str = "A") -> PlayerObservation:
    return PlayerObservation(
        turn=turn,
        player_id="p1",
        home_star=home,
        winner=None,
        stars=tuple(stars),
        fleets=tuple(fleets),
        combats_last_turn=[],
        rebellions_last_turn=[],
        hyperspace_losses_last_turn=[],
        order_errors=[],
    )


def board(turn: int = 3) -> PlayerObservation:
    """A (home) holds 10 ships, B holds 5; C is the opponent's, D is unvisited."""
    return observe(
        mine("A", 0, 0, 10, 4, is_home=True),
        mine("B", 1, 1, 5, 2),
        seen("C", 5, 5, "opponent", 3),
        unseen("D", 9, 8),
        turn=turn,
    )


def move(from_star: str, to_star: str, ships: int) -> dict[str, Any]:
    return {"from_star": from_star, "to_star": to_star, "ships": ships}


def sent(orders: list[Order]) -> list[tuple[str, str, int]]:
    return [(o.from_star, o.to_star, o.ships) for o in orders]


def ids(entries: list[dict[str, Any]]) -> list[str]:
    return [entry["star_id"] for entry in entries]


def names(messages: list[str], star_id: str) -> bool:
    return any(re.search(rf"\b{star_id}\b", message) for message in messages)


# --- Fake Anthropic client ----------------------------------------------------


def usage(input_tokens=0, output_tokens=0, cache_creation=0, cache_read=0) -> Usage:
    return Usage(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_creation_input_tokens=cache_creation,
        cache_read_input_tokens=cache_read,
    )


def reply(*blocks: Any, tokens: Usage | None = None, stop: Any = "tool_use") -> Message:
    return Message(
        id="msg_test",
        type="message",
        role="assistant",
        model=SONNET,
        content=list(blocks),
        stop_reason=stop,
        usage=tokens or usage(),
    )


def use(name: str, payload: dict[str, Any], tool_id: str = "toolu_1") -> ToolUseBlock:
    return ToolUseBlock(type="tool_use", id=tool_id, name=name, input=payload)


def plan_payload(strategy="", threats=(), intents=()) -> dict[str, Any]:
    return {"strategy": strategy, "threats": list(threats), "intents": list(intents)}


def intent(reason: str, expires_turn: int, action: str = "attack") -> dict[str, Any]:
    return {"action": action, "expires_turn": expires_turn, "reason": reason}


def finalize(*orders: dict[str, Any], plan: dict[str, Any] | None = None, tokens=None) -> Message:
    payload = {"orders": list(orders), "plan": plan or plan_payload()}
    return reply(use("finalize_turn", payload, "toolu_final"), tokens=tokens)


def route_call(from_star="A", to_star="C", tokens=None) -> Message:
    payload = {"from_star": from_star, "to_star": to_star}
    return reply(use("find_route", payload, "toolu_route"), tokens=tokens)


class FakeClient:
    """Stands in for anthropic.Anthropic(): replays replies and records requests."""

    def __init__(self, *replies: Any) -> None:
        self.replies = list(replies)
        self.requests: list[dict[str, Any]] = []
        self.messages = self

    def create(self, **kwargs: Any) -> Any:
        # Snapshot: the player may keep appending to the same message list.
        self.requests.append(copy.deepcopy(kwargs))
        item = self.replies.pop(0) if self.replies else finalize()
        if isinstance(item, BaseException):
            raise item
        return item


def text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    assert all(block["type"] == "text" for block in content), content
    return "\n".join(block["text"] for block in content)


def user_text(request: dict[str, Any]) -> str:
    first = request["messages"][0]
    assert first["role"] == "user"
    return text_of(first["content"])


def tool_results(request: dict[str, Any]) -> dict[str, str]:
    """Map tool_use_id to result text for the last message of `request`."""
    last = request["messages"][-1]
    assert last["role"] == "user"
    return {
        block["tool_use_id"]: text_of(block["content"])
        for block in last["content"]
        if block["type"] == "tool_result"
    }


def has_json(text: str, expected: Any) -> bool:
    decoder = json.JSONDecoder()
    for start, char in enumerate(text):
        if char != "{":
            continue
        try:
            value, _ = decoder.raw_decode(text, start)
        except json.JSONDecodeError:
            continue
        if value == expected:
            return True
    return False


def api_errors() -> list[anthropic.APIError]:
    return [
        anthropic.APIError("boom", request=MagicMock(), body=None),
        anthropic.APIConnectionError(request=MagicMock()),
        anthropic.RateLimitError("slow down", response=MagicMock(status_code=429), body=None),
    ]


# --- Criterion 1: distance, survival, routing ---------------------------------


def long_haul(*waypoints: ObservedStar) -> PlayerObservation:
    """Home A at (0,0) and controlled B eight parsecs away."""
    return observe(mine("A", 0, 0, 20, 4, is_home=True), mine("B", 8, 0, 5), *waypoints)


def test_criterion_1_star_distance_is_chebyshev():
    assert star_distance(unseen("A", 1, 2), unseen("B", 4, 9)) == 7
    assert star_distance(unseen("A", 4, 9), unseen("B", 1, 2)) == 7


@pytest.mark.parametrize(
    ("dist", "survival"),
    [(1, 0.98), (2, 0.96), (4, 0.84), (8, 0.52)],
)
def test_criterion_1_leg_survival_prob_matches_engine_risk(dist, survival):
    assert leg_survival_prob(dist) == pytest.approx(survival)


def test_criterion_1_route_prefers_waypoint_over_high_risk_long_jump():
    route = find_safest_route(long_haul(mine("W", 4, 0, 3)), "A", "B")

    assert list(route.hops) == ["W", "B"]
    assert route.total_turns == 8
    assert route.survival_prob == pytest.approx(0.84 * 0.84)


def test_criterion_1_route_is_direct_when_no_waypoint_helps():
    obs = observe(mine("A", 0, 0, 20, 4, is_home=True), mine("B", 3, 0, 5), mine("W", 0, 6, 3))

    route = find_safest_route(obs, "A", "B")

    assert list(route.hops) == ["B"]
    assert route.total_turns == 3
    assert route.survival_prob == pytest.approx(leg_survival_prob(3))


@pytest.mark.parametrize(
    ("kwargs", "hops", "survival"),
    [
        ({}, ["S", "T", "U", "B"], 0.96**4),
        ({"max_hops": 3}, ["S", "T", "U", "B"], 0.96**4),
        ({"max_hops": 1}, ["T", "B"], 0.84**2),
    ],
)
def test_criterion_1_route_uses_at_most_max_hops_waypoints(kwargs, hops, survival):
    obs = long_haul(mine("S", 2, 0, 1), mine("T", 4, 0, 1), mine("U", 6, 0, 1))

    route = find_safest_route(obs, "A", "B", **kwargs)

    assert list(route.hops) == hops
    assert route.total_turns == 8
    assert route.survival_prob == pytest.approx(survival)


def test_criterion_1_route_prefers_a_controlled_waypoint_on_equal_risk():
    obs = long_haul(seen("N", 4, 1, "npc"), mine("W", 4, 0, 3))

    assert list(find_safest_route(obs, "A", "B").hops) == ["W", "B"]


# --- Criterion 1: combat ------------------------------------------------------


@pytest.mark.parametrize(
    ("attackers", "defenders", "winner", "attacker_left", "defender_left"),
    [
        (10, 5, "attacker", 7, 0),  # loses ceil(5 / 2) = 3
        (4, 9, "defender", 0, 7),  # loses ceil(4 / 2) = 2
        (6, 6, None, 0, 0),
        (2, 1, "attacker", 1, 0),
    ],
)
def test_criterion_1_simulate_combat_examples(
    attackers, defenders, winner, attacker_left, defender_left
):
    result = simulate_combat(attackers, defenders)

    assert result.winner == winner
    assert result.attacker_survivors == attacker_left
    assert result.defender_survivors == defender_left
    assert result.attacker_losses == attackers - attacker_left
    assert result.defender_losses == defenders - defender_left


@pytest.mark.parametrize("npc", [False, True])
def test_criterion_1_simulate_combat_matches_the_engine(npc):
    for attackers in range(1, 13):
        for defenders in range(1, 13):
            result = simulate_combat(attackers, defenders, defender_is_npc=npc)
            engine = resolve_combat(attackers, defenders)
            assert dataclasses.asdict(result) == dataclasses.asdict(engine), (attackers, defenders)


# --- Criterion 1: tactical summary --------------------------------------------


def test_criterion_1_summary_reports_rebellion_safe_surplus():
    obs = observe(
        mine("A", 0, 0, 10, 4, is_home=True),
        mine("B", 1, 1, 5, 2),
        mine("C", 2, 2, 1, 3),
        mine("D", 3, 3, 3, 3),
    )

    stars = {s["star_id"]: s for s in compute_tactical_summary(obs)["controlled_stars"]}

    table = {
        star_id: (
            s["ships"],
            s["base_ru"],
            s["rebellion_min_garrison"],
            s["safe_exportable_surplus"],
        )
        for star_id, s in stars.items()
    }
    assert table == {
        "A": (10, 4, 0, 10),
        "B": (5, 2, 2, 3),
        "C": (1, 3, 3, 0),
        "D": (3, 3, 3, 0),
    }


def test_criterion_1_summary_lists_incoming_own_fleets_per_star():
    fleets = (
        ObservedFleet("f1", 4, "A", "B", 2, 7),
        ObservedFleet("f2", 6, "A", "B", 1, 6),
        ObservedFleet("f3", 9, "A", "D", 3, 8),
    )
    obs = observe(
        mine("A", 0, 0, 10, 4, is_home=True),
        mine("B", 3, 0, 5),
        unseen("D", 6, 0),
        turn=5,
        fleets=fleets,
    )

    stars = {s["star_id"]: s for s in compute_tactical_summary(obs)["controlled_stars"]}

    incoming = sorted(stars["B"]["incoming_own_fleets"], key=lambda f: f["eta_turn"])
    assert incoming == [
        {"ships": 6, "eta_turn": 6, "turns_away": 1},
        {"ships": 4, "eta_turn": 7, "turns_away": 2},
    ]
    assert stars["A"]["incoming_own_fleets"] == []


def test_criterion_1_summary_highlights_a_discovered_enemy_home():
    obs = observe(
        mine("A", 0, 0, 10, 4, is_home=True),
        seen("E", 6, 6, "opponent", 2),
        seen("H", 10, 8, "opponent", 4, is_home=True),
    )

    summary = compute_tactical_summary(obs)

    assert summary["enemy_home"] == "H"
    assert {"E", "H"} <= set(ids(summary["enemy_stars"]))


def test_criterion_1_summary_has_no_enemy_home_before_discovery():
    assert compute_tactical_summary(board())["enemy_home"] is None


def test_criterion_1_summary_sorts_npc_targets_by_ru_per_distance():
    obs = observe(
        mine("A", 0, 0, 10, 4, is_home=True),
        seen("Y", 4, 0, "npc", 1),  # 0.25
        seen("X", 5, 5, "npc", 3),  # 0.60
        seen("Z", 0, 2, "npc", 2),  # 1.00
    )

    assert ids(compute_tactical_summary(obs)["npc_targets"]) == ["Z", "X", "Y"]


@pytest.mark.parametrize(
    ("home", "near", "middle", "far_corner"),
    [
        ((0, 0), (2, 0), (6, 6), (11, 9)),
        ((11, 9), (9, 9), (5, 3), (0, 0)),
        ((10, 8), (8, 8), (5, 3), (1, 0)),
    ],
    ids=["home-at-0-0", "home-at-11-9", "home-near-11-9"],
)
def test_criterion_1_summary_ranks_candidates_by_proximity_and_opposite_corner(
    home, near, middle, far_corner
):
    obs = observe(
        mine("A", *home, 10, 4, is_home=True),
        unseen("Q", *far_corner),
        unseen("P", *near),
        unseen("R", *middle),
    )

    summary = compute_tactical_summary(obs)

    assert ids(summary["expansion_candidates"]) == ["P", "R", "Q"]
    assert ids(summary["enemy_home_candidates"]) == ["Q", "R", "P"]


def test_criterion_1_summary_of_a_real_game_is_json_serializable():
    observations, _ = GameEnv().reset(seed=1)

    summary = compute_tactical_summary(observations["p1"])

    assert json.loads(json.dumps(summary)) == summary


@pytest.mark.parametrize("module", ["tactical.py", "claude_v1.py"])
def test_criterion_1_modules_never_import_the_game_or_engine(module):
    tree = ast.parse((ROOT / "src" / "players" / module).read_text(encoding="utf-8"))
    imported = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            imported += [f"{node.module or ''}.{alias.name}" for alias in node.names]

    forbidden = {"Game", "GameEnv", "game_env", "engine", "build_observation"}
    assert [name for name in imported if forbidden & set(name.split("."))] == []


# --- Criterion 1: order validation --------------------------------------------


@pytest.mark.parametrize(
    "orders",
    [
        [],
        [move("A", "C", 10)],  # the home star may be emptied
        [move("A", "B", 6), move("A", "C", 4)],
        [move("B", "C", 3)],  # leaves exactly base_ru
    ],
)
def test_criterion_1_validation_passes_safe_orders(orders):
    assert validate_candidate_orders(board(), orders) == []


@pytest.mark.parametrize(
    ("orders", "star_id"),
    [
        ([move("Z", "A", 1)], "Z"),
        ([move("A", "Z", 1)], "Z"),
        ([move("C", "A", 1)], "C"),
        ([move("A", "C", 0)], "A"),
        ([move("A", "C", -2)], "A"),
        ([move("A", "C", 11)], "A"),
        ([move("A", "B", 6), move("A", "C", 5)], "A"),
        ([move("B", "C", 4)], "B"),  # leaves 1 < base_ru 2
        ([move("B", "C", 2), move("B", "A", 2)], "B"),
    ],
    ids=[
        "unknown-origin",
        "unknown-destination",
        "unowned-origin",
        "zero-ships",
        "negative-ships",
        "over-commit",
        "over-commit-across-orders",
        "below-rebellion-threshold",
        "below-rebellion-threshold-across-orders",
    ],
)
def test_criterion_1_validation_names_the_offending_star(orders, star_id):
    errors = validate_candidate_orders(board(), orders)

    assert errors
    assert all(isinstance(error, str) for error in errors)
    assert names(errors, star_id), errors


@pytest.mark.parametrize(
    ("distance", "waypoint", "warned"),
    [(7, True, True), (7, False, False), (6, True, False)],
    ids=["risk-39pct-with-waypoint", "risk-39pct-without-waypoint", "risk-31pct"],
)
def test_criterion_1_validation_warns_on_risky_jump_with_safer_waypoint(distance, waypoint, warned):
    stars = [mine("A", 0, 0, 10, 4, is_home=True), seen("Q", distance, 0, "npc")]
    if waypoint:
        stars.append(mine("W", 3, 0, 2))

    errors = validate_candidate_orders(observe(*stars), [move("A", "Q", 5)])

    assert bool(errors) is warned, errors


# --- Criterion 2: registry ----------------------------------------------------


@pytest.mark.parametrize(
    ("spec", "model_id"),
    [
        ("claude:v1", SONNET),
        ("claude:v1:haiku", HAIKU),
        ("claude:v1:sonnet", SONNET),
        ("claude:v1:opus", OPUS),
        (f"claude:v1:{CUSTOM}", CUSTOM),
    ],
)
def test_criterion_2_create_controller_builds_claude_v1(spec, model_id, monkeypatch):
    client = FakeClient()
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(anthropic, "Anthropic", lambda *args, **kwargs: client)

    controller = create_controller(spec, seed=7)
    assert isinstance(controller, ClaudeV1Player)
    assert isinstance(controller, Controller)
    controller.get_orders(board())

    assert [r["model"] for r in client.requests] == [model_id]


def test_criterion_2_unknown_spec_error_lists_claude_v1():
    with pytest.raises(ValueError, match="claude:v1"):
        create_controller("claude:v9")


# --- Criterion 3: prompt and tools --------------------------------------------


def test_criterion_3_system_prompt_is_cached_and_explains_rules_fields_and_tools():
    client = FakeClient()
    player = ClaudeV1Player(client=client)

    player.get_orders(board(3))
    player.get_orders(board(4))

    system = client.requests[0]["system"]
    assert {"type": "ephemeral"} in [block.get("cache_control") for block in system]
    text = text_of(system).lower()
    for fact in (
        "rebel",
        "hyperspace",
        "safe_exportable_surplus",
        "rebellion_min_garrison",
        "find_route",
        "simulate_combat",
        "finalize_turn",
    ):
        assert fact in text, fact
    assert client.requests[1]["system"] == system


def test_criterion_3_request_offers_the_three_tools():
    client = FakeClient()

    ClaudeV1Player(client=client).get_orders(board())

    request = client.requests[0]
    assert request["max_tokens"] > 0
    tools = {t["name"]: t["input_schema"]["properties"] for t in request["tools"]}
    assert set(tools) == {"find_route", "simulate_combat", "finalize_turn"}
    assert set(tools["find_route"]) >= {"from_star", "to_star"}
    assert set(tools["simulate_combat"]) >= {"attacker_ships", "defender_ships"}
    assert tools["finalize_turn"]["orders"]["type"] == "array"
    assert tools["finalize_turn"]["plan"]["type"] == "object"


def test_criterion_3_user_message_carries_summary_and_observation_only():
    observations, _ = GameEnv().reset(seed=1)
    obs = observations["p1"]
    client = FakeClient()

    ClaudeV1Player(client=client).get_orders(obs)

    text = user_text(client.requests[0])
    assert has_json(text, observation_to_dict(obs))
    assert has_json(text, json.loads(json.dumps(compute_tactical_summary(obs))))
    everything = json.dumps(client.requests[0])
    for internal in ("npc_ships", "stationed_ships", "visited_stars", "rng_seed"):
        assert internal not in everything, internal


# --- Criterion 3: tool loop ---------------------------------------------------


def test_criterion_3_find_route_and_simulate_combat_results_are_fed_back():
    obs = long_haul(mine("W", 4, 0, 3))
    client = FakeClient(
        route_call("A", "B"),
        reply(use("simulate_combat", {"attacker_ships": 10, "defender_ships": 5}, "toolu_sim")),
        finalize(move("A", "W", 8)),
    )

    orders = ClaudeV1Player(client=client).get_orders(obs)

    assert sent(orders) == [("A", "W", 8)]
    assert len(client.requests) == 3
    route = json.loads(tool_results(client.requests[1])["toolu_route"])
    assert route == dataclasses.asdict(find_safest_route(obs, "A", "B"))
    combat = json.loads(tool_results(client.requests[2])["toolu_sim"])
    assert combat == dataclasses.asdict(simulate_combat(10, 5))
    roles = [m["role"] for m in client.requests[2]["messages"]]
    assert roles == ["user", "assistant", "user", "assistant", "user"]


def test_criterion_3_every_tool_use_in_one_reply_gets_a_result():
    client = FakeClient(
        reply(
            use("find_route", {"from_star": "A", "to_star": "C"}, "toolu_a"),
            use("simulate_combat", {"attacker_ships": 3, "defender_ships": 3}, "toolu_b"),
        ),
        finalize(),
    )

    ClaudeV1Player(client=client).get_orders(board())

    assert set(tool_results(client.requests[1])) == {"toolu_a", "toolu_b"}


@pytest.mark.parametrize(
    ("bad", "star_id"),
    [
        (move("Z", "A", 1), "Z"),
        (move("C", "A", 1), "C"),
        (move("A", "C", 0), "A"),
        (move("A", "C", 11), "A"),
    ],
    ids=["unknown-star", "unowned-origin", "zero-ships", "over-commit"],
)
def test_criterion_3_hard_errors_are_returned_for_revision(bad, star_id):
    client = FakeClient(
        finalize(bad, plan=plan_payload(strategy="REJECTED")),
        finalize(move("A", "C", 9), plan=plan_payload(strategy="REVISED")),
    )
    player = ClaudeV1Player(client=client)

    orders = player.get_orders(board())

    assert sent(orders) == [("A", "C", 9)]
    assert len(client.requests) == 2
    assert names([tool_results(client.requests[1])["toolu_final"]], star_id)
    assert player.plan.strategy == "REVISED"


@pytest.mark.parametrize(
    "order",
    [move("B", "C", 5), move("A", "B", 10)],
    ids=["below-rebellion-threshold", "home-emptied"],
)
def test_criterion_3_warnings_alone_do_not_force_a_revision(order):
    client = FakeClient(finalize(order))

    orders = ClaudeV1Player(client=client).get_orders(board())

    assert sent(orders) == [(order["from_star"], order["to_star"], order["ships"])]
    assert len(client.requests) == 1


def test_criterion_3_order_to_its_own_origin_never_raises():
    client = FakeClient(*[finalize(move("A", "A", 2), move("A", "C", 3))] * 3)

    orders = ClaudeV1Player(client=client).get_orders(board())

    assert ("A", "A", 2) not in sent(orders)


# --- Criterion 3: plan --------------------------------------------------------


def test_criterion_3_fresh_player_has_an_empty_plan():
    plan = ClaudeV1Player(client=FakeClient()).plan

    assert isinstance(plan, Plan)
    assert (plan.strategy, plan.threats, plan.intents) == ("", [], [])


def test_criterion_3_finalize_turn_updates_the_plan_and_carries_it_forward():
    first = plan_payload("RUSH-EAST", ["THREAT-AT-C"], [intent("REASON-ONE", 9)])
    client = FakeClient(finalize(plan=first), finalize(plan=first))
    player = ClaudeV1Player(client=client)

    player.get_orders(board(3))

    assert player.plan == Plan(
        strategy="RUSH-EAST",
        threats=["THREAT-AT-C"],
        intents=[Intent(action="attack", expires_turn=9, reason="REASON-ONE")],
        updated_turn=3,
    )
    player.get_orders(board(4))
    assert "RUSH-EAST" not in user_text(client.requests[0])
    second = user_text(client.requests[1])
    for note in ("RUSH-EAST", "THREAT-AT-C", "REASON-ONE"):
        assert note in second, note


def test_criterion_3_expired_intents_are_pruned_before_the_next_turn():
    intents = [intent("GONE-3", 3), intent("NOW-4", 4), intent("LATER-10", 10)]
    client = FakeClient(finalize(plan=plan_payload(intents=intents)), route_call())
    client.replies.append(anthropic.APIConnectionError(request=MagicMock()))
    player = ClaudeV1Player(client=client)
    player.get_orders(board(3))
    assert [i.reason for i in player.plan.intents] == ["GONE-3", "NOW-4", "LATER-10"]

    player.get_orders(board(4))

    text = user_text(client.requests[1])
    assert "GONE-3" not in text
    assert "NOW-4" in text
    assert "LATER-10" in text
    assert [i.reason for i in player.plan.intents] == ["NOW-4", "LATER-10"]


@pytest.mark.parametrize("reset_args", [(), ("p1", 5)], ids=["reset()", "reset(player_id, seed)"])
def test_criterion_3_reset_clears_the_plan(reset_args):
    old = plan_payload("OLD-MATCH", ["OLD-THREAT"], [intent("OLD-REASON", 99)])
    client = FakeClient(finalize(plan=old))
    player = ClaudeV1Player(client=client)
    player.get_orders(board(3))

    player.reset(*reset_args)

    assert (player.plan.strategy, player.plan.threats, player.plan.intents) == ("", [], [])
    player.get_orders(board(1))
    assert "OLD-" not in user_text(client.requests[1])


# --- Criterion 4: failures and telemetry --------------------------------------


@pytest.mark.parametrize("error", api_errors(), ids=lambda e: type(e).__name__)
def test_criterion_4_api_error_returns_no_orders_and_is_counted(error):
    client = FakeClient(error)
    player = ClaudeV1Player(client=client)

    assert player.get_orders(board()) == []

    stats = player.usage_stats()
    assert (stats["calls"], stats["errors"]) == (1, 1)


def test_criterion_4_api_error_after_a_tool_round_keeps_earlier_tokens():
    client = FakeClient(
        route_call(tokens=usage(100, 20, 30, 40)),
        anthropic.APIConnectionError(request=MagicMock()),
    )
    player = ClaudeV1Player(client=client)

    assert player.get_orders(board()) == []

    assert player.usage_stats() == {
        "truncated": 0,
        "calls": 2,
        "errors": 1,
        "input_tokens": 100,
        "cache_creation_input_tokens": 30,
        "cache_read_input_tokens": 40,
        "output_tokens": 20,
    }


def test_criterion_4_usage_accumulates_over_all_rounds_and_turns():
    client = FakeClient(
        route_call(tokens=usage(100, 10, 5, 1)),
        finalize(tokens=usage(200, 20, 6, 2)),
        finalize(tokens=usage(300, 30, 7, 3)),
    )
    player = ClaudeV1Player(client=client)

    player.get_orders(board(3))
    player.get_orders(board(4))

    assert player.usage_stats() == {
        "truncated": 0,
        "calls": 3,
        "errors": 0,
        "input_tokens": 600,
        "cache_creation_input_tokens": 18,
        "cache_read_input_tokens": 6,
        "output_tokens": 60,
    }


@pytest.mark.parametrize(
    "item",
    [route_call(), reply(TextBlock(type="text", text="Just talking."), stop="end_turn")],
    ids=["tools-only", "text-only"],
)
def test_criterion_4_no_finalize_turn_returns_no_orders_and_counts_an_error(item):
    client = FakeClient(*[item] * 10)
    player = ClaudeV1Player(client=client)

    assert player.get_orders(board()) == []

    assert 1 <= len(client.requests) <= 3
    stats = player.usage_stats()
    assert stats["calls"] == len(client.requests)
    assert stats["errors"] == 1


def test_criterion_4_errors_on_the_last_round_are_sanitized_not_raised():
    bad = [move("Z", "A", 1), move("C", "A", 1), move("A", "C", 0), move("A", "C", 25)]
    last = finalize(*bad, move("B", "C", 3), plan=plan_payload("LAST-ROUND"))
    client = FakeClient(*[last] * 3)
    player = ClaudeV1Player(client=client)

    orders = player.get_orders(board())

    assert len(client.requests) == 3
    assert ("B", "C", 3) in sent(orders)
    # The over-commitment from A may be dropped or clamped to the 10 ships there.
    assert set(sent(orders)) <= {("B", "C", 3), ("A", "C", 10)}
    assert len(orders) == len(set(sent(orders)))
    assert player.plan.strategy == "LAST-ROUND"


# --- Criterion 5: supported configuration -------------------------------------


@pytest.mark.parametrize(
    ("kwargs", "rounds"),
    [({}, 3), ({"max_tool_rounds": 1}, 1), ({"max_tool_rounds": 5}, 5)],
)
def test_criterion_5_max_tool_rounds_bounds_the_calls(kwargs, rounds):
    client = FakeClient(*[route_call()] * 10)

    assert ClaudeV1Player(client=client, **kwargs).get_orders(board()) == []

    assert len(client.requests) == rounds


@pytest.mark.parametrize("rounds", [1, 5])
def test_criterion_5_finalize_turn_on_the_last_round_is_accepted(rounds):
    client = FakeClient(*[route_call()] * (rounds - 1), finalize(move("A", "C", 4)))

    orders = ClaudeV1Player(client=client, max_tool_rounds=rounds).get_orders(board())

    assert sent(orders) == [("A", "C", 4)]


@pytest.mark.parametrize(
    ("kwargs", "model_id"),
    [({}, SONNET), ({"model": "haiku"}, HAIKU), ({"model": CUSTOM}, CUSTOM)],
)
def test_criterion_5_injected_client_receives_the_resolved_model(kwargs, model_id):
    client = FakeClient()

    ClaudeV1Player(client=client, **kwargs).get_orders(board())

    assert client.requests[0]["model"] == model_id


def test_criterion_5_without_a_client_the_direct_anthropic_api_is_used(monkeypatch):
    client = FakeClient(finalize(move("A", "C", 2)))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(anthropic, "Anthropic", lambda *args, **kwargs: client)

    assert sent(ClaudeV1Player().get_orders(board())) == [("A", "C", 2)]
