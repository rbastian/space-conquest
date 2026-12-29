"""scon-jsn.1: the canonical fog-of-war PlayerObservation (criteria 2, 3, 4, 6).

Interface assumed by these tests
--------------------------------
Module `src/env/observation.py` (importable as `src.env.observation`):

- `build_observation(game: Game, player_id: str) -> PlayerObservation`
- `observation_to_dict(obs: PlayerObservation) -> dict`
- `ObservedStar`, `ObservedFleet`, `PlayerObservation`: frozen dataclasses.

`PlayerObservation` fields:

- `turn`, `player_id`, `home_star`, `winner`
- `stars`: every star of the game (unvisited ones included), as `ObservedStar`
  (`id`, `name`, `x`, `y`, `visited`, `owner`, `base_ru`, `ships`, `is_home`)
- `fleets`: the player's own fleets, as `ObservedFleet`
  (`id`, `ships`, `origin`, `dest`, `dist_remaining`, `eta`)
- `combats_last_turn`, `rebellions_last_turn`, `hyperspace_losses_last_turn`:
  dicts with the same keys and values as the matching entries on `Game`
- `order_errors`: list of strings

The order of `stars` and `fleets` is not assumed, and the sequences may be lists
or tuples. `observation_to_dict` returns a JSON-serialisable dict keyed by the
field names above, with stars and fleets as dicts keyed by their field names.

A rebellion "affects" a player when its `owner` field (the player the star
rebelled against, as written by `turn_executor.py`) is that player.
"""

import dataclasses
import json

import pytest

from src.engine.map_generator import generate_map
from src.engine.turn_executor import TurnExecutor
from src.env.observation import (
    ObservedFleet,
    ObservedStar,
    PlayerObservation,
    build_observation,
    observation_to_dict,
)
from src.models.fleet import Fleet
from src.models.game import Game
from src.models.order import Order
from src.models.player import Player
from src.models.star import Star

SEATS = ("p1", "p2")


def make_star(star_id, owner=None, ru=2, npc=0, ships=None, x=0):
    return Star(
        id=star_id,
        name=f"Star {star_id}",
        x=x,
        y=1,
        base_ru=ru,
        owner=owner,
        npc_ships=npc,
        stationed_ships=ships or {},
    )


def combat(star_id, attacker, defender, combat_type="pvp"):
    return {
        "star_id": star_id,
        "star_name": f"Star {star_id}",
        "combat_type": combat_type,
        "attacker": attacker,
        "defender": defender,
        "attacker_ships": 5,
        "defender_ships": 3,
        "winner": "attacker",
        "attacker_survivors": 3,
        "defender_survivors": 0,
        "attacker_losses": 2,
        "defender_losses": 3,
        "control_before": None,
        "control_after": None,
        "simultaneous": False,
        "arriving_fleets": [("p1", "A", 2)],
    }


def rebellion(star_id, owner):
    return {
        "star": star_id,
        "star_name": f"Star {star_id}",
        "owner": owner,
        "ru": 2,
        "garrison_before": 1,
        "rebel_ships": 2,
        "outcome": "lost",
        "garrison_after": 0,
        "rebel_survivors": 1,
    }


def loss(fleet_id, owner):
    return {"fleet_id": fleet_id, "owner": owner, "ships": 2, "origin": "A", "dest": "B"}


def make_game() -> Game:
    """A = p1 home, B = p2 home, C/D/E visited by p1, F unvisited by p1."""
    stars = [
        make_star("A", "p1", ru=4, ships={"p1": 7}, x=0),
        make_star("B", "p2", ru=4, ships={"p2": 9}, x=1),
        make_star("C", None, ru=3, npc=3, x=2),
        make_star("D", None, ru=1, npc=0, x=3),
        make_star("E", "p2", ru=2, ships={"p2": 6}, x=4),
        make_star("F", "p2", ru=3, ships={"p2": 8}, x=5),
    ]
    players = {
        "p1": Player(id="p1", home_star="A", visited_stars={"A", "B", "C", "D", "E"}),
        "p2": Player(id="p2", home_star="B", visited_stars={"B", "E", "F"}),
    }
    fleets = [
        Fleet("p1-000", "p1", 4, "A", "C", 2, None),
        Fleet("p2-000", "p2", 5, "B", "A", 1, None),
    ]
    return Game(seed=1, turn=5, stars=stars, players=players, fleets=fleets)


