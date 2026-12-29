"""Canonical turn driver and state helpers for the property suite (scon-b2j).

The dataclasses, names and documented guarantees are the interface the four
property groups build against (implemented by the foundation bead, scon-b2j.6).

Phase names, in execution order (see README.md, "Canonical turn"):
``PHASES = ("orders", "movement", "combat", "rebellions", "victory", "production")``.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any

from src.engine import turn_executor
from src.engine.diplomacy import OutgoingMessage, message_to_dict, submit_messages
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
        for snap in self.snapshots:
            if snap.phase == name:
                return snap.game
        raise KeyError(name)


def step_turn(
    game: Game,
    orders: dict[str, list[Order]],
    messages: dict[str, list[OutgoingMessage]] | None = None,
) -> TurnTrace:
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
    no orders. Like ``GameEnv.step(actions, messages=...)``, each living seat's
    ``messages`` are submitted (``submit_messages``) before the orders phase,
    and the orders dict covers every living seat (eliminated seats' orders are
    ignored).
    """
    # Looked up at call time so that patches on the module attribute reach us.
    executor = turn_executor.TurnExecutor()
    before = copy.deepcopy(game)
    orders_copy = copy.deepcopy(orders)
    snapshots: list[PhaseSnapshot] = []

    def snap(phase: str) -> None:
        snapshots.append(PhaseSnapshot(phase=phase, game=copy.deepcopy(game)))

    if messages:
        for pid in game.living_seats():
            if messages.get(pid):
                submit_messages(game, pid, messages[pid])

    # Same order dict GameEnv.step builds: every living seat, the submitted Order objects.
    orders_dict = {pid: list(orders.get(pid, [])) for pid in game.living_seats()}
    game = executor.execute_phase_orders(game, orders_dict)
    snap("orders")

    game, hyperspace_losses, arrivals = executor.execute_phase_movement(game)
    snap("movement")

    game, combat_events = executor.execute_phase_combat(game, arrivals)
    snap("combat")

    game, rebellion_events = executor.execute_phase_rebellions(game)
    snap("rebellions")

    game = executor.execute_phase_victory_check(game)
    game.turn += 1
    snap("victory")

    if game.winner is None:
        game = executor.execute_phase_production(game)
        snap("production")

    return TurnTrace(
        before=before,
        orders=orders_copy,
        snapshots=snapshots,
        after=game,
        hyperspace_losses=hyperspace_losses,
        arrivals=arrivals,
        combat_events=combat_events,
        rebellion_events=rebellion_events,
    )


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
      ``hyperspace_losses_last_turn``, ``turn_history``;
    * multiplayer (scon-dfw): ``num_players``, ``eliminated``, ``drawn_seats``,
      ``eliminations_last_turn`` and ``message_log`` (list of ``message_to_dict``).
    """
    assert game.rng is not None
    return {
        "seed": game.seed,
        "home_placement": game.home_placement,
        "turn": game.turn,
        "winner": game.winner,
        "corner_assignments": _jsonable(game.corner_assignments),
        "stars": [
            {
                "id": s.id,
                "name": s.name,
                "x": s.x,
                "y": s.y,
                "base_ru": s.base_ru,
                "owner": s.owner,
                "npc_ships": s.npc_ships,
                "stationed_ships": dict(s.stationed_ships),
            }
            for s in sorted(game.stars, key=lambda s: s.id)
        ],
        "fleets": [
            {
                "id": f.id,
                "owner": f.owner,
                "ships": f.ships,
                "origin": f.origin,
                "dest": f.dest,
                "dist_remaining": f.dist_remaining,
                "rationale": f.rationale,
            }
            for f in game.fleets
        ],
        "players": {
            pid: {"home_star": p.home_star, "visited_stars": sorted(p.visited_stars)}
            for pid, p in game.players.items()
        },
        "fleet_counter": dict(game.fleet_counter),
        "ships_produced": dict(game.ships_produced),
        "ships_lost_combat": dict(game.ships_lost_combat),
        "ships_lost_hyperspace": dict(game.ships_lost_hyperspace),
        "ships_lost_rebellion": dict(game.ships_lost_rebellion),
        "rng_state": _jsonable(game.rng.get_state()),
        "seat_rng_states": {pid: _jsonable(r.get_state()) for pid, r in game.seat_rng.items()},
        "order_errors": _jsonable(game.order_errors),
        "combats_last_turn": _jsonable(game.combats_last_turn),
        "rebellions_last_turn": _jsonable(game.rebellions_last_turn),
        "hyperspace_losses_last_turn": _jsonable(game.hyperspace_losses_last_turn),
        "turn_history": _jsonable(game.turn_history),
        "num_players": game.num_players,
        "eliminated": dict(game.eliminated),
        "drawn_seats": list(game.drawn_seats),
        "eliminations_last_turn": _jsonable(game.eliminations_last_turn),
        "message_log": [message_to_dict(m) for m in game.message_log],
    }


def _jsonable(value: Any) -> Any:
    """Deep copy with tuples and sets as lists (sets sorted), so JSON round-trips."""
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if isinstance(value, (set, frozenset)):
        return sorted(_jsonable(v) for v in value)
    return value


def total_ships(game: Game, player_id: str) -> int:
    """All ships of ``player_id``: stationed at every star plus in every fleet it owns."""
    stationed = sum(s.stationed_ships.get(player_id, 0) for s in game.stars)
    in_flight = sum(f.ships for f in game.fleets if f.owner == player_id)
    return stationed + in_flight
