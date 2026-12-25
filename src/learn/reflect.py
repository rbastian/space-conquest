"""``uv run python -m src.learn.reflect``: review finished games, rewrite the lessons file.

scon-e9i contract. Usage::

    python -m src.learn.reflect TRAJ.jsonl [TRAJ.jsonl ...] [--model opus]
                                [--lessons PATH] [--dry-run]

- ``--model``: a Claude alias or ID (``claude_common.resolve_model``; default
  ``DEFAULT_MODEL``) or ``openai:<alias-or-id>`` (``openai_common.resolve_model``).
- ``--lessons``: lessons file; default ``lessons.resolve_lessons_path()`` (so
  ``$SPACE_CONQUEST_LESSONS`` applies, then ``lessons/space_conquest.md``).
- ``--dry-run``: print the diff, do not write the file.

Flow of ``main``:

1. Parse arguments. If no reviewer was injected, ``make_reviewer(args.model)``; a
   ``ValueError`` (missing API key, bad model) is printed to stderr and ``main`` returns
   2 before reading any trajectory.
2. ``run_reflect``.

Flow of ``run_reflect`` (returns the exit code):

1. Load each path with ``load_trajectory``. A path that cannot be read or parsed is
   skipped with a warning on ``err`` that names the path. game.py appends to its log, so
   one file can hold several games: the records are split by ``game_id`` (in order of
   first appearance) and each game is digested on its own. A game whose records are not
   ``digest.is_complete`` (e.g. quit partway) is skipped with a warning that names the
   path. No usable game: message on ``err``, return 1, reviewer never called, file
   untouched.
2. ``current = lessons.load_lessons(lessons_path)`` (missing or empty file: ``[]``).
3. ``system, user = build_review_request(current, digests)`` with
   ``digests = [digest.build_digest(records) for each usable game]`` in argument order,
   then file order;
   ``forbidden = union of digest.star_names(records)``.
4. ``reply = reviewer(system, user)``; ``bullets, errors = validate_reply(reply, forbidden)``.
   On errors, call the reviewer once more with the same system prompt and ``user`` plus
   a feedback section that contains every error string verbatim. Errors again: print
   them on ``err``, return 1, file untouched. An exception raised by the reviewer: print
   it on ``err``, return 1, file untouched.
5. ``new_text = lessons.render_lessons(bullets)``. Print to ``out`` a unified diff
   (``difflib.unified_diff``) of the old file text (``""`` if missing) against
   ``new_text``, with ``---``/``+++`` header lines; no diff body when unchanged.
6. Unless ``dry_run``, create parent directories and write ``new_text`` (UTF-8). Return 0.

The command never runs git or any other subprocess; rbastian reviews and commits.
"""

from __future__ import annotations

import argparse
import difflib
import os
import re
import sys
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Any, TextIO

import anthropic
import openai

from ..env.trajectory import load_trajectory
from ..players import claude_common, openai_common
from ..utils.naming import ADMIRAL_SURNAMES
from . import digest, lessons

DEFAULT_MODEL = "opus"

# Model ids with this prefix go to OpenAI; everything else to Anthropic.
OPENAI_PREFIX = "openai:"

# One reviewer model call: (system_prompt, user_message) -> the model's reply text.
Reviewer = Callable[[str, str], str]

# Reply budget for one Anthropic review; the list itself is far shorter, the rest is
# room for thinking.
MAX_REPLY_TOKENS = 16_000

_COORDINATES = re.compile(r"\(\s*\d+\s*,\s*\d+\s*\)")


def make_reviewer(model: str = DEFAULT_MODEL, client: Any | None = None) -> Reviewer:
    """Build the reviewer for ``model``.

    Anthropic (any model not starting with ``OPENAI_PREFIX``): one
    ``client.messages.create(model=resolve_model(model), system=..., messages=[{"role":
    "user", "content": user}], max_tokens=...)`` per call; the reply is the text of its
    ``text`` content blocks joined. OpenAI: one ``client.responses.create(model=
    resolve_model(rest), instructions=system, input=user)`` per call; the reply is
    ``response.output_text``.

    With ``client=None`` the provider's key must be set and non-blank
    (``ANTHROPIC_API_KEY`` or ``OPENAI_API_KEY``), else ``ValueError`` naming that
    variable; the SDK client (``anthropic.Anthropic()`` / ``openai.OpenAI(api_key=...,
    base_url="https://api.openai.com/v1")``) is built here, without a network call.
    ``"openai:"`` with an empty model raises ``ValueError``.
    """
    if model.startswith(OPENAI_PREFIX):
        openai_model = openai_common.resolve_model(model.removeprefix(OPENAI_PREFIX))
        openai_client: Any = client
        if openai_client is None:
            # Do not let OPENAI_BASE_URL redirect the key to another provider.
            openai_client = openai.OpenAI(
                api_key=_require_key("OPENAI_API_KEY"), base_url="https://api.openai.com/v1"
            )

        def review_openai(system: str, user: str) -> str:
            response = openai_client.responses.create(
                model=openai_model, instructions=system, input=user
            )
            return response.output_text

        return review_openai

    claude_model = claude_common.resolve_model(model)
    claude_client: Any = client
    if claude_client is None:
        _require_key("ANTHROPIC_API_KEY")
        claude_client = anthropic.Anthropic()

    def review_claude(system: str, user: str) -> str:
        response = claude_client.messages.create(
            model=claude_model,
            system=system,
            messages=[{"role": "user", "content": user}],
            max_tokens=MAX_REPLY_TOKENS,
        )
        return "".join(block.text for block in response.content if block.type == "text")

    return review_claude


