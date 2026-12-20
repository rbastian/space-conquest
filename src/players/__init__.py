"""Player controllers and unified controller spec registry."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .bots import GreedyExpansionBot, PassiveBot
from .claude_common import resolve_model
from .registry import create_controller, is_human_spec, register_controller

if TYPE_CHECKING:
    from .claude_v0 import ClaudeV0Player
    from .claude_v1 import ClaudeV1Player, Intent, Plan
    from .gemini_v1 import GeminiV1Player
    from .openai_v1 import OpenAIV1Player

__all__ = [
    "ClaudeV0Player",
    "ClaudeV1Player",
    "GeminiV1Player",
    "GreedyExpansionBot",
    "Intent",
    "OpenAIV1Player",
    "PassiveBot",
    "Plan",
    "create_controller",
    "is_human_spec",
    "register_controller",
    "resolve_model",
]


def __getattr__(name: str) -> Any:
    if name == "GeminiV1Player":
        from .gemini_v1 import GeminiV1Player

        return GeminiV1Player
    if name == "OpenAIV1Player":
        from .openai_v1 import OpenAIV1Player

        return OpenAIV1Player
    if name == "ClaudeV0Player":
        from .claude_v0 import ClaudeV0Player

        return ClaudeV0Player
    if name in ("ClaudeV1Player", "Intent", "Plan"):
        from . import claude_v1

        return getattr(claude_v1, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
