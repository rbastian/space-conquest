"""Acceptance tests for scon-vbb.12: optional randomized Home Star placement.

Interface assumed by these tests
--------------------------------
- ``generate_map(seed, home_placement="corners"|"random")``; anything else
  raises ``ValueError``.
- ``Game.home_placement`` and ``PlayerObservation.home_placement`` are fields
  defaulting to ``"corners"``; ``observation_to_dict`` has the key
  ``"home_placement"``.
- ``GameEnv(home_placement=...)`` keeps calling the ``generate_map`` imported
  into ``src.env.game_env``; ``run_arena(..., home_placement=...)`` plays its
  games through ``GameEnv``.
- With ``home_placement == "random"``,
  ``compute_tactical_summary(obs)["enemy_home_candidates"]`` holds exactly the
  unvisited stars at Chebyshev distance >= 6 from our own Home Star, ordered by
  (distance to the nearest controlled star, star id), with no opposite-corner
  bias. Each entry keeps ``star_id``.
- With ``home_placement == "random"``, ``GreedyExpansionBot`` gives no
  preference to the opposite corner when choosing which star to scout.

Criterion 5 is a LOOK criterion and has no test. Criterion 6 is the supported
range. Criterion 7 is the gate itself.
"""

import dataclasses
import hashlib
import json

import pytest
from fastapi.testclient import TestClient

import game as game_cli
import src.env.game_env as game_env_module
from src.engine.map_generator import generate_map
from src.env import arena
from src.env.game_env import GameEnv
from src.env.observation import (
    ObservedStar,
    PlayerObservation,
    build_observation,
    observation_to_dict,
)
from src.players.bots import GreedyExpansionBot
from src.players.tactical import compute_tactical_summary
from src.server.main import app, sessions
from src.utils.constants import HOME_RU
from src.utils.distance import chebyshev_distance
from src.utils.serialization import load_game, save_game

SEEDS = range(1, 51)

# Digest of the maps for seeds 1..50 as generated before this bead.
CORNERS_DIGEST = "a23aa469148bd2f306fd8c80063fe0901066d78b0fa5fea5103da33740800f8d"


def map_digest(maps):
    payload = [
        (
            [
                (s.id, s.name, s.x, s.y, str(s.quadrant), s.base_ru, s.owner, s.npc_ships)
                for s in g.stars
            ],
            sorted(g.corner_assignments.items()),
            g.rng.get_state(),
        )
        for g in maps
    ]
    return hashlib.sha256(repr(payload).encode()).hexdigest()


def homes(game):
    by_id = {s.id: s for s in game.stars}
    return tuple(
        (by_id[game.players[p].home_star].x, by_id[game.players[p].home_star].y)
        for p in ("p1", "p2")
    )


def layout(game):
    return [(s.id, s.x, s.y, s.base_ru, s.owner) for s in game.stars]


# --- Criterion 1: corners is unchanged, invalid values raise ---


def test_criterion_1_default_maps_are_identical_to_before():
    assert map_digest([generate_map(seed) for seed in SEEDS]) == CORNERS_DIGEST


def test_criterion_1_explicit_corners_maps_are_identical_to_before():
    maps = [generate_map(seed, home_placement="corners") for seed in SEEDS]

    assert map_digest(maps) == CORNERS_DIGEST
    assert {g.home_placement for g in maps} == {"corners"}


def test_criterion_1_default_game_records_corners():
    assert generate_map(42).home_placement == "corners"


@pytest.mark.parametrize("value", ["edges", "Random", ""])
def test_criterion_1_invalid_home_placement_raises_value_error(value):
    with pytest.raises(ValueError):
        generate_map(42, home_placement=value)


# --- Criterion 2: random placement ---


def test_criterion_2_random_is_deterministic_per_seed():
    for seed in SEEDS:
        first = generate_map(seed, home_placement="random")
        second = generate_map(seed, home_placement="random")
        assert layout(first) == layout(second)
        assert first.rng is not None
        assert second.rng is not None
        assert first.rng.get_state() == second.rng.get_state()


@pytest.mark.parametrize("seed", SEEDS)
def test_criterion_2_random_map_is_legal_and_balanced(seed):
    game = generate_map(seed, home_placement="random")

    assert game.home_placement == "random"
    assert game.corner_assignments is None
    assert len(game.stars) == 18
    assert sorted(s.id for s in game.stars) == list("ABCDEFGHIJKLMNOPRS")
    assert len({(s.x, s.y) for s in game.stars}) == 18
    assert all(0 <= s.x < 12 and 0 <= s.y < 10 for s in game.stars)

    p1, p2 = homes(game)
    assert chebyshev_distance(*p1, *p2) >= 6

    by_id = {s.id: s for s in game.stars}
    for pid in ("p1", "p2"):
        home = by_id[game.players[pid].home_star]
        assert home.owner == pid
        assert home.base_ru == HOME_RU
        assert home.stationed_ships[pid] == HOME_RU
        assert game.players[pid].visited_stars == {home.id}

    npcs = [s for s in game.stars if s.owner is None]
    assert len(npcs) == 16
    assert all(s.npc_ships == s.base_ru for s in npcs)
    for x_low in (True, False):
        for y_low in (True, False):
            rus = sorted(s.base_ru for s in npcs if (s.x <= 5) == x_low and (s.y <= 4) == y_low)
            assert rus == [1, 2, 2, 3]


