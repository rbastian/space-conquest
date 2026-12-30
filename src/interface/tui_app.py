"""Textual TUI application for Space Conquest.

This module provides a modern Terminal User Interface using the Textual framework.
It displays the game map, controlled stars, fleets in transit, and handles player input.
"""

from __future__ import annotations

from time import monotonic
from types import SimpleNamespace
from typing import TYPE_CHECKING

from rich.markup import escape
from textual import events
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal, VerticalScroll
from textual.widgets import Footer, Header, Input, RichLog, Static

from ..engine.diplomacy import BROADCAST, OutgoingMessage
from ..env.observation import build_observation
from ..models.game import Game
from ..models.order import Order
from ..utils.constants import calculate_hyperspace_cumulative_risk
from ..utils.distance import chebyshev_distance
from ..utils.naming import TITLE_SUGGESTIONS
from .command_parser import CommandParser, ErrorType, OrderParseError
from .display import DisplayManager
from .renderer import SEAT_MARKS, MapRenderer, board_dimensions

if TYPE_CHECKING:
    from .tui_player import TUISession


class MapPanel(Static):
    """Widget to display the game map."""

    def __init__(self, *args, **kwargs):
        """Initialize map panel."""
        super().__init__(*args, **kwargs)
        self.renderer = MapRenderer()
        self.border_title = "Map"

    def update_map(self, game: Game, player_id: str) -> None:
        """Update the map display.

        Args:
            game: Current game state
            player_id: Player whose perspective to render
        """
        player = game.players[player_id]
        map_str = self.renderer.render_with_coords(player, game.stars)
        self.update(map_str)


class StarsTable(Static):
    """Widget to display controlled stars."""

    def update_table(self, game: Game, player_id: str | None) -> None:
        """Show the home star first, then the remaining stars by ID."""
        if player_id is None:
            lines = ["Star  Seat  RU  Ships"]
            marks = dict(zip(game.seats, SEAT_MARKS, strict=False))
            for star in game.stars:
                owner = star.owner
                ships = star.stationed_ships.get(owner, 0) if owner else star.npc_ships
                label = f"{marks[owner]}{owner}" if owner else "-"
                lines.append(f"{star.id:<4}  {label:<4}  {star.base_ru:>2}  {ships:>5}")
            self.update("\n".join(lines))
            return
        home = game.players[player_id].home_star
        stars = [star for star in game.stars if star.owner == player_id]
        stars.sort(key=lambda star: (star.id != home, star.id))

        lines = ["Star  RU  Ships"]
        for star in stars:
            label = star.id + ("*" if star.id == home else "")
            ships = star.stationed_ships.get(player_id, 0)
            lines.append(f"{label:<4}  {star.base_ru:>2}  {ships:>5}")
        if stars:
            lines.append(f"Total RU: {sum(star.base_ru for star in stars)}")
        else:
            lines.append("(none)")
        self.update("\n".join(lines))


class FleetsTable(Static):
    """Widget to display fleets in transit."""

    def update_table(self, game: Game, player_id: str | None) -> None:
        """Show the player's fleets in arrival order."""
        fleets = [fleet for fleet in game.fleets if player_id is None or fleet.owner == player_id]
        fleets.sort(key=lambda fleet: (fleet.dist_remaining, fleet.id))

        lines = [("Seat " if player_id is None else "") + "Ships  Route  ETA"]
        for fleet in fleets:
            route = f"{fleet.origin}->{fleet.dest}"
            prefix = f"{fleet.owner:<5}" if player_id is None else ""
            lines.append(
                f"{prefix}{fleet.ships:>5}  {route:<5}  T{game.turn + fleet.dist_remaining}"
            )
        if not fleets:
            lines.append("(none)")
        self.update("\n".join(lines))


