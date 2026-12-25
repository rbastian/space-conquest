#!/usr/bin/env python3
"""Space Conquest - Main entry point.

A turn-based 4X strategy game where players compete to capture
each other's home stars through fleet management and combat.
"""

import argparse
import sys
from contextlib import nullcontext
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

from src.engine.map_generator import generate_map
from src.engine.turn_executor import TurnExecutor
from src.env.controller import Controller
from src.env.observation import PlayerObservation, build_observation
from src.env.trajectory import TrajectoryLogger, final_stats, turn_meta
from src.interface.display import DisplayManager
from src.interface.human_player import HumanPlayer
from src.models.game import Game
from src.models.order import Order
from src.players.llm_v1_common import FatalProviderError
from src.players.registry import create_controller, is_human_spec
from src.utils.naming import player_display_names
from src.utils.serialization import load_game, save_game

if TYPE_CHECKING:
    from src.interface.tui_player import TUISession

MAX_TURNS = 150


class ControllerAdapter:
    """Adapts an observation-based Controller to GameOrchestrator's get_orders(game) interface."""

    def __init__(self, player_id: str, controller: Controller) -> None:
        self.player_id = player_id
        self.controller = controller
        self._reset_done = False

    def reset(self, seed: int) -> None:
        """Reset the underlying controller once at match start."""
        reset_fn = getattr(self.controller, "reset", None)
        if callable(reset_fn):
            reset_fn(self.player_id, seed)
        self._reset_done = True

    def close(self) -> None:
        """Close the underlying controller if it defines a close hook."""
        close_fn = getattr(self.controller, "close", None)
        if callable(close_fn):
            close_fn()

    def get_orders(self, game: Game, obs: PlayerObservation | None = None) -> list[Order]:
        """Build a fog-filtered observation for this seat and query the controller."""
        if not self._reset_done:
            self.reset(game.seed)
        if obs is None:
            obs = build_observation(game, self.player_id)
        return self.controller.get_orders(obs)


