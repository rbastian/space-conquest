"""Player naming: who plays each seat, as shown to players and to LLM prompts.

Names follow the controller spec in each seat. The internal seat ids ("p1", "p2")
are unchanged; only the display names are built here.
"""

from __future__ import annotations

from collections.abc import Mapping
from random import Random

# Admiral surname pool (10 names)
ADMIRAL_SURNAMES = [
    "Krios",  # Greek-inspired, commanding
    "Vex",  # Sharp, tactical, ominous
    "Thalion",  # Elvish-inspired, noble
    "Dravin",  # Strong, authoritative
    "Seris",  # Elegant, strategic
    "Korvan",  # Military, disciplined
    "Nexus",  # Sci-fi, interconnected intelligence
    "Rylon",  # Clean, futuristic
    "Thane",  # Noble title, historical gravitas
    "Vorel",  # Mysterious, alien
]

_V1_SUFFIXES = (":lessons", ":memory")


def _providers() -> dict[str, tuple[str, dict[str, str], str]]:
    """Map provider -> (default alias, alias table, word for models outside the table).

    Imported here, not at module level: the players package imports the env, which imports
    this module.
    """
    from ..players import claude_common, gemini_common, openai_common

    return {
        "claude": (claude_common.DEFAULT_MODEL_ALIAS, claude_common.MODEL_ALIASES, "Claude"),
        "gemini": (gemini_common.DEFAULT_MODEL_ALIAS, gemini_common.MODEL_ALIASES, "Gemini"),
        "openai": (openai_common.DEFAULT_MODEL_ALIAS, openai_common.MODEL_ALIASES, "OpenAI"),
    }


def _model_word(spec: str) -> str:
    """Return the model word of an LLM spec, e.g. 'Opus' for 'claude:v1:opus:memory'."""
    base = spec
    while base.endswith(_V1_SUFFIXES):
        base = base.rpartition(":")[0]
    provider, _, rest = base.partition(":")
    default, aliases, provider_word = _providers()[provider]
    _, _, model = rest.partition(":")
    if not model:
        return default.capitalize()
    if model in aliases:
        return model.capitalize()
    for alias, model_id in aliases.items():
        if model_id == model:
            return alias.capitalize()
    return provider_word


def _surname(seat: str, seed: int) -> str:
    """Pick the surname for `seat` so that no two seats share one in the same game.

    P1 and P2 draw exactly as in 2-player games; P3 and P4 continue the same stream
    and pick from the names still unused.
    """
    rng = Random(seed)
    first = rng.randrange(len(ADMIRAL_SURNAMES))
    second = (first + 1 + rng.randrange(len(ADMIRAL_SURNAMES) - 1)) % len(ADMIRAL_SURNAMES)
    picks = [first, second]
    for _ in ("p3", "p4"):
        left = [i for i in range(len(ADMIRAL_SURNAMES)) if i not in picks]
        picks.append(left[rng.randrange(len(left))])
    index = {"p1": 0, "p2": 1, "p3": 2, "p4": 3}[seat]
    return ADMIRAL_SURNAMES[picks[index]]


def get_player_display_name(seat: str, spec: str, seed: int) -> str:
    """Return the bare display name for the controller `spec` playing `seat`.

    Examples:
        >>> get_player_display_name("p1", "human", 42)
        'Commander'
        >>> get_player_display_name("p2", "bot:greedy", 42)
        'Greedy Bot'
        >>> get_player_display_name("p1", "gemini:v1", 42)  # doctest: +SKIP
        'Admiral Hydrogen Krios'
    """
    if spec == "human":
        return "Commander"
    if spec == "bot:greedy":
        return "Greedy Bot"
    if spec == "bot:passive":
        return "Passive Bot"
    if spec.partition(":")[0] not in _providers():
        return spec  # not a controller this game names; show the spec itself
    return f"Admiral {_model_word(spec)} {_surname(seat, seed)}"


def player_label(seat: str, name: str) -> str:
    """Return the player-facing label: the name followed by the seat, e.g. 'Commander (P2)'."""
    return f"{name} ({seat.upper()})"


def player_display_names(controllers: Mapping[str, str], seed: int) -> dict[str, str]:
    """Return the labelled display name of every seat, e.g. {'p1': 'Admiral Hydrogen Vex (P1)'}."""
    return {
        seat: player_label(seat, get_player_display_name(seat, spec, seed))
        for seat, spec in controllers.items()
    }
