"""Coordinate the game thread and the single Textual app for a match."""

from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from queue import SimpleQueue
from threading import Thread

from ..engine.diplomacy import OutgoingMessage
from ..models.game import Game
from ..models.order import Order
from .tui_app import SpaceConquestTUI


@dataclass(frozen=True)
class TUIPlayer:
    """A human seat sharing the match's command input."""

    player_id: str


class TUISession:
    """One outstanding order request at a time, in the engine's seat order."""

    def __init__(self, game: Game, player_id: str, play: Callable[[], None]):
        self.app = SpaceConquestTUI(game, player_id, session=self)
        self.play = play
        self.outgoing: dict[str, list[OutgoingMessage]] = {}
        self.replies: SimpleQueue[list[Order] | BaseException | None] = SimpleQueue()
        self.answers: SimpleQueue[str | None] = SimpleQueue()
        self.worker = Thread(target=self._play, name="game-loop")
        self.error: BaseException | None = None

    def run(self) -> None:
        try:
            self.app.run(mouse=False)
        finally:
            # Wake the game thread even if Textual shut down unexpectedly. Finish
            # all game and log writes before the orchestrator closes resources.
            self.replies.put(None)
            self.answers.put(None)
            if self.worker.ident is not None:
                self.worker.join()
        if self.error is not None:
            raise self.error
        if not self.app.finished:
            raise SystemExit(0)

    def _play(self) -> None:
        try:
            self.play()
        except BaseException as error:
            self.error = error
            self.app.call_later(self.app.exit)

    def _wait_for_orders(self) -> list[Order]:
        reply = self.replies.get()
        if reply is None:
            raise KeyboardInterrupt
        if isinstance(reply, BaseException):
            raise reply
        return reply

    def human_orders(self, game: Game, player_id: str) -> list[Order]:
        # The engine mutates Game in place. Commands must always see one complete turn.
        self.app.call_later(self.app.begin_turn, deepcopy(game), player_id)
        return self._wait_for_orders()

    def ask_identity(self, seat: str) -> tuple[str, str]:
        """CONTRACT (scon-hb2, piece prompts): ask ``seat``'s title and name in the app.

        Called from the game thread before turn 1, like human_orders. The terminal panel
        shows the suggestions and ``Title [Commander]:``, then ``Name:``; an empty Enter
        is an answer. Returns the two raw answers. Quitting raises KeyboardInterrupt.
        """
        title = self._prompt_identity(seat, "Title [Commander]:", suggestions=True)
        name = self._prompt_identity(seat, "Name:")
        return title, name

    def _prompt_identity(self, seat: str, prompt: str, suggestions: bool = False) -> str:
        self.app.call_later(self.app.begin_identity_prompt, seat, prompt, suggestions)
        reply = self.answers.get()
        if reply is None:
            raise KeyboardInterrupt
        return reply

    def spectate(self, game: Game, report: str) -> None:
        self.app.call_later(self.app.show_spectator_turn, deepcopy(game), report)

    def pop_messages(self, player_id: str) -> list[OutgoingMessage]:
        """Messages the human at ``player_id`` queued with their last orders."""
        return self.outgoing.pop(player_id, [])

    def ai_orders(self, game: Game, name: str, choose: Callable[[], list[Order]]) -> list[Order]:
        # A blocking controller cannot be interrupted by Textual. Only its reply
        # goes back to the game thread, so a late result after quit is harmless.
        replies = self.replies

        def think() -> None:
            try:
                replies.put(choose())
            except BaseException as error:
                replies.put(error)

        self.app.call_later(self.app.show_thinking, deepcopy(game), name)
        Thread(target=think, name="controller", daemon=True).start()
        return self._wait_for_orders()
