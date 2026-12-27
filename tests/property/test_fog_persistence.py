"""Fog of war, combat-report visibility, determinism and save/load properties
(scon-b2j, fog_persistence group).

The oracles are written here from the rules, not taken from the engine:
``build_observation`` must show a seat only what it owns or has visited, only
its own fleets and events, and only the combats it took part in; the same seed
and orders must give the same game; and ``save_game``/``load_game`` must keep
everything the game needs to continue exactly as it would have.

Files are written to absolute ``tempfile`` paths, never to the repo ``state/``
directory.
"""

from __future__ import annotations

import copy
import json
import tempfile
from pathlib import Path
from typing import Any

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

from src.engine.map_generator import generate_map
from src.engine.turn_executor import TurnExecutor
from src.env.observation import ObservedFleet, ObservedStar, build_observation
from src.models.fleet import Fleet
from src.models.game import Game
from src.models.order import Order
from src.utils.serialization import load_game, save_game
from tests.property.driver import canonical_state, step_turn
from tests.property.strategies import (
    SEATS,
    new_games,
    placements,
    played_games,
    seeds,
    turn_orders,
)

# Serialization does not store order_errors or the *_last_turn lists (they are
# rebuilt by the next turn's phases), so a plain round trip compares
# canonical_state without those keys.
_NOT_SAVED = (
    "order_errors",
    "combats_last_turn",
    "rebellions_last_turn",
    "hyperspace_losses_last_turn",
)
# scon-ipx: save_game/load_game drop corner_assignments (engine bug, see
# test_corner_assignments_survive_save_load). Excluded from every save/load
# comparison until that bead is fixed; nothing else is excluded for it.
_LOST_BY_SCON_IPX = ("corner_assignments",)


def _other(seat: str) -> str:
    return "p2" if seat == "p1" else "p1"


def _fresh(seed: int, placement: Any) -> Game:
    """A new game exactly as ``strategies.new_games`` (and ``GameEnv.reset``) builds it."""
    game = generate_map(seed, home_placement=placement)
    game, _, _, _ = TurnExecutor().execute_pre_turn_logic(game)
    return game


def _without(state: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    return {k: v for k, v in state.items() if k not in keys}


def _save_load(game: Game) -> Game:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp).resolve() / "game.json"
        assert path.is_absolute()
        save_game(game, str(path))
        return load_game(str(path))


# ---------------------------------------------------------------------------
# Fog of war
# ---------------------------------------------------------------------------


def _expected_star(game: Game, star, seat: str) -> ObservedStar:
    """What the rules let ``seat`` see of ``star``."""
    player = game.players[seat]
    homes = {p.home_star for p in game.players.values()}
    if star.owner == seat:
        return ObservedStar(
            id=star.id,
            name=star.name,
            x=star.x,
            y=star.y,
            visited=True,
            owner="me",
            base_ru=star.base_ru,
            ships=star.stationed_ships.get(seat, 0),
            is_home=star.id == player.home_star,
        )
    if star.id in player.visited_stars:
        if star.owner is not None:
            owner = "opponent"
        elif star.npc_ships > 0:
            owner = "npc"
        else:
            owner = None
        # Visited: RU and control are known; ship counts never are.
        return ObservedStar(
            id=star.id,
            name=star.name,
            x=star.x,
            y=star.y,
            visited=True,
            owner=owner,
            base_ru=star.base_ru,
            ships=None,
            is_home=star.id in homes,
        )
    # Never visited: only position and name.
    return ObservedStar(
        id=star.id,
        name=star.name,
        x=star.x,
        y=star.y,
        visited=False,
        owner=None,
        base_ru=None,
        ships=None,
        is_home=False,
    )


def _check_observation(game: Game, seat: str) -> None:
    obs = build_observation(game, seat)
    assert obs.player_id == seat
    assert obs.turn == game.turn
    assert obs.winner == game.winner
    assert obs.home_star == game.players[seat].home_star
    assert list(obs.stars) == [
        _expected_star(game, s, seat) for s in sorted(game.stars, key=lambda s: s.id)
    ]
    assert list(obs.fleets) == [
        ObservedFleet(
            f.id, f.ships, f.origin, f.dest, f.dist_remaining, game.turn + f.dist_remaining
        )
        for f in game.fleets
        if f.owner == seat
    ]
    assert obs.rebellions_last_turn == [r for r in game.rebellions_last_turn if r["owner"] == seat]
    assert obs.hyperspace_losses_last_turn == [
        h for h in game.hyperspace_losses_last_turn if h["owner"] == seat
    ]
    assert obs.order_errors == list(game.order_errors.get(seat, []))