class TerminalPanel(RichLog):
    """Terminal-style panel with inline command input and responses."""

    def __init__(self, *args, **kwargs):
        """Initialize terminal panel."""
        super().__init__(*args, highlight=True, markup=True, wrap=True, **kwargs)

    def show_command(self, command: str) -> None:
        """Echo the command that was entered.

        Args:
            command: Command string entered by user
        """
        self.write(f"[bold cyan]>[/bold cyan] {escape(command)}")

    def show_response(self, message: str, is_error: bool = False) -> None:
        """Show response to a command.

        Args:
            message: Response message to display
            is_error: If True, display in red; otherwise green
        """
        if is_error:
            self.write(f"[red]{message}[/red]")
        else:
            self.write(f"[green]{message}[/green]")
        self.write("")  # Blank line after response

    def show_info(self, message: str) -> None:
        """Show informational message.

        Args:
            message: Info message to display
        """
        self.write(message)

    def add_combat_report(self, event, game, player_id: str) -> None:
        """Add a combat report to the terminal.

        Args:
            event: Combat event to display
            game: Current game state
            player_id: Player ID viewing the report
        """
        display = DisplayManager()
        narrative = display._format_combat_narrative(event, player_id, game)
        self.write(escape(narrative))
        self.write("")

    def add_hyperspace_loss(self, loss, game) -> None:
        """Add a hyperspace loss report to the terminal.

        Args:
            loss: Hyperspace loss event
            game: Current game state
        """
        display = DisplayManager()
        owner_name = display._get_display_name(loss.owner, game)
        message = f"[yellow]Fleet lost in hyperspace: {loss.ships} ships ({escape(owner_name)}) from {loss.origin} to {loss.dest}[/yellow]"
        self.write(message)
        self.write("")


