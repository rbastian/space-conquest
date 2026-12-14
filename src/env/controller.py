"""Cheat-proof controller protocol accepting only fog-of-war observations."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from ..models.order import Order
from .observation import PlayerObservation


@runtime_checkable
class Controller(Protocol):
    """Protocol for player controllers operating on fog-of-war observations.

    Implementations must provide `get_orders(self, obs: PlayerObservation) -> list[Order]`.
    They may also optionally implement lifecycle hooks:
    - `reset(self, player_id: str, seed: int | None = None) -> None`
    - `close(self) -> None`
    """

    def get_orders(self, obs: PlayerObservation) -> list[Order]: ...
