"""scon-jsn.2: pure-Python parallel step environment (criteria 1-6 and the Controller).

Interface assumed by these tests
--------------------------------
`src/env/game_env.py`: `GameEnv(max_turns=150, reward_mode="sparse", default_seed=42)`

- `AGENTS` is a class attribute `("p1", "p2")`; `possible_agents` and `agents` are lists.
- `env.game` is the live `Game`; `reset` and `step` use it, so a test may edit or
  replace it between steps.
- `GameEnv` and `Controller` are importable from `src.env`; `Controller` lives in
  `src/env/controller.py`.

Phase sequence of one step: that of `GameSession.execute_turn` (orders, then
movement/combat/rebellions/victory, then production). `GameOrchestrator` orders
production differently; the bead lists production last, so `GameSession` it is.
Production on the step that ends the game is not tested.

`infos[pid]`: `turn` is the game turn after the step, `order_errors` is that
player's list, and `ships_*` are that player's running totals for the episode
(ints, as in the `Game` fields of the same names).

Shaped reward: `ru` is the sum of `base_ru` over the stars a player owns; `ships`
is all of a player's ships, stationed AND in transit. Deltas are over one step.
The reward on the step that truncates a shaped episode is not tested.

`GameSession` support: a controller put straight into `session.seats[seat].controller`
whose method is `get_orders(self, obs: PlayerObservation)` (the Protocol's
signature) is given that seat's observation. `get_orders(self, game)` stubs are
still given the `Game`.

Criterion 7 is the project gate (ruff, ty, pytest); it has no test here.
"""

import asyncio
import inspect
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.engine.map_generator import generate_map
from src.engine.turn_executor import TurnExecutor
from src.env import Controller, GameEnv
from src.env.observation import PlayerObservation, build_observation
from src.models.fleet import Fleet
from src.models.game import Game
from src.models.order import Order
from src.server.main import app, sessions
from src.server.session import GameSessionManager
from src.utils import GameRNG

ROOT = Path(__file__).resolve().parents[1]
SEATS = ("p1", "p2")
BOTH_TRUE = {"p1": True, "p2": True}
BOTH_FALSE = {"p1": False, "p2": False}
NO_REWARD = {"p1": 0.0, "p2": 0.0}
STAT_KEYS = ("ships_produced", "ships_lost_combat", "ships_lost_hyperspace", "ships_lost_rebellion")
INFO_KEYS = {"turn", "order_errors", *STAT_KEYS}


class CalmRNG(GameRNG):
    """No hyperspace losses and no rebellions, so outcomes can be worked out by hand."""

    def __init__(self):
        super().__init__(0)

    def random(self):
        return 0.999999

    def randint(self, a, b):
        return a


def idle():
    return {"p1": [], "p2": []}


def home(game: Game, seat: str):
    return next(s for s in game.stars if s.id == game.players[seat].home_star)


def neutral(game: Game):
    return next(s for s in game.stars if s.owner is None)


def distance(a, b) -> int:
    return max(abs(a.x - b.x), abs(a.y - b.y))


def calm_env(**kwargs) -> GameEnv:
    env = GameEnv(**kwargs)
    env.reset(seed=42)
    env.game.rng = CalmRNG()
    env.game.seat_rng = {"p1": CalmRNG(), "p2": CalmRNG()}
    return env


def expansion_actions(game: Game) -> dict[str, list[Order]]:
    """Send most of every garrison to the nearest star the player does not own."""
    actions: dict[str, list[Order]] = idle()
    for seat in SEATS:
        for star in game.stars:
            ships = star.stationed_ships.get(seat, 0)
            if star.owner == seat and ships >= 3:
                target = min(
                    (s for s in game.stars if s.owner != seat),
                    key=lambda s: (distance(star, s), s.id),
                )
                actions[seat].append(Order(star.id, target.id, ships - 1))
    return actions


def play(env: GameEnv, seed: int, steps: int) -> list:
    trace = [env.reset(seed=seed)]
    for _ in range(steps):
        trace.append(env.step(expansion_actions(env.game)))
        if not env.agents:
            break
    return trace


def play_to_end(env: GameEnv, attackers: tuple[str, ...]):
    """Each attacker sends an overwhelming fleet to the enemy home on the first step."""
    for seat in attackers:
        home(env.game, seat).stationed_ships[seat] = 300
    actions = idle()
    for seat in attackers:
        enemy = "p2" if seat == "p1" else "p1"
        actions[seat] = [Order(home(env.game, seat).id, home(env.game, enemy).id, 200)]
    result = env.step(actions)
    for _ in range(20):
        if not env.agents:
            return result
        result = env.step(idle())
    raise AssertionError("game did not end")


