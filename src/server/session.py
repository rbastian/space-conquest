"""Game session management for two-seat gameplay."""

import asyncio
import inspect
import logging
import secrets
import uuid
from dataclasses import dataclass, field
from typing import Protocol, cast, get_type_hints

from fastapi import WebSocket

from ..engine.map_generator import generate_map
from ..engine.turn_executor import TurnExecutor
from ..env.controller import Controller as ObservationController
from ..env.observation import PlayerObservation, build_observation, player_participated_in_combat
from ..models.game import Game, HomePlacement
from ..models.order import Order
from ..models.star import Star
from ..utils.naming import player_display_names

logger = logging.getLogger(__name__)

SEAT_IDS = ("p1", "p2")


class LegacyController(Protocol):
    """Legacy opponent controller interface matching game.py's get_orders(game) contract."""

    def get_orders(self, game: Game) -> list[Order]: ...


Controller = ObservationController | LegacyController


def _controller_expects_game(controller: Controller) -> bool:
    """Return True if `controller.get_orders` expects a legacy `Game` instead of `PlayerObservation`."""
    method = controller.get_orders
    try:
        sig = inspect.signature(method)
    except (TypeError, ValueError):
        return False

    positional = [
        p
        for p in sig.parameters.values()
        if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]
    if not positional:
        return False

    param = positional[0]
    ann = param.annotation

    if ann is PlayerObservation:
        return False
    if ann is Game:
        return True

    if isinstance(ann, str):
        base = ann.rsplit(".", 1)[-1].strip()
        if base == "PlayerObservation":
            return False
        if base == "Game":
            return True

    if ann is not inspect.Parameter.empty:
        try:
            hints = get_type_hints(method)
            resolved = hints.get(param.name)
            if resolved is PlayerObservation:
                return False
            if resolved is Game:
                return True
        except Exception:
            pass

    return param.name == "game"


@dataclass
class Seat:
    """One player seat in a game session."""

    player_id: str
    token: str = field(default_factory=lambda: secrets.token_urlsafe(16))
    controller: Controller | None = None
    pending_orders: list[Order] | None = None
    connections: set[WebSocket] = field(default_factory=set)


