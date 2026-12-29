"""Contract tests for the property-suite foundation (scon-b2j, child "foundation").

Pins the interface in tests/property/README.md, strategies.py and driver.py:
profiles, the canonical turn driver (checked against GameEnv.step, the other
side of the join), canonical_state, and the shared strategies.
"""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
from pathlib import Path

from hypothesis import HealthCheck, Phase, find, given, settings
from hypothesis import strategies as st

from src.engine.map_generator import generate_map
from src.engine.turn_executor import TurnExecutor
from src.env.game_env import GameEnv
from src.models.game import HomePlacement
from src.players.registry import create_controller
from tests.property import driver, strategies
from tests.property.driver import PHASES, canonical_state, step_turn, total_ships

REPO = Path(__file__).resolve().parents[2]
FIND_SETTINGS = settings(max_examples=2000, database=None, phases=[Phase.generate])


def _fresh_game(seed: int, placement: HomePlacement = "corners"):
    env = GameEnv(home_placement=placement)
    env.reset(seed)
    return env.game


def _greedy_controllers(seed: int):
    ctrls = {pid: create_controller("bot:greedy", seed=seed) for pid in strategies.SEATS}
    for pid, ctrl in ctrls.items():
        reset = getattr(ctrl, "reset", None)
        if callable(reset):
            reset(pid, seed)
    return ctrls


# --------------------------------------------------------------------------
# Profiles
# --------------------------------------------------------------------------


def test_default_profile_is_fast_and_randomized():
    """Fresh random examples on every run (rbastian), bounded cost, no shrinking."""
    prof = settings.get_profile("default")
    assert 10 <= prof.max_examples <= 25
    assert prof.derandomize is False
    assert prof.database is None
    assert prof.deadline is None
    assert Phase.shrink not in prof.phases
    assert Phase.generate in prof.phases
    for check in (HealthCheck.too_slow, HealthCheck.data_too_large, HealthCheck.large_base_example):
        assert check in prof.suppress_health_check


def test_deep_profile_runs_many_random_examples():
    prof = settings.get_profile("deep")
    assert prof.max_examples >= 200
    assert prof.derandomize is False
    assert prof.deadline is None
    assert Phase.shrink in prof.phases


def _loaded_profile(env_value: str | None) -> list:
    env = {k: v for k, v in os.environ.items() if k != "HYPOTHESIS_PROFILE"}
    if env_value is not None:
        env["HYPOTHESIS_PROFILE"] = env_value
    code = (
        "import json, tests.property.conftest\n"
        "from hypothesis import settings\n"
        "print(json.dumps([settings.default.max_examples, settings.default.derandomize]))\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], cwd=REPO, env=env, capture_output=True, text=True, check=True
    )
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_conftest_loads_profile_from_environment():
    default = settings.get_profile("default")
    deep = settings.get_profile("deep")
    assert _loaded_profile(None) == [default.max_examples, False]
    assert _loaded_profile("default") == [default.max_examples, False]
    assert _loaded_profile("deep") == [deep.max_examples, False]


# --------------------------------------------------------------------------
# Driver: step_turn is GameEnv.step, with snapshots
# --------------------------------------------------------------------------


def test_step_turn_matches_game_env_step():
    for seed, placement in ((1, "corners"), (8, "random"), (-5, "corners")):
        env = GameEnv(home_placement=placement, max_turns=60)
        obs, _ = env.reset(seed)
        mirror = copy.deepcopy(env.game)
        ctrls = _greedy_controllers(seed)
        steps = 0
        while env.agents:
            actions = {pid: ctrls[pid].get_orders(obs[pid]) for pid in strategies.SEATS}
            trace = step_turn(mirror, copy.deepcopy(actions))
            obs, _, _, _, _ = env.step(actions)
            assert canonical_state(trace.after) == canonical_state(env.game), (seed, steps)
            steps += 1
        assert steps > 0


def test_trace_snapshots_follow_phase_order_and_are_copies():
    game = _fresh_game(3)
    home = game.players["p1"].home_star
    target = next(s.id for s in game.stars if s.id != home)
    from src.models.order import Order

    orders = {"p1": [Order(from_star=home, to_star=target, ships=2)], "p2": []}
    before_state = canonical_state(game)
    trace = step_turn(game, orders)

    assert trace.after is game
    assert canonical_state(trace.before) == before_state
    assert [s.phase for s in trace.snapshots] == list(PHASES)
    assert trace.orders == orders and trace.orders is not orders
    for snap in trace.snapshots:
        assert snap.game is not game
        assert trace.phase(snap.phase) is snap.game
    assert canonical_state(trace.snapshots[-1].game) == canonical_state(game)

    # Orders ran first: the fleet exists after "orders"; turn increments in "victory".
    assert any(f.owner == "p1" for f in trace.phase("orders").fleets)
    assert trace.phase("rebellions").turn == before_state["turn"]
    assert trace.phase("victory").turn == before_state["turn"] + 1

    # Snapshots are independent deep copies.
    snap_state = canonical_state(trace.phase("orders"))
    step_turn(game, {"p1": [], "p2": []})
    assert canonical_state(trace.phase("orders")) == snap_state


