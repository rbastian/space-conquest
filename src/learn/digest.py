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

- With 3-4 seats every per-seat part lists all seats (``Seats``, ``Homes``, totals, final
  stats). Old 2-seat logs give the lines above unchanged.
- When the log has ``message`` records: a ``Messages: <n> sent`` line and one line per message,
  ``T<turn> message <sender> -> <recipients|all>: <text>`` (turn it was sent; thinned last).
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

from ..utils.naming import player_display_names

MAX_DIGEST_CHARS = 40_000

# Longest plan line kept in a digest.
MAX_PLAN_LINE_CHARS = 400

_SEATS = ("p1", "p2")

# Longest message text kept in a digest line.
MAX_MESSAGE_LINE_CHARS = 400

# Droppable line kinds, the last to be thinned first.
_TOTALS, _COMBAT, _REBELLION, _LOSS, _PLAN, _MESSAGE = range(6)
_KEEP = -1


def is_complete(records: Sequence[dict[str, Any]]) -> bool:
    """True when the records hold a ``match_start`` and a ``match_end`` record."""
    return {"match_start", "match_end"} <= {r["type"] for r in records}


def player_names(records: Sequence[dict[str, Any]]) -> set[str]:
    """The bare display name of each seat (no seat suffix). Reflect forbids these names too.

    Older logs have no ``display_names``; their names come from the controllers and seed.
    """
    start = next((r for r in records if r["type"] == "match_start"), None)
    if start is None:
        return set()
    labels = start.get("display_names") or player_display_names(
        start.get("controllers") or {}, start.get("seed", 42)
    )
    names = {label.removesuffix(f" ({seat.upper()})") for seat, label in labels.items()}
    for identity in (start.get("identities") or {}).values():
        title = (identity.get("title") or "").strip()
        name = (identity.get("name") or "").strip()
        if name:
            names.add(name)
            if title:
                names.add(f"{title} {name}")
    return names


def star_names(records: Sequence[dict[str, Any]]) -> set[str]:
    """Every distinct non-blank star ``name`` in the ``ground_truth`` records and the
    step observations. Reflect forbids these names in written lessons."""
    names: set[str] = set()
    for record in records:
        if record["type"] == "ground_truth":
            stars = record["stars"]
        elif record["type"] == "step":
            stars = record["obs"]["stars"]
        else:
            continue
        names.update(star["name"] for star in stars if star["name"].strip())
    return names


def _seats(records: Sequence[dict[str, Any]]) -> tuple[str, ...]:
    """Seat ids of the match: the ``match_start`` controllers, else the two classic seats."""
    start = next((r for r in records if r["type"] == "match_start"), None)
    seats = tuple(sorted((start or {}).get("controllers") or ()))
    return seats or _SEATS


def build_digest(records: Sequence[dict[str, Any]]) -> str:
    """Return the digest text described in the module docstring.

    Raises ``ValueError`` when ``is_complete(records)`` is false.
    """
    if not is_complete(records):
        raise ValueError("trajectory needs both match_start and match_end records")
    start = next(r for r in records if r["type"] == "match_start")
    end = next(r for r in records if r["type"] == "match_end")
    steps = [r for r in records if r["type"] == "step"]
    truths = {r["turn"]: r for r in records if r["type"] == "ground_truth"}
    # A loaded game that was already over has no steps, so no known homes.
    homes = {s["player_id"]: s["obs"]["home_star"] for s in steps}
    names = {star["id"]: star["name"] for gt in truths.values() for star in gt["stars"]}

    seat_ids = _seats(records)
    seats = " ".join(f"{pid}={start['controllers'].get(pid, '?')}" for pid in seat_ids)
    header = [f"Seats: {seats}"]
    placed = [
        f"{pid}={homes[pid]} ({names.get(homes[pid], '?')})" if pid in homes else f"{pid}=?"
        for pid in seat_ids
    ]
    header.append(f"Homes: {' '.join(placed)}")
    messages = [r for r in records if r["type"] == "message"]
    if messages:
        header.append(f"Messages: {len(messages)} sent")

    # (turn, kind to thin by, text)
    body = [(turn, _TOTALS, _totals_line(gt, homes, seat_ids)) for turn, gt in truths.items()]
    body += _event_lines(steps, set(homes.values()))
    body += _plan_lines(steps)
    body += [(m["turn"], _MESSAGE, _message_line(m)) for m in messages]
    body.sort(key=lambda entry: entry[0])

    footer = [_decided_line(end, homes, truths, seat_ids)]
    footer += [
        f"Final stats {key}: {' '.join(f'{pid}={value.get(pid)}' for pid in seat_ids)}"
        for key, value in end["final_stats"].items()
    ]

    used = sum(len(line) + 1 for line in header + footer)
    middle = _fit(body, MAX_DIGEST_CHARS - used)
    return "".join(f"{line}\n" for line in header + middle + footer)


def _message_line(message: dict[str, Any]) -> str:
    to = "all" if message["broadcast"] else ",".join(message["recipients"])
    line = f"T{message['turn']} message {message['sender']} -> {to}: {message['text']}"
    return " ".join(line.split())[:MAX_MESSAGE_LINE_CHARS]


