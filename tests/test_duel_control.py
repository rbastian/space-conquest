"""Control follows the whole battle, even if the last duel ends in a tie."""

from src.engine.combat import process_combat
from src.interface.display import DisplayManager
from src.models.game import Game
from src.models.star import Star


def test_npc_battle_defers_control_until_the_garrison_falls():
    game = Game(seed=1876330053, turn=11, num_players=3)
    game.stars = [
        Star(
            id="W",
            name="Wezen",
            x=5,
            y=5,
            base_ru=2,
            owner=None,
            npc_ships=2,
            stationed_ships={"p1": 4, "p2": 3, "p3": 7},
        )
    ]
    _, events = process_combat(game)
    assert [event.control_after for event in events] == [None, None, "p3"]
    assert events[-1].control_before is None


def test_tied_duel_leaves_the_remaining_seat_in_control():
    game = Game(seed=1, turn=11, num_players=3)
    game.stars = [
        Star(
            id="W",
            name="Wezen",
            x=5,
            y=5,
            base_ru=2,
            owner=None,
            npc_ships=0,
            stationed_ships={"p1": 4, "p2": 4, "p3": 1},
        )
    ]
    _, (event,) = process_combat(game)
    assert event.winner is None
    assert event.control_after == game.stars[0].owner == "p3"
    display = DisplayManager()
    message = display._format_combat_narrative(event, "p3", game)
    names = display.seat_names(game)
    assert names["p1"] in message and names["p2"] in message
    assert f"{names['p3']} now controls W" in message
