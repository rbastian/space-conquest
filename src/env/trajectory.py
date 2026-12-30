"""Versioned JSONL match trajectories for the CLI and arena runners."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, TextIO

from ..engine.diplomacy import Message, message_to_dict
from ..engine.outcome import Outcome
from ..models.game import Game
from ..models.order import Order
from ..utils.serialization import _serialize_fleet, _serialize_star
from .observation import PlayerObservation, observation_to_dict

SCHEMA_VERSION = 1


def turn_meta(controller: object) -> dict[str, Any] | None:
    """Read the optional metadata hook only when recording a turn."""
    hook = getattr(controller, "last_turn_meta", None)
    return hook() if callable(hook) else None


def final_stats(game: Game) -> dict[str, Any]:
    """Collect the engine's per-seat match totals (every seat of the game)."""
    tables = {
        "ships_produced": game.ships_produced,
        "ships_lost_combat": game.ships_lost_combat,
        "ships_lost_hyperspace": game.ships_lost_hyperspace,
        "ships_lost_rebellion": game.ships_lost_rebellion,
    }
    return {key: {seat: table.get(seat, 0) for seat in game.seats} for key, table in tables.items()}


def outcome_to_dict(outcome: Outcome) -> dict[str, Any]:
    """JSON form of an Outcome as stored in ``match_end``."""
    return {
        "winner": outcome.winner,
        "draw": list(outcome.draw),
        "eliminated": dict(outcome.eliminated),
        "truncated": outcome.truncated,
        "results": dict(outcome.results),
    }


class TrajectoryLogger:
    """Append and flush each record so completed turns survive interruption."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._file: TextIO

    def __enter__(self) -> TrajectoryLogger:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._file = self.path.open("a", encoding="utf-8")
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self._file.close()

    def _write(self, kind: str, game_id: str, **fields: Any) -> None:
        record = {"type": kind, "schema_version": SCHEMA_VERSION, "game_id": game_id, **fields}
        self._file.write(json.dumps(record, allow_nan=False) + "\n")
        self._file.flush()

    def log_match_start(
        self,
        game_id: str,
        seed: int,
        home_placement: str,
        max_turns: int | None,
        reward_mode: str,
        controllers: dict[str, str],
        display_names: dict[str, str] | None = None,
        identities: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        """CONTRACT (scon-hb2, piece logs): ``identities`` is naming.identity_records(...),
        seat -> {"title", "name", "label"[, "meta"]}. Written as the record's
        ``identities`` key when given; omitted otherwise (records unchanged)."""
        if identities is not None:
            raise NotImplementedError("scon-hb2 logs: identities in match_start")
        self._write(
            "match_start",
            game_id,
            timestamp=datetime.now(timezone.utc).isoformat(),
            seed=seed,
            home_placement=home_placement,
            max_turns=max_turns,
            reward_mode=reward_mode,
            controllers=controllers,
            display_names=display_names or {},
        )

    def log_step(
        self,
        game_id: str,
        turn: int,
        player_id: str,
        controller: str,
        obs: PlayerObservation,
        orders: Sequence[Order],
        order_errors: Sequence[str],
        reward: float,
        terminated: bool,
        truncated: bool,
        meta: dict[str, Any] | None = None,
    ) -> None:
        """Record only the acting player's observation and action outcome."""
        self._write(
            "step",
            game_id,
            turn=turn,
            player_id=player_id,
            controller=controller,
            obs=observation_to_dict(obs),
            orders=[
                {"from_star": o.from_star, "to_star": o.to_star, "ships": o.ships} for o in orders
            ],
            order_errors=list(order_errors),
            reward=reward,
            terminated=terminated,
            truncated=truncated,
            meta=meta,
        )

    def log_ground_truth(self, game_id: str, game: Game) -> None:
        self._write(
            "ground_truth",
            game_id,
            turn=game.turn,
            stars=[_serialize_star(star) for star in game.stars],
            fleets=[_serialize_fleet(fleet) for fleet in game.fleets],
        )

    def log_messages(self, game_id: str, messages: Sequence[Message]) -> None:
        """One ``message`` record per accepted message."""
        for message in messages:
            fields = message_to_dict(message)
            fields["turn"] = fields.pop("turn_sent")
            self._write("message", game_id, **fields)

    def log_match_end(
        self,
        game_id: str,
        winner: str | None,
        turns: int,
        truncated: bool,
        final_stats: dict[str, Any],
        outcome: Outcome | None = None,
    ) -> None:
        extra = {} if outcome is None else {"outcome": outcome_to_dict(outcome)}
        self._write(
            "match_end",
            game_id,
            winner=winner,
            turns=turns,
            truncated=truncated,
            final_stats=final_stats,
            **extra,
        )


def load_trajectory(path: Path) -> list[dict[str, Any]]:
    """Read records in the order they were written."""
    with path.open(encoding="utf-8") as stream:
        return [json.loads(line) for line in stream]
