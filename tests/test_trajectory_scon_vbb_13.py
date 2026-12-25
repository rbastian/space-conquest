"""scon-vbb.13: unified opt-in JSONL trajectory logger.

Interface assumed by these tests
--------------------------------
* ``src.env.trajectory`` provides ``SCHEMA_VERSION``, ``TrajectoryLogger(path)``
  with the four ``log_*`` methods and parameter names of the spec, and
  ``load_trajectory(path)``.
* Record keys are the parameter names of the ``log_*`` methods (``game_id``,
  ``turn``, ``player_id``, ``controller``, ``obs``, ``orders``, ``order_errors``,
  ``reward``, ``terminated``, ``truncated``, ``meta``, ``winner``, ``turns``,
  ``final_stats``, ...), plus ``type`` and ``schema_version``. Without meta,
  ``meta`` is absent, null or ``{}``.
* ``ground_truth`` star entries carry the ``Star`` field names ``id``, ``x``, ``y``,
  ``base_ru``, ``owner``, ``npc_ships``, ``stationed_ships``; fleet entries carry the
  ``Fleet`` field names ``id``, ``owner``, ``ships``, ``origin``, ``dest``,
  ``dist_remaining``.
* In the runners, ``controllers`` in ``match_start`` is ``{"p1": spec, "p2": spec}``
  and ``controller`` in a step record is that seat's spec string.
* A step record's ``turn`` and ``obs`` are what the player saw when deciding;
  ``order_errors``, ``reward``, ``terminated`` and ``truncated`` are the outcome of
  those orders. Every turn that has step records has one ``ground_truth`` record
  with the same ``turn``, showing the state the players saw (an extra record for
  the final state is allowed).
* ``match_end["turns"]`` is the turn of the deciding combat: one more than the number
  of turns for which orders were collected, or exactly that number (the cap) when
  the game is truncated (scon-13s).
* ``last_turn_meta()`` returns a flat dict: ``scratchpad`` (v0) or ``plan`` (v1, the
  ``dataclasses.asdict`` of the ``Plan``), plus ``input_tokens``,
  ``cache_creation_input_tokens``, ``cache_read_input_tokens`` and
  ``output_tokens`` for the last ``get_orders`` call only (all its tool rounds).

The web ``GameSession`` hook is optional and out of scope, so it is not tested.
Criterion 7 (ruff, ty, pytest) is the gate itself.
"""

from __future__ import annotations

import dataclasses
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import anthropic
import pytest
from anthropic.types import Message, ToolUseBlock, Usage

from src.env.arena import main as arena_main
from src.env.arena import run_arena
from src.env.game_env import GameEnv
from src.env.observation import PlayerObservation, observation_to_dict
from src.env.trajectory import SCHEMA_VERSION, TrajectoryLogger, load_trajectory
from src.models.fleet import Fleet
from src.models.order import Order
from src.players import register_controller, registry
from src.players.claude_v0 import ClaudeV0Player
from src.players.claude_v1 import ClaudeV1Player
from src.utils.serialization import load_game

ROOT = Path(__file__).resolve().parents[1]
GREEDY = "bot:greedy"
PASSIVE = "bot:passive"
TOKEN_KEYS = (
    "input_tokens",
    "cache_creation_input_tokens",
    "cache_read_input_tokens",
    "output_tokens",
)


@pytest.fixture(autouse=True)
def _isolation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(registry, "_REGISTRY", dict(registry._REGISTRY))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)


# --- Helpers ------------------------------------------------------------------


def jsonable(value: Any) -> Any:
    return json.loads(json.dumps(value))


