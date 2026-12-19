"""Pydantic request schemas for API endpoints."""

from pydantic import BaseModel, ConfigDict, Field

from ...models.game import HomePlacement


class CreateGameRequest(BaseModel):
    """Request to create a new two-player game."""

    seed: int | None = Field(default=None, description="Optional RNG seed for determinism")
    home_placement: HomePlacement = "corners"
    opponent: str = Field(
        default="human",
        description=(
            "Opponent controller spec (e.g., human, bot:greedy, bot:passive, claude:v1; "
            "append :lessons to a v1 LLM spec to use the shared lessons)"
        ),
    )


class OrderRequest(BaseModel):
    """Single move order."""

    model_config = ConfigDict(populate_by_name=True)

    type: str = Field(default="MOVE", description="Order type (currently only MOVE)")
    ships: int = Field(gt=0, description="Number of ships to move")
    from_star: str = Field(alias="from", description="Origin star ID")
    to_star: str = Field(alias="to", description="Destination star ID")


class SubmitOrdersRequest(BaseModel):
    """Request to submit player orders."""

    token: str | None = Field(default=None, description="Seat join token")
    orders: list[dict] = Field(description="List of move orders with keys: ships, from, to")
