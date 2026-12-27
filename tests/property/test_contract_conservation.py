"""Contract tests for child "conservation" (scon-b2j): ship ledger and combat.

The group module is tests/property/test_conservation_combat.py. Each mutation
below is a bug the named property must catch under the default profile.
"""

from __future__ import annotations

from dataclasses import replace

import src.engine.combat as combat
import src.engine.turn_executor as turn_executor
from tests.property._contract_helpers import (
    assert_hypothesis_tests,
    assert_property_catches,
    load_group,
)

MODULE = "test_conservation_combat"
REQUIRED = (
    "test_ship_ledger_per_phase",
    "test_combat_events_follow_spec",
    "test_resolve_combat_rule",
    "test_no_negative_or_shared_stars_after_combat",
)


def test_required_properties_exist_and_pass():
    assert_hypothesis_tests(load_group(MODULE), REQUIRED)


def test_ledger_catches_unrecorded_ship(monkeypatch):
    """Production adds one ship at p1's home without counting it anywhere."""
    mod = load_group(MODULE)
    real = turn_executor.process_production

    def leaky(game, rebelled_star_ids=None):
        game = real(game, rebelled_star_ids)
        home = next(s for s in game.stars if s.id == game.players["p1"].home_star)
        if home.owner == "p1":
            home.stationed_ships["p1"] = home.stationed_ships.get("p1", 0) + 1
        return game

    monkeypatch.setattr(turn_executor, "process_production", leaky)
    assert_property_catches(mod.test_ship_ledger_per_phase)


def test_combat_property_catches_floor_losses(monkeypatch):
    """The winner loses floor(loser/2) instead of ceil(loser/2)."""
    mod = load_group(MODULE)
    real = combat.resolve_combat

    def floor_rule(attacker_ships, defender_ships):
        r = real(attacker_ships, defender_ships)
        if r.winner == "attacker" and defender_ships % 2:
            r = replace(
                r,
                attacker_losses=r.attacker_losses - 1,
                attacker_survivors=r.attacker_survivors + 1,
            )
        elif r.winner == "defender" and attacker_ships % 2:
            r = replace(
                r,
                defender_losses=r.defender_losses - 1,
                defender_survivors=r.defender_survivors + 1,
            )
        return r

    monkeypatch.setattr(combat, "resolve_combat", floor_rule)
    assert_property_catches(mod.test_combat_events_follow_spec)
