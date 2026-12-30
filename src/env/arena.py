"""Headless tournament evaluation harness and paired-seed benchmark CLI."""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from collections.abc import Iterable, Sequence
from contextlib import nullcontext
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from uuid import uuid4

from ..engine.outcome import Outcome, game_outcome
from ..models.game import HomePlacement
from ..players.llm_v1_common import FatalProviderError
from ..players.registry import create_controller, is_human_spec
from ..utils.naming import identity_records, player_display_names, resolve_identities
from .controller import Controller, collect_outgoing_messages
from .game_env import GameEnv
from .trajectory import TrajectoryLogger, final_stats, turn_meta

WinnerSlot = Literal["p1", "p2"]
WinnerSide = Literal["a", "b", "draw"]


@dataclass(frozen=True)
class MatchResult:
    """Per-game outcome and metrics from a single headless arena game."""

    seed: int
    p1_spec: str
    p2_spec: str
    winner_slot: WinnerSlot | None
    winner_side: WinnerSide
    turns: int
    truncated: bool
    order_errors_a: int
    order_errors_b: int
    usage_a: dict[str, int | float]
    usage_b: dict[str, int | float]


@dataclass(frozen=True)
class ArenaReport:
    """Aggregated match statistics across an arena evaluation run."""

    spec_a: str
    spec_b: str
    paired: bool
    max_turns: int
    total_games: int
    wins_a: int
    wins_b: int
    draws: int
    win_rate_a: float
    elo_diff_a: float
    mean_turns: float
    truncations: int
    total_order_errors_a: int
    total_order_errors_b: int
    usage_a: dict[str, int | float]
    usage_b: dict[str, int | float]
    games: list[MatchResult]


@dataclass(frozen=True)
class MultiMatchResult:
    """Outcome and metrics of one 2-4 seat game from ``run_match``."""

    seed: int
    specs: dict[str, str]
    outcome: Outcome
    turns: int
    order_errors: dict[str, int]
    usage: dict[str, dict[str, int | float]]


def _call_reset(controller: Controller, player_id: str, seed: int) -> None:
    reset_fn = getattr(controller, "reset", None)
    if callable(reset_fn):
        reset_fn(player_id, seed)


def _call_close(controller: Controller) -> None:
    close_fn = getattr(controller, "close", None)
    if callable(close_fn):
        close_fn()


def _read_usage(controller: Controller) -> dict[str, int | float]:
    usage_fn = getattr(controller, "usage_stats", None)
    if not callable(usage_fn):
        return {}
    raw = usage_fn()
    if not isinstance(raw, dict):
        return {}
    return {
        str(key): value
        for key, value in raw.items()
        if isinstance(value, (int, float)) and not isinstance(value, bool)
    }


def _sum_usage(usages: Iterable[dict[str, int | float]]) -> dict[str, int | float]:
    totals: dict[str, int | float] = {}
    for usage in usages:
        for key, value in usage.items():
            if key in totals:
                totals[key] = totals[key] + value
            else:
                totals[key] = value
    return totals


def _compute_elo_diff(win_rate_a: float, total_games: int) -> float:
    if win_rate_a == 0.5:
        return 0.0
    if 0.0 < win_rate_a < 1.0:
        score = win_rate_a
    else:
        bound = min(0.01, 0.25 / max(1, total_games))
        score = bound if win_rate_a <= 0.0 else 1.0 - bound
    return -400.0 * math.log10(1.0 / score - 1.0) + 0.0