@given(new_games(), st.data())
def test_observation_reveals_only_known_info(game, data):
    """Each seat sees, after every turn, only what it owns or has visited.

    Checked from the fresh game on (which always has unvisited stars), then
    after each of 0..4 turns of mixed valid and invalid orders.
    """
    for seat in SEATS:
        _check_observation(game, seat)
    for _ in range(data.draw(st.integers(0, 4), label="turns")):
        step_turn(game, data.draw(turn_orders(game, "any"), label="orders"))
        for seat in SEATS:
            _check_observation(game, seat)
        if game.winner is not None:
            break


def _hide_differently(data: st.DataObject, game: Game, seat: str) -> Game:
    """A copy of ``game`` that differs only in what ``seat`` must not see."""
    other = _other(seat)
    hidden = copy.deepcopy(game)
    visited = hidden.players[seat].visited_stars
    star_ids = [s.id for s in hidden.stars]
    for star in hidden.stars:
        if star.owner == seat:
            continue
        # The other seat's ship count at a star the seat does not own is never shown.
        star.stationed_ships[other] = data.draw(st.integers(0, 40), label="other ships")
        if star.id in visited:
            # Visited: the NPC garrison size is hidden (only whether there is one).
            if star.owner is None and star.npc_ships > 0:
                star.npc_ships = data.draw(st.integers(1, 40), label="npc ships")
            continue
        # Never visited: RU, garrison and owner are all hidden.
        star.base_ru = data.draw(
            st.sampled_from([v for v in (1, 2, 3, 4) if v != star.base_ru]), label="ru"
        )
        star.npc_ships = data.draw(st.integers(0, 40), label="npc ships")
        star.owner = data.draw(st.sampled_from([None, other]), label="owner")
    for fleet in hidden.fleets:
        if fleet.owner == other:
            fleet.ships = data.draw(st.integers(1, 99), label="other fleet ships")
            fleet.dest = data.draw(st.sampled_from(star_ids), label="other fleet dest")
            fleet.dist_remaining = data.draw(st.integers(1, 9), label="other fleet eta")
    hidden.fleets.append(Fleet(f"{other}-hidden", other, 7, star_ids[0], star_ids[1], 3, None))
    hidden.players[other].visited_stars = set(
        data.draw(st.sets(st.sampled_from(star_ids)), label="other visited")
    ) | {hidden.players[other].home_star}
    hidden.order_errors[other] = ["a hidden error"]
    hidden.rebellions_last_turn.append({"star": star_ids[0], "owner": other, "outcome": "x"})
    hidden.hyperspace_losses_last_turn.append(
        {"fleet_id": f"{other}-hidden", "owner": other, "ships": 3}
    )
    hidden.combats_last_turn.append(
        {"star_id": star_ids[0], "attacker": other, "defender": "npc", "attacker_ships": 9}
    )
    return hidden


@given(played_games(max_turns=5), st.sampled_from(SEATS), st.data())
def test_observation_ignores_hidden_state(game, seat, data):
    """Non-interference: changing only hidden state leaves the observation equal."""
    before = build_observation(game, seat)
    hidden = _hide_differently(data, game, seat)
    assert build_observation(hidden, seat) == before


# ---------------------------------------------------------------------------
# Combat reports
# ---------------------------------------------------------------------------


def _named_seats(event: dict[str, Any]) -> set[str]:
    if event["attacker"] == "combined":
        return set(SEATS)
    return {event["attacker"], event["defender"]} & set(SEATS)


def _check_combat_reports(trace) -> None:
    game = trace.after
    movement = {s.id: s for s in trace.phase("movement").stars}
    for event in game.combats_last_turn:
        for named in _named_seats(event):
            assert movement[event["star_id"]].stationed_ships.get(named, 0) > 0, (named, event)
    for seat in SEATS:
        # The oracle: the seat attacked, defended, or attacked an NPC together with
        # the other seat. Written here on purpose (not player_participated_in_combat).
        expected = [
            e
            for e in game.combats_last_turn
            if e["attacker"] == seat or e["defender"] == seat or e["attacker"] == "combined"
        ]
        assert build_observation(game, seat).combats_last_turn == expected


