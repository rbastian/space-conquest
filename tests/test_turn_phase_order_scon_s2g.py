"""Acceptance tests for scon-s2g: game.py turn phase order matches GameEnv/server.

Interface assumed by these tests
--------------------------------
* ``GameOrchestrator._run_turns`` (reached through ``GameOrchestrator.run()``)
  runs, for each turn, in this order on ``orchestrator.turn_executor``:
  ``execute_phase_orders(game, orders)`` -> ``execute_pre_turn_logic(game)`` ->
  ``execute_phase_production(game)`` (production only if ``game.winner`` is None).
  The initial ``execute_pre_turn_logic`` before the loop stays (turn 0 -> 1).
  The deprecated ``execute_post_turn_logic`` is NOT called by the loop.
* Tests drive the orchestrator with ``ControllerAdapter`` seats (no humans), in
  both text mode (``use_tui=False``) and ``use_tui=True`` (no TUIPlayer seat, so
  ``run()`` calls ``_run_turns`` directly).
* Rebellion dice are ``game.seat_rng[owner].randint(1, 6)`` (4-6 rebels).
* ``--log-trajectory`` / final-report criteria (5) and the tool checks (6) are
  covered by the existing suite and the gate; no extra test here.
"""

import json

import pytest

from game import MAX_TURNS, ControllerAdapter, GameOrchestrator
from src.engine.map_generator import generate_map
from src.env.game_env import GameEnv
from src.models.game import Game
from src.models.order import Order
from src.models.player import Player
from src.models.star import Star
from src.players.registry import create_controller
from src.utils.serialization import load_game, save_game


class Scripted:
    """Controller that plays fixed orders on its first call, then passes."""

    def __init__(self, first_orders):
        self.first_orders = first_orders
        self.calls = 0

    def get_orders(self, obs):
        self.calls += 1
        return list(self.first_orders) if self.calls == 1 else []


def _seat(pid, controller):
    return ControllerAdapter(pid, controller)


def _snapshot(game):
    return {
        "winner": game.winner,
        "turn": game.turn,
        "stars": [
            (s.id, s.owner, s.npc_ships, dict(sorted(s.stationed_ships.items())))
            for s in game.stars
        ],
        "fleets": sorted((f.owner, f.ships) for f in game.fleets),
        "produced": dict(game.ships_produced),
        "lost_combat": dict(game.ships_lost_combat),
        "lost_hyper": dict(game.ships_lost_hyperspace),
        "lost_rebel": dict(game.ships_lost_rebellion),
    }


def _run_env(seed, placement, spec="bot:greedy"):
    env = GameEnv(home_placement=placement)
    obs, _ = env.reset(seed)
    ctrls = {pid: create_controller(spec, seed=seed) for pid in ("p1", "p2")}
    for pid, c in ctrls.items():
        reset = getattr(c, "reset", None)
        if callable(reset):
            reset(pid, seed)
    while env.agents:
        actions = {pid: ctrls[pid].get_orders(obs[pid]) for pid in ("p1", "p2")}
        obs, _, _, _, _ = env.step(actions)
    return env.game


def _run_orchestrator(seed, placement, use_tui, spec="bot:greedy"):
    game = generate_map(seed, home_placement=placement)
    seats = [_seat(pid, create_controller(spec, seed=seed)) for pid in ("p1", "p2")]
    return GameOrchestrator(game, seats[0], seats[1], use_tui=use_tui).run()


# --- Criterion 1: phase order --------------------------------------------------


@pytest.mark.parametrize("use_tui", [False, True])
def test_ac1_phase_order_orders_then_pre_turn_then_production(use_tui, capsys):
    game = generate_map(3, home_placement="corners")
    p1 = _seat("p1", create_controller("bot:passive", seed=3))
    p2 = _seat("p2", create_controller("bot:passive", seed=3))
    orch = GameOrchestrator(game, p1, p2, use_tui=use_tui)
    calls = []
    ex = orch.turn_executor
    for name in (
        "execute_phase_orders",
        "execute_pre_turn_logic",
        "execute_phase_production",
        "execute_post_turn_logic",
    ):
        orig = getattr(ex, name)

        def wrap(*a, _orig=orig, _name=name, **k):
            calls.append(_name)
            return _orig(*a, **k)

        setattr(ex, name, wrap)
    final = orch.run()
    assert "execute_post_turn_logic" not in calls
    assert calls[0] == "execute_pre_turn_logic"  # initial turn 0 -> 1
    loop = calls[1:]
    assert len(loop) % 3 == 0 and loop
    for i in range(0, len(loop), 3):
        assert loop[i : i + 3] == [
            "execute_phase_orders",
            "execute_pre_turn_logic",
            "execute_phase_production",
        ]
    assert final.winner is None
    assert final.turn == MAX_TURNS + 1


# --- Criterion 2: emptied non-home star risks rebellion ------------------------


def _backline_game():
    game = Game(seed=7, turn=0)
    game.stars = [
        Star("A", "Alpha", 0, 0, 4, "p1", 0, stationed_ships={"p1": 10}),
        Star("B", "Beta", 11, 9, 4, "p2", 0, stationed_ships={"p2": 10}),
        Star("C", "Gamma", 1, 0, 3, "p1", 0, stationed_ships={"p1": 3}),
    ]
    game.players = {"p1": Player("p1", "A"), "p2": Player("p2", "B")}
    return game


