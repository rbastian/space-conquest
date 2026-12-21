"""scon-u88: claude:v1's prompt, tools and turn logic in a provider-neutral module.

Interface assumed by these tests
--------------------------------
New module `src/players/llm_v1_common.py`, which never imports `anthropic`:

- `SYSTEM_PROMPT: str` (the text claude:v1 sends today, unchanged).
- `FIND_ROUTE_SPEC`, `SIMULATE_COMBAT_SPEC`, `FINALIZE_TURN_SPEC`: neutral tool
  specs, each with the attributes `name: str`, `description: str` and
  `schema: dict` (the JSON schema). `TOOL_SPECS` holds the three in that order.
- `to_anthropic_tool(spec) -> dict`: `{"name", "description", "input_schema"}`.
- `to_openai_tool(spec) -> dict`: an OpenAI Responses function tool,
  `{"type": "function", "name", "description", "parameters"}` (flat, not nested
  under "function"; a "strict" key is allowed).
- `Intent`, `Plan`, `_parse_plan(raw_plan, turn) -> (Plan | None, errors)`,
  `_sanitize_orders(raw_orders, obs) -> list[Order]`, as in claude_v1 today.
- `_run_find_route(obs, payload) -> (result_text, is_error)` and
  `_run_simulate_combat(payload) -> (result_text, is_error)`, module functions.
- `build_user_message(obs, plan) -> str`: the per-turn user message for an
  already pruned `plan`.
- `prune_expired_intents(plan, current_turn) -> Plan`: a new Plan without the
  intents whose `expires_turn < current_turn`; the argument is not changed.

`src/players/claude_v1.py` imports these and keeps its public names: `Intent`,
`Plan`, `SYSTEM_PROMPT`, `SYSTEM_BLOCKS`, `FIND_ROUTE_TOOL`,
`SIMULATE_COMBAT_TOOL`, `FINALIZE_TURN_TOOL`, `TOOLS`, `DEFAULT_MAX_TOKENS`,
`MIN_TOOL_ROUNDS`, `MAX_TOOL_ROUNDS`, `ClaudeV1Player`.

`tests/fixtures/claude_v1_requests_scon_u88.json` holds the requests the player
sent BEFORE the refactor for the scenarios below. Do not regenerate it.

Criterion 4's "existing tests pass unchanged" and the full `uv run pytest` are the
gate itself.
"""

from __future__ import annotations

import ast
import copy
import importlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from src.players import claude_v1
from tests.test_claude_v1_scon_jsn_6 import (
    FakeClient,
    board,
    finalize,
    intent,
    move,
    plan_payload,
    reply,
    sent,
    use,
)

REPO = Path(__file__).resolve().parents[1]
MODULE_NAME = "src.players.llm_v1_common"
MODULE_PATH = REPO / "src" / "players" / "llm_v1_common.py"
CLAUDE_PATH = REPO / "src" / "players" / "claude_v1.py"
GOLDEN_PATH = REPO / "tests" / "fixtures" / "claude_v1_requests_scon_u88.json"


@pytest.fixture
def common() -> Any:
    return importlib.import_module(MODULE_NAME)


# --- Scenarios for criterion 3 --------------------------------------------------


def _tool_loop_replies() -> list[Any]:
    return [
        reply(
            use("find_route", {"from_star": "A", "to_star": "C"}, "t_route"),
            use("find_route", {"from_star": "A", "to_star": "NOPE"}, "t_route_bad"),
            use("simulate_combat", {"attacker_ships": 8, "defender_ships": 3}, "t_sim"),
            use("simulate_combat", {"attacker_ships": "8", "defender_ships": 3}, "t_sim_bad"),
            use("mystery", {}, "t_unknown"),
        ),
        finalize(move("A", "C", 99)),
        finalize(move("A", "B", 2)),
    ]


def _nudge_replies() -> list[Any]:
    return [
        reply({"type": "text", "text": "Thinking."}, stop="end_turn"),
        finalize(),
    ]


SCENARIOS = {"tool_loop": _tool_loop_replies, "nudge": _nudge_replies}


def _requests(scenario: str) -> list[dict[str, Any]]:
    """Every request claude:v1 sends for the fixed observation `board(turn=3)`."""
    client = FakeClient(*SCENARIOS[scenario]())
    player = claude_v1.ClaudeV1Player(client=client)
    player.plan = claude_v1.Plan(
        strategy="expand",
        threats=["opponent at C"],
        intents=[
            claude_v1.Intent(action="scout", expires_turn=2, reason="expired"),
            claude_v1.Intent(action="attack", expires_turn=3, reason="still live"),
        ],
        updated_turn=2,
    )
    player.get_orders(board(turn=3))
    return client.requests


