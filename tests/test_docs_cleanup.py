"""Acceptance tests for scon-3r6.6: remove agent docs and tooling, sync the spec.

AC5 (markdown/doc files only) is a limit on the diff, not something a test can
see. AC6 is the gate itself (``uv run ruff check && uv run pytest -q``).
"""

import re
from pathlib import Path

import pytest

from src.utils.constants import NUM_STARS, calculate_hyperspace_cumulative_risk

ROOT = Path(__file__).resolve().parents[1]

DELETED_PATTERNS = [
    "docs/GRAPH_REACT_PLAYER*",
    "docs/LANGGRAPH_ARCHITECTURE*",
    "docs/LLM_*",
    "docs/PROMPT_IMPROVEMENTS*",
    "docs/PYTHON_REACT_AGENT*",
    "docs/QUICKSTART_LLM*",
    "docs/THE_NEXUS_GAMBIT*",
    "docs/llm_strategy_guide*",
    "specs/llm_*",
    "PROMPT_CHANGELOG.md",
    ".claude/agents/langchain-agent-architect.md",
]

REMOVED_FROM_GUIDES = [
    r"LLM",
    r"--provider",
    r"--agent",
    r"--model",
    r"--api-base",
    r"--debug",
    r"\bhvl\b",
    r"\blvl\b",
    r"Bedrock",
    r"OpenAI",
    r"Anthropic",
    r"Ollama",
    r"boto3",
    r"\bAI\b",
]


def _read(relative_path):
    return (ROOT / relative_path).read_text(encoding="utf-8")


@pytest.mark.parametrize("pattern", DELETED_PATTERNS)
def test_ac1_agent_docs_are_deleted(pattern):
    assert [str(p.relative_to(ROOT)) for p in ROOT.glob(pattern)] == []


@pytest.mark.parametrize("guide", ["README.md", "QUICKSTART.md"])
def test_ac2_guide_has_no_llm_instructions(guide):
    text = _read(guide)

    assert [p for p in REMOVED_FROM_GUIDES if re.search(p, text)] == []


def test_ac3_claude_md_has_no_langchain_delegation_rule():
    assert "langchain" not in _read("CLAUDE.md").lower()


def test_ac4_spec_states_the_star_count():
    spec = _read("specs/space_conquest_spec.md")

    assert f"| NUM_STARS | {NUM_STARS} |" in spec
    assert f"Total stars: **{NUM_STARS}**" in spec
    assert f"{NUM_STARS - 2} NPC stars" in spec
    assert not re.search(r"\b14 NPC|\b16 stars", spec)


def test_ac4_spec_describes_n_log_n_hyperspace_loss():
    spec = _read("specs/space_conquest_spec.md")

    assert "n log n" in spec
    assert "log2(distance)" in spec
    assert "2% chance" not in spec
    assert "d50" not in spec


@pytest.mark.parametrize("distance", [1, 2, 3, 5, 8, 11])
def test_ac4_spec_risk_examples_match_the_engine(distance):
    risk = calculate_hyperspace_cumulative_risk(distance)

    assert f"- Distance {distance}: {risk:.2%}" in _read("specs/space_conquest_spec.md")
