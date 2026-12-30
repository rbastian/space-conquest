"""Acceptance tests for scon-3r5: one TUI app for the whole game, AI thinking indicator.

Interface assumed by these tests
--------------------------------
Orchestration
- ``GameOrchestrator(game, p1, p2, use_tui=True, trajectory_path=...,
  controller_specs=...)`` keeps its signature. Human seats are still the
  objects ``game._build_seat(pid, "human", seed, True)`` returns; other seats
  are ``game.ControllerAdapter``.
- ``GameOrchestrator.run()`` creates one ``SpaceConquestTUI`` (or a subclass
  that does not override ``run``) and starts it by calling its ``run()`` method
  on the calling thread. The tests replace ``SpaceConquestTUI.run`` to add
  ``headless``, ``size`` and ``auto_pilot``.
- ``run()`` returns the final game, or raises ``SystemExit(0)`` after quit.
- ``game.MAX_TURNS`` is read when the game runs (tests shorten it).

What is on screen
- The command line is still ``Input#command_input``; the prompt still shows
  ``<pid>>`` for the active seat (the human seat while an AI is thinking).
- ``app.terminal_panel`` is still the RichLog with command echoes (``> cmd``)
  and replies. Each human turn writes ``Turn <n> - <PID>`` to it, as today, no
  earlier than the moment the app accepts that seat's orders.
- The waiting indicator reads ``<name> is thinking... <N>s`` on one visible
  line (terminal panel or status line). ``<name>`` is the controller spec (a
  model name is also accepted for Claude specs). No such text stays on screen
  once the human's turn starts.
- The refusal of ``move`` / ``done`` while waiting contains "still playing".
- The end-of-game summary is held in RichLog / Static / Label widgets and keeps
  today's headings ``CONQUEST COMPLETE``, ``FINAL STATISTICS``, ``Seed: <n>``;
  a capped game says ``Turn cap (<n>) reached``. Any key then exits.
- The design says the human turn shows combat, hyperspace *and rebellion*
  events in the terminal panel, so all three are checked.

``tests/fixtures/tui_trajectory_scon_3r5.json`` uses the canonical turn order
with production after victory checks (seed 42, scripted human p1 against bot:greedy, --tui).

The subprocess tests send real keystrokes to ``game.py``'s ``main()`` over pipes
and check the alternate-screen escape codes Textual writes (POSIX only).
Criterion 11 is the gate itself and has no test here.
"""

import asyncio
import builtins
import faulthandler
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import threading
import time
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace

import pytest
from textual.app import _PrintCapture
from textual.widgets import Input, RichLog, Static

import game as game_cli
from src.engine.map_generator import generate_map
from src.engine.turn_executor import TurnExecutor
from src.env.trajectory import TrajectoryLogger
from src.interface.tui_app import SpaceConquestTUI
from src.models.game import Game
from src.models.player import Player
from src.models.star import Star

ROOT = Path(__file__).resolve().parent.parent
GOLDEN = json.loads((ROOT / "tests/fixtures/tui_trajectory_scon_3r5.json").read_text())
INDICATOR = re.compile(r"is thinking\.\.\.\s*(\d+)\s*s")
SUMMARY = "CONQUEST COMPLETE"


@pytest.fixture(autouse=True)
def hang_guard():
    """A game that never ends must fail loudly instead of stalling the suite."""
    faulthandler.dump_traceback_later(150, exit=True)
    yield
    faulthandler.cancel_dump_traceback_later()


# ============================================
# HARNESS
# ============================================


class Stub:
    """AI controller. With ``gated=True`` each call blocks until ``move()``."""

    def __init__(self, gated=False, delay=0.0, error=None):
        self.gate = threading.Semaphore(0) if gated else None
        self.delay = delay
        self.error = error
        self.calls = 0
        self.closed = 0

    def get_orders(self, obs):
        self.calls += 1
        if self.gate:
            self.gate.acquire(timeout=15)
        time.sleep(self.delay)
        if self.error:
            raise self.error
        return []

    def move(self, turns=1):
        assert self.gate is not None
        self.gate.release(turns)

    def close(self):
        self.closed += 1