# --- Criterion 1: one provider-neutral module -----------------------------------


def test_criterion_1_module_imports_without_anthropic():
    code = f"import sys; sys.modules['anthropic'] = None; import {MODULE_NAME}"
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=REPO, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr


def test_criterion_1_module_source_has_no_anthropic_import():
    imported: list[str] = []
    for node in ast.walk(ast.parse(MODULE_PATH.read_text())):
        if isinstance(node, ast.Import):
            imported += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            imported.append(node.module or "")
            imported += [alias.name for alias in node.names]
    assert not [name for name in imported if "anthropic" in name]


def test_criterion_1_prompt_is_the_one_claude_v1_sent(common):
    golden = json.loads(GOLDEN_PATH.read_text())
    assert common.SYSTEM_PROMPT == golden["tool_loop"][0]["system"][0]["text"]


def test_criterion_1_three_specs_convert_to_anthropic_tools(common):
    specs = [common.FIND_ROUTE_SPEC, common.SIMULATE_COMBAT_SPEC, common.FINALIZE_TURN_SPEC]
    assert list(common.TOOL_SPECS) == specs
    golden = json.loads(GOLDEN_PATH.read_text())["tool_loop"][0]["tools"]
    assert golden[-1].pop("cache_control") == {"type": "ephemeral"}
    assert [common.to_anthropic_tool(spec) for spec in specs] == golden


def test_criterion_1_three_specs_convert_to_openai_function_tools(common):
    golden = json.loads(GOLDEN_PATH.read_text())["tool_loop"][0]["tools"]
    for spec, expected in zip(common.TOOL_SPECS, golden, strict=True):
        tool = dict(common.to_openai_tool(spec))
        tool.pop("strict", None)
        assert tool == {
            "type": "function",
            "name": expected["name"],
            "description": expected["description"],
            "parameters": expected["input_schema"],
        }


def test_criterion_1_parse_plan_accepts_a_plan(common):
    raw = plan_payload("push", ["npc at C"], [intent("why", 5, "stage")])
    plan, errors = common._parse_plan(raw, 4)
    assert errors == []
    assert plan == common.Plan(
        strategy="push",
        threats=["npc at C"],
        intents=[common.Intent(action="stage", expires_turn=5, reason="why")],
        updated_turn=4,
    )


def test_criterion_1_parse_plan_reports_errors(common):
    assert common._parse_plan("nope", 4) == (
        None,
        ["ERROR: finalize_turn 'plan' must be an object."],
    )
    _, errors = common._parse_plan({"strategy": 1, "threats": "x", "intents": [{}]}, 4)
    assert errors == [
        "ERROR: plan.strategy must be a string.",
        "ERROR: plan.threats must be a list of strings.",
        "ERROR: plan.intents[0] requires string action, integer expires_turn, and string reason.",
    ]


def test_criterion_1_sanitize_orders_filters_clamps_and_merges(common):
    orders = common._sanitize_orders(
        [
            "junk",
            move("C", "A", 1),
            move("A", "A", 1),
            move("A", "B", 7),
            move("A", "B", 7),
            move("B", "C", 99),
        ],
        board(),
    )
    assert sent(orders) == [("A", "B", 10), ("B", "C", 5)]


def test_criterion_1_find_route_runner(common):
    text, is_error = common._run_find_route(board(), {"from_star": "A", "to_star": "B"})
    assert is_error is False
    assert json.loads(text)["hops"] == ["B"]

    text, is_error = common._run_find_route(board(), {"from_star": "A"})
    assert is_error is True
    assert json.loads(text) == {"error": "find_route requires string 'from_star' and 'to_star'."}

    text, is_error = common._run_find_route(board(), "junk")
    assert is_error is True
    assert json.loads(text) == {"error": "find_route input must be an object."}


def test_criterion_1_simulate_combat_runner(common):
    text, is_error = common._run_simulate_combat({"attacker_ships": 8, "defender_ships": 3})
    assert is_error is False
    assert json.loads(text)["winner"] == "attacker"
    assert json.loads(text)["attacker_survivors"] == 6

    text, is_error = common._run_simulate_combat({"attacker_ships": True, "defender_ships": 3})
    assert is_error is True
    assert "integer" in json.loads(text)["error"]