def _run_single_match(
    spec_a: str,
    spec_b: str,
    seed: int,
    a_slot: WinnerSlot,
    max_turns: int,
    home_placement: HomePlacement,
    trajectory_dir: Path | None,
) -> MatchResult:
    b_slot: WinnerSlot = "p2" if a_slot == "p1" else "p1"
    p1_spec = spec_a if a_slot == "p1" else spec_b
    p2_spec = spec_b if a_slot == "p1" else spec_a

    specs = {"p1": p1_spec, "p2": p2_spec}
    c_p1 = create_controller(p1_spec, seed=seed)
    c_p2 = create_controller(p2_spec, seed=seed)
    controllers: dict[str, Controller] = {"p1": c_p1, "p2": c_p2}

    truncated = False
    order_errors: dict[str, int] = {"p1": 0, "p2": 0}
    usage_by_slot: dict[str, dict[str, int | float]] = {"p1": {}, "p2": {}}

    try:
        _call_reset(c_p1, "p1", seed)
        _call_reset(c_p2, "p2", seed)
        naming = resolve_identities(specs, seed, controllers=controllers)
        env = GameEnv(
            max_turns=max_turns,
            reward_mode="sparse",
            home_placement=home_placement,
            controller_specs=specs,
            identities=naming.identities,
        )
        obs, _ = env.reset(seed=seed)

        logger = None
        if trajectory_dir is not None:
            game_id = uuid4().hex
            timestamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
            p1, p2 = (re.sub(r"[^a-zA-Z0-9_-]", "_", spec) for spec in (p1_spec, p2_spec))
            filename = f"{timestamp}_seed{seed}_{p1}_vs_{p2}_{game_id[:12]}.jsonl"
            logger = TrajectoryLogger(trajectory_dir / filename)

        with logger or nullcontext() as log:
            if log:
                log.log_match_start(
                    game_id,
                    seed,
                    home_placement,
                    max_turns,
                    env.reward_mode,
                    specs,
                    player_display_names(specs, seed, naming.identities),
                    identity_records(specs, seed, naming) if naming.identities else None,
                )
            while env.agents:
                if log:
                    log.log_ground_truth(game_id, env.game)
                orders = {pid: controllers[pid].get_orders(obs[pid]) for pid in env.AGENTS}
                next_obs, rewards, terminations, truncations, infos = env.step(orders)
                truncated = truncations["p1"]
                for pid in env.AGENTS:
                    errors = infos[pid].get("order_errors", [])
                    order_errors[pid] += len(errors)
                    if log:
                        log.log_step(
                            game_id,
                            obs[pid].turn,
                            pid,
                            specs[pid],
                            obs[pid],
                            orders[pid],
                            errors,
                            rewards[pid],
                            terminations[pid],
                            truncations[pid],
                            turn_meta(controllers[pid]),
                        )
                obs = next_obs
            turns = env.game.duration(max_turns)
            if log:
                winner = env.game.winner if env.game.winner in env.AGENTS else None
                log.log_match_end(game_id, winner, turns, truncated, final_stats(env.game))

        usage_by_slot["p1"] = _read_usage(c_p1)
        usage_by_slot["p2"] = _read_usage(c_p2)
    finally:
        try:
            _call_close(c_p1)
        finally:
            _call_close(c_p2)

    raw_winner = env.game.winner
    if raw_winner == "p1" and not truncated:
        winner_slot: WinnerSlot | None = "p1"
        winner_side: WinnerSide = "a" if a_slot == "p1" else "b"
    elif raw_winner == "p2" and not truncated:
        winner_slot = "p2"
        winner_side = "a" if a_slot == "p2" else "b"
    else:
        winner_slot = None
        winner_side = "draw"

    return MatchResult(
        seed=seed,
        p1_spec=p1_spec,
        p2_spec=p2_spec,
        winner_slot=winner_slot,
        winner_side=winner_side,
        turns=turns,
        truncated=truncated,
        order_errors_a=order_errors[a_slot],
        order_errors_b=order_errors[b_slot],
        usage_a=usage_by_slot[a_slot],
        usage_b=usage_by_slot[b_slot],
    )


