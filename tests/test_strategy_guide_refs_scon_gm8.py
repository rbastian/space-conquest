"""Acceptance tests for scon-gm8: the retained guide points at deleted files.

Interface assumed by these tests
--------------------------------
docs/IMPLEMENTATION_GUIDE_STRATEGIC_REVISIONS.md must no longer name any of the
three files removed by scon-3r6.6, which stay removed. Deleting the guide or
editing those references out of it both satisfy this.

AC1 and AC2 are covered together by ``test_ac1_ac2_*``.
AC3 is the gate itself (``uv run ruff check && uv run pytest -q``).
"""

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
GUIDE = ROOT / "docs" / "IMPLEMENTATION_GUIDE_STRATEGIC_REVISIONS.md"


@pytest.mark.parametrize(
    "deleted_file",
    [
        "llm_strategy_guide.md",
        "llm_strategy_guide_REVISED.md",
        "llm_player_2_agent_spec.md",
    ],
)
def test_ac1_ac2_guide_does_not_direct_readers_to_deleted_file(deleted_file):
    guide = GUIDE.read_text(encoding="utf-8") if GUIDE.exists() else ""

    assert deleted_file not in guide
