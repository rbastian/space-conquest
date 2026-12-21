"""Acceptance tests for scon-ar5: separate dice per seat.

Interface assumed by these tests
--------------------------------
* ``Game.seat_rng`` is a ``dict[str, GameRNG]`` with the keys ``"p1"`` and
  ``"p2"``. It is there on every ``Game``, both from ``generate_map`` and from
  ``Game(...)`` built directly, and is seeded from (game seed, seat) only. The
  derivation of the two seeds is free.
* A hyperspace roll is one call of ``game.seat_rng[fleet.owner].random()``;
  the fleet is lost if the value is below the per-turn risk.
* A rebellion roll is one call of ``game.seat_rng[star.owner].randint(1, 6)``;
  4-6 rebels.
* ``game.rng`` stays and is not drawn from after the map is built.
* ``save_game`` / ``load_game`` keep the state of both seat streams.

Criterion 7 (rerun the baseline, record it in the bead notes) has no test here.
"""

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from src.engine.map_generator import generate_map
from src.engine.movement import process_fleet_movement
from src.engine.production import process_rebellions
from src.engine.turn_executor import TurnExecutor
from src.env.game_env import GameEnv
from src.models.fleet import Fleet
from src.models.game import Game
from src.models.order import Order
from src.models.player import Player
from src.models.star import Star
from src.players.registry import create_controller
from src.utils.constants import calculate_hyperspace_per_turn_risk
from src.utils.serialization import load_game, save_game

REPO = Path(__file__).resolve().parent.parent
SEATS = ("p1", "p2")

# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------


def _star(star_id, x, y, owner=None, ru=1, ships=0):
    return Star(
        id=star_id,
        name=star_id,
        x=x,
        y=y,
        base_ru=ru,
        owner=owner,
        npc_ships=0 if owner else ru,
        stationed_ships={owner: ships} if owner else {},
    )


# p1 lives in columns 0-2 and p2 in columns 9-11: their fleets never meet the
# other side's fleets or stars.
P1_REBELS = ("R1", "R2")
P2_REBELS = ("S1", "S2", "S3", "S4")


def _scenario(seed=42):
    """A hand-built game. p2's stars come first, so p2 is processed first."""
    stars = [_star("H2", 11, 9, "p2", ru=4, ships=1000)]
    stars += [_star(s, 9, y, "p2", ru=4, ships=1) for y, s in enumerate(P2_REBELS)]
    stars += [_star("T2", 11, 0, "p2", ru=1, ships=100)]
    stars += [_star("H1", 0, 0, "p1", ru=4, ships=1000)]
    stars += [_star(s, 1, y, "p1", ru=4, ships=1) for y, s in enumerate(P1_REBELS)]
    stars += [_star("T1", 2, 9, "p1", ru=1, ships=100)]
    return Game(
        seed=seed,
        turn=1,
        stars=stars,
        players={
            "p1": Player(id="p1", home_star="H1"),
            "p2": Player(id="p2", home_star="H2"),
        },
    )


def _garrison_rebel_stars(game, p2_rebels=P2_REBELS):
    """Keep the chosen stars owned and under-garrisoned, so they roll every turn."""
    for star in game.stars:
        for seat, ids, active in (("p1", P1_REBELS, P1_REBELS), ("p2", P2_REBELS, p2_rebels)):
            if star.id in ids:
                star.owner = seat
                star.npc_ships = 0
                star.stationed_ships = {seat: 1 if star.id in active else 4}


def _record(monkeypatch, game):
    """Record every value drawn from each seat stream."""
    rolls = {seat: [] for seat in SEATS}
    for seat in SEATS:
        rng = game.seat_rng[seat]
        for name in ("random", "randint"):

            def spy(*args, _draw=getattr(rng, name), _log=rolls[seat], _name=name):
                value = _draw(*args)
                _log.append((_name, args, value))
                return value

            monkeypatch.setattr(rng, name, spy)
    return rolls


