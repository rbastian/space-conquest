"""Tactical OpenAI opponent using the Responses API and shared v1 tools."""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Sequence
from dataclasses import asdict
from typing import Any, TypedDict, cast

import openai
from openai.types.responses import FunctionToolParam, Response, ResponseInputParam
from openai.types.shared import ReasoningEffort
from openai.types.shared_params import Reasoning

from ..env.observation import PlayerObservation
from ..learn.lessons import lessons_hash
from ..models.order import Order
from .llm_v1_common import (
    CHOOSE_IDENTITY_SPEC,
    DEFAULT_TOOL_ROUNDS,
    FATAL_HTTP_STATUSES,
    FINALIZE_NUDGE,
    FINALIZE_TURN_SPEC,
    IDENTITY_SYSTEM_TEXT,
    FatalProviderError,
    FinalizedTurn,
    OutgoingMessage,
    Plan,
    TurnMemory,
    TurnTelemetry,
    build_identity_prompt,
    build_system_prompt,
    build_user_message,
    parse_identity_payload,
    prune_expired_intents,
    run_tool,
    to_openai_tool,
    tool_specs,
    validate_tool_rounds,
)
from .openai_common import DEFAULT_MODEL_ALIAS, resolve_model

logger = logging.getLogger(__name__)


class _RequestOptions(TypedDict, total=False):
    reasoning: Reasoning


def _is_fatal(exc: openai.OpenAIError) -> bool:
    if getattr(exc, "status_code", None) in FATAL_HTTP_STATUSES:
        return True
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        body = body.get("error", body)
    code = body.get("code") if isinstance(body, dict) else None
    fatal_codes = ("insufficient_quota", "billing_hard_limit_reached")
    return getattr(exc, "code", None) in fatal_codes or code in fatal_codes


