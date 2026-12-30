"""Contract tests for the scon-hb2 runner piece: game.py (text mode, TUI, --pN-name
flags, save/load) and the arena run identities before turn 1 and show them
everywhere. Fake clients only; no network.

Builds on every other piece; see specs/identity_contract.md section 6.
"""

from __future__ import annotations

import builtins
import json
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import anthropic
import pytest

import game as game_cli
from game import ControllerAdapter, GameOrchestrator
from src.engine.map_generator import generate_map
from src.env import arena
from src.env.trajectory import load_trajectory
from src.interface.human_player import HumanPlayer
from src.players.claude_v1 import ClaudeV1Player
from src.players.gemini_v1 import GeminiV1Player
from src.players.registry import create_controller
from src.utils.naming import Identity, _surname
from src.utils.serialization import load_game, save_game
from tests import test_claude_v1_scon_jsn_6 as cl
from tests import test_gemini_v1_scon_h19 as ge
from tests import test_tui_single_app_scon_3r5 as tui

ROOT = Path(__file__).resolve().parents[2]
SEED = 42
NAME_TOOL = "choose_identity"


def claude_named(title: str, name: str):
    return cl.reply(cl.use(NAME_TOOL, {"title": title, "name": name}, "toolu_name"))


def gemini_named(title: str, name: str):
    return ge.reply(ge.call(NAME_TOOL, {"title": title, "name": name}, "call_name"))


def as_text(request: dict[str, Any]) -> str:
    return json.dumps(request, default=lambda obj: obj.model_dump(mode="json"))


def tool_names(request: dict[str, Any]) -> list[str]:
    if "tools" in request:  # Anthropic and OpenAI
        return [tool["name"] for tool in request["tools"]]
    return [decl.name for decl in ge.declarations(request)]  # Gemini


def is_naming(request: dict[str, Any]) -> bool:
    """The pre-game request offers choose_identity; turn requests never do."""
    return NAME_TOOL in tool_names(request)


def humans_answer(monkeypatch, *identities: tuple[str, str]):
    """Fake stdin: each Title/Name prompt pair takes the next identity; orders are 'done'."""
    queue = [part for pair in identities for part in pair]
    prompts: list[str] = []

    def fake_input(prompt=""):
        prompts.append(prompt)
        if prompt.startswith("Title") or prompt.startswith("Name"):
            return queue.pop(0)
        return "done"

    monkeypatch.setattr(builtins, "input", fake_input)
    return prompts


@pytest.fixture(autouse=True)
def short_games(monkeypatch):
    monkeypatch.setattr(game_cli, "MAX_TURNS", 2)
    for key in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(key, raising=False)


def three_seat(claude, gemini, path=None, **kwargs) -> GameOrchestrator:
    specs = {"p1": "human", "p2": "claude:v1", "p3": "gemini:v1"}
    return GameOrchestrator(
        generate_map(SEED, num_players=3),
        HumanPlayer("p1"),
        ControllerAdapter("p2", ClaudeV1Player(client=claude)),
        p3_controller=ControllerAdapter("p3", GeminiV1Player(client=gemini)),
        trajectory_path=path,
        controller_specs=specs,
        **kwargs,
    )


LABELS = {
    "p1": "Fleet Commander Rex (P1)",
    "p2": "Emperor Vale [Sonnet] (P2)",
    "p3": "Warlord Kade [Hydrogen] (P3)",
}


# --- AC1, AC2, AC8: text mode end to end ---------------------------------------------------


@pytest.fixture
def text_game(monkeypatch, capsys, tmp_path):
    claude = cl.FakeClient(claude_named("Emperor", "Vale"))
    gemini = ge.FakeGemini(gemini_named("Warlord", "Kade"))
    prompts = humans_answer(monkeypatch, ("Fleet Commander", "Rex"))
    path = tmp_path / "t.jsonl"
    final = three_seat(claude, gemini, path).run()
    out = capsys.readouterr().out
    return dict(game=final, out=out, claude=claude, gemini=gemini, path=path, prompts=prompts)


def test_identities_are_chosen_once_and_stored(text_game):
    assert text_game["game"].identities == {
        "p1": Identity("Fleet Commander", "Rex"),
        "p2": Identity("Emperor", "Vale"),
        "p3": Identity("Warlord", "Kade"),
    }
    assert text_game["prompts"].count("Title [Commander]: ") == 1
    for client in (text_game["claude"], text_game["gemini"]):
        naming = [r for r in client.requests if is_naming(r)]
        assert len(naming) == 1
        assert is_naming(client.requests[0])
        assert len(client.requests) > 1  # the turns followed


def test_naming_requests_do_not_see_other_picks(text_game):
    assert is_naming(text_game["claude"].requests[0])
    assert is_naming(text_game["gemini"].requests[0])
    claude_ask = as_text(text_game["claude"].requests[0])
    gemini_ask = as_text(text_game["gemini"].requests[0])
    for name in ("Rex", "Kade"):
        assert name not in claude_ask
    for name in ("Rex", "Vale"):
        assert name not in gemini_ask


