"""Per-duel control_after is restored and 3-4 seat records carry last_duel (scon-ba6).

Interface for 3-4 seats (two-seat events always default to True and omit the key on disk):
- ``CombatEvent.last_duel: bool`` (default True), from ``src.engine.combat``.
- ``process_combat(game)`` gives one CombatEvent per duel, in duel order; every event has a
  real ``control_after`` (the seat holding the star once that duel is over; None when
  nobody/the NPC holds it) and ``last_duel`` False on all but the star's last event.
- ``TurnExecutor().execute_phase_combat(game)`` stores ``last_duel`` in each dict of
  ``game.combats_last_turn`` next to ``control_after``.
- ``HumanPlayer("p1")._dict_to_combat_event(d)`` reads ``d["last_duel"]``; a missing key means True.
- ``DisplayManager()._format_combat_narrative(event, observer, game)`` says "now controls"
  only for events with last_duel True.
- ``src.players.llm_v1_common._turn_entry(obs, orders)`` says "control unchanged" for a
  non-final duel the holder won (3 seats), "control changed" when control_before != control_after.
"""

import dataclasses

import pytest

from src.engine.combat import CombatEvent, process_combat
from src.engine.turn_executor import TurnExecutor
from src.env.observation import PlayerObservation
from src.interface.display import DisplayManager
from src.interface.human_player import HumanPlayer
from src.models.game import Game
from src.models.star import Star
from src.players.llm_v1_common import _turn_entry


def _star(sid, owner, npc, ships):
    return Star(
        id=sid,
        name=f"Star{sid}",
        x=5,
        y=5,
        base_ru=2,
        owner=owner,
        npc_ships=npc,
        stationed_ships=dict(ships),
    )


def _game(stars, players=3):
    game = Game(seed=1876330053, turn=11, num_players=players)
    game.stars = stars
    return game


def _held_game():
    # p1 holds W with 20 ships; p3 (7) and p2 (3) attack and both lose.
    return _game([_star("W", "p1", 0, {"p1": 20, "p2": 3, "p3": 7})])


# --- AC1 ------------------------------------------------------------------------


def test_ac1_non_final_duel_control_after_is_the_holder():
    _, events = process_combat(_held_game())
    assert len(events) == 2
    assert [e.control_after for e in events] == ["p1", "p1"]
    assert [e.control_before for e in events] == ["p1", "p1"]


def test_ac1_four_duels_at_a_held_star_all_keep_the_holder():
    game = _game([_star("W", "p1", 0, {"p1": 40, "p2": 3, "p3": 4, "p4": 5})], players=4)
    _, events = process_combat(game)
    assert len(events) == 3
    assert [e.control_after for e in events] == ["p1"] * 3


def test_ac1_non_final_duel_is_not_a_none_after_the_loop_removal():
    _, events = process_combat(_held_game())
    assert events[0].control_after is not None


def test_ac1_v1_report_says_unchanged_for_the_non_final_duel():
    _, events = process_combat(_held_game())
    first = dict(events[0].__dict__)
    obs = PlayerObservation(
        player_id="p1",
        home_star="A",
        winner=None,
        num_players=3,
        seats=("p1", "p2", "p3"),
        fleets=(),
        combats_last_turn=[first],
        stars=(),
        hyperspace_losses_last_turn=[],
        rebellions_last_turn=[],
        order_errors=[],
        turn=11,
    )
    text = _turn_entry(obs, [])
    assert "control unchanged" in text
    assert "control changed" not in text


def test_ac1_v1_report_still_says_changed_when_control_changes():
    # p3 (9) takes W from p1 (2): control changes in the single duel.
    game = _game([_star("W", "p1", 0, {"p1": 2, "p3": 9})])
    _, (event,) = process_combat(game)
    assert event.control_before == "p1" and event.control_after == "p3"
    obs = PlayerObservation(
        player_id="p1",
        home_star="A",
        winner=None,
        num_players=3,
        seats=("p1", "p2", "p3"),
        fleets=(),
        combats_last_turn=[dict(event.__dict__)],
        stars=(),
        hyperspace_losses_last_turn=[],
        rebellions_last_turn=[],
        order_errors=[],
        turn=11,
    )
    assert "control changed" in _turn_entry(obs, [])


