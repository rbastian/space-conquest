"""scon-jsn.3: scripted baseline bots and the unified controller registry.

Interface assumed by these tests
--------------------------------
`src/players/bots.py`: `PassiveBot()` and `GreedyExpansionBot(seed: int = 0)`,
each with `get_orders(obs: PlayerObservation) -> list[Order]`. One bot instance
plays one seat for one match; the tests make a new one for every match and every
hand-built observation.

`src/players/registry.py`:

- `create_controller(spec: str, seed: int = 0) -> Controller`. This is the one
  entry point for building; no separate `parse_controller_spec` is tested.
  `"human"` and unknown specs raise `ValueError`; for an unknown spec the message
  names the spec and lists `human`, `bot:passive` and `bot:greedy`.
- `is_human_spec(spec: str) -> bool`.
- `register_controller(prefix: str, builder)`. `builder(spec, seed)` is called
  with the full spec string and the seed, for the spec equal to `prefix` and for
  specs that start with `prefix + ":"` (so `claude:v0` covers `claude:v0:model`).

Criterion 3 says "playing p1 vs p2": the greedy bot is tested in each seat, and
must win at least 8 of the 10 seeds in each.

Criterion 6 is the project gate (ruff, ty, pytest); it has no test here.
"""

import ast
from functools import cache
from pathlib import Path

import pytest

from src.env import Controller, GameEnv
from src.env.observation import ObservedFleet, ObservedStar, PlayerObservation
from src.models.order import Order
from src.players.bots import GreedyExpansionBot, PassiveBot
from src.players.registry import create_controller, is_human_spec, register_controller

ROOT = Path(__file__).resolve().parents[1]
SEEDS = range(1, 11)
SEATS = ("p1", "p2")


def other(seat: str) -> str:
    return "p2" if seat == "p1" else "p1"


def mine(star_id, x, y, ships, base_ru, is_home=False) -> ObservedStar:
    return ObservedStar(star_id, star_id, x, y, True, "me", base_ru, ships, is_home)


def known(star_id, x, y, owner, base_ru, is_home=False) -> ObservedStar:
    return ObservedStar(star_id, star_id, x, y, True, owner, base_ru, None, is_home)


def unknown(star_id, x, y) -> ObservedStar:
    return ObservedStar(star_id, star_id, x, y, False, None, None, None, False)


def observation(*stars: ObservedStar, fleets=(), turn=10) -> PlayerObservation:
    return PlayerObservation(
        turn=turn,
        player_id="p1",
        home_star=next(s.id for s in stars if s.is_home and s.owner == "me"),
        winner=None,
        stars=tuple(stars),
        fleets=tuple(fleets),
        combats_last_turn=[],
        rebellions_last_turn=[],
        hyperspace_losses_last_turn=[],
        order_errors=[],
    )


def assert_legal(obs: PlayerObservation, orders: list[Order]) -> None:
    """Orders are valid, within each garrison, and keep non-home stars at base_ru."""
    assert isinstance(orders, list)
    stars = {s.id: s for s in obs.stars}
    sent: dict[str, int] = {}
    for order in orders:
        assert isinstance(order, Order)
        assert type(order.ships) is int and order.ships > 0, order
        assert order.from_star in stars and order.to_star in stars, order
        assert order.from_star != order.to_star, order
        assert stars[order.from_star].owner == "me", order
        sent[order.from_star] = sent.get(order.from_star, 0) + order.ships

    for star_id, total in sent.items():
        star = stars[star_id]
        assert star.ships is not None and star.base_ru is not None
        assert total <= star.ships, f"turn {obs.turn}: over-committed {star_id}"
        if star_id != obs.home_star:
            assert total <= max(0, star.ships - star.base_ru), (
                f"turn {obs.turn}: {star_id} left below base_ru {star.base_ru}"
            )


# --- Criterion 1: PassiveBot -------------------------------------------------


def test_criterion_1_passive_bot_conforms_to_the_controller_protocol():
    assert isinstance(PassiveBot(), Controller)