@pytest.fixture
def stubs():
    """Build stubs; unblock any still waiting when the test ends."""
    built = []

    def make(**kwargs):
        built.append(Stub(**kwargs))
        return built[-1]

    yield make
    for stub in built:
        if stub.gate:
            stub.move(1000)


class UI:
    """What a player can do with, and see in, the running app."""

    def __init__(self, app, pilot):
        self.app = app
        self.pilot = pilot

    def screen(self):
        strips = self.app.screen._compositor.render_strips()
        return "\n".join("".join(segment.text for segment in strip) for strip in strips)

    def terminal(self):
        return "\n".join(line.text for line in self.app.terminal_panel.lines)

    def everything(self):
        """Visible text plus the full content of text widgets (scrolled or not)."""
        texts = [self.screen()]
        for screen in self.app.screen_stack:
            for widget in screen.query("*"):
                if isinstance(widget, RichLog):
                    texts.append("\n".join(line.text for line in widget.lines))
                elif isinstance(widget, Static):
                    texts.append(str(widget.render()))
        return "\n".join(texts)

    def elapsed(self):
        found = INDICATOR.search(self.screen())
        return int(found.group(1)) if found else None

    def indicator_line(self):
        return next((s for s in self.screen().splitlines() if INDICATOR.search(s)), "")

    def exiting(self):
        return self.app._exit

    async def until(self, condition, what, timeout=10.0):
        deadline = time.monotonic() + timeout
        while not condition():
            assert not self.exiting(), f"app exited while waiting for {what}"
            assert time.monotonic() < deadline, f"timed out waiting for {what}\n{self.screen()}"
            await self.pilot.pause(0.05)

    async def human_turn(self, turn, pid="p1"):
        header = f"Turn {turn} - Commander ({pid.upper()})"
        await self.until(
            lambda: header in self.terminal() and self.elapsed() is None, f"{header} to start"
        )

    async def thinking(self):
        await self.until(lambda: self.elapsed() is not None, "the thinking indicator")

    async def send(self, command):
        """Type a command key by key and press enter."""
        await self.pilot.press(*["space" if c == " " else c for c in command], "enter")
        await self.pilot.pause()

    async def enter(self, command):
        """Like ``send`` but fills the line at once, to keep long games quick."""
        self.app.query_one("#command_input", Input).value = command
        await self.pilot.press("enter")

    async def reply(self, command):
        await self.send(command)
        return self.terminal().split(f"> {command}")[-1]

    async def press_to_exit(self, key="x"):
        """The finished game stays open until a key is pressed."""
        await self.pilot.pause(1.0)
        assert not self.exiting(), "app closed before a key was pressed"
        await self.pilot.press(key)
        deadline = time.monotonic() + 5
        while not self.exiting():
            assert time.monotonic() < deadline, f"{key!r} did not close the app"
            await self.pilot.pause(0.05)


def play(monkeypatch, start, script, size=(160, 50)):
    """Call ``start()`` (which runs a --tui game) with ``script(ui)`` as the player."""
    apps, errors = [], []
    original_init = SpaceConquestTUI.__init__
    original_run = SpaceConquestTUI.run

    def init(self, *args, **kwargs):
        apps.append(self)
        original_init(self, *args, **kwargs)

    def run(self, *args, **kwargs):
        if len(apps) > 1:
            pytest.fail("a second SpaceConquestTUI app was started")

        async def auto_pilot(pilot):
            try:
                await pilot.pause()
                await asyncio.wait_for(script(UI(self, pilot)), 90)
            except BaseException as error:  # reported after the app has closed
                errors.append(error)
            finally:
                if not self._exit:
                    self.exit()

        kwargs.update(headless=True, size=size, auto_pilot=auto_pilot)
        return original_run(self, *args, **kwargs)

    monkeypatch.setattr(SpaceConquestTUI, "__init__", init)
    monkeypatch.setattr(SpaceConquestTUI, "run", run)

    result = SimpleNamespace(apps=apps, exit_code=None, game=None)
    try:
        result.game = start()
    except SystemExit as exit_:
        result.exit_code = exit_.code
    except BaseException:
        if errors:
            raise errors[0]
        raise
    result.returned_at = time.monotonic()
    if errors:
        raise errors[0]
    assert apps, "no SpaceConquestTUI app was started"
    return result


