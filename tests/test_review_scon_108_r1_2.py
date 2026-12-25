"""Text mode should identify both controllers on the human's opening turn.

Covers scon-a1e AC1 (opponent named in text-mode turn header) and AC2
(the test from the bead, verbatim, as the first test below).

Interface assumed by these tests: DisplayManager.show_turn_summary(player, game)
prints both controller display names (e.g. "Commander (P1)" and
"Greedy Bot (P2)"); the existing "Turn N - Commander (P1)" text is kept.
"""

from game import GameOrchestrator
from src.engine.map_generator import generate_map
from src.interface.display import DisplayManager


def test_text_turn_identifies_the_opponent(capsys):
    game = GameOrchestrator(
        generate_map(42), None, None, controller_specs={"p1": "human", "p2": "bot:greedy"}
    ).game
    game.turn = 1
    DisplayManager().show_turn_summary(game.players["p1"], game)
    output = capsys.readouterr().out
    assert "Commander (P1)" in output
    assert "Greedy Bot (P2)" in output


def test_ac1_header_line_still_names_active_player(capsys):
    game = GameOrchestrator(
        generate_map(42), None, None, controller_specs={"p1": "human", "p2": "bot:greedy"}
    ).game
    game.turn = 1
    DisplayManager().show_turn_summary(game.players["p1"], game)
    output = capsys.readouterr().out
    assert "Turn 1 - Commander (P1)" in output


def test_ac1_opponent_named_in_header_block_before_star_table(capsys):
    game = GameOrchestrator(
        generate_map(42), None, None, controller_specs={"p1": "human", "p2": "bot:greedy"}
    ).game
    game.turn = 1
    DisplayManager().show_turn_summary(game.players["p1"], game)
    output = capsys.readouterr().out
    assert 0 <= output.index("Greedy Bot (P2)") < output.index("Your Controlled Stars")