def run_match(
    specs: dict[str, str],
    seed: int,
    max_turns: int = 150,
    home_placement: HomePlacement = "corners",
    trajectory_dir: Path | None = None,
) -> MultiMatchResult:
    """Run one headless game with 2-4 seats keyed "p1".."pN" in ``specs``."""
    if any(is_human_spec(spec) for spec in specs.values()):
        raise ValueError("Headless arena does not support interactive 'human' controller specs.")
    if max_turns < 1:
        raise ValueError(f"max_turns must be >= 1, got {max_turns}")
    seats = list(specs)
    if seats != [f"p{i}" for i in range(1, len(seats) + 1)] or not 2 <= len(seats) <= 4:
        raise ValueError(f"specs must be keyed p1..pN with 2-4 seats, got {seats}")

    controllers: dict[str, Controller] = {}
    order_errors = dict.fromkeys(seats, 0)
    usage: dict[str, dict[str, int | float]] = {}
    try:
        for seat in seats:
            controllers[seat] = create_controller(specs[seat], seed=seed)
        for seat in seats:
            _call_reset(controllers[seat], seat, seed)
        naming = resolve_identities(specs, seed, controllers=controllers)
        env = GameEnv(
            max_turns=max_turns,
            reward_mode="sparse",
            home_placement=home_placement,
            controller_specs=dict(specs),
            num_players=len(seats),
            identities=naming.identities,
        )
        obs, _ = env.reset(seed=seed)

        logger = None
        game_id = uuid4().hex
        if trajectory_dir is not None:
            timestamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
            label = "_vs_".join(re.sub(r"[^a-zA-Z0-9_-]", "_", specs[s]) for s in seats)
            logger = TrajectoryLogger(
                trajectory_dir / f"{timestamp}_seed{seed}_{label}_{game_id[:12]}.jsonl"
            )

        with logger or nullcontext() as log:
            if log:
                log.log_match_start(
                    game_id,
                    seed,
                    home_placement,
                    max_turns,
                    env.reward_mode,
                    specs,
                    player_display_names(specs, seed, naming.identities),
                    identity_records(specs, seed, naming) if naming.identities else None,
                )
            while env.agents:
                acting = list(env.agents)
                if log:
                    log.log_ground_truth(game_id, env.game)
                orders = {}
                outgoing = {}
                for pid in acting:
                    orders[pid] = controllers[pid].get_orders(obs[pid])
                    outgoing[pid] = collect_outgoing_messages(controllers[pid])
                logged_before = len(env.game.message_log)
                next_obs, rewards, terminations, truncations, infos = env.step(
                    orders, messages=outgoing
                )
                if log:
                    log.log_messages(game_id, env.game.message_log[logged_before:])
                for pid in acting:
                    errors = infos[pid].get("order_errors", [])
                    order_errors[pid] += len(errors)
                    if log:
                        log.log_step(
                            game_id,
                            obs[pid].turn,
                            pid,
                            specs[pid],
                            obs[pid],
                            orders[pid],
                            errors,
                            rewards[pid],
                            terminations[pid],
                            truncations[pid],
                            turn_meta(controllers[pid]),
                        )
                obs = next_obs
            outcome = game_outcome(env.game, max_turns)
            turns = env.game.duration(max_turns)
            if log:
                log.log_match_end(
                    game_id,
                    outcome.winner,
                    turns,
                    outcome.truncated,
                    final_stats(env.game),
                    outcome,
                )
        for seat in seats:
            usage[seat] = _read_usage(controllers[seat])
    finally:
        for controller in controllers.values():
            try:
                _call_close(controller)
            except Exception:
                pass

    return MultiMatchResult(seed, dict(specs), outcome, turns, order_errors, usage)


def run_arena(
    spec_a: str,
    spec_b: str,
    seeds: Sequence[int],
    paired: bool = True,
    max_turns: int = 150,
    home_placement: HomePlacement = "corners",
    trajectory_dir: Path | None = None,
) -> ArenaReport:
    """Run headless matches between `spec_a` and `spec_b` across `seeds`."""
    if is_human_spec(spec_a) or is_human_spec(spec_b):
        raise ValueError("Headless arena does not support interactive 'human' controller specs.")
    if max_turns < 1:
        raise ValueError(f"max_turns must be >= 1, got {max_turns}")

    seed_list = [int(s) for s in seeds]
    if not seed_list:
        raise ValueError("seeds must contain at least 1 seed.")

    games: list[MatchResult] = []
    for seed in seed_list:
        games.append(
            _run_single_match(spec_a, spec_b, seed, "p1", max_turns, home_placement, trajectory_dir)
        )
        if paired:
            games.append(
                _run_single_match(
                    spec_a, spec_b, seed, "p2", max_turns, home_placement, trajectory_dir
                )
            )

    total_games = len(games)
    wins_a = sum(1 for g in games if g.winner_side == "a")
    wins_b = sum(1 for g in games if g.winner_side == "b")
    draws = sum(1 for g in games if g.winner_side == "draw")
    truncations = sum(1 for g in games if g.truncated)
    win_rate_a = (wins_a + 0.5 * draws) / total_games
    elo_diff_a = _compute_elo_diff(win_rate_a, total_games)
    mean_turns = sum(g.turns for g in games) / total_games
    total_order_errors_a = sum(g.order_errors_a for g in games)
    total_order_errors_b = sum(g.order_errors_b for g in games)
    usage_a = _sum_usage(g.usage_a for g in games)
    usage_b = _sum_usage(g.usage_b for g in games)

    return ArenaReport(
        spec_a=spec_a,
        spec_b=spec_b,
        paired=paired,
        max_turns=max_turns,
        total_games=total_games,
        wins_a=wins_a,
        wins_b=wins_b,
        draws=draws,
        win_rate_a=win_rate_a,
        elo_diff_a=elo_diff_a,
        mean_turns=mean_turns,
        truncations=truncations,
        total_order_errors_a=total_order_errors_a,
        total_order_errors_b=total_order_errors_b,
        usage_a=usage_a,
        usage_b=usage_b,
        games=games,
    )


