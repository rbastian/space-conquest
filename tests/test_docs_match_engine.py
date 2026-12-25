"""Acceptance tests for scon-qxx: docs that disagree with the engine.

Interface assumed by these tests
--------------------------------
The engine is the reference: the three documents below are corrected to match
it. Map generation and hyperspace risk do not change.

- QUICKSTART.md names the distance metric ("Chebyshev"), describes hyperspace
  loss as "n log n" scaling, and only tells the reader to run scripts that exist.
- specs/space_conquest_spec.md no longer promises how many stars are near a home
  star, anywhere it did so (section 3 and the constants table in section 14).
  The generator does not enforce any such count.
- The docstring of ``calculate_hyperspace_cumulative_risk`` keeps its examples
  in the form ``- <N> turn(s): [~]<percent>%``, including one for 4 turns. Each
  percentage is the function's result, rounded to the precision written.

AC1 and AC2 are covered together: every test here is named ``test_ac1_ac2_*``.
AC3 is the gate itself (``uv run ruff check && uv run pytest -q``).
"""

import inspect
import re
from pathlib import Path

import pytest

from src.utils.constants import calculate_hyperspace_cumulative_risk

ROOT = Path(__file__).resolve().parents[1]

RISK_EXAMPLE = re.compile(r"-\s*(\d+) turns?:\s*~?\s*(\d+(?:\.\d+)?)%")


def _read(relative_path):
    return (ROOT / relative_path).read_text(encoding="utf-8")


def test_ac1_ac2_quickstart_states_chebyshev_distance():
    guide = _read("QUICKSTART.md")

    assert "manhattan" not in guide.lower()
    assert "chebyshev" in guide.lower()


def test_ac1_ac2_quickstart_describes_n_log_n_hyperspace_loss():
    guide = _read("QUICKSTART.md")

    assert "n log n" in guide.lower()
    assert not re.search(r"2% (chance|per[- ](fleet|turn))|\bd50\b", guide, re.IGNORECASE)


def test_ac1_ac2_quickstart_does_not_mention_demo_script():
    assert "demo.py" not in _read("QUICKSTART.md")


def test_ac1_ac2_quickstart_only_runs_scripts_that_exist():
    scripts = re.findall(r"\bpython3? ([\w./-]+\.py)\b", _read("QUICKSTART.md"))

    assert "game.py" in scripts
    assert [s for s in scripts if not (ROOT / s).is_file()] == []


@pytest.mark.parametrize(
    "promise",
    [
        r"\b1\s*(-|–|to)\s*2 NPC stars",
        r"\b2\s*(-|–|to)\s*3 NPC (stars|targets)",
        r"\b3\s*(-|–|to)\s*4 (total )?stars",
        r"\b2\s*(-|–|to)\s*4 stars",
        r"at least (one|two|\d+) NPC stars?",
    ],
)
def test_ac1_ac2_spec_does_not_promise_stars_near_home(promise):
    spec = _read("specs/space_conquest_spec.md")

    assert "## 3. Star Placement" in spec
    assert not re.search(promise, spec, re.IGNORECASE)


def test_ac1_ac2_risk_docstring_examples_match_the_formula():
    docstring = inspect.getdoc(calculate_hyperspace_cumulative_risk)
    assert docstring is not None
    examples = RISK_EXAMPLE.findall(docstring)

    assert "4" in [turns for turns, _ in examples]

    wrong = []
    for turns, written in examples:
        decimals = len(written.partition(".")[2])
        actual = f"{calculate_hyperspace_cumulative_risk(int(turns)) * 100:.{decimals}f}"
        if written != actual:
            wrong.append(f"{turns} turns: docstring says {written}%, function gives {actual}%")

    assert wrong == []


# --- scon-dj2: spec section 6 lists phases in the engine's order ---------------

ENGINE_PHASE_ORDER = [
    "orders",
    "movement",
    "combat",
    "rebellions",
    "victory",
    "turn_counter",
    "production",
]

_PHASE_HEADING = re.compile(r"^###\s+Phase\s+(\d+)\s+[–-]\s+(.+)$", re.MULTILINE)


def _spec_section_6():
    spec = _read("specs/space_conquest_spec.md")
    start = spec.index("## 6. Turn Structure")
    end = spec.index("\n## 7.", start)
    return spec[start:end]


def _phase_key(title):
    t = title.lower()
    for needle, key in (
        ("order", "orders"),
        ("movement", "movement"),
        ("combat", "combat"),
        ("rebellion", "rebellions"),
        ("victory", "victory"),
        ("turn counter", "turn_counter"),
        ("production", "production"),
    ):
        if needle in t:
            return key
    return t


def test_spec_section_6_phase_order_matches_engine():
    headings = _PHASE_HEADING.findall(_spec_section_6())
    numbers = [int(n) for n, _ in headings]
    assert numbers == list(range(1, len(numbers) + 1))
    assert [_phase_key(title) for _, title in headings] == ENGINE_PHASE_ORDER


def test_engine_runs_phases_in_the_documented_order():
    import src.engine.turn_executor as te
    import src.env.game_env as ge

    pre = inspect.getsource(te.TurnExecutor.execute_pre_turn_logic)
    calls = [
        "_move_fleets",
        "_resolve_combat",
        "_process_rebellions",
        "_check_victory",
        "game.turn += 1",
    ]
    positions = [pre.index(c) for c in calls]
    assert positions == sorted(positions)

    step = inspect.getsource(ge.GameEnv.step)
    order = [
        step.index("execute_phase_orders"),
        step.index("execute_pre_turn_logic"),
        step.index("execute_phase_production"),
    ]
    assert order == sorted(order)


def test_spec_states_rebelled_star_does_not_produce():
    section = _spec_section_6().lower()
    assert "rebelled" in section and "produces nothing" in section
