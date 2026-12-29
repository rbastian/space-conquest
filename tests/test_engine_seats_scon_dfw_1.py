"""scon-dfw.1: engine core for 2-4 seats, beyond tests/contract/test_engine_scon_dfw.py."""

from __future__ import annotations

import json
from itertools import combinations

import pytest

from src.engine.diplomacy import OutgoingMessage, messages_delivered, submit_messages
from src.engine.map_generator import generate_map
from src.engine.seats import seat_ids
from src.engine.turn_executor import TurnExecutor
from src.env.game_env import GameEnv
from src.env.observation import build_observation, identity_line, observation_to_dict
from src.models.game import Game
from src.models.order import Order
from src.models.player import Player
from src.models.star import Star
from src.utils.distance import chebyshev_distance
from src.utils.naming import player_display_names
from src.utils.serialization import load_game, save_game

SEEDS = range(20)


def _star(sid, x, y, owner=None, ships=None, npc=0, ru=2) -> Star:
    return Star(sid, f"Star {sid}", x, y, ru, owner, npc, stationed_ships=dict(ships or {}))


# --- criterion 3: maps ------------------------------------------------------------


@pytest.mark.parametrize("n", [3, 4])
@pytest.mark.parametrize("seed", SEEDS)
def test_corner_homes_within_three_of_their_corner(n, seed):
    game = generate_map(seed, home_placement="corners", num_players=n)
    stars = {s.id: s for s in game.stars}
    assert game.corner_assignments is not None
    for pid in seat_ids(n):
        home = stars[game.players[pid].home_star]
        assert chebyshev_distance(home.x, home.y, *game.corner_assignments[pid]) <= 3


@pytest.mark.parametrize("n", [3, 4])
@pytest.mark.parametrize("seed", SEEDS)
def test_random_homes_pairwise_at_least_six_apart(n, seed):
    game = generate_map(seed, home_placement="random", num_players=n)
    stars = {s.id: s for s in game.stars}
    homes = [stars[game.players[pid].home_star] for pid in seat_ids(n)]
    for a, b in combinations(homes, 2):
        assert chebyshev_distance(a.x, a.y, b.x, b.y) >= 6


@pytest.mark.parametrize("n", [3, 4])
@pytest.mark.parametrize("placement", ["corners", "random"])
def test_ru_and_npc_rules_unchanged(n, placement):
    for seed in SEEDS:
        game = generate_map(seed, home_placement=placement, num_players=n)
        homes = {p.home_star for p in game.players.values()}
        for s in game.stars:
            if s.id in homes:
                assert s.owner is not None
                assert (s.base_ru, s.npc_ships, s.stationed_ships[s.owner]) == (4, 0, 4)
            else:
                assert s.owner is None and 1 <= s.base_ru <= 3 and s.npc_ships == s.base_ru
        assert len(set(s.name for s in game.stars)) == 26
        assert generate_map(seed, placement, n).stars == game.stars  # deterministic


# --- names and identity line ---------------------------------------------------------


def test_display_names_for_four_seats_are_distinct_and_two_seats_unchanged():
    two = player_display_names({"p1": "claude:v1", "p2": "claude:v1"}, 7)
    four = player_display_names({pid: "claude:v1" for pid in seat_ids(4)}, 7)
    assert {k: four[k] for k in ("p1", "p2")} == two
    assert len(set(four.values())) == 4


def test_identity_line_names_every_opponent_for_three_seats():
    game = generate_map(3, num_players=3)
    game.controller_specs = {pid: "bot:greedy" for pid in game.seats}
    line = identity_line(build_observation(game, "p2"))
    assert line == ("You are Greedy Bot (P2). Your opponents are Greedy Bot (P1), Greedy Bot (P3).")
    two = generate_map(3)
    assert identity_line(build_observation(two, "p1")) == (
        "You are Commander (P1). Your opponent is Commander (P2)."
    )