class SpaceConquestTUI(App):
    """Space Conquest TUI application."""

    # Disable command palette (Ctrl+P) - we use custom keybindings
    ENABLE_COMMAND_PALETTE = False

    CSS = """
    #board {
        height: auto;
    }

    Screen.compact #board {
        layout: horizontal;
    }

    Screen.compact #map_container {
        width: auto;
    }

    Screen.compact #tables_row {
        width: 1fr;
        height: 13;
    }

    #thinking {
        height: 1;
        color: yellow;
        text-style: bold;
    }

    #result {
        align-horizontal: center;
        border: solid cyan;
    }

    #result Static {
        width: auto;
        max-width: 100%;
    }

    #map_container {
        border: solid green;
    }

    #tables_row {
        height: 15;
    }

    #stars_container {
        width: 1fr;
        border: solid blue;
        overflow-y: auto;
    }

    #fleets_container {
        width: 1fr;
        border: solid blue;
        overflow-y: auto;
    }

    StarsTable {
        width: 100%;
        height: auto;
    }

    FleetsTable {
        width: 100%;
        height: auto;
    }

    #terminal_container {
        height: 1fr;
        border: solid cyan;
    }

    TerminalPanel {
        height: 1fr;
        overflow-y: auto;
        border: none;
    }

    #input_row {
        dock: bottom;
        height: 1;
        background: $surface;
    }

    #prompt_label {
        width: auto;
        background: $surface;
        color: cyan;
        padding: 0;
    }

    #command_input {
        width: 1fr;
        height: 1;
        background: $surface;
        border: none;
        padding: 0;
    }

    Input {
        background: $surface;
        color: white;
    }

    Input:focus {
        background: $surface;
        color: white;
    }

    Input > .input--cursor {
        background: cyan;
        color: black;
        text-style: bold;
    }

    Input > .input--placeholder {
        color: $text-muted;
    }
    """

    BINDINGS = [
        Binding("ctrl+c", "quit", "Quit", show=True, priority=True),
        Binding("ctrl+h", "show_help", "Help", show=True),
    ]

    def __init__(
        self, game: Game, player_id: str, *args, session: TUISession | None = None, **kwargs
    ):
        """Initialize the TUI app.

        Args:
            game: Current game state
            player_id: Player ID ("p1" or "p2")
        """
        super().__init__(*args, **kwargs)
        self.session = session
        self.humans = {player_id}
        self.spectating = False
        self.accepting_orders = False
        self.identity_prompt = False
        self.finished = False
        self.opponent = ""
        self.thinking_since = 0.0
        self.elimination_banner = Static(markup=False)
        self.elimination_banner.display = False
        self.spectator_notices: list[str] = []
        self.thinking = Static(id="thinking", markup=False)
        self.thinking.display = False
        self.result = VerticalScroll(Static(markup=False), id="result")
        self.result.border_subtitle = (
            "Press any key to exit or use ↑/↓, PgUp/PgDn, Home/End to scroll"
        )
        self.result.display = False
        self.game = game
        self.player_id = player_id
        self.map_panel = MapPanel(id="map_container")
        _, rows = board_dimensions(self.game.stars)
        self.map_panel.styles.height = rows + 3  # Column labels and two borders
        self.stars_table = None
        self.fleets_table = None
        self.terminal_panel = TerminalPanel()
        self.display_manager = DisplayManager()
        self.parser = CommandParser()
        self.orders: list[Order] = []
        self.messages: list[OutgoingMessage] = []
        self.commitment_tracker: dict[str, int] = {}

    def compose(self) -> ComposeResult:
        """Create child widgets."""
        yield Header()

        with Container(id="board"):
            yield self.map_panel

            # Two side-by-side containers
            with Horizontal(id="tables_row"):
                # Left: Controlled Stars
                stars_container = Container(id="stars_container")
                stars_container.border_title = "Controlled Stars"
                with stars_container:
                    self.stars_table = StarsTable()
                    yield self.stars_table

                # Right: Fleets in Hyperspace
                fleets_container = Container(id="fleets_container")
                fleets_container.border_title = "Fleets in Hyperspace"
                with fleets_container:
                    self.fleets_table = FleetsTable()
                    yield self.fleets_table

        # Terminal with integrated input
        terminal_container = Container(id="terminal_container")
        terminal_container.border_title = "Terminal"
        with terminal_container:
            yield self.elimination_banner
            yield self.thinking
            yield self.terminal_panel
            with Horizontal(id="input_row"):
                yield Static(f"{self.player_id}> ", id="prompt_label")
                yield Input(placeholder="", id="command_input")

        yield self.result
        yield Footer()

    def on_resize(self, event: events.Resize) -> None:
        self.screen.set_class(event.size.height < 40, "compact")

    def on_mount(self) -> None:
        self.set_focus_to_input()
        if self.session:
            self.set_interval(0.125, self._tick_spinner)
            self.session.worker.start()
        else:
            self.begin_turn(self.game, self.player_id)

    def begin_identity_prompt(self, seat: str, prompt: str, suggestions: bool) -> None:
        """Ask one identity question for ``seat``; an empty Enter is an answer."""
        terminal = self.terminal_panel
        self.player_id = seat
        self.thinking.display = False
        self.query_one("#input_row").display = True
        self.query_one("#prompt_label", Static).update(f"{seat}> ")
        if suggestions:
            terminal.show_info(escape(f"Seat {seat.upper()}: choose your title and name."))
            terminal.show_info("Title suggestions:")
            for title in TITLE_SUGGESTIONS:
                terminal.show_info(escape(f"  {title}"))
        terminal.show_info(escape(prompt))
        self.identity_prompt = True
        self.set_focus_to_input()

    def begin_turn(self, game: Game, player_id: str) -> None:
        """Open the command line for this seat, clearing the other seat's history."""
        self.thinking.display = False
        self.opponent = ""
        if player_id != self.player_id:
            self.terminal_panel.clear()
            self.query_one(Input).clear()
        self.player_id = player_id
        self.query_one("#input_row").display = True
        self.query_one("#prompt_label", Static).update(f"{player_id}> ")
        self.update_game_state(game)
        self.accepting_orders = True
        terminal = self.terminal_panel
        seat_name = self.display_manager._get_display_name(player_id, game)
        terminal.show_info(f"[bold cyan]Turn {game.turn} - {escape(seat_name)}[/bold cyan]")
        self._show_matchup(terminal, game)
        terminal.write("")
        self.show_eliminations()
        self.messages.clear()
        obs = build_observation(game, player_id)
        names = self.display_manager.seat_names(game)
        for message in obs.messages_received:
            kind = "to all" if message.broadcast else "to you"
            terminal.show_info(
                escape(f'Message from {names[message.sender]} {kind}: "{message.text}"')
            )
        for event in obs.combats_last_turn:
            terminal.add_combat_report(SimpleNamespace(**event), game, player_id)
        for loss in obs.hyperspace_losses_last_turn:
            terminal.add_hyperspace_loss(SimpleNamespace(**loss), game)
        for rebellion in obs.rebellions_last_turn:
            terminal.show_info(
                escape(f"Rebellion at {rebellion['star_name']}: {rebellion['outcome']}")
            )
        terminal.show_info("Type 'help' for commands or start issuing orders")
        terminal.write("")
        self.set_focus_to_input()

    def _show_matchup(self, terminal: TerminalPanel, game: Game) -> None:
        """Write "A vs B vs C", breaking lines only between labels, never inside one."""
        width = max(terminal.size.width, 78) - 2
        labels = [self.display_manager._get_display_name(seat, game) for seat in game.seats]
        lines: list[str] = []
        current = ""
        for label in reversed(labels):
            if current and len(label) + 4 + len(current) > width:
                lines.append(current)
                current = label
            else:
                current = f"{label} vs {current}" if current else label
        lines.append(current)
        lines.reverse()
        for i, line in enumerate(lines):
            terminal.show_info(escape(line + (" vs" if i < len(lines) - 1 else "")))

    def show_eliminations(self) -> None:
        notices = self.display_manager.elimination_notices(self.game, self.humans)
        if self.spectating:
            # Fast AI turns can scroll the terminal away before anyone reads it.
            self.spectator_notices.extend(notices)
            notices = self.spectator_notices
        self.elimination_banner.update("\n".join(notices))
        self.elimination_banner.display = bool(notices)

    def show_spectator_turn(self, game: Game, report: str) -> None:
        """Show one complete resolution before the surviving AIs choose orders."""
        if not self.spectating:
            self.spectating = True
            self.accepting_orders = False
            self.query_one("#input_row").display = False
            self.query_one("#stars_container").border_title = "All Stars"
            self.terminal_panel.clear()
        self.update_game_state(game)
        self.show_eliminations()
        self.terminal_panel.show_info(escape(report))

    def show_thinking(self, game: Game, name: str) -> None:
        """Keep the human's view available even when the AI moves first."""
        if not self.spectating:
            if not game.is_alive(self.player_id):
                self.query_one("#input_row").display = False
            self.update_game_state(game)
        self.opponent = name
        self.thinking_since = monotonic()
        self._tick_spinner()
        self.thinking.display = True

    def _tick_spinner(self) -> None:
        if self.opponent:
            elapsed = monotonic() - self.thinking_since
            frames = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
            frame = frames[int(elapsed * 8) % len(frames)]
            self.thinking.update(f"{frame} {self.opponent} is thinking... {int(elapsed)}s")

    def show_result(self, game: Game, turns: int, report: str) -> None:
        """Show the deciding turn, statistics and revealed map in one scrollable report."""
        self.finished = True
        self.opponent = ""
        self.thinking.display = False
        self.query_one("#board").display = False
        self.query_one("#terminal_container").display = False
        self.query_one(Footer).display = False
        if game.winner == "draw":
            outcome = "Draw! The last home stars fell together."
        elif game.winner:
            winner = self.display_manager._get_display_name(game.winner, game)
            outcome = f"{winner} wins by capturing the enemy home stars!"
        else:
            outcome = f"Turn cap ({turns}) reached without a winner."
        heading = (
            f"CONQUEST COMPLETE\n{outcome}\nGame Duration: {turns} turns     Seed: {game.seed}"
        )
        notices = self.display_manager.elimination_notices(game, self.humans)
        heading = "\n".join([heading, *self.spectator_notices, *notices])
        stats = self.display_manager.format_statistics(game)
        final_map = self.display_manager.format_final_map(game)
        # Lead with the deciding battles on conquest and the standings at the turn cap.
        sections = (report, stats) if game.winner else (stats, report)
        self.result.query_one(Static).update("\n\n".join((heading, *sections, final_map)))
        self.result.display = True
        self.result.focus()

    async def on_event(self, event: events.Event) -> None:
        if self.finished and isinstance(event, events.Key):
            if event.key not in {"up", "down", "pageup", "pagedown", "home", "end"}:
                self.exit()
                return
        await super().on_event(event)

    def set_focus_to_input(self) -> None:
        """Set focus to the command input field."""
        try:
            input_widget = self.query_one("#command_input", Input)
            input_widget.focus()
        except Exception:
            pass  # Input might not be ready yet

    def refresh_display(self) -> None:
        """Refresh all display panels."""
        viewer = None if self.spectating else self.player_id
        if viewer is None:
            self.map_panel.update(self.display_manager.revealed_grid(self.game))
        else:
            self.map_panel.update_map(self.game, viewer)
        if self.stars_table:
            self.stars_table.update_table(self.game, viewer)
        if self.fleets_table:
            self.fleets_table.update_table(self.game, viewer)

    def update_game_state(self, new_game: Game) -> None:
        """Update the displayed game state.

        Args:
            new_game: New game state to display
        """
        self.game = new_game

        self.refresh_display()

    def show_combat_results(self, events) -> None:
        """Display combat reports in the terminal panel.

        Args:
            events: List of combat events to display
        """
        if not self.terminal_panel:
            return

        for event in events:
            self.terminal_panel.add_combat_report(event, self.game, self.player_id)

    def show_hyperspace_losses(self, losses) -> None:
        """Display hyperspace losses in the terminal panel.

        Args:
            losses: List of hyperspace loss events to display
        """
        if not self.terminal_panel:
            return

        for loss in losses:
            self.terminal_panel.add_hyperspace_loss(loss, self.game)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        """Handle input submission.

        Args:
            event: Input submission event
        """
        if self.identity_prompt and self.session:
            self.identity_prompt = False
            event.input.value = ""
            self.terminal_panel.show_command(event.value)
            self.session.answers.put(event.value)
            return

        command = event.value.strip()
        event.input.value = ""  # Clear input

        if not command:
            self.set_focus_to_input()  # Keep focus even on empty submit
            return

        terminal = self.terminal_panel
        if not terminal:
            return

        # Echo command
        terminal.show_command(command)

        cmd_lower = command.lower()

        if cmd_lower in ("list", "ls"):
            if not self.orders:
                terminal.show_info("No orders queued")
                terminal.write("")
            else:
                terminal.show_info("[bold]Queued orders:[/bold]")
                for i, order in enumerate(self.orders, 1):
                    terminal.show_info(
                        f"  {i}. Move {order.ships} ships: {order.from_star} -> {order.to_star}"
                    )
                terminal.write("")
            self.set_focus_to_input()
            return

        if cmd_lower in ("help", "h", "?"):
            self._show_help_inline(terminal)
            self.set_focus_to_input()
            return

        verb, *args = cmd_lower.split()
        if verb in ("inspect", "i"):
            if len(args) != 1:
                terminal.show_response("Usage: inspect <star>", is_error=True)
            else:
                self._inspect_star(terminal, args[0].upper())
            self.set_focus_to_input()
            return

        if cmd_lower in ("events", "ev"):
            self._show_events(terminal)
            self.set_focus_to_input()
            return

        if cmd_lower in ("status", "st"):
            self._show_status_inline(terminal)
            self.set_focus_to_input()
            return

        if cmd_lower in ("quit", "exit", "q"):
            self.exit()
            return

        if not self.accepting_orders:
            terminal.show_response("Your opponent is still playing.", is_error=True)
            return

        # Handle special commands
        if cmd_lower in ("done", "end"):
            count = len(self.orders)
            if count == 0:
                terminal.show_response("Submitting 0 orders (passing turn)...")
            else:
                terminal.show_response(f"Submitted {count} order{'s' if count != 1 else ''}")
            terminal.write("")
            self.accepting_orders = False
            self.query_one("#prompt_label", Static).update("")
            orders = self.get_orders()
            messages, self.messages = self.messages, []
            if self.session:
                self.session.outgoing[self.player_id] = messages
                self.session.replies.put(orders)
            else:
                self.exit(orders)
            return

        if cmd_lower in ("clear", "reset"):
            count = len(self.orders)
            self.orders.clear()
            self.commitment_tracker.clear()
            if count == 0:
                terminal.show_info("No orders to clear")
            else:
                terminal.show_response(f"Cleared {count} order{'s' if count != 1 else ''}")
            self.set_focus_to_input()
            return

        # Try to parse as order
        try:
            message = self.parser.parse_message(command)
            if message is not None:
                if message.to != BROADCAST and message.to not in self.game.seats:
                    terminal.show_response(f"No seat {message.to} in this game", is_error=True)
                else:
                    self.messages.append(message)
                    terminal.show_response(f"Message queued for {message.to}: {message.text}")
                self.set_focus_to_input()
                return
            order = self.parser.parse(command)

            if order is None:
                unknown_cmd = cmd_lower.split()[0] if cmd_lower.split() else cmd_lower
                terminal.show_response(f"Unknown command: '{unknown_cmd}'", is_error=True)
                terminal.show_info(
                    "Available commands: move, msg, done, list, clear, help, status, inspect, events, quit"
                )
                terminal.write("")
                self.set_focus_to_input()
                return

            # Validate order
            error = self._validate_order(order)
            if error:
                terminal.show_response(f"Error: {error}", is_error=True)
                self.set_focus_to_input()
                return

            # Queue the order
            self.orders.append(order)

            # Update commitment tracker
            if order.from_star not in self.commitment_tracker:
                self.commitment_tracker[order.from_star] = 0
            self.commitment_tracker[order.from_star] += order.ships

            # Show success feedback
            order_count = len(self.orders)
            terminal.show_response(
                f"Order {order_count} queued: {order.ships} ships from {order.from_star} to {order.to_star}"
            )
            self.set_focus_to_input()

        except OrderParseError as e:
            message = e.message
            terminal.show_response(f"Error: {message}", is_error=True)
            if e.error_type == ErrorType.UNKNOWN_COMMAND:
                terminal.show_info(
                    "Available commands: move, msg, done, list, clear, help, status, inspect, events, quit"
                )
                terminal.show_info("Example: move 5 ships from A to B")
                terminal.write("")
            self.set_focus_to_input()

        except Exception as e:
            terminal.show_response(f"Error: {str(e)}", is_error=True)
            self.set_focus_to_input()

    def _validate_order(self, order: Order) -> str:
        """Validate an order before queuing.

        Args:
            order: Order to validate

        Returns:
            Error message if invalid, empty string if valid
        """
        game = self.game
        player = game.players[self.player_id]

        # Check ships > 0
        if order.ships <= 0:
            return f"Invalid ship count: must be positive (got {order.ships})"

        # Check stars exist
        from_star = None
        to_star = None
        for star in game.stars:
            if star.id == order.from_star:
                from_star = star
            if star.id == order.to_star:
                to_star = star

        if from_star is None and to_star is None:
            return f"Stars '{order.from_star}' and '{order.to_star}' do not exist"
        if from_star is None:
            return f"Origin star '{order.from_star}' does not exist"
        if to_star is None:
            return f"Destination star '{order.to_star}' does not exist"

        # Check not same star
        if order.from_star == order.to_star:
            return f"Cannot send fleet from {order.from_star} to itself"

        # Check ownership
        if from_star.owner != player.id:
            return f"You do not control star '{order.from_star}'"

        # Check sufficient ships
        available = from_star.stationed_ships.get(player.id, 0)
        already_committed = self.commitment_tracker.get(order.from_star, 0)
        remaining = available - already_committed

        if order.ships > remaining:
            return (
                f"Insufficient ships at {order.from_star}\n"
                f"Requested: {order.ships}, Available: {available}, "
                f"Already committed: {already_committed}, Remaining: {remaining}"
            )

        return ""

    def _inspect_star(self, terminal: TerminalPanel, star_id: str) -> None:
        """Show known star details and routes from nearby controlled stars."""
        obs = build_observation(self.game, self.player_id)
        star = next((s for s in obs.stars if s.id == star_id), None)
        if star is None:
            terminal.show_response(f"Star {escape(star_id)} not found.", is_error=True)
            return

        terminal.show_info(f"{star.id} - {star.name} ({star.x}, {star.y})")
        if star.visited:
            owners = {"me": "You", "opponent": "Opponent", "npc": "NPC", None: "Unowned"}
            ships = star.ships if star.owner == "me" else "Unknown"
            terminal.show_info(f"Owner: {owners[star.owner]}  RU: {star.base_ru}  Ships: {ships}")
            if star.is_home:
                terminal.show_info("Home Star")
        else:
            terminal.show_info("Status: Unvisited (RU/Owner/Ships unknown)")

        routes = sorted(
            (chebyshev_distance(origin.x, origin.y, star.x, star.y), origin.id)
            for origin in obs.stars
            if origin.owner == "me" and origin.id != star.id
        )
        for distance, origin_id in routes[:3]:
            risk = calculate_hyperspace_cumulative_risk(distance)
            terminal.show_info(f"From {origin_id}: dist {distance} ({risk:.0%} risk)")
        terminal.write("")

    def _show_events(self, terminal: TerminalPanel) -> None:
        """Replay last turn's events visible to this player."""
        obs = build_observation(self.game, self.player_id)
        lines = []
        for combat in obs.combats_last_turn:
            outcome = f"{combat['winner']} won" if combat["winner"] else "tie"
            lines.append(
                f"Combat at {combat['star_name']}: {outcome}, "
                f"attacker lost {combat['attacker_losses']}, defender lost {combat['defender_losses']}"
            )
        for loss in obs.hyperspace_losses_last_turn:
            lines.append(
                f"Hyperspace loss: {loss['ships']} ships from {loss['origin']} to {loss['dest']}"
            )
        for rebellion in obs.rebellions_last_turn:
            lines.append(f"Rebellion at {rebellion['star_name']}: {rebellion['outcome']}")
        for error in obs.order_errors:
            lines.append(f"Order error: {error}")
        for line in lines or ["No events last turn."]:
            terminal.show_info(escape(line))
        terminal.write("")

    def _show_help_inline(self, terminal: TerminalPanel) -> None:
        """Show help in terminal.

        Args:
            terminal: Terminal panel to write to
        """
        terminal.show_info("[bold cyan]=== Space Conquest - Command Help ===[/bold cyan]")
        terminal.write("")
        terminal.show_info("[bold]Core commands:[/bold]")
        terminal.show_info("  [cyan]move <ships> from <star> to <star>[/cyan]  - Queue an order")
        terminal.show_info(
            "  [cyan]done[/cyan]                                 - Submit all queued orders and end turn"
        )
        terminal.show_info(
            "  [cyan]list[/cyan]                                 - Show all queued orders"
        )
        terminal.show_info(
            "  [cyan]clear[/cyan]                                - Remove all queued orders"
        )
        terminal.show_info(
            "  [cyan]msg <seat|all> <text>[/cyan]                - Send a message (read next turn)"
        )
        terminal.show_info(
            "  [cyan]help[/cyan]                                 - Show this help message"
        )
        terminal.write("")
        terminal.show_info("[bold]Other commands:[/bold]")
        terminal.show_info(
            "  [cyan]status[/cyan]                               - Show current game status"
        )
        terminal.show_info(
            "  [cyan]inspect <star> (i)[/cyan]                   - Show star intel and route risks"
        )
        terminal.show_info(
            "  [cyan]events (ev)[/cyan]                          - Replay last turn's events"
        )
        terminal.show_info("  [cyan]quit[/cyan]                                 - Exit the game")
        terminal.write("")
        terminal.show_info("[bold]Examples:[/bold]")
        terminal.show_info("  move 5 ships from A to B")
        terminal.show_info("  move 10 from C to D")
        terminal.show_info("  done")
        terminal.write("")
        terminal.show_info("[bold]Map Legend:[/bold]")
        terminal.show_info("  [dim]?X[/dim]  - Star X with unknown RU")
        terminal.show_info("  [dim]1A[/dim]  - Star A with 1 RU (NPC or unowned)")
        terminal.show_info("  [green]@A[/green]  - Star A controlled by you")
        terminal.show_info("  [red]!A[/red]  - Star A controlled by opponent")
        terminal.show_info("  [dim]..[/dim]  - Empty space")
        terminal.write("")

    def _show_status_inline(self, terminal: TerminalPanel) -> None:
        """Show status in terminal.

        Args:
            terminal: Terminal panel to write to
        """
        player = self.game.players[self.player_id]

        seat_name = self.display_manager._get_display_name(player.id, self.game)
        terminal.show_info(f"[bold]{escape(seat_name)} status (turn {self.game.turn})[/bold]")
        terminal.write("")

        # Calculate totals
        total_ru = sum(s.base_ru for s in self.game.stars if s.owner == self.player_id)
        total_ships = sum(
            s.stationed_ships.get(self.player_id, 0)
            for s in self.game.stars
            if s.owner == self.player_id
        )
        controlled = len([s for s in self.game.stars if s.owner == self.player_id])

        terminal.show_info(f"Resources: [cyan]{total_ru} RU[/cyan]")
        terminal.show_info(f"Ships: [cyan]{total_ships}[/cyan]")
        terminal.show_info(f"Controlled Stars: [cyan]{controlled}[/cyan]")
        terminal.show_info(f"Queued Orders: [cyan]{len(self.orders)}[/cyan]")
        terminal.write("")

    def action_show_help(self) -> None:
        """Show help information."""
        if self.terminal_panel:
            self._show_help_inline(self.terminal_panel)

    def get_orders(self) -> list[Order]:
        """Get queued orders and clear the queue.

        Returns:
            List of queued orders
        """
        orders = self.orders.copy()
        self.orders.clear()
        self.commitment_tracker.clear()
        return orders