def _format_usage(usage: dict[str, int | float]) -> str:
    if not usage:
        return "-"
    parts = [
        f"{k}={v:.4f}" if isinstance(v, float) and not v.is_integer() else f"{k}={v}"
        for k, v in usage.items()
    ]
    return ", ".join(parts)


def format_report(report: ArenaReport) -> str:
    """Render a concise human-readable summary table for `report`."""
    spec_width = max(len("Spec"), len(report.spec_a), len(report.spec_b))
    win_rate_b = 1.0 - report.win_rate_a

    lines = [
        "=== Space Conquest Arena Summary ===",
        f"Games: {report.total_games} (paired={report.paired}, max_turns={report.max_turns})",
        "",
        f"{'Side':<4}  {'Spec':<{spec_width}}  {'Wins':>6}  {'Losses':>6}  {'Draws':>6}  {'Win Rate':>8}  {'Errors':>6}",
        f"{'----':<4}  {'-' * spec_width}  {'------':>6}  {'------':>6}  {'------':>6}  {'--------':>8}  {'------':>6}",
        (
            f"{'A':<4}  {report.spec_a:<{spec_width}}  {report.wins_a:>6}  {report.wins_b:>6}  "
            f"{report.draws:>6}  {report.win_rate_a * 100:>7.1f}%  {report.total_order_errors_a:>6}"
        ),
        (
            f"{'B':<4}  {report.spec_b:<{spec_width}}  {report.wins_b:>6}  {report.wins_a:>6}  "
            f"{report.draws:>6}  {win_rate_b * 100:>7.1f}%  {report.total_order_errors_b:>6}"
        ),
        "",
        f"Elo diff (A - B): {report.elo_diff_a:+.1f}",
        f"Mean turns:       {report.mean_turns:.2f} (truncations: {report.truncations})",
    ]
    if report.usage_a or report.usage_b:
        lines.append(f"Usage A:          {_format_usage(report.usage_a)}")
        lines.append(f"Usage B:          {_format_usage(report.usage_b)}")
    return "\n".join(lines)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m src.env.arena",
        description="Run paired-seed headless Space Conquest matches between two controllers.",
    )
    parser.add_argument(
        "--a",
        required=True,
        metavar="SPEC",
        help="Controller spec for side A (v1 LLM specs take a :lessons suffix).",
    )
    parser.add_argument(
        "--b", required=True, metavar="SPEC", help="Controller spec for side B (as --a)."
    )
    parser.add_argument(
        "--num-seeds",
        type=int,
        default=10,
        help="Number of seeds to evaluate (default: 10).",
    )
    parser.add_argument(
        "--start-seed",
        type=int,
        default=1,
        help="Starting seed integer (default: 1).",
    )
    parser.add_argument(
        "--home-placement",
        choices=("corners", "random"),
        default="corners",
        help="Place homes near opposite corners (default) or randomly at least 6 parsecs apart.",
    )
    parser.add_argument(
        "--paired",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Run 2 seat-swapped games per seed (default: --paired).",
    )
    parser.add_argument(
        "--max-turns",
        type=int,
        default=150,
        help="Maximum turns per game before draw truncation (default: 150).",
    )
    parser.add_argument(
        "--json-out",
        type=Path,
        default=None,
        help="Optional path to write structured JSON ArenaReport.",
    )
    parser.add_argument("--trajectory-dir", type=Path, help="Write one JSONL trajectory per match.")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point for `python -m src.env.arena`."""
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.num_seeds < 1:
        parser.error(f"--num-seeds must be >= 1, got {args.num_seeds}.")
    if args.max_turns < 1:
        parser.error(f"--max-turns must be >= 1, got {args.max_turns}.")

    seeds = range(args.start_seed, args.start_seed + args.num_seeds)
    try:
        report = run_arena(
            args.a,
            args.b,
            seeds=seeds,
            paired=bool(args.paired),
            max_turns=args.max_turns,
            home_placement=args.home_placement,
            trajectory_dir=args.trajectory_dir,
        )
    except FatalProviderError as exc:
        print(exc, file=sys.stderr)
        return 1
    except ValueError as exc:
        parser.error(str(exc))

    print(format_report(report))

    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(asdict(report), indent=2, allow_nan=False) + "\n"
        args.json_out.write_text(payload, encoding="utf-8")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
