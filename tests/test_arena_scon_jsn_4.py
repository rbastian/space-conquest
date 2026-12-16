"""Acceptance tests for scon-jsn.4: headless arena and paired-seed benchmark CLI.

Interface assumed by these tests
--------------------------------
* ``src.env.arena`` provides ``run_arena(spec_a, spec_b, seeds, paired=True,
  max_turns=150)``. It returns an ``ArenaReport`` with the attributes
  ``total_games``, ``wins_a``, ``wins_b``, ``draws``, ``win_rate_a``,
  ``elo_diff_a``, ``mean_turns``, ``truncations``, ``total_order_errors_a``,
  ``total_order_errors_b``, ``usage_a``, ``usage_b`` and ``games``.
* ``report.games`` is a sequence of ``MatchResult`` objects, one per game, with the
  attributes named in ``MATCH_FIELDS`` below.
* ``p1_spec``/``p2_spec`` are the spec strings in those seats. ``winner_slot`` is
  ``"p1"`` or ``"p2"`` for a decided game (its value for a draw is left open).
  ``winner_side`` is ``"a"``, ``"b"`` or ``"draw"``. A truncated game is a draw.
* ``turns`` is the turn of the deciding combat (one more than the number of
  ``GameEnv.step`` calls), or the cap for a truncated game (scon-13s).
* ``order_errors_a``/``order_errors_b`` are integer counts of order errors.
* ``usage_stats()`` returns a dict of numeric counters for the current game (since
  the last ``reset()``). ``usage_a``/``usage_b`` (per game and in the report) are
  dicts with the same keys, summed per key. They follow the side (spec a or b), not
  the seat. A side without ``usage_stats()`` has ``{}``.
* Elo difference is the standard ``-400 * log10(1 / score - 1)`` with
  ``score = win_rate_a``; at 0 and 1 only its sign and finiteness are checked.
* ``--json-out`` writes strict JSON (no ``Infinity``/``NaN``) holding the report
  attributes under the same names; each entry of ``games`` holds ``MATCH_FIELDS``.
* A ``human`` spec makes ``run_arena`` raise ``ValueError``. The CLI prints an error
  naming ``human`` to stderr, without a traceback, and exits non-zero.

Criterion 6 (ruff, ty and pytest pass) is checked by running the gate itself and
by ``tests/test_ty_check_scon_d8i.py``.
"""

from __future__ import annotations

import json
import math
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from src.env.arena import run_arena
from src.env.game_env import GameEnv
from src.env.observation import PlayerObservation
from src.models.order import Order
from src.players import GreedyExpansionBot, create_controller, register_controller, registry

REPO = Path(__file__).resolve().parent.parent

MATCH_FIELDS = (
    "seed",
    "p1_spec",
    "p2_spec",
    "winner_slot",
    "winner_side",
    "turns",
    "truncated",
    "order_errors_a",
    "order_errors_b",
    "usage_a",
    "usage_b",
)

GREEDY = "bot:greedy"
PASSIVE = "bot:passive"


