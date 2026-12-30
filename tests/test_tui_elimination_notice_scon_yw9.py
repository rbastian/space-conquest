"""scon-yw9: TUI and text mode tell a human seat when it is eliminated.

Interface assumed by these tests
--------------------------------
- No new public names are required by the tests. They drive the existing
  ``game.GameOrchestrator`` (``use_tui=True`` and text mode), ``SpaceConquestTUI``
  and ``HumanPlayer`` and look at what the player sees.
- Seats' names come from ``DisplayManager()._get_display_name(seat, game)``
  (e.g. ``Commander (P2)``). The captor may be written with that full name or
  without its trailing `` (P2)``; the sentence shapes are exact:
  ``You have been eliminated by <captor> on turn <N>.`` (to the eliminated human)
  and ``<name> has been eliminated by <captor> on turn <N>.`` (to other seats),
  where ``<N>`` is ``game.eliminated[seat]`` and ``<name>`` is the eliminated
  seat's display name (full or without its `` (P1)``).
- "Was shown" in the TUI means the text was written at any moment to any
  ``RichLog`` (``RichLog.write``) or ``Static`` (``Static.update``). The tests
  record every such write, so the message may live in the terminal panel or in
  a banner and may be replaced later.
- "No order prompt": after the seat falls, ``TUISession.human_orders`` is never
  called for it again, ``app.accepting_orders`` is False, and the text ``p1>``
  is not on screen while the game goes on.
- "Fog lifted": the map panel (``app.map_panel``) text has no unvisited-star
  cell ``?X`` (``MapRenderer`` draws those for stars the seat has not visited).
- Elimination is staged deterministically: an AI seat (``Raider``) puts 10 of
  its ships and 1 of the victim's on the victim's home star during its turn-3
  orders, so the next resolution takes that home. The game is capped at turn 7
  (``game.MAX_TURNS``) so it ends on the turn cap and shows the final screen.
- Text mode: ``builtins.input`` is faked; its prompts look like
  ``[Turn <n>] [p1] > `` as today. Each resolved turn prints ``TURN COMPARISON`` as today.
"""

import asyncio
import builtins
import faulthandler
import re
import time

import pytest
from rich.text import Text
from textual.widgets import Input, RichLog, Static

import game as game_cli
from src.engine.map_generator import generate_map
from src.interface.display import DisplayManager
from src.interface.tui_app import SpaceConquestTUI
from src.interface.tui_player import TUISession

SEED = 1876330053
RAID_TURN = 3
CAP = 7
SUMMARY = "CONQUEST COMPLETE"


@pytest.fixture(autouse=True)
def hang_guard():
    faulthandler.dump_traceback_later(150, exit=True)
    yield
    faulthandler.cancel_dump_traceback_later()


class Raider:
    """AI that, on turn RAID_TURN, plants a winning force on ``victim``'s home."""

    def __init__(self, victim, delay=0.0):
        self.victim = victim
        self.delay = delay
        self.orch = None
        self.me = None

    def get_orders(self, obs):
        time.sleep(self.delay)
        assert self.orch is not None
        game = self.orch.game
        if game.turn == RAID_TURN:
            home = next(s for s in game.stars if s.id == game.players[self.victim].home_star)
            home.stationed_ships = {self.victim: 1, self.me: 10}
        return []


class Idle:
    def __init__(self, delay=0.0):
        self.delay = delay

    def get_orders(self, obs):
        time.sleep(self.delay)
        return []