def stars_by_id(obs):
    assert len(obs.stars) == len({s.id for s in obs.stars})
    return {s.id: s for s in obs.stars}


def seen(star):
    return (star.visited, star.owner, star.base_ru, star.ships, star.is_home)


# --- Criterion 2: what each star shows ---


def test_criterion_2_observation_header():
    game = make_game()
    obs = build_observation(game, "p1")

    assert isinstance(obs, PlayerObservation)
    assert (obs.turn, obs.player_id, obs.home_star, obs.winner) == (5, "p1", "A", None)
    game.winner = "p2"
    assert build_observation(game, "p1").winner == "p2"


def test_criterion_2_every_star_is_listed_with_its_position():
    game = make_game()
    observed = stars_by_id(build_observation(game, "p1"))

    assert set(observed) == {s.id for s in game.stars}
    for star in game.stars:
        view = observed[star.id]
        assert isinstance(view, ObservedStar)
        assert (view.name, view.x, view.y) == (star.name, star.x, star.y)


@pytest.mark.parametrize(
    ("star_id", "expected"),
    [
        # visited, owner, base_ru, ships, is_home
        ("A", (True, "me", 4, 7, True)),  # controlled home
        ("B", (True, "opponent", 4, None, True)),  # visited enemy home
        ("C", (True, "npc", 3, None, False)),  # visited NPC with defenders
        ("D", (True, None, 1, None, False)),  # visited, empty and unowned
        ("E", (True, "opponent", 2, None, False)),  # visited enemy star
        ("F", (False, None, None, None, False)),  # unvisited
    ],
)
def test_criterion_2_star_view_for_p1(star_id, expected):
    assert seen(stars_by_id(build_observation(make_game(), "p1"))[star_id]) == expected


@pytest.mark.parametrize(
    ("star_id", "expected"),
    [
        ("A", (False, None, None, None, False)),  # unvisited enemy home stays hidden
        ("B", (True, "me", 4, 9, True)),
        ("E", (True, "me", 2, 6, False)),
        ("F", (True, "me", 3, 8, False)),
    ],
)
def test_criterion_2_star_view_for_p2(star_id, expected):
    assert seen(stars_by_id(build_observation(make_game(), "p2"))[star_id]) == expected


def test_criterion_2_controlled_star_counts_as_visited_without_a_visit_record():
    game = make_game()
    game.players["p1"].visited_stars.discard("A")
    assert seen(stars_by_id(build_observation(game, "p1"))["A"]) == (True, "me", 4, 7, True)


def test_criterion_2_controlled_star_with_no_ships_entry_has_zero_ships():
    game = make_game()
    game.stars[0].stationed_ships = {}
    assert stars_by_id(build_observation(game, "p1"))["A"].ships == 0


def test_criterion_2_captured_enemy_home_is_not_my_home():
    game = make_game()
    game.stars[1] = make_star("B", "p1", ru=4, ships={"p1": 2}, x=1)
    assert seen(stars_by_id(build_observation(game, "p1"))["B"]) == (True, "me", 4, 2, False)


def test_criterion_2_owner_of_a_visited_star_is_live():
    game = make_game()
    assert stars_by_id(build_observation(game, "p1"))["C"].owner == "npc"
    game.stars[2].owner = "p2"
    game.stars[2].npc_ships = 0
    assert stars_by_id(build_observation(game, "p1"))["C"].owner == "opponent"


@pytest.mark.parametrize("cls", [ObservedStar, ObservedFleet, PlayerObservation])
def test_criterion_2_observation_classes_are_frozen_dataclasses(cls):
    obs = build_observation(make_game(), "p1")
    instance = {
        ObservedStar: obs.stars[0],
        ObservedFleet: obs.fleets[0],
        PlayerObservation: obs,
    }[cls]
    assert dataclasses.is_dataclass(instance)
    for field in dataclasses.fields(instance):
        with pytest.raises(dataclasses.FrozenInstanceError):
            setattr(instance, field.name, None)