class GameOrchestrator:
    """Manages turn loop and player coordination."""

    def __init__(
        self,
        game: Game,
        p1_controller,
        p2_controller,
        use_tui: bool = False,
        *,
        trajectory_path: Path | None = None,
        controller_specs: dict[str, str] | None = None,
    ):
        """Initialize game orchestrator.

        Args:
            game: Initial game state
            p1_controller: Controller for player 1 (HumanPlayer or TUIPlayer)
            p2_controller: Controller for player 2 (HumanPlayer or TUIPlayer)
            use_tui: Run interactive seats together in one Textual app
        """
        self.trajectory_path = trajectory_path
        self.controller_specs = controller_specs or {"p1": "human", "p2": "human"}
        self.game = game
        self.game.controller_specs = dict(self.controller_specs)
        self.players = {"p1": p1_controller, "p2": p2_controller}
        self.turn_executor = TurnExecutor()
        self.display = DisplayManager()
        self.use_tui = use_tui
        self.tui: TUISession | None = None
        self.last_combat_events = []
        self.last_hyperspace_losses = []
        self.last_rebellion_events = []

    def run(self) -> Game:
        """Main game loop."""
        for player in self.players.values():
            if isinstance(player, ControllerAdapter) and not player._reset_done:
                player.reset(self.game.seed)

        has_human = any(isinstance(p, HumanPlayer) for p in self.players.values())

        # Show welcome message
        if not self.use_tui:
            print("\n" + "=" * 60)
            print("Space Conquest")
            print("=" * 60)
            print("\nGoal: Capture your opponent's home star to win!")
            print("Press Ctrl+C at any time to quit.\n")

            if has_human:
                input("Press Enter to start the game...")

        try:
            logger = TrajectoryLogger(self.trajectory_path) if self.trajectory_path else None
            with logger or nullcontext() as log:
                if self.use_tui:
                    from src.interface.tui_player import TUIPlayer, TUISession

                    human = next(
                        (p for p in self.players.values() if isinstance(p, TUIPlayer)), None
                    )
                    if human:
                        self.tui = TUISession(
                            self.game, human.player_id, partial(self._run_turns, log)
                        )
                        self.tui.run()
                        return self.game
                self._run_turns(log)
        except KeyboardInterrupt:
            if not self.use_tui:
                print("\n\nGame interrupted by user. Exiting...")
            sys.exit(0)
        finally:
            for player in self.players.values():
                if isinstance(player, ControllerAdapter):
                    player.close()

        return self.game

    def _run_turns(self, log: TrajectoryLogger | None) -> None:
        if log:
            game_id = uuid4().hex
            log.log_match_start(
                game_id,
                self.game.seed,
                self.game.home_placement,
                MAX_TURNS,
                "sparse",
                self.controller_specs,
                player_display_names(self.controller_specs, self.game.seed),
            )

        initial_winner = self.game.winner
        if initial_winner is None:
            self._execute_pre_turn_logic()
        while not self.game.winner and self.game.turn <= MAX_TURNS:
            observations = {}
            if log:
                log.log_ground_truth(game_id, self.game)
                observations = {pid: build_observation(self.game, pid) for pid in self.players}

            orders = self._collect_player_orders(observations)
            self._resolve_turn(orders)
            if not self.use_tui:
                self.display.show_turn_comparison(self.game)

            if log:
                winner = self.game.winner
                for pid, obs in observations.items():
                    seat = self.players[pid]
                    controller = seat.controller if isinstance(seat, ControllerAdapter) else seat
                    reward = 0.0
                    if winner in self.players:
                        reward = 1.0 if winner == pid else -1.0
                    log.log_step(
                        game_id,
                        obs.turn,
                        pid,
                        self.controller_specs[pid],
                        obs,
                        orders[pid],
                        self.game.order_errors.get(pid, []),
                        reward,
                        terminated=winner is not None,
                        truncated=winner is None and self.game.turn > MAX_TURNS,
                        meta=turn_meta(controller),
                    )

        turns = self.game.duration(MAX_TURNS)
        if log:
            log.log_match_end(
                game_id, self.game.winner, turns, self.game.winner is None, final_stats(self.game)
            )
        if self.tui:
            report = self.display.format_final_turn(
                self.game,
                self.last_combat_events,
                self.last_rebellion_events,
                hyperspace_losses=self.last_hyperspace_losses,
            )
            self.tui.app.call_later(self.tui.app.show_result, self.game, turns, report)
            return
        if initial_winner is not None:
            return
        if self.game.winner:
            self._show_victory()
        else:
            print(f"\nTurn cap ({MAX_TURNS}) reached without a winner.")
            self.display.show_duration(turns)

    def _execute_pre_turn_logic(self):
        """Execute pre-turn game logic (movement, combat, rebellions, victory check).

        This runs BEFORE players see the game state. After this, turn counter increments.

        Updates:
            - self.last_combat_events
            - self.last_hyperspace_losses
            - self.last_rebellion_events
        """
        try:
            self.game, combat_events, hyperspace_losses, rebellion_events = (
                self.turn_executor.execute_pre_turn_logic(self.game)
            )
            self.last_combat_events = combat_events
            self.last_hyperspace_losses = hyperspace_losses
            self.last_rebellion_events = rebellion_events
        except Exception as e:
            if self.use_tui:
                raise
            print(f"Error executing pre-turn logic: {e}")
            print("Game cannot continue. Exiting...")
            sys.exit(1)

    def _collect_player_orders(
        self, observations: dict[str, PlayerObservation]
    ) -> dict[str, list[Order]]:
        """Collect orders from both players.

        Returns:
            Dictionary mapping player ID to list of orders
        """
        orders = {}
        names = player_display_names(self.controller_specs, self.game.seed)
        for pid, controller in self.players.items():
            if (
                self.tui
                and not isinstance(controller, ControllerAdapter)
                and is_human_spec(self.controller_specs[pid])
            ):
                orders[pid] = self.tui.human_orders(self.game, pid)
                continue
            try:
                if self.tui:
                    orders[pid] = self.tui.ai_orders(
                        self.game,
                        names[pid],
                        partial(controller.get_orders, self.game, observations.get(pid)),
                    )
                elif isinstance(controller, ControllerAdapter) and pid in observations:
                    orders[pid] = controller.get_orders(self.game, observations[pid])
                else:
                    orders[pid] = controller.get_orders(self.game)
            except (KeyboardInterrupt, FatalProviderError):
                raise
            except Exception as e:
                if not self.use_tui:
                    print(f"Error getting orders from {pid}: {e}")
                orders[pid] = []
        return orders

    def _resolve_turn(self, orders: dict[str, list[Order]]) -> None:
        """Resolve orders and check rebellions and victory before producing ships."""
        try:
            self.game = self.turn_executor.execute_phase_orders(self.game, orders)
            self._execute_pre_turn_logic()
            if self.game.winner is None:
                self.game = self.turn_executor.execute_phase_production(self.game)
        except Exception as e:
            if self.use_tui:
                raise
            print(f"Error resolving turn: {e}")
            print("Game cannot continue. Exiting...")
            sys.exit(1)

    def _show_victory(self) -> None:
        """Display enhanced victory message."""
        # Collect tool usage statistics from players
        tool_usage_stats = {}
        for player_id, player in self.players.items():
            if hasattr(player, "get_tool_usage_stats"):
                tool_usage_stats[player_id] = player.get_tool_usage_stats()

        # Use the enhanced victory screen with stored events
        self.display.show_enhanced_victory(
            self.game,
            self.last_combat_events,
            self.last_hyperspace_losses,
            self.last_rebellion_events,
            tool_usage_stats,
        )


