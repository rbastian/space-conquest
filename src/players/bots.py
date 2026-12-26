"""Fog-legal scripted baseline bots operating strictly on PlayerObservation."""

from __future__ import annotations

import heapq
import math

from ..env.observation import ObservedStar, PlayerObservation
from ..models.order import Order
from ..utils.constants import (
    GRID_X,
    GRID_Y,
    HOME_RU,
    NPC_RU_RANGE,
    RANDOM_HOME_MIN_DISTANCE,
    calculate_hyperspace_cumulative_risk,
)
from ..utils.distance import chebyshev_distance

MAX_SAFE_HOP = 4


class PassiveBot:
    """Baseline controller that never issues movement orders."""

    def get_orders(self, obs: PlayerObservation) -> list[Order]:
        """Return no orders for the turn."""
        _ = obs
        return []


class GreedyExpansionBot:
    """Greedy fog-legal bot that expands via low-risk hops, stages, and strikes."""

    def __init__(self, seed: int = 0) -> None:
        self.seed: int = seed
        self._last_turn: int = -1
        # Maps star_id -> (observed_turn, estimated_ships_after_turn_production, owner)
        self._known_garrison: dict[str, tuple[int, int, str]] = {}

    def get_orders(self, obs: PlayerObservation) -> list[Order]:
        """Compute fog-legal orders from `obs` without ever over-committing."""
        if obs.winner is not None:
            return []

        stars_by_id = {star.id: star for star in obs.stars}
        self._sync_memory(obs, stars_by_id)

        my_stars = [star for star in obs.stars if star.owner == "me"]
        if not my_stars:
            return []

        surplus = self._compute_surplus(obs, my_stars)
        inbound: dict[str, int] = {}
        for fleet in obs.fleets:
            inbound[fleet.dest] = inbound.get(fleet.dest, 0) + fleet.ships

        orders: list[Order] = []

        def emit(origin_id: str, target_id: str, ships: int) -> None:
            count = int(ships)
            if count <= 0 or origin_id == target_id:
                return
            if count > surplus.get(origin_id, 0):
                return
            surplus[origin_id] -= count
            inbound[target_id] = inbound.get(target_id, 0) + count
            orders.append(Order(from_star=origin_id, to_star=target_id, ships=count))

        if obs.home_placement == "random":
            home = stars_by_id[obs.home_star]
            candidates = {
                s.id
                for s in obs.stars
                if not s.visited
                and chebyshev_distance(home.x, home.y, s.x, s.y) >= RANDOM_HOME_MIN_DISTANCE
            }
            # Equal priority for all legal homes. Other stars get no scouting bonus.
            home_rank = {s.id: 0 if s.id in candidates else GRID_X for s in obs.stars}
            scout_homes = True
        else:
            my_corner, opp_corner = self._infer_corners(obs, stars_by_id)
            scout_homes = all(
                star.visited for star in obs.stars if self._in_my_half(star, my_corner, opp_corner)
            )
            home_rank = {s.id: chebyshev_distance(s.x, s.y, *opp_corner) for s in obs.stars}
            candidates = {s.id for s in obs.stars if not s.visited}

        enemy_home = next(
            (s for s in obs.stars if s.visited and s.owner == "opponent" and s.is_home),
            None,
        )

        staging_star: ObservedStar | None = None
        min_enemy_home_dist = 999

        # 1. Check for a decisive strike against a known opponent home star.
        if enemy_home is not None:
            min_enemy_home_dist = min(
                chebyshev_distance(s.x, s.y, enemy_home.x, enemy_home.y) for s in my_stars
            )
            staging_candidates = sorted(
                (
                    s
                    for s in my_stars
                    if chebyshev_distance(s.x, s.y, enemy_home.x, enemy_home.y)
                    == min_enemy_home_dist
                ),
                key=lambda s: s.id,
            )
            staging_star = staging_candidates[0]

            has_closer_stepping_stone = (
                min_enemy_home_dist > MAX_SAFE_HOP
                and obs.turn < 125
                and any(
                    other.owner != "me"
                    and chebyshev_distance(staging_star.x, staging_star.y, other.x, other.y)
                    <= MAX_SAFE_HOP
                    and chebyshev_distance(other.x, other.y, enemy_home.x, enemy_home.y)
                    < min_enemy_home_dist
                    for other in obs.stars
                )
            )

            required_ships = self._estimate_enemy_home_requirement(
                obs, enemy_home, min_enemy_home_dist
            )
            ready_ships = sum(surplus[s.id] for s in staging_candidates)
            endgame_rush = obs.turn + min_enemy_home_dist >= 138 and ready_ships > 0

            if (not has_closer_stepping_stone and ready_ships >= required_ships) or endgame_rush:
                for cand in staging_candidates:
                    avail = surplus[cand.id]
                    if avail <= 0:
                        continue
                    if avail >= 2 * required_ships and min_enemy_home_dist >= 2:
                        half = avail // 2
                        emit(cand.id, enemy_home.id, half)
                        emit(cand.id, enemy_home.id, avail - half)
                    else:
                        emit(cand.id, enemy_home.id, avail)

        # 2. Probe likely enemy homes while the enemy home is hidden.
        if enemy_home is None and scout_homes:
            scout_targets = sorted(
                (s for s in obs.stars if s.id in candidates and inbound.get(s.id, 0) == 0),
                key=lambda s: (
                    home_rank[s.id],
                    min(chebyshev_distance(m.x, m.y, s.x, s.y) for m in my_stars),
                    s.id if obs.home_placement == "corners" else "",
                ),
            )
            probe_min = NPC_RU_RANGE[1] + 1  # 4 ships
            probe_ideal = NPC_RU_RANGE[1] + 2  # 5 ships
            for target in scout_targets[:2]:
                low_risk_origins = [
                    m
                    for m in my_stars
                    if surplus[m.id] >= probe_min
                    and chebyshev_distance(m.x, m.y, target.x, target.y) <= MAX_SAFE_HOP
                ]
                if low_risk_origins:
                    origin = min(
                        low_risk_origins,
                        key=lambda m: (
                            chebyshev_distance(m.x, m.y, target.x, target.y),
                            m.id,
                        ),
                    )
                    emit(origin.id, target.id, min(probe_ideal, surplus[origin.id]))

        # 3. Greedy expansion into unvisited, unowned, and known NPC stars.
        self._assign_expansion_orders(
            obs=obs,
            my_stars=my_stars,
            surplus=surplus,
            inbound=inbound,
            emit=emit,
            enemy_home=enemy_home,
            staging_star=staging_star,
            min_enemy_home_dist=min_enemy_home_dist,
            scout_homes=scout_homes,
            home_rank=home_rank,
        )

        # 4. Capture nearby non-home opponent stars when surplus comfortably suffices.
        opp_non_home = sorted(
            (s for s in obs.stars if s.visited and s.owner == "opponent" and not s.is_home),
            key=lambda s: (
                chebyshev_distance(s.x, s.y, enemy_home.x, enemy_home.y)
                if enemy_home is not None
                else home_rank[s.id],
                s.id,
            ),
        )
        for target in opp_non_home:
            est_def = self._estimate_non_home_opponent_ships(obs, target)
            candidate_origins = [
                m
                for m in my_stars
                if chebyshev_distance(m.x, m.y, target.x, target.y) <= MAX_SAFE_HOP
            ]
            candidate_origins.sort(
                key=lambda m: (chebyshev_distance(m.x, m.y, target.x, target.y), m.id)
            )
            for origin in candidate_origins:
                if (
                    enemy_home is not None
                    and staging_star is not None
                    and origin.id == staging_star.id
                    and min_enemy_home_dist <= MAX_SAFE_HOP
                    and chebyshev_distance(target.x, target.y, enemy_home.x, enemy_home.y)
                    >= min_enemy_home_dist
                ):
                    continue
                dist = chebyshev_distance(origin.x, origin.y, target.x, target.y)
                ru = target.base_ru or 2
                needed = est_def + ru * dist + ru + 3
                if inbound.get(target.id, 0) >= needed:
                    break
                if surplus[origin.id] >= needed:
                    emit(origin.id, target.id, min(surplus[origin.id], needed + 2))
                    break

        # 5. Route remaining surplus forward through controlled waypoint hops.
        if len(my_stars) > 1:
            goal_star = self._choose_staging_goal(
                obs=obs,
                my_stars=my_stars,
                inbound=inbound,
                enemy_home=enemy_home,
                staging_star=staging_star,
                opp_non_home=opp_non_home,
                scout_homes=scout_homes,
                home_rank=home_rank,
            )
            if goal_star is not None:
                next_hop = self._compute_waypoint_next_hops(my_stars, goal_star)
                for star in sorted(my_stars, key=lambda s: s.id):
                    if star.id == goal_star.id or surplus[star.id] < 2:
                        continue
                    hop_id = next_hop.get(star.id)
                    if hop_id is not None:
                        emit(star.id, hop_id, surplus[star.id])

        return orders

    def _sync_memory(self, obs: PlayerObservation, stars_by_id: dict[str, ObservedStar]) -> None:
        """Update fog-legal enemy garrison estimates strictly from `obs`."""
        if obs.turn <= self._last_turn:
            self._known_garrison.clear()
        self._last_turn = obs.turn

        stale = [
            star_id
            for star_id, (_, _, owner) in self._known_garrison.items()
            if star_id not in stars_by_id
            or stars_by_id[star_id].owner == "me"
            or (owner == "opponent" and stars_by_id[star_id].owner == "npc")
            or (stars_by_id[star_id].visited and stars_by_id[star_id].owner is None)
        ]
        for star_id in stale:
            del self._known_garrison[star_id]

        for combat in obs.combats_last_turn:
            star_id = combat.get("star_id")
            if not isinstance(star_id, str) or star_id not in stars_by_id:
                continue
            star = stars_by_id[star_id]
            if star.owner == "me":
                continue
            winner = combat.get("winner")
            if winner == "defender":
                survivors = int(combat.get("defender_survivors", 0))
            elif winner == "attacker":
                survivors = int(combat.get("attacker_survivors", 0))
            else:
                survivors = 0

            if star.owner == "opponent":
                prod = HOME_RU if star.is_home else (star.base_ru or 0)
                self._known_garrison[star_id] = (obs.turn, survivors + prod, star.owner)
            elif star.owner == "npc":
                self._known_garrison[star_id] = (obs.turn, survivors, star.owner)

    @staticmethod
    def _compute_surplus(obs: PlayerObservation, my_stars: list[ObservedStar]) -> dict[str, int]:
        """Compute exportable ship surplus at each controlled star."""
        opponent_stars = [s for s in obs.stars if s.visited and s.owner == "opponent"]
        surplus: dict[str, int] = {}
        for star in my_stars:
            ships = star.ships or 0
            base_ru = star.base_ru or 0
            if not (star.is_home and star.id == obs.home_star):
                # Non-home controlled stars keep >= base_ru ships (0% rebellion).
                surplus[star.id] = max(0, ships - base_ru)
            else:
                if len(my_stars) <= 1:
                    reserve = 0
                elif any(
                    chebyshev_distance(star.x, star.y, opp.x, opp.y) <= 5 for opp in opponent_stars
                ):
                    reserve = min(ships, 8)
                else:
                    reserve = min(ships, HOME_RU)
                surplus[star.id] = max(0, ships - reserve)
        return surplus

    @staticmethod
    def _infer_corners(
        obs: PlayerObservation, stars_by_id: dict[str, ObservedStar]
    ) -> tuple[tuple[int, int], tuple[int, int]]:
        """Infer our home corner and the opposite corner ((0,0) vs (11,9))."""
        corner_a = (0, 0)
        corner_b = (GRID_X - 1, GRID_Y - 1)
        home = stars_by_id.get(obs.home_star)
        if home is None:
            return corner_a, corner_b
        dist_a = chebyshev_distance(home.x, home.y, *corner_a)
        dist_b = chebyshev_distance(home.x, home.y, *corner_b)
        if dist_a <= dist_b:
            return corner_a, corner_b
        return corner_b, corner_a

    @staticmethod
    def _in_my_half(
        star: ObservedStar,
        my_corner: tuple[int, int],
        opp_corner: tuple[int, int],
    ) -> bool:
        d_mine = abs(star.x - my_corner[0]) + abs(star.y - my_corner[1])
        d_opp = abs(star.x - opp_corner[0]) + abs(star.y - opp_corner[1])
        return d_mine <= d_opp

    def _estimate_enemy_home_requirement(
        self, obs: PlayerObservation, enemy_home: ObservedStar, travel_dist: int
    ) -> int:
        if enemy_home.id in self._known_garrison:
            seen_turn, seen_ships, _ = self._known_garrison[enemy_home.id]
            elapsed = max(0, obs.turn - seen_turn) + travel_dist
            est_defenders = seen_ships + HOME_RU * elapsed
            return int(est_defenders * 1.15) + 8
        est_defenders = HOME_RU + 3 * obs.turn + HOME_RU * travel_dist
        return est_defenders + 4

    def _estimate_non_home_opponent_ships(
        self, obs: PlayerObservation, target: ObservedStar
    ) -> int:
        ru = target.base_ru or 2
        if target.id in self._known_garrison:
            seen_turn, seen_ships, _ = self._known_garrison[target.id]
            return seen_ships + ru * max(0, obs.turn - seen_turn)
        return ru * 2 + 4

    def _expansion_need(self, star: ObservedStar) -> tuple[int, int, float] | None:
        """Return (min_needed, ideal_needed, expected_ru) for an expansion target, or None."""
        if not star.visited:
            max_npc_ru = NPC_RU_RANGE[1]
            return max_npc_ru + 1, max_npc_ru + 2, 2.0
        if star.owner is None:
            need = max(1, star.base_ru or 1)
            return need, need, float(star.base_ru or 2)
        if star.owner == "npc":
            ru = star.base_ru or NPC_RU_RANGE[1]
            npc_def = self._known_garrison[star.id][1] if star.id in self._known_garrison else ru
            min_need = max(npc_def + 1, ru + 1)
            ideal_need = max(npc_def + 2, ru + 2)
            return min_need, ideal_need, float(ru)
        return None

    def _assign_expansion_orders(
        self,
        obs: PlayerObservation,
        my_stars: list[ObservedStar],
        surplus: dict[str, int],
        inbound: dict[str, int],
        emit,
        enemy_home: ObservedStar | None,
        staging_star: ObservedStar | None,
        min_enemy_home_dist: int,
        scout_homes: bool,
        home_rank: dict[str, int],
    ) -> None:
        """Assign low-risk probes and capture forces to unvisited/NPC/empty stars."""
        targets: list[tuple[ObservedStar, int, int, float]] = []
        any_expansion_in_flight = False
        for star in obs.stars:
            if star.owner == "me":
                continue
            spec = self._expansion_need(star)
            if spec is None:
                continue
            min_need, ideal_need, exp_ru = spec
            # Fully covered targets still count toward the long-hop fallback guard.
            inbound_ships = inbound.get(star.id, 0)
            if inbound_ships > 0:
                any_expansion_in_flight = True
            if inbound_ships >= min_need:
                continue
            targets.append((star, min_need, ideal_need, exp_ru))

        assigned_ids: set[str] = set()

        def pick_best(allow_long_hops: bool) -> tuple[ObservedStar, ObservedStar, int] | None:
            best_score = float("inf")
            best_choice: tuple[ObservedStar, ObservedStar, int] | None = None
            for target, min_need, ideal_need, exp_ru in targets:
                if target.id in assigned_ids:
                    continue
                if inbound.get(target.id, 0) >= min_need:
                    continue
                for origin in my_stars:
                    if surplus[origin.id] < min_need:
                        continue
                    dist = chebyshev_distance(origin.x, origin.y, target.x, target.y)
                    if not allow_long_hops and dist > MAX_SAFE_HOP:
                        continue
                    if (
                        enemy_home is not None
                        and staging_star is not None
                        and origin.id == staging_star.id
                        and min_enemy_home_dist <= MAX_SAFE_HOP
                        and chebyshev_distance(target.x, target.y, enemy_home.x, enemy_home.y)
                        >= min_enemy_home_dist
                    ):
                        continue

                    risk = calculate_hyperspace_cumulative_risk(dist)
                    effective_dist = dist / max(0.01, 1.0 - risk)
                    bonus = 0.55 * exp_ru
                    if enemy_home is not None:
                        target_to_eh = chebyshev_distance(
                            target.x, target.y, enemy_home.x, enemy_home.y
                        )
                        if target_to_eh < min_enemy_home_dist:
                            bonus += 3.0
                    elif scout_homes and not target.visited:
                        bonus += 0.25 * max(0, GRID_X - home_rank[target.id])

                    score = effective_dist - bonus
                    if score < best_score:
                        best_score = score
                        send = min(ideal_need, surplus[origin.id])
                        best_choice = (origin, target, send)
            return best_choice

        while True:
            choice = pick_best(allow_long_hops=False)
            if choice is None:
                break
            origin, target, send = choice
            emit(origin.id, target.id, send)
            assigned_ids.add(target.id)

        # Fallback: if no low-risk expansion target was reachable and no expansion fleet is in
        # flight across a wide map gap, allow a single lowest-risk bridge hop.
        if not assigned_ids and not any_expansion_in_flight:
            choice = pick_best(allow_long_hops=True)
            if choice is not None:
                origin, target, send = choice
                emit(origin.id, target.id, send)
                assigned_ids.add(target.id)

    @staticmethod
    def _choose_staging_goal(
        obs: PlayerObservation,
        my_stars: list[ObservedStar],
        inbound: dict[str, int],
        enemy_home: ObservedStar | None,
        staging_star: ObservedStar | None,
        opp_non_home: list[ObservedStar],
        scout_homes: bool,
        home_rank: dict[str, int],
    ) -> ObservedStar | None:
        if enemy_home is not None and staging_star is not None:
            return staging_star

        if opp_non_home:
            focus = opp_non_home[0]
            return min(
                my_stars,
                key=lambda s: (chebyshev_distance(s.x, s.y, focus.x, focus.y), s.id),
            )

        unvisited = [s for s in obs.stars if not s.visited]
        if unvisited:
            uncovered = [s for s in unvisited if inbound.get(s.id, 0) == 0] or unvisited
            if scout_homes:
                focus = min(
                    uncovered,
                    key=lambda s: (home_rank[s.id], s.id),
                )
            else:
                focus = min(
                    uncovered,
                    key=lambda s: (
                        min(chebyshev_distance(m.x, m.y, s.x, s.y) for m in my_stars),
                        home_rank[s.id],
                        s.id,
                    ),
                )
            return min(
                my_stars,
                key=lambda s: (chebyshev_distance(s.x, s.y, focus.x, focus.y), s.id),
            )

        other_targets = [s for s in obs.stars if s.owner != "me"]
        if other_targets:
            focus = min(
                other_targets,
                key=lambda s: (home_rank[s.id], s.id),
            )
            return min(
                my_stars,
                key=lambda s: (chebyshev_distance(s.x, s.y, focus.x, focus.y), s.id),
            )

        return min(
            my_stars,
            key=lambda s: (home_rank[s.id], s.id),
        )

    @staticmethod
    def _compute_waypoint_next_hops(
        my_stars: list[ObservedStar], goal_star: ObservedStar
    ) -> dict[str, str]:
        """Compute lowest-risk controlled waypoint next-hop toward `goal_star` via Dijkstra."""
        dist_cost: dict[str, float] = {goal_star.id: 0.0}
        next_hop: dict[str, str] = {}
        pq: list[tuple[float, str]] = [(0.0, goal_star.id)]
        stars_map = {s.id: s for s in my_stars}

        while pq:
            cost_u, u_id = heapq.heappop(pq)
            if cost_u > dist_cost.get(u_id, float("inf")):
                continue
            u = stars_map[u_id]
            for v in my_stars:
                if v.id == u_id:
                    continue
                d = chebyshev_distance(v.x, v.y, u.x, u.y)
                risk = calculate_hyperspace_cumulative_risk(d)
                surv = max(0.01, 1.0 - risk)
                edge_cost = -math.log(surv) + 0.04 * d + (1.5 if d > MAX_SAFE_HOP else 0.0)
                new_cost = cost_u + edge_cost
                if new_cost < dist_cost.get(v.id, float("inf")):
                    dist_cost[v.id] = new_cost
                    next_hop[v.id] = u_id
                    heapq.heappush(pq, (new_cost, v.id))

        return next_hop
