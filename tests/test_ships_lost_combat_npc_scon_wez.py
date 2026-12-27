"""Tests for scon-wez: ships_lost_combat double-counts attacker losses
when a lone seat beats an NPC star.

Interface assumed by these tests: none new. They use the existing
``process_combat(game)`` and ``game.ships_lost_combat``.
"""

import math

import pytest

from src.engine.combat import process_combat
from src.models.game import Game
from src.models.player import Player
from src.models.star import Star


def _game(npc_ships, stationed):
    game = Game(seed=42, turn=0)
    game.stars = [
        Star(
            id="A",
            name="Altair",
            x=5,
            y=5,
            base_ru=2,
            owner=None,
            npc_ships=npc_ships,
            stationed_ships=dict(stationed),
        )
    ]
    game.players = {
        "p1": Player(id="p1", home_star="B"),
        "p2": Player(id="p2", home_star="C"),
    }
    return game


def test_ac1_p1_beats_npc_loses_ceil_half_once():
    """Bead's minimal case: 3 ships vs 2 NPC -> lose 1, counted once."""
    game = _game(2, {"p1": 3})
    before = dict(game.ships_lost_combat)
    process_combat(game)
    assert game.stars[0].stationed_ships["p1"] == 2
    assert game.ships_lost_combat["p1"] - before["p1"] == 1
    assert game.ships_lost_combat["p2"] - before["p2"] == 0


def test_ac1_p2_beats_npc_loses_ceil_half_once():
    game = _game(2, {"p2": 3})
    before = dict(game.ships_lost_combat)
    process_combat(game)
    assert game.ships_lost_combat["p2"] - before["p2"] == 1
    assert game.ships_lost_combat["p1"] - before["p1"] == 0


@pytest.mark.parametrize("attackers,npc", [(5, 3), (10, 4), (2, 1), (7, 6)])
def test_ac1_lone_seat_win_losses_equal_ships_actually_lost(attackers, npc):
    game = _game(npc, {"p1": attackers})
    before = game.ships_lost_combat["p1"]
    process_combat(game)
    survivors = game.stars[0].stationed_ships["p1"]
    assert survivors == attackers - math.ceil(npc / 2)
    assert game.ships_lost_combat["p1"] - before == attackers - survivors


def test_ac1_lone_seat_loss_still_counted_once():
    """Unchanged behaviour: a losing lone seat loses all its ships, once."""
    game = _game(10, {"p1": 3})
    before = game.ships_lost_combat["p1"]
    process_combat(game)
    assert game.ships_lost_combat["p1"] - before == 3
