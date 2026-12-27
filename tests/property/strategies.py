"""Shared Hypothesis strategies for the engine property suite (scon-b2j).

The signatures, return types and documented guarantees are the interface the
four property groups build against (implemented by the foundation bead,
scon-b2j.6). Do not change them without changing the plan.

All strategies build games through the real engine (``generate_map``,
``TurnExecutor``); none patch or stub the RNG.
"""

from __future__ import annotations

from typing import Literal

from hypothesis import strategies as st

from src.engine.map_generator import generate_map
from src.engine.turn_executor import TurnExecutor
from src.models.game import Game, HomePlacement
from src.models.order import Order
from tests.property.driver import step_turn

SEATS: tuple[str, str] = ("p1", "p2")

# Star ids that never exist on a generated map (the map uses A-P, R, S).
# ``any_orders`` draws from these for "non-existent star" orders.
UNKNOWN_STAR_IDS: tuple[str, ...] = ("Q", "T", "Z", "AA", "a")

OrderKind = Literal["valid", "any"]

_RATIONALES = st.one_of(st.none(), st.sampled_from(["attack", "expand", "reinforce"]))


def seeds() -> st.SearchStrategy[int]:
    """Game seeds: any int in [-2**31, 2**31 - 1] (negative seeds are legal)."""
    return st.integers(min_value=-(2**31), max_value=2**31 - 1)


def placements() -> st.SearchStrategy[HomePlacement]:
    """Home placement mode: ``"corners"`` or ``"random"``."""
    return st.sampled_from(["corners", "random"])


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
    seed_st = seeds() if seed is None else seed
    placement_st = placements() if placement is None else placement

    def build(seed_value: int, placement_value: HomePlacement) -> Game:
        game = generate_map(seed_value, home_placement=placement_value)
        game, _, _, _ = TurnExecutor().execute_pre_turn_logic(game)
        return game

    return st.builds(build, seed_st, placement_st)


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
    # Snapshot of the state as passed; the draw never touches ``game``.
    stationed = _stationed(game, player_id)
    star_ids = [s.id for s in game.stars]

    @st.composite
    def draw(data: st.DrawFn) -> list[Order]:
        remaining = dict(stationed)
        count = data(st.integers(min_value=0, max_value=max_orders))
        orders: list[Order] = []
        for _ in range(count):
            origins = [sid for sid, n in remaining.items() if n > 0]
            if not origins:
                break
            origin = data(st.sampled_from(origins))
            dest = data(st.sampled_from([sid for sid in star_ids if sid != origin]))
            ships = data(st.integers(min_value=1, max_value=remaining[origin]))
            remaining[origin] -= ships
            orders.append(Order(origin, dest, ships, data(_RATIONALES)))
        return orders

    return draw()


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
    # Snapshot of the state as passed; the draw never touches ``game``.
    stationed = _stationed(game, player_id)
    star_ids = [s.id for s in game.stars]
    not_owned = [sid for sid in star_ids if sid not in stationed]
    with_ships = [sid for sid, n in stationed.items() if n > 0]

    def other(sid: str) -> st.SearchStrategy[str]:
        return st.sampled_from([d for d in (*star_ids, *UNKNOWN_STAR_IDS) if d != sid])

    @st.composite
    def fitting(data: st.DrawFn) -> Order:
        # Fits its origin alone; several of them can still over-commit it.
        origin = data(st.sampled_from(with_ships))
        dest = data(st.sampled_from([d for d in star_ids if d != origin]))
        ships = data(st.integers(min_value=1, max_value=stationed[origin]))
        return Order(origin, dest, ships, data(_RATIONALES))

    @st.composite
    def unknown_star(data: st.DrawFn) -> Order:
        unknown = data(st.sampled_from(UNKNOWN_STAR_IDS))
        known = data(st.sampled_from(star_ids))
        ships = data(st.integers(min_value=1, max_value=50))
        if data(st.booleans()):
            return Order(unknown, known, ships)
        return Order(known, unknown, ships)

    @st.composite
    def unowned_origin(data: st.DrawFn) -> Order:
        origin = data(st.sampled_from(not_owned))
        return Order(origin, data(other(origin)), data(st.integers(min_value=1, max_value=50)))

    @st.composite
    def too_many_ships(data: st.DrawFn) -> Order:
        origin = data(st.sampled_from(sorted(stationed)))
        extra = data(st.integers(min_value=1, max_value=50))
        return Order(origin, data(other(origin)), stationed[origin] + extra)

    kinds: list[st.SearchStrategy[Order]] = [unknown_star()]
    if with_ships:
        kinds.append(fitting())
    if not_owned:
        kinds.append(unowned_origin())
    if stationed:
        kinds.append(too_many_ships())
    return st.lists(st.one_of(kinds), min_size=0, max_size=max_orders)


def turn_orders(game: Game, kind: OrderKind = "valid") -> st.SearchStrategy[dict[str, list[Order]]]:
    """Orders for both seats: ``{"p1": [...], "p2": [...]}``.

    ``kind="valid"`` draws each seat from ``valid_orders``; ``kind="any"``
    from ``any_orders``.
    """
    per_seat = valid_orders if kind == "valid" else any_orders
    return st.fixed_dictionaries({pid: per_seat(game, pid) for pid in SEATS})


def played_games(max_turns: int = 15, kind: OrderKind = "valid") -> st.SearchStrategy[Game]:
    """A game in progress after 0..max_turns turns of random play.

    Starts from ``new_games()`` and applies ``driver.step_turn`` with
    ``turn_orders(game, kind)`` drawn for each turn. Guarantees:
    * ``winner is None`` (if a turn would end the game, the state from before
      that turn is returned instead);
    * ``1 <= game.turn <= max_turns + 1``;
    * the Game is a new object, never shared between examples.
    """

    @st.composite
    def draw(data: st.DrawFn) -> Game:
        game = data(new_games())
        for _ in range(data(st.integers(min_value=0, max_value=max_turns))):
            trace = step_turn(game, data(turn_orders(game, kind)))
            if game.winner is not None:
                return trace.before
        return game

    return draw()


def _stationed(game: Game, player_id: str) -> dict[str, int]:
    """Stationed ships of ``player_id`` at every star it owns (0 entries kept)."""
    return {s.id: s.stationed_ships.get(player_id, 0) for s in game.stars if s.owner == player_id}