def test_trace_has_no_production_snapshot_when_game_ends():
    game = _fresh_game(11)
    p1_home = game.players["p1"].home_star
    p2_home = next(s for s in game.stars if s.id == game.players["p2"].home_star)
    # Put overwhelming p1 fleets one step from p2's home (several, so that
    # hyperspace losses cannot stop all of them).
    from src.models.fleet import Fleet

    for i in range(6):
        game.fleets.append(
            Fleet(
                id=f"p1-9{i:02d}",
                owner="p1",
                ships=500,
                origin=p1_home,
                dest=p2_home.id,
                dist_remaining=1,
                rationale=None,
            )
        )
    traces = []
    while game.winner is None and len(traces) < 40:
        traces.append(step_turn(game, {}))
    assert game.winner == "p1"
    last = traces[-1]
    assert [s.phase for s in last.snapshots] == list(PHASES[:-1])
    try:
        last.phase("production")
    except KeyError:
        pass
    else:
        raise AssertionError("phase('production') must raise KeyError when it did not run")


def test_trace_events_are_the_phase_results():
    game = _fresh_game(21)
    ctrls = _greedy_controllers(21)
    from src.env.observation import build_observation

    for _ in range(25):
        if game.winner is not None:
            break
        orders = {
            pid: ctrls[pid].get_orders(build_observation(game, pid)) for pid in strategies.SEATS
        }
        trace = step_turn(game, orders)
        assert [c["star_id"] for c in trace.after.combats_last_turn] == [
            e.star_id for e in trace.combat_events
        ]
        assert [r["star"] for r in trace.after.rebellions_last_turn] == [
            e.star for e in trace.rebellion_events
        ]
        assert [h["fleet_id"] for h in trace.after.hyperspace_losses_last_turn] == [
            h.fleet_id for h in trace.hyperspace_losses
        ]
        moved = {f.id for f in trace.phase("orders").fleets}
        assert {a.fleet_id for a in trace.arrivals} <= moved


# --------------------------------------------------------------------------
# canonical_state and total_ships
# --------------------------------------------------------------------------


def test_canonical_state_is_json_and_complete():
    game = _fresh_game(5, "random")
    state = canonical_state(game)
    assert json.loads(json.dumps(state)) == state
    for key in (
        "seed",
        "home_placement",
        "turn",
        "winner",
        "corner_assignments",
        "stars",
        "fleets",
        "players",
        "fleet_counter",
        "ships_produced",
        "ships_lost_combat",
        "ships_lost_hyperspace",
        "ships_lost_rebellion",
        "rng_state",
        "seat_rng_states",
        "order_errors",
        "combats_last_turn",
        "rebellions_last_turn",
        "hyperspace_losses_last_turn",
        "turn_history",
    ):
        assert key in state, key
    assert [s["id"] for s in state["stars"]] == sorted(s.id for s in game.stars)
    assert set(state["players"]) == {"p1", "p2"}
    assert state["players"]["p1"]["visited_stars"] == sorted(game.players["p1"].visited_stars)
    assert set(state["seat_rng_states"]) == {"p1", "p2"}


def test_canonical_state_sees_every_change():
    base = _fresh_game(6)
    ref = canonical_state(base)
    assert canonical_state(_fresh_game(6)) == ref

    def changed(mutate) -> bool:
        g = copy.deepcopy(base)
        mutate(g)
        return canonical_state(g) != ref

    assert changed(lambda g: g.players["p1"].visited_stars.add("ZZ"))
    assert changed(lambda g: g.stars[0].stationed_ships.update({"p2": 99}))
    assert changed(lambda g: g.seat_rng["p2"].random())
    assert changed(lambda g: g.rng.random())
    assert changed(lambda g: g.fleet_counter.update({"p1": 7}))
    assert changed(lambda g: g.order_errors.update({"p1": ["x"]}))
    assert changed(lambda g: g.ships_produced.update({"p2": 1}))
    assert changed(lambda g: setattr(g, "turn", g.turn + 1))


def test_canonical_state_does_not_use_serialization_module(monkeypatch):
    import src.utils.serialization as ser

    def boom(*args, **kwargs):
        raise AssertionError("canonical_state must not call src.utils.serialization")

    for name in dir(ser):
        if name.startswith("_serialize") or name in ("save_game", "load_game"):
            monkeypatch.setattr(ser, name, boom)
    canonical_state(_fresh_game(2))


def test_total_ships_counts_stations_and_fleets():
    game = _fresh_game(4)
    assert total_ships(game, "p1") == 4
    assert total_ships(game, "p2") == 4
    home = game.players["p1"].home_star
    target = next(s.id for s in game.stars if s.id != home)
    from src.models.order import Order

    TurnExecutor().execute_phase_orders(game, {"p1": [Order(home, target, 3)]})
    assert total_ships(game, "p1") == 4


