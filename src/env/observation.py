"""Canonical fog-of-war PlayerObservation builder."""

from __future__ import annotations

import copy
from dataclasses import asdict, dataclass, field
from typing import Any

from ..engine.diplomacy import (
    Message,
    message_to_dict,
    messages_delivered,
    messages_sent_last_turn,
)
from ..models.game import Game
from ..models.star import Star
from ..utils.naming import player_display_names


@dataclass(frozen=True)
class ObservedStar:
    """Fog-of-war filtered view of a single star for one player."""

    id: str
    name: str
    x: int
    y: int
    visited: bool
    owner: str | None
    base_ru: int | None
    ships: int | None
    is_home: bool
    # Owner's seat id when owner is "me" or "opponent", else None. Left out of
    # equality and of 2-player observation_to_dict, so 2-player views are unchanged.
    owner_seat: str | None = field(default=None, compare=False)


@dataclass(frozen=True)
class ObservedFleet:
    """View of one of the observing player's own fleets in transit."""

    id: str
    ships: int
    origin: str
    dest: str
    dist_remaining: int
    eta: int


@dataclass(frozen=True)
class PlayerObservation:
    """Complete fog-of-war filtered observation of a Game for one player."""

    turn: int
    player_id: str
    home_star: str
    winner: str | None
    stars: tuple[ObservedStar, ...]
    fleets: tuple[ObservedFleet, ...]
    combats_last_turn: list[dict[str, Any]]
    rebellions_last_turn: list[dict[str, Any]]
    hyperspace_losses_last_turn: list[dict[str, Any]]
    order_errors: list[str]
    home_placement: str = "corners"
    display_names: dict[str, str] = field(default_factory=dict)
    num_players: int = 2
    seats: tuple[str, ...] = ("p1", "p2")
    eliminated: dict[str, int] = field(default_factory=dict)
    eliminations_last_turn: list[dict[str, Any]] = field(default_factory=list)
    messages_received: tuple[Message, ...] = ()
    messages_sent: tuple[Message, ...] = ()


def _observe_star(
    star: Star,
    player_id: str,
    player_home_star: str,
    visited_stars: set[str],
    all_home_stars: set[str],
) -> ObservedStar:
    """Build an ObservedStar according to the canonical fog-of-war rules."""
    if star.owner == player_id:
        return ObservedStar(
            id=star.id,
            name=star.name,
            x=star.x,
            y=star.y,
            visited=True,
            owner="me",
            base_ru=star.base_ru,
            ships=star.stationed_ships.get(player_id, 0),
            is_home=(star.id == player_home_star),
            owner_seat=player_id,
        )

    if star.id in visited_stars:
        if star.owner is not None:
            owner: str | None = "opponent"
        elif star.npc_ships > 0:
            owner = "npc"
        else:
            owner = None

        return ObservedStar(
            id=star.id,
            name=star.name,
            x=star.x,
            y=star.y,
            visited=True,
            owner=owner,
            base_ru=star.base_ru,
            ships=None,
            is_home=(star.id in all_home_stars),
            owner_seat=star.owner,
        )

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


def player_participated_in_combat(combat: dict[str, Any], player_id: str) -> bool:
    """Return True if `player_id` participated in `combat`."""
    attacker = combat.get("attacker")
    defender = combat.get("defender")
    return attacker == player_id or defender == player_id or attacker == "combined"


