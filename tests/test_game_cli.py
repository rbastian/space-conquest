"""Acceptance tests for scon-3r6.2: game.py drops LLM modes and agent CLI flags.

Interface assumed by these tests
--------------------------------
- game.py keeps ``main()``, which reads ``sys.argv``.
- The class the bead calls ``GameRunner`` is the existing ``GameOrchestrator``.
  It keeps that name, its ``(game, p1, p2, use_tui=...)`` constructor, its
  ``players`` dict keyed "p1"/"p2", and ``run()`` returning the final game.
- Text mode seats two ``HumanPlayer``. ``--tui`` keeps seating two
  ``TUIPlayer`` (the human controller for the TUI), as it does today.

Criterion 6 (ruff and pytest pass) is the gate itself and has no test here.
"""

import ast
import re
import subprocess
import sys
from pathlib import Path

import pytest

import game as game_cli
from src.engine.map_generator import generate_map
from src.interface.human_player import HumanPlayer
from src.interface.tui_player import TUIPlayer
from src.utils.serialization import load_game, save_game

ROOT = Path(__file__).resolve().parent.parent
GAME_PY = ROOT / "game.py"

KEPT_FLAGS = {
    "--help",
    "--mode",
    "--tui",
    "--seed",
    "--load",
    "--save",
    "--p1",
    "--p2",
    "--p3",
    "--p4",
    "--p1-name",
    "--p2-name",
    "--p3-name",
    "--p4-name",
    "--home-placement",
    "--log-trajectory",
}

REMOVED_FLAGS = [
    "--provider",
    "--model",
    "--api-base",
    "--reasoning-effort",
    "--debug",
    "--log-decisions",
    "--agent",
    "--p1-agent",
    "--p2-agent",
    "--p1-model",
    "--p2-model",
]

FORBIDDEN_REFERENCES = [
    "src.agent",
    "create_llm_for_agent",
    "hvl",
    "lvl",
    "bedrock",
    "openai",
    "anthropic",
    "ollama",
    "LLMFactory",
    "GraphReactPlayer",
    "LangGraphPlayer",
    "PythonReactAgent",
    "ReactPlayer",
    "get_system_prompt",
    "get_python_react_system_prompt",
    "create_react_tools",
    "create_python_react_tools",
    "create_langgraph_tools",
    # Design: the model ID extraction and the AI-vs-AI branch go too.
    "p2_model_id",
    "AI vs AI",
]


@pytest.fixture
def started(monkeypatch):
    """Stub the turn loop and collect every orchestrator that main() starts."""
    runners = []

    def fake_run(self):
        runners.append(self)
        return self.game

    monkeypatch.setattr(game_cli.GameOrchestrator, "run", fake_run)
    return runners


def run_main(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["game.py", *args])
    game_cli.main()


def help_text():
    result = subprocess.run(
        [sys.executable, str(GAME_PY), "--help"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


# --- Criterion 1: no agent / LLM references in game.py ---


@pytest.mark.parametrize("reference", FORBIDDEN_REFERENCES)
def test_criterion_1_game_py_has_no_reference_to(reference):
    source = GAME_PY.read_text(encoding="utf-8")
    assert reference.lower() not in source.lower()


def test_criterion_1_game_py_has_no_agent_imports():
    imported = []
    for node in ast.walk(ast.parse(GAME_PY.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            imported += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            imported += [f"{node.module}.{alias.name}" for alias in node.names]

    assert [name for name in imported if "agent" in name.split(".")] == []


def test_criterion_1_importing_game_loads_no_agent_module():
    code = (
        "import sys, game; "
        "print([m for m in sys.modules if m == 'src.agent' or m.startswith('src.agent.')])"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "[]"


# --- Criterion 2: --help output ---


def test_criterion_2_help_offers_only_hvh_mode():
    text = help_text()
    assert "--mode {hvh}" in text
    assert "hvl" not in text
    assert "lvl" not in text


def test_criterion_2_help_lists_exactly_the_kept_flags():
    flags = set(re.findall(r"(?<![\w-])--[a-z][a-z0-9-]*", help_text()))
    assert flags == KEPT_FLAGS


@pytest.mark.parametrize("flag", REMOVED_FLAGS)
def test_criterion_2_help_does_not_list(flag):
    assert not re.search(rf"(?<![\w-]){flag}(?![\w-])", help_text())


@pytest.mark.parametrize("provider", ["bedrock", "openai", "anthropic", "ollama", "llm"])
def test_criterion_2_help_has_no_llm_examples(provider):
    assert provider not in help_text().lower()


# --- Criterion 3: removed flags are argparse errors ---


@pytest.mark.parametrize(
    "args",
    [
        ["--mode", "hvl"],
        ["--mode", "lvl"],
        ["--provider", "bedrock"],
        ["--model", "haiku"],
        ["--api-base", "http://localhost:11434"],
        ["--reasoning-effort", "low"],
        ["--debug"],
        ["--log-decisions"],
        ["--agent", "langgraph"],
        ["--p1-agent", "react"],
        ["--p2-agent", "graph-react"],
        ["--p1-model", "haiku"],
        ["--p2-model", "sonnet"],
    ],
    ids=" ".join,
)
def test_criterion_3_removed_flag_is_an_argparse_error(args, monkeypatch, capsys, started):
    with pytest.raises(SystemExit) as exit_info:
        run_main(monkeypatch, *args)

    assert exit_info.value.code == 2
    stderr = capsys.readouterr().err
    assert "usage:" in stderr
    assert "error:" in stderr
    assert args[0] in stderr
    assert started == []


# --- Criterion 4: hvh and --tui seat two human controllers ---


def test_criterion_4_text_mode_seats_two_human_players(monkeypatch, started):
    run_main(monkeypatch, "--mode", "hvh", "--seed", "42")

    (runner,) = started
    assert type(runner.players["p1"]) is HumanPlayer
    assert type(runner.players["p2"]) is HumanPlayer
    assert [runner.players[p].player_id for p in ("p1", "p2")] == ["p1", "p2"]
    assert runner.use_tui is False
    assert runner.game.seed == 42


def test_criterion_4_tui_mode_seats_two_tui_players(monkeypatch, started):
    run_main(monkeypatch, "--tui")

    (runner,) = started
    assert type(runner.players["p1"]) is TUIPlayer
    assert type(runner.players["p2"]) is TUIPlayer
    assert [runner.players[p].player_id for p in ("p1", "p2")] == ["p1", "p2"]
    assert runner.use_tui is True


# --- Criterion 5: supported flags still work ---


def test_criterion_5_no_arguments_defaults_to_hvh(monkeypatch, started):
    run_main(monkeypatch)

    (runner,) = started
    assert type(runner.players["p1"]) is HumanPlayer
    assert type(runner.players["p2"]) is HumanPlayer
    assert runner.game.seed == 42


def test_criterion_5_seed_selects_the_map(monkeypatch, started):
    run_main(monkeypatch, "--seed", "7")

    (runner,) = started
    assert runner.game.seed == 7


def test_criterion_5_load_reads_the_saved_game(monkeypatch, started, tmp_path):
    saved = tmp_path / "saved.json"
    original = generate_map(123)
    original.turn = 5
    save_game(original, str(saved))

    run_main(monkeypatch, "--load", str(saved))

    (runner,) = started
    assert runner.game.seed == 123
    assert runner.game.turn == 5


def test_criterion_5_save_writes_the_final_game(monkeypatch, started, tmp_path):
    out = tmp_path / "out.json"

    run_main(monkeypatch, "--seed", "7", "--save", str(out))

    assert load_game(str(out)).seed == 7
