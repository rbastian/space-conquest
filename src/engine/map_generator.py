"""Star map generation logic with balanced quadrant distribution."""

from itertools import permutations
from typing import TypedDict

from ..models import Game, Player, Star
from ..models.game import HomePlacement
from ..models.star import Quadrant
from ..utils import (
    GRID_X,
    GRID_Y,
    HOME_DISTANCE_RANGE,
    HOME_RU,
    GameRNG,
)
from ..utils.constants import RANDOM_HOME_MIN_DISTANCE
from ..utils.distance import chebyshev_distance
from .seats import board_size, seat_ids


class QuadrantConfig(TypedDict):
    """Configuration for a map quadrant."""

    x_range: tuple[int, int]
    y_range: tuple[int, int]
    npc_count: int
    ru_values: list[int]


# Fixed star ID to name mapping (deterministic)
STAR_ID_TO_NAME = {
    "A": "Altair",
    "B": "Bellatrix",
    "C": "Capella",
    "D": "Deneb",
    "E": "Epsilon Eridani",
    "F": "Fomalhaut",
    "G": "Gamma Crucis",
    "H": "Hadar",
    "I": "Izar",
    "J": "Jabbah",
    "K": "Kappa Phoenicis",
    "L": "Lesath",
    "M": "Mintaka",
    "N": "Naos",
    "O": "Ophiuchi",
    "P": "Polaris",
    "R": "Rigel",
    "S": "Sirius",
}

# Extra names for the 26-star board of 3-4 player games (ids Q and T..Z).
EXTRA_STAR_NAMES = {
    "Q": "Quasar Prime",
    "T": "Thuban",
    "U": "Unukalhai",
    "V": "Vega",
    "W": "Wezen",
    "X": "Xamidimura",
    "Y": "Yed Prior",
    "Z": "Zubenelgenubi",
}

# Quadrant definitions for balanced star distribution
# 12x10 board divided into four 6x5 quadrants
QUADRANTS: dict[str, QuadrantConfig] = {
    "Northwest": {  # P1 home region
        "x_range": (0, 5),
        "y_range": (0, 4),
        "npc_count": 4,
        "ru_values": [1, 2, 2, 3],  # 8 RU total
    },
    "Northeast": {  # Neutral
        "x_range": (6, 11),
        "y_range": (0, 4),
        "npc_count": 4,
        "ru_values": [1, 2, 2, 3],  # 8 RU total
    },
    "Southwest": {  # Neutral
        "x_range": (0, 5),
        "y_range": (5, 9),
        "npc_count": 4,
        "ru_values": [1, 2, 2, 3],  # 8 RU total
    },
    "Southeast": {  # P2 home region
        "x_range": (6, 11),
        "y_range": (5, 9),
        "npc_count": 4,
        "ru_values": [1, 2, 2, 3],  # 8 RU total
    },
}


def _get_quadrant_from_coords(x: int, y: int) -> Quadrant:
    """Determine which quadrant a coordinate is in.

    Args:
        x: X coordinate (0-11)
        y: Y coordinate (0-9)

    Returns:
        Quadrant enum value
    """
    if x <= 5 and y <= 4:
        return Quadrant.NORTHWEST
    elif x >= 6 and y <= 4:
        return Quadrant.NORTHEAST
    elif x <= 5 and y >= 5:
        return Quadrant.SOUTHWEST
    else:  # x >= 6 and y >= 5
        return Quadrant.SOUTHEAST


