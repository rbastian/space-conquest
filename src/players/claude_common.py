"""Shared Claude model alias resolution utilities."""

from __future__ import annotations

DEFAULT_MODEL_ALIAS = "sonnet"

MODEL_ALIASES: dict[str, str] = {
    "haiku": "claude-haiku-4-5",
    "sonnet": "claude-sonnet-5-5",
    "opus": "claude-opus-5-5",
}


THINKING_OFF_MODE: dict[str, str] = {
    "claude-sonnet-5-5": "between_tools",
    "claude-haiku-4-5": "disabled",
}


def resolve_model(model: str) -> str:
    """Resolve a short Claude model alias (`haiku`, `sonnet`, `opus`) or pass through a model ID."""
    if not isinstance(model, str) or not model.strip():
        raise ValueError("Claude model name must be a non-empty string.")
    return MODEL_ALIASES.get(model, model)
