"""Acceptance tests for scon-3r6.1: delete src/agent and everything only it used.

Interface assumed by these tests
--------------------------------
None beyond the repository layout named in the bead.

- AC1: "src/agent/ does not exist" means no file is left under it. Leftover
  ``__pycache__`` directories are ignored: git does not remove them, so they stay
  in any checkout that has run the old code.
- AC3: the ported distance cases live in tests/test_distance.py.
- AC5: monitor_live.py and watch_game.py are checked for being present and
  valid Python. Their contents are not pinned, so later beads can edit them.
- AC6 is the gate itself (``uv run ruff check && uv run pytest -q``).
"""

import ast
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

DELETED_FILES = [
    "tests/test_agent.py",
    "tests/test_langgraph_player.py",
    "tests/test_react_player.py",
    "tests/test_message_helpers.py",
    "tests/test_prompts_json.py",
    "tests/test_response_models.py",
    "tests/test_calculate_distance.py",
    "examples/python_react_agent_example.py",
    "examples/strategic_logging_example.py",
    "scripts/test_strategic_tracking.py",
    "monitor_game.py",
]


def _python_files():
    for directory, subdirs, files in os.walk(ROOT):
        subdirs[:] = [
            d for d in subdirs if not d.startswith(".") and d not in {"__pycache__", "node_modules"}
        ]
        for name in files:
            if name.endswith(".py"):
                yield Path(directory) / name


def _imported_modules(path):
    """Absolute names of everything a file imports, with relative imports resolved."""
    package = path.relative_to(ROOT).parent.parts
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=str(path))):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name
        elif isinstance(node, ast.ImportFrom):
            base = list(package[: len(package) - node.level + 1]) if node.level else []
            if node.module:
                base.append(node.module)
            for alias in node.names:
                yield ".".join([*base, alias.name])


def _agent_imports(path):
    return [m for m in _imported_modules(path) if m == "src.agent" or m.startswith("src.agent.")]


def test_ac1_src_agent_directory_is_gone():
    left = [
        str(p.relative_to(ROOT))
        for p in (ROOT / "src" / "agent").rglob("*")
        if p.is_file() and "__pycache__" not in p.parts
    ]

    assert left == []


@pytest.mark.parametrize("relative_path", DELETED_FILES)
def test_ac2_agent_only_file_is_deleted(relative_path):
    assert not (ROOT / relative_path).exists()


def test_ac3_strategic_logger_tests_have_no_langgraph_player_or_agent_imports():
    path = ROOT / "tests" / "test_strategic_logger.py"

    assert "LangGraphPlayer" not in path.read_text(encoding="utf-8")
    assert _agent_imports(path) == []


def test_ac3_strategic_logger_keeps_its_logger_tests():
    tree = ast.parse((ROOT / "tests" / "test_strategic_logger.py").read_text(encoding="utf-8"))
    names = {node.name for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)}

    assert {
        "test_create_logger",
        "test_log_turn",
        "test_log_multiple_turns",
        "test_jsonl_format",
        "test_append_mode",
        "test_context_manager",
        "test_close_multiple_times",
        "test_invalid_metrics",
        "test_default_output_dir",
    } <= names


def test_ac4_no_python_file_imports_src_agent():
    offenders = {
        str(path.relative_to(ROOT)): found
        for path in _python_files()
        if (found := _agent_imports(path))
    }

    assert offenders == {}


@pytest.mark.parametrize("relative_path", ["monitor_live.py", "watch_game.py"])
def test_ac5_supported_tool_is_kept(relative_path):
    path = ROOT / relative_path

    assert path.is_file()
    compile(path.read_text(encoding="utf-8"), str(path), "exec")