def of_type(records: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    return [r for r in records if r["type"] == kind]


def assert_utc_timestamp(value: str) -> None:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    assert parsed.utcoffset() == timedelta(0)


def assert_fog_legal(obs: dict[str, Any], truth: dict[str, Any], player_id: str) -> None:
    """Check a logged observation against the omniscient record of the same turn."""
    assert obs["player_id"] == player_id
    true_stars = {s["id"]: s for s in truth["stars"]}
    assert {s["id"] for s in obs["stars"]} == set(true_stars)
    for star in obs["stars"]:
        assert "npc_ships" not in star and "stationed_ships" not in star
        real = true_stars[star["id"]]
        if real["owner"] == player_id:
            assert star["owner"] == "me"
            assert star["ships"] == real["stationed_ships"].get(player_id, 0)
        else:
            assert star["owner"] != "me"
            assert star["ships"] is None
        if not star["visited"]:
            assert star["owner"] is None
            assert star["base_ru"] is None
    own = {f["id"]: f["ships"] for f in truth["fleets"] if f["owner"] == player_id}
    assert {f["id"]: f["ships"] for f in obs["fleets"]} == own


def assert_complete_match(records: list[dict[str, Any]]) -> None:
    assert records[0]["type"] == "match_start"
    assert records[-1]["type"] == "match_end"
    assert len(of_type(records, "match_start")) == 1
    assert len(of_type(records, "match_end")) == 1
    assert {r["schema_version"] for r in records} == {1}
    assert len({r["game_id"] for r in records}) == 1
    assert {r["type"] for r in records} == {"match_start", "step", "ground_truth", "match_end"}

    steps = of_type(records, "step")
    turns = sorted({r["turn"] for r in steps})
    decided = records[-1]["winner"] is not None
    assert len(turns) + decided == records[-1]["turns"]
    assert sorted((r["turn"], r["player_id"]) for r in steps) == [
        (t, p) for t in turns for p in ("p1", "p2")
    ]

    truths = of_type(records, "ground_truth")
    by_turn = {r["turn"]: r for r in truths}
    assert len(by_turn) == len(truths)
    assert set(turns) <= set(by_turn)

    specs = records[0]["controllers"]
    for step in steps:
        assert step["controller"] == specs[step["player_id"]]
        assert step["turn"] == step["obs"]["turn"]
        assert_fog_legal(step["obs"], by_turn[step["turn"]], step["player_id"])


def only_trajectory(directory: Path) -> list[dict[str, Any]]:
    (path,) = directory.glob("*.jsonl")
    return load_trajectory(path)


# --- Criterion 1: TrajectoryLogger --------------------------------------------


def test_criterion_1_schema_version_is_1():
    assert SCHEMA_VERSION == 1


def test_criterion_1_all_four_records_are_written_flushed_and_round_trip(tmp_path):
    path = tmp_path / "nested" / "dirs" / "match.jsonl"
    env = GameEnv()
    obs, _ = env.reset(seed=42)

    def on_disk() -> list[dict[str, Any]]:
        # Read while the logger is still open: each line must already be flushed.
        text = path.read_text(encoding="utf-8")
        assert text.endswith("\n")
        return [json.loads(line) for line in text.splitlines()]

    with TrajectoryLogger(path) as log:
        log.log_match_start(
            game_id="g1",
            seed=42,
            home_placement="corners",
            max_turns=None,
            reward_mode="sparse",
            controllers={"p1": GREEDY, "p2": PASSIVE},
        )
        assert [r["type"] for r in on_disk()] == ["match_start"]
        log.log_ground_truth("g1", env.game)
        assert len(on_disk()) == 2
        log.log_step(
            game_id="g1",
            turn=obs["p1"].turn,
            player_id="p1",
            controller=GREEDY,
            obs=obs["p1"],
            orders=[Order(from_star="A", to_star="B", ships=2, rationale="expand")],
            order_errors=["bad order"],
            reward=0.5,
            terminated=False,
            truncated=True,
            meta={"note": "héllo ☆"},
        )
        assert len(on_disk()) == 3
        log.log_match_end(
            game_id="g1", winner=None, turns=1, truncated=True, final_stats={"p1_ships": 3}
        )
        assert len(on_disk()) == 4

    records = load_trajectory(path)
    assert records == on_disk()
    start, truth, step, end = records
    assert [r["type"] for r in records] == ["match_start", "ground_truth", "step", "match_end"]
    assert [r["schema_version"] for r in records] == [1, 1, 1, 1]
    assert [r["game_id"] for r in records] == ["g1"] * 4

    assert_utc_timestamp(start["timestamp"])
    assert start["seed"] == 42
    assert start["home_placement"] == "corners"
    assert start["max_turns"] is None
    assert start["reward_mode"] == "sparse"
    assert start["controllers"] == {"p1": GREEDY, "p2": PASSIVE}

    assert step["turn"] == obs["p1"].turn
    assert step["player_id"] == "p1"
    assert step["controller"] == GREEDY
    assert step["orders"] == [{"from_star": "A", "to_star": "B", "ships": 2}]
    assert step["order_errors"] == ["bad order"]
    assert step["reward"] == 0.5
    assert step["terminated"] is False
    assert step["truncated"] is True
    assert step["meta"] == {"note": "héllo ☆"}

    assert truth["turn"] == env.game.turn
    assert end["winner"] is None
    assert end["turns"] == 1
    assert end["truncated"] is True
    assert end["final_stats"] == {"p1_ships": 3}


def test_criterion_1_completed_records_survive_an_exception(tmp_path):
    path = tmp_path / "match.jsonl"
    with pytest.raises(KeyboardInterrupt):
        with TrajectoryLogger(path) as log:
            log.log_match_end(game_id="g", winner="p1", turns=3, truncated=False, final_stats={})
            raise KeyboardInterrupt
    (record,) = load_trajectory(path)
    assert record["winner"] == "p1"


def test_criterion_1_each_turn_is_on_disk_before_the_next_in_the_arena(tmp_path):
    seen: list[list[int]] = []

    class Spy:
        def get_orders(self, obs: PlayerObservation) -> list[Order]:
            steps = [
                r
                for path in tmp_path.glob("*.jsonl")
                for r in of_type(load_trajectory(path), "step")
            ]
            seen.append(sorted(r["turn"] for r in steps))
            if len(seen) == 3:
                raise RuntimeError("interrupted")
            return []

    register_controller("test:spy", lambda _spec, _seed: Spy())
    with pytest.raises(RuntimeError, match="interrupted"):
        run_arena("test:spy", PASSIVE, seeds=[1], paired=False, trajectory_dir=tmp_path)

    assert [len(turns) for turns in seen] == [0, 2, 4]
    assert len(of_type(only_trajectory(tmp_path), "step")) == 4


# --- Criterion 2: fog-legal step obs, separate ground truth -------------------


def test_criterion_2_step_obs_is_observation_to_dict_and_hides_opponent_state(tmp_path):
    env = GameEnv()
    obs, _ = env.reset(seed=42)
    env.game.fleets.append(
        Fleet(
            id="p2-999",
            owner="p2",
            ships=777,
            origin=env.game.players["p2"].home_star,
            dest=env.game.players["p1"].home_star,
            dist_remaining=3,
            rationale=None,
        )
    )
    path = tmp_path / "m.jsonl"
    with TrajectoryLogger(path) as log:
        log.log_step(
            game_id="g",
            turn=obs["p1"].turn,
            player_id="p1",
            controller=PASSIVE,
            obs=obs["p1"],
            orders=[],
            order_errors=[],
            reward=0.0,
            terminated=False,
            truncated=False,
        )
        log.log_ground_truth("g", env.game)

    step, truth = load_trajectory(path)
    assert step["type"] == "step"
    assert step["obs"] == jsonable(observation_to_dict(obs["p1"]))
    assert step.get("meta") in (None, {})
    assert "p2-999" not in json.dumps(step)
    assert "stationed_ships" not in json.dumps(step)

    assert truth["type"] == "ground_truth"
    assert [s["id"] for s in truth["stars"]] == [s.id for s in env.game.stars]
    for entry, star in zip(truth["stars"], env.game.stars, strict=True):
        for key in ("x", "y", "base_ru", "owner", "npc_ships", "stationed_ships"):
            assert entry[key] == getattr(star, key), key
    (fleet,) = truth["fleets"]
    for key in ("id", "owner", "ships", "origin", "dest", "dist_remaining"):
        assert fleet[key] == getattr(env.game.fleets[0], key), key


@pytest.mark.parametrize("home_placement", ["corners", "random"])
def test_criterion_2_arena_records_replay_exactly(tmp_path, home_placement):
    report = run_arena(
        GREEDY,
        GREEDY,
        seeds=[1],
        paired=False,
        home_placement=home_placement,
        trajectory_dir=tmp_path,
    )
    records = only_trajectory(tmp_path)
    assert_complete_match(records)
    assert records[0]["home_placement"] == home_placement

    steps = {(r["turn"], r["player_id"]): r for r in of_type(records, "step")}
    env = GameEnv(home_placement=home_placement, controller_specs={"p1": GREEDY, "p2": GREEDY})
    obs, _ = env.reset(seed=1)
    played = 0
    while env.agents:
        current = {pid: steps[(obs[pid].turn, pid)] for pid in env.AGENTS}
        for pid in env.AGENTS:
            assert current[pid]["obs"] == jsonable(observation_to_dict(obs[pid]))
        obs, rewards, terminations, truncations, infos = env.step(
            {pid: [Order(**o) for o in current[pid]["orders"]] for pid in env.AGENTS}
        )
        played += 1
        for pid in env.AGENTS:
            assert current[pid]["order_errors"] == infos[pid]["order_errors"]
            assert current[pid]["reward"] == rewards[pid]
            assert current[pid]["terminated"] is terminations[pid]
            assert current[pid]["truncated"] is truncations[pid]

    length = played + (env.game.winner is not None)
    assert length == report.games[0].turns == records[-1]["turns"]


# --- Criterion 3: arena -------------------------------------------------------


def test_criterion_3_paired_two_seeds_write_four_complete_files(tmp_path):
    out = tmp_path / "traj" / "run"
    report = run_arena(GREEDY, PASSIVE, seeds=[1, 2], paired=True, trajectory_dir=out)

    paths = list(out.iterdir())
    assert len(paths) == 4
    matches = {}
    for path in paths:
        name = re.fullmatch(r"\d{8}-\d{6}_seed(\d+)_(.+)_vs_(.+)_[A-Za-z0-9-]+\.jsonl", path.name)
        assert name, path.name
        assert ":" not in path.name
        records = load_trajectory(path)
        assert_complete_match(records)
        start = records[0]
        seed, p1_spec = start["seed"], start["controllers"]["p1"]
        assert int(name[1]) == seed
        assert p1_spec.split(":")[1] in name[2]
        assert start["controllers"]["p2"].split(":")[1] in name[3]
        assert_utc_timestamp(start["timestamp"])
        assert start["max_turns"] == 150
        assert start["reward_mode"] == "sparse"
        assert start["home_placement"] == "corners"
        matches[(seed, p1_spec)] = records

    assert len({m[0]["game_id"] for m in matches.values()}) == 4
    for game in report.games:
        records = matches[(game.seed, game.p1_spec)]
        assert records[0]["controllers"] == {"p1": game.p1_spec, "p2": game.p2_spec}
        end = records[-1]
        assert end["winner"] == game.winner_slot
        assert end["turns"] == game.turns
        assert end["truncated"] is game.truncated
        assert isinstance(end["final_stats"], dict)


def test_criterion_3_truncated_match_is_marked(tmp_path):
    run_arena(PASSIVE, PASSIVE, seeds=[1], paired=False, max_turns=2, trajectory_dir=tmp_path)
    records = only_trajectory(tmp_path)
    assert_complete_match(records)
    assert records[0]["max_turns"] == 2
    assert records[-1]["winner"] is None
    assert records[-1]["turns"] == 2
    assert records[-1]["truncated"] is True
    assert [r["truncated"] for r in of_type(records, "step")] == [False, False, True, True]


def test_criterion_3_step_records_carry_last_turn_meta_when_available(tmp_path):
    class WithMeta:
        turn = 0

        def get_orders(self, obs: PlayerObservation) -> list[Order]:
            self.turn = obs.turn
            return []

        def last_turn_meta(self) -> dict[str, Any]:
            return {"decided_on": self.turn}

    register_controller("test:meta", lambda _spec, _seed: WithMeta())
    run_arena("test:meta", PASSIVE, seeds=[1], paired=False, max_turns=3, trajectory_dir=tmp_path)
    for step in of_type(only_trajectory(tmp_path), "step"):
        if step["player_id"] == "p1":
            assert step["meta"] == {"decided_on": step["turn"]}
        else:
            assert step.get("meta") in (None, {})


def test_criterion_3_omitting_trajectory_dir_writes_no_files(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    run_arena(GREEDY, PASSIVE, seeds=[1, 2], paired=True)
    assert list(tmp_path.iterdir()) == []


def test_criterion_3_cli_flag_writes_trajectories(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    args = ["--a", GREEDY, "--b", PASSIVE, "--num-seeds", "1", "--max-turns", "3"]

    assert arena_main(args) == 0
    assert list(tmp_path.iterdir()) == []

    assert arena_main([*args, "--trajectory-dir", "out"]) == 0
    paths = list((tmp_path / "out").glob("*.jsonl"))
    assert len(paths) == 2
    for path in paths:
        assert_complete_match(load_trajectory(path))


# --- Criterion 4: game.py -----------------------------------------------------


def run_game(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(ROOT / "game.py"), *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=120,
    )


def test_criterion_4_game_py_writes_a_complete_trajectory(tmp_path):
    path = tmp_path / "logs" / "game.jsonl"
    saved = tmp_path / "final.json"
    result = run_game(
        tmp_path,
        "--p1",
        GREEDY,
        "--p2",
        PASSIVE,
        "--seed",
        "42",
        "--log-trajectory",
        str(path),
        "--save",
        str(saved),
    )
    assert result.returncode == 0, result.stderr

    records = load_trajectory(path)
    assert_complete_match(records)
    start, end = records[0], records[-1]
    assert start["seed"] == 42
    assert start["controllers"] == {"p1": GREEDY, "p2": PASSIVE}
    assert start["home_placement"] == "corners"
    assert start["max_turns"] == 150
    assert end["winner"] == load_game(str(saved)).winner
    assert end["truncated"] is (end["winner"] is None)
    assert any(r["orders"] for r in of_type(records, "step"))


def test_criterion_4_game_py_without_the_flag_writes_no_file(tmp_path):
    result = run_game(tmp_path, "--p1", GREEDY, "--p2", PASSIVE, "--seed", "42")
    assert result.returncode == 0, result.stderr
    assert list(tmp_path.iterdir()) == []


# --- Criterion 5: last_turn_meta ----------------------------------------------


class FakeClient:
    """Replays replies in place of anthropic.Anthropic()."""

    def __init__(self, *replies: Any) -> None:
        self.replies = list(replies)
        self.messages = self

    def create(self, **kwargs: Any) -> Any:
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply


def reply(name: str, payload: dict[str, Any], base: int) -> Message:
    return Message(
        id="msg_test",
        type="message",
        role="assistant",
        model="claude-sonnet-4-5",
        content=[ToolUseBlock(type="tool_use", id="toolu_1", name=name, input=payload)],
        stop_reason="tool_use",
        usage=Usage(
            input_tokens=base,
            cache_creation_input_tokens=base + 1,
            cache_read_input_tokens=base + 2,
            output_tokens=base + 3,
        ),
    )


def tokens(meta: dict[str, Any]) -> tuple[int, ...]:
    return tuple(meta[key] for key in TOKEN_KEYS)


def first_obs() -> PlayerObservation:
    obs, _ = GameEnv().reset(seed=42)
    return obs["p1"]


def test_criterion_5_claude_v0_meta_has_scratchpad_and_last_turn_tokens():
    client = FakeClient(
        reply("submit_turn", {"orders": [], "scratchpad": "first"}, 100),
        reply("submit_turn", {"orders": [], "scratchpad": "second"}, 10),
    )
    player = ClaudeV0Player(client=client)

    player.get_orders(first_obs())
    meta = jsonable(player.last_turn_meta())
    assert meta["scratchpad"] == "first"
    assert tokens(meta) == (100, 101, 102, 103)

    player.get_orders(first_obs())
    meta = jsonable(player.last_turn_meta())
    assert meta["scratchpad"] == "second"
    assert tokens(meta) == (10, 11, 12, 13)


def test_criterion_5_claude_v1_meta_has_plan_and_tokens_of_every_round():
    plan = {
        "strategy": "expand",
        "threats": ["none seen"],
        "intents": [{"action": "scout", "expires_turn": 9, "reason": "find home"}],
    }
    finalize = {"orders": [], "plan": plan}
    client = FakeClient(
        reply("simulate_combat", {"attacker_ships": 3, "defender_ships": 1}, 100),
        reply("finalize_turn", finalize, 200),
        reply("finalize_turn", finalize, 10),
    )
    player = ClaudeV1Player(client=client)

    player.get_orders(first_obs())
    meta = jsonable(player.last_turn_meta())
    assert meta["plan"] == jsonable(dataclasses.asdict(player.plan))
    assert meta["plan"]["strategy"] == "expand"
    assert meta["plan"]["intents"] == plan["intents"]
    assert tokens(meta) == (300, 302, 304, 306)

    player.get_orders(first_obs())
    assert tokens(jsonable(player.last_turn_meta())) == (10, 11, 12, 13)


@pytest.mark.parametrize(
    "player_class, name, payload",
    [
        (ClaudeV0Player, "submit_turn", {"orders": [], "scratchpad": "x"}),
        (
            ClaudeV1Player,
            "finalize_turn",
            {"orders": [], "plan": {"strategy": "x", "threats": [], "intents": []}},
        ),
    ],
)
def test_criterion_5_failed_turn_does_not_repeat_old_token_counts(player_class, name, payload):
    error = anthropic.APIConnectionError(request=None)  # ty: ignore[invalid-argument-type]
    player = player_class(client=FakeClient(reply(name, payload, 100), error))
    player.get_orders(first_obs())
    player.get_orders(first_obs())
    assert tokens(jsonable(player.last_turn_meta())) == (0, 0, 0, 0)


# --- Criterion 6: off by default, logs/ ignored -------------------------------


def test_criterion_6_logs_directory_is_gitignored():
    lines = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "logs/" in lines
