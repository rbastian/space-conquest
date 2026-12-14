"""Player controllers and unified controller spec registry."""

from .bots import GreedyExpansionBot, PassiveBot
from .registry import create_controller, is_human_spec, register_controller

__all__ = [
    "GreedyExpansionBot",
    "PassiveBot",
    "create_controller",
    "is_human_spec",
    "register_controller",
]
