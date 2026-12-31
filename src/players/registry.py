"""Unified controller spec registry for bots, humans, and future agents."""

from __future__ import annotations

from collections.abc import Callable

from ..env.controller import Controller
from ..learn.lessons import load_lessons
from .bots import GreedyExpansionBot, PassiveBot

HUMAN_SPEC = "human"
V1_SUFFIXES = (":lessons", ":memory", ":thoughts")

EFFORT_LEVELS = {
    "claude": ("none", "low", "medium", "high", "xhigh", "max"),
    "gemini": ("none", "minimal", "low", "medium", "high", "xhigh"),
    "openai": ("none", "minimal", "low", "medium", "high", "xhigh", "max"),
}

ControllerBuilder = Callable[[str, int], Controller]

_REGISTRY: dict[str, ControllerBuilder] = {}


def is_human_spec(spec: str) -> bool:
    """Return True if `spec` designates an interactive human player seat."""
    return spec == HUMAN_SPEC


def register_controller(prefix: str, builder: ControllerBuilder) -> None:
    """Register a controller `builder(spec, seed)` for `prefix` and `prefix:*` specs."""
    cleaned = prefix.strip()
    if not cleaned:
        raise ValueError("Controller prefix must be non-empty.")
    if cleaned == HUMAN_SPEC:
        raise ValueError("Cannot register an automated builder for 'human'.")
    _REGISTRY[cleaned] = builder


def _valid_specs_display() -> str:
    specs = [HUMAN_SPEC, *_REGISTRY.keys()]
    return ", ".join(specs)


def _unknown_spec_error(spec: str) -> ValueError:
    return ValueError(f"Unknown controller spec '{spec}'. Valid specs: {_valid_specs_display()}")


def _match_builder(spec: str) -> tuple[str, ControllerBuilder] | None:
    best_prefix = ""
    best_builder: ControllerBuilder | None = None
    for prefix, builder in _REGISTRY.items():
        if spec == prefix or spec.startswith(f"{prefix}:"):
            if len(prefix) > len(best_prefix):
                best_prefix = prefix
                best_builder = builder
    if best_builder is None:
        return None
    return best_prefix, best_builder


def create_controller(spec: str, seed: int = 0) -> Controller:
    """Build an automated `Controller` from `spec` and optional `seed`.

    Raises:
        ValueError: If `spec` is `'human'` or does not match any registered controller.
    """
    if is_human_spec(spec):
        raise ValueError(
            "Cannot build an automated Controller for spec 'human'; "
            "check is_human_spec(spec) before calling create_controller."
        )

    matched = _match_builder(spec)
    if matched is None:
        raise _unknown_spec_error(spec)

    _, builder = matched
    return builder(spec, seed)


def _build_passive(spec: str, _seed: int) -> Controller:
    if spec != "bot:passive":
        raise _unknown_spec_error(spec)
    return PassiveBot()


def _build_greedy(spec: str, seed: int) -> Controller:
    if spec != "bot:greedy":
        raise _unknown_spec_error(spec)
    return GreedyExpansionBot(seed=seed)


def split_v1_suffixes(spec: str) -> tuple[str, list[str]]:
    """Separate trailing options from the model without loading lessons."""
    base = spec
    suffixes = []
    while ":" in base:
        prefix, _, suffix = base.rpartition(":")
        if not base.endswith(V1_SUFFIXES) and not suffix.startswith("effort="):
            break
        suffixes.append(suffix)
        base = prefix
    return base, suffixes


def _parse_v1_options(spec: str) -> tuple[str, list[str] | None, bool, bool, str | None]:
    base, suffixes = split_v1_suffixes(spec)
    seen = set()
    effort = None
    levels = EFFORT_LEVELS[spec.partition(":")[0]]
    if ":effort=" in base:
        raise ValueError(f"Invalid effort suffix in '{spec}'. Valid levels: {', '.join(levels)}")
    for suffix in suffixes:
        if suffix.startswith("effort="):
            level = suffix.removeprefix("effort=")
            if effort is not None or level not in levels:
                raise ValueError(f"Expected one effort level in '{spec}': {', '.join(levels)}")
            effort = level
        elif suffix in seen:
            raise ValueError(f"Controller spec '{spec}' repeats :{suffix}.")
        seen.add(suffix)
    return (
        base,
        load_lessons() if "lessons" in seen else None,
        "memory" in seen,
        "thoughts" in seen,
        effort,
    )


def _build_claude_v0(spec: str, _seed: int) -> Controller:
    if ":effort=" in spec:
        raise ValueError(f"Controller spec '{spec}': claude:v0 does not support :effort.")
    if spec.endswith(V1_SUFFIXES):
        raise ValueError(
            f"Controller spec '{spec}': claude:v0 does not support :lessons, :memory or :thoughts; "
            "use claude:v1, openai:v1 or gemini:v1."
        )
    if spec == "claude:v0":
        from .claude_v0 import ClaudeV0Player

        return ClaudeV0Player()
    if spec.startswith("claude:v0:"):
        model = spec[len("claude:v0:") :]
        if not model.strip():
            raise _unknown_spec_error(spec)
        from .claude_v0 import ClaudeV0Player

        return ClaudeV0Player(model=model)
    raise _unknown_spec_error(spec)


def _build_claude_v1(spec: str, _seed: int) -> Controller:
    from .claude_v1 import ClaudeV1Player

    base, lessons, memory, thoughts, effort = _parse_v1_options(spec)
    if base == "claude:v1":
        return ClaudeV1Player(lessons=lessons, memory=memory, thoughts=thoughts, effort=effort)
    model = base.removeprefix("claude:v1:")
    if not model.strip():
        raise _unknown_spec_error(spec)
    return ClaudeV1Player(
        model=model, lessons=lessons, memory=memory, thoughts=thoughts, effort=effort
    )


def _build_openai_v1(spec: str, _seed: int) -> Controller:
    from .openai_v1 import OpenAIV1Player

    base, lessons, memory, thoughts, effort = _parse_v1_options(spec)
    if base == "openai:v1":
        return OpenAIV1Player(lessons=lessons, memory=memory, thoughts=thoughts, effort=effort)
    model = base.removeprefix("openai:v1:")
    if not model.strip():
        raise _unknown_spec_error(spec)
    return OpenAIV1Player(
        model=model, lessons=lessons, memory=memory, thoughts=thoughts, effort=effort
    )


def _build_gemini_v1(spec: str, _seed: int) -> Controller:
    from .gemini_v1 import GeminiV1Player

    base, lessons, memory, thoughts, effort = _parse_v1_options(spec)
    if base == "gemini:v1":
        return GeminiV1Player(lessons=lessons, memory=memory, thoughts=thoughts, effort=effort)
    model = base.removeprefix("gemini:v1:")
    if not model.strip():
        raise _unknown_spec_error(spec)
    return GeminiV1Player(
        model=model, lessons=lessons, memory=memory, thoughts=thoughts, effort=effort
    )


register_controller("bot:passive", _build_passive)
register_controller("bot:greedy", _build_greedy)
register_controller("claude:v0", _build_claude_v0)
register_controller("claude:v1", _build_claude_v1)
register_controller("openai:v1", _build_openai_v1)
register_controller("gemini:v1", _build_gemini_v1)
