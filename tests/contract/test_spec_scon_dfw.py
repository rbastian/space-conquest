"""Contract tests for the scon-dfw spec piece: the property suite (scon-b2j)
parameterized over 2-4 seats, and specs/space_conquest_spec.md updated.

Builds against the engine piece. The property files themselves
(tests/property/test_*.py) must then run every property for N in 2..4; this
file only pins the shared helpers they rely on.
"""

from __future__ import annotations

import copy
import re
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

from src.engine.diplomacy import BROADCAST, OutgoingMessage
from src.env.game_env import GameEnv
from tests.property import strategies
from tests.property.driver import canonical_state, step_turn

SPEC = Path(__file__).resolve().parents[2] / "specs" / "space_conquest_spec.md"


@settings(max_examples=10, deadline=None)
@given(strategies.new_games(num_players=st.sampled_from([2, 3, 4])))
def test_new_games_cover_two_to_four_seats(game):
    assert game.turn == 1 and game.winner is None
    assert sorted(game.players) == list(game.seats)
    expected_stars = 18 if game.num_players == 2 else 26
    assert len(game.stars) == expected_stars


@settings(max_examples=10, deadline=None)
@given(st.data())
def test_turn_orders_cover_living_seats_only(data):
    game = data.draw(strategies.new_games(num_players=st.just(4)))
    game.eliminated = {"p2": 1}
    orders = data.draw(strategies.turn_orders(game))
    assert set(orders) == {"p1", "p3", "p4"}


@settings(max_examples=10, deadline=None)
@given(strategies.played_games(max_turns=6, num_players=st.sampled_from([3, 4])))
def test_played_games_many_seats(game):
    assert game.winner is None
    assert game.num_players in (3, 4)


def test_canonical_state_has_the_multiplayer_keys():
    env = GameEnv(num_players=3)
    env.reset(seed=8)
    state = canonical_state(env.game)
    for key in ("num_players", "eliminated", "drawn_seats", "eliminations_last_turn"):
        assert key in state
    assert state["message_log"] == []


def test_step_turn_matches_game_env_step_with_messages():
    env = GameEnv(num_players=3)
    env.reset(seed=8)
    game = copy.deepcopy(env.game)
    messages = {"p1": [OutgoingMessage(BROADCAST, "peace")], "p3": [OutgoingMessage("p2", "hm")]}
    trace = step_turn(game, {}, messages=messages)
    env.step({}, messages=messages)
    assert canonical_state(trace.after) == canonical_state(env.game)
    assert len(trace.after.message_log) == 2


def test_engine_spec_describes_multiplayer():
    text = SPEC.read_text().lower()
    for needle in (
        "14x12",
        "26 stars",
        "pairwise",
        "eliminat",
        "broadcast",
        "500 characters",
        "not binding",
        "draw",
    ):
        assert needle in text, needle
    assert re.search(r"2\s*(to|-|–|\.\.)\s*4 players", text)
