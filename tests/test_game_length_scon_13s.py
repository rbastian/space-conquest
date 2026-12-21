"""scon-13s: a game's length is the turn of the deciding combat.

Interface assumed by these tests
--------------------------------
Only interfaces that already exist: ``game.main()`` with ``game.MAX_TURNS`` as the
cap (read at run time, so a small cap can be patched in), ``run_arena``,
``arena.main``, ``format_report`` and the trajectory records. The name and home of
the shared length helper are left to the coder.

* Decided game (``winner`` is set): length is ``game.turn``, the number printed as
  ``Game Duration: N turns``, even if it was decided by the last round under the cap.
* No winner at the cap: length is the cap.
* ``game.py`` prints ``Game Duration: <cap> turns`` for a capped game too.

The decided game is a replay of the orders logged in
``logs/trajectories/tui_pair_seed11_g2_sonnet55_vs_claude.jsonl`` (seed 11, random
homes): 16 order rounds, P2 wins, length 17.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

import pytest

import game
from src.env import arena
from src.env.arena import format_report, run_arena
from src.env.observation import PlayerObservation
from src.env.trajectory import load_trajectory
from src.models.game import Game
from src.models.order import Order
from src.players import register_controller, registry

SCRIPT = "test:replay"
PASSIVE = "bot:passive"

# One entry per order round: (P1 orders, P2 orders), each "from to ships".
ROUNDS: list[tuple[str, str]] = [
    ("O E 1, O R 1, O D 1, O I 1", "F I 4"),
    ("O H 1, O M 1", "F K 4"),
    ("O R 4, O E 2", "F C 4"),
    ("O R 4", "I M 3, F M 3"),
    ("O E 3", ""),
    ("O D 4", "K G 4"),
    ("R A 3", "M P 4, F I 6, C I 4"),
    ("O E 4", ""),
    ("E H 4, R E 5", "M P 3"),
    ("H S 3, A L 2, E H 5, D A 4", ""),
    ("O I 13, E O 6", "P J 5, M I 9, C I 9"),
    ("H S 3, A L 3, R O 8", ""),
    ("O I 8, E O 6", "I O 11, I O 11, I O 11, I O 11, F I 10"),
    ("O I 10, R O 8, H N 5", ""),
    ("O I 20, A O 11, D O 6, E O 4", ""),
    ("R O 6", ""),
]


class _Replay:
    """Plays the logged orders on seed 11 and stays idle on every other seed."""

    def __init__(self) -> None:
        self.seed: int | None = None

    def reset(self, player_id: str, seed: int | None = None) -> None:
        self.seed = seed

    def get_orders(self, obs: PlayerObservation) -> list[Order]:
        if self.seed != 11 or obs.turn > len(ROUNDS):
            return []
        text = ROUNDS[obs.turn - 1][0 if obs.player_id == "p1" else 1]
        orders = []
        for item in filter(None, text.split(", ")):
            source, target, ships = item.split()
            orders.append(Order(from_star=source, to_star=target, ships=int(ships)))
        return orders


@pytest.fixture(autouse=True)
def _replay_controller(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(registry, "_REGISTRY", dict(registry._REGISTRY))
    register_controller(SCRIPT, lambda _spec, _seed: _Replay())


def _play_game_py(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    path: Path,
    spec: str,
    cap: int | None = None,
) -> tuple[list[dict[str, Any]], str]:
    if cap is not None:
        monkeypatch.setattr(game, "MAX_TURNS", cap)
    argv = ["game.py", "--p1", spec, "--p2", spec, "--seed", "11"]
    argv += ["--home-placement", "random", "--log-trajectory", str(path)]
    monkeypatch.setattr(sys, "argv", argv)
    game.main()
    return load_trajectory(path), capsys.readouterr().out


def _durations(output: str) -> list[int]:
    return [int(n) for n in re.findall(r"Game Duration: (\d+) turns", output)]


def _play_arena(path: Path, spec: str, cap: int):
    report = run_arena(
        spec,
        spec,
        seeds=[11],
        paired=False,
        max_turns=cap,
        home_placement="random",
        trajectory_dir=path,
    )
    (file,) = path.glob("*.jsonl")
    return report, load_trajectory(file)


def _step_turns(records: list[dict[str, Any]]) -> list[int]:
    return [r["turn"] for r in records if r["type"] == "step"]


@pytest.fixture(autouse=True)
def _logged_map(monkeypatch: pytest.MonkeyPatch) -> None:
    """The logged game was played on the map made before scon-50e.

    Random homes used to be two draws (P1 from all cells, then P2 from the cells at
    least 6 away). Now they are one draw from all valid pairs. Replay the old two
    draws so seed 11 gives the logged map; the rest of the draws are unchanged.
    """
    from src.engine import map_generator

    class LegacyHomesRNG(map_generator.GameRNG):
        def choice(self, seq):
            if not (seq and isinstance(seq[0][0], tuple)):
                return super().choice(seq)
            cells = list(dict.fromkeys(a for a, _ in seq))
            p1 = super().choice(cells)
            valid = set(seq)
            return p1, super().choice([c for c in cells if (p1, c) in valid])

    monkeypatch.setattr(map_generator, "GameRNG", LegacyHomesRNG)


@pytest.fixture(autouse=True)
def _logged_dice(monkeypatch: pytest.MonkeyPatch) -> None:
    """The logged game was rolled on one shared stream; give both seats that stream (scon-ar5)."""
    post_init = Game.__post_init__

    def share_stream(self: Game) -> None:
        post_init(self)
        assert self.rng is not None
        self.seat_rng = {"p1": self.rng, "p2": self.rng}

    monkeypatch.setattr(Game, "__post_init__", share_stream)


# --- Criterion 1: game.py, decided game ---------------------------------------


def test_criterion_1_game_py_match_end_and_duration_line_say_17(tmp_path, monkeypatch, capsys):
    records, output = _play_game_py(monkeypatch, capsys, tmp_path / "g.jsonl", SCRIPT)
    assert records[-1]["winner"] == "p2"
    assert _durations(output) == [17]
    assert records[-1]["turns"] == 17


def test_criterion_1_game_decided_by_the_last_round_under_the_cap(tmp_path, monkeypatch, capsys):
    records, output = _play_game_py(monkeypatch, capsys, tmp_path / "g.jsonl", SCRIPT, cap=16)
    assert records[-1]["winner"] == "p2"
    assert records[-1]["truncated"] is False
    assert _durations(output) == [17]
    assert records[-1]["turns"] == 17


# --- Criterion 2: arena, decided game -----------------------------------------


@pytest.mark.parametrize("cap", [150, 16])
def test_criterion_2_arena_match_end_and_match_result_say_17(tmp_path, cap):
    report, records = _play_arena(tmp_path, SCRIPT, cap)
    (result,) = report.games
    assert result.winner_slot == "p2"
    assert result.truncated is False
    assert result.turns == 17
    assert records[-1]["turns"] == 17


# --- Criterion 3: capped game -------------------------------------------------


@pytest.mark.parametrize("cap", [1, 3])
def test_criterion_3_game_py_capped_game_has_length_equal_to_cap(
    tmp_path, monkeypatch, capsys, cap
):
    records, output = _play_game_py(monkeypatch, capsys, tmp_path / "g.jsonl", PASSIVE, cap=cap)
    assert records[-1]["winner"] is None
    assert records[-1]["truncated"] is True
    assert records[-1]["turns"] == cap
    assert _durations(output) == [cap]


@pytest.mark.parametrize("cap", [1, 3])
def test_criterion_3_arena_capped_game_has_length_equal_to_cap(tmp_path, cap):
    report, records = _play_arena(tmp_path, PASSIVE, cap)
    assert report.games[0].truncated is True
    assert report.games[0].turns == cap
    assert records[-1]["turns"] == cap


# --- Criterion 4: mean turns --------------------------------------------------


def test_criterion_4_mean_turns_is_the_mean_of_the_new_lengths():
    # Seed 11 is decided on turn 17; the idle seed 1 game is capped at 20.
    report = run_arena(
        SCRIPT, SCRIPT, seeds=[11, 1], paired=False, max_turns=20, home_placement="random"
    )
    assert [g.turns for g in report.games] == [17, 20]
    assert report.mean_turns == 18.5
    assert "Mean turns:       18.50" in format_report(report)


def test_criterion_4_cli_prints_and_writes_the_new_mean(tmp_path, capsys):
    out = tmp_path / "report.json"
    argv = ["--a", SCRIPT, "--b", SCRIPT, "--start-seed", "11", "--num-seeds", "1"]
    argv += ["--home-placement", "random", "--json-out", str(out)]
    assert arena.main(argv) == 0
    assert "Mean turns:       17.00" in capsys.readouterr().out
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert [g["turns"] for g in payload["games"]] == [17, 17]
    assert payload["mean_turns"] == 17.0


# --- Criterion 6: step records and observations keep their numbering ----------


@pytest.mark.parametrize("runner", ["game_py", "arena"])
def test_criterion_6_step_and_observation_turns_are_unchanged(
    tmp_path, monkeypatch, capsys, runner
):
    if runner == "game_py":
        records, _ = _play_game_py(monkeypatch, capsys, tmp_path / "g.jsonl", SCRIPT)
    else:
        _, records = _play_arena(tmp_path, SCRIPT, 150)
    steps = [r for r in records if r["type"] == "step"]
    assert _step_turns(records) == [turn for turn in range(1, 17) for _ in range(2)]
    assert all(r["obs"]["turn"] == r["turn"] for r in steps)
    truth = [r["turn"] for r in records if r["type"] == "ground_truth"]
    assert truth == list(range(1, 17))
