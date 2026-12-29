"""Cheat-proof controller protocol accepting only fog-of-war observations."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from ..engine.diplomacy import OutgoingMessage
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


# --- CONTRACT (scon-dfw): diplomacy hook --------------------------------------
# Controllers that talk (humans, LLM v1 players) also implement
#     pop_outgoing_messages(self) -> list[OutgoingMessage]
# returning the messages produced since the last call (normally during the
# get_orders call of this turn) and clearing them. Bots do not implement it.
# Turn loops call collect_outgoing_messages(controller) right after get_orders
# and pass the result to submit_messages (or GameEnv.step(messages=...)).


def collect_outgoing_messages(controller: object) -> list[OutgoingMessage]:
    """Return ``controller.pop_outgoing_messages()`` as a list, or [] if it has no such hook.

    Implemented by the engine piece. Never raises because the hook is missing.
    """
    hook = getattr(controller, "pop_outgoing_messages", None)
    if hook is None:
        return []
    return list(hook())
