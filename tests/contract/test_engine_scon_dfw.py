"""Contract tests for the scon-dfw engine piece (seats, map, combat, elimination,
victory, rewards, diplomacy, observation, saves). See specs/multiplayer_contract.md.

The golden test pins 2-player behaviour recorded on main before the epic
(tests/contract/golden/two_player_games.json): same seed, placement and bot
orders must give the same canonical state after every step.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from pathlib import Path

import pytest

from src.engine.combat import resolve_star_battle
from src.engine.diplomacy import (
    BROADCAST,
    MAX_MESSAGE_CHARS,
    Message,
    OutgoingMessage,
    message_from_dict,
    message_to_dict,
    messages_delivered,
    submit_messages,
)
from src.engine.map_generator import generate_map
from src.engine.outcome import game_outcome
from src.engine.seats import SEAT_IDS, board_size, seat_ids
from src.engine.turn_executor import TurnExecutor
from src.env.controller import collect_outgoing_messages
from src.env.game_env import GameEnv
from src.env.observation import build_observation, observation_to_dict
from src.models.fleet import Fleet
from src.models.game import Game
from src.models.player import Player
from src.models.star import Star
from src.players.registry import create_controller
from src.utils.serialization import load_game, save_game
from tests.property.driver import canonical_state

GOLDEN = Path(__file__).parent / "golden" / "two_player_games.json"


# --- helpers -----------------------------------------------------------------


def star(sid, x, y, owner=None, ships=None, npc=0, ru=2) -> Star:
    return Star(
        id=sid,
        name=f"Star {sid}",
        x=x,
        y=y,
        base_ru=ru,
        owner=owner,
        npc_ships=npc,
        stationed_ships=dict(ships or {}),
    )


def three_player_game(turn: int = 5) -> Game:
    """p1 home A, p2 home B, p3 home C; p1 also owns D (garrison 5, RU 2)."""
    game = Game(seed=1, turn=turn, num_players=3)
    game.stars = [
        star("A", 0, 0, "p1", {"p1": 6}, ru=4),
        star("B", 11, 0, "p2", {"p2": 6}, ru=4),
        star("C", 0, 9, "p3", {"p3": 6}, ru=4),
        star("D", 3, 3, "p1", {"p1": 5}),
        star("E", 6, 6, None, {}, npc=2),
    ]
    game.players = {
        "p1": Player(id="p1", home_star="A", visited_stars={"A", "D"}),
        "p2": Player(id="p2", home_star="B", visited_stars={"B"}),
        "p3": Player(id="p3", home_star="C", visited_stars={"C"}),
    }
    return game


def by_id(game: Game, sid: str) -> Star:
    return next(s for s in game.stars if s.id == sid)


def env_with(game: Game) -> GameEnv:
    env = GameEnv(num_players=game.num_players, max_turns=150)
    env.reset(seed=game.seed)
    env.game = game
    env.agents = list(game.living_seats())
    return env


# --- 1. golden 2-player compatibility ------------------------------------------


def _state_hash(state: dict, keys: list[str]) -> str:
    sub = {k: state[k] for k in keys}
    return hashlib.sha256(json.dumps(sub, sort_keys=True).encode()).hexdigest()


@pytest.mark.parametrize("index", [0, 1, 2])
def test_golden_two_player_game_is_byte_identical(index):
    golden = json.loads(GOLDEN.read_text())[index]
    keys = sorted(golden["final_state"])  # only the keys recorded before the epic
    specs = golden["specs"]
    seed = golden["seed"]
    env = GameEnv(
        max_turns=golden["max_turns"],
        home_placement=golden["home_placement"],
        controller_specs=specs,
    )
    ctrls = {pid: create_controller(specs[pid], seed=seed) for pid in ("p1", "p2")}
    for pid, c in ctrls.items():
        reset = getattr(c, "reset", None)
        if callable(reset):
            reset(pid, seed)
    obs, _ = env.reset(seed=seed)
    hashes, rewards_log = [], []
    while env.agents:
        orders = {pid: ctrls[pid].get_orders(obs[pid]) for pid in ("p1", "p2")}
        obs, rewards, _, _, _ = env.step(orders)
        hashes.append(_state_hash(canonical_state(env.game), keys))
        rewards_log.append([rewards["p1"], rewards["p2"]])
    final = canonical_state(env.game)
    assert {k: final[k] for k in keys} == golden["final_state"]
    assert hashes == golden["state_sha256_per_step"]
    assert rewards_log == golden["rewards_per_step"]
    assert env.game.winner == golden["winner"]


def test_default_game_is_two_player_as_before():
    game = Game(seed=5, turn=0)
    assert game.num_players == 2
    assert game.seats == ("p1", "p2")
    assert set(game.fleet_counter) == {"p1", "p2"}
    assert set(game.ships_produced) == {"p1", "p2"}
    assert set(game.seat_rng) == {"p1", "p2"}
    assert game.eliminated == {}
    assert game.message_log == []
    assert game.living_seats() == ("p1", "p2")


# --- 2. seats and map ----------------------------------------------------------


def test_seat_ids_and_board_size():
    assert SEAT_IDS == ("p1", "p2", "p3", "p4")
    assert seat_ids(2) == ("p1", "p2")
    assert seat_ids(4) == ("p1", "p2", "p3", "p4")
    assert board_size(2) == (12, 10, 18)
    assert board_size(3) == (14, 12, 26)
    assert board_size(4) == (14, 12, 26)
    for bad in (1, 5):
        with pytest.raises(ValueError):
            seat_ids(bad)
        with pytest.raises(ValueError):
            board_size(bad)


def test_seat_rng_streams_keep_p1_p2_and_add_distinct_p3_p4():
    two = Game(seed=9, turn=0)
    four = Game(seed=9, turn=0, num_players=4)
    assert four.seats == SEAT_IDS
    for pid in ("p1", "p2"):
        assert four.seat_rng[pid].get_state() == two.seat_rng[pid].get_state()
    draws = {pid: [four.seat_rng[pid].random() for _ in range(5)] for pid in SEAT_IDS}
    assert len({tuple(v) for v in draws.values()}) == 4
    with pytest.raises(ValueError):
        Game(seed=9, turn=0, num_players=5)


@pytest.mark.parametrize("n", [3, 4])
@pytest.mark.parametrize("placement", ["corners", "random"])
@pytest.mark.parametrize("seed", [1, 2, 3, 17, 99])
def test_three_and_four_player_maps(n, placement, seed):
    game = generate_map(seed, home_placement=placement, num_players=n)
    assert game.num_players == n
    assert sorted(game.players) == list(seat_ids(n))
    assert sorted(s.id for s in game.stars) == [chr(ord("A") + i) for i in range(26)]
    assert all(0 <= s.x < 14 and 0 <= s.y < 12 for s in game.stars)
    assert len({(s.x, s.y) for s in game.stars}) == 26
    homes = [by_id(game, game.players[pid].home_star) for pid in seat_ids(n)]
    assert all(h.owner == pid for h, pid in zip(homes, seat_ids(n), strict=True))
    assert game.corner_assignments is not None
    corners = [game.corner_assignments[pid] for pid in seat_ids(n)]
    assert len(set(corners)) == n
    assert set(corners) <= {(0, 0), (13, 0), (0, 11), (13, 11)}


def test_two_player_map_unchanged_by_num_players_argument():
    assert canonical_state(generate_map(42, num_players=2)) == canonical_state(generate_map(42))


# --- 3. combat -----------------------------------------------------------------


def _duels(outcome):
    return [
        (d.attacker, d.defender, d.attacker_ships, d.defender_ships, d.result.winner)
        for d in outcome.duels
    ]


def test_holder_wins_every_duel():
    out = resolve_star_battle("p1", 10, {"p2": 3, "p3": 4})
    # Largest attacker first: p3 (4) then p2 (3).
    assert _duels(out) == [("p3", "p1", 4, 10, "defender"), ("p2", "p1", 3, 8, "defender")]
    assert (out.survivor, out.survivor_ships) == ("p1", 6)


def test_holder_falls_then_attackers_fight_the_new_holder():
    out = resolve_star_battle("p1", 3, {"p2": 8, "p3": 5})
    # p2 (8) beats p1 (3): 8 - 2 = 6. p3 (5) attacks p2 (6): p2 wins, 6 - 3 = 3.
    assert _duels(out) == [("p2", "p1", 8, 3, "attacker"), ("p3", "p2", 5, 6, "defender")]
    assert (out.survivor, out.survivor_ships) == ("p2", 3)


def test_seat_order_breaks_ties_between_equal_attackers():
    out = resolve_star_battle("p1", 2, {"p4": 5, "p3": 5})
    assert out.duels[0].attacker == "p3"
    assert out.duels[1].attacker == "p4"


def test_all_destroyed_tie_leaves_nobody():
    out = resolve_star_battle("p1", 4, {"p2": 4})
    assert _duels(out) == [("p2", "p1", 4, 4, None)]
    assert (out.survivor, out.survivor_ships) == (None, 0)


def test_holder_destroyed_by_tie_then_largest_remaining_holds():
    out = resolve_star_battle("p1", 6, {"p2": 6, "p3": 2})
    # p2 vs p1 tie; p3 is the only one left and holds without a fight.
    assert _duels(out) == [("p2", "p1", 6, 6, None)]
    assert (out.survivor, out.survivor_ships) == ("p3", 2)


def test_no_holder_two_largest_fight_first_with_seat_order_labels():
    out = resolve_star_battle(None, 0, {"p1": 3, "p2": 7, "p3": 5})
    # p2 (7) holds, p3 (5) fights it: lower seat p2 is labelled attacker.
    # p2 wins with 7 - 3 = 4; then p1 (3) attacks holder p2 (4): p2 wins, 4 - 2 = 2.
    assert _duels(out) == [("p2", "p3", 7, 5, "attacker"), ("p1", "p2", 3, 4, "defender")]
    assert (out.survivor, out.survivor_ships) == ("p2", 2)


def test_npc_holder_attackers_fight_each_other_first():
    out = resolve_star_battle("npc", 2, {"p1": 5, "p2": 3, "p3": 1})
    # p1 (5) vs p2 (3): p1 wins 5 - 2 = 3. p3 (1) attacks p1 (3): 3 - 1 = 2. p1 (2) vs npc (2): tie.
    assert _duels(out) == [
        ("p1", "p2", 5, 3, "attacker"),
        ("p3", "p1", 1, 3, "defender"),
        ("p1", "npc", 2, 2, None),
    ]
    assert (out.survivor, out.survivor_ships) == (None, 0)


def test_npc_holder_keeps_star_when_attackers_annihilate():
    out = resolve_star_battle("npc", 4, {"p1": 3, "p2": 3})
    assert _duels(out) == [("p1", "p2", 3, 3, None)]
    assert (out.survivor, out.survivor_ships) == ("npc", 4)


def test_two_player_simultaneous_arrival_labels_match_today():
    out = resolve_star_battle(None, 0, {"p1": 3, "p2": 5})
    assert _duels(out) == [("p1", "p2", 3, 5, "defender")]


def test_process_combat_three_owners_one_event_per_duel():
    game = three_player_game()
    by_id(game, "A").stationed_ships.update({"p2": 8, "p3": 5})
    by_id(game, "A").stationed_ships["p1"] = 3
    game, events = TurnExecutor().execute_phase_combat(game, [])
    at_a = [e for e in events if e.star_id == "A"]
    assert [(e.attacker, e.defender, e.winner) for e in at_a] == [
        ("p2", "p1", "attacker"),
        ("p3", "p2", "defender"),
    ]
    assert by_id(game, "A").owner == "p2"
    assert by_id(game, "A").stationed_ships.get("p2") == 3
    assert not by_id(game, "A").stationed_ships.get("p1")
    assert not by_id(game, "A").stationed_ships.get("p3")
    assert game.ships_lost_combat["p1"] == 3
    assert game.ships_lost_combat["p2"] == 5
    assert game.ships_lost_combat["p3"] == 5


# --- 4. elimination and victory -------------------------------------------------


def _capture_p1_home(game: Game) -> None:
    by_id(game, "A").stationed_ships.update({"p1": 1, "p2": 10})
    game.fleets.append(Fleet("p1-001", "p1", 4, "D", "E", 3, None))


def test_elimination_cleanup_when_game_continues():
    game = three_player_game()
    _capture_p1_home(game)
    env = env_with(game)
    obs, rewards, terms, _, _ = env.step({})
    game = env.game
    assert game.eliminated == {"p1": 5}
    assert game.winner is None
    assert by_id(game, "A").owner == "p2"
    d = by_id(game, "D")
    assert d.owner is None and d.npc_ships == 5 and not d.stationed_ships.get("p1")
    assert not [f for f in game.fleets if f.owner == "p1"]
    assert game.eliminations_last_turn == [
        {"seat": "p1", "captor": "p2", "home_star": "A", "turn": 5}
    ]
    assert rewards == {"p1": -1.0, "p2": 0.0, "p3": 0.0}
    assert terms["p1"] is True and terms["p2"] is False
    assert env.agents == ["p2", "p3"]
    assert set(obs) == {"p1", "p2", "p3"}
    assert game.living_seats() == ("p2", "p3")
    # The eliminated seat's orders are ignored from now on.
    _, rewards2, _, _, _ = env.step({"p1": []})
    assert set(rewards2) == {"p2", "p3"}


def test_last_player_standing_wins_and_final_state_is_not_cleaned():
    game = three_player_game()
    game.eliminated = {"p3": 2}
    by_id(game, "C").owner = "p2"
    by_id(game, "C").stationed_ships = {"p2": 3}
    _capture_p1_home(game)
    env = env_with(game)
    _, rewards, terms, _, _ = env.step({})
    assert env.game.winner == "p2"
    assert rewards == {"p1": -1.0, "p2": 1.0}
    assert all(terms.values())
    assert env.agents == []
    # Clarification 2: no cleanup on the deciding turn.
    assert by_id(env.game, "D").owner == "p1"
    outcome = game_outcome(env.game)
    assert outcome.winner == "p2"
    assert outcome.results == {"p1": "loss", "p2": "win", "p3": "loss"}


def test_simultaneous_eliminations_each_captor_takes_its_home():
    game = Game(seed=1, turn=4, num_players=4)
    game.stars = [
        star("A", 0, 0, "p1", {"p1": 1, "p2": 9}, ru=4),
        star("B", 11, 0, "p2", {"p2": 6}, ru=4),
        star("C", 0, 9, "p3", {"p3": 1, "p4": 9}, ru=4),
        star("D", 11, 9, "p4", {"p4": 6}, ru=4),
        star("E", 5, 5, "p1", {"p1": 4}),
    ]
    game.players = {
        pid: Player(id=pid, home_star=h) for pid, h in zip(SEAT_IDS, "ABCD", strict=True)
    }
    env = env_with(game)
    _, rewards, _, _, _ = env.step({})
    assert env.game.eliminated == {"p1": 4, "p3": 4}
    assert by_id(env.game, "A").owner == "p2"
    assert by_id(env.game, "C").owner == "p4"
    assert by_id(env.game, "E").owner is None and by_id(env.game, "E").npc_ships == 4
    assert env.game.winner is None
    assert rewards == {"p1": -1.0, "p2": 0.0, "p3": -1.0, "p4": 0.0}


def test_everyone_left_falling_together_is_a_draw_among_them():
    game = Game(seed=1, turn=8, num_players=3)
    game.stars = [
        star("A", 0, 0, "p1", {"p1": 1, "p2": 9}, ru=4),
        star("B", 11, 0, "p2", {"p2": 1, "p1": 9}, ru=4),
        star("C", 0, 9, "p1", {"p1": 2}, ru=4),
    ]
    game.players = {
        pid: Player(id=pid, home_star=h) for pid, h in zip(SEAT_IDS, "ABC", strict=False)
    }
    game.eliminated = {"p3": 3}
    env = env_with(game)
    _, rewards, _, _, _ = env.step({})
    assert env.game.winner == "draw"
    assert env.game.drawn_seats == ["p1", "p2"]
    assert rewards == {"p1": 0.0, "p2": 0.0}
    outcome = game_outcome(env.game)
    assert outcome.draw == ("p1", "p2")
    assert outcome.results == {"p1": "draw", "p2": "draw", "p3": "loss"}


def test_max_turns_with_survivors_is_a_draw_among_them():
    game = three_player_game(turn=11)
    game.eliminated = {"p3": 4}
    outcome = game_outcome(game, max_turns=10)
    assert outcome.truncated is True
    assert outcome.winner is None
    assert outcome.draw == ("p1", "p2")
    assert outcome.results == {"p1": "draw", "p2": "draw", "p3": "loss"}
    running = game_outcome(three_player_game(turn=3), max_turns=10)
    assert running.results == {"p1": "ongoing", "p2": "ongoing", "p3": "ongoing"}


def test_two_player_mutual_capture_is_still_a_draw():
    game = Game(seed=3, turn=6)
    game.stars = [
        star("A", 0, 0, "p1", {"p1": 1, "p2": 9}, ru=4),
        star("B", 11, 9, "p2", {"p2": 1, "p1": 9}, ru=4),
    ]
    game.players = {"p1": Player(id="p1", home_star="A"), "p2": Player(id="p2", home_star="B")}
    env = env_with(game)
    _, rewards, _, _, _ = env.step({})
    assert env.game.winner == "draw"
    assert rewards == {"p1": 0.0, "p2": 0.0}


# --- 6. diplomacy ----------------------------------------------------------------


def test_submit_limits_one_per_recipient_and_truncation():
    game = three_player_game()
    errors = submit_messages(
        game,
        "p1",
        [
            OutgoingMessage("p2", "x" * (MAX_MESSAGE_CHARS + 50)),
            OutgoingMessage("p2", "second to p2"),
            OutgoingMessage("p1", "to myself"),
            OutgoingMessage("p9", "nobody"),
            OutgoingMessage("p3", "   "),
            OutgoingMessage("p3", "hello p3"),
        ],
    )
    assert len(errors) == 4
    assert [(m.sender, m.recipients, m.broadcast) for m in game.message_log] == [
        ("p1", ("p2",), False),
        ("p1", ("p3",), False),
    ]
    assert len(game.message_log[0].text) == MAX_MESSAGE_CHARS
    assert all(m.turn_sent == 5 for m in game.message_log)
    # Limits hold across calls in the same turn.
    assert len(submit_messages(game, "p1", [OutgoingMessage("p2", "again")])) == 1


def test_broadcast_excludes_everything_else_and_eliminated_seats():
    game = three_player_game()
    game.eliminated = {"p3": 2}
    errors = submit_messages(
        game, "p1", [OutgoingMessage("p2", "private"), OutgoingMessage(BROADCAST, "hi all")]
    )
    assert len(errors) == 1
    assert game.message_log == [Message("p1", ("p2",), True, "hi all", 5)]
    assert len(submit_messages(game, "p3", [OutgoingMessage("p1", "ghost")])) == 1
    assert len(submit_messages(game, "p2", [OutgoingMessage("p3", "to the dead")])) == 1


def test_messages_delivered_next_turn_with_visibility():
    game = three_player_game()
    env = env_with(game)
    obs0 = build_observation(env.game, "p2")
    assert obs0.messages_received == ()
    obs, _, _, _, _ = env.step(
        {},
        messages={
            "p1": [OutgoingMessage("p2", "secret")],
            "p3": [OutgoingMessage(BROADCAST, "public")],
        },
    )
    texts = {pid: [m.text for m in o.messages_received] for pid, o in obs.items()}
    assert texts == {"p1": ["public"], "p2": ["secret", "public"], "p3": []}
    assert [m.text for m in obs["p1"].messages_sent] == ["secret"]
    assert obs["p2"].messages_received[0] == Message("p1", ("p2",), False, "secret", 5)
    assert messages_delivered(env.game, "p3") == []
    data = observation_to_dict(obs["p2"])
    assert data["messages_received"][1] == {
        "sender": "p3",
        "recipients": ["p1", "p2"],
        "broadcast": True,
        "text": "public",
        "turn_sent": 5,
    }
    json.dumps(data)
    # One turn later they are no longer "delivered this turn".
    obs, _, _, _, _ = env.step({})
    assert obs["p2"].messages_received == ()


def test_message_dict_round_trip():
    m = Message("p2", ("p1", "p3"), True, "truce?", 7)
    assert message_from_dict(message_to_dict(m)) == m


def test_collect_outgoing_messages_hook():
    class Talker:
        def __init__(self):
            self.queue = [OutgoingMessage("p2", "hi")]

        def pop_outgoing_messages(self):
            out, self.queue = self.queue, []
            return out

    talker = Talker()
    assert collect_outgoing_messages(talker) == [OutgoingMessage("p2", "hi")]
    assert collect_outgoing_messages(talker) == []
    assert collect_outgoing_messages(object()) == []


# --- observation -------------------------------------------------------------------


def test_observation_fields_for_three_players():
    game = three_player_game()
    game.players["p2"].visited_stars.add("D")
    obs = build_observation(game, "p2")
    assert obs.num_players == 3
    assert obs.seats == ("p1", "p2", "p3")
    d = next(s for s in obs.stars if s.id == "D")
    assert d.owner == "opponent" and d.owner_seat == "p1"
    b = next(s for s in obs.stars if s.id == "B")
    assert b.owner == "me" and b.owner_seat == "p2"
    e = next(s for s in obs.stars if s.id == "E")
    assert e.owner_seat is None


def test_combat_reports_go_to_every_participant_of_the_star():
    game = three_player_game()
    a = by_id(game, "A")
    a.stationed_ships.update({"p1": 3, "p2": 8, "p3": 5})
    game, events = TurnExecutor().execute_phase_combat(game, [])
    game.combats_last_turn = [dataclasses.asdict(e) for e in events]
    for pid in ("p1", "p2", "p3"):
        seen = [c for c in build_observation(game, pid).combats_last_turn if c["star_id"] == "A"]
        assert len(seen) == 2, pid


# --- saves -------------------------------------------------------------------------


def test_save_load_round_trip_four_players(tmp_path):
    game = generate_map(5, num_players=4)
    game.eliminated = {"p4": 3}
    submit_messages(game, "p1", [OutgoingMessage(BROADCAST, "peace")])
    path = tmp_path / "save.json"
    save_game(game, str(path))
    loaded = load_game(str(path))
    assert loaded.num_players == 4
    assert loaded.eliminated == {"p4": 3}
    assert loaded.message_log == game.message_log
    assert canonical_state(loaded) == canonical_state(game)
