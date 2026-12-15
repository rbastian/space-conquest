"""scon-aew: a stale opponent garrison estimate must not be used once the star is NPC.

Interface assumed by these tests
--------------------------------
Only the existing `GreedyExpansionBot(seed=0).get_orders(obs)`; no new names.
Uses the bead's repro: turn 10 X is the opponent's with a 60-survivor defender
win; turn 11 X is NPC with base_ru 2 and home H holds 40 ships.

Criterion 1: the same bot on turn 11 behaves like a fresh bot.
Criterion 2: these tests fail on the base (the stale bot returns []).
"""

from src.env.observation import ObservedStar, PlayerObservation
from src.models.order import Order
from src.players.bots import GreedyExpansionBot


def _obs(turn, x_owner, x_ru, combats):
    home = ObservedStar("H", "H", 0, 0, True, "me", 3, 40, True)
    x = ObservedStar("X", "X", 1, 0, True, x_owner, x_ru, None, False)
    return PlayerObservation(
        turn=turn,
        player_id="p1",
        home_star="H",
        winner=None,
        stars=(home, x),
        fleets=(),
        combats_last_turn=combats,
        rebellions_last_turn=[],
        hyperspace_losses_last_turn=[],
        order_errors=[],
    )


def _turn10():
    return _obs(
        10,
        "opponent",
        2,
        [{"star_id": "X", "winner": "defender", "defender_survivors": 60}],
    )


def _turn11():
    return _obs(11, "npc", 2, [])


def test_criterion_1_fresh_bot_attacks_rebelled_star():
    # Sanity: the expected behaviour from the bead's evidence.
    assert GreedyExpansionBot().get_orders(_turn11()) == [
        Order(from_star="H", to_star="X", ships=4)
    ]


def test_criterion_1_bot_that_saw_opponent_garrison_attacks_after_rebellion():
    bot = GreedyExpansionBot()
    bot.get_orders(_turn10())
    assert bot.get_orders(_turn11()) == [Order(from_star="H", to_star="X", ships=4)]


def test_criterion_2_stale_bot_matches_fresh_bot():
    bot = GreedyExpansionBot()
    bot.get_orders(_turn10())
    assert bot.get_orders(_turn11()) == GreedyExpansionBot().get_orders(_turn11())


def test_npc_combat_estimate_still_used():
    # Scope guard: a genuine NPC defender estimate keeps being honoured.
    bot = GreedyExpansionBot()
    bot.get_orders(
        _obs(10, "npc", 2, [{"star_id": "X", "winner": "defender", "defender_survivors": 60}])
    )
    orders = bot.get_orders(_obs(11, "npc", 2, []))
    assert orders == [] or sum(o.ships for o in orders if o.to_star == "X") >= 61