def orchestrator(game=None, p1=None, p2=None, specs=("human", "stub:slow"), path=None, named=False):
    """A --tui game. ``p1`` / ``p2`` are AI controllers; None means a human seat.

    ``named`` presets every human seat to "Commander", the identity that pressing Enter at
    both pre-game prompts gives, so the script starts at turn 1 (scon-hb2).
    """
    game = game or generate_map(42)
    seats = [
        game_cli._build_seat(pid, "human", game.seed, True)
        if controller is None
        else game_cli.ControllerAdapter(pid, controller)
        for pid, controller in (("p1", p1), ("p2", p2))
    ]
    return game_cli.GameOrchestrator(
        game,
        *seats,
        use_tui=True,
        trajectory_path=path,
        controller_specs={"p1": specs[0], "p2": specs[1]},
        name_presets=commanders({"p1": specs[0], "p2": specs[1]}) if named else None,
    )


def commanders(specs):
    """Name presets: every human seat is "Commander", as after Enter twice (scon-hb2)."""
    return {pid: "Commander" for pid, spec in specs.items() if spec == "human"}


def records_of(path):
    text = path.read_text(encoding="utf-8")
    assert text.endswith("\n"), "trajectory ends in a partial line"
    return [json.loads(line) for line in text.splitlines()]


def spy_on_prints(monkeypatch):
    """Record print() calls that reach the terminal, even while Textual redirects it.

    Printing into a private buffer (``redirect_stdout``) is not a stdout write.
    """
    calls = []
    original = builtins.print
    terminal_stdout = sys.stdout

    def spy(*args, **kwargs):
        target = kwargs.get("file") or sys.stdout
        if target in (terminal_stdout, sys.__stdout__) or isinstance(target, _PrintCapture):
            calls.append(" ".join(map(str, args)))
        original(*args, **kwargs)

    monkeypatch.setattr(builtins, "print", spy)
    return calls


# ============================================
# A FULL GAME AGAINST bot:greedy (criteria 1, 2, 6, 7)
# ============================================


@pytest.fixture(scope="module")
def greedy_match(tmp_path_factory):
    """Play the recorded script against bot:greedy once, for several criteria."""
    path = tmp_path_factory.mktemp("greedy") / "trajectory.jsonl"
    seen = SimpleNamespace(texts=[])
    out = io.StringIO()

    with pytest.MonkeyPatch.context() as monkeypatch, redirect_stdout(out):
        prints = spy_on_prints(monkeypatch)
        runner = game_cli.GameOrchestrator(
            generate_map(GOLDEN["seed"]),
            game_cli._build_seat("p1", "human", GOLDEN["seed"], True),
            game_cli._build_seat("p2", "bot:greedy", GOLDEN["seed"], True),
            use_tui=True,
            trajectory_path=path,
            controller_specs={"p1": "human", "p2": "bot:greedy"},
            name_presets=commanders({"p1": "human"}),
        )

        async def script(ui):
            for turn in range(1, GOLDEN["turns"] + 2):
                header = f"Turn {turn} - Commander (P1)"
                await ui.until(
                    lambda: (
                        SUMMARY in ui.everything()
                        or (header in ui.terminal() and ui.elapsed() is None)
                    ),
                    header,
                )
                seen.texts.append(ui.everything())
                if SUMMARY in seen.texts[-1]:
                    break
                for command in GOLDEN["script"].get(str(turn), []):
                    await ui.enter(command)
                await ui.enter("done")
            seen.stdout_in_game = out.getvalue()
            seen.prints_in_game = list(prints)
            seen.summary = ui.everything()
            await ui.press_to_exit("x")

        seen.result = play(monkeypatch, runner.run, script)

    seen.stdout = out.getvalue()
    seen.records = records_of(path)
    return seen


def test_criterion_1_one_app_for_the_whole_match_against_bot_greedy(greedy_match):
    assert len(greedy_match.result.apps) == 1


