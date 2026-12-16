"""Unified controller spec registry for bots, humans, and future agents."""

from __future__ import annotations

from collections.abc import Callable

from ..env.controller import Controller
from .bots import GreedyExpansionBot, PassiveBot

HUMAN_SPEC = "human"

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


def _build_claude_v0(spec: str, _seed: int) -> Controller:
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
    if spec == "claude:v1":
        from .claude_v1 import ClaudeV1Player

        return ClaudeV1Player()
    if spec.startswith("claude:v1:"):
        model = spec[len("claude:v1:") :]
        if not model.strip():
            raise _unknown_spec_error(spec)
        from .claude_v1 import ClaudeV1Player

        return ClaudeV1Player(model=model)
    raise _unknown_spec_error(spec)


def _build_openai_v1(spec: str, _seed: int) -> Controller:
    from .openai_v1 import OpenAIV1Player

    if spec == "openai:v1":
        return OpenAIV1Player()
    model = spec.removeprefix("openai:v1:")
    if not model.strip():
        raise _unknown_spec_error(spec)
    return OpenAIV1Player(model=model)


register_controller("bot:passive", _build_passive)
register_controller("bot:greedy", _build_greedy)
register_controller("claude:v0", _build_claude_v0)
register_controller("claude:v1", _build_claude_v1)
register_controller("openai:v1", _build_openai_v1)
