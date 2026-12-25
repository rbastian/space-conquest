"""Shared Hypothesis strategies for the engine property suite (scon-b2j).

CONTRACT STUB. The foundation child bead implements every function here; the
signatures, return types and documented guarantees are the interface the four
property groups build against. Do not change them without changing the plan.

All strategies build games through the real engine (``generate_map``,
``TurnExecutor``); none patch or stub the RNG.
"""

from __future__ import annotations

from typing import Literal

from hypothesis import strategies as st

from src.models.game import Game, HomePlacement
from src.models.order import Order

SEATS: tuple[str, str] = ("p1", "p2")

# Star ids that never exist on a generated map (the map uses A-P, R, S).
# ``any_orders`` draws from these for "non-existent star" orders.
UNKNOWN_STAR_IDS: tuple[str, ...] = ("Q", "T", "Z", "AA", "a")

OrderKind = Literal["valid", "any"]


def seeds() -> st.SearchStrategy[int]:
    """Game seeds: any int in [-2**31, 2**31 - 1] (negative seeds are legal)."""
    raise NotImplementedError


def placements() -> st.SearchStrategy[HomePlacement]:
    """Home placement mode: ``"corners"`` or ``"random"``."""
    raise NotImplementedError


def new_games(
    seed: st.SearchStrategy[int] | None = None,
    placement: st.SearchStrategy[HomePlacement] | None = None,
) -> st.SearchStrategy[Game]:
    """A fresh game ready for the first orders, exactly as ``GameEnv.reset`` leaves it.

    ``generate_map(seed, home_placement)`` followed by one
    ``TurnExecutor().execute_pre_turn_logic(game)``: ``turn == 1``,
    ``winner is None``, no fleets, each seat owns only its home star with 4
    ships. ``None`` arguments mean ``seeds()`` and ``placements()``.
    Every drawn Game is a new object, never shared between examples.
    """
    raise NotImplementedError


def valid_orders(game: Game, player_id: str, max_orders: int = 4) -> st.SearchStrategy[list[Order]]:
    """Order lists that the engine accepts in full for ``player_id`` in ``game``.

    Guarantees, for the game state as passed (orders are drawn, not executed):
    * 0..max_orders orders; empty when the seat has no ship to send;
    * every origin is a star owned by ``player_id`` with >= 1 stationed ship;
    * every destination is another existing star (any distance);
    * per origin, the summed ``ships`` never exceed the stationed ships;
    * so ``execute_phase_orders`` records no ``order_errors`` for this seat.
    Draws from ``game`` only; never mutates it.
    """
    raise NotImplementedError


def any_orders(game: Game, player_id: str, max_orders: int = 6) -> st.SearchStrategy[list[Order]]:
    """Order lists mixing valid and invalid orders for ``player_id``.

    Every element is a constructible ``Order`` (``ships >= 1``, ``from != to``,
    non-empty ids), so malformed values that ``Order.__post_init__`` rejects
    are NOT produced here (the orders group builds those itself). Each of
    these is reachable, alone or mixed with valid orders:
    * an origin or destination from ``UNKNOWN_STAR_IDS``;
    * an origin that exists but is not owned by ``player_id``;
    * an order whose ``ships`` exceed the origin's stationed ships;
    * a set whose summed ships from one owned origin exceed its stationed
      ships while each single order fits (over-commitment).
    Draws from ``game`` only; never mutates it.
    """
    raise NotImplementedError


def turn_orders(game: Game, kind: OrderKind = "valid") -> st.SearchStrategy[dict[str, list[Order]]]:
    """Orders for both seats: ``{"p1": [...], "p2": [...]}``.

    ``kind="valid"`` draws each seat from ``valid_orders``; ``kind="any"``
    from ``any_orders``.
    """
    raise NotImplementedError


def played_games(max_turns: int = 15, kind: OrderKind = "valid") -> st.SearchStrategy[Game]:
    """A game in progress after 0..max_turns turns of random play.

    Starts from ``new_games()`` and applies ``driver.step_turn`` with
    ``turn_orders(game, kind)`` drawn for each turn. Guarantees:
    * ``winner is None`` (if a turn would end the game, the state from before
      that turn is returned instead);
    * ``1 <= game.turn <= max_turns + 1``;
    * the Game is a new object, never shared between examples.
    """
    raise NotImplementedError
