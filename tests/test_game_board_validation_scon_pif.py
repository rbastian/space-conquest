"""Game validates star coordinates and owners against its own board and seats (scon-pif)."""

import pytest

from src.engine.map_generator import generate_map
from src.models.game import Game
from src.models.star import Star


def star(x=0, y=0, owner=None, stationed=None, sid="A"):
    return Star(
        id=sid,
        name="S",
        x=x,
        y=y,
        base_ru=2,
        owner=owner,
        npc_ships=0,
        stationed_ships=stationed or {},
    )


def game(n, s):
    return Game(seed=1, turn=0, stars=[s], num_players=n)


@pytest.mark.parametrize("x,y", [(12, 0), (0, 10)])
def test_out_of_board_rejected_for_2p_accepted_for_3_4(x, y):
    with pytest.raises(ValueError, match=r"A.*0-11|A.*0-9"):
        game(2, star(x, y))
    for n in (3, 4):
        game(n, star(x, y))


@pytest.mark.parametrize("owner", ["p3", "p4"])
def test_foreign_owner_rejected_in_2p(owner):
    with pytest.raises(ValueError, match="A.*p1.*p2"):
        game(2, star(owner=owner))
    with pytest.raises(ValueError, match="A.*p1.*p2"):
        game(2, star(stationed={owner: 3}))


def test_three_player_seats():
    game(3, star(owner="p3", stationed={"p3": 1}))
    with pytest.raises(ValueError, match="A"):
        game(3, star(owner="p4"))
    with pytest.raises(ValueError, match="A"):
        game(3, star(stationed={"p4": 1}))


def test_generated_maps_build_valid_games():
    for n in (2, 3, 4):
        for seed in range(201):
            g = generate_map(seed, num_players=n)
            Game(seed=g.seed, turn=0, stars=g.stars, num_players=n)
