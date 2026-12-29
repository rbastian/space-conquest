"""Timing properties (scon-b2j.8): fleet timing, movement, departures, seat RNG,
rebellions and production, victory and the turn counter.

The engine's phase order is canonical (README.md, "Canonical turn"): orders,
movement, combat, rebellions, victory (then ``turn += 1``), production. A
fleet ordered in a turn's orders phase moves for the first time in that same
turn's movement phase, so a route of distance ``d`` arrives in the movement
phase of the ``d``-th turn counting the turn it was ordered in.

Each property builds the situation its rule needs into its own strategy, so a
planted bug is caught in (nearly) every example under the randomized default
profile. The RNG is never stubbed.
"""

from __future__ import annotations

import copy
import math

from hypothesis import given
from hypothesis import strategies as st

from src.models.fleet import Fleet
from src.models.game import Game
from src.models.order import Order
from src.utils.distance import chebyshev_distance
from tests.property.driver import TurnTrace, canonical_state, step_turn
from tests.property.strategies import played_games, turn_orders, valid_orders

# --------------------------------------------------------------------------
# Private helpers
# --------------------------------------------------------------------------


def _stars(game: Game) -> dict:
    return {star.id: star for star in game.stars}


def _route_distance(game: Game, origin: str, dest: str) -> int:
    """Chebyshev distance between two stars (the real function, never patched)."""
    stars = _stars(game)
    a, b = stars[origin], stars[dest]
    return chebyshev_distance(a.x, a.y, b.x, b.y)


def _other(game: Game, seat: str, data) -> str:
    """Another living seat of ``game``, drawn."""
    return data.draw(st.sampled_from([s for s in game.living_seats() if s != seat]), label="other")


def _home_stars(game: Game) -> set[str]:
    return {player.home_star for player in game.players.values()}


def _new_fleets(trace: TurnTrace) -> list[Fleet]:
    """Fleets created by this turn's orders phase, in creation order."""
    before = {fleet.id for fleet in trace.before.fleets}
    return [fleet for fleet in trace.phase("orders").fleets if fleet.id not in before]


def _unused_fleet_id(game: Game, owner: str, tag: str) -> str:
    """A fleet id no existing fleet has and the orders phase never generates."""
    used = {fleet.id for fleet in game.fleets}
    fleet_id = f"{owner}-{tag}"
    assert fleet_id not in used
    return fleet_id


def _nonempty_valid_orders(data: st.DataObject, game: Game, seat: str) -> list[Order]:
    """Valid orders for ``seat`` with at least one order.

    A seat in a running game always holds ships at its home star (production
    runs every turn, before the next orders), so a forced order from home is
    always possible.
    """
    orders = data.draw(valid_orders(game, seat), label=f"{seat} orders")
    if orders:
        return orders
    stars = _stars(game)
    home = stars[game.players[seat].home_star]
    available = home.stationed_ships.get(seat, 0)
    assert home.owner == seat and available >= 1
    dest = data.draw(st.sampled_from([s.id for s in game.stars if s.id != home.id]))
    ships = data.draw(st.integers(min_value=1, max_value=available))
    return [Order(home.id, dest, ships)]


# --------------------------------------------------------------------------
# Fleet timing
# --------------------------------------------------------------------------