@pytest.mark.parametrize("use_tui", [False, True])
def test_ac2_emptied_backline_star_is_below_base_ru_at_rebellion_and_rebels(use_tui, capsys):
    game = _backline_game()
    # Dice always roll 6: any under-garrisoned star rebels.
    for rng in game.seat_rng.values():
        rng.randint = lambda a, b: 6
    p1 = _seat("p1", Scripted([Order("C", "A", 3)]))
    p2 = _seat("p2", Scripted([]))
    orch = GameOrchestrator(game, p1, p2, use_tui=use_tui)
    ex = orch.turn_executor
    seen = {}
    orig_reb = ex.execute_phase_rebellions
    orig_prod = ex.execute_phase_production

    def reb(game):
        if "at_rebellion" not in seen and game.turn >= 1 and p1.controller.calls >= 1:
            c = next(s for s in game.stars if s.id == "C")
            seen["at_rebellion"] = c.stationed_ships.get("p1", 0)
        return orig_reb(game)

    def prod(game):
        if "after_turn" not in seen and p1.controller.calls >= 1:
            c = next(s for s in game.stars if s.id == "C")
            seen["after_turn"] = (c.owner, c.stationed_ships.get("p1", 0))
        return orig_prod(game)

    ex.execute_phase_rebellions = reb
    ex.execute_phase_production = prod
    orch.run()
    assert seen["at_rebellion"] < 3
    # Rebels (3) beat the empty garrison: star reverts to NPC, no production for it.
    assert seen["after_turn"] == (None, 0)


# --- Criterion 3: deciding turn skips production -------------------------------


@pytest.mark.parametrize("use_tui", [False, True])
def test_ac3_home_capture_skips_production(use_tui, capsys):
    game = Game(seed=7, turn=0)
    game.stars = [
        Star("A", "Alpha", 0, 0, 4, "p1", 0, stationed_ships={"p1": 10}),
        Star("B", "Beta", 1, 0, 4, "p2", 0, stationed_ships={"p2": 1}),
    ]
    game.players = {"p1": Player("p1", "A"), "p2": Player("p2", "B")}
    p1 = _seat("p1", Scripted([Order("A", "B", 10)]))
    p2 = _seat("p2", Scripted([]))
    orch = GameOrchestrator(game, p1, p2, use_tui=use_tui)
    prod_calls = []
    orig = orch.turn_executor.execute_phase_production
    orch.turn_executor.execute_phase_production = lambda game: (prod_calls.append(1), orig(game))[1]
    final = orch.run()
    assert final.winner == "p1"
    assert prod_calls == []
    assert final.ships_produced == {"p1": 0, "p2": 0}
    a = next(s for s in final.stars if s.id == "A")
    assert a.stationed_ships.get("p1", 0) == 0


# --- Criterion 4: parity with GameEnv ------------------------------------------


@pytest.mark.parametrize("placement", ["corners", "random"])
@pytest.mark.parametrize("seed", [1, 2, 3, 7, 42])
def test_ac4_greedy_vs_greedy_matches_game_env_text(seed, placement, capsys):
    assert _snapshot(_run_orchestrator(seed, placement, False)) == _snapshot(
        _run_env(seed, placement)
    )


@pytest.mark.parametrize("placement", ["corners", "random"])
@pytest.mark.parametrize("seed", [1, 42])
def test_ac4_greedy_vs_greedy_matches_game_env_tui_flag(seed, placement, capsys):
    assert _snapshot(_run_orchestrator(seed, placement, True)) == _snapshot(
        _run_env(seed, placement)
    )


# --- Loaded games ---------------------------------------------------------------


def test_loaded_finished_game_runs_no_phases(tmp_path, capsys):
    game = generate_map(5)
    game.turn = 9
    game.winner = "p1"
    path = tmp_path / "done.json"
    save_game(game, str(path))
    loaded = load_game(str(path))
    p1 = _seat("p1", Scripted([]))
    p2 = _seat("p2", Scripted([]))
    orch = GameOrchestrator(loaded, p1, p2)
    calls = []
    for name in ("execute_phase_orders", "execute_pre_turn_logic", "execute_phase_production"):
        setattr(orch.turn_executor, name, lambda *a, _n=name, **k: calls.append(_n))
    final = orch.run()
    assert calls == []
    assert final.winner == "p1" and final.turn == 9
    assert p1.controller.calls == 0


# --- Criterion 5 spot check: trajectory still logs each turn --------------------


def test_ac5_trajectory_logging_still_works(tmp_path, capsys):
    game = generate_map(2)
    seats = [_seat(pid, create_controller("bot:greedy", seed=2)) for pid in ("p1", "p2")]
    path = tmp_path / "t.jsonl"
    orch = GameOrchestrator(
        game,
        seats[0],
        seats[1],
        trajectory_path=path,
        controller_specs={"p1": "bot:greedy", "p2": "bot:greedy"},
    )
    final = orch.run()
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    assert rows
    assert len(rows) >= 2 * final.duration(MAX_TURNS)  # a step row per seat per turn
