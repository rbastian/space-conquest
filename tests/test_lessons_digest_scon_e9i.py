"""scon-e9i: deterministic trajectory digest (src/learn/digest.py).

The expected lines are computed here from real arena trajectories, following the line
formats in the ``src.learn.digest`` module docstring. Fixtures: ``bot:greedy`` mirror
on seed 3 (a decided game with combats, hyperspace losses and rebellions) and a
``bot:passive`` mirror that runs to the 150-turn cap. No model is called.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from src.env.arena import run_arena
from src.env.trajectory import load_trajectory
from src.learn.digest import (
    MAX_DIGEST_CHARS,
    MAX_PLAN_LINE_CHARS,
    build_digest,
    is_complete,
    star_names,
)
from src.players import registry
from src.players.bots import PassiveBot

Records = list[dict[str, Any]]


def arena_records(tmp: Path, spec_a: str, spec_b: str, seed: int, max_turns: int) -> Records:
    run_arena(spec_a, spec_b, seeds=[seed], paired=False, max_turns=max_turns, trajectory_dir=tmp)
    (path,) = tmp.iterdir()
    return load_trajectory(path)


@pytest.fixture(scope="module")
def greedy(tmp_path_factory) -> Records:
    return arena_records(tmp_path_factory.mktemp("greedy"), "bot:greedy", "bot:greedy", 3, 150)


@pytest.fixture(scope="module")
def passive(tmp_path_factory) -> Records:
    return arena_records(tmp_path_factory.mktemp("passive"), "bot:passive", "bot:passive", 5, 150)


def of_type(records: Records, kind: str) -> Records:
    return [r for r in records if r["type"] == kind]


def lines_of(records: Records) -> list[str]:
    return build_digest(records).splitlines()


def has_line(lines: list[str], expected: str) -> bool:
    """A line equal to ``expected`` or continuing it after a space or comma."""
    return any(
        line == expected or line.startswith(expected + " ") or line.startswith(expected + ",")
        for line in lines
    )


def homes(records: Records) -> dict[str, str]:
    return {s["player_id"]: s["obs"]["home_star"] for s in of_type(records, "step")}


def names_by_id(records: Records) -> dict[str, str]:
    return {star["id"]: star["name"] for star in of_type(records, "ground_truth")[0]["stars"]}


def distinct_events(records: Records, field: str, key: Callable[[dict], tuple]) -> dict:
    seen: dict[tuple, tuple[int, dict]] = {}
    for step in of_type(records, "step"):
        for event in step["obs"][field]:
            seen.setdefault((step["turn"], *key(event)), (step["turn"], event))
    return seen


# --- Completeness ------------------------------------------------------------------


def test_complete_and_incomplete_records(greedy):
    assert is_complete(greedy)
    assert not is_complete([r for r in greedy if r["type"] != "match_end"])
    assert not is_complete([r for r in greedy if r["type"] != "match_start"])
    assert not is_complete([])


def test_incomplete_records_are_a_value_error(greedy):
    with pytest.raises(ValueError):
        build_digest([r for r in greedy if r["type"] != "match_end"])


def test_digest_is_deterministic(greedy):
    assert build_digest(greedy) == build_digest([dict(r) for r in greedy])


# --- Fixture sanity: the greedy game exercises every event kind ----------------------


def test_fixture_has_every_event_kind(greedy):
    steps = of_type(greedy, "step")
    for field in ("combats_last_turn", "hyperspace_losses_last_turn", "rebellions_last_turn"):
        assert any(step["obs"][field] for step in steps), field
    assert of_type(greedy, "match_end")[0]["winner"] in ("p1", "p2")


# --- Seats, homes, totals ----------------------------------------------------------


def test_seats_line(greedy, passive):
    assert "Seats: p1=bot:greedy p2=bot:greedy" in lines_of(greedy)
    assert "Seats: p1=bot:passive p2=bot:passive" in lines_of(passive)


def test_homes_line(greedy):
    home, name = homes(greedy), names_by_id(greedy)
    expected = f"Homes: p1={home['p1']} ({name[home['p1']]}) p2={home['p2']} ({name[home['p2']]})"
    assert has_line(lines_of(greedy), expected)


def expected_totals(records: Records) -> dict[int, str]:
    home = homes(records)
    by_turn: dict[int, str] = {}
    for gt in of_type(records, "ground_truth"):
        parts = []
        for pid in ("p1", "p2"):
            stars = sum(1 for s in gt["stars"] if s["owner"] == pid)
            ships = sum(s["stationed_ships"].get(pid, 0) for s in gt["stars"])
            ships += sum(f["ships"] for f in gt["fleets"] if f["owner"] == pid)
            at_home = next(s for s in gt["stars"] if s["id"] == home[pid])
            parts.append(
                f"{pid} stars={stars} ships={ships} home={at_home['stationed_ships'].get(pid, 0)}"
            )
        by_turn[gt["turn"]] = f"T{gt['turn']} {parts[0]} | {parts[1]}"
    return by_turn


@pytest.mark.parametrize("fixture", ["greedy", "passive"])
def test_one_totals_line_per_ground_truth_turn(request, fixture):
    records = request.getfixturevalue(fixture)
    lines = lines_of(records)
    expected = expected_totals(records)
    assert len(expected) >= 20
    for line in expected.values():
        assert has_line(lines, line), line
    totals = [line for line in lines if re.match(r"^T\d+ p1 stars=", line)]
    assert len(totals) == len(expected)


# --- Events ------------------------------------------------------------------------


def test_every_distinct_combat_once(greedy):
    combats = distinct_events(
        greedy,
        "combats_last_turn",
        lambda c: (
            c["star_id"],
            c["attacker"],
            c["defender"],
            c["attacker_ships"],
            c["defender_ships"],
        ),
    )
    lines = lines_of(greedy)
    for turn, c in combats.values():
        prefix = f"T{turn} combat at {c['star_id']} ({c['star_name']}): "
        body = f"{c['attacker']} {c['attacker_ships']} vs {c['defender']} {c['defender_ships']}"
        assert has_line(lines, prefix + body), prefix + body
    assert len([line for line in lines if re.match(r"^T\d+ combat at ", line)]) == len(combats)


def test_every_distinct_hyperspace_loss_once(greedy):
    losses = distinct_events(greedy, "hyperspace_losses_last_turn", lambda h: (h["fleet_id"],))
    lines = lines_of(greedy)
    for turn, h in losses.values():
        expected = f"T{turn} hyperspace loss: {h['owner']} lost {h['ships']} ships"
        assert has_line(lines, expected), expected
    count = len([line for line in lines if re.match(r"^T\d+ hyperspace loss: ", line)])
    assert count == len(losses)


def test_every_distinct_rebellion_once(greedy):
    rebellions = distinct_events(greedy, "rebellions_last_turn", lambda r: (r["star"],))
    lines = lines_of(greedy)
    for turn, r in rebellions.values():
        prefix = f"T{turn} rebellion at {r['star']} ({r['star_name']}): "
        matching = [line for line in lines if line.startswith(prefix)]
        assert len(matching) == 1, prefix
        assert str(r["outcome"]) in matching[0]
    count = len([line for line in lines if re.match(r"^T\d+ rebellion at ", line)])
    assert count == len(rebellions)


# --- Outcome -----------------------------------------------------------------------


def test_decided_line_names_winner_turn_and_loser_home(greedy):
    end = of_type(greedy, "match_end")[0]
    loser = "p2" if end["winner"] == "p1" else "p1"
    decided = [line for line in lines_of(greedy) if line.startswith("Decided: ")]
    assert len(decided) == 1
    assert decided[0].startswith(
        f"Decided: winner={end['winner']} turn={end['turns']} truncated=false"
    )
    assert f"loser_home={homes(greedy)[loser]}" in decided[0]


def test_decided_line_of_a_truncated_game(passive):
    end = of_type(passive, "match_end")[0]
    assert end["truncated"] and end["winner"] is None
    decided = [line for line in lines_of(passive) if line.startswith("Decided: ")]
    assert decided == [f"Decided: winner=none turn={end['turns']} truncated=true"] or (
        len(decided) == 1
        and decided[0].startswith(f"Decided: winner=none turn={end['turns']} truncated=true")
        and "loser_home" not in decided[0]
    )


@pytest.mark.parametrize("fixture", ["greedy", "passive"])
def test_final_stats_lines(request, fixture):
    records = request.getfixturevalue(fixture)
    stats = of_type(records, "match_end")[0]["final_stats"]
    lines = lines_of(records)
    assert stats
    for key, value in stats.items():
        assert has_line(lines, f"Final stats {key}: p1={value['p1']} p2={value['p2']}"), key


def test_star_names_are_every_name_on_the_map(greedy):
    assert star_names(greedy) == set(names_by_id(greedy).values())
    assert len(star_names(greedy)) == 18


# --- Plans and size ----------------------------------------------------------------


class _Planner(PassiveBot):
    """Passive bot that reports a v1-style plan in its turn meta."""

    def __init__(self, strategy_for: Callable[[int], str]) -> None:
        super().__init__()
        self._strategy_for = strategy_for
        self._turn = 0

    def get_orders(self, obs):
        self._turn = obs.turn
        return super().get_orders(obs)

    def last_turn_meta(self) -> dict[str, Any]:
        return {
            "plan": {
                "strategy": self._strategy_for(self._turn),
                "threats": ["enemy stack near home"],
                "intents": [{"action": "hold", "expires_turn": self._turn + 3, "reason": "wait"}],
                "updated_turn": self._turn,
            },
            "input_tokens": 1,
        }


def register_planner(monkeypatch, strategy_for: Callable[[int], str]) -> None:
    monkeypatch.setitem(
        registry._REGISTRY, "test:planner", lambda _spec, _seed: _Planner(strategy_for)
    )


def test_plan_lines_appear_when_the_strategy_changes(monkeypatch, tmp_path):
    register_planner(monkeypatch, lambda turn: "Hold and grow." if turn < 5 else "Attack now.")
    records = arena_records(tmp_path, "test:planner", "bot:passive", 3, 9)
    p1_steps = [s for s in of_type(records, "step") if s["player_id"] == "p1"]
    first = p1_steps[0]["turn"]
    change = next(s["turn"] for s in p1_steps if s["meta"]["plan"]["strategy"] == "Attack now.")
    lines = lines_of(records)
    assert "Seats: p1=test:planner p2=bot:passive" in lines
    plan_lines = [line for line in lines if re.match(r"^T\d+ p1 plan: ", line)]
    assert len(plan_lines) == 2
    assert plan_lines[0].startswith(f"T{first} p1 plan: Hold and grow.")
    assert plan_lines[1].startswith(f"T{change} p1 plan: Attack now.")
    assert not [line for line in lines if re.match(r"^T\d+ p2 plan", line)]


def test_huge_plans_every_turn_stay_under_the_cap(monkeypatch, tmp_path):
    register_planner(monkeypatch, lambda turn: f"Turn {turn} essay. " + "blah " * 400)
    records = arena_records(tmp_path, "test:planner", "test:planner", 4, 150)
    assert of_type(records, "match_end")[0]["turns"] == 150
    text = build_digest(records)
    assert len(text) <= MAX_DIGEST_CHARS
    lines = text.splitlines()
    assert any(line.startswith("Seats: ") for line in lines)
    assert any(line.startswith("Homes: ") for line in lines)
    assert any(line.startswith("Decided: ") for line in lines)
    assert any(line.startswith("Final stats ") for line in lines)
    plan_lines = [line for line in lines if re.match(r"^T\d+ p[12] plan: ", line)]
    assert plan_lines
    assert all(len(line) <= MAX_PLAN_LINE_CHARS for line in plan_lines)


def test_a_150_turn_game_without_plans_keeps_every_totals_line(passive):
    text = build_digest(passive)
    assert len(text) <= MAX_DIGEST_CHARS
    assert len(re.findall(r"^T\d+ p1 stars=", text, flags=re.MULTILINE)) == len(
        expected_totals(passive)
    )


# --- Other writers and thinning ----------------------------------------------------


def test_steps_without_meta_or_plan_are_accepted(greedy):
    records = [dict(r) for r in greedy]
    steps = of_type(records, "step")
    for i, step in enumerate(steps):
        if i % 3 == 0:
            step.pop("meta")
        else:
            step["meta"] = None if i % 3 == 1 else {"input_tokens": 1}
    assert not re.search(r"^T\d+ p[12] plan", build_digest(records), flags=re.MULTILINE)


def test_a_game_that_was_already_over_has_no_steps(greedy):
    records = [r for r in greedy if r["type"] in ("match_start", "match_end")]
    lines = lines_of(records)
    assert "Homes: p1=? p2=?" in lines
    assert any(line.startswith("Decided: ") for line in lines)


def test_thinning_keeps_every_home_combat(greedy):
    home = homes(greedy)["p1"]
    template = of_type(greedy, "step")[0]
    fight = {
        "star_name": "Home",
        "attacker": "p2",
        "defender": "p1",
        "defender_ships": 1,
        "winner": "defender",
        "attacker_survivors": 0,
        "defender_survivors": 1,
    }
    extra = []
    for turn in range(1000, 1200):
        combats = [{**fight, "star_id": home, "attacker_ships": 1}]
        combats += [{**fight, "star_id": "Z", "attacker_ships": n} for n in range(5)]
        obs = {**template["obs"], "combats_last_turn": combats}
        extra.append({**template, "turn": turn, "obs": obs})
    text = build_digest([*greedy[:-1], *extra, greedy[-1]])
    assert len(text) <= MAX_DIGEST_CHARS
    at_home = re.findall(rf"^T1[01]\d\d combat at {home} ", text, flags=re.MULTILINE)
    assert len(at_home) == 200
    assert 0 < len(re.findall(r"^T\d+ combat at Z ", text, flags=re.MULTILINE)) < 1000
