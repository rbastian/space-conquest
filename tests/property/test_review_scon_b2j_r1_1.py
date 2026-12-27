"""Review scon-b2j round 1, finding 1.

The ship-ledger properties must hold on a *correct* engine. They are written
to expect the scon-wez double count (``_npc_overcount``), so on an engine where
a lone seat beating an NPC star is charged its losses once (what the spec and
the scon-wez fix require) they fail.

This test emulates the scon-wez fix by wrapping ``_resolve_npc_combat`` and
removing the duplicate charge, then runs the properties. They should pass.
"""

from __future__ import annotations

import pytest

from src.engine import combat
from tests.property import test_conservation_combat as cons


def _fixed(original):
    def wrapper(game, star):
        before = dict(game.ships_lost_combat)
        event = original(game, star)
        if (
            event is not None
            and event.combat_type == "npc"
            and event.winner == "attacker"
            and event.attacker in ("p1", "p2")
            and event.attacker_losses > 0
            and game.ships_lost_combat[event.attacker] - before[event.attacker]
            == 2 * event.attacker_losses
        ):
            # Undo the second charge: the correct engine counts it once. On an
            # engine that already counts it once this wrapper does nothing.
            game.ships_lost_combat[event.attacker] -= event.attacker_losses
        return event

    return wrapper


@pytest.fixture
def fixed_engine(monkeypatch):
    monkeypatch.setattr(combat, "_resolve_npc_combat", _fixed(combat._resolve_npc_combat))


def test_emulated_fix_matches_the_bug_report(fixed_engine):
    # Sanity: with the emulated fix, the scon-wez minimal case is counted once.
    from src.engine.combat import process_combat
    from src.engine.map_generator import generate_map

    game = generate_map(1)
    star = game.stars[5]
    star.owner, star.npc_ships = None, 2
    star.stationed_ships = {"p1": 3, "p2": 0}
    game, events = process_combat(game)
    assert events[0].attacker_losses == 1
    assert game.ships_lost_combat["p1"] == 1


def test_ship_ledger_property_holds_on_fixed_engine(fixed_engine):
    for _ in range(3):
        cons.test_ship_ledger_per_phase()


def test_combat_events_property_holds_on_fixed_engine(fixed_engine):
    for _ in range(3):
        cons.test_combat_events_follow_spec()
