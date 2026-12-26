"""Tests for scon-2vc: repository-wide Ruff formatting check.

Interface assumed by these tests:
- `uv run ruff format --check` (run from the repo root) exits 0 and
  reports no files that would be reformatted.
- The three named source files are individually format-clean.
"""

import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _format_check(*paths: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["uv", "run", "ruff", "format", "--check", *paths],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )


def test_criterion_1_repository_wide_format_check_passes():
    result = _format_check()
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    "path",
    [
        "src/interface/tui_app.py",
        "src/players/bots.py",
        "src/players/tactical.py",
    ],
)
def test_criterion_1_named_source_file_is_formatted(path):
    result = _format_check(path)
    assert result.returncode == 0, result.stdout + result.stderr