@dataclass
class GameSession:
    """Manages one two-seat game session.

    Coordinates the game state, turn execution, seat tokens, optional
    controller opponents, and per-seat WebSocket connections.
    """

    id: str
    game: Game
    executor: TurnExecutor
    seats: dict[str, Seat]
    phase: str = "AWAITING_ORDERS"  # "AWAITING_ORDERS" | "EXECUTING" | "COMPLETED"
    lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)

    def get_seat_by_token(self, token: str | None) -> Seat | None:
        """Return the seat matching `token`, or None if invalid/missing."""
        if not token:
            return None
        token_bytes = token.encode("utf-8")
        for seat in self.seats.values():
            if secrets.compare_digest(seat.token.encode("utf-8"), token_bytes):
                return seat
        return None

    def other_seat_id(self, player_id: str) -> str:
        """Return the opponent seat ID for `player_id` (two-seat games)."""
        return "p2" if player_id == "p1" else "p1"

    def other_seat_ids(self, player_id: str) -> list[str]:
        """Return the other seats of the game, in seat order."""
        return [seat_id for seat_id in self.seats if seat_id != player_id]

    def awaited_seats(self) -> list[Seat]:
        """Seats whose orders the turn still needs: every seat not eliminated."""
        return [seat for seat_id, seat in self.seats.items() if self.game.is_alive(seat_id)]

    def phase_for(self, player_id: str) -> str:
        """Return the current phase from `player_id`'s perspective."""
        if self.game.winner:
            return "COMPLETED"
        if self.seats[player_id].pending_orders is not None:
            return "WAITING_FOR_OPPONENT"
        return "AWAITING_ORDERS"

    def get_state_for_human(self, player_id: str) -> dict:
        """Serialize game state for a seat with fog-of-war filtering.

        Args:
            player_id: Seat player ID ("p1" or "p2")

        Returns:
            Dictionary with game state filtered to the seat's perspective
        """
        phase = self.phase_for(player_id)
        player = self.game.players[player_id]

        controlled_stars = []
        previously_visited_stars = []
        unvisited_stars = []

        for star in self.game.stars:
            if star.owner == player_id:
                controlled_stars.append(self._serialize_star(star, visited=True, show_ships=True))
            elif star.id in player.visited_stars:
                previously_visited_stars.append(
                    self._serialize_star(star, visited=True, show_ships=False)
                )
            else:
                unvisited_stars.append(self._serialize_star(star, visited=False, show_ships=False))

        own_fleets = [
            self._serialize_fleet(fleet) for fleet in self.game.fleets if fleet.owner == player_id
        ]

        return {
            "turn": self.game.turn,
            "phase": phase,
            "winner": self.game.winner,
            "stars": controlled_stars + previously_visited_stars + unvisited_stars,
            "fleets": own_fleets,
            "yourStars": controlled_stars,
            "yourFleets": own_fleets,
            "displayNames": player_display_names(self.game.controller_specs, self.game.seed),
            "seats": list(self.game.seats),
            "eliminated": dict(self.game.eliminated),
        }

    def _serialize_star(self, star: Star, visited: bool = True, show_ships: bool = True) -> dict:
        """Convert Star to dict for API response with fog-of-war filtering."""
        if not visited:
            return {
                "id": star.id,
                "name": star.name,
                "x": star.x,
                "y": star.y,
                "owner": None,
                "ships": 0,
                "baseRU": 0,
                "isHome": False,
                "visited": False,
            }

        is_home = any(player.home_star == star.id for player in self.game.players.values())
        ships: int | None = None
        if show_ships:
            ships = star.stationed_ships.get(star.owner, 0) if star.owner else star.npc_ships

        return {
            "id": star.id,
            "name": star.name,
            "x": star.x,
            "y": star.y,
            "owner": star.owner,
            "ships": ships,
            "baseRU": star.base_ru,
            "isHome": is_home,
            "visited": True,
        }

    def _serialize_fleet(self, fleet) -> dict:
        """Convert Fleet to dict for API response."""
        return {
            "id": fleet.id,
            "owner": fleet.owner,
            "ships": fleet.ships,
            "origin": fleet.origin,
            "dest": fleet.dest,
            "distRemaining": fleet.dist_remaining,
            "eta": self.game.turn + fleet.dist_remaining,
        }

    def get_last_turn_events(self, player_id: str) -> dict:
        """Get events from the last turn, filtered for `player_id`'s fog-of-war."""
        visible_combats = [
            combat
            for combat in self.game.combats_last_turn
            if player_participated_in_combat(combat, player_id)
        ]

        visible_losses = [
            loss for loss in self.game.hyperspace_losses_last_turn if loss.get("owner") == player_id
        ]

        visible_rebellions = [
            rebellion
            for rebellion in self.game.rebellions_last_turn
            if rebellion.get("owner") == player_id
        ]

        return {
            "combat": visible_combats,
            "rebellions": visible_rebellions,
            "hyperspaceLosses": visible_losses,
        }

    def validate_orders(self, player_id: str, orders: list[dict]) -> list[str]:
        """Validate a seat's orders before submission.

        Returns:
            List of error messages (empty if all valid).
        """
        errors: list[str] = []

        try:
            order_objects: list[Order] = []
            for i, order_dict in enumerate(orders):
                try:
                    order = Order(
                        from_star=order_dict["from"],
                        to_star=order_dict["to"],
                        ships=order_dict["ships"],
                    )
                    order_objects.append(order)
                except (KeyError, TypeError, ValueError) as e:
                    errors.append(f"Order {i}: Invalid format - {e}")

            if errors:
                return errors

            star_dict = {star.id: star for star in self.game.stars}
            order_errors = self.executor._check_over_commitment(
                self.game, player_id, order_objects, star_dict
            )
            if order_errors:
                errors.append(order_errors)

            for i, order in enumerate(order_objects):
                try:
                    self.executor._validate_single_order(self.game, player_id, order, star_dict)
                except ValueError as e:
                    errors.append(f"Order {i}: {e}")

        except Exception as e:
            logger.error(f"Order validation error: {e}", exc_info=True)
            errors.append(f"Validation error: {e}")

        return errors

    def parse_orders(self, orders: list[dict]) -> list[Order]:
        """Convert validated API order dicts to Order objects."""
        return [Order(from_star=o["from"], to_star=o["to"], ships=o["ships"]) for o in orders]

    def get_controller_orders(self, player_id: str) -> list[Order]:
        """Query the controller assigned to `player_id` using an observation or legacy Game."""
        controller = self.seats[player_id].controller
        if controller is None:
            raise RuntimeError(f"Seat {player_id} has no controller")
        if _controller_expects_game(controller):
            return list(cast(LegacyController, controller).get_orders(self.game))
        obs = build_observation(self.game, player_id)
        return list(cast(ObservationController, controller).get_orders(obs))

    async def execute_turn(self) -> None:
        """Execute one complete turn using both seats' pending_orders and clear them."""
        self.phase = "EXECUTING"

        orders_dict = {
            seat_id: list(seat.pending_orders or []) for seat_id, seat in self.seats.items()
        }

        logger.info(
            f"Executing turn {self.game.turn}: "
            + ", ".join(
                f"{seat_id}={len(orders)} orders" for seat_id, orders in orders_dict.items()
            )
        )

        self.game = self.executor.execute_phase_orders(self.game, orders_dict)
        self.game, _, _, _ = self.executor.execute_pre_turn_logic(self.game)
        self.game = self.executor.execute_phase_production(self.game)

        for seat in self.seats.values():
            seat.pending_orders = None

        if self.game.winner:
            logger.info(f"Game {self.id} ended: winner = {self.game.winner}")
            self.phase = "COMPLETED"
        else:
            self.phase = "AWAITING_ORDERS"

    async def send_to_seat(self, player_id: str, message: dict) -> None:
        """Send a JSON message to all connected WebSockets for `player_id`."""
        seat = self.seats[player_id]
        disconnected: list[WebSocket] = []
        for ws in list(seat.connections):
            try:
                await ws.send_json(message)
            except Exception as e:
                logger.warning(f"Failed to send to WebSocket for {player_id}: {e}")
                disconnected.append(ws)

        for ws in disconnected:
            self.remove_connection(player_id, ws)

    def add_connection(self, player_id: str, websocket: WebSocket) -> None:
        """Add a WebSocket connection to a seat."""
        seat = self.seats[player_id]
        seat.connections.add(websocket)
        logger.info(
            f"WebSocket connected to game {self.id} seat {player_id}, "
            f"seat connections: {len(seat.connections)}"
        )

    def remove_connection(self, player_id: str, websocket: WebSocket) -> None:
        """Remove a WebSocket connection from a seat."""
        seat = self.seats[player_id]
        seat.connections.discard(websocket)
        logger.info(
            f"WebSocket disconnected from game {self.id} seat {player_id}, "
            f"remaining: {len(seat.connections)}"
        )


