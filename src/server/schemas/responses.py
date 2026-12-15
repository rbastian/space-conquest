"""Pydantic response schemas for API endpoints."""

from pydantic import BaseModel, Field


class SeatInfo(BaseModel):
    """Join information for a single player seat."""

    token: str
    join_url: str


class GameStateResponse(BaseModel):
    """Response containing current game state."""

    gameId: str  # noqa: N815
    playerId: str  # noqa: N815
    turn: int
    phase: str
    winner: str | None
    state: dict
    events: dict | None = None
    submitted: bool


class OpponentInfo(BaseModel):
    """Available opponent controller choice for game creation."""

    id: str
    label: str
    available: bool


class CreateGameResponse(BaseModel):
    """Response after creating a new game."""

    game_id: str
    seed: int
    opponent: str = "human"
    seats: dict[str, SeatInfo]


class SubmitOrdersResponse(BaseModel):
    """Response after submitting orders."""

    accepted: bool
    status: str | None = None
    turn: int | None = None
    state: dict | None = None
    errors: list[str] = Field(default_factory=list)
    winner: str | None = None


class ErrorResponse(BaseModel):
    """Standard error response."""

    error: str
    details: dict | None = None