def test_criterion_1_user_message_builder_matches_claude_v1(common):
    golden = json.loads(GOLDEN_PATH.read_text())["tool_loop"][0]["messages"][0]["content"]
    plan = common.Plan(
        strategy="expand",
        threats=["opponent at C"],
        intents=[common.Intent(action="attack", expires_turn=3, reason="still live")],
        updated_turn=2,
    )
    assert common.build_user_message(board(turn=3), plan) == golden


def test_criterion_1_prune_expired_intents(common):
    old = common.Intent(action="scout", expires_turn=2, reason="old")
    live = common.Intent(action="attack", expires_turn=3, reason="live")
    plan = common.Plan(strategy="s", threats=["t"], intents=[old, live], updated_turn=2)
    before = copy.deepcopy(plan)

    pruned = common.prune_expired_intents(plan, 3)

    assert pruned == common.Plan(strategy="s", threats=["t"], intents=[live], updated_turn=2)
    assert plan == before


# --- Criterion 2: claude_v1 imports, and keeps no second copy -------------------


@pytest.mark.parametrize(
    "name", ["SYSTEM_PROMPT", "Intent", "Plan", "_parse_plan", "_sanitize_orders"]
)
def test_criterion_2_claude_v1_uses_the_shared_object(common, name):
    if hasattr(claude_v1, name):
        assert getattr(claude_v1, name) is getattr(common, name)
    else:
        assert name.startswith("_"), f"public name {name} is gone from claude_v1"


def test_criterion_2_claude_v1_defines_no_second_copy():
    tree = ast.parse(CLAUDE_PATH.read_text())
    defined = {
        node.name for node in ast.walk(tree) if isinstance(node, ast.ClassDef | ast.FunctionDef)
    }
    assert not defined & {"Intent", "Plan", "_parse_plan", "_sanitize_orders"}

    # What only the tool runners, message builder and intent pruning need.
    used = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    used |= {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    used |= {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }
    assert not used & {
        "find_safest_route",
        "simulate_combat",
        "compute_tactical_summary",
        "observation_to_dict",
        "expires_turn",
    }


def test_criterion_2_claude_v1_holds_no_prompt_or_schema_text():
    strings = [
        node.value
        for node in ast.walk(ast.parse(CLAUDE_PATH.read_text()))
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]
    for copied in (
        "You are playing Space Conquest",
        "Find the route with the highest hyperspace survival",
        "Simulate exact Space Conquest combat math",
        "Validate and submit fleet movement orders",
        "Origin star ID",
    ):
        assert not [s for s in strings if copied in s], copied


# --- Criterion 3: the Anthropic request is unchanged ----------------------------


@pytest.mark.parametrize("scenario", sorted(SCENARIOS))
def test_criterion_3_anthropic_requests_are_identical(scenario):
    golden = json.loads(GOLDEN_PATH.read_text())[scenario]
    actual = _requests(scenario)

    assert len(actual) == len(golden)
    for got, expected in zip(actual, golden, strict=True):
        for key in ("model", "system", "tools", "tool_choice", "max_tokens", "messages"):
            assert got[key] == expected[key], key
        # Byte for byte, key order included: prompt caching depends on it.
        assert json.dumps(got) == json.dumps(expected)


# --- Criterion 4: public names stay ---------------------------------------------


def test_criterion_4_claude_v1_keeps_its_public_names():
    for name in (
        "Intent",
        "Plan",
        "SYSTEM_PROMPT",
        "SYSTEM_BLOCKS",
        "FIND_ROUTE_TOOL",
        "SIMULATE_COMBAT_TOOL",
        "FINALIZE_TURN_TOOL",
        "TOOLS",
        "DEFAULT_MAX_TOKENS",
        "MIN_TOOL_ROUNDS",
        "MAX_TOOL_ROUNDS",
        "ClaudeV1Player",
    ):
        assert hasattr(claude_v1, name), name


# --- Criterion 5: lint and types ------------------------------------------------


@pytest.mark.parametrize("tool", ["ruff", "ty"])
def test_criterion_5_checks_pass_on_the_shared_module(tool):
    assert MODULE_PATH.is_file()
    result = subprocess.run(
        ["uv", "run", tool, "check", str(MODULE_PATH), str(CLAUDE_PATH)],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode == 0, result.stdout + result.stderr
