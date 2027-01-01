"""Shared prompts, tools and turn logic for v1 LLM players."""

from __future__ import annotations

import json
import time
from collections import Counter, deque
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace
from typing import TYPE_CHECKING, Any

from ..engine.diplomacy import BROADCAST, OutgoingMessage
from ..engine.seats import board_size
from ..env.observation import (
    ObservedStar,
    PlayerObservation,
    identity_line,
    observation_to_dict,
)
from ..learn.lessons import format_lessons_section
from ..models.order import Order
from .tactical import (
    compute_tactical_summary,
    find_safest_route,
    is_hard_order_error,
    simulate_combat,
    validate_candidate_orders,
)

if TYPE_CHECKING:
    from google.genai.types import FunctionDeclaration

FATAL_HTTP_STATUSES = frozenset({401, 402, 403, 404})


class FatalProviderError(RuntimeError):
    """The provider cannot serve further turns without user intervention."""


MIN_TOOL_ROUNDS = 1
DEFAULT_TOOL_ROUNDS = 3
MAX_TOOL_ROUNDS = 5
FINALIZE_NUDGE = "Please call finalize_turn now with your orders."


THOUGHTS_CAP = 8_000


class TurnTelemetry:
    """Measure one turn, taking token deltas from the player's cumulative usage."""

    def __init__(self, usage: dict[str, int]) -> None:
        self._start = time.monotonic()
        self._initial_truncated = usage["truncated"]
        self._previous = {k: v for k, v in usage.items() if k.endswith("_tokens")}
        self._calls: list[dict[str, float]] = []
        self.tools: Counter[str] = Counter()
        self.thoughts: list[str] = []
        self._seconds = 0.0

    @contextmanager
    def time_call(self) -> Generator[None, None, None]:
        start = time.monotonic()
        try:
            yield
        finally:
            # A failed request still consumes time but reports no tokens.
            seconds = round(time.monotonic() - start, 3)
            self._calls.append({"seconds": seconds, **dict.fromkeys(self._previous, 0)})

    def record_tokens(self, usage: dict[str, int]) -> None:
        for key, previous in self._previous.items():
            self._calls[-1][key] = usage[key] - previous
            self._previous[key] = usage[key]

    def finish(self) -> None:
        elapsed = round(time.monotonic() - self._start, 3)
        # Independently rounded calls can add up to more than the rounded turn.
        total = sum(call["seconds"] for call in self._calls)
        self._seconds = max(elapsed, round(total, 3))
        if self._seconds < total:
            self._seconds = round(self._seconds + 0.001, 3)

    def meta(self, include_thoughts: bool, effort: str | None, truncated: int) -> dict[str, Any]:
        meta: dict[str, Any] = {
            key: sum(call[key] for call in self._calls) for key in self._previous
        }
        meta.update(
            truncated=truncated - self._initial_truncated,
            turn_seconds=self._seconds,
            calls=len(self._calls),
            tool_calls=dict(self.tools),
            call_usage=self._calls,
        )
        if effort is not None:
            meta["effort"] = effort
        if include_thoughts:
            text = "\n---\n".join(self.thoughts)
            if len(text) > THOUGHTS_CAP:
                text = text[:THOUGHTS_CAP] + "\n[truncated]"
            meta["thoughts"] = text
        return meta


DIPLOMACY_PROMPT = """\
Multiplayer & Diplomacy: this game has {n} seats, so you face {others} opponents (the other seats). \
Several opponents can attack you, and the winner is the last seat standing. Each turn you may send \
free-text messages with `send_message(to, text)`, where `to` is an opponent seat id or `"all"` to \
broadcast. You may send one broadcast, or at most one message per opponent, each turn. Messages are \
delivered at the start of the next turn and appear in `messages_received`. Promises and agreements \
are not binding: nobody, including you, is forced to keep them, and opponents may lie. Judge \
messages against what you observe."""