def test_criterion_1_passive_bot_returns_no_orders_with_ships_and_targets():
    obs = observation(
        mine("A", 0, 0, 500, 4, is_home=True),
        mine("B", 1, 1, 50, 2),
        known("C", 2, 2, "opponent", 4, is_home=True),
        unknown("D", 3, 3),
    )

    assert PassiveBot().get_orders(obs) == []


def test_criterion_1_passive_bot_returns_no_orders_every_turn():
    env = GameEnv()
    observations, _ = env.reset(seed=1)
    bots = {seat: PassiveBot() for seat in SEATS}

    for _ in range(30):
        actions = {seat: bots[seat].get_orders(observations[seat]) for seat in SEATS}
        assert actions == {"p1": [], "p2": []}
        observations = env.step(actions)[0]


# --- Criterion 2: GreedyExpansionBot orders are fog-legal and safe ----------


def test_criterion_2_greedy_bot_conforms_to_the_controller_protocol():
    assert isinstance(GreedyExpansionBot(), Controller)
    assert isinstance(GreedyExpansionBot(seed=3), Controller)


def test_criterion_2_bots_module_has_no_game_reference():
    tree = ast.parse((ROOT / "src" / "players" / "bots.py").read_text())
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(part for a in node.names for part in a.name.split("."))
        elif isinstance(node, ast.ImportFrom):
            imported.update((node.module or "").split("."))
            imported.update(a.name for a in node.names)

    forbidden = {"Game", "game", "GameEnv", "game_env", "engine", "server", "build_observation"}
    assert not imported & forbidden


def play_checked(seed: int, bots: dict, turns: int, fortified: str | None = None) -> int:
    """Play a match, checking every order; return the number of turns played."""
    env = GameEnv(max_turns=turns)
    observations, _ = env.reset(seed=seed)
    if fortified is not None:
        # An unconquerable home keeps the match going for the whole turn budget.
        home_id = env.game.players[fortified].home_star
        next(s for s in env.game.stars if s.id == home_id).stationed_ships[fortified] = 10**6
        observations = env.step({})[0]

    played = 0
    while env.agents:
        actions = {}
        for seat in SEATS:
            actions[seat] = bots[seat].get_orders(observations[seat])
            assert_legal(observations[seat], actions[seat])
        observations, _, _, _, infos = env.step(actions)
        played += 1
        for seat in SEATS:
            assert infos[seat]["order_errors"] == [], f"seed {seed} turn {played} {seat}"
    return played


@pytest.mark.parametrize("seat", SEATS)
@pytest.mark.parametrize("seed", SEEDS)
def test_criterion_2_orders_stay_legal_for_over_50_turns(seed, seat):
    opponent = other(seat)
    bots = {seat: GreedyExpansionBot(seed=seed), opponent: PassiveBot()}

    played = play_checked(seed, bots, turns=80, fortified=opponent)

    assert played > 50


@pytest.mark.parametrize("seed", SEEDS)
def test_criterion_2_orders_stay_legal_against_an_active_opponent(seed):
    bots = {seat: GreedyExpansionBot(seed=seed) for seat in SEATS}

    play_checked(seed, bots, turns=150)


@pytest.mark.parametrize("garrison", [1, 2, 3, 4, 10])
def test_criterion_2_non_home_star_is_never_drained_below_base_ru(garrison):
    obs = observation(
        mine("A", 0, 0, 4, 4, is_home=True),
        mine("B", 2, 2, garrison, 3),
        known("C", 3, 3, "npc", 1),
        known("D", 4, 4, "opponent", 4, is_home=True),
        unknown("E", 3, 2),
        unknown("F", 2, 3),
    )

    assert_legal(obs, GreedyExpansionBot().get_orders(obs))