def build_observation(game: Game, player_id: str) -> PlayerObservation:
    """Build a cheat-proof fog-of-war PlayerObservation for `player_id`."""
    player = game.players[player_id]
    all_home_stars = {p.home_star for p in game.players.values()}

    stars = tuple(
        _observe_star(
            star=star,
            player_id=player_id,
            player_home_star=player.home_star,
            visited_stars=player.visited_stars,
            all_home_stars=all_home_stars,
        )
        for star in sorted(game.stars, key=lambda star: star.id)
    )

    fleets = tuple(
        ObservedFleet(
            id=fleet.id,
            ships=fleet.ships,
            origin=fleet.origin,
            dest=fleet.dest,
            dist_remaining=fleet.dist_remaining,
            eta=game.turn + fleet.dist_remaining,
        )
        for fleet in game.fleets
        if fleet.owner == player_id
    )

    # A seat sees every duel at a star where it fought at least one duel this turn.
    fought_at = {
        combat.get("star_id")
        for combat in game.combats_last_turn
        if player_participated_in_combat(combat, player_id)
    }
    combats = [
        copy.deepcopy(combat)
        for combat in game.combats_last_turn
        if combat.get("star_id") in fought_at
    ]

    rebellions = [
        copy.deepcopy(rebellion)
        for rebellion in game.rebellions_last_turn
        if rebellion.get("owner") == player_id
    ]

    hyperspace_losses = [
        copy.deepcopy(loss)
        for loss in game.hyperspace_losses_last_turn
        if loss.get("owner") == player_id
    ]

    order_errors = list(game.order_errors.get(player_id, []))

    return PlayerObservation(
        turn=game.turn,
        player_id=player_id,
        home_star=player.home_star,
        home_placement=game.home_placement,
        winner=game.winner,
        stars=stars,
        fleets=fleets,
        combats_last_turn=combats,
        rebellions_last_turn=rebellions,
        hyperspace_losses_last_turn=hyperspace_losses,
        order_errors=order_errors,
        display_names=player_display_names(game.controller_specs, game.seed, game.identities),
        num_players=game.num_players,
        seats=game.seats,
        eliminated=dict(game.eliminated),
        eliminations_last_turn=copy.deepcopy(game.eliminations_last_turn),
        messages_received=tuple(messages_delivered(game, player_id)),
        messages_sent=tuple(messages_sent_last_turn(game, player_id)),
    )


def identity_line(obs: PlayerObservation) -> str:
    """Return a prompt sentence naming the observing seat and its opponents ("" if unnamed)."""
    if not obs.display_names:
        return ""
    if obs.num_players >= 3:
        others = ", ".join(
            obs.display_names[seat] for seat in obs.seats if seat != obs.player_id
        )
        return f"You are {obs.display_names[obs.player_id]}. Your opponents are {others}."
    opponent = "p2" if obs.player_id == "p1" else "p1"
    return (
        f"You are {obs.display_names[obs.player_id]}. "
        f"Your opponent is {obs.display_names[opponent]}."
    )


def observation_to_dict(obs: PlayerObservation) -> dict[str, Any]:
    """Serialize a PlayerObservation into a JSON-compatible dictionary."""
    data: dict[str, Any] = {
        "turn": obs.turn,
        "player_id": obs.player_id,
        "home_star": obs.home_star,
        "home_placement": obs.home_placement,
        "winner": obs.winner,
        "stars": [asdict(star) for star in obs.stars],
        "fleets": [asdict(fleet) for fleet in obs.fleets],
        "combats_last_turn": copy.deepcopy(obs.combats_last_turn),
        "rebellions_last_turn": copy.deepcopy(obs.rebellions_last_turn),
        "hyperspace_losses_last_turn": copy.deepcopy(obs.hyperspace_losses_last_turn),
        "order_errors": list(obs.order_errors),
    }
    # Present only when the observation carries names, so unnamed observations serialize as before.
    if obs.display_names:
        data["display_names"] = dict(obs.display_names)
    # Seat fields only for 3-4 seats, so 2-player observations serialize as before.
    if obs.num_players >= 3:
        data.update(
            {
                "num_players": obs.num_players,
                "seats": list(obs.seats),
                "eliminated": dict(obs.eliminated),
                "eliminations_last_turn": copy.deepcopy(obs.eliminations_last_turn),
                "messages_received": [message_to_dict(m) for m in obs.messages_received],
                "messages_sent": [message_to_dict(m) for m in obs.messages_sent],
            }
        )
    else:
        for star in data["stars"]:
            del star["owner_seat"]
    return data