def test_criterion_2_game_loop_writes_nothing_to_stdout(greedy_match):
    assert greedy_match.stdout_in_game == ""
    assert greedy_match.prints_in_game == []
    # after exit: at most one result line
    assert len([line for line in greedy_match.stdout.splitlines() if line.strip()]) <= 1


def test_criterion_2_turn_comparison_is_not_shown_in_the_tui(greedy_match):
    assert not any("TURN COMPARISON" in text for text in greedy_match.texts)
    assert "TURN COMPARISON" not in greedy_match.stdout


def test_criterion_6_trajectory_matches_canonical_turn_order(greedy_match):
    records = [dict(r) for r in greedy_match.records]
    for record in records:
        record.pop("game_id")
        record.pop("timestamp", None)
    # scon-hb2 added the chosen identities to match_start; every other byte is as recorded.
    assert records[0].pop("identities") == {
        "p1": {"title": "Commander", "name": "", "label": "Commander (P1)"}
    }
    end = records[-1]
    assert (end["type"], end["winner"], end["turns"]) == (
        "match_end",
        GOLDEN["winner"],
        GOLDEN["turns"],
    )
    orders = [
        [r["turn"], r["player_id"], r["orders"], r["order_errors"]]
        for r in records
        if r["type"] == "step" and (r["orders"] or r["order_errors"])
    ]
    assert orders == GOLDEN["orders"]
    digests = [hashlib.sha256(json.dumps(r, sort_keys=True).encode()).hexdigest() for r in records]
    assert digests == GOLDEN["record_sha256"]


def test_criterion_7_victory_summary_and_final_stats_are_in_the_tui(greedy_match):
    # press_to_exit() in the fixture checked that the app waited for the key
    assert SUMMARY in greedy_match.summary
    assert "FINAL STATISTICS" in greedy_match.summary
    assert f"Seed: {GOLDEN['seed']}" in greedy_match.summary
    assert greedy_match.result.game.winner == GOLDEN["winner"]
    assert greedy_match.result.exit_code in (None, 0)


def test_criterion_7_turn_cap_result_is_in_the_tui_until_a_key(monkeypatch, stubs, capsys):
    monkeypatch.setattr(game_cli, "MAX_TURNS", 2)
    runner = orchestrator(p2=stubs(), named=True)

    async def script(ui):
        for turn in (1, 2):
            await ui.human_turn(turn)
            await ui.send("done")
        await ui.until(lambda: "Turn cap (2) reached" in ui.everything(), "the turn cap result")
        assert "FINAL STATISTICS" in ui.everything() or "Game Duration" in ui.everything()
        await ui.press_to_exit("enter")

    play(monkeypatch, runner.run, script)
    assert len([line for line in capsys.readouterr().out.splitlines() if line.strip()]) <= 1


def test_criterion_2_controller_error_does_not_print(monkeypatch, stubs, capsys):
    prints = spy_on_prints(monkeypatch)
    stub = stubs(error=RuntimeError("model unavailable"))
    runner = orchestrator(p2=stub, named=True)

    async def script(ui):
        for turn in (1, 2, 3):
            await ui.human_turn(turn)
            await ui.send("done")
        await ui.human_turn(4)
        assert capsys.readouterr().out == ""
        assert prints == []
        await ui.send("quit")

    play(monkeypatch, runner.run, script)
    assert stub.calls == 3


