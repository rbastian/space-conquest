"""Contract tests for the scon-hb2 logs piece: identities in the trajectory
match_start record, digest.player_names and reflect's forbidden names.

The identities dict is what naming.identity_records produces (runner side); here it
is written literally. See specs/identity_contract.md section 4.
"""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from src.env.arena import run_arena
from src.env.trajectory import TrajectoryLogger, load_trajectory
from src.learn import digest
from src.learn.lessons import LESSONS_PATH_ENV, render_lessons
from src.learn.reflect import run_reflect
from src.utils.naming import ADMIRAL_SURNAMES

IDENTITIES = {
    "p1": {"title": "Fleet Commander", "name": "Rex", "label": "Fleet Commander Rex (P1)"},
    "p2": {
        "title": "Emperor",
        "name": "Vale",
        "label": "Emperor Vale [Sonnet] (P2)",
        "meta": {"calls": 1, "input_tokens": 120, "output_tokens": 9},
    },
}
LABELS = {"p1": "Fleet Commander Rex (P1)", "p2": "Emperor Vale [Sonnet] (P2)"}
SPECS = {"p1": "human", "p2": "claude:v1"}


def start_record(path: Path, **kwargs) -> dict:
    with TrajectoryLogger(path) as log:
        log.log_match_start("g1", 7, "corners", 150, "sparse", SPECS, LABELS, **kwargs)
    (record,) = load_trajectory(path)
    return record


def test_match_start_carries_identities(tmp_path):
    record = start_record(tmp_path / "t.jsonl", identities=IDENTITIES)
    assert record["identities"] == IDENTITIES
    assert record["display_names"] == LABELS


def test_match_start_without_identities_is_unchanged(tmp_path):
    record = start_record(tmp_path / "t.jsonl")
    assert "identities" not in record
    assert set(record) == {
        "type",
        "schema_version",
        "game_id",
        "timestamp",
        "seed",
        "home_placement",
        "max_turns",
        "reward_mode",
        "controllers",
        "display_names",
    }


def test_player_names_include_chosen_names_and_title_plus_name():
    records = [
        {
            "type": "match_start",
            "seed": 7,
            "controllers": SPECS,
            "display_names": LABELS,
            "identities": IDENTITIES
            | {"p3": {"title": "Warlord", "name": "", "label": "Warlord [Hydrogen] (P3)"}},
        }
    ]
    names = digest.player_names(records)
    assert {"Rex", "Fleet Commander Rex", "Vale", "Emperor Vale"} <= names
    assert "" not in names
    assert "Emperor" not in names and "Fleet Commander" not in names


def test_player_names_of_old_logs_are_unchanged():
    records = [{"type": "match_start", "seed": 7, "controllers": SPECS, "display_names": {}}]
    assert digest.player_names(records) == digest.player_names(
        [{"type": "match_start", "seed": 7, "controllers": SPECS}]
    )


# --- reflect (AC8) ----------------------------------------------------------------------


class Reviewer:
    def __init__(self, *replies: str) -> None:
        self.replies = list(replies)

    def __call__(self, system: str, user: str) -> str:
        return self.replies.pop(0)


@pytest.fixture
def named_trajectory(tmp_path, monkeypatch) -> Path:
    monkeypatch.delenv(LESSONS_PATH_ENV, raising=False)
    out = tmp_path / "runs"
    run_arena("bot:greedy", "bot:greedy", seeds=[3], paired=False, trajectory_dir=out)
    (path,) = out.iterdir()
    records = load_trajectory(path)
    records[0]["identities"] = {
        "p1": {"title": "Emperor", "name": "Vale", "label": "Emperor Vale [Sonnet] (P1)"},
        "p2": {"title": "Regent", "name": "Ashe Morrow", "label": "Regent Ashe Morrow (P2)"},
    }
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    return path


def reflect(path: Path, tmp_path: Path, *replies: str) -> tuple[int, str]:
    lessons = tmp_path / "lessons.md"
    lessons.write_text(render_lessons(["Old lesson."]), encoding="utf-8")
    err = io.StringIO()
    code = run_reflect(
        [path], reviewer=Reviewer(*replies), lessons_path=lessons, out=io.StringIO(), err=err
    )
    return code, err.getvalue()


@pytest.mark.parametrize("named", ["Vale", "Emperor Vale", "ashe morrow", "Ashe Morrow"])
def test_reflect_refuses_lessons_naming_a_chosen_player(named_trajectory, tmp_path, named):
    bad = f"- Watch how {named} expands early.\n"
    code, err = reflect(named_trajectory, tmp_path, bad, bad)
    assert code == 1
    assert "lessons must not name" in err


def test_reflect_still_refuses_admiral_surnames(named_trajectory, tmp_path):
    bad = f"- Watch how {ADMIRAL_SURNAMES[0]} expands early.\n"
    code, _ = reflect(named_trajectory, tmp_path, bad, bad)
    assert code == 1


def test_reflect_allows_titles_alone(named_trajectory, tmp_path):
    good = "- An emperor or a regent should keep a home garrison.\n"
    code, err = reflect(named_trajectory, tmp_path, good)
    assert code == 0, err