def _require_key(variable: str) -> str:
    key = os.environ.get(variable, "").strip()
    if not key:
        raise ValueError(f"{variable} must be set and non-empty.")
    return key


def validate_reply(reply: str, forbidden_names: Iterable[str]) -> tuple[list[str], list[str]]:
    """Return ``(bullets, errors)`` for a reviewer reply; ``errors == []`` means valid.

    ``bullets = lessons.parse_lessons(reply)``. One human-readable error string each for:
    no bullets; more than ``lessons.MAX_BULLETS`` bullets; ``render_lessons(bullets)``
    longer than ``lessons.MAX_WRITE_CHARS`` characters or raising ``LessonsError``; each
    forbidden name found in a bullet as a whole word or phrase, case-insensitive (the
    error names it); each coordinate pair like ``(3, 7)`` or ``(3,7)`` (the error quotes it).
    """
    bullets = lessons.parse_lessons(reply)
    errors: list[str] = []
    if not bullets:
        errors.append('The reply has no lessons: give each one as a line starting with "- ".')
    if len(bullets) > lessons.MAX_BULLETS:
        errors.append(f"Too many lessons: {len(bullets)}, the limit is {lessons.MAX_BULLETS}.")
    try:
        length = len(lessons.render_lessons(bullets))
    except lessons.LessonsError as exc:
        errors.append(str(exc))
    else:
        if length > lessons.MAX_WRITE_CHARS:
            errors.append(
                f"The lessons file would be {length} characters, "
                f"the limit is {lessons.MAX_WRITE_CHARS}."
            )
    text = "\n".join(bullets)
    for name in sorted(forbidden_names):
        if re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text, re.IGNORECASE):
            errors.append(f"A lesson names {name!r}; lessons must not name stars or players.")
    for pair in dict.fromkeys(_COORDINATES.findall(text)):
        errors.append(f"A lesson has the coordinates {pair}; lessons must not use coordinates.")
    return bullets, errors


def build_review_request(current: Sequence[str], digests: Sequence[str]) -> tuple[str, str]:
    """Return ``(system, user)`` for the reviewer.

    ``system`` states the task and rules: return the complete revised list as ``"- "``
    lines (merge, reword, drop, add), at most ``MAX_BULLETS`` bullets and
    ``MAX_WRITE_CHARS`` characters, general strategy only (no star names or IDs, no
    coordinates, nothing specific to one seed or map). ``user`` contains every current
    lesson as a ``"- <lesson>"`` line (or says there are none yet) and every digest
    verbatim, in order.
    """
    system = (
        "You review finished games of Space Conquest, a two-player strategy game, and "
        "maintain the list of lessons that future AI players read before they play.\n"
        "Rules:\n"
        "- Reply with the complete revised list, one lesson per line, each line starting "
        'with "- ". The reply replaces the old list: merge, reword, drop and add lessons '
        "as the games justify.\n"
        f"- At most {lessons.MAX_BULLETS} lessons and {lessons.MAX_WRITE_CHARS} characters "
        "in total.\n"
        "- General strategy only: no star names or star IDs, no coordinates, and nothing "
        "specific to one seed or map."
    )
    listed = "\n".join(f"- {lesson}" for lesson in current) or "There are no lessons yet."
    parts = [f"Current lessons:\n{listed}"]
    parts += [f"Game {number}:\n{text}" for number, text in enumerate(digests, start=1)]
    return system, "\n\n".join(parts)