def build_system_prompt(
    lessons: Sequence[str] | None, *, memory: bool = False, num_players: int = 2
) -> str:
    """Append lessons, memory instructions and diplomacy to the seat-specific rules."""
    prompt = _multiplayer_rules(num_players) if num_players >= 3 else SYSTEM_PROMPT
    section = format_lessons_section(lessons or [])
    if section:
        prompt += f"\n\n{section}"
    if memory:
        prompt += (
            "\n\nMemory contains past observations, orders and your notes, which you can "
            "rewrite each turn with the optional notes field in finalize_turn."
        )
    if num_players >= 3:
        prompt += "\n\n" + DIPLOMACY_PROMPT.format(n=num_players, others=num_players - 1)
    return prompt


def validate_tool_rounds(max_tool_rounds: int) -> None:
    if (
        isinstance(max_tool_rounds, bool)
        or not isinstance(max_tool_rounds, int)
        or not (MIN_TOOL_ROUNDS <= max_tool_rounds <= MAX_TOOL_ROUNDS)
    ):
        raise ValueError(
            f"max_tool_rounds must be an integer in {MIN_TOOL_ROUNDS}..{MAX_TOOL_ROUNDS}, "
            f"got {max_tool_rounds!r}."
        )


SYSTEM_PROMPT = """\
You are playing Space Conquest, a two-player simultaneous-turn 4X strategy game.

Core Rules:
- Map: 12x10 Chebyshev grid (`distance = max(|x1 - x2|, |y1 - y2|)`) with 18 stars (`A` through `R`).
- Victory: Win combat at the enemy Home Star (simultaneous Home Star losses end in a draw; matches cap at 150 turns).
- Turn Sequence & Orders: Orders submitted this turn deduct ships from origin stars and depart at the start of the next turn: fleets advance 1 parsec per turn and arrive before combat, rebellion checks, victory checks, and ship production.
- Combat: Larger force wins and loses `ceil(loser / 2)` ships (`survivors = winner - ceil(loser / 2)`). Ties destroy both sides completely, leaving the star unowned.
- Production & Rebellion: Non-home controlled stars left with `ships < base_ru` after orders and combat suffer a 50% rebellion risk before producing `+base_ru` ships (`base_ru` is 1..3; rebelling stars spawn `base_ru` rebel ships, revert to neutral defenders if rebels win or tie, and skip production). Your Home Star produces `+4` ships per turn and is immune to rebellion (`rebellion_min_garrison = 0`).
- Hyperspace Risk: Fleets travel 1 parsec per turn with all-or-nothing cumulative hyperspace loss risk `min(0.02 * d * log2(d), 0.99)` over single-jump distance `d` (`2%` at `d = 1`, `16%` at `d = 4`, `39%` at `d = 7`, `48%` at `d = 8`). Route long-distance fleets through intermediate waypoint hops instead of high-risk long jumps.
- Fleet Merging: Orders placed in the same turn with the same origin and destination travel as one fleet and make one hyperspace roll; splitting ships across several orders on one route does not spread the risk. To spread risk, use different routes or send on different turns.
- Fog of War & Legality: Unvisited stars hide `owner`, `base_ru`, and `ships`. Visited stars not owned by `"me"` show `owner` (`"opponent"`, `"npc"`, or `null`) and `base_ru`, while `ships` is `null`. Issue orders only from controlled stars (`owner == "me"`) to distinct known star IDs with positive integer `ships`, never exceeding available ships at any origin star.

Tactical Summary Fields (provided each turn alongside your prior Plan and Observation):
- `controlled_stars`: Each star you own with `ships`, `base_ru`, `rebellion_min_garrison` (`0` for home, `base_ru` for non-home), `safe_exportable_surplus` (`max(0, ships - rebellion_min_garrison)`), and `incoming_own_fleets` (`ships`, `eta_turn`, `turns_away`).
- `enemy_home`: Star ID of the discovered enemy Home Star, or `null` if not yet discovered.
- `enemy_stars`: Visited opponent stars with coordinates, `base_ru`, `is_home`, and `distance` from your nearest controlled star.
- `npc_targets`: Visited NPC stars ranked highest `base_ru / distance` first for efficient economic expansion.
- `expansion_candidates`: Unvisited stars ranked nearest first for safe local expansion.
- `enemy_home_candidates`: Unvisited stars ranked closest to the corner opposite your Home Star for scouting the enemy Home Star.

Tools & Turn Workflow:
- `find_route(from_star, to_star)`: Returns `hops` and `total_turns` for the route with the highest hyperspace `survival_prob`, preferring controlled waypoints on ties. `survival_prob` excludes combat. `combat_waypoints` lists intermediate stars you don't control, including unvisited stars. Plan for combat there before continuing.
- `simulate_combat(attacker_ships, defender_ships)`: Compute exact combat outcome (`winner`, `attacker_losses`, `defender_losses`, `attacker_survivors`, `defender_survivors`).
- `finalize_turn(orders, plan)`: Submit your turn's `orders` and updated persistent `plan` (`strategy`, `threats`, and `intents` with `action`, `expires_turn`, `reason`). If `finalize_turn` returns hard legality errors (unknown star, unowned origin, non-positive ships, self-move, or over-commitment), fix them and call `finalize_turn` again within the turn's tool round budget. Always end your turn by calling `finalize_turn`, even if your orders are empty.\
"""


