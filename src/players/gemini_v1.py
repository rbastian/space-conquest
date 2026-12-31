"""Tactical Gemini opponent using the Developer API and shared v1 tools."""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Sequence
from dataclasses import asdict
from typing import Any

import httpx
import httpx2
from google import genai
from google.genai import errors, types

from ..env.observation import PlayerObservation
from ..learn.lessons import lessons_hash
from ..models.order import Order
from .gemini_common import DEFAULT_MODEL_ALIAS, resolve_model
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
    to_gemini_tool,
    tool_specs,
    validate_tool_rounds,
)

logger = logging.getLogger(__name__)

DEFAULT_REQUEST_TIMEOUT_MS = 120_000
DEFAULT_RETRY_ATTEMPTS = 3
RETRYABLE_HTTP_STATUS_CODES = (408, 429, 500, 502, 503, 504)


def _is_fatal(exc: errors.APIError) -> bool:
    if exc.code != 400:
        return exc.code in FATAL_HTTP_STATUSES
    # The SDK includes structured ErrorInfo reasons in the exception text.
    details = str(exc).lower()
    return any(
        term in details
        for term in ("api_key_invalid", "api key not valid", "invalid api key", "billing")
    )


class GeminiV1Player:
    """Keep a plan across turns and a Gemini conversation within each turn."""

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
        self.lessons = None if lessons is None else list(lessons)
        self._owns_client = client is None
        if client is None:
            api_key = os.environ.get("GEMINI_API_KEY", "").strip()
            if not api_key:
                raise ValueError("GEMINI_API_KEY must be set and non-empty.")
            client = genai.Client(api_key=api_key, vertexai=False)
        self._client = client
        self._config = self._config_for(2)
        self._outbox: list[OutgoingMessage] = []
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

    def _config_for(self, num_players: int) -> types.GenerateContentConfig:
        config = types.GenerateContentConfig(
            # Override GOOGLE_GEMINI_BASE_URL so the key stays on the Developer API.
            http_options=types.HttpOptions(
                base_url="https://generativelanguage.googleapis.com/",
                timeout=DEFAULT_REQUEST_TIMEOUT_MS,
                retry_options=types.HttpRetryOptions(
                    attempts=DEFAULT_RETRY_ATTEMPTS,
                    http_status_codes=list(RETRYABLE_HTTP_STATUS_CODES),
                ),
            ),
            system_instruction=build_system_prompt(
                self.lessons, memory=self.memory, num_players=num_players
            ),
            tools=[
                types.Tool(
                    function_declarations=[
                        to_gemini_tool(s) for s in tool_specs(self.memory, num_players >= 3)
                    ]
                )
            ],
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        )
        if self.effort == "none":
            config.thinking_config = types.ThinkingConfig(thinking_budget=0)
        elif self.thoughts or self.effort is not None:
            thinking = types.ThinkingConfig()
            if self.thoughts:
                thinking.include_thoughts = True
            if self.effort is not None:
                thinking.thinking_level = types.ThinkingLevel(self.effort.upper())
            config.thinking_config = thinking
        return config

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

    def _check_budget_rejection(self, exc: Exception) -> None:
        if self.effort == "none" and isinstance(exc, errors.APIError) and exc.code == 400:
            details = str(exc).lower()
            if "thinking" in details or "budget" in details:
                raise FatalProviderError(f"{self.model} cannot turn thinking off: {exc}") from exc

    def choose_identity(self, seat: str, num_players: int) -> tuple[str, str] | None:
        """CONTRACT (scon-hb2, piece llm): one pre-game choose_identity request.

        Returns the raw (title, name) answer, or None on ordinary failures.
        A rejected zero thinking budget aborts the game.
        Counts in usage_stats(); last_turn_meta() then describes this call alone.
        """
        self._turn = TurnTelemetry(self.usage_stats())
        self._usage["calls"] += 1
        try:
            try:
                config = types.GenerateContentConfig(
                    http_options=self._config.http_options,
                    system_instruction=IDENTITY_SYSTEM_TEXT,
                    tools=[
                        types.Tool(function_declarations=[to_gemini_tool(CHOOSE_IDENTITY_SPEC)])
                    ],
                    tool_config=types.ToolConfig(
                        function_calling_config=types.FunctionCallingConfig(
                            mode=types.FunctionCallingConfigMode.ANY,
                            allowed_function_names=[CHOOSE_IDENTITY_SPEC.name],
                        )
                    ),
                    automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
                )
                if self.effort is not None:
                    config.thinking_config = self._config.thinking_config
                with self._turn.time_call():
                    response = self._client.models.generate_content(
                        model=self.model,
                        contents=[
                            types.Content(
                                role="user",
                                parts=[types.Part(text=build_identity_prompt(seat, num_players))],
                            )
                        ],
                        config=config,
                    )
                self._record_usage(response)
                self._turn.record_tokens(self.usage_stats())
                pick = None
                candidates = response.candidates or []
                content = candidates[0].content if candidates else None
                parts = (content.parts if content else None) or []
                for part in parts:
                    call = part.function_call
                    if call is None or not call.name:
                        continue
                    self._turn.tools[call.name] += 1
                    if pick is None and call.name == CHOOSE_IDENTITY_SPEC.name:
                        pick = parse_identity_payload(call.args)
            except Exception as exc:
                self._usage["errors"] += 1
                self._check_budget_rejection(exc)
                logger.warning("choose_identity failed for %s: %s", seat, exc)
                return None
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

    def _record_usage(self, response: types.GenerateContentResponse) -> None:
        if any(c.finish_reason == types.FinishReason.MAX_TOKENS for c in response.candidates or []):
            self._usage["truncated"] += 1
        usage = getattr(response, "usage_metadata", None)
        self._usage["input_tokens"] += getattr(usage, "prompt_token_count", None) or 0
        self._usage["output_tokens"] += getattr(usage, "candidates_token_count", None) or 0
        self._usage["cached_input_tokens"] += (
            getattr(usage, "cached_content_token_count", None) or 0
        )
        self._usage["reasoning_tokens"] += getattr(usage, "thoughts_token_count", None) or 0

    def get_orders(self, obs: PlayerObservation) -> list[Order]:
        self._turn = TurnTelemetry(self.usage_stats())
        self._outbox = []
        self._config = self._config_for(obs.num_players)
        try:
            self.plan = prune_expired_intents(self.plan, obs.turn)
            try:
                orders = self._play_turn(obs)
            except (
                errors.APIError,
                httpx.HTTPError,
                httpx2.HTTPError,
                ValueError,
                TypeError,
                AttributeError,
                OverflowError,
                RecursionError,
            ) as exc:
                self._usage["errors"] += 1
                self._check_budget_rejection(exc)
                if isinstance(exc, errors.APIError) and _is_fatal(exc):
                    raise FatalProviderError(
                        f"gemini:v1 fatal API error on turn {obs.turn}: {exc}"
                    ) from exc
                logger.warning("Gemini turn %s failed: %s", obs.turn, exc)
                orders = []
            if self._memory is not None:
                self._memory.record(obs, orders)
            return orders
        finally:
            self._turn.finish()

    def _play_turn(self, obs: PlayerObservation) -> list[Order]:
        message = build_user_message(obs, self.plan, self._memory)
        contents = [types.Content(role="user", parts=[types.Part(text=message)])]
        nudged = False
        for round_number in range(1, self.max_tool_rounds + 1):
            last = round_number == self.max_tool_rounds
            self._usage["calls"] += 1
            with self._turn.time_call():
                response: types.GenerateContentResponse = self._client.models.generate_content(
                    model=self.model, contents=contents, config=self._config
                )
            self._record_usage(response)
            self._turn.record_tokens(self.usage_stats())
            if not isinstance(response.candidates, list) or not response.candidates:
                raise ValueError("Missing Gemini candidates")
            content = response.candidates[0].content
            if content is None or not isinstance(content.parts, list) or not content.parts:
                raise ValueError("Missing Gemini content parts")

            for part in content.parts:
                if part.function_call and part.function_call.name:
                    self._turn.tools[part.function_call.name] += 1
                if self.thoughts and part.thought and part.text:
                    self._turn.thoughts.append(part.text)

            # Replay the complete model turn, including thought signatures on any part.
            contents.append(content)
            replies: list[types.Part] = []
            calls = (part.function_call for part in content.parts if part.function_call is not None)
            for call in sorted(calls, key=lambda call: call.name == FINALIZE_TURN_SPEC.name):
                if not call.name or not isinstance(call.args, dict):
                    raise ValueError("Invalid Gemini function call")
                result = run_tool(
                    obs,
                    call.name,
                    call.args,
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

                answer = types.FunctionResponse(
                    name=call.name, id=call.id, response=json.loads(result.content)
                )
                replies.append(types.Part(function_response=answer))

            if not replies:
                if nudged or last:
                    raise ValueError("No function call after nudge or on last round")
                nudged = True
                replies.append(types.Part(text=FINALIZE_NUDGE))
            contents.append(types.Content(role="user", parts=replies))

        raise ValueError(f"Exhausted {self.max_tool_rounds} rounds without finalize_turn")
