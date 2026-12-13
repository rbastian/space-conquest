"""Acceptance tests for scon-uc4: deleting a game requires a seat token.

Interface assumed by these tests
--------------------------------
`DELETE /api/games/{game_id}?token=<seat token>`, matching how the state
endpoint and the WebSocket take the token and report a bad one:

- the token of either seat (p1 or p2) of that game: 200, the game is removed;
- missing, empty, wrong, or another game's token: 403 with detail
  "Invalid or missing token", and the game is kept;
- unknown game ID: 404 with detail "Game not found", as today.

Acceptance criterion 3 (the project's gate passes) is the gate itself.
"""

import pytest
from fastapi.testclient import TestClient

from src.server.main import app, sessions


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


def create_game(client):
    response = client.post("/api/games", json={"seed": 42})
    assert response.status_code == 200, response.text
    return response.json()


def assert_refused_and_kept(client, game, response):
    assert response.status_code == 403, response.text
    assert response.json() == {"detail": "Invalid or missing token"}
    game_id = game["game_id"]
    assert sessions.get(game_id) is not None
    for seat_id in ("p1", "p2"):
        state = client.get(
            f"/api/games/{game_id}/state",
            params={"token": game["seats"][seat_id]["token"]},
        )
        assert state.status_code == 200, state.text


def test_ac1_ac2_delete_with_game_id_alone_is_refused(client):
    game = create_game(client)

    response = client.delete(f"/api/games/{game['game_id']}")

    assert_refused_and_kept(client, game, response)


@pytest.mark.parametrize("token", ["", "not-a-seat-token"])
def test_ac1_delete_with_invalid_token_is_refused(client, token):
    game = create_game(client)

    response = client.delete(f"/api/games/{game['game_id']}", params={"token": token})

    assert_refused_and_kept(client, game, response)


def test_ac1_delete_with_another_games_token_is_refused(client):
    game = create_game(client)
    other = create_game(client)

    response = client.delete(
        f"/api/games/{game['game_id']}",
        params={"token": other["seats"]["p1"]["token"]},
    )

    assert_refused_and_kept(client, game, response)


@pytest.mark.parametrize("seat_id", ["p1", "p2"])
def test_ac1_either_seat_token_still_deletes_the_game(client, seat_id):
    game = create_game(client)
    game_id = game["game_id"]

    response = client.delete(
        f"/api/games/{game_id}",
        params={"token": game["seats"][seat_id]["token"]},
    )

    assert response.status_code == 200, response.text
    assert response.json() == {"message": f"Game {game_id} deleted"}
    assert sessions.get(game_id) is None


def test_ac1_delete_of_unknown_game_is_still_not_found(client):
    response = client.delete("/api/games/game-missing", params={"token": "not-a-seat-token"})

    assert response.status_code == 404, response.text
    assert response.json() == {"detail": "Game not found"}