def incoming(env: GameEnv, owner: str, ships: int, dest: str):
    """Put a fleet two turns out and take one idle step, so it lands on the next step."""
    env.game.fleets.append(
        Fleet(f"{owner}-900", owner, ships, home(env.game, owner).id, dest, 2, None)
    )
    env.step(idle())


# ============================================
# Construction and reset
# ============================================


def test_defaults_and_agent_names():
    params = inspect.signature(GameEnv.__init__).parameters
    assert params["max_turns"].default == 150
    assert params["reward_mode"].default == "sparse"
    assert params["default_seed"].default == 42
    assert GameEnv.AGENTS == ("p1", "p2")
    env = GameEnv()
    assert env.possible_agents == ["p1", "p2"]
    env.reset()
    assert env.agents == ["p1", "p2"]


def test_reset_leaves_turn_1_ready_for_orders_like_game_session():
    env = GameEnv()
    obs, infos = env.reset(seed=42)
    reference, _, _, _ = TurnExecutor().execute_pre_turn_logic(generate_map(42))

    assert set(obs) == set(infos) == set(SEATS)
    for seat in SEATS:
        assert obs[seat] == build_observation(reference, seat)
        assert obs[seat].turn == 1


# ============================================
# Criterion 1: determinism
# ============================================


def test_ac1_same_seed_and_actions_give_identical_episodes():
    env = GameEnv()
    first = play(env, 42, 20)
    again = play(env, 42, 20)
    other_env = play(GameEnv(), 42, 20)

    assert len(first) > 10
    assert first == again == other_env


def test_ac1_shaped_episodes_are_identical_too():
    assert play(GameEnv(reward_mode="shaped"), 42, 20) == play(
        GameEnv(reward_mode="shaped"), 42, 20
    )


def test_ac1_reset_without_a_seed_uses_default_seed():
    assert GameEnv().reset() == GameEnv().reset(seed=42)
    assert GameEnv(default_seed=7).reset() == GameEnv().reset(seed=7)
    assert GameEnv().reset(seed=7)[0] != GameEnv().reset(seed=42)[0]


# ============================================
# Criterion 2: step shape, engine sequence, fog of war
# ============================================


def test_ac2_step_returns_five_dicts_keyed_by_both_players():
    env = GameEnv()
    env.reset(seed=42)
    result = env.step(idle())

    assert len(result) == 5
    for part in result:
        assert set(part) == set(SEATS)
    obs, rewards, terminations, truncations, infos = result
    for seat in SEATS:
        assert isinstance(obs[seat], PlayerObservation)
        assert obs[seat].player_id == seat
        assert obs[seat].turn == 2
        assert set(infos[seat]) >= INFO_KEYS
        assert infos[seat]["turn"] == 2
        assert infos[seat]["order_errors"] == []
    assert rewards == NO_REWARD
    assert terminations == truncations == BOTH_FALSE
    assert env.agents == ["p1", "p2"]


def test_ac2_step_follows_the_game_session_phase_sequence():
    manager = GameSessionManager()
    session = asyncio.run(manager.create_session(seed=42))
    env = GameEnv()
    env.reset(seed=42)

    for _ in range(15):
        actions = expansion_actions(session.game)
        for seat in SEATS:
            session.seats[seat].pending_orders = actions[seat]
        asyncio.run(session.execute_turn())
        if session.game.winner:
            break
        obs, _, _, _, infos = env.step(actions)
        for seat in SEATS:
            assert obs[seat] == build_observation(session.game, seat)
            for key in STAT_KEYS:
                assert infos[seat][key] == getattr(session.game, key)[seat]


def test_ac2_observations_never_leak_through_the_fog():
    env = GameEnv()
    env.reset(seed=42)
    for _ in range(15):
        obs = env.step(expansion_actions(env.game))[0]
        if not env.agents:
            break
        for seat in SEATS:
            assert obs[seat] == build_observation(env.game, seat)
            own = {f.id for f in env.game.fleets if f.owner == seat}
            assert {f.id for f in obs[seat].fleets} == own
            for star in obs[seat].stars:
                if not star.visited:
                    assert (star.owner, star.base_ru, star.ships) == (None, None, None)
                elif star.owner != "me":
                    assert star.ships is None


def test_ac2_infos_report_each_players_own_order_errors():
    env = GameEnv()
    env.reset(seed=42)
    bad = Order(home(env.game, "p1").id, neutral(env.game).id, 999)
    obs, _, _, _, infos = env.step({"p1": [bad], "p2": []})

    assert infos["p1"]["order_errors"]
    assert infos["p1"]["order_errors"] == obs["p1"].order_errors
    assert infos["p2"]["order_errors"] == []