def generate_map(
    seed: int, home_placement: HomePlacement = "corners", num_players: int = 2
) -> Game:
    """Generate a balanced game map with quadrant-based star distribution.

    Args:
        seed: RNG seed for deterministic map generation
        home_placement: Opposite corner regions or random cells at least 6 parsecs apart.
        num_players: 2 gives the classic 12x10 board (unchanged); 3-4 give the
            14x12 board with 26 stars and one home per distinct corner.
    """
    seat_ids(num_players)  # validates 2..4
    if num_players >= 3:
        return _generate_multiseat_map(seed, home_placement, num_players)
    rng = GameRNG(seed)
    occupied_cells: set[tuple[int, int]] = set()

    if home_placement == "corners":
        # Preserve the classic assignment draw and the order of both home draws.
        p1_corner, p2_corner = (0, 0), (GRID_X - 1, GRID_Y - 1)
        if rng.randint(0, 1):
            p1_corner, p2_corner = p2_corner, p1_corner
        corner_assignments = {"p1": p1_corner, "p2": p2_corner}
        p1_home = _place_home_star_in_corner(rng, p1_corner, 3, occupied_cells)
        occupied_cells.add(p1_home)
        p2_home = _place_home_star_in_corner(rng, p2_corner, 3, occupied_cells)
    elif home_placement == "random":
        corner_assignments = None
        cells = [(x, y) for x in range(GRID_X) for y in range(GRID_Y)]
        valid_pairs = [
            (a, b)
            for a in cells
            for b in cells
            if chebyshev_distance(*a, *b) >= RANDOM_HOME_MIN_DISTANCE
        ]
        p1_home, p2_home = rng.choice(valid_pairs)
    else:
        raise ValueError(f"Invalid home_placement: {home_placement!r}")
    occupied_cells.update((p1_home, p2_home))

    # Generate NPC stars by quadrant with balanced RU distribution
    npc_stars: list[dict] = []
    for quad_name in ["Northwest", "Northeast", "Southwest", "Southeast"]:  # Deterministic order
        quad_config = QUADRANTS[quad_name]

        # Shuffle RU values for this quadrant
        ru_values = quad_config["ru_values"].copy()
        rng.shuffle(ru_values)

        # Place stars in this quadrant
        for ru_value in ru_values:
            position = _find_random_cell_in_quadrant(
                rng,
                quad_config["x_range"],
                quad_config["y_range"],
                occupied_cells,
            )
            occupied_cells.add(position)
            npc_stars.append({"position": position, "ru": ru_value, "quadrant": quad_name})

    # Shuffle star IDs for random assignment
    star_ids = list("ABCDEFGHIJKLMNOPRS")
    rng.shuffle(star_ids)

    # Create stars list
    stars: list[Star] = []

    # Add p1 home star (first star in generation order)
    p1_star_id = star_ids[0]
    stars.append(
        Star(
            id=p1_star_id,
            name=STAR_ID_TO_NAME[p1_star_id],
            x=p1_home[0],
            y=p1_home[1],
            quadrant=_get_quadrant_from_coords(p1_home[0], p1_home[1]),
            base_ru=HOME_RU,
            owner="p1",
            npc_ships=0,
            stationed_ships={"p1": HOME_RU, "p2": 0},
        )
    )

    # Add p2 home star (second star in generation order)
    p2_star_id = star_ids[1]
    stars.append(
        Star(
            id=p2_star_id,
            name=STAR_ID_TO_NAME[p2_star_id],
            x=p2_home[0],
            y=p2_home[1],
            quadrant=_get_quadrant_from_coords(p2_home[0], p2_home[1]),
            base_ru=HOME_RU,
            owner="p2",
            npc_ships=0,
            stationed_ships={"p1": 0, "p2": HOME_RU},
        )
    )

    # Add NPC stars (16 stars)
    for i, npc_data in enumerate(npc_stars):
        star_id = star_ids[i + 2]  # Offset by 2 for home stars
        stars.append(
            Star(
                id=star_id,
                name=STAR_ID_TO_NAME[star_id],
                x=npc_data["position"][0],
                y=npc_data["position"][1],
                quadrant=Quadrant[npc_data["quadrant"].upper()],
                base_ru=npc_data["ru"],
                owner=None,
                npc_ships=npc_data["ru"],
                stationed_ships={"p1": 0, "p2": 0},
            )
        )

    # Create players with initial fog-of-war
    p1 = Player(
        id="p1",
        home_star=p1_star_id,
        visited_stars={p1_star_id},  # Home star is visited
        fleets=[],
    )

    p2 = Player(
        id="p2",
        home_star=p2_star_id,
        visited_stars={p2_star_id},  # Home star is visited
        fleets=[],
    )

    # Create game object with corner assignments for replay analysis
    game = Game(
        seed=seed,
        turn=0,
        stars=stars,
        fleets=[],
        players={"p1": p1, "p2": p2},
        rng=rng,
        winner=None,
        turn_history=[],
        fleet_counter={"p1": 0, "p2": 0},
        corner_assignments=corner_assignments,
        home_placement=home_placement,
    )

    return game


