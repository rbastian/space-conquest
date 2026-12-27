"""Final result of a game for every seat (contract for scon-dfw).

CONTRACT (scon-dfw). The engine piece implements ``game_outcome``; the arena,
trajectory logger, game.py, TUI/text display and server all report results
through it instead of reading ``game.winner`` alone.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from ..models.game import Game

SeatResult = Literal["win", "draw", "loss", "ongoing"]


@dataclass(frozen=True)
class Outcome:
    """Result of a game at the point ``game_outcome`` is called.

    winner:     the winning seat, or None (draw, truncated or still running).
    draw:       seats sharing a draw, seat order. Either everyone eliminated
                together on the final turn (``game.drawn_seats``), or every
                survivor when the game is truncated at max_turns with 2+
                survivors. Empty when there is a winner or the game is ongoing.
    eliminated: seat -> turn it was eliminated (copy of ``game.eliminated``).
    truncated:  True when the game reached max_turns without a winner/draw.
    results:    seat -> "win" | "draw" | "loss" | "ongoing" for every seat.
                Eliminated seats are "loss" unless they are in ``draw``.
    """

    winner: str | None
    draw: tuple[str, ...]
    eliminated: dict[str, int]
    truncated: bool
    results: dict[str, SeatResult]


def game_outcome(game: Game, max_turns: int | None = None) -> Outcome:
    """Summarize ``game``.

    The game is finished when ``game.winner is not None`` or, given
    ``max_turns``, when no winner exists and ``game.turn > max_turns`` (the
    loops have played max_turns turns; ``GameEnv`` truncates after
    ``max_turns`` steps). With ``max_turns=None`` an unfinished game is
    "ongoing" for living seats. Pure: does not modify ``game``.
    """
    raise NotImplementedError("scon-dfw engine piece")
