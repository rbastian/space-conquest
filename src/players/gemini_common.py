"""Gemini model aliases for controller specs."""

DEFAULT_MODEL_ALIAS = "hydrogen"
MODEL_ALIASES = {
    "hydrogen": "gemini-4-hydrogen",
    "neon": "gemini-4-neon",
    "carbon": "gemini-4-carbon",
    "flash-lite": "gemini-3.5-flash-lite",
}


def resolve_model(model: str) -> str:
    """Resolve an alias or pass through a model ID."""
    if not isinstance(model, str) or not model.strip():
        raise ValueError("Gemini model name must be a non-empty string.")
    return MODEL_ALIASES.get(model, model)
