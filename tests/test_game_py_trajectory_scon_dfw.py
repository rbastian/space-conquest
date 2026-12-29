"""game.py --log-trajectory: a seat that falls mid-game is logged as terminated,
and match_end carries the outcome (as arena and GameEnv do)."""

from __future__ import annotations

import json

import game as game_cli
from src.engine.map_generator import generate_map
from src.models.fleet import Fleet


class Quiet:
    def get_orders(self, obs):
        return []


def test_eliminated_seat_terminated_and_outcome_logged(tmp_path, monkeypatch):
    monkeypatch.setattr(game_cli, "MAX_TURNS", 3)
    game = generate_map(5, num_players=3)
    p3_home = game.players["p3"].home_star
    star = next(s for s in game.stars if s.id == p3_home)
    star.stationed_ships["p3"] = 0
    # Several fleets so one hyperspace loss cannot save p3's home.
    for i in range(5):
        game.fleets.append(Fleet(f"p1-9{i}", "p1", 20, p3_home, p3_home, 2, None))
    seats = [game_cli.ControllerAdapter(pid, Quiet()) for pid in game.seats]
    path = tmp_path / "traj.jsonl"
    final = game_cli.GameOrchestrator(
        game,
        seats[0],
        seats[1],
        p3_controller=seats[2],
        trajectory_path=path,
        controller_specs=dict.fromkeys(game.seats, "bot:passive"),
    ).run()
    assert not final.is_alive("p3") and final.winner is None

    records = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    p3_steps = [r for r in records if r["type"] == "step" and r["player_id"] == "p3"]
    assert len(p3_steps) == 1
    assert p3_steps[0]["terminated"] is True and p3_steps[0]["reward"] == -1.0
    end = next(r for r in records if r["type"] == "match_end")
    assert end["outcome"]["draw"] == ["p1", "p2"]
    assert "p3" in end["outcome"]["eliminated"]
