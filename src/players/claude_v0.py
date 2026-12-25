"""Minimalist Anthropic SDK opponent (claude:v0) operating on PlayerObservation."""

from __future__ import annotations

import json
import logging
import os
from typing import Any

import anthropic

from ..env.observation import (
    ObservedStar,
    PlayerObservation,
    identity_line,
    observation_to_dict,
)
from ..models.order import Order
from .claude_common import resolve_model

logger = logging.getLogger(__name__)

DEFAULT_MAX_TOKENS = 2048

SYSTEM_PROMPT = """\
You are playing Space Conquest, a two-player simultaneous-turn 4X strategy game.

Core Rules:
- Map: 12x10 Chebyshev grid (`distance = max(|x1 - x2|, |y1 - y2|)`) with 18 stars (`A` through `R`).
- Victory: Win combat at the enemy Home Star (simultaneous Home Star losses end in a draw; matches cap at 150 turns).
- Turn Sequence & Orders: Orders submitted this turn deduct ships from origin stars and depart at the start of the next turn: fleets advance 1 parsec and arrive before combat, rebellion checks, victory checks, and ship production.
- Combat: Larger force wins and loses `ceil(loser / 2)` ships (`survivors = winner - ceil(loser / 2)`). Ties destroy both sides completely, leaving the star unowned.
- Production & Rebellion: Non-home controlled stars with `ships < base_ru` after orders and combat have a 50% rebellion risk before producing `+base_ru` ships (`base_ru` is 1..3; rebelling stars revert to neutral defenders and skip production). Your Home Star produces `+4` ships per turn and is immune to rebellion.
- Hyperspace Risk: Fleets travel 1 parsec per turn with all-or-nothing cumulative hyperspace loss risk `min(0.02 * d * log2(d), 0.99)` over journey distance `d` (`0.02` at `d = 1`). Prefer short waypoint hops over long high-risk jumps.
- Fog of War & Orders: Unvisited stars hide `owner`, `base_ru`, and `ships`. Visited stars not owned by `"me"` show `owner` (`"opponent"`, `"npc"`, or `null`) and `base_ru`, while `ships` is `null`. Issue orders only from stars with `owner == "me"`, `ships > 0`, and total ships sent from each star `<= ships`.

Always end your turn by calling the `submit_turn` tool with your `orders` for this turn and a concise updated `scratchpad` recording enemy home candidates, garrison estimates, and multi-turn fleet plans. Even if you make no moves, call `submit_turn` with empty orders.\
"""

SYSTEM_BLOCKS: list[dict[str, Any]] = [
    {
        "type": "text",
        "text": SYSTEM_PROMPT,
        "cache_control": {"type": "ephemeral"},
    }
]

