"""scon-e9i: ``python -m src.learn.reflect`` rewrites the shared lessons file.

Interfaces in ``src.learn.reflect`` (module docstring), ``src.learn.lessons`` and
``src.learn.digest``. The reviewer is always a fake injected through
``main(argv, reviewer=...)`` or a fake SDK client passed to ``make_reviewer``. No test
calls the network, and every test points the lessons file at a temporary path.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anthropic
import openai
import pytest

from src.env.arena import run_arena
from src.env.trajectory import load_trajectory
from src.learn import reflect
from src.learn.digest import build_digest, star_names
from src.learn.lessons import (
    LESSONS_PATH_ENV,
    MAX_BULLETS,
    TITLE,
    load_lessons,
    render_lessons,
)
from src.learn.reflect import main, make_reviewer, validate_reply

ROOT = Path(__file__).resolve().parents[1]
OLD = ["Old lesson one.", "Old lesson two."]
NEW = ["Keep a home garrison that beats any enemy stack within two jumps.", "Scout early."]
GOOD_REPLY = "Here is the revised list:\n\n" + "\n".join(f"- {b}" for b in NEW) + "\n"


class FakeReviewer:
    def __init__(self, *replies: str | BaseException) -> None:
        self.replies = list(replies)
        self.calls: list[tuple[str, str]] = []

    def __call__(self, system: str, user: str) -> str:
        self.calls.append((system, user))
        item = self.replies.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    for name in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "OPENAI_BASE_URL", LESSONS_PATH_ENV):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(scope="module")
def trajectories(tmp_path_factory) -> list[Path]:
    """Two finished greedy games, in a fixed order."""
    paths = []
    for seed in (3, 1):
        out = tmp_path_factory.mktemp(f"seed{seed}")
        run_arena("bot:greedy", "bot:greedy", seeds=[seed], paired=False, trajectory_dir=out)
        (path,) = out.iterdir()
        paths.append(path)
    return paths


@pytest.fixture
def incomplete(tmp_path, trajectories) -> Path:
    path = tmp_path / "incomplete.jsonl"
    lines = trajectories[0].read_text(encoding="utf-8").splitlines()
    kept = [line for line in lines if json.loads(line)["type"] != "match_end"]
    path.write_text("\n".join(kept) + "\n", encoding="utf-8")
    return path


@pytest.fixture
def lessons_path(tmp_path) -> Path:
    path = tmp_path / "lessons" / "space_conquest.md"
    path.parent.mkdir()
    path.write_text(render_lessons(OLD), encoding="utf-8")
    return path


def forbidden(paths: list[Path]) -> set[str]:
    names: set[str] = set()
    for path in paths:
        names |= star_names(load_trajectory(path))
    return names


def run(paths, lessons: Path, reviewer, *extra: str) -> int:
    return main([*map(str, paths), "--lessons", str(lessons), *extra], reviewer=reviewer)


# --- Criterion 2: review request and write -------------------------------------------


def test_criterion_2_sends_current_lessons_and_both_digests_then_writes(
    trajectories, lessons_path, capsys
):
    fake = FakeReviewer(GOOD_REPLY)
    assert run(trajectories, lessons_path, fake) == 0
    assert len(fake.calls) == 1
    system, user = fake.calls[0]
    assert system.strip()
    for bullet in OLD:
        assert f"- {bullet}" in user
    for path in trajectories:
        assert build_digest(load_trajectory(path)) in user
    assert lessons_path.read_text(encoding="utf-8") == render_lessons(NEW)
    # Criterion 8: the written file round-trips through the players' loader.
    assert load_lessons(lessons_path) == NEW


def test_criterion_2_digests_are_sent_in_argument_order(trajectories, lessons_path):
    fake = FakeReviewer(GOOD_REPLY)
    assert run(trajectories, lessons_path, fake) == 0
    user = fake.calls[0][1]
    first, second = (build_digest(load_trajectory(p)) for p in trajectories)
    assert user.index(first) < user.index(second)


def test_criterion_2_dry_run_prints_the_diff_and_leaves_the_file(
    trajectories, lessons_path, capsys
):
    before = lessons_path.read_bytes()
    assert run(trajectories, lessons_path, FakeReviewer(GOOD_REPLY), "--dry-run") == 0
    assert lessons_path.read_bytes() == before
    out = capsys.readouterr().out.splitlines()
    assert any(line.startswith("--- ") for line in out)
    assert any(line.startswith("+++ ") for line in out)
    assert f"-- {OLD[0]}" in out
    assert f"+- {NEW[0]}" in out


def test_criterion_2_system_prompt_states_the_rules(trajectories, lessons_path):
    fake = FakeReviewer(GOOD_REPLY)
    run(trajectories, lessons_path, fake)
    system = fake.calls[0][0]
    assert str(MAX_BULLETS) in system
    assert "2000" in system.replace(",", "")


# --- Criterion 3: validation and one retry -------------------------------------------


def bad_replies(names: set[str]) -> dict[str, str]:
    name = sorted(names)[0]
    return {
        "too_many": "\n".join(f"- Lesson number {i}." for i in range(MAX_BULLETS + 1)),
        "too_long": "\n".join(f"- {'x' * 200} {i}" for i in range(10)),
        "star_name": f"- Always hold {name} early.\n- Scout first.",
        "star_name_lower": f"- Always hold {name.lower()} early.",
        "coordinates": "- Stage fleets near (3, 7) before attacking.",
        "coordinates_tight": "- Stage fleets near (3,7) before attacking.",
        "no_bullets": "I have no lessons to offer.",
    }


@pytest.mark.parametrize(
    "kind",
    [
        "too_many",
        "too_long",
        "star_name",
        "star_name_lower",
        "coordinates",
        "coordinates_tight",
        "no_bullets",
    ],
)
def test_criterion_3_validate_reply_flags_each_violation(trajectories, kind):
    names = forbidden(trajectories)
    bullets, errors = validate_reply(bad_replies(names)[kind], names)
    assert errors, kind
    assert all(isinstance(e, str) and e.strip() for e in errors)


def test_criterion_3_validate_reply_accepts_a_good_reply(trajectories):
    assert validate_reply(GOOD_REPLY, forbidden(trajectories)) == (NEW, [])


def test_criterion_3_star_names_match_whole_words_only():
    bullets, errors = validate_reply("- Vegans and naosophy are fine.", {"Vega", "Naos"})
    assert errors == []
    _, errors = validate_reply("- Do not overextend toward Kappa Phoenicis.", {"Kappa Phoenicis"})
    assert errors and "Kappa Phoenicis" in " ".join(errors)


@pytest.mark.parametrize("kind", ["too_many", "too_long", "star_name", "coordinates"])
def test_criterion_3_retry_once_with_the_errors_then_write(trajectories, lessons_path, kind):
    names = forbidden(trajectories)
    bad = bad_replies(names)[kind]
    fake = FakeReviewer(bad, GOOD_REPLY)
    assert run(trajectories, lessons_path, fake) == 0
    assert len(fake.calls) == 2
    first_system, first_user = fake.calls[0]
    second_system, second_user = fake.calls[1]
    assert second_system == first_system
    assert first_user in second_user
    for error in validate_reply(bad, names)[1]:
        assert error in second_user
    assert load_lessons(lessons_path) == NEW


@pytest.mark.parametrize("kind", ["too_many", "star_name", "coordinates", "no_bullets"])
def test_criterion_3_two_bad_replies_exit_non_zero_and_leave_the_file(
    trajectories, lessons_path, capsys, kind
):
    bad = bad_replies(forbidden(trajectories))[kind]
    before = lessons_path.read_bytes()
    fake = FakeReviewer(bad, bad, GOOD_REPLY)
    assert run(trajectories, lessons_path, fake) != 0
    assert len(fake.calls) == 2
    assert lessons_path.read_bytes() == before
    assert capsys.readouterr().err.strip()


def test_criterion_3_reviewer_exception_exits_non_zero_and_leaves_the_file(
    trajectories, lessons_path
):
    before = lessons_path.read_bytes()
    assert run(trajectories, lessons_path, FakeReviewer(RuntimeError("API down"))) != 0
    assert lessons_path.read_bytes() == before


# --- Criterion 4: first run ------------------------------------------------------------


@pytest.mark.parametrize("content", [None, ""])
def test_criterion_4_missing_or_empty_file_is_no_lessons(tmp_path, trajectories, content):
    path = tmp_path / "new_dir" / "space_conquest.md"
    if content is not None:
        path.parent.mkdir()
        path.write_text(content, encoding="utf-8")
    fake = FakeReviewer(GOOD_REPLY)
    assert run(trajectories, path, fake) == 0
    text = path.read_text(encoding="utf-8")
    assert text.splitlines()[0] == TITLE
    assert load_lessons(path) == NEW
    assert "- Old lesson" not in fake.calls[0][1]


def test_criterion_4_default_path_follows_the_env_override(monkeypatch, tmp_path, trajectories):
    path = tmp_path / "env_lessons.md"
    monkeypatch.setenv(LESSONS_PATH_ENV, str(path))
    assert main([str(p) for p in trajectories], reviewer=FakeReviewer(GOOD_REPLY)) == 0
    assert load_lessons(path) == NEW


# --- Criterion 5: incomplete trajectories ------------------------------------------------


def test_criterion_5_incomplete_logs_are_skipped_with_a_warning(
    trajectories, incomplete, lessons_path, capsys
):
    fake = FakeReviewer(GOOD_REPLY)
    assert run([incomplete, trajectories[1]], lessons_path, fake) == 0
    assert str(incomplete) in capsys.readouterr().err
    user = fake.calls[0][1]
    assert build_digest(load_trajectory(trajectories[1])) in user


def test_criterion_5_no_usable_log_exits_without_calling_the_model(
    tmp_path, incomplete, lessons_path
):
    missing = tmp_path / "missing.jsonl"
    garbage = tmp_path / "garbage.jsonl"
    garbage.write_text("not json\n", encoding="utf-8")
    before = lessons_path.read_bytes()
    fake = FakeReviewer(GOOD_REPLY)
    assert run([incomplete, missing, garbage], lessons_path, fake) != 0
    assert fake.calls == []
    assert lessons_path.read_bytes() == before


# --- Criterion 6: models and keys --------------------------------------------------------


def test_criterion_6_default_model_is_opus():
    assert reflect.DEFAULT_MODEL == "opus"


@pytest.mark.parametrize(
    "model, key", [("opus", "ANTHROPIC_API_KEY"), ("openai:sol", "OPENAI_API_KEY")]
)
def test_criterion_6_missing_key_is_a_clear_error(monkeypatch, model, key):
    other = "OPENAI_API_KEY" if key == "ANTHROPIC_API_KEY" else "ANTHROPIC_API_KEY"
    monkeypatch.setenv(other, "test-key-not-real")
    with pytest.raises(ValueError, match=key):
        make_reviewer(model)


def test_criterion_6_empty_openai_model_is_rejected(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-real")
    with pytest.raises(ValueError):
        make_reviewer("openai:")


def test_criterion_6_main_without_key_fails_before_any_work(tmp_path, capsys):
    lessons = tmp_path / "lessons.md"
    missing_traj = tmp_path / "never_read.jsonl"
    code = main([str(missing_traj), "--lessons", str(lessons), "--model", "opus"])
    assert code != 0
    err = capsys.readouterr().err
    assert "ANTHROPIC_API_KEY" in err
    assert str(missing_traj) not in err
    assert not lessons.exists()


def test_criterion_6_keys_present_build_without_network(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-real")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-real")
    monkeypatch.setattr(anthropic, "Anthropic", lambda *a, **k: SimpleNamespace())
    monkeypatch.setattr(openai, "OpenAI", lambda *a, **k: SimpleNamespace())
    assert callable(make_reviewer("opus"))
    assert callable(make_reviewer("openai:astra"))


class _FakeAnthropic:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.messages = self

    def create(self, **kwargs: Any) -> Any:
        self.requests.append(kwargs)
        return SimpleNamespace(
            content=[
                SimpleNamespace(type="text", text="- First."),
                SimpleNamespace(type="text", text="\n- Second."),
            ]
        )


class _FakeOpenAI:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.responses = self

    def create(self, **kwargs: Any) -> Any:
        self.requests.append(kwargs)
        return SimpleNamespace(output_text="- Only.")


def test_criterion_6_claude_reviewer_sends_system_and_user_to_the_resolved_model():
    client = _FakeAnthropic()
    reply = make_reviewer("opus", client=client)("SYSTEM TEXT", "USER TEXT")
    assert reply.splitlines() == ["- First.", "- Second."]
    (request,) = client.requests
    assert request["model"] == "claude-opus-5-5"
    assert "SYSTEM TEXT" in json.dumps(request["system"])
    assert request["messages"] == [{"role": "user", "content": "USER TEXT"}]
    assert isinstance(request["max_tokens"], int) and request["max_tokens"] > 0


def test_criterion_6_openai_reviewer_sends_instructions_and_input():
    client = _FakeOpenAI()
    reply = make_reviewer("openai:sol", client=client)("SYSTEM TEXT", "USER TEXT")
    assert reply == "- Only."
    (request,) = client.requests
    assert request["model"] == "gpt-6.2-sol"
    assert request["instructions"] == "SYSTEM TEXT"
    assert request["input"] == "USER TEXT"


# --- Criterion 7: diff, never git ---------------------------------------------------------


def test_criterion_7_prints_a_diff_and_never_spawns_processes(
    monkeypatch, trajectories, lessons_path, capsys
):
    def forbidden_call(*_args, **_kwargs):
        raise AssertionError("reflect must not run subprocesses")

    monkeypatch.setattr(subprocess, "run", forbidden_call)
    monkeypatch.setattr(subprocess, "Popen", forbidden_call)
    monkeypatch.setattr(os, "system", forbidden_call)
    assert run(trajectories, lessons_path, FakeReviewer(GOOD_REPLY)) == 0
    out = capsys.readouterr().out.splitlines()
    assert any(line.startswith("--- ") for line in out)
    assert f"+- {NEW[1]}" in out


def test_module_runs_as_a_command():
    result = subprocess.run(
        [sys.executable, "-m", "src.learn.reflect", "--help"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0
    for flag in ("--model", "--lessons", "--dry-run"):
        assert flag in result.stdout
