"""scon-50e: random home placement is symmetric between P1 and P2."""

from statistics import mean

from src.engine.map_generator import generate_map
from src.utils.distance import chebyshev_distance

SEEDS = range(2000)


def _stats():
    d_center = {"p1": [], "p2": []}
    d_npc = {"p1": [], "p2": []}
    for seed in SEEDS:
        game = generate_map(seed, home_placement="random")
        by_id = {s.id: s for s in game.stars}
        home_ids = {game.players[p].home_star for p in ("p1", "p2")}
        npcs = [s for s in game.stars if s.id not in home_ids]
        for p in ("p1", "p2"):
            h = by_id[game.players[p].home_star]
            d_center[p].append(max(abs(h.x - 5.5), abs(h.y - 4.5)))
            d_npc[p].append(mean(chebyshev_distance(h.x, h.y, n.x, n.y) for n in npcs))
    return d_center, d_npc


def test_p1_and_p2_are_symmetric_in_centrality_and_npc_distance():
    d_center, d_npc = _stats()
    assert abs(mean(d_center["p1"]) - mean(d_center["p2"])) < 0.15
    assert abs(mean(d_npc["p1"]) - mean(d_npc["p2"])) < 0.15