def test_criterion_2_observation_to_dict():
    obs = build_observation(make_game(), "p1")
    data = observation_to_dict(obs)

    json.dumps(data)
    # scon-dfw: the seat/diplomacy fields are written only for 3-4 seats, so
    # 2-player dicts (LLM prompts, trajectories) stay byte-identical.
    seat_fields = {
        "num_players",
        "seats",
        "eliminated",
        "eliminations_last_turn",
        "messages_received",
        "messages_sent",
    }
    assert set(data) == {f.name for f in dataclasses.fields(obs)} - seat_fields
    assert (data["turn"], data["player_id"], data["home_star"], data["winner"]) == (
        5,
        "p1",
        "A",
        None,
    )
    stars = {s["id"]: s for s in data["stars"]}
    assert stars["E"] == {
        "id": "E",
        "name": "Star E",
        "x": 4,
        "y": 1,
        "visited": True,
        "owner": "opponent",
        "base_ru": 2,
        "ships": None,
        "is_home": False,
    }
    assert list(data["fleets"]) == [
        {"id": "p1-000", "ships": 4, "origin": "A", "dest": "C", "dist_remaining": 2, "eta": 7}
    ]


# --- Criterion 3: fleets and events ---


def test_criterion_3_only_own_fleets_with_eta():
    game = make_game()
    for seat, expected in (
        ("p1", ("p1-000", 4, "A", "C", 2, 7)),
        ("p2", ("p2-000", 5, "B", "A", 1, 6)),
    ):
        fleets = build_observation(game, seat).fleets
        assert [(f.id, f.ships, f.origin, f.dest, f.dist_remaining, f.eta) for f in fleets] == [
            expected
        ]


@pytest.mark.parametrize(
    ("seat", "expected"),
    [("p1", ["A", "B", "C", "E"]), ("p2", ["A", "B", "C", "D"])],
)
def test_criterion_3_combats_are_filtered_by_participation(seat, expected):
    game = make_game()
    game.combats_last_turn = [
        combat("A", "p2", "p1"),
        combat("B", "p1", "p2"),
        combat("C", "combined", "npc", "npc"),
        # D is visited by p1 but p1 took no part; F is not.
        combat("D", "p2", "npc", "npc"),
        combat("E", "p1", "npc", "npc"),
    ]
    obs = build_observation(game, seat)
    assert [c["star_id"] for c in obs.combats_last_turn] == expected
    assert list(obs.combats_last_turn) == [
        c for c in game.combats_last_turn if c["star_id"] in expected
    ]


@pytest.mark.parametrize(("seat", "expected"), [("p1", ["D"]), ("p2", ["E"])])
def test_criterion_3_rebellions_are_filtered_to_the_player(seat, expected):
    game = make_game()
    # Both players have visited E; only its owner hears of the rebellion there.
    game.rebellions_last_turn = [rebellion("D", "p1"), rebellion("E", "p2")]
    obs = build_observation(game, seat)
    assert [r["star"] for r in obs.rebellions_last_turn] == expected


@pytest.mark.parametrize("seat", SEATS)
def test_criterion_3_hyperspace_losses_are_filtered_to_the_player(seat):
    game = make_game()
    game.hyperspace_losses_last_turn = [loss("p1-001", "p1"), loss("p2-001", "p2")]
    obs = build_observation(game, seat)
    assert list(obs.hyperspace_losses_last_turn) == [loss(f"{seat}-001", seat)]


def test_criterion_3_order_errors_are_the_players_own():
    game = make_game()
    game.order_errors = {"p1": ["bad p1 order"]}
    assert list(build_observation(game, "p1").order_errors) == ["bad p1 order"]
    assert list(build_observation(game, "p2").order_errors) == []


# --- Criterion 4: the observation is a copy ---


def containers(value):
    """Every list and dict reachable from `value`."""
    if dataclasses.is_dataclass(value):
        for field in dataclasses.fields(value):
            yield from containers(getattr(value, field.name))
    elif isinstance(value, dict):
        yield value
        for child in value.values():
            yield from containers(child)
    elif isinstance(value, (list, tuple, set)):
        if not isinstance(value, tuple):
            yield value
        for child in value:
            yield from containers(child)


def snapshot(game):
    data = dataclasses.asdict(game)
    data.pop("rng")
    data["seat_rng"] = {seat: rng.get_state() for seat, rng in data.get("seat_rng", {}).items()}
    return data


def busy_game():
    game = make_game()
    game.combats_last_turn = [combat("A", "p2", "p1")]
    game.rebellions_last_turn = [rebellion("D", "p1")]
    game.hyperspace_losses_last_turn = [loss("p1-001", "p1")]
    game.order_errors = {"p1": ["bad p1 order"]}
    return game