def test_human_turn_shows_combat_hyperspace_and_rebellion_events(monkeypatch, stubs):
    """Design: the next human turn reports the turn's events in the terminal panel."""
    original = TurnExecutor.execute_pre_turn_logic

    def with_events(self, game):
        game, combats, losses, rebellions = original(self, game)
        if game.turn != 2:
            return game, combats, losses, rebellions
        home = game.players["p1"].home_star
        combat = {
            "star_id": home, "star_name": "Skirmish Point", "combat_type": "pvp",
            "attacker": "p2", "defender": "p1", "attacker_ships": 2,
            "defender_ships": 9, "winner": "defender", "attacker_survivors": 0,
            "defender_survivors": 8, "attacker_losses": 2, "defender_losses": 1,
            "control_before": "p1", "control_after": "p1", "simultaneous": False,
        }  # fmt: skip
        loss = {"fleet_id": "p1-009", "owner": "p1", "ships": 37, "origin": "QQ", "dest": "ZZ"}
        rebellion = {
            "star": home, "star_name": "Mutiny Rock", "owner": "p1", "ru": 2,
            "garrison_before": 1, "rebel_ships": 2, "outcome": "lost",
            "garrison_after": 0, "rebel_survivors": 1,
        }  # fmt: skip
        game.combats_last_turn = [combat]
        game.hyperspace_losses_last_turn = [loss]
        game.rebellions_last_turn = [rebellion]
        return (
            game,
            [SimpleNamespace(**combat)],
            [SimpleNamespace(**loss)],
            [SimpleNamespace(**rebellion)],
        )

    monkeypatch.setattr(TurnExecutor, "execute_pre_turn_logic", with_events)
    runner = orchestrator(p2=stubs(), named=True)

    async def script(ui):
        await ui.human_turn(1)
        await ui.send("done")
        await ui.human_turn(2)
        text = ui.terminal()
        assert "Skirmish Point" in text
        assert "37 ships" in text and "QQ" in text and "ZZ" in text
        assert "Mutiny Rock" in text
        await ui.send("quit")

    play(monkeypatch, runner.run, script)


# ============================================
# CRITERION 3: waiting indicator
# ============================================


def test_criterion_3_indicator_names_opponent_and_counts_seconds(monkeypatch, stubs):
    stub = stubs(gated=True)
    runner = orchestrator(p2=stub, named=True)

    async def script(ui):
        await ui.human_turn(1)
        assert ui.elapsed() is None
        await ui.send("done")
        await ui.thinking()
        assert "stub:slow" in ui.indicator_line()

        changes = [(time.monotonic(), ui.elapsed())]
        assert changes[0][1] <= 1
        while time.monotonic() - changes[0][0] < 3.5:
            await ui.pilot.pause(0.1)
            if ui.elapsed() != changes[-1][1]:
                changes.append((time.monotonic(), ui.elapsed()))
        values = [value for _, value in changes]
        assert len(values) >= 4, values
        assert values == list(range(values[0], values[0] + len(values))), values
        gaps = [b[0] - a[0] for a, b in zip(changes, changes[1:])]
        assert max(gaps) < 1.6, gaps

        stub.move()
        await ui.human_turn(2)
        await ui.pilot.pause(1.2)
        assert "is thinking" not in ui.screen()

        await ui.send("done")
        await ui.thinking()
        assert ui.elapsed() <= 1, "elapsed time restarts for each AI turn"
        stub.move()
        await ui.human_turn(3)
        await ui.send("quit")

    play(monkeypatch, runner.run, script)


def test_criterion_3_indicator_while_an_ai_p1_moves_first(monkeypatch, stubs):
    stub = stubs(gated=True)
    runner = orchestrator(p1=stub, specs=("stub:first", "human"), named=True)

    async def script(ui):
        await ui.thinking()
        assert "stub:first" in ui.indicator_line()
        assert "p2>" in ui.screen()
        assert "p1>" not in ui.screen()
        stub.move()
        await ui.human_turn(1, "p2")
        await ui.send("quit")

    play(monkeypatch, runner.run, script)


def test_criterion_3_indicator_is_visible_on_an_80x24_terminal(monkeypatch, stubs):
    stub = stubs(gated=True)
    runner = orchestrator(p2=stub, named=True)

    async def script(ui):
        await ui.human_turn(1)
        await ui.send("done")
        await ui.thinking()
        assert "stub:slow" in ui.indicator_line()
        stub.move()
        await ui.human_turn(2)
        await ui.send("quit")

    play(monkeypatch, runner.run, script, size=(80, 24))


