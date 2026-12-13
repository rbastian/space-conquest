"""Acceptance tests for scon-3r6.4: prune src/analysis of agent-only logging.

Interface assumed by these tests
--------------------------------
None beyond the module and script names in the bead. Only
``src/analysis/decision_logger.py`` is deleted.

- AC2: "remain intact and importable" means each kept module imports and still
  provides its public class or function. Contents are not pinned.
- AC3: imports are read from the source, so a comment or string that mentions
  decision_logger is allowed.
- AC4: the existing strategic_metrics, game_analyzer and strategic_logger tests
  are run by the gate. The tests here add a run of scripts/analyze_game.py.
- AC5 is the gate itself (``uv run ruff check && uv run pytest -q``).
"""

import ast
import importlib
import subprocess
import sys
from pathlib import Path

import pytest

from src.analysis import StrategicLogger, calculate_strategic_metrics
from src.engine.map_generator import generate_map

ROOT = Path(__file__).resolve().parents[1]


def _imported_names(path):
    """Every dotted name a file imports (leading dots of relative imports dropped)."""
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=str(path))):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                yield f"{node.module}.{alias.name}" if node.module else alias.name


def test_ac1_decision_logger_module_is_deleted():
    assert not (ROOT / "src" / "analysis" / "decision_logger.py").exists()


@pytest.mark.parametrize(
    "module_name, public_name",
    [
        ("game_stage", "calculate_game_stage"),
        ("strategic_logger", "StrategicLogger"),
        ("game_analyzer", "GameAnalyzer"),
        ("game_analyzer", "analyze_multiple_games"),
        ("strategic_metrics", "calculate_strategic_metrics"),
        ("fleet_logger", "FleetLogger"),
    ],
)
def test_ac2_kept_module_is_importable(module_name, public_name):
    module = importlib.import_module(f"src.analysis.{module_name}")

    assert (ROOT / "src" / "analysis" / f"{module_name}.py").is_file()
    assert callable(getattr(module, public_name))


def test_ac3_nothing_in_src_or_tests_imports_decision_logger():
    offenders = [
        f"{path.relative_to(ROOT)}: {name}"
        for top in ("src", "tests")
        for path in (ROOT / top).rglob("*.py")
        for name in _imported_names(path)
        if {"decision_logger", "DecisionLogger"} & set(name.split("."))
    ]

    assert offenders == []


@pytest.fixture
def log_dir(tmp_path):
    """A directory holding one strategic log, written from a real generated map."""
    game = generate_map(seed=42)
    with StrategicLogger("scon3r64", output_dir=str(tmp_path)) as logger:
        logger.log_turn(calculate_strategic_metrics(game, "p2", game.turn))
    return tmp_path


def _analyze_game(*args):
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "analyze_game.py"), *args],
        capture_output=True,
        text=True,
        cwd=ROOT,
        timeout=60,
    )


def test_ac4_analyze_game_script_reports_on_a_single_game(log_dir):
    result = _analyze_game(str(log_dir / "game_scon3r64_strategic.jsonl"))

    assert result.returncode == 0, result.stderr
    assert "STRATEGIC GAMEPLAY ANALYSIS" in result.stdout
    assert "Game: scon3r64" in result.stdout


def test_ac4_analyze_game_script_summarizes_a_log_directory(log_dir):
    result = _analyze_game("--all", str(log_dir))

    assert result.returncode == 0, result.stderr
    assert "MULTI-GAME ANALYSIS SUMMARY" in result.stdout
    assert "Total Games Analyzed: 1" in result.stdout