@given(played_games(max_turns=4), st.sampled_from(SEATS), st.data())
def test_combat_reports_only_to_participants(game, seat, data):
    """After every turn each seat gets exactly the combat reports it took part in.

    The first turn always holds a combat only ``seat`` is in: a planted
    ``seat`` fleet that arrives at an NPC star the other seat has no ships at
    and sends nothing to.
    """
    other = _other(seat)
    orders = data.draw(turn_orders(game), label="orders")
    busy = {o.to_star for o in orders[other]} | {
        f.dest for f in game.fleets if f.owner == other and f.dist_remaining == 1
    }
    targets = [
        s.id
        for s in game.stars
        if s.owner is None and s.stationed_ships.get(other, 0) == 0 and s.id not in busy
    ]
    assume(targets)
    target_id = data.draw(st.sampled_from(sorted(targets)), label="target")
    target = next(s for s in game.stars if s.id == target_id)
    target.npc_ships = max(target.npc_ships, 1)
    # origin == dest: zero journey distance, so the hyperspace risk is 0 and the
    # fleet always arrives this turn.
    game.fleets.append(
        Fleet(
            id=f"{seat}-planted",
            owner=seat,
            ships=data.draw(st.integers(1, 12), label="planted ships"),
            origin=target_id,
            dest=target_id,
            dist_remaining=1,
            rationale=None,
        )
    )

    trace = step_turn(game, orders)
    assert any(
        e["star_id"] == target_id and _named_seats(e) == {seat} for e in game.combats_last_turn
    ), "the example must hold a combat only one seat is in"
    _check_combat_reports(trace)

    for _ in range(data.draw(st.integers(0, 2), label="more turns")):
        if game.winner is not None:
            break
        _check_combat_reports(step_turn(game, data.draw(turn_orders(game), label="orders")))


# ---------------------------------------------------------------------------
# Determinism
# ---------------------------------------------------------------------------


@given(seeds(), placements(), st.data())
def test_same_seed_same_orders_same_game(seed, placement, data):
    """Two games from the same seed, fed the same orders, stay equal after every turn."""
    game = _fresh(seed, placement)
    replay = _fresh(seed, placement)
    assert canonical_state(replay) == canonical_state(game)

    log: list[tuple[dict[str, list[Order]], dict[str, Any]]] = []
    for _ in range(data.draw(st.integers(1, 4), label="turns")):
        orders = data.draw(turn_orders(game, "any"), label="orders")
        submitted = copy.deepcopy(orders)
        step_turn(game, orders)
        log.append((submitted, canonical_state(game)))
        if game.winner is not None:
            break

    for orders, expected in log:
        step_turn(replay, orders)
        assert canonical_state(replay) == expected


# ---------------------------------------------------------------------------
# Save / load
# ---------------------------------------------------------------------------


@given(played_games(max_turns=6))
def test_save_load_round_trip(game):
    """load_game(save_game(g)) equals g in everything serialization stores."""
    loaded = _save_load(game)
    skip = _NOT_SAVED + _LOST_BY_SCON_IPX
    assert _without(canonical_state(loaded), skip) == _without(canonical_state(game), skip)


def _visited_as_sets(data: dict[str, Any]) -> dict[str, Any]:
    for player in data["players"].values():
        player["visited_stars"] = set(player["visited_stars"])
    return data


@given(played_games(max_turns=6))
def test_save_load_save_is_stable(game):
    """save_game -> load_game -> save_game: both files parse to equal JSON.

    Each player's visited_stars is compared as a set: it is a set in the
    model, so its list order in the file is not part of the content.
    """
    with tempfile.TemporaryDirectory() as tmp:
        first = Path(tmp).resolve() / "first.json"
        second = Path(tmp).resolve() / "second.json"
        assert first.is_absolute() and second.is_absolute()
        save_game(game, str(first))
        save_game(load_game(str(first)), str(second))
        with open(first) as f:
            first_data = json.load(f)
        with open(second) as f:
            second_data = json.load(f)
    assert _visited_as_sets(second_data) == _visited_as_sets(first_data)


@given(new_games(), st.data())
def test_save_load_mid_game_continuation(game, data):
    """A game saved and loaded mid-game plays on exactly like the original.

    The game first plays 1..3 turns, the first of which always sends a p1
    fleet, so the seat dice have been used before the save. Then the original
    and the loaded copy get the same orders for 1..3 turns and must stay equal
    after every turn (the not-saved *_last_turn lists and order_errors are
    rebuilt by each turn, so they are compared too).
    """
    for i in range(data.draw(st.integers(1, 3), label="turns before save")):
        orders = data.draw(turn_orders(game), label="orders")
        if i == 0 and not orders["p1"]:
            home = game.players["p1"].home_star
            dest = data.draw(st.sampled_from([s.id for s in game.stars if s.id != home]))
            orders["p1"] = [Order(home, dest, 1)]
        step_turn(game, orders)
        assume(game.winner is None)

    loaded = _save_load(game)
    for _ in range(data.draw(st.integers(1, 3), label="turns after load")):
        orders = data.draw(turn_orders(game), label="orders")
        step_turn(loaded, copy.deepcopy(orders))
        step_turn(game, orders)
        assert _without(canonical_state(loaded), _LOST_BY_SCON_IPX) == _without(
            canonical_state(game), _LOST_BY_SCON_IPX
        )
        if game.winner is not None:
            break


@pytest.mark.xfail(strict=True, reason="scon-ipx: save_game/load_game drop corner_assignments")
def test_corner_assignments_survive_save_load():
    game = generate_map(1, home_placement="corners")
    assert game.corner_assignments is not None
    assert _save_load(game).corner_assignments == game.corner_assignments