# --------------------------------------------------------------------------
# Strategies
# --------------------------------------------------------------------------


# st.deferred keeps collection working while the strategies are still stubs.
@given(st.deferred(strategies.seeds))
def test_seeds_cover_negative_and_large(seed):
    assert -(2**31) <= seed <= 2**31 - 1


def test_seed_and_placement_ranges_are_reachable():
    assert find(strategies.seeds(), lambda s: s < 0, settings=FIND_SETTINGS) < 0
    assert find(strategies.seeds(), lambda s: s > 2**20, settings=FIND_SETTINGS) > 2**20
    assert (
        find(strategies.placements(), lambda p: p == "random", settings=FIND_SETTINGS) == "random"
    )
    assert (
        find(strategies.placements(), lambda p: p == "corners", settings=FIND_SETTINGS) == "corners"
    )


@given(st.deferred(strategies.new_games))
def test_new_games_match_game_env_reset(game):
    ref = GameEnv(home_placement=game.home_placement, num_players=game.num_players)
    ref.reset(game.seed)
    assert canonical_state(game) == canonical_state(ref.game)
    assert game.turn == 1 and game.winner is None and game.fleets == []


@given(st.data())
def test_valid_orders_are_accepted_in_full(data):
    game = data.draw(strategies.played_games(max_turns=6))
    seat = data.draw(st.sampled_from(game.living_seats()))
    before = canonical_state(game)
    orders = data.draw(strategies.valid_orders(game, seat))
    assert canonical_state(game) == before  # drawing never mutates
    assert len(orders) <= 4
    owned = {s.id: s.stationed_ships.get(seat, 0) for s in game.stars if s.owner == seat}
    sent: dict[str, int] = {}
    for o in orders:
        assert o.from_star in owned and o.to_star != o.from_star
        sent[o.from_star] = sent.get(o.from_star, 0) + o.ships
    assert all(sent[k] <= owned[k] for k in sent)
    TurnExecutor().execute_phase_orders(game, {seat: orders})
    assert game.order_errors.get(seat, []) == []


@given(st.data())
def test_turn_orders_cover_living_seats(data):
    game = data.draw(strategies.new_games())
    for kind in ("valid", "any"):
        orders = data.draw(strategies.turn_orders(game, kind))
        assert set(orders) == set(game.living_seats()) == set(game.seats)


def _overcommits(game, seat, orders) -> bool:
    stationed = {s.id: s.stationed_ships.get(seat, 0) for s in game.stars if s.owner == seat}
    sent: dict[str, int] = {}
    for o in orders:
        if o.from_star in stationed and o.ships <= stationed[o.from_star]:
            sent[o.from_star] = sent.get(o.from_star, 0) + o.ships
    return any(total > stationed[k] for k, total in sent.items())


def test_any_orders_reach_every_invalid_category():
    game = _fresh_game(9)
    seat = "p1"
    ids = {s.id for s in game.stars}
    strat = strategies.any_orders(game, seat)
    unknown = set(strategies.UNKNOWN_STAR_IDS)
    assert not unknown & ids
    find(
        strat,
        lambda os: any(o.from_star in unknown or o.to_star in unknown for o in os),
        settings=FIND_SETTINGS,
    )
    find(
        strat,
        lambda os: any(
            o.from_star in ids and o.from_star != game.players[seat].home_star for o in os
        ),
        settings=FIND_SETTINGS,
    )
    find(
        strat,
        lambda os: any(o.from_star == game.players[seat].home_star and o.ships > 4 for o in os),
        settings=FIND_SETTINGS,
    )
    find(strat, lambda os: _overcommits(game, seat, os), settings=FIND_SETTINGS)
    find(
        strat,
        lambda os: (
            len(os) >= 2
            and not _overcommits(game, seat, os)
            and any(o.from_star == game.players[seat].home_star and o.ships <= 4 for o in os)
        ),
        settings=FIND_SETTINGS,
    )


@given(st.deferred(lambda: strategies.played_games(max_turns=8)))
def test_played_games_are_in_progress(game):
    assert game.winner is None
    assert 1 <= game.turn <= 9
    for star in game.stars:
        assert star.npc_ships >= 0
        assert all(v >= 0 for v in star.stationed_ships.values())


def test_played_games_reach_later_turns_and_any_kind():
    later = find(
        strategies.played_games(max_turns=8), lambda g: g.turn >= 6, settings=FIND_SETTINGS
    )
    assert later.turn >= 6
    # kind="any" plays invalid orders too, so the last turn can leave order errors.
    find(
        strategies.played_games(max_turns=4, kind="any"),
        lambda g: any(g.order_errors.values()),
        settings=FIND_SETTINGS,
    )


def test_driver_module_exports():
    assert driver.PHASES == ("orders", "movement", "combat", "rebellions", "victory", "production")
    assert callable(generate_map)