def build(spec_kinds, use_tui, victim, raider_seat, delay=0.0):
    """spec_kinds: seat -> "human" | "raider" | "idle"."""
    game = generate_map(SEED, num_players=3)
    seats, specs = {}, {}
    raider = Raider(victim, delay)
    for pid in game.seats:
        kind = spec_kinds[pid]
        if kind == "human":
            seats[pid] = game_cli._build_seat(pid, "human", SEED, use_tui)
            specs[pid] = "human"
        else:
            ctl = raider if pid == raider_seat else Idle(delay)
            seats[pid] = game_cli.ControllerAdapter(pid, ctl)
            specs[pid] = "stub:" + kind
    orch = game_cli.GameOrchestrator(
        game,
        seats["p1"],
        seats["p2"],
        use_tui=use_tui,
        p3_controller=seats["p3"],
        controller_specs=specs,
        # The TUI scripts start at turn 1: humans get the identity Enter twice gives (scon-hb2).
        # Text mode answers the name prompts through the fake input instead.
        name_presets={pid: "Commander" for pid in specs if specs[pid] == "human"}
        if use_tui
        else None,
    )
    raider.orch = orch
    raider.me = raider_seat
    return orch


def names(orch, seat):
    full = DisplayManager()._get_display_name(seat, orch.game)
    base = re.sub(r"\s*\(P\d\)$", "", full)
    return f"(?:{re.escape(full)}|{re.escape(base)})"


def you_message(orch, captor, turn):
    return re.compile(rf"You have been eliminated by {names(orch, captor)} on turn {turn}\.")


def notice(orch, victim, captor, turn):
    return re.compile(
        rf"{names(orch, victim)} has been eliminated by {names(orch, captor)} on turn {turn}\."
    )


# ============================================
# TUI HARNESS
# ============================================


def plain(content):
    if isinstance(content, str):
        try:
            return Text.from_markup(content).plain
        except Exception:
            return content
    if hasattr(content, "plain"):
        return content.plain
    return str(content)


class Recorder:
    """Everything ever written to a RichLog or Static, in order."""

    def __init__(self):
        self.writes = []

    def text(self):
        return "\n".join(self.writes)


def screen_text(app):
    strips = app.screen._compositor.render_strips()
    return "\n".join("".join(seg.text for seg in strip) for strip in strips)


def run_tui(monkeypatch, orch, script):
    recorder = Recorder()
    prompts = []  # (seat, turn) of every human_orders call
    errors = []

    orig_write = RichLog.write
    orig_update = Static.update
    orig_human = TUISession.human_orders
    orig_run = SpaceConquestTUI.run

    def write(self, content, *args, **kwargs):
        recorder.writes.append(plain(content))
        return orig_write(self, content, *args, **kwargs)

    def update(self, content="", *args, **kwargs):
        recorder.writes.append(plain(content))
        return orig_update(self, content, *args, **kwargs)

    def human_orders(self, game, player_id):
        prompts.append((player_id, game.turn))
        return orig_human(self, game, player_id)

    def run(self, *args, **kwargs):
        async def auto_pilot(pilot):
            try:
                await pilot.pause()
                await asyncio.wait_for(script(self, pilot, recorder), 90)
            except BaseException as error:
                errors.append(error)
            finally:
                if not self._exit:
                    self.exit()

        kwargs.update(headless=True, size=(160, 50), auto_pilot=auto_pilot)
        return orig_run(self, *args, **kwargs)

    monkeypatch.setattr(game_cli, "MAX_TURNS", CAP)
    monkeypatch.setattr(RichLog, "write", write)
    monkeypatch.setattr(Static, "update", update)
    monkeypatch.setattr(TUISession, "human_orders", human_orders)
    monkeypatch.setattr(SpaceConquestTUI, "run", run)
    try:
        orch.run()
    except SystemExit:
        pass
    if errors:
        raise errors[0]
    return recorder, prompts


async def until(app, pilot, condition, what, timeout=30.0):
    deadline = time.monotonic() + timeout
    while not condition():
        assert not app._exit, f"app exited while waiting for {what}\n{screen_text(app)}"
        assert time.monotonic() < deadline, f"timed out waiting for {what}\n{screen_text(app)}"
        await pilot.pause(0.02)


def unfogged(map_text):
    return re.search(r"\?[A-Z]", map_text) is None


def map_text(app):
    panel = app.map_panel
    return "\n".join(
        "".join(seg.text for seg in panel.render_line(y)) for y in range(panel.size.height)
    )


