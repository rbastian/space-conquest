"""Game state container."""

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from ..utils import GameRNG
from .fleet import Fleet
from .player import Player
from .seat_ids import SEAT_IDS
from .star import Star

if TYPE_CHECKING:
    from ..engine.diplomacy import Message
    from ..utils.naming import Identity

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
    players: dict[str, Player] = field(default_factory=dict)  # one per seat
    rng: GameRNG | None = None  # Map generation only
    seat_rng: dict[str, GameRNG] = field(init=False)
    winner: str | None = None  # a seat id, "draw", or None
    turn_history: list[dict] = field(
        default_factory=list
    )  # Event log for replay (format: [{"turn": N, "events": [...]}])
    fleet_counter: dict[str, int] = field(default_factory=dict)  # Fleet ID generation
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
        default_factory=dict
    )  # Track if rebellion explanation has been shown to each player
    corner_assignments: dict[str, tuple[int, int]] | None = (
        None  # Player to corner mapping (for replay analysis)
    )
    # Game-wide statistics tracking
    ships_produced: dict[str, int] = field(default_factory=dict)
    ships_lost_combat: dict[str, int] = field(default_factory=dict)
    ships_lost_hyperspace: dict[str, int] = field(default_factory=dict)
    ships_lost_rebellion: dict[str, int] = field(default_factory=dict)

    home_placement: HomePlacement = "corners"
    # Controller spec per seat, bound by the match runner so names can follow who plays.
    controller_specs: dict[str, str] = field(default_factory=dict, compare=False, repr=False)
    # Number of seats (2..4); seats are seat_ids(num_players).
    num_players: int = 2
    # Seat -> turn its home star was captured (game.turn during that combat phase).
    eliminated: dict[str, int] = field(default_factory=dict)
    # Seats sharing a draw (winner == "draw"), seat order; [] otherwise.
    drawn_seats: list[str] = field(default_factory=list)
    # One {"seat", "captor", "home_star", "turn"} dict per seat eliminated this turn.
    eliminations_last_turn: list[dict] = field(default_factory=list)
    # Accepted diplomacy messages, oldest first (src/engine/diplomacy.py).
    message_log: "list[Message]" = field(default_factory=list)
    # CONTRACT (scon-hb2): seat -> chosen title and name, set by the runner before turn 1
    # (human and LLM seats only). {} means no identities: names derive from the
    # controller specs as before. Saved and loaded; never read by the engine.
    identities: "dict[str, Identity]" = field(default_factory=dict, compare=False)

    @property
    def seats(self) -> tuple[str, ...]:
        """Seat ids of this game, in seat order."""
        return SEAT_IDS[: self.num_players]

    def living_seats(self) -> tuple[str, ...]:
        """Seats not eliminated, in seat order."""
        return tuple(seat for seat in self.seats if seat not in self.eliminated)

    def is_alive(self, seat: str) -> bool:
        """True if ``seat`` is a seat of this game and not eliminated."""
        return seat in self.seats and seat not in self.eliminated

    def duration(self, max_turns: int) -> int:
        """Return the deciding combat turn (including a draw), or the cap at truncation."""
        return self.turn if self.winner is not None else max_turns

    def __post_init__(self):
        """Initialize the map stream and independent gameplay streams."""
        if not (2 <= self.num_players <= len(SEAT_IDS)):
            raise ValueError(f"Invalid num_players: {self.num_players} (must be 2-4)")
        seats = self.seats
        # Per-seat dicts not given get one entry per seat, initialized as p1's.
        for name, empty in (
            ("fleet_counter", 0),
            ("ships_produced", 0),
            ("ships_lost_combat", 0),
            ("ships_lost_hyperspace", 0),
            ("ships_lost_rebellion", 0),
            ("rebellion_explanation_shown", False),
            ("controller_specs", "human"),
        ):
            if not getattr(self, name):
                setattr(self, name, dict.fromkeys(seats, empty))
        if self.rng is None:
            self.rng = GameRNG(self.seed)
        # Random uses the absolute value of integer seeds. Encode the sign
        # before reserving the low bit for the seat.
        seed_id = 2 * self.seed if self.seed >= 0 else -2 * self.seed - 1
        self.seat_rng = {"p1": GameRNG(2 * seed_id + 1), "p2": GameRNG(2 * seed_id + 2)}
        # p3/p4: str seeds, so no game's integer p1/p2 seed can produce the same stream
        # (Random seeds with abs(int), so negative ints would collide).
        for seat in seats[2:]:
            self.seat_rng[seat] = GameRNG(f"seat:{seat}:{seed_id}")
        if self.turn < 0:
            raise ValueError(f"Invalid turn: {self.turn} (must be >= 0)")
        if self.winner is not None and self.winner != "draw" and self.winner not in seats:
            raise ValueError(
                f"Invalid winner: {self.winner} (must be None, 'draw', or one of {seats})"
            )
        self._validate_stars()

    def _validate_stars(self) -> None:
        """Check every star against this game's own board size and seats."""
        from ..engine.seats import board_size

        width, height, _ = board_size(self.num_players)
        seats = self.seats
        for star in self.stars:
            if not (0 <= star.x < width):
                raise ValueError(
                    f"Star {star.id}: x={star.x} is outside the {width}x{height} board "
                    f"of a {self.num_players}-player game (must be 0-{width - 1})"
                )
            if not (0 <= star.y < height):
                raise ValueError(
                    f"Star {star.id}: y={star.y} is outside the {width}x{height} board "
                    f"of a {self.num_players}-player game (must be 0-{height - 1})"
                )
            if star.owner is not None and star.owner not in seats:
                raise ValueError(
                    f"Star {star.id}: owner {star.owner} is not a seat of this game "
                    f"(must be None or one of {seats})"
                )
            extra = [k for k in star.stationed_ships if k not in seats]
            if extra:
                raise ValueError(
                    f"Star {star.id}: stationed_ships has {extra}, not seats of this game "
                    f"(must be among {seats})"
                )
