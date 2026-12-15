"""Tests for scon-8aw: long-hop fallback ignores expansion fleets already in flight.

Interface assumed by these tests: none new. They use the existing
`GreedyExpansionBot.get_orders(obs)` and the observation types from `src.env.observation`.

Criterion 1: with a fully sized fleet (5 ships, >= min_need 4 for an unvisited star) flying to
unvisited B, and only far unvisited C left, the bot must not launch a second long jump to C.
Criterion 2: the bug-case test below fails on the base and passes after the fix.
Criterion 3: the gate (ruff + pytest) covers the whole file.
"""

from src.env.observation import ObservedFleet, ObservedStar, PlayerObservation
from src.players.bots import GreedyExpansionBot


def star(sid, x, y, visited=False, owner=None, ships=None, base_ru=None, home=False):
    return ObservedStar(sid, sid, x, y, visited, owner, base_ru, ships, home)


def observation(*stars, fleets=(), turn=10) -> PlayerObservation:
    return PlayerObservation(
        turn=turn,
        player_id="p1",
        home_star="A",
        winner=None,
        stars=tuple(stars),
        fleets=tuple(fleets),
        combats_last_turn=[],
        rebellions_last_turn=[],
        hyperspace_losses_last_turn=[],
        order_errors=[],
    )


def home():
    return star("A", 0, 0, True, "me", 20, 4, True)


def test_criterion_1_no_second_long_jump_while_sized_fleet_flies_to_unvisited_star():
    obs = observation(
        home(),
        star("B", 9, 0),
        star("C", 0, 9),
        fleets=[ObservedFleet("p1-000", 5, "A", "B", dist_remaining=8, eta=18)],
    )

    orders = GreedyExpansionBot().get_orders(obs)

    assert [o for o in orders if o.to_star == "C"] == []
    assert orders == []


def test_criterion_1_still_no_long_jump_when_fleet_is_nearly_there():
    obs = observation(
        home(),
        star("B", 9, 0),
        star("C", 0, 9),
        fleets=[ObservedFleet("p1-000", 5, "A", "B", dist_remaining=1, eta=11)],
    )

    assert GreedyExpansionBot().get_orders(obs) == []


def test_control_long_hop_fallback_still_fires_with_nothing_in_flight():
    obs = observation(home(), star("B", 9, 0), star("C", 0, 9))

    orders = GreedyExpansionBot().get_orders(obs)

    assert len(orders) == 1
    assert orders[0].from_star == "A"
    assert orders[0].to_star in {"B", "C"}


def test_control_fleet_to_own_star_does_not_block_long_hop_fallback():
    obs = observation(
        home(),
        star("D", 2, 0, True, "me", 3, 2),
        star("C", 0, 9),
        fleets=[ObservedFleet("p1-000", 5, "A", "D", dist_remaining=1, eta=11)],
    )

    orders = GreedyExpansionBot().get_orders(obs)

    assert any(o.to_star == "C" for o in orders)
