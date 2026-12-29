"""Order validation properties (scon-b2j, orders group).

They record today's behavior of the orders phase (``execute_phase_orders``):
the set-level over-commitment check rejects a seat's whole list, other
individual errors are skipped one by one, and valid orders on the same route
are merged into one fleet. The oracles are written here, not taken from the
engine. Malformed ``Order`` values (which ``Order.__post_init__`` rejects) are
built here by mutating a valid order.
"""

from __future__ import annotations

import copy
from dataclasses import replace

import pytest
from hypothesis import given
from hypothesis import strategies as st

from src.engine.turn_executor import TurnExecutor
from src.models.game import Game
from src.models.order import Order
from tests.property.driver import canonical_state, total_ships
from tests.property.strategies import (
    UNKNOWN_STAR_IDS,
    any_orders,
    played_games,
    valid_orders,
)

_RATIONALES = st.one_of(st.none(), st.sampled_from(["attack", "expand", "reinforce"]))


def _run(game: Game, orders: dict[str, list[Order]]) -> Game:
    return TurnExecutor().execute_phase_orders(game, orders)


def _stationed(game: Game, seat: str) -> dict[str, int]:
    return {s.id: s.stationed_ships.get(seat, 0) for s in game.stars if s.owner == seat}


def _ensure_ships(game: Game, seat: str, minimum: int) -> str:
    """An owned star of ``seat`` with >= ``minimum`` ships (raised on the home star if needed)."""
    owned = sorted(sid for sid, n in _stationed(game, seat).items() if n >= minimum)
    if owned:
        return owned[0]
    home = game.players[seat].home_star
    star = next(s for s in game.stars if s.id == home)
    star.owner = seat
    star.stationed_ships[seat] = minimum
    return home


def _insert(data: st.DataObject, items: list[Order], extra: list[Order]) -> list[Order]:
    result = list(items)
    for order in extra:
        result.insert(data.draw(st.integers(0, len(result))), order)
    return result


def _oracle_fleets(game: Game, seat: str, orders: list[Order]) -> list[tuple]:
    """Expected new fleets (id, ships, origin, dest, rationale) for orders all valid on ``game``."""
    routes: dict[tuple[str, str], list] = {}
    for o in orders:
        entry = routes.setdefault((o.from_star, o.to_star), [0, None])
        entry[0] += o.ships
        if entry[1] is None:
            entry[1] = o.rationale
    start = game.fleet_counter[seat]
    return [
        (f"{seat}-{start + n:03d}", ships, a, b, rationale)
        for n, ((a, b), (ships, rationale)) in enumerate(routes.items())
    ]


def _new_fleets(before: Game, after: Game, seat: str) -> list[tuple]:
    old = len(before.fleets)
    return [
        (f.id, f.ships, f.origin, f.dest, f.rationale)
        for f in after.fleets[old:]
        if f.owner == seat
    ]


def _unknown_origin_order(data: st.DataObject, game: Game) -> Order:
    unknown = data.draw(st.sampled_from(UNKNOWN_STAR_IDS))
    known = data.draw(st.sampled_from([s.id for s in game.stars]))
    return Order(unknown, known, data.draw(st.integers(1, 50)))


def _unknown_dest_order(data: st.DataObject, origin: str, ships: int) -> Order:
    return Order(origin, data.draw(st.sampled_from(UNKNOWN_STAR_IDS)), ships)


# --- over-commitment -------------------------------------------------------


@given(st.data())
def test_over_commitment_rejects_whole_set(data: st.DataObject) -> None:
    """Orders that each fit alone but together exceed a star's ships reject the whole list."""
    game = data.draw(played_games(max_turns=2))
    seat = data.draw(st.sampled_from(game.living_seats()))
    other = data.draw(st.sampled_from([x for x in game.living_seats() if x != seat]))
    origin = _ensure_ships(game, seat, 2)
    available = game.stars[[s.id for s in game.stars].index(origin)].stationed_ships[seat]
    first = data.draw(st.integers(1, available))
    second = data.draw(st.integers(available - first + 1, available))  # sum > available
    star_ids = [s.id for s in game.stars if s.id != origin]
    orders = [
        Order(origin, data.draw(st.sampled_from(star_ids)), first, data.draw(_RATIONALES)),
        Order(origin, data.draw(st.sampled_from(star_ids)), second, data.draw(_RATIONALES)),
    ]
    # Valid-looking company from other origins must be dropped with them.
    spare = {sid: n for sid, n in _stationed(game, seat).items() if sid != origin and n > 0}
    for sid, n in sorted(spare.items()):
        if data.draw(st.booleans()):
            destinations = [s.id for s in game.stars if s.id != sid]
            orders.append(Order(sid, data.draw(st.sampled_from(destinations)), n))
    orders = _insert(data, orders[:2], orders[2:])
    other_orders = data.draw(valid_orders(game, other))

    before = copy.deepcopy(game)
    expected_other = _oracle_fleets(before, other, other_orders)
    submitted = copy.deepcopy(orders)
    game = _run(game, {seat: orders, other: other_orders})

    assert orders == submitted
    assert len(game.order_errors[seat]) == 1
    assert f"star {origin}" in game.order_errors[seat][0]
    assert _new_fleets(before, game, seat) == []
    assert _stationed(game, seat) == _stationed(before, seat)
    assert game.fleet_counter[seat] == before.fleet_counter[seat]
    # The other seat is judged on its own orders.
    assert _new_fleets(before, game, other) == expected_other
    assert other not in game.order_errors


