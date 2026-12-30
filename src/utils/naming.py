"""Player naming: who plays each seat, as shown to players and to LLM prompts.

Names follow the controller spec in each seat. The internal seat ids ("p1", "p2")
are unchanged; only the display names are built here.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from random import Random
from typing import Any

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


def player_display_names(
    controllers: Mapping[str, str],
    seed: int,
    identities: Mapping[str, Identity] | None = None,
) -> dict[str, str]:
    """Return the labelled display name of every seat, e.g. {'p1': 'Admiral Hydrogen Vex (P1)'}.

    CONTRACT (scon-hb2, piece core): a seat with an entry in ``identities`` gets
    ``identity_label(seat, spec, identities[seat])``; every other seat (bots, games
    without identities) keeps today's label.
    """
    if identities:
        raise NotImplementedError("scon-hb2 core: labels from stored identities")
    return {
        seat: player_label(seat, get_player_display_name(seat, spec, seed))
        for seat, spec in controllers.items()
    }


# --- CONTRACT (scon-hb2): chosen identities -----------------------------------------
# See specs/identity_contract.md. The constants are final; the functions are stubs
# implemented by the core piece.

TITLE_SUGGESTIONS: tuple[str, ...] = (
    "Emperor",
    "Empress",
    "Grand Admiral",
    "Admiral",
    "Vice Admiral",
    "Rear Admiral",
    "Fleet Commander",
    "Commodore",
    "Warlord",
    "Regent",
    "Marshal",
)
IDENTITY_PART_CAP = 24  # max characters of a title and of a name, after clean_part
DEFAULT_HUMAN_TITLE = "Commander"  # human title when the title answer is empty
DEFAULT_LLM_TITLE = "Admiral"  # LLM fallback title; the name is _surname(seat, seed)


@dataclass(frozen=True)
class Identity:
    """A seat's chosen title and name, fixed for the game (stored on Game.identities).

    Both parts are already cleaned. Either may be "" but never both; human seats
    always have a title.
    """

    title: str
    name: str


@dataclass(frozen=True)
class NamingResult:
    """What resolve_identities decided before turn 1."""

    # Human and LLM seats only (bots absent), deduped, seat order.
    identities: dict[str, Identity] = field(default_factory=dict)
    # LLM seats that made the pre-game request -> controller.last_turn_meta() after it
    # (None when the controller has no such hook).
    meta: dict[str, dict[str, Any] | None] = field(default_factory=dict)


def clean_part(text: str) -> str:
    """Remove control characters (category Cc, U+2028, U+2029) and trim. No truncation."""
    raise NotImplementedError("scon-hb2 core")


def full_name(identity: Identity) -> str:
    """Title and name joined by one space, empty parts skipped: 'Emperor Vale'."""
    raise NotImplementedError("scon-hb2 core")


def human_identity(title: str, name: str) -> Identity:
    """Clean and truncate both raw answers to the cap; empty title -> 'Commander'."""
    raise NotImplementedError("scon-hb2 core")


def parse_name_flag(text: str) -> Identity:
    """A --pN-name value: first word is the title, the rest the name (then human_identity)."""
    raise NotImplementedError("scon-hb2 core")


def llm_identity(pick: tuple[str, str] | None, seat: str, seed: int) -> Identity:
    """Clean a raw LLM pick; None, both empty or either over the cap -> Admiral <surname>."""
    raise NotImplementedError("scon-hb2 core")


def dedupe_identities(identities: Mapping[str, Identity]) -> dict[str, Identity]:
    """In seat order, append ' II', ' III', ... to the name of a repeated full name."""
    raise NotImplementedError("scon-hb2 core")


def identity_label(seat: str, spec: str, identity: Identity) -> str:
    """'Emperor Vale [Sonnet] (P2)' for LLM specs, 'Fleet Commander Rex (P1)' otherwise."""
    raise NotImplementedError("scon-hb2 core")


def resolve_identities(
    specs: Mapping[str, str],
    seed: int,
    *,
    controllers: Mapping[str, object] | None = None,
    ask_human: Callable[[str], tuple[str, str]] | None = None,
    preset: Mapping[str, str] | None = None,
) -> NamingResult:
    """Pick every human and LLM seat's identity before turn 1 (specs/identity_contract.md §1).

    Args:
        specs: seat -> controller spec, in seat order.
        seed: game seed, for the LLM fallback surname.
        controllers: seat -> controller of LLM seats; ``choose_identity(seat, n)`` is
            called once per LLM seat that has it (exceptions count as None).
        ask_human: seat -> raw (title, name) answers of a human seat; None means defaults.
        preset: seat -> raw --pN-name text; such seats are neither prompted nor asked.
    """
    raise NotImplementedError("scon-hb2 core")


def identity_records(
    specs: Mapping[str, str], seed: int, result: NamingResult
) -> dict[str, dict[str, Any]]:
    """Trajectory form: seat -> {"title", "name", "label"[, "meta"]} for result.identities."""
    raise NotImplementedError("scon-hb2 core")
