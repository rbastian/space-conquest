"""Contract tests for the scon-hb2 core piece: identity values, labels, resolution,
storage on Game, save/load, GameEnv and the display/observation read side.

See specs/identity_contract.md sections 1 and 2.
"""

from __future__ import annotations

import dataclasses
import json

import pytest

from src.engine.map_generator import generate_map
from src.env.game_env import GameEnv
from src.env.observation import build_observation, identity_line
from src.interface.display import DisplayManager
from src.models.game import Game
from src.utils.naming import (
    DEFAULT_HUMAN_TITLE,
    DEFAULT_LLM_TITLE,
    IDENTITY_PART_CAP,
    TITLE_SUGGESTIONS,
    Identity,
    NamingResult,
    _surname,
    clean_part,
    dedupe_identities,
    full_name,
    human_identity,
    identity_label,
    identity_records,
    llm_identity,
    parse_name_flag,
    player_display_names,
    resolve_identities,
)
from src.utils.serialization import load_game, save_game

SEED = 7
SPECS3 = {"p1": "human", "p2": "claude:v1", "p3": "gemini:v1"}


# --- constants ------------------------------------------------------------------------


def test_constants_are_the_decided_values():
    assert TITLE_SUGGESTIONS == (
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
    assert IDENTITY_PART_CAP == 24
    assert DEFAULT_HUMAN_TITLE == "Commander"
    assert DEFAULT_LLM_TITLE == "Admiral"


# --- cleaning (AC6) ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        ("  Vale  ", "Vale"),
        ("Vale\n", "Vale"),
        ("Va\x00le\x1b", "Vale"),
        ("\tVice Admiral\r\n", "Vice Admiral"),
        ("Re\u2028x\u2029", "Rex"),
        ("", ""),
        ("\n\n", ""),
    ],
)
def test_clean_part_strips_control_characters_and_trims(raw, clean):
    assert clean_part(raw) == clean


def test_clean_part_does_not_truncate():
    assert clean_part("x" * 40) == "x" * 40


def test_full_name_skips_empty_parts():
    assert full_name(Identity("Emperor", "Vale")) == "Emperor Vale"
    assert full_name(Identity("Commander", "")) == "Commander"
    assert full_name(Identity("", "Vale")) == "Vale"


def test_human_identity_trims_caps_and_defaults_the_title():
    assert human_identity("", "") == Identity("Commander", "")
    assert human_identity("  ", " Rex ") == Identity("Commander", "Rex")
    assert human_identity(" Fleet Commander\n", "Rex\t") == Identity("Fleet Commander", "Rex")
    long = human_identity("T" * 30, "N" * 30)
    assert long == Identity("T" * 24, "N" * 24)


@pytest.mark.parametrize(
    ("flag", "identity"),
    [
        ("Emperor Vale", Identity("Emperor", "Vale")),
        ("Warlord", Identity("Warlord", "")),
        ("Grand Admiral Okoro", Identity("Grand", "Admiral Okoro")),
        ("  Regent   Ashe  ", Identity("Regent", "Ashe")),
        ("", Identity("Commander", "")),
        ("Emperor " + "V" * 30, Identity("Emperor", "V" * 24)),
    ],
)
def test_parse_name_flag_first_word_is_the_title(flag, identity):
    assert parse_name_flag(flag) == identity


# --- LLM fallback (AC3) ------------------------------------------------------------------


def test_llm_identity_keeps_a_clean_pick():
    assert llm_identity(("Emperor", "Vale\n"), "p2", SEED) == Identity("Emperor", "Vale")
    assert llm_identity(("", "Vale"), "p2", SEED) == Identity("", "Vale")
    assert llm_identity(("Warlord", ""), "p2", SEED) == Identity("Warlord", "")
    assert llm_identity(("T" * 24, "N" * 24), "p2", SEED) == Identity("T" * 24, "N" * 24)


@pytest.mark.parametrize(
    "pick",
    [None, ("", ""), ("  ", "\n"), ("T" * 25, "Vale"), ("Emperor", "N" * 25)],
)
def test_llm_identity_falls_back_to_admiral_and_the_seeded_surname(pick):
    for seat in ("p1", "p2", "p3", "p4"):
        assert llm_identity(pick, seat, SEED) == Identity("Admiral", _surname(seat, SEED))