def test_ac1_final_control_after_equals_star_owner_after_combat():
    game, events = process_combat(_game([_star("W", None, 2, {"p1": 4, "p2": 3, "p3": 7})]))
    assert events[-1].control_after == game.stars[0].owner == "p3"
    # Star is still the NPC's until its garrison falls.
    assert [e.control_after for e in events[:-1]] == [None, None]


# --- AC2 ------------------------------------------------------------------------


def test_ac2_default_is_true():
    fields = {f.name: f for f in dataclasses.fields(CombatEvent)}
    assert "last_duel" in fields
    assert fields["last_duel"].default is True


def test_ac2_flags_are_false_except_the_last_at_each_star():
    stars = [
        _star("W", "p1", 0, {"p1": 20, "p2": 3, "p3": 7}),
        _star("X", None, 2, {"p1": 4, "p2": 3, "p3": 7}),
        _star("Y", None, 0, {"p1": 4, "p2": 4}),
        _star("Z", "p2", 0, {"p2": 5}),  # no battle
    ]
    _, events = process_combat(_game(stars))
    by_star: dict[str, list[CombatEvent]] = {}
    for e in events:
        by_star.setdefault(e.star_id, []).append(e)
    assert set(by_star) == {"W", "X", "Y"}
    assert [e.last_duel for e in by_star["W"]] == [False, True]
    assert [e.last_duel for e in by_star["X"]] == [False, False, True]
    assert [e.last_duel for e in by_star["Y"]] == [True]
    for evs in by_star.values():
        assert sum(e.last_duel for e in evs) == 1
        assert evs[-1].last_duel is True


def test_ac2_two_seat_events_are_always_last_duel():
    game = _game([_star("W", "p1", 0, {"p1": 5, "p2": 8})], players=2)
    _, events = process_combat(game)
    assert len(events) == 1 and events[0].last_duel is True
    game = _game([_star("W", None, 3, {"p1": 5})], players=2)
    _, events = process_combat(game)
    assert events and all(e.last_duel for e in events)


# --- AC3 ------------------------------------------------------------------------


def test_ac3_non_final_messages_never_say_now_controls_final_does():
    game, events = process_combat(_held_game())
    display = DisplayManager()
    msgs = [display._format_combat_narrative(e, "p2", game) for e in events]
    assert "now controls" not in msgs[0]
    assert f"{display.seat_names(game)['p1']} now controls W" in msgs[1]


def test_ac3_non_final_message_ignores_a_real_control_after():
    game, events = process_combat(_held_game())
    assert events[0].control_after == "p1" and events[0].last_duel is False
    msg = DisplayManager()._format_combat_narrative(events[0], "p1", game)
    assert "now controls" not in msg


def test_ac3_wezen_text_unchanged():
    game, events = process_combat(_game([_star("W", None, 2, {"p1": 4, "p2": 3, "p3": 7})]))
    display = DisplayManager()
    msgs = [display._format_combat_narrative(e, "p1", game) for e in events]
    assert all("now controls" not in m for m in msgs[:-1])
    assert f"{display.seat_names(game)['p3']} now controls W" in msgs[-1]


# --- AC4 ------------------------------------------------------------------------


def test_ac4_combat_dicts_include_last_duel():
    game = _held_game()
    game, events = TurnExecutor().execute_phase_combat(game)
    dicts = game.combats_last_turn
    assert [d["last_duel"] for d in dicts] == [False, True]
    assert [d["control_after"] for d in dicts] == ["p1", "p1"]
    assert [d["last_duel"] for d in dicts] == [e.last_duel for e in events]