async def play_humans(app, pilot, rec, humans, snapshots):
    """Press ``done`` whenever a living human in ``humans`` is asked, until the final screen."""
    last = None
    while True:
        await until(
            app,
            pilot,
            lambda: (
                SUMMARY in rec.text()
                or (app.accepting_orders and (app.player_id, app.game.turn) != last)
            ),
            "an order prompt or the final screen",
        )
        if SUMMARY in rec.text():
            return
        last = (app.player_id, app.game.turn)
        snapshots.append(("prompt", app.player_id, app.game.turn, map_text(app)))
        app.query_one("#command_input", Input).value = "done"
        await pilot.press("enter")
        await pilot.pause()


# ============================================
# AC1: single human eliminated in a 3-seat TUI game
# ============================================


def test_ac1_tui_message_names_captor_and_turn_no_prompt_after_and_final_screen(monkeypatch):
    orch = build(
        {"p1": "human", "p2": "raider", "p3": "idle"},
        True,
        victim="p1",
        raider_seat="p2",
        delay=0.15,
    )
    state = {}

    async def script(app, pilot, rec):
        snaps = []
        await play_humans(app, pilot, rec, {"p1"}, snaps)
        state["snaps"] = snaps

    # Also sample the screen while the game goes on after the fall.
    samples = []
    orig_tick = SpaceConquestTUI._tick_spinner

    def tick(self):
        if self.game.eliminated.get("p1") is not None and not self.finished:
            samples.append((self.accepting_orders, screen_text(self)))
        return orig_tick(self)

    monkeypatch.setattr(SpaceConquestTUI, "_tick_spinner", tick)
    rec, prompts = run_tui(monkeypatch, orch, script)

    fallen = orch.game.eliminated["p1"]
    assert fallen >= RAID_TURN
    assert you_message(orch, "p2", fallen).search(rec.text()), rec.text()[-3000:]
    # p1 was asked only up to the turn its home fell; never again.
    assert prompts and all(seat == "p1" and turn <= fallen for seat, turn in prompts), prompts
    assert max(turn for _, turn in prompts) >= RAID_TURN
    # The game ran on to its end and showed the final screen.
    assert SUMMARY in rec.text()
    assert orch.game.turn > fallen
    # While the game went on after the fall: no prompt on screen, orders not accepted.
    assert samples, "the app never showed a turn after the elimination"
    for accepting, text in samples:
        assert not accepting
        assert "p1>" not in text


# ============================================
# AC2: fog lifted for each turn after the fall (only AI seats left)
# ============================================


def test_ac2_tui_map_shows_every_star_each_turn_after_elimination(monkeypatch):
    orch = build(
        {"p1": "human", "p2": "raider", "p3": "idle"},
        True,
        victim="p1",
        raider_seat="p2",
        delay=0.15,
    )
    maps = []  # (game.turn, eliminated?, map text)

    async def script(app, pilot, rec):
        snaps = []

        async def watch():
            seen = set()
            while SUMMARY not in rec.text() and not app._exit:
                key = (app.game.turn, "p1" in app.game.eliminated, map_text(app))
                if key not in seen:
                    seen.add(key)
                    maps.append(key)
                await pilot.pause(0.02)

        watcher = asyncio.ensure_future(watch())
        await play_humans(app, pilot, rec, {"p1"}, snaps)
        await watcher

    run_tui(monkeypatch, orch, script)
    fallen = orch.game.eliminated["p1"]
    before = [m for turn, dead, m in maps if not dead]
    after = [(turn, m) for turn, dead, m in maps if dead]
    assert before and not all(unfogged(m) for m in before), "fog should exist while p1 plays"
    assert len({turn for turn, _ in after}) >= 2, "expected several turns after the fall"
    assert all(turn >= fallen for turn, _ in after)
    assert all(unfogged(m) for _, m in after), after[-1][1]


# ============================================
# AC3: hot seat, two humans; one eliminated
# ============================================


