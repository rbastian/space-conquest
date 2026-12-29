"""FastAPI server for Space Conquest game.

Provides HTTP/WebSocket API for two-seat human-vs-human (or controller) gameplay.
"""

import asyncio
import logging
import os
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from ..players.registry import create_controller, is_human_spec
from .schemas.requests import CreateGameRequest, SubmitOrdersRequest
from .schemas.responses import (
    CreateGameResponse,
    GameStateResponse,
    OpponentInfo,
    SeatInfo,
    SubmitOrdersResponse,
)
from .session import GameSessionManager

# Configure logging
logging.basicConfig(
    level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)

# Global session manager
sessions = GameSessionManager()


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan manager for startup/shutdown."""
    logger.info("Space Conquest server starting...")
    yield
    logger.info("Space Conquest server shutting down...")
    await sessions.cleanup_all()


# Create FastAPI app
app = FastAPI(
    title="Space Conquest API",
    description="Web API for two-player gameplay in Space Conquest",
    version="1.0.0",
    lifespan=lifespan,
)

# Enable CORS for frontend
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ============================================
# API ENDPOINTS
# ============================================


@app.get("/api")
async def api_root():
    """API root endpoint - server health check."""
    return {
        "service": "Space Conquest",
        "status": "operational",
        "activeGames": len(sessions.sessions),
    }


@app.get("/")
async def root():
    """Serve the game frontend."""
    return FileResponse("frontend/index.html")


@app.get("/api/opponents", response_model=list[OpponentInfo])
async def list_opponents():
    """List available opponent controller choices."""
    has_key = bool(os.environ.get("ANTHROPIC_API_KEY", "").strip())
    return [
        OpponentInfo(id="human", label="Human (Share Join Link)", available=True),
        OpponentInfo(id="bot:greedy", label="Bot: Greedy Expansion", available=True),
        OpponentInfo(id="bot:passive", label="Bot: Passive", available=True),
        OpponentInfo(id="claude:v1", label="Claude AI (v1 Tactical)", available=has_key),
        OpponentInfo(
            id="claude:v1:lessons", label="Claude AI (v1 Tactical + Lessons)", available=has_key
        ),
        OpponentInfo(id="claude:v0", label="Claude AI (v0 Minimalist)", available=has_key),
    ]


@app.post("/api/games", response_model=CreateGameResponse)
async def create_game(
    http_request: Request,
    request: CreateGameRequest | None = None,
):
    """Create a new two-seat game and return join tokens/URLs for p1 and p2."""
    try:
        request = request or CreateGameRequest()
        seed = request.seed
        opponent = request.opponent
        actual_seed = seed if seed is not None else (uuid.uuid4().int % (2**32))

        p2_controller = None
        if not is_human_spec(opponent):
            try:
                p2_controller = create_controller(opponent, seed=actual_seed)
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e)) from e

        session = await sessions.create_session(
            seed=actual_seed, home_placement=request.home_placement
        )
        session.game.controller_specs = {"p1": "human", "p2": opponent}
        if p2_controller is not None:
            session.seats["p2"].controller = p2_controller
            reset_fn = getattr(p2_controller, "reset", None)
            if callable(reset_fn):
                reset_fn("p2", session.game.seed)

        base_url = str(http_request.base_url).rstrip("/")
        seats = {
            seat_id: SeatInfo(
                token=session.seats[seat_id].token,
                join_url=f"{base_url}/?game={session.id}&token={session.seats[seat_id].token}",
            )
            for seat_id in session.seats
        }

        return CreateGameResponse(
            game_id=session.id,
            seed=session.game.seed,
            opponent=opponent,
            seats=seats,
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Failed to create game: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=f"Failed to create game: {e}")


@app.get("/api/games/{game_id}/state", response_model=GameStateResponse)
async def get_game_state(game_id: str, token: str | None = None):
    """Get current game state from the perspective of the seat identified by `token`."""
    session = sessions.get(game_id)
    if not session:
        raise HTTPException(status_code=404, detail="Game not found")

    seat = session.get_seat_by_token(token)
    if not seat:
        raise HTTPException(status_code=403, detail="Invalid or missing token")

    return GameStateResponse(
        gameId=game_id,
        playerId=seat.player_id,
        turn=session.game.turn,
        phase=session.phase_for(seat.player_id),
        winner=session.game.winner,
        state=session.get_state_for_human(seat.player_id),
        events=session.get_last_turn_events(seat.player_id),
        submitted=seat.pending_orders is not None,
    )


@app.post("/api/games/{game_id}/orders", response_model=SubmitOrdersResponse)
async def submit_orders(game_id: str, request: SubmitOrdersRequest):
    """Submit orders for a seat; resolve the turn once both seats have submitted."""
    session = sessions.get(game_id)
    if not session:
        raise HTTPException(status_code=404, detail="Game not found")

    seat = session.get_seat_by_token(request.token)
    if not seat:
        raise HTTPException(status_code=403, detail="Invalid or missing token")

    if session.game.winner:
        raise HTTPException(
            status_code=400,
            detail=f"Game already ended. Winner: {session.game.winner}",
        )

    submitted_turn = session.game.turn

    async with session.lock:
        if session.game.turn != submitted_turn or seat.pending_orders is not None:
            raise HTTPException(
                status_code=409,
                detail="Orders already submitted for this turn",
            )

        logger.info(f"Game {game_id}: Validating {len(request.orders)} orders for {seat.player_id}")
        errors = session.validate_orders(seat.player_id, request.orders)
        if errors:
            logger.warning(
                f"Game {game_id}: Order validation failed for {seat.player_id}: {errors}"
            )
            seat.pending_orders = []
        else:
            seat.pending_orders = session.parse_orders(request.orders)

        try:
            # Ask controller seats once every human seat has submitted
            awaited = session.awaited_seats()
            human_seats_done = all(
                s.pending_orders is not None for s in awaited if s.controller is None
            )
            if human_seats_done:
                for other in awaited:
                    if other.controller is not None and other.pending_orders is None:
                        try:
                            other.pending_orders = await asyncio.to_thread(
                                session.get_controller_orders, other.player_id
                            )
                        except Exception:
                            seat.pending_orders = None
                            raise

            all_submitted = all(s.pending_orders is not None for s in awaited)

            if not all_submitted:
                for other_id in session.other_seat_ids(seat.player_id):
                    await session.send_to_seat(other_id, {"type": "OPPONENT_SUBMITTED"})
                return SubmitOrdersResponse(
                    accepted=len(errors) == 0,
                    status="waiting_for_opponent",
                    errors=errors,
                )

            await session.execute_turn()
            logger.info(f"Game {game_id}: Turn {session.game.turn} resolved")

            for seat_id in session.seats:
                await session.send_to_seat(
                    seat_id,
                    {
                        "type": "TURN_RESOLVED",
                        "turn": session.game.turn,
                        "events": session.get_last_turn_events(seat_id),
                        "state": session.get_state_for_human(seat_id),
                        "winner": session.game.winner,
                    },
                )
                if session.game.winner:
                    await session.send_to_seat(
                        seat_id,
                        {"type": "GAME_OVER", "winner": session.game.winner},
                    )

            return SubmitOrdersResponse(
                accepted=len(errors) == 0,
                status="turn_resolved",
                turn=session.game.turn,
                state=session.get_state_for_human(seat.player_id),
                errors=errors,
                winner=session.game.winner,
            )

        except Exception as e:
            logger.error(f"Game {game_id}: Turn execution failed: {e}", exc_info=True)
            session.phase = "AWAITING_ORDERS"
            raise HTTPException(status_code=500, detail=f"Failed to execute turn: {e}")


@app.delete("/api/games/{game_id}")
async def delete_game(game_id: str, token: str | None = None):
    """Delete a game session using either seat's token."""
    session = sessions.get(game_id)
    if not session:
        raise HTTPException(status_code=404, detail="Game not found")

    if not session.get_seat_by_token(token):
        raise HTTPException(status_code=403, detail="Invalid or missing token")

    sessions.delete(game_id)
    return {"message": f"Game {game_id} deleted"}