def test_turn_prompts_carry_every_label(text_game):
    turn = as_text(text_game["claude"].requests[1])
    assert "You are Emperor Vale [Sonnet] (P2)." in turn
    assert LABELS["p1"] in turn and LABELS["p3"] in turn
    turn = as_text(text_game["gemini"].requests[1])
    assert "You are Warlord Kade [Hydrogen] (P3)." in turn


def test_text_screens_show_labels_including_the_final_screen(text_game):
    out = text_game["out"]
    for label in LABELS.values():
        assert label in out
    final = out.split("RESULTS")[-1]
    for label in LABELS.values():
        assert label in final
    assert "Admiral Sonnet" not in out and "Admiral Hydrogen" not in out


def test_match_start_records_identities(text_game):
    start = load_trajectory(text_game["path"])[0]
    assert start["display_names"] == LABELS
    ids = start["identities"]
    assert {seat: (r["title"], r["name"], r["label"]) for seat, r in ids.items()} == {
        "p1": ("Fleet Commander", "Rex", LABELS["p1"]),
        "p2": ("Emperor", "Vale", LABELS["p2"]),
        "p3": ("Warlord", "Kade", LABELS["p3"]),
    }
    assert "meta" not in ids["p1"]
    assert ids["p2"]["meta"]["calls"] == 1
    assert ids["p3"]["meta"]["calls"] == 1


# --- AC3: fallbacks, duplicates ------------------------------------------------------------


def test_failed_llm_pick_falls_back_and_the_game_starts(monkeypatch, capsys):
    claude = cl.FakeClient(anthropic.APITimeoutError(request=MagicMock()))
    gemini = ge.FakeGemini(gemini_named("", ""))
    humans_answer(monkeypatch, ("", ""))
    final = three_seat(claude, gemini).run()
    out = capsys.readouterr().out
    assert f"Admiral {_surname('p2', SEED)} [Sonnet] (P2)" in out
    assert f"Admiral {_surname('p3', SEED)} [Hydrogen] (P3)" in out
    assert "Commander (P1)" in out
    assert final.turn >= 2


def test_two_humans_pressing_enter_get_commander_and_commander_ii(monkeypatch, capsys):
    humans_answer(monkeypatch, ("", ""), ("", ""))
    runner = GameOrchestrator(
        generate_map(SEED),
        HumanPlayer("p1"),
        HumanPlayer("p2"),
        controller_specs={"p1": "human", "p2": "human"},
    )
    final = runner.run()
    assert final.identities == {"p1": Identity("Commander", ""), "p2": Identity("Commander", "II")}
    out = capsys.readouterr().out
    assert "Commander (P1)" in out and "Commander II (P2)" in out


# --- AC4: presets --------------------------------------------------------------------------


def test_presets_skip_prompt_and_request(monkeypatch):
    claude = cl.FakeClient()
    gemini = ge.FakeGemini(gemini_named("Regent", "Ashe"))
    prompts = humans_answer(monkeypatch)
    final = three_seat(
        claude, gemini, name_presets={"p1": "Emperor Rex", "p2": "Marshal Vale"}
    ).run()
    assert not any(p.startswith(("Title", "Name")) for p in prompts)
    assert not any(is_naming(r) for r in claude.requests)
    assert final.identities["p1"] == Identity("Emperor", "Rex")
    assert final.identities["p2"] == Identity("Marshal", "Vale")
    assert final.identities["p3"] == Identity("Regent", "Ashe")


def test_cli_name_flags_set_seats_and_are_saved(monkeypatch, tmp_path):
    save = tmp_path / "final.json"
    prompts = humans_answer(monkeypatch)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "game.py",
            "--p1=human",
            "--p2=bot:greedy",
            "--p1-name",
            "Emperor Vale",
            "--p2-name",
            "Emperor Bot",
            "--save",
            str(save),
        ],
    )
    game_cli.main()
    assert not any(p.startswith(("Title", "Name")) for p in prompts)
    assert load_game(str(save)).identities == {"p1": Identity("Emperor", "Vale")}