def _multiplayer_rules(num_players: int) -> str:
    """Override only the seat-dependent bullets, keeping shared rules verbatim."""
    width, height, stars = board_size(num_players)
    last = chr(ord("A") + stars - 1)
    bullets = {
        "- Map": (
            f"- Map: {width}x{height} Chebyshev grid (`distance = max(|x1 - x2|, |y1 - y2|)`) "
            f"with {stars} stars (`A` through `{last}`). With corner placement, each seat's "
            "Home Star starts in a different corner region."
        ),
        "- Victory": (
            "- Victory: A seat is eliminated when another seat wins combat at its Home Star. "
            "The captor keeps the Home Star. If play continues, the eliminated seat's other "
            "stars turn neutral, their garrisons stay as NPC defenders, and its fleets are removed. "
            "The last seat standing wins. If every remaining seat falls in the same turn, "
            "the game is a draw. Matches cap at 150 turns."
        ),
        "- `enemy_home`": (
            "- `enemy_homes`: Discovered Home Stars owned by living opponents, each with `star_id` and "
            "`owner_seat`, nearest to your controlled stars first. Empty if none are known."
        ),
        "- `enemy_stars`": (
            "- `enemy_stars`: Visited opponent stars with coordinates, `owner_seat`, `base_ru`, `is_home`, "
            "and `distance` from your nearest controlled star."
        ),
        "- `enemy_home_candidates`": (
            "- `enemy_home_candidates`: Unvisited stars ranked by `corner_distance` to the nearest corner excluding "
            "your home corner and those of discovered homes. If no corners remain or homes "
            "are placed randomly, `corner_distance` is null and candidates are ranked "
            "nearest to your controlled stars first."
        ),
    }
    lines = [
        f"You are playing Space Conquest, a {num_players}-player simultaneous-turn 4X strategy game."
    ]
    for line in SYSTEM_PROMPT.splitlines()[1:]:
        label = line.partition(":")[0]
        if label == "- Fog of War & Legality":
            line = line.replace(
                '`"opponent"`', '`"opponent"` with `owner_seat` identifying the owning seat'
            )
        lines.append(bullets.get(label, line))
    return "\n".join(lines)


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    schema: dict[str, Any]


def to_anthropic_tool(spec: ToolSpec) -> dict[str, Any]:
    return {"name": spec.name, "description": spec.description, "input_schema": spec.schema}


def to_openai_tool(spec: ToolSpec) -> dict[str, Any]:
    return {
        "type": "function",
        "name": spec.name,
        "description": spec.description,
        "parameters": spec.schema,
    }


