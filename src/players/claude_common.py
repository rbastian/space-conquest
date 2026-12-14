"""Shared Claude model alias resolution utilities."""

from __future__ import annotations

DEFAULT_MODEL_ALIAS = "sonnet"

MODEL_ALIASES: dict[str, str] = {
    "haiku": "claude-haiku-4-5",
    "sonnet": "claude-sonnet-4-5",
    "opus": "claude-opus-4-6",
}


def resolve_model(model: str) -> str:
    """Resolve a short Claude model alias (`haiku`, `sonnet`, `opus`) or pass through a model ID."""
    if not isinstance(model, str) or not model.strip():
        raise ValueError("Claude model name must be a non-empty string.")
    return MODEL_ALIASES.get(model, model)
