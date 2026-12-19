"""Review scon-e9i r1 #1: reflect mixes games that share one trajectory file.

game.py's --log-trajectory APPENDS match records ("Append match records to a JSONL
file."), so re-using a log path (README step 1 shows a fixed path, logs/game1.jsonl)
or quitting a TUI game and starting another with the same path leaves several games
in one file. reflect hands the whole file to build_digest as if it were one match:
the Seats/Decided lines come from the first game, totals per turn from the last one,
combats and plans from all of them. The reviewer model then learns from a game that
never happened.

The records here are real ones, written by the arena runner (bot vs bot); appending
two of its files is byte-for-byte what game.py does when given the same path twice.
"""

from __future__ import annotations

import io
from pathlib import Path

import pytest

from src.env.arena import _run_single_match
from src.env.trajectory import load_trajectory
from src.learn import digest, reflect


def _arena_game(tmp_path: Path, name: str, seed: int, slot: str) -> Path:
    out = tmp_path / name
    out.mkdir()
    _run_single_match("bot:greedy", "bot:passive", seed, slot, 60, "corners", out)  # ty: ignore[invalid-argument-type]
    (path,) = out.glob("*.jsonl")
    return path


@pytest.mark.parametrize("first_game_finished", [True, False])
def test_reviewer_never_sees_a_digest_that_mixes_two_games(tmp_path, first_game_finished):
    game1 = _arena_game(tmp_path, "g1", seed=11, slot="p1")
    game2 = _arena_game(tmp_path, "g2", seed=22, slot="p2")
    lines1 = game1.read_text().splitlines(keepends=True)
    if not first_game_finished:
        # Quit mid-game (no match_end), then a new game logged to the same path.
        lines1 = [line for line in lines1 if '"type": "match_end"' not in line]
    appended = tmp_path / "game1.jsonl"
    appended.write_text("".join(lines1) + game2.read_text())

    clean = {
        digest.build_digest(load_trajectory(game1)),
        digest.build_digest(load_trajectory(game2)),
    }

    seen: list[str] = []

    def fake_reviewer(system: str, user: str) -> str:
        seen.append(user)
        return "- Keep enough ships at home to hold it."

    reflect.run_reflect(
        [appended],
        reviewer=fake_reviewer,
        lessons_path=tmp_path / "lessons.md",
        dry_run=True,
        out=io.StringIO(),
        err=io.StringIO(),
    )

    # Either the file is skipped/split per game, or each digest the reviewer gets is
    # the digest of one real game. Never a blend of two.
    for user in seen:
        sections = user.split("\n\nGame ")[1:]
        for section in sections:
            body = section.split(":\n", 1)[1]
            assert body.rstrip("\n") in {d.rstrip("\n") for d in clean}, (
                "reviewer got a digest that is not the digest of any single game:\n"
                + body[:600]
            )
