"""scon-dfw.4: orchestrator, text mode, TUI hot-seat and server with 3-4 seats."""

from __future__ import annotations

import asyncio
import builtins
import time

import pytest
from fastapi.testclient import TestClient
from textual.widgets import Input

import game as game_cli
from src.engine.diplomacy import OutgoingMessage
from src.engine.map_generator import generate_map
from src.interface.tui_app import SpaceConquestTUI
from src.server.main import app, sessions


class Quiet:
    """Bot that passes every turn and counts its calls."""

    def __init__(self):
        self.calls = 0

    def get_orders(self, obs):
        self.calls += 1
        return []


class Talker:
    """Controller that says one thing on its first turn."""

    def __init__(self, to, text):
        self.pending = [OutgoingMessage(to, text)]

    def get_orders(self, obs):
        return []

    def pop_outgoing_messages(self):
        out, self.pending = self.pending, []
        return out


def seats_for(game, controllers):
    return [
        game_cli.ControllerAdapter(pid, c) for pid, c in zip(game.seats, controllers, strict=True)
    ]


def test_orchestrator_never_calls_an_eliminated_seat_and_submits_messages_first():
    game = generate_map(3, num_players=3)
    game.turn = 4
    game.eliminated["p3"] = 3
    quiet3 = Quiet()
    bots = [Talker("p2", "hold the line"), Quiet(), quiet3]
    p1, p2, p3 = seats_for(game, bots)
    orch = game_cli.GameOrchestrator(
        game, p1, p2, p3_controller=p3, controller_specs=dict.fromkeys(game.seats, "bot:greedy")
    )
    orders = orch._collect_player_orders({})
    assert set(orders) == {"p1", "p2"}
    assert quiet3.calls == 0
    assert [(m.sender, m.text, m.turn_sent) for m in game.message_log] == [
        ("p1", "hold the line", 4)
    ]


def test_orchestrator_text_mode_scripted_humans_three_seats(monkeypatch, capsys):
    """Two scripted humans and a bot play a 3-seat game to the end; a message arrives."""
    sent = {"done": False}

    def fake_input(prompt=""):
        if "[p1]" in prompt and not sent["done"] and "Turn 1]" in prompt:
            sent["done"] = True
            return "msg p2 join me against p3"
        return "done"

    monkeypatch.setattr(builtins, "input", fake_input)
    game = generate_map(7, num_players=3)
    specs = {"p1": "human", "p2": "human", "p3": "bot:passive"}
    seats = [game_cli._build_seat(pid, spec, 7, False) for pid, spec in specs.items()]
    orch = game_cli.GameOrchestrator(
        game, seats[0], seats[1], p3_controller=seats[2], controller_specs=specs
    )
    monkeypatch.setattr(game_cli, "MAX_TURNS", 3)
    final = orch.run()
    out = capsys.readouterr().out
    assert any(
        m.text == "join me against p3" and m.recipients == ("p2",) for m in final.message_log
    )
    assert "join me against p3" in out  # shown to p2 on turn 2
    assert "RESULTS" in out and "(P3)" in out


