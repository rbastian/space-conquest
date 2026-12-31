"""Tactical Anthropic SDK opponent (claude:v1) with persistent Plan and tool-use loop."""

from __future__ import annotations

import logging
import os
from collections.abc import Sequence
from dataclasses import asdict
from typing import Any

import anthropic

from ..env.observation import PlayerObservation
from ..learn.lessons import lessons_hash
from ..models.order import Order
from .claude_common import THINKING_OFF_MODE, resolve_model
from .llm_v1_common import (
    CHOOSE_IDENTITY_SPEC,
    DEFAULT_TOOL_ROUNDS,
    FATAL_HTTP_STATUSES,
    FINALIZE_NUDGE,
    FINALIZE_TURN_SPEC,
    IDENTITY_SYSTEM_TEXT,
    SYSTEM_PROMPT,
    TOOL_SPECS,
    FatalProviderError,
    FinalizedTurn,
    OutgoingMessage,
    Plan,
    TurnMemory,
    TurnTelemetry,
    build_identity_prompt,
    build_system_prompt,
    build_user_message_parts,
    parse_identity_payload,
    prune_expired_intents,
    run_tool,
    to_anthropic_tool,
    tool_specs,
    validate_tool_rounds,
)
from .llm_v1_common import MAX_TOOL_ROUNDS as MAX_TOOL_ROUNDS
from .llm_v1_common import MIN_TOOL_ROUNDS as MIN_TOOL_ROUNDS
from .llm_v1_common import Intent as Intent

logger = logging.getLogger(__name__)

DEFAULT_MAX_TOKENS = 2048
EFFORT_MAX_TOKENS = 16000

SYSTEM_BLOCKS: list[dict[str, Any]] = [
    {
        "type": "text",
        "text": SYSTEM_PROMPT,
        "cache_control": {"type": "ephemeral"},
    }
]