def _play(game, p2_orders, turns=8, p2_rebels=P2_REBELS):
    """Play `turns` turns with fixed p1 orders; return p1's visible outcomes."""
    executor = TurnExecutor()
    outcomes = []
    for _ in range(turns):
        _garrison_rebel_stars(game, p2_rebels)
        orders = {
            "p1": [Order("H1", "T1", 3), Order("H1", "T1", 2)],
            "p2": [Order(*o) for o in p2_orders],
        }
        game = executor.execute_phase_orders(game, orders)
        game, _, losses, rebellions = executor.execute_pre_turn_logic(game)
        outcomes.append(
            (
                [(x.origin, x.dest, x.ships) for x in losses if x.owner == "p1"],
                [(e.star, e.outcome, e.garrison_after) for e in rebellions if e.owner == "p1"],
            )
        )
        game = executor.execute_phase_production(game)
    assert game.winner is None
    assert not game.order_errors.get("p1")
    assert not game.order_errors.get("p2")
    return outcomes


def _peek(rng, count=20):
    """The next `count` floats of a stream, without advancing it."""
    state = rng.get_state()
    values = [rng.random() for _ in range(count)]
    rng.set_state(state)
    return values


def _clone(rng):
    copy = type(rng)(0)
    copy.set_state(rng.get_state())
    return copy


# --------------------------------------------------------------------------
# Criterion 1: map generation is unchanged
# --------------------------------------------------------------------------

# SHA-256 of the stars and home stars. Random entries re-pinned for scon-50e
# (pair-uniform home draw); corners entries are the originals.
MAP_DIGESTS = {
    ("corners", 0): "40c2d54a09ea0342119e3e008728cd53d7e9d6d8bbb1307c447a1d3c90219353",
    ("corners", 1): "f4348692492c3c1e66130c932a38f1fbbccb38a5d49e435cb3648fc822733c7f",
    ("corners", 7): "b9de467f8861b3926acdff6f759637bf6ab86ff323cc27965add8f0ffd5cb8d6",
    ("corners", 42): "4c6d4364bc75ba138cad63118b400a44f044200530f7a9e68c2542006f25de54",
    ("corners", 99): "7158a84e65c014d382b53d681e6aeb13f3c1d833eaa09eb0f82292d98dd20afe",
    ("corners", 12345): "38c129b6e1234963c2ad770db10307908d25ac34846caf53d9386315ca66f9d2",
    ("random", 0): "cd93e34bf2ccb604455b007a27e4f40240acb7b44755fab3f0f8a1eb6020e8f7",
    ("random", 1): "d3c1d5319d21e8b1b437f8235623ba456406289df5a3b15a4b2c884aa342180f",
    ("random", 7): "9716a595837ad675d1436c5f79958947a9a00a1164f6387c2a70bed6971ec0bc",
    ("random", 42): "55ade535171b8334d7bc543fdb14992e5254b8c576136602dc18d3d12d89ca72",
    ("random", 99): "0e306ca3dee5ef53b980a3a58af52a8d9300a95bfe53fa4f4d794b00bb306e5c",
    ("random", 12345): "67169a3dd0d10cf978ef7b5a3c57600604860b706ba90686ab409fd1360ffedd",
}


@pytest.mark.parametrize(("mode", "seed"), sorted(MAP_DIGESTS))
def test_criterion_1_map_is_unchanged(mode, seed):
    game = generate_map(seed, home_placement=mode)
    stars = [
        [s.id, s.name, s.x, s.y, s.base_ru, s.owner, s.npc_ships, sorted(s.stationed_ships.items())]
        for s in game.stars
    ]
    homes = [game.players[seat].home_star for seat in SEATS]

    digest = hashlib.sha256(json.dumps([stars, homes]).encode()).hexdigest()

    assert digest == MAP_DIGESTS[(mode, seed)]


# --------------------------------------------------------------------------
# Criterion 2: each roll uses the owner's stream; none uses game.rng
# --------------------------------------------------------------------------


@pytest.mark.parametrize("owner", SEATS)
@pytest.mark.parametrize("lost", [True, False])
def test_criterion_2_hyperspace_roll_uses_fleet_owners_stream(monkeypatch, owner, lost):
    game = _scenario()
    origin, dest = ("H1", "T1") if owner == "p1" else ("H2", "T2")
    game.fleets = [Fleet(f"{owner}-001", owner, 5, origin, dest, 3, None)]
    risk = calculate_hyperspace_per_turn_risk(9)  # both journeys are 9 long
    other = "p2" if owner == "p1" else "p1"
    calls = []

    def owner_random():
        calls.append(owner)
        return risk * 0.5 if lost else risk * 1.5

    def forbidden(*args):
        raise AssertionError("roll drawn from the wrong stream")

    monkeypatch.setattr(game.seat_rng[owner], "random", owner_random)
    monkeypatch.setattr(game.seat_rng[other], "random", forbidden)
    monkeypatch.setattr(game.rng, "random", forbidden)

    _, losses, _ = process_fleet_movement(game)

    assert calls == [owner]
    assert len(losses) == (1 if lost else 0)