def test_ac2_infos_report_running_ship_totals():
    env = calm_env()
    first = env.step(idle())[4]
    second = env.step(idle())[4]

    for seat in SEATS:
        assert first[seat]["ships_produced"] == 4
        assert second[seat]["ships_produced"] == 8
        assert second[seat]["ships_lost_combat"] == 0
        assert second[seat]["ships_lost_hyperspace"] == 0
        assert second[seat]["ships_lost_rebellion"] == 0


# ============================================
# Criterion 3: victory
# ============================================


@pytest.mark.parametrize(("winner", "loser"), [("p1", "p2"), ("p2", "p1")])
def test_ac3_victory_terminates_with_plus_and_minus_one(winner, loser):
    env = calm_env()
    obs, rewards, terminations, truncations, _ = play_to_end(env, (winner,))

    assert env.game.winner == winner
    assert terminations == BOTH_TRUE
    assert truncations == BOTH_FALSE
    assert rewards == {winner: 1.0, loser: -1.0}
    assert env.agents == []
    assert env.possible_agents == ["p1", "p2"]
    assert obs["p1"].winner == obs["p2"].winner == winner


def test_ac3_simultaneous_captures_are_a_draw_with_zero_rewards():
    env = calm_env()
    _, rewards, terminations, truncations, _ = play_to_end(env, ("p1", "p2"))

    assert env.game.winner == "draw"
    assert terminations == BOTH_TRUE
    assert truncations == BOTH_FALSE
    assert rewards == NO_REWARD
    assert env.agents == []


# ============================================
# Criterion 4: truncation and RuntimeError
# ============================================


@pytest.mark.parametrize("max_turns", [1, 3])
def test_ac4_reaching_max_turns_truncates(max_turns):
    env = GameEnv(max_turns=max_turns)
    env.reset(seed=42)
    for _ in range(max_turns - 1):
        _, _, terminations, truncations, _ = env.step(idle())
        assert terminations == truncations == BOTH_FALSE
        assert env.agents == ["p1", "p2"]

    _, rewards, terminations, truncations, _ = env.step(idle())

    assert terminations == BOTH_FALSE
    assert truncations == BOTH_TRUE
    assert rewards == NO_REWARD
    assert env.agents == []
    with pytest.raises(RuntimeError):
        env.step(idle())


def test_ac4_victory_on_the_last_allowed_step_is_a_termination():
    env = calm_env(max_turns=3)
    attacker = home(env.game, "p1")
    env.game.fleets.append(
        Fleet("p1-900", "p1", 200, attacker.id, home(env.game, "p2").id, 3, None)
    )
    env.step(idle())
    env.step(idle())
    _, rewards, terminations, truncations, _ = env.step(idle())

    assert terminations == BOTH_TRUE
    assert truncations == BOTH_FALSE
    assert rewards == {"p1": 1.0, "p2": -1.0}


def test_ac4_step_before_reset_raises():
    with pytest.raises(RuntimeError):
        GameEnv().step(idle())


def test_ac4_step_after_termination_raises_and_reset_starts_again():
    env = calm_env()
    play_to_end(env, ("p1",))
    with pytest.raises(RuntimeError):
        env.step(idle())

    obs, _ = env.reset(seed=42)
    assert env.agents == ["p1", "p2"]
    assert obs["p1"].turn == 1
    assert env.step(idle())[2] == BOTH_FALSE


def test_ac4_reset_restarts_the_max_turns_count():
    env = GameEnv(max_turns=2)
    for _ in range(2):
        env.reset(seed=42)
        assert env.step(idle())[3] == BOTH_FALSE
        assert env.step(idle())[3] == BOTH_TRUE


# ============================================
# Criterion 5: shaped rewards
# ============================================


def potential(game: Game, seat: str) -> tuple[int, int]:
    ru = sum(s.base_ru for s in game.stars if s.owner == seat)
    ships = sum(s.stationed_ships.get(seat, 0) for s in game.stars)
    ships += sum(f.ships for f in game.fleets if f.owner == seat)
    return ru, ships


def test_ac5_every_non_terminal_reward_matches_the_formula():
    env = GameEnv(reward_mode="shaped")
    seen = []
    for seed in (1, 7, 42):
        env.reset(seed=seed)
        for _ in range(30):
            before = {seat: potential(env.game, seat) for seat in SEATS}
            _, rewards, terminations, truncations, _ = env.step(expansion_actions(env.game))
            if terminations["p1"] or truncations["p1"]:
                break
            after = {seat: potential(env.game, seat) for seat in SEATS}
            ru = {s: after[s][0] - before[s][0] for s in SEATS}
            ships = {s: after[s][1] - before[s][1] for s in SEATS}
            raw = 0.01 * ((ru["p1"] - ru["p2"]) * 2.0 + (ships["p1"] - ships["p2"]) * 0.2)
            expected = max(-0.2, min(0.2, raw))

            assert rewards["p1"] == pytest.approx(expected)
            assert rewards["p2"] == -rewards["p1"]
            assert -0.2 <= rewards["p1"] <= 0.2
            seen.append(rewards["p1"])
    assert any(r != 0.0 for r in seen)