@given(st.data())
def test_fleet_arrives_after_route_distance(data):
    """A new fleet gets ``dist_remaining`` = route distance, loses exactly 1 per
    movement phase, and arrives (unless lost in hyperspace) in the movement
    phase of the ``d``-th turn counting the turn it was ordered in.

    Every example orders a fleet over a route of distance >= 2, so a fleet that
    is created with too little distance is always visible.
    """
    game = data.draw(played_games(max_turns=3), label="game")
    seat = data.draw(st.sampled_from(game.living_seats()), label="seat")
    stars = _stars(game)
    home = stars[game.players[seat].home_star]

    orders = data.draw(turn_orders(game), label="orders")
    own = orders[seat]
    available = home.stationed_ships.get(seat, 0)
    from_home = sum(o.ships for o in own if o.from_star == home.id)
    if from_home >= available:
        own = [o for o in own if o.from_star != home.id]
        from_home = 0
    far = [s.id for s in game.stars if _route_distance(game, home.id, s.id) >= 2]
    dest = data.draw(st.sampled_from(far), label="far destination")
    ships = data.draw(st.integers(min_value=1, max_value=available - from_home))
    position = data.draw(st.integers(min_value=0, max_value=len(own)))
    own.insert(position, Order(home.id, dest, ships))
    orders[seat] = own

    trace = step_turn(game, orders)
    created = _new_fleets(trace)
    assert any(f.origin == home.id and f.dest == dest for f in created)

    tracked: dict[str, int] = {}  # fleet id -> route distance
    for fleet in created:
        d = _route_distance(trace.before, fleet.origin, fleet.dest)
        assert fleet.dist_remaining == d, (fleet, d)
        tracked[fleet.id] = d

    step = 1  # the turn the fleets were ordered in
    while True:
        moved = {f.id: f for f in trace.phase("movement").fleets}
        lost = {loss.fleet_id for loss in trace.hyperspace_losses}
        arrived = {a.fleet_id: a for a in trace.arrivals}
        for fleet_id, d in list(tracked.items()):
            if fleet_id in lost:
                assert step <= d
                del tracked[fleet_id]
            elif fleet_id in arrived:
                assert step == d, (fleet_id, step, d)
                assert arrived[fleet_id].distance == d
                del tracked[fleet_id]
            else:
                assert step < d, (fleet_id, step, d)
                assert moved[fleet_id].dist_remaining == d - step
        if not tracked or game.winner is not None:
            break
        step += 1
        trace = step_turn(game, {})


# --------------------------------------------------------------------------
# Movement phase
# --------------------------------------------------------------------------


@given(st.data())
def test_movement_phase_postconditions(data):
    """After movement: every fleet from the orders snapshot is either lost in
    hyperspace (whole fleet), arrived (it had 1 turn left; its ships join the
    destination and the owner has visited it), or still in flight with one
    turn less and nothing else changed. No fleet is left at distance 0."""
    game = data.draw(played_games(max_turns=8), label="game")
    trace = step_turn(game, data.draw(turn_orders(game), label="orders"))
    before = trace.phase("orders")
    after = trace.phase("movement")
    fleets = {f.id: f for f in before.fleets}

    lost = [loss.fleet_id for loss in trace.hyperspace_losses]
    arrived = [a.fleet_id for a in trace.arrivals]
    moving = [f.id for f in after.fleets]
    assert len(set(lost) | set(arrived) | set(moving)) == len(lost) + len(arrived) + len(moving)
    assert set(lost) | set(arrived) | set(moving) == set(fleets)
    # Survivors keep their relative order.
    assert moving == [fid for fid in fleets if fid in set(moving)]

    for fleet in after.fleets:
        old = fleets[fleet.id]
        assert fleet.dist_remaining == old.dist_remaining - 1 >= 1
        assert (fleet.owner, fleet.ships, fleet.origin, fleet.dest, fleet.rationale) == (
            old.owner,
            old.ships,
            old.origin,
            old.dest,
            old.rationale,
        )

    lost_by_seat = dict.fromkeys(before.seats, 0)
    for loss in trace.hyperspace_losses:
        old = fleets[loss.fleet_id]
        assert (loss.owner, loss.ships, loss.origin, loss.dest) == (
            old.owner,
            old.ships,
            old.origin,
            old.dest,
        )
        lost_by_seat[loss.owner] += loss.ships
    for seat in before.seats:
        assert (
            after.ships_lost_hyperspace[seat] - before.ships_lost_hyperspace[seat]
            == lost_by_seat[seat]
        )
    assert after.hyperspace_losses_last_turn == [
        {
            "fleet_id": x.fleet_id,
            "owner": x.owner,
            "ships": x.ships,
            "origin": x.origin,
            "dest": x.dest,
        }
        for x in trace.hyperspace_losses
    ]

    gained: dict[tuple[str, str], int] = {}
    for arrival in trace.arrivals:
        old = fleets[arrival.fleet_id]
        assert old.dist_remaining == 1
        assert (arrival.owner, arrival.ships, arrival.origin, arrival.dest) == (
            old.owner,
            old.ships,
            old.origin,
            old.dest,
        )
        assert arrival.distance == _route_distance(before, old.origin, old.dest)
        key = (arrival.dest, arrival.owner)
        gained[key] = gained.get(key, 0) + arrival.ships

    old_stars = _stars(before)
    for star in after.stars:
        old = old_stars[star.id]
        assert (star.owner, star.npc_ships) == (old.owner, old.npc_ships)
        for seat in before.seats:
            expected = old.stationed_ships.get(seat, 0) + gained.get((star.id, seat), 0)
            assert star.stationed_ships.get(seat, 0) == expected

    for seat in before.seats:
        visited = before.players[seat].visited_stars | {
            a.dest for a in trace.arrivals if a.owner == seat
        }
        assert after.players[seat].visited_stars == visited
    assert (after.turn, after.winner) == (before.turn, before.winner)


