"""Unit tests for headless arena runner and CLI (src/env/arena.py)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.env.arena import ArenaReport, MatchResult, main, run_arena
from src.env.observation import PlayerObservation
from src.models.order import Order
from src.players import register_controller, registry


@pytest.fixture(autouse=True)
def _isolated_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(registry, "_REGISTRY", dict(registry._REGISTRY))


class _SeedEchoController:
    """Records builder seed via usage_stats so tests can verify seed forwarding."""

    def __init__(self, builder_seed: int) -> None:
        self.builder_seed = builder_seed
        self.reset_seed: int | None = None

    def reset(self, player_id: str, seed: int | None = None) -> None:
        _ = player_id
        self.reset_seed = seed

    def get_orders(self, obs: PlayerObservation) -> list[Order]:
        _ = obs
        return []

    def usage_stats(self) -> dict[str, int]:
        return {
            "builder_seed": self.builder_seed,
            "reset_seed": self.reset_seed or 0,
        }


def test_builder_and_reset_receive_match_seed() -> None:
    register_controller("test:seed", lambda _spec, seed: _SeedEchoController(seed))

    report = run_arena("test:seed", "bot:passive", seeds=[11, 13], paired=False, max_turns=1)

    assert isinstance(report, ArenaReport)
    assert len(report.games) == 2
    assert isinstance(report.games[0], MatchResult)
    assert report.games[0].usage_a == {"builder_seed": 11, "reset_seed": 11}
    assert report.games[1].usage_a == {"builder_seed": 13, "reset_seed": 13}
    assert report.usage_a == {"builder_seed": 24, "reset_seed": 24}


def test_run_arena_validates_seeds_and_max_turns() -> None:
    with pytest.raises(ValueError, match="max_turns"):
        run_arena("bot:passive", "bot:passive", seeds=[1], max_turns=0)

    with pytest.raises(ValueError, match="seed"):
        run_arena("bot:passive", "bot:passive", seeds=[], max_turns=10)


def test_cli_main_validates_invalid_arguments_and_writes_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out_file = tmp_path / "nested" / "arena_out.json"
    rc = main(
        [
            "--a",
            "bot:greedy",
            "--b",
            "bot:passive",
            "--num-seeds",
            "1",
            "--start-seed",
            "3",
            "--no-paired",
            "--max-turns",
            "2",
            "--json-out",
            str(out_file),
        ]
    )
    assert rc == 0
    captured = capsys.readouterr()
    assert "bot:greedy" in captured.out
    assert "bot:passive" in captured.out

    payload = json.loads(out_file.read_text(encoding="utf-8"))
    assert payload["total_games"] == 1
    assert payload["games"][0]["seed"] == 3
    assert payload["games"][0]["turns"] == 2
    assert payload["games"][0]["truncated"] is True


@pytest.mark.parametrize(
    "bad_argv",
    [
        ["--a", "bot:passive", "--b", "bot:passive", "--num-seeds", "0"],
        ["--a", "bot:passive", "--b", "bot:passive", "--max-turns", "0"],
        ["--a", "bot:unknown", "--b", "bot:passive", "--num-seeds", "1"],
    ],
)
def test_cli_main_rejects_invalid_inputs_cleanly(
    bad_argv: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc_info:
        main(bad_argv)
    assert exc_info.value.code != 0
    err = capsys.readouterr().err
    assert "Traceback" not in err