@pytest.mark.parametrize(
    "flags", [["--p3-name", "Emperor Vale"], ["--p3=bot:greedy", "--p4-name", "X"]]
)
def test_cli_name_flag_needs_its_seat(flags):
    done = subprocess.run(
        [sys.executable, str(ROOT / "game.py"), "--p1=bot:greedy", "--p2=bot:greedy", *flags],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 2


# --- AC5: bots -----------------------------------------------------------------------------


def test_bots_choose_nothing(monkeypatch, capsys):
    humans_answer(monkeypatch, ("Fleet Commander", "Rex"))
    runner = GameOrchestrator(
        generate_map(SEED, num_players=3),
        HumanPlayer("p1"),
        ControllerAdapter("p2", create_controller("bot:greedy", seed=SEED)),
        p3_controller=ControllerAdapter("p3", create_controller("bot:passive", seed=SEED)),
        controller_specs={"p1": "human", "p2": "bot:greedy", "p3": "bot:passive"},
    )
    final = runner.run()
    assert final.identities == {"p1": Identity("Fleet Commander", "Rex")}
    out = capsys.readouterr().out
    assert "Greedy Bot (P2)" in out and "Passive Bot (P3)" in out


# --- AC7: loaded games ---------------------------------------------------------------------


@pytest.mark.parametrize("saved", [{}, {"p1": Identity("Emperor", "Rex")}])
def test_loaded_game_keeps_saved_identities_and_asks_nothing(monkeypatch, capsys, tmp_path, saved):
    game = generate_map(SEED)
    game.identities = dict(saved)
    path = tmp_path / "s.json"
    save_game(game, str(path))
    claude = cl.FakeClient()
    prompts = humans_answer(monkeypatch)
    final = GameOrchestrator(
        load_game(str(path)),
        HumanPlayer("p1"),
        ControllerAdapter("p2", ClaudeV1Player(client=claude)),
        controller_specs={"p1": "human", "p2": "claude:v1"},
        choose_identities=False,
    ).run()
    assert final.identities == saved
    assert not any(p.startswith(("Title", "Name")) for p in prompts)
    assert not any(is_naming(r) for r in claude.requests)
    out = capsys.readouterr().out
    surname = _surname("p2", SEED)
    assert f"Admiral Sonnet {surname} (P2)" in out
    assert ("Emperor Rex (P1)" if saved else "Commander (P1)") in out


# --- arena ---------------------------------------------------------------------------------


def fake_factory(monkeypatch, clients: list):
    real = arena.create_controller

    def make(spec, seed=0):
        if spec.startswith("claude:v1"):
            client = cl.FakeClient(claude_named("Emperor", "Vale"))
            clients.append(client)
            return ClaudeV1Player(client=client)
        return real(spec, seed=seed)

    monkeypatch.setattr(arena, "create_controller", make)


def test_run_match_names_llm_seats_before_turn_1(monkeypatch, tmp_path):
    clients: list = []
    fake_factory(monkeypatch, clients)
    specs = {"p1": "claude:v1", "p2": "bot:greedy", "p3": "bot:passive"}
    arena.run_match(specs, seed=3, max_turns=2, trajectory_dir=tmp_path)
    (path,) = tmp_path.glob("*.jsonl")
    records = load_trajectory(path)
    start = records[0]
    assert start["identities"]["p1"]["label"] == "Emperor Vale [Sonnet] (P1)"
    assert set(start["identities"]) == {"p1"}
    assert start["display_names"]["p2"] == "Greedy Bot (P2)"
    step = next(r for r in records if r["type"] == "step" and r["player_id"] == "p1")
    assert step["obs"]["display_names"]["p1"] == "Emperor Vale [Sonnet] (P1)"
    (client,) = clients
    assert sum(is_naming(r) for r in client.requests) == 1
    assert is_naming(client.requests[0])


def test_two_seat_arena_names_llm_seats(monkeypatch, tmp_path):
    clients: list = []
    fake_factory(monkeypatch, clients)
    arena.run_arena(
        "claude:v1", "bot:greedy", seeds=[3], paired=False, max_turns=2, trajectory_dir=tmp_path
    )
    (path,) = tmp_path.glob("*.jsonl")
    start = load_trajectory(path)[0]
    assert start["display_names"]["p1"] == "Emperor Vale [Sonnet] (P1)"
    assert sum(is_naming(r) for r in clients[0].requests) == 1


# --- AC4: TUI end to end ------------------------------------------------------------------


def test_tui_asks_the_human_then_plays_with_the_label(monkeypatch):
    monkeypatch.setattr(game_cli, "MAX_TURNS", 1)
    claude = cl.FakeClient(claude_named("Emperor", "Vale"))
    runner = tui.orchestrator(p2=ClaudeV1Player(client=claude), specs=("human", "claude:v1"))

    async def script(ui):
        await ui.until(lambda: "Title [Commander]:" in ui.terminal(), "the title prompt")
        await ui.enter("Fleet Commander")
        await ui.until(lambda: "Name:" in ui.terminal(), "the name prompt")
        await ui.enter("Rex")
        await ui.until(
            lambda: "Turn 1 - Fleet Commander Rex (P1)" in ui.terminal(), "turn 1 with the label"
        )
        assert "Emperor Vale [Sonnet] (P2)" in ui.terminal()
        await ui.enter("done")
        await ui.press_to_exit()

    result = tui.play(monkeypatch, runner.run, script)
    assert result.game.identities["p1"] == Identity("Fleet Commander", "Rex")
    assert result.game.identities["p2"] == Identity("Emperor", "Vale")
