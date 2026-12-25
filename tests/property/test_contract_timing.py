"""Contract tests for child "timing" (scon-b2j): phase order and timing rules.

The group module is tests/property/test_timing.py.
"""

from __future__ import annotations

import src.engine.turn_executor as turn_executor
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
