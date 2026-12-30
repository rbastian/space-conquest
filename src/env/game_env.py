"""Pure-Python PettingZoo-style parallel step environment for Space Conquest."""

from __future__ import annotations

from typing import Any, Literal

from ..engine.diplomacy import OutgoingMessage, submit_messages
from ..engine.map_generator import generate_map
from ..engine.seats import seat_ids
from ..engine.turn_executor import TurnExecutor
from ..models.game import Game, HomePlacement
from ..models.order import Order
from ..utils.naming import Identity
from .observation import PlayerObservation, build_observation


class GameEnv:
    """2-4 seat simultaneous-move parallel environment without external RL deps."""

    AGENTS: tuple[str, str] = ("p1", "p2")

    def __init__(
        self,
        max_turns: int = 150,
        reward_mode: Literal["sparse", "shaped"] = "sparse",
        default_seed: int = 42,
        home_placement: HomePlacement = "corners",
        controller_specs: dict[str, str] | None = None,
        num_players: int = 2,
        identities: dict[str, Identity] | None = None,
    ) -> None:
        """``identities`` (scon-hb2 contract): seat -> chosen identity, copied onto the game
        at every reset like ``controller_specs``."""
        if max_turns < 1:
            raise ValueError(f"max_turns must be >= 1, got {max_turns}")
        if reward_mode not in ("sparse", "shaped"):
            raise ValueError(f"reward_mode must be 'sparse' or 'shaped', got {reward_mode!r}")
        seats = seat_ids(num_players)
        if reward_mode == "shaped" and num_players >= 3:
            raise ValueError("reward_mode 'shaped' is defined only for 2 players")

        self.home_placement = home_placement
        self.max_turns: int = max_turns
        self.reward_mode: Literal["sparse", "shaped"] = reward_mode
        self.default_seed: int = default_seed
        self.controller_specs: dict[str, str] | None = controller_specs
        self.num_players: int = num_players
        self.identities: dict[str, Identity] | None = identities
        self.possible_agents: list[str] = list(seats)
        self.agents: list[str] = []

        self._executor: TurnExecutor = TurnExecutor()
        self._game: Game | None = None
        self._steps_taken: int = 0

    @property
    def game(self) -> Game:
        """Return the active Game instance."""
        if self._game is None:
            raise RuntimeError("Environment must be reset before accessing game.")
        return self._game

    @game.setter
    def game(self, value: Game) -> None:
        self._game = value

    def reset(
        self, seed: int | None = None
    ) -> tuple[dict[str, PlayerObservation], dict[str, dict[str, Any]]]:
        """Reset the environment to turn 1 ready for player orders."""
        actual_seed = self.default_seed if seed is None else seed
        game = generate_map(
            actual_seed, home_placement=self.home_placement, num_players=self.num_players
        )
        if self.controller_specs is not None:
            game.controller_specs = dict(self.controller_specs)
        if self.identities is not None:
            game.identities = dict(self.identities)
        game, _, _, _ = self._executor.execute_pre_turn_logic(game)

        self._game = game
        self._steps_taken = 0
        self.agents = list(game.living_seats())

        obs = {pid: build_observation(game, pid) for pid in self.agents}
        infos = {pid: self._build_info(game, pid) for pid in self.agents}
        return obs, infos

    def step(
        self,
        actions: dict[str, list[Order]],
        messages: dict[str, list[OutgoingMessage]] | None = None,
    ) -> tuple[
        dict[str, PlayerObservation],
        dict[str, float],
        dict[str, bool],
        dict[str, bool],
        dict[str, dict[str, Any]],
    ]:
        """Advance one turn with simultaneous orders (and messages) from the living seats.

        The returned dicts are keyed by every seat alive at the start of the step.
        A seat eliminated in this step gets reward -1.0 (0.0 if it shares a draw)
        and terminated True, then leaves ``agents``.
        """
        if self._game is None or not self.agents:
            raise RuntimeError("Cannot call step() before reset() or after episode has ended.")

        game = self._game
        starting = list(self.agents)
        before_potentials = (
            {pid: self._compute_potential(game, pid) for pid in starting}
            if self.reward_mode == "shaped"
            else None
        )

        if messages:
            for pid in game.living_seats():
                if messages.get(pid):
                    submit_messages(game, pid, messages[pid])

        orders_dict = {pid: list(actions.get(pid, [])) for pid in game.living_seats()}
        game = self._executor.execute_phase_orders(game, orders_dict)
        game, _, _, _ = self._executor.execute_pre_turn_logic(game)
        if game.winner is None:
            game = self._executor.execute_phase_production(game)

        self._game = game
        self._steps_taken += 1

        fallen = {record["seat"] for record in game.eliminations_last_turn}
        if game.winner is not None:
            terminations = dict.fromkeys(starting, True)
            truncations = dict.fromkeys(starting, False)
            self.agents = []
        else:
            truncated = self._steps_taken >= self.max_turns
            terminations = {pid: pid in fallen for pid in starting}
            truncations = {pid: truncated and pid not in fallen for pid in starting}
            self.agents = [] if truncated else list(game.living_seats())

        if game.winner is not None or self.reward_mode == "sparse":
            rewards = {pid: self._sparse_reward(game, pid, fallen) for pid in starting}
        else:
            assert before_potentials is not None
            after_potentials = {pid: self._compute_potential(game, pid) for pid in self.AGENTS}
            p1_ru_delta = after_potentials["p1"][0] - before_potentials["p1"][0]
            p2_ru_delta = after_potentials["p2"][0] - before_potentials["p2"][0]
            p1_ships_delta = after_potentials["p1"][1] - before_potentials["p1"][1]
            p2_ships_delta = after_potentials["p2"][1] - before_potentials["p2"][1]

            raw_p1 = 0.01 * (
                (p1_ru_delta - p2_ru_delta) * 2.0 + (p1_ships_delta - p2_ships_delta) * 0.2
            )
            clipped_p1 = max(-0.2, min(0.2, raw_p1))
            if clipped_p1 == 0.0:
                rewards = {"p1": 0.0, "p2": 0.0}
            else:
                rewards = {"p1": clipped_p1, "p2": -clipped_p1}

        obs = {pid: build_observation(game, pid) for pid in starting}
        infos = {pid: self._build_info(game, pid) for pid in starting}
        return obs, rewards, terminations, truncations, infos

    @staticmethod
    def _sparse_reward(game: Game, player_id: str, fallen: set[str]) -> float:
        """+1 for the winner, -1 for a seat eliminated this step (0 in a draw), else 0."""
        if game.winner == player_id:
            return 1.0
        if player_id in game.drawn_seats:
            return 0.0
        if player_id in fallen:
            return -1.0
        return 0.0

    @staticmethod
    def _compute_potential(game: Game, player_id: str) -> tuple[int, int]:
        """Compute (total owned base_ru, total stationed + in-transit ships) for `player_id`."""
        ru = sum(star.base_ru for star in game.stars if star.owner == player_id)
        ships = sum(star.stationed_ships.get(player_id, 0) for star in game.stars)
        ships += sum(fleet.ships for fleet in game.fleets if fleet.owner == player_id)
        return ru, ships

    @staticmethod
    def _build_info(game: Game, player_id: str) -> dict[str, Any]:
        """Build per-agent step info dictionary."""
        return {
            "turn": game.turn,
            "order_errors": list(game.order_errors.get(player_id, [])),
            "ships_produced": game.ships_produced.get(player_id, 0),
            "ships_lost_combat": game.ships_lost_combat.get(player_id, 0),
            "ships_lost_hyperspace": game.ships_lost_hyperspace.get(player_id, 0),
            "ships_lost_rebellion": game.ships_lost_rebellion.get(player_id, 0),
        }