def _split_games(records: Sequence[dict[str, Any]]) -> list[tuple[Any, list[dict[str, Any]]]]:
    """Group records by ``game_id``, keeping file order within and across games."""
    games: dict[Any, list[dict[str, Any]]] = {}
    for record in records:
        games.setdefault(record["game_id"], []).append(record)
    return list(games.items())


def run_reflect(
    paths: Sequence[Path],
    *,
    reviewer: Reviewer,
    lessons_path: Path,
    dry_run: bool = False,
    out: TextIO = sys.stdout,
    err: TextIO = sys.stderr,
) -> int:
    """Run steps 1-6 of the module docstring and return the exit code (0 success, 1 failure)."""
    digests: list[str] = []
    forbidden: set[str] = set(ADMIRAL_SURNAMES)
    for path in paths:
        try:
            games = _split_games(load_trajectory(path))
            usable: list[tuple[str, set[str]]] = []
            for game_id, records in games:
                if not digest.is_complete(records):
                    label = f" game {game_id}" if len(games) > 1 else ""
                    print(f"warning: skipping {path}{label}: not a complete game", file=err)
                    continue
                names = digest.star_names(records) | digest.player_names(records)
                usable.append((digest.build_digest(records), names))
        # The last three: valid JSON that is not shaped like a trajectory.
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            print(f"warning: skipping {path}: {type(exc).__name__}: {exc}", file=err)
            continue
        for text, names in usable:
            digests.append(text)
            forbidden |= names
    if not digests:
        print("error: no usable trajectory", file=err)
        return 1

    try:
        current = lessons.load_lessons(lessons_path)
        old_text = lessons_path.read_text(encoding="utf-8") if lessons_path.exists() else ""
    except (OSError, ValueError) as exc:
        print(f"error: cannot read {lessons_path}: {exc}", file=err)
        return 1

    system, user = build_review_request(current, digests)
    message = user
    for _ in range(2):
        try:
            reply = reviewer(system, message)
        except Exception as exc:  # any provider failure leaves the file as it was
            print(f"error: reviewer failed: {type(exc).__name__}: {exc}", file=err)
            return 1
        bullets, errors = validate_reply(reply, forbidden)
        if not errors:
            break
        feedback = "\n".join(errors)
        message = (
            f"{user}\n\nYour previous reply was rejected:\n{feedback}\n"
            "Send the complete revised list again with these problems fixed."
        )
    else:
        print("error: the reviewer's reply was rejected twice:", file=err)
        print("\n".join(errors), file=err)
        return 1

    new_text = lessons.render_lessons(bullets)
    fromfile, tofile = f"a/{lessons_path.name}", f"b/{lessons_path.name}"
    diff = list(
        difflib.unified_diff(
            old_text.splitlines(), new_text.splitlines(), fromfile, tofile, lineterm=""
        )
    )
    # An unchanged file still gets its header lines.
    print("\n".join(diff or [f"--- {fromfile}", f"+++ {tofile}"]), file=out)
    if not dry_run:
        lessons_path.parent.mkdir(parents=True, exist_ok=True)
        lessons_path.write_text(new_text, encoding="utf-8", newline="\n")
    return 0


def main(argv: Sequence[str] | None = None, *, reviewer: Reviewer | None = None) -> int:
    """CLI entry point; ``reviewer`` is injected by tests instead of ``make_reviewer``.

    Prints to ``sys.stdout``/``sys.stderr`` (looked up at call time). Returns the exit code.
    """
    parser = argparse.ArgumentParser(
        prog="python -m src.learn.reflect",
        description="Review finished games and rewrite the shared lessons file.",
    )
    parser.add_argument(
        "trajectories", nargs="+", type=Path, metavar="TRAJ.jsonl", help="Finished game logs."
    )
    parser.add_argument(
        "--model",
        default=DEFAULT_MODEL,
        help=f"Claude alias or ID, or openai:<alias-or-id> (default: {DEFAULT_MODEL}).",
    )
    parser.add_argument(
        "--lessons",
        type=Path,
        metavar="PATH",
        help=f"Lessons file (default: ${lessons.LESSONS_PATH_ENV}, "
        f"else {os.path.relpath(lessons.DEFAULT_LESSONS_PATH)}).",
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="Print the diff, do not write the file."
    )
    args = parser.parse_args(argv)

    if reviewer is None:
        try:
            reviewer = make_reviewer(args.model)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
    return run_reflect(
        args.trajectories,
        reviewer=reviewer,
        lessons_path=lessons.resolve_lessons_path(args.lessons),
        dry_run=args.dry_run,
        out=sys.stdout,
        err=sys.stderr,
    )


if __name__ == "__main__":
    raise SystemExit(main())
