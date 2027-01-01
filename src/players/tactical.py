"""Fog-legal tactical analyzer operating strictly on PlayerObservation."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from ..engine.seats import board_size
from ..env.observation import ObservedStar, PlayerObservation
from ..utils.constants import (
    GRID_X,
    GRID_Y,
    RANDOM_HOME_MIN_DISTANCE,
    calculate_hyperspace_cumulative_risk,
)
from ..utils.distance import chebyshev_distance

RISKY_HOP_THRESHOLD = 0.35


@dataclass(frozen=True)
class RouteInfo:
    """Hyperspace survival excludes combat at uncontrolled waypoints."""

    hops: list[str]
    total_turns: int
    survival_prob: float
    combat_waypoints: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class CombatSimResult:
    """Deterministic Space Conquest combat resolution summary."""

    winner: str | None
    attacker_losses: int
    defender_losses: int
    attacker_survivors: int
    defender_survivors: int


@dataclass(frozen=True)
class _RouteState:
    survival_prob: float
    non_controlled: int
    unvisited: int
    total_turns: int
    hops: tuple[str, ...]


def star_distance(a: ObservedStar, b: ObservedStar) -> int:
    """Return Chebyshev distance in parsecs/turns between two observed stars."""
    return chebyshev_distance(a.x, a.y, b.x, b.y)


def leg_survival_prob(dist: int) -> float:
    """Return fleet survival probability across a single jump of `dist` parsecs."""
    return 1.0 - calculate_hyperspace_cumulative_risk(dist)


def _state_rank(state: _RouteState) -> tuple[float, int, int, int, int]:
    return (
        round(state.survival_prob, 12),
        -state.non_controlled,
        -state.unvisited,
        -state.total_turns,
        -len(state.hops),
    )


def _is_better_route(candidate: _RouteState, incumbent: _RouteState) -> bool:
    cand_rank = _state_rank(candidate)
    inc_rank = _state_rank(incumbent)
    if cand_rank != inc_rank:
        return cand_rank > inc_rank
    return candidate.hops < incumbent.hops


def find_safest_route(
    obs: PlayerObservation,
    origin_id: str,
    dest_id: str,
    max_hops: int = 3,
) -> RouteInfo:
    """Find the highest-survival path from `origin_id` to `dest_id` using up to `max_hops` waypoints.

    Compares the direct jump against 1..`max_hops` intermediate waypoint paths through
    stars in `obs.stars`, preferring controlled waypoints (and then visited waypoints)
    on equal survival probability.
    """
    stars_by_id = {star.id: star for star in obs.stars}
    if origin_id not in stars_by_id:
        raise ValueError(f"Unknown origin star ID: {origin_id}")
    if dest_id not in stars_by_id:
        raise ValueError(f"Unknown destination star ID: {dest_id}")
    if max_hops < 0:
        raise ValueError(f"max_hops must be non-negative, got {max_hops}")

    if origin_id == dest_id:
        return RouteInfo(hops=[], total_turns=0, survival_prob=1.0)

    max_legs = max_hops + 1
    initial = _RouteState(
        survival_prob=1.0,
        non_controlled=0,
        unvisited=0,
        total_turns=0,
        hops=(),
    )
    frontier: dict[str, _RouteState] = {origin_id: initial}
    best_seen: dict[str, _RouteState] = {origin_id: initial}
    best_to_dest: _RouteState | None = None

    for leg in range(1, max_legs + 1):
        next_frontier: dict[str, _RouteState] = {}
        for u_id, state in frontier.items():
            if u_id == dest_id:
                continue
            u_star = stars_by_id[u_id]
            for v_star in obs.stars:
                v_id = v_star.id
                if v_id == u_id or v_id == origin_id or v_id in state.hops:
                    continue
                if leg == max_legs and v_id != dest_id:
                    continue

                dist = star_distance(u_star, v_star)
                new_survival = state.survival_prob * leg_survival_prob(dist)
                if v_id == dest_id:
                    new_non_controlled = state.non_controlled
                    new_unvisited = state.unvisited
                else:
                    new_non_controlled = state.non_controlled + (0 if v_star.owner == "me" else 1)
                    new_unvisited = state.unvisited + (0 if v_star.visited else 1)

                candidate = _RouteState(
                    survival_prob=new_survival,
                    non_controlled=new_non_controlled,
                    unvisited=new_unvisited,
                    total_turns=state.total_turns + dist,
                    hops=(*state.hops, v_id),
                )

                if v_id == dest_id:
                    if best_to_dest is None or _is_better_route(candidate, best_to_dest):
                        best_to_dest = candidate
                else:
                    incumbent = best_seen.get(v_id)
                    if incumbent is None or _is_better_route(candidate, incumbent):
                        best_seen[v_id] = candidate
                        next_frontier[v_id] = candidate

        frontier = next_frontier
        if not frontier:
            break

    assert best_to_dest is not None
    return RouteInfo(
        hops=list(best_to_dest.hops),
        total_turns=best_to_dest.total_turns,
        survival_prob=best_to_dest.survival_prob,
        combat_waypoints=[hop for hop in best_to_dest.hops[:-1] if stars_by_id[hop].owner != "me"],
    )


def simulate_combat(
    attacker_ships: int,
    defender_ships: int,
    defender_is_npc: bool = False,
) -> CombatSimResult:
    """Simulate Space Conquest combat between `attacker_ships` and `defender_ships`."""
    _ = defender_is_npc
    if attacker_ships > defender_ships:
        attacker_losses = math.ceil(defender_ships / 2)
        return CombatSimResult(
            winner="attacker",
            attacker_losses=attacker_losses,
            defender_losses=defender_ships,
            attacker_survivors=attacker_ships - attacker_losses,
            defender_survivors=0,
        )
    if defender_ships > attacker_ships:
        defender_losses = math.ceil(attacker_ships / 2)
        return CombatSimResult(
            winner="defender",
            attacker_losses=attacker_ships,
            defender_losses=defender_losses,
            attacker_survivors=0,
            defender_survivors=defender_ships - defender_losses,
        )
    return CombatSimResult(
        winner=None,
        attacker_losses=attacker_ships,
        defender_losses=defender_ships,
        attacker_survivors=0,
        defender_survivors=0,
    )


def _infer_opposite_corner(
    obs: PlayerObservation,
    stars_by_id: dict[str, ObservedStar],
) -> tuple[int, int]:
    corner_a = (0, 0)
    corner_b = (GRID_X - 1, GRID_Y - 1)
    home = stars_by_id.get(obs.home_star)
    if home is None:
        home = next((s for s in obs.stars if s.owner == "me" and s.is_home), None)
    if home is None:
        return corner_b
    dist_a = chebyshev_distance(home.x, home.y, *corner_a)
    dist_b = chebyshev_distance(home.x, home.y, *corner_b)
    return corner_b if dist_a <= dist_b else corner_a


def _unclaimed_corners(obs: PlayerObservation) -> set[tuple[int, int]]:
    width, height, _ = board_size(len(obs.seats))
    corners = [(x, y) for x in (0, width - 1) for y in (0, height - 1)]
    # A discovered home still accounts for its corner even if it turned neutral.
    claimed = {
        min(corners, key=lambda c: chebyshev_distance(star.x, star.y, *c))
        for star in obs.stars
        if star.id == obs.home_star or (star.visited and star.is_home)
    }
    return set(corners) - claimed


def _nearest_anchor_distance(
    target: ObservedStar,
    anchors: list[ObservedStar],
) -> tuple[int, str | None]:
    if not anchors:
        return 1, None
    nearest = min(anchors, key=lambda anchor: (star_distance(anchor, target), anchor.id))
    return star_distance(nearest, target), nearest.id


def compute_tactical_summary(obs: PlayerObservation) -> dict[str, Any]:
    """Compute a fog-legal, JSON-serializable tactical summary from `obs`."""
    stars_by_id = {star.id: star for star in obs.stars}
    my_stars = sorted((s for s in obs.stars if s.owner == "me"), key=lambda s: s.id)
    home_anchor = stars_by_id.get(obs.home_star)
    anchors = my_stars if my_stars else ([home_anchor] if home_anchor is not None else [])

    fleets_by_dest: dict[str, list[dict[str, int]]] = {}
    for fleet in sorted(obs.fleets, key=lambda f: (f.eta, f.id)):
        fleets_by_dest.setdefault(fleet.dest, []).append(
            {
                "ships": fleet.ships,
                "eta_turn": fleet.eta,
                "turns_away": fleet.dist_remaining,
            }
        )

    controlled_stars: list[dict[str, Any]] = []
    for star in my_stars:
        ships = star.ships or 0
        base_ru = star.base_ru or 0
        min_garrison = 0 if star.is_home else base_ru
        surplus = max(0, ships - min_garrison)
        controlled_stars.append(
            {
                "star_id": star.id,
                "ships": ships,
                "base_ru": base_ru,
                "rebellion_min_garrison": min_garrison,
                "safe_exportable_surplus": surplus,
                "incoming_own_fleets": fleets_by_dest.get(star.id, []),
            }
        )

    multiplayer = len(obs.seats) > 2
    enemy_stars_raw = [s for s in obs.stars if s.visited and s.owner == "opponent"]
    enemy_stars: list[dict[str, Any]] = []
    for star in sorted(
        enemy_stars_raw,
        key=lambda s: (not s.is_home, _nearest_anchor_distance(s, anchors)[0], s.id),
    ):
        dist, nearest_id = _nearest_anchor_distance(star, anchors)
        enemy_stars.append(
            {
                "star_id": star.id,
                "x": star.x,
                "y": star.y,
                "base_ru": star.base_ru,
                "is_home": star.is_home,
                "distance": dist,
                "nearest_controlled_star": nearest_id,
            }
        )
        if multiplayer:
            enemy_stars[-1]["owner_seat"] = star.owner_seat

    if multiplayer:
        enemy_homes = [
            {"star_id": enemy["star_id"], "owner_seat": enemy["owner_seat"]}
            for enemy in enemy_stars
            if enemy["is_home"] and enemy["owner_seat"] not in obs.eliminated
        ]
        home_fields = {"enemy_homes": enemy_homes}
    else:
        discovered_enemy_home = next(
            (
                s.id
                for s in obs.stars
                if s.visited and s.is_home and s.owner != "me" and s.id != obs.home_star
            ),
            None,
        )
        home_fields = {"enemy_home": discovered_enemy_home}

    npc_raw = [s for s in obs.stars if s.visited and s.owner == "npc"]
    npc_scored: list[tuple[float, int, int, str, dict[str, Any]]] = []
    for star in npc_raw:
        dist, nearest_id = _nearest_anchor_distance(star, anchors)
        ru = star.base_ru or 0
        ratio = ru / max(1, dist)
        npc_scored.append(
            (
                -ratio,
                dist,
                -ru,
                star.id,
                {
                    "star_id": star.id,
                    "x": star.x,
                    "y": star.y,
                    "base_ru": ru,
                    "distance": dist,
                    "nearest_controlled_star": nearest_id,
                    "ru_per_dist": round(ratio, 4),
                },
            )
        )
    npc_scored.sort(key=lambda item: item[:4])
    npc_targets = [item[4] for item in npc_scored]

    unvisited = [s for s in obs.stars if not s.visited]

    expansion_scored: list[tuple[int, str, dict[str, Any]]] = []
    for star in unvisited:
        dist, nearest_id = _nearest_anchor_distance(star, anchors)
        expansion_scored.append(
            (
                dist,
                star.id,
                {
                    "star_id": star.id,
                    "x": star.x,
                    "y": star.y,
                    "distance": dist,
                    "nearest_controlled_star": nearest_id,
                },
            )
        )
    expansion_scored.sort(key=lambda item: item[:2])
    expansion_candidates = [item[2] for item in expansion_scored]

    corners = set()
    if obs.home_placement == "corners":
        corners = (
            _unclaimed_corners(obs) if multiplayer else {_infer_opposite_corner(obs, stars_by_id)}
        )
    corner_key = "corner_distance" if multiplayer else "opposite_corner_distance"
    home_cand_scored: list[tuple[int, int, str, dict[str, Any]]] = []
    for star in unvisited:
        if obs.home_placement == "random":
            if home_anchor is None or star_distance(home_anchor, star) < RANDOM_HOME_MIN_DISTANCE:
                continue
        corner_dist = min(
            (chebyshev_distance(star.x, star.y, *corner) for corner in corners), default=None
        )
        dist, nearest_id = _nearest_anchor_distance(star, anchors)
        home_cand_scored.append(
            (
                corner_dist or 0,
                dist,
                star.id,
                {
                    "star_id": star.id,
                    "x": star.x,
                    "y": star.y,
                    corner_key: corner_dist,
                    "distance": dist,
                    "nearest_controlled_star": nearest_id,
                },
            )
        )
    home_cand_scored.sort(key=lambda item: item[:3])
    enemy_home_candidates = [item[3] for item in home_cand_scored]

    return {
        "controlled_stars": controlled_stars,
        **home_fields,
        "enemy_stars": enemy_stars,
        "npc_targets": npc_targets,
        "expansion_candidates": expansion_candidates,
        "enemy_home_candidates": enemy_home_candidates,
    }


def is_hard_order_error(message: str) -> bool:
    """Return True if a validation finding is a hard legality error requiring revision."""
    return message.startswith("ERROR:")


def validate_candidate_orders(
    obs: PlayerObservation,
    orders: list[dict[str, Any]],
) -> list[str]:
    """Validate candidate movement order dicts and return actionable errors and warnings."""
    stars_by_id = {star.id: star for star in obs.stars}
    issues: list[str] = []
    committed_by_origin: dict[str, int] = {}

    for idx, order in enumerate(orders):
        if not isinstance(order, dict):
            issues.append(f"ERROR: Order at index {idx} must be an object.")
            continue

        from_star = order.get("from_star")
        to_star = order.get("to_star")
        ships = order.get("ships")

        if not isinstance(from_star, str) or not from_star:
            issues.append(f"ERROR: Order at index {idx} has invalid from_star {from_star!r}.")
            continue
        if not isinstance(to_star, str) or not to_star:
            issues.append(
                f"ERROR: Order from {from_star} has invalid destination star {to_star!r}."
            )
            continue

        origin = stars_by_id.get(from_star)
        dest = stars_by_id.get(to_star)
        if origin is None:
            issues.append(f"ERROR: Unknown origin star {from_star}.")
        if dest is None:
            issues.append(f"ERROR: Unknown destination star {to_star}.")
        if origin is None or dest is None:
            continue

        if origin.owner != "me":
            issues.append(
                f"ERROR: Origin star {from_star} is not controlled by you (owner={origin.owner!r})."
            )
            continue

        if from_star == to_star:
            issues.append(
                f"ERROR: Order from {from_star} to {to_star} cannot target its own origin star."
            )
            continue

        if isinstance(ships, bool) or not isinstance(ships, int) or ships <= 0:
            issues.append(
                f"ERROR: Order from {from_star} to {to_star} has invalid ships={ships!r} (must be a positive integer)."
            )
            continue

        committed_by_origin[from_star] = committed_by_origin.get(from_star, 0) + ships

        dist = star_distance(origin, dest)
        risk = calculate_hyperspace_cumulative_risk(dist)
        if risk > RISKY_HOP_THRESHOLD:
            safest = find_safest_route(obs, from_star, to_star)
            if len(safest.hops) > 1 and safest.survival_prob > leg_survival_prob(dist) + 1e-9:
                route_str = " -> ".join([from_star, *safest.hops])
                issues.append(
                    f"WARNING: Direct jump from {from_star} to {to_star} (distance {dist}) has "
                    f"{risk:.0%} hyperspace loss risk (>35%); safer waypoint route {route_str} "
                    f"achieves {safest.survival_prob:.0%} survival."
                )

    for from_star, total_sent in committed_by_origin.items():
        origin = stars_by_id[from_star]
        avail = origin.ships or 0
        base_ru = origin.base_ru or 0
        if total_sent > avail:
            issues.append(
                f"ERROR: Over-committed origin star {from_star}: ordered {total_sent} ships, "
                f"only {avail} available."
            )
        elif not origin.is_home and avail - total_sent < base_ru:
            remaining = avail - total_sent
            issues.append(
                f"WARNING: Orders from {from_star} leave {remaining} ships, below "
                f"base_ru={base_ru} rebellion threshold (50% rebellion risk)."
            )

    return issues