def run_tui_demo():
    """Run a demo of the TUI with a test game state."""
    from ..models.fleet import Fleet
    from ..models.player import Player
    from ..models.star import Star

    # Create a simple test game state
    stars = [
        Star(
            id="A",
            name="Alpha",
            x=0,
            y=0,
            base_ru=3,
            owner="p1",
            stationed_ships={"p1": 10},
            npc_ships=0,
        ),
        Star(
            id="B",
            name="Beta",
            x=3,
            y=2,
            base_ru=2,
            owner="p1",
            stationed_ships={"p1": 5},
            npc_ships=0,
        ),
        Star(
            id="C", name="Gamma", x=6, y=5, base_ru=4, owner=None, stationed_ships={}, npc_ships=8
        ),
        Star(
            id="D",
            name="Delta",
            x=9,
            y=7,
            base_ru=1,
            owner="p2",
            stationed_ships={"p2": 3},
            npc_ships=0,
        ),
        Star(
            id="E",
            name="Epsilon",
            x=11,
            y=9,
            base_ru=2,
            owner="p2",
            stationed_ships={"p2": 6},
            npc_ships=0,
        ),
    ]

    # Create players with some visited stars
    p1 = Player(id="p1", home_star="A")
    p1.visited_stars = {"A", "B", "C"}

    p2 = Player(id="p2", home_star="E")
    p2.visited_stars = {"D", "E", "C"}

    # Create a fleet in transit
    fleets = [
        Fleet(
            id="f1", owner="p1", origin="A", dest="C", ships=3, dist_remaining=2, rationale="expand"
        ),
    ]

    # Create game
    game = Game(
        seed=12345,
        turn=5,
        stars=stars,
        players={"p1": p1, "p2": p2},
        fleets=fleets,
    )

    # Run the TUI (with mouse disabled - we only need keyboard input)
    app = SpaceConquestTUI(game, "p1")
    app.run(mouse=False)


if __name__ == "__main__":
    run_tui_demo()