def to_gemini_tool(spec: ToolSpec) -> FunctionDeclaration:
    from google.genai.types import FunctionDeclaration

    return FunctionDeclaration(
        name=spec.name, description=spec.description, parameters_json_schema=spec.schema
    )


FIND_ROUTE_SPEC = ToolSpec(
    name="find_route",
    description="Find the route with the highest hyperspace survival and flag combat waypoints.",
    schema={
        "type": "object",
        "properties": {
            "from_star": {
                "type": "string",
                "description": "Origin star ID.",
            },
            "to_star": {
                "type": "string",
                "description": "Destination star ID.",
            },
        },
        "required": ["from_star", "to_star"],
    },
)

SIMULATE_COMBAT_SPEC = ToolSpec(
    name="simulate_combat",
    description="Simulate exact Space Conquest combat math for attacker vs defender ship counts.",
    schema={
        "type": "object",
        "properties": {
            "attacker_ships": {
                "type": "integer",
                "description": "Number of attacking ships.",
            },
            "defender_ships": {
                "type": "integer",
                "description": "Number of defending ships.",
            },
        },
        "required": ["attacker_ships", "defender_ships"],
    },
)

FINALIZE_TURN_SPEC = ToolSpec(
    name="finalize_turn",
    description="Validate and submit fleet movement orders and update the persistent multi-turn Plan.",
    schema={
        "type": "object",
        "properties": {
            "orders": {
                "type": "array",
                "description": "List of fleet movement orders from controlled stars.",
                "items": {
                    "type": "object",
                    "properties": {
                        "from_star": {
                            "type": "string",
                            "description": "Origin star ID (must be owned by 'me').",
                        },
                        "to_star": {
                            "type": "string",
                            "description": "Destination star ID (must differ from from_star).",
                        },
                        "ships": {
                            "type": "integer",
                            "description": "Positive integer number of ships to dispatch.",
                        },
                    },
                    "required": ["from_star", "to_star", "ships"],
                },
            },
            "plan": {
                "type": "object",
                "description": "Structured strategic plan persisted into future turns.",
                "properties": {
                    "strategy": {
                        "type": "string",
                        "description": "High-level current strategic posture and objective.",
                    },
                    "threats": {
                        "type": "array",
                        "description": "Observed or inferred enemy threats and garrison notes.",
                        "items": {"type": "string"},
                    },
                    "intents": {
                        "type": "array",
                        "description": "Active multi-turn operational intents with expiration turns.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "action": {
                                    "type": "string",
                                    "description": "Operational action label (e.g. stage, scout, attack).",
                                },
                                "expires_turn": {
                                    "type": "integer",
                                    "description": "Last turn on which this intent remains active.",
                                },
                                "reason": {
                                    "type": "string",
                                    "description": "Why this intent is active and what completes it.",
                                },
                            },
                            "required": ["action", "expires_turn", "reason"],
                        },
                    },
                },
                "required": ["strategy", "threats", "intents"],
            },
        },
        "required": ["orders", "plan"],
    },
)

TOOL_SPECS = (FIND_ROUTE_SPEC, SIMULATE_COMBAT_SPEC, FINALIZE_TURN_SPEC)


# --- CONTRACT (scon-hb2, piece llm): the pre-game naming request -------------------
# One request per LLM seat before turn 1, separate from the turn loop. Each v1 player
# implements ``choose_identity(seat, num_players) -> tuple[str, str] | None`` through its
# own client seam with this tool; see specs/identity_contract.md §3. The raw answer is
# cleaned and checked by src.utils.naming.llm_identity, not here.

CHOOSE_IDENTITY_SPEC = ToolSpec(
    name="choose_identity",
    description="Choose the title and the name you will be known by for this whole game.",
    schema={
        "type": "object",
        "properties": {
            "title": {
                "type": "string",
                "description": "Your title, e.g. Emperor or Fleet Commander (at most 24 characters).",
            },
            "name": {
                "type": "string",
                "description": "A name you make up (at most 24 characters).",
            },
        },
        "required": ["title", "name"],
    },
)


