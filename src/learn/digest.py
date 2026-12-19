"""Deterministic compact text digest of one trajectory log (scon-e9i contract).

Input: the records of one match as returned by ``src.env.trajectory.load_trajectory``
(``match_start``, then per turn one ``ground_truth`` and one ``step`` per seat, then
``match_end``). Output: plain text for the reviewer model in ``src.learn.reflect``.
No model is called; the same records always give the same text.

Turn numbers. ``T<n>`` is the ``turn`` of the record the fact comes from: for totals,
the ``ground_truth`` record of turn n (state the players saw before ordering); for
combats, hyperspace losses and rebellions, the ``step`` record of turn n whose ``obs``
reported them (``combats_last_turn`` etc.); for plans, the ``step`` record of turn n
whose ``meta["plan"]`` holds the plan the seat finished turn n with.

Required lines (each on its own line, at the start of the line, one ``\\n`` each; other
free-form lines may be added, e.g. a map table):

- ``Seats: p1=<spec> p2=<spec>`` from ``match_start["controllers"]``.
- ``Homes: p1=<star_id> (<star_name>) p2=<star_id> (<star_name>)``; ids from the
  seats' ``obs["home_star"]``, names from ``ground_truth`` stars.
- One totals line per distinct ground-truth turn (the last record wins on a repeat)::

      T<n> p1 stars=<a> ships=<b> home=<c> | p2 stars=<d> ships=<e> home=<f>

  ``stars``: stars with ``owner == pid``; ``ships``: sum of ``stationed_ships[pid]`` over
  all stars plus ``ships`` of fleets with ``owner == pid``; ``home``:
  ``stationed_ships[pid]`` at that seat's home star (0 when absent).
- One line per distinct combat, keyed on (turn, star_id, attacker, defender,
  attacker_ships, defender_ships), so a combat both seats saw appears once::

      T<n> combat at <star_id> (<star_name>): <attacker> <attacker_ships> vs <defender> <defender_ships>, winner <attacker|defender|tie>, survivors <a>/<d>

- One line per distinct hyperspace loss, keyed on (turn, fleet_id)::

      T<n> hyperspace loss: <owner> lost <ships> ships (<origin>-><dest>)

- One line per distinct rebellion, keyed on (turn, star)::

      T<n> rebellion at <star> (<star_name>): <owner> garrison <garrison_before> vs <rebel_ships> rebels, <outcome>

- A plan line for a seat whenever its ``meta["plan"]["strategy"]`` differs from the
  previous strategy logged for that seat (the first logged plan always counts); steps
  without ``meta``/``plan`` are skipped. At most 400 characters per line::

      T<n> <pid> plan: <strategy> | threats: ... | intents: ...

- ``Decided: winner=<p1|p2|none> turn=<match_end turns> truncated=<true|false>`` and,
  when there is a winner, `` loser_home=<star_id>``; it may add what the last
  ground-truth record shows about the loser's home garrison and the winner's fleets
  bound for it.
- One ``Final stats`` line per key of ``match_end["final_stats"]``::

      Final stats <key>: p1=<v> p2=<v>

Size: the result is at most ``MAX_DIGEST_CHARS`` characters. When the full text would
be longer, the digest drops or thins lines of its own choosing, but always keeps the
Seats, Homes, Decided and Final stats lines and every combat at either home star.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

MAX_DIGEST_CHARS = 40_000

# Longest plan line kept in a digest.
MAX_PLAN_LINE_CHARS = 400


def is_complete(records: Sequence[dict[str, Any]]) -> bool:
    """True when the records hold a ``match_start`` and a ``match_end`` record."""
    raise NotImplementedError


def star_names(records: Sequence[dict[str, Any]]) -> set[str]:
    """Every distinct non-blank star ``name`` in the ``ground_truth`` records and the
    step observations. Reflect forbids these names in written lessons."""
    raise NotImplementedError


def build_digest(records: Sequence[dict[str, Any]]) -> str:
    """Return the digest text described in the module docstring.

    Raises ``ValueError`` when ``is_complete(records)`` is false.
    """
    raise NotImplementedError