# --------------------------------------------------------------------------
# Departures
# --------------------------------------------------------------------------


@given(st.data())
def test_departing_ships_never_defend_origin(data):
    """README "The five properties added in review", item 5.

    Ships ordered out of a star leave in the orders phase: in the ``orders``
    snapshot each origin's ``stationed_ships[seat]`` is lower by exactly the
    ships launched from it. In any combat at an origin that turn, the origin
    owner's count in the event equals its stationed ships in the ``movement``
    snapshot. Every example has an enemy fleet arriving, that turn, at a star
    ships leave.
    """
    game = data.draw(played_games(max_turns=4), label="game")
    seat = data.draw(st.sampled_from(game.living_seats()), label="departing seat")
    enemy = _other(game, seat, data)
    orders = {seat: _nonempty_valid_orders(data, game, seat)}
    orders[enemy] = data.draw(valid_orders(game, enemy), label=f"{enemy} orders")

    target = data.draw(st.sampled_from(sorted({o.from_star for o in orders[seat]})), label="target")
    origin = data.draw(st.sampled_from([s.id for s in game.stars if s.id != target]))
    game.fleets.append(
        Fleet(
            id=_unused_fleet_id(game, enemy, "incoming"),
            owner=enemy,
            ships=data.draw(st.integers(min_value=1, max_value=30), label="enemy ships"),
            origin=origin,
            dest=target,
            dist_remaining=1,
            rationale=None,
        )
    )

    trace = step_turn(game, orders)
    before = _stars(trace.before)
    after_orders = _stars(trace.phase("orders"))
    after_movement = _stars(trace.phase("movement"))

    launched: dict[tuple[str, str], int] = {}
    for fleet in _new_fleets(trace):
        key = (fleet.origin, fleet.owner)
        launched[key] = launched.get(key, 0) + fleet.ships
    assert any(star_id == target for star_id, _ in launched)

    for star_id, star in after_orders.items():
        for s in trace.before.seats:
            drop = before[star_id].stationed_ships.get(s, 0) - star.stationed_ships.get(s, 0)
            assert drop == launched.get((star_id, s), 0), (star_id, s, drop)

    origin_owner = {star_id: owner for star_id, owner in launched}
    for event in trace.combat_events:
        owner = origin_owner.get(event.star_id)
        if owner is None:
            continue
        if event.attacker == owner:
            count = event.attacker_ships
        else:
            assert event.defender == owner, event
            count = event.defender_ships
        assert count == after_movement[event.star_id].stationed_ships.get(owner, 0), event