# --- lenient individual errors ---------------------------------------------


@given(st.data())
def test_lenient_individual_errors(data: st.DataObject) -> None:
    """Orders naming a non-existent star are skipped one by one; the rest are executed."""
    game = data.draw(played_games(max_turns=2))
    seat = data.draw(st.sampled_from(game.living_seats()))
    origin = _ensure_ships(game, seat, 1)
    star_ids = [s.id for s in game.stars if s.id != origin]

    # Valid orders; the first is always a one-ship order.
    valid = [Order(origin, data.draw(st.sampled_from(star_ids)), 1, data.draw(_RATIONALES))]
    budget = _stationed(game, seat)
    budget[origin] -= 1
    for o in data.draw(valid_orders(game, seat)):
        if o.ships <= budget[o.from_star]:
            budget[o.from_star] -= o.ships
            valid.append(o)

    bad = [_unknown_origin_order(data, game) for _ in range(data.draw(st.integers(1, 2)))]
    # An unknown destination from an origin with ships left still fits the set total.
    left = sorted(sid for sid, n in budget.items() if n > 0)
    if left and data.draw(st.booleans()):
        sid = data.draw(st.sampled_from(left))
        bad.append(_unknown_dest_order(data, sid, data.draw(st.integers(1, budget[sid]))))

    mixed: list[tuple[Order, bool]] = [(o, True) for o in valid]
    for b in bad:
        mixed.insert(data.draw(st.integers(0, len(mixed))), (b, False))
    orders = [o for o, _ in mixed]

    before = copy.deepcopy(game)
    submitted = copy.deepcopy(orders)
    game = _run(game, {seat: orders})

    assert orders == submitted
    errors = game.order_errors[seat]
    bad_idx = [i for i, (_, ok) in enumerate(mixed) if not ok]
    assert len(errors) == len(bad_idx)
    for msg, i in zip(errors, bad_idx, strict=True):
        o = orders[i]
        assert msg.startswith(f"Order {i} ({o.from_star} -> {o.to_star}, {o.ships} ships): ")
        assert "does not exist" in msg
    assert _new_fleets(before, game, seat) == _oracle_fleets(before, seat, valid)
    sent: dict[str, int] = {}
    for o in valid:
        sent[o.from_star] = sent.get(o.from_star, 0) + o.ships
    after = _stationed(game, seat)
    for sid, n in _stationed(before, seat).items():
        assert after[sid] == n - sent.get(sid, 0)


# --- malformed orders ------------------------------------------------------


def _malformed(data: st.DataObject, game: Game, seat: str) -> tuple[Order, str, dict]:
    """A valid Order mutated into a value that ``Order.__post_init__`` rejects."""
    owned = sorted(_stationed(game, seat))
    star_ids = [s.id for s in game.stars]
    origin = data.draw(st.sampled_from(owned))
    dest = data.draw(st.sampled_from([s for s in star_ids if s != origin]))
    kind = data.draw(st.sampled_from(["zero", "negative", "empty_from", "empty_to", "self"]))
    fields = {"from_star": origin, "to_star": dest, "ships": 1}
    if kind == "zero":
        fields["ships"] = 0
    elif kind == "negative":
        fields["ships"] = -data.draw(st.integers(1, 20))
    elif kind == "empty_from":
        fields["from_star"] = ""
    elif kind == "empty_to":
        fields["to_star"] = ""
    else:
        fields["to_star"] = origin
    order = Order(origin, dest, 1)  # valid
    for key, value in fields.items():
        setattr(order, key, value)  # now malformed
    return order, kind, fields