def test_criterion_1_and_3_claude_v1_match_started_by_main(monkeypatch, stubs):
    from src.players import claude_v1

    stub = stubs(gated=True)
    monkeypatch.setattr(claude_v1, "ClaudeV1Player", lambda *args, **kwargs: stub)
    monkeypatch.setattr(game_cli, "MAX_TURNS", 3)
    monkeypatch.setattr(
        sys, "argv", ["game.py", "--p2", "claude:v1", "--tui", "--p1-name", "Commander"]
    )

    async def script(ui):
        for turn in (1, 2, 3):
            await ui.human_turn(turn)
            await ui.send("done")
            await ui.thinking()
            assert re.search(r"claude|opus|sonnet|haiku", ui.indicator_line(), re.IGNORECASE)
            stub.move()
        await ui.until(lambda: "Turn cap (3) reached" in ui.everything(), "the end of the game")
        await ui.press_to_exit()

    result = play(monkeypatch, game_cli.main, script)
    assert len(result.apps) == 1
    assert stub.calls == 3
    assert stub.closed == 1


# ============================================
# CRITERIA 4 AND 5: commands while the AI thinks
# ============================================


def test_criterion_4_read_only_commands_work_and_orders_are_refused(monkeypatch, stubs, tmp_path):
    stub = stubs(gated=True)
    game = generate_map(42)
    home = game.players["p1"].home_star
    other = next(s.id for s in game.stars if s.id != home)
    move = f"move 1 from {home} to {other}".lower()
    path = tmp_path / "trajectory.jsonl"
    runner = orchestrator(game, p2=stub, path=path, named=True)

    async def script(ui):
        await ui.human_turn(1)
        await ui.send("done")
        await ui.thinking()

        expected = {
            f"inspect {home.lower()}": "Owner: You",
            "events": "No events last turn.",
            "status": "Resources:",
            "help": "Command Help",
        }
        for command, text in expected.items():
            reply = await ui.reply(command)
            assert text in reply, command
            assert "still playing" not in reply.lower(), command
        reply = await ui.reply("list")
        assert "order" in reply.lower()
        assert "still playing" not in reply.lower()
        assert "unknown command" not in reply.lower()

        for command in (move, "done", "end"):
            reply = await ui.reply(command)
            assert "still playing" in reply.lower(), command
            assert "queued:" not in reply.lower(), command
        assert ui.elapsed() is not None

        stub.move()
        await ui.human_turn(2)
        assert "No orders queued" in await ui.reply("list")
        # a refused "done" must not be replayed as this turn's "done"
        await ui.pilot.pause(0.5)
        assert stub.calls == 1
        assert "Turn 3 - Commander (P1)" not in ui.terminal()
        await ui.send("done")
        await ui.thinking()
        stub.move()
        await ui.human_turn(3)
        await ui.send("quit")

    play(monkeypatch, runner.run, script)
    steps = [r for r in records_of(path) if r["type"] == "step"]
    assert [r["orders"] for r in steps] == [[]] * 4


def test_criterion_5_slow_controller_does_not_freeze_the_ui(monkeypatch, stubs):
    stub = stubs(delay=5.0)
    runner = orchestrator(p2=stub, named=True)

    async def script(ui):
        await ui.human_turn(1)
        await ui.send("done")
        await ui.thinking()
        first = ui.elapsed()

        started = time.monotonic()
        assert "Command Help" in await ui.reply("help")
        assert time.monotonic() - started < 2.0
        await ui.pilot.press("s", "t")
        assert ui.app.query_one("#command_input", Input).value == "st"
        await ui.pilot.press("backspace", "backspace")

        await ui.pilot.pause(1.5)
        assert ui.elapsed() is not None and ui.elapsed() > first
        await ui.human_turn(2)
        await ui.send("quit")

    play(monkeypatch, runner.run, script)


# ============================================
# CRITERION 8: hotseat
# ============================================


def duel_game():
    """Two homes three parsecs apart; p1 is strong enough to win in one strike."""

    def star(sid, x, ru, owner=None, ships=0, npc=0):
        s = Star(id=sid, name=f"Name{sid}", x=x, y=0, base_ru=ru, owner=owner, npc_ships=npc)
        if owner:
            s.stationed_ships = {owner: ships}
        return s

    stars = [star("A", 0, 4, "p1", 100), star("B", 3, 4, "p2", 2), star("C", 6, 1, npc=1)]
    players = {
        "p1": Player(id="p1", home_star="A", visited_stars={"A"}),
        "p2": Player(id="p2", home_star="B", visited_stars={"B"}),
    }
    return Game(seed=1, turn=0, stars=stars, players=players)