def _generate_multiseat_map(seed: int, home_placement: HomePlacement, num_players: int) -> Game:
    """Generate the 14x12, 26-star map of a 3-4 player game.

    Each seat gets a distinct corner (3 players use 3 of the 4). With "corners"
    each home lies within HOME_DISTANCE_RANGE of its corner; with "random" the
    homes are random cells pairwise at least RANDOM_HOME_MIN_DISTANCE apart and
    each seat's corner is the nearest one in the closest distinct assignment.
    NPC stars follow the 2-player rules (RU 1-3, defenders = RU), spread over
    the four 7x6 quadrants.
    """
    width, height, star_count = board_size(num_players)
    seats = seat_ids(num_players)
    rng = GameRNG(seed)
    corners_all = [(0, 0), (width - 1, 0), (0, height - 1), (width - 1, height - 1)]
    occupied: set[tuple[int, int]] = set()
    homes: dict[str, tuple[int, int]] = {}

    if home_placement == "corners":
        corners = corners_all.copy()
        rng.shuffle(corners)
        corner_assignments = dict(zip(seats, corners[:num_players], strict=False))
        for seat in seats:
            cell = _place_home_star_in_corner(
                rng, corner_assignments[seat], HOME_DISTANCE_RANGE[1], occupied, width, height
            )
            homes[seat] = cell
            occupied.add(cell)
    elif home_placement == "random":
        cells = [(x, y) for x in range(width) for y in range(height)]
        chosen: list[tuple[int, int]] = []
        while len(chosen) < num_players:
            valid = [
                c
                for c in cells
                if all(chebyshev_distance(*c, *o) >= RANDOM_HOME_MIN_DISTANCE for o in chosen)
            ]
            if not valid:
                chosen = []  # dead end: draw again
                continue
            chosen.append(rng.choice(valid))
        homes = dict(zip(seats, chosen, strict=True))
        occupied.update(chosen)
        best = min(
            permutations(corners_all, num_players),
            key=lambda perm: sum(
                chebyshev_distance(*homes[seat], *corner)
                for seat, corner in zip(seats, perm, strict=True)
            ),
        )
        corner_assignments = dict(zip(seats, best, strict=True))
    else:
        raise ValueError(f"Invalid home_placement: {home_placement!r}")

    half_x, half_y = width // 2, height // 2
    quadrants = [
        ("Northwest", (0, half_x - 1), (0, half_y - 1)),
        ("Northeast", (half_x, width - 1), (0, half_y - 1)),
        ("Southwest", (0, half_x - 1), (half_y, height - 1)),
        ("Southeast", (half_x, width - 1), (half_y, height - 1)),
    ]
    npc_total = star_count - num_players
    npc_stars: list[tuple[tuple[int, int], int, str]] = []
    for index, (quad_name, x_range, y_range) in enumerate(quadrants):
        count = npc_total // 4 + (1 if index < npc_total % 4 else 0)
        ru_values = ([1, 2, 2, 3] * 2)[:count]
        rng.shuffle(ru_values)
        for ru_value in ru_values:
            cell = _find_random_cell_in_quadrant(rng, x_range, y_range, occupied)
            occupied.add(cell)
            npc_stars.append((cell, ru_value, quad_name))

    names = {**STAR_ID_TO_NAME, **EXTRA_STAR_NAMES}
    star_ids = [chr(ord("A") + i) for i in range(star_count)]
    rng.shuffle(star_ids)
    zero = dict.fromkeys(seats, 0)

    def quadrant(cell: tuple[int, int]) -> Quadrant:
        east, south = cell[0] >= half_x, cell[1] >= half_y
        return [
            [Quadrant.NORTHWEST, Quadrant.SOUTHWEST],
            [Quadrant.NORTHEAST, Quadrant.SOUTHEAST],
        ][east][south]

    stars: list[Star] = []
    players: dict[str, Player] = {}
    for i, seat in enumerate(seats):
        sid = star_ids[i]
        x, y = homes[seat]
        stars.append(
            Star(
                id=sid,
                name=names[sid],
                x=x,
                y=y,
                quadrant=quadrant((x, y)),
                base_ru=HOME_RU,
                owner=seat,
                npc_ships=0,
                stationed_ships={**zero, seat: HOME_RU},
            )
        )
        players[seat] = Player(id=seat, home_star=sid, visited_stars={sid}, fleets=[])
    for i, (cell, ru_value, quad_name) in enumerate(npc_stars):
        sid = star_ids[num_players + i]
        stars.append(
            Star(
                id=sid,
                name=names[sid],
                x=cell[0],
                y=cell[1],
                quadrant=Quadrant[quad_name.upper()],
                base_ru=ru_value,
                owner=None,
                npc_ships=ru_value,
                stationed_ships=dict(zero),
            )
        )

    return Game(
        seed=seed,
        turn=0,
        stars=stars,
        fleets=[],
        players=players,
        rng=rng,
        winner=None,
        turn_history=[],
        corner_assignments=corner_assignments,
        home_placement=home_placement,
        num_players=num_players,
    )