class OpenAIV1Player:
    """Keep a strategic plan across turns and a Responses conversation within each turn."""

    def __init__(
        self,
        model: str = DEFAULT_MODEL_ALIAS,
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
        self.model = resolve_model(model)
        self.max_tool_rounds = max_tool_rounds
        self.plan = Plan()
        self.lessons: list[str] | None = None if lessons is None else list(lessons)
        self._tools = self._tools_for(2)
        self._instructions = build_system_prompt(self.lessons, memory=memory)
        self._outbox: list[OutgoingMessage] = []
        self._owns_client = client is None
        if client is None:
            api_key = os.environ.get("OPENAI_API_KEY", "").strip()
            if not api_key:
                raise ValueError("OPENAI_API_KEY must be set and non-empty.")
            # Do not let OPENAI_BASE_URL redirect the key to another provider.
            client = openai.OpenAI(api_key=api_key, base_url="https://api.openai.com/v1")
        self._client = client
        self._usage = {
            "calls": 0,
            "errors": 0,
            "truncated": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "cached_input_tokens": 0,
            "reasoning_tokens": 0,
        }
        self._turn = TurnTelemetry(self.usage_stats())

    def _request_options(self, *, naming: bool = False) -> _RequestOptions:
        reasoning: Reasoning = {}
        if self.effort is not None:
            reasoning["effort"] = cast(ReasoningEffort, self.effort)
        if self.thoughts and self.effort != "none" and (not naming or self.effort is not None):
            reasoning["summary"] = "auto"
        return {"reasoning": reasoning} if reasoning else {}

    def _tools_for(self, num_players: int) -> list[FunctionToolParam]:
        return [
            cast(FunctionToolParam, {**to_openai_tool(spec), "strict": False})
            for spec in tool_specs(self.memory, num_players >= 3)
        ]

    def pop_outgoing_messages(self) -> list[OutgoingMessage]:
        """Return the messages sent through send_message since the last call."""
        messages, self._outbox = self._outbox, []
        return messages

    def reset(self, player_id: str | None = None, seed: int | None = None) -> None:
        self.plan = Plan()
        self._memory = TurnMemory() if self.memory else None
        self._outbox = []

    def close(self) -> None:
        close = getattr(self._client, "close", None)
        if self._owns_client and callable(close):
            close()

    def choose_identity(self, seat: str, num_players: int) -> tuple[str, str] | None:
        """CONTRACT (scon-hb2, piece llm): one pre-game choose_identity request.

        Returns the raw (title, name) answer, or None on any failure; never raises.
        Counts in usage_stats(); last_turn_meta() then describes this call alone.
        """
        self._turn = TurnTelemetry(self.usage_stats())
        self._usage["calls"] += 1
        try:
            try:
                tool = cast(
                    FunctionToolParam, {**to_openai_tool(CHOOSE_IDENTITY_SPEC), "strict": False}
                )
                with self._turn.time_call():
                    response: Response = self._client.responses.create(
                        model=self.model,
                        instructions=IDENTITY_SYSTEM_TEXT,
                        tools=[tool],
                        tool_choice={"type": "function", "name": CHOOSE_IDENTITY_SPEC.name},
                        input=[
                            {"role": "user", "content": build_identity_prompt(seat, num_players)}
                        ],
                        **self._request_options(naming=True),
                    )
                self._record_usage(response)
                self._turn.record_tokens(self.usage_stats())
                pick = None
                for item in response.output or []:
                    if item.type != "function_call" or not item.name:
                        continue
                    self._turn.tools[item.name] += 1
                    if pick is None and item.name == CHOOSE_IDENTITY_SPEC.name:
                        pick = parse_identity_payload(json.loads(item.arguments))
            except Exception as exc:
                logger.warning("choose_identity failed for %s: %s", seat, exc)
                pick = None
            if pick is None:
                self._usage["errors"] += 1
            return pick
        finally:
            self._turn.finish()

    def usage_stats(self) -> dict[str, int]:
        return self._usage.copy()

    def last_turn_meta(self) -> dict[str, Any]:
        meta = {
            "plan": asdict(self.plan),
            **self._turn.meta(self.thoughts, self.effort, self._usage["truncated"]),
        }
        if self.lessons is not None:
            meta["lessons_hash"] = lessons_hash(self.lessons)
        if self._memory is not None:
            meta.update(self._memory.meta())
        return meta

    def _record_usage(self, response: Response) -> None:
        if (
            response.status == "incomplete"
            and response.incomplete_details is not None
            and response.incomplete_details.reason == "max_output_tokens"
        ):
            self._usage["truncated"] += 1
        usage = response.usage
        if usage is None:
            return
        self._usage["input_tokens"] += usage.input_tokens
        self._usage["output_tokens"] += usage.output_tokens
        inputs = getattr(usage, "input_tokens_details", None)
        outputs = getattr(usage, "output_tokens_details", None)
        self._usage["cached_input_tokens"] += getattr(inputs, "cached_tokens", 0) or 0
        self._usage["reasoning_tokens"] += getattr(outputs, "reasoning_tokens", 0) or 0

    def get_orders(self, obs: PlayerObservation) -> list[Order]:
        self._turn = TurnTelemetry(self.usage_stats())
        self._outbox = []
        self._tools = self._tools_for(obs.num_players)
        self._instructions = build_system_prompt(
            self.lessons, memory=self.memory, num_players=obs.num_players
        )
        try:
            self.plan = prune_expired_intents(self.plan, obs.turn)
            try:
                orders = self._play_turn(obs)
            except (
                openai.OpenAIError,
                ValueError,
                TypeError,
                AttributeError,
                OverflowError,
                RecursionError,
            ) as exc:
                self._usage["errors"] += 1
                if isinstance(exc, openai.OpenAIError) and _is_fatal(exc):
                    raise FatalProviderError(
                        f"openai:v1 fatal API error on turn {obs.turn}: {exc}"
                    ) from exc
                logger.warning("OpenAI turn %s failed: %s", obs.turn, exc)
                orders = []
            if self._memory is not None:
                self._memory.record(obs, orders)
            return orders
        finally:
            self._turn.finish()

    def _play_turn(self, obs: PlayerObservation) -> list[Order]:
        options = self._request_options()
        previous_id = None
        inputs: ResponseInputParam = [
            {"role": "user", "content": build_user_message(obs, self.plan, self._memory)}
        ]
        nudged = False
        for round_number in range(1, self.max_tool_rounds + 1):
            last = round_number == self.max_tool_rounds
            self._usage["calls"] += 1
            with self._turn.time_call():
                response: Response = self._client.responses.create(
                    model=self.model,
                    instructions=self._instructions,
                    tools=self._tools,
                    input=inputs,
                    previous_response_id=previous_id,
                    **options,
                )
            self._record_usage(response)
            self._turn.record_tokens(self.usage_stats())
            for item in response.output or []:
                if item.type == "function_call" and item.name:
                    self._turn.tools[item.name] += 1
                elif self.thoughts and item.type == "reasoning":
                    self._turn.thoughts.extend(
                        summary.text for summary in item.summary if summary.text
                    )
            if response.error or response.status not in (None, "completed"):
                raise ValueError(f"Unsuccessful response ({response.status})")
            if not response.id or not isinstance(response.output, list) or not response.output:
                raise ValueError("Missing response ID or output")

            # The response ID retains reasoning and all calls. Send only new inputs.
            previous_id = response.id
            inputs = []
            calls = (item for item in response.output if item.type == "function_call")
            for item in sorted(calls, key=lambda call: call.name == FINALIZE_TURN_SPEC.name):
                if not item.call_id or not item.name or item.status not in (None, "completed"):
                    raise ValueError("Invalid function call")
                payload = json.loads(item.arguments)
                result = run_tool(
                    obs,
                    item.name,
                    payload,
                    is_last_round=last,
                    memory=self._memory,
                    outbox=self._outbox,
                )
                if isinstance(result, FinalizedTurn):
                    if result.orders is None:
                        raise ValueError("Invalid finalize_turn orders")
                    if result.plan is not None:
                        self.plan = result.plan
                    return result.orders

                inputs.append(
                    {
                        "type": "function_call_output",
                        "call_id": item.call_id,
                        "output": result.content,
                    }
                )

            if not inputs:
                if nudged or last:
                    raise ValueError("No function call after nudge or on last round")
                nudged = True
                inputs.append({"role": "user", "content": FINALIZE_NUDGE})

        raise ValueError(f"Exhausted {self.max_tool_rounds} rounds without finalize_turn")