# ============================================
# WEBSOCKET ENDPOINT
# ============================================


@app.websocket("/ws/games/{game_id}")
async def websocket_endpoint(
    websocket: WebSocket,
    game_id: str,
    token: str | None = None,
):
    """WebSocket connection for per-seat real-time game updates."""
    session = sessions.get(game_id)
    if not session:
        await websocket.accept()
        await websocket.close(code=1008, reason="Game not found")
        return

    seat = session.get_seat_by_token(token)
    if not seat:
        await websocket.accept()
        await websocket.close(code=1008, reason="Invalid or missing token")
        return

    await websocket.accept()
    session.add_connection(seat.player_id, websocket)

    try:
        await websocket.send_json(
            {
                "type": "CONNECTED",
                "gameId": game_id,
                "playerId": seat.player_id,
                "turn": session.game.turn,
                "state": session.get_state_for_human(seat.player_id),
                "submitted": seat.pending_orders is not None,
                "events": session.get_last_turn_events(seat.player_id),
                "winner": session.game.winner,
            }
        )

        logger.info(f"WebSocket connected to game {game_id} seat {seat.player_id}")

        while True:
            data = await websocket.receive_json()
            if data.get("type") == "PING":
                await websocket.send_json({"type": "PONG"})

    except WebSocketDisconnect:
        logger.info(f"WebSocket disconnected from game {game_id} seat {seat.player_id}")
    except Exception as e:
        logger.error(f"WebSocket error in game {game_id}: {e}", exc_info=True)
    finally:
        session.remove_connection(seat.player_id, websocket)


# ============================================
# SERVE FRONTEND STATIC FILES
# ============================================

app.mount("/static", StaticFiles(directory="frontend"), name="static")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000, log_level="info")