# --- duplicates (AC3) ------------------------------------------------------------------


def test_dedupe_appends_numerals_to_later_seats_in_seat_order():
    same = Identity("Emperor", "Vale")
    out = dedupe_identities({"p1": same, "p2": same, "p3": Identity("Warlord", ""), "p4": same})
    assert out == {
        "p1": Identity("Emperor", "Vale"),
        "p2": Identity("Emperor", "Vale II"),
        "p3": Identity("Warlord", ""),
        "p4": Identity("Emperor", "Vale III"),
    }


def test_dedupe_is_case_insensitive_and_handles_empty_names():
    out = dedupe_identities({"p1": Identity("Commander", ""), "p2": Identity("commander", "")})
    assert out == {"p1": Identity("Commander", ""), "p2": Identity("commander", "II")}


def test_dedupe_skips_a_numeral_already_taken():
    out = dedupe_identities(
        {
            "p1": Identity("Emperor", "Vale II"),
            "p2": Identity("Emperor", "Vale"),
            "p3": Identity("Emperor", "Vale"),
        }
    )
    assert out["p1"] == Identity("Emperor", "Vale II")
    assert out["p2"] == Identity("Emperor", "Vale")
    assert out["p3"] == Identity("Emperor", "Vale III")


def test_dedupe_leaves_distinct_names_alone():
    ids = {"p1": Identity("Emperor", "Vale"), "p2": Identity("Empress", "Vale")}
    assert dedupe_identities(ids) == ids


# --- labels (AC1, AC5) -------------------------------------------------------------------


def test_identity_label_formats():
    assert identity_label("p2", "claude:v1", Identity("Emperor", "Vale")) == (
        "Emperor Vale [Sonnet] (P2)"
    )
    assert identity_label("p1", "human", Identity("Fleet Commander", "Rex")) == (
        "Fleet Commander Rex (P1)"
    )
    assert identity_label("p3", "gemini:v1", Identity("Admiral", "Krios")) == (
        "Admiral Krios [Hydrogen] (P3)"
    )
    assert identity_label("p4", "claude:v1:opus:lessons", Identity("", "Vale")) == (
        "Vale [Opus] (P4)"
    )
    assert identity_label("p2", "openai:v1", Identity("Warlord", "")) == "Warlord [Sol] (P2)"


def test_player_display_names_reads_identities_and_keeps_bots():
    specs = {"p1": "human", "p2": "claude:v1", "p3": "bot:greedy", "p4": "bot:passive"}
    ids = {"p1": Identity("Fleet Commander", "Rex"), "p2": Identity("Emperor", "Vale")}
    assert player_display_names(specs, SEED, ids) == {
        "p1": "Fleet Commander Rex (P1)",
        "p2": "Emperor Vale [Sonnet] (P2)",
        "p3": "Greedy Bot (P3)",
        "p4": "Passive Bot (P4)",
    }


def test_player_display_names_without_identities_is_unchanged():
    today = player_display_names(SPECS3, SEED)
    assert player_display_names(SPECS3, SEED, None) == today
    assert player_display_names(SPECS3, SEED, {}) == today
    assert today["p2"] == f"Admiral Sonnet {_surname('p2', SEED)} (P2)"


# --- resolution --------------------------------------------------------------------------


class FakeLLM:
    def __init__(self, pick=None, error: BaseException | None = None, meta=True):
        self.pick = pick
        self.error = error
        self.calls: list[tuple[str, int]] = []
        if meta:
            self.last_turn_meta = lambda: {"calls": len(self.calls), "input_tokens": 5}

    def choose_identity(self, seat, num_players):
        self.calls.append((seat, num_players))
        if self.error:
            raise self.error
        return self.pick


class NoNaming:
    """An LLM controller without the hook (e.g. claude:v0)."""

    def get_orders(self, obs):
        return []