TOOLS = [to_anthropic_tool(spec) for spec in TOOL_SPECS]
FIND_ROUTE_TOOL, SIMULATE_COMBAT_TOOL, FINALIZE_TURN_TOOL = TOOLS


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
        max_tool_rounds: int = DEFAULT_TOOL_ROUNDS,
        lessons: Sequence[str] | None = None,
        memory: bool = False,
        thoughts: bool = False,
        effort: str | None = None,
    ) -> None:
        validate_tool_rounds(max_tool_rounds)
        self.thoughts = thoughts
        self.effort = effort
        self.memory = memory
        self._memory = TurnMemory() if memory else None

        self.model: str = resolve_model(model)
        if effort == "none" and self.model not in THINKING_OFF_MODE:
            raise ValueError(f"{self.model} cannot turn thinking off")
        self.max_tool_rounds: int = max_tool_rounds
        self.plan: Plan = Plan()
        self.lessons: list[str] | None = None if lessons is None else list(lessons)
        self._tools = self._tools_for(2)
        self._system_blocks = self._system_for(2)
        self._outbox: list[OutgoingMessage] = []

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
        self._truncated = 0
        self._input_tokens: int = 0
        self._cache_creation_input_tokens: int = 0
        self._cache_read_input_tokens: int = 0
        self._output_tokens: int = 0
        self._turn = TurnTelemetry(self.usage_stats())

    def _output_options(self) -> dict[str, Any]:
        if self.effort is None:
            return {"max_tokens": DEFAULT_MAX_TOKENS}
        if self.effort == "none":
            mode = THINKING_OFF_MODE[self.model]
            options: dict[str, Any] = {"max_tokens": DEFAULT_MAX_TOKENS, "thinking": {"type": mode}}
            if mode == "between_tools":
                options["output_config"] = {"effort": "low"}
            return options
        return {"max_tokens": EFFORT_MAX_TOKENS, "output_config": {"effort": self.effort}}

    def _tools_for(self, num_players: int) -> list[dict[str, Any]]:
        tools = [to_anthropic_tool(spec) for spec in tool_specs(self.memory, num_players >= 3)]
        tools[-1]["cache_control"] = {"type": "ephemeral"}
        return tools

    def _system_for(self, num_players: int) -> list[dict[str, Any]]:
        text = build_system_prompt(self.lessons, memory=self.memory, num_players=num_players)
        return [{**SYSTEM_BLOCKS[0], "text": text}]

    def pop_outgoing_messages(self) -> list[OutgoingMessage]:
        """Return the messages sent through send_message since the last call."""
        messages, self._outbox = self._outbox, []
        return messages

    def reset(self, player_id: str | None = None, seed: int | None = None) -> None:
        """Clear the Plan and rolling memory for a fresh match."""
        _ = (player_id, seed)
        self.plan = Plan()
        self._memory = TurnMemory() if self.memory else None
        self._outbox = []

    def choose_identity(self, seat: str, num_players: int) -> tuple[str, str] | None:
        """CONTRACT (scon-hb2, piece llm): one pre-game choose_identity request.

        Returns the raw (title, name) answer, or None on any failure; never raises.
        Counts in usage_stats(); last_turn_meta() then describes this call alone.
        """
        self._turn = TurnTelemetry(self.usage_stats())
        self._calls += 1
        try:
            try:
                with self._turn.time_call():
                    response = self._client.messages.create(
                        model=self.model,
                        **self._output_options(),
                        system=IDENTITY_SYSTEM_TEXT,
                        messages=[
                            {"role": "user", "content": build_identity_prompt(seat, num_players)}
                        ],
                        tools=[to_anthropic_tool(CHOOSE_IDENTITY_SPEC)],
                        tool_choice={"type": "tool", "name": CHOOSE_IDENTITY_SPEC.name},
                    )
                self._record_usage(response)
                self._turn.record_tokens(self.usage_stats())
                pick = None
                for block in getattr(response, "content", None) or []:
                    if _block_attr(block, "type") != "tool_use":
                        continue
                    name = _block_attr(block, "name")
                    if isinstance(name, str):
                        self._turn.tools[name] += 1
                    if pick is None and name == CHOOSE_IDENTITY_SPEC.name:
                        pick = parse_identity_payload(_block_attr(block, "input"))
            except Exception as exc:
                logger.warning("choose_identity failed for %s: %s", seat, exc)
                pick = None
            if pick is None:
                self._errors += 1
            return pick
        finally:
            self._turn.finish()

    def usage_stats(self) -> dict[str, int]:
        """Return cumulative API call, error, and token telemetry across all tool rounds."""
        return {
            "calls": self._calls,
            "errors": self._errors,
            "truncated": self._truncated,
            "input_tokens": self._input_tokens,
            "cache_creation_input_tokens": self._cache_creation_input_tokens,
            "cache_read_input_tokens": self._cache_read_input_tokens,
            "output_tokens": self._output_tokens,
        }

    def last_turn_meta(self) -> dict[str, Any]:
        """Return the current memory and token totals across this turn's calls."""
        meta = {
            "plan": asdict(self.plan),
            **self._turn.meta(self.thoughts, self.effort, self._truncated),
        }
        if self.lessons is not None:
            meta["lessons_hash"] = lessons_hash(self.lessons)
        if self._memory is not None:
            meta.update(self._memory.meta())
        return meta

    def _record_usage(self, response: Any) -> None:
        if getattr(response, "stop_reason", None) == "max_tokens":
            self._truncated += 1
        usage_obj = getattr(response, "usage", None)
        if usage_obj is None:
            return
        self._input_tokens += int(getattr(usage_obj, "input_tokens", 0) or 0)
        self._cache_creation_input_tokens += int(
            getattr(usage_obj, "cache_creation_input_tokens", 0) or 0
        )
        self._cache_read_input_tokens += int(getattr(usage_obj, "cache_read_input_tokens", 0) or 0)
        self._output_tokens += int(getattr(usage_obj, "output_tokens", 0) or 0)

    def get_orders(self, obs: PlayerObservation) -> list[Order]:
        """Execute up to `max_tool_rounds` of tactical tool use and return legal turn orders."""
        self._turn = TurnTelemetry(self.usage_stats())
        self._outbox = []
        if obs.num_players >= 3:
            self._tools = self._tools_for(obs.num_players)
            self._system_blocks = self._system_for(obs.num_players)
        else:
            self._tools = self._tools_for(2)
            self._system_blocks = self._system_for(2)
        try:
            self.plan = prune_expired_intents(self.plan, obs.turn)
            try:
                orders = self._play_turn(obs)
            except (ValueError, TypeError) as exc:
                self._errors += 1
                logger.warning("Malformed Anthropic reply on turn %s: %s", obs.turn, exc)
                orders = []
            if self._memory is not None:
                self._memory.record(obs, orders)
            return orders
        finally:
            self._turn.finish()

    def _play_turn(self, obs: PlayerObservation) -> list[Order]:
        prefix, body = build_user_message_parts(obs, self.plan, self._memory)
        user_content: str | list[dict[str, Any]] = body
        if prefix:
            user_content = [
                {"type": "text", "text": prefix, "cache_control": {"type": "ephemeral"}},
                {"type": "text", "text": body},
            ]

        messages: list[dict[str, Any]] = [{"role": "user", "content": user_content}]

        nudged = False
        for round_idx in range(self.max_tool_rounds):
            is_last_round = round_idx == self.max_tool_rounds - 1

            # Mark only the outgoing copy so earlier rounds retain no breakpoint.
            request_messages = messages.copy()
            if round_idx > 0:
                blocks = messages[-1]["content"].copy()
                blocks[-1] = {**blocks[-1], "cache_control": {"type": "ephemeral"}}
                request_messages[-1] = {"role": "user", "content": blocks}

            self._calls += 1
            try:
                with self._turn.time_call():
                    response = self._client.messages.create(
                        model=self.model,
                        **self._output_options(),
                        system=self._system_blocks,
                        messages=request_messages,
                        tools=self._tools,
                        tool_choice={"type": "auto"},
                    )
            except anthropic.APIError as exc:
                self._errors += 1
                status = getattr(exc, "status_code", None)
                if status in FATAL_HTTP_STATUSES or (
                    status == 400
                    and any(term in str(exc).lower() for term in ("credit balance", "billing"))
                ):
                    message = f"claude:v1 fatal API error on turn {obs.turn}: {exc}"
                    logger.error(message)
                    raise FatalProviderError(message) from exc
                logger.warning("Anthropic API error on turn %s: %s", obs.turn, exc)
                return []

            self._record_usage(response)
            self._turn.record_tokens(self.usage_stats())

            content = getattr(response, "content", None)
            if not isinstance(content, list):
                self._errors += 1
                logger.warning(
                    "Malformed Anthropic response on turn %s: missing content list", obs.turn
                )
                return []

            tool_blocks = [b for b in content if _block_attr(b, "type") == "tool_use"]
            for block in tool_blocks:
                name = _block_attr(block, "name")
                if isinstance(name, str):
                    self._turn.tools[name] += 1
            if not tool_blocks:
                if content and not nudged and not is_last_round:
                    nudged = True
                    messages.append(
                        {"role": "assistant", "content": _serialize_assistant_content(content)}
                    )
                    nudge = [{"type": "text", "text": FINALIZE_NUDGE}]
                    messages.append({"role": "user", "content": nudge})
                    continue
                self._errors += 1
                logger.warning(
                    "Anthropic response on turn %s round %s contained no tool_use blocks",
                    obs.turn,
                    round_idx + 1,
                )
                return []

            tool_results: list[dict[str, Any]] = []
            tool_blocks.sort(
                key=lambda block: _block_attr(block, "name") == FINALIZE_TURN_SPEC.name
            )
            for block in tool_blocks:
                tool_id = str(_block_attr(block, "id", ""))
                tool_name = _block_attr(block, "name")
                payload = _block_attr(block, "input")

                result = run_tool(
                    obs,
                    tool_name,
                    payload,
                    is_last_round=is_last_round,
                    memory=self._memory,
                    outbox=self._outbox,
                )
                if isinstance(result, FinalizedTurn):
                    if result.orders is None:
                        self._errors += 1
                        logger.warning(
                            "Invalid finalize_turn orders on final round of turn %s", obs.turn
                        )
                        return []
                    if result.plan is not None:
                        self.plan = result.plan
                    return result.orders

                entry: dict[str, Any] = {
                    "type": "tool_result",
                    "tool_use_id": tool_id,
                    "content": result.content,
                }
                if result.is_error:
                    entry["is_error"] = True
                tool_results.append(entry)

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
