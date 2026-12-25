"""Game state container."""

from dataclasses import dataclass, field
from typing import Literal

from ..utils import GameRNG
from .fleet import Fleet
from .player import Player
from .star import Star

HomePlacement = Literal["corners", "random"]


@dataclass
class Game:
    """Main game state container.

    The Game class holds all game state including stars, fleets, players,
    and the random streams for deterministic gameplay. All game logic operates on
    this state.
    """

    seed: int  # RNG seed
    turn: int  # Current turn number
    stars: list[Star] = field(default_factory=list)  # All stars
    fleets: list[Fleet] = field(default_factory=list)  # All fleets
    players: dict[str, Player] = field(default_factory=dict)  # "p1" and "p2"
    rng: GameRNG | None = None  # Map generation only
    seat_rng: dict[str, GameRNG] = field(init=False)
    winner: str | None = None  # "p1", "p2", "draw", or None
    turn_history: list[dict] = field(
        default_factory=list
    )  # Event log for replay (format: [{"turn": N, "events": [...]}])
    fleet_counter: dict[str, int] = field(
        default_factory=lambda: {"p1": 0, "p2": 0}
    )  # Fleet ID generation
    order_errors: dict[str, list[str]] = field(
        default_factory=dict
    )  # Player ID -> list of order error messages
    rebellions_last_turn: list[dict] = field(
        default_factory=list
    )  # Rebellion events from previous turn
    combats_last_turn: list[dict] = field(default_factory=list)  # Combat events from previous turn
    hyperspace_losses_last_turn: list[dict] = field(
        default_factory=list
    )  # Hyperspace loss events from previous turn
    rebellion_explanation_shown: dict[str, bool] = field(
        default_factory=lambda: {"p1": False, "p2": False}
    )  # Track if rebellion explanation has been shown to each player
    corner_assignments: dict[str, tuple[int, int]] | None = (
        None  # Player to corner mapping (for replay analysis)
    )
    # Game-wide statistics tracking
    ships_produced: dict[str, int] = field(default_factory=lambda: {"p1": 0, "p2": 0})
    ships_lost_combat: dict[str, int] = field(default_factory=lambda: {"p1": 0, "p2": 0})
    ships_lost_hyperspace: dict[str, int] = field(default_factory=lambda: {"p1": 0, "p2": 0})
    ships_lost_rebellion: dict[str, int] = field(default_factory=lambda: {"p1": 0, "p2": 0})

    home_placement: HomePlacement = "corners"
    # Controller spec per seat, bound by the match runner so names can follow who plays.
    controller_specs: dict[str, str] = field(
        default_factory=lambda: {"p1": "human", "p2": "human"}, compare=False, repr=False
    )

    def duration(self, max_turns: int) -> int:
        """Return the deciding combat turn (including a draw), or the cap at truncation."""
        return self.turn if self.winner is not None else max_turns

    def __post_init__(self):
        """Initialize the map stream and independent gameplay streams."""
        if self.rng is None:
            self.rng = GameRNG(self.seed)
        # Random uses the absolute value of integer seeds. Encode the sign
        # before reserving the low bit for the seat.
        seed_id = 2 * self.seed if self.seed >= 0 else -2 * self.seed - 1
        self.seat_rng = {"p1": GameRNG(2 * seed_id + 1), "p2": GameRNG(2 * seed_id + 2)}
        if self.turn < 0:
            raise ValueError(f"Invalid turn: {self.turn} (must be >= 0)")
        if self.winner not in (None, "p1", "p2", "draw"):
            raise ValueError(f"Invalid winner: {self.winner} (must be None, 'p1', 'p2', or 'draw')")
