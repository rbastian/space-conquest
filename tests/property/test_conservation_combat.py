"""Ship ledger and combat-rule properties (scon-b2j, conservation group).

Every combat property runs on a drawn game into which the strategy plants at
least one decisive combat whose loser count is odd (so a floor-instead-of-ceil
bug shows in every example), plus up to two random extra combats (ties, NPC
stars, simultaneous arrivals). The oracle for combat is written here from the
spec (``specs/space_conquest_spec.md``, Phase 2 and section 7), not taken from
the engine.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from hypothesis import given
from hypothesis import strategies as st

import src.engine.combat as combat
from src.engine.combat import process_combat
from src.engine.map_generator import generate_map
from src.models.game import Game
from tests.property.driver import TurnTrace, step_turn, total_ships
from tests.property.strategies import played_games, turn_orders

_COUNTERS = ("ships_lost_combat", "ships_lost_hyperspace", "ships_lost_rebellion")


# --- strategy -------------------------------------------------------------


@dataclass
class _Setup:
    game: Game
    orders: dict
    planted: str  # id of the star holding the guaranteed odd-loser combat


def _inject(
    game: Game, star_id: str, ships: dict[str, int], npc: int, owner: str | None
) -> None:
    star = next(s for s in game.stars if s.id == star_id)
    star.owner = owner
    star.npc_ships = npc
    star.stationed_ships = {seat: ships.get(seat, 0) for seat in game.seats}


@st.composite
def _combat_setups(draw: st.DrawFn) -> _Setup:
    game = draw(played_games(max_turns=3))
    orders = draw(turn_orders(game))
    living = list(game.living_seats())
    homes = {p.home_star for p in game.players.values()}
    busy = {o.from_star for seat in living for o in orders[seat]} | {f.dest for f in game.fleets}
    free = [s.id for s in game.stars if s.id not in homes and s.id not in busy]

    planted = draw(st.sampled_from(free))
    loser = draw(st.sampled_from([1, 3, 5, 7, 9]))
    winner = loser + draw(st.integers(min_value=1, max_value=6))
    big = draw(st.sampled_from(living))  # the seat with the larger force
    small = draw(st.sampled_from([s for s in living if s != big]))
    ships = {big: winner, small: loser}
    scenario = draw(st.sampled_from(["pvp_owned", "pvp_unowned", "npc_both", "npc_single"]))
    npc = draw(st.integers(min_value=1, max_value=6))
    if scenario == "pvp_owned":
        # The defender holds the star; the other seat arrived.
        _inject(game, planted, ships, 0, draw(st.sampled_from([big, small])))
    elif scenario == "pvp_unowned":
        _inject(game, planted, ships, 0, None)
    elif scenario == "npc_both":
        _inject(game, planted, ships, npc, None)
    else:
        # One seat alone beats an NPC garrison whose (odd) size is the loser's.
        _inject(game, planted, {big: winner}, loser, None)

    others = [sid for sid in free if sid != planted]
    for _ in range(draw(st.integers(min_value=0, max_value=2))):
        if not others:
            break
        sid = others.pop(draw(st.integers(min_value=0, max_value=len(others) - 1)))
        _inject(
            game,
            sid,
            {seat: draw(st.integers(min_value=0, max_value=8)) for seat in living},
            draw(st.integers(min_value=0, max_value=6)),
            draw(st.sampled_from([None, *living])),
        )
    return _Setup(game, orders, planted)


# --- spec oracle -----------------------------------------------------------


def _rule(attacker: int, defender: int) -> tuple[str | None, int, int, int, int]:
    """Spec rule: (winner, attacker_losses, defender_losses, attacker_surv, defender_surv)."""
    if attacker > defender:
        lost = math.ceil(defender / 2)
        return "attacker", lost, defender, attacker - lost, 0
    if defender > attacker:
        lost = math.ceil(attacker / 2)
        return "defender", attacker, lost, 0, defender - lost
    return None, attacker, defender, 0, 0


def _expected_star(star, seats: tuple[str, ...]) -> tuple[list[tuple], tuple]:
    """Events (as tuples) and final (owner, ships by seat, npc) for one star, per the spec.

    Pairwise combat: the attackers (every present seat but the holder) fight
    the holder one at a time, largest force first, seat order on ties; each
    winner holds for the next duel. With no holder (or a destroyed one) the
    largest remaining side holds without a fight. At an NPC star the seats
    fight each other first, then the survivor fights the NPC garrison.
    """
    rank = {seat: i for i, seat in enumerate(seats)}
    p = {seat: star.stationed_ships.get(seat, 0) for seat in seats}
    owner, npc = star.owner, star.npc_ships
    events: list[tuple] = []

    def pvp(holder: str | None) -> tuple[str | None, int]:
        nonlocal owner
        present = {seat: n for seat, n in p.items() if n > 0}
        cur = holder if holder in present else None
        cur_ships = present.get(cur, 0) if cur else 0
        real = cur is not None
        queue = sorted((s for s in present if s != cur), key=lambda s: (-present[s], rank[s]))
        fought = False
        for seat in queue:
            n = present[seat]
            if cur is None:
                cur, cur_ships, real = seat, n, False
                continue
            if real or rank[seat] < rank[cur]:
                att, dfn, a, d = seat, cur, n, cur_ships
            else:
                att, dfn, a, d = cur, seat, cur_ships, n
            w, al, dl, asv, dsv = _rule(a, d)
            events.append(("pvp", att, dfn, a, d, w, asv, dsv, al, dl, owner, owner is None))
            fought = True
            if w == "attacker":
                cur, cur_ships = att, asv
            elif w == "defender":
                cur, cur_ships = dfn, dsv
            else:
                cur, cur_ships = None, 0
            owner = cur
            real = cur is not None
        if fought:
            for seat in seats:
                p[seat] = 0
            if cur is not None:
                p[cur] = cur_ships
        if cur is not None:
            owner = cur
        return cur, cur_ships

    is_npc = star.owner is None and star.npc_ships > 0
    if is_npc:
        survivor, total = pvp(None)
        if survivor is not None:
            w, al, dl, asv, dsv = _rule(total, npc)
            events.append(("npc", survivor, "npc", total, npc, w, asv, dsv, al, dl, None, False))
            p[survivor] = 0
            if w == "attacker":
                npc = 0
                p[survivor], owner = asv, survivor
            else:
                npc = dsv
                owner = None
    else:
        pvp(star.owner)
    return events, (owner, tuple(p[seat] for seat in seats), npc)


def _event_tuple(e) -> tuple:
    return (
        e.combat_type,
        e.attacker,
        e.defender,
        e.attacker_ships,
        e.defender_ships,
        e.winner,
        e.attacker_survivors,
        e.defender_survivors,
        e.attacker_losses,
        e.defender_losses,
        # The spec does not say what "control before" is for the NPC fight that
        # follows a PvP fight, so only PvP events pin it.
        e.control_before if e.combat_type == "pvp" else None,
        e.simultaneous,
    )


def _run(setup: _Setup) -> TurnTrace:
    return step_turn(setup.game, setup.orders)


# --- engine bugs found by these properties ---------------------------------


def test_npc_win_records_losses_once() -> None:
    """scon-wez (fixed): a lone seat beating an NPC star is charged its losses once."""
    game = generate_map(1)
    star = game.stars[5]
    star.owner, star.npc_ships = None, 2
    star.stationed_ships = {"p1": 3, "p2": 0}
    game, events = process_combat(game)
    assert events[0].attacker_losses == 1
    assert game.ships_lost_combat["p1"] == 1


# --- properties ------------------------------------------------------------


@given(_combat_setups())
def test_ship_ledger_per_phase(setup: _Setup) -> None:
    """Between consecutive snapshots every seat's ships change by exactly the
    ships produced minus the combat, hyperspace and rebellion losses recorded
    in that phase; and only the phase that owns a counter moves it."""
    trace = _run(setup)
    games = [("before", trace.before)] + [(s.phase, s.game) for s in trace.snapshots]
    owner_of = {
        "ships_produced": {"production"},
        "ships_lost_combat": {"combat"},
        "ships_lost_hyperspace": {"movement"},
        "ships_lost_rebellion": {"rebellions"},
    }
    for (_, prev), (phase, cur) in zip(games, games[1:]):
        for seat in cur.seats:
            delta = {
                k: getattr(cur, k)[seat] - getattr(prev, k)[seat]
                for k in (*_COUNTERS, "ships_produced")
            }
            for key, d in delta.items():
                assert d >= 0, (phase, seat, key)
                if phase not in owner_of[key]:
                    assert d == 0, (phase, seat, key, d)
            expected = delta["ships_produced"] - sum(delta[k] for k in _COUNTERS)
            actual = total_ships(cur, seat) - total_ships(prev, seat)
            assert actual == expected, (phase, seat, actual, expected)


@given(_combat_setups())
def test_combat_events_follow_spec(setup: _Setup) -> None:
    """Events and the resulting stars equal the spec's combat rules, evaluated
    on the state right after movement; the loss counters match the ships gone."""
    trace = _run(setup)
    pre, post = trace.phase("movement"), trace.phase("combat")
    seats = pre.seats

    expected_events: list[tuple] = []
    for star in pre.stars:
        events, final = _expected_star(star, seats)
        expected_events.extend(events)
        got = next(s for s in post.stars if s.id == star.id)
        assert (
            got.owner,
            tuple(got.stationed_ships.get(seat, 0) for seat in seats),
            got.npc_ships,
        ) == final, star.id
    assert [_event_tuple(e) for e in trace.combat_events] == expected_events
    # The planted decisive combat always shows up as an event.
    assert any(e.star_id == setup.planted for e in trace.combat_events)

    for e in trace.combat_events:
        assert e.attacker_survivors == e.attacker_ships - e.attacker_losses
        assert e.defender_survivors == e.defender_ships - e.defender_losses
        assert e.attacker != "combined" or e.combat_type == "npc"
    # Conservation per star: the ships a seat loses there are the losses its
    # duels record (a duel against the NPC charges the seat only).
    for star in pre.stars:
        got = next(s for s in post.stars if s.id == star.id)
        at_star = [e for e in trace.combat_events if e.star_id == star.id]
        for seat in seats:
            lost = sum(e.attacker_losses for e in at_star if e.attacker == seat)
            lost += sum(e.defender_losses for e in at_star if e.defender == seat)
            gone_here = star.stationed_ships.get(seat, 0) - got.stationed_ships.get(seat, 0)
            assert gone_here == lost, (star.id, seat)
    for seat in seats:
        gone = total_ships(pre, seat) - total_ships(post, seat)
        recorded = post.ships_lost_combat[seat] - pre.ships_lost_combat[seat]
        assert recorded == gone


@given(st.integers(min_value=0, max_value=60), st.integers(min_value=0, max_value=60))
def test_resolve_combat_rule(attacker: int, defender: int) -> None:
    """The winner loses ceil(loser/2), the loser everything, a tie destroys both."""
    r = combat.resolve_combat(attacker, defender)
    winner, al, dl, asv, dsv = _rule(attacker, defender)
    assert (r.winner, r.attacker_losses, r.defender_losses) == (winner, al, dl)
    assert (r.attacker_survivors, r.defender_survivors) == (asv, dsv)
    assert r.attacker_survivors >= 0 and r.defender_survivors >= 0
    assert r.attacker_losses + r.attacker_survivors == attacker
    assert r.defender_losses + r.defender_survivors == defender


@given(_combat_setups())
def test_no_negative_or_shared_stars_after_combat(setup: _Setup) -> None:
    """After combat no star has negative ships, none holds two seats' ships,
    and a star with ships is owned by the seat that holds them."""
    trace = _run(setup)
    game = trace.phase("combat")
    for star in game.stars:
        held = {seat: star.stationed_ships.get(seat, 0) for seat in game.seats}
        assert all(n >= 0 for n in held.values()) and star.npc_ships >= 0, star.id
        present = [seat for seat, n in held.items() if n > 0]
        assert len(present) <= 1, star.id
        if present:
            assert star.owner == present[0], star.id
        if star.owner is None and star.npc_ships > 0:
            assert not present, star.id
    assert all(f.ships > 0 for f in game.fleets)
