"""scon-dfw.2: analysis tools and old trajectory logs with 3-4 seat games."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from src.analysis.game_analyzer import GameAnalyzer
from src.analysis.game_stage import get_opponent_id
from src.analysis.strategic_logger import StrategicLogger
from src.analysis.strategic_metrics import calculate_strategic_metrics
from src.env.game_env import GameEnv
from src.learn import digest
from src.players.registry import create_controller

ROOT = Path(__file__).resolve().parent.parent


def _play_three_seat_game(log_dir: Path) -> list[Path]:
    env = GameEnv(num_players=3, max_turns=60)
    obs, _ = env.reset(seed=4)
    bots = {s: create_controller("bot:greedy", seed=4) for s in env.possible_agents}
    loggers = {s: StrategicLogger(f"dfw2{s}", str(log_dir)) for s in env.possible_agents}
    while env.agents:
        obs, *_ = env.step({p: bots[p].get_orders(obs[p]) for p in env.agents})
        for seat, logger in loggers.items():
            logger.log_turn(calculate_strategic_metrics(env.game, seat, env.game.turn))
    for logger in loggers.values():
        logger.close()
    return [logger.log_path for logger in loggers.values()]


def test_analysis_runs_on_a_three_seat_game(tmp_path):
    paths = _play_three_seat_game(tmp_path)
    for path in paths:
        analyzer = GameAnalyzer(str(path))
        assert analyzer.analyze()
        assert analyzer.generate_report()
    done = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "analyze_game.py"), str(paths[2])],
        capture_output=True,
        text=True,
        cwd=ROOT,
    )
    assert done.returncode == 0, done.stderr
    done = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "analyze_game.py"), "--all", str(tmp_path)],
        capture_output=True,
        text=True,
        cwd=ROOT,
    )
    assert done.returncode == 0, done.stderr


def test_opponent_is_a_rival_seat_in_multiplayer():
    env = GameEnv(num_players=3, max_turns=5)
    env.reset(seed=4)
    for seat in env.game.seats:
        rival = get_opponent_id(seat, env.game)
        assert rival != seat and rival in env.game.seats


def test_old_log_without_messages_or_outcome_digests():
    records = [
        {"type": "match_start", "controllers": {"p1": "a", "p2": "b"}, "seed": 1},
        {
            "type": "match_end",
            "winner": None,
            "turns": 1,
            "truncated": True,
            "final_stats": {"ships_produced": {"p1": 1, "p2": 2}},
        },
    ]
    text = digest.build_digest(json.loads(json.dumps(records)))
    assert "Messages" not in text
    assert "Final stats ships_produced: p1=1 p2=2" in text