def test_criterion_2_many_targets_do_not_over_commit_a_small_garrison():
    obs = observation(
        mine("A", 0, 0, 7, 4, is_home=True),
        *(unknown(f"U{i}", 1 + i % 3, 1 + i // 3) for i in range(9)),
    )

    assert_legal(obs, GreedyExpansionBot().get_orders(obs))


def test_criterion_2_surplus_is_used_to_expand_into_unvisited_stars():
    obs = observation(
        mine("A", 0, 0, 20, 4, is_home=True),
        unknown("B", 2, 2),
        unknown("C", 3, 1),
        turn=1,
    )

    orders = GreedyExpansionBot().get_orders(obs)

    assert_legal(obs, orders)
    assert {o.to_star for o in orders} & {"B", "C"}


def test_criterion_2_a_known_enemy_home_in_reach_is_attacked():
    obs = observation(
        mine("A", 0, 0, 60, 4, is_home=True),
        known("B", 3, 3, "opponent", 4, is_home=True),
    )

    orders = GreedyExpansionBot().get_orders(obs)

    assert_legal(obs, orders)
    assert any(o.to_star == "B" for o in orders)


def test_criterion_2_ships_en_route_stop_a_small_target_being_flooded():
    obs = observation(
        mine("A", 0, 0, 20, 4, is_home=True),
        known("B", 2, 2, "npc", 2),
        fleets=[ObservedFleet("p1-000", 10, "A", "B", dist_remaining=1, eta=11)],
    )

    orders = GreedyExpansionBot().get_orders(obs)

    assert_legal(obs, orders)
    assert not any(o.to_star == "B" for o in orders)


# --- Criterion 3: GreedyExpansionBot beats PassiveBot -----------------------


@cache
def match_winner(seed: int, greedy_seat: str) -> str | None:
    bots = {greedy_seat: GreedyExpansionBot(seed=seed), other(greedy_seat): PassiveBot()}
    env = GameEnv(max_turns=150)
    observations, _ = env.reset(seed=seed)
    while env.agents:
        actions = {seat: bots[seat].get_orders(observations[seat]) for seat in SEATS}
        observations = env.step(actions)[0]
    return env.game.winner


@pytest.mark.parametrize("seat", SEATS)
def test_criterion_3_greedy_wins_at_least_80_percent_against_passive(seat):
    winners = {seed: match_winner(seed, seat) for seed in SEEDS}

    wins = sum(winner == seat for winner in winners.values())

    assert wins >= 8, f"greedy as {seat} won {wins}/10: {winners}"


# --- Criteria 4 and 5: controller registry ----------------------------------


@pytest.mark.parametrize(
    ("spec", "bot_class"),
    [("bot:passive", PassiveBot), ("bot:greedy", GreedyExpansionBot)],
)
def test_criterion_4_create_controller_builds_the_bots(spec, bot_class):
    for controller in (create_controller(spec), create_controller(spec, seed=7)):
        assert isinstance(controller, bot_class)
        assert isinstance(controller, Controller)


def test_criterion_4_is_human_spec_identifies_only_human():
    assert is_human_spec("human") is True
    assert is_human_spec("bot:passive") is False
    assert is_human_spec("bot:greedy") is False


def test_criterion_4_no_automated_controller_is_built_for_a_human():
    with pytest.raises(ValueError):
        create_controller("human")


@pytest.mark.parametrize("spec", ["bot:unknown", "nonsense", "bot", "", "rl:policy"])
def test_criterion_4_unknown_spec_raises_and_lists_valid_specs(spec):
    with pytest.raises(ValueError) as error:
        create_controller(spec)

    message = str(error.value)
    assert spec in message
    for valid in ("human", "bot:passive", "bot:greedy"):
        assert valid in message


@pytest.mark.parametrize("spec", ["testfuture:v0", "testfuture:v0:some-model"])
def test_criterion_5_a_registered_future_spec_is_built_by_its_builder(spec):
    calls = []
    built = PassiveBot()

    def builder(full_spec, seed):
        calls.append((full_spec, seed))
        return built

    register_controller("testfuture:v0", builder)

    assert create_controller(spec, seed=5) is built
    assert calls == [(spec, 5)]
    assert is_human_spec(spec) is False