@pytest.fixture(autouse=True)
def _isolated_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep controllers registered by a test from leaking into other tests."""
    monkeypatch.setattr(registry, "_REGISTRY", dict(registry._REGISTRY))


class _IdleController:
    """Issues no orders and has none of the optional hooks."""

    def get_orders(self, obs: PlayerObservation) -> list[Order]:
        return []


class _BadOrderController:
    """Orders ships from a star that does not exist: one order error per turn."""

    def get_orders(self, obs: PlayerObservation) -> list[Order]:
        return [Order(from_star="ZZ", to_star="A", ships=1)]


class _UsageController:
    """Passive controller that counts tokens and cost for the current game."""

    def __init__(self, tokens_per_turn: int) -> None:
        self.tokens_per_turn = tokens_per_turn
        self.calls = 0

    def reset(self, player_id: str, seed: int | None = None) -> None:
        self.calls = 0

    def get_orders(self, obs: PlayerObservation) -> list[Order]:
        self.calls += 1
        return []

    def usage_stats(self) -> dict[str, float]:
        return {
            "input_tokens": self.tokens_per_turn * self.calls,
            "output_tokens": 2 * self.calls,
            "cost_usd": 0.25 * self.calls,
        }


class _LifecycleController:
    """Passive controller that logs its lifecycle calls."""

    def __init__(self, log: list[tuple[Any, ...]]) -> None:
        self.log = log

    def reset(self, player_id: str, seed: int | None = None) -> None:
        self.log.append(("reset", player_id, seed))

    def get_orders(self, obs: PlayerObservation) -> list[Order]:
        self.log.append(("orders", obs.player_id, obs.turn))
        return []

    def close(self) -> None:
        self.log.append(("close",))


class _GreedyOnSeedOne:
    """Plays greedy on seed 1 and passive on every other seed."""

    def __init__(self) -> None:
        self.bot: GreedyExpansionBot | None = None

    def reset(self, player_id: str, seed: int | None = None) -> None:
        self.bot = GreedyExpansionBot() if seed == 1 else None

    def get_orders(self, obs: PlayerObservation) -> list[Order]:
        return self.bot.get_orders(obs) if self.bot else []


def _play_directly(p1_spec: str, p2_spec: str, seed: int) -> tuple[str | None, int]:
    """Play one game straight on GameEnv and return (winner, turns played)."""
    env = GameEnv(max_turns=150, reward_mode="sparse")
    obs, _ = env.reset(seed=seed)
    controllers = {"p1": create_controller(p1_spec), "p2": create_controller(p2_spec)}
    turns = 0
    while env.agents:
        orders = {pid: c.get_orders(obs[pid]) for pid, c in controllers.items()}
        obs = env.step(orders)[0]
        turns += 1
    return env.game.winner, turns


# --- Criterion 1: paired seeds and aggregation ------------------------------


def test_criterion_1_paired_run_plays_two_games_per_seed() -> None:
    report = run_arena(GREEDY, PASSIVE, seeds=range(1, 6), paired=True, max_turns=150)

    assert report.total_games == 10
    assert report.wins_a + report.wins_b + report.draws == 10
    assert len(report.games) == 10


def test_criterion_1_each_seed_is_played_from_both_seats() -> None:
    report = run_arena(GREEDY, PASSIVE, seeds=range(1, 6), paired=True, max_turns=150)

    seats = sorted((g.seed, g.p1_spec, g.p2_spec) for g in report.games)

    assert seats == sorted(
        [(s, GREEDY, PASSIVE) for s in range(1, 6)] + [(s, PASSIVE, GREEDY) for s in range(1, 6)]
    )


def test_criterion_1_game_results_match_the_game_env() -> None:
    report = run_arena(GREEDY, PASSIVE, seeds=range(1, 6))

    for game in report.games:
        winner, turns = _play_directly(game.p1_spec, game.p2_spec, game.seed)
        assert winner in ("p1", "p2")
        winner_spec = game.p1_spec if winner == "p1" else game.p2_spec
        assert game.winner_slot == winner
        assert game.winner_side == ("a" if winner_spec == GREEDY else "b")
        # scon-13s: a decided game's length is one more than the step calls.
        assert game.turns == turns + (winner is not None)
        assert game.truncated is False


@pytest.mark.parametrize(("spec_a", "spec_b"), [(GREEDY, PASSIVE), (PASSIVE, GREEDY)])
def test_criterion_1_wins_are_credited_to_the_spec_not_the_seat(spec_a: str, spec_b: str) -> None:
    report = run_arena(spec_a, spec_b, seeds=range(1, 4))

    greedy_side = "a" if spec_a == GREEDY else "b"
    assert [g.winner_side for g in report.games] == [greedy_side] * 6
    assert report.wins_a == (6 if greedy_side == "a" else 0)
    assert report.wins_b == (6 if greedy_side == "b" else 0)
    assert report.draws == 0
    assert report.win_rate_a == (1.0 if greedy_side == "a" else 0.0)
    assert report.truncations == 0
    assert report.mean_turns == pytest.approx(sum(g.turns for g in report.games) / 6)


@pytest.mark.parametrize(
    ("spec_a", "spec_b", "sign"), [(GREEDY, PASSIVE, 1), (PASSIVE, GREEDY, -1)]
)
def test_criterion_1_elo_diff_is_finite_at_a_clean_sweep(
    spec_a: str, spec_b: str, sign: int
) -> None:
    report = run_arena(spec_a, spec_b, seeds=[1, 2])

    assert math.isfinite(report.elo_diff_a)
    assert report.elo_diff_a * sign > 0


def test_criterion_1_win_rate_counts_draws_as_half_and_elo_follows() -> None:
    register_controller("test:sometimes", lambda spec, seed: _GreedyOnSeedOne())

    report = run_arena("test:sometimes", PASSIVE, seeds=[1, 2])

    assert (report.total_games, report.wins_a, report.wins_b, report.draws) == (4, 2, 0, 2)
    assert report.win_rate_a == pytest.approx(0.75)
    assert report.elo_diff_a == pytest.approx(400 * math.log10(3))
    assert report.truncations == 2


def test_criterion_1_unpaired_run_plays_one_game_per_seed() -> None:
    report = run_arena(GREEDY, PASSIVE, seeds=range(1, 6), paired=False)

    assert report.total_games == 5
    assert [(g.seed, g.p1_spec, g.p2_spec) for g in report.games] == [
        (s, GREEDY, PASSIVE) for s in range(1, 6)
    ]


def test_criterion_1_max_turns_truncates_into_a_draw() -> None:
    report = run_arena(GREEDY, PASSIVE, seeds=[1], max_turns=1)

    assert (report.wins_a, report.wins_b, report.draws) == (0, 0, 2)
    assert report.truncations == 2
    assert report.mean_turns == 1
    assert report.win_rate_a == pytest.approx(0.5)
    assert report.elo_diff_a == pytest.approx(0.0)
    for game in report.games:
        assert game.turns == 1
        assert game.truncated is True
        assert game.winner_side == "draw"
        assert game.winner_slot not in ("p1", "p2")


def test_criterion_1_order_errors_are_counted_per_side() -> None:
    register_controller("test:bad", lambda spec, seed: _BadOrderController())
    register_controller("test:idle", lambda spec, seed: _IdleController())

    report = run_arena("test:idle", "test:bad", seeds=[1, 2], max_turns=4)

    assert [(g.order_errors_a, g.order_errors_b) for g in report.games] == [(0, 4)] * 4
    assert report.total_order_errors_a == 0
    assert report.total_order_errors_b == 16


def test_criterion_1_reset_and_close_wrap_every_game() -> None:
    log: list[tuple[Any, ...]] = []
    register_controller("test:lifecycle", lambda spec, seed: _LifecycleController(log))

    run_arena("test:lifecycle", PASSIVE, seeds=[7, 8], max_turns=2)

    expected: list[tuple[Any, ...]] = []
    for seed in (7, 8):
        for seat in ("p1", "p2"):
            expected += [
                ("reset", seat, seed),
                ("orders", seat, 1),
                ("orders", seat, 2),
                ("close",),
            ]
    # The order of the four games is free; each must be one unbroken block.
    blocks = [log[i : i + 4] for i in range(0, len(log), 4)]
    assert sorted(blocks, key=repr) == sorted(
        [expected[i : i + 4] for i in range(0, len(expected), 4)], key=repr
    )


@pytest.mark.parametrize(("spec_a", "spec_b"), [("human", PASSIVE), (PASSIVE, "human")])
def test_criterion_1_run_arena_rejects_human(spec_a: str, spec_b: str) -> None:
    with pytest.raises(ValueError, match="human"):
        run_arena(spec_a, spec_b, seeds=[1])


# --- Criterion 2: seat-swap symmetry ----------------------------------------


def test_criterion_2_identical_bots_have_equal_wins_in_paired_mode() -> None:
    report = run_arena(GREEDY, GREEDY, seeds=[1, 2, 3], paired=True)

    assert report.total_games == 6
    assert report.wins_a == report.wins_b
    assert report.wins_a >= 1
    assert report.win_rate_a == pytest.approx(0.5)


# --- Criterion 3: usage aggregation -----------------------------------------


def test_criterion_3_usage_is_summed_across_games_for_each_side() -> None:
    register_controller("test:big", lambda spec, seed: _UsageController(100))
    register_controller("test:small", lambda spec, seed: _UsageController(7))

    report = run_arena("test:big", "test:small", seeds=[1, 2], max_turns=4)

    # 4 games of 4 turns each: 16 calls per side.
    assert report.usage_a == pytest.approx(
        {"input_tokens": 1600, "output_tokens": 32, "cost_usd": 4.0}
    )
    assert report.usage_b == pytest.approx(
        {"input_tokens": 112, "output_tokens": 32, "cost_usd": 4.0}
    )
    for game in report.games:
        assert game.usage_a == pytest.approx(
            {"input_tokens": 400, "output_tokens": 8, "cost_usd": 1.0}
        )
        assert game.usage_b == pytest.approx(
            {"input_tokens": 28, "output_tokens": 8, "cost_usd": 1.0}
        )


def test_criterion_3_a_controller_without_usage_stats_has_empty_usage() -> None:
    register_controller("test:big", lambda spec, seed: _UsageController(100))

    report = run_arena("test:big", PASSIVE, seeds=[1], max_turns=2)

    assert report.usage_a["input_tokens"] == 400
    assert report.usage_b == {}
    assert [g.usage_b for g in report.games] == [{}, {}]


# --- Criterion 4: CLI -------------------------------------------------------


def _cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "src.env.arena", *args],
        cwd=REPO,
        capture_output=True,
        text=True,
        timeout=300,
    )


def _reject_constant(name: str) -> None:
    raise ValueError(f"not valid JSON: {name}")


def _load_report(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(), parse_constant=_reject_constant)


def test_criterion_4_cli_prints_summary_and_writes_json(tmp_path: Path) -> None:
    out = tmp_path / "report.json"

    result = _cli("--a", GREEDY, "--b", PASSIVE, "--num-seeds", "3", "--json-out", str(out))

    assert result.returncode == 0, result.stderr
    assert GREEDY in result.stdout
    assert PASSIVE in result.stdout
    assert "win" in result.stdout.lower()
    assert "draw" in result.stdout.lower()
    assert re.search(r"\b6\b", result.stdout), result.stdout

    data = _load_report(out)
    assert data["total_games"] == 6
    assert (data["wins_a"], data["wins_b"], data["draws"]) == (6, 0, 0)
    assert data["win_rate_a"] == 1.0
    assert math.isfinite(data["elo_diff_a"])
    for key in (
        "mean_turns",
        "truncations",
        "total_order_errors_a",
        "total_order_errors_b",
        "usage_a",
        "usage_b",
    ):
        assert key in data
    assert len(data["games"]) == 6
    assert sorted({g["seed"] for g in data["games"]}) == [1, 2, 3]
    for game in data["games"]:
        assert set(MATCH_FIELDS) <= set(game)


def test_criterion_4_cli_runs_without_json_out() -> None:
    result = _cli("--a", GREEDY, "--b", PASSIVE, "--num-seeds", "1", "--paired")

    assert result.returncode == 0, result.stderr
    assert GREEDY in result.stdout
    assert PASSIVE in result.stdout


def test_criterion_4_cli_defaults_are_10_paired_seeds_from_1_and_150_turns(
    tmp_path: Path,
) -> None:
    out = tmp_path / "report.json"

    result = _cli("--a", PASSIVE, "--b", PASSIVE, "--json-out", str(out))

    assert result.returncode == 0, result.stderr
    data = _load_report(out)
    assert data["total_games"] == 20
    assert sorted(g["seed"] for g in data["games"]) == sorted(list(range(1, 11)) * 2)
    assert [g["turns"] for g in data["games"]] == [150] * 20
    assert data["draws"] == 20


def test_criterion_4_cli_honours_start_seed_no_paired_and_max_turns(tmp_path: Path) -> None:
    out = tmp_path / "report.json"

    result = _cli(
        "--a", GREEDY, "--b", PASSIVE, "--num-seeds", "2", "--start-seed", "5",
        "--no-paired", "--max-turns", "3", "--json-out", str(out),
    )  # fmt: skip

    assert result.returncode == 0, result.stderr
    games = _load_report(out)["games"]
    assert [(g["seed"], g["p1_spec"], g["p2_spec"], g["turns"]) for g in games] == [
        (5, GREEDY, PASSIVE, 3),
        (6, GREEDY, PASSIVE, 3),
    ]


@pytest.mark.parametrize(
    "args",
    [("--a", "human", "--b", PASSIVE), ("--a", PASSIVE, "--b", "human")],
    ids=["a", "b"],
)
def test_criterion_4_cli_rejects_human(args: tuple[str, ...]) -> None:
    result = _cli(*args, "--num-seeds", "1")

    assert result.returncode != 0
    assert "human" in result.stderr.lower()
    assert "Traceback" not in result.stderr


# --- Criterion 5: supported range -------------------------------------------


def test_criterion_5_any_registered_spec_with_one_seed_and_one_turn() -> None:
    register_controller("test:idle", lambda spec, seed: _IdleController())

    report = run_arena("test:idle", GREEDY, seeds=[1], paired=False, max_turns=1)

    assert report.total_games == 1
    assert report.draws == 1
    assert (report.games[0].p1_spec, report.games[0].p2_spec) == ("test:idle", GREEDY)
