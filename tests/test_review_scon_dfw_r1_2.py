"""Review scon-dfw r1 #2: ``uv run ty check`` fails on the merged epic.

AC11: "uv run pytest, uv run ruff check, uv run ruff format --check and uv run
ty check pass."  The planner's integration notes add that
tests/test_ty_check_scon_d8i.py "must pass" once all five beads are merged.
On 045c2d6 ty reports 5 errors in the scon-dfw contract/unit tests
(test_engine_scon_dfw.py:115, test_env_scon_dfw.py:36,
test_players_scon_dfw.py:120 and :145, test_engine_seats_scon_dfw_1.py:63).
"""

import shutil
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def test_ty_check_passes_after_merge():
    # Review repro files are excluded so they never affect the result.
    uv = shutil.which("uv")
    assert uv is not None
    proc = subprocess.run(
        [uv, "run", "ty", "check", "--exclude", "tests/test_review_*.py"],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert proc.returncode == 0, proc.stdout[-3000:] + proc.stderr[-1000:]
