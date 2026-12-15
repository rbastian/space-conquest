"""scon-8pk: find_route must say which waypoints force a fight.

Interface assumed by these tests
--------------------------------
The bead says the survival number follows the spec and the gap is that combat
at the waypoint is not mentioned. The tests therefore assume DISCLOSURE, not
re-routing:
- `RouteInfo` (src/players/tactical.py) gains a field `combat_waypoints: list[str]`:
  the intermediate hops (never the origin or destination) whose owner is not
  "me" (NPC, opponent, unowned or unvisited stars), in route order.
- `survival_prob`, `hops` and `total_turns` are unchanged (hyperspace risk only).
- The find_route tool result is `json.dumps(asdict(route))`, so it carries
  `combat_waypoints` too.
- The system prompt (claude_v1.SYSTEM_PROMPT) names `combat_waypoints`.
"""

import dataclasses
import json

import pytest

from src.players.claude_v1 import SYSTEM_PROMPT, ClaudeV1Player
from src.players.tactical import find_safest_route
from tests.test_claude_v1_scon_jsn_6 import (
    FakeClient,
    finalize,
    long_haul,
    mine,
    route_call,
    seen,
    tool_results,
    unseen,
)

# Criterion 1: the problem no longer occurs (combat at waypoints is reported).


def test_criterion_1_controlled_waypoint_has_no_combat_waypoints():
    route = find_safest_route(long_haul(mine("W", 4, 0, 3)), "A", "B")

    assert list(route.hops) == ["W", "B"]
    assert route.combat_waypoints == []


@pytest.mark.parametrize(
    "waypoint",
    [
        seen("W", 4, 0, "opponent"),
        seen("W", 4, 0, None),
        unseen("W", 4, 0),
    ],
    ids=["opponent", "npc_or_unowned", "unvisited"],
)
def test_criterion_1_uncontrolled_waypoint_is_reported(waypoint):
    route = find_safest_route(long_haul(waypoint), "A", "B")

    assert list(route.hops) == ["W", "B"]
    assert route.combat_waypoints == ["W"]
    # The number itself still follows the spec: hyperspace risk only.
    assert route.survival_prob == pytest.approx(0.84 * 0.84)


def test_criterion_1_only_uncontrolled_waypoints_are_listed_in_route_order():
    obs = long_haul(mine("W1", 3, 0, 3), seen("W2", 5, 0, "opponent"))
    route = find_safest_route(obs, "A", "B", max_hops=2)

    assert "W1" in route.hops and "W2" in route.hops
    assert route.combat_waypoints == ["W2"]


def test_criterion_1_destination_and_origin_are_never_combat_waypoints():
    obs = long_haul(seen("W", 4, 0, "opponent"))
    route = find_safest_route(obs, "A", "W")

    assert list(route.hops) == ["W"]
    assert route.combat_waypoints == []


def test_criterion_1_direct_route_has_no_combat_waypoints():
    obs = long_haul()
    route = find_safest_route(obs, "A", "B")

    assert list(route.hops) == ["B"]
    assert route.combat_waypoints == []


def test_criterion_1_same_star_route_has_no_combat_waypoints():
    route = find_safest_route(long_haul(), "A", "A")

    assert route.hops == []
    assert route.combat_waypoints == []


def test_criterion_1_tool_result_reports_combat_waypoints():
    obs = long_haul(seen("W", 4, 0, "opponent"))
    client = FakeClient(route_call("A", "B"), finalize())

    ClaudeV1Player(client=client).get_orders(obs)

    result = json.loads(tool_results(client.requests[1])["toolu_route"])
    assert result["combat_waypoints"] == ["W"]
    assert result == dataclasses.asdict(find_safest_route(obs, "A", "B"))


def test_criterion_1_system_prompt_warns_about_combat_at_waypoints():
    assert "combat_waypoints" in SYSTEM_PROMPT
    client = FakeClient(finalize())

    ClaudeV1Player(client=client).get_orders(long_haul())

    system = client.requests[0]["system"]
    text = system if isinstance(system, str) else " ".join(b["text"] for b in system)
    assert "combat_waypoints" in text
