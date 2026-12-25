"""Canonical turn driver and state helpers for the property suite (scon-b2j).

CONTRACT STUB. The foundation child bead implements the functions; the
dataclasses, names and documented guarantees are the interface the four
property groups build against.

Phase names, in execution order (see README.md, "Canonical turn"):
``PHASES = ("orders", "movement", "combat", "rebellions", "victory", "production")``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from src.engine.combat import CombatEvent, RebellionEvent
from src.engine.movement import FleetArrival, HyperspaceLoss
from src.models.game import Game
from src.models.order import Order

PHASES: tuple[str, ...] = ("orders", "movement", "combat", "rebellions", "victory", "production")


@dataclass
class PhaseSnapshot:
    """The game state right after one phase.

    phase: one of ``PHASES``.
    game:  a deep copy (``copy.deepcopy``) taken right after that phase; later
           phases never change it. For ``"victory"`` the copy is taken after
           ``game.turn += 1``.
    """

    phase: str
    game: Game


@dataclass
class TurnTrace:
    """Everything one ``step_turn`` call did.

    before:            deep copy of the game before the first phase.
    orders:            deep copy of the orders as passed in.
    snapshots:         one PhaseSnapshot per executed phase, in ``PHASES`` order.
                       ``"production"`` is present iff ``after.winner is None``.
    after:             the game object that was passed in, mutated in place
                       (``canonical_state(after) == canonical_state(snapshots[-1].game)``).
    hyperspace_losses: events returned by the movement phase.
    arrivals:          fleet arrivals returned by the movement phase.
    combat_events:     events returned by the combat phase.
    rebellion_events:  events returned by the rebellions phase.
    """

    before: Game
    orders: dict[str, list[Order]]
    snapshots: list[PhaseSnapshot]
    after: Game
    hyperspace_losses: list[HyperspaceLoss]
    arrivals: list[FleetArrival]
    combat_events: list[CombatEvent]
    rebellion_events: list[RebellionEvent]

    def phase(self, name: str) -> Game:
        """Return the snapshot game for phase ``name``; KeyError if it did not run."""
        raise NotImplementedError


def step_turn(game: Game, orders: dict[str, list[Order]]) -> TurnTrace:
    """Run one canonical turn on ``game`` (in place) and return its trace.

    Runs exactly what ``GameEnv.step`` runs, through the public ``TurnExecutor``
    phase methods of one executor (``execute_phase_orders``,
    ``execute_phase_movement``, ``execute_phase_combat`` with the arrivals,
    ``execute_phase_rebellions``, ``execute_phase_victory_check`` then
    ``game.turn += 1``, and ``execute_phase_production`` only if
    ``game.winner is None``). It must call those methods, not the engine
    functions behind them, so that patching ``src.engine.turn_executor``
    module attributes reaches the driver. For the same game and orders the
    result equals ``GameEnv.step`` (by ``canonical_state``).
    Precondition: ``game.winner is None``. Seats missing from ``orders`` send
    no orders.
    """
    raise NotImplementedError


def canonical_state(game: Game) -> dict[str, Any]:
    """A JSON-compatible dict of the whole game state, for equality checks.

    Built directly from the model objects; it must NOT use
    ``src.utils.serialization`` (the save/load properties compare against it).
    ``json.loads(json.dumps(result)) == result`` holds. Keys:

    * ``seed``, ``home_placement``, ``turn``, ``winner``, ``corner_assignments``;
    * ``stars``: list sorted by id of dicts with ``id``, ``name``, ``x``, ``y``,
      ``base_ru``, ``owner``, ``npc_ships``, ``stationed_ships`` (dict as is,
      zero entries kept);
    * ``fleets``: list in ``game.fleets`` order of dicts with ``id``, ``owner``,
      ``ships``, ``origin``, ``dest``, ``dist_remaining``, ``rationale``;
    * ``players``: dict by seat of ``home_star`` and sorted ``visited_stars``;
    * ``fleet_counter``, ``ships_produced``, ``ships_lost_combat``,
      ``ships_lost_hyperspace``, ``ships_lost_rebellion``;
    * ``rng_state`` (``game.rng``) and ``seat_rng_states`` (by seat), as lists;
    * ``order_errors``, ``combats_last_turn``, ``rebellions_last_turn``,
      ``hyperspace_losses_last_turn``, ``turn_history``.
    """
    raise NotImplementedError


def total_ships(game: Game, player_id: str) -> int:
    """All ships of ``player_id``: stationed at every star plus in every fleet it owns."""
    raise NotImplementedError
