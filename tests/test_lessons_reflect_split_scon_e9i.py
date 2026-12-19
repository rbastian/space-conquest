"""reflect splits a trajectory file that holds several games by game_id (scon-e9i r1-1)."""

from __future__ import annotations

import io
from pathlib import Path

import pytest

from src.env.arena import WinnerSlot, _run_single_match
from src.env.trajectory import load_trajectory
from src.learn import digest, reflect


def _arena_game(tmp_path: Path, name: str, seed: int, slot: WinnerSlot) -> Path:
    out = tmp_path / name
    out.mkdir()
    _run_single_match("bot:greedy", "bot:passive", seed, slot, 60, "corners", out)
    (path,) = out.glob("*.jsonl")
    return path


@pytest.mark.parametrize("first_game_finished", [True, False])
def test_each_game_in_an_appended_file_is_digested_on_its_own(tmp_path, first_game_finished):
    game1 = _arena_game(tmp_path, "g1", seed=11, slot="p1")
    game2 = _arena_game(tmp_path, "g2", seed=22, slot="p2")
    lines1 = game1.read_text().splitlines(keepends=True)
    if not first_game_finished:
        lines1 = [line for line in lines1 if '"type": "match_end"' not in line]
    appended = tmp_path / "game1.jsonl"
    appended.write_text("".join(lines1) + game2.read_text())

    expected = [digest.build_digest(load_trajectory(game2))]
    if first_game_finished:
        expected.insert(0, digest.build_digest(load_trajectory(game1)))

    seen: list[str] = []

    def fake_reviewer(system: str, user: str) -> str:
        seen.append(user)
        return "- Keep enough ships at home to hold it."

    err = io.StringIO()
    code = reflect.run_reflect(
        [appended],
        reviewer=fake_reviewer,
        lessons_path=tmp_path / "lessons.md",
        dry_run=True,
        out=io.StringIO(),
        err=err,
    )

    assert code == 0
    assert len(seen) == 1
    _, user = reflect.build_review_request([], expected)
    assert seen[0] == user
    if first_game_finished:
        assert err.getvalue() == ""
    else:
        assert "not a complete game" in err.getvalue()
        assert str(appended) in err.getvalue()