def _build_seat(player_id: str, spec: str, seed: int, use_tui: bool):
    """Build the controller or human seat for `player_id` from `spec`."""
    if is_human_spec(spec):
        if use_tui:
            from src.interface.tui_player import TUIPlayer

            return TUIPlayer(player_id)
        return HumanPlayer(player_id)

    try:
        controller = create_controller(spec, seed=seed)
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(2)
    return ControllerAdapter(player_id, controller)


def main():
    """Main entry point."""
    parser = argparse.ArgumentParser(
        description="Space Conquest - Turn-based 4X Strategy Game",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  %(prog)s                                      # Start new game, human vs human (text mode)
  %(prog)s --tui                                # Start with terminal user interface (TUI)
  %(prog)s --p1 human --p2 bot:greedy --tui     # Human vs scripted bot in TUI
  %(prog)s --p1 bot:greedy --p2 bot:passive     # Automated match between controllers
  %(prog)s --mode hvh --seed 42                 # Specific seed
  %(prog)s --load savegame.json                 # Load saved game
  %(prog)s --save mygame.json                   # Auto-save after game
        """,
    )

    parser.add_argument(
        "--mode",
        choices=["hvh"],
        default="hvh",
        help="Game mode: hvh=human vs human (default: hvh)",
    )
    parser.add_argument(
        "--p1",
        type=str,
        default="human",
        metavar="SPEC",
        help="Controller spec for player 1 (default: human; v1 AI specs take a :lessons suffix)",
    )
    parser.add_argument(
        "--p2",
        type=str,
        default="human",
        metavar="SPEC",
        help="Controller spec for player 2 (default: human; v1 AI specs take a :lessons suffix)",
    )
    parser.add_argument(
        "--home-placement",
        choices=("corners", "random"),
        default="corners",
        help="Place homes near opposite corners (default) or randomly at least 6 parsecs apart.",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=42,
        help="Random seed for map generation (default: 42)",
    )
    parser.add_argument("--load", type=str, metavar="FILE", help="Load game from JSON file")
    parser.add_argument(
        "--save",
        type=str,
        metavar="FILE",
        help="Save game to JSON file after completion",
    )
    parser.add_argument(
        "--tui",
        action="store_true",
        help="Use terminal user interface (TUI) for human players instead of basic text mode",
    )

    parser.add_argument(
        "--log-trajectory", type=Path, metavar="PATH", help="Append match records to a JSONL file."
    )
    args = parser.parse_args()

    if args.tui and not is_human_spec(args.p1) and not is_human_spec(args.p2):
        print(
            "Error: --tui requires at least one human seat (--p1 human or --p2 human).",
            file=sys.stderr,
        )
        sys.exit(2)

    # Initialize game and player controllers
    if args.load:
        if not args.tui:
            print(f"Loading game from {args.load}...")
        try:
            game = load_game(args.load)
            if not args.tui:
                print(f"Game loaded successfully (Turn {game.turn}, Seed {game.seed})")
        except FileNotFoundError:
            print(f"Error: File {args.load} not found.")
            sys.exit(1)
        except Exception as e:
            print(f"Error loading game: {e}")
            sys.exit(1)
        p1 = _build_seat("p1", args.p1, game.seed, args.tui)
        p2 = _build_seat("p2", args.p2, game.seed, args.tui)
    else:
        p1 = _build_seat("p1", args.p1, args.seed, args.tui)
        p2 = _build_seat("p2", args.p2, args.seed, args.tui)
        if not args.tui:
            print(f"Generating new map with seed {args.seed}...")
        game = generate_map(args.seed, home_placement=args.home_placement)
        if not args.tui:
            print("Map generated successfully!")

    for player in (p1, p2):
        if isinstance(player, ControllerAdapter):
            player.reset(game.seed)

    # Run game
    orchestrator = GameOrchestrator(
        game,
        p1,
        p2,
        use_tui=args.tui,
        trajectory_path=args.log_trajectory,
        controller_specs={"p1": args.p1, "p2": args.p2},
    )
    try:
        final_game = orchestrator.run()
    except FatalProviderError as exc:
        print(exc, file=sys.stderr)
        sys.exit(1)

    # Save if requested
    if args.save:
        if not args.tui:
            print(f"\nSaving game to {args.save}...")
        try:
            save_game(final_game, args.save)
            if not args.tui:
                print("Game saved successfully!")
        except Exception as e:
            print(f"Error saving game: {e}")


if __name__ == "__main__":
    main()
