"""Victory phase: elimination, last seat standing, draws.

This module handles:
1. Eliminating every living seat whose home star another seat owns after combat
2. Cleanup of eliminated seats when the game goes on (2+ seats still alive)
3. Determining the winner (a seat id, "draw", or None)
"""

from ..models.game import Game


def check_victory(game: Game) -> bool:
    """Execute the victory phase.

    A living seat whose home star is owned by another seat is eliminated this
    turn (``game.eliminated[seat] = game.turn``); the captor keeps the home.
    Then:
    - one living seat left -> it wins (``game.winner = seat``);
    - every seat that was alive fell this turn -> ``game.winner = "draw"`` and
      ``game.drawn_seats`` lists them (a 2-player mutual capture);
    - otherwise the game goes on and each eliminated seat's other stars turn
      neutral (their garrison becomes the NPC defenders) and its fleets are
      removed. No cleanup happens on the turn that decides the game.

    ``game.eliminations_last_turn`` records this turn's eliminations.

    Args:
        game: Current game state

    Returns:
        True if game has a winner (including draw), False otherwise
    """
    stars = {star.id: star for star in game.stars}
    living = game.living_seats()
    fallen: list[dict] = []
    for seat in living:
        home = stars.get(game.players[seat].home_star)
        if home is None:
            raise ValueError("Home stars not found in game state")
        if home.owner is not None and home.owner != seat:
            fallen.append(
                {"seat": seat, "captor": home.owner, "home_star": home.id, "turn": game.turn}
            )

    game.eliminations_last_turn = fallen
    for record in fallen:
        game.eliminated[record["seat"]] = game.turn

    survivors = game.living_seats()
    if len(survivors) == 1:
        game.winner = survivors[0]
        return True
    if not survivors:
        game.winner = "draw"
        game.drawn_seats = [record["seat"] for record in fallen]
        return True

    for record in fallen:
        _clean_up(game, record["seat"])
    game.winner = None
    return False


def _clean_up(game: Game, seat: str) -> None:
    """Turn the eliminated ``seat``'s stars neutral and remove its fleets."""
    for star in game.stars:
        garrison = star.stationed_ships.pop(seat, 0)
        if star.owner == seat:
            star.owner = None
            star.npc_ships = garrison
    game.fleets = [fleet for fleet in game.fleets if fleet.owner != seat]
    game.players[seat].fleets = []
