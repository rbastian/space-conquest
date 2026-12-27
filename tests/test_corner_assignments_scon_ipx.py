"""Tests for scon-ipx: save_game/load_game must keep Game.corner_assignments.

Interface assumed by these tests:
- Existing API only: generate_map(seed, home_placement=...), save_game(game, abs_path),
  load_game(abs_path). Loaded corner_assignments must equal the original exactly,
  i.e. dict of seat -> tuple[int, int] (tuples, not JSON lists).
"""

import pytest

from src.engine.map_generator import generate_map
from src.utils.serialization import load_game, save_game


def _roundtrip(game, tmp_path):
    path = str(tmp_path / "x.json")
    save_game(game, path)
    return load_game(path)


# Criteria 1/2: the minimal case from the bead.
def test_criterion1_corner_assignments_survive_save_load_seed_1(tmp_path):
    g = generate_map(1, home_placement="corners")
    assert g.corner_assignments is not None
    loaded = _roundtrip(g, tmp_path)
    assert loaded.corner_assignments == g.corner_assignments


@pytest.mark.parametrize("seed", [0, 1, 2, 3, 7, 42, 123])
def test_criterion1_corner_assignments_equal_and_tuples(tmp_path, seed):
    g = generate_map(seed, home_placement="corners")
    loaded = _roundtrip(g, tmp_path)
    assert loaded.corner_assignments == g.corner_assignments
    assert all(isinstance(v, tuple) for v in loaded.corner_assignments.values())


def test_criterion1_both_corner_orders_covered(tmp_path):
    seen = set()
    for s in range(20):
        assignments = generate_map(s, "corners").corner_assignments
        assert assignments is not None
        seen.add(tuple(sorted(assignments.items())))
    assert len(seen) == 2  # both assignments occur, and each must roundtrip
    for s in range(20):
        g = generate_map(s, "corners")
        assert _roundtrip(g, tmp_path).corner_assignments == g.corner_assignments


def test_criterion1_random_placement_stays_none(tmp_path):
    g = generate_map(1, home_placement="random")
    assert g.corner_assignments is None
    assert _roundtrip(g, tmp_path).corner_assignments is None
