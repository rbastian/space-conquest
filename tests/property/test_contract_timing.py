"""Contract tests for child "timing" (scon-b2j): phase order and timing rules.

The group module is tests/property/test_timing.py.
"""

from __future__ import annotations

import src.engine.turn_executor as turn_executor
from src.engine.turn_executor import TurnExecutor
from tests.property._contract_helpers import (
    assert_hypothesis_tests,
    assert_property_catches,
    load_group,
)

MODULE = "test_timing"
REQUIRED = (
    "test_fleet_arrives_after_route_distance",
    "test_movement_phase_postconditions",
    "test_rebellion_and_production_rules",
    "test_victory_and_turn_counter",
    "test_departing_ships_never_defend_origin",
    "test_seat_rng_independent_of_other_seat_orders",
)


def test_required_properties_exist_and_pass():
    assert_hypothesis_tests(load_group(MODULE), REQUIRED)


def test_arrival_property_catches_early_arrival(monkeypatch):
    """New fleets get one turn less than their route distance (minimum 1)."""
    mod = load_group(MODULE)
    real = turn_executor.chebyshev_distance

    def short(x1, y1, x2, y2):
        return max(1, real(x1, y1, x2, y2) - 1)

    monkeypatch.setattr(turn_executor, "chebyshev_distance", short)
    assert_property_catches(mod.test_fleet_arrives_after_route_distance)


def test_production_property_catches_production_at_rebelled_stars(monkeypatch):
    """Production ignores which stars rebelled; home stars also get +1 extra."""
    mod = load_group(MODULE)
    real = turn_executor.process_production

    def wrong(game, rebelled_star_ids=None):
        game = real(game, set())
        home = next(s for s in game.stars if s.id == game.players["p2"].home_star)
        if home.owner == "p2":
            home.stationed_ships["p2"] = home.stationed_ships.get("p2", 0) + 1
            game.ships_produced["p2"] += 1
        return game

    monkeypatch.setattr(turn_executor, "process_production", wrong)
    assert_property_catches(mod.test_rebellion_and_production_rules)


def test_departure_property_catches_ships_defending_origin(monkeypatch):
    """Ordered ships stay at their origin through combat and only leave after it.

    The fleets are still created in the orders phase, but their ships are put
    back at the origin until combat is over, so they defend it that turn.
    """
    mod = load_group(MODULE)
    real_orders = TurnExecutor.execute_phase_orders
    real_combat = TurnExecutor.execute_phase_combat
    pending: list[tuple[str, str, int]] = []  # (origin star id, owner, ships)

    def orders_late_departure(self, game, orders):
        before = {fleet.id for fleet in game.fleets}
        game = real_orders(self, game, orders)
        stars = {star.id: star for star in game.stars}
        for fleet in game.fleets:
            if fleet.id not in before:
                origin = stars[fleet.origin]
                origin.stationed_ships[fleet.owner] = (
                    origin.stationed_ships.get(fleet.owner, 0) + fleet.ships
                )
                pending.append((fleet.origin, fleet.owner, fleet.ships))
        return game

    def combat_then_depart(self, game, fleet_arrivals=None):
        game, events = real_combat(self, game, fleet_arrivals)
        stars = {star.id: star for star in game.stars}
        for origin_id, owner, ships in pending:
            origin = stars[origin_id]
            origin.stationed_ships[owner] = max(0, origin.stationed_ships.get(owner, 0) - ships)
        pending.clear()
        return game, events

    monkeypatch.setattr(TurnExecutor, "execute_phase_orders", orders_late_departure)
    monkeypatch.setattr(TurnExecutor, "execute_phase_combat", combat_then_depart)
    assert_property_catches(mod.test_departing_ships_never_defend_origin)


def test_seat_rng_property_catches_shared_stream(monkeypatch):
    """Movement draws every fleet's hyperspace roll from p1's stream.

    Then p1's outcomes depend on how many fleets p2 has, i.e. on p2's orders.
    """
    mod = load_group(MODULE)
    real = turn_executor.process_fleet_movement

    def shared_stream(game):
        own = game.seat_rng
        game.seat_rng = {"p1": own["p1"], "p2": own["p1"]}
        try:
            return real(game)
        finally:
            game.seat_rng = own

    monkeypatch.setattr(turn_executor, "process_fleet_movement", shared_stream)
    assert_property_catches(mod.test_seat_rng_independent_of_other_seat_orders)