# --------------------------------------------------------------------------
# Seat RNG independence
# --------------------------------------------------------------------------


def _seat_view(trace: TurnTrace, seat: str) -> dict:
    """What seat ``seat``'s randomness decided in one turn, phase by phase."""
    combat = trace.phase("combat")
    return {
        "movement_rng": trace.phase("movement").seat_rng[seat].get_state(),
        "losses": [(x.fleet_id, x.ships) for x in trace.hyperspace_losses if x.owner == seat],
        "garrisons": {
            s.id: s.stationed_ships.get(seat, 0) for s in combat.stars if s.owner == seat
        },
        "rebellions": [e for e in trace.rebellion_events if e.owner == seat],
        "rebellions_rng": trace.phase("rebellions").seat_rng[seat].get_state(),
    }


@given(st.data())
def test_seat_rng_independent_of_other_seat_orders(data):
    """README "The five properties added in review", item 3.

    From the same game and the same orders for seat A, one turn is run twice,
    with seat B sending no orders in one run and a non-empty valid order list
    in the other. A's seat RNG state after movement and A's hyperspace losses
    are equal; if A owns the same stars with the same garrisons after combat,
    A's rebellion events and A's seat RNG state after rebellions are equal too.
    Both directions (A = p1, A = p2) are checked in every example.
    """
    game = data.draw(played_games(max_turns=5), label="game")
    living = game.living_seats()
    orders = {seat: _nonempty_valid_orders(data, game, seat) for seat in living}

    for a in living:
        quiet = _seat_view(step_turn(copy.deepcopy(game), {a: orders[a]}), a)
        busy = _seat_view(step_turn(copy.deepcopy(game), dict(orders)), a)
        assert quiet["movement_rng"] == busy["movement_rng"], f"{a} movement RNG"
        assert quiet["losses"] == busy["losses"], f"{a} hyperspace losses"
        if quiet["garrisons"] == busy["garrisons"]:
            assert quiet["rebellions"] == busy["rebellions"], f"{a} rebellions"
            assert quiet["rebellions_rng"] == busy["rebellions_rng"], f"{a} rebellions RNG"


# --------------------------------------------------------------------------
# Rebellions and production
# --------------------------------------------------------------------------


@st.composite
def _games_with_weak_colonies(draw: st.DrawFn) -> Game:
    """A played game where each seat also holds a few non-home stars, most of
    them under-garrisoned (``stationed < base_ru``), so rebellions are common.
    A seat can hold such a star with any garrison after sending ships away, so
    the state is reachable."""
    game = draw(played_games(max_turns=3))
    homes = _home_stars(game)
    free = [s for s in game.stars if s.id not in homes]
    picked = draw(st.lists(st.sampled_from(free), min_size=2, max_size=6, unique_by=lambda s: s.id))
    for star in picked:
        seat = draw(st.sampled_from(game.living_seats()))
        if star.base_ru >= 1 and draw(st.integers(0, 3)) > 0:
            garrison = draw(st.integers(min_value=0, max_value=star.base_ru - 1))
        else:
            garrison = draw(st.integers(min_value=star.base_ru, max_value=star.base_ru + 3))
        star.owner = seat
        star.npc_ships = 0
        star.stationed_ships = {s: 0 for s in game.seats} | {seat: garrison}
        game.players[seat].visited_stars.add(star.id)
    return game