@pytest.mark.parametrize("convert", [False, True], ids=["observation", "as-dict"])
def test_criterion_4_mutating_the_observation_leaves_the_game_alone(convert):
    game = busy_game()
    before = snapshot(game)
    obs = build_observation(game, "p1")
    assert obs.combats_last_turn and obs.rebellions_last_turn
    assert obs.hyperspace_losses_last_turn and obs.order_errors

    target = observation_to_dict(obs) if convert else obs
    for container in list(containers(target)):
        container.clear()

    assert snapshot(game) == before


@pytest.mark.parametrize("seat", SEATS)
def test_criterion_4_building_an_observation_does_not_change_the_game(seat):
    game = busy_game()
    before = snapshot(game)
    observation_to_dict(build_observation(game, seat))
    assert snapshot(game) == before


# --- Criterion 6: generated two-player games ---


def check_against(game, seat):
    other = "p2" if seat == "p1" else "p1"
    player = game.players[seat]
    homes = {p.home_star for p in game.players.values()}
    obs = build_observation(game, seat)
    observed = stars_by_id(obs)

    assert set(observed) == {s.id for s in game.stars}
    for star in game.stars:
        if star.owner == seat:
            expected = (
                True,
                "me",
                star.base_ru,
                star.stationed_ships.get(seat, 0),
                star.id == player.home_star,
            )
        elif star.id in player.visited_stars:
            if star.owner == other:
                owner = "opponent"
            else:
                owner = "npc" if star.npc_ships > 0 else None
            expected = (True, owner, star.base_ru, None, star.id in homes)
        else:
            expected = (False, None, None, None, False)
        assert seen(observed[star.id]) == expected, star.id

    assert sorted(f.id for f in obs.fleets) == sorted(f.id for f in game.fleets if f.owner == seat)


@pytest.mark.parametrize("seed", [1, 42])
def test_criterion_6_generated_game_played_for_several_turns(seed):
    executor = TurnExecutor()
    game, *_ = executor.execute_pre_turn_logic(generate_map(seed))

    for _ in range(12):
        for seat in SEATS:
            check_against(game, seat)
        if game.winner:
            break
        orders = {}
        for seat in SEATS:
            home = next(s for s in game.stars if s.id == game.players[seat].home_star)
            ships = home.stationed_ships.get(seat, 0)
            targets = sorted(
                (s for s in game.stars if s.owner != seat),
                key=lambda s: max(abs(s.x - home.x), abs(s.y - home.y)),
            )
            if home.owner == seat and ships >= 4:
                orders[seat] = [Order(from_star=home.id, to_star=targets[0].id, ships=ships)]
        game = executor.execute_phase_orders(game, orders)
        game, *_ = executor.execute_pre_turn_logic(game)
        game = executor.execute_phase_production(game)


# --- scon-1ce: obs.stars order must not leak home-star identity ---


def test_obs_stars_sorted_by_id_regardless_of_game_order():
    game = make_game()
    game.stars = [game.stars[i] for i in (3, 5, 0, 2, 4, 1)]
    original = [s.id for s in game.stars]

    obs = build_observation(game, "p1")

    assert [s.id for s in obs.stars] == sorted(original)
    assert [s["id"] for s in observation_to_dict(obs)["stars"]] == sorted(original)
    assert [s.id for s in game.stars] == original


def test_obs_stars_identical_for_different_unvisited_opponent_home():
    def game_with_p2_home(home_id):
        stars = [make_star(i, x=n) for n, i in enumerate("ABCDEF")]
        stars[0].owner = "p1"
        players = {
            "p1": Player(id="p1", home_star="A", visited_stars={"A"}),
            "p2": Player(id="p2", home_star=home_id, visited_stars={home_id}),
        }
        # opponent home placed first in list for one game, last for the other
        if home_id == "B":
            stars = [stars[1], stars[0], *stars[2:]]
        else:
            stars = [stars[5], stars[0], *stars[1:5]]
        return Game(seed=1, turn=1, stars=stars, players=players, fleets=[])

    a = build_observation(game_with_p2_home("B"), "p1")
    b = build_observation(game_with_p2_home("F"), "p1")
    assert a.stars == b.stars
