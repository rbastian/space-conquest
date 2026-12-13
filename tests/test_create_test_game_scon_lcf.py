"""Acceptance tests for scon-lcf: create_test_game.py names the deleted monitor_game.py.

Interface assumed by these tests
--------------------------------
``create_test_game.main()`` takes no arguments, saves the game through the
module-level name ``save_game`` and prints its instructions to stdout. The line
about monitor_game.py may be removed or replaced by one naming a script that
exists; either passes.

- AC2 is these tests: they fail without the fix.
- AC3 is the gate itself (``uv run ruff check && uv run pytest -q``).
"""

import re
from pathlib import Path

import pytest

import create_test_game

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def printed(monkeypatch, tmp_path, capsys):
    """What main() prints, with the save redirected away from the repo's state/."""
    save_game = create_test_game.save_game
    monkeypatch.setattr(
        create_test_game,
        "save_game",
        lambda game, filepath: save_game(game, str(tmp_path / Path(filepath).name)),
    )
    create_test_game.main()
    return capsys.readouterr().out


def test_ac1_output_does_not_mention_monitor_game(printed):
    assert "monitor_game" not in printed


def test_ac1_every_script_named_in_output_exists(printed):
    scripts = re.findall(r"[\w./-]+\.py\b", printed)
    missing = [script for script in scripts if not (ROOT / script).is_file()]

    assert missing == []