@given(st.data())
def test_rebellion_and_production_rules(data):
    """Rebellions (after combat): only owned non-home stars with
    ``stationed < base_ru`` rebel; ``base_ru`` rebels fight the garrison with
    the normal combat rule; every other star is untouched.
    Production (after victory, only without a winner): each owned star that
    did not rebel this turn gets +4 (home) or +base_ru; nothing else changes.
    """
    game = data.draw(_games_with_weak_colonies(), label="game")
    trace = step_turn(game, data.draw(turn_orders(game), label="orders"))
    homes = _home_stars(trace.before)

    combat = trace.phase("combat")
    rebellions = trace.phase("rebellions")
    before, after = _stars(combat), _stars(rebellions)
    events = {}
    for event in trace.rebellion_events:
        assert event.star not in events
        events[event.star] = event

    lost_by_seat = dict.fromkeys(combat.seats, 0)
    for star_id, old in before.items():
        new = after[star_id]
        event = events.get(star_id)
        if event is None:
            assert (new.owner, new.npc_ships) == (old.owner, old.npc_ships)
            for seat in combat.seats:
                assert new.stationed_ships.get(seat, 0) == old.stationed_ships.get(seat, 0)
            continue
        owner = old.owner
        garrison = old.stationed_ships.get(owner, 0) if owner else 0
        assert owner is not None and star_id not in homes
        assert garrison < old.base_ru
        assert (event.owner, event.garrison_before) == (owner, garrison)
        assert event.ru == event.rebel_ships == old.base_ru
        # garrison < rebels, so the rebels win and the star reverts to NPC.
        survivors = old.base_ru - math.ceil(garrison / 2)
        assert (event.outcome, event.garrison_after, event.rebel_survivors) == (
            "lost",
            0,
            survivors,
        )
        assert (new.owner, new.npc_ships) == (None, survivors)
        assert new.stationed_ships.get(owner, 0) == 0
        lost_by_seat[owner] += garrison
    for seat in combat.seats:
        delta = rebellions.ships_lost_rebellion[seat] - combat.ships_lost_rebellion[seat]
        assert delta == lost_by_seat[seat]
    assert [e["star"] for e in rebellions.rebellions_last_turn] == [
        e.star for e in trace.rebellion_events
    ]

    victory = trace.phase("victory")
    if victory.winner is not None:
        assert [s.phase for s in trace.snapshots][-1] == "victory"
        return
    production = trace.phase("production")
    old_stars = _stars(victory)
    produced = dict.fromkeys(victory.seats, 0)
    for star in production.stars:
        old = old_stars[star.id]
        assert (star.owner, star.npc_ships) == (old.owner, old.npc_ships)
        for seat in victory.seats:
            gain = 0
            if old.owner == seat and star.id not in events:
                gain = 4 if star.id in homes else old.base_ru
            produced[seat] += gain
            assert star.stationed_ships.get(seat, 0) == old.stationed_ships.get(seat, 0) + gain, (
                star.id,
                seat,
            )
    for seat in victory.seats:
        assert production.ships_produced[seat] - victory.ships_produced[seat] == produced[seat]


# --------------------------------------------------------------------------
# Victory and the turn counter
# --------------------------------------------------------------------------


@given(st.data())
def test_victory_and_turn_counter(data):
    """The turn counter is unchanged until the victory phase, which adds 1.
    The winner is set only by the victory phase, from who holds the home stars
    after rebellions: one seat holding the other's home wins, both is a draw.
    With a winner the game stops (no production); without one production runs.

    Each example may send overwhelming strike fleets (arriving this turn) at
    one or both home stars, so all four outcomes occur.
    """
    game = data.draw(played_games(max_turns=3), label="game")
    living = game.living_seats()
    strikers = data.draw(st.lists(st.sampled_from(living), unique=True), label="strikers")
    for seat in strikers:
        target = _other(game, seat, data)
        game.fleets.append(
            Fleet(
                id=_unused_fleet_id(game, seat, "strike"),
                owner=seat,
                ships=data.draw(st.integers(min_value=200, max_value=400)),
                origin=game.players[seat].home_star,
                dest=game.players[target].home_star,
                dist_remaining=1,
                rationale=None,
            )
        )
    start = game.turn
    trace = step_turn(game, data.draw(turn_orders(game), label="orders"))

    for name in ("orders", "movement", "combat", "rebellions"):
        snap = trace.phase(name)
        assert (snap.turn, snap.winner) == (start, None), name

    held = _stars(trace.phase("rebellions"))
    fallen = [
        seat
        for seat in living
        if held[game.players[seat].home_star].owner not in (None, seat)
    ]
    survivors = [seat for seat in living if seat not in fallen]
    if len(survivors) == 1:
        expected = survivors[0]
    elif not survivors:
        expected = "draw"
    else:
        expected = None
    assert [r["seat"] for r in game.eliminations_last_turn] == fallen
    assert all(game.eliminated[seat] == start for seat in fallen)
    assert game.drawn_seats == (fallen if expected == "draw" else [])

    victory = trace.phase("victory")
    assert victory.turn == start + 1 == game.turn
    assert victory.winner == expected == game.winner
    phases = [s.phase for s in trace.snapshots]
    if expected is None:
        assert phases[-1] == "production"
        assert trace.phase("production").turn == start + 1
    else:
        assert phases[-1] == "victory"
        assert canonical_state(game) == canonical_state(victory)