def build_identity_prompt(seat: str, num_players: int) -> str:
    """The user prompt of the naming request for ``seat`` in a ``num_players`` game.

    Lists naming.TITLE_SUGGESTIONS, states the 24-character cap of each part, asks for
    one choose_identity call, and never mentions another seat's pick.
    """
    from ..utils.naming import IDENTITY_PART_CAP, TITLE_SUGGESTIONS

    _ = (seat, num_players)
    titles = ", ".join(TITLE_SUGGESTIONS)
    return (
        "Before the game starts, choose the title and the name you will be known by.\n"
        f"Title suggestions: {titles}. You may use one of these or make up your own.\n"
        f"Make up a name. The title and the name are each at most {IDENTITY_PART_CAP} "
        "characters.\n"
        f"Call the {CHOOSE_IDENTITY_SPEC.name} tool exactly once with your title and name."
    )


IDENTITY_SYSTEM_TEXT = (
    "You are a player in a space strategy game. Answer only by calling the tool you are given."
)


def parse_identity_payload(payload: Any) -> tuple[str, str] | None:
    """Raw (title, name) from a choose_identity tool input, or None if not usable.

    A dict whose ``title``/``name`` are strings (a missing key counts as "") gives the
    pair unchanged (no trimming); anything else, or a non-string value, gives None.
    """
    if not isinstance(payload, dict):
        return None
    title = payload.get("title", "")
    name = payload.get("name", "")
    if not isinstance(title, str) or not isinstance(name, str):
        return None
    return title, name


LOG_CAP = 16_000
LOG_TRIM_TARGET = 12_000
NOTES_CAP = 4_000


SEND_MESSAGE_SPEC = ToolSpec(
    name="send_message",
    description=(
        "Send a free-text diplomatic message to one opponent seat or to all of them. "
        "Delivered next turn; promises are not binding."
    ),
    schema={
        "type": "object",
        "properties": {
            "to": {
                "type": "string",
                "description": 'Opponent seat id (e.g. "p2") or "all" to broadcast.',
            },
            "text": {"type": "string", "description": "Message text."},
        },
        "required": ["to", "text"],
    },
)


def tool_specs(memory: bool, diplomacy: bool = False) -> tuple[ToolSpec, ...]:
    specs = _base_tool_specs(memory)
    if diplomacy:
        return (*specs[:-1], SEND_MESSAGE_SPEC, specs[-1])
    return specs


def _base_tool_specs(memory: bool) -> tuple[ToolSpec, ...]:
    if not memory:
        return TOOL_SPECS
    schema = FINALIZE_TURN_SPEC.schema
    notes = {
        "type": "string",
        "description": f"Replace your notes (first {NOTES_CAP} characters kept).",
    }
    properties = {**schema["properties"], "notes": notes}
    final = replace(FINALIZE_TURN_SPEC, schema={**schema, "properties": properties})
    return FIND_ROUTE_SPEC, SIMULATE_COMBAT_SPEC, final


def _turn_entry(obs: PlayerObservation, orders: Sequence[Order]) -> str:
    facts = []
    for c in obs.combats_last_turn:
        control = "changed" if c["control_before"] != c["control_after"] else "unchanged"
        facts.append(
            f"combat {c['star_id']} {c['attacker']} {c['attacker_ships']}->{c['attacker_survivors']}"
            f" vs {c['defender']} {c['defender_ships']}->{c['defender_survivors']}"
            f" winner {c['winner']} control {control}"
        )
    # Observed fleets are exclusively our own. No enemy transit is visible.
    for star in obs.stars:
        if star.owner == "opponent":
            count = "" if star.ships is None else f" {star.ships}"
            facts.append(f"enemy {star.id}{count}")
    for loss in obs.hyperspace_losses_last_turn:
        facts.append(f"hyperspace loss {loss['fleet_id']} {loss['ships']}")
    for r in obs.rebellions_last_turn:
        facts.append(
            f"rebellion {r['star']} garrison {r['garrison_before']} vs {r['rebel_ships']} {r['outcome']}"
        )
    for m in obs.messages_received:
        facts.append(f"msg from {m.sender}: {m.text}")
    for m in obs.messages_sent:
        target = BROADCAST if m.broadcast else ",".join(m.recipients)
        facts.append(f"msg to {target}: {m.text}")
    moves = ", ".join(f"{o.from_star}->{o.to_star} {o.ships}" for o in orders)
    facts.append(f"orders {moves or 'none'}")
    return f"Turn {obs.turn}: " + "; ".join(facts)