def test_criterion_8_hotseat_plays_a_full_game_in_one_app(monkeypatch, capsys):
    runner = orchestrator(duel_game(), specs=("human", "human"), named=True)
    seats = []

    async def script(ui):
        for turn in range(1, 15):
            for pid, other in (("p1", "p2"), ("p2", "p1")):
                # two humans who press Enter are "Commander" and "Commander II" (scon-hb2)
                name = "Commander" if pid == "p1" else "Commander II"
                header = f"Turn {turn} - {name} ({pid.upper()})"
                await ui.until(
                    lambda: SUMMARY in ui.everything() or header in ui.terminal(), header
                )
                if SUMMARY in ui.everything():
                    await ui.press_to_exit()
                    return
                seats.append((turn, pid))
                assert f"{pid}>" in ui.screen()
                assert f"{other}>" not in ui.screen()
                assert "is thinking" not in ui.screen()
                # nothing typed by the other seat is left to read
                assert "> move" not in ui.terminal()
                assert "> secret" not in ui.terminal()
                assert "No orders queued" in await ui.reply("list")
                if turn == 1 and pid == "p1":
                    await ui.send("move 40 from a to b")
                    await ui.send("move 40 from a to b")
                    await ui.send("secretplan")
                if turn == 1 and pid == "p2":
                    assert "Owner: You" in await ui.reply("inspect b")
                    await ui.send("move 1 from b to c")
                await ui.send("done")
        raise AssertionError("the game did not finish")

    result = play(monkeypatch, runner.run, script)
    assert len(result.apps) == 1
    assert result.game.winner == "p1"
    assert seats[:4] == [(1, "p1"), (1, "p2"), (2, "p1"), (2, "p2")]
    assert len([line for line in capsys.readouterr().out.splitlines() if line.strip()]) <= 1


# ============================================
# CRITERION 9: quit and Ctrl-C
# ============================================


@pytest.mark.parametrize("state", ["human turn", "AI thinking"])
@pytest.mark.parametrize("how", ["quit", "ctrl+c"])
def test_criterion_9_ends_cleanly(monkeypatch, stubs, tmp_path, how, state):
    stub = stubs(gated=True)
    path = tmp_path / "trajectory.jsonl"
    runner = orchestrator(p2=stub, path=path, named=True)
    closed_logs = []
    original_exit = TrajectoryLogger.__exit__

    def logger_exit(self, *args):
        original_exit(self, *args)
        closed_logs.append(self._file.closed)

    monkeypatch.setattr(TrajectoryLogger, "__exit__", logger_exit)
    quit_at = []

    async def script(ui):
        await ui.human_turn(1)
        await ui.send("done")
        await ui.thinking()
        if state == "human turn":
            stub.move()
            await ui.human_turn(2)
        quit_at.append(time.monotonic())
        if how == "quit":
            await ui.pilot.press(*"quit", "enter")
        else:
            await ui.pilot.press("ctrl+c")
        deadline = time.monotonic() + 5
        while not ui.exiting():
            assert time.monotonic() < deadline, f"{how} did not close the app"
            await ui.pilot.pause(0.05)

    result = play(monkeypatch, runner.run, script)
    # the AI call is still blocked: ending must not wait for it
    assert result.returned_at - quit_at[0] < 10
    assert result.exit_code in (None, 0)
    assert stub.closed == 1
    assert closed_logs == [True]
    assert records_of(path)[0]["type"] == "match_start"


# A stub that answers twice at once, then "thinks" for two minutes.
RUNNER = """
import sys, time
from pathlib import Path
root, marks, path = sys.argv[1:4]
sys.path.insert(0, root)
import game
from src.players import registry

class Stub:
    calls = 0
    def get_orders(self, obs):
        self.calls += 1
        Path(marks, f"call{self.calls}").touch()
        if self.calls >= 3:
            time.sleep(120)
        return []
    def close(self):
        Path(marks, "closed").touch()

registry.register_controller("stub", lambda spec, seed: Stub())
sys.argv = ["game.py", "--p2", "stub:slow", "--tui", "--log-trajectory", path, "--p1-name", "Commander"]
game.main()
"""