@given(st.data())
def test_malformed_orders_never_crash(data: st.DataObject) -> None:
    """Malformed Order values are rejected by Order and never crash or launch a fleet."""
    game = data.draw(played_games(max_turns=2))
    seat = data.draw(st.sampled_from(game.living_seats()))
    _ensure_ships(game, seat, 1)

    built = [_malformed(data, game, seat) for _ in range(data.draw(st.integers(1, 3)))]
    for _, _, fields in built:
        with pytest.raises(ValueError):
            Order(**fields)

    malformed = [o for o, _, _ in built]
    valid = data.draw(valid_orders(game, seat, max_orders=2))
    orders = _insert(data, valid, malformed)

    before = copy.deepcopy(game)
    ships_before = {s: total_ships(game, s) for s in game.seats}
    game = _run(game, {seat: orders})  # must not raise

    assert len(game.order_errors.get(seat, [])) >= 1
    for s in game.seats:
        assert total_ships(game, s) == ships_before[s]
    for fleet in _new_fleets(before, game, seat):
        _, ships, origin, dest, _ = fleet
        assert ships > 0
        assert origin != dest and origin and dest
    for star in game.stars:
        assert all(n >= 0 for n in star.stationed_ships.values())
    # Only the malformed orders are rejected here; each of them is rejected.
    assert not any(game.order_errors.get(x) for x in game.seats if x != seat)


# --- other seat ------------------------------------------------------------


@given(st.data())
def test_orders_do_not_touch_other_seat(data: st.DataObject) -> None:
    """Whatever one seat orders (valid or not), the other seat's state is untouched."""
    game = data.draw(played_games(max_turns=2))
    seat = data.draw(st.sampled_from(game.living_seats()))
    other = data.draw(st.sampled_from([x for x in game.living_seats() if x != seat]))
    _ensure_ships(game, seat, 1)
    orders = data.draw(any_orders(game, seat))
    orders += data.draw(valid_orders(game, seat))
    # Aim at the other seat's stars, and from them.
    other_home = game.players[other].home_star
    origin = _ensure_ships(game, seat, 1)
    orders.append(Order(origin, other_home, 1))
    orders.append(Order(other_home, origin, data.draw(st.integers(1, 5))))

    before = copy.deepcopy(game)
    game = _run(game, {seat: orders})

    for b, a in zip(before.stars, game.stars, strict=True):
        assert a.stationed_ships.get(other, 0) == b.stationed_ships.get(other, 0)
        assert a.owner == b.owner
        assert a.npc_ships == b.npc_ships
    assert [f for f in game.fleets if f.owner == other] == [
        f for f in before.fleets if f.owner == other
    ]
    assert game.fleet_counter[other] == before.fleet_counter[other]
    assert other not in game.order_errors
    assert canonical_state(game)["players"] == canonical_state(before)["players"]


# --- same-route merge ------------------------------------------------------


@given(st.data())
def test_same_route_orders_merge_into_one_fleet(data: st.DataObject) -> None:
    """Valid orders sharing (from, to) launch one fleet per route, in first-seen route order."""
    game = data.draw(played_games(max_turns=2))
    seat = data.draw(st.sampled_from(game.living_seats()))
    other = data.draw(st.sampled_from([x for x in game.living_seats() if x != seat]))

    drawn = data.draw(valid_orders(game, seat))
    splittable = [i for i, o in enumerate(drawn) if o.ships >= 2]
    if splittable:
        i = data.draw(st.sampled_from(splittable))
        first = data.draw(st.integers(1, drawn[i].ships - 1))
        tail = replace(drawn[i], ships=drawn[i].ships - first, rationale=data.draw(_RATIONALES))
        drawn[i] = replace(drawn[i], ships=first)
        split = [tail]
        valid = _insert(data, drawn, split)
    else:
        # Nothing to split: build a route given twice from an origin with >= 2 ships.
        origin = _ensure_ships(game, seat, 2)
        stock = _stationed(game, seat)[origin]
        a = data.draw(st.integers(1, stock - 1))
        b = data.draw(st.integers(1, stock - a))
        dest = data.draw(st.sampled_from([s.id for s in game.stars if s.id != origin]))
        valid = [Order(origin, dest, a, data.draw(_RATIONALES))]
        valid.append(Order(origin, dest, b, data.draw(_RATIONALES)))
    # A route given twice may also come with a third part.
    routes = [(o.from_star, o.to_star) for o in valid]
    assert len(set(routes)) < len(routes)

    bad = [_unknown_origin_order(data, game) for _ in range(data.draw(st.integers(0, 2)))]
    orders = _insert(data, valid, bad)
    other_orders = data.draw(valid_orders(game, other))

    before = copy.deepcopy(game)
    submitted = copy.deepcopy(orders)
    expected = _oracle_fleets(before, seat, valid)
    expected_other = _oracle_fleets(before, other, other_orders)
    game = _run(game, {seat: orders, other: other_orders})

    assert orders == submitted
    assert len(game.order_errors.get(seat, [])) == len(bad)
    got = _new_fleets(before, game, seat)
    assert len(got) == len(set(routes)) < len(valid)
    assert got == expected
    assert game.fleet_counter[seat] == before.fleet_counter[seat] + len(expected)
    assert _new_fleets(before, game, other) == expected_other
    for fleet in game.fleets[len(before.fleets) :]:
        assert fleet.ships > 0