SUBMIT_TURN_TOOL: dict[str, Any] = {
    "name": "submit_turn",
    "description": "Submit fleet movement orders for the current turn and persist scratchpad notes for the next turn.",
    "input_schema": {
        "type": "object",
        "properties": {
            "orders": {
                "type": "array",
                "description": "List of fleet movement orders from stars you control.",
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
            "scratchpad": {
                "type": "string",
                "description": "Strategic notes and intel carried into the next turn.",
            },
        },
        "required": ["orders", "scratchpad"],
    },
}


def _sanitize_orders(raw_orders: list[Any], obs: PlayerObservation) -> list[Order]:
    """Filter invalid orders and clamp over-committed ship counts against controlled garrisons."""
    stars_by_id: dict[str, ObservedStar] = {star.id: star for star in obs.stars}
    remaining: dict[str, int] = {
        star.id: max(0, star.ships or 0) for star in obs.stars if star.owner == "me"
    }

    sanitized: list[Order] = []
    for item in raw_orders:
        if not isinstance(item, dict):
            continue
        from_star = item.get("from_star")
        to_star = item.get("to_star")
        ships = item.get("ships")

        if not isinstance(from_star, str) or not isinstance(to_star, str):
            continue
        if not isinstance(ships, int) or isinstance(ships, bool):
            continue
        if ships <= 0 or from_star == to_star:
            continue
        if from_star not in remaining or to_star not in stars_by_id:
            continue

        avail = remaining[from_star]
        if avail <= 0:
            continue

        clamped_ships = min(ships, avail)
        remaining[from_star] -= clamped_ships
        sanitized.append(Order(from_star=from_star, to_star=to_star, ships=clamped_ships))

    return sanitized


class ClaudeV0Player:
    """Minimalist Claude opponent using prompt-cached rules, scratchpad memory, and tool use."""

    def __init__(
        self,
        model: str = "sonnet",
        client: Any | None = None,
        max_scratchpad_chars: int = 2000,
    ) -> None:
        self.model: str = resolve_model(model)
        self.max_scratchpad_chars: int = max(0, int(max_scratchpad_chars))
        self.scratchpad: str = ""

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
        """Clear turn-to-turn scratchpad memory for a fresh match."""
        _ = (player_id, seed)
        self.scratchpad = ""

    def usage_stats(self) -> dict[str, int]:
        """Return cumulative API call, error, and token telemetry."""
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
        return {"scratchpad": self.scratchpad, **tokens}

    def _record_usage(self, usage_obj: Any) -> None:
        if usage_obj is None:
            return
        self._input_tokens += int(getattr(usage_obj, "input_tokens", 0) or 0)
        self._cache_creation_input_tokens += int(
            getattr(usage_obj, "cache_creation_input_tokens", 0) or 0
        )
        self._cache_read_input_tokens += int(getattr(usage_obj, "cache_read_input_tokens", 0) or 0)
        self._output_tokens += int(getattr(usage_obj, "output_tokens", 0) or 0)

    def get_orders(self, obs: PlayerObservation) -> list[Order]:
        """Request one turn of orders from Claude using only `obs` and `scratchpad`."""
        self._usage_before_turn = self.usage_stats()
        prior_notes = self.scratchpad[: self.max_scratchpad_chars]
        obs_json = json.dumps(observation_to_dict(obs), separators=(",", ":"))
        identity = identity_line(obs)
        intro = f"{identity}\n\n" if identity else ""
        user_content = f"{intro}Scratchpad:\n{prior_notes}\n\nObservation:\n{obs_json}"

        messages: list[dict[str, Any]] = [{"role": "user", "content": user_content}]
        for attempt in range(2):
            self._calls += 1
            try:
                response = self._client.messages.create(
                    model=self.model,
                    max_tokens=DEFAULT_MAX_TOKENS,
                    system=SYSTEM_BLOCKS,
                    messages=messages,
                    tools=[SUBMIT_TURN_TOOL],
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

            if (
                attempt == 1
                or not content
                or any(getattr(block, "type", None) == "tool_use" for block in content)
            ):
                break
            messages = [
                *messages,
                {"role": "assistant", "content": content},
                {"role": "user", "content": "Please call submit_turn now with your orders."},
            ]

        tool_block = next(
            (
                block
                for block in content
                if getattr(block, "type", None) == "tool_use"
                and getattr(block, "name", None) == "submit_turn"
            ),
            None,
        )
        if tool_block is None:
            self._errors += 1
            logger.warning(
                "Anthropic response on turn %s contained no submit_turn tool block", obs.turn
            )
            return []

        payload = getattr(tool_block, "input", None)
        if not isinstance(payload, dict) or "orders" not in payload:
            self._errors += 1
            logger.warning("Malformed submit_turn payload on turn %s: %r", obs.turn, payload)
            return []

        raw_orders = payload["orders"]
        raw_scratchpad = payload.get("scratchpad", "")
        if not isinstance(raw_orders, list) or not isinstance(raw_scratchpad, str):
            self._errors += 1
            logger.warning(
                "Invalid submit_turn field types on turn %s: orders=%s, scratchpad=%s",
                obs.turn,
                type(raw_orders).__name__,
                type(raw_scratchpad).__name__,
            )
            return []

        self.scratchpad = raw_scratchpad[: self.max_scratchpad_chars]
        return _sanitize_orders(raw_orders, obs)