def test_criterion_2_random_homes_leave_the_corner_regions():
    def in_corner(cell):
        return min(chebyshev_distance(*cell, 0, 0), chebyshev_distance(*cell, 11, 9)) <= 3

    cells = [c for seed in SEEDS for c in homes(generate_map(seed, home_placement="random"))]

    assert not all(in_corner(c) for c in cells)


def test_criterion_2_random_uses_the_whole_board_down_to_distance_6():
    pairs = [homes(generate_map(seed, home_placement="random")) for seed in range(2000)]

    assert {p1 for p1, _ in pairs} == {(x, y) for x in range(12) for y in range(10)}
    assert min(chebyshev_distance(*p1, *p2) for p1, p2 in pairs) == 6


# --- Criterion 3: persistence, observation, AI ---


@pytest.mark.parametrize("placement", ["corners", "random"])
def test_criterion_3_home_placement_round_trips_through_save_and_load(placement, tmp_path):
    path = tmp_path / "game.json"
    save_game(generate_map(7, home_placement=placement), str(path))

    assert load_game(str(path)).home_placement == placement


def test_criterion_3_legacy_save_loads_as_corners(tmp_path):
    path = tmp_path / "legacy.json"
    save_game(generate_map(7), str(path))
    data = json.loads(path.read_text())
    data.pop("home_placement", None)
    path.write_text(json.dumps(data))

    assert load_game(str(path)).home_placement == "corners"


@pytest.mark.parametrize("placement", ["corners", "random"])
def test_criterion_3_observation_carries_home_placement(placement):
    game = generate_map(7, home_placement=placement)

    for pid in ("p1", "p2"):
        obs = build_observation(game, pid)
        assert obs.home_placement == placement
        assert observation_to_dict(obs)["home_placement"] == placement


def star(star_id, x, y, owner=None, ships=None, base_ru=None, is_home=False):
    visited = owner == "me"
    return ObservedStar(
        id=star_id,
        name=star_id,
        x=x,
        y=y,
        visited=visited,
        owner=owner,
        base_ru=base_ru,
        ships=ships,
        is_home=is_home,
    )


def observation(stars):
    return PlayerObservation(
        turn=10,
        player_id="p1",
        home_star="H",
        winner=None,
        stars=tuple(stars),
        fleets=(),
        combats_last_turn=[],
        rebellions_last_turn=[],
        hyperspace_losses_last_turn=[],
        order_errors=[],
    )


def candidate_ids(obs):
    return [c["star_id"] for c in compute_tactical_summary(obs)["enemy_home_candidates"]]


def random_obs(stars):
    return dataclasses.replace(observation(stars), home_placement="random")


def test_criterion_3_observation_defaults_to_corners():
    assert observation([]).home_placement == "corners"


def test_criterion_3_random_candidates_are_unvisited_stars_at_distance_6_or_more():
    stars = [
        star("H", 5, 4, owner="me", ships=4, base_ru=4, is_home=True),
        star("A", 10, 4),  # distance 5: too close to be a Home Star
        star("B", 11, 4),  # distance 6
        star("C", 5, 9),  # distance 5
        star("D", 11, 9),  # distance 6
    ]

    assert sorted(candidate_ids(random_obs(stars))) == ["B", "D"]


def test_criterion_3_random_candidates_are_not_biased_to_the_opposite_corner():
    stars = [
        star("H", 0, 0, owner="me", ships=4, base_ru=4, is_home=True),
        star("B", 7, 0),  # distance 7, far from (11, 9)
        star("C", 11, 9),  # distance 11, on the opposite corner
    ]

    assert candidate_ids(random_obs(stars)) == ["B", "C"]


def test_criterion_3_corners_candidates_still_rank_by_the_opposite_corner():
    stars = [
        star("H", 0, 0, owner="me", ships=4, base_ru=4, is_home=True),
        star("A", 3, 0),
        star("B", 7, 0),
        star("C", 11, 9),
    ]
    obs = dataclasses.replace(observation(stars), home_placement="corners")

    assert candidate_ids(obs) == ["C", "A", "B"]


def scouting_stars():
    # Only the outpost can spare one probe (5 ships). B and A are both 4 from it
    # and 10 from Home; only A is next to the opposite corner.
    return [
        star("H", 0, 0, owner="me", ships=4, base_ru=4, is_home=True),
        star("O", 6, 4, owner="me", ships=7, base_ru=2),
        star("B", 10, 1),
        star("A", 10, 8),
    ]