def test_two_player_observation_dict_has_no_seat_keys_and_three_player_has_them():
    two = observation_to_dict(build_observation(generate_map(1), "p1"))
    assert "messages_received" not in two and "owner_seat" not in two["stars"][0]
    three = observation_to_dict(build_observation(generate_map(1, num_players=3), "p1"))
    assert three["num_players"] == 3 and three["seats"] == ["p1", "p2", "p3"]
    assert any(s["owner_seat"] == "p1" for s in three["stars"])
    json.dumps(three)


# --- criterion 6: GameEnv ------------------------------------------------------------


def test_shaped_rewards_rejected_for_three_or_more_seats():
    with pytest.raises(ValueError):
        GameEnv(num_players=3, reward_mode="shaped")
    GameEnv(num_players=2, reward_mode="shaped")


def test_env_reset_four_seats_and_truncation():
    env = GameEnv(num_players=4, max_turns=2)
    obs, _ = env.reset(seed=4)
    assert env.possible_agents == ["p1", "p2", "p3", "p4"] == env.agents
    assert set(obs) == set(env.agents) and obs["p3"].num_players == 4
    env.step({})
    _, rewards, terms, truncs, _ = env.step({})
    assert rewards == dict.fromkeys(seat_ids(4), 0.0)
    assert not any(terms.values()) and all(truncs.values())
    assert env.agents == []


# --- elimination details ---------------------------------------------------------------


def _three(turn=5) -> Game:
    game = Game(seed=1, turn=turn, num_players=3)
    game.stars = [
        _star("A", 0, 0, "p1", {"p1": 6}, ru=4),
        _star("B", 11, 0, "p2", {"p2": 6}, ru=4),
        _star("C", 0, 9, "p3", {"p3": 6}, ru=4),
    ]
    game.players = {
        pid: Player(id=pid, home_star=h, visited_stars={h}) for pid, h in zip(seat_ids(3), "ABC")
    }
    return game


def test_orders_and_production_skip_eliminated_seats():
    game = _three()
    game.eliminated = {"p3": 2}
    executor = TurnExecutor()
    executor.execute_phase_orders(game, {"p3": [Order("C", "A", 3)]})
    assert game.fleets == [] and game.order_errors == {}
    executor.execute_phase_production(game)
    stars = {s.id: s for s in game.stars}
    assert stars["C"].stationed_ships["p3"] == 6  # still "owned" here; no production
    assert stars["A"].stationed_ships["p1"] == 10


def test_message_not_delivered_to_seat_eliminated_before_delivery():
    game = _three()
    submit_messages(game, "p1", [OutgoingMessage("p3", "last words")])
    game.turn += 1
    assert [m.text for m in messages_delivered(game, "p3")] == ["last words"]
    game.eliminated["p3"] = 5
    assert messages_delivered(game, "p3") == []


# --- criterion 5/7: saves ----------------------------------------------------------------


def test_old_save_without_new_fields_loads_as_two_players(tmp_path):
    game = generate_map(11)
    path = tmp_path / "old.json"
    save_game(game, str(path))
    data = json.loads(path.read_text())
    for key in ("num_players", "eliminated", "drawn_seats", "eliminations_last_turn"):
        del data[key]
    del data["message_log"]
    path.write_text(json.dumps(data))
    loaded = load_game(str(path))
    assert loaded.num_players == 2 and loaded.seats == ("p1", "p2")
    assert loaded.eliminated == {} and loaded.message_log == [] and loaded.drawn_seats == []


def test_draw_fields_round_trip(tmp_path):
    game = _three()
    game.eliminated = {"p1": 5, "p2": 5, "p3": 3}
    game.winner = "draw"
    game.drawn_seats = ["p1", "p2"]
    game.eliminations_last_turn = [{"seat": "p1", "captor": "p2", "home_star": "A", "turn": 5}]
    path = tmp_path / "draw.json"
    save_game(game, str(path))
    loaded = load_game(str(path))
    assert (loaded.winner, loaded.drawn_seats, loaded.eliminations_last_turn) == (
        "draw",
        ["p1", "p2"],
        game.eliminations_last_turn,
    )
