"""Multi-duel combat messages name the right winner and announce control only at the end.

Interface assumed by these tests (no new names; behaviour of existing ones):
- Records come from the real engine: ``process_combat(game)`` returns
  ``(game, events)``, one CombatEvent per duel, in duel order.
- Messages come from ``DisplayManager()._format_combat_narrative(event, observer, game)``
  (the function the TUI and the turn summary both call), one per record, in order.
  The tests call it for every record, whether or not the fog-of-war filter would show it.
- Seat labels come from ``DisplayManager().seat_names(game)`` (e.g. "Commander (P3)").
- A duel the observer did not fight in reads exactly:
  "At <star name>, <winner label> (<n> ships) defeated <loser label> (<m> ships); <winner seat> lost <k>."
  where the winner seat is "P3" style, ship counts are the ships entering the duel,
  and k is the winner's losses. (Spec example: "At Wezen, Admiral Hydrogen Thalion (P3)
  (5 ships) defeated Admiral Sonnet Korvan (P2) (3 ships); P3 lost 2.")
  Only duels between two seats are checked this way; a duel against the NPC that the
  observer did not fight in is only checked for control claims.
- Only the last message of a star's battle may say who controls the star, and it must
  match the star's owner after combat. Earlier messages never contain "now controls".
- 2-seat text is unchanged.
"""

import re

import pytest

from src.engine.combat import process_combat
from src.interface.display import DisplayManager
from src.models.game import Game
from src.models.star import Star

SEATS = ("p1", "p2", "p3")


def _battle(npc, ships, *, owner=None, players=3):
    game = Game(seed=1876330053, turn=11, num_players=players)
    star = Star(
        id="W",
        name="Wezen",
        x=5,
        y=5,
        base_ru=2,
        owner=owner,
        npc_ships=npc,
        stationed_ships=dict(ships),
    )
    game.stars = [star]
    game, events = process_combat(game)
    return game, star, events


def _messages(game, events, observer):
    display = DisplayManager()
    return [display._format_combat_narrative(e, observer, game) for e in events]


def _winner_loser(event):
    if event.winner == "attacker":
        return event.attacker, event.defender
    return event.defender, event.attacker


SCENARIOS = {
    "wezen": dict(npc=2, ships={"p1": 4, "p2": 3, "p3": 7}),
    "npc_wins": dict(npc=10, ships={"p1": 4, "p2": 3, "p3": 7}),
    "held_by_p1": dict(npc=0, owner="p1", ships={"p1": 5, "p2": 3, "p3": 7}),
    "p3_loses_to_holder": dict(npc=0, owner="p1", ships={"p1": 20, "p2": 3, "p3": 7}),
}


# --- AC1: the Wezen replay ------------------------------------------------------


def test_ac1_wezen_records_are_the_expected_three_duels():
    # Guards the fixture: p3 beats p1, p3 beats p2, p3 beats the NPC and takes W.
    game, star, events = _battle(**SCENARIOS["wezen"])
    assert [(e.attacker, e.defender) for e in events] == [
        ("p1", "p3"),
        ("p2", "p3"),
        ("p3", "npc"),
    ]
    assert [(e.attacker_ships, e.defender_ships) for e in events] == [(4, 7), (3, 5), (3, 2)]
    assert star.owner == "p3"


def test_ac1_p1_duel_2_names_p3_as_winner_over_p2_with_ship_counts():
    game, _, events = _battle(**SCENARIOS["wezen"])
    names = DisplayManager().seat_names(game)
    messages = _messages(game, events, "p1")
    expected = f"At Wezen, {names['p3']} (5 ships) defeated {names['p2']} (3 ships); P3 lost 2."
    assert expected in messages[1]


def test_ac1_p1_duel_2_does_not_name_p2_as_winner():
    game, _, events = _battle(**SCENARIOS["wezen"])
    names = DisplayManager().seat_names(game)
    assert f"{names['p2']} won" not in _messages(game, events, "p1")[1]


@pytest.mark.parametrize("observer", SEATS)
def test_ac1_no_message_before_the_final_duel_says_now_controls(observer):
    game, _, events = _battle(**SCENARIOS["wezen"])
    for message in _messages(game, events, observer)[:-1]:
        assert "now controls" not in message


def test_ac1_p1_last_message_says_p3_controls_w():
    game, star, events = _battle(**SCENARIOS["wezen"])
    names = DisplayManager().seat_names(game)
    assert star.owner == "p3"
    last = _messages(game, events, "p1")[-1]
    assert re.search(re.escape(names["p3"]) + r" (now )?controls W\b", last)


