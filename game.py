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

from src.engine.diplomacy import submit_messages
from src.engine.map_generator import generate_map
from src.engine.outcome import game_outcome
from src.engine.turn_executor import TurnExecutor
from src.env.controller import Controller, collect_outgoing_messages
from src.env.observation import PlayerObservation, build_observation
from src.env.trajectory import TrajectoryLogger, final_stats, turn_meta
from src.interface.display import DisplayManager
from src.interface.human_player import HumanPlayer
from src.models.game import Game
from src.models.order import Order
from src.players.llm_v1_common import FatalProviderError
from src.players.registry import create_controller, is_human_spec
from src.utils.naming import (
    NamingResult,
    identity_records,
    player_display_names,
    resolve_identities,
)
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

    def pop_outgoing_messages(self):
        """Messages of the underlying controller (none for bots)."""
        return collect_outgoing_messages(self.controller)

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
        p3_controller=None,
        p4_controller=None,
        trajectory_path: Path | None = None,
        controller_specs: dict[str, str] | None = None,
        name_presets: dict[str, str] | None = None,
        choose_identities: bool = True,
    ):
        """Initialize game orchestrator.

        Args:
            game: Initial game state
            p1_controller: Controller for player 1 (HumanPlayer or TUIPlayer)
            p2_controller: Controller for player 2 (HumanPlayer or TUIPlayer)
            p3_controller: Controller for player 3 (3-4 seat games), else None
            p4_controller: Controller for player 4 (4 seat games), else None
            use_tui: Run interactive seats together in one Textual app
            name_presets: CONTRACT (scon-hb2, piece runner): seat -> raw --pN-name text;
                those seats are neither prompted nor asked.
            choose_identities: CONTRACT (scon-hb2): True for a new game - before
                match_start and turn 1 every human and LLM seat picks an identity
                (naming.resolve_identities), stored on game.identities and logged.
                False (a loaded game) keeps game.identities as saved, no requests.
        """
        self.name_presets = dict(name_presets or {})
        self.choose_identities = choose_identities
        self.trajectory_path = trajectory_path
        self.controller_specs = controller_specs or dict.fromkeys(game.seats, "human")
        self.game = game
        self.game.controller_specs = dict(self.controller_specs)
        controllers = (p1_controller, p2_controller, p3_controller, p4_controller)
        self.players = {
            seat: controller
            for seat, controller in zip(game.seats, controllers, strict=False)
            if controller is not None
        }
        self.message_errors: dict[str, list[str]] = {}
        self.turn_executor = TurnExecutor()
        self.display = DisplayManager()
        self.use_tui = use_tui
        self.tui: TUISession | None = None
        self.last_combat_events = []
        self.last_hyperspace_losses = []
        self.last_rebellion_events = []

    @property
    def humans(self) -> set[str]:
        return {
            pid
            for pid, player in self.players.items()
            if not isinstance(player, ControllerAdapter)
            and is_human_spec(self.controller_specs[pid])
        }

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
            print("\nGoal: Capture your opponents' home stars to win!")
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
                        self.tui.app.humans = self.humans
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

    def _resolve_identities(self) -> NamingResult:
        """Pick the seats' identities for a new game; a loaded game keeps its saved ones."""
        if not self.choose_identities:
            return NamingResult(identities=dict(self.game.identities))
        llm_controllers = {
            seat: player.controller
            for seat, player in self.players.items()
            if isinstance(player, ControllerAdapter)
        }
        if self.tui:
            ask_human = self.tui.ask_identity
        else:

            def ask_human(seat: str) -> tuple[str, str]:
                return self.players[seat].ask_identity()

        # A seat named "human" but played by a controller is not asked (it keeps today's name).
        humans = self.humans
        specs = {
            seat: spec
            for seat, spec in self.controller_specs.items()
            if not is_human_spec(spec) or seat in humans
        }
        result = resolve_identities(
            specs,
            self.game.seed,
            controllers=llm_controllers,
            ask_human=ask_human,
            preset=self.name_presets,
        )
        self.game.identities = dict(result.identities)
        return result

    def _run_turns(self, log: TrajectoryLogger | None) -> None:
        naming = self._resolve_identities()
        if log:
            game_id = uuid4().hex
            log.log_match_start(
                game_id,
                self.game.seed,
                self.game.home_placement,
                MAX_TURNS,
                "sparse",
                self.controller_specs,
                player_display_names(self.controller_specs, self.game.seed, self.game.identities),
                identity_records(self.controller_specs, self.game.seed, naming)
                if naming.identities
                else None,
            )

        initial_winner = self.game.winner
        if initial_winner is None:
            self._execute_pre_turn_logic()
        while not self.game.winner and self.game.turn <= MAX_TURNS:
            observations = {}
            if log:
                log.log_ground_truth(game_id, self.game)
                observations = {
                    pid: build_observation(self.game, pid) for pid in self.game.living_seats()
                }

            logged_before = len(self.game.message_log)
            orders = self._collect_player_orders(observations)
            self._resolve_turn(orders)
            if log:
                log.log_messages(game_id, self.game.message_log[logged_before:])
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
                    elif winner is None and not self.game.is_alive(pid):
                        reward = -1.0
                    log.log_step(
                        game_id,
                        obs.turn,
                        pid,
                        self.controller_specs[pid],
                        obs,
                        orders[pid],
                        self.game.order_errors.get(pid, []),
                        reward,
                        terminated=winner is not None or not self.game.is_alive(pid),
                        truncated=winner is None
                        and self.game.is_alive(pid)
                        and self.game.turn > MAX_TURNS,
                        meta=turn_meta(controller),
                    )

        turns = self.game.duration(MAX_TURNS)
        if log:
            log.log_match_end(
                game_id,
                self.game.winner,
                turns,
                self.game.winner is None,
                final_stats(self.game),
                # 2-player logs stay byte-identical to before multiplayer (AC1).
                game_outcome(self.game, MAX_TURNS) if len(self.game.seats) > 2 else None,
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
            self.display.show_outcome(self.game, game_outcome(self.game, MAX_TURNS))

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
            if not self.use_tui:
                for line in self.display.elimination_notices(self.game, self.humans):
                    print(line)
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
        self._outgoing: dict[str, list] = {}
        names = player_display_names(self.controller_specs, self.game.seed, self.game.identities)
        living = self.game.living_seats()
        humans = self.humans
        if self.tui and humans and humans.isdisjoint(living):
            report = self.display.format_final_turn(
                self.game,
                self.last_combat_events,
                self.last_rebellion_events,
                hyperspace_losses=self.last_hyperspace_losses,
                final=False,
            )
            self.tui.spectate(self.game, report)
        for pid in living:
            controller = self.players[pid]
            if self.tui and pid in humans:
                orders[pid] = self.tui.human_orders(self.game, pid)
                self._outgoing[pid] = self.tui.pop_messages(pid)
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
                self._outgoing[pid] = collect_outgoing_messages(controller)
            except (KeyboardInterrupt, FatalProviderError):
                raise
            except Exception as e:
                if not self.use_tui:
                    print(f"Error getting orders from {pid}: {e}")
                orders[pid] = []
        self._submit_messages()
        return orders

    def _submit_messages(self) -> None:
        """Hand every living seat's harvested messages to the engine before the orders phase."""
        for pid in self.game.living_seats():
            outgoing = self._outgoing.get(pid, [])
            if not outgoing:
                continue
            errors = submit_messages(self.game, pid, outgoing)
            self.message_errors[pid] = errors
            if errors and not self.use_tui:
                for error in errors:
                    print(f"{pid}: {error}")
        self._outgoing = {}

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
        "--p3",
        type=str,
        default=None,
        metavar="SPEC",
        help="Controller spec for player 3 (adds a third seat)",
    )
    parser.add_argument(
        "--p4",
        type=str,
        default=None,
        metavar="SPEC",
        help="Controller spec for player 4 (adds a fourth seat; requires --p3)",
    )
    for n in range(1, 5):
        parser.add_argument(
            f"--p{n}-name",
            type=str,
            default=None,
            metavar="TEXT",
            help=f"Title and name for player {n}, e.g. 'Emperor Vale' (skips the prompt)",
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

    if args.p4 is not None and args.p3 is None:
        print("Error: --p4 requires --p3", file=sys.stderr)
        sys.exit(2)
    specs = {
        seat: spec
        for seat, spec in zip(
            ("p1", "p2", "p3", "p4"), (args.p1, args.p2, args.p3, args.p4), strict=True
        )
        if spec is not None
    }
    name_flags = {
        seat: text
        for seat, text in zip(
            ("p1", "p2", "p3", "p4"),
            (args.p1_name, args.p2_name, args.p3_name, args.p4_name),
            strict=True,
        )
        if text is not None
    }
    for seat in name_flags:
        if seat not in specs:
            print(f"Error: --{seat}-name requires --{seat}", file=sys.stderr)
            sys.exit(2)

    if args.tui and not any(is_human_spec(spec) for spec in specs.values()):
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
        if game.num_players != len(specs):
            print(
                f"Error: {args.load} has {game.num_players} seats but {len(specs)} were given "
                "(use --p3/--p4 to match).",
                file=sys.stderr,
            )
            sys.exit(2)
        seed = game.seed
    else:
        seed = args.seed
    seats = {seat: _build_seat(seat, spec, seed, args.tui) for seat, spec in specs.items()}
    if not args.load:
        if not args.tui:
            print(f"Generating new map with seed {args.seed}...")
        game = generate_map(args.seed, home_placement=args.home_placement, num_players=len(specs))
        if not args.tui:
            print("Map generated successfully!")

    for player in seats.values():
        if isinstance(player, ControllerAdapter):
            player.reset(game.seed)

    # Run game
    orchestrator = GameOrchestrator(
        game,
        seats["p1"],
        seats["p2"],
        use_tui=args.tui,
        p3_controller=seats.get("p3"),
        p4_controller=seats.get("p4"),
        trajectory_path=args.log_trajectory,
        controller_specs=specs,
        name_presets=name_flags,
        choose_identities=not args.load,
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
