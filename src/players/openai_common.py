"""OpenAI model aliases for controller specs."""

DEFAULT_MODEL_ALIAS = "sol"
MODEL_ALIASES = {"sol": "gpt-6.2-sol", "astra": "gpt-6.3-astra"}


def resolve_model(model: str) -> str:
    """Resolve an alias or pass through a model ID."""
    if not isinstance(model, str) or not model.strip():
        raise ValueError("OpenAI model name must be a non-empty string.")
    return MODEL_ALIASES.get(model, model)
