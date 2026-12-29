"""Regression for scon-rkt: test_over_commitment_rejects_whole_set was flaky.

Cause: the property built its "valid-looking company" orders with
``Order(sid, dest, n)`` where ``dest`` was drawn from every star except the
*main* origin. When the seat also held ships at ``dest == sid``, ``Order``
raised ``ValueError("Cannot move ships from star to itself")`` inside the
test, a rare random failure that has nothing to do with the engine.

Interface assumed by these tests
--------------------------------
* ``tests.property.test_orders.test_over_commitment_rejects_whole_set`` stays
  a ``@given(st.data())`` property and keeps drawing through ``data.draw``
  (``played_games``, ``st.sampled_from``, ``st.integers``, ``st.booleans``,
  ``valid_orders``). Its original ``inner_test`` is run here with a scripted
  data object that always takes the unluckiest choices: the minimal element of
  every ``sampled_from``/``integers`` draw, ``True`` for every boolean. On a
  state where the seat holds ships at the first non-origin star, the unfixed
  property crashes with ``ValueError``; the fixed one must pass.
* No engine change is needed or expected.
"""

from __future__ import annotations

from hypothesis import find
from hypothesis import strategies as st

from src.engine.map_generator import generate_map
from src.engine.turn_executor import TurnExecutor
from tests.property import test_orders


class _ScriptedData:
    """Stands in for ``st.DataObject``: first draw is the game, the rest are minimal."""

    def __init__(self, game) -> None:
        self._game = game
        self._first = True

    def draw(self, strategy, label=None):
        if self._first:
            self._first = False
            return self._game
        if repr(strategy) == repr(st.booleans()):
            return True
        return find(strategy, lambda _: True)


def _game_with_spare_star():
    game = generate_map(1)
    game, _, _, _ = TurnExecutor().execute_pre_turn_logic(game)
    home = game.players["p1"].home_star
    homes = {game.players["p1"].home_star, game.players["p2"].home_star}
    spare = next(s for s in game.stars if s.id not in homes)
    game.stars.remove(spare)
    game.stars.insert(0, spare)  # first star that is not the origin
    spare.owner = "p1"
    spare.stationed_ships = {"p1": 1}
    origin = next(s for s in game.stars if s.id == home)
    origin.owner = "p1"
    origin.stationed_ships["p1"] = 4
    return game


def test_ac1_ac2_over_commitment_property_survives_spare_order_to_own_star() -> None:
    """AC1/AC2: the unlucky draw (spare order's destination is its own origin) no longer crashes."""
    game = _game_with_spare_star()
    # @given adds .hypothesis at runtime but declares a plain callable.
    inner = test_orders.test_over_commitment_rejects_whole_set.hypothesis.inner_test  # ty: ignore[missing-attribute]
    inner(_ScriptedData(game))
