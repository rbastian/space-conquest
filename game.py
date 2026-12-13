#!/usr/bin/env python3
"""Space Conquest - Main entry point.

A turn-based 4X strategy game where players compete to capture
each other's home stars through fleet management and combat.
"""

import argparse
import sys

from src.engine.map_generator import generate_map
from src.engine.turn_executor import TurnExecutor
from src.interface.display import DisplayManager
from src.interface.human_player import HumanPlayer
from src.models.game import Game
from src.models.order import Order
from src.utils.serialization import load_game, save_game


class GameOrchestrator:
    """Manages turn loop and player coordination."""

    def __init__(self, game: Game, p1_controller, p2_controller, use_tui: bool = False):
        """Initialize game orchestrator.

        Args:
            game: Initial game state
            p1_controller: Controller for player 1 (HumanPlayer or TUIPlayer)
            p2_controller: Controller for player 2 (HumanPlayer or TUIPlayer)
            use_tui: If True, skip welcome message (TUI shows its own)
        """
        self.game = game
        self.players = {"p1": p1_controller, "p2": p2_controller}
        self.turn_executor = TurnExecutor()
        self.display = DisplayManager()
        self.use_tui = use_tui
        self.last_combat_events = []
        self.last_hyperspace_losses = []
        self.last_rebellion_events = []

    def run(self) -> Game:
        """Main game loop."""
        # Show welcome message
        if not self.use_tui:
            print("\n" + "=" * 60)
            print("Space Conquest")
            print("=" * 60)
            print("\nGoal: Capture your opponent's home star to win!")
            print("Press Ctrl+C at any time to quit.\n")

            input("Press Enter to start the game...")

        try:
            while not self.game.winner:
                # Pre-turn: movement, combat, rebellions (BEFORE player sees state)
                self._execute_pre_turn_logic()

                if self.game.winner:
                    self._show_victory()
                    break

                # Order collection: players see state and give orders
                orders = self._collect_player_orders()

                # Post-turn: process orders, production
                self._execute_post_turn_logic(orders)

                # Show turn comparison after post-turn logic completes
                self.display.show_turn_comparison(self.game)

        except KeyboardInterrupt:
            print("\n\nGame interrupted by user. Exiting...")
            sys.exit(0)

        return self.game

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
            print(f"Error executing pre-turn logic: {e}")
            print("Game cannot continue. Exiting...")
            sys.exit(1)

    def _collect_player_orders(self) -> dict[str, list[Order]]:
        """Collect orders from both players.

        Returns:
            Dictionary mapping player ID to list of orders
        """
        orders = {}
        for pid, controller in self.players.items():
            try:
                orders[pid] = controller.get_orders(self.game)
            except KeyboardInterrupt:
                raise  # Re-raise to be caught by outer try/except
            except Exception as e:
                print(f"Error getting orders from {pid}: {e}")
                orders[pid] = []
        return orders

    def _execute_post_turn_logic(self, orders: dict[str, list[Order]]):
        """Execute post-turn game logic (order processing, production).

        This runs AFTER players submit orders.

        Args:
            orders: Dictionary mapping player ID to list of orders
        """
        try:
            self.game = self.turn_executor.execute_post_turn_logic(self.game, orders)
        except Exception as e:
            print(f"Error executing post-turn logic: {e}")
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


def main():
    """Main entry point."""
    parser = argparse.ArgumentParser(
        description="Space Conquest - Turn-based 4X Strategy Game",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  %(prog)s                                      # Start new game, human vs human (text mode)
  %(prog)s --tui                                # Start with terminal user interface (TUI)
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

    args = parser.parse_args()

    # Initialize game
    if args.load:
        print(f"Loading game from {args.load}...")
        try:
            game = load_game(args.load)
            print(f"Game loaded successfully (Turn {game.turn}, Seed {game.seed})")
        except FileNotFoundError:
            print(f"Error: File {args.load} not found.")
            sys.exit(1)
        except Exception as e:
            print(f"Error loading game: {e}")
            sys.exit(1)
    else:
        print(f"Generating new map with seed {args.seed}...")
        game = generate_map(args.seed)
        print("Map generated successfully!")

    # Create player controllers
    if args.tui:
        from src.interface.tui_player import TUIPlayer

        p1 = TUIPlayer("p1")
        p2 = TUIPlayer("p2")
    else:
        p1 = HumanPlayer("p1")
        p2 = HumanPlayer("p2")

    # Run game
    orchestrator = GameOrchestrator(game, p1, p2, use_tui=args.tui)
    final_game = orchestrator.run()

    # Save if requested
    if args.save:
        print(f"\nSaving game to {args.save}...")
        try:
            save_game(final_game, args.save)
            print("Game saved successfully!")
        except Exception as e:
            print(f"Error saving game: {e}")


if __name__ == "__main__":
    main()
