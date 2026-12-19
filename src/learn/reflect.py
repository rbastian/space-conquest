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

1. Load each path with ``load_trajectory``. A path that cannot be read or parsed, or
   whose records are not ``digest.is_complete``, is skipped with a warning on ``err``
   that names the path. No usable path: message on ``err``, return 1, reviewer never
   called, file untouched.
2. ``current = lessons.load_lessons(lessons_path)`` (missing or empty file: ``[]``).
3. ``system, user = build_review_request(current, digests)`` with
   ``digests = [digest.build_digest(records) for each usable path]`` in argument order;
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

import sys
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Any, TextIO

DEFAULT_MODEL = "opus"

# Model ids with this prefix go to OpenAI; everything else to Anthropic.
OPENAI_PREFIX = "openai:"

# One reviewer model call: (system_prompt, user_message) -> the model's reply text.
Reviewer = Callable[[str, str], str]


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
    raise NotImplementedError


def validate_reply(reply: str, forbidden_names: Iterable[str]) -> tuple[list[str], list[str]]:
    """Return ``(bullets, errors)`` for a reviewer reply; ``errors == []`` means valid.

    ``bullets = lessons.parse_lessons(reply)``. One human-readable error string each for:
    no bullets; more than ``lessons.MAX_BULLETS`` bullets; ``render_lessons(bullets)``
    longer than ``lessons.MAX_WRITE_CHARS`` characters or raising ``LessonsError``; each
    forbidden name found in a bullet as a whole word or phrase, case-insensitive (the
    error names it); each coordinate pair like ``(3, 7)`` or ``(3,7)`` (the error quotes it).
    """
    raise NotImplementedError


def build_review_request(current: Sequence[str], digests: Sequence[str]) -> tuple[str, str]:
    """Return ``(system, user)`` for the reviewer.

    ``system`` states the task and rules: return the complete revised list as ``"- "``
    lines (merge, reword, drop, add), at most ``MAX_BULLETS`` bullets and
    ``MAX_WRITE_CHARS`` characters, general strategy only (no star names or IDs, no
    coordinates, nothing specific to one seed or map). ``user`` contains every current
    lesson as a ``"- <lesson>"`` line (or says there are none yet) and every digest
    verbatim, in order.
    """
    raise NotImplementedError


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
    raise NotImplementedError


def main(argv: Sequence[str] | None = None, *, reviewer: Reviewer | None = None) -> int:
    """CLI entry point; ``reviewer`` is injected by tests instead of ``make_reviewer``.

    Prints to ``sys.stdout``/``sys.stderr`` (looked up at call time). Returns the exit code.
    """
    raise NotImplementedError


if __name__ == "__main__":
    raise SystemExit(main())
