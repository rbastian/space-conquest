"""Tactical Anthropic SDK opponent (claude:v1) with persistent Plan and tool-use loop."""

from __future__ import annotations

import json
import logging
import os
from dataclasses import asdict, dataclass, field
from typing import Any

import anthropic

from ..env.observation import ObservedStar, PlayerObservation, observation_to_dict
from ..models.order import Order
from .claude_common import resolve_model
from .tactical import (
    compute_tactical_summary,
    find_safest_route,
    is_hard_order_error,
    simulate_combat,
    validate_candidate_orders,
)

logger = logging.getLogger(__name__)

DEFAULT_MAX_TOKENS = 2048
MIN_TOOL_ROUNDS = 1
MAX_TOOL_ROUNDS = 5

SYSTEM_PROMPT = """\
You are playing Space Conquest, a two-player simultaneous-turn 4X strategy game.

Core Rules:
- Map: 12x10 Chebyshev grid (`distance = max(|x1 - x2|, |y1 - y2|)`) with 18 stars (`A` through `R`).
- Victory: Win combat at the enemy Home Star (simultaneous Home Star losses end in a draw; matches cap at 150 turns).
- Turn Sequence & Orders: Orders submitted this turn deduct ships from origin stars and depart at the start of the next turn: fleets advance 1 parsec per turn and arrive before combat, rebellion checks, victory checks, and ship production.
- Combat: Larger force wins and loses `ceil(loser / 2)` ships (`survivors = winner - ceil(loser / 2)`). Ties destroy both sides completely, leaving the star unowned.
- Production & Rebellion: Non-home controlled stars left with `ships < base_ru` after orders and combat suffer a 50% rebellion risk before producing `+base_ru` ships (`base_ru` is 1..3; rebelling stars spawn `base_ru` rebel ships, revert to neutral defenders if rebels win or tie, and skip production). Your Home Star produces `+4` ships per turn and is immune to rebellion (`rebellion_min_garrison = 0`).
- Hyperspace Risk: Fleets travel 1 parsec per turn with all-or-nothing cumulative hyperspace loss risk `min(0.02 * d * log2(d), 0.99)` over single-jump distance `d` (`2%` at `d = 1`, `16%` at `d = 4`, `39%` at `d = 7`, `48%` at `d = 8`). Route long-distance fleets through intermediate waypoint hops instead of high-risk long jumps.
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

SYSTEM_BLOCKS: list[dict[str, Any]] = [
    {
        "type": "text",
        "text": SYSTEM_PROMPT,
        "cache_control": {"type": "ephemeral"},
    }
]

FIND_ROUTE_TOOL: dict[str, Any] = {
    "name": "find_route",
    "description": "Find the route with the highest hyperspace survival and flag combat waypoints.",
    "input_schema": {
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
}

SIMULATE_COMBAT_TOOL: dict[str, Any] = {
    "name": "simulate_combat",
    "description": "Simulate exact Space Conquest combat math for attacker vs defender ship counts.",
    "input_schema": {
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
}

FINALIZE_TURN_TOOL: dict[str, Any] = {
    "name": "finalize_turn",
    "description": "Validate and submit fleet movement orders and update the persistent multi-turn Plan.",
    "input_schema": {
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
}

TOOLS: list[dict[str, Any]] = [FIND_ROUTE_TOOL, SIMULATE_COMBAT_TOOL, FINALIZE_TURN_TOOL]


@dataclass
class Intent:
    """Bounded-horizon tactical intent stored in a persistent Plan."""

    action: str
    expires_turn: int
    reason: str


@dataclass
class Plan:
    """Structured strategic memory persisted across turns by ClaudeV1Player."""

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


def _block_attr(block: Any, attr: str, default: Any = None) -> Any:
    if isinstance(block, dict):
        return block.get(attr, default)
    return getattr(block, attr, default)


def _serialize_assistant_content(content: list[Any]) -> list[dict[str, Any]]:
    serialized: list[dict[str, Any]] = []
    for block in content:
        if isinstance(block, dict):
            serialized.append(block)
            continue
        btype = getattr(block, "type", None)
        if btype == "text":
            serialized.append({"type": "text", "text": str(getattr(block, "text", ""))})
        elif btype == "tool_use":
            serialized.append(
                {
                    "type": "tool_use",
                    "id": str(getattr(block, "id", "")),
                    "name": str(getattr(block, "name", "")),
                    "input": getattr(block, "input", {}),
                }
            )
        elif hasattr(block, "model_dump"):
            serialized.append(block.model_dump())
    return serialized


class ClaudeV1Player:
    """Tactical Claude opponent with pure-observation analysis tables, Plan memory, and tool loop."""

    def __init__(
        self,
        model: str = "sonnet",
        client: Any | None = None,
        max_tool_rounds: int = 3,
    ) -> None:
        if (
            isinstance(max_tool_rounds, bool)
            or not isinstance(max_tool_rounds, int)
            or not (MIN_TOOL_ROUNDS <= max_tool_rounds <= MAX_TOOL_ROUNDS)
        ):
            raise ValueError(
                f"max_tool_rounds must be an integer in {MIN_TOOL_ROUNDS}..{MAX_TOOL_ROUNDS}, "
                f"got {max_tool_rounds!r}."
            )

        self.model: str = resolve_model(model)
        self.max_tool_rounds: int = max_tool_rounds
        self.plan: Plan = Plan()

        if client is None:
            api_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
            if not api_key:
                raise ValueError(
                    "ANTHROPIC_API_KEY environment variable must be set and non-empty "
                    "when no Anthropic client is injected."
                )
            self._client: Any = anthropic.Anthropic()
        else:
            self._client = client

        self._calls: int = 0
        self._errors: int = 0
        self._input_tokens: int = 0
        self._cache_creation_input_tokens: int = 0
        self._cache_read_input_tokens: int = 0
        self._output_tokens: int = 0
        self._usage_before_turn = self.usage_stats()

    def reset(self, player_id: str | None = None, seed: int | None = None) -> None:
        """Clear persistent strategic Plan for a fresh match."""
        _ = (player_id, seed)
        self.plan = Plan()

    def usage_stats(self) -> dict[str, int]:
        """Return cumulative API call, error, and token telemetry across all tool rounds."""
        return {
            "calls": self._calls,
            "errors": self._errors,
            "input_tokens": self._input_tokens,
            "cache_creation_input_tokens": self._cache_creation_input_tokens,
            "cache_read_input_tokens": self._cache_read_input_tokens,
            "output_tokens": self._output_tokens,
        }

    def last_turn_meta(self) -> dict[str, Any]:
        """Return the current memory and token totals across this turn's calls."""
        tokens = {
            key: total - self._usage_before_turn[key]
            for key, total in self.usage_stats().items()
            if key.endswith("_tokens")
        }
        return {"plan": asdict(self.plan), **tokens}

    def _record_usage(self, usage_obj: Any) -> None:
        if usage_obj is None:
            return
        self._input_tokens += int(getattr(usage_obj, "input_tokens", 0) or 0)
        self._cache_creation_input_tokens += int(
            getattr(usage_obj, "cache_creation_input_tokens", 0) or 0
        )
        self._cache_read_input_tokens += int(getattr(usage_obj, "cache_read_input_tokens", 0) or 0)
        self._output_tokens += int(getattr(usage_obj, "output_tokens", 0) or 0)

    def _prune_expired_intents(self, current_turn: int) -> None:
        self.plan = Plan(
            strategy=self.plan.strategy,
            threats=list(self.plan.threats),
            intents=[i for i in self.plan.intents if i.expires_turn >= current_turn],
            updated_turn=self.plan.updated_turn,
        )

    @staticmethod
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

    @staticmethod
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
                    {
                        "error": "simulate_combat requires integer 'attacker_ships' and 'defender_ships'."
                    }
                ),
                True,
            )
        result = simulate_combat(
            attacker_ships=attacker_ships,
            defender_ships=defender_ships,
            defender_is_npc=bool(defender_is_npc),
        )
        return json.dumps(asdict(result)), False

    def get_orders(self, obs: PlayerObservation) -> list[Order]:
        """Execute up to `max_tool_rounds` of tactical tool use and return legal turn orders."""
        self._usage_before_turn = self.usage_stats()
        self._prune_expired_intents(obs.turn)

        summary = compute_tactical_summary(obs)
        plan_json = json.dumps(asdict(self.plan), separators=(",", ":"))
        summary_json = json.dumps(summary, separators=(",", ":"))
        obs_json = json.dumps(observation_to_dict(obs), separators=(",", ":"))
        user_content = (
            f"Prior Plan:\n{plan_json}\n\n"
            f"Tactical Summary:\n{summary_json}\n\n"
            f"Observation:\n{obs_json}"
        )

        messages: list[dict[str, Any]] = [{"role": "user", "content": user_content}]

        nudged = False
        for round_idx in range(self.max_tool_rounds):
            is_last_round = round_idx == self.max_tool_rounds - 1

            self._calls += 1
            try:
                response = self._client.messages.create(
                    model=self.model,
                    max_tokens=DEFAULT_MAX_TOKENS,
                    system=SYSTEM_BLOCKS,
                    messages=messages.copy(),
                    tools=TOOLS,
                    tool_choice={"type": "auto"},
                )
            except anthropic.APIError as exc:
                self._errors += 1
                logger.warning("Anthropic API error on turn %s: %s", obs.turn, exc)
                return []

            self._record_usage(getattr(response, "usage", None))

            content = getattr(response, "content", None)
            if not isinstance(content, list):
                self._errors += 1
                logger.warning(
                    "Malformed Anthropic response on turn %s: missing content list", obs.turn
                )
                return []

            tool_blocks = [b for b in content if _block_attr(b, "type") == "tool_use"]
            if not tool_blocks:
                if content and not nudged and not is_last_round:
                    nudged = True
                    messages.append(
                        {"role": "assistant", "content": _serialize_assistant_content(content)}
                    )
                    messages.append(
                        {
                            "role": "user",
                            "content": "Please call finalize_turn now with your orders.",
                        }
                    )
                    continue
                self._errors += 1
                logger.warning(
                    "Anthropic response on turn %s round %s contained no tool_use blocks",
                    obs.turn,
                    round_idx + 1,
                )
                return []

            tool_results: list[dict[str, Any]] = []
            for block in tool_blocks:
                tool_id = str(_block_attr(block, "id", ""))
                tool_name = _block_attr(block, "name")
                payload = _block_attr(block, "input")

                if tool_name == "find_route":
                    result_text, is_err = self._run_find_route(obs, payload)
                    entry: dict[str, Any] = {
                        "type": "tool_result",
                        "tool_use_id": tool_id,
                        "content": result_text,
                    }
                    if is_err:
                        entry["is_error"] = True
                    tool_results.append(entry)

                elif tool_name == "simulate_combat":
                    result_text, is_err = self._run_simulate_combat(payload)
                    entry = {
                        "type": "tool_result",
                        "tool_use_id": tool_id,
                        "content": result_text,
                    }
                    if is_err:
                        entry["is_error"] = True
                    tool_results.append(entry)

                elif tool_name == "finalize_turn":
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
                        hard_errors = [
                            m for m in order_issues if is_hard_order_error(m)
                        ] + plan_errors
                        warnings = [m for m in order_issues if not is_hard_order_error(m)]

                    if not hard_errors:
                        if parsed_plan is not None:
                            self.plan = parsed_plan
                        return _sanitize_orders(raw_orders, obs)

                    if not is_last_round:
                        tool_results.append(
                            {
                                "type": "tool_result",
                                "tool_use_id": tool_id,
                                "content": json.dumps(
                                    {
                                        "status": "rejected",
                                        "errors": hard_errors,
                                        "warnings": warnings,
                                    }
                                ),
                                "is_error": True,
                            }
                        )
                    else:
                        if not isinstance(raw_orders, list):
                            self._errors += 1
                            logger.warning(
                                "Invalid finalize_turn orders on final round of turn %s", obs.turn
                            )
                            return []
                        if parsed_plan is not None:
                            self.plan = parsed_plan
                        return _sanitize_orders(raw_orders, obs)

                else:
                    tool_results.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": tool_id,
                            "content": json.dumps({"error": f"Unknown tool {tool_name!r}."}),
                            "is_error": True,
                        }
                    )

            if is_last_round:
                break

            messages.append(
                {
                    "role": "assistant",
                    "content": _serialize_assistant_content(content),
                }
            )
            messages.append({"role": "user", "content": tool_results})

        self._errors += 1
        logger.warning(
            "Exhausted %s tool rounds on turn %s without finalize_turn",
            self.max_tool_rounds,
            obs.turn,
        )
        return []
