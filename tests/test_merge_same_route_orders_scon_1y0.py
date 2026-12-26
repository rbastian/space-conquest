"""Tests for scon-1y0: same-route orders merge per turn in TurnExecutor.

Interface assumed by these tests:
- ``TurnExecutor._process_player_orders(game, player_id, orders, star_dict)``
  returns a list of error strings and appends fleets to ``game.fleets``
  (called directly so fleets can be inspected before movement/arrival).
- ``TurnExecutor.execute_turn(game, orders)`` is the public entry point.
- Merged ``Fleet.ships`` is the sum; ``Fleet.rationale`` is the first
  non-None rationale among merged orders (None if all None).
"""

from src.engine.turn_executor import TurnExecutor
from src.models.game import Game
from src.models.order import Order
from src.models.player import Player
from src.models.star import Star


def make_game(ships=20):
    game = Game(seed=42, turn=0)
    game.stars = [
        Star(
            id="A",
            name="A",
            x=0,
            y=0,
            base_ru=4,
            owner="p1",
            npc_ships=0,
            stationed_ships={"p1": ships},
        ),
        Star(id="B", name="B", x=5, y=0, base_ru=2, owner=None, npc_ships=2, stationed_ships={}),
        Star(id="C", name="C", x=0, y=5, base_ru=2, owner=None, npc_ships=2, stationed_ships={}),
        Star(
            id="H2",
            name="H2",
            x=11,
            y=9,
            base_ru=4,
            owner="p2",
            npc_ships=0,
            stationed_ships={"p2": 10},
        ),
    ]
    game.players = {
        "p1": Player(id="p1", home_star="A"),
        "p2": Player(id="p2", home_star="H2"),
    }
    return game


def run(game, orders):
    star_dict = {s.id: s for s in game.stars}
    return TurnExecutor()._process_player_orders(game, "p1", orders, star_dict)


def test_ac1_duplicate_route_orders_make_one_fleet_with_summed_ships():
    game = make_game()
    errors = run(
        game,
        [
            Order(from_star="A", to_star="B", ships=3),
            Order(from_star="A", to_star="B", ships=2),
            Order(from_star="A", to_star="B", ships=4),
        ],
    )
    assert errors == []
    assert len(game.fleets) == 1
    assert game.fleets[0].ships == 9
    assert game.fleets[0].id == "p1-000"
    assert game.fleets[0].origin == "A" and game.fleets[0].dest == "B"
    assert game.fleet_counter["p1"] == 1


def test_ac2_ships_deducted_equal_merged_total():
    game = make_game(ships=20)
    run(
        game,
        [
            Order(from_star="A", to_star="B", ships=3),
            Order(from_star="A", to_star="B", ships=2),
        ],
    )
    assert game.stars[0].stationed_ships["p1"] == 15


def test_ac2_execute_turn_merged_fleet_is_single_hyperspace_unit():
    # Through execute_turn: 8 one-ship orders must yield at most one fleet
    # (or one arrival/loss), never 8 independently rolled fleets.
    game = make_game(ships=20)
    orders = {"p1": [Order(from_star="A", to_star="B", ships=1) for _ in range(8)], "p2": []}
    game, _, _, _ = TurnExecutor().execute_turn(game, orders)
    assert game.fleet_counter["p1"] == 1
    assert len(game.fleets) == 1
    assert game.fleets[0].ships == 8
    assert game.stars[0].stationed_ships["p1"] == 16  # 20 - 8 launched + 4 produced


def test_ac3_distinct_routes_stay_distinct_in_first_seen_order():
    game = make_game()
    errors = run(
        game,
        [
            Order(from_star="A", to_star="C", ships=2),
            Order(from_star="A", to_star="B", ships=3),
            Order(from_star="A", to_star="C", ships=1),
        ],
    )
    assert errors == []
    assert [(f.id, f.dest, f.ships) for f in game.fleets] == [
        ("p1-000", "C", 3),
        ("p1-001", "B", 3),
    ]
    assert game.fleet_counter["p1"] == 2


def test_ac4_over_commitment_across_duplicate_routes_rejects_all():
    game = make_game(ships=10)
    errors = run(
        game,
        [
            Order(from_star="A", to_star="B", ships=6),
            Order(from_star="A", to_star="B", ships=5),
            Order(from_star="A", to_star="C", ships=1),
        ],
    )
    assert len(errors) == 1
    assert "Over-commitment" in errors[0]
    assert game.fleets == []
    assert game.stars[0].stationed_ships["p1"] == 10
    assert game.fleet_counter["p1"] == 0


def test_ac5_invalid_orders_skipped_valid_duplicates_merge():
    game = make_game()
    errors = run(
        game,
        [
            Order(from_star="A", to_star="B", ships=3),
            Order(from_star="A", to_star="Z", ships=1),  # nonexistent destination
            Order(from_star="A", to_star="B", ships=2),
        ],
    )
    assert len(errors) == 1
    assert "Z" in errors[0]
    assert len(game.fleets) == 1
    assert game.fleets[0].ships == 5
    assert game.fleets[0].dest == "B"
    assert game.fleet_counter["p1"] == 1
    assert game.stars[0].stationed_ships["p1"] == 15


def test_rationale_first_non_none_preserved():
    game = make_game()
    run(
        game,
        [
            Order(from_star="A", to_star="B", ships=1),
            Order(from_star="A", to_star="B", ships=1, rationale="first"),
            Order(from_star="A", to_star="B", ships=1, rationale="second"),
        ],
    )
    assert game.fleets[0].rationale == "first"


def test_rationale_none_when_all_none():
    game = make_game()
    run(
        game,
        [
            Order(from_star="A", to_star="B", ships=1),
            Order(from_star="A", to_star="B", ships=1),
        ],
    )
    assert game.fleets[0].rationale is None


def test_ac6_execute_turn_merges_for_gameenv_path():
    game = make_game()
    game, _, _, _ = TurnExecutor().execute_turn(
        game,
        {
            "p1": [
                Order(from_star="A", to_star="B", ships=2),
                Order(from_star="A", to_star="B", ships=3),
            ],
            "p2": [],
        },
    )
    assert game.fleet_counter["p1"] == 1
    assert [f.ships for f in game.fleets if f.owner == "p1"] == [5]
