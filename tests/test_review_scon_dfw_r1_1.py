"""Review scon-dfw r1 #1: game.py --log-trajectory drops every diplomacy message.

Spec (Design, DIPLOMACY): "Trajectory logs record every message (sender,
recipients, text, turn) so that reflect can use them."  AC6: "Messages appear
in observations, the :memory event log and trajectory logs."
game.py's GameOrchestrator accepts messages into game.message_log but never
calls TrajectoryLogger.log_messages, so a 3-seat game logged with game.py
contains no ``message`` records.
"""

from __future__ import annotations

import json

import game as game_cli
from src.engine.diplomacy import OutgoingMessage
from src.engine.map_generator import generate_map


class Talker:
    def __init__(self, to, text):
        self.pending = [OutgoingMessage(to, text)]

    def get_orders(self, obs):
        return []

    def pop_outgoing_messages(self):
        out, self.pending = self.pending, []
        return out


class Quiet:
    def get_orders(self, obs):
        return []


def test_game_py_trajectory_records_messages(tmp_path, monkeypatch):
    monkeypatch.setattr(game_cli, "MAX_TURNS", 3)
    game = generate_map(5, num_players=3)
    controllers = [Talker("p2", "truce against p3?"), Quiet(), Quiet()]
    p1, p2, p3 = [
        game_cli.ControllerAdapter(pid, c) for pid, c in zip(game.seats, controllers, strict=True)
    ]
    path = tmp_path / "traj.jsonl"
    orch = game_cli.GameOrchestrator(
        game,
        p1,
        p2,
        p3_controller=p3,
        trajectory_path=path,
        controller_specs=dict.fromkeys(game.seats, "bot:passive"),
    )
    final = orch.run()
    assert [m.text for m in final.message_log] == ["truce against p3?"]  # engine accepted it

    records = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    messages = [r for r in records if r["type"] == "message"]
    assert [(m["sender"], m["recipients"], m["text"], m["turn"]) for m in messages] == [
        ("p1", ["p2"], "truce against p3?", 1)
    ]