class GameSessionManager:
    """Manages all active game sessions in memory."""

    def __init__(self):
        self.sessions: dict[str, GameSession] = {}

    async def create_session(
        self,
        seed: int | None = None,
        home_placement: HomePlacement = "corners",
        num_players: int = 2,
    ) -> GameSession:
        """Create a new two-seat game session.

        Args:
            seed: Optional RNG seed for determinism
            home_placement: Placement rule for both Home Stars.

        Returns:
            Newly created GameSession
        """
        game_id = f"game-{uuid.uuid4().hex[:8]}"

        if seed is None:
            seed = uuid.uuid4().int % (2**32)

        game = generate_map(seed=seed, home_placement=home_placement, num_players=num_players)

        seats = {player_id: Seat(player_id=player_id) for player_id in game.seats}

        session = GameSession(
            id=game_id,
            game=game,
            executor=TurnExecutor(),
            seats=seats,
        )

        # Run initial pre-turn logic to advance from turn 0 to turn 1
        session.game, _, _, _ = session.executor.execute_pre_turn_logic(session.game)

        self.sessions[game_id] = session

        logger.info(f"Created game {game_id}: seed={seed}")

        return session

    def get(self, game_id: str) -> GameSession | None:
        """Get a game session by ID."""
        return self.sessions.get(game_id)

    def delete(self, game_id: str) -> bool:
        """Delete a game session."""
        if game_id in self.sessions:
            del self.sessions[game_id]
            logger.info(f"Deleted game {game_id}")
            return True
        return False

    async def cleanup_all(self):
        """Clean up all sessions (called on shutdown)."""
        logger.info(f"Cleaning up {len(self.sessions)} game sessions")
        self.sessions.clear()