@given(st.data())
def test_eliminated_seat_owns_nothing_after_a_non_final_elimination(data):
    """In a 3-4 seat game one seat's home falls while two or more seats stay
    alive: the game goes on, and from that turn the fallen seat owns no star
    and no fleet and holds no ship anywhere. It stays out of the orders (its
    orders are ignored), of production and of the living seats."""
    game = data.draw(
        played_games(max_turns=3, num_players=st.sampled_from([3, 4])), label="game"
    )
    living = game.living_seats()
    if len(living) < 3:
        return
    victim = data.draw(st.sampled_from(living), label="victim")
    striker = _other(game, victim, data)
    game.fleets.append(
        Fleet(
            id=_unused_fleet_id(game, striker, "strike"),
            owner=striker,
            ships=data.draw(st.integers(min_value=200, max_value=400)),
            origin=game.players[striker].home_star,
            dest=game.players[victim].home_star,
            dist_remaining=1,
            rationale=None,
        )
    )
    # The victim also has a fleet in flight and a colony, both of which must go.
    homes = _home_stars(game)
    colony = data.draw(st.sampled_from([s for s in game.stars if s.id not in homes]))
    colony.owner, colony.npc_ships = victim, 0
    colony.stationed_ships = {s: 0 for s in game.seats} | {victim: 3}
    game.fleets.append(
        Fleet(
            id=_unused_fleet_id(game, victim, "flight"),
            owner=victim,
            ships=2,
            origin=colony.id,
            dest=game.players[striker].home_star,
            dist_remaining=5,
            rationale=None,
        )
    )
    orders = data.draw(turn_orders(game), label="orders")
    # Keep the colony and the fleet out of the way of the other seats' orders.
    for seat in living:
        orders[seat] = [o for o in orders[seat] if o.from_star != colony.id]
    trace = step_turn(game, orders)

    fallen = [r["seat"] for r in game.eliminations_last_turn]
    if game.winner is not None or victim not in fallen:
        return
    print("COVERED")
    assert set(game.living_seats()) == set(living) - set(fallen)
    for after in (game, *(snap.game for snap in trace.snapshots if snap.phase == "production")):
        for seat in fallen:
            assert all(s.owner != seat for s in after.stars), seat
            assert all(s.stationed_ships.get(seat, 0) == 0 for s in after.stars), seat
            assert all(f.owner != seat for f in after.fleets), seat
    assert game.eliminated[victim] == trace.before.turn

    # The game goes on without the fallen seats; their orders are ignored.
    nxt = data.draw(turn_orders(game), label="next orders")
    assert set(nxt) == set(game.living_seats())
    ghost = Order(game.players[striker].home_star, colony.id, 1)
    step_turn(game, {**nxt, victim: [ghost]})
    for seat in fallen:
        assert all(s.owner != seat for s in game.stars)
        assert all(f.owner != seat for f in game.fleets)
        assert all(s.stationed_ships.get(seat, 0) == 0 for s in game.stars)