@dataclass
class TurnMemory:
    """Keep complete turns and the exact log used in the last request."""

    notes: str = ""
    _entries: deque[tuple[int, str]] = field(default_factory=deque)
    _marker: str = ""
    _sent_log: str = ""

    def record(self, obs: PlayerObservation, orders: Sequence[Order]) -> None:
        self._entries.append((obs.turn, _turn_entry(obs, orders)))

    def section(self) -> str:
        return "".join(self.section_parts())

    def section_parts(self) -> tuple[str, str]:
        """Split off a cacheable prefix only when there are past events."""
        limit = LOG_CAP
        while True:
            lines = [self._marker] if self._marker else []
            lines.extend(entry for _, entry in self._entries)
            self._sent_log = "\n".join(lines)
            if len(self._sent_log) <= limit:
                break
            turn, _ = self._entries.popleft()
            self._marker = f"[turns 1-{turn} omitted]"
            limit = LOG_TRIM_TARGET if len(self._entries) > 1 else LOG_CAP
        prefix = f"Memory:\nEvent log:\n{self._sent_log}"
        notes = f"\nNotes:\n{self.notes}"
        return (prefix, notes) if self._sent_log else ("", prefix + notes)

    def meta(self) -> dict[str, str]:
        return {"memory_event_log": self._sent_log, "memory_notes": self.notes}


@dataclass
class Intent:
    """Bounded-horizon tactical intent stored in a persistent Plan."""

    action: str
    expires_turn: int
    reason: str


@dataclass
class Plan:
    """Structured strategic memory persisted across turns."""

    strategy: str = ""
    threats: list[str] = field(default_factory=list)
    intents: list[Intent] = field(default_factory=list)
    updated_turn: int = 0


def _sanitize_orders(raw_orders: list[Any], obs: PlayerObservation) -> list[Order]:
    """Filter invalid orders, clamp over-committed ship counts, and deduplicate origin/dest pairs."""
    stars_by_id: dict[str, ObservedStar] = {star.id: star for star in obs.stars}
    remaining: dict[str, int] = {
        star.id: max(0, star.ships or 0) for star in obs.stars if star.owner == "me"
    }

    merged_ships: dict[tuple[str, str], int] = {}
    for item in raw_orders:
        if not isinstance(item, dict):
            continue
        from_star = item.get("from_star")
        to_star = item.get("to_star")
        ships = item.get("ships")

        if not isinstance(from_star, str) or not isinstance(to_star, str):
            continue
        if not from_star or not to_star:
            continue
        if isinstance(ships, bool) or not isinstance(ships, int):
            continue
        if ships <= 0 or from_star == to_star:
            continue
        if from_star not in remaining or to_star not in stars_by_id:
            continue

        avail = remaining[from_star]
        if avail <= 0:
            continue

        clamped = min(ships, avail)
        remaining[from_star] -= clamped
        key = (from_star, to_star)
        merged_ships[key] = merged_ships.get(key, 0) + clamped

    return [
        Order(from_star=from_star, to_star=to_star, ships=ships)
        for (from_star, to_star), ships in merged_ships.items()
    ]


