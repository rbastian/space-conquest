"""Player naming: who plays each seat, as shown to players and to LLM prompts.

Names follow the controller spec in each seat. The internal seat ids ("p1", "p2")
are unchanged; only the display names are built here.
"""

from __future__ import annotations

import unicodedata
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
    from ..players.registry import split_v1_suffixes

    base, _ = split_v1_suffixes(spec)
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
    identities = identities or {}
    return {
        seat: (
            identity_label(seat, spec, identities[seat])
            if seat in identities
            else player_label(seat, get_player_display_name(seat, spec, seed))
        )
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
    kept = "".join(
        ch for ch in text if unicodedata.category(ch) != "Cc" and ch not in "\u2028\u2029"
    )
    return kept.strip()


def full_name(identity: Identity) -> str:
    """Title and name joined by one space, empty parts skipped: 'Emperor Vale'."""
    return " ".join(part for part in (identity.title, identity.name) if part)


def human_identity(title: str, name: str) -> Identity:
    """Clean and truncate both raw answers to the cap; empty title -> 'Commander'."""
    clean_title = clean_part(title)[:IDENTITY_PART_CAP].strip()
    clean_name = clean_part(name)[:IDENTITY_PART_CAP].strip()
    return Identity(clean_title or DEFAULT_HUMAN_TITLE, clean_name)


def parse_name_flag(text: str) -> Identity:
    """A --pN-name value: first word is the title, the rest the name (then human_identity)."""
    parts = clean_part(text).split(None, 1)
    title = parts[0] if parts else ""
    rest = parts[1] if len(parts) > 1 else ""
    return human_identity(title, rest)


def llm_identity(pick: tuple[str, str] | None, seat: str, seed: int) -> Identity:
    """Clean a raw LLM pick; None, both empty or either over the cap -> Admiral <surname>."""
    if pick is not None:
        title, name = clean_part(pick[0]), clean_part(pick[1])
        if (title or name) and len(title) <= IDENTITY_PART_CAP and len(name) <= IDENTITY_PART_CAP:
            return Identity(title, name)
    return Identity(DEFAULT_LLM_TITLE, _surname(seat, seed))


_NUMERALS = ("II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X")


def _numeral(n: int) -> str:
    """Roman numeral for n >= 2."""
    if n - 2 < len(_NUMERALS):
        return _NUMERALS[n - 2]
    return str(n)


def dedupe_identities(identities: Mapping[str, Identity]) -> dict[str, Identity]:
    """In seat order, append ' II', ' III', ... to the name of a repeated full name."""
    out: dict[str, Identity] = {}
    seen: set[str] = set()
    for seat in sorted(identities):
        identity = identities[seat]
        n = 1
        while full_name(identity).casefold() in seen:
            n += 1
            identity = Identity(
                identities[seat].title, f"{identities[seat].name} {_numeral(n)}".strip()
            )
        seen.add(full_name(identity).casefold())
        out[seat] = identity
    return out


def identity_label(seat: str, spec: str, identity: Identity) -> str:
    """'Emperor Vale [Sonnet] (P2)' for LLM specs, 'Fleet Commander Rex (P1)' otherwise."""
    if spec.partition(":")[0] in _providers():
        return f"{full_name(identity)} [{_model_word(spec)}] ({seat.upper()})"
    return player_label(seat, full_name(identity))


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
            called once per LLM seat that has it (nonfatal exceptions count as None).
        ask_human: seat -> raw (title, name) answers of a human seat; None means defaults.
        preset: seat -> raw --pN-name text; such seats are neither prompted nor asked.
    """
    from ..players.llm_v1_common import FatalProviderError

    controllers = controllers or {}
    preset = preset or {}
    chosen: dict[str, Identity] = {}
    meta: dict[str, dict[str, Any] | None] = {}
    for seat in sorted(specs):
        spec = specs[seat]
        provider = spec.partition(":")[0]
        if provider == "bot":
            continue
        if seat in preset:
            chosen[seat] = parse_name_flag(preset[seat])
        elif spec == "human":
            chosen[seat] = human_identity(*(ask_human(seat) if ask_human else ("", "")))
        elif provider in _providers():
            controller = controllers.get(seat)
            ask = getattr(controller, "choose_identity", None)
            pick = None
            if callable(ask):
                try:
                    pick = ask(seat, len(specs))
                except FatalProviderError:
                    raise
                except Exception:
                    pick = None
                hook = getattr(controller, "last_turn_meta", None)
                meta[seat] = hook() if callable(hook) else None
            chosen[seat] = llm_identity(pick, seat, seed)
    return NamingResult(identities=dedupe_identities(chosen), meta=meta)


def identity_records(
    specs: Mapping[str, str], seed: int, result: NamingResult
) -> dict[str, dict[str, Any]]:
    """Trajectory form: seat -> {"title", "name", "label"[, "meta"]} for result.identities."""
    records: dict[str, dict[str, Any]] = {}
    for seat, identity in result.identities.items():
        record: dict[str, Any] = {
            "title": identity.title,
            "name": identity.name,
            "label": identity_label(seat, specs[seat], identity),
        }
        if seat in result.meta:
            record["meta"] = result.meta[seat]
        records[seat] = record
    return records