def test_resolve_calls_each_llm_once_and_asks_each_human():
    p2, p3 = FakeLLM(("Emperor", "Vale")), FakeLLM(("Warlord", "Kade"))
    asked: list[str] = []

    def ask(seat):
        asked.append(seat)
        return ("Fleet Commander", "Rex")

    result = resolve_identities(SPECS3, SEED, controllers={"p2": p2, "p3": p3}, ask_human=ask)
    assert isinstance(result, NamingResult)
    assert result.identities == {
        "p1": Identity("Fleet Commander", "Rex"),
        "p2": Identity("Emperor", "Vale"),
        "p3": Identity("Warlord", "Kade"),
    }
    assert asked == ["p1"]
    assert p2.calls == [("p2", 3)] and p3.calls == [("p3", 3)]
    assert set(result.meta) == {"p2", "p3"}
    assert result.meta["p2"] == {"calls": 1, "input_tokens": 5}


def test_resolve_bots_choose_nothing():
    specs = {"p1": "bot:greedy", "p2": "claude:v1", "p3": "bot:passive"}
    bot = FakeLLM(("Emperor", "Bot"))
    llm = FakeLLM(("Emperor", "Vale"))
    result = resolve_identities(
        specs, SEED, controllers={"p1": bot, "p2": llm, "p3": bot}, preset={"p3": "Emperor X"}
    )
    assert set(result.identities) == {"p2"}
    assert bot.calls == []
    assert set(result.meta) == {"p2"}


def test_resolve_preset_skips_prompt_and_request():
    llm = FakeLLM(("Emperor", "Vale"))

    def ask(seat):
        raise AssertionError(f"{seat} was prompted")

    result = resolve_identities(
        SPECS3,
        SEED,
        controllers={"p2": llm, "p3": FakeLLM(("Regent", "Ashe"))},
        ask_human=ask,
        preset={"p1": "Emperor Rex", "p2": "Marshal Vale"},
    )
    assert result.identities["p1"] == Identity("Emperor", "Rex")
    assert result.identities["p2"] == Identity("Marshal", "Vale")
    assert result.identities["p3"] == Identity("Regent", "Ashe")
    assert llm.calls == []
    assert set(result.meta) == {"p3"}


@pytest.mark.parametrize(
    "llm",
    [
        FakeLLM(None),
        FakeLLM(("", "")),
        FakeLLM(("T" * 25, "Vale")),
        FakeLLM(error=RuntimeError("timeout")),
        FakeLLM(error=ValueError("unparseable")),
    ],
)
def test_resolve_failed_llm_pick_falls_back_and_the_game_starts(llm):
    result = resolve_identities(SPECS3, SEED, controllers={"p2": llm})
    assert result.identities["p2"] == Identity("Admiral", _surname("p2", SEED))
    assert len(llm.calls) == 1
    assert "p2" in result.meta


def test_resolve_controller_without_hook_gets_fallback_and_no_meta():
    result = resolve_identities(
        {"p1": "claude:v0", "p2": "bot:greedy"}, SEED, controllers={"p1": NoNaming()}
    )
    assert result.identities == {"p1": Identity("Admiral", _surname("p1", SEED))}
    assert result.meta == {}


def test_resolve_meta_is_none_without_meta_hook():
    result = resolve_identities(SPECS3, SEED, controllers={"p2": FakeLLM(("A", "B"), meta=False)})
    assert result.meta["p2"] is None


def test_resolve_humans_without_ask_get_commander_and_are_deduped():
    result = resolve_identities({"p1": "human", "p2": "human"}, SEED)
    assert result.identities == {"p1": Identity("Commander", ""), "p2": Identity("Commander", "II")}


def test_resolve_dedupes_across_humans_and_llms():
    result = resolve_identities(
        {"p1": "human", "p2": "claude:v1"},
        SEED,
        controllers={"p2": FakeLLM(("Emperor", "Vale"))},
        ask_human=lambda seat: ("Emperor", "Vale"),
    )
    assert result.identities["p2"] == Identity("Emperor", "Vale II")


def test_resolve_does_not_swallow_keyboard_interrupt():
    with pytest.raises(KeyboardInterrupt):
        resolve_identities(SPECS3, SEED, controllers={"p2": FakeLLM(error=KeyboardInterrupt())})
    with pytest.raises(KeyboardInterrupt):
        resolve_identities(
            SPECS3, SEED, ask_human=lambda seat: (_ for _ in ()).throw(KeyboardInterrupt())
        )