def _parse_plan(raw_plan: Any, turn: int) -> tuple[Plan | None, list[str]]:
    """Validate and parse a `finalize_turn` plan dict, returning `(Plan | None, errors)`."""
    if not isinstance(raw_plan, dict):
        return None, ["ERROR: finalize_turn 'plan' must be an object."]

    errors: list[str] = []

    raw_strategy = raw_plan.get("strategy", "")
    if isinstance(raw_strategy, str):
        strategy = raw_strategy
    else:
        errors.append("ERROR: plan.strategy must be a string.")
        strategy = ""

    raw_threats = raw_plan.get("threats", [])
    threats: list[str] = []
    if isinstance(raw_threats, list):
        for idx, item in enumerate(raw_threats):
            if isinstance(item, str):
                threats.append(item)
            else:
                errors.append(f"ERROR: plan.threats[{idx}] must be a string.")
    else:
        errors.append("ERROR: plan.threats must be a list of strings.")

    raw_intents = raw_plan.get("intents", [])
    intents: list[Intent] = []
    if isinstance(raw_intents, list):
        for idx, item in enumerate(raw_intents):
            if not isinstance(item, dict):
                errors.append(f"ERROR: plan.intents[{idx}] must be an object.")
                continue
            action = item.get("action")
            expires_turn = item.get("expires_turn")
            reason = item.get("reason")
            if (
                isinstance(action, str)
                and isinstance(expires_turn, int)
                and not isinstance(expires_turn, bool)
                and isinstance(reason, str)
            ):
                intents.append(Intent(action=action, expires_turn=expires_turn, reason=reason))
            else:
                errors.append(
                    f"ERROR: plan.intents[{idx}] requires string action, integer expires_turn, and string reason."
                )
    else:
        errors.append("ERROR: plan.intents must be a list of intent objects.")

    return Plan(strategy=strategy, threats=threats, intents=intents, updated_turn=turn), errors


def prune_expired_intents(plan: Plan, current_turn: int) -> Plan:
    return Plan(
        strategy=plan.strategy,
        threats=list(plan.threats),
        intents=[i for i in plan.intents if i.expires_turn >= current_turn],
        updated_turn=plan.updated_turn,
    )


def build_user_message(obs: PlayerObservation, plan: Plan, memory: TurnMemory | None = None) -> str:
    return "".join(build_user_message_parts(obs, plan, memory))


def build_user_message_parts(
    obs: PlayerObservation, plan: Plan, memory: TurnMemory | None
) -> tuple[str, str]:
    """Return the stable event log prefix and the turn-specific body."""
    summary = compute_tactical_summary(obs)
    plan_json = json.dumps(asdict(plan), separators=(",", ":"))
    summary_json = json.dumps(summary, separators=(",", ":"))
    obs_json = json.dumps(observation_to_dict(obs), separators=(",", ":"))
    identity = identity_line(obs)
    intro = f"{identity}\n\n" if identity else ""
    message = f"{intro}Prior Plan:\n{plan_json}\n\nTactical Summary:\n{summary_json}\n\nObservation:\n{obs_json}"
    if memory is None:
        return "", message
    prefix, body = memory.section_parts()
    return prefix, f"{body}\n\n{message}"


def _run_find_route(obs: PlayerObservation, payload: Any) -> tuple[str, bool]:
    if not isinstance(payload, dict):
        return json.dumps({"error": "find_route input must be an object."}), True
    from_star = payload.get("from_star")
    to_star = payload.get("to_star")
    if not isinstance(from_star, str) or not isinstance(to_star, str):
        return (
            json.dumps({"error": "find_route requires string 'from_star' and 'to_star'."}),
            True,
        )
    try:
        route = find_safest_route(obs, from_star, to_star)
    except ValueError as exc:
        return json.dumps({"error": str(exc)}), True
    return json.dumps(asdict(route)), False


