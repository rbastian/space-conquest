"""Player data model with fog-of-war knowledge."""

from dataclasses import dataclass, field

from .seat_ids import SEAT_IDS


@dataclass
class Player:
    """Player state with fog-of-war knowledge.

    Each player maintains their own view of the game state through visited_stars.
    Once a star is visited, the player has real-time intelligence on its current
    state (RU and ownership) by checking the actual star data.
    """

    id: str  # "p1".."p4"
    home_star: str  # Home star ID
    visited_stars: set[str] = field(default_factory=set)  # Stars visited by fleet arrivals
    fleets: list = field(default_factory=list)  # Player's fleets in transit (Fleet objects)

    def __post_init__(self):
        """Validate player data after initialization."""
        if self.id not in SEAT_IDS:
            raise ValueError(f"Invalid player id: {self.id} (must be one of 'p1'..'p4')")
        if not self.home_star:
            raise ValueError("home_star cannot be empty")