@pytest.mark.parametrize("owner", SEATS)
@pytest.mark.parametrize(("die", "rebels"), [(3, False), (4, True)])
def test_criterion_2_rebellion_roll_uses_star_owners_stream(monkeypatch, owner, die, rebels):
    game = _scenario()
    target = "R1" if owner == "p1" else "S1"
    for star in game.stars:  # only the target is under-garrisoned
        if star.owner and star.id != target:
            star.stationed_ships = {star.owner: 100}
    other = "p2" if owner == "p1" else "p1"
    calls = []

    def owner_randint(a, b):
        calls.append((a, b))
        return die

    def forbidden(*args):
        raise AssertionError("roll drawn from the wrong stream")

    monkeypatch.setattr(game.seat_rng[owner], "randint", owner_randint)
    monkeypatch.setattr(game.seat_rng[other], "randint", forbidden)
    monkeypatch.setattr(game.rng, "randint", forbidden)

    _, events = process_rebellions(game)

    assert calls == [(1, 6)]
    assert [e.star for e in events] == ([target] if rebels else [])


def test_criterion_2_a_whole_match_never_draws_from_game_rng():
    game = _scenario()
    map_state = game.rng.get_state()
    seat_states = {seat: game.seat_rng[seat].get_state() for seat in SEATS}

    _play(game, [("H2", "T2", 1)])

    assert game.rng.get_state() == map_state
    for seat in SEATS:
        assert game.seat_rng[seat].get_state() != seat_states[seat]


def test_criterion_2_one_stream_per_seat_drawn_in_processing_order(monkeypatch):
    """Fleets roll in fleet order, then stars in star order, on the owner's stream."""
    game = _scenario()
    _garrison_rebel_stars(game)
    game.fleets = [
        Fleet("p2-001", "p2", 1, "H2", "T2", 5, None),
        Fleet("p1-001", "p1", 1, "H1", "T1", 5, None),
        Fleet("p2-002", "p2", 1, "H2", "T2", 5, None),
        Fleet("p1-002", "p1", 1, "H1", "T1", 5, None),
    ]
    refs = {seat: _clone(game.seat_rng[seat]) for seat in SEATS}
    rolls = _record(monkeypatch, game)

    process_fleet_movement(game)
    process_rebellions(game)

    for seat, stars in (("p1", len(P1_REBELS)), ("p2", len(P2_REBELS))):
        expected: list[tuple] = [("random", (), refs[seat].random()) for _ in range(2)]
        expected += [("randint", (1, 6), refs[seat].randint(1, 6)) for _ in range(stars)]
        assert rolls[seat] == expected


# --------------------------------------------------------------------------
# Criterion 3: p1's rolls do not depend on p2's moves
# --------------------------------------------------------------------------

P2_QUIET = []
P2_FEW = [("H2", "T2", 5)]
P2_MANY = [("H2", "T2", 1), ("H2", "S1", 1), ("T2", "H2", 2), ("H2", "S4", 3)]


@pytest.mark.parametrize(
    ("orders_a", "rebels_a", "orders_b", "rebels_b"),
    [
        (P2_FEW, P2_REBELS, P2_MANY, P2_REBELS),  # more and different fleets
        (P2_MANY, P2_REBELS, P2_QUIET, P2_REBELS),  # no fleets at all
        (P2_FEW, P2_REBELS, P2_FEW, ()),  # no under-garrisoned p2 stars
    ],
)
def test_criterion_3_p1_rolls_ignore_p2_moves(monkeypatch, orders_a, rebels_a, orders_b, rebels_b):
    results = []
    for orders, rebels in ((orders_a, rebels_a), (orders_b, rebels_b)):
        game = _scenario()
        rolls = _record(monkeypatch, game)
        outcomes = _play(game, orders, p2_rebels=rebels)
        results.append((rolls, outcomes))
    (rolls_a, outcomes_a), (rolls_b, outcomes_b) = results

    assert {name for name, _, _ in rolls_a["p1"]} == {"random", "randint"}
    assert rolls_a["p1"] == rolls_b["p1"]
    assert outcomes_a == outcomes_b
    assert rolls_a["p2"] != rolls_b["p2"]  # the two p2 scenarios really differ


