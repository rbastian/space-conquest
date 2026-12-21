"""Hyperspace rolls follow fleets launched on each turn."""

from unittest.mock import patch

from src.engine.movement import process_fleet_movement
from src.engine.turn_executor import TurnExecutor
from src.models.order import Order
from tests.test_merge_same_route_orders_scon_1y0 import make_game


def test_same_route_rolls_once_per_launch_turn_in_transit():
    game = make_game()
    executor = TurnExecutor()
    orders = {"p1": [Order("A", "B", 2), Order("A", "B", 3)], "p2": []}

    with patch.object(game.seat_rng["p1"], "random", return_value=0.99) as roll:
        executor.execute_phase_orders(game, orders)
        process_fleet_movement(game)
        roll.assert_called_once()

        game.turn += 1
        executor.execute_phase_orders(game, orders)
        roll.reset_mock()
        process_fleet_movement(game)
        assert roll.call_count == 2
        assert [(f.ships, f.dist_remaining) for f in game.fleets] == [(5, 3), (5, 4)]
