"""Pure-Python PettingZoo-style parallel step environment for Space Conquest."""

from __future__ import annotations

from typing import Any, Literal

from ..engine.map_generator import generate_map
from ..engine.turn_executor import TurnExecutor
from ..models.game import Game, HomePlacement
from ..models.order import Order
from .observation import PlayerObservation, build_observation


class GameEnv:
    """Two-player simultaneous-move parallel environment without external RL deps."""

    AGENTS: tuple[str, str] = ("p1", "p2")

    def __init__(
        self,
        max_turns: int = 150,
        reward_mode: Literal["sparse", "shaped"] = "sparse",
        default_seed: int = 42,
        home_placement: HomePlacement = "corners",
        controller_specs: dict[str, str] | None = None,
    ) -> None:
        if max_turns < 1:
            raise ValueError(f"max_turns must be >= 1, got {max_turns}")
        if reward_mode not in ("sparse", "shaped"):
            raise ValueError(f"reward_mode must be 'sparse' or 'shaped', got {reward_mode!r}")

        self.home_placement = home_placement
        self.max_turns: int = max_turns
        self.reward_mode: Literal["sparse", "shaped"] = reward_mode
        self.default_seed: int = default_seed
        self.controller_specs: dict[str, str] | None = controller_specs
        self.possible_agents: list[str] = list(self.AGENTS)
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
        game = generate_map(actual_seed, home_placement=self.home_placement)
        if self.controller_specs is not None:
            game.controller_specs = dict(self.controller_specs)
        game, _, _, _ = self._executor.execute_pre_turn_logic(game)

        self._game = game
        self._steps_taken = 0
        self.agents = list(self.AGENTS)

        obs = {pid: build_observation(game, pid) for pid in self.AGENTS}
        infos = {pid: self._build_info(game, pid) for pid in self.AGENTS}
        return obs, infos

    def step(
        self, actions: dict[str, list[Order]]
    ) -> tuple[
        dict[str, PlayerObservation],
        dict[str, float],
        dict[str, bool],
        dict[str, bool],
        dict[str, dict[str, Any]],
    ]:
        """Advance one turn with simultaneous orders from both players."""
        if self._game is None or not self.agents:
            raise RuntimeError("Cannot call step() before reset() or after episode has ended.")

        game = self._game
        before_potentials = (
            {pid: self._compute_potential(game, pid) for pid in self.AGENTS}
            if self.reward_mode == "shaped"
            else None
        )

        orders_dict = {pid: list(actions.get(pid, [])) for pid in self.AGENTS}
        game = self._executor.execute_phase_orders(game, orders_dict)
        game, _, _, _ = self._executor.execute_pre_turn_logic(game)
        if game.winner is None:
            game = self._executor.execute_phase_production(game)

        self._game = game
        self._steps_taken += 1

        if game.winner in ("p1", "p2", "draw"):
            terminations = {"p1": True, "p2": True}
            truncations = {"p1": False, "p2": False}
            self.agents = []
        elif self._steps_taken >= self.max_turns:
            terminations = {"p1": False, "p2": False}
            truncations = {"p1": True, "p2": True}
            self.agents = []
        else:
            terminations = {"p1": False, "p2": False}
            truncations = {"p1": False, "p2": False}

        if game.winner == "p1":
            rewards = {"p1": 1.0, "p2": -1.0}
        elif game.winner == "p2":
            rewards = {"p1": -1.0, "p2": 1.0}
        elif game.winner == "draw" or self.reward_mode == "sparse":
            rewards = {"p1": 0.0, "p2": 0.0}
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

        obs = {pid: build_observation(game, pid) for pid in self.AGENTS}
        infos = {pid: self._build_info(game, pid) for pid in self.AGENTS}
        return obs, rewards, terminations, truncations, infos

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