# --- AC2: the named winner is the record's winner ---------------------------------


@pytest.mark.parametrize("scenario", SCENARIOS)
@pytest.mark.parametrize("observer", SEATS)
def test_ac2_winner_named_matches_record_winner(scenario, observer):
    game, _, events = _battle(**SCENARIOS[scenario])
    names = DisplayManager().seat_names(game)
    messages = _messages(game, events, observer)
    for event, message in zip(events, messages, strict=True):
        if event.defender == "npc":
            continue
        winner, loser = _winner_loser(event)
        # Whoever the message says "won" / "emerged victorious" must be the record's winner.
        for seat, label in names.items():
            if re.search(re.escape(label) + r"(?:'s fleet)? (won|emerged victorious)", message):
                assert seat == winner, (event, message)
        if observer not in (event.attacker, event.defender):
            wins = event.attacker_losses if winner == event.attacker else event.defender_losses
            w_ships = event.attacker_ships if winner == event.attacker else event.defender_ships
            l_ships = event.defender_ships if winner == event.attacker else event.attacker_ships
            expected = (
                f"At Wezen, {names[winner]} ({w_ships} ships) defeated "
                f"{names[loser]} ({l_ships} ships); {winner.upper()} lost {wins}."
            )
            if event.winner is not None:
                assert expected in message, (event, message)


@pytest.mark.parametrize("scenario", SCENARIOS)
@pytest.mark.parametrize("observer", SEATS)
def test_ac2_observer_who_fought_sees_the_winner_named_or_implied(scenario, observer):
    game, _, events = _battle(**SCENARIOS[scenario])
    names = DisplayManager().seat_names(game)
    messages = _messages(game, events, observer)
    for event, message in zip(events, messages, strict=True):
        if event.defender == "npc" or observer not in (event.attacker, event.defender):
            continue
        winner, loser = _winner_loser(event)
        # The loser must not be the one named as having won or taken the star.
        assert f"{names[loser]} won" not in message
        assert f"{names[loser]} emerged victorious" not in message
        assert f"{names[loser]} now controls" not in message


# --- control claims match the star after combat -----------------------------------


@pytest.mark.parametrize("scenario", SCENARIOS)
@pytest.mark.parametrize("observer", SEATS)
def test_only_the_final_message_claims_control_and_it_matches_the_star(scenario, observer):
    game, star, events = _battle(**SCENARIOS[scenario])
    names = DisplayManager().seat_names(game)
    messages = _messages(game, events, observer)
    for message in messages[:-1]:
        assert "now controls" not in message
    for seat, label in names.items():
        claimed = re.search(re.escape(label) + r" (now )?controls W\b", messages[-1])
        if claimed:
            assert star.owner == seat, messages[-1]


def test_npc_wins_final_message_does_not_say_anyone_controls_w():
    game, star, events = _battle(**SCENARIOS["npc_wins"])
    assert star.owner is None
    for observer in SEATS:
        assert "controls" not in _messages(game, events, observer)[-1]
        assert "captured" not in _messages(game, events, observer)[-1]


# --- AC3: 2-seat text unchanged ----------------------------------------------------


def test_ac3_two_seat_simultaneous_text_is_unchanged():
    game, _, events = _battle(npc=0, ships={"p1": 7, "p2": 4}, players=2)
    assert _messages(game, events, "p1") == [
        "⚔️ Commander (P1)'s fleet (7 ships) clashed with Commander (P2)'s fleet (4 ships) "
        "arriving simultaneously at W (Wezen). Commander (P1) emerged victorious and now "
        "controls W! (You lost 2 ships)"
    ]
    assert _messages(game, events, "p2") == [
        "⚔️ Commander (P2)'s fleet (4 ships) clashed with Commander (P1)'s fleet (7 ships) "
        "arriving simultaneously at W (Wezen). Commander (P1) emerged victorious and now "
        "controls W! (They lost 2 ships)"
    ]


def test_ac3_two_seat_npc_conquest_text_is_unchanged():
    game, _, events = _battle(npc=2, ships={"p1": 5}, players=2)
    assert _messages(game, events, "p1") == [
        "⚔️ Commander (P1)'s fleet (5 ships) emerged from hyperspace and defeated the NPC "
        "garrison (2 ships) at W (Wezen). Commander (P1) now controls W! (You lost 1 ship)"
    ]