def _base_dict(**extra):
    d = {
        "star_id": "W",
        "star_name": "Wezen",
        "combat_type": "pvp",
        "attacker": "p2",
        "defender": "p1",
        "attacker_ships": 3,
        "defender_ships": 20,
        "winner": "defender",
        "attacker_survivors": 0,
        "defender_survivors": 18,
        "attacker_losses": 3,
        "defender_losses": 2,
        "control_before": "p1",
        "control_after": "p1",
    }
    d.update(extra)
    return d


def test_ac4_loading_reads_last_duel():
    event = HumanPlayer("p1")._dict_to_combat_event(_base_dict(last_duel=False))
    assert event.last_duel is False
    event = HumanPlayer("p1")._dict_to_combat_event(_base_dict(last_duel=True))
    assert event.last_duel is True


def test_ac4_loading_without_last_duel_defaults_to_true():
    event = HumanPlayer("p1")._dict_to_combat_event(_base_dict())
    assert event.last_duel is True


# --- AC5 ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "owner,npc,ships",
    [("p1", 0, {"p1": 5, "p2": 8}), (None, 3, {"p1": 5}), (None, 0, {"p1": 4, "p2": 4})],
)
def test_ac5_two_seat_events_keep_their_control_values(owner, npc, ships):
    game = _game([_star("W", owner, npc, ships)], players=2)
    after, events = process_combat(game)
    assert events[-1].control_after == after.stars[0].owner
    assert all(e.last_duel for e in events)


def test_ac5_two_seat_npc_battle_preserves_both_duels_and_reports():
    game = _game([_star("J", None, 2, {"p1": 3, "p2": 4})], players=2)
    game, events = TurnExecutor().execute_phase_combat(game)
    assert [e.last_duel for e in events] == [True, True]
    assert all("last_duel" not in d for d in game.combats_last_turn)
    assert [(e.control_before, e.control_after) for e in events] == [(None, "p2"), ("p2", None)]

    display = DisplayManager()
    assert [display._format_combat_narrative(e, "p1", game) for e in events] == [
        "⚔️ Commander (P1)'s fleet (3 ships) clashed with Commander (P2)'s fleet (4 ships) "
        "arriving simultaneously at J (StarJ). Commander (P2) emerged victorious and now "
        "controls J! (They lost 2 ships)",
        "⚔️ Battle at J (StarJ) resulted in mutual destruction (2 vs 2 ships). "
        "The star is now uncontrolled. (Both fleets destroyed)",
    ]
    obs = PlayerObservation(
        turn=game.turn,
        player_id="p1",
        home_star="A",
        winner=None,
        stars=(),
        fleets=(),
        combats_last_turn=game.combats_last_turn,
        hyperspace_losses_last_turn=[],
        rebellions_last_turn=[],
        order_errors=[],
    )
    assert _turn_entry(obs, []) == (
        "Turn 11: combat J p1 3->0 vs p2 4->2 winner defender control changed; "
        "combat J p2 2->0 vs npc 2->0 winner None control changed; orders none"
    )


# --- scon-47r: "holds" vs "now controls" -----------------------------------------


def _texts(game):
    _, events = process_combat(game)
    game.combats_last_turn = [dataclasses.asdict(e) for e in events]
    return [DisplayManager()._format_combat_narrative(e, "p1", game) for e in events]


def test_47r_holder_keeps_star_says_holds():
    texts = _texts(_held_game())
    assert texts[-1].endswith("holds W.")
    assert "now controls" not in texts[-1]


def test_47r_earlier_duels_say_nothing_about_control():
    texts = _texts(_held_game())
    assert "controls" not in texts[0] and "holds" not in texts[0]


def test_47r_attacker_taking_held_star_now_controls():
    game = _game([_star("W", "p1", 0, {"p1": 3, "p2": 20})])
    assert _texts(game)[-1].endswith("now controls W!")


def test_47r_attacker_taking_empty_star_now_controls():
    game = _game([_star("W", None, 0, {"p2": 20})])
    game.stars[0].stationed_ships["p3"] = 2
    assert _texts(game)[-1].endswith("now controls W!")