def test_ac3_hot_seat_message_skips_seat_and_keeps_fog_for_remaining_human(monkeypatch):
    orch = build(
        {"p1": "human", "p2": "human", "p3": "raider"},
        True,
        victim="p1",
        raider_seat="p3",
        delay=0.0,
    )
    maps = []

    async def script(app, pilot, rec):
        snaps = []
        await play_humans(app, pilot, rec, {"p1", "p2"}, snaps)
        maps.extend(snaps)

    rec, prompts = run_tui(monkeypatch, orch, script)
    fallen = orch.game.eliminated["p1"]
    assert you_message(orch, "p3", fallen).search(rec.text()), rec.text()[-3000:]
    # p1 is never asked again; p2 keeps being asked through the last turn.
    assert all(turn <= fallen for seat, turn in prompts if seat == "p1")
    assert max(turn for seat, turn in prompts if seat == "p1") >= RAID_TURN
    later_p2 = [turn for seat, turn in prompts if seat == "p2" and turn > fallen]
    assert later_p2, prompts
    assert SUMMARY in rec.text()
    # Fog stays for p2: its prompts after the fall show a fogged map.
    p2_maps = [m for kind, seat, turn, m in maps if seat == "p2" and turn > fallen]
    assert p2_maps and not all(unfogged(m) for m in p2_maps)


# ============================================
# AC4: text mode
# ============================================


def run_text(monkeypatch, capsys, kinds, victim, raider_seat):
    orch = build(kinds, False, victim, raider_seat)
    asked = []

    def fake_input(prompt=""):
        found = re.search(r"\[Turn (\d+)\] \[(p\d)\]", prompt)
        if found:
            asked.append((found.group(2), int(found.group(1))))
            return "done"
        return ""

    monkeypatch.setattr(builtins, "input", fake_input)
    monkeypatch.setattr(game_cli, "MAX_TURNS", CAP)
    orch.run()
    return orch, capsys.readouterr().out, asked


def test_ac4_text_mode_prints_message_notice_and_remaining_turn_summaries(monkeypatch, capsys):
    orch, out, asked = run_text(
        monkeypatch,
        capsys,
        {"p1": "human", "p2": "human", "p3": "raider"},
        victim="p1",
        raider_seat="p3",
    )
    fallen = orch.game.eliminated["p1"]
    message = you_message(orch, "p3", fallen).search(out)
    assert message, out[-3000:]
    assert notice(orch, "p1", "p3", fallen).search(out), out[-3000:]
    # p1 is not asked again; p2 still is.
    assert all(turn <= fallen for seat, turn in asked if seat == "p1")
    assert any(seat == "p2" and turn > fallen for seat, turn in asked), asked
    # The remaining turns still print their summaries after the message.
    assert out[message.end() :].count("TURN COMPARISON") >= 2


def test_ac4_text_mode_single_human_still_sees_remaining_turns(monkeypatch, capsys):
    orch, out, asked = run_text(
        monkeypatch,
        capsys,
        {"p1": "human", "p2": "raider", "p3": "idle"},
        victim="p1",
        raider_seat="p2",
    )
    fallen = orch.game.eliminated["p1"]
    message = you_message(orch, "p2", fallen).search(out)
    assert message, out[-3000:]
    assert out.count("eliminated by") >= 1
    assert all(turn <= fallen for _, turn in asked)
    assert out[message.end() :].count("TURN COMPARISON") >= 2
    assert "RESULTS" in out or f"Turn cap ({CAP}) reached" in out


def test_ac4_text_mode_ai_elimination_notice_has_no_you_message(monkeypatch, capsys):
    """When an AI seat falls, humans get the one-line notice, not the 'You' message."""
    orch, out, _ = run_text(
        monkeypatch,
        capsys,
        {"p1": "human", "p2": "raider", "p3": "idle"},
        victim="p3",
        raider_seat="p2",
    )
    fallen = orch.game.eliminated["p3"]
    assert notice(orch, "p3", "p2", fallen).search(out), out[-3000:]
    assert "You have been eliminated" not in out
