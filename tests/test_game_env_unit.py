"""Additional unit tests for GameEnv, Controller protocol, and GameSession controller dispatch."""

from __future__ import annotations

from typing import Any, cast

import pytest
from fastapi.testclient import TestClient

from src.env import Controller, GameEnv, PlayerObservation
from src.models.order import Order
from src.server.main import app, sessions
from src.utils import GameRNG


class NoLossRNG(GameRNG):
    """Deterministic RNG with no hyperspace losses or rebellions."""

    def __init__(self) -> None:
        super().__init__(0)

    def random(self) -> float:
        return 0.999999

    def randint(self, a: int, b: int) -> int:
        return a


class FullLifecycleController:
    """Controller implementing optional reset() and close() hooks in addition to get_orders()."""

    def __init__(self) -> None:
        self.reset_calls: list[tuple[str, int | None]] = []
        self.closed = False

    def reset(self, player_id: str, seed: int | None = None) -> None:
        self.reset_calls.append((player_id, seed))

    def get_orders(self, obs: PlayerObservation) -> list[Order]:
        home_star = next(s for s in obs.stars if s.id == obs.home_star)
        if (home_star.ships or 0) >= 2:
            target = max(
                (s for s in obs.stars if s.id != obs.home_star),
                key=lambda s: max(abs(s.x - home_star.x), abs(s.y - home_star.y)),
            )
            return [Order(from_star=obs.home_star, to_star=target.id, ships=2)]
        return []

    def close(self) -> None:
        self.closed = True


def test_invalid_init_arguments_raise_value_error() -> None:
    with pytest.raises(ValueError, match="max_turns"):
        GameEnv(max_turns=0)
    with pytest.raises(ValueError, match="max_turns"):
        GameEnv(max_turns=-1)
    with pytest.raises(ValueError, match="reward_mode"):
        GameEnv(reward_mode=cast(Any, "dense"))


def test_accessing_game_before_reset_raises_runtime_error() -> None:
    env = GameEnv()
    with pytest.raises(RuntimeError):
        _ = env.game


def test_replacing_env_game_between_steps_uses_replacement() -> None:
    env1 = GameEnv()
    env1.reset(seed=42)
    env2 = GameEnv()
    env2.reset(seed=7)

    env1.game = env2.game
    obs1, _, _, _, _ = env1.step({"p1": [], "p2": []})

    env_ref = GameEnv()
    env_ref.reset(seed=7)
    obs_ref, _, _, _, _ = env_ref.step({"p1": [], "p2": []})

    assert obs1 == obs_ref


def test_shaped_simultaneous_draw_returns_zero_rewards() -> None:
    env = GameEnv(reward_mode="shaped")
    env.reset(seed=42)
    env.game.rng = NoLossRNG()
    env.game.seat_rng = {"p1": NoLossRNG(), "p2": NoLossRNG()}

    p1_home = next(s for s in env.game.stars if s.id == env.game.players["p1"].home_star)
    p2_home = next(s for s in env.game.stars if s.id == env.game.players["p2"].home_star)
    p1_home.stationed_ships["p1"] = 300
    p2_home.stationed_ships["p2"] = 300

    actions = {
        "p1": [Order(p1_home.id, p2_home.id, 200)],
        "p2": [Order(p2_home.id, p1_home.id, 200)],
    }
    _, rewards, terminations, truncations, _ = env.step(actions)
    while env.agents:
        _, rewards, terminations, truncations, _ = env.step({"p1": [], "p2": []})

    assert env.game.winner == "draw"
    assert terminations == {"p1": True, "p2": True}
    assert truncations == {"p1": False, "p2": False}
    assert rewards == {"p1": 0.0, "p2": 0.0}


def test_shaped_truncation_is_zero_sum_and_bounded() -> None:
    env = GameEnv(max_turns=2, reward_mode="shaped")
    env.reset(seed=42)
    env.step({"p1": [], "p2": []})
    _, rewards, terminations, truncations, _ = env.step({"p1": [], "p2": []})

    assert terminations == {"p1": False, "p2": False}
    assert truncations == {"p1": True, "p2": True}
    assert rewards["p1"] == -rewards["p2"]
    assert -0.2 <= rewards["p1"] <= 0.2
    assert env.agents == []


def test_full_lifecycle_controller_satisfies_protocol_and_executes_orders_in_session() -> None:
    bot = FullLifecycleController()
    assert isinstance(bot, Controller)

    sessions.sessions.clear()
    try:
        with TestClient(app) as client:
            created = client.post("/api/games", json={"seed": 42}).json()
            session = sessions.get(created["game_id"])
            assert session is not None
            session.seats["p2"].controller = bot

            resp = client.post(
                f"/api/games/{created['game_id']}/orders",
                json={"token": created["seats"]["p1"]["token"], "orders": []},
            )
            assert resp.status_code == 200, resp.text
            assert resp.json()["turn"] == 2
            p2_fleets = [f for f in session.game.fleets if f.owner == "p2"]
            assert len(p2_fleets) == 1
            assert p2_fleets[0].ships == 2
    finally:
        sessions.sessions.clear()