def test_identity_records_shape():
    result = NamingResult(
        identities={"p1": Identity("Fleet Commander", "Rex"), "p2": Identity("Emperor", "Vale")},
        meta={"p2": {"calls": 1}},
    )
    specs = {"p1": "human", "p2": "claude:v1", "p3": "bot:greedy"}
    records = identity_records(specs, SEED, result)
    assert records == {
        "p1": {"title": "Fleet Commander", "name": "Rex", "label": "Fleet Commander Rex (P1)"},
        "p2": {
            "title": "Emperor",
            "name": "Vale",
            "label": "Emperor Vale [Sonnet] (P2)",
            "meta": {"calls": 1},
        },
    }
    json.dumps(records)


# --- storage (AC7, AC10) -----------------------------------------------------------------


def test_game_identities_default_empty_and_not_compared():
    assert Game(seed=1, turn=0).identities == {}
    field = next(f for f in dataclasses.fields(Game) if f.name == "identities")
    assert field.compare is False


def test_identities_survive_save_and_load(tmp_path):
    game = generate_map(SEED, num_players=3)
    game.identities = {"p1": Identity("Fleet Commander", "Rex"), "p2": Identity("", "Vale")}
    path = tmp_path / "save.json"
    save_game(game, str(path))
    data = json.loads(path.read_text())
    assert data["identities"] == {
        "p1": {"title": "Fleet Commander", "name": "Rex"},
        "p2": {"title": "", "name": "Vale"},
    }
    loaded = load_game(str(path))
    assert loaded.identities == game.identities


def test_old_save_without_identities_loads_with_todays_names(tmp_path):
    game = generate_map(SEED, num_players=3)
    path = tmp_path / "old.json"
    save_game(game, str(path))
    data = json.loads(path.read_text())
    data.pop("identities", None)
    path.write_text(json.dumps(data))
    loaded = load_game(str(path))
    assert loaded.identities == {}
    loaded.controller_specs = dict(SPECS3)
    assert DisplayManager().seat_names(loaded) == player_display_names(SPECS3, SEED)


# --- read side: GameEnv, observation, display (AC1) -------------------------------------


IDS3 = {
    "p1": Identity("Fleet Commander", "Rex"),
    "p2": Identity("Emperor", "Vale"),
    "p3": Identity("Warlord", "Kade"),
}
LABELS3 = {
    "p1": "Fleet Commander Rex (P1)",
    "p2": "Emperor Vale [Sonnet] (P2)",
    "p3": "Warlord Kade [Hydrogen] (P3)",
}


def test_game_env_copies_identities_onto_each_reset():
    env = GameEnv(num_players=3, controller_specs=dict(SPECS3), identities=dict(IDS3))
    obs, _ = env.reset(seed=SEED)
    assert env.game.identities == IDS3
    assert obs["p2"].display_names == LABELS3
    env.reset(seed=SEED + 1)
    assert env.game.identities == IDS3


def test_game_env_without_identities_keeps_todays_names():
    env = GameEnv(num_players=3, controller_specs=dict(SPECS3))
    obs, _ = env.reset(seed=SEED)
    assert env.game.identities == {}
    assert obs["p1"].display_names == player_display_names(SPECS3, SEED)


def test_observation_and_prompt_identity_line_use_labels():
    game = generate_map(SEED, num_players=3)
    game.controller_specs = dict(SPECS3)
    game.identities = dict(IDS3)
    obs = build_observation(game, "p2")
    assert obs.display_names == LABELS3
    line = identity_line(obs)
    assert "You are Emperor Vale [Sonnet] (P2)." in line
    assert "Fleet Commander Rex (P1)" in line and "Warlord Kade [Hydrogen] (P3)" in line


def test_display_manager_uses_identities():
    game = generate_map(SEED, num_players=3)
    game.controller_specs = dict(SPECS3)
    game.identities = dict(IDS3)
    display = DisplayManager()
    assert display.seat_names(game) == LABELS3
    assert display._get_display_name("p2", game) == "Emperor Vale [Sonnet] (P2)"
    assert display.format_matchup(game) == " vs ".join(LABELS3.values())
