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

from hypothesis import assume, given
from hypothesis import strategies as st

from src.engine.diplomacy import BROADCAST, Message, OutgoingMessage
from src.engine.map_generator import generate_map
from src.engine.turn_executor import TurnExecutor
from src.env.observation import ObservedFleet, ObservedStar, build_observation
from src.models.fleet import Fleet
from src.models.game import Game
from src.models.order import Order
from src.utils.serialization import load_game, save_game
from tests.property.driver import canonical_state, step_turn
from tests.property.strategies import (
    new_games,
    placements,
    played_games,
    seeds,
    turn_messages,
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


def _fresh(seed: int, placement: Any, num_players: int = 2) -> Game:
    """A new game exactly as ``strategies.new_games`` (and ``GameEnv.reset``) builds it."""
    game = generate_map(seed, home_placement=placement, num_players=num_players)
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


def _expected_owner_seat(game: Game, star, seat: str) -> str | None:
    """``ObservedStar.owner_seat``: the owner's seat when the seat owns the star or
    has visited it and another seat owns it; otherwise None (``owner_seat`` is
    not part of ObservedStar equality, so it is checked on its own)."""
    if star.owner == seat:
        return seat
    if star.id in game.players[seat].visited_stars:
        return star.owner
    return None


def _check_messages(game: Game, seat: str) -> None:
    """Messages: delivered ones are last turn's, and a seat sees only messages
    it sent or received (a private message is invisible to everyone else)."""
    obs = build_observation(game, seat)
    last = [m for m in game.message_log if m.turn_sent == game.turn - 1]
    expected_received = (
        [m for m in last if seat in m.recipients] if game.is_alive(seat) else []
    )
    assert list(obs.messages_received) == expected_received
    assert list(obs.messages_sent) == [m for m in last if m.sender == seat]
    for m in (*obs.messages_received, *obs.messages_sent):
        assert m.sender == seat or seat in m.recipients, (seat, m)
        assert m.broadcast or m.sender == seat or m.recipients == (seat,), (seat, m)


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
    assert [s.owner_seat for s in obs.stars] == [
        _expected_owner_seat(game, s, seat) for s in sorted(game.stars, key=lambda s: s.id)
    ]
    assert obs.num_players == game.num_players
    assert obs.seats == game.seats
    assert obs.eliminated == game.eliminated
    assert obs.eliminations_last_turn == game.eliminations_last_turn
    _check_messages(game, seat)


@given(new_games(), st.data())
def test_observation_reveals_only_known_info(game, data):
    """Each seat sees, after every turn, only what it owns or has visited.

    Checked from the fresh game on (which always has unvisited stars), then
    after each of 0..4 turns of mixed valid and invalid orders.
    """
    for seat in game.seats:
        _check_observation(game, seat)
    for _ in range(data.draw(st.integers(0, 4), label="turns")):
        step_turn(
            game,
            data.draw(turn_orders(game, "any"), label="orders"),
            data.draw(turn_messages(game), label="messages"),
        )
        for seat in game.seats:
            _check_observation(game, seat)
        if game.winner is not None:
            break


def _hide_differently(data: st.DataObject, game: Game, seat: str) -> Game:
    """A copy of ``game`` that differs only in what ``seat`` must not see."""
    others = [x for x in game.seats if x != seat]
    hidden = copy.deepcopy(game)
    visited = hidden.players[seat].visited_stars
    star_ids = [s.id for s in hidden.stars]
    for star in hidden.stars:
        if star.owner == seat:
            continue
        # The other seats' ship counts at a star the seat does not own are never shown.
        for other in others:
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
        star.owner = data.draw(st.sampled_from([None, *others]), label="owner")
    for fleet in hidden.fleets:
        if fleet.owner != seat:
            fleet.ships = data.draw(st.integers(1, 99), label="other fleet ships")
            fleet.dest = data.draw(st.sampled_from(star_ids), label="other fleet dest")
            fleet.dist_remaining = data.draw(st.integers(1, 9), label="other fleet eta")
    for other in others:
        hidden.fleets.append(Fleet(f"{other}-hidden", other, 7, star_ids[0], star_ids[1], 3, None))
        hidden.players[other].visited_stars = set(
            data.draw(st.sets(st.sampled_from(star_ids)), label="other visited")
        ) | {hidden.players[other].home_star}
        hidden.order_errors[other] = ["a hidden error"]
        hidden.rebellions_last_turn.append({"star": star_ids[0], "owner": other, "outcome": "x"})
        hidden.hyperspace_losses_last_turn.append(
            {"fleet_id": f"{other}-hidden", "owner": other, "ships": 3}
        )
        # A duel between two other seats, at a star `seat` cannot have fought at.
        npc_target = "npc" if len(others) < 2 else next(o for o in others if o != other)
        hidden.combats_last_turn.append(
            {"star_id": "ZZ", "attacker": other, "defender": npc_target, "attacker_ships": 9}
        )
    # Private messages between other seats (and from them to eliminated seats are
    # impossible); `seat` is not party to them. Last turn's, so they would be
    # delivered if the seat were a party.
    for sender in others:
        for target in others:
            if target != sender and data.draw(st.booleans(), label="private message"):
                hidden.message_log.append(
                    Message(sender, (target,), False, "secret", hidden.turn - 1)
                )
    return hidden


@given(played_games(max_turns=5), st.data())
def test_observation_ignores_hidden_state(game, data):
    """Non-interference: changing only hidden state leaves the observation equal."""
    seat = data.draw(st.sampled_from(game.living_seats()), label="seat")
    before = build_observation(game, seat)
    hidden = _hide_differently(data, game, seat)
    after = build_observation(hidden, seat)
    assert after == before
    # owner_seat is not part of ObservedStar equality, so compare it on its own.
    assert [s.owner_seat for s in after.stars] == [s.owner_seat for s in before.stars]


# ---------------------------------------------------------------------------
# Combat reports
# ---------------------------------------------------------------------------


def _check_combat_reports(trace) -> None:
    game = trace.after
    seats = set(game.seats)
    movement = {s.id: s for s in trace.phase("movement").stars}
    for event in game.combats_last_turn:
        for named in {event["attacker"], event["defender"]} & seats:
            assert movement[event["star_id"]].stationed_ships.get(named, 0) > 0, (named, event)
    for seat in game.living_seats():
        # The oracle: a seat sees every duel record of a star where it fought (as
        # attacker or defender) in at least one duel this turn. Written here on
        # purpose (not player_participated_in_combat).
        fought_at = {
            e["star_id"]
            for e in game.combats_last_turn
            if seat in (e["attacker"], e["defender"])
        }
        expected = [e for e in game.combats_last_turn if e["star_id"] in fought_at]
        assert build_observation(game, seat).combats_last_turn == expected, seat
        # Never a star where the seat took no part (and had no ships).
        for e in build_observation(game, seat).combats_last_turn:
            assert e["star_id"] in fought_at


@given(played_games(max_turns=4), st.data())
def test_combat_reports_only_to_participants(game, data):
    """After every turn each seat gets exactly the combat reports of the stars it fought at.

    The first turn always holds a combat only ``seat`` is in: a planted
    ``seat`` fleet that arrives at an NPC star no other seat has ships at
    and sends nothing to.
    """
    seat = data.draw(st.sampled_from(game.living_seats()), label="seat")
    others = [x for x in game.living_seats() if x != seat]
    orders = data.draw(turn_orders(game), label="orders")
    busy = {o.to_star for x in others for o in orders[x]} | {
        f.dest for f in game.fleets if f.owner != seat and f.dist_remaining == 1
    }
    targets = [
        s.id
        for s in game.stars
        if s.owner is None
        and all(s.stationed_ships.get(x, 0) == 0 for x in others)
        and s.id not in busy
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
        e["star_id"] == target_id and {e["attacker"], e["defender"]} - {"npc"} == {seat}
        for e in game.combats_last_turn
    ), "the example must hold a combat only one seat is in"
    _check_combat_reports(trace)
    for other in others:
        assert not any(
            e["star_id"] == target_id for e in build_observation(game, other).combats_last_turn
        ), other

    for _ in range(data.draw(st.integers(0, 2), label="more turns")):
        if game.winner is not None:
            break
        _check_combat_reports(step_turn(game, data.draw(turn_orders(game), label="orders")))


# ---------------------------------------------------------------------------
# Determinism
# ---------------------------------------------------------------------------


@given(seeds(), placements(), st.integers(2, 4), st.data())
def test_same_seed_same_orders_same_game(seed, placement, num_players, data):
    """Two games from the same seed, fed the same orders and messages, stay equal
    after every turn."""
    game = _fresh(seed, placement, num_players)
    replay = _fresh(seed, placement, num_players)
    assert canonical_state(replay) == canonical_state(game)

    log: list[tuple[dict[str, list[Order]], dict[str, Any], dict[str, Any]]] = []
    for _ in range(data.draw(st.integers(1, 4), label="turns")):
        orders = data.draw(turn_orders(game, "any"), label="orders")
        messages = data.draw(turn_messages(game), label="messages")
        submitted = copy.deepcopy(orders)
        step_turn(game, orders, messages)
        log.append((submitted, messages, canonical_state(game)))
        if game.winner is not None:
            break

    for orders, messages, expected in log:
        step_turn(replay, orders, messages)
        assert canonical_state(replay) == expected


# ---------------------------------------------------------------------------
# Save / load
# ---------------------------------------------------------------------------


@given(played_games(max_turns=6))
def test_save_load_round_trip(game):
    """load_game(save_game(g)) equals g in everything serialization stores."""
    loaded = _save_load(game)
    assert _without(canonical_state(loaded), _NOT_SAVED) == _without(
        canonical_state(game), _NOT_SAVED
    )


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
    fleet and the turns carry messages (the saved log must come back), so the seat dice have been used before the save. Then the original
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
        step_turn(game, orders, data.draw(turn_messages(game), label="messages"))
        assume(game.winner is None)

    loaded = _save_load(game)
    assert loaded.message_log == game.message_log
    assert (loaded.num_players, loaded.eliminated) == (game.num_players, game.eliminated)
    for _ in range(data.draw(st.integers(1, 3), label="turns after load")):
        orders = data.draw(turn_orders(game), label="orders")
        messages = data.draw(turn_messages(game), label="messages")
        step_turn(loaded, copy.deepcopy(orders), messages)
        step_turn(game, orders, messages)
        assert canonical_state(loaded) == canonical_state(game)
        if game.winner is not None:
            break


@given(st.integers(2, 4), seeds())
def test_corner_assignments_survive_save_load(num_players, seed):
    game = generate_map(seed, home_placement="corners", num_players=num_players)
    assert game.corner_assignments is not None
    assert set(game.corner_assignments) == set(game.seats)
    assert _save_load(game).corner_assignments == game.corner_assignments


# ---------------------------------------------------------------------------
# Diplomacy
# ---------------------------------------------------------------------------


@given(new_games(num_players=st.integers(3, 4)), st.data())
def test_private_messages_visible_only_to_sender_and_recipient(game, data):
    """After every turn each seat's observation holds exactly the messages it sent
    or was addressed to (private ones only to their sender and recipient,
    broadcasts to every other living seat), and a private message between two
    other seats changes nothing in it."""
    for _ in range(data.draw(st.integers(1, 4), label="turns")):
        messages = data.draw(turn_messages(game), label="messages")
        step_turn(game, data.draw(turn_orders(game), label="orders"), messages)
        for seat in game.seats:
            _check_messages(game, seat)
        for m in game.message_log:
            if m.turn_sent != game.turn - 1 or m.broadcast:
                continue
            (target,) = m.recipients
            for bystander in game.living_seats():
                if bystander not in (m.sender, target):
                    obs = build_observation(game, bystander)
                    assert m not in obs.messages_received + obs.messages_sent
        if game.winner is not None:
            break


@given(new_games(num_players=st.integers(3, 4)), st.data())
def test_eliminated_seats_never_send_or_receive_after_they_fall(game, data):
    """A seat eliminated in turn T is neither sender nor recipient of any message
    sent after turn T, whatever the others try to send it (or it tries to send)."""
    for _ in range(data.draw(st.integers(2, 6), label="turns")):
        living = game.living_seats()
        orders = data.draw(turn_orders(game), label="orders")
        messages = data.draw(turn_messages(game), label="messages")
        # The fallen keep trying to talk and are still addressed.
        for fallen in game.eliminated:
            messages[fallen] = [OutgoingMessage(BROADCAST, "still here")]
            messages[living[0]].append(OutgoingMessage(fallen, "are you there?"))
        before = len(game.message_log)
        step_turn(game, orders, messages)
        for m in game.message_log[before:]:
            assert m.sender in living
            assert all(r in living for r in m.recipients)
        for fallen, turn in game.eliminated.items():
            for m in game.message_log:
                if m.turn_sent > turn:
                    assert m.sender != fallen and fallen not in m.recipients, (fallen, m)
        if game.winner is not None:
            break
