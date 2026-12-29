"""Seats and board sizes for 2-4 players (contract for scon-dfw).

CONTRACT (scon-dfw). Written by the planner; the engine piece implements the
function bodies and the Game/model changes listed here. Other pieces read them.

Game model changes the engine piece makes (``src/models/game.py``):

* ``Game.num_players: int = 2`` (2..4, ValueError otherwise). A ``Game`` built
  without it is a 2-player game exactly as today: same default dicts
  (``fleet_counter``, ``ships_*``, ``rebellion_explanation_shown`` keyed by
  "p1"/"p2" only), same ``seat_rng`` streams for p1 and p2.
* With ``num_players=N`` every per-seat dict (``fleet_counter``, ``ships_*``,
  ``rebellion_explanation_shown``, ``controller_specs``, ``seat_rng``) has one
  key per seat of ``seat_ids(N)``, initialized as p1's is today.
* ``Game.seats`` (read-only property): ``seat_ids(game.num_players)``.
* ``Game.seat_rng`` holds one stream per seat. p1 and p2 keep today's seeds
  exactly (``2 * seed_id + 1`` and ``2 * seed_id + 2``). p3 and p4 streams are
  deterministic per game seed and must not equal any game's p1/p2 stream seed;
  built as ``GameRNG(f"seat:{seat}:{seed_id}")``. (Negative int seeds would not
  work: ``random.Random`` seeds with ``abs(int)``, so they repeat positive ones.)
* ``Game.eliminated: dict[str, int]``: seat -> turn number (``game.turn`` during
  the combat phase that captured its home). Empty when nobody fell. Saved;
  absent in old saves -> ``{}``.
* ``Game.living_seats() -> tuple[str, ...]``: seats not in ``eliminated``, in
  seat order. ``Game.is_alive(seat) -> bool``.
* ``Game.winner``: None, a seat id ("p1".."p4"), or "draw".
* ``Game.drawn_seats: list[str]``: when ``winner == "draw"`` the seats that
  share the draw (those eliminated together on the final turn), seat order;
  ``[]`` otherwise. A 2-player mutual home capture gives ["p1", "p2"].
* ``Game.eliminations_last_turn: list[dict]``: one dict per seat eliminated
  this turn: {"seat": str, "captor": str, "home_star": str, "turn": int}.
  Public: every living seat's observation sees it.
* ``Game.message_log``: see ``src/engine/diplomacy.py``.
* ``Player.id``, ``Star.owner``, ``Fleet.owner`` accept "p1".."p4". ``Star``
  accepts x in 0..13 and y in 0..11 (the 14x12 board).
"""

from __future__ import annotations

from ..models.seat_ids import SEAT_IDS as _SEAT_IDS

# Seat ids in seat order. Seat order breaks every tie (combat, listing, display).
SEAT_IDS: tuple[str, ...] = _SEAT_IDS
MIN_PLAYERS = 2
MAX_PLAYERS = 4


def seat_ids(num_players: int) -> tuple[str, ...]:
    """The first ``num_players`` seats, e.g. 3 -> ("p1", "p2", "p3"). ValueError outside 2..4."""
    _check(num_players)
    return SEAT_IDS[:num_players]


def board_size(num_players: int) -> tuple[int, int, int]:
    """(width, height, star_count): (12, 10, 18) for 2 players, (14, 12, 26) for 3-4.

    ValueError outside 2..4.
    """
    _check(num_players)
    return (12, 10, 18) if num_players == 2 else (14, 12, 26)


def _check(num_players: int) -> None:
    if not (MIN_PLAYERS <= num_players <= MAX_PLAYERS):
        raise ValueError(
            f"Invalid num_players: {num_players} (must be {MIN_PLAYERS}-{MAX_PLAYERS})"
        )
