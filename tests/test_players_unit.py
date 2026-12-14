"""Unit tests for PassiveBot, GreedyExpansionBot, and controller registry."""

from __future__ import annotations

import pytest

from src.env.observation import ObservedStar, PlayerObservation
from src.players import (
    GreedyExpansionBot,
    PassiveBot,
    create_controller,
    is_human_spec,
    register_controller,
)


def _my_star(
    star_id: str, x: int, y: int, ships: int, base_ru: int = 2, is_home: bool = False
) -> ObservedStar:
    return ObservedStar(
        id=star_id,
        name=star_id,
        x=x,
        y=y,
        visited=True,
        owner="me",
        base_ru=base_ru,
        ships=ships,
        is_home=is_home,
    )


def _known_star(
    star_id: str, x: int, y: int, owner: str | None, base_ru: int = 2, is_home: bool = False
) -> ObservedStar:
    return ObservedStar(
        id=star_id,
        name=star_id,
        x=x,
        y=y,
        visited=True,
        owner=owner,
        base_ru=base_ru,
        ships=None,
        is_home=is_home,
    )


def _unknown_star(star_id: str, x: int, y: int) -> ObservedStar:
    return ObservedStar(
        id=star_id,
        name=star_id,
        x=x,
        y=y,
        visited=False,
        owner=None,
        base_ru=None,
        ships=None,
        is_home=False,
    )


def _obs(
    *stars: ObservedStar,
    turn: int = 15,
    combats_last_turn: list[dict] | None = None,
    winner: str | None = None,
) -> PlayerObservation:
    home_id = next(s.id for s in stars if s.is_home and s.owner == "me")
    return PlayerObservation(
        turn=turn,
        player_id="p1",
        home_star=home_id,
        winner=winner,
        stars=tuple(stars),
        fleets=(),
        combats_last_turn=combats_last_turn or [],
        rebellions_last_turn=[],
        hyperspace_losses_last_turn=[],
        order_errors=[],
    )


def test_greedy_bot_routes_rear_surplus_through_low_risk_waypoints():
    """Rear surplus hops along controlled <=4-parsec waypoints instead of jumping 9 parsecs."""
    obs = _obs(
        _my_star("H", 0, 0, ships=30, base_ru=4, is_home=True),
        _my_star("W1", 3, 3, ships=2, base_ru=2),
        _my_star("W2", 6, 6, ships=2, base_ru=2),
        _known_star("EH", 9, 8, owner="opponent", base_ru=4, is_home=True),
        turn=20,
    )

    orders = GreedyExpansionBot().get_orders(obs)

    # Home star H routes through W1 rather than jumping directly to W2 or EH (dist 6 or 9).
    h_orders = [o for o in orders if o.from_star == "H"]
    assert len(h_orders) == 1
    assert h_orders[0].to_star == "W1"


def test_greedy_bot_scouts_opposite_corner_when_own_half_explored():
    """Once stars in our half are visited, unvisited stars near the opposite corner are prioritized."""
    # Home at (11, 9) -> opposite corner is (0, 0).
    obs = _obs(
        _my_star("H", 11, 9, ships=10, base_ru=4, is_home=True),
        _my_star("F", 4, 3, ships=7, base_ru=2),  # 5 exportable surplus (enough for 1 probe)
        _unknown_star("CORNER", 1, 1),  # dist 3 from F, dist 1 from (0, 0)
        _unknown_star("SIDE", 7, 1),  # dist 3 from F, dist 7 from (0, 0)
        turn=18,
    )

    orders = GreedyExpansionBot().get_orders(obs)

    f_targets = [o.to_star for o in orders if o.from_star == "F"]
    assert f_targets == ["CORNER"]


def test_greedy_bot_stages_instead_of_trickling_into_observed_fortified_home():
    """Combat intel on a large enemy home garrison prevents suicidal trickle attacks."""
    bot = GreedyExpansionBot()
    # Turn 20: probe just lost against 200 surviving defenders at enemy home EH.
    obs_hold = _obs(
        _my_star("H", 0, 0, ships=20, base_ru=4, is_home=True),
        _my_star("S", 7, 7, ships=25, base_ru=2),
        _known_star("EH", 9, 8, owner="opponent", base_ru=4, is_home=True),
        turn=20,
        combats_last_turn=[
            {
                "star_id": "EH",
                "winner": "defender",
                "defender_survivors": 200,
                "attacker_survivors": 0,
            }
        ],
    )
    orders_hold = bot.get_orders(obs_hold)
    # S only has 23 exportable ships vs ~204+ defenders, so S holds rather than trickling.
    assert not any(o.to_star == "EH" for o in orders_hold)

    # Turn 25: S has now accumulated 300 ships -> launches decisive strike on EH.
    obs_strike = _obs(
        _my_star("H", 0, 0, ships=10, base_ru=4, is_home=True),
        _my_star("S", 7, 7, ships=300, base_ru=2),
        _known_star("EH", 9, 8, owner="opponent", base_ru=4, is_home=True),
        turn=25,
    )
    orders_strike = bot.get_orders(obs_strike)
    sent_to_eh = sum(o.ships for o in orders_strike if o.from_star == "S" and o.to_star == "EH")
    assert sent_to_eh == 298


def test_greedy_bot_returns_no_orders_when_match_already_has_winner():
    obs = _obs(
        _my_star("H", 0, 0, ships=40, base_ru=4, is_home=True),
        _unknown_star("U", 2, 2),
        winner="p1",
    )
    assert GreedyExpansionBot().get_orders(obs) == []


def test_registry_rejects_extra_suffix_on_builtin_bots_and_invalid_registrations():
    for bad_spec in ("bot:passive:extra", "bot:greedy:v2"):
        with pytest.raises(ValueError) as exc_info:
            create_controller(bad_spec)
        msg = str(exc_info.value)
        assert bad_spec in msg
        assert "bot:passive" in msg and "bot:greedy" in msg and "human" in msg

    with pytest.raises(ValueError):
        register_controller("", lambda _s, _seed: PassiveBot())

    with pytest.raises(ValueError):
        register_controller("human", lambda _s, _seed: PassiveBot())

    assert is_human_spec("human") is True
    assert is_human_spec("HUMAN") is False