def test_ac5_launching_a_fleet_is_not_penalised():
    env = calm_env(reward_mode="shaped")
    origin = home(env.game, "p1")
    far = max((s for s in env.game.stars if s.owner is None), key=lambda s: distance(origin, s))
    rewards = env.step({"p1": [Order(origin.id, far.id, 3)], "p2": []})[1]

    assert env.game.fleets, "the fleet is still in transit"
    assert rewards["p1"] == pytest.approx(0.0)
    assert rewards["p2"] == pytest.approx(0.0)


def test_ac5_capturing_a_star_is_rewarded():
    env = calm_env(reward_mode="shaped")
    target = neutral(env.game)
    target.base_ru, target.npc_ships = 2, 2
    incoming(env, "p1", 10, target.id)
    rewards = env.step(idle())[1]

    # RU +2; ships -1 in combat, +2 produced at the new star
    assert rewards["p1"] == pytest.approx(0.01 * (2 * 2.0 + 1 * 0.2))
    assert rewards["p2"] == -rewards["p1"]


def test_ac5_losing_ships_is_penalised():
    env = calm_env(reward_mode="shaped")
    target = neutral(env.game)
    target.npc_ships = 100
    incoming(env, "p1", 10, target.id)
    rewards = env.step(idle())[1]

    assert rewards["p1"] == pytest.approx(-0.02)
    assert rewards["p2"] == pytest.approx(0.02)


@pytest.mark.parametrize(("loser", "other"), [("p1", "p2"), ("p2", "p1")])
def test_ac5_shaping_is_clipped_to_point_two(loser, other):
    env = calm_env(reward_mode="shaped")
    target = neutral(env.game)
    target.npc_ships = 1000
    incoming(env, loser, 500, target.id)
    rewards = env.step(idle())[1]

    assert rewards[loser] == pytest.approx(-0.2)
    assert rewards[other] == pytest.approx(0.2)


@pytest.mark.parametrize(("winner", "loser"), [("p1", "p2"), ("p2", "p1")])
def test_ac5_shaped_victory_reward_is_exactly_one(winner, loser):
    env = calm_env(reward_mode="shaped")
    rewards = play_to_end(env, (winner,))[1]

    assert env.game.winner == winner
    assert rewards == {winner: 1.0, loser: -1.0}


# ============================================
# Criterion 6: no gymnasium / pettingzoo
# ============================================


def test_ac6_env_runs_without_gymnasium_or_pettingzoo():
    script = (
        "import sys\n"
        "sys.modules['gymnasium'] = sys.modules['gym'] = sys.modules['pettingzoo'] = None\n"
        "from src.env import GameEnv\n"
        "env = GameEnv(max_turns=1)\n"
        "env.reset(seed=42)\n"
        "env.step({'p1': [], 'p2': []})\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", script], cwd=ROOT, capture_output=True, text=True, timeout=60
    )
    assert done.returncode == 0, done.stderr


# ============================================
# Controller protocol and GameSession support
# ============================================


class ObservationController:
    def __init__(self):
        self.seen: list = []

    def get_orders(self, obs: PlayerObservation) -> list[Order]:
        self.seen.append(obs)
        return []


class GameStub:
    def __init__(self):
        self.seen: list = []

    def get_orders(self, game):
        self.seen.append(game)
        return []


def test_controller_is_a_runtime_checkable_protocol_needing_only_get_orders():
    from src.env.controller import Controller as ControllerFromModule

    assert Controller is ControllerFromModule
    assert isinstance(ObservationController(), Controller)
    assert not isinstance(object(), Controller)


@pytest.fixture
def client():
    sessions.sessions.clear()
    with TestClient(app) as test_client:
        yield test_client
    sessions.sessions.clear()


@pytest.mark.parametrize(("human", "seat"), [("p1", "p2"), ("p2", "p1")])
@pytest.mark.parametrize("controller_type", [ObservationController, GameStub])
def test_game_session_serves_both_kinds_of_controller(client, human, seat, controller_type):
    created = client.post("/api/games", json={"seed": 42}).json()
    session = sessions.get(created["game_id"])
    assert session is not None
    controller = controller_type()
    session.seats[seat].controller = controller
    expected = (
        build_observation(session.game, seat)
        if controller_type is ObservationController
        else session.game
    )

    response = client.post(
        f"/api/games/{created['game_id']}/orders",
        json={"token": created["seats"][human]["token"], "orders": []},
    )

    assert response.status_code == 200, response.text
    assert response.json()["turn"] == 2
    assert len(controller.seen) == 1
    if controller_type is ObservationController:
        assert controller.seen[0] == expected
    else:
        assert controller.seen[0] is expected