def _totals_line(truth: dict[str, Any], homes: dict[str, str], seat_ids: Sequence[str]) -> str:
    parts = []
    for pid in seat_ids:
        stars = sum(1 for s in truth["stars"] if s["owner"] == pid)
        ships = sum(s["stationed_ships"].get(pid, 0) for s in truth["stars"])
        ships += sum(f["ships"] for f in truth["fleets"] if f["owner"] == pid)
        garrison = sum(
            s["stationed_ships"].get(pid, 0) for s in truth["stars"] if s["id"] == homes.get(pid)
        )
        parts.append(f"{pid} stars={stars} ships={ships} home={garrison}")
    return f"T{truth['turn']} {' | '.join(parts)}"


def _event_lines(
    steps: Sequence[dict[str, Any]], home_stars: set[str]
) -> list[tuple[int, int, str]]:
    """One line per distinct combat, hyperspace loss and rebellion."""
    found: dict[tuple, tuple[int, int, str]] = {}
    for step in steps:
        turn, obs = step["turn"], step["obs"]
        for c in obs["combats_last_turn"]:
            key = (
                "combat",
                turn,
                c["star_id"],
                c["attacker"],
                c["defender"],
                c["attacker_ships"],
                c["defender_ships"],
            )
            line = (
                f"T{turn} combat at {c['star_id']} ({c['star_name']}): "
                f"{c['attacker']} {c['attacker_ships']} vs {c['defender']} {c['defender_ships']}, "
                f"winner {c['winner'] or 'tie'}, "
                f"survivors {c['attacker_survivors']}/{c['defender_survivors']}"
            )
            found[key] = (turn, _KEEP if c["star_id"] in home_stars else _COMBAT, line)
        for h in obs["hyperspace_losses_last_turn"]:
            line = (
                f"T{turn} hyperspace loss: {h['owner']} lost {h['ships']} ships "
                f"({h['origin']}->{h['dest']})"
            )
            found[("loss", turn, h["fleet_id"])] = (turn, _LOSS, line)
        for r in obs["rebellions_last_turn"]:
            line = (
                f"T{turn} rebellion at {r['star']} ({r['star_name']}): {r['owner']} garrison "
                f"{r['garrison_before']} vs {r['rebel_ships']} rebels, {r['outcome']}"
            )
            found[("rebellion", turn, r["star"])] = (turn, _REBELLION, line)
    return list(found.values())


def _plan_lines(steps: Sequence[dict[str, Any]]) -> list[tuple[int, int, str]]:
    """A line each time a seat's logged strategy changes."""
    lines = []
    previous: dict[str, str] = {}
    for step in steps:
        plan = (step.get("meta") or {}).get("plan")
        if not plan or plan.get("strategy") is None:
            continue
        turn, pid, strategy = step["turn"], step["player_id"], str(plan["strategy"])
        if previous.get(pid) == strategy:
            continue
        previous[pid] = strategy
        threats = "; ".join(str(t) for t in plan.get("threats") or [])
        intents = "; ".join(_intent_text(i) for i in plan.get("intents") or [])
        line = f"T{turn} {pid} plan: {strategy} | threats: {threats} | intents: {intents}"
        # Model text may hold newlines; a plan stays on one line.
        lines.append((turn, _PLAN, " ".join(line.split())[:MAX_PLAN_LINE_CHARS]))
    return lines


def _intent_text(intent: Any) -> str:
    if not isinstance(intent, dict):
        return str(intent)
    reason = intent.get("reason")
    return f"{intent.get('action', '')}" + (f" ({reason})" if reason else "")


def _decided_line(
    end: dict[str, Any],
    homes: dict[str, str],
    truths: dict[int, dict[str, Any]],
    seat_ids: Sequence[str] = _SEATS,
) -> str:
    winner = end["winner"]
    truncated = "true" if end["truncated"] else "false"
    line = f"Decided: winner={winner or 'none'} turn={end['turns']} truncated={truncated}"
    others = [pid for pid in seat_ids if pid != winner]
    loser = others[0] if len(seat_ids) == 2 and len(others) == 1 else None
    if loser not in homes:
        return line
    home = homes[loser]
    line += f" loser_home={home}"
    if not truths:
        return line
    # The deciding battle is in no observation; show what led up to it.
    turn = max(truths)
    truth = truths[turn]
    garrison = sum(s["stationed_ships"].get(loser, 0) for s in truth["stars"] if s["id"] == home)
    inbound = [
        f"{f['ships']} ships {f['dist_remaining']} turns out"
        for f in truth["fleets"]
        if f["owner"] == winner and f["dest"] == home
    ]
    return (
        f"{line}; at T{turn} loser home garrison {garrison}, "
        f"winner fleets bound for it: {', '.join(inbound) or 'none'}"
    )


def _fit(body: Sequence[tuple[int, int, str]], budget: int) -> list[str]:
    """The body lines that fit ``budget`` characters, newlines included.

    Lines marked ``_KEEP`` always stay. The other kinds take the remaining room in
    priority order; a kind that does not fit whole keeps every n-th line, so what is
    left still spans the game.
    """
    kept = {i for i, (_, kind, _) in enumerate(body) if kind == _KEEP}
    budget -= sum(len(body[i][2]) + 1 for i in kept)
    for wanted in (_TOTALS, _COMBAT, _REBELLION, _LOSS, _PLAN, _MESSAGE):
        group = [i for i, (_, kind, _) in enumerate(body) if kind == wanted]
        for stride in range(1, len(group) + 1):
            chosen = group[::stride]
            size = sum(len(body[i][2]) + 1 for i in chosen)
            if size <= budget:
                kept.update(chosen)
                budget -= size
                break
    return [text for i, (_, _, text) in enumerate(body) if i in kept]
