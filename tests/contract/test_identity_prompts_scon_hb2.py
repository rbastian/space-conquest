"""Contract tests for the scon-hb2 prompts piece: the text-mode and TUI identity
prompts (raw answers), message lines that show each label once, and labels with
brackets shown literally in the TUI (labels like "Emperor Vale [Sonnet] (P2)" must
not be read as Rich markup).

See specs/identity_contract.md section 5. Defaults and cleaning belong to
naming.human_identity (core piece), not to the prompts.
"""

from __future__ import annotations

import asyncio
import builtins
import time

import pytest
from textual.widgets import Input

from src.engine.diplomacy import OutgoingMessage, submit_messages
from src.engine.map_generator import generate_map
from src.interface import display as display_module
from src.interface.human_player import HumanPlayer
from src.interface.tui_app import SpaceConquestTUI
from src.interface.tui_player import TUISession
from src.utils.naming import TITLE_SUGGESTIONS

SPECS = {"p1": "human", "p2": "claude:v1", "p3": "bot:greedy"}
LABELS = {
    "p1": "Fleet Commander Rex [the bold] (P1)",  # a human may type brackets
    "p2": "Emperor Vale [Sonnet] (P2)",
    "p3": "Greedy Bot (P3)",
}


def game_with_message():
    game = generate_map(5, num_players=3)
    game.controller_specs = dict(SPECS)
    game.turn = 1
    submit_messages(game, "p2", [OutgoingMessage("p1", "beware of p3")])
    game.turn = 2
    return game


@pytest.fixture
def labels(monkeypatch):
    """Labels with brackets, as stored identities will produce them."""
    monkeypatch.setattr(
        display_module, "player_display_names", lambda *args, **kwargs: dict(LABELS)
    )


# --- text mode ----------------------------------------------------------------------------


def answering(monkeypatch, *answers):
    prompts: list[str] = []
    queue = list(answers)

    def fake_input(prompt=""):
        prompts.append(prompt)
        item = queue.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    monkeypatch.setattr(builtins, "input", fake_input)
    return prompts


def test_text_mode_asks_title_then_name(monkeypatch, capsys):
    prompts = answering(monkeypatch, "Fleet Commander", "Rex")
    assert HumanPlayer("p1").ask_identity() == ("Fleet Commander", "Rex")
    assert prompts == ["Title [Commander]: ", "Name: "]
    out = capsys.readouterr().out
    for title in TITLE_SUGGESTIONS:
        assert title in out


def test_text_mode_returns_raw_answers(monkeypatch):
    answering(monkeypatch, "  Emperor\t", " Vale ")
    assert HumanPlayer("p2").ask_identity() == ("  Emperor\t", " Vale ")


def test_text_mode_enter_twice_is_two_empty_answers(monkeypatch):
    answering(monkeypatch, "", "")
    assert HumanPlayer("p1").ask_identity() == ("", "")


def test_text_mode_eof_counts_as_empty(monkeypatch):
    answering(monkeypatch, EOFError(), EOFError())
    assert HumanPlayer("p1").ask_identity() == ("", "")


def test_text_mode_message_line_shows_the_label_once(monkeypatch, capsys, labels):
    HumanPlayer("p1").show_received_messages(game_with_message())
    out = capsys.readouterr().out
    assert 'Emperor Vale [Sonnet] (P2) to you: "beware of p3"' in out
    assert "(p2)" not in out


# --- TUI ----------------------------------------------------------------------------------


def terminal_text(app) -> str:
    return "\n".join(line.text for line in app.terminal_panel.lines)


def run_identity_session(script, seats=("p1",)):
    """Run a TUISession whose game thread asks ``seats`` in turn; ``script(pilot, app)``
    plays the human. Returns (answers, terminal text)."""
    game = generate_map(5, num_players=3)
    game.controller_specs = dict(SPECS)
    answers: dict[str, tuple[str, str]] = {}

    def play():
        for seat in seats:
            answers[seat] = session.ask_identity(seat)

    session = TUISession(game, "p1", play)

    async def go():
        async with session.app.run_test(size=(160, 50)) as pilot:
            await pilot.pause()
            await script(pilot, session.app)
            deadline = time.monotonic() + 10
            while len(answers) < len(seats) and session.error is None:
                assert time.monotonic() < deadline, terminal_text(session.app)
                await pilot.pause(0.05)
            return terminal_text(session.app)

    text = asyncio.run(go())
    session.worker.join(5)
    if session.error is not None:
        raise session.error
    return answers, text


async def wait_for(pilot, app, text, count=1):
    deadline = time.monotonic() + 10
    while terminal_text(app).count(text) < count:
        assert time.monotonic() < deadline, f"no {text!r} in\n{terminal_text(app)}"
        await pilot.pause(0.05)


async def answer(pilot, app, value):
    app.query_one("#command_input", Input).value = value
    await pilot.press("enter")
    await pilot.pause()


def test_tui_asks_title_then_name():
    async def script(pilot, app):
        await wait_for(pilot, app, "Title [Commander]:")
        await answer(pilot, app, "Fleet Commander")
        await wait_for(pilot, app, "Name:")
        await answer(pilot, app, "Rex")

    answers, text = run_identity_session(script)
    assert answers == {"p1": ("Fleet Commander", "Rex")}
    for title in TITLE_SUGGESTIONS:
        assert title in text


def test_tui_enter_twice_and_one_seat_at_a_time():
    async def script(pilot, app):
        await wait_for(pilot, app, "Title [Commander]:")
        await answer(pilot, app, "")
        await wait_for(pilot, app, "Name:")
        await answer(pilot, app, "")
        await wait_for(pilot, app, "Title [Commander]:", count=2)
        await answer(pilot, app, "Emperor")
        await wait_for(pilot, app, "Name:", count=2)
        await answer(pilot, app, "Vale")

    answers, _ = run_identity_session(script, seats=("p1", "p2"))
    assert answers == {"p1": ("", ""), "p2": ("Emperor", "Vale")}


def test_tui_turn_header_and_message_line_show_labels_literally(labels):
    async def go():
        app = SpaceConquestTUI(game_with_message(), "p1")
        async with app.run_test(size=(160, 50)) as pilot:
            await pilot.pause()
            app.query_one("#command_input", Input).value = "status"
            await pilot.press("enter")
            await pilot.pause()
            return terminal_text(app)

    text = asyncio.run(go())
    assert "Turn 2 - Fleet Commander Rex [the bold] (P1)" in text
    assert "Emperor Vale [Sonnet] (P2) vs Greedy Bot (P3)" in text
    assert 'Message from Emperor Vale [Sonnet] (P2) to you: "beware of p3"' in text
    assert "(p2)" not in text
    assert "Fleet Commander Rex [the bold] (P1) status" in text


def test_text_identity_prompt_names_the_seat_scon_387(monkeypatch, capsys):
    monkeypatch.setattr(builtins, "input", lambda prompt="": "")
    HumanPlayer("p2").ask_identity()
    assert "Seat P2: choose your title and name." in capsys.readouterr().out