def _place_home_star_in_corner(
    rng: GameRNG,
    corner: tuple[int, int],
    max_dist: int,
    occupied_cells: set[tuple[int, int]],
    width: int = GRID_X,
    height: int = GRID_Y,
) -> tuple[int, int]:
    """Place a home star within max_dist of corner.

    Args:
        rng: Random number generator
        corner: Corner coordinates (x, y)
        max_dist: Maximum Chebyshev distance from corner
        occupied_cells: Set of already occupied cells

    Returns:
        Tuple of (x, y) coordinates for home star

    Raises:
        RuntimeError: If no valid position found
    """
    corner_x, corner_y = corner

    # Generate all valid cells within max_dist
    valid_cells = []
    for x in range(width):
        for y in range(height):
            chebyshev_dist = max(abs(x - corner_x), abs(y - corner_y))
            if chebyshev_dist <= max_dist and (x, y) not in occupied_cells:
                valid_cells.append((x, y))

    if not valid_cells:
        raise RuntimeError(
            f"Could not find unoccupied cell within {max_dist} parsecs of corner {corner}"
        )

    return rng.choice(valid_cells)


def _find_random_cell_in_quadrant(
    rng: GameRNG,
    x_range: tuple[int, int],
    y_range: tuple[int, int],
    occupied: set[tuple[int, int]],
) -> tuple[int, int]:
    """Find random unoccupied cell in quadrant.

    Args:
        rng: Random number generator
        x_range: Tuple of (x_min, x_max) inclusive range
        y_range: Tuple of (y_min, y_max) inclusive range
        occupied: Set of occupied cells

    Returns:
        Tuple of (x, y) coordinates

    Raises:
        RuntimeError: If no unoccupied cell found after max attempts
    """
    x_min, x_max = x_range
    y_min, y_max = y_range

    attempts = 0
    max_attempts = 100

    while attempts < max_attempts:
        x = rng.randint(x_min, x_max)
        y = rng.randint(y_min, y_max)

        if (x, y) not in occupied:
            return (x, y)

        attempts += 1

    raise RuntimeError(
        f"Could not find unoccupied cell in quadrant "
        f"x[{x_min},{x_max}] y[{y_min},{y_max}] after {max_attempts} attempts"
    )
