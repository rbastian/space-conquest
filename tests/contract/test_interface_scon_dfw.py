"""Contract tests for the scon-dfw interface piece: game.py with 2-4 seats, the
text-mode message command, display of every seat.

Builds against the engine piece (generate_map(num_players=...), submit_messages,
OutgoingMessage, game_outcome). See specs/multiplayer_contract.md.
"""

from __future__ import annotations

import builtins
import subprocess
import sys
from pathlib import Path

import pytest

from src.engine.diplomacy import BROADCAST, OutgoingMessage, submit_messages
from src.engine.map_generator import generate_map
from src.env.controller import collect_outgoing_messages
from src.interface.command_parser import CommandParser, OrderParseError
from src.interface.display import DisplayManager
from src.interface.human_player import HumanPlayer
from src.utils.naming import player_display_names
from src.utils.serialization import load_game

ROOT = Path(__file__).resolve().parents[2]


def run_game(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(ROOT / "game.py"), *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=300,
    )


@pytest.mark.parametrize(
    "seats",
    [
        ("bot:greedy", "bot:passive", "bot:greedy"),
        ("bot:passive", "bot:greedy", "bot:passive", "bot:greedy"),
    ],
)
def test_game_py_runs_three_and_four_seat_bot_games(tmp_path, seats):
    save = tmp_path / "final.json"
    flags = [f"--p{i}={spec}" for i, spec in enumerate(seats, start=1)]
    done = run_game(*flags, "--seed", "5", "--save", str(save))
    assert done.returncode == 0, done.stderr[-2000:]
    game = load_game(str(save))
    assert game.num_players == len(seats)
    assert len(game.stars) == 26
    for i in range(1, len(seats) + 1):
        assert f"(P{i})" in done.stdout


def test_game_py_rejects_p4_without_p3():
    done = run_game("--p1=bot:greedy", "--p2=bot:greedy", "--p4=bot:greedy")
    assert done.returncode == 2
    assert "--p4 requires --p3" in done.stderr


def test_parse_message_command():
    parser = CommandParser()
    assert parser.parse_message("msg p2 hold the line") == OutgoingMessage("p2", "hold the line")
    assert parser.parse_message("MSG all  peace for all") == OutgoingMessage(
        BROADCAST, "peace for all"
    )
    assert parser.parse_message("move 3 from A to B") is None
    with pytest.raises(OrderParseError):
        parser.parse_message("msg")
    with pytest.raises(OrderParseError):
        parser.parse_message("msg p2")


def test_text_mode_human_queues_messages(monkeypatch):
    game = generate_map(5, num_players=3)
    game.turn = 1
    commands = iter(["msg p3 want an alliance?", "msg all hello", "done"])
    monkeypatch.setattr(builtins, "input", lambda prompt="": next(commands))
    human = HumanPlayer("p1")
    assert human.get_orders(game) == []
    assert collect_outgoing_messages(human) == [
        OutgoingMessage("p3", "want an alliance?"),
        OutgoingMessage(BROADCAST, "hello"),
    ]


def test_text_mode_shows_messages_received_this_turn(monkeypatch, capsys):
    game = generate_map(5, num_players=3)
    game.turn = 1
    submit_messages(game, "p2", [OutgoingMessage("p1", "beware of p3")])
    game.turn = 2
    monkeypatch.setattr(builtins, "input", lambda prompt="": "done")
    HumanPlayer("p1").get_orders(game)
    out = capsys.readouterr().out
    assert "beware of p3" in out


@pytest.mark.parametrize("n", [3, 4])
def test_final_statistics_and_matchup_name_every_seat(n):
    game = generate_map(5, num_players=n)
    specs = {pid: "bot:greedy" for pid in game.seats}
    game.controller_specs = specs
    names = player_display_names(specs, game.seed)
    display = DisplayManager()
    stats = display.format_statistics(game)
    matchup = display.format_matchup(game)
    for pid in game.seats:
        assert names[pid] in stats, pid
        assert names[pid] in matchup, pid
    final_map = display.format_final_map(game)
    for s in game.stars:
        assert s.id in final_map
