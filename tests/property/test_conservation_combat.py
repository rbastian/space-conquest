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

import pytest
from hypothesis import given
from hypothesis import strategies as st

import src.engine.combat as combat
from src.engine.combat import process_combat
from src.engine.map_generator import generate_map
from src.models.game import Game
from tests.property.driver import TurnTrace, step_turn, total_ships
from tests.property.strategies import SEATS, played_games, turn_orders

_COUNTERS = ("ships_lost_combat", "ships_lost_hyperspace", "ships_lost_rebellion")


# --- strategy -------------------------------------------------------------


@dataclass
class _Setup:
    game: Game
    orders: dict
    planted: str  # id of the star holding the guaranteed odd-loser combat


def _inject(
    game: Game, star_id: str, kind: str, p1: int, p2: int, npc: int, owner: str | None
) -> None:
    star = next(s for s in game.stars if s.id == star_id)
    star.owner = owner
    star.npc_ships = npc
    star.stationed_ships = {"p1": p1, "p2": p2}


@st.composite
def _combat_setups(draw: st.DrawFn) -> _Setup:
    game = draw(played_games(max_turns=3))
    orders = draw(turn_orders(game))
    homes = {p.home_star for p in game.players.values()}
    busy = {o.from_star for seat in SEATS for o in orders[seat]} | {f.dest for f in game.fleets}
    free = [s.id for s in game.stars if s.id not in homes and s.id not in busy]

    planted = draw(st.sampled_from(free))
    loser = draw(st.sampled_from([1, 3, 5, 7, 9]))
    winner = loser + draw(st.integers(min_value=1, max_value=6))
    big = draw(st.sampled_from(SEATS))  # the seat with the larger force
    small = "p2" if big == "p1" else "p1"
    ships = {big: winner, small: loser}
    scenario = draw(st.sampled_from(["pvp_owned", "pvp_unowned", "npc_both", "npc_single"]))
    npc = draw(st.integers(min_value=1, max_value=6))
    if scenario == "pvp_owned":
        # The defender holds the star; the other seat arrived.
        _inject(game, planted, scenario, ships["p1"], ships["p2"], 0, draw(st.sampled_from(SEATS)))
    elif scenario == "pvp_unowned":
        _inject(game, planted, scenario, ships["p1"], ships["p2"], 0, None)
    elif scenario == "npc_both":
        _inject(game, planted, scenario, ships["p1"], ships["p2"], npc, None)
    else:
        # One seat alone beats an NPC garrison whose (odd) size is the loser's.
        mine = {"p1": 0, "p2": 0}
        mine[big] = winner
        _inject(game, planted, scenario, mine["p1"], mine["p2"], loser, None)

    others = [sid for sid in free if sid != planted]
    for _ in range(draw(st.integers(min_value=0, max_value=2))):
        if not others:
            break
        sid = others.pop(draw(st.integers(min_value=0, max_value=len(others) - 1)))
        _inject(
            game,
            sid,
            "extra",
            draw(st.integers(min_value=0, max_value=8)),
            draw(st.integers(min_value=0, max_value=8)),
            draw(st.integers(min_value=0, max_value=6)),
            draw(st.sampled_from([None, "p1", "p2"])),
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


def _expected_star(star) -> tuple[list[tuple], tuple]:
    """Events (as tuples) and final (owner, p1, p2, npc) for one star, per the spec."""
    p = {"p1": star.stationed_ships.get("p1", 0), "p2": star.stationed_ships.get("p2", 0)}
    owner, npc = star.owner, star.npc_ships
    events: list[tuple] = []

    def pvp() -> None:
        nonlocal owner
        if p["p1"] == 0 or p["p2"] == 0:
            if p["p1"] > 0:
                owner = "p1"
            elif p["p2"] > 0:
                owner = "p2"
            return
        before = owner
        simultaneous = before is None
        att = "p1" if before in (None, "p2") else "p2"
        dfn = "p2" if att == "p1" else "p1"
        w, al, dl, asv, dsv = _rule(p[att], p[dfn])
        events.append(("pvp", att, dfn, p[att], p[dfn], w, asv, dsv, al, dl, before, simultaneous))
        if w == "attacker":
            p[att], p[dfn], owner = asv, 0, att
        elif w == "defender":
            p[att], p[dfn], owner = 0, dsv, dfn
        else:
            p["p1"] = p["p2"] = 0
            owner = None

    def npc_fight() -> None:
        nonlocal owner, npc
        total = p["p1"] + p["p2"]
        if total == 0:
            return
        label = "p1" if p["p1"] > 0 else "p2"
        w, al, dl, asv, dsv = _rule(total, npc)
        events.append(("npc", label, "npc", total, npc, w, asv, dsv, al, dl, None, False))
        if w == "attacker":
            npc = 0
            p[label], owner = asv, label
        else:
            npc = dsv
            p["p1"] = p["p2"] = 0
            owner = None

    is_npc = star.owner is None and star.npc_ships > 0
    if is_npc and p["p1"] > 0 and p["p2"] > 0:
        pvp()
        if events and events[0][5] is not None:
            npc_fight()
        else:
            owner = None
            p["p1"] = p["p2"] = 0
    else:
        if is_npc:
            npc_fight()
        pvp()
    return events, (owner, p["p1"], p["p2"], npc)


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


def _lone_npc_win(trace: TurnTrace, seat: str) -> bool:
    """True when ``seat`` alone beat an NPC star with losses this turn.

    scon-wez: the engine charges those losses to ``ships_lost_combat`` twice.
    The ledger properties skip only that seat's ``ships_lost_combat`` check in
    the combat phase of such a turn, so they hold whether or not scon-wez is
    fixed (the xfail case below pins the bug). The seat's ships themselves are
    still checked against the spec by ``test_combat_events_follow_spec``.
    Remove this exclusion when scon-wez is fixed.
    """
    return any(
        e.combat_type == "npc"
        and e.winner == "attacker"
        and e.attacker == seat
        and e.attacker_losses > 0
        for e in trace.combat_events
    )


def _run(setup: _Setup) -> TurnTrace:
    return step_turn(setup.game, setup.orders)


# --- known engine bugs ----------------------------------------------------


@pytest.mark.xfail(
    strict=True, reason="scon-wez: lone seat beating an NPC star is charged its losses twice"
)
def test_npc_win_records_losses_once() -> None:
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
        for seat in SEATS:
            delta = {
                k: getattr(cur, k)[seat] - getattr(prev, k)[seat]
                for k in (*_COUNTERS, "ships_produced")
            }
            for key, d in delta.items():
                assert d >= 0, (phase, seat, key)
                if phase not in owner_of[key]:
                    assert d == 0, (phase, seat, key, d)
            if phase == "combat" and _lone_npc_win(trace, seat):
                continue  # scon-wez: ships_lost_combat is double-counted here
            expected = delta["ships_produced"] - sum(delta[k] for k in _COUNTERS)
            actual = total_ships(cur, seat) - total_ships(prev, seat)
            assert actual == expected, (phase, seat, actual, expected)


@given(_combat_setups())
def test_combat_events_follow_spec(setup: _Setup) -> None:
    """Events and the resulting stars equal the spec's combat rules, evaluated
    on the state right after movement; the loss counters match the ships gone."""
    trace = _run(setup)
    pre, post = trace.phase("movement"), trace.phase("combat")

    expected_events: list[tuple] = []
    for star in pre.stars:
        events, final = _expected_star(star)
        expected_events.extend(events)
        got = next(s for s in post.stars if s.id == star.id)
        assert (
            got.owner,
            got.stationed_ships.get("p1", 0),
            got.stationed_ships.get("p2", 0),
            got.npc_ships,
        ) == final, star.id
    assert [_event_tuple(e) for e in trace.combat_events] == expected_events
    # The planted decisive combat always shows up as an event.
    assert any(e.star_id == setup.planted for e in trace.combat_events)

    for e in trace.combat_events:
        assert e.attacker_survivors == e.attacker_ships - e.attacker_losses
        assert e.defender_survivors == e.defender_ships - e.defender_losses
        assert e.attacker != "combined" or e.combat_type == "npc"
    for seat in SEATS:
        if _lone_npc_win(trace, seat):
            continue  # scon-wez: ships_lost_combat is double-counted here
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
    """After combat no star has negative ships, none holds both seats' ships,
    and a star with ships is owned by the seat that holds them."""
    trace = _run(setup)
    game = trace.phase("combat")
    for star in game.stars:
        p1 = star.stationed_ships.get("p1", 0)
        p2 = star.stationed_ships.get("p2", 0)
        assert p1 >= 0 and p2 >= 0 and star.npc_ships >= 0, star.id
        assert not (p1 > 0 and p2 > 0), star.id
        if p1 > 0:
            assert star.owner == "p1", star.id
        if p2 > 0:
            assert star.owner == "p2", star.id
        if star.owner is None and star.npc_ships > 0:
            assert p1 == 0 and p2 == 0, star.id
    assert all(f.ships > 0 for f in game.fleets)