def test_game_py_four_seat_cap_reports_every_seat(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(game_cli, "MAX_TURNS", 2)
    monkeypatch.setattr(
        "sys.argv",
        ["game.py", "--p1=bot:passive", "--p2=bot:passive", "--p3=bot:passive", "--p4=bot:passive"],
    )
    game_cli.main()
    out = capsys.readouterr().out
    for i in range(1, 5):
        assert f"(P{i}): ongoing" in out or f"(P{i}): draw" in out


# --- TUI hot-seat ---------------------------------------------------------


def run_tui(monkeypatch, runner, script):
    errors = []
    original_run = SpaceConquestTUI.run

    def run(self, *args, **kwargs):
        async def auto_pilot(pilot):
            try:
                await pilot.pause()
                await asyncio.wait_for(script(self, pilot), 60)
            except BaseException as error:
                errors.append(error)
            finally:
                if not self._exit:
                    self.exit()

        kwargs.update(headless=True, size=(160, 50), auto_pilot=auto_pilot)
        return original_run(self, *args, **kwargs)

    monkeypatch.setattr(SpaceConquestTUI, "run", run)
    try:
        runner.run()
    except SystemExit:
        pass
    if errors:
        raise errors[0]


def test_tui_hot_seat_message_reaches_recipient_next_turn(monkeypatch):
    game = generate_map(5, num_players=3)
    specs = {"p1": "human", "p2": "human", "p3": "stub"}
    seats = [
        game_cli._build_seat("p1", "human", 5, True),
        game_cli._build_seat("p2", "human", 5, True),
        game_cli.ControllerAdapter("p3", Quiet()),
    ]
    runner = game_cli.GameOrchestrator(
        game,
        seats[0],
        seats[1],
        use_tui=True,
        p3_controller=seats[2],
        controller_specs=specs,
        # as after Enter at both name prompts (scon-hb2)
        name_presets={"p1": "Commander", "p2": "Commander"},
    )

    async def wait_for(app, pilot, seat, turn):
        deadline = time.monotonic() + 20
        while True:
            text = "\n".join(line.text for line in app.terminal_panel.lines)
            if f"Turn {turn} - " in text and f"({seat.upper()})" in text and app.accepting_orders:
                return text
            assert time.monotonic() < deadline, text
            await pilot.pause(0.05)

    async def say(app, pilot, command):
        app.query_one("#command_input", Input).value = command
        await pilot.press("enter")
        await pilot.pause()

    async def script(app, pilot):
        await wait_for(app, pilot, "p1", 1)
        await say(app, pilot, "msg p2 secret handshake")
        await say(app, pilot, "done")
        text = await wait_for(app, pilot, "p2", 1)
        assert "secret handshake" not in text
        assert "(P3)" in app.display_manager.format_matchup(app.game)
        await say(app, pilot, "done")
        text = await wait_for(app, pilot, "p1", 2)
        assert "secret handshake" not in text
        await say(app, pilot, "done")
        text = await wait_for(app, pilot, "p2", 2)
        assert "secret handshake" in text
        await say(app, pilot, "quit")

    run_tui(monkeypatch, runner, script)
    assert [m.text for m in game.message_log] == ["secret handshake"]


# --- server ---------------------------------------------------------------


@pytest.mark.parametrize("n", [3, 4])
def test_server_serves_multi_seat_game_state(n):
    session = asyncio.run(sessions.create_session(seed=11, num_players=n))
    session.game.controller_specs = dict.fromkeys(session.game.seats, "human")
    try:
        client = TestClient(app)
        for seat_id, seat in session.seats.items():
            resp = client.get(f"/api/games/{session.id}/state", params={"token": seat.token})
            assert resp.status_code == 200, resp.text
            state = resp.json()["state"]
            assert len(state["displayNames"]) == n
            assert state["seats"] == list(session.game.seats)
        # every seat submits; the turn resolves once for all
        for seat in session.seats.values():
            resp = client.post(
                f"/api/games/{session.id}/orders", json={"token": seat.token, "orders": []}
            )
            assert resp.status_code == 200, resp.text
        assert resp.json()["status"] == "turn_resolved"
        assert session.game.turn == 2
    finally:
        sessions.delete(session.id)


def test_server_turn_resolves_without_an_eliminated_seat():
    session = asyncio.run(sessions.create_session(seed=11, num_players=3))
    session.game.eliminated["p3"] = 1
    try:
        client = TestClient(app)
        for seat_id in ("p1", "p2"):
            resp = client.post(
                f"/api/games/{session.id}/orders",
                json={"token": session.seats[seat_id].token, "orders": []},
            )
            assert resp.status_code == 200, resp.text
        assert resp.json()["status"] == "turn_resolved"
    finally:
        sessions.delete(session.id)


def test_parse_message_errors_name_the_usage():
    from src.interface.command_parser import CommandParser, OrderParseError

    with pytest.raises(OrderParseError, match="Usage: msg"):
        CommandParser().parse_message("msg p9 hi")
