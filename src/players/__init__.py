"""Player controllers and unified controller spec registry."""

from .bots import GreedyExpansionBot, PassiveBot
from .claude_common import resolve_model
from .claude_v0 import ClaudeV0Player
from .claude_v1 import ClaudeV1Player, Intent, Plan
from .registry import create_controller, is_human_spec, register_controller

__all__ = [
    "ClaudeV0Player",
    "ClaudeV1Player",
    "GreedyExpansionBot",
    "Intent",
    "PassiveBot",
    "Plan",
    "create_controller",
    "is_human_spec",
    "register_controller",
    "resolve_model",
]