class Terminal:
    """The game in its own process, with Textual's real driver reading and writing pipes.

    Pipes rather than a pseudo-terminal, so it runs where none can be allocated.
    """

    def __init__(self, directory):
        self.marks = directory
        self.path = directory / "trajectory.jsonl"
        runner = directory / "runner.py"
        runner.write_text(RUNNER)
        self.output = bytearray()
        self.process = subprocess.Popen(
            [sys.executable, str(runner), str(ROOT), str(directory), str(self.path)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env={**os.environ, "TERM": "xterm-256color", "COLUMNS": "120", "LINES": "40"},
            start_new_session=True,
        )
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        assert self.process.stdout is not None
        while chunk := os.read(self.process.stdout.fileno(), 65536):
            self.output += chunk

    def wait_for(self, condition, what, timeout=30):
        deadline = time.monotonic() + timeout
        while not condition():
            assert self.process.poll() is None, f"exited before {what}: {self.output[-2000:]!r}"
            assert time.monotonic() < deadline, f"timed out waiting for {what}"
            time.sleep(0.05)

    def type(self, text):
        assert self.process.stdin is not None
        for char in text:
            self.process.stdin.write(char.encode())
            self.process.stdin.flush()
            time.sleep(0.02)

    def start(self):
        self.wait_for(lambda: b"\x1b[?1049h" in self.output, "the TUI")
        time.sleep(1.0)

    def done(self, call):
        self.type("done\r")
        self.wait_for(lambda: (self.marks / f"call{call}").exists(), f"AI turn {call}")
        time.sleep(0.5)

    def close(self):
        if self.process.poll() is None:
            self.process.kill()
            self.process.wait()
        self.reader.join(timeout=5)
        assert self.process.stdin is not None
        assert self.process.stdout is not None
        self.process.stdin.close()
        self.process.stdout.close()


@pytest.fixture
def terminal(tmp_path):
    term = Terminal(tmp_path)
    yield term
    term.close()


@pytest.mark.parametrize(
    "keys, ai_turns",
    [("quit\r", 3), ("\x03", 3), ("quit\r", 2), ("\x03", 2)],
    ids=["quit-thinking", "ctrl_c-thinking", "quit-human", "ctrl_c-human"],
)
def test_criterion_9_and_2_process_exits_and_terminal_is_restored(terminal, keys, ai_turns):
    terminal.start()
    for call in range(1, ai_turns + 1):
        terminal.done(call)
    terminal.type(keys)
    try:
        code = terminal.process.wait(timeout=15)
    except subprocess.TimeoutExpired:
        pytest.fail("the process did not exit")
    time.sleep(0.3)
    output = bytes(terminal.output)

    assert code == 0, output[-2000:]
    # one trip into the alternate screen for all turns, and one trip out
    assert output.count(b"\x1b[?1049h") == 1
    assert output.count(b"\x1b[?1049l") == 1
    assert b"Traceback" not in output
    assert b"TURN COMPARISON" not in output
    assert (terminal.marks / "closed").exists()
    assert records_of(terminal.path)[0]["type"] == "match_start"


# ============================================
# CRITERION 10: text mode is unchanged
# ============================================


def test_criterion_10_text_mode_keeps_turn_comparison_and_starts_no_app(monkeypatch, capsys):
    def no_app(*args, **kwargs):
        pytest.fail("text mode created a TUI app")

    monkeypatch.setattr(SpaceConquestTUI, "__init__", no_app)
    monkeypatch.setattr(game_cli, "MAX_TURNS", 3)
    runner = game_cli.GameOrchestrator(
        generate_map(42),
        game_cli.ControllerAdapter("p1", Stub()),
        game_cli.ControllerAdapter("p2", Stub()),
        controller_specs={"p1": "stub:a", "p2": "stub:b"},
    )
    runner.run()

    out = capsys.readouterr().out
    assert out.count("TURN COMPARISON") == 3
    assert "Turn cap (3) reached without a winner." in out