# --------------------------------------------------------------------------
# Criterion 4: reproducible from the seed
# --------------------------------------------------------------------------


def test_criterion_4_seat_streams_are_set_by_seed_and_seat():
    first, again, other_seed = generate_map(42), generate_map(42), generate_map(43)

    for seat in SEATS:
        assert _peek(first.seat_rng[seat]) == _peek(again.seat_rng[seat])
        assert _peek(first.seat_rng[seat]) != _peek(other_seed.seat_rng[seat])
    assert _peek(first.seat_rng["p1"]) != _peek(first.seat_rng["p2"])


def test_criterion_4_seat_streams_are_the_same_in_another_process():
    """The seed derivation must not use Python's salted hash()."""
    code = (
        "from src.engine.map_generator import generate_map\n"
        "g = generate_map(42)\n"
        "print([g.seat_rng[s].random() for s in ('p1', 'p2') for _ in range(5)])\n"
    )
    outputs = [
        subprocess.run(
            [sys.executable, "-c", code],
            cwd=REPO,
            env={**os.environ, "PYTHONHASHSEED": hash_seed},
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        for hash_seed in ("1", "2")
    ]

    assert outputs[0] == outputs[1]


@pytest.mark.parametrize("mode", ["corners", "random"])
def test_criterion_4_same_seed_replays_the_same_match(mode):
    def run():
        env = GameEnv(home_placement=mode)
        bots = {seat: create_controller("bot:greedy", seed=7) for seat in SEATS}
        obs, _ = env.reset(seed=7)
        trace = []
        while env.agents:
            orders = {seat: bots[seat].get_orders(obs[seat]) for seat in SEATS}
            obs, *_ = env.step(orders)
            game = env.game
            trace.append(
                (
                    [(s.id, s.owner, sorted(s.stationed_ships.items())) for s in game.stars],
                    game.hyperspace_losses_last_turn,
                    game.rebellions_last_turn,
                )
            )
        return env.game.winner, trace

    assert run() == run()


# --------------------------------------------------------------------------
# Criterion 5: probabilities are unchanged
# --------------------------------------------------------------------------


def _tolerance(p, trials):
    return 4 * (p * (1 - p) / trials) ** 0.5


@pytest.mark.parametrize("owner", SEATS)
@pytest.mark.parametrize("distance", [2, 5, 9])
def test_criterion_5_hyperspace_loss_rate(owner, distance):
    trials = 40_000
    game = _scenario()
    game.stars.append(_star("D", distance, 5))
    game.stars.append(_star("O", 0, 5))
    game.fleets = [Fleet(f"{owner}-{i}", owner, 1, "O", "D", 2, None) for i in range(trials)]
    risk = calculate_hyperspace_per_turn_risk(distance)

    _, losses, _ = process_fleet_movement(game)

    assert len(losses) / trials == pytest.approx(risk, abs=_tolerance(risk, trials))


@pytest.mark.parametrize("owner", SEATS)
def test_criterion_5_rebellion_rate_is_one_half(owner):
    trials = 10_000
    game = _scenario()
    game.stars = [s for s in game.stars if s.id in ("H1", "H2")]
    game.stars += [_star(f"X{i}", 5, 5, owner, ru=4, ships=1) for i in range(trials)]

    _, events = process_rebellions(game)

    assert len(events) / trials == pytest.approx(0.5, abs=_tolerance(0.5, trials))


# --------------------------------------------------------------------------
# Criterion 6: save/load continues with the same rolls
# --------------------------------------------------------------------------


def test_criterion_6_loaded_game_continues_with_the_same_rolls(monkeypatch, tmp_path):
    orders = [("H2", "T2", 1), ("H2", "S1", 1)]
    game = _scenario()
    _play(game, orders, turns=5)
    path = tmp_path / "mid_match.json"
    save_game(game, str(path))
    loaded = load_game(str(path))

    for seat in SEATS:
        assert loaded.seat_rng[seat].get_state() == game.seat_rng[seat].get_state()

    rolls = _record(monkeypatch, game)
    loaded_rolls = _record(monkeypatch, loaded)
    outcomes = _play(game, orders, turns=5)
    loaded_outcomes = _play(loaded, orders, turns=5)

    assert rolls["p1"] and rolls["p2"]
    assert loaded_rolls == rolls
    assert loaded_outcomes == outcomes
