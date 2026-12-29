"""Contract tests for the scon-dfw env piece: multi-seat arena match, trajectory
message records and outcome, digest/reflect over messages.

Builds against the engine piece (GameEnv(num_players=...), submit_messages,
collect_outgoing_messages, game_outcome). See specs/multiplayer_contract.md.
"""

from __future__ import annotations

import pytest

from src.engine.diplomacy import BROADCAST, Message, OutgoingMessage
from src.engine.outcome import Outcome
from src.env.arena import MultiMatchResult, run_match
from src.env.observation import PlayerObservation
from src.env.trajectory import TrajectoryLogger, final_stats, load_trajectory
from src.learn import digest
from src.learn.reflect import validate_reply
from src.models.game import Game
from src.models.order import Order
from src.players.registry import create_controller, register_controller

CALLS: list[tuple[str, int]] = []


class Recorder:
    """Greedy bot that records every get_orders call (seat, turn)."""

    def __init__(self, seed: int) -> None:
        self.inner = create_controller("bot:greedy", seed=seed)
        self.seat = "?"

    def reset(self, player_id: str, seed: int | None = None) -> None:
        self.seat = player_id
        reset = getattr(self.inner, "reset", None)
        if callable(reset):
            reset(player_id, seed)

    def get_orders(self, obs: PlayerObservation) -> list[Order]:
        CALLS.append((obs.player_id, obs.turn))
        return self.inner.get_orders(obs)


class Talker(Recorder):
    """Broadcasts the name of its home star every turn (to test messages and reflect)."""

    def get_orders(self, obs: PlayerObservation) -> list[Order]:
        home = next(s for s in obs.stars if s.id == obs.home_star)
        self._out = [OutgoingMessage(BROADCAST, f"turn {obs.turn}: I hold {home.name}")]
        return super().get_orders(obs)

    def pop_outgoing_messages(self) -> list[OutgoingMessage]:
        out, self._out = getattr(self, "_out", []), []
        return out


register_controller("test-dfw:recorder", lambda spec, seed: Recorder(seed))
register_controller("test-dfw:talker", lambda spec, seed: Talker(seed))


@pytest.fixture(autouse=True)
def _clear_calls():
    CALLS.clear()


def test_run_match_three_seats_reports_every_seat():
    specs = {"p1": "bot:greedy", "p2": "bot:passive", "p3": "bot:greedy"}
    result = run_match(specs, seed=4, max_turns=40)
    assert isinstance(result, MultiMatchResult)
    assert result.specs == specs
    assert isinstance(result.outcome, Outcome)
    assert set(result.outcome.results) == {"p1", "p2", "p3"}
    assert set(result.order_errors) == {"p1", "p2", "p3"}
    assert 1 <= result.turns <= 40
    if result.outcome.truncated:
        survivors = tuple(p for p in ("p1", "p2", "p3") if p not in result.outcome.eliminated)
        assert result.outcome.draw == survivors


def test_run_match_never_calls_an_eliminated_seat():
    saw_elimination = False
    for seed in range(1, 7):
        CALLS.clear()
        specs = {"p1": "test-dfw:recorder", "p2": "bot:passive", "p3": "test-dfw:recorder"}
        specs = {**specs, "p4": "bot:passive"}
        result = run_match(specs, seed=seed, max_turns=150)
        for seat, fell_on in result.outcome.eliminated.items():
            saw_elimination = True
            assert all(turn <= fell_on for s, turn in CALLS if s == seat), (seed, seat)
    assert saw_elimination, "two greedy bots should eliminate a passive seat in some seed"


def test_trajectory_records_messages_and_outcome(tmp_path):
    specs = {"p1": "test-dfw:talker", "p2": "bot:greedy", "p3": "bot:passive"}
    result = run_match(specs, seed=2, max_turns=6, trajectory_dir=tmp_path)
    (path,) = tmp_path.glob("*.jsonl")
    records = load_trajectory(path)
    messages = [r for r in records if r["type"] == "message"]
    assert messages, "the talker broadcasts every turn"
    first = messages[0]
    assert set(first) >= {
        "type",
        "schema_version",
        "game_id",
        "turn",
        "sender",
        "recipients",
        "broadcast",
        "text",
    }
    assert first["sender"] == "p1" and first["broadcast"] is True
    assert first["recipients"] == ["p2", "p3"]
    assert first["text"].startswith(f"turn {first['turn']}: I hold ")
    end = next(r for r in records if r["type"] == "match_end")
    assert set(end["outcome"]) == {"winner", "draw", "eliminated", "truncated", "results"}
    assert set(end["outcome"]["results"]) == {"p1", "p2", "p3"}
    assert end["outcome"]["truncated"] == result.outcome.truncated
    # The next-turn observation of p2 carries the delivered broadcast.
    steps = [r for r in records if r["type"] == "step" and r["player_id"] == "p2"]
    delivered = [m for s in steps for m in s["obs"]["messages_received"]]
    assert delivered and delivered[0]["sender"] == "p1"


def test_log_messages_writes_one_record_per_message(tmp_path):
    path = tmp_path / "t.jsonl"
    with TrajectoryLogger(path) as log:
        log.log_messages(
            "g1",
            [
                Message("p1", ("p2",), False, "deal?", 3),
                Message("p3", ("p1", "p2"), True, "beware", 3),
            ],
        )
    records = load_trajectory(path)
    assert [(r["type"], r["turn"], r["sender"], r["recipients"], r["text"]) for r in records] == [
        ("message", 3, "p1", ["p2"], "deal?"),
        ("message", 3, "p3", ["p1", "p2"], "beware"),
    ]


def test_final_stats_cover_every_seat():
    stats = final_stats(Game(seed=1, turn=0, num_players=4))
    for table in stats.values():
        assert set(table) == {"p1", "p2", "p3", "p4"}


def test_digest_includes_messages_and_reflect_rejects_their_star_names(tmp_path):
    specs = {"p1": "test-dfw:talker", "p2": "bot:greedy", "p3": "bot:greedy"}
    run_match(specs, seed=3, max_turns=8, trajectory_dir=tmp_path)
    (path,) = tmp_path.glob("*.jsonl")
    records = load_trajectory(path)
    assert digest.is_complete(records)
    text = digest.build_digest(records)
    assert "Messages" in text
    sample = next(r for r in records if r["type"] == "message")
    assert sample["text"] in text
    home_name = sample["text"].split("I hold ", 1)[1]
    assert home_name in digest.star_names(records)
    names = digest.star_names(records) | digest.player_names(records)
    _, errors = validate_reply(f"- Never trust a neighbour near {home_name}.", names)
    assert any(home_name in e for e in errors)
