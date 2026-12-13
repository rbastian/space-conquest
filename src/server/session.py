"""Game session management for two-seat gameplay."""

import asyncio
import logging
import secrets
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol

from fastapi import WebSocket

from ..engine.map_generator import generate_map
from ..engine.turn_executor import TurnExecutor
from ..models.game import Game
from ..models.order import Order
from ..models.star import Star

logger = logging.getLogger(__name__)

SEAT_IDS = ("p1", "p2")


class Controller(Protocol):
    """Opponent controller interface matching game.py's get_orders(game) contract."""

    def get_orders(self, game: Game) -> list[Order]: ...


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
    _debug_connections: set[WebSocket] = field(default_factory=set, repr=False)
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
        """Return the opponent seat ID for `player_id`."""
        return "p2" if player_id == "p1" else "p1"

    def phase_for(self, player_id: str) -> str:
        """Return the current phase from `player_id`'s perspective."""
        if self.game.winner:
            return "COMPLETED"
        if self.seats[player_id].pending_orders is not None:
            return "WAITING_FOR_OPPONENT"
        return "AWAITING_ORDERS"

    def get_state_for_human(self, player_id: str, debug: bool = False) -> dict:
        """Serialize game state for a seat with optional fog-of-war filtering.

        Args:
            player_id: Seat player ID ("p1" or "p2")
            debug: If True, return full game state without fog-of-war filtering

        Returns:
            Dictionary with game state filtered to the seat's perspective
        """
        phase = self.phase_for(player_id)

        if debug:
            all_stars = [self._serialize_star(star, visited=True) for star in self.game.stars]
            all_fleets = [self._serialize_fleet(fleet) for fleet in self.game.fleets]
            own_fleets = [f for f in all_fleets if f.get("owner") == player_id]

            return {
                "turn": self.game.turn,
                "phase": phase,
                "winner": self.game.winner,
                "stars": all_stars,
                "fleets": all_fleets,
                "yourStars": [s for s in all_stars if s.get("owner") == player_id],
                "yourFleets": own_fleets,
            }

        player = self.game.players[player_id]

        controlled_stars = []
        previously_visited_stars = []
        unvisited_stars = []

        for star in self.game.stars:
            if star.owner == player_id:
                controlled_stars.append(self._serialize_star(star, visited=True))
            elif star.id in player.visited_stars:
                previously_visited_stars.append(self._serialize_star(star, visited=False))
            else:
                unvisited_stars.append(self._serialize_star(star, visited=False))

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
        }

    def _serialize_star(self, star: Star, visited: bool = True) -> dict:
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

        p1 = self.game.players.get("p1")
        p2 = self.game.players.get("p2")
        is_home = (p1 is not None and star.id == p1.home_star) or (
            p2 is not None and star.id == p2.home_star
        )

        return {
            "id": star.id,
            "name": star.name,
            "x": star.x,
            "y": star.y,
            "owner": star.owner,
            "ships": star.stationed_ships.get(star.owner, 0) if star.owner else star.npc_ships,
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
        player = self.game.players[player_id]

        visible_combats = [
            combat
            for combat in self.game.combats_last_turn
            if combat.get("star_id") in player.visited_stars
        ]

        visible_losses = [
            loss for loss in self.game.hyperspace_losses_last_turn if loss.get("owner") == player_id
        ]

        visible_rebellions = [
            rebellion
            for rebellion in self.game.rebellions_last_turn
            if rebellion.get("star") in player.visited_stars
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

    async def execute_turn(self) -> None:
        """Execute one complete turn using both seats' pending_orders and clear them."""
        self.phase = "EXECUTING"

        orders_dict = {
            seat_id: list(seat.pending_orders or []) for seat_id, seat in self.seats.items()
        }

        logger.info(
            f"Executing turn {self.game.turn}: "
            f"p1={len(orders_dict['p1'])} orders, p2={len(orders_dict['p2'])} orders"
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

    async def send_state_to_seat(
        self, player_id: str, make_message: Callable[[bool], dict]
    ) -> None:
        """Send a per-connection payload (respecting per-socket debug flag) to `player_id`."""
        seat = self.seats[player_id]
        disconnected: list[WebSocket] = []
        normal_payload: dict | None = None
        debug_payload: dict | None = None

        for ws in list(seat.connections):
            is_debug = ws in self._debug_connections
            if is_debug:
                if debug_payload is None:
                    debug_payload = make_message(True)
                payload = debug_payload
            else:
                if normal_payload is None:
                    normal_payload = make_message(False)
                payload = normal_payload

            try:
                await ws.send_json(payload)
            except Exception as e:
                logger.warning(f"Failed to send to WebSocket for {player_id}: {e}")
                disconnected.append(ws)

        for ws in disconnected:
            self.remove_connection(player_id, ws)

    def add_connection(self, player_id: str, websocket: WebSocket, debug: bool = False) -> None:
        """Add a WebSocket connection to a seat."""
        seat = self.seats[player_id]
        seat.connections.add(websocket)
        if debug:
            self._debug_connections.add(websocket)
        logger.info(
            f"WebSocket connected to game {self.id} seat {player_id}, "
            f"seat connections: {len(seat.connections)}"
        )

    def remove_connection(self, player_id: str, websocket: WebSocket) -> None:
        """Remove a WebSocket connection from a seat."""
        seat = self.seats[player_id]
        seat.connections.discard(websocket)
        self._debug_connections.discard(websocket)
        logger.info(
            f"WebSocket disconnected from game {self.id} seat {player_id}, "
            f"remaining: {len(seat.connections)}"
        )


class GameSessionManager:
    """Manages all active game sessions in memory."""

    def __init__(self):
        self.sessions: dict[str, GameSession] = {}

    async def create_session(self, seed: int | None = None) -> GameSession:
        """Create a new two-seat game session.

        Args:
            seed: Optional RNG seed for determinism

        Returns:
            Newly created GameSession
        """
        game_id = f"game-{uuid.uuid4().hex[:8]}"

        if seed is None:
            seed = uuid.uuid4().int % (2**32)

        game = generate_map(seed=seed)

        seats = {player_id: Seat(player_id=player_id) for player_id in SEAT_IDS}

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