def test_criterion_3_corners_bot_still_scouts_toward_the_opposite_corner():
    obs = dataclasses.replace(observation(scouting_stars()), home_placement="corners")

    orders = GreedyExpansionBot().get_orders(obs)

    assert [(o.from_star, o.to_star, o.ships) for o in orders] == [("O", "A", 5)]


def test_criterion_3_random_bot_does_not_scout_toward_the_opposite_corner():
    orders = GreedyExpansionBot().get_orders(random_obs(scouting_stars()))

    assert [(o.from_star, o.to_star, o.ships) for o in orders] == [("O", "B", 5)]


# --- Criterion 4: GameEnv, arena, game.py, HTTP API ---


@pytest.fixture
def generated(monkeypatch):
    """Record every game GameEnv generates."""
    games = []

    def spy(*args, **kwargs):
        games.append(generate_map(*args, **kwargs))
        return games[-1]

    monkeypatch.setattr(game_env_module, "generate_map", spy)
    return games


def test_criterion_4_game_env_defaults_to_corners():
    env = GameEnv()
    env.reset(seed=7)

    assert env.game.home_placement == "corners"
    assert homes(env.game) == homes(generate_map(7))


def test_criterion_4_game_env_random_placement():
    env = GameEnv(home_placement="random")
    obs, _ = env.reset(seed=7)

    assert env.game.home_placement == "random"
    assert homes(env.game) == homes(generate_map(7, home_placement="random"))
    assert obs["p1"].home_placement == "random"


@pytest.mark.parametrize(
    ("kwargs", "expected"), [({}, "corners"), ({"home_placement": "random"}, "random")]
)
def test_criterion_4_run_arena_home_placement(kwargs, expected, generated):
    arena.run_arena("bot:passive", "bot:passive", seeds=[3], max_turns=1, **kwargs)

    assert [g.home_placement for g in generated] == [expected, expected]


@pytest.mark.parametrize(
    ("flags", "expected"), [([], "corners"), (["--home-placement", "random"], "random")]
)
def test_criterion_4_arena_cli_home_placement(flags, expected, generated):
    argv = ["--a", "bot:passive", "--b", "bot:passive", "--num-seeds", "1", "--max-turns", "1"]

    assert arena.main(argv + flags) == 0
    assert [g.home_placement for g in generated] == [expected, expected]


def test_criterion_4_arena_cli_rejects_invalid_home_placement(capsys):
    with pytest.raises(SystemExit) as exit_info:
        arena.main(["--a", "bot:passive", "--b", "bot:passive", "--home-placement", "edges"])

    assert exit_info.value.code == 2
    stderr = capsys.readouterr().err
    assert "--home-placement" in stderr
    assert "invalid choice" in stderr


@pytest.fixture
def started(monkeypatch):
    """Stub the turn loop and collect every orchestrator that main() starts."""
    runners = []

    def fake_run(self):
        runners.append(self)
        return self.game

    monkeypatch.setattr(game_cli.GameOrchestrator, "run", fake_run)
    return runners


@pytest.mark.parametrize(
    ("flags", "expected"), [([], "corners"), (["--home-placement", "random"], "random")]
)
def test_criterion_4_game_py_home_placement(flags, expected, monkeypatch, started):
    monkeypatch.setattr("sys.argv", ["game.py", "--seed", "7", *flags])

    game_cli.main()

    (runner,) = started
    assert runner.game.home_placement == expected
    assert homes(runner.game) == homes(generate_map(7, home_placement=expected))


def test_criterion_4_game_py_rejects_invalid_home_placement(monkeypatch, capsys, started):
    monkeypatch.setattr("sys.argv", ["game.py", "--home-placement", "edges"])

    with pytest.raises(SystemExit) as exit_info:
        game_cli.main()

    assert exit_info.value.code == 2
    assert "invalid choice" in capsys.readouterr().err
    assert started == []


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client
    sessions.sessions.clear()


@pytest.mark.parametrize("opponent", ["human", "bot:passive"])
@pytest.mark.parametrize(
    ("body", "expected"), [({}, "corners"), ({"home_placement": "random"}, "random")]
)
def test_criterion_4_post_games_home_placement(client, body, expected, opponent):
    response = client.post("/api/games", json={"seed": 7, "opponent": opponent, **body})

    assert response.status_code == 200, response.text
    session = sessions.get(response.json()["game_id"])
    assert session is not None
    game = session.game
    assert game.home_placement == expected
    assert homes(game) == homes(generate_map(7, home_placement=expected))


def test_criterion_4_post_games_without_a_body_defaults_to_corners(client):
    response = client.post("/api/games")

    assert response.status_code == 200, response.text
    session = sessions.get(response.json()["game_id"])
    assert session is not None
    assert session.game.home_placement == "corners"


def test_criterion_4_post_games_rejects_invalid_home_placement(client):
    response = client.post("/api/games", json={"seed": 7, "home_placement": "edges"})

    assert response.status_code == 422
    assert sessions.sessions == {}