def _run_simulate_combat(payload: Any) -> tuple[str, bool]:
    if not isinstance(payload, dict):
        return json.dumps({"error": "simulate_combat input must be an object."}), True
    attacker_ships = payload.get("attacker_ships")
    defender_ships = payload.get("defender_ships")
    defender_is_npc = payload.get("defender_is_npc", False)
    if (
        isinstance(attacker_ships, bool)
        or not isinstance(attacker_ships, int)
        or isinstance(defender_ships, bool)
        or not isinstance(defender_ships, int)
    ):
        return (
            json.dumps(
                {"error": "simulate_combat requires integer 'attacker_ships' and 'defender_ships'."}
            ),
            True,
        )
    result = simulate_combat(
        attacker_ships=attacker_ships,
        defender_ships=defender_ships,
        defender_is_npc=bool(defender_is_npc),
    )
    return json.dumps(asdict(result)), False


def _run_send_message(
    obs: PlayerObservation, payload: Any, outbox: list[OutgoingMessage] | None
) -> tuple[str, bool]:
    if outbox is None or obs.num_players < 3:
        return json.dumps({"error": "send_message is not available in this game."}), True
    to = payload.get("to") if isinstance(payload, dict) else None
    text = payload.get("text") if isinstance(payload, dict) else None
    if not isinstance(to, str) or not isinstance(text, str) or not text.strip():
        return json.dumps(
            {"error": "send_message requires string 'to' and non-empty 'text'."}
        ), True
    if to != BROADCAST and (to == obs.player_id or to not in obs.seats):
        return json.dumps(
            {"error": f"Unknown recipient {to!r}; use an opponent seat or 'all'."}
        ), True
    outbox.append(OutgoingMessage(to=to, text=text))
    return json.dumps({"status": "queued", "to": to}), False


@dataclass
class ToolResult:
    content: str
    is_error: bool


@dataclass
class FinalizedTurn:
    """A terminal result. None orders indicate a malformed final submission."""

    orders: list[Order] | None
    plan: Plan | None


def run_tool(
    obs: PlayerObservation,
    name: str,
    payload: Any,
    *,
    is_last_round: bool,
    memory: TurnMemory | None = None,
    outbox: list[OutgoingMessage] | None = None,
) -> ToolResult | FinalizedTurn:
    """Return feedback for another round or the turn's final orders and plan."""
    if name == SEND_MESSAGE_SPEC.name:
        return ToolResult(*_run_send_message(obs, payload, outbox))
    if name == FIND_ROUTE_SPEC.name:
        return ToolResult(*_run_find_route(obs, payload))
    if name == SIMULATE_COMBAT_SPEC.name:
        return ToolResult(*_run_simulate_combat(payload))
    if name != FINALIZE_TURN_SPEC.name:
        return ToolResult(json.dumps({"error": f"Unknown tool {name!r}."}), True)

    if not isinstance(payload, dict):
        hard_errors = ["ERROR: finalize_turn payload must be an object."]
        warnings: list[str] = []
        raw_orders: Any = None
        parsed_plan: Plan | None = None
    else:
        raw_orders = payload.get("orders")
        raw_plan = payload.get("plan")
        parsed_plan, plan_errors = _parse_plan(raw_plan, obs.turn)
        if not isinstance(raw_orders, list):
            order_issues = ["ERROR: finalize_turn 'orders' must be a list."]
        else:
            order_issues = validate_candidate_orders(obs, raw_orders)
        hard_errors = [m for m in order_issues if is_hard_order_error(m)] + plan_errors
        warnings = [m for m in order_issues if not is_hard_order_error(m)]

    notes = None
    if memory is not None and isinstance(payload, dict) and "notes" in payload:
        if isinstance(payload["notes"], str):
            notes = payload["notes"][:NOTES_CAP]
        else:
            warnings.append("Ignoring non-string notes, keeping previous notes.")

    if hard_errors and not is_last_round:
        return ToolResult(
            json.dumps({"status": "rejected", "errors": hard_errors, "warnings": warnings}),
            True,
        )

    # On the last round, salvage legal orders and any parseable plan.
    if not isinstance(raw_orders, list):
        return FinalizedTurn(None, None)
    orders = _sanitize_orders(raw_orders, obs)
    if memory is not None and notes is not None:
        memory.notes = notes
    return FinalizedTurn(orders, parsed_plan)
